"""Personal FishWorld practice. Persist derived facts, never dialogue, names or guide text."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
import re
import json

from . import growth_actions
from .city_mail import text_parts
from .core import BEIJING

BOOK="resident_practice_v1"
STATUS="fishworld_practice_outcome"
ACTION=re.compile(r"[a-z][a-z0-9-]{0,72}")
# Stable vocabulary only. Nothing an external speaker said is a policy.
RULES={
    "single":"曾明确不收 count，核对这次菜单",
    "stock":"上次所需物品不足，先看随身和家中数量",
    "money":"上次余额不够，按现价和钱包重算",
    "capacity":"曾空间不足，检查对应储物位置或背包",
    "time":"有时间条件，核对今天的开放时间或截止时间",
    "busy":"曾与别的活动冲突，看当前进度和可同时做的事",
    "place":"有地点或路程条件，核对人在何处和到达时间",
    "done":"上次已办过，辨认是否同一场或同一次",
    "quota":"曾有城市额度要求，看当前额度和重置时间",
    "guide":"上次玩法或编号没对上，可查城市指南与新菜单",
}
PHASES={"done":"这一步已获完成回执","started":"已经开始，后续结果待核实",
        "sent":"消息已发出，对方的回应另看","registered":"已报名，还没证明到场",
        "accepted":"已受理，结果待核实","rejected":"本次未执行",
        "unknown":"结果未确认，先查现状或历史，勿据此重做","guide":"已读指南，尚未执行该玩法"}
LABELS={"purchase":"购买","sale":"出售","conversation":"交谈","invitation":"邀请","meeting":"见面",
        "gift":"送礼","help":"帮忙","garden":"照料菜地","planting":"播种","harvest":"收获",
        "fishing":"钓鱼","visit":"出行","visit_library":"去图书馆","visit_bookstore":"去书店",
        "tea":"泡茶","housework":"家务","cleaning":"打扫","hygiene":"洗漱","washing":"清洗",
        "laundry":"洗衣","exercise":"运动","yoga":"瑜伽","journal":"写日记","walk":"散步",
        "reading":"读书","studying":"学习","cooking":"做饭","meal":"吃饭","shift":"打工",
        "foot_soak":"泡脚","game":"下棋","study":"自习"}
GROUPS=(("消费",("purchase","sale")),("相处",("conversation","gift","meeting","invitation","help")),
        ("生活",tuple(k for k in LABELS if k not in ("purchase","sale","conversation","gift","meeting","invitation","help"))))


def _key(code):
    return sha256(code.encode()).hexdigest()[:24]


def _book(state,epoch):
    """Do not project observations across a binding change or a private reset."""
    scope=growth_actions.scope_for(state)
    if not scope or type(epoch)is not int:return None
    stamp=_key(scope+"/"+str(epoch))
    row=state.get(BOOK)
    if (isinstance(row,dict) and row.get("scope")==stamp
            and isinstance(row.get("actions"),dict) and isinstance(row.get("guide"),dict)):
        return row
    return dict(scope=stamp,actions={},guide={})


def rule(head):
    m=re.match(r"^\[E_(RULE|QUOTA|UNKNOWN|FUNDS|PARAM|ARG)\]\s*(.*)",head)
    if not m:return ""
    code,details=m.groups()
    if code=="QUOTA":return "quota"
    if code=="FUNDS":return "money"
    if code in ("UNKNOWN","PARAM","ARG"):return "guide"
    if re.fullmatch(r"(?:count 只在 world_now 那一块写了 count 时填（买几件、扔几件……），这件事不用填|甩一竿只填 id)[。]?",details):
        return "single"
    for name,pattern in (
        ("done","报过名|已报名|已经[办做领]过"),
        ("capacity","放不下|拿不下|放满|装满|空间不足|没有空位"),
        ("money","贝不够|钱不够|余额不足|钱包里只有"),
        ("stock","不够|没带|身上没有|用完了|缺少|还差"),
        ("busy","正在|在忙|先做完|不能同时"),
        ("place","没到|不在这里|请先到|在路上|要到.+才"),
        ("time","没开门|还没到|已打烊|还要等|未成熟|过了时间")):
        if re.search(pattern,details):return name
    return "guide"


def classify(name,args,head,error):
    if head.startswith("[E_"):
        if re.match(r"^\[E_(?:RULE|FUNDS|QUOTA|ARG|PARAM|UNKNOWN|RATE|AUTH)\]",head):
            return "rejected",rule(head)
        return "unknown",""
    if error or not head or head.startswith((">","[","错误","Error","error:")):return "unknown",""
    if name=="world_guide":return "guide",""
    if name=="world_say" and growth_actions.receipt_action(name,args,head):return "sent",""
    body=re.sub(r"^好的[，。]\s*","",head)
    if re.match(r"^(?:报上名了|已报名)",body):return "registered",""
    if re.match(r"^(?:你)?(?:已|已经)?(?:开始|出发|踏上|甩出|抛出|上了一班|正在|动身)",body):
        return "started",""
    if re.search(r"尚未|还没|未能|没能|没办成|处理失败|没处理好|没有成功|失败了",body):
        return "unknown",""
    if (growth_actions.receipt_action(name,args,head) or re.match(
            r"^(?:你)?(?:已|已经)?(?:换上了|带上了|穿上了|放进了|存入了|丢掉了|扔掉了|卖出了|浇好了|种下了|到了|到达了)",body)):
        return "done",""
    if head.startswith(("好的，","好的。")):return "accepted",""
    return "unknown",""


def record(state,event,tool,args,result,now):
    """Invoked under the city's lock only for a running autonomous heartbeat."""
    if (not isinstance(args,dict) or getattr(tool,"mcp_server_name",None)!="fish-world"
            or any(event.get_extra(k) for k in ("fishworld_manual_wake","fishworld_manual_test",
                                                "dafeiyu_semantic_forgetting"))):
        return False
    name=tool.name
    if name not in ("world_do","world_go","world_say","world_update","world_guide"):return False
    if name=="world_go" and not args.get("by"):return False
    parts=text_parts(result)
    if not parts:return False
    error=result.get("isError") if isinstance(result,dict) else getattr(result,"isError",False)
    head=parts[0].partition("\n")[0].strip()
    phase,reason=classify(name,args,head,error)
    hint=PHASES[phase]
    if name=="world_do" and isinstance(args.get("id"),str) and ACTION.fullmatch(args["id"]) and not re.search(r"\d{4,}",args["id"]):
        hint=args["id"]+" "+hint
    if reason:hint+="。"+RULES[reason]
    event.set_extra(STATUS,hint)
    book=_book(state,event.get_extra("dafeiyu_context_epoch"))
    if book is None or phase=="unknown":return False
    if name=="world_guide":
        if phase!="guide":return False
        topic=args.get("topic")
        if not isinstance(topic,str) or not ACTION.fullmatch(topic):topic="general"
        book["guide"][_key(topic)]=int(now)
    else:
        code=args.get("id") if name=="world_do" else name.removeprefix("world_")
        if not isinstance(code,str) or not ACTION.fullmatch(code):return False
        key=_key(name+"/"+code)
        item=book["actions"].get(key,{})
        row=dict(item,last=int(now),phase=phase)
        if name=="world_do" and event.get_extra("fishworld_single_proof")==sha256(
                json.dumps([name,code],sort_keys=True,ensure_ascii=False).encode()).hexdigest():
            row["no_count"]=True
            event.set_extra("fishworld_single_proof",None)
        if phase=="rejected":
            if not reason:return False
            row.update(reason=reason,failed=item.get("failed",0)+1)
            if reason=="single":row["no_count"]=True
        else:
            row.update(ok=item.get("ok",0)+1)
            row.pop("reason",None)
            if type(args.get("count")) is int:row.pop("no_count",None)
            day=datetime.fromtimestamp(now,BEIJING).date().isoformat()
            if day!=row.get("day"):
                row.update(day=day,days=item.get("days",0)+1)
        book["actions"][key]=row
    state[BOOK]=book
    return True


