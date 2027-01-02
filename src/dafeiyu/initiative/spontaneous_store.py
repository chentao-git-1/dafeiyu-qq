"""Durable model-led initiative decisions and reply gates; no transport here."""
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time
from . import contact_budget
from dafeiyu.runtime.outbound import message_id
from dafeiyu.runtime import share_receipts

TZ=dt.timezone(dt.timedelta(hours=8))
_LAST_LOCAL_TIMESTAMP = dt.datetime.max.replace(tzinfo=TZ, microsecond=0).timestamp()
SELF_SHARE_KINDS = frozenset(('life', 'intention', 'world_activity','album'))


def initiative_signals(candidates, recent, journal, growth, day):
    """Only independent events can advance the next model-chosen review.

    Keep opaque identities and event times. An outgoing receipt, a different
    ordering of the same material or a newly visible older memory is not news.
    """
    signals = {}

    def add(kind, identity, at=None):
        raw = json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()
        signals[kind + ':' + hashlib.sha256(raw).hexdigest()[:32]] = at

    pages = {'living:' + str(r['id']) + ':' + str(r['revision']): r
             for r in journal.get('pages', ()) if 'id' in r and 'revision' in r}
    for row in candidates:
        kind = row['kind']
        if kind == 'album' or row.get('recollection'):
            continue
        source = row['id']
        if source.startswith('living:memory-'):
            add('anniversary', day, dt.datetime.fromisoformat(day).replace(tzinfo=TZ).timestamp())
            continue
        at = row.get('recorded_at', row.get('completed_at', row.get('updated')))
        if source in pages:
            page = pages[source]
            at = max(page.get('updated') or 0, page.get('due') or 0)
        add(kind, (source, row.get('version')), at)
    for row in recent:
        add('exchange', row['id'], row.get('recorded_at'))
    for scope in ('global', 'with_current_person'):
        profile = (growth or {}).get(scope) or {}
        if profile.get('version'):
            add('growth', (scope, profile['version']))
    # Journal moments are ordered newest first. Observing the same location
    # again does not turn the previous visit into a new experience.
    latest = set()
    for row in journal.get('moments', ()):
        kind = row.get('kind')
        if not kind or kind in latest:
            continue
        latest.add(kind)
        identity = (kind, row.get('label')) if kind == 'visit' else (kind, row.get('source'), row.get('at'))
        add('moment', identity, row.get('at'))
    return signals


def valid_reply_review_minutes(minutes, start=None):
    """The resulting review time must fit the local dates used by the scheduler."""
    if type(minutes) is not int or minutes <= 0:
        return False
    start = time.time() if start is None else start
    return minutes <= (_LAST_LOCAL_TIMESTAMP - start) // 60


def _incoming_precedes(stamp, previous):
    # OneBot normally transports whole seconds. A distinct message seen after
    # a send within that second may be the reply; avoid nudging in that case.
    if stamp == int(stamp):
        return stamp < int(previous)
    return stamp < previous

