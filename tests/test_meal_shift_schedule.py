"""Synthetic heartbeats, local world transport and isolated after-meal intentions."""
from types import MethodType
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock

import test_vehicle_trade_followthrough as fixture
from test_intention_progress import IntentRig, native, action, Dialogue, FishWorldPlugin, StateStore
from data.plugins.astrbot_plugin_fishworld import plans, hosting
from data.plugins.dafeiyu_dialogue import followthrough, handovers, meeting_memory


class MealSchedule(IntentRig,IsolatedAsyncioTestCase):
    promise = fixture.Followthrough.promise
    one_call = fixture.Followthrough.one_call

    def plan(self, clock, title="去图书馆见朋友", until=None):
        change = dict(title=title,intent=title,start="2026-11-30 "+clock)
        if until:
            change["until"]="2026-11-30 "+until
        plan = plans.build_plan(change,self.clock,self.clock,[])
        self.fish.store.data["world_plans"]=[plan]
        return plan

    async def slot(self, clock="11:31", *, task="", offers=fixture.OFFERS, place=fixture.PLACE,
                   extras=None, before=None, snapshot=None):
        self.moment(clock)
        signal = dict(self.done("11:31"),text="吃一碗面：面吃完了")
        e,q = self.wake(place=place,task=task,extra=offers,signals=[signal])
        for key,value in (extras or {}).items():
            e.set_extra(key,value)
        snap = dict(scope=self.fish.follow_scope(e),wake_id=e.get_extra("fishworld_wake_id"),at=self.clock,
                    result=native.result(snapshot or self.snapshot(task=task,place=place,extra=offers)))
        self.fish.store.data["busy"] = dict(id=snap["wake_id"],started=self.clock)
        self.fish._heartbeat_running = MethodType(FishWorldPlugin._heartbeat_running,self.fish)
        self.plugin.collect_tool_evidence = MethodType(Dialogue.collect_tool_evidence,self.plugin)
        e.set_extra("fishworld_heartbeat_snapshot",snap)
        e.set_extra("fishworld_heartbeat_admitted",True)
        if snapshot is not None:
            action.observe(self.plugin,e,self.tools.get_tool("world_now"),native.result(snapshot))
        await followthrough.begin(self.generator,e,q,{"text":e.message_str},[],self.generator.identity(e))
        await FishWorldPlugin.offer_plans(self.fish,e,q)
        if before:
            before(e)
        await action.resume_shift(self.plugin,e,q)
        self.assertFalse(e.sent)
        return e,q

    async def test_window_opens_before_its_reminder_and_can_be_rescheduled(self):
        await self.promise()
        plan=self.plan("12:00",until="16:00")
        plan["due"]=plans.parse_time("2026-11-30 15:00")
        e,q=await self.slot()
        self.assertIn("没有自动开班",q.system_prompt)
        self.assertTrue(action.is_local(await self.perform((e,q),"work")))
        self.assertEqual(self.writes,["noodles"])
        await self.answer(e,"",dict(op="save",id=plan["id"],title=plan["title"],intent=plan["intent"],
                                    start="2026-11-30 15:30"))
        self.assertEqual(self.fish.store.data["world_plans"][0]["opened"],plans.parse_time("2026-11-30 15:30"))
        await self.slot("11:36")
        self.assertEqual(self.writes,["noodles","work"])

    async def test_commute_p0_and_independent_choice(self):
        await self.promise()
        self.fish.store.data["heartbeat"]={"p0":{"synthetic":plans.parse_time("2026-11-30 12:45")}}
        e,q=await self.slot()
        self.assertIn("路程还没核实",q.system_prompt)
        self.assertTrue(action.is_local(await self.perform((e,q),"work",repeat_for="重试")))
        self.assertEqual(self.writes,["noodles"])
        self.assertFalse(action.is_local(await self.perform((e,q),"work",repeat_for="约好了改到下午，决定先上班")))
        self.assertEqual(self.writes,["noodles","work"])

    async def test_own_travel_estimate_only_for_same_host_plan(self):
        await self.promise()
        plan=self.plan("13:30","请朋友来我家吃饭")
        hosting.update(self.fish.store.data,plan,{"travel":70})
        e,q=await self.slot()
        self.assertIn("70 分钟路程",q.system_prompt)
        self.assertEqual(self.writes,["noodles"])
        self.plan("13:45","请朋友来我家吃饭")
        await self.slot("11:36")
        self.assertEqual(self.writes,["noodles","work"])

    async def test_confirmed_meeting_after_depleting_reminder_and_cancellation(self):
        await self.promise()
        def project(e):
            identity=e.get_extra(action.KEY)["memory"].identity
            ctx=dict(binding=identity[0],epoch=identity[1],scope="fixture",actor="11",origin=e.unified_msg_origin,
                     auto=True,cutoff=0,now=self.clock)
            with handovers.connection(self.plugin.root,ctx) as db:
                for t,own,text in entries:
                    meeting_memory.put(db,ctx,"100","甲鱼",plans.parse_time("2026-11-30 "+t),own,text,"消息")
                items=meeting_memory.all_items(db,ctx)
                meeting_memory.reminders(db,ctx,items)
                self.assertFalse(meeting_memory.reminders(db,ctx,items))
            e.set_extra(handovers.KEY,ctx)
        entries=[("11:08",False,"今天12:00图书馆门口见。"),("11:09",True,"好呀，12:00图书馆门口见。")]
        e,q=await self.slot(before=project)
        self.assertEqual(self.writes,["noodles"])
        self.assertNotIn("甲鱼",q.system_prompt)
        entries=[("11:32",False,"今天不去了，取消约定。")]
        await self.slot("11:36",before=project)
        self.assertEqual(self.writes,["noodles","work"])

    async def test_same_venue_and_shorter_posted_duration(self):
        await self.promise()
        def local(e):
            binding,epoch=e.get_extra(action.KEY)["memory"].identity
            e.set_extra(handovers.KEY,dict(binding=binding,epoch=epoch,auto=True,
                        shift_meetings=[(plans.parse_time("2026-11-30 12:15"),fixture.PLACE)]))
        await self.slot(before=local,offers=fixture.OFFERS+"。每班 30 分钟")
        self.assertEqual(self.writes,["noodles","work"])

    async def test_due_reminders_and_moving_do_not_start_work(self):
        await self.promise()
        await self.slot(extras={"fishworld_due_p0":True})
        def moving(e):
            route=e.get_extra(action.KEY)["memory"].checks.route
            route.seen,route.eta=self.clock,self.clock+600
        e,q=await self.slot(before=moving)
        self.assertTrue(action.is_local(await self.perform((e,q),"work",repeat_for="决定现在上班")))
        await self.slot("11:36",place="步行去图书馆的路上，11:50 到")
        self.assertEqual(self.writes,["noodles"])

    async def test_dropping_the_promise_is_an_explicit_choice(self):
        await self.promise()
        self.plan("12:00")
        e,_=await self.slot()
        row=self.fish.current_intention(e)
        await self.answer(e,"",dict(op="clear",id=row["id"]))
        self.assertIsNone(self.fish.current_intention(e))
        self.fish.store.data["world_plans"]=[]
        await self.slot("11:36")
        self.assertEqual(self.writes,["noodles"])

    async def lose(self):
        await self.promise()
        self.lost=True
        e,_=await self.slot()
        self.assertTrue(self.fish.current_intention(e)["attempted"])
        self.fish.store=StateStore(self.fish.path,self.clock)
        del self.plugin.world_action_memory
        self.world.call_tool_with_reconnect=AsyncMock(side_effect=AssertionError("replay"))

    async def test_lost_after_acceptance_reconciles_current_job_after_restart(self):
        await self.lose()
        e,q=await self.slot("11:36",task="在老街面馆打零工（12:31 下班；处理了 0 件活，没顾上 0 件）",offers="")
        self.assertIsNone(self.fish.current_intention(e))
        self.assertIn("确认在岗",q.system_prompt)
        self.assertNotIn("工资",q.system_prompt)
        self.assertEqual(self.writes,["noodles","work"])
        self.world.call_tool_with_reconnect.assert_not_awaited()

    async def test_lost_before_acceptance_no_replay_even_after_fresh_idle(self):
        await self.lose()
        e,_=await self.slot()
        self.assertTrue(self.fish.current_intention(e)["attempted"])
        e,q=await self.slot("11:36")
        self.assertIsNone(self.fish.current_intention(e))
        self.assertIn("可上班次数未变",q.system_prompt)
        self.assertTrue(action.is_local(await self.perform((e,q),"work",repeat_for="再试")))
        await self.slot("11:41")
        self.assertEqual(self.writes,["noodles","work"])
        self.world.call_tool_with_reconnect.assert_not_awaited()

    async def test_unknown_is_not_rejection_or_permission_to_resubmit(self):
        await self.lose()
        stale=self.snapshot(place=fixture.PLACE,extra=fixture.OFFERS)
        for kwargs in [dict(snapshot=stale),dict(offers=""),dict(offers=fixture.OFFERS.replace("3 班","2 班")),
                       dict(offers="> 在做：在老街面馆打零工（12:31 下班）")]:
            e,_=await self.slot("11:36",**kwargs)
            self.assertTrue(self.fish.current_intention(e)["attempted"])
        self.assertEqual(self.writes,["noodles","work"])

    async def test_plan_changed_while_reserving(self):
        await self.promise()
        reserve=self.fish.change_meal_shift
        async def change(*args,**kwargs):
            ok=await reserve(*args,**kwargs)
            if kwargs.get("reserve"):
                self.plan("12:00")
            return ok
        self.fish.change_meal_shift=change
        e,_=await self.slot()
        self.assertFalse(self.fish.current_intention(e)["attempted"])
        self.assertEqual(self.writes,["noodles"])

    async def test_cancellation_while_reserving_wins(self):
        await self.promise()
        reserve=self.fish.change_meal_shift
        async def change(event,row,**kwargs):
            ok=await reserve(event,row,**kwargs)
            if kwargs.get("reserve"):
                await reserve(event,self.fish.current_intention(event))
            return ok
        self.fish.change_meal_shift=change
        e,_=await self.slot()
        self.assertIsNone(self.fish.current_intention(e))
        self.assertEqual(self.writes,["noodles"])

    async def test_delayed_done_must_match_place_and_times(self):
        await self.lose()
        def late(text):
            receipt=dict(self.done("12:31"),text=text)
            return dict(extras={"fishworld_completion_signals":[receipt]},offers="")
        text="下班了：在老街面馆打零工（11:31–12:31），处理了 4 件活"
        for wrong in [text.replace("老街","其他"),text.replace("11:31","11:00"),text+"，任务中断"]:
            e,_=await self.slot("12:36",**late(wrong))
            self.assertTrue(self.fish.current_intention(e)["attempted"])
        e,q=await self.slot("12:36",**late(text))
        self.assertIsNone(self.fish.current_intention(e))
        self.assertIn("下班回执",q.system_prompt)
        self.assertEqual(self.writes,["noodles","work"])

    def test_midnight_quota_reset_is_not_evidence_and_next_day_can_conflict(self):
        attempted=plans.parse_time("2026-12-31 23:50")
        self.clock=plans.parse_time("2027-01-01 00:03")
        row=dict(after=dict(place=fixture.PLACE),at=attempted-600,attempted_at=attempted,remaining=3)
        view=action.ActivityView()
        raw=self.snapshot(place=fixture.PLACE,extra=fixture.OFFERS)
        self.assertTrue(view.snapshot(raw,self.clock))
        self.assertFalse(action.shift_work.recheck(row,raw,view,self.clock))
        note=action.shift_work.conflict(raw,fixture.PLACE,attempted,{},[],[(self.clock,"图书馆")],[])
        self.assertIn("01-01 00:03",note)

    async def test_expired_plan_and_untriggered_event_are_not_deadlines(self):
        await self.promise()
        self.plan("11:20",until="11:25")
        event_plan=plans.build_plan(dict(title="读完后再看",intent="看看",event=dict(kind="done",label="读书")),
                                    self.clock,self.clock,[dict(tool="world_now",complete=True,result="读书")])
        self.fish.store.data["world_plans"].append(event_plan)
        await self.slot()
        self.assertEqual(self.writes,["noodles","work"])

    async def test_definitive_refusal_can_be_reconsidered_on_a_later_turn(self):
        await self.promise()
        async def refuse(name,arguments,read_timeout_seconds):
            self.writes.append(arguments["id"])
            return native.result("[E_RULE] 人手够了。",err=True)
        self.world.call_tool=refuse
        e,_=await self.slot()
        self.assertFalse(self.fish.current_intention(e)["attempted"])
        self.assertNotIn("remaining",self.fish.current_intention(e))
        self.world.call_tool=self.one_call
        await self.slot("11:36")
        self.assertEqual(self.writes,["noodles","work","work"])


if __name__=="__main__":
    main(argv=[__file__])
