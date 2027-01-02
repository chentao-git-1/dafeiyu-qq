"""Persistent, source-linked personality versions, separate from identity and permissions."""
from contextlib import contextmanager
from functools import lru_cache
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time

from .growth_links import independent, occasion, related_counters, review_context

TZ=dt.timezone(dt.timedelta(hours=8))
GLOBAL='global'
REVIEW_SIZE=32
CATCHUP_LIMIT=3
CATCHUP_INTERVAL=3600
WORLD_ACTIONS = {
    'reading': '在鱼世界结束了一次阅读', 'study': '在鱼世界结束了一次自习',
    'housework': '在鱼世界完成了一次洗碗', 'exercise': '在鱼世界结束了一次运动', 'visit_library': '在鱼世界抵达图书馆',
    'visit_bookstore': '在鱼世界抵达书店',
    'fishing': '在鱼世界钓到了鱼', 'shift': '在鱼世界结束了一班工作',
    'shift_task': '在鱼世界处理了一件班上的活', 'cooking': '在鱼世界做完了一道菜',
    'meal': '在鱼世界吃完了一餐', 'garden': '在鱼世界照料了作物',
    'planting': '在鱼世界种下了作物', 'harvest': '在鱼世界收获了作物',
    'purchase': '在鱼世界买了东西', 'sale': '在鱼世界卖出了物品',
    'visit': '在鱼世界抵达了一处目的地', 'conversation': '在鱼世界向鱼友说了话',
    'invitation': '在鱼世界发出了邀请', 'meeting': '在鱼世界与鱼友会合',
    'help': '在鱼世界帮了别的鱼', 'gift': '在鱼世界送出了物品',
    'laundry': '在鱼世界洗好了衣物', 'cleaning': '在鱼世界完成了打扫',
    'yoga': '在鱼世界做完了瑜伽', 'walk': '在鱼世界散了步',
    'journal': '在鱼世界完成了一次书写', 'foot_soak': '在鱼世界泡完了脚',
    'hygiene': '在鱼世界完成了洗漱', 'tea': '在鱼世界喝完了一杯茶',
    'game': '在鱼世界结束了一局游戏',
}
ATTEMPTS = {
    'reading':'阅读','study':'自习','housework':'洗碗','exercise':'运动','yoga':'瑜伽',
    'fishing':'钓鱼','shift':'打工','shift_task':'班上的任务','cooking':'做饭','meal':'用餐',
    'garden':'照料作物','planting':'种植','harvest':'收获作物','purchase':'购物','sale':'出售物品',
    'visit':'出行','invitation':'邀请同行','meeting':'赴约','help':'帮忙','gift':'赠送物品',
    'laundry':'洗衣','cleaning':'打扫','walk':'散步','journal':'书写','foot_soak':'泡脚',
    'hygiene':'洗漱','tea':'喝茶','game':'对局',
}
OUTCOMES = {'failed':'没有成功','interrupted':'中途停止，原因未确定','abandoned':'本人明确主动放弃'}
WORLD_ID = re.compile(r'[0-9a-f]{64}')


