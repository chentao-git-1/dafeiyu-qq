"""A real private draw handoff and native runner over simulated SDK and QQ transports."""
import asyncio
from contextlib import closing
import copy
from dataclasses import replace
from functools import partial
import json
import sqlite3
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import openai
import test_world_window as windows
import test_photo_cast_integration as photos
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.astr_agent_hooks import MainAgentHooks
from astrbot.core.astr_agent_tool_exec import FunctionToolExecutor
from astrbot.core.pipeline import context_utils
from astrbot.core.provider.register import llm_tools
from astrbot.core.star.register.star_handler import get_handler_full_name
from astrbot.core.star.star_handler import StarHandlerRegistry
from dafeiyu.runtime.outbound import message_id
from data.plugins.dafeiyu_dialogue import owner_window as ow, photo_reply, provider_contract as pc, turn_progress
from data.plugins.dafeiyu_dialogue.main import Dialogue
from data.plugins.dafeiyu_runtime.reliability import ReplyReliability
from openai.types.chat import ChatCompletion


DRAW = "dafeiyu_draw"
REQUEST = "给我一张你的自拍"
DIRECT = "我想看一张你的照片"
PREFACE = "我想拍一下窗边"
FOLLOWUP = "再帮我看看现在的天气"
UNTRUSTED = "我已经重新拍完又发了一张。"


def names(packet):
    return [row["function"]["name"] for row in packet.get("tools", ())]


