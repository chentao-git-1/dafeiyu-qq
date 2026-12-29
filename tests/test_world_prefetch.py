"""The first FishWorld model call receives bounded native state, including the real menu IDs."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import test_cognition as base
import test_fishworld_followthrough as native
from data.plugins.dafeiyu_dialogue import action_continuity, fact_check, personal_actions, turn_audit, world_prefetch as pre
from data.plugins.dafeiyu_dialogue.prompt_cache import project_turn_data
from data.plugins.dafeiyu_dialogue.main import Dialogue
from data.plugins.dafeiyu_dialogue.world_activity import FLOW
from dafeiyu.dialogue.generation import validate_claim_sources, empty_learning


def overview(*, long=True, task=True):
    fields=["11-25 周三 21:08 · 晴 2°C","你在：家"]
    if task:fields+=["在做：洗个热水澡（21:19 结束）","同时：洗衣服（21:27 完成）"]
    fields+=["身体：有点饱","穿着：深蓝色毛衣","自行车：停在家楼下",""]
    if long:fields+=["房屋的说明。"*1200,""]
    fields+=["你的家（小区）· 不要的东西 world_do 填 throw- 加 id 扔掉",
             "你的东西：自行车 bike 1 辆、饭团 onigiri 1 个",
             "冰箱（占了 3 格）：青菜 greens 2 把","",
             "在这里能做（world_do）：","· 洗个热水澡 bath —— 15 分钟","· 洗碗 dishes —— 5 分钟","",
             "这里现在做不了的：看电视（需要有电视）","",
             "能吃的（world_do）：","· 清炒青菜 eat-dish-15506、eat-dish-15507 —— 2 盘，一盘 15 分钟，不新鲜了","",
             "可交换的物品（world_do 填 swap- 加物品的 id）：","· 书签 swap-bookmark —— 需要一张邮票","",
             "栖墨#9101（消息，今天 21:07）：","> 我到了图书馆。","> 刚才说的那张桌子在左边。","",
             "上次看过之后：","21:07 洗好了衣服。"]
    return "\n".join(fields)


class Projection(unittest.TestCase):
    def test_short_and_exact_length_are_verbatim(self):
        raw=overview(long=False)
        for size in (len(raw),5000,5001):
            # Add an uninteresting line; do not change the latest verified fields.
            text=raw if size==len(raw) else raw+"\n"+"景"*(size-len(raw)-1)
            seen=pre.inspect_result(native.result(text))
            self.assertEqual(seen.coverage,"full" if size<=5000 else "excerpt")
            if size<=5000:self.assertEqual(seen.text,text)
            else:self.assertLessEqual(len(seen.text),pre.EXCERPT_LIMIT)

    def test_long_rows_keep_location_deadlines_actions_item_conditions_and_speech(self):
        observed=pre.inspect_result(native.result(overview()))
        self.assertEqual(observed.reason,"source_over_limit");self.assertFalse(observed.evidence()["complete"])
        for text in ("你在：家","在做：洗个热水澡（21:19 结束）","同时：洗衣服（21:27 完成）","饭团 onigiri 1 个",
                     "· 洗碗 dishes —— 5 分钟","可交换的物品（world_do 填 swap- 加物品的 id）：",
                     "· 书签 swap-bookmark —— 需要一张邮票","eat-dish-15506、eat-dish-15507 —— 2 盘，一盘 15 分钟，不新鲜了",
                     "栖墨#9101（消息，今天 21:07）：\n> 我到了图书馆。\n> 刚才说的那张桌子在左边。","21:07 洗好了衣服。"):
            self.assertIn(text,observed.text)
        self.assertNotIn("看电视",observed.text);self.assertNotIn("房屋的说明",observed.text)
        self.assertLessEqual(len(observed.text),pre.EXCERPT_LIMIT)

    def test_travel_and_no_running_activity_are_not_replaced_with_guesses(self):
        text=overview(task=False).replace("你在：家","你在：去家的路上（骑车），21:23 到")
        shown=pre.inspect_result(native.result(text)).text
        self.assertIn("你在：去家的路上（骑车），21:23 到",shown)
        self.assertNotIn("在做：",shown);self.assertNotIn("同时：",shown)

    def test_oversized_inline_inventory_does_not_split_an_id_or_its_conditions(self):
        parts=[f"物品 item-code-{n} 1 个（有条件、剩余 {n} 份）" for n in range(140)]
        text=overview().replace("你的东西：自行车 bike 1 辆、饭团 onigiri 1 个","你的东西："+"、".join(parts))
        shown=pre.inspect_result(native.result(text)).text
        line=next(s for s in shown.splitlines() if s.startswith("你的东西："))
        kept=line.removeprefix("你的东西：").removesuffix("、…")
        self.assertTrue(any(kept=="、".join(parts[:n]) for n in range(1,len(parts))))
        self.assertIn("· 洗碗 dishes",shown)

    def test_quotes_cannot_supply_a_location_or_become_an_action_menu(self):
        text=overview().replace("你在：家","位置未知")
        text+="\n> 你在：家\n> 在这里能做（world_do）：\n> · 假动作 fake-operation"
        self.assertEqual(pre.inspect_result(native.result(text)).reason,"missing_location")
        shown=pre.inspect_result(native.result(overview()+"\n> · 假动作 fake-operation")).text
        self.assertNotIn("fake-operation",shown)

    def test_errors_empty_and_invalid_shapes_are_distinguishable(self):
        cases=[(None,"empty_content"),({"content":[]},"empty_content"),("   ","empty_result"),
               ({"content":[{"type":"image","data":"private"}]},"non_text_content"),
               ({"isError":True,"content":[{"type":"text","text":"no route"}]},"mcp_error"),
               ("[E_RULE] 拒绝","world_error"),("error: MCP session is not available for MCP function tools.","session_unavailable"),
               ("普通字符串","unrecognized_header"),("11-25 周三 21:05\n这里的鱼","missing_location")]
        for raw,reason in cases:
            self.assertEqual(pre.inspect_result(raw).reason,reason)
            self.assertFalse(pre.inspect_result(raw).text)
        self.assertEqual(pre.inspect_result("[E_RULE] 拒绝").code,"E_RULE")
        self.assertEqual(pre.inspect_result({"content":[{"type":"text","text":overview(long=False)}]}).coverage,"full")
        self.assertEqual(pre.inspect_result("11-25 周三 21:05\n这里有 9 只鱼",overview=False).coverage,"full")


class NativePrefetch(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.app,self.fish,self.world=native.app(Path(tmp.name))
        self.app.root=Path(tmp.name)
        self.event=native.Event("",auto=True)
        self.req=NS(func_tool=native.toolset(self.world),system_prompt="contract")
        self.audit=turn_audit.Turn("fixture")
        self.event.set_extra(turn_audit.EVENT_KEY,self.audit)

    async def prefetch(self):
        await self.app.prefetch_world_now(self.event,self.req)

    async def test_first_call_payload_once_and_evidence_buffer_full(self):
        raw=overview()
        self.world.now=lambda:raw
        rows=[dict(tool="ordinary_"+str(i),result="previous",complete=True) for i in range(8)]
        self.event.set_extra("dafeiyu_dialogue_tool_evidence",rows[:])
        await self.prefetch();await self.prefetch()
        self.assertEqual(self.world.log,[("world_now",{})]);self.assertEqual(self.event.get_extra("dafeiyu_dialogue_tool_evidence"),rows)
        self.assertEqual(self.req.system_prompt.count("BEGIN_DAFEIYU_WORLD_PREFETCH"),1)
        wire=[{"role":"system","content":self.req.system_prompt},{"role":"user","content":"自主活动"}]
        project_turn_data(wire,"contract")
        self.assertNotIn("eat-dish-15506",wire[0]["content"])
        self.assertTrue(turn_audit._matches(wire[-1]["content"],"WORLD_PREFETCH",self.audit.expected["WORLD_PREFETCH"]))
        self.assertIn('"coverage": "excerpt"',wire[-1]["content"])
        self.assertIn("在做：洗个热水澡",wire[-1]["content"])
        self.assertIn("工具",wire[0]["content"])
        self.assertEqual(self.app.review_stats["world_prefetch_excerpt"],1)
        self.assertEqual(self.app.review_stats["world_prefetch_full_evidence_buffer"],1)

        source=pre.latest(self.app,self.event)
        self.assertFalse(source["complete"])
        # Exercise the final generation's own validation, which supplies the named
        # receipt even though the eight ordinary evidence slots are already occupied.
        self.app.feature=lambda _:False
        body="这会儿我在家。"
        obj={"focus":["action"],"claims":[{"kind":"external_action","span":body,"evidence_ids":["tool:world_now"]}],
             "learning":empty_learning(),"expression":"chat","reply":body}
        response=native.LLMResponse(role="assistant",completion_text=json.dumps(obj,ensure_ascii=False))
        with patch("data.plugins.dafeiyu_dialogue.generation_workflow.validate_claim_sources",wraps=validate_claim_sources) as verify:
            await self.app.finalize_generation(self.event,response)
        verify.assert_called_once()
        self.assertEqual(verify.call_args.args[1]["tool:world_now"]["data"],source)
        self.assertEqual(verify.call_args.args[2]["tool:world_now"]["data"],source)
        self.assertEqual(self.world.log,[("world_now",{})])

    async def test_explicit_native_read_supersedes_previous_excerpt(self):
        self.world.now=lambda:overview()
        await self.prefetch()
        self.assertEqual(pre.latest(self.app,self.event)["coverage"],"excerpt")
        tool=self.req.func_tool.get_tool("world_now")
        later=overview(long=False).replace("21:19 结束","21:29 结束")
        await self.app.collect_tool_evidence(self.event,tool,{},native.result(later))
        self.assertEqual(pre.latest(self.app,self.event)["result"],later)

    async def test_direct_questions_about_her_body_get_one_native_read(self):
        self.world.now = lambda: overview().replace("有点饱", "有点累 · 体感很热（屋里 22°C）")
        for text in ("听澜，冷不冷？", "你现在肚子饿吗？", "你身体还好吗", "你有没有哪里不舒服？",
                     "你自己检查一下，你肚子不是不舒服吗", "肚子疼不疼？"):
            self.world.log.clear()
            self.event = native.Event(text)
            self.req = NS(func_tool=native.toolset(self.world), system_prompt="")
            await self.prefetch()
            await self.prefetch()
            self.assertEqual(self.world.log, [("world_now", {})], text)
            self.assertIn("身体：有点累 · 体感很热", self.req.system_prompt)
        for text in ("我有点累了", "你觉得我冷不冷？", "她饿了吗", "你昨天冷不冷？", "如果你累了呢",
                     "你觉得我肚子疼不疼？", "我肚子疼", "昨天你胃还痛吗", "她说“你肚子疼不疼？”"):
            self.world.log.clear()
            self.event = native.Event(text)
            self.req = NS(func_tool=native.toolset(self.world), system_prompt="")
            await self.prefetch()
            self.assertFalse(self.world.log, text)
        self.event = native.Event("累不累？")
        self.event.unified_msg_origin = "another:FriendMessage:123"
        await self.prefetch()
        self.assertFalse(self.world.log)

    async def test_first_private_outfit_turn_has_the_complete_menu_and_can_act_immediately(self):
        human = "听澜，去换件衣服吧"
        self.event = native.Event(human)
        self.req.contexts = []
        self.event.set_extra("dafeiyu_current_world_detail", True)
        action_continuity.begin(self.app, self.event, {"text":human})
        raw = self.world.now().replace("衣柜（", "\n" + "景" * 5100 + "\n衣柜（")
        self.world.now = lambda:raw
        await self.prefetch()
        await self.prefetch()
        with patch.object(fact_check,"read",AsyncMock(side_effect=AssertionError("duplicate wardrobe lookup"))):
            await fact_check.prepare(self.app,self.event,self.req,{"text":human})
        self.assertEqual(self.world.log,[("world_now",{"full":True})])
        self.assertTrue(self.event.get_extra(action_continuity.KEY)["menu"][2].full)
        self.assertIn(native.GOLD,self.event.get_extra(fact_check.KEY)["personal"]["choices"])
        wire=[{"role":"system","content":self.req.system_prompt},{"role":"user","content":"保留前文"},
              {"role":"assistant","content":"前文回答"},{"role":"user","content":human}]
        project_turn_data(wire,"contract")
        self.assertEqual(wire[1]["content"],"保留前文")
        self.assertIn('"full": true',wire[-1]["content"])
        self.assertIn(json.dumps(raw[raw.index("衣柜（"):],ensure_ascii=False)[1:-1],wire[-1]["content"])
        self.assertNotIn("景" * 100,wire[-1]["content"])
        self.assertIn("穿着：",wire[-1]["content"])
        await native.call(self.app,self.event,self.req,"world_update",{"outfit":native.GOLD})
        self.assertEqual(self.world.log[-1],("world_update",{"outfit":native.GOLD}))
        self.assertIsNone(pre.fresh_menu(self.app,self.event))
        self.assertIsNone(pre.latest(self.app,self.event))

    async def test_incomplete_wardrobe_keeps_native_fallback(self):
        self.event = native.Event("去换件衣服")
        self.world.now = lambda:overview()
        await self.prefetch()
        read = AsyncMock(side_effect=["",native.World().now()])
        action = dict(kind="outfit",mode="act",target="衣服")
        await personal_actions.prepare(self.app,self.event,{},action,None,read)
        self.assertEqual([call.args[3] for call in read.await_args_list],["world_profile","world_now"])
        self.assertIn(native.GOLD,action["choices"])

    async def test_only_explicit_private_menu_requests_and_fresh_receipts(self):
        for text in ("你去换身衣服吧", "换上今天新买的毛衣，拍一张给我看看", "看看你的衣柜",
                     "你衣柜里都有哪些衣服", "查看鱼世界完整现状", "鱼世界现在都能做什么", "查看可用操作列表"):
            self.event = native.Event(text)
            self.req = NS(func_tool=native.toolset(self.world),system_prompt="")
            self.world.log.clear()
            await self.prefetch()
            self.assertEqual(self.world.log,[("world_now",{"full":True})],text)
        manual = {"after":"test-cursor"}
        await native.call(self.app,self.event,self.req,"world_now",manual)
        self.assertEqual(self.world.log[-1],("world_now",manual))
        self.assertIsNone(pre.fresh_menu(self.app,self.event))
        refreshed = pre.latest(self.app,self.event)
        await self.prefetch()
        self.assertNotIn("WORLD_PREFETCH",self.req.system_prompt)
        self.assertIs(pre.latest(self.app,self.event),refreshed)
        self.world.log.clear()
        for text in ("我想换一套衣服", "昨天你换衣服了吗", "你换了毛衣", "你已经换上毛衣了吗", "我想看你的穿搭照",
                     "先别换毛衣", "如果你换身衣服", "她说“换套衣服吧”", "你衣柜真好看", "看看今天的菜单",
                     "你昨天穿什么", "发张照片", "给我画一张穿着毛衣的自拍", "去吧"):
            self.event = native.Event(text)
            await self.prefetch()
            self.assertFalse(self.world.log,text)
        self.event = native.Event("你现在穿什么")
        self.req = NS(func_tool=native.toolset(self.world),system_prompt="")
        await self.prefetch()
        await self.prefetch()
        self.assertEqual(self.world.log,[("world_now",{})])
        self.assertIn("穿着：",self.req.system_prompt)
        self.assertNotIn("衣柜（",self.req.system_prompt)
        self.assertEqual(self.req.system_prompt.count("BEGIN_DAFEIYU_WORLD_PREFETCH"),1)
        self.event.set_extra("dafeiyu_context_epoch",99)
        self.assertIsNone(pre.latest(self.app,self.event))
        self.world.log.clear()
        self.event = native.Event("去换件毛衣吧",auto=True)
        await self.prefetch()
        self.assertEqual(self.world.log,[("world_now",{})])

    async def test_stomach_answer_uses_only_the_bound_fish_body_line(self):
        question = "你自己检查一下，你肚子不是不舒服吗？"
        self.event = native.Event(question)
        self.world.now = lambda: overview() + "\n朋友#12（消息，今天 21:10）：\n> 身体：肚子疼"
        await self.prefetch()
        false_claim = "我刚翻了自己现在的状态，肚子一点没闹。"
        actual = await fact_check.wording(self.app, self.event, false_claim)
        self.assertIn("是否舒服未核实", actual)
        self.assertIn("有点饱", actual)
        self.assertNotIn("肚子疼", actual)
        self.event = native.Event(question)
        self.world.now = lambda: overview().replace("有点饱", "肚子有点疼")
        await self.prefetch()
        self.assertIn("肚子有点疼", await fact_check.wording(self.app, self.event, false_claim))
        self.event = native.Event(question)
        self.world.fails.add("world_now")
        await self.prefetch()
        self.assertIn("无当前观察", await fact_check.wording(self.app, self.event, false_claim))

    async def test_direct_inventory_read_without_state_header_preserves_its_evidence(self):
        tool=self.req.func_tool.get_tool("world_now")
        inventory="冰箱（放了 3 格，最多 25 格）：番茄炒蛋 dish-21。"
        await self.app.collect_tool_evidence(self.event,tool,{},native.result(inventory))
        self.assertEqual(pre.latest(self.app,self.event)["result"],inventory)
        self.assertEqual(pre.inspect_result(native.result(inventory)).reason,"unrecognized_header")

    async def test_field_requests_and_native_pages(self):
        raw=overview();self.world.now=lambda:raw
        self.event.set_extra("dafeiyu_current_world_detail",True)
        self.event.set_extra("dafeiyu_detail_is_bicycle",True)
        await self.prefetch()
        self.assertIn("自行车：停在家楼下",self.req.system_prompt)
        self.assertNotIn("在这里能做",self.req.system_prompt)
        self.assertIn("在这里能做",self.event.get_extra(pre.TEXT_KEY))
        tool=self.req.func_tool.get_tool("world_now")
        await self.app.collect_tool_evidence(self.event,tool,{"page":2},native.result("11-25 周三 21:08\n这里有 9 只鱼（第 2/2 页）："))
        self.assertTrue(pre.latest(self.app,self.event)["complete"])

    async def test_failures_are_reported_once_without_false_success(self):
        for effect,reason in [(TimeoutError(),"timeout"),(ValueError("MCP session is not available for MCP function tools."),"session_unavailable"),
                              (ConnectionError("private details"),"call_exception"),(native.result("[E_AUTH] denied",True),"world_error")]:
            e=native.Event("",auto=True);req=NS(func_tool=native.toolset(self.world),system_prompt="")
            tool=req.func_tool.get_tool("world_now")
            tool.call=AsyncMock(side_effect=effect) if isinstance(effect,Exception) else AsyncMock(return_value=effect)
            await self.app.prefetch_world_now(e,req);await self.app.prefetch_world_now(e,req)
            self.assertNotIn("WORLD_PREFETCH",req.system_prompt);self.assertFalse(pre.latest(self.app,e))
            self.assertEqual(self.app.review_stats["world_prefetch_failure_"+reason],1);tool.call.assert_awaited_once()
        self.assertEqual(self.app.review_stats["world_prefetch_failed"],4)

    async def test_rebinding_and_revocation_do_not_reuse_previous_snapshot(self):
        self.world.now=lambda:overview()
        await self.prefetch()
        self.fish.store.data["key_hash"]="another"
        self.assertIsNone(pre.latest(self.app,self.event))
        await self.prefetch()
        self.assertNotIn("WORLD_PREFETCH",self.req.system_prompt)
        self.assertFalse(self.event.get_extra(pre.TEXT_KEY))
        self.assertEqual(self.app.review_stats["world_prefetch_failure_scope_changed"],1)
        e=native.Event("",auto=True);req=NS(func_tool=native.toolset(self.world),system_prompt="")
        async def switched(*args,**kw):
            self.fish.store.data['key_hash']="other";return native.result(overview())
        req.func_tool.get_tool("world_now").call=switched
        await self.app.prefetch_world_now(e,req)
        self.assertNotIn("WORLD_PREFETCH",req.system_prompt);self.assertFalse(pre.latest(self.app,e))

    async def test_cancel_propagates_and_observer_failure_does_not_hide_authenticated_state(self):
        self.app.collect_tool_evidence=AsyncMock(side_effect=ValueError("local observer"))
        self.world.now=lambda:overview()
        await self.prefetch()
        self.assertIn("WORLD_PREFETCH",self.req.system_prompt)
        self.assertEqual(self.app.review_stats["world_prefetch_observer_error"],1)
        e=native.Event("",auto=True);req=NS(func_tool=native.toolset(self.world),system_prompt="")
        req.func_tool.get_tool("world_now").call=AsyncMock(side_effect=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):await self.app.prefetch_world_now(e,req)


if __name__=="__main__":unittest.main(argv=["world_prefetch"])