class InitiativeStore:
    def __init__(self,path,clock=time.time,rng=None,*,config=None):
        self.config = config if config is not None else {}
        self.path=Path(path);self.clock=clock
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS days(day TEXT PRIMARY KEY,morning REAL,evening REAL);
                CREATE TABLE IF NOT EXISTS attempts(day TEXT,slot INTEGER,source TEXT UNIQUE,kind TEXT,
                    status TEXT,at REAL,body TEXT,error TEXT,PRIMARY KEY(day,slot));
                CREATE TABLE IF NOT EXISTS incoming(mid TEXT PRIMARY KEY,at REAL);
                CREATE TABLE IF NOT EXISTS evaluations(day TEXT,slot INTEGER,epoch INTEGER,status TEXT,at REAL,PRIMARY KEY(day,slot));
                CREATE TABLE IF NOT EXISTS random_days(day TEXT PRIMARY KEY,budget INTEGER,opportunities TEXT,created REAL);
                CREATE TABLE IF NOT EXISTS initiative_decisions(day TEXT,slot INTEGER,context_key TEXT,next_check_at REAL,PRIMARY KEY(day,slot));
                CREATE TABLE IF NOT EXISTS share_dispatches(
                    key TEXT PRIMARY KEY, source TEXT NOT NULL, started REAL NOT NULL,
                    day TEXT, slot INTEGER, epoch INTEGER, reply_mode TEXT, minutes INTEGER,
                    budgeted INTEGER NOT NULL, previous_gate TEXT, outcome TEXT NOT NULL DEFAULT 'pending', mid TEXT UNIQUE);
                CREATE INDEX IF NOT EXISTS pending_share_dispatches ON share_dispatches(outcome,started);
                CREATE TABLE IF NOT EXISTS reply_waits(
                    key TEXT PRIMARY KEY, sent_at REAL NOT NULL, due_at REAL,
                    current INTEGER UNIQUE CHECK(current IS NULL OR current=1),
                    planned INTEGER NOT NULL DEFAULT 0 CHECK(planned IN (0,1)));''')
            db.execute('BEGIN IMMEDIATE')
            contact_budget.initialize(db)
            if 'planned' not in {row['name'] for row in db.execute('PRAGMA table_info(reply_waits)')}:
                db.execute('ALTER TABLE reply_waits ADD COLUMN planned INTEGER NOT NULL DEFAULT 0 CHECK(planned IN (0,1))')
                # Existing waits used a fixed delay. Ask for a fresh plan without
                # reviving receipts that were canceled or already consumed.
                db.execute('UPDATE reply_waits SET due_at=0 WHERE current=1 AND due_at IS NOT NULL')
            for key,value in {'activated_at':clock(),'last_activity':clock(),'last_push':0,'pending_at':0,'epoch':0}.items():
                db.execute('INSERT OR IGNORE INTO meta VALUES (?,?)',(key,json.dumps(value)))
            db.execute('INSERT OR IGNORE INTO meta VALUES (?,?)',('next_push_at',json.dumps(self.get(db,'last_push')+14400 if self.get(db,'last_push') else 0)))
            owner = self.get(db, 'reply_last_incoming') or {}
            if owner.get('needs_space') and 'space_reconsider_at' not in owner:
                owner['space_reconsider_at'] = self._space_reconsider_at(db, owner['stamp'])
                self.set(db, 'reply_last_incoming', owner)
            db.execute("UPDATE attempts SET status='unknown',error='interrupted' WHERE status IN ('generating','sending')")
        self.path.chmod(0o600)
    @contextmanager
    def connect(self):
        db=_connect_db(str(self.path),timeout=3);db.row_factory=sqlite3.Row
        try:
            with db:yield db
        finally:db.close()
    @staticmethod
    def get(db,key):
        row=db.execute('SELECT value FROM meta WHERE key=?',(key,)).fetchone()
        return json.loads(row[0]) if row else 0
    @staticmethod
    def set(db,key,value):db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',(key,json.dumps(value)))
    @staticmethod
    def day(now):return dt.datetime.fromtimestamp(now,TZ).date().isoformat()
    def plan(self,now=None):
        now=self.clock() if now is None else now
        return {'day':self.day(now),'budget':None,'opportunities':[],'mode':'model_decides'}

    @staticmethod
    def _next_slot(db,day):
        return db.execute('SELECT COALESCE(MAX(slot),-1)+1 FROM '
            '(SELECT slot FROM attempts WHERE day=? UNION SELECT slot FROM evaluations WHERE day=?)',(day,day)).fetchone()[0]

    def _slot_ready(self,db,day,slot,now):
        if type(slot) is not int or slot<0 or day!=self.day(now):return False
        # Only restricted profiles tie new evaluations to the old sharing slot.
        pause = {} if self.independent_topics else self.get(db, 'share_pause') or {}
        earliest = max(now - 120, pause.get('resume_at') or 0)
        row=db.execute('SELECT status,at FROM evaluations WHERE day=? AND slot=?',(day,slot)).fetchone()
        if row:return row['status'] in ('started','selected') and earliest<=row['at']<=now
        attempt=db.execute('SELECT status,at FROM attempts WHERE day=? AND slot=?',(day,slot)).fetchone()
        if attempt:return attempt['status']=='generating' and earliest<=attempt['at']<=now
        return slot==self._next_slot(db,day)

    def due(self,now=None):
        now=self.clock() if now is None else now
        with self.connect() as db:
            if not self._eligible(db,now) or now-self.get(db,'last_evaluation_at')<60:return None
            return (self.day(now),self._next_slot(db,self.day(now)))
    def _automatic_care_ready(self,db,now):
        owner = self.get(db, 'reply_last_incoming') or {}
        return (self.independent_topics or not self.get(db,'pending_at')) and now >= owner.get('space_reconsider_at', 0)

    def _space_reconsider_at(self, db, received_at):
        minutes = self.get(db, 'last_model_reconsider_minutes')
        if minutes:
            return received_at + minutes * 60
        # Older decisions stored a deadline instead of the chosen interval.
        previous = db.execute(
            "SELECT d.next_check_at-e.at FROM evaluations e JOIN initiative_decisions d USING(day,slot) "
            "WHERE e.at<=? AND e.status IN ('selected','no_action','filtered') ORDER BY e.at DESC LIMIT 1",
            (received_at,)).fetchone()
        delay = min(86400, max(60, previous[0])) if previous else 3600
        return received_at + delay

    @staticmethod
    def _has_reply_wait(db):
        return db.execute('SELECT 1 FROM reply_waits WHERE current=1').fetchone() is not None

    @property
    def independent_topics(self):
        """The companion's explicit permission also covers conversation-based shares."""
        return self.config.get('allow_repeated_shares_without_reply') is True

    def _config_minutes(self, key):
        try:
            minutes = int(self.config.get(key, 0) or 0)
        except (TypeError, ValueError):
            return 0
        return max(0, minutes)

    def _active_chat_quiet(self, db, now):
        quiet_seconds = self._config_minutes('active_chat_quiet_minutes') * 60
        if not quiet_seconds or self.get(db, 'pending_at'):
            return False
        owner = self.get(db, 'reply_last_incoming') or {}
        last_chat = max(float(self.get(db, 'last_activity') or 0), float(owner.get('stamp') or 0))
        return last_chat > 0 and now < last_chat + quiet_seconds

    def _world_share_cooling_down(self, db, now):
        gap_seconds = self._config_minutes('world_share_min_gap_minutes') * 60
        if not gap_seconds:
            return False
        if db.execute(
            'SELECT 1 FROM initiative_contacts WHERE delivered IS NULL AND reserved>?',
            (now - contact_budget.LEASE_SECONDS,),
        ).fetchone():
            return True
        last = db.execute(
            'SELECT max(delivered) FROM initiative_contacts WHERE delivered<=?',
            (now,),
        ).fetchone()[0]
        return last is not None and now < float(last) + gap_seconds

    def _eligible(self, db, now, *, sharing_again=None, allow_self_share=True):
        if not contact_budget.available(db, now, self.config):
            return False
        question = self._has_reply_wait(db)
        if question and not self.independent_topics:
            return False
        awaiting_reply = bool(self.get(db, 'pending_at')) or question
        if sharing_again is not None and sharing_again is not awaiting_reply:
            return False
        owner = self.get(db, 'reply_last_incoming') or {}
        if owner.get('needs_space') and (now < owner['space_reconsider_at'] or
                                         (awaiting_reply and not self.independent_topics)):
            return False
        if self.independent_topics:
            # Old pending_at and reply_waits survive upgrades. Only the original
            # question's nudge uses the wait; an unrelated topic can proceed.
            return not self._active_chat_quiet(db, now) and not db.execute(
                "SELECT 1 FROM share_dispatches WHERE day IS NOT NULL AND outcome='pending' AND started>? LIMIT 1",
                (now - contact_budget.LEASE_SECONDS,)).fetchone()
        if not awaiting_reply:
            return not self._active_chat_quiet(db, now)
        pause = self.get(db, 'share_pause')
        return bool(allow_self_share and pause and pause['epoch'] == self.get(db, 'epoch')
                    and pause['resume_at'] is not None and now >= pause['resume_at'])

    def sharing_again_without_reply(self):
        """Tell the model when a previous message still has no owner response."""
        with self.connect() as db:
            db.execute('BEGIN')
            return self._eligible(db, self.clock(), sharing_again=True)

    def eligible(self):
        with self.connect() as db:return self._eligible(db,self.clock())
    def epoch(self):
        with self.connect() as db:return self.get(db,'epoch')
    def used(self,source,*aliases):
        keys = (source, *aliases)
        slots = ','.join('?' for _ in keys)
        with self.connect() as db:
            return db.execute(f'SELECT 1 FROM attempts WHERE source IN ({slots}) LIMIT 1',keys).fetchone() is not None
    def reserve(self,day,slot,source,kind,epoch,*,sharing_again=None):
        now=self.clock()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if (not self._slot_ready(db,day,slot,now) or self.get(db,'epoch')!=epoch
                    or not self._eligible(db, now, sharing_again=sharing_again, allow_self_share=kind in SELF_SHARE_KINDS)):return False
            try:db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?)',(day,slot,source,kind,'generating',now,None,None))
            except sqlite3.IntegrityError:return False
        return True

    def _consideration(self, db, signals, now):
        """Compare new inputs inside the same transaction as the claim."""
        owner = (self.get(db, 'reply_last_incoming') or {}).get('epoch', 0)
        snapshot = dict(owner=owner, keys=sorted(signals))
        last = self.get(db, 'last_evaluation_at')
        prior = self.get(db, 'initiative_inputs_v1')
        if not last or now >= self.get(db, 'next_evaluation_at'):
            return snapshot, 'scheduled'
        if not prior:
            # Upgrade without waking the owner just because the key format changed.
            incoming = self.get(db, 'reply_last_incoming') or {}
            if owner and db.execute('SELECT 1 FROM incoming WHERE mid=? AND at>?',
                                    (incoming.get('mid'), last)).fetchone():
                return snapshot, 'incoming'
        elif owner != prior['owner']:
            return snapshot, 'incoming'
        seen = set(prior['keys']) if prior else set()
        for marker, at in signals.items():
            if marker in seen:
                continue
            if ((at is None and prior) or
                    (type(at) in (int, float) and last <= at <= now)):
                return snapshot, marker.partition(':')[0]
        if not prior:
            self.set(db, 'initiative_inputs_v1', snapshot)
        return snapshot, None

    def claim_evaluation(self,day,slot,epoch,context_key='',*,sharing_again=None,signals=None):
        now=self.clock()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if (not self._slot_ready(db,day,slot,now) or self.get(db,'epoch')!=epoch
                    or not self._eligible(db, now, sharing_again=sharing_again)
                    or now-self.get(db,'last_evaluation_at')<60
                    or db.execute('SELECT 1 FROM attempts WHERE day=? AND slot=?',(day,slot)).fetchone()):return False
            if signals is not None:
                snapshot,reason=self._consideration(db,signals,now)
                if not reason:
                    self.set(db,'last_consideration_check','waiting_for_choice')
                    return False
                context_key=hashlib.sha256(json.dumps(snapshot,sort_keys=True).encode()).hexdigest()
            elif context_key==self.get(db,'last_context_key') and now<self.get(db,'next_evaluation_at'):return False
            if not db.execute('INSERT OR IGNORE INTO evaluations VALUES(?,?,?,?,?)',
                    (day,slot,epoch,'started',now)).rowcount:return False
            if signals is not None:
                self.set(db,'initiative_inputs_v1',snapshot)
                self.set(db,'last_consideration_trigger',reason)
                self.set(db,'last_consideration_check','evaluated')
            # An interrupted/failed call cannot become a model call on every scheduler tick.
            db.execute('INSERT INTO initiative_decisions VALUES(?,?,?,?)',(day,slot,context_key,now+3600))
            self.set(db,'last_evaluation_at',now);self.set(db,'last_context_key',context_key)
            self.set(db,'next_evaluation_at',now+3600)
            return True

    def finish_evaluation(self,day,slot,status,reconsider_after_minutes=60):
        if type(reconsider_after_minutes) is not int or not 1<=reconsider_after_minutes<=1440:raise ValueError('Invalid reconsideration time')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT epoch FROM evaluations WHERE day=? AND slot=?',(day,slot)).fetchone()
            if not row:return
            db.execute('UPDATE evaluations SET status=? WHERE day=? AND slot=?',(status,day,slot))
            due=self.clock()+reconsider_after_minutes*60
            db.execute('UPDATE initiative_decisions SET next_check_at=? WHERE day=? AND slot=?',(due,day,slot))
            if row['epoch']==self.get(db,'epoch'):
                self.set(db,'next_evaluation_at',due)
                if status in ('selected', 'no_action', 'filtered'):
                    self.set(db, 'last_model_reconsider_minutes', reconsider_after_minutes)

    def timing_context(self, *, after=0, sharing_again=None):
        now=self.clock()
        with self.connect() as db:
            db.execute('BEGIN')
            owner = self.get(db, 'reply_last_incoming') or {}
            stamp = owner.get('stamp')
            known = type(stamp) in (int, float) and max(after, now-30*86400, 0) < stamp <= now
            last = self.get(db, 'last_push')
            # The replay guard includes unresolved attempts. Only project a different
            # history when the ledger identifies one, leaving legacy gates intact.
            if last and db.execute("""SELECT 1 FROM share_dispatches WHERE day IS NOT NULL
                    AND started=? AND outcome IN ('pending','waiting_receipt','failed') AND mid IS NULL""",
                    (last,)).fetchone():
                prior = db.execute("""SELECT started,epoch FROM share_dispatches
                    WHERE day IS NOT NULL AND outcome='delivered' AND mid IS NOT NULL AND started>? AND started<=?
                    ORDER BY started DESC LIMIT 1""", (after, last)).fetchone()
                last = prior['started'] if prior else 0
                if sharing_again:
                    sharing_again = bool(self._has_reply_wait(db) or (
                        prior and prior['epoch'] is not None and prior['epoch'] >= owner.get('epoch', 0)))
            timing = {'beijing_now':dt.datetime.fromtimestamp(now,TZ).isoformat(),**contact_budget.facts(db,now,self.config),
                'last_owner_message':{'beijing':dt.datetime.fromtimestamp(stamp,TZ).isoformat(timespec='minutes'),
                                      'minutes_ago':int((now-stamp)//60)} if known else None,
                'recent_request_for_space_at':stamp if known and owner.get('needs_space') else None,
                'seconds_since_last_activity':max(0,now-self.get(db,'last_activity')),
                'last_initiative_at':last,'next_consideration_at':self.get(db,'next_evaluation_at')}
            if sharing_again is not None:
                timing['sharing_again_without_reply'] = sharing_again
            return timing

    def recent_sent(self):
        with self.connect() as db:
            # Private human material is not promoted to a new topic/history store.
            return [dict(r,body=r['body'] if r['kind'] in SELF_SHARE_KINDS else None)
                for r in db.execute("SELECT source,kind,body,at FROM attempts WHERE status='sent' ORDER BY at DESC LIMIT 12")]
    def begin_send(self,day,slot,epoch,body,*,sharing_again=None,reply_mode=None,minutes=None):
        now=self.clock()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT status,kind FROM attempts WHERE day=? AND slot=?',(day,slot)).fetchone()
            if (not self._slot_ready(db,day,slot,now) or not row or row[0]!='generating' or self.get(db,'epoch')!=epoch
                    or not self._eligible(db,now,sharing_again=sharing_again,allow_self_share=row['kind'] in SELF_SHARE_KINDS)):return False
            if not contact_budget.reserve(db, f'ordinary:{day}:{slot}', now, self.config):
                return False
            if self.independent_topics:
                # Invalidate concurrent drafts without relying on a global reply gate.
                epoch += 1
                self.set(db, 'epoch', epoch)
            if reply_mode is not None:
                source = 'daily_chat' if row['kind'] in SELF_SHARE_KINDS else 'initiative_other'
                previous = {k:self.get(db,k) for k in ('share_pause','pending_at','last_push')}
                db.execute('''INSERT INTO share_dispatches(key,source,started,day,slot,epoch,reply_mode,minutes,budgeted,previous_gate)
                              VALUES(?,?,?,?,?,?,?,?,1,?)''',
                           (f'ordinary:{day}:{slot}', source, now, day, slot, epoch, reply_mode, minutes,json.dumps(previous)))
            # Private discussion text stays in its source store, where forgetting can remove it.
            db.execute("UPDATE attempts SET status='sending',body=? WHERE day=? AND slot=?",(None if row['kind']=='conversation' else body,day,slot))
            # The legacy timed continuation only applies to restricted profiles.
            rearm = not self.independent_topics and (
                self.config.get('allow_repeated_shares_without_reply', True) or not self.get(db, 'pending_at'))
            pause = dict(day=day, slot=slot, epoch=epoch, resume_at=None) if (
                row['kind'] in SELF_SHARE_KINDS and rearm
            ) else 0
            self.set(db, 'share_pause', pause)
            self.set(db,'pending_at',now);self.set(db,'last_activity',now);self.set(db,'last_push',now)
        return True

    def confirm_share_pause(self, day, slot, epoch, minutes):
        """Schedule the next consideration after this independent share's receipt."""
        if type(minutes) is not int or not 1 <= minutes <= 1440 or type(slot) is not int or type(epoch) is not int:
            return False
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return self._confirm_share_pause(db, day, slot, epoch, minutes, self.clock())

    def _confirm_share_pause(self, db, day, slot, epoch, minutes, sent_at):
        pause = self.get(db, 'share_pause')
        if (pause != dict(day=day, slot=slot, epoch=epoch, resume_at=None)
                or self.get(db, 'epoch') != epoch or not self.get(db, 'pending_at')
                or (self.get(db, 'reply_last_incoming') or {}).get('needs_space') or self._has_reply_wait(db)):
            return False
        sent = db.execute("""SELECT 1 FROM attempts WHERE day=? AND slot=? AND status='sent'
            AND EXISTS (SELECT 1 FROM initiative_contacts WHERE key=? AND delivered IS NOT NULL)""",
            (day, slot, f'ordinary:{day}:{slot}')).fetchone()
        if not sent:
            return False
        pause['resume_at'] = sent_at + minutes * 60
        self.set(db, 'share_pause', pause)
        return True

    def finish(self,day,slot,status,error='',*,confirmed=None):
        with self.connect() as db:
            # A stale transport callback cannot turn a recovered unknown into a confirmed send.
            updated=db.execute("UPDATE attempts SET status=?,error=? WHERE day=? AND slot=? AND status IN ('generating','sending')",
                       (status,error[:100],day,slot))
            if updated.rowcount:
                contact_budget.settle(db, f'ordinary:{day}:{slot}', self.clock(), status=='sent' if confirmed is None else confirmed)

    def track_world_send(self, key, source, budgeted):
        with self.connect() as db:
            return bool(db.execute('INSERT OR IGNORE INTO share_dispatches(key,source,started,budgeted) VALUES(?,?,?,?)',
                                   (key, source, self.clock(), int(budgeted))).rowcount)

    def world_reply_ids(self, key, mids):
        """The ledger stores one ID per wake. Keep later bubbles unless claimed by another send."""
        mids = {mid for mid in mids if message_id({'message_id':mid})}
        if not mids:
            return set()
        slots = ','.join('?' for _ in mids)
        with self.connect() as db:
            owners = dict(db.execute("SELECT mid,key FROM share_dispatches WHERE outcome='delivered' "
                                     f"AND mid IN ({slots})", tuple(mids)))
        if key not in owners.values():
            return set()
        return {mid for mid in mids if owners.get(mid, key) == key}

    def unconfirmed_share(self, key, *, failed=False):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT * FROM share_dispatches WHERE key=? AND mid IS NULL", (key,)).fetchone()
            if row:
                outcome = 'failed' if failed else 'waiting_receipt'
                db.execute('UPDATE share_dispatches SET outcome=? WHERE key=?', (outcome,key))
                if row['day']:
                    db.execute("UPDATE attempts SET status=?, error=? WHERE day=? AND slot=?",
                               ('failed' if failed else 'unknown',outcome,row['day'],row['slot']))
                if (failed and row['previous_gate'] and self.get(db,'epoch') == row['epoch']
                        and self.get(db,'last_push') == row['started']):
                    for field, value in json.loads(row['previous_gate']).items():
                        self.set(db,field,value)
                if failed and row['budgeted']:
                    contact_budget.settle(db,key,self.clock(),False)

    def confirm_dispatch(self, key, mid, sent_at, *, allow_followup=True):
        """One transaction for the receipt, count and reply gate, even on a late callback."""
        if not message_id({'message_id':mid}) or not isinstance(sent_at,(int,float)) or not math.isfinite(sent_at):
            return None
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM share_dispatches WHERE key=? AND mid IS NULL', (key,)).fetchone()
            if (not row or sent_at < int(row['started']) or sent_at > self.clock()+5
                    or not db.execute("UPDATE OR IGNORE share_dispatches SET mid=?, outcome='delivered' WHERE key=?",
                                      (str(mid),key)).rowcount):
                return None
            if row['budgeted']:
                db.execute('INSERT OR IGNORE INTO initiative_contacts VALUES(?,?,NULL)', (key, row['started']))
                contact_budget.settle(db, key, sent_at, True)
            if row['day']:
                db.execute("UPDATE attempts SET status='sent',error='' WHERE day=? AND slot=?", (row['day'],row['slot']))
                if allow_followup and row['reply_mode'] == 'share' and not self.independent_topics:
                    self._confirm_share_pause(db,row['day'],row['slot'],row['epoch'],row['minutes'],sent_at)
                elif allow_followup and row['reply_mode'] == 'question':
                    self._arm_reply_wait(db,'qq:'+str(mid),sent_at,row['epoch'])
            return row['source']

    def reconcile_shares(self, path, peer, *, allow_followup=True):
        with self.connect() as db:
            keys = [r[0] for r in db.execute("SELECT key FROM share_dispatches WHERE outcome IN ('pending','waiting_receipt') "
                        "AND started>=? ORDER BY started", (self.clock()-90*86400,))]
        confirmed = []
        for key, mid, at in share_receipts.find(path, peer, keys):
            source = self.confirm_dispatch(key, mid, at, allow_followup=allow_followup)
            if source:
                confirmed.append(source)
        return confirmed

    def contact_available(self):
        with self.connect() as db:
            return contact_budget.available(db, self.clock(), self.config)

    def reserve_contact(self, key):
        now = self.clock()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if isinstance(key, str) and key.startswith('world:'):
                if self._active_chat_quiet(db, now) or self._world_share_cooling_down(db, now):
                    return False
            return contact_budget.reserve(db, key, now, self.config)

    def finish_contact(self, key, confirmed):
        with self.connect() as db:
            contact_budget.settle(db, key, self.clock(), confirmed)

    def observe_incoming(self,mid,stamp,*,needs_space=False):
        now=self.clock()
        if not mid or type(stamp) not in (int,float) or not math.isfinite(stamp) or stamp<0 or stamp>now+300:return False
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('INSERT OR IGNORE INTO incoming VALUES (?,?)',(str(mid),now)).rowcount:return False
            db.execute('DELETE FROM incoming WHERE at<?',(now-30*86400,))
            db.execute('DELETE FROM incoming WHERE mid NOT IN (SELECT mid FROM incoming ORDER BY at DESC,rowid DESC LIMIT 2000)')
            owner = self.get(db, 'reply_last_incoming') or {}
            waiting = db.execute('SELECT sent_at FROM reply_waits WHERE current=1').fetchone()
            if (_incoming_precedes(stamp, self.get(db, 'pending_at'))
                    or _incoming_precedes(stamp, owner.get('stamp', 0))
                    or (waiting and _incoming_precedes(stamp, waiting['sent_at']))):
                return False
            self.set(db, 'pending_at', 0)
            self.set(db, 'share_pause', 0)
            epoch = self.get(db, 'epoch') + 1
            self.set(db,'last_activity',now);self.set(db,'epoch',epoch)
            incoming = dict(mid=str(mid), stamp=max(owner.get('stamp', 0), stamp), epoch=epoch,
                            needs_space=bool(needs_space))
            if needs_space:
                incoming['space_reconsider_at'] = self._space_reconsider_at(db, now)
            self.set(db, 'reply_last_incoming', incoming)
            if waiting:
                db.execute('UPDATE reply_waits SET current=NULL, due_at=NULL WHERE current=1')
        return True

    def reply_epoch_for(self, mid):
        """Identify the admitted owner event even if another handler ran in between."""
        with self.connect() as db:
            db.execute('BEGIN')
            owner = self.get(db, 'reply_last_incoming') or {}
            if (owner.get('mid') == str(mid) and not owner.get('needs_space')
                    and owner['epoch'] == self.get(db, 'epoch')):
                return owner['epoch']
        return None

    def arm_reply_wait(self, key, sent_at, epoch, after_minutes=None):
        now = self.clock()
        if (not isinstance(key, str) or not key.strip() or type(epoch) is not int
                or type(sent_at) not in (int, float) or not math.isfinite(sent_at)
                or sent_at < 0 or sent_at > now + 300
                or (after_minutes is not None and not valid_reply_review_minutes(after_minutes, sent_at))):
            return False
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return self._arm_reply_wait(db, key, sent_at, epoch, after_minutes)

    def _arm_reply_wait(self, db, key, sent_at, epoch, after_minutes=None):
        owner = self.get(db, 'reply_last_incoming') or {}
        if (self.get(db, 'epoch') != epoch or owner.get('needs_space')
                or sent_at < owner.get('stamp', 0)):
            return False
        # Keep the first unanswered question, even after its nudge was claimed.
        # Also remember later receipts' keys so replay cannot start a new cycle.
        occupied = db.execute('SELECT 1 FROM reply_waits WHERE current=1').fetchone()
        planned = after_minutes is not None
        due_at = sent_at + after_minutes * 60 if planned else self.clock()
        inserted = db.execute('INSERT OR IGNORE INTO reply_waits(key,sent_at,due_at,current,planned) VALUES(?,?,?,?,?)',
                              (key, sent_at, None if occupied else due_at, None if occupied else 1, planned)).rowcount
        if inserted and not occupied:
            self.set(db, 'share_pause', 0)
        return bool(inserted and not occupied)

    def reply_wait_due(self):
        with self.connect() as db:
            row = db.execute('SELECT key,sent_at,planned FROM reply_waits WHERE current=1 AND due_at<=?',
                             (self.clock(),)).fetchone()
            return dict(row, planned=bool(row['planned'])) if row else None

    def schedule_reply_review(self, key, minutes):
        now = self.clock()
        if not valid_reply_review_minutes(minutes, now):
            return False
        with self.connect() as db:
            return bool(db.execute('UPDATE reply_waits SET due_at=?, planned=1 WHERE current=1 AND key=? AND due_at<=?',
                                   (now + minutes * 60, key, now)).rowcount)

    def dismiss_reply_wait(self, key):
        with self.connect() as db:
            return bool(db.execute('UPDATE reply_waits SET current=NULL, due_at=NULL WHERE current=1 AND key=? AND due_at<=?',
                                   (key, self.clock())).rowcount)

    def claim_reply_nudge(self, key):
        """Consume before transport so a crash or ambiguous receipt cannot resend."""
        now = self.clock()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('UPDATE reply_waits SET due_at=NULL WHERE current=1 AND key=? AND planned=1 AND due_at<=?',
                              (key, now)).rowcount:
                return False
            self.set(db, 'pending_at', now)
            self.set(db, 'share_pause', 0)
            self.set(db, 'last_activity', now)
            self.set(db, 'last_push', now)
            self.set(db, 'epoch', self.get(db, 'epoch') + 1)
            return True

    def cancel_reply_wait(self):
        with self.connect() as db:
            return bool(db.execute('UPDATE reply_waits SET current=NULL, due_at=NULL WHERE current=1').rowcount)

    def defer_reply_nudge(self, key, seconds=3600):
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError('Retry delay must be a positive number of seconds')
        now = self.clock()
        with self.connect() as db:
            return bool(db.execute('UPDATE reply_waits SET due_at=? WHERE current=1 AND key=? AND due_at<=?',
                                   (now + seconds, key, now)).rowcount)

    def observe_outgoing(self):
        with self.connect() as db:
            self.set(db,'last_activity',self.clock());self.set(db,'epoch',self.get(db,'epoch')+1)
    def automatic_care_ready(self):
        with self.connect() as db:
            return self._automatic_care_ready(db,self.clock())
    def claim_automatic_care(self):
        now=self.clock()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self._automatic_care_ready(db,now):return False
            self.set(db, 'share_pause', 0)
            self.set(db,'pending_at',now);self.set(db,'last_activity',now);self.set(db,'last_push',now)
        return True
    def diagnose(self,kind,reason=''):
        with self.connect() as db:
            if kind=='check':self.set(db,'last_check_at',self.clock())
            elif kind=='skip':
                self.set(db,'last_skip_reason',reason[:100]);self.set(db,'last_skip_at',self.clock())
                self.set(db,'skip_count',self.get(db,'skip_count')+1)
            elif kind=='error':
                self.set(db,'last_error_type',reason[:100]);self.set(db,'last_error_at',self.clock())
                self.set(db,'error_count',self.get(db,'error_count')+1)
    def status(self):
        with self.connect() as db:
            day=self.day(self.clock())
            facts=contact_budget.facts(db,self.clock(),self.config)
            attempted=db.execute('SELECT count(*) FROM attempts WHERE day=?',(day,)).fetchone()[0]
            last=db.execute('SELECT status,error FROM attempts ORDER BY at DESC LIMIT 1').fetchone()
            delivery = db.execute('SELECT source,outcome FROM share_dispatches ORDER BY started DESC,rowid DESC LIMIT 1').fetchone()
            return {'last_share_delivery': dict(delivery) if delivery else None, 'spontaneous_enabled':True,'frequency_mode':'model_decides','daily_limit_range':None,
                'daily_limit':facts['daily_message_limit'],'sent_today':facts['initiative_today'],
                'minutes_since_last_initiative':facts['minutes_since_last_initiative'],
                'initiative_min_gap_minutes':facts['initiative_min_gap_minutes'],
                'active_chat_quiet_minutes':self._config_minutes('active_chat_quiet_minutes'),
                'world_share_min_gap_minutes':self._config_minutes('world_share_min_gap_minutes'),'attempts_today':attempted,
                'independent_topics':self.independent_topics,
                'awaiting_reply':self._has_reply_wait(db) if self.independent_topics else bool(self.get(db,'pending_at')),
                'unanswered_outgoing':bool(self.get(db,'pending_at')),'windows_beijing':[],
                'cooldown_minutes_range':None,'next_push_allowed_at':None,
                'next_consideration_at':self.get(db,'next_evaluation_at'),'scheduler_poll_seconds':60,
                'consideration_policy':'independent_inputs_v1',
                'last_consideration_trigger':self.get(db,'last_consideration_trigger') or None,
                'last_consideration_check':self.get(db,'last_consideration_check') or None,
                'last_check_at':self.get(db,'last_check_at'),'last_skip_reason':self.get(db,'last_skip_reason'),'last_skip_at':self.get(db,'last_skip_at'),
                'skip_count':self.get(db,'skip_count'),'last_error_type':self.get(db,'last_error_type'),
                'last_error_at':self.get(db,'last_error_at'),'error_count':self.get(db,'error_count'),
                'last_attempt_status':last['status'] if last else None,'last_attempt_error':last['error'] if last else None}
