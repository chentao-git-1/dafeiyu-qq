"""Scoped action memory, receipt observation, and status read batching for FishWorld continuity."""
import asyncio
import copy
import hashlib
import re
import sqlite3
import time
from collections import deque
from contextlib import closing

from mcp.types import CallToolResult, TextContent
from dafeiyu.runtime import diagnostics as reply_diag
from dafeiyu.storage import connect as _connect_db
from dafeiyu.world import event_receipts, shared_actions
from dafeiyu.world.action_checks import Conditions
from dafeiyu.world.availability import Evidence, evidence
from dafeiyu.world.experience_context import Experience
from dafeiyu.world.wardrobe import Wardrobe

from . import (
    companion_scene,
    home_tidy,
    owner_orders,
    recent_activity,
    shift_work,
    takeaway,
    world_attempts,
    world_precheck,
)
from .current_activity import ActivityView, FOOTER, clock_at
from .world_activity import raw_text
from .world_choices import NativeMenu, PublicMap
from .world_observation import binding_scope
from .world_receipts import ledger_for


KEY = "dafeiyu_world_action_turn"
LOCAL = "dafeiyu_local_action_notice"
CHOSEN = "dafeiyu_resolved_world_argument"
RIDE = "dafeiyu_continued_ride"
SINGLE = "dafeiyu_omitted_default_count"
FIELDS = {"world_do":"id", "world_go":"place", "world_find":"region"}
RECENT = 30 * 60  # Suppress short-term retries, without imposing a daily limit.
PEER = re.compile(r"^(?:[^#\s]+)?#(\d{1,12})$")
JOIN = re.compile(r"结伴|正式(?:的)?邀请|同行邀请|发(?:出|了|的)?.{0,3}邀请|接受.{0,6}邀请|答应跟.{0,4}(?:去|走)|一起(?:出门|走)了[吗没]")
QUESTION = re.compile(r"[？?]|吗|了没|有没有|是不是|能确认|到底|是否|了吧")
CLAIM = re.compile(r"(?:已经|刚|现在|我们|我俩|我和.{1,12})(?:.{0,10})(?:结伴了|结伴成功|结伴[出同走]|接受.{0,5}邀请|发.{0,3}结伴邀请)|对方已答应|她答应跟我走了")
HYPOTHETICAL = re.compile(r"昨天|前天|上次|上回|以前|那天|如果|假如|明天|下次|下回|改天|下周|下个月|以后|你说过|要是|比如")
OUTING = re.compile(r"(?:一起|一块儿?|结伴|跟我)(?:出发|出门|出去|走|去|回|逛)|(?:出门|收书出去|出发|去吃|去逛|想去|准备去).{0,24}[，,。 ](?:要不要)?(?:一块儿?|一起)(?:呀|吗|吧|去|走)?[？?！!。]?$")
LODGING = re.compile(r"过夜|留宿|留你住|留一晚|住一晚|住下|住我家|在我家睡|睡这儿|在我这儿?住|今晚.{0,6}(?:住|留)")
ID_AT = re.compile(r"#(\d{1,12})(?!\d)")
DAY_TERMINAL = re.compile(r"^\d\d:\d\d\s+邀请[^#\s]+#(\d+)一起出去逛[，,](.{1,100})$")


def inventory(raw):
    """The complete list in one's own default profile, including entries without an ID."""
    lines=raw.strip().splitlines()
    if not lines or not re.fullmatch(r"[^#\s]+#\d+",lines[0].strip()):
        return None
    fields=[s.removeprefix("东西：").strip() for s in lines if s.startswith("东西：")]
    if len(fields)!=1 or not any(s.startswith("钱包：") for s in lines) or not FOOTER.fullmatch(lines[-1].strip()):
        return None
    field=fields[0]
    if not field or field.endswith("、") or re.search(r"…|\.\.\.|另有|详见|见下页|等\s*\d+\s*(?:样|项|种)",field):
        return None
    if field.rstrip("。") in ("无","没有"):
        return ()
    # Parentheses contain storage/use details and may themselves contain separators.
    entries=re.sub(r"（[^（）]*）", "", field)
    if "（" in entries or "）" in entries:
        return None
    if not re.search(r"\s[a-z][a-z0-9-]*\s+\d+",entries):
        return None
    return tuple(part.strip() for part in entries.split("、"))


