from pathlib import Path
from types import SimpleNamespace as NS
import sys
import unittest
from unittest.mock import AsyncMock
import data.plugins
data.plugins.__path__.append(str(Path(sys.argv.pop(1))))
from dafeiyu.dialogue.persona import audience_voice, semantic_persona
from dafeiyu.social.contact_policy import allow_balance_action
from data.plugins.dafeiyu_friend_gate.main import FriendGate
from data.plugins.dafeiyu_companion.social import SocialEngine


class Switches(unittest.IsolatedAsyncioTestCase):
    def test_swearing_is_selected_at_assembly_for_private_and_every_group(self):
        card=(Path(__file__).resolve().parents[1]/'persona/live.md').read_text()
        for p in (card,semantic_persona(card)):
            for mode,private,allow in [('off',True,False),('off',False,False),('private_only',True,True),
                                       ('private_only',False,False),('on',False,True)]:
                body=audience_voice(p,mode,private)
                self.assertEqual('当面骂回去' in body,allow)
                self.assertEqual('你他妈有完没完' in body,allow)
                self.assertIn('田阿姨',body)
                self.assertIn('拒绝',body)

    def test_owner_notices_survive_friend_help_switch(self):
        for enabled in (True,False):
            self.assertTrue(allow_balance_action({'kind':'owner'},enabled))
            self.assertEqual(allow_balance_action({'kind':'help'},enabled),enabled)

    def test_friend_request_and_whitelist_scan_use_the_same_mode(self):
        gate=FriendGate.__new__(FriendGate)
        gate.state={'allowed':{'7000000011':{}},'auto_approve_all':True,'denied':{}}
        for mode,unknown in [('all',True),('allowlist_only',False)]:
            gate.config={'friend_auto_accept_mode':mode}
            self.assertTrue(gate.can_approve('7000000011'))
            self.assertEqual(gate.can_approve('7000000022'),unknown)
            self.assertEqual('7000000022' in gate.scoped_users({'7000000022'}),unknown)

    async def test_disabled_comment_uses_public_fallback_and_skips_queued_dm(self):
        engine=SocialEngine.__new__(SocialEngine)
        engine.plugin=NS(config={'qzone_dm_followup_enabled':False})
        engine.context=NS(send_message=AsyncMock())
        self.assertIsNone(await engine.handle_comment(None,None,None))
        await engine.send({},0)
        await engine.tick()
        engine.context.send_message.assert_not_called()
        engine.plugin.config['qzone_dm_followup_enabled']=True
        self.assertTrue(engine.dm_enabled())


if __name__=='__main__':
    unittest.main()
