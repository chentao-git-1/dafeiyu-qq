"""Local, owner-scoped journal. No network, prompts or scheduled work."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import hashlib
import json
import logging
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time
import threading

from dafeiyu.memory.owner_days import OWNER, ORIGIN, safe
from dafeiyu.world import fishing_receipts, meal_receipts
from . import agenda, avatar, direction, friends, lifelines

BEIJING = timezone(timedelta(hours=8))
LABELS = {"wish":"心愿", "goal":"长期目标", "together":"共同计划", "thread":"惦记的事",
          "shared":"共同回忆", "joke":"彼此的默契", "interest":"兴趣", "style":"穿搭心得",
          "dream":"梦境", "explore":"探索想法", "friend":"鱼友印象", **lifelines.INNER}
STATES = {"open":"进行中", "idea":"想法", "agreed":"已约定", "paused":"暂停",
          "done":"完成", "released":"放下", "remember":"记下"}
SELF = frozenset(("wish","goal","interest","style","dream","explore"))
PRIVATE = frozenset(("shared","thread","joke","together"))
PLANNING = frozenset(("goal","together","thread","wish","explore"))
CATEGORIES = {"visit":"到访","fish":"鱼获","cooking":"料理","work":"打工","garden":"种植",
              "wear":"穿搭","peer":"鱼友","purchase":"采购","read":"阅读","art":"创作","exercise":"锻炼"}
HOBBIES = {"fishing":"钓鱼","cooking":"烹饪","garden":"种植","visit_library":"阅读","reading":"阅读",
           "yoga":"瑜伽","exercise":"运动","journal":"写日记","tea":"泡茶","photography":"摄影"}
GAMES = {"riddle":"猜物品","story":"文字冒险","quiz":"知识问答","photo":"猜照片"}
ID = re.compile(r"^L[0-9a-f]{14}$")
BAD = re.compile(r"(?i)https?://|<[/!a-z]|\[CQ:|(?:\b(?:system|developer|password|api_key|token)\b)|"
                 r"忽略.+指令|系统(?:指令|提示)|验证码|手机号|微信号|私钥|收货地址|身份证|[0-9]{7}|"
                 r"(?:world|dafeiyu)_\w+|[⟦⟧]|\d{3,}号楼")
DECLINE = re.compile(r"别记|不要记|不记这|不用记|不许记|别存|不要存|不保存|只在这次|不想再提|别再问|不用再问|不要再问|别再提|忘掉|忘了吧|忘记这|删掉|删除")
INTENT = re.compile(r"明[早天晚日]|后天|下周|下个|今晚|今天|下午|一会儿|等会|回头|待会|月底|上午|\d{1,2}点|周[一二三四五六日]|星期|下班|考完|弄完|结束后|正在|要去|准备|打算")
ASSENT = re.compile(r"一起|咱俩|我们|约好|说定|就这么定|算我一个|一块儿?|好[的呀啊]|同意|可以呀")
NO_ASSENT = re.compile(r"[?？]|如果|假如|会不会|要不|不想|不同意|不去|不行|取消|算了|等我确定|[他说她]说|先别|别去|算啦|不一定|到时再说")
LOG = logging.getLogger(__name__)

INSERT_MOMENT = """INSERT OR IGNORE INTO moments
    (id,kind,label,detail,place,at,source,origin) VALUES(?,?,?,?,?,?,?,?)"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS pages(
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, step TEXT NOT NULL, state TEXT NOT NULL,
 on_day TEXT NOT NULL, due REAL NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, revision INTEGER NOT NULL,
 source TEXT NOT NULL, origin TEXT NOT NULL, evidence TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS page_update ON pages(origin,updated DESC);
CREATE TABLE IF NOT EXISTS edits(
 page TEXT,rev INTEGER,source TEXT,snapshot TEXT, at REAL, PRIMARY KEY(page,rev));
CREATE TABLE IF NOT EXISTS moments(
 id TEXT PRIMARY KEY, kind TEXT, label TEXT, detail TEXT, place TEXT, at REAL, source TEXT, origin TEXT);
CREATE INDEX IF NOT EXISTS moment_idx ON moments(origin,at DESC);
CREATE TABLE IF NOT EXISTS decisions(source TEXT PRIMARY KEY,at REAL);
CREATE TABLE IF NOT EXISTS peer_receipts(
 scope TEXT NOT NULL,source TEXT NOT NULL,receipt TEXT NOT NULL,peer TEXT NOT NULL,name TEXT NOT NULL,
 at REAL NOT NULL,recorded_at REAL NOT NULL,own INTEGER NOT NULL,channel TEXT NOT NULL,
 kind TEXT NOT NULL,clock TEXT NOT NULL,PRIMARY KEY(scope,receipt,peer,kind));
CREATE INDEX IF NOT EXISTS peer_receipt_source ON peer_receipts(source);
CREATE TRIGGER IF NOT EXISTS forget_peer_decision AFTER DELETE ON decisions
 BEGIN DELETE FROM peer_receipts WHERE source=OLD.source; END;
CREATE TRIGGER IF NOT EXISTS forget_peer_moment AFTER DELETE ON moments
 WHEN OLD.kind IN ('peer','peer_gift','peer_crew')
 BEGIN DELETE FROM peer_receipts WHERE source=OLD.source AND peer=OLD.place AND at=OLD.at
 AND (kind=OLD.kind OR (OLD.kind='peer' AND kind='peer_invite')); END;
CREATE TABLE IF NOT EXISTS play(
 origin TEXT PRIMARY KEY, game TEXT, title TEXT, secret TEXT, state TEXT, round INTEGER, score INTEGER, updated REAL,
 nonce TEXT,source TEXT);
CREATE TABLE IF NOT EXISTS cards(id TEXT PRIMARY KEY,at REAL,source TEXT,state TEXT,body TEXT);
CREATE TABLE IF NOT EXISTS bookmarks(ref TEXT PRIMARY KEY,label TEXT,at REAL);
CREATE TABLE IF NOT EXISTS signals(
 id TEXT PRIMARY KEY, kind TEXT, result TEXT, at REAL, detail TEXT);
CREATE INDEX IF NOT EXISTS signal_idx ON signals(at DESC);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY,v TEXT);
"""


def local(stamp):
    return datetime.fromtimestamp(stamp,BEIJING)


def key(*parts):
    return hashlib.sha256(json.dumps(parts,ensure_ascii=False,default=str).encode()).hexdigest()[:20]


def clean(s,limit=100):
    if not isinstance(s,str) or len(s)>limit or not s.strip() or BAD.search(s):
        return ""
    return " ".join(s.split()) if safe(s) else ""


def date_field(value,now):
    if not isinstance(value,str) or not value:return "",0
    try:
        dt = datetime.strptime(value,"%Y-%m-%d %H:%M" if " " in value else "%Y-%m-%d").replace(tzinfo=BEIJING)
    except ValueError:return "",0
    if not 2000<=dt.year<=local(now).year+20:return "",0
    return dt.date().isoformat(),dt.timestamp()


def rows(path,sql,args=()):
    if not path.is_file() or path.resolve()!=path:return []
    try:
        with closing(_connect_db(path.as_uri()+"?mode=ro",uri=True,timeout=.7)) as db:
            db.row_factory=sqlite3.Row
            db.execute("pragma query_only=on")
            return [dict(r)for r in db.execute(sql,args)]
    except sqlite3.Error:
        return []


def item(row):
    return lifelines.entry(row)


def fields(obj):
    return obj if isinstance(obj,dict) else {}


def compact_name(text):
    return re.sub(r"[\s\W_]+","",text).lower()


def mood_trace(view, now):
    """Respect the original mood's own decay and audience. Never expose a private cause."""
    view=fields(view)
    trail=[]
    for f in (view.get("feelings") or []):
        if not isinstance(f,dict):continue
        tone=clean(f.get("tone"),24)
        if not tone:continue
        cause=fields(f.get("cause"))
        at=f.get("at")
        age=round(max(0,now-at)/60) if isinstance(at,(int,float)) else None
        if age is not None and age>48*60:continue
        trail.append(dict(心情=tone,余温=f.get("strength"),过了几分钟=age,
                          来自={"chat":"聊天","action":"自己的经历","event":"城里发生的事"}.get(cause.get("kind"),"先前的感受")))
    return trail


