"""One failover for a tool-free model request. The caller owns all side effects."""
import asyncio
import logging
from contextlib import contextmanager
from contextvars import ContextVar

PRIMARY = 'opendesign-deepseek-flash'
BACKUP = 'deepseek-direct-flash'
LOG = logging.getLogger(__name__)
_MANAGED = ContextVar('dafeiyu_managed_fallback', default=False)


@contextmanager
def managed_fallback():
    """The runner, initiative, photo check and Qzone have their own deadlines."""
    token = _MANAGED.set(True)
    try:
        yield
    finally:
        _MANAGED.reset(token)


def paired(config):
    model = config.get('agent_runner', {}).get('config', {}).get('model', {})
    return (model.get('provider_id') == PRIMARY
            and (model.get('fallback_provider_ids') or [])[:1] == [BACKUP])


def auxiliary(provider, args, options):
    if _MANAGED.get() or args or 'abort_signal' in options:
        return False
    if any(options.get(k) for k in ('model', 'func_tool', 'tool_calls_result', 'audio_urls')):
        return False
    return (getattr(provider, 'provider_config', None) or {}).get('id') == PRIMARY


def unavailable(error):
    """Network, capacity and account errors only. Never retry a policy rejection."""
    for _ in range(4):
        status = getattr(error, 'status_code', None) or getattr(getattr(error, 'response', None), 'status_code', None)
        words = (str(getattr(error, 'code', '')) + ' ' + str(error)).lower()
        if any(k in words for k in ('content_filter', 'content_policy', 'moderation', 'safety',
                                     'data_inspection', '内容安全')):
            return False
        if isinstance(error, (TimeoutError, ConnectionError)) or type(error).__name__ in ('APIConnectionError', 'APITimeoutError'):
            return True
        if status in (401, 402, 408, 429) or isinstance(status, int) and 500 <= status < 600:
            return True
        if status in (400, 403, 404) and any(k in words for k in (
                'access denied', 'arrearage', 'insufficient_quota', 'model_not_found')):
            return True
        attempt = getattr(error, 'last_attempt', None)
        inner = attempt.exception() if attempt and attempt.done() and not attempt.cancelled() else error.__cause__
        if not isinstance(inner, Exception) or inner is error:
            break
        error = inner
    return False


async def generate(primary, backup, options, lane, *, timeout=None):
    """Resolve backup lazily. Do not retry a verdict, cancellation or tool call."""
    async def call(method):
        request = method(**options)
        return await asyncio.wait_for(request, timeout) if timeout else await request

    with managed_fallback():
        try:
            result = await call(primary)
        except Exception as error:
            if not unavailable(error):
                raise
            alternate = backup()
            if not alternate:
                raise
        else:
            if result is not None and (getattr(result, 'role', '') == 'err'
                    or getattr(result, 'tools_call_name', None)
                    or str(getattr(result, 'completion_text', '') or '').strip()):
                return result
            alternate = backup()
            if not alternate:
                return result
        LOG.info('[model-route] lane=%s fallback=deepseek', lane)
        return await call(alternate.text_chat)
