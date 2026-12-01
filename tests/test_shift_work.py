"""Native task IDs are per incident, even across a reboot or competing turns."""
import asyncio
from unittest import IsolatedAsyncioTestCase, main

import test_autonomous_actions as harness
from data.plugins.dafeiyu_dialogue import action_continuity as action, shift_work


class ShiftWork(IsolatedAsyncioTestCase):
    setUp=harness.Actions.setUp
    turn=harness.Actions.turn
    call=harness.Actions.call
    snapshot=harness.Actions.snapshot

    def job(self, minute, handled, offer="热狗烤糊了", notice=""):
        hour, minute_num=map(int,minute.split(":"))
        self.clock=self.start.replace(hour=hour,minute=minute_num).timestamp()
        self.world.clock=minute
        self.world.place="便利店"
        self.world.do_result="好的，你处理了这件活。"
        shift=lambda n:f"在便利店打零工（18:37 下班；处理了 {n} 件活，没顾上 0 件）"
        self.world.running=shift(handled+1)
        block=("班上有活："+offer+"\n· 第一种处理 task-1\n· 第二种处理 task-2") if offer else ""
        e,q=self.turn(body=self.snapshot(shift(handled),place="便利店",extra=block))
        if notice:
            e.set_extra("fishworld_mood_events",[{"kind":"work","id":notice}])
        return e,q

    async def test_one_alternative_and_new_incident_after_restart(self):
        e,q=self.job("17:54",1,notice="work-a")
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="task-1")))
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="task-2")))
        del self.plugin.world_action_memory
        e,q=self.job("17:54",1,notice="work-a")
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="task-2")))
        e,q=self.job("17:55",2,offer="",notice="")
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="task-1")))
        e,q=self.job("18:10",2,offer="酸奶",notice="work-b")
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="task-1")))
        self.assertEqual([args["id"] for _,args in self.world.calls],["task-1","task-1"])

    async def test_concurrent_alternatives_and_successive_identical_jobs(self):
        first=self.job("17:54",1)
        other=self.job("17:54",1)
        replies=await asyncio.gather(self.call(*first,"world_do",id="task-2"),
                                     self.call(*other,"world_do",id="task-1"))
        self.assertEqual(sum(action.is_local(reply) for reply in replies),1)
        # No timer: as soon as the native counter advances, even an identical
        # job with the same two options can be processed.
        e,q=self.job("17:54",2)
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="task-2")))
        self.assertEqual(len(self.world.calls),2)

    async def test_unconfirmed_native_output_and_other_binding_do_not_close_a_job(self):
        e,q=self.job("17:54",1,notice="a")
        self.world.do_result="[E_RULE] 选项暂时不可用。"
        await self.call(e,q,"world_do",id="task-1")
        self.world.do_result="暂未收到处理结果。"
        await self.call(e,q,"world_do",id="task-2")
        self.world.do_result="好的，你处理了这件活。"
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="task-1")))
        self.state["key_hash"]="other"
        e,q=self.job("17:54",1,notice="a")
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="task-1")))
        self.assertEqual(len(self.world.calls),4)

    async def test_notification_without_menu_and_request_ids(self):
        tool=self.tools.get_tool("world_do")
        tool.parameters["properties"]["request_id"]={"type":"string"}
        self.world.running="在便利店打零工（09:27 下班；处理了 1 件活，没顾上 0 件）"
        self.world.do_result="好的，你处理了这件活。"
        def notify(job):
            e,q=self.turn()
            e.set_extra("fishworld_mood_events",[{"kind":"work","id":job}])
            return e,q
        e,q=notify("first")
        await self.call(e,q,"world_do",id="task-1",request_id="explicit")
        self.assertEqual(self.world.calls[-1][1]["request_id"],"explicit")
        e,q=notify("first")
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="task-2")))
        e,q=notify("next")
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="task-1")))
        self.assertTrue(self.world.calls[-1][1]["request_id"].startswith("shift-"))

    def test_counter_includes_missed_work_and_distinguishes_nights(self):
        raw="在做：在便利店打零工（00:20 下班；处理了 1 件活，没顾上 1 件）\n班上有活：暂无"
        late=self.start.replace(hour=23,minute=57).timestamp()
        view=shift_work.WorkView.from_now(raw,late)
        self.assertEqual((view.step,view.offer),(2,""))
        self.assertEqual(view.shift,shift_work.WorkView.from_now(raw,late+600).shift)
        self.assertNotEqual(view.shift,shift_work.WorkView.from_now(raw,late+86400).shift)


if __name__=="__main__":
    main()
