"""Small offline checks for delivery, current-scene evidence and free expression."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import test_city_overview as fixture
from data.plugins.astrbot_plugin_fishworld import city_overview as city
from data.plugins.dafeiyu_dialogue import world_precheck as pre
from data.plugins.dafeiyu_runtime import inbox
from dafeiyu.initiative import continuity, stickers
from dafeiyu.world.prefetch import current_question


class Checks(unittest.TestCase):
    def test_newest_unanswered_private_turn_only(self):
        now=int(time.time())
        def row(who,mid,text):
            return dict(sender=dict(user_id=who),message_id=mid,time=now-9+mid,
                        message_type='private',message=[dict(type='text',data=dict(text=text))])
        records=[row(inbox.OWNER,1,'早安'),row(inbox.BOT,2,'好呀'),row(inbox.OWNER,3,'/reload'),
                 row(inbox.OWNER,4,'你在忙什么'),row(inbox.OWNER,5,'你在忙什么')]
        self.assertFalse(inbox.ordinary(records[2]))
        rows=inbox.messages({'messages':records},now-60,now)
        with TemporaryDirectory() as tmp, patch.object(inbox, 'privacy_time',return_value=0):
            ledger=inbox.Inbox(Path(tmp).resolve(),180,None)
            ledger.install()
            with patch.object(ledger,'_read',return_value=set()):
                self.assertEqual(ledger.gaps(rows,now-60,now,now-10),[records[-1]])
                self.assertTrue(ledger.claim(['5']))
                ledger.store(['5'],inbox.OPEN)
                self.assertFalse(ledger.claim(['5']))
                self.assertEqual(ledger.gaps(rows,now-60,now,now-10),[])

    def test_evidence_before_acting(self):
        at=datetime(2026,12,22,12,5,tzinfo=fixture.view.BEIJING)
        raw=city.native_text(fixture.page(at))
        base=city.sections(raw)
        diff=city.native_text(fixture.change(at,'上次看过之后：\n12:03  店门口有人经过\n提醒: 带伞\n钱包: 77 贝'))
        merged=city.merge(base,diff,at)
        self.assertIsNotNone(merged)
        self.assertIn('钱包：77 贝',merged[0])
        self.assertIsNone(city.merge(base,city.native_text(fixture.change(at,'街景变了')),at))
        self.assertTrue(current_question('你现在在哪里？'))
        self.assertFalse(current_question('你现在在哪里？帮我买件衣服'))
        self.assertEqual(pre.vacancy('打零工（world_do 填 work 上一班）：同一时间招 8 个，现在 8 个在上班。最早 11:43 有人下班')[:2],(8,8))
        self.assertIsNone(pre.vacancy('> 打零工（world_do 填 work）：招 8 个，现在 8 个在上班'))
        self.assertIsNone(pre.presence(raw,'345',at.timestamp()))

    def test_suggestions_do_not_select_a_reaction(self):
        now=time.time()
        view=continuity.contact_flow([continuity.Said(now-1,"店里打工12345","fishworld"),
                                      continuity.Said(now-12,"还在上班","private_api")],now)
        self.assertIn('工作',view['上两次都提到'])
        self.assertNotIn('12345',str(view))
        self.assertIn('也可以只发文字',stickers.private_options('晚安'))
        self.assertEqual(stickers.private_options(''), '')


if __name__ == '__main__':
    unittest.main(argv=['test_seven_updates'])
