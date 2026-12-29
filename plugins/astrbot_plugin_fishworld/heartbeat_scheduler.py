"""Schedule native observations independently of notification polling and model turns."""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import re
import time

from astrbot.api import logger
from astrbot.core.agent.mcp_client import MCPTool

from . import board, fishing, heartbeat_pace, hosting, sleep_choice, wording_trial
from .core import BEIJING, COMPLETION_KINDS, MAX_SEEN, day_at, has_wake_quota, in_quiet_hours
from .heartbeat_pace import INTERVAL
from .heartbeat_world import EXCERPT_LIMIT, overview_minute, overview_text, read_overview, sleeping, unread, unread_rows
from .plans import missed_plans, select_plans


def active(cfg, state):
    binding = state.get("binding")
    return bool(cfg.get("heartbeat_enabled") and cfg["mode"] == "agent" and binding
                and not binding.get("group_id") and state["cursor"] and not state["paused"])


def daily_counts(record, now):
    counts = record.get("counts")
    if isinstance(counts,dict) and counts.get("day") == day_at(now):
        return counts
    return {"day":day_at(now), "observations":0, "admissions":0, "shares":0}


def count_event(record, now, kind, wake_id=None):
    counts = daily_counts(record, now)
    if wake_id is not None:
        key = kind + "_recent"
        recent = counts.get(key, [])
        if wake_id in recent:
            return False
        counts[key] = [*recent[-31:], wake_id]
    counts[kind] += 1
    record["counts"] = counts
    return True


def dated_speech(speech, observed):
    header, sep, quote = speech.partition("\n")
    day = datetime.fromtimestamp(observed, BEIJING).date()
    relative = re.search(r"(?<=[，,])(\s*)(今天|昨天|前天)(?=\s)", header)
    if relative:
        days = ("今天", "昨天", "前天").index(relative[2])
        header = header[:relative.start(2)] + (day - timedelta(days=days)).isoformat() + header[relative.end(2):]
    return header + sep + quote


def speech_key(speech, observed):
    return hashlib.sha256(dated_speech(speech, observed).encode()).hexdigest()


def mark_delivered(record, received):
    keys = [speech_key(item["text"], item["at"]) for item in received]
    record["seen"] = list(dict.fromkeys([*record.get("seen", []), *keys]))[-MAX_SEEN:]


def collect_unread(record, result, observed):
    """A native overview can mark messages seen, including a read made to validate a move."""
    inbox = list(record["inbox"])
    known = set(record.get("seen", ()))
    known.update(speech_key(item["text"], item["at"]) for item in inbox)
    rows = unread_rows(result)
    if rows:
        local = datetime.fromtimestamp(observed, BEIJING)
        clock = overview_minute(overview_text(result), local) or local
        for row in rows:
            speech = dated_speech(row, clock.timestamp())
            key = speech_key(speech, observed)
            if key not in known:
                inbox.append({"at": observed, "text": speech})
                known.add(key)
    count_only = not rows and unread(result)
    pending = record.get("pending_count", False) or count_only and not record.get("count_seen", False)
    return inbox, count_only, pending


def pending_prompt(inbox, result, now):
    if not inbox:
        return ""
    snapshot = overview_text(result)
    # A short overview reaches the model intact. Older messages and messages
    # missing from a clipped overview need their own attributed copy.
    local = datetime.fromtimestamp(now, BEIJING)
    visible = ({dated_speech(speech, now) for speech in unread_rows(result)}
               if len(snapshot) <= EXCERPT_LIMIT and snapshot.startswith(local.strftime("%m-%d")) else set())
    rows = []
    for item in inbox:
        speech = dated_speech(item["text"], item["at"])
        if speech not in visible:
            rows.append({"首次观测时间": datetime.fromtimestamp(item["at"], BEIJING).strftime("%Y-%m-%d %H:%M"),
                         "鱼友原话": speech})
    if not rows:
        return ""
    return ("\n这些鱼友消息之前读到，此刻才交给你。标题是鱼友发言时间，原话里的“明天”从发言当天算。"
            "首次观测时间只表示你何时看到这条消息。\n"
            + json.dumps(rows, ensure_ascii=False).replace("<", "\\u003c"))


def may_receive(dialogue, event):
    star = getattr(dialogue, "star_cls", None) if getattr(dialogue, "activated", False) else None
    if not star or not callable(getattr(star, "prefetch_world_now", None)):
        return False
    try:
        return star.config.get("generation_contract", True) and star.selected(star.identity(event))
    except (AttributeError, ValueError):
        return False


