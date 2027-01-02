"""Project meal invitations and date ambiguities from attributed FishWorld speech.

No sending, scheduling, raw cross-peer quotations or persistent contact mapping.
"""
from collections import defaultdict
from datetime import datetime, timedelta
import re

from .meeting_terms import TIME, DATED, clock_value, date_for
from .peer_followup import spoken_day
from .world_observation import SHANGHAI

HOME_MEAL=re.compile(r"来我家.{0,12}(?:吃|饭|聚|做客)|(?:吃饭|聚餐|晚餐|午餐).{0,12}(?:来|在)我家")
RELAY=re.compile(r"带[个句话]{0,3}话|转告|转达|传[个句话]{0,3}话|替我.{0,8}(?:说|问|喊|叫)|帮我.{0,10}(?:说|问|喊|叫)|托我")
FOOD=re.compile(r"吃饭|开席|开饭|晚餐|晚饭|午餐|午饭|饭局|聚餐|掌勺|[你我她他]家")
CANCEL=re.compile(r"取消|改天再约|不聚了|不用来了|别来了|去不了|不去了|来不了|不来了")
RESCHEDULE=re.compile(r"改到|改成|改约|推迟到|提前到|换到")
UNSURE=re.compile(r"如果|要是|听说|假如|好像|可能|说不准|不一定|是不是|没约|上次|比如|[「“>]")
CLOSE=re.compile(r"不必转|不用转|不必再说|不用再说|不用提醒|已经知道|已经说清|已确认过")
RESPONSE=re.compile(r"我.{0,7}(?:到|来|去)|[去来]。|带点什么|带什么|见|赴约|开饭|开席|说好|说定|定下|记住|准时|出发|改正|更正|说错|记错|说岔|澄清")
CORRECTION=re.compile(r"更正|说错|记错|说岔|记岔|口误|弄错|订正|澄清|说反|算错")
NAME=re.compile(r"[\w·-]{1,20}")


def local(at):
    return datetime.fromtimestamp(at,SHANGHAI)


def relevant(words):
    # Keep only meeting evidence in the existing dated table. This also lets
    # a later explicit clarification supersede a previously relayed day.
    return bool(HOME_MEAL.search(words) or RELAY.search(words) and (FOOD.search(words) or TIME.search(words))
                or DATED.search(words) and CORRECTION.search(words)
                or DATED.search(words) and TIME.search(words) and (FOOD.search(words) or RESPONSE.search(words))
                or DATED.search(words) and FOOD.search(words) and RESPONSE.search(words)
                or (CLOSE.search(words) or CANCEL.search(words)) and FOOD.search(words))


def due_at(words,at,prior=0):
    clocks=list(TIME.finditer(words))
    if len(clocks)!=1:return 0
    m=clocks[0]
    value=clock_value(m,words,at,prior)
    if not value:return 0
    # "今晚...六点半" may have text between the period and the clock.
    if not m[1] and not m[4] and local(value).hour<12:
        if re.search(r"明晚|今晚|晚上|下午|晚餐|晚饭|傍晚",words[:m.start()]):
            value+=43200
    return value


def same_clock(words,at,due):
    value=due_at(words,at,due)
    if not value:return False
    a,b=local(value),local(due)
    return a.minute==b.minute and (a.hour==b.hour or
        a.hour+12==b.hour and not re.search(r"早|凌晨|上午|[:：]",words))


def guest_home(items,rows):
    """Resolve an explicit host's invitation, never treat their greeting as a map pin."""
    hosts={}
    for r in rows:
        text=r["words"]
        if r["own"] or not HOME_MEAL.search(text) or UNSURE.search(text) or CANCEL.search(text):continue
        due=due_at(text,r["at"])
        if due>r["at"]:hosts[due]=r
    for item in items:
        offer=hosts.get(item["due"])
        if not offer or item.get("dinner") or item["status"]!="已约好":continue
        if item["place"] and item["place"] not in ("门口","楼下","对方家"):continue
        if item["second"]["at"]<offer["at"]:continue
        if any(offer["at"]<r["at"]<=item["second"]["at"] and RESCHEDULE.search(r["words"])
               and FOOD.search(r["words"]) and same_meal(r["words"],r["at"],item["due"]) for r in rows):continue
        item.update(place="对方家",hosted_by_peer=True)
    return items


def peer_names(groups):
    names=defaultdict(set)
    for peer,rows in groups.items():
        for row in rows:
            name=row["name"]
            if name and len(name)>=2 and NAME.fullmatch(name):names[name].add(peer)
    return names


def named(words,names):
    # An ambiguous or partial name never chooses the recipient of a relay.
    hits=[n for n in names if n in words]
    return {next(iter(names[n])):n for n in hits
            if len(names[n])==1 and not any(n!=m and n in m for m in hits)}


