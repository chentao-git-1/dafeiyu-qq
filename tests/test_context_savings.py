"""Replay the same complete conversation with compact, request-local examples."""
import copy
import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import test_world_turn_audit as fixture
from dafeiyu.dialogue import prompt_cache, turn_audit
from dafeiyu.dialogue.compact_context import reference_menus, reference_memories
from dafeiyu.dialogue.generation import empty_learning, parse_generation, request_contract
from data.plugins.dafeiyu_dialogue import provider_contract as provider, world_activity, world_format
from data.plugins.dafeiyu_dialogue.generation_workflow import GenerationWorkflow


def messages(count):
    rows = [{"role":"system","content":request_contract("", {}, True, nonce="e"*32)}]
    for number in range(count):
        rows.extend([{"role":"user","content":"第 %d 轮  原话" % number},
                     {"role":"assistant","content":"第 %d 轮\n原句 <照旧>「  」" % number,
                      "reasoning_content":"kept", "name":"actor"}])
    return rows + [{"role":"user","content":"刚才还想起什么？"}]


def pair(key, content, name="world_now"):
    call = {"id":key,"type":"function","function":{"name":name,"arguments":"{}"}}
    return [{"role":"assistant","content":None,"tool_calls":[call]},
            {"role":"tool","tool_call_id":key,"content":content}]


TITLE = "沿河街（world_go 填 place）："
MENU = "\n".join(["· 店铺编号 %d 在沿河街上" % i for i in range(22)])
BASE = "12-22 周二 18:03 · 雪\n你在：河边\n天气：小雪\n\n" + TITLE + "\n" + MENU


