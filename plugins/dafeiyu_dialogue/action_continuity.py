"""Make autonomous FishWorld calls reflect the activity and social option the fish chose."""
import asyncio
from dafeiyu.dialogue.free_expression import fact, plain
from dafeiyu.runtime import diagnostics as reply_diag
from dafeiyu.runtime.flow import private_message
from dafeiyu.memory.owner_days import ORIGIN as OWNER_ORIGIN
import copy
import hashlib
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time
from collections import deque
from contextlib import closing
from datetime import timedelta
from functools import partial

from mcp.types import CallToolResult, TextContent

from .experience import tool_started
from .current_activity import ActivityView, ADDITIVE, FOOTER, clock_at
from . import garment_orders, owner_orders, locker, companion_scene, meeting_eta, meal_receipts, recent_activity, shift_work, speech_receipt, takeaway, turn_audit
from .live_progress import fresh
from .route_receipts import ROUTE, current_route, fish_tool, set_request_id
from .world_activity import add_packet, fish_for, raw_text
from .world_choices import IDENTIFIER, NativeMenu, PublicMap, PLACE_ALIASES
from . import home_tidy, world_attempts, world_precheck
from dafeiyu.world.action_checks import Conditions
from dafeiyu.world.availability import Evidence, evidence
from dafeiyu.world import event_receipts
from dafeiyu.world import shared_actions, drink_receipts
from dafeiyu.world.wardrobe import Wardrobe
from .trade_memory import ownership_time
from .world_observation import binding_scope, personal_fields
from dafeiyu.life import vehicle_trades
from dafeiyu.world.experience_context import Experience
from .world_receipts import COMMANDS, LABELS, ledger_for
from . import peer_language, peer_plans
from .action_state import (
    ActionMemory,
    CHOSEN,
    CLAIM,
    DAY_TERMINAL,
    FIELDS,
    HYPOTHETICAL,
    ID_AT,
    JOIN,
    KEY,
    LOCAL,
    LODGING,
    OUTING,
    PEER,
    QUESTION,
    RECENT,
    RIDE,
    SINGLE,
    StatusReads,
    before_read,
    begin,
    failed,
    inventory,
    is_local,
    local_note,
    observe,
    owner_progress,
    record_body,
    still_bound,
)
from .action_wording import (
    apply_owner_order,
    companion_wording,
    crew_wording,
    formal_question,
    inspection,
    order_wording,
    prepare_companions,
    prepare_owner_order,
    private_action_turn,
    referred,
    speech_wording,
    verified_outfit,
)


async def immediate_now(turn,tool,context,/,**args):
    # Also cover runners which copied the arguments before the event hook.
    shared_actions.read_now(turn,args)
    mem=turn["memory"]
    if note:=evidence(mem).rate(time.time()):return local_note(note)
    version=mem.revision
    cursor=args.get("after")
    waiting=turn.get("resume_on") and cursor and set(args)=={"after"} and version==turn.get("wait_rev")
    if waiting and turn.get("empty_cursor")== (version,cursor):
        return local_note("相同进度的上次查看没有变化，后台还在等通知。可把要做的事写入待办直接结束，或继续做其他事；需核实新现场可直接查看。")
    reads=turn.get("status_reads")
    result=await reads.fetch(tool,context,args) if reads else await tool.call(context,**args)
    if waiting and version==mem.revision:
        raw=raw_text(result).strip()
        if ("\n" not in raw and raw.startswith("—— 现在") and not failed(result)
                and re.search(r' · \d+\s*(?:秒|分钟)里没有新的(?:变化|消息)? · after[:：]',raw)):
            turn["empty_cursor"]=version,cursor
        else:
            turn.pop("empty_cursor",None)
    return result


async def current_view(plugin,event,turn):
    # A status claim, a formal invitation, or a stale suspected duplicate can
    # use the watch-only view. Ordinary conversation does not need a lookup.
    m=turn["memory"]
    cached=turn["checked"]
    if cached and cached[0]==m.revision and time.monotonic()-cached[1]<8:
        return cached[2]
    version=m.revision
    start=time.monotonic()
    view=await current_route(plugin.context,event,m.identity[0],details=True)
    if not still_bound(plugin,event,turn) or version!=m.revision:
        return None
    now=time.time()
    for peer in crew_ids(view) or ():
        row=m.recent(peer,now)
        if row and row[0] in ("pending","unknown"):
            m.save(peer,"joined",row[1],now)
    turn["checked"]=(version,start,view)
    return view


def crew_ids(view):
    if not view or "crew" not in view:
        return None
    return {m[1] for name in view["crew"] if (m:=PEER.fullmatch(name))}


async def invite(plugin,event,turn,original,context,args,peer):
    mem=turn["memory"]
    where=await current_view(plugin,event,turn)
    if not still_bound(plugin,event,turn):
        return local_note("本轮绑定已改变，这条邀请未发送。")
    now=time.time()
    place=(where or {}).get("text") or (mem.view.place if mem.view.fresh(now) else "")
    if not place or (where or {}).get("kind")=="trip" or "的路上" in place:
        return local_note("当前未确认能当面邀请的地点。这句话尚未发出；可核对 world_now，或选择普通消息。")
    if (where or {}).get("kind")=="home" or place in ("家","在家"):
        if LODGING.search(str(args.get("text") or "")):
            # A native overnight invitation is independent of travel/crew membership.
            return await original.call(context,**args)
        return local_note("在自己家 invite 表示留客过夜。本次没有发送；要约出门可以先用普通话约在门口。")
    peers=crew_ids(where)
    if peers is not None and peer in peers:
        return local_note("对方已经在当前结伴名单里，本次没有重复邀请。")
    row=mem.recent(peer,now)
    if row and row[0] in ("unknown","pending") and (not row[1] or row[1]==place):
        plugin.review_stats["world_invite_duplicates"]+=1
        return local_note("先前已发出邀请，正在等答复，本次没有再发。" if row[0]=="pending"
                          else "先前那次邀请的结果未确认，本次没有重发。可先查往来或当前结伴名单。")
    if mem.view.fresh(now) and mem.view.place==place and peer in mem.view.away:
        return local_note("现状写明这位鱼友已离开，此次邀请没有发送。可以另约见面或继续自己的事。")
    # A lost response after a send is ambiguous. Reserve before dispatch and do
    # not let a transport reconnect silently replay a quota-consuming invite.
    client=original.mcp_client
    if client.session is None:
        turn["said"][peer]="unsent"
        return local_note("连接暂时不可用，这条邀请未发送。")
    try:
        reserved=mem.save(peer,"unknown",place,now,reserve=True)
    except (OSError,sqlite3.Error):
        return local_note("本次暂时无法核对重复邀请，这句话没有发送。")
    if not reserved:
        plugin.review_stats["world_invite_duplicates"]+=1
        return local_note("同一位鱼友的邀请还在处理中，本次没有重复发送。")
    try:
        reply=await client.session.call_tool(name=original.mcp_tool.name,arguments=args,
                                            read_timeout_seconds=timedelta(seconds=context.tool_call_timeout))
    except Exception:
        return local_note("这次邀请没有收到回执，可能已送出。先核实对方的状态，暂不重复发送。")
    if not still_bound(plugin,event,turn):
        return local_note("绑定已变化，本轮无法确认邀请结果。")
    text=raw_text(reply)
    if failed(reply):
        if re.match(r"^\[E_(?:RULE|UNKNOWN|FORMAT|RATE|AUTH|SUSPENDED)\]",text.lstrip()):
            mem.save(peer,"unsent",place,now)
    elif re.search(r"(?m)^你邀请.{1,10}跟你结伴出去逛|(?m:^你(?:邀|留).{0,20}(?:住下|过夜))",text):
        mem.save(peer,"pending",place,now)
    turn["said"][peer]=mem.recent(peer,now)[0]
    return reply


async def travel(plugin,event,turn,tool,context,args):
    mem=turn["memory"]
    leave=args.pop("depart_without_waiting",False) is True or args.get("alone") is True
    now=time.time()
    recent={p:row for p in mem.invites if (row:=mem.recent(p,now)) and row[0]=="pending"}
    if not args.get("by") or not recent:
        return await dispatch(plugin,event,turn,tool,context,args)
    view=await current_view(plugin,event,turn)
    if not still_bound(plugin,event,turn):
        return local_note("绑定已改变，本轮没有出发。")
    current=(view or {}).get("text") or (mem.view.place if mem.view.fresh(now) else "")
    crew=crew_ids(view)
    waiting=[p for p,row in recent.items() if row[1]==current and p not in (crew or set())
             and not (mem.view.fresh(now) and mem.view.place==current and p in mem.view.away)]
    if waiting and not leave:
        return local_note("已发出的结伴邀请还没查到对方入队。本次没有出发。想同行可以等答复；决定先走可选 depart_without_waiting=true，会保留已有的同伴。")
    result=await dispatch(plugin,event,turn,tool,context,args)
    if still_bound(plugin,event,turn) and not failed(result) and re.match(r"^好的[。，].{0,30}出发",raw_text(result)):
        for p in waiting:
            mem.save(p,"left",current,time.time())
    return result


