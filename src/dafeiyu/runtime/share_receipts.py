"""Correlate one owner-directed send with the OneBot call in its async context."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from dafeiyu.runtime.experience import read_db


@dataclass
class ShareSend:
    peer: str
    key: str
    message_id: str = ''
    verify_after_reconnect: Callable[[], Awaitable[bool]] | None = None


CURRENT = ContextVar('dafeiyu_share_send', default=None)


@contextmanager
def capture(peer, key):
    attempt = ShareSend(str(peer), key)
    token = CURRENT.set(attempt)
    try:
        yield attempt
    finally:
        CURRENT.reset(token)


def matching(peer):
    attempt = CURRENT.get()
    return attempt if attempt is not None and attempt.peer == str(peer) else None


def record(db, attempt, mid, at):
    db.execute('INSERT OR IGNORE INTO wire_share_receipts VALUES(?,?,?,?)',
               (attempt.peer, attempt.key, mid, at))
    row = db.execute('SELECT tag FROM wire_share_receipts WHERE qq=? AND message_id=?',
                     (attempt.peer, mid)).fetchone()
    if row and row[0] == attempt.key:
        attempt.message_id = mid


def find(path, peer, keys):
    if not keys or not Path(path).is_file():
        return []
    with read_db(path) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='wire_share_receipts'").fetchone():
            return []
        rows = []
        for offset in range(0,len(keys),250):
            batch = keys[offset:offset+250]
            placeholders = ','.join('?' for _ in batch)
            rows.extend(db.execute(f'SELECT tag,message_id,at FROM wire_share_receipts WHERE qq=? '
                                   f'AND tag IN ({placeholders}) ORDER BY at', (peer, *batch)))
        return rows


def rejected(result):
    """Only a definite platform/OneBot rejection proves the message was not sent."""
    if result is False:
        return True
    if isinstance(result, Exception):
        result = getattr(result, 'result', None)
    return isinstance(result, dict) and (result.get('status') == 'failed' or result.get('retcode', 0) != 0)
