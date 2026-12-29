"""Exercise packing through native AstrBot calls against an offline, changing household."""
import asyncio
from unittest import IsolatedAsyncioTestCase, TestCase, main

import test_autonomous_actions as base
from data.plugins.astrbot_plugin_fishworld import fishing, heartbeat_travel
from dafeiyu.world.home_storage import Home
from data.plugins.dafeiyu_dialogue import action_continuity as action
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for


OWNED={
    "bike-lock":"车锁 bike-lock 1 把（带在身上）",
    "cat-food":"猫粮 cat-food 3 袋（身上带着 1 袋）",
    "rod-bamboo":"竹竿 rod-bamboo 1 根（还新，用过几回）（带在身上）",
    "bait-shrimp":"活虾饵 bait-shrimp 2 盒（其中一盒用了一些，还剩 6 只）（身上带着 1 盒，其中一盒用了一些，还剩 5 只）",
    "fish-stool":"折叠钓凳 fish-stool 1 张（1 张带在身上）",
    "notebook":"笔记本（海浪） notebook 1 本（带在身上）",
    "seasick-pill":"晕船药 seasick-pill 1 板（带在身上）",
    "seed-garlic":"蒜种 seed-garlic 1 袋（带在身上）",
    "manure":"农家肥 manure 4 袋（带在身上）",
}
FOOD="盐 salt 1 袋、青椒 pepper 3 个、土豆 potato 2 个（快坏了）、豆腐 tofu 2 块、大白菜 cabbage 1 颗（用了一些，还剩 1 份）、牛奶 milk 1 盒（已变质）"
FRIDGE="青椒 pepper 3 个（1 格）、豆腐 tofu 1 块（1 格）、白菜饺子 dish-51（1 格）"
CABINET="猫粮 cat-food 2 袋（6 格）、活虾饵 bait-shrimp 1 盒（1 格）"
PLATES="· 白菜饺子（好吃） eat-dish-51、eat-dish-52 —— 2 盘，一盘 15 分钟\n· 晕船药 eat-seasick-pill —— 有 1 板"


def overview(room="厨房",*,stock=FRIDGE,cabinet=CABINET,held=None,food=FOOD,plates=PLATES,slots=3,
             space=7,running="",extra="",visible=False):
    place="家 · "+room
    rows=["11-25 周三 08:55 · 晴","你在："+place]
    if running:rows.append("在做："+running)
    rows.extend(["身体：不饿","","你的家（住处）· 不想要的东西可以扔掉",room+"：家具",
                 "你的东西："+"、".join((held if held is not None else OWNED).values()),"身上带着：小东西 8 样"])
    if room=="厨房" or visible:
        rows.append(f"冰箱（中冰箱，放了 {slots} 格，最多 25 格；一盘菜一格）：{stock}。"
                    "world_do 填 fridge- 加吃的 id 放进冰箱（count 放几件，不填全放），做好的菜填 fridge-dish- 加菜的 id")
    if room=="客厅" or visible:
        rows.append(f"储物柜（客厅，60 格放了 {space} 格）：{cabinet}。world_do 填 leave- 加 id 把带着的放进柜子（count 放几件，不填全放）")
    rows.extend(["","别的房间（world_do 填那里的事就自己走过去；只过去看看，world_go 填房间名）："])
    if room!="厨房":rows.append("· 厨房：灶台、水池、中冰箱（放着 3 样）")
    if room!="客厅":rows.append("· 客厅：沙发、储物柜（放着 6 样东西）")
    if room=="厨房":rows.extend(["","你的食材（做饭用）："+food])
    rows.extend(["","能吃的（world_do）：",plates,"",extra])
    return "\n".join(rows)