async def completed_stock_note(plugin,event,turn,action,now):
    if not turn["auto"] or not isinstance(action,str):
        return None
    prior=ledger_for(plugin).last_inventory_action(plugin.context,event,action,now)
    if not prior:
        return None
    key=next((action[len(p):] for p,kind in COMMANDS if kind==prior.action and action.startswith(p)),"")
    if not key:
        return None
    mem=turn["memory"]
    checked=turn.get("stock_check")
    if not checked or checked[0]!=mem.revision or time.monotonic()-checked[1]>=8:
        from .world_outing import read_world
        revision=mem.revision
        f=dict(tools=turn.get("tools"),context=plugin.context,event=event,scope=mem.identity[0])
        raw=await read_world(f,"world_profile",{})
        if not still_bound(plugin,event,turn) or revision!=mem.revision:
            return local_note("本轮状态已改变，重新查看后再决定。")
        checked=turn["stock_check"]=(revision,time.monotonic(),inventory(raw))
    entries=checked[2]
    name=re.sub(r"^\d+\s+\S\s*","",prior.item)
    if entries is None:
        return None
    current=next((entry for entry in entries if key in entry.split()),None)
    if current:
        version,shown=turn.get("shown_stock",(None,set()))
        if version!=mem.revision:
            shown=set()
        if current in shown:
            return None
        shown.add(current)
        turn["shown_stock"]=(mem.revision,shown)
        return local_note(f"之前已{LABELS[prior.action]}{prior.item}。当前库存列着「{current}」。这次还没动，你可以重新决定是否处理。")
    if name and any(name in entry for entry in entries):
        return None  # A display-only item may be the same stock.
    return local_note(f"{prior.when[11:]} 已{LABELS[prior.action]}{prior.item}。刚查过自己的库存，当前没有这件物品。")


def current_menu(turn, now):
    snapshot = turn.get("menu")
    if snapshot and snapshot[0] == turn["memory"].revision and 0 <= now - snapshot[1] <= 90:
        return snapshot[2]


async def read_order_view(plugin, event, turn):
    from .world_outing import read_world
    mem = turn["memory"]
    rev = mem.revision
    if evidence(mem).rate(time.time()):return "",None,None
    raw = await read_world(dict(tools=turn.get("tools"), context=plugin.context, event=event,
                                scope=mem.identity[0]), "world_now", {"full": True})
    if rev==mem.revision and still_bound(plugin,event,turn):
        evidence(mem).observe("world_now",{},raw,time.time())
    view = ActivityView()
    now = time.time()
    header = []
    for line in raw.splitlines():
        if header and not line.startswith(("你在：","在做：","同时：","同行：","身体：","穿着：","自行车：","电动车：","钱包：","未读：","动态：")):
            break
        header.append(line)
    if not still_bound(plugin,event,turn) or rev != mem.revision or not view.snapshot("\n".join(header),now):
        return "", None, None
    # A hidden full overview can mark FishWorld speech as read. Hand it to
    # the same bound inbox used for an internal board read, before any action.
    fish = fish_for(plugin,event,mem.identity[0])
    if callable(getattr(fish, "remember_board_inbox", None)):
        async with fish.lock:
            if not still_bound(plugin,event,turn) or rev != mem.revision or fish_for(plugin,event,mem.identity[0]) is not fish:
                return "", None, None
            fish.remember_board_inbox(mem.identity[0], CallToolResult(content=[TextContent(type="text",text=raw)]),now)
    menu = NativeMenu(raw, full=True)
    mem.view.snapshot(raw, now)
    mem.checks.snapshot(raw,menu,now)
    turn["feast_slot"]=event_receipts.invitation(raw,now)
    evidence(mem).overview(raw,now)
    turn["native_overview"] = (rev,raw)
    if callable(getattr(fish,"kitchen_receipt",None)):
        fish.kitchen_receipt(event,"world_now",{},raw)
    turn["menu"] = (rev, now, menu, set())
    turn["work_view"] = (rev, now, shift_work.WorkView.from_now(raw,now))
    record_body(turn,menu,view)
    return raw, view, menu


def current_overview(event, turn):
    cached = turn.get("native_overview")
    if cached:
        return cached[1] if cached[0] == turn["memory"].revision else ""
    snapshot = event.get_extra("fishworld_heartbeat_snapshot") or {}
    return raw_text(snapshot.get("result")) or event.get_extra("dafeiyu_prefetched_world_now") or ""


async def call_once(tool, context, args):
    # MCPTool.call reconnects and retries a closed stream. With a lost response
    # that retry could be a second mutation before the caller sees the error.
    # These writes deliberately bypass the reconnect wrapper. Count the
    # attempt in the same rolling window as ordinary reads, exactly once.
    traffic=home_tidy.recent_calls(tool)
    if traffic is not None:traffic.record()
    result=await tool.mcp_client.session.call_tool(name=tool.mcp_tool.name, arguments=args,
                                                  read_timeout_seconds=timedelta(seconds=context.tool_call_timeout))
    if traffic is not None:
        try:traffic.response(result)
        except (AttributeError,TypeError,ValueError):pass
    return result


def shift_schedule(event, turn, fish, now):
    mem = turn["memory"]
    state = fish.store.data
    plans = state.get("world_plans",()) if fish.config.get("plan_wakes",False) else ()
    ctx = event.get_extra("dafeiyu_private_handover") or {}
    meetings = ()
    if (ctx.get("binding"),ctx.get("epoch"))==mem.identity:
        meetings = ctx.get("shift_meetings",())
    book = getattr(mem,"event_receipts",None)
    return state,plans,meetings,book.upcoming(now) if book else ()


def meal_shift_conflict(event, turn, fish, raw, place, now):
    if event.get_extra("fishworld_due_p0") or event.get_extra("fishworld_plan_reminders", ([],[]))[0]:
        return "已有到时的安排。"
    route = turn["memory"].checks.route
    if route.seen<=now<route.eta:
        return "目前仍在赶路，先核实到达情况。"
    schedule = shift_schedule(event,turn,fish,now)
    if not schedule[2] and event.get_extra("dafeiyu_confirmed_meetings"):
        return "已有临近的见面约定。"
    return shift_work.conflict(raw,place,now,*schedule)


def shift_choices(plugin, event, turn, now, *, initial=False):
    """Only the current autonomous choice sees the comparison. No new tool calls."""
    mem = turn["memory"]
    view = mem.view
    if (not turn.get("track_pay") or event.get_extra(KEY) is not turn or not view.fresh(now) or view.running
            or event.get_extra("fishworld_manual_wake") or mem.checks.route.seen<=now<mem.checks.route.eta
            or world_precheck.stopped(turn,event) or not still_bound(plugin,event,turn)):
        return ""
    if not initial and not turn.get("show_jobs"):
        return ""
    offers = {code:offer for code,(version,origin,seen,offer) in turn.get("job_quotes",{}).items()
              if version==mem.revision and origin==view.place and 0<=now-seen<=90}
    raw = current_overview(event,turn)
    local = shift_work.job_offer(raw)
    current = turn.get("work_view")
    if (local and current and current[0]==mem.revision and 0<=now-current[1]<=90
            and personal_fields(raw).get("你在")==view.place):
        here = shift_work.job(view.place,"",local,True,vacancy=world_precheck.vacancy(local))
        if here and (here.unavailable or here.price is not None or not any(o.shop==view.place for o in offers.values())):
            offers = {code:o for code,o in offers.items() if o.shop!=view.place}
            offers[""] = here
    if not offers:
        return ""
    fish = fish_for(plugin,event,mem.identity[0])
    if not fish:
        return ""
    schedule = shift_schedule(event,turn,fish,now)
    note = shift_work.compare(offers.values(),mem.shift_work.earnings,now,schedule)
    if event.get_extra("fishworld_due_p0") or event.get_extra("fishworld_plan_reminders", ([],[]))[0]:
        note += "\n已有到时的安排。"
    if not schedule[2] and event.get_extra("dafeiyu_confirmed_meetings"):
        note += "\n已有临近的见面约定。"
    return note


def live_progress(plugin, event, turn):
    activity = world_precheck.live_hint(plugin,event,turn)
    jobs = shift_choices(plugin,event,turn,time.time())
    return "\n".join(s for s in (activity,jobs) if s)


