"""Verified generated works, scoped to the requesting person and conversation."""
from contextlib import closing
from functools import lru_cache
import datetime as dt
import hashlib
import logging
import os
import re
import shutil
from pathlib import Path
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time
from .drawing import MAX_IMAGE_BYTES
from .framing import image_facts
from dafeiyu.memory.owner_days import DAYS, ORIGIN, OWNER

LOG=logging.getLogger(__name__)
ARCHIVE_LIMIT=1024**3
FREE_RESERVE=1536*1024**2

# The delivery key in works.artifact also identifies promises and meetings. Keep
# it and the generation digest immutable, even when only a QQ copy survived.
GALLERY_SCHEMA=(
    """CREATE TABLE IF NOT EXISTS recovered_photos(
       work_id TEXT PRIMARY KEY, actor TEXT NOT NULL, origin TEXT NOT NULL,
       original_name TEXT NOT NULL, original_sha TEXT NOT NULL, completed REAL NOT NULL,
       kind TEXT NOT NULL CHECK(kind IN ('original','qq','preview')),
       filename TEXT NOT NULL UNIQUE, file_sha TEXT NOT NULL, size INTEGER NOT NULL CHECK(size>0),
       width INTEGER NOT NULL CHECK(width>0), height INTEGER NOT NULL CHECK(height>0),
       receipt_md5 TEXT NOT NULL, receipt_size INTEGER NOT NULL, restored REAL NOT NULL,
       CHECK(length(file_sha)=64 AND length(original_sha)=64 AND length(receipt_md5)=32),
       CHECK((kind='original' AND filename=original_name AND file_sha=original_sha)
          OR (kind IN ('qq','preview') AND file_sha<>original_sha AND
              filename IN ('drawing-'||kind||'-'||file_sha||'.png','drawing-'||kind||'-'||file_sha||'.jpg'))))""",
    """CREATE TRIGGER IF NOT EXISTS remove_recovered_photo AFTER DELETE ON works
       BEGIN DELETE FROM recovered_photos WHERE work_id=OLD.id; END""",
    """CREATE VIEW IF NOT EXISTS work_gallery AS
       SELECT w.id,w.actor,w.origin,COALESCE(p.filename,w.artifact) artifact,
              COALESCE(p.file_sha,w.sha) sha,w.description,w.completed,w.presentation,
              w.artifact original_name,w.sha original_sha,COALESCE(p.kind,'original') media_kind,
              p.work_id IS NOT NULL recovered
       FROM works w LEFT JOIN recovered_photos p ON p.work_id=w.id AND p.actor=w.actor
         AND p.origin=w.origin AND p.original_name=w.artifact AND p.original_sha=w.sha
         AND p.completed=w.completed"""
)

def _gallery(db):
    # Older offline archives may predate recovery support.
    row=db.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name='work_gallery'").fetchone()
    return 'work_gallery' if row else 'works'

@lru_cache(maxsize=48)
def _history_digest(path,device,inode,size,mtime,ctime):
    # Only cache the digest for repeated history views. Any file change
    # changes the key. An actual resend always hashes the file afresh.
    return hashlib.sha256(path.read_bytes()).hexdigest()


