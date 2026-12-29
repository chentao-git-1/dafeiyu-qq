"""Small, network-free release checks using private disposable fixtures."""
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
import test_world_format_optimization as close
from PIL import Image
from dafeiyu.life import personal as p
from dafeiyu.initiative import stickers
from data.plugins.dafeiyu_dialogue import living, world_activity, world_format, keepsakes
from data.plugins.meme_manager.chibi_motion import motion


class Closing(unittest.IsolatedAsyncioTestCase):
    setUp=close.ClosingFormat.setUp
    parse=close.ClosingFormat.parse

    async def test_quiet_missing_empty_sections(self):
        raw=json.dumps(dict(focus=["self"],expression="neutral",share="quiet",reason="无新消息",
                            learning={"privacy":{"action":"none"},"items":[]}))
        reply=await self.parse(raw)
        self.assertTrue(world_activity.is_internal_reply(reply.reply))
        self.assertEqual(self.e.get_extra(world_activity.EXT)["share"],"quiet")
        self.retry.assert_not_awaited()

    async def test_explicit_chat_and_inert_heartbeat(self):
        self.e.set_extra("fishworld_heartbeat_tasks",False)
        d=dict(self.valid,reply="今天的云像一朵蘑菇。",fishworld={"share":"chat"},
               heartbeat={"todo_add":{"text":"不能生效"}},reason="分享")
        d.pop('learning')
        result=await self.parse(json.dumps(dict(data=d)))
        self.assertEqual(result.reply,d["reply"])
        self.assertEqual(self.e.get_extra(world_activity.EXT)["share"],'chat')
        self.assertFalse(self.e.get_extra('fishworld_heartbeat_decision'))
        self.retry.assert_not_awaited()
        for changed in ({"action":"world_do"},{"learning":{"privacy":{"action":"forget_all"},"items":[]}},
                        {"share":"quiet"},{"fishworld":{"share":"quiet"}},{"tool_calls":[{}]}):
            self.assertIsNone(world_format.field_repair(self.e,json.dumps(dict(d,**changed))))


