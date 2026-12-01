"""One native takeaway is one paid portion. Persist its identity before dispatch."""
import asyncio
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import hashlib
import json
import re
import sqlite3
import time

from astrbot.api import logger
from mcp.types import CallToolResult, TextContent

from .current_activity import FOOTER, clock_at
from .world_activity import raw_text
from .world_expenses import TAKEAWAY
from .world_observation import SHANGHAI
from .world_receipts import ledger_for


def digest(*parts):
    return hashlib.sha256(json.dumps(parts,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()[:40]


def occasion(event,auto):
    mid=str(getattr(getattr(event,"message_obj",None),"message_id","") or "")
    if not auto:
        return digest("qq",mid) if mid else ""
    ids=[r["id"] for r in (event.get_extra("fishworld_mood_events",[]) or []) if isinstance(r,dict) and r.get("id")]
    signals=[(r["kind"],r["t"],r["text"]) for r in (event.get_extra("fishworld_completion_signals",[]) or [])
             if isinstance(r,dict) and isinstance(r.get("kind"),str) and type(r.get("t")) is int and isinstance(r.get("text"),str)]
    return digest("events",sorted(set(ids)),sorted(set(signals))) if ids or signals else digest("wake",mid or event.get_extra("fishworld_wake_id"))


def bag(raw,now):
    """Only an unabridged, current own profile can establish that a dish is absent."""
    lines=raw.strip().splitlines()
    if not lines or not re.fullmatch(r"[^#\s]+#\d+",lines[0].strip()):return None
    footer=FOOTER.fullmatch(lines[-1].strip())
    stamp=clock_at(footer[1],now) if footer else None
    fields=[s[3:].strip() for s in lines if s.startswith("东西：")]
    if (not stamp or not -5<=now-stamp.timestamp()<=95 or len(fields)!=1
            or not any(s.startswith("钱包：") for s in lines)):return None
    field=fields[0]
    if field.rstrip("。") in ("无","没有"):return {}
    if not field or field.endswith("、") or re.search(r"…|\.\.\.|另有|详见|见下页|等\s*\d+\s*[样项种]",field):return None
    entries=[];depth=0;start=0
    for i,c in enumerate(field):
        if c=="（":depth+=1
        elif c=="）":
            depth-=1
            if depth<0:return None
        elif c=="、" and depth==0:
            entries.append(field[start:i]);start=i+1
    if depth:return None
    entries.append(field[start:])
    stock={}
    for entry in entries:
        title,detail,rest=entry.strip().partition("（")
        if not title:return None
        if not detail:
            if not re.search(r"\s[a-z][a-z0-9-]*\s+\d+",title):return None
            continue
        if re.search(r"(?:^|[，,])\s*带在身上\s*(?:[），,])",rest) and ("打包的" in rest or "eat-dish-" in title or "做的" in rest):
            name=re.sub(r"\s+eat-dish-\d+$","",title.strip())
            previous=stock.get(name,0)
            if previous is not None:stock[name]=previous+1
        elif "打包的" in rest and not re.search(r"家里|冰箱|储物",rest):
            return None
        elif not re.search(r"\s[a-z][a-z0-9-]*\s+\d+",title) and not re.search(r"冰箱|家里|储物",rest):
            # A display-only item of unspecified location cannot prove zero.
            stock.setdefault(title.strip(),None)
    return stock


def carried_menu(raw):
    """Menus may omit items; listed individual IDs are a lower bound, never a zero."""
    inside=False;items={}
    for line in raw.splitlines():
        if line.startswith("能吃的（world_do") and line.endswith("："):
            inside=True
            continue
        if inside and line.startswith("· "):
            head,sep,detail=line[2:].partition(" —— ")
            if sep and "带在身上" in detail:
                m=re.fullmatch(r"(.+?)\s+(eat-dish-\d+(?:、eat-dish-\d+)*)",head)
                if m:items.setdefault(m[1],set()).update(m[2].split("、"))
        else:inside=False
    return {meal:len(ids) for meal,ids in items.items()}


class Orders:
    def __init__(self,path,scope):
        self.path,self.scope=path,scope

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.path,timeout=2)) as db,db:
            db.row_factory=sqlite3.Row
            db.execute("CREATE TABLE IF NOT EXISTS takeaway_units(scope TEXT,action TEXT,goal TEXT,unit INTEGER,"
                       "base INTEGER,request TEXT,keyed INTEGER,phase TEXT,at REAL,meal TEXT,place TEXT,lease REAL,raw TEXT DEFAULT '',"
                       "PRIMARY KEY(scope,action,goal,unit),UNIQUE(scope,request))")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def rows(self,action,goal):
        with self.connection() as db:
            return db.execute("SELECT * FROM takeaway_units WHERE scope=? AND action=? AND goal=? ORDER BY unit",
                              (self.scope,action,goal)).fetchall()

    def pending(self,action):
        with self.connection() as db:
            return db.execute("SELECT * FROM takeaway_units WHERE scope=? AND action=? AND phase!='done' ORDER BY at LIMIT 1",
                              (self.scope,action)).fetchone()

    def latest_payment(self,action):
        with self.connection() as db:
            return db.execute("SELECT * FROM takeaway_units WHERE scope=? AND action=? AND phase='done' "
                              "ORDER BY rowid DESC LIMIT 1",(self.scope,action)).fetchone()

    def reserve(self,action,goal,unit,base,request,now,meal,place,lease,keyed,expected_last):
        with self.connection() as db:
            existing=db.execute("SELECT * FROM takeaway_units WHERE scope=? AND ((action=? AND goal=? AND unit=?) OR request=?)",
                                (self.scope,action,goal,unit,request)).fetchone()
            if existing:return existing,False
            pending=db.execute("SELECT * FROM takeaway_units WHERE scope=? AND action=? AND phase!='done' LIMIT 1",
                               (self.scope,action)).fetchone()
            if pending:return pending,False
            if expected_last is not None:
                last=db.execute("SELECT request FROM takeaway_units WHERE scope=? AND action=? AND phase='done' "
                                "ORDER BY rowid DESC LIMIT 1",(self.scope,action)).fetchone()
                if (last[0] if last else "")!=expected_last:return None,False
            db.execute("INSERT INTO takeaway_units(scope,action,goal,unit,base,request,keyed,phase,at,meal,place,lease) "
                       "VALUES(?,?,?,?,?,?,?,'sending',?,?,?,?)",(self.scope,action,goal,unit,base,request,keyed,now,meal,place,lease))
            return db.execute("SELECT * FROM takeaway_units WHERE scope=? AND request=?",(self.scope,request)).fetchone(),True

    def finish(self,row,meal,raw):
        with self.connection() as db:
            db.execute("UPDATE takeaway_units SET phase='done',meal=?,raw=? WHERE scope=? AND request=? AND phase!='done'",
                       (meal,raw,self.scope,row["request"]))

    def rejected(self,row):
        with self.connection() as db:
            db.execute("DELETE FROM takeaway_units WHERE scope=? AND request=? AND phase!='done'",(self.scope,row["request"]))

    def unknown(self,row):
        with self.connection() as db:
            db.execute("UPDATE takeaway_units SET phase='unknown',lease=0 WHERE scope=? AND request=? AND phase='sending'",
                       (self.scope,row["request"]))

    def reclaim(self,row,lease):
        with self.connection() as db:
            return bool(db.execute("UPDATE takeaway_units SET phase='sending',lease=? WHERE scope=? AND request=? "
                                   "AND phase!='done' AND lease<=?",(lease,self.scope,row["request"],time.time())).rowcount)


