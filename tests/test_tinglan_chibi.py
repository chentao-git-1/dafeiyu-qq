"""Isolated sticker checks with synthetic images, QQ, model and city activity."""
import asyncio
import base64
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, call, patch
from PIL import Image

import test_evening_native
from data.plugins.dafeiyu_dialogue import world_activity
from data.plugins.dafeiyu_companion.reply_nudge import decide_reply_wait
from data.plugins.dafeiyu_companion.qq_delivery import send_body
from data.plugins.dafeiyu_runtime.private_outbound import PrivateOutbound
from data.plugins.dafeiyu_runtime.reliability import ReplyReliability
from astrbot.api.event import MessageChain
from astrbot.core.message.components import Plain
from data.plugins.meme_manager.main import MemeSender
from data.plugins.meme_manager.meme_picker import TinglanStickers
from dafeiyu.initiative import stickers, continuity, spontaneous_policy, social_policy
from dafeiyu.runtime.outbound import PREFIX, BOT
from dafeiyu.social.store import Store


def fake_event():
    values={stickers.READY:True, 'dafeiyu_generation_valid':True}
    return NS(unified_msg_origin=continuity.ORIGIN,get_extra=values.get,set_extra=values.__setitem__,
              get_sender_id=lambda:continuity.ORIGIN.removeprefix(PREFIX),message_str='聊会儿',values=values)


def gallery(root):
    """Generate distinct offline fixtures for the full menu without private assets."""
    keys = {}
    for slot, title in enumerate(stickers.MENU.split('、'), 1):
        key = f'memes/test/tinglan_{slot:03}.png'
        path = root / 'packs' / stickers.PACK / key
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new('RGBA', (320, 320), (slot, 80, 120, 255)).save(path)
        keys[key] = {'title': title}
    for filename, data in (
        ('keyword_catalog', {'images': keys}),
        ('registry', {'installed_packs': [{'id': stickers.PACK, 'enabled': True}]}),
        ('selection_rules', {'rules': [{'scope': 'default', 'pack_id': stickers.PACK}]}),
    ):
        (root / (filename + '.json')).write_text(json.dumps(data), encoding='utf-8')


def simulate_collection(picker):
    links=['https://p.qpic.cn/favorite/0_'+k.upper()+'_0/0' for k in reversed(list(picker.source))]
    assert picker.index_favorites(links)==96