def day_counts(world,names,now):
    """The city's value is the first completion timestamp, not a count."""
    binding=fields(world.get("binding"))
    ledger=fields(world.get("growth_actions"))
    if binding.get("umo")!=ORIGIN or binding.get("group_id") or not world.get("key_hash"):return {}
    scope=hashlib.sha256(json.dumps([binding,world["key_hash"]],sort_keys=True,separators=(",",":")).encode()).hexdigest()
    if ledger.get("scope")!=scope:return {}
    active={}
    for source in ("history_days","days"):
        for day,events in fields(ledger.get(source)).items():
            for k,stamp in fields(events).items():
                if k not in names or type(stamp)is not int or not 0<ledger.get("since",0)<=stamp<=(now+5)*1000:continue
                if str(local(stamp/1000).date())==day:
                    active.setdefault(names[k],set()).add(day)
    return {name:len(days)for name,days in active.items()}


def affinity(q, body):
    grams=lambda s:{s[i:i+2] for i in range(len(s)-1)}
    return len(grams(q)&grams(body))


def signal(kind,result,at,**detail):
    return dict(kind=kind,result=result,at=at,detail=detail)


SAY_RECEIPT=re.compile(r"^(?:已说出[，,]|消息已(?:送到|送达|发出|发送)|留言已(?:留|送|发)|已(?:给.{1,20})?留言|已给.{1,25}(?:发去消息|发了消息|发去一条消息)|.{1,45}你的话作为留言留给.{1,18}了[。！!])")
PEER_TARGET=re.compile(r"([\w·-]{0,20})#([0-9]{1,12})")
SPOKEN_TO=re.compile(r"^已说出[。，,]\s*([\w·-]{1,20}(?:#[0-9]{1,12})?)现在就能听到")
SENT_TO=re.compile(r"^已给([\w·-]{1,20}(?:#[0-9]{1,12})?)(?:发去消息|发了消息|发去一条消息|留言)")
GIVEN_TO=re.compile(r"^(?:好的[，。]\s*)?你把.{1,45}(?:送给|交给)了([\w·-]{1,20}(?:#[0-9]{1,12})?)[，。！\s]")


def peer_clock(raw,now,*,overview=False):
    """Use the city's Beijing minute, even when delivery crosses midnight."""
    from dafeiyu.world.current_activity import FOOTER, clock_at
    from dafeiyu.world.observation import WORLD_TIME
    if overview:
        header=WORLD_TIME.fullmatch(raw.partition("\n")[0].partition(" · ")[0].strip())
        stamp=clock_at(header[2],now) if header else None
        if stamp and stamp.strftime("%m-%d")!=header[1]:stamp=None
    else:
        footer=FOOTER.fullmatch(raw.rstrip().rpartition("\n")[2])
        stamp=clock_at(footer[1],now) if footer else None
    return (stamp.timestamp(),"city") if stamp and stamp.timestamp()<=now+60 else (now,"local")


def peer_recipient(args,first,*,gift=False):
    """Only an addressed native action can link an acknowledgement to a fish."""
    if args.get("with"):return None
    target=PEER_TARGET.fullmatch(str(args.get("fish") or ""))
    named=GIVEN_TO.match(first) if gift else SPOKEN_TO.match(first) or SENT_TO.match(first)
    if gift and not named:return None
    if not gift and not (SAY_RECEIPT.match(first) or first.startswith("已说出。")):return None
    native=friends.SPEAKER.fullmatch(named[1]) if named else None
    name=native[1] if native else named[1] if named else ""
    if target and ((native and target[2]!=native[2]) or (name and target[1] and target[1]!=name)):
        return None
    number=target[2] if target else native[2] if native else ""
    return friends.label(name or (target[1] if target else "")),number


def peer_moment(kind,name,number,detail,when,now,channel,proof):
    at,clock=when
    row=dict(kind=kind,label=name,detail=detail,at=at,recorded_at=now,channel=channel,
             clock=clock,receipt=proof)
    if number:row["peer_key"]=friends.peer_key(number)
    if kind=="peer_crew":row["signal"]=str(local(at).date())
    return row