async def read(plugin,event,turn,name,args):
    from .world_outing import read_world
    return await read_world(dict(context=plugin.context,event=event,scope=turn["memory"].identity[0],tools=turn.get("tools")),name,args)


async def stock(plugin,event,turn,meal,target,now):
    mem=turn["memory"];version=mem.revision
    menu=turn.get("carried_dishes")
    if meal and menu and menu[0]==version and 0<=now-menu[1]<=90 and menu[2].get(meal,0)>=target:
        return menu[2][meal]
    prior=turn.get("takeaway_bag")
    if not prior or prior[0]!=version or time.monotonic()-prior[1]>8:
        raw=await read(plugin,event,turn,"world_profile",{})
        prior=(version,time.monotonic(),bag(raw,time.time()))
        turn["takeaway_bag"]=prior
    return prior[2].get(meal,0) if prior[2] is not None and meal else None


def definitive_rejection(raw):
    return bool(re.match(r"^\[E_(?:RULE|UNKNOWN|FORMAT|RATE|AUTH|SUSPENDED)\]",raw.lstrip()))


def payment(plugin,event,row):
    """Repair any interruption between recording a unit and importing its expense."""
    ledger_for(plugin).takeaway_payment(plugin.context,event,row["action"],row["raw"],row["at"],time.time())


