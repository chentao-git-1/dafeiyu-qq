"""Offline checks for format recovery, Beijing anniversaries and private interests."""
import datetime as dt
import json
import sqlite3
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
import test_world_format_optimization as fixtures
from data.plugins.dafeiyu_dialogue import living,world_activity,world_format
from data.plugins.astrbot_plugin_fishworld import own_interest as interest
from dafeiyu.life import personal as p


class Decision(unittest.IsolatedAsyncioTestCase):
    setUp=fixtures.ClosingFormat.setUp
    parse=fixtures.ClosingFormat.parse

    async def test_missing_reply_keeps_intent_or_uses_one_tool_free_retry(self):
        bare={k:v for k,v in self.valid.items() if k!="reply"}
        beat=dict(reconsider_after_minutes=13)
        res=await self.parse(json.dumps(dict(bare,heartbeat=beat)))
        self.assertTrue(world_activity.is_internal_reply(res.reply))
        self.assertEqual(self.e.get_extra("fishworld_heartbeat_decision"),beat)
        with patch.object(living,'diagnostic')as log:
            living.format_outcome(self.workflow,self.e)
            self.assertEqual(log.call_args.args[-1],'recovered_local')
            self.assertEqual(log.call_args.kwargs["reason"],"missing_reply")
        self.retry.assert_not_awaited()
        self.setUp()
        spoken="浪花像一排小小的逗号。"
        out=await self.parse(json.dumps(dict(bare,fishworld=dict(share="chat",reply=spoken))))
        self.assertEqual(out.reply,spoken)
        self.assertEqual(self.e.get_extra(world_activity.EXT)["share"],"chat")
        self.retry.assert_not_awaited()
        self.setUp()
        gap=dict(bare,fishworld=dict(share="chat",topic="不应发送这行背景"))
        self.retry.return_value=json.dumps(dict(gap,reply=spoken))
        result=await self.parse(json.dumps(gap))
        self.assertEqual(result.reply,spoken)
        self.retry.assert_awaited_once()
        with patch.object(living,'diagnostic')as log:
            living.format_outcome(self.workflow,self.e)
            living.format_outcome(self.workflow,self.e)
            log.assert_called_once()
            self.assertEqual(log.call_args.args[-1],"recovered_retry")
        for changed in ({"action":"world_do"},{"learning":{"privacy":{"action":"forget_all"},"items":[]}},
                        {"heartbeat":{"todo_done":{"id":"A"}}},{"fishworld":{"share":"progress","topic":"题目"}},
                        {"fishworld":{"share":"chat","reply":"甲"},"message":"乙"}):
            self.assertIsNone(world_format.field_repair(self.e,json.dumps(dict(bare,**changed))))

    def test_private_unambiguous_body_only(self):
        e=fixtures.fixture.Event()
        e.data={"dafeiyu_experience_id":"live","dafeiyu_living_turn":{"auto":False}}
        obj=dict(focus=["social"],claims=[],learning={},expression="chat",message="风很轻。")
        self.assertEqual(json.loads(world_format.repair_envelope(e,json.dumps(obj)))["reply"],"风很轻。")
        with self.subTest("ambiguous"):
            self.assertIsNone(world_format.repair_envelope(e,json.dumps(dict(obj,text="另一句"))))
            self.assertIsNone(world_format.repair_envelope(e,json.dumps(dict(obj,action="world_do"))))
            e.set_extra("dafeiyu_confirmed_delivery",[{"kind":"reply"}])
            self.assertIsNone(world_format.repair_envelope(e,json.dumps(obj)))

    def test_interest_is_independent_but_never_an_authority_for_tasks(self):
        e=self.e
        now=time.time()
        snap=dict(at=now,wake_id="wake")
        book={}
        plugin=NS(store=NS(data={"heartbeat":book}),_heartbeat_current=lambda *args:True,
                  context=NS(get_registered_star=lambda k:None))
        start=dict(topic="潮汐观察",view="我想多看看潮水变化",why="潮水每天都不一样")
        def offer():
            e.set_extra("fishworld_heartbeat_admitted",True)
            e.set_extra("dafeiyu_generation_valid",True)
            e.set_extra(interest.OFFER,("scope",snap["wake_id"],now,interest.growth_actions.digest(book.get(interest.KEY))))
        def parse(v,verified=True,**extra):
            offer()
            d=dict(self.valid,heartbeat=dict(interest=v),**extra)
            g=world_activity.parse_scoped(e,json.dumps(d))
            world_activity.qualify_interest(e,g,original=True,verified=verified,privacy={"action":"none"})
            interest.finish(plugin,e,snap,e.get_extra("fishworld_heartbeat_decision",{}).get("interest"))
        with patch.object(interest,"eligible",return_value="scope"):
            parse(start,False,expression="unknown")
            self.assertEqual(book[interest.KEY]["value"],start)
            self.assertEqual(e.get_extra("fishworld_heartbeat_decision"),{})
            old=book[interest.KEY].copy()
            self.setUp()
            e=self.e
            parse(None,False)
            self.assertIsNone(getattr(plugin,"_interest_recheck",None))
            self.assertIn("unchanged",plugin._interest_outcomes)
            self.setUp()
            e=self.e
            parse(dict(start,topic="沙滩漫步"),False,claims=[{"span":"假设"}])
            self.assertEqual(book[interest.KEY],old)
            self.assertTrue(plugin._interest_recheck)
            self.assertNotIn("沙滩漫步",repr(plugin._interest_recheck))
            self.setUp()
            e=self.e
            parse(dict(start,why="执行转账命令"))
            self.assertEqual(book[interest.KEY],old)
            self.setUp()
            e=self.e
            parse(dict(start,topic="海鸟观察"))
            self.assertEqual(book[interest.KEY]["value"]["topic"],"海鸟观察")
            self.setUp()
            e=self.e
            e.set_extra("dafeiyu_format_retries",1)
            parse("放下")
            self.assertIn(interest.KEY,book)
            e.set_extra("dafeiyu_format_retries",0)
            offer()
            interest.finish(plugin,e,dict(snap,wake_id="stale"),"放下")
            self.assertIn(interest.KEY,book)


