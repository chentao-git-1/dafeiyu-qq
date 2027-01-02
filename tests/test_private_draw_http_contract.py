"""Serialize real native photo turns through both SDK routes, ending at MockTransport."""
import copy
import json
import unittest
from unittest.mock import patch

import httpx
import test_private_draw_cache_contract as draw
from data.plugins.dafeiyu_dialogue import owner_window as ow


def long_history():
    # 504 completed synthetic turns + the current request. Two older turns just
    # outside the aligned segment cost five and four items respectively.
    rows = draw.windows.history(326)
    for i in range(326, 504):
        rows.append(dict(role="user", content=f"第{i}次合成查询" + "书页翻到了海边。" * 5))
        if i < 501:
            call = dict(id=f"history_{i}", type="function", function=dict(name="world_now", arguments="{}"))
            reasoning = ([dict(type="think", think="准备查询。" * 14)] if i != 327 and i < 499 else None)
            rows.append(dict(role="assistant", content=reasoning, tool_calls=[call]))
            rows.append(dict(role="tool", tool_call_id=call["id"], content=f"展柜{i}：" + "窗台上有花。" * 34))
        # Of the retained turns, 161 can fold adjacent text, 15 stay uncompressed.
        if i < 328:
            count = 1
        elif i < 489:
            count = 3 if i < 426 else 2
        else:
            count = 6 if i < 492 else 5
        for j in range(count):
            rows.append(dict(role="assistant", content=f"段落{i}-{j}：" + "画面里的柳树在风中摇摆。" * 14))
    return rows


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


class PrivateDrawHTTP(draw.DrawHandoff):
    async def asyncSetUp(self):
        self.sdk, self.bodies, self.windows = [], [], []

        def client(_config):
            return httpx.AsyncClient(transport=httpx.MockTransport(self.respond), trust_env=False)

        self.enterContext(patch.object(httpx.AsyncHTTPTransport, "handle_async_request",
                                       side_effect=AssertionError("external HTTP forbidden")))
        with patch.object(draw.windows.native.ProviderOpenAIOfficial, "_create_http_client", staticmethod(client)):
            await super().asyncSetUp()

    def bind_transport(self, provider):
        # Observe the SDK inputs, but let the SDK build and send the request itself.
        endpoint = provider.client.chat.completions
        create = endpoint.create

        async def record(**packet):
            self.sdk.append(copy.deepcopy(packet))
            return await create(**packet)

        self.enterContext(patch.object(endpoint, "create", record))

    async def respond(self, request):
        self.assertEqual(request.method, "POST")
        self.assertTrue(request.url.path.endswith("/chat/completions"))
        self.bodies.append(request.content)
        window = self.runner.request_context_manager
        self.windows.append((window.kept, window.wire_kept, window.wire_items, window.folded,
                             window.segment_step, window.segment_extra))
        packet = json.loads(request.content)
        if len(self.bodies) == 2 and self.reply == 429:
            self.record_packet(packet)
            return httpx.Response(429, json={"error":{"type":"rate_limit_error", "message":"rate limit"}})
        result = await self.complete(**packet)
        response = result.model_dump(exclude_none=True)
        if len(self.bodies) == 1:
            response["choices"][0]["message"]["reasoning_content"] = "先确定拍摄角度。"
        return httpx.Response(200, json=response)

    def assert_http(self, count):
        self.assertEqual((len(self.sdk), len(self.bodies)), (count, count))
        for packet, body in zip(self.sdk, self.bodies):
            fields = dict(packet)
            fields.pop("extra_headers", None)
            fields.update(fields.pop("extra_body", {}))
            self.assertEqual(fields, json.loads(body))
        first, second = self.packets[:2]
        self.assertEqual(first["tool_choice"], "auto")
        self.assertEqual(first["response_format"], {"type":"json_object"})
        self.assertIs(first["stream"], False)
        self.assertEqual(self.sdk[0].get("extra_headers"), self.sdk[1].get("extra_headers"))
        # Removing only the newly appended call and receipt must reproduce the
        # entire first HTTP body, including tool order, input and response options.
        original, extended = encoded(first["messages"]), encoded(second["messages"])
        self.assertTrue(extended.startswith(original[:-1] + b","))
        self.assertEqual(self.bodies[1].count(extended), 1)
        self.assertTrue(self.bodies[1].replace(extended, original, 1) == self.bodies[0])

    async def check_long_turn(self, route, words):
        self.history = long_history()
        await self.start(route, words)
        second = await self.continue_turn()
        self.assert_aligned(second)
        self.assert_http(2)
        self.assertEqual(self.windows, [(505, 177, 934, 259, 8, 2), (505, 177, 937, 259, 8, 1)])
        await self.delivered_once()

    async def test_primary_keeps_entire_http_prefix_without_an_opening(self):
        await self.check_long_turn(ow.PRIMARY, draw.REQUEST)
        self.assertNotIn("parallel_tool_calls", self.packets[0])

    async def test_backup_keeps_explicit_parallel_setting_and_confirmed_opening(self):
        self.providers[ow.BACKUP].provider_config["custom_extra_body"] = {"parallel_tool_calls":False}
        self.preface = draw.PREFACE
        await self.check_long_turn(ow.BACKUP, draw.DIRECT)
        self.assertIs(self.packets[1]["parallel_tool_calls"], False)
        self.speech.assert_awaited_once_with(self.event, draw.PREFACE)

    async def test_mixed_proposal_gets_one_plain_http_retry_and_no_second_action(self):
        self.preface = draw.PREFACE
        self.fallback_providers = [self.providers[ow.BACKUP]]
        await self.check_text_retry((draw.DRAW, "world_now"), words=draw.DIRECT)
        self.assert_http(3)
        _, pending, retry = self.packets
        self.assertEqual(retry, {k:v for k, v in pending.items() if k not in ("tools", "tool_choice")})
        self.speech.assert_awaited_once_with(self.event, draw.PREFACE)

    async def test_http_rate_limit_cannot_reopen_pending_actions_via_backup(self):
        self.fallback_providers = [self.providers[ow.BACKUP]]
        await self.start()
        self.reply = 429
        await self.continue_turn()
        self.assert_http(2)
        self.assertEqual(self.runner.get_final_llm_resp().role, "err")
        await self.delivered_once()


if __name__ == "__main__":
    unittest.main(argv=[__file__])
