"""Small same-peer conversation excerpts and outstanding, attributed waiting messages."""
from collections import defaultdict
from datetime import datetime
import re

from . import peer_dialogue, peer_outings, peer_social
from .meeting_terms import Places
from .world_observation import SHANGHAI


WAIT=re.compile(r"(?:我.{0,26}(?:等你|等着你|没走远)|我到了.{0,22}(?:桌|门口|等)|(?:翻|坐|站)着等你|你到了.{0,13}(?:这边|找我|看见我))")
WAIT_FOR_WORDS=re.compile(r"等(?:着)?你(?:的)?(?:消息|回复|答复|说|讲|读|念|通知|报信|报平安|喊我)")
TRAVEL=re.compile(r"我.{0,28}(?:过去|过来|去找你|来找你|往.{0,12}去|内到)|吃完.{0,16}(?:来|去)|收完.{0,12}过去")
RELEASE=re.compile(r"去不成|来不成|不来[了啦]|不去[了啦]|别等我|不用等我|先回家了|不等了")
DEPARTED=re.compile(r"(?:^|[，,。！!])\s*(?:我(?:也|早就|已经|刚)?|已经)(?:先|刚|都)?"
                    r"(?:走了|离开(?:这儿|这里|那儿)?了|不在(?:那儿|那边|这里|这儿|了)|上车了|回家了)(?!再|就|吗|么|[？?])")
FUTURE=re.compile(r"明[天早晚日]|后天|下周|下次|改天")


def keep(db,ctx,peer,name,at,own,words,channel,location,order=None):
    recent_since=max(ctx["cutoff"],ctx["now"]-peer_dialogue.HORIZON)
    db.execute("DELETE FROM peer_recent WHERE scope=? AND at<?",(ctx["scope"],recent_since))
    if at<recent_since or channel not in ("当面","消息","留言") or not peer_dialogue.usable(words):return False
    new=peer_dialogue.remember(db,ctx,peer,at,own,words,order,channel)
    if not new and order is None:return False
    db.execute("INSERT OR IGNORE INTO peer_recent(scope,peer,name,at,own,words,channel,place,native_order) VALUES(?,?,?,?,?,?,?,?,?)",
               (ctx["scope"],peer,name,at,int(own),words,channel,location,order))
    if order is not None:
        db.execute("UPDATE peer_recent SET native_order=? WHERE scope=? AND peer=? AND at=? AND own=? AND words=?",
                   (order,ctx["scope"],peer,at,int(own),words))
    db.execute("DELETE FROM peer_recent WHERE scope=? AND peer=? AND id NOT IN "
               "(SELECT id FROM peer_recent WHERE scope=? AND peer=? ORDER BY at DESC,native_order IS NULL DESC,native_order DESC,id DESC LIMIT 3)",
               (ctx["scope"],peer,ctx["scope"],peer))
    return new


def attributed(row):
    return {"时间":datetime.fromtimestamp(row["at"],SHANGHAI).strftime("%m-%d %H:%M"),"谁":"听澜" if row["own"] else row["name"],
            "方式":row["channel"],"原话":row["words"][:280]+("…" if len(row["words"])>280 else "")}


def cancelled_wait(row,last,places,items):
    """A confirmed cancellation only ends a prior wait attributable to that meeting."""
    site=places.spoken(last["words"],names=(last["name"],))
    if not site:return False
    venue=places.resolve(site) or site
    start=datetime.fromtimestamp(last["at"],SHANGHAI).date().isoformat()
    end=datetime.fromtimestamp(row["at"],SHANGHAI).date().isoformat()
    matched=False
    for item in items:
        if item["second"]["at"]>last["at"]:continue
        day=datetime.fromtimestamp(item["due"],SHANGHAI).date().isoformat() if item["due"] else item.get("day","")
        if not start<=day<=end or (places.resolve(item["place"]) or item["place"])!=venue:continue
        if item["status"]=="已约好":return False
        if item["status"]=="已取消" and item.get("update") is not None and item["update"]["id"]==row["id"]:
            matched=True
    return matched


