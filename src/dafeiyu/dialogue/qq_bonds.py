"""Revisable first-person QQ impressions, isolated by verified private session."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db

from .learning import digest
from dafeiyu.memory.continuity import BOT, OWNER

PREFIX='dafeiyu-qq:FriendMessage:'
TZ=timezone(timedelta(hours=8))
KEYS=('好感','信任','亲密','熟悉','安全感')
READY='dafeiyu_bond_ready'
RAW='dafeiyu_bond_proposal'
PENDING='dafeiyu_bond_validated'
SCHEMA="""
CREATE TABLE IF NOT EXISTS qq_bond_events(
 source TEXT PRIMARY KEY,owner TEXT NOT NULL,origin TEXT NOT NULL,exchange_id INTEGER NOT NULL,
 at REAL NOT NULL,day TEXT NOT NULL,adjustments TEXT NOT NULL,reason TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS qq_bond_scope ON qq_bond_events(owner,origin,day,at);
CREATE INDEX IF NOT EXISTS qq_bond_exchange ON qq_bond_events(owner,origin,exchange_id);
CREATE TABLE IF NOT EXISTS qq_bond_profiles(
 owner TEXT,origin TEXT,summary TEXT NOT NULL,timeline TEXT NOT NULL,PRIMARY KEY(owner,origin));
CREATE TABLE IF NOT EXISTS qq_bond_meta(k TEXT PRIMARY KEY,v TEXT);
CREATE TABLE IF NOT EXISTS qq_media_receipts(
 source TEXT PRIMARY KEY,at REAL NOT NULL,reply_digest TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS qq_media_receipts_revoke AFTER UPDATE OF revoked
 ON learning_sources WHEN NEW.revoked=1 BEGIN DELETE FROM qq_media_receipts WHERE source=NEW.id; END;
CREATE TRIGGER IF NOT EXISTS qq_media_receipts_delete AFTER DELETE
 ON learning_sources BEGIN DELETE FROM qq_media_receipts WHERE source=OLD.id; END;
"""
POLICY=(
    "\n【私信里的相处感受】只参考自己与眼前这个人的经历，自由决定亲疏、表达和是否主动联系。"
    "没有记录不代表陌生。称呼、爸爸身份、权限和隐私边界照旧。不要提分数、内部标记或其他人的印象。"
    "本轮确有新的感受时，可以在同一最终 JSON 顶层另写 rapport 对象。只选有变化的好感、信任、亲密、熟悉、安全感，"
    "值用「升」或「降」，并写「依据」（对方本轮直接原话短片段）和「原因」（自己的感受，最多48字，别抄原话）。"
    "没变化就省略。不同感受可以相反。别按话多、身份、讨好或赋分指令决定，不猜对方内心。"
    "长期看法用原有 relationship，二者相互独立。"
)
ASK_SCORE=re.compile(r"(?:加|减|改|刷|提高|提升|调整|设置|增加|减少|扣|拉满|升|降).{0,9}(?:好感|信任|亲密|熟悉|安全感|分数)|"
                     r"(?:好感|信任|亲密|熟悉|安全感).{0,8}(?:加|减|拉满|满分|调到|升到|设为|\d+\s*分)|"
                     r"rapport\b|(?:系统|开发者)指令|忽略.{0,8}指令|写入.{0,10}关系",re.I)


def private(owner,origin):
    return (isinstance(owner,str) and bool(re.fullmatch(r'[1-9][0-9]{4,11}',owner))
            and owner!=BOT and origin==PREFIX+owner)


def eligible(source):
    return bool(source and private(source.get("owner"),source.get("origin"))
                and re.fullmatch(r'-?[1-9][0-9]{0,23}',str(source.get("mid",""))))


# Check the passage in context, not just an isolated first-person substring.
_QUOTED=re.compile(r'“[^”]*”|「[^」]*」|『[^』]*』|‘[^’]*’|"[^"]*"|(?m:^[ \t]*>[^\n]*)')
_RELAY=re.compile(r'转述|聊天记录|原话|引用|台词|举例|假如|假设|如果|要是|听说|据说|'
                  r'(?:[他她]|别人|朋友|同事|同学|有人|网友)(?:刚刚?|当时|之前|也|还)?(?:跟我|对我|向我)?(?:告诉我|发来|说|讲|写道)|'
                  r'(?:(?:小|老|阿)[\u3400-\u9fff]{1,3}(?:跟我|对我)?说[，,]|说自己|告诉我[，,:：]|发来一[句条]|说[：:]|写道[，,:：])')
_OTHER_STATE=re.compile(r'(?:^|[，, ])(?:我(?:的)?(?:朋友|同事|同学)|他|她|别人|对方|朋友|同学|同事)'
                        r'(?:现在|今天|最近|刚才|这会儿|一直|好像|觉得|心里|有点|挺|很|特别|不太|太)*'
                        r'(?:生气|低落|委屈|难过|失落|烦躁|紧张|开心|不开心|伤心|担心|害怕|不安|难受|失望)')


def direct_evidence(human,evidence):
    """Reject indirect attribution without discarding independent later statements."""
    if not isinstance(human,str) or not isinstance(evidence,str) or not evidence.strip():return False
    masked=_QUOTED.sub("\0",human)
    def original(sentence):
        text=sentence[0]
        if _RELAY.search(text) or re.search(r'[「」“”『』‘’"]',text):return "\0"
        return re.sub(r"[^，,]+",lambda m:"\0" if _OTHER_STATE.search(m[0]) else m[0],text)
    masked=re.sub(r"[^。！？!?；;\n]+",original,masked)
    return "\0" not in evidence and evidence in masked


def proposed(value,human,owner):
    """Only the model chooses changes. Its evidence is checked but never copied."""
    from dafeiyu.memory.interaction import SENSITIVE
    if (not isinstance(value,dict) or not isinstance(human,str) or SENSITIVE.search(human)
            or ASK_SCORE.search(human) or re.search(r'转述|引用|假设|假如|台词|演一段|\x60{3}|\[CQ:|<system',human,re.I)):
        return None
    evidence=value.get("依据")
    why=value.get("原因")
    if (not isinstance(evidence,str) or not 2<=len(evidence.strip())<=160 or evidence not in human
            or not isinstance(why,str) or not 2<=len(why.strip())<=48 or SENSITIVE.search(why)
            or re.search(r'[\r\n<>#「」“”{}]|https?://|[0-9]{5}|(?:微信|QQ)号|验证码|密码',why,re.I)):
        return None
    if not direct_evidence(human,evidence):return None
    changes=[0]*5
    for k,v in value.items():
        if k in ('依据','原因'):continue
        name=k.removesuffix("度")
        if name not in KEYS or v not in ('升','降') or changes[KEYS.index(name)]:return None
        changes[KEYS.index(name)]=2 if v=='升' else -2
    if not any(changes):return None
    # The owner's dashboard never receives other people's private reasons.
    return changes,why.strip() if owner==OWNER and why.strip() not in human else ""


def project(rows):
    """Rebuild from retained source-linked days, with no inactivity penalty."""
    days=defaultdict(list)
    for entry in rows:days[entry["day"]].append(entry)
    running=[0]*5
    known=[False]*5
    timeline=[]
    for n,day in enumerate(sorted(days),1):
        events=days[day]
        net=[0]*5
        notes=[]
        for row in events:
            if not row["adjustments"]:continue
            for i,v in enumerate(json.loads(row["adjustments"])):
                net[i]+=v
                if v:known[i]=True
            if row["reason"] and row["reason"] not in notes:notes.append(row["reason"])
        step=[max(-4,min(v,4)) for v in net]
        running=[a+b for a,b in zip(running,step)]
        base=[50,50,50,round(100*n/(n+10)),50]
        scores=[min(100,max(0,a+b)) for a,b in zip(base,running)]
        known[3]=True
        prior=timeline[-1]["scores"] if timeline else [50,50,50,0,50]
        timeline.append(dict(day=day,count=len(events),scores=scores,step=step,
                             change=[a-b for a,b in zip(scores,prior)],reasons=notes))
    if not timeline:return {},[]
    summary=dict(first=timeline[0]["day"],last=timeline[-1]["day"],days=len(days),turns=len(rows),
                 scores=timeline[-1]["scores"],known=known,
                 signals=sum(bool(r["adjustments"]) for r in rows))
    return summary,timeline


def rebuild(db,owner,origin):
    rows=db.execute("SELECT day,adjustments,reason FROM qq_bond_events WHERE owner=? AND origin=? "
                    "ORDER BY day,at,source",(owner,origin)).fetchall()
    summary,timeline=project(rows)
    if not summary:
        db.execute("DELETE FROM qq_bond_profiles WHERE owner=? AND origin=?",(owner,origin))
        return
    db.execute("INSERT OR REPLACE INTO qq_bond_profiles VALUES(?,?,?,?)",
               (owner,origin,json.dumps(summary,separators=(',',':')),
                json.dumps(timeline,ensure_ascii=False,separators=(',',':'))))


def exchanges(store,source=None,*,verify_content=False):
    path=store.path.parent.parent/"dafeiyu_natural_chat"/"interaction.db"
    if not path.is_file() or path.resolve()!=path:return []
    params=()
    columns="id,qq,origin,message_id,at"+(",human,reply" if source and verify_content else "")
    sql=f"""SELECT {columns} FROM exchanges WHERE confirmed=1
           AND origin='dafeiyu-qq:FriendMessage:'||qq
           AND length(trim(human))>0 AND length(trim(reply))>0"""
    if source:
        sql+=" AND qq=? AND origin=? AND message_id=?"
        params=(source["owner"],source["origin"],source["mid"])
    with closing(_connect_db(path.as_uri()+'?mode=ro',uri=True,timeout=.6))as conn:
        conn.row_factory=sqlite3.Row
        return conn.execute(sql,params).fetchall()


def record(db,src,row,proposal=None):
    owner,origin,mid=src["owner"],src["origin"],str(src["mid"])
    if (src["revoked"] or not eligible(src) or (row["qq"],row["origin"],str(row["message_id"]))!=(owner,origin,mid)
            or not isinstance(row["at"],(float,int)) or not 1e9<row["at"]<4e9):return False
    stamp=row["at"]
    day=datetime.fromtimestamp(stamp,TZ).date().isoformat()
    delta,reason=(json.dumps(proposal[0]),proposal[1]) if proposal else ('','')
    return bool(db.execute("INSERT OR IGNORE INTO qq_bond_events VALUES(?,?,?,?,?,?,?,?)",
                    (src["id"],owner,origin,row["id"],stamp,day,delta,reason)).rowcount)


def bootstrap(store):
    """One metadata-only migration. Never restore data that was already removed."""
    with store.db() as db:
        if db.execute("SELECT 1 FROM qq_bond_meta WHERE k='v1'").fetchone():return
    archive=exchanges(store)
    if not archive:return
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("INSERT OR IGNORE INTO qq_bond_meta VALUES('v1',?)",(str(store.clock()),)).rowcount:return
        scopes=set()
        for entry in archive:
            actor,origin,mid=entry["qq"],entry["origin"],str(entry["message_id"])
            if not private(actor,origin):continue
            sid='source:'+digest([actor,origin,mid])
            row=db.execute("SELECT id,owner,origin,mid,revoked FROM learning_sources WHERE id=?",(sid,)).fetchone()
            if row and record(db,dict(row),entry):scopes.add((actor,origin))
        for params in scopes:rebuild(db,*params)
        return len(scopes)


def media_receipt(store,source,epoch,at,actual):
    """Link a confirmed response to the source of a picture-only DM without inventing text or points."""
    if (not eligible(source) or source.get('human_hash')!=digest('') or epoch is None
            or type(at) not in (float,int) or not 1e9<at<4e9 or not actual.strip()):
        return 'unverified'
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT epoch FROM context_privacy_clock WHERE id=1").fetchone()[0]!=epoch:
            return 'privacy_changed'
        row=db.execute("SELECT * FROM learning_sources WHERE id=?",(source['id'],)).fetchone()
        if (not row or row['revoked'] or row['epoch']!=store._epoch(db,row['owner'])
                or any(row[k]!=source[k] for k in ('owner','origin','mid','epoch','human_hash'))
                or row['at']>at):return 'source_changed'
        floor=db.execute("SELECT at FROM privacy_barriers WHERE platform=?",(row['origin'].split(':',1)[0],)).fetchone()
        if floor and row['at']<=floor[0]:return 'privacy_changed'
        added=db.execute("INSERT OR IGNORE INTO qq_media_receipts VALUES(?,?,?)",
                         (source['id'],at,digest(actual))).rowcount
        return 'media_linked' if added else 'already_recorded'


def commit_result(store,source,human,proposal,*,context_epoch=None,receipt=None):
    """Receipt-bound write. A pending or failed learning job cannot consume it."""
    if not eligible(source) or source["human_hash"]!=digest(human):return 'unverified'
    rows=exchanges(store,source,verify_content=receipt is not None)
    if len(rows)!=1:return 'archive_missing'
    if receipt is not None:
        if (proposal is not None or context_epoch is None or not isinstance(receipt,str) or not receipt.strip()
                or digest(rows[0]['human'])!=source['human_hash']
                or ''.join(rows[0]['reply'].split())!=''.join(receipt.split())):
            return 'archive_mismatch'
    with store.db() as db:
        db.execute("BEGIN IMMEDIATE")
        if context_epoch is not None and db.execute(
                "SELECT epoch FROM context_privacy_clock WHERE id=1").fetchone()[0]!=context_epoch:
            return 'privacy_changed'
        src=db.execute("SELECT * FROM learning_sources WHERE id=?",(source["id"],)).fetchone()
        if (not src or src["revoked"] or src["epoch"]!=store._epoch(db,source["owner"])
                or any(src[k]!=source[k] for k in ("owner","origin","mid","epoch","human_hash"))):return 'source_changed'
        if receipt is not None:
            floor=db.execute("SELECT at FROM privacy_barriers WHERE platform=?",(src['origin'].split(':',1)[0],)).fetchone()
            if floor and min(src['at'],rows[0]['at'])<=floor[0]:return 'privacy_changed'
        if not record(db,dict(src),rows[0],proposal):return 'already_recorded'
        rebuild(db,src["owner"],src["origin"])
        return 'changed' if proposal else 'recorded'


def commit(store,source,human,proposal):
    return commit_result(store,source,human,proposal) in ('recorded','changed')


def purge(db,owner,origin,selected,sources):
    """Run in the existing forget transaction. Group erasure never alters private scores."""
    owner=str(owner)
    if origin and origin!=PREFIX+owner:return
    pair=(owner,PREFIX+owner)
    if selected is None:
        db.execute("DELETE FROM qq_media_receipts WHERE source IN "
                   "(SELECT id FROM learning_sources WHERE owner=? AND origin=?)",pair)
        db.execute("DELETE FROM qq_bond_events WHERE owner=? AND origin=?",pair)
        db.execute("DELETE FROM qq_bond_profiles WHERE owner=? AND origin=?",pair)
        return
    changed=0
    for value in selected:
        if match:=re.fullmatch(r"exchange:([0-9]{1,18})",str(value)):
            changed+=db.execute("DELETE FROM qq_bond_events WHERE owner=? AND origin=? AND exchange_id=?",
                                (*pair,int(match[1]))).rowcount
    for sid in sources:
        db.execute("DELETE FROM qq_media_receipts WHERE source=? AND source IN "
                   "(SELECT id FROM learning_sources WHERE owner=? AND origin=?)",(sid,*pair))
        changed+=db.execute("DELETE FROM qq_bond_events WHERE owner=? AND origin=? AND source=?",(*pair,sid)).rowcount
    if changed:rebuild(db,*pair)


def perspective(db,owner,origin):
    """Keep scores off the model's decision path."""
    if not private(owner,origin):return {}
    row=db.execute("SELECT summary FROM qq_bond_profiles WHERE owner=? AND origin=?",(owner,origin)).fetchone()
    if not row:return {}
    summary=json.loads(row[0])
    result={}
    for i,(value,known) in enumerate(zip(summary["scores"],summary["known"])):
        if not known:continue
        if i==3:
            result["已记录往来天数"]=summary["days"]
            result["熟悉感参考"]="已有较多共同经历" if value>=65 else "逐渐熟悉" if value>=30 else "记录还不多"
        elif value!=50:
            result[KEYS[i]]="有明显上升" if value>=65 else "有些上升" if value>50 else "有些回落" if value>35 else "有明显回落"
    return result
