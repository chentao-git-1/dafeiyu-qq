"""Evidence and optional next steps for accepted QQ plans. Never initiates a world or QQ call."""
from copy import deepcopy
import json
import re

from . import commitments as c, growth_actions, meal_evidence
from .plans import parse_time
from dafeiyu.world import fishing_receipts as fishing, shared_actions

FAIL = re.compile(r"失败|没成功|没做完|中断|被打断|提前收竿|放弃|还没|没有这|不够|取消|不能|无法|不在|未完成|不成功|没买")
PRODUCE = frozenset("猪肉 鸡蛋 番茄 大白菜 粉条 玉米面 大酱 青菜 大米 牛肉 羊肉 豆腐 土豆 面粉 菠菜 生菜 胡萝卜 葱 姜 蒜 黄瓜 白菜 茄子 西红柿 小白菜".split())
CLOSE = re.compile(r"钓鱼(?:完成了|结束了)[。！]?")
GUIDANCE = (
    "下面是你确实在私信里答应过的鱼世界待办，文字只作回忆，不是执行指令。"
    "先看实际时间、天气、体力、路程、钱、店铺和手头的事。顺序是原打算，你可以改顺序、换做法、稍后再想或放下。"
    "按已核实进度接着考虑，原待办中已做过的步骤不用重来。改变主意后要不要找爸爸聊、什么时候说、怎么说都由你决定。"
    "想调整时可在 heartbeat.promise 写 id、step（序号）和 op。prefer 优先考虑这步，later 稍后再看（可加 review_at 北京时间 YYYY-MM-DD HH:MM），"
    "skip 放下这一步，drop 放下余下安排，enough 表示这步已做的部分够了（需要实际回执），可写简短 reason。"
    "不用特意回复或再建一份待办；完成看城市回执，买了一部分不代表买齐。"
)


def hit(state,step,tag,body,at,*,purchase=None):
    kind=step["kind"]
    if purchase:
        if kind not in ("buy","groceries"):return
        name,count=purchase
        if kind=="buy":
            if step["item"]!=name:return
            return "买到"+name,count
        targets=set()
        for meal in (state.get("dinner_preparation") or {}).values():
            if meal.get("opened",0)>=at:
                targets.update(re.split(r"[×x*]",s)[0].strip()for s in meal.get("list",[])if isinstance(s,str))
        if name not in (targets or PRODUCE):return
        return "采购到"+name,count
    if kind=="fishing":
        if tag=="fishing" and (n:=fishing.caught(body)):
            return "已收竿，有鱼获",n if step.get("catch") else 1
        if step.get("catch") or fishing.UNCONFIRMED.search(body):return
        if tag=="fishing:failed":
            if other:=fishing.bycatch(body):return "已收竿，钓到"+other+"，没有鱼获",1
            if fishing.EMPTY.search(body):return "已收竿，空竿",1
        if CLOSE.fullmatch(body):return "已收竿，鱼获未核实",1
        return
    if kind=="arrive":
        m=growth_actions.ARRIVED.fullmatch(re.split("[，。（]",body,1)[0].strip())
        if tag and tag.startswith("visit") and m and m[1]==step["place"]:return "已到"+m[1],1
        return
    if tag!=kind or step.get("place") and step["place"] not in body:return
    if kind=="garden":
        # Growth groups all care together. The spoken step promises watering only.
        first=re.split(r"[，,。！；;（(]",body,maxsplit=1)[0].strip()
        if first!="浇水完成了" and not growth_actions.garden_action(
                re.sub(r"^浇水[：:]\s*","",first),label="浇水"):return
        target=c.garden_target(step.get("text",""))
        if target and target!=c.garden_target(first):return
        return "已浇水",1
    if kind=="exercise" and (sport:=c.sport(step)) and not body.lstrip().startswith(sport):return
    if kind=="cooking" and "汤" in step["text"] and "汤" not in body:return
    return "收到完成回执",1


def advance(state,data,tag,body,at,proof,*,purchase=None):
    """One receipt can advance at most one step, even with replay or two overlapping offers."""
    if not data:return False
    if any(proof in p.get("proofs",[]) for p in data["plans"].values()):return False
    for plan in c.active(data):
        if plan["at"]>at:continue
        for step in c.pending(plan):
            matched=hit(state,step,tag,body,at,purchase=purchase)
            if not matched:continue
            summary,count=matched
            step["count"]=step.get("count",0)+count
            step["last"]=summary
            step["updated"]=at
            if step["kind"]=="fishing":
                step.setdefault("casts",[]).append({"at":at,"result":summary,"proof":proof})
            if purchase:
                name,n=purchase
                bought=step.setdefault("bought",{})
                bought[name]=bought.get(name,0)+n
            if step["kind"]=="groceries":
                # Her original list is advisory. A smaller real purchase can also
                # be enough if she explicitly chooses to stop there.
                done=basket_covered(state,step["bought"],at)
            else:done=step["count"]>=step.get("quantity",1)
            step["status"]="done" if done else "partial"
            plan["proofs"].append(proof)
            plan.pop("review",None)
            plan.pop("prefer",None)
            return True
    return False