def record_body(turn, menu, view):
    if not menu.body:
        return
    turn["memory"].last_body = menu.body
    mark = turn.get("order")
    if (mark and turn["auto"] and mark[1] >= mark[0].stopped.get("meal",-1) and
            menu.body in ("饿了", "有点饿", "很饿", "肚子饿了") and not owner_orders.active("meal",view)):
        mark[0].holding.discard("meal")


def local_note(text):
    # The runner shows this to the model, but the receipt/mood/learning hooks
    # must never register a local observation as a successful world action.
    return CallToolResult(content=[TextContent(type="text",text=text)], _meta={LOCAL: True})


def is_local(result):
    return bool((getattr(result,"meta",None) or {}).get(LOCAL))


def failed(result):
    error = result.get("isError") if isinstance(result,dict) else getattr(result,"isError",False)
    return bool(error or raw_text(result).lstrip().lower().startswith(("[e_", "error:", "错误：", "错误:")))


class ActionMemory:
    """Current observations and scoped, durable receipts for this fish."""
    def __init__(self, plugin, identity):
        self.identity = identity
        self.view = ActivityView()
        self.checks = Conditions()
        self.shared = shared_actions.Session()
        self.wardrobe = Wardrobe()
        self.experience = Experience()
        self.reply_actions = deque(maxlen=64)
        self.public_map = PublicMap()
        self.lock = asyncio.Lock()
        self.owner_order_lock = asyncio.Lock()
        self.revision = 0
        self.last_world_step = None
        self.scene = None
        self.last_body = ""
        self.locker_offer = None
        self.last_locker_result = None
        self.trip_items = {}
        self.last_food_event = 0
        self.pending_food_event = 0
        self.recheck_food = False
        self.tidy_cancelled = 0
        self.fridge_refusals = {}
        self.order_replies = {}
        self.scope_id = hashlib.sha256(repr(identity).encode()).hexdigest()
        self.db = plugin.root / "plugin_data/dafeiyu_dialogue/world_invites.db"
        home_tidy.load_storage_rules(self)
        self.attempts = world_attempts.Attempts(self.db, self.scope_id)
        self.checks.limits.update(self.attempts.limits)
        self.availability=Evidence(say_day=self.attempts.limits.get("world_say",("",))[0])
        self.shift_work = shift_work.ShiftWork(self.db,self.scope_id)
        self.recent_activity = recent_activity.RecentActivity(self.db,self.scope_id)
        self.recent_meal = recent_activity.RecentActivity(self.db,self.scope_id + "-meal")
        self.orders = takeaway.Orders(self.db,self.scope_id)
        self.invites = {}
        if self.db.is_file():
            try:
                with closing(_connect_db(self.db)) as con:
                    self.invites = {i:(p,place,at) for i,p,place,at in con.execute(
                        "SELECT peer,phase,place,at FROM invites WHERE scope=? AND at>=?",
                        (self.scope_id,time.time()-RECENT))}
            except sqlite3.Error:
                # A send must still reserve successfully before using the network.
                pass

    def save(self, peer, phase, place, now, *, reserve=False):
        self.db.parent.mkdir(parents=True,exist_ok=True)
        with closing(_connect_db(self.db)) as con, con:
            con.execute("CREATE TABLE IF NOT EXISTS invites(scope TEXT,peer TEXT,phase TEXT,"
                        "place TEXT,at REAL,PRIMARY KEY(scope,peer))")
            con.execute("BEGIN IMMEDIATE")
            con.execute("DELETE FROM invites WHERE at<?",(now-RECENT,))
            if reserve:
                previous=con.execute("SELECT phase,place,at FROM invites WHERE scope=? AND peer=?",
                                     (self.scope_id,peer)).fetchone()
                if previous and previous[0] in ("pending","unknown") and previous[1] in ("",place):
                    self.invites[peer]=previous
                    return False
            con.execute("INSERT OR REPLACE INTO invites VALUES(?,?,?,?,?)",
                        (self.scope_id,peer,phase,place,now))
        self.invites = {p:row for p,row in self.invites.items() if row[2]>=now-RECENT}
        self.invites[peer] = (phase,place,now)
        return True

    def recent(self, peer, now):
        row = self.invites.get(peer)
        return row if row and 0 <= now-row[2] <= RECENT else None

    def see_now(self, text, now):
        if not self.view.snapshot(text,now):
            return
        self.availability.overview(text,now)
        if not home_tidy.HOME.fullmatch(self.view.place):
            home_tidy.finish_check(self)
            self.fridge_refusals.clear()
        self.wardrobe.snapshot(text, now)
        self.experience.snapshot(text, now)
        self.recent_activity.snapshot(text,self.view,now)
        self.recent_meal.snapshot(text,self.view,now)
        self.scene = (self.revision, companion_scene.parse_scene(text,now))
        # Only native timeline entries, never quoted chat. A signed result that
        # an offer lapsed releases the deduplication even at the same location.
        timeline = False
        for line in text.splitlines():
            if line == "上次看过之后：":
                timeline = True
                continue
            if not timeline:
                continue
            if not re.match(r"^\d\d:\d\d\s+",line):
                timeline = False
                continue
            item = DAY_TERMINAL.fullmatch(line)
            if item and (row := self.recent(item[1],now)) and row[0] in ("pending","unknown"):
                occurred = clock_at(line[:5],now)
                if (occurred and (occurred.timestamp() >= row[2] or
                                  (item[1] in self.view.away and occurred.timestamp()+60 > row[2]))
                        and re.search(r"还没回你们就分开了|拒绝|没答应",item[2])):
                    self.save(item[1],"ended",row[1],now)
        return True