async def dispatch(plugin, event, turn, tool, context, args):
    """Last check after every awaited lookup, immediately before the native write."""
    mem = turn["memory"]
    action = args.get("id", "")
    menu = current_menu(turn,time.time())
    kind = "travel" if tool.name == "world_go" else "meal" if owner_orders.is_meal(action,menu) else ""
    if kind:
        turn.setdefault("attempted",set()).add(kind)
    if turn["auto"] and kind == "meal":
        if not menu or not menu.body and (mem.last_body in owner_orders.FULL or owner_orders.blocked(turn.get("order"),"meal")):
            _, _, menu = await read_order_view(plugin,event,turn)
        body = menu.body if menu and menu.body else mem.last_body
        if body in owner_orders.FULL:
            return local_note("鱼世界上次核实的身体状态是吃撑了。这次没点餐，可以等饿了再吃。")
    if not still_bound(plugin,event,turn):
        return local_note("绑定已变化，这次动作没有发出。")
    mark = turn.get("order")
    if owner_orders.blocked(mark,kind) and not (turn.get("managed",{}).get("context") is context and mark[2] == kind):
        return local_note("本人刚叫停了这件事，这次没有发出新动作。之前已开始的活动要看现状。")
    if kind == "travel" and mark and args.get("by"):
        replacement = turn.get("travel_mode") or mark[0].replacement
        if replacement:
            turn["travel_mode"] = replacement
            if args["by"] != replacement:
                return local_note("本人已经改选了出行方式，这次没有按另一种方式下单。")
    managed = turn.get("managed")
    if managed and tool.name == "world_do":
        if managed.get("context") is not context or managed.get("action") != action or managed.get("rev") != mem.revision:
            return local_note("这轮按本人刚确认的物品或停止选项办理，结果见本轮回执。")
        if mark and (mark[1] < mark[0].stopped.get("travel",-1) or
                     mark[2] and (mark[2] not in mark[0].holding or mark[0].stopped.get(mark[2]) != mark[1])):
            return local_note("本人更新了安排，这步没有执行。")
    if tool.name == "world_do" and action == "work":
        if mem.view.fresh(time.time()) and any("打零工" in name or "上班" in name for name in mem.view.running):
            return local_note("这班已经开工了，可以继续处理班上的活。")
        fish = fish_for(plugin,event,mem.identity[0])
        row = fish.current_intention(event) if callable(getattr(fish,"current_intention",None)) else None
        planned = turn.get("resume_shift")
        anchored = shift_work.meal_anchor(row)
        if planned and (not row or row["id"] != planned):
            return local_note("之前答应的饭后安排已经更新。")
        if turn.get("shift_attempted") or anchored and row.get("attempted"):
            return local_note("这一班已经申请过，进度看鱼世界的上班回执和当前活动。")
        if anchored:
            meal = mem.recent_meal.step
            view = ActivityView()
            raw = current_overview(event,turn)
            if (not meal or not meal.finished or (meal.action,meal.start)!=(anchored["action"],anchored["start"])
                    or meal.finished > time.time() or not view.snapshot(raw,time.time())
                    or not shift_work.can_start(raw,view,anchored["place"]) or not mem.view.fresh(time.time())
                    or mem.view.place != view.place or mem.view.running
                    or mem.checks.route.seen<=time.time()<mem.checks.route.eta):
                return local_note("饭后这班还没核实可以开始，先看吃完的回执、现在的身体和招工情况。")
            if getattr(tool.mcp_client,"session",None) is None:
                return local_note("暂时连不上鱼世界，这次还没申请开班。")
            if turn["auto"] and (note:=meal_shift_conflict(event,turn,fish,raw,view.place,time.time())):
                if planned or not world_attempts.new_plan(turn.get("new_intent")):
                    event.set_extra("fishworld_shift_choice",row["id"])
                    return local_note(note+"未自动开班。可以改期，若另有安排仍决定现在上班，可用 repeat_for 说明。")
            revision = mem.revision
            if not await fish.change_meal_shift(event,row,reserve=True,remaining=shift_work.remaining(raw)):
                return local_note("饭后安排已经更新。")
            reserved = fish.current_intention(event)
            if (not still_bound(plugin,event,turn) or not reserved or reserved["id"]!=row["id"]
                    or not reserved.get("attempted")):
                return local_note("饭后安排或现场已更新，未提交开班。")
            if (revision!=mem.revision or not mem.view.fresh(time.time()) or world_precheck.stopped(turn,event)
                    or planned and (not fish._heartbeat_running(event,event.get_extra("fishworld_heartbeat_snapshot"))
                                    or meal_shift_conflict(event,turn,fish,raw,view.place,time.time()))):
                await fish.change_meal_shift(event,reserved,rejected=True)
                return local_note("安排有变化，未自动开班。")
            turn["shift_attempted"] = True
            if "request_id" in tool.parameters.get("properties",{}):
                args["request_id"] = "shift-" + shift_work.signature(row["id"],event.message_obj.message_id)[:36]
            try:
                reply = await call_once(tool,context,args)
            except Exception:
                return local_note("开班请求的结果还没核实，先看看鱼世界有没有在上班。")
            current = fish.current_intention(event)
            if current == reserved and still_bound(plugin,event,turn):
                raw = raw_text(reply)
                if shift_work.started(raw) and not failed(reply):
                    await fish.change_meal_shift(event,current)
                elif takeaway.definitive_rejection(raw):
                    await fish.change_meal_shift(event,current,rejected=True)
            return reply
    if tool.name == "world_do" and isinstance(action, str) and garment_orders.PRODUCT.fullmatch(action):
        return await garment_orders.purchase(plugin, event, turn, tool, context, args)
    if (tool.name == "world_do" and vehicle_trades.product(action) and args.get("count",1)==1
            and set(args)<= {"id","count","request_id"}):
        if getattr(tool.mcp_client,"session",None) is None:
            return local_note("暂时连不上鱼世界，这次还没提交交易。")
        ledger = ledger_for(plugin)
        if not ledger._bound(plugin.context,event,time.time()):
            return local_note("交易的会话绑定已变化。")
        memory = ledger.trades
        occasion = str(event.message_obj.message_id)
        human = turn.get("human","")
        new_order = not turn["auto"] and bool(re.fullmatch(
            r"(?:麻烦你|请你?|帮我|你)?(?:去)?(?:再买|另买|新买|再卖|重新买|再购)(?:一[辆把]|那[辆把])?"
            + vehicle_trades.product(action) + r"(?:吧|呀|谢谢)?[。！!]?",human.strip()))
        fish = fish_for(plugin,event,mem.identity[0])
        if callable(getattr(fish,"capture_trade_tasks",None)) and not event.get_extra("fishworld_trade_tasks"):
            fish.capture_trade_tasks(event,tool,args)
        # A fresh, explicit native ownership field can resolve a prior unknown
        # sale. A shop menu or a missing inventory field cannot establish this.
        raw_view = current_overview(event,turn)
        cleared = ownership_time(action,raw_view,time.time()) if new_order else 0
        note = memory.reserve(action,occasion,time.time(),new_order=new_order,ownership_at=cleared or 0)
        if note:
            return local_note(note)
        if "request_id" in tool.parameters.get("properties",{}):
            args.setdefault("request_id","trade-"+shift_work.signature(mem.scope_id,occasion,action)[:36])
        try:
            reply = await call_once(tool,context,args)
        except Exception:
            return local_note("这笔交易的回执还没收到，先核对库存和流水。")
        if still_bound(plugin,event,turn) and not is_local(reply):
            raw = raw_text(reply)
            trade = vehicle_trades.receipt(action,raw) if not failed(reply) else None
            if trade or takeaway.definitive_rejection(raw) or re.match(r"^\[E_(?:FUNDS|NOT_FOUND|BUSY)\]", raw):
                memory.finish(action,occasion,time.time(),trade)
            if trade and callable(getattr(fish,"settle_trade_tasks",None)):
                fish.settle_trade_tasks(event,tool,args,reply)
        return reply
    if kind=="travel" and not turn.get("skip_tidy"):
        destination=args.get("place")
        leaving=bool(args.get("by"))
        room_move=menu and destination in menu.local_places and destination in home_tidy.ROOMS
        if (leaving or room_move) and await home_tidy.prepare(plugin,event,turn,context,args,cold_only=not leaving):
            if (not still_bound(plugin,event,turn) or world_precheck.stopped(turn,event)
                    or owner_orders.blocked(mark,"travel")):
                return local_note("行程或绑定有变化，这次没有出发。")
            if leaving and mark and mark[0].replacement and mark[0].replacement!=args["by"]:
                return local_note("本人刚改选了出行方式，暂未出发。")
            if leaving and (note:=world_precheck.validate(turn,tool.name,args,time.time())):
                return local_note(note)
    return await world_attempts.submit(plugin,event,turn,tool,context,args)


async def resolve_argument(plugin,turn,name,args,now):
    field=FIELDS.get(name)
    value=args.get(field)
    if not isinstance(value,str) or not value:
        return value,""
    mem=turn["memory"]
    menu=current_menu(turn,now)
    if name=="world_do":
        if value in ("cook-", "做饭"):
            if menu:
                return menu.cooking_choice(args.get("name"))
            return value,"做饭要选具体菜。请先用 world_now(full=true) 查看厨房和菜谱，再选菜名或完整编号。"
        if menu:
            chosen,notice=menu.resolve(value,turn["menu"][3])
            if not notice and chosen.startswith("cook-") and "name" in args:
                named,note=menu.cooking_choice(args["name"])
                if named!=chosen:
                    return value,note or "菜名和编号需要指向厨房菜单上的同一道菜。请选定后只填完整编号。"
            return chosen,notice
        if value.startswith("cook-") and "name" in args:
            return value,"请先用 world_now(full=true) 核对菜名，做饭只填选中的完整编号。"
        if not IDENTIFIER.fullmatch(value) and value not in turn.setdefault("missing_menu",set()):
            turn["missing_menu"].add(value)
            return value,"按动作名选择需要今轮的现场菜单。可以先看 world_now，或填已知的原生编号。"
        return value,""
    if name=="world_go":
        if not args.get("by") and (value in home_tidy.ROOMS or menu and value in menu.local_places):
            return value,""
        if value not in PLACE_ALIASES and (IDENTIFIER.fullmatch(value) or not args.get("by") and not menu):
            return value,""
    fish=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
    group="places" if name=="world_go" else "regions"
    return await mem.public_map.resolve(getattr(fish,"session",None),group,value)


