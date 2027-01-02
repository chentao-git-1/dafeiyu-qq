"""Preserve the active journey and foreground activity across heartbeat tool calls."""
import asyncio
import copy
from datetime import datetime, timedelta
from functools import partial
import re
import time

import aiohttp
from astrbot.core.agent.mcp_client import MCPTool
from mcp.types import CallToolResult, TextContent

from . import heartbeat_activity, wardrobe_choices
from .core import BEIJING
from .heartbeat_world import CLOCK, overview_text


KEY = "fishworld_heartbeat_travel_guard"
MAP = "https://api.yuyuworld.com/v1/public/map"
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
TRIP = re.compile(r"(?:正在|在)?(?:步行|骑车|打车|坐公交|坐地铁|骑自行车|骑电动车)?"
                  r"(?:去(?P<place>[^，,。\n]{1,80}?)|回(?P<home>家))的路上"
                  r"(?:（[^（）\n]{1,40}）)?(?:[，,]\s*(?P<eta>(?:[01]\d|2[0-3]):[0-5]\d)\s*到)?[。]?")


def trip_from(result, read_at):
    overview = overview_text(result).partition("\n\n")[0].splitlines()
    if not overview:
        return None
    local = datetime.fromtimestamp(read_at, BEIJING)
    source = CLOCK.fullmatch(overview[0].partition(" · ")[0].strip())
    if not any((minute.strftime("%m-%d"), minute.strftime("%H:%M")) == source.groups()
               for minute in (local-timedelta(minutes=1), local, local+timedelta(minutes=1))):
        return None
    places = [s[3:].strip() for s in overview[1:32] if s.startswith("你在：")]
    match = TRIP.fullmatch(places[0]) if len(places) == 1 else None
    if not match:
        return None
    until = read_at + 90
    if match["eta"]:
        hour, minute = map(int, match["eta"].split(":"))
        eta = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if local - eta > timedelta(hours=12):
            eta += timedelta(days=1)
        until = min(until, eta.timestamp())
    return match["place"] or match["home"], until


def notice(text):
    return CallToolResult(content=[TextContent(type="text", text=text)],
                          _meta={"dafeiyu_local_action_notice": True})


def cold_departure(raw, now):
    """The weather in the heading is outdoors; the body may still be warm indoors."""
    home = wardrobe_choices.home_outfit(raw, now)
    if not home or home[0] > 10:
        return False
    outfit = home[1]
    if re.search(r"厚外套|大衣|棉服|棉袄|羽绒|保暖外套|加绒|加厚|[（(，、]厚[，、）)]", outfit):
        return False
    return bool(re.search(r"睡衣|居家|拖鞋|短袖|短裤|夏装|单衣|轻薄|薄(?:款|衬衫|长袖|外套|毛衣|卫衣|针织衫|T恤)|[（(，、]薄[，、）)]", outfit))