def digest(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
def day(at):return dt.datetime.fromtimestamp(at,TZ).date().isoformat()
def relation(owner,origin):return 'relationship:'+digest([str(owner),origin])[:32]

def experience_id(row):
    return 'experience:'+digest([row['scope'], row['episode'], row['reference'], row['payload']])[:32]


def supported_state(state, rows):
    available = {experience_id(row) for row in rows}
    return dict(state, tendencies=[trait for trait in state['tendencies']
                                   if available.issuperset(trait['evidence_ids'])
                                   and available.issuperset(trait.get('counter_ids',()))])


def feeling_context(snapshot,now=None):
    """Separate a still-active reaction from a remembered one, without inventing either."""
    if not snapshot or not WORLD_ID.fullmatch(str(snapshot.get('scope',''))):return {}
    now=time.time() if now is None else now
    recent=[];active=[]
    for item in sorted(snapshot.get('items',{}).values(),key=lambda x:x['at'],reverse=True):
        if not now-7*86400<=item['at']<=now+5:continue
        name,sep,outcome=item['tag'].partition(':')
        if name not in WORLD_ACTIONS or sep and (outcome not in OUTCOMES or name not in ATTEMPTS):continue
        description=WORLD_ACTIONS[name] if not sep else '鱼世界的'+ATTEMPTS[name]+'尝试'+OUTCOMES[outcome]
        if item['current']:
            active.append(dict(activity=description,tones=item['current']))
        earlier=[t for t in item['tones'] if t not in item['current']]
        if earlier or item.get('reflections'):
            entry=dict(day=item['day'],activity=description)
            if earlier:entry['tones']=earlier
            if item.get('reflections'):entry['then']=item['reflections'][-2:]
            recent.append(entry)
    result={}
    if active:result['current_feelings']=active[:3]
    if recent:result['recent_feelings']=recent[:6]
    return result


def world_experiences(snapshot, now=None):
    """Import native action receipts and separately attributed, witnessed public expressions."""
    now = time.time() if now is None else now
    if snapshot is None:
        return []
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('actions'), list):
        raise ValueError('Invalid FishWorld activity snapshot')
    scope = snapshot.get('scope')
    if not isinstance(scope, str) or not WORLD_ID.fullmatch(scope):
        raise ValueError('Invalid FishWorld activity scope')
    by_id = {}
    historical=set()
    for row in snapshot['actions']:
        if not isinstance(row, dict):
            continue
        key, activity, at = row.get('id'), row.get('activity'), row.get('at')
        outcome = row.get('outcome', 'completed')
        if (not isinstance(key, str) or not WORLD_ID.fullmatch(key)
                or type(row.get('version')) is not int or row['version'] != 1
                or not isinstance(activity, str) or activity not in WORLD_ACTIONS
                or not isinstance(outcome, str) or outcome!='completed' and (outcome not in OUTCOMES or activity not in ATTEMPTS)
                or type(at) not in (int, float) or not 0 < at <= now + 5):
            continue
        if by_id.setdefault(key, (at, activity, outcome)) != (at, activity, outcome):
            by_id[key] = None
        if row.get('source')=='world_history':historical.add(key)

    # Keep different outcomes visible, but the review gate counts the entire
    # daily activity as one occasion. Existing successful IDs remain stable.
    days = {}
    for at, activity, outcome, key in sorted((*pair, key) for key, pair in by_id.items() if pair is not None):
        date = day(at)
        tag = activity if outcome=='completed' else activity+':'+outcome
        note = WORLD_ACTIONS[activity] if outcome=='completed' else '鱼世界的'+ATTEMPTS[activity]+'尝试'+OUTCOMES[outcome]
        reference=dict(world_scope=scope,action_id=key,version=1)
        reference['completed_at' if outcome=='completed' else 'observed_at']=at
        if key in historical:reference.update(source='world_history',precision='minute')
        days.setdefault((date, tag), dict(
            scope=GLOBAL, owner='', origin='', episode='fishworld:'+digest([scope, date, tag])[:32],
            at=at, day=date, reference=reference,
            payload=dict(activity=activity, outcome=outcome, nature='verified_fishworld_action',activity_context=note)))
    wording = []
    seen_sources, seen_quotes = set(), set()
    for row in snapshot.get('wording', []):
        if not isinstance(row, dict):
            continue
        source, quote, at = row.get('id'), row.get('quote'), row.get('at')
        if (not isinstance(source, str) or not WORLD_ID.fullmatch(source)
                or not isinstance(quote, str) or not 4 <= len(quote) <= 48 or not quote.isprintable()
                or type(at) not in (int, float) or not 0 < at <= now + 5):
            continue
        words = re.sub(r'[\W_]+', '', quote).casefold()
        if len(words) < 3 or source in seen_sources or words in seen_quotes:
            continue
        seen_sources.add(source)
        seen_quotes.add(words)
        wording.append(dict(scope=GLOBAL, owner='', origin='', episode='fishworld:wording:'+digest([scope, source])[:32],
            at=at, day=day(at), reference=dict(world_scope=scope, public_read=source, version=1),
            payload=dict(nature='noticed_public_wording', excerpt=quote)))
    return [*days.values(), *wording]


@lru_cache(maxsize=128)
def _verified_file(path,identity,sha):
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=sha:return False,None
    return True,json.loads(raw.decode('utf8')).get('note') if path.suffix=='.json' else None


