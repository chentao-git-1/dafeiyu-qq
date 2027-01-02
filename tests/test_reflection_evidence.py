"""Synthetic receipts, SQLite and the actual idle review. No live accounts or providers."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

import test_personality_growth as fixtures
from data.plugins.astrbot_plugin_fishworld import commitments, promise_progress
from data.plugins.astrbot_plugin_fishworld.main import FishWorldPlugin
from data.plugins.dafeiyu_dialogue.growth_lifecycle import GrowthLifecycle
from dafeiyu.dialogue import growth as g
from dafeiyu.dialogue.learning import LearningStore

f=fixtures.f
DAY=86400
PLAN='同轮口头约定（仅核对进度，不作成长依据）'


def hold(refs,**details):
    return dict(decision='hold',tendency='',when='',counterweight='',target_id='',evidence_ids=[],
                reason='先不下定论。',reflection=dict(evidence_ids=refs,**details))


class Reflection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now=time.time()-12*DAY
        self.app=app=GrowthLifecycle()
        app.root=Path(tmp.name)
        self.store=app._growth=g.GrowthStore(app.root/'growth.db',lambda:self.now)
        self.learning=LearningStore(app.root/'learning.db',lambda:self.now)
        app.learning_store=lambda:self.learning
        app.growth_enabled=lambda:True
        app.feature=lambda name:name=='learning_v2'
        app.growth_lock=asyncio.Lock()
        app.review_stats={'personality_growth_evaluation_failed':0}
        app.natural=lambda:NS(actor_owner=lambda:f.OWNER)
        self.fish=object.__new__(FishWorldPlugin)
        self.fish.config={}
        self.fish.storage_error=False
        self.fish.watch_key_matches=lambda:True
        self.state=dict(key_hash='e'*64,binding=dict(umo=f.ORIGIN,sender_id=f.OWNER,session_id=f.OWNER,
            platform_id='dafeiyu-qq',self_id=f.BOT,message_type='FriendMessage',group_id=''))
        self.fish.store=NS(data=self.state)
        app.context=NS(get_registered_star=lambda n:NS(activated=True,star_cls=self.fish)
            if n=='astrbot_plugin_fishworld' else None,get_using_provider_async=AsyncMock(return_value=object()))
        self.actions=[]
        self.fish.growth_world_actions=lambda:dict(scope='b'*64,actions=self.actions)
        self.packets=[]
        self.decide=lambda p:hold(p['new_evidence_ids'][:1],next_time='下次试试先看结尾。')
        async def text_chat(**kwargs):
            self.assertIsNone(kwargs['func_tool'])
            packet=json.loads(kwargs['prompt'])
            self.packets.append(packet)
            value={'accepted':True,'reason':'核对通过。'} if 'proposal' in packet else self.decide(packet)
            return NS(completion_text=json.dumps(value,ensure_ascii=False))
        app.metered_provider=lambda *_:NS(text_chat=text_chat)

    def action(self,at,outcome='completed',activity='reading'):
        self.actions.append(dict(id=g.digest(len(self.actions)),activity=activity,outcome=outcome,version=1,at=at))

    def notes(self):
        with self.store.db() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT note FROM growth_insights ORDER BY at')]

    async def first(self):
        for age in (3,2,1):self.action(self.now-age*DAY)
        self.assertEqual(await self.app.review_growth(),0)
        self.assertEqual(len(self.notes()),1)
        self.assertTrue(await self.app.refresh_network())
        self.assertIn('下次试试先看结尾',repr((await self.app.growth_profile())['global']))

    async def test_old_context_cannot_be_booked_again_after_restart_or_new_unrelated_material(self):
        await self.first()
        previous=self.packets[0]['new_evidence_ids'][:1]
        self.now+=DAY+1
        self.app._growth=self.store=g.GrowthStore(self.store.path,lambda:self.now)
        await self.app.review_growth()
        self.assertEqual(len(self.packets),1)
        for age in (2,1,0):self.action(self.now-age*DAY,activity='exercise')
        self.decide=lambda _:hold(previous,next_time='把旧想法重说一遍。')
        await self.app.review_growth()
        self.assertEqual(len(self.packets),2)
        self.assertEqual(len(self.notes()),1)
        self.assertEqual(self.store.status()['global_unreviewed'],0)

    async def test_change_of_mind_without_replacement_retires_the_suggestion_not_its_history(self):
        await self.first()
        earlier=await self.app.growth_profile()
        self.now+=DAY+1
        self.action(self.now-1,'interrupted')
        self.decide=lambda p:hold(p['new_evidence_ids'],changed_mind='中途停下的原因还不清楚。')
        await self.app.review_growth()
        self.assertIn('下次试试先看结尾',repr(self.packets[-1]['上次想法（只供对照）']))
        self.assertNotIn('下次试试先看结尾',repr(await self.app.growth_profile()))
        self.assertIn('下次试试先看结尾',repr(earlier))
        await self.app.refresh_network()
        self.assertNotIn('下次试试先看结尾',repr(await self.app.growth_profile()))
        self.assertEqual(len(self.notes()),2)
        self.assertFalse(self.store.current(g.GLOBAL)['tendencies'])
        self.now+=DAY+1
        self.action(self.now-1)
        await self.app.review_growth()
        prior=self.packets[-1]['上次想法（只供对照）']['读书']
        self.assertIn('changed_mind',prior)
        self.assertNotIn('next_time',prior)
        self.assertEqual(prior['所据结果'],['中断'])

    async def test_replacement_stays_optional_and_only_on_its_own_topic(self):
        await self.first()
        self.now+=DAY+1
        self.action(self.now-60,'failed')
        self.decide=lambda p:hold(p['new_evidence_ids'],changed_mind='这次没读成。',next_time='想改试短篇。')
        await self.app.review_growth()
        await self.app.refresh_network()
        profile=await self.app.growth_profile()
        self.assertIn('想改试短篇',repr(profile))
        self.assertNotIn('下次试试先看结尾',repr(profile))
        self.assertFalse(profile['global']['tendencies'])
        self.now+=DAY+1
        await self.app.review_growth()
        self.assertEqual((len(self.packets),len(self.notes())),(2,2))

    async def test_active_counterexample_does_not_repeat_an_old_suggestion(self):
        await self.first()
        prior=self.packets[0]['new_evidence_ids'][0]
        self.now+=3*DAY+1
        for age in (2,1,0):self.action(self.now-age*DAY)
        self.decide=lambda p:dict(fixtures.proposal({'packet':p}),counter_ids=[prior],
            tendency='有时喜欢顺着章节慢慢读',when='有空读书时',counterweight='也会跳着看',reason='几次选择有所不同。')
        self.assertEqual(await self.app.review_growth(),1)
        await self.app.refresh_network()
        self.assertNotIn('下次试试先看结尾',repr(await self.app.growth_profile()))
        self.now+=DAY+1
        self.action(self.now)
        await self.app.sync_growth()
        claim=self.store.claim(g.GLOBAL)
        self.assertNotIn('下次试试先看结尾',repr(claim['packet']))
        self.assertIn('下次试试先看结尾',repr(self.notes()))

    async def test_unknown_or_conflicting_results_are_not_completion(self):
        self.action(self.now-3*DAY)
        self.action(self.now-2*DAY)
        self.action(self.now-DAY,'unknown')
        self.action(self.now-100)
        self.actions.append(dict(self.actions[-1],outcome='failed'))
        await self.app.review_growth()
        self.assertFalse(self.packets)
        self.assertFalse(self.notes())

    def private(self,owner=f.OWNER):
        for i in range(3):
            when=self.now-(4-i)*DAY
            turn=replace(f.identity(owner),message_id='synthetic-'+str(i),observed_at=when)
            human='我看书时喜欢留意细节。'
            source=self.learning.begin(turn,human)
            item=dict(kind='preference',summary='读书时留意细节',condition='看书时',evidence='喜欢留意细节',
                      subject='speaker',modality='direct',retention='persistent',status='active',event_day='',
                      supersedes='',expected_version=0)
            self.assertTrue(self.learning.commit(source,human,[item],{},confirmed=True))
        scope=g.relation(owner,turn.origin)
        self.store.epoch(scope,owner,turn.origin)
        return scope

    def promise(self,mid='synthetic-1'):
        when=self.now-3*DAY+2
        event=f.event('合成输入')
        event.message_obj.message_id=mid
        epoch=self.learning.context_epoch()
        offer=dict(binding=self.state['binding'],key_hash=self.state['key_hash'],epoch=epoch,observed_at=when-1)
        for key,value in dict(fishworld_intent_offer=offer,fishworld_intent_eligible=True,
                dafeiyu_generation_valid=True,dafeiyu_context_epoch=epoch,
                dafeiyu_confirmed_delivery=[dict(kind='reply',text='我会去钓两竿。',at=when)]).items():
            event.set_extra(key,value)
        self.assertTrue(commitments.remember(self.state,event,when))
        return next(iter(self.state[commitments.KEY]['plans'].values()))

    def cast(self,at):
        item=dict(t=int(at*1000),kind='done',text='钓鱼结束了')
        changed=promise_progress.receive(self.state,[item],self.now)
        if changed:self.state[commitments.KEY]=changed
        return bool(changed)

    async def test_same_turn_outstanding_step_is_context_only(self):
        scope=self.private()
        plan=self.promise()
        self.assertEqual(await self.app.review_growth(),0)
        packet=self.packets[0]
        self.assertEqual(packet[PLAN],{packet['new_evidence_ids'][1]:['未见完成回执']})
        for private in (plan['id'],plan['source']['turn'],'合成输入','钓两竿','synthetic-1'):
            self.assertNotIn(private,repr(packet))
        self.assertNotIn(PLAN,repr(self.notes()))
        self.assertFalse(self.store.current(scope)['tendencies'])
        self.now+=DAY+1
        await self.app.review_growth()
        self.assertEqual(len(self.packets),1)

    async def test_receipt_during_review_cannot_leave_an_obsolete_conclusion(self):
        scope=self.private()
        self.promise()
        self.assertTrue(self.cast(self.now-240))
        self.assertFalse(self.cast(self.now-240))
        def complete(p):
            self.assertTrue(self.cast(self.now-120))
            return fixtures.proposal({'packet':p})
        self.decide=complete
        self.assertEqual(await self.app.review_growth(),0)
        self.assertEqual(list(self.packets[0][PLAN].values()),[['部分有回执']])
        self.assertFalse(self.store.current(scope)['tendencies'])
        self.assertFalse(self.notes())
        self.now+=DAY+1
        await self.app.review_growth()
        self.assertEqual(len(self.packets),2)

    async def test_other_turn_other_person_and_global_never_inherit_owner_plan(self):
        self.private(f.FRIEND)
        self.private()
        self.promise('other-turn')
        for age in (3,2,1):self.action(self.now-age*DAY)
        await self.app.review_growth()
        await self.app.review_growth()
        self.now+=DAY+1
        await self.app.review_growth()
        self.assertEqual(len(self.packets),3)
        self.assertTrue(all(PLAN not in packet for packet in self.packets))

    async def test_enough_and_skipped_are_not_full_completion(self):
        self.private()
        self.promise()
        self.assertTrue(self.cast(self.now-300))
        data=self.state[commitments.KEY]
        plan=next(iter(data['plans'].values()))
        self.assertTrue(promise_progress.review(data,{plan['id']:commitments.key(plan)},
            dict(id=plan['id'],op='enough',step=1),self.now-80))
        self.promise('synthetic-0')
        last=list(data['plans'].values())[-1]
        self.assertTrue(promise_progress.review(data,{last['id']:commitments.key(last)},
            dict(id=last['id'],op='drop'),self.now-50))
        await self.app.review_growth()
        self.assertCountEqual(list(self.packets[0][PLAN].values()),[['部分完成后自行收尾'],['已放下']])

    async def test_no_receipt_cannot_be_written_up_as_fulfillment(self):
        self.private()
        plan=self.promise()
        plan['steps'][0].update(status='done',count=2,updated=self.now-20)
        plan['proofs']=['']
        self.decide=lambda p:hold(p['new_evidence_ids'][1:2],finding='我已经兑现了那次承诺。',next_time='以后也照做。')
        await self.app.review_growth()
        self.assertEqual(list(self.packets[0][PLAN].values()),[['结果未核实']])
        self.assertNotIn('已经兑现',repr(self.notes()))
        self.assertNotIn('以后也照做',repr(self.notes()))

    async def test_receipts_confirm_a_plan_but_never_grant_an_extra_experience(self):
        self.private()
        self.promise()
        self.assertTrue(self.cast(self.now-300))
        self.assertTrue(self.cast(self.now-100))
        self.decide=lambda p:hold(p['new_evidence_ids'][1:2],finding='我已经兑现了那次承诺。')
        await self.app.review_growth()
        self.assertEqual(list(self.packets[0][PLAN].values()),[['有完成回执']])
        self.assertIn('已经兑现',repr(self.notes()))
        self.assertEqual(self.store.status()['experiences'],3)
        self.assertEqual(len(self.packets),1)

    async def test_privacy_clock_change_withholds_even_an_exact_turn(self):
        self.private()
        self.promise()
        with self.learning.db() as db:
            db.execute('UPDATE context_privacy_clock SET epoch=epoch+1')
        await self.app.review_growth()
        self.assertNotIn(PLAN,self.packets[0])

    async def test_open_plan_is_not_failure_and_can_be_reconsidered(self):
        self.private()
        self.promise()
        self.decide=lambda p:hold(p['new_evidence_ids'][1:2],changed_mind='还不能确定是否已兑现承诺。')
        await self.app.review_growth()
        self.assertIn('还不能确定',repr(self.notes()))
        self.assertEqual(len(self.packets),1)


if __name__=='__main__':unittest.main(argv=[__file__])
