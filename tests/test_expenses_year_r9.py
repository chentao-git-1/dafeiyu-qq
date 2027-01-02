"""Synthetic FishWorld debit acknowledgements at the Beijing year boundary."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from dafeiyu.world import expenses, receipts


OLD = datetime.fromisoformat("2026-12-31T23:59:52+08:00").timestamp()
NOW = datetime.fromisoformat("2027-01-01T00:02:03+08:00").timestamp()
ARGS = {"id": "buy-bait"}
BUY = "买了 1 盒鱼饵，花了 15 贝，还剩 100 贝。"
ACK = "你" + BUY + "\n—— 现在 23:59 · 在渔具店"


class ExpenseYear(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.path = Path(folder) / "synthetic.db"
        self.enterContext(patch.object(receipts, "binding_scope", return_value=("fixture", "scope")))
        extras = {}
        self.event = NS(get_extra=extras.get, set_extra=extras.__setitem__, message_obj=NS(message_id="fixture"))

    def feed(self, tool, args, text, now=NOW, failed=False):
        # Reopen between deliveries to exercise the actual journal, not just its memory cache.
        native = NS(name=tool, mcp_server_name="fish-world")
        receipts.WorldReceipts(self.path).observe(None, self.event, native, args, text, failed, now)

    def charges(self):
        ledger = receipts.WorldReceipts(self.path)
        return [(r["at"], r["amount"]) for day in ("2026-12-31", "2027-01-01")
                for r in ledger.expense_day(None, self.event, day, NOW)]

    def test_late_ack_and_repeat_keep_original_minute(self):
        self.feed("world_do", ARGS, ACK, OLD)
        self.feed("world_do", ARGS, ACK)
        self.feed("world_history", {"date": "2026-12-31"}, "23:59 " + BUY)
        self.assertEqual(self.charges(), [("2026-12-31T23:59", 15)])

    def test_history_returning_after_midnight_cannot_book_a_future_debit(self):
        self.feed("world_do", ARGS, ACK, OLD)
        for _ in range(2):
            self.feed("world_history", {}, "23:58 到达：渔具店\n23:59 " + BUY + "\n00:01 进了泳馆，付了 8 贝")
        self.assertEqual(self.charges(), [("2026-12-31T23:59", 15), ("2027-01-01T00:01", 8)])

    def test_conflicting_history_header_is_not_today(self):
        for header in ("2026-12-31的记录", "日期2026-12-31", "昨天的记录"):
            with self.subTest(header=header):
                self.assertFalse(expenses.read("world_history", {}, header + "\n00:01 " + BUY, NOW))
        self.feed("world_history", {}, "2027-01-01的记录\n00:01 " + BUY)
        self.assertEqual(self.charges(), [("2027-01-01T00:01", 15)])

    def test_disputed_amount_never_becomes_paid(self):
        for status in ("扣款结果未确认", "支付失败，未扣款", "交易已回滚", "实际未支付", "结果尚未确认", "支付未完成"):
            with self.subTest(status=status):
                line = BUY.rstrip("。") + "，" + status + "。"
                self.assertFalse(expenses.read("world_do", ARGS, "你" + line, NOW))
                self.assertFalse(expenses.read("world_history", {}, "00:01 " + line, NOW))
        self.feed("world_do", ARGS, "你" + BUY + "\n支付失败，未扣款。\n—— 现在 00:01 · 在渔具店")
        self.assertFalse(self.charges())

    def test_transport_failure_and_unknown_amount_do_not_use_wallet(self):
        self.feed("world_do", ARGS, ACK, failed=True)
        self.feed("world_do", ARGS, "你买了 1 盒鱼饵，金额未知，还剩 100 贝。")
        self.feed("world_do", ARGS, "你买了 1 盒鱼饵，花了 15 贝，付了 5 贝。")
        self.assertFalse(self.charges())

    def test_payment_status_next_to_acknowledgement(self):
        head = "好的，你买了 1 盒鱼饵，花了 15 贝。"
        foot = "\n—— 现在 00:03 · 在渔具店"
        args = {"id": "shop"}
        for status in ("未能扣款。", "支付结果：失败。", "支付失败，未扣款。", "余额不足，未扣款。", "支付结果：未确认。"):
            for sep in ("", "\n", "\n\n"):
                with self.subTest(status=status, sep=sep):
                    raw = head + sep + status + foot
                    self.feed("world_do", args, raw, NOW + 60)
                    self.assertFalse(expenses.read("world_do", args, raw, NOW + 60))
        self.assertFalse(self.charges())

    def test_unrelated_followup_does_not_dispute_payment(self):
        head = "好的，你买了 1 盒鱼饵，花了 15 贝。"
        foot = "\n—— 现在 00:03 · 在渔具店"
        for text in ("支付成功，送达时间未确认。", "\n支付结果：成功，送达时间未确认。",
                     "使用失败。", "\n使用结果：失败。", "你在读《支付失败》。", "\n> 未能扣款。",
                     "\n菜单提示：支付失败，未扣款。", "\n\n在这里能做（world_do）：\n支付失败，未扣款。",
                     "\n\n未完成事项：\n· 阅读", "\n\n未确认收货", "未能扣款时可重试。",
                     "\n支付结果：失败时可重试。", "\n\n支付失败时可重试。"):
            with self.subTest(text=text):
                rows = expenses.read("world_do", {"id": "shop"}, head + text + foot, NOW + 60)
                self.assertEqual([(r.when, r.amount) for r in rows], [("2027-01-01T00:03", 15)])

    def test_fare_quote_is_not_paid(self):
        args = {"place": "home", "by": "taxi"}
        for line in ("好的，车费 22 贝，实际扣款金额未知。", "好的，车费 22 贝，是否确认？", "好的，你可以打车，车费 22 贝。",
                     "好的。00:01 出发：打车到家。车费 22 贝，实付金额未知。", "好的。00:01 出发：打车到家。车费 22 贝，车费为预估。"):
            with self.subTest(line=line):
                self.assertFalse(expenses.read("world_go", args, line, NOW))
        self.feed("world_go", args, "好的。00:01 出发：打车到家（8 分钟），00:09 到家。车费 22 贝，还剩 72 贝。")
        self.assertEqual(self.charges(), [("2027-01-01T00:02", 22)])

    def test_equal_price_distinct_debits_and_unrelated_uncertainty_survive(self):
        raw = ACK.replace("还剩 100 贝。", "还剩 100 贝，送达时间未确认。")
        self.feed("world_do", ARGS, raw, OLD)
        self.feed("world_do", ARGS, raw.replace("100", "85"), OLD)
        self.feed("world_do", ARGS, raw.replace("100", "85"), NOW)
        self.assertEqual(self.charges(), [("2026-12-31T23:59", 15)] * 2)


if __name__ == "__main__":
    unittest.main(argv=[__file__])
