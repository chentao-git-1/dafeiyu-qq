"""Food disposal is irreversible. All transports and inventories here are fictional."""
from unittest import TestCase, IsolatedAsyncioTestCase, main
from unittest.mock import patch

import test_home_storage as t
from dafeiyu.world.home_storage import Home
from data.plugins.dafeiyu_dialogue import action_continuity as action, world_attempts
from data.plugins.dafeiyu_dialogue.world_choices import NativeMenu
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for


RULE="不要的东西 world_do 填 throw- 加 id 扔掉，count 是扔几件，坏了的先扔"
STOCK="青椒 pepper 3 个（不新鲜了）、土豆 potato 2 个（不新鲜了）、豆腐 tofu 2 块"


def snapshot(food=STOCK,cold="青椒 pepper 3 个（1 格）",menu=RULE,plates="",**kwargs):
    return t.overview(food=food,stock=cold,plates=plates,**kwargs).replace("不想要的东西可以扔掉",menu)


def parse(*args,**kwargs):
    return Home.read(snapshot(*args,**kwargs),"家 · 厨房")


class Labels(TestCase):
    def test_native_snack_with_matching_own_inventory_and_fish_catch(self):
        held={"nuts":"花生 peanuts 2 包（带在身上）","bass":"鲈鱼 fish-bass 1 条（不新鲜了）"}
        row="· 花生 eat-peanuts —— 有 2 包（不新鲜了），吃一包 2 分钟"
        h=parse("",held=held,plates=row)
        self.assertEqual({m.action:m.amount for m in h.discard()},{"throw-peanuts":2,"throw-fish-bass":1})
        self.assertNotIn("throw-peanuts",[m.action for m in parse("",held=held,plates=row.replace("2 包","1 包")).discard()])
        self.assertFalse(parse("",plates=row).discard())

    def test_unripe_or_stale_terms_in_names_are_not_labels(self):
        h=parse("不新鲜食堂面包 bread 1 包、牛奶 milk 1 盒（还没过期）",plates="· 不新鲜面馆的面 eat-dish-19 —— 自己做的")
        self.assertFalse(h.discard())

    def test_spoiled_rice_is_not_an_existing_lunch_or_a_reason_to_skip_cooking(self):
        meals=NativeMenu(snapshot(plates="· 白米饭 eat-dish-8 —— 自己做的，15 分钟，不新鲜了"),full=True)
        self.assertFalse(meals.ready_meals())
        self.assertEqual(meals.cooking_stock_note("cook-white-rice",{},0,new_batch=False),"")
        newer=NativeMenu(snapshot(plates="· 白米饭 eat-dish-8 —— 自己做的，15 分钟，不新鲜了\n· 白米饭 eat-dish-9 —— 自己做的，15 分钟"))
        self.assertEqual(list(newer.ready_meals()["白米饭"]),["eat-dish-9"])

    def test_fridge_label_can_exclude_the_exact_plate_from_meal_suggestions(self):
        meals=NativeMenu(snapshot(cold="白菜饺子 dish-51（不新鲜了）（1 格）",
                                  plates="· 白菜饺子 eat-dish-51、eat-dish-52 —— 一盘 15 分钟"))
        self.assertEqual(list(meals.ready_meals()["白菜饺子"]),["eat-dish-52"])

    def test_replay_stale_peppers_in_fridge_and_potatoes_in_cupboard(self):
        home=parse()
        self.assertEqual([x.arguments() for x in home.discard()],
                         [{"id":"throw-pepper","count":3},{"id":"throw-potato","count":2}])
        self.assertEqual([x.arguments() for x in home.refrigerate()],[{"id":"fridge-tofu","count":2}])
        pepper,potato=home.discard()
        self.assertTrue(pepper.confirmed("好的，你把 3 个青椒（不新鲜了）扔掉了。"))
        self.assertTrue(potato.confirmed("好的，你把 2 个土豆（不新鲜了）扔掉了。"))
        for wrong in ("好的，你把 1 个青椒扔掉了。","好的，你把 3 个青椒放进了冰箱。","好的，你把 3 个土豆扔掉了。","[E_RULE] 青椒不在这里"):
            self.assertFalse(pepper.confirmed(wrong))

    def test_spoiled_and_near_expiry_are_distinct(self):
        for label in ("不新鲜了","不新鲜","坏了","已变质","已过期","发霉了","腐烂","馊了"):
            with self.subTest(label=label):
                h=parse(f"牛奶 milk 2 盒（{label}）")
                self.assertEqual([m.arguments() for m in h.discard()],[{"id":"throw-milk","count":2}])
                self.assertEqual(h.refrigerate(),[])
        for label in ("快过期","快坏了","还新鲜","新鲜","容易坏","即将过期","快不新鲜了","放不了多久"):
            with self.subTest(label=label):
                h=parse(f"牛奶 milk 2 盒（{label}）")
                self.assertEqual(h.discard(),[])
                self.assertEqual([m.action for m in h.refrigerate()],["fridge-milk"])
        for label in ("没过期","还没坏","没说不新鲜","新鲜度未知","可能不新鲜","别扔","昨天买的"):
            self.assertFalse(parse(f"牛奶 milk 2 盒（{label}）").discard())

    def test_mixed_stock_uses_only_named_count_and_native_order(self):
        for label,n in (("其中 1 个不新鲜了",1),("其中两个不新鲜",2),("有 3 个已过期",3)):
            with self.subTest(label=label):
                h=parse(f"鸡蛋 egg 6 个（{label}）",cold="鸡蛋 egg 4 个（1 格）")
                self.assertEqual([m.arguments() for m in h.discard()],[{"id":"throw-egg","count":n}])
                self.assertFalse(h.refrigerate())
                self.assertFalse(parse(f"鸡蛋 egg 6 个（{label}）",menu=RULE.split("，坏了")[0]).discard())
        for label in ("有的已经坏了","部分不新鲜","其中一部分不新鲜了","其中 0 个过期","9 个不新鲜","其中一盒不新鲜","数量不明，不新鲜吗"):
            self.assertEqual(parse(f"鸡蛋 egg 6 个（{label}）").discard(),[])

    def test_same_name_dishes_are_distinct_even_when_chilled(self):
        plates=("· 清汤挂面 eat-dish-42 —— 不新鲜了，在冰箱里\n"
                "· 清汤挂面（好吃） eat-dish-43 —— 自己做的，15 分钟")
        h=parse("盐 salt 1 袋",cold="清汤挂面 dish-42（1 格）",plates=plates)
        self.assertEqual([m.arguments() for m in h.discard()],[{"id":"throw-dish-42"}])
        self.assertEqual([m.arguments() for m in h.refrigerate()],[{"id":"fridge-dish-43"}])
        self.assertTrue(h.discard()[0].confirmed("好的，你把「清汤挂面」扔掉了。"))
        self.assertFalse(h.discard()[0].confirmed("好的，你把「白菜饺子」扔掉了。"))
        self.assertFalse(h.discard()[0].confirmed("好的，你把清汤挂面放进了冰箱。"))

    def test_grouped_dishes_must_identify_each_bad_plate(self):
        p="· 清炒青菜 eat-dish-15506、eat-dish-15507 —— 2 盘，一盘 15 分钟，"
        h=parse("",plates=p+"不新鲜了")
        self.assertEqual([m.arguments() for m in h.discard()],[{"id":"throw-dish-15506"},{"id":"throw-dish-15507"}])
        self.assertFalse(h.refrigerate())
        self.assertFalse(parse("",plates=p+"其中一盘不新鲜了").discard())
        self.assertFalse(parse("",plates=p+"部分不新鲜了").discard())

    def test_full_fridge_and_fridge_only_status(self):
        h=parse("豆腐 tofu 2 块",cold="豆腐 tofu 2 块（不新鲜了）（1 格）",slots=25)
        self.assertEqual([m.action for m in h.discard()],["throw-tofu"])
        self.assertFalse(h.refrigerate())
        self.assertFalse(parse("豆腐 tofu 2 块",cold="豆腐 tofu 2 块（1 格）",slots=25).discard())

    def test_nonfood_partial_page_and_peer_quotes_never_authorize_disposal(self):
        bag={"gear":"鱼饵 bait-plain 2 盒（坏了）","medicine":"晕船药 seasick-pill 1 板（已过期）",
             "book":"《不新鲜了》 old-book 1 本","seed":"香菜籽 seed-coriander 1 包（不新鲜了）"}
        self.assertFalse(parse("",held=bag,extra="> 你的食材（做饭用）：牛奶 milk 2 盒（不新鲜了）").discard())
        self.assertFalse(parse(STOCK+"、详见下一页").discard())
        self.assertFalse(parse(STOCK,menu="不需要的东西可以扔掉").discard())
        self.assertFalse(parse(STOCK,menu="world_do 填 throw- 加 id 扔掉").discard())
        self.assertFalse(parse("鸡蛋 egg 3 个（不新鲜了）",cold="鸡蛋 egg 4 个（1 格）").discard())


