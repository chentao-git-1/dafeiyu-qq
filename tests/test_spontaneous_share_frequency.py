"""Owner initiative through the real decision parser, SQLite and private receipt lookup."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import test_cognition as base
from data.plugins.dafeiyu_companion.main import Companion
from data.plugins.dafeiyu_companion.social import SocialEngine
from data.plugins.dafeiyu_companion.spontaneous import InitiativeEngine, OWNER, SESSION
from dafeiyu.initiative.spontaneous_store import InitiativeStore
from dafeiyu.runtime.outbound import OutboundStore
from dafeiyu.social.store import Store


class SpontaneousShareFrequency(unittest.IsolatedAsyncioTestCase):
    initiative_fixture = base.BackgroundExecution.initiative_fixture

    async def asyncSetUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.send = AsyncMock(side_effect=self.deliver)
        self.engine, self.store = await self.initiative_fixture(
            self.root, AsyncMock(side_effect=self.model), self.send)
        self.now = self.engine.clock()
        self.engine.clock = self.store.clock = lambda: self.now
        self.plugin = self.engine.plugin
        self.plugin.initiative = self.store
        self.plugin.path = self.root / 'plugin_data/dafeiyu_companion/state.json'
        self.plugin.social_engine = SocialEngine(self.plugin, self.engine.clock)
        self.plugin.owner_message = Companion.owner_message.__get__(self.plugin)
        self.plugin.context.get_config = lambda *_: {'platform_settings': {'id_whitelist': [SESSION]}}
        Store(self.root / 'plugin_data/dafeiyu_social/preferences.db')
        self.outgoing = OutboundStore(self.root / 'plugin_data/dafeiyu_runtime/outgoing.db', self.engine.clock)
        self.engine.allowed = InitiativeEngine.allowed.__get__(self.engine)
        balance = SimpleNamespace(watch=SimpleNamespace(status=lambda: dict(
            last_balance_cny='2.00', last_available=True, last_checked_at=self.now)))
        self.engine.active = lambda name: balance if name == 'astrbot_plugin_dafeiyu_balance' else None
        self.enterContext(patch('data.plugins.dafeiyu_social.access.can_notify', return_value=True))
        self.engine.candidates = self.candidates
        self.sources = []
        self.drafts = {}
        self.decisions = []
        self.record_receipt = True
        self.during_send = None

    def offer(self, key, kind, body, expects=False, minutes=17):
        self.sources.append(dict(id=key, kind=kind, day='2026-10-30', note=body, evidence=body))
        self.drafts[key] = dict(candidate_id=key, source_quote=body, text=body, reason='有具体的新想法',
                                related_message_ids=[], activity_day='2026-10-30',
                                reconsider_after_minutes=minutes, await_reply=expects)

    async def candidates(self):
        for source in self.sources:
            if not self.store.used(source['id']):
                yield source

    async def model(self, **kwargs):
        packet = json.loads(kwargs['prompt'])
        if 'candidates' in packet:
            self.decisions.append(packet)
            answer = self.drafts[packet['candidates'][0]['id']]
        else:
            answer = dict(facts_supported=True, worth_sending=True, new_information=packet['draft'],
                          comparisons=[dict(source=row['source'], relation='different_topic')
                                       for row in packet['materials']['recent_own_shares'] if row.get('body')],
                          reason='是另一件具体的事情')
        return SimpleNamespace(completion_text=json.dumps(answer, ensure_ascii=False))

    async def deliver(self, session, chain):
        self.assertEqual(session, SESSION)
        body = ''.join(part.text for part in chain.chain)
        if self.record_receipt:
            self.outgoing.record(OWNER, body, {'message_id': 10000 + self.send.await_count})
        if self.during_send:
            await self.incoming(self.during_send)
        return True

    async def incoming(self, words):
        event = base.fixture.event(words, OWNER)
        event.message_obj.message_id = 'owner-' + str(self.now)
        event.message_obj.raw_message['time'] = int(self.now)
        await Companion.initiative_incoming(self.plugin, event)

    async def tick(self, seconds=0):
        self.now += seconds
        await self.engine.tick_semantic()

    def reopen(self):
        self.store = self.plugin.initiative = self.engine.store = InitiativeStore(
            self.store.path, clock=self.engine.clock)

    async def test_a_share_considers_current_feelings_only_when_it_is_time_to_decide(self):
        from test_fishworld_followthrough import Fish
        from data.plugins.astrbot_plugin_fishworld.self_mood import apply_feelings, audience

        fish = Fish(self.root)
        fish.store.data['binding'].update(umo=SESSION, sender_id=OWNER, session_id=OWNER, self_id='7000000002')
        feeling = dict(tone='害羞', strength=7, delta=3, at=self.now, source='a'*24,
                       cause={'kind': 'event', 'text': '只在原会话可见的小事'})
        fish.store.data['self_mood'] = apply_feelings(None, 'b'*24, [feeling], self.now, audience(SESSION))
        active = self.engine.active
        self.engine.active = lambda name: fish if name == 'astrbot_plugin_fishworld' else active(name)
        self.enterContext(patch('time.time', side_effect=lambda: self.now))
        self.offer('first', 'life', '我把这朵花画在了纸角，刚好留出一片空白。')
        await self.tick()
        self.assertEqual(self.decisions[0]['self_mood'], {
            'score': 53, 'tone': '害羞', 'feelings': [{'tone': '害羞', 'strength': 7}]})
        self.assertNotIn(feeling['cause']['text'], json.dumps(self.decisions[0], ensure_ascii=False))
        self.offer('second', 'intention', '我想给下一幅小画试试海蓝色。')
        second = dict(feeling, tone='期待', strength=9, source='c'*24, at=self.now+1)
        fish.store.data['self_mood'] = apply_feelings(fish.store.data['self_mood'], 'd'*24, [second],
                                                    self.now+1, audience(SESSION))
        await self.tick(60)
        self.assertEqual(len(self.decisions), 1)
        await self.tick(16 * 60)
        self.assertEqual(self.decisions[1]['self_mood']['tone'], '期待')
        self.assertEqual(self.send.await_count, 2)

    async def test_confirmed_share_waits_for_model_time_then_allows_one_independent_share(self):
        self.offer('painting', 'life', '这幅画的白边让我想起纸上的留白。')
        await self.tick()
        self.send.assert_awaited_once()
        self.reopen()
        self.offer('old-talk', 'conversation', '上次咱们聊过这件事。')
        self.offer('check', 'care', '考试还顺利吗？', expects=True)
        self.offer('plan', 'intention', '我想把那首短诗的结尾试着念慢一点。')
        await self.tick(17 * 60 - 1)
        self.assertEqual(len(self.decisions), 1)
        self.send.assert_awaited_once()
        await self.tick(1)
        self.assertEqual([source['id'] for source in self.decisions[-1]['candidates']], ['plan'])
        self.assertTrue(self.decisions[-1]['timing']['sharing_again_without_reply'])
        self.assertEqual(self.send.await_count, 2)
        self.offer('music', 'life', '我记下了那段贝斯的节奏。')
        self.reopen()
        await self.tick(2 * 86400)
        self.assertEqual(len(self.decisions), 2)
        self.assertEqual(self.send.await_count, 2)
        self.assertTrue(self.store.status()['awaiting_reply'])

    async def assert_question_blocks_another_share(self, body, semantic_flag):
        self.offer('question', 'life', body, expects=semantic_flag)
        await self.tick()
        self.offer('new-work', 'life', '这次在草图边缘留了一小块空白。')
        self.reopen()
        await self.tick(86400)
        self.send.assert_awaited_once()
        self.assertEqual(len(self.decisions), 1)
        return self.store.reply_wait_due()

    async def test_question_cannot_grant_another_share_even_if_model_says_false(self):
        wait = await self.assert_question_blocks_another_share('这两种配色你更喜欢哪一个？', False)
        self.assertIsNone(wait)

    async def test_semantic_expectation_without_a_question_mark_waits_for_owner(self):
        wait = await self.assert_question_blocks_another_share('我很在意你看这幅画的第一眼印象。', True)
        self.assertEqual(wait['key'], 'qq:10001')

    async def test_first_confirmed_intention_can_be_followed_by_new_work(self):
        self.offer('plan', 'intention', '我想给这段短诗试一个新的停顿。', minutes=5)
        await self.tick()
        self.offer('sketch', 'life', '我在门框的草图上添了一笔阴影。')
        await self.tick(5 * 60)
        self.assertEqual(self.send.await_count, 2)
        self.assertEqual([source['id'] for source in self.decisions[-1]['candidates']], ['sketch'])

    async def test_old_identical_receipt_and_positive_transport_result_cannot_unlock_sharing(self):
        body = '我想试试把最后一笔落在纸角。'
        self.outgoing.record(OWNER, body, {'message_id': 9999})
        self.record_receipt = False
        self.offer('first', 'intention', body)
        await self.tick()
        self.offer('new', 'life', '新画里多了一层很淡的灰。')
        await self.tick(86400)
        self.send.assert_awaited_once()
        self.assertEqual(len(self.decisions), 1)

    async def test_legacy_draft_without_reply_intent_does_not_grant_an_extra_share(self):
        self.offer('first', 'life', '橘灯下的留白显得暖了一点。')
        del self.drafts['first']['await_reply']
        await self.tick()
        self.offer('new', 'intention', '我想给下一幅图试一试冷色。')
        await self.tick(86400)
        self.send.assert_awaited_once()
        self.assertEqual(len(self.decisions), 1)

    async def test_first_care_message_does_not_unlock_a_second_share(self):
        self.offer('care', 'care', '想到你之前提到的考试，愿今天一切顺利。')
        await self.tick()
        self.offer('life', 'life', '我试着用深绿画了这片树荫。')
        await self.tick(86400)
        self.send.assert_awaited_once()

    async def test_disabled_care_blocks_a_follow_on_share(self):
        self.offer('first', 'life', '我写下了窗外的几种声音。')
        await self.tick()
        self.plugin.state['care_disabled'] = [OWNER]
        self.offer('new', 'intention', '我想把这些声音编成一小段节奏。')
        await self.tick(86400)
        self.send.assert_awaited_once()
        self.assertEqual(len(self.decisions), 1)

    async def test_receive_reply_during_send_cannot_create_an_unanswered_continuation(self):
        self.during_send = '我也觉得这条线很好看。'
        self.offer('first', 'life', '画到最后我留了一条细线。')
        await self.tick()
        self.send.assert_awaited_once()
        self.assertFalse(self.store.sharing_again_without_reply())
        self.assertFalse(self.store.status()['awaiting_reply'])

    async def test_request_for_space_delays_review_then_leaves_the_decision_to_the_model(self):
        self.offer('first', 'life', '这首诗的韵脚让我笑了一下。')
        await self.tick()
        self.now += 5
        busy_at = self.now
        await self.incoming('我现在忙，晚点再聊。')
        self.offer('new', 'life', '我在新稿末尾换了一个韵脚。')
        share = self.drafts['new']
        self.drafts['new'] = dict(share, candidate_id='', text='', source_quote='', activity_day='',
                                  reason='爸爸刚说在忙，我想让他再歇一会儿。', reconsider_after_minutes=83)
        self.reopen()
        await self.tick(17 * 60 - 1)
        self.assertEqual(len(self.decisions), 1)
        self.send.assert_awaited_once()
        await self.tick(1)
        self.assertEqual(len(self.decisions), 2)
        timing = self.decisions[-1]['timing']
        self.assertEqual(timing['recent_request_for_space_at'], busy_at)
        self.assertEqual(timing['last_owner_message']['minutes_ago'], 17)
        self.assertFalse(timing['sharing_again_without_reply'])
        self.send.assert_awaited_once()
        await self.tick(5 * 60)
        self.assertEqual(len(self.decisions), 2)
        self.send.assert_awaited_once()

        await self.incoming('忙完啦，现在想听听你写的诗。')
        self.drafts['new'] = share
        await self.tick(61)
        self.assertEqual(len(self.decisions), 3)
        self.assertFalse(self.decisions[-1]['timing']['sharing_again_without_reply'])
        self.assertEqual(self.send.await_count, 2)

    async def test_follow_on_cannot_turn_a_new_source_into_a_request_for_an_answer(self):
        self.offer('first', 'life', '新画里的暖灰比我想象的柔和。')
        await self.tick()
        self.offer('second', 'intention', '你什么时候给我答复？')
        await self.tick(17 * 60)
        self.assertEqual(len(self.decisions), 2)
        self.send.assert_awaited_once()


if __name__ == '__main__':
    unittest.main(argv=[__file__])
