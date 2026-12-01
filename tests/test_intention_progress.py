"""A sent QQ commitment, a native completion and the primary model's next decision."""
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase,main

from dafeiyu.dialogue.generation import request_contract
from test_activity_continuity import ContinuityRig,action,native,SHANGHAI
from data.plugins.astrbot_plugin_fishworld import intentions
from data.plugins.astrbot_plugin_fishworld.core import StateStore,wake_prompt
from data.plugins.astrbot_plugin_fishworld.main import FishWorldPlugin
from data.plugins.dafeiyu_dialogue import followthrough, turn_audit as audit
from data.plugins.dafeiyu_dialogue.main import Dialogue
from data.plugins.dafeiyu_dialogue.provider_contract import constrain_payload


class IntentRig(ContinuityRig):
    def setUp(self):
        super().setUp()
        self.generator,self.fish,self.transport=native.app(Path(self.temp.name))
        self.fish.config["plan_wakes"]=True
        self.fish.store.data["cursor"]="fixture"
        self.fish._active_plan_offer=None
        self.plugin.context=self.generator.context

    async def turn_event(self,*,auto=True,idle=True,human="本轮空闲",signals=(),mid=None):
        e=native.Event(human,auto=auto)
        key=hashlib.sha256((mid or e.message_obj.message_id).encode()).hexdigest()[:32]
        if auto:
            e.message_obj.message_id="fishworld_"+key
            e.set_extra("fishworld_wake_id",key)
            e.set_extra("fishworld_idle_turn",idle)
            e.set_extra("fishworld_completion_signals",list(signals))
            audit.arm(e,key)
        elif mid:e.message_obj.message_id=mid
        e.set_extra("qa_nonce",key)
        req=NS(func_tool=self.tools,system_prompt=request_contract("",{},True,nonce=key))
        await followthrough.begin(self.generator,e,req,{"text":human},[],self.generator.identity(e))
        action.begin(self.plugin,e,{"text":human})
        body=self.snapshot(place="家",extra="在这里能做（world_do）：\n· 洗脸刷牙 wash-up —— 2 分钟\n· 做运动 exercise —— 2 分钟")
        action.observe(self.plugin,e,self.tools.get_tool("world_now"),native.result(body))
        action.attach(self.plugin,e,req)
        await FishWorldPlugin.offer_plans(self.fish,e,req)
        return e,req

    async def answer(self,e,body,change=None):
        data={"focus":["self"],"claims":[],"learning":native.empty_learning(),"expression":"chat","reply":body}
        if e.get_extra("fishworld_wake_id"):data["fishworld"]={"share":"quiet"}
        if change is not None:data["fishworld_plan"]=change
        response=native.LLMResponse(role="assistant",completion_text=json.dumps(data,ensure_ascii=False))
        await Dialogue.review_response(self.generator,e,response)
        self.assertTrue(e.get_extra("dafeiyu_generation_valid"),e.get_extra("dafeiyu_generation_failure_kind"))
        await FishWorldPlugin.store_plan_response(self.fish,e,response)
        return response

    async def deliver(self,e,body):
        e.set_extra("dafeiyu_confirmed_delivery",[{"kind":"reply","text":body,"at":self.clock}])
        await FishWorldPlugin.remember_spoken_intention(self.fish,e)

    def wire(self,e,req):
        payload={"messages":[{"role":"system","content":req.system_prompt},{"role":"user","content":e.message_str}]}
        with audit.provider_attempt(e.get_extra("qa_nonce")):
            constrain_payload(payload,allow_contract=True)
            audit.observe_payload(payload,{})
        return payload["messages"]

    async def night(self,data):
        self.world.place="家"
        first=data["wash"][0]
        self.tape["wash-up",first["clock"]]=first["raw"]
        self.moment(first["clock"])
        await self.perform(await self.turn_event(),"wash-up")
        self.moment("20:48")
        await self.turn_event(idle=False,signals=data["done"][:1])
        self.moment(data["reply"]["at"])
        e,q=await self.turn_event(auto=False,human="一会儿换身舒服的衣服吧")
        await self.answer(e,data["reply"]["text"])
        e.set_extra("dafeiyu_confirmed_delivery",[{"kind":"reply","text":data["reply"]["text"],"at":self.clock}])
        method=getattr(FishWorldPlugin,"remember_spoken_intention",None)
        if method:await method(self.fish,e)
        self.moment(data["wash"][1]["clock"])
        e,q=await self.turn_event()
        return e,q,self.wire(e,q)