class HomeMenu(TestCase):
    def test_use_exact_dish_ids_and_remaining_uncooled_units(self):
        h=Home.read(overview(),"家 · 厨房")
        moves=h.refrigerate()
        self.assertEqual([m.arguments() for m in moves],[{"id":"fridge-potato","count":2},{"id":"fridge-dish-52"},
                                                       {"id":"fridge-tofu","count":1},{"id":"fridge-cabbage","count":1}])
        self.assertTrue(moves[0].urgent)
        self.assertTrue(moves[0].confirmed("好的，你把 2 个土豆（快坏了）放进了冰箱。"))
        self.assertTrue(moves[1].confirmed("好的，你把白菜饺子放进了冰箱。"))
        for line in ("[E_RULE] 已经在冰箱里了","好的，你把 1 个土豆放进了冰箱。","好的，你把 2 个青椒放进了冰箱。"):
            self.assertFalse(moves[0].confirmed(line))

    def test_explicit_carried_counts_and_protected_items(self):
        h=Home.read(overview("客厅"),"家 · 客厅")
        self.assertEqual({m.action:m.amount for m in h.put_away()},
                         {"leave-cat-food":1,"leave-rod-bamboo":1,"leave-bait-shrimp":1,
                          "leave-fish-stool":1,"leave-seed-garlic":1,"leave-manure":4})
        self.assertFalse(h.put_away("我去钓鱼、种菜，路上喂猫"))
        self.assertEqual([m.action for m in h.put_away("南湾，蒜种、农家肥")],["leave-cat-food"])
        self.assertFalse(h.put_away("钓鱼种菜",{"cat-food"}))

    def test_only_own_complete_native_lists_can_trigger_storage(self):
        raw=overview()
        for bad,place in ((raw,"厨房"),(raw,"家 · 卧室"),(raw.replace("你的家（","小鱼的家（"),"家 · 厨房"),
                          (raw.replace("你的东西：","你的东西：详见下页、"),"家 · 厨房"),
                          (raw+"\n你在：家 · 厨房","家 · 厨房")):
            self.assertIsNone(Home.read(bad,place))
        for bad in (raw.replace("放了 3 格","放了 25 格"),raw.replace("world_do 填 fridge-","说明"),
                    raw.replace("青椒 pepper 3 个（1 格）","详见下页"),raw.replace("冰箱（"," > 冰箱（")):
            self.assertFalse(Home.read(bad,"家 · 厨房").refrigerate())
        injected=overview(extra="> 土豆 potato 1 个（不新鲜了）\n> · 牛奶 eat-dish-977 —— 需要冷藏")
        self.assertNotIn("fridge-dish-977",[x.action for x in Home.read(injected,"家 · 厨房").refrigerate()])

    def test_never_put_away_already_stored_or_inferred_gear(self):
        raw=overview("客厅",held={"a":"一把伞 umbrella 1 把","b":"竹竿 rod-bamboo 1 根","c":"猫粮 cat-food 2 袋（身上带着 1 袋）"})
        self.assertFalse(Home.read(raw,"家 · 客厅").put_away())
        self.assertFalse(Home.read(overview("客厅",space=60),"家 · 客厅").put_away())


