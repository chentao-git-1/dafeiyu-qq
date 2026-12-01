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
HALF_DAY = 12 * 3600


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
        self.provider = NS(text_chat=AsyncMock(return_value=NS(completion_text=json.dumps(
            {"tone":"委屈","text":NUDGE}, ensure_ascii=False))))
        self.registry = {}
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

    async def exchange(self, human="最近你又读了什么？", *, reply=QUESTION, confirmed=True):
        event = self.event(human)
        await self.plugin.initiative_incoming(event)
        if confirmed:
            event.set_extra("dafeiyu_confirmed_delivery", [{"kind":"reply","text":reply,"at":self.now}])
        await self.plugin.initiative_outgoing(event)
        return event

    async def test_unconfirmed_reply_is_ineligible_even_after_restart(self):
        await self.exchange(confirmed=False)
        self.now += HALF_DAY + 1
        self.reopen()
        self.assertIsNone(self.store.reply_wait_due())

    async def test_only_genuine_owner_messages_end_a_confirmed_wait(self):
        await self.exchange()
        self.now += 30
        await self.plugin.initiative_incoming(self.event("我在。", owner=fixture.FRIEND))
        wake = self.event("【鱼的世界后台唤醒】")
        wake.set_extra("fishworld_wake_id", "internal-wake")
        await self.plugin.initiative_incoming(wake)
        self.now = self.start + HALF_DAY
        self.assertIsNotNone(self.store.reply_wait_due())
        await self.plugin.initiative_incoming(self.event("我想先听第一本。"))
        self.reopen()
        self.assertIsNone(self.store.reply_wait_due())

    async def test_owner_asking_for_space_does_not_arm_another_wait(self):
        await self.exchange()
        self.now += 30
        await self.exchange("我在忙，晚点再聊。")
        self.now += HALF_DAY + 1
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
                event.set_extra("dafeiyu_confirmed_delivery", [{"kind":"reply","text":delivered,"at":self.now}])
                await self.plugin.initiative_outgoing(event)
                self.now += HALF_DAY
                if should_arm:
                    self.assertEqual(self.store.reply_wait_due()["key"], "chat:"+event.message_obj.message_id)
                else:
                    self.assertIsNone(self.store.reply_wait_due())

    async def test_onebot_reply_in_the_same_second_cancels_a_subsecond_delivery(self):
        self.now += 0.25
        await self.exchange()
        self.now += 0.5
        await self.plugin.initiative_incoming(self.event("第一本吧。"))
        self.now += HALF_DAY
        self.reopen()
        await self.engine.tick()
        self.assertIsNone(self.store.reply_wait_due())
        self.provider.text_chat.assert_not_awaited()
        self.context.send_message.assert_not_awaited()

    async def test_twelve_hour_boundary_sends_once_across_restart_and_concurrent_ticks(self):
        await self.exchange()
        self.now += HALF_DAY - 1
        await self.engine.tick()
        self.provider.text_chat.assert_not_awaited()
        self.context.send_message.assert_not_awaited()
        self.reopen()
        self.now += 1
        await asyncio.gather(self.engine.tick(), self.engine.tick())
        self.reopen()
        self.now += 2*HALF_DAY
        await self.engine.tick()
        self.assertEqual(self.sends, [NUDGE])
        prompt = json.loads(self.provider.text_chat.await_args.kwargs["prompt"])
        self.assertEqual(prompt["已等待分钟"], 720)
        self.assertNotIn("上次实际发出的问题", prompt)
        self.assertEqual(self.fish.store.data["self_mood"]["tone"], "委屈")
        persisted = StateStore(self.fish.path, self.now)
        self.assertEqual(persisted.data["self_mood"], self.fish.store.data["self_mood"])

    async def test_reply_received_during_generation_cancels_before_transport(self):
        await self.exchange()
        self.now += HALF_DAY
        entered = asyncio.Event()
        release = asyncio.Event()

        async def generate(**kwargs):
            entered.set()
            await release.wait()
            return NS(completion_text=json.dumps({"tone":"委屈","text":NUDGE}, ensure_ascii=False))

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

    async def test_quiet_period_defers_then_delivers(self):
        self.preferences.set_profile(OWNER, {"quiet_start":9*60, "quiet_end":11*60})
        await self.exchange()
        self.now += HALF_DAY  # 10:00 in Shanghai, still quiet.
        await self.engine.tick()
        self.provider.text_chat.assert_not_awaited()
        self.context.send_message.assert_not_awaited()
        self.now += 2*3600
        self.reopen()
        await self.engine.tick()
        self.assertEqual(self.sends, [NUDGE])

    async def test_forgotten_question_is_discarded_before_delivery(self):
        exchanges = ExchangeStore(self.path.parents[1] / "dafeiyu_natural_chat/exchanges.db", clock=lambda:self.now)
        natural = NS(exchange_store=lambda:exchanges)
        self.registry["dafeiyu_natural_chat"] = NS(activated=True, star_cls=natural)
        event = await self.exchange()
        mid = event.message_obj.message_id
        exchanges.record(OWNER, fixture.ORIGIN, mid, event.message_str, QUESTION)
        exchanges.record(fixture.FRIEND, "dafeiyu-qq:FriendMessage:"+fixture.FRIEND,
                         mid, "私事", "这是别人的问题吗？")
        self.now += HALF_DAY

        async def generate(**kwargs):
            exchanges.forget(OWNER, fixture.ORIGIN, latest=True)
            return NS(completion_text=json.dumps({"tone":"生气","text":NUDGE}, ensure_ascii=False))

        self.provider.text_chat.side_effect = generate
        await self.engine.tick()
        self.provider.text_chat.assert_awaited_once()
        details = json.loads(self.provider.text_chat.await_args.kwargs["prompt"])
        self.assertEqual(details["上次实际发出的问题"], QUESTION)
        self.assertEqual(self.engine.previous_question("chat:"+mid), "")
        self.context.send_message.assert_not_awaited()
        self.assertFalse(self.fish.store.data.get("self_mood"))

    async def test_transport_without_a_new_receipt_never_retries_or_changes_mood(self):
        await self.exchange()
        self.now += HALF_DAY
        # A matching message already existed in this second. It cannot acknowledge this send.
        self.assertTrue(self.outgoing.record(OWNER, NUDGE, {"data":{"message_id":7777}}))
        self.acknowledge = False
        await self.engine.tick()
        self.reopen()
        self.now += 24 * 3600
        await self.engine.tick()
        self.assertEqual(self.sends, [NUDGE])
        self.assertFalse(self.fish.store.data.get("self_mood"))
        self.assertFalse(self.fish.store.data.get("mood_journal"))


if __name__ == "__main__":
    unittest.main(argv=[__file__])
