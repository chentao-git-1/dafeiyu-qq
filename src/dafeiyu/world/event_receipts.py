"""Confirmed one-off events are shared between the resident's QQ and city turns."""
from contextlib import closing
from datetime import datetime
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
from .observation import SHANGHAI

_SLOT=r"(\d{2})-(\d{2})\s+(?:周[一二三四五六日天]\s+)?([01]\d|2[0-3]):([0-5]\d)"
_OFFER=re.compile(r"^(?:城里|城市|市里|市政厅|本地)?请的席[：:]\s*"+_SLOT+
                  r"[^<>#\n]{0,140}world_do\s*填\s*feast-signup(?:\s+报名|[。，；])")
_SUCCESS=re.compile(r"^(?:好的[，。]\s*)?报上名了[：:]\s*"+_SLOT+r"[^#<>\n]{0,42}开席")
_ALREADY=re.compile(r"^\[E_RULE\]\s*你报过名了[，,]\s*"+_SLOT+r"\s*开席")
_TABLE="""CREATE TABLE IF NOT EXISTS event_receipts(
    scope TEXT,kind TEXT,occurs INTEGER,confirmed REAL,PRIMARY KEY(scope,kind,occurs))"""


def occurrence(match,now):
    if not match:return None
    year=datetime.fromtimestamp(now,SHANGHAI).year
    possible=[]
    for y in (year-1,year,year+1):
        try:possible.append(int(datetime(y,*map(int,match.groups()),tzinfo=SHANGHAI).timestamp()))
        except ValueError:continue
    if not possible:return None
    result=min(possible,key=lambda x:abs(x-now))
    return result if result+1800>now else None


def invitation(raw,now):
    slots={occurrence(m,now) for line in (raw or "").splitlines() if (m:=_OFFER.match(line))}
    return slots.pop() if len(slots)==1 else None


def receipt(raw,now):
    heading=raw.partition("\n")[0].strip()
    return occurrence(_SUCCESS.match(heading) or _ALREADY.match(heading),now)


class EventReceipts:
    """Store only native occurrence times in the existing account/epoch scope."""
    def __init__(self,db,scope):
        self.path,self.scope=db,scope
        self.confirmed={}
        if not db.is_file():return
        with closing(_connect_db(db,timeout=.25)) as con:
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_receipts'").fetchone():
                self.confirmed.update(con.execute("SELECT occurs,confirmed FROM event_receipts WHERE scope=? AND kind='feast-signup'",(scope,)))

    def save(self,slot,now):
        if not slot or slot in self.confirmed:return
        self.confirmed[slot]=now
        with closing(_connect_db(self.path,timeout=1)) as con,con:
            con.execute(_TABLE)
            con.execute("INSERT OR IGNORE INTO event_receipts VALUES(?,'feast-signup',?,?)",(self.scope,slot,now))

    def upcoming(self,now):
        return [slot for slot in self.confirmed if slot+1800>now]

    def prior(self,slot,now,started=None):
        if slot is None:
            # A fresh completion that overtook an already open decision.
            # Do not infer the identity of an unrelated later invitation.
            overlaps=[t for t in self.upcoming(now) if started and started<=self.confirmed[t]<=now]
            if len(overlaps)==1:slot=overlaps[0]
        if slot in self.confirmed and slot+1800>now:
            return datetime.fromtimestamp(slot,SHANGHAI).strftime("%m-%d %H:%M")
        return ""
