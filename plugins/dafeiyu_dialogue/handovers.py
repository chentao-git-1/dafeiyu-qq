"""Scoped, local continuity for private photos, confirmed plans and quoted history."""
import asyncio
import copy
import hashlib
import json
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
import re
import sqlite3
import time

from astrbot.api import logger
from dafeiyu.memory.interaction import SENSITIVE, privacy_time
from . import meeting_memory as meetings, old_quotes, peer_history, peer_turns, photo_threads as photos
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
SAY_RECEIPT=re.compile(r"^(?:已说出[，,]|消息已(?:送到|送达|发出|发送)|留言已(?:留|送|发)|已(?:给.{1,20})?留言|已给.{1,25}(?:发去消息|发了消息|发去一条消息)|.{1,45}你的话作为留言留给.{1,18}了[。！!])")
SAY_CLOCK=re.compile(r"^—— 现在 (\d\d:\d\d) · 在([^·\n]{1,45})",re.M)


@contextmanager
def connection(root, ctx):
    path=root/FILE
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(str(path),timeout=2)) as db:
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
    if auto:
        wanted=signals(event)
        if wanted:
            def pending(db):
                photos.background_job(db,ctx,list(wanted))
                if ctx.get("job"):
                    asked={r[0] for r in db.execute("SELECT peer FROM contacts WHERE scope=? AND job=?",(ctx["scope"],ctx["job"]))}
                    relevant=[p for p in wanted if p in asked]
                    ctx["peer_names"]=[wanted[p][0] for p in relevant]
                    ctx["op"]=":".join(sorted(s for p in relevant for s in wanted[p][1]))
            await local(plugin,event,ctx,pending,False)
        return
    if not (photos.PHOTO.search(human) or photos.FOLLOW.search(human) or photos.PROGRESS.search(human)
            or photos.GENERIC.fullmatch(human) or photos.ACK.fullmatch(human) or photos.END_JOB.search(human) or old_quotes.LOOK_BACK.search(human)):return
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
        for peer,name,at,own,words,channel,loc in parsed:
            meetings.put(db,ctx,peer,name,at,own,words,channel,loc)
            if not own:photos.response(db,ctx,peer,words,at)
    await local(plugin,event,ctx,save)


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
    if tool.name=="world_now":
        if ctx["auto"]:
            from .companion_scene import parse_scene
            ctx["mood_scene"]=parse_scene(raw,time.time())
        await save_lines(plugin,event,ctx,lines_from(raw,"","",ctx,history=False))
    elif tool.name in ("world_say","world_history") and not args.get("with"):
        target=str(args.get("fish") or "")
        ident=re.fullmatch(r"([^#\s]{0,18})#(\d{1,12})",target)
        if not ident:return
        name,peer=ident.groups()
        if not name:
            native=next((m[1] for ln in raw.splitlines() if (m:=peer_history.PEER.fullmatch(ln.partition("（")[0])) and m[2]==peer),"")
            if not native:native=(signals(event).get(peer) or ("",))[0]
            if not native:
                state=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls.store.data
                native=next((m[1] for label in state.get("talk_at",{}) if (m:=peer_history.PEER.fullmatch(label)) and m[2]==peer),"")
            name=native or "#"+peer
        if tool.name=="world_history":
            await history(plugin,event,peer,name,raw)
        elif SAY_RECEIPT.search(raw):
            words=args.get("text")
            if not isinstance(words,str) or not words.strip() or SENSITIVE.search(words):return
            clock=SAY_CLOCK.search(raw)
            now=time.time()
            at=int(now//60)*60
            if clock:
                day=datetime.fromtimestamp(now,SHANGHAI).date()
                at=datetime.fromisoformat(str(day)+"T"+clock[1]).replace(tzinfo=SHANGHAI).timestamp()
                if at-now>12*3600:at-=86400
            channel="当面" if raw.startswith("已说出") else "留言" if "作为留言" in raw.splitlines()[0] else "消息"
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
    return found or {"待澄清":"我还没对上这次拍照的发送记录。你指的是给谁拍的那组？"}


def read_for_turn(root,ctx,db):
    if db is not None:meetings.use_places(db,ctx,write=True)
    if ctx["auto"]:
        items=meetings.all_items(db,ctx) if db is not None else []
        ctx["peer_dialogues"]=peer_turns.for_turn(db,ctx,ctx.get("speakers",()),items) if db is not None else {}
        peers=ctx.get("mood_peer_ids",set())
        ctx["mood_meetings"]=[item for item in items if item["peer"] in peers and item["status"]==meetings.ACTIVE
                             and (not item["due"] or item["due"]>=ctx["now"]-600)]
        return ("due",meetings.reminders(db,ctx,items)) if db is not None else ("",None)
    if ctx.get("photo_query") or ctx.get("choices"):return "photos",photo_packet(root,ctx,db)
    if db is not None and meetings.CHECK.search(ctx["human"]):
        if ctx.get("ambiguous_peer"):return "meeting",{"待澄清":"名字可能对上两位鱼友，你指的是哪一位？有鱼世界编号就好找了。"}
        meeting=meetings.select(meetings.all_items(db,ctx),ctx["human"],ctx["now"])
        if meeting:return "meeting",meeting
    if old_quotes.LOOK_BACK.search(ctx["human"]) and not old_quotes.NO_RECALL.search(ctx["human"]):
        rows=old_quotes.private_rows(root,ctx["actor"],ctx["origin"],ctx["now"],ctx["cutoff"])
        return "quotes",old_quotes.recall(ctx["human"],ctx["previous"],rows,ctx["now"])
    return "",None


async def prepare(plugin,event,req,source):
    ctx=event.get_extra(KEY)
    if not ctx or not valid(plugin,event,ctx):return
    if not (ctx["auto"] or ctx.get("photo_query") or ctx.get("choices") or
            meetings.CHECK.search(ctx["human"]) or old_quotes.LOOK_BACK.search(ctx["human"])):return
    if ctx["auto"]:
        from .recent_activity import genuine_signals
        ctx["speakers"]=list(signals(event))
        due,_=event.get_extra("fishworld_plan_reminders",([],[]))
        ctx["scheduled_plans"]=[p for p in due if isinstance(p,dict) and isinstance(p.get("title"),str) and isinstance(p.get("intent"),str)]
        ctx["arrivals"]=[r for r in genuine_signals(event) if isinstance(r,dict) and r.get("kind")=="arrive"]
        ctx["mood_peer_ids"]=set(signals(event)) | {
            name.rpartition("#")[2] for name in (ctx.get("mood_scene") or {}).get("nearby",{})
        }
    memory=getattr(plugin,"world_action_memory",None)
    catalog=getattr(memory,"public_map",None)
    if catalog and getattr(memory,"identity",())[0]==ctx["binding"]:
        if ctx["auto"] and getattr(memory,"scene",None) and memory.scene[0]==memory.revision:
            ctx["visit_scene"]=memory.scene[1]
        rows=catalog.rows
        if ctx.get("speakers") or ctx.get("scheduled_plans") or (not ctx["auto"] and meetings.CHECK.search(ctx["human"])):
            fish=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
            rows=await catalog.read(getattr(fish,"session",None)) or rows
        if not valid(plugin,event,ctx):return
        entries=tuple(rows.get("places",()))
        if entries:
            saved=getattr(catalog,"meeting_places",None)
            if not saved or saved[0]!=entries:
                saved=catalog.meeting_places=(entries,Places(entries))
            ctx["places"]=saved[1]
    if not ctx["auto"] and meetings.CHECK.search(ctx["human"]):
        fish=plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
        labels=(fish.store.data.get("talk_at") or {}).keys()
        aliases={m.groups() for label in labels if (m:=peer_history.PEER.fullmatch(label)) and m[1] in ctx["human"]}
        names={name for name,_ in aliases}
        explicit={n for n in names if not any(n!=other and n in other for other in names)}
        ctx["ambiguous_peer"]=not peer_history.ID.search(ctx["human"]) and len({i for n,i in aliases if n in explicit})>1
    def lookup():
        if cutoff(plugin.root,ctx["origin"])>ctx["cutoff"]:return None
        if not (plugin.root/FILE).is_file():return read_for_turn(plugin.root,ctx,None)
        return work(plugin.root,ctx,lambda db:read_for_turn(plugin.root,ctx,db),False)
    try:found=await asyncio.to_thread(lookup)
    except (OSError,sqlite3.Error) as exc:
        logger.warning("[private-memory] recall unavailable (%s)",type(exc).__name__)
        return
    if ctx["auto"] and found is not None and valid(plugin,event,ctx):
        from .mood_links import attach
        attach(plugin,event,req,ctx,signals(event))
        if ctx.get("peer_dialogues"):
            packet={"往来":list(ctx["peer_dialogues"].values())}
            if memory and memory.view.fresh(time.time()):
                view=memory.view;packet["听澜此刻"]={"地点":view.place,"在做":[
                    {"活动":name,"预计结束":datetime.fromtimestamp(end,SHANGHAI).strftime("%H:%M") if end else None}
                    for name,end in view.running.items()]}
            add_packet(req,"PEER_DIALOGUE",packet)
    if not found or not found[1] or not valid(plugin,event,ctx):return
    kind,packet=found
    if kind=="quotes" and (event.get_extra("dafeiyu_spoken_price") or (event.get_extra("dafeiyu_private_fact_check") or {}).get("social")):return
    if kind=="due":
        event.set_extra(DUE,packet)
    else:
        ctx.update(kind=kind,packet=packet)
        add_packet(req,"WORLD_HANDOVER",{kind:packet})
        if inspection(event) and getattr(req,"func_tool",None):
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
        return "那段记录我现在确认不了。"
    current=dict(ctx,now=time.time())
    def refresh():
        if not (plugin.root/FILE).is_file():return read_for_turn(plugin.root,current,None)
        return work(plugin.root,current,lambda db:read_for_turn(plugin.root,current,db),False)
    try:found=await asyncio.to_thread(refresh)
    except (OSError,sqlite3.Error):found=None
    if not found or found[0]!=ctx["kind"] or not found[1] or not valid(plugin,event,ctx):
        return "那件事我现在还确认不了。"
    data=found[1]
    if data.get("待澄清"):return data["待澄清"]
    if data.get("可能的话题"):return "你指的是“"+"”，还是“".join(data["可能的话题"][:2])+"”？"
    if ctx["kind"]=="photos":
        count=data["QQ已发送"]
        clocks="、".join(data["最近发送时间"])
        body=f"我发给你 {count} 张" + (f"，分别是 {clocks}。" if count>1 else f"，是 {clocks} 那张。" if clocks else "。")
        if count==0:body="这次我还没查到发给你的照片。"
        people=data.get("鱼友答复",[])
        if people:
            selected=[p for p in people if p["鱼友"] in ctx["human"]]
            if not selected and len(people)>3:
                body+=f"我问了 {data['问过的人数']} 位，其中 {data['已同意人数']} 位明确答应。"
            selected=selected or people[:3]
            body+=" ".join(p["鱼友"]+{"同意":"答应入镜了。","婉拒":"说不想入镜。","已回应":"回了话，愿不愿意入镜还没说准。"}.get(p["进度"],"我问过了，还没对上她的答复。") for p in selected)
        if data.get("范围") and count:body=f"你问我之后，我发给你 {count} 张图，是 {clocks} 发的。"
        if ctx.get("job_kind")=="people" or "鱼友" in data["请求"] or photos.PEOPLE.search(data["请求"]) or "都" in ctx["human"]:
            body+="每个人有没有都拍进去，我还说不准。"
        if count and not data.get("范围") and not people and not re.search(r"都|全部|人人|每个",ctx["human"]):
            safe={f"发给你{count}张啦",f"我发了{count}张",f"发了{count}张"}
            if text.strip(" ，,。！!") in safe:return text
        return body
    if ctx["kind"]=="meeting":
        name=data["鱼友"]
        update=data.get("后续原话")
        if update:return name+"那次约的是"+data["约定时间"]+"，"+data["状态"]+"。"+update["谁"]+"后来原话是“"+update["原话"]+"”。"
        place=("，在"+data["地点"]) if data["地点"] else ""
        return "我和"+name+"说好了"+("去"+data["地点"] if data["约定时间"]=="具体时间待确认" else " "+data["约定时间"]+place)+"。"+("后来见没见到，我这边还没核实。" if "待核实" in data["状态"] else "")
    # Let a grounded conversational draft stand; otherwise quote the original pair.
    quoted=data.get("以前的原话",[])
    if quoted:
        first=quoted[0]
        if text.strip()==first["听澜当时回"]:return text
        return f'{first["时间"]}，你说“{first["你说"]}”，我当时回的是“{first["听澜当时回"]}”。'
    return None


def forget(plugin,turn):
    if turn.is_group or not isinstance(getattr(plugin,"root",None),Path):return
    path=plugin.root/FILE
    if not path.is_file():return
    with closing(sqlite3.connect(str(path),timeout=3)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        db.execute("DELETE FROM scopes WHERE actor=? AND origin=?",(turn.actor,turn.origin))