def effective_arguments(event,tool,arguments,result):
    # Post-action hooks must record the ID actually sent, including payment receipts.
    turn=event.get_extra(KEY)
    if not turn or getattr(tool,"_action_turn",None) is not turn:
        return arguments
    if tool.name=="world_update" and isinstance(arguments,dict) and "accessory_goal" in arguments:
        arguments={k:v for k,v in arguments.items() if k!="accessory_goal"}
    if tool.name=="world_go" and isinstance(arguments,dict):
        arguments={k:v for k,v in arguments.items() if k not in ("keep_items","skip_tidy")}
        continued=(getattr(result,"meta",None) or {}).get(RIDE)
        if continued in ("bike","ebike") and arguments.get("by")=="walk":
            arguments["by"]=continued
    if tool.name=="world_do" and isinstance(arguments,dict) and ("skip_tidy" in arguments or "also_carry" in arguments):
        arguments={k:v for k,v in arguments.items() if k not in ("skip_tidy","also_carry")}
    field="outfit" if tool.name == "world_update" else FIELDS.get(tool.name)
    if tool.name=="world_say":
        field="fish"
        if isinstance(arguments,dict) and isinstance(arguments.get("text"),str):
            actual=peer_language.render(arguments["text"])
            if actual!=arguments["text"]:arguments={**arguments,"text":actual}
    if tool.name == "world_do" and (getattr(result, "meta", None) or {}).get(SINGLE) and arguments.get("count") == 1:
        arguments = {k:v for k,v in arguments.items() if k != "count"}
    resolved=(getattr(result,"meta",None) or {}).get(CHOSEN)
    if (field and isinstance(resolved,list) and len(resolved)==2 and all(isinstance(s,str) for s in resolved)
            and arguments.get(field)==resolved[0]):
        arguments={**arguments,field:resolved[1]}
    if (tool.name=="world_do" and str(arguments.get("id","")).startswith("cook-")
            and "name" in arguments and not is_local(result)):
        return {key:value for key,value in arguments.items() if key!="name"}
    return arguments


def find_options(props):
    """Only the request-local copy of the city's search tool gets this option."""
    if "query" not in props or "also" in props:
        return
    props["also"] = {
        "type":"array", "items":{"type":"string","minLength":1,"maxLength":64}, "maxItems":4,
        "description":"还有别的叫法、相关商品或地点要一起找时，首词填 query，其他词一次放这里。按词返回原始结果，同一区域。也可以只查一个词或根据结果继续查。"
    }


async def find_related(plugin, event, turn, tool, context, args):
    """Collect independent native reads in one model step. Never batch actions."""
    more = args.pop("also", None)
    if more is None or more == []:
        return await tool.call(context, **args)
    first = args.get("query")
    if (not isinstance(more, list) or len(more) > 4 or any(
            not isinstance(q, str) or not q.strip() or len(q) > 64 or re.search(r"[\x00-\x1f]", q)
            for q in (first, *more))):
        return local_note("这次还没查询。query 填一个关键词，also 可带一到四个简短相关词，更多词可分次查。")
    terms = list(dict.fromkeys(q.strip() for q in (first, *more)))
    if len(terms) == 1:
        return await tool.call(context, **args)
    from astrbot.api import logger
    results = []
    started = time.monotonic()
    # Using the original MCP handle preserves its own reconnect, attached
    # mail and rate-limit handling. Serial reads also preserve cursor order.
    for q in terms:
        if not still_bound(plugin, event, turn) or (event.get_extra("dafeiyu_reply_delivery") or {}).get("expired"):
            return local_note("本轮已结束或绑定改变，请以新的现场为准。")
        try:
            item = await tool.call(context, **dict(args, query=q))
        except Exception:
            if not results:
                raise
            break
        if not still_bound(plugin, event, turn):
            return local_note("查询期间绑定已改变，请重新查。")
        body = raw_text(item)
        if not body or failed(item):
            if not results:
                return item
            break
        results.append(TextContent(type="text", text=f"【检索词 {q}】\n{body}"))
    count = len(results)
    if count < len(terms):
        results.append(TextContent(type="text", text="余下关键词未能确认，不代表没找到：" + "、".join(terms[count:])))
    logger.info("[city-search] requested=%d returned=%d elapsed_ms=%d", len(terms), count,
                round((time.monotonic()-started)*1000))
    return CallToolResult(content=results)


CARRY = re.compile(r"carry-[a-z][a-z0-9-]{0,56}")


async def carry_selected(plugin,event,turn,tool,context,first,more):
    """One decision, one independently checked native result per chosen item."""
    plan=[first]+more if type(more) is list else []
    if (not plan or any(type(row) is not dict or set(row)-{"id","count"}
            or not isinstance(row.get("id"),str) or not CARRY.fullmatch(row["id"])
            or type(row.get("count",1)) is not int or row.get("count",1)<1 for row in plan)
            or len({row["id"] for row in plan})!=len(plan)):
        return local_note("只可列不重复的 carry-物品编号和正整数数量。清单未执行。")
    results=[]
    mem=turn["memory"]
    # Never hold the action lock while moving on to the next item. A new
    # instruction, work incident, expiry or cancelled trip may intervene.
    start=time.monotonic()
    budget=max(0,float(getattr(context,"tool_call_timeout",10) or 10)-1)
    revision=mem.revision
    for row in plan:
        mark = turn.get("order")
        if (mem.revision!=revision or not still_bound(plugin,event,turn)
                or world_precheck.stopped(turn,event) or mem.tidy_cancelled!=turn.get("tidy_version")
                or mark and mark[0].stopped.get("travel",-1)>mark[1]
                or time.monotonic()-start>=budget):
            results.append("现场、安排或时间有变化，余下的物品未拿。")
            break
        result=await execute(plugin,event,turn,tool,context,revision,**row)
        if not still_bound(plugin,event,turn):
            return local_note("会话发生变化，已停止清单。")
        raw=raw_text(result)
        first_line=raw.partition("\n")[0]
        if is_local(result) or failed(result) or not re.match(r"^(?:好的[。，]\s*)?你带上了",first_line):
            if is_local(result) and first_line.startswith("这些已经全带在身上"):
                results.append(row["id"]+" 已全带上，本次没再拿。")
                continue
            results.append(row["id"]+" "+raw+"\n清单到此为止，余下未执行。")
            break
        # The outer result is local so the regular hook must not ascribe
        # all receipts to the first ID, or count a failed tail as a success.
        observe(plugin,event,tool,result,row)
        ledger_for(plugin).observe(plugin.context,event,tool,row,raw,False,time.time())
        results.append(row["id"]+" "+raw)
        if mem.revision!=revision+1:
            results.append("库存另有变化，余下的物品需重新核对。")
            break
        revision=mem.revision
    from astrbot.api import logger
    logger.info("[world-pack] selected=%d checked=%d",len(plan),len(results))
    return local_note("\n".join(results))


async def friend_action(plugin,event,turn,tool,context,/,**args):
    # A private read of the friend list can run inside the existing action lock.
    # Never acquire that lock recursively and never turn a lookup into a request.
    action=args.get('action')
    peer=PEER.fullmatch(str(args.get('fish','')))
    if action!='request' or not peer:
        result=await tool.call(context,**args)
        if still_bound(plugin,event,turn) and not failed(result):
            if action=='list':
                seen=raw_text(result)
                turn['friend_raw']=seen
                turn['friend_directory']=world_precheck.directory_labels(seen)
                for number in tuple(turn.get('remote_nonfriends',())):
                    if world_precheck.roster_status(seen,number):
                        turn['remote_nonfriends'].discard(number)
            else:
                turn.pop('friend_raw',None)
                turn.pop('friend_directory',None)
                if action=='accept' and peer:turn.get('remote_nonfriends',set()).discard(peer[1])
        return result
    async with turn['memory'].lock:
        if not still_bound(plugin,event,turn) or world_precheck.stopped(turn,event):
            return local_note("现场已变，好友申请尚未发送。")
        if note:=await world_precheck.contact_check(plugin,event,turn,peer[1],request=True):
            return local_note(note)
        if not still_bound(plugin,event,turn) or world_precheck.stopped(turn,event):
            return local_note("会话已变，好友申请尚未发送。")
        return await tool.call(context,**args)


