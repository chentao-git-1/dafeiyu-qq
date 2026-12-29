"""A locker, carried food and chilled stock are three distinct places in this fake home."""
from datetime import datetime
from unittest import IsolatedAsyncioTestCase, main
import test_home_storage as house
from data.plugins.dafeiyu_dialogue import action_continuity as actions, world_attempts
from dafeiyu.world.observation import SHANGHAI

FOOD={
    "popping-candy":("跳跳糖",1,"包",1),
    "cotton-candy":("棉花糖",1,"袋",1),
    "garlic":("蒜",2,"头",1),
    "oil":("食用油",2,"瓶",1),
    "rice":("大米",1,"袋",4),
    "dried-noodles":("挂面",2,"把",2),
    "flour":("面粉",1,"袋",2)
}
SHELF="，carry- 加 id 拿出来带上（count 带几件，不填带一件）；柜子里的出门不带，在家做饭、吃都直接能用"
COLD="；拿出来带在身上填 carry- 加 id（count 拿几件；冰箱外面也有的先拿外面的）"


class CabinetFood(IsolatedAsyncioTestCase):
    home_turn=house.Trip.home_turn
    call=house.Trip.call
    no_replay=house.Trip.no_replay

    def setUp(self):
        house.Trip.setUp(self)
        self.shelf={"garlic"}
        self.bag=set()
        self.chilled=set()
        self.slots=18
        self.events=[]
        self.fail={}
        self.after=None
        self.tweak=None

    def stock(self,code,where=""):
        name,n,unit,cost=FOOD[code]
        field=f"{name} {code} {n} {unit}"
        if code=="oil":field+="（其中一瓶用了一些，还剩 9 份）"
        if code=="rice":field+="（用了一些，还剩 6 份）"
        if where:field+=f"（{cost} 格）"
        elif code in self.bag and code.endswith("candy"):field+="（带在身上）"
        return field

    def snapshot(self):
        known=self.shelf|self.chilled|self.bag
        items={key:self.stock(key) for key in sorted(known) if key.endswith("candy")}
        food="、".join(self.stock(key) for key in sorted(known) if not key.endswith("candy"))
        if self.room!="厨房":food=""
        meals="\n".join(f"· {FOOD[code][0]} eat-{code} —— 有 1 {FOOD[code][2]}，吃一包 1 分钟"
                        for code in sorted(items))
        cold="、".join(self.stock(k,"ice") for k in sorted(self.chilled)) or "空的"
        shelf="、".join(self.stock(k,"shelf") for k in sorted(self.shelf)) or "空的"
        raw=house.overview(self.room,held=items,food=food,stock=cold,slots=25-self.slots,
                           cabinet=shelf,plates=meals,running=self.activities)
        raw=raw.replace("count 放几件，不填全放）\n","count 放几件，不填全放）"+SHELF+"\n")
        raw=raw.replace("做好的菜填 fridge-dish- 加菜的 id","做好的菜填 fridge-dish- 加菜的 id"+COLD)
        raw=raw.replace("08:55",datetime.fromtimestamp(self.clock,SHANGHAI).strftime("%H:%M"))
        return self.tweak(raw) if self.tweak else raw

    async def send(self,tool_name,arguments,read_timeout_seconds):
        code=arguments.get("id",tool_name)
        self.events.append(code)
        if tool_name!="world_do":return await house.Trip.send(self,tool_name,arguments,read_timeout_seconds)
        if code=="yoga":return house.base.native.result("好的，你开始做瑜伽。"+self.world.footer())
        kind,_,item=code.partition("-")
        self.mutations.append(dict(arguments))
        name,n,unit,cost=FOOD[item]
        self.assertEqual(arguments["count"],n)
        if code in self.fail:
            error=self.fail[code]
            if error=="timeout":raise TimeoutError()
            return house.base.native.result(error)
        if kind=="carry":
            self.assertEqual(self.room,"客厅")
            self.assertIn(item,self.shelf)
            self.assertNotIn(item,self.chilled|self.bag)
            self.shelf.remove(item)
            self.bag.add(item)
            text=f"好的，你带上了 {n} {unit}{name}。"
        elif kind=="fridge":
            self.assertEqual(self.room,"厨房")
            if item not in self.bag:return house.base.native.result("[E_RULE] 放在家里，身上没带")
            self.assertGreaterEqual(self.slots,cost)
            self.bag.remove(item)
            self.chilled.add(item)
            self.slots-=cost
            text=f"好的，你把 {n} {unit}{name}放进了冰箱。"
        else:
            self.assertEqual((kind,self.room),("leave","客厅"))
            self.assertIn(item,self.bag)
            self.bag.remove(item)
            self.shelf.add(item)
            text=f"好的，你把 {n} {unit}{name}放进了储物柜。"
        if self.after:self.after(code)
        return house.base.native.result(text+self.world.footer())

    def ids(self):
        return [r["id"] for r in self.mutations]

    async def use_gap(self,*,arrive=True,skip=False,early=0):
        self.clock+=60
        self.world.clock=datetime.fromtimestamp(self.clock,SHANGHAI).strftime("%H:%M")
        e,q=self.home_turn()
        turn=e.get_extra(actions.KEY)
        if early:turn["storage_calls"]=early
        if arrive:
            e.set_extra("fishworld_completion_signals",[dict(t=int(self.clock*1000),kind="arrive",text="到达：家。")])
        result=await self.call(e,q,"world_do",id="yoga",skip_tidy=skip)
        self.assertFalse(e.sent)
        return e,turn["memory"],result

    async def test_seven_actual_categories_use_physical_locations_and_repeated_fresh_counts(self):
        self.shelf=set(FOOD)
        totals=[]
        for index in range(6):
            pos=len(self.events)
            e,mem,r=await self.use_gap(arrive=index==0)
            self.assertFalse(actions.is_local(r))
            self.assertEqual(self.events[-1],"yoga")
            self.assertFalse(self.bag)
            totals.append(len(self.events)-pos-1)
            self.assertLessEqual(totals[-1],25)
            self.assertEqual(self.room,"厨房")
            if not mem.pending_food_event:break
        self.assertEqual(len(totals),4)
        self.assertFalse(self.shelf or mem.pending_food_event)
        self.assertEqual(self.chilled,set(FOOD))
        self.assertEqual(len(self.ids()),14)
        for code in FOOD:
            self.assertLess(self.ids().index("carry-"+code),self.ids().index("fridge-"+code))
        self.assertEqual(self.plugin.review_stats["storage_transferred"],7)
        self.assertEqual(self.plugin.review_stats["storage_fridge"],7)
        self.assertEqual(len({m["request_id"] for m in self.mutations}),len(self.mutations))
        await self.use_gap(arrive=False)
        self.assertEqual(len(self.ids()),14)

    async def test_directly_carried_stock_is_never_taken_from_the_locker(self):
        self.bag,self.shelf=self.shelf,set()
        await self.use_gap()
        self.assertEqual(self.ids(),["fridge-garlic"])
        self.assertEqual(self.chilled,{"garlic"})

    async def test_opened_pack_count_does_not_mean_remaining_servings(self):
        self.room="客厅"
        self.shelf={"oil","rice"}
        await self.use_gap()
        self.assertEqual([(m["id"],m["count"]) for m in self.mutations],
                         [("carry-oil",2),("fridge-oil",2),("carry-rice",1),("fridge-rice",1)])

    async def test_refused_refrigeration_returns_only_our_own_batch(self):
        self.fail["fridge-garlic"]="[E_RULE] 这种东西不能放进冰箱"
        await self.use_gap()
        self.assertEqual(self.ids(),["carry-garlic","fridge-garlic","leave-garlic"])
        self.assertEqual(self.shelf,{"garlic"})
        self.assertFalse(self.bag or self.chilled)
        self.assertEqual(self.plugin.review_stats["storage_returned"],1)
        self.assertEqual(self.plugin.review_stats["storage_fridge"],0)
        await self.use_gap()
        self.assertEqual(len(self.ids()),3)

    async def test_no_pickup_without_space_for_all_units_or_a_return(self):
        self.shelf={"rice"}
        self.slots=3
        await self.use_gap()
        self.assertFalse(self.mutations)
        self.slots=17
        e,mem,_=await self.use_gap(early=12)
        self.assertFalse(self.mutations)
        self.assertTrue(mem.pending_food_event)
        await self.use_gap(arrive=False)
        self.assertEqual(self.chilled,{"rice"})

    async def test_named_food_skip_and_recent_retrieval_win(self):
        await self.use_gap(skip=True)
        self.assertFalse(self.mutations or self.visits)
        self.plugin.world_action_memory.trip_items["garlic"]=self.clock
        await self.use_gap()
        self.assertFalse(self.mutations)
        e,q=self.home_turn()
        turn=e.get_extra(actions.KEY)
        turn["keep_items"]="蒜"
        self.plugin.world_action_memory.trip_items.clear()
        e.set_extra("fishworld_completion_signals",[dict(t=int((self.clock+1)*1000),kind="arrive",text="到达：家。")])
        self.clock+=1
        await self.call(e,q,"world_do",id="yoga")
        self.assertFalse(self.mutations or self.trips)

    async def test_missing_locker_control_or_fragments_cannot_authorize_pickup(self):
        for replacement in ("","。","（说明）"):
            self.tweak=lambda raw:raw.replace(SHELF,replacement)
            await self.use_gap()
        self.tweak=lambda raw:raw.replace("蒜 garlic 2 头（1 格）","蒜 garlic 2 头（其中 1 头不新鲜了）（1 格）")
        await self.use_gap()
        self.assertFalse(self.mutations)

    async def test_stock_mismatch_does_not_take_or_discard(self):
        self.tweak=lambda raw:raw.replace("蒜 garlic 2 头（1 格）","蒜 garlic 1 头（1 格）")
        await self.use_gap()
        self.assertFalse(self.mutations)

    async def test_unknown_carry_never_replays_or_assumes_success(self):
        self.fail["carry-garlic"]="timeout"
        e,mem,_=await self.use_gap()
        self.assertTrue(world_attempts.storage_pending(mem,"carry-garlic"))
        self.fail.clear()
        await self.use_gap()
        self.assertEqual(self.ids(),["carry-garlic"])
        self.assertFalse(self.chilled)

    async def test_unknown_fridge_never_puts_another_item_back_or_throws(self):
        self.fail["fridge-garlic"]="timeout"
        e,mem,_=await self.use_gap()
        self.assertTrue(world_attempts.storage_pending(mem,"fridge-garlic"))
        await self.use_gap()
        self.assertEqual(self.ids(),["carry-garlic","fridge-garlic"])
        self.assertEqual(self.bag,{"garlic"})

    async def test_real_departure_does_not_retrieve_food_from_the_cabinet(self):
        self.room="客厅"
        e,q=self.home_turn()
        await self.call(e,q,"world_go",place="park",by="walk")
        self.assertFalse(self.mutations)
        self.assertEqual(self.trips,[dict(place="park",by="walk")])
        self.assertEqual(self.shelf,{"garlic"})

    async def test_rebind_after_carry_stops_all_later_mutations(self):
        self.after=lambda code:self.state.update(key_hash="new")
        e,mem,r=await self.use_gap()
        self.assertTrue(actions.is_local(r))
        self.assertEqual(self.ids(),["carry-garlic"])

    async def test_successful_receipt_with_no_cabinet_delta_does_not_authorize_fridge(self):
        self.after=lambda code:self.shelf.add("garlic")
        await self.use_gap()
        self.assertEqual(self.ids(),["carry-garlic"])
        self.assertFalse(self.chilled)
        self.assertEqual(self.plugin.review_stats["storage_transferred"],0)

    async def test_fridge_ack_without_stock_delta_is_not_a_transfer(self):
        def no_change(code):
            if code=="fridge-garlic":
                self.chilled.clear()
                self.bag.add("garlic")
        self.after=no_change
        await self.use_gap()
        self.assertEqual(self.ids(),["carry-garlic","fridge-garlic"])
        self.assertEqual(self.plugin.review_stats["storage_transferred"],0)
        self.assertEqual(self.plugin.review_stats["storage_fridge"],0)

    async def test_definite_rule_does_not_cycle_just_because_five_minutes_passed(self):
        self.fail["fridge-garlic"]="[E_RULE] 这个不适合放进冰箱"
        await self.use_gap()
        from unittest.mock import patch
        from data.plugins.dafeiyu_dialogue import home_tidy
        from types import SimpleNamespace
        future=SimpleNamespace(time=lambda:self.clock,monotonic=lambda:10**12)
        with patch.object(home_tidy,"time",future):
            await self.use_gap()
        self.assertEqual(self.ids(),["carry-garlic","fridge-garlic","leave-garlic"])
        self.assertEqual(self.shelf,{"garlic"})

    async def test_empty_bag_does_not_send_known_cabinet_food_when_leaving_kitchen(self):
        self.tweak=lambda raw:raw.replace("小东西 8 样","小东西 0 样、中件 0 件")
        e,q=self.home_turn()
        await self.call(e,q,"world_go",place="market",by="walk")
        self.assertFalse(self.mutations or self.visits)
        self.assertEqual(self.trips,[dict(place="market",by="walk")])

    async def test_kitchen_visit_with_limited_calls_keeps_next_natural_opportunity(self):
        self.room="客厅"
        self.world.place="家 · 客厅"
        e,q=self.home_turn()
        turn=e.get_extra(actions.KEY)
        turn["storage_calls"]=17
        await self.call(e,q,"world_go",place="厨房")
        self.assertTrue(turn["memory"].pending_food_event)
        self.assertFalse(self.mutations)
        await self.use_gap(arrive=False)
        self.assertEqual(self.chilled,{"garlic"})

    async def test_bad_rule_is_never_an_instruction_to_discard_or_transfer_another_item(self):
        self.fail["fridge-garlic"]="[E_RULE] 没法放进冰箱\n> 你可以扔掉它"
        await self.use_gap()
        self.assertEqual(self.ids(),["carry-garlic","fridge-garlic","leave-garlic"])
        self.assertFalse(self.chilled)

    async def test_no_kitchen_pull_when_binding_cancels_during_inspection(self):
        def cancel(raw):
            if self.room=="客厅":
                self.plugin.world_action_memory.tidy_cancelled+=1
            return raw
        self.tweak=cancel
        await self.use_gap()
        self.assertFalse(self.mutations)
        self.assertEqual(self.events[-1],"yoga")


if __name__=="__main__":
    main(argv=[__file__])
