"""Scoped FishWorld backfill. Only identity, direction, source proof and time survive a review."""
from contextlib import closing
import hashlib
import json
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db

SCHEMA=(
    """CREATE TABLE IF NOT EXISTS peer_history_receipts(
        scope TEXT NOT NULL REFERENCES scopes(scope) ON DELETE CASCADE,
        peer TEXT NOT NULL, name TEXT NOT NULL, at INTEGER NOT NULL, own INTEGER NOT NULL,
        channel TEXT NOT NULL, basis TEXT NOT NULL, proof TEXT NOT NULL, added INTEGER NOT NULL,
        PRIMARY KEY(scope,peer,at,own,channel))""",
    """CREATE TABLE IF NOT EXISTS peer_history_links(
        scope TEXT NOT NULL REFERENCES scopes(scope) ON DELETE CASCADE,
        fingerprint TEXT NOT NULL, peer TEXT NOT NULL, at INTEGER NOT NULL,
        status TEXT NOT NULL, proof TEXT NOT NULL, PRIMARY KEY(scope,fingerprint))""",
)
REASONS={
    'ambiguous':'存在同名鱼友，缺少能区分这次往来的回执。',
    'unlisted':'暂未找到带有该称呼的鱼友编号。',
    'gap':'已找到同名候选，缺少能确认这次发言的原始记录。',
    'conflict':'这次往来有多种对应方式，暂时分开保留。',
    'missing':'对应的原始依据已不可用。'
}
BASIS={'history','receipt','dialogue'}
MATCHED={'exact','receipt','sequence','clock'}
ID=re.compile(r'[0-9]{1,12}')
PROOF=re.compile(r'[0-9a-f]{32}')

def seal(*fields):
    data=json.dumps(fields,ensure_ascii=False,separators=(',',':')).encode('utf-8')
    return hashlib.sha256(data).hexdigest()[:32]

def fingerprint(row):
    return seal('moment',row.get('id'),row.get('source'),row['label'],int(row['at']),row['kind'])

def load(path,scope,actor,origin,cutoff,now):
    if not path.is_file() or path.resolve()!=path:return [],{}
    with closing(_connect_db(path.as_uri()+'?mode=ro',uri=True,timeout=.35)) as db:
        db.execute("PRAGMA query_only=ON")
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'scopes','peer_history_receipts','peer_history_links'}<=tables:return [],{}
        if not db.execute("SELECT 1 FROM scopes WHERE scope=? AND actor=? AND origin=?",
                          (scope,actor,origin)).fetchone():return [],{}
        lines=list(db.execute("SELECT peer,name,at,own,channel,added FROM peer_history_receipts "
                              "WHERE scope=? AND at BETWEEN ? AND ?",(scope,cutoff,now+60)))
        links={key:(peer,stamp,method) for key,peer,stamp,method in db.execute(
            "SELECT fingerprint,peer,at,status FROM peer_history_links WHERE scope=? "
            "AND at BETWEEN ? AND ?",(scope,cutoff,now+60))}
        if "peer_history_removed" in tables:
            # Only opaque record keys survive an owner removal, never a name ban.
            for (key,) in db.execute("SELECT fingerprint FROM peer_history_removed WHERE scope=?",(scope,)):
                links[key]=('',0,'removed')
    return lines,links

def install(db,scope,actor,origin,rows,links,cutoff,now):
    """Caller owns the migration transaction. A changed review is never applied on top of another."""
    if not db.in_transaction or not db.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise ValueError("A guarded import transaction is required")
    if not db.execute("SELECT 1 FROM scopes WHERE scope=? AND actor=? AND origin=?",
                      (scope,actor,origin)).fetchone():raise ValueError("Changed owner")
    from .friends import label,CHANNELS
    for sql in SCHEMA:db.execute(sql)
    for table in ('peer_history_receipts','peer_history_links'):
        if db.execute("SELECT 1 FROM "+table+" WHERE scope=? LIMIT 1",(scope,)).fetchone():
            raise ValueError("Review already installed")
    for peer,name,stamp,own,channel,basis,proof,added in rows:
        if not (ID.fullmatch(peer) and (not name or label(name)) and type(stamp) is int and stamp%60==0
                and cutoff<=stamp<=now+60 and own in (0,1) and channel in CHANNELS
                and basis in BASIS and PROOF.fullmatch(proof) and added in (0,1)):
            raise ValueError('Invalid receipt')
    for key,peer,stamp,status,proof in links:
        if not (PROOF.fullmatch(key) and PROOF.fullmatch(proof) and type(stamp) is int and stamp%60==0
                and cutoff<=stamp<=now+60 and ((ID.fullmatch(peer) and status in MATCHED)
                or (not peer and status in REASONS))):raise ValueError("Invalid review")
    db.executemany("INSERT INTO peer_history_receipts VALUES(?,?,?,?,?,?,?,?,?)",((scope,*x) for x in rows))
    db.executemany("INSERT INTO peer_history_links VALUES(?,?,?,?,?,?)",((scope,*x) for x in links))

def scoped_moments(db,scope,origin,cutoff,now):
    """Only attach a new receipt to a matching source and the currently bound fish."""
    layer={}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='peer_receipts'").fetchone():
        for owner,source,peer,at,kind,channel in db.execute(
                "SELECT scope,source,peer,at,kind,channel FROM peer_receipts WHERE recorded_at>=?",(cutoff,)):
            if kind=='peer_invite':kind='peer'
            key=(source,peer,kind)
            if owner==scope and cutoff<=at<=now+60:layer[key]=(at,channel)
            else:layer.setdefault(key,None)
    values=[]
    for raw in db.execute("SELECT id,source,kind,label,at,detail,place FROM moments WHERE origin=? AND kind IN "
                          "('peer','peer_feeling','peer_crew','peer_gift') AND at BETWEEN ? AND ?",
                          (origin,cutoff,now+60)):
        row=dict(raw)
        key=(row['source'],row['place'],row['kind'])
        if key in layer:
            if not layer[key]:continue
            # at is already the receipt's clock. Multiple calls in a turn can address the same fish.
            if int(layer[key][0]//60)==int(row['at']//60):row['channel']=layer[key][1]
        values.append(row)
    return values

def first_speaker(sent,received):
    if not sent and not received:return ''
    if sent and received and min(sent)==min(received):return '同分钟'
    return '听澜' if sent and (not received or min(sent)<min(received)) else '对方'
