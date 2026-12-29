"""Exercise the real private initiative path with a simulated model, watch API and QQ sender."""
import datetime as dt
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import test_cognition as base
from data.plugins.dafeiyu_companion.initiative_progress import ConversationProgress, claims
from data.plugins.dafeiyu_companion.spontaneous import InitiativeEngine, OWNER, SESSION
from data.plugins.dafeiyu_dialogue import action_continuity
from dafeiyu.initiative.spontaneous_store import TZ
from dafeiyu.memory.exchanges import ExchangeStore
from dafeiyu.world.recent_activity import Step


class InitiativeProgress(unittest.IsolatedAsyncioTestCase):
    initiative_fixture = base.BackgroundExecution.initiative_fixture

    async def asyncSetUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.send = AsyncMock(return_value={"message_id": 83})
        engine, self.store = await self.initiative_fixture(root, AsyncMock(side_effect=self.model), self.send)
        self.engine, self.now = engine, engine.clock()
        self.enterContext(patch("time.time", side_effect=lambda: self.now))
        self.controller = engine.semantic_controller()
        self.controller.feature = lambda name: False
        self.controller.root = root
        self.mem = self.controller.world_action_memory = action_continuity.ActionMemory(
            self.controller, ((SESSION, "scope"), 1))
        self.exchanges = ExchangeStore(root / "interaction.db", clock=lambda: self.now - 600)
        self.exchanges.record(OWNER, SESSION, "1", "去那边逛逛吧", "打算步行去青苔街。", confirmed=True)
        natural = NS(exchange_store=lambda: self.exchanges, store=NS(search=lambda **kw: []))
        self.bound = NS(state={}, binding={}, key_hash="scope")
        self.fish = NS(config={"watch_key": "fwr_fixture"}, watch_key_matches=lambda: True,
                       reply_wait_mood_binding=lambda who: self.bound if who == SESSION else None,
                       session=NS(get=MagicMock(side_effect=self.fetch)))
        engine.active = {"astrbot_plugin_fishworld": self.fish, "dafeiyu_natural_chat": natural}.get
        engine.candidates = InitiativeEngine.candidates.__get__(engine)
        engine.source_valid = InitiativeEngine.source_valid.__get__(engine)
        self.view = dict(time=self.iso(0), where=dict(kind="place", text="青苔街"),
                         crew={"lead": "不应外传#123", "members": []})
        self.draft = "爸爸，我到青苔街啦！风还挺大。"
        self.packets = []
        self.after_review = lambda: None

    def iso(self, delta):
        return dt.datetime.fromtimestamp(self.now + delta, TZ).isoformat()

    def fetch(self, *args, **kwargs):
        resp = MagicMock()
        resp.__aenter__.return_value = NS(status=200, json=AsyncMock(return_value=self.view))
        return resp

    async def model(self, **kwargs):
        packet = json.loads(kwargs["prompt"])
        self.packets.append(packet)
        if "candidates" in packet:
            source = packet["candidates"][0]
            result = dict(candidate_id=source["id"], source_quote=source["evidence"], text=self.draft,
                          reason="想说说现在的事", related_message_ids=[], activity_day=source["day"])
        else:
            self.after_review()
            result = dict(facts_supported=True, worth_sending=True, new_information=self.draft,
                          attribution=dict(subject="tinglan", owner_quote=""), comparisons=[], reason="模拟通过")
        return NS(completion_text=json.dumps(result, ensure_ascii=False))

    async def test_early_arrival_is_blocked_before_review_or_reservation(self):
        self.view["where"] = dict(kind="trip", text="去青苔街的路上", to={"name":"青苔街"}, arrive=self.iso(240))
        self.draft = "想起上次那个摊子，我到青苔街啦，你想吃什么？"
        await self.engine.tick_semantic()
        self.assertEqual(len(self.packets), 1)
        self.assertEqual(self.store.status()["last_skip_reason"], "unverified_world_progress")
        self.assertEqual(self.store.status()["attempts_today"], 0)
        self.send.assert_not_awaited()

    async def test_confirmed_arrival_keeps_voice_and_rechecks_after_review(self):
        await self.engine.tick_semantic()
        self.assertEqual(self.fish.session.get.call_count, 2)
        self.assertEqual(self.packets[0]["timing"]["world"], self.packets[1]["materials"]["world"])
        self.assertEqual(self.packets[1]["materials"]["world"]["beijing_now"], self.iso(0))
        self.assertNotIn("不应外传", json.dumps(self.packets, ensure_ascii=False))
        self.send.assert_awaited_once()
        self.assertEqual(self.send.await_args.args[1].chain[0].text, self.draft)
        check = ConversationProgress(self.engine, self.controller, SESSION, 0)
        check.view = await check.read()
        source, = self.engine.conversation_candidates()
        other = "我到海港码头了。"
        self.assertFalse(check.supports(source, other, list(claims(other)), []))
        self.bound = None
        self.assertFalse(check.supports(source, self.draft, list(claims(self.draft)), []))

    async def test_changed_destination_after_approval_cancels_draft(self):
        self.after_review = lambda: self.view.update(where=dict(kind="place", text="市图书馆"))
        await self.engine.tick_semantic()
        self.assertEqual(self.store.status()["last_skip_reason"], "world_progress_changed")
        self.assertEqual(self.store.status()["attempts_today"], 0)
        self.send.assert_not_awaited()

    async def test_meal_receipt_and_more_recent_conversation(self):
        view = ConversationProgress(self.engine, self.controller, SESSION, 0)
        source, = self.engine.conversation_candidates()
        body = "爸爸，水饺吃完啦，连汤都喝光了。"
        def supported(recent=()):
            return view.supports(source, body, list(claims(body)), recent)
        self.assertTrue(list(claims(body)))
        self.view["doing"] = dict(name="吃鲅鱼水饺", until=self.iso(850))
        view.view = await view.read()
        self.assertFalse(supported())
        self.view.pop("doing")
        view.view = await view.read()
        self.assertFalse(supported())
        self.mem.recent_meal.step = Step("dumpling", "吃鲅鱼水饺", "青苔街", self.now-1900, self.now-100, self.now-100)
        self.assertTrue(supported())
        self.assertFalse(supported([dict(recorded_at=self.now-50)]))
        body = "海鲜焖饭刚吃完。"
        self.assertFalse(supported())
        body = "我还在吃水饺呢。"
        self.assertFalse(supported())

    async def test_room_failure_supersedes_even_the_latest_chat(self):
        self.draft = "这就去找人问民宿价钱，问到了跟你说。"
        event = base.fixture.event("住宿", OWNER)
        event.set_extra(action_continuity.KEY, dict(memory=self.mem))
        with patch.object(action_continuity, "still_bound", return_value=True):
            action_continuity.observe(self.controller, event, NS(name="world_do", mcp_server_name="fish-world"),
                                      "[E_RULE] 海景单间今晚都住满了", {"id":"stay-single"})
        await self.engine.tick_semantic()
        self.assertEqual(self.packets[0]["timing"]["world"]["last_action"]["kind"], "room_full")
        self.assertEqual(self.store.status()["last_skip_reason"], "unverified_world_progress")
        self.send.assert_not_awaited()
        check = ConversationProgress(self.engine, self.controller, SESSION, 0)
        check.view = await check.read()
        source, = self.engine.conversation_candidates()
        draft = "下午三点那班船之前还得退房呢。"
        self.assertFalse(check.supports(source, draft, list(claims(draft)), []))

    async def test_watch_unavailable_does_not_silence_normal_chat(self):
        self.fish.session.get.side_effect = TimeoutError()
        self.draft = "我在想那个笑话，越想越好笑。"
        self.assertFalse(list(claims("你吃完了吗？等我到了再聊。昨天我到青苔街啦。")))
        check = ConversationProgress(self.engine, self.controller, SESSION, 0)
        check.view = await check.read()
        source, = self.engine.conversation_candidates()
        arrival = "爸爸我到海边渔村啦。"
        self.assertFalse(check.supports(source, arrival, list(claims(arrival)), []))
        await self.engine.tick_semantic()
        self.assertIsNone(self.packets[0]["timing"]["world"]["current"])
        self.send.assert_awaited_once()


if __name__ == "__main__":
    unittest.main(argv=["initiative_progress"])
