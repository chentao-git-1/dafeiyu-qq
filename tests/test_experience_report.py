from contextlib import closing
import csv
import io
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from dafeiyu.runtime.experience import report, save
from dafeiyu.runtime.human_review import export_sample
from dafeiyu.memory.exchanges import ExchangeStore
from dafeiyu.initiative.spontaneous_store import InitiativeStore


class Experience(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.path=self.root/'plugin_data/dafeiyu_dialogue/experience.db'
        self.now=1800000000

    def test_latency_rates_and_daily_actual_sends_are_read_only(self):
        for i,delay in enumerate((1,2,7,None)):
            receipts=[{'text':'私密话','kind':'interim' if i==0 else 'reply','at':self.now+delay}] if delay else []
            save(self.path,str(i),self.now,receipts,i,1 if i==1 else 0,i==1,False)
        store=InitiativeStore(self.root/'plugin_data/dafeiyu_companion/proactive.db',clock=lambda:self.now)
        store.reserve_contact('test');store.finish_contact('test',True)
        before=self.path.read_bytes()
        result=report(self.root,2,self.now+100)
        self.assertEqual((result['first_delivery_p50_ms'],result['first_delivery_p90_ms']),(2000,7000))
        self.assertEqual(result['format_failure_rate'],.25)
        self.assertEqual(result['interim_rate'],.25)
        self.assertEqual(result['delivered'],3)
        self.assertEqual(list(result['daily_initiatives'].values()),[0,1])
        self.assertEqual(before,self.path.read_bytes());self.assertNotIn('私密话'.encode(),before)

    def test_export_redacts_embedded_numbers_and_skips_unconfirmed_and_group(self):
        path=self.root/'plugin_data/dafeiyu_natural_chat/interaction.db'
        store=ExchangeStore(path,clock=lambda:self.now)
        prefix='dafeiyu-qq:FriendMessage:'
        for i,who in enumerate(('7000000001','7000000011','7000000099')):
            store.record(who,prefix+who,str(i),'=问7000000011','收到7000000099',confirmed=True)
        store.record('7000000099',prefix+'7000000099','never','藏起来','未知')
        store.record('7000000099','dafeiyu-qq:GroupMessage:7000000101','group','群消息','群回复',confirmed=True)
        before=path.read_bytes();out=io.StringIO()
        self.assertEqual(export_sample(self.root,out,50,'7000000001',{'7000000011'},random.Random(1)),3)
        value=out.getvalue()
        for raw in ('700000','藏起来','群消息'):self.assertNotIn(raw,value)
        for part in ('爸爸','熟人','新朋友','是否打扰',"'=问"):self.assertIn(part,value)
        self.assertEqual(before,path.read_bytes())

    def test_old_database_requires_matching_delivery_receipt(self):
        path=self.root/'plugin_data/dafeiyu_natural_chat/interaction.db'
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""CREATE TABLE exchanges(qq,origin,message_id,human,reply);
                CREATE TABLE replies(qq,origin,message_id,body);
                INSERT INTO exchanges VALUES ('7000000001','dafeiyu-qq:FriendMessage:7000000001','1','甲','乙');
                INSERT INTO replies SELECT qq,origin,message_id,reply FROM exchanges;
                INSERT INTO exchanges VALUES ('7000000001','dafeiyu-qq:FriendMessage:7000000001','2','丙','丁');""")
        self.assertEqual(export_sample(self.root,io.StringIO(),10,'7000000001',set(),random.Random(1)),1)


if __name__=='__main__':
    unittest.main(argv=['test_experience_report'])
