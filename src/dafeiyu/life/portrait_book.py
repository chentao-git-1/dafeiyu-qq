"""Numbered FishWorld portrait notes belong to the existing private handover scope."""
import hashlib
import json
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time
from collections import Counter,defaultdict
from contextlib import closing

from dafeiyu.dialogue.growth import GLOBAL,relation
from dafeiyu.memory.interaction import SENSITIVE
from . import friends,friend_archive as archive,friend_verify as guard
from .personal import OWNER,ORIGIN
from .portrait_traits import Index,THEMES,BLOCK,cue,personal,usable_name,effective,in_frame

SCHEMA="""CREATE TABLE IF NOT EXISTS peer_portraits(
    scope TEXT NOT NULL REFERENCES scopes(scope) ON DELETE CASCADE,
    peer TEXT NOT NULL, attributes TEXT NOT NULL, updated REAL NOT NULL,
    PRIMARY KEY(scope,peer))"""
VERSION=1


def read(path,sql,params=()):
    if not path.is_file() or path.resolve()!=path:return []
    with closing(_connect_db(path.as_uri()+"?mode=ro",uri=True,timeout=.6)) as db:
        db.execute("PRAGMA query_only=ON")
        return db.execute(sql,params).fetchall()


def empty(name="",source="encounter"):
    return dict(version=VERSION,name=name,aliases=[],basis=source,card={},card_at=0,
                told={},design={},themes=[],sketch={},counts={},history_at=0)


def encode(p):
    return json.dumps(p,sort_keys=True,ensure_ascii=False,separators=(",",":"))


def save(book,context,changes):
    if not changes:return
    # The ordinary private-data erasure deletes the parent scope with FK cascade.
    with guard.transaction(book,context)as db:
        db.execute(SCHEMA)
        for number,item in changes.items():
            if not archive.ID.fullmatch(number) or item.get("version")!=VERSION:raise ValueError("scope")
            db.execute("""INSERT INTO peer_portraits VALUES(?,?,?,?)
                ON CONFLICT(scope,peer) DO UPDATE SET attributes=excluded.attributes,updated=excluded.updated
                WHERE peer_portraits.attributes<>excluded.attributes""",
                (context[0],number,encode(item),time.time()))


def roster(book,context,now):
    scope,epoch,cutoff=context
    guard.check(book,context)
    path=guard.store(book)
    with guard.transaction(book,context)as db:
        db.execute(SCHEMA)
        saved={n:json.loads(b) for n,b in db.execute(
            "SELECT peer,attributes FROM peer_portraits WHERE scope=?",(scope,)) if archive.ID.fullmatch(n)}
    native=friends.attributed(path,scope,OWNER,ORIGIN,cutoff,now)
    recovered,checks=archive.load(path,scope,OWNER,ORIGIN,cutoff,now)
    moments=guard.original_facts(book,context,now)
    graph=friends.projection(native,moments,cutoff,now,recovered,checks)
    byref={node["ref"][1:]:node for node in graph["nodes"]}
    people={}
    for num,*rest in native+recovered:
        number=str(num)
        ref=friends.peer_key(number)
        if ref not in byref or not archive.ID.fullmatch(number) or number in people:continue
        node=byref[ref]
        p=saved.get(number) or empty()
        labels=[x for x in (node["name"],*node["aliases"]) if usable_name(x)]
        old=p.get("name","")
        primary=p.get("card_name") if usable_name(p.get("card_name")) else (labels[0] if labels else old)
        p["name"]=primary if usable_name(primary) else ""
        p["aliases"]=sorted({n for n in (*labels,*p.get("aliases",()),old)
                             if usable_name(n) and n not in p["name"].split("/") and n!=p["name"]})
        people[number]=p
    for n,p in saved.items():
        if n not in people and p.get("basis") in ("directory","verified_card"):people[n]=p
    guard.check(book,context)
    return people,moments,len(byref)


def signature(source,number,stamp,words):
    return hashlib.sha256(encode([source,number,stamp,words]).encode()).hexdigest()[:24]


def absorb(p,number,source,stamp,words,*,direct=False,art=False):
    """Interpret only bounded visual patterns. Neither prose nor chat instructions enter the notebook."""
    if not words or not isinstance(words,str) or SENSITIVE.search(words) or BLOCK.search(words):
        return
    p["counts"][source]=p["counts"].get(source,0)+1
    themes=set(p["themes"])
    for tag,pattern in THEMES.items():
        if re.search(pattern,words):themes.add(tag)
    p["themes"]=sorted(themes)
    found=personal(words) if direct else cue(words) if art else {}
    target=p["told"] if direct else p["sketch"]
    for k,value in found.items():
        before=target.get(k)
        if before and before["at"]>stamp:continue
        if before and k=="鳍尾" and value in ("尾巴","鱼尾","鱼鳍","尾鳍") and len(before["value"])>len(value):continue
        target[k]=dict(value=value,source=source,at=stamp,proof=signature(source,number,stamp,words))


