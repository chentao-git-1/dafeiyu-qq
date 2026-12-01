"""体验守护：反重复改写 + 兜底话术不进历史。

- 每轮把最近 3 条最终回复放进提示，要求换说法；如果最终回复仍与最近高度相似
  （>=0.86），在 agent 结束后做一次 6 秒短改写兜底。
- 兜底话术（刚走神/没听清）直接发出但不写进对话历史，避免模型下一轮跟着犯迷糊。
- 只处理最终用户可见文本：跳过工具调用轮、JSON 协议输出和兜底话术。
"""
import asyncio
import difflib
import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import MessageChain, filter
from astrbot.api.star import Context, Star, register
from astrbot.core.message.components import Plain
from astrbot.core.utils.astrbot_path import get_astrbot_data_path

PLATFORM = "dafeiyu-qq"
_MISSING = object()
SIMILAR = 0.86
NOT_REPLY = ("刚走神了一下", "[ComponentType", "【系统状态】")
FALLBACK_TEXTS = (
    "刚走神了一下，你再说一遍？",
    "刚走神了，没听清你说的啥。",
    "这次没处理好，我先停一下，免得一直让你等。",
)
STYLE = (
    "\n【聊天节奏】像微信私聊：多数回复 15–40 字，一两句就停，只有对方明确问细节才展开；"
    "同一件事不要反复播报（行程、到了哪、吃了什么），只回应这轮的新信息；"
    "每 3 轮最多反问 1 次，别把每句都接成“你那边呢”；"
    "不要总用「好/嗯/那」开头，换点别的起手式。"
)


