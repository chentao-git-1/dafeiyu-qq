"""Offline checks for continuity, visibility, and dated counter-evidence."""
from contextlib import closing
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from dafeiyu.dialogue import growth as g, growth_archive as archive
from dafeiyu.life import personal as p


class Continuity(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.now=time.time()

    def test_private_then_reopened_with_one_receipt(self):
        book=p.Journal(self.root)
        book.db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(book.db.parent/"learning.db")) as db:
            db.executescript("CREATE TABLE context_privacy_clock(id,epoch); INSERT INTO context_privacy_clock VALUES(1,0); CREATE TABLE privacy_barriers(platform,at);")
        book.start()
        spec=importlib.util.spec_from_file_location("handbook",Path(__file__).resolve().parents[1]/"services/tinglan-room/reader.py")
        reader=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        reader.BOOK=book.db
        def save(source,note,receipts=()):
            args=dict(epoch=0,at=self.now,source=source,auto=True,reply="",human="",notes=[note],
                      offered={x["id"]:x["revision"] for x in book.data["pages"]},moments=receipts)
            self.assertTrue(book.commit(args))
            self.assertFalse(book.commit(args))
        save("one",dict(kind="goal",title="想学做鱼汤",steps=["挑鱼","煮汤"],share="surprise",focus="试味道"))
        row=book.search("living",auto=True)["目录"][0]
        self.assertFalse(book.search("living")["目录"])
        self.assertFalse(reader.pages(p.ORIGIN))
        self.assertFalse(book.sources(self.now))
        self.assertNotIn("鱼汤",repr(book.packet("鱼汤",False,self.now)))
        edit=dict(kind="goal",id=row["id"],revision=1)
        save("two",dict(edit,state="paused",share="open",setback="食材不够",instead="先练习清汤"))
        self.assertEqual(reader.pages(p.ORIGIN)[0]["path"]["instead"],"先练习清汤")
        self.assertEqual(book.packet("上回的鱼汤",False,self.now)["可自主调整"][0]["state"],"paused")
        save("three",dict(edit,state="done",revision=1))
        self.assertEqual(book.data["pages"][0]["state"],"paused")
        receipt=dict(kind="cooking",label="清汤",detail="完成",at=self.now)
        save("four",dict(edit,revision=2,state="open",via="cooking",change="想先学会调味"),[receipt])
        proof=reader.pages(p.ORIGIN)[0]["path"]["receipt"]
        self.assertEqual(proof,reader.life_list(p.ORIGIN)[0][0]["ref"])
        path=book.search("living",row["id"])["目录"][0]["历次记录"]
        self.assertEqual(len(path),2)
        self.assertIn("关联回执",path[-1])
        self.assertEqual(len(book.search("living",row["id"],auto=True)["目录"][0]["历次记录"]),3)
        with book.opened() as db:
            records=[json.loads(r[0])for r in db.execute("SELECT snapshot FROM edits ORDER BY rev")]
        self.assertEqual(len(records),3)
        self.assertIsNone(reader.shared_path(records[0]))
        self.assertEqual(records[0]["path"]["steps"],records[-1]["path"]["steps"])
        book.forget("forget_selected",[row["id"]])
        self.assertFalse(book.data["pages"])

    def test_old_views_survive_new_outcome_and_optional_reflection(self):
        store=g.GrowthStore(self.root/'growth.db',lambda:self.now)
        rows=g.world_experiences(dict(scope='a'*64,actions=[
            dict(id=g.digest(i),version=1,at=self.now-(6-i)*86400,activity='fishing',
                 outcome='failed' if i==0 else 'completed') for i in range(5)]))
        store.reconcile(g.GLOBAL,rows[:4])
        claim=store.claim(g.GLOBAL)
        hold=dict(decision='hold',tendency='',when='',counterweight='',target_id='',evidence_ids=[],
                  reason='还想再试试。',reflection=dict(evidence_ids=claim["packet"]["new_evidence_ids"][:1],
                    situation='风大的时候',next_time='想换个位置'))
        store.finish(claim,hold,True)
        self.now+=86500
        rows[-1]['at']=self.now-60
        rows[-1]['day']=g.day(rows[-1]['at'])
        store.reconcile(g.GLOBAL,rows)
        new=store.claim(g.GLOBAL)
        self.assertIn('想换个位置',repr(new['packet'].get('上次想法（只供对照）')))
        current=store.current(g.GLOBAL)
        view=archive.materialize(store,g.GLOBAL,{})
        scene=archive.scene(archive.apply_view(current,view),'钓鱼','world')
        self.assertIn("耐心",repr(scene))
        self.assertIn("未成功",repr(scene))
        self.assertEqual(store.current(g.GLOBAL),current)
        self.assertFalse(archive.apply_view(dict(current,revision=9),view))


if __name__=='__main__':
    # The isolated runner supplies the plugin directory as a positional argument.
    unittest.main(argv=[__file__])
