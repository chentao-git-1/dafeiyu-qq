"""Owner-only optional photos. All drawing, observations and QQ receipts are local fixtures."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_fishworld_followthrough as native
from test_photo_light import DINNER
from data.plugins.dafeiyu_dialogue import followthrough, photo_reply, wardrobe, world_activity
from data.plugins.dafeiyu_dialogue.world_activity import FLOW


class InitiativePhoto(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.app, self.fish, self.world = native.app(folder)
        self.app.root = folder
        self.app.natural = lambda: NS(actor_owner=lambda:"11",input_snapshot=lambda e:{"text":e.message_str})
        self.drawer = native.draw_fixture(self.app,folder)
        self.clock = self.enterContext(patch("time.time",return_value=DINNER.timestamp()))
        self.view = dict(self.world.view(), time=DINNER.isoformat(), weather={"sky":"晴","temp":-1},phase="night")
        self.watch = self.enterContext(patch.object(self.world,"view",return_value=self.view))
        self.world.now = lambda: "12-21 周一 19:00 · 晴 -1°C\n你在：家\n穿着：雾蓝加绒长褙子"
        self.generate = self.enterContext(patch.object(native.drawing,"generate",AsyncMock(return_value=(b"pixels",".png",(32,32)))))
        self.enterContext(patch.object(native.drawing,"compare_frame",AsyncMock(return_value="match")))

    async def awake(self, **flags):
        event = native.Event("自主生活检查",auto=True)
        event.message_obj.message_id = "fishworld_"+"f"*32
        event.set_extra("fishworld_wake_id","a"*32)
        event.set_extra("dafeiyu_reply_delivery",{"expired":False})
        for key,value in flags.items():
            event.set_extra(key,value)
        tools = native.toolset(self.world)
        req = NS(func_tool=tools,system_prompt="",contexts=[],_dafeiyu_outfit_choice=None)
        event.set_extra("dafeiyu_draw_request",req)
        await followthrough.begin(self.app,event,req,{"text":event.message_str},[],self.app.identity(event))
        await self.app.prefetch_world_now(event,req)
        await followthrough.attach(self.app,event,req)
        return event,req,tools

    async def snap(self,event):
        return await native.drawing.DafeiyuDraw.draw_tool(self.drawer,event,"听澜在桌旁剥橘子","story_photo",shows_face=True)

    async def test_only_local_schema_changes_and_no_model_or_delivery_is_forced(self):
        event,req,tools = await self.awake()
        camera = req.func_tool.get_tool("dafeiyu_draw")
        old = tools.get_tool("dafeiyu_draw")
        self.assertIsNot(old,camera)
        self.assertNotIn("主动拍",old.description)
        self.assertIn("主动拍",camera.description)
        self.assertIn("story_photo",camera.description)
        self.assertIn("也可以只聊天",camera.description)
        self.assertIn("结果不明不重发",camera.description)
        self.assertEqual([t.name for t in req.func_tool.tools],[t.name for t in tools.tools])
        self.assertEqual(camera.parameters,old.parameters)
        self.assertFalse(req._dafeiyu_outfit_choice)
        self.assertFalse(event.sent)
        self.generate.assert_not_awaited()
        self.assertEqual(self.watch.call_count,0)
        event.set_extra(world_activity.EXT,{"share":"chat"})
        self.assertTrue(followthrough.final_share(event,"想和你聊会天"))
        event.set_extra(world_activity.EXT,{"share":"quiet"})
        self.assertFalse(followthrough.final_share(event,""))

    async def test_only_local_confirmed_photo_time_and_no_cooldown(self):
        last = dict(delivery="sent", presentation="story_photo", visibility="this_person_and_session",
                    completed_at=DINNER.timestamp()-60, description="should not become chat context")
        self.app.conversation_works.return_value = [
            last, dict(last, delivery="unknown",completed_at=DINNER.timestamp()),
            dict(last,visibility="group",completed_at=DINNER.timestamp()),
            dict(last,completed_at=DINNER.timestamp()+1),dict(last,presentation="artwork",completed_at=DINNER.timestamp())]
        e,req,tools = await self.awake()
        self.assertIn("2026-12-21 18:59",req.system_prompt)
        self.assertNotIn("should not become chat context",req.system_prompt)
        self.assertIn("主动拍",req.func_tool.get_tool("dafeiyu_draw").description)
        self.assertFalse(e.sent)
        self.app.conversation_works.side_effect=TimeoutError()
        _,req,_=await self.awake()
        self.assertNotIn("最近一次已确认发出的生活照时间",req.system_prompt)
        self.assertIn("主动拍",req.func_tool.get_tool("dafeiyu_draw").description)

    async def test_no_invitation_on_test_manual_cron_or_forgetting(self):
        for flag in ("fishworld_manual_wake","fishworld_manual_test","cron_job","cron_payload",
                     "fishworld_heartbeat_standalone","dafeiyu_semantic_forgetting"):
            event,req,tools = await self.awake(**{flag:True})
            self.assertIs(req.func_tool,tools,flag)
            self.assertNotIn("可选的生活照",req.system_prompt,flag)
        self.generate.assert_not_awaited()

    async def test_no_borrowing_authority_or_opt_in_from_other_turns(self):
        e,req,tools = await self.awake()
        flow = e.get_extra(FLOW)
        for changed in (dict(auto=False),dict(intent="scene"),dict(resume=True),dict(cancelled=True)):
            self.assertFalse(wardrobe.offer_photo(self.app,e,req,dict(flow,**changed)))
        self.assertFalse(wardrobe.offer_photo(self.app,e,copy.copy(req),flow))
        for name,fake in (("get_group_id",lambda:"12"),("get_sender_id",lambda:"13"),("is_private_chat",lambda:False)):
            with patch.object(e,name,fake):
                self.assertFalse(wardrobe.offer_photo(self.app,e,req,flow))
        e.message_obj.message_id="qq_real_message"
        self.assertFalse(wardrobe.offer_photo(self.app,e,req,flow))
        self.app.natural=lambda:NS(actor_owner=lambda:"12",input_snapshot=lambda e:{"text":e.message_str})
        e,req,tools=await self.awake()
        self.assertIs(req.func_tool,tools)
        self.generate.assert_not_awaited()

    async def test_missing_camera_and_untrusted_tool_do_not_gain_a_camera(self):
        e,req,tools = await self.awake()
        flow = e.get_extra(FLOW)
        req.func_tool = NS(tools=[NS(name="dafeiyu_draw",mcp_server_name="someone-else")])
        self.assertFalse(wardrobe.offer_photo(self.app,e,req,flow))
        req.func_tool = NS(tools=[])
        self.assertFalse(wardrobe.offer_photo(self.app,e,req,flow))
        self.assertFalse(req.func_tool.tools)

    async def test_generated_once_with_real_clock_and_optional_caption(self):
        event,req,tools = await self.awake()
        async def send(chain):
            event.sent.append(chain)
            event.set_extra("dafeiyu_confirmed_delivery",[dict(kind="reply",media_types=["image"],text="",message_id="23")])
        event.send = send
        await self.snap(event)
        await self.snap(event)
        self.generate.assert_awaited_once()
        self.assertEqual(len(event.sent),1)
        self.assertTrue(photo_reply.confirmed_image(event))
        self.assertTrue(event.get_extra(FLOW).get("image_done"))
        self.assertFalse(self.app.active_portraits)
        self.assertIsNotNone(tools.get_tool("dafeiyu_draw"))
        self.assertIsNone(req.func_tool.get_tool("dafeiyu_draw"))
        for word in ("2026-12-21 19:00","冬季","夜晚","晴","-1°C"):
            self.assertIn(word,self.generate.await_args.args[1])
        event.set_extra(world_activity.EXT,{"share":"quiet"})
        self.assertFalse(followthrough.final_share(event,"不动"))
        event.set_extra(world_activity.EXT,{"share":"chat"})
        self.assertTrue(followthrough.final_share(event,"橘子香得我忍不住多剥了一个"))
        event.set_extra("dafeiyu_share_tool_sent",True)
        self.assertFalse(followthrough.final_share(event,"不会再发"))

    async def test_rebind_during_render_stops_upload(self):
        event,_,_ = await self.awake()
        async def rebind(*a,**kw):
            self.fish.store.data["key_hash"]="another"
            return (b"pixels",".png",(24,24))
        self.generate.side_effect=rebind
        await self.snap(event)
        self.generate.assert_awaited_once()
        self.assertFalse(event.sent)
        self.assertFalse(self.app.active_portraits)
        self.assertFalse(event.get_extra(FLOW).get("image_done"))

    async def test_direct_cancellation_while_drawing_stops_upload(self):
        event,_,_=await self.awake()
        async def cancel(*a,**kw):
            await native.prepare(self.app,self.world,"别拍了")
            return (b"pixels",".png",(24,24))
        self.generate.side_effect=cancel
        await self.snap(event)
        self.assertTrue(event.get_extra(FLOW).get("cancelled"))
        self.assertFalse(event.sent)
        self.assertFalse(self.app.active_portraits)

    async def test_unknown_delivery_does_not_repeat_or_create_success(self):
        e,_,_=await self.awake()
        await self.snap(e)
        await self.snap(e)
        self.generate.assert_awaited_once()
        self.assertEqual(len(e.sent),1)
        self.assertFalse(photo_reply.confirmed_image(e))
        self.assertFalse(e.get_extra(FLOW).get("image_done"))
        self.assertFalse(self.app.active_portraits)

    async def test_missing_current_view_never_invents_owner_scene(self):
        e,_,_=await self.awake()
        e.get_extra(FLOW).update(facts={},observed=0,view=None)
        with patch.object(wardrobe,"current_route",AsyncMock(return_value=None)):
            await self.snap(e)
        self.generate.assert_not_awaited()
        self.assertFalse(e.sent)
        self.assertFalse(self.app.active_portraits)


if __name__=="__main__":
    unittest.main(argv=[__file__])
