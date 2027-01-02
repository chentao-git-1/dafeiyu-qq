"""A forget committed while a delivery waits for SQLite must win the race."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from dafeiyu.dialogue.learning import LearningStore
from dafeiyu.memory.exchanges import ExchangeStore
from dafeiyu.memory.interaction import InteractionStore, privacy_time
from dafeiyu.memory.owner_days import OWNER, ORIGIN

CUTOFF = 1_700_000_000
OLD, NEW = CUTOFF - 10, CUTOFF + 10
QUESTION, REPLY = '我喜欢蓝色纸风车', '蓝色的很漂亮。'


class ReceiptBarrier(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.at = OLD
        self.path = root/'dafeiyu_natural_chat/interaction.db'
        self.learning = LearningStore(root/'dafeiyu_dialogue/learning.db')
        self.exchanges = ExchangeStore(self.path, clock=lambda: self.at)
        self.replies = InteractionStore(self.path, clock=lambda: self.at)

    def race(self, store, write):
        # Trace the worker's actual connection. The legacy reply UPSERT first
        # attempts a write on INSERT, while explicit reservations wait on BEGIN.
        attempting = Event()
        connect = store.connect

        def trace(sql):
            if sql.strip().upper().startswith(('BEGIN IMMEDIATE', 'INSERT INTO REPLIES')):
                attempting.set()

        @contextmanager
        def traced():
            with connect() as db:
                db.set_trace_callback(trace)
                yield db

        self.at = NEW + 1
        with ThreadPoolExecutor(max_workers=1) as pool, closing(sqlite3.connect(self.path)) as holder, \
                patch.object(store, 'connect', traced):
            holder.execute('BEGIN IMMEDIATE')
            try:
                pending = pool.submit(write)
                self.assertTrue(attempting.wait(3), 'Receipt did not try to acquire the write lock')
                self.assertFalse(pending.done())
                with self.learning.db() as other:
                    other.execute('INSERT OR REPLACE INTO privacy_barriers VALUES (?,?)',
                                  (ORIGIN.split(':', 1)[0], CUTOFF))
                self.assertEqual(privacy_time(self.path, ORIGIN), CUTOFF)
                self.assertFalse(pending.done())
            finally:
                holder.rollback()
            return pending.result(timeout=5)

    def snapshot(self):
        with self.exchanges.connect() as db:
            return {table: [tuple(row) for row in db.execute('SELECT * FROM '+table+' ORDER BY rowid')]
                    for table in ('exchanges', 'exchange_followups', 'owner_highlights', 'replies')}

    def test_late_new_exchange_is_neither_saved_nor_recalled(self):
        before = self.snapshot()
        saved = self.race(self.exchanges, lambda: self.exchanges.record(
            OWNER, ORIGIN, '101', QUESTION, REPLY, observed_at=OLD, confirmed=True,
            followups=[('102', '我还想要一个红的', OLD+1)]))
        self.assertEqual(self.exchanges.recall(OWNER, ORIGIN, '你还记得蓝色纸风车吗？'), [])
        self.assertFalse(saved)
        self.assertEqual(self.snapshot(), before)

    def test_late_append_cannot_attach_followups_or_change_existing_pair(self):
        self.assertTrue(self.exchanges.record(OWNER, ORIGIN, '201', QUESTION, REPLY, confirmed=True))
        before = self.snapshot()
        saved = self.race(self.exchanges, lambda: self.exchanges.record(
            OWNER, ORIGIN, '201', QUESTION, '再做一个吧。', append=True, observed_at=OLD,
            confirmed=True, followups=[('202', '还有绿色的呢', OLD+1)]))
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(saved)

    def test_late_identical_reply_cannot_promote_a_draft(self):
        self.assertTrue(self.exchanges.record(OWNER, ORIGIN, '301', QUESTION, REPLY))
        before = self.snapshot()
        self.race(self.exchanges, lambda: self.exchanges.record(
            OWNER, ORIGIN, '301', QUESTION, REPLY, append=True, observed_at=OLD, confirmed=True))
        self.assertEqual(self.snapshot(), before)

    def test_late_reply_cannot_insert(self):
        before = self.snapshot()
        self.race(self.replies, lambda: self.replies.record_reply(OWNER, ORIGIN, '401', REPLY, observed_at=OLD))
        self.assertEqual(self.replies.recent(OWNER, ORIGIN), [])
        self.assertEqual(self.snapshot(), before)

    def test_late_reply_cannot_overwrite_even_if_original_is_already_hidden(self):
        self.replies.record_reply(OWNER, ORIGIN, '501', REPLY)
        before = self.snapshot()
        self.race(self.replies, lambda: self.replies.record_reply(
            OWNER, ORIGIN, '501', '原来是绿色的。', observed_at=OLD))
        self.assertEqual(self.snapshot(), before)

    def test_fresh_receipts_and_followups_still_work_in_their_own_session(self):
        self.assertTrue(self.race(self.exchanges, lambda: self.exchanges.record(
            OWNER, ORIGIN, '601', QUESTION, REPLY, observed_at=NEW, confirmed=True)))
        self.assertTrue(self.exchanges.record(
            OWNER, ORIGIN, '601', QUESTION, '一起做吧。', append=True, observed_at=NEW, confirmed=True,
            followups=[('602', '再加一条尾巴', NEW+1)]))
        self.race(self.replies, lambda: self.replies.record_reply(
            OWNER, ORIGIN, '601', REPLY, observed_at=NEW))
        other = 'another:FriendMessage:'+OWNER
        self.assertTrue(self.exchanges.record(OWNER, other, '601', QUESTION, '另一个会话。',
                                              observed_at=OLD, confirmed=True))
        self.replies.record_reply(OWNER, other, '601', '另一个会话。', observed_at=OLD)
        self.assertEqual(self.replies.recent(OWNER, ORIGIN), [REPLY])
        self.assertEqual(self.replies.recent(OWNER, other), ['另一个会话。'])
        pair, = self.exchanges.recall(OWNER, ORIGIN, '你还记得蓝色纸风车吗？')
        self.assertEqual(pair['human'], QUESTION+'\n再加一条尾巴')
        self.assertEqual(pair['reply'], REPLY+'\n一起做吧。')
        self.assertEqual(len(self.snapshot()['exchange_followups']), 1)

    def test_stale_receipts_still_skip_an_already_busy_writer(self):
        with self.learning.db() as db:
            db.execute('INSERT INTO privacy_barriers VALUES (?,?)', (ORIGIN.split(':', 1)[0], CUTOFF))
        with closing(sqlite3.connect(self.path)) as holder:
            holder.execute('BEGIN IMMEDIATE')
            self.assertFalse(self.exchanges.record(OWNER, ORIGIN, '701', QUESTION, REPLY, observed_at=OLD))
            self.replies.record_reply(OWNER, ORIGIN, '701', REPLY, observed_at=OLD)
        self.assertFalse(any(self.snapshot().values()))

    def test_fresh_write_only_needs_a_reader_on_learning_and_keeps_same_id_scoped(self):
        self.at = NEW
        group = ORIGIN.split(':', 1)[0]+':GroupMessage:909'
        self.replies.record_reply(OWNER, group, '801', '群里的回复。', observed_at=NEW)
        self.replies.record_reply(OWNER, ORIGIN, '801', '第一段。', observed_at=NEW)
        with self.learning.db() as other:
            other.execute('BEGIN IMMEDIATE')
            self.assertTrue(self.exchanges.record(OWNER, ORIGIN, '801', QUESTION, REPLY,
                                                  confirmed=True, observed_at=NEW))
            self.replies.record_reply(OWNER, ORIGIN, '801', REPLY, observed_at=NEW)
        self.assertEqual(self.replies.recent(OWNER, ORIGIN), [REPLY])
        self.assertEqual(self.replies.recent(OWNER, group), ['群里的回复。'])


if __name__ == '__main__':
    unittest.main(argv=[__file__])