def stated_day(text,at):
    # A negated old date cannot override the corrected one after midnight.
    text=re.sub(r"(?:并?不是|不在|并非|误说成|错说成|说成了?)(?:今天|明天|后天|今晚|明晚|今早|明早|\d{1,2}月\d{1,2}[日号])","",text)
    if not DATED.search(text):return None
    return date_for(text,at)


def same_meal(text,at,due):
    """An explicit date, clock or meal must not contradict the original invitation."""
    # In “今晚的饭局改到明晚七点” only the source describes the old slot.
    text=RESCHEDULE.split(text,maxsplit=1)[0]
    day=spoken_day(text.replace("改天再约",""),at)
    when=local(due)
    if day not in ("",when.date().isoformat()):return False
    if TIME.search(text):return same_clock(text,at,due)
    if when.hour>=17 and re.search(r"早[饭餐]|午[饭餐]|中午|今早|明早|上午",text):return False
    if when.hour<17 and re.search(r"晚[饭餐]|今晚|明晚|晚上",text):return False
    return True


def resolved(rows,after,due):
    for r in rows:
        if r["at"]<after:continue
        text=r["words"]
        if re.search(r"[?？]",text) or UNSURE.search(text):continue
        matching=same_clock(text,r["at"],due)
        if CLOSE.search(text) or CANCEL.search(text):
            if (FOOD.search(text) or matching) and same_meal(text,r["at"],due):return True
            continue
        if stated_day(text,r["at"])!=local(due).date():continue
        if matching or not TIME.search(text) and (CORRECTION.search(text) or
                FOOD.search(text) and RESPONSE.search(text) and same_meal(text,r["at"],due)):
            return True
    return False


def door_result(mem,tool,args,raw,now):
    """Retain the last native response, without starting a timer or retry."""
    if tool=="world_go" or tool=="world_do" and args.get("id")=="downstairs":
        if re.match(r"^好的[。，]",raw):mem.peer_door=None
        return
    code=args.get("id")
    if tool!="world_do" or not isinstance(code,str) or not re.fullmatch(r"ring-\d{1,12}",code):return
    line=raw.partition("\n")[0].strip()
    if re.match(r"^好的，你按了.{1,30}家的门铃",line):
        state="已经按铃，是否开门仍看后续通知"
    elif line.startswith("[E_RULE]") and "刚按过" in line and "门铃" in line:
        state="城市说刚按过门铃，本次没有再按成功"
    elif line.startswith("[E_RULE]") and "结伴" in line and "门铃" in line:
        state="城市说结伴时不能按铃，这次未按成功"
    else:return
    mem.peer_door=(code,now,state)


def doorstep(mem,raw,now):
    """Only a current residential menu may surface an earlier bell receipt."""
    menu=raw or ""
    choices={m[1] for line in menu.splitlines() if not line.lstrip().startswith(">") and
             ("门铃" in line or line.startswith(("能做：","这里能做：","在这里能做","· ring-")))
             for m in re.finditer(r"(?<![\w-])(ring-\d{1,12})(?![\w-])",line)}
    if not choices:return {}
    hint={"现场":"住宅称呼和门牌不能代替地图地点编号。楼下看当前按铃选项，进门以开门或所在位置为准。"}
    prior=getattr(mem,"peer_door",None)
    if prior and prior[0] in choices and 0<=now-prior[1]<=3600:
        hint["上次结果"]=datetime.fromtimestamp(prior[1],SHANGHAI).strftime("%H:%M")+" "+prior[0]+" "+prior[2]
        hint["选择"]="可以先等通知、聊点别的，或根据现场变化再决定。离开可能结束等待。"
    return hint


SEATED=re.compile(r"(?:坐|落座|入座|上桌|开席|进(?:来|门)|欢迎|来啦|招呼|端上|开动|到啦|到了|带来|带了).{0,70}(?:菜|饭|茶|吃|甜点|蛋糕|开锅|开席|碗筷)|(?:菜|饭|茶|吃|甜点|蛋糕|开锅|开席|碗筷).{0,70}(?:坐|上桌|开席|落座|入座|进门|进来|来了|带来|开动)")
NOT_HERE=re.compile(r"还没到|没见到|没来|没到|到不了|来不了|等你来|等我到|要是|假如|如果|回头|还在路上|明[天晚早]|下次|昨天|上次|到时|待会来|等会过来|还来吗|要来吗|来不来|来吗|几点来")


