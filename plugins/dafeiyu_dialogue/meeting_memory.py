"""Project mutually agreed FishWorld meetings from dated, attributed native speech."""
from datetime import datetime
from functools import lru_cache
import json
import re

from . import peer_history
from .world_observation import SHANGHAI
from . import peer_turns


from .meeting_terms import TIME,PART,HERE,RENDEZVOUS,Places,appointment_time,day_period,same_place
MEET = re.compile(r"门口见|门口等|见面|碰头|会合|找你|你来.{0,7}找|等你|等我|一起.{0,6}(?:去|吃|看|走|玩)|占.{0,6}[位座]|[点时].{0,8}见|[:：]\d\d.{0,7}见")
YES = re.compile(r"^(?:嗯嗯?|好[呀啊哇的啦嘞]?|行[啊呀]?|可以|成|没问题)(?:[，,。！!\s]|$)|就这么定|一言为定|到时见|门口见|我会准时到|我去找你")
WISH = re.compile(r"改天|有空|以后有机会|到时候再说|如果|假如|要是|我想过|不一定|还没定|记岔|记错|假设|我听说")
CANCEL = re.compile(r"不(?:去|来|见|约)了|去不了|来不了|取消(?:见面|约定|今天的约)?|别等我|不用等我|改天再约")
CHANGE = re.compile(r"改到|改成|改约|推迟到|提前到|换到|改(?:在|去)")
ARRIVED = re.compile(r"我(?:也|刚|已经)?到(?:了|啦|了啊)|我(?:也|刚)?进.{0,5}(?:馆|室|店)|看见你|见到你|你来啦|你到了呀|总算碰[上到]|终于见面")
PAST = re.compile(r"昨天|前天|上次|那天|当时|上回|原来约过")
CHECK = re.compile(r"约好|约了|约过|约在|约定|有约|赴约|见面|碰头|约的|几点见|那边(?:呢|怎么样)|(?:安排|约会).{0,5}(?:呢|了没|吗)")
WAIT=re.compile(r"(?:我.{0,18}(?:等你|等着你|没走远)|我到了|我在.{0,20}(?:长桌|门口|等你)|(?:翻|坐|站)着等你)")
DIRECTIVE = re.compile(r"你去|帮我|替我|转告|问问|打个招呼|约一下|帮.{0,6}约|要不咱")
ACTIVE = "已约好"


def place(words,places=None):
    return (places or Places()).spoken(words)


def usable(words,places=None):
    return bool((MEET.search(words) or RENDEZVOUS.search(words)) and (TIME.search(words) or PART.search(words) or place(words,places)))


def relevant(words, channel):
    return bool(MEET.search(words) or YES.search(words) or CHANGE.search(words) or CANCEL.search(words) or WAIT.search(words)
                or PART.search(words) and re.search(r"去找|再来|过去|碰头|一起|来找",words)
                or channel=="当面" and ARRIVED.search(words))


def put(db, ctx, peer, name, at, own, words, channel, location="",order=None):
    if (not re.fullmatch(r"\d{1,12}",peer) or not ctx["cutoff"]<=at<=ctx["now"]+60
            or not 0<len(words)<=750):
        return
    peer_turns.keep(db,ctx,peer,name,at,own,words,channel,location,order)
    if not (relevant(words,channel) or RENDEZVOUS.search(words) or peer_turns.TRAVEL.search(words) or peer_turns.WAIT.search(words) or peer_turns.RELEASE.search(words)):return
    db.execute("INSERT OR IGNORE INTO meeting_lines(scope,peer,name,at,own,words,channel,place) VALUES(?,?,?,?,?,?,?,?)",
               (ctx["scope"],peer,name,at,int(own),words,channel,location))
    if order is not None:
        db.execute("UPDATE meeting_lines SET native_order=? WHERE scope=? AND peer=? AND at=? AND own=? AND words=?",
                   (order,ctx["scope"],peer,at,int(own),words))