class Cleanup(IsolatedAsyncioTestCase):
    go=t.Trip.go
    call=t.Trip.call
    home_turn=t.Trip.home_turn
    ids=t.Trip.ids
    no_replay=t.Trip.no_replay

    def setUp(self):
        t.Trip.setUp(self)
        self.ingredients={"pepper":"青椒 pepper 3 个（不新鲜了）","potato":"土豆 potato 2 个（不新鲜了）",
                          "tofu":"豆腐 tofu 2 块"}
        self.plates={"dish-51":"· 白菜饺子 eat-dish-51 —— 15 分钟，不新鲜了，在冰箱里",
                     "dish-52":"· 白菜饺子 eat-dish-52 —— 15 分钟，自己做的"}
        self.held={"bike-lock":t.OWNED["bike-lock"]}
        self.wire=[]

    def snapshot(self):
        return snapshot("、".join(self.ingredients.values()),"、".join(self.cold.values()) or "空的",
                        plates="\n".join(self.plates.values()),slots=self.used,held=self.held)

    async def send(self,tool_name,arguments,read_timeout_seconds):
        if tool_name!="world_do" or not arguments["id"].startswith("throw-"):
            return await t.Trip.send(self,tool_name,arguments,read_timeout_seconds)
        self.mutations.append(dict(arguments))
        self.wire.append(arguments["id"])
        if self.effect=="timeout":raise TimeoutError()
        if self.effect=="bad_receipt":return t.base.native.result("好的，你把 1 个青椒扔掉了。")
        if self.effect=="format":return t.base.native.result("[E_RULE] count 只在 world_now 那一块写了 count 时填（买几件、扔几件……），这件事不用填。")
        code=arguments["id"].removeprefix("throw-")
        desc={"pepper":" 3 个青椒（不新鲜了）","potato":" 2 个土豆（不新鲜了）","dish-51":"「白菜饺子」","tofu":" 1 块豆腐（不新鲜了）"}
        if self.effect!="unchanged":
            if code in self.cold:
                del self.cold[code]
                self.used-=1
            self.plates.pop(code,None)
            self.ingredients.pop(code,None)
        if self.effect=="changed":self.ingredients["potato"]="土豆 potato 2 个（新鲜）"
        if self.effect=="partial":self.ingredients["tofu"]="豆腐 tofu 1 块"
        if self.effect=="stop":
            control=self.plugin.owner_action_control
            control.stopped["travel"]=control.sequence+1
        return t.base.native.result("好的，你把"+desc[code]+"扔掉了。"+self.world.footer())

    async def test_real_receipts_then_cold_storage_and_departure(self):
        pair=self.home_turn()
        self.assertIn("throw-pepper",pair[1].system_prompt)
        self.assertNotIn("fridge-potato",pair[1].system_prompt)
        self.assertNotIn("fridge-dish-51",pair[1].system_prompt)
        await self.go(pair)
        self.assertEqual(self.ids(),["throw-pepper","throw-potato","throw-dish-51","fridge-dish-52","fridge-tofu"])
        self.assertEqual([x.get("count") for x in self.mutations],[3,2,None,None,1])
        self.assertEqual(len({x["request_id"] for x in self.mutations}),5)
        self.assertEqual(self.trips,[{"by":"walk","place":"park"}])
        self.assertEqual(self.plugin.review_stats["storage_throw"],3)
        rows=[r.item for r in ledger_for(self.plugin).completed if r.action=="discard"]
        self.assertEqual(len(rows),3)
        self.assertIn("青椒",str(rows))
        self.assertNotIn("豆腐",str(rows))

    async def test_space_freed_by_stale_food_can_hold_fresh_food(self):
        self.used=25
        await self.go(self.home_turn())
        self.assertEqual(self.ids()[:3],["throw-pepper","throw-potato","throw-dish-51"])
        self.assertEqual(self.ids()[3:],["fridge-dish-52","fridge-tofu"])

    async def test_quantity_change_before_second_disposal(self):
        self.effect="changed"
        await self.go(self.home_turn())
        self.assertIn("throw-pepper",self.ids())
        self.assertNotIn("throw-potato",self.ids())
        self.assertEqual(len(self.trips),1)

    async def test_fresh_remainder_is_not_discarded(self):
        self.plates={}
        self.cold={}
        self.effect="partial"
        self.ingredients={"tofu":"豆腐 tofu 2 块（其中 1 块不新鲜了）"}
        await self.go(self.home_turn())
        self.assertEqual(self.ids(),["throw-tofu","fridge-tofu"])
        self.assertEqual([x.get("count") for x in self.mutations],[1,1])

    async def test_ambiguous_discard_is_not_replayed_after_restart(self):
        self.effect="timeout"
        await self.go(self.home_turn())
        self.assertEqual(self.ids(),["throw-pepper"])
        self.assertEqual(self.plugin.review_stats["storage_throw"],0)
        del self.plugin.world_action_memory
        self.effect=""
        await self.go(self.home_turn())
        self.assertEqual(self.ids().count("throw-pepper"),1)
        self.assertNotIn("fridge-pepper",self.ids())
        self.assertIn("fridge-tofu",self.ids())
        self.assertEqual(len(self.trips),2)

    async def test_refusal_never_changes_one_unit_into_unbounded_discard(self):
        self.plates={}
        self.cold={}
        self.ingredients={"tofu":"豆腐 tofu 2 块（其中 1 块不新鲜了）"}
        self.effect="format"
        await self.go(self.home_turn())
        self.assertEqual(self.ids(),["throw-tofu"])
        self.assertEqual(self.mutations[0]["count"],1)
        self.assertEqual(self.plugin.review_stats["storage_throw"],0)

    async def test_wrong_receipt_not_claimed_or_retried(self):
        self.effect="bad_receipt"
        await self.go(self.home_turn())
        self.assertEqual(self.ids(),["throw-pepper"])
        self.assertFalse([r for r in ledger_for(self.plugin).completed if r.action=="discard"])
        self.assertTrue(world_attempts.storage_pending(self.plugin.world_action_memory,"throw-pepper"))
        self.assertEqual(self.plugin.review_stats["storage_throw"],0)

    async def test_mismatched_inventory_stops_and_holds_discard(self):
        self.effect="unchanged"
        await self.go(self.home_turn())
        self.assertEqual(self.ids(),["throw-pepper"])
        self.assertTrue(world_attempts.storage_pending(self.plugin.world_action_memory,"throw-pepper"))
        self.assertEqual(len(self.trips),1)

    async def test_owner_can_override_without_turning_stale_into_fridge_moves(self):
        await self.go(self.home_turn(auto=False,human="今天先别扔食物，去公园"))
        self.assertEqual(self.ids(),["fridge-dish-52","fridge-tofu"])
        self.assertEqual(len(self.trips),1)
        await self.go(self.home_turn(),skip_tidy=True)
        self.assertEqual(len(self.ids()),2)

    async def test_owner_stopping_during_cleanup_stops_subsequent_moves(self):
        self.effect="stop"
        self.assertTrue(action.is_local(await self.go(self.home_turn())))
        self.assertEqual(self.ids(),["throw-pepper"])
        self.assertFalse(self.trips)

    async def test_model_does_not_refrigerate_stale_or_throw_unmarked_food(self):
        pair=self.home_turn()
        self.assertTrue(action.is_local(await self.call(*pair,"world_do",id="eat-dish-51")))
        self.assertNotIn("eat-dish-51",pair[1].system_prompt)
        self.assertIn("eat-dish-52",pair[1].system_prompt)
        for code,count in (("fridge-pepper",3),("throw-tofu",2),("throw-potato",3),("throw-potato",True)):
            r=await self.call(*pair,"world_do",id=code,count=count)
            self.assertTrue(action.is_local(r),code)
        for code in ("fridge-dish-51","throw-dish-52","throw-potato","throw-eat-dish-51"):
            self.assertTrue(action.is_local(await self.call(*pair,"world_do",id=code)),code)
        self.assertEqual(self.ids(),[])
        self.assertFalse(action.is_local(await self.call(*pair,"world_do",id="throw-potato",count=2)))
        self.assertFalse(action.is_local(await self.call(*pair,"world_do",id="throw-dish-51")))
        self.assertEqual(self.ids(),["throw-potato","throw-dish-51"])

    async def test_stale_preview_cannot_authorize_later_disposal(self):
        pair=self.home_turn()
        self.ingredients["pepper"]="青椒 pepper 3 个（新鲜）"
        result=await self.call(*pair,"world_do",id="throw-pepper",count=3)
        self.assertTrue(action.is_local(result))
        self.assertEqual(self.ids(),[])
        self.assertFalse(self.trips)

    async def test_verified_disposal_goes_to_one_shot_session_only(self):
        original=self.world.call_tool_with_reconnect
        async def check_transport(tool_name,arguments,read_timeout_seconds):
            if str(arguments.get("id","")).startswith("throw-"):
                raise AssertionError("disposal must not use a reconnecting write")
            return await original(tool_name,arguments,read_timeout_seconds)
        self.world.call_tool_with_reconnect=check_transport
        pair=self.home_turn()
        await self.go(pair)
        self.assertEqual(self.wire,["throw-pepper","throw-potato","throw-dish-51"])
        self.assertTrue(action.is_local(await self.call(*pair,"world_do",id="throw-pepper",count=3)))
        self.assertEqual(self.wire.count("throw-pepper"),1)

    async def test_missing_durable_reservation_does_not_risk_a_second_throw(self):
        pair=self.home_turn()
        with patch.object(self.plugin.world_action_memory.attempts,"record",side_effect=OSError()):
            await self.go(pair)
        self.assertEqual(self.ids(),[])
        self.assertEqual(len(self.trips),1)

    async def test_older_cleanup_yields_to_owner_change_before_first_throw(self):
        pair=self.home_turn()
        self.plugin.owner_action_control.sequence+=1
        await self.go(pair)
        self.assertEqual(self.ids(),[])
        self.assertEqual(len(self.trips),1)

    async def test_ambiguous_labels_never_turn_into_bulk_disposal(self):
        self.ingredients={"pepper":"青椒 pepper 5 个（部分不新鲜了）"}
        self.plates={"dish-51":"· 白菜饺子 eat-dish-51、eat-dish-52 —— 2 盘，其中一盘不新鲜了"}
        await self.go(self.home_turn())
        self.assertEqual(self.ids(),[])
        self.assertEqual(len(self.trips),1)


if __name__=="__main__":
    main()