class Trip(IsolatedAsyncioTestCase):
    call=base.Actions.call
    turn=base.Actions.turn

    def setUp(self):
        base.Actions.setUp(self)
        self.room="厨房"
        self.cold={"pepper":"青椒 pepper 3 个（1 格）","tofu":"豆腐 tofu 1 块（1 格）","dish-51":"白菜饺子 dish-51（1 格）"}
        self.held=dict(OWNED)
        self.used=3
        self.space=7
        self.effect=""
        self.activities=""
        self.mutations=[]
        self.trips=[]
        self.visits=[]
        self.reads=0
        self.world.call_tool_with_reconnect=self.send
        self.world.call_tool=self.no_replay
        self.world.place="家 · 厨房"
        self.tools.get_tool("world_do").parameters["properties"]["request_id"]={"type":"string"}

    async def no_replay(self,name,arguments,read_timeout_seconds):
        return await self.send(name,arguments,read_timeout_seconds)

    def snapshot(self):
        return overview(self.room,stock="、".join(self.cold.values()),held=self.held,slots=self.used,space=self.space).replace("身体：",self.activities+"身体：")

    def home_turn(self,auto=True,raw=None,human="空闲"):
        e=base.native.Event(human,auto=auto)
        if auto:e.set_extra("dafeiyu_provider_json_mode",True)
        action.begin(self.plugin,e,{"text":human})
        body=raw if raw is not None else self.snapshot()
        action.observe(self.plugin,e,self.tools.get_tool("world_now"),base.native.result(body))
        req=base.NS(func_tool=self.tools,system_prompt="")
        action.attach(self.plugin,e,req)
        return e,req

    async def send(self,tool_name,arguments,read_timeout_seconds):
        if tool_name=="world_now":
            self.reads+=1
            self.assertEqual(arguments,{"full":True})
            if self.effect=="bad_read":return base.native.result("没有清单")
            if self.effect=="read_timeout":raise TimeoutError()
            return base.native.result(self.snapshot())
        if tool_name=="world_go":
            if arguments.get("by"):
                self.trips.append(dict(arguments))
                return base.native.result("好的。08:56 出发：步行到公园（9 分钟）。\n—— 现在 08:55 · 在去公园的路上")
            target=arguments["place"]
            if target not in ("客厅","厨房"):return base.native.result("去公园有两种走法。"+self.world.footer())
            self.visits.append(target)
            self.room=target
            self.world.place="家 · "+self.room
            return base.native.result("好的，你走进了"+target+"。"+self.world.footer())
        if tool_name=="world_say":return base.native.result("消息已送到。"+self.world.footer())
        self.assertEqual(tool_name,"world_do")
        code=arguments["id"]
        self.mutations.append(dict(arguments))
        if code.startswith("carry-"):return base.native.result("好的，你带上了 1 根竹竿。"+self.world.footer())
        if self.effect=="timeout":raise TimeoutError()
        if self.effect=="rebind":self.state["key_hash"]="another"
        if self.effect=="stop":
            control=self.plugin.owner_action_control
            control.stopped["travel"]=control.sequence+1
        if self.effect=="reject":return base.native.result("[E_RULE] 装不下")
        if self.effect=="wrong":return base.native.result("好的，你把 1 个青椒放进了冰箱。")
        item=code.partition("-")[2]
        if code.startswith("fridge-"):
            self.assertEqual(self.room,"厨房")
            articles={"potato":("2 个土豆（快坏了）","土豆 potato 2 个（1 格）"),
                      "dish-52":("白菜饺子","白菜饺子 dish-52（1 格）"),
                      "tofu":("1 块豆腐","豆腐 tofu 2 块（1 格）"),
                      "cabbage":("1 颗大白菜","大白菜 cabbage 1 颗（1 格）")}
            spoken,stock=articles[item]
            if self.effect!="unchanged":
                self.cold[item]=stock
                self.used+=1
            if self.effect=="stock_changed":
                self.cold["tofu"]="豆腐 tofu 2 块（1 格）"
            return base.native.result("好的，你把 "+spoken+"放进了冰箱。"+self.world.footer())
        self.assertTrue(code.startswith("leave-"))
        self.assertEqual(self.room,"客厅")
        desc={"cat-food":"1 袋猫粮","rod-bamboo":"1 根竹竿","bait-shrimp":"1 盒活虾饵","fish-stool":"1 张折叠钓凳",
              "seed-garlic":"1 袋蒜种","manure":"4 袋农家肥"}
        self.held[item]=self.held[item].partition("（")[0]
        self.space+=1
        return base.native.result("好的，你把 "+desc[item]+"放进了储物柜，出门不带。"+self.world.footer())

    async def go(self,pair,**options):
        return await self.call(*pair,"world_go",place="park",by="walk",**options)

    def ids(self):return [x["id"] for x in self.mutations]

    async def test_lockers_before_pantry_then_original_trip(self):
        pair=self.home_turn()
        self.assertIn("fridge-potato",pair[1].system_prompt)
        self.assertNotIn("keep_items",self.tools.get_tool("world_go").parameters["properties"])
        result=await self.go(pair)
        self.assertFalse(action.is_local(result))
        self.assertEqual(self.ids(),["leave-cat-food","leave-rod-bamboo","leave-bait-shrimp","leave-fish-stool",
                         "leave-seed-garlic","leave-manure","fridge-potato","fridge-dish-52","fridge-tofu","fridge-cabbage"])
        self.assertNotIn("count",self.mutations[self.ids().index("fridge-dish-52")])
        self.assertTrue(all("request_id" in a for a in self.mutations))
        self.assertEqual(self.visits,["客厅","厨房"])
        self.assertEqual(self.trips,[{"place":"park","by":"walk"}])
        self.assertEqual(self.plugin.review_stats["storage_fridge"],4)
        self.assertEqual(self.plugin.review_stats["storage_leave"],6)
        self.assertTrue(any(r.action=="store" for r in ledger_for(self.plugin).completed))

    async def test_packing_can_start_in_bedroom_and_follow_fishing_plan(self):
        self.room="卧室"
        result=await self.go(self.home_turn(),keep_items="我去钓鱼，带豆腐和猫粮")
        self.assertFalse(action.is_local(result))
        self.assertEqual(self.ids(),["leave-seed-garlic","leave-manure","fridge-potato","fridge-dish-52","fridge-cabbage"])
        self.assertEqual(self.visits,["客厅","厨房"])
        self.assertEqual(self.trips,[{"place":"park","by":"walk"}])

    async def test_full_fridge_or_cabinet_does_not_prevent_departure(self):
        self.used,self.space=24,60
        await self.go(self.home_turn())
        self.assertEqual(self.ids(),["fridge-potato"])
        self.assertEqual(len(self.trips),1)

    async def test_preview_speech_and_override_never_tidy(self):
        pair=self.home_turn()
        await self.call(*pair,"world_go",place="park")
        await self.call(*pair,"world_say",fish="#502",text="我想去公园走走。")
        await self.go(pair,skip_tidy=True)
        self.assertEqual((self.reads,self.mutations,self.visits),(0,[],[]))
        self.assertEqual(self.trips,[{"place":"park","by":"walk"}])

    async def test_no_side_effects_for_private_room_look_or_foreign_home(self):
        pair=self.home_turn(auto=False,human="看看厨房有什么")
        await self.call(*pair,"world_go",place="厨房")
        await self.call(*pair,"world_go",place="park")
        await self.go(self.home_turn(raw=self.snapshot().replace("家 · 厨房","朋友家 · 厨房")))
        self.assertEqual((len(self.trips),self.reads,self.mutations),(1,0,[]))

    async def test_real_qq_departure_after_heartbeat_uses_fresh_inventory(self):
        self.activities="同时：泡杯茶慢慢喝（09:10 结束）\n"
        self.home_turn()
        self.clock+=57
        pair=self.turn("骑电动车去上班，下午还想钓鱼",auto=False)
        await self.call(*pair,"world_go",by="ebike",place="burger")
        self.assertEqual(self.trips,[{"by":"ebike","place":"burger"}])
        self.assertIn("leave-manure",self.ids())
        self.assertIn("fridge-potato",self.ids())
        self.assertNotIn("leave-fish-stool",self.ids())
        self.assertNotIn("leave-rod-bamboo",self.ids())
        self.assertNotIn("leave-bait-shrimp",self.ids())

    async def test_private_destination_and_held_items_not_forwarded(self):
        await self.go(self.home_turn(auto=False,human="去公园，带上豆腐和猫粮"))
        self.assertNotIn("fridge-tofu",self.ids())
        self.assertNotIn("leave-cat-food",self.ids())
        self.assertIn("fridge-potato",self.ids())
        self.assertIn("leave-manure",self.ids())
        self.assertEqual(self.trips,[{"by":"walk","place":"park"}])
        self.assertTrue(all(set(a)<={"id","count","request_id"} for a in self.mutations))

    async def test_urgent_or_explicit_direct_departures_and_plain_messages_do_not_pack(self):
        for human in ("我赶时间，直接去公园","先不用整理，去公园","今天全部带上"):
            await self.go(self.home_turn(auto=False,human=human))
        self.home_turn(auto=False,human="今天要收拾什么？")
        self.assertEqual((len(self.trips),self.reads,self.mutations),(3,0,[]))

    async def test_stale_home_snapshot_requires_an_authoritative_reread(self):
        self.home_turn()
        self.clock+=121
        self.effect="bad_read"
        await self.go(self.turn("去公园吧",auto=False))
        self.assertEqual((len(self.trips),self.reads,self.mutations),(1,1,[]))

    async def test_unknown_or_unavailable_inventory_preserves_the_trip(self):
        for effect in ("bad_read","read_timeout"):
            self.effect=effect
            await self.go(self.home_turn())
        self.assertEqual(len(self.trips),2)
        self.assertEqual(self.ids(),[])

    async def test_busy_keeps_activity_choice_and_recent_retrieval(self):
        await self.go(self.home_turn(raw=overview(running="做饭（09:30 结束）")))
        self.assertEqual(self.ids(),[])
        pair=self.home_turn()
        await self.call(*pair,"world_do",id="carry-rod-bamboo")
        await self.go(pair)
        self.assertIn("carry-rod-bamboo",self.ids())
        self.assertNotIn("leave-rod-bamboo",self.ids())
        self.assertNotIn("leave-bait-shrimp",self.ids())
        self.assertNotIn("leave-fish-stool",self.ids())
        self.assertIn("leave-manure",self.ids())

    async def test_tea_is_a_parallel_activity_not_a_reason_to_skip_packing(self):
        self.activities="同时：泡杯茶慢慢喝（09:10 结束）\n"
        await self.go(self.home_turn())
        self.assertIn("fridge-potato",self.ids())
        self.assertIn("leave-manure",self.ids())
        self.assertEqual(len(self.trips),1)

    async def test_washing_machine_can_run_during_packing(self):
        self.activities="在做：洗衣服（09:10 结束）\n"
        await self.go(self.home_turn())
        self.assertIn("fridge-potato",self.ids())
        self.assertIn("leave-manure",self.ids())
        self.assertEqual(len(self.trips),1)

    async def test_folding_overrides_parallel_tea(self):
        self.activities="在做：叠衣服（09:03 结束）\n同时：泡杯茶慢慢喝（09:10 结束）\n"
        await self.go(self.home_turn())
        self.assertFalse(self.ids())
        self.assertFalse(self.visits)
        self.assertEqual(len(self.trips),1)

    async def test_activity_beginning_after_preview_skips_storage(self):
        pair=self.home_turn()
        self.activities="在做：做饭（09:08 结束）\n同时：洗衣服（09:20 结束）\n"
        await self.go(pair)
        self.assertFalse(self.ids())
        self.assertFalse(self.visits)
        self.assertEqual(len(self.trips),1)

    async def test_resolved_fishing_destination_preserves_the_kit(self):
        pair=self.home_turn()
        self.plugin.world_action_memory.public_map.rows={"places":[("park","海边·北堤")]}
        await self.go(pair)
        self.assertIn("leave-cat-food",self.ids())
        self.assertFalse(any(item.startswith(("leave-bait","leave-rod","leave-fish")) for item in self.ids()))

    async def test_independent_kitchen_visit_only_refrigerates(self):
        self.room="卧室"
        pair=self.home_turn()
        await self.call(*pair,"world_go",place="厨房")
        self.assertEqual(self.ids(),["fridge-potato","fridge-dish-52","fridge-tofu","fridge-cabbage"])
        self.assertEqual(self.visits,["厨房"])
        self.assertFalse(self.trips)
        await self.go(pair,keep_items="去农场种菜，回来钓鱼")
        self.assertEqual(self.ids()[-1],"leave-cat-food")
        self.assertEqual(len(self.ids()),5)
        self.assertEqual(len(self.trips),1)

    async def test_stocks_are_checked_between_moves(self):
        self.effect="stock_changed"
        await self.go(self.home_turn())
        self.assertNotIn("fridge-tofu",self.ids())
        self.assertIn("fridge-cabbage",self.ids())
        self.assertEqual(len(self.trips),1)

    async def test_heartbeat_fishing_and_departure_wrappers_do_not_reenter_the_action_lock(self):
        e=base.native.Event("空闲",auto=True)
        fish=self.plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls
        scope=(e.unified_msg_origin,self.state["key_hash"])
        fish.follow_scope=lambda event:scope
        fish.watch_key_matches=lambda:True
        fish._heartbeat_current=lambda event,snapshot:True
        fish.lock=asyncio.Lock()
        fish._save=lambda:None
        fish._settings=lambda:{"heartbeat_enabled":True,"mode":"agent"}
        self.state.update(paused=False,cursor=1)
        raw=base.native.result(self.snapshot())
        e.set_extra("fishworld_heartbeat_snapshot",dict(scope=scope,at=self.clock,result=raw))
        req=base.NS(func_tool=self.tools,system_prompt="")
        heartbeat_travel.attach_travel_guard(fish,e,req)
        heartbeat_travel.attach_departure_check(fish,e,req)
        fishing.Fishing(fish).attach(e,req)
        action.begin(self.plugin,e,{"text":"空闲"})
        action.observe(self.plugin,e,self.tools.get_tool("world_now"),raw)
        action.attach(self.plugin,e,req)
        await asyncio.wait_for(self.go((e,req)),3)
        self.assertEqual((len(self.trips),len(self.mutations)),(1,10))

    async def test_changed_clothes_does_not_reuse_an_obsolete_home_inventory(self):
        pair=self.home_turn()
        memory=self.plugin.world_action_memory
        memory.revision+=1
        memory.view.footer("好的，你换上了毛衣。\n—— 现在 08:55 · 在家 · 厨房",self.clock)
        self.cold["potato"]="土豆 potato 2 个（1 格）"
        await self.go(pair)
        self.assertNotIn("fridge-potato",self.ids())
        self.assertIn("fridge-tofu",self.ids())
        self.assertEqual(len(self.trips),1)

    async def test_not_enough_room_and_no_automatic_discard(self):
        self.used=25
        await self.go(self.home_turn())
        self.assertTrue(self.ids())
        self.assertTrue(all(i.startswith("leave-") for i in self.ids()))
        self.assertEqual(len(self.trips),1)

    async def test_refusal_mismatch_or_stale_snapshot_never_retries_in_batch(self):
        for effect in ("reject","wrong","unchanged"):
            self.effect=effect
            # Exercise the original first-fridge failure in isolation.
            await self.go(self.home_turn(),keep_items="喂猫、种菜、钓鱼")
        self.assertEqual(self.ids(),["fridge-potato"]*3)
        self.assertEqual(len(self.trips),3)
        self.assertEqual(self.plugin.review_stats["storage_unconfirmed"],2)
        self.assertEqual(self.plugin.review_stats["storage_stock_unconfirmed"],1)

    async def test_lost_ack_never_replays_the_move_and_allows_other_actions(self):
        self.effect="timeout"
        await self.go(self.home_turn(),keep_items="喂猫、种菜、钓鱼")
        self.assertEqual(self.ids(),["fridge-potato"])
        self.assertEqual(self.plugin.review_stats["storage_fridge"],0)
        self.effect=""
        await self.go(self.home_turn())
        self.assertEqual(self.ids().count("fridge-potato"),1)
        self.assertIn("fridge-dish-52",self.ids())
        self.assertIn("leave-manure",self.ids())
        self.assertEqual(len(self.trips),2)
        self.assertEqual(self.plugin.review_stats["storage_fridge"],3)

    async def test_receipt_lost_then_recovered_by_stock_across_restart(self):
        self.effect="timeout"
        await self.go(self.home_turn(),keep_items="喂猫、种菜、钓鱼")
        self.assertTrue(self.plugin.world_action_memory.attempts.pending)
        del self.plugin.world_action_memory
        self.effect=""
        self.cold["potato"]="土豆 potato 2 个（1 格）"
        await self.go(self.home_turn())
        self.assertFalse(self.plugin.world_action_memory.attempts.pending)
        self.assertEqual(self.ids().count("fridge-potato"),1)
        self.assertEqual(self.plugin.review_stats["storage_fridge"],3)
        self.assertFalse(any("土豆" in r.item for r in ledger_for(self.plugin).completed))

    async def test_room_evidence_must_match_and_cannot_trigger_foreign_storage(self):
        self.room="客厅"
        pair=self.home_turn()
        self.room="另一个房间"
        self.effect="bad_read"
        await self.go(pair)
        self.assertFalse(self.mutations)
        self.assertEqual(len(self.trips),1)

    async def test_rebinding_cancels_the_rest_and_the_old_trip(self):
        self.effect="rebind"
        self.assertTrue(action.is_local(await self.go(self.home_turn())))
        self.assertEqual(self.ids(),["leave-cat-food"])
        self.assertFalse(self.trips)

    async def test_owner_stop_mid_pack_wins(self):
        self.effect="stop"
        self.assertTrue(action.is_local(await self.go(self.home_turn())))
        self.assertEqual(self.ids(),["leave-cat-food"])
        self.assertFalse(self.trips)


if __name__=="__main__":
    main()
