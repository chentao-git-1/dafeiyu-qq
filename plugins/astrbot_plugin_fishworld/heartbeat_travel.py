"""Keep a heartbeat from starting an already active journey to the same destination."""
import asyncio
import copy
from datetime import datetime, timedelta
from functools import partial
import re
import time

import aiohttp
from astrbot.core.agent.mcp_client import MCPTool
from mcp.types import CallToolResult, TextContent

from .core import BEIJING
from .heartbeat_world import CLOCK, overview_text


KEY = "fishworld_heartbeat_travel_guard"
MAP = "https://api.yuyuworld.app/v1/public/map"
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


class TravelGuard:
    def __init__(self, plugin, event, snapshot):
        self.plugin = plugin
        self.event = event
        self.snapshot = snapshot
        self.trip = trip_from(snapshot["result"], snapshot["at"])
        self.lock = asyncio.Lock()
        self.names = None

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
            same = (original.name == "world_go" and args.get("by") and trip and now < trip[1]
                    and await self.same_place(trip[0], args.get("place")))
            if not self.bound(context):
                return notice("本轮心跳的会话或绑定已经变化。")
            if same and time.time() < trip[1]:
                return notice(f"本轮鱼世界现状显示你正在去{trip[0]}的路上，本次继续现有行程。")
            result = await original.call(context, **args)
            if original.name == "world_now" and overview_text(result):
                self.trip = trip_from(result, time.time())
            if original.name == "world_go" and args.get("by") and not getattr(result, "isError", False):
                meta = getattr(result, "meta", None) or {}
                text = next((p.text for p in getattr(result, "content", ()) if getattr(p, "type", None) == "text"), "")
                if not meta.get("dafeiyu_local_action_notice") and not text.lstrip().startswith("[E_"):
                    self.trip = None  # A different native departure may supersede the observed route.
            return result


def attach_travel_guard(plugin, event, request):
    snapshot = event.get_extra("fishworld_heartbeat_snapshot")
    original = getattr(request, "func_tool", None)
    move = original.get_tool("world_go") if original else None
    if not snapshot or not isinstance(move, MCPTool) or move.mcp_server_name != "fish-world" or not move.active:
        return
    guard = event.get_extra(KEY)
    if not guard or guard.snapshot is not snapshot:
        guard = TravelGuard(plugin, event, snapshot)
        event.set_extra(KEY, guard)
    if getattr(move, "_heartbeat_guard", None) is guard:
        return
    tools = []
    for tool in original.tools:
        if (isinstance(tool, MCPTool) and tool.mcp_server_name == "fish-world" and tool.active
                and tool.name in ("world_go", "world_now") and getattr(tool, "_heartbeat_guard", None) is not guard):
            wrapped = copy.copy(tool)
            wrapped.call = partial(guard.call, tool)
            wrapped._heartbeat_guard = guard
            tools.append(wrapped)
        else:
            tools.append(tool)
    request.func_tool = copy.copy(original)
    request.func_tool.tools = tools
