"""Offline state transitions for model-chosen reply review times."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from dafeiyu.initiative.spontaneous_store import InitiativeStore, valid_reply_review_minutes


class ReplyReviewStore(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'initiative.db'
        self.now = 1_800_000_000.0

    def reopen(self):
        return InitiativeStore(self.path, clock=lambda: self.now)

    def test_planning_never_claims_and_technical_retries_preserve_phase(self):
        store = self.reopen()
        sent = self.now
        unplanned = dict(key='original', sent_at=sent, planned=False)
        self.assertTrue(store.arm_reply_wait('original', sent, store.epoch()))
        self.assertEqual(store.reply_wait_due(), unplanned)
        self.assertFalse(store.claim_reply_nudge('original'))
        self.assertTrue(store.defer_reply_nudge('original', seconds=20))
        self.assertFalse(store.schedule_reply_review('original', 1))
        self.now += 20
        self.assertEqual(store.reply_wait_due(), unplanned)
        self.assertTrue(store.schedule_reply_review('original', 2))
        self.assertFalse(store.arm_reply_wait('original', sent, store.epoch(), after_minutes=1))
        self.now += 119
        self.assertIsNone(store.reply_wait_due())
        self.now += 1
        store = self.reopen()
        planned = dict(unplanned, planned=True)
        self.assertEqual(store.reply_wait_due(), planned)
        self.assertTrue(store.defer_reply_nudge('original', seconds=15))
        self.assertFalse(store.claim_reply_nudge('original'))
        self.now += 15
        self.assertEqual(store.reply_wait_due(), planned)
        self.assertTrue(store.claim_reply_nudge('original'))
        self.assertFalse(store.claim_reply_nudge('original'))
        self.assertFalse(self.reopen().eligible())

    def test_explicit_review_uses_sent_time_and_can_be_postponed_again(self):
        store = self.reopen()
        sent = self.now - 30
        self.assertTrue(store.arm_reply_wait('k', sent, store.epoch(), after_minutes=1))
        self.now += 29
        self.assertIsNone(store.reply_wait_due())
        self.assertFalse(store.dismiss_reply_wait('k'))
        self.now += 1
        self.assertEqual(store.reply_wait_due(), dict(key='k', sent_at=sent, planned=True))
        self.assertTrue(store.schedule_reply_review('k', 3))
        self.now += 180
        self.assertTrue(store.dismiss_reply_wait('k'))
        self.assertIsNone(self.reopen().reply_wait_due())
        self.assertTrue(store.eligible())
        self.assertFalse(store.arm_reply_wait('k', self.now, store.epoch()))
        self.assertTrue(store.arm_reply_wait('next', self.now, store.epoch()))
        self.assertFalse(store.dismiss_reply_wait('k'))
        self.assertFalse(store.schedule_reply_review('k', 30))
        self.assertTrue(store.dismiss_reply_wait('next'))

    def test_invalid_times_leave_the_current_wait_and_existing_push_gate_intact(self):
        store = self.reopen()
        invalid = [True, False, -1, 0, 1.5, '15', 10**300]
        for value in invalid:
            self.assertFalse(valid_reply_review_minutes(value, self.now))
            self.assertFalse(store.arm_reply_wait('k', self.now, store.epoch(), after_minutes=value))
        self.assertTrue(valid_reply_review_minutes(60 * 24 * 365 * 100, self.now))
        self.assertTrue(store.arm_reply_wait('k', self.now, store.epoch()))
        self.assertTrue(store.claim_automatic_care())
        for value in invalid:
            self.assertFalse(store.schedule_reply_review('k', value))
        self.assertFalse(store.reply_wait_due()['planned'])
        self.assertTrue(store.dismiss_reply_wait('k'))
        self.assertFalse(store.eligible())

    def test_only_one_concurrent_planner_and_one_transport_can_win(self):
        stores = [self.reopen(), self.reopen()]
        self.assertTrue(stores[0].arm_reply_wait('k', self.now, stores[0].epoch()))
        def race(action):
            barrier = Barrier(2)
            def run(store):
                barrier.wait()
                return action(store)
            with ThreadPoolExecutor(max_workers=2) as pool:
                return sorted(pool.map(run, stores))
        self.assertEqual(race(lambda s: s.schedule_reply_review('k', 10)), [False, True])
        self.now += 600
        self.assertEqual(race(lambda s: s.claim_reply_nudge('k')), [False, True])
        self.assertIsNone(self.reopen().reply_wait_due())

    def test_fixed_wait_migrates_once_while_finished_and_canceled_waits_stay_closed(self):
        for kind, current, due in [('active', 1, self.now + 12*3600),
                                   ('consumed', 1, None), ('cancelled', None, None)]:
            with self.subTest(kind=kind):
                self.path = self.path.with_name(kind + '.db')
                with closing(sqlite3.connect(self.path)) as db, db:
                    db.execute('CREATE TABLE reply_waits(key TEXT PRIMARY KEY,sent_at REAL NOT NULL,'
                               'due_at REAL,current INTEGER UNIQUE)')
                    db.execute('INSERT INTO reply_waits VALUES(?,?,?,?)', (kind, self.now, due, current))
                store = self.reopen()
                if kind == 'active':
                    self.assertEqual(store.reply_wait_due(), dict(key=kind, sent_at=self.now, planned=False))
                    self.assertFalse(store.claim_reply_nudge(kind))
                    self.assertTrue(store.schedule_reply_review(kind, 30))
                    self.assertIsNone(self.reopen().reply_wait_due())
                    self.now += 1800
                    self.assertTrue(self.reopen().reply_wait_due()['planned'])
                else:
                    self.assertIsNone(store.reply_wait_due())
                    self.assertFalse(store.claim_reply_nudge(kind))
                    self.assertFalse(store.arm_reply_wait(kind, self.now, store.epoch()))
                    self.assertIsNone(self.reopen().reply_wait_due())


if __name__ == '__main__':
    unittest.main(argv=[__file__])