async def execute(plugin,event,turn,tool,context,pack_revision=None,/,**args):
    mem=turn["memory"]
    if not still_bound(plugin,event,turn) or (getattr(context.context,"event",event) is not event):
        return local_note("当前会话的绑定已改变，本轮操作未执行。")
    peer_language.prepare(tool,args)
    if tool.name=="world_do":
        also=args.pop("also_carry",None)
        code=args.get("id")
        if also is None and isinstance(code,str) and code.startswith("carry-") and "+" in code and set(args)=={"id"}:
            # Support literal multi-ID lists. Never distribute a shared count.
            first,*rest=code.split("+")
            args["id"]=first
            also=[{"id":v if v.startswith("carry-") else "carry-"+v} for v in rest]
        if also is not None and also!=[]:
            return await carry_selected(plugin,event,turn,tool,context,args,also)
    if tool.name == "world_find" and "also" in args and "region" not in args:
        # No area resolution or mutation. A slow search must not hold the
        # lock needed by a private action or a job with an imminent deadline.
        return await find_related(plugin, event, turn, tool, context, args)
    async with mem.lock:
        if pack_revision is not None and (mem.revision!=pack_revision or world_precheck.stopped(turn,event)):
            return local_note("清单执行过程中现场有变化，这件未拿。")
        if not still_bound(plugin,event,turn):
            return local_note("绑定已改变，本轮操作未执行。")
        now=time.time()
        managed = turn.get("managed")
        if note:=evidence(mem).rate(now):return local_note(note)
        if managed and (tool.name == "world_go" or tool.name == "world_do" and
                        (managed.get("context") is not context or args.get("id") != managed.get("action") or
                         managed.get("rev") != mem.revision)):
            return local_note("这轮已经按本人交代的事核对，不再追加动作。")
        field="outfit" if tool.name == "world_update" else FIELDS.get(tool.name)
        requested=args.get(field)
        original_mode=args.get("by")
        if tool.name=="world_do" and args.pop("skip_tidy",False) is not False and turn["auto"]:
            turn["skip_tidy"]=True
        if tool.name=="world_go":
            redirect=args.pop("redirect_for","")
            if note:=await world_precheck.local_floor(plugin,event,turn,args):
                return local_note(note)
            keep=args.pop("keep_items","")
            skip=args.pop("skip_tidy",False)
            turn["skip_tidy"]=skip is not False or not isinstance(keep,str) or len(keep)>240
            turn["keep_items"]=keep if isinstance(keep,str) else ""
        goal = args.pop("accessory_goal", "") if tool.name == "world_update" else ""
        counted = "count" in args
        guarded = tool.name in ("world_do", "world_update") or tool.name == "world_go" and args.get("by")
        if tool.name=="world_go" and not args.get("by"):
            if note := mem.checks.route.already_here(args,now):
                return local_note(note)
        if guarded:
            if note := await world_precheck.prepare(plugin, event, turn, tool.name, args):
                world_precheck.mark(tool.name, "choose", "evidence")
                return local_note(note)
            now=time.time()
        if field and requested is not None and tool.name != "world_update":
            version=mem.revision
            chosen,notice=await resolve_argument(plugin,turn,tool.name,args,now)
            if not still_bound(plugin,event,turn) or version!=mem.revision:
                return local_note("绑定或现场已变化，请按新的现状决定。")
            if notice:
                return local_note(notice)
            args[field]=chosen
        if guarded:
            if note := world_precheck.validate(turn, tool.name, args, time.time()):
                world_precheck.mark(tool.name, "choose", "condition")
                return local_note(note)
            if tool.name=="world_go" and args.get("by"):
                if note:=mem.shared.reconsider(turn,mem.checks.route,args,time.time(),
                        change=isinstance(redirect,str) and bool(redirect.strip())):
                    return local_note(note)
            if tool.name=="world_do" and isinstance(args.get("id"),str):
                menu=current_menu(turn,time.time())
                code=args["id"]
                if ((menu and code in menu.options.products) or code in mem.shared.latest):
                    state,book=shared_actions.meal_data(fish_for(plugin,event,mem.identity[0]),mem.identity)
                    if not world_attempts.new_plan(args.get("repeat_for")):
                        if note:=mem.shared.quantity_note(state,book,turn,menu,args,time.time()):
                            return local_note(note)
            if requested != args.get(field) or counted and "count" not in args:
                world_precheck.mark(tool.name, "resolved", "native_arguments")
        if tool.name=="world_do":
            action=args.get("id","")
            reread=args.pop("reread",False) is True
            repeat_for=args.pop("repeat_for","")
            if not isinstance(repeat_for,str) or len(repeat_for)>120:
                return local_note("再做一次的打算可以用一句简短的话说明。")
            turn["new_intent"] = repeat_for.strip()
            if note:=world_precheck.stock_check(event,turn,args,time.time()):
                world_precheck.mark(tool.name,"choose","stock")
                return local_note(note)
            if notice:=await home_tidy.review_food(plugin,event,turn,args):
                return local_note(notice)
            menu=current_menu(turn,now)
            if turn["auto"] and menu and isinstance(action,str) and action in menu.unfit_plates:
                return local_note("这盘的清单提示新鲜度有问题，没吃。先核对不新鲜的是哪一盘，清理后再选新鲜的。")
            if isinstance(action,str) and action.startswith("cook-"):
                args.pop("name",None)
                if turn["auto"]:
                    if not menu:
                        return local_note("先用 world_now(full=true) 看当前菜谱和能吃的饭菜，再决定要不要开锅。")
                    if note:=menu.cooking_stock_note(action,mem.view.running,now,new_batch=bool(repeat_for.strip())):
                        return local_note(note)
            packed=isinstance(action,str) and action.startswith("take-")
            if packed and menu:
                packed=not menu.explicit_nonfood(action)
            if not packed:args.pop("order_quote",None)
            step=mem.recent_activity.finished(now)
            again=bool(step and action==step.action and turn["auto"] and
                       (not mem.view.fresh(now) or step.in_place(mem.view.place)))
            repeat=recent_activity.repeat_source(event,step) if again and world_attempts.new_plan(repeat_for) else ""
            if again and not repeat:
                info=mem.recent_activity.summary(now)
                plugin.review_stats["world_finished_step_reused"]+=1
                return local_note(f'{info["完成时间"]} 已在{step.place}办完「{step.label}」。可以接着做原计划的下一步，或先歇会儿。')
            work=isinstance(action,str) and shift_work.OPTION.fullmatch(action)
            if work:
                observed=turn.get("work_view")
                view=observed[2] if observed and 0<=now-observed[1]<=90 else None
                fresh_view=bool(view and observed[0]==mem.revision)
                if not observed and turn["revision"]==mem.revision:
                    raw=current_overview(event,turn)
                    if raw and mem.view.fresh(now):
                        view=shift_work.WorkView.from_now(raw,now)
                        fresh_view=True
                notice=shift_work.notification(event)
                if mem.shift_work.answered(turn,notice,view,fresh=fresh_view):
                    return local_note("刚才那件班上的活已经处理了。新活来了，再按它的选项决定。")
                if not fresh_view:
                    view=None
                snapshot=event.get_extra("fishworld_heartbeat_snapshot") or {}
                urgent=bool(notice and snapshot.get("work_notice")==notice)
                if notice and (not observed or urgent) and not (view and view.offer):
                    # The owner may have handled this work while the model was
                    # deciding. A changed revision cannot reuse an old option.
                    previous=observed[2] if observed else None
                    raw,live,_=await read_order_view(plugin,event,turn)
                    if not still_bound(plugin,event,turn) or world_precheck.stopped(turn,event):
                        return local_note("核对时现场或绑定已变更，这次没有提交。")
                    if urgent and not live:
                        return local_note("这件活的最新状态尚未核实，未提交。可以重新查看班上进度和选项。")
                    if live:
                        now=time.time()
                        view=shift_work.WorkView.from_now(raw,now)
                        if not view.offer or mem.shift_work.answered(turn,notice,view):
                            return local_note("刚核对过，当前没有这件待处理的活，未重复提交。")
                        if (urgent and previous and previous.offer and
                                (previous.offer!=view.offer or previous.due!=view.due
                                 or previous.choices!=view.choices)):
                            return local_note("班次或这件活的选项已变化，旧选择未提交。请查看新现场再决定。")
                if view and view.due and now>=view.due:
                    return local_note("这件活的处理时间已过，先看看班上的新进度。")
                if view and view.choices and action not in view.choices:
                    return local_note("当前这件活没有这个选项，请按班上列出的编号选择。")
                turn["work_incident"]=(view,notice)
                identity=view.offer if view and view.offer else notice
                if identity and "request_id" in tool.parameters.get("properties",{}):
                    args.setdefault("request_id","shift-"+shift_work.signature(mem.scope_id,identity,action)[:36])
            note=await completed_stock_note(plugin,event,turn,action,now)
            if note is not None:
                return note
            if (isinstance(action,str) and set(args)<={"id","count","request_id","requestId"}
                    and type(args.get("count",1)) is int and args.get("count",1)==1):
                running=mem.view.duplicate(action,now)
                last=mem.view.menu.get(action)
                if not running and not mem.view.fresh(now) and last and last in mem.view.running:
                    # Only a previously observed identical action justifies a
                    # read when the current turn's native snapshot is missing.
                    latest=await current_view(plugin,event,turn)
                    if not still_bound(plugin,event,turn):
                        return local_note("绑定已改变，本轮操作未执行。")
                    if (fresh(latest,time.time()) and latest.get("text","").removeprefix("在")==mem.view.place
                            and any(a.get("name")==last for a in latest.get("activities",[]))):
                        running=last
                if running:
                    plugin.review_stats["world_running_reused"]+=1
                    return local_note(f"现状显示正在{running}，沿用现有进度，本次没有重新开始。可以继续、等完成或另选事情。")
                if turn["auto"] and mem.view.fresh(now) and action in mem.view.finished_books and not reread:
                    return local_note("这本已读到最后一段，再读会从头开始。想重读可以选 reread=true；也可以选别的书或活动。")
            if packed:
                reply=await takeaway.purchase(plugin,event,turn,tool,context,args)
                if is_local(reply):return reply
            else:
                if (turn["auto"] and not work and set(args)<={"id","request_id","requestId","count"}
                        and type(args.get("count",1)) is int and args.get("count",1)==1
                        and home_tidy.HOME.fullmatch(mem.view.place)):
                    await home_tidy.before_activity(plugin,event,turn,context,action)
                    if not still_bound(plugin,event,turn) or world_precheck.stopped(turn,event):
                        return local_note("会话或现场已更新，尚未开始新活动。")
                reply=await dispatch(plugin,event,turn,tool,context,args)
                if is_local(reply):return reply
            if not failed(reply) and isinstance(action,str):
                mem.view.finished_books.discard(action)
                if still_bound(plugin,event,turn) and not packed:
                    if meal_receipts.START.match(raw_text(reply)):
                        mem.recent_meal.started(action,raw_text(reply),mem.view.menu.get(action),time.time())
                    track=not (work or action.startswith("read-") or ADDITIVE.match(action))
                    mem.recent_activity.started(action,raw_text(reply),mem.view.menu.get(action),time.time(),repeat=repeat,track=track)
                if work and still_bound(plugin,event,turn):
                    mem.shift_work.confirm(turn,notice,view,raw_text(reply),time.time())
        elif tool.name=="world_say":
            field="fish"
            requested=args.get(field)
            if notice:=await world_precheck.recipient(plugin,event,turn,args):
                return local_note(notice)
            peer=PEER.fullmatch(str(args.get("fish","")))
            if note:=await world_precheck.speech_check(plugin,event,turn,peer[1] if peer else "",args):
                world_precheck.mark(tool.name,"choose","speech_state")
                return local_note(note)
            if peer and (notice:=await world_precheck.contact_check(plugin,event,turn,peer[1])):
                return local_note(notice)
            choice=args.get("invite")
            text=str(args.get("text",""))
            relevant=False;basis=None
            if peer and text:
                from . import meeting_memory
                notice,basis=await meeting_eta.check(plugin,event,turn,peer[1],text)
                if not still_bound(plugin,event,turn):return local_note("这轮的会话绑定已改变，原话尚未发送。")
                _,excerpts=meeting_eta.context(event,peer[1])
                from .peer_turns import WAIT_FOR_WORDS
                waiting=excerpts.get("等待的来由") or {}
                relevant=bool(basis or excerpts.get("本轮有自己的赴约提醒") or excerpts.get("听澜当前所在场馆")
                              or meeting_memory.MEET.search(text) and not WAIT_FOR_WORDS.search(text)
                              or waiting and (waiting.get("谈到的会面地点") or excerpts.get("双方约的地点")))
                if relevant:meeting_eta.record(event,peer[1],"draft","travel" if basis else "meeting",basis or "conversation",text)
                if notice:
                    plugin.review_stats["peer_eta_withheld"]+=1
                    return local_note(notice)
            if "invite" in args and type(choice) is not bool:
                return local_note("invite 需要明确选 true 或 false。这句话尚未发送。")
            if choice is False and re.search(r"(?:我(?:现在)?正式邀请你|我给你发.{0,3}正式邀请).{0,12}(?:结伴|同行)",text):
                return local_note("当前选了普通聊天，文字里说要正式结伴。这句话还没发送；正式邀请用 invite=true，普通聊天可改成自己的提议。")
            if (peer and "invite" not in args and not any(args.get(k) for k in ("give","treat","answer","end","with"))
                    and not HYPOTHETICAL.search(text) and not re.search(r"(?:别|不想|不用|不要)一起",text)
                    and OUTING.search(text)):
                plugin.review_stats["world_invite_choices"]+=1
                return local_note("这句话尚未发送。想当面邀对方现在结伴出发，原句带 invite=true；如果只想口头提议，原句带 invite=false。")
            if peer and choice is True:
                reply=await invite(plugin,event,turn,tool,context,args,peer[1])
            else:
                reply=await world_attempts.submit(plugin,event,turn,tool,context,args)
                if peer and re.match(r"^\[E_RULE\].*不在同一个地方.*不是好友",raw_text(reply)):
                    turn.setdefault("remote_nonfriends",set()).add(peer[1])
                    turn.pop("friend_raw",None)
                    turn.pop("friend_directory",None)
                if peer and not failed(reply) and re.match(r"已说出|消息已送到|留言已",raw_text(reply)):
                    turn["said"].setdefault(peer[1],"talk")
            if peer and relevant and not is_local(reply) and not failed(reply):
                from .handovers import SAY_RECEIPT
                if SAY_RECEIPT.search(raw_text(reply)):
                    meeting_eta.record(event,peer[1],"sent","travel" if basis else "meeting",basis or "conversation",
                                       text,turn.get("peer_eta_evidence"))
        elif tool.name=="world_go":
            check_kitchen=(turn["auto"] and not turn["skip_tidy"] and not args.get("by") and args.get("place")=="厨房"
                           and mem.view.fresh(time.time()) and home_tidy.HOME.fullmatch(mem.view.place))
            route=event.get_extra(ROUTE)
            if route and route["scope"]==mem.identity[0]:
                set_request_id(event,tool,args)
            reply=await travel(plugin,event,turn,tool,context,args)
            if not is_local(reply) and not failed(reply) and re.search(
                    r'走进|来到|到达了|走到|回到|进入了',raw_text(reply).partition('\n')[0]):
                turn.pop('remote_nonfriends',None)
            # Without a current room list, first let the world handle its own
            # local names. Only an explicitly rejected, argument-free city route
            # preview can be replaced with a second read-only preview.
            if (set(args)=={"place"} and isinstance(requested,str) and requested==args["place"]
                    and not is_local(reply) and not IDENTIFIER.fullmatch(requested)
                    and raw_text(reply).lstrip().startswith("[E_UNKNOWN]")
                    and still_bound(plugin,event,turn)):
                fish=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
                code,notice=await mem.public_map.resolve(getattr(fish,"session",None),"places",requested)
                if not still_bound(plugin,event,turn) or mem.revision!=version:
                    return local_note("现场已变化，请重新查看。")
                if notice:
                    return local_note(notice)
                if code!=requested:
                    args["place"]=code
                    reply=await dispatch(plugin,event,turn,tool,context,args)
        elif tool.name == "world_update":
            outfit = args.get("outfit")
            if note := mem.wardrobe.check(turn,outfit,goal,time.time()):
                world_precheck.mark(tool.name, "reconciled", "wardrobe")
                return local_note(note)
            version = mem.revision
            try:
                reply = await dispatch(plugin,event,turn,tool,context,args)
            except asyncio.CancelledError:
                mem.revision += 1
                mem.wardrobe.record(outfit,"",mem.revision,time.time())
                raise
            if is_local(reply) and version != mem.revision:
                mem.wardrobe.record(outfit,"",mem.revision,time.time())
        else:  # world_find is read-only, even when a region label was resolved.
            reply=await find_related(plugin,event,turn,tool,context,args)
        if tool.name!="world_find" and not is_local(reply) and still_bound(plugin,event,turn):
            mem.revision+=1
            raw=raw_text(reply)
            if tool.name in ("world_do","world_go"):
                peer_plans.door_result(mem,tool.name,args,raw,time.time())
            if tool.name!="world_say" or raw.startswith("[E_"):
                evidence(mem).observe(tool.name,args,raw,time.time())
            if tool.name=="world_go" and not args.get("by"):
                mem.checks.route.room_receipt(args,raw,time.time())
            if tool.name == "world_update" and not failed(reply):
                mem.wardrobe.record(args.get("outfit"),raw,mem.revision,time.time())
            if guarded:
                # These have dedicated purchase ledgers with their own
                # release rules for definitive refusals and lost receipts.
                dedicated = tool.name=="world_do" and (packed or vehicle_trades.product(action)
                             or isinstance(action,str) and garment_orders.PRODUCT.fullmatch(action))
                if failed(reply):
                    if not dedicated:
                        mem.checks.rejected(tool.name, args, raw, time.time())
                    if (tool.name=="world_do" and isinstance(action,str) and action.startswith("fridge-")
                            and raw.startswith("[E_RULE]") and home_tidy.refusal_kind(raw)=="stable"):
                        home_tidy.learn_storage_rule(mem,action[7:],True)
                elif raw:
                    mem.checks.success(tool.name, args, raw, time.time())
                    if tool.name=="world_do" and isinstance(action,str):
                        home_tidy.observe(turn,action,raw,time.time())
                    if tool.name == "world_do" and not dedicated and re.match(r"^(?:好的[。，]\s*)?你买了\s+", raw):
                        state,book=shared_actions.meal_data(fish_for(plugin,event,mem.identity[0]),mem.identity)
                        token=event.get_extra("fishworld_wake_id") or str(getattr(event.message_obj,"message_id",""))
                        mem.shared.observe_purchase(state,turn,action,raw,time.time(),token,book)
                        paid = turn.setdefault("paid_here", set())
                        paid.add(world_attempts.payment_goal(args.get("id"), None))
                        paid.add(world_attempts.payment_goal(args.get("id"), turn.get("new_intent")))
            if tool.name=="world_go" and args.get("by") and re.match(r"^好的[。，].{0,25}出发",raw):
                mem.shared.moved(turn,mem.checks.route,time.time())
                home_tidy.finish_check(mem)
                mem.fridge_refusals.clear()
                mem.trip_items.clear()
                mem.recent_activity.save(None)
                mem.recent_meal.save(None)
                mark = turn.get("order")
                if mark and mark[1] >= mark[0].stopped.get("travel", -1) and mark[0].replacement == args["by"]:
                    mark[0].replacement = ""
            mem.view.footer(raw,time.time())
            if (tool.name=="world_go" and check_kitchen and not failed(reply)
                    and re.match(r"^好的[，。]\s*你走进了厨房[。！]",raw)):
                await home_tidy.prepare(plugin,event,turn,context,args,cold_only=True,entered=True)
            if tool.name=="world_do" and isinstance(args.get("id"),str) and not ADDITIVE.match(args["id"]):
                known=re.match(r"^\[E_RULE\]\s*你已经在(.{1,60}?)了[，,。]",raw)
                if known and known[1] in mem.view.running:
                    mem.view.menu[args["id"]]=known[1]
            turn["checked"]=None
        if isinstance(reply,CallToolResult) and not is_local(reply):
            meta=dict(reply.meta or {})
            meta.pop(CHOSEN,None)
            meta.pop(SINGLE,None)
            meta.pop(RIDE,None)
            if tool.name=="world_go" and original_mode=="walk" and args.get("by") in ("bike","ebike"):
                meta[RIDE]=args["by"]
            if tool.name == "world_do" and counted and "count" not in args:
                meta[SINGLE] = True
            if field and requested!=args.get(field):
                meta[CHOSEN]=[requested,args[field]]
            if meta!=(reply.meta or {}):
                reply=reply.model_copy(update={"meta":meta})
        return reply


