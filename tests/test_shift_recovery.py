"""Exercise the native work tool with reused option numbers and lost responses."""
from unittest import IsolatedAsyncioTestCase, main

import test_shift_work as base
from data.plugins.dafeiyu_dialogue import action_continuity as action, world_attempts


class Recovery(IsolatedAsyncioTestCase):
    turn=base.ShiftWork.turn
    snapshot=base.ShiftWork.snapshot
    call=base.ShiftWork.call

    def setUp(self):
        base.ShiftWork.setUp(self)
        self.world.place="浪花汉堡"
        self.world.call_tool_with_reconnect=self.send
        self.props=self.tools.get_tool("world_do").parameters["properties"]
        self.props["request_id"]={"type":"string"}
        self.writes=[]
        self.reads=0
        self.failures=1
        self.effect=""

    def job(self,at="12:46",handled=1,missed=0,due="12:56",end="13:28",notice="a",menu=True):
        self.clock=self.start.replace(hour=int(at[:2]),minute=int(at[3:]),second=8).timestamp()
        self.world.clock=at
        label=lambda n:f"在浪花汉堡打零工（{end} 下班；处理了 {n} 件活，没顾上 {missed} 件）"
        self.world.running=label(handled+1)
        choices=f"班上有活（{due} 前处理，没处理扣 6 贝；world_do 填 task- 加编号）：有位客人在等\n· task-1 去看看\n· task-2 招呼同事"
        self.current=self.snapshot(label(handled),place=self.world.place,extra=choices)
        self.advanced=self.snapshot(label(handled+1),place=self.world.place)
        e,q=self.turn(body=self.current if menu else None)
        if notice:e.set_extra("fishworld_mood_events",[{"kind":"work","id":notice}])
        return e,q

    async def send(self,tool_name,arguments,read_timeout_seconds):
        if tool_name=="world_now":
            self.reads+=1
            self.assertEqual(arguments,{"full":True})
            raw=self.current
            if self.effect=="offline":raise TimeoutError()
            if self.effect=="progress":raw=self.advanced
            if self.effect=="expired":self.clock+=600
            if self.effect=="rebound":self.state["key_hash"]="a-different-world"
            if self.effect=="new":raw=raw.replace("12:56 前处理","13:06 前处理")
            if self.effect=="changed":raw=raw.replace("task-1","task-3")
            return base.harness.native.result(raw)
        self.assertEqual(tool_name,"world_do")
        self.writes.append(dict(arguments))
        if self.failures:
            self.failures-=1
            if self.effect=="error":return base.harness.native.result("error: Timed out while waiting for response")
            raise TimeoutError()
        return base.harness.native.result("好的，你处理了这件活。"+self.world.footer())

    async def choose(self,pair,code="task-1",**kwargs):
        return await self.call(*pair,"world_do",id=code,**kwargs)

    async def test_same_open_job_reuses_one_native_request_id_and_no_other_choice(self):
        pair=self.job()
        self.assertFalse(action.is_local(await self.choose(pair)))
        self.assertEqual(self.reads,1)
        self.assertEqual(len(self.writes),2)
        self.assertEqual(self.writes[0],self.writes[1])
        self.assertTrue(self.writes[0]["request_id"].startswith("shift-"))
        self.assertTrue(action.is_local(await self.choose(pair,"task-2")))
        self.assertFalse(self.plugin.world_action_memory.attempts.pending)

    async def test_error_reply_and_explicit_id(self):
        self.effect="error"
        self.assertFalse(action.is_local(await self.choose(self.job(),request_id="original")))
        self.assertEqual(self.writes,[{"id":"task-1","request_id":"original"}]*2)

    async def test_same_option_after_miss_and_next_shift_after_restart(self):
        self.effect="offline"
        self.assertTrue(action.is_local(await self.choose(self.job())))
        self.effect=""
        self.assertFalse(action.is_local(await self.choose(self.job("13:00",1,1,"13:10",notice="b"),"task-2")))
        self.assertFalse(action.is_local(await self.choose(self.job("13:15",2,1,"13:25",notice="c"))))
        del self.plugin.world_action_memory
        self.assertFalse(action.is_local(await self.choose(self.job("14:09",0,0,"14:19","15:05","d"))))
        self.assertFalse(action.is_local(await self.choose(self.job("14:21",1,0,"14:31","15:05","e"))))
        self.assertEqual([w["id"] for w in self.writes],["task-1","task-2","task-1","task-1","task-1"])
        self.assertEqual(len({w["request_id"] for w in self.writes}),5)

    async def test_second_lost_response_prevents_alternative_or_repeat_after_restart(self):
        self.failures=2
        self.assertTrue(action.is_local(await self.choose(self.job())))
        self.assertEqual((self.reads,len(self.writes)),(2,2))
        del self.plugin.world_action_memory
        self.assertTrue(action.is_local(await self.choose(self.job(),"task-2",repeat_for="换个办法")))
        self.assertTrue(action.is_local(await self.choose(self.job(notice=""),request_id="different")))
        self.assertEqual(len(self.writes),2)

    async def test_counters_supersede_identical_options_without_notice(self):
        self.effect="offline"
        self.assertTrue(action.is_local(await self.choose(self.job(notice=""))))
        self.assertFalse(action.is_local(await self.choose(self.job("12:49",2,0,"12:59",notice=""))))
        self.assertNotEqual(self.writes[0]["request_id"],self.writes[1]["request_id"])

    async def test_old_option_marker_retires_without_touching_other_operations(self):
        self.job("14:09",0,0,"14:19","15:05","d")
        attempts=self.plugin.world_action_memory.attempts
        old=world_attempts._operation("world_do",{"id":"task-1"})
        unrelated=world_attempts._operation("world_do",{"id":"throw-potato"})
        for key in (old,unrelated):attempts.record(key,self.clock-4900)
        del self.plugin.world_action_memory
        self.failures=0
        self.assertFalse(action.is_local(await self.choose(self.job("14:09",0,0,"14:19","15:05","d"))))
        self.assertEqual(set(self.plugin.world_action_memory.attempts.pending),{unrelated})

    async def test_recent_legacy_marker_cannot_be_bypassed_with_a_different_option(self):
        pair=self.job()
        mem=self.plugin.world_action_memory
        mem.attempts.record(world_attempts._operation("world_do",{"id":"task-1"}),self.clock-30)
        self.assertTrue(action.is_local(await self.choose(pair,"task-2")))
        self.assertFalse(self.writes)

    async def test_notice_only_obtains_live_menu_before_recovery(self):
        self.assertFalse(action.is_local(await self.choose(self.job(menu=False))))
        self.assertEqual((self.reads,len(self.writes)),(2,2))
        self.assertEqual(self.writes[0],self.writes[1])

    async def test_progress_already_advanced_cannot_answer_next_incident(self):
        self.effect="progress"
        result=await self.choose(self.job())
        self.assertTrue(action.is_local(result))
        self.assertIn("进度",action.raw_text(result))
        self.assertEqual(len(self.writes),1)

    async def test_no_retry_without_native_idempotency(self):
        del self.props["request_id"]
        self.assertTrue(action.is_local(await self.choose(self.job())))
        self.assertEqual(self.writes,[{"id":"task-1"}])
        self.assertEqual(self.reads,1)

    async def test_expired_replaced_rebound_or_unreadable_menu_stops_recovery(self):
        for effect in ("expired","new","changed","offline","rebound"):
            with self.subTest(effect=effect):
                self.effect=effect
                self.state["key_hash"]=effect
                self.failures=1
                prior=len(self.writes)
                self.assertTrue(action.is_local(await self.choose(self.job())))
                self.assertEqual(len(self.writes),prior+1)

    async def test_invalid_option_and_expired_menu_never_submit(self):
        self.assertTrue(action.is_local(await self.choose(self.job(),"task-3")))
        self.assertTrue(action.is_local(await self.choose(self.job(due="12:46"))))
        self.assertFalse(self.writes)


if __name__=="__main__":main()
