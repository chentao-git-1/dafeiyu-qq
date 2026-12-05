"""Offline checks for receipt-backed independent shares between owner replies."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from dafeiyu.initiative.spontaneous_store import InitiativeStore


class SharePauseStore(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'initiative.db'
        self.now = 1_800_000_000.5
        self.store = self.reopen()

    def reopen(self):
        return InitiativeStore(self.path, clock=lambda: self.now)

    def test_only_the_owner_message_advances_her_clock_after_a_restart(self):
        self.assertIsNone(self.store.timing_context()['last_owner_message'])
        first = self.now
        self.store.observe_incoming('owner', first)
        self.now += 3*3600
        self.store.observe_outgoing()
        self.now += 120
        timing = self.reopen().timing_context()
        self.assertEqual(timing['last_owner_message']['minutes_ago'], 182)
        self.assertEqual(timing['seconds_since_last_activity'], 120)
        self.assertIsNone(self.store.timing_context(after=first)['last_owner_message'])

    def begin(self, source, kind):
        day, slot = self.store.due()
        epoch = self.store.epoch()
        self.assertTrue(self.store.reserve(day, slot, source, kind, epoch))
        self.assertTrue(self.store.begin_send(day, slot, epoch, '一次独立的分享。'))
        return day, slot, epoch

    def confirmed(self, source='work-a', kind='life', minutes=7):
        origin = self.begin(source, kind)
        self.store.finish(*origin[:2], 'sent')
        self.assertTrue(self.store.confirm_share_pause(*origin, minutes))
        return origin

    def test_each_confirmed_share_chooses_its_next_time_across_restart_and_day_change(self):
        first = self.confirmed(minutes=1440)
        self.assertFalse(self.store.confirm_share_pause(*first, 1))
        self.now += 86400 - 1
        self.store = self.reopen()
        self.assertIsNone(self.store.due())
        self.now += 1
        self.assertTrue(self.store.sharing_again_without_reply())
        self.assertFalse(self.store.automatic_care_ready())
        self.assertFalse(self.store.claim_automatic_care())
        day, slot = self.store.due()
        self.assertTrue(self.store.claim_evaluation(day, slot, first[2], 'new independent work'))
        self.store.finish_evaluation(day, slot, 'selected', 13)
        self.assertFalse(self.store.reserve(day, slot, 'work-a', 'life', first[2]))
        for kind in ('conversation', 'care'):
            self.assertFalse(self.store.reserve(day, slot, 'other', kind, first[2]))
        self.assertTrue(self.store.reserve(day, slot, 'work-b', 'intention', first[2]))
        self.assertTrue(self.store.begin_send(day, slot, first[2], '另一个独立进展。'))
        self.store.finish(day, slot, 'sent')
        self.assertTrue(self.store.confirm_share_pause(day, slot, first[2], 13))
        self.assertFalse(self.store.confirm_share_pause(*first, 1))
        self.now += 13 * 60 - 1
        self.store = self.reopen()
        self.assertIsNone(self.store.due())
        self.now += 1
        self.confirmed('work-c', 'world_activity', minutes=1)
        self.now += 7 * 86400
        self.store = self.reopen()
        self.assertTrue(self.store.sharing_again_without_reply())
        self.assertTrue(self.store.observe_incoming('answer', self.now))
        self.assertFalse(self.store.sharing_again_without_reply())
        self.confirmed('work-d', 'intention')

    def test_only_confirmed_first_statement_arms_and_interrupted_send_cannot_reopen(self):
        origin = self.begin('work-a', 'life')
        self.assertFalse(self.store.confirm_share_pause(*origin, 5))
        self.store = self.reopen()  # Interrupted dispatch recovered as unknown.
        self.store.finish(*origin[:2], 'sent')
        self.assertFalse(self.store.confirm_share_pause(*origin, 5))
        self.now += 86400
        self.assertIsNone(self.store.due())
        self.assertTrue(self.store.observe_incoming('new', self.now))
        care = self.begin('owner-event', 'care')
        self.store.finish(*care[:2], 'sent')
        self.assertFalse(self.store.confirm_share_pause(*care, 5))
        self.assertTrue(self.store.observe_incoming('later', self.now))
        unconfirmed = self.begin('unverified', 'life')
        self.store.finish(*unconfirmed[:2], 'sent', confirmed=False)
        self.assertFalse(self.store.confirm_share_pause(*unconfirmed, 5))
        self.now += 86400
        self.assertIsNone(self.reopen().due())
        self.assertTrue(self.store.observe_incoming('returned', self.now))
        verified = self.begin('verified', 'life')
        self.store.finish(*verified[:2], 'sent', confirmed=True)
        for invalid in (False, 0, -1, 1441, 7.5):
            self.assertFalse(self.store.confirm_share_pause(*verified, invalid))

    def test_old_gate_or_new_care_cannot_be_confirmed_by_an_old_receipt(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?)",
                       (self.store.day(self.now), 0, 'legacy', 'life', 'sent', self.now, '旧消息。', ''))
            self.store.set(db, 'pending_at', self.now)
        self.store = self.reopen()
        self.assertFalse(self.store.confirm_share_pause(self.store.day(self.now), 0, self.store.epoch(), 1))
        self.assertIsNone(self.store.due())
        self.assertTrue(self.store.observe_incoming('resume', self.now))
        origin = self.begin('art', 'life')
        self.store.finish(*origin[:2], 'sent')
        self.assertTrue(self.store.observe_incoming('reply-before-receipt', self.now))
        self.assertTrue(self.store.claim_automatic_care())
        self.assertFalse(self.store.confirm_share_pause(*origin, 1))
        self.now += 3600
        self.assertIsNone(self.reopen().due())

    def test_a_question_claim_or_busy_owner_stops_a_reserved_second_send(self):
        for interrupt in ('question', 'nudge', 'busy', 'reply'):
            with self.subTest(interrupt=interrupt):
                self.path = self.path.with_name(interrupt + '.db')
                self.store = self.reopen()
                origin = self.confirmed(minutes=1)
                self.now += 60
                day, slot = self.store.due()
                self.assertTrue(self.store.reserve(day, slot, 'second', 'life', origin[2]))
                if interrupt in ('question', 'nudge'):
                    self.assertTrue(self.store.arm_reply_wait('question', self.now, origin[2], after_minutes=1))
                    self.now += 60
                    self.assertIsNone(self.store.due())
                    if interrupt == 'nudge':
                        self.assertTrue(self.store.claim_reply_nudge('question'))
                    else:
                        self.assertTrue(self.store.dismiss_reply_wait('question'))
                else:
                    self.assertTrue(self.store.observe_incoming('owner', self.now, needs_space=interrupt == 'busy'))
                self.assertFalse(self.store.begin_send(day, slot, origin[2], '旧一轮的分享。'))
                self.assertFalse(self.store.sharing_again_without_reply())
                if interrupt != 'reply':
                    self.assertIsNone(self.reopen().due())

    def test_late_or_duplicate_owner_message_cannot_unblock_but_onebot_whole_second_can(self):
        self.assertTrue(self.store.observe_incoming('earlier', self.now - 5))
        self.confirmed(minutes=2)
        self.assertFalse(self.store.observe_incoming('earlier', self.now))
        self.assertFalse(self.store.observe_incoming('late', self.now - 0.25))
        self.assertIsNone(self.store.due())
        self.assertTrue(self.store.observe_incoming('same-second-reply', int(self.now)))
        self.assertIsNotNone(self.store.due())
        self.assertFalse(self.store.sharing_again_without_reply())

    def test_request_for_space_has_a_frozen_model_interval_then_allows_one_normal_share(self):
        day, slot = self.store.due()
        self.assertTrue(self.store.claim_evaluation(day, slot, self.store.epoch(), 'first choice'))
        self.now += 15  # Time spent generating does not lengthen the chosen interval.
        self.store.finish_evaluation(day, slot, 'no_action', 17)
        self.now += 60
        another = self.store.due()
        self.assertTrue(self.store.claim_evaluation(*another, self.store.epoch(), 'a new work'))
        self.now += 5
        requested_at = int(self.now) - 3
        self.assertTrue(self.store.observe_incoming('busy', requested_at, needs_space=True))
        epoch = self.store.epoch()
        self.assertFalse(self.store.claim_automatic_care())
        self.assertFalse(self.store.arm_reply_wait('early', self.now, epoch, 1))
        self.store.finish_evaluation(*another, 'no_action', 1440)
        self.now += 17 * 60 - 1
        self.store = self.reopen()
        self.assertIsNone(self.store.due())
        self.assertFalse(self.store.observe_incoming('busy', requested_at, needs_space=True))
        self.now += 1
        self.assertEqual(self.store.timing_context()['recent_request_for_space_at'], requested_at)
        day, slot = self.store.due()
        self.assertTrue(self.store.claim_evaluation(day, slot, epoch, 'new decision', sharing_again=False))
        self.store.finish_evaluation(day, slot, 'selected', 8)
        self.assertTrue(self.store.reserve(day, slot, 'work', 'life', epoch, sharing_again=False))
        self.assertTrue(self.store.begin_send(day, slot, epoch, '新的作品。', sharing_again=False))
        self.store.finish(day, slot, 'sent')
        self.assertFalse(self.store.confirm_share_pause(day, slot, epoch, 8))
        self.assertFalse(self.store.arm_reply_wait('late', self.now, epoch, 1))
        self.now += 86400
        self.store = self.reopen()
        self.assertIsNone(self.store.due())
        self.assertFalse(self.store.sharing_again_without_reply())
        self.assertTrue(self.store.observe_incoming('back', self.now))
        self.assertIsNone(self.store.timing_context()['recent_request_for_space_at'])
        self.assertIsNotNone(self.store.due())

    def test_existing_space_request_uses_its_original_timestamp_and_prior_decision_or_default(self):
        for minutes in (11, None):
            with self.subTest(minutes=minutes):
                self.path = self.path.with_name(f'legacy-{minutes}.db')
                self.store = self.reopen()
                if minutes:
                    day, slot = self.store.due()
                    self.assertTrue(self.store.claim_evaluation(day, slot, self.store.epoch(), 'first'))
                    self.store.finish_evaluation(day, slot, 'no_action', minutes)
                self.now += 300
                requested_at = self.now
                with self.store.connect() as db:
                    self.store.set(db, 'reply_last_incoming', dict(mid='old', stamp=requested_at, epoch=0, needs_space=True))
                    db.execute("DELETE FROM meta WHERE key='last_model_reconsider_minutes'")
                self.now += (minutes or 60) * 60 - 1
                self.store = self.reopen()
                self.assertIsNone(self.store.due())
                self.now += 1
                self.assertIsNotNone(self.reopen().due())
                self.assertEqual(self.store.timing_context()['recent_request_for_space_at'], requested_at)

    def test_competing_sends_consume_once_even_if_delivery_is_unknown(self):
        self.confirmed(minutes=1)
        self.now += 60
        stores = [self.store, self.reopen()]
        epoch = self.store.epoch()
        slots = []
        for index, store in enumerate(stores):
            day, slot = store.due()
            self.assertTrue(store.reserve(day, slot, f'candidate-{index}', 'life', epoch))
            slots.append((day, slot))
        barrier = Barrier(2)
        def send(index):
            barrier.wait()
            return stores[index].begin_send(*slots[index], epoch, '一个进展。')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(send, range(2)))
        self.assertCountEqual(results, [True, False])
        self.store.finish(*slots[results.index(True)], 'unknown')
        self.now += 7 * 86400
        self.assertIsNone(self.reopen().due())

    def test_reserved_continuation_cannot_use_the_next_shares_receipt(self):
        self.confirmed('first', minutes=1)
        self.now += 60
        day, slot = self.store.due()
        epoch = self.store.epoch()
        self.assertTrue(self.store.reserve(day, slot, 'stale', 'life', epoch, sharing_again=True))
        self.confirmed('winner', minutes=1)
        self.now += 60
        self.assertFalse(self.store.begin_send(day, slot, epoch, '旧决定。', sharing_again=True))
        self.confirmed('fresh', minutes=1)

    def test_first_selection_cannot_turn_into_second_share_with_the_same_epoch(self):
        stale_day, stale_slot = self.store.due()
        epoch = self.store.epoch()
        self.assertTrue(self.store.reserve(stale_day, stale_slot, 'stale', 'life', epoch, sharing_again=False))
        self.confirmed(minutes=1)
        self.now += 60
        day, slot = self.store.due()
        self.assertFalse(self.store.claim_evaluation(day, slot, epoch, 'stale selection', sharing_again=False))
        self.assertTrue(self.store.claim_evaluation(day, slot, epoch, 'independent work', sharing_again=True))
        self.assertFalse(self.store.reserve(day, slot, 'new', 'life', epoch, sharing_again=False))
        self.assertFalse(self.store.used('new'))
        self.assertFalse(self.store.begin_send(stale_day, stale_slot, epoch, '想接着聊吗？', sharing_again=False))
        self.assertTrue(self.store.reserve(day, slot, 'new', 'intention', epoch, sharing_again=True))
        self.assertTrue(self.store.begin_send(day, slot, epoch, '新的独立想法。', sharing_again=True))


if __name__ == '__main__':
    unittest.main(argv=[__file__])
