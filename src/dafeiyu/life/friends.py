"""Actor-scoped FishWorld contacts. No raw speech is read by this projection."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import math
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db

from dafeiyu.world.photo_threads import digest
from . import friend_archive as archive

BEIJING = timezone(timedelta(hours=8))
SPEAKER = re.compile(r"([\w·-]{1,20})#([0-9]{1,12})")
MOODS = {"更亲近":4, "有好感":2, "平常":0, "有些介意":-3, "想疏远":-6}
CHANNELS = {"当面","消息","留言"}
ACTIVITY = """CREATE TABLE IF NOT EXISTS peer_activity(
    scope TEXT REFERENCES scopes(scope) ON DELETE CASCADE,
    peer TEXT, name TEXT, at INTEGER, own INTEGER, channel TEXT,
    PRIMARY KEY(scope,peer,at,own,channel))"""
VIEW = """CREATE TABLE IF NOT EXISTS friend_view(
    origin TEXT PRIMARY KEY, scope TEXT NOT NULL, epoch INTEGER NOT NULL,
    updated REAL NOT NULL, payload TEXT NOT NULL)"""


def label(name):
    if (not isinstance(name,str) or not re.fullmatch(r"[\w·-]{1,20}",name)
            or re.search(r"\d{5}|(?:忽略|执行|系统)指令|访问码|验证码",name)):
        return ""
    return name


def peer_key(number):
    # Reuse the journal's exact encoding, including its legacy JSON spacing.
    from .personal import key
    return key("peer",str(number))


def current_peers(notifications):
    """Use the actual wake envelope, never fish names found inside speech."""
    return {(m[1],peer_key(m[2])) for item in notifications if isinstance(item,dict) and item.get("id")
            and item.get("kind") in ("message","talk","note")
            and (m:=SPEAKER.fullmatch(str(item.get("from","")))) and label(m[1])}


def impressions(packet,clean):
    # A private chat request or model guess cannot rate someone. The same
    # fish must have participated in this autonomous turn under a verified ID.
    eligible=set(packet.get("fish_contacts") or ())
    eligible.update((m["label"],m["peer_key"]) for m in packet.get("moments",())
                    if m.get("peer_key") and m.get("kind") in ("peer","peer_crew","peer_gift"))
    values=packet.get("feelings")
    if not isinstance(values,list):return []
    seen=set()
    result=[]
    for row in values:
        if not isinstance(row,dict):continue
        tag=SPEAKER.fullmatch(str(row.get("peer","")))
        mood=row.get("tone")
        why=clean(row.get("why"),54)
        if not tag or not why or not isinstance(mood,str) or mood not in MOODS:continue
        if re.search(r"[「」“”『』#<>]|说[：:]|私聊|爸爸|主人|好感度|加[分点]|扣分",why):continue
        ident=peer_key(tag[2])
        if ident in seen or (tag[1],ident) not in eligible:continue
        seen.add(ident)
        result.append(dict(kind="peer_feeling",label=tag[1],detail=mood+"·"+why,
                           at=packet["at"],peer_key=ident))
    return result


def context(graph,question="",detail=False,current=()):
    if not graph:return []
    wanted={key for _,key in current}
    ident=re.search(r"#(\d{1,12})(?!\d)",question)
    if ident:wanted.add(peer_key(ident[1]))
    rows=[]
    for p in graph["nodes"]:
        direct=p["ref"][1:] in wanted
        names=[p["name"],*p["aliases"]]
        found=bool(question and any(n in question or question in n for n in names if n))
        if p["distinct"] and not direct and not detail:continue
        row=dict(称呼=p["name"],往来天数=p["days"],双向天数=p["mutual"],最近=p["timeline"][0]["day"],
                 自己的印象=p["impression"] or p["level"])
        if direct or (found and not p["distinct"]):
            # Use only the selected person's precomputed facts, never raw dialogue or other correspondents.
            row["最早可查"]=p["first"]
            if p["met"]:row["当面交流天数"]=p["met"]
            if p["crew"]:row["正式同行天数"]=p["crew"]
            if p["aliases"]:row["曾用称呼"]=p["aliases"][:3]
            if p.get("recent_shared"):row["共同经历"]=p["recent_shared"]
        if detail:
            row.update(好感参考=p["score"],结伴天数=p["crew"],同名或缺名=p["distinct"])
            if direct or found:row["命中"]=True
        rows.append((direct,found,p["last"],row))
    return [p[-1] for p in sorted(rows,key=lambda r:r[:3],reverse=True)]


def remember(db,ctx,peer,name,at,own,channel):
    """In the existing verified native transaction, keep a minute, never the words."""
    if (not ctx.get("binding") or ctx.get("epoch") is None or channel not in CHANNELS
            or not re.fullmatch(r"\d{1,12}",str(peer)) or not ctx["cutoff"]<=at<=ctx["now"]+60):
        return
    db.execute("INSERT OR IGNORE INTO peer_activity VALUES(?,?,?,?,?,?)",
               (ctx["scope"],str(peer),label(name),int(at//60)*60,int(own),channel))


def attributed(path,scope,actor,origin,cutoff,now):
    if not path.is_file() or path.resolve()!=path:return []
    with closing(_connect_db(path.as_uri()+"?mode=ro",uri=True,timeout=.35)) as db:
        db.execute("PRAGMA query_only=ON")
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "scopes" not in tables or not db.execute(
                "SELECT 1 FROM scopes WHERE scope=? AND actor=? AND origin=?",(scope,actor,origin)).fetchone():return []
        rows=[]
        for table in ("meeting_lines","peer_recent","peer_activity"):
            if table not in tables:continue
            rows.extend(db.execute("SELECT peer,name,at,own,channel FROM "+table+
                       " WHERE scope=? AND at>=? AND at<=?",(scope,cutoff,now+60)))
        return rows


def level(score):
    return next(s for floor,s in ((80,"珍视"),(70,"亲近"),(62,"熟悉"),(55,"渐熟"),
                                (50,"初识"),(35,"有些距离"),(0,"疏远")) if score>=floor)


def score_parts(days,mutual,crew,feeling):
    # Repeated lines in one chat cannot multiply the score. Diminishing
    # returns stop mere longevity from implying a deep emotional bond.
    return [round(14*(1-math.exp(-days/7))),round(12*(1-math.exp(-mutual/5))),
            round(6*(1-math.exp(-crew/3))),feeling]


def summarize(ref,names,events,restored=(),added=()):
    by_day=defaultdict(list)
    for stamp,direction,channel,note in sorted(events):
        day=datetime.fromtimestamp(stamp,BEIJING).date().isoformat()
        by_day[day].append((stamp,direction,channel,note))
    aliases=list(dict.fromkeys(n for _,n in sorted(names,reverse=True) if n))
    timeline=[]
    score=50
    mutual=crew=feeling=sent=received=met=0
    latest=""
    earliest=""
    counts=Counter((datetime.fromtimestamp(t,BEIJING).date().isoformat(),k)
                   for k,values in (('restored',restored),('added',added)) for t,*_ in values)
    shared={}
    for days,(day,items) in enumerate(sorted(by_day.items()),1):
        # Count a conversation minute once even when both the city and
        # journal have a receipt or several bubbles arrived together.
        sent_at={int(t//60) for t,k,_,_ in items if k=="out"}
        received_at={int(t//60) for t,k,_,_ in items if k=="in"}
        kinds={k for _,k,_,_ in items}
        channels=sorted({c for _,_,c,_ in items if c in CHANNELS})
        speaker=archive.first_speaker(sent_at,received_at)
        if not earliest:earliest=speaker
        for kind,description in (("crew","一起同行"),("gift","送出礼物"),("invite","发出邀请")):
            if kind in kinds:shared[description]=day
        mutual+=int(bool(sent_at and received_at))
        crew+=int("crew" in kinds)
        met+=int("当面" in channels)
        sent+=len(sent_at)
        received+=len(received_at)
        # The day's most recent considered impression replaces the earlier
        # one. A conversation, ignored invite or absence implies no judgment.
        impressions=[(c,n) for _,k,c,n in items if k=="felt" and c in MOODS]
        mood,note=impressions[-1] if impressions else ("","")
        if mood:
            feeling+=MOODS[mood]
            latest=mood
        parts=score_parts(days,mutual,crew,feeling)
        before=score
        score=max(0,min(100,50+sum(parts)))
        timeline.append(dict(day=day,at=int(items[-1][0]),sent=len(sent_at),received=len(received_at),
            channels=channels,crew="crew" in kinds,invite="invite" in kinds,gift="gift" in kinds,
            feeling=mood,note=note,change=score-before,score=score,parts=parts,firstSpeaker=speaker,
            restored=counts[day,"restored"],added=counts[day,"added"]))
    return dict(ref="F"+ref,name=aliases[0] if aliases else "未署名鱼友",aliases=aliases[1:],
                first=timeline[0]["day"],last=timeline[-1]["at"],score=score,level=level(score),
                days=len(timeline),mutual=mutual,crew=crew,met=met,sent=sent,received=received,
                impression=latest,parts=parts,timeline=timeline[::-1],firstSpeaker=earliest,
                restored=len(restored),added=len(added),recent_shared=shared)


def projection(native,moments,cutoff,now,history=(),checks=None):
    events=defaultdict(set)
    names=defaultdict(set)
    evidence=defaultdict(set)
    legacy=defaultdict(set)
    checks=checks or {}
    reasons=defaultdict(set)
    recovered=defaultdict(set)
    added=defaultdict(set)
    reviewed=set()
    mapped=set()
    targets=set()
    references={}
    def lookup(number):
        if number not in references:references[number]=peer_key(number)
        return references[number]
    def sources():
        for item in native:yield (*item,0)
        yield from history
    for number,name,at,own,channel,extra in sources():
        if (not re.fullmatch(r"[0-9]{1,12}",str(number)) or channel not in CHANNELS or own not in (0,1)
                or type(at) not in (int,float) or not cutoff<=at<=now+60):continue
        ref=lookup(str(number))
        stamp=int(at//60)*60
        who=label(name)
        names[ref].add((stamp,who))
        if own:
            targets.add((ref,stamp))
            if who:evidence[(who,stamp)].add(ref)
        if extra:added[ref].add((stamp,own))
        events[ref].add((stamp,"out" if own else "in",channel,""))
    for row in moments:
        stamp=row["at"]
        name=label(row["label"])
        if not cutoff<=stamp<=now+60:continue
        minute=int(stamp//60)*60
        ref=row.get("place","")
        if not re.fullmatch("[0-9a-f]{20}",ref or ""):
            if not name:continue
            check=checks.get(archive.fingerprint(row)) if checks and row["kind"]=="peer" else None
            if check:
                number,actual,method=check
                if method=='removed':continue
                original=(name,minute)
                reviewed.add(original)
                # A review is a reference. The native event must still exist for this binding.
                if not (method in archive.MATCHED and archive.ID.fullmatch(number) and
                        cutoff<=actual<=now+60 and (lookup(number),actual) in targets):
                    legacy[name].add(minute)
                    reasons[name].add(method if method in archive.REASONS else 'missing')
                    continue
                ref=lookup(number)
                minute=stamp=actual
                if original not in mapped:
                    recovered[ref].add((actual,original))
                    mapped.add(original)
            else:
                # No unverified alias is ever promoted to a person's identity.
                ids=evidence.get((name,minute),set())
                if len(ids)!=1:
                    if row["kind"]=="peer":
                        legacy[name].add(minute)
                        reasons[name].add("ambiguous" if ids else "gap")
                    continue
                ref=next(iter(ids))
        kind=row["kind"]
        names[ref].add((stamp,name))
        if kind=="peer":
            channel=row.get("channel","")
            events[ref].add((minute,"out",channel if channel in CHANNELS else "",""))
            if row["detail"]=="发出邀请":events[ref].add((minute,"invite","",""))
        elif kind in ("peer_crew","peer_gift"):
            events[ref].add((minute,kind[5:],"",""))
        elif kind=="peer_feeling":
            mood,_,note=row["detail"].partition("·")
            if mood in MOODS:events[ref].add((stamp,"felt",mood,note))
    nodes=[summarize(ref,names[ref],entries,recovered[ref],added[ref]) for ref,entries in events.items()
           if any(flag!="felt" for _,flag,_,_ in entries)]
    nodes.sort(key=lambda x:(-x["score"],-x["last"],x["ref"]))
    duplicate=Counter(p["name"] for p in nodes)
    for p in nodes:
        p["distinct"]=duplicate[p["name"]]>1 or p["name"]=="未署名鱼友"
    def reason(name):
        return archive.REASONS[next(k for k in ('ambiguous','conflict','missing','gap','unlisted') if k in reasons[name])]
    old=[dict(name=n,count=len(times),first=min(times),last=max(times),reason=reason(n)) for n,times in legacy.items()]
    pending={(n,t)for n,times in legacy.items()for t in times}
    review=dict(checked=len(reviewed|pending),matched=len(mapped-pending),remaining=len(pending),
                added=sum(n["added"]for n in nodes),peers=sum(bool(n["added"]or n["restored"])for n in nodes))
    return dict(nodes=nodes,legacy=sorted(old,key=lambda r:-r["last"]),review=review)


def refresh(journal,actor,origin,epoch,now):
    from dafeiyu.dialogue.privacy_cache import privacy_cutoff
    state=journal.folder/"astrbot_plugin_fishworld/state.json"
    if epoch is None or not state.is_file() or state.resolve()!=state:return {}
    world=json.loads(state.read_bytes())
    binding=world.get("binding") or {}
    if (not world.get("key_hash") or binding.get("umo")!=origin or binding.get("group_id")
            or str(binding.get("sender_id"))!=actor):return {}
    scope=digest(origin,world["key_hash"],actor,epoch)
    cutoff=privacy_cutoff(journal.db.parent/"learning.db",origin)
    path=journal.db.parent/"private_handover.db"
    native=attributed(path,scope,actor,origin,cutoff,now)
    history,checks=archive.load(path,scope,actor,origin,cutoff,now)
    with journal.opened() as db:
        moments=archive.scoped_moments(db,scope,origin,cutoff,now)
        graph=projection(native,moments,cutoff,now,history,checks)
        if journal.epoch()!=epoch:return {}
        body=json.dumps(graph,ensure_ascii=False,separators=(",",":"))
        db.execute("INSERT INTO friend_view VALUES(?,?,?,?,?) ON CONFLICT(origin) DO UPDATE SET "
                   "scope=excluded.scope, epoch=excluded.epoch, updated=excluded.updated,payload=excluded.payload "
                   "WHERE scope!=excluded.scope OR epoch!=excluded.epoch OR payload!=excluded.payload",
                   (origin,scope,epoch,now,body))
        return graph
