"""Exercise the actual AstrBot MCP execution path, using a local transport without network."""
import asyncio
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, patch

import test_cognition as base
import test_fishworld_followthrough as native
from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import ToolSet
from mcp.types import Tool

from data.plugins.dafeiyu_dialogue import action_continuity as action, fact_check
from data.plugins.dafeiyu_dialogue.main import Dialogue, ACTIVE_KEY
from data.plugins.dafeiyu_dialogue.generation import BEGIN
from data.plugins.dafeiyu_dialogue.prompt_cache import project_turn_data
from data.plugins.dafeiyu_dialogue.world_observation import SHANGHAI


class Transport:
    def __init__(self):
        self.calls=[]
        self.session=self
        self.say_result="已说出，楠枝现在就能听到。"
        self.do_result="好的，你开始看书了。"
        self.clock="08:55"
        self.place="图书馆"
        self.running=""
        self.lose_ack=False

    async def call_tool(self,name,arguments,read_timeout_seconds):
        assert name=="world_say" and arguments.get("invite") is True
        self.calls.append((name,dict(arguments)))
        if self.lose_ack:
            raise TimeoutError()
        return native.result(self.say_result+self.footer())

    def footer(self):
        return f"\n—— 现在 {self.clock} · 在{self.place}"+(f" · 在做：{self.running}" if self.running else "")

    async def call_tool_with_reconnect(self,tool_name,arguments,read_timeout_seconds):
        self.calls.append((tool_name,dict(arguments)))
        if tool_name=="world_go":
            return native.result("好的。08:56 出发：步行到公园（9 分钟）。"+self.footer())
        if tool_name=="world_say":
            assert not arguments.get("invite") or "住一晚" in arguments.get("text","")
            return native.result("已说出，楠枝现在就能听到。"+self.footer())
        return native.result(self.do_result+self.footer())


