"""Synthetic native casts, cursor commits, restarts and autonomous decisions."""
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import test_fishing_wait as rig
from astrbot.core.provider.entities import ProviderRequest
from astrbot_plugin_fishworld import commitments, core, fishing_history as history, growth_actions


NOW = datetime(2026,12,31,23,58,tzinfo=core.BEIJING).timestamp()
WIN = "钓鱼：你钓上来两条青鳞鱼（得到 2 条青鳞鱼）"
MISS = "钓鱼：浮漂动了，收竿时钩上空空的"
SOUTH, NORTH = "海边·南湾","海边·北堤"


def done(at, text=WIN):
    return dict(kind="done",text=text,t=int(at*1000))


class Cursor(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=core.StateStore(Path(tmp.name)/"state.json",NOW)
        self.state=self.store.data
        self.state.update(binding=dict(umo="test:FriendMessage:77",sender_id="77",session_id="77",self_id="55",
                                       platform_id="test",group_id="",message_type="FriendMessage"),key_hash="a"*64,cursor="start")
        self.state["growth_actions"]=growth_actions.bound_ledger(self.state,NOW-40*86400)

    def cast(self, at=NOW, place=SOUTH, bait="活虾饵",epoch=3):
        facts=history.conditions(self.state,epoch,rig.CAST.replace("活虾饵",bait),place,at)
        self.state["fishing"]=dict(scope=[self.state["binding"]["umo"],self.state["key_hash"]],
                                   at=at,check=at+240,conditions=facts)

    def feed(self,*items,now=NOW+240,enabled=()):
        return self.store.ingest(dict(cursor="next",items=list(items)),set(enabled),now)

    def view(self,now=NOW+240,place=SOUTH,epoch=3):
        return history.reference(self.state,epoch,now,place)

    def test_midnight_uses_cast_date_and_time_not_poll_or_finish(self):
        self.cast()
        self.feed(done(NOW+175))
        self.store.roll_day(NOW+240)
        self.assertIn("20–24时",self.view())
        self.assertIn("2026-12-31",self.view())
        self.assertIn("1天1竿，有鱼1，空竿0",self.view())
        self.assertNotIn("青鳞鱼",self.view())
        self.assertNotIn("2027-01-01",self.view())
        self.assertFalse(self.view(now=NOW+30*86400))

    def test_replayed_result_and_failed_commit_do_not_add_a_second_sample(self):
        self.cast()
        before=self.store.serialize()
        item=done(NOW+180)
        with patch.object(self.store,"save",side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                self.feed(item,enabled={"done"})
        self.assertEqual(self.store.serialize(),before)
        self.assertEqual(self.feed(item,item,enabled={"done"}),1)
        self.assertEqual(len(self.state["pending"]),1)
        self.store.consume(self.state["pending"])
        self.feed(item)
        self.cast()
        self.feed(dict(item,wake=True))
        self.assertIn("1天1竿",self.view())
        # The inbox fingerprint ignores the wake flag. Changed display time has
        # a new fingerprint but cannot teach the same cast twice either.
        self.assertIn("fishing",self.state)
        self.feed(dict(item,time="显示时间改变"))
        self.assertNotIn("fishing",self.state)
        self.assertIn("1天1竿",self.view())

    def test_misses_are_distinct_from_bycatch_ambiguous_and_interrupted(self):
        for text in ("钓鱼结束了","钓鱼失败了","你主动放弃了钓鱼","钓鱼：提前收竿，没钓到鱼",
                     "钓鱼：只钓上来一缕海草","钓鱼：可能钓到了一条鱼","钓鱼：朋友说空竿",
                     "钓鱼：上次钓到一条鲈鱼","钓鱼：并非空竿"):
            self.cast()
            self.feed(done(NOW+60,text))
            self.assertFalse(self.view(),text)
        self.cast()
        self.feed(done(NOW+120),done(NOW+121,MISS))
        self.assertFalse(self.view())
        self.cast()
        self.feed(done(NOW+180,"钓鱼：钓到0条鱼"))
        self.assertIn("有鱼0，空竿1",self.view())

    def test_baseline_foreign_unpaired_stale_or_future_cannot_teach(self):
        self.state["cursor"]=""
        self.cast()
        self.feed(done(NOW+200))
        self.assertFalse(self.view())
        item=done(NOW+1)
        self.feed(done(NOW),dict(item,kind="message"),dict(item,**{"from":"other"}),dict(item,extra="not native"),
                  done(NOW+241),done(NOW+400))
        self.assertFalse(self.view())
        self.cast()
        self.feed(done(NOW+320),now=NOW+330)
        self.assertFalse(self.view(now=NOW+330))
        self.state.pop("fishing",None)
        self.feed(done(NOW+180))
        self.assertFalse(self.view())

    def test_legacy_cast_and_unobserved_conditions_never_inherit_identity_or_bait(self):
        self.cast()
        self.state["fishing"].pop("conditions")
        self.feed(done(NOW+120))
        self.assertFalse(self.view())
        self.cast(place="去海边·南湾的路上",bait="菜单备注")
        self.feed(done(NOW+130,MISS))
        self.assertIn("地点未知",self.view())
        self.assertIn("鱼饵未知",self.view())
        self.assertNotIn("菜单备注",self.store.serialize())
        self.assertFalse(self.view(epoch=4))
        self.state["binding"]["self_id"]="66"
        self.assertFalse(self.view())

    def test_equal_conditions_count_days_and_rods_never_units_or_daily_growth_tags(self):
        for i,text in enumerate((WIN,MISS,WIN)):
            start=NOW-86400*(2-i)
            self.cast(start)
            self.feed(done(start+60,text),now=start+90)
        self.assertIn("3天3竿，有鱼2，空竿1",self.view())
        self.assertNotIn("%",self.view())
        self.assertIn("样本有限",self.view())

    def test_rollback_cannot_discard_newer_rows_and_new_epoch_starts_clean(self):
        self.cast()
        self.feed(done(NOW+30))
        self.cast(NOW-900)
        self.feed(done(NOW-810,MISS),now=NOW-800)
        self.assertFalse(self.view(now=NOW-800))
        self.assertIn("有鱼1，空竿0",self.view())
        self.cast(NOW+300,epoch=4)
        self.feed(done(NOW+450,MISS),now=NOW+460)
        self.assertIn("有鱼0，空竿1",self.view(now=NOW+460,epoch=4))
        self.assertFalse(self.view(now=NOW+460))

    def test_rebinding_during_wait_and_malformed_stored_rows_cannot_cross_context(self):
        self.cast()
        self.state["binding"]["self_id"]="66"
        self.feed(done(NOW+170,MISS))
        self.assertNotIn(history.KEY,self.state["growth_actions"])
        self.state["binding"]["self_id"]="55"
        self.cast()
        self.feed(done(NOW+160))
        rows=self.state["growth_actions"][history.KEY]["rows"]
        start,end,_,_,_=rows[0]
        rows[:0]=[None,[],[start,end,"不可信字段","鱼饵",True],[start,end,SOUTH,["x"],False],
                  [start,end,SOUTH,"鱼饵",1],[start,end+900000,SOUTH,"鱼饵",False]]
        self.assertIn("1天1竿，有鱼1，空竿0",self.view())
        self.assertNotIn("不可信",self.view())
        self.assertNotIn(history.KEY,growth_actions.public_view(self.state,NOW+240))

    def test_comparisons_prefer_changing_one_condition_over_cherry_picking_wins(self):
        for delta,place,bait,text in ((-86400,SOUTH,"鱼饵",MISS),(-81000,SOUTH,"活虾饵",MISS),
                                       (-70000,NORTH,"鱼饵",WIN),(-2000,NORTH,"活虾饵",MISS),
                                       (-900,NORTH,"面饵",WIN),(0,SOUTH,"活虾饵",WIN)):
            self.cast(NOW+delta,place,bait)
            self.feed(done(NOW+delta+80,text),now=NOW+delta+100)
        view=self.view(now=NOW+100)
        self.assertIn("4/6组",view)
        self.assertIn("海边·南湾 · 20–24时 · 鱼饵",view)
        self.assertIn("海边·北堤 · 20–24时 · 活虾饵",view)
        self.assertIn("海边·南湾 · 00–04时 · 活虾饵",view)
        self.assertNotIn("面饵",view)


class NativeDecision(unittest.IsolatedAsyncioTestCase):
    setUp=rig.FishingWait.setUp
    bind=rig.FishingWait.bind
    load=rig.FishingWait.load
    action=rig.FishingWait.action
    finish=rig.FishingWait.finish
    call=rig.FishingWait.call

    async def read_world(self,*args,**kwargs):
        result=await rig.FishingWait.read_world(self,*args,**kwargs)
        result.content[0].text=result.content[0].text.replace("你在：家","你在："+self.here)
        return result

    async def asyncSetUp(self):
        self.here=SOUTH
        self.direct=await self.bind()
        self.activity="空闲"
        await self.plugin.check()
        self.wake,=self.events
        self.heartbeat=await self.request_for(self.wake)

    async def request_for(self,event,epoch=3):
        event.set_extra("dafeiyu_context_epoch",epoch)
        req=ProviderRequest(prompt=event.message_str,func_tool=self.tools,system_prompt="")
        reads=len(self.calls)
        await self.plugin.on_request(event,req)
        await self.dialogue.prefetch_world_now(event,req)
        await self.plugin.heartbeat_admit(event,req)
        self.assertFalse(event.is_stopped())
        self.assertEqual(len(self.calls),reads)
        self.request=req
        return req

    async def round_trip(self,text,receipt=rig.CAST,*,epoch=3):
        await self.action(self.wake,"world_do",{"id":"cast-bait-plain"},receipt)
        await self.finish(self.wake,{})
        self.feed.items=[done(self.now+170,text)]
        self.now+=300
        await self.plugin.check()
        self.assertIsNot(self.events[-1],self.wake)
        self.wake=self.events[-1]
        self.heartbeat=await self.request_for(self.wake,epoch)
        return self.heartbeat.system_prompt

    async def test_native_only_without_learning_is_separate_and_cannot_replace_versioned_history(self):
        self.wake.set_extra("dafeiyu_context_epoch",None)
        view=await self.round_trip(WIN,epoch=None)
        self.assertIn("1天1竿，有鱼1，空竿0",view)
        self.wake.set_extra("dafeiyu_context_epoch",0)
        view=await self.round_trip(MISS,epoch=0)
        self.assertIn("1天1竿，有鱼0，空竿1",view)
        self.wake.set_extra("dafeiyu_context_epoch",None)
        view=await self.round_trip(WIN,epoch=None)
        self.assertNotIn("自己的钓鱼记录",view)
        self.assertIn("1天1竿，有鱼0，空竿1",history.reference(self.plugin.store.data,0,self.now,SOUTH))

    async def test_receipt_over_request_same_day_reload_and_no_extra_actions(self):
        self.assertNotIn("自己的钓鱼记录",self.request.system_prompt)
        view=await self.round_trip(WIN)
        self.assertIn("海边·南湾 · 12–16时 · 活虾饵",view)
        self.assertIn("1天1竿，有鱼1，空竿0",view)
        view=await self.round_trip(MISS)
        self.assertIn("1天2竿，有鱼1，空竿1",view)
        self.assertEqual(view.count("自己的钓鱼记录"),1)
        self.assertEqual(self.action_client.call_tool_with_reconnect.await_count,2)
        state=self.load().store.data
        self.assertIn("1天2竿",history.reference(state,3,self.now,SOUTH))
        self.assertNotIn("青鳞鱼",json.dumps(state["growth_actions"][history.KEY],ensure_ascii=False))
        self.qq_send.assert_not_awaited()

    async def test_no_unrelated_prompt_but_an_outing_plan_helps_before_departure(self):
        self.here="家"
        view=await self.round_trip(MISS)
        self.assertNotIn("自己的钓鱼记录",view)
        await self.finish(self.wake,{})
        state=self.plugin.store.data
        self.assertTrue(commitments.create(state,3,commitments.note_steps("去钓鱼"),self.now,dict(turn="test")))
        self.now+=300
        await self.plugin.check()
        req=await self.request_for(self.events[-1])
        self.assertIn("自己的钓鱼记录",req.system_prompt)
        direct=await rig.FishingWait.private(self)
        self.assertNotIn("自己的钓鱼记录",direct.system_prompt)
        self.qq_send.assert_not_awaited()

    async def test_stale_place_does_not_follow_the_fish_and_footer_beats_old_view(self):
        view=await self.round_trip(WIN,rig.CAST+"\n—— 现在 12:00 · 在海边·北堤")
        self.assertIn("海边·北堤 · 12–16时 · 活虾饵",view)
        self.now+=100
        view=await self.round_trip(MISS,"好的，你在礁石上甩出了一竿。（鱼友提到活虾饵）")
        self.assertIn("地点未知 · 12–16时 · 鱼饵未知",view)

    async def test_manual_urgent_unbound_and_private_turns_do_not_get_prior_results(self):
        await self.round_trip(WIN)
        for flag in ("fishworld_due_p0","fishworld_manual_wake","fishworld_manual_test",
                     "dafeiyu_public_privacy","dafeiyu_semantic_forgetting","fishworld_peer_notifications"):
            self.wake.set_extra(flag,True)
            req=ProviderRequest(prompt="",func_tool=self.tools,system_prompt="")
            self.plugin.fishing.attach(self.wake,req)
            self.assertFalse(req.system_prompt,flag)
            self.wake.set_extra(flag,None)
        self.direct.set_extra("dafeiyu_context_epoch",3)
        req=await rig.FishingWait.private(self)
        self.assertNotIn("自己的钓鱼记录",req.system_prompt)
        for epoch in (None,False,4):
            self.wake.set_extra("dafeiyu_context_epoch",epoch)
            req=ProviderRequest(prompt="",func_tool=self.tools,system_prompt="")
            self.plugin.fishing.attach(self.wake,req)
            self.assertFalse(req.system_prompt)

    async def test_observed_activity_after_lost_receipt_only_arms_the_timer(self):
        note=rig.receipt("现状确认正在钓鱼",_meta={"dafeiyu_local_action_notice":True})
        self.action_client.call_tool_with_reconnect.return_value=note
        self.wake.set_extra("dafeiyu_observed_cast",(note,self.plugin.follow_scope(self.wake)))
        await self.call(self.heartbeat)
        state=self.plugin.store.data
        self.assertIn("fishing",state)
        self.assertNotIn("conditions",state["fishing"])
        self.plugin.store.ingest(dict(cursor="ok",items=[done(self.now+100)]),set(),self.now+105)
        self.assertNotIn(history.KEY,state["growth_actions"])

    async def test_departing_invalidates_snapshot_without_a_new_read(self):
        self.action_client.call_tool_with_reconnect.return_value=rig.receipt("好的。出发：步行去北堤。")
        await self.call(self.heartbeat,"world_go",place="north",by="walk")
        self.action_client.call_tool_with_reconnect.return_value=rig.receipt()
        reads=len(self.calls)
        await self.call(self.heartbeat)
        self.assertEqual(len(self.calls),reads)
        self.assertEqual(self.plugin.store.data["fishing"]["conditions"]["place"],"")


if __name__=="__main__":
    unittest.main(argv=[__file__])
