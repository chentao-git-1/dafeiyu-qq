"""Bound-trip replay with independently changing room lists and no city connection."""
import asyncio
import unittest
from unittest.mock import patch

import test_home_storage as home
from data.plugins.dafeiyu_dialogue import home_tidy, world_attempts
from dafeiyu.world.home_storage import Home


BAG = {
    "cat-food": "旺福猫粮 cat-food 3 袋（身上带着 1 袋）",
    "rod-bamboo": home.OWNED["rod-bamboo"],
    "bait-shrimp": "活虾饵 bait-shrimp 2 盒（其中一盒用了一些，还剩 2 只）（身上带着 2 盒，其中一盒用了一些，还剩 1 只）",
    "fish-stool": home.OWNED["fish-stool"],
    "cat-sand": "旺福膨润土猫砂 cat-sand 1 袋（带在身上）",
    "bait-plain": "鱼饵 bait-plain 2 盒（身上带着 1 盒）",
    "seed-coriander": "香菜籽 seed-coriander 1 包（带在身上）",
    "seed-garlic-sprout": "蒜种 seed-garlic-sprout 1 袋（带在身上）",
}
KEPT = {k:home.OWNED[k] for k in ("bike-lock","notebook","seasick-pill")}
SHELF = {"cat-food":"旺福猫粮 cat-food 2 袋（6 格）",
         "bait-shrimp":"活虾饵 bait-shrimp 1 盒（用了一些，还剩 1 只）（1 格）",
         "bait-plain":"鱼饵 bait-plain 1 盒（1 格）",
         "popping-candy":"跳跳糖 popping-candy 1 包（1 格）",
         "cotton-candy":"棉花糖 cotton-candy 1 袋（1 格）",
         "oil":"食用油 oil 2 瓶（1 格）","rice":"大米 rice 1 袋（4 格）",
         "ginger":"姜 ginger 1 块（1 格）","garlic":"蒜 garlic 2 头（1 格）"}
PANTRY = ("胡萝卜 carrot 2 根、盐 salt 1 袋、食用油 oil 2 瓶、大米 rice 1 袋、蒜 garlic 2 头、姜 ginger 1 块、"
          "挂面 dried-noodles 3 把（其中一把用了一些，还剩 1 份）、面粉 flour 1 袋（用了一些，还剩 5 份）")
SWEETS = "· 跳跳糖 eat-popping-candy —— 有 1 包，吃一包 1 分钟\n· 棉花糖 eat-cotton-candy —— 有 1 袋，吃一袋 3 分钟"