class FavoritesStartup(unittest.IsolatedAsyncioTestCase):
    """Exercise the real OneBot lifecycle bus without opening a socket."""
    @classmethod
    def setUpClass(cls):
        cls.root=Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()/'memes'
        gallery(cls.root)

    def setUp(self):
        from aiocqhttp import CQHttp
        self.bot=CQHttp(import_name='aiocqhttp')
        self.platform=NS(bot=self.bot,meta=lambda:NS(id='dafeiyu-qq',name='aiocqhttp'))
        self.started=asyncio.Event()
        def lookup(name):
            self.started.set()
            return self.platform
        self.context=NS(get_platform=lookup)
        self.picker=TinglanStickers(self.context,self.root)
        self.addAsyncCleanup(self.picker.close)
        self.links=['https://p.qpic.cn/favorite/0_'+k+'_0/0' for k in self.picker.source]
        self.bot.call_action=AsyncMock(return_value=self.links)

    async def connect(self,account):
        await self.bot._handle_event(dict(post_type='meta_event',meta_event_type='lifecycle',
                                          sub_type='connect',self_id=int(account)))

    async def test_cold_start_waits_for_own_socket_then_fetches_once(self):
        from aiocqhttp.api_impl import ResultStore
        async def respond(raw):
            request=json.loads(raw)
            asyncio.get_running_loop().call_soon(ResultStore.add,dict(
                echo=request['echo'],status='ok',data=self.links))
        # Use the adapter's real account routing and response matching.
        wire=AsyncMock(side_effect=respond)
        other=AsyncMock()
        self.bot.call_action=AsyncMock(wraps=self.bot.api.call_action)
        self.bot._wsr_api_clients['123']=NS(send=other)
        self.picker.warm()
        self.picker.warm()
        await asyncio.wait_for(self.started.wait(),1)
        await self.connect('123')
        await self.connect(BOT)  # An event alone is not an API connection.
        await asyncio.sleep(0)
        self.bot.call_action.assert_not_awaited()
        self.bot._wsr_api_clients[BOT]=NS(send=wire)
        await self.connect('123')
        self.bot.call_action.assert_not_awaited()
        await self.connect(BOT)
        await asyncio.wait_for(self.picker.refresh_task,1)
        await self.connect(BOT)
        self.bot.call_action.assert_awaited_once_with('fetch_custom_face',self_id=BOT,count=1024)
        other.assert_not_awaited()
        wire.assert_awaited_once()
        self.assertEqual(json.loads(wire.await_args.args[0])['action'],'fetch_custom_face')
        self.assertEqual(len(self.picker.favorites),96)
        self.assertFalse(self.bot._bus._subscribers['meta_event.lifecycle.connect'])

    async def test_missing_connect_signal_uses_scheduled_check(self):
        self.picker.warm()
        await asyncio.wait_for(self.started.wait(),1)
        self.bot._wsr_api_clients[BOT]=object()
        await asyncio.wait_for(self.picker.refresh_task,4)
        self.bot.call_action.assert_awaited_once()
        self.assertEqual(len(self.picker.favorites),96)
        self.assertFalse(self.bot._bus._subscribers['meta_event.lifecycle.connect'])

    async def test_real_failure_and_partial_results_keep_backoff(self):
        from astrbot.api import logger
        from aiocqhttp.exceptions import ApiNotAvailable
        self.bot._wsr_api_clients[BOT]=object()
        self.bot.call_action.side_effect=[ApiNotAvailable(),self.links[:1],self.links]
        with patch.object(self.picker,'_index_delay',new_callable=AsyncMock) as delay, \
                patch.object(logger,'warning') as warning:
            await self.picker._refresh()
        self.assertEqual(delay.await_args_list,[call(None,0),call(None,2),call(None,5)])
        warning.assert_called_once_with('[qq-reactions] index=%s','ApiNotAvailable')
        self.assertEqual(self.bot.call_action.await_count,3)
        self.assertEqual(len(self.picker.favorites),96)

    async def test_offline_checks_are_bounded_without_requests(self):
        from astrbot.api import logger
        with patch.object(self.picker,'_index_delay',new_callable=AsyncMock) as delay, \
                patch.object(logger,'warning') as warning:
            await self.picker._refresh()
        self.assertEqual(delay.await_args_list,[call(None,0)]+[call(self.bot,n) for n in (2,5,12,30)])
        self.bot.call_action.assert_not_awaited()
        warning.assert_called_once_with('[qq-reactions] index=qq_not_ready')

    async def test_close_removes_pending_listener(self):
        self.picker.warm()
        await asyncio.wait_for(self.started.wait(),1)
        await self.connect('123')
        self.assertTrue(self.bot._bus._subscribers['meta_event.lifecycle.connect'])
        await self.picker.close()
        self.assertFalse(self.bot._bus._subscribers['meta_event.lifecycle.connect'])
        self.bot._wsr_api_clients[BOT]=object()
        await self.connect(BOT)
        self.bot.call_action.assert_not_awaited()

    async def test_connected_reload_selects_exact_platform(self):
        other=NS(meta=lambda:NS(id='other',name='aiocqhttp'),bot=NS(call_action=AsyncMock()))
        self.context.get_platform=lambda name:other
        self.context.get_platform_inst=lambda key:self.platform if key=='dafeiyu-qq' else None
        self.bot._wsr_api_clients[BOT]=object()
        self.picker.warm()
        await asyncio.wait_for(self.picker.refresh_task,1)
        other.bot.call_action.assert_not_awaited()
        self.bot.call_action.assert_awaited_once()
        self.assertEqual(len(self.picker.favorites),96)

    async def test_stale_collection_cannot_replace_current_index(self):
        self.bot._wsr_api_clients[BOT]=object()
        before=[]
        async def fetch(action,**params):
            before.append(len(self.picker.favorites))
            return self.links
        replacement=NS(call_action=AsyncMock(side_effect=fetch))
        async def replace(action,**params):
            self.platform.bot=replacement
            return self.links[:1]
        self.bot.call_action.side_effect=replace
        self.picker.warm()
        await asyncio.wait_for(self.picker.refresh_task,4)
        replacement.call_action.assert_awaited_once_with('fetch_custom_face',self_id=BOT,count=1024)
        self.assertEqual(before,[0])
        self.assertEqual(len(self.picker.favorites),96)

    async def test_ignored_late_result_on_replaced_socket(self):
        self.bot._wsr_api_clients[BOT]=object()
        async def replace_socket(action,**params):
            self.bot._wsr_api_clients[BOT]=object()
            return self.links
        self.bot.call_action.side_effect=replace_socket
        with patch.object(self.picker,'_index_delay',new_callable=AsyncMock):
            await self.picker._refresh()
        self.assertEqual(self.bot.call_action.await_count,5)
        self.assertFalse(self.picker.favorites)