def waiting(rows,places,items=()):
    cancelled={x["update"]["id"] for x in items if x["status"]=="已取消" and x.get("update") is not None}
    last=promised=None;site=""
    for row in rows:
        words=row["words"]
        if not peer_dialogue.usable(words):continue
        if last and cancelled and row["id"] in cancelled and cancelled_wait(row,last,places,items):
            last=promised=None;site=""
            continue
        released=RELEASE.search(words) or not row["own"] and DEPARTED.search(words) and not FUTURE.search(words)
        if released and not re.search(r"如果|假如|要是.{0,14}(?:不来|不去)|[“「]|听说",words):
            last=promised=None;site=""
            continue
        if FUTURE.search(words) or re.search(r"[“「]|听说|以前",words):continue
        if last and row["channel"]=="当面" and last["channel"]!="当面":
            last=promised=None;site=""
        loc=places.spoken(words,names=(row["name"],))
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


def prior_contact(db,ctx,peer):
    """Only days with speech on both sides. Silence says nothing about closeness."""
    if ctx.get("epoch") is None or not ctx.get("binding"):return None
    today=datetime.fromtimestamp(ctx["now"],SHANGHAI).replace(hour=0,minute=0,second=0,microsecond=0)
    days,met=db.execute(
        "SELECT COUNT(*),SUM(face) FROM ("
        "SELECT MAX(channel='当面') AS face FROM peer_activity "
        "WHERE scope=? AND peer=? AND at>=? AND at<? "
        "GROUP BY date(at,'unixepoch','+8 hours') HAVING MIN(own)=0 AND MAX(own)=1)",
        (ctx["scope"],peer,ctx["cutoff"],today.timestamp())).fetchone()
    if days:return {"以前双方都开口的天数":days,"其中有当面交谈":met}
    return None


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


def pickup_time(db,ctx,peer,at):
    """Only read the speaker's matching excerpt. Never persist a time or a quote."""
    times=set()
    for row in db.execute("SELECT words FROM peer_recent WHERE scope=? AND peer=? AND at=? AND own=1",
                          (ctx["scope"],peer,at)):
        words=row["words"]
        if "说去接人" not in peer_dialogue.classify(words):continue
        clocks=re.findall(r"(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)(?!\d)",words)
        if len(clocks)==1 and peer_social.TIMED_PICKUP.search(words):
            times.add("%02d:%s"%(int(clocks[0][0]),clocks[0][1]))
    if len(times)==1:return times.pop()
    return None


def social_context(db,ctx,present):
    """Recall parallel conversations by ID, without quoting one peer to another."""
    now=ctx["now"]
    events=defaultdict(list)
    own_lines=[]
    for r in db.execute("SELECT peer,at,own,cues FROM peer_cues WHERE scope=? AND at BETWEEN ? AND ? "
                        "ORDER BY at,native_order IS NULL,native_order,id",
                        (ctx["scope"],max(ctx["cutoff"],now-3*3600),now+1)):
        if not re.fullmatch(r"\d{1,12}",r["peer"]):continue
        tags=peer_dialogue.decode(r)
        if tags is None:continue
        event=(r["at"],r["own"],tags)
        events[r["peer"]].append(event)
        if r["own"]:own_lines.append(event)
    agenda=[]
    for peer,lines in events.items():
        notes=peer_social.threads(lines)
        if peer in present:notes.pop("接人",None)
        if notes:
            row={"鱼友":"#"+peer,"提过":[
                {"发言时间":datetime.fromtimestamp(t,SHANGHAI).strftime("%m-%d %H:%M"),"线索":note}
                for t,note in sorted(notes.values())]}
            if "物品" in notes:row["涉及物品"]=True
            if "接人" in notes and (clock:=pickup_time(db,ctx,peer,notes["接人"][0])):
                row["自己说的接人钟点，非到达证明"]=clock
            agenda.append(row)
    ctx["social_threads"]=agenda
    ctx["recent_rhythm"]=peer_social.rhythm(own_lines[-6:])


