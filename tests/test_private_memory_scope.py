"""Only synthetic messages and disposable databases, without a provider or transport."""
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import time
import unittest

from dafeiyu.dialogue.catalog import MemoryCatalog
from dafeiyu.dialogue.contracts import MemoryItem, TurnContext
from dafeiyu.dialogue.indexes import SourceIndex
from dafeiyu.dialogue.learning import LearningStore
from dafeiyu.memory.exchanges import ExchangeStore
from dafeiyu.memory.state import Episodes
from dafeiyu.runtime.outbound import OutboundStore
from 长期记忆系统.core.scope import scope_for_event, using_scope, write_visibility
from 长期记忆系统.core.scoped_database import ScopedMemoryDatabase


A,B='850000001','850000002'
PRIVATE='dafeiyu-qq:FriendMessage:'
GROUP='dafeiyu-qq:GroupMessage:850000010'


def turn(uid,origin):
    return TurnContext(uid,origin,'dafeiyu-qq','101',time.time())


def scope(uid,origin,words=''):
    return using_scope(scope_for_event(NS(get_sender_id=lambda:uid,unified_msg_origin=origin,message_str=words)))


class PrivateMemory(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.data=self.root/'plugin_data'

    async def test_legacy_scopes_public_opt_in_and_corrections(self):
        db=ScopedMemoryDatabase(str(self.root/'mem.db'))
        await db.initialize()
        self.addAsyncCleanup(db.close)
        private,_=await db.add_memory(A,'同文',session_id=PRIVATE+A)
        await db._conn.execute("UPDATE memories SET visibility='shared',scope_id='dafeiyu-qq:shared'")
        await db._conn.commit()
        with scope(A,GROUP):
            self.assertIsNone(await db.get(private))
            grouped,_=await db.add_memory(A,'同文',session_id=GROUP)
            self.assertNotEqual(private,grouped)
        with scope(A,PRIVATE+A):
            with self.assertRaises(ValueError),write_visibility('public'):
                await db.add_memory(A,'未授权')
            with write_visibility('shared'):
                legacy,_=await db.add_memory(A,'旧工具调用')
        with scope(A,PRIVATE+A,'公开记住：公开内容'),write_visibility('public'):
            public,_=await db.add_memory(A,'公开内容')
            with self.assertRaises(ValueError):await db.add_memory(A,'扩大授权')
        await db.close()
        await db.initialize()
        await db.initialize()
        catalog=MemoryCatalog(self.root,Path(db._db_path))
        for uid,origin,expected in ((B,PRIVATE+B,{public}),(B,GROUP,{grouped,public}),
                                    (A,PRIVATE+A,{private,legacy,public})):
            with scope(uid,origin):
                self.assertEqual({x['id'] for x in await db.recall_candidates(uid)},expected)
                self.assertEqual({x['id'] for x in await db.search(uid)},expected)
            self.assertEqual({x.id for x in catalog.read(turn(uid,origin),time.time()+1).items},
                             {'long_term:'+str(mid) for mid in expected})
        with scope(A,PRIVATE+A):
            await db.correct(public,'本人更正的新内容')
        with scope(B,PRIVATE+B):
            self.assertFalse(await db.recall_candidates(B))
        with scope(A,GROUP):
            self.assertEqual(await db.clear(A),1)
        with scope(A,PRIVATE+A):
            self.assertEqual((await db.get(private))['content'],'同文')

    def test_learning_episodes_and_index_require_the_original_source(self):
        learner=LearningStore(self.data/'dafeiyu_dialogue/learning.db')
        source=learner.begin(turn(A,PRIVATE+A),'星桥预约')
        item=dict(kind='fact',summary='星桥预约',evidence='星桥预约',subject='speaker',modality='direct',
                  retention='persistent',status='active',condition='',event_day='',supersedes='',expected_version=0)
        self.assertTrue(learner.commit(source,'星桥预约',[item],{},confirmed=True))
        with learner.db() as db:db.execute("UPDATE learned SET visibility='shared'")
        episodes=Episodes(self.data/'dafeiyu_natural_chat/episodes.db')
        episodes.save(A,PRIVATE+A,'101','我正在准备面试','event','面试','我正在准备面试')
        self.assertFalse(episodes.search(origin=GROUP))
        self.assertFalse(learner.current(A,GROUP))
        catalog=MemoryCatalog(self.root)
        self.assertEqual(len(catalog.read(turn(A,PRIVATE+A),time.time()+1).items),2)
        other=turn(B,PRIVATE+B)
        self.assertFalse(catalog.read(other,time.time()+1).items)
        old=MemoryItem('legacy',A,PRIVATE+A,'shared','fact','星桥预约',time.time(),'human_evidence','dafeiyu-qq:shared')
        self.assertFalse(SourceIndex(self.root/'index.db').sync(other,[old]))

    def test_confirmed_history_survives_limits_and_explicit_forgetting_still_works(self):
        now=time.time()
        path=self.data/'dafeiyu_natural_chat/interaction.db'
        store=ExchangeStore(path)
        with store.connect() as db:
            db.executemany("INSERT INTO exchanges(qq,origin,message_id,human,reply,at,confirmed) VALUES(?,?,?,?,?,?,1)",
                           [(A,PRIVATE+A,str(i),'问题','回答',now-200*86400) for i in range(1,2102)])
            db.execute("INSERT INTO qq_transcripts VALUES(1,'fixture',?,?, '问题','问题补充','fixture','fixture')",
                       (now-200*86400,now))
        self.assertFalse(store.record(A,PRIVATE+A,'1','问题','未送达的补充',append=True,confirmed=False))
        store.record(A,PRIVATE+A,'2201','未确认','不能召回')
        store.record(A,GROUP,'2202','群内提问','群内回答',confirmed=True)
        store.record(A,PRIVATE+A,'2203','新问题','新答案',confirmed=True)
        store.prune(True)
        with store.connect() as db:
            self.assertTrue(db.execute("SELECT 1 FROM qq_transcripts").fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM exchanges WHERE qq=? AND origin=? AND confirmed=1",
                                       (A,PRIVATE+A)).fetchone()[0],2102)
        snap=MemoryCatalog(self.root).read(turn(A,PRIVATE+A),time.time()+1)
        self.assertEqual(len(snap.items),1)
        self.assertIn('新问题',snap.items[0].text)
        self.assertEqual(store.forget_ids(A,PRIVATE+A,[1]),1)
        with store.connect() as db:self.assertFalse(db.execute("SELECT 1 FROM qq_transcripts").fetchone())
        out=OutboundStore(self.root/'outgoing.db')
        with out.connect() as db:
            db.executemany("INSERT INTO outgoing VALUES(?,?,?,?,?,?)",
                           [(A,str(i),now-100*86400,'外发','active','private_api')for i in range(1,5002)])
            db.execute("INSERT INTO wire_share_receipts VALUES(?,?,?,?)",(A,'test','1',now-100*86400))
        self.assertTrue(out.record(A,'新消息',{'message_id':5002}))
        self.assertEqual(out.status()['retained_records'],5002)
        self.assertEqual(out.forget(A,message_ids=['1']),1)
        self.assertFalse(out.record(A,'不可恢复',{'message_id':1}))
        with out.connect() as db:self.assertFalse(db.execute('SELECT 1 FROM wire_share_receipts').fetchone())


if __name__=='__main__':unittest.main(argv=['private_memory'])
