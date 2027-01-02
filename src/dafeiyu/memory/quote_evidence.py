"""Check delivered quotes against their scoped, current sources before ranking."""
from collections import defaultdict
from contextlib import closing
from pathlib import Path
import sqlite3
from dafeiyu.storage import connect as _connect_db

from .qq_transcript import _digest

_BLOCKED = object()


def retire_quotes(db, owner, ids):
    """Inside the forget transaction, remember opaque IDs only, never the text.

    One message can support several independent facts. Keep its other projections
    usable, but stop replaying the entire mixed quote after its lineage is erased.
    """
    db.executemany('''INSERT OR IGNORE INTO retired_quote_sources(source_id)
        WITH lineage(owner,origin,source_id) AS (
            SELECT owner,origin,source_id FROM learned WHERE owner=?1 AND id=?2
            UNION ALL SELECT l.owner,l.origin,v.source_id FROM learned l
                JOIN learned_versions v ON v.entity_id=l.id WHERE l.owner=?1 AND l.id=?2)
        SELECT s.id FROM lineage c JOIN learning_sources s
            ON s.id=c.source_id AND s.owner=c.owner AND s.origin=c.origin''',
        ((owner, eid) for eid in ids))


def _batches(values):
    # Three SQL parameters per identity, even on SQLite builds limited to 999.
    for i in range(0, len(values), 300):
        yield values[i:i+300]


def _followups(path, rows):
    # ExchangeStore appends each accepted follow-up in insertion order, separated
    # by a newline. Never treat an arbitrary multiline message as a joined one.
    ids = [r['id'] for r in rows if '\n' in r.get('source_human', r['human'])]
    result = defaultdict(list)
    if ids:
        with closing(_connect_db(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=.25)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='exchange_followups'").fetchone():
                for batch in _batches(ids):
                    params = ','.join('?' * len(batch))
                    sql = f'''SELECT exchange_id,mid FROM exchange_followups
                              WHERE exchange_id IN ({params}) ORDER BY rowid'''
                    for eid, mid in db.execute(sql, batch):
                        result[eid].append(mid)
    return result


def _sources(db, origin, keys, cutoff):
    # Existing databases can be opened read-only before the first schema upgrade.
    retired = db.execute("SELECT 1 FROM sqlite_master WHERE name='retired_quote_sources'").fetchone()
    blocked = 'EXISTS(SELECT 1 FROM retired_quote_sources WHERE source_id=w.sid)' if retired else '0'
    states = {}
    for batch in _batches(list(keys)):
        params = []
        for actor, mid in batch:
            params.extend((actor, mid, 'source:'+_digest([actor, origin, mid])))
        values = ','.join(['(?,?,?)']*len(batch))
        sql = f'''WITH wanted(actor,mid,sid) AS (VALUES {values})
            SELECT w.actor,w.mid,s.human_hash,{blocked} OR (s.rowid IS NOT NULL AND (
                s.id IS NOT w.sid OR s.owner IS NOT w.actor OR s.origin IS NOT ? OR s.mid IS NOT w.mid
                OR s.revoked IS NOT 0 OR s.human_hash IS NULL OR s.at IS NULL OR s.at<=?
                OR EXISTS(SELECT 1 FROM learned_versions v JOIN learned l ON l.id=v.entity_id
                    WHERE v.source_id=s.id AND l.owner=s.owner AND l.origin=s.origin AND l.version>v.version)))
            FROM wanted w LEFT JOIN learning_sources s ON s.id=w.sid
                OR (s.owner=w.actor AND s.origin=? AND s.mid=w.mid)'''
        for actor, mid, digest, invalid in db.execute(sql, (*params, origin, cutoff, origin)):
            key = (actor, mid)
            # Conflicting rows (one by ID and another by scope) cannot vouch for each other.
            states[key] = _BLOCKED if invalid or key in states else digest
    return states


def _matches(human, hashes):
    if _BLOCKED in hashes:
        return False
    if all(h is None for h in hashes):
        return True  # Delivered legacy pair without learning metadata.
    if len(hashes) == 1:
        return _digest(human) == hashes[0]
    # A message may itself include newlines. Only split where the source hashes
    # agree, and never relax the check for an unrelated first line.
    sections = human.split('\n')
    if len(sections) == len(hashes):
        return all(h is None or _digest(part) == h for part, h in zip(sections, hashes))
    starts = {0}
    for i, expected in enumerate(hashes):
        last = len(sections) - len(hashes) + i + 1
        if not starts:
            return False
        if i == len(hashes)-1:
            return any(start < last and (expected is None or _digest('\n'.join(sections[start:])) == expected)
                       for start in starts)
        if expected is None:
            starts = range(min(starts)+1, last+1)
        else:
            starts = {end for start in starts for end in range(start+1, last+1)
                      if _digest('\n'.join(sections[start:end])) == expected}
    return False


def checked_quotes(path, rows, origin, *, actor=None, strict=False):
    """Validate the original input before QQ supplements, keeping order and scope.

    The callers have already selected confirmed pairs. A group batch can include
    several speakers, so the caller's own account must never stand in for a peer.
    """
    if not rows:
        return []
    path = Path(path)
    learning = path.parent.parent/'dafeiyu_dialogue/learning.db'
    try:
        rows = [dict(r) for r in rows]
        rows = [r for r in rows if r.get('origin', origin) == origin and r.get('qq', actor)
                and (actor is None or str(r.get('qq', actor)) == str(actor))]
        if not rows or not learning.exists():
            return rows
        extra = _followups(path, rows)
        groups = [[(str(r.get('qq', actor)), mid) for mid in (r['message_id'], *extra.get(r['id'], ()))]
                  for r in rows]
        with closing(_connect_db(learning.resolve().as_uri()+'?mode=ro', uri=True, timeout=.25)) as db:
            db.execute('BEGIN')
            barrier = db.execute('SELECT at FROM privacy_barriers WHERE platform=?',
                                 (origin.split(':', 1)[0],)).fetchone()
            cutoff = float(barrier[0]) if barrier else 0
            states = _sources(db, origin, {key for group in groups for key in group}, cutoff)
        result = []
        for row, group in zip(rows, groups):
            raw = row.pop('source_human', row['human'])
            if (row['at'] > cutoff and isinstance(raw, str) and raw.startswith(row['human'])
                    and _matches(raw, [states[key] for key in group])):
                result.append(row)
        return result
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError) as exc:
        # A broken or busy provenance store is not evidence of a legacy message.
        if strict:
            raise sqlite3.DatabaseError('Quote evidence unavailable') from exc
        return []
