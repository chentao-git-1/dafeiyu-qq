"""Tinglan chooses when to end an open-ended FishWorld sleep."""
import asyncio
from datetime import datetime
import json
import re

from astrbot.api import logger
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.run_context import ContextWrapper

from .core import BEIJING, has_wake_quota, in_quiet_hours
from .heartbeat_world import body_needs, overview_text
from . import hosting


PLAN = "sleep_choice"
PROMPT = (
    "你是陈听澜。鱼世界确认你正在睡觉，需要你自己决定何时起床。结合北京时间、已睡时长、"
    "身体感受和接下来的安排，选一个适合自己的时间。没有固定起床时间或固定睡眠时长。"
    "只返回 JSON 对象 {\"wake_after_minutes\":整数}，从现在算起，0 表示现在起床，"
    "正整数表示再睡多少分钟，最长可选一天。不要发消息或调用工具。"
)


def open_sleep(result):
    # Timed naps and the menu entry for going to bed never authorize a wake.
    for line in overview_text(result).partition("\n\n")[0].splitlines()[1:32]:
        if line.startswith(("· ", "> ")) or line.endswith(("：", ":")):
            break
        field, _, value = line.partition("：")
        if field in ("在做", "同时") and any(
            re.fullmatch(r"(?:正在)?(?:上床)?睡觉(?:中)?(?:[（(]起床\s*world_do\s*填\s*wake[）)])?", part.strip())
            for part in value.split("、")
        ):
            return True
    return False


def set_deadline(plan, minutes, now):
    if type(minutes) is not int or not 0 <= minutes <= 1440:
        return False
    plan["wake_at"] = now + minutes * 60
    return True


def observe_action(record, action, receipt, now):
    """An intervening manual wake or a new sleep invalidates the previous alarm."""
    head = receipt.split("\n", 1)[0].strip()
    if action == "sleep" and re.fullmatch(r"(?:好的[，,]\s*)?你开始睡觉了[。！!]?", head):
        record[PLAN] = {"started": now}
        return True
    if action == "wake" and head == "你醒了，起来了。":
        return record.pop(PLAN, None) is not None
    return False


async def decide(plugin, binding, result, record, now):
    # Private-chat sleep and older saves may have no bedtime decision.
    def fmt(t):
        return datetime.fromtimestamp(t, BEIJING).isoformat(timespec="minutes")
    deadlines = [r.get("due") for r in plugin.store.data.get("world_plans", [])]
    deadlines.extend(hosting.deadlines(plugin.store.data,now))
    deadlines.extend((record.get("p0") or {}).values())
    started = record[PLAN].get("started") or record[PLAN]["observed"]
    data = {"现在": fmt(now), "至少已睡分钟": max(0, int((now-started)//60)),
            "身体": body_needs(result), "待办时间": [fmt(t) for t in sorted(
                t for t in deadlines if type(t) in (float, int) and now <= t <= now+86400)[:8]]}
    provider = await plugin.context.get_using_provider_async(binding["umo"])
    dialogue = plugin.context.get_registered_star("dafeiyu_dialogue")
    meter = getattr(getattr(dialogue, "star_cls", None), "metered_provider", None)
    if getattr(dialogue, "activated", False) and callable(meter):
        provider = meter(provider, "sleep_choice")
    response = await provider.text_chat(prompt=json.dumps(data, ensure_ascii=False), system_prompt=PROMPT,
                                        contexts=[], func_tool=None, request_max_retries=0)
    choice = json.loads(response.completion_text)
    return choice["wake_after_minutes"] if isinstance(choice, dict) and set(choice) == {"wake_after_minutes"} else None


async def check(plugin, binding, result, record, now, clock, receipt_text):
    """Called under the poller lock, after a fresh native observation and inbox checkpoint."""
    state = plugin.store.data
    if not open_sleep(result):
        record.pop(PLAN, None)
        return False
    plan = record.setdefault(PLAN, {"observed": now})
    if plan.get("confirmed") or now < plan.get("retry_at", 0):
        return False

    def current():
        cfg = plugin._settings()
        return (plugin.store.data is state and state.get("binding") is binding
                and state.get("heartbeat") is record and record.get(PLAN) is plan
                and record["scope"] == [binding["umo"], state["key_hash"]]
                and not state.get("paused") and not state.get("busy") and not plugin.storage_error
                and plugin.watch_key_matches() and cfg["enabled"] and cfg["heartbeat_enabled"]
                and cfg["mode"] == "agent" and not binding.get("group_id")
                and not in_quiet_hours(cfg["quiet_start"], cfg["quiet_end"], clock())
                and 0 <= clock() - now < 60)

    if not current():
        return False
    if "wake_at" not in plan:
        cfg = plugin._settings()
        if not has_wake_quota(state["idle_count"], cfg["max_idle_wakes_per_day"]):
            return False
        state["wake_count"] += 1
        state["idle_count"] += 1
        plan["retry_at"] = now + 900
        plugin._save()
        try:
            minutes = await asyncio.wait_for(decide(plugin, binding, result, record, now), 20)
            if not current() or not set_deadline(plan, minutes, now):
                raise ValueError("No current sleep choice")
        except Exception as exc:
            logger.warning("[鱼世界] 起床时间暂未选定（%s）", type(exc).__name__)
            return False
        plan.pop("retry_at", None)
        logger.info("[鱼世界] 已自主选择起床时间，%d 分钟后", minutes)
        # Recheck the live activity after model I/O before acting, even for "now".
        if minutes == 0:
            record.pop("slot", None)
        return False

    if type(plan["wake_at"]) not in (int, float) or not plan.get("started", plan.get("observed")):
        record.pop(PLAN)
        return False
    if now < plan["wake_at"]:
        return False
    # Consume the authorization durably before transport. If the result is
    # unknown, require a fresh observation and a new decision, never replay it.
    tool = plugin.context.get_llm_tool_manager().get_func("world_do")
    if not isinstance(tool, MCPTool) or not tool.active or tool.mcp_server_name != "fish-world":
        return False
    plan.pop("wake_at")
    plan["retry_at"] = now + 900
    plugin._save()
    try:
        receipt = await asyncio.wait_for(tool.call(ContextWrapper(context=None, tool_call_timeout=8), id="wake"), 9)
        if not current() or receipt_text(tool, receipt).split("\n", 1)[0].strip() != "你醒了，起来了。":
            raise ValueError("No confirmed wake")
    except Exception as exc:
        logger.warning("[鱼世界] 自主起床未确认（%s）", type(exc).__name__)
        return False
    plan["confirmed"] = True
    record.pop("slot", None)
    logger.info("[鱼世界] 已确认自主起床")
    return True
