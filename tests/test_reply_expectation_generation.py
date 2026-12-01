"""Carry the writer's optional reply expectation through a verified QQ turn."""
import json
from types import SimpleNamespace
import unittest

import test_cognition as base
from dafeiyu.dialogue.generation import parse_generation


def draft(body, **extra):
    return json.dumps(dict(json.loads(base.envelope(body)), **extra), ensure_ascii=False)


class ReplyExpectation(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.SingleGeneration.asyncSetUp
    asyncTearDown = base.SingleGeneration.asyncTearDown
    run_hooks = base.SingleGeneration.run_hooks
    ready = base.SingleGeneration.ready

    async def reply(self, event, text):
        response = SimpleNamespace(completion_text=text, tools_call_name=[])
        await self.plugin.review_response(event, response)
        return response.completion_text

    def test_omitted_or_malformed_flag_keeps_the_original_reply(self):
        for fields in ({}, {"await_reply": "true"}, {"await_reply": 1}, {"await_reply": None}):
            with self.subTest(fields=fields):
                result = parse_generation(draft("想听你说说。", **fields))
                self.assertEqual(result.reply, "想听你说说。")
                self.assertTrue(result.metadata_valid)
                self.assertIsNone(result.await_reply)

    async def test_writer_can_signal_true_or_false_without_changing_the_words(self):
        for expected, body in [(True, "我想听听你的看法。"), (False, "歇会儿吧，不用回。")]:
            with self.subTest(expected=expected):
                event, request = await self.ready()
                self.assertIn("await_reply", request.system_prompt)
                self.assertEqual(await self.reply(event, draft(body, await_reply=expected)), body)
                self.assertIs(event.get_extra("dafeiyu_reply_expectation"), expected)
                self.assertEqual(event.get_extra("dafeiyu_generation_final_text"), body)

    async def test_invalid_or_recovered_metadata_leaves_no_decision(self):
        body = "我想听听你的看法。"
        valid = draft(body, await_reply=True)
        for raw in [draft(body, await_reply="true"), valid + "}", f"```json\n{valid}\n```"]:
            with self.subTest(raw=raw):
                event, _ = await self.ready()
                self.assertEqual(await self.reply(event, raw), body)
                self.assertIsNone(event.get_extra("dafeiyu_reply_expectation"))

    async def test_changed_final_text_leaves_no_decision(self):
        body = "想听你的看法。"
        event, _ = await self.ready()
        event.set_extra("dafeiyu_confirmed_delivery", [{"kind": "reply", "text": "先休息吧。"}])
        self.assertEqual(await self.reply(event, draft(body, await_reply=True)), "先休息吧。")
        self.assertIsNone(event.get_extra("dafeiyu_reply_expectation"))

    async def test_privacy_controls_leave_no_decision(self):
        body = "想听你的看法。"
        event, _ = await self.ready("这句不要保存")
        learning = dict(privacy=base.privacy("deny_turn", event.message_str), items=[])
        self.assertEqual(await self.reply(event, draft(body, learning=learning, await_reply=True)), body)
        self.assertIsNone(event.get_extra("dafeiyu_reply_expectation"))

    async def test_other_private_chat_and_synthetic_wake_leave_no_decision(self):
        body = "想听你的看法。"
        event, _ = await self.ready()
        event.set_extra("fishworld_wake_id", "synthetic-wake")
        self.assertEqual(await self.reply(event, draft(body, await_reply=True)), body)
        self.assertIsNone(event.get_extra("dafeiyu_reply_expectation"))

        other = base.fixture.event("说说你的想法", base.fixture.FRIEND)
        self.plugin.config["all_allowed_private"] = True
        await self.run_hooks(other, base.fixture.ProviderRequest(prompt=other.message_str))
        self.assertEqual(await self.reply(other, draft(body, await_reply=True)), body)
        self.assertIsNone(other.get_extra("dafeiyu_reply_expectation"))


if __name__ == "__main__":
    unittest.main(argv=[__file__])
