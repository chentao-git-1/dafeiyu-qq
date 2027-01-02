"""Scoped, local continuity for private photos, confirmed plans and quoted history."""
import asyncio
from dafeiyu.dialogue.free_expression import fact
import copy
import hashlib
import json
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time

from astrbot.api import logger
from dafeiyu.memory.interaction import SENSITIVE, privacy_time
from dafeiyu.life.friends import ACTIVITY, peer_key
from dafeiyu.life.personal import SAY_RECEIPT, peer_clock, peer_recipient
from . import dinner_guests, meeting_memory as meetings, old_quotes, peer_dialogue, peer_followup, peer_history, peer_turns, photo_threads as photos
from .meeting_terms import Places
from .world_activity import add_packet
from .world_observation import SHANGHAI, binding_scope


KEY="dafeiyu_private_handover"
DUE="dafeiyu_confirmed_meetings"
FILE="plugin_data/dafeiyu_dialogue/private_handover.db"
SCHEMA = """
CREATE TABLE IF NOT EXISTS scopes(scope TEXT PRIMARY KEY,actor TEXT NOT NULL,origin TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS photos(scope TEXT REFERENCES scopes ON DELETE CASCADE,id TEXT,kind TEXT,request TEXT,
 created REAL,touched REAL,closed INTEGER, PRIMARY KEY(scope,id));
CREATE TABLE IF NOT EXISTS contacts(scope TEXT,job TEXT,peer TEXT,name TEXT,asked REAL,question TEXT,
 answered REAL DEFAULT 0,verdict TEXT DEFAULT '',answer TEXT DEFAULT '',PRIMARY KEY(scope,job,peer),
 FOREIGN KEY(scope,job) REFERENCES photos(scope,id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS imported_works(scope TEXT,job TEXT,operation TEXT,work_id TEXT,
 PRIMARY KEY(scope,job,operation), UNIQUE(scope,work_id),
 FOREIGN KEY(scope,job) REFERENCES photos(scope,id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS meeting_lines(id INTEGER PRIMARY KEY,scope TEXT REFERENCES scopes ON DELETE CASCADE,
 peer TEXT,name TEXT,at REAL,own INTEGER,words TEXT,channel TEXT,place TEXT,UNIQUE(scope,peer,at,own,words));
CREATE INDEX IF NOT EXISTS ordered_meetings ON meeting_lines(scope,peer,at);
CREATE TABLE IF NOT EXISTS reminders(scope TEXT REFERENCES scopes ON DELETE CASCADE,meeting TEXT,stage TEXT,
 PRIMARY KEY(scope,meeting,stage));
"""
PRIVATE_QUERY=re.compile(r"别(?:再)?记|不要(?:保存|记住)|不用记|忘掉|忘记.{0,5}(?:聊天|记录|这件事)|删除.{0,7}(?:资料|记录)")
SAY_CLOCK=re.compile(r"^—— 现在 (\d\d:\d\d) · 在([^·\n]{1,45})",re.M)


@contextmanager
def connection(root, ctx):
    path=root/FILE
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(_connect_db(str(path),timeout=2)) as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reminders'").fetchone():
            db.executescript(SCHEMA)
            path.chmod(0o600)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if "native_order" not in {r[1] for r in db.execute("PRAGMA table_info(meeting_lines)")}:
                db.execute("ALTER TABLE meeting_lines ADD COLUMN native_order INTEGER")
            db.execute("CREATE TABLE IF NOT EXISTS peer_recent(id INTEGER PRIMARY KEY,scope TEXT REFERENCES scopes ON DELETE CASCADE,"
                       "peer TEXT,name TEXT,at REAL,own INTEGER,words TEXT,channel TEXT,place TEXT,native_order INTEGER,"
                       "UNIQUE(scope,peer,at,own,words))")
            db.execute(peer_dialogue.SCHEMA)
            db.execute(peer_followup.SCHEMA)
            db.execute(ACTIVITY)
            db.execute("CREATE TABLE IF NOT EXISTS meeting_map(id INTEGER PRIMARY KEY,places TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS meeting_visits(scope TEXT REFERENCES scopes ON DELETE CASCADE,"
                       "agreement INTEGER REFERENCES meeting_lines(id) ON DELETE CASCADE, opened REAL, until REAL,"
                       "PRIMARY KEY(scope,agreement))")
            db.execute("CREATE TABLE IF NOT EXISTS meeting_sample(scope TEXT PRIMARY KEY REFERENCES scopes ON DELETE CASCADE,"
                       "peer TEXT,name TEXT,at REAL,words TEXT,sender_state TEXT,basis TEXT,route TEXT)")
            db.execute("INSERT OR IGNORE INTO scopes VALUES(?,?,?)",(ctx["scope"],ctx["actor"],ctx["origin"]))
            yield db


def cutoff(root,origin):
    return privacy_time(root/"plugin_data/dafeiyu_natural_chat/interaction.db",origin)


