"""Private owner memory with synthetic exchanges, receipts and a real, offline chat hook."""
import json
import sqlite3
import sys
from contextlib import closing
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_semantic_dialogue as f
from astrbot.core.agent.message import Message
from data.plugins.dafeiyu_dialogue import owner_context
from data.plugins.dafeiyu_dialogue.turn_history import DialogueTurnTruncator
from data.plugins.dafeiyu_companion.spontaneous import InitiativeEngine
from data.plugins.astrbot_plugin_fishworld import growth_actions
from dafeiyu.dialogue import owner_recall as archive
from dafeiyu.dialogue.prompt_cache import project_turn_data
from dafeiyu.media.drawing.works import WorkHistory
from dafeiyu.memory.exchanges import ExchangeStore

DAY = archive.DAY


class OwnerMemory(unittest.IsolatedAsyncioTestCase):
    run_hooks = f.NativeHooks.run_hooks

    async def asyncSetUp(self):
        await f.NativeHooks.asyncSetUp(self)
        self.plugin.config.update(generation_contract=True, learning_v2=True, owner_cache_window=True,
            relationship_memory_v1=True, all_allowed_private=True, chat_model_verification=False)
        self.model = AsyncMock(side_effect=AssertionError('offline'))
        self.context.get_using_provider_async = AsyncMock(return_value=NS(text_chat=self.model))
        self.now = time.time()
        self.at = self.now
        self.turn = f.identity()
        self.db = self.natural.exchange_store()
        self.db.clock = lambda: self.at
        self.number = 0

    async def asyncTearDown(self):
        await self.plugin.terminate()
        await f.NativeHooks.asyncTearDown(self)

    def say(self, human, age, reply='我记得那一场。', uid=f.OWNER, confirmed=True, mid=None):
        self.at = self.now - age*DAY
        self.number += 1
        return self.db.record(uid, f.identity(uid).origin, mid or str(self.number), human, reply,
                              confirmed=confirmed)

    def read(self, query, turn=None):
        return archive.select(self.root, turn or self.turn, query, self.now)

    async def test_real_prompt_and_private_delivery_recheck(self):
        self.say('排位连跪五场，分都掉光了', 43, '先歇会儿，给你倒杯茶。')
        self.say('朋友说昨天游戏输了', 3)
        self.say('我游戏打到王者了', 2, confirmed=False)
        self.say('我排位九连胜', 1, uid=f.FRIEND)
        self.say('后台游戏提醒', 1, mid='fishworld_05')
        self.assertEqual(self.read('嗯'), [])
        self.assertEqual(self.read('又输了', f.identity(f.FRIEND)), [])
        self.assertEqual(self.read('又输了', f.TurnContext(f.OWNER,'dafeiyu-qq:GroupMessage:321','dafeiyu-qq','g',self.now)), [])
        e = f.event('又输了')
        e.message_obj.raw_message['message_type'] = 'private'
        req = f.ProviderRequest(prompt=e.message_str, system_prompt='private_seed')
        if sys.platform=='win32':
            # The slim Windows fixture lacks the computer-control dependencies used at boot.
            # Exercise real runner installation in the target Linux image, not on this fixture.
            with patch.object(self.plugin.provider_contracts, 'install_runner'):
                await self.run_hooks(e,req)
        else:
            await self.run_hooks(e,req)
        self.assertFalse(self.plugin.errors)
        self.assertTrue(req._owner_private_memory and req._dafeiyu_owner_cache_window)
        self.assertIn('排位连跪五场', req.system_prompt)
        self.assertNotRegex(req.system_prompt, '朋友说昨天|九连胜|打到王者|后台游戏')
        packet = [dict(role='system',content=req.system_prompt),dict(role='user',content=e.message_str)]
        project_turn_data(packet, 'private_seed', private_chat=True, cache_window=True)
        self.assertNotIn('排位连跪五场', packet[0]['content'])
        self.assertEqual(packet[-1]['content'].count('排位连跪五场'), 1)
        key, = e.get_extra(owner_context.KEY)
        offered = e.get_extra('dafeiyu_claim_sources')[key]['data']
        current = {}
        await owner_context.recheck(self.plugin,e,self.turn,current)
        self.assertEqual(current[key], offered)
        self.db.observe_forgetting(f.OWNER, f.ORIGIN, '忘记关于排位的聊天')
        await owner_context.recheck(self.plugin,e,self.turn,current)
        self.assertNotIn(key,current)
        self.assertEqual(self.read('又输了'), [])
        self.say('我平时只喝龙井', 28)
        self.say('我今天只喝可乐', 3)
        self.say('我同事说他只喝龙井', 1)
        picked, = self.read('来杯龙井')
        self.assertIn('平时只喝龙井',picked.words)
        self.assertEqual(picked.importance,10)
        self.assertEqual(self.read('今天过得怎么样'),[])
        self.assertEqual(self.read('来杯龙井',f.identity(f.FRIEND)),[])
        self.assertEqual(self.read('忘掉关于龙井的聊天记录'),[])
        self.model.assert_not_awaited()
        e.send.assert_not_awaited()

    async def test_retention_corrections_scope_and_forget(self):
        self.say('我生日是八月一号', 270)
        self.say('我刚在海边散了十分钟步', 230)
        self.say('更正一下，我生日是八月三号', 200)
        self.say('我喜欢吃香菜', 190)
        self.say('我现在不喜欢吃香菜了', 185)
        self.assertFalse(self.say('不要记我生日是九月', 11))
        for n in range(110):
            self.say('这是一条很普通的聊天 '+str(n), 10)
            self.say('旁人的普通聊天 '+str(n), 10, uid=f.FRIEND)
        self.at = self.now
        self.db.prune(force=True)
        # Confirmed exchanges survive both the age cutoff and the old per-peer limit.
        self.assertEqual(self.db.count(), 225)
        with self.db.connect() as db:
            pairs=db.execute("SELECT qq,origin,count(*) FROM exchanges WHERE confirmed=1 GROUP BY qq,origin")
            self.assertEqual({(uid,origin):count for uid,origin,count in pairs},
                             {(f.OWNER,f.ORIGIN):115,(f.FRIEND,f.identity(f.FRIEND).origin):110})
        current = archive.memory_prompt(self.read('你还记得我的生日吗'))
        self.assertIn('八月三号', current)
        self.assertNotIn('八月一号', current)
        self.assertNotIn('我喜欢吃香菜"', archive.memory_prompt(self.read('我还喜欢香菜吗')))
        self.assertIn('不喜欢吃香菜', archive.memory_prompt(self.read('我还喜欢香菜吗')))
        self.assertEqual(self.db.observe_forgetting(f.OWNER,f.ORIGIN,'忘掉关于生日的聊天记录'),2)
        self.assertEqual(self.read('我生日是哪天'),[])
        with self.db.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM owner_highlights').fetchone()[0],113)
            self.assertEqual(db.execute('SELECT count(*) FROM owner_highlights h LEFT JOIN exchanges e ON h.exchange_id=e.id WHERE e.id IS NULL').fetchone()[0],0)
        store = self.plugin.learning_store()
        def learn(mid, text, old='', version=0):
            self.say(text, 30-version, mid=mid)
            turn = f.TurnContext(f.OWNER,f.ORIGIN,'dafeiyu-qq',mid,self.now)
            src = store.begin(turn,text)
            proposal = dict(kind='preference',summary=text,evidence=text,subject='speaker',modality='direct',
                            retention='persistent',status='active',event_day='',condition='',
                            supersedes=old,expected_version=version)
            saved, = store.commit(src,text,[proposal],{old:version},confirmed=True)
            self.db.refresh_owner_links()
            return saved
        entity=learn('taste-1','奶茶三分糖就好')
        first, = self.read('奶茶甜度')
        self.assertEqual(first.facet,'已确认偏好')
        learn('taste-2','奶茶换成半糖',entity,1)
        self.assertEqual(archive.revalidate(self.root,self.turn,{first.item.id},self.now),{})
        self.assertNotIn('三分糖',archive.memory_prompt(self.read('上次奶茶几分糖')))
        self.assertIn('半糖',archive.memory_prompt(self.read('奶茶甜度')))
        self.assertEqual(archive.days.classify('我这次只喝龙井','好啊')[1]<9,True)
        self.assertEqual(archive.days.classify('太甜了','好啊'),('当时的偏好话题',6))

    async def test_calendar_plans_and_relationship_context(self):
        self.say('准备下周去图书馆', 1)
        self.say('图书馆的事取消了', 1)
        self.say('谢谢你那天陪我说话', 1, '我也很开心。')
        self.say('另一件事不要记', 1)
        self.say('昨晚非常焦虑', 4)
        self.say('我在沙滩散步', 3)
        self.at = self.now
        with self.db.connect() as db:
            db.execute('DELETE FROM owner_highlights')
        ExchangeStore(self.db.path, clock=lambda:self.now)
        digest = json.loads(archive.memory_prompt(self.read('昨天我们聊了什么')))
        self.assertEqual(list(digest), [archive.local(self.now-DAY).date().isoformat()])
        self.assertEqual({r['category'] for r in next(iter(digest.values()))},
                         {'约定与待续','后续与变更','感受与相处'})
        self.assertIn('取消了', archive.memory_prompt(self.read('上次图书馆的约定呢')))
        self.assertIn('焦虑', archive.memory_prompt(self.read('我又有点难过了')))
        today = archive.local(self.now).date()
        friday, end = archive.day_range('上周五聊了什么', today)
        self.assertEqual((friday.weekday(), (today-end).days), (4,today.weekday()+3))

    async def test_verified_life_and_delivered_photo(self):
        b = dict(umo=f.ORIGIN,sender_id=f.OWNER,group_id='',self_id=f.BOT,platform_id='dafeiyu-qq',
                 session_id=f.OWNER,message_type='FriendMessage')
        state = dict(binding=b,key_hash='a'*64)
        state['growth_actions'] = growth_actions.bound_ledger(state, self.now-9*DAY)
        stamp = int((self.now-4*DAY)*1000)
        items = [dict(kind='done', t=stamp, text='吃一碗面结束了'),
                 dict(kind='done', t=stamp+1, text='看书结束了'),
                 {'from':'外人','kind':'done','t':stamp,'text':'吃水饺子结束了'}]
        state['growth_actions'] = growth_actions.collect(state, items, self.now)
        folder = self.root/'plugin_data/astrbot_plugin_fishworld'
        folder.mkdir(exist_ok=True)
        path = folder/'state.json'
        path.write_text(json.dumps(state),encoding='utf8')
        views = self.read('上次吃了什么饭菜')
        self.assertEqual([r.words for r in views],['吃了一碗面'])
        self.assertIn('看书', archive.memory_prompt(self.read('之前有阅读吗')))
        self.assertNotIn('private_days', growth_actions.public_view(state,self.now))
        state['key_hash'] = 'b'*64
        path.write_text(json.dumps(state),encoding='utf8')
        self.assertEqual(self.read('上次吃了什么饭菜'),[])
        images = self.root/'plugin_data/astrbot_plugin_dafeiyu_draw/images'
        images.mkdir(parents=True)
        history = WorkHistory(images,clock=lambda:self.at)
        for n, age in enumerate((24,0)):
            self.at = self.now-age*DAY
            image = images/(str(n)+'.png')
            image.write_bytes(b'fixture')
            history.record(f.OWNER,f.ORIGIN,image,('海边红帽子','晚霞')[n],presentation='story_photo')
        day = archive.local(self.now-24*DAY).date().isoformat()
        shot, = self.read(day+'发过什么照片')
        self.assertIn('创作要求', shot.words)
        self.assertIn('海边红帽子', shot.words)
        history.forget(f.OWNER, f.ORIGIN)
        self.assertEqual(archive.revalidate(self.root,self.turn,{shot.item.id},self.now), {})

    async def test_reminiscence_is_optional_and_revocable(self):
        self.say('咱俩一起在海边捡过贝壳', 41, '我也喜欢那颗小贝壳。')
        self.say('我生病了，在海边吃药', 40)
        self.say('取消了去海边的旅行', 39)
        self.say('我跟你说过明天的计划吗', 2)
        self.say('在海边约好了再见面', 2, confirmed=False)
        for i in range(7):
            self.say('普通聊天'+str(i), .01)
        engine = InitiativeEngine(self.plugin, NS(),clock=lambda:self.now)
        rows = engine.conversation_candidates(include_memories=True)
        source, = [r for r in rows if r.get('recollection')]
        self.assertIn('捡过贝壳', source['evidence'])
        self.assertIn('那颗小贝壳', source['tinglan_reply'])
        self.assertTrue(await engine.source_valid(source))
        self.db.forget(f.OWNER, f.ORIGIN, '贝壳')
        self.assertFalse(await engine.source_valid(source))
        for line in ('海边那颗贝壳很好看','书店的音乐好听','昨晚的日落真美','电影的结尾我笑了'):
            self.say(line,4)
        self.say('我焦虑的时候喜欢听音乐',3)
        self.say('请给我画一张照片',2)
        rows = engine.conversation_candidates(include_memories=True)
        offered = [r for r in rows if r.get('recollection')]
        self.assertTrue(rows[0].get('recollection'))
        self.assertEqual(len(offered),3)
        directory=self.root/'plugin_data/dafeiyu_companion'
        directory.mkdir(exist_ok=True)
        with closing(sqlite3.connect(directory/'proactive.db')) as db, db:
            db.execute('CREATE TABLE attempts(source TEXT,kind TEXT)')
            db.executemany("INSERT INTO attempts VALUES(?,'conversation')",[(r['id'],) for r in offered])
        remaining, = [r for r in engine.conversation_candidates(include_memories=True) if r.get('recollection')]
        self.assertNotIn(remaining['id'],{r['id'] for r in offered})
        self.assertNotRegex(str(offered)+str(remaining),'焦虑|给我画|吃药|取消')

    async def test_recent_turns_keep_full_pairs_and_respect_model_capacity(self):
        provider = NS(provider_config={'max_context_tokens':131072})
        req = NS(_owner_private_memory=True,conversation=NS(token_usage=18000))
        runner = NS(req=req,provider=provider,fallback_providers=[])
        messages = [Message(role='system',content='base')]
        for n in range(121):
            messages.extend([Message(role='user',content=str(n)), Message(role='assistant',content='好呀')])
        window = DialogueTurnTruncator.for_runner(runner,True)
        clipped = window.truncate_by_turns(messages,48,5)
        self.assertEqual((window.capacity,window.kept,window.removed),(120,101,20))
        self.assertEqual([r.role for r in clipped[:3]],['system','user','assistant'])
        self.assertEqual(str(clipped[1].content),'20')
        history = [Message(role='system',content='private_seed')]
        for i in range(110):
            call=dict(id=str(i),type='function',function=dict(name='world_now',arguments='{}'))
            history.extend([Message(role='user',content='第'+str(i)+'轮'),
                            Message(role='assistant',content='',tool_calls=[call]),
                            Message(role='tool',tool_call_id=str(i),content='原始回执'*110),
                            Message(role='assistant',content='回复'+str(i))])
        history.append(Message(role='user',content='还记得龙井吗'))
        req.conversation.token_usage = 73400
        window = DialogueTurnTruncator.for_runner(runner,True)
        kept = window.truncate_by_turns(history,48,5)
        self.assertEqual((window.kept,window.removed),(111,0))
        req._dafeiyu_history_window=window
        wire = [m.model_dump(exclude_none=True) for m in kept]
        project_turn_data(wire,'private_seed',private_chat=True,private_request=req,cache_window=True)
        self.assertIn('工具回执已省略',wire[3]['content'])
        self.assertEqual(history[3].content,'原始回执'*110)
        self.assertEqual(wire[-3]['content'],'原始回执'*110)
        self.assertEqual(wire[4]['content'],'回复0')
        self.assertEqual(len([r for r in wire if r['role']=='user']),111)
        req.conversation.token_usage = 18000
        req._owner_private_memory = False
        other = DialogueTurnTruncator.for_runner(runner,True)
        other.truncate_by_turns(messages[:111],48,5)
        self.assertEqual(other.capacity,63)
        req._owner_private_memory = True
        runner.fallback_providers = [NS(provider_config={'max_context_tokens':32768})]
        small = DialogueTurnTruncator.for_runner(runner,True)
        small.truncate_by_turns(messages,48,5)
        self.assertEqual(small.capacity,48)


if __name__ == '__main__':
    unittest.main()
