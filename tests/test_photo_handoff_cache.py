"""Exercise the real local reservation and receipt with a paused render and fake delivery."""
import json
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import test_cache_layout as fixture
from astrbot.core.agent.tool import FunctionTool, ToolSet
from data.plugins.astrbot_plugin_dafeiyu_draw import background
from data.plugins.dafeiyu_dialogue import photo_reply as photo, turn_progress


OLD = "给我一张你的自拍"
DIRECT = "拍一张你那边的照片"
SCENE = "嗯嗯，给我看看这个场景吧"
REACTION = "太温馨了，给我看看这个画面嘛"
ANSWER = "原来如此，看看那个场景呀"
FOCUS = "让我看看你在家的样子，只露上半身"
RETAKE = "再拍一张你的照片"
GROUP = "我想看看你们现在的样子"
ANGLE = "换个角度，再拍一张"
TOGETHER = "你们俩，拍张合影吧"


class StandalonePhoto(unittest.TestCase):
    def test_one_current_view_or_single_shot(self):
        for words in (
            OLD, DIRECT, "想看你的照片", SCENE, "唉，看看周围的环境", "听澜，来个画面",
            "好呀, 展示一下这个画面吧", "哇哦，想看看眼前的景色", FOCUS,
            "给我看看你那边现在的场景，只看风景", "想看看你现在的样子，全身入镜",
            "看看你现在的样子，按你今天的穿搭", "看看你今天的穿搭，拍张全身照",
            "给我看看今天的穿搭，拍张全身照", "拍张半身照", "拍张你的单人照",
            "拍你们的合影", "拍一张合照，要竖版", "拍你们俩同框", "拍张背影",
            RETAKE, "重拍一张", "重新拍一张全身照", "随手拍一张",
        ):
            with self.subTest(words=words):
                self.assertIs(photo.standalone_photo_request(words), True)

    def test_both_the_reaction_and_the_view_must_be_complete(self):
        for words in (
            REACTION, "挺惬意呀，看看这一幕的场景吧", "真好啊，看看这一幅画面呗",
            "哇真美，看看这里的风景呀", "是啊，看看这边的环境哦", "没错，看看现在的现场吧",
            "那就好，看看那里的景色呢", "确实，展示一下当下的场景吧", "还挺好看的呀，看看整个画面哈",
            "这也太有爱了啊，给我看看这一张画面嘛",
        ):
            with self.subTest(words=words):
                self.assertTrue(photo.standalone_photo_request(words))
        for words in (
            "太温馨了，看看情况", "真好啊，看看现在的状态", "没错，查询状态",
            "真想去，看看这里的风景呀", "真好啊，看看这个场景有几个人", "太漂亮了，看看现场还有谁",
            "是啊，看看那个订单的状态", "真好，看看这一幅画面再解释一下", "太好了帮我买下，看看这个场景",
            "真好啊，看看你换装后的样子", "真美呀，看看明天的景色", "确实，看看这两张画面",
            "太温馨了啊啊啊，看看这个画面", "真美，看看这里的风景呀呀呀", "哇，真美，看看这里的风景呀",
        ):
            with self.subTest(words=words):
                self.assertFalse(photo.standalone_photo_request(words))

    def test_fixed_answers_and_scene_terms_do_not_admit_actions_or_old_images(self):
        for words in (
            ANSWER, "可以啊，看看那幅风景吧", "真不错，看看现在的景象呢", "辛苦了，我想看这边的景色",
            "哈哈哈，看看这种场景喔", "我明白了呀，给我看看那一幕的画面", "行，看看附近景观",
            "你说得对，看看那边的环境", "好主意，看看场景噢", "听起来不错哟，看看这时的画面吧",
        ):
            with self.subTest(words=words):
                self.assertTrue(photo.standalone_photo_request(words))
        for words in (
            "原来如此，看看那个情况呀", "真不错，看看现在的状态", "辛苦了，看看外面有没有人",
            "可以啊，看看上次那幅风景吧", "哈哈，看看昨天的场景", "嘿嘿，看看相册里那张照片",
            "好主意，去看看附近的景观", "我懂了，看看那个场景，发给她", "你说得对，查一下现场",
            "行了别拍了，看看那个场景", "辛苦了要记得休息，看看风景", "可以啊，看看那两幅画面",
            "明白了，看看那边的环境吗", "真不错呀呀呀呀，看看这个画面", "没事，看看这边的景色喔喔喔",
        ):
            with self.subTest(words=words):
                self.assertFalse(photo.standalone_photo_request(words))

    def test_group_alone_cannot_close_the_turn(self):
        for start in ("看看", "我看看", "让我看看", "给我看看", "想看看", "我想看看", "看一下", "看一眼"):
            for group in ("你们", "你俩", "你们俩", "你们两个", "你们两人"):
                words = start + group
                with self.subTest(words=words):
                    self.assertIsNone(photo.PHOTO_ONLY.fullmatch(words))
                    for extra in ("", "吧", "呀！", "的资料", "现在的状态", "昨天的照片", "聊了什么", "，然后去上班"):
                        self.assertFalse(photo.standalone_photo_request(words + extra))
                    self.assertFalse(photo.standalone_photo_request("原来如此，" + words + "啊"))
                    for extra in ("的合影", "同框", "现在的样子"):
                        self.assertTrue(photo.standalone_photo_request(words + extra))

    def test_single_shot_or_explicit_group_view(self):
        for words in (
            GROUP, "你们俩合个影", "拍一张你俩的合照", "拍张你们两人的全身合影", "你俩来一张合照",
            "再来一张", "再来一张全身合影", ANGLE, "换个视角再拍一张自拍", "再拍一张，只拍你自己",
            "拍张侧脸", "拍张你的正脸", "拍张脸部特写", "比个耶，拍一张", "对镜拍张自拍",
            "从头到脚拍一张", "我想看一张你的半身照", "只拍风景", "只拍眼前的景色", "拍张窗外的夜景",
        ):
            with self.subTest(words=words):
                self.assertTrue(photo.standalone_photo_request(words))

    def test_conversational_lead_requires_a_single_camera_action(self):
        for words in (
            "好的，拍一张", "那拍张吧", "那就拍一个吧", "那你拍个照", "那你就拍一下", "那么，再拍一张",
            "那就再拍一张", "现在拍张合照吧", "那你们一起拍一张", TOGETHER, "可以，合个影",
            "那好，自拍一张", "请拍一张给我看看", "帮我拍一下", "一起拍一张", "这个角度，拍一张",
            "你自己拍一张吧", "给我拍一张看看", "拍个照看看", "拍一张给我看看", "自拍一张", "合个影",
        ):
            with self.subTest(words=words):
                self.assertTrue(photo.standalone_photo_request(words))
        for words in (
            "来一个", "来一张", "那你们看看", "你们俩，看看", "那就再来一个", "帮我拍", "这个角度",
            "可以，拍一下她", "那你换一身再拍一张", "小湾，拍张合影吧", "请给她拍一张", "拍一下肩膀",
            "拍一个视频", "帮我拍一张车票", "那你们一起拍两张", "你们俩，拍张合影发给她",
            "这个角度，拍一张然后换个角度再拍", "那就拍一个给我看看资料", "帮我拍一个，算了",
        ):
            with self.subTest(words=words):
                self.assertFalse(photo.standalone_photo_request(words))

    def test_another_action_or_an_ambiguous_reference_keeps_tools(self):
        for words in (
            "我看看", "让我看看", "看看他们", "看看你和她", "看看你们俩吗？", "我想你们俩", "你们俩",
            "我想看看你们的聊天记录", "你们的照片呢", "你们俩合个影发给她", "你俩各拍一张",
            "我看看你俩的合影，拍张全身照", "我看看你们俩，再买瓶水", "给我一张你和小湾的合照",
            "再来", "再来两张", "再来一张上次的照片", "再发一张", "换个角度", "先换衣服再来一张",
            "换个地方，再拍一张", "换个机位，再拍两张", "重拍一张，发空间", "拍张侧脸，再拍正脸",
            "笑着去上班，拍张自拍", "去窗外拍张夜景", "只拍风景，查一下天气", "只拍风景，别拍了",
        ):
            with self.subTest(words=words):
                self.assertFalse(photo.standalone_photo_request(words))

    def test_no_open_clause_name_action_question_or_second_image(self):
        for words in (
            None, [], 1, "", "好的", "来个", "看看", "看看这张图", "看看周围有什么",
            "好吧，看看周围的环境吗？", "给我看看这个场景？", "“看看这个场景吧”",
            "好，看看这个场景，再查天气", "去客厅，看看这个场景吧", "别拍，来个画面",
            "明天，看看周围的环境", "看看你那边，现在去店里", "看看你那边，窗外有雨吗",
            "让我看看你在家的样子，再帮我查天气", "看看你上班几点结束", "看看你在家做饭的样子然后去上班",
            "看看你今天的穿搭，换上红外套", "换个造型，拍张单人照", "给我看看你试穿那件衣服的样子",
            "拍你和小湾的合影", "来张小湾#101的单人照", "再拍一张，发给她", "重拍一张发空间",
            "拍两张合影", "重拍一组", "拍张半身照，再拍张全身照", "再发上一张", "来一张",
            "重拍一张，替换上次的照片", "拍张侧颜，算了", "看看你现在的样子\n全身入镜",
            "嗯" * 5000 + "，看看这个场景吧",
        ):
            with self.subTest(words=words):
                self.assertIs(photo.standalone_photo_request(words), False)

    def test_unknown_text_cannot_hide_behind_an_opening_or_frame(self):
        for request in (SCENE, REACTION, ANSWER, FOCUS, ANGLE, TOGETHER):
            first, second = request.split("，")
            for extra in ("再查天气", "换衣服", "帮我买菜", "去客厅", "再拍一张", "不拍了", "发给她"):
                for words in (extra + request, request + extra, first + extra + "，" + second,
                              first + "，" + extra + second, first + "，" + extra + "，" + second):
                    with self.subTest(words=words):
                        self.assertFalse(photo.standalone_photo_request(words))


