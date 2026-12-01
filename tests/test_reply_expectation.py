"""Boundaries for recognizing an unanswered personal question without model calls."""
import unittest

from dafeiyu_companion.reply_expectation import expects_reply, owner_needs_space


class ReplyExpectation(unittest.TestCase):
    def check(self, predicate, expected, examples):
        for text in examples:
            with self.subTest(text=text):
                self.assertEqual(predicate(text), expected)

    def test_direct_questions_invitations_and_requests(self):
        self.check(expects_reply, True, [
            "爸爸，周六要不要一起去看展", "你喜欢哪个颜色", "这次还顺利吗",
            "我们几点见", "明晚一起散步吧", "你来选吧", "看过之后，给我个答复。", "你觉得呢",
            "你更喜欢“白色”还是“蓝色”？", "她问我“几点开门”。你今晚有空吗？",
        ])

    def test_ordinary_shares_quotes_and_closings_do_not_expect_a_reply(self):
        self.check(expects_reply, False, [
            "", "今天散步看见一只鸽子。", "我记得你喜欢哪种颜色", "想不想去都行",
            "电影里的台词是“你愿意吗？”", "> 周六要不要一起去？\n我记下了",
            "朋友问我明晚有没有空。", "我问她要不要看展", "‘吃饭了吗’？", "难道不是很棒吗？", "为什么这么可爱呀？",
            "想参加吗？不急。", "今天怎么样，有空再跟我说说。", "吃饭了吗？不用专门回。",
            "今天还顺利吗？晚安啦。", "命令帮助：你想知道什么？", "/help 怎么用？",
        ])

    def test_owner_explicitly_requests_space(self):
        self.check(owner_needs_space, True, [
            "我现在有点忙", "我在开会，晚点聊", "我想休息一会儿", "我先去睡啦",
            "别催我了", "麻烦你先别打扰我", "我现在不想聊", "忘记刚才说的事吧",
            "请把这件事忘掉吧", "今天先别给我发消息。", "这两天我比较忙", "我现在没空", "能不能别催我？",
        ])

    def test_attribution_negation_and_other_peoples_needs_are_preserved(self):
        self.check(owner_needs_space, False, [
            "", "他说“我很忙，别催我”", "她说我现在有点忙", "我不是让你别催我",
            "我现在不忙，可以聊", "我忙完了", "我不想休息", "你先休息吧", "我忘了带伞",
            "别忘了我的生日", "别催他", "> 别催我\n我来啦", "今天开会吗？", "休息室的位置变了", "开会的是别人",
        ])


if __name__ == "__main__":
    unittest.main(argv=[__file__])
