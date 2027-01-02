"""Only synthetic overviews, receipts and an isolated kitchen are used here."""
from datetime import datetime
from unittest import IsolatedAsyncioTestCase, TestCase, main

import test_garden_decisions as fixture
from test_resident_choices import FIELD
from test_world_action_checks import result
from data.plugins.dafeiyu_dialogue import action_continuity as action
from dafeiyu.world import garden
from dafeiyu.world.observation import SHANGHAI


MIDNIGHT=datetime(2027,1,1,tzinfo=SHANGHAI).timestamp()


def facts(text,seen=MIDNIGHT+180,now=MIDNIGHT+181):
    return garden.summary(garden.plots(text),seen,now,{"青菜":2})


class PlotTiming(TestCase):
    def test_cross_year_clock_never_proves_a_harvest(self):
        raw="· 1 号畦：青菜，明天 00:03 可采收"
        first=facts(raw,MIDNIGHT-10,MIDNIGHT-5)
        self.assertEqual(first["逐畦所见"]["1"]["现场预计"],"01-01 00:03")
        self.assertNotIn("按当前菜单核对",facts(raw,MIDNIGHT-10))
        for delta in (-1,0,1):
            current=facts(raw.replace("明天","今天"),MIDNIGHT+170,MIDNIGHT+180+delta)
            self.assertEqual(bool(current["逐畦所见"]["1"].get("到点待复核")),delta>=0)
            self.assertNotIn("可采畦号",current["按当前菜单核对"]["青菜"])

    def test_due_but_explicitly_unverified_amount_is_not_pickable(self):
        packet=facts("· 1 号畦：青菜，预计今天 00:03 成熟，可采收 3 把，尚未复核")
        self.assertEqual(packet["按当前菜单核对"]["青菜"],{"尚缺份数":2})
        plot=packet["逐畦所见"]["1"]
        self.assertTrue(plot["到点待复核"])
        self.assertNotIn("现场可采",plot)

    def test_verified_current_amount_wins_over_forecast(self):
        packet=facts("· 1 号畦：青菜，今天 00:03 可采收，已复核，目前可采收 2 把")
        self.assertEqual(packet["逐畦所见"]["1"]["现场可采"],"2把")
        self.assertEqual(packet["按当前菜单核对"]["青菜"]["可采畦号"],["1"])
        self.assertNotIn("到点待复核",packet["逐畦所见"]["1"])

    def test_explicit_unchecked_deadline_without_a_clock_cannot_supply_an_amount(self):
        packet=facts("· 1 号畦：青菜，可采收3把，到期未复核\n· 11 号畦：青菜，已到点待复核，可采收1把")
        self.assertNotIn("可采畦号",packet["按当前菜单核对"]["青菜"])
        for row in packet["逐畦所见"].values():
            self.assertNotIn("现场可采",row)
            self.assertNotIn("现场预计",row)

    def test_pending_inventory_does_not_cancel_verified_plot(self):
        packet=facts("· 1 号畦：青菜，今天 00:03 可采收，已复核，可采收2把，库存变更未确认")
        self.assertEqual(packet["逐畦所见"]["1"]["现场可采"],"2把")

    def test_watering_updates_only_water_evidence(self):
        packet=facts("· 1 号畦：青菜，缺水，有杂草，已浇水\n· 11 号畦：青菜，已浇水，仍缺水")
        self.assertEqual(packet["逐畦所见"]["1"]["照料依据"],["杂草"])
        self.assertEqual(packet["逐畦所见"]["11"]["照料依据"],["缺水"])

    def test_other_plot_cannot_supply_a_yield_after_deadline(self):
        packet=facts("· 1 号畦：青菜，今天 00:03 可采收，11 号畦：番茄，已成熟，可采收4把\n"
                     "· 11 号畦：番茄，刚播种")
        self.assertNotIn("可采畦号",packet["按当前菜单核对"]["青菜"])
        self.assertTrue(packet["逐畦所见"]["1"]["到点待复核"])
        self.assertEqual(packet["成熟依据"]["11"],"未熟")

    def test_dry_neighbor_cannot_undo_watering(self):
        packet=facts("· 1 号畦：青菜，已浇水，11号畦缺水\n· 11 号畦：青菜，缺水")
        self.assertNotIn("照料依据",packet["逐畦所见"]["1"])
        self.assertEqual(packet["逐畦所见"]["11"]["照料依据"],["缺水"])

    def test_other_plot_cannot_erase_confirmed_harvestable_quantity(self):
        packet=facts("· 11 号畦：青菜，已成熟，可采收 2 把，1号畦还未成熟\n· 1 号畦：青菜，刚播种")
        self.assertEqual(packet["成熟依据"],{"11":"已熟","1":"未熟"})
        self.assertEqual(packet["逐畦所见"]["11"]["现场可采"],"2把")

    def test_picked_amount_does_not_carry_forward_to_unripe_remainder(self):
        packet=facts("· 11 号畦：青菜，可采收4把，已采收1把，剩余3把还没成熟")
        self.assertEqual(packet["成熟依据"]["11"],"未熟")
        self.assertNotIn("现场可采",packet["逐畦所见"]["11"])
        self.assertNotIn("可采畦号",packet["按当前菜单核对"]["青菜"])

    def test_explicit_remaining_quantity_and_duplicate_rows(self):
        packet=facts("· 11 号畦：青菜，已采收1把，目前可采收2把，剩余3把还没成熟\n"
                     "· 1 号畦：青菜，已成熟\n· 1 号畦：青菜，刚播种")
        self.assertEqual(packet["逐畦所见"]["11"]["现场可采"],"2把")
        self.assertEqual(packet["按当前菜单核对"]["青菜"]["可采畦号"],["11"])
        self.assertNotEqual(packet["成熟依据"]["1"],"已熟")

    def test_partial_readiness_without_a_pick_remains_valid(self):
        packet=facts("· 11 号畦：青菜，可采收2把，剩余3把还没成熟")
        self.assertEqual(packet["逐畦所见"]["11"]["现场可采"],"2把")
        self.assertEqual(packet["按当前菜单核对"]["青菜"]["可采畦号"],["11"])


