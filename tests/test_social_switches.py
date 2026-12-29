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
        card=(Path(__file__).resolve().parents[1]/'persona/live.md').read_text(encoding='utf-8')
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
        self.assertIsNone(await engine.queue_followup(None,None))
        await engine.send({},0)
        await engine.tick()
        engine.context.send_message.assert_not_called()
        engine.plugin.config['qzone_dm_followup_enabled']=True
        self.assertTrue(engine.dm_enabled())

    async def test_private_bot_guard_caps_registered_and_flagged_bots_without_blocking_humans(self):
        import tempfile
        from dafeiyu.social.store import Store
        from data.plugins.dafeiyu_social.main import DafeiyuSocial
        with tempfile.TemporaryDirectory() as tmp:
            now = [1000.0]
            store = Store(Path(tmp) / 'prefs.db', clock=lambda: now[0])
            store.set_bot('7000000001', '7000000099', 'test-bot')
            plugin = DafeiyuSocial.__new__(DafeiyuSocial)
            plugin.db = store
            plugin.stats = {'bot_allowed': 0, 'bot_suppressed': 0}
            plugin.real_event = lambda ev: True

            def make_ev(uid, mid, is_bot=False):
                stopped = [False]
                ev = NS(
                    get_sender_id=lambda: uid,
                    is_private_chat=lambda: True,
                    message_str='ping',
                    message_obj=NS(message_id=mid, raw_message={'message_id': mid, 'sender': {'is_bot': is_bot}}),
                    stop_event=lambda: stopped.__setitem__(0, True),
                    stopped=stopped,
                )
                return ev

            for i in range(3):
                ev = make_ev('7000000099', f'm{i}')
                await plugin.bot_guard(ev)
                self.assertFalse(ev.stopped[0])
            ev4 = make_ev('7000000099', 'm3')
            await plugin.bot_guard(ev4)
            self.assertTrue(ev4.stopped[0])
            self.assertEqual(plugin.stats, {'bot_allowed': 3, 'bot_suppressed': 1})

            for i in range(5):
                hev = make_ev('7000000011', f'h{i}')
                await plugin.bot_guard(hev)
                self.assertFalse(hev.stopped[0])

            for i in range(4):
                fev = make_ev('7000000088', f'f{i}', is_bot=True)
                await plugin.bot_guard(fev)
                self.assertEqual(fev.stopped[0], i >= 3)


if __name__=='__main__':
    unittest.main()
