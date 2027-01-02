"""Recover only the configured FishWorld MCP transport from the poller's idle ticks."""
import asyncio
import json
import time
from contextlib import suppress
from email.utils import parsedate_to_datetime
from functools import wraps

from astrbot.api import logger


def _missing_manager(context):
    getter = getattr(context, "get_llm_tool_manager", None)
    manager = getter() if getter else None
    runtimes = getattr(manager, "mcp_server_runtime_view", None)
    if (runtimes is None or "fish-world" in runtimes
            or "fish-world" in getattr(manager, "_mcp_starting", ())
            or not callable(getattr(manager, "enable_mcp_server", None))):
        return None
    # init_mcp_clients can remove failed entries after waiting for *other*
    # servers. Do not race its final pass, or a provider that is shutting down.
    provider = getattr(context, "provider_manager", None)
    if hasattr(provider, "_mcp_init_task"):
        init = provider._mcp_init_task
        if init is None or not init.done() or init.cancelled():
            return None
    return manager


def _configured_server(manager):
    # load_mcp_config() creates a default file on a miss. Recovery is read-only.
    try:
        with open(manager.mcp_config_path, encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return None
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    cfg = servers.get("fish-world") if isinstance(servers, dict) else None
    if isinstance(cfg, dict) and cfg.get("active", True) is True and (cfg.get("url") or cfg.get("command")):
        return cfg
    return None


def _registered_client(context):
    manager = getattr(context, "get_llm_tool_manager", None)
    runtimes = getattr(manager(), "mcp_server_runtime_view", {}) if manager else {}
    runtime = runtimes.get("fish-world")
    if runtime is None or runtime.shutdown_event.is_set() or runtime.lifecycle_task.done():
        return None
    client = runtime.client
    # A runtime is published before its first handshake completes. Only repair
    # clients that previously registered tools and are still enabled.
    if client.active and client.tools and callable(getattr(client, "_reconnect", None)):
        return client
    return None


def _connected(client):
    owner = client._connection_task
    # initialize() can fail after assigning session; its owner has then exited.
    return client.session is not None and owner is not None and not owner.done()


def retry_delay(error, failures):
    """Retry a transient outage quickly. Never accelerate an authentication or quota failure."""
    transient=limited=False
    minimum=0
    pending,seen=[error],set()
    while pending:
        current=pending.pop()
        if not isinstance(current,Exception) or id(current) in seen:
            continue
        seen.add(id(current))
        pending.append(current.__cause__ or current.__context__)
        if isinstance(current,ExceptionGroup):
            pending.extend(current.exceptions)
        response=getattr(current,"response",None)
        status=getattr(current,"status_code",None) or getattr(response,"status_code",None)
        message=(type(current).__name__+' '+str(current)).lower()
        transient |= (isinstance(current,(TimeoutError,ConnectionError)) or status in (500,502,503,504)
                      or any(x in message for x in ("http 500","http 502","http 503","http 504",
                          "service unavailable","timed out","timeout","connection reset","connecterror")))
        limited |= status in (401,403,429) or any(x in message for x in (
            "401","403","429","[e_rate]","[e_auth]","forbidden","unauthorized"))
        headers=getattr(response,"headers",None) or {}
        header=str(headers.get("Retry-After") or headers.get("retry-after") or "").strip()
        if header.isascii() and header.isdigit() and len(header)<=10:
            minimum=max(minimum,int(header))
        elif header:
            with suppress(TypeError,ValueError,OverflowError,OSError):
                minimum=max(minimum,int(parsedate_to_datetime(header).timestamp()-time.time())+1)
    base=4 if transient and not limited else 30
    delay=min(base*2**min(max(0,failures-1),7),300)
    return max(delay,minimum)


def _finished(task):
    # AstrBot reports a failed handshake through both ready and the owner
    # task. The caller still gets the original exception through ready.
    if not task.cancelled():
        error=task.exception()
        if error is not None:
            logger.warning("[鱼世界] MCP 连接任务结束（%s）",type(error).__name__)


def _observe_owner(client):
    """Observe just this FishWorld client, including reconnects initiated by tools."""
    original=getattr(client,"_run_connection",None)
    if not callable(original):
        return None
    previous=getattr(client,"__dict__",{}).get("_run_connection")

    @wraps(original)
    async def observe(*args,**kwargs):
        owner=asyncio.current_task()
        if owner is not None and owner is client._connection_task:
            owner.add_done_callback(_finished)
        return await original(*args,**kwargs)

    def restore():
        if getattr(client,"_run_connection",None) is observe:
            if previous is None:
                del client._run_connection
            else:
                client._run_connection=previous

    try:
        client._run_connection=observe
    except (AttributeError,TypeError):
        return None
    owner=client._connection_task
    if isinstance(owner,asyncio.Task):
        owner.add_done_callback(_finished)
    return restore


class FishWorldMCPRecovery:
    def __init__(self):
        self.client = None
        self.binding = None
        self.task = None
        self.closed = False
        self.failures = 0
        self.retry_at = 0.0
        self.failed_session = None
        self.interrupted = False
        self.refresh = False
        self.restore = None

    def recovered(self):
        # A replacement connection invalidates the previous delta cursor.
        # Only request an observation. Never repeat the interrupted command.
        self.refresh = True
        self.interrupted = False
        self.failed_session = None
        self.failures = 0
        self.retry_at = 0.0
        logger.info("[鱼世界] MCP 工具连接已恢复")

    def _ready(self, client):
        return _connected(client) and client.session is not self.failed_session

    def tick(self, context, binding, *, current=None):
        if self.closed:
            return
        # The manager publishes the runtime before discovery finishes. Let the
        # task that started it verify the result before adopting that client.
        starting = self.task is not None and not self.task.done() and self.client is None
        if starting and binding == self.binding:
            return
        client = _registered_client(context) if binding and not starting else None
        if client is not self.client or binding != self.binding:
            was_bound=bool(binding and binding==self.binding and (self.client is not None or self.interrupted))
            if self.task is not None and not self.task.done() and not self.task.cancelling():
                self.task.cancel()
            if self.restore:
                self.restore()
            self.restore = _observe_owner(client) if client is not None else None
            self.client, self.binding = client, binding
            self.interrupted = was_bound
            self.refresh = False
            self.failures = 0
            self.retry_at = 0.0
            self.failed_session = None
        if self.task is not None and not self.task.done():
            return
        if client is None:
            if binding and time.monotonic() >= self.retry_at and (manager := _missing_manager(context)):
                self.task = asyncio.create_task(self._start(context, manager, binding, current),
                                                name="fishworld-mcp-start")
                self.task.add_done_callback(_finished)
            return
        if not self._ready(client):
            self.interrupted = True
        if client._reconnecting or client._reconnect_lock.locked():
            return
        if self._ready(client):
            if self.interrupted:
                self.recovered()
            self.failures = 0
            self.retry_at = 0.0
            self.failed_session = None
            return
        if time.monotonic() >= self.retry_at:
            self.task = asyncio.create_task(self._recover(context, client), name="fishworld-mcp-reconnect")
            self.task.add_done_callback(_finished)

    def _backoff(self, error):
        self.failures += 1
        delay = retry_delay(error, self.failures)
        self.retry_at = time.monotonic() + delay
        logger.warning("[鱼世界] MCP 重新连接失败（%s），%d 秒后再试", type(error).__name__, delay)

    async def _start(self, context, manager, binding, current):
        """Use AstrBot's single-server lifecycle, never its bulk initializer."""
        stop = asyncio.Event()
        restore = None
        adopted = False

        def bound():
            return (not self.closed and binding == self.binding and (current is None or current())
                    and context.get_llm_tool_manager() is manager)

        def owned():
            runtime = manager.mcp_server_runtime_view.get("fish-world")
            return runtime if runtime and runtime.shutdown_event is stop else None

        def observe():
            nonlocal restore
            if runtime := owned():
                restore = _observe_owner(runtime.client)

        try:
            if not bound():
                return
            cfg = await asyncio.to_thread(_configured_server, manager)
            if not bound() or _missing_manager(context) is not manager:
                return
            if not cfg:
                self.retry_at = time.monotonic() + 30
                return
            # Observe only our connection owner, even if its first dial fails.
            hook = asyncio.get_running_loop().call_soon(observe)
            try:
                await manager.enable_mcp_server("fish-world", cfg, shutdown_event=stop, timeout=30)
            finally:
                hook.cancel()
            if not bound() or not owned() or await asyncio.to_thread(_configured_server, manager) != cfg:
                return
            runtime = owned()
            if not bound() or not runtime or stop.is_set():
                return
            client = _registered_client(context)
            tool = manager.get_func("world_now")
            if (client is not runtime.client or not _connected(client)
                    or getattr(tool, "mcp_client", None) is not client or not tool.active):
                raise ConnectionError("FishWorld MCP discovery incomplete")
            self.client = client
            self.restore = restore or _observe_owner(client)
            adopted = True
            self.recovered()
        except Exception as error:
            if bound():
                self._backoff(error)
        finally:
            if not adopted:
                if restore:
                    restore()
                # Never stop a concurrent admin's replacement. The framework's
                # lifecycle task owns cleanup and removal of its tools.
                if runtime := owned():
                    stop.set()
                    await asyncio.gather(runtime.lifecycle_task, return_exceptions=True)

    async def _recover(self, context, client):
        # Recheck after scheduling, before entering the framework's own lock:
        # another caller may already have repaired or replaced the runtime.
        if (self.closed or _registered_client(context) is not client or client._reconnecting
                or client._reconnect_lock.locked()
                or self._ready(client)):
            return
        try:
            async with asyncio.timeout(30):
                await client._reconnect()
            if not _connected(client):
                raise ConnectionError("MCP handshake did not establish a live session")
        except Exception as error:
            if self.closed or client is not self.client:
                return
            # list_tools can fail after initialize succeeds. Keep retrying this
            # session, but yield to a new healthy one restored by AstrBot itself.
            self.failed_session = client.session
            self._backoff(error)
        else:
            if not self.closed and client is self.client:
                self.recovered()

    async def close(self):
        self.closed = True
        if self.restore:
            self.restore()
            self.restore=None
        if self.task is not None:
            if not self.task.done() and not self.task.cancelling():
                self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
