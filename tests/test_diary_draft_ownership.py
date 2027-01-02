"""Synthetic draft replacement races through the existing daily job and image gates."""
import asyncio
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_diary_image_diagnostics as fixture
from data.plugins.astrbot_plugin_qzone.core import editorial
from data.plugins.astrbot_plugin_qzone.core.diary import DiaryCancelled


DAY, TEXT = fixture.DAY, fixture.TEXT
ALT = TEXT + '白瓷杯的第二面。'


def plan(key='initial', *, topic='陶艺', day=DAY):
    return dict(diary=True, day=day, topic=topic, kind='鱼世界生活',
                chat_topics=[dict(key=key, date=day, summary='相同的公开话题')],
                world_life=dict(source='world_day', date=day, timeline=[fixture.ROW]))


class Ownership(unittest.IsolatedAsyncioTestCase):
    candidate = fixture.DiaryCover.candidate
    due = fixture.DiaryCover.due
    row = fixture.DiaryCover.row

    async def asyncSetUp(self):
        await fixture.DiaryCover.asyncSetUp(self)
        self.other = editorial.EditorialPolicy(self.path)
        await self.other.initialize()
        self.permitted = {'initial', 'next'}
        for policy in (self.editorial, self.other):
            policy.daily_facts.topics_valid = lambda items: all(item['key'] in self.permitted for item in items)
        self.drawer.generate_for_qzone = AsyncMock(return_value='synthetic.png')
        self.service.llm.generate_post.side_effect = self.write

    async def write(self, **kwargs):
        # Same handoff as LLMAction.generate_post, with a fixed local draft instead of a provider.
        await self.editorial.remember_candidate(TEXT, plan())
        return TEXT

    async def run_job(self, status='cancelled', draws=0, posts=0):
        with patch.object(editorial.time, 'time', return_value=self.now.timestamp()):
            await self.publisher._run_task(DAY)
            await self.publisher._run_task(DAY)
        self.assertEqual(self.row()[1], status)
        self.service.llm.generate_post.assert_awaited_once()
        self.assertEqual(self.drawer.generate_for_qzone.await_count, draws)
        self.assertEqual(len(self.outbound), posts)
        self.assertEqual(self.service.publish_post.await_count, posts)

    def receipt(self):
        return NS(tid='confirmed', uin=editorial.BOT, text=TEXT, create_time=self.now.timestamp())

    def writer(self, reply):
        # Exercise the real saving handoff, with only a synthetic local response.
        native = fixture.native
        obj = native.llm.LLMAction.__new__(native.llm.LLMAction)
        obj.editorial = self.editorial
        obj.cfg = NS(llm=NS(post_provider_id='offline', post_prompt=''), client=object())
        obj._get_provider = Mock(return_value=Mock(spec=native.Provider))
        obj._public_text = AsyncMock(side_effect=reply)
        self.enterContext(patch.object(native.llm, 'identity_profile', return_value=dict(name='示例', tone='自然')))
        self.editorial.choose_plan = AsyncMock(return_value=(plan(), []))
        self.service.llm.generate_post.side_effect = obj.generate_post
        return obj._public_text

    async def test_unchanged_writer_and_receipt_preserve_plan_and_schema(self):
        def schema():
            with closing(sqlite3.connect(self.path)) as db:
                return db.execute('SELECT name,sql FROM sqlite_master ORDER BY name').fetchall()
        before = schema()
        async def reply(*args, **kwargs):
            return TEXT
        async def confirm(**kwargs):
            await kwargs['before_publish']()
            post = self.receipt()
            await self.editorial.record_published(post)
            self.outbound.append(kwargs)
            return post
        writer = self.writer(reply)
        self.service.publish_post.side_effect = confirm
        await self.run_job('published', 1, 1)
        writer.assert_awaited_once()
        self.assertEqual(schema(), before)
        with closing(sqlite3.connect(self.path)) as db:
            saved = json.loads(db.execute('SELECT plan FROM qzone_editorial_posts').fetchone()[0])
        self.assertEqual(saved, plan())
        self.assertTrue(await self.editorial.has_diary(DAY))

    async def test_same_body_and_topic_cannot_borrow_replacement_permission(self):
        async def switch(*_):
            self.permitted.remove('initial')
            await asyncio.create_task(self.other.remember_candidate(TEXT, plan('next')))
        self.editorial.world_cover_outfit = switch
        await self.run_job()
        self.assertEqual(await self.editorial.ensure_current(TEXT, self.now.timestamp()), plan('next'))

    async def test_revoke_and_recreate_identical_plan_in_same_second(self):
        async def restore(*_):
            await self.other.discard_candidate(TEXT)
            await self.other.remember_candidate(TEXT, plan())
        self.editorial.world_cover_outfit = restore
        await self.run_job()
        self.assertEqual(await self.other.candidate_plan(TEXT), plan())

    async def test_new_text_same_topic_supersedes_without_resurrecting_old_grant(self):
        async def replace(*_):
            await self.other.remember_candidate(ALT, plan('next'))
        self.editorial.world_cover_outfit = replace
        await self.run_job()
        self.assertEqual(await self.other.ensure_current(ALT, self.now.timestamp()), plan('next'))
        await self.other.discard_candidate(ALT)
        with self.assertRaises(DiaryCancelled):
            await self.other.ensure_current(TEXT, self.now.timestamp())

    async def test_newer_draft_saved_while_writer_is_running_wins(self):
        async def delayed(*args, **kwargs):
            await self.other.remember_candidate(TEXT, plan('next'))
            return TEXT
        writer = self.writer(delayed)
        await self.run_job()
        writer.assert_awaited_once()
        self.assertEqual(await self.other.candidate_plan(TEXT), plan('next'))

    async def test_withdraw_during_writing_cannot_be_undone_by_a_late_reply(self):
        await self.other.remember_candidate(TEXT, plan())
        async def delayed(*args, **kwargs):
            await self.other.discard_candidate(TEXT)
            return TEXT
        writer = self.writer(delayed)
        await self.run_job()
        writer.assert_awaited_once()
        self.assertFalse(await self.other.candidate_plan(TEXT))

    async def test_automatic_topic_replaced_by_other_body_during_writing(self):
        replacement = plan('next', topic='')
        async def delayed(**kwargs):
            await self.other.remember_candidate(ALT, replacement)
            await self.editorial.remember_candidate(TEXT, plan(topic=''))
            return TEXT
        self.service.llm.generate_post.side_effect = delayed
        await self.run_job()
        self.assertEqual(await self.other.candidate_plan(ALT), replacement)
        self.assertFalse(await self.other.candidate_plan(TEXT))

    async def test_manual_same_body_during_generation_is_not_overwritten(self):
        manual = dict(kind='指定文案', topic='普通投稿')
        async def delayed(**kwargs):
            await self.other.remember_candidate(TEXT, manual)
            return await self.write(**kwargs)
        self.service.llm.generate_post.side_effect = delayed
        await self.run_job()
        self.assertEqual(await self.other.candidate_plan(TEXT), manual)

    async def test_different_day_same_body_during_generation_is_not_overwritten(self):
        later = plan('next', day='2026-10-29')
        async def delayed(**kwargs):
            await self.other.remember_candidate(TEXT, later)
            return await self.write(**kwargs)
        self.service.llm.generate_post.side_effect = delayed
        await self.run_job()
        self.assertEqual(await self.other.candidate_plan(TEXT), later)

    async def test_swap_after_write_before_first_check_is_not_adopted(self):
        async def swap(**kwargs):
            text = await self.write(**kwargs)
            await self.other.remember_candidate(TEXT, plan('next'))
            return text
        self.service.llm.generate_post.side_effect = swap
        await self.run_job()
        self.assertEqual(await self.other.candidate_plan(TEXT), plan('next'))

    async def test_swap_after_render_does_not_publish_the_old_result(self):
        async def render(*args, **kwargs):
            await self.other.remember_candidate(TEXT, plan('next'))
            return 'already-rendered.png'
        self.drawer.generate_for_qzone.side_effect = render
        await self.run_job(draws=1)

    async def test_old_discard_cannot_erase_newer_same_body(self):
        async def stale(*_):
            await self.other.remember_candidate(TEXT, plan('next'))
            await self.editorial.discard_candidate(TEXT)
        self.editorial.world_cover_outfit = stale
        await self.run_job()
        self.assertEqual(await self.other.candidate_plan(TEXT), plan('next'))

    async def test_permission_cleanup_compares_the_actual_row_at_delete(self):
        def revoke(_):
            # Simulate a second writer committing while the independent permission store is read.
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('UPDATE qzone_editorial_candidates SET plan=? WHERE text_key=?',
                           (json.dumps(plan('next')), editorial.text_key(TEXT)))
            return False
        self.editorial.daily_facts.topics_valid = revoke
        await self.run_job()
        self.assertEqual(await self.other.candidate_plan(TEXT), plan('next'))

    async def test_replacement_during_good_permission_lookup_still_blocks_the_draw(self):
        def valid(_):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('UPDATE qzone_editorial_candidates SET plan=? WHERE text_key=?',
                           (json.dumps(plan('next')), editorial.text_key(TEXT)))
            return True
        async def checking(*_):
            self.editorial.daily_facts.topics_valid = valid
        self.editorial.world_cover_outfit = checking
        await self.run_job()
        self.assertEqual(await self.other.candidate_plan(TEXT), plan('next'))

    async def test_receipt_arriving_before_draw_cancels_the_pending_job(self):
        async def confirmed(*_):
            await self.other.record_published(self.receipt())
        self.editorial.world_cover_outfit = confirmed
        await self.run_job()
        self.assertTrue(await self.other.has_diary(DAY))

    async def test_receipt_arriving_after_render_prevents_duplicate_post(self):
        async def render(*args, **kwargs):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('INSERT INTO qzone_editorial_posts VALUES(?,?,?,?)',
                           ('another', 'other', json.dumps(dict(kind='当天小记')), self.now.timestamp()))
            return 'already-rendered.png'
        self.drawer.generate_for_qzone.side_effect = render
        await self.run_job(draws=1)

    async def test_confirmed_old_post_does_not_take_successors_material(self):
        async def confirmed(**kwargs):
            await kwargs['before_publish']()
            await self.other.remember_candidate(TEXT, plan('next'))
            record = self.receipt()
            await self.editorial.record_published(record)
            self.outbound.append(kwargs)
            return record
        self.service.publish_post.side_effect = confirmed
        await self.run_job('published', 1, 1)
        with closing(sqlite3.connect(self.path)) as db:
            saved = json.loads(db.execute('SELECT plan FROM qzone_editorial_posts').fetchone()[0])
        self.assertTrue(saved['diary'])
        self.assertNotIn('chat_topics', saved)
        self.assertNotIn('world_life', saved)
        self.assertTrue(await self.other.has_diary(DAY))
        self.assertEqual(await self.other.candidate_plan(TEXT), plan('next'))

    async def test_normal_post_survives_an_old_diary_check(self):
        manual = dict(kind='指定文案', topic='陶艺')
        async def replace(*_):
            await self.other.remember_candidate(TEXT, manual)
        self.editorial.world_cover_outfit = replace
        await self.run_job()
        self.assertEqual(await self.editorial.candidate_plan(TEXT), manual)
        await self.editorial.record_published(self.receipt())
        self.assertFalse(await self.editorial.has_diary(DAY))

    async def test_unrelated_dates_and_topics_do_not_cancel_or_change_attribution(self):
        yesterday = self.receipt()
        yesterday.create_time -= 86400
        await self.other.remember_candidate(TEXT, plan('next', day='2026-10-27'))
        await self.other.record_published(yesterday)
        async def other_drafts(*_):
            await self.other.remember_candidate('另一主题', plan(topic='观鸟'))
            await self.other.remember_candidate('另一天', plan(day='2026-10-29'))
            await self.other.remember_candidate('普通投稿', dict(kind='指定文案', topic='陶艺'))
        self.editorial.world_cover_outfit = other_drafts
        await self.run_job('published', 1, 1)
        self.assertEqual(await self.editorial.candidate_plan(TEXT), plan())
        self.assertEqual(self.outbound[0]['images'], ['synthetic.png'])


if __name__ == '__main__':
    unittest.main(argv=[__file__])