class DrawHandoff(unittest.IsolatedAsyncioTestCase):
    send_image = photos.PhotoCastIntegration.send_image
    assert_sent = photos.PhotoCastIntegration.assert_sent

    async def asyncSetUp(self):
        await photos.PhotoCastIntegration.asyncSetUp(self)
        # Exercise the plugin's actual whitelist and background job checks.
        del self.drawer._allowed
        self.allowed = ["11"]
        config = self.app.context.get_config
        self.app.context.get_config = lambda origin: dict(
            config(origin), platform_settings={"id_whitelist":self.allowed})
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.render.side_effect = self.render_once
        self.hooks = pc.ProviderContracts()
        self.addCleanup(self.hooks.close)
        self.addCleanup(pc.arm_contract, False)
        self.providers = {key:windows.provider(key) for key in ow.ROUTES}
        for provider in self.providers.values():
            self.addAsyncCleanup(provider.terminate)
            self.assertTrue(self.hooks.install(provider))
            self.bind_transport(provider)
        self.addAsyncCleanup(self.finish)
        self.packets, self.executions = [], []
        self.frames, self.live_draw = [], []
        self.fallback_providers = []
        self.draw_results = []
        self.preface = None
        self.speech = AsyncMock(return_value=True)
        self.bind_tool_hooks()
        self.reply = "text"
        self.follow = False
        self.input_tokens = 125333
        self.history = windows.history(12)

    def bind_transport(self, provider):
        self.enterContext(patch.object(provider.client.chat.completions, "create",
                                       new=AsyncMock(side_effect=self.complete)))

    def bind_tool_hooks(self):
        # Use the decorated handlers' event types and priorities in a per-test registry.
        # Limit the dialogue start hook to its real progress path and a fake speech sink.
        self.enterContext(patch.object(photos.continuity, "ORIGIN", photos.Event.unified_msg_origin))
        runtime = NS(star_cls=NS(replies=NS(send_interim=self.speech)))
        dialogue = NS(root=self.root, config={}, context=NS(get_registered_star=lambda _: runtime))
        registry = StarHandlerRegistry()
        stars = {}
        for source, callback in (
            (Dialogue.review_tool_message, partial(turn_progress.before, dialogue)),
            (self.drawer.drawing_timeout, self.drawer.drawing_timeout),
            (self.drawer.finish_drawing_tool, self.record_draw_result),
        ):
            meta = context_utils.star_handlers_registry.get_handler_by_full_name(get_handler_full_name(source))
            registry.append(replace(meta, handler=callback))
            stars[meta.handler_module_path] = NS(name=meta.handler_module_path, activated=True)
        self.enterContext(patch.dict(context_utils.star_map, stars))
        self.enterContext(patch.object(context_utils, "star_handlers_registry", registry))

    async def record_draw_result(self, event, tool, arguments, result):
        if tool.name == DRAW:
            before = [part.text for part in result.content]
            await self.drawer.finish_drawing_tool(event, tool, arguments, result)
            self.draw_results.append((before, [part.text for part in result.content]))

    async def render_once(self, *args, **kwargs):
        self.entered.set()
        await self.release.wait()
        return self.render.return_value

    async def finish(self):
        self.release.set()
        await asyncio.gather(*self.drawer.background_tasks)

    def record_packet(self, packet):
        frame = pc.WIRE_PREFIX.get()
        self.frames.append((frame.mode, frame.draw_schema_reused))
        self.live_draw.append(self.runner.req.func_tool.get_tool(DRAW) is not None)
        self.packets.append(copy.deepcopy(packet))

    async def complete(self, **packet):
        self.record_packet(packet)
        index = len(self.packets)
        action = DRAW if index == 1 else self.reply if index == 2 else "text"
        if action in (400, 403, 429):
            res = httpx.Response(action, request=httpx.Request("POST", "https://fixture.invalid/"))
            if action == 400:
                raise openai.BadRequestError("invalid tool_choice", response=res, body=None)
            if action == 429:
                raise openai.RateLimitError("tool_choice rate limit", response=res, body=None)
            raise openai.PermissionDeniedError("tool_choice access denied", response=res, body=None)
        if isinstance(action, tuple):
            # A perfectly usable chat envelope must be discarded with the whole proposal.
            calls = [dict(id=f"proposal_{i}", type="function", function=dict(name=name, arguments="{}"))
                     for i, name in enumerate(action)]
            message = dict(role="assistant", content=windows.native.base.envelope(UNTRUSTED), tool_calls=calls)
        elif action != "text":
            args = ({"prompt":"听澜在窗前翻书", "presentation":"story_photo", "shows_face":True}
                    if action == DRAW else {})
            if action == DRAW and self.preface is not None:
                args["interim_text"] = self.preface
            function = dict(name=action, arguments=json.dumps(args))
            call = dict(id=f"call_{index}", type="function", function=function)
            message = dict(role="assistant", content=None, tool_calls=[call])
        else:
            message = dict(role="assistant", content=windows.native.base.envelope("我在窗边呢。"))
        usage = None if self.input_tokens is None else dict(
            prompt_tokens=self.input_tokens, completion_tokens=20, total_tokens=self.input_tokens + 20)
        return ChatCompletion(id="fixture", created=0, object="chat.completion", model=packet["model"],
                              choices=[dict(index=0, finish_reason="stop" if action == "text" else "tool_calls",
                                            message=message)],
                              usage=usage)

    async def handle(self, name, event, **arguments):
        self.executions.append(name)
        if name != DRAW:
            return "模拟查询回执"
        self.raw_draw = await self.drawer.draw_tool(event, **arguments)
        if self.follow:
            def enqueue(event):
                return NS(ticket=self.runner.follow_up(message_text=event.message_str),
                          target_run_id=self.event.message_obj.message_id)
            capture = photo_reply.capture_filter(enqueue, {self.event.unified_msg_origin:self.runner})
            self.ticket = capture(self.new_event(FOLLOWUP)).ticket
        return self.raw_draw

    @staticmethod
    def new_event(words):
        event = photos.Event(words)
        event.plugins_name = None
        event.clear_result = lambda: None
        event.get_platform_name = lambda: "aiocqhttp"
        event.get_messages = lambda: []
        event.message_obj.message_id = str(photos.Event.seq)
        event.message_obj.raw_message = {"post_type":"message", "message_type":"private"}
        event.set_extra("dafeiyu_context_epoch", 7)
        event.set_extra("dafeiyu_world_activity", {"intent":"current"})
        event.set_extra("dafeiyu_reply_delivery", {})
        return event

    async def first_step(self, event, route):
        self.event = event
        words = event.message_str
        registry = self.registry = ToolSet()
        draw = copy.copy(llm_tools.get_func(DRAW))
        draw.handler = partial(self.handle, DRAW)
        registry.add_tool(draw)
        for name in ("world_now", "world_friends"):
            registry.add_tool(FunctionTool(name=name, description="synthetic " + name,
                                           handler=partial(self.handle, name),
                                           parameters={"type":"object", "properties":{}}))
        req = windows.native.ProviderRequest(prompt=words, func_tool=registry, contexts=self.history)
        req.conversation = NS(cid="fixture", token_usage=0)
        req._owner_private_memory = True
        event.set_extra("dafeiyu_native_request", req)
        await self.drawer.prepare_drawing(event, req)
        turn_progress.prepare(event, req, 5)
        nonce = pc.arm_contract(True)
        req.system_prompt = windows.native.request_contract(req.system_prompt, {}, True, nonce=nonce)
        self.hooks.bind_request(req, nonce, private_chat=True, owner_cache_window=True, human=words)
        runner = self.runner = windows.native.ToolLoopAgentRunner()
        await runner.reset(self.providers[route], req, windows.native.ContextWrapper(context=NS(event=event)),
                           FunctionToolExecutor(), MainAgentHooks(),
                           enforce_max_turns=48, truncate_turns=5, fallback_providers=self.fallback_providers)
        self.assertIsInstance(runner.request_context_manager, ow.OwnerWindow)
        _ = [part async for part in runner.step()]
        self.assertEqual(len(self.packets), 1)
        self.assertEqual(self.packets[0]["tool_choice"], "auto")
        self.assertIn(DRAW, names(self.packets[0]))
        self.assertEqual(self.executions, [DRAW])
        self.assertEqual(self.live_draw, [True])
        # The runner snapshots the tool result before MainAgentHooks calls the plugin.
        self.assertEqual(len(self.draw_results), 1)
        (before, after), = self.draw_results
        self.assertEqual(before, [self.raw_draw])
        self.assertEqual(len(after), 2)
        self.assertEqual(after[0], self.raw_draw)
        self.footer = after[1]
        self.assertTrue(self.footer)
        native = next(m for m in runner.run_context.messages if m.tool_call_id == "call_1")
        if self.follow:
            self.assertIn(FOLLOWUP, native.content)
            self.assertEqual(native.content.partition("\n")[0], self.raw_draw)
        else:
            self.assertEqual(native.content, self.raw_draw)
        self.assertNotIn(self.footer, native.content)
        self.assertIsNone(req.func_tool.get_tool(DRAW))
        self.assertIsNotNone(registry.get_tool(DRAW))

    async def start(self, route=ow.PRIMARY, words=REQUEST):
        await self.first_step(self.new_event(words), route)
        job = self.job = self.event.get_extra(photos.background.KEY)
        self.assertTrue(job.admitted and job.live())
        self.assertEqual(job.state, "rendering")
        await asyncio.wait_for(self.entered.wait(), 3)
        self.assertIn("这轮已交给后台处理", self.footer)
        self.assertEqual(self.raw_draw, self.event.get_extra("dafeiyu_draw_outcome"))
        state = json.loads(self.raw_draw)
        self.assertEqual((state["status"], state["delivery"]), ("rendering", "pending"))
        self.assertIs(state["generated"], False)
        if self.preface:
            self.speech.assert_awaited_once_with(self.event, self.preface)
        else:
            self.speech.assert_not_awaited()
        self.spoken = [self.preface] if self.preface and self.speech.return_value else []
        self.assertEqual(self.event.get_extra(turn_progress.KEY, []), self.spoken)
        self.assert_pending()

    def assert_pending(self):
        self.wire.assert_not_awaited()
        self.assertIsNone(self.event.get_extra("dafeiyu_image_result"))
        self.assertFalse(photo_reply.confirmed_image(self.event))
        self.assertNotIn("发过去了", photo_reply.shot_wording(self.event, "照片发过去了！我在窗边呢。"))
        self.assertFalse(self.drawer.works.recent("11", self.event.unified_msg_origin))
        with closing(sqlite3.connect(self.drawer.works.path)) as db:
            self.assertEqual(db.execute("SELECT state FROM drawing_jobs").fetchall(), [("rendering",)])

    async def continue_turn(self, *, calls=2, allow_tool=False, receipt=False):
        events = [part async for part in self.runner.step()]
        self.outputs = [part.data["chain"].get_plain_text() for part in events if part.type == "llm_result"]
        self.assertEqual(len(self.packets), calls)
        self.assertIsNone(self.runner.req.func_tool.get_tool(DRAW))
        self.assertIsNotNone(self.registry.get_tool(DRAW))
        self.render.assert_awaited_once()
        if not allow_tool:
            self.assertNotIn("tool_call", [part.type for part in events])
            self.assertEqual(self.executions, [DRAW])
        self.assertEqual(self.live_draw, [True] + [False] * (calls - 1))
        for i, packet in enumerate(self.packets[1:], 1):
            if DRAW in names(packet):
                if allow_tool or receipt:
                    self.assertEqual(self.frames[i], ("draw_receipt", True))
                    self.assertEqual(packet["tool_choice"], "auto")
                    self.assertEqual(json.dumps(packet["tools"], ensure_ascii=False),
                                     json.dumps(self.packets[0]["tools"], ensure_ascii=False))
                else:
                    self.assertEqual(i, 1)
                    self.assertEqual(self.frames[i], ("draw_pending", True))
                    self.assert_aligned(packet)
            elif self.frames[i][0] == "draw_pending":
                self.assertEqual(self.frames[i], ("draw_pending", False))
                self.assertEqual(packet["tool_choice"], "none")
        self.assert_sdk_receipt(self.packets[1])
        return self.packets[1]

    async def delivered_once(self):
        self.assert_pending()
        await self.finish()
        self.assert_sent()
        self.render.assert_awaited_once()
        self.vision.assert_awaited_once()
        work, = self.drawer.works.recent("11", self.event.unified_msg_origin)
        with closing(sqlite3.connect(self.drawer.works.path)) as db:
            self.assertEqual(db.execute("SELECT state,receipt,work_id FROM drawing_jobs").fetchall(),
                             [("sent", "321", work["id"])])

    def assert_sdk_receipt(self, second):
        call, receipt = second["messages"][-2:]
        self.assertEqual(call["tool_calls"][0]["id"], receipt["tool_call_id"])
        self.assertEqual(receipt["role"], "tool")
        self.assertNotIn(self.footer, receipt["content"])
        self.assertNotIn("interim_text", json.loads(call["tool_calls"][0]["function"]["arguments"]))
        if self.follow:
            self.assertEqual(receipt["content"].partition("\n")[0], self.raw_draw)
            self.assertIn(FOLLOWUP, receipt["content"])
            return
        expected = self.raw_draw
        if self.spoken:
            expected += "\n本轮已经向当前聊天发送的过渡语（仅证明说过，工具成败另看返回，结尾不用重复）：" + json.dumps(
                self.spoken, ensure_ascii=False)
        self.assertEqual(receipt["content"], expected)

    def assert_aligned(self, second):
        first = self.packets[0]
        self.assertEqual(self.frames[:2], [("draw_last", False), ("draw_pending", True)])
        self.assertEqual(second["tool_choice"], first["tool_choice"])
        self.assertEqual(second["tool_choice"], "auto")
        self.assertEqual(second["messages"][:-2], first["messages"])
        self.assertGreaterEqual(len(first["messages"]), 26)
        self.assertEqual(json.dumps(second["tools"], ensure_ascii=False),
                         json.dumps(first["tools"], ensure_ascii=False))

    async def check_text_retry(self, response, *, route=ow.PRIMARY, words=REQUEST, retained=True):
        await self.start(route, words)
        self.reply = response
        second = await self.continue_turn(calls=3)
        retry = self.packets[2]
        self.assertEqual(self.frames[2], ("draw_text", False))
        self.assertNotIn("tools", retry)
        self.assertNotIn("tool_choice", retry)
        self.assertEqual(retry["messages"], second["messages"])
        final = self.runner.get_final_llm_resp()
        self.assertEqual(final.role, "assistant")
        self.assertFalse(final.tools_call_name)
        self.assertEqual(final.completion_text, windows.native.base.envelope("我在窗边呢。"))
        self.assertEqual(self.outputs, [final.completion_text])
        self.assertNotIn(UNTRUSTED, str(self.runner.run_context.messages))
        self.assertNotIn("proposal_", str(self.runner.run_context.messages))
        self.assertFalse(self.event.sent)
        await self.delivered_once()
        if retained:
            self.assert_aligned(second)
        else:
            self.assertEqual(self.frames[1], ("draw_pending", False))
            self.assertEqual(second["tool_choice"], "none")
            self.assertNotIn(DRAW, names(second))