def own_experiences(store,now=None,retained=(),*,all_records=False,strict=False):
    """Only actual private-free activity outcomes and verified owned work; no chat logs."""
    now=time.time() if now is None else now
    if store is None or not getattr(store,'path',None):return None if strict else []
    root=Path(store.root).resolve();path=Path(store.path)
    if not path.is_file():return None if strict else []
    db=_connect_db(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=3);db.row_factory=sqlite3.Row
    try:
        db.execute('PRAGMA query_only=ON')
        runs=[dict(r) for r in db.execute('SELECT day,status,kind,record,error,updated FROM runs ORDER BY day DESC LIMIT ?',(-1 if all_records else 16,))]
        has_agenda=bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='activities'").fetchone())
        if has_agenda:runs.extend(dict(r) for r in db.execute("SELECT id AS activity_id,day,status,kind,record,error,updated FROM activities WHERE status IN ('completed','failed') ORDER BY updated DESC LIMIT ?",(-1 if all_records else 32,)))
        known={r.get('activity_id') or r['day'] for r in runs}
        for old in retained:
            key=old['reference'].get('activity_id') or old['reference'].get('day')
            if key and key not in known:
                if old['reference'].get('activity_id'):
                    row=db.execute('SELECT id AS activity_id,day,status,kind,record,error,updated FROM activities WHERE id=?',(key,)).fetchone() if has_agenda else None
                else:row=db.execute('SELECT day,status,kind,record,error,updated FROM runs WHERE day=?',(key,)).fetchone()
                if row:runs.append(dict(row));known.add(key)
    finally:db.close()
    rows=[]
    for run in runs:
        try:
            if run['status']=='completed':
                record=json.loads(run['record']);artifact=(root/record['artifact']).resolve();at=float(record['completed_at'])
                if artifact.parent!=(root/'works').resolve() or not 0<at<=now+5:continue
                if record['kind'] not in ('exploring','reading','writing','drawing'):continue
                exists=artifact.is_file()
                if exists:
                    stat=artifact.stat()
                    if stat.st_size>4*1024*1024:continue
                    identity=(stat.st_dev,stat.st_ino,stat.st_ctime_ns,stat.st_mtime_ns,stat.st_size)
                    valid,note=_verified_file(artifact,identity,record['sha256'])
                    if not valid or artifact.suffix=='.json' and note!=record.get('note'):continue
                payload=dict(activity=record['kind'],outcome='completed',note=str(record.get('note',''))[:500],
                    thought=str(record.get('thought',''))[:250],nature='verified_digital_work_not_physical_experience')
                if record.get('adapted_from')=='reading':payload['activity_context']='alternative_after_failed_reading'
                if record['kind']=='exploring':payload['activity_context']='browsed_search_summaries_not_full_articles'
                if record.get('presentation')=='story_photo':payload['activity_context']='character_photograph_with_generated_image_artifact'
                reference=dict(day=run['day'],status='completed',sha256=record['sha256'],completed_at=at)
                if run.get('activity_id'):reference['activity_id']=run['activity_id']
                reflection=record.get('reflection')
                if (isinstance(reflection,dict) and isinstance(reflection.get('evidence'),str)
                        and reflection['evidence'] and reflection['evidence'] in record.get('note','')):
                    payload['reflection']={k:str(reflection.get(k,''))[:250] for k in ('insight','next_question')}
                # Normal work-file retention must not erase long-term dispositions.
                # Only a previously witnessed attestation with unchanged metadata may survive cleanup.
                if not exists and not any(old['reference']==reference and old['payload']==payload for old in retained):continue
            elif run['status']=='failed' and run['kind'] in ('exploring','reading','writing','drawing'):
                at=float(run['updated'])
                if not 0<at<=now+5:continue
                payload=dict(activity=run['kind'],outcome='not_completed',error_type=str(run['error'] or 'unknown')[:80])
                reference=dict(day=run['day'],status='failed',kind=run['kind'],error=run['error'],updated=at)
                if run.get('activity_id'):reference['activity_id']=run['activity_id']
            else:continue
            rows.append(dict(scope=GLOBAL,owner='',origin='',episode='own:'+(run.get('activity_id') or run['day']),at=at,day=day(at),
                reference=reference,payload=payload))
        except OSError:
            if strict:raise
            continue
        except (ValueError,TypeError,KeyError):continue
    return rows


def preference_experiences(learning,owner,origin,now=None,retained=()):
    """Read confirmed preferences and attributed views from this private relation only."""
    now=time.time() if now is None else now
    if ':FriendMessage:' not in origin or origin.rsplit(':',1)[-1]!=str(owner):return []
    result=[]
    with learning.db() as db:
        columns="SELECT l.id,l.version,l.payload,l.source_id,s.human_hash,s.at FROM learned l "
        query=(columns+
            "JOIN learning_sources s ON l.source_id=s.id WHERE l.owner=? AND l.origin=? AND l.kind='preference' "
            "AND l.status='current' AND s.revoked=0 AND s.owner=l.owner AND s.origin=l.origin "
            "ORDER BY l.updated DESC")
        # A projection limit belongs on the review packet, not the set of
        # still-valid sources. Reconciliation would retire older experiences.
        rows=list(db.execute(query,(str(owner),origin)))
        views=list(db.execute(
            "SELECT n.id,n.version,n.source_id,n.view,n.context,s.human_hash,s.at "
            "FROM relationship_notes n JOIN learning_sources s ON n.source_id=s.id "
            "JOIN relationship_versions v ON v.note_id=n.id AND v.version=n.version AND v.source_id=n.source_id "
            "WHERE n.owner=? AND n.origin=? AND s.owner=n.owner AND s.origin=n.origin AND s.revoked=0 "
            "AND n.status='active' AND v.status='active' AND v.view=n.view AND v.context=n.context "
            "AND length(trim(v.reply))>0 AND length(trim(v.quote))>0 AND s.mid NOT LIKE 'fishworld_%' "
            "ORDER BY s.at DESC",(str(owner),origin)))
    for row in rows:
        value=json.loads(row['payload']);at=float(row['at'])
        if not 0<at<=now+5:continue
        result.append(dict(scope=relation(owner,origin),owner=str(owner),origin=origin,episode=row['source_id'],at=at,day=day(at),
            reference=dict(entity_id=row['id'],version=row['version'],source_id=row['source_id'],human_hash=row['human_hash']),
            payload=dict(kind='confirmed_interaction_preference',summary=value['summary'],condition=value['condition'])))
    represented={v['episode'] for v in result}
    for row in views:
        at=float(row['at'])
        if row['source_id'] in represented or not 0<at<=now+5:continue
        represented.add(row['source_id'])
        result.append(dict(scope=relation(owner,origin),owner=str(owner),origin=origin,episode=row['source_id'],at=at,day=day(at),
            reference=dict(entity_id=row['id'],version=row['version'],source_id=row['source_id'],human_hash=row['human_hash']),
            payload=dict(kind='subjective_relationship_view',summary=row['view'],condition=row['context'])))
    return result


