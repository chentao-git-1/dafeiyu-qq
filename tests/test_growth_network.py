"""Offline checks for historical re-linking and private recall. No model, transport or live data."""
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace as NS
import unittest

from dafeiyu.dialogue import growth as g, growth_archive as graph, memory_weave as weave
from dafeiyu.dialogue import owner_recall
from dafeiyu.dialogue.growth_policy import parse_proposal
from dafeiyu.dialogue.self_context import default_character
from dafeiyu.dialogue.contracts import TurnContext
from dafeiyu.dialogue.learning import LearningStore


class Links(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.now=time.time()
        self.store=g.GrowthStore(self.root/'growth.db',lambda:self.now)
        self.rows=g.world_experiences(dict(scope='a'*64,actions=[
            dict(id=g.digest(i),version=1,at=self.now-(6-i)*86400,activity='fishing',
                 outcome='failed' if i==0 else 'completed') for i in range(5)]))
        self.hold=dict(decision='hold',tendency='',when='',counterweight='',target_id='',
                       evidence_ids=[],reason='这些经历还不能说明以后想怎样选择。')
        self.turn=TurnContext(weave.days.OWNER,weave.days.ORIGIN,'dafeiyu-qq','one',self.now-50)

    def test_reconsider_held_with_genuine_new_anchor_without_recount(self):
        self.store.reconcile(g.GLOBAL,self.rows[:4])
        first=self.store.claim(g.GLOBAL)
        self.store.finish(first,self.hold,True)
        self.now+=86500
        self.assertIsNone(self.store.claim(g.GLOBAL))
        self.store.reconcile(g.GLOBAL,self.rows)
        claim=self.store.claim(g.GLOBAL)
        packet=claim['packet']
        fresh=packet['new_evidence_ids']
        self.assertEqual(len(fresh),1)
        old=[r['id'] for r in packet['experiences'] if r['id'] in packet['related_held'][fresh[0]]
             and r['details']['outcome']=='completed']
        change=dict(decision='update',tendency='有空也会想去试试钓鱼',when='自己有兴致时',
                    target_id='',area='兴趣创作',counterweight='没心思时也想做点别的',reason='跨日的几次尝试。',
                    evidence_ids=fresh+old[:2])
        with self.assertRaises(ValueError):parse_proposal(json.dumps(dict(change,evidence_ids=old)),packet)
        with self.assertRaises(ValueError):
            parse_proposal(json.dumps(dict(change,counter_ids=[g.experience_id(self.rows[0])])),packet)
        self.assertTrue(self.store.finish(claim,change,True))
        before=self.store.current(g.GLOBAL)
        for _ in range(2):
            view=graph.materialize(self.store,g.GLOBAL,{})
            self.assertEqual(view['count'],5)
            self.assertEqual(len(view['themes'][0]['supports']),3)
            self.assertFalse(view['themes'][0]['contrasts'])
        self.assertEqual(self.store.current(g.GLOBAL),before)
        self.now+=86410
        self.assertIsNone(self.store.claim(g.GLOBAL))

    def test_world_feelings_exact_scope_and_never_private(self):
        self.store.reconcile(g.GLOBAL,self.rows)
        r=self.rows[-1]
        snap=dict(scope='a'*64,items={r['reference']['action_id']:dict(
            tag='fishing',day=r['day'],tones=['开心'],reflections=[{'outlook':'想换做法'}])})
        current=self.store.current(g.GLOBAL)
        view=graph.materialize(self.store,g.GLOBAL,snap)
        self.assertEqual(len(view['themes'][0]['pauses']),1)
        info=graph.apply_view(current,view)
        private=dict(own_rhythm={'私聊':'个人节奏'})
        for scene in ('world','group'):
            projected=default_character(dict(growth={'global':info,'with_current_person':private}),
                                          channel=scene,topic='钓鱼')
            self.assertNotIn('个人节奏',repr(projected))
            if scene=='world':self.assertIn('想换做法',repr(projected))
        self.assertNotIn('开心',repr(graph.materialize(self.store,g.GLOBAL,dict(snap,scope='b'*64))))
        self.assertFalse(graph.apply_view(dict(current,revision=9),view))

    def test_owner_receipts_and_withdrawal(self):
        pd=self.root/'plugin_data'
        db=LearningStore(pd/'dafeiyu_dialogue/learning.db')
        human='哈哈，我们上次钓鱼那个老梗还记得吗'
        source=db.begin(self.turn,human)
        path=pd/'dafeiyu_natural_chat/interaction.db'
        path.parent.mkdir()
        with sqlite3.connect(path) as c:
            c.executescript('CREATE TABLE exchanges(id,qq,origin,message_id,human,reply,at,confirmed);'
                            'CREATE TABLE owner_highlights(exchange_id,facet,importance);')
            for i,(mid,sent) in enumerate([('one',1),('fake',0),('fishworld_1',1)]):
                c.execute('INSERT INTO exchanges VALUES(?,?,?,?,?,?,?,?)',
                        (i,self.turn.actor,self.turn.origin,mid,human,'哈哈，浮漂比我更淡定。',self.now-60,sent))
        c.close()
        scope=graph.OWNER_SCOPE
        self.store.reconcile(scope,[],self.turn.actor,self.turn.origin)
        view=graph.build_private(self.store,self.root,db,None)
        self.assertEqual(view['index']['styles']['玩笑']['samples'],1)
        plugin=NS(_growth_views={scope:view},growth_enabled=lambda:True)
        self.assertTrue(graph.private_signals(plugin,self.turn,0))
        self.assertFalse(graph.private_signals(plugin,self.turn,1))
        self.assertFalse(graph.private_signals(plugin,NS(is_group=True),0))
        row=dict(owner=self.turn.actor,origin=self.turn.origin,id='exchange:0')
        claim=dict(kind='memory',span='浮漂',evidence_ids=[row['id']])
        graph.trace(self.store,source,0,dict(memory=[row]),[claim],'最后说的别的事')
        with self.store.db() as c:
            self.assertEqual(c.execute('SELECT cited FROM growth_recalls').fetchone()[0],'[]')
            self.assertNotIn(human,c.execute('SELECT body FROM growth_network').fetchone()[0])
        self.store.forget(self.turn.actor)
        with self.store.db() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM growth_network').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT count(*) FROM growth_recalls').fetchone()[0],0)

    def test_archived_memory_requires_live_unmerged_source(self):
        p=self.root/'long.db'
        with sqlite3.connect(p) as c:
            c.execute('CREATE TABLE memories(id TEXT,user_id,session_id,visibility,content,type,scope_id,merged_into,created_at,updated_at)')
            c.execute("INSERT INTO memories VALUES('a',?,?,'private','雨天一起画的那朵小花','daily','',NULL,?,?)",
                      (self.turn.actor,self.turn.origin,self.now-500*86400,self.now-500*86400))
        c.close()
        def offered():
            return owner_recall.revalidate(self.root,self.turn,{'long_term:a'},self.now,memory_path=p)
        self.assertIn('long_term:a',offered())
        with sqlite3.connect(p) as c:c.execute("UPDATE memories SET merged_into='b'")
        c.close()
        self.assertFalse(offered())


if __name__=='__main__':unittest.main(argv=['test_growth_network'])
