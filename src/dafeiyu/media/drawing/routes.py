"""On-demand throughput selection. The probe never has access to an OpenAI key."""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time

import aiohttp

from .drawing import _openai_transport

LOG = logging.getLogger(__name__)
SAMPLE_URL = 'https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken'
SAMPLE_BYTES = 128 * 1024
# First 128 KiB of the public tiktoken vocabulary. Reject truncated transfers and error pages.
SAMPLE_SHA = '4393c1af2af6b7c5712f344f95a90897c4f63c18e36a0d30a8ca42d0a4146e0a'
SLOTS = (1, 2, 3)
TTL = 900
PROBE_TIMEOUT = 12


async def measure(proxy, slot):
    headers = {'Range': f'bytes=0-{SAMPLE_BYTES - 1}', 'Accept-Encoding': 'identity'}
    transport = _openai_transport(proxy, slot)
    started = time.monotonic()
    try:
        async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=PROBE_TIMEOUT)) as client:
            async with client.get(SAMPLE_URL, headers=headers, allow_redirects=False, **transport) as response:
                if response.status != 206 or not response.headers.get('Content-Range', '').startswith(
                        f'bytes 0-{SAMPLE_BYTES - 1}/'):
                    return 0
                body = await response.content.readexactly(SAMPLE_BYTES)
                elapsed = time.monotonic() - started
                if hashlib.sha256(body).hexdigest() != SAMPLE_SHA:
                    return 0
                return round(SAMPLE_BYTES / max(.001, elapsed))
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, asyncio.IncompleteReadError):
        return 0


async def api_reachable(proxy, slot):
    """A working download path does not establish reachability of the API host."""
    try:
        async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=PROBE_TIMEOUT)) as client:
            async with client.head('https://api.openai.com/v1/models', allow_redirects=False,
                                   **_openai_transport(proxy, slot)) as response:
                return response.status == 401
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return False


async def usable_rate(proxy, slot):
    speed, reachable = await asyncio.gather(measure(proxy, slot), api_reachable(proxy, slot))
    return speed if reachable else 0


class JapanRoutes:
    """The plugin's existing single-render lock serializes selection and feedback."""

    def __init__(self):
        self.speeds = {}
        self.blocked_until = {}
        self.expires = 0
        self.selected = 0
        self.profile = None

    async def select(self, proxy):
        now = time.monotonic()
        profile = hashlib.sha256(repr(proxy).encode()).digest()
        if self.profile is not None and self.profile != profile:
            self.speeds.clear()
            self.blocked_until.clear()
            self.expires = 0
        self.profile = profile
        eligible = [s for s in SLOTS if self.blocked_until.get(s, 0) <= now]
        if now >= self.expires and eligible:
            results = await asyncio.gather(*(usable_rate(proxy, s) for s in eligible))
            self.speeds = {s: rate for s, rate in zip(eligible, results) if rate > 0}
            self.expires = time.monotonic() + (TTL if self.speeds else 60)
            LOG.info('Draw probe: KiB/s=%s', {k: round(v / 1024, 1) for k, v in self.speeds.items()})
        candidates = [s for s in eligible if s in self.speeds]
        # Slot 0 is the original Japan-only group if the public sample is unavailable.
        self.selected = max(candidates, key=self.speeds.get) if candidates else 0
        LOG.info('Draw route: jp=%d', self.selected)
        return self.selected

    def avoid(self):
        if self.selected:
            self.blocked_until[self.selected] = time.monotonic() + TTL
            self.speeds.pop(self.selected, None)
        if not self.speeds:
            self.expires = 0

    def record(self, size, seconds):
        if not self.selected or seconds < 1 or size < 65536:
            return
        speed = size / seconds
        if seconds >= 8 and speed < 32 * 1024:
            self.avoid()
        else:
            # A fast synthetic sample must not hide a slow real image response.
            self.speeds[self.selected] = min(self.speeds[self.selected], round(speed))
            self.expires = time.monotonic()+TTL
