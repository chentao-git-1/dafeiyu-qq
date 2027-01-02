"""Only synthetic FishWorld records. The activity starts in December and ends in January."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from astrbot_plugin_fishworld import commitments, growth_actions, promise_progress
from dafeiyu.world import exercise_receipts as exercise
from dafeiyu.world.current_activity import ActivityView
from dafeiyu.world.observation import SHANGHAI
from dafeiyu.world.recent_activity import RecentActivity


START = datetime(2026,12,31,23,58,4,tzinfo=SHANGHAI).timestamp()
MIDNIGHT = datetime(2027,1,1,tzinfo=SHANGHAI).timestamp()
NOW = MIDNIGHT+5


def signal(text, at=MIDNIGHT):
    return {"kind":"done", "text":text, "t":int(at*1000)}


class ExerciseReceiptsYearBoundary(unittest.TestCase):
    def started(self, label):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        activity = RecentActivity(Path(folder.name)/"synthetic.db","test")
        raw = (f"好的，你开始{label}，00:00 结束。\n"
               f"—— 现在 23:58 · 在家 · 在做：{label}（00:00 结束）")
        activity.started("test-action",raw,label,START)
        self.assertEqual(activity.step.due,MIDNIGHT)
        self.assertIsNone(activity.finished(NOW))
        return activity

    def test_year_boundary_start_due_and_confirmed_finish(self):
        for label in ("做运动","拉伸","跑步","游泳"):
            activity = self.started(label)
            activity.signals([signal(label+"：你开始了",START)],NOW)
            self.assertIsNone(activity.finished(NOW))
            activity.signals([signal(label+"结束了。")],NOW)
            self.assertEqual(activity.finished(NOW).finished,MIDNIGHT)
            self.assertEqual(activity.summary(NOW)["完成时间"],"00:00")

    def test_passing_waiting_declining_and_uncertain_results(self):
        for label in ("做运动","拉伸","跑步","游泳"):
            for colon in ("：",": "):
                for body in ("只是路过","等待场地","拒绝参加","结果待确认","排队中","结束了，等待确认"):
                    with self.subTest(label=label,colon=colon,body=body):
                        text = label+colon+body
                        self.assertIsNone(exercise.outcome(text))
                        self.assertIsNone(growth_actions.activity(signal(text)))

    def test_uncertain_signal_does_not_consume_the_real_finish(self):
        for label in ("做运动","拉伸"):
            with self.subTest(label=label):
                activity = self.started(label)
                activity.signals([signal(label+"：等待场地")],NOW)
                self.assertIsNone(activity.finished(NOW))
                activity.signals([signal(label+"完成了",MIDNIGHT+2)],NOW)
                self.assertEqual(activity.finished(NOW).finished,MIDNIGHT+2)

    def test_interruption_before_midnight_survives_unconfirmed_followup(self):
        for label in ("做运动","拉伸","跑步","游泳"):
            with self.subTest(label=label):
                stopped = signal(label+"提前结束了",MIDNIGHT-20)
                rows = [stopped,signal(label+"：结果待确认")]
                self.assertEqual(growth_actions.activity(stopped),"exercise:interrupted")
                self.assertEqual(exercise.latest_result(rows,NOW,None,"家"),
                                 (stopped["t"],label,"interrupted"))

    def test_midnight_timeline_alone_does_not_turn_a_refusal_into_success(self):
        activity = self.started("拉伸")
        raw = "01-01 周五 00:00 · 晴\n你在：家\n\n上次看过之后：\n00:00  拉伸：拒绝参加。"
        view = ActivityView()
        self.assertTrue(view.snapshot(raw,NOW))
        activity.snapshot(raw,view,NOW)
        self.assertIsNone(activity.finished(NOW))
        activity.snapshot(raw.replace("拒绝参加","拉伸完了"),view,NOW)
        self.assertEqual(activity.finished(NOW).finished,MIDNIGHT)

    def test_passing_by_leaves_a_spoken_exercise_plan_open(self):
        binding = dict(umo="test:FriendMessage:77", group_id="", sender_id="77", message_type="FriendMessage",
                       session_id="77",self_id="55",platform_id="test")
        state = dict(binding=binding,key_hash="a"*64)
        self.assertTrue(commitments.create(state,1,commitments.extract("我去锻炼。"),START,{"turn":"synthetic"}))
        self.assertIsNone(promise_progress.receive(state,[signal("做运动：只是路过")],NOW))
        result = promise_progress.receive(state,[signal("做运动：做完了。")],NOW)
        self.assertIsNotNone(result)
        self.assertFalse(commitments.active(result))

    def test_known_sensory_receipts_require_the_matching_activity(self):
        for label,body in (("做运动","一身汗，感觉不错"),("拉伸","身体舒展开了")):
            self.assertEqual(exercise.outcome(label+"："+body+"。"),(label,"done"))
            self.assertIsNone(exercise.outcome(label+"：只是路过，"+body))
            self.assertIsNone(exercise.outcome(label+"："+body+"，等待确认"))
        self.assertIsNone(exercise.outcome("做运动：身体舒展开了。"))
        self.assertIsNone(exercise.outcome("拉伸：一身汗，感觉不错。"))


if __name__=="__main__":
    unittest.main(argv=[__file__])
