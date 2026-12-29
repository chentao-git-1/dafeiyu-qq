"""Perishability follows the native food guide. All actions here use a fake world."""
from unittest import IsolatedAsyncioTestCase, TestCase, main
from unittest.mock import AsyncMock

import test_home_storage as t
import test_stale_food as stale
from data.plugins.dafeiyu_dialogue import action_continuity as action
from data.plugins.dafeiyu_dialogue.main import Dialogue


def moves(home):
    return {m.item.code:m.amount for m in home.refrigerate()}


class ShelfLife(TestCase):
    def test_future_spoilage_is_not_a_stale_label(self):
        h=stale.parse("麦芽糖 malt 1 瓶（会变质）、鲜藕 root 2 根（容易变质）、"
                      "豆浆 soy-milk 1 杯（快馊了）、豆花 pudding 1 盒（已变质）")
        self.assertEqual(list(moves(h)),["soy-milk","malt","root"])
        self.assertEqual([m.action for m in h.discard()],["throw-pudding"])

    def test_spoils_slowly_is_still_perishable(self):
        stock=("盐 salt 2 袋、酱油 soy 1 瓶、糖 sugar 1 袋、醋 vinegar 1 瓶、食用油 oil 2 瓶、"
               "大米 rice 1 袋（用了一些，还剩 6 份）、蒜 garlic 2 头、姜 ginger 1 块、"
               "葱 scallion 1 把、挂面 dried-noodles 3 把（其中一把用了一些，还剩 2 份）、"
               "土豆 potato 2 个、洋葱 onion 3 个、鸡蛋 egg 6 个、面粉 flour 1 袋")
        h=stale.parse(stock,cold="葱 scallion 1 把（用了一些，还剩 3 份）（1 格）、鸡蛋 egg 2 个（1 格）")
        self.assertEqual(moves(h),{"oil":2,"rice":1,"garlic":2,"ginger":1,"dried-noodles":3,
                                    "potato":2,"onion":3,"egg":4,"flour":1})
        self.assertFalse(h.discard())

    def test_new_ingredient_uses_food_category_and_explicit_exceptions(self):
        h=stale.parse("莲藕 lotus-root 2 节、酱油 soy-sauce 2 瓶、白糖 white-sugar 2 袋、"
                      "糖醋汁 sauce 1 瓶、香料 spice 2 袋（不会坏）、干货 dried 2 袋（不易坏）、"
                      "米酒 wine 1 瓶（不能放进冰箱）、紫苏 shiso 1 把（不新鲜了）")
        self.assertEqual(moves(h),{"lotus-root":2,"sauce":1,"dried":2})
        self.assertEqual([m.action for m in h.discard()],["throw-shiso"])

    def test_snacks_verified_against_inventory_and_medication_is_excluded(self):
        held={**t.OWNED,"cotton":"棉花糖 cotton-candy 1 袋","popping":"跳跳糖 popping-candy 1 包",
              "nuts":"花生 peanuts 2 包","book":"《冰箱里的鱼丸》 novel 1 本"}
        menu=("· 棉花糖 eat-cotton-candy —— 有 1 袋，吃一袋 3 分钟\n"
              "· 跳跳糖 eat-popping-candy —— 有 1 包，吃一包 1 分钟\n"
              "· 花生 eat-peanuts —— 有 1 包，吃一包 1 分钟\n"
              "· 晕船药 eat-seasick-pill —— 有 1 板，防晕船\n"
              "· 未持有 eat-absent —— 有 1 袋，吃一袋 3 分钟")
        self.assertEqual(moves(stale.parse("",held=held,plates=menu)),{"cotton-candy":1,"popping-candy":1})

    def test_already_chilled_units_and_cabinet_do_not_inflate_totals(self):
        h=stale.parse("大米 rice 4 袋、土豆 potato 3 个",cold="大米 rice 1 袋（1 格）",
                      cabinet="大米 rice 2 袋（2 格）、土豆 potato 3 个（1 格）",visible=True)
        self.assertEqual(moves(h),{"rice":3,"potato":3})

    def test_nonperishables_only_go_in_locker(self):
        held={"salt":"盐 salt 2 袋（带在身上）","rice":"大米 rice 1 袋（带在身上）",
              "oil":"食用油 oil 2 瓶（带在身上）","egg":"鸡蛋 egg 6 个（带在身上）"}
        h=stale.parse("",held=held,visible=True)
        self.assertEqual(moves(h),{"egg":6,"rice":1,"oil":2})
        self.assertEqual([m.arguments() for m in h.put_away()],[{"id":"leave-salt","count":2}])
        self.assertEqual([m.action for m in h.refrigerate("带鸡蛋",{"rice"})],["fridge-oil"])

    def test_catch_and_takeout_come_before_long_lived_packs(self):
        held={"fish":"鲈鱼 fish-bass 1 条","balls":"鱼丸 fish-balls 1 包","meal":"汤米线 takeout-noodle 1 盒",
              "rack":"小黄鱼 fish-yellow 1 条（正在晾晒）","bag":"青团 pastry 2 袋（会坏）",**t.OWNED}
        h=stale.parse("大米 rice 1 袋、土豆 potato 2 个、茭白 stem 2 根、鸡蛋 egg 3 个（快过期）、"
                      "猪肉 pork 1 块",held=held,plates="· 美味汤 eat-dish-7 —— 自己做的，15 分钟")
        self.assertEqual(list(moves(h)),["egg","fish-balls","takeout-noodle","dish-7","fish-bass","pork",
                                         "pastry","stem","potato","rice"])
        self.assertFalse(h.discard())

    def test_ambiguous_and_mixed_batches_stay_out_until_rechecked(self):
        h=stale.parse("大米 rice 3 袋（有些不新鲜）、挂面 dried-noodles 4 把（其中 1 把不新鲜了）、"
                      "洋葱 onion 2 个（快坏了）、土豆 potato 2 个（不新鲜了）",cold="土豆 potato 2 个（1 格）")
        self.assertEqual(moves(h),{"onion":2})
        self.assertEqual([m.arguments() for m in h.discard()],
                         [{"id":"throw-dried-noodles","count":1},{"id":"throw-potato","count":2}])