class Chibi(unittest.IsolatedAsyncioTestCase):
    def test_private_and_world_choose_or_decline(self):
        e=fake_event()
        def parse(**changes):
            obj=dict(focus=['social'],expression='happy',reply='好呀',claims=[],learning={})
            obj.update(changes)
            return world_activity.parse_scoped(e,json.dumps(obj,ensure_ascii=False))
        self.assertEqual(parse(reply='好呀\n&&happy&&').reply,'好呀')
        self.assertFalse(e.get_extra(stickers.CHOICE))  # legacy mood isn't a gallery title
        self.assertEqual(parse(reply='好呀\n&&抱抱&&').reply,'好呀')
        self.assertEqual(e.get_extra(stickers.CHOICE),'抱抱')
        self.assertEqual(parse(meme='抱抱').reply,'好呀')
        self.assertEqual(e.get_extra(stickers.CHOICE),'抱抱')
        self.assertEqual(parse().reply,'好呀')
        self.assertFalse(e.get_extra(stickers.CHOICE))
        self.assertEqual(parse(meme='../not-a-path').reply,'好呀')
        self.assertFalse(e.get_extra(stickers.CHOICE))
        for reply in ('我也困啦', '她说“我再发一次”', '你要我再发一次？','我下次再给你一个'):
            parse(reply=reply)
            self.assertFalse(e.get_extra(stickers.CHOICE))
        parse(reply='喏，这个也给你——',meme='不发')
        self.assertFalse(e.get_extra(stickers.CHOICE))
        e.set_extra(world_activity.FLOW,dict(auto=True))
        parse(meme='晒鱼',fishworld={'share':'chat'})
        self.assertEqual(e.get_extra(stickers.CHOICE),'晒鱼')
        parse(meme='晒鱼',reply='',fishworld={'share':'quiet'})
        self.assertFalse(e.get_extra(stickers.CHOICE))
        self.assertFalse(stickers.allowed_request('不要给我发表情包'))
        self.assertFalse(stickers.allowed_request('刚才没看到，不过不用再发了'))

    async def test_existing_decisions_carry_optional_choice(self):
        day='2026-12-24'
        source={'id':'c1','kind':'life','day':day,'note':'画画'}
        raw=dict(candidate_id='c1',text='画得可开心了',source_quote='画画',reason='分享',related_message_ids=[],
                 activity_day=day,meme='画画',await_reply=False)
        provider=NS(text_chat=AsyncMock(return_value=NS(completion_text=json.dumps(raw))))
        reaction={}
        picked,body,minutes,ask=await spontaneous_policy.choose_initiative(provider,[source],[],[],day,
                                    include_reply_intent=True,reaction=reaction)
        self.assertEqual((picked['id'],body,reaction['choice']),('c1',raw['text'],'画画'))
        self.assertNotIn('meme',picked)
        provider.text_chat.assert_awaited_once()
        provider.text_chat.return_value=NS(completion_text=json.dumps(dict(action='send',tone='期待',strength=3,
                                                   text='你选了哪一件呀',meme='探头')))
        d=await decide_reply_wait(provider,dict(planned=True,sent_at=time.time()-60),time.time(),
                                  '蓝色还是绿色呢',None,reactions=True)
        self.assertEqual(d['meme'],'探头')
        packet=dict(action='contact',intention='分享',evidence='好看',reason='想聊',when='',
                    private_message='我也觉得好看',meme='捧心')
        data=social_policy.parse_decision(json.dumps(packet),{'comment':'好看'},time.time(),reactions=True)
        self.assertEqual(data['meme'],'捧心')
        packet['meme']='开心'
        native=social_policy.parse_decision(json.dumps(packet),{'comment':'好看'},time.time(),reactions=True)
        self.assertNotIn('meme',native)
        self.assertEqual(native['private_message'],'我也觉得好看〔QQ·开心〕')

    async def test_full_gallery_and_confirmed_send(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d).resolve()
            gallery(base/'memes')
            prefs=Store(base/'prefs.db')
            ctx=NS(send_message=AsyncMock(return_value=True))
            picker=TinglanStickers(ctx,base/'memes')
            simulate_collection(picker)
            mm=object.__new__(MemeSender)
            mm.context=ctx
            mm.tinglan_stickers=picker
            mm.sys_prompt_add=mm.prompt_head=''
            ctx.get_registered_star=lambda k:NS(activated=True,star_cls=mm if k=='meme_manager' else NS(db=prefs))
            self.assertEqual(len(picker.by_title),96)
            self.assertTrue(all(x.read_bytes().startswith(b'\x89PNG')for x in picker.by_title.values()))
            e=fake_event()
            e.set_extra(stickers.CHOICE,'抱抱')
            await mm.after_message_sent(e)
            self.assertFalse(picker.tasks)
            e.set_extra('dafeiyu_confirmed_delivery',[{'kind':'reply','text':'给你个抱抱'}])
            await mm.after_message_sent(e)
            await mm.after_message_sent(e)
            self.assertEqual(len(picker.tasks),1)
            ctx.send_message.assert_not_awaited()
            await asyncio.gather(*picker.tasks)
            ctx.send_message.assert_awaited_once()
            dest,chain=ctx.send_message.await_args.args
            self.assertEqual(dest,e.unified_msg_origin)
            self.assertEqual(len(chain.chain),1)
            self.assertTrue(chain.chain[0].file.startswith('base64://'))
            self.assertEqual(picker.latest(dest).state,'unconfirmed')  # True without a QQ message id
            async def receive_ack(*args):
                stickers.TRANSPORT.get()['mid']='312'
                return True
            ctx.send_message.side_effect=receive_ack

            async def turn(query,reply,**extra):
                event=fake_event()
                event.message_str=query
                event.is_private_chat=lambda:True
                event.set_extra('dafeiyu_generation_contract',True)
                event.set_extra('meme_manager_llm_request_origin','chat')
                request=NS(system_prompt='人物设定')
                await mm.inject_meme_prompt(event,request)
                self.assertIn(picker.latest(dest).note(),request.system_prompt)
                self.assertIn('人物设定',request.system_prompt)
                self.assertNotIn(picker.latest(dest).peer,request.system_prompt)
                value=dict(focus=['social'],expression='happy',reply=reply,claims=[],learning={},**extra)
                parsed=world_activity.parse_scoped(event,json.dumps(value,ensure_ascii=False))
                event.set_extra('dafeiyu_confirmed_delivery',[dict(kind='reply',text=parsed.reply)])
                await mm.after_message_sent(event)
                await mm.after_message_sent(event)
                await asyncio.gather(*picker.tasks)
                return picker.latest(dest)

            first=await turn('再来一个你最喜欢的','这个是我最稀罕的——抱小鲸',meme='抱小鲸')
            self.assertEqual((first.state,first.title),('delivered','抱小鲸'))
            await turn('可以呀','是吧，抱着鲸那劲儿最像我')
            self.assertEqual(await turn('还有吗','有呀，一整盒呢\n喏，这个也给你——'),first)
            second=await turn('还有吗','有呀',meme='探头')
            self.assertNotEqual(second.title,first.title)
            self.assertEqual(second.state,'delivered')
            self.assertIn(second.title,stickers.last_note(ctx,dest))
            original=ctx.send_message.await_args.args[1].chain[0].file
            await turn('哪个？','哈欠呀，快睡着的那种')
            await turn('没看见','我再发一次——',meme='重发')
            self.assertEqual(ctx.send_message.await_count,4)
            self.assertEqual(ctx.send_message.await_args.args[1].chain[0].file,original)
            await turn('没看见','原来这样呀')
            await turn('照片没看见','我再发一次——')
            await turn('别发了','我再发一次——',meme='重发')
            self.assertEqual(ctx.send_message.await_count,4)
            named=await turn('看看困了的','这张呀',meme='哈欠')
            self.assertEqual(named.title,'哈欠')
            await picker.close()
            picker=mm.tinglan_stickers=TinglanStickers(ctx,base/'memes')
            simulate_collection(picker)
            self.assertEqual(picker.latest(dest),named)
            self.assertIsNone(picker.latest(dest+'3'))
            self.assertFalse(picker.offer(dest+'3','重发','好','private',previous=named))
            ctx.send_message.side_effect=asyncio.TimeoutError
            replay=await turn('刚才没看到','好呀',meme='重发')
            self.assertEqual((replay.title,replay.sha,replay.state),('哈欠',named.sha,'unconfirmed'))
            self.assertEqual(ctx.send_message.await_count,6)
            prefs.set_profile(e.get_sender_id(),{'memes':'off'})
            self.assertTrue(picker.offer(dest,'等鱼','我在钓鱼','world'))
            await asyncio.gather(*picker.tasks)
            self.assertEqual(ctx.send_message.await_count,6)
            self.assertEqual(picker.latest(dest).state,'not_sent')
            self.assertFalse(picker.offer(dest,'','开心','initiative'))
            self.assertFalse(picker.offer(dest,'外部地址','好','private'))
            await picker.close()

    async def test_native_and_favorite_wire(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve()
            gallery(base/'memes')
            db=Store(base/'prefs.db')
            wire=AsyncMock(return_value={'message_id':121})
            bot=NS(call_action=wire)
            ctx=NS(get_platform=lambda name:NS(bot=bot,meta=lambda:NS(id='dafeiyu-qq')))
            picker=TinglanStickers(ctx,base/'memes')
            simulate_collection(picker)
            self.assertEqual(len(stickers.FACES),296)
            self.assertTrue(set(stickers.SUGGESTED.split('、'))<=stickers.FACES.keys())
            ctx.get_registered_star=lambda key:NS(activated=True,star_cls=NS(db=db,tinglan_stickers=picker))
            observer=PrivateOutbound(ctx,base)
            observer.allowed=lambda uid:False
            observer.stats={'record_failures':0}
            await observer.observe_bot()
            self.addCleanup(observer.close)
            uid=continuity.ORIGIN.removeprefix(PREFIX)
            async def transmit(origin,chain):
                parts=await test_evening_native.AiocqhttpMessageEvent._parse_onebot_json(chain)
                return await bot.call_action('send_private_msg',user_id=uid,self_id=BOT,message=parts)
            ctx.send_message=transmit
            async def direct(event,chain):
                return await transmit(event.unified_msg_origin,chain)
            channel=ReplyReliability(direct)
            event=test_evening_native.event('在呀',uid=uid)
            event.set_extra(stickers.READY,True)
            event.set_extra(stickers.RENDERER,picker)
            event.set_extra('dafeiyu_generation_valid',True)
            async def send(reply,**extra):
                obj=dict(focus=['social'],expression='happy',reply=reply,claims=[],learning={},**extra)
                chosen=world_activity.parse_scoped(event,json.dumps(obj,ensure_ascii=False))
                event.set_extra('dafeiyu_generation_final_text',chosen.reply)
                await channel._send_direct(event,MessageChain(chain=[Plain(chosen.reply)]))
                return wire.await_args.kwargs['message']
            self.assertEqual(await send('〔QQ·惊讶〕'),[dict(type='face',data={'id':0})])
            mixed=await send('前〔QQ·捂脸〕后',meme='晚安')
            self.assertEqual([s['type'] for s in mixed],['text','face','text'])
            self.assertEqual(mixed[1]['data']['id'],264)
            self.assertTrue(stickers.enqueue(ctx,continuity.ORIGIN,event.get_extra(stickers.CHOICE),'前后','private'))
            await asyncio.gather(*picker.tasks)
            data=wire.await_args.kwargs['message'][0]['data']
            self.assertEqual(data['sub_type'],1)
            self.assertEqual(base64.b64decode(data['file'][9:]),picker.by_title['晚安'].read_bytes())
            data=(await send('',meme='送花'))[0]['data']
            self.assertEqual(data['sub_type'],1)
            self.assertEqual(base64.b64decode(data['file'][9:]),picker.by_title['送花'].read_bytes())
            self.assertEqual(picker.latest(continuity.ORIGIN).state,'delivered')
            await send_body(ctx,continuity.ORIGIN,'〔Q版·动态_挥手〕','initiative')
            self.assertTrue(base64.b64decode(wire.await_args.kwargs['message'][0]['data']['file'][9:]).startswith(b'GIF'))
            photo=dict(type='image',data={'file':'photo.png'})
            await bot.call_action('send_private_msg',user_id=uid,self_id=BOT,message=[photo])
            self.assertEqual(wire.await_args.kwargs['message'],[photo])
            group=stickers.GROUP+'7000000033'
            quote=dict(type='reply',data={'id':'19'})
            with stickers.speech(picker,group,uid,'〔QQ·微笑〕〔Q版·笑哭〕','group'):
                await bot.call_action('send_group_msg',group_id='7000000033',
                    message=[quote,dict(type='text',data={'text':'〔QQ·微笑〕〔Q版·笑哭〕'})])
            self.assertEqual([p['type'] for p in wire.await_args.kwargs['message']],['reply','face','image'])
            self.assertIsNone(stickers.SPEECH.get())
            await picker.close()

    async def test_image_receipt_is_not_a_photo_or_new_text(self):
        wire=AsyncMock(side_effect=[{'message_id':321},{'retcode':1,'status':'failed'}])
        bot=NS(call_action=wire)
        ctx=NS(get_platform=lambda name:NS(bot=bot,meta=lambda:NS(id='dafeiyu-qq')))
        observer=PrivateOutbound(ctx,Path(self.enterContext(tempfile.TemporaryDirectory())))
        observer.store=NS(record=AsyncMock())
        await observer.observe_bot()
        uid=continuity.ORIGIN.removeprefix(PREFIX)
        state=dict(target=uid,mid=None)
        token=stickers.TRANSPORT.set(state)
        try:
            await bot.call_action('send_private_msg',self_id=BOT,user_id=uid,message=[dict(type='image',data={})])
            self.assertEqual(state['mid'],'321')
            await bot.call_action('send_private_msg',self_id=BOT,user_id=uid,message=[dict(type='image',data={})])
            self.assertTrue(state['rejected'])
            self.assertIsNone(state['mid'])
            observer.store.record.assert_not_awaited()
        finally:
            stickers.TRANSPORT.reset(token)
            observer.close()


if __name__=='__main__':
    unittest.main()
