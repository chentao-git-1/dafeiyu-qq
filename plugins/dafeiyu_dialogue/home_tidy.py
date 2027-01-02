"""Store food at home and pack for a chosen trip under the existing action lock."""
import asyncio
from contextlib import closing
import hashlib
import logging
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time

from dafeiyu.world.home_storage import Home, Move, inventory, _MISSING
from dafeiyu.world.observation import personal_fields
from dafeiyu.world.recent_activity import genuine_signals
from . import owner_orders, world_attempts, world_precheck
from .route_receipts import fish_tool
from .world_activity import raw_text
from .world_receipts import ledger_for


LOG=logging.getLogger(__name__)
# FishWorld allows 30 MCP calls per minute. Optional housekeeping must leave
# room for the wake, the original trip and other choices in the same turn.
PACKING_CALLS=25
ITEM_ERROR=re.compile(r"^\[E_(RULE|UNKNOWN|NOT_FOUND|FORMAT)\]")
NO_SPACE=re.compile(r"装不下|放不下|放满了|拿不下了|已(?:经)?满|没有空格|(?:容量|空间|格子?)(?:不足|不够)")
HOME=re.compile(r"家(?: · [^·\n]{1,16})?")
ROOMS={"厨房","客厅","卫生间","卧室","书房","阳台","院子","家","home"}
MODE={"walk","bike","ebike","bus","subway","taxi","car","metro"}
BACKGROUND=re.compile(r"听广播|洗衣服|洗衣机洗衣(?:服)?|(?:电饭锅|电饭煲)(?:煮|焖)(?:白?米)?饭")
# Only independent home activities. Never interpose on a food choice,
# an inventory command, a purchase, a message, a work option or a journey.
HOME_ACTIVITY=frozenset(("dishes","yoga","foot-soak","bath","wash-up","stretch","clean","tidy",
                         "trim-nails","sleep","nap","rest","window","wipe-windows","read",
                         "study","journal","diary","radio","laundry"))
NO_DISCARD=re.compile(r"(?:别|不要|不用|先不|暂不|不许|不能|别再).{0,8}(?:扔|丢|清理|处理食物)|(?:留着|保留).{0,6}(?:食物|食材|剩菜)")
DIRECT=re.compile(r"(?:别|不要|不必|不用|无需|先不|跳过|免得).{0,6}(?:收拾|整理|收纳|放东西|放回|放进|存东西|收东西|动背包|冰箱|柜子|储物柜)"
                  r"|(?:直接|赶快|赶紧|快点|马上|立即|立刻|现在就|赶时间).{0,5}(?:出发|出门|走|去|到|骑车)|赶时间|来不及|要迟到|带上全部|全部带上|全带上")


def occupied(view,raw):
    """The overview lists hands-free activities under 同时. A shift always takes precedence."""
    if not view.running:return False
    fields=personal_fields(raw)
    if fields.get("你在")!=view.place:return True
    parallel={p.partition("（")[0].strip() for p in fields.get("同时","").split("、") if "下班" not in p}
    active={p.partition("（")[0].strip() for p in fields.get("在做","").split("、")}
    return any(not BACKGROUND.fullmatch(name) and (name not in parallel or name in active)
               for name in view.running)


def busy_now(turn,event,now):
    mem=turn["memory"]
    prior=turn.get("native_overview")
    if prior and prior[0]==mem.revision and prior[1] and mem.view.fresh(now):
        return occupied(mem.view,prior[1])
    # A newly started activity supersedes the overview which prompted it.
    # Do not issue an inventory read into the activity we just started.
    guard=event.get_extra("fishworld_heartbeat_travel_guard")
    activity=getattr(guard,"activity",None)
    if (activity and getattr(guard,"snapshot",None) is event.get_extra("fishworld_heartbeat_snapshot")
            and now<activity[1]):
        return True
    return mem.view.fresh(now) and any(not BACKGROUND.fullmatch(label) and end and end>now
                                       for label,end in mem.view.running.items())


def cancelled(human,mark):
    text=human if isinstance(human,str) else ""
    return (owner_orders.blocked(mark,"travel") or bool(NO_DISCARD.search(text))
            or bool(DIRECT.search(text)))


def finish_check(mem,stamp=0):
    """Retire a reminder, never a list of previous inventory commands."""
    mem.last_food_event=max(mem.last_food_event,mem.pending_food_event,stamp)
    mem.pending_food_event=0


def recent_calls(tool):
    client=getattr(tool,"mcp_client",None)
    wrapper=getattr(client,"call_tool_with_reconnect",None)
    return getattr(wrapper,"__dict__",{}).get("_fishworld_recent_calls")


def refusal_kind(text):
    first=text.partition("\n")[0]
    for tag,pattern in (("capacity",NO_SPACE),("stable",r"不会坏|不会变质|不用冷藏|不需要冷藏|不用放冰箱"),
                        ("already",r"已经.{0,8}冰箱|都在冰箱"),("amount",r"不够|没有这么多|数量|count"),
                        ("location",r"厨房|储物柜|柜子|柜里|在家里|身上|带着|先取|先拿"),
                        ("unsupported",r"不能放|不能冷藏|放不进|不适合|不可以放|只能放")):
        if re.search(pattern,first):return tag
    return "other"


