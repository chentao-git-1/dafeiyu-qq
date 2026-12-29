"""No-network checks of speech pause and the private generated-frame review."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch, AsyncMock, Mock

import test_fishworld_followthrough as fixture
from data.plugins.astrbot_plugin_dafeiyu_draw import scene_check
from data.plugins.dafeiyu_message_routes import main as routes


class Media(IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg=dict(
            provider_settings=dict(default_image_caption_provider_id="deepseek-flash"),
            provider_tts_settings=dict(enable=False),
            provider_stt_settings=dict(enable=True),
            agent_runner=dict(config=dict(model=dict(provider_id="deepseek-direct-flash"))),
            provider=[dict(id="deepseek-direct-flash",provider_source_id="deepseek",model="deepseek-flash",
                           enable=True,modalities=["text","image"])])
        self.vision=NS(text_chat=AsyncMock(return_value=NS(completion_text="match")))
        self.ctx=NS(get_config=lambda origin:self.cfg,get_provider_by_id=Mock(return_value=self.vision),
                    get_using_tts_provider_async=AsyncMock())
        self.scene=dict(photo_place="河边",lighting=dict(时段="冬日傍晚",天气="阴"))
        pixels=patch.object(scene_check,"image_material",return_value=("fingerprint",b"jpeg",None))
        self.addCleanup(pixels.stop)
        pixels.start()

    async def frame(self):
        return await scene_check.compare_frame(self.ctx,"private",b"pixels",self.scene)

    async def test_generated_frames_use_verified_direct_route_no_chat_or_tool_context(self):
        old=deepcopy(self.cfg)
        self.assertEqual(await self.frame(),"match")
        self.ctx.get_provider_by_id.assert_called_once_with("deepseek-direct-flash")
        kwargs=self.vision.text_chat.await_args.kwargs
        self.assertEqual(kwargs["contexts"],[])
        self.assertIsNone(kwargs["func_tool"])
        self.assertEqual(kwargs["request_max_retries"],1)
        self.assertIn("冬日傍晚",kwargs["prompt"])
        self.assertTrue(kwargs["image_urls"][0].startswith("data:image/jpeg;base64,"))
        self.assertEqual(old,self.cfg)

    async def test_dedicated_caption_selection_has_priority(self):
        self.cfg["provider_settings"]["default_image_caption_provider_id"]="my-checker"
        await self.frame()
        self.ctx.get_provider_by_id.assert_called_once_with("my-checker")

    async def test_opendesign_reviews_frames_before_any_direct_fallback(self):
        model=self.cfg["agent_runner"]["config"]["model"]
        model.update(provider_id="opendesign-deepseek-flash",fallback_provider_ids=["deepseek-direct-flash","deepseek-flash"])
        self.assertEqual(await self.frame(),"match")
        self.ctx.get_provider_by_id.assert_called_once_with("opendesign-deepseek-flash")
        model["fallback_provider_ids"]=["deepseek-flash"]
        self.assertEqual(scene_check._frame_provider(self.cfg),"opendesign-deepseek-flash")
        model["fallback_provider_ids"]=["deepseek-direct-flash"]
        self.cfg["provider_settings"]["default_image_caption_provider_id"]="my-checker"
        self.assertEqual(scene_check._frame_provider(self.cfg),"my-checker")

    async def test_only_failed_primary_can_send_same_frame_to_verified_backup(self):
        primary="opendesign-deepseek-flash"
        direct="deepseek-direct-flash"
        self.cfg["agent_runner"]["config"]["model"].update(provider_id=primary,fallback_provider_ids=[direct])
        self.cfg["provider_settings"]["default_image_caption_provider_id"]=primary
        backup=NS(text_chat=AsyncMock(return_value=NS(completion_text="match")))
        self.ctx.get_provider_by_id.side_effect={primary:self.vision,direct:backup}.get
        self.vision.text_chat.side_effect=[TimeoutError(),NS(completion_text="mismatch:lighting"),ConnectionError()]
        self.assertEqual(await self.frame(),"match")
        self.assertEqual(self.vision.text_chat.await_args,backup.text_chat.await_args)
        self.assertEqual(await self.frame(),"mismatch")
        self.cfg["provider"][0]["enable"]=False
        self.assertEqual(await self.frame(),"unknown")
        backup.text_chat.assert_awaited_once()

    async def test_disabled_legacy_or_wrong_providers_do_not_reroute(self):
        for kwargs in (dict(enable=False),dict(modalities=["text"]),dict(provider_source_id="other"),
                       dict(model="different")):
            cfg=deepcopy(self.cfg)
            cfg["provider"][0].update(kwargs)
            self.assertEqual(scene_check._frame_provider(cfg),"deepseek-flash")
        self.cfg["agent_runner"]["config"]["model"]["provider_id"]="another"
        self.assertEqual(scene_check._frame_provider(self.cfg),"deepseek-flash")

    async def test_no_configuration_does_not_send_pixels(self):
        self.cfg["provider_settings"]={}
        self.assertEqual(await self.frame(),"unknown")
        self.ctx.get_provider_by_id.assert_not_called()
        self.vision.text_chat.assert_not_called()

    async def test_unknown_keeps_the_existing_strict_travel_rule_without_exposing_errors(self):
        error=ValueError("sensitive-response-body")
        error.status_code=400
        error.code="not-a-safe-code"
        self.vision.text_chat.side_effect=error
        with patch.object(scene_check.logger,"info") as log:
            status=await self.frame()
        self.assertEqual(status,"unknown")
        self.assertTrue(scene_check.withhold_frame(status,dict(travel=True)))
        self.assertNotIn("sensitive-response",str(log.mock_calls))
        self.assertNotIn("not-a-safe-code",str(log.mock_calls))
        self.assertIn("400",str(log.mock_calls))
        self.vision.text_chat.assert_awaited_once()

    async def test_wrong_exterior_lighting_is_still_withheld(self):
        self.vision.text_chat.return_value=NS(completion_text="mismatch:lighting")
        self.assertTrue(scene_check.withhold_frame(await self.frame(),self.scene))
        self.vision.text_chat.side_effect=asyncio.TimeoutError()
        self.assertEqual(await self.frame(),"timeout")

    async def target(self,intent):
        obj=NS(context=self.ctx,is_owner_message=lambda _:True,directory=AsyncMock(return_value={"101":"group"}),
               private_directory=AsyncMock(return_value={}),normalize=lambda s,g:s,normalize_private=lambda s,g:s)
        event=fixture.Event("把这句话念过去")
        args={"session":routes.PLATFORM+":GroupMessage:101","messages":[{"type":"plain","text":"test"}]}
        with patch.object(routes,"output_intent",return_value=intent):
            await routes.MessageRoutes.normalize_group_target(obj,event,NS(name="send_message_to_user"),args)
        self.ctx.get_using_tts_provider_async.assert_not_called()
        self.assertFalse(event.sent)
        return event,args

    async def test_paused_voice_blocks_cross_send_not_authorized_as_text(self):
        e,a=await self.target("voice")
        self.assertEqual(a["messages"],[])
        self.assertIn("暂停",e.get_extra("dafeiyu_group_voice_error"))
        self.assertTrue(self.cfg["provider_stt_settings"]["enable"])

    async def test_plain_message_is_not_subject_to_speech_pause(self):
        e,a=await self.target("text")
        self.assertEqual(a["messages"],[{"type":"plain","text":"test"}])
        self.assertFalse(e.get_extra("dafeiyu_group_voice_error"))


if __name__=="__main__":
    main(argv=[__file__])
