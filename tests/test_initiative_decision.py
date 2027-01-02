"""Synthetic owner initiative responses. The provider and delivery are local doubles."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_cognition as base
from data.plugins.dafeiyu_companion import conversation_evidence, spontaneous
from dafeiyu.initiative import spontaneous_policy as policy
from dafeiyu.initiative.continuity import Said


SOURCE = dict(id="life:today", kind="life", day="2026-10-30", note="透明的边缘")
DRAFT = dict(candidate_id=SOURCE["id"], text="透明的边缘真有意思。", source_quote=SOURCE["note"],
             activity_day=SOURCE["day"], related_message_ids=[], reason="想说说作品", reconsider_after_minutes=41)
QUIET = dict(DRAFT, candidate_id="", text="", source_quote="", activity_day="", reason="暂时不联系")
YES = dict(facts_supported=True, worth_sending=True, new_information="透明的边缘", comparisons=[], reason="符合")
NO = dict(YES, worth_sending=False, new_information="草稿中并不存在的说明")
PHOTO = "drawing:" + "a"*24


def response(payload):
    return NS(completion_text=json.dumps(payload, ensure_ascii=False))


class Decision(unittest.IsolatedAsyncioTestCase):
    initiative_fixture = base.BackgroundExecution.initiative_fixture

    async def run_engine(self, *answers):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.writer = AsyncMock(side_effect=[response(answer) for answer in answers])
        self.send = AsyncMock(return_value={"message_id": 63})
        self.engine, self.store = await self.initiative_fixture(root, self.writer, self.send)
        with patch.object(spontaneous.logger, "warning") as warning:
            await self.engine.tick_semantic()
        self.logs = [args[0] % args[1:] for args, kw in warning.call_args_list if args and args[0].startswith("[initiative]")]
        return self.store.status()

    def assert_quiet(self, status, count):
        self.send.assert_not_awaited()
        self.assertEqual(status["attempts_today"], 0)
        self.assertEqual(self.writer.await_count, count)
        self.assertTrue(all(c.kwargs["func_tool"] is None and c.kwargs["request_max_retries"] == 0
                            for c in self.writer.await_args_list))

    async def test_decline_cannot_be_retried_into_a_send(self):
        status = await self.run_engine(dict(QUIET, alternate=DRAFT, gift=None, meal=None, album=None), DRAFT, YES)
        self.assert_quiet(status, 1)
        self.assertEqual(status["last_skip_reason"], "model_no_action")
        self.assertEqual(status["next_consideration_at"], self.engine.clock()+41*60)

    async def test_invalid_quiet_interval_may_be_repaired_but_cannot_authorize_speech(self):
        invalid = dict(QUIET, reconsider_after_minutes=0)
        status = await self.run_engine(invalid, DRAFT, YES)
        self.assert_quiet(status, 2)
        self.assertEqual(status["last_error_type"], "ValueError")
        status = await self.run_engine(invalid, QUIET)
        self.assert_quiet(status, 2)
        self.assertEqual(status["last_skip_reason"], "model_no_action")
        self.assertEqual(status["next_consideration_at"], self.engine.clock()+41*60)

    async def test_negative_verdict_is_final_even_if_its_quote_is_not_verbatim(self):
        status = await self.run_engine(DRAFT, NO, NO)
        self.assert_quiet(status, 2)
        self.assertEqual(status["last_skip_reason"], "semantic_review_declined")
        self.assertEqual(status["next_consideration_at"], self.engine.clock()+41*60)
        self.assertEqual(status["error_count"], 0)

    async def test_denied_facts_cannot_be_turned_into_approval_on_retry(self):
        bad = dict(YES, facts_supported=False, comparisons=[{"source":"unoffered","relation":"different_topic"}])
        status = await self.run_engine(DRAFT, bad, YES)
        self.assert_quiet(status, 2)
        self.assertEqual(status["last_skip_reason"], "semantic_review_declined")

    async def test_conversation_veto_never_retries_for_attribution(self):
        source = dict(kind="conversation", evidence="说起海边，我想到贝壳。")
        yes = dict(YES, attribution=dict(subject="discussion", owner_quote=""))
        model = AsyncMock(side_effect=[response(NO), response(yes)])
        self.assertFalse(await conversation_evidence.review_initiative(NS(text_chat=model),source,DRAFT["text"],[],[]))
        model.assert_awaited_once()
        with self.assertRaises(ValueError):
            conversation_evidence.verdict(json.dumps(YES), source, DRAFT["text"], [])

    async def test_invalid_approval_still_fails_closed_after_the_original_schema_retry(self):
        invalid = dict(YES, new_information="private-fragment-001")
        status = await self.run_engine(DRAFT, invalid, invalid)
        self.assert_quiet(status, 3)
        self.assertEqual(status["last_error_type"], "ValueError")
        self.assertEqual(status["next_consideration_at"], self.engine.clock()+15*60)
        self.assertIn("stage=review kind=comparison", self.logs[-1])
        self.assertNotIn("private-fragment", str(self.logs))
        self.assertNotIn(DRAFT["text"], str(self.logs))

    async def test_bad_author_source_never_logs_the_quote(self):
        bad = dict(DRAFT, source_quote="private-fragment-002")
        status = await self.run_engine(bad, bad)
        self.assert_quiet(status, 2)
        self.assertEqual(status["last_error_type"], "ValueError")
        self.assertIn("stage=decision kind=source", self.logs[-1])
        self.assertNotIn("private-fragment", str(self.logs))
        self.assertNotIn(SOURCE["id"], str(self.logs))

    async def test_dedicated_review_warning_omits_comparison_identifiers(self):
        engine = spontaneous.InitiativeEngine(NS(context=None), None)
        engine.review_provider = "dedicated"
        controller = NS(metered_provider=lambda p,k:p)
        error = ValueError("Missing compared source: private-id-003")
        with patch.object(spontaneous, "review_initiative", AsyncMock(side_effect=[error,False])) as judge, \
                patch.object(spontaneous.logger, "warning") as warning:
            self.assertFalse(await engine.review("session",SOURCE,DRAFT["text"],[],[],controller))
        self.assertEqual(judge.await_count, 2)
        self.assertNotIn("private-id-003", str(warning.call_args_list))
        self.assertIn("comparison", str(warning.call_args_list))

    def test_failure_categories_are_fixed_and_do_not_echo_response_fragments(self):
        for error, code in ((json.JSONDecodeError("unexpected", "private-004", 0), "json"),
                            (ValueError("Unavailable reaction"), "proposal"),
                            (ValueError("Invalid conversation speaker attribution"), "attribution"),
                            (ValueError("private-fragment-005"), "other")):
            self.assertEqual(spontaneous._failure_kind(error), code)

    async def test_optional_actions_cannot_supply_speech_for_a_quiet_decision(self):
        for choice in ("share","look"):
            reaction = {"allow_gift":True, "epoch":1}
            album = {"photos":{PHOTO: {}}}
            meal = {"available":["mcd"]}
            quiet = dict(QUIET, meme="QQ_抱抱", alternate=DRAFT, gift={"kind":"letter"},
                         meal={"brand":"麦当劳","items":[{"name":"示例"}]},
                         album={"action":choice,"image_id":PHOTO})
            model = AsyncMock(return_value=response(quiet))
            result = await policy.choose_initiative(NS(text_chat=model),[SOURCE],[],[],SOURCE["day"],
                include_reply_intent=True, reaction=reaction, meal=meal, album=album, shared_history=[Said(1,"示例","reply")])
            self.assertEqual(result, (None,"",41,None))
            self.assertFalse(reaction.get("choice") or reaction.get("gift") or meal.get("choice"))
            self.assertEqual(album.get("choice"), quiet["album"] if choice=="look" else None)
            model.assert_awaited_once()

    async def test_filtered_draft_cannot_leave_an_unselected_proposal(self):
        album = {"photos":{PHOTO: {}}}
        reaction = {"allow_gift":True, "epoch":1}
        rejected = dict(DRAFT, text="晚点给你拍张照片。", gift={"kind":"letter"},
                        album={"action":"share","image_id":PHOTO})
        model = AsyncMock(return_value=response(rejected))
        self.assertEqual(await policy.choose_initiative(NS(text_chat=model),[SOURCE],[],[],SOURCE["day"],
                         reaction=reaction,album=album), (None,""))
        self.assertIsNone(album.get("choice"))
        self.assertIsNone(reaction.get("gift"))
        model.assert_awaited_once()

    async def test_only_the_selected_alternate_keeps_its_own_proposals(self):
        other = dict(SOURCE, id="other", note="桥下的蓝影")
        second = dict(DRAFT, candidate_id=other["id"], text="我喜欢桥下的蓝影。", source_quote=other["note"],
                      gift={"kind":"letter"}, await_reply=False)
        first = dict(DRAFT, text="晚点给你拍张照片。", alternate=second, album={"action":"share","image_id":PHOTO})
        album = {"photos":{PHOTO: {}}}
        reaction = {"allow_gift":True, "epoch":1}
        model = AsyncMock(return_value=response(first))
        result = await policy.choose_initiative(NS(text_chat=model),[SOURCE,other],[],[],SOURCE["day"],
            include_reply_intent=True, reaction=reaction, album=album, shared_history=[Said(1,"示例","reply")])
        self.assertEqual(result, (other,second["text"],41,False))
        self.assertEqual(reaction["gift"], (second["gift"],1))
        self.assertIsNone(album.get("choice"))
        model.assert_awaited_once()

    async def test_valid_approval_still_requires_review_and_can_send_once(self):
        status = await self.run_engine(DRAFT, YES)
        self.assertEqual(self.writer.await_count, 2)
        self.assertEqual(status["attempts_today"], 1)
        self.send.assert_awaited_once()
        self.assertEqual(self.send.await_args.args[1].chain[0].text, DRAFT["text"])

    async def test_positive_selection_and_unsupported_actions_still_require_an_exact_contract(self):
        for bad in (dict(DRAFT, activity_day="2026-10-29"), dict(DRAFT, related_message_ids=["invented"]),
                    dict(DRAFT, gift={"kind":"letter"}), dict(DRAFT, send=True),
                    dict(QUIET, text="仍有正文"), dict(QUIET, reconsider_after_minutes=False)):
            model = AsyncMock(return_value=response(bad))
            with self.assertRaises(ValueError):
                await policy.choose_initiative(NS(text_chat=model),[SOURCE],[],[],SOURCE["day"])
            self.assertEqual(model.await_count, 2)
        with self.assertRaises(ValueError):
            policy.parse_initiative_review(json.dumps(YES), DRAFT["text"], [{"source":"required","body":"旧话"}])
        with self.assertRaises(ValueError):
            policy.parse_initiative_review(json.dumps(dict(YES, worth_sending="false")), DRAFT["text"], [])


if __name__=="__main__":
    unittest.main(argv=[__file__])