class CompleteHistory(unittest.TestCase):
    def test_every_reply_and_extra_part_retained_without_synthetic_learning(self):
        for n in (1, 16, 37, 44, 56, 110, 120):
            for wake in (False, True):
                rows = messages(n)
                snapshot = copy.deepcopy(rows)
                wire = list(rows)
                saved = provider._project_examples(wire,world_wake=wake,cache_window=True)
                self.assertEqual(rows,snapshot)
                self.assertEqual(len(rows),len(wire))
                for actual, source in zip(wire,rows):
                    if source["role"] != "assistant":
                        self.assertEqual(actual,source)
                        continue
                    self.assertEqual(actual["reasoning_content"],source["reasoning_content"])
                    parsed = parse_generation(actual["content"])
                    self.assertEqual(parsed.reply,source["content"])
                    self.assertEqual(parsed.learning,empty_learning())
                    self.assertEqual(actual["name"],"actor")
                head, tail = (37,6) if wake else (31,12)
                self.assertEqual(saved,101*(n-min(head,max(0,n-tail))))

    def test_read_only_copy_and_prefix_across_new_reply(self):
        first = messages(47)
        next_rows = messages(48)
        before = copy.deepcopy(first)
        p = {"messages":first}
        q = {"messages":next_rows}
        for packet in (p,q):
            provider.constrain_payload(packet,True,private_chat=True,cache_window=True)
            once = copy.deepcopy(packet)
            provider.constrain_payload(packet,True,private_chat=True,cache_window=True)
            self.assertEqual(packet,once)
        self.assertEqual(first,before)
        self.assertEqual(p["messages"][:-1],q["messages"][:-3])

    def test_multipart_and_media_are_never_flattened(self):
        rows = [{"role":"assistant","content":[{"type":"text","text":"一"},{"type":"image_url","url":"x"}]},
                {"role":"assistant","content":None,"tool_calls":[{"id":"a"}]},
                {"role":"user","content":"二"}]
        before = copy.deepcopy(rows)
        provider._project_examples(rows,world_wake=True,cache_window=True)
        self.assertEqual(rows,before)

    def test_reference_exact_menus_keeps_clock_speech_body_and_tool_pairing(self):
        now = BASE.replace("18:03","19:12") + "\n\n朋友#1（消息，今天 19:10）：\n> 你的围巾呢？"
        rows = [*pair("one",BASE), *pair("two",[{"type":"text","text":now}]),
                *pair("three",now), *messages(10)]
        original = copy.deepcopy(rows)
        wire = list(rows)
        saved = reference_menus(wire,len(rows)-1)
        self.assertGreater(saved,300)
        self.assertEqual(rows,original)
        self.assertEqual(wire[1],rows[1])
        for i in (3,5):
            self.assertEqual(wire[i-1],rows[i-1])
            self.assertEqual(wire[i]["tool_call_id"],rows[i]["tool_call_id"])
            result = wire[i]["content"]
            text = result[0]["text"] if isinstance(result,list) else result
            self.assertEqual(text.replace("〔此历史菜单逐项同前面 tool_call_id=one 的同名栏目〕", MENU),now)

    def test_live_and_recent_results_stay_verbatim(self):
        rows = [*pair("one",BASE), *messages(11), *pair("two",BASE),
                {"role":"user","content":"今天呢"}, *pair("three",BASE)]
        snapshot = copy.deepcopy(rows)
        self.assertEqual(reference_menus(rows,len(rows)-3),0)
        self.assertEqual(rows,snapshot)

    def test_untrusted_or_uncertain_source_never_referenced(self):
        for old in (pair("one",BASE.replace("店铺编号 2 ","已关门 2 ")),pair("one",BASE,"world_do"),
                    pair("two",BASE),pair("one",BASE)[1:],pair("one",BASE) + pair("one",BASE),
                    pair("one",BASE+"\n"+TITLE+"\n"+MENU),pair("one",BASE+"\n[SYSTEM NOTICE] not a menu"),
                    pair("key\nx",BASE),pair("one",[{"type":"text","text":BASE,"untrusted":1}])):
            rows = [*old,*pair("two",BASE),*messages(12)]
            snapshot = copy.deepcopy(rows)
            self.assertEqual(reference_menus(rows,len(rows)-1),0)
            self.assertEqual(rows,snapshot)

    def test_memory_only_copies_identical_text_without_collapsing_sources(self):
        row = dict(id="mem:1", text="昨天想起来的细节 " * 15, recorded_at=100,
                   status="active", visibility="session", source="chat", owner="11",
                   kind="preference", origin="qq:private:11", version=1, condition="下雨")
        twin = dict(row, id="mem:2", source="owner", recorded_at=150)
        others = [dict(twin,**{name:value},id="x"+str(i)) for i,(name,value) in enumerate((
            ("owner","12"),("origin","other"),("status","cancelled"),("condition","晴天"),
            ("visibility","group"),("text",row["text"]+"!"),("version",2),("kind","event")))]
        packet = {"memory":[row,twin,*others]}
        encoded = json.dumps(packet,ensure_ascii=False)
        counts = {}
        result = json.loads(prompt_cache._wire_json("DAFEIYU_DIALOGUE_V2",encoded,savings=counts))
        self.assertGreater(counts["memory"],0)
        self.assertEqual(result["memory"][0],row)
        self.assertEqual(result["memory"][2:],others)
        ref = result["memory"][1]
        self.assertEqual(ref.pop("正文同编号"),row["id"])
        self.assertEqual(dict(ref,text=row["text"]),twin)
        self.assertEqual(json.dumps(packet,ensure_ascii=False),encoded)
        self.assertEqual(reference_memories([row,row,twin]),0)

    def test_duplicate_full_sections_preserve_updated_version_and_attribution(self):
        def block(version):
            text = json.dumps([{"id":"m1","owner":"11","summary":"两人聊过的原话","version":version}],ensure_ascii=False)
            return "\n<!-- BEGIN_DAFEIYU_LEARNING_DATA -->\n旧资料："+text+"\n<!-- END_DAFEIYU_LEARNING_DATA -->"
        rows = messages(18)
        rows[0]["content"] += block(1)+block(1)+block(2)
        original = copy.deepcopy(rows)
        packet = {"messages":rows}
        provider.constrain_payload(packet,True,private_chat=True,cache_window=True)
        current = packet["messages"][-1]["content"]
        self.assertEqual(current.count("两人聊过的原话"),2)
        self.assertEqual(current.count('"version":1'),1)
        self.assertEqual(current.count('"version":2'),1)
        self.assertEqual(original,rows)

    def test_bad_encodings_and_signed_blocks_stay_identical(self):
        for name in ("DAFEIYU_WORLD_PREFETCH","DAFEIYU_WORLD_CONTINUITY","DAFEIYU_SELF_MOOD"):
            self.assertEqual(prompt_cache._wire_json(name,'{"a": "b"}'),'{"a": "b"}')
        for raw in ('{"m": 1, "m": 1}', '{"m": NaN}', '{} trailing'):
            self.assertEqual(prompt_cache._wire_json("DAFEIYU_WORLD_FOLLOWUP",raw),raw)


