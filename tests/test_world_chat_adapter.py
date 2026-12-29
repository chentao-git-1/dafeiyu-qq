"""Exercise the FishWorld state adapter and the actual owner-chat entry point without a transport."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import test_verified_fish_dialogue as verified
import test_fishworld_followthrough as fish_fixture
from data.plugins.dafeiyu_dialogue import fact_check, route_receipts
from data.plugins.dafeiyu_dialogue.world_observation import binding_scope


class StateAdapter(unittest.IsolatedAsyncioTestCase):
    async def test_partners_belong_to_the_recorded_activity(self):
        with TemporaryDirectory() as work:
            plugin, _, world = fish_fixture.app(Path(work))
            event = fish_fixture.Event("你们现在在干嘛呢")
            scope = binding_scope(plugin.context, event)
            raw = world.view()
            raw.update(fish="听澜#1111", crew=None, weather={"sky": "晴"},
                       doing={"name": "看海", "with": ["听澜#1111", "檀月#9104", "檀月#9104", {}, "旧数据"]},
                       side=[{"name": "泡茶"}, {"name": "等水开", "with": "檀月#9104"}])
            with patch.object(world, "view", return_value=raw):
                view = await route_receipts.current_route(plugin.context, event, scope, details=True)
                self.assertEqual(view["crew"], [])
                self.assertEqual(view["sky"], "晴")
                self.assertEqual(view["activities"][0]["with"], ["檀月#9104"])
                self.assertNotIn("with", view["activities"][1])
                self.assertNotIn("with", view["activities"][2])
                self.assertIsNone(await route_receipts.current_route(plugin.context, event, "other", details=True))


class OrdinaryChat(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = verified.Delivery.asyncSetUp
    asyncTearDown = verified.Delivery.asyncTearDown
    run_hooks = verified.Delivery.run_hooks

    async def test_ordinary_chat_through_request_and_delivery(self):
        f = verified.base.fixture
        self.plugin.config.update(generation_contract=True, chat_model_verification=False, response_review="off")
        self.context.get_using_provider_async = AsyncMock(return_value=NS(text_chat=AsyncMock()))
        for human, draft in [("我妈问我到家了吗，我真烦", "连着问好几遍，确实容易烦。"),
                             ("你回复得好认真呀", "被你看出来了。"),
                             ("在干嘛呢", "歇着呢，想赖一会儿。")]:
            with self.subTest(human=human):
                event = f.event(human)
                event.message_obj.raw_message["message_type"]="private"
                fish = NS(config={}, store=NS(data={"binding": {"umo": event.unified_msg_origin, "group_id": "",
                          "sender_id": str(event.get_sender_id())}, "key_hash": "fixture", "talk_at": {"檀月#9104": 1}}))
                registered = self.context.get_registered_star
                world = fish_fixture.World()
                req = f.ProviderRequest(prompt=human, system_prompt="trusted persona", func_tool=fish_fixture.toolset(world))
                with patch.object(self.context, "get_registered_star", side_effect=lambda name:
                                  NS(activated=True, star_cls=fish) if name == "astrbot_plugin_fishworld" else
                                  NS(activated=True, star_cls=self.plugin) if name == "dafeiyu_dialogue" else registered(name)), \
                     patch.object(self.plugin.provider_contracts, "install", return_value=True), \
                     patch.object(fact_check, "current_route", new_callable=AsyncMock) as fetch:
                    fetch.return_value = verified.Verify.view(self, "家", "休息")
                    await self.run_hooks(event, req)
                    self.assertIsNotNone(event.get_extra(fact_check.KEY))
                    checkin = human == "在干嘛呢"
                    self.assertEqual("聊近况" in req.system_prompt, checkin)
                    self.assertEqual("BEGIN_DAFEIYU_WORLD_FACT_CHECK" in req.system_prompt, checkin)
                    response = NS(completion_text=verified.base.envelope(draft), tools_call_name=[])
                    await self.plugin.review_response(event, response)
                    self.assertEqual(response.completion_text, draft)
                    self.assertEqual(fetch.await_count, int(checkin))
                    if checkin:
                        own_words="休息着呢，我想再赖一会儿。"
                        author=AsyncMock(return_value=NS(completion_text=json.dumps({"parts":[own_words]})))
                        req._dafeiyu_word_provider=NS(text_chat=author)
                        args = dict(messages=[dict(type="plain", text="我在电影院。"), dict(type="plain", text="你呢？")])
                        await self.plugin.review_tool_message(event, NS(name="send_message_to_user"), args)
                        self.assertEqual([m["text"] for m in args["messages"]], [own_words, "你呢？"])
                        author.assert_awaited_once()
                        self.assertIsNone(author.await_args.kwargs['func_tool'])
                        self.assertIn("休息",json.loads(author.await_args.kwargs['prompt'])['事实组'][0]['依据'])
                        self.context.get_using_provider_async.return_value.text_chat.assert_not_awaited()
                        self.plugin.config.update(chat_model_verification=True, response_review="enforce")
                        free = "这颗脑袋今天决定放假，谁劝都没用。"
                        reviewer = AsyncMock(return_value='{"decision":"accept","issues":[],"revisions":[]}')
                        with patch.object(self.plugin, "provider_call", reviewer):
                            await self.plugin.reviewed(event, [free], event.unified_msg_origin)
                            packet = json.loads(reviewer.await_args.args[1])
                            self.assertEqual(packet["materials"]["fishworld_status"]["activities"], [{"name": "休息"}])
                            self.assertEqual(await fact_check.wording(self.plugin, event, free), free)
                            reviewer.assert_awaited_once()
                            # The accepted paraphrase belongs only to the observation the reviewer saw.
                            check = event.get_extra(fact_check.KEY)
                            check.update(view=None, view_read=False, dirty=True)
                            fetch.return_value = verified.Verify.view(self, "面馆", "洗碗")
                            self.assertNotEqual(await fact_check.wording(self.plugin, event, free), free)
                self.assertEqual(world.log, [("world_now",{})] if checkin else [])
                if checkin:
                    self.assertEqual(self.plugin.review_stats['private_current_parallel'], 1)
                    self.assertIsNone(event.get_extra('dafeiyu_direct_reads'))
                event.send.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
