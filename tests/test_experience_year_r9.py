"""Synthetic owner experience packets at the Beijing year boundary; no transport or databases."""
from datetime import datetime
import unittest

from dafeiyu.world import experience_context as life


def stamp(value):
    return datetime.fromisoformat(value + "+08:00").timestamp()


OLD = stamp("2026-12-31T23:58:00")
NOW = stamp("2027-01-01T00:02:00")


class ExperienceYear(unittest.TestCase):
    def test_dated_history_and_board_pointer(self):
        journal = life.Experience()
        history = {"2026-12-31":"23:58 和主人下五子棋，主人连成五子，你输了",
                   "2027-01-01":"00:01 洗碗结束了"}
        journal.refresh_history(history, (item for day, body in history.items()
                                          for item in life.history_events(body, day, NOW)))
        packet = life.compose(journal, None, None, NOW, 0, {"五子棋"}, question_at=OLD-60)
        timeline = packet["经历时间线"]
        self.assertEqual(timeline, ["2026-12-31 23:58 五子棋 · 这局结束，你输了","01-01 00:01 洗碗 · 完成"])
        self.assertEqual(packet["之前发问"], "2026-12-31 23:57")
        hint = life.milestone(life.recall_kind("咱俩第一次下五子棋是哪天？"), journal, None, NOW, 0, timeline)
        self.assertEqual(hint["最早可见结果对应时间线第几条"], 1)
        self.assertIn("不代表人生第一次", hint["范围"])
        self.assertIsNone(life.milestone("board", journal, None, NOW, OLD, timeline))

    def test_ongoing_start_estimate_and_observation_are_distinct(self):
        view = dict(time="2026-12-31T15:59:50+00:00", activities=[
            dict(name="写日记",since="2026-12-31T23:55:00+08:00",until="2027-01-01T00:10:00+08:00")])
        for now, key, expected in [(OLD+110,"预计结束","2027-01-01 00:10"),
                                   (NOW-110,"开始","2026-12-31 23:55")]:
            with self.subTest(key=key):
                packet=life.compose(life.Experience(), None, view, now, 0, set())
                self.assertNotIn("经历时间线",packet)
                self.assertEqual(packet["此刻"]["正在做"][0][key],expected)
                if key=="开始":self.assertEqual(packet["此刻"]["观察时间"],"2026-12-31 23:59")

    def test_history_header_cannot_assign_another_year(self):
        for header in ("2025-12-31的记录","日期2025-12-31"):
            with self.subTest(header=header):
                self.assertFalse(list(life.history_events(header+"\n23:58 洗碗完成了","2026-12-31",NOW)))
        rows=list(life.history_events("2026-12-31的记录\n23:58 洗碗完成了","2026-12-31",NOW))
        self.assertEqual([e.at for e in rows],[OLD])

    def test_disputed_native_success_does_not_reach_the_owner_packet(self):
        for text in ("做好了：清汤面，已回滚","做好了：清汤面，只完成了一部分","做好了：清汤面，实际没有做好",
                     "写日记：未开始","写日记：你主动放弃了","洗碗：结果未确认","洗碗：中途停了"):
            with self.subTest(text=text):
                journal=life.Experience()
                journal.signals([dict(kind="done",t=int(OLD*1000),text=text)],NOW)
                self.assertNotIn("经历时间线",life.compose(journal,None,None,NOW,0,set()))

    def test_not_yet_done_is_not_a_completion(self):
        for text in ("写日记：还在写","写日记：可能今晚才有空","洗碗：只洗了一半","洗碗：进行中","洗碗：已放弃"):
            with self.subTest(text=text):
                journal=life.Experience()
                journal.signals([dict(kind="done",t=int(OLD*1000),text=text)],NOW)
                self.assertFalse(journal.visible(NOW,0))

    def test_invitation_start_and_unsuccessful_attempt_are_not_firsts(self):
        journal=life.Experience()
        journal.signals([dict(kind="done",t=int(OLD*1000),text=text)
                         for text in ("主人约你下五子棋（自由五子棋）","开始和主人下五子棋，你执黑先下")],NOW)
        self.assertIsNone(life.milestone("board",journal,None,NOW,0,journal.recent(NOW,0,set())))
        failed=dict(at=OLD,day="2026-12-31",reference=dict(observed_at=OLD),
                    payload=dict(nature="verified_fishworld_action",activity="reading",outcome="failed"))
        self.assertIsNone(life.milestone("reading",journal,[failed],NOW,0,[]))

    def test_confirmed_result_survives_unrelated_speculation(self):
        journal=life.Experience()
        journal.signals([dict(kind="done",t=int(NOW*1000),text="洗碗：碗筷都洗干净了，可能还要晾一会儿")],NOW)
        self.assertEqual(journal.recent(NOW,0,set()),["01-01 00:02 洗碗 · 完成"])

    def test_uncertain_board_result_does_not_create_shared_milestone(self):
        journal=life.Experience()
        journal.signals([dict(kind="done",t=int(OLD*1000),text="和主人下五子棋，结果未确认，你赢了")],NOW)
        timeline=journal.recent(NOW,0,{"五子棋"})
        self.assertIsNone(life.milestone("board",journal,None,NOW,0,timeline))
        self.assertFalse(timeline)

    def test_actual_receipts_and_snapshot_still_coalesce(self):
        journal=life.Experience()
        journal.snapshot("01-01 周五 00:02 · 晴\n上次看过之后：\n23:58 做好了：清汤面，面条滑软",NOW)
        journal.signals([dict(kind="done",t=int(OLD*1000),text="做好了：清汤面，面条滑软"),
                         dict(kind="done",t=int((NOW-60)*1000),text="洗碗：碗筷都洗干净了，手还是湿的")],NOW)
        self.assertEqual(journal.recent(NOW,0,set()),
                         ["2026-12-31 23:58 做清汤面 · 做好了","01-01 00:01 洗碗 · 完成"])
        self.assertEqual(journal.recent(NOW,OLD,set()),["01-01 00:01 洗碗 · 完成"])

    def test_action_estimate_is_not_a_completed_repair(self):
        journal=life.Experience()
        journal.action("fix-battery","好的，师傅预计明天换好电瓶。",False,OLD)
        self.assertFalse(journal.recent(NOW,0,set()))
        journal.action("fix-battery","好的，电瓶换好了。",False,NOW)
        self.assertEqual(journal.recent(NOW,0,set()),["01-01 00:02 上门换电瓶 · 已换好"])


if __name__ == "__main__":
    unittest.main(argv=[__file__])
