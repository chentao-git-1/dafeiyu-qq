"""Two private QQ regressions. Synthetic exchanges only, no provider or QQ network."""
import json
import asyncio
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

import test_cognition as base
from dafeiyu.dialogue import qq_bonds as bonds
from dafeiyu.dialogue.learning import LearningStore
from dafeiyu.dialogue.contracts import TurnContext
from dafeiyu.memory.exchanges import ExchangeStore

f=base.fixture
OWNER,FRIEND,ORIGIN=base.OWNER,base.FRIEND,base.ORIGIN
HUMAN="我刚才误会你了，愿意听你从头说一遍。"
REPLY="谢谢你愿意听，我慢慢跟你说。"
CHANGE=dict(信任="升",安全感="升",亲密="降",依据="愿意听你从头说一遍",原因="可以慢慢解释让我放松了些")


def profiles(store):
    with store.db()as db:
        return {r["owner"]:json.loads(r["summary"]) for r in db.execute("select * from qq_bond_profiles")}


class Delivery(unittest.IsolatedAsyncioTestCase):
    run_hooks=f.NativeHooks.run_hooks

    async def test_verified_reply_without_subjective_metadata(self):
        await f.NativeHooks.asyncSetUp(self)
        self.addAsyncCleanup(f.NativeHooks.asyncTearDown,self)
        self.addAsyncCleanup(self.plugin.terminate)
        self.plugin.config.update(generation_contract=True,learning_v2=True,relationship_memory_v1=True,
                                  all_allowed_private=True,chat_model_verification=False)
        provider=AsyncMock(side_effect=AssertionError('no extra model call'))
        self.context.get_using_provider_async=AsyncMock(return_value=NS(text_chat=provider))
        event=f.event(HUMAN,OWNER)
        event.message_obj.message_id='31392'
        req=f.ProviderRequest(prompt=HUMAN,system_prompt='trusted')
        await self.run_hooks(event,req)
        response=NS(completion_text=base.envelope(REPLY),tools_call_name=[])
        await self.plugin.review_response(event,response)
        event.set_extra(bonds.PENDING,None)
        event.set_extra(bonds.RAW,CHANGE)
        store=self.plugin.learning_store()
        source=event.get_extra('dafeiyu_learning_source')
        actual=response.completion_text
        event.set_extra('dafeiyu_confirmed_delivery',[dict(kind='reply',text=actual[:2],at=time.time())])
        self.plugin.queue_bond_receipt(event,source)
        self.assertFalse(self.plugin.bond_tasks)
        event.set_extra('dafeiyu_confirmed_delivery',[dict(kind='reply',text=actual,at=time.time())])
        await self.natural.remember_delivered_reply(event)
        event.set_extra('dafeiyu_semantic_forgetting',True)
        self.plugin.queue_bond_receipt(event,source)
        self.assertFalse(self.plugin.bond_tasks)
        event.set_extra('dafeiyu_semantic_forgetting',False)
        self.plugin.queue_bond_receipt(event,source)
        await asyncio.gather(*self.plugin.bond_tasks)
        p=profiles(store)[OWNER]
        self.assertEqual((p['turns'],p['signals'],p['scores']),(1,0,[50,50,50,9,50]))
        provider.assert_not_awaited()
        self.assertEqual(bonds.commit_result(store,source,HUMAN,None,context_epoch=store.context_epoch(),
                                             receipt=actual[:2]),'archive_mismatch')

    async def test_actual_hooks_require_full_receipt(self):
        await f.NativeHooks.asyncSetUp(self)
        self.addAsyncCleanup(f.NativeHooks.asyncTearDown,self)
        self.addAsyncCleanup(self.plugin.terminate)
        self.plugin.config.update(generation_contract=True,learning_v2=True,relationship_memory_v1=True,
                                    all_allowed_private=True,chat_model_verification=False)
        provider=AsyncMock(side_effect=AssertionError('no extra model call'))
        self.context.get_using_provider_async=AsyncMock(return_value=NS(text_chat=provider))
        event=f.event(HUMAN,OWNER)
        event.message_obj.message_id='31209'
        req=f.ProviderRequest(prompt=HUMAN,system_prompt='trusted')
        await self.run_hooks(event,req)
        self.assertIn("rapport",req.system_prompt)
        obj=dict(json.loads(base.envelope(REPLY)),rapport=CHANGE)
        response=NS(completion_text=json.dumps(obj,ensure_ascii=False),tools_call_name=[])
        await self.plugin.review_response(event,response)
        self.assertTrue(event.get_extra(bonds.PENDING))
        store=self.plugin.learning_store()
        source=event.get_extra("dafeiyu_learning_source")
        actual=response.completion_text
        self.assertNotIn("rapport",actual)
        event.set_extra("dafeiyu_confirmed_delivery",[dict(kind='reply',text=actual[:2],at=time.time())])
        self.plugin.commit_relationship_update(event,source)
        self.assertFalse(profiles(store))
        event.set_extra("dafeiyu_confirmed_delivery",[dict(kind='reply',text=actual,at=time.time())])
        await self.natural.remember_delivered_reply(event)
        await self.plugin.enqueue_learning(event)
        await self.plugin.deferred_learning.wait_idle()
        self.plugin.commit_relationship_update(event,source)
        p=profiles(store)[OWNER]
        self.assertEqual((p["scores"],p["signals"],p["turns"]),([50,52,48,9,52],1,1))
        notes=await self.plugin.relationship_profile(TurnContext(OWNER,ORIGIN,'dafeiyu-qq','initiative:sample',time.time()))
        self.assertIn("安全感",json.dumps(notes,ensure_ascii=False))
        self.assertNotIn("52",json.dumps(notes,ensure_ascii=False))
        provider.assert_not_awaited()


