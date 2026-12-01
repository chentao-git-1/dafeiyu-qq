"""让主人在 QQ 私聊中翻阅已有的私人日记。"""
import asyncio
from pathlib import Path
import re
import time

from astrbot.api.event import filter
from astrbot.api.star import Context, Star, register
from astrbot.core.utils.astrbot_path import get_astrbot_data_path


@register("dafeiyu_diary", "Local", "听澜的私人日记本", "0.1.1")
class Diary(Star):
    def __init__(self, context: Context, config=None):
        super().__init__(context)
        self.root = Path(get_astrbot_data_path())

    def _owner_private_message(self, event):
        natural = self.context.get_registered_star("dafeiyu_natural_chat")
        actor_owner = getattr(natural.star_cls, "actor_owner", None) if natural and natural.activated else None
        owner = str(actor_owner() or "") if callable(actor_owner) else ""
        raw = getattr(event.message_obj, "raw_message", None)
        return (
            bool(owner)
            and event.get_platform_name() == "aiocqhttp"
            and event.unified_msg_origin == "dafeiyu-qq:FriendMessage:" + owner
            and event.is_private_chat() and not event.get_group_id()
            and str(event.get_sender_id()) == owner
            and not any(event.get_extra(flag) for flag in (
                "cron_job", "cron_payload", "fishworld_wake_id",
                "fishworld_manual_test", "dafeiyu_semantic_forgetting",
            ))
            and callable(getattr(raw, "get", None))
            and raw.get("post_type") == "message" and raw.get("message_type") == "private"
            and str(raw.get("user_id")) == owner
            and bool(event.get_self_id()) and str(raw.get("self_id")) == str(event.get_self_id())
        )

    @filter.command("日记")
    async def show(self, event, day: str = ""):
        if not self._owner_private_message(event):
            yield event.plain_result("日记只在主人的 QQ 私聊里查看。")
            return
        if day not in ("", "最新", "昨天", "今天") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            yield event.plain_result("用法：/日记 [最新、昨天、今天或 YYYY-MM-DD]")
            return

        from data.plugins.dafeiyu_dialogue.private_diary import lookup

        entry = await asyncio.to_thread(
            lookup, self.root, event.unified_msg_origin, (day or "最新") + "日记",
            "", "owner", time.time(), asked=True,
        )
        if entry and entry["mode"] == "entry":
            yield event.plain_result(f"{entry['date']}\n\n{entry['text']}")
        else:
            yield event.plain_result("没有可读的日记。" if not day or day == "最新" else "没有该日期的可读日记。")
