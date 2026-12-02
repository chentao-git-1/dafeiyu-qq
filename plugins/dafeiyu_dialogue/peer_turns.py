"""Small same-peer conversation excerpts and outstanding, attributed waiting messages."""
from collections import defaultdict
from datetime import datetime
import re

from .meeting_terms import Places
from .world_observation import SHANGHAI


WAIT=re.compile(r"(?:我.{0,26}(?:等你|等着你|没走远)|我到了.{0,22}(?:桌|门口|等)|(?:翻|坐|站)着等你|你到了.{0,13}(?:这边|找我|看见我))")
WAIT_FOR_WORDS=re.compile(r"等(?:着)?你(?:的)?(?:消息|回复|答复|说|讲|读完|念完)")
TRAVEL=re.compile(r"我.{0,28}(?:过去|过来|去找你|来找你|往.{0,12}去|内到)|吃完.{0,16}(?:来|去)|收完.{0,12}过去")
RELEASE=re.compile(r"去不成|来不成|不来[了啦]|不去[了啦]|别等我|不用等我|先回家了|不等了")
FUTURE=re.compile(r"明[天早晚日]|后天|下周|下次|改天")


def keep(db,ctx,peer,name,at,own,words,channel,location,order=None):
    recent_since=max(ctx["cutoff"],ctx["now"]-2*86400)
    db.execute("DELETE FROM peer_recent WHERE scope=? AND at<?",(ctx["scope"],recent_since))
    if at<recent_since:return
    db.execute("INSERT OR IGNORE INTO peer_recent(scope,peer,name,at,own,words,channel,place,native_order) VALUES(?,?,?,?,?,?,?,?,?)",
               (ctx["scope"],peer,name,at,int(own),words,channel,location,order))
    if order is not None:
        db.execute("UPDATE peer_recent SET native_order=? WHERE scope=? AND peer=? AND at=? AND own=? AND words=?",
                   (order,ctx["scope"],peer,at,int(own),words))
    db.execute("DELETE FROM peer_recent WHERE scope=? AND peer=? AND id NOT IN "
               "(SELECT id FROM peer_recent WHERE scope=? AND peer=? ORDER BY at DESC,native_order IS NULL DESC,native_order DESC,id DESC LIMIT 3)",
               (ctx["scope"],peer,ctx["scope"],peer))


def attributed(row):
    return {"时间":datetime.fromtimestamp(row["at"],SHANGHAI).strftime("%m-%d %H:%M"),"谁":"听澜" if row["own"] else row["name"],
            "方式":row["channel"],"原话":row["words"][:280]+("…" if len(row["words"])>280 else "")}


def waiting(rows,places):
    last=promised=None;site=""
    for row in rows:
        words=row["words"]
        if RELEASE.search(words) and not re.search(r"如果|假如|要是.{0,14}(?:不来|不去)",words):
            last=promised=None;site=""
            continue
        if FUTURE.search(words) or re.search(r"[“「]|听说|以前",words):continue
        if last and row["channel"]=="当面" and last["channel"]!="当面":
            last=promised=None;site=""
        loc=places.spoken(words)
        if loc and (WAIT.search(words) or TRAVEL.search(words) or re.search(r"一起|找你|等你|我先走|到.{1,16}门口",words)):
            if not site or places.resolve(loc) or not places.resolve(site):site=loc
        if not row["own"] and WAIT.search(words) and not WAIT_FOR_WORDS.search(words):
            last=row
        if row["own"] and TRAVEL.search(words):promised=row
    if not last:return None
    info={"鱼友当时说":attributed(last)}
    if promised:info["听澜当时说"]=attributed(promised)
    if site:info["谈到的会面地点"]=site
    return info


def visit_context(db,ctx,items,places):
    """Carry a delivered personal reminder to an observed arrival during its original window."""
    now,scope=ctx["now"],ctx["scope"]
    today=datetime.fromtimestamp(now,SHANGHAI).date().isoformat()
    active={x["second"]["id"]:x for x in items if x["status"]=="已约好" and x["place"] and
            (datetime.fromtimestamp(x["due"],SHANGHAI).date().isoformat() if x["due"] else x.get("day"))==today}
    db.execute("DELETE FROM meeting_visits WHERE scope=? AND until<=?",(scope,now))
    scheduled=set()
    for plan in ctx.get("scheduled_plans",()):
        text=plan["title"]+" "+plan["intent"]
        ids=set(re.findall(r"#(\d{1,12})(?!\d)",text))
        if not ids:
            rows=db.execute("SELECT DISTINCT name,peer FROM peer_recent WHERE scope=? AND at BETWEEN ? AND ?",
                            (scope,max(ctx["cutoff"],now-2*86400),now+1))
            ids={r["peer"] for r in rows if r["name"] and r["name"] in text}
            if len(ids)!=1:continue
        scheduled.update(ids)
        opened,until=plan.get("opened"),plan.get("until")
        if len(ids)!=1 or type(opened) not in (int,float) or type(until) not in (int,float) or not opened<=now<until:continue
        candidates=[]
        for key,item in active.items():
            if item["peer"] not in ids or item["due"] and not opened<=item["due"]<until:continue
            venue=places.resolve(item["place"])
            named=places.resolve(text)
            parts=item["place"].split("·")
            if venue and (named==venue or not places.entries(text) and any(len(p)>=2 and p in text for p in parts)):
                candidates.append(key)
        if len(candidates)==1:
            db.execute("INSERT OR IGNORE INTO meeting_visits VALUES(?,?,?,?)",(scope,candidates[0],opened,until))

    onsite={}
    scene=ctx.get("visit_scene") or {}
    place=scene.get("place","")
    if scene and -5<=now-scene["at"]<=90 and "的路上" not in place:
        venue=places.resolve(place)
        nearby={label.rpartition("#")[2] for label in scene["nearby"]}
        for row in db.execute("SELECT agreement,opened FROM meeting_visits WHERE scope=? AND opened<=? AND until>?",(scope,now,now)):
            item=active.get(row["agreement"])
            if not item or not venue or places.resolve(item["place"])!=venue:continue
            arrived=any(type(r.get("t")) is int and row["opened"]<=r["t"]/1000<=now+5 and
                        places.resolve(str(r.get("text","")))==venue for r in ctx.get("arrivals",()))
            if arrived or item["peer"] in nearby:onsite.setdefault(item["peer"],[]).append(item)
    return scheduled,{peer:matches[0] for peer,matches in onsite.items() if len(matches)==1}


