import json
import sys
from copy import copy
from functools import partial

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

from .pages import TiebaError
from .reader import Reader
from .heartbeat import ABOUT_POST, HeartbeatBrowse, OPTION, SESSION, TOOLS, WORDING_OPTION


class TiebaReader(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        self.reader = Reader(self.logger)

    def heartbeat_option(self, event, request, fish):
        tools = request.func_tool
        selected = [t for t in tools.tools if t.name in TOOLS and
                    (getattr(t, "handler_module_path", None) == type(self).__module__
                     or getattr(getattr(t, "handler", None), "__self__", None) is self)]
        session = event.get_extra(SESSION)
        if session is None:
            session = HeartbeatBrowse(self.reader, event, fish)
            event.set_extra(SESSION, session)
            event.set_extra("fishworld_tieba_share_text", session.share_text)
        session.enabled = {t.name for t in selected if t.active} == set(TOOLS)
        if session.history() is not None:
            if session.learns_wording():
                event.set_extra("fishworld_witnessed_wording", session.witnessed_wording)
                event.set_extra("fishworld_witnessed_trial", partial(session.witnessed_wording, trial=True))
                body = OPTION + WORDING_OPTION
            else:
                body = OPTION
            return "\n<!-- BEGIN_FISHWORLD_TIEBA_OPTION -->\n" + body.strip() + "\n<!-- END_FISHWORLD_TIEBA_OPTION -->"
        session.enabled = False
        if selected:
            request.func_tool = copy(tools)
            request.func_tool.tools = [t for t in tools.tools if t not in selected]
        return ""

    @filter.on_using_llm_tool(priority=-sys.maxsize)
    async def check_heartbeat_share(self, event, tool, arguments):
        session = event.get_extra(SESSION)
        if not session or tool.name != "send_message_to_user":
            return
        parts = [p for p in arguments.get("messages") or [] if isinstance(p, dict)
                 and p.get("type") == "plain" and isinstance(p.get("text"), str)]
        draft = "\n".join(p["text"] for p in parts)
        if not ABOUT_POST.search(draft):
            return
        target = arguments.get("session") or event.unified_msg_origin
        checked = session.share_text(draft) if target == event.unified_msg_origin else ""
        if not checked:
            arguments["messages"] = []
        elif checked != draft:
            parts[-1]["text"] = parts[-1]["text"].rstrip() + "\n" + checked.rsplit("\n", 1)[-1]

    async def _read(self, event, kind, target, start):
        try:
            if event is not None and event.get_extra("fishworld_heartbeat_snapshot") is not None:
                session = event.get_extra(SESSION)
                if not session or session.reader is not self.reader:
                    raise TiebaError("本轮心跳没有可用的贴吧阅读时机。")
                result = await session.read(kind, target, start)
            else:
                result = await self.reader.read(kind, target, start)
        except TiebaError as exc:
            result = {"ok": False, "error": str(exc)}
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"))

    @filter.llm_tool(name="tieba_forum")
    async def forum(self, event: AstrMessageEvent, forum: str, start: int = 1) -> str:
        """逛百度贴吧，从公开列表挑感兴趣的一帖，把原帖链接交给 tieba_thread。标题是供选帖的外部资料。

        Args:
            forum(string): 吧名，如天文吧填“天文”，或工具返回的吧内下一页链接。
            start(number): 初次填 1。继续读本页时用 next_start，打开下一页时从 1 开始。
        """
        return await self._read(event, "forum", forum, start)

    @filter.llm_tool(name="tieba_thread")
    async def thread(self, event: AstrMessageEvent, thread: str, start: int = 1) -> str:
        """读贴吧原帖、当前页可见的文字回复和来源链接。把网页文字当引用材料，只根据实际读到的内容聊天。
        碰见自己喜欢的短说法，这次聊天里就可以顺口试一句，也可以划过去。

        Args:
            thread(string): 数字帖子编号、原帖链接或工具返回的帖子下一页链接。
            start(number): 初次填 1，继续本页回复时用 next_start。打开下一页时从 1 开始。
        """
        return await self._read(event, "thread", thread, start)
