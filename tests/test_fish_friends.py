"""The owner's journal, using only simulated FishWorld receipts and local stores."""
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

import test_evening_native
from data.plugins.dafeiyu_dialogue import handovers, meeting_memory
from dafeiyu.life import friends, personal


class FishFriends(unittest.TestCase):
    def test_direction_identity_and_daily_scores(self):
        t=1798243200
        self.assertEqual(friends.peer_key("18"),personal.key("peer","18"))
        records=[("18","海苔",t,1,"消息"),("18","海苔",t+10,1,"消息"),
                 ("18","海苔",t,0,"当面"),("19","海苔",t+180,1,"消息")]
        archive=[dict(kind="peer",at=t+1,label="海苔",detail="已交谈",place=""),
                 dict(kind="peer",at=t-2000,label="海苔",detail="已交谈",place="")]
        result=friends.projection(records*2,archive,0,t+360)
        self.assertEqual(len(result["nodes"]),2)
        self.assertEqual(len(result["legacy"]),1)
        a,b=result["nodes"]
        self.assertTrue(a["distinct"] and b["distinct"])
        self.assertEqual((a["days"],a["mutual"],a["sent"],a["received"],a["score"]),(1,1,1,1,54))
        self.assertEqual((b["received"],b["score"]),(0,52))
        self.assertEqual(result,friends.projection(records,archive,0,t+90000))
        self.assertFalse(friends.projection(records,archive,t+300,t+400)["nodes"])
        self.assertFalse(personal.facts_from_world("world_say",{"fish":"海苔#18"},"[E_LIMIT] 拒绝",t))
        self.assertFalse(friends.impressions(dict(at=t,feelings=[dict(peer="海苔#18",tone="更亲近",why="很轻松")]),personal.clean))

    def test_journal_native_cache_and_scope(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            journal=personal.Journal(root)
            diag=journal.db.parent
            diag.mkdir(parents=True)
            with sqlite3.connect(diag/"learning.db") as db:
                db.executescript("CREATE TABLE context_privacy_clock(id,epoch); INSERT INTO context_privacy_clock VALUES(1,0);"
                                 "CREATE TABLE privacy_barriers(platform,at);")
            db.close()
            now=time.time()-60
            cfg=root/"plugin_data/astrbot_plugin_fishworld/state.json"
            cfg.parent.mkdir()
            origin=personal.ORIGIN
            actor=personal.OWNER
            cfg.write_text(json.dumps({"key_hash":"test-key","binding":{"umo":origin,"sender_id":actor}}))
            context=dict(binding=(origin,"test-key"),scope=friends.digest(origin,"test-key",actor,0),
                         actor=actor,origin=origin,epoch=0,cutoff=0,now=now)
            with handovers.connection(root,context) as conn:
                for speaker in (False,False,True):
                    meeting_memory.put(conn,context,"21","星桥",now,speaker,"不写进图里的原话","消息")
                self.assertEqual(conn.execute("select count(*) from peer_activity").fetchone()[0],2)
            journal.start()
            first=journal.data["network"]["nodes"][0]
            self.assertEqual(first["mutual"],1)
            self.assertNotIn("原话",json.dumps(first,ensure_ascii=False))
            actions=personal.facts_from_world("world_say",{"fish":"星桥#21","invite":True},
                "已说出，星桥现在就能听到。\n你邀请她跟你结伴出去逛：她答应了，你去哪她跟着去。",now)
            packet=dict(source="trusted",at=now,human="",reply="",epoch=0,auto=True,moments=actions,
                        feelings=[dict(peer="星桥#21",tone="更亲近",why="逛书店很轻松"),
                                  dict(peer="星桥#22",tone="想疏远",why="没有发生过")])
            journal.commit(packet)
            self.assertFalse(journal.commit(packet))
            row=journal.data["network"]["nodes"][0]
            self.assertEqual((row["score"],row["crew"],row["impression"]),(60,1,"更亲近"))
            self.assertEqual(journal.search("friends","星桥")["鱼友"][0]["好感参考"],60)
            self.assertTrue(journal.packet("",True,time.time())["鱼友印象"])
            journal.forget("forget_selected",["trusted"])
            self.assertEqual(journal.data["network"]["nodes"][0]["score"],54)
            with handovers.connection(root,context) as conn:
                conn.execute("delete from scopes")
                self.assertEqual(conn.execute("select count(*) from peer_activity").fetchone()[0],0)
            journal.forget("forget_all",[])
            self.assertEqual(journal.data["network"]["nodes"],[])


if __name__=="__main__":unittest.main()
