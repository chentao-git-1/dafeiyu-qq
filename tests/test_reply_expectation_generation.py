"""Carry the writer's optional reply expectation through a verified QQ turn."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import test_cognition as base
from dafeiyu.dialogue.generation import parse_generation
from data.plugins.dafeiyu_companion.main import Companion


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

    def test_a_review_time_is_optional_and_only_valid_with_explicit_true(self):
        body = "我想听听你的看法。"
        for flag in (False, None, 1, "true"):
            with self.subTest(flag=flag):
                result = parse_generation(draft(body, await_reply=flag, reply_after_minutes=13))
                self.assertIsNone(result.reply_after_minutes)
        for invalid in (None, True, 0, -1, 1.5, "13", 10**100):
            with self.subTest(invalid=invalid):
                result = parse_generation(draft(body, await_reply=True, reply_after_minutes=invalid))
                self.assertTrue(result.await_reply)
                self.assertIsNone(result.reply_after_minutes)
                self.assertEqual(result.reply, body)
        for minutes in (1, 13, 10081):
            self.assertEqual(parse_generation(draft(body, await_reply=True, reply_after_minutes=minutes)).reply_after_minutes, minutes)

    async def test_writer_can_signal_true_or_false_without_changing_the_words(self):
        for expected, body in [(True, "我想听听你的看法。"), (False, "歇会儿吧，不用回。")]:
            with self.subTest(expected=expected):
                event, request = await self.ready()
                self.assertIn("await_reply", request.system_prompt)
                self.assertIn("reply_after_minutes", request.system_prompt)
                self.assertEqual(await self.reply(event, draft(body, await_reply=expected, reply_after_minutes=37)), body)
                self.assertIs(event.get_extra("dafeiyu_reply_expectation"), expected)
                self.assertEqual(event.get_extra("dafeiyu_reply_after_minutes"), 37 if expected else None)
                self.assertEqual(event.get_extra("dafeiyu_generation_final_text"), body)

    async def test_only_a_matching_delivery_uses_the_chosen_review_time(self):
        companion = Companion.__new__(Companion)
        companion.social_engine = None
        companion.state = {}
        body = "我想听听你的看法。"
        for delivered, fields, expected in (
                (body, dict(await_reply=True, reply_after_minutes=18), 18),
                (body, dict(await_reply=True), None),
                ("你更喜欢哪一种？", dict(await_reply=True, reply_after_minutes=18), None)):
            with self.subTest(delivered=delivered, fields=fields):
                event, _ = await self.ready()
                await self.reply(event, draft(body, **fields))
                event.set_extra('dafeiyu_reply_wait_epoch', 4)
                companion.initiative = Mock()
                await companion.initiative_outgoing(event)
                companion.initiative.arm_reply_wait.assert_not_called()
                event.set_extra('dafeiyu_confirmed_delivery', [dict(kind='reply', text=delivered, at=5000)])
                await companion.initiative_outgoing(event)
                companion.initiative.arm_reply_wait.assert_called_once_with(
                    'chat:' + str(event.message_obj.message_id), 5000, 4, after_minutes=expected)

    async def test_invalid_or_recovered_metadata_leaves_no_decision(self):
        body = "我想听听你的看法。"
        valid = draft(body, await_reply=True, reply_after_minutes=5)
        for raw in [draft(body, await_reply="true"), valid + "}", f"```json\n{valid}\n```"]:
            with self.subTest(raw=raw):
                event, _ = await self.ready()
                self.assertEqual(await self.reply(event, raw), body)
                self.assertIsNone(event.get_extra("dafeiyu_reply_expectation"))
                self.assertIsNone(event.get_extra("dafeiyu_reply_after_minutes"))

    async def test_changed_final_text_leaves_no_decision(self):
        body = "想听你的看法。"
        event, _ = await self.ready()
        event.set_extra("dafeiyu_confirmed_delivery", [{"kind": "reply", "text": "先休息吧。"}])
        self.assertEqual(await self.reply(event, draft(body, await_reply=True, reply_after_minutes=5)), "先休息吧。")
        self.assertIsNone(event.get_extra("dafeiyu_reply_expectation"))
        self.assertIsNone(event.get_extra("dafeiyu_reply_after_minutes"))

    async def test_privacy_controls_leave_no_decision(self):
        body = "想听你的看法。"
        event, _ = await self.ready("这句不要保存")
        learning = dict(privacy=base.privacy("deny_turn", event.message_str), items=[])
        self.assertEqual(await self.reply(event, draft(body, learning=learning, await_reply=True, reply_after_minutes=5)), body)
        self.assertIsNone(event.get_extra("dafeiyu_reply_expectation"))
        self.assertIsNone(event.get_extra("dafeiyu_reply_after_minutes"))

    async def test_other_private_chat_and_synthetic_wake_leave_no_decision(self):
        body = "想听你的看法。"
        event, _ = await self.ready()
        event.set_extra("fishworld_wake_id", "synthetic-wake")
        self.assertEqual(await self.reply(event, draft(body, await_reply=True, reply_after_minutes=5)), body)
        self.assertIsNone(event.get_extra("dafeiyu_reply_expectation"))
        self.assertIsNone(event.get_extra("dafeiyu_reply_after_minutes"))

        other = base.fixture.event("说说你的想法", base.fixture.FRIEND)
        self.plugin.config["all_allowed_private"] = True
        await self.run_hooks(other, base.fixture.ProviderRequest(prompt=other.message_str))
        self.assertEqual(await self.reply(other, draft(body, await_reply=True, reply_after_minutes=5)), body)
        self.assertIsNone(other.get_extra("dafeiyu_reply_expectation"))
        self.assertIsNone(other.get_extra("dafeiyu_reply_after_minutes"))


if __name__ == "__main__":
    unittest.main(argv=[__file__])
