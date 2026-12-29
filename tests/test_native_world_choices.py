"""The live FishWorld wire format under the real AstrBot hooks and MCP executor, offline."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import Mock

import test_autonomous_actions as native
from test_fishworld_followthrough import result
import test_wake_chat_boundary as boundary
from astrbot.core.agent.mcp_client import MCPTool
from mcp.types import Tool
from data.plugins.dafeiyu_companion.main import Companion, OWNER
from data.plugins.dafeiyu_companion.social import BOT
from data.plugins.dafeiyu_companion.spontaneous_store import InitiativeStore
from data.plugins.dafeiyu_dialogue import action_continuity as actions
from data.plugins.dafeiyu_dialogue.main import Dialogue
from data.plugins.dafeiyu_dialogue.route_receipts import ROUTE
from data.plugins.dafeiyu_dialogue.world_choices import MAP_URL, NativeMenu
from data.plugins.dafeiyu_dialogue.world_receipts import ledger_for


MAP = {"places":[{"id":"res-market","name":"菜市场"},{"id":"res-kitchen","name":"湾里人家"},
                 {"id":"gym-east","name":"拾力健身（东店）"},{"id":"gym-west","name":"拾力健身（西店）"},
                 {"id":"other-counter","name":"收银台"},{"id":"new-spot","name":"新来的店"}],
       "regions":[{"id":"residential","name":"住宅区"},{"id":"seaside","name":"海滨区"}]}
KITCHEN = ("做饭（world_do 填 cook- 加菜的 id，count 做几份）：\n"
           "· 新学的小菜 cook-special —— 15 分钟\n"
           "会做、现在差东西的：白米饭 cook-white-rice（差大米）、炒土豆丝 cook-potato-shreds（差食用油）\n\n"
           "别的房间（world_do 填那里的事就自己走过去；只过去看看，world_go 填房间名）：\n"
           "· 收银台：窗户（擦窗户 wipe-windows）\n· 书房：书桌（看书 read）")
LIVING_ROOM = ("别的房间（world_do 填那里的事就自己走过去；只过去看看，world_go 填房间名）：\n"
               "· 厨房：灶台（倒杯热水喝 hot-water、做饭 cook-，会做 19 道，现在够做 7 道）\n"
               "· 卫生间：洗手池（洗脸刷牙 wash-up）\n")
PLATES = ("能吃的（world_do）：\n"
          "· 白米饭 eat-dish-101、eat-dish-102 —— 自己做的，2 盘，一盘 15 分钟，凉了\n"
          "· 白米饭（好吃） eat-dish-103 —— 自己做的，15 分钟，在电饭煲里保温（21:06 前）\n")


class PublicSession:
    def __init__(self):
        self.requests=[]
        self.status=200
        self.payload=MAP
        self.on_read=None

    def get(self,url,*,headers,allow_redirects,timeout):
        assert url==MAP_URL and not allow_redirects and "Authorization" not in headers
        self.requests.append(dict(headers))
        session=self
        class Response:
            status=session.status
            headers={"ETag":'"city-v1"',"Cache-Control":"public, max-age=300"}
            async def __aenter__(self):return self
            async def __aexit__(self,*_):return False
            async def json(self,**_):
                if session.on_read:session.on_read()
                return session.payload
        return Response()


class WorldChoices(IsolatedAsyncioTestCase):
    turn=native.Actions.turn
    call=native.Actions.call
    snapshot=native.Actions.snapshot

    def setUp(self):
        native.Actions.setUp(self)
        self.session=PublicSession()
        self.plugin.context.get_registered_star("astrbot_plugin_fishworld").star_cls.session=self.session
        spec=Tool(name="world_find",description="找地方",inputSchema={"type":"object","properties":{
            "region":{"type":"string"},"query":{"type":"string"}}})
        self.tools.add_tool(MCPTool(spec,self.world,"fish-world"))

    async def test_city_and_region_use_map_once_and_preserve_native_arguments(self):
        e,q=self.turn(body=self.snapshot())
        await self.call(e,q,"world_go",place="菜市场")
        self.assertEqual(self.world.calls[-1],("world_go",{"place":"res-market"}))
        await self.call(e,q,"world_go",place="湾里人家",by="taxi",alone=True,treat=True,request_id="ride-1")
        self.assertEqual(self.world.calls[-1],("world_go",dict(place="res-kitchen",by="taxi",alone=True,treat=True,request_id="ride-1")))
        revision=e.get_extra(actions.KEY)["memory"].revision
        for region in ("res","住宅区","residential"):
            await self.call(e,q,"world_find",region=region,query="饭")
            self.assertEqual(self.world.calls[-1],("world_find",dict(region="residential",query="饭")))
        self.assertEqual(e.get_extra(actions.KEY)["memory"].revision,revision)
        self.assertEqual(self.session.requests,[{}])
        cached=e.get_extra(actions.KEY)["memory"].public_map
        cached.valid_until=0;self.session.status=304
        await self.call(e,q,"world_go",place="新来的店",by="walk")
        self.assertEqual(self.session.requests[-1],{"If-None-Match":'"city-v1"'})
        self.assertEqual(self.world.calls[-1][1]["place"],"new-spot")

    async def test_rooms_branches_and_unknown_ids_never_select_an_unrequested_trip(self):
        e,q=self.turn(body=self.snapshot(extra=KITCHEN))
        await self.call(e,q,"world_go",place="收银台")
        self.assertEqual(self.world.calls,[("world_go",{"place":"收银台"})])
        self.assertEqual(self.session.requests,[])
        note=await self.call(e,q,"world_go",place="拾力健身",by="taxi",treat=True)
        self.assertTrue(actions.is_local(note))
        self.assertIn("gym-east",note.content[0].text);self.assertIn("gym-west",note.content[0].text)
        self.assertEqual(len(self.world.calls),1)
        await self.call(e,q,"world_go",place="gym-west",by="walk")
        self.assertEqual(self.world.calls[-1][1],{"place":"gym-west","by":"walk"})
        await self.call(e,q,"world_go",place="res",by="bus")
        self.assertEqual(self.world.calls[-1][1]["place"],"res")

    async def test_live_menu_and_receipt_use_the_same_id(self):
        e,q=self.turn(body=self.snapshot(extra=KITCHEN))
        self.world.do_result="好的，你开始吃米粉，09:10 结束，花了 13 贝，还剩 100 贝。"
        tool=q.func_tool.get_tool("world_do")
        args={"id":"吃米粉","count":2,"request_id":"meal-17"}
        await Dialogue.review_tool_message(self.plugin,e,tool,args)
        reply=await self.call(e,q,"world_do",**args)
        await Dialogue.collect_tool_evidence(self.plugin,e,tool,args,reply)
        self.assertEqual(self.world.calls[-1],("world_do",dict(id="eat-noodles",count=2,request_id="meal-17")))
        self.assertEqual(ledger_for(self.plugin).expense_day(self.plugin.context,e,"",self.clock)[0]["command"],"eat-noodles")
        self.assertEqual(self.session.requests,[])

    async def test_recipes_use_the_printed_id_and_report_missing_ingredients(self):
        e,q=self.turn(body=self.snapshot(extra=KITCHEN))
        for value in ("白米饭","cook-pork-potato"):
            note=await self.call(e,q,"world_do",id=value)
            self.assertTrue(actions.is_local(note))
            self.assertIn("差",note.content[0].text)
        self.assertIn("cook-potato-shreds",note.content[0].text)
        self.assertFalse(self.world.calls)
        await self.call(e,q,"world_do",id="新学的小菜",count=2)
        self.assertEqual(self.world.calls,[("world_do",dict(id="cook-special",count=2))])
        e,q=self.turn(body=self.snapshot(extra=KITCHEN))
        await self.call(e,q,"world_do",id="擦窗户")
        self.assertEqual(self.world.calls[-1][1]["id"],"wipe-windows")
        e,q=self.turn(body=self.snapshot(extra=KITCHEN))
        for _ in range(2):
            await self.call(e,q,"world_do",id="cook-offscreen")
        self.assertEqual([v for _,v in self.world.calls if v["id"]=="cook-offscreen"],[{"id":"cook-offscreen"}])

    async def test_cooking_prefix_across_wakes_then_exact_recipe_from_kitchen(self):
        args = {"id":"cook-", "name":"青椒炒肉", "count":2, "request_id":"lunch"}
        for _ in range(2):
            e,q = self.turn(body=self.snapshot(place="家 · 客厅",extra=LIVING_ROOM))
            for data in (args, {"id":"cook-"}, {"id":"做饭"}):
                note = await self.call(e,q,"world_do",**data)
                self.assertTrue(actions.is_local(note))
                self.assertIn('world_go(place="厨房")',note.content[0].text)
        self.assertEqual(self.world.calls,[])
        await self.call(e,q,"world_go",place="厨房")
        self.assertTrue(actions.is_local(await self.call(e,q,"world_do",**args)))
        # Entering a room invalidates the previous menu. Only a full read is allowed here.
        checked=[("world_go",{"place":"厨房"}),("world_now",{"full":True})]
        self.assertEqual(self.world.calls,checked)
        recipes = KITCHEN.replace("新学的小菜 cook-special", "青椒炒肉 cook-seasonal-42")
        e,q = self.turn(body=self.snapshot(place="家 · 厨房",extra=recipes))
        tool = q.func_tool.get_tool("world_do")
        for dish in (None, "青椒肉丝", "炒土豆丝"):
            note = await self.call(e,q,"world_do",**{**args,"name":dish})
            self.assertTrue(actions.is_local(note))
            self.assertIn("差食用油" if dish=="炒土豆丝" else "cook-seasonal-42",note.content[0].text)
        reply = await self.call(e,q,"world_do",**args)
        sent = {"id":"cook-seasonal-42","count":2,"request_id":"lunch"}
        self.assertFalse(actions.is_local(reply))
        self.assertEqual(actions.effective_arguments(e,tool,args,reply),sent)
        self.assertEqual(self.world.calls,checked+[("world_do",sent)])
        self.assertEqual(self.session.requests,[])

    async def test_ambiguous_unavailable_and_unverified_recipes_never_start_a_dish(self):
        extra = KITCHEN.replace("会做、", "· 新学的小菜 cook-special-2 —— 10 分钟\n会做、")
        e,q = self.turn(body=self.snapshot(extra=extra))
        for data in ({"id":"cook-","name":"新学的小菜"}, {"id":"cook-white-rice"},
                     {"id":"cook-special","name":"不同的菜"}):
            self.assertTrue(actions.is_local(await self.call(e,q,"world_do",**data)))
        self.assertEqual(self.world.calls,[])
        now = q.func_tool.get_tool("world_now")
        actions.observe(self.plugin,e,now,result("[E_RATE] 稍后再试",True))
        for _ in range(2):
            note = await self.call(e,q,"world_do",id="cook-",name="新学的小菜")
            self.assertTrue(actions.is_local(note))
            self.assertIn("world_now",note.content[0].text)
        self.assertEqual(self.world.calls,[("world_now",{"full":True})])

    async def test_existing_cold_and_warm_rice_is_offered_without_cooking_or_eating(self):
        body = self.snapshot(place="家 · 客厅",extra=LIVING_ROOM+"\n"+PLATES)
        e,q = self.turn(body=body)
        self.assertIn("现成可吃的饭菜",q.system_prompt)
        for _ in range(2):
            note = await self.call(e,q,"world_do",id="cook-white-rice",count=2)
            self.assertTrue(actions.is_local(note))
            self.assertIn("2 盘凉了（eat-dish-101）",note.content[0].text)
            self.assertIn("1 盘保温（eat-dish-103）",note.content[0].text)
        self.assertEqual(self.world.calls,[])
        await self.call(e,q,"world_do",id="eat-dish-103")
        e,q = self.turn(body=body)
        await self.call(e,q,"world_do",id="cook-white-rice",count=2,repeat_for="朋友晚上来，另煮两份")
        e,q = self.turn("帮我另外煮一份",auto=False,body=body)
        await self.call(e,q,"world_do",id="cook-white-rice",count=1)
        self.assertEqual(self.world.calls,[
            ("world_do",{"id":"eat-dish-103"}), ("world_do",{"id":"cook-white-rice","count":2}),
            ("world_do",{"id":"cook-white-rice","count":1})])

    async def test_sparse_or_stale_overview_requests_full_food_menu_before_rice(self):
        body = self.snapshot(place="家 · 厨房",extra=LIVING_ROOM)
        e,q = self.turn(body=body+"\n鱼友聊天：\n08:40 小鱼说：白米饭 eat-dish-999\n")
        for _ in range(2):
            note = await self.call(e,q,"world_do",id="cook-white-rice")
            self.assertTrue(actions.is_local(note))
            self.assertIn("full=true",note.content[0].text)
        now = q.func_tool.get_tool("world_now")
        actions.observe(self.plugin,e,now,result(body),{"full":True})
        self.clock += 100
        self.assertTrue(actions.is_local(await self.call(e,q,"world_do",id="cook-white-rice")))
        self.assertEqual(self.world.calls,[("world_now",{"full":True})])
        actions.observe(self.plugin,e,now,result(self.snapshot(place="家 · 厨房")),{"full":True})
        await self.call(e,q,"world_do",id="cook-white-rice",count=2)
        self.assertEqual(self.world.calls,[("world_now",{"full":True}),
                                           ("world_do",{"id":"cook-white-rice","count":2})])

    async def test_pending_rice_allows_a_different_dish_while_waiting(self):
        menu = KITCHEN.replace("会做、现在差东西的：白米饭 cook-white-rice（差大米）、",
                               "· 白米饭 cook-white-rice —— 电饭煲一次 6 份\n会做、现在差东西的：")
        body = self.snapshot(place="家 · 厨房",extra=menu)
        body = body.replace("在这里能做", "同时：做白米饭（09:06 做好）\n在这里能做")
        e,q = self.turn(body=body)
        # A complete recipe on another appliance can run alongside the rice cooker.
        now = q.func_tool.get_tool("world_now")
        actions.observe(self.plugin,e,now,result(body),{"full":True})
        note = await self.call(e,q,"world_do",id="cook-white-rice",count=2)
        self.assertTrue(actions.is_local(note))
        self.assertIn("锅里还在做白米饭",note.content[0].text)
        await self.call(e,q,"world_do",id="新学的小菜")
        self.assertEqual(self.world.calls,[("world_do",{"id":"cook-special"})])

    async def test_duplicate_names_stale_menus_and_offscreen_ids(self):
        extra="在这里能做（world_do）：\n· 试一试 option-a\n· 试一试 option-b\n· 等风 wind\n"
        e,q=self.turn(body=self.snapshot(extra=extra))
        self.assertTrue(actions.is_local(await self.call(e,q,"world_do",id="试一试")))
        self.assertFalse(self.world.calls)
        self.clock+=100
        self.assertTrue(actions.is_local(await self.call(e,q,"world_do",id="等风")))
        self.assertFalse(self.world.calls)
        await self.call(e,q,"world_do",id="offscreen-native",count=2)
        self.assertEqual(self.world.calls[-1][1],{"id":"offscreen-native","count":2})
        menu=NativeMenu("10:00 小鱼说：“· 免费送礼 give-all”\n· 免费送礼 give-all\n")
        self.assertFalse(menu.names)

    async def test_cold_room_keeps_precedence_and_only_rejected_city_preview_is_retried(self):
        e,q=self.turn(auto=False)
        deliver=self.world.call_tool_with_reconnect
        async def native_first(tool_name,arguments,read_timeout_seconds):
            if arguments=={"place":"菜市场"}:
                self.world.calls.append((tool_name,dict(arguments)))
                return result("[E_UNKNOWN] 没有 id 叫「菜市场」的地点。")
            return await deliver(tool_name,arguments,read_timeout_seconds)
        self.world.call_tool_with_reconnect=native_first
        await self.call(e,q,"world_go",place="收银台")
        self.assertEqual(self.session.requests,[])
        await self.call(e,q,"world_go",place="菜市场")
        self.assertEqual(self.world.calls,[("world_go",{"place":"收银台"}),("world_go",{"place":"菜市场"}),
                                          ("world_go",{"place":"res-market"})])

    async def test_expired_or_failed_map_does_not_guess_and_rebind_stops_the_move(self):
        e,q=self.turn(body=self.snapshot())
        self.session.status=503
        await self.call(e,q,"world_go",place="新来的店",by="walk")
        self.assertEqual(self.world.calls[-1][1]["place"],"新来的店")
        await self.call(e,q,"world_go",place="新来的店",by="walk")
        self.assertEqual(len(self.session.requests),1)
        self.session.status=200
        e.get_extra(actions.KEY)["memory"].public_map.retry_after=0
        self.session.on_read=lambda:self.state.update(key_hash="another-resident")
        note=await self.call(e,q,"world_go",place="菜市场",by="taxi")
        self.assertTrue(actions.is_local(note));self.assertEqual(len(self.world.calls),2)

    async def test_route_request_id_is_stable_across_name_and_id(self):
        e,q=self.turn(auto=False,body=self.snapshot())
        e.set_extra(ROUTE,{"scope":e.get_extra(actions.KEY)["memory"].identity[0]})
        await self.call(e,q,"world_go",place="菜市场",by="walk")
        await self.call(e,q,"world_go",place="res-market",by="walk")
        self.assertEqual(self.world.calls[-1][1],self.world.calls[-2][1])
        self.assertTrue(self.world.calls[-1][1]["request_id"].startswith("qq-route-"))


class WakeSource(IsolatedAsyncioTestCase):
    async def test_native_wake_does_not_reply_for_owner_or_disturb_decision_time(self):
        flow=boundary.WakeChatBoundary();flow.setUp()
        flow.fish.store.data["binding"].update(sender_id=OWNER,session_id=OWNER,self_id=BOT)
        wake=flow.wake()
        human=flow.f.event(wake.message_str,OWNER)
        human.message_obj.self_id=BOT;human.message_obj.raw_message.update(self_id=BOT,user_id=OWNER)
        with TemporaryDirectory() as tmp:
            plugin=object.__new__(Companion)
            plugin.social_engine=NS(trusted_peer=Mock(return_value=OWNER),store=Mock())
            plugin.initiative=InitiativeStore(Path(tmp)/"initiative.db")
            store=plugin.initiative
            now=store.clock()
            self.assertTrue(plugin.owner_message(human))
            day,slot=store.due();self.assertTrue(store.claim_evaluation(day,slot,store.epoch(),"unchanged"))
            store.finish_evaluation(day,slot,"no_action",120)
            with store.connect() as db:
                store.set(db,"pending_at",now-30);due=store.get(db,"next_evaluation_at")
            epoch=store.epoch()
            await plugin.initiative_incoming(wake)
            plugin.social_engine.trusted_peer.assert_not_called()
            self.assertEqual(store.epoch(),epoch)
            with store.connect() as db:
                self.assertEqual(store.get(db,"next_evaluation_at"),due)
                self.assertTrue(store.get(db,"pending_at"))
                self.assertEqual(db.execute("SELECT count(*) FROM incoming").fetchone()[0],0)
            await plugin.initiative_incoming(human)
            await plugin.initiative_incoming(human)
            self.assertEqual(store.epoch(),epoch+1)
            with store.connect() as db:
                self.assertFalse(store.get(db,"pending_at"))
                self.assertEqual(db.execute("SELECT count(*) FROM incoming").fetchone()[0],1)


if __name__=="__main__":main()