class Departure(unittest.IsolatedAsyncioTestCase):
    call=home.Trip.call
    home_turn=home.Trip.home_turn
    no_replay=home.Trip.no_replay
    ids=home.Trip.ids

    def setUp(self):
        home.Trip.setUp(self)
        self.room="卧室"
        self.held={**BAG,**KEPT,"popping-candy":"跳跳糖 popping-candy 1 包",
                   "cotton-candy":"棉花糖 cotton-candy 1 袋"}
        self.space=26
        self.shelf=dict(SHELF)
        self.cold={"carrot":"胡萝卜 carrot 2 根（1 格）"}
        self.actions=[]
        self.overrides={}
        self.hook=None
        self.stock=PANTRY

    def snapshot(self):
        data=home.overview(self.room,cabinet="、".join(self.shelf.values()) or "空的",
                           stock="、".join(self.cold.values()),held=self.held,space=self.space,slots=self.used,
                           food=self.stock if self.room=="厨房" else "",plates=SWEETS)
        return data.replace(
            "不想要的东西可以扔掉","不要的东西 world_do 填 throw- 加 id 扔掉，count 是扔几件，坏了的先扔")

    async def send(self,tool_name,arguments,read_timeout_seconds):
        self.actions.append(tool_name)
        if tool_name!="world_do":
            return await home.Trip.send(self,tool_name,arguments,read_timeout_seconds)
        self.mutations.append(dict(arguments))
        key=arguments["id"]
        target,_,code=key.partition("-")
        mode=self.overrides.get(key)
        if self.hook:self.hook(key)
        if mode=="timeout":raise TimeoutError()
        if mode=="slow":await asyncio.sleep(1)
        if mode and mode.startswith("[E_"):
            return home.base.native.result(mode)
        view=Home.read(self.snapshot(),"家 · "+self.room)
        if target=="leave":
            self.assertEqual(self.room,"客厅")
            item=view.owned[code]
            amount=arguments["count"]
            stored=view.cabinet[code].count if code in view.cabinet else 0
            self.assertEqual((amount,item.count-stored),(1,1))
            if mode not in ("same","static"):
                desc=f"{item.name} {code} {item.count} {item.unit}"
                self.shelf[code]=desc+"（1 格）"
                self.held[code]=desc
                self.space+=1
            dest="储物柜"
        else:
            self.assertEqual((target,self.room),("fridge","厨房"))
            item=view.foods(for_storage=True)[code]
            amount=arguments["count"]
            if mode!="same":
                self.cold[code]=f"{item.name} {code} {amount} {item.unit}（1 格）"
                self.used+=1
            dest="冰箱"
        if mode in ("alternate","same"):
            return home.base.native.result("好的。已经放好了。"+self.world.footer())
        return home.base.native.result(f"好的，你把 {amount} {item.unit}{item.name}放进了{dest}。"+self.world.footer())

    async def trip(self,place="bookshop",private=False,**kwargs):
        self.world.place="家 · "+self.room
        e,r=self.home_turn(auto=not private,human="去旧书店看看" if private else "自主行动")
        result=await self.call(e,r,"world_go",by="ebike",place=place,**kwargs)
        self.assertEqual(self.trips,[{"place":place,"by":"ebike"}])
        self.assertFalse(home.action.is_local(result))
        self.assertEqual(len(self.ids()),len(set(self.ids())))
        self.assertEqual(len({m["request_id"] for m in self.mutations}),len(self.ids()))
        self.assertFalse(e.sent)
        self.assertEqual(self.actions[-1],"world_go")

    async def test_bookshop_stows_eight_kinds_then_loose_pantry_with_room_to_depart(self):
        await self.trip()
        self.assertEqual(self.ids()[:8],["leave-"+k for k in BAG])
        self.assertEqual(self.visits,["客厅","厨房"])
        self.assertEqual(self.plugin.review_stats["storage_leave"],8)
        self.assertTrue(all(k in self.shelf for k in BAG))
        self.assertTrue(all(k not in self.shelf for k in KEPT))
        self.assertEqual(self.ids()[8:10],["fridge-dried-noodles","fridge-flour"])
        self.assertLessEqual(len(self.actions)-1,home_tidy.PACKING_CALLS)

    async def test_fridge_refusal_cannot_block_earlier_bag_or_other_food(self):
        self.room="客厅"
        self.stock=""
        self.overrides["fridge-popping-candy"]="[E_RULE] 这件不适合放进冰箱"
        await self.trip(place="burger")
        self.assertEqual(self.ids(),[*("leave-"+k for k in BAG),"fridge-popping-candy","fridge-cotton-candy"])
        self.assertEqual(self.visits,["厨房"])
        self.assertEqual(self.plugin.review_stats["storage_leave"],8)
        self.assertEqual(self.plugin.review_stats["storage_fridge"],1)

    async def test_already_home_is_not_a_write_and_does_not_block_the_next_item(self):
        self.overrides["leave-cat-food"]="[E_RULE] 旺福猫粮已经都放在家里了"
        await self.trip(private=True)
        self.assertEqual(self.ids()[:8],["leave-"+k for k in BAG])
        self.assertEqual(self.plugin.review_stats["storage_leave"],7)

    async def test_definite_rejection_forces_a_fresh_check_of_the_next_quantity(self):
        self.overrides["leave-cat-food"]="[E_UNKNOWN] 这件没有了"
        def moved_elsewhere(key):
            if key=="leave-cat-food":
                self.held["rod-bamboo"]="竹竿 rod-bamboo 1 根"
        self.hook=moved_elsewhere
        await self.trip()
        self.assertNotIn("leave-rod-bamboo",self.ids())
        self.assertIn("leave-cat-sand",self.ids())
        self.assertNotIn("throw-cat-food",self.ids())

    async def test_unfamiliar_receipt_requires_exact_stock_delta(self):
        self.overrides["leave-cat-food"]="alternate"
        with self.assertLogs(home_tidy.LOG,level="INFO") as logs:
            await self.trip()
        self.assertIn("item=cat-food count=1 outcome=stock","\n".join(logs.output))
        self.assertEqual(self.plugin.review_stats["storage_leave"],7)
        self.assertIn("leave-rod-bamboo",self.ids())
        self.assertNotIn("好的。已经放好了",str(logs.output))

    async def test_unknown_response_without_stock_change_does_not_claim_success(self):
        self.overrides["leave-cat-food"]="same"
        with self.assertLogs(home_tidy.LOG,level="INFO") as logs:
            await self.trip()
        self.assertIn("outcome=mismatch","\n".join(logs.output))
        self.assertEqual(self.plugin.review_stats["storage_leave"],7)
        self.assertIn("leave-cat-sand",self.ids())
        self.assertEqual(self.plugin.review_stats["storage_observed"],0)
        self.assertEqual(self.ids().count("leave-cat-food"),1)
        self.assertTrue(any(i.startswith("fridge-") for i in self.ids()))

    async def test_one_valid_looking_but_unchanged_item_does_not_hide_the_rest(self):
        # The explicit ack is followed by old stock. Do not infer success.
        self.overrides["leave-cat-food"]="static"
        await self.trip()
        self.assertEqual(self.ids().count("leave-cat-food"),1)
        self.assertEqual(self.plugin.review_stats["storage_leave"],7)
        self.assertIn("leave-seed-garlic-sprout",self.ids())

    async def test_same_turn_only_spends_the_remaining_housekeeping_calls(self):
        e,req=self.home_turn()
        e.get_extra(home.action.KEY)["storage_calls"]=home_tidy.PACKING_CALLS-1
        await self.call(e,req,"world_go",place="park",by="walk")
        self.assertFalse(self.mutations)
        self.assertEqual(len(self.trips),1)
        self.assertEqual(self.plugin.review_stats["storage_budget"],1)

    async def test_transport_loss_retains_cross_turn_reservation(self):
        self.overrides["leave-cat-food"]="timeout"
        await self.trip()
        self.assertEqual(self.ids(),["leave-cat-food"])
        self.assertTrue(world_attempts.storage_pending(self.plugin.world_action_memory,"leave-cat-food"))
        del self.plugin.world_action_memory
        self.overrides.clear()
        self.trips.clear()
        await self.trip()
        self.assertIn("leave-cat-sand",self.ids())
        self.assertEqual(self.ids().count("leave-cat-food"),1)

    async def test_rate_error_does_not_burn_another_action_or_repeat_departure(self):
        self.overrides["leave-cat-food"]="[E_RATE] 稍后再试"
        await self.trip()
        self.assertEqual(self.ids(),["leave-cat-food"])
        self.assertEqual(self.visits,["客厅"])

    async def test_fishing_kit_and_named_gear_survive_a_rejected_fridge_move(self):
        self.overrides["fridge-dried-noodles"]="[E_RULE] 放不下"
        await self.trip(keep_items="去钓鱼，给猫带猫粮")
        self.assertFalse(set(self.ids()) & {"leave-cat-food","leave-rod-bamboo","leave-fish-stool",
                                            "leave-bait-shrimp","leave-bait-plain"})
        for k in ("cat-sand","seed-coriander","seed-garlic-sprout"):
            self.assertIn("leave-"+k,self.ids())

    async def test_timeout_in_kitchen_does_not_undo_the_bag_or_delay_dispatch(self):
        self.overrides["fridge-dried-noodles"]="slow"
        real_timeout=asyncio.timeout
        with patch.object(home_tidy.asyncio,"timeout",side_effect=lambda s:real_timeout(.25 if s==3 else s)):
            await self.trip()
        self.assertEqual(self.plugin.review_stats["storage_leave"],8)
        self.assertEqual(self.plugin.review_stats["storage_timeout"],1)
        self.assertIn("fridge-dried-noodles",self.ids())

    async def test_arrival_stays_food_only(self):
        e,req=self.home_turn()
        flow=e.get_extra(home.action.KEY)
        ctx=home.base.ContextWrapper(context=home.base.NS(event=e),tool_call_timeout=6)
        await home_tidy.prepare(self.plugin,e,flow,ctx,{},food_only=True)
        self.assertTrue(self.ids())
        self.assertTrue(all(x.startswith("fridge-") for x in self.ids()))
        self.assertEqual(self.visits,["厨房"])
        self.assertFalse(self.trips)


if __name__=="__main__":
    unittest.main(argv=[__file__])