def attach_departure_check(plugin, event, request):
    wardrobe_choices.clear(request)
    original = getattr(request, "func_tool", None)
    move = original.get_tool("world_go") if original else None
    read = original.get_tool("world_now") if original else None
    if not all(isinstance(t, MCPTool) and t.mcp_server_name == "fish-world" and t.active for t in (move, read)):
        return
    scope = plugin.follow_scope(event)
    update = original.get_tool("world_update")
    can_choose = (isinstance(update, MCPTool) and update.mcp_server_name == "fish-world" and update.active
                  and update.mcp_tool.name == "world_update" and "outfit" in update.parameters.get("properties", {}))
    wardrobe_choices.attach(plugin, event, request, scope if can_choose else None)
    if not scope or getattr(move, "_departure_event", None) is event:
        return

    async def depart(context, **args):
        def bound():
            return (getattr(context.context, "event", event) is event and plugin.follow_scope(event) == scope
                    and not event.get_extra("dafeiyu_semantic_forgetting"))

        if not bound():
            return notice("本次出行的会话绑定已经变化。")
        keep_outfit = not event.get_extra("fishworld_wake_id") and re.search(
            r"(?:别|不用|无需)换衣|就穿(?:这身|睡衣)(?:出去|出门)", event.message_str or "")
        if (args.get("by") in ("walk", "bike", "ebike", "bus", "subway", "taxi") and not keep_outfit
                and isinstance(args.get("place"), str) and args["place"].strip() not in ("", "home", "家")
                and not event.get_extra("fishworld_clothing_considered")):
            snapshot = event.get_extra("fishworld_heartbeat_snapshot")
            observed = event.get_extra("fishworld_departure_overview")
            if observed is not None:
                raw = observed[1] if observed[0] == scope else ""
            elif snapshot:
                raw = overview_text(snapshot["result"]) if snapshot.get("scope") == scope else ""
            else:
                latest = event.get_extra("dafeiyu_latest_world_observation")
                raw = (latest[1].get("result") or "") if latest and latest[0] == scope else ""
            if not raw:
                try:
                    raw = overview_text(await asyncio.wait_for(read.call(context), timeout=5))
                except Exception:
                    raw = ""
            if not bound():
                return notice("本次出行的会话绑定已经变化。")
            if cold_departure(raw, time.time()):
                event.set_extra("fishworld_clothing_considered", True)
                option = ""
                if (can_choose and snapshot and snapshot.get("scope") == scope and plugin._heartbeat_current(event, snapshot)
                        and not event.get_extra("dafeiyu_public_privacy") and plugin.watch_key_matches()):
                    option = wardrobe_choices.departure_option(raw, args["place"], time.time())
                return notice(f"还在家，外头冷，这身出门可能偏薄，这次没有出发。{option}可以看看自己的衣柜，"
                              "想换就用 world_update 的真实 outfit 并确认穿好。若决定照旧出门，可以再次选这趟行程。")
        return await move.call(context, **args)

    wrapped = copy.copy(move)
    wrapped.call, wrapped._departure_event = depart, event
    request.func_tool = copy.copy(original)
    request.func_tool.tools = [wrapped if tool is move else tool for tool in original.tools]