async def recovery(plugin,event,turn,pending,quantity,supports_ids,additional):
    day=datetime.fromtimestamp(pending["at"],SHANGHAI).date().isoformat()
    history=await read(plugin,event,turn,"world_history",{"date":day,"query":"打包了"+pending["meal"],"limit":30})
    inventory=await read(plugin,event,turn,"world_profile",{})
    held=bag(inventory,time.time())
    footer=FOOTER.fullmatch(history.strip().splitlines()[-1]) if history.strip() else None
    observed=clock_at(footer[1],time.time()) if footer else None
    if not observed or not -5<=time.time()-observed.timestamp()<=95 or history.lstrip().startswith(("[","error:")) or held is None:
        return "暂时读不到完整的本人记录或随身物品，这次没有再付款。"
    meal=pending["meal"]
    if meal:
        place=re.escape(pending["place"]) if pending["place"] else r"[^，。\n]+"
        needle=re.compile(r"^(\d\d:\d\d)\s+在"+place+"打包了"+re.escape(meal)+r"[。.]?$")
        purchased_at=datetime.fromtimestamp(pending["at"],SHANGHAI).strftime("%H:%M")
        recent=any((m:=needle.fullmatch(line.strip())) and m[1]>=purchased_at for line in history.splitlines())
        amount=held.get(meal,0)
        if not additional and amount is not None and amount>=quantity:
            history_note="时间线也有打包记录。" if recent else ""
            return f"已核对目前身上有 {amount} 份{meal}，够这次的目标。{history_note}上笔付款原始回执待核，本次没有再买。"
    if not supports_ids:
        return "已看过时间线和随身物品，仍无法唯一对应上笔付款，暂不重发。"
    # Minute-grained history and a wallet difference are not proof of which
    # request paid. Retrieve the definitive result under the original key.
    return ""


async def send_unit(plugin,event,turn,tool,context,row,supports_ids,*,recovery=False):
    from .action_continuity import local_note, still_bound
    wire={"id":row["action"]}
    if supports_ids:wire["request_id"]=row["request"]
    orders=turn["memory"].orders
    session=getattr(tool.mcp_client,"session",None)
    if session is None:
        if recovery:orders.unknown(row)
        else:orders.rejected(row)
        return None,local_note("连接暂时不可用，这次没有提交新请求。")
    try:
        result=await session.call_tool(name=tool.mcp_tool.name,arguments=wire,
                         read_timeout_seconds=timedelta(seconds=context.tool_call_timeout))
    except asyncio.CancelledError:
        orders.unknown(row)
        raise
    except Exception:
        orders.unknown(row)
        return None,local_note("这份打包的回执未收到，可能已经扣钱。先核对这笔订单。")
    finally:
        turn["memory"].revision+=1
        turn.pop("takeaway_bag",None)
        turn.pop("carried_dishes",None)
    if not still_bound(plugin,event,turn):
        orders.unknown(row)
        return None,local_note("当前会话绑定已变化，这份订单的结果待核对。")
    raw=raw_text(result).strip();lines=raw.splitlines()
    ack=TAKEAWAY.fullmatch(lines[0]) if lines and not getattr(result,"isError",False) else None
    if not ack:
        if definitive_rejection(raw):
            orders.rejected(row)
            return None,result
        orders.unknown(row)
        return None,local_note("这份打包的结果暂未确认，后续先核对原订单。")
    # Keep the native payment and its clock/location, without archiving incidental activity.
    footer=FOOTER.fullmatch(lines[-1])
    saved=lines[0]+("\n—— 现在 "+footer[1]+" · "+footer[2].partition(" · ")[0] if footer else "")
    orders.finish(row,ack["meal"],saved)
    payment(plugin,event,dict(row,raw=saved))
    return result,None


