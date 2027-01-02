"""Synthetic native meal receipts and private wording, with no transport or journal."""
from datetime import datetime
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch

from dafeiyu.world import meal_receipts, receipts


class MealReceipts(TestCase):
    def setUp(self):
        self.ledger = receipts.WorldReceipts()
        self.now = datetime(2026, 12, 1, 12, tzinfo=receipts.SHANGHAI).timestamp()
        extra = {}
        self.event = SimpleNamespace(get_extra=extra.get, set_extra=extra.__setitem__)
        self.enterContext(patch.object(receipts, "binding_scope", return_value=("fixture", "fish")))

    def signal(self, text, kind="done"):
        self.now += 1
        row = dict(kind=kind, text=text, t=int(self.now * 1000))
        self.ledger.meal_signals(None, self.event, [row], self.now)

    def act(self, command, text):
        self.now += 1
        tool = SimpleNamespace(name="world_do", mcp_server_name="fish-world")
        self.ledger.observe(None, self.event, tool, {"id": command}, text, False, self.now)

    def say(self, text):
        return self.ledger.wording(None, self.event, text, "午饭怎么样", self.now)

    def test_cooking_and_collection_are_not_eating(self):
        self.act("cook-noodles", "好的，你开始做饭，12:10 结束。")
        self.signal("做好了：面 1 份。")
        self.act("take-dish-12", "好的，你把面从冰箱取出来了。")
        self.act("take-lunch", "好的，你打包了面，8 贝，还剩 99 贝，带在身上（吃：eat-dish-13）。")
        self.assertIn("remove", [r.action for r in self.ledger.completed])
        self.assertFalse(any(r.action in meal_receipts.LABELS for r in self.ledger.completed))
        self.assertEqual(self.say("我吃完了。"), "我吃完了。")
        self.act("eat-dish-13", "好的，你开始吃面，12:15 吃完。")
        self.assertEqual(self.say("我吃完了。"), "我刚才开始吃面了。")
        self.signal("吃面，没吃完")
        self.signal("吃面：差一点就吃完了。")
        self.signal("吃面结束了", kind="chat")
        self.assertEqual(self.say("我吃完了，你呢？"), "刚才那份面没吃完，你呢？")
        self.signal("吃面：面吃完了，仍然有点饿。")
        self.assertEqual(self.say("我吃完了，还是饿。"), "我吃完了，还是饿。")
        self.assertEqual([r.action for r in self.ledger.completed if r.action in meal_receipts.LABELS],
                         ["meal_started", "meal_interrupted", "meal_finished"])

    def test_only_explicit_completion(self):
        for text in ("吃面：差一点就吃完了。", "吃面：差点吃完了", "吃面差一点就吃完了",
                     "吃面：还没吃完了", "吃面：朋友吃完了。", "吃面：吃完了吗？",
                     "吃面：要是吃完了就走", "吃面：吃饱了", "身体：吃撑了", "做饭结束了"):
            with self.subTest(text=text):
                self.assertIsNone(meal_receipts.outcome(text))
        for text in ("吃面结束了", "吃面完成了。", "吃面吃完了", "吃面：吃完了。", "吃面: 你把面吃完了！"):
            with self.subTest(text=text):
                self.assertEqual(meal_receipts.outcome(text), ("meal_finished", "面"))
        self.assertEqual(meal_receipts.outcome("吃一碗面：面吃完了，桌上溅了几点汤"),
                         ("meal_finished", "一碗面"))

    def test_keep_the_following_question_and_unrelated_words(self):
        self.signal("吃面，没吃完")
        for claim in ("我吃完了", "我刚吃好了", "刚吃完", "吃完了", "我吃完面了", "我把午饭吃完了"):
            for tail in ("。", "，你呢？", ", 你吃了吗?", "，你在做什么？", "，你午饭吃了吗？",
                         "，你今天吃什么？", "。你呢？", "，我想去散步。"):
                with self.subTest(claim=claim, tail=tail):
                    self.assertEqual(self.say(claim + tail), "刚才那份面没吃完" + tail)

    def test_leave_questions_conditions_other_people_and_body_alone(self):
        self.signal("吃面，没吃完")
        for text in ("我吃完了吗？", "我吃完了？", "你吃完了，你呢？", "我吃完了，对吗？",
                     "我吃完了，你确定吗？", "你说，吃完了。", "她吃完了。", "她点了面，吃完了。",
                     "如果我吃完了，你呢？", "我吃完了再去。", "我吃完，你再吃。", "昨天我吃完了。",
                     "“我吃完了，你呢？”", "我吃完粥了。", "我已经吃饱了。", "还饿，想再吃点。"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text), text)

    def test_unnamed_claim_uses_only_the_latest_recent_meal(self):
        self.signal("吃面，没吃完")
        self.signal("吃粥结束了")
        self.assertEqual(self.say("我吃完了，你呢？"), "我吃完了，你呢？")
        self.assertEqual(self.say("我吃完面了，你呢？"), "刚才那份面没吃完，你呢？")
        self.now += receipts.TTL + 1
        self.assertEqual(self.say("我吃完面了。"), "我吃完面了。")


if __name__ == "__main__":
    main(argv=[__file__])
