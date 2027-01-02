"""Synthetic dialogue → FishWorld mood writes, without services or real conversations."""
import time
import unittest
from types import SimpleNamespace as NS

import test_character_mood as char
from data.plugins.astrbot_plugin_fishworld import mood_history, self_mood as store
from data.plugins.dafeiyu_dialogue import self_mood


OK = "好的，你穿上了绿色短袖。"
UPDATE = dict(source="world_update:1", tone="满足", strength=3, delta=2)


class MoodReceipts(unittest.IsolatedAsyncioTestCase):
    begin = char.CharacterMood.begin
    finish = char.CharacterMood.finish

    def setUp(self):
        char.CharacterMood.setUp(self)
        self.plugin.root = self.fish.path.parent

    async def outfit(self, event, text=OK, *, server="fish-world", error=False, local=False, outfit="wear-green"):
        tool = NS(name="world_update", mcp_server_name=server)
        receipt = char.result(text, error)
        if local:
            receipt.meta = {"dafeiyu_local_action_notice": True}
        await self.plugin.collect_tool_evidence(event, tool, {"outfit": outfit, "request_id": "fixture-r9"}, receipt)

    async def test_offered_update_survives_review_restart_and_only_its_own_audience(self):
        event, request = await self.begin("", auto=True)
        await self.outfit(event)
        await self.outfit(event)
        context = event.get_extra(self_mood.TURN)
        key = self_mood.mark("action/world_update", "fixture-r9")
        self.assertEqual(context["receipts"], {key: "world_update:1"})
        messages = self_mood.project_receipts([dict(role="system", content="TEST_CONTRACT")], request, "TEST_CONTRACT")
        self.assertIn("world_update:1", messages[0]["content"])
        self.assertIn(OK, messages[0]["content"])
        await self.finish(event, {"feelings": [UPDATE]}, quiet=True)
        self.assertEqual(event.get_extra("dafeiyu_mood_outcome"), "updated")
        self.assertEqual(event.get_extra("dafeiyu_mood_accepted"), 1)
        await self_mood.commit(self.plugin, event)
        self.fish.store = char.StateStore(self.fish.path, time.time())
        row, journal = self.fish.store.data["self_mood"], self.fish.store.data["mood_journal"]
        self.assertTrue(store.valid_mood(row) and mood_history.valid(journal))
        [feeling] = row["feelings"]
        self.assertEqual((feeling["source"], feeling["cause"]), (key, {"kind": "world_update", "text": OK}))
        self.assertEqual(len(row["seen"]), 1)
        [point] = journal["points"]
        self.assertEqual(journal["refs"][point["refs"][0]]["cause"], feeling["cause"])
        other, _ = await self.begin("近况", session="33")
        self.assertFalse(other.get_extra(self_mood.TURN)["evidence"])
        again, _ = await self.begin("", auto=True)
        self.assertEqual(again.get_extra(self_mood.TURN)["evidence"]["mood:f1"]["data"]["excerpt"], OK)
        await self.outfit(again)
        await self.finish(again, {"feelings": [UPDATE]}, quiet=True)
        self.assertEqual(again.get_extra("dafeiyu_mood_outcome"), "duplicate")
        self.assertEqual(len(self.fish.store.data["mood_journal"]["points"]), 1)

    async def test_same_turn_with_another_real_action_keeps_both_receipts(self):
        event, _ = await self.begin("", auto=True)
        await self.outfit(event, "你换上了浅蓝针织衫，整个人暖和不少。")
        await self.plugin.collect_tool_evidence(event, NS(name="world_do", mcp_server_name="fish-world"),
                                                {"id": "frame-sketch"}, char.result("你把素描装进了画框。"))
        choices = [dict(UPDATE, source="tool:world_update", quote="换上了浅蓝针织衫"),
                   dict(UPDATE, source="world_do:1", tone="得意")]
        await self.finish(event, {"feelings": choices}, quiet=True)
        self.assertEqual(event.get_extra("dafeiyu_mood_outcome"), "updated")
        self.assertEqual(event.get_extra("dafeiyu_mood_accepted"), 2)
        self.assertEqual({f["cause"]["kind"] for f in self.fish.store.data["self_mood"]["feelings"]},
                         {"world_update", "world_do"})

    async def test_short_excerpt_keeps_its_actor_but_no_following_dialogue(self):
        event, _ = await self.begin("", auto=True)
        await self.outfit(event, OK + "小鱼在窗边等你。\n小鱼说自己有点失落。")
        await self.finish(event, {"feelings": [dict(UPDATE, quote="绿色短袖")]}, quiet=True)
        self.assertEqual(event.get_extra("dafeiyu_mood_outcome"), "updated")
        [item] = self.fish.store.data["self_mood"]["feelings"]
        self.assertEqual(item["cause"], {"kind": "world_update", "text": OK})

    async def test_unconfirmed_other_or_fabricated_receipts_cannot_write(self):
        for text, kwargs, choice in [
            (OK, {"server": "other"}, UPDATE), (OK, {"error": True}, UPDATE), (OK, {"outfit": ""}, UPDATE),
            (OK, {"local": True}, UPDATE), (OK + "\n验证码不得保存", {}, UPDATE),
            (OK, {}, dict(UPDATE, quote="你换上了红毛衣")), (OK, {}, dict(UPDATE, source="world_update:2")),
            ("好的，小鱼换上了浅蓝针织衫。", {}, UPDATE), ("好的，你穿上了绿色短袖，换装失败。", {}, UPDATE),
            ("开始换上绿色短袖，2 分钟后换好。", {}, UPDATE), ("好的，你穿上了绿色短袖吗？", {}, UPDATE),
            ("好的，你穿上了绿色短袖，换装失败。", {}, dict(UPDATE, quote="你穿上了绿色短袖")),
            ("好的，小鱼换上了浅蓝针织衫。", {}, dict(UPDATE, quote="换上了浅蓝针织衫")),
            ("好的，小鱼说「" + OK + "」", {}, dict(UPDATE, quote=OK)),
            (OK + "\n小鱼说自己有点失落。", {}, dict(UPDATE, quote="有点失落")),
            (OK + "换装失败。", {}, UPDATE), (OK + "\n更新失败，尚未生效。", {}, UPDATE),
        ]:
            with self.subTest(text=text, kwargs=kwargs, choice=choice):
                event, _ = await self.begin("", auto=True)
                await self.outfit(event, text, **kwargs)
                await self.finish(event, {"feelings": [choice]}, quiet=True)
                self.assertIn(event.get_extra("dafeiyu_mood_outcome"), ("unmatched", "rejected"))
                self.assertIsNone(self.fish.store.data["self_mood"])
        self.assertFalse(store.valid_cause({"kind": "world_unknown", "text": OK}))
        for text in ("换装失败。", "小鱼换上了外套。", OK + "换装失败。", "开始换上外套。", OK + "\n其他内容"):
            self.assertFalse(store.valid_cause({"kind": "world_update", "text": text}))

    async def test_no_choice_or_changed_scope_never_saves_an_outfit_by_itself(self):
        event, _ = await self.begin("", auto=True)
        await self.outfit(event)
        await self.finish(event, {"feelings": []}, quiet=True)
        self.assertEqual(event.get_extra("dafeiyu_mood_outcome"), "unchanged")
        event, _ = await self.begin("", auto=True)
        await self.outfit(event)
        self.fish.store.use_key("other-fixture-key", time.time())
        event.set_extra(self_mood.PROPOSAL, {"feelings": [UPDATE]})
        await self_mood.commit(self.plugin, event)
        self.assertEqual(event.get_extra("dafeiyu_mood_outcome"), "scope_changed")
        self.assertIsNone(self.fish.store.data["self_mood"])
        self.assertIsNone(self.fish.store.data["mood_journal"])

    async def test_expired_event_invalid_strength_and_withholding_are_distinct(self):
        stale = dict(id="a"*64, text="池边开花了。", received=time.time()-store.REPLAY_WINDOW-30)
        for events, choice, withheld, expected in [
            ([stale], dict(UPDATE, source="event1"), False, "rejected"),
            ([dict(stale, received=time.time()+3600)], dict(UPDATE, source="event1"), False, "rejected"),
            ([], dict(UPDATE, strength=11), False, "rejected"),
            ([], UPDATE, True, "withheld"),
        ]:
            with self.subTest(choice=choice):
                event, _ = await self.begin("", auto=True, events=events)
                await self.outfit(event)
                event.set_extra(self_mood.PROPOSAL, {"feelings": [choice]})
                await self_mood.commit(self.plugin, event, withheld=withheld)
                self.assertEqual(event.get_extra("dafeiyu_mood_outcome"), expected)
                self.assertIsNone(self.fish.store.data["self_mood"])
                self.assertIsNone(self.fish.store.data["mood_journal"])


if __name__ == "__main__":
    unittest.main(argv=[__file__])
