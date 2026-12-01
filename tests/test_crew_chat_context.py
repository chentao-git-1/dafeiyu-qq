"""Replay private companion questions with bound FishWorld reads and no live sends."""
from datetime import datetime
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import test_autonomous_actions as native
from data.plugins.dafeiyu_dialogue import action_continuity as action, fact_check, world_outing
from data.plugins.dafeiyu_dialogue.generation import BEGIN
from data.plugins.dafeiyu_dialogue.prompt_cache import project_turn_data
from data.plugins.dafeiyu_dialogue.world_observation import SHANGHAI

PAGE = ("这里有 27 只鱼（第 1/4 页）：\n· 楠枝#9103 —— 在沿着货架慢慢逛\n"
        "· 阿澄#9999 —— 在在图书馆打零工\n—— 还有别的鱼：world_now 填 page: 2 看下一页")

class CompanionChat(IsolatedAsyncioTestCase):
    setUp=native.Actions.setUp
    turn=native.Actions.turn
    snapshot=native.Actions.snapshot

    def watch(self,**changes):
        self.view.update(time=datetime.fromtimestamp(self.clock,SHANGHAI).isoformat(),activities=[],**changes)

    async def test_suggestion_uses_cached_page_and_wire_separates_people(self):
        e,req=self.turn("你现在和她去玩吧，不是现在没上班了吗","刚刚见到楠枝了啊",auto=False,body=self.snapshot(extra=PAGE))
        with patch.object(world_outing,"read_world",AsyncMock()) as read:
            await action.prepare_companions(self.plugin,e,req)
            read.assert_not_awaited()
        self.reader.assert_not_awaited()
        messages=[dict(role="system",content=BEGIN+"\npolicy\n"+req.system_prompt),dict(role="user",content=e.message_str)]
        project_turn_data(messages,BEGIN)
        self.assertNotIn("同场看到这位鱼友",messages[0]["content"])
        self.assertIn("在沿着货架慢慢逛",messages[-1]["content"])
        self.assertNotIn("阿澄",messages[-1]["content"])
        out=await fact_check.wording(self.plugin,e,"她这会儿不在我身边，得当面跟她说。等她有空再逛。")
        self.assertNotIn("不在我身边",out);self.assertNotIn("得当面",out)
        self.assertIn("楠枝在沿着货架慢慢逛",out);self.assertIn("等她有空再逛",out)
        self.assertEqual(self.world.calls,[])

    async def test_group_status_gives_the_other_fish_space_and_reuses_view(self):
        self.watch(kind="trip",text="在步行去图书馆的路上")
        e,req=self.turn("你们现在在干嘛呢","刚刚说的是楠枝",auto=False)
        e.set_extra(fact_check.KEY,dict(scope=self.plugin.world_action_memory.identity[0],view=self.view))
        with patch.object(world_outing,"read_world",AsyncMock()) as read:
            await action.prepare_companions(self.plugin,e,req)
            read.assert_not_awaited()
        self.reader.assert_not_awaited()
        out=action.companion_wording(self.plugin,e,"我在步行去图书馆。")
        self.assertIn("步行去图书馆",out);self.assertIn("楠枝",out);self.assertNotIn("不在",out)
        self.assertEqual(action.companion_wording(self.plugin,e,"我在走路，她那边我就不知道啦。"),"我在走路，她那边我就不知道啦。")

    async def test_joint_task_crew_and_local_roster_have_separate_meanings(self):
        self.watch(crew=["楠枝#9103"])
        self.view["activities"]=[dict(name="读《灯下》",**{"with":["楠枝#9103"]})]
        with patch.object(world_outing,"read_world",AsyncMock()) as read:
            e,req=self.turn("你和楠枝现在在干嘛呢",auto=False)
            await action.prepare_companions(self.plugin,e,req)
            out=await fact_check.wording(self.plugin,e,"我在图书馆。")
            self.assertIn("我和楠枝一起读《灯下》",out)
            self.view["activities"]=[dict(name="读《灯下》")]
            e,req=self.turn("你和楠枝现在在干嘛呢",auto=False)
            await action.prepare_companions(self.plugin,e,req)
            out=await fact_check.wording(self.plugin,e,"我们正在一起逛超市。")
            self.assertNotIn("逛超市",out);self.assertIn("同行",out)
            read.assert_not_awaited()

    async def test_history_and_partial_page_never_prove_absence(self):
        e,req=self.turn("你和楠枝去玩吧",auto=False)
        partial=self.snapshot(extra=PAGE.replace("楠枝#9103","路过#8080"))
        with patch.object(world_outing,"read_world",AsyncMock(return_value=partial)) as read:
            await action.prepare_companions(self.plugin,e,req)
            await action.prepare_companions(self.plugin,e,req)
            self.assertEqual(read.await_count,1)
        out=await fact_check.wording(self.plugin,e,"楠枝现在不在这里。")
        self.assertNotIn("不在这里",out);self.assertIn("不知道楠枝",out)
        self.assertNotIn("路过",req.system_prompt)
        # The only nearby fish, multiple mentions and old speech cannot supply a pronoun.
        e,req=self.turn("你们现在在干嘛呢","楠枝和阿澄都聊过",auto=False)
        e.set_extra("jingjing_actual_chat",[dict(speaker="鲸鲸",timestamp=self.clock,text="楠枝在超市等。")])
        await action.prepare_companions(self.plugin,e,req)
        self.assertNotIn("正在聊的鱼友",e.get_extra(action.KEY)["companion"]["data"])
        self.assertNotIn("同场看到这位鱼友",e.get_extra(action.KEY)["companion"]["data"])

    async def test_private_pronoun_chain_and_unidentified_joint_activity(self):
        self.watch(kind="trip",text="在步行去图书馆的路上")
        h=["刚才问的人是楠枝，她说在超市等我。","你问问他吧，他想去哪玩",
           "问了，我说听她的。她还没回，我就在货架这边站着等。"]
        def history(lines):
            return [dict(speaker="鲸鲸" if i%2==0 else "本人",timestamp=self.clock-15*(len(lines)-i),text=t)
                    for i,t in enumerate(lines)]
        e,req=self.turn("你们现在在干嘛呢",h[1],auto=False)
        e.set_extra("jingjing_actual_chat",history(h))
        await action.prepare_companions(self.plugin,e,req)
        out=await fact_check.wording(self.plugin,e,"我正走去图书馆。")
        self.assertIn("楠枝",out);self.assertIn("走去图书馆",out)
        for cutoff in ("我去洗碗了","对了，我还有个问题","我妈现在可着急了"):
            e,req=self.turn("你们现在在干嘛呢",h[1],auto=False)
            e.set_extra("jingjing_actual_chat",history([h[0],cutoff,*h[1:]]))
            await action.prepare_companions(self.plugin,e,req)
            self.assertNotIn("楠枝",req.system_prompt)
        self.view["activities"]=[{"name":"读《灯下》","with":["阿澄#9999"]}]
        for human,expect in (("你们现在在干嘛呢",True),("你和她现在在干嘛呢",False)):
            e,req=self.turn(human,auto=False)
            await action.prepare_companions(self.plugin,e,req)
            out=await fact_check.wording(self.plugin,e,"我在读书。")
            self.assertEqual("阿澄" in out,expect)

    async def test_ordinary_chat_binding_and_changed_world(self):
        with patch.object(world_outing,"read_world",AsyncMock()) as read:
            for human in ("好啊","我妈说你们现在在干嘛呢","明天你和她去玩吗","我和她去玩吧"):
                e,req=self.turn(human,auto=False)
                await action.prepare_companions(self.plugin,e,req)
                self.assertNotIn("怎么接话",req.system_prompt)
            read.assert_not_awaited()
        self.reader.assert_not_awaited()
        e,req=self.turn("你和楠枝去玩吧",auto=False)
        async def rebind(*ignored):
            self.state["key_hash"]="new"
            return self.snapshot(extra=PAGE)
        with patch.object(world_outing,"read_world",rebind):
            await action.prepare_companions(self.plugin,e,req)
        self.assertNotIn("怎么接话",req.system_prompt)
        self.state["key_hash"]="a"
        e,req=self.turn("你和楠枝去玩吧",auto=False,body=self.snapshot(extra=PAGE))
        await action.prepare_companions(self.plugin,e,req)
        action.observe(self.plugin,e,NS(name="world_go",mcp_server_name="fish-world"),native.native.result("好的。"))
        self.assertEqual(action.companion_wording(self.plugin,e,"我已经出发。"),"我已经出发。")

    async def test_joint_activity_has_no_implicit_wind_or_waves(self):
        self.watch(text="北堤")
        self.view["activities"]=[{"name":"看海","with":["楠枝#9103"]}]
        e,req=self.turn("你和楠枝现在在干嘛呢",auto=False)
        await action.prepare_companions(self.plugin,e,req)
        draft="在北堤看海呢，楠枝也在旁边。风不算大，海面一层一层地推过来，看着挺舒服的。"
        out=await fact_check.wording(self.plugin,e,draft)
        self.assertEqual(out,"在北堤看海呢，和楠枝一起。看着挺舒服的。")
        for wind in ("风有点大","风吹得我头发都乱了","浪拍在堤脚"):
            out=await fact_check.wording(self.plugin,e,"我和楠枝在北堤看海，"+wind+"。我喜欢这样待一会。")
            self.assertEqual(out,"我和楠枝在北堤看海。我喜欢这样待一会。")
        response="我和楠枝在北堤看海。你那边风也大吗？我喜欢听海浪，你呢？"
        self.assertEqual(await fact_check.wording(self.plugin,e,response),response)
        e,req=self.turn("你和楠枝现在在干嘛呢",auto=False,
                        body=self.snapshot(place="北堤",extra=PAGE).replace("晴 3°C","晴 3°C · 风不算大"))
        await action.prepare_companions(self.plugin,e,req)
        out=await fact_check.wording(self.plugin,e,"我和楠枝在北堤看海，风不算大。浪拍在堤脚。")
        self.assertEqual(out,"我和楠枝在北堤看海，风不算大。")