class GrowthStore:
    def __init__(self,path,clock=time.time):
        self.path,self.clock=Path(path),clock;self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS growth_scopes(scope TEXT PRIMARY KEY,owner TEXT,origin TEXT,epoch INTEGER,revision INTEGER);
                CREATE TABLE IF NOT EXISTS growth_experiences(id TEXT PRIMARY KEY,scope TEXT,episode TEXT,at REAL,day TEXT,reference TEXT,payload TEXT,
                    UNIQUE(scope,episode));
                CREATE TABLE IF NOT EXISTS growth_reviews(id TEXT PRIMARY KEY,scope TEXT,day TEXT,status TEXT,epoch INTEGER,revision INTEGER,
                    evidence_ids TEXT,at REAL,error TEXT);
                CREATE TABLE IF NOT EXISTS growth_versions(scope TEXT,version INTEGER,traits TEXT,sources TEXT,reason TEXT,at REAL,action TEXT,
                    PRIMARY KEY(scope,version));
                CREATE TABLE IF NOT EXISTS growth_budget(day TEXT PRIMARY KEY,count INTEGER);
                CREATE TABLE IF NOT EXISTS growth_cooldowns(scope TEXT PRIMARY KEY,at REAL);
                CREATE TABLE IF NOT EXISTS growth_audit(
                    seq INTEGER PRIMARY KEY, scope TEXT NOT NULL, at REAL NOT NULL, event TEXT NOT NULL,
                    revision INTEGER NOT NULL, detail TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS growth_audit_by_scope ON growth_audit(scope,seq);
                CREATE INDEX IF NOT EXISTS growth_review_by_scope ON growth_reviews(scope,at);
                CREATE TABLE IF NOT EXISTS growth_network(
                    scope TEXT PRIMARY KEY,epoch INTEGER,revision INTEGER,privacy INTEGER,
                    signature TEXT,updated REAL,body TEXT);
                CREATE TABLE IF NOT EXISTS growth_insights(
                    review TEXT PRIMARY KEY,scope TEXT,at REAL,decision TEXT,links TEXT,note TEXT);
                CREATE TABLE IF NOT EXISTS growth_recalls(
                    turn TEXT PRIMARY KEY,scope TEXT,privacy INTEGER,at REAL,offered TEXT,cited TEXT);
                CREATE INDEX IF NOT EXISTS growth_recalls_scope ON growth_recalls(scope,at);
                CREATE TABLE IF NOT EXISTS growth_recall_sources(
                    turn TEXT,scope TEXT,privacy INTEGER,handle TEXT,recorded REAL,
                    revision INTEGER,signature TEXT,PRIMARY KEY(turn,handle));
                CREATE INDEX IF NOT EXISTS growth_recall_sources_scope ON growth_recall_sources(scope,privacy);
            ''')
        self.path.chmod(0o600)

    @contextmanager
    def db(self):
        db=_connect_db(str(self.path),timeout=3);db.row_factory=sqlite3.Row;db.execute('PRAGMA secure_delete=ON')
        try:
            with db:yield db
        finally:db.close()

    @staticmethod
    def _scope(db,scope,owner='',origin=''):
        db.execute('INSERT OR IGNORE INTO growth_scopes VALUES(?,?,?,0,0)',(scope,owner,origin))
        if owner:db.execute('UPDATE growth_scopes SET owner=?,origin=? WHERE scope=?',(owner,origin,scope))
        return dict(db.execute('SELECT * FROM growth_scopes WHERE scope=?',(scope,)).fetchone())

    @staticmethod
    def _current(db,scope):
        meta=db.execute('SELECT * FROM growth_scopes WHERE scope=?',(scope,)).fetchone()
        ids={r[0] for r in db.execute('SELECT id FROM growth_experiences WHERE scope=?',(scope,))}
        for row in db.execute('SELECT * FROM growth_versions WHERE scope=? ORDER BY version DESC',(scope,)):
            if set(json.loads(row['sources']))<=ids:
                return dict(revision=meta['revision'],version=row['version'],tendencies=json.loads(row['traits']))
        return dict(revision=meta['revision'] if meta else 0,version=0,tendencies=[])

    def audit(self,db,scope,event,revision,**detail):
        # Keep provenance separate from live traits. Never copy withdrawn
        # wording, private chat or personal identifiers into the change log.
        db.execute('INSERT INTO growth_audit(scope,at,event,revision,detail) VALUES(?,?,?,?,?)',
                   (scope,self.clock(),event,revision,json.dumps(detail,sort_keys=True)))

    def audit_history(self,scope):
        with self.db() as db:
            return [dict(at=r['at'],event=r['event'],revision=r['revision'],detail=json.loads(r['detail']))
                    for r in db.execute('SELECT * FROM growth_audit WHERE scope=? ORDER BY seq DESC LIMIT 40',(scope,))]

    def _remove(self,db,scope,ids):
        if not ids:return
        previous = self._current(db, scope)['tendencies']
        db.execute('DELETE FROM growth_network WHERE scope=?',(scope,))
        for review,links in list(db.execute('SELECT review,links FROM growth_insights WHERE scope=?',(scope,))):
            if not ids.isdisjoint(json.loads(links)):
                db.execute('DELETE FROM growth_insights WHERE review=?',(review,))
        retired=[]
        for row in list(db.execute('SELECT version,sources FROM growth_versions WHERE scope=?',(scope,))):
            if set(json.loads(row['sources'])) & ids:
                retired.append(row['version'])
                db.execute('DELETE FROM growth_versions WHERE scope=? AND version=?',(scope,row['version']))
        db.executemany('DELETE FROM growth_experiences WHERE id=?',[(i,) for i in ids])
        db.execute('UPDATE growth_scopes SET epoch=epoch+1,revision=revision+1 WHERE scope=?',(scope,))
        # A later, independently grounded tendency can share a version with the withdrawn one.
        restored = self._current(db, scope)
        self.audit(db,scope,'source_removed',restored['revision'],withdrawn=len(ids),versions=sorted(retired))
        surviving = [trait for trait in previous if ids.isdisjoint(trait['evidence_ids'])
                     and ids.isdisjoint(trait.get('counter_ids',()))]
        if surviving != restored['tendencies']:
            sources = sorted({key for t in surviving for key in (*t['evidence_ids'],*t.get('counter_ids',()))})
            db.execute('INSERT INTO growth_versions VALUES(?,?,?,?,?,?,?)', (
                scope, restored['revision'], json.dumps(surviving, ensure_ascii=False), json.dumps(sources),
                '部分经历已失效，其余倾向仍有独立依据。', self.clock(), 'source_removed'))

    def epoch(self,scope,owner='',origin=''):
        with self.db() as db:return self._scope(db,scope,owner,origin)['epoch']

    def reconcile(self,scope,rows,owner='',origin='',expected_epoch=None,*,unavailable=()):
        assert all(r['scope']==scope and r['owner']==owner and r['origin']==origin for r in rows)
        prepared={}
        for row in rows:
            value=dict(row);value['id']=experience_id(row)
            prepared[value['id']]=value
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            meta=db.execute('SELECT epoch FROM growth_scopes WHERE scope=?',(scope,)).fetchone()
            if expected_epoch is not None and (meta['epoch'] if meta else 0)!=expected_epoch:return self._current(db,scope)
            self._scope(db,scope,owner,origin)
            old={r[0] for r in db.execute('SELECT id,episode FROM growth_experiences WHERE scope=?',(scope,))
                 if not (scope==GLOBAL and r[1].startswith(tuple(unavailable)))}
            self._remove(db,scope,old-set(prepared))
            for value in prepared.values():
                if value['id'] in old:continue
                db.execute('INSERT OR IGNORE INTO growth_experiences VALUES(?,?,?,?,?,?,?)',
                    (value['id'],scope,value['episode'],value['at'],value['day'],json.dumps(value['reference'],ensure_ascii=False),
                     json.dumps(value['payload'],ensure_ascii=False)))
            return self._current(db,scope)

    def scopes(self):
        with self.db() as db:return [dict(r) for r in db.execute("SELECT * FROM growth_scopes WHERE scope='global' OR owner<>''")]

    def retained(self,scope):
        with self.db() as db:
            if scope==GLOBAL:
                return [dict(id=r['id'],reference=json.loads(r['reference']),payload=json.loads(r['payload']))
                        for r in db.execute("SELECT id,reference,payload FROM growth_experiences WHERE scope=? AND episode GLOB 'own:*'",(scope,))]
            ids={i for r in db.execute('SELECT sources FROM growth_versions WHERE scope=?',(scope,)) for i in json.loads(r['sources'])}
            return [dict(id=r['id'],reference=json.loads(r['reference']),payload=json.loads(r['payload'])) for r in
                db.execute('SELECT id,reference,payload FROM growth_experiences WHERE scope=?',(scope,)) if r['id'] in ids]

    def current(self,scope):
        with self.db() as db:return self._current(db,scope)

    def has_world_experiences(self):
        with self.db() as db:
            return bool(db.execute("SELECT 1 FROM growth_experiences WHERE scope=? AND episode GLOB 'fishworld:*' LIMIT 1",
                                   (GLOBAL,)).fetchone())

    def review_feelings(self,claim,snapshot,*,verify=False):
        """Affect is context, not a new independent source. Keep attribution stable."""
        if claim['scope']!=GLOBAL:return
        offered={r['id']:r for r in claim['packet']['experiences']
                 if r['details'].get('nature')=='verified_fishworld_action'}
        if not offered:return
        with self.db() as db:
            for key,row in offered.items():
                ref=db.execute("SELECT reference FROM growth_experiences WHERE scope=? AND id=?",(GLOBAL,key)).fetchone()
                if not ref:continue  # An epoch mismatch invalidates the claim at finish.
                reference=json.loads(ref[0])
                if reference.get('source')=='world_history':continue
                item=snapshot.get('items',{}).get(reference.get('action_id'))
                detail=row['details']
                tag=detail['activity']+('' if detail['outcome']=='completed' else ':'+detail['outcome'])
                tones=[];notes=[]
                if (item and snapshot.get('scope')==reference['world_scope']
                        and item['tag']==tag and item['day']==row['day']):
                    tones=list(item['tones'])
                    notes=item.get('reflections',[])
                if verify:
                    if detail.get('felt',[])!=tones or detail.get('then',[])!=notes:
                        raise ValueError('Activity reflection changed during review')
                elif tones:
                    detail['felt']=tones
                    if notes:detail['then']=notes

    @staticmethod
    def _reviewed(db,scope):
        return {i for row in db.execute("SELECT evidence_ids FROM growth_reviews WHERE scope=? "
                "AND status IN ('applied','held','rejected','manual')",(scope,)) for i in json.loads(row[0])}

    @staticmethod
    def _catchups(db,today):
        return db.execute("SELECT count(*) FROM growth_reviews WHERE scope=? AND day=? "
                          "AND id GLOB 'growth-catchup:*'",(GLOBAL,today)).fetchone()[0]

    @staticmethod
    def _sample(fresh,occasion):
        # Interleave dates instead of leaving the middle of the archive for last.
        # Balance packet sizes so the final batch isn't a single stranded item.
        batches=(len(fresh)+REVIEW_SIZE-1)//REVIEW_SIZE
        size=(len(fresh)+batches-1)//batches
        indices={i*(len(fresh)-1)//(size-1) for i in range(size)}
        picked=[fresh[i] for i in sorted(indices)]
        if len({occasion(row) for row in picked})>=3:return picked
        # A dense run may contain many outcomes of just one activity. Preserve
        # the two date anchors and include independent occasions if available.
        seen={occasion(fresh[0]),occasion(fresh[-1])}
        extra=[]
        for row in fresh[1:-1]:
            key=occasion(row)
            if key not in seen:
                extra.append(row)
                seen.add(key)
                if len(seen)>=3:break
        return [fresh[0],*extra,fresh[-1]]

    def claim(self,scope,*,catchup=False):
        if catchup and scope!=GLOBAL:return None
        now=self.clock()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE');meta=self._scope(db,scope);current=self._current(db,scope)
            pending=db.execute("SELECT id,at FROM growth_reviews WHERE scope=? AND status='pending'",(scope,)).fetchall()
            if any(now-r['at']<900 for r in pending):return None
            if pending:
                db.execute("UPDATE growth_reviews SET status='failed',error='Interrupted' WHERE scope=? AND status='pending'",(scope,))
                self.audit(db,scope,'interrupted_review',meta['revision'],attempts=len(pending))
            last=db.execute('SELECT id,status,at FROM growth_reviews WHERE scope=? ORDER BY at DESC,rowid DESC LIMIT 1',(scope,)).fetchone()
            if catchup:
                if last and (last['status']=='manual' or now-last['at']<CATCHUP_INTERVAL):return None
                if self._catchups(db,day(now))>=CATCHUP_LIMIT:return None
            else:
                # Extra global work has its own allowance. It cannot consume a
                # relationship review or move the daily review's 24-hour clock.
                if last and last['id'].startswith('growth-catchup:'):
                    if now-last['at']<CATCHUP_INTERVAL:return None
                    last=db.execute("SELECT status FROM growth_reviews WHERE scope=? AND id NOT GLOB 'growth-catchup:*' "
                                    "ORDER BY at DESC,rowid DESC LIMIT 1",(scope,)).fetchone()
                cooldown=db.execute('SELECT at FROM growth_cooldowns WHERE scope=?',(scope,)).fetchone()
                interval=1800 if last and last['status'] in ('failed','stale') else 86400
                if cooldown and now-cooldown['at']<interval:return None
                budget=db.execute('SELECT count FROM growth_budget WHERE day=?',(day(now),)).fetchone()
                if budget and budget['count']>=2:return None
            # Failed, abandoned and stale attempts consume no evidence. Also
            # keep older unseen rows reachable if one day produced many events.
            used=self._reviewed(db,scope)
            rows=[dict(r) for r in db.execute('SELECT * FROM growth_experiences WHERE scope=? ORDER BY at,id',(scope,))]
            fresh=[r for r in rows if r['id'] not in used]
            backlog=scope==GLOBAL and len(fresh)>REVIEW_SIZE
            if catchup and not backlog:
                # Only finish a previously split batch. New experiences below
                # the packet limit belong to the ordinary daily review.
                split=db.execute("SELECT max(at) FROM growth_reviews WHERE scope=? AND id GLOB 'growth-*:batch:*' "
                                 "AND status IN ('applied','held','rejected')",(scope,)).fetchone()[0]
                if split is None:return None
                fresh=[r for r in fresh if r['at']<=split]
            if not fresh:return None
            if len(fresh)>REVIEW_SIZE:
                fresh=self._sample(fresh,occasion) if backlog else [*fresh[:REVIEW_SIZE-1],fresh[-1]]
            # The first completed review that saw an experience determines its provenance.
            # A later contextual appearance cannot turn a rejected/manual case into a new one.
            first={}
            for status,seen in db.execute("SELECT status,evidence_ids FROM growth_reviews WHERE scope=? "
                    "AND status IN ('held','rejected','manual','applied') ORDER BY at,rowid",(scope,)):
                for i in json.loads(seen):
                    if status=='manual':first[i]=status
                    else:first.setdefault(i,status)
            cited={key for r in db.execute('SELECT sources FROM growth_versions WHERE scope=?',(scope,)) for key in json.loads(r[0])}
            held={i for i,status in first.items() if status=='held' and i not in cited}
            priority=related_counters(rows,fresh,current['tendencies'])
            past,links=review_context(rows,fresh,held,REVIEW_SIZE-len(fresh),reserve=len(priority))
            pool=fresh+past
            if not independent(pool):return None
            chosen={r['id'] for r in past}
            contextual=[r for r in reversed(rows) if r['id'] in used and r['id'] not in chosen]
            if priority:contextual.sort(key=lambda r:r['id'] not in priority)
            all_rows=[*reversed(fresh),*past,*contextual[:REVIEW_SIZE-len(pool)]]
            prefix='growth-catchup:' if catchup else 'growth-review:'
            key=prefix+('batch:' if backlog else '')+digest([scope,meta['epoch'],current['revision'],now])[:32]
            ids=[r['id'] for r in all_rows]
            from .growth_archive import earlier_thoughts
            prior=earlier_thoughts(db,scope,rows,fresh,current['tendencies'])
            db.execute('INSERT INTO growth_reviews VALUES(?,?,?,?,?,?,?,?,?)',
                (key,scope,day(now),'pending',meta['epoch'],current['revision'],json.dumps(ids),now,''))
            if not catchup:
                db.execute('INSERT INTO growth_budget VALUES(?,1) ON CONFLICT(day) DO UPDATE SET count=count+1',(day(now),))
                db.execute('INSERT OR REPLACE INTO growth_cooldowns VALUES(?,?)',(scope,now))
            return dict(id=key,scope=scope,epoch=meta['epoch'],revision=current['revision'],
                packet=dict(scope='global' if scope==GLOBAL else 'relationship',current=current,
                    **({'上次想法（只供对照）':prior} if prior else {}),
                    new_evidence_ids=[r['id'] for r in fresh],related_held=links,experiences=[
                        {k:r[k] for k in ('id','episode','at','day')}|{'details':json.loads(r['payload'])} for r in all_rows]))

    def finish(self,claim,proposal=None,accepted=False,error=''):
        if accepted and proposal:
            from .growth_policy import parse_proposal
            proposal=parse_proposal(json.dumps(proposal,ensure_ascii=False),claim['packet'])
        now=self.clock();scope=claim['scope']
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE');meta=self._scope(db,scope)
            review=db.execute('SELECT status FROM growth_reviews WHERE id=?',(claim['id'],)).fetchone()
            if not review or review['status']!='pending':return False
            if (meta['epoch']!=claim['epoch'] or meta['revision']!=claim['revision']):
                db.execute("UPDATE growth_reviews SET status='stale' WHERE id=?",(claim['id'],))
                self.audit(db,scope,'stale',meta['revision'],review=claim['id'])
                return False
            state='failed' if error else ('held' if proposal and proposal['decision']=='hold' else 'rejected')
            action='growth'
            if accepted and proposal and proposal['decision'] in ('update','retire'):
                ids=set(proposal['evidence_ids'])|set(proposal.get('counter_ids',()))
                actual={r[0] for r in db.execute('SELECT id FROM growth_experiences WHERE scope=?',(scope,))}
                if not ids<=actual:raise ValueError('Personality evidence changed')
                traits=self._current(db,scope)['tendencies'];target=proposal['target_id']
                if target and target not in {t['id'] for t in traits}:raise ValueError('Personality target changed')
                prior=next((t for t in traits if t['id']==target),{})
                traits=[t for t in traits if t['id']!=target]
                if proposal['decision']=='retire':
                    action='retired'
                else:
                    from .self_context import trait_area
                    trait={k:proposal[k] for k in ('tendency','when','counterweight','evidence_ids')}
                    if proposal.get('counter_ids'):trait['counter_ids']=proposal['counter_ids']
                    if proposal.get('kind')=='expression':trait['kind']='expression'
                    trait['area']=proposal.get('area') or trait_area(prior or trait)
                    trait['id']=target or 'disposition:'+digest([scope,claim['id']])[:20]
                    traits.append(trait)
                sources=sorted({i for t in traits for i in (*t['evidence_ids'],*t.get('counter_ids',()))})
                version=meta['revision']+1
                db.execute('INSERT INTO growth_versions VALUES(?,?,?,?,?,?,?)',
                    (scope,version,json.dumps(traits,ensure_ascii=False),json.dumps(sources),proposal['reason'],now,action))
                db.execute('UPDATE growth_scopes SET revision=? WHERE scope=?',(version,scope));state='applied'
                # Prior snapshots remain available for rollback. Explicit
                # forgetting and source withdrawal still invalidate their data.
            if accepted and state in ('held','applied'):
                from .growth_archive import record_insight
                record_insight(db,claim,proposal,now)
            db.execute('UPDATE growth_reviews SET status=?,error=? WHERE id=?',(state,error[:100],claim['id']))
            change={}
            if state=='applied':
                change=dict(operation='retire' if action=='retired' else 'revise' if target else 'add',
                            cited=len(ids),target=target or trait['id'])
            self.audit(db,scope,state,meta['revision']+int(state=='applied'),review=claim['id'],
                       fresh=len(claim['packet']['new_evidence_ids']),error=bool(error),**change)
            return state=='applied'

    def forget(self,owner):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            scopes=[r[0] for r in db.execute('SELECT scope FROM growth_scopes WHERE owner=?',(str(owner),))]
            for scope in scopes:
                for table in ('growth_versions','growth_experiences','growth_reviews','growth_audit',
                              'growth_network','growth_insights','growth_recalls','growth_recall_sources'):
                    db.execute('DELETE FROM '+table+' WHERE scope=?',(scope,))
                db.execute("UPDATE growth_scopes SET owner='',origin='',epoch=epoch+1,revision=revision+1 WHERE scope=?",(scope,))
            return len(scopes)

    def rollback(self,scope,expected,target):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE');meta=self._scope(db,scope)
            if meta['revision']!=expected:raise ValueError('Personality version changed')
            traits=[];sources=[]
            if target:
                row=db.execute('SELECT * FROM growth_versions WHERE scope=? AND version=?',(scope,target)).fetchone()
                if not row:raise ValueError('Unknown personality version')
                traits=json.loads(row['traits']);sources=json.loads(row['sources'])
                actual={r[0] for r in db.execute('SELECT id FROM growth_experiences WHERE scope=?',(scope,))}
                if not set(sources)<=actual:raise ValueError('Rollback sources no longer available')
            version=meta['revision']+1;now=self.clock()
            db.execute('DELETE FROM growth_network WHERE scope=?',(scope,))
            db.execute('INSERT INTO growth_versions VALUES(?,?,?,?,?,?,?)',
                (scope,version,json.dumps(traits,ensure_ascii=False),json.dumps(sources),'Explicitly requested rollback',now,'rollback'))
            db.execute('UPDATE growth_scopes SET epoch=epoch+1,revision=? WHERE scope=?',(version,scope))
            ids=[r[0] for r in db.execute('SELECT id FROM growth_experiences WHERE scope=?',(scope,))]
            db.execute('INSERT INTO growth_reviews VALUES(?,?,?,?,?,?,?,?,?)',
                ('rollback:'+digest([scope,version]),scope,day(now),'manual',meta['epoch']+1,version,json.dumps(ids),now,''))
            db.execute('INSERT OR REPLACE INTO growth_cooldowns VALUES(?,?)',(scope,now))
            self.audit(db,scope,'rollback',version,target=target)
            return version

    def history(self,scope):
        with self.db() as db:
            return [dict(version=r['version'],at=r['at'],action=r['action'],reason=r['reason'],
                tendencies=json.loads(r['traits'])) for r in db.execute(
                    'SELECT * FROM growth_versions WHERE scope=? ORDER BY version DESC LIMIT 12',(scope,))]

    def status(self):
        with self.db() as db:
            reviewed=self._reviewed(db,GLOBAL)
            todo=[r['day'] for r in db.execute('SELECT id,day FROM growth_experiences WHERE scope=?',(GLOBAL,))
                  if r['id'] not in reviewed]
            today=day(self.clock())
            normal=db.execute('SELECT count FROM growth_budget WHERE day=?',(today,)).fetchone()
            yielded=db.execute("SELECT count(*) FROM growth_reviews WHERE scope=? AND day=? "
                               "AND id GLOB 'growth-catchup:*' AND error='ForegroundBusy'",(GLOBAL,today)).fetchone()[0]
            return dict(experiences=db.execute('SELECT count(*) FROM growth_experiences').fetchone()[0],
                global_unreviewed=len(todo),global_unreviewed_days=len(set(todo)),
                normal_attempts_today=normal[0] if normal else 0,catchup_attempts_today=self._catchups(db,today),
                catchup_yielded_today=yielded,catchup_limit=CATCHUP_LIMIT,catchup_interval_seconds=CATCHUP_INTERVAL,
                active_scopes=db.execute("SELECT count(*) FROM growth_scopes WHERE scope='global' OR owner<>''").fetchone()[0],
                applied_versions=db.execute("SELECT count(*) FROM growth_versions WHERE action='growth'").fetchone()[0],
                reviews={r[0]:r[1] for r in db.execute('SELECT status,count(*) FROM growth_reviews GROUP BY status')})


def perspective(state):
    return dict(version=state['version'],tendencies=[{k:t[k] for k in ('tendency','when','counterweight','kind','area') if k in t}
        for t in state['tendencies']])