class Notebook(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now=time.time()
        self.book=p.Journal(Path(tmp.name))
        self.book.db.parent.mkdir(parents=True)
        with sqlite3.connect(self.book.db.parent/"learning.db")as conn:
            conn.executescript("CREATE TABLE context_privacy_clock(id,epoch); INSERT INTO context_privacy_clock VALUES(1,0); CREATE TABLE privacy_barriers(platform,at);")
        conn.close()
        self.book.start()

    def packet(self,source='one',**overrides):
        return dict(dict(epoch=0,at=self.now,human='下周一起去看雪',reply='好呀，一起去。',auto=False,source=source),**overrides)

    def test_extension_consent_versions_and_selective_privacy(self):
        e=close.fixture.Event()
        e.set_extra(living.TURN,{"auto":False})
        note=dict(kind="together",title="一起去看雪",quote="下周一起去看雪",state="agreed")
        world_activity.parse_scoped(e,json.dumps(dict(reply="好呀，一起去。",learning={},expression="chat",focus=["social"],claims=[],life={"notes":[note]})))
        self.assertEqual(e.get_extra(living.CHOICE)["notes"],[note])
        one=self.packet(notes=[note,dict(kind="goal",title="学做一道汤"),dict(kind="joke",title="不存在",quote="无依据")])
        self.assertTrue(self.book.commit(one))
        self.assertFalse(self.book.commit(one))
        self.assertEqual(len(self.book.data['pages']),2)
        agreed=next(x for x in self.book.data["pages"]if x['kind']=='together')
        self.assertEqual(agreed["state"],"agreed")
        self.assertTrue(self.book.sources(self.now))
        updated=dict(note,id=agreed["id"],revision=1,state="paused")
        self.book.commit(self.packet("two",notes=[updated],offered={agreed["id"]:1}))
        self.assertEqual(self.book.search("living","看雪")["目录"][0]["revision"],2)
        self.assertFalse(self.book.commit(self.packet("stale",epoch=9,notes=[note])))
        self.book.forget("forget_selected",[agreed['id']])
        self.assertEqual([x['kind']for x in self.book.data['pages']],["goal"])
        self.book.commit(self.packet('three',auto=True,notes=[note]))
        self.assertEqual(len(self.book.data["pages"]),1)

    def test_bound_receipts_and_actual_days(self):
        when=self.now-60
        date=str(p.local(when).date())
        binding=dict(umo=p.ORIGIN,group_id="")
        key="b"*64
        scope=hashlib.sha256(json.dumps([binding,key],sort_keys=True,separators=(",",":")).encode()).hexdigest()
        world=dict(binding=binding,key_hash=key,growth_actions=dict(scope=scope,since=1,
                  days={date:{"fishing":int(when*1000)}},history_days={date:{"fishing":int(when*1000)}}))
        base=self.book.folder/'astrbot_plugin_fishworld'
        days=base/'heartbeat'/scope/'activity'
        days.mkdir(parents=True)
        (base/'state.json').write_text(json.dumps(world))
        records=['钓鱼：你钓上来一条青鳞鱼（得到 1 条青鳞鱼）','钓鱼：什么也没有','做好了：鱼汤。','到达：海边·北堤。晴','已说出。海星现在就能听到。','计划：做好了：面']
        (days/(date+'.md')).write_text(f"# {date} 活动记录（北京时间）\n"+''.join(f"- {p.local(when):%H:%M:%S} {s}\n"for s in records),encoding='utf-8')
        self.book.start()
        self.book.start()
        self.assertEqual(self.book.data['interests']['钓鱼'],1)
        self.assertEqual({x["kind"]for x in self.book.data["moments"]},{"fish","cooking","visit","peer"})
        self.assertEqual(len(self.book.data["moments"]),4)
        self.assertFalse(p.facts_from_world("world_say",{"fish":"海星#11"},"[E_LIMIT] 未送达",when))
        self.assertFalse(p.facts_from_signals([dict(kind="talk",text=records[0],t=when)],when))
        self.assertFalse(self.book.sources(self.now))
        live=p.facts_from_signals([dict(kind="done",text="再包一份：新点心装进袋子，客人笑了",t=when)],self.now)
        self.assertEqual([r["kind"]for r in live],["work"])
        live.extend([dict(kind="visit",at=when,label="集市",detail="到达",ordinal=i)for i in (0,1)])
        self.assertTrue(self.book.commit(self.packet("wake",auto=True,moments=live,signals=[p.signal("world","quiet",when)])))
        self.assertEqual(len(self.book.data["moments"]),6)
        self.book.health(self.now)
        self.book.health(self.now+180)
        self.assertEqual(len(p.rows(self.book.db,"SELECT id FROM signals WHERE result='checked'")),2)

    def test_game_turns_and_isolated_secrets(self):
        start=dict(game="riddle",title="第一题",op="start",answer="燕子",scene="春天回来")
        one=p.game_transition({},start,"来猜物","什么鸟春天回来？",self.now,"m1")
        self.assertIsNone(p.game_transition(one,dict(op="next",nonce="stale"),"燕子","对",self.now,"m2"))
        two=p.game_transition(one,dict(op="next",nonce=one['nonce'],answer="企鹅"),"燕子","对，下一题。",self.now,"m2")
        self.assertEqual((two["score"],two["round"]),(1,2))
        self.assertIsNone(p.game_transition({},start,"来猜物","燕子",self.now,"m3"))
        self.book.commit(self.packet('play',game=start))
        self.assertNotIn('上回合',self.book.packet("",True,self.now))
        self.assertIn('上回合',self.book.packet("继续",False,self.now))

    def test_media_in_memory(self):
        msg={"meme":"动态_小骄傲","reply":"猜猜看"}
        self.assertEqual(stickers.decision(msg,"reply")[0],"动态_小骄傲")
        buf=io.BytesIO()
        Image.new("RGBA",(130,120),"#abc3ef").save(buf,"PNG")
        gif=motion("小骄傲",buf.getvalue())
        self.assertGreater(Image.open(io.BytesIO(gif)).n_frames,5)
        paper=keepsakes.picture(dict(kind="letter",title="海边",body="今天的海是浅蓝色的。",motif="sea"),self.now)
        self.assertEqual(Image.open(io.BytesIO(paper)).size,(1080,1420))
        self.assertFalse(keepsakes.valid(dict(kind="letter",title="订单",body="已经付款")))
        self.assertTrue(self.book.reserve_card("card-1",self.now,0))
        self.assertFalse(self.book.reserve_card("card-1",self.now,0))

if __name__=="__main__":
    unittest.main()