class PrivateEntry(IsolatedAsyncioTestCase):
    asyncSetUp=native.RequestHooks.asyncSetUp
    asyncTearDown=native.RequestHooks.asyncTearDown
    run_hooks=native.RequestHooks.run_hooks

    async def test_private_request_wire_final_segmented_send_and_scope(self):
        f=native.base.fixture
        human="你和楠枝现在在干嘛呢"
        e=f.event(human)
        state=dict(key_hash="test",binding=dict(umo=e.unified_msg_origin,group_id="",sender_id=str(e.get_sender_id())),
                   talk_at={"楠枝#9103":1})
        fish=NS(config={},store=NS(data=state))
        old=self.context.get_registered_star
        self.context.get_registered_star=lambda n:(NS(activated=True,star_cls=fish) if n=="astrbot_plugin_fishworld"
            else NS(activated=True,star_cls=self.plugin) if n=="dafeiyu_dialogue" else old(n))
        self.context.get_using_provider_async=AsyncMock(return_value=NS(text_chat=AsyncMock()))
        self.plugin.config.update(generation_contract=True,chat_model_verification=False,response_review="off")
        world=native.Transport()
        req=f.ProviderRequest(prompt=human,system_prompt="trusted persona",func_tool=native.native.toolset(world))
        view=dict(time=datetime.now(SHANGHAI).isoformat(),kind="place",text="图书馆",crew=[],
                  activities=[{"name":"读《灯下》","with":["楠枝#9103"]}])
        with patch.object(self.plugin.provider_contracts,"install",return_value=True), patch.object(action,"current_route",AsyncMock(return_value=view)):
            await self.run_hooks(e,req)
        messages=[dict(role="system",content=req.system_prompt),dict(role="user",content=human)]
        project_turn_data(messages,BEGIN)
        self.assertNotIn("读《灯下》",messages[0]["content"]);self.assertIn("共同进行的活动",messages[-1]["content"])
        resp=NS(completion_text=native.base.envelope("我在图书馆。"),tools_call_name=[])
        await self.plugin.review_response(e,resp)
        self.assertIn("和楠枝一起读《灯下》",resp.completion_text)
        args={"messages":[{"type":"plain","text":"我在图书馆。"}]}
        await self.plugin.review_tool_message(e,NS(name="send_message_to_user"),args)
        self.assertIn("和楠枝一起读《灯下》",args["messages"][0]["text"])
        args={"session":"different-session","messages":[{"type":"plain","text":"楠枝"}]}
        await self.plugin.review_tool_message(e,NS(name="send_message_to_user"),args)
        self.assertEqual(args["messages"],[])
        self.assertEqual(world.calls,[])
        e.send.assert_not_awaited()

if __name__=="__main__":
    from unittest import main
    main()