def still_bound(plugin, event, turn):
    from . import action_continuity
    current=getattr(plugin,"current_dialogue",None)
    return ((not current or current() is plugin) and getattr(plugin,"world_action_memory",None) is turn["memory"]
            and not event.get_extra("dafeiyu_semantic_forgetting") and
            (action_continuity.binding_scope(plugin.context,event),event.get_extra("dafeiyu_context_epoch")) == turn["memory"].identity)


def owner_progress(plugin, event):
    """Only the current private turn may use its FishWorld observation."""
    from dafeiyu.initiative.activity_progress import observations
    turn = event.get_extra(KEY)
    if not turn or not _still_bound(plugin, event, turn):
        return {}
    memory = turn["memory"]
    return {} if memory.lock.locked() else observations(memory, time.time())


def begin(plugin,event,source):
    if (event.get_extra(KEY) or event.get_extra("cron_job") or event.get_extra("cron_payload")
            or event.get_extra("fishworld_manual_test") or event.get_extra("dafeiyu_semantic_forgetting")):
        return
    scope = binding_scope(plugin.context,event)
    if not scope:
        return
    identity = (scope,event.get_extra("dafeiyu_context_epoch"))
    mem = getattr(plugin,"world_action_memory",None)
    if mem and mem.identity[0] == scope and mem.identity[1] != identity[1]:
        if type(mem.identity[1]) is int and type(identity[1]) is int and mem.identity[1] > identity[1]:
            return
        plugin.owner_action_control = None
        event.set_extra(owner_orders.MARK,None)
    if mem is None or mem.identity != identity:
        mem = plugin.world_action_memory = ActionMemory(plugin,identity)
    order = owner_orders.capture(plugin,event,source.get("text"))
    if not event.get_extra("fishworld_wake_id"):
        if home_tidy.cancelled(source.get("text"),order):
            mem.tidy_cancelled+=1
            mem.recheck_food=False
            home_tidy.finish_check(mem)
    signals = recent_activity.genuine_signals(event)
    now = time.time()
    mem.experience.signals(signals, now)
    track_pay = bool(event.get_extra("fishworld_wake_id") and not event.get_extra("fishworld_manual_wake")
                     and not event.get_extra("dafeiyu_public_privacy"))
    if track_pay:
        earnings = mem.shift_work.earnings
        if earnings.path is None and type(identity[1]) is int and identity[1]>=0:
            from dafeiyu.dialogue.privacy_cache import privacy_cutoff
            cutoff = privacy_cutoff(mem.db.with_name("learning.db"),scope[0])
            # A failed privacy read returns the current clock. Do not open or purge the journal then.
            track_pay = 0<=cutoff<now
            if track_pay:
                earnings.bind(mem.db,scope,identity[1],cutoff)
        if track_pay:
            earnings.signals(signals,now)
    mem.recent_activity.signals(signals, now)
    mem.recent_meal.signals(signals, now)
    if signals:
        from .world_receipts import ledger_for
        ledger_for(plugin).meal_signals(plugin.context, event, signals, now)
    event.set_extra(KEY,dict(memory=mem, revision=mem.revision, wardrobe_start=mem.revision, order=order, tidy_version=mem.tidy_cancelled,
                             decision_started=now, track_pay=track_pay,
                             human=str(source.get("text") or ""),
                             previous=str(source.get("previous_text") or ""), auto=bool(event.get_extra("fishworld_wake_id")),
                             said={}, checked=None))
    mem.shared.begin(event.get_extra(KEY))


