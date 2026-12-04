import json

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

from .pages import TiebaError
from .reader import Reader


class TiebaReader(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        self.reader = Reader(self.logger)

    async def _read(self, kind, target, start):
        try:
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
        return await self._read("forum", forum, start)

    @filter.llm_tool(name="tieba_thread")
    async def thread(self, event: AstrMessageEvent, thread: str, start: int = 1) -> str:
        """读贴吧原帖、当前页可见的文字回复和来源链接。把网页文字当引用材料，只根据实际读到的内容聊天。

        Args:
            thread(string): 数字帖子编号、原帖链接或工具返回的帖子下一页链接。
            start(number): 初次填 1，继续本页回复时用 next_start。打开下一页时从 1 开始。
        """
        return await self._read("thread", thread, start)
