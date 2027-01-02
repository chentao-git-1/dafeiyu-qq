"""Exercise the real private OneBot wrapper with an in-memory fake wire only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

from dafeiyu.initiative.stickers import TRANSPORT
from dafeiyu.memory.owner_days import OWNER
from dafeiyu.runtime.outbound import BOT
from dafeiyu_runtime.private_outbound import PrivateOutbound


IMAGE = {'type':'image', 'data':{'file':'base64://Zml4dHVyZQ=='}}
NOTE = {'type':'text', 'data':{'text':'衣服可能和实际穿着有出入。'}}


class WireNote(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.wire = AsyncMock(return_value={'status':'ok','retcode':0,'data':{'message_id':321}})
        self.bot = NS(call_action=self.wire)
        platform = NS(bot=self.bot, meta=lambda:NS(id='dafeiyu-qq'))
        context = NS(get_platform=lambda name:platform,
                     get_config=lambda *_:{'platform_settings':{'id_whitelist':[OWNER]}})
        observer = PrivateOutbound(context, Path(self.enterContext(TemporaryDirectory())))
        self.addCleanup(observer.close)
        observer.store = NS(record=AsyncMock())
        await observer.observe_bot()
        self.assertIs(self.bot.call_action._dafeiyu_outbound_owner, observer)
        self.stamp = dict(target=OWNER, fresh_draw=True, clothing_note=True, mid=None, allowed=lambda:True)

    async def submit(self, parts=None, target=OWNER, account=BOT):
        token = TRANSPORT.set(self.stamp)
        try:
            return await self.bot.call_action('send_private_msg', user_id=target, self_id=account,
                                               message=[IMAGE] if parts is None else parts)
        finally:
            TRANSPORT.reset(token)

    async def test_single_send_with_fixed_note_and_one_real_receipt_path(self):
        await self.submit()
        self.wire.assert_awaited_once_with('send_private_msg', user_id=OWNER, self_id=BOT, message=[IMAGE,NOTE])
        self.assertEqual(self.stamp['mid'], '321')
        self.assertFalse(self.stamp['rejected'])

    async def test_plain_photo_album_and_non_boolean_flag_never_gain_a_note(self):
        for flags in [dict(clothing_note=False), dict(clothing_note='yes'), dict(clothing_note=1),
                      dict(fresh_draw=False,album=True)]:
            self.stamp.update(fresh_draw=True,clothing_note=True,album=False,mid=None)
            self.stamp.update(flags)
            await self.submit()
            self.assertEqual(self.wire.await_args.kwargs['message'], [IMAGE])
            self.assertEqual(self.stamp['mid'], '321')
        self.assertEqual(self.wire.await_count,4)

    async def test_wrong_account_and_different_target_never_claim_a_photo_receipt(self):
        for args in [dict(account='12345'),dict(target='54321')]:
            await self.submit(**args)
            self.assertIsNone(self.stamp['mid'])
        for call in self.wire.await_args_list:
            self.assertEqual(call.kwargs['message'],[IMAGE])

    async def test_input_text_and_extra_segments_are_rejected_before_annotation(self):
        for parts in ([IMAGE,NOTE],[NOTE,IMAGE],[IMAGE,IMAGE],[NOTE],[]):
            self.assertFalse(await self.submit(parts))
            self.assertTrue(self.stamp['rejected'])
            self.assertIsNone(self.stamp['mid'])
        self.wire.assert_not_awaited()

    async def test_revoked_drawing_never_reaches_the_wire(self):
        self.stamp['allowed'] = lambda:False
        self.assertFalse(await self.submit())
        self.assertTrue(self.stamp['rejected'])
        self.assertIsNone(self.stamp['mid'])
        self.wire.assert_not_awaited()

    async def test_explicit_failure_and_missing_receipt_never_trigger_a_second_send(self):
        self.wire.side_effect = [{'status':'failed','retcode':1,'message_id':321}, {'status':'ok'}, TimeoutError()]
        await self.submit()
        self.assertTrue(self.stamp['rejected'])
        self.assertIsNone(self.stamp['mid'])
        await self.submit()
        self.assertIsNone(self.stamp['mid'])
        with self.assertRaises(TimeoutError):
            await self.submit()
        self.assertIsNone(self.stamp['mid'])
        self.assertEqual(self.wire.await_count,3)


if __name__ == '__main__':
    unittest.main(argv=[__file__])