def load_storage_rules(mem):
    """Only receipt-proven shelf rules survive leaving home and process restarts."""
    mem.storage_scope=hashlib.sha256(repr(mem.identity[0]).encode()).hexdigest()
    mem.shelf_rules=set()
    if not mem.db.is_file():return
    try:
        with closing(_connect_db(mem.db.resolve().as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='home_cold_rules'").fetchone():
                mem.shelf_rules.update(r[0] for r in db.execute(
                    "SELECT code FROM home_cold_rules WHERE scope=?",(mem.storage_scope,)))
    except sqlite3.Error:
        LOG.warning("[home-fridge] rules_read=unavailable")


def learn_storage_rule(mem,code,stable):
    if (not hasattr(mem,"shelf_rules") or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}",code)
            or code.startswith(("dish-","takeaway-","takeout-","fish-")) or stable==(code in mem.shelf_rules)):
        return
    if stable:mem.shelf_rules.add(code)
    else:mem.shelf_rules.discard(code)
    try:
        with closing(_connect_db(mem.db,timeout=.25)) as db,db:
            db.execute("CREATE TABLE IF NOT EXISTS home_cold_rules(scope TEXT,code TEXT,at REAL,PRIMARY KEY(scope,code))")
            if stable:
                db.execute("INSERT OR REPLACE INTO home_cold_rules VALUES(?,?,?)",(mem.storage_scope,code,time.time()))
            else:
                db.execute("DELETE FROM home_cold_rules WHERE scope=? AND code=?",(mem.storage_scope,code))
    except sqlite3.Error:
        LOG.warning("[home-fridge] rules_write=unavailable")


def cold_choices(mem,home,plan,carried):
    return home.refrigerate(plan,carried,shelf_rules=getattr(mem,"shelf_rules",()))


def recently_refused(mem,move):
    prior=mem.fridge_refusals.get(move.action)
    if not prior or prior[1]!=move:return False
    # Only explicit, item-specific rules last for the current stay. A new
    # stock state, leaving home or a deliberate manual choice is independent.
    return (0<=time.monotonic()-prior[0]<300 or len(prior)>2 and prior[2] in ("stable","unsupported"))


def observe(turn,action,raw,now):
    mem=turn["memory"]
    if action.startswith("carry-") and re.match(r"^好的[，。]\s*你(?:带上了|拿出了|从.+拿出)",raw):
        mem.trip_items[action[6:]]=now
    if action.startswith(("fridge-","leave-","throw-")) and raw.startswith(("好的，","好的。")):
        if action.startswith("fridge-"):
            learn_storage_rule(mem,action[7:],False)
            mem.fridge_refusals.pop(action,None)
        mem.trip_items.pop(action.partition("-")[2],None)
        turn.setdefault("stored_here",set()).add(action)


async def review_food(plugin,event,turn,args):
    """Recheck a model-initiated food action against this binding, never a quoted message."""
    from .action_continuity import current_overview,read_order_view,still_bound
    turn.pop("verified_discard",None)
    action=args.get("id","")
    if not isinstance(action,str) or not action.startswith(("fridge-","throw-")):return ""
    throwing=action.startswith("throw-")
    code=action.partition("-")[2]
    human="" if turn["auto"] else turn.get("human","")
    if throwing and NO_DISCARD.search(human):return "这次本人说了不要丢弃，未执行。"
    if not turn["auto"] and not re.search(r"不新鲜|坏掉|坏了|变质|过期|腐烂",human):return ""
    if throwing and action in turn.get("stored_here",()):
        return "这次已处理过这个编号，请看新库存，没有再次丢弃。"
    mem=turn["memory"]
    if not HOME.fullmatch(mem.view.place):return ""
    home=Home.read(current_overview(event,turn),mem.view.place) if mem.view.fresh(time.time()) else None
    if throwing or not home:
        if not fish_tool(turn.get("tools"),"world_now"):
            return "暂时无法核实食物的状态，未丢弃。" if throwing else ""
        raw,view,_=await read_order_view(plugin,event,turn)
        if not still_bound(plugin,event,turn) or world_precheck.stopped(turn,event):
            return "现场或会话已变化，未处理食物。"
        if throwing and view and occupied(view,raw):
            return "当前活动还在进行，暂时没丢弃。"
        home=Home.read(raw,view.place) if view else None
    if not home:return "没有完整的自家清单，这次没有丢弃。" if throwing else ""
    food=home.foods().get(code)
    if not throwing:
        if food and home.stale_count(food)!=0:
            return "这批食物新鲜度有问题，未放进冰箱。先核实不新鲜的是哪几件或哪盘，只清理已确认的部分。"
        stored=(home.cold or {}).get(code)
        total=home.ingredients.get(code) or home.owned.get(code)
        if stored and (code.startswith("dish-") or total and not total.carried()
                       and (stored.count,stored.unit)==(total.count,total.unit)):
            return "最新自家清单显示这批已经全部在冰箱里，没有重复冷藏。"
        return ""
    if not food and code in home.owned and code not in home.ingredients and not code.startswith("dish-"):
        return "" if turn["auto"] else "未核实它是不新鲜的食物，这次没有丢弃。"
    move=next((m for m in home.discard() if m.action==action),None)
    if not move:
        return "新清单没有确认这个编号和不新鲜的数量，这次没扔。不要凭时间或猜测清理。"
    if ("count" in args and type(args["count"]) is not int) or args.get("count")!=move.arguments().get("count"):
        return ("每盘熟菜只按确切的 throw-dish-编号处理，不填 count。" if code.startswith("dish-")
                else f"最新清单只能确认 {move.amount} {move.item.unit}不新鲜。这次没扔，需要精确指定 count={move.amount}。")
    if world_attempts.storage_pending(mem,action):
        return "上次丢弃结果还不确定，未再丢弃。"
    turn["verified_discard"]=True
    return ""


def protected(mem):
    now=time.time()
    return {code for code,at in mem.trip_items.items() if 0<=now-at<=1800}


def food_to_carry(turn):
    # A recipe or a plan to refrigerate a dish also mentions the food by name.
    # Only a choice to take it along should keep it out of the fridge.
    request=turn.get("packing_plan","")
    if not turn["auto"]:request+=" "+turn.get("human","")
    clauses=re.split(r"[，。；！？,\n]",request)
    selected=[s for s in clauses if re.search(r"带|随身|路上吃|留给|送给|拿去|别收|别放|不要收|不要放",s)]
    return " ".join([turn.get("keep_items",""),*selected])


def discard_matches(move,before,after,raw):
    """A matching text receipt still needs the exact ID and remaining quantity."""
    item=move.item
    code=item.code
    if code in before.ingredients:
        # Home.read represents both incomplete and empty ingredient lists as {}.
        lines=[s for s in raw.splitlines() if s.startswith("你的食材（") and "）：" in s]
        if len(lines)!=1 or inventory(lines[0].partition("）：")[2]) is None:return False
    if code in before.plates:
        pages=re.findall(r"^能吃的（world_do[^\n]*(?:\n· [^\n]*)*",raw,re.M)
        if len(pages)!=1 or _MISSING.search(pages[0]):return False
        if re.search(r"\beat-"+re.escape(code)+r"(?![\w-])",pages[0]):return False
        for other,plate in before.plates.items():
            if other!=code and plate.name==item.name and other not in after.plates:return False
    for old,new in ((before.cold,after.cold),(before.cabinet,after.cabinet)):
        if code in (old or {}) and new is None:return False
    remaining=item.count-move.amount
    if not remaining:
        return all(code not in (rows or {}) for rows in
                   (after.owned,after.ingredients,after.plates,after.cold,after.cabinet,after.edibles))
    current=after.ingredients.get(code) if code in before.ingredients else after.foods().get(code)
    return bool(current and (current.name,current.unit,current.count)==(item.name,item.unit,remaining)
                and after.stale_count(current)==0)


def reconcile(mem,home,held=()):
    # Stock can resolve an old missing acknowledgement. It cannot prove who
    # moved the item, so this path never creates a new action receipt.
    if not mem.attempts.pending:return
    # No stale label is not evidence that an uncertain batch was replaced.
    for code,item in home.ingredients.items():
        if ("throw-"+code not in held and home.stale_count(item)==0
                and re.search(r"（(?:还|仍)?很?新鲜的?）",item.notes)):
            world_attempts.storage_observed(mem,"throw-"+code)
    for prefix,stock in (("leave-",home.cabinet),("fridge-",home.cold)):
        for code,stored in (stock or {}).items():
            owned=home.ingredients.get(code) or home.owned.get(code)
            if (code.startswith("dish-") or owned and owned.unit==stored.unit and owned.count==stored.count
                    and not owned.carried()):
                world_attempts.storage_observed(mem,prefix+code)


def describe(turn,raw,intention):
    mem=turn["memory"]
    if not mem.view.fresh(time.time()) or not HOME.fullmatch(mem.view.place):
        return None
    turn["packing_plan"]=str(intention or "")[:400]
    home=Home.read(raw,mem.view.place)
    if not home:return None
    plan=turn["packing_plan"]
    carried=protected(mem)
    packet={"在家整理":"先清理清单明确标成不新鲜、变质或已过期的食物，冰箱里的也算。只扔能确认的数量或那一盘，不凭猜测或放置时间扔东西。"
            "会坏的东西趁新鲜就冷藏，快过期的优先。熟菜、打包食品、鱼肉蔬菜先放。明确不用冷藏的留在柜子里，新批次有保鲜要求时再按新清单判断。"
            "冰箱里的食物可以直接做饭或吃。出门先把不用的随身物品收进柜子，食品另行核对。想带的东西或用途填 keep_items，赶时间可以 skip_tidy。"
            "去钓鱼前核对鱼竿和饵是否在身上，需要时自己按柜子清单取。操作结果以最新回执或库存为准。"}
    fridge=[m for m in cold_choices(mem,home,food_to_carry(turn),carried) if not recently_refused(mem,m)]
    shelf=sorted(item.name for item in home.foods(for_storage=True).values()
                 if home.shelf_stable(item,getattr(mem,"shelf_rules",())) and home.stale_count(item)==0)
    if shelf:packet["已核实不必冷藏"]=shelf
    put=home.put_away(plan,carried)
    discard=[m for m in home.discard() if not world_attempts.storage_pending(mem,m.action)]
    if discard:packet["核实后先扔掉"]=[dict(食物=m.item.name,**m.arguments()) for m in discard[:8]]
    if fridge:packet["厨房可先冷藏"]=[dict(食物=m.item.name,优先=m.urgent,**m.arguments()) for m in fridge[:8]]
    if home.fridge_free==0:packet["冰箱"]="已满，清理不新鲜的食物后再看余量，不扔新鲜食物腾位置"
    if put:packet["出门前可留在家的随身物品"]=[m.item.name for m in put[:12]]
    if home.cabinet_free==0:packet["储物柜"]="已满"
    return packet


def options(props):
    props["keep_items"]={"type":"string","description":"从家出发时，本次特意带的物品名、编号或用途，如钓鱼、种菜。只保留随身物品，不自动购买或取物。"}
    props["skip_tidy"]={"type":"boolean","description":"赶时间、另有打算或这次不整理时选 true，直接出发。"}


class Packing:
    def __init__(self,plugin,event,turn,context,args,plan):
        self.plugin,self.event,self.turn=plugin,event,turn
        self.context,self.args,self.plan=context,args,plan
        self.mem=turn["memory"]
        self.tools=turn["storage_tools"]
        self.revision=self.mem.revision
        self.cancelled_at=self.mem.tidy_cancelled
        self.carried=protected(self.mem)
        self.done=turn.setdefault("stored_here",set())
        self.counts={"fridge":0,"leave":0,"throw":0}
        self.shelved={}
        self.shelf_known=False
        self.transfer=False
        self.until=None
        self.used=0
        self.observed=0
        self.stage="inventory"
        self.available=PACKING_CALLS-turn.get("storage_calls",0)
        self.traffic=recent_calls(self.tools["world_do"])
        self.preserve_food=bool(not turn["auto"] and NO_DISCARD.search(turn.get("human","")))
        self.status="checked"
        self.reason="-"

    def room_for(self,n):
        # Existing per-turn bound plus all calls on this client's rolling
        # minute. Keep five calls clear for the departure and other decisions.
        # Recheck between operations in case another reader used the client.
        return (self.used+n<=self.available
                and (self.traffic is None or self.traffic.remaining(PACKING_CALLS)>=n))

    def current(self):
        from .action_continuity import still_bound
        mark=self.turn.get("order")
        return (still_bound(self.plugin,self.event,self.turn) and self.mem.revision==self.revision
                and self.cancelled_at==self.mem.tidy_cancelled
                and not world_precheck.stopped(self.turn,self.event) and not owner_orders.blocked(mark,"travel")
                and not (mark and mark[0].replacement and self.args.get("by")!=mark[0].replacement))

    async def read(self,room=""):
        from .action_continuity import read_order_view
        if not self.current():return None
        if not self.room_for(1):
            self.status="budget"
            return None
        self.used+=1
        raw,view,_=await read_order_view(self.plugin,self.event,self.turn)
        valid=self.current()
        if not valid or not view:
            self.reason="changed" if not valid else "no_overview"
            self.status="unavailable"
            return None
        if not HOME.fullmatch(view.place):
            finish_check(self.mem)
            self.reason="away"
            self.status="unavailable"
            return None
        if occupied(view,raw):
            self.reason="occupied"
            self.status="unavailable"
            return None
        home=Home.read(raw,view.place)
        if not home or room and room!=home.room:
            self.reason="inventory" if not home else "other_room"
            self.status="unavailable"
            return None
        reconcile(self.mem,home,self.done)
        return home

    def changed(self,raw):
        self.mem.revision+=1
        self.revision=self.mem.revision
        self.turn["checked"]=None
        self.mem.view.footer(raw,time.time())

    async def visit(self,home,room):
        from .action_continuity import failed,is_local
        if room not in home.rooms or not self.current():return None
        if not self.room_for(2):
            self.status="budget"
            return None
        # Only a native room name listed at the fish's own home. No city travel.
        self.used+=1
        result=await world_attempts._send(self.tools["world_go"],self.context,{"place":room})
        if not self.current() or is_local(result) or failed(result):
            self.status="unavailable"
            return None
        text=raw_text(result)
        self.changed(text)
        if not re.match(r"^好的[，。]\s*你走进了"+room+r"[。！]",text):
            self.status="unavailable"
            return None
        return await self.read(room)

    async def store(self,move):
        """Defer publishing a throw receipt until batch verifies the next inventory."""
        from .action_continuity import failed,is_local
        if not self.current():return "stop"
        mark=self.turn.get("order")
        if move.target=="throw" and mark and mark[0].sequence!=mark[1]:
            self.status="unconfirmed"
            return "stop"
        do=self.tools["world_do"]
        args=move.arguments()
        self.done.add(move.action)
        from .world_precheck import stock_check
        if move.target!="throw" and stock_check(self.event,self.turn,args,time.time()):
            self.trace(move,"full")
            return "full"
        # Disregard a previous meal's repeat_for. Storage has its own receipt key.
        subturn=dict(self.turn,new_intent="",verified_discard=move.target=="throw")
        self.used+=1
        reply=await world_attempts.submit(self.plugin,self.event,subturn,do,self.context,args)
        text=raw_text(reply).strip()
        if move.target=="throw" and not is_local(reply) and not text.startswith("[E_"):
            # submit releases its transport guard on a normal reply. Keep the
            # ID reserved across interruption and the existing inventory read.
            world_attempts.remember_discard(self.mem,move.action)
        if not self.current():
            self.status="unconfirmed"
            self.trace(move,"interrupted")
            return "stop"
        if not is_local(reply):self.changed(text)
        if is_local(reply) or failed(reply) or not move.confirmed(text):
            reason=re.match(r"^\[(E_[A-Z_]{1,24})\]",text)
            outcome="stop"
            if move.target!="throw" and not is_local(reply):
                if ITEM_ERROR.match(text):
                    outcome="full" if NO_SPACE.search(text.partition("\n")[0]) else "refused"
                elif not failed(reply) and text:
                    outcome="verify"
            if outcome!="verify":self.status="unconfirmed"
            if move.target=="fridge" and outcome=="refused" and text.startswith("[E_RULE]"):
                category=refusal_kind(text)
                self.mem.fridge_refusals[move.action]=(time.monotonic(),move,category)
                if category=="stable":learn_storage_rule(self.mem,move.item.code,True)
                LOG.info("[home-fridge] rule=%s",category)
            self.trace(move,outcome,reason[1] if reason else "local" if is_local(reply) else "receipt")
            return outcome
        receipt=(do,args,text,time.time())
        if move.target=="throw":return receipt
        self.record_receipt(*receipt)
        return "ack"

    def record_receipt(self,do,args,text,now):
        self.mem.checks.success("world_do",args,text,now)
        ledger_for(self.plugin).observe(self.plugin.context,self.event,do,args,text,False,now)
        try:
            from .world_activity import fish_for
            resident=fish_for(self.plugin,self.event,self.mem.identity[0])
            if callable(getattr(resident,"kitchen_receipt",None)):
                resident.kitchen_receipt(self.event,"world_do",args,text)
        except Exception as error:
            LOG.info("[home-storage] kitchen=%s",type(error).__name__)

    def trace(self,move,outcome,reason="-"):
        # Fixed error codes and native item kinds only. Never log private
        # instructions, full receipts, messages or an individual dish ID.
        item="dish" if move.item.code.startswith("dish-") else move.item.code
        LOG.info("[home-storage-move] target=%s item=%s count=%d outcome=%s reason=%s",
                 move.target,item,move.amount,outcome,reason)

    async def put_back(self,home,pickup):
        """Only undo our own confirmed pickup, following a definite refusal."""
        if not self.current() or not home or not self.room_for(6):return None
        code=pickup.item.code
        total=home.foods(for_storage=True).get(code)
        if (not total or (total.name,total.count,total.unit)!=(pickup.item.name,pickup.amount,pickup.item.unit)
                or home.stale_count(total)!=0 or home.cold is None or code in home.cold):
            self.trace(pickup,"stock_changed")
            return None
        shelf=await self.visit(home,"客厅")
        if (not shelf or not shelf.cabinet_pickup or code in shelf.cabinet
                or not shelf.cabinet_free or not self.current()):return None
        move=Move(pickup.item,"leave",pickup.amount)
        if move.action in self.done or world_attempts.storage_pending(self.mem,move.action):return None
        result=await self.store(move)
        if result not in ("ack","verify"):return None
        shelf=await self.read("客厅")
        stored=shelf and (shelf.cabinet or {}).get(code)
        if not stored or (stored.name,stored.unit,stored.count)!=(move.item.name,move.item.unit,move.amount):
            self.trace(move,"return_unconfirmed")
            return None
        self.plugin.review_stats["storage_returned"]+=1
        self.trace(move,"returned")
        self.shelved=shelf.cabinet
        return await self.visit(shelf,"厨房")

    async def from_shelf(self,home,move):
        """Inspect one food batch. Do not pick anything up on an outbound trip."""
        code=move.item.code
        # Reserve 8 calls for two room reads, pickup and cooling with their
        # confirmations, plus 6 for a verified return to the shelf and kitchen.
        if not self.room_for(14) or self.until is not None and self.until-time.monotonic()<2:
            self.status="budget"
            return None
        shelf=await self.visit(home,"客厅")
        if not shelf:return None
        self.shelf_known=shelf.cabinet is not None
        self.shelved=shelf.cabinet or {}
        if not self.shelf_known or "厨房" not in shelf.rooms:
            self.status="unavailable"
            self.reason="no_cabinet_menu"
            if "厨房" in shelf.rooms:await self.visit(shelf,"厨房")
            return None
        if code not in self.shelved:
            # The food is loose. Process it with the regular kitchen batch.
            return await self.visit(shelf,"厨房")
        pickup=shelf.pickup_for(move,home.fridge_free)
        if (not pickup or not self.room_for(12) or not self.current()
                or self.until is not None and self.until-time.monotonic()<2
                or any(a in self.done or world_attempts.storage_pending(self.mem,a)
                       for a in ("carry-"+code,"leave-"+code))):
            self.done.add(move.action)
            self.trace(move,"kept_in_locker")
            return await self.visit(shelf,"厨房")
        self.done.add(move.action)
        result=await self.store(pickup)
        if result not in ("ack","verify"):
            return await self.visit(shelf,"厨房") if result in ("full","refused") else None
        emptied=await self.read("客厅")
        if not emptied or emptied.cabinet is None or code in emptied.cabinet:
            self.status="stock_unconfirmed"
            self.trace(pickup,"unverified")
            if emptied:await self.visit(emptied,"厨房")
            return None
        self.shelved=emptied.cabinet
        self.trace(pickup,"confirmed")
        self.plugin.review_stats["storage_pickup"]+=1
        kitchen=await self.visit(emptied,"厨房")
        if not kitchen or kitchen.cold is None:return None
        # Carrying changes the marker on the item, not its identity. Rebuild
        # the choice from the new kitchen, including freshness and priorities.
        current=next((m for m in cold_choices(self.mem,kitchen,food_to_carry(self.turn),self.carried)
                      if (m.action,m.item.name,m.item.unit,m.item.count,m.amount)==
                         (move.action,move.item.name,move.item.unit,move.item.count,move.amount)),None)
        if not current or not self.room_for(8) or self.until is not None and self.until-time.monotonic()<1:
            self.status="unconfirmed"
            if code not in kitchen.cold and kitchen.stale_count(move.item)==0:
                return await self.put_back(kitchen,pickup)
            return None
        outcome=await self.store(current)
        if outcome=="stop":return None
        latest=await self.read("厨房")
        if not latest:return None
        if outcome in ("ack","verify") and current.seen_in_stock(kitchen,latest):
            self.counts["fridge"]+=1
            self.plugin.review_stats["storage_transferred"]+=1
            self.trace(current,"transferred")
            return latest
        self.status="stock_unconfirmed"
        if outcome in ("refused","full") and latest.cold is not None and code not in latest.cold:
            # Remember the original shelf state, not its temporary carried flag.
            reason=self.mem.fridge_refusals.get(move.action,())
            self.mem.fridge_refusals[move.action]=(time.monotonic(),move,reason[2] if len(reason)>2 else "other")
            return await self.put_back(latest,pickup)
        self.trace(current,"transfer_unconfirmed")
        return None

    async def batch(self,home,target):
        self.stage=target
        def choices(snapshot):
            if target=="throw":return snapshot.discard()
            if target=="fridge":
                foods=cold_choices(self.mem,snapshot,food_to_carry(self.turn),self.carried)
                # A living-room list may order the queue, never establish a
                # quantity or authorize a move in the kitchen.
                def priority(m):
                    prior=self.shelved.get(m.item.code)
                    already_home=prior and prior.unit==m.item.unit and prior.count>=m.item.count
                    rank=m.cold_priority()
                    return min(2,rank),bool(already_home),rank
                return sorted(foods,key=priority)
            return snapshot.put_away(self.plan,self.carried)
        remaining=[m for m in choices(home) if m.action not in self.done]
        while remaining:
            move=remaining[0]
            if target=="fridge":
                if recently_refused(self.mem,move):
                    self.status="unconfirmed"
                    self.trace(move,"recent_refusal","E_RULE")
                    remaining=remaining[1:]
                    continue
                self.mem.fridge_refusals.pop(move.action,None)
            if world_attempts.storage_pending(self.mem,move.action):
                self.status="unconfirmed"
                self.trace(move,"pending")
                remaining=remaining[1:]
                continue
            if (target=="fridge" and home.outside_first and "客厅" in home.rooms
                    and not move.item.code.startswith("dish-") and not move.item.carried()
                    and move.item.code not in home.cold
                    and (not self.shelf_known or move.item.code in self.shelved)):
                if self.transfer:
                    home=await self.from_shelf(home,move)
                    if not home:return None
                    available=choices(home)
                    remaining=[m for m in remaining if m.action not in self.done and m in available]
                    continue
                if home.empty_bag or self.shelf_known and move.item.code in self.shelved:
                    self.trace(move,"kept_in_locker")
                    remaining=remaining[1:]
                    continue
            if not self.room_for(2):
                self.status="budget"
                return None
            before=home
            outcome=await self.store(move)
            if outcome=="stop":return None
            # Contents, free spaces and partial packs change after every write.
            home=await self.read(home.room)
            if not home:return None
            available=choices(home)
            if target=="throw":
                raw=self.turn["native_overview"][1]
                if not discard_matches(move,before,home,raw):
                    self.status="stock_unconfirmed"
                    self.trace(move,"mismatch")
                    return None
                self.record_receipt(*outcome)
                world_attempts.storage_observed(self.mem,move.action)
                outcome="ack"
            if outcome=="full":
                return home
            if outcome=="verify":
                if move.seen_in_stock(before,home):
                    self.observed+=1
                    self.trace(move,"stock")
                else:
                    self.status="unconfirmed"
                    self.trace(move,"mismatch")
                    if target!="leave":return home
            elif outcome=="ack" and any(m.action==move.action for m in available):
                self.status="stock_unconfirmed"
                self.trace(move,"unchanged")
                if target!="leave":return home
            elif outcome=="ack":
                self.counts[target]+=1
                self.trace(move,"confirmed")
            # Even after an item rejection, only other previously chosen IDs
            # with the same fresh quantities can proceed. Never retry this ID.
            if target=="throw":
                identities={(m.action,m.amount,m.item.name,m.item.count,m.item.unit) for m in remaining[1:]}
                remaining=[m for m in available if (m.action,m.amount,m.item.name,m.item.count,m.item.unit) in identities]
            else:
                remaining=[m for m in remaining[1:] if m in available]
        return home

    async def run(self,cold_only,food_only):
        home=await self.read("厨房" if cold_only else "")
        if not home:return
        # On a committed trip, deal with the actual bag before the pantry.
        # A refused snack, a slow refrigerator or an uncertain disposal must
        # never consume the entire opportunity to put gear away.
        if not cold_only and not food_only and home.put_away(self.plan,self.carried):
            self.stage="locker"
            if home.cabinet is None and "客厅" in home.rooms:
                home=await self.visit(home,"客厅")
                if not home:return
            if home.cabinet_free:
                home=await self.batch(home,"leave")
                if not home:return
        self.shelved=home.cabinet or {}
        self.shelf_known=home.cabinet is not None
        self.stage="kitchen"
        if not cold_only and home.cold is None and "厨房" in home.rooms:
            home=await self.visit(home,"厨房")
            if not home:return
        # Only a fresh, usable room read resolves an outstanding check.
        # A local stop, occupation or failed visit never reaches this point.
        if not self.current():return
        if food_only and home.cold is None:
            self.reason="no_fridge_menu"
            self.status="unavailable"
            return
        if not self.preserve_food:
            home=await self.batch(home,"throw")
            if not home:return
        if home.fridge_free:
            home=await self.batch(home,"fridge")
            if not home:return
        # A timeout or depleted call allowance is not a completed sweep. A
        # later natural turn will read current stock, never replay old writes.
        if self.current():
            self.turn["food_seen"]=True
            self.mem.recheck_food=False
            finish_check(self.mem)


async def prepare(plugin,event,turn,context,args,*,cold_only=False,entered=False,food_only=False):
    """Skip uncertainty rather than making a successful departure depend on storage."""
    mem=turn["memory"]
    # A real departure can be chosen in a bound owner conversation too.
    # Plain messages, previews and private requests to inspect a room do not pack.
    human="" if turn["auto"] else turn.get("human","")
    if ((not turn["auto"] and (cold_only or not args.get("by") or DIRECT.search(human)))
            or turn.get("managed") or not turn.get("storage_tools")
            or not (HOME.fullmatch(mem.view.place) or not mem.view.place and "出门" in human)
            or world_precheck.stopped(turn,event) or not fish_tool(turn.get("tools"),"world_now")):
        return
    prior=turn.get("native_overview")
    if prior and prior[0]==mem.revision and mem.view.fresh(time.time()) and occupied(mem.view,prior[1]):
        if not turn.get("skip_tidy"):mem.recheck_food=True
        return
    if food_only:
        if not turn["auto"] or turn.get("departure_checked") or turn.get("kitchen_checked") or turn.get("skip_tidy"):return
        turn["kitchen_checked"]=True
    elif cold_only:
        if (not entered and mem.view.place!="家 · 厨房") or turn.get("kitchen_checked"):return
        turn["kitchen_checked"]=True
    elif (turn.get("departure_checked") or args.get("by") not in MODE or not args.get("place")
          or args["place"] in ROOMS or args.get("interrupt_activity")):
        return
    else:
        turn["departure_checked"]=True
    label=next((label for key,label in mem.public_map.rows.get("places",()) if key==args.get("place")),"")
    # The owner's text can protect additional items here. It is never forwarded
    # to FishWorld, persisted or turned into a storage command.
    plan=" ".join((turn.get("packing_plan",""),str(args.get("place","")),label,turn.get("keep_items",""),human))
    session=Packing(plugin,event,turn,context,args,plan)
    session.transfer=bool(turn["auto"] and (food_only or entered) and not event.get_extra("fishworld_due_p0")
                          and not event.get_extra("fishworld_peer_notifications") and not event.get_extra("fishworld_board_offered")
                          and not event.get_extra("fishworld_manual_wake") and not event.get_extra("fishworld_manual_test"))
    try:
        budget=min(10.0,max(0.0,float(getattr(context,"tool_call_timeout",10) or 10)-2))
        if budget<1:return
        session.until=time.monotonic()+budget
        async with asyncio.timeout(budget):
            await session.run(cold_only,food_only)
    except TimeoutError:
        session.status="timeout"
    except Exception as error:
        session.status="unavailable"
        LOG.warning("[home-storage] check=%s",type(error).__name__)
    finally:
        if (session.reason=="occupied" and not turn.get("skip_tidy") and
                turn.get("tidy_version",mem.tidy_cancelled)==mem.tidy_cancelled):
            mem.recheck_food=True
        if (entered and session.transfer and session.status in ("budget","timeout") and session.current()
                and not mem.pending_food_event and HOME.fullmatch(mem.view.place)):
            # A natural kitchen visit can run out of time with food still in
            # the locker. Keep only a new inspection time for the next gap.
            mem.pending_food_event=int(time.time()*1000)
        turn["storage_calls"]=turn.get("storage_calls",0)+session.used
        for key,value in session.counts.items():plugin.review_stats["storage_"+key]+=value
        plugin.review_stats["storage_observed"]+=session.observed
        plugin.review_stats["storage_"+session.status]+=1
        LOG.info("[home-storage] result=%s fridge=%s locker=%s discarded=%s stock=%d stage=%s calls=%d reason=%s",session.status,
                 session.counts["fridge"],session.counts["leave"],session.counts["throw"],
                 session.observed,session.stage,session.used,session.reason)
    return True


async def after_home_event(plugin,event):
    """Only native home arrivals and completed meals can trigger an extra food check."""
    if not event.get_extra("fishworld_wake_id"):return
    try:
        await _check_food(plugin,event)
    except Exception as error:
        # A failed optional inventory check must not invalidate a finished reply.
        LOG.warning("[home-storage] check=%s",type(error).__name__)


def remember_food(turn,event,now):
    mem=turn["memory"]
    stamp=0
    for signal in genuine_signals(event):
        if not isinstance(signal,dict):continue
        at,kind,text=signal.get("t"),signal.get("kind"),signal.get("text")
        if type(at) is not int or not isinstance(text,str) or not 0<=now-at/1000<=900:continue
        if ((kind=="arrive" and re.match(r"^到达[：:]\s*家(?:[。！]|$)",text))
                or (kind=="done" and re.match(r"^做好了[：:]\s*\S",text))):
            stamp=max(stamp,at)
    if (turn.get("skip_tidy") or turn.get("departure_checked") or turn.get("food_seen")
            or owner_orders.blocked(turn.get("order"),"travel")
            or turn.get("tidy_version",mem.tidy_cancelled)!=mem.tidy_cancelled
            or mem.view.fresh(now) and not HOME.fullmatch(mem.view.place)):
        # An older turn must not clear a newer turn's reminder on cancellation.
        if turn.get("tidy_version",mem.tidy_cancelled)==mem.tidy_cancelled:
            finish_check(mem,stamp)
        return None
    # A busy arrival can last longer than the freshness window for a new
    # signal. Retain just its timestamp in the current binding, never wake the
    # resident for it or retain stock, quantities or a disposal instruction.
    if (getattr(mem,"recheck_food",False) and not mem.pending_food_event
            and mem.view.fresh(now) and HOME.fullmatch(mem.view.place) and not busy_now(turn,event,now)):
        stamp=max(stamp,int(now*1000))
    if stamp>max(mem.last_food_event,mem.pending_food_event):
        mem.pending_food_event=stamp
        LOG.info("[home-food] outcome=pending")
    return stamp


async def run_pending(plugin,event,turn,context,stamp,phase):
    """Both callers already hold the scoped action lock."""
    from .action_continuity import still_bound
    mem=turn["memory"]
    now=time.time()
    if (stamp is None or not mem.pending_food_event or not still_bound(plugin,event,turn)
            or not turn.get("storage_tools") or not mem.view.fresh(now)
            or not HOME.fullmatch(mem.view.place) or event.get_extra("fishworld_due_p0")
            or turn.get("kitchen_checked") or world_precheck.stopped(turn,event)
            or "skip_tidy" in turn and mem.view.place!="家 · 厨房"):
        return
    if busy_now(turn,event,now):
        LOG.info("[home-food] outcome=deferred reason=occupied phase=%s",phase)
        return
    pending=mem.pending_food_event
    await prepare(plugin,event,turn,context,{},food_only=True)
    if turn.get("food_seen"):
        if pending!=stamp:plugin.review_stats["storage_resumed"]+=1
        if phase=="before_activity":plugin.review_stats["storage_before_activity"]+=1
        LOG.info("[home-food] outcome=%s phase=%s","resumed" if pending!=stamp else "checked",phase)


async def before_activity(plugin,event,turn,context,action):
    """After the resident chooses, before an ordinary activity takes her hands."""
    if (not turn["auto"] or not isinstance(action,str)
            or not (action in HOME_ACTIVITY or action.startswith("read-"))
            or event.get_extra("fishworld_manual_wake") or event.get_extra("fishworld_manual_test")
            or not event.get_extra("fishworld_wake_id") or turn.get("managed")
            or event.get_extra("fishworld_peer_notifications") or event.get_extra("fishworld_plan_reminders")
            or event.get_extra("fishworld_board_offered") or turn.get("resume_shift")):
        return
    try:
        stamp=remember_food(turn,event,time.time())
        mem=turn["memory"]
        # After a reload no old action or reminder survives. A current, complete
        # kitchen menu with unchilled food is fresh evidence on its own. Only
        # use it once, before a freely chosen activity, never during inspection.
        prior=turn.get("native_overview")
        if (stamp==0 and not mem.pending_food_event and not mem.last_food_event and not mem.tidy_cancelled
                and not event.get_extra("fishworld_due_p0") and not turn.get("kitchen_checked")
                and "skip_tidy" not in turn and prior and prior[0]==mem.revision
                and mem.view.place=="家 · 厨房" and mem.view.fresh(time.time())):
            home=Home.read(prior[1],mem.view.place)
            if home and cold_choices(mem,home,food_to_carry(turn),protected(mem)):
                stamp=mem.pending_food_event=int(mem.view.observed*1000)
                LOG.info("[home-food] outcome=pending reason=kitchen_stock")
        await run_pending(plugin,event,turn,context,stamp,"before_activity")
    except Exception as error:
        LOG.warning("[home-storage] check=%s",type(error).__name__)


async def _check_food(plugin,event):
    from .action_continuity import KEY,still_bound
    turn=event.get_extra(KEY)
    if (not turn or not turn["auto"] or not event.get_extra("dafeiyu_generation_valid")
            or event.get_extra("fishworld_manual_wake") or event.get_extra("fishworld_manual_test")
            or not still_bound(plugin,event,turn)):
        return
    mem=turn["memory"]
    stamp=remember_food(turn,event,time.time())
    if stamp is None or not mem.pending_food_event or mem.lock.locked():return
    from astrbot.core.agent.run_context import ContextWrapper
    from types import SimpleNamespace
    async with mem.lock:
        ctx=ContextWrapper(context=SimpleNamespace(event=event),tool_call_timeout=12)
        await run_pending(plugin,event,turn,ctx,stamp,"after_turn")