def for_turn(db,ctx,peers,items):
    now=ctx["now"];places=ctx.get("places") or Places();by_peer=defaultdict(list)
    for row in db.execute("SELECT * FROM meeting_lines WHERE scope=? AND at BETWEEN ? AND ? "
                          "ORDER BY peer,at,native_order IS NULL,native_order,id",
                          (ctx["scope"],max(ctx["cutoff"],now-3*3600),now+1)):
        by_peer[row["peer"]].append(row)
    waits={p:w for p,rows in by_peer.items() if (w:=waiting(rows,places))}
    scheduled,onsite=visit_context(db,ctx,items,places)
    ctx["onsite_agreements"]={p:item["second"]["id"] for p,item in onsite.items()}
    selected=list(dict.fromkeys([*peers,*sorted(onsite),*sorted(scheduled),*sorted(waits,key=lambda p:by_peer[p][-1]["at"],reverse=True)]))
    reunion = None
    scene = ctx.get("visit_scene") or {}
    today = datetime.fromtimestamp(now, SHANGHAI).date()
    if len(selected) < 3 and scene and -5 <= now-scene["at"] <= 90 and "的路上" not in scene["place"]:
        nearby = {label.rpartition("#")[2] for label in scene["nearby"]}
        if nearby:
            rows = db.execute("SELECT peer,MAX(at) AS latest FROM peer_recent WHERE scope=? AND at BETWEEN ? AND ? "
                              "GROUP BY peer ORDER BY latest DESC,peer",
                              (ctx["scope"], max(ctx["cutoff"], now-2*86400), now))
            reunion = next((r["peer"] for r in rows if r["peer"] in nearby and r["peer"] not in selected
                            and datetime.fromtimestamp(r["latest"], SHANGHAI).date() < today), None)
            if reunion:
                selected.append(reunion)
    out={}
    for peer in selected[:3]:
        recent=db.execute("SELECT * FROM peer_recent WHERE scope=? AND peer=? AND at BETWEEN ? AND ? "
                          "ORDER BY at,native_order IS NULL,native_order,id",
                          (ctx["scope"],peer,max(ctx["cutoff"],now-2*86400),now+1)).fetchall()
        if not recent:continue
        name=next((r["name"] for r in reversed(recent) if r["name"] and not r["name"].startswith("#")),"")
        entry={"鱼友":name+"#"+peer}
        if peer in peers or peer in scheduled or peer in onsite or peer == reunion:
            entry["最近原话"]=[attributed(r) for r in recent]
        if peer == reunion:
            entry["这次在场，上次交谈日期"] = datetime.fromtimestamp(recent[-1]["at"], SHANGHAI).date().isoformat()
        if peer in waits:entry["等待的来由"]=waits[peer]
        # An older appointment never replaces a newer destination named in the conversation.
        agreed=[x for x in items if x["peer"]==peer and x["status"]=="已约好" and x["place"]
                and (x["due"]>=now-3*3600 if x["due"] else x.get("day","")>=datetime.fromtimestamp(now,SHANGHAI).date().isoformat())]
        if agreed or peer in onsite:
            item=onsite.get(peer) or max(agreed,key=lambda x:x["second"]["at"])
            entry["双方约的地点"]=item["place"]
            if peer in scheduled:entry["本轮有自己的赴约提醒"]=True
            if peer in onsite:entry["听澜当前所在场馆"]=ctx["visit_scene"]["place"]
            if item["due"]:entry["双方约的时间"]=datetime.fromtimestamp(item["due"],SHANGHAI).strftime("%m-%d %H:%M")
            elif item.get("day"):entry["双方约的时段"]=item["day"]+" "+item["period"]
        out[peer]=entry
    return out
