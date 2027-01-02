import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import unittest

from astrbot_plugin_fishworld.core import StateStore, fresh_state
from astrbot_plugin_fishworld.heartbeat_tasks import CHOICE, TURN, HeartbeatTasks, Receipt, proves_task, tool_receipt
from dafeiyu_dialogue.world_activity import parse_scoped


class Event:
    def __init__(self):
        self.extras = {"fishworld_wake_id": "wake"}

    def get_extra(self, name, default=None):
        return self.extras.get(name, default)

    def set_extra(self, name, value):
        self.extras[name] = value


class Plugin(HeartbeatTasks):
    def follow_scope(self, event):
        return self.store.data["binding"]["umo"], self.store.data["key_hash"]


class HeartbeatTasksTest(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.now = 1764518400
        self.fish = Plugin()
        self.fish.path = Path(root.name) / "state.json"
        state = fresh_state(self.now)
        self.binding = {"umo":"private-one"}
        state.update(binding=self.binding, key_hash="key")
        self.fish.store = SimpleNamespace(data=state)
        self.notes = self.fish._heartbeat_notes(self.binding)
        self.event = Event()

    def start(self):
        prompt, rows = self.fish.heartbeat_prompt_for(self.binding, self.now, {})
        self.fish.heartbeat_prepare(self.event, None, self.now, {}, tasks=rows)
        return prompt

    def decision(self, **choices):
        raw = {"reply":"这次先这样。","expression":"chat","focus":["self"],"learning":{},"claims":[],
               "heartbeat":choices}
        self.assertTrue(parse_scoped(self.event,json.dumps(raw)).metadata_valid)
        self.event.set_extra("dafeiyu_generation_valid",True)

    def observe(self, tool, text, **args):
        self.fish.heartbeat_observe(self.event,SimpleNamespace(name=tool,mcp_server_name="fish-world"),args,text)

    def test_authenticated_receipt_and_accepted_decision_complete_once(self):
        key = self.notes.add("P0", "买蜂蜜面包")
        self.assertIn(key, self.start())
        ack = "好的，你买了蜂蜜面包，花了 3 贝。"
        self.observe("world_do", ack, id="buy-bread")
        self.observe("world_go", "好的，你出发前往书店。", place="bookstore")
        self.decision(todo_done={"id":key,"evidence":ack}, todo_add={"priority":"P2","text":"找时间逛书店"})
        self.fish.heartbeat_finish(self.event)
        self.fish.heartbeat_finish(self.event)
        self.assertEqual([r["text"] for r in self.notes.pending()], ["找时间逛书店"])
        log = next((self.notes.directory/"activity").glob("*.md")).read_text()
        self.assertEqual(log.count("已办好"), 1)
        self.assertIn(ack, log)

    def test_wear_proof_checks_the_actual_item_and_action(self):
        for task, ack, expected in (
            ("换上厚外套", "好的，你换上了格子睡衣。", False),
            ("换上厚外套", "你换上了格子睡衣，厚外套还在衣柜里。", False),
            ("换上厚外套", "你换上了格子睡衣而不是厚外套。", False),
            ("换上厚外套", "你穿上了厚外套，2 分钟后换好。", False),
            ("换上厚外套", "你换上了薄外套。", False),
            ("把厚外套穿上", "你穿上了薄外套。", False),
            ("别忘了换上厚外套", "你穿上了厚外套。", True),
            ("把那件厚外套穿上", "你穿上了藏蓝厚外套。", True),
            ("穿上红毛衣", "你穿上了蓝毛衣。", False),
            ("穿上红毛衣", "你买了红毛衣，可以穿上了。", False),
            ("换上厚外套", "你还没有换上厚外套。", False),
            ("换上厚外套", "你换上了厚外套吗？", False),
            ("别换上厚外套", "你换上了厚外套。", False),
            ("换上厚外套再买面包", "你换上了厚外套。", False),
            ("换上厚外套", "好的，你穿上了厚外套。", True),
            ("换上厚外套", "完成：穿上厚外套", True),
            ("换上厚外套", "穿上了厚外套。", True),
            ("穿上那件厚外套", "你已经换上了藏蓝厚外套，暖和了。", True),
            ("穿上红毛衣", "已穿上红毛衣。", True),
            ("换装", "你穿上了格子睡衣。", True),
        ):
            with self.subTest(task=task, ack=ack):
                self.assertEqual(proves_task(task, ack, Receipt(ack, "done")), expected)

    def test_only_confirmed_wear_settles_once(self):
        key = self.notes.add("P1", "换上厚外套")
        self.start()
        wrong = "你换上了格子睡衣。"
        self.observe("world_update", wrong, outfit="wear-pajamas")
        self.decision(todo_done={"id":key,"evidence":wrong})
        self.fish.heartbeat_finish(self.event)
        self.assertEqual([r["id"] for r in self.notes.pending()], [key])
        self.event = Event()
        self.start()
        ack = "好的，你穿上了厚外套。"
        for _ in range(2):
            self.observe("world_update", ack, outfit="wear-coat")
        self.assertEqual(self.event.get_extra(TURN).receipts, [Receipt(ack, "done")])
        self.decision(todo_done={"id":key,"evidence":ack})
        self.fish.heartbeat_finish(self.event)
        self.fish.heartbeat_finish(self.event)
        self.assertFalse(self.notes.pending())
        log = next((self.notes.directory/"activity").glob("*.md")).read_text()
        self.assertEqual(log.count("已办好"), 1)

    def test_unconfirmed_wear_is_not_a_success(self):
        tool = SimpleNamespace(name="world_update", mcp_server_name="fish-world")
        args = {"outfit":"wear-coat"}
        for text in ("你没穿上厚外套。", "你换上了厚外套吗？", "你穿上了厚外套失败了。", "你开始换上厚外套。",
                     "你穿上了厚外套，换装失败。", "你穿上了厚外套，2 分钟后换好。"):
            receipt = tool_receipt(tool, args, text)
            self.assertTrue(receipt is None or receipt.kind == "progress", text)
        body = [{"text":"好的，你穿上了厚外套。"}]
        for flags in ({"isError":True}, {"_meta":{"dafeiyu_local_action_notice":True}}):
            self.assertIsNone(tool_receipt(tool, args, dict(content=body, **flags)))

    def test_legacy_savings_note_settles_only_on_current_own_vehicle(self):
        from datetime import datetime
        from astrbot_plugin_fishworld.core import BEIJING
        stamp = datetime.fromtimestamp(self.now, BEIJING).strftime("%m-%d 周六 %H:%M")
        self.notes.add("P1", "攒够钱再去看那辆电动车")
        other = self.notes.add("P1", "给朋友买一辆电动车")
        def rows(state):
            part = SimpleNamespace(type="text", text=state)
            result = SimpleNamespace(isError=False, content=[part])
            return self.fish.heartbeat_prompt_for(self.binding, self.now, {}, overview=result)[1]
        self.assertEqual(len(rows(stamp+" · 晴\n你在：车行\n\n报价：电动车 800 贝")), 2)
        self.assertEqual(len(rows(stamp+" · 晴\n你在：面馆\n未读：鱼友说\n电动车：停在面馆")), 2)
        self.assertEqual(len(rows("01-01 周四 03:00 · 晴\n你在：车行\n电动车：停在车行")), 2)
        self.assertEqual([r["id"] for r in rows(stamp+" · 晴\n你在：面馆\n电动车：停在面馆（电还有 98%）")], [other])
        self.assertEqual([r["id"] for r in self.notes.pending()], [other])

    def test_target_stage_and_scope_are_checked(self):
        self.assertFalse(proves_task("去图书馆见面", "已到达图书馆", Receipt("已到达图书馆","arrive")))
        self.assertFalse(proves_task("到图书馆", "已出发去图书馆", Receipt("已出发去图书馆","progress")))
        self.assertFalse(proves_task("买蜂蜜面包", "你已经吃完了蜂蜜面包", Receipt("你已经吃完了蜂蜜面包","done")))
        self.assertTrue(proves_task("到图书馆", "已到达图书馆", Receipt("已到达图书馆","arrive")))
        self.assertFalse(proves_task("到图书馆", "买了图书馆纪念品", Receipt("你买了图书馆纪念品","done")))
        self.assertTrue(proves_task("买好明早要吃的面包", "买了面包", Receipt("好的。你买了面包。","done")))
        key = self.notes.add("P1","到书店")
        self.start()
        self.observe("world_go", "已到达书店")
        self.decision(todo_done={"id":key,"evidence":"已到达书店"})
        self.fish.store.data["key_hash"] = "other"
        self.fish.heartbeat_finish(self.event)
        self.assertTrue(self.notes.pending())

    def test_invented_quote_and_unaccepted_generation_do_not_change_checkboxes(self):
        key = self.notes.add("P1","买蜂蜜面包")
        self.start()
        self.observe("world_do","[E_FUNDS] 钱不够，不能买蜂蜜面包")
        self.decision(todo_done={"id":key,"evidence":"你买了蜂蜜面包"})
        self.fish.heartbeat_finish(self.event)
        self.event = Event()
        self.start()
        self.observe("world_do","好的，你买了蜂蜜面包")
        self.event.set_extra(CHOICE, {"todo_done":{"id":key,"evidence":"买了蜂蜜面包"}})
        self.fish.heartbeat_finish(self.event)
        self.assertEqual(len(self.notes.pending()), 1)

    def test_only_a_valid_current_heartbeat_accepts_notebook_metadata(self):
        with self.assertRaises(ValueError):
            self.decision(todo_add={"priority":"P0","text":"不应录入"})

    def test_pending_inbox_file_is_private_and_survives_a_failed_save(self):
        state = StateStore(self.fish.path, self.now)
        state.data["heartbeat"] = {"inbox": [{"text": "本地测试消息"}]}
        state.save()
        if os.name != "nt":
            self.assertEqual(state.path.stat().st_mode & 0o777, 0o600)
        first = state.path.read_bytes()
        state.data["heartbeat"]["invalid"] = object()
        with self.assertRaises(TypeError):
            state.save()
        self.assertEqual(state.path.read_bytes(), first)
        self.assertEqual(list(state.path.parent.iterdir()), [state.path])


if __name__ == "__main__":
    unittest.main(argv=[__file__])