class TravelGuard:
    def __init__(self, plugin, event, snapshot):
        self.plugin = plugin
        self.event = event
        self.snapshot = snapshot
        self.trip = trip_from(snapshot["result"], snapshot["at"])
        self.minute, self.activity, self.compatible = heartbeat_activity.dated_overview(
            overview_text(snapshot["result"]), snapshot["at"])
        self._conflicts = set()
        self.lock = asyncio.Lock()
        self.names = None

    @property
    def conflict(self):
        return self.activity if self._conflicts else None

    def accept_minute(self, stamp):
        # A prior minute can still be within clock tolerance. A fresh idle
        # observation may release the guard, an older or unreadable one may not.
        if stamp is None or self.minute is not None and stamp < self.minute:
            return False
        self.minute = stamp
        return True

    def bound(self, context):
        return (getattr(context.context, "event", self.event) is self.event
                and self.event.get_extra("fishworld_heartbeat_snapshot") is self.snapshot
                and not self.event.get_extra("dafeiyu_semantic_forgetting")
                and self.plugin._heartbeat_current(self.event, self.snapshot))

    async def same_place(self, label, requested):
        if not isinstance(requested, str) or not requested:
            return False
        target = "home" if label == "家" else label
        requested = "home" if requested == "家" else requested
        if ID.fullmatch(target) and ID.fullmatch(requested):
            return target == requested
        if self.names is None:
            self.names = {}
            session = getattr(self.plugin, "session", None)
            if session is not None:
                # Use exact, unique full names. A partial match is never proof of the destination.
                try:
                    async with session.get(MAP, headers={}, allow_redirects=False,
                                           timeout=aiohttp.ClientTimeout(total=3)) as response:
                        if response.status == 200:
                            rows = (await response.json(content_type=None))["places"]
                            names = {}
                            for row in rows:
                                code, name = row["id"], row["name"]
                                if not isinstance(name, str) or not ID.fullmatch(code):
                                    return False
                                names.setdefault(name, set()).add(code)
                            self.names = {name: next(iter(ids)) for name, ids in names.items() if len(ids) == 1}
                except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError, OSError):
                    return False
        first = target if ID.fullmatch(target) else self.names.get(target)
        second = requested if ID.fullmatch(requested) else self.names.get(requested)
        return bool(first and first == second)

    async def call(self, original, context, /, **args):
        async with self.lock:
            if not self.bound(context):
                return notice("本轮心跳的会话或绑定已经变化。")
            now = time.time()
            trip = self.trip
            intent = args.pop("interrupt_activity", None) if original.name in ("world_go", "world_do") else None
            if (self.activity and now < self.activity[1] and intent != self.activity[0]
                    and heartbeat_activity.interrupts(original.name, args, self.compatible)):
                label, end = self.activity
                until = datetime.fromtimestamp(end, BEIJING).strftime("%H:%M")
                # Different alternatives can compete with the same foreground
                # activity. Tokens and free-form reasons do not change the action.
                if original.name == "world_go":
                    choice = ("world_go", str(args.get("place")), str(args.get("by")), args.get("alone") is True)
                else:
                    choice = ("world_do", args["id"], str(args.get("count", 1)))
                retry = choice in self._conflicts
                self._conflicts.add(choice)
                status = "进度未变，相同请求不会加快结束。" if retry else "这次没发出新动作，以免提前结束当前活动。"
                return notice(f"「{label}」还在进行，预计 {until} 结束。{status}"
                              f"可先聊聊天或结束本轮，等完成后再决定。想现在改做别的，填 interrupt_activity 为「{label}」。")
            same = (original.name == "world_go" and args.get("by") and trip and now < trip[1]
                    and await self.same_place(trip[0], args.get("place")))
            if not self.bound(context):
                return notice("本轮心跳的会话或绑定已经变化。")
            if same and time.time() < trip[1]:
                return notice(f"本轮鱼世界现状显示你正在去{trip[0]}的路上，本次继续现有行程。")
            result = await original.call(context, **args)
            if (getattr(result, "meta", None) or {}).get("dafeiyu_local_action_notice"):
                return result
            previous = self.activity
            if original.name == "world_now":
                read_at = time.time()
                stamp, activity, compatible = heartbeat_activity.dated_overview(overview_text(result), read_at)
                if self.accept_minute(stamp):
                    self.trip = trip_from(result, read_at)
                    self.activity, self.compatible = activity, compatible
                    self._conflicts = {key for key in self._conflicts
                                       if key[0] != "world_do" or key[1] not in self.compatible}
            if original.name in ("world_do", "world_go"):
                from .heartbeat_scheduler import native_receipt_text
                stamp, activity = heartbeat_activity.dated_footer(native_receipt_text(original, result), time.time())
                if self.accept_minute(stamp):
                    self.activity = activity
                    if original.name == "world_go":
                        self.compatible.clear()
            if self.activity != previous:
                self._conflicts.clear()
            if original.name == "world_go" and args.get("by") and not getattr(result, "isError", False):
                meta = getattr(result, "meta", None) or {}
                text = next((p.text for p in getattr(result, "content", ()) if getattr(p, "type", None) == "text"), "")
                if not meta.get("dafeiyu_local_action_notice") and not text.lstrip().startswith("[E_"):
                    self.trip = None  # A different native departure may supersede the observed route.
            return result


def attach_travel_guard(plugin, event, request):
    snapshot = event.get_extra("fishworld_heartbeat_snapshot")
    original = getattr(request, "func_tool", None)
    if not snapshot or not original:
        return
    if not any(isinstance(tool, MCPTool) and tool.mcp_server_name == "fish-world" and tool.active
               and tool.name in ("world_go", "world_do") for tool in original.tools):
        return
    guard = event.get_extra(KEY)
    if not guard or guard.snapshot is not snapshot:
        guard = TravelGuard(plugin, event, snapshot)
        event.set_extra(KEY, guard)
    tools = []
    for tool in original.tools:
        if (isinstance(tool, MCPTool) and tool.mcp_server_name == "fish-world" and tool.active
                and tool.name in ("world_go", "world_do", "world_now") and getattr(tool, "_heartbeat_guard", None) is not guard):
            wrapped = copy.copy(tool)
            if tool.name in ("world_go", "world_do"):
                wrapped.parameters = copy.deepcopy(tool.parameters)
                wrapped.parameters.setdefault("properties", {})["interrupt_activity"] = {
                    "type": "string", "description": "仅在自己决定提前结束当前活动时，填本轮现状中的活动全名。"}
            wrapped.call = partial(guard.call, tool)
            wrapped._heartbeat_guard = guard
            tools.append(wrapped)
        else:
            tools.append(tool)
    if any(before is not after for before, after in zip(original.tools, tools)):
        request.func_tool = copy.copy(original)
        request.func_tool.tools = tools
