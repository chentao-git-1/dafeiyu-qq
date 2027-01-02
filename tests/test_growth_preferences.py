"""Synthetic receipts, actual review store and heartbeat prompt. No external services."""
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

import test_world_growth_lifecycle as rig
from astrbot_plugin_fishworld.heartbeat_scheduler import growth_section
from dafeiyu.dialogue import growth as g, growth_archive, growth_links, growth_policy


def proposal(ids,**changes):
    value=dict(decision='update',target_id='',tendency='空闲时想留一段时间读书',
               when='手边有书又有空时',counterweight='有别的打算也可以先放下',
               evidence_ids=ids,reason='在不同日子读过书，也有过不同选择。')
    return dict(value,**changes)


class PreferenceReview(unittest.IsolatedAsyncioTestCase):
    setUp=rig.WorldGrowth.setUp
    star=rig.WorldGrowth.star
    read=rig.WorldGrowth.read

    def action(self,index,activity='reading',outcome='completed'):
        return dict(rig.action(index,self.now-(80-index)*86400,activity),outcome=outcome)

    def packet(self,*actions):
        rows=g.world_experiences(dict(self.snapshot,actions=list(actions)),self.now)
        self.store.reconcile(g.GLOBAL,rows)
        return self.store.claim(g.GLOBAL)['packet']

    def test_attempts_are_context_not_support_or_retirement(self):
        packet=self.packet(self.action(1),self.action(2),self.action(3,'reading','failed'),
                           self.action(4,'reading','interrupted'))
        ids=packet['new_evidence_ids']
        packet['current']['tendencies']=[dict(id='old',tendency='慢慢读书')]
        for bad in ids[2:]:
            for change in (proposal([*ids[:2],bad]),
                           proposal([*ids[:2],bad],decision='retire',target_id='old',
                                    tendency='',when='',counterweight='')):
                with self.subTest(decision=change['decision'],id=bad):
                    with self.assertRaises(ValueError):
                        growth_policy.parse_proposal(json.dumps(change),packet)

    def test_another_outcome_on_one_occasion_cannot_also_be_the_exception(self):
        other=dict(self.action(3,'reading','abandoned'),id=g.digest('same-day'))
        packet=self.packet(self.action(1),self.action(2),self.action(3),other)
        ids=[r['id'] for r in packet['experiences'] if r['details']['outcome']=='completed']
        counter=list(set(packet['new_evidence_ids'])-set(ids))
        with self.assertRaises(ValueError):
            growth_policy.parse_proposal(json.dumps(proposal(ids,counter_ids=counter)),packet)

    def test_a_personal_impression_cannot_replace_confirmed_feedback(self):
        rows=[dict(id=str(n),episode='message-'+str(n),day=g.day(self.now-n*86400),
                   at=self.now-n*86400,details=dict(kind='confirmed_interaction_preference',
                   summary='希望先听自己的想法',condition='交流阅读感受时')) for n in range(4)]
        packet=dict(scope='relationship',current=dict(tendencies=[]),experiences=rows,
                    new_evidence_ids=[r['id'] for r in rows])
        rows[3]['details']=dict(kind='subjective_relationship_view',summary='猜想对方也爱看书')
        valid=proposal(['0','1','2'],tendency='聊书时先说自己的感受')
        self.assertEqual(growth_policy.parse_proposal(json.dumps(valid),packet),valid)
        for change in (dict(valid,evidence_ids=['0','1','3']),dict(valid,counter_ids=['3'])):
            with self.assertRaises(ValueError):
                growth_policy.parse_proposal(json.dumps(change),packet)

    def test_a_report_or_an_unfinished_project_cannot_become_an_exception(self):
        packet=self.packet(*(self.action(i) for i in (1,2,3,4)))
        ids=packet['new_evidence_ids']
        contrast=next(r for r in packet['experiences'] if r['id']==ids[-1])
        for detail in (dict(nature='noticed_public_wording',excerpt='小路弯成一个问号'),
                       dict(nature='reported_by_peer',activity='reading',outcome='completed'),
                       dict(activity='reading',outcome='not_completed')):
            contrast['details']=detail
            for change in (proposal(ids[1:]),proposal(ids[:3],counter_ids=ids[3:])):
                with self.subTest(detail=detail):
                    with self.assertRaises(ValueError):
                        growth_policy.parse_proposal(json.dumps(change),packet)

    def test_reserving_context_never_counts_an_exception_toward_the_minimum(self):
        rows=[dict(row,id=g.experience_id(row),payload=json.dumps(row['payload'])) for row in
              g.world_experiences(dict(self.snapshot,actions=[self.action(i) for i in range(34)]),self.now)]
        fresh=rows[-1:]
        held={r['id'] for r in rows[:-1]}
        for reserve,expected in ((0,31),(1,30),(31,2)):
            past,links=growth_links.review_context(rows,fresh,held,31,reserve=reserve)
            self.assertEqual(len(past),expected)
            self.assertEqual(set(links[fresh[0]['id']]),{r['id'] for r in past})
            self.assertTrue(growth_links.independent(fresh+past))
        past,_=growth_links.review_context(rows,fresh,{rows[0]['id']},31,reserve=31)
        self.assertFalse(growth_links.independent(fresh+past))

    async def test_weak_new_anchor_is_held_once_without_spending_a_second_call(self):
        self.snapshot['actions']=[self.action(i) for i in range(3)]
        await self.app.sync_growth()
        first=self.store.claim(g.GLOBAL)
        self.store.finish(first,proposal([],decision='hold',tendency='',when='',counterweight='',reason=''),True)
        self.now+=86401
        self.snapshot['actions'].append(self.action(4,'reading','failed'))
        async def suggest(**kwargs):
            packet=json.loads(kwargs['prompt'])
            fresh=packet['new_evidence_ids']
            self.assertEqual([r['id'] for r in packet['experiences'] if r.get('context_only')],fresh)
            ids=fresh+first['packet']['new_evidence_ids'][:2]
            return NS(completion_text=json.dumps(proposal(ids)))
        model=AsyncMock(side_effect=suggest)
        self.app.metered_provider=lambda *args:NS(text_chat=model)
        self.assertEqual(await self.app.review_growth(),0)
        self.assertEqual(model.await_count,1)
        self.assertEqual(self.store.status()['reviews'],{'held':2})
        self.assertFalse(self.store.history(g.GLOBAL))
        self.now+=86401
        self.assertIsNone(self.store.claim(g.GLOBAL))
        self.snapshot['actions'].append(self.action(6))
        await self.app.sync_growth()
        later=self.store.claim(g.GLOBAL)
        packet=later['packet']
        fresh=packet['new_evidence_ids']
        self.assertEqual(len(fresh),1)
        self.assertEqual(set(packet['related_held'][fresh[0]]),set(first['packet']['new_evidence_ids']))
        update=proposal(fresh+packet['related_held'][fresh[0]][:2])
        self.assertTrue(self.store.finish(later,update,True))
        self.assertFalse(self.store.finish(later,update,True))
        self.assertEqual(len(self.store.history(g.GLOBAL)),1)

    def test_prior_exception_is_not_support_even_with_a_full_set_of_held_cases(self):
        rows=[self.action(i) for i in (1,2,3)]+[self.action(4,'reading','abandoned')]
        def claim():
            self.store.reconcile(g.GLOBAL,g.world_experiences(dict(self.snapshot,actions=rows),self.now))
            return self.store.claim(g.GLOBAL)
        first=claim()
        ids=first['packet']['new_evidence_ids']
        self.store.finish(first,proposal(ids[:3],counter_ids=ids[3:]),True)
        self.now+=86401
        rows.extend(self.action(i,'reading','completed' if i%2 else 'failed') for i in range(6,38))
        self.store.finish(claim(),proposal([],decision='hold',tendency='',when='',counterweight='',reason=''),True)
        self.now+=86401
        rows.append(self.action(39))
        packet=claim()['packet']
        by_id={r['id']:r for r in packet['experiences']}
        self.assertIn(ids[3],by_id)
        self.assertEqual(len(by_id),g.REVIEW_SIZE)
        fresh=packet['new_evidence_ids']
        held=packet['related_held'][fresh[0]]
        self.assertNotIn(ids[3],held)
        self.assertTrue(all(by_id[key]['details']['outcome']=='completed' for key in held))
        valid=proposal(fresh+held[:2],target_id=packet['current']['tendencies'][0]['id'],
                       tendency='有兴致时再读一段',counter_ids=ids[3:])
        self.assertEqual(growth_policy.parse_proposal(json.dumps(valid),packet),valid)
        with self.assertRaises(ValueError):
            growth_policy.parse_proposal(json.dumps(proposal(fresh+[ids[3],held[0]])),packet)

    async def test_counterexample_survives_unrelated_context_and_revises_the_live_prompt(self):
        self.snapshot['actions']=[self.action(i) for i in (1,2,3)]+[self.action(4,'reading','abandoned')]
        ctx=NS(get_registered_star=lambda name:NS(activated=True,star_cls=self.app))
        calls=[]
        async def review(**kwargs):
            packet=json.loads(kwargs['prompt'])
            calls.append(packet)
            if 'proposal' in packet:
                return NS(completion_text=json.dumps(dict(accepted=True,reason='依据与例外各有出处')))
            target=packet['current']['tendencies']
            counters=[r['id'] for r in packet['experiences'] if r['details']['outcome']=='abandoned']
            support=[r['id'] for r in packet['experiences'] if r['id'] in packet['new_evidence_ids']
                     and r['details']['outcome']=='completed']
            change=proposal(support,counter_ids=counters)
            if target:
                change.update(target_id=target[0]['id'],tendency='更愿意分几次读',
                              counterweight='想换件事时合上书，有兴致也可以接着读')
            return NS(completion_text=json.dumps(change))
        self.app.metered_provider=lambda *args:NS(text_chat=review)
        self.assertEqual(await self.app.review_growth(),1)
        initial=self.store.current(g.GLOBAL)['tendencies'][0]
        counter=initial['counter_ids'][0]
        self.assertIn(initial['tendency'],await growth_section(ctx,'读书'))
        self.assertEqual(len(calls),2)
        self.now+=86401
        self.snapshot['actions'].extend(self.action(i,'laundry') for i in range(6,38))
        await self.app.sync_growth()
        batch=self.store.claim(g.GLOBAL)
        self.store.finish(batch,proposal([],decision='hold',tendency='',when='',counterweight='',reason=''),True)
        self.now+=86401
        self.snapshot['actions'].extend(self.action(i) for i in (39,40,41))
        self.assertEqual(await self.app.review_growth(),1)
        self.assertEqual(len(calls),4)
        packet=calls[2]
        self.assertLessEqual(len(packet['experiences']),g.REVIEW_SIZE)
        self.assertNotIn(counter,packet['new_evidence_ids'])
        self.assertIn(counter,[r['id'] for r in packet['experiences']])
        self.assertEqual(calls[3]['proposal']['counter_ids'],[counter])
        history=self.store.history(g.GLOBAL)
        self.assertEqual([r['version'] for r in history],[2,1])
        self.assertEqual(history[1]['tendencies'][0],initial)
        revised=history[0]['tendencies'][0]
        self.assertEqual(revised['id'],initial['id'])
        self.assertEqual(revised['counter_ids'],[counter])
        self.assertNotIn(counter,revised['evidence_ids'])
        self.app._growth_views={g.GLOBAL:growth_archive.materialize(self.store,g.GLOBAL,{})}
        prompt=await growth_section(ctx,'读书')
        self.assertIn(revised['tendency'],prompt)
        self.assertIn(revised['counterweight'],prompt)
        self.assertIn('例外',prompt)
        self.assertNotIn(initial['tendency'],prompt)
        self.assertNotIn(counter,prompt)
        self.now+=86401
        self.snapshot['actions']*=2
        self.app._growth=self.store=g.GrowthStore(self.store.path,clock=lambda:self.now)
        self.assertEqual(await self.app.review_growth(),0)
        self.assertEqual(self.store.history(g.GLOBAL),history)
        self.assertEqual(len(calls),4)
        self.snapshot['actions']=[r for r in self.snapshot['actions'] if r['outcome']!='abandoned']
        after=await growth_section(ctx,'读书')
        self.assertNotIn(revised['tendency'],after)
        self.assertNotIn('例外',after)
        self.assertFalse(self.store.current(g.GLOBAL)['tendencies'])
        self.assertEqual(len(calls),4)


if __name__=='__main__':unittest.main(argv=[__file__])