def valid(plugin,event,ctx):
    return bool(ctx and not event.get_extra("dafeiyu_semantic_forgetting") and
                binding_scope(plugin.context,event)==ctx["binding"] and
                event.get_extra("dafeiyu_context_epoch")==ctx["epoch"])


def receipt_scope(plugin,event):
    """Reuse the authenticated binding and cutoff without opening another store."""
    ctx=event.get_extra(KEY)
    if not ctx or ctx["epoch"] is None or not valid(plugin,event,ctx):return None
    actor=str(event.get_sender_id())
    if (ctx["actor"]!=actor or ctx["origin"]!=event.unified_msg_origin
            or ctx["scope"]!=photos.digest(*ctx["binding"],actor,ctx["epoch"])):return None
    return ctx["scope"],ctx["cutoff"]


def work(root,ctx,fn,create=True):
    if not create and not (root/FILE).is_file():return None
    with connection(root,ctx) as db:
        # Check inside the transaction, including when an older drawing finishes after forget.
        if cutoff(root,ctx["origin"])>ctx["cutoff"]:return None
        return fn(db)


async def local(plugin,event,ctx,fn,create=True):
    if not valid(plugin,event,ctx):return None
    try:out=await asyncio.to_thread(work,plugin.root,ctx,fn,create)
    except (sqlite3.Error,OSError) as exc:
        logger.warning("[private-memory] local history unavailable (%s)",type(exc).__name__)
        return None
    return out if valid(plugin,event,ctx) else None


def signals(event):
    peers={}
    for s in (event.get_extra("fishworld_peer_notifications") or [])[:50]:
        if not isinstance(s,dict) or s.get("kind") not in ("talk","message","note"):continue
        peer=peer_history.PEER.fullmatch(str(s.get("from","")))
        if peer and s.get("id"):peers.setdefault(peer[2],(peer[1],[]))[1].append(str(s["id"]))
    return peers


def prior_exchange(plugin,ctx):
    rows=old_quotes.private_rows(plugin.root,ctx["actor"],ctx["origin"],ctx["now"],ctx["cutoff"])
    return next((r for r in rows if str(r["message_id"]) != ctx["mid"] and ctx["now"]-r["at"]<=2*3600), None)