class DelayedViews(IsolatedAsyncioTestCase):
    setUp=fixture.GardenDecisions.setUp
    snapshot=fixture.GardenDecisions.snapshot
    garden_view=fixture.GardenDecisions.garden_view
    prepare=fixture.GardenDecisions.prepare
    transport=fixture.GardenDecisions.transport
    call=fixture.GardenDecisions.call

    async def test_native_menu_preserves_plot_boundary_in_decision_packet(self):
        await self.prepare()
        packet=self.garden_view("· 1 号畦：青菜，今天 08:54 可采收，11号畦：番茄，已成熟，可采收4个\n"
                                "· 11 号畦：番茄，已浇水，1号畦缺水")
        self.assertNotIn("可采畦号",packet["按当前菜单核对"]["青菜"])
        self.assertTrue(packet["逐畦所见"]["1"]["到点待复核"])
        self.assertNotIn("照料依据",packet["逐畦所见"]["11"])
        self.assertFalse(self.writes or self.reads)

    async def test_reads_started_before_watering_and_pick_cannot_replace_new_menu(self):
        for code,receipt in (("water","好的，你给 2 畦地浇了水。"),
                             ("pick-11","好的，你从 11 号畦摘了 1 把青菜，剩余 3 把还没成熟。")):
            self.garden_view("· 1 号畦：青菜，缺水\n· 11 号畦：青菜，可采收4把")
            event,request=self.pair
            turn=event.get_extra(action.KEY)
            tool=request.func_tool.get_tool("world_now")
            old_args,new_args={},{"full":True}
            action.before_read(event,tool,old_args)
            old=result(self.now)
            self.results=[receipt]
            await self.call(event,request,"world_do",id=code)
            self.assertEqual(self.writes[-1],("world_do",{"id":code}))
            self.clock+=1
            action.before_read(event,tool,new_args)
            latest=self.snapshot(place="市民菜园",extra="· 1 号畦：青菜，已浇水\n· 11 号畦：青菜，剩余3把还没成熟\n"+FIELD)
            action.observe(self.plugin,event,tool,result(latest),new_args)
            menu=action.current_menu(turn,self.clock)
            self.assertIsNotNone(menu)
            action.observe(self.plugin,event,tool,old,old_args)
            self.assertIs(action.current_menu(turn,self.clock),menu)
            self.assertFalse(menu.field_rows["1"].care)
            self.assertIs(menu.field_rows["11"].ripe,False)

    async def test_late_pick_does_not_recredit_stock_or_rewrite_other_plot(self):
        await self.prepare()
        old=self.clock
        self.clock+=5
        await self.prepare("青菜 greens 2 把、番茄 tomato 1 个")
        raw="好的，你从 11 号畦摘了 1 把青菜，剩余 3 把还没成熟。"
        rows="· 1 号畦：青菜，已浇水，已成熟\n· 11 号畦：青菜，剩余3把还没成熟"
        before=self.garden_view(rows)
        self.food.push([("action",old,raw,"pick-11")],3)
        await self.food.job
        after=self.garden_view(rows)
        self.assertEqual(before,after)
        self.assertEqual(after["按当前菜单核对"]["青菜"],{"尚缺份数":1,"可采畦号":["1"]})
        self.assertEqual(self.food.cache[1]["book"]["pantry"]["stock"]["青菜"],2)
        self.assertFalse(self.writes or self.reads)


if __name__=="__main__":main(argv=["garden-timing"])
