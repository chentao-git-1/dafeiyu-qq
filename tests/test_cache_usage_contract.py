"""Offline accounting across the native runner, compatible chat adapters and format retry."""
from collections import deque
import hashlib
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_world_window as windows
import test_cache_layout as layout
from astrbot.api import logger
from astrbot.core.agent.tool import FunctionTool, ToolSet
from mcp.types import CallToolResult, TextContent
from openai.types.chat import ChatCompletion


def tools():
    result = ToolSet()
    result.add_tool(FunctionTool(name="fixture_read", description="synthetic read",
                                 parameters={"type":"object", "properties":{}}))
    return result


async def execute(**kwargs):
    yield CallToolResult(content=[TextContent(type="text", text="synthetic receipt")])


class CacheUsageContract(unittest.IsolatedAsyncioTestCase):
    build = windows.NativeWakes.build

    async def asyncSetUp(self):
        await windows.NativeWakes.asyncSetUp(self)
        self.replies = deque()
        self.calls = []
        self.rounds = []
        self.enterContext(patch.object(logger, "info", self.record))

    def record(self, template, *args, **kwargs):
        if isinstance(template, str) and template.startswith("[cache-round]"):
            line = template % args
            self.assertNotRegex(line, "fixture_read|synthetic receipt|line-0")
            self.rounds.append(dict(word.split("=", 1) for word in line.split() if "=" in word))

    async def complete(self, **packet):
        # Compare only the synthetic tools/messages projection; it is not a token meter.
        data = json.dumps([packet.get("tools"), packet["messages"]], ensure_ascii=False,
                          separators=(",", ":")).encode()
        self.calls.append((packet["model"], hashlib.sha256(data).digest()))
        amount, cached, tool = self.replies.popleft()
        usage = None if amount is None else dict(
            prompt_tokens=amount, completion_tokens=22, total_tokens=amount + 22,
            prompt_tokens_details={"cached_tokens":cached})
        message = dict(role="assistant", content=windows.native.base.envelope("好"))
        if tool:
            read = dict(id=f"fixture_{len(self.calls)}", type="function",
                        function=dict(name="fixture_read", arguments="{}"))
            message.update(content=None, tool_calls=[read])
        return ChatCompletion(id="fixture", created=0, object="chat.completion", model=packet["model"],
                              choices=[dict(index=0, finish_reason="tool_calls" if tool else "stop",
                                            message=message)], usage=usage)

    def totals(self, rows):
        for row in rows:
            self.assertEqual(int(row["hit"]) + int(row["miss"]), int(row["input"]))
        return tuple(sum(int(row[key]) for row in rows) for key in ("input", "hit", "miss"))

    async def test_both_routes_use_reported_hits_even_for_identical_payloads(self):
        for provider in self.providers:
            with self.subTest(route=provider.provider_config["id"]):
                self.replies.extend([(20000, 18000, False), (20000, 0, False)])
                for expected in (18000, 0):
                    runner = await self.build(0, n=12, width=160, private=True, armed=False, tools=tools())
                    runner.provider = provider
                    _ = [part async for part in runner.step()]
                    self.assertEqual(runner.stats.token_usage.input_cached, expected)
                    self.assertEqual(runner.stats.token_usage.input_other, 20000 - expected)
                    self.assertEqual(self.calls[-1][0], provider.provider_config["model"])
                self.assertEqual(self.calls[-1], self.calls[-2])
                self.assertEqual([int(r["hit"]) for r in self.rounds[-2:]], [18000, 0])
                self.assertEqual(self.totals(self.rounds[-2:]), (40000, 18000, 22000))
        self.assertEqual(len(self.calls), len(self.rounds))

    async def test_tool_continuation_close_and_format_repair_count_once(self):
        for scope in ("private", "world"):
            with self.subTest(scope=scope):
                self.calls.clear()
                self.rounds.clear()
                self.replies.extend([(20000, 17000, True), (21000, 18000, True),
                                     (22000, 19000, False), (23000, 20000, False)])
                runner = await self.build(0, n=8, private=scope == "private",
                                          armed=scope == "world", tools=tools())
                runner.tool_executor = NS(execute=execute)
                runner.streaming = scope == "private"
                cumulative = []
                async for part in runner.step_until_done(max_step=2):
                    if part.type == "agent_stats":
                        cumulative.append(runner.stats.token_usage.input)
                self.assertEqual(cumulative, [20000, 41000, 63000])
                self.assertEqual(runner.stats.current_context_tokens, 22000)
                self.assertEqual(self.totals(self.rounds), (63000, 54000, 9000))
                await runner.req._dafeiyu_retry_format()
                self.assertEqual(len(self.calls), 4)
                self.assertEqual({row["scope"] for row in self.rounds}, {scope})
                self.assertEqual(len({row["turn"] for row in self.rounds}), 1)
                self.assertEqual([r["tool_calls"] for r in self.rounds], ["1", "1", "0", "0"])
                self.assertEqual([r["repair"] for r in self.rounds], ["0", "0", "0", "1"])
                self.assertEqual(self.totals(self.rounds), (86000, 74000, 12000))
                # Format recovery runs outside runner.step(). Its usage is already in cache-round.
                self.assertEqual(runner.stats.token_usage.input, 63000)
                self.summary.text_chat.assert_not_awaited()

    async def test_missing_tool_usage_does_not_turn_an_estimate_into_a_miss(self):
        self.replies.extend([(None, None, True), (12000, 9000, False)])
        runner = await self.build(0, n=4, tools=tools())
        runner.tool_executor = NS(execute=execute)
        _ = [part async for part in runner.step_until_done(max_step=3)]
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.totals(self.rounds), (12000, 9000, 3000))
        self.assertEqual(runner.stats.token_usage.input, 12000)

    async def test_mid_turn_failover_counts_both_replies_without_replaying_the_tool(self):
        primary, backup = self.providers
        self.replies.extend([(11000, 5000, True), (13000, 7000, False)])
        runner = await self.build(0, n=4, private=True, armed=False, tools=tools())
        runner.tool_executor = NS(execute=Mock(side_effect=execute))
        _ = [part async for part in runner.step()]
        failed = AsyncMock(return_value=windows.native.LLMResponse(role="err", completion_text="fixture"))
        with patch.object(primary, "_query", failed):
            _ = [part async for part in runner.step()]
        failed.assert_awaited_once()
        runner.tool_executor.execute.assert_called_once()
        self.assertEqual([model for model, _ in self.calls],
                         [p.provider_config["model"] for p in (primary, backup)])
        self.assertEqual([r["tool_calls"] for r in self.rounds], ["1", "0"])
        self.assertEqual(len({row["turn"] for row in self.rounds}), 1)
        self.assertEqual(self.totals(self.rounds), (24000, 12000, 12000))
        self.assertEqual(runner.stats.token_usage.input, 24000)
        self.assertEqual(runner.stats.current_context_tokens, 13000)
        self.assertIs(runner.provider, backup)

    async def test_rejected_draw_proposal_and_text_fallback_are_distinct_requests(self):
        calls = await layout.CacheLayout.picture(self, repeat=True)
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(self.rounds), len(calls))
        self.assertEqual([r["tool_calls"] for r in self.rounds], ["1", "1", "0"])
        self.assertEqual(self.totals(self.rounds), (267000, 237000, 30000))


if __name__ == "__main__":
    unittest.main(argv=[__file__])
