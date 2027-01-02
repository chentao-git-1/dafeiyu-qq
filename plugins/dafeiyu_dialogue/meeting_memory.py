"""Project mutually agreed FishWorld meetings from dated, attributed native speech."""
from datetime import datetime
from dafeiyu.dialogue.free_expression import fact
from dafeiyu.life import friends
from functools import lru_cache
import json
import re

from . import peer_history, dinner_guests, peer_plans
from .world_observation import SHANGHAI
from . import peer_turns


from .meeting_terms import TIME,PART,HERE,RENDEZVOUS,VISIT,DATED,Places,appointment_time,day_period,same_place,without_clock_ranges
MEET = re.compile(r"门口见|门口等|见面|碰头|会合|找你|你来.{0,7}找|等你|等我|一起.{0,6}(?:去|吃|看|走|玩)|占.{0,6}[位座]|[点时].{0,8}见|[:：]\d\d.{0,7}见")
YES = re.compile(r"^(?:嗯嗯?|好[呀啊哇的啦嘞]?|行[啊呀]?|可以|成|没问题)(?:[，,。！!\s]|$)|就这么定|一言为定|到时见|门口见|我会准时到|我去找你")
WISH = re.compile(r"改天|有空|以后有机会|到时候再说|如果|假如|要是|我想过|不一定|还没定|记岔|记错|假设|我听说")
CANCEL = re.compile(r"不(?:去|来|见|约)了|去不了|来不了|取消(?:见面|约定|今天的约)?|别等我|不用等我|改天再约")
CHANGE = re.compile(r"改到|改成|改约|推迟到|提前到|换到|改(?:在|去)")
ARRIVED = re.compile(r"我(?:也|刚|已经)?到(?:了|啦|了啊)|我(?:也|刚)?进.{0,5}(?:馆|室|店)|看见你|见到你|你来啦|你到了呀|总算碰[上到]|终于见面")
PAST = re.compile(r"昨天|前天|上次|那天|当时|上回|原来约过")
CHECK = re.compile(r"约好|约了|约过|约在|约定|有约|没约|赴约|见面|碰头|约的|几点见|那边(?:呢|怎么样)|(?:安排|约会).{0,5}(?:呢|了没|吗)")
SCHEDULE = re.compile(
    r"(?:那|所以|对了)?[，,\s]*(?:听澜[，,\s]*)?(?:你)?(?:今天|今日|明天|后天|今晚|明晚|今早|明早)?(?:你)?"
    r"(?:上午|下午|晚上|早上|中午)?(?:还|是|到底|是不是)?(?:有没有约(?:会|定)?|有约(?:会|定)?|有(?:没有)?什么约(?:会|定)?|"
    r"约了谁|跟谁有约|和谁有约|(?:要|准备)?(?:跟|和)谁见面|有谁约你|有约没|没约)"
    r"(?:了|没有|没)?[吗嘛呀啊呢吧啦哇哦？?。！!，,\s]*")
RECHECK = re.compile(r"(?:有(?:的|吧|呀|啊)?|不对(?:吧)?|不是吧|有约吧)?[，,\s]*(?:你)?(?:再|仔细|好好)(?:查查|看看|想想|翻翻|查一下|看一下|确认一下|核对一下)(?:呀|吧|呢|啊)?[？?。！!\s]*")
PERIOD_COMMIT = re.compile(r"就定|定在|说好|约在|约好|约定")
EVIDENCE = re.compile(r"原话|原文|逐字|聊天记录|怎么说的|怎么回的|把.{0,6}记录.{0,6}给我")
WAIT=re.compile(r"(?:我.{0,18}(?:等你|等着你|没走远)|我到了|我在.{0,20}(?:长桌|门口|等你)|(?:翻|坐|站)着等你)")
DIRECTIVE = re.compile(r"你去|帮我|替我|转告|问问|打个招呼|约一下|帮.{0,6}约|要不咱")
ACTIVE = "已约好"


def place(words,places=None,*,name=""):
    return (places or Places()).spoken(words,names=(name,))


