"""Targeted offline checks for queued preparation, expression learning and recall traces."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import time
import unittest
from collections import Counter

from dafeiyu.dialogue import growth as g, growth_archive as links, memory_weave as voice, prompt_cache as pc
from dafeiyu.dialogue.contracts import TurnContext, MemoryItem
from dafeiyu.dialogue.indexes import SourceIndex


class Rhythm(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)
        self.turn=TurnContext(voice.days.OWNER,voice.days.ORIGIN,'dafeiyu-qq','abc',time.time())

    def test_context_is_human_and_learned_from_actual_differences(self):
        normal=Counter({'分句回应':80,'简短回应':21,'带点玩笑':4})
        play=Counter({'分句回应':7,'带点玩笑':7})
        styles=voice.rhythms_for({'随聊':normal,'玩笑':play},{'随聊':{1,2},'玩笑':{1,2}},Counter({'随聊':100,'玩笑':9}))
        data={'styles':styles}
        chosen=voice.conversation_voice(data,[{'主人原话':'哈哈，逗你的','听澜当时的回复':'吃完饭啦'}])
        self.assertEqual(chosen['场合'],'玩笑')
        self.assertEqual(chosen['以往自己的表达'][0],'带点玩笑')
        self.assertFalse(voice.conversation_voice(data,[{'听澜当时的回复':'哈哈'}]))
        self.assertFalse(voice.conversation_voice(data,[]))

    def test_waiting_preview_is_revocable(self):
        store=SourceIndex(self.path/'i.db')
        def row(k,body):
            return MemoryItem(k,self.turn.actor,self.turn.origin,'session','daily',body,time.time(),'long_term_record')
        first=row('a','钓鱼时的见闻')
        rows=[first,row('b','海边的一天')]
        store.sync(self.turn,rows)
        expected=store.rank(self.turn,'钓鱼',rows)
        hits=[]
        preview=store.preview(self.turn,'钓鱼',rows)
        def check(values):
            return store.sync_and_rank(self.turn,'钓鱼',values,preview=preview,on_hit=lambda:hits.append(1))
        self.assertEqual(check(rows),expected)
        self.assertEqual(check([row('a','游泳'),rows[1]]),[])
        self.assertEqual(check([rows[1]]),[])
        self.assertEqual(hits,[1])

    def test_media_in_current_packet_only(self):
        raw='\n【本会话可用图片】'+json.dumps({'recent':[{'id':'photo-X'}]},ensure_ascii=False)
        req=NS(_dafeiyu_private_media=(raw,))
        messages=[dict(role='system',content='bound'+raw+'\n画图政策'),dict(role='user',content='原话')]
        pc.project_turn_data(messages,'bound',private_input=('原话',None),private_chat=True,
                             private_request=req,cache_window=True)
        self.assertEqual('bound\n画图政策',messages[0]['content'][:len('bound\n画图政策')])
        self.assertNotIn('photo-X',messages[0]['content'])
        self.assertIn('photo-X',messages[-1]['content'])
        self.assertTrue(messages[-1]['content'].endswith('原话'))
        self.assertEqual(pc._private_media('bound'+raw+'覆盖',req),('bound'+raw+'覆盖',[]))
        pair=dict(owner=self.turn.actor,origin=self.turn.origin)
        rows=[dict(pair,id=k,version=i,condition='今天') for i,k in enumerate(('a','b'),1)]
        fact=pc._private_facts(rows)
        self.assertEqual([dict(fact['每条记录的共同归属'],**r) for r in fact['记录']],rows)

    def test_delivered_sources_bound_to_owner_and_epoch(self):
        db=g.GrowthStore(self.path/'g.db')
        origin=self.turn.origin;actor=self.turn.actor
        db.reconcile(links.OWNER_SCOPE,[],actor,origin)
        source=dict(id='s',owner=actor,origin=origin,at=time.time(),mid='x')
        rows=[dict(owner=actor,origin=origin,id=k,source=s,text='私人内容',recorded_at=source['at'])
              for k,s in [('life:a','world_completion'),('sent_world:2','confirmed_sent_words'),
                          ('sent_work:drawing-a','delivered_work'),('life:b','wrong_source')]]
        rows.append(dict(rows[0],id='life:c',owner='other'))
        claims=[dict(kind='memory',span='看过',evidence_ids=['life:a','sent_work:drawing-a'])]
        for _ in range(2):links.trace(db,source,4,{'memory':rows},claims,'看过了')
        with db.db()as c:
            trace=c.execute('SELECT offered,cited FROM growth_recalls').fetchone()
            self.assertEqual((len(json.loads(trace[0])),len(json.loads(trace[1]))),(3,2))
            proof=list(c.execute('SELECT * FROM growth_recall_sources'))
            self.assertEqual(len(proof),3)
            self.assertNotIn('私人内容',repr([tuple(r) for r in proof]))
        db.forget(actor)
        with db.db()as c:
            self.assertEqual(c.execute('select count(*) from growth_recall_sources').fetchone()[0],0)


if __name__=='__main__':
    unittest.main(argv=[__file__])
