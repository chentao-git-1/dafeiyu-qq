"""Offline world receipts at both QQ delivery boundaries, before downstream hooks."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import data.plugins
data.plugins.__path__ = [sys.argv.pop(1), *data.plugins.__path__]
from astrbot.api.event import MessageChain
from astrbot.core.message.components import Plain
from data.plugins.dafeiyu_runtime import delivery
from data.plugins.dafeiyu_runtime.private_outbound import PrivateOutbound
from data.plugins.dafeiyu_runtime.reliability import ReplyReliability
from dafeiyu.initiative import continuity
from dafeiyu.initiative.spontaneous_store import InitiativeStore
from dafeiyu.memory.owner_days import OWNER, ORIGIN
from dafeiyu.runtime.outbound import BOT, OutboundStore
from dafeiyu.runtime.share_receipts import capture


class WorldDeliveryIdentity(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        data = self.root / 'plugin_data'
        self.store = InitiativeStore(data / 'dafeiyu_companion/proactive.db', clock=lambda: 1_800_000_000.5)
        self.wire = OutboundStore(data / 'dafeiyu_runtime/outgoing.db', clock=self.store.clock)
        self.assertTrue(self.store.track_world_send('world:earlier', 'world_share', False))
        self.assertTrue(self.store.confirm_dispatch('world:earlier', '71001', self.store.clock()))
        # The dispatch table retains the first ID. Later IDs can be known only to the wire store.
        with capture(OWNER, 'world:earlier'):
            self.wire.record(OWNER, '先前消息的第二段。', {'message_id': 71002})

    def event(self, wake, source='world_share', *, tracked=True):
        extras = dict(fishworld_wake_id=wake, fishworld_confirmed_progress=source == 'world_progress')
        if tracked:
            self.assertTrue(self.store.reserve_contact('world:' + wake))
            extras.update(dafeiyu_contact_store=self.store, dafeiyu_contact_reservation='world:' + wake)
        raw = dict(post_type='message', self_id=BOT, user_id=OWNER)
        event = NS(unified_msg_origin=ORIGIN, get_extra=extras.get, set_extra=extras.__setitem__,
                   message_obj=NS(message_id='fishworld_' + wake, raw_message=raw))
        self.assertEqual(delivery.owner_delivery_source(event), source)
        return event

    async def bubbles(self, event, *ids):
        send = AsyncMock(side_effect=[{'message_id': mid} for mid in ids])
        replies = ReplyReliability(send)
        for i in range(len(ids)):
            await replies.send(event, MessageChain(chain=[Plain(f'第{i+1}段。')]))
        self.assertEqual(send.await_count, len(ids))
        return [(r['message_id'], r['text']) for r in delivery.receipts(event)]

    async def test_wrong_first_id_never_reaches_public_readers_or_replays(self):
        for index, source in enumerate(('world_share', 'world_progress')):
            with self.subTest(source=source):
                event = self.event(source, source)
                picture = NS(text_receipt=Mock())
                event.set_extra('dafeiyu_background_picture', picture)
                with patch.object(continuity, 'delivered') as seen:
                    self.assertEqual(await self.bubbles(event, 71001), [])
                seen.assert_not_called()
                picture.text_receipt.assert_not_called()
                self.assertFalse(event.get_extra('dafeiyu_owner_delivery_logged'))
                self.assertEqual(self.store.status()['sent_today'], index)
                self.assertEqual(self.store.status()['last_share_delivery']['outcome'], 'waiting_receipt')
                repeat = self.event(source, source, tracked=False)
                restored = InitiativeStore(self.store.path, clock=self.store.clock)
                repeat.set_extra('dafeiyu_contact_store', restored)
                again = AsyncMock()
                self.assertEqual(await delivery.send_world(repeat, source, again), (False, None))
                with capture(OWNER, 'world:' + source):
                    self.wire.record_share(OWNER, {'message_id': 71100 + index})
                self.assertEqual(restored.reconcile_shares(self.wire.path, OWNER), [source])
                self.assertFalse(restored.reconcile_shares(self.wire.path, OWNER))
                self.assertEqual(restored.status()['sent_today'], index + 1)
                self.assertFalse(delivery.receipts(event))
                self.assertEqual(await delivery.send_world(repeat, source, again), (False, None))
                again.assert_not_awaited()

    async def test_only_the_foreign_middle_bubble_is_excluded(self):
        for index, source in enumerate(('world_share', 'world_progress')):
            with self.subTest(source=source):
                event = self.event(source, source)
                first = 72000 + index
                rows = await self.bubbles(event, first, 71001, -first)
                self.assertEqual(rows, [(str(first), '第1段。'), (str(-first), '第3段。')])
                self.assertEqual(self.store.status()['sent_today'], index + 1)
                self.assertEqual(self.store.status()['last_share_delivery']['outcome'], 'delivered')

    async def test_later_id_of_another_wake_is_scoped_to_the_wire_peer(self):
        peer = '7000000003'
        with capture(peer, 'world:elsewhere'):
            self.wire.record_share(peer, {'message_id': 72013})
        event = self.event('mixed', 'world_progress')
        rows = await self.bubbles(event, 72012, 71002, 72013)
        self.assertEqual(rows, [('72012', '第1段。'), ('72013', '第3段。')])
        self.assertEqual(self.store.status()['sent_today'], 1)

    async def test_tool_capture_preserves_raw_result_without_confirming_a_foreign_id(self):
        event = self.event('tool', 'world_progress')
        event.set_extra('dafeiyu_world_tool_inflight', True)
        original = AsyncMock(return_value={'message_id': 71002})
        bot = NS(call_action=original)
        platform = NS(bot=bot, meta=lambda: NS(id='dafeiyu-qq'))
        context = NS(get_platform=lambda _: platform,
                     get_config=lambda _: {'platform_settings': {'id_whitelist': [ORIGIN]}})
        observer = PrivateOutbound(context, self.root)
        self.addCleanup(observer.close)
        observer.store = self.wire
        await observer.observe_bot()
        token = delivery.WORLD_TURN.set(event)
        try:
            result = await bot.call_action('send_private_msg', user_id=OWNER, message='另一件事。')
        finally:
            delivery.WORLD_TURN.reset(token)
        original.assert_awaited_once()
        self.assertEqual(result, {'message_id': 71002})
        self.assertFalse(delivery.receipts(event))
        self.assertFalse(event.get_extra('dafeiyu_world_tool_confirmed'))
        self.assertEqual(self.store.status()['sent_today'], 0)

    async def test_same_key_reconciled_before_return_still_allows_following_bubbles(self):
        event = self.event('early')
        wire = AsyncMock(side_effect=[{'message_id': 73101}, {'message_id': 73102}])
        recovered = []

        async def routed(event, chain):
            self.wire.record_share(OWNER, await wire())
            recovered.extend(self.store.reconcile_shares(self.wire.path, OWNER))
            return True

        replies = ReplyReliability(routed)
        for word in ('第一句。', '第二句。'):
            await replies.send(event, MessageChain(chain=[Plain(word)]))
        self.assertEqual(recovered, ['world_share'])
        self.assertEqual([r['message_id'] for r in delivery.receipts(event)], ['73101', '73102'])
        self.assertEqual(self.store.status()['sent_today'], 1)
        self.assertEqual(wire.await_count, 2)

    async def test_without_store_valid_ids_and_duplicate_filter_are_unchanged(self):
        event = self.event('no-store', tracked=False)
        self.assertEqual(await self.bubbles(event, 74001, 74001, -74002),
                         [('74001', '第1段。'), ('-74002', '第3段。')])


if __name__ == '__main__':
    unittest.main(argv=[__file__])
