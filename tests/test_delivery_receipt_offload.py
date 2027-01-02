"""Offline delivery hooks with real temporary SQLite stores and synthetic events."""
import asyncio
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import data.plugins
data.plugins.__path__ = [sys.argv.pop(1), *data.plugins.__path__]
from data.plugins.dafeiyu_natural_chat.main import NaturalChat
from dafeiyu.dialogue.learning import LearningStore
from dafeiyu.memory.exchanges import ExchangeStore
from dafeiyu.memory.interaction import InteractionStore


class LoopOnly(NS):
    def __init__(self, **values):
        super().__init__(thread=threading.get_ident(), **values)

    def __getattribute__(self, key):
        if threading.get_ident() != object.__getattribute__(self, 'thread'):
            raise AssertionError('QQ event or ticket used outside the event loop')
        return super().__getattribute__(key)


def message(mid='41', *, now=None, **flags):
    now = time.time() if now is None else now
    extra = dict(jingjing_style_prepared=True, dafeiyu_qq_markdown=True,
                 dafeiyu_confirmed_delivery=[dict(kind='reply', text='第一句', at=now)])
    extra.update(flags)
    return LoopOnly(message_obj=LoopOnly(message_id=mid, raw_message={'time': now}),
                    unified_msg_origin='dafeiyu-qq:FriendMessage:1234', message_str='今天呢',
                    get_sender_id=lambda: '1234', get_extra=extra.get, set_extra=extra.__setitem__)