class PhotoHandoff(unittest.IsolatedAsyncioTestCase):
    async def reserve(self, words=DIRECT):
        event = self.event = fixture.f.event(words)
        tools = ToolSet()
        for name in ("dafeiyu_draw", "world_now"):
            tools.add_tool(FunctionTool(name=name, description="fixture", parameters={"type":"object","properties":{}}))
        self.req = NS(_dafeiyu_progress_event=event, func_tool=tools)
        event.set_extra("dafeiyu_native_request", self.req)
        event.set_extra("dafeiyu_draw_request", self.req)
        event.set_extra("dafeiyu_generation_contract", True)
        self.job, self.parts, self.finish = await fixture.CacheLayout.launch_picture(self, event, tools)
        self.raw = event.get_extra("dafeiyu_draw_outcome")
        self.assertEqual(self.raw, self.parts[0]["text"])
        self.text = "\n\n".join(part["text"] for part in self.parts)
        self.assertIsNone(tools.get_tool("dafeiyu_draw"))
        self.assertIsNotNone(tools.get_tool("world_now"))

    def check(self, expected, content=None, *, old_pending=None):
        for body in (self.raw, self.parts) if content is None else (content,):
            args = self.req, self.event.message_str, body
            self.assertIs(photo.pending_photo_reply(*args), expected if old_pending is None else old_pending)
            self.assertIs(photo.cacheable_photo_handoff(*args), expected)

    async def test_native_handoff_and_both_content_forms_without_storage_reads(self):
        await self.reserve(OLD)
        with patch.object(self.job, "current_epoch", side_effect=AssertionError("storage")), \
                patch.object(self.job.plugin.works, "begin", side_effect=AssertionError("storage")):
            for content in (self.raw, self.text, self.parts):
                self.check(True, content)
            self.event.set_extra(turn_progress.KEY, ["这边正好有光。"])
            for content in (self.raw, self.text, self.parts):
                projected, = turn_progress.project([dict(role="tool", content=content)], self.req)
                self.check(True, projected["content"])
                self.check(False, content, old_pending=True)
        self.job.plugin.context.send_message.assert_not_awaited()
        await self.finish()
        self.check(False)

    async def test_admitted_bare_group_keeps_query_but_not_a_second_render(self):
        from data.plugins.astrbot_plugin_dafeiyu_draw.main import DafeiyuDraw

        for words in ("看看你们", "我看看你们俩吧", "给我看看你俩", "让我看一眼你们两个呀"):
            with self.subTest(words=words):
                await self.reserve(words)
                self.assertTrue(self.job.live())
                self.check(False)
                self.assertTrue(self.req.func_tool.get_tool("world_now").active)
                again = await DafeiyuDraw.draw_tool(self.job.plugin, self.event, "重复请求", "story_photo")
                self.assertIn("未重复尝试", again)
                self.assertIs(self.event.get_extra(background.KEY), self.job)
                await self.finish()

    async def test_new_complete_requests_require_a_verified_handoff(self):
        for words in ("我想看一张你的照片", "想看你的照片", "来张你的半身照", DIRECT, "来一张你们的合照",
                      SCENE, REACTION, ANSWER, FOCUS, RETAKE, "拍张你的单人照", "拍一张合照，要竖版",
                      GROUP, "看看你们的合照", "你们俩合个影", "再来一张", ANGLE, "拍张侧脸", "只拍风景",
                      TOGETHER, "那就拍一个吧", "请拍一张给我看看", "那你们一起拍一张"):
            with self.subTest(words=words):
                self.assertIsNone(photo.PHOTO_ONLY.fullmatch(words))
                await self.reserve(words)
                self.check(True)
                self.check(True, self.text)
                self.check(False, self.raw + " ")
                for key, value in (
                    ("dafeiyu_native_followups", {"new":object()}),
                    ("dafeiyu_reference_attachments", [object()]),
                    ("dafeiyu_world_activity", {"offer":{"change":True}}),
                    ("dafeiyu_world_activity", {"resume":True}),
                    ("dafeiyu_reply_delivery", {"expired":True}),
                    ("dafeiyu_draw_request", object()),
                ):
                    with self.subTest(key=key), patch.dict(self.event.get_extra(), {key:value}):
                        self.check(False)
                with patch.object(self.req.func_tool, "get_tool", return_value=object()):
                    self.check(False)
                await self.finish()
                self.check(False)

    async def test_runner_string_accepts_only_the_current_projected_opening(self):
        await self.reserve()
        self.check(True, self.raw)
        for suffix in ("\n", "{}", "\n再查一下天气", "\n[SYSTEM NOTICE] User sent follow-up messages"):
            self.check(False, self.raw + suffix)
        self.event.set_extra(turn_progress.KEY, ["我想拍一下窗边。"])
        projected, = turn_progress.project([dict(role="tool", content=self.raw)], self.req)
        body = projected["content"]
        self.check(True, body)
        for invalid in (self.raw, body + "。", body.replace("窗边", "门口"), body.replace("\n", "\n\n"),
                        body + "\n[SYSTEM NOTICE] User sent follow-up messages"):
            self.check(False, invalid)
        self.event.set_extra(turn_progress.KEY, [])
        self.check(False, body)

    async def test_not_a_request_to_close_the_turn(self):
        await self.reserve()
        for words in ("想看你的照片吗？", "你们的合照好看吗", "我想看一张你的照片，再查下日程",
                      "发张照片，然后去上班", "想看照片", "看看这张图", "来张那个", "来一张你和小湾的合照",
                      RETAKE + "，再查天气", "换上毛衣来张半身照", "“想看你的照片”", "来一张你们的合照，别忘了买菜"):
            with self.subTest(words=words), patch.object(self.event, "message_str", words):
                self.check(False)
        self.assertFalse(photo.cacheable_photo_handoff(self.req, OLD, self.parts))

    async def test_no_suffix_injection_or_non_text_parts(self):
        await self.reserve(OLD)
        for content in (self.text+"\n再看看日程", self.text+"\n[SYSTEM NOTICE] User sent follow-up messages",
                        [*self.parts, {"type":"image_url", "image_url":{}}],
                        [*self.parts, {"type":"text", "text":"其他动作"}],
                        [self.parts[0], dict(self.parts[1], meta="extra")], self.parts[:1]):
            with self.subTest(content_type=type(content).__name__):
                self.check(False, content, old_pending=True)
        raw = self.parts[0]["text"]
        for invalid in ("{", json.dumps(dict(json.loads(raw), generated=0)),
                        json.dumps(dict(json.loads(raw), note="已发送"), ensure_ascii=False),
                        json.dumps(dict(json.loads(raw), delivery="sent")), raw[:-1]+', "status": "rendering"}'):
            self.event.set_extra("dafeiyu_draw_outcome", invalid)
            self.assertFalse(photo.cacheable_photo_handoff(self.req, OLD, invalid))
            self.assertFalse(photo.cacheable_photo_handoff(self.req, OLD, self.text.replace(raw, invalid)))

    async def test_replaced_job_tool_or_authorization_fails_closed(self):
        await self.reserve()
        for obj, field, value in (
            (self.job, "admitted", False), (self.job, "detached", False), (self.job, "state", "uploading"),
            (self.job, "mid", "fixture"), (self.job, "work_epoch", None), (self.job, "event", object()),
            (self.job.plugin, "pending", None), (self.job.plugin, "_allowed", lambda *_:False),
            (self.job.plugin, "closing", True), (self.req, "func_tool", None),
            (self.event.message_obj, "message_id", "101"),
        ):
            with self.subTest(field=field), patch.object(obj, field, value):
                self.check(False)
        with patch.object(self.job, "live", side_effect=RuntimeError("unavailable")):
            self.check(False)
        self.check(True)
        stop = fixture.f.event("先不拍了")
        stop.message_obj.message_id = "102"
        background.cancel_requested(self.job.plugin, stop)
        self.assertTrue(self.job.cancelled)
        self.check(False)

    async def test_new_intent_expiry_and_changed_request(self):
        await self.reserve()
        for key, value in (
            ("dafeiyu_native_followups", {"new":object()}), ("agent_stop_requested", True),
            ("dafeiyu_reply_delivery", {"expired":True}),
            ("dafeiyu_reply_delivery", {"deadline":time.monotonic()-1}),
            ("dafeiyu_world_activity", {"cancelled":True}), ("dafeiyu_privacy_action", "forget"),
            ("dafeiyu_world_activity", {"resume":True}), ("dafeiyu_world_activity", {"intent":"change"}),
            ("dafeiyu_world_activity", {"offer":{"change":True}}), ("dafeiyu_reference_attachments", [object()]),
            ("dafeiyu_native_request", object()), ("dafeiyu_draw_request", object()),
            ("dafeiyu_context_epoch", 3), ("dafeiyu_semantic_forgetting", True),
            ("dafeiyu_draw_tool_called", False), ("dafeiyu_generation_contract", False),
            ("jingjing_original_input", {"text":DIRECT, "image":True}),
        ):
            with self.subTest(key=key):
                with patch.dict(self.event.get_extra(), {key:value}):
                    self.check(False)
                self.check(True)
        with patch.object(self.req, "_dafeiyu_interrupted_followups", lambda:(), create=True):
            self.check(False)

    async def test_native_inbox_withdrawal_is_checked_in_memory(self):
        await self.reserve()
        inbox = NS(live={"100"}, withdrawn=set(), captures={}, closed=False)
        runtime = NS(activated=True, star_cls=NS(inbox=inbox, flow=NS(fresh=lambda key, epoch:epoch==1)))
        original = self.job.plugin.context.get_registered_star
        self.event.set_extra("dafeiyu_incoming_ticket", ("100",))
        self.event.set_extra("dafeiyu_flow_key", "fixture")
        self.event.set_extra("dafeiyu_flow_epoch", 1)
        with patch.object(self.job.plugin.context, "get_registered_star",
                          side_effect=lambda name:runtime if name=="dafeiyu_runtime" else original(name)):
            self.check(True)
            with patch.dict(self.event.get_extra(), {"dafeiyu_flow_epoch":2}):
                self.check(False)
            with patch.dict(inbox.captures, {"100":{"101":object()}}):
                self.check(False)
            inbox.withdrawn.add("100")
            self.check(False)
            inbox.withdrawn.clear()
            inbox.live.clear()
            self.check(False)


if __name__ == "__main__":
    unittest.main(argv=[__file__])
