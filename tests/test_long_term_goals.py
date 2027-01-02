"""Multi-week, quiet autonomous decisions with a disposable journal and no provider."""
import asyncio
from datetime import datetime
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import test_evening_native as native
from data.plugins.dafeiyu_dialogue import living, world_activity
from dafeiyu.life import personal


def stamp(day,clock="11:30"):
    return datetime.fromisoformat(day+"T"+clock).replace(tzinfo=personal.BEIJING).timestamp()


class LongTerm(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name).resolve()
        self.plugin=NS(root=self.root,personal_tasks=set(),context=NS(get_registered_star=lambda _:None))
        self.seq=0
        self.restart()

    def restart(self):
        self.book=self.plugin.personal_book=personal.Journal(self.root)
        self.book.epoch=lambda:3
        self.book.start()

    async def turn(self,day,notes=(),*,facts=None,signals=(),lookup="",tool=None,clock="11:30"):
        self.seq+=1
        now=stamp(day,clock)
        e=native.event("",uid=personal.OWNER,mid="fishworld_goal_"+str(self.seq))
        e.set_extra("fishworld_wake_id","quiet-"+str(self.seq))
        e.set_extra("dafeiyu_context_epoch",3)
        e.set_extra("dafeiyu_generation_contract",True)
        e.set_extra("fishworld_completion_signals",list(signals))
        e.set_extra(living.FLOW,dict(auto=True,facts=facts or {}))
        req=NS(system_prompt="")
        with patch.object(living.time,"time",return_value=now):
            living.prepare(self.plugin,e,req,{"text":""})
            ctx=e.get_extra(living.TURN)
            self.assertIsNotNone(ctx)
            packet=json.loads(req.system_prompt.split("<!-- BEGIN_DAFEIYU_LIVING -->")[1].split("<!-- END_DAFEIYU_LIVING -->")[0])
            if lookup:
                result=json.loads(await living.query(self.plugin,e,"living",lookup))
                self.assertTrue(result["目录"])
            if tool:
                code,text=tool
                living.observe(e,NS(name="world_do",mcp_server_name="fish-world"),dict(id=code),text,False)
            value=dict(reply="",focus=["self"],expression="neutral",learning={},claims=[],
                       fishworld={"share":"quiet"},life={"notes":list(notes)})
            generated=world_activity.parse_scoped(e,json.dumps(value,ensure_ascii=False))
            self.assertTrue(world_activity.is_internal_reply(generated.reply))
            living.finish(self.plugin,e,True,"")
            await asyncio.gather(*self.plugin.personal_tasks)
            self.assertTrue(ctx.get("queued"))
        e.send.assert_not_called()
        return packet

    async def start_goal(self,**changes):
        note=dict(kind="goal",title="练习两种汤",steps=["练习清汤","试做鱼汤"])
        await self.turn("2026-12-22",[dict(note,**changes)])
        self.ident=self.book.data["pages"][0]["id"]
        return self.ident

    def edit(self,revision,**updates):
        return dict(kind="goal",id=self.ident,revision=revision,**updates)

    def current(self):
        return self.book.search("living",self.ident,auto=True)["目录"][0]

    def offered(self,packet):
        return next((x for x in packet.get("可自主调整",[]) if x["id"]==self.ident),None)

    async def test_cross_year_old_goal_survives_new_wishes_and_busy_turn(self):
        await self.start_goal()
        await self.turn("2027-01-03",[dict(kind="wish",title="去看看海边新店",step="逛一逛"),
                                      dict(kind="wish",title="想画一朵云",step="选种颜色")])
        self.restart()
        packet=await self.turn("2027-01-04",facts={"你在":"集市","在做":"店里打零工（12:00 结束）"})
        row=self.offered(packet)
        self.assertIsNotNone(row)
        self.assertEqual(len(packet["可自主调整"]),3)
        clue=row["跨日线索"]
        self.assertEqual(clue["可选一步"],"练习清汤")
        self.assertEqual(clue["起于"],"2026-12-22")
        self.assertIn("在做",clue["同时要考虑"])
        self.assertEqual((self.current()["revision"],self.current()["state"]),(1,"open"))
        self.assertFalse(self.current()["on_day"])
        self.assertFalse(any(self.root.rglob("self_direction.db")))
        self.assertFalse(any(self.root.rglob("self_journal.db")))
        with self.book.opened() as db:
            self.assertFalse(db.execute("SELECT name FROM sqlite_master WHERE name IN ('activities','day_plans')").fetchall())

    async def test_receipt_and_self_report_remain_distinct_after_pause_and_restart(self):
        await self.start_goal(step="练习清汤",share="keep")
        finished=dict(kind="done",text="做好了：清汤。",t=int(stamp("2026-12-23","11:29")*1000))
        await self.turn("2026-12-23",[self.edit(1,step="试做鱼汤",via="cooking",progress="清汤偏咸")],signals=[finished])
        await self.turn("2026-12-26",[self.edit(2,state="paused",setback="没有鱼",instead="先读做法")])
        self.restart()
        self.assertIsNone(self.offered(await self.turn("2027-01-04")))
        self.assertFalse(self.book.sources(stamp("2027-01-04")))
        self.assertNotIn("清汤",str(self.book.packet("练习两种汤",False,stamp("2027-01-04"))))
        await self.turn("2027-01-05",[self.edit(3,state="open")],lookup=self.ident)
        self.restart()
        row=self.offered(await self.turn("2027-01-12"))
        self.assertEqual(row["revision"],4)
        clue=row["跨日线索"]
        self.assertEqual(clue["原列位置"],[2,2])
        self.assertEqual(clue["可选一步"],"先读做法")
        self.assertEqual(clue["自记进展于"],"2026-12-23 11:30")
        self.assertEqual(clue["关联回执"],["2026-12-23 11:29","cooking","清汤","完成"])
        self.assertEqual(row["state"],"open")
        self.assertNotIn("清汤",str(self.book.search("living",self.ident)))
        self.assertFalse(self.book.sources(stamp("2027-01-12")))

    async def test_replace_steps_without_inheriting_the_old_branch(self):
        await self.start_goal(step="练习清汤",setback="缺材料",instead="先读旧做法",focus="旧重点")
        await self.turn("2027-01-04",[self.edit(1,steps=["找新食谱","练习切菜"],change="先练刀工")])
        self.restart()
        row=self.offered(await self.turn("2027-01-11",[self.edit(1,state="paused")]))
        self.assertNotIn("练习清汤",str(row))
        self.assertNotIn("先读旧做法",str(row))
        self.assertNotIn("旧重点",str(row))
        self.assertEqual(row["跨日线索"]["可选一步"],"找新食谱")
        self.assertEqual(self.current()["revision"],2)
        self.assertEqual(self.current()["历次记录"][0]["当时打算"],"练习清汤")

    async def test_switching_stage_preserves_progress_but_retires_the_old_workaround(self):
        await self.start_goal(step="练习清汤",setback="没带锅",instead="先选一口锅")
        await self.turn("2026-12-29",[self.edit(1,progress="火候还要琢磨",step="试做鱼汤")])
        self.restart()
        row=self.offered(await self.turn("2027-01-12"))
        self.assertEqual(row["跨日线索"]["可选一步"],"试做鱼汤")
        self.assertNotIn("先选一口锅",str(row))
        self.assertEqual(row["path"]["progress"],"火候还要琢磨")
        self.assertNotIn("关联回执",row["跨日线索"])

    async def test_same_minute_is_an_optional_tradeoff_not_two_bookings(self):
        when="2027-01-12 15:00"
        await self.start_goal(step="练习清汤",when=when)
        await self.turn("2027-01-10",[dict(kind="goal",title="练配色",step="找两种蓝",when=when)],clock="09:00")
        self.restart()
        packet=await self.turn("2027-01-10")
        first=self.offered(packet)
        other=next(r for r in packet["可自主调整"] if r["id"]!=self.ident)
        self.assertEqual(first["跨日线索"]["原想时间"],when)
        self.assertEqual(first["跨日线索"]["同一时间的其他想法"],[other["id"]])
        self.assertFalse(self.book.sources(stamp("2027-01-10")))
        await self.turn("2027-01-11",[self.edit(1,state="paused")])
        packet=await self.turn("2027-01-13")
        self.assertNotIn("同一时间的其他想法",str(packet))
        self.assertEqual(self.current()["state"],"paused")
        self.assertEqual(self.book.search("living",other["id"],auto=True)["目录"][0]["state"],"open")

    async def test_calendar_day_does_not_invent_a_time_or_a_collision(self):
        await self.start_goal(when="2027-01-12")
        await self.turn("2026-12-28",[dict(kind="wish",title="想学作曲",step="挑一段旋律",when="2027-01-12")])
        packet=await self.turn("2027-01-10")
        self.assertNotIn("原想时间",str(packet))
        self.assertNotIn("同一时间的其他想法",str(packet))

    async def test_new_year_midnight_is_an_optional_minute_even_without_steps(self):
        when="2027-01-01 00:00"
        await self.turn("2026-12-31",[dict(kind="goal",title="听钟声",when=when),
                                      dict(kind="wish",title="看灯光",when=when)],clock="21:00")
        self.restart()
        for day,clock in (("2026-12-31","23:59"),("2027-01-01","00:00:30")):
            packet=await self.turn(day,clock=clock)
            first,second=packet["可自主调整"]
            clue=first["跨日线索"]
            self.assertEqual(clue["原想时间"],when)
            self.assertEqual(clue["同一时间的其他想法"],[second["id"]])
            self.assertNotIn("可选一步",clue)
        self.assertNotIn("同一时间的其他想法",str(await self.turn("2027-01-01",clock="00:01")))
        self.assertTrue(all(r["state"]=="open" and r["revision"]==1 for r in self.book.data["pages"]))

    async def test_prior_year_focus_cannot_hide_a_new_year_overlap(self):
        old="2026-01-01 00:10"
        when="2027-01-01 00:10"
        await self.turn("2025-12-31",[dict(kind="goal",title="旧练习",when=old,focus="调色")])
        await self.turn("2026-12-31",[dict(kind="wish",title="看灯",when=when)],clock="21:00")
        await self.turn("2026-12-31",[dict(kind="goal",title="听钟声",when=when)],clock="22:00")
        self.restart()
        for day,clock in (("2026-12-31","23:59"),("2027-01-01","00:01"),("2027-01-01","00:10:30")):
            packet=await self.turn(day,clock=clock)
            rows={r["title"]:r for r in packet["可自主调整"]}
            self.assertEqual(set(rows),{"旧练习","看灯","听钟声"})
            self.assertEqual(rows["旧练习"]["跨日线索"]["原想时间"],old)
            self.assertNotIn("同一时间的其他想法",rows["旧练习"]["跨日线索"])
            for name,other in (("看灯","听钟声"),("听钟声","看灯")):
                clue=rows[name]["跨日线索"]
                self.assertEqual(clue["原想时间"],when)
                self.assertEqual(clue["同一时间的其他想法"],[rows[other]["id"]])
        self.assertNotIn("同一时间的其他想法",str(await self.turn("2027-01-01",clock="00:11")))
        self.assertEqual([(p["revision"],p["state"]) for p in self.book.data["pages"]],[(1,"open")]*3)

    async def test_cross_year_overlap_behind_two_old_goals_respects_revisions(self):
        await self.turn("2025-12-31",[dict(kind="goal",title=t,when="2026-01-01 08:00",focus="旧想法")
                                      for t in ("练字","画画")])
        await self.turn("2026-12-31",[dict(kind="goal",title=t,when="2027-01-01 08:00")
                                      for t in ("观日出","听广播")])
        self.restart()
        packet=await self.turn("2027-01-01",clock="00:01")
        rows={r["title"]:r for r in packet["可自主调整"]}
        self.assertEqual(set(rows),{"练字","画画","观日出","听广播"})
        first=rows["观日出"]
        self.assertEqual(first["跨日线索"]["同一时间的其他想法"],[rows["听广播"]["id"]])
        edit=dict(kind="goal",id=first["id"],revision=1,when="2027-01-02 08:00")
        await self.turn("2027-01-01",[edit],clock="00:02")
        self.restart()
        self.assertNotIn("同一时间的其他想法",str(await self.turn("2027-01-01",clock="00:03")))
        await self.turn("2027-01-01",[dict(edit,revision=2,when="2027-01-01 08:00")],
                        lookup=first["id"],clock="00:04")
        release=dict(kind="goal",id=first["id"],revision=3,state="released")
        packet=await self.turn("2027-01-01",[release],clock="00:05")
        self.assertIn("同一时间的其他想法",str(packet))
        self.restart()
        packet=await self.turn("2027-01-01",clock="00:06")
        self.assertNotIn("同一时间的其他想法",str(packet))
        self.assertNotIn(first["id"],str(packet))

    async def test_date_and_midnight_can_replace_each_other_at_the_same_timestamp(self):
        day="2027-01-01"
        await self.start_goal(when=day)
        await self.turn("2026-12-23",[self.edit(1,when=day+" 00:00")])
        self.assertEqual(self.current()["revision"],2)
        await self.turn("2026-12-24",[self.edit(2,progress="换个做法")])
        self.restart()
        row=self.offered(await self.turn("2026-12-25",[self.edit(3,when=day)]))
        self.assertEqual(row["跨日线索"]["原想时间"],day+" 00:00")
        self.restart()
        row=self.offered(await self.turn("2026-12-26",[self.edit(4,when=day)]))
        self.assertEqual((row["revision"],row["on_day"]),(4,day))
        self.assertNotIn("原想时间",row["跨日线索"])
        self.assertEqual(self.current()["revision"],4)
        await self.turn("2026-12-27",[self.edit(4,when="")])
        self.assertEqual(self.current()["on_day"],"")

    async def test_midnight_reschedule_and_release_remove_the_overlap(self):
        midnight="2027-01-01 00:00"
        await self.start_goal(when=midnight)
        await self.turn("2026-12-23",[dict(kind="wish",title="画海报",step="挑颜色",when=midnight)])
        for i,when in enumerate(("2027-01-01","2027-01-01 00:30","2027-01-02 00:00",midnight),1):
            await self.turn("2026-12-24",[self.edit(i,when=when)],clock=f"1{i}:00")
            self.restart()
            packet=await self.turn("2026-12-24",clock=f"1{i}:01")
            clue=self.offered(packet)["跨日线索"]
            self.assertEqual(clue.get("原想时间"),when if " " in when else None)
            self.assertEqual("同一时间的其他想法" in str(packet),when==midnight)
        await self.turn("2026-12-25",[self.edit(5,state="released")])
        self.restart()
        packet=await self.turn("2026-12-31")
        self.assertIsNone(self.offered(packet))
        self.assertNotIn("同一时间的其他想法",str(packet))

    async def test_old_midnight_has_no_clock_evidence_until_explicitly_revised(self):
        midnight="2027-01-01 00:00"
        await self.start_goal(when=midnight)
        await self.turn("2026-12-23",[dict(kind="wish",title="写短句",step="起个头",when="2027-01-01 08:30")])
        with self.book.opened() as db:
            db.execute("UPDATE edits SET snapshot=json_remove(snapshot,'$.path.when_precision')")
        self.restart()
        await self.turn("2026-12-24",[self.edit(1,progress="先找材料")])
        self.restart()
        packet=await self.turn("2026-12-25",[self.edit(2,when=midnight)])
        self.assertNotIn("原想时间",self.offered(packet)["跨日线索"])
        self.assertIn("2027-01-01 08:30",str(packet))
        self.restart()
        self.assertEqual(self.offered(await self.turn("2026-12-26"))["跨日线索"]["原想时间"],midnight)

    async def test_exact_link_offers_the_next_listed_option_without_advancing(self):
        await self.start_goal(steps=["清汤","鱼汤"])
        done=dict(kind="done",text="做好了：清汤。",t=int(stamp("2026-12-23","11:29")*1000))
        await self.turn("2026-12-23",[self.edit(1,via="cooking",progress="先试了一小锅")],signals=[done])
        self.restart()
        row=self.offered(await self.turn("2027-01-05",signals=[done]))
        self.assertEqual(row["跨日线索"]["可选一步"],"鱼汤")
        self.assertEqual(row["跨日线索"]["关联回执"][2],"清汤")
        self.assertEqual((row["step"],row["revision"],row["state"]),("",2,"open"))
        self.assertEqual(self.current()["path"]["steps"],["清汤","鱼汤"])
        self.assertEqual(self.current()["revision"],2)

    async def test_can_change_course_without_completing_a_checklist(self):
        await self.start_goal(step="练习清汤")
        done=dict(kind="done",text="做好了：清汤。",t=int(stamp("2026-12-27","11:29")*1000))
        await self.turn("2026-12-27",[self.edit(1,state="done",via="cooking",change="只想学清汤，鱼汤以后另说")],
                        signals=[done])
        self.assertEqual(self.current()["state"],"done")
        self.assertEqual(self.current()["历次记录"][-1]["关联回执"][2],"清汤")
        self.assertNotIn("鱼汤",str(self.current()["历次记录"][-1]["关联回执"]))

    async def test_a_shared_word_is_not_a_completed_stage(self):
        await self.start_goal(steps=["清汤面","鱼汤面"])
        done=dict(kind="done",text="做好了：清汤。",t=int(stamp("2026-12-23","11:29")*1000))
        await self.turn("2026-12-23",[self.edit(1,via="cooking",state="done")],signals=[done])
        row=self.offered(await self.turn("2027-01-05"))
        self.assertEqual(row["跨日线索"]["可选一步"],"清汤面")
        self.assertEqual(row["state"],"open")

    async def test_release_is_not_undone_by_a_matching_location_or_late_edit(self):
        await self.start_goal(step="试做鱼汤")
        await self.turn("2026-12-25",[self.edit(1,state="released")])
        self.restart()
        packet=await self.turn("2027-01-08",[self.edit(1,state="open")],facts={"你在":"鱼汤店"})
        self.assertIsNone(self.offered(packet))
        self.assertEqual(self.current()["state"],"released")
        self.assertFalse(self.book.sources(stamp("2027-01-08")))
        self.book.forget("forget_selected",[self.ident])
        self.restart()
        self.assertNotIn(self.ident,str(await self.turn("2027-01-09",facts={"你在":"鱼汤店"})))
        self.assertFalse(self.book.search("living",self.ident,auto=True)["目录"])

    async def test_disputed_dish_never_becomes_a_milestone_meal_or_goal(self):
        from data.plugins.astrbot_plugin_fishworld import growth_actions, kitchen
        self.assertEqual(growth_actions.classify("done","做饭：失败"),"cooking:failed")
        self.assertEqual(growth_actions.classify("done","做饭：中断"),"cooking:interrupted")
        self.assertIsNone(growth_actions.classify("done","做饭：做好了：清汤面，预计明天"))
        await self.start_goal(steps=["试做清汤面"],step="试做清汤面")
        for day,detail in (("2026-12-23","预计明天"),("2026-12-24","未完成"),
                           ("2026-12-25","已取消"),("2026-12-26","面条滑软")):
            text="做好了：清汤面，"+detail
            actual=detail=="面条滑软"
            self.assertEqual(growth_actions.classify("done",text)=="cooking",actual)
            self.assertEqual(bool(kitchen.native_event(text,{})),actual)
            signal=dict(kind="done",text=text,t=int(stamp(day,"11:29")*1000))
            note=self.edit(self.current()["revision"],state="done",via="cooking",progress="练习完成")
            await self.turn(day,[note],signals=[signal])
            self.assertEqual(self.current()["state"],"done" if actual else "open")

    def test_meal_evidence_requires_own_unambiguous_result(self):
        now=stamp("2026-12-25")
        row=dict(kind="done",text="做好了：清汤面。",t=int(now*1000))
        self.assertFalse(personal.facts_from_signals([dict(row,**{"from":"other"})],now))
        for suffix in ("，实际未能完成","，计划明天","，操作失败","，已回滚","，没有做完"):
            self.assertFalse(personal.facts_from_signals([dict(row,text="煮好了：清汤面"+suffix)],now))
            self.assertFalse(personal.facts_from_world("world_do",{"id":"cook-noodles"},
                                                       "好的，你做好了清汤面"+suffix,now))
        self.assertEqual(personal.facts_from_signals([row],now)[0]["detail"],"完成")
        self.assertEqual(personal.facts_from_world("world_do",{"id":"cook-noodles"},
                                                  "好的，你开始做清汤面，预计明天做好。",now)[0]["detail"],"开火")

    async def test_suffix_or_partial_result_cannot_close_a_more_specific_goal(self):
        await self.start_goal(steps=["试做番茄鱼汤"],step="试做番茄鱼汤")
        for day,label,progress in (("2026-12-23","鱼汤","做好了"),
                                   ("2026-12-24","番茄鱼汤","只完成了一部分"),
                                   ("2026-12-25","番茄鱼汤","练习完成")):
            receipt=dict(kind="done",text="做好了："+label+"。",t=int(stamp(day,"11:29")*1000))
            note=self.edit(self.current()["revision"],state="done",via="cooking",progress=progress)
            await self.turn(day,[note],signals=[receipt])
            self.assertEqual(self.current()["state"],"done" if day=="2026-12-25" else "open")

    async def test_forecast_and_start_are_not_completion(self):
        await self.start_goal(step="练习清汤")
        await self.turn("2026-12-25",[self.edit(1,state="done",progress="预计下周可以完成")])
        self.assertEqual(self.current()["state"],"open")
        await self.turn("2026-12-26",[self.edit(self.current()["revision"],state="done",via="cooking")],
                        tool=("cook-soup","好的，你开始做清汤，11:35 做好。"))
        self.assertEqual(self.current()["state"],"open")

    async def test_only_new_linked_result_can_back_a_staged_finish(self):
        await self.start_goal(step="试做鱼汤")
        def soup(day,name):
            return dict(kind="done",text="做好了："+name+"。",t=int(stamp(day,"11:29")*1000))
        await self.turn("2026-12-25",[self.edit(1,state="done",progress="预估下周能练完")])
        for day,signals in (("2026-12-26",[soup("2026-12-26","清汤")]),
                            ("2026-12-27",[soup("2026-12-27","鱼汤"),soup("2026-12-27","面汤")]),
                            ("2026-12-28",[])):
            await self.turn(day,[self.edit(self.current()["revision"],state="done",via="cooking")],signals=signals)
            self.assertEqual(self.current()["state"],"open")
        await self.turn("2026-12-29",[self.edit(self.current()["revision"],state="done",via="cooking")],
                        signals=[soup("2026-12-29","鱼汤")])
        self.restart()
        self.assertEqual(self.current()["state"],"done")
        self.assertIsNone(self.offered(await self.turn("2027-01-10",facts={"你在":"鱼汤店"})))

    async def test_just_a_matching_result_does_not_choose_a_step_or_finish(self):
        await self.start_goal(step="练习清汤")
        done=dict(kind="done",text="做好了：清汤。",t=int(stamp("2026-12-23","11:29")*1000))
        await self.turn("2026-12-23",signals=[done])
        self.restart()
        row=self.offered(await self.turn("2027-01-05"))
        self.assertEqual(row["revision"],1)
        self.assertEqual(row["跨日线索"]["可选一步"],"练习清汤")
        self.assertNotIn("关联回执",row["跨日线索"])
        self.assertIn("相似旧事",row)


if __name__=="__main__":unittest.main(argv=[__file__])