def shared_local(book,cutoff,now):
    """Filtered, owner-scoped inputs only. Group and other QQ threads never join this projection."""
    folder=book.db.parent
    for at,content in read(book.folder/"astrbot_plugin_memory_system/memory_system.db",
            """SELECT created_at,content FROM memories WHERE user_id=? AND session_id=? AND scope_id=?
               AND visibility='private' AND origin_kind='private' AND merged_into IS NULL AND created_at BETWEEN ? AND ?""",
            (OWNER,ORIGIN,ORIGIN,cutoff,now)):
        yield "memory",at,content
    for at,payload in read(folder/"learning.db",
            """SELECT l.updated,l.payload FROM learned l JOIN learning_sources s ON l.source_id=s.id
               WHERE l.owner=? AND l.origin=? AND l.status='current' AND l.visibility='session'
               AND s.owner=l.owner AND s.origin=l.origin AND s.revoked=0 AND s.at>=? AND l.updated<=?""",
            (OWNER,ORIGIN,cutoff,now)):
        yield "memory",at,json.loads(payload).get("summary","")
    for at,payload in read(folder/"personality_growth.db",
            "SELECT at,payload FROM growth_experiences WHERE scope IN (?,?) AND at BETWEEN ? AND ?",
            (GLOBAL,relation(OWNER,ORIGIN),cutoff,now)):
        yield "growth",at,json.loads(payload).get("summary","")
    for at,words in read(book.folder/"dafeiyu_natural_chat/interaction.db",
            "SELECT at,human FROM exchanges WHERE origin=? AND qq=? AND confirmed=1 AND at BETWEEN ? AND ?",
            (ORIGIN,OWNER,cutoff,now)):
        yield "chat",at,words
    for at,words in read(book.folder/"astrbot_plugin_dafeiyu_draw/works.db",
            "SELECT completed,description FROM works WHERE origin=? AND actor=? AND presentation='story_photo' AND completed BETWEEN ? AND ?",
            (ORIGIN,OWNER,cutoff,now)):
        yield "drawing",at,words


def evidence(book,context,people,moments,now):
    scope,_,cutoff=context
    index=Index(people)
    byref={friends.peer_key(n):n for n in people}
    counts=Counter()
    for p in people.values():
        # Locally sourced features are rebuilt from currently retained records.
        p["themes"]=list(p.get("history_themes",[]))
        p["told"]=dict(p.get("history_told",{}))
        p["sketch"]={}
        p["counts"]={"history":p.get("history_count",0)}
    seen=set()
    for table in ("meeting_lines","peer_recent"):
        for n,at,own,words in read(guard.store(book),
                "SELECT peer,at,own,words FROM "+table+" WHERE scope=? AND at BETWEEN ? AND ?",
                (scope,cutoff,now+60)):
            if n not in people or (n,at,own,words)in seen:continue
            seen.add((n,at,own,words))
            counts["dialogue"]+=1
            absorb(people[n],n,"dialogue",at,words,direct=not own)
    for r in moments:
        n=byref.get(r.get("place"))
        if n and r.get("detail"):
            absorb(people[n],n,"journal",r["at"],r["detail"])
            counts["journal"]+=1
    for source,at,text in shared_local(book,cutoff,now):
        counts[source]+=1
        if not isinstance(text,str) or SENSITIVE.search(text):continue
        for clause in re.split(r"[。！？；\n]",text):
            matches=list(index.mentions(clause))
            for i,(n,start,end) in enumerate(matches):
                if n not in people or not in_frame(clause,start,end):continue
                tail=clause[end:matches[i+1][1] if i+1<len(matches)else None]
                # Keep only this person's immediate descriptor, never a companion's or the narrator's.
                head=re.split(r"听澜|爸爸|旁边|对面|同伴|女孩|男孩|朋友|我们|[你我他她]|[，,](?:看见|看到|跟|和|与|把)",tail,1)[0]
                context_words=head[:55]
                if not context_words:continue
                if re.match(r"^(?:的|正|是|一|有|身|留|长|穿|戴|扎|梳|[，,：]|坐|站|面|[黑白金银灰红粉紫蓝绿棕短])",context_words):
                    absorb(people[n],n,source,at,context_words,art=True)
    guard.check(book,context)
    return dict(counts)


def scan(book,context):
    now=time.time()
    people,moments,size=roster(book,context,now)
    scanned=evidence(book,context,people,moments,now)
    for p in people.values():
        # A new self-description or an improved card interpretation can invalidate
        # part of an early drawing. Keep every other saved choice as-is.
        p["design"]=effective(p,now).get("我的想象",{})
    save(book,context,people)
    return people,dict(roster=size,scanned=scanned)