class Actions(IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.start=datetime(2026,11,25,8,55,10,tzinfo=SHANGHAI)
        self.clock=self.start.timestamp()
        patcher=patch.object(action.time,'time',side_effect=lambda:self.clock)
        patcher.start();self.addCleanup(patcher.stop)
        e=native.Event("好")
        self.state=dict(binding=dict(umo=e.unified_msg_origin,group_id="",sender_id=e.get_sender_id()),
                        key_hash="a",talk_at={"楠枝#9103":1,"阿澄#9999":1})
        fish=NS(store=NS(data=self.state),config={})
        self.plugin=NS(root=Path(self.temp.name),review_stats=Counter(),context=NS(
            get_registered_star=lambda name:NS(activated=True,star_cls=fish)))
        self.world=Transport()
        self.tools=ToolSet()
        for name,properties in (("world_do",("id","count")),("world_go",("place","by","alone")),("world_now",()),
                                ("world_say",("fish","text","invite","with","answer","treat"))):
            params={k:{"type":"boolean" if k in ("alone","invite") else "string"} for k in properties}
            spec=Tool(name=name,description=name,inputSchema={"type":"object","properties":params})
            self.tools.add_tool(MCPTool(spec,self.world,"fish-world"))
        self.view={"kind":"place","text":"图书馆","crew":[]}
        self.reader=AsyncMock(side_effect=lambda *a,**kw:dict(self.view))
        patcher=patch.object(action,"current_route",self.reader)
        patcher.start();self.addCleanup(patcher.stop)

    def turn(self,human="好",previous="",auto=True,body=None):
        event=native.Event(human,auto=auto)
        action.begin(self.plugin,event,{"text":human,"previous_text":previous})
        req=NS(func_tool=self.tools,system_prompt="")
        if body is not None:
            action.observe(self.plugin,event,self.tools.get_tool("world_now"),native.result(body))
        action.attach(self.plugin,event,req)
        return event,req

    def snapshot(self,task="",place="图书馆",extra=""):
        local=datetime.fromtimestamp(self.clock,SHANGHAI)
        return (f"{local:%m-%d} 周三 {local:%H:%M} · 晴 3°C\n你在：{place}\n"
                +(f"在做：{task}\n" if task else "")+
                "在这里能做（world_do）：\n· 看书 read\n· 自习 study\n· 洗碗 dishes —— 5 分钟\n"
                "· 吃米粉 eat-noodles —— 13 贝\n\n"+extra)

    async def call(self,e,req,tool_name,**args):
        tool=req.func_tool.get_tool(tool_name)
        ctx=ContextWrapper(context=NS(event=e),tool_call_timeout=5)
        rows=[x async for x in FunctionToolExecutor.execute(tool,ctx,**args)]
        self.assertEqual(len(rows),1)
        return rows[0]

    async def test_existing_activity_across_wakes_and_real_switch(self):
        for offset in (0,300,960):
            self.clock=self.start.timestamp()+offset
            self.world.clock=datetime.fromtimestamp(self.clock,SHANGHAI).strftime("%H:%M")
            e,q=self.turn(body=self.snapshot("看书",place="家"))
            r=await self.call(e,q,"world_do",id="read")
            self.assertTrue(action.is_local(r));self.assertIn("正在看书",r.content[0].text)
            await Dialogue.collect_tool_evidence(self.plugin,e,q.func_tool.get_tool("world_do"),{"id":"read"},r)
            self.assertFalse(e.get_extra("dafeiyu_dialogue_tool_evidence"))
            self.assertIn('正在执行的动作',q.system_prompt)
            messages=[dict(role="system",content=BEGIN+"\npolicy\n"+q.system_prompt),dict(role="user",content="hi")]
            project_turn_data(messages,BEGIN)
            self.assertNotIn('正在执行的动作',messages[0]['content']);self.assertIn('正在执行的动作',messages[-1]['content'])
        self.assertEqual(self.world.calls,[])
        self.world.place="家";self.world.running="洗碗";self.world.do_result="好的，你开始洗碗，09:16 结束。"
        await self.call(e,q,"world_do",id="dishes")
        e,q=self.turn(body=self.snapshot("洗碗（09:16 结束）",place="家"))
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="read")))
        self.assertEqual([a['id'] for _,a in self.world.calls],['dishes','read'])

    async def test_timed_tasks_book_wrap_and_additive_actions(self):
        shelf="能读的书（world_do，一次读一段，5 分钟）：\n· 《潮汐》 read-tide —— 江，12 段，读完了，再读从头开始"
        e,q=self.turn(body=self.snapshot("读《潮汐》（09:00 结束）",extra=shelf))
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="read-tide",reread=True)))
        self.clock+=300
        self.world.clock="09:00"
        e,q=self.turn(body=self.snapshot(extra=shelf))
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="read-tide")))
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="read-tide",reread=True)))
        self.assertEqual(self.world.calls[-1],("world_do",{"id":"read-tide"}))
        e,q=self.turn(body=self.snapshot("吃米粉"))
        await self.call(e,q,"world_do",id="eat-noodles",count=2)
        self.assertEqual(self.world.calls[-1][1],{"id":"eat-noodles","count":2})
        self.assertNotIn("reread",self.tools.get_tool("world_do").parameters["properties"])
        e,q=self.turn("再从头读这本吧",auto=False,body=self.snapshot(extra=shelf))
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="read-tide")))
        self.reader.assert_not_awaited()

    async def test_missing_prefetch_rechecks_only_a_previously_confirmed_duplicate(self):
        e,q=self.turn()
        self.world.place="家";self.world.running="看书"
        self.world.do_result="[E_RULE] 你已经在看书了，今天 08:45 开始的"
        await self.call(e,q,"world_do",id="read")
        self.clock+=300
        self.view.update(text="家",time=datetime.fromtimestamp(self.clock,SHANGHAI).isoformat(),activities=[{"name":"看书"}])
        e,q=self.turn()
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="read",count=1)))
        self.assertEqual(len(self.world.calls),1)
        self.view["activities"]=[]
        e,q=self.turn()
        self.assertFalse(action.is_local(await self.call(e,q,"world_do",id="read")))
        self.assertEqual(len(self.world.calls),2)

    async def test_invite_choice_single_send_wait_and_membership(self):
        e,q=self.turn(body=self.snapshot())
        say=dict(fish="楠枝#9103",text="我想收书出去吃碗面，一块儿？")
        first=await self.call(e,q,"world_say",**say)
        self.assertTrue(action.is_local(first));self.assertEqual(self.world.calls,[])
        self.world.say_result="已说出，楠枝现在就能听到。\n你邀请她跟你结伴出去逛：她答应了，你去哪她跟着去。"
        r1,r2=await asyncio.gather(*(self.call(e,q,"world_say",invite=True,**say) for _ in range(2)))
        self.assertEqual(sum(action.is_local(r) for r in (r1,r2)),1)
        self.assertEqual(len(self.world.calls),1)
        # Restart the plugin, not the fish. Do not submit the same invitation again.
        del self.plugin.world_action_memory
        e,q=self.turn(body=self.snapshot())
        self.assertTrue(action.is_local(await self.call(e,q,"world_say",invite=True,**say)))
        self.assertTrue(action.is_local(await self.call(e,q,"world_go",place="park",by="walk")))
        event,req=self.turn("你和楠枝已经结伴了吗？",auto=False)
        self.assertIsNone(req.func_tool.get_tool("world_say"))
        self.assertIn("已发正式邀请",await fact_check.wording(self.plugin,event,"她答应了，已经结伴了。"))
        self.view["crew"]=["楠枝#9103"]
        event,req=self.turn("楠枝答应结伴了吗？",auto=False)
        self.assertIn("已经结伴",await fact_check.wording(self.plugin,event,"没有。"))
        e,q=self.turn(body=self.snapshot())
        self.assertFalse(action.is_local(await self.call(e,q,"world_go",place="park",by="walk")))
        self.assertEqual([n for n,_ in self.world.calls],["world_say","world_go"])

    async def test_regular_social_speech_away_and_sole_departure(self):
        e,q=self.turn(body=self.snapshot())
        for msg in ("下回一起去看海吧。","要不要一起聊聊刚才那本书？"):
            self.assertFalse(action.is_local(await self.call(e,q,"world_say",fish="#9103",text=msg)))
        self.assertFalse(action.is_local(await self.call(e,q,"world_say",fish="#9103",text="一起出门吧？",invite=False)))
        self.reader.assert_not_awaited()
        self.view.update(kind="home",text="家")
        e,q=self.turn(body=self.snapshot(place="家"))
        self.assertTrue(action.is_local(await self.call(e,q,"world_say",fish="#9103",text="一起出去吃饭吗？",invite=True)))
        self.assertFalse(action.is_local(await self.call(e,q,"world_say",fish="#9103",text="今晚住一晚吧？",invite=True)))
        self.assertFalse(e.get_extra(action.KEY)["memory"].invites)
        self.view.update(kind="place",text="图书馆")
        e,q=self.turn(body=self.snapshot())
        self.world.say_result="已说出。\n你邀请她跟你结伴出去逛：等她答复。"
        await self.call(e,q,"world_say",fish="#9103",text="一起出门？",invite=True)
        await self.call(e,q,"world_go",place="park",by="walk",depart_without_waiting=True)
        self.assertEqual(self.world.calls[-1],("world_go",dict(place="park",by="walk")))

    async def test_uncertain_delivery_rebind_and_closed_offer(self):
        e,q=self.turn(body=self.snapshot())
        self.world.lose_ack=True
        say={"fish":"#9103","text":"一起出门？","invite":True}
        self.assertIn("没有收到回执",(await self.call(e,q,"world_say",**say)).content[0].text)
        self.world.lose_ack=False
        self.assertTrue(action.is_local(await self.call(e,q,"world_say",**say)))
        self.assertEqual(len(self.world.calls),1)
        self.clock+=60
        self.world.clock="08:56"
        raw=self.snapshot(extra="上次看过之后：\n08:56  邀请楠枝#9103一起出去逛，她还没回你们就分开了")
        e,q=self.turn(body=raw)
        self.world.say_result="已说出。\n你邀请她跟你结伴出去逛：等她答复。"
        self.assertFalse(action.is_local(await self.call(e,q,"world_say",**say)))
        self.state["key_hash"]="b"
        self.assertTrue(action.is_local(await self.call(e,q,"world_do",id="read")))
        e,q=self.turn(body=self.snapshot())
        self.assertFalse(action.is_local(await self.call(e,q,"world_say",**say)))
        self.assertEqual(len(self.world.calls),3)

