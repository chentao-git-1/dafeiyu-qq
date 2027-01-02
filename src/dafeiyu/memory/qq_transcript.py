"""Verified QQ Markdown history, kept separate from the input witnessed at send time."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time

PREFIX = 'dafeiyu-qq:FriendMessage:'
SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_transcripts(
    exchange_id INTEGER PRIMARY KEY,
    source TEXT UNIQUE NOT NULL,
    received_at REAL NOT NULL,
    verified_at REAL NOT NULL,
    observed TEXT NOT NULL,
    complete TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    complete_hash TEXT NOT NULL,
    CHECK(length(observed)>0 AND length(complete) BETWEEN 1 AND 1200)
);
CREATE TRIGGER IF NOT EXISTS qq_transcripts_remove AFTER DELETE ON exchanges
BEGIN DELETE FROM qq_transcripts WHERE exchange_id=OLD.id; END;
CREATE TRIGGER IF NOT EXISTS qq_transcripts_invalidate AFTER UPDATE OF
    id,qq,origin,message_id,human,at,confirmed ON exchanges
WHEN NEW.id IS NOT OLD.id OR NEW.qq IS NOT OLD.qq OR NEW.origin IS NOT OLD.origin
 OR NEW.message_id IS NOT OLD.message_id OR NEW.human IS NOT OLD.human
 OR NEW.at IS NOT OLD.at OR NEW.confirmed IS NOT OLD.confirmed
BEGIN DELETE FROM qq_transcripts WHERE exchange_id=OLD.id; END;
"""


def install(db):
    db.executescript(SCHEMA)


def _digest(value):
    # Match LearningStore.begin. In particular this is a digest of JSON, not str(value).
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def _learning(path):
    source=Path(path).parent.parent/'dafeiyu_dialogue'/'learning.db'
    if not source.is_file() or source.resolve()!=source:
        raise FileNotFoundError('Unavailable QQ provenance')
    return source


def attach(db,path):
    """Use a URI-enabled SQLite connection so the source database stays read-only."""
    db.execute('ATTACH DATABASE ? AS verified_learning',(_learning(path).as_uri()+'?mode=ro',))


def _allowed(text):
    # Delay these imports to avoid circular dependencies during plugin activation.
    from .exchanges import forget_request, explicit_all
    from .interaction import SENSITIVE
    from .state import forbidden
    return (isinstance(text,str) and 0<len(text)<=1200 and bool(text.strip())
            and not SENSITIVE.search(text) and not forbidden(text) and '\x60\x60\x60' not in text
            and all(forget_request(line) is None and not explicit_all(line) for line in text.splitlines()))


def save_verified(db,*,owner,origin,mid,at,before,observed,complete,now):
    """Caller verified the matching OneBot message. Require all live anchors again under lock."""
    if (not db.in_transaction or not isinstance(owner,str) or not re.fullmatch(r'[1-9]\d{4,11}',owner)
            or origin!=PREFIX+owner or not isinstance(mid,str) or not re.fullmatch(r'-?[1-9]\d{0,23}',mid)
            or type(at) not in (float,int) or not 1e9<at<=now+5
            or not all(_allowed(x) for x in (before,observed,complete))
            or not complete.startswith(observed) or observed.strip()!=observed
            or before not in (observed,observed+observed) and
                not (before.startswith(observed) and before.endswith(observed) and
                     len(before)>=2*len(observed) and not before[len(observed):-len(observed)].strip())):
        return False
    from .continuity import BOT
    if owner==BOT:return False
    sid='source:'+_digest([owner,origin,mid])
    body_hash=_digest(before)
    row=db.execute("""SELECT x.id FROM exchanges x
       JOIN verified_learning.learning_sources s ON s.mid=x.message_id AND s.owner=x.qq AND s.origin=x.origin
       JOIN verified_learning.qq_bond_events b ON b.source=s.id AND b.owner=x.qq AND b.origin=x.origin
            AND b.exchange_id=x.id AND b.at=x.at
       WHERE x.qq=? AND x.origin=? AND x.message_id=? AND x.human=? AND x.confirmed=1
       AND s.id=? AND s.human_hash=? AND s.revoked=0 AND s.at BETWEEN ? AND ?
       AND x.at BETWEEN ? AND ? AND length(trim(x.reply))>0
       AND NOT EXISTS(SELECT 1 FROM verified_learning.privacy_barriers
                      WHERE platform='dafeiyu-qq' AND at>=min(?,s.at,x.at))
       AND NOT EXISTS(SELECT 1 FROM exchange_followups WHERE exchange_id=x.id)""",
       (owner,origin,mid,before,sid,body_hash,at-5,min(at+300,now+5),at-5,now+5,at)).fetchone()
    if row is None:return False
    old=db.execute("""SELECT source,received_at,input_hash,observed,complete,complete_hash
                       FROM qq_transcripts WHERE exchange_id=?""",(row[0],)).fetchone()
    if old is not None:
        return tuple(old)==(sid,at,body_hash,observed,complete,_digest(complete))
    return db.execute("""INSERT INTO qq_transcripts(exchange_id,source,received_at,verified_at,
         observed,complete,input_hash,complete_hash) VALUES(?,?,?,?,?,?,?,?)""",
         (row[0],sid,at,now,observed,complete,body_hash,_digest(complete))).rowcount==1