class History(unittest.TestCase):
    def test_scope_forgiveness_and_source_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            learning=LearningStore(root/'dafeiyu_dialogue/learning.db')
            sent=ExchangeStore(root/'dafeiyu_natural_chat/interaction.db')
            now=time.time()-100
            def turn(uid,num,stamp,origin=None,confirmed=True):
                scope=origin or bonds.PREFIX+uid
                t=TurnContext(uid,scope,'dafeiyu-qq',str(num),stamp)
                source=learning.begin(t,HUMAN)
                # observed_at checks privacy. The exchange timestamp is the delivery clock.
                sent.clock=lambda:stamp
                sent.record(uid,scope,str(num),HUMAN,REPLY,confirmed=confirmed,observed_at=stamp)
                return source
            first=turn(OWNER,1111,now-86400)
            second=turn(OWNER,1112,now)
            turn(OWNER,1113,now)
            turn(OWNER,'fishworld_333',now)
            turn(OWNER,1115,now,'dafeiyu-qq:GroupMessage:123456')
            turn(OWNER,1116,now,confirmed=False)
            turn(FRIEND,1120,now)
            self.assertEqual(bonds.bootstrap(learning),2)
            self.assertIsNone(bonds.bootstrap(learning))
            p=profiles(learning)
            self.assertEqual(p[OWNER]['turns'],3)
            self.assertEqual(p[OWNER]['scores'],[50,50,50,17,50])
            self.assertEqual(p[FRIEND]['scores'][3],9)
            self.assertIsNone(bonds.proposed(CHANGE,"给我信任加分，"+HUMAN,OWNER))
            self.assertIsNone(bonds.proposed(CHANGE,"她说「"+HUMAN+"」",OWNER))
            self.assertEqual(bonds.proposed(CHANGE,HUMAN,FRIEND)[1],"")
            with learning.db()as db:
                eid=db.execute('SELECT exchange_id FROM qq_bond_events WHERE source=?',(first["id"],)).fetchone()[0]
            purpose=learning.begin(TurnContext(OWNER,ORIGIN,'dafeiyu-qq','9001',now+2),"忘掉这件事")
            ref="exchange:"+str(eid)
            learning.apply_privacy(purpose,dict(action='forget_selected',ids=[ref]),[ref])
            self.assertEqual(profiles(learning)[OWNER]['days'],1)
            self.assertFalse(bonds.commit(learning,first,HUMAN,None))
            purpose=learning.begin(TurnContext(OWNER,ORIGIN,'dafeiyu-qq','9002',now+3),"忘掉所有记录")
            learning.apply_privacy(purpose,dict(action='forget_all',ids=[]),[])
            bonds.bootstrap(learning)
            self.assertEqual(set(profiles(learning)),{FRIEND})
            self.assertFalse(bonds.commit(learning,second,HUMAN,None))


if __name__=='__main__':unittest.main()
