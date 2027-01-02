"""Narrowly scoped, evidence-only reconciliation of unresolved FishWorld encounters."""
from collections import defaultdict
from contextlib import closing,contextmanager
from datetime import datetime
import json
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time

from dafeiyu.dialogue.privacy_cache import privacy_cutoff
from . import friend_archive as archive, friends
from .personal import OWNER, ORIGIN


REMOVALS="""CREATE TABLE IF NOT EXISTS peer_history_removed(
    scope TEXT NOT NULL REFERENCES scopes(scope) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL,PRIMARY KEY(scope,fingerprint))"""
CANDIDATES="""CREATE TABLE IF NOT EXISTS peer_history_candidates(
    scope TEXT NOT NULL REFERENCES scopes(scope) ON DELETE CASCADE,
    name TEXT NOT NULL,peer TEXT NOT NULL,source TEXT NOT NULL,attempted REAL NOT NULL DEFAULT 0,
    result TEXT NOT NULL DEFAULT 'new',PRIMARY KEY(scope,name,peer))"""
REF=re.compile(r'[a-f0-9]{20}')


def identity(book):
    state=book.folder/'astrbot_plugin_fishworld/state.json'
    if not state.is_file() or state.resolve()!=state:raise PermissionError()
    data=json.loads(state.read_bytes())
    binding=data.get("binding") or {}
    epoch=book.epoch()
    if (epoch is None or not data.get('key_hash') or binding.get('group_id')
            or str(binding.get('sender_id'))!=OWNER or binding.get('umo')!=ORIGIN):raise PermissionError()
    cutoff=privacy_cutoff(book.db.parent/'learning.db',ORIGIN)
    if cutoff>time.time():raise PermissionError()
    return friends.digest(ORIGIN,data['key_hash'],OWNER,epoch),epoch,cutoff


def check(book,context):
    if identity(book)!=context:raise PermissionError()


def store(book):
    path=book.db.parent/'private_handover.db'
    if not path.is_file() or path.resolve()!=path:raise PermissionError()
    return path


@contextmanager
def transaction(book,context):
    check(book,context)
    with closing(_connect_db(store(book).as_uri()+'?mode=rw',uri=True,timeout=.7))as db,db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        if not db.execute("SELECT 1 FROM scopes WHERE scope=? AND actor=? AND origin=?",
                          (context[0],OWNER,ORIGIN)).fetchone():raise PermissionError()
        for sql in (*archive.SCHEMA,REMOVALS,CANDIDATES):db.execute(sql)
        yield db
        check(book,context)


def original_facts(book,context,now):
    with closing(_connect_db(book.db.as_uri()+'?mode=ro',uri=True,timeout=.5))as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        return archive.scoped_moments(db,context[0],ORIGIN,context[2],now)


