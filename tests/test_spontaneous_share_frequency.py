"""Owner initiative through the real decision parser, SQLite and private receipt lookup."""
import json
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_cognition as base
from astrbot.api.event import MessageChain
from astrbot.core.message.components import Plain
from data.plugins.dafeiyu_companion.main import Companion
from data.plugins.dafeiyu_companion.social import SocialEngine
from data.plugins.dafeiyu_companion.spontaneous import InitiativeEngine, OWNER, SESSION
from data.plugins.dafeiyu_runtime import delivery
from data.plugins.dafeiyu_runtime.reliability import ReplyReliability
from dafeiyu.initiative import continuity, meal_intent
from dafeiyu.initiative.spontaneous_store import InitiativeStore
from dafeiyu.runtime.outbound import OutboundStore
from dafeiyu.runtime.qq_connection import NotSubmitted
from dafeiyu.runtime.share_receipts import capture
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
        self.reviews = []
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
            self.reviews.append(packet['materials'])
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
            self.store.path, clock=self.engine.clock, config=self.store.config)

    def bind_world(self):
        from test_fishworld_followthrough import FishWorldPlugin, StateStore

        self.enterContext(patch('time.time', side_effect=lambda: self.now))
        fish = FishWorldPlugin.__new__(FishWorldPlugin)
        fish.storage_error = False
        fish.config = {'watch_key': 'fwr_fixture'}
        fish.store = StateStore(self.root / 'fish.json', self.now)
        fish.store.data['binding'] = dict(umo=SESSION, sender_id=OWNER, session_id=OWNER,
                                          self_id='7000000002', message_type='FriendMessage',
                                          platform_id='dafeiyu-qq', group_id='')
        fish.store.use_key(fish.config['watch_key'], self.now - 86400)
        fish.store.ingest({'cursor': 'initial', 'items': []}, set(), self.now)
        active = self.engine.active
        self.engine.active = lambda name: fish if name == 'astrbot_plugin_fishworld' else active(name)
        self.engine.candidates = InitiativeEngine.candidates.__get__(self.engine)
        self.engine.source_valid = InitiativeEngine.source_valid.__get__(self.engine)
        return fish

    def world_event(self, fish, kind, text, **fields):
        row = dict(kind=kind, text=text, t=int(self.now * 1000), **fields)
        fish.store.ingest({'cursor': str(self.now), 'items': [row]}, set(), self.now)

    def draft_world_share(self, source, body):
        self.drafts[source['id']] = dict(candidate_id=source['id'], text=body, source_quote=source['note'],
                                        reason='想把这件小事告诉爸爸', related_message_ids=[], activity_day=source['day'],
                                        reconsider_after_minutes=17, await_reply=False)

    async def test_native_daily_activity_can_start_qq_without_an_incoming_message(self):
        fish = self.bind_world()
        self.world_event(fish, 'done', '洗碗：碗筷都洗干净了，手还是湿的', **{'from': '另一只鱼'})
        self.world_event(fish, 'arrive', '你出发去书店。')
        self.world_event(fish, 'done', '在门口试骑一辆新车没做完就停了')
        self.world_event(fish, 'done', '吃白米饭，没吃完')
        await self.tick()
        self.assertEqual(self.decisions, [])
        self.world_event(fish, 'done', '洗碗：碗筷都洗干净了，手还是湿的')
        first, = self.engine.world_candidates()
        self.assertEqual(len(first['also_recorded_as']),1)
        self.assertEqual(first['note'],'碗筷都洗干净了，手还是湿的')
        prior_growth=fish.growth_world_actions()['actions']
        self.assertEqual([row['activity'] for row in prior_growth],['housework'])
        self.draft_world_share(first, '碗洗完了，我宣布今天这双手可以下班了。')
        await self.tick()
        self.send.assert_awaited_once()
        self.assertIsNone(self.decisions[0]['timing']['last_owner_message'])
        self.assertEqual(self.reviews[0]['verified_world_activity'],
                         dict(note='碗筷都洗干净了，手还是湿的', occurred_at='2026-10-30T11:00+08:00'))
        self.assertIsNone(self.reviews[0]['verified_self']['verified_completed'])

        self.reopen()
        fish.store = type(fish.store)(fish.store.path, self.now)
        self.world_event(fish, 'done', '洗碗：碗筷都洗干净了，手还是湿的')
        self.assertEqual(self.engine.world_candidates(), [first])
        self.assertEqual(fish.growth_world_actions()['actions'], prior_growth)
        self.now += 120
        self.world_event(fish, 'done', '在门口试骑一辆新车结束了')
        second, = [s async for s in self.engine.candidates()]
        self.draft_world_share(second, '在门口试骑了辆新车，又想多兜一圈了。')
        await self.tick()
        self.send.assert_awaited_once()
        await self.tick(15 * 60)
        self.assertEqual(self.send.await_count, 2)
        self.assertEqual(self.reviews[-1]['recent_own_shares'][0]['body'], self.drafts[first['id']]['text'])
        self.world_event(fish, 'done', '自习结束了')
        third, = [s async for s in self.engine.candidates()]
        self.draft_world_share(third, '刚自习完，我想晃悠一会儿。')
        await self.tick(2 * 3600)
        self.assertEqual(self.send.await_count, 3)
        self.now += 86400
        self.assertEqual(self.engine.world_candidates(), [])

    async def test_two_real_completions_and_a_legacy_attempt(self):
        fish=self.bind_world()
        self.world_event(fish,'done','洗碗：碗筷都洗干净了，手还是湿的')
        first,=self.engine.world_candidates()
        legacy=first['also_recorded_as'][0]
        self.now+=120
        self.world_event(fish,'done','洗碗：碗筷都洗干净了，手还是湿的')
        second,original=self.engine.world_candidates()
        self.assertEqual(original,first)
        self.assertNotEqual(second['id'],first['id'])
        with patch.object(self.store,'used',side_effect=lambda *keys:legacy in keys):
            self.assertEqual([row async for row in self.engine.candidates()],[second])

    async def test_world_share_rechecks_binding_and_respects_quiet_or_already_shared_time(self):
        fish = self.bind_world()
        self.world_event(fish, 'done', '读《一本私密的书》结束了')
        source, = self.engine.world_candidates()
        self.assertNotIn('私密', str(source))
        self.assertEqual(fish.owner_daily_activities('dafeiyu-qq:FriendMessage:another'), [])
        for fields in ({'paused': True}, {'busy': {'id': 'wake'}}, {'heartbeat': {'status': 'sleeping'}},
                       {'world_shares': [{'stamp': self.now}]}):
            with self.subTest(fields=fields), patch.dict(fish.store.data, fields):
                self.assertFalse(await self.engine.source_valid(source))
        with patch.dict(fish.config, quiet_start='10:00', quiet_end='12:00'):
            self.assertFalse(await self.engine.source_valid(source))
        self.draft_world_share(source, '刚看完书，还有点舍不得合上。')
        review = self.engine.review

        async def rebind_after_review(*args):
            verdict = await review(*args)
            fish.config['watch_key'] = 'fwr_new_watch'
            return verdict

        self.engine.review = rebind_after_review
        await self.tick()
        self.assertEqual(len(self.reviews), 1)
        self.send.assert_not_awaited()
        self.assertFalse(self.store.used(source['id']))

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

    async def test_five_fresh_shares_in_an_hour_without_owner_replies(self):
        self.offer('painting', 'life', '这幅画的白边让我想起纸上的留白。')
        await self.tick()
        self.send.assert_awaited_once()
        self.reopen()
        self.offer('old-talk', 'conversation', '上次咱们聊过这件事。')
        self.offer('check', 'care', '考试还顺利吗？', expects=True)
        self.offer('plan', 'intention', '我想把那首短诗的结尾试着念慢一点。', minutes=3)
        await self.tick(17 * 60 - 1)
        self.assertEqual(len(self.decisions), 1)
        self.send.assert_awaited_once()
        await self.tick(1)
        self.assertEqual([source['id'] for source in self.decisions[-1]['candidates']], ['plan'])
        self.assertTrue(self.decisions[-1]['timing']['sharing_again_without_reply'])
        self.assertEqual(self.send.await_count, 2)
        self.offer('music', 'life', '我记下了那段贝斯的节奏。', minutes=2)
        self.reopen()
        await self.tick(3 * 60 - 1)
        self.assertEqual(len(self.decisions), 2)
        await self.tick(1)
        self.offer('walk', 'intention', '我想去书店逛一圈。', minutes=1)
        await self.tick(2 * 60)
        self.offer('poem', 'life', '写到最后一行，我把句号换成了问号。', minutes=1)
        await self.tick(60)
        await self.tick(60)
        self.assertEqual(self.send.await_count, 5)
        self.assertEqual(len(self.decisions), 5)
        timing = self.decisions[-1]['timing']
        self.assertTrue(timing['sharing_again_without_reply'])
        self.assertIsNone(timing['last_owner_message'])
        self.assertEqual(timing['initiative_today'], 4)
        self.assertEqual(timing['minutes_since_last_initiative'], 1)
        self.assertIsNone(timing['daily_message_limit'])
        self.assertEqual(timing['initiative_min_gap_minutes'], 0)

    async def test_not_submitted_is_final_without_claiming_a_delivery_or_retrying(self):
        self.offer('sketch', 'life', '我试了两种线条，你喜欢细一些的吗？', expects=True, minutes=1)
        self.send.side_effect = NotSubmitted()
        await self.tick()
        key = 'ordinary:' + self.store.day(self.now) + ':0'
        self.assertEqual(self.store.status()['last_attempt_status'], 'failed')
        self.assertEqual(self.store.status()['last_share_delivery']['outcome'], 'failed')
        self.assertFalse(self.store.status()['unanswered_outgoing'])
        self.assertTrue(self.store.used('sketch'))
        with self.store.connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM initiative_contacts WHERE key=?', (key,)).fetchone())
        with capture(OWNER, key):
            self.outgoing.record_share(OWNER, {'message_id': 88101})
        self.reopen()
        await self.tick(240)
        self.assertEqual(self.store.status()['sent_today'], 0)
        self.assertEqual(self.store.recent_sent(), [])
        self.assertIsNone(self.store.reply_wait_due())
        self.send.assert_awaited_once()
        self.assertEqual(len(self.decisions), 1)

    async def test_unknown_is_not_an_unanswered_share_in_the_next_independent_decision(self):
        self.store.config['allow_repeated_shares_without_reply'] = True
        self.offer('sketch', 'life', '纸张的边缘卷起来了，你见过这种纸吗？', expects=True, minutes=1)
        self.send.side_effect = TimeoutError()
        await self.tick()
        self.assertEqual(self.store.status()['last_attempt_status'], 'unknown')
        self.assertEqual(self.store.status()['last_share_delivery']['outcome'], 'waiting_receipt')
        self.assertTrue(self.store.used('sketch'))
        self.reopen()
        await self.tick(240)
        self.assertIsNone(self.store.reply_wait_due())
        self.assertEqual(self.store.status()['sent_today'], 0)
        self.assertEqual(self.store.recent_sent(), [])
        self.send.assert_awaited_once()
        self.offer('song', 'life', '我给这首歌添了一段前奏。')
        self.send.side_effect = self.deliver
        await self.tick(61)
        self.assertEqual([row['id'] for row in self.decisions[-1]['candidates']], ['song'])
        self.assertEqual(self.send.await_count, 2)
        self.assertEqual(self.store.status()['sent_today'], 1)
        timing = self.decisions[-1]['timing']
        self.assertEqual(timing['initiative_today'], 0)
        self.assertIs(timing['sharing_again_without_reply'], False)
        self.assertEqual(timing['last_initiative_at'], 0)

    async def test_unknown_preserves_confirmed_time_and_cannot_revive_an_answered_share(self):
        self.store.config['allow_repeated_shares_without_reply'] = True
        self.offer('song', 'life', '我给这首歌添了一段前奏。', minutes=1)
        await self.tick()
        confirmed = self.now
        self.send.side_effect = ConnectionError()
        self.offer('sketch', 'life', '纸张的边缘卷起来了。', minutes=1)
        await self.tick(61)
        self.reopen()
        self.offer('book', 'life', '画册翻到了最后一页。', minutes=1)
        await self.tick(240)
        self.assertTrue(self.decisions[-1]['timing']['sharing_again_without_reply'])
        self.assertEqual(self.decisions[-1]['timing']['last_initiative_at'], confirmed)
        await self.incoming('听到了。')
        self.offer('story', 'life', '我想了个新的结尾。', minutes=1)
        await self.tick(240)
        self.offer('rhythm', 'life', '我学会了一种新的节奏。', minutes=1)
        await self.tick(240)
        self.assertEqual(self.send.await_count, 5)
        self.assertEqual(self.store.status()['sent_today'], 1)
        self.assertFalse(self.decisions[-1]['timing']['sharing_again_without_reply'])
        self.assertEqual(self.decisions[-1]['timing']['last_initiative_at'], confirmed)

    async def test_rejected_duplicate_id_cannot_tell_another_draft_the_text_was_shared(self):
        from data.plugins.dafeiyu_runtime.private_outbound import PrivateOutbound
        self.assertTrue(self.store.track_world_send('world:first', 'world_share', False))
        self.assertTrue(self.store.confirm_dispatch('world:first', '88102', self.now))
        with capture(OWNER, 'world:first'):
            self.outgoing.record(OWNER, '第一张草图。', {'message_id': 88102})
        bot = SimpleNamespace(call_action=AsyncMock(return_value={'message_id': 88102}))
        platform = SimpleNamespace(bot=bot, meta=lambda: SimpleNamespace(id='dafeiyu-qq'))
        self.plugin.context.get_platform = lambda *_: platform
        observer = PrivateOutbound(self.plugin.context, self.root)
        self.addCleanup(observer.close)
        observer.store = self.outgoing
        await observer.observe_bot()
        async def routed(origin, chain):
            await bot.call_action('send_private_msg', user_id=OWNER, message=chain.get_plain_text())
            return True
        self.send.side_effect = routed
        day, slot = self.store.due()
        epoch = self.store.epoch()
        body = '今天试着画了几朵蓝色的小花。'
        self.assertTrue(self.store.reserve(day, slot, 'flower', 'life', epoch))
        self.assertTrue(self.store.begin_send(day, slot, epoch, body, reply_mode='share', minutes=1))
        contact = continuity.open_draft(self.root, epoch, '主动联系', (), self.now - 1)
        other = continuity.open_draft(self.root, epoch, '城市', (), self.now - 1)
        self.addCleanup(continuity.finish_draft, contact)
        self.addCleanup(continuity.finish_draft, other)
        key = f'ordinary:{day}:{slot}'
        await self.engine.send_tracked(key, body, contact=contact)
        self.assertEqual(self.store.status()['sent_today'], 0)
        self.assertFalse(continuity.covered(other, body))
        self.assertEqual(self.store.status()['last_attempt_status'], 'unknown')
        self.assertEqual(self.store.status()['last_share_delivery']['outcome'], 'waiting_receipt')
        with capture(OWNER, key):
            self.outgoing.record_share(OWNER, {'message_id': 88103})
        self.reopen()
        await self.engine.reconcile()
        self.assertEqual(self.store.status()['sent_today'], 1)
        self.send.assert_awaited_once()

    async def world_receipt_event(self, wake, source, body):
        event = base.fixture.event('合成唤醒', OWNER)
        event.message_obj.message_id = 'fishworld_' + wake
        event.set_extra('fishworld_wake_id', wake)
        event.set_extra('fishworld_confirmed_progress', source == 'world_progress')
        event.set_extra('dafeiyu_world_share_final', True)
        event.set_extra('dafeiyu_generation_valid', True)
        event.set_extra('dafeiyu_generation_final_text', body)
        event.set_extra('dafeiyu_reply_expectation', True)
        event.set_extra(meal_intent.CHOICE, {'brand': 'mcd'})
        self.assertTrue(self.store.reserve_contact('world:' + wake))
        event.set_extra('dafeiyu_contact_store', self.store)
        event.set_extra('dafeiyu_contact_reservation', 'world:' + wake)
        await Companion.initiative_incoming(self.plugin, event)
        self.assertEqual(delivery.owner_delivery_source(event), source)
        return event

    async def test_world_duplicate_id_cannot_start_followup_or_queue_a_meal(self):
        self.enterContext(patch('time.time', side_effect=lambda: self.now))
        self.plugin.meals = SimpleNamespace(enqueue=Mock())
        self.assertTrue(self.store.track_world_send('world:first', 'world_share', False))
        self.assertTrue(self.store.confirm_dispatch('world:first', '88301', self.now))
        self.now += 60
        body = '你喜欢这张图里的蓝色吗？'
        event = await self.world_receipt_event('other', 'world_progress', body)
        epoch = self.store.epoch()
        send = AsyncMock(return_value={'message_id': 88301})
        await ReplyReliability(send).send(event, MessageChain(chain=[Plain(body)]))
        await Companion.initiative_outgoing(self.plugin, event)
        self.assertEqual(self.store.status()['sent_today'], 0)
        self.assertIsNone(self.store.reply_wait_due())
        self.plugin.meals.enqueue.assert_not_called()
        self.assertEqual(self.store.epoch(), epoch)
        send.assert_awaited_once()

    async def test_one_world_dispatch_can_still_confirm_multiple_bubbles(self):
        self.enterContext(patch('time.time', side_effect=lambda: self.now))
        self.plugin.meals = SimpleNamespace(enqueue=Mock())
        parts = ['挑了两种颜色。', '你更喜欢哪一种？']
        event = await self.world_receipt_event('bubbles', 'world_share', '\n'.join(parts))
        replies = ReplyReliability(AsyncMock(side_effect=[{'message_id': 88302}, {'message_id': 88303}]))
        for part in parts:
            await replies.send(event, MessageChain(chain=[Plain(part)]))
        await Companion.initiative_outgoing(self.plugin, event)
        self.assertEqual(self.store.status()['sent_today'], 1)
        self.assertIsNotNone(self.store.reply_wait_due())
        self.plugin.meals.enqueue.assert_called_once()

    async def test_world_share_and_progress_consume_only_correlated_confirmed_delivery(self):
        self.plugin.meals = SimpleNamespace(enqueue=Mock())
        body = '你喜欢这张图里的蓝色吗？'
        expected = 0
        self.enterContext(patch('time.time', side_effect=lambda: self.now))
        cases = product(('world_share', 'world_progress'), (True, False))
        for index, (source, refused) in enumerate(cases):
            with self.subTest(source=source, refused=refused):
                self.now += 300
                wake = 'fixture-' + str(index)
                key = 'world:' + wake
                event = await self.world_receipt_event(wake, source, body)
                epoch = self.store.epoch()
                send = AsyncMock(side_effect=NotSubmitted() if refused else ConnectionError())
                replies = ReplyReliability(send)
                chain = MessageChain(chain=[Plain(body)])
                await replies.send(event, chain)
                await Companion.initiative_outgoing(self.plugin, event)
                self.assertEqual(self.store.epoch(), epoch)
                self.assertEqual(self.store.status()['last_share_delivery'],
                                 dict(source=source, outcome='failed' if refused else 'waiting_receipt'))
                self.assertFalse(delivery.receipts(event))
                with self.store.connect() as db:
                    held = db.execute('SELECT 1 FROM initiative_contacts WHERE key=? AND delivered IS NULL',
                                      (key,)).fetchone()
                self.assertEqual(bool(held), not refused)
                self.assertEqual(self.store.status()['sent_today'], expected)
                self.assertIsNone(self.store.reply_wait_due())
                self.plugin.meals.enqueue.assert_not_called()
                self.reopen()
                event.set_extra('dafeiyu_contact_store', self.store)
                await replies.send(event, chain)
                send.assert_awaited_once()
                with capture(OWNER, key):
                    self.outgoing.record_share(OWNER, {'message_id': 88200 + index})
                await self.engine.reconcile()
                self.reopen()
                await self.engine.reconcile()
                expected += int(not refused)
                self.assertEqual(self.store.status()['sent_today'], expected)
                self.assertIsNone(self.store.reply_wait_due())
                self.plugin.meals.enqueue.assert_not_called()
                send.assert_awaited_once()

    async def test_late_tagged_receipt_survives_restart_and_never_resends(self):
        self.record_receipt = False
        body = '刚把一本画册看完了。'
        self.offer('book', 'life', body)
        await self.tick()
        self.assertEqual(self.store.status()['last_attempt_status'], 'unknown')
        self.assertEqual(self.store.recent_sent(), [])
        key = 'ordinary:' + self.store.day(self.now) + ':0'
        self.outgoing.record(OWNER, body, {'message_id': 81001})
        with capture('7000000003', key):
            self.outgoing.record('7000000003', body, {'message_id': 81002})
        self.reopen()
        await self.tick(65)
        self.assertEqual(self.store.status()['sent_today'], 0)
        with capture(OWNER, key):
            self.outgoing.record(OWNER, body, {'message_id': 81003})
        await self.tick(65)
        self.assertEqual(self.store.status()['sent_today'], 1)
        self.assertEqual(self.store.status()['last_attempt_status'], 'sent')
        self.reopen()
        await self.tick(65)
        self.assertEqual(self.store.status()['sent_today'], 1)
        self.send.assert_awaited_once()
        self.assertEqual(self.store.recent_sent()[0]['body'],body)
        await self.tick(17*60)
        self.assertTrue(self.store.sharing_again_without_reply())

    async def test_diagnostics_distinguish_no_material_decline_and_transport_failure(self):
        await self.tick()
        self.assertEqual(self.store.status()['last_skip_reason'], 'no_candidates')
        self.offer('a','life','今天把画册翻到了最后。')
        self.drafts['a'] = dict(candidate_id='',text='',source_quote='',activity_day='',related_message_ids=[], reason='想歇一会儿', reconsider_after_minutes=1)
        await self.tick(60)
        self.assertEqual(self.store.status()['last_skip_reason'], 'model_no_action')
        self.sources.clear()
        self.offer('b','life','画好的后一页颜色更淡。')
        self.send.side_effect = None
        self.send.return_value = False
        await self.tick(61)
        self.assertEqual(self.store.status()['last_attempt_status'], 'failed')
        self.assertFalse(self.store.status()['awaiting_reply'])
        self.assertEqual(self.store.status()['sent_today'], 0)
        self.send.assert_awaited_once()

    async def test_later_share_with_missing_receipt_stops_the_chain_after_restart(self):
        self.offer('sketch', 'life', '画里的树影总算画顺了。', minutes=1)
        await self.tick()
        self.record_receipt = False
        self.offer('poem', 'life', '刚写完的那行诗终于押上了韵。', minutes=1)
        await self.tick(60)
        self.record_receipt = True
        self.reopen()
        self.offer('music', 'intention', '我想试试自己弹这一小节。', minutes=1)
        await self.tick(86400)
        self.assertEqual(self.send.await_count, 2)
        self.assertEqual(len(self.decisions), 2)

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
