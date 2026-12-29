"""Small regressions for loss of sources, trial outcomes and review retries."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import time
import unittest

import test_personality_growth as fixtures
from data.plugins.dafeiyu_dialogue.growth_lifecycle import GrowthLifecycle
from data.plugins.astrbot_plugin_fishworld import growth_actions as fish
from dafeiyu.dialogue.growth import GLOBAL,GrowthStore,world_experiences


class Recovery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.now=time.time()
        self.db=GrowthStore(self.root/'growth.db',clock=lambda:self.now)
        self.app=GrowthLifecycle()
        self.app.root=self.root
        self.app._growth=self.db
        self.app.context=NS(get_registered_star=lambda name:NS(activated=False,star_cls=None))
        self.app._world_growth_lock=asyncio.Lock()

    async def test_disabled_archive_read_unavailable_and_resume(self):
        life=fixtures.seed_works(self.root/'plugin_data/dafeiyu_life')
        await self.app.sync_growth()
        claim=self.db.claim(GLOBAL)
        self.assertTrue(self.db.finish(claim,fixtures.proposal(claim),True))
        before=self.db.current(GLOBAL)
        self.assertEqual((await self.app.sync_growth())['tendencies'],before['tendencies'])
        other=self.root/'not-mounted'
        life.path.rename(other)
        self.assertFalse((await self.app.sync_growth())['tendencies'])
        self.assertEqual(self.db.current(GLOBAL),before)
        other.rename(life.path)
        self.assertEqual((await self.app.sync_growth())['tendencies'],before['tendencies'])
        file=next((life.root/'works').glob('*.json'))
        file.write_bytes(b'{}')
        self.assertFalse((await self.app.sync_growth())['tendencies'])
        self.assertEqual(self.db.audit_history(GLOBAL)[0]['event'],'source_removed')

    def test_failure_does_not_consume_the_same_evidence(self):
        self.db.reconcile(GLOBAL,fixtures.observations())
        claim=self.db.claim(GLOBAL)
        self.db.finish(claim,error='TimeoutError')
        self.assertIsNone(self.db.claim(GLOBAL))
        self.now+=1801
        retry=self.db.claim(GLOBAL)
        self.assertEqual(claim['packet']['new_evidence_ids'],retry['packet']['new_evidence_ids'])
        self.assertTrue(self.db.finish(retry,fixtures.proposal(retry),True))
        self.now+=86410
        self.assertIsNone(self.db.claim(GLOBAL))
        self.assertEqual([x['event'] for x in self.db.audit_history(GLOBAL)],['applied','failed'])

    def test_native_notifications_keep_outcomes_and_no_private_material(self):
        for text,expected in [
            ("洗碗：碗筷都洗干净了，手还是湿的","housework"),("在瑜伽垫上做瑜伽：肩膀转了几圈","yoga"),
            ("洗碗没做完就停了","housework:interrupted"),("你主动放弃了钓鱼","fishing:abandoned"),
            ("钓鱼：还没等到鱼咬钩就收回了竿","fishing:interrupted"),
            ("钓鱼：浮漂动了，收竿时钩上空空的","fishing:failed"),
            ("钓鱼：钓上来一条黑鲷（得到 1 条黑鲷）","fishing"),
            ("下班了：在汉堡店打零工（08:00–10:00），处理了 3 件活","shift"),
            ("做好了：清汤挂面，味道很好","cooking"),("开始：做瑜伽",None)]:
            item=dict(kind="done",t=int(self.now*1000),text=text,wake=True)
            self.assertEqual(fish.activity(item),expected,text)
            for extra in ({"from":"其他人"},{"sender":"其他人"},{"wake":"yes"},{"kind":"message"}):
                self.assertIsNone(fish.activity({**item,**extra}))
        self.assertEqual(fish.activity(dict(kind="arrive",text="到达：图书馆。天晴",wake=False)),"visit_library")
        self.assertIsNone(fish.activity(dict(kind='done',text='朋友说：洗碗结束了')))

    def test_confirmations_only_and_attempts_not_counted_as_completed(self):
        speech="已说出。\n你邀请她跟你结伴出去逛：等她答复。"
        self.assertEqual(fish.receipt_action("world_say",{"invite":True},speech),"invitation")
        self.assertEqual(fish.receipt_action("world_say",{},speech),"conversation")
        self.assertEqual(fish.historical_action("给 2 号畦浇了水。"),"garden")
        state=dict(binding=dict(group_id="",umo="p:FriendMessage:11",sender_id="11",session_id="11",self_id="x",
                                platform_id="p",message_type="FriendMessage"),key_hash="c"*64)
        start=self.now-86400*5
        state["growth_actions"]=fish.bound_ledger(state,start)
        for tool,args,text,expected in [
            ("world_do",{"id":"seed-spinach"},"好的，你在 2 号畦种下了菠菜。","planting"),
            ("world_do",{"id":"water"},"好的，你给 2 畦地浇了水。","garden"),
            ("world_do",{"id":"task-1"},"好的，你帮他处理了这件活。","shift_task"),
            ("world_say",{"fish":"#111","text":"私密内容"},"消息已送到。","conversation"),
            ("world_say",{},"[E_RULE] 消息没发出",None),
            ("world_go",{"by":"walk"},"好的。出发：去往书店。",None),
            ("world_do",{"id":"work"},"好的，你开始工作。",None)]:
            tag=fish.receipt_action(tool,args,text)
            self.assertEqual(tag,expected)
            if tag:self.assertTrue(fish.add_result(state,tag,int(self.now*1000)))
        self.assertFalse(fish.add_result(state,'conversation',int(self.now*1000)))
        self.assertNotIn('私密内容',json.dumps(state,ensure_ascii=False))
        stamp=int((self.now-86400)*1000)
        state['growth_actions']['history_days']={fish.day_at(stamp/1000):{'fishing:failed':stamp,'reading':stamp}}
        self.assertEqual(len(fish.action_rows(state,fish.scope_for(state),self.now)),4)
        rows=world_experiences(fish.public_view(state,self.now),self.now)
        self.assertEqual(len(rows),6)
        miss=next(r for r in rows if r['payload']['outcome']=='failed')
        self.assertEqual(miss['reference']['source'],'world_history')
        self.assertNotIn('completed_at',miss['reference'])

    def test_same_day_outcome_variants_are_not_independent_habits(self):
        rows=[dict(at=self.now-age,activity='fishing',version=1,id=str(idx)*64,outcome=out)
              for idx,(age,out) in enumerate([(0,'failed'),(0,'completed'),(3*86400,'abandoned')])]
        self.db.reconcile(GLOBAL,world_experiences(dict(scope="d"*64,actions=rows),self.now))
        self.assertIsNone(self.db.claim(GLOBAL))

    def test_more_than_twelve_versions_are_preserved_and_can_roll_back(self):
        rows=[]
        for i in range(14):
            extra=fixtures.observations(at=self.now-86400*4)
            for r in extra:r['episode']=str(i)+'-'+r['episode']
            rows+=extra
            self.db.reconcile(GLOBAL,rows)
            c=self.db.claim(GLOBAL)
            suggestion=fixtures.proposal(c)
            if i:suggestion['target_id']=c['packet']['current']['tendencies'][0]['id']
            self.assertTrue(self.db.finish(c,suggestion,True))
            self.now+=86410
        self.assertEqual(self.db.status()['applied_versions'],14)
        self.assertEqual(self.db.rollback(GLOBAL,14,1),15)
        self.assertEqual(self.db.audit_history(GLOBAL)[0]['event'],'rollback')


if __name__=='__main__':unittest.main(argv=[__file__])
