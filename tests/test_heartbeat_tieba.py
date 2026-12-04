"""Exercise optional browsing inside a genuine private heartbeat, using offline public-page fixtures."""
import asyncio
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import test_fishworld_followthrough as unified
import test_heartbeat_integration as native
import test_tieba_reader as pages
from astrbot.core.agent.run_context import ContextWrapper
from astrbot.core.agent.tool import FunctionTool
from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
from astrbot_plugin_fishworld import wording_trial
from astrbot_plugin_tieba_reader import reader
from astrbot_plugin_tieba_reader.heartbeat import SESSION
from astrbot_plugin_tieba_reader.main import TiebaReader
from astrbot_plugin_tieba_reader.pages import TiebaError
from dafeiyu.dialogue.generation import claim_sources
from dafeiyu.dialogue.growth import GLOBAL, GrowthStore
from dafeiyu.dialogue.self_context import default_character
from dafeiyu_dialogue.prompt_cache import project_turn_data


LISTING = ('<div class="threadlist_title"><a href="/p/1234">月面速写</a></div>'
           '<div class="threadlist_title"><a href="/p/5678">另一张月面图</a></div>')


class HeartbeatTieba(unittest.IsolatedAsyncioTestCase):
    bind = native.HeartbeatIntegration.bind
    load = native.HeartbeatIntegration.load
    notes = native.HeartbeatIntegration.notes
    read_world = native.HeartbeatIntegration.read_world
    start_request = native.HeartbeatIntegration.start_request
    finish = native.HeartbeatIntegration.finish

    def setUp(self):
        native.HeartbeatIntegration.setUp(self)
        self.activity = "煮白米饭"
        self.reader = TiebaReader(self.context)
        self.registry["astrbot_plugin_tieba_reader"] = SimpleNamespace(activated=True, star_cls=self.reader)
        for name, handler in (("tieba_forum", self.reader.forum), ("tieba_thread", self.reader.thread)):
            self.tools.add_tool(FunctionTool(name=name, parameters={"type": "object", "properties": {}},
                                             description=name, handler=handler, handler_module_path=type(self.reader).__module__))
        self.fetch = self.enterContext(patch.object(reader, "public_html", new_callable=AsyncMock))
        self.fetch.side_effect = [LISTING, pages.MODERN]
        self.render = self.enterContext(patch.object(reader, "browser_page", new_callable=AsyncMock))
        self.render.side_effect = TiebaError("页面没有更多公开内容。")

    async def wake(self, *, standalone=False):
        if standalone:
            self.registry.pop("dafeiyu_dialogue", None)
        await self.bind()
        await self.plugin.check()
        event, = self.events
        await self.start_request(event, unified=not standalone)
        return event

    async def call_reader(self, event, tool_name, **args):
        context = ContextWrapper(context=SimpleNamespace(event=event), tool_call_timeout=5)
        tool = self.request.func_tool.get_tool(tool_name)
        result, = [value async for value in FunctionToolExecutor.execute(tool, context, **args)]
        return json.loads(result.content[0].text)

    async def pick_wording(self):
        self.dialogue.config["personality_growth_v1"] = True
        self.fetch.side_effect = [LISTING, pages.MODERN.replace("阴影画得很清楚。", "这月亮也太会拿捏光线了。")]
        event = await self.wake()
        self.assertIn("heartbeat.try_wording", self.request.system_prompt)
        await self.call_reader(event, "tieba_forum", forum="天文")
        await self.call_reader(event, "tieba_thread", thread=pages.POST)
        await self.finish(event, {"try_wording": {"post": pages.POST, "quote": "拿捏"}, "reconsider_after_minutes": 5})

    async def ordinary_request(self):
        direct = await self.bind()
        direct.message_str = "我把拍月亮的角度找到了"
        direct.message_obj.raw_message = {}
        req = ProviderRequest(prompt=direct.message_str, system_prompt="contract", func_tool=self.tools)
        await self.dialogue.choose_path(direct, req)
        await self.plugin.heartbeat_admit(direct, req)
        return direct, req

    async def test_first_short_phrase_available_immediately_without_permanent_growth(self):
        await self.pick_wording()
        self.plugin = self.load()
        direct, req = await self.ordinary_request()
        await self.plugin.heartbeat_admit(direct, req)
        self.assertEqual(req.system_prompt.count("拿捏"), 1)
        self.assertNotIn("太会", req.system_prompt)
        self.assertNotIn(pages.POST, req.system_prompt)
        self.assertNotIn("wording", self.plugin.growth_world_actions())
        for spoken, expect in ((direct.message_str, True), ("嗯嗯", False)):
            wire = [{"role": "system", "content": req.system_prompt}, {"role": "assistant", "content": "这个角度挺好。"},
                    {"role": "user", "content": spoken}]
            project_turn_data(wire, "contract", private_chat=True, private_input=(spoken, None))
            self.assertNotIn("拿捏", wire[0]["content"])
            self.assertEqual("拿捏" in wire[-1]["content"], expect)
            self.assertTrue(wire[-1]["content"].endswith(spoken))
        self.assertEqual(self.fetch.await_count, 2)
        self.qq_send.assert_not_awaited()

    async def test_fish_can_release_the_offered_phrase_on_a_later_heartbeat(self):
        await self.pick_wording()
        self.now += 300
        await self.plugin.check()
        self.assertEqual(len(self.events), 2)
        event = self.events[-1]
        req = await self.start_request(event)
        self.assertIn("拿捏", req.system_prompt)
        self.assertIn("放下", req.system_prompt)
        await self.finish(event, {"try_wording": "放下"})
        self.assertNotIn(wording_trial.KEY, self.plugin.store.data["heartbeat"])
        _, req = await self.ordinary_request()
        self.assertNotIn("拿捏", req.system_prompt)
        self.qq_send.assert_not_awaited()

    async def test_new_chosen_phrase_replaces_the_old_one_only_after_a_verified_read(self):
        await self.pick_wording()
        self.now += 300
        self.fetch.side_effect = [LISTING, pages.MODERN.replace("阴影画得很清楚。", "稳稳的🐟")]
        await self.plugin.check()
        event = self.events[-1]
        await self.start_request(event)
        await self.call_reader(event, "tieba_forum", forum="天文")
        post = await self.call_reader(event, "tieba_thread", thread="5678")
        await self.finish(event, {"try_wording": {"post": post["url"], "quote": "稳稳的🐟"}})
        state = self.plugin.store.data
        wording_trial.apply_choice(state, event, "放下", self.now)  # This event was offered the previous phrase.
        _, req = await self.ordinary_request()
        self.assertIn("稳稳的🐟", req.system_prompt)
        self.assertNotIn("拿捏", req.system_prompt)
        self.assertNotIn("wording", self.plugin.growth_world_actions())
        self.qq_send.assert_not_awaited()

    async def test_trial_follows_current_binding_opt_in_and_beijing_calendar(self):
        await self.pick_wording()
        direct, req = await self.ordinary_request()
        for config, key, value in ((self.dialogue.config, "personality_growth_v1", False),
                                   (self.config, "watch_key", "fwr_changed")):
            original = config[key]
            config[key] = value
            await self.plugin.heartbeat_admit(direct, req)
            self.assertNotIn("拿捏", req.system_prompt)
            config[key] = original
        direct.message_obj.self_id = "other-account"
        await self.plugin.heartbeat_admit(direct, req)
        self.assertNotIn("拿捏", req.system_prompt)
        direct.message_obj.self_id = "22"
        self.now += 36 * 3600 - 1  # One second before the end of the next Beijing day.
        await self.plugin.heartbeat_admit(direct, req)
        self.assertIn("拿捏", req.system_prompt)
        self.now += 1
        await self.plugin.heartbeat_admit(direct, req)
        self.assertNotIn("拿捏", req.system_prompt)
        self.qq_send.assert_not_awaited()

    async def test_noticed_public_wording_can_change_later_chat_across_days(self):
        self.dialogue.config["personality_growth_v1"] = True
        self.dialogue._growth = GrowthStore(self.directory / "growth.db", clock=lambda: self.now)
        self.dialogue.growth_lock = asyncio.Lock()
        self.registry["dafeiyu_natural_chat"].star_cls.actor_owner = lambda: "11"
        quotes = ["把弯月当成刚咬过的饼。", "这片云简直是一团没揉开的棉花。", "月光像一层撒歪的糖霜。"]
        await self.bind()
        for i, quote in enumerate(quotes):
            tid = str(8100 + i)
            self.fetch.side_effect = [LISTING.replace("1234", tid), pages.MODERN.replace("阴影画得很清楚。", quote)]
            await self.plugin.check()
            event = self.events[-1]
            req = await self.start_request(event)
            self.assertIn("heartbeat.noticed_wording", req.system_prompt)
            topics = await self.call_reader(event, "tieba_forum", forum="天文")
            post = await self.call_reader(event, "tieba_thread", thread=topics["threads"][0]["url"])
            await self.finish(event, {"noticed_wording": {"post": post["url"], "quote": quote}})
            await self.dialogue.sync_growth()
            if i < 2:
                self.assertIsNone(self.dialogue._growth.claim(GLOBAL))
                self.now += 86400
                self.plugin = self.load()
        habit = "和熟人开玩笑时喜欢拿眼前的小物件作个比方"
        async def assess(**request):
            packet = json.loads(request["prompt"])
            if "proposal" in packet:
                value = {"accepted": True, "reason": "借用打趣的办法，同时保留认真场合的分寸。"}
            else:
                self.assertCountEqual([r["details"]["excerpt"] for r in packet["experiences"]], quotes)
                value = dict(decision="update", kind="expression", target_id="", tendency=habit,
                             when="对方也在开玩笑", counterweight="遇到正经问题直接说清",
                             evidence_ids=packet["new_evidence_ids"], reason="几次读帖都留意到生活化的比法。")
            return SimpleNamespace(completion_text=json.dumps(value, ensure_ascii=False))
        provider = SimpleNamespace(text_chat=AsyncMock(side_effect=assess))
        self.context.get_using_provider_async = AsyncMock(return_value=provider)
        self.dialogue.metered_provider = lambda model, purpose: model
        self.assertEqual(await self.dialogue.review_growth(), 1)
        self.assertEqual(provider.text_chat.await_count, 2)
        self.dialogue._growth = GrowthStore(self.directory / "growth.db", clock=lambda: self.now)
        voice = default_character({"growth": await self.dialogue.growth_profile()})["growth"]["global"]
        self.assertEqual(voice["tendencies"][0]["tendency"], habit)
        self.assertTrue(all(q not in str(voice) for q in quotes))
        self.plugin.store.data["binding"] = None
        self.assertFalse((await self.dialogue.growth_profile())["global"]["tendencies"])
        self.qq_send.assert_not_awaited()

    async def test_only_selected_actual_passages_can_become_wording_evidence(self):
        self.dialogue.config["personality_growth_v1"] = True
        event = await self.wake()
        check = event.get_extra("fishworld_witnessed_wording")
        trial = event.get_extra("fishworld_witnessed_trial")
        quote = {"post": pages.POST, "quote": "阴影画得很清楚。"}
        await self.call_reader(event, "tieba_forum", forum="天文")
        self.assertIsNone(check(quote))
        self.assertIsNone(trial(quote))
        await self.call_reader(event, "tieba_thread", thread="1234")
        self.assertIsNone(check(dict(quote, quote="月面速写")))
        self.assertIsNone(check(dict(quote, post=pages.POST + "9")))
        self.assertIsNone(check(dict(quote, quote="我读到的另一句话")))
        for invalid in (dict(quote, quote="月面速写"), dict(quote, post=pages.POST + "9"),
                        dict(quote, quote="我读到的另一句话")):
            self.assertIsNone(trial(invalid))
        self.assertEqual(trial(dict(quote, quote="清楚")), ("1234", "清楚"))
        self.assertIsNone(check(dict(quote, quote="清楚")))
        self.assertEqual(check(quote), ("1234", quote["quote"]))
        self.dialogue.config["personality_growth_v1"] = False
        self.assertIsNone(check(quote))
        self.assertIsNone(trial(quote))
        await self.finish(event, {"noticed_wording": quote, "try_wording": quote})
        self.assertNotIn(wording_trial.KEY, self.plugin.store.data["heartbeat"])
        self.assertNotIn("wording", self.plugin.growth_world_actions())
        self.assertIsNone(check(quote))

    async def test_reading_without_noticing_a_phrase_never_collects_it(self):
        self.dialogue.config["personality_growth_v1"] = True
        event = await self.wake()
        await self.call_reader(event, "tieba_forum", forum="天文")
        await self.call_reader(event, "tieba_thread", thread="1234")
        await self.finish(event, {})
        self.assertNotIn(wording_trial.KEY, self.plugin.store.data["heartbeat"])
        self.assertNotIn("wording", self.plugin.growth_world_actions())

    async def test_public_post_contact_details_are_not_saved_as_speech(self):
        self.dialogue.config["personality_growth_v1"] = True
        quote = "来找我玩，QQ号1234567"
        self.fetch.side_effect = [LISTING, pages.MODERN.replace("阴影画得很清楚。", quote)]
        event = await self.wake()
        await self.call_reader(event, "tieba_forum", forum="天文")
        await self.call_reader(event, "tieba_thread", thread="1234")
        choice = {"post": pages.POST, "quote": quote}
        await self.finish(event, {"noticed_wording": choice, "try_wording": choice})
        self.assertNotIn(wording_trial.KEY, self.plugin.store.data["heartbeat"])
        self.assertNotIn("wording", self.plugin.growth_world_actions())
        self.assertNotIn(quote, self.plugin.path.read_text(encoding="utf-8"))

    async def test_real_read_optional_quiet_and_seen_after_restart(self):
        event = await self.wake()
        self.assertEqual(self.calls, [("world_now", {})])
        self.assertIn("tieba_forum", self.request.system_prompt)
        self.fetch.assert_not_awaited()
        early = await self.call_reader(event, "tieba_thread", thread="1234")
        self.assertFalse(early["ok"])
        topics = await self.call_reader(event, "tieba_forum", forum="天文")
        self.assertEqual(len(topics["threads"]), 2)
        session = event.get_extra(SESSION)
        self.assertEqual(session.share_text("这帖子给我看乐了"), "")
        attempted = await self.call_reader(event, "tieba_thread", thread=pages.POST + "?pn=3")
        self.assertFalse(attempted["ok"])
        results = await asyncio.gather(*(self.call_reader(event, "tieba_thread", thread=pages.POST) for _ in range(2)))
        post, = [result for result in results if result["ok"]]
        self.assertIn("环形山", post["body"])
        self.assertEqual(post["replies"], [{"floor": 2, "text": "阴影画得很清楚。"}])
        self.assertEqual(session.share_text("二楼也在看那片阴影"), "二楼也在看那片阴影\n" + pages.POST)
        self.assertEqual(session.share_text("三楼也在看那片阴影"), "")
        self.assertEqual(self.fetch.await_count, 2)
        await self.finish(event, {"reconsider_after_minutes": 5})
        self.qq_send.assert_not_awaited()
        journal, = (self.notes().directory / "activity").glob("*.md")
        self.assertIn(pages.POST, journal.read_text(encoding="utf-8"))
        self.plugin = self.load()
        self.now += 1800
        await self.plugin.check()
        second = self.events[-1]
        self.assertIsNot(event, second)
        await self.start_request(second)
        self.fetch.side_effect = [LISTING]
        topics = await self.call_reader(second, "tieba_forum", forum="天文")
        self.assertEqual([row["url"] for row in topics["threads"]], [pages.POST.replace("1234", "5678")])
        self.assertEqual(session.share_text("刚看了个帖子"), "")

    async def test_standalone_owner_reply_and_explicit_send_use_verified_source(self):
        event = await self.wake(standalone=True)
        await self.call_reader(event, "tieba_forum", forum="天文")
        await self.call_reader(event, "tieba_thread", thread=pages.POST)
        message = "爸你看，这帖里的月亮跟饼似的。"
        for target, draft, expected in ((event.unified_msg_origin, message, message + "\n" + pages.POST),
                ("other:FriendMessage:7", message, ""), (event.unified_msg_origin, "这帖 " + pages.POST + "9", "")):
            args = {"session": target, "messages": [{"type": "plain", "text": draft}]}
            await self.reader.check_heartbeat_share(event, SimpleNamespace(name="send_message_to_user"), args)
            self.assertEqual("".join(p["text"] for p in args["messages"]), expected)
        resp = LLMResponse(role="assistant", completion_text=json.dumps({"heartbeat": {}, "owner_reply": message}))
        await self.plugin.heartbeat_finished(event, None, resp)
        self.assertEqual(resp.completion_text, message + "\n" + pages.POST)
        self.assertTrue(event.get_extra("dafeiyu_world_share_final"))

    async def test_unified_reply_can_share_or_keep_same_read_quiet(self):
        event = await self.wake()
        await self.call_reader(event, "tieba_forum", forum="天文")
        await self.call_reader(event, "tieba_thread", thread=pages.POST)
        semantic, _, world = unified.app(self.directory / "semantic")
        for kind in ("quiet", "chat"):
            tick, _ = await unified.prepare(semantic, world, "自动", auto=True)
            tick.set_extra("fishworld_tieba_share_text", event.get_extra("fishworld_tieba_share_text"))
            msg = "爸，这帖里画的月亮还挺好看。"
            actual = await unified.final(semantic, tick, msg, {"share": kind, "topic": "月面速写"})
            self.assertEqual(actual, msg + "\n" + pages.POST if kind == "chat" else "")
        self.qq_send.assert_not_awaited()

    async def test_sleeping_and_busy_body_leave_phone_alone(self):
        await self.bind()
        self.activity = "睡觉"
        await self.plugin.check()
        self.assertFalse(self.events)
        self.now += 300
        self.activity, self.body = "休息", "很冷"
        await self.plugin.check()
        event, = self.events
        request = await self.start_request(event)
        self.assertIsNone(request.func_tool.get_tool("tieba_forum"))
        self.assertIsNotNone(self.tools.get_tool("tieba_forum"))
        self.assertFalse(json.loads(await self.reader.forum(event, "天文"))["ok"])
        self.fetch.assert_not_awaited()

    async def test_due_appointment_preempts_leisure(self):
        await self.bind()
        self.activity = "睡觉"
        await self.plugin.check()
        self.activity = "等饭"
        self.now += 300
        self.notes().add("P0", "12:07 去码头赴约")
        await self.plugin.check()
        event, = self.events
        req = await self.start_request(event)
        self.assertIn("赴约", req.prompt)
        self.assertIsNone(req.func_tool.get_tool("tieba_thread"))
        self.fetch.assert_not_awaited()

    async def test_unread_message_preempts_a_quiet_activity(self):
        self.speech = "小鱼#33（当面，今天 12:00）：\n> 我在等你"
        await self.wake()
        self.assertIn("我在等你", self.request.system_prompt)
        self.assertIsNone(self.request.func_tool.get_tool("tieba_thread"))
        self.fetch.assert_not_awaited()

    async def test_missing_persona_permission_keeps_global_tools_and_ordinary_qq_usable(self):
        self.tools.remove_tool("tieba_thread")
        event = await self.wake()
        self.assertNotIn("tieba_forum", self.request.system_prompt)
        self.assertIsNone(self.request.func_tool.get_tool("tieba_forum"))
        self.assertIsNotNone(self.tools.get_tool("tieba_forum"))
        self.assertFalse(json.loads(await self.reader.thread(event, "1234"))["ok"])
        self.fetch.assert_not_awaited()
        self.fetch.side_effect = [pages.MODERN]
        direct = await self.bind()
        self.assertEqual(json.loads(await self.reader.thread(direct, "1234"))["url"], pages.POST)

    async def test_failure_without_public_reply_and_unrelated_world_activity(self):
        body_only = '<h1 class="pb-title">月面速写</h1><div class="pb-content-wrap">我画了月亮。</div>'
        self.fetch.side_effect = [LISTING, TiebaError("页面要求验证。"), body_only]
        event = await self.wake()
        await self.call_reader(event, "tieba_forum", forum="天文")
        failure = await self.call_reader(event, "tieba_thread", thread="5678")
        self.assertFalse(failure["ok"])
        session = event.get_extra(SESSION)
        self.assertEqual(session.share_text("贴吧这帖真有趣"), "")
        post = await self.call_reader(event, "tieba_thread", thread="1234")
        self.assertTrue(post["body"])
        self.assertFalse(post["replies"])
        self.assertEqual(session.share_text("评论区都在笑"), "")
        self.assertEqual(session.share_text("爸爸，快开饭啦。"), "爸爸，快开饭啦。")
        self.assertEqual(session.share_text("爸，我在二楼等你。"), "爸，我在二楼等你。")
        self.assertEqual(session.share_text("刚看了这帖"), "刚看了这帖\n" + pages.POST)
        self.assertEqual(self.plugin.store.data["heartbeat"]["tieba_seen"], ["1234"])

    async def test_inflight_read_discarded_if_binding_replaced(self):
        event = await self.wake()
        await self.call_reader(event, "tieba_forum", forum="天文")
        async def switch_fish(kind, url):
            self.plugin = self.load()
            return pages.MODERN
        self.fetch.side_effect = switch_fish
        post = await self.call_reader(event, "tieba_thread", thread="1234")
        self.assertFalse(post["ok"])
        self.assertNotIn("tieba_seen", self.plugin.store.data["heartbeat"])
        self.assertIsNone(event.get_extra("fishworld_tieba_last_read"))

    async def test_new_native_board_invitation_during_read_takes_priority(self):
        event = await self.wake()
        await self.call_reader(event, "tieba_forum", forum="天文")
        async def invitation(kind, url):
            self.board_signal = "主人约你下五子棋（12:08 前答复：gomoku-yes 下、gomoku-no 不下）"
            update = await self.read_world("world_now", {})
            await self.plugin.heartbeat_receipt(event, self.overview, {}, update)
            return pages.MODERN
        self.fetch.side_effect = invitation
        result = await self.call_reader(event, "tieba_thread", thread=pages.POST)
        self.assertFalse(result["ok"])
        self.assertIsNone(event.get_extra("fishworld_tieba_last_read"))
        self.assertNotIn("tieba_seen", self.plugin.store.data["heartbeat"])

    async def test_unreadable_posts_do_not_become_evidence_in_qq(self):
        semantic, _, world = unified.app(self.directory / "semantic")
        event, _ = await unified.prepare(semantic, world, "这帖说了什么")
        tool = self.tools.get_tool("tieba_thread")
        for receipt in ({"ok": False, "error": "页面要求验证"}, {"ok": True, "title": "标题", "replies": []}):
            await semantic.collect_tool_evidence(event, tool, {"thread": "1234"}, json.dumps(receipt))
        def evidence():
            return claim_sources({}, event.get_extra("dafeiyu_dialogue_tool_evidence", []))
        self.assertNotIn("tool:tieba_thread", evidence())
        self.fetch.side_effect = [pages.MODERN]
        result = await self.reader.thread(event, "1234")
        await semantic.collect_tool_evidence(event, tool, {"thread": "1234"}, result)
        self.assertIn("tool:tieba_thread", evidence())


if __name__ == "__main__":
    unittest.main(argv=[__file__])
