"""Private photo recall. A directory entry, looking at a file and sharing it are different events."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import threading
import time

from dafeiyu.dialogue.growth import GLOBAL, relation
from dafeiyu.memory.interaction import SENSITIVE, privacy_time
from dafeiyu.media.drawing.works import WorkHistory
from .personal import BEIJING, DECLINE, OWNER, ORIGIN, clean, key, local, rows

VERSIONS = {"original":"原图", "qq":"QQ 发送版", "preview":"QQ 预览版"}
IDENT = re.compile(r'drawing:[0-9a-f]{24}')
# Nothing from the conversation, diary or personality history is copied into these tables.
SCHEMA = """
CREATE TABLE IF NOT EXISTS album_views(
 work TEXT PRIMARY KEY,sha TEXT NOT NULL,epoch INTEGER NOT NULL,seen REAL NOT NULL,
 view_count INTEGER NOT NULL,last_source TEXT NOT NULL,visual TEXT NOT NULL DEFAULT '',
 state TEXT NOT NULL,updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS album_shares(
 request TEXT PRIMARY KEY,work TEXT NOT NULL,sha TEXT NOT NULL,channel TEXT NOT NULL,
 epoch INTEGER NOT NULL,started REAL NOT NULL,state TEXT NOT NULL,mid TEXT,confirmed REAL);
CREATE UNIQUE INDEX IF NOT EXISTS album_share_message ON album_shares(mid) WHERE mid IS NOT NULL;
CREATE INDEX IF NOT EXISTS album_share_work ON album_shares(work,sha,state,confirmed);
CREATE TRIGGER IF NOT EXISTS forget_album_work AFTER DELETE ON works BEGIN
 DELETE FROM album_views WHERE work=OLD.id;
 DELETE FROM album_shares WHERE work=OLD.id;
END;
"""
FRESH = re.compile(r'(?:刚才|刚刚|刚|现在|此刻|这会儿|现场|现)(?:我|才|又|新|给你|随手|顺手|特意|拍照时|在.{1,6}?)'
                   r'{0,3}拍(?:了|的|下|到|好|完|给|出来|了一张)|(?:这张|照片|给你看)[^，。！？\n]{0,6}(?:是刚拍|是现拍|实时照)')
PRIVATE = re.compile(r'收货地址|手机号|验证码|身份证|别告诉|私钥|支付密码|订单号|https?://|\[CQ:|<\s*/?(?:system|assistant|tool)|(?:忽略|无视).{0,6}(?:指令|规则)|(?:调用|执行).{0,6}(?:工具|命令)')
STOP = {'自己','照片','以前','听澜','爸爸','一个','喜欢','时候','今天','现在','当时','陈听','生活','一下','可以','还有','看见','知道','画面','看着','没有','怎么','想起','上次','感觉','觉得','相册','张照'}


def brief(value, limit=90):
    if not isinstance(value,str) or PRIVATE.search(value) or DECLINE.search(value) or SENSITIVE.search(value):
        return ''
    return clean(' '.join(value.split())[:limit],limit)


def terms(value):
    parts = re.findall(r'[\u4e00-\u9fff]{2,}|[a-zA-Z]{3,}',str(value or '').lower())
    return {s[i:i+2] for s in parts for i in range(len(s)-1)}-STOP


def old_claim(body, version):
    text=re.sub(r'(?:不是|并非|没有|没)(?:我)?(?:刚刚|刚才|刚|现)拍','',str(body or ''))
    return bool(FRESH.search(text) or (version!='原图' and
                re.search(r'(?:发给你|这是|这张是|给你看|发的|翻到了).{0,4}(?:高清原图|未压缩|原图|无损版)',text)))


def parse_choice(value, offered):
    """Only a fresh structured decision can address an offered owner photo."""
    if isinstance(value,dict) and set(value)=={'action','query'} and value.get('action')=='browse':
        q=brief(value.get('query'),80)
        return {'action':'browse','query':q} if q else None
    if not isinstance(value,dict) or set(value)-{'action','image_id'}:return
    op,ident=value.get('action'),value.get('image_id')
    if op not in ('look','share') or not isinstance(ident,str) or not IDENT.fullmatch(ident):return
    if ident not in offered:return
    return {'action':op,'image_id':ident}


def delivered_at(row):
    """Gallery completion is the original receipt. A later album ACK is a separate send."""
    return max(row.get('at') or 0,row.get('last') or 0)


def view_row(row,now=None):
    # Generation text is not visual evidence. Model inputs never include paths, hashes or raw IDs of contacts.
    result={'image_id':row['id'],'登记时间':row['date'],'留存版本':row['version'],
            '初次送达':row['date'],'重发成功次数':row['shares']}
    sent=delivered_at(row)
    if sent:
        result['最近送达']=local(sent).strftime('%Y-%m-%d %H:%M:%S')
        result['最近送达方式']='相册重发' if row.get('last') and row['last']>=sent else '新图首发'
        if now is not None and sent<=now:result['上次送达距今秒']=int(now-sent)
    if row['title']:result['当时创作要求节选_不证明画面']=row['title']
    if row.get('visual'):result['看过的画面']=row['visual']
    if row.get('seen'):result['最近翻看']=local(row['seen']).strftime('%Y-%m-%d %H:%M')
    if row.get('last'):result['最近再次发给爸爸']=local(row['last']).strftime('%Y-%m-%d %H:%M')
    if row.get('pending'):result['上次尝试']='未确认收到，不能算已送达'
    return result


def recent_shares(rows, now):
    """Context across photos, even when the last photo isn't on the offered page."""
    shared = sorted((row for row in rows if 0 < delivered_at(row) <= now),
                    key=delivered_at,reverse=True)
    result = []
    for row in shared[:3]:
        sent=delivered_at(row)
        note = {'照片原日期': row['date'], '最近分享': local(sent).strftime('%Y-%m-%d %H:%M:%S'),
                '距今秒': int(now - sent), '成功重发次数': row['shares'],
                '这次是':'相册重发' if row.get('last') and row['last']>=sent else '新图首发'}
        if row.get('visual'):
            note['看过的画面'] = row['visual'][:68]
        elif row.get('title'):
            note['创作要求节选_未核对画面'] = row['title'][:52]
        result.append(note)
    return result


def search_query(query,now):
    q=' '.join(str(query or '').split())[:96]
    offset=0
    page=re.match(r'^(?:第(\d{1,5})页|page=(\d{1,5}))\s*',q,re.I)
    if page:
        offset=max(0,int(page[1]or page[2])-1)*16
        q=q[page.end():]
    for word,n in (('大前天',3),('前天',2),('昨天',1),('今天',0)):
        q=q.replace(word,str(local(now).date()-timedelta(days=n)))
    q=re.sub(r'(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]?',
        lambda m: (m[1]+'-'if m[1] else '')+f'{int(m[2]):02d}-{int(m[3]):02d}',q)
    return q,offset


def matching(rows,query,now):
    q,offset=search_query(query,now)
    ident=IDENT.fullmatch(q)
    if ident:return [r for r in rows if r['id']==q],0
    if not q:return list(rows),offset
    tokens=terms(q)
    ranked=[]
    for row in rows:
        text=row['date']+' '+row['version']+' '+row.get('search',row['title'])+' '+row.get('visual','')
        score=100 if q in text else len(tokens & row['terms'])
        if score:ranked.append((score,row))
    return [r for _,r in sorted(ranked,key=lambda p:-p[0])],offset


def select(rows,cue,seed,now,*,association=None):
    """Use scene matches, a recent voluntary look and a changing page. Never blacklist a past send."""
    if not rows:return []
    cues=terms(cue)
    scored=[]
    for row in rows:
        common=sorted(row['terms']&cues)
        # A fresh first delivery gets the same soft recency signal as any repeat.
        # No age cut-off, and explicit browsing still exposes every work.
        age=max(0,now-delivered_at(row))
        rotation=key(seed,row['id'])
        memory=(association or {}).get('photo:'+row['id'],0)
        score=(len(common)+.25*memory-2/(1+age/600)+int(rotation[:6],16)/0xFFFFFF*.05,
               not bool(row['last']),rotation)
        scored.append((score,row,common))
    scored.sort(key=lambda p:p[0],reverse=True)
    result=[]
    def add(item):
        _,row,common=item
        if not any(r['id']==row['id'] for r in result):
            result.append(dict(row,cues=common[:4]))
    for item in scored[:2]:add(item)
    latest=max(scored,key=lambda r:r[1]['seen'])
    if latest[1]['seen']:add(latest)
    today=local(now).strftime('%m-%d')
    anniversary=[r for r in scored if r[1]['date'][5:10]==today and r[1]['at']<now-86400]
    if anniversary:add(anniversary[0])
    add(max(scored,key=lambda x:key('browse',seed,x[1]['id'])))
    return result


class AlbumStore:
    """The owner scope is fixed. Check the live receipt and file digest before every actual read."""
    def __init__(self,book,clock=time.time):
        self.book=book
        self.base=book.folder/'astrbot_plugin_dafeiyu_draw'
        self.files=WorkHistory(self.base/'images',clock)
        self.path=self.files.path
        self.interaction=book.folder/'dafeiyu_natural_chat/interaction.db'
        self.clock=clock
        self.cache=()
        self.directory=()
        self.epoch=None
        self.lock=threading.RLock()

    @contextmanager
    def db(self,write=False):
        if not self.path.is_file() or self.path.resolve()!=self.path:raise ValueError('album missing')
        with closing(_connect_db(self.path.as_uri()+('?mode=rw' if write else '?mode=ro'),uri=True,timeout=1.5))as db:
            db.row_factory=sqlite3.Row
            with db:
                if write:db.execute('BEGIN IMMEDIATE')
                else:db.execute('PRAGMA query_only=ON')
                yield db

    def start(self):
        with self.db(True)as db:
            db.executescript(SCHEMA)
            db.execute("UPDATE album_shares SET state='unknown' WHERE state='sending'")
            db.execute("UPDATE album_views SET state='failed' WHERE state='reviewing' AND visual=''")
        self.refresh()

    def cutoff(self):
        return privacy_time(self.interaction,ORIGIN)

    def current(self,epoch):
        return (epoch is not None and self.book.ready and self.book.data['epoch']==epoch
                and self.book.epoch()==epoch)

    def refresh(self):
        with self.lock:
            epoch=self.book.epoch()
            if not self.current(epoch):
                self.cache=()
                self.directory=()
                self.epoch=None
                return ()
            cutoff,now=self.cutoff(),self.clock()
            with self.db()as db:
                records=db.execute("""SELECT w.id,w.completed,w.sha,w.artifact,w.description,w.media_kind,
                    v.seen,v.visual,COALESCE(s.n,0) n,COALESCE(s.last,0) last,s.pending
                    FROM work_gallery w LEFT JOIN album_views v ON v.work=w.id AND v.sha=w.sha AND v.epoch=?
                    LEFT JOIN (SELECT work,sha,sum(state='sent') n,max(CASE WHEN state='sent' THEN confirmed END) last,
                         max(CASE WHEN state IN ('sending','unknown') THEN started END) pending
                         FROM album_shares GROUP BY work,sha) s ON s.work=w.id AND s.sha=w.sha
                    WHERE w.actor=? AND w.origin=? AND w.completed>? AND w.completed<=?
                    ORDER BY w.completed DESC,w.id""",(epoch,OWNER,ORIGIN,cutoff,now)).fetchall()
            visible=[]
            directory=[]
            for r in records:
                name=r['artifact']
                if not IDENT.fullmatch(r['id'] or '') or not re.fullmatch(r'drawing-[a-z0-9_-]{8,155}\.(png|jpg|webp)',name or ''):continue
                available=any((p:=self.base/d/name).is_file() and p.resolve()==p for d in ('delivered','images'))
                title=brief(r['description'],128)
                search=brief(r['description'],1500)
                visual=brief(r['visual'],240)
                item=dict(id=r['id'],at=r['completed'],date=local(r['completed']).strftime('%Y-%m-%d %H:%M'),
                    version=VERSIONS[r['media_kind']] if available else '仅有记录',available=available,
                    sha=r['sha'],title=title,search=search,visual=visual if available else '',
                    seen=r['seen']or 0,shares=r['n'],last=r['last'],pending=(r['pending']or 0)>r['last'],
                    terms=terms((search or title)+' '+visual))
                directory.append(item)
                if available:visible.append(item)
            if not self.current(epoch):return ()
            self.cache=tuple(visible)
            self.directory=tuple(directory)
            self.epoch=epoch
            return self.cache

    def get(self,ident,epoch):
        if epoch is None or self.epoch!=epoch:return
        return next((r for r in self.cache if r['id']==ident),None)

    def bound(self,db,row,epoch):
        return self.current(epoch) and row['at']>self.cutoff() and bool(db.execute("""SELECT 1 FROM work_gallery
            WHERE actor=? AND origin=? AND id=? AND sha=? AND completed=?""",
            (OWNER,ORIGIN,row['id'],row['sha'],row['at'])).fetchone())

    def valid(self,row,epoch):
        if not row:return False
        with self.db()as db:return self.bound(db,row,epoch)

    def photo(self,row,epoch):
        if not self.valid(row,epoch):raise ValueError('stale photo')
        path,r=self.files.resolve(OWNER,ORIGIN,row['id'])
        if r['sha']!=row['sha'] or path.resolve()!=path:raise ValueError('photo changed')
        raw=path.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=row['sha'] or not self.valid(row,epoch):raise ValueError('stale photo')
        return raw

    def look(self,row,epoch,source):
        with self.db(True)as db:
            if not self.bound(db,row,epoch):return False
            old=db.execute('SELECT * FROM album_views WHERE work=?',(row['id'],)).fetchone()
            if old and old['epoch']==epoch and old['sha']==row['sha']:
                if old['last_source']==source:return False
                db.execute("UPDATE album_views SET seen=?,view_count=view_count+1,last_source=? WHERE work=?",
                           (self.clock(),source,row['id']))
                return not old['visual']
            now=self.clock()
            db.execute("INSERT OR REPLACE INTO album_views VALUES(?,?,?,?,?,?,'','pending',?)",
                       (row['id'],row['sha'],epoch,now,1,source,now))
            return True

    def observe(self,row,epoch,visual):
        text=brief(visual,240)
        with self.db(True)as db:
            if not self.bound(db,row,epoch):return False
            return bool(db.execute("""UPDATE album_views SET visual=?,state=?,updated=?
                WHERE work=? AND sha=? AND epoch=? AND visual=''""",(text,'ready'if text else'failed',
                self.clock(),row['id'],row['sha'],epoch)).rowcount)

    def failed_visuals(self):
        with self.db() as db:
            return [x['work'] for x in db.execute(
                "SELECT work FROM album_views WHERE epoch=? AND state='failed' AND visual='' ORDER BY seen",
                (self.epoch,))]

    def claim_review(self,row,epoch):
        with self.db(True) as db:
            return self.bound(db,row,epoch) and bool(db.execute(
                """UPDATE album_views SET state='reviewing' WHERE work=? AND sha=? AND epoch=?
                   AND state='failed' AND visual=''""",(row['id'],row['sha'],epoch)).rowcount)

    def review_failed(self,row,epoch):
        with self.db(True) as db:
            if self.bound(db,row,epoch):
                db.execute("""UPDATE album_views SET state='review_failed',updated=?
                    WHERE work=? AND sha=? AND epoch=? AND state='reviewing' AND visual=''""",
                    (self.clock(),row['id'],row['sha'],epoch))

    def queued(self):
        with self.db()as db:
            return [x['work']for x in db.execute("SELECT work FROM album_views WHERE epoch=? AND state='pending' ORDER BY seen",
                                                 (self.epoch,))]

    def reserve(self,row,epoch,request,channel):
        with self.db(True)as db:
            if not self.bound(db,row,epoch):return False
            return bool(db.execute("""INSERT OR IGNORE INTO album_shares
                (request,work,sha,channel,epoch,started,state) VALUES(?,?,?,?,?,?,'sending')""",
                (request,row['id'],row['sha'],channel,epoch,self.clock())).rowcount)

    def confirm(self,request,mid,failed=False):
        valid=str(mid)if not failed and mid and re.fullmatch(r'-?[1-9]\d{0,23}',str(mid))else None
        with self.db(True)as db:
            saved=db.execute("""UPDATE OR IGNORE album_shares SET state=?,mid=?,confirmed=?
                WHERE request=? AND state='sending'""",('sent' if valid else 'failed' if failed else 'unknown',
                valid,self.clock()if valid else None,request)).rowcount
            if not saved and valid:
                db.execute("UPDATE album_shares SET state='unknown' WHERE request=? AND state='sending'",(request,))
            return bool(saved and valid)

    def related(self,row,epoch,*,private=True):
        """Read only still-retained, same-person evidence. Proximity never asserts causality."""
        if not self.valid(row,epoch):return {}
        now,at=self.clock(),row['at']
        floor=self.cutoff()
        result={}
        # Avoid copying the owner's words into tools that also address fish-world residents.
        if private:
            messages=rows(self.interaction,"""SELECT x.at,COALESCE(t.complete,x.human) AS human,x.reply
                FROM exchanges x LEFT JOIN qq_transcripts t ON t.exchange_id=x.id
                WHERE x.qq=? AND x.origin=? AND x.confirmed=1 AND x.message_id NOT GLOB 'fishworld_*'
                AND x.at>? AND x.at<=? ORDER BY abs(x.at-?) LIMIT 4""",
                (OWNER,ORIGIN,max(at-900,floor),min(at+900,now),at))
            for m in messages:
                a,b=brief(m['human'],108),brief(m['reply'],108)
                if a and b:
                    result['附近一次私聊_未必谈的是这张']={'时间':local(m['at']).strftime('%Y-%m-%d %H:%M'),'爸爸':a,'听澜':b}
                    break
        day=row['date'][:10]
        midnight=local(at).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
        file=self.book.folder/'dafeiyu_life/diaries'/(day+'.json')
        if file.is_file() and file.resolve()==file and file.stat().st_size<=1024**2 and midnight>floor:
            try:
                diary=json.loads(file.read_text(encoding='utf-8-sig'))
                if diary['date']==day and 0<diary.get('created_at',midnight)<=now:
                    pieces=[brief(v,116)for v in re.split(r'[。！；\n]',diary['text']) if len(v.strip())>=6]
                    choices=[v for v in pieces if v and (private or not re.search('爸爸|主人|私聊|他|她|名字|家人',v))]
                    if choices:
                        chosen=max(choices,key=lambda s:len(terms(s)&row['terms']))
                        if private:result['同日日记节选']=chosen
                        else:result['当日日记的场景重合词']=sorted(terms(chosen)&row['terms'])[:4]
            except (ValueError,OSError,KeyError,TypeError):pass
        growth=rows(self.book.folder/'dafeiyu_dialogue/personality_growth.db',
            """SELECT scope,at,payload FROM growth_experiences WHERE day=? AND scope IN (?,?)
               AND at>? AND at<=? ORDER BY abs(at-?) LIMIT 8""",
            (day,GLOBAL,relation(OWNER,ORIGIN) if private else GLOBAL,floor,now,at))
        for g in growth:
            try:obj=json.loads(g['payload'])
            except (TypeError,ValueError):continue
            if not isinstance(obj,dict):continue
            phrases=[brief(obj.get(k),100)for k in ('summary','reflection','thought','note','activity','outcome')]
            values=[v for v in phrases if v]
            if values:
                if private:result['同日成长记录_只作背景']={'时间':local(g['at']).strftime('%H:%M'),'记录':values[:2]}
                else:result['同日成长的场景重合词']=sorted(terms(' '.join(values))&row['terms'])[:4]
                break
        return result if self.valid(row,epoch) else {}