def _decorate_world_say(props):
    if "text" in props:
        props["text"]["description"]=(props["text"].get("description","")+
            " 这是城里说的话，可以用文字、动作、颜文字或 emoji。QQ 收藏标记和调用工具的操作留在后台。"
            "转告或跨日赴约按原邀请当天换算，易混时写明月日和时间。改约与更正只和相关本人核对。"
            "已经说清的细节可以自然收尾。留菜、递物和交接以现场和实际结果为准。").strip()
    if "fish" in props:
        props["fish"]["description"]=(props["fish"].get("description","")+" 说给特定鱼友时用真实名字#编号或 #编号，同名时核对本次来信。").strip()
    if "invite" in props:
        props["invite"]["description"]="当面正式邀请对方现在结伴出行选 true；普通聊天或约将来见面选 false。在自己家中 true 表示留宿。以对方接受为准。"


def attach(plugin,event,req):
    turn=event.get_extra(KEY)
    if not turn or not still_bound(plugin,event,turn) or not req.func_tool:
        return
    from astrbot.core.agent.mcp_client import MCPTool
    originals=[t for name in ("world_do","world_say","world_go","world_find","world_update","world_friends")
               if isinstance(t:=fish_tool(req.func_tool,name),MCPTool)]
    if isinstance(view_tool:=fish_tool(req.func_tool,"world_now"),MCPTool):
        originals.append(view_tool)
        if (not turn.get('auto') and event.unified_msg_origin==OWNER_ORIGIN and private_message(event)
                and reply_diag.reply_enabled(2)):
            turn['status_reads']=StatusReads(plugin,event,turn)
            req._dafeiyu_new_read_batch=turn['status_reads'].reset
    if not originals:
        return
    # Internal route previews run under the action lock. Keep the original
    # read-only MCP handle so a preview does not re-enter the bound wrapper.
    if any(t.name=="world_find" and not getattr(t,"_action_turn",None) for t in originals):
        turn["route_read_tools"]=req.func_tool
    # Internal storage uses native tools inside the existing lock. Calling the
    # cloned executor from there would wait for the very lock it already holds.
    storage={t.name:t for t in originals if t.name in ("world_go","world_do") and not getattr(t,"_action_turn",None)}
    if len(storage)==2:
        turn["storage_tools"]=storage
    cloned={}
    for original in originals:
        if getattr(original,"_action_turn",None) is turn:
            continue
        tool=copy.copy(original)
        tool.parameters=copy.deepcopy(original.parameters)
        props=tool.parameters.get("properties",{})
        field=FIELDS.get(tool.name)
        if tool.name=="world_now":
            props.pop("wait",None)
            if "required" in tool.parameters:
                tool.parameters["required"]=[k for k in tool.parameters["required"] if k!="wait"]
            desc=re.sub(r"[^。\n]*\bwait\b[^。\n]*。?","",getattr(tool,"description","")or"")
            if turn["auto"]:
                props["resume_on"]={"type":"string","enum":list(shared_actions.RESUME),
                    "description":"想等哪种变化。只在本地记下，城市通知由后台接收，不需要在这轮反复等待。"}
                tool.description=desc+" 即时查看。要等变化可选 resume_on，把之后想做的事记在原有待办或提醒里，本轮可直接结束，收到通知再按现场决定。"
            else:
                tool.description=desc+" 私信里即时查看。先回复眼前进展，等城市到达或完成消息后再决定后续，无需在本轮等候。"
            tool.call=partial(immediate_now,turn,original)
            tool._action_turn=turn
            cloned[id(original)]=tool
            continue
        if field in props:
            hint={"world_do":"可直接填本轮菜单上唯一的完整动作名或菜名。look- 加衣物编号只能查看衣服。找地点先核对地图或现场菜单。做饭用厨房列出的完整 cook- 编号；客厅只列灶台时先去厨房看菜谱。",
                  "world_go":"城里的地点也可填地图上唯一的全名；房间和场内分区按原名。出门前按天气和自己的安排想想要穿什么、带什么，换装要在上路前完成。原样出门也由你决定。",
                  "world_find":"地区也可填地图上的全名。"}[tool.name]
            props[field]["description"]=(props[field].get("description","")+" "+hint).strip()
        if tool.name=="world_find":
            find_options(props)
        elif tool.name=="world_say":
            _decorate_world_say(props)
        elif tool.name=="world_update" and "outfit" in props:
            props["accessory_goal"]={"type":"string","enum":["wear","remove"],
                "description":"单独操作配饰时注明本次想戴上 wear 或摘下 remove。衣物不填。配饰不要与衣服拼接。"}
        elif tool.name=="world_do" and "id" in props:
            # Keep world_do schema static per lane (private vs auto) so moving between
            # home and outside or mentioning carry keywords never invalidates KV cache.
            # Runtime execution in execute()/home_tidy still enforces home-only rules.
            props["also_carry"]={"type":"array","description":"一次拿多样时，第一件照常填 id，余下自己选好的物品在这里一次列全，每件单独核实。只用于从家拿已有物品。",
                "items":{"type":"object","properties":{"id":{"type":"string","pattern":"^carry-[a-z][a-z0-9-]*$"},
                           "count":{"type":"integer","minimum":1}},"required":["id"],"additionalProperties":False}}
            props["reread"]={"type":"boolean","description":"已读完一本书，自己决定从头重读时选 true。"}
            props["repeat_for"]={"type":"string","description":"刚做完又有新打算、确实想再买一笔或看到现成饭菜还决定另做一锅时，简述新打算。重试、没收到结果或普通轮询省略。"}
            props["id"]["description"] += " 按现场原编号选商品，count 仅在对应栏明确允许时用。抛竿选完整 cast-饵编号，只填 id。日记本 diary 和主人页可见的笔记本 journal 分开选。"
            if turn["auto"]:
                props["skip_tidy"]={"type":"boolean","description":"若想先做自己的事、这次跳过待办的食品整理，可填 true。"}
            props["id"]["description"] += " 在家先核实库存。明确不新鲜、变质或已过期的食物要扔掉，包括冰箱里的。食材按实际不新鲜的件数用 throw-食材编号 和 count，熟菜按盘用 throw-dish-数字。会坏的食物趁新鲜就冷藏，包括打包的、零食和米面油。盐、糖、酱油、醋不坏。食材用 fridge-食材编号，熟菜用 fridge-dish-数字。"
            if not turn["auto"]:
                props["order_quote"]={"type":"string","description":"仅打包：本人本条明确托你新买时摘录这句原话，count 是本次新买份数。询问、回顾和自己打算买时省略。"}
            if "count" in props:
                props["count"]["description"]=(props["count"].get("description","")+" 播种、浇水、除草、捉虫和盖膜不填。施肥填袋数，采收按现场件数。打包时，自主活动填希望随身共有几份，默认1；本人明确托办填这次新买几份。").strip()
        elif tool.name=="world_go":
            home_tidy.options(props)
            props["redirect_for"]={"type":"string","description":"已知道正在走的路线并自主决定改道时，可简述新打算。"}
            props["depart_without_waiting"]={"type":"boolean","description":"有鱼友尚未接受跟你同行的邀请，你决定先启程时才选 true。"}
        tool.call=partial(friend_action if tool.name=="world_friends" else execute,plugin,event,turn,original)
        tool._action_turn=turn
        cloned[id(original)]=tool
    # Decorate any world_say tool shadowed earlier (e.g. by fact_check or handovers) so its
    # wire schema stays byte-identical to an ordinary turn without re-enabling execution.
    shadowed = getattr(req, "_dafeiyu_wire_shadow_tools", None)
    if isinstance(shadowed, dict) and "world_say" in shadowed:
        say_copy = copy.copy(shadowed["world_say"])
        if getattr(say_copy, "mcp_server_name", None) == "fish-world":
            say_copy.parameters = copy.deepcopy(say_copy.parameters or {"type": "object", "properties": {}})
            _decorate_world_say(say_copy.parameters.setdefault("properties", {}))
            shadowed["world_say"] = say_copy
    inspection=formal_question(turn["human"],turn["previous"]) and not turn["auto"]
    if cloned or inspection:
        if inspection:
            from .wire_prefix import record_shadow_tools
            removed_say = [cloned.get(id(t), t) for t in req.func_tool.tools
                           if t.name == "world_say" and getattr(t, "mcp_server_name", None) == "fish-world"]
            record_shadow_tools(req, removed_say)
        owned=copy.copy(req.func_tool)
        owned.tools=[cloned.get(id(t),t) for t in req.func_tool.tools
                     if not (inspection and t.name=="world_say" and getattr(t,"mcp_server_name",None)=="fish-world")]
        req.func_tool=owned
    turn["tools"]=req.func_tool
    mem=turn["memory"]
    now=time.time()
    req._dafeiyu_world_progress=partial(live_progress,plugin,event,turn)
    req._dafeiyu_city_inference=bool(turn["auto"] and event.get_extra("fishworld_heartbeat_snapshot")
                                     and not event.get_extra("fishworld_manual_wake"))
    if (not turn["auto"] and re.search(r"喝|茶|咖啡|饮料|口味|尝|什么味|苦不苦|甜不甜",turn["human"])
            and event.get_extra("dafeiyu_provider_json_mode",False)):
        ledger=ledger_for(plugin)
        if ledger._bound(plugin.context,event,now):
            drinks=drink_receipts.context(ledger.expenses,ledger.completed,now,turn["human"])
            if drinks:add_packet(req,"DRINK_RECEIPTS",drinks)
    recent=mem.recent_activity.step
    meal=mem.recent_meal.step
    if meal and not meal.finished and meal.start<=now<meal.due and not turn["auto"]:
        event.set_extra("fishworld_meal_step",dict(action=meal.action,label=meal.label,start=meal.start,finished=0,
                                                   place=meal.place))
    step=None
    if (recent and recent_activity.local_day(recent.finished or recent.start)==recent_activity.local_day(now)
            and (not mem.view.fresh(now) or recent.in_place(mem.view.place))):
        step=dict(action=recent.action,label=recent.label,start=recent.start,finished=recent.finished,place=recent.place)
    event.set_extra("fishworld_local_step",step)
    if turn["auto"]:
        fish=fish_for(plugin,event,mem.identity[0])
        intention=fish.intention_view(event,step) if callable(getattr(fish,"intention_view",None)) else None
        if cloned and not turn.get("counted"):
            plugin.review_stats["world_action_auto_turns"]+=1
            turn["counted"]=True
        packet=mem.view.packet(now)
        if finished:=mem.recent_activity.summary(now):
            packet["上一步已完成"]=finished
        if intention:packet["自己的下一步"]=intention
        storage_plan=home_tidy.describe(turn,current_overview(event,turn),intention)
        if storage_plan:packet["在家收纳"]=storage_plan
        if event.get_extra("fishworld_idle_turn"):packet["本轮"]="空闲"
        menu=current_menu(turn,now)
        packet.update(world_precheck.decision_hints(event,turn,menu,fish,now))
        if choices:=shift_choices(plugin,event,turn,now,initial=True):
            packet["打零工"]=choices
        if door:=peer_plans.doorstep(mem,current_overview(event,turn),now):
            packet["做客与按铃"]=door
        if menu and menu.body in owner_orders.FULL:
            packet["身体提示"]={"饱腹":"吃撑","点餐":"当前不可重复点餐"}
        if menu and menu.plates and mem.view.place.partition(" · ")[0]=="家":
            meals=menu.ready_meals()
            if meals:packet["现成可吃的饭菜"]=[menu.describe_plates(label,plates) for label,plates in list(meals.items())[:4]]
        if menu and menu.takeaways and mem.view.fresh(now):
            prior=ledger_for(plugin).last_takeaway(plugin.context,event,now,place=mem.view.place)
            if prior and prior["action"] in menu.takeaways:
                packet["这家店最近打包"]={"时间":prior["when"],"菜":prior["meal"],"实付贝":prior["amount"]}
        done=ledger_for(plugin).wake_completions(plugin.context,event,time.time())
        if done:
            packet["今天已办妥的操作"]=done
        ledger = ledger_for(plugin)
        if ledger._bound(plugin.context,event,now) and (trades := ledger.trade_facts()):
            packet["已成交的车辆交易"] = trades
        pending=[f"#{i}" for i in turn["memory"].invites if (x:=turn["memory"].recent(i,time.time())) and x[0]=="pending"]
        if pending:
            packet["近期发出过邀请，同行以当前名单为准"]=pending
        if packet and event.get_extra("dafeiyu_provider_json_mode",False):
            local_places=menu.local_places if menu else ()
            turn_audit.prepare_choice(event,packet,mem.view.menu,local_places)
            add_packet(req,"WORLD_CONTINUITY",packet)