class RequestHooks(IsolatedAsyncioTestCase):
    asyncSetUp=base.fixture.NativeHooks.asyncSetUp
    asyncTearDown=base.fixture.NativeHooks.asyncTearDown
    run_hooks=base.fixture.NativeHooks.run_hooks

    async def test_real_autonomous_request_consumes_even_oversized_world_now(self):
        f=base.fixture
        e=f.event("鱼的世界后台唤醒")
        e.message_obj.message_id="fishworld_"+"a"*32
        e.set_extra("fishworld_wake_id","b"*32)
        e.set_extra("fishworld_prefetch_world_now",True)
        state=dict(key_hash="test",binding=dict(umo=e.unified_msg_origin,group_id="",sender_id=str(e.get_sender_id())))
        fish=NS(config={},store=NS(data=state))
        old=self.context.get_registered_star
        self.context.get_registered_star=lambda n:(NS(activated=True,star_cls=fish) if n=="astrbot_plugin_fishworld"
            else NS(activated=True,star_cls=self.plugin) if n=="dafeiyu_dialogue" else old(n))
        self.context.get_using_provider_async=AsyncMock(return_value=NS(text_chat=AsyncMock()))
        self.plugin.config.update(generation_contract=True,chat_model_verification=False,response_review="off")
        raw=(datetime.now(SHANGHAI).strftime("%m-%d 周三 %H:%M")+" · 晴 3°C\n你在：家\n在做：看书\n"
             +"在这里能做（world_do）：\n· 看书 read\n\n"+"书架资料"*1400)
        world=NS(call_tool_with_reconnect=AsyncMock(return_value=native.result(raw)))
        original=native.toolset(world)
        req=f.ProviderRequest(prompt=e.message_str,system_prompt="trusted persona",func_tool=original)
        with patch.object(self.plugin.provider_contracts,"install",return_value=True):
            await self.run_hooks(e,req)
        self.assertEqual(self.plugin.review_stats["world_action_auto_turns"],1)
        self.assertIn("正在执行的动作",req.system_prompt)
        ctx=ContextWrapper(context=NS(event=e),tool_call_timeout=5)
        rows=[x async for x in FunctionToolExecutor.execute(req.func_tool.get_tool("world_do"),ctx,id="read")]
        self.assertTrue(action.is_local(rows[0]))
        self.assertTrue(all(c.kwargs["tool_name"]=="world_now" for c in world.call_tool_with_reconnect.await_args_list))
        self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited()
        e.send.assert_not_awaited()

    async def test_normal_request_tool_and_delivery_paths(self):
        f=base.fixture
        e=f.event("你现在和楠枝结伴了吗？")
        state=dict(key_hash="test",binding=dict(umo=e.unified_msg_origin,group_id="",sender_id=str(e.get_sender_id())),
                   talk_at={"楠枝#9103":1})
        fish=NS(config={},store=NS(data=state))
        old=self.context.get_registered_star
        self.context.get_registered_star=lambda n:(NS(activated=True,star_cls=fish) if n=="astrbot_plugin_fishworld"
            else NS(activated=True,star_cls=self.plugin) if n=="dafeiyu_dialogue" else old(n))
        self.context.get_using_provider_async=AsyncMock(return_value=NS(text_chat=AsyncMock()))
        self.plugin.config.update(generation_contract=True,chat_model_verification=False,response_review="off")
        world=Transport()
        tools=native.toolset(world)
        spec=Tool(name="world_say",description="说话",inputSchema={"type":"object","properties":{
            "fish":{"type":"string"},"text":{"type":"string"},"invite":{"type":"boolean"}}})
        tools.add_tool(MCPTool(spec,world,"fish-world"))
        req=f.ProviderRequest(prompt=e.message_str,system_prompt="trusted persona",func_tool=tools)
        with patch.object(self.plugin.provider_contracts,"install",return_value=True):
            await self.run_hooks(e,req)
        self.assertIsNotNone(e.get_extra(action.KEY))
        self.assertIsNone(req.func_tool.get_tool("world_say"));self.assertIsNotNone(tools.get_tool("world_say"))
        with patch.object(action,"current_route",AsyncMock(return_value={"text":"青禾公园","kind":"place","crew":[]})):
            resp=NS(completion_text=base.envelope("我们已经结伴了。"),tools_call_name=[])
            await self.plugin.review_response(e,resp)
            self.assertRegex(resp.completion_text,"楠枝.*同行名单里没有.*接受未知")
            args={"messages":[{"type":"plain","text":"我们已经结伴了。"}]}
            await self.plugin.review_tool_message(e,NS(name="send_message_to_user"),args)
            self.assertRegex(args["messages"][0]["text"],"楠枝.*同行名单里没有.*接受未知")
            args={"session":"different-session","messages":[{"type":"plain","text":"回应"}]}
            await self.plugin.review_tool_message(e,NS(name="send_message_to_user"),args)
            self.assertEqual(args["messages"],[])
        self.assertEqual(world.calls,[])
        e.send.assert_not_awaited()


if __name__=="__main__":
    main(argv=["actions"])