def usable(words,places=None):
    return bool((MEET.search(words) or RENDEZVOUS.search(words)) and (TIME.search(words) or PART.search(words) or place(words,places)))


def relevant(words, channel):
    return bool(MEET.search(words) or YES.search(words) or CHANGE.search(words) or CANCEL.search(words) or WAIT.search(words)
                or PART.search(words) and re.search(r"去找|再来|过去|碰头|一起|来找",words)
                or channel=="当面" and (ARRIVED.search(words) or peer_plans.SEATED.search(words)))


def put(db, ctx, peer, name, at, own, words, channel, location="",order=None):
    if (not re.fullmatch(r"\d{1,12}",peer) or not ctx["cutoff"]<=at<=ctx["now"]+60
            or not 0<len(words)<=750):
        return
    new=peer_turns.keep(db,ctx,peer,name,at,own,words,channel,location,order)
    friends.remember(db,ctx,peer,name,at,own,channel)
    if not (relevant(words,channel) or dinner_guests.relevant(words,own) or peer_plans.relevant(words)
            or RENDEZVOUS.search(words) or peer_turns.TRAVEL.search(words)
            or peer_turns.WAIT.search(words) or peer_turns.RELEASE.search(words)
            or not own and peer_turns.DEPARTED.search(words)):return new
    db.execute("INSERT OR IGNORE INTO meeting_lines(scope,peer,name,at,own,words,channel,place) VALUES(?,?,?,?,?,?,?,?)",
               (ctx["scope"],peer,name,at,int(own),words,channel,location))
    if order is not None:
        db.execute("UPDATE meeting_lines SET native_order=? WHERE scope=? AND peer=? AND at=? AND own=? AND words=?",
                   (order,ctx["scope"],peer,at,int(own),words))
    return new


def home_of(words,own):
    """Use speaker perspective for display only, never as an address for a trip."""
    if re.search(r"我在家等你(?!的?(?:消息|回复|电话))|来我家(?!的|附近)",words):return bool(own)
    if re.search(r"(?:去|到)你家(?!的|附近)",words):return not own
    return None


def in_period(due,period):
    bounds={"凌晨":(0,5),"清早":(5,9),"早上":(5,12),"上午":(5,12),
            "中午":(11,14),"下午":(12,18),"傍晚":(17,20),"晚上":(18,24)}
    lo,hi=bounds.get(period,(0,0))
    return lo<=datetime.fromtimestamp(due,SHANGHAI).hour<hi


def refinement(opened,window,due,site,first):
    # Only an adjacent reaffirmation of the same window can turn an existing
    # rough agreement into a precise one. Two venues or two times stay distinct.
    if not window or not due or not in_period(due,window[1]) or re.search(r"另约|另一|再约|还要|第二场",first["words"]):
        return None
    date=datetime.fromtimestamp(due,SHANGHAI).date().isoformat()
    candidates=[x for x in opened if x["status"]==ACTIVE and not x["due"]
                and x["day"]==date and x["period"]==window[1] and x["peer"]==first["peer"]
                and x["second"]["at"]<=window[0]<=first["at"]<=x["second"]["at"]+1800
                and (not x["place"] or (site and same_place(site,x["place"])))]
    return candidates[0] if len(candidates)==1 else None