def habits(state,now):
    """One occurrence per kind and day, including verified restored history, never attempts."""
    scope=growth_actions.scope_for(state)
    ledger=state.get("growth_actions") or {}
    if not scope or ledger.get("scope")!=scope:return {}
    days={}
    for part in ("history_days","days"):
        for day,entries in (ledger.get(part) or {}).items():
            if not isinstance(entries,dict):continue
            for kind,at in entries.items():
                if (kind not in LABELS or type(at)is not int or not ledger.get("since",0)<=at<=(now+5)*1000):
                    continue
                local=datetime.fromtimestamp(at/1000,BEIJING)
                if day==local.date().isoformat():days[kind,day]=local.hour
    totals=Counter(k for k,d in days)
    result={}
    for category,options in GROUPS:
        rows=[]
        for key in sorted(options,key=lambda k:-totals[k]):
            if totals[key]<2:continue
            times=Counter(("凌晨","上午","下午","晚上")[hour//6] for (k,_),hour in days.items() if k==key)
            part,n=times.most_common(1)[0]
            rows.append(f"{LABELS[key]} {totals[key]}天"+(f"（其中{part}{n}天）" if n*2>totals[key] else ""))
        if rows:result[category]="、".join(rows[:3])
    return result


def rules(state,epoch,code):
    if not isinstance(code,str) or not ACTION.fullmatch(code):return {}
    book=_book(state,epoch)
    return book["actions"].get(_key("world_do/"+code),{}) if book else {}


def advice(state,epoch,menu,tools,now):
    book=_book(state,epoch)
    if not book:return {}
    codes=sorted({c for values in getattr(menu,"names",{}).values() for c in values
                  if isinstance(c,str) and ACTION.fullmatch(c) and not re.search(r"\d{4,}",c)})
    out={}
    choices=[];unfamiliar=[];tips=[]
    for code in codes:
        row=book["actions"].get(_key("world_do/"+code),{})
        if row.get("reason") in RULES:
            tips.append(code+" "+RULES[row["reason"]])
        elif row.get("no_count"):tips.append(code+" "+RULES["single"])
        if row.get("days",0)>1:choices.append((row["days"],code))
        if not row.get("ok") and not re.match(r"^(?:look|task|throw|leave|carry|fridge|take|buy|sell|cook|pick|sow|wear|gomoku)-",code):
            unfamiliar.append(code)
    if tips:out["曾遇到的条件"]=tips[:4]
    if choices:out["曾多日选过"]=[f"{c} {n}天" for n,c in sorted(choices,reverse=True)[:3]]
    guide=next((tool for tool in getattr(tools,"tools",[]) if getattr(tool,"name","")=="world_guide"
                and getattr(tool,"mcp_server_name",None)=="fish-world" and getattr(tool,"active",True)),None)
    if guide and (unfamiliar or tips or not codes):
        g={"选择":"感兴趣但不熟悉或规则有变化，可以先查 world_guide，再核对现场菜单。读过不等于操作过。"}
        if unfamiliar:g["本地还没记过成功结果的选项"]=unfamiliar[:4]
        schema=(getattr(guide,"parameters",{}) or {}).get("properties",{})
        options=(schema.get("topic") or {}).get("enum") or []
        candidates=[s for s in options if isinstance(s,str) and ACTION.fullmatch(s) and _key(s) not in book["guide"]]
        if candidates:g["指南中还未查过的栏目"]=candidates[:5]
        out["探索"]=g
    if profile:=habits(state,now):
        out["跨日记录"]=profile
    if out:out["理解"]="这里只是以往选择和回执，可改变习惯，旧规则与当下不同就按最新现场。记录天数不等于喜好或本轮进度。"
    return out
