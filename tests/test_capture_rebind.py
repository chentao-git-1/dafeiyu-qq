"""Verify a plugin reload without real traffic."""
import asyncio
from contextlib import ExitStack
import unittest
from unittest.mock import patch
from test_fast_private import Event, internal, runtime, contract


class Capture(unittest.IsolatedAsyncioTestCase):
    async def test_registered_callback_rebind_does_not_serialize_or_capture_background(self):
        rt=object.__new__(runtime.DafeiyuRuntime)
        rt.work_hooks=[]
        manager=runtime.session_lock_manager
        rt.original_session_lock=manager.acquire_lock
        human,world,work=Event(),Event(),Event()
        session=human.unified_msg_origin
        wake='d'*32
        for e in (world,work):
            e.message_obj.message_id='fishworld_'+wake
            e.extra.update(fishworld_background_scope=(session,wake),fishworld_wake_id=wake)
        work.extra.update(fishworld_heartbeat_snapshot=dict(work_notice=True,wake_id=wake,scope=(session,'local')))
        with ExitStack() as ctx:
            capture=ctx.enter_context(patch.object(internal,'try_capture_follow_up',return_value='human'))
            for name in ('register_active_runner','unregister_active_runner','prepare_follow_up_capture'):
                ctx.enter_context(patch.object(internal,name))
            ctx.enter_context(patch.object(manager,'acquire_lock',rt.original_session_lock))
            def bind():
                ctrl=contract.ProviderContracts(queue_owner=lambda:rt)
                ctrl.install_runner()
                ctx.callback(ctrl.close)
                return ctrl
            first=bind()
            rt._install_world_queues()
            first.close()
            second=bind()
            self.assertTrue(rt.parallel_world_ready())
            self.assertEqual(internal.try_capture_follow_up(human),'human')
            self.assertIsNone(internal.try_capture_follow_up(world))
            self.assertIsNone(internal.try_capture_follow_up(work))
            capture.assert_called_once_with(human)
            async def run():
                async with manager.acquire_lock(session):
                    a=runtime.WORLD_TURN.set(world)
                    try:
                        async with manager.acquire_lock(session):
                            b=runtime.WORLD_TURN.set(work)
                            try:
                                async with manager.acquire_lock(session):pass
                            finally:runtime.WORLD_TURN.reset(b)
                    finally:runtime.WORLD_TURN.reset(a)
            await asyncio.wait_for(run(),1.5)
            with patch.object(internal,'try_capture_follow_up',lambda event:None):
                self.assertFalse(rt.parallel_world_ready())
            second.close()
            self.assertTrue(rt.parallel_world_ready())
            self.assertIsNone(internal.try_capture_follow_up(world))


if __name__=='__main__':unittest.main(argv=['test_capture_rebind'])
