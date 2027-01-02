"""Content-free turn measurements and read-only local reporting."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
import math
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time

from dafeiyu.initiative.contact_budget import BEIJING


def save(path, turn_id, received, receipts, tools, retries, invalid, unresolved):
    first = min((r['at'] for r in receipts if r.get('kind') in ('reply','interim','notice')
                 and isinstance(r.get('at'),(int,float)) and (r.get('text') or r.get('media_types'))),default=None)
    delay = None if first is None else max(0,round((first-received)*1000))
    interim = any(r.get('kind')=='interim' for r in receipts)
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(_connect_db(path,timeout=2)) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS experience_turns(
            id TEXT PRIMARY KEY, received REAL NOT NULL, first_ms INTEGER, tools INTEGER NOT NULL,
            retries INTEGER NOT NULL, invalid INTEGER NOT NULL, unresolved INTEGER NOT NULL, interim INTEGER NOT NULL)''')
        db.execute('''INSERT INTO experience_turns VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET first_ms=coalesce(experience_turns.first_ms,excluded.first_ms),
            tools=max(tools,excluded.tools), retries=max(retries,excluded.retries), invalid=max(invalid,excluded.invalid),
            unresolved=excluded.unresolved, interim=max(interim,excluded.interim)''',
            (turn_id,received,delay,tools,retries,int(invalid),int(unresolved),int(interim)))


@contextmanager
def read_db(path):
    uri = Path(path).resolve().as_uri()+'?mode=ro'
    with closing(_connect_db(uri,uri=True)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        yield db


def report(root, days=7, now=None):
    if days < 1:
        raise ValueError('days must be positive')
    now=time.time() if now is None else now
    today=datetime.fromtimestamp(now,BEIJING).replace(hour=0,minute=0,second=0,microsecond=0)
    start=today-timedelta(days=days-1)
    daily={(start+timedelta(days=i)).date().isoformat():0 for i in range(days)}
    root=Path(root)/'plugin_data'
    with read_db(root/'dafeiyu_dialogue/experience.db') as db:
        turns=list(db.execute('SELECT * FROM experience_turns WHERE received BETWEEN ? AND ?',(start.timestamp(),now)))
    timing=sorted(r['first_ms'] for r in turns if r['first_ms'] is not None)
    def percentile(p):
        return timing[math.ceil(len(timing)*p)-1] if timing else None
    contacts=root/'dafeiyu_companion/proactive.db'
    if contacts.exists():
        with read_db(contacts) as db:
            migrated=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='initiative_contacts'").fetchone()
            sql='SELECT delivered FROM initiative_contacts WHERE delivered BETWEEN ? AND ?' if migrated else (
                "SELECT at FROM attempts WHERE status='sent' AND at BETWEEN ? AND ?")
            for (at,) in db.execute(sql,(start.timestamp(),now)):
                daily[datetime.fromtimestamp(at,BEIJING).date().isoformat()]+=1
    def rate(column):
        return sum(r[column] for r in turns)/len(turns) if turns else None
    return dict(turns=len(turns),delivered=len(timing),first_delivery_p50_ms=percentile(.5),
                first_delivery_p90_ms=percentile(.9),tool_calls=sum(r['tools'] for r in turns),
                format_retries=sum(r['retries'] for r in turns),format_failure_rate=rate('invalid'),
                final_format_failure_rate=rate('unresolved'),interim_rate=rate('interim'),
                initiative_source_available=contacts.exists(),daily_initiatives=daily if contacts.exists() else None)
