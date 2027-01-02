"""Measure the existing model clients without sending probes or changing inference."""
from contextlib import contextmanager
from contextvars import ContextVar
import time

from astrbot.api import logger
from dafeiyu.runtime import diagnostics as diag, model_routes

_ACTIVE = ContextVar("dafeiyu_reply_http", default=None)
_ROUTES = {model_routes.PRIMARY: 'primary', model_routes.BACKUP: 'backup'}


class Connections:
    """Own only our hooks. Do not replace the client's credentials, TLS or proxy."""
    def __init__(self):
        self.bound = {}

    def attach(self, provider):
        cfg = getattr(provider, 'provider_config', None) or {}
        if cfg.get('id') not in _ROUTES:
            return
        sdk = getattr(provider, 'client', None)
        client = getattr(sdk, '_client', None)
        if client is None or id(client) in self.bound:
            return
        try:
            hooks = client.event_hooks
            if not all(isinstance(hooks.get(k), list) for k in ('request', 'response')):
                return
            # httpx has no setter for an existing pool. Only extend its stock idle
            # reuse time on the known adapter. Never shorten a configured value.
            pool = None
            if diag.reply_enabled(11):
                import httpcore
                transport = client._transport_for_url(sdk.base_url)
                current = getattr(transport, '_pool', None)
                if (httpcore.__version__.startswith('1.0.') and isinstance(current, httpcore.AsyncConnectionPool)
                        and getattr(current, '_keepalive_expiry', None) == 5.0):
                    current._keepalive_expiry = 60.0
                    pool = current
            self.bound[id(client)] = (client, pool)
            if diag.reply_enabled(12):
                hooks['request'].append(self._start)
                hooks['response'].append(self._headers)
        except Exception as err:
            logger.debug('Model connection adapter unavailable: %s', type(err).__name__)

    def status(self):
        return dict(clients=len(self.bound), idle_reuse=sum(
            pool is not None and getattr(pool, '_keepalive_expiry', None) == 60.0
            for _, pool in self.bound.values()),
            header_hooks=sum(self._headers in client.event_hooks.get('response', ())
                             for client, _ in self.bound.values()))

    def close(self):
        for client, pool in self.bound.values():
            try:
                for name, method in (('request', self._start), ('response', self._headers)):
                    hooks = client.event_hooks.get(name, [])
                    if method in hooks:
                        hooks.remove(method)
                if pool is not None and pool._keepalive_expiry == 60.0:
                    pool._keepalive_expiry = 5.0
            except Exception as err:
                logger.debug('Model connection cleanup: %s', type(err).__name__)
        self.bound.clear()

    async def _start(self, request):
        row = _ACTIVE.get()
        if row is None or row['owner'] is not self:
            return
        row['requests'] += 1
        row['sent'] = time.monotonic()
        row['request'] = id(request)
        if 'trace' not in request.extensions:
            async def observe(name, _info):
                if name == 'connection.connect_tcp.started':
                    row['connects'] += 1
            request.extensions['trace'] = observe

    async def _headers(self, response):
        row = _ACTIVE.get()
        if row is not None and row['owner'] is self and id(response.request) == row.get('request'):
            # First response headers for a non-streaming request, never a first-token estimate.
            row['headers_ms'] += 1000 * max(0, time.monotonic() - row['sent'])
            row['responses'] += 1

    @contextmanager
    def attempt(self, provider, private):
        turn = diag.active()
        cfg = getattr(provider, 'provider_config', None) or {}
        route = _ROUTES.get(cfg.get('id'))
        if not (private and route and turn and diag.reply_enabled(12)):
            yield
            return
        row = dict(owner=self, requests=0, responses=0, connects=0, headers_ms=0.)
        token = _ACTIVE.set(row)
        start = time.monotonic()
        completed = False
        try:
            yield
            completed = True
        finally:
            _ACTIVE.reset(token)
            elapsed = max(0., time.monotonic()-start)*1000
            if not turn.closed:
                diag.record_ms('model_'+route, elapsed)
                if row['responses']:
                    diag.record_ms('http_headers', row['headers_ms'])
                diag.increment('http_requests', amount=row['requests'])
                diag.increment('new_connections', amount=row['connects'])
                logger.info('[reply-call] trace=%s call=%d route=%s complete=%d elapsed_ms=%d requests=%d connects=%d headers_ms=%d',
                            turn.trace_id[:12], turn.calls.get('model', 0), route, completed,
                            round(elapsed), row['requests'], row['connects'],
                            round(row['headers_ms']) if row['responses'] else -1)