def inspect_pending(book,context,name,now):
    """Group by the original journal minute. Never re-open confirmed or removed sources."""
    scope,epoch,cutoff=context
    check(book,context)
    native=friends.attributed(store(book),scope,OWNER,ORIGIN,cutoff,now)
    history,checks=archive.load(store(book),scope,OWNER,ORIGIN,cutoff,now)
    moments=original_facts(book,context,now)
    peers=set()
    minute_ids=defaultdict(set)
    for peer,n,at,own,*_ in native+history:
        if n==name and archive.ID.fullmatch(peer):
            peers.add(peer)
            if own:minute_ids[int(at//60)*60].add(peer)
    groups=defaultdict(list)
    for row in moments:
        if (row['kind']!='peer' or row['label']!=name or REF.fullmatch(row['place']or'')):continue
        stamp=int(row['at']//60)*60
        key=archive.fingerprint(row)
        record=checks.get(key)
        if record and (record[0] or record[2] not in archive.REASONS):continue
        if not record and len(minute_ids[stamp])==1:continue
        groups[stamp].append(row)
    check(book,context)
    return groups,peers,native,history,moments


def retired(db,scope,keys):
    """Owner-only migration. Delete the pending associations, retain the source journal."""
    for key in keys:
        if not archive.PROOF.fullmatch(key):raise ValueError('bad record')
        changed=db.execute("DELETE FROM peer_history_links WHERE scope=? AND fingerprint=? AND peer='' "
                           "AND status IN ('unlisted','gap','conflict','ambiguous','missing')",(scope,key))
        if changed.rowcount!=1:raise ValueError("not an unresolved source")
        db.execute("INSERT INTO peer_history_removed VALUES(?,?)",(scope,key))


def add_hint(db,scope,name,peer,source):
    if not friends.label(name) or not archive.ID.fullmatch(peer) or source not in ('owner','city'):
        raise ValueError('unsupported candidate')
    db.execute("INSERT OR IGNORE INTO peer_history_candidates(scope,name,peer,source) VALUES(?,?,?,?)",
               (scope,name,peer,source))
    if source=='owner':
        db.execute("UPDATE peer_history_candidates SET source='owner',attempted=0,result='new' "
                   "WHERE scope=? AND name=? AND peer=?",(scope,name,peer))


def waiting(book,context):
    with closing(_connect_db(store(book).as_uri()+'?mode=ro',uri=True,timeout=.5))as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='peer_history_candidates'").fetchone():
            return set()
        return {name for name, in db.execute(
            "SELECT DISTINCT name FROM peer_history_candidates WHERE scope=? AND result IN ('new','retry')",
            (context[0],)) if friends.label(name)}


def candidates(db,scope,name):
    return {peer:(source,at,status)for peer,source,at,status in db.execute(
        "SELECT peer,source,attempted,result FROM peer_history_candidates WHERE scope=? AND name=?",(scope,name))}


def prepare(book,context,name,seen,now):
    groups,known,*_=inspect_pending(book,context,name,now)
    if not groups:return {}
    with transaction(book,context)as db:
        for peer in seen:add_hint(db,context[0],name,peer,'city')
        batch=candidates(db,context[0],name)
    # Cool down repeated negative lookups only. The fish's actions and ordinary tools are untouched.
    if not batch or not any(status=='new' or now-last>=(300 if status=='retry' else 21600)
                            for source,last,status in batch.values()):return {}
    if not seen and not any(status in ('new','retry')for _,_,status in batch.values()):return {}
    return {p:batch.get(p,('known',0,''))[0]for p in sorted(known|set(batch))}


def failed(book,context,name,now):
    with transaction(book,context)as db:
        db.execute("UPDATE peer_history_candidates SET attempted=?,result='retry' WHERE scope=? AND name=?",
                   (now,context[0],name))


def localday(t):
    return datetime.fromtimestamp(t,friends.BEIJING).date()


def resolve(groups,name,origins,threads):
    """A name suggests a thread to read. Only a unique, dated outgoing receipt can bind it."""
    if not origins or set(threads)!=set(origins):raise ValueError('incomplete thread set')
    spoken=defaultdict(set)
    labels=defaultdict(set)
    reply_days=defaultdict(set)
    for peer,lines in threads.items():
        if not archive.ID.fullmatch(peer):raise ValueError('bad thread')
        for stamp,own,channel,alias in lines:
            if (type(stamp)is not int or stamp%60 or own not in (0,1)or channel not in friends.CHANNELS
                    or (alias and not friends.label(alias))):raise ValueError('bad receipt')
            if own:spoken[peer].add((stamp,channel))
            elif alias:
                labels[peer].add(alias)
                if alias==name:reply_days[peer].add(localday(stamp))
    matches={}
    for minute,entries in groups.items():
        possible={}
        for peer,values in spoken.items():
            # Archive summaries starting with 已说出 establish an in-person exchange.
            times={t for t,ch in values if t in (minute,minute-60) and
                   all((ch=='当面' if row['source'].startswith('archive:') else
                        not row.get('channel') or row['channel']==ch) for row in entries)}
            if times:possible[peer]=times
        if len(possible)!=1:continue
        peer,times=next(iter(possible.items()))
        if labels[peer] and name not in labels[peer]:continue
        if origins[peer]!='owner' and name not in labels[peer]:continue
        if minute in times:
            matches[minute]=(peer,minute,'exact')
        elif (minute-60 in times and localday(minute-60)in reply_days[peer]
              and all(0<=row['at']-(minute-60)<120 for row in entries)
              and any(t==minute-60 and not own and alias==name for t,own,ch,alias in threads[peer])):
            matches[minute]=(peer,minute-60,'clock')
    # Never let adjacent summary rows claim the same native minute twice.
    reserved={(peer,t)for peer,t,rule in matches.values() if rule=='exact'}
    return {minute:hit for minute,hit in matches.items()if hit[2]=='exact' or hit[:2]not in reserved}


def apply(book,context,name,origins,threads,through):
    """No network I/O in this transaction. Re-check the owner, journal and conflicts at commit."""
    scope,epoch,cutoff=context
    with book.lock:
        now=time.time()
        groups,known,native,history,moments=inspect_pending(book,context,name,now)
        if not groups:return 0,0
        if known-set(origins):raise ValueError('new namesake')
        matches=resolve(groups,name,origins,threads)
        peers={p for p,_,_ in matches.values()}
        if any(t<cutoff or t>through for lines in threads.values()for t,*_ in lines):raise ValueError('bad range')
        existing={(friends.peer_key(peer),int(at//60)*60,own)for peer,n,at,own,*_ in native+history}
        existing.update((x['place'],int(x['at']//60)*60,1)for x in moments if x['kind']=='peer' and REF.fullmatch(x['place']or''))
        added=0
        with transaction(book,context)as db:
            roster=candidates(db,scope,name)
            if not roster or set(roster)-set(origins):raise ValueError('changed lookup')
            current=original_facts(book,context,now)
            source_ids={archive.fingerprint(x)for x in current if x['kind']=='peer' and x['label']==name}
            for peer in sorted(peers):
                ref=friends.peer_key(peer)
                for t,own,ch,alias in sorted(set(threads[peer])):
                    key=(ref,t,own)
                    new=int(key not in existing)
                    proof=archive.seal('world_history',scope,peer,t,own,ch)
                    result=db.execute("INSERT OR IGNORE INTO peer_history_receipts VALUES(?,?,?,?,?,?,?,?,?)",
                                      (scope,peer,alias,t,own,ch,'history',proof,new))
                    if result.rowcount:added+=new
                    existing.add(key)
            for minute,(peer,t,reason)in matches.items():
                for row in groups[minute]:
                    key=archive.fingerprint(row)
                    if key not in source_ids or db.execute(
                        "SELECT 1 FROM peer_history_removed WHERE scope=? AND fingerprint=?",(scope,key)).fetchone():
                        raise ValueError('withdrawn source')
                    proof=archive.seal('verified',scope,key,peer,t,reason)
                    result=db.execute("INSERT INTO peer_history_links VALUES(?,?,?,?,?,?) "
                        "ON CONFLICT(scope,fingerprint) DO UPDATE SET peer=excluded.peer,at=excluded.at,"
                        "status=excluded.status,proof=excluded.proof WHERE peer_history_links.peer=''",
                        (scope,key,peer,t,reason,proof))
                    if result.rowcount!=1:raise ValueError('identity already assigned')
            if len(groups)==len(matches):
                db.execute("DELETE FROM peer_history_candidates WHERE scope=? AND name=?",(scope,name))
            else:
                db.execute("UPDATE peer_history_candidates SET attempted=?,result=? WHERE scope=? AND name=?",
                           (now,'partial' if matches else 'unconfirmed',scope,name))
        if matches:
            check(book,context)
            book.reload(refresh=False)
        return len(matches),added