async def resume_shift(plugin,event,req):
    from astrbot.core.agent.run_context import ContextWrapper
    from types import SimpleNamespace
    turn = event.get_extra(KEY)
    snapshot = event.get_extra("fishworld_heartbeat_snapshot")
    if (not turn or not turn["auto"] or not snapshot or not event.get_extra("fishworld_heartbeat_admitted")
            or event.get_extra("fishworld_manual_wake") or not still_bound(plugin,event,turn)):
        return
    mem = turn["memory"]
    fish = fish_for(plugin,event,mem.identity[0])
    if not fish or not fish._heartbeat_running(event,snapshot):
        return
    row = fish.current_intention(event)
    anchor = shift_work.meal_anchor(row)
    step = mem.recent_meal.step
    if not anchor or mem.lock.locked():
        return
    raw = current_overview(event,turn)
    view = ActivityView()
    now = time.time()
    if not view.snapshot(raw,now):
        return
    signals = recent_activity.genuine_signals(event)
    interrupted = any(r.get("kind")=="done" and isinstance(r.get("text"),str)
                      and type(r.get("t")) is int and anchor["start"] <= r["t"]/1000 <= now
                      and r["text"].startswith(anchor["label"]) and "没吃完" in r["text"] for r in signals)
    if interrupted or view.place!=anchor["place"] or step and step.start>anchor["start"]:
        await fish.change_meal_shift(event,row)
        return
    if row.get("attempted"):
        status = shift_work.recheck(row,raw,view,now,signals)
        if status:
            # Retire this automatic continuation only. A later idle view does not
            # prove rejection, so never resubmit the original request.
            if not await fish.change_meal_shift(event,row):
                return
            turn["shift_attempted"] = True
            note = {"running":"现状已确认在岗，无需重新开班。",
                    "done":"已核对这班的下班回执，无需重新开班。",
                    "idle":"后续现场未见在岗，今天可上班次数未变。原请求没有回执，已停止自动开班，之后可自行重新安排。"}[status]
        else:
            note = "上班请求仍未核实，没有重复提交。"
        add_packet(req,"WORLD_FOLLOWUP",{"饭后安排":note})
        return
    if (not step or not step.finished or step.finished>now or
            (step.action,step.start,step.place)!=(anchor["action"],anchor["start"],anchor["place"])
            or not shift_work.can_start(raw,view,step.place)):
        return
    if note:=meal_shift_conflict(event,turn,fish,raw,step.place,now):
        event.set_extra("fishworld_shift_choice",row["id"])
        add_packet(req,"WORLD_FOLLOWUP",{"饭后安排":note+"没有自动开班，是否改期、先赶路或放下由你决定。"})
        return
    tool = fish_tool(req.func_tool,"world_do")
    if not tool or getattr(tool,"_action_turn",None) is not turn:
        return
    turn["resume_shift"] = row["id"]
    ctx = ContextWrapper(context=SimpleNamespace(event=event), tool_call_timeout=8)
    args = {"id":"work"}
    try:
        tool_started(event)
        result = await tool.call(ctx,**args)
    except Exception:
        add_packet(req,"WORLD_FOLLOWUP",{"饭后安排":"上班请求没有取得回执，先查现状。"})
        return
    if not is_local(result) and callable(getattr(fish,"heartbeat_receipt",None)):
        await fish.heartbeat_receipt(event,tool,args,result)
    await plugin.collect_tool_evidence(event,tool,args,result)
    add_packet(req,"WORLD_FOLLOWUP",{"饭后安排的执行结果":raw_text(result).partition("\n")[0][:300]})


