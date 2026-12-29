"""Private dual-rendering regression. Run with src on PYTHONPATH, no QQ access."""
from pathlib import Path
from contextlib import closing
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest

from dafeiyu.dialogue import old_quotes,qq_bonds
from dafeiyu.dialogue.contracts import TurnContext
from dafeiyu.dialogue.learning import LearningStore
from dafeiyu.memory import qq_transcript
from dafeiyu.memory.exchanges import ExchangeStore
from dafeiyu.runtime.qq_markdown import extract_markdown
from dafeiyu.runtime.qq_markdown_recovery import Recovery


class Transcript(unittest.TestCase):
    def test_verified_supplement_and_forget(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            db=root/'plugin_data'
            uid='1234501'
            origin='dafeiyu-qq:FriendMessage:'+uid
            now=int(time.time())-60
            trail=LearningStore(db/'dafeiyu_dialogue'/'learning.db')
            x=ExchangeStore(db/'dafeiyu_natural_chat'/'interaction.db',clock=lambda:now+6)
            events=[('17','早安','早安，梅花开了'),('18','0808','08:20:13，去看烟花')]
            for mid,before,after in events:
                trail.begin(TurnContext(uid,origin,'dafeiyu-qq',mid,now+1),before)
                self.assertTrue(x.record(uid,origin,mid,before,'听到了',confirmed=True))
            qq_bonds.bootstrap(trail)
            item=Recovery(uid,origin,'17',now,'早安','早安，梅花开了')
            self.assertTrue(qq_transcript.store_recovery(x.path,item))
            self.assertTrue(qq_transcript.store_recovery(x.path,item))
            parsed=extract_markdown('[CQ:markdown,content=08]08[CQ:markdown,content=:20:13，去看烟花]')
            self.assertEqual(parsed.first_legacy,'0808')
            self.assertEqual(parsed.text,events[1][2])
            with closing(sqlite3.connect(x.path.as_uri()+'?mode=rw',uri=True)) as con,con:
                qq_transcript.attach(con,x.path)
                con.execute('BEGIN IMMEDIATE')
                self.assertTrue(qq_transcript.save_verified(con,owner=uid,origin=origin,mid='18',
                    at=now,before='0808',observed='08',complete=parsed.text,now=now+8))
            base=old_quotes.private_rows(root,uid,origin,now+20)
            self.assertEqual({r['human']for r in base},{'早安','0808'})
            rich=old_quotes.private_rows(root,uid,origin,now+20,verified_history=True)
            self.assertEqual({r['human']for r in rich},{e[2]for e in events})
            self.assertEqual({r['observed']for r in rich},{'早安','08'})
            self.assertEqual(x.recall(uid,origin,'你还记得我说过梅花开了吗？')[0]['observed'],'早安')
            self.assertEqual(x.forget(uid,origin,'梅花'),1)
            self.assertFalse(qq_transcript.store_recovery(x.path,item))
            with x.connect() as con:
                self.assertEqual(con.execute('SELECT COUNT(*) FROM qq_transcripts').fetchone()[0],1)
                con.execute('UPDATE exchanges SET confirmed=0')
                self.assertEqual(con.execute('SELECT COUNT(*) FROM qq_transcripts').fetchone()[0],0)


if __name__=='__main__':unittest.main(argv=[__file__])
