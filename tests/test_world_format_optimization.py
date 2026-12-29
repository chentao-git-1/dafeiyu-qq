"""Replay autonomous closing payloads without network calls or QQ delivery."""
import copy
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_world_turn_audit as fixture
from data.plugins.dafeiyu_dialogue import action_continuity, world_format, world_activity
from data.plugins.dafeiyu_dialogue.generation_workflow import GenerationWorkflow
from dafeiyu.dialogue import turn_audit
from dafeiyu.dialogue.generation import empty_learning, request_contract


class ClosingFormat(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.e = fixture.Event()
        self.nonce = "c"*32
        turn_audit.arm(self.e, self.nonce)
        self.e.set_extra(world_activity.FLOW, {"auto":True})
        self.e.set_extra("fishworld_heartbeat_tasks", True)
        self.valid = {"focus":["self"],"expression":"neutral","claims":[],"learning":{},
                      "reply":"","fishworld":{"share":"quiet"}}
        self.retry = AsyncMock(return_value=json.dumps(self.valid))
        self.e.set_extra("dafeiyu_native_request", NS(_dafeiyu_retry_format=self.retry))
        self.workflow = NS(config={"format_recovery_retries":1})

    async def parse(self,text):
        return await GenerationWorkflow.parse_generation_response(self.workflow,self.e,text)

    async def test_strict_quiet_separators_and_missing_empty_learning(self):
        data=json.dumps(self.valid,ensure_ascii=False)
        without_learning={k:v for k,v in self.valid.items() if k!="learning"}
        for raw in (data, data[:-1]+",}",data.replace('":','"：').replace(', ','，'),
                    json.dumps(without_learning), data.replace('"quiet"}','"quiet",}')):
            with self.subTest(raw=raw):
                result=await self.parse(raw)
                self.assertTrue(world_activity.is_internal_reply(result.reply))
                self.assertEqual(result.learning,empty_learning())
                self.assertEqual(self.e.get_extra(world_activity.EXT)["share"],"quiet")
                self.assertFalse(self.e.get_extra("fishworld_heartbeat_decision"))
                self.assertIsNone(world_activity.proposed_share(self.e,result.reply))
                self.assertTrue(result.metadata_valid)
        self.retry.assert_not_awaited()

    async def test_no_local_rewrite_of_sharing_action_learning_or_plan(self):
        for extra in (dict(reply="你好"),dict(fishworld={"share":"progress"}),
                      dict(fishworld={"share":"chat"}),dict(self_mood={"note":"a"}),
                      dict(heartbeat={"todo_done":["A"]}),dict(fishworld_plan={"a":1}),
                      dict(learning={"privacy":{"action":"forget_all"},"items":[]}),
                      dict(claims=[{"kind":"external_action"}]),dict(relationship=[]),
                      dict(unknown=1),dict(fishworld={"share":"quiet","topic":"a"})):
            raw=json.dumps(dict(self.valid,**extra))[:-1]+",}"
            self.assertIsNone(world_format.quiet_repair(self.e,raw))
        self.assertIsNone(world_format.quiet_repair(self.e,'{"reply":"","reply":"", "fishworld":{"share":"quiet"},}'))

    async def test_ambiguous_text_keeps_one_existing_text_retry(self):
        result=await self.parse('{"reply":"something unfinished')
        self.retry.assert_awaited_once()
        self.assertEqual(self.e.get_extra("dafeiyu_format_retries"),1)
        self.assertTrue(world_activity.is_internal_reply(result.reply))

    async def test_inert_work_closing_needs_the_current_receipt_and_no_new_call(self):
        receipt=("incident","offer","shift",1)
        turn=dict(auto=True,answered_work=receipt,memory=NS(shift_work=NS(last=receipt)))
        self.e.set_extra(action_continuity.KEY,turn)
        with patch.object(action_continuity,"still_bound",return_value=True):
            for text in ("","不动","{}"):
                result=await self.parse(text)
                self.assertTrue(world_activity.is_internal_reply(result.reply))
                self.assertIsNone(world_activity.proposed_share(self.e,result.reply))
            self.retry.assert_not_awaited()
            for text in ('{"reply":"还有话"}','{"fishworld":{"share":"chat"}}','{"heartbeat":{"todo_done":["x"]}}',
                         '{"action":"task-1"}','{"reply":"'):
                self.assertIsNone(world_format.completed_work_closing(self.workflow,self.e,text))
            turn["memory"].shift_work.last=None
            self.assertIsNone(world_format.completed_work_closing(self.workflow,self.e,""))

    def test_normal_chat_cron_test_and_expired_are_not_eligible(self):
        value=json.dumps(self.valid)[:-1]+",}"
        self.assertIsNone(world_format.quiet_repair(fixture.Event(),value))
        for key in ("cron_job","cron_payload","fishworld_manual_test","fishworld_manual_wake",
                    "dafeiyu_semantic_forgetting","fishworld_heartbeat_standalone"):
            self.e.set_extra(key,True)
            self.assertIsNone(world_format.quiet_repair(self.e,value))
            self.e.set_extra(key,None)
        self.e.set_extra(world_activity.FLOW,{"auto":False})
        self.assertIsNone(world_format.quiet_repair(self.e,value))
        self.e.set_extra(world_activity.FLOW,{"auto":True})
        turn_audit.finish(self.e)
        self.assertIsNone(world_format.quiet_repair(self.e,value))

    def test_content_escapes_duplicate_keys_and_truncation(self):
        raw=json.dumps({"reply":'你好，冒号：还有 ,} 以及 "双引号" 和反斜杠\\'},ensure_ascii=False)
        self.assertEqual(world_format._punctuation(raw[:-1]+",}"),raw)
        for raw in ('{}{}','{"fishworld":{"share":"quiet"},"reply":"','{} garbage',
                    '{"fishworld":{"share":"quiet"},"reply":"","claims":[,]}',
                    '{"fishworld":{"share":"quiet"},"reply":"","claims":[],,"learning":{}}',
                    '{"reply":"不动","fishworld":{"share":"quiet","share":"chat"}}',
                    '{"reply":"不动","fishworld":{"share":"quiet"}}'+' '*9000):
            self.assertIsNone(world_format.quiet_repair(self.e,raw))

    async def test_valid_heartbeat_preserves_updates(self):
        changes={"reconsider_after_minutes":13}
        output=await self.parse(json.dumps(dict(self.valid,heartbeat=changes)))
        self.assertTrue(output.metadata_valid)
        self.assertEqual(self.e.get_extra("fishworld_heartbeat_decision"),changes)
        self.retry.assert_not_awaited()

    def test_wire_hint_only_in_current_autonomous_turn(self):
        original=[{"role":"system","content":request_contract("",{},True,nonce=self.nonce)},
                  {"role":"user","content":"旧记录"},{"role":"assistant","content":"过去的话"},
                  {"role":"user","content":"本轮输入"}]
        plain={"messages":copy.deepcopy(original)}
        world=copy.deepcopy(plain)
        fixture.constrain_payload(plain,True)
        with turn_audit.provider_attempt(self.nonce):
            fixture.constrain_payload(world,True)
        self.assertEqual(world["messages"][0],plain["messages"][0])
        self.assertNotIn("自主轮次的最终格式",str(plain))
        self.assertIn("自主轮次的最终格式",world["messages"][-1]["content"])
        self.assertNotIn("自主轮次的最终格式",str(original))
        self.assertEqual(world["response_format"],{"type":"json_object"})


if __name__=="__main__":
    unittest.main(argv=[__file__])
