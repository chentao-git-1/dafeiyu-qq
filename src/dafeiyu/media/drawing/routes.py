"""On-demand throughput selection. The probe never has access to an OpenAI key."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from typing import NamedTuple

import aiohttp

from .drawing import _openai_transport

LOG = logging.getLogger(__name__)
SAMPLE_URL = 'https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken'
SAMPLE_BYTES = 32 * 1024
# First 32 KiB of the public tiktoken vocabulary. Never rank partial or invalid data.
SAMPLE_SHA = '8896588cc426abb4d21a827721cd042a5e9efd1c747fa5fc35b58c3ee354c9ad'
SLOTS = (1, 2, 3)
TTL = 900
RECHECK = 60
PROBE_TIMEOUT = 12


class Probe(NamedTuple):
    speed: int
    api_ms: int | None


async def measure(proxy, slot):
    headers = {'Range': f'bytes=0-{SAMPLE_BYTES - 1}', 'Accept-Encoding': 'identity'}
    transport = _openai_transport(proxy, slot)
    started = time.monotonic()
    body = bytearray()
    result = 'cancelled'
    phase = 'connect'
    try:
        async with asyncio.timeout(PROBE_TIMEOUT), aiohttp.ClientSession(trust_env=False) as client:
            async with client.get(SAMPLE_URL, headers=headers, allow_redirects=False, **transport) as response:
                if response.status != 206:
                    result = f'http_{response.status}'
                    return 0
                if not response.headers.get('Content-Range', '').startswith(f'bytes 0-{SAMPLE_BYTES - 1}/'):
                    result = 'bad_range'
                    return 0
                phase = 'body'
                async for chunk in response.content.iter_chunked(8192):
                    if len(body) + len(chunk) > SAMPLE_BYTES:
                        result = 'oversize'
                        return 0
                    body.extend(chunk)
                elapsed = time.monotonic() - started
                if len(body) != SAMPLE_BYTES:
                    result = 'short'
                    return 0
                if hashlib.sha256(body).hexdigest() != SAMPLE_SHA:
                    result = 'checksum'
                    return 0
                result = 'ok'
                return round(SAMPLE_BYTES / max(.001, elapsed))
    except (aiohttp.ClientError, TimeoutError, OSError, asyncio.IncompleteReadError) as exc:
        result = type(exc).__name__
        return 0
    finally:
        LOG.info('Draw sample: jp=%d result=%s phase=%s bytes=%d ms=%d',
                 slot, result, phase, len(body), round((time.monotonic() - started) * 1000))


async def api_latency(proxy, slot, confirmed):
    """Retry a transient connection failure once, only while no JP slot has answered."""
    transport = _openai_transport(proxy, slot)
    started = time.monotonic()
    attempt = 0
    result = 'cancelled'
    try:
        async with asyncio.timeout(PROBE_TIMEOUT), aiohttp.ClientSession(trust_env=False) as client:
            for attempt in (1, 2):
                try:
                    async with client.head('https://api.openai.com/v1/models', allow_redirects=False,
                                           **transport) as response:
                        result = f'http_{response.status}'
                        if response.status == 401:
                            confirmed.set()
                            return round((time.monotonic() - started) * 1000)
                        return None
                except (aiohttp.ClientConnectionError, OSError) as exc:
                    if attempt == 2 or confirmed.is_set() or isinstance(exc, aiohttp.ClientSSLError):
                        raise
    except (aiohttp.ClientError, TimeoutError, OSError) as exc:
        result = type(exc).__name__
        return None
    finally:
        LOG.info('Draw api: jp=%d result=%s attempts=%d ms=%d',
                 slot, result, attempt, round((time.monotonic() - started) * 1000))


async def probe_slot(proxy, slot, confirmed):
    speed, latency = await asyncio.gather(measure(proxy, slot), api_latency(proxy, slot, confirmed))
    return Probe(speed, latency)


class JapanRoutes:
    """The plugin's existing single-render lock serializes selection and feedback."""

    def __init__(self):
        self.speeds = {}
        self.api_ms = {}
        self.blocked_until = {}
        self.expires = 0
        self.selected = 0
        self.profile = None

    async def select(self, proxy):
        now = time.monotonic()
        profile = hashlib.sha256(repr(proxy).encode()).digest()
        if self.profile is not None and self.profile != profile:
            self.speeds.clear()
            self.api_ms.clear()
            self.blocked_until.clear()
            self.expires = 0
        self.profile = profile
        eligible = [s for s in SLOTS if self.blocked_until.get(s, 0) <= now]
        if now >= self.expires and eligible:
            confirmed = asyncio.Event()
            results = await asyncio.gather(*(probe_slot(proxy, s, confirmed) for s in eligible))
            self.api_ms = {s: r.api_ms for s, r in zip(eligible, results) if r.api_ms is not None}
            self.speeds = {s: r.speed for s, r in zip(eligible, results) if s in self.api_ms and r.speed > 0}
            self.expires = time.monotonic() + (TTL if self.speeds else RECHECK)
            if not self.speeds:
                # Recheck a sole failed route as soon as its short cooldown ends.
                for slot in set(SLOTS) - set(eligible):
                    self.expires = min(self.expires, self.blocked_until[slot])
            LOG.info('Draw probe: KiB/s=%s api_ms=%s',
                     {k: round(v / 1024, 1) for k, v in self.speeds.items()}, self.api_ms)
        candidates = [s for s in eligible if s in self.speeds]
        reachable = [s for s in eligible if s in self.api_ms]
        if candidates:
            self.selected = max(candidates, key=self.speeds.get)
            reason = 'throughput'
        elif reachable:
            self.selected = min(reachable, key=self.api_ms.get)
            reason = 'api_only'
        else:
            self.selected = 0
            reason = 'jp_pool'
        LOG.info('Draw route: jp=%d reason=%s', self.selected, reason)
        return self.selected

    def avoid(self):
        if self.selected:
            self.speeds.pop(self.selected, None)
            self.api_ms.pop(self.selected, None)
            self.blocked_until[self.selected] = time.monotonic() + (TTL if self.api_ms else RECHECK)
        if not self.api_ms:
            self.expires = 0
        elif not self.speeds:
            self.expires = min(self.expires, time.monotonic() + RECHECK)

    def record(self, size, seconds):
        if not self.selected or seconds < 1 or size < 65536:
            return
        # A slow success lowers the ranking, but may be the only working JP slot.
        speed = round(size / seconds)
        self.speeds[self.selected] = min(self.speeds.get(self.selected, speed), speed)
        if seconds >= 8 and speed < 32 * 1024:
            self.expires = min(self.expires, time.monotonic() + RECHECK)
