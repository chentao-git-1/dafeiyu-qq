import datetime as dt
from pathlib import Path
import tempfile
import unittest
from dafeiyu.initiative.spontaneous_store import InitiativeStore, TZ


class ContactBudget(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/'proactive.db'
        self.now=dt.datetime(2026,12,5,23,58,tzinfo=TZ).timestamp()
        self.cfg={'initiative_daily_soft_cap':2,'initiative_min_gap_minutes':0}
        self.store=self.open()

    def open(self):
        return InitiativeStore(self.path,clock=lambda:self.now,config=self.cfg)

    def send(self,key):
        self.assertTrue(self.store.reserve_contact(key))
        self.store.finish_contact(key,True)

    def test_cap_blocks_evaluation_across_restart_and_resets_at_beijing_midnight(self):
        self.send('ordinary:one');self.send('world:two')
        self.store=self.open()
        self.assertIsNone(self.store.due())
        self.assertFalse(self.store.claim_evaluation(self.store.day(self.now),0,0))
        self.assertEqual(self.store.timing_context()['initiative_today'],2)
        self.now+=120
        self.assertIsNotNone(self.store.due())
        self.assertEqual(self.store.timing_context()['initiative_today'],0)

    def test_zero_cap_and_independent_gap(self):
        self.cfg.update(initiative_daily_soft_cap=0,initiative_min_gap_minutes=1)
        self.send('world:one')
        self.assertFalse(self.store.contact_available())
        self.now+=60
        self.assertTrue(self.store.contact_available())
        self.cfg['initiative_min_gap_minutes']=0
        for i in range(7):self.send(str(i))
        self.assertTrue(self.store.contact_available())

    def test_inflight_contact_reserves_last_slot_without_counting_failure(self):
        self.cfg['initiative_daily_soft_cap']=1
        self.assertTrue(self.store.reserve_contact('a'))
        self.assertFalse(self.store.reserve_contact('b'))
        self.store.finish_contact('a',False)
        self.assertEqual(self.store.timing_context()['initiative_today'],0)
        self.send('b')

    def test_agreed_care_retains_separate_gate(self):
        self.send('a');self.send('b')
        self.assertTrue(self.store.claim_automatic_care())
        self.assertEqual(self.store.timing_context()['initiative_today'],2)


if __name__=='__main__':
    unittest.main(argv=['test_contact_budget'])
