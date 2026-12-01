"""Private reminders about escorting a FishWorld companion, with no external transport."""
import unittest

from dafeiyu_dialogue import companion_scene as scene


PEER = "岚朵#9102"
OTHER = "楠枝#9103"
LABELS = {PEER, OTHER}
NOW = 1795855920
REMINDER = "你不是要送她回去吗？"
CORRECTION = "她在你旁边呢"
DRAFT = "送她回银杏里是答应过的，可我这会儿人在东操场绕圈。我先问一句她在哪，要在附近我就过去陪她走到楼下。"
VIEW = {"time": "2026-11-28T16:51:00+08:00", "kind": "place", "text": "东操场",
        "activities": [{"name": "绕着操场走几圈"}], "crew": [PEER]}


class EscortContext(unittest.TestCase):
    def test_reminder_and_its_immediate_correction(self):
        self.assertEqual(scene.related_intent(REMINDER, "", [], LABELS, NOW), "escort")
        self.assertEqual(scene.related_intent(CORRECTION, REMINDER, [], LABELS, NOW), "proximity")
        self.assertEqual(scene.related_intent("你之前不是答应过要陪岚朵回家嘛", "", [], LABELS, NOW), "escort")
        self.assertEqual(scene.related_intent("你还记得送她到楼下吗", "", [], LABELS, NOW), "escort")
        self.assertEqual(scene.subject(REMINDER, "说到岚朵", [], LABELS, NOW), PEER)
        self.assertEqual(scene.subject(CORRECTION, "你不是要送岚朵回家吗", [], LABELS, NOW), PEER)

    def test_family_quotes_and_standalone_correction_do_not_check_crew(self):
        for words, previous in [(REMINDER, "我妹妹最近走路慢"), (CORRECTION, "这是我朋友的合照"),
                                (CORRECTION, ""), ("我妈问：“你不是要送她回去吗？”", ""),
                                ("小说的台词是，你不是要送她回去吗？", ""),
                                ("你不是要送我的妹妹回家吗", ""), ("我和她现在回去", ""),
                                ("是明天你陪她回家吗？", ""), ("你和我妈去玩吧", "")]:
            with self.subTest(words=words, previous=previous):
                self.assertFalse(scene.related_intent(words, previous, [], LABELS, NOW))
        old = [{"speaker": "本人", "timestamp": NOW-750, "text": REMINDER}]
        self.assertFalse(scene.related_intent(CORRECTION, "", old, LABELS, NOW))

    def test_unique_crew_can_lookup_speech_but_is_not_a_promise(self):
        self.assertEqual(scene.single_escort_peer(REMINDER, "", [], LABELS, NOW, VIEW, "escort"), PEER)
        for previous, crew in [("刚说的是楠枝", [PEER]), ("岚朵和楠枝呢", [PEER]),
                               ("我妈在这里等人", [PEER]), ("", [PEER, OTHER]), ("", [])]:
            with self.subTest(previous=previous, crew=crew):
                self.assertFalse(scene.single_escort_peer(REMINDER, previous, [], LABELS, NOW,
                                                          dict(VIEW, crew=crew), "escort"))
        self.assertFalse(scene.single_escort_peer("你不是要送小明回去吗", "", [], LABELS, NOW, VIEW, "escort"))
        data = scene.packet(VIEW, None, "", mode="escort")
        self.assertEqual(data["当前唯一同行的鱼友"], PEER)
        self.assertNotIn("正在聊的鱼友", data)
        answer = scene.wording("escort", DRAFT, data)
        self.assertIn("岚朵", answer)
        self.assertNotIn("答应过", answer)
        self.assertNotIn("问一句她在哪", answer)
        self.assertNotIn("就在旁边", answer)

    def test_grounded_escort_reminder_keeps_intent_and_other_topics(self):
        data = scene.packet(VIEW, None, PEER, mode="escort")
        data["近期送返原话"] = {"原话":"我送你到银杏里楼下。"}
        answer = scene.wording("escort", DRAFT, data)
        self.assertIn("答应过", answer)
        self.assertIn("东操场绕圈", answer)
        self.assertIn("岚朵", answer)
        self.assertNotIn("问一句她在哪", answer)
        self.assertNotIn("要在附近", answer)
        draft = "我想先跟她商量要不要坐车。你也准备回家了吗？"
        self.assertEqual(scene.wording("escort", draft, data), draft)
        for lost in ("我还不知道她现在人在哪。", "等找到她再走。"):
            self.assertEqual(scene.wording("escort", lost, data), "岚朵正跟我同行。")
        self.assertEqual(scene.wording("escort", "你不知道她在哪也正常。", data), "你不知道她在哪也正常。")
        self.assertEqual(scene.wording("escort", "我问问楠枝在哪。", data), "我问问楠枝在哪。")

    def test_unverified_presence_does_not_turn_into_shared_activity(self):
        data = scene.packet(dict(VIEW, crew=[]), None, PEER, mode="proximity")
        self.assertNotIn("和这位鱼友正式同行", data)
        self.assertNotIn("身边", scene.wording("proximity", "岚朵现在就在我身边。", data))
        self.assertEqual(scene.wording("escort", "我先问一句她在哪。", data), "我先问一句她在哪。")


if __name__ == "__main__":
    unittest.main(argv=[__file__])
