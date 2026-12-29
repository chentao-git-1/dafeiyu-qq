"""Owner messages can continue independently of an unanswered question."""
import json
import unittest
from unittest.mock import patch

import test_spontaneous_share_frequency as fixture


class IndependentTopics(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.chat = fixture.SpontaneousShareFrequency()
        self.addCleanup(self.chat.doCleanups)
        original = self.chat.model

        async def model(**kwargs):
            response = await original(**kwargs)
            source = json.loads(kwargs['prompt']).get('materials', {}).get('initiative_source', {})
            if source.get('kind') == 'conversation':
                answer = json.loads(response.completion_text)
                answer['attribution'] = dict(subject='discussion', owner_quote='')
                response.completion_text = json.dumps(answer, ensure_ascii=False)
            return response

        self.chat.model = model
        await self.chat.asyncSetUp()
        self.chat.store.config['allow_repeated_shares_without_reply'] = True

    async def test_upgrade_with_pending_conversation_and_no_timed_share(self):
        c = self.chat
        c.store.config['allow_repeated_shares_without_reply'] = False
        c.offer('a', 'conversation', '想到你说的蓝色，忽然有点想画海。')
        await c.tick()
        c.send.assert_awaited_once()
        c.now += 31*60
        self.assertFalse(c.store.eligible())
        c.store.config['allow_repeated_shares_without_reply'] = True
        c.reopen()
        self.assertTrue(c.store.automatic_care_ready())
        self.assertTrue(c.store.status()['independent_topics'])
        with patch.object(c.plugin.social_engine.store, 'peer', return_value={'pending_since': c.now-60}):
            c.offer('b', 'conversation', '那首歌的结尾还有个小小的停顿。')
            await c.tick()
        self.assertTrue(c.decisions[-1]['timing']['sharing_again_without_reply'])
        self.assertEqual(c.send.await_count, 2)
        self.assertFalse(c.store.status()['awaiting_reply'])
        await c.tick(1800)
        self.assertEqual(c.send.await_count, 2)

    async def test_new_topics_before_and_after_one_nudge(self):
        c = self.chat
        c.offer('a', 'conversation', '你更喜欢哪种配色？', expects=True)
        await c.tick()
        wait = c.store.reply_wait_due()
        self.assertTrue(c.store.schedule_reply_review(wait['key'], 25))
        c.offer('b', 'conversation', '你上次提到的那个笑话我终于懂了。')
        await c.tick(18*60)
        self.assertEqual(c.send.await_count, 2)
        c.now += 8*60
        self.assertTrue(c.store.claim_reply_nudge(wait['key']))
        c.reopen()
        c.offer('c', 'intention', '忽然想把窗外的雨声写进小诗。')
        await c.tick(18*60)
        self.assertEqual(c.send.await_count, 3)
        self.assertFalse(c.store.claim_reply_nudge(wait['key']))

    async def test_abandoned_question_does_not_block_and_owner_pause_still_wins(self):
        c = self.chat
        c.offer('a', 'conversation', '你喜欢这首曲子吗？', expects=True)
        await c.tick()
        self.assertTrue(c.store.dismiss_reply_wait(c.store.reply_wait_due()['key']))
        c.offer('b', 'conversation', '我给那张小画取了个名字。')
        await c.tick(18*60)
        self.assertEqual(c.send.await_count, 2)
        await c.incoming('我现在忙，晚点再聊。')
        c.offer('c', 'life', '今天这片叶子的形状好像一把小伞。')
        await c.tick(61)
        self.assertEqual(c.send.await_count, 2)
        self.assertFalse(c.store.automatic_care_ready())
        await c.incoming('忙完啦')
        await c.tick(61)
        self.assertEqual(c.send.await_count, 3)


if __name__ == '__main__':
    unittest.main(argv=[__file__], verbosity=2)