@register("dafeiyu_ux_guard", "Local", "回复去重与兜底话术处理", "0.1.1")
class UXGuard(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.path = Path(get_astrbot_data_path()) / "plugin_data/dafeiyu_ux_guard/guard.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS replies("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, umo TEXT, text TEXT, ts REAL)"
            )
            con.execute("CREATE INDEX IF NOT EXISTS replies_by_session ON replies(umo, id)")
        self._last_stats = {}
        self._usage_warned = False

    @contextmanager
    def _conn(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as con, con:
            con.execute("PRAGMA journal_mode=WAL")
            yield con

    def _recent(self, umo: str, limit: int = 3):
        with self._conn() as con:
            rows = con.execute(
                "select text from replies where umo=? order by id desc limit ?", (umo, limit)
            ).fetchall()
        return [r[0] for r in rows if r[0]]

    def _save(self, umo: str, text: str):
        with self._conn() as con:
            con.execute("BEGIN IMMEDIATE")
            last = con.execute(
                "select text from replies where umo=? order by id desc limit 1", (umo,)
            ).fetchone()
            if last and last[0] == text:
                return
            con.execute(
                "insert into replies(umo, text, ts) values(?,?,?)", (umo, text, time.time())
            )
            con.execute(
                "delete from replies where umo=? and id not in "
                "(select id from replies where umo=? order by id desc limit 20)", (umo, umo)
            )

    def _similarity(self, text: str, recent: list) -> float:
        best = 0.0
        for old in recent:
            best = max(best, difflib.SequenceMatcher(None, text, old).ratio())
            if len(text) >= 10 and text[:12] == old[:12]:
                best = max(best, 0.9)
        return best

    @staticmethod
    def _is_reply(text: str) -> bool:
        if not text or len(text) > 1200:
            return False
        if text.lstrip().startswith(("{", "[", "```")):
            return False
        if re.search(r'"focus"\s*:', text):
            return False
        return text not in FALLBACK_TEXTS and not any(mark in text for mark in NOT_REPLY)

    @staticmethod
    def _sync_history(run_context, original, replacement=None):
        # AstrBot appends this assistant message before running on_agent_done.
        messages = getattr(run_context, "messages", None)
        if not messages:
            return
        last = messages[-1]
        if getattr(last, "role", None) != "assistant" or getattr(last, "tool_calls", None):
            return
        content = getattr(last, "content", None)
        if isinstance(content, str) and content.strip() == original:
            if replacement is None:
                last._no_save = True
            else:
                last.content = replacement
        elif isinstance(content, list):
            parts = [part for part in content if getattr(part, "type", None) == "text"]
            if len(parts) == 1 and parts[0].text.strip() == original:
                if replacement is None:
                    last._no_save = True
                else:
                    parts[0].text = replacement

    @staticmethod
    def _is_chat_turn(event):
        return (
            event.get_platform_id() == PLATFORM
            and event.get_extra("fishworld_wake_id", _MISSING) is _MISSING
            and event.get_extra("fishworld_heartbeat_snapshot", _MISSING) is _MISSING
        )

    def _stop_hint(self, event):
        event.set_extra("dafeiyu_ux_done", True)
        for key in ("dafeiyu_ux_task", "dafeiyu_ux_draw"):
            task = event.get_extra(key)
            if task:
                task.cancel()

    @filter.on_llm_request(priority=1000001)
    async def prepare(self, event, request):
        if not self._is_chat_turn(event):
            return
        # 思考照常算，但绝不把思考内容发到 QQ。
        event.set_extra("enable_reasoning", False)
        if not event.is_private_chat():
            return
        umo = event.unified_msg_origin
        recent = self._recent(umo)
        request.system_prompt = (request.system_prompt or "") + STYLE
        if recent:
            data = json.dumps(recent, ensure_ascii=False)
            if event.get_extra("dafeiyu_generation_contract", False):
                request.system_prompt += (
                    "\n<!-- BEGIN_DAFEIYU_RECENT_REPLIES -->\n" + data.replace("<", "\\u003c")
                    + "\n<!-- END_DAFEIYU_RECENT_REPLIES -->"
                )
            else:
                request.system_prompt += (
                    "\n你最近对这个人说过的几句（不要原样重复这些说法，换个起手式或句式）：" + data
                )

    @filter.on_llm_response(priority=1)
    async def stop_timer(self, event, response):
        if not self._is_chat_turn(event):
            return
        self._log_usage(response)
        # 工具轮（含画图）不插任何提示，安静等结果。
        self._stop_hint(event)

    def _log_usage(self, response) -> None:
        """记录每次主生成的缓存命中情况（已取消 5 分钟节流，便于逐轮观察）。"""
        usage = getattr(response, "usage", None)
        if usage is None:
            return
        total = int(getattr(usage, "input", 0) or 0)
        cached = int(getattr(usage, "input_cached", 0) or 0)
        if total <= 0:
            return
        logger.info(
            "[cache] 输入 %d tokens，命中 %d（%.0f%%），输出 %d",
            total, cached, 100.0 * cached / total, int(getattr(usage, "output", 0) or 0),
        )
        self._log_purpose_usage()

    def _log_purpose_usage(self) -> None:
        """把对话插件按用途统计的 token 增量打出来，找出真正烧 token 的调用。"""
        try:
            meta = self.context.get_registered_star("dafeiyu_dialogue")
            star = getattr(meta, "star_cls", None) if meta else None
            stats = getattr(star, "review_stats", None)
            if stats is None:
                if not self._usage_warned:
                    self._usage_warned = True
                    logger.warning(
                        "[usage] 取不到对话统计（meta=%r star=%r）", bool(meta), bool(star)
                    )
                return
            parts = []
            for key in list(stats):
                if not key.endswith(("_calls", "_input_other", "_input_cached", "_output", "_failed")):
                    continue
                current = int(stats[key])
                previous = int(self._last_stats.get(key, 0))
                if current != previous:
                    parts.append(f"{key}+{current - previous}")
                self._last_stats[key] = current
            if parts:
                logger.info("[usage] " + " ".join(sorted(parts)))
        except Exception as error:  # noqa: BLE001
            logger.warning("[usage] 统计读取失败：%s", error)

    @filter.on_agent_done(priority=1)
    async def finish(self, event, run_context, response):
        if not self._is_chat_turn(event):
            return
        self._stop_hint(event)
        if getattr(response, "tools_call_name", None) or getattr(response, "role", "assistant") != "assistant":
            return
        text = str(getattr(response, "completion_text", "") or "").strip()
        if text in FALLBACK_TEXTS:
            # 兜底话术直接发出去，但清空 completion_text，避免写进对话历史被模型看见。
            try:
                await event.send(MessageChain(chain=[Plain(text)]))
            except Exception as error:  # noqa: BLE001
                logger.debug("[ux] 兜底话术发送失败：%s", type(error).__name__)
                return
            response.completion_text = ""
            self._sync_history(run_context, text)
            return
        if not self._is_reply(text):
            return
        umo = event.unified_msg_origin
        recent = self._recent(umo)
        if recent and len(text) >= 10 and self._similarity(text, recent) >= SIMILAR:
            try:
                provider = await self.context.get_using_provider_async(umo)
                if provider is not None:
                    prompt = (
                        "把这句回复换个说法，意思不变，但开头和句式不要和最近说过的话相似。"
                        "只输出改写后的句子，不要解释、不要 JSON。\n最近说过："
                        + json.dumps(recent, ensure_ascii=False)
                        + "\n这句：" + text
                    )
                    out = await asyncio.wait_for(
                        provider.text_chat(
                            prompt=prompt,
                            contexts=[],
                            func_tool=None,
                            system_prompt="你是文字改写器，只输出改写后的句子。",
                        ),
                        timeout=6,
                    )
                    new = str(getattr(out, "completion_text", "") or "").strip()
                    if self._is_reply(new) and new != text and self._similarity(new, recent) < SIMILAR:
                        response.completion_text = new
                        self._sync_history(run_context, text, new)
                        logger.info("[ux] 已改写重复回复")
                        text = new
            except Exception as error:  # noqa: BLE001
                logger.debug("[ux] 改写失败：%s", type(error).__name__)
        self._save(umo, text)