def for_turn(db,ctx,peers,items,*,book_path=None):
    now=ctx["now"];places=ctx.get("places") or Places();by_peer=defaultdict(list)
    ctx.pop("local_interests",None)
    for row in db.execute("SELECT * FROM meeting_lines WHERE scope=? AND at BETWEEN ? AND ? "
                          "ORDER BY peer,at,native_order IS NULL,native_order,id",
                          (ctx["scope"],max(ctx["cutoff"],now-3*3600),now+1)):
        by_peer[row["peer"]].append(row)
    meetings=defaultdict(list)
    for item in items:
        if item["status"] in ("已约好","已取消") and item["place"]:
            meetings[item["peer"]].append(item)
    waits={p:w for p,rows in by_peer.items() if (w:=waiting(rows,places,meetings[p]))}
    scheduled,onsite=visit_context(db,ctx,items,places)
    ctx["onsite_agreements"]={p:item["second"]["id"] for p,item in onsite.items()}
    present=peer_dialogue.in_scene(ctx)
    social_context(db,ctx,present)
    trips=peer_outings.crew(book_path,ctx,set(peers)|set(present),max(ctx["cutoff"],now-peer_dialogue.HORIZON)) if book_path else {}
    selected=list(dict.fromkeys([*peers,*sorted(onsite),*sorted(scheduled),*sorted(waits,key=lambda p:by_peer[p][-1]["at"],reverse=True)]))
    reunion = None
    today = datetime.fromtimestamp(now, SHANGHAI).date()
    if len(selected)<3 and present:
        rows=db.execute("SELECT peer,MAX(at) AS latest FROM peer_recent WHERE scope=? AND at BETWEEN ? AND ? "
                        "GROUP BY peer ORDER BY latest DESC,peer",
                        (ctx["scope"],max(ctx["cutoff"],now-peer_dialogue.HORIZON),now))
        local=[r for r in rows if r["peer"] in present and r["peer"] not in selected]
        reunion=next((r["peer"] for r in local if datetime.fromtimestamp(r["latest"],SHANGHAI).date()<today),None)
        if reunion:selected.append(reunion)
        # Seeing someone again is an opening, not a reason to reopen a handled appointment.
        interests=[]
        for row in local[:3]:
            peer=row["peer"]
            if peer==reunion:continue
            cues=peer_dialogue.progress(db,ctx,peer,())
            topics={k:cues[k] for k in ("对方说过的喜好","双方都提过","一起聊过的活动","随口邀约") if k in cues}
            if peer in trips:topics["曾有同行记录"]=trips[peer]
            if topics:interests.append({"鱼友":present[peer],**topics})
        ctx["local_interests"]=interests
    # An actual shared outing may have happened in silence.
    covered=set(selected)|{x["鱼友"].rpartition("#")[2] for x in ctx.get("local_interests",())}
    for peer in sorted((trips.keys() & present.keys()) - covered):
        ctx.setdefault("local_interests",[]).append({"鱼友":present[peer],"曾有同行记录":trips[peer]})
    out={}
    for peer in selected[:max(3,len(peers))]:
        recent=db.execute("SELECT * FROM peer_recent WHERE scope=? AND peer=? AND at BETWEEN ? AND ? "
                          "ORDER BY at,native_order IS NULL,native_order,id",
                          (ctx["scope"],peer,max(ctx["cutoff"],now-peer_dialogue.HORIZON),now+1)).fetchall()
        recent=[r for r in recent if peer_dialogue.usable(r["words"])]
        if not recent:
            if peer in trips:
                out[peer]={"鱼友":present.get(peer,"#"+peer),"曾有同行记录":trips[peer]}
            continue
        name=next((r["name"] for r in reversed(recent) if r["name"] and not r["name"].startswith("#")),"")
        entry={"鱼友":present.get(peer,name+"#"+peer)}
        progress=peer_dialogue.progress(db,ctx,peer,recent)
        state=peer_outings.meeting(items,peer,now,max(ctx["cutoff"],now-peer_dialogue.HORIZON),recent,peer_dialogue.usable)
        if state:entry["约见进展"]=state
        if progress:entry["这段往来"]=progress
        if history:=prior_contact(db,ctx,peer):entry["以往接触"]=history
        if peer in trips:entry["曾有同行记录"]=trips[peer]
        if peer in present:entry["本次同场"]=True
        if any(label.endswith("#"+peer) for label in (ctx.get("visit_scene") or {}).get("away",())):
            entry["现场变化"]="对方已离场，先前的当面谈话属于过去"
        if peer in peers or peer in scheduled or peer in onsite or peer == reunion:
            entry["最近原话"]=[attributed(r) for r in (recent if len(out)<3 else recent[-1:])]
        if len(recent)>1 and recent[-1]["channel"]!=recent[-2]["channel"]:
            entry["交谈方式变化"]=recent[-2]["channel"]+"转为"+recent[-1]["channel"]+"，沿用话题，位置看当前现场"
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
