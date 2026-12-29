"""A restored QQ copy belongs to one existing work and follows explicit forgetting."""
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from dafeiyu.life.personal import Journal
from dafeiyu.media.drawing.works import WorkHistory
from dafeiyu.memory.owner_days import OWNER, ORIGIN, DAYS


class GalleryTest(unittest.TestCase):
    def test_recovered_file_is_scoped_and_never_treated_as_generated_original(self):
        with tempfile.TemporaryDirectory() as root:
            journal=Journal(Path(root).resolve())
            images=journal.folder/'astrbot_plugin_dafeiyu_draw/images'
            images.mkdir(parents=True)
            old=time.time()-(DAYS+2)*86400
            history=WorkHistory(images)
            history.begin(OWNER,ORIGIN)
            history.archive.mkdir()
            raw=b'confirmed-qq-copy'
            digest=hashlib.sha256(raw).hexdigest()
            name='drawing-qq-'+digest+'.jpg'
            original='drawing-'+'b'*32+'.png'
            with closing(sqlite3.connect(history.path)) as db,db:
                db.execute('INSERT INTO works VALUES(?,?,?,?,?,?,?,?)',
                           ('old',OWNER,ORIGIN,original,'1'*64,'旧画作',old,'artwork'))
                db.execute('INSERT INTO recovered_photos VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           ('old',OWNER,ORIGIN,original,'1'*64,old,'qq',name,digest,len(raw),10,10,
                            hashlib.md5(raw,usedforsecurity=False).hexdigest(),len(raw),time.time()))
            copy=history.archive/name
            copy.write_bytes(raw)
            src=images/('drawing-'+'a'*32+'.png')
            src.write_bytes(b'current work')
            history.record(OWNER,ORIGIN,src,'今天的画作')
            self.assertEqual(history.resolve(OWNER,ORIGIN,'old')[0],copy)
            self.assertEqual(next(x for x in journal.album(True) if x['id']=='old')['version'],'QQ 发送版')
            with self.assertRaises(ValueError):history.resolve(OWNER,ORIGIN+'1','old')
            copy.write_bytes(b'tampered')
            with self.assertRaises(ValueError):history.resolve(OWNER,ORIGIN,'old')
            copy.write_bytes(raw)
            self.assertEqual(history.forget_selected(OWNER,ORIGIN,['old']),1)
            self.assertFalse(copy.exists())
            with closing(sqlite3.connect(history.path))as db:
                self.assertEqual(db.execute('SELECT count(*) FROM recovered_photos').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM works').fetchone()[0],1)


if __name__=='__main__':
    unittest.main(argv=[__file__])
