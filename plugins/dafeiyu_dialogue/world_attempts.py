"""Single-dispatch writes and ambiguous FishWorld outcomes, scoped to one binding."""
import asyncio
from contextlib import closing
from hashlib import sha256
import json
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time

from astrbot.core.agent.mcp_client import MCPClient, MCPTool
from dafeiyu.world.action_checks import day
from dafeiyu.world.availability import SAY_NOTICE,evidence
from dafeiyu.world.observation import personal_fields
from dafeiyu.world import shift_work,event_receipts
from .world_activity import raw_text
from .world_precheck import mark, stopped


def _key(*values):
    return sha256(json.dumps(values, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _operation(tool, args):
    # Changing a token or quantity after a lost ACK cannot prove a new order.
    fields = {k:v for k,v in args.items() if k not in ("request_id", "requestId")}
    if tool == "world_do":
        fields.pop("count", None)
        if str(fields.get("id")).startswith("cast-"):
            return _key("cast-in-flight")
    return _key(tool, fields)


def new_plan(reason):
    """A retry following an unknown outcome is not a new purchase."""
    return bool(isinstance(reason, str) and reason.strip() and not re.search(
        r"重试|再试|超时|失败|没收到|没回执|结果未知|重发|再发一次|重连|被拒|不确定|retry", reason, re.I))


def payment_goal(action, reason):
    return action, _key(reason.strip()) if new_plan(reason) else ""


class Attempts:
    """Only digests and times go to disk. No message, diary, recipient or credentials."""
    def __init__(self, db, scope):
        self.db, self.scope = db, scope
        self.pending = {}
        self.shift_pending = set()
        self.limits = {}
        if not db.is_file():
            return
        try:
            with closing(_connect_db(db, timeout=.25)) as con:
                if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='action_pending'").fetchone():
                    for key, started, purpose in con.execute(
                            "SELECT key,started,purpose FROM action_pending WHERE scope=?", (scope,)):
                        if purpose == "work_limit":
                            self.limits["work"] = day(started), WORK_LIMIT
                        elif purpose == "say_limit":
                            self.limits["world_say"] = day(started), SAY_NOTICE
                        else:
                            self.pending[key] = started
                            if purpose=="shift":self.shift_pending.add(key)
        except sqlite3.Error:
            mark("world_do", "unavailable", "storage")

    def record(self, key, started, purpose="write"):
        self.pending[key] = started
        if purpose=="shift":self.shift_pending.add(key)
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with closing(_connect_db(self.db, timeout=1)) as con, con:
            con.execute("CREATE TABLE IF NOT EXISTS action_pending(scope TEXT,key TEXT,started REAL,"
                        "purpose TEXT,PRIMARY KEY(scope,key))")
            con.execute("INSERT OR REPLACE INTO action_pending VALUES(?,?,?,?)",
                        (self.scope, key, started, purpose))

    def clear(self, key):
        if key not in self.pending:
            return
        with closing(_connect_db(self.db, timeout=1)) as con, con:
            con.execute("DELETE FROM action_pending WHERE scope=? AND key=?", (self.scope, key))
        self.pending.pop(key, None)
        self.shift_pending.discard(key)


WORK_LIMIT = "今天打零工的次数已用完，明天可以重新看看。现在可以自己选其他事情。"


def _ambiguous(result):
    text = raw_text(result).strip()
    if text.startswith("[E_"):
        return False
    error = result.get("isError") if isinstance(result, dict) else getattr(result, "isError", False)
    return bool(error or not text or re.match(
        r"^(?:error:|错误[：:]|time[do]?\s*out|connection (?:reset|closed)|network error)", text, re.I))


async def _send(tool, context, args):
    # The generic client reconnects and *replays* a closed stream. Call a real
    # native session once. Leave any already-installed tool wrappers in place.
    if (isinstance(getattr(tool, "mcp_client", None), MCPClient)
            and getattr(tool.call, "__func__", None) is MCPTool.call):
        from .action_continuity import call_once
        return await call_once(tool, context, args)
    return await tool.call(context, **args)


def _store(mem, key, now, purpose="write"):
    try:
        mem.attempts.record(key, now, purpose)
        return True
    except (OSError, sqlite3.Error):
        # The in-process reservation remains even if durable storage is unavailable.
        mark("world_do", "pending_memory", "storage")
        return False


async def _verify(plugin, event, turn, tool, args, key, started):
    """One read, never a second write. A similar history entry is not an ACK."""
    from . import action_continuity as actions
    from .world_precheck import _read
    from .world_outing import read_world
    mem = turn["memory"]
    if not actions.still_bound(plugin, event, turn):
        return "绑定发生变化，这次没有重发。"
    if key in turn.setdefault("checked_attempts", {}):
        return turn["checked_attempts"][key]
    note = "操作状态=结果未确认，未重复提交；可继续其他行动。"
    if tool == "world_do":
        note += "repeat_for 只描述独立的新意图，不用于重试。"
    turn["checked_attempts"][key] = note
    code = args.get("id", "")
    if tool == "world_go" or code == "work" or str(code).startswith("cast-") or tool == "world_update":
        if await _read(plugin, event, turn, "world_now"):
            if tool == "world_go":
                note = mem.checks.route.check(args, time.time()) or note
            observation = turn.get("native_overview")
            raw = observation[1] if observation and observation[0] == mem.revision else ""
            fields = personal_fields(raw)
            doing = fields.get("在做", "") + " " + fields.get("同时", "")
            if code == "work" and re.search(r"上班|打零工|下班", doing):
                note = "现状显示已经在上班了，继续处理班上的活就好，这次没有重开。"
                # A verified running shift supersedes the unknown response.
                _clear(mem, key)
            if str(code).startswith("cast-") and re.search(r"(?:^| )(?:正在)?(?:坐着|站着)?钓鱼", doing):
                note = "现状显示正在钓鱼，这次没重抛，等上一竿的结果。"
                turn["observed_cast"] = key
                _clear(mem, key)
    elif tool == "world_do":
        version = mem.revision
        f = dict(tools=turn.get("tools"), context=plugin.context, event=event, scope=mem.identity[0])
        mark("world_history", "read", "unknown_outcome")
        raw = await read_world(f, "world_history", dict(date=day(started), limit=8))
        if actions.still_bound(plugin, event, turn) and version == mem.revision:
            menu = turn.get("menu")
            product = menu[2].options.products.get(code) if menu else None
            if product:
                for line in raw.splitlines():
                    if re.match(r"^\d\d:\d\d\s+买了\s*\d+\s*.\s*" + re.escape(product.name)
                                + r"(?:（[^）]*）)?，花了\s*\d+\s*贝",line):
                        note = "流水里有同名商品的付款记录，还不能确认是否就是这笔，未再次购买。"
                        break
    elif tool == "world_say":
        note = "消息状态=送达不确定；未重复发送该句，其他聊天可以继续。"
    turn["checked_attempts"][key] = note
    return note


async def _uncertain(plugin, event, turn, tool, args, key, started):
    from . import action_continuity as actions
    note = actions.local_note(await _verify(plugin, event, turn, tool, args, key, started))
    if turn.pop("observed_cast", None) == key and actions.still_bound(plugin, event, turn):
        # Only the exact result of this read can arm the existing timer.
        event.set_extra("dafeiyu_observed_cast", (note, turn["memory"].identity[0]))
    return note


def _clear(mem, key):
    try:
        mem.attempts.clear(key)
    except sqlite3.Error:
        mark("world_do", "pending_memory", "storage")


def storage_pending(mem,action):
    return _operation("world_do",{"id":action}) in mem.attempts.pending


def remember_discard(mem,action):
    _store(mem,_operation("world_do",{"id":action}),time.time())


def storage_observed(mem,action):
    """Release an unknown move only after fresh stock proves its goal is satisfied."""
    _clear(mem,_operation("world_do",{"id":action}))


def _incident_keys(mem,view,notice,action,now):
    # task-1 and task-2 are alternatives for one job, reused on the next.
    # Keep both native references so a notice-only wake and a subsequent
    # full menu cannot each submit a different choice for the same job.
    keys=[]
    if view and view.offer and (view.shift or not notice):keys.append(_key("work-offer",view.offer))
    if notice:keys.append(_key("work-notice",notice))
    pending=mem.attempts.pending
    legacy={_operation("world_do",{"id":code}) for code in ({action}|(view.choices if view else set()))}
    if keys:
        # Before 0.11.23 an unknown result could block an option permanently.
        # A job only lasts 10 minutes. Retire only old work markers, never
        # the pending records for payments, storage or other actions.
        for old in legacy | mem.attempts.shift_pending:
            if old in pending and now-pending[old]>=600 and old not in keys:
                _clear(mem,old)
    if any(k in pending for k in legacy):return []
    return keys or [_key("work-unidentified",view.shift,view.step) if view and view.shift else _key("work-unidentified")]


async def _work_choice(plugin,event,turn,tool,context,args):
    from . import action_continuity as actions
    mem=turn["memory"]
    view,notice=turn.get("work_incident",(None,""))
    now=time.time()
    keys=_incident_keys(mem,view,notice,args["id"],now)
    if not keys or any(k in mem.attempts.pending for k in keys):
        return actions.local_note("这件活已经提交过，回执还不确定。请看班上最新进度，没有重复提交或改选。")
    for k in keys:_store(mem,k,now,"shift")
    can_resend=bool(view and view.due and "request_id" in tool.parameters.get("properties",{})
                    and isinstance(args.get("request_id"),str) and args["request_id"].strip())
    for attempt in range(2):
        try:
            # Leave time in the outer tool call for the full status check.
            if can_resend:
                async with asyncio.timeout(12):
                    result=await _send(tool,context,args)
            else:
                result=await _send(tool,context,args)
            if not _ambiguous(result):
                for k in keys:_clear(mem,k)
                return result
        except (TimeoutError,ConnectionError,OSError):
            pass
        except Exception as error:
            if type(error).__name__ not in ("ClosedResourceError","BrokenResourceError","EndOfStream","McpError","ReadTimeout"):
                raise
        if not actions.still_bound(plugin,event,turn) or stopped(turn,event):break
        mem.revision+=1
        turn["checked"]=None
        mark("world_now","read","shift_unknown")
        raw,live,_=await actions.read_order_view(plugin,event,turn)
        if not live or not actions.still_bound(plugin,event,turn) or stopped(turn,event):break
        now=time.time()
        current=shift_work.WorkView.from_now(raw,now)
        if view and current.shift and view.shift==current.shift and current.step>view.step:
            return actions.local_note("班上进度已经更新，未重新提交。请按最新的已处理和没顾上件数判断结果。")
        # FishWorld deduplicates identical request_id values. Never reapply
        # the choice to a different menu, or replay it without this guarantee.
        if attempt or not can_resend or not view.still_open(current,args["id"],now):
            break
        mark("world_do","redeliver","shift_same_request")
    return actions.local_note("这件活的处理结果尚未确认。先看班上的最新进度，其他新活可以照常处理。")


async def submit(plugin, event, turn, tool, context, args):
    """Keep work choices separate from persistent purchase and inventory guards."""
    from . import action_continuity as actions
    name, mem = tool.name, turn["memory"]
    state=evidence(mem)
    if note:=state.rate(time.time()):return actions.local_note(note)
    if name == "world_go" and not args.get("by"):
        return await tool.call(context, **args)
    if not actions.still_bound(plugin, event, turn):
        return actions.local_note("绑定已改变，这一步没有发出。")
    if isinstance(getattr(tool,"mcp_client",None), MCPClient) and not tool.mcp_client.session:
        return actions.local_note("连接暂时不可用，尚未发出。")
    code = str(args.get("id") or "")
    if name=="world_do" and shift_work.OPTION.fullmatch(code):
        return await _work_choice(plugin,event,turn,tool,context,args)
    now = time.time()
    key = _operation(name, args)
    registration=None
    if name=="world_do" and code=="feast-signup":
        # QQ and city turns use the same scoped action lock. Only a dated
        # native receipt can settle the overlapping registration.
        registration=getattr(mem,"event_receipts",None)
        if registration is None:
            try:
                registration=await asyncio.to_thread(event_receipts.EventReceipts,mem.db,mem.scope_id)
                mem.event_receipts=registration
            except (sqlite3.Error,OSError):
                mark(name,"unavailable","event_receipt")
                return actions.local_note("暂时没能核对宴席报名记录，尚未提交。请先核实报名状态。")
        slot=turn.get("feast_slot") or event_receipts.invitation(actions.current_overview(event,turn),now)
        past=registration.prior(slot,now,turn.get("decision_started"))
        if not slot and not past and registration.upcoming(now):
            from .world_precheck import _read
            if not await _read(plugin,event,turn,"world_now"):
                return actions.local_note("宴席现场有变化，请按新情况决定。没有重复报名。")
            slot=turn.get("feast_slot")
            past=registration.prior(slot,time.time())
        if past:
            mark(name,"reconciled","event_receipt")
            return actions.local_note(f"城市已有 {past} 这场宴席的报名回执，已经报上名了。本次沿用同一结果，没有再次提交；入席仍看当天实际情况。")
        if not actions.still_bound(plugin,event,turn) or stopped(turn,event):
            return actions.local_note("核对时会话已更新，没有提交报名。")
        if slot:
            key=_key(code,slot)
            fields=(getattr(tool,"parameters",None)or{}).get("properties",{})
            if "request_id" in fields and not {"request_id","requestId"}.intersection(args):
                args["request_id"]="event-"+_key(mem.scope_id,code,slot)[:36]
    # New speech, wardrobe and travel decisions stay independent. Money
    # and inventory mutations retain their identity across wake boundaries.
    episodic = (name in ("world_go", "world_update", "world_say") or
                code in ("sleep", "wake", "radio", "stroll", "bench", "dishes", "study", "rest", "wash-up"))
    if code == "work":
        key = _key(key, day(now))
    cast = code.startswith("cast-")
    if name == "world_do" and not cast and not registration and not code.startswith("throw-") and new_plan(turn.get("new_intent")):
        key = _key(key, event.message_obj.message_id, turn["new_intent"])
    pending = turn.setdefault("open_actions", {}) if episodic else mem.attempts.pending
    prior = pending.get(key)
    if (prior is not None and cast and now - prior >= 300
            and (observed := turn.get("native_overview")) and observed[0] == mem.revision):
        # A cast lasts at most five minutes. Require a fresh own status, not
        # simply elapsed time, before letting a later cast start.
        fields = personal_fields(observed[1])
        if (fields and mem.view.fresh(now) and mem.view.observed >= prior + 300
                and "钓鱼" not in fields.get("在做","") + fields.get("同时","")):
            _clear(mem, key)
            prior = None
    if prior is not None:
        mark(name, "checked", "unknown_previous")
        return await _uncertain(plugin,event,turn,name,args,key,prior)
    # Never forward a locally generated idempotency field unless the native schema offers it.
    fields = (getattr(tool,"parameters",{}) or {}).get("properties", {})
    mutation = name == "world_do" and (code == "work" or code.startswith(("sell-","leave-","fridge-","throw-"))
                or "count" in args or mem.checks.at_shop(now))
    if (mutation and "request_id" in fields and not code.startswith("cast-")
            and not ({"request_id", "requestId"} & args.keys())):
        sequence = turn.setdefault("attempt_sequence", {})
        index = sequence[key] = sequence.get(key, 0) + 1
        args["request_id"] = "op-" + _key(mem.scope_id, event.message_obj.message_id, key, index)[:36]
    if (mutation or cast) and not episodic:
        saved=_store(mem, key, now)
        if not saved and code.startswith("throw-") and turn.get("verified_discard"):
            return actions.local_note("无法记录这次清理的进度，没有丢弃。")
    try:
        if name=="world_do" and code.startswith("throw-") and turn.get("verified_discard"):
            # A lost acknowledgement must never make the client reconnect and
            # discard the next (potentially fresh) unit. This batch already
            # checked the live home, activity, binding and stock under the lock.
            result=await actions.call_once(tool,context,args)
        else:
            result = await _send(tool, context, args)
        text = raw_text(result).strip()
        if (name == "world_do" and not code.startswith(("leave-","fridge-","throw-"))
                and type(args.get("count")) is int and args["count"] == 1
                and set(args) <= {"id","count","request_id"}
                and re.fullmatch(r"\[E_RULE\]\s*(?:count 只在 world_now 那一块写了 count 时填（买几件、扔几件……），这件事不用填|甩一竿只填 id)[。]?", text)
                and actions.still_bound(plugin,event,turn)
                and not (turn.get("order") and turn["order"][0].changed_purchase_at > turn["order"][1])):
            args.pop("count")
            # The caller sees the corrected response. Keep only the precise
            # native parameter finding, never the error text or the item name.
            event.set_extra("fishworld_single_proof",_key("world_do",code))
            mark(name, "corrected", "explicit_single")
            result = await _send(tool, context, args)
        if actions.is_local(result) or not _ambiguous(result):
            _clear(mem, key)
            if not actions.is_local(result) and actions.still_bound(plugin,event,turn):
                prior=state.say_day
                received=time.time()
                state.observe(name,args,raw_text(result),received)
                if registration and (confirmed:=event_receipts.receipt(raw_text(result),received)):
                    try:
                        await asyncio.to_thread(registration.save,confirmed,received)
                        mark(name,"recorded","event_receipt")
                    except (sqlite3.Error,OSError):
                        mark(name,"memory_only","event_receipt")
                if prior!=state.say_day:
                    _store(mem,_key("say_limit"),received,"say_limit")
            if (code == "work" and raw_text(result).startswith("[E_QUOTA]")
                    and "明天" in raw_text(result) and "今天" in raw_text(result)):
                _store(mem, _key("work_limit"), now, "work_limit")
            return result
    except asyncio.CancelledError:
        if episodic:
            pending[key] = now
        else:
            _store(mem, key, now)
        raise
    except (TimeoutError, ConnectionError, OSError):
        pass
    except Exception as error:
        if type(error).__name__ not in ("ClosedResourceError","BrokenResourceError","EndOfStream","McpError","ReadTimeout"):
            raise
    if episodic:
        pending[key] = now
    elif key not in pending:
        _store(mem, key, now)
    if not actions.still_bound(plugin, event, turn):
        return actions.local_note("绑定已变更，无法确认上次结果，没有再执行。")
    mem.revision += 1
    turn["checked"] = None
    mem.checks.bag = None
    mem.checks.funds = ()
    mark(name, "checked", "ambiguous_transport")
    event.set_extra("fishworld_practice_outcome","提交结果仍待核实，核对实际记录，不自动补交")
    return await _uncertain(plugin,event,turn,name,args,key,now)
