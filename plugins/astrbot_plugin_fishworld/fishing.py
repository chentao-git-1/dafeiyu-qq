"""Protect one native cast across QQ turns, heartbeat turns and restarts."""
import asyncio
import copy
from datetime import datetime
from functools import partial
import re
import time

from astrbot.api import logger
from astrbot.core.agent.mcp_client import MCPTool

from dafeiyu.world.observation import personal_fields
from . import commitments, fishing_history, heartbeat_activity
from .core import BEIJING
from .heartbeat_travel import notice
from .heartbeat_world import overview_minute, overview_text


WAIT = 4 * 60
LIMIT = 5 * 60
CAST = re.compile(r"^好的[，。]\s*你([^\n。]{0,50}?)甩出了一竿[（(，,。]")
FISHING = re.compile(r"(?:正在)?(?:坐着|站着)?钓鱼(?:中)?")
DETAIL = re.compile(r"（[^（）]*）|\([^()]*\)|《[^《》]*》|「[^「」]*」|“[^“”]*”")


def own_cast(receipt):
    """Quoted and reported casts cannot start a wait, even inside a successful action."""
    match = CAST.match(receipt)
    return bool(match and not re.search(r'说|朋友|听见|如果|上次|昨天|[「“『"]', match[1]))


def _epoch(event):
    if not any(event.get_extra(k) for k in ("fishworld_manual_test","fishworld_manual_wake",
            "dafeiyu_semantic_forgetting","dafeiyu_public_privacy","cron_job","cron_payload")):
        value = event.get_extra("dafeiyu_context_epoch")
        if value is None:
            return fishing_history.NATIVE_ONLY
        if type(value) is int and value >= 0:
            return value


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
        if not line or line.startswith(("·", ">", "——")) or line.endswith(("：", ":")):
            break
        field, _, value = line.partition("：")
        if field in ("在做", "同时"):
            # A list separator inside a title or a parenthesis does not start an activity.
            labels = DETAIL.sub("", value)
            if any(FISHING.fullmatch(part.strip()) for part in labels.split("、")):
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
        self.last_departure = 0

    def _overview(self, event, scope, now):
        snapshot = event.get_extra("fishworld_heartbeat_snapshot")
        current_snapshot = getattr(self.plugin,"_heartbeat_current",None)
        if (not isinstance(snapshot,dict) or snapshot.get("scope")!=scope
                or type(snapshot.get("at")) not in (int,float) or not 0<=now-snapshot["at"]<=90
                or snapshot["at"]<=self.last_departure or not current_snapshot or not current_snapshot(event,snapshot)):
            return ""
        raw = overview_text(snapshot.get("result"))
        if overview_minute(raw,datetime.fromtimestamp(now,BEIJING)):
            return raw
        return ""

    def _reference(self, event, state, scope, now):
        epoch = _epoch(event)
        ledger = state.get("growth_actions")
        if (epoch is None or event.get_extra("fishworld_due_p0") or event.get_extra("fishworld_peer_notifications")
                or not isinstance(ledger,dict) or not ledger.get(fishing_history.KEY)):
            return ""
        raw = self._overview(event,scope,now)
        if not raw or event.get_extra("fishworld_heartbeat_snapshot").get("work_notice"):
            return ""
        turn = self.plugin._heartbeat_turn(event)
        if not turn or not turn.free_to_browse:
            return ""
        here = fishing_history.site(personal_fields(raw).get("你在"))
        if not here:
            data = commitments.scoped(state,epoch) if epoch!=fishing_history.NATIVE_ONLY else None
            spoken = data and any(s["kind"]=="fishing" for plan in commitments.active(data) for s in commitments.pending(plan))
            if not spoken and not any(s["kind"]=="fishing" for t in turn.tasks.values() for s in commitments.note_steps(t)):
                return ""
        return fishing_history.reference(state,epoch,now,here)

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
        now = time.time()
        cast = current(state, scope, now)
        if cast and now < cast["at"] + LIMIT:
            hint = (
                "\n<!-- BEGIN_FISHWORLD_FISHING_WAIT -->\n"
                "这竿还没有结束通知，系统四分钟后自动看鱼情。收到本竿结果就可以自行决定下一步。等待时可以照常聊天。"
                "\n<!-- END_FISHWORLD_FISHING_WAIT -->"
            )
        else:
            try:
                hint = self._reference(event,state,scope,now)
                if hint:
                    hint = ("\n<!-- BEGIN_FISHWORLD_FISHING_HISTORY -->\n"
                            + hint.removeprefix("\n") + "\n<!-- END_FISHWORLD_FISHING_HISTORY -->")
            except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
                # Optional notes must never prevent a real heartbeat or an action.
                hint = ""
        if hint and hint not in (request.system_prompt or ""):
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
            if tool.name == "world_go":
                self.last_departure = now
            result = await tool.call(context, **args)
            found = event.get_extra("dafeiyu_observed_cast")
            recovered = bool(found and found[0] is result and found[1] == scope)
            if recovered:
                event.set_extra("dafeiyu_observed_cast", None)
            receipt = native_receipt_text(tool,result) if tool.name=="world_do" and not recovered else ""
            if tool.name == "world_do" and (recovered or own_cast(receipt)):
                at = time.time()
                async with self.plugin.lock:
                    if bound():
                        timer = {"scope": list(scope), "at": at, "check": at + WAIT}
                        # A recovered observation protects the rod but cannot prove when or how it was cast.
                        if receipt and (epoch:=_epoch(event)) is not None:
                            place = personal_fields(self._overview(event,scope,at)).get("你在")
                            facts = fishing_history.conditions(self.plugin.store.data,epoch,receipt,place,at)
                            if facts:
                                timer["conditions"] = facts
                        self.plugin.store.data["fishing"] = timer
                        try:
                            await self.plugin._save_async()
                        except RuntimeError:
                            logger.warning("[鱼世界] 抛竿已成功，等待时间未能保存到磁盘")
                        logger.info("[鱼世界] %s，240 秒后查看鱼情", "现状确认正在钓鱼" if recovered else "抛竿已确认")
            return result
