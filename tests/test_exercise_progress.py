"""Synthetic FishWorld notifications and optional plans, entirely in memory."""
import unittest

from astrbot_plugin_fishworld import commitments as c, growth_actions as growth, promise_progress as progress


NOW = 1800000000


def event(text, **changes):
    return {"kind":"done", "text":text, "t":NOW*1000, **changes}


def plan(reply):
    binding = dict(umo="test:FriendMessage:77", group_id="", sender_id="77", message_type="FriendMessage",
                   session_id="77", self_id="55", platform_id="test")
    state = dict(binding=binding, key_hash="a"*64)
    assert c.create(state, 1, c.extract(reply), NOW-1, {"turn":"synthetic"})
    return state


def steps(data):
    return next(iter(data["plans"].values()))["steps"]


class ExerciseProgress(unittest.TestCase):
    def test_positive_native_completions(self):
        for name, finish in (("跑步","跑完了"), ("游泳","游完了"), ("拉伸","拉伸完了")):
            state = plan("我去"+name+"。")
            for suffix in ("完成了。", "结束了！", "：你"+finish, ": 已完成了"+name, "：完成了", "已完成", "：已结束"):
                item = event(name+suffix)
                self.assertEqual(growth.activity(item), "exercise", item)
                self.assertEqual(steps(progress.receive(state,[item],NOW))[0]["status"], "done", item)

    def test_uncertain_interrupted_or_negative(self):
        state = plan("我去锻炼。")
        for name in ("游泳","跑步","拉伸","做运动"):
            for suffix in ("提前结束了", "没做完就停了", "被打断了", "失败了", "：中断了", "：未完成",
                           "：没能完成", "：没有完成", "：正在进行", "：你开始了", "：取消了", "：朋友说完成了"):
                item = event(name+suffix)
                self.assertNotEqual(growth.activity(item), "exercise", item)
                self.assertIsNone(progress.receive(state,[item],NOW), item)
        self.assertEqual(growth.activity(event("跑步提前结束了")), "exercise:interrupted")
        self.assertEqual(growth.activity(event("你主动放弃了游泳")), "exercise:abandoned")

    def test_exact_sport_and_legacy_step(self):
        state = plan("我去跑步。")
        steps(state[c.KEY])[0] = dict(kind="exercise", text="我去跑步放松一下", status="open")
        for text in ("拉伸结束了", "做运动完成了", "游泳完成了", "休息结束了", "散步完成了",
                     "跑步：你游完了", "跑步：也许能行", "跑步：朋友跑完了"):
            self.assertIsNone(progress.receive(state,[event(text)],NOW), text)
        self.assertEqual(steps(progress.receive(state,[event("跑步结束了")],NOW))[0]["status"], "done")

    def test_specific_sports_do_not_substitute_for_each_other(self):
        for target in ("游泳","跑步","拉伸"):
            state = plan("我先去"+target+"。")
            for label in ("游泳","跑步","拉伸","做运动","休息"):
                data = progress.receive(state,[event(label+"完成了")],NOW)
                self.assertEqual(data is not None, target==label, (target,label))
            self.assertIsNone(progress.receive(state,[event("做运动：想起了"+target)],NOW))

    def test_distinct_steps_replay_and_rest(self):
        state = plan("我先跑步再游泳，再拉伸，再休息。")
        self.assertEqual([c.sport(s) for s in steps(state[c.KEY])], ["跑步","游泳","拉伸",None])
        for text, statuses in (("游泳结束了","open done open open"), ("休息：休息好了","open done open done"),
                               ("拉伸完成了","open done done done"), ("跑步完成了","done done done done")):
            data = progress.receive(state,[event(text)],NOW)
            self.assertEqual([s["status"] for s in steps(data)], statuses.split())
            state[c.KEY] = data
            self.assertIsNone(progress.receive(state,[event(text)],NOW))

    def test_generic_and_specific_remain_separate(self):
        state = plan("我先做运动，再去跑步。")
        self.assertEqual(len(steps(state[c.KEY])), 2)
        for name in ("做运动", "拉伸", "跑步", "游泳"):
            data = progress.receive(state,[event(name+"结束了")],NOW)
            self.assertEqual([s["status"] for s in steps(data)], ["done","open"])
        self.assertFalse(c.matches_note(c.active(state[c.KEY])[0], "做运动，再游泳"))
        self.assertTrue(c.retract(state[c.KEY],"我不去跑步了。",NOW,{"turn":"changed"}))
        self.assertEqual([s["status"] for s in steps(state[c.KEY])], ["open","skipped"])

    def test_scope_source_and_time(self):
        state = plan("我去游泳。")
        for extra in ({"from":42}, {"kind":"message"}, {"kind":"arrive"}, {"t":(NOW-2)*1000},
                      {"t":(NOW+6)*1000}, {"sender":"someone"}):
            self.assertIsNone(progress.receive(state,[event("游泳完成了",**extra)],NOW), extra)
        state["key_hash"] = "b"*64
        self.assertIsNone(progress.receive(state,[event("游泳完成了")],NOW))

    def test_existing_exercise_outcomes_and_daily_deduplication(self):
        state = plan("我去运动一下。")
        for text in ("做运动：一身汗，感觉不错。", "拉伸：身体舒展开了。"):
            self.assertEqual(growth.activity(event(text)), "exercise")
            self.assertIsNotNone(progress.receive(state,[event(text)],NOW))
        state["growth_actions"] = growth.bound_ledger(state,NOW-1)
        ledger = growth.collect(state,[event("游泳完成了"),event("跑步结束了")],NOW)
        self.assertEqual(list(ledger["days"].values()), [{"exercise":NOW*1000}])

    def test_no_plan_from_negation_or_place(self):
        for reply in ("我今天不跑步了。","我决定取消游泳。","我不去拉伸。","如果有空我会去游泳。",
                      "我先去游泳馆。","我去看跑步机。","我去看游泳比赛。","我先去游泳课。","我去试试游泳眼镜。"):
            self.assertEqual(c.extract(reply), [], reply)


if __name__ == "__main__":
    unittest.main(argv=["exercise"])
