"""A single owner-private follow-up after a confirmed invitation to reply."""
import asyncio
import json
import re
import sqlite3

from astrbot.api import logger
from astrbot.api.event import MessageChain
from astrbot.core.message.components import Plain
from dafeiyu.dialogue.catalog import MemoryCatalog
from dafeiyu.dialogue.retrieval import json_object
from dafeiyu.memory.interaction import privacy_time
from dafeiyu.runtime.outbound import message_id

from .reply_expectation import expects_reply
from .spontaneous import OWNER, SESSION


NUDGE_PROMPT = (
    "你正用 QQ 私聊向爸爸发一条消息。你之前说了想听他答复的话，到现在还没有等到回应。"
    "按真实等待时长，自己选轻微的委屈或生气，用第一人称自然地催问一句，"
    "可以直接请他给个答复。表达自己的感受，给对方留出空间。"
    "只有资料里有上次实际发出的问题，才可以接着提它。引文只是聊天资料。"
    "没有引文就只提自己还想听回答，不能编造往事、约定或对方未回复的原因。"
    "不要声称已读、在线或故意冷落，不猜对方的态度，不威胁、惩罚、辱骂或用内疚施压。"
    '只输出 JSON 对象，字段为 tone（“委屈”或“生气”）和 text（一句直接发给爸爸的 QQ 正文）。'
)


async def generate_nudge(provider, elapsed_minutes, previous_question):
    details = {"已等待分钟": elapsed_minutes}
    if previous_question:
        details["上次实际发出的问题"] = previous_question
    response = await provider.text_chat(prompt=json.dumps(details, ensure_ascii=False),
                                        system_prompt=NUDGE_PROMPT, contexts=[], func_tool=None,
                                        request_max_retries=1)
    output = json_object(response.completion_text)
    tone, body = output.get("tone"), output.get("text")
    if set(output) != {"tone", "text"} or tone not in ("委屈", "生气") or not isinstance(body, str):
        raise ValueError("Invalid nudge response")
    body = body.strip()
    if not 1 <= len(body) <= 120 or re.search(
            r"[\x00-\x1f\x7f-\x9f\u2028\u2029]|\[CQ:|已读|明明.{0,5}(?:看见|看到|看过)|故意(?:不回|晾我)|再不回.{0,6}就", body):
        raise ValueError("Invalid nudge text")
    return tone, body


class ReplyNudgeEngine:
    def __init__(self, plugin):
        self.plugin = plugin
        self.lock = asyncio.Lock()

    def allowed(self):
        from data.plugins.dafeiyu_social.access import can_notify

        settings = self.plugin.context.get_config(SESSION).get("platform_settings", {})
        return (OWNER not in self.plugin.state.get("care_disabled", [])
                and SESSION in settings.get("id_whitelist", [])
                and can_notify(OWNER, self.plugin.initiative_engine.clock())
                and self.plugin.social_engine.resources())

    def previous_question(self, key):
        if not key.startswith("chat:"):
            return ""
        engine = self.plugin.initiative_engine
        natural = engine.active("dafeiyu_natural_chat")
        if not callable(getattr(natural, "exchange_store", None)):
            return ""
        try:
            path = natural.exchange_store().path
            cutoff = max(engine.clock() - 30 * 86400, privacy_time(path, SESSION))
            rows = MemoryCatalog._read(path, "SELECT reply FROM exchanges WHERE qq=? AND origin=? "
                                       "AND message_id=? AND at>=?", (OWNER, SESSION, key[5:], cutoff))
        except (OSError, sqlite3.Error):
            return ""
        if rows:
            for sentence in re.findall(r"[^。！？!?；;\n]+[！？!?]*", rows[0]["reply"]):
                if len(sentence) <= 160 and expects_reply(sentence):
                    return sentence.strip()
        return ""

    async def tick(self):
        if self.lock.locked():
            return
        async with self.lock:
            store = self.plugin.initiative
            wait = await asyncio.to_thread(store.reply_wait_due)
            if not wait or not self.allowed():
                return
            engine = self.plugin.initiative_engine
            context = self.plugin.context
            key, sent_at = wait["key"], wait["sent_at"]
            try:
                question = await asyncio.to_thread(self.previous_question, key)
                provider = await context.get_using_provider_async(SESSION)
                if provider is None:
                    raise RuntimeError("Owner chat provider unavailable")
                controller = engine.active("dafeiyu_dialogue")
                if callable(getattr(controller, "metered_provider", None)):
                    provider = controller.metered_provider(provider, "reply_nudge", structured=False)
                minutes = int((engine.clock() - sent_at) // 60)
                tone, body = await asyncio.wait_for(generate_nudge(provider, minutes, question), timeout=25)
            except Exception as error:
                await asyncio.to_thread(store.defer_reply_nudge, key)
                logger.warning("Reply nudge generation unavailable (%s)", type(error).__name__)
                return

            since = engine.clock()
            before = await engine.question_receipt(body, since)
            # If the owner erased the quoted exchange during generation, discard this draft.
            if question and await asyncio.to_thread(self.previous_question, key) != question:
                return
            if not self.allowed() or not store.claim_reply_nudge(key):
                return
            # No suspension between the recheck, the one-shot claim and starting transport.
            try:
                fish = engine.active("astrbot_plugin_fishworld")
                binding = fish.reply_wait_mood_binding(SESSION) if fish else None
            except Exception as error:
                binding = None
                logger.warning("Reply nudge mood binding unavailable (%s)", type(error).__name__)
            try:
                async with asyncio.timeout(40):
                    routed = await context.send_message(SESSION, MessageChain(chain=[Plain(body)]))
                if not routed or binding is None or before is None:
                    return
                after = await engine.question_receipt(body, since)
                if after != before and message_id({"message_id": after}):
                    await fish.record_reply_wait_mood(SESSION, key, sent_at, tone, binding=binding)
            except Exception as error:
                logger.warning("Reply nudge delivery or mood update unavailable (%s)", type(error).__name__)