def has_native_access(request):
    tools = getattr(request, "func_tool", None)
    tool = tools.get_tool("world_now") if tools else None
    return (isinstance(tool, MCPTool) and tool.mcp_server_name == "fish-world"
            and tool.mcp_tool.name == "world_now" and tool.active)


async def growth_section(context, subject=""):
    """Read the dialogue plugin's global view without a QQ turn or a model call."""
    meta = context.get_registered_star("dafeiyu_dialogue")
    dialogue = getattr(meta, "star_cls", None) if getattr(meta, "activated", False) else None
    enabled = getattr(dialogue, "growth_enabled", None)
    if not callable(enabled) or not enabled():
        return ""
    profile = await dialogue.growth_profile()
    current = context.get_registered_star("dafeiyu_dialogue")
    if not getattr(current, "activated", False) or getattr(current, "star_cls", None) is not dialogue or not enabled():
        return ""
    from dafeiyu.dialogue.self_context import foreground
    state=foreground(profile.get("global") or {},subject,channel="world")
    if not state["version"]:state["tendencies"]=[]
    if not (state["tendencies"] or state.get("recent_feelings") or state.get("current_feelings") or state.get("旧经历线索")):
        return ""
    body = json.dumps(state, ensure_ascii=False).replace("<", "\\u003c")
    return ("\n<!-- BEGIN_FISHWORLD_GLOBAL_TENDENCIES -->\n"
            "选择活动、和鱼友相处或想分享近况时，结合眼前环境、心情和约定，自行考虑哪些倾向适用。"
            "current_feelings 是仍有余温的感受，recent_feelings 是过去的反应，可以改变。"
            "旧经历线索可以让你想起以前的选择和当时想法。常做可能只是需要，中断不等于不喜欢。"
            "可以沿用经验、探索没尝试过的事、改变打算或休息。要不要分享、分享什么由你决定。"
            "世界现状、待办顺序和工具权限照旧；倾向不能证明活动已经发生。\n"
            + body + "\n<!-- END_FISHWORLD_GLOBAL_TENDENCIES -->")


def attach_native_snapshot(request, snapshot, instruction):
    from .heartbeat_world import bounded_overview
    text = bounded_overview(snapshot["result"])
    if not text:
        return False
    compact = snapshot.get("city_delta")
    if compact and len(compact)<len(text):
        text = compact
    body = json.dumps({"tool":"world_now","result":text},ensure_ascii=False).replace("<","\\u003c")
    section = "\n<!-- BEGIN_FISHWORLD_HEARTBEAT -->\n" + instruction + "\n" + body + "\n<!-- END_FISHWORLD_HEARTBEAT -->"
    if section not in (request.system_prompt or ""):
        request.system_prompt = (request.system_prompt or "") + section
    return True


def native_receipt(tool, result):
    return bool(native_receipt_text(tool, result))


def native_receipt_text(tool, result):
    if getattr(tool, "mcp_server_name", None) != "fish-world" or result is None:
        return ""
    if isinstance(result, dict):
        parts, error, meta = result.get("content", []), result.get("isError"), result.get("_meta")
    else:
        parts, error, meta = getattr(result, "content", []), getattr(result, "isError", False), getattr(result, "meta", None)
    if error or (meta or {}).get("dafeiyu_local_action_notice"):
        return ""
    text = result if isinstance(result, str) else next((
        (p.get("text") if isinstance(p, dict) else getattr(p, "text", "")) for p in (parts or ())
        if (p.get("type") if isinstance(p, dict) else getattr(p, "type", "")) == "text"), "")
    if not isinstance(text, str) or text.lstrip().lower().startswith(("[e_", "error:", "错误：", "错误:")):
        return ""
    return text.strip()


