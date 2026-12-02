"""Remember confirmed instant activities so their own completion can't start a loop."""
import asyncio
import copy
from functools import partial
import re
import time

from astrbot.api import logger
from astrbot.core.agent.mcp_client import MCPTool

from .heartbeat_scheduler import INTERVAL, native_receipt_text
from .heartbeat_travel import notice
from .heartbeat_world import overview_text
from .self_mood import number


MENU_ITEM = re.compile(r"^\s*· ([^\s：]{1,32}) ([a-z][a-z0-9-]{0,64}) —— 一下子的事(?:[，,。].*)?$")
# Two intervals cover the immediately following heartbeat even with polling jitter.
RECENT = 2 * INTERVAL


class InstantActivities:
    def __init__(self, plugin):
        self.plugin = plugin
        self.lock = asyncio.Lock()

    def attach(self, event, request):
        tools = getattr(request, "func_tool", None)
        tool = tools.get_tool("world_do") if tools else None
        if (not isinstance(tool, MCPTool) or tool.mcp_server_name != "fish-world" or not tool.active
                or getattr(tool, "_instant_event", None) is event):
            return
        scope = self.plugin.follow_scope(event)
        if not scope:
            return
        # A room overview sometimes lists only the ID, without the detailed menu.
        options = {"hot-water": "倒杯热水喝"}
        snapshot = event.get_extra("fishworld_heartbeat_snapshot") or {}
        for line in overview_text(snapshot.get("result")).splitlines():
            match = MENU_ITEM.fullmatch(line)
            if match:
                options[match[2]] = match[1]
        binding = self.plugin.store.data["binding"]
        wrapped = copy.copy(tool)
        wrapped._instant_event = event
        wrapped.call = partial(self.call, tool, event, scope, binding, options)
        request.func_tool = copy.copy(tools)
        request.func_tool.tools = [wrapped if t is tool else t for t in tools.tools]

    async def call(self, tool, event, scope, binding, options, context, /, **args):
        action = args.get("id")
        if isinstance(action, str) and action not in options:
            action = next((code for code, label in options.items() if label == action), action)
        if not isinstance(action, str) or action not in options or (action != "hot-water" and args.get("count", 1) != 1):
            return await tool.call(context, **args)
        async with self.lock:
            def bound():
                return (getattr(context.context, "event", event) is event and self.plugin.follow_scope(event) == scope
                        and self.plugin.store.data["binding"] is binding)
            if not bound():
                return notice("本轮绑定已变化，请重新查看世界。")
            state = self.plugin.store.data
            previous = state.get("recent_instant")
            now = time.time()
            rows = {}
            if isinstance(previous, dict) and previous.get("scope") == list(scope) and isinstance(previous.get("actions"), dict):
                rows = {code: at for code, at in previous["actions"].items() if number(at) and 0 <= now - at < RECENT}
            due, _ = event.get_extra("fishworld_plan_reminders", ([], []))
            automated = event.get_extra("fishworld_wake_id") and not event.get_extra("fishworld_manual_wake")
            this_turn = event.get_extra("fishworld_instant_done", ())
            label = options[action]
            if automated and (action in this_turn or
                              action in rows and not due and not event.get_extra("fishworld_peer_notifications")):
                return notice(f"刚才已经{label}了。可以接着做别的事，或者安静待一会儿。")
            result = await tool.call(context, **args)
            text = native_receipt_text(tool, result)
            if bound() and re.match(r"^好的[，。]\s*你(?:又)?" + re.escape(label) + r"(?:[：:，。！]|$)", text):
                event.set_extra("fishworld_instant_done", (*this_turn, action))
                rows[action] = time.time()
                state["recent_instant"] = {"scope": list(scope), "actions": dict(sorted(rows.items(), key=lambda x: x[1])[-16:])}
                try:
                    self.plugin._save()
                except RuntimeError:
                    # FishWorld has already acted. Return its receipt even if the local disk failed.
                    logger.warning("[鱼世界] 即时动作已完成，近期动作记录未能保存")
            return result
