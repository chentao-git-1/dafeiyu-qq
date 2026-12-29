"""Replay a departure on a busy FishWorld client, with no network or chat traffic."""
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, patch

import test_departure_bag as bag
from data.plugins.astrbot_plugin_fishworld import city_mail
from data.plugins.dafeiyu_dialogue import home_tidy, action_continuity as action


class Traffic(IsolatedAsyncioTestCase):
    call=bag.Departure.call
    home_turn=bag.Departure.home_turn
    no_replay=bag.Departure.no_replay
    ids=bag.Departure.ids
    snapshot=bag.Departure.snapshot
    send=bag.Departure.send
    trip=bag.Departure.trip

    def setUp(self):
        bag.Departure.setUp(self)
        self.state.update(cursor="ok",paused=False)
        self.tick=100.0
        self.enterContext(patch.object(city_mail,"monotonic",lambda:self.tick))
        self.fish=NS(store=NS(data=self.state),config={},storage_error=False,resident_link=None,
                     watch_key_matches=lambda:True,_settings=lambda:dict(mode="agent",heartbeat_enabled=True))
        self.bridge=city_mail.ToolMail(self.fish)
        self.native=self.world.call_tool_with_reconnect
        self.bridge.sync(self.state["binding"],self.world)
        self.addCleanup(self.bridge.unbind)
        self.traffic=self.bridge.traffic
        self.assertIs(home_tidy.recent_calls(self.tools.get_tool("world_do")),self.traffic)

    async def test_departure_after_location_lookups_preserves_all_eight_kind_and_ride(self):
        for _ in range(5):
            await self.world.call_tool_with_reconnect(tool_name="world_now",arguments={"full":True},read_timeout_seconds=4)
        self.tick+=6
        await self.trip(private=True)
        self.assertEqual(self.plugin.review_stats["storage_leave"],8)
        self.assertEqual(len(self.actions),25)
        self.assertFalse([x for x in self.ids() if x.startswith("fridge-")])
        self.assertEqual(self.visits,["客厅"])
        self.assertEqual(len(self.trips),1)
        self.assertEqual(self.traffic.remaining(30),5)

    async def test_no_allowance_still_passes_through_ride_and_speech(self):
        for _ in range(25):self.traffic.record()
        await self.trip()
        self.assertEqual(self.actions,["world_go"])
        self.assertFalse(self.mutations)
        e,q=self.home_turn()
        await self.call(e,q,"world_say",fish="#321",text="雨停啦。")
        self.assertEqual(self.actions,["world_go","world_say"])

    async def test_city_limit_is_not_a_permanent_freeze(self):
        self.traffic.response("[E_RATE] 调得太快了，每分钟最多 30 次，54 秒后再调")
        self.assertEqual(self.traffic.remaining(25),0)
        self.tick+=53
        self.assertEqual(self.traffic.remaining(25),0)
        self.tick+=1
        self.assertEqual(self.traffic.remaining(25),25)
        await self.trip()
        self.assertEqual(self.plugin.review_stats["storage_leave"],8)

    async def test_read_window_spans_turns_and_expires_by_timestamp(self):
        for _ in range(9):self.traffic.record()
        self.tick+=19
        for _ in range(15):self.traffic.record()
        self.assertEqual(self.traffic.remaining(25),1)
        self.tick+=41
        self.assertEqual(self.traffic.remaining(25),10)
        self.tick+=19
        self.assertEqual(self.traffic.remaining(25),25)

    async def test_concurrent_consumer_stops_housekeeping_only(self):
        def activity(_):
            for _ in range(19):self.traffic.record()
        self.hook=activity
        await self.trip()
        self.assertEqual(self.ids(),["leave-cat-food"])
        self.assertEqual(len(self.trips),1)
        self.assertEqual(self.plugin.review_stats["storage_budget"],1)

    async def test_call_once_accounts_for_unwrapped_writes_exactly_once(self):
        session=NS(call_tool=AsyncMock(return_value=bag.home.base.native.result("好的。")))
        self.world.session=session
        ctx=NS(tool_call_timeout=9)
        tool=self.tools.get_tool("world_do")
        await action.call_once(tool,ctx,{"id":"test"})
        session.call_tool.assert_awaited_once()
        self.assertEqual(self.traffic.remaining(25),24)
        session.call_tool.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):await action.call_once(tool,ctx,{"id":"test"})
        self.assertEqual(self.traffic.remaining(25),23)

    async def test_nested_speech_or_non_world_calls_cannot_set_backoff(self):
        self.traffic.response("好的。\n> [E_RATE] 59 秒后再调")
        self.assertEqual(self.traffic.remaining(25),25)
        self.bridge.unbind()
        self.assertIs(self.world.call_tool_with_reconnect,self.native)
        self.assertIsNone(home_tidy.recent_calls(self.tools.get_tool("world_do")))

    async def check_kitchen(self):
        self.room="厨房"
        self.world.place="家 · 厨房"
        e,q=self.home_turn()
        turn=e.get_extra(action.KEY)
        ctx=bag.home.base.ContextWrapper(context=NS(event=e),tool_call_timeout=8)
        await home_tidy.prepare(self.plugin,e,turn,ctx,{},food_only=True)
        return turn["memory"]

    async def test_unchanged_rejected_ingredient_is_not_retried_next_minute(self):
        self.overrides["fridge-dried-noodles"]="[E_RULE] 这件不能冷藏"
        mem=await self.check_kitchen()
        self.assertIn("fridge-dried-noodles",mem.fridge_refusals)
        self.assertIn("fridge-flour",self.ids())
        self.tick+=70
        await self.check_kitchen()
        self.assertEqual(self.ids().count("fridge-dried-noodles"),1)
        self.assertFalse(any(x.startswith("throw-") for x in self.ids()))

    async def test_changed_inventory_can_be_rechecked_without_waiting(self):
        self.overrides["fridge-dried-noodles"]="[E_RULE] 数量不够"
        await self.check_kitchen()
        self.tick+=61
        self.stock=self.stock.replace("挂面 dried-noodles 3 把","挂面 dried-noodles 2 把")
        self.overrides.clear()
        await self.check_kitchen()
        self.assertEqual([x["count"] for x in self.mutations if x["id"]=="fridge-dried-noodles"],[3,2])

    async def test_explicit_city_retry_time_pauses_departure_until_a_new_choice(self):
        self.overrides["leave-cat-food"]="[E_RATE] 调得太快了，30 秒后再调"
        self.world.place="家 · "+self.room
        route={"place":"bookshop","by":"ebike"}
        result=await self.call(*self.home_turn(),"world_go",**route)
        self.assertTrue(action.is_local(result))
        self.assertIn("尚未提交",result.content[0].text)
        self.assertEqual(self.ids(),["leave-cat-food"])
        self.assertEqual(self.traffic.remaining(25),0)
        self.assertFalse(self.trips)
        self.tick+=29
        self.clock+=29
        before=list(self.actions)
        blocked=await self.call(*self.home_turn(),"world_go",skip_tidy=True,**route)
        self.assertTrue(action.is_local(blocked))
        self.assertEqual(self.actions,before)
        self.tick+=1
        self.clock+=1
        await self.trip(skip_tidy=True)
        self.assertEqual(self.trips,[route])
        self.assertEqual(self.ids(),["leave-cat-food"])

    async def test_unchanged_food_can_be_checked_again_after_a_short_window(self):
        self.overrides["fridge-dried-noodles"]="[E_RULE] 数量不够"
        with patch.object(home_tidy,"time",NS(monotonic=lambda:self.tick,time=lambda:self.clock)):
            await self.check_kitchen()
            self.tick+=301
            self.overrides.clear()
            await self.check_kitchen()
        self.assertEqual(self.ids().count("fridge-dried-noodles"),2)

    async def test_earlier_calls_cannot_force_the_city_to_refuse_the_trip(self):
        for previous in range(30):
            with self.subTest(previous=previous):
                self.tick+=61
                self.mutations.clear()
                self.trips.clear()
                self.visits.clear()
                self.held={**bag.BAG,**bag.KEPT}
                self.shelf=dict(bag.SHELF)
                self.room="卧室"
                self.space=26
                self.actions.clear()
                self.cold={"carrot":"胡萝卜 carrot 2 根（1 格）"}
                for _ in range(previous):self.traffic.record()
                await self.trip(private=bool(previous%2))
                self.assertEqual(len(self.trips),1)
                self.assertLessEqual(previous+len(self.actions),max(26,previous+1))
                self.assertEqual(len(self.traffic.times),previous+len(self.actions))

    def test_reason_logging_has_no_message_body(self):
        self.assertEqual(home_tidy.refusal_kind("[E_RULE] 这种东西不会坏"),"stable")
        self.assertEqual(home_tidy.refusal_kind("[E_RULE] 放不下了"),"capacity")
        self.assertEqual(home_tidy.refusal_kind("[E_RULE] 未公开资料\n> 已经放冰箱"),"other")


if __name__=="__main__":
    main(argv=[__file__])
