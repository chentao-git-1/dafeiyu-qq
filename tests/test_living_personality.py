"""Minimal offline checks of a character in conversation, initiative and the city."""
import copy
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock

import test_personality_growth as fixtures
from astrbot_plugin_fishworld import growth_actions as fish, self_mood
from astrbot_plugin_fishworld.core import fingerprint
from astrbot_plugin_fishworld.heartbeat_scheduler import growth_section
from dafeiyu.dialogue.context_builder import compose
from dafeiyu.dialogue.growth import GLOBAL,GrowthStore,feeling_context,world_experiences
from dafeiyu.dialogue.self_context import default_character
from dafeiyu.initiative.spontaneous_policy import choose_initiative


def profile():
    first=dict(tendency='把自然现象里能核实的部分弄明白',when='解释一个现象',counterweight='仍有疑问可以保留')
    second=dict(tendency='留意钟楼和日常作息的联系',when='写钟楼和旧物',counterweight='不编机械原理')
    return {'global':dict(version=22,tendencies=[first,second]),'with_current_person':dict(version=1,
            tendencies=[dict(tendency='私下的专属偏好',when='同一私聊',counterweight='不外传')])}


class Chat(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=fixtures.Integration.asyncSetUp
    asyncTearDown=fixtures.Integration.asyncTearDown
    run_hooks=fixtures.Integration.run_hooks
    ready=fixtures.Integration.ready

    async def test_ordinary_turn_receives_dispositions_with_no_extra_generation(self):
        self.plugin.config.update(personality_growth_v1=True,generation_contract=True,all_allowed_private=True)
        event,_=await self.ready('聊聊旧物吧')
        self.plugin.growth_profile=AsyncMock(return_value=profile())
        req=fixtures.f.ProviderRequest(prompt=event.message_str,system_prompt='角色卡')
        await self.run_hooks(event,req)
        value=event.get_extra('dafeiyu_dialogue_evidence')['character']['growth']
        self.assertEqual(len(value['global']['tendencies']),2)
        self.assertIn('私下的专属偏好',str(value['with_current_person']))
        self.assertIn('留意钟楼和日常作息的联系',req.system_prompt)
        self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited()
        event.send.assert_not_awaited()


class Personality(unittest.IsolatedAsyncioTestCase):
    async def test_subject_selection_and_world_scope(self):
        p=profile()
        empty=dict(candidate_id='',text='',source_quote='',reason='暂时不聊',related_message_ids=[],activity_day='')
        client=NS(text_chat=AsyncMock(return_value=NS(completion_text=json.dumps(empty))))
        candidates=[dict(id='a',kind='life',note='钟楼钟声'),dict(id='b',kind='life',note='买菜')]
        self.assertEqual(await choose_initiative(client,candidates,[],[],'2026-12-23',growth=p),(None,''))
        packet=json.loads(client.text_chat.call_args.kwargs['prompt'])
        self.assertEqual(len(packet['character_growth']['global']['tendencies']),2)
        self.assertEqual(packet['candidates'],candidates)
        client.text_chat.assert_awaited_once()
        dialogue=NS(growth_enabled=lambda:True,growth_profile=AsyncMock(return_value=p))
        context=NS(get_registered_star=lambda _:NS(activated=True,star_cls=dialogue))
        city=await growth_section(context,'海边')
        self.assertIn('留意钟楼',city)
        self.assertIn('不编机械原理',city)
        self.assertNotIn('私下的专属偏好',city)
        self.assertNotIn('with_current_person',str(default_character({'growth':p},channel='group')))

    def test_history_budget_and_large_bank(self):
        p=profile()
        for i in range(35):
            p['global']['tendencies'].append(dict(tendency='别的兴趣'+str(i),when='随笔',counterweight='有疑问可以停下'))
        before=copy.deepcopy(p)
        active=default_character({'growth':p},channel='chat',topic='聊聊钟楼')
        self.assertIn('留意钟楼',str(active))
        self.assertEqual(sum(active['growth']['global']['areas'].values()),37)
        self.assertEqual(p,before)
        turn=fixtures.f.identity()
        memories=[NS(visible_to=lambda _:True,data=lambda i=i:dict(id=i,text='历史内容'*6),kind='fact') for i in range(120)]
        snapshot=NS(items=memories,unavailable=[])
        def built(character):
            return compose('base',turn,snapshot,'钟楼',character=character,ranked=memories,budget=12000,contract=True)
        base=built({});after=built(active)
        self.assertEqual(len(after.evidence['memory']),120)
        self.assertEqual(after.evidence['memory'],base.evidence['memory'])

    def test_fifth_trait_revision_retirement_and_reversible_history(self):
        now=time.time()
        with tempfile.TemporaryDirectory() as path:
            store=GrowthStore(Path(path)/'growth.db',clock=lambda:now)
            all_rows=[]
            for i in range(7):
                rows=fixtures.observations(at=now-5*86400)
                for r in rows:r['episode']=str(i)+'-'+r['episode']
                all_rows+=rows
                store.reconcile(GLOBAL,all_rows)
                claim=store.claim(GLOBAL)
                proposal=fixtures.proposal(claim)
                proposal.update(tendency='写作倾向'+str(i),area='兴趣创作')
                if i>=5:proposal['target_id']=first
                if i==6:
                    proposal.update(decision='retire',tendency='',when='',counterweight='',reason='多次明确修正了原有写作取舍')
                self.assertTrue(store.finish(claim,proposal,True))
                if i==0:first=store.current(GLOBAL)['tendencies'][0]['id']
                if i==5:
                    self.assertEqual(len(store.current(GLOBAL)['tendencies']),5)
                    self.assertEqual(store.current(GLOBAL)['tendencies'][-1]['id'],first)
                now+=86460
            self.assertEqual(len(store.current(GLOBAL)['tendencies']),4)
            self.assertEqual(store.history(GLOBAL)[0]['action'],'retired')
            self.assertEqual(store.rollback(GLOBAL,7,5),8)
            self.assertEqual(len(store.current(GLOBAL)['tendencies']),5)
            self.assertEqual(store.history(GLOBAL)[-1]['version'],1)

    def test_known_reactions_age_without_promoting_unverified_feelings(self):
        now=time.time()
        state=dict(binding=dict(group_id='',umo='p:FriendMessage:1',sender_id='1',session_id='1',
                                self_id='x',platform_id='p',message_type='FriendMessage'),key_hash='a'*64)
        state['growth_actions']=fish.bound_ledger(state,now-12*86400)
        viewer=self_mood.audience(state['binding']['umo'])
        for i in (2,1,0):
            at=now-i*86400
            item=dict(t=int(at*1000),text='钓鱼：没钓到鱼',kind='done')
            row=dict(id=fingerprint(item),item=item)
            state['growth_actions']=fish.collect(state,[item],at)
            links=fish.notification_links([row])
            self.assertFalse(fish.notification_links([dict(row,item=dict(item,**{'from':'鱼友'}))]))
            entry=dict(source=next(iter(links)),scope=viewer,at=at,tone='失落',cause={'kind':'event','text':'测试引文'},
                       strength=4,span='短')
            state['self_mood']={'feelings':[entry]}
            before=fish.public_view(state,now)
            self_report=dict(entry,motive='好奇',outlook='想换做法') if i else dict(entry,motive='私聊的任意文字')
            state['growth_actions']=fish.with_feelings(state,[entry,dict(entry,tone='生气',cause={'kind':'chat'})],links,now,[self_report])
            self.assertEqual(before,fish.public_view(state,now))
        snapshot=fish.reflections(state,now)
        self.assertNotIn('测试引文',str(snapshot))
        self.assertNotIn('生气',str(snapshot))
        self.assertNotIn('私聊的任意文字',str(snapshot))
        view=feeling_context(snapshot,now)
        self.assertIn('失落',str(view['current_feelings']))
        self.assertEqual(len(view['recent_feelings']),2)
        self.assertEqual(feeling_context(fish.reflections(state,now+10*86400),now+10*86400),{})
        with tempfile.TemporaryDirectory() as path:
            store=GrowthStore(Path(path)/'growth.db')
            store.reconcile(GLOBAL,world_experiences(fish.public_view(state,now),now))
            claim=store.claim(GLOBAL)
            store.review_feelings(claim,snapshot)
            self.assertEqual(len(claim['packet']['new_evidence_ids']),3)
            self.assertTrue(all(r['details']['felt']==['失落'] for r in claim['packet']['experiences']))
            self.assertEqual(sum('想换做法' in str(r['details']) for r in claim['packet']['experiences']),2)
            with self.assertRaises(ValueError):store.review_feelings(claim,{},verify=True)
        state['key_hash']='b'*64
        self.assertEqual(fish.reflections(state,now),{})

    def test_only_matching_autonomous_receipt_can_supply_a_feeling(self):
        extra=dict(fishworld_heartbeat_admitted=True)
        event=NS(get_extra=extra.get,set_extra=extra.__setitem__)
        raw='消息已送到。'
        extra['dafeiyu_self_mood_turn']={'sources':{'world_say:1':('a'*24,12,raw),'chat':('b'*24,12,'私聊')}}
        fish.offer_receipt(event,'world_say',raw,'conversation',12000)
        self.assertEqual(set(fish.feeling_links(event)),{'a'*24})
        extra['fishworld_manual_wake']=True
        self.assertFalse(fish.feeling_links(event))
        extra['fishworld_manual_wake']=False
        fish.offer_receipt(event,'world_say',raw,'conversation',13000)
        self.assertFalse(fish.feeling_links(event))


if __name__=='__main__':unittest.main(argv=[__file__])