def meeting_evidence(db,ctx,groups,items):
    """A hosting conversation, plus reciprocal native presence, closes departure hints.

    Recompute within the privacy boundary on every read. Do not infer that a
    message was read, an invited guest accepted, or food was actually served.
    """
    if not ctx.get("binding") or type(ctx.get("epoch")) is not int:return {}
    relevant=[i for i in items if i.get("hosted_by_peer") and i["status"]=="已约好"
              and i["due"]-5400<=ctx["now"]]
    if not relevant:return {}
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='peer_activity'").fetchone():return {}
    joined={}
    for item in relevant:
        host,due=item["peer"],item["due"]
        start=max(ctx["cutoff"],item["second"]["at"],due-5400)
        stop=min(ctx["now"]+1,due+3*3600)
        if start>stop:continue
        candidates=[r for r in groups[host] if start<=r["at"]<=stop and r["channel"]=="当面"
                    and (not r["place"] or re.search(r"家|客厅|门厅|厨房|小屋|餐桌",r["place"]))
                    and SEATED.search(r["words"]) and not NOT_HERE.search(r["words"])]
        if not candidates:continue
        observed=defaultdict(list)
        for r in db.execute("SELECT peer,at,own FROM peer_activity WHERE scope=? AND at BETWEEN ? AND ? "
                            "AND channel='当面'",(ctx["scope"],start,stop)):
            observed[r["peer"]].append((r["at"],r["own"]))
        for r in candidates:
            if len([i for i in relevant if i["peer"]==host and i["due"]-5400<=r["at"]<=i["due"]+3*3600])!=1:continue
            if not any(own!=r["own"] and abs(at-r["at"])<=600 for at,own in observed[host]):continue
            item.update(status="已有当面见面的记录",update=r)
            joined[host,due]={peer for peer,events in observed.items()
                             if {bool(own) for at,own in events if abs(at-r["at"])<=1800}=={False,True}}
            break
    return joined


def notices(groups,items,now,joined=None):
    """For the resident's private wake only. Never infer a guest from friendship alone."""
    joined=joined or {}
    recent={peer:[r for r in group if now-3*86400<=r["at"]<=now+1] for peer,group in groups.items()}
    names=peer_names(groups)
    notes=[]
    for host,rows in recent.items():
        offers={}
        for r in rows:
            w=r["words"]
            if r["own"] or not HOME_MEAL.search(w) or UNSURE.search(w) or CANCEL.search(w):continue
            due=due_at(w,r["at"])
            if now<due<=now+2*86400:offers[due]=r
        for due,offer in offers.items():
            later=[r for r in rows if r["at"]>=offer["at"]]
            if any(not UNSURE.search(r["words"]) and not re.search(r"[？?]",r["words"])
                   and (RESCHEDULE.search(r["words"]) or CANCEL.search(r["words"]))
                   and same_meal(r["words"],r["at"],due)
                   and (FOOD.search(r["words"]) or same_clock(r["words"],r["at"],due)) for r in later):continue
            if any(i["peer"]==host and i["due"]==due and i["status"] in ("已改约","已取消") for i in items):continue
            agreed=any(i["peer"]==host and i["due"]==due and i.get("hosted_by_peer") and i["status"]=="已约好" for i in items)
            requests=[r for r in later if not r["own"] and RELAY.search(r["words"]) and not CLOSE.search(r["words"])
                      and same_clock(r["words"],r["at"],due) and date_for(r["words"],r["at"],due)==local(due).date()]
            if not requests and not agreed:continue
            note={"东道主":(offer["name"] or "").split("#")[0]+"#"+host,"地点":"对方家，实际地址和走法按城市记录核实",
                  "饭约":local(due).strftime("%Y-%m-%d %H:%M"),"状态":"双方已确认" if agreed else "收到邀请，是否答应看记录",
                  "相对日期":"今天" if local(due).date()==local(now).date() else
                             "明天" if local(due).date()==local(now).date()+timedelta(days=1) else "后天"}
            doubts=[]
            for request in requests:
                for guest,name in named(request["words"],names).items():
                    if guest==host or guest in joined.get((host,due),()):continue
                    target=recent[guest]
                    reports=[r for r in later if r["own"] and r["at"]>=request["at"]
                             and guest in named(r["words"],names) and re.search(r"问过|问了|说了|传了|带到|转告了|告诉了",r["words"])]
                    forwarded=[r for r in target if r["own"] and r["at"]>=request["at"]
                               and host in named(r["words"],names) and (RELAY.search(r["words"]) or FOOD.search(r["words"]))]
                    conflicts=[r for r in reports+forwarded if DATED.search(r["words"]) and
                               same_clock(r["words"],r["at"],due) and stated_day(r["words"],r["at"]) not in (None,local(due).date())]
                    if not conflicts:continue
                    conflict=max(conflicts,key=lambda r:r["at"])
                    if resolved(target,conflict["at"],due):continue
                    if not forwarded and not any(r["at"]>=request["at"] and not r["own"] and
                            same_clock(r["words"],r["at"],due) and RESPONSE.search(r["words"]) for r in target):continue
                    label=name+"#"+guest
                    if label not in doubts:doubts.append(label)
            if (host,due) in joined:
                if not doubts:continue
                note["状态"]="已有当面见面的记录"
            if doubts:
                note["转告日期有出入"]=doubts
                note["核对线索"]="跨日后提到的日期与原约不符。只说钟点不等于说清日期。可以查各自往来，自主决定是否向本人澄清具体月日和时间；不透露其他人的聊天。"
            if doubts or local(offer["at"]).date()!=local(now).date() or now>=due-3600:notes.append(note)
    return notes
