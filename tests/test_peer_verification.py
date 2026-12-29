"""One synthetic owner, no real service or private conversation."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from dafeiyu.life import friend_archive as archive, friend_verify as verify, friends, personal


class Verification(unittest.TestCase):
    def test_identity_ledger(self):
        t=int((time.time()-7200)//60)*60
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            journal=personal.Journal(root)
            directory=journal.db.parent
            directory.mkdir(parents=True)
            state=journal.folder/'astrbot_plugin_fishworld/state.json'
            state.parent.mkdir()
            state.write_text(json.dumps(dict(key_hash='test',binding=dict(
                umo=personal.ORIGIN,sender_id=personal.OWNER))),encoding='utf8')
            with closing(sqlite3.connect(directory/'learning.db'))as c:
                c.executescript("CREATE TABLE context_privacy_clock(id,epoch);"
                    "INSERT INTO context_privacy_clock VALUES(1,0); CREATE TABLE privacy_barriers(platform,at);")
            context=verify.identity(journal)
            with closing(sqlite3.connect(directory/'private_handover.db'))as c,c:
                c.execute("CREATE TABLE scopes(scope TEXT PRIMARY KEY,actor TEXT,origin TEXT)")
                c.execute("INSERT INTO scopes VALUES(?,?,?)",(context[0],personal.OWNER,personal.ORIGIN))
            journal.start()
            with journal.opened()as db:
                for i,name in enumerate(('青石','青石','小云')):
                    db.execute(personal.INSERT_MOMENT,(str(i),'peer',name,'已交谈','',t+i*300+9,'archive:'+str(i),personal.ORIGIN))
            facts=verify.original_facts(journal,context,time.time())
            key=archive.fingerprint(next(x for x in facts if x['label']=='小云'))
            with verify.transaction(journal,context)as db:
                db.execute("INSERT INTO peer_history_links VALUES(?,?,?,?,?,?)",
                           (context[0],key,'',t+600,'unlisted',archive.seal(key)))
                verify.retired(db,context[0],[key])
            journal.reload(refresh=False)
            self.assertEqual([r['name']for r in journal.data['network']['legacy']],['青石'])
            threads={'12':{(t,1,'当面',''),(t+300,1,'当面',''),(t+360,0,'当面','青石')}}
            origins=verify.prepare(journal,context,'青石',{'12'},time.time())
            groups=verify.inspect_pending(journal,context,'青石',time.time())[0]
            conflict=verify.resolve(groups,'青石',{'12':'city','13':'city'},dict(threads,**{'13':threads['12']}))
            self.assertFalse(conflict)
            self.assertFalse(verify.resolve(groups,'青石',origins,{'12':{(t,1,'当面',''),(t,0,'当面','海盐')}}))
            self.assertEqual(verify.apply(journal,context,'青石',origins,threads,time.time()),(2,3))
            self.assertEqual(verify.apply(journal,context,'青石',origins,threads,time.time()),(0,0))
            graph=journal.data['network']
            self.assertEqual(graph['review'],dict(checked=2,matched=2,remaining=0,added=3,peers=1))
            self.assertEqual(graph['nodes'][0]['received'],1)
            self.assertEqual(graph['nodes'][0]['sent'],2)
            self.assertEqual(len(verify.original_facts(journal,context,time.time())),3)
            with journal.opened()as db:
                db.execute(personal.INSERT_MOMENT,('4','peer','小云','已交谈','',t+800,'archive:4',personal.ORIGIN))
            journal.reload(refresh=False)
            self.assertEqual(journal.data['network']['legacy'][0]['count'],1)
            with closing(sqlite3.connect(directory/'learning.db'))as db,db:
                db.execute('update context_privacy_clock set epoch=1')
            with self.assertRaises(PermissionError):verify.apply(journal,context,'青石',origins,threads,time.time())


if __name__=='__main__':unittest.main(argv=[__file__])