class DeliveryReceipt(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'natural' / 'interaction.db'
        self.plugin = plugin = NaturalChat.__new__(NaturalChat)
        plugin.store = NS(path=self.path.with_name('episodes.db'))
        plugin.actor = lambda event: event.get_sender_id()
        plugin.interaction = InteractionStore(self.path)
        plugin.exchanges = ExchangeStore(self.path)
        self.markdown = []
        plugin._markdown = LoopOnly(submit=lambda e, text: self.markdown.append(
            (e.message_obj.message_id, text, e.get_extra('jingjing_receipts_seen', 0))))
        self.save = plugin.remember_delivered_reply

    def rows(self, table, fields):
        store = self.plugin.interaction if table == 'replies' else self.plugin.exchanges
        with store.connect() as db:
            return [tuple(r) for r in db.execute(f'SELECT {fields} FROM {table} ORDER BY rowid')]

    async def check_locked(self, store, statement):
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        threads = []
        connect = store.connect

        def trace(sql):
            if sql.startswith(statement):
                threads.append(threading.get_ident())
                loop.call_soon_threadsafe(started.set)

        @contextmanager
        def traced():
            with connect() as db:
                db.set_trace_callback(trace)
                yield db

        event = message()
        other = message('42')
        forgotten = message('43')
        jobs = []
        with connect() as writer, patch.object(store, 'connect', traced):
            writer.execute('BEGIN IMMEDIATE')
            try:
                jobs.append(asyncio.create_task(self.save(event)))
                await asyncio.wait_for(started.wait(), 2)
                # Only the loop can release this SQLite lock. A synchronous
                # write would already have timed out when this timer fires.
                await asyncio.sleep(.025)
                self.assertFalse(jobs[0].done())
                self.assertIsNone(event.get_extra('jingjing_receipts_seen'))
                jobs.append(asyncio.create_task(self.plugin.remember_tool_delivery(
                    event, NS(name='send_message_to_user'), {}, None)))
                jobs.append(asyncio.create_task(self.save(other)))
                jobs.append(asyncio.create_task(self.save(forgotten)))
                await asyncio.sleep(0)
                forgotten.set_extra('dafeiyu_semantic_forgetting', True)
                jobs[0].cancel()
                jobs[2].cancel()
                await asyncio.sleep(0)
                jobs[0].cancel()
                await asyncio.sleep(0)
                self.assertFalse(jobs[0].done())
                self.assertFalse(jobs[2].done())
            finally:
                writer.rollback()
                results = await asyncio.gather(*jobs, return_exceptions=True)
        self.assertIsInstance(results[0], asyncio.CancelledError)
        self.assertIsInstance(results[2], asyncio.CancelledError)
        self.assertEqual([results[1], results[3]], [None, None])
        self.assertNotIn(threading.get_ident(), threads)
        self.assertEqual(len(threads), 2)
        self.assertEqual(self.rows('replies', 'message_id,body'), [('41', '第一句'), ('42', '第一句')])
        self.assertEqual(self.rows('exchanges', 'message_id,reply,confirmed'),
                         [('41', '第一句', 1), ('42', '第一句', 1)])
        self.assertEqual(self.markdown, [('41', '今天呢', 0), ('42', '今天呢', 0)])
        self.assertEqual([e.get_extra('jingjing_receipts_seen') for e in (event, other, forgotten)],
                         [1, 1, None])

    async def test_reply_lock_keeps_loop_live_and_preserves_cancelled_deliveries(self):
        # Privacy is rechecked under the write reservation, before the UPSERT.
        await self.check_locked(self.plugin.interaction, 'BEGIN IMMEDIATE')

    async def test_exchange_lock_keeps_loop_live_and_preserves_cancelled_deliveries(self):
        # Isolate the second lock so the first real insert can complete.
        self.plugin.interaction = InteractionStore(self.path.with_name('first.db'))
        await self.check_locked(self.plugin.exchanges, 'BEGIN IMMEDIATE')

    async def test_late_bubble_and_ticket_snapshot(self):
        event = message()
        receipts = event.get_extra('dafeiyu_confirmed_delivery')
        at = receipts[0]['at']
        ticket = LoopOnly(consumed=True)
        event.set_extra('dafeiyu_native_followups', {
            '51': (ticket, '第一条补充', at),
            '52': (LoopOnly(consumed=False), '另起一轮', at),
            '53': (LoopOnly(consumed=True), '第二条补充', at + 1),
        })
        loop = asyncio.get_running_loop()
        ready = asyncio.Event()
        resume = threading.Event()
        record = self.plugin.interaction.record_reply

        def paused(*args, **kwargs):
            loop.call_soon_threadsafe(ready.set)
            if not resume.wait(2):
                raise AssertionError('loop did not resume writer')
            return record(*args, **kwargs)

        with patch.object(self.plugin.interaction, 'record_reply', paused):
            task = asyncio.create_task(self.save(event))
            try:
                await asyncio.wait_for(ready.wait(), 2)
                ticket.consumed = False
                receipts.append(dict(kind='reply', text='第二句', at=at + 1))
            finally:
                resume.set()
                await task
        self.assertEqual(event.get_extra('jingjing_receipts_seen'), 1)
        self.assertEqual(self.rows('exchange_followups', 'mid'), [('51',)])
        self.assertEqual(self.rows('exchanges', 'reply'), [('第一句',)])
        await asyncio.gather(self.save(event), self.save(event))
        self.assertEqual(event.get_extra('jingjing_receipts_seen'), 2)
        self.assertEqual(self.rows('exchange_followups', 'mid'), [('51',), ('53',)])
        self.assertEqual(self.rows('exchanges', 'human,reply'),
                         [('今天呢\n第一条补充\n第二条补充', '第一句\n第二句')])
        self.assertEqual(self.rows('replies', 'body'), [('第一句\n第二句',)])
        self.assertFalse(self.markdown)

    async def test_privacy_generation_and_wake_boundaries(self):
        for flags in (dict(dafeiyu_semantic_forgetting=True), dict(dafeiyu_generation_contract=True),
                      dict(jingjing_style_prepared=False), dict(dafeiyu_confirmed_delivery=[])):
            event = message(**flags)
            await self.save(event)
            self.assertIsNone(event.get_extra('jingjing_receipts_seen'))
        with patch.object(self.plugin, 'actor', side_effect=ValueError):
            await self.save(message())
        wake = message('54', fishworld_wake_id='synthetic')
        await self.save(wake)
        self.assertEqual(wake.get_extra('jingjing_receipts_seen'), 1)
        source = self.root / 'dafeiyu_dialogue' / 'learning.db'
        source.parent.mkdir()
        with closing(sqlite3.connect(source)) as db, db:
            db.execute('CREATE TABLE privacy_barriers(platform TEXT PRIMARY KEY,at REAL)')
            db.execute('INSERT INTO privacy_barriers VALUES(?,?)', ('dafeiyu-qq', time.time()))
        old = message('55')
        old.message_obj.raw_message['time'] -= 60
        await self.save(old)
        self.assertEqual(old.get_extra('jingjing_receipts_seen'), 1)
        self.assertEqual(self.rows('replies', 'message_id'), [('54',)])
        self.assertFalse(self.rows('exchanges', 'message_id'))
        self.assertFalse(self.markdown)

    async def test_queued_replies_cannot_cross_forget_all_with_a_bad_qq_clock(self):
        queued = now = time.time()
        learning = await asyncio.to_thread(LearningStore, self.root / 'dafeiyu_dialogue' / 'learning.db',
                                           clock=lambda: now)
        stamps = [None, 'unknown', True, 0, -1, float('nan'), float('inf'),
                  queued + 6, queued + 600, queued - 10]
        events = [message(str(60 + i), now=now) for i in range(len(stamps))]
        for event, stamp in zip(events, stamps):
            if stamp is None:
                event.message_obj.raw_message.clear()
            else:
                event.message_obj.raw_message['time'] = stamp
        before = [(dict(e.message_obj.raw_message), [dict(r) for r in e.get_extra('dafeiyu_confirmed_delivery')])
                  for e in events]

        self.plugin._receipt_lock = asyncio.Lock()
        with (patch('data.plugins.dafeiyu_natural_chat.main.time', NS(time=lambda: now)),
              patch.object(self.plugin.interaction, 'record_reply',
                           wraps=self.plugin.interaction.record_reply) as replies,
              patch.object(self.plugin.exchanges, 'record', wraps=self.plugin.exchanges.record) as pairs):
            async with self.plugin._receipt_lock:
                jobs = [asyncio.create_task(self.save(e)) for e in events]
                await asyncio.sleep(0)
                self.assertTrue(all(e.get_extra('jingjing_original_input') for e in events))
                self.assertFalse(replies.called)
                now = queued + 5
                turn = NS(actor='1234', origin=events[0].unified_msg_origin, message_id='70', observed_at=now)
                source = await asyncio.to_thread(learning.begin, turn, '忘掉所有记录')
                await asyncio.to_thread(learning.apply_privacy, source, dict(action='forget_all', ids=[]), [])
                now = queued + 10
            await asyncio.gather(*jobs)
            self.assertFalse(self.rows('replies', 'message_id'))
            self.assertFalse(self.rows('exchanges', 'message_id'))
            self.assertFalse(self.markdown)
            self.assertEqual([(e.message_obj.raw_message, e.get_extra('dafeiyu_confirmed_delivery'))
                              for e in events], before)
            self.assertTrue(all(e.get_extra('jingjing_receipts_seen') == 1 for e in events))

            # Later hooks see the entire confirmed text again. Even a formerly
            # future timestamp may look plausible by the second bubble.
            for event in (events[0], events[7]):
                event.get_extra('dafeiyu_confirmed_delivery').append(dict(kind='reply', text='第二句', at=now))
                await self.save(event)
                self.assertEqual(event.get_extra('jingjing_receipts_seen'), 2)
            self.assertFalse(self.rows('replies', 'message_id'))
            self.assertFalse(self.rows('exchanges', 'message_id'))
            self.assertFalse(self.markdown)

            fresh, missing = message('71', now=now), message('72', now=now)
            fresh.message_obj.raw_message['time'] = now - 1
            missing.message_obj.raw_message.clear()
            await self.save(fresh)
            await self.save(missing)
            expected = [queued] * (len(stamps) - 1) + [queued - 10, queued, queued, now - 1, now]
            for calls in (replies, pairs):
                self.assertEqual([c.kwargs['observed_at'] for c in calls.call_args_list], expected)
        self.assertEqual(self.rows('replies', 'message_id'), [('71',), ('72',)])
        self.assertEqual(self.rows('exchanges', 'message_id,confirmed'), [('71', 1), ('72', 1)])
        self.assertEqual([row[0] for row in self.markdown], ['71', '72'])

    async def test_write_error_propagates_and_retry_is_idempotent(self):
        event = message()
        with patch.object(self.plugin.exchanges, 'record', side_effect=sqlite3.OperationalError('busy')):
            with self.assertRaisesRegex(sqlite3.OperationalError, 'busy'):
                await self.save(event)
        self.assertIsNone(event.get_extra('jingjing_receipts_seen'))
        self.assertFalse(self.markdown)
        await asyncio.gather(self.save(event), self.save(event))
        self.assertEqual(self.rows('replies', 'body'), [('第一句',)])
        self.assertEqual(self.rows('exchanges', 'reply,confirmed'), [('第一句', 1)])
        self.assertEqual(self.markdown, [('41', '今天呢', 0)])
        self.assertEqual(event.get_extra('jingjing_receipts_seen'), 1)

    async def test_cancel_during_failed_write_preserves_the_error_and_allows_retry(self):
        event = message()
        loop = asyncio.get_running_loop()

        def fail(*args, **kwargs):
            loop.call_soon_threadsafe(task.cancel)
            raise sqlite3.OperationalError('write failed')

        with patch.object(self.plugin.interaction, 'record_reply', fail):
            task = asyncio.create_task(self.save(event))
            with self.assertRaises(asyncio.CancelledError) as raised:
                await task
        self.assertIsInstance(raised.exception.__cause__, sqlite3.OperationalError)
        self.assertIsNone(event.get_extra('jingjing_receipts_seen'))
        self.assertFalse(self.rows('exchanges', 'message_id'))
        self.assertFalse(self.markdown)
        await self.save(event)
        self.assertEqual(self.rows('replies', 'message_id'), [('41',)])
        self.assertEqual(self.rows('exchanges', 'message_id'), [('41',)])
        self.assertEqual(self.markdown, [('41', '今天呢', 0)])


if __name__ == '__main__':
    unittest.main()
