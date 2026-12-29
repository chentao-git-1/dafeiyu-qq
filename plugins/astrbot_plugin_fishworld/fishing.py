"""Protect one native cast across QQ turns, heartbeat turns and restarts."""
import asyncio
import copy
from datetime import datetime
from functools import partial
import re
import time

from astrbot.api import logger
from astrbot.core.agent.mcp_client import MCPTool

from . import heartbeat_activity
from .core import BEIJING
from .heartbeat_travel import notice
from .heartbeat_world import overview_minute, overview_text


WAIT = 4 * 60
LIMIT = 5 * 60
CAST = re.compile(r"^好的[，。]\s*你[^\n。]{0,50}甩出了一竿[（(，,。]")
FISHING = re.compile(r"(?:在做|同时)：\s*(?:正在)?(?:坐着|站着)?钓鱼")


def current(state, scope, now):
    cast = state.get("fishing")
    if isinstance(cast, dict) and cast.get("scope") == list(scope):
        at = cast.get("at")
        if type(at) in (float, int) and 0 <= now - at < LIMIT + 60:
            return cast
    return None


def due(cast, now):
    if not cast:
        return False
    check = cast.get("check")
    at = cast["at"]
    if type(check) not in (float, int) or not at + WAIT <= check <= at + LIMIT:
        check = at + WAIT
    return now >= check


def still_fishing(raw):
    for line in raw.splitlines()[1:32]:
        if not line or line.startswith(("· ", "> ")) or line.endswith(("：", ":")):
            break
        if FISHING.match(line):
            return True
    return False


def observe(state, cast, result, now):
    """Return whether to continue waiting and any guidance for the next decision."""
    if not cast or not due(cast, now):
        return bool(cast), ""
    raw = overview_text(result)
    limit = cast["at"] + LIMIT
    fresh = overview_minute(raw, datetime.fromtimestamp(now, BEIJING))
    if not fresh and now < limit:
        cast["check"] = min(now + 15, limit)
        return True, ""
    if fresh and now < limit and still_fishing(raw):
        cast["check"] = limit
        logger.info("[鱼世界] 抛竿满四分钟，仍在钓鱼，等到本竿上限再看")
        return True, ""
    state.pop("fishing", None)
    logger.info("[鱼世界] 本竿等待结束，已等 %d 秒，现状可用=%s", now - cast["at"], bool(fresh))
    return False, ("\n上一竿已等满四分钟。先看自己的在做、鱼获和最近记录，仍在钓就继续等。"
                   "只凭实际结果说钓到了什么。结束后再按余饵、今日竿数和体力决定是否续钓，不必逐竿报信。")


class Fishing:
    def __init__(self, plugin):
        self.plugin = plugin
        self.lock = asyncio.Lock()

    def attach(self, event, request):
        tools = getattr(request, "func_tool", None)
        if not tools:
            return
        targets = [t for t in tools.tools if isinstance(t, MCPTool) and t.active
                   and t.mcp_server_name == "fish-world" and t.name in ("world_do", "world_go")
                   and getattr(t, "_fishing_event", None) is not event]
        if not targets or not (scope := self.plugin.follow_scope(event)) or not self.plugin.watch_key_matches():
            return
        state = self.plugin.store.data
        clones = {}
        for tool in targets:
            wrapped = copy.copy(tool)
            wrapped._fishing_event = event
            wrapped.call = partial(self.call, tool, event, scope, state["binding"])
            clones[id(tool)] = wrapped
        request.func_tool = copy.copy(tools)
        request.func_tool.tools = [clones.get(id(t), t) for t in tools.tools]
        cast = current(state, scope, time.time())
        if cast and time.time() < cast["at"] + LIMIT:
            hint = "\n这竿还没有结束通知，系统四分钟后自动看鱼情。收到本竿结果就可以自行决定下一步。等待时可以照常聊天。"
            if hint not in (request.system_prompt or ""):
                request.system_prompt = (request.system_prompt or "") + hint

    async def call(self, tool, event, scope, binding, context, /, **args):
        from .heartbeat_scheduler import native_receipt_text

        def bound():
            return (getattr(context.context, "event", event) is event
                    and self.plugin.follow_scope(event) == scope and self.plugin.watch_key_matches()
                    and self.plugin.store.data["binding"] is binding)

        if not heartbeat_activity.interrupts(tool.name, args, ()):
            return await tool.call(context, **args)
        # Serialize the check and the actual native receipt, never the four-minute wait.
        async with self.lock:
            if not bound():
                return notice("鱼世界绑定已变化，请重新查看。")
            now = time.time()
            cast = current(self.plugin.store.data, scope, now)
            if cast and now < cast["at"] + LIMIT:
                check = cast["at"] + WAIT
                until = datetime.fromtimestamp(check if now < check else cast["at"] + LIMIT, BEIJING)
                return notice(f"上一竿已经抛出，先等到 {until:%H:%M:%S} 看鱼情。这个动作没执行，不要重复抛竿或提前离开。")
            result = await tool.call(context, **args)
            found = event.get_extra("dafeiyu_observed_cast")
            recovered = bool(found and found[0] is result and found[1] == scope)
            if recovered:
                event.set_extra("dafeiyu_observed_cast", None)
            if tool.name == "world_do" and (recovered or CAST.match(native_receipt_text(tool, result))):
                at = time.time()
                async with self.plugin.lock:
                    if bound():
                        self.plugin.store.data["fishing"] = {"scope": list(scope), "at": at, "check": at + WAIT}
                        try:
                            await self.plugin._save_async()
                        except RuntimeError:
                            logger.warning("[鱼世界] 抛竿已成功，等待时间未能保存到磁盘")
                        logger.info("[鱼世界] %s，240 秒后查看鱼情", "现状确认正在钓鱼" if recovered else "抛竿已确认")
            return result
