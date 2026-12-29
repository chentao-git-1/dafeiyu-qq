"""Focused offline regression checks; no live messaging, images or model calls."""
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import test_evening_native
from data.plugins.dafeiyu_dialogue import photo_reply
from data.plugins.dafeiyu_natural_chat.main import NaturalChat
from dafeiyu.dialogue.learning import LearningStore
from dafeiyu.dialogue.relationships import RelationshipMemory
from dafeiyu.dialogue.growth import preference_experiences
from dafeiyu.memory.exchanges import ExchangeStore,forget_spec,unresolved_forget,explicit_all
from dafeiyu.memory.owner_days import ORIGIN,OWNER
from dafeiyu.runtime.outbound import OutboundStore
from dafeiyu.world.action_checks import Options,Conditions
from dafeiyu.media.drawing.drawing import optional_field_error
from dafeiyu.media.drawing.works import WorkHistory


def event(mid,words):
    extra={'jingjing_style_prepared':True,'dafeiyu_generation_valid':True}
    return NS(get_extra=extra.get,set_extra=extra.__setitem__,get_sender_id=lambda:OWNER,
              is_private_chat=lambda:True,unified_msg_origin=ORIGIN,message_str=words,
              message_obj=NS(message_id=mid,raw_message={'time':time.time()}))


