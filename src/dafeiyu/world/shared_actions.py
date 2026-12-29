"""Coordinate confirmed travel and groceries in one resident's existing action session.

All advice is local. No requests, timers, message sends or automatic order adjustments.
"""
from datetime import datetime
import hashlib
import re

from .observation import SHANGHAI

GOODS = re.compile(
    r"^(?:好的[，。]\s*)?你买了\s*([1-9]\d*)\s*([把粒颗个包条根瓶块袋头份斤盒罐只棵枚])"
    r"([\u3400-\u9fff·]{1,30})(?:（一.\s*([1-9]\d*)\s*份）)?[，,]\s*花了\s*([1-9]\d*)\s*贝"
    r"(?:[。！!]|[，,]\s*(?:还剩|剩余|现在有)\s*\d+\s*贝(?:[。！!，,]|$))")
BALANCE = re.compile(r"[，,]\s*(?:还剩|剩余|现在有)\s*(\d+)\s*贝")
QUANTITY = re.compile(r"(.+?)\s*[×x*]\s*(\d+)\s*(?:份|个|包|袋|斤|件|盒|颗|根|瓶|罐)?")
FIELD = "meal_facts_v1"


def targets(memo):
    counts={}
    for word in memo.get("list",()):
        if not isinstance(word,str):continue
        found=QUANTITY.fullmatch(word.strip())
        name=found[1].strip() if found else word.strip()
        if not name:continue
        if found and counts.get(name,0) is not None:counts[name]=counts.get(name,0)+int(found[2])
        else:counts[name]=None
    return counts


def meal_key(memo):
    return str((memo.get("created"),memo.get("opened")))


def agenda(state,name,at):
    matches=[m for m in (state.get("dinner_preparation")or{}).values() if isinstance(m,dict)
             and m.get("created",0)<=at<=m.get("opened",0) and name in targets(m)]
    return min(matches,key=lambda m:m["opened"],default=None)


def sale(first,command,turn,at):
    """Keep all authentic same-minute sales with different remaining balances."""
    if not command or not isinstance(first,str):return None
    first=first.partition("\n")[0].strip()
    match=GOODS.match(first)
    if not match:return None
    n,unit,name,_,amount=match.groups()
    # Preserve the raw payment line including its balance. Where no balance was
    # returned, distinguish identical purchases on separate delivered turns.
    values=[datetime.fromtimestamp(at,SHANGHAI).date().isoformat(),first]
    if not BALANCE.search(first):values.append(str(turn))
    proof=hashlib.sha256("\0".join(values).encode()).hexdigest()
    return proof,dict(name=name,quantity=int(n),unit=unit,amount=int(amount),at=at,code=command)


def put(book,memo,payment):
    if not memo or not payment:return False
    proof,row=payment
    key=meal_key(memo)
    ledger=book.setdefault("procurement",{}).setdefault(key,{})
    if proof in ledger:return False
    ledger[proof]=row
    return True


def summary(book,memo,extra=None):
    rows=dict(book.get("procurement",{}).get(meal_key(memo),{}))
    if extra:rows.update(extra)
    purchases={}
    for row in rows.values():
        name=row["name"]
        purchases[name]=purchases.get(name,0)+row["quantity"]
    return purchases


RESUME=("消息","到达","钓鱼","打工","活动完成","其他变化")


def read_now(turn,args):
    """City notifications keep listening when a model turn returns."""
    if not turn or not isinstance(args,dict):return False
    reason=args.pop("resume_on",None)
    if "wait" not in args and reason not in RESUME:return False
    delay=args.pop("wait",None)
    if turn.get("auto") and (delay or reason in RESUME):
        turn["resume_on"]=reason if reason in RESUME else turn.get("resume_on","其他变化")
        turn["wait_rev"]=getattr(turn.get("memory"),"revision",None)
    if not str(args.get("after")or"").strip():args.pop("after",None)
    turn["immediate_view"]=True
    return True


def meal_data(fish,identity):
    if not fish or not getattr(fish,"store",None) or not identity:return {},{}
    state=fish.store.data
    if (state.get("paused") or ((state.get("binding") or {}).get("umo"),state.get("key_hash"))!=identity[0]
            or type(identity[1]) is not int):return {},{}
    book=state.get(FIELD)or{}
    token=hashlib.sha256(repr((*identity[0],identity[1])).encode()).hexdigest()
    return state,book if book.get("scope")==token else {}


