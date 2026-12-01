"""Keep FishWorld status checks scoped to what the QQ owner actually asked."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_verified_fish_dialogue as fixtures
from data.plugins.dafeiyu_dialogue import fact_check as check
from data.plugins.dafeiyu_dialogue import live_progress as progress


class PrivateStatus(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.Verify.setUp
    request = fixtures.Verify.request
    view = fixtures.Verify.view

    async def test_quoted_reported_peer_and_past_status_dont_fetch_self(self):
        with patch.object(check, "current_route", AsyncMock()) as route:
            for human in ("我妈问我到家了吗，我真烦", "我妈问我，到家了吗？", "你知道思思现在在哪吗？",
                          "思思呢，在哪儿？", "她发来消息说“你在干嘛？”", "昨天，你在干嘛？",
                          "你回家吧", "你回家吗？", "在忙吗？"):
                with self.subTest(human=human):
                    event, req = await self.request(human)
                    self.assertNotIn("本轮现状", req.system_prompt)
                    self.assertEqual(await check.wording(self.plugin,event,"听着确实挺烦的。"),"听着确实挺烦的。")
            route.assert_not_awaited()

    async def test_direct_activity_and_place_keep_on_topic_draft(self):
        route = AsyncMock(return_value=self.view("家","读《灶边闲话》"))
        with patch.object(check,"current_route",route):
            event, req = await self.request("听澜，你现在在干嘛？")
            self.assertIn("灶边闲话",req.system_prompt)
            self.assertNotIn("until",req.system_prompt)
            self.assertEqual(await check.wording(self.plugin,event,"窝着看书呢。你忙完啦？"),"窝着看书呢。你忙完啦？")
            self.assertEqual(await check.wording(self.plugin,event,"读《另一本书》呢。"),"我正在读《灶边闲话》。")
            event, req = await self.request("思思刚走。你现在在哪儿？")
            self.assertNotIn("灶边闲话",req.system_prompt)
            self.assertEqual(await check.wording(self.plugin,event,"在家呢，怎么啦？"),"在家呢，怎么啦？")
            self.assertEqual(await check.wording(self.plugin,event,"在车站呢。"),"我在家。")
            self.assertEqual(await check.wording(self.plugin,event,"在车站呢，你吃了吗？"),"我在家。你吃了吗？")
            self.assertEqual(route.await_count,2)

    async def test_current_clock_only_for_a_timing_question(self):
        view = self.view("家","洗碗")
        deadline = view["activities"][0]["until"][11:16]
        with patch.object(check,"current_route",AsyncMock(return_value=view)):
            event, req = await self.request("你大概几点忙完？")
            self.assertIn("until",req.system_prompt)
            out = await check.wording(self.plugin,event,"还说不好。")
            self.assertIn(deadline,out)
            accurate = f"大概{deadline}能忙完，你先吃。"
            self.assertEqual(await check.wording(self.plugin,event,accurate),accurate)
            event, _ = await self.request("你在干嘛呢？")
            out = await check.wording(self.plugin,event,"碗洗完了。你吃了吗？")
            self.assertIn("正在洗碗",out)
            self.assertIn("你吃了吗",out)
            self.assertNotIn(deadline,out)

    async def test_destination_for_arrival_time_must_match(self):
        view = self.view("去图书馆的路上","",kind="trip")
        view.update(to="library",to_name="图书馆",arrive=self.view()["activities"][0]["until"])
        clock = view["arrive"][11:16]
        with patch.object(check,"current_route",AsyncMock(return_value=view)):
            event, req = await self.request("你几点到家？")
            self.assertNotIn('"arrive"',req.system_prompt)
            self.assertNotIn(clock,await check.wording(self.plugin,event,f"{clock}到家。"))
            event, _ = await self.request("你几点到？")
            self.assertIn(clock,await check.wording(self.plugin,event,"忙着呢。"))
            view.update(to="home",to_name="家",text="回家的路上")
            event, _ = await self.request("你什么时候到家？")
            accurate = f"估计{clock}到家，你先吃。"
            self.assertEqual(await check.wording(self.plugin,event,accurate),accurate)

    async def test_washing_dishes_doesnt_prove_dinner_is_ready(self):
        with patch.object(check,"current_route",AsyncMock(return_value=self.view("家","洗碗"))):
            event, _ = await self.request("饭好了吗？")
            out = await check.wording(self.plugin,event,"我在家洗碗，饭肯定好了。")
            self.assertIn("还说不准",out)
            event, _ = await self.request("碗洗完了吗？")
            out = await check.wording(self.plugin,event,"我正在洗碗呢。")
            self.assertEqual(out,"我正在洗碗呢。")

    async def test_simple_questions_still_reach_the_check(self):
        for human, focus in (("听澜，到了没？","place"),("现在在干嘛呢","activity"),("饭好了吗？","meal"),
                             ("现在你在哪？","place"),("你什么时候结束？","task_time")):
            self.assertEqual(progress.status_question(human),focus)


class FeelingRepair(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.base.fixture.NativeHooks.asyncSetUp
    asyncTearDown = fixtures.base.fixture.NativeHooks.asyncTearDown
    ready = fixtures.base.SingleGeneration.ready
    run_hooks = fixtures.base.fixture.NativeHooks.run_hooks
    human = "我妈问我到家了吗，我真烦"

    async def test_numeric_list_is_discarded_and_the_original_disclosure_is_answered(self):
        self.plugin.config.update(chat_model_verification=False,response_review="off")
        event,_ = await self.ready(self.human)
        reply = "被这么一问，你心里那股烦劲儿就上来了。"
        obj = json.loads(fixtures.base.envelope(reply))
        obj["focus"] = ["social"]
        model = AsyncMock(return_value=SimpleNamespace(completion_text=json.dumps(obj,ensure_ascii=False)))
        self.context.get_using_provider_async.return_value = SimpleNamespace(text_chat=model)
        response = SimpleNamespace(completion_text="[11]",tools_call_name=[])
        await self.plugin.review_response(event,response)
        self.assertEqual(response.completion_text,reply)
        model.assert_awaited_once()
        packet = json.loads(model.call_args.kwargs["prompt"])
        self.assertEqual((packet["human"],packet["draft"],packet["world_results"]),(self.human,"",[]))
        self.assertIsNone(model.call_args.kwargs.get("func_tool"))
        self.assertFalse(event.send.called or event.get_extra("fishworld_plan_change") or event.get_extra("dafeiyu_learning_pending"))

    async def test_normal_reply_quotes_queries_and_active_delivery_do_not_trigger_repair(self):
        from data.plugins.dafeiyu_dialogue.generation_workflow import personal_feeling
        for human in ("我烦吗？","她说“我真烦”","她说，我真烦","这句话写的是：我真烦",
                      "你查一下图书馆几点开门，我真烦","你现在在哪，我真烦","我妈问我到家了吗"):
            self.assertFalse(personal_feeling(human),human)
        model = AsyncMock()
        event,_ = await self.ready(self.human)
        self.context.get_using_provider_async.return_value = SimpleNamespace(text_chat=model)
        valid = fixtures.base.envelope("被问烦了呀。")
        self.assertEqual((await self.plugin.parse_generation_response(event,valid)).reply,"被问烦了呀。")
        for key, value in (("fishworld_wake_id","timer"),("dafeiyu_world_action_scope","bound"),
                           ("dafeiyu_confirmed_delivery",[{"kind":"reply"}])):
            event.set_extra(key,value)
            with self.assertRaises(ValueError):
                await self.plugin.parse_generation_response(event,"[11]")
            event.set_extra(key,None)
        model.assert_not_awaited()

    async def test_repair_cannot_pass_a_second_numeric_fragment(self):
        event,_ = await self.ready(self.human)
        obj = json.loads(fixtures.base.envelope("[11]"))
        obj["focus"] = ["social"]
        model = AsyncMock(return_value=SimpleNamespace(completion_text=json.dumps(obj)))
        self.context.get_using_provider_async.return_value = SimpleNamespace(text_chat=model)
        with self.assertRaises(ValueError):
            await self.plugin.parse_generation_response(event,"[11]")
        model.assert_awaited_once()
        self.assertFalse(event.send.called)


if __name__ == "__main__":
    unittest.main()