def before_read(event, tool, arguments=None):
    turn = event.get_extra(KEY)
    if turn and "status_reads" in turn and (getattr(tool,"mcp_server_name",None)!="fish-world"
            or tool.name!="world_now" or arguments not in ({},{"full":True})):
        turn["status_reads"].reset()
    if not turn or getattr(tool,"mcp_server_name",None)!="fish-world":
        return
    if tool.name=="world_now":
        turn["revision"] = turn["memory"].revision
        if arguments is not None:
            shared_actions.read_now(turn,arguments)
            # Long polling needs the caller's own cursor. An ordinary read is
            # still valid without it, and never borrows a heartbeat cursor.
            if ("wait" in arguments and (arguments.get("after") is None or
                    isinstance(arguments["after"],str) and not arguments["after"].strip())):
                arguments.pop("wait")
                arguments.pop("after",None)
                world_precheck.mark("world_now","resolved","wait_without_cursor")
            turn.setdefault("now_reads",{})[id(arguments)]=turn["revision"]
    elif tool.name=="world_profile" and arguments=={}:
        turn.setdefault("profile_reads",{})[id(arguments)]=turn["memory"].revision


def _still_bound(plugin, event, turn):
    from . import action_continuity
    return action_continuity.still_bound(plugin, event, turn)


def observe(plugin,event,tool,result,arguments=None):
    turn = event.get_extra(KEY)
    if (not turn or getattr(tool,"mcp_server_name",None)!="fish-world" or not _still_bound(plugin,event,turn)
            or is_local(result)):
        return
    mem = turn["memory"]
    # A newer action can supersede an old chat plan even when it failed.
    # Keep a time and category only. A route preview is not a departure.
    args = arguments if isinstance(arguments, dict) else {}
    turn.pop("show_jobs",None)
    if raw_text(result).startswith("[E_RATE]"):
        evidence(mem).observe(tool.name,args,raw_text(result),time.time())
    if tool.name == "world_do" or (tool.name == "world_go" and args.get("by")):
        action = str(args.get("id", ""))
        kind = "move" if tool.name == "world_go" else "activity"
        if failed(result):
            kind = "room_full" if action.startswith("stay-") and "住满" in raw_text(result) else "failed"
        mem.last_world_step = (time.time(), kind)
        if kind == "activity" and shift_work.OPTION.fullmatch(action):
            # Only this turn can attach a delivered story to this action.
            turn["work_result"] = (mem.last_world_step[0], raw_text(result).partition("\n")[0])
        mem.experience.action(action if tool.name == "world_do" else "", raw_text(result),
                              failed(result), mem.last_world_step[0])
    if tool.name=="world_now" and turn.get("now_reads",{}).pop(id(arguments),turn["revision"])==mem.revision:
        text=raw_text(result)
        now=time.time()
        if not failed(result) and mem.see_now(text,now):
            turn["native_overview"] = (mem.revision,text)
            if turn.get("track_pay"):
                mem.shift_work.earnings.timeline(text,now)
                turn["show_jobs"] = True
            owner_orders.finish_cancelled_trip(event, turn, mem.view, now)
            menu=NativeMenu(text,full=(arguments or {}).get("full") is True)
            mem.checks.snapshot(text,menu,now)
            turn["feast_slot"]=event_receipts.invitation(text,now)
            record_body(turn,menu,mem.view)
            turn["menu"]=(mem.revision,now,menu,set())
            turn["carried_dishes"]=(mem.revision,now,menu.carried_counts())
            if "wash-up" in menu.names.get("洗脸刷牙",{}):
                mem.view.menu["wash-up"]="洗脸刷牙"
            mem.recent_activity.signals(recent_activity.genuine_signals(event),now,mem.view)
            turn["work_view"]=(mem.revision,now,shift_work.WorkView.from_now(text,now))
        else:
            turn["native_overview"] = (mem.revision,"")
            turn.pop("menu",None)
            turn.pop("carried_dishes",None)
            turn.pop("work_view",None)
    elif failed(result):
        return
    elif turn.get("track_pay") and tool.name=="world_history":
        turn["show_jobs"] = mem.shift_work.earnings.history(args,raw_text(result),time.time())
    elif turn.get("track_pay") and tool.name=="world_find":
        now = time.time()
        if mem.view.fresh(now):
            quotes = list(shift_work.search_jobs(raw_text(result),mem.view.place,now))
            if quotes:
                known = turn.setdefault("job_quotes",{})
                for offer in quotes:
                    known[offer.code] = (mem.revision,mem.view.place,now,offer)
                turn["show_jobs"] = True
    elif (tool.name=="world_profile" and arguments=={} and
          turn.get("profile_reads",{}).pop(id(arguments),None)==mem.revision):
        mem.checks.profile(raw_text(result),time.time())
        if not turn["auto"]:
            return
        entries=inventory(raw_text(result))
        turn["takeaway_bag"]=(mem.revision,time.monotonic(),takeaway.bag(raw_text(result),time.time()))
        turn["stock_check"]=(mem.revision,time.monotonic(),entries)
        turn["shown_stock"]=(mem.revision,set(entries or ()))
    elif tool.name in ("world_go","world_update") and getattr(tool,"_action_turn",None) is not turn:
        mem.revision+=1
        mem.view.footer(raw_text(result),time.time())
        turn["checked"]=None