def project(rows,places=None,*,dinners=None):
    if dinners is None:
        rows=list(rows)
        dinners=dinner_guests.attendance(rows)
    places=places or Places()
    items=[]
    draft=anchor=window=None
    for row in rows:
        words=without_clock_ranges(row["words"]).strip();at=row["at"]
        if not words:continue
        # A shift or opening interval is not a reply to a pending invitation.
        if words!=row["words"].strip() and not (TIME.search(words) or MEET.search(words)
                or RENDEZVOUS.search(words) or CHANGE.search(words) or CANCEL.search(words)):continue
        if draft and at-draft[0]["at"]>6*3600:draft=None
        if anchor and at-anchor[0]>3*3600:anchor=None
        loc=place(words,places,name=row["name"])
        day,part=day_period(words,at)
        meeting=bool(MEET.search(words) or RENDEZVOUS.search(words))
        # "Yesterday" can date the agreement, not the meeting. Require a
        # direct withdrawal at one explicit venue, never a carried location.
        if "取消" in words and re.search(r"昨天|昨晚",words):
            venue=places.resolve(loc) if loc else None
            if not venue or not re.fullmatch(
                    r"(?:昨天|昨晚)(?:我们|咱们|咱俩)?(?:说好|约好|说定)的?(?:今天)?(?:在|去)?"+re.escape(loc)+
                    r"的?(?:见面|碰头|约定|约会|约)[，,]?(?:今天)?(?:已经|已)?取消了?[。！!]*",row["words"].strip()):continue
            today=datetime.fromtimestamp(at,SHANGHAI).date()
            def agreed_yesterday(x):
                return (today-datetime.fromtimestamp(x["second"]["at"],SHANGHAI).date()).days==1
            def due_today(x):
                return (datetime.fromtimestamp(x["due"],SHANGHAI).date()==today if x["due"]
                        else x["day"]==today.isoformat())
            matches=[x for x in items if x["peer"]==row["peer"] and x["place"] and
                     places.resolve(x["place"])==venue and (agreed_yesterday(x) or due_today(x))]
            if len(matches)!=1:continue
            item=matches[0]
            if item["status"]==ACTIVE and agreed_yesterday(item) and due_today(item):
                item.update(status="已取消",update=row)
                # An undated wait can itself be a draft. A different dated
                # proposal at the same venue can still receive its own reply.
                if (draft and not draft[2] and not draft[4] and draft[3] and places.resolve(draft[3])==venue
                        and peer_turns.WAIT.search(draft[0]["words"])):draft=None
                if anchor and places.resolve(anchor[1])==venue:anchor=None
            continue
        if PAST.search(words) or re.search(r"(?:中午|早上|晚上)(?:吃|做|剩|留)的",words) and not TIME.search(words):continue
        if draft and re.search(r"差点|幸好没|别提前|不用提前|还早|记岔|时间弄错",words) and TIME.search(words):
            draft=None
            anchor=None
        # A same-peer decision (e.g. "就定今天下午") can qualify the precise
        # hour agreed a few minutes later. Never roll a bare past time forward.
        if window and (at-window[0]>1800 or DATED.search(words) or PART.search(words)
                       or CHANGE.search(words) or CANCEL.search(words)):
            window=None
        if day and part and PERIOD_COMMIT.search(words) and not (WISH.search(words) or re.search(r"[？?]",words)):
            if day==datetime.fromtimestamp(at,SHANGHAI).date().isoformat():window=(at,part)
        visit=VISIT.search(words)
        if visit and not MEET.search(words) and not CHANGE.search(words):
            if not re.search(r"行不行|行吗|好吗|好不好|可以吗|可以不|怎么样|方便吗|家吗|约在|说好|就定|[？?]",words) and not draft:continue
            if re.search(r"赶不到|到不了|不去|不来|预计|大概|路过",words) and not CANCEL.search(words):continue
        change=bool(CHANGE.search(words) or re.search(r"去不成|来不成|赶不上|到不了",words) and meeting) and bool(TIME.search(words) or day or loc)
        opened=[x for x in items if x["status"] in (ACTIVE,"提出改约，待另一方确认")]
        def matching(site):
            candidates=[x for x in opened if not site or not x["place"] or same_place(site,x["place"])]
            if len(candidates)>1:
                stamp=appointment_time(words,at)
                candidates=[x for x in candidates if stamp and x["due"]==stamp]
            return candidates[0] if len(candidates)==1 else None
        previous_site=anchor[1] if anchor else ""
        if loc and previous_site and loc!=previous_site and not places.resolve(loc):
            previous=places.resolve(previous_site)
            if previous and (("·"+loc) in previous_site or re.search(r"最里|里面|那排|这头|里头|楼里",words)):
                loc=previous[1]+"·"+loc
        if CANCEL.search(words) and not change and not re.search(r"如果|要是|假如|是否|没(?:有)?取消|不(?:想|用)?取消|取消.{0,8}[吗？?]|取消(?:订阅|会员|订单|点单|订餐|关注)",words):
            item=matching(loc or previous_site)
            if item and item["due"] and not peer_plans.same_meal(words,at,item["due"]):
                continue
            if item:item.update(status="已取消",update=row)
            draft=anchor=None
            continue
        if WISH.search(words) and not change:
            if draft and row["own"]!=draft[0]["own"]:draft=None
            continue
        if not change and re.search(r"不方便|(?<!行)不行|没法来|没法去|去不了|来不了|到不了|再说吧",words):
            draft=None
            continue
        if row["channel"]=="当面" and ARRIVED.search(words) and not re.search(r"没见到|还没到|还没看见|没碰到|要是|如果",words):
            candidates=[x for x in opened if x["status"]==ACTIVE and x["due"] and -1800<=at-x["due"]<=3*3600
                        and (not x["place"] or same_place(row["place"],x["place"]))]
            if len(candidates)==1:candidates[0].update(status="已有当面见面的记录",update=row)
            continue
        if loc and (meeting or peer_turns.WAIT.search(words) or peer_turns.TRAVEL.search(words)):anchor=(at,loc)
        when=appointment_time(words,at,carry=window[1] if window and meeting else "")
        if change:
            prior=matching(previous_site) or matching(loc)
            if not prior and CHANGE.search(words) and len(opened)==1:prior=opened[0]
            if prior and prior["due"] and peer_plans.FOOD.search(words) and not peer_plans.same_meal(words,at,prior["due"]):
                prior=None
            if prior:prior.update(status="提出改约，待另一方确认",update=row)
            site=loc or previous_site or (prior["place"] if prior else "")
            due=when if day else appointment_time(words,at,prior["due"] if prior else 0)
            draft=(row,prior,due,site,day,part)
            continue
        yes_only=bool(re.fullmatch(r"(?:好[啊呀哇的啦嘞]?|行[呀啊]?|嗯嗯?|可以|成|没问题|一言为定|就这么定)[！!。]*",words.strip()))
        reply_to_meeting=bool(peer_turns.WAIT.search(words) or peer_turns.TRAVEL.search(words))
        if (draft and row["own"]!=draft[0]["own"] and (YES.search(words) or reply_to_meeting) and (yes_only or meeting or when or day or reply_to_meeting)
                and not re.search(r"[？?]",words)):
            first,prior,proposed,site,prior_day,prior_part=draft
            offered=appointment_time(words,at,proposed)
            if len(TIME.findall(words))>1 and not offered:
                draft=None
                continue
            proposed_home=home_of(first["words"],first["own"])
            accepted_home=home_of(words,row["own"])
            if ((offered and proposed and offered!=proposed) or (loc and site and not same_place(loc,site))
                    or (proposed_home is not None and (loc or (accepted_home is not None and proposed_home!=accepted_home)))
                    or (site and accepted_home is not None)
                    or (VISIT.search(first["words"]) and not site and loc)
                    or (day and prior_day and day!=prior_day) or (part and prior_part and part!=prior_part)):
                draft=(row,prior,offered,loc or site,day or prior_day,part or prior_part)
                continue
            due=offered or proposed
            site=loc or site or (row["place"] if row["channel"]=="当面" and HERE.search(words) else "")
            day=day or prior_day;part=part or prior_part
            if (due and due<at-15*60) or not (due or day or site):
                draft=None
                continue
            if prior:prior.update(status="已改约",update=row)
            rough=refinement(opened,window,due,site,first) if not prior else None
            if rough is not None:
                items.remove(rough)
                day,part=rough["day"],rough["period"]
            if not any(x["status"]==ACTIVE and x["due"]==due and (due or x.get("day")==day and x.get("period")==part)
                       and x["place"]==site for x in opened):
                items.append(dict(peer=row["peer"],name=row["name"],due=due,place=site,day=day,period=part,
                                  status=ACTIVE,first=first,second=row,update=None))
            draft=window=None
        elif usable(words,places) or meeting and ((draft and row["own"]==draft[0]["own"]) or HERE.search(words)):
            if when and when<at-15*60:continue
            if visit and TIME.search(words) and not when:continue
            carry=draft if draft and row["own"]==draft[0]["own"] else None
            deictic=row["place"] if row["channel"]=="当面" and HERE.search(words) else ""
            site=loc or (carry[3] if carry else "") or ("" if visit else previous_site) or deictic
            draft=(row,None,when or (carry[2] if carry and not day else 0),site,day or (carry[4] if carry else ""),
                   part or (carry[5] if carry else ""))
    return peer_plans.guest_home(dinner_guests.integrate(items,dinners),rows)


