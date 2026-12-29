"""Exercise reply waits through real private-message hooks, SQLite and the nudge worker."""
import asyncio
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_semantic_dialogue as fixture
from data.plugins.astrbot_plugin_fishworld.core import StateStore
from data.plugins.astrbot_plugin_fishworld.main import FishWorldPlugin
from data.plugins.dafeiyu_companion.main import Companion, OWNER, TZ
from data.plugins.dafeiyu_companion.reply_nudge import ReplyNudgeEngine
from data.plugins.dafeiyu_companion.social import SocialEngine
from data.plugins.dafeiyu_companion.spontaneous import InitiativeEngine
from data.plugins.dafeiyu_social import access
from dafeiyu.initiative.spontaneous_store import InitiativeStore
from dafeiyu.memory.exchanges import ExchangeStore
from dafeiyu.runtime.outbound import OutboundStore
from dafeiyu.social.store import Store


QUESTION = "你更想先听我讲哪一本书呀？"
NUDGE = "昨天那条好像飘到对话上面去了，你有空时再来找我呀。"
def model_decision(action, **values):
    return NS(completion_text=json.dumps({"action": action, **values}, ensure_ascii=False))


SEND = model_decision("send", tone="委屈", strength=2, text=NUDGE)


class OwnerReplyNudge(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.path = root / "plugin_data/dafeiyu_companion/proactive.db"
        self.start = datetime(2026, 11, 30, 22, tzinfo=TZ).timestamp()
        self.now = self.start
        self.enterContext(patch("time.time", side_effect=lambda: self.now))
        self.sequence = 0
        self.acknowledge = True
        self.sends = []
        self.outgoing = OutboundStore(root / "plugin_data/dafeiyu_runtime/outgoing.db", clock=lambda:self.now)
        self.preferences = Store(root / "plugin_data/dafeiyu_social/preferences.db")
        self.enterContext(patch.object(access, "store", return_value=self.preferences))
        self.provider = NS(text_chat=AsyncMock(return_value=SEND))
        self.registry = {}
        self.exchanges = ExchangeStore(root / "plugin_data/dafeiyu_natural_chat/exchanges.db", clock=lambda:self.now)
        self.registry["dafeiyu_natural_chat"] = NS(activated=True, star_cls=NS(exchange_store=lambda:self.exchanges))
        self.context = NS(
            get_config=lambda origin: {"platform_settings":{"id_whitelist":[fixture.ORIGIN]}},
            get_registered_star=self.registry.get,
            get_using_provider_async=AsyncMock(return_value=self.provider),
            send_message=AsyncMock(side_effect=self.qq_send),
        )
        self.fish = FishWorldPlugin(self.context, {"enabled":True})
        self.fish.path = root / "fish-state.json"
        self.fish.store = StateStore(self.fish.path, self.now)
        self.fish.store.data.update(key_hash="private-test", binding={
            "umo":fixture.ORIGIN, "group_id":"", "message_type":"FriendMessage",
            "platform_id":"dafeiyu-qq", "sender_id":OWNER, "session_id":OWNER, "self_id":fixture.BOT,
        })
        self.registry["astrbot_plugin_fishworld"] = NS(activated=True, star_cls=self.fish)
        balance = NS(status=lambda: {"last_balance_cny":"2.0", "last_available":True, "last_checked_at":self.now})
        self.registry["astrbot_plugin_dafeiyu_balance"] = NS(activated=True, star_cls=NS(watch=balance))
        self.plugin = Companion.__new__(Companion)
        self.plugin.context = self.context
        self.plugin.path = self.path.with_name("state.json")
        self.plugin.state = {"care_disabled":[]}
        self.plugin.social_engine = SocialEngine(self.plugin, clock=lambda:self.now)
        self.plugin.lock = asyncio.Lock()
        self.reopen()

    def reopen(self):
        self.store = self.plugin.initiative = InitiativeStore(self.path, clock=lambda: self.now)
        self.plugin.initiative_engine = InitiativeEngine(self.plugin, self.store, clock=lambda:self.now)
        self.engine = ReplyNudgeEngine(self.plugin)

    async def qq_send(self, origin, chain):
        self.assertEqual(origin, fixture.ORIGIN)
        body = chain.get_plain_text()
        self.sends.append(body)
        if self.acknowledge:
            self.assertTrue(self.outgoing.record(OWNER, body, {"data":{"message_id":9000+len(self.sends)}}))
        return True

    def event(self, text, *, owner=OWNER):
        self.sequence += 1
        ev = fixture.event(text, owner)
        ev.message_obj.message_id = str(self.sequence)
        ev.message_obj.raw_message.update(message_id=self.sequence, time=int(self.now))
        return ev

    async def exchange(self, human="最近你又读了什么？", *, reply=QUESTION, confirmed=True, after_minutes=None,
                       record_exchange=False):
        event = self.event(human)
        await self.plugin.initiative_incoming(event)
        if after_minutes is not None:
            event.set_extra("dafeiyu_generation_final_text", reply)
            event.set_extra("dafeiyu_reply_expectation", True)
            event.set_extra("dafeiyu_reply_after_minutes", after_minutes)
        if confirmed:
            event.set_extra("dafeiyu_confirmed_delivery", [{"kind":"reply","text":reply,"at":self.now}])
            if record_exchange:
                self.exchanges.record(OWNER, fixture.ORIGIN, event.message_obj.message_id, human, reply, confirmed=True)
        await self.plugin.initiative_outgoing(event)
        return event

    async def test_unconfirmed_reply_is_ineligible_even_after_restart(self):
        await self.exchange(confirmed=False)
        self.now += 2 * 86400
        self.reopen()
        self.assertIsNone(self.store.reply_wait_due())

    async def test_only_genuine_owner_messages_end_a_confirmed_wait(self):
        await self.exchange()
        self.now += 30
        await self.plugin.initiative_incoming(self.event("我在。", owner=fixture.FRIEND))
        wake = self.event("【鱼的世界后台唤醒】")
        wake.set_extra("fishworld_wake_id", "internal-wake")
        await self.plugin.initiative_incoming(wake)
        self.now += 77
        self.assertIsNotNone(self.store.reply_wait_due())
        await self.plugin.initiative_incoming(self.event("我想先听第一本。"))
        self.reopen()
        self.assertIsNone(self.store.reply_wait_due())

    async def test_owner_asking_for_space_does_not_arm_another_wait(self):
        await self.exchange()
        self.now += 30
        await self.exchange("我在忙，晚点再聊。")
        self.now += 2 * 86400
        self.assertIsNone(self.store.reply_wait_due())

    async def test_model_reply_intent_applies_only_to_the_exact_delivered_text(self):
        sharing = "我把两幅画都摆在桌上了。"
        polite = "风景这么好，我们怎么舍得走呀？"
        for generated, delivered, expects_answer, should_arm in (
            (sharing, sharing, True, True),
            (polite, polite, False, False),
            (QUESTION, sharing, True, False),
            (sharing, QUESTION, False, True),
        ):
            with self.subTest(generated=generated, delivered=delivered, expects_answer=expects_answer):
                event = self.event("我回来啦。")
                await self.plugin.initiative_incoming(event)
                event.set_extra("dafeiyu_generation_final_text", generated)
                event.set_extra("dafeiyu_reply_expectation", expects_answer)
                if generated != delivered:
                    event.set_extra("dafeiyu_reply_after_minutes", 180)
                event.set_extra("dafeiyu_confirmed_delivery", [{"kind":"reply","text":delivered,"at":self.now}])
                await self.plugin.initiative_outgoing(event)
                if should_arm:
                    candidate = self.store.reply_wait_due()
                    self.assertEqual(candidate["key"], "chat:"+event.message_obj.message_id)
                    self.assertFalse(candidate["planned"])
                else:
                    self.assertIsNone(self.store.reply_wait_due())

    async def test_onebot_reply_in_the_same_second_cancels_a_subsecond_delivery(self):
        self.now += 0.25
        await self.exchange()
        self.now += 0.5
        await self.plugin.initiative_incoming(self.event("第一本吧。"))
        self.now += 3 * 86400
        self.reopen()
        await self.engine.tick()
        self.assertIsNone(self.store.reply_wait_due())
        self.provider.text_chat.assert_not_awaited()
        self.context.send_message.assert_not_awaited()

    async def test_review_keeps_the_exact_exchange_recorded_after_its_receipt(self):
        event = await self.exchange("我过一会要上车。", reply=QUESTION)
        stamp = self.now
        self.now += 1
        mid = event.message_obj.message_id
        self.exchanges.record(OWNER, fixture.ORIGIN, mid, "我过一会要上车。", QUESTION, confirmed=True)
        self.now += 1
        self.exchanges.record(OWNER, fixture.ORIGIN, "other", "后来才说的私事。", "哦。", confirmed=True)
        question, recent = self.engine.review_input("chat:"+mid, stamp)
        self.assertEqual(question, QUESTION)
        self.assertEqual([item["爸爸原话"] for item in recent], ["我过一会要上车。"])

    async def test_unstructured_question_plans_only_then_sends_once_across_restarts(self):
        question = "还有五分钟关检票口，要我订刚才那一班车吗？"
        self.now -= 90
        self.exchanges.record(OWNER, fixture.ORIGIN, "earlier", "下车后我要开会，手机会收起来。", "记得带车票。", confirmed=True)
        self.exchanges.record("90001234", "dafeiyu-qq:FriendMessage:90001234", "elsewhere", "旁人的计划", "好。")
        self.now += 90
        await self.exchange("我现在就在站台。", reply=question, record_exchange=True)
        self.provider.text_chat.side_effect = [model_decision("wait", minutes=2), SEND]
        await self.engine.tick()
        self.context.send_message.assert_not_awaited()
        initial = json.loads(self.provider.text_chat.await_args.kwargs["prompt"])
        self.assertTrue(initial["首次规划"])
        self.assertEqual(initial["已等待分钟"], 0)
        self.assertEqual(initial["上次实际发出的问题"], question)
        self.assertEqual([item["爸爸原话"] for item in initial["发问前爸爸在同一私聊的原话"]],
                         ["下车后我要开会，手机会收起来。", "我现在就在站台。"])
        self.reopen()
        self.now += 119
        await self.engine.tick()
        self.assertEqual(self.provider.text_chat.await_count, 1)
        self.now += 1
        with patch.object(self.fish, "record_reply_wait_mood", wraps=self.fish.record_reply_wait_mood) as mood:
            await asyncio.gather(self.engine.tick(), self.engine.tick())
            mood.assert_awaited_once()
            self.assertEqual(mood.await_args.args[2:], (self.start, "委屈"))
        self.reopen()
        self.now += 8 * 86400
        await self.engine.tick()
        self.assertEqual(self.sends, [NUDGE])
        self.assertEqual(self.provider.text_chat.await_count, 2)
        review = json.loads(self.provider.text_chat.await_args.kwargs["prompt"])
        self.assertFalse(review["首次规划"])
        self.assertEqual(review["已等待分钟"], 2)
        self.assertEqual(self.fish.store.data["self_mood"]["tone"], "委屈")
        persisted = StateStore(self.fish.path, self.now)
        self.assertEqual(persisted.data["self_mood"], self.fish.store.data["self_mood"])

    async def test_casual_question_can_wait_days_then_wait_again_and_drop(self):
        event = await self.exchange(record_exchange=True)
        self.provider.text_chat.side_effect = [
            model_decision("wait", minutes=3 * 24 * 60),
            model_decision("wait", minutes=145),
            model_decision("drop"),
        ]
        await self.engine.tick()
        self.assertEqual(json.loads(self.provider.text_chat.await_args.kwargs["prompt"])["上次实际发出的问题"], QUESTION)
        self.reopen()
        self.now += 3 * 86400 - 1
        await self.engine.tick()
        self.assertEqual(self.provider.text_chat.await_count, 1)
        self.now += 1
        await self.engine.tick()
        self.reopen()
        self.now += 145 * 60 - 1
        await self.engine.tick()
        self.assertEqual(self.provider.text_chat.await_count, 2)
        self.now += 1
        await self.engine.tick()
        self.assertEqual(self.provider.text_chat.await_count, 3)
        await self.plugin.initiative_outgoing(event)
        self.reopen()
        self.now += 9 * 86400
        await self.engine.tick()
        self.assertIsNone(self.store.reply_wait_due())
        self.context.send_message.assert_not_awaited()
        self.assertFalse(self.fish.store.data.get("self_mood"))

    async def test_structured_owner_replies_keep_their_distinct_model_selected_times(self):
        for human, reply, minutes in (
            ("我现在在站台，车快开了。", "我帮你订这一班吗？", 1),
            ("我假期才开始看。", "看完以后最喜欢哪一章？", 7 * 24 * 60),
        ):
            with self.subTest(minutes=minutes):
                self.provider.text_chat.reset_mock()
                await self.exchange(human, reply=reply, after_minutes=minutes)
                self.reopen()
                self.now += minutes * 60 - 1
                await self.engine.tick()
                self.provider.text_chat.assert_not_awaited()
                self.now += 1
                self.provider.text_chat.return_value = model_decision("drop")
                await self.engine.tick()
                self.provider.text_chat.assert_awaited_once()
                prompt = json.loads(self.provider.text_chat.await_args.kwargs["prompt"])
                self.assertFalse(prompt["首次规划"])
                self.assertEqual(prompt["已等待分钟"], minutes)
                self.assertIsNone(self.store.reply_wait_due())
                self.context.send_message.assert_not_awaited()

    async def test_model_gets_current_bound_mood_at_planning_and_again_at_review(self):
        binding = self.fish.reply_wait_mood_binding(fixture.ORIGIN)
        self.assertTrue(await self.fish.record_reply_wait_mood(fixture.ORIGIN, "earlier", self.now - 30,
                                                              "失落", binding=binding, strength=2))
        before = self.fish.reply_wait_mood_view(fixture.ORIGIN)
        await self.exchange()
        self.provider.text_chat.return_value = model_decision("wait", minutes=21)
        await self.engine.tick()
        initial = json.loads(self.provider.text_chat.await_args.kwargs["prompt"])
        self.assertEqual(initial["当前心情"], before)
        self.assertNotIn("上次实际发出的问题", initial)
        self.now += 21 * 60
        self.assertTrue(await self.fish.record_reply_wait_mood(fixture.ORIGIN, "this-morning", self.now-1,
                                                              "期待", binding=binding, strength=8))
        current = self.fish.reply_wait_mood_view(fixture.ORIGIN)
        self.assertNotEqual(before, current)
        self.provider.text_chat.return_value = model_decision("drop")
        await self.engine.tick()
        self.assertEqual(json.loads(self.provider.text_chat.await_args.kwargs["prompt"])["当前心情"], current)
        self.context.send_message.assert_not_awaited()

    async def test_send_at_initial_planning_stays_unsent_and_retry_still_plans_only(self):
        await self.exchange()
        self.provider.text_chat.side_effect = [SEND, model_decision("wait", minutes=13), SEND]
        await self.engine.tick()
        self.context.send_message.assert_not_awaited()
        self.assertFalse(self.fish.store.data.get("self_mood"))
        self.assertFalse(self.fish.store.data.get("mood_journal"))
        self.reopen()
        self.now += 1
        await self.engine.tick()
        self.assertEqual(self.provider.text_chat.await_count, 1)
        self.now += 3600
        await self.engine.tick()
        self.assertTrue(json.loads(self.provider.text_chat.await_args.kwargs["prompt"])["首次规划"])
        self.assertEqual(self.provider.text_chat.await_count, 2)
        self.context.send_message.assert_not_awaited()
        self.assertFalse(self.fish.store.data.get("self_mood"))
        self.now += 13 * 60 - 1
        await self.engine.tick()
        self.assertEqual(self.provider.text_chat.await_count, 2)
        self.now += 1
        await self.engine.tick()
        self.assertEqual(self.sends, [NUDGE])
        self.assertFalse(json.loads(self.provider.text_chat.await_args.kwargs["prompt"])["首次规划"])

    async def test_first_planning_can_drop_the_candidate_without_a_second_decision(self):
        event = await self.exchange()
        self.provider.text_chat.return_value = model_decision("drop")
        await self.engine.tick()
        await self.plugin.initiative_outgoing(event)
        self.reopen()
        self.now += 86400
        await self.engine.tick()
        self.provider.text_chat.assert_awaited_once()
        self.context.send_message.assert_not_awaited()

    async def test_reply_received_during_generation_cancels_before_transport(self):
        await self.exchange()
        self.provider.text_chat.return_value = model_decision("wait", minutes=7)
        await self.engine.tick()
        self.now += 7 * 60
        entered = asyncio.Event()
        release = asyncio.Event()

        async def generate(**kwargs):
            entered.set()
            await release.wait()
            return SEND

        self.provider.text_chat.side_effect = generate
        tick = asyncio.create_task(self.engine.tick())
        try:
            await asyncio.wait_for(entered.wait(), 3)
            await self.plugin.initiative_incoming(self.event("回来啦，我选第一本。"))
        finally:
            release.set()
            await tick
        self.reopen()
        await self.engine.tick()
        self.context.send_message.assert_not_awaited()
        self.assertFalse(self.fish.store.data.get("self_mood"))

    async def test_quiet_period_defers_a_scheduled_review_then_allows_it(self):
        self.preferences.set_profile(OWNER, {"quiet_start":22*60+6, "quiet_end":23*60})
        await self.exchange()
        self.provider.text_chat.side_effect = [model_decision("wait", minutes=8), SEND]
        await self.engine.tick()
        self.now += 8 * 60
        await self.engine.tick()
        self.assertEqual(self.provider.text_chat.await_count, 1)
        self.context.send_message.assert_not_awaited()
        self.now += 60 * 60
        self.reopen()
        await self.engine.tick()
        self.assertEqual(self.sends, [NUDGE])

    async def test_forgotten_question_is_discarded_before_delivery(self):
        event = await self.exchange(record_exchange=True)
        mid = event.message_obj.message_id
        self.exchanges.record(fixture.FRIEND, "dafeiyu-qq:FriendMessage:"+fixture.FRIEND,
                              mid, "私事", "这是别人的问题吗？")
        self.provider.text_chat.return_value = model_decision("wait", minutes=27)
        await self.engine.tick()
        self.now += 27 * 60

        async def generate(**kwargs):
            self.exchanges.forget(OWNER, fixture.ORIGIN, latest=True)
            return SEND

        self.provider.text_chat.side_effect = generate
        await self.engine.tick()
        self.assertEqual(self.provider.text_chat.await_count, 2)
        details = json.loads(self.provider.text_chat.await_args.kwargs["prompt"])
        self.assertEqual(details["上次实际发出的问题"], QUESTION)
        self.assertEqual(self.engine.previous_question("chat:"+mid), "")
        self.reopen()
        self.now += 86400
        await self.engine.tick()
        self.assertIsNone(self.store.reply_wait_due())
        self.assertEqual(self.provider.text_chat.await_count, 2)
        self.context.send_message.assert_not_awaited()
        self.assertFalse(self.fish.store.data.get("self_mood"))

    async def test_structured_invitation_can_recall_the_full_delivered_statement(self):
        statement = "我把这两幅画都发过来了。更想知道你第一眼留意到的是哪幅。"
        await self.exchange(reply=statement, after_minutes=11, record_exchange=True)
        self.now += 11 * 60
        self.provider.text_chat.return_value = model_decision("drop")
        await self.engine.tick()
        prompt = json.loads(self.provider.text_chat.await_args.kwargs["prompt"])
        self.assertFalse(prompt["首次规划"])
        self.assertEqual(prompt["上次实际发出的问题"], statement)

    async def test_qq_receipt_reference_is_scoped_and_a_forgotten_receipt_stops_delivery(self):
        mid = "8523"
        body = "我还想听听你对那部电影的看法。"
        other = "这个是另一个联系人想选的礼物。"
        self.assertTrue(self.outgoing.record(OWNER, body, {"message_id":mid}))
        self.assertTrue(self.outgoing.record(fixture.FRIEND, other, {"message_id":mid}))
        key = "qq:"+mid
        self.assertTrue(self.store.arm_reply_wait(key, self.now, self.store.epoch()))
        self.provider.text_chat.return_value = model_decision("wait", minutes=4)
        await self.engine.tick()
        initial = json.loads(self.provider.text_chat.await_args.kwargs["prompt"])
        self.assertEqual(initial["上次实际发出的问题"], body)
        self.now += 4 * 60

        async def forget_then_respond(**kwargs):
            self.outgoing.forget(OWNER, query=body)
            return SEND

        self.provider.text_chat.side_effect = forget_then_respond
        await self.engine.tick()
        self.assertEqual(self.provider.text_chat.await_count, 2)
        self.assertEqual(self.engine.previous_question(key, self.start), "")
        self.assertEqual(self.engine.previous_question("world:"+mid, self.start), "")
        self.reopen()
        self.now += 86400
        await self.engine.tick()
        self.assertIsNone(self.store.reply_wait_due())
        self.assertEqual(self.provider.text_chat.await_count, 2)
        self.context.send_message.assert_not_awaited()

    async def test_failed_mood_write_never_repeats_an_acknowledged_message(self):
        await self.exchange(after_minutes=1)
        self.now += 60
        with patch.object(self.fish, "record_reply_wait_mood", AsyncMock(side_effect=OSError)) as mood:
            await self.engine.tick()
            mood.assert_awaited_once()
        self.reopen()
        self.now += 3600
        await self.engine.tick()
        self.assertEqual(self.sends, [NUDGE])
        self.assertIsNone(self.store.reply_wait_due())

    async def test_identical_earlier_message_is_not_the_current_nudge_receipt(self):
        await self.exchange()
        self.provider.text_chat.side_effect = [model_decision("wait", minutes=9), SEND]
        await self.engine.tick()
        self.now += 9 * 60
        self.assertTrue(self.outgoing.record(OWNER, NUDGE, {"data":{"message_id":7777}}))
        await self.engine.tick()
        self.reopen()
        await self.engine.tick()
        self.assertEqual(self.sends,[NUDGE])
        self.assertEqual(self.fish.store.data["self_mood"]["tone"], "委屈")
        self.assertIsNone(self.store.reply_wait_due())

    async def test_transport_without_a_new_receipt_never_retries_or_changes_mood(self):
        await self.exchange()
        self.provider.text_chat.side_effect = [model_decision("wait", minutes=9), SEND]
        await self.engine.tick()
        self.now += 9 * 60
        self.acknowledge = False
        # A matching old receipt cannot acknowledge the new transport attempt.
        with patch.object(self.plugin.initiative_engine, "question_receipt", AsyncMock(return_value="7777")):
            await self.engine.tick()
        self.reopen()
        self.now += 24 * 3600
        await self.engine.tick()
        self.assertEqual(self.sends, [NUDGE])
        self.assertFalse(self.fish.store.data.get("self_mood"))
        self.assertFalse(self.fish.store.data.get("mood_journal"))


if __name__ == "__main__":
    unittest.main(argv=[__file__])