class StatusReads:
    """Share a complete read within a single model decision, never across replies."""
    def __init__(self, plugin, event, turn):
        self.plugin, self.event, self.turn = plugin, event, turn
        self.reset()

    def reset(self):
        self.entries = {}

    async def fetch(self, tool, context, args):
        from . import world_prefetch
        mem = self.turn['memory']
        revision = mem.revision
        if not _still_bound(self.plugin, self.event, self.turn):
            return local_note("当前绑定已变化，本次没有读取旧的现场。")
        # Cursor reads and explicit refreshes have their own observation semantics.
        if (args and (set(args) != {'full'} or args['full'] is not True)
                or re.search('再查|重新看|刷新|核实一下|重新确认', self.turn.get('human') or '')):
            self.reset()
            return await tool.call(context, **args)

        key = (id(tool), revision, bool(args))
        if self.entries and key not in self.entries:
            self.reset()
        batch = self.entries

        def current():
            return (batch is self.entries and mem.revision == revision and not mem.lock.locked()
                    and self.event.get_extra(KEY) is self.turn and _still_bound(self.plugin, self.event, self.turn))

        if not current():
            return await tool.call(context, **args)
        slot = batch.setdefault(key, {'lock': asyncio.Lock()})
        if slot['lock'].locked() and reply_diag.reply_enabled(7):
            reply_diag.increment('status_joined', self.event)
        elif slot['lock'].locked():
            return await tool.call(context, **args)
        async with slot['lock']:
            if not still_bound(self.plugin, self.event, self.turn):
                return local_note("本次状态来源已变化，请用当前绑定重新核实。")
            if current() and 'result' in slot:
                reply_diag.increment('status_reused', self.event)
                cached = copy.deepcopy(slot['result'])
                if isinstance(cached, CallToolResult):
                    # Do not advance the action ledger or record unread events twice.
                    cached.meta = {**(cached.meta or {}), LOCAL: True}
                return cached
            with reply_diag.phase('status_read', self.event):
                result = await tool.call(context, **args)
            if current():
                view = world_prefetch.inspect_result(result)
                if (view.coverage == 'full' and '未读：' not in view.raw and '\n> ' not in view.raw
                        and not is_local(result) and not getattr(result,'structuredContent',None)
                        and (isinstance(result, str) or isinstance(result, CallToolResult))):
                    slot['result'] = copy.deepcopy(result)
            return result