class Repairs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name).resolve()

    def test_unverified_requests_do_not_erase_and_confirmed_scope_is_preserved(self):
        store=ExchangeStore(self.base/'forget.db')
        other='dafeiyu-qq:GroupMessage:123'
        for user,scope,mid,words in ((OWNER,ORIGIN,'11','渡船'),(OWNER,ORIGIN,'12','落叶'),
                                     (OWNER,other,'13','落叶'),('other',ORIGIN,'14','渡船')):
            self.assertTrue(store.record(user,scope,mid,words,'好',confirmed=True))
        for phrase in ('忘掉所有聊天记录？','删除所有聊天记忆?','你忘掉所有聊天记录了吗？',
                       '他说“忘记所有聊天记录”','忘掉“渡船”这句话？','别删除所有聊天记录',
                       '把那件事忘掉','忘掉所有关于渡船的记录？'):
            with self.subTest(phrase=phrase):
                self.assertEqual(store.observe_forgetting(OWNER,ORIGIN,phrase),0)
                self.assertEqual(store.count(),4)
        self.assertEqual(store.observe_forgetting(OWNER,ORIGIN,'忘掉所有关于渡船的记录'),1)
        self.assertEqual(store.count(),3)
        self.assertFalse(unresolved_forget('把我的全部聊天记录忘掉'))
        self.assertEqual(store.observe_forgetting(OWNER,ORIGIN,'忘掉所有聊天记忆'),1)
        with store.connect() as db:
            self.assertEqual({r[0] for r in db.execute('SELECT message_id FROM exchanges')},{'13','14'})

    def test_scoped_deletion(self):
        for text in ('把那个忘掉吧','把这个忘记','忘掉那件事','删除那个','忘掉刚才那个'):
            self.assertTrue(unresolved_forget(text))
            self.assertIsNone(forget_spec(text))
        self.assertTrue(explicit_all('把我的全部聊天记录忘掉'))
        self.assertFalse(explicit_all('忘掉所有关于渡船的记录'))
        out=OutboundStore(self.base/'outgoing.db')
        for i in (10,11):
            self.assertTrue(out.record(OWNER,'那个话题'+str(i),{'message_id':i},'direct'))
        self.assertEqual(out.forget(OWNER,message_ids=[]),0)
        self.assertEqual(out.forget(OWNER,message_ids=['10']),1)
        with out.connect()as db:self.assertEqual(db.execute('select message_id from outgoing').fetchone()[0],'11')
        store=ExchangeStore(self.base/'pairs.db')
        for i in (10,11):store.record(OWNER,ORIGIN,str(i),'之前的想法','再考虑一下',confirmed=True)
        with store.connect()as db:first=db.execute('select min(id) from exchanges').fetchone()[0]
        self.assertEqual(store.observe_forgetting(OWNER,ORIGIN,'把那个忘掉吧'),0)
        self.assertEqual(store.forget_ids(OWNER,ORIGIN,{first}),1)
        self.assertEqual(store.count(),1)

    async def test_followup_capture_and_delivery(self):
        e=event('11','我想问个事')
        runner=NS(run_context=NS(context=NS(event=e)))
        consume=photo_reply.capture_filter(
            lambda incoming:NS(target_run_id='11',ticket=NS(consumed=incoming.message_obj.message_id=='12')),
            {ORIGIN:runner})
        consume(event('12','先去海鲜排档卖鱼'));consume(event('13','这句另起一轮'))
        self.assertIsNone(consume(event('14','把那个忘掉吧')))
        store=ExchangeStore(self.base/'pairs.db')
        natural=NS(exchange_store=lambda:store,actor=lambda e:OWNER,
                   interaction_store=lambda:NS(record_reply=lambda *a,**k:None),
                   input_snapshot=lambda e:dict(text=e.message_str))
        receipts=[]
        e.set_extra('dafeiyu_confirmed_delivery',receipts)
        for line in ('知道啦','去海鲜排档'):
            receipts.append(dict(kind='reply',text=line,at=time.time()))
            await NaturalChat.remember_delivered_reply(natural,e)
        with store.connect()as db:
            self.assertEqual(db.execute('select human from exchanges').fetchone()[0],'我想问个事\n先去海鲜排档卖鱼')
            self.assertEqual([r[0] for r in db.execute('select mid from exchange_followups')],['12'])
        store.forget_ids(OWNER,ORIGIN,None)
        with store.connect()as db:self.assertEqual(db.execute('select count(*)from exchange_followups').fetchone()[0],0)

    def test_growth_requires_real_same_person_receipts(self):
        s=LearningStore(self.base/'learning.db');m=RelationshipMemory(s)
        human='刚才是我误会了，我想听你讲完'
        source=s.begin(NS(actor=OWNER,origin=ORIGIN,message_id='22',observed_at=time.time()),human)
        item=dict(aspect='trust',view='可以接着解释',context='发生误会时',evidence='我想听你讲完',subject='speaker',modality='direct')
        self.assertFalse(m.commit(source,human,[item],{},'那我继续啦',confirmed=False))
        self.assertFalse(m.commit(source,human,[dict(item,evidence='不在原话中')],{},'那我继续啦',confirmed=True))
        self.assertEqual(len(m.commit(source,human,[item],{},'那我继续啦',confirmed=True)),1)
        self.assertEqual(len(preference_experiences(s,OWNER,ORIGIN)),1)
        self.assertFalse(preference_experiences(s,OWNER,ORIGIN+'2'))
        later=s.begin(NS(actor=OWNER,origin=ORIGIN,message_id='23',observed_at=time.time()),'把那条聊天忘掉')
        s.apply_privacy(later,dict(action='forget_selected',ids=['exchange:34']),{'exchange:34'})
        self.assertEqual(len(m.current(OWNER,ORIGIN)),1)

    def test_world_menu_and_routes(self):
        menu=Options('地里没看见草。\n农家肥：0 袋')
        now=time.time()
        self.assertTrue(menu.validate({'id':'fert-2','count':1},None,now))
        self.assertTrue(menu.validate({'id':'weed'},None,now))
        self.assertTrue(menu.outfit('wear-glow-home+xmas-hat')[1])
        self.assertFalse(menu.outfit('wear-top-black+wear-shoes-white')[1])
        self.assertFalse(Options('农家肥：2 袋').validate({'id':'fert-2','count':1},None,now))
        from datetime import datetime
        from dafeiyu.world.observation import SHANGHAI
        eta=datetime.fromtimestamp(now+400,SHANGHAI).strftime('%H:%M')
        c=Conditions()
        c.success('world_go',dict(by='ebike',place='home'),f'好的。07:41 出发：骑电动车到家，{eta} 到家。',now)
        self.assertTrue(c.check('world_update',dict(outfit='wear-top-black'),now))
        self.assertFalse(c.check('world_update',dict(outfit='wear-top-black'),now+480))
        c=Conditions()
        c.rejected('world_do',dict(id='work'),f'[E_RULE] 浪花汉堡现在人手够了（8/8），最早 {eta} 有人下班',now)
        self.assertTrue(c.check('world_do',dict(id='work'),now))
        self.assertFalse(c.check('world_do',dict(id='task-1'),now))
        c.shift_capacity('同一时间招 8 个，现在 7 个在上班',now+2)
        self.assertFalse(c.check('world_do',dict(id='work'),now+3))

    def test_archive_integrity_and_validation_error(self):
        def schema(field):
            return json.dumps({'detail':[{'loc':['body',field],'type':'extra_forbidden'}]}).encode()
        sent={'quality','response_format'}
        self.assertEqual(optional_field_error(schema('response_format'),sent),'response_format')
        self.assertIsNone(optional_field_error(schema('prompt'),sent))
        self.assertIsNone(optional_field_error(b'{"error":{"code":"policy","param":"quality"}}',sent))
        self.assertIsNone(optional_field_error(b'{}',sent))
        folder=self.base/'images';folder.mkdir()
        work=WorkHistory(folder)
        src=folder/('drawing-'+'a'*32+'.png')
        src.write_bytes(b'archive-fixture'*20)
        epoch=work.begin(OWNER,ORIGIN)
        # The isolated image mounts a 196 MiB tmpfs. Exercise both sides of
        # the reserve check without changing that mount or the production floor.
        with patch('dafeiyu.media.drawing.works.shutil.disk_usage',return_value=NS(free=1024)):
            key=work.record(OWNER,ORIGIN,src,'生活照',epoch,'story_photo')
            self.assertFalse((work.archive/src.name).exists())
        with patch('dafeiyu.media.drawing.works.shutil.disk_usage',return_value=NS(free=4*1024**3)):
            self.assertEqual(work.archive_confirmed(),1)
        src.unlink()
        saved,row=work.resolve(OWNER,ORIGIN,key)
        self.assertEqual(saved.read_bytes(),b'archive-fixture'*20)
        self.assertEqual(work.recent(OWNER,ORIGIN)[0]['id'],key)
        with self.assertRaises(ValueError):work.resolve(OWNER,ORIGIN+'5',key)
        self.assertEqual(work.forget_selected(OWNER,ORIGIN,[key]),1)
        self.assertFalse(saved.exists())


if __name__=='__main__':unittest.main()
