"""A photo reply is sealed for a single native inference, never for another turn."""
import asyncio
import copy
import unittest
from types import SimpleNamespace

import test_private_draw_cache_contract as base
from data.plugins.dafeiyu_dialogue import provider_contract as pc


def runner(request):
    return SimpleNamespace(req=request, _iter_llm_responses=lambda: None)


class DrawInferenceLifetime(unittest.IsolatedAsyncioTestCase):
    async def test_retry_observes_the_same_seal_even_after_a_yield(self):
        request = object()
        seen = []

        async def responses():
            state = pc.DRAW_INFERENCE.get()
            self.assertIs(state["request"], request)
            self.assertIs(state["sealed"], False)
            state["sealed"] = True
            seen.append(state)
            yield "partial"
            self.assertIs(pc.DRAW_INFERENCE.get(), state)
            self.assertIs(state["sealed"], True)
            yield "complete"

        outer = {"request": object(), "sealed": False}
        token = pc.DRAW_INFERENCE.set(outer)
        try:
            stub = runner(request)
            before = stub._iter_llm_responses
            attempt = pc._draw_inference(responses(), stub)
            self.assertEqual(await anext(attempt), "partial")
            self.assertIs(stub._iter_llm_responses, before)
            self.assertIs(pc.DRAW_INFERENCE.get(), outer)
            self.assertEqual(await asyncio.create_task(anext(attempt)), "complete")
            self.assertIs(pc.DRAW_INFERENCE.get(), outer)
            with self.assertRaises(StopAsyncIteration):
                await anext(attempt)
            self.assertEqual(seen, [{}])
            self.assertIs(outer["sealed"], False)
        finally:
            pc.DRAW_INFERENCE.reset(token)

    async def test_closed_from_another_task_releases_the_request(self):
        seen = []
        finished = asyncio.Event()

        async def responses():
            seen.append(pc.DRAW_INFERENCE.get())
            try:
                yield "partial"
            finally:
                finished.set()

        attempt = pc._draw_inference(responses(), runner(object()))
        self.assertEqual(await anext(attempt), "partial")
        await asyncio.create_task(attempt.aclose())
        self.assertTrue(finished.is_set())
        self.assertEqual(seen, [{}])
        self.assertIsNone(pc.DRAW_INFERENCE.get())

    async def test_cancellation_cannot_leak_a_guard_to_the_next_attempt(self):
        request = object()
        started = asyncio.Event()
        seen = []

        async def unfinished():
            guard = pc.DRAW_INFERENCE.get()
            seen.append(guard)
            guard["sealed"] = True
            started.set()
            await asyncio.Event().wait()
            yield "unreachable"

        stub = runner(request)
        before = stub._iter_llm_responses
        attempt = pc._draw_inference(unfinished(), stub)
        task = asyncio.create_task(anext(attempt))
        await asyncio.wait_for(started.wait(), 3)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(seen, [{}])
        self.assertIs(stub._iter_llm_responses, before)

        async def second():
            guard = pc.DRAW_INFERENCE.get()
            self.assertIs(guard["request"], request)
            self.assertIsNot(guard, seen[0])
            yield guard["sealed"]

        self.assertEqual([v async for v in pc._draw_inference(second(), stub)], [False])
        self.assertIsNone(pc.DRAW_INFERENCE.get())

    async def test_concurrent_requests_do_not_share_authority(self):
        ready = asyncio.Barrier(2)

        async def run(request, seal):
            async def responses():
                guard = pc.DRAW_INFERENCE.get()
                guard["sealed"] = seal
                await asyncio.wait_for(ready.wait(), 3)
                self.assertIs(pc.DRAW_INFERENCE.get()["request"], request)
                yield pc.DRAW_INFERENCE.get()["sealed"]

            return [v async for v in pc._draw_inference(responses(), runner(request))]

        self.assertEqual(await asyncio.gather(run(object(), True), run(object(), False)),
                         [[True], [False]])
        self.assertIsNone(pc.DRAW_INFERENCE.get())


class DrawReloadBoundary(base.DrawHandoff):
    """Unloading while the SDK is awaiting a reply must not open a new route."""

    def record_packet(self, packet):
        # Also record an unwrapped SDK retry. A missing frame must never let
        # an AttributeError in the fixture prevent the simulated request.
        if pc.WIRE_PREFIX.get() is None:
            self.frames.append(("unbound", False))
            self.packets.append(copy.deepcopy(packet))
        else:
            super().record_packet(packet)

    async def complete(self, **packet):
        index = len(self.packets)
        if index == self.unload_on:
            self.hooks.close()
        result = await super().complete(**packet)
        if index > self.unload_on:
            choice = result.choices[0]
            choice.message.content = None
            choice.finish_reason = "tool_calls"
            call = self.first_call.model_copy(deep=True)
            call.id, call.function.name, call.function.arguments = "unexpected", "world_now", "{}"
            choice.message.tool_calls = [call]
        elif index == 0:
            self.first_call = result.choices[0].message.tool_calls[0]
        elif index == self.unload_on and self.empty:
            result.choices[0].message.content = None
            result.choices[0].message.tool_calls = None
            result.choices[0].finish_reason = "stop"
        return result

    async def check_reload(self, unload_on, action, *, empty=False):
        self.unload_on, self.empty = unload_on, empty
        self.fallback_providers = [self.providers[base.ow.BACKUP]]
        await self.start(base.ow.PRIMARY)
        self.reply = action
        events = [part.type async for part in self.runner.step()]
        self.assertTrue(self.hooks.closed)
        self.assertNotIn("tool_call", events)
        self.assertEqual(self.executions, [base.DRAW])
        self.assertEqual(len(self.packets), unload_on + 1)
        self.assertNotIn("DAFEIYU_CAP:", str([p["messages"] for p in self.packets]))
        self.assertNotIn("unbound", [mode for mode, _ in self.frames])
        self.assertNotIn("_iter_llm_responses", vars(self.runner))
        self.assertIsNone(pc.DRAW_INFERENCE.get())
        self.assertIsNone(self.runner.req.func_tool.get_tool(base.DRAW))
        await self.delivered_once()

    async def test_unload_before_permission_denial_blocks_unwrapped_backup(self):
        await self.check_reload(1, 403)

    async def test_unload_before_empty_output_blocks_unwrapped_retry(self):
        await self.check_reload(1, "text", empty=True)

    async def test_unload_during_the_only_text_retry_does_not_enable_another(self):
        await self.check_reload(2, base.DRAW, empty=True)

    async def test_unload_before_a_proposal_does_not_resend_the_raw_context(self):
        await self.check_reload(1, (base.DRAW, "world_now"))


if __name__ == "__main__":
    unittest.main(argv=[__file__])
