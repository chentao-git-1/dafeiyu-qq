"""Synthetic native receipts and anonymous peer cues. No city or QQ calls."""
from types import SimpleNamespace
import unittest

from astrbot_plugin_fishworld import commitments as plans, growth_actions as growth, kitchen, promise_progress as progress
from dafeiyu.initiative import continuity
from dafeiyu.life import personal
from dafeiyu_dialogue import peer_dialogue as peers


NOW=1800000000


def done(text,offset=1):
    return dict(kind="done",text=text,t=(NOW+offset)*1000)


def plan(text):
    state=dict(binding=dict(umo="test:FriendMessage:77",sender_id="77",session_id="77",self_id="55",
                            platform_id="test",group_id="",message_type="FriendMessage"),key_hash="a"*64)
    assert plans.create(state,3,plans.note_steps(text),NOW,{"turn":"test"})
    return state


class FishingEvidence(unittest.TestCase):
    def test_empty_is_a_cast_but_never_a_catch(self):
        for body in ("钓到0条鲈鱼","你钓到了 ０ 条青鳞鱼","得到 0 条黑鲷","钓上来零条鱼","这次空竿","0 条鱼",
                     "收竿时钩上空空","没能钓到一条鱼","未能钓上来一条鲈鱼","没有鱼咬钩","没有得到 1 条鲈鱼。"):
            with self.subTest(body=body):
                signal=done("钓鱼："+body)
                self.assertEqual(growth.activity(signal),"fishing:failed")
                self.assertNotEqual(growth.historical_action(signal["text"]),"fishing")
                self.assertFalse(personal.facts_from_signals([signal],NOW+2))
                self.assertIsNone(kitchen.native_event(signal["text"],{}))
                self.assertIsNone(progress.receive(plan("去钓到一条鱼"),[signal],NOW+2))
                out=progress.receive(plan("去钓鱼"),[signal],NOW+2)
                step=next(iter(out["plans"].values()))["steps"][0]
                self.assertEqual((step["status"],step["last"]),("done","已收竿，空竿"))

    def test_bycatch_and_unspecified_finish_are_not_fish(self):
        state=plan("去钓鱼")
        cast=dict(at=NOW,scope=[state["binding"]["umo"],state["key_hash"]])
        for text,detail in (("钓鱼：钓到一条海带","海带"),("钓鱼：只钓上来一缕海草","海草"),("钓鱼结束了。","未核实")):
            self.assertNotEqual(growth.activity(done(text)),"fishing")
            self.assertTrue(growth.ends_cast(state,cast,done(text),NOW+2))
            self.assertIsNone(progress.receive(plan("钓到鱼"),[done(text)],NOW+2))
            out=progress.receive(plan("去钓鱼"),[done(text)],NOW+2)
            self.assertIn(detail,next(iter(out["plans"].values()))["steps"][0]["last"])

    def test_interrupted_or_reported_results_do_not_finish_either_goal(self):
        fish=done("钓鱼：钓上来一条黑鲷（得到 1 条黑鲷）")
        events=[dict(fish,**{"from":"someone"}),dict(fish,kind="talk"),dict(fish,t=(NOW-2)*1000),
                dict(fish,t=(NOW+200)*1000),done("钓鱼：提前收竿，没钓到鱼"),done("钓鱼：你开始甩竿"),
                done("钓鱼：朋友说钓到了一条鱼"),done("钓鱼：如果没有钓到一条鱼"),done("钓鱼：差点钓到一条鱼"),
                done("钓鱼：可能钓上来一条海带"),done("钓鱼：你听见“得到 1 条黑鲷”"),done("钓鱼：我会钓到一条鱼")]
        for text in ("去钓鱼","钓到鱼"):
            self.assertIsNone(progress.receive(plan(text),events,NOW+3))
        self.assertFalse(personal.facts_from_signals(events[:2],NOW+3))

    def test_fish_count_is_not_cast_count_and_replay_is_idempotent(self):
        fish=done("钓鱼：你钓上来两条青鳞鱼（得到 2 条青鳞鱼）")
        self.assertEqual(growth.activity(fish),"fishing")
        self.assertEqual(kitchen.native_event(fish["text"],{})[:3],("钓获","青鳞鱼",2))
        for text,count,status in (("去钓两竿",1,"partial"),("钓到两条鱼",2,"done"),("钓到10条鱼",2,"partial")):
            state=plan(text)
            out=progress.receive(state,[fish,fish],NOW+2)
            step=next(iter(out["plans"].values()))["steps"][0]
            self.assertEqual((step["count"],step["status"],len(step["casts"])),(count,status,1))
            state[plans.KEY]=out
            self.assertIsNone(progress.receive(state,[fish],NOW+3))

    def test_commitments_require_a_decision_not_an_observation(self):
        self.assertFalse(plans.extract("我去钓鱼。")[0].get("catch"))
        self.assertTrue(plans.extract("我会钓到一条鱼。"))
        self.assertTrue(plans.extract("我会钓到一条鱼。")[0]["catch"])
        self.assertEqual(plans.extract("我保证钓上来两条鱼。")[0]["quantity"],2)
        for text in ("我今天没能钓到一条鱼","我今天钓到一条鱼了","我会钓到0条鱼","我会钓到一条海带","如果钓到鱼呢？"):
            self.assertFalse(plans.extract(text),text)

    def test_narration_never_turns_a_miss_into_a_catch(self):
        for text in ("没钓到一条鱼","钓到了0条鱼","钓上来一条海带","钓上来一缕海草"):
            row=SimpleNamespace(source="reply",at=NOW,text=text)
            self.assertNotIn("有鱼获",str(continuity.shared_events([row],NOW+1)))
        fish=done("钓鱼：你钓上来一条青鳞鱼（得到 1 条青鳞鱼）")
        self.assertEqual(personal.facts_from_signals([fish],NOW+2)[0]["label"],"青鳞鱼")
        self.assertEqual(personal.facts_from_signals([done("钓鱼：钓到两条鲈鱼")],NOW+2)[0]["label"],"鲈鱼")


class ShoreTalk(unittest.TestCase):
    def test_preference_is_the_speakers_own(self):
        self.assertIn("喜欢赶海",peers.classify("我喜欢退潮后去赶海。"))
        self.assertIn("不喜欢赶海",peers.classify("我不喜欢赶海。"))
        for text in ("你喜欢赶海吗？","他说我喜欢赶海","我喜欢看赶海视频","“我喜欢赶海”","我喜欢赶海，别记。"):
            self.assertNotIn("喜欢赶海",peers.classify(text),text)

    def test_topic_after_interruption_is_optional_and_clears_after_a_reply(self):
        tags=peers.classify("退潮了，带桶和铲子去滩涂吗？")
        self.assertTrue({"提到潮汐","提到赶海","提到赶海装备","提问"}<=set(tags))
        self.assertIn("提到钓具",peers.classify("要带钓凳和活虾饵吗？"))
        events=[(NOW,0,tags),(NOW+1,1,peers.classify("先躲雨吧。"))]
        field="对方先前提问涉及，可续聊"
        self.assertIn("赶海装备",peers.summarize(events,NOW+2)[field])
        events.append((NOW+3,1,peers.classify("等退潮再去赶海，带个小桶吧。")))
        self.assertNotIn(field,peers.summarize(events,NOW+4))
        for text in ("去潮汐生活超市买菜","带铲子去菜地","雨靴和手套在家"):
            self.assertFalse(set(peers.classify(text)) & {"提到潮汐","提到赶海","提到赶海装备"})


if __name__=="__main__":unittest.main(argv=["fishing"])
