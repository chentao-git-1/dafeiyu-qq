"""Rebuildable lexical source index. Stores hashes/term hashes, never old source bodies."""
from contextlib import closing
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from dafeiyu.storage import connect as _connect_db

from .retrieval import terms

VERSION = 'lexical-cjk-2-3-v1'


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class SourceIndex:
    def __init__(self, path):
        self.path = Path(path)
        # One immutable snapshot of opaque term sets. No query, quote or private text.
        self._warm_terms = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(_connect_db(str(self.path), timeout=3)) as db, db:
            db.executescript('CREATE TABLE IF NOT EXISTS index_meta(key TEXT PRIMARY KEY,value TEXT);'
                'CREATE TABLE IF NOT EXISTS indexed(scope TEXT,id TEXT,signature TEXT,terms TEXT,PRIMARY KEY(scope,id));')
        self.path.chmod(0o600)

    @staticmethod
    def scope(turn):
        return fingerprint([turn.actor, turn.origin, turn.platform])

    def sync(self, turn, items, provider_version='none'):
        scope = self.scope(turn)
        rows = [item for item in items if item.visible_to(turn)]
        version = VERSION + ':' + str(provider_version)
        with closing(_connect_db(str(self.path), timeout=3)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute("SELECT value FROM index_meta WHERE key='version'").fetchone()
            if not prior or prior[0] != version:
                db.execute('DELETE FROM indexed')
                db.execute("INSERT OR REPLACE INTO index_meta VALUES('version',?)", (version,))
            offered = {row.id for row in rows}
            for (eid,) in db.execute('SELECT id FROM indexed WHERE scope=?', (scope,)).fetchall():
                if eid not in offered:
                    db.execute('DELETE FROM indexed WHERE scope=? AND id=?', (scope, eid))
            for row in rows:
                signature = fingerprint(row.data())
                old = db.execute('SELECT signature FROM indexed WHERE scope=? AND id=?', (scope, row.id)).fetchone()
                if old and old[0] == signature:
                    continue
                tokens = [fingerprint(word) for word in terms(row.text)]
                db.execute('INSERT OR REPLACE INTO indexed VALUES(?,?,?,?)',
                           (scope, row.id, signature, json.dumps(tokens)))
        return rows

    def rank(self, turn, query, items, limit=16):
        keys = {fingerprint(t) for t in terms(query)}
        current = {row.id: row for row in items if row.visible_to(turn)}
        with closing(_connect_db(str(self.path), timeout=3)) as db:
            cached = db.execute('SELECT id,signature,terms FROM indexed WHERE scope=?', (self.scope(turn),)).fetchall()
        docs = [(current[eid], set(json.loads(words))) for eid, sig, words in cached
                if eid in current and fingerprint(current[eid].data()) == sig]
        return self._rank(keys,docs,limit)

    def preview(self,turn,query,items,limit=16):
        """Speculative CPU only, never publish a source or write the shared index."""
        scope=self.scope(turn)
        current={v.id:v for v in items if v.visible_to(turn)}
        cached=self._warm_terms
        pool=cached[1] if cached and cached[0]==scope else {}
        signatures={eid:fingerprint(v.data()) for eid,v in current.items()}
        docs=[]
        for eid,row in current.items():
            signature=signatures[eid]
            words=pool.get(signature)
            if words is None:words=frozenset(fingerprint(w)for w in terms(row.text))
            docs.append((row,words))
        selected=self._rank({fingerprint(k)for k in terms(query)},docs,limit)
        return scope,fingerprint(query),limit,signatures,tuple(r.id for r in selected)

    def sync_and_rank(self,turn,query,items,limit=16,provider_version='none',*,preview=None,on_hit=None):
        """Same complete candidate set, signatures and scoring in a single snapshot."""
        scope=self.scope(turn)
        keys={fingerprint(t) for t in terms(query)}
        current={v.id:v for v in items if v.visible_to(turn)}
        signatures={eid:fingerprint(v.data()) for eid,v in current.items()}
        version=VERSION+':'+str(provider_version)
        warm=self._warm_terms
        cache=warm[1] if warm and warm[0]==scope else {}
        # Always check the current ACL, privacy epoch (at the caller) and every source.
        # A completed follow-up preview can supply order, never body text or authority.
        reusable=(preview is not None and preview[:4]==(scope,fingerprint(query),limit,signatures)
                  and all(eid in current for eid in preview[4]))
        with closing(_connect_db(str(self.path), timeout=3)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            prior=db.execute("SELECT value FROM index_meta WHERE key='version'").fetchone()
            if not prior or prior[0]!=version:
                db.execute('DELETE FROM indexed')
                db.execute("INSERT OR REPLACE INTO index_meta VALUES('version',?)",(version,))
            saved=dict(db.execute('SELECT id,signature FROM indexed WHERE scope=?',(scope,)))
            stale=saved.keys()-current.keys()
            if stale:
                db.executemany('DELETE FROM indexed WHERE scope=? AND id=?',[(scope,eid) for eid in stale])
            edits=[];fresh={}
            for eid,row in current.items():
                signature=signatures[eid]
                if saved.get(eid)==signature:
                    if signature in cache:fresh[signature]=cache[signature]
                    continue
                values=[fingerprint(word) for word in terms(row.text)]
                fresh[signature]=frozenset(values)
                edits.append((scope,eid,signature,json.dumps(values)))
            if edits:
                db.executemany('INSERT OR REPLACE INTO indexed VALUES(?,?,?,?)',edits)
            if len(fresh)<len(current):
                missing=[eid for eid,sig in signatures.items() if sig not in fresh]
                for offset in range(0,len(missing),400):
                    part=missing[offset:offset+400]
                    sql='SELECT signature,terms FROM indexed WHERE scope=? AND id IN ('+','.join('?' for _ in part)+')'
                    for sig,words in db.execute(sql,(scope,*part)):
                        fresh[sig]=frozenset(json.loads(words))
        self._warm_terms=(scope,fresh)
        if reusable:
            if on_hit is not None:on_hit()
            return [current[eid] for eid in preview[4]]
        docs=[(row,fresh[signatures[eid]]) for eid,row in current.items()]
        return self._rank(keys,docs,limit)

    @staticmethod
    def _rank(keys,docs,limit):
        # The denominator still includes every admitted document. Only terms that
        # occur in the question can contribute to the original relevance formula.
        matches=[(row,keys & words) for row,words in docs]
        df = Counter(key for _, common in matches for key in common)
        scored = []
        for row, common in matches:
            if common:
                score = sum(math.log1p((len(docs) + 1) / (df[k] + .5)) for k in common) / math.sqrt(max(1, len(keys)))
                scored.append((score, row.recorded_at, row.id, row))
        scored.sort(key=lambda r: r[:3], reverse=True)
        return [row[-1] for row in scored[:limit]]

    def invalidate(self, ids):
        self._warm_terms=None
        with closing(_connect_db(str(self.path), timeout=3)) as db, db:
            db.executemany('DELETE FROM indexed WHERE id=?', [(eid,) for eid in ids])
