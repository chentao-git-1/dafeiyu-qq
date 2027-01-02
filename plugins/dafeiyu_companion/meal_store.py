"""One receipt-bound, expiring approval per quote. No background write retries."""
from contextlib import closing, contextmanager
import json
import os
import secrets
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time

from . import meal_setup, meal_gateway as gateway, pocket

TTL = 10 * 60


class Store:
    def __init__(self, root, clock=time.time):
        self.root, self.clock = root, clock
        self.path = root / 'orders.db'

    @contextmanager
    def db(self):
        with closing(_connect_db(self.path, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            yield db

    def boot(self):
        meal_setup.directory(self.root)
        if self.path.is_symlink():
            raise PermissionError
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        with self.db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS orders (
                code TEXT PRIMARY KEY, source TEXT UNIQUE NOT NULL, brand TEXT NOT NULL, plan TEXT NOT NULL,
                created INTEGER NOT NULL, state TEXT NOT NULL, summary TEXT, offered INTEGER, expires INTEGER,
                receipt TEXT UNIQUE, confirmation TEXT UNIQUE, confirmed INTEGER, external_id TEXT,
                progress TEXT, reported TEXT, warning TEXT, UNIQUE(brand,external_id))''')
            db.execute('CREATE INDEX IF NOT EXISTS by_state ON orders(state,confirmed)')
            pocket.schema(db)
            pocket.accrue(db, self.clock())
            # Lost the response after sending? Never replay createOrder/create-order.
            db.execute("UPDATE orders SET state='unknown' WHERE state='submitting'")
            db.execute("UPDATE orders SET state='stopped' WHERE state IN ('preparing','offering','checking')")
            self._expire(db)

    def _expire(self, db):
        db.execute("UPDATE orders SET state='expired' WHERE state IN ('offered','checking') AND expires<=?",
                   (int(self.clock()),))

    def wallet(self, *, details=False):
        with self.db() as db:
            return (pocket.statement if details else pocket.snapshot)(db, self.clock())

    def reserve(self, source, plan):
        code = secrets.token_hex(4).upper()
        with self.db() as db:
            self._expire(db)
            row = db.execute('''INSERT OR IGNORE INTO orders(code,source,brand,plan,created,state)
                                VALUES(?,?,?,?,?,'preparing')''',
                             (code, gateway.fingerprint(source), plan['brand'],
                              json.dumps(plan, ensure_ascii=False), int(self.clock())))
            return code if row.rowcount else None

    def prepare(self, code, summary):
        with self.db() as db:
            now = int(self.clock())
            if summary.get('treat') is True:
                pocket.check(db, now, summary['total'])
            row = db.execute('''UPDATE orders SET state='offering',summary=?,expires=?
                                WHERE code=? AND state='preparing' ''',
                             (json.dumps(summary, ensure_ascii=False), now + TTL, code))
            return now + TTL if row.rowcount else None

    def delivered(self, code, mid):
        with self.db() as db:
            db.execute('''UPDATE orders SET receipt=?,offered=?,state=?
                          WHERE code=? AND state='offering' ''',
                       (mid or None, int(self.clock()), 'offered' if mid else 'unsent', code))

    def transition(self, code, old, new):
        with self.db() as db:
            self._expire(db)
            return bool(db.execute('UPDATE orders SET state=? WHERE code=? AND state=?',
                                   (new, code, old)).rowcount)

    def decide(self, code, mid, sent, approve):
        with self.db() as db:
            self._expire(db)
            order = db.execute('SELECT * FROM orders WHERE code=?', (code,)).fetchone()
            if not order or not order['receipt'] or order['state'] not in ('offered', 'checking'):
                return None
            now = int(self.clock())
            if sent < order['offered'] or sent >= order['expires'] or not -5 <= now - sent <= 90:
                return None
            if not approve:
                db.execute("UPDATE orders SET state='cancelled' WHERE code=?", (code,))
            elif order['state'] != 'offered' or not db.execute(
                    """UPDATE OR IGNORE orders SET state='checking',confirmation=?,confirmed=?
                       WHERE code=? AND state='offered' AND confirmation IS NULL""", (mid, now, code)).rowcount:
                return None
            return dict(order)

    def authorize(self, code, mid, binding):
        with self.db() as db:
            self._expire(db)
            order = db.execute("SELECT * FROM orders WHERE code=? AND state='checking' AND confirmation=?",
                               (code, mid)).fetchone()
            if (not order or order['confirmed'] < int(self.clock()) - 90
                    or binding != json.loads(order['summary'])['binding']
                    or binding != gateway.fingerprint(meal_setup.read(self.root, order['brand']))):
                return False
            summary = json.loads(order['summary'])
            chosen = json.loads(order['plan']).get('treat') is True
            if chosen != (summary.get('treat') is True):
                return False
            updated = db.execute("UPDATE orders SET state='submitting' WHERE code=? AND state='checking'",
                                 (code,)).rowcount
            if updated and chosen:
                pocket.hold(db, self.clock(), code, summary['total'])
            return bool(updated)

    def record(self, code, uid, state, warning):
        with self.db() as db:
            return bool(db.execute('''UPDATE orders SET state='submitted',external_id=?,progress=?,warning=?
                                      WHERE code=? AND state='submitting' ''', (uid, state, warning, code)).rowcount)

    def poll(self):
        with self.db() as db:
            self._expire(db)
            return [dict(r) for r in db.execute("""SELECT o.*,p.stage AS pocket_stage FROM orders o
                       LEFT JOIN pocket_orders p ON p.code=o.code WHERE o.state='submitted'
                       AND o.confirmed>? ORDER BY o.confirmed DESC""", (int(self.clock()) - 6 * 3600,))
                    if not gateway.done(r['progress']) or r['progress'] != r['reported'] or r['pocket_stage']=='held']

    def progress(self, code, state, *, reported=False, payment=None):
        column = 'reported' if reported else 'progress'
        with self.db() as db:
            db.execute(f"UPDATE orders SET {column}=? WHERE code=? AND state='submitted'", (state, code))
            if not reported and payment:
                return pocket.settle(db, self.clock(), code, *payment)

    def latest(self, code=None):
        with self.db() as db:
            self._expire(db)
            if code:
                row = db.execute('SELECT * FROM orders WHERE code=?', (code,)).fetchone()
            else:
                row = db.execute('SELECT * FROM orders ORDER BY rowid DESC LIMIT 1').fetchone()
            return dict(row) if row else None
