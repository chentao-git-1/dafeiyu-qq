"""Synthetic private photo handoff, stored reason and next-turn receipt. No network."""
import asyncio
from contextlib import closing
import json
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch

import test_draw_scene_contract as fx

bg, native = fx.background, fx.native
draw = native.drawing
SCENE = dict(fx.SCENE, accessories=('合成围巾',),
             lighting={'时段':'白天','季节':'冬季','北京时间':'2026-12-31 10:30','依据':'合成样本'})
PRIVATE = 'SYNTHETIC_NEVER_FORWARD'


class PhotoStatus(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fx.DrawScene.setUp(self)
        drawer = self.drawer
        drawer.image_dir = self.root / 'images'
        drawer.image_dir.mkdir()
        drawer.works = fx.WorkHistory(drawer.image_dir)
        drawer.pending, drawer.closing, drawer.background_tasks = None, False, set()
        self.send = self.app.context.send_message = AsyncMock(return_value={'message_id':111})
        self.app.context.get_platform = lambda *_: native.NS(bot=native.NS(
            call_action=native.NS(_dafeiyu_outbound_owner=True)))
        self.app.learning_store = lambda: native.NS(context_epoch=lambda:2)
        self.app.photo_after_draw = AsyncMock()
        self.app.verified_portrait_prompt = lambda prompt, _: prompt
        self.info = self.enterContext(patch.object(bg.logger, 'info'))
        self.enterContext(patch.object(draw, '_drawing_access', return_value=('fixture', {})))
        self.compare = self.enterContext(patch.object(draw, 'compare_frame', new_callable=AsyncMock))
        self.seq = 310

    def event(self, words='拍张全身照'):
        e = native.Event(words)
        e.unified_msg_origin = bg.ORIGIN
        e.get_sender_id = lambda: bg.OWNER
        e.message_obj.message_id = str(self.seq)
        e.set_extra('dafeiyu_context_epoch', 2)
        e.set_extra('dafeiyu_world_activity', {'intent':'self'})
        return e

    async def current(self, e=None, text='图片好了吗'):
        return await draw.DafeiyuDraw.current_picture(self.drawer, e or self.event(), text)

    async def run_photo(self, verdict='match', reason=None, *, before=SCENE, latest=SCENE,
                        block='', unavailable=False, cancel=False, replay=False, words='拍张全身照'):
        self.seq += 1
        rechecks = []
        async def read(e, *, sending=False):
            if not sending:
                return before, ''
            rechecks.append(1)
            if unavailable:
                e.set_extra('dafeiyu_photo_recheck_unavailable', True)
            return latest, block
        async def vision(context, origin, raw, review):
            if reason is not None:
                review['_frame_reason'] = reason
            if cancel:
                self.drawer.pending.cancelled = True
            return verdict
        self.app.photo_before_draw = read
        self.compare.side_effect = vision if verdict is not None else fx.checks.compare_frame
        prior = self.render.await_count
        for _ in range(2 if replay else 1):
            e = self.event(words)
            await draw.DafeiyuDraw.draw_tool(self.drawer, e, '合成取景', 'story_photo')
            await asyncio.gather(*self.drawer.background_tasks)
            self.assertIsNone(self.drawer.pending)
            self.assertFalse(e.sent)
        self.assertEqual(self.render.await_count, prior+1)
        self.assertEqual(self.compare.await_count, prior+1)
        with closing(sqlite3.connect(self.drawer.works.path)) as db:
            saved = db.execute('SELECT state FROM drawing_jobs WHERE token=?', (bg.identity(e),)).fetchone()[0]
        return saved, await self.current(), len(rechecks)

    async def test_clothing_and_subject_survive_detached_cleanup_and_replay(self):
        for reason, word in [('clothing','穿着'), ('subject','主体')]:
            state, receipt, checks = await self.run_photo('mismatch', reason, replay=True)
            self.assertEqual((state, checks), ('frame_'+reason, 0))
            self.assertIn(word, receipt['状态'])
            self.assertIn('不符', receipt['状态'])
            self.assertNotIn('现场', str(receipt))
            self.assertFalse(receipt['已送达作品'])
            self.assertTrue(any(state in c.args for c in self.info.call_args_list))
        self.assertFalse(list(self.drawer.image_dir.glob('drawing-*')))
        self.send.assert_not_awaited()

    async def test_real_checker_returns_the_cause_but_never_the_response_text(self):
        for reason in ('framing','subject'):
            self.vision.return_value = native.NS(completion_text='mismatch:'+reason)
            state, receipt, checks = await self.run_photo(None, words='给我看看今天的穿搭，拍张全身照')
            self.assertEqual((state, checks), ('frame_'+reason,0))
            self.assertNotIn('mismatch', str(receipt))
            self.assertNotIn('_frame_reason', SCENE)
        self.assertEqual(self.vision.await_count, 2)
        self.send.assert_not_awaited()

    async def test_clothing_only_sends_once_with_wire_notice_after_recheck(self):
        flags = []
        async def transfer(origin, chain):
            self.assertEqual(origin, bg.ORIGIN)
            self.assertEqual(len(chain.chain), 1)
            flags.append(bg.TRANSPORT.get().get('clothing_note'))
            return {'message_id': 1000 + len(flags)}
        self.send.side_effect = transfer
        for text, words in [('mismatch:clothing','想看你今天的穿搭'), ('mismatch:clothing','来张合照'),
                            ('minor:clothing','随便拍一张'), ('match','再拍一张')]:
            self.vision.return_value = native.NS(completion_text=text)
            state, receipt, checks = await self.run_photo(None, words=words, replay=True)
            self.assertEqual((state, checks), ('sent', 1))
            self.assertTrue(receipt['已送达作品'])
        self.assertEqual(flags, [True,True,True,False])
        self.assertEqual((self.render.await_count, self.vision.await_count, self.send.await_count), (4,4,4))

    async def test_only_clothing_cannot_bypass_scene_identity_or_consent(self):
        self.vision.return_value = native.NS(completion_text='mismatch:clothing')
        state, _, checks = await self.run_photo(None, latest=dict(SCENE, photo_place='北门'))
        self.assertEqual((state,checks), ('place_changed',1))
        state, _, checks = await self.run_photo(None, block='照片任务状态=会话绑定变更')
        self.assertEqual((state,checks), ('binding_changed',1))
        async def withdraw_during_check(*args, **kwargs):
            self.drawer.pending.cancelled = True
            return native.NS(completion_text='mismatch:clothing')
        self.vision.side_effect = withdraw_during_check
        state, _, _ = await self.run_photo(None)
        self.assertEqual(state, 'cancelled')
        self.vision.side_effect = None
        self.vision.return_value = native.NS(completion_text='mismatch:clothing, subject')
        state, _, checks = await self.run_photo(None)
        self.assertEqual((state,checks), ('frame_subject',0))
        self.send.assert_not_awaited()

    async def test_other_frame_conflicts_are_not_changes_after_the_shutter(self):
        for reason, label in [('travel','行程'),('location','地点'),('lighting','光照'),
                              ('request','内容'),('accessory','配饰'),('framing','构图')]:
            state, receipt, checks = await self.run_photo('mismatch', reason)
            self.assertEqual((state, checks), ('frame_'+reason, 0))
            self.assertIn(label, receipt['状态'])
            self.assertNotIn('变化', str(receipt))
        self.send.assert_not_awaited()

    async def test_old_checker_and_untrusted_details_stay_generic_and_private(self):
        for reason in (None, 'unspecified', PRIVATE, {'sent':PRIVATE}, 'sent'):
            state, receipt, checks = await self.run_photo('mismatch', reason, before=dict(SCENE,look=PRIVATE))
            self.assertEqual((state, checks), ('frame_mismatch', 0))
            self.assertIn('成图', receipt['状态'])
            self.assertNotIn(PRIVATE, str(receipt)+str(self.info.call_args_list))
        self.send.assert_not_awaited()

    async def test_unverified_is_distinct_from_a_known_mismatch(self):
        for verdict, reason, expected in [('timeout', None, 'frame_timeout'), ('unknown', None, 'frame_unverified'),
                                          ('unknown','unclear','frame_unclear'), ('unknown','unparsed','frame_unparsed')]:
            state, receipt, checks = await self.run_photo(verdict, reason)
            self.assertEqual((state, checks), (expected, 0))
            self.assertNotIn('不符', receipt['状态'])
            self.assertNotIn('现场', receipt['状态'])
        self.send.assert_not_awaited()

    async def test_recheck_refusal_binding_and_missing_state_are_not_a_confirmed_change(self):
        for reason, flag, expected in [('照片任务状态=会话绑定变更',False,'binding_changed'),
                                       ('照片任务状态=请求或会话已变化，未发送',False,'request_unverified'),
                                       ('预约拍照状态=已更新，旧请求未发送',False,'agreement_unverified'),
                                       ('换装照状态=发送前未能核实穿着，未发送',False,'outfit_unverified'),
                                       ('照片任务状态=当前场景未核实，未发送',True,'state_unverified'),
                                       ('',False,'state_unverified'),(PRIVATE,False,'withheld')]:
            state, receipt, checks = await self.run_photo(block=reason, unavailable=flag, latest=None)
            self.assertEqual((state, checks), (expected, 1))
            self.assertNotIn('现场或授权变化', str(receipt))
            self.assertNotIn(PRIVATE, str(receipt)+str(self.info.call_args_list))
        self.send.assert_not_awaited()

    async def test_real_travel_light_place_and_outfit_checks_remain_in_force(self):
        for changed, code, label in [(dict(photo_place='另一处'),'place_changed','位置'),
                (dict(lighting={'时段':'夜晚'}),'lighting_changed','光照'),
                (dict(travel=True,in_vehicle=True),'travel_changed','行程阶段'),
                (dict(look='合成毛衣'),'outfit_changed','衣饰'),
                (dict(accessories=()),'outfit_changed','衣饰'),
                (dict(photo_place=''),'state_unverified','未能核实'),
                (dict(look=''),'outfit_unverified','未能核实'),
                (dict(travel=True,boarding_unverified=True),'route_unverified','行程')]:
            state, receipt, checks = await self.run_photo(latest=dict(SCENE, **changed))
            self.assertEqual((state, checks),(code, 1))
            self.assertIn(label, str(receipt))
        self.send.assert_not_awaited()

    async def test_direct_followup_is_scoped_to_the_authorized_private_turn(self):
        await self.run_photo('mismatch', 'clothing')
        words = '为什么老是提示现场变了？'
        receipt = await self.current(text=words)
        self.assertIsNotNone(receipt)
        self.assertIn('穿着', receipt['状态'])
        self.assertIsNone(await self.current(text='今天的天气怎么样'))
        for key, value in [('dafeiyu_context_epoch',3), ('cron_job',True), ('dafeiyu_semantic_forgetting',True)]:
            e = self.event()
            e.set_extra(key, value)
            self.assertIsNone(await self.current(e, words))
        e = self.event()
        e.get_group_id = lambda:'fixture-group'
        self.assertIsNone(await self.current(e, words))
        self.drawer._allowed = lambda _:False
        self.assertIsNone(await self.current(text=words))

    async def test_legacy_record_does_not_invent_a_specific_reason(self):
        await self.run_photo('mismatch', 'subject')
        with closing(sqlite3.connect(self.drawer.works.path)) as db, db:
            db.execute("UPDATE drawing_jobs SET state='withheld'")
        note = (await self.current())['状态']
        self.assertIn('未发送', note)
        self.assertNotIn('现场', note)
        self.assertNotIn('主体', note)

    async def test_cancellation_wins_and_duplicate_submission_cannot_generate(self):
        state, receipt, checks = await self.run_photo('mismatch','subject',cancel=True,replay=True)
        self.assertEqual((state, receipt['状态'], checks),('cancelled',bg.STATE['cancelled'],0))
        self.send.assert_not_awaited()

    async def test_success_and_casual_timeout_still_send_once_and_require_a_receipt(self):
        for verdict, words in [('match','拍张全身照'), ('timeout','随手拍一张'), ('minor','随手拍一张')]:
            state, receipt, checks = await self.run_photo(verdict, 'clothing', replay=True, words=words)
            self.assertEqual((state, checks), ('sent', 1))
            self.assertTrue(receipt['已送达作品'])
        self.assertEqual(self.send.await_count, 3)

    async def test_changed_authorization_prevents_the_send_and_is_not_a_scene_change(self):
        async def expired(*args, **kwargs):
            self.app.learning_store = lambda: native.NS(context_epoch=lambda:3)
            return b'frame', '.png', (32,32)
        self.render.side_effect = expired
        state, receipt, checks = await self.run_photo()
        self.assertEqual((state, checks), ('request_unverified',1))
        self.assertIn('授权', receipt['状态'])
        self.send.assert_not_awaited()

    async def test_cancellation_after_submission_cannot_turn_an_unknown_result_into_unsent(self):
        async def uncertain(*args):
            self.drawer.pending.cancelled = True
            raise TimeoutError(PRIVATE)
        self.send.side_effect = uncertain
        state, receipt, checks = await self.run_photo(replay=True)
        self.assertEqual((state, checks), ('unknown',1))
        self.assertNotIn('未发送', receipt['状态'])
        self.send.assert_awaited_once()

    async def test_unconfirmed_delivery_keeps_its_own_status_and_is_not_retried(self):
        self.send.side_effect = TimeoutError(PRIVATE)
        state, receipt, checks = await self.run_photo(replay=True)
        self.assertEqual((state, checks), ('unknown', 1))
        self.assertNotIn(PRIVATE, json.dumps(receipt))
        self.send.assert_awaited_once()


if __name__ == '__main__':
    unittest.main(argv=[__file__])
