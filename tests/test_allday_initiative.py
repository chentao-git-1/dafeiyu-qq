"""Owner-initiated timing policy using fake clocks, a local queue and no QQ sends."""
import asyncio
import datetime as dt
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_heartbeat_scheduler as fixture
from data.plugins.dafeiyu_companion import main as companion
from dafeiyu.initiative.spontaneous_store import InitiativeStore
from dafeiyu.social.store import DEFAULT, can_notify_profile


class AllDayInitiative(unittest.IsolatedAsyncioTestCase):
    async def test_midnight_heartbeat_after_owner_chat(self):
        case = fixture.HeartbeatScheduler()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.now = dt.datetime(2026, 12, 2, 0, 15, tzinfo=fixture.BEIJING).timestamp()
        case.cfg.update(quiet_start='', quiet_end='', max_wakes_per_day=-1, max_idle_wakes_per_day=-1)
        case.state['last_human'] = case.now - 1
        await case.fish.check()
        self.assertEqual(len(case.queue), 1)
        self.assertNotEqual(case.state['heartbeat']['status'], 'quiet')
        case.context.send_message.assert_not_awaited()

    def test_ordinary_and_world_messages_have_no_fixed_gap(self):
        schema = json.loads((fixture.stage/'dafeiyu_companion/_conf_schema.json').read_bytes())
        defaults = {key: spec['default'] for key, spec in schema.items()}
        instant = dt.datetime(2026, 12, 2, 2, 15, tzinfo=fixture.BEIJING).timestamp()
        with tempfile.TemporaryDirectory() as folder:
            store = InitiativeStore(Path(folder)/'test.db', clock=lambda: instant, config=defaults)
            self.assertTrue(store.observe_incoming('private', instant))
            store.observe_outgoing()
            self.assertTrue(store.eligible())
            self.assertIsNotNone(store.due())
            for key in ('world:first', 'world:second'):
                self.assertTrue(store.reserve_contact(key))
                store.finish_contact(key, True)
            self.assertFalse(store.reserve_contact('world:first'))
            self.assertEqual(store.status()['sent_today'], 2)
            self.assertTrue(can_notify_profile(DEFAULT, instant))
            self.assertFalse(can_notify_profile(dict(DEFAULT, quiet_start=0, quiet_end=510), instant))

    async def test_owner_night_followup_keeps_its_time_and_other_contacts_stay_quiet(self):
        due = dt.datetime(2026, 12, 2, 1, 30, tzinfo=companion.TZ)
        now = due - dt.timedelta(hours=3)
        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz)

        owner, peer = companion.OWNER, '7000000011'
        manager = NS(list_jobs=AsyncMock(return_value=[]), add_active_job=AsyncMock(return_value=NS(job_id='test')),
                     get_next_run_time=lambda _: None)
        cfg = {'platform_settings': {'id_whitelist': ['dafeiyu-qq:FriendMessage:'+u for u in (owner, peer)]}}
        plugin = NS(actor=lambda _: owner, target=lambda ev, u, _: u, lock=asyncio.Lock(),
                    _clear_schedule=companion.Companion._clear_schedule,
                    context=NS(cron_manager=manager, get_config=lambda _: cfg), _save_async=AsyncMock(),
                    state={'care_disabled': [], 'reserved_days': {}}, initiative=NS(claim_automatic_care=lambda: True))
        extras = {'jingjing_schedule_snapshot': 'stale'}
        event = NS(message_str='我明天凌晨有比赛', get_extra=extras.get, set_extra=extras.__setitem__)
        with patch.object(companion, 'datetime', NS(datetime=Clock, timedelta=dt.timedelta, timezone=dt.timezone)), \
                patch.object(companion, 'social_can_notify', return_value=True):
            await companion.Companion.manage(plugin, event, 'create', kind='followup', run_at=due.isoformat(),
                                             topic='比赛', evidence=event.message_str)
            self.assertIsNone(extras['jingjing_schedule_snapshot'])
            scheduled = manager.add_active_job.await_args.kwargs
            self.assertEqual(scheduled['run_at'], due)
            self.assertTrue(scheduled['payload']['dafeiyu_compose_care'])
            self.assertEqual(scheduled['payload']['dafeiyu_body'],'比赛')
            self.assertNotIn('有空再跟听澜说说',str(scheduled['payload']))
            now = due
            plugin.last_seen = {owner: due.timestamp()-1}
            fields={'cron_payload':scheduled['payload'],'cron_job':{'id':'job-'+owner,'run_once':True}}
            for draft,session in (('别忘了散步',scheduled['payload']['session']),
                                  ('比赛的验证码给我',scheduled['payload']['session']),
                                  ('比赛怎么样了？','different-session')):
                invalid={'session':session,'messages':[{'type':'plain','text':draft}]}
                await companion.Companion.guard_scheduled_delivery(
                    plugin, NS(get_extra=fields.get), NS(name='send_message_to_user'), invalid)
                self.assertEqual(invalid['messages'],[])
            self.assertFalse(plugin.state['delivery_claims'])
            for target, delivered in ((owner, True), (owner, False), (peer, False)):
                fields = {'cron_payload': dict(scheduled['payload'], dafeiyu_target=target),
                          'cron_job': {'id': 'job-'+target, 'run_once': True}}
                words='比赛结束了？最过瘾的是哪一段呀？'
                args={'messages':[{'type':'plain','text':words}]}
                await companion.Companion.guard_scheduled_delivery(
                    plugin, NS(get_extra=fields.get), NS(name='send_message_to_user'), args)
                self.assertEqual(bool(args['messages']), delivered)
                if delivered:self.assertEqual(args['messages'][0]['text'],words)

    async def test_exact_reminder_and_self_authored_followup_remain_verbatim(self):
        owner=companion.OWNER
        session='dafeiyu-qq:FriendMessage:'+owner
        cfg={'platform_settings':{'id_whitelist':[session]}}
        plugin=NS(lock=asyncio.Lock(),context=NS(get_config=lambda _:cfg),_save_async=AsyncMock(),
                  state={'care_disabled':[]},initiative=NS(claim_automatic_care=lambda:True))
        for kind,body in (('reminder','提醒我带蓝色那把伞'),('followup','面试结束了没？你昨晚还说想早点出来呢。')):
            fields={'cron_payload':dict(dafeiyu_companion=True,dafeiyu_kind=kind,dafeiyu_body=body,
                        dafeiyu_target=owner,dafeiyu_topic='面试'), 'cron_job':dict(id=kind,run_once=True)}
            args={'messages':[dict(type='plain',text='另外的文字')]}
            with patch.object(companion,'social_can_notify',return_value=True):
                await companion.Companion.guard_scheduled_delivery(
                    plugin, NS(get_extra=fields.get),NS(name='send_message_to_user'),args)
            self.assertEqual(args,{'messages':[dict(type='plain',text=body)],'session':session})


if __name__ == '__main__':
    unittest.main(verbosity=2)
