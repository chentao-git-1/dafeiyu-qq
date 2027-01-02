"""Current plot evidence through a bound simulated world turn and the kitchen cache."""
from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch

import test_resident_choices as ref
import test_fishworld_followthrough as native
from test_kitchen_evidence import TAKE
from data.plugins.astrbot_plugin_fishworld import kitchen
from data.plugins.dafeiyu_dialogue import action_continuity as action
from dafeiyu.world.observation import SHANGHAI


MENU="""做饭（world_do 填 cook- 加菜的 id，count 做几份）：
· 时蔬汤 cook-veg —— 青菜 3、番茄 1｜锅一次 2 份｜一份 15 分钟"""
ROWS="""· 1 号畦：青菜，已成熟，可采收
· 11 号畦：青菜，刚播种，缺水
· 7 号畦：番茄，成熟了"""


class GardenDecisions(IsolatedAsyncioTestCase):
    snapshot=ref.ResidentChoices.snapshot
    call=ref.ResidentChoices.call
    transport=ref.ResidentChoices.transport

    def setUp(self):
        ref.ResidentChoices.setUp(self)
        self.fish=native.Fish(Path(self.temp.name))
        self.food=self.fish.kitchen=kitchen.Kitchen(self.fish)
        self.plugin.context.get_registered_star=lambda name:NS(activated=True,star_cls=self.fish)
        for name,value in (("permission",(3,0)),("warm_start",None)):
            guard=patch.object(kitchen,name,return_value=value)
            guard.start()
            self.addCleanup(guard.stop)

    def garden_view(self,rows=ROWS,epoch=3,manual=False):
        event=native.Event("好",auto=True,manual=manual)
        event.set_extra("dafeiyu_context_epoch",epoch)
        action.begin(self.plugin,event,{"text":"好"})
        req=NS(func_tool=self.tools,system_prompt="")
        self.now=self.snapshot(place="市民菜园",extra=rows+"\n"+ref.FIELD)
        action.observe(self.plugin,event,self.tools.get_tool("world_now"),ref.ref.result(self.now))
        action.attach(self.plugin,event,req)
        self.pair=event,req
        data=req.system_prompt.split("<!-- BEGIN_DAFEIYU_WORLD_CONTINUITY -->\n",1)[1].split("\n<!--",1)[0]
        return json.loads(data)["地里的活"]

    async def prepare(self,stock="青菜 greens 1 把、番茄 tomato 2 个"):
        raw=self.snapshot(place="家 · 厨房",extra="你的食材（做饭用）："+stock+"\n"+MENU)
        self.food.push([("view",self.clock,raw,""),("choice",self.clock,{"menu":["时蔬汤"]},"")],3)
        await self.food.job
        self.assertTrue(self.food.cache)
        return self.food.cache[1]

    async def test_shared_shortage_and_sufficient_stock_are_not_instructions(self):
        home=await self.prepare()
        self.assertEqual(home["estimate"]["missing"],{"青菜":2})
        before=json.dumps(home,sort_keys=True)
        field=self.garden_view()
        self.assertEqual(field["按当前菜单核对"],{"青菜":{"尚缺份数":2,"可采畦号":["1"]},
                                                "番茄":{"已核实份数足够":True,"可采畦号":["7"]}})
        self.assertEqual(field["逐畦所见"]["11"]["照料依据"],["缺水"])
        self.assertEqual(field["成熟依据"]["11"],"未熟")
        self.assertEqual(json.dumps(home,sort_keys=True),before)
        self.assertFalse(self.writes or self.reads)

    async def test_no_menu_no_guess_and_no_automatic_watering(self):
        field=self.garden_view("· 2 号畦：香菜，几片叶子，菜叶上有蚜虫，长了杂草\n· 3 号畦：空畦")
        self.assertEqual(field["逐畦所见"]["2"],{"作物":"香菜","长势":"几片叶子","照料依据":["杂草","虫害"]})
        self.assertIn("未知",field["成熟依据"]["2"])
        self.assertNotIn("按当前菜单核对",field)
        self.assertEqual(field["逐畦所见"]["3"],{"长势":"空畦"})
        self.assertFalse(self.writes or self.reads)

    async def test_estimates_never_become_confirmations_at_midnight(self):
        self.clock=datetime(2026,12,31,23,59,30,tzinfo=SHANGHAI).timestamp()
        await self.prepare()
        rows="· 1 号畦：青菜，明天 00:03 可采收，成长 80%\n· 11 号畦：青菜，尚未成熟"
        field=self.garden_view(rows)
        self.assertEqual(field["逐畦所见"]["1"]["现场预计"],"01-01 00:03")
        self.assertEqual(field["逐畦所见"]["1"]["长势"],"成长80%")
        self.assertNotEqual(field["成熟依据"]["1"],"已熟")
        self.assertNotIn("可采畦号",field["按当前菜单核对"]["青菜"])
        self.clock+=220
        field=self.garden_view("· 1 号畦：青菜，今天 00:03 可采收")
        self.assertTrue(field["逐畦所见"]["1"]["到点待复核"])
        self.assertNotEqual(field["成熟依据"]["1"],"已熟")
        self.assertNotIn("按当前菜单核对",field)
        self.assertFalse(self.writes or self.reads)

    async def test_old_dirty_unknown_and_disputed_stock(self):
        home=await self.prepare()
        self.assertNotIn("按当前菜单核对",self.garden_view(manual=True))
        home["book"]["pantry"]["unknown"]=["青菜"]
        self.assertNotIn("青菜",self.garden_view()["按当前菜单核对"])
        home["book"]["pantry"]["unknown"]=[]
        home["estimate"]["missing"]={"青菜":9}
        self.assertNotIn("青菜",self.garden_view()["按当前菜单核对"])
        home["book"]["dirty"]=self.clock
        self.assertNotIn("按当前菜单核对",self.garden_view())
        home["book"].pop("dirty")
        self.clock+=300
        self.assertNotIn("按当前菜单核对",self.garden_view())

    async def test_wrong_epoch_cannot_use_a_current_shortage(self):
        await self.prepare()
        self.assertIn("按当前菜单核对",self.garden_view())
        self.assertNotIn("按当前菜单核对",self.garden_view(epoch=4))

    async def test_same_time_pickup_and_queued_view_need_strictly_newer_inventory(self):
        await self.prepare()
        self.assertEqual(self.garden_view()["按当前菜单核对"]["青菜"]["尚缺份数"],2)
        self.food.tool(self.pair[0],"world_do",{"id":"take-lunch"},TAKE)
        self.assertNotIn("按当前菜单核对",self.garden_view())
        await self.food.job
        await self.prepare()
        self.assertNotIn("按当前菜单核对",self.garden_view())
        self.clock+=1
        await self.prepare("青菜 greens 4 把、番茄 tomato 1 个")
        self.assertTrue(self.garden_view()["按当前菜单核对"]["青菜"]["已核实份数足够"])
        self.assertFalse(self.reads or self.writes)

    async def test_late_pickup_invalidates_only_the_older_view(self):
        await self.prepare()
        start=self.clock
        self.clock+=20
        self.food.push([("action",start+5,TAKE,"take-lunch")],3)
        await self.food.job
        self.assertNotIn("按当前菜单核对",self.garden_view())
        await self.prepare("青菜 greens 2 把、番茄 tomato 1 个")
        self.food.push([("action",start+5,TAKE,"take-lunch")],3)
        await self.food.job
        self.assertEqual(self.garden_view()["按当前菜单核对"]["青菜"]["尚缺份数"],1)
        self.assertFalse(self.reads or self.writes)

    async def test_absence_of_a_shortage_is_not_proof_of_stock(self):
        home=await self.prepare()
        home["estimate"]["missing"]={}
        with patch.object(kitchen.evidence,"current_shortages",return_value={}) as checked:
            facts=self.garden_view()["按当前菜单核对"]
        checked.assert_called_once()
        self.assertNotIn("青菜",facts)
        self.assertTrue(facts["番茄"]["已核实份数足够"])

    async def test_partial_pick_uses_chosen_count_then_requires_new_stock(self):
        await self.prepare()
        field=self.garden_view("· 11 号畦：青菜，可采收4把")
        self.assertEqual(field["逐畦所见"]["11"]["现场可采"],"4把")
        self.assertEqual(field["按当前菜单核对"]["青菜"],{"尚缺份数":2,"可采畦号":["11"]})
        raw="好的，你从 11 号畦摘了 1 把青菜，剩余 3 把还没成熟。"
        self.results=[raw]
        result=await self.call(*self.pair,"world_do",id="pick-11",count=1)
        self.assertEqual(self.writes,[("world_do",{"id":"pick-11","count":1})])
        self.clock+=1
        self.food.tool(self.pair[0],"world_do",self.writes[0][1],action.raw_text(result))
        remaining=self.garden_view("· 11 号畦：青菜，剩余 3 把还没成熟")
        self.assertNotIn("按当前菜单核对",remaining)
        self.assertEqual(remaining["成熟依据"]["11"],"未熟")
        await self.food.job
        self.assertNotIn("按当前菜单核对",self.garden_view())
        self.assertEqual(self.food.cache[1]["book"]["pantry"]["stock"]["青菜"],1)
        self.clock+=1
        await self.prepare("青菜 greens 2 把、番茄 tomato 2 个")
        field=self.garden_view("· 11 号畦：青菜，尚未成熟")
        self.assertEqual(field["按当前菜单核对"]["青菜"],{"尚缺份数":1})
        self.assertEqual(len(self.writes),1)

    async def test_stock_sufficient_does_not_block_an_explicit_pick(self):
        await self.prepare()
        field=self.garden_view()
        self.assertTrue(field["按当前菜单核对"]["番茄"]["已核实份数足够"])
        self.assertFalse(self.writes)
        await self.call(*self.pair,"world_do",id="pick-7",count=2)
        self.assertEqual(self.writes,[("world_do",{"id":"pick-7","count":2})])

    async def test_multiple_ripe_plots_share_one_deficit_and_zero_yield_is_not_ready(self):
        await self.prepare()
        field=self.garden_view("· 2 号畦：青菜，已成熟\n· 11 号畦：青菜，可采收 3 把\n· 9 号畦：青菜，可采收0把")
        self.assertEqual(field["按当前菜单核对"],{"青菜":{"尚缺份数":2,"可采畦号":["2","11"]}})
        self.assertFalse(self.writes or self.reads)

    async def test_plans_and_forecasts_do_not_prove_harvest_or_infer_a_cycle(self):
        await self.prepare()
        statuses=("可能成熟了","等天晴就可以收获了","快要成熟了","尚未达到可采收标准",
                  "估计再过三天就成熟了","成熟度100%","已成熟，已收完","刚播种")
        rows="\n".join(f"· {i} 号畦：青菜，{s}" for i,s in enumerate(statuses,1))
        field=self.garden_view(rows)
        self.assertNotIn("已熟",field["成熟依据"].values())
        self.assertEqual(field["按当前菜单核对"]["青菜"],{"尚缺份数":2})
        self.assertEqual(field["成熟依据"]["7"],"空畦")
        self.assertNotIn("现场预计",field["逐畦所见"]["8"])
        self.assertFalse(self.writes or self.reads)

    async def test_foreign_or_incomplete_kitchen_cannot_leak_into_plot_decisions(self):
        home=await self.prepare()
        token,_=self.food.cache
        self.food.cache=("other",home)
        self.assertNotIn("按当前菜单核对",self.garden_view())
        self.food.cache=(token,dict(home,estimate=None))
        field=self.garden_view()
        self.assertNotIn("按当前菜单核对",field)
        self.assertEqual(field["成熟依据"]["1"],"已熟")
        self.assertEqual(field["逐畦所见"]["11"]["照料依据"],["缺水"])

    async def test_zero_evidence_conflicts_quotes_and_negative_care(self):
        await self.prepare()
        rows=("> · 1 号畦：青菜，已成熟\n· 2 号畦：番茄，不缺水，未见虫害，没有杂草\n"
              "· 7 号畦：青菜，已成熟\n· 7 号畦：香菜，刚播种\n· 11 号畦：青菜，上次成熟了，今天还没熟")
        field=self.garden_view(rows)
        self.assertNotIn("1",field["成熟依据"])
        self.assertNotIn("照料依据",field["逐畦所见"]["2"])
        self.assertNotIn("青菜",field["按当前菜单核对"])
        self.assertFalse(self.writes or self.reads)


if __name__=="__main__":main(argv=["garden-decisions"])