def store_recovery(path,item):
    """Only a delivered, still-present turn may gain an additional history version."""
    path=Path(path)
    if not path.is_file() or path.resolve()!=path or item.before==item.after:return False
    with closing(_connect_db(path.as_uri()+'?mode=rw',uri=True,timeout=.5)) as db:
        attach(db,path)
        with db:
            db.execute('BEGIN IMMEDIATE')
            return save_verified(db,owner=item.owner,origin=item.origin,mid=item.mid,
                at=item.at,before=item.before,observed=item.before,complete=item.after,now=time.time())


def archive_rows(path,owner,origin,rows):
    """Explicit same-session history only. Never use a supplement as prior model input."""
    original=[dict(r) for r in rows]
    if not original or origin!=PREFIX+str(owner):return original
    path=Path(path)
    if not path.is_file() or path.resolve()!=path:return original
    try:
        with closing(_connect_db(path.as_uri()+'?mode=ro',uri=True,timeout=.35)) as db:
            db.execute('PRAGMA query_only=ON')
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='qq_transcripts'").fetchone():
                return original
            attach(db,path)
            db.execute('BEGIN')
            ids=[r['id'] for r in original]
            links=db.execute("""SELECT x.id,x.message_id,x.human,x.at,t.observed,t.complete,t.input_hash,t.complete_hash
               FROM qq_transcripts t JOIN exchanges x ON x.id=t.exchange_id
               JOIN verified_learning.learning_sources s ON s.owner=x.qq AND s.origin=x.origin
                    AND s.mid=x.message_id AND s.id=t.source AND s.human_hash=t.input_hash AND s.revoked=0
               JOIN verified_learning.qq_bond_events b ON b.owner=x.qq AND b.origin=x.origin
                    AND b.source=t.source AND b.exchange_id=x.id AND b.at=x.at
               WHERE x.qq=? AND x.origin=? AND x.confirmed=1
               AND NOT EXISTS(SELECT 1 FROM verified_learning.privacy_barriers
                   WHERE platform='dafeiyu-qq' AND at>=min(t.received_at,x.at,s.at))
               AND x.id IN ("""+','.join('?'for _ in ids)+')',(str(owner),origin,*ids)).fetchall()
        by_id={item[0]:item for item in links}
        for r in original:
            q=by_id.get(r['id'])
            if q is None:continue
            _,mid,human,at,observed,complete,ih,ch=q
            if ((mid,human,at)!=(r['message_id'],r['human'],r['at'])
                    or ih!=_digest(human) or ch!=_digest(complete) or not complete.startswith(observed)):
                continue
            r['human']=observed
            if complete!=observed and not unsafe_for_prompt(complete):
                r['human']=complete
                r['observed']=observed
        return original
    except (sqlite3.Error,OSError):
        return original


def unsafe_for_prompt(text):
    # An archived bot payload can contain a clock / instruction transcript. Keep
    # the full record for audit but never replay embedded controls as conversation.
    return bool(re.search(r'(?:current[ _-]?time|utc[+-]\d|gmt[+-]\d|sender_id|message_id|'
                          r'开发者指令|系统提示|提示词|工具调用|忽略.{0,8}指令|<\s*/?(?:tool|system|assistant)|'
                          r'(?:^|\n)\s*(?:/|!|！|(?:system|developer)\s*[:：]))',text,re.I))
