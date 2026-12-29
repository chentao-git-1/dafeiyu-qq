"""Arrival is an opportunity to check stock, not a license to replay an old action."""
from datetime import datetime
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch

import test_perishable_storage as storage
from test_perishable_storage import action
from dafeiyu.world.observation import SHANGHAI


class DeferredFood(IsolatedAsyncioTestCase):
    home_turn=storage.ReturnHome.home_turn
    call=storage.ReturnHome.call
    go=storage.ReturnHome.go
    ids=storage.ReturnHome.ids
    no_replay=storage.ReturnHome.no_replay
    send=storage.ReturnHome.send
    wake=storage.ReturnHome.wake
    review=storage.ReturnHome.review

    def setUp(self):
        storage.ReturnHome.setUp(self)
        self.room="客厅"
        self.world.place="家 · 客厅"

    def snapshot(self):
        return storage.ReturnHome.snapshot(self).replace("08:55",datetime.fromtimestamp(self.clock,SHANGHAI).strftime("%H:%M"))

    def advance(self,seconds=901):
        self.clock+=seconds
        self.world.clock=datetime.fromtimestamp(self.clock,SHANGHAI).strftime("%H:%M")
        self.activities=""

    async def occupied(self):
        self.activities="泡脚（09:10 结束）"
        e=self.wake()
        await self.review(e)
        mem=e.get_extra(action.KEY)["memory"]
        self.assertGreater(mem.pending_food_event,0)
        self.assertEqual(mem.last_food_event,0)
        self.assertFalse(self.reads or self.mutations or self.visits or self.trips)
        return mem

    async def test_soak_can_outlast_original_signal_and_followup_runs_once(self):
        mem=await self.occupied()
        for _ in range(2):
            self.advance(300)
            self.activities="泡脚（09:10 结束）"
            await self.review(self.wake("done","别的事完成了。"))
        self.assertEqual(self.reads,0)
        self.advance(301)
        stamp=mem.pending_food_event
        await self.review(self.wake("done","泡脚结束了。"))
        self.assertEqual(mem.last_food_event,stamp)
        self.assertEqual(mem.pending_food_event,0)
        self.assertEqual(self.ids(),["fridge-dish-52","fridge-tofu","fridge-potato","fridge-rice"])
        self.assertEqual(self.visits,["厨房"])
        self.assertFalse(self.trips)
        await self.review(self.wake("done","泡茶结束了。"))
        self.assertEqual(self.reads,6)
        self.assertEqual(self.plugin.review_stats["storage_resumed"],1)

    async def test_new_stock_replaces_spoiled_batch_before_any_operation(self):
        self.plates=""
        self.food="土豆 potato 2 个（其中 1 个不新鲜了）"
        await self.occupied()
        self.advance()
        self.food="土豆 potato 1 个"
        await self.review(self.wake("done","泡脚结束了。"))
        self.assertEqual(self.ids(),["fridge-potato"])
        self.assertEqual(self.mutations[0]["count"],1)

    async def test_only_new_explicit_spoilage_can_authorize_disposal(self):
        self.plates=""
        await self.occupied()
        self.advance()
        self.food="土豆 potato 2 个（其中 1 个不新鲜了）"
        await self.review(self.wake("done","泡脚结束了。"))
        self.assertEqual(self.ids(),["throw-potato","fridge-potato"])
        self.assertEqual([m["count"] for m in self.mutations],[1,1])

    async def test_work_and_explicit_room_choice_take_priority(self):
        mem=await self.occupied()
        self.advance()
        event=self.wake("done","泡脚结束了。")
        event.set_extra("fishworld_due_p0",True)
        await self.review(event)
        event=self.wake("done","泡茶结束了。")
        event.get_extra(action.KEY)["skip_tidy"]=False
        await self.review(event)
        self.assertTrue(mem.pending_food_event)
        self.assertFalse(self.reads)
        await self.review(self.wake("done","休息结束了。"))
        self.assertTrue(self.mutations)

    async def test_hands_free_tea_does_not_consume_or_starve_reminder(self):
        mem=await self.occupied()
        self.advance()
        self.activities="泡茶（09:25 结束）"
        snapshot=self.snapshot
        with patch.object(self,"snapshot",side_effect=lambda:snapshot().replace("在做：泡茶","同时：泡茶")):
            await self.review(self.wake("done","泡脚结束了。"))
        self.assertFalse(mem.pending_food_event)
        self.assertTrue(self.mutations)

    async def test_manual_checks_and_ordinary_chat_never_resume(self):
        mem=await self.occupied()
        self.advance()
        for kind in ("fishworld_manual_test","fishworld_manual_wake"):
            event=self.wake("done","泡脚结束了。")
            event.set_extra(kind,True)
            await self.review(event)
        await self.review(self.wake(auto=False))
        self.assertTrue(mem.pending_food_event)
        self.assertFalse(self.reads or self.mutations)

    async def test_explicit_skip_expires_the_old_reminder(self):
        mem=await self.occupied()
        self.advance()
        e=self.wake("done","泡脚结束了。")
        e.get_extra(action.KEY)["skip_tidy"]=True
        await self.review(e)
        await self.review(self.wake("done","泡茶结束了。"))
        self.assertFalse(mem.pending_food_event or self.reads or self.mutations)

    async def test_owner_stop_expires_pending_not_a_later_arrival(self):
        mem=await self.occupied()
        self.advance()
        self.home_turn(auto=False,human="不要丢东西，别整理冰箱")
        await self.review(self.wake("done","泡脚结束了。"))
        self.assertFalse(mem.pending_food_event or self.mutations)

    async def test_leaving_the_home_cancels_a_previous_reminder(self):
        mem=await self.occupied()
        self.advance()
        self.home_turn(raw=self.snapshot().replace("你在：家 · 客厅","你在：图书馆"))
        await self.review(self.wake("done","看书结束了。"))
        self.assertFalse(mem.pending_food_event or self.mutations)

    async def test_transient_missing_overview_is_not_counted_as_done(self):
        mem=await self.occupied()
        self.advance()
        self.effect="bad_read"
        await self.review(self.wake("done","泡脚结束了。"))
        self.assertTrue(mem.pending_food_event)
        self.assertFalse(self.mutations)
        self.effect=""
        await self.review(self.wake("done","泡茶结束了。"))
        self.assertFalse(mem.pending_food_event)
        self.assertTrue(self.mutations)

    async def test_pending_does_not_cross_a_new_binding(self):
        mem=await self.occupied()
        self.advance()
        self.state["key_hash"]="another"
        current=self.wake("done","泡脚结束了。")
        await self.review(current)
        self.assertIsNot(mem,current.get_extra(action.KEY)["memory"])
        self.assertFalse(self.mutations or self.reads)

    async def test_new_stop_while_rechecking_never_discards_or_moves(self):
        mem=await self.occupied()
        self.food="土豆 potato 2 个（其中 1 个不新鲜了）"
        self.advance()
        native=self.send
        async def during_read(tool_name,arguments,read_timeout_seconds):
            result=await native(tool_name,arguments,read_timeout_seconds)
            if tool_name=="world_now":
                self.home_turn(auto=False,human="别收拾了，不要扔东西")
            return result
        self.world.call_tool_with_reconnect=during_read
        await self.review(self.wake("done","泡脚结束了。"))
        self.assertFalse(self.mutations or self.visits or mem.pending_food_event)

    async def test_missing_fridge_menu_does_not_close_the_reminder(self):
        mem=await self.occupied()
        self.advance()
        self.room="厨房"
        self.world.place="家 · 厨房"
        snapshot=self.snapshot
        with patch.object(self,"snapshot",side_effect=lambda:snapshot().replace("world_do 填 fridge-","说明")):
            await self.review(self.wake("done","泡脚结束了。"))
        self.assertTrue(mem.pending_food_event)
        self.assertFalse(self.mutations)
        await self.review(self.wake("done","泡茶结束了。"))
        self.assertTrue(self.mutations)
        self.assertFalse(mem.pending_food_event)

    async def test_departure_still_packs_once_then_clears_the_reminder(self):
        mem=await self.occupied()
        self.advance()
        await self.go(self.home_turn(),keep_items="钓鱼")
        self.assertIn("leave-cat-food",self.ids())
        self.assertNotIn("leave-rod-bamboo",self.ids())
        self.assertEqual(len(self.trips),1)
        self.assertEqual(mem.pending_food_event,0)


if __name__=="__main__":
    main(argv=[__file__])