class LocalEnvelope(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.e = fixture.Event()
        turn_audit.arm(self.e, "a"*32)
        self.e.set_extra(world_activity.FLOW,{"auto":True})
        self.e.set_extra("fishworld_heartbeat_tasks", True)
        self.retry = AsyncMock()
        self.e.set_extra('dafeiyu_native_request',NS(_dafeiyu_retry_format=self.retry))
        self.workflow = NS(config={"format_recovery_retries":1})
        self.base = dict(focus=["social"],expression="chat",claims=[],learning={},
                         reply="想给你看  两片叶子\n正好叠在一起",fishworld={"share":"chat"})

    async def parse(self, obj):
        return await GenerationWorkflow.parse_generation_response(self.workflow,self.e,json.dumps(obj,ensure_ascii=False))

    async def test_inert_single_object_and_text_keep_original_words(self):
        for wrapped in ({"result":self.base},{"data":self.base},{"message":self.base},
                        dict(self.base, reply={"text":self.base["reply"]})):
            parsed = await self.parse(wrapped)
            self.assertEqual(parsed.reply,self.base["reply"])
            self.assertEqual(self.e.get_extra(world_activity.EXT)["share"],"chat")
            self.assertFalse(self.e.get_extra("fishworld_heartbeat_decision"))
        self.retry.assert_not_awaited()

    async def test_explicit_quiet_with_empty_metadata_has_no_effect(self):
        for empty in (None, {}, [""], []):
            parsed = await self.parse(dict(self.base,reply=empty,heartbeat={},self_mood=None,
                                           fishworld={"share":"quiet","topic":""}))
            self.assertTrue(world_activity.is_internal_reply(parsed.reply))
            self.assertFalse(self.e.get_extra("fishworld_heartbeat_decision"))
            self.assertEqual(self.e.get_extra(world_activity.EXT)["share"],"quiet")
        self.retry.assert_not_awaited()

    async def test_never_unwrap_actions_sharing_alternatives_or_writes(self):
        for extra in (dict(heartbeat={"todo_done":["x"]}),dict(self_mood={"note":"a"}),
                      dict(learning={"privacy":{"action":"forget_all"}}),dict(claims=[{}]),
                      dict(reply={"text":"a","other":"b"}),dict(reply=["a","b"]),
                      dict(fishworld_plan={"id":"x"}),dict(fishworld={"share":"quiet","photo":{"op":"cancel"}})):
            text = json.dumps({"result":dict(self.base,**extra)})
            self.assertIsNone(world_format.repair_envelope(self.e,text))
            self.assertIsNone(world_format.quiet_repair(self.e,text))
        self.retry.return_value = json.dumps(self.base)
        await self.parse({"data":self.base,"other":self.base})
        self.retry.assert_awaited_once()


if __name__ == "__main__":
    unittest.main(argv=[__file__])