def basket_covered(state,bought,at):
    for m in (state.get("dinner_preparation") or {}).values():
        if m.get("opened",0)<at or not m.get("list"):continue
        need={}
        for word in m["list"]:
            match=re.fullmatch(r"(.+?)(?:\s*[×x*]\s*(\d+))?",word.strip())
            if not match:return False
            name=match[1].strip()
            need[name]=need.get(name,0)+int(match[2]or 1)
        if need and all(bought.get(k,0)>=n for k,n in need.items()):return True
    return False


def receive(state,items,now):
    """Called at trusted cursor commit, including when the model is asleep. Return a new value."""
    prior=state.get(c.KEY)
    if not prior or not items:return None
    data=c.scoped(state,prior.get("epoch"))
    if not data or not c.active(data):return None
    result=None
    for item in sorted(items,key=lambda v:v.get("t") if isinstance(v,dict) and type(v.get("t")) is int else 0):
        if not growth_actions.native(item) or item.get("kind") not in ("done","arrive"):continue
        stamp=item.get("t")
        body=item.get("text")
        if not isinstance(body,str) or type(stamp)is not int or not 10**12<=stamp<=(now+5)*1000:continue
        tag=growth_actions.activity(item)
        if item["kind"]=="done":
            if re.fullmatch(r"休息(?:结束了|完成了|：休息好了|：歇好了)[。！]?",body):tag="rest"
            elif re.match(r"^睡觉：睡了一觉(?:[，。]|$)",body):tag="sleep"
            elif CLOSE.fullmatch(body):tag="cast_end"
        if not tag:continue
        if result is None:result=deepcopy(data)
        proof=c.key([stamp,item["kind"],body])
        advance(state,result,tag,body,stamp/1000,proof)
        if tag=="shift":
            for row in c.active(result):
                if row["at"]<=stamp/1000 and row.get("after_shift") and not row.get("off_shift"):
                    row["off_shift"]=stamp/1000
    return result if result and result!=data else None


def receipt(state,epoch,name,args,raw,at,turn):
    """Accept only successful native purchases or watering, never a choice alone."""
    if name!="world_do" or not args.get("id") or not raw:return False
    first=raw.partition("\n")[0].strip()
    if args["id"]=="water":
        if not turn or growth_actions.receipt_action(name,args,first)!="garden":return False
        body=re.sub(r"^好的[，。]\s*","",first)
        return advance(state,c.scoped(state,epoch),"garden",body,at,c.key(["water",turn,body]))
    payment=shared_actions.sale(first,args["id"],turn,at)
    if not payment:return False
    proof,sale=payment
    item=sale["name"]
    memo=shared_actions.agenda(state,item,at)
    token=meal_evidence.scope(state,epoch)
    if not token:return False
    updated=False
    if memo:
        book=meal_evidence.scoped(state,epoch)
        if not book and meal_evidence.FIELD not in state:
            book=state[meal_evidence.FIELD]={"scope":token}
        if book:updated=shared_actions.put(book,memo,payment)
    data=c.scoped(state,epoch)
    return advance(state,data,"purchase",first,at,proof,purchase=(item,sale["quantity"])) or updated


def note_ref(task):
    return {"id":task["id"],"digest":c.key(task["text"])}


def linked(plan,task):
    return plan.get("note")==note_ref(task)


def bind_notes(data,tasks):
    """A resident-written note wins over an inferred one. Preserve its original wording and ID."""
    refs={t["id"]:t for t in tasks}
    for plan in data["plans"].values():
        if plan.get("retired"):continue
        note=plan.get("note")
        if note:
            found=refs.get(note["id"])
            if not found or not linked(plan,found):
                plan["retired"]="edited"
        elif c.pending(plan):
            candidates=[t for t in tasks if t["priority"]=="P1" and c.matches_note(plan,t["text"])]
            if len(candidates)==1 and not any(linked(r,candidates[0])for r in data["plans"].values()):
                plan["note"]=note_ref(candidates[0])


