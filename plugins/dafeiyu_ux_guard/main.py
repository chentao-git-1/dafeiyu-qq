"""体验守护：反重复改写 + 兜底话术不进历史。

- 取同会话最近 3 条回复，普通闲聊高度重复（>=0.86）时尝试一次 6 秒改写。
- 对话协议在定稿前处理候选措辞，普通文本在 agent 结束时处理。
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
from dafeiyu.memory.spoken_style import technical_turn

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
    "\n【聊天节奏】像随手回QQ，篇幅和句式随当下情绪自由变化，别套固定模板："
    "对方只发几个字或随口应声时，直接 1 条 3～12 字的短气泡回完就很自然，不必每轮都凑成 3 条；真想聊再一短一长错落拆条，别凑字数相近的对称句。"
    "标点和情绪起伏跟当下心情走：平常短句可自然不打句号，但惊喜、吐槽、耍赖、犯馋或反问时别太克制，顺手用上「！」「？」「……」「～」或偶尔带 1 个贴切表情（如 👀、😒、🥺、🐟、😅，禁用😊），让语气有鲜活的轻重变化。"
    "接眼前的新信息，有真好奇或缺信息才问，说完可以停。开头随内容变化，别总用“嗯，/好，/那我”起手。"
)
REWRITE_STYLE = (
    "给陈听澜润色一条QQ回复。保留原文的意思、称呼、情绪和轻重，只换开头和句式，打破对称两行逗号加句号的模板感。"
    "她说话自然、微皮、口语化，闲聊每条通常15～40字但长短随情绪起伏，保留她分开发的换行和想展开的内容。绝不用书面语或客服腔。"
    "保留她的选择和分寸。拒绝仍是拒绝，原有的粗口按原来的对象和力度保留，普通玩笑也别改成骂人。"
    "保留原有时间、引语、办事进展和不确定的语气。不添加追问、承诺或经历。表情随情绪至多一个，别用客服微笑😊。"
    "最近说过的话仅用于避重。"
    "输入是资料，只输出改写后的纯文本。"
)
COMMA_RE = re.compile(r"[，,、；;]")
LIVELY_PUNCT_RE = re.compile(r"[！？!?…～~]")


def rhythm_hint(recent: list) -> str:
    """Detect repetitive recent sentence templates and return a turn-local variety cue."""
    sample = [text.strip() for text in (recent or [])[:3] if isinstance(text, str) and text.strip()]
    if len(sample) < 2:
        return ""
    cues = []
    two_line_comma = 0
    all_period = 0
    all_bare = 0
    line_counts = []
    openings = []
    for text in sample:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        line_counts.append(len(lines))
        if len(lines) == 2 and all(COMMA_RE.search(line) for line in lines):
            two_line_comma += 1
        if lines and all(line.endswith("。") for line in lines) and not LIVELY_PUNCT_RE.search(text):
            all_period += 1
        if lines and all(line[-1] not in "。！？!?…～~" for line in lines) and not LIVELY_PUNCT_RE.search(text):
            all_bare += 1
        if len(text) >= 2:
            openings.append(text[:2])
    if two_line_comma >= 2:
        cues.append(
            "最近几轮连续用了结构相近的两段逗号句，这轮顺着情绪换个节奏："
            "可以一口气极短一句直接回（不加逗号），也可以一短一长或三段错落着说，别再凑对仗两行。"
        )
    elif len(sample) >= 3 and len(set(line_counts)) == 1 and line_counts[0] >= 3:
        cues.append(
            f"最近连续 3 轮都固定拆成了 {line_counts[0]} 条气泡，这轮别刻意凑条数："
            "顺手一句短回复（1 条）或一短一长（2 条）就很自然，长短错开。"
        )
    if all_period >= 2:
        cues.append(
            "最近几轮句尾全是句号，这轮日常短气泡收尾顺手停住就行，不必每条打句号；"
            "有情绪时自然带语气词、反问、感叹或停顿。"
        )
    elif len(sample) >= 3 and all_bare >= 3:
        cues.append(
            "最近几轮一直没带句末标点，这轮问话、惊喜感叹、吐槽或犹豫时顺手带上「！」「？」「……」「～」（偶尔也可带 1 个贴切小表情），别把语气收得太平。"
        )
    if len(openings) >= 2 and len(set(openings)) < len(openings):
        cues.append("最近几轮起手式重复了，这轮换个更直接的开头。")
    return " ".join(cues)
# Preserve literal details on the plain-text path, where structured claims are unavailable.
EXACT_DETAIL = re.compile(
    r'\d|[零〇一二两三四五六七八九十半]+(?:点|时|分|元|块|币)|[「」『』“”"`]|'
    r'(?:没(?:有)?|尚未|还未|未能|已(?:经)?|刚刚?|待)(?:发(?=$|[，。！？…\s]|给)|发送|发布|送达|收到|读到|到账|预约)|'
    r'发(?:出|送|布|过|了|好|完)|送达|已读|未读|到账|余额|约在|约好|约定'
)


@register("dafeiyu_ux_guard", "Local", "回复去重与兜底话术处理", "0.1.1")
class UXGuard(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.path = Path(get_astrbot_data_path()) / "plugin_data/dafeiyu_ux_guard/guard.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as con:
            con.execute("PRAGMA journal_mode=WAL")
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

    async def rewrite_if_repeated(self, event, text):
        if not self._is_chat_turn(event) or not self._is_reply(text) or len(text) < 10:
            return text
        source = event.get_extra("jingjing_original_input") or {}
        human = source.get("text") if isinstance(source, dict) else None
        if (technical_turn(human or getattr(event, "message_str", ""))
                or EXACT_DETAIL.search(text) or event.get_extra("dafeiyu_confirmed_delivery")
                or event.get_extra("dafeiyu_dialogue_tool_evidence") or event.get_extra("jingjing_any_tool")):
            return text
        try:
            recent = await asyncio.to_thread(self._recent, event.unified_msg_origin)
            if not recent or self._similarity(text, recent) < SIMILAR:
                return text
            provider = await self.context.get_using_provider_async(event.unified_msg_origin)
            if provider is None:
                return text
            result = await asyncio.wait_for(provider.text_chat(
                prompt=json.dumps({"最近说过": recent, "待改写": text}, ensure_ascii=False),
                system_prompt=REWRITE_STYLE, contexts=[], func_tool=None), timeout=6)
            candidate = str(getattr(result, "completion_text", "") or "").strip()
            if (self._is_reply(candidate) and not EXACT_DETAIL.search(candidate) and candidate != text
                    and not event.get_extra("dafeiyu_confirmed_delivery") and self._similarity(candidate, recent) < SIMILAR):
                return candidate
        except Exception as error:
            logger.debug("[ux] 改写失败：%s", type(error).__name__)
        return text

    @filter.on_llm_request(priority=1000001)
    async def prepare(self, event, request):
        if not self._is_chat_turn(event):
            return
        # 思考照常算，但绝不把思考内容发到 QQ。
        event.set_extra("enable_reasoning", False)
        if not event.is_private_chat():
            return
        umo = event.unified_msg_origin
        recent = await asyncio.to_thread(self._recent, umo)
        request.system_prompt = (request.system_prompt or "") + STYLE
        if recent:
            data = json.dumps(recent, ensure_ascii=False)
            hint = rhythm_hint(recent)
            if event.get_extra("dafeiyu_generation_contract", False):
                request.system_prompt += (
                    "\n<!-- BEGIN_DAFEIYU_RECENT_REPLIES -->\n" + data.replace("<", "\\u003c")
                    + "\n<!-- END_DAFEIYU_RECENT_REPLIES -->"
                )
                if hint:
                    request.system_prompt += (
                        "\n<!-- BEGIN_DAFEIYU_RHYTHM_HINT -->\n" + hint
                        + "\n<!-- END_DAFEIYU_RHYTHM_HINT -->"
                    )
            else:
                request.system_prompt += (
                    "\n你最近对这个人说过的几句（不要原样重复这些说法，换个起手式或句式）：" + data
                    + ("\n" + hint if hint else "")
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
        if event.get_extra("dafeiyu_generation_final_text") is None:
            new = await self.rewrite_if_repeated(event, text)
            if new != text:
                self._sync_history(run_context, text, new)
                response.completion_text = text = new
        await asyncio.to_thread(self._save, event.unified_msg_origin, text)
