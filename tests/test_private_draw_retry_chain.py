"""Adversarial SDK replies across a native private-photo inference and its retries."""
from functools import partial
import unittest
from unittest.mock import patch

import test_private_draw_cache_contract as base
from dafeiyu.runtime.provider_health import Routes


WRITE = "synthetic_set_status"


class PrivateDrawRetryChain(base.DrawHandoff):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.enterContext(patch.object(base.pc, "routes", Routes()))
        prepare = self.drawer.prepare_drawing

        async def with_write(event, req):
            # A real, callable entry in the live ToolSet, with only a recording sink.
            req.func_tool.add_tool(base.FunctionTool(
                name=WRITE, description="synthetic write", handler=partial(self.handle, WRITE),
                parameters={"type":"object", "properties":{}}))
            await prepare(event, req)

        self.enterContext(patch.object(self.drawer, "prepare_drawing", with_write))

    async def complete(self, **packet):
        index = len(self.packets)
        if not index:
            reply = await super().complete(**packet)
            self.template = reply.choices[0].message.tool_calls[0].model_copy(deep=True)
            return reply
        # Any unexpected further request attempts a live query, never a harmless success.
        action = self.script[index - 1] if index <= len(self.script) else "world_now"
        self.reply = action if isinstance(action, int) else "text"
        reply = await super().complete(**packet)
        if action == "timeout":
            raise TimeoutError("synthetic")
        if action == "text":
            return reply
        choice = reply.choices[0]
        choice.message.content = None
        if action == "empty":
            return reply
        if isinstance(action, tuple):
            choice.message.content = base.windows.native.base.envelope(base.UNTRUSTED)
            # A text-only parser may discard calls even when the SDK kept them.
            choice.finish_reason = "stop" if index == 2 else "tool_calls"
        else:
            action = (action,)
            choice.finish_reason = "tool_calls"
        choice.message.tool_calls = []
        for i, name in enumerate(action):
            call = self.template.model_copy(deep=True)
            call.id = f"proposal_{index}_{i}"
            if name != base.DRAW:
                call.function.name, call.function.arguments = name, "{}"
            choice.message.tool_calls.append(call)
        return reply

    async def check_chain(self, *script, route=base.ow.PRIMARY, paired=False, retained=True):
        self.script = script
        if not retained:
            self.input_tokens = None
        other = base.ow.BACKUP if route == base.ow.PRIMARY else base.ow.PRIMARY
        if paired:
            self.fallback_providers = [self.providers[other]]
        await self.start(route)
        self.assertEqual(self.runner.fallback_providers, self.fallback_providers)
        live = self.runner.req.func_tool
        handlers = [live.get_tool(name) for name in ("world_now", WRITE)]
        self.assertTrue(all(handlers))
        events = [part async for part in self.runner.step()]
        final = self.runner.get_final_llm_resp()
        self.assertEqual(self.executions, [base.DRAW])
        self.assertNotIn("tool_call", [part.type for part in events])
        self.assertFalse(final.tools_call_name or final.tools_call_args or final.tools_call_ids)
        for choice in getattr(final.raw_completion, "choices", ()):
            self.assertFalse(choice.message.tool_calls)
        for output in (events, final, final.raw_completion, self.runner.run_context.messages,
                       self.packets[2:], self.speech.await_args_list, self.event.sent):
            self.assertNotIn(base.UNTRUSTED, str(output))
            self.assertNotIn("proposal_", str(output))
        self.assertEqual(len(self.packets), 1 + len(script))
        self.assertLessEqual(len(self.packets), 3)
        self.assertIsNone(self.runner.req.func_tool.get_tool(base.DRAW))
        self.assertIsNotNone(self.registry.get_tool(base.DRAW))
        for tool in handlers:
            self.assertIs(self.runner.req.func_tool.get_tool(tool.name), tool)
        self.assertEqual(self.live_draw, [True] + [False] * len(script))
        self.assertFalse(self.event.sent)
        self.assertEqual(self.speech.await_count, int(bool(self.preface)))
        self.assertEqual(final.role, "assistant" if script[-1] == "text" else "err")
        if script[-1] == "text":
            self.assertEqual(final.completion_text, base.windows.native.base.envelope("我在窗边呢。"))
        await self.delivered_once()
        second = self.packets[1]
        self.assert_sdk_receipt(second)
        self.assertEqual({p["model"] for p in self.packets}, {self.providers[route].provider_config["model"]})
        if len(script) == 2:
            retry = self.packets[2]
            self.assertEqual(self.frames[2], ("draw_text", False))
            for part in (retry, retry.get("extra_body") or {}):
                self.assertNotIn("tools", part)
                self.assertNotIn("tool_choice", part)
            self.assertEqual(retry["messages"], second["messages"])
        if retained:
            self.assert_aligned(second)
        else:
            self.assertEqual(self.frames[1], ("draw_pending", False))
            self.assertEqual(second["tool_choice"], "none")
            self.assertNotIn(base.DRAW, base.names(second))

    async def test_primary_empty_output_cannot_reopen_query_tools(self):
        await self.check_chain("empty", "world_now")

    async def test_backup_empty_output_cannot_reopen_query_tools(self):
        await self.check_chain("empty", WRITE, route=base.ow.BACKUP)

    async def test_second_pure_draw_cannot_trigger_an_empty_output_retry(self):
        await self.check_chain(base.DRAW, base.DRAW)

    async def test_backup_second_pure_write_cannot_run(self):
        await self.check_chain("world_now", WRITE, route=base.ow.BACKUP)

    async def test_raw_mixed_proposal_with_apparently_valid_text_is_discarded(self):
        self.preface = base.PREFACE
        await self.check_chain((base.DRAW, WRITE), (WRITE, "world_now", base.DRAW), paired=True)

    async def test_ignored_none_and_ignored_text_only_are_both_blocked(self):
        await self.check_chain((WRITE, "world_now"), (base.DRAW,), route=base.ow.BACKUP,
                               paired=True, retained=False)

    async def test_ignored_none_recovers_only_the_clean_text(self):
        await self.check_chain((WRITE, base.DRAW), "text", paired=True, retained=False)

    async def test_rejected_choice_then_mixed_write_exhausts_the_only_retry(self):
        await self.check_chain(400, (WRITE,), route=base.ow.BACKUP, paired=True)

    async def test_fallback_adapter_cannot_reenter_after_permission_denial(self):
        await self.check_chain(403, paired=True)

    async def test_reverse_pair_cannot_reenter_after_rate_limit(self):
        await self.check_chain(429, route=base.ow.BACKUP, paired=True)

    async def test_fallback_adapter_cannot_reenter_after_timeout(self):
        await self.check_chain("timeout", paired=True)

    async def test_reverse_pair_cannot_reenter_after_empty_text_retry(self):
        await self.check_chain(WRITE, "empty", paired=True, route=base.ow.BACKUP)

    async def test_text_retry_timeout_does_not_block_a_new_request_on_the_same_runner(self):
        await self.check_chain((base.DRAW, "world_now"), "timeout", paired=True)
        self.assertIsNone(base.pc.DRAW_INFERENCE.get())
        self.script += ("world_now", "text")
        native = base.windows.native
        event = self.new_event(base.FOLLOWUP)
        req = native.ProviderRequest(prompt=base.FOLLOWUP, func_tool=self.runner.req.func_tool,
                                     contexts=base.windows.history(12))
        req.conversation = base.NS(cid="fixture", token_usage=0)
        req._owner_private_memory = True
        event.set_extra("dafeiyu_native_request", req)
        base.turn_progress.prepare(event, req, 5)
        nonce = base.pc.arm_contract(True)
        req.system_prompt = native.request_contract(req.system_prompt, {}, True, nonce=nonce)
        self.hooks.bind_request(req, nonce, private_chat=True, owner_cache_window=True, human=base.FOLLOWUP)
        await self.runner.reset(self.providers[base.ow.BACKUP], req, native.ContextWrapper(context=base.NS(event=event)),
                                base.FunctionToolExecutor(), base.MainAgentHooks(), enforce_max_turns=48,
                                truncate_turns=5)
        events = [part.type async for part in self.runner.step()]
        self.assertIn("tool_call", events)
        self.assertEqual(self.executions, [base.DRAW, "world_now"])
        self.assertEqual(self.packets[3]["tool_choice"], "auto")
        self.assertIn(base.FOLLOWUP, str(self.packets[3]["messages"]))
        self.assertNotIn(base.DRAW, base.names(self.packets[3]))
        _ = [part async for part in self.runner.step()]
        self.assertEqual(len(self.packets), 5)
        self.assertEqual(self.runner.get_final_llm_resp().role, "assistant")
        self.assertEqual(self.executions, [base.DRAW, "world_now"])
        self.render.assert_awaited_once()
        self.assert_sent()


if __name__ == "__main__":
    unittest.main(argv=[__file__])