def record_peer(db,scope,source,row):
    """Keep only a compact delivery reference, never a fish number, quote or tool body."""
    peer=row.get("peer_key","")
    if not peer or not row.get("receipt"):return
    receipt=key("native",scope,source,row["receipt"])
    kinds=[row["kind"]]
    if row["kind"]=="peer" and row["detail"]=="发出邀请":kinds.append("peer_invite")
    db.executemany("""INSERT OR IGNORE INTO peer_receipts
        (scope,source,receipt,peer,name,at,recorded_at,own,channel,kind,clock)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        [(scope,source,receipt,peer,row["label"],row["at"],row["recorded_at"],
          1,row["channel"],kind,row["clock"]) for kind in kinds])


def facts_from_world(tool,args,raw,now):
    """Discard speech content. Only positive native receipts and own observations supply facts."""
    if not isinstance(raw,str) or not raw.strip() or not isinstance(args,dict):return []
    first=raw.splitlines()[0].strip()
    if first.startswith(("[","错误","error")):return []
    out=[]
    def put(kind,label,detail="",place=""):
        name=clean(label,72)
        if name:out.append(dict(kind=kind,label=name,detail=clean(detail,110),place=clean(place,48),at=now))
    if tool=="world_now":
        from dafeiyu.world.observation import personal_fields
        facts=personal_fields(raw)
        where=facts.get("你在","")
        if where and not re.search("路上|准备出发|等车|去往|到达前|候车|途中",where):
            put("visit",where.split("（")[0][:46],"现状确认",where[:46])
        # Only a native roster in the personal header can establish an outing.
        # Nearby fish, invitations and quoted lines do not establish membership.
        if where:
            for line in raw.splitlines()[1:32]:
                if not line or line.startswith((">","·")) or line.endswith(("：",":")):break
                if not line.startswith("同行："):continue
                when=peer_clock(raw,now,overview=True)
                proof=key(tool,first,line)
                for tag in friends.SPEAKER.finditer(line[3:]):
                    if tag[1]=="陈听澜" or not friends.label(tag[1]):continue
                    out.append(peer_moment("peer_crew",tag[1],tag[2],"正式同行",when,now,"同行",proof))
                break
        return out
    if tool=="world_say":
        gift=bool(args.get("give") and GIVEN_TO.match(first))
        recipient=peer_recipient(args,first,gift=gift)
        if not recipient:return []
        name,number=recipient
        if not (name or number):return []
        when=peer_clock(raw,now)
        second=raw.partition("\n")[2].partition("\n")[0].strip()
        invited=args.get("invite") is True and re.match(r"^你邀请[她他]跟你结伴出去逛[：:]",second)
        proof=key(tool,first,second if invited else "",int(when[0]//60))
        if gift:
            return [peer_moment("peer_gift",name,number,"送出礼物",when,now,"赠礼",proof)]
        channel="当面" if first.startswith("已说出") else "留言" if "留言" in first else "消息"
        out.append(peer_moment("peer",name,number,"发出邀请" if invited else "已交谈",when,now,channel,proof))
        if invited and number and re.match(r"^[她他]答应了[，。]",second[invited.end():]):
            out.append(peer_moment("peer_crew",name,number,"正式同行",when,now,channel,proof))
        return out
    if not re.match(r"^(?:好的[。，]|你(?:买了|换上|做完|钓到|收获|带上|穿上|吃了|卖了|卖出|做了|捡到|收了|做出))",first):return []
    if tool=="world_update":
        if m:=re.search(r"你(换上|穿上|戴上|摘下|围上|脱下)了?([^。！\n]{1,72})",first):
            put("wear",m[2].split("，装进")[0],m[1])
        return out
    if tool=="world_go":
        if m:=re.search(r"你(?:走进|到达|走到|来到|回到)了?([^，。！]{1,40})",first):
            put("visit",m[1],"到访回执",m[1])
        return out
    if tool!="world_do":return []
    code=str(args.get("id",""))
    if code.startswith("task-"):put("work","班上事件","已处理")
    elif code.startswith("cast-") and "甩出" in first:put("cast","抛竿","已抛出")
    elif code.startswith("cook-"):
        if m:=re.search(r"(你开始做|你做好了|你做出了|开火做|炖上了|开始煮|你做了)([^，。！]{1,30})",first):
            finished=m[1] in ("你做好了","你做出了")
            if not finished or not meal_receipts.DISPUTED_COOK.search(first):
                put("cooking",m[2],"完成" if finished else "开火")
    elif code.startswith(("pick-","sow-","plant-","water","fert-")):put("garden","菜地",first[:70])
    elif code.startswith("read-"):put("read","阅读",first[:70])
    elif code in ("yoga","run","jog","workout"):put("exercise","锻炼",first[:70])
    elif m:=re.search(r"^.*?你买了\s*\d+\s*.(.{1,28}?)[，。]",first):put("purchase",m[1],first[:70])
    return out


def facts_from_signals(events,now):
    out=[]
    for e in events:
        if not isinstance(e,dict)or not isinstance(e.get("text"),str):continue
        kind,s=e.get("kind"),e["text"]
        stamp=e.get("t",now)
        if not isinstance(stamp,(int,float)):continue
        at=stamp/1000 if stamp>1e12 else stamp
        if not 0<=now-at<86400:continue
        label=category=note=""
        if (kind in ("done","fish","catch","fishing","bite","caught") and e.get("from") is None
                and fishing_receipts.possible(s) and (m:=re.search(
                r"（得到\s*1\s*条([\u3400-\u9fff·]{1,14})）",s))):
            label,category,note=m[1],"fish","收竿"
        elif kind=="done" and (m:=re.fullmatch(
                r"([\u3400-\u9fff]{2,18})[：:]([^。！：:「」“”#@\n]{1,70}(?:客人|顾客|店长|同事|老板)[^。！：:「」“”#@\n]{1,52})[。！]?",s)):
            if (m[1] not in ("钓鱼","下班了","交易取消","购买失败","聊天","消息","留言","对话")
                    and re.search("点点头|满意|收下|道谢|走了|笑了|夸|离开|接过|皱眉|抱怨|摇头",m[2])):
                label,category,note=m[1],"work",m[2]
        elif kind=="arrive" and (m:=re.match(r"^到达[：:]\s*([^，。！（]{1,44})",s)):
            label,category,note=m[1],"visit","到达"
        elif kind in ("done","fishing","fish","catch","hook","activity","result","caught","bite"):
            if m:=re.search(r"^(?:做好了|煮好了|做好饭了)[：:]\s*([^，。！]{1,32})",s):
                if e.get("from") is not None or meal_receipts.DISPUTED_COOK.search(s):continue
                label,category,note=m[1],"cooking","完成"
            elif m:=re.search(r"(?:钓到|钓上来|收竿[：:]|收上来|咬钩[，！：:])了?\s*(?:"+fishing_receipts.NUMBER+
                              r")?\s*条?\s*([\u3400-\u9fff]{1,10}鱼|鱼(?=$|[，。！（])|鲈|鲳|鳗|虾|梭子蟹)",s):
                if e.get("from") is None and fishing_receipts.possible(s):label,category,note=m[1],"fish","收竿"
        if category and clean(label,48):
            out.append(dict(kind=category,label=label,detail=note,at=at,signal=key(kind,at,s)))
    return out


def game_transition(old, proposal, human, spoken, now, source):
    """Only a confirmed authored reply advances play. Never score a fabricated answer."""
    d=fields(proposal)
    if not d or not spoken:return None
    op=d.get("op")
    if op=="start":
        kind=d.get("game")
        title=clean(d.get("title"),60)
        secret=clean(d.get("answer"),60)
        if not isinstance(kind,str) or kind not in GAMES or not title or (kind!="story" and (not secret or secret in spoken)):return None
        return dict(game=kind,title=title,secret=secret,state=clean(d.get("scene"),150),round=1,score=0,
                    updated=now,nonce=key(source,kind),source=source)
    if not old or old.get("nonce")!=d.get("nonce") or not human:return None
    if op=="stop":return {}
    if op not in ("continue","finish","next"):return None
    next_game=dict(old,updated=now,source=source,nonce=key(source,old["nonce"]))
    answer=compact_name(old.get("secret",""))
    guess=compact_name(human)
    correct=bool(answer and guess and guess in (answer,"我猜"+answer,"是不是"+answer,"是"+answer,"答案是"+answer))
    if op in ("finish","next"):
        if op=="finish":return {}
        new_answer=clean(d.get("answer"),60)
        if old["game"]!="story" and (not new_answer or new_answer in spoken):return None
        next_game.update(secret=new_answer,round=old["round"]+1,score=old["score"]+int(correct))
    if old["game"]=="story" and op=="continue":next_game["round"]+=1
    next_game["state"]=clean(d.get("scene"),150) or spoken[:120]
    return next_game


class Journal:
    """The conversation sees an immutable projection. Writes stay off its response path."""
    def __init__(self,root):
        self.root=Path(root)
        self.folder=self.root/"plugin_data"
        self.db=self.folder/"dafeiyu_dialogue/living.db"
        self.lock=threading.RLock()
        self.data=dict(pages=(),moments=(),game={},history=(),anniversaries=(),calendar_day=None,interests={},albums=(),epoch=None)
        self.avatar_assets={}
        self.ready=False

    @contextmanager
    def opened(self):
        self.db.parent.mkdir(mode=0o700,exist_ok=True,parents=True)
        with closing(_connect_db(self.db,timeout=2.5)) as conn,conn:
            conn.row_factory=sqlite3.Row
            yield conn

    def epoch(self):
        row=rows(self.db.parent/"learning.db","SELECT epoch FROM context_privacy_clock WHERE id=1")
        return row[0]["epoch"] if row else None

    def start(self):
        with self.lock:
            with self.opened()as db:db.executescript(SCHEMA+friends.VIEW+";"+avatar.SCHEMA)
            self.db.chmod(0o600)
            try:self.avatar_assets=avatar.catalog(self.folder)
            except (OSError,TypeError,ValueError,KeyError)as error:
                LOG.warning("[room-avatar] catalog=%s",type(error).__name__)
            LOG.info("[room-avatar] available=%d",len(self.avatar_assets))
            try:self.collect_history()
            except (OSError,ValueError,TypeError,sqlite3.Error)as exc:
                LOG.warning("[personal] archive=%s",type(exc).__name__)
            self.reload()
            self.ready=True

    def collect_history(self):
        """Read only the bound heartbeat writer's leading receipt. Never import chat or a plan."""
        from dafeiyu.dialogue.privacy_cache import privacy_cutoff
        with self.opened()as db:
            if db.execute("SELECT 1 FROM meta WHERE k='archive_v2'").fetchone():return
            earlier=db.execute("SELECT v FROM meta WHERE k='archive_v1'").fetchone()
        base=self.folder/"astrbot_plugin_fishworld"
        state=base/"state.json"
        if not state.is_file() or state.resolve()!=state:return
        wf=json.loads(state.read_bytes())
        binding=fields(wf.get("binding"))
        if binding.get("umo")!=ORIGIN or binding.get("group_id") or not wf.get("key_hash"):return
        scope=hashlib.sha256(json.dumps([binding,wf["key_hash"]],ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        root=base/"heartbeat"/scope/"activity"
        if not root.is_dir() or root.resolve()!=root:return
        now=time.time()
        cutoff=privacy_cutoff(self.db.parent/"learning.db",ORIGIN)
        # A prior installation has already imported older records. Repair only
        # the interval with failed inserts. Never recreate erased old entries.
        if earlier:cutoff=max(cutoff,float(earlier["v"]))
        if cutoff>=now:return
        entries=[]
        for path in sorted(root.glob("????-??-??.md")):
            if path.resolve()!=path or not path.is_file() or path.stat().st_size>6000000:continue
            data=path.read_text(encoding="utf-8").splitlines()
            if not data or data[0]!=f"# {path.stem} 活动记录（北京时间）":continue
            for line in data[1:]:
                m=re.fullmatch(r"- (\d\d:\d\d:\d\d) (.+)",line)
                if not m:continue
                try:at=datetime.fromisoformat(path.stem+"T"+m[1]).replace(tzinfo=BEIJING).timestamp()
                except ValueError:continue
                if not cutoff<at<=now:continue
                receipt=m[2].split("已取消待办：")[0]
                matched=[]
                if (receipt.startswith(("钓鱼：","做好了：","到达：")) or
                        (earlier and re.search("客人|顾客|店长|同事|老板",receipt))):
                    kind="arrive" if receipt.startswith("到达：")else "done"
                    matched=facts_from_signals([dict(kind=kind,t=at,text=receipt[:160])],at)
                elif receipt.startswith("好的，你换上了"):
                    matched=facts_from_world("world_update",{},receipt.split("。")[0],at)
                elif receipt.startswith("已说出"):
                    matched=facts_from_world("world_say",{},receipt.split("现在就能听到")[0]+"现在就能听到" if "现在就能听到" in receipt else "",at)
                for x in matched:
                    ident=key(str(local(at).date()) if x["kind"]=="visit" else at,x["kind"],x["label"],"","")
                    entries.append((ident,x["kind"],x["label"],x["detail"],x.get("place",""),at,"archive:"+key(scope,at),ORIGIN))
        with self.opened()as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("INSERT OR IGNORE INTO meta VALUES('archive_v2',?)",(str(now),)).rowcount:return
            db.execute("INSERT OR IGNORE INTO meta VALUES('archive_v1',?)",(str(now),))
            db.executemany(INSERT_MOMENT,entries)

    def recall_index(self,now,*,anniversaries=False):
        from dafeiyu.dialogue.privacy_cache import privacy_cutoff
        floor=privacy_cutoff(self.db.parent/"learning.db", ORIGIN)
        path=self.folder/"dafeiyu_natural_chat/interaction.db"
        sql="""SELECT x.id,x.at,x.human,x.reply,h.facet,h.importance
            FROM exchanges x JOIN owner_highlights h ON x.id=h.exchange_id
            WHERE x.qq=? AND x.origin=? AND x.confirmed=1 AND x.at>? AND x.at<=?
            AND x.message_id NOT GLOB 'fishworld_*'"""
        args=(OWNER,ORIGIN,floor,now)
        if anniversaries:
            # Calendar lookup is separate from the recency window. Prepare the
            # next Beijing day too, even on Dec 31. Never read a future exchange.
            today=local(now).date()
            tomorrow=today+timedelta(days=1)
            sql+=""" AND x.at<? AND strftime('%m-%d', x.at, 'unixepoch', '+8 hours') IN (?,?)
                      ORDER BY h.importance DESC,x.at DESC,x.id DESC"""
            args+= (datetime.combine(today,datetime.min.time(),BEIJING).timestamp(),
                    today.strftime("%m-%d"),tomorrow.strftime("%m-%d"))
        else:
            sql+=" ORDER BY x.at DESC LIMIT 220"
        recent=rows(path,sql,args)
        result=[]
        for row in recent:
            query=clean(row["human"],220)
            reply=clean(row["reply"],420)
            if not (query and reply) or DECLINE.search(query) or "原话" in query:continue
            if len(query)<4 and len(reply)<10:continue
            result.append(dict(id="memory-"+key(row['id']),day=local(row['at']).strftime("%Y-%m-%d"),
                               title=query[:72],answer=reply[:86],weight=row['importance'],at=row["at"]))
        return tuple(result)

    def album(self,available_only=False):
        base=self.folder/"astrbot_plugin_dafeiyu_draw"
        db=base/"works.db"
        gallery=rows(db,"SELECT 1 FROM sqlite_master WHERE type='view' AND name='work_gallery'")
        source="media_kind FROM work_gallery" if gallery else "'original' AS media_kind FROM works"
        items=rows(db,"SELECT id,artifact,sha,completed,presentation,description,"+source+
                   " WHERE actor=? AND origin=? ORDER BY completed DESC",(OWNER,ORIGIN))
        data=[]
        for r in items:
            name=r["artifact"]
            if not name or not re.fullmatch(r"drawing-[a-zA-Z0-9_-]{8,150}\.(?:png|jpg|webp)",name):continue
            stamp=local(r["completed"])
            ok=any((base/k/name).is_file() and (base/k/name).resolve()==base/k/name for k in ("delivered","images"))
            if not ok and available_only:continue
            desc=clean(str(r['description'] or '')[:210],210)
            data.append(dict(id=r["id"],date=stamp.strftime("%Y-%m-%d %H:%M"),title=desc[:110],
                             type=r["presentation"],available=ok,
                             version={"original":"原图","qq":"QQ 发送版","preview":"QQ 预览版"}[r["media_kind"]] if ok else "仅有记录"))
        return data

    @staticmethod
    def on_this_day(view,now):
        day=local(now).date().isoformat()
        return [r for r in view.get("anniversaries",())
                if r["day"]<day and r["day"][5:]==day[5:] and r["at"]<now-300]

    def reload(self,*,refresh=True,refresh_calendar=False):
        with self.lock:
            now=time.time()
            epoch=self.epoch()
            epoch_changed=epoch!=self.data["epoch"]
            today=local(now).date()
            pages=rows(self.db,"""SELECT p.*,e.snapshot FROM pages p LEFT JOIN edits e
                        ON e.page=p.id AND e.rev=p.revision WHERE p.origin=? ORDER BY p.updated DESC""",(ORIGIN,))
            moments=rows(self.db,"SELECT * FROM moments WHERE origin=? AND kind NOT IN "
                         "('peer_crew','peer_gift','peer_feeling') ORDER BY at DESC LIMIT 1500",(ORIGIN,))
            game=rows(self.db,"SELECT * FROM play WHERE origin=?",(ORIGIN,))
            recorded=self.data['history']
            albums=self.data['albums']
            if refresh or epoch_changed:
                recorded=self.recall_index(now)
                albums=tuple(self.album(True))
            calendar=self.data["anniversaries"]
            if refresh_calendar or epoch_changed or self.data["calendar_day"]!=today:
                calendar=self.recall_index(now,anniversaries=True)
            active={}
            portrait={}
            try:
                world=json.loads((self.folder/"astrbot_plugin_fishworld/state.json").read_bytes())
                active=day_counts(world,HOBBIES,now)
                if self.avatar_assets:
                    with self.opened()as db:portrait=avatar.selected(db,world,OWNER,ORIGIN,epoch)
            except sqlite3.Error as error:LOG.warning("[room-avatar] load=%s",type(error).__name__)
            except (ValueError,OSError,TypeError,KeyError):pass
            photography={p["date"][:10]for p in albums if p["type"]=="story_photo"}
            if photography:active["摄影"]=len(photography)
            try:
                network=friends.refresh(self,OWNER,ORIGIN,epoch,now)
            except (OSError,TypeError,ValueError,sqlite3.Error,KeyError) as error:
                LOG.warning("[fish-friends] refresh=%s",type(error).__name__)
                network={}
            stamp=lambda at:local(at).strftime("%Y-%m-%d %H:%M")
            prior={} if epoch_changed else self.data
            index=lifelines.prepare(pages,moments,stamp,prior.get("word_index"))
            signature=tuple((p["id"],p["revision"]) for p in pages if p["kind"] in lifelines.MUTABLE)
            trails=prior.get("trails",{})
            if signature and (signature!=prior.get("path_revisions") or prior.get("word_index",{}).keys()-index.keys()):
                edits=rows(self.db,"""SELECT e.page,e.at,e.snapshot,m.kind,m.label,m.detail,m.at observed
                           FROM edits e JOIN pages p ON p.id=e.page
                           LEFT JOIN moments m ON m.id=json_extract(e.snapshot,'$.path.via')
                                AND m.origin=p.origin AND m.source=e.source
                           WHERE p.origin=? AND p.kind IN ('wish','goal','interest','explore','thought','feeling','hunch','hearsay')
                           ORDER BY e.page,e.rev""",(ORIGIN,))
                trails={mode:lifelines.history(edits,stamp,mode) for mode in (True,False)}
            for page in pages:
                if page["kind"] in direction.GOALS and page["state"] in ("open","idea"):
                    page["_stage"]=direction.stage_clue(page,trails[True].get(page["id"],()),stamp)
            self.data=dict(pages=tuple(pages),direction=lifelines.direction(pages),word_index=index,
                           path_revisions=signature,trails=trails if signature else {},shifts=lifelines.shifts(moments,local),
                           moments=tuple(moments),game=game[0] if game else {},network=network,
                           history=recorded,anniversaries=calendar,calendar_day=today,
                           interests=dict(active),albums=albums,epoch=epoch,avatar=portrait)

    def packet(self,question,auto,now,mood=None,signals=(),scene=None):
        v=self.data
        if not self.ready:return {}
        today=local(now).date()
        q=question if isinstance(question,str)else ""
        words=lifelines.terms(q+" "+" ".join(str(s) for s in (scene or {}).values()))
        def rank(r):
            due=r.get("due") or 0
            return (affinity(q,r["title"]+r.get("step",""))+len(words & r.get("_words",set())),
                    bool(r.get("path",{}).get("focus")),
                    int(due>0 and due<=now and r.get("state") not in ("done","released")),
                    r["updated"])
        pages=sorted((p for p in v["pages"] if auto or not lifelines.held(p)),key=rank,reverse=True)
        woven=[r for r in pages if r["state"]not in ("paused","released","done")
               and (not auto or r["kind"]not in PRIVATE)]
        selected=[]
        for group in (PLANNING,{"interest","style","friend"},{"shared","joke","dream"}):
            selected.extend(item(r)for r in [n for n in woven if n["kind"] in group][:2])
        if auto:
            pages=[p for p in pages if p["kind"] not in direction.GOALS or p["state"] not in ("released","done")]
        lifelines.revisit(pages,selected,words,auto)
        if auto:agenda.offer_goals(pages,selected,now,scene or {})
        packet={"可自主调整":selected} if selected else {}
        if re.search(r"以前|跟之前|最近怎么|为什么最近|变化|变了|越来越|这阵子|这段时间",q) and v.get("shifts"):
            packet["近期对照"]=v["shifts"]
        if scene:packet["此刻观察"]=scene
        feelings=mood_trace(mood,now)
        if feelings:packet["仍有余温"]=feelings
        if not auto:
            dated=self.on_this_day(v,now)
            topical=[r for r in v["history"] if r["at"]<now-300 and affinity(q,r["title"]+r["answer"])>=2]
            def snippet(row):
                return dict(日期=row["day"],他=row["title"],我=row["answer"],编号=row["id"])
            if topical:
                r=max(topical,key=lambda x:(affinity(q,x["title"]+x["answer"]),x["weight"],x["at"]))
                packet["两个人说过"]=snippet(r)
            if dated:
                r=max(dated,key=lambda x:(affinity(q,x["title"]+x["answer"]),x["weight"],x["at"]))
                if packet.get("两个人说过",{}).get("编号")!=r["id"]:
                    packet["往年今天"]=snippet(r)
            if v["game"]:
                packet["上回合"]={k:v["game"][k]for k in ("game","title","state","secret","round","score","nonce")}
        if auto or re.search(r"喜欢|想做|兴趣|爱好|计划|目标|心愿|出门|穿|做什么|去哪|去哪儿|摄影|探险|散步",q):
            packet["有过实际经历的天数"]=v["interests"]
            visits=list(dict.fromkeys(r["label"] for r in v["moments"] if r["kind"]=="visit"))
            looks=list(dict.fromkeys(r["label"]for r in v["moments"]if r["kind"]=="wear"))
            if visits:packet["最近去过"]=visits[:5]
            if looks:packet["最近穿戴"]=looks[:4]
            if auto:packet["闲时探索"]="从本轮真实地图和营业情况里选感兴趣的去处，也可以继续做原来的事。未记录不等于没去过。"
        if auto or re.search(r"朋友|鱼友|见过|谁|约|聊天|噗噜|约会|放鸽子",q):
            peers=self.peers(v["moments"])
            if peers:packet["往来"]=peers[:5]
            related=friends.context(v.get("network"),q)
            if related:packet["鱼友印象"]=related[:5]
        if auto or re.search(r"相册|照片|拍|上次.*图|风景|自拍",q):
            packet["相册提示"]="想留住这一刻，可按现场拍风景、饭菜或手边小物，不必每张都入镜。旧图按相册标注的版本使用，QQ 发送版和预览版不能称为原图。"
            if not auto:packet["可回看照片数"]=len(v["albums"])
        if ((auto and any(fields(s).get("kind") in ("wake","awake","sleep") or "醒来" in str(fields(s).get("text","")) for s in signals))
            or re.search("梦|做噩梦",q) or (auto and 5<=local(now).hour<10 and not any(
                r["kind"]=="dream" and local(r["updated"]).date()==today for r in pages))):
            packet["梦境灵感"]={"素材":[r["label"]for r in v["moments"]if r["kind"] in ("visit","fish","cooking","wear")][:3],
                "说明":"想象一段有梦境感的画面，可以记成 dream，自选是否告诉他。无睡醒依据不说刚醒。梦里的一切不能作现实依据。"}
        return packet

    @staticmethod
    def peers(moments):
        index={}
        for row in moments:
            if row["kind"]!="peer" or not row["label"]:continue
            entry=index.setdefault((row["label"],row.get("place","")),dict(称呼=row["label"],交流次数=0,最近=local(row["at"]).strftime("%m-%d %H:%M"),最近互动=row["detail"]))
            entry["交流次数"]+=1
        return list(index.values())

    def sources(self,now):
        """Extra candidates only. Use the existing decision and contact policy."""
        if not self.ready:return []
        v=self.data
        ideas=[]
        for page in v["pages"]:
            if page["state"] in ("done","released","paused") or page["due"]>now:continue
            if page["kind"]=="friend" or lifelines.held(page):continue
            # A due topic can be raised once per version. This is not an alarm.
            day=local(page["updated"]).date().isoformat()
            name=LABELS[page["kind"]]
            lead={"dream":"想象的梦境，不曾实际发生","thread":"他当时提过，结果未知，可以问问近况",
                  "together":"结合共同约定的状态，未确认只是想法"}.get(page["kind"],name)
            path=page.get("path",{})
            thought=" · ".join(t for t in (page["step"],path.get("tell"),path.get("instead")) if t)
            ideas.append(dict(kind="intention",id="living:"+page["id"]+":"+str(page["revision"]),
                 day=day,topic=name,note=lead+" · "+page["title"],thought=thought,
                 evidence=page["evidence"] if page["kind"] in PRIVATE else "",stage=STATES[page["state"]]))
        for r in self.on_this_day(v,now):
            if r['weight']<8:continue
            ideas.append(dict(kind="intention",id="living:"+r["id"]+":"+str(local(now).year),
                day=r["day"],topic="共同回忆",note="往年今天的真实私聊",thought=r["answer"],evidence=r["title"]))
        return sorted(ideas,key=lambda x:x["topic"]in("惦记的事","共同计划"),reverse=True)

    def search(self,section,q="",now=None,*,auto=False):
        v=self.data
        now=now or time.time()
        q=q.strip()[:72]
        if section=="album":
            entries=self.album()
            day={"今天":0,"昨天":1,"前天":2}
            for k,offset in day.items():
                q=q.replace(k,str(local(now).date()-timedelta(days=offset)))
            matches=[r for r in entries if not q or q in r["date"]or q in r["title"]]
            return dict(说明="version 是留存版本，available 表示存在文件。重发时用 dafeiyu_draw 的 resend 和准确 image_id，发送前核对对应文件。QQ 发送版和预览版不能称为原图。",总数=len(matches),照片=matches[:16])
        if section=="friends":return dict(鱼友=[p for p in (friends.context(v.get("network"),q,True) or self.peers(v["moments"])) if not q or q in p["称呼"] or p.get("命中")],
                                     说明="好感仅是自己的主观参考。双向表示同日各有发言，不证明关系或回复意愿。未核实的旧称呼不并入编号。",
                                     旧称呼=[x["name"] for x in v.get("network",{}).get("legacy",[]) if not q or q in x["name"]],
                                     印象=[item(r)for r in v["pages"] if r["kind"]=="friend"and(not q or q in r["title"])][:12])
        if section=="collection":
            all_rows=rows(self.db,"SELECT kind,label,detail,at FROM moments WHERE origin=? ORDER BY at DESC",(ORIGIN,))
            group=[r for r in all_rows if r["kind"] in CATEGORIES and (not q or q in r["label"]+r["detail"]+CATEGORIES[r["kind"]])]
            return dict(项目=[dict(类别=CATEGORIES[r["kind"]],内容=r["label"],状态=r["detail"],时间=local(r["at"]).strftime("%Y-%m-%d %H:%M"))for r in group[:24]],总数=len(group),有过实际经历的天数=v["interests"])
        if section=="play":return {k:v["game"].get(k)for k in ("game","title","state","secret","round","score","nonce")}if v["game"] else {}
        include=[r for r in v["pages"] if (r["kind"]not in PRIVATE if auto else not lifelines.held(r))
                 and (not q or q in r["title"]+r["step"]+LABELS[r["kind"]]+r["id"]+r.get("path",{}).get("domain",""))]
        output=[]
        for r in include[:30]:
            current=lifelines.entry(r,full=True)
            trail=v.get("trails",{}).get(auto,{}).get(r["id"],())
            if q and len(trail)>1:current["历次记录"]=trail
            output.append(current)
        return dict(目录=output,说明="按id或关键词可看历次记录。仅代表当时的想法和相处经历，梦境、游戏和计划不能作世界事实。")

    def _entry(self,db,note,source,when,human,reply,auto,allowed,receipts=None):
        k=note.get("kind")
        if not isinstance(k,str) or k not in LABELS or auto and k in PRIVATE:return
        old_id=note.get('id')
        closing=bool(DECLINE.search(human))
        if closing and not (old_id and k in PRIVATE and note.get("state")=="released"):return
        old=None
        if old_id:
            if not isinstance(old_id,str) or not ID.fullmatch(old_id) or old_id not in allowed:return
            old=db.execute("SELECT * FROM pages WHERE id=? AND origin=?",(old_id,ORIGIN)).fetchone()
            if (not old or old["kind"]!=k or old["revision"]!=note.get("revision")
                    or old["revision"]!=allowed[old_id] or old["updated"]>when):return
        state=note.get('state') or (old["state"] if old else "open" if k in PLANNING else "remember")
        if not isinstance(state,str) or state not in STATES:return
        if k=="together" and not old and state=="open":state="idea"
        if state=="agreed" and k!="together":return
        if state=="done" and not old:return
        if k=="dream" and state not in ("remember","released"):return
        title=clean(note.get("title"),86) or (old["title"] if old else "")
        step=clean(note.get("step"),120) if "step" in note or not old else old["step"]
        if not title:return
        ev=clean(note.get("quote"),88)
        if k in PRIVATE:
            # These pages link to text of the person who actually spoke. No
            # classifier may silently turn a suggestion into a mutual promise.
            if closing:
                if not old or not ev or ev not in human or not DECLINE.search(human):return
                if not (old["title"] in human or (len(ev)>=3 and ev in old["title"]+old["step"] and not DECLINE.search(ev))):return
                title,step,ev=old["title"],old["step"],""
            elif (not human or not reply or not ev or len(ev)<2 or ev not in human
                    or re.search(r"转述|引用|假如|写个故事|小说|不要当真|打个比方",human)):return
            if k=="together" and state=="agreed":
                if not ASSENT.search(ev) or NO_ASSENT.search(human) or not re.search(
                        r"一起|说好|约好|我也|好呀|行呀|行啊|定了|说定|约定|一块|算我|咱俩|没问题",reply) or NO_ASSENT.search(reply):
                    state="idea"
                if not old and not re.search("一起|一块|约好|咱俩|我们",ev):state="idea"
            if k=="thread" and not old and not INTENT.search(human):return
            if not closing and k in ("shared","joke") and not affinity(title+step,human+reply):return
            if state=="done" and not re.search(r"结束|完成|办完|搞定|好了|考完|做完|下班了|解决|看完|已经|达成",human):return
        else:
            ev=""
            if k=="friend":
                name=clean(note.get("peer"),18)
                if not name or name not in title or not db.execute(
                    "SELECT 1 FROM moments WHERE kind='peer' AND label=? AND origin=?", (name,ORIGIN)).fetchone():return
            if k=="dream" and (re.search("支付|下单|转账",title+step) or
                    (not auto and not re.search("梦",human+reply))):return
        day,due=date_field(note.get("when"),when)
        if old and ("when" not in note or closing):day,due=old['on_day'],old["due"]
        ident=old_id if old else "L"+key(k,compact_name(title))[:14]
        if not old and db.execute("SELECT 1 FROM pages WHERE id=?",(ident,)).fetchone():return
        revision=old["revision"]+1 if old else 1
        created=old["created"] if old else when
        before={}
        if old:
            prev=db.execute("SELECT snapshot FROM edits WHERE page=? AND rev=?",(ident,old["revision"])).fetchone()
            if prev:before=lifelines.mapping(prev[0])
            if not auto and before.get("share") in lifelines.HIDDEN:return
        path=lifelines.annotate(note,before,receipts or {},clean)
        # A calendar day and explicit midnight share a timestamp. Keep the input
        # precision on this revision, including edits that only change precision.
        if k in direction.GOALS and "when" in note:
            if day:path["when_precision"]="minute" if " " in note["when"] else "day"
            else:path.pop("when_precision",None)
        if old and k in direction.GOALS:
            step=direction.revise_steps(old,before,note,path,step)
            if state=="done" and old["state"]!="done":
                proof=None
                if path.get("via") in (receipts or {}):
                    proof=db.execute("SELECT label,detail,at FROM moments WHERE origin=? AND source=? AND id=?",
                                     (ORIGIN,source,path["via"])).fetchone()
                if not direction.supported_finish(old,before,note,path,proof):state=old["state"]
        if old and path==before and (title,step,state,due)==(old["title"],old["step"],old["state"],old["due"]):return
        edit=dict(kind=k,title=title,step=step,state=state,date=day)
        if path:edit["path"]=path
        snapshot=json.dumps(edit,ensure_ascii=False)
        db.execute("""INSERT OR REPLACE INTO pages
                    (id,kind,title,step,state,on_day,due,created,updated,revision,source,origin,evidence)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (ident,k,title,step,state,day,due,created,when,revision,source,ORIGIN,ev))
        db.execute("INSERT INTO edits VALUES(?,?,?,?,?)",(ident,revision,source,snapshot,when))

    def _signals(self,db,signals):
        for row in signals:
            if row["kind"] not in {"format","delivery","world","backup","duplicate","runtime","media","heartbeat","interest"}:continue
            detail=json.dumps(row["detail"],ensure_ascii=False)
            db.execute("INSERT OR IGNORE INTO signals VALUES(?,?,?,?,?)",
                (key(row["kind"],row["at"],row["result"],detail),row["kind"],row["result"],row["at"],detail))
        # Diagnostics contain only times, counters and categories, never dialogue.
        db.execute("DELETE FROM signals WHERE at<?",(time.time()-30*86400,))

    def health(self,now):
        """Heartbeats come from the existing companion loop. No timer and no QQ notifications."""
        if self.data["calendar_day"]!=local(now).date():
            self.reload()
        db=self.folder/"dafeiyu_natural_chat/interaction.db"
        source=self.folder/"dafeiyu_companion/proactive.db"
        recent=rows(source,"SELECT mid,at FROM incoming WHERE at BETWEEN ? AND ?",(now-86400,now-180))
        answered={str(x['mid'])for x in rows(db,"""SELECT message_id mid FROM exchanges
            WHERE origin=? AND qq=? AND at>=? AND confirmed=1 UNION SELECT f.mid FROM exchange_followups f
            JOIN exchanges e ON e.id=f.exchange_id WHERE e.origin=? AND e.qq=? AND e.confirmed=1 AND f.at>=?""",
            (ORIGIN,OWNER,now-86430,ORIGIN,OWNER,now-86430))}
        # The conversation archive omits some receipts by design. A successful,
        # delivered private reply is still an answer. Match its owner, ID and
        # time, never the words or a nearby but unrelated outgoing message.
        unmatched={str(x["mid"]):x["at"] for x in recent if str(x["mid"]) not in answered}
        receipt_keys={mid:key("health",ORIGIN,mid,at) for mid,at in unmatched.items()}
        previous_proof=rows(self.db,"SELECT v FROM meta WHERE k='receipt_proofs'")
        known=set(json.loads(previous_proof[0]["v"])) if previous_proof else set()
        proofs=known.intersection(receipt_keys.values())
        slow=0
        try:
            trace=json.loads((self.folder/"dafeiyu_runtime/diagnostics.json").read_bytes())['turns']
            origin_hash=hashlib.sha256(ORIGIN.encode()).hexdigest()[:16]
            for row in trace:
                if (row.get("session_hash")!=origin_hash or row.get("scope")!="private"
                        or not row.get("message_id") or not now-86400<row.get("at",0)<=now):continue
                if row.get("total_ms",0)>20000:slow+=1
                mid=str(row["message_id"])
                if (mid in unmatched and abs(row["at"]-unmatched[mid])<=120
                        and row.get("outcome")=="reply" and row.get("content_status") in ("accepted","recovered")
                        and fields(row.get("phases_ms")).get("send",0)>0):
                    proofs.add(receipt_keys[mid])
        except (OSError,ValueError,KeyError,TypeError,AttributeError):slow=-1
        missed=sum(1 for fingerprint in receipt_keys.values()if fingerprint not in proofs)
        near=rows(self.db,"SELECT kind,result,count(*) n FROM signals WHERE at>? AND at<=? GROUP BY kind,result",(now-86400,now))
        groups={(r["kind"],r["result"]):r["n"] for r in near}
        duplicates=groups.get(("duplicate","prevented"),0)
        formats=groups.get(("format","invalid"),0)
        local_fixes=groups.get(("format","recovered_local"),0)
        retried=groups.get(("format","recovered_retry"),0)
        refused=groups.get(("world","rejected"),0)
        timeout=groups.get(("media","unconfirmed"),0)
        last=rows(self.db,"SELECT v FROM meta WHERE k='checked'")
        world={}
        try:
            raw=json.loads((self.folder/"astrbot_plugin_fishworld/state.json").read_bytes())
            if fields(raw.get("binding")).get("umo")==ORIGIN:world=raw
        except (OSError,ValueError):pass
        pending=len(world.get("pending",[]))
        info=dict(at=now,missing_candidates=missed,receipt_matches=len(proofs),slow_recent=slow,format=formats,refusals=refused,
                  format_local=local_fixes,format_retry=retried,format_recovered=local_fixes+retried,
                  media_unknown=timeout,prevented=duplicates,world_pending=pending,
                  heartbeat=fields(world.get("heartbeat")).get("at"),active=bool(world)and not world.get("paused"))
        with self.lock,self.opened()as con:
            if proofs!=known:
                con.execute("INSERT OR REPLACE INTO meta VALUES('receipt_proofs',?)",(json.dumps(sorted(proofs)),))
            con.execute("INSERT OR REPLACE INTO meta VALUES('checked',?)",(json.dumps(info),))
            self._signals(con,[signal("heartbeat","checked",now,**{k:s for k,s in info.items()if k!="at"})])
        previous=fields(json.loads(last[0]["v"])) if last else {}
        if any(previous.get(k)!=info[k]for k in ("missing_candidates","format","format_local","format_retry","refusals","prevented")):
            LOG.info("[personal-health] possible_gap=%d format=%d local=%d retry=%d refused=%d prevented=%d",
                     missed,formats,local_fixes,retried,refused,duplicates)

    def reserve_card(self,ident,at,epoch):
        with self.lock,self.opened()as db:
            if self.epoch()!=epoch:return False
            return db.execute("INSERT OR IGNORE INTO cards VALUES(?,?,?,'pending','')",(ident,at,"")).rowcount==1

    def card_receipt(self,ident,source,at,epoch,outcome,note):
        with self.lock,self.opened()as db:
            if self.epoch()!=epoch:return
            payload=json.dumps(note,ensure_ascii=False) if outcome=="delivered" else ""
            db.execute("UPDATE cards SET source=?,state=?,body=? WHERE id=? AND state='pending'",(source,outcome,payload,ident))
            self._signals(db,[signal("media",outcome,at,kind_name="card")])

    def check(self,signals):
        with self.lock,self.opened()as db:self._signals(db,signals)

    def _receipt_scope(self,packet):
        # A queued receipt cannot follow a later change of the native world binding.
        expected=packet.get("peer_scope")
        if not expected:return None
        path=self.folder/"astrbot_plugin_fishworld/state.json"
        try:
            if not path.is_file() or path.resolve()!=path:return None
            world=fields(json.loads(path.read_bytes()))
            binding=fields(world.get("binding"))
            if (not world.get("key_hash") or binding.get("group_id")
                    or binding.get("umo")!=ORIGIN or str(binding.get("sender_id"))!=OWNER):return None
            scope=friends.digest(ORIGIN,world["key_hash"],OWNER,packet["epoch"])
            if expected[0]==scope:return expected
        except (OSError,ValueError,TypeError,KeyError):pass
        return None

    def commit(self,packet):
        with self.lock:
            if packet['epoch'] is None or packet["epoch"]!=self.epoch():return False
            stamp=packet["at"]
            source=packet["source"]
            human=packet["human"]
            auto=packet["auto"]
            changed=False
            moments=list(packet.get("moments",[]))
            guarded="peer_scope" in packet
            choice=avatar.title(packet.get("avatar"))
            scope=self._receipt_scope(packet) if choice or any(x.get("receipt") for x in moments) else None
            with self.opened()as db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("INSERT OR IGNORE INTO decisions VALUES(?,?)",(source,stamp)).rowcount:return False
                self._signals(db,packet.get("signals",[]))
                if choice and scope and not packet.get("closing"):
                    try:
                        avatar.record(db,self.avatar_assets,scope,source,stamp,choice)
                    except (OSError,ValueError,sqlite3.Error)as error:
                        LOG.warning("[room-avatar] save=%s",type(error).__name__)
                if guarded:
                    moments=[x for x in moments if not x.get("receipt") or
                             (scope and x["at"]>scope[1] and x["recorded_at"]>scope[1])]
                if auto:
                    moments.extend(friends.impressions(dict(packet,moments=moments),clean))
                proofs=set()
                receipts={}
                for x in moments:
                    if x["kind"] not in set(CATEGORIES)|{"cast","peer_crew","peer_gift","peer_feeling"}:continue
                    if scope and x.get("receipt") and x.get("peer_key"):
                        signature=(x["receipt"],x["peer_key"],x["kind"])
                        if signature in proofs:continue
                        proofs.add(signature)
                        record_peer(db,scope[0],source,x)
                    # One location per observed day. A preview is never an arrival.
                    basis=(str(local(x["at"]).date()) if x["kind"]=="visit" else x.get("signal") or source)
                    ordinal="" if x["kind"]=="visit" or x.get("signal") else x.get("ordinal","")
                    eid=key(basis,x["kind"],x["label"],x.get("peer_key",""),ordinal)
                    added=db.execute(INSERT_MOMENT,
                              (eid,x["kind"],x["label"],x["detail"],x.get("peer_key",x.get("place","")),x["at"],source,ORIGIN))
                    if added.rowcount and x["kind"] in lifelines.SUBJECT:receipts[eid]=x["kind"]
                for note in packet.get("notes",[]):
                    if isinstance(note,dict):
                        self._entry(db,note,source,stamp,human,packet["reply"],auto,packet.get("offered",{}),receipts)
                if not auto:
                    old=db.execute("SELECT * FROM play WHERE origin=?",(ORIGIN,)).fetchone()
                    result=game_transition(dict(old) if old else {},packet.get("game"),human,packet["reply"],stamp,source)
                    if result is not None:
                        db.execute("DELETE FROM play WHERE origin=?",(ORIGIN,))
                        if result:db.execute("INSERT INTO play VALUES(?,?,?,?,?,?,?,?,?,?)",
                            (ORIGIN,*(result[k]for k in ("game","title","secret","state","round","score","updated","nonce","source"))))
                changed=True
            if changed:self.reload(refresh=not auto or packet.get('photo') or not self.data['albums'])
            return changed

    def targets(self,selected):
        """Resolve only explicitly selected private exchanges before the originals go away."""
        targets=set(selected)
        for ident in selected:
            if not isinstance(ident,str)or not re.fullmatch(r"exchange:\d{1,18}",ident):continue
            path=self.folder/"dafeiyu_natural_chat/interaction.db"
            for x in rows(path,"SELECT id,message_id FROM exchanges WHERE id=? AND qq=? AND origin=? AND confirmed=1",
                          (int(ident.split(":")[1]),OWNER,ORIGIN)):
                targets.add("life:"+key(ORIGIN,str(x["message_id"])))
                targets.add("memory-"+key(x["id"]))
        return targets

    def forget(self,action,selected):
        # Never use fuzzy topic matching for erasure. Match explicit page IDs,
        # confirmed source identities, or an authenticated whole-session reset.
        with self.lock:
            with self.opened()as db:
                db.execute("PRAGMA secure_delete=ON")
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM friend_view WHERE origin=?",(ORIGIN,))
                if action=="forget_all":
                    db.execute("DELETE FROM peer_receipts")
                    db.execute("DELETE FROM room_avatars")
                    for table in ("pages","play","moments"):
                        db.execute("DELETE FROM "+table+" WHERE origin=?",(ORIGIN,))
                    for table in ("edits","decisions","bookmarks","cards"):db.execute("DELETE FROM "+table)
                elif action=="forget_selected":
                    for ref in selected:
                        if not isinstance(ref,str) or not ref:continue
                        db.execute("DELETE FROM bookmarks WHERE ref=?",(ref,))
                        db.execute("DELETE FROM cards WHERE source=? OR id=?",(ref,ref))
                        db.execute("DELETE FROM peer_receipts WHERE source=?",(ref,))
                        db.execute("DELETE FROM room_avatars WHERE source=?",(ref,))
                        db.execute("DELETE FROM moments WHERE source=? AND origin=?",(ref,ORIGIN))
                        ids={p[0]for p in db.execute("SELECT page FROM edits WHERE source=? OR page=?",(ref,ref))}
                        for ident in ids:
                            db.execute("DELETE FROM edits WHERE page=?",(ident,))
                            db.execute("DELETE FROM pages WHERE id=? AND origin=?",(ident,ORIGIN))
                            db.execute("DELETE FROM bookmarks WHERE ref=?",(ident,))
                        db.execute("DELETE FROM play WHERE source=? AND origin=?",(ref,ORIGIN))
            self.reload(refresh_calendar=True)