@lru_cache(maxsize=3)
def saved_places(raw):
    return Places(json.loads(raw))


def use_places(db,ctx,write=False):
    places=ctx.get("places")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='meeting_map' AND type='table'").fetchone():return places
    row=db.execute("SELECT places FROM meeting_map WHERE id=1").fetchone()
    if places and places.rows and write:
        raw=json.dumps(places.rows,ensure_ascii=False,separators=(",",":"))
        if not row or row[0]!=raw:db.execute("INSERT OR REPLACE INTO meeting_map VALUES(1,?)",(raw,))
    elif not places and row:
        ctx["places"]=places=saved_places(row[0])
    return places


def all_items(db,ctx):
    places=use_places(db,ctx)
    order="native_order IS NULL,native_order,id" if any(r[1]=="native_order" for r in db.execute("PRAGMA table_info(meeting_lines)")) else "id"
    rows=db.execute("SELECT * FROM meeting_lines WHERE scope=? AND at>=? AND at<=? ORDER BY peer,at,"+order,
                    (ctx["scope"],ctx["cutoff"],ctx["now"]+1)).fetchall()
    by_peer={}
    for row in rows:by_peer.setdefault(row["peer"],[]).append(row)
    items=[]
    meals=[]
    for group in by_peer.values():
        dinners=dinner_guests.attendance(group)
        meals.extend(dinners)
        items.extend(project(group,places,dinners=dinners))
    ctx["meal_rosters"]=dinner_guests.roster(meals)
    joined=peer_plans.meeting_evidence(db,ctx,by_peer,items)
    if ctx.get("auto"):
        # One-shot departure reminders may already have fired before a meal ends.
        ctx["shift_meetings"]=[(i["due"],i["place"]) for i in items
                               if i["status"]==ACTIVE and i["due"] and i["due"]>=ctx["now"]-600]
        ctx["peer_meals"]=peer_plans.notices(by_peer,items,ctx["now"],joined)
    return items