async def purchase(plugin,event,turn,tool,context,args):
    from .action_continuity import local_note, still_bound
    mem=turn["memory"];orders=mem.orders
    action=args["id"];quantity=args.get("count",1);now=time.time()
    quote=args.pop("order_quote",None)
    additional=quote is not None
    if additional and (turn["auto"] or not isinstance(quote,str) or not quote.strip()
                       or len(quote)>180 or quote not in turn["human"]):
        return local_note("额外托买需要本人在这条消息里的原话，请核对这次购买的用途。")
    if set(args)-{"id","count","request_id"}:
        return local_note("打包使用菜品编号和份数，请按菜单选择。")
    if type(quantity) is not int or not 1<=quantity<=10:
        return local_note("打包份数请填 1 到 10 的整数。")
    goal=occasion(event,turn["auto"])
    if not goal:return local_note("缺少本次购买的来源，暂未提交。")
    supports_ids="request_id" in tool.parameters.get("properties",{})
    supplied=args.get("request_id")
    if supplied is not None and (not isinstance(supplied,str) or not supplied.strip()):
        return local_note("本次购买的请求编号无效。")
    try:
        rows=orders.rows(action,goal)
        last=orders.latest_payment(action)
        if last:payment(plugin,event,last)
        expected_last=last["request"] if last else ""
        for row in rows:
            if row["phase"]=="done":payment(plugin,event,row)
        prior=ledger_for(plugin).last_takeaway(plugin.context,event,now,action)
        menu=turn.get("menu")
        names=menu[2].packed_names if menu and menu[0]==mem.revision and 0<=now-menu[1]<=90 else {}
        meal=prior["meal"] if prior else names.get(action,"")
        place=mem.view.place if mem.view.fresh(now) else ""
        pending=orders.pending(action)
        recovered=None
        if pending:
            if pending["lease"]>now:return local_note("上一份打包仍在处理中，暂不重复提交。")
            keyed=bool(pending["keyed"] and supports_ids)
            reason=await recovery(plugin,event,turn,pending,quantity,keyed,additional)
            if reason:return local_note(reason)
            if not still_bound(plugin,event,turn) or not orders.reclaim(pending,time.time()+context.tool_call_timeout+2):
                return local_note("上一笔同菜打包仍在处理中，这次未另行扣款。")
            result,error=await send_unit(plugin,event,turn,tool,context,pending,keyed,recovery=True)
            if error is not None:return error
            expected_last=pending["request"]
            recovered=result
            if pending["goal"]!=goal:
                # The previous receipt belongs to another order. In particular
                # it does not pay for a new, explicitly requested extra portion.
                prior=ledger_for(plugin).last_takeaway(plugin.context,event,time.time(),action)
                if prior:meal=prior["meal"]
                if not additional and not meal:return local_note("上笔订单已有回执，眼下还无法核实随身份数。")
                recovered=None
            rows=orders.rows(action,goal)
        base=rows[0]["base"] if rows and not additional else 0
        done=sum(r["phase"]=="done" for r in rows)
        wanted=quantity-base
        if rows and done>=wanted:return recovered or local_note(f"这次打包已确认 {done} 份，本次没有重复付款。")
        if not additional and meal:
            held=await stock(plugin,event,turn,meal,quantity,time.time())
            if not still_bound(plugin,event,turn):return local_note("购买范围已改变，未提交。")
            paid=f'{prior["when"][11:]} 打包过{meal}，付了 {prior["amount"]} 贝。' if prior else ""
            if held is None:return local_note(paid+"现在随身数量还没核实，本次没有再付款。")
            if held>=quantity:return local_note(paid+f"目前随身已确认至少 {held} 份{meal}，已够这次想带的 {quantity} 份。")
            if not rows:base=held
            wanted=done+quantity-held
        result=None
        for unit in range(done+1,wanted+1):
            key=(supplied if unit==1 else "take-"+digest(supplied,unit)) if supplied else "take-"+digest(orders.scope,action,goal,unit)
            row,new=orders.reserve(action,goal,unit,base,key,time.time(),meal,place,time.time()+context.tool_call_timeout+2,
                                   supports_ids,None if additional else expected_last)
            if not new:
                return local_note("这道菜的订单记录刚有变化，先按最新回执和随身份数决定。")
            result,error=await send_unit(plugin,event,turn,tool,context,row,supports_ids)
            if error is not None:
                if done:
                    paid=[r["raw"].splitlines()[0] for r in orders.rows(action,goal) if r["phase"]=="done"]
                    summary=f"这次已确认打包 {done} 份。第 {unit} 份的结果："+raw_text(error)[:260]
                    return CallToolResult(content=[TextContent(type="text",text=summary+"\n"+"\n".join(paid))])
                return error
            done+=1
            expected_last=key
            head=TAKEAWAY.fullmatch(raw_text(result).splitlines()[0])
            if head:meal=head["meal"]
        if done==1:return result
        rows=orders.rows(action,goal)
        heads=[r["raw"].splitlines()[0] for r in rows if r["phase"]=="done"]
        # The individual native payments have already gone through the normal ledger.
        return CallToolResult(content=[TextContent(type="text",text=f"这次已确认打包 {done} 份。\n"+"\n".join(heads))])
    except (OSError,sqlite3.Error) as exc:
        logger.warning("Takeaway receipt storage unavailable (%s)",type(exc).__name__)
        return local_note("暂时无法核对这次的打包进度，先保留订单，避免重复付款。")