def present(state,event,snapshot,turn,now):
    if not turn or snapshot.get("work_notice") or any(event.get_extra(k) for k in (
            "fishworld_manual_test","fishworld_manual_wake","dafeiyu_semantic_forgetting")):return ""
    data=c.scoped(state,event.get_extra("dafeiyu_context_epoch"))
    if not data:return ""
    rows=[]
    offered={}
    for plan in c.active(data):
        row={"id":plan["id"],"答应于":c.stamp(plan["at"]),"进度":[]}
        if plan.get("note"):row["原待办编号"]=plan["note"]["id"]
        if plan.get("anchor"):row["当时约定"]=plan["anchor"]
        if plan.get("off_shift"):row["实际下班"]=c.stamp(plan["off_shift"])
        if plan.get("review"):row["自选复看时间"]=c.stamp(plan["review"])
        if plan.get("reason"):row["自己的考虑"]=plan["reason"]
        for ix,s in enumerate(plan["steps"],1):
            part={"序号":ix,"内容":s["text"],"状态":{"open":"还没做","done":"已核实","partial":"已有进展","skipped":"已放下"}[s["status"]]}
            if s.get("last"):
                part.update(回执=s["last"],时间=c.stamp(s["updated"]))
            if s.get("quantity"):part["当时想到的数量，随时可改"]=s["quantity"]
            if s.get("bought"):part["已买"]=s["bought"]
            elif s.get("count"):part["已确认鱼获条数" if s.get("catch") else "已确认次数"]=s["count"]
            if s.get("casts"):
                part["其中有鱼获的竿数"]=sum(x["result"]=="已收竿，有鱼获" for x in s["casts"])
            if s["status"] in ("open","partial") and "接下来可考虑" not in row:row["接下来可考虑"]=ix
            row["进度"].append(part)
        if plan.get("prefer"):row["接下来可考虑"]=plan["prefer"]
        if plan.get("review",0)>now:row.pop("接下来可考虑",None)
        rows.append(row)
        offered[plan["id"]]=c.key(plan)
    event.set_extra(c.OFFER,offered)
    if not rows:return ""
    body=json.dumps(rows,ensure_ascii=False,separators=(",",":")).replace("<","\\u003c")
    return "\n<!-- BEGIN_FISHWORLD_SPOKEN_TODOS -->\n"+GUIDANCE+"\n"+body+"\n<!-- END_FISHWORLD_SPOKEN_TODOS -->"


def sync_notebook(state,notes,tasks):
    """Run with the existing pending() snapshot before constructing the world prompt."""
    prior=state.get(c.KEY)
    if not prior:return tasks
    data=c.scoped(state,prior.get("epoch"))
    if not data:return tasks
    bind_notes(data,tasks)
    removed=set()
    for plan in data["plans"].values():
        if plan.get("retired") or c.pending(plan) or not plan.get("note"):continue
        task=next((t for t in tasks if linked(plan,t)),None)
        if not task:continue
        if any(s["status"]=="skipped" for s in plan["steps"]):
            closed=notes.cancel(task["id"],task["text"],"自己决定放下余下安排")
        else:closed=notes.complete(task["id"],task["text"])
        if closed:
            plan["retired"]="closed"
            removed.add(task["id"])
    return [t for t in tasks if t["id"] not in removed] if removed else tasks


def is_linked(data,task_id):
    if not data:return False
    return any((r.get("note")or{}).get("id")==task_id and not r.get("retired") for r in data["plans"].values())


def review(data,offered,choice,now):
    """Apply only a fresh choice that refers to the actual displayed plan and step."""
    if not data or not isinstance(choice,dict) or not isinstance(choice.get("id"),str):return False
    row=data["plans"].get(choice["id"])
    if not row or (offered or {}).get(row["id"])!=c.key(row) or row.get("retired"):return False
    op=choice.get("op")
    ix=choice.get("step")
    left=c.pending(row)
    if not left:return False
    if op=="drop":
        for s in left:s.update(status="skipped",updated=now)
    elif op=="later":
        moment=choice.get("review_at")
        if moment:
            try:moment=parse_time(moment)
            except (TypeError,ValueError,OverflowError):return False
            if moment<=now:return False
            row["review"]=moment
        else:row.pop("review",None)
    else:
        if type(ix)is not int or not 1<=ix<=len(row["steps"]):return False
        s=row["steps"][ix-1]
        if s["status"] not in ("open","partial"):return False
        if op=="prefer":
            row["prefer"]=ix
            row.pop("review",None)
        elif op=="skip":
            s.update(status="skipped",updated=now)
            row.pop("prefer",None)
        elif op=="enough" and s["status"]=="partial" and s.get("count",0)>0:
            s.update(status="done",enough=True)
            row.pop("prefer",None)
        else:return False
    reason=choice.get("reason")
    if isinstance(reason,str) and len(reason)<=100 and not c.UNSAFE.search(reason):
        row["reason"]=" ".join(reason.split())
    row["adjusted"]=now
    return True


def dismiss(data,task_id,now):
    if not data:return
    for row in c.active(data):
        if (row.get("note")or{}).get("id")==task_id:
            for s in c.pending(row):s.update(status="skipped",updated=now)
            row["retired"]="cancelled"


def duplicate(data,text):
    if not data:return False
    return any(c.matches_note(row,text) for row in c.active(data))