def recent_meeting_turns(plugin,ctx):
    now=ctx["now"]
    start=max(ctx["cutoff"],now-1800,datetime.fromtimestamp(now,SHANGHAI).replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
    rows=old_quotes.private_rows(plugin.root,ctx["actor"],ctx["origin"],now,start)
    return [r["human"] for r in rows if str(r["message_id"])!=ctx["mid"]][:2]


async def begin(plugin,event,source):
    if (event.get_extra(KEY) or not isinstance(getattr(plugin,"root",None),Path) or
            any(event.get_extra(k) for k in ("cron_job","cron_payload","fishworld_manual_test","dafeiyu_semantic_forgetting"))):return
    binding=binding_scope(plugin.context,event)
    if not binding:return
    auto=bool(event.get_extra("fishworld_wake_id"))
    human=str(source.get("text") or "").strip()
    if not auto and (len(human)>1500 or not human or SENSITIVE.search(human) or PRIVATE_QUERY.search(human)):return
    epoch=event.get_extra("dafeiyu_context_epoch")
    actor=str(event.get_sender_id())
    msg=getattr(event,"message_obj",None)
    mid=str(event.get_extra("fishworld_wake_id") or getattr(msg,"message_id","") or (getattr(msg,"raw_message",{}) or {}).get("message_id",""))
    if not mid:return
    now=time.time()
    ctx=dict(binding=binding,scope=photos.digest(*binding,actor,epoch),epoch=epoch,actor=actor,origin=binding[0],
             now=now,mid=mid,auto=auto,human="" if auto else human,previous=str(source.get("previous_text") or "")[:180],
             cutoff=await asyncio.to_thread(cutoff,plugin.root,binding[0]),peer_names=[],op=mid)
    if not valid(plugin,event,ctx):return
    event.set_extra(KEY,ctx)
    from . import friend_recovery
    friend_recovery.observe(plugin,ctx,tool="world_now",
        text=event.get_extra("dafeiyu_prefetched_world_now")or"")
    if auto:
        await observe_mail(plugin,event,ctx,wake=True)
        wanted=signals(event)
        if wanted:
            friend_recovery.observe(plugin,ctx,notices=(n+"#"+peer for peer,(n,_) in wanted.items()))
            def pending(db):
                photos.background_job(db,ctx,list(wanted))
                if ctx.get("job"):
                    asked={r[0] for r in db.execute("SELECT peer FROM contacts WHERE scope=? AND job=?",(ctx["scope"],ctx["job"]))}
                    relevant=[p for p in wanted if p in asked]
                    ctx["peer_names"]=[wanted[p][0] for p in relevant]
                    ctx["op"]=":".join(sorted(s for p in relevant for s in wanted[p][1]))
            await local(plugin,event,ctx,pending,False)
        return
    if len(human)<=30 and not meetings.CHECK.search(human) and not photos.PHOTO.search(human):
        labels=tuple((plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls.store.data.get("talk_at") or {}).keys())
        if meetings.RECHECK.fullmatch(human) or peer_history.name_matches(human,labels):
            try:recent=await asyncio.to_thread(recent_meeting_turns,plugin,ctx)
            except (OSError,sqlite3.Error):recent=[]
            if not valid(plugin,event,ctx):return
            follow=meetings.continuation(human,ctx["previous"],labels,recent)
            if follow:
                ctx["meeting_query"]=follow
                return
    if meetings.SCHEDULE.fullmatch(human):return
    if not (photos.PHOTO.search(human) or photos.FOLLOW.search(human) or photos.PROGRESS.search(human)
            or photos.GENERIC.fullmatch(human) or photos.ACK.fullmatch(human) or photos.END_JOB.search(human) or old_quotes.intent(human)=="quotes"):return
    registered=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls.store.data
    ctx["known_names"]=[label.partition("#")[0] for label in (registered.get("talk_at") or {}) if "#" in label]
    if (not ctx["previous"] or "鱼的世界后台唤醒" in ctx["previous"]
            or photos.GENERIC.fullmatch(human) or photos.ASK_ONLY.fullmatch(human)):
        try:
            previous = await asyncio.to_thread(prior_exchange, plugin, ctx)
        except (OSError, sqlite3.Error):
            previous = None
        if previous and valid(plugin, event, ctx):
            ctx["previous"] = previous["human"]
            ctx["previous_reply"] = previous["reply"][:380]
    previous = ctx["previous"] + " " + ctx.get("previous_reply", "")
    if photos.progress_query(human, previous):
        ctx["photo_query"]=True
    await local(plugin,event,ctx,lambda db:photos.request_turn(db,ctx,human,previous,mid,now),photos.new_request(human))


def lines_from(raw, peer, name, ctx, *, history):
    today=datetime.fromtimestamp(ctx["now"],SHANGHAI).date()
    if history:
        rows,_=peer_history.read_page(raw,peer,today)
        return [(peer,name,line) for line in rows]
    out=[]
    header=""
    for line in raw.splitlines():
        if line.startswith("> "):
            if header:
                author=header.partition("（")[0]
                ident=peer_history.PEER.fullmatch(author)
                if ident:
                    rows,_=peer_history.read_page(header+"\n"+line,ident[2],today)
                    out.extend((ident[2],ident[1],r) for r in rows)
            continue
        header=re.sub(r"，[0-9:]{5,8} 已经看到过一次(?=）)","",line.strip())
        if not peer_history.HEADER.fullmatch(header):header=""
    return out


async def save_lines(plugin,event,ctx,entries):
    parsed=[]
    for peer,name,line in entries:
        at=datetime.fromisoformat(str(line.day)+"T"+line.clock).replace(tzinfo=SHANGHAI).timestamp()
        if at<ctx["cutoff"] or at>ctx["now"]+60 or SENSITIVE.search(line.text):continue
        parsed.append((peer,name,at,line.own,line.text,line.channel,line.place))
    if not parsed:return
    def save(db):
        fresh=[]
        for peer,name,at,own,words,channel,loc in parsed:
            new=meetings.put(db,ctx,peer,name,at,own,words,channel,loc)
            if new and not own and ctx["now"]-90<=at<=ctx["now"]+1:fresh.append(peer)
            if not own:photos.response(db,ctx,peer,words,at)
        return fresh
    return await local(plugin,event,ctx,save)


async def observe_mail(plugin,event,ctx,*,wake=False):
    """Use the native inbox already visible to this wake. Never parse the user's prompt."""
    if not ctx["auto"] or ctx.get("epoch") is None or not valid(plugin,event,ctx) or event.get_extra("fishworld_manual_wake"):return
    if wake:
        snap=event.get_extra("fishworld_heartbeat_snapshot") or {}
        inputs=event.get_extra("fishworld_heartbeat_input")
        if (tuple(snap.get("scope") or ())!=ctx["binding"] or snap.get("wake_id")!=event.get_extra("fishworld_wake_id")
                or not isinstance(inputs,(tuple,list)) or not inputs):return
        pending=inputs[0]
    else:
        visible=event.get_extra("fishworld_visible_tool_mail")
        if not visible:return
        fish=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
        state=fish.store.data
        record=state.get("heartbeat") or {}
        if (not isinstance(visible,tuple) or len(visible)!=3 or visible[0] is not state.get("binding")
                or visible[1]!=state.get("key_hash") or tuple(record.get("scope") or ())!=ctx["binding"]):return
        pending=[m for m in record.get("inbox",()) if m.get("tool_mail") in visible[2]]
    if not isinstance(pending,(list,tuple)):return
    entries=[]
    seen=ctx.setdefault("observed_mail",set())
    for item in pending:
        if not isinstance(item,dict):continue
        text=item.get("text")
        at=item.get("at")
        if (not isinstance(text,str) or not text or type(at) not in (float,int)
                or not ctx["cutoff"]<=at<=time.time()+1):continue
        marker=hashlib.sha256(text.encode()).digest()
        if marker in seen:continue
        header=peer_history.HEADER.fullmatch(text.partition("\n")[0].strip())
        if not header or header[1]=="你" or not re.fullmatch(r"\d{4}-\d\d-\d\d",header[3]):continue
        if any(not line.startswith("> ") for line in text.splitlines()[1:]):continue
        seen.add(marker)
        entries.extend(lines_from(text,"","",ctx,history=False))
    if not entries:return
    # A long action can cross a city minute while the event is still active.
    current=dict(ctx,now=time.time())
    fresh=await save_lines(plugin,event,current,entries)
    if fresh:ctx["mail_peers"]=list(dict.fromkeys([*ctx.get("mail_peers",()),*fresh]))


async def history(plugin,event,peer,name,raw):
    ctx=event.get_extra(KEY)
    if ctx and raw and re.fullmatch(r"\d{1,12}",str(peer)):
        await save_lines(plugin,event,ctx,lines_from(raw,peer,name,ctx,history=True))


def reconcile_archive(db,ctx,rows):
    """Replay complete dated native conversations in source order inside the caller's transaction."""
    positions={}
    for row in rows:
        peer=row["peer"];at=row["at"];words=row["words"]
        if (not re.fullmatch(r"\d{1,12}",peer) or not isinstance(words,str)
                or row["channel"] not in ("当面","消息","留言") or type(row["own"]) is not bool
                or type(at) not in (int,float) or at>ctx["now"]+1 or not 0<len(words)<=750):
            raise ValueError("Invalid native conversation entry")
        prev,ordinal=positions.get(peer,(0,-1))
        if at<prev:raise ValueError("Conversation is not in source order")
        ordinal=ordinal+1 if at==prev else 0
        positions[peer]=(at,ordinal)
        if at<ctx["cutoff"] or SENSITIVE.search(words):continue
        meetings.put(db,ctx,peer,row["name"],at,row["own"],words,row["channel"],row["place"],order=ordinal)
    meetings.use_places(db,ctx,write=True)
    return meetings.all_items(db,ctx)


async def recent_escort_quote(plugin, event, tools, recipient):
    """Read one recent page for a single fish, only when the owner asks about the escort."""
    from .world_outing import read_world
    ctx = event.get_extra(KEY)
    if not valid(plugin, event, ctx) or ctx["auto"]:
        return None
    _, _, peer = recipient.rpartition("#")
    if not re.fullmatch(r"\d{1,12}", peer):
        return None
    raw = await read_world(dict(context=plugin.context, event=event, tools=tools, scope=ctx["binding"]),
                           "world_history", {"fish": "#" + peer, "limit": 12})
    now = time.time()
    if not raw or not valid(plugin, event, ctx):
        return None
    try:
        erased = await asyncio.to_thread(cutoff, plugin.root, ctx["origin"])
    except (OSError, sqlite3.Error):
        return None
    if erased > ctx["cutoff"] or not valid(plugin, event, ctx):
        return None
    rows, _ = peer_history.read_page(raw, peer, datetime.fromtimestamp(now, SHANGHAI).date())
    latest = None
    for row in peer_history.ordered(rows):
        stamp = datetime.fromisoformat(f"{row.day}T{row.clock}").replace(tzinfo=SHANGHAI).timestamp()
        if not max(erased, now - 2 * 3600) <= stamp <= now or SENSITIVE.search(row.text):
            continue
        if re.search(r"不用(?:你)?送|别送|不用陪|改天再送|我自己(?:走|回)|已经到(?:家|楼下)|到了，就这儿", row.text):
            latest = None
        if not row.own:
            continue
        for sentence in re.split(r"[。！!；;\n]", row.text):
            if re.search(r"[？?‘’“”「」\"\x60]|假如|如果|要是|明天|下次|改天|上次|昨天|再决定", sentence):
                continue
            if re.fullmatch(r"\s*(?:那|好[的呀啊]?|行)?[，, ]*(?:那)?我(?:来|会|这就|现在|顺路|陪你走一段再)?"
                            r"(?:送你(?:回|到)|陪你(?:走回|走到|回)).{1,40}", sentence):
                latest = {"对象": recipient, "时间": row.clock, "听澜当时说": sentence.strip()}
    return latest


async def observe(plugin,event,tool,args,raw):
    ctx=event.get_extra(KEY)
    if not ctx or getattr(tool,"mcp_server_name",None)!="fish-world" or not isinstance(raw,str) or not raw:return
    args=args if isinstance(args,dict) else {}
    if tool.name!="world_now":await observe_mail(plugin,event,ctx)
    if (tool.name=="world_go" and ctx["auto"] and ctx["epoch"] is not None
            and not event.get_extra("fishworld_manual_wake") and not event.get_extra("fishworld_manual_test")):
        at=peer_followup.immediate_home(args,raw,time.time())
        if at is not None:
            await local(plugin,event,ctx,lambda db:peer_followup.record_home(db,ctx,at),False)
    if tool.name=="world_profile" and args.get("fish"):
        from . import portraits
        portraits.observe(plugin,event,args,raw)
    if tool.name in ("world_now","world_history","world_friends","world_say"):
        from . import friend_recovery
        friend_recovery.observe(plugin,ctx,tool=tool.name,args=args,text=raw)
    if tool.name=="world_now":
        if ctx["auto"]:
            from .companion_scene import parse_scene
            ctx["mood_scene"]=parse_scene(raw,time.time())
        fresh=await save_lines(plugin,event,ctx,lines_from(raw,"","",ctx,history=False))
        if ctx["auto"] and fresh:
            # A direct line in a fresh overview may precede its notification.
            # History pages and "seen before" headers never open their own turn.
            direct={m[1].rpartition("#")[2] for line in raw.splitlines()
                    if "已经看到过一次" not in line and (m:=peer_history.HEADER.fullmatch(line.strip()))}
            ctx["overview_peers"]=list(dict.fromkeys(p for p in fresh if p in direct))
    elif tool.name in ("world_say","world_history") and not args.get("with"):
        target=str(args.get("fish") or "")
        ident=re.fullmatch(r"([^#\s]{0,20})#([0-9]{1,12})",target)
        if not ident:return
        name,peer=ident.groups()
        if tool.name=="world_say":
            confirmed=peer_recipient(args,raw.partition("\n")[0].strip())
            if not confirmed or confirmed[1]!=peer:return
            name=confirmed[0]
        if not name:
            native=next((m[1] for ln in raw.splitlines() if (m:=peer_history.PEER.fullmatch(ln.partition("（")[0])) and m[2]==peer),"")
            if not native:native=(signals(event).get(peer) or ("",))[0]
            if not native:
                state=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls.store.data
                native=next((m[1] for label in state.get("talk_at",{}) if (m:=peer_history.PEER.fullmatch(label)) and m[2]==peer),"")
            name=native or "#"+peer
        if tool.name=="world_history":
            await history(plugin,event,peer,name,raw)
        else:
            words=args.get("text")
            if not isinstance(words,str) or not words.strip() or SENSITIVE.search(words):return
            clock=SAY_CLOCK.match(raw.rstrip().rpartition("\n")[2])
            observation=ctx.pop("observed_say",None)
            now=observation[2] if observation and observation[:2]==(id(args),id(raw)) else time.time()
            at=int(peer_clock(raw,now)[0]//60)*60
            channel="当面" if raw.startswith("已说出") else "留言" if "留言" in raw.splitlines()[0] else "消息"
            location=clock[2].strip() if clock and channel=="当面" else ""
            def sent(db):
                photos.asked(db,ctx,peer,name,words,at)
                meetings.put(db,ctx,peer,name,at,True,words,channel,location)
                mark=event.get_extra("dafeiyu_peer_trip_receipts",{}).get((peer,hashlib.sha256(words.strip().encode()).hexdigest()))
                if mark and ctx["auto"]:
                    from .meeting_eta import assessment
                    footer=next((line for line in reversed(raw.splitlines()) if line.startswith("—— 现在 ")),"")
                    db.execute("INSERT OR IGNORE INTO meeting_sample VALUES(?,?,?,?,?,?,?,?)",
                               (ctx["scope"],peer,name,at,words,footer[:360],mark[0],json.dumps(assessment(words,footer,mark[0],mark[1],now),ensure_ascii=False)))
                    agreement=ctx.get("onsite_agreements",{}).get(peer)
                    if agreement is not None:
                        db.execute("DELETE FROM meeting_visits WHERE scope=? AND agreement=?",(ctx["scope"],agreement))
            await local(plugin,event,ctx,sent)


def photo_packet(root,ctx,db=None):
    if ctx.get("choices"):return {"可能的话题":ctx["choices"]}
    job=ctx.get("job")
    if job and db is not None:
        row=db.execute("SELECT request FROM photos WHERE scope=? AND id=? AND closed=0",(ctx["scope"],job)).fetchone()
        if row:
            contacts=db.execute("SELECT name,verdict FROM contacts WHERE scope=? AND job=? ORDER BY asked,name",(ctx["scope"],job)).fetchall()
            contacts=sorted(contacts,key=lambda c:c["name"] not in ctx["human"])
            imported=db.execute("SELECT operation,work_id FROM imported_works WHERE scope=? AND job=?",(ctx["scope"],job)).fetchall()
            return photos.packet(row[0],photos.receipts(root,ctx,job,imported),contacts)
    other_binding=db is not None and db.execute(
        "SELECT 1 FROM scopes s JOIN photos p ON p.scope=s.scope WHERE s.actor=? AND s.origin=? AND s.scope<>? LIMIT 1",
        (ctx["actor"],ctx["origin"],ctx["scope"])).fetchone()
    found=None if other_binding else photos.legacy(root,ctx,ctx["human"],ctx["previous"])
    return found or {"待澄清":"照片回执未匹配，缺少拍摄对象或批次"}


def gift_evidence(root,ctx):
    """A scoped receipt establishes one handoff, never its contents or every promise."""
    if ctx.get("epoch") is None or not ctx.get("binding"):return
    targets={peer_key(row["鱼友"][1:]):row for row in ctx.get("social_threads",()) if row.get("涉及物品")}
    if not targets:return
    path=(root/FILE).with_name("living.db")
    try:
        if not path.is_file() or path.resolve()!=path:return
        with closing(_connect_db(path.as_uri()+"?mode=ro",uri=True,timeout=.05)) as book:
            for peer,at in book.execute(
                    "SELECT r.peer,MAX(r.at) FROM peer_receipts r JOIN moments m ON m.source=r.source "
                    "AND m.kind=r.kind AND m.place=r.peer AND m.at=r.at WHERE r.scope=? AND m.origin=? "
                    "AND r.kind='peer_gift' AND r.own=1 AND r.recorded_at BETWEEN ? AND ? "
                    "AND r.at BETWEEN ? AND ? GROUP BY r.peer",
                    (ctx["scope"],ctx["origin"],ctx["cutoff"],ctx["now"]+1,
                     max(ctx["cutoff"],ctx["now"]-3*3600),ctx["now"]+1)):
                if peer in targets:
                    stamp=datetime.fromtimestamp(at,SHANGHAI).strftime("%m-%d %H:%M")
                    targets[peer]["赠礼回执"]=stamp+" 向这位送出过礼物，具体是哪件要另核对"
    except (OSError,sqlite3.Error):
        return


def read_for_turn(root,ctx,db):
    if db is not None:meetings.use_places(db,ctx,write=True)
    if ctx["auto"]:
        ctx.pop("social_threads",None)
        ctx.pop("recent_rhythm",None)
        ctx.pop("peer_callbacks",None)
        items=meetings.all_items(db,ctx) if db is not None else []
        ctx["peer_dialogues"]=peer_turns.for_turn(db,ctx,ctx.get("speakers",()),items,
                                                  book_path=(root/FILE).with_name("living.db")) if db is not None else {}
        if db is not None:
            gift_evidence(root,ctx)
            ctx["peer_callbacks"]=peer_followup.project(db,ctx,max(ctx["cutoff"],ctx["now"]-peer_dialogue.HORIZON),
                                                       peer_dialogue.in_scene(ctx))
        peers=ctx.get("mood_peer_ids",set())
        ctx["mood_meetings"]=[item for item in items if item["peer"] in peers and item["status"]==meetings.ACTIVE
                             and (not item["due"] or item["due"]>=ctx["now"]-600)]
        return ("due",meetings.reminders(db,ctx,items)) if db is not None else ("",None)
    if ctx.get("photo_query") or ctx.get("choices"):return "photos",photo_packet(root,ctx,db)
    query=ctx.get("meeting_query",ctx["human"])
    if ctx.get("meal_question") and db is not None:
        meetings.all_items(db,ctx)
        return "",None
    if meetings.CHECK.search(query):
        if ctx.get("ambiguous_peer"):return "meeting",{"待澄清":"有两位同名鱼友，需区分具体对象"}
        meeting=meetings.select(meetings.all_items(db,ctx) if db is not None else [],query,ctx["now"])
        if meeting:return "meeting",meeting
    if mode:=old_quotes.intent(ctx["human"]):
        rows=old_quotes.private_rows(root,ctx["actor"],ctx["origin"],ctx["now"],ctx["cutoff"],verified_history=True) if mode=="quotes" else []
        return "quotes",old_quotes.recall(ctx["human"],ctx["previous"],rows,ctx["now"])
    return "",None


async def prepare(plugin,event,req,source):
    ctx=event.get_extra(KEY)
    if not ctx or not valid(plugin,event,ctx):return
    query=ctx.get("meeting_query",ctx["human"])
    ctx["hosting_dates"]=event.get_extra("fishworld_host_dates") or ()
    ctx["meal_question"]=not ctx["auto"] and bool(ctx["hosting_dates"] and dinner_guests.DINNER_QUERY.search(query))
    if not (ctx["auto"] or ctx.get("photo_query") or ctx.get("choices") or
            ctx["meal_question"] or meetings.CHECK.search(query) or old_quotes.intent(ctx["human"])):return
    if ctx["auto"]:
        from .recent_activity import genuine_signals
        ctx["speakers"]=list(dict.fromkeys([*signals(event),*ctx.get("overview_peers",()),*ctx.get("mail_peers",())]))
        due,_=event.get_extra("fishworld_plan_reminders",([],[]))
        ctx["scheduled_plans"]=[p for p in due if isinstance(p,dict) and isinstance(p.get("title"),str) and isinstance(p.get("intent"),str)]
        ctx["arrivals"]=[r for r in genuine_signals(event) if isinstance(r,dict) and r.get("kind")=="arrive"]
        ctx["mood_peer_ids"]=set(signals(event)) | {
            name.rpartition("#")[2] for name in (ctx.get("mood_scene") or {}).get("nearby",{})
        }
    memory=getattr(plugin,"world_action_memory",None)
    ctx.pop("callback_facts",None)
    if (ctx["auto"] and ctx["epoch"] is not None and not event.get_extra("fishworld_manual_wake")
            and not event.get_extra("fishworld_manual_test")
            and str(getattr(getattr(event,"message_obj",None),"message_id","")).startswith("fishworld_")):
        ctx["callback_facts"]=peer_followup.evidence(event,ctx,memory)
    catalog=getattr(memory,"public_map",None)
    if catalog and getattr(memory,"identity",())[0]==ctx["binding"]:
        if ctx["auto"] and getattr(memory,"scene",None) and memory.scene[0]==memory.revision:
            ctx["visit_scene"]=memory.scene[1]
        rows=catalog.rows
        if ctx.get("speakers") or ctx.get("scheduled_plans") or (not ctx["auto"] and meetings.CHECK.search(query)):
            fish=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
            rows=await catalog.read(getattr(fish,"session",None)) or rows
        if not valid(plugin,event,ctx):return
        entries=tuple(rows.get("places",()))
        if entries:
            saved=getattr(catalog,"meeting_places",None)
            if not saved or saved[0]!=entries:
                saved=catalog.meeting_places=(entries,Places(entries))
            ctx["places"]=saved[1]
    if not ctx["auto"] and meetings.CHECK.search(query):
        fish=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
        labels=(fish.store.data.get("talk_at") or {}).keys()
        aliases={m.groups() for label in labels if (m:=peer_history.PEER.fullmatch(label)) and m[1] in query}
        names={name for name,_ in aliases}
        explicit={n for n in names if not any(n!=other and n in other for other in names)}
        ctx["ambiguous_peer"]=not peer_history.ID.search(query) and len({i for n,i in aliases if n in explicit})>1
    def lookup():
        if cutoff(plugin.root,ctx["origin"])>ctx["cutoff"]:return None
        if not (plugin.root/FILE).is_file():return read_for_turn(plugin.root,ctx,None)
        return work(plugin.root,ctx,lambda db:read_for_turn(plugin.root,ctx,db),False)
    try:found=await asyncio.to_thread(lookup)
    except (OSError,sqlite3.Error) as exc:
        logger.warning("[private-memory] recall unavailable (%s)",type(exc).__name__)
        return
    if (ctx.get("meal_rosters") and (ctx["auto"] or ctx["meal_question"]) and found is not None
            and valid(plugin,event,ctx)):
        event.set_extra("fishworld_meal_rosters",ctx["meal_rosters"])
    if ctx["auto"] and found is not None and valid(plugin,event,ctx):
        from .mood_links import attach
        attach(plugin,event,req,ctx,signals(event))
        packet=peer_dialogue.opportunities(ctx)
        if packet:
            if memory and memory.view.fresh(time.time()):
                view=memory.view;packet["听澜此刻"]={"地点":view.place,"在做":[
                    {"活动":name,"预计结束":datetime.fromtimestamp(end,SHANGHAI).strftime("%H:%M") if end else None}
                    for name,end in view.running.items()]}
            add_packet(req,"PEER_DIALOGUE",packet)
            plugin.review_stats["peer_dialogue_turns"]+=1
            contexts=[entry.get("这段往来",{}) for entry in packet.get("往来",())]
            if any(contexts):plugin.review_stats["peer_progress_turns"]+=1
            if any("说过多次的背景" in c or "反复说过的细节" in c for c in contexts):
                plugin.review_stats["peer_repeated_context"]+=1
            if any("之前听到的城内信息" in c for c in contexts):plugin.review_stats["peer_city_leads"]+=1
            if packet.get("赴宴与转告"):
                plugin.review_stats["peer_meal_context"]+=1
                if any(m.get("转告日期有出入") for m in packet["赴宴与转告"]):
                    plugin.review_stats["peer_relay_check"]+=1
    if not found or not found[1] or not valid(plugin,event,ctx):return
    kind,packet=found
    if kind=="quotes" and (event.get_extra("dafeiyu_spoken_price") or (event.get_extra("dafeiyu_private_fact_check") or {}).get("social")):return
    if kind=="due":
        event.set_extra(DUE,packet)
    else:
        ctx.update(kind=kind,packet=packet)
        payload={kind:packet}
        if kind=="quotes":
            payload["用法"]=("先接最近几轮正在聊的事，结合对方这句话理解他要问什么。问做法就讲做法。"
                           "对方提醒说过时，先看刚才的上下文，能接上就直接接。只有原话证据能用于逐字引用，"
                           "没有依据不编细节，不把没搜到说成没发生。确实分不清时，用自己的口吻只问缺的那一点，"
                           "不要照抄字段、候选句或反复要求提供人名和话题。")
        add_packet(req,"WORLD_HANDOVER",payload)
        if kind!="quotes" and inspection(event) and getattr(req,"func_tool",None):
            from .wire_prefix import record_shadow_tools
            removed=[t for t in req.func_tool.tools if t.name in ("world_say","dafeiyu_draw")]
            record_shadow_tools(req,removed)
            req.func_tool=copy.copy(req.func_tool)
            req.func_tool.tools=[t for t in req.func_tool.tools if t.name not in ("world_say","dafeiyu_draw")]
    plugin.review_stats["private_memory_"+kind]+=1


def inspection(event):
    ctx=event.get_extra(KEY) or {}
    return bool(ctx.get("packet") and not ctx.get("auto") and not re.search(r"再拍|继续拍|帮我|去问|再发一张|接着拍|顺便",ctx["human"]))


async def for_recipient(plugin,event,ctx,peer):
    if not valid(plugin,event,ctx):return {}
    def lookup(db):
        now=dict(ctx,now=time.time(),scheduled_plans=[])
        return peer_turns.for_turn(db,now,[peer],meetings.all_items(db,now)).get(peer,{})
    return await local(plugin,event,ctx,lookup,False) or {}


async def draw_tag(plugin,event,prompt):
    ctx=event.get_extra(KEY)
    if not ctx or not ctx.get("job"):return ""
    return await local(plugin,event,ctx,lambda db:photos.tag(db,ctx,prompt,None),False) or ""


async def wording(plugin,event,text):
    ctx=event.get_extra(KEY)
    if not ctx or not inspection(event):return None
    if not valid(plugin,event,ctx) or await asyncio.to_thread(cutoff,plugin.root,ctx["origin"])>ctx["cutoff"]:
        return fact("私聊记录","本轮来源已失效",mode="未核实")
    current=dict(ctx,now=time.time())
    def refresh():
        if not (plugin.root/FILE).is_file():return read_for_turn(plugin.root,current,None)
        return work(plugin.root,current,lambda db:read_for_turn(plugin.root,current,db),False)
    try:found=await asyncio.to_thread(refresh)
    except (OSError,sqlite3.Error):found=None
    if not found or found[0]!=ctx["kind"] or not found[1] or not valid(plugin,event,ctx):
        return fact("私聊记录","未能重新核对来源",mode="未核实")
    data=found[1]
    if ctx["kind"]=="quotes" and (data.get("待澄清") or data.get("可能的话题")):
        # These are evidence states for the model, never text to send to QQ.
        return None
    if data.get("待澄清") or data.get("可能的话题"):
        reason=data.get("待澄清") or "有多个候选话题，需要根据已有上下文区分"
        return fact("澄清范围",reason,mode="待澄清")
    if ctx["kind"]=="photos":
        count=data["QQ已发送"]
        clocks="、".join(data["最近发送时间"])
        scope="提问后" if data.get("范围") else "本次"
        body=(fact("照片发送",f"{scope}已发送 {count} 张 "+clocks,str(count),*data["最近发送时间"],mode="已确认")
              if count else fact("照片发送","没有匹配的已送达记录",mode="未核实"))
        people=data.get("鱼友答复",[])
        if people:
            selected=[p for p in people if p["鱼友"] in ctx["human"]]
            if not selected and len(people)>3:
                body+=fact("入镜意愿",f"已询问 {data['问过的人数']} 位，明确同意 {data['已同意人数']} 位",
                           data["问过的人数"],data["已同意人数"])
            selected=selected or people[:3]
            if not data.get("范围"):
                for person in selected:
                    name=person["鱼友"]
                    outcome,state={"同意":("答应入镜","已确认"),"婉拒":("不想入镜","未完成"),
                                   "已回应":("已回应，意愿不明确","未核实")}.get(person["进度"],("已询问，未核实答复","未核实"))
                    body+=fact("入镜意愿",name+" "+outcome,name,mode=state)
        if ctx.get("job_kind")=="people" or "鱼友" in data["请求"] or photos.PEOPLE.search(data["请求"]) or "都" in ctx["human"]:
            body+=fact("合照范围","没有证据核实是否全部入镜",mode="未核实")
        if count and not data.get("范围") and not people and not re.search(r"都|全部|人人|每个",ctx["human"]):
            safe={f"发给你{count}张啦",f"我发了{count}张",f"发了{count}张"}
            if text.strip(" ，,。！!") in safe:return text
        return body
    if ctx["kind"]=="meeting":
        if await asyncio.to_thread(cutoff,plugin.root,ctx["origin"])>ctx["cutoff"] or not valid(plugin,event,ctx):
            return fact("约见","记录已失效",mode="未核实")
        return meetings.wording(data,ctx.get("meeting_query",ctx["human"]),current["now"],
                                follow=ctx["human"] if ctx.get("meeting_query") else "",draft=text or "")
    # Let a grounded conversational draft stand; otherwise quote the original pair.
    quoted=data.get("以前的原话",[])
    if quoted:
        first=quoted[0]
        if text.strip()==first["听澜当时回"]:return text
        # A requested transcript is a source, not newly attributed speech.
        return f'{first["时间"]}\n你「{first["你说"]}」\n听澜「{first["听澜当时回"]}」'
    return None


def forget(plugin,turn):
    if turn.is_group or not isinstance(getattr(plugin,"root",None),Path):return
    path=plugin.root/FILE
    if not path.is_file():return
    with closing(_connect_db(str(path),timeout=3)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        db.execute("DELETE FROM scopes WHERE actor=? AND origin=?",(turn.actor,turn.origin))