class WorkHistory:
    def __init__(self, image_dir, clock=time.time):
        self.image_dir=Path(image_dir).resolve();self.path=self.image_dir.parent/'works.db';self.clock=clock

    @staticmethod
    def schema(db):
        db.execute('CREATE TABLE IF NOT EXISTS works(id TEXT PRIMARY KEY,actor TEXT,origin TEXT,artifact TEXT,sha TEXT,description TEXT,completed REAL)')
        db.execute('CREATE TABLE IF NOT EXISTS scopes(actor TEXT,origin TEXT,epoch INTEGER,PRIMARY KEY(actor,origin))')
        db.execute('CREATE TABLE IF NOT EXISTS image_references(actor TEXT,origin TEXT,id TEXT,artifact TEXT,sha TEXT,at REAL,PRIMARY KEY(actor,origin))')
        if 'presentation' not in {r[1] for r in db.execute('PRAGMA table_info(works)')}:
            try:db.execute("ALTER TABLE works ADD COLUMN presentation TEXT NOT NULL DEFAULT 'artwork'")
            except sqlite3.OperationalError:
                if 'presentation' not in {r[1] for r in db.execute('PRAGMA table_info(works)')}:raise
        for statement in GALLERY_SCHEMA:db.execute(statement)
        db.execute('''CREATE TABLE IF NOT EXISTS drawing_jobs(
            token TEXT PRIMARY KEY,actor TEXT,origin TEXT,epoch INTEGER,privacy INTEGER,state TEXT,
            created REAL,updated REAL,work_id TEXT DEFAULT '',receipt TEXT DEFAULT '')''')
        db.execute('''CREATE TRIGGER IF NOT EXISTS drawing_jobs_forget AFTER DELETE ON works BEGIN
            DELETE FROM drawing_jobs WHERE work_id=OLD.id AND actor=OLD.actor AND origin=OLD.origin;
            END''')

    def begin(self, actor, origin):
        with closing(_connect_db(str(self.path),timeout=3)) as db,db:
            self.schema(db)
            db.execute('INSERT OR IGNORE INTO scopes VALUES(?,?,0)',(str(actor),str(origin)))
            epoch=db.execute('SELECT epoch FROM scopes WHERE actor=? AND origin=?',(str(actor),str(origin))).fetchone()[0]
        self.path.chmod(0o600)
        return epoch

    def artifact(self, path):
        path=Path(path).resolve()
        if path.parent!=self.image_dir or not path.is_file() or not 0<path.stat().st_size<=MAX_IMAGE_BYTES:
            raise ValueError('Work artifact is unavailable')
        return path,hashlib.sha256(path.read_bytes()).hexdigest()

    @property
    def archive(self):
        return self.image_dir.parent/'delivered'

    def _checked_file(self,row,*,listing=False):
        name=row['artifact']
        if not name or Path(name).name!=name:raise ValueError('Invalid work name')
        for folder in (self.image_dir,self.archive):
            p=folder/name
            if p.resolve()!=p or not p.is_file() or not 0<p.stat().st_size<=MAX_IMAGE_BYTES:continue
            st=p.stat()
            sig=(_history_digest(p,st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
                 if listing else hashlib.sha256(p.read_bytes()).hexdigest())
            if sig==row['sha']:return p
        raise ValueError('Verified photo is unavailable')

    def retain(self,db):
        """Run under the works write lock, at startup and after a confirmed
        send. Link only the owner's own verified originals. Space covers and
        reference photos are never eligible. No work on the text reply path.
        """
        folder=self.archive
        if folder.resolve()!=folder:raise ValueError('Unexpected archive path')
        folder.mkdir(mode=0o700,exist_ok=True)
        refs={name:sha for name,sha in db.execute(f'SELECT artifact,sha FROM {_gallery(db)} WHERE actor=? AND origin=?',
                                                 (OWNER,ORIGIN)) if name and Path(name).name==name}
        size=0
        for p in folder.glob('drawing-*'):
            if p.resolve()!=p or not p.is_file():continue
            if p.name not in refs and re.fullmatch(r'drawing-[0-9a-f-]{32,80}\.(png|webp|jpg)',p.name):
                p.unlink(missing_ok=True)
            else:size+=p.stat().st_size
        added=0
        for p in self.image_dir.glob('drawing-*'):
            dest=folder/p.name
            if p.name not in refs or dest.exists() or p.resolve()!=p or not p.is_file():continue
            n=p.stat().st_size
            if not 0<n<=MAX_IMAGE_BYTES or hashlib.sha256(p.read_bytes()).hexdigest()!=refs[p.name]:continue
            if size+n>ARCHIVE_LIMIT or shutil.disk_usage(folder).free<FREE_RESERVE+n:
                LOG.warning('[photo-archive] outcome=space_limit')
                break
            os.link(p,dest,follow_symlinks=False)
            size+=n;added+=1
        return added

    def archive_confirmed(self):
        if not self.path.is_file():return 0
        with closing(_connect_db(self.path,timeout=1)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            return self.retain(db)

    def _forget_archive(self,db,actor,origin,ident=None):
        if str(actor)!=OWNER or origin!=ORIGIN:return
        for name,sha in db.execute(f'SELECT artifact,sha FROM {_gallery(db)} WHERE actor=? AND origin=? AND (? IS NULL OR id=?)',
                                    (str(actor),origin,ident,ident)):
            if not name or Path(name).name!=name or not name.startswith('drawing-'):continue
            p=self.archive/name
            if p.is_file() and p.resolve()==p and p.stat().st_size<=MAX_IMAGE_BYTES:
                if hashlib.sha256(p.read_bytes()).hexdigest()==sha:p.unlink()

    def forget_selected(self,actor,origin,ids):
        if not ids or not self.path.is_file():return 0
        with closing(_connect_db(self.path,timeout=3))as db,db:
            db.execute('PRAGMA secure_delete=ON')
            db.execute('BEGIN IMMEDIATE')
            removed=0
            for ident in set(ids):
                self._forget_archive(db,actor,origin,ident)
                removed+=db.execute('DELETE FROM works WHERE actor=? AND origin=? AND id=?',
                                    (str(actor),origin,ident)).rowcount
            return removed

    def resolve(self,actor,origin,ident):
        if not self.path.is_file():raise ValueError('Image record is unavailable')
        with closing(_connect_db(self.path.as_uri()+'?mode=ro',uri=True,timeout=3)) as db:
            db.row_factory=sqlite3.Row
            row=db.execute(f'SELECT * FROM {_gallery(db)} WHERE actor=? AND origin=? AND id=?',(str(actor),str(origin),ident)).fetchone()
        owner=str(actor)==OWNER and origin==ORIGIN
        retained=owner and row and 'recovered' in row.keys() and row['recovered']
        limit=DAYS if owner else 7
        if not row or self.clock()<row['completed'] or (
                not retained and self.clock()-row['completed']>limit*86400):
            raise ValueError('Image record is unavailable')
        return self._checked_file(row),dict(row)

    def remember_reference(self,actor,origin,raw,expected_epoch):
        from .drawing import validate_image
        raw,suffix,_=validate_image(raw);sha=hashlib.sha256(raw).hexdigest()
        scope=hashlib.sha256((str(actor)+'\n'+origin).encode()).hexdigest()[:20]
        directory=self.image_dir.parent/'references';directory.mkdir(mode=0o700,exist_ok=True)
        name=scope+'-'+sha+suffix;path=directory/name;key='reference:'+sha[:24]
        with closing(_connect_db(str(self.path),timeout=3)) as db,db:
            self.schema(db);db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT epoch FROM scopes WHERE actor=? AND origin=?',(str(actor),origin)).fetchone()
            if not row or row[0]!=expected_epoch:return None
            old=db.execute('SELECT artifact FROM image_references WHERE actor=? AND origin=?',(str(actor),origin)).fetchone()
            if not path.exists():path.write_bytes(raw);path.chmod(0o600)
            db.execute('INSERT OR REPLACE INTO image_references VALUES(?,?,?,?,?,?)',(str(actor),origin,key,name,sha,self.clock()))
        if old and old[0]!=name:
            previous=(directory/old[0]).resolve()
            if previous.parent==directory.resolve():previous.unlink(missing_ok=True)
        return key

    def reference(self,actor,origin):
        if not self.path.is_file():return None
        with closing(_connect_db(self.path.as_uri()+'?mode=ro',uri=True,timeout=3)) as db:
            db.row_factory=sqlite3.Row
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='image_references'").fetchone():return None
            row=db.execute('SELECT * FROM image_references WHERE actor=? AND origin=?',(str(actor),origin)).fetchone()
        if not row:return None
        directory=(self.image_dir.parent/'references').resolve();path=(directory/row['artifact']).resolve()
        if path.parent!=directory or not path.is_file() or not 0<path.stat().st_size<=12*1024*1024:return None
        if hashlib.sha256(path.read_bytes()).hexdigest()!=row['sha']:return None
        return dict(id=row['id'],path=path,at=row['at'])

    def record(self, actor, origin, path, description, expected_epoch=0,presentation='artwork',*,job=None):
        image_facts(presentation)
        path,sha=self.artifact(path);now=self.clock()
        key='drawing:'+hashlib.sha256((str(actor)+'\n'+str(origin)+'\n'+path.name).encode()).hexdigest()[:24]
        with closing(_connect_db(str(self.path),timeout=3)) as db,db:
            self.schema(db);db.execute('BEGIN IMMEDIATE')
            epoch=db.execute('SELECT epoch FROM scopes WHERE actor=? AND origin=?',(str(actor),str(origin))).fetchone()
            if (epoch[0] if epoch else 0)!=expected_epoch:return None
            if job is not None:
                if (not job.mid or not db.execute("UPDATE drawing_jobs SET state='sent',updated=?,work_id=?,receipt=? "
                        "WHERE token=? AND actor=? AND origin=? AND epoch=? AND privacy=? AND state='uploading'",
                        (now,key,job.mid,job.token,str(actor),str(origin),expected_epoch,job.epoch)).rowcount):
                    raise ValueError('Missing photo delivery reservation')
            db.execute('INSERT OR IGNORE INTO works(id,actor,origin,artifact,sha,description,completed,presentation) VALUES(?,?,?,?,?,?,?,?)',
                (key,str(actor),str(origin),path.name,sha,str(description)[:1500],now,presentation))
            # The existing history retention policy is independent of the hot image cache.
            # Explicitly restored owner photos survive ordinary cache turnover.
            # Owner-directed forgetting still removes the file and its mapping.
            db.execute('''DELETE FROM works WHERE (completed<? AND NOT EXISTS(
                          SELECT 1 FROM recovered_photos p WHERE p.work_id=works.id))
                          OR ((origin<>? OR actor<>?) AND completed<?)''',
                       (now-DAYS*86400, ORIGIN, OWNER, now-7*86400))
            db.execute('DELETE FROM works WHERE id IN (SELECT id FROM works WHERE origin<>? OR actor<>? ORDER BY completed DESC LIMIT -1 OFFSET 1000)', (ORIGIN,OWNER))
            db.execute('''DELETE FROM works WHERE id IN (SELECT id FROM works WHERE origin=? AND actor=?
                          AND NOT EXISTS(SELECT 1 FROM recovered_photos p WHERE p.work_id=works.id)
                          ORDER BY completed DESC LIMIT -1 OFFSET 3000)''', (ORIGIN,OWNER))
            if str(actor)==OWNER and origin==ORIGIN:
                try:self.retain(db)
                except (OSError,ValueError) as error:
                    LOG.warning('[photo-archive] outcome=unavailable kind=%s',type(error).__name__)
        self.path.chmod(0o600)
        return key

    def recent(self, actor, origin):
        if not self.path.is_file():return []
        with closing(_connect_db(self.path.as_uri()+'?mode=ro',uri=True,timeout=3)) as db:
            db.row_factory=sqlite3.Row;db.execute('PRAGMA query_only=ON')
            rows=db.execute(f'SELECT * FROM {_gallery(db)} WHERE actor=? AND origin=? ORDER BY completed DESC LIMIT 6',
                (str(actor),str(origin))).fetchall()
        result=[]
        for row in rows:
            try:
                if not 0<=self.clock()-row['completed']<=7*86400:continue
                self._checked_file(row,listing=True)
                result.append(dict(id=row['id'],kind='drawing',description=row['description'],
                    media_kind=row['media_kind'] if 'media_kind' in row.keys() else 'original',
                    **image_facts(row['presentation'] if 'presentation' in row.keys() else 'artwork'),
                    day=dt.datetime.fromtimestamp(row['completed'],dt.timezone(dt.timedelta(hours=8))).date().isoformat(),
                    completed_at=row['completed'],delivery='sent',visibility='this_person_and_session',
                    description_is_generation_request_not_visual_inspection=True))
            except (OSError,ValueError):continue
        return result

    def forget(self, actor, origin):
        if not self.path.is_file():return 0
        with closing(_connect_db(str(self.path),timeout=3)) as db,db:
            self.schema(db);db.execute('BEGIN IMMEDIATE')
            db.execute('PRAGMA secure_delete=ON')
            db.execute('INSERT OR IGNORE INTO scopes VALUES(?,?,0)',(str(actor),str(origin)))
            db.execute('UPDATE scopes SET epoch=epoch+1 WHERE actor=? AND origin=?',(str(actor),str(origin)))
            db.execute('DELETE FROM drawing_jobs WHERE actor=? AND origin=?',(str(actor),str(origin)))
            self._forget_archive(db,actor,origin)
            saved=db.execute('SELECT artifact FROM image_references WHERE actor=? AND origin=?',(str(actor),str(origin))).fetchone()
            db.execute('DELETE FROM image_references WHERE actor=? AND origin=?',(str(actor),str(origin)))
            count=db.execute('DELETE FROM works WHERE actor=? AND origin=?',(str(actor),str(origin))).rowcount
        if saved:
            directory=(self.image_dir.parent/'references').resolve();path=(directory/saved[0]).resolve()
            if path.parent==directory:path.unlink(missing_ok=True)
        return count+bool(saved)
