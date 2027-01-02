"""Synthetic game snapshots, native event ingestion and an offline MCP transport."""
from datetime import datetime
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, main

from test_activity_continuity import ContinuityRig, action, native, SHANGHAI
from data.plugins.dafeiyu_dialogue import turn_progress
from data.plugins.astrbot_plugin_fishworld import growth_actions
from dafeiyu.world.recent_activity import done_text


MENU = "在这里能做（world_do）：\n· 做运动 exercise —— 2 分钟\n· 休息 pause-test —— 5 分钟"


class ExerciseChoices(ContinuityRig, IsolatedAsyncioTestCase):
    def body(self, energy="有点累", *, running="", menu=MENU, extra=""):
        stamp = datetime.fromtimestamp(self.clock,SHANGHAI)
        task = f"在做：{running}\n" if running else ""
        return (f"{stamp:%m-%d} 周一 {stamp:%H:%M} · 晴\n你在：家\n{task}"
                f"身体：没感到饿 · {energy} · 体感正合适\n\n{menu}\n\n{extra}")

    def exercise_turn(self, raw, *, signals=(), age=0, auto=True, manual=False, scope=None):
        event = native.Event("空闲",auto=auto,manual=manual)
        event.set_extra("fishworld_completion_signals",list(signals))
        self.world.place = "家"
        action.begin(self.plugin,event,{"text":event.message_str})
        turn = event.get_extra(action.KEY)
        result = native.result(raw)
        if auto:
            event.set_extra("fishworld_heartbeat_snapshot",dict(result=result,at=self.clock-age,
                wake_id=event.get_extra("fishworld_wake_id"),scope=scope or turn["memory"].identity[0]))
        action.observe(self.plugin,event,self.tools.get_tool("world_now"),result)
        req = SimpleNamespace(func_tool=self.tools,system_prompt="")
        action.attach(self.plugin,event,req)
        return event,req

    def packet(self, req):
        data = req.system_prompt.partition("<!-- BEGIN_DAFEIYU_WORLD_CONTINUITY -->")[2]
        return json.loads(data.partition("<!-- END_DAFEIYU_WORLD_CONTINUITY -->")[0]) if data else {}

    def project(self, req):
        messages = [{"role":"tool","content":"合成回执"}]
        result = turn_progress.project(messages,req)
        self.assertEqual(messages[0]["content"],"合成回执")
        return result[0]["content"]

    def test_matching_terminal_evidence(self):
        for label, body in (("跑步","没跑完"),("游泳","没游完"),("做运动","精力不足"),
                            ("跑步","体力不足"),("拉伸","中途停止了"),("游泳","差一点就游完了"),
                            ("跑步","朋友说跑完了"),("休息","没休息好"),("休息","还没歇好")):
            text = label+"："+body
            self.assertFalse(done_text(label,text), text)
            self.assertNotEqual(growth_actions.activity({"kind":"done","text":text}),"exercise",text)
        for label, suffix in (("跑步","已完成"),("游泳","已结束"),("跑步","：你跑完了！"),
                              ("游泳","：你游完了。"),("拉伸","：身体舒展开了。")):
            self.assertTrue(done_text(label,label+suffix),label+suffix)
            self.assertEqual(growth_actions.classify("done",label+suffix),"exercise")
        self.assertTrue(done_text("休息","休息：歇好了。"))
        self.assertFalse(done_text("跑步","拉伸完成了"))

    def test_exercise_plans_and_failed_attempts_do_not_become_milestones(self):
        for label in ("做运动","拉伸","跑步","游泳"):
            for body in ("计划锻炼","假如结束了","你想要试一下","明天再去","假设失败了","下次再练","尚未完成"):
                text = label+"："+body
                self.assertIsNone(growth_actions.classify("done",text),text)
                self.assertFalse(done_text(label,text),text)
            for body, expected in (("未能完成","failed"),("未成功","failed"),("没完成","failed"),
                                   ("中断","interrupted"),("你决定不再继续","abandoned")):
                text = label+"："+body
                self.assertEqual(growth_actions.classify("done",text),"exercise:"+expected,text)
                self.assertFalse(done_text(label,text),text)

    async def test_unfinished_exercise_can_retry_without_a_repeat_reason(self):
        await self.perform(self.exercise_turn(self.body()),"exercise")
        self.moment("20:48")
        item = dict(self.done("20:48"),text="做运动：精力不足。")
        wake = self.exercise_turn(self.body(),signals=[item])
        packet = self.packet(wake[1])
        self.assertNotIn("上一步已完成",packet)
        self.assertEqual(packet["运动与休息"]["最近回执"],"做运动未完成")
        self.assertFalse(action.is_local(await self.perform(wake,"exercise")))
        self.assertEqual([row["id"] for row in self.writes],["exercise","exercise"])

    async def test_confirmed_completion_is_not_an_invitation_to_repeat(self):
        await self.perform(self.exercise_turn(self.body("精神不错")),"exercise")
        self.moment("20:48")
        item = dict(self.done("20:48"),text="做运动已完成。")
        wake = self.exercise_turn(self.body("精神不错"),signals=[item])
        facts = self.packet(wake[1])
        self.assertEqual(facts["上一步已完成"]["刚办完"],"做运动")
        self.assertNotIn("菜单里的其他选择",facts["运动与休息"])
        self.assertTrue(action.is_local(await self.perform(wake,"exercise")))
        self.assertEqual(len(self.writes),1)

    def test_choices_use_observed_labels_without_action_id_guesses(self):
        menu = MENU+"\n· 游泳 sample-action"
        _,req = self.exercise_turn(self.body("精神不错",menu=menu))
        packet = self.packet(req)["运动与休息"]
        self.assertEqual(packet["菜单里的其他选择"],["做运动","游泳"])
        self.assertNotIn("跑步",str(packet))
        _,req = self.exercise_turn(self.body(menu=MENU.splitlines()[0]+"\n"+MENU.splitlines()[1],
                                     extra="这里现在做不了的（world_do）：\n· 休息 rest\n> 身体：精力充沛"))
        self.assertEqual(self.packet(req)["运动与休息"]["可考虑"],"先缓一缓")
        self.assertEqual(self.writes,[])
        self.assertEqual(self.reads,[])

    def test_in_progress_rest_and_incomplete_recovery(self):
        _,req = self.exercise_turn(self.body(running="休息（20:51 结束）"))
        self.assertEqual(self.packet(req)["运动与休息"],{"正在进行":["休息"],"当前体感":"有点累"})
        self.moment("20:51")
        done = dict(self.done("20:51"),text="休息：休息好了")
        _,req = self.exercise_turn(self.body("很累"),signals=[done])
        facts = self.packet(req)["运动与休息"]
        self.assertEqual(facts["当前体感"],"很累")
        self.assertEqual(facts["最近回执"],"休息已完成")
        self.assertNotIn("可考虑",facts)
        self.assertNotIn("菜单里的其他选择",facts)
        _,req = self.exercise_turn(self.body("体感正合适"),signals=[done])
        self.assertEqual(self.packet(req)["运动与休息"]["当前体感"],"恢复情况未核实")
        _,req = self.exercise_turn(self.body("精力充沛"),signals=[done])
        self.assertEqual(self.packet(req)["运动与休息"]["菜单里的其他选择"],["做运动"])

    def test_snapshot_age_and_binding(self):
        for options in (dict(age=91),dict(age=-20),dict(scope=("other","x")),dict(manual=True),dict(auto=False)):
            _,req = self.exercise_turn(self.body(),**options)
            self.assertNotIn("运动与休息",self.packet(req),options)
        _,req = self.exercise_turn(self.body(),age=91)
        self.assertNotIn("有点累",self.packet(req).get("行动前",{}).get("身体",""))
        self.assertIn("没感到饿",self.packet(req)["行动前"]["身体"])

    def test_stale_body_does_not_survive_live_refresh(self):
        event,req = self.exercise_turn(self.body())
        self.assertIn("有点累",self.project(req))
        self.moment("20:48")
        self.assertNotIn("有点累",self.project(req))
        tool = self.tools.get_tool("world_now")
        args = {}
        action.before_read(event,tool,args)
        action.observe(self.plugin,event,tool,native.result(self.body("精力充沛")),args)
        projection = self.project(req)
        self.assertIn("精力充沛",projection)
        self.assertNotIn("有点累",projection)

    def test_reject_untrusted_old_future_and_conflicting_signals(self):
        item = self.done("20:46","跑步")
        signals = [dict(item,**{"from":"peer"}),dict(item,kind="message"),dict(item,t=True),
                   dict(item,t=int((self.clock+10)*1000)),dict(item,t=int((self.clock-100)*1000))]
        _,req = self.exercise_turn(self.body(),signals=signals)
        self.assertNotIn("最近回执",self.packet(req)["运动与休息"])
        late = dict(item,text="游泳：没游完",t=int(self.clock*1000))
        _,req = self.exercise_turn(self.body(),signals=[late,item])
        self.assertEqual(self.packet(req)["运动与休息"]["最近回执"],"游泳中断")

    def test_completion_after_snapshot_supersedes_old_energy_only(self):
        newer = self.done("20:46","做运动")
        _,req = self.exercise_turn(self.body("精力充沛"),age=15,signals=[newer])
        facts = self.packet(req)
        self.assertEqual(facts["运动与休息"]["当前体感"],"恢复情况未核实")
        self.assertNotIn("精力充沛",facts["行动前"]["身体"])
        self.assertIn("没感到饿",facts["行动前"]["身体"])
        self.assertNotIn("菜单里的其他选择",facts["运动与休息"])

    def test_no_exercise_proposal_during_other_activity_or_without_evidence(self):
        for body in (self.body("精神不错",running="看书（20:51 结束）"),
                     self.body("精神不错",menu="这里现在做不了的（world_do）：\n· 跑步 sample-action"),
                     self.body("体感正合适",extra="> 身体：精力充沛\n> 游泳结束了")):
            _,req = self.exercise_turn(body)
            self.assertNotIn("运动与休息",self.packet(req))

    async def test_timeline_only_and_changed_revision(self):
        wake = self.exercise_turn(self.body("精力充沛"))
        await self.perform(wake,"exercise")
        self.assertNotIn("精力充沛",self.project(wake[1]))
        self.assertIn("未核实",self.project(wake[1]))
        self.moment("20:48")
        _,req = self.exercise_turn(self.body("精神不错",extra="上次看过之后：\n20:48  做运动已完成。"))
        facts = self.packet(req)["运动与休息"]
        self.assertEqual(facts["最近回执"],"做运动已完成")
        self.assertNotIn("菜单里的其他选择",facts)


if __name__=="__main__":
    main(argv=[__file__])