class IntentionProgress(IntentRig,IsolatedAsyncioTestCase):
    async def test_real_contract_confirmation_and_first_wire(self):
        t="刷完牙就换那件浅灰色睡衣。"
        data=dict(wash=[{"clock":"20:46","raw":"好的，你又开始洗脸刷牙，20:48 结束。\n—— 现在 20:46 · 在家 · 在做：洗脸刷牙（20:48 结束）"},{"clock":"20:53"}],
                  done=[self.done("20:48")],reply={"at":"20:49","text":t})
        e,q,messages=await self.night(data)
        self.assertNotIn("浅灰色",messages[0]["content"])
        section=messages[-1]["content"].split("<!-- BEGIN_DAFEIYU_WORLD_CONTINUITY -->\n")[1].split("\n<!-- END_")[0]
        record=json.loads(section)["自己的下一步"]
        self.assertEqual(record["当时打算接着做"],"换那件浅灰色睡衣")
        self.assertEqual(record["前一步已完成"],{"动作":"洗脸刷牙","时间":"20:48"})
        self.assertEqual((record["时间"],record["来源"]),("20:49","私聊已说出口"))
        self.assertTrue(e.get_extra(audit.EVENT_KEY).continuity_on_wire)
        self.assertEqual(self.fish.store.data["world_plans"],[])
        self.assertEqual(e.sent,[])

    async def test_only_delivered_explicit_decisions(self):
        e,q=await self.turn_event(auto=False)
        text="我待会儿去图书馆。"
        await self.answer(e,text,{"op":"intend","next":"去图书馆"})
        self.assertIsNone(self.fish.current_intention(e))
        await self.deliver(e,"这套睡衣挺好看。")
        self.assertIsNone(self.fish.current_intention(e))
        await self.deliver(e,text)
        self.assertEqual(self.fish.current_intention(e)["next"],"去图书馆")
        for t,n in [("这套睡衣挺好看。","睡衣"),("如果有空我会去游泳。","去游泳"),("你打算去游泳吗？","去游泳")]:
            other,_=await self.turn_event(auto=False)
            await self.answer(other,t,{"op":"intend","next":n})
            await self.deliver(other,t)
            self.assertEqual(self.fish.current_intention(other)["next"],"去图书馆")

    async def test_self_intention_restart_drop_and_no_new_timer(self):
        e,q=await self.turn_event()
        await self.answer(e,"",{"op":"intend","next":"回家把书放好"})
        self.fish.store=StateStore(self.fish.path,self.clock)
        e,q=await self.turn_event()
        row=self.fish.current_intention(e)
        self.assertIn("自己决定",q.system_prompt)
        self.assertEqual(self.fish.store.data["world_plans"],[])
        await self.answer(e,"",{"op":"clear","id":row["id"]})
        self.assertIsNone(self.fish.current_intention(e))

    async def test_another_speakers_plans_are_not_hers(self):
        for sentence in ("思思待会儿去海边。","待会儿思思去海边。","我待会儿去还书，思思去海边。","我听说思思待会儿去海边。"):
            e,q=await self.turn_event(auto=False)
            await self.answer(e,sentence,{"op":"intend","next":"去海边"})
            await self.deliver(e,sentence)
            self.assertIsNone(self.fish.current_intention(e))
        step={"action":"wash-up","label":"洗脸刷牙","start":self.clock-120,"finished":self.clock}
        self.assertIsNone(intentions.conditional("思思说，刷完牙就去海边",step))

    async def test_she_can_change_her_mind_in_ordinary_words(self):
        e,q=await self.turn_event(auto=False)
        reply="那我改成去海边散步。"
        await self.answer(e,reply,{"op":"intend","next":"去海边散步"})
        await self.deliver(e,reply)
        self.assertEqual(self.fish.current_intention(e)["next"],"去海边散步")

    async def test_snapshot_without_receipt_does_not_finish_a_step(self):
        self.world.place="家"
        await self.perform(await self.turn_event(),"wash-up")
        e,q=await self.turn_event(auto=False)
        said="我刷完牙就去找朋友。"
        await self.answer(e,said)
        await self.deliver(e,said)
        self.moment("20:53")
        e,q=await self.turn_event()
        self.assertNotIn("前一步已完成",q.system_prompt)
        e,q=await self.turn_event(signals=[self.done("20:48")],idle=False)
        self.assertIn("前一步已完成",q.system_prompt)
        self.assertGreater(self.fish.current_intention(e)["after"]["finished"],0)
        await self.perform((e,q),"exercise")
        e,q=await self.turn_event()
        self.assertIn("20:48",q.system_prompt)

    async def test_rebind_epoch_and_delayed_delivery(self):
        early,_=await self.turn_event(auto=False)
        late,_=await self.turn_event(auto=False)
        await self.answer(early,"我待会儿去遛弯。",{"op":"intend","next":"去遛弯"})
        await self.answer(late,"我待会儿去还书。",{"op":"intend","next":"去还书"})
        await self.deliver(late,"我待会儿去还书。")
        await self.deliver(early,"我待会儿去遛弯。")
        self.assertEqual(self.fish.current_intention(late)["next"],"去还书")
        late.set_extra("dafeiyu_context_epoch",1)
        self.assertIsNone(self.fish.current_intention(late))
        self.fish.store.data["key_hash"]="another"
        self.assertIsNone(self.fish.current_intention(early))

    async def test_only_correct_native_action_retires_the_next_decision(self):
        e,q=await self.turn_event()
        await self.answer(e,"",{"op":"intend","next":"做运动","target":{"tool":"world_do","id":"exercise"}})
        e,q=await self.turn_event()
        tool=q.func_tool.get_tool("world_do")
        args={"id":"exercise"}
        for payload in (action.local_note("好的，你开始做运动"),native.result("[E_RULE] 不行")):
            await Dialogue.collect_tool_evidence(self.plugin,e,tool,args,payload)
        self.assertIsNotNone(self.fish.current_intention(e))
        await self.fish.intention_receipt(e,"world_do",{"id":"wash-up"},"好的，你开始洗脸刷牙。")
        self.assertIsNotNone(self.fish.current_intention(e))
        reply=await self.perform((e,q),"exercise")
        await Dialogue.collect_tool_evidence(self.plugin,e,tool,args,reply)
        self.assertIsNone(self.fish.current_intention(e))

    async def test_primary_choice_before_executor_and_no_double_counting(self):
        self.world.place="家"
        await self.perform(await self.turn_event(),"wash-up")
        self.moment("20:53")
        counters=Counter()
        for name,tools,fields in [
            ("repeat",["world_do","world_do"],[{"id":"洗脸刷牙"},{"id":"exercise"}]),
            ("new_reason",["world_do"],[{"id":"wash-up","repeat_for":"出门前有新打算"}]),
            ("different",["world_now","world_do"],[{},{"id":"exercise"}]),
            ("read_only",["world_now"],[{}]),("rest",[],[])]:
            e,q=await self.turn_event(signals=[self.done("20:48")])
            self.wire(e,q)
            nonce=e.get_extra("qa_nonce")
            audit.observe_choice(None,NS(tools_call_name=["world_do"],tools_call_args=[{"id":"wash-up"}]),q.func_tool)
            audit.observe_choice(nonce,NS(tools_call_name=tools,tools_call_args=fields),q.func_tool)
            e.set_extra("dafeiyu_generation_valid",True);e.set_extra("dafeiyu_world_quiet",True)
            audit.finish(e,counters);audit.finish(e,counters)
            self.assertEqual(counters["world_idle_choice_"+name],1)
        self.assertEqual(counters["world_idle_choice_after_completion"],5)
        self.assertEqual(len(self.writes),1)

    async def test_unseen_or_event_turn_is_outside_the_denominator(self):
        counters=Counter()
        for idle,tamper in [(False,False),(True,True)]:
            e,q=await self.turn_event(idle=idle)
            if tamper:q.system_prompt=q.system_prompt.replace('"空闲"','"不同"')
            self.wire(e,q)
            audit.observe_choice(e.get_extra("qa_nonce"),NS(tools_call_name=[],tools_call_args=[]),q.func_tool)
            e.set_extra("dafeiyu_generation_valid",True);audit.finish(e,counters)
        self.assertEqual(counters,Counter())

    def test_prompt_and_untrusted_data(self):
        self.assertIn("歇会儿",wake_prompt([],idle=True,free_time=True))
        self.assertNotIn("歇会儿",wake_prompt([{"item":self.done("20:48")}]))
        self.assertIsNone(intentions.visible({"id":"broken","at":float("nan")},("one","two"),None,self.clock))
        self.assertFalse(intentions.native_started({"tool":"world_go","place":"park"},"world_go",{"place":"park"},"好的，步行的话要 8 分钟"))


if __name__=="__main__":
    main(argv=[__file__])