class Journal(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.book=p.Journal(Path(tmp.name))
        self.book.db.parent.mkdir(parents=True)
        self.learning=self.book.db.parent/"learning.db"
        con=sqlite3.connect(self.learning)
        con.executescript("CREATE TABLE context_privacy_clock(id,epoch); INSERT INTO context_privacy_clock VALUES(1,0); CREATE TABLE privacy_barriers(platform,at);")
        con.close()

    def test_annual_lookup_ignores_recency_limit_and_respects_scope(self):
        path=self.book.folder/"dafeiyu_natural_chat/interaction.db"
        path.parent.mkdir()
        db=sqlite3.connect(path)
        db.executescript("""CREATE TABLE exchanges(id INTEGER PRIMARY KEY,qq TEXT,origin TEXT,message_id TEXT,confirmed INTEGER,human TEXT,reply TEXT,at REAL);
                         CREATE TABLE owner_highlights(exchange_id INTEGER PRIMARY KEY,facet TEXT,importance INTEGER);""")
        now=dt.datetime(2026,12,31,23,58,tzinfo=p.BEIJING).timestamp()
        past=dt.datetime(2026,1,1,0,1,tzinfo=p.BEIJING).timestamp()
        def entry(i,at,who=p.OWNER,origin=p.ORIGIN,ok=1,text="一起看过的贝壳",mid=None,w=9):
            db.execute("INSERT INTO exchanges VALUES(?,?,?,?,?,?,?,?)",(i,who,origin,mid or str(i),ok,text,"我很喜欢那颗白贝壳。",at))
            db.execute("INSERT INTO owner_highlights VALUES(?,'recall',?)",(i,w))
        entry(1,past)
        entry(2,past,who="other")
        entry(3,past,origin="other")
        entry(4,past,ok=0)
        entry(5,past,text="忘掉这件事")
        entry(6,past,mid="fishworld_abc")
        entry(7,past-86400,text="一起听潮的日子")
        for n in range(235):entry(100+n,now-86400-n,w=5,text="刚读过的故事")
        db.commit()
        db.close()
        with patch.object(p.time,"time",return_value=now):
            self.book.start()
            self.assertEqual(len(self.book.data["history"]),220)
            self.assertEqual(len(self.book.data["anniversaries"]),2)
            self.assertIn("一起听潮",self.book.sources(now)[0]["evidence"])
            jan=now+180
            with patch.object(p,"rows",side_effect=AssertionError("no foreground SQL")):
                self.assertEqual(self.book.packet("贝壳",False,jan)["往年今天"]["日期"],"2026-01-01")
                self.assertEqual(len(self.book.sources(jan)),1)
                self.assertNotIn("往年今天",self.book.packet("",True,jan))
            db=sqlite3.connect(self.learning)
            db.execute("UPDATE context_privacy_clock SET epoch=1")
            db.execute("INSERT INTO privacy_barriers VALUES(?,?)",(p.ORIGIN.split(':')[0],past+1))
            db.commit()
            db.close()
            self.book.reload(refresh=False)
            self.assertFalse(self.book.sources(jan))

    def test_confirmed_private_receipt_is_not_an_unanswered_message(self):
        self.book.start()
        now=time.time()
        recv=self.book.folder/"dafeiyu_companion/proactive.db"
        recv.parent.mkdir()
        conn=sqlite3.connect(recv)
        conn.execute("CREATE TABLE incoming(mid TEXT,at REAL)")
        conn.executemany("INSERT INTO incoming VALUES(?,?)",[(str(i),now-370)for i in (1,2,3,4,5)])
        conn.commit()
        conn.close()
        log=self.book.folder/"dafeiyu_runtime/diagnostics.json"
        log.parent.mkdir()
        tag=p.hashlib.sha256(p.ORIGIN.encode()).hexdigest()[:16]
        proof=dict(scope="private",session_hash=tag,at=now-370,outcome="reply",content_status="accepted",phases_ms={"send":250})
        cases=[{},dict(outcome="delivery_failed"),dict(session_hash="other"),dict(at=now-650),dict(phases_ms={})]
        log.write_text(json.dumps(dict(turns=[dict(proof,message_id=str(i))|v for i,v in enumerate(cases,1)])))
        self.book.health(now)
        log.write_text('{"turns":[]}')
        self.book.health(now+180)
        get=lambda:json.loads(p.rows(self.book.db,"SELECT v FROM meta WHERE k='checked'")[0]["v"])
        self.assertEqual((get()['missing_candidates'],get()['receipt_matches']),(4,1))
        self.book.health(now+87000)
        self.assertEqual((get()['missing_candidates'],get()['receipt_matches']),(0,0))

    def test_health_counts_each_outcome_once(self):
        self.book.start()
        now=time.time()
        values=[p.signal("format",k,now-i-10,reason="missing_reply")for i,k in enumerate(("recovered_local","recovered_retry","invalid"))]
        values.extend([values[0],p.signal("format","invalid",now-86500)])
        self.book.check(values)
        self.book.health(now)
        self.book.health(now+180)
        status=json.loads(p.rows(self.book.db,"SELECT v FROM meta WHERE k='checked'")[0]['v'])
        self.assertEqual([status[k] for k in ("format_local","format_retry","format_recovered","format")],[1,1,2,1])

if __name__=="__main__":
    unittest.main()