class Session:
    def __init__(self):
        self.route_id=0
        self.last_trip=None
        self.paid={}
        self.latest={}
        self.counters={}

    def begin(self,turn):
        turn["movement_seen"]=self.route_id
        turn["purchase_seen"]=dict(self.counters)

    def moved(self,turn,route,now):
        self.route_id+=1
        turn["movement_seen"]=self.route_id
        self.last_trip=(route.destination,route.target,route.eta,turn.get("auto"),now) if route.eta>now else None

    def reconsider(self,turn,route,args,now,change=False):
        """Resolve one stale decision; a fresh choice or a deliberate detour is always possible."""
        if not args.get("by") or not args.get("place"):return ""
        prior=turn.get("movement_seen",self.route_id)
        turn["movement_seen"]=self.route_id
        if change or not self.last_trip:return ""
        place,code,eta,auto,at=self.last_trip
        underway=route.seen<=now<route.eta and route.destination==place and route.eta==eta
        if not underway and not (prior!=self.route_id and route.site==place):return ""
        if args["place"] in (place,code):return ""
        observed=turn.setdefault("travel_rechecks",set())
        if self.route_id in observed:return ""
        if prior==self.route_id and turn.get("auto")==auto:return ""
        observed.add(self.route_id)
        desc=("正在去"+place+"，预计 "+datetime.fromtimestamp(eta,SHANGHAI).strftime("%H:%M")+" 到") if underway else "刚到"+place
        return (f"行程已更新，{desc}。这次未按旧计划折返。先考虑手头的事，"
                "仍想改道可以按现在的想法重新选，或用 redirect_for 简述原因。聊天照常。")

    def observe_purchase(self,state,turn,command,raw,when,token,book=None):
        payment=sale(raw,command,token,when)
        if not payment:return
        proof,row=payment
        memo=agenda(state,row["name"],when)
        if memo:
            key=meal_key(memo)
            items=self.paid.setdefault(key,dict((book or {}).get("procurement",{}).get(key,{})))
            if proof in items:return
            items[proof]=row
        self.counters[command]=self.counters.get(command,0)+1
        self.latest[command]=row
        turn.setdefault("purchase_seen",{})[command]=self.counters[command]
        turn["paid_line"]=(row,memo)

    def quantity_note(self,state,book,turn,menu,args,now):
        code=args.get("id")
        count=args.get("count",1)
        if not isinstance(code,str) or type(count) is not int or count<=0:return ""
        previous=self.latest.get(code)
        product=menu.options.products.get(code) if menu else None
        name=product.name if product else (previous or {}).get("name")
        if not name:return ""
        memo=agenda(state,name,now)
        version=self.counters.get(code,0)
        changed=turn.setdefault("purchase_seen",{}).get(code,version)!=version
        turn["purchase_seen"][code]=version
        if memo:
            have=summary(book,memo,self.paid.get(meal_key(memo))).get(name,0)
            target=targets(memo)[name]
            if not have or (not changed and target is not None and have+count<=target):return ""
            goal=f"原清单为 {target} 件，还差 {max(0,target-have)} 件" if target is not None else "原清单没定件数"
            note=f"这餐已实付买到 {name} {have} 件，{goal}。再买 {count} 件会有 {have+count} 件。"
        elif changed and previous:
            note=f"另一轮刚买到 {name} {previous['quantity']} 件。"
        else:return ""
        notice=(code,version,have if memo else None)
        checks=turn.setdefault("purchase_rechecks",set())
        if notice in checks:return ""
        checks.add(notice)
        return note+"本次还没付款，未改你的数量。可以按余量重选，也可以用 repeat_for 说明另买的打算。"

    def hint(self,turn,route,now):
        parts=[]
        if turn.get("resume_on"):
            parts.append("已经把等待交给后台，想等的是"+turn["resume_on"]+"。需要接着做的事可用原有待办或提醒保存；本轮可以结束，也可以做别的。")
        elif turn.get("immediate_view"):
            parts.append("本次是即时查看。现在可以先回话，未到达就说还在路上，不必反复等。想到达后继续的事可用 fishworld_plan 按实际目的地记为到达提醒。")
        if route.seen<=now<route.eta and route.destination:
            eta=datetime.fromtimestamp(route.eta,SHANGHAI).strftime("%H:%M")
            parts.append(f"最新确认在去{route.destination}的路上，预计 {eta} 到。到达以回执为准。")
        if pair:=turn.get("paid_line"):
            row,memo=pair
            if memo:
                n=row["name"]
                count=summary({},memo,self.paid.get(meal_key(memo))).get(n,0)
                parts.append(f"这次买到 {n} {row['quantity']} 件，这餐合计已买 {count} 件。付款只证明买到，食用和冷藏另看实际回执。")
        return " ".join(parts)
