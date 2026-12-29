"""Offline album checks. No QQ, fish-world or model connections."""
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import test_evening_native
from data.plugins.dafeiyu_dialogue import album, living
from dafeiyu.life.personal import OWNER, ORIGIN, Journal
from dafeiyu.life.photo_album import matching,old_claim
from dafeiyu.media.drawing.works import WorkHistory
from dafeiyu.initiative.spontaneous_policy import choose_initiative
from dafeiyu.initiative.spontaneous_store import InitiativeStore, initiative_signals


class AlbumTiming(unittest.TestCase):
    def test_own_share_keeps_schedule_but_independent_events_can_wake(self):
        now = [time.time()]
        with tempfile.TemporaryDirectory() as folder:
            def open_store():
                return InitiativeStore(Path(folder)/'proactive.db', clock=lambda:now[0],
                                       config={'allow_repeated_shares_without_reply':True})
            store = open_store()
            photo = {'kind':'album','id':'one'}
            work = {'kind':'life','id':'work','completed_at':now[0]-3600}
            def claim(*candidates):
                day,slot=store.due()
                inputs=initiative_signals(candidates,[],{}, {},day)
                return store.claim_evaluation(day,slot,store.epoch(),signals=inputs)
            day,slot=store.due()
            self.assertTrue(claim(work,photo))
            store.finish_evaluation(day,slot,'selected',25)
            chosen=store.status()['next_consideration_at']
            self.assertTrue(store.reserve(day,slot,'album:one','album',store.epoch()))
            self.assertTrue(store.begin_send(day,slot,store.epoch(),'那天的晚霞',reply_mode='share',minutes=25))
            self.assertTrue(store.confirm_dispatch(f'ordinary:{day}:{slot}',1234,now[0]))
            store.observe_outgoing()
            store=open_store()
            now[0]+=78
            another=dict(photo,id='two')
            older=dict(work,id='older')
            self.assertFalse(claim(another,older))
            self.assertEqual(store.status()['next_consideration_at'],chosen)
            now[0]=chosen
            day,slot=store.due()
            self.assertTrue(claim(another))
            store.finish_evaluation(day,slot,'no_action',30)
            now[0]+=80
            day,slot=store.due()
            self.assertTrue(claim(another,dict(work,id='new',completed_at=now[0]-6)))
            store.finish_evaluation(day,slot,'no_action',30)
            now[0]+=82
            self.assertTrue(store.observe_incoming('a-real-message',now[0]))
            self.assertTrue(claim(another))
            self.assertEqual(store.status()['last_consideration_trigger'],'incoming')


class AlbumTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name).resolve()
        book=Journal(root)
        book.db.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(book.db.parent/'learning.db'))as db:
            db.executescript("""CREATE TABLE context_privacy_clock(id INTEGER,epoch INTEGER);
               INSERT INTO context_privacy_clock VALUES (1,7);
               CREATE TABLE privacy_barriers(platform TEXT,at REAL);""")
        book.ready=True
        book.data['epoch']=7
        images=book.folder/'astrbot_plugin_dafeiyu_draw/images'
        images.mkdir(parents=True)
        self.hist=WorkHistory(images)
        self.at=time.time()-18*86400
        self.hist.clock=lambda:self.at
        src=images/('drawing-'+'a'*32+'.png')
        src.write_bytes(b'private photo fixture')
        self.ident=self.hist.record(OWNER,ORIGIN,src,'蓝色外套 海边黄昏',presentation='story_photo')
        nat=book.folder/'dafeiyu_natural_chat/interaction.db'
        nat.parent.mkdir()
        with closing(sqlite3.connect(nat))as db,db:
            db.executescript("""CREATE TABLE exchanges(id INTEGER,qq TEXT,origin TEXT,at REAL,confirmed INTEGER,
                message_id TEXT,human TEXT,reply TEXT);CREATE TABLE qq_transcripts(exchange_id INTEGER,complete TEXT);""")
            db.executemany("INSERT INTO exchanges VALUES(?,?,?,?,1,'1',?,?)",
                [(1,'other',ORIGIN+'9',self.at,'绝不能出现','绝不能复制'),(2,OWNER,ORIGIN,self.at+2,'晚霞真好看','嗯，我还在海边')])
        day=album.local(self.at).date().isoformat()
        diary=book.folder/'dafeiyu_life/diaries'/(day+'.json')
        diary.parent.mkdir(parents=True)
        diary.write_text(json.dumps(dict(date=day,created_at=self.at,text='我今天去海边看晚霞了。')),encoding='utf8')
        with closing(sqlite3.connect(book.db.parent/'personality_growth.db'))as db,db:
            db.execute('CREATE TABLE growth_experiences(scope TEXT,at REAL,day TEXT,payload TEXT)')
            db.execute("INSERT INTO growth_experiences VALUES ('global',?,?,?)",(self.at,day,json.dumps({'reflection':'我喜欢海边的灯光'})))
        self.sent=[]
        self.views=[]
        async def describe(**kw):
            self.views.append(kw)
            return NS(completion_text='{"summary":"海边黄昏，有一件蓝色外套"}')
        async def send(peer,body):
            self.sent.append(peer)
            return {'message_id':str(900+len(self.sent))}if not self.uncertain else True
        self.uncertain=False
        context=NS(get_config=lambda peer:{'provider_settings':{'default_image_caption_provider_id':'fixture'},
                    'platform_settings':{'id_whitelist':[ORIGIN]}},send_message=send,get_provider_by_id=lambda _:NS(text_chat=describe))
        plugin=NS(context=context,personal_tasks=set(),personal_book=book,current_dialogue=lambda:plugin,
                  metered_provider=lambda p,*a,**k:p,_growth_busy=lambda:False)
        self.album=plugin.memory_album=album.MemoryAlbum(plugin,book)
        self.plugin=plugin
        self.patch=patch('dafeiyu.media.photo_memory.image_material',return_value=('fixture',b'preview',(32,32)))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        await self.album.start()
        self.addCleanup(self.album.stop)

    async def settle(self):
        async with asyncio.timeout(5):
            while self.plugin.personal_tasks:
                await asyncio.gather(*tuple(self.plugin.personal_tasks))
                await asyncio.sleep(0)

    async def test_owner_choice_uses_only_confirmed_material_and_real_receipts(self):
        day=album.local(time.time()).date().isoformat()
        candidates,ctx=await self.album.suggestions(day,8,'晚霞',{'world':{'current':{'text':'海边'}}},[])
        self.assertEqual(len(candidates),1)
        source=candidates[0]
        self.assertTrue(await self.album.valid_source(source))
        packet=json.dumps(source,ensure_ascii=False)
        for clue in ('晚霞真好看','我今天去海边看晚霞了','我喜欢海边的灯光'):self.assertIn(clue,packet)
        self.assertNotIn('绝不能出现',packet)
        async def author(**kwargs):
            choice=dict(candidate_id=source['id'],text='又想起那天的海风了',source_quote=source['note'],
                        reason='回忆',related_message_ids=[],activity_day=source['day'],await_reply=False,
                        album={'action':'share','image_id':self.ident})
            return NS(completion_text=json.dumps(choice,ensure_ascii=False))
        current,body=await choose_initiative(NS(text_chat=author),candidates,[],[],day,album=ctx)
        picked=self.album.initiative_choice(ctx,current,'ordinary:test')
        self.assertIsNotNone(picked)
        await self.settle()
        self.assertFalse(self.sent)
        self.assertEqual(len(self.views),1)
        self.assertNotIn('晚霞真好看',str(self.views))
        self.assertEqual(self.views[0]['request_max_retries'],1)
        self.album.initiative_sent(picked,'ordinary:test',body)
        self.album.initiative_sent(picked,'ordinary:test',body)
        await self.settle()
        self.assertEqual(self.sent,[ORIGIN])
        self.assertEqual(self.album.last_delivery['state'],'sent')
        timing={}
        choices,_=await self.album.suggestions(day,9,'晚霞',timing,[])
        self.assertEqual(choices[0]['photo']['image_id'],self.ident)
        self.assertEqual(timing['最近给爸爸分享过的旧照'][0]['成功重发次数'],1)
        self.uncertain=True
        self.album.initiative_sent(picked,'ordinary:another',body)
        await self.settle()
        self.assertEqual(self.sent,[ORIGIN,ORIGIN])
        row=self.album.store.get(self.ident,7)
        self.assertEqual(row['shares'],1)
        self.assertTrue(row['pending'])
        self.assertIn('外套',row['visual'])
        self.assertTrue(old_claim('这张是刚刚拍的','原图'))
        self.assertFalse(old_claim('刚翻到以前拍的照片','原图'))

    async def test_world_can_look_quietly_but_cannot_address_other_sessions(self):
        ctx={'auto':True,'source':'life:case','epoch':7,'human':'','closing':False}
        values={'fishworld_wake_id':'demo','dafeiyu_generation_contract':True,'dafeiyu_world_activity':{'auto':True},
                'dafeiyu_world_choice':{'share':'quiet'},living.TURN:ctx}
        event=NS(unified_msg_origin=ORIGIN,is_private_chat=lambda:True,get_sender_id=lambda:OWNER,
                 message_obj=NS(message_id='fishworld_demo'),get_extra=values.get,set_extra=values.__setitem__)
        page={}
        self.album.offer(event,ctx,page,'开心',{'你在':'海边'})
        self.assertIn(self.ident,ctx['photos'])
        result=await living.query(self.plugin,event,'album',self.ident)
        self.assertNotIn('晚霞真好看',result)
        self.assertIn('后台识图',result)
        self.album.finish(event,ctx,{'album':{'action':'look','image_id':self.ident}},'')
        await self.settle()
        self.assertEqual((len(self.views),len(self.sent)),(1,0))
        self.assertEqual(json.loads(album.prepare_resend(event,'drawing:'+'c'*24))['status'],'not_started')
        self.assertEqual(json.loads(album.prepare_resend(event,self.ident))['status'],'pending')
        values['dafeiyu_world_choice']={'share':'chat'}
        self.album.finish(event,ctx,{},'上次去海边的时候')
        self.album.delivered(event,ctx,'上次去海边的时候',False)
        self.assertFalse(self.sent)
        values['dafeiyu_confirmed_delivery']=[{'kind':'reply','message_id':'132','text':'上次去海边的时候'}]
        self.album.delivered(event,ctx,'上次去海边的时候',False)
        await self.settle()
        self.assertEqual(self.sent,[ORIGIN])
        self.assertEqual(len(self.views),1)
        event.unified_msg_origin=ORIGIN+'5'
        self.assertFalse((await self.album.browse(event,ctx,self.ident))['available'])
        old=self.album.store.get(self.ident,7)
        self.hist.forget_selected(OWNER,ORIGIN,[self.ident])
        with self.assertRaises(ValueError):self.album.store.photo(old,7)
        with self.album.store.db()as db:
            for table in ('album_shares','album_views'):
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)


if __name__=='__main__':unittest.main(argv=[__file__])