def quote(row):
    words=row["words"]
    return {"时间":datetime.fromtimestamp(row["at"],SHANGHAI).strftime("%m-%d %H:%M"),
            "谁":"听澜" if row["own"] else row["name"],"原话":words[:110]+("…" if len(words)>110 else "")}


def packet(item, now):
    when=datetime.fromtimestamp(item["due"],SHANGHAI).strftime("%m-%d %H:%M") if item["due"] else (
        item["day"][5:]+" "+item["period"] if item.get("day") else "具体时间待确认")
    out={"鱼友":item["name"],"约定时间":when,
         "地点":item["place"],"状态":item["status"],"双方原话":[quote(item["first"]),quote(item["second"])]}
    if item["status"]==ACTIVE and item["due"] and item["due"]<now:out["状态"]="已约好，是否赴约待核实"
    if item["update"] is not None:out["后续原话"]=quote(item["update"])
    return out


def continuation(human, previous, labels, recent):
    """At most two adjacent, same-owner turns, newest first. A bare 看看 is not a recheck."""
    if not recent or (previous and "鱼的世界后台唤醒" not in previous and recent[0].strip()!=previous.strip()):return ""
    query=recent[0].strip()
    if RECHECK.fullmatch(query) and len(recent)>1:query=recent[1].strip()
    if not CHECK.search(query) or DIRECTIVE.search(query) or peer_history.DIRECTIVE.search(query):return ""
    if RECHECK.fullmatch(human):
        return query if SCHEDULE.fullmatch(query) or peer_history.name_matches(query,labels) or peer_history.ID.search(query) else ""
    if not SCHEDULE.fullmatch(query):return ""
    names={m[1] for label in labels if (m:=peer_history.PEER.fullmatch(label))}
    exact=[name for name in names if re.fullmatch(r"(?:是|和|跟)?"+re.escape(name)+r"[呀啊呢啦吧哦？?。！!\s]*",human)]
    if len(exact)!=1:return ""
    day=re.search(r"今天|今日|明天|后天|今晚|明晚|今早|明早",query)
    return (day[0] if day else "今天")+"和"+exact[0]+"有约吗？"