class ReturnHome(IsolatedAsyncioTestCase):
    home_turn=t.Trip.home_turn
    call=t.Trip.call
    go=t.Trip.go
    ids=t.Trip.ids
    no_replay=t.Trip.no_replay

    def setUp(self):
        t.Trip.setUp(self)
        self.food="大米 rice 1 袋、土豆 potato 2 个、豆腐 tofu 2 块"
        self.plates="· 白菜饺子 eat-dish-52 —— 自己做的，15 分钟"
        self.plugin.finalize_generation=AsyncMock()

    def snapshot(self):
        raw=t.overview(self.room,food=self.food,held=self.held,stock="、".join(self.cold.values()) or "空的",
                       slots=self.used,plates=self.plates,running=self.activities)
        return raw.replace("不想要的东西可以扔掉",stale.RULE)

    async def send(self,tool_name,arguments,read_timeout_seconds):
        if tool_name=="world_do" and arguments["id"]=="fridge-rice":
            self.mutations.append(dict(arguments))
            self.cold["rice"]="大米 rice 1 袋（1 格）"
            self.used+=1
            return t.base.native.result("好的，你把 1 袋大米放进了冰箱。"+self.world.footer())
        if tool_name=="world_do" and arguments["id"]=="throw-potato":
            self.mutations.append(dict(arguments))
            self.food=self.food.replace("土豆 potato 2 个（其中 1 个不新鲜了）","土豆 potato 1 个")
            return t.base.native.result("好的，你把 1 个土豆（不新鲜了）扔掉了。"+self.world.footer())
        if (tool_name=="world_do" and arguments["id"]=="fridge-potato"
                and arguments.get("count")==1):
            self.mutations.append(dict(arguments))
            self.cold["potato"]="土豆 potato 1 个（1 格）"
            self.used+=1
            return t.base.native.result("好的，你把 1 个土豆放进了冰箱。"+self.world.footer())
        return await t.Trip.send(self,tool_name,arguments,read_timeout_seconds)

    def wake(self,kind="arrive",text="到达：家。",seconds=0,auto=True):
        event,_=self.home_turn(auto=auto)
        event.set_extra("dafeiyu_generation_valid",True)
        event.set_extra("fishworld_completion_signals",[dict(kind=kind,text=text,t=int((self.clock-seconds)*1000))])
        return event

    async def review(self,event):
        response=t.base.NS(tools_call_name=[],completion_text="原来的聊天内容")
        await Dialogue.review_response(self.plugin,event,response)
        self.assertEqual(response.completion_text,"原来的聊天内容")
        self.assertFalse(event.sent)

    async def test_genuine_arrival_checks_kitchen_once_without_packing_or_departing(self):
        self.room="客厅"
        event=self.wake()
        await self.review(event)
        self.assertEqual(self.visits,["厨房"])
        self.assertEqual(self.ids(),["fridge-dish-52","fridge-tofu","fridge-potato","fridge-rice"])
        self.assertFalse(self.trips)
        self.assertEqual(self.reads,6)
        await self.review(event)
        await self.review(self.wake())
        self.assertEqual(self.reads,6)

    async def test_done_cooking_uses_the_last_slot_for_the_plate(self):
        self.used=24
        await self.review(self.wake("done","做好了：白菜饺子，好吃。"))
        self.assertEqual(self.ids(),["fridge-dish-52"])
        self.assertFalse(self.visits or self.trips)
        self.assertNotIn("count",self.mutations[0])

    async def test_cooking_intention_does_not_reserve_ingredients_but_a_packed_lunch_does(self):
        event=self.wake("done","做好了：白菜饺子。")
        event.get_extra(action.KEY)["packing_plan"]="把白菜饺子放进冰箱，用豆腐做菜，带上土豆出门"
        await self.review(event)
        self.assertEqual(self.ids(),["fridge-dish-52","fridge-tofu","fridge-rice"])

    async def test_failed_optional_check_cannot_replace_a_response(self):
        from unittest.mock import patch
        with patch.object(action.home_tidy,"prepare",side_effect=RuntimeError("unavailable")):
            await self.review(self.wake())
        self.assertFalse(self.mutations)

    async def test_single_bad_unit_discard_then_reread_and_chill_the_remainder(self):
        self.food="土豆 potato 2 个（其中 1 个不新鲜了）"
        self.plates=""
        await self.review(self.wake())
        self.assertEqual(self.ids(),["throw-potato","fridge-potato"])
        self.assertEqual([m["count"] for m in self.mutations],[1,1])
        self.assertEqual(self.reads,3)

    async def test_private_or_quoted_message_stale_signal_and_unrelated_wakes_do_nothing(self):
        for event in (self.wake(auto=False),self.wake(text="到达：家居店。"),self.wake("done","朋友说做好了：汤"),
                      self.wake("done","洗衣服完成了"),self.wake(seconds=1000),self.wake(seconds=-30)):
            await self.review(event)
        for key,value in (("fishworld_manual_wake",True),("fishworld_manual_test",True),
                          ("dafeiyu_generation_valid",False),("fishworld_due_p0",True),("dafeiyu_semantic_forgetting",True)):
            event=self.wake()
            event.set_extra(key,value)
            await self.review(event)
        self.assertFalse(self.reads or self.mutations or self.visits)

    async def test_owner_stop_busy_rebind_and_skip_are_respected(self):
        self.activities="睡觉（10:30 结束）"
        await self.review(self.wake())
        self.activities=""
        self.clock+=2
        event=self.wake()
        event.get_extra(action.KEY)["skip_tidy"]=True
        await self.review(event)
        event=self.wake()
        control=self.plugin.owner_action_control
        control.stopped["travel"]=control.sequence+1
        await self.review(event)
        event=self.wake()
        self.state["key_hash"]="rebound"
        await self.review(event)
        self.assertFalse(self.visits or self.mutations)

    async def test_new_inventory_must_still_be_own_home_and_available(self):
        event=self.wake()
        self.effect="bad_read"
        await self.review(event)
        self.assertEqual(self.reads,1)
        self.assertFalse(self.visits or self.mutations)

    async def test_active_turn_and_explicit_room_choice_are_not_interrupted(self):
        self.room="卧室"
        event=self.wake()
        async with self.plugin.world_action_memory.lock:
            await self.review(event)
        event.get_extra(action.KEY)["skip_tidy"]=False
        await self.review(event)
        self.assertFalse(self.reads or self.visits or self.mutations)

    async def test_tidy_failure_keeps_the_original_trip_and_no_replayed_action(self):
        self.effect="reject"
        await self.go(self.home_turn())
        # A full cabinet still leaves the refrigerator available for the meal.
        self.assertEqual(self.ids(),["leave-cat-food","fridge-dish-52"])
        self.assertEqual(len(self.trips),1)


if __name__=="__main__":main()
