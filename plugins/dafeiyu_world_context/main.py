"""Read the configured world status and supply a bounded snapshot to ordinary QQ turns."""
import asyncio
import contextlib
import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from astrbot.api import logger
from astrbot.api.event import filter
from astrbot.api.star import Context, Star, register

CONFIG_PATH = Path(__file__).resolve().parents[2] / "world-context.json"
FALLBACK_CONFIG = Path("/etc/dafeiyu-world-notify/config.json")
BEGIN = "<!-- BEGIN_DAFEIYU_WORLD_SNAPSHOT -->"
END = "<!-- END_DAFEIYU_WORLD_SNAPSHOT -->"
LEGACY_HEADER = "【鱼的世界·此刻】"


@register("dafeiyu_world_context", "Local", "把鱼的世界此刻状态注入对话上下文", "0.1.0")
class WorldContext(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.line = ""
        self.fetched_at = 0.0
        self.task = None

    async def initialize(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._loop())

    async def terminate(self):
        if self.task is not None:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
            self.task = None

    async def _loop(self):
        await asyncio.sleep(5)
        failures = 0
        async with self._session() as session:
            while True:
                started = time.monotonic()
                try:
                    await self._fetch(session)
                except (OSError, ValueError, KeyError, RuntimeError, aiohttp.ClientError) as error:
                    failures += 1
                    if failures in (1, 3) or failures % 10 == 0:
                        age = int(time.monotonic()-self.fetched_at) if self.fetched_at else -1
                        logger.warning("[鱼的世界] 读取状态失败 type=%s count=%d elapsed_ms=%d last_ok_s=%d",
                                       type(error).__name__, failures, (time.monotonic()-started)*1000, age)
                else:
                    if failures:
                        logger.info("[鱼的世界] 状态读取恢复 failures=%d", failures)
                    failures = 0
                await asyncio.sleep(min(60 * 2 ** min(failures, 4), 600))

    @staticmethod
    def _session():
        return aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=12, connect=6, sock_read=10),
            connector=aiohttp.TCPConnector(keepalive_timeout=75, limit=2),
            cookie_jar=aiohttp.DummyCookieJar(), trust_env=False,
        )

    async def _fetch(self, session=None):
        path = CONFIG_PATH if CONFIG_PATH.is_file() else FALLBACK_CONFIG
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(cfg, dict):
            raise ValueError("Invalid world context configuration")
        url = cfg.get("now_api")
        key = cfg.get("key")
        if not isinstance(url, str) or not isinstance(key, str) or not key.strip():
            raise ValueError("Missing world status endpoint or credential")
        endpoint = urlsplit(url)
        if endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None:
            raise ValueError("World status requires an HTTPS endpoint")
        async with self._session() if session is None else contextlib.nullcontext(session) as session:
            async with session.get(url, headers={"Authorization": "Bearer " + key}, allow_redirects=False) as response:
                if response.status != 200:
                    raise RuntimeError(f"HTTP {response.status}")
                text = (await response.text()).strip()
        text = re.sub(r"^【世界】\s*", "", text).replace("你上次活动是", "上次活动是")
        if not text:
            raise ValueError("Empty world status")
        self.line = text[:600]
        self.fetched_at = time.monotonic()

    @filter.on_llm_request(priority=1000000)
    async def inject(self, event, request):
        if event.get_platform_id() != "dafeiyu-qq":
            return
        # Native heartbeat turns carry their own observation and tool contract.
        if event.get_extra("fishworld_heartbeat_snapshot", None) is not None:
            return
        age = time.monotonic() - self.fetched_at
        if not self.line or not 0 <= age <= 600:
            return
        prompt = request.system_prompt or ""
        if event.get_extra("dafeiyu_generation_contract", False):
            if BEGIN in prompt:
                return
            snapshot = {"snapshot": self.line, "fresh_for_simple_status": age <= 90}
            data = json.dumps(snapshot, ensure_ascii=False).replace("<", "\\u003c")
            request.system_prompt = f"{prompt}\n{BEGIN}\n{data}\n{END}"
        elif LEGACY_HEADER not in prompt:
            request.system_prompt = (
                f"{prompt}\n{LEGACY_HEADER}{self.line}\n"
                "以上是她此刻在鱼世界的真实状态，就是她本人的生活。回答现在在哪、在做什么、"
                "有没有新消息时以此为准，不要说成系统信息或接口数据。她不在线时也只是她自己"
                "在原地待着或睡着了。位置和交通只以这行为准，计划里的下一步是打算。"
            )