def select(items, query, now):
    if not CHECK.search(query) or DIRECTIVE.search(query) or peer_history.DIRECTIVE.search(query):return {}
    broad=bool(SCHEDULE.fullmatch(query))
    ids=peer_history.ID.findall(query)
    names={x["name"] for x in items if x["name"] and x["name"] in query}
    names={n for n in names if not any(n!=other and n in other for other in names)}
    matches=[x for x in items if broad or (x["peer"] in ids if ids else x["name"] in names)]
    if not broad and len({x["peer"] for x in matches})>1:return {"待澄清":"姓名对应多位鱼友，缺少具体对象"}
    if broad or re.search(r"昨天|前天|今天|今日|明天|后天|[今明昨][早晚]",query):
        day=peer_history.relative_day(query,datetime.fromtimestamp(now,SHANGHAI).date())
        matches=[x for x in matches if (datetime.fromtimestamp(x["due"],SHANGHAI).date()==day if x["due"] else x.get("day")==day.isoformat())]
    if broad:
        period=re.search(r"上午|下午|中午|晚上|早上|[今明][早晚]",query)
        if period:
            def in_window(x):
                part={"今早":"早上","明早":"早上","今晚":"晚上","明晚":"晚上"}.get(period[0],period[0])
                if not x["due"]:return x.get("period")==part
                return in_period(x["due"],part)
            matches=[x for x in matches if in_window(x)]
        active=sorted((x for x in matches if x["status"]==ACTIVE),key=lambda x:x["due"] or float("inf"))
        if len(active)>1:
            if all(x.get("dinner") and x["due"]==active[0]["due"] for x in active):
                meal=packet(active[0],now)
                return {"几场约":[{"鱼友":"、".join(x["name"]for x in active),
                                  "约定时间":meal["约定时间"],"状态":meal["状态"]}]}
            if len(active)>3 or len({x["peer"] for x in active})!=len({x["name"] for x in active}):
                return {"待澄清":"多场约见，缺少场次线索"}
            return {"几场约":[{k:v for k,v in packet(x,now).items() if k in ("鱼友","约定时间","状态")} for x in active]}
        if not active:
            if len(matches)==1:return packet(matches[0],now)
            return {"未确认":True}
        return packet(active[0],now)
    requested=place(query)
    if requested:matches=[x for x in matches if requested in x["place"] or x["place"] and x["place"] in requested]
    if not matches:return {}
    if not re.search(r"昨天|前天|上次|之前|原来|那天|过去|记得|约过|当时|曾经",query):
        today=datetime.fromtimestamp(now,SHANGHAI).date().isoformat()
        current=[x for x in matches if x["status"]==ACTIVE and (
            x["due"]>=now-600 if x["due"] else bool(x.get("day") and x["day"]>=today))]
        if current:matches=current
    if len([x for x in matches if x["status"]==ACTIVE])>1:
        return {"待澄清":"同一鱼友有不同约见，需区分日期或地点"}
    return packet(max(matches,key=lambda x:x["second"]["at"]),now)


