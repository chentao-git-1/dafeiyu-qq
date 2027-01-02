"""Cache metrics for a private photo contain only the observed SDK state."""
import unittest
from unittest.mock import patch

import test_cache_layout as fixture
from astrbot.api import logger


class DrawChoiceRetry(unittest.IsolatedAsyncioTestCase):
    launch_picture = fixture.CacheLayout.launch_picture
    native_owner_handoff = fixture.CacheLayout.native_owner_handoff
    background_turn = fixture.CacheLayout.background_turn

    async def asyncSetUp(self):
        self.rows = []
        self.enterContext(patch.object(logger, "info", self.record))

    def record(self, template, *args, **kwargs):
        if isinstance(template, str) and template.startswith("[cache-round]"):
            line = template % args
            self.assertNotRegex(line, "dafeiyu_draw|world_now|synthetic|自拍|后台生成中|tool_call_id")
            self.rows.append(dict(s.split("=", 1) for s in line.split() if "=" in s))

    def layouts(self):
        return [(r.get("prefix"), r.get("draw_schema"), r.get("draw_choice")) for r in self.rows]

    async def test_retained_schema_reports_the_actual_auto_choice_only_on_the_handoff(self):
        await self.native_owner_handoff()
        self.assertEqual(self.layouts(), [("draw_last", None, None), ("draw_pending", "retained", "auto")])
        self.assertEqual(self.rows[-1]["step_change"], "stable")
        self.assertEqual(len({r["turn"] for r in self.rows}), 1)

    async def test_retained_schema_without_the_runner_guard_still_reports_none(self):
        await self.native_owner_handoff(guarded=False)
        self.assertEqual(self.layouts(), [("draw_last", None, None), ("draw_pending", "retained", "none")])

    async def test_unconfirmed_scope_retains_only_live_descriptions(self):
        await self.background_turn()
        self.assertEqual(self.layouts(), [("draw_last", None, None), ("draw_pending", "live", "none")])

    async def test_other_actions_are_not_counted_as_pending_photo_steps(self):
        await self.background_turn("给我一张你的自拍，再查天气")
        self.assertEqual(self.layouts(), [("draw_last", None, None), ("private", None, None)])

    async def test_unsupported_choice_is_counted_only_when_the_provider_reports_usage(self):
        await self.native_owner_handoff("unsupported")
        self.assertEqual(self.layouts(), [("draw_last", None, None), ("draw_text", "plain", None)])

    async def test_rejected_auto_proposal_and_plain_reply_have_separate_usage(self):
        await self.native_owner_handoff("ignored", backup=True)
        self.assertEqual(self.layouts(), [
            ("draw_last", None, None), ("draw_pending", "retained", "auto"), ("draw_text", "plain", None)])
        self.assertEqual([r["tool_calls"] for r in self.rows], ["1", "1", "0"])


if __name__ == "__main__":
    unittest.main(argv=[__file__])
