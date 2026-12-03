"""Read the owner's live Gomoku turn and check it before committing a move."""
import asyncio
import copy
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
import hashlib
import re
import time

from astrbot.core.agent.mcp_client import MCPTool

from .core import BEIJING
from .heartbeat_travel import notice
from .heartbeat_world import CLOCK, overview_minute, overview_text


INVITE = re.compile(r"主人约你下五子棋（\d\d:\d\d 前答复：[^）\n]*gomoku-yes[^）\n]*）")
MOVE = re.compile(r"五子棋轮到你落子（\d\d:\d\d 前）")
OPENING = re.compile(r"(轮到你落子（\d\d:\d\d 前）)，world_do 填 gomoku-.+")
STONES = re.compile(r"(黑|白)（(你|主人)）：(还没有|[a-o](?:1[0-5]|[1-9])(?:、[a-o](?:1[0-5]|[1-9]))*)")
PLAY = re.compile(r"gomoku-(?:yes|no|[a-o](?:1[0-5]|[1-9]))")
VIEW = "fishworld_board_view"


@dataclass(frozen=True)
class BoardTurn:
    day: str
    signal: str
    stones: tuple

    @property
    def text(self):
        return "\n".join((self.signal, *self.stones))

    @property
    def key(self):
        return hashlib.sha256((self.day + "\n" + self.text).encode()).hexdigest()

    @property
    def invitation(self):
        return self.signal.startswith("主人约你")


def turn_at(stamp, signal, stones):
    clock = CLOCK.fullmatch(stamp.partition(" · ")[0].strip())
    if not clock:
        return None
    day, at = clock.groups()
    if at.startswith("23:") and re.search(r"00:[0-5]\d 前", signal):
        # A turn offered before midnight keeps the same key when checked after midnight.
        month, number = map(int, day.split("-"))
        try:
            due = date(datetime.fromtimestamp(time.time(), BEIJING).year, month, number) + timedelta(days=1)
        except ValueError:
            return None
        day = due.strftime("%m-%d")
    return BoardTurn(day, signal, stones)


def current_turn(raw):
    """Use the native status header, never yesterday's timeline or a fish's message."""
    if not raw:
        return None
    header = raw.partition("\n\n")[0].splitlines()
    for line in header[1:32]:
        if line.endswith(("：", ":")) or line.startswith(("> ", "· ")):
            break
        if INVITE.fullmatch(line):
            return turn_at(header[0], line, ())
        if MOVE.fullmatch(line):
            return turn_at(header[0], line, stone_rows(raw.splitlines()))
    return None


def stone_rows(lines):
    for i, title in enumerate(lines[:-2]):
        if title.startswith("和主人下五子棋（"):
            black, white = (STONES.fullmatch(row) for row in lines[i+1:i+3])
            if black and white and black[1] == "黑" and white[1] == "白" and black[2] != white[2]:
                return tuple(lines[i+1:i+3])
    return ()


def submitted(state, scope, turn):
    return state.get("board_submission") == {"scope": list(scope), "turn": turn.key}


class BoardGame:
    def __init__(self, plugin):
        self.plugin = plugin
        self.lock = asyncio.Lock()

    def attach(self, event, request):
        tools = getattr(request, "func_tool", None)
        action = tools.get_tool("world_do") if tools else None
        if (not isinstance(action, MCPTool) or action.mcp_server_name != "fish-world" or not action.active
                or getattr(action, "_board_event", None) is event):
            return
        scope = self.plugin.follow_scope(event)
        if not scope:
            return
        reader = tools.get_tool("world_now")
        wrapped = copy.copy(action)
        wrapped._board_event = event
        wrapped.call = partial(self.call, action, reader, event, scope, self.plugin.store.data["binding"])
        request.func_tool = copy.copy(tools)
        request.func_tool.tools = [wrapped if t is action else t for t in tools.tools]

    async def call(self, action, reader, event, scope, binding, context, /, **args):
        code = args.get("id")
        if not isinstance(code, str) or not PLAY.fullmatch(code):
            return await action.call(context, **args)
        if not isinstance(reader, MCPTool) or reader.mcp_server_name != "fish-world" or not reader.active:
            return notice("本轮无法核对鱼世界棋盘。")

        def bound():
            snapshot = event.get_extra("fishworld_heartbeat_snapshot")
            return (getattr(context.context, "event", None) is event and self.plugin.follow_scope(event) == scope
                    and self.plugin.store.data["binding"] is binding and not event.get_extra("dafeiyu_semantic_forgetting")
                    and (snapshot is None or self.plugin._heartbeat_current(event, snapshot)))

        async with self.lock:
            if not bound():
                return notice("本轮棋局的绑定已变化。")
            try:
                result = await asyncio.wait_for(reader.call(context, full=True), 5)
            except Exception:
                return notice("鱼世界棋盘暂时读不到。")
            raw = overview_text(result)
            observed = time.time()
            if not overview_minute(raw, datetime.fromtimestamp(observed, BEIJING)):
                return notice("本轮没有取得可核对的当前棋盘。")
            async with self.plugin.lock:
                if not bound():
                    return notice("本轮棋局的绑定或会话已变化。")
                self.plugin.remember_board_inbox(scope, result, observed)
            turn = current_turn(raw)
            expected = event.get_extra(VIEW)
            event.set_extra(VIEW, turn.key if turn else "")
            if not turn:
                return notice("此刻没有待你答复的邀约或轮到你走的棋步。")
            state = self.plugin.store.data
            if submitted(state, scope, turn):
                return notice("这一步已经提交过了，等棋盘更新。")
            if turn.invitation != (code in ("gomoku-yes", "gomoku-no")):
                return notice(turn.text)
            if (expected is not None and expected != turn.key) or (not turn.invitation and not turn.stones):
                return notice("先按此刻的棋盘重新决定。\n" + turn.text)
            if not turn.invitation and expected is None:
                return notice("这是本轮核实的棋盘，按双方棋子选这一步。\n" + turn.text)
            square = code.removeprefix("gomoku-")
            if not turn.invitation and any(square in row.partition("：")[2].split("、") for row in turn.stones):
                return notice("这个位置已有棋子，再选个空位。\n" + turn.text)
            # Keep the reservation across concurrent QQ/heartbeat turns, restarts and lost replies.
            event.set_extra(VIEW, "")
            state["board_submission"] = {"scope": list(scope), "turn": turn.key}
            self.plugin._save()
            receipt = await action.call(context, **args)
            # An explicit FishWorld refusal, e.g. an occupied square, allows a corrected move.
            if not bound() or not submitted(state, scope, turn):
                return receipt
            text = "\n".join(p.text for p in getattr(receipt, "content", ()) if getattr(p, "type", "") == "text")
            if text.lstrip().startswith("[E_"):
                state.pop("board_submission", None)
                event.set_extra(VIEW, turn.key)
                self.plugin._save()
            elif code == "gomoku-yes" and not getattr(receipt, "isError", False) and text.startswith("开始和主人下五子棋。"):
                lines = text.splitlines()
                stones = stone_rows(lines)
                opening = next((m for line in lines if (m := OPENING.fullmatch(line))), None)
                if stones and opening:
                    first = turn_at(raw.splitlines()[0], "五子棋" + opening[1], stones)
                    if first:
                        event.set_extra(VIEW, first.key)
            return receipt