def spoken_time(when,now):
    if when=="具体时间待确认":return ""
    date,_,clock=when.partition(" ")
    today=datetime.fromtimestamp(now,SHANGHAI)
    day="" if date==today.strftime("%m-%d") else date.replace("-","月")+"日"
    if ":" not in clock:return day+clock
    hour,minute=map(int,clock.split(":"))
    part="凌晨" if hour<5 else "上午" if hour<12 else "中午" if hour==12 else "下午" if hour<18 else "晚上"
    numeral=("十二","一","两","三","四","五","六","七","八","九","十","十一")[hour%12]
    return day+part+numeral+"点"+("半" if minute==30 else f"{minute}分" if minute else "")


def wording(data,query,now,*,follow="",draft=""):
    if data.get("未确认"):return fact("约见","双方尚无可核实约定",mode="未核实")
    if data.get("几场约"):
        pairs=[spoken_time(x["约定时间"],now)+"和"+x["鱼友"] for x in data["几场约"]]
        uncertain=any("待核实" in x["状态"] for x in data["几场约"])
        return fact("约见安排","；".join(pairs)+("，到点的那场是否见面仍未知" if uncertain else ""),
                    *[x["鱼友"] for x in data["几场约"]],mode="未核实" if uncertain else "事实")
    name=data["鱼友"]
    if EVIDENCE.search(query):
        return "\n".join(r["时间"]+" "+r["谁"]+"「"+r["原话"]+"」" for r in
                         [*data["双方原话"],*([data["后续原话"]] if data.get("后续原话") else [])])
    status=data["状态"]
    if status=="已取消":return fact("约见取消",name+" 的约已取消",name,"取消",mode="已确认")
    if status=="已改约":return fact("约见变更",name+" 已改约",name,"改",mode="已确认")
    if "待另一方确认" in status:return fact("改约",name+" 仍在商量，新时间未敲定",name,mode="未核实")
    if "当面" in status:return fact("见面",name+" 已当面见到",name,"见",mode="已确认")
    when=spoken_time(data["约定时间"],now)
    if "那边" in query and ":" in data["约定时间"]:when=data["约定时间"].split()[-1]
    where="在"+data["地点"] if data["地点"] else ""
    if not where:
        homes={home_of(r["原话"],r["谁"]=="听澜") for r in data["双方原话"]}-{None}
        if len(homes)==1:where="在"+("我" if True in homes else name)+"家"
    slot=(name,when,where.removeprefix("在"))
    if "待核实" in status:
        return fact("约见"," ".join(slot)+" 约定时间已到，实际见面待核实",*slot,mode="未核实")
    # Allow natural framing around the checked slots, never free-form factual tails.
    if when and re.fullmatch(r"(?:有[呀啊哇]?[，, ]*)?(?:我)?(?:跟|和)"+re.escape(name)+
                             r"(?:约(?:好)?了|说好(?:了)?|约的是|约在)[，, ]*"+re.escape(when+where)+
                             r"见(?:面)?[呀啊啦呢~～。！!]*",draft.strip()):
        return draft.strip()
    return fact("约见"," ".join(slot)+" 双方已经说好见面",*slot,mode="已确认")


def reminders(db,ctx,items):
    due=[]
    for item in items:
        # A home dinner gets one roster, not a separate departure prompt per guest.
        if item.get("dinner") and item["due"] in ctx.get("hosting_dates",()):continue
        delta=item["due"]-ctx["now"]
        if item["status"]!=ACTIVE or not item["due"] or not -600<=delta<=45*60:continue
        stage="快到点" if delta<=10*60 else "可以准备出发"
        key=f'{item["peer"]}:{item["first"]["id"]}:{item["second"]["id"]}'
        if db.execute("INSERT OR IGNORE INTO reminders(scope,meeting,stage) VALUES(?,?,?)",(ctx["scope"],key,stage)).rowcount:
            due.append(dict(packet(item,ctx["now"]),提示=stage))
        if len(due)==2:break
    return due
