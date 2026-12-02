"""A synthetic FishWorld turn never requests the bound human's relationship growth."""
import unittest
from unittest.mock import AsyncMock

import test_cognition as base


class HeartbeatDialogueGrowth(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.fixture.NativeHooks.asyncSetUp
    asyncTearDown = base.fixture.NativeHooks.asyncTearDown

    async def test_unified_preparation_defers_growth_to_the_authorized_world_hook(self):
        self.plugin.config.update(generation_contract=True, personality_growth_v1=True, learning_v2=True)
        self.plugin.growth_profile = AsyncMock(return_value={"with_current_person": {
            "version": 1, "tendencies": [{"tendency": "只在某位主人私聊中用的称呼"}]}})
        self.context.get_using_provider_async = AsyncMock(return_value=None)
        event = base.fixture.event("【听澜的自主心跳】")
        event.set_extra("fishworld_wake_id", "wake")
        event.set_extra("fishworld_heartbeat_snapshot", {"wake_id": "wake"})
        req = base.fixture.ProviderRequest(prompt=event.message_str, system_prompt="角色卡")
        await base.fixture.NativeHooks.run_hooks(self, event, req)
        self.assertTrue(event.get_extra("dafeiyu_generation_contract"))
        self.assertTrue(event.get_extra("dafeiyu_dialogue_evidence"))
        self.plugin.growth_profile.assert_not_awaited()
        self.assertNotIn("只在某位主人私聊中用的称呼", req.system_prompt)


if __name__ == "__main__":
    unittest.main()
