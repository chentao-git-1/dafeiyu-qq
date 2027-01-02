"""Replay the daily cover path with synthetic public material and no external transport."""
import asyncio
import sqlite3
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_evening_native as native
from data.plugins.astrbot_plugin_dafeiyu_draw import main as drawing
from data.plugins.astrbot_plugin_qzone.core import daily_publish as daily, post_images as images


DAY = '2026-10-28'
ROW = '09:15  完成：在陶坊给白瓷杯画格纹'
OTHER = '19:30  完成：回钟楼给铜铃换红绳'
TEXT = '我在陶坊给白瓷杯画格纹。'
PAIR = TEXT + '晚上回钟楼给铜铃换红绳。'
TRIPLE = PAIR + '操场那头亮起一排灯。'
PANELS = (ROW, OTHER, '21:00  事件：操场那头亮起一排灯')
SECRET = 'SYNTHETIC_PRIVATE_QUERY'


class DiaryCover(unittest.IsolatedAsyncioTestCase):
    candidate = native.Diary.candidate
    row = native.Diary.row
    due = native.Diary.due

    async def asyncSetUp(self):
        await native.Diary.asyncSetUp(self)
        self.images.stop()  # Exercise the real prepare_post_images and EditorialPolicy.
        self.drawer = drawing.DafeiyuDraw.__new__(drawing.DafeiyuDraw)
        self.drawer.config = {}
        self.drawer.lock = asyncio.Lock()
        self.drawer.image_dir = self.data
        self.cfg.context.get_registered_star = lambda name: (
            NS(activated=True, star_cls=self.drawer) if name == 'astrbot_plugin_dafeiyu_draw' else None)
        self.enterContext(patch.object(drawing, '_drawing_access', return_value=('fixture', {})))
        self.render = self.enterContext(patch.object(drawing, 'generate', AsyncMock(side_effect=AssertionError(SECRET))))
        self.warn = self.enterContext(patch.object(daily.logger, 'warning'))
        self.enterContext(patch.object(daily, 'result'))
        self.enterContext(patch.object(daily, 'problem', AsyncMock()))
        await self.due()
        self.now = self.now.replace(hour=22, minute=29, second=26)

    async def replay(self, text=TEXT, rows=(ROW,)):
        self.service.llm.generate_post.return_value = text
        await self.editorial.remember_candidate(text, dict(
            diary=True, day=DAY, kind='鱼世界生活', chat_topics=[],
            world_life=dict(source='world_day', date=DAY, timeline=list(rows))))
        await self.publisher._run_task(DAY)
        await self.publisher._run_task(DAY)
        self.service.llm.generate_post.assert_awaited_once()
        self.assertNotIn(SECRET, str(self.warn.call_args_list))
        self.assertNotIn(text, str(self.warn.call_args_list))
        return [call.args for call in self.warn.call_args_list]

    def plain(self):
        self.assertEqual(self.row()[1], 'published')
        self.service.publish_post.assert_awaited_once()
        self.assertEqual(self.outbound[0]['images'], [])

    async def test_mismatched_actor_remains_a_refusal_without_render(self):
        warnings = await self.replay('店员在陶坊给白瓷杯画格纹。')
        self.plain()
        self.render.assert_not_awaited()
        self.assertEqual(warnings[0][1:], ('scene', 'no_match'))

    async def test_paraphrase_preserves_strict_match_rule_and_publishes_original_once(self):
        text = '我在陶坊把格纹画上了白瓷杯。'
        warnings = await self.replay(text)
        self.plain()
        self.assertEqual(self.outbound[0]['text'], text)
        self.render.assert_not_awaited()
        self.assertEqual(warnings[0][1:], ('scene', 'no_match'))

    async def test_empty_timeline_is_not_a_provider_error(self):
        warnings = await self.replay(rows=())
        self.plain()
        self.render.assert_not_awaited()
        self.assertEqual(warnings[0][1:], ('empty_timeline', 'no_match'))

    async def test_blank_and_non_string_rows_do_not_make_a_timeline(self):
        warnings = await self.replay(rows=('  ', None, 123, {}, '\t'))
        self.plain()
        self.render.assert_not_awaited()
        self.assertEqual(warnings[0][1:], ('empty_timeline', 'no_match'))

    async def test_withdraw_after_first_image_stops_before_second_legacy_call(self):
        calls = []
        async def legacy(prompt, *, presentation, shows_face):
            calls.append(prompt)
            await self.editorial.discard_candidate(PAIR)
            return 'first.png'
        self.drawer.generate_for_qzone = legacy
        self.assertFalse(await self.replay(PAIR, (ROW, OTHER)))
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.row()[1:], ('cancelled', ''))
        self.service.publish_post.assert_not_awaited()

    async def test_expiry_between_slots_does_not_request_another_image(self):
        async def first(*args, **kwargs):
            self.now = self.now.replace(hour=22, minute=30, second=0)
            return 'first.png'
        renderer = self.drawer.generate_for_qzone = AsyncMock(side_effect=first)
        self.assertFalse(await self.replay(PAIR, (ROW, OTHER)))
        renderer.assert_awaited_once()
        self.assertEqual(self.row()[1], 'expired')
        self.service.publish_post.assert_not_awaited()

    async def test_withdraw_during_collage_outfit_lookup(self):
        async def withdraw(text, row):
            await self.editorial.discard_candidate(text)
            return '虚构外套'
        self.editorial.world_cover_outfit = AsyncMock(side_effect=withdraw)
        renderer = self.drawer.generate_for_qzone = AsyncMock()
        self.assertFalse(await self.replay(TRIPLE, PANELS))
        self.assertTrue(self.editorial.world_cover_outfit.await_count)
        renderer.assert_not_awaited()
        self.service.publish_post.assert_not_awaited()
        self.assertEqual(self.row()[1], 'cancelled')

    async def test_window_closes_while_reading_permission(self):
        original = self.editorial.ensure_current
        async def slow_check(*args):
            plan = await original(*args)
            self.now = self.now.replace(hour=22, minute=30, second=0)
            return plan
        async def prepare(*args):
            self.editorial.ensure_current = slow_check
        self.editorial.world_cover_outfit = prepare
        renderer = self.drawer.generate_for_qzone = AsyncMock()
        self.assertFalse(await self.replay())
        renderer.assert_not_awaited()
        self.service.publish_post.assert_not_awaited()
        self.assertEqual(self.row()[1], 'expired')

    async def test_late_withdrawal_after_async_route_never_reaches_generate(self):
        async def route(*args):
            await self.editorial.discard_candidate(PAIR)
        with patch.object(drawing, '_prepare_route', side_effect=route) as prepare:
            self.assertFalse(await self.replay(PAIR, (ROW, OTHER)))
        prepare.assert_awaited_once()
        self.render.assert_not_awaited()
        self.assertFalse(self.drawer.lock.locked())
        self.service.publish_post.assert_not_awaited()
        self.assertEqual(self.row()[1], 'cancelled')

    async def test_check_error_is_not_treated_as_an_optional_album_slot(self):
        async def route(*args):
            self.editorial.ensure_current = AsyncMock(side_effect=sqlite3.OperationalError(SECRET))
        with patch.object(drawing, '_prepare_route', side_effect=route) as prepare:
            warnings = await self.replay(PAIR, (ROW, OTHER))
        prepare.assert_awaited_once()
        self.render.assert_not_awaited()
        self.assertEqual(self.row()[1:], ('failed', ''))
        self.assertIn('stage=authorization reason=check_failed', warnings[0][0])
        self.service.publish_post.assert_not_awaited()

    async def test_authorized_pair_generates_each_slot_once_and_publishes_once(self):
        self.render.side_effect = None
        self.render.return_value = (b'fixture', '.png', (24, 24))
        with patch.object(drawing, 'space_image', return_value=(b'fixture', '.png')):
            self.assertFalse(await self.replay(PAIR, (ROW, OTHER)))
        self.assertEqual(self.render.await_count, 2)
        self.assertNotEqual(*[call.args[1] for call in self.render.await_args_list])
        self.service.publish_post.assert_awaited_once()
        self.assertEqual(len(self.outbound[0]['images']), 2)
        self.assertEqual(self.row()[1], 'published')

    async def test_legacy_collage_keeps_signature_and_does_not_retry_type_error(self):
        calls = []
        async def legacy(prompt, *, presentation, shows_face):
            calls.append(prompt)
            raise TypeError(SECRET)
        self.drawer.generate_for_qzone = legacy
        warnings = await self.replay(TRIPLE, PANELS)
        self.assertEqual(len(calls), 1)
        self.assertIn('第3格', calls[0])
        self.assertEqual(warnings[0][1:], ('collage', 'type'))
        self.plain()

    async def test_ordinary_directed_post_does_not_need_daily_permission(self):
        self.editorial.ensure_current = AsyncMock(side_effect=AssertionError(SECRET))
        renderer = self.drawer.generate_for_qzone = AsyncMock(return_value='manual.png')
        paths = await images.prepare_post_images(self.cfg.context, TEXT, editorial=self.editorial,
                                                 owner_direction='画一片星空')
        self.assertEqual(paths, ['manual.png'])
        renderer.assert_awaited_once()
        self.assertNotIn('before_generate', renderer.await_args.kwargs)
        self.editorial.ensure_current.assert_not_awaited()

    async def test_upload_prepare_only_logs_fixed_code_before_one_plain_fallback(self):
        renderer = self.drawer.generate_for_qzone = AsyncMock(return_value='single.png')
        self.service.publish_post.side_effect = [daily.ImagePreparationFailed(SECRET), NS(tid='plain')]
        warnings = await self.replay()
        renderer.assert_awaited_once()
        self.assertNotIn('before_generate', renderer.await_args.kwargs)
        self.assertIn('stage=upload_prepare reason=image_preparation_failed', warnings[0][0])
        self.assertEqual([c.kwargs['images'] for c in self.service.publish_post.await_args_list], [['single.png'], []])
        self.assertEqual(self.row()[1], 'published')

    async def test_revoked_during_upload_does_not_fall_back_to_text(self):
        self.drawer.generate_for_qzone = AsyncMock(return_value='single.png')
        async def upload(**kwargs):
            await self.editorial.discard_candidate(TEXT)
            raise daily.ImagePreparationFailed(SECRET)
        self.service.publish_post.side_effect = upload
        self.assertFalse(await self.replay())
        self.service.publish_post.assert_awaited_once()
        self.assertEqual(self.row()[1:], ('cancelled', ''))

    async def test_ambiguous_post_write_never_replays_image_or_text(self):
        renderer = self.drawer.generate_for_qzone = AsyncMock(return_value='single.png')
        self.service.publish_post.side_effect = TimeoutError(SECRET)
        warnings = await self.replay()
        self.assertNotIn('upload_prepare', str(warnings))
        self.service.publish_post.assert_awaited_once()
        renderer.assert_awaited_once()
        self.assertEqual(self.row()[1], 'unknown')

    async def test_busy_before_any_billable_request(self):
        async with self.drawer.lock:
            warnings = await self.replay()
        self.plain()
        self.render.assert_not_awaited()
        self.assertEqual(warnings[0][1:], ('render', 'draw_busy'))

    async def test_provider_failure_does_not_replay(self):
        self.render.side_effect = drawing.DrawingError(SECRET, http_status=429)
        warnings = await self.replay()
        self.plain()
        self.render.assert_awaited_once()
        self.assertEqual(warnings[0][1:], ('render', 'http_429'))

    async def test_own_image_and_unknown_exception_are_redacted(self):
        self.editorial.own_image = AsyncMock(side_effect=type(SECRET, (Exception,), {})(SECRET))
        warnings = await self.replay()
        self.plain()
        self.render.assert_not_awaited()
        self.assertEqual(warnings[0][1:], ('own_image', 'other'))

    async def test_timeline_failure_precedes_generation(self):
        self.editorial.world_cover_timeline = AsyncMock(side_effect=OSError(SECRET))
        warnings = await self.replay()
        self.plain()
        self.render.assert_not_awaited()
        self.assertEqual(warnings[0][1:], ('timeline', 'io'))

    async def test_disconnected_drawer_is_not_a_scene_refusal(self):
        self.cfg.context.get_registered_star = lambda *_: None
        warnings = await self.replay()
        self.plain()
        self.render.assert_not_awaited()
        self.assertEqual(warnings[0][1:], ('plugin', 'runtime'))

    async def test_collage_transfer_failure_is_one_render_only(self):
        self.render.side_effect = drawing.DrawingError(SECRET, stage='transfer')
        warnings = await self.replay(TRIPLE, PANELS)
        self.plain()
        self.render.assert_awaited_once()
        self.assertEqual(warnings[0][1:], ('collage', 'draw_transfer'))

    async def test_both_slots_failed_are_logged_separately_without_retry(self):
        self.render.side_effect = [drawing.DrawingError(SECRET, stage='download'), TimeoutError(SECRET)]
        warnings = await self.replay(TEXT + '晚上回钟楼给铜铃换红绳。', (ROW, OTHER))
        self.plain()
        self.assertEqual(self.render.await_count, 2)
        self.assertEqual([entry[1:] for entry in warnings],
                         [('render', 'draw_download'), ('render', 'timeout'), ('album', 'runtime')])

    async def test_album_keeps_success_and_redacts_failed_slot(self):
        renderer = AsyncMock(side_effect=[type(SECRET, (Exception,), {})(SECRET), 'synthetic.png'])
        self.drawer.generate_for_qzone = renderer
        warnings = await self.replay(TEXT + '晚上回钟楼给铜铃换红绳。', (ROW, OTHER))
        self.assertEqual(renderer.await_count, 2)
        self.assertEqual([call[1:] for call in warnings], [('render', 'other')])
        self.service.publish_post.assert_awaited_once()
        self.assertEqual(self.outbound[0]['images'], ['synthetic.png'])

    async def test_cancel_during_preparation_never_publishes(self):
        self.editorial.world_cover_timeline = AsyncMock(side_effect=daily.DiaryCancelled(SECRET))
        self.assertFalse(await self.replay())
        self.assertEqual(self.row()[1], 'cancelled')
        self.service.publish_post.assert_not_awaited()
        self.render.assert_not_awaited()

    def test_only_allowlisted_metadata_reaches_the_logger(self):
        trace = images.CoverTrace()
        self.assertEqual(trace.failure(sqlite3.OperationalError(SECRET)), ('own_image', 'sqlite'))
        trace.stage = SECRET
        for status, phase in ((SECRET, SECRET), (599, []), (True, {})):
            self.assertEqual(trace.failure(drawing.DrawingError(SECRET, http_status=status, stage=phase)),
                             ('prepare', 'drawing'))


if __name__ == '__main__':
    unittest.main(argv=[__file__])
