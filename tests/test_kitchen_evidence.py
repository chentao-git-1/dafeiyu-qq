"""Local kitchen queue, same-meal preferences and pantry snapshots. Synthetic records only."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, TestCase, main
from unittest.mock import AsyncMock, patch

from test_home_storage import overview
import test_fishworld_followthrough as native
from data.plugins.astrbot_plugin_fishworld import hosting, kitchen, meal_evidence as ev, meal_planner, plans
from data.plugins.astrbot_plugin_fishworld import main as world
from data.plugins.dafeiyu_dialogue import dinner_guests


NOW=datetime(2026,11,25,8,55,tzinfo=ev.ZONE).timestamp()
MENU="""做饭（world_do 填 cook- 加菜的 id，count 做几份）：
· 清炒青菜 cook-greens —— 青菜 1｜锅一次 2 份｜一份 10 分钟｜够做 3 份
· 青菜豆腐 cook-mix —— 青菜 1、豆腐 1｜锅一次 2 份｜够做 2 份
会做、现在差东西的：白米饭 cook-rice（差大米）"""
OPTIONS="本次可选（共用食材不叠加）"
TAKE="好的，你打包了白米饭，8 贝，还剩 99 贝，带在身上（吃：eat-dish-9）。"


def view(greens="青菜 greens 3 把（快过期）",plate="",menu=MENU,stock="空的"):
    return overview(held={},food=greens+"、豆腐 tofu 2 块",stock=stock,plates=plate,extra=menu)


def preference(peer,clock,taste,day="今天"):
    return f"小禾#{peer}（消息，{day} {clock}）：\n> 我{taste}吃清炒青菜。"


class Inventory(TestCase):
    def test_expired_and_unknown_batches_override_city_limits(self):
        for note,limit in (("已过期",0),("其中 1 把过期",2),("部分过期",None),("即将过期",3),("",3)):
            with self.subTest(note=note):
                b={}
                self.assertTrue(ev.capture(b,view("青菜 greens 3 把"+("（"+note+"）" if note else "")),NOW))
                calc=meal_planner.demands(b,{"清炒青菜":3},NOW)[-1]
                self.assertEqual(calc.get("逐道单独最多可做（不能重复占用食材）",{}).get("清炒青菜"),limit)
                deficit=0 if limit is None else 3-limit
                self.assertEqual(calc.get("按库存尚缺（食材份数）",{}).get("青菜",0),deficit)
                self.assertEqual("有临期标记，开饭前再核对" in calc,note=="即将过期")

    def test_stale_snapshot_cannot_reduce_ingredients_or_credit_a_plate(self):
        book={}
        raw=view(plate="· 白米饭 eat-dish-5 —— 自己做的，快过期")
        ev.capture(book,raw,NOW)
        for now in (NOW-1,NOW+300,NOW+86400):
            with self.subTest(now=now):
                remaining,need,partial,report=meal_planner.demands(book,{"清炒青菜":4,"白米饭":1},now)
                self.assertEqual(remaining,{"清炒青菜":4,"白米饭":1})
                self.assertEqual((need,partial),({},{}))
                self.assertIn("库存状态",report)
                self.assertNotIn("逐道单独最多可做（不能重复占用食材）",report)
        for raw2 in (view("详见下一页"),view().replace("你的食材（做饭用）：","")):
            b=dict(book)
            ev.capture(b,raw2,NOW+1)
            self.assertFalse(ev.current_pantry(b,NOW+1))
        midnight=datetime(2026,11,26,tzinfo=ev.ZONE).timestamp()
        self.assertFalse(ev.current_pantry({"pantry":dict(book["pantry"],at=midnight-1)},midnight))

    def test_duplicate_views_partial_spoilage_and_plate_ids(self):
        plate=("· 白米饭 eat-dish-1、eat-dish-2 —— 自己做的，快过期\n"
               "· 白米饭 eat-dish-3 —— 已过期\n· 煎蛋 eat-dish-4 —— 没吃完")
        raw=view("青菜 greens 3 把",plate,stock="青菜 greens 1 把（已过期）（1 格）、白米饭 dish-1（1 格）")
        foods=hosting.observed(raw,NOW)["已见食材及食物（剔除明确不新鲜部分）"]
        self.assertEqual(foods["白米饭"],"2盘")
        self.assertNotIn("煎蛋",foods)
        book={}
        for at in (NOW,NOW,NOW+1):
            ev.capture(book,raw,at)
            pan=ev.current_pantry(book,at)
            self.assertEqual(pan["stock"]["青菜"],2)
            self.assertEqual(pan["plates"],{"白米饭":2})
            self.assertNotIn("increase",pan)
            self.assertEqual(meal_planner.demands(book,{"白米饭":3},at)[0],{"白米饭":1})

    def test_only_successful_collection_invalidates_and_older_receipts_cannot_rewind(self):
        for code,text in (("take-lunch",TAKE),("take-dish-1","好的，你把白米饭从冰箱取出来了。")):
            book={}
            ev.capture(book,view(),NOW)
            for bad in ("[E_RULE] "+text,"> "+text,"好的，你可以打包白米饭。"):
                self.assertFalse(ev.receipt_delta(book,"world_do",{"id":code},bad,NOW+1))
            self.assertTrue(ev.current_pantry(book,NOW+1))
            self.assertTrue(ev.receipt_delta(book,"world_do",{"id":code},text,NOW+3))
            ev.capture(book,view(),NOW+2)
            self.assertFalse(ev.current_pantry(book,NOW+3))
            ev.capture(book,view(),NOW+4)
            ev.receipt_delta(book,"world_do",{"id":code},text,NOW+3)
            self.assertTrue(ev.current_pantry(book,NOW+4))

    def test_same_time_replay_cannot_restore_a_dirty_inventory(self):
        b={}
        ev.capture(b,view(),NOW)
        self.assertEqual(ev.current_shortages(b,{"青菜":4},NOW),{"青菜":1})
        ev.receipt_delta(b,"world_do",{"id":"take-lunch"},TAKE,NOW)
        ev.capture(b,view(),NOW)
        self.assertFalse(ev.current_shortages(b,{"青菜":4},NOW))
        self.assertFalse(ev.current_menu(b,NOW))
        ev.capture(b,view(),NOW+1)
        self.assertEqual(ev.current_shortages(b,{"青菜":4},NOW+1),{"青菜":1})
        self.assertFalse(ev.current_shortages(b,{"青菜":4},NOW+301))

    def test_unchecked_packages_are_not_deficits_or_available_portions(self):
        state={"key_hash":"synthetic","binding":{"umo":"fixture"}}
        ev.observe(state,4,"world_now",{},view("青菜 greens 1 袋"),NOW)
        b=ev.scoped(state,4)
        self.assertIn("青菜",ev.current_pantry(b,NOW)["unknown"])
        self.assertFalse(ev.current_shortages(b,{"青菜":6},NOW))
        self.assertNotIn("清炒青菜",ev.current_menu(b,NOW))
        self.assertFalse(ev.current_pantry(ev.scoped(state,5),NOW))

    def test_replayed_guest_preference_conflicts_and_privacy_boundary(self):
        home=kitchen.fresh_home({})
        kitchen.remember_view(home,view(),NOW)
        for clock,word,day in (("08:50","不喜欢","今天"),("08:11","喜欢","今天"),("08:50","喜欢","昨天"),
                               ("08:50","不喜欢","今天"),("08:56","喜欢","今天"),("25:61","喜欢","今天")):
            kitchen.observe_people(home,preference(1,clock,word,day),NOW)
        dish=home["guests"]["小禾#1"]["清炒青菜"]
        self.assertEqual(dish,["不爱吃",NOW-300])
        kitchen.observe_people(home,preference(1,"08:50","喜欢"),NOW)
        self.assertEqual(home["guests"]["小禾#1"]["清炒青菜"][0],"待核实")
        kitchen.observe_people(home,preference(2,"08:50","喜欢"),NOW,cutoff=NOW-200)
        kitchen.observe_people(home,preference(2,"08:54","喜欢").replace("。","？"),NOW)
        self.assertNotIn("小禾#2",home["guests"])


class Pipeline(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        folder=root/"fish"
        folder.mkdir()
        learning=root/"dafeiyu_dialogue"/"learning.db"
        learning.parent.mkdir()
        with closing(sqlite3.connect(learning)) as db:
            db.executescript("CREATE TABLE context_privacy_clock(id INTEGER,epoch INTEGER);"
                             "INSERT INTO context_privacy_clock VALUES(1,4);"
                             "CREATE TABLE privacy_barriers(platform TEXT,at REAL);")
        self.now=NOW
        self.enterContext(patch.object(kitchen,"time",NS(time=lambda:self.now)))
        self.state={"binding":{"umo":"dafeiyu-qq:FriendMessage:fixture"},"key_hash":"synthetic"}
        self.extra={"dafeiyu_context_epoch":4,"fishworld_intent_eligible":True}
        self.event=NS(get_extra=self.extra.get,message_str="厨房有什么能做的？")
        self.plugin=NS(path=folder/"state.json",store=NS(data=self.state),storage_error=False,
                       follow_scope=lambda e:True,watch_key_matches=lambda:True)
        self.k=kitchen.Kitchen(self.plugin)
        self.addAsyncCleanup(self.k.close)
        await self.feed("world_now",{},view())

    async def feed(self,kind,args,text):
        self.k.tool(self.event,kind,args,text)
        await self.k.queue.join()
        self.assertIsNotNone(self.k.cache)

    def packet(self,raw="",offer=None):
        return self.k.offer(self.event,raw,True,self.now,self.now,offer if offer is not None else {"plans":[{"title":"做饭"}]})

    async def test_real_menu_preference_and_latest_view_win_over_cache(self):
        offer={"plans":[{"title":"做饭"}]}
        self.packet(offer=offer)
        self.k.decide(self.event,offer,{"kitchen":{"menu":["清炒青菜"],"taste":{"清炒青菜":"想尝试"}}})
        await self.k.queue.join()
        row=self.packet()[OPTIONS]["清炒青菜"]
        self.assertEqual(row,{"单独最多可做":3,"用到临期食材":["青菜"],"自记口味":"想尝试"})
        self.now+=2
        changed=self.packet(view("青菜 greens 3 把（已过期）"))
        self.assertNotIn(OPTIONS,changed)
        self.assertNotIn("上次快不新鲜",changed)
        self.assertEqual(changed["按盘点尚缺"],{"青菜":1})
        await self.k.queue.join()
        self.assertEqual(self.packet()["按盘点尚缺"],{"青菜":1})
        self.now+=1
        await self.feed("world_now",{},view(menu=""))
        self.assertNotIn(OPTIONS,self.packet())
        self.assertNotIn("会做但上次有缺项",self.packet())
        self.now+=300
        packet=self.packet()
        for key in ("按盘点尚缺","上次可用份数","上次快不新鲜",OPTIONS,"买菜试算非决定"):
            self.assertNotIn(key,packet)
        self.assertEqual(packet["她自己的口味"],{"清炒青菜":"想尝试"})

    async def test_live_view_can_overtake_a_queued_receipt_only_if_newer(self):
        self.now+=1
        self.k.tool(self.event,"world_do",{"id":"take-lunch"},TAKE)
        self.assertNotIn(OPTIONS,self.packet())
        self.assertNotIn(OPTIONS,self.packet(view()))
        self.now+=1
        raw=view("青菜 greens 1 把")
        self.assertEqual(self.packet(raw)[OPTIONS]["清炒青菜"]["单独最多可做"],1)
        await self.k.queue.join()
        self.assertEqual(self.packet()[OPTIONS]["清炒青菜"]["单独最多可做"],1)

    async def test_pickup_eating_interruption_completion_and_replay(self):
        self.now+=2
        await self.feed("world_do",{"id":"take-lunch"},TAKE)
        self.assertNotIn(OPTIONS,self.packet())
        self.now+=1
        await self.feed("world_now",{},view(plate="· 白米饭 eat-dish-9 —— 带在身上"))
        self.assertEqual(self.packet()[OPTIONS]["白米饭"]["现成盘数"],1)
        self.now+=1
        await self.feed("world_do",{"id":"eat-dish-9"},"好的，你开始吃白米饭，09:10 吃完。")
        self.assertNotIn(OPTIONS,self.packet())
        def done(line,**kw):
            return dict(kind="done",t=int(self.now*1000),text=line,**kw)
        self.now+=1
        self.k.notices({"items":[done("做好了：清炒青菜 2 份。"),done("吃白米饭，没吃完"),
                                 done("吃白米饭：差一点就吃完了。"),done("吃白米饭：吃饱了。"),
                                 done("吃白米饭结束了",**{"from":"其他鱼#8"})]},self.now)
        await self.k.queue.join()
        home=self.k.cache[1]
        self.assertEqual(home["cooked"]["清炒青菜"]["servings"],2)
        self.assertFalse(home["eaten"])
        self.assertFalse(home["taste"])
        self.now+=1
        food=done("吃一碗白米饭：白米饭吃完了，桌上溅了几点汤")
        self.k.notices({"items":[food,food]},self.now)
        await self.k.queue.join()
        second=kitchen.Kitchen(self.plugin)
        self.addAsyncCleanup(second.close)
        second.notices({"items":[food]},self.now)
        await second.queue.join()
        self.assertEqual(second.cache[1]["eaten"],{"白米饭":[1,self.now]})
        self.assertFalse(second.cache[1]["taste"])
        self.assertIsNone(kitchen.native_event("吃面提前结束了",home))
        self.assertEqual(kitchen.native_event("吃蔬菜粥：吃好了",home)[:2],("吃过","蔬菜粥"))

    async def test_only_confirmed_ids_for_this_meal_and_no_auto_decision(self):
        raw=view()+"\n"+preference(1,"08:50","喜欢")+"\n"+preference(2,"08:51","不喜欢")
        await self.feed("world_now",{},raw)
        plan=plans.build_plan(dict(title="请朋友来新家吃饭",intent="今天家宴",
                              start="2026-11-25 18:00",until="2026-11-25 20:00"),NOW,NOW,[])
        self.state["world_plans"]=[plan]
        due=plan["opened"]
        def invitation(peer,status,when=due):
            return dict(due=when,peer=peer,name="小禾",status=status,bring=["青菜"])
        guests=dinner_guests.roster([invitation("1","已约好"),invitation("2","待回复"),
                                    invitation("2","已约好",due+3600),invitation("3","已取消")])
        self.extra["fishworld_meal_rosters"]=guests
        dinners,tickets=hosting.context(self.state,NOW,guests,raw,True,epoch=4)
        offer={"plans":[plan],"hosting":tickets}
        packet=self.packet(offer=offer)
        decided=packet["按饭约核实的口味"][plan["id"]]["已答应"]
        self.assertEqual(list(decided),["小禾#1"])
        self.assertEqual(decided["小禾#1"]["喜欢且本次可做或有现成"],["清炒青菜"])
        context=plans.plan_context(NOW,[plan],[],[],autonomous=True,dinners=dinners,kitchen=packet)
        self.assertNotIn("_accepted",context)
        self.assertNotIn("小禾#2",context)
        self.assertNotIn("我喜欢吃",json.dumps(self.k.cache[1],ensure_ascii=False))
        self.assertFalse(self.k.cache[1]["menu"])
        self.assertNotIn(hosting.KEY,self.state)
        self.extra["fishworld_meal_rosters"]=dinner_guests.roster([invitation("1","不来")])
        self.assertNotIn("按饭约核实的口味",self.packet(offer=offer))

    async def test_binding_and_manual_turn_isolation(self):
        self.extra["fishworld_manual_wake"]=True
        self.assertIsNone(self.packet())
        self.extra.pop("fishworld_manual_wake")
        self.state["key_hash"]="another"
        self.assertIsNone(self.packet())
        await self.k.queue.join()
        self.assertFalse(self.k.cache[1]["book"].get("pantry"))

    async def test_host_turn_uses_the_live_kitchen_and_a_delivered_answer(self):
        await self.feed("world_now",{},view()+"\n"+preference(1,"08:50","喜欢"))
        plan=plans.build_plan(dict(title="请朋友来新家吃饭",intent="今晚来家里吃饭",
                              start="2026-11-25 18:00",until="2026-11-25 20:00"),NOW,NOW,[])
        lines=[dict(peer="1",name="小禾",own=True,at=NOW-120,words="今天晚上六点来家里吃顿饭吧。"),
               dict(peer="1",name="小禾",own=False,at=NOW-60,words="好，今晚六点我一定到！")]
        guests=dinner_guests.roster(dinner_guests.attendance(lines))
        self.assertEqual(guests[plan["opened"]]["已答应人数"],1)
        self.state.update(world_plans=[plan],paused=False,cursor="fixture")
        self.state["binding"].update(group_id="",sender_id="fixture")
        hosting.update(self.state,plan,dict(menu=["清炒青菜"]))
        self.plugin.config={"plan_wakes":True}
        self.plugin.kitchen=self.k
        self.plugin.offer_intention=AsyncMock()
        self.plugin._heartbeat_current=lambda e,s:True
        self.event.set_extra=self.extra.__setitem__
        self.event.get_sender_id=lambda:"fixture"
        self.event.unified_msg_origin=self.state["binding"]["umo"]
        self.now+=5
        raw=view("青菜 greens 3 把（过期）")
        self.extra.update(fishworld_wake_id="fixture",dafeiyu_generation_contract=True,
                          dafeiyu_provider_json_mode=True,fishworld_host_dates=[plan["opened"]],
                          fishworld_meal_rosters=guests,fishworld_heartbeat_snapshot=dict(
                              result=native.result(raw),scope=True,at=self.now))
        req=NS(system_prompt="")
        with patch.object(world,"time",NS(time=lambda:self.now,monotonic=lambda:1)):
            await world.FishWorldPlugin.offer_plans(self.plugin,self.event,req)
        payload=json.loads(req.system_prompt.splitlines()[-2])
        self.assertNotIn(OPTIONS,payload["我的厨房"])
        self.assertIn("按饭约核实的口味",payload["我的厨房"])
        self.assertNotIn("喜欢且本次可做或有现成",req.system_prompt)
        result=payload["在家请客"][0]["备餐试算"]["用料核对"]
        self.assertEqual(result["按库存尚缺（食材份数）"],{"青菜":2})
        self.assertEqual(result["逐道单独最多可做（不能重复占用食材）"],{"清炒青菜":0})


if __name__=="__main__":main(argv=[__file__])