def project(rows,places=None):
    places=places or Places()
    items=[]
    draft=anchor=None
    for row in rows:
        words=row["words"];at=row["at"]
        if draft and at-draft[0]["at"]>6*3600:draft=None
        if anchor and at-anchor[0]>3*3600:anchor=None
        loc=place(words,places)
        day,part=day_period(words,at)
        meeting=bool(MEET.search(words) or RENDEZVOUS.search(words))
        if PAST.search(words):continue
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
            if item:item.update(status="已取消",update=row)
            draft=anchor=None
            continue
        if WISH.search(words) and not change:continue
        if row["channel"]=="当面" and ARRIVED.search(words) and not re.search(r"没见到|还没到|还没看见|没碰到|要是|如果",words):
            candidates=[x for x in opened if x["status"]==ACTIVE and x["due"] and -1800<=at-x["due"]<=3*3600
                        and (not x["place"] or same_place(row["place"],x["place"]))]
            if len(candidates)==1:candidates[0].update(status="已有当面见面的记录",update=row)
            continue
        if loc and (meeting or peer_turns.WAIT.search(words) or peer_turns.TRAVEL.search(words)):anchor=(at,loc)
        when=appointment_time(words,at)
        if change:
            prior=matching(previous_site) or matching(loc)
            if not prior and CHANGE.search(words) and len(opened)==1:prior=opened[0]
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
            if ((offered and proposed and offered!=proposed) or (loc and site and not same_place(loc,site))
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
            if not any(x["status"]==ACTIVE and x["due"]==due and (due or x.get("day")==day and x.get("period")==part)
                       and x["place"]==site for x in opened):
                items.append(dict(peer=row["peer"],name=row["name"],due=due,place=site,day=day,period=part,
                                  status=ACTIVE,first=first,second=row,update=None))
            draft=None
        elif usable(words,places) or meeting and ((draft and row["own"]==draft[0]["own"]) or HERE.search(words)):
            if when and when<at-15*60:continue
            carry=draft if draft and row["own"]==draft[0]["own"] else None
            deictic=row["place"] if row["channel"]=="当面" and HERE.search(words) else ""
            site=loc or (carry[3] if carry else "") or previous_site or deictic
            draft=(row,None,when or (carry[2] if carry and not day else 0),site,day or (carry[4] if carry else ""),
                   part or (carry[5] if carry else ""))
    return items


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
    return [item for group in by_peer.values() for item in project(group,places)]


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


def select(items, query, now):
    if not CHECK.search(query) or DIRECTIVE.search(query):return {}
    labels={x["name"]+"#"+x["peer"] for x in items}
    if not labels:return {}
    ids=peer_history.ID.findall(query)
    # Match whole known names, including 那边; never choose one fish out of two homonyms.
    names={name for label in labels for name in [label.rpartition("#")[0]] if name and name in query}
    names={n for n in names if not any(n!=other and n in other for other in names)}
    matches=[x for x in items if (x["peer"] in ids if ids else x["name"] in names)]
    if not matches:return {}
    if len({x["peer"] for x in matches})>1:return {"待澄清":"是哪位鱼友？告诉我她的鱼世界编号。"}
    if re.search(r"昨天|前天|今天|明天|后天",query):
        day=peer_history.relative_day(query,datetime.fromtimestamp(now,SHANGHAI).date())
        matches=[x for x in matches if (datetime.fromtimestamp(x["due"],SHANGHAI).date()==day if x["due"] else x.get("day")==day.isoformat())]
    if not matches:return {}
    most_recent=sorted(matches,key=lambda x:x["second"]["at"],reverse=True)
    requested=place(query)
    if requested:most_recent=[x for x in most_recent if requested in x["place"] or x["place"] and x["place"] in requested]
    if not most_recent:return {}
    if len([x for x in most_recent if x["status"]==ACTIVE])>1:
        return {"待澄清":"跟她有两件说定的事，你问的是哪天、哪个地方？"}
    return packet(most_recent[0],now)


def reminders(db,ctx,items):
    due=[]
    for item in items:
        delta=item["due"]-ctx["now"]
        if item["status"]!=ACTIVE or not item["due"] or not -600<=delta<=45*60:continue
        stage="快到点" if delta<=10*60 else "可以准备出发"
        key=f'{item["peer"]}:{item["first"]["id"]}:{item["second"]["id"]}'
        if db.execute("INSERT OR IGNORE INTO reminders(scope,meeting,stage) VALUES(?,?,?)",(ctx["scope"],key,stage)).rowcount:
            due.append(dict(packet(item,ctx["now"]),提示=stage))
        if len(due)==2:break
    return due
