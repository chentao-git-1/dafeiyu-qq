"""A single read-only notification connection, independent of the resident's clock."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import random
import time

import aiohttp
from astrbot.api import logger

from .core import MAX_PENDING

API = "https://api.yuyuworld.com/v1/notify"
MAX_FRAME = 512000
STREAM = "text/event-stream"
LONG_WAIT = 25
REPROBE = 600


class Changed(Exception):
    """The binding, subscription or committed cursor changed during network I/O."""


class Rejected(Exception):
    def __init__(self, status, retry):
        self.status = status
        self.retry = retry


async def json_body(response):
    body = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        if len(body) + len(chunk) > MAX_FRAME:
            raise ValueError("oversized notification")
        body.extend(chunk)
    return json.loads(body)


async def frames(content):
    """Decode complete SSE records. An interrupted frame never advances the cursor."""
    data, size, event_id = [], 0, None
    first = True
    async for raw in content:
        if first:
            raw = raw.removeprefix(b"\xef\xbb\xbf")
            first = False
        size += len(raw)
        if size > MAX_FRAME:
            raise ValueError("oversized event")
        line = raw.rstrip(b"\r\n")
        if not line:
            if data:
                item = json.loads(b"\n".join(data))
                if not isinstance(item, dict) or (event_id is not None and item.get("cursor") != event_id):
                    raise ValueError("notification cursor mismatch")
                yield "data", item
            data, size, event_id = [], 0, None
            continue
        if line.startswith(b":"):
            yield "ping", None
            if not data and event_id is None:
                size = 0
            continue
        field, _, value = line.partition(b":")
        value = value.removeprefix(b" ")
        if field == b"retry" and value.isdigit() and len(value) <= 10:
            yield "retry", min(30, max(1, int(value) / 1000))
        elif field == b"id":
            event_id = value.decode("utf8")
        elif field == b"data":
            data.append(value)
    if data or event_id is not None:
        raise ValueError("incomplete notification")


class NoticeListener:
    def __init__(self, plugin):
        self.plugin = plugin
        self.task = None
        self.signal = asyncio.Event()
        self.state = None
        self.binding = None
        self.mode = "off"
        self.connected = False
        self.received = self.added = self.reconnects = 0
        self.last_contact = 0.0
        self.retry = 0.0
        self.fallback_until = 0.0
        self.fallback = "wait"

    def current(self):
        p = self.plugin
        return bool(self.state and p.store and p.store.data is self.state
                    and self.binding is self.state.get("binding") and self.binding
                    and not self.state.get("paused") and not p.storage_error
                    and p.config.get("enabled", True) and p.config.get("mode", "agent") == "agent"
                    and p.config.get("heartbeat_enabled", True) and p.watch_key_matches())

    async def close(self):
        task, self.task = self.task, None
        self.state = self.binding = None
        self.connected = False
        self.mode = "off"
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def sync(self, binding):
        # Called under the existing lock. Cancellation never needs that lock.
        if not binding or binding.get("group_id"):
            if self.task:
                await self.close()
            return False
        if self.task and (self.task.done() or not self.current()):
            await self.close()
        if not self.task:
            self.state = self.plugin.store.data
            self.binding = binding
            if not self.current():
                return False
            self.fallback_until = self.retry = 0.0
            self.task = asyncio.create_task(self.run(), name="fishworld-notify")
        return True

    async def commit(self, cursor, payload):
        # Include only pending events in durable state, never the transport or
        # bearer. Ingest writes the queue and its cursor in one atomic save.
        p = self.plugin
        async with p.lock:
            if (not self.current() or cursor != self.state["cursor"]
                    or len(self.state["pending"]) > MAX_PENDING - 50):
                raise Changed()
            cfg = p._settings()
            try:
                count = p.accept_notice(cfg, payload)
            except OSError:
                p.storage_error = True
                raise
            self.received += 1
            self.added += count
            self.last_contact = time.time()
            from . import city_reconcile
            if count or not cursor or city_reconcile.due(self.state,time.time()):
                self.signal.set()
            if count or self.received == 1:
                logger.info("[city-notify] mode=%s committed=%d new=%d server_gap=%d",
                            self.mode, self.received, count, p.last_skipped)
            return self.state["cursor"]

    async def listen(self, cfg, mode):
        p = self.plugin
        cursor = self.state["cursor"]
        params = {"cursor": cursor} if cursor else {}
        headers = {"Authorization": "Bearer " + cfg["watch_key"]}
        if mode == "sse":
            headers["Accept"] = STREAM
        elif mode == "wait" and cursor:
            params["wait"] = LONG_WAIT
        # The shared HTTP session has an 18s read timeout for ordinary requests.
        # Waiting for an SSE ping (20s) or a long poll (25s) needs its own budget.
        timeout = aiohttp.ClientTimeout(total=1000 if mode == "sse" else 44, connect=8, sock_read=48)
        p.last_check = time.time()
        self.mode = mode
        async with p.session.get(API, params=params, headers=headers, timeout=timeout,
                                 read_bufsize=MAX_FRAME + 1024, allow_redirects=False) as response:
            if response.status != 200:
                retry = response.headers.get("Retry-After", "")
                raise Rejected(response.status, int(retry) if retry.isdigit() and len(retry) <= 6 else 0)
            if not self.current():
                raise Changed()
            self.connected = True
            media = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if mode == "sse" and media == STREAM:
                self.retry = 0.0
                async for typ, value in frames(response.content):
                    if not self.current() or self.state["cursor"] != cursor:
                        raise Changed()
                    if typ == "data":
                        cursor = await self.commit(cursor, value)
                    elif typ == "retry":
                        self.retry = value
                    else:
                        self.last_contact = time.time()
                self.reconnects += 1
                return self.retry or random.uniform(1, 30)
            payload = await json_body(response)
            await self.commit(cursor, payload)
            if mode == "sse":
                self.degrade("wait")
            elif mode == "wait" and cursor and not payload.get("items") and time.time() - p.last_check < 1:
                # Older endpoints may ignore wait. Do not spin on empty responses.
                self.degrade("poll")
            if mode == "poll" or self.fallback == "poll" and time.monotonic() < self.fallback_until:
                return cfg["interval_seconds"]
            return max(0, 1.5 - (time.time() - p.last_check))

    def degrade(self, mode):
        self.fallback, self.fallback_until = mode, time.monotonic() + REPROBE
        logger.info("[city-notify] fallback=%s", mode)

    async def interrupted(self):
        # Never advance the cursor here. The next committed response will ask
        # the poller to check the current scene once, even on an empty replay.
        from . import city_reconcile
        async with self.plugin.lock:
            if self.current() and city_reconcile.offline(self.state):
                await self.plugin._save_async()

    async def run(self):
        p = self.plugin
        while self.current():
            if len(self.state["pending"]) > MAX_PENDING - 50:
                await asyncio.sleep(2)
                continue
            if p.failures and p.next_fetch > time.time():
                await asyncio.sleep(min(10, p.next_fetch - time.time()))
                continue
            mode = "sse" if time.monotonic() >= self.fallback_until else self.fallback
            began = time.monotonic()
            delay = 2
            try:
                cfg = p._settings()
                delay = await self.listen(cfg, mode)
            except Changed:
                pass
            except Rejected as failure:
                if not self.current():
                    return
                if failure.status in (400, 404, 405, 406, 415, 501) and mode != "poll":
                    self.degrade("wait" if mode == "sse" else "poll")
                else:
                    await self.interrupted()
                    p._fetch_failed(f"通知接口 HTTP {failure.status}", cfg, time.time(), failure.retry)
            except Exception as error:
                if not self.current():
                    return
                await self.interrupted()
                self.reconnects += 1
                if mode == "sse":
                    self.degrade("wait")
                    delay = random.uniform(1, 5)
                elif mode == "wait":
                    self.degrade("poll")
                else:
                    p._fetch_failed("通知连接异常 " + type(error).__name__, p._settings(), time.time())
                    if isinstance(error,(asyncio.TimeoutError,ConnectionError,aiohttp.ClientConnectionError)):
                        p.next_fetch=min(p.next_fetch,time.time()+min(240,5*2**min(p.failures-1,6)))
                logger.warning("[city-notify] transport=%s unavailable=%s", mode, type(error).__name__)
            finally:
                self.connected = False
            # At most 40 reconnects/minute even when a proxy closes immediately.
            await asyncio.sleep(max(delay, 1.5 - (time.monotonic() - began)))