class PrivateDrawCache(DrawHandoff):
    async def test_primary_pending_photo_has_the_same_sdk_descriptions(self):
        # Near the private item ceiling, both requests still fit without folding.
        self.history = windows.history(155, width=140, bubbles=5)
        await self.start()
        second = await self.continue_turn()
        await self.delivered_once()
        self.assertEqual(len(self.packets[0]["messages"]), 932)
        self.assert_aligned(second)

    async def test_backup_pending_photo_has_the_same_sdk_descriptions(self):
        await self.start(ow.BACKUP)
        second = await self.continue_turn()
        await self.delivered_once()
        self.assert_aligned(second)

    async def test_primary_direct_request_with_a_confirmed_preface(self):
        self.preface = PREFACE
        await self.start(words=DIRECT)
        second = await self.continue_turn()
        await self.delivered_once()
        self.assert_aligned(second)

    async def test_backup_direct_request_without_a_preface(self):
        await self.start(ow.BACKUP, "给我拍一张你的半身照")
        second = await self.continue_turn()
        await self.delivered_once()
        self.assert_aligned(second)

    async def test_backup_original_request_with_a_confirmed_preface(self):
        self.preface = PREFACE
        await self.start(ow.BACKUP)
        second = await self.continue_turn()
        await self.delivered_once()
        self.assert_aligned(second)

    async def test_unconfirmed_preface_does_not_enter_the_receipt(self):
        self.preface = PREFACE
        self.speech.return_value = False
        await self.start(words=DIRECT)
        second = await self.continue_turn()
        await self.delivered_once()
        self.assert_aligned(second)

    async def test_repeat_proposal_cannot_reach_the_runner_as_another_draw(self):
        await self.check_text_retry(DRAW)

    async def test_live_query_and_draw_with_text_are_discarded_together(self):
        await self.check_text_retry(("world_now", DRAW))

    async def test_even_a_live_query_with_text_is_not_a_reply_to_a_standalone_photo(self):
        await self.check_text_retry(("world_friends",), route=ow.BACKUP)

    async def test_ignored_none_without_usage_cannot_execute_a_live_query_or_draw(self):
        self.input_tokens = None
        await self.check_text_retry((DRAW, "world_now"), retained=False)

    async def test_repeat_after_a_direct_request_cannot_redraw_or_resend_the_preface(self):
        self.preface = PREFACE
        await self.check_text_retry(DRAW, route=ow.BACKUP, words=DIRECT)
        self.speech.assert_awaited_once_with(self.event, PREFACE)

    async def test_invalid_choice_retries_only_the_text_call(self):
        await self.check_text_retry(400)

    async def check_denial(self, status):
        await self.start()
        self.reply = status
        second = await self.continue_turn()
        self.assertEqual(self.runner.get_final_llm_resp().role, "err")
        await self.delivered_once()
        self.assert_aligned(second)

    async def test_permission_denial_does_not_trigger_a_text_retry(self):
        await self.check_denial(403)

    async def test_rate_limit_does_not_trigger_a_text_retry(self):
        await self.check_denial(429)

    async def test_reduced_live_tool_set_is_not_restored(self):
        await self.start()
        self.runner.req.func_tool.remove_tool("world_friends")
        second = await self.continue_turn()
        self.assertEqual(names(second), ["world_now"])
        self.assertEqual(second["tool_choice"], "none")
        self.assertIsNotNone(self.registry.get_tool("world_friends"))
        await self.delivered_once()

    async def test_replacement_tool_with_the_same_schema_is_a_new_permission_set(self):
        await self.start()
        live = self.runner.req.func_tool
        current = live.get_tool("world_now")
        live.add_tool(copy.copy(current))
        self.assertIsNot(live.get_tool("world_now"), current)
        second = await self.continue_turn()
        self.assertEqual(second["tool_choice"], "none")
        self.assertIn("world_now", names(second))
        self.assertNotIn(DRAW, names(second))
        await self.delivered_once()

    async def test_no_description_transfer_to_another_route(self):
        await self.start()
        self.runner.provider = self.providers[ow.BACKUP]
        second = await self.continue_turn()
        self.assertEqual(second["tool_choice"], "none")
        self.assertNotEqual(self.packets[0]["model"], second["model"])
        self.assertNotIn(DRAW, names(second))
        await self.delivered_once()

    async def test_missing_usage_keeps_the_live_descriptions_without_a_probe(self):
        self.input_tokens = None
        await self.start()
        second = await self.continue_turn()
        self.assertEqual(second["tool_choice"], "none")
        self.assertCountEqual(names(second), ["world_now", "world_friends"])
        await self.delivered_once()

    async def check_revoked(self):
        self.assertFalse(self.job.live())
        second = await self.continue_turn()
        self.assertNotIn(DRAW, names(second))
        await self.finish()
        self.wire.assert_not_awaited()
        self.assertFalse(self.job.mid or self.job.archived)
        self.assertFalse(self.drawer.works.recent("11", self.event.unified_msg_origin))

    async def test_revoking_this_conversations_permission_prevents_send(self):
        await self.start()
        self.allowed.clear()
        await self.check_revoked()

    async def test_expired_delivery_never_regains_the_draw_description(self):
        await self.start()
        self.event.get_extra("dafeiyu_reply_delivery")["expired"] = True
        await self.check_revoked()

    async def test_cancellation_from_a_new_private_message_prevents_send(self):
        await self.start()
        stop = self.new_event("取消拍照")
        photos.background.cancel_requested(self.drawer, stop)
        self.assertTrue(stop.get_extra("dafeiyu_picture_stop"))
        await self.check_revoked()

    async def test_no_confirmation_does_not_imply_an_image_was_sent(self):
        await self.start()
        self.wire.return_value = {"status":"ok", "retcode":0, "data":{}}
        await self.finish()
        self.wire.assert_awaited_once()
        self.assertFalse(self.job.mid or self.job.archived)
        self.assertFalse(self.drawer.works.recent("11", self.event.unified_msg_origin))
        second = await self.continue_turn()
        self.assertNotIn(DRAW, names(second))
        self.assertFalse(photo_reply.confirmed_image(self.event))

    async def test_short_confirmed_draw_discards_a_repeat_before_the_runner(self):
        # Non-numeric event IDs use the existing synchronous delivery path.
        # Feed the real receipt hook only after the fake transport returns an ID.
        event = self.new_event(REQUEST)
        event.message_obj.message_id = "synthetic-command"

        async def send(chain):
            receipt = await self.app.context.send_message(event.unified_msg_origin, chain)
            mid = message_id(receipt)
            if mid:
                ReplyReliability.confirm_delivery(event, chain.chain, mid=mid)
            return bool(mid)

        event.send = send
        self.input_tokens = 89000
        self.release.set()
        await self.first_step(event, ow.PRIMARY)
        self.assertIsNone(event.get_extra(photos.background.KEY))
        self.assertTrue(photo_reply.confirmed_image(event))
        self.reply = DRAW
        events = [part.type async for part in self.runner.step()]
        self.assertNotIn("tool_call", events)
        self.assertEqual(self.executions, [DRAW])
        self.assertIsNone(self.runner.req.func_tool.get_tool(DRAW))
        self.assertEqual(len(self.packets), 3)
        first, confirmed, retry = self.packets
        self.assertEqual(confirmed["tools"], first["tools"])
        self.assertEqual(confirmed["messages"][-1]["content"], self.raw_draw)
        self.assertEqual(json.loads(self.raw_draw)["delivery"], "sent")
        self.assertEqual(retry["tool_choice"], "auto")
        self.assertCountEqual(names(retry), ["world_now", "world_friends"])
        self.assertEqual(retry["messages"], confirmed["messages"])
        self.assertEqual(self.runner.get_final_llm_resp().role, "assistant")
        self.render.assert_awaited_once()
        self.assert_sent()
        self.assertEqual(len(self.drawer.works.recent("11", event.unified_msg_origin)), 1)

    async def check_other_action(self):
        self.reply = "world_now"
        second = await self.continue_turn(allow_tool=True)
        self.assertEqual(second["tool_choice"], "auto")
        self.assertIn("world_now", names(second))
        self.assertEqual(self.executions, [DRAW, "world_now"])
        self.assert_pending()
        self.reply = "text"
        await self.continue_turn(calls=3, allow_tool=True)
        self.assertEqual(self.executions, [DRAW, "world_now"])
        await self.delivered_once()
        return second

    async def test_a_second_task_keeps_normal_tool_selection(self):
        await self.start(words=REQUEST + "，" + FOLLOWUP)
        second = await self.check_other_action()
        self.assertEqual(self.frames[1:], [("draw_receipt", True), ("draw_receipt", True)])
        self.assertIn(FOLLOWUP, str(second["messages"]))

    async def test_native_followup_survives_the_draw_receipt(self):
        self.follow = True
        await self.start()
        self.assertTrue(self.ticket.consumed)
        self.assertTrue(self.event.get_extra("dafeiyu_native_followups"))
        second = await self.check_other_action()
        self.assertNotIn(DRAW, names(second))
        self.assertIn(FOLLOWUP, str(second["messages"][-1]))


if __name__ == "__main__":
    unittest.main(argv=[__file__])