async def tick(plugin, cfg, now):
    """The caller holds the poller's lock through observation and queue reservation."""
    store = plugin.store
    state = store.data
    binding = state["binding"]
    scope = [binding["umo"], state["key_hash"]]
    record = state.get("heartbeat") or {}
    if record.get("scope") != scope:
        record = {"scope": scope, "inbox": []}
    elif wording_trial.KEY in record and not wording_trial.current(state, now):
        record.pop(wording_trial.KEY)
    slot = int(now // INTERVAL)
    cast = fishing.current(state, scope, now)
    new_slot = slot != record.get("slot") or fishing.due(cast, now)
    planned=plugin._uses_plans(cfg)
    if planned and any(record.get("at",0)<t<=now for t in hosting.deadlines(state,record.get("at",0))):
        new_slot=True
    recovery=getattr(plugin,"mcp_recovery",None)
    from . import city_reconcile
    repaired=bool(recovery and getattr(recovery,"refresh",False) is True)
    if repaired:
        city_reconcile.request(state,now)
    refresh=repaired or city_reconcile.due(state,now)
    refresh_only=refresh and not new_slot
    if refresh:
        if getattr(plugin,"resident_link",None):
            plugin.resident_link.reset()
        # A transport repair is not a reason to invent an idle model turn.
        new_slot=True
    # Re-read world_now on the first poll crossing her chosen time, even if
    # the five-minute slot has already been observed. Never rely on a cached sleep.
    alarm = (record.get(sleep_choice.PLAN) or {}).get("wake_at")
    if type(alarm) in (int, float) and record.get("at", 0) < alarm <= now:
        new_slot = True
        refresh_only = False
    plan_in_progress = plugin._active_plan_offer and time.monotonic() < plugin._active_plan_offer["deadline"]
    # A failed routine observation cannot postpone a newly arrived work
    # incident to the next five-minute slot. Retry the read, never the choice.
    work = next((r["id"] for r in state["pending"] if r["item"]["kind"]=="work"
                 and r["id"] not in record.get("offered", ())), None)
    work_due = work and (work != record.get("work_checked") or
                         record.get("status")=="failed" and now-record.get("at",now)>=20)
    # An owner chat or image request can keep its own plan offer alive for
    # minutes. It does not own the city's expiring job. The poller's lock and
    # busy reservation still serialize actual world wakes.
    if work and (record.get("status")!="failed" or work_due):
        plan_in_progress=False
    if not new_slot:
        if (plan_in_progress or record.get("status")=="quiet"
                or record.get("status") in ("sleeping","failed","unavailable") and not work_due
                or now < plugin.next_delivery
                or not has_wake_quota(state["wake_count"], cfg["max_wakes_per_day"])):
            return

    agent, notify = store.choose(cfg, now)
    mail = getattr(plugin, "tool_mail", None)
    ready_mail = mail.available(record, now) if mail else record["inbox"]
    if mail and mail.visible:
        agent = [row for row in agent if not mail.receiving(record, row)]
        notify = [row for row in notify if not mail.receiving(record, row)]
    due, signals = [], []
    waiting = heartbeat_pace.waiting(record.get("pace"), now)
    review=False
    if planned and plugin._plan_can_wake(cfg, now):
        # A time-sensitive shift gets its own turn. The household reminder stays pending.
        working=any(r["item"]["kind"]=="work" for r in agent)
        review=bool(new_slot and not working and not refresh_only and hosting.due_reviews(state,now))
        candidates=hosting.pending(state)
        if working:candidates=[p for p in candidates if not hosting.is_meal(p)]
        idle_opportunity = (new_slot and not refresh_only and not waiting
                            and has_wake_quota(state["idle_count"], cfg["max_idle_wakes_per_day"]))
        due, signals = select_plans(
            candidates, state["pending"], now, joining=bool(agent) or idle_opportunity,
            wake_kinds=cfg["wake_kinds"] & cfg["event_kinds"], wake_rows=agent,
        )
    offered = [] if new_slot else record.get("offered", [])
    fresh_mail = any(m.get("tool_mail") and m["tool_mail"] not in offered for m in ready_mail)
    if not new_slot and not fresh_mail and not any(row["id"] not in offered for row in (*agent, *due)):
        return

    board_rows = [row for row in agent if row["item"]["kind"] == "board"]
    link = getattr(plugin, "resident_link", None)
    if link and (fishing.due(cast,now) or due or record.get("unconfirmed_wake")
                 or any(r["item"]["kind"] in {"work","board","cards","done","arrive","doorbell"}
                        for r in (*agent,*notify,*signals))):
        link.reset()
    result = await read_overview(plugin, binding, full=True) if board_rows or review or refresh else await read_overview(plugin, binding)
    observed = time.time()
    if (state is not store.data or state["binding"] is not binding or state["key_hash"] != scope[1]
            or not active(cfg, state)):
        return
    if repaired:
        # Transfer responsibility only after a bound observation. The durable
        # marker, not the polling loop, handles another failed read.
        recovery.refresh=False
    if refresh:
        logger.info("[city-recovery] observation=%s pending=%d gap=%d",
                    "ready" if result is not None else "unavailable",len(state["pending"]),
                    city_reconcile.marker(state).get("gap",0))
    if refresh or result is not None:
        city_reconcile.observed(state,observed,result is not None)
    # Charge a slow boundary-crossing observation to the slot and day it
    # actually reached. The same snapshot can satisfy a coincident timer.
    slot = int(observed // INTERVAL)
    store.roll_day(observed)
    if result is not None:
        count_event(record, observed, "observations")
        if board_rows:
            position = board.current_turn(overview_text(result))
            if position is None or record.get("board_handled") == position.key or board.submitted(state, scope, position):
                # The owner may already have played this turn from QQ, or withdrawn the invitation.
                store.consume(board_rows)
                agent = [row for row in agent if row["item"]["kind"] != "board"]
            elif not position.invitation and not position.stones:
                # A partial page establishes whose turn it is, but can't justify a move.
                offered = list(dict.fromkeys([*offered, *(row["id"] for row in board_rows)]))
                agent = [row for row in agent if row["item"]["kind"] != "board"]
    # An overview can mark native speech as seen. Save the first read, even when
    # sleep, quiet hours or the budget postpones the turn that can receive it.
    inbox, has_count_only, live_message = collect_unread(record, result, observed)
    missed = missed_plans(hosting.pending(state), now) if planned else []
    signals.extend(row for row in state["pending"] if row["item"]["kind"] in COMPLETION_KINDS
                   and row["item"]["kind"] not in cfg["event_kinds"])
    # The read itself can carry the first copy of a new message.
    ready_mail = mail.available({"inbox":inbox}, observed) if mail else inbox
    idle = not (agent or notify or due or review or missed or ready_mail or live_message or (waiting and signals))
    reason = ""
    if result is None or observed < plugin.next_delivery:
        reason = "failed"
    elif plan_in_progress:
        reason = "busy"
    elif in_quiet_hours(cfg["quiet_start"], cfg["quiet_end"], observed):
        reason = "quiet"
    elif not has_wake_quota(state["wake_count"], cfg["max_wakes_per_day"]):
        reason = "quota"
    previous_inbox = record["inbox"]
    record.update(at=observed, slot=slot, status=reason or "observed", inbox=inbox,
                  offered=offered, pending_count=live_message and not inbox, count_only=has_count_only,
                  count_seen=has_count_only and record.get("count_seen", False))
    if work:
        record["work_checked"]=work
    else:
        record.pop("work_checked",None)
    state["heartbeat"] = record
    fishing_wait, fishing_note = fishing.observe(state, cast, result, observed)
    if fishing_note:
        record.pop("pace", None)
    asleep = result is not None and sleeping(result)
    if result is not None and not asleep:
        record.pop(sleep_choice.PLAN, None)
    if not reason and asleep:
        record.pop("pace", None)
        record["status"] = "sleeping"
        plugin._save()  # Keep the inbox intact across provider or wake failures.
        woke = await sleep_choice.check(plugin, binding, result, record, observed, time.time, native_receipt_text)
        reason = "woke" if woke else "sleeping"
    if not reason:
        # A native read may have consumed new speech even if the notebook fails to open next.
        if len(inbox) != len(previous_inbox) or has_count_only:
            plugin._save()
        heartbeat_pace.observe(record, result, observed)
        task_prompt, tasks = plugin.heartbeat_prompt_for(binding, observed, cfg, overview=result)
        task_prompt += fishing_note
        task_prompt += heartbeat_pace.resume_note(record,observed)
        p0 = {task["p0_key"]: task["due"] for task in tasks if "p0_key" in task}
        # Anchor dates at observation, but keep new/due tasks pending until a turn accepts them.
        presented = set(record.get("p0_seen", ())).intersection(p0)
        record.update(p0=p0, p0_seen=sorted(presented))
        last_seen = record.get("p0_seen_at", 0)
        urgent = bool(p0.keys() - presented) or any(
            due_at is not None and last_seen < due_at <= observed for due_at in p0.values())
        idle = idle and not urgent
        stale_board_only = board_rows and not new_slot
        continuing = record.get("pace") and not record.get("unconfirmed_wake")
        # Contact timing belongs to the QQ delivery policy. A recent chat
        # must not silence the independent world heartbeat.
        if idle and (stale_board_only or continuing or fishing_wait or refresh_only and not fishing_note):
            reason = "continuing"
        elif idle and not has_wake_quota(state["idle_count"], cfg["max_idle_wakes_per_day"]):
            reason = "quota"
    record["status"] = reason or "observed"
    plugin._save()
    if reason:
        if reason != "busy":
            plugin.heartbeat_rest(binding, observed, reason)
        return

    # The wake list controls urgency. Ordinary subscribed events join the
    # private world turn without implicitly forwarding them to the owner's QQ.
    batch = list({row["id"]: row for row in (*agent, *notify, *signals)}.values())
    plugin._dispatch(cfg, observed, batch, idle=idle, due=due, missed=missed,
                     heartbeat=(result, record, task_prompt, tasks))
    plugin.delivery_failures = 0
