"""Current-scene handoffs through registered hooks, the native runner and offline HTTP."""
from collections import Counter
from datetime import datetime, timedelta
from functools import partial
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import httpx
import test_private_draw_cache_contract as draw
import test_private_draw_http_contract as wire
from data.plugins.dafeiyu_dialogue import owner_window as ow, private_diary
from data.plugins.dafeiyu_runtime import inbox


SCENE = "太温馨了，给我看看这个画面嘛"
VIEW = "挺惬意呀，看看这里的风景吧"
FRAME = "真好啊，看看这一幅画面呗"
PAIR_DRAFT = "听澜和小湾#101在图书馆窗边各拿一本书，两人同框，竖版中景"


def scene_history():
    # 510 completed turns plus the new request. The aligned window starts at 336.
    rows = draw.windows.history(336)
    for i in range(174):
        rows.append(dict(role="user", content=f"合成提问{i}，看看展柜。"))
        call = dict(id=f"history_{i}", type="function", function=dict(name="world_now", arguments="{}"))
        thinking = [dict(type="think", think="准备查看展柜。")] if i else None
        rows.append(dict(role="assistant", content=thinking, tool_calls=[call]))
        rows.append(dict(role="tool", tool_call_id=call["id"], content=f"合成展柜{i}。"))
        # 101 triples and 58 pairs fold by 260 items. The latest 15 turns stay split.
        bubbles = 3 if i < 101 else 2 if i < 159 else 5
        for j in range(bubbles):
            rows.append(dict(role="assistant", content=f"合成记录{i}-{j}：" + "画面里的柳树在风中摇摆。" * 16))
    return rows


def scene_sections():
    # Together with the normal contract, six synthetic blocks exercise seven projections.
    parts = []
    for name, lead in (("RELATIONSHIP", "合成背景\n"), ("WORLD_PLAN", "合成计划\n"),
                       ("WORLD_FOLLOWUP", ""), ("CONFIRMED_MEETINGS", ""), ("PEER_DIALOGUE", ""),
                       ("LEARNING_DATA", "合成资料：")):
        value = json.dumps({"sample":name})
        parts.append(f"\n<!-- BEGIN_DAFEIYU_{name} -->\n{lead}{value}\n<!-- END_DAFEIYU_{name} -->")
    return "".join(parts)


class SceneHTTP(draw.DrawHandoff):
    bind_transport = wire.PrivateDrawHTTP.bind_transport
    respond = wire.PrivateDrawHTTP.respond
    assert_http = wire.PrivateDrawHTTP.assert_http
    check_other_action = draw.PrivateDrawCache.check_other_action
    check_revoked = draw.PrivateDrawCache.check_revoked

    async def asyncSetUp(self):
        self.sdk, self.bodies, self.windows, self.reuse = [], [], [], []
        self.draft = None

        def client(_config):
            return httpx.AsyncClient(transport=httpx.MockTransport(self.respond), trust_env=False)

        self.enterContext(patch.object(httpx.AsyncHTTPTransport, "handle_async_request",
                                       side_effect=AssertionError("external HTTP forbidden")))
        with patch.object(draw.windows.native.ProviderOpenAIOfficial, "_create_http_client", staticmethod(client)):
            await super().asyncSetUp()

    def record_packet(self, packet):
        super().record_packet(packet)
        savings = draw.pc.WIRE_PREFIX.get().savings
        self.reuse.append((savings.get("reused", 0), savings.get("json_reused", 0)))

    async def complete(self, **packet):
        result = await super().complete(**packet)
        if len(self.packets) == 1 and self.draft:
            function = result.choices[0].message.tool_calls[0].function
            args = json.loads(function.arguments)
            function.arguments = json.dumps(dict(args, prompt=self.draft), ensure_ascii=False)
        return result


class PrivateSceneDrawCache(SceneHTTP):
    async def start_tracked(self):
        # Only synthetic identities and an isolated inbox. Use the real ticket and recall code.
        self.enterContext(patch.multiple(inbox, BOT="22", OWNER="11", ORIGIN=draw.photos.Event.unified_msg_origin))
        directory = self.enterContext(TemporaryDirectory())
        self.incoming = inbox.Inbox(Path(directory).resolve(), 12, self.app.context)
        self.incoming.install()
        self.addAsyncCleanup(self.incoming.close)
        runtime = NS(activated=True, star_cls=NS(inbox=self.incoming))
        get_star = self.drawer.context.get_registered_star
        self.enterContext(patch.object(self.drawer.context, "get_registered_star",
            side_effect=lambda name: runtime if name == "dafeiyu_runtime" else get_star(name)))
        event = self.new_event(SCENE)
        mid = event.message_obj.message_id
        event.message_obj.raw_message.update(self_id="22", user_id="11", message_id=mid)
        self.incoming.begin(event)
        self.assertEqual(event.get_extra(inbox.TOKEN), (mid,))
        self.assertIn(mid, self.incoming.live)
        with patch.object(self, "new_event", return_value=event):
            await self.start(words=SCENE)

    async def test_exclamation_and_current_scene_keep_long_history_and_all_http_fields(self):
        self.history = scene_history()
        self.input_tokens = 123001
        request = partial(draw.windows.native.ProviderRequest, system_prompt=scene_sections())
        with patch.object(draw.windows.native, "ProviderRequest", request):
            await self.start_tracked()
        second = await self.continue_turn()
        self.assertEqual([row[:5] for row in self.windows], [(511, 175, 931, 260, 8), (511, 175, 934, 260, 8)])
        self.assertEqual(self.reuse, [(0, 0), (234, 7)])
        self.assert_aligned(second)
        self.assert_http(2)
        await self.delivered_once()

    async def check_framing(self, route, words, draft):
        self.draft = draft
        await self.start(route, words)
        second = await self.continue_turn()
        self.assert_aligned(second)
        self.assert_http(2)
        call, = second["messages"][-2]["tool_calls"]
        self.assertEqual(json.loads(call["function"]["arguments"])["prompt"], draft)
        await self.delivered_once()

    async def test_short_acknowledgement_and_current_view(self):
        await self.check_framing(ow.PRIMARY, "好呀，给我看看现在的画面吧", "听澜在图书馆窗边翻书")

    async def test_backup_local_view_with_a_single_confirmed_opening(self):
        self.preface = draw.PREFACE
        await self.check_framing(ow.BACKUP, VIEW, "听澜在图书馆窗边，窗外是微风中的柳树")
        self.speech.assert_awaited_once_with(self.event, draw.PREFACE)

    async def test_one_frame_with_a_demonstrative_and_measure_word(self):
        await self.check_framing(ow.PRIMARY, FRAME, "听澜在图书馆窗边，正把书翻到下一页")

    async def test_single_framing_clause_does_not_create_a_second_task(self):
        await self.check_framing(ow.PRIMARY, "看看你现在的样子，半身入镜", "听澜在图书馆窗边翻书，半身入镜")

    async def test_backup_two_people_share_one_vertical_shot(self):
        await self.check_framing(ow.BACKUP, "拍你们俩同框，要竖版", PAIR_DRAFT)

    async def check_ambiguous_group(self, route, words):
        # Use the same first draw as the unambiguous photo requests. A request
        # merely to see the people can still need a real read after the handoff,
        # while keeping the wire-only draw schema for KV cache alignment.
        self.draft = PAIR_DRAFT
        await self.start(route, words)
        second = await self.check_other_action()
        self.assertEqual(self.frames[1:], [("draw_receipt", True), ("draw_receipt", True)])
        self.assertIn(draw.DRAW, draw.names(second))
        self.assertEqual(len(self.bodies), 3)
        final = json.loads(self.bodies[2])
        self.assertEqual(final["messages"][:-2], second["messages"])
        call, receipt = final["messages"][-2:]
        query, = call["tool_calls"]
        self.assertEqual(query["function"]["name"], "world_now")
        self.assertEqual(receipt["tool_call_id"], query["id"])
        self.assertEqual((receipt["role"], receipt["content"]), ("tool", "模拟查询回执"))

    async def test_primary_bare_pair_keeps_the_world_now_receipt(self):
        await self.check_ambiguous_group(ow.PRIMARY, "我看看你们俩")

    async def test_backup_bare_group_keeps_the_world_now_receipt(self):
        await self.check_ambiguous_group(ow.BACKUP, "看看你们")

    async def test_primary_explicit_current_group_view_keeps_the_photo_handoff(self):
        await self.check_framing(ow.PRIMARY, "我想看看你们现在的样子", PAIR_DRAFT)

    async def test_backup_explicit_group_photo_keeps_the_photo_handoff(self):
        await self.check_framing(ow.BACKUP, "拍一张你们的合照", PAIR_DRAFT)

    async def test_same_shot_with_a_second_action_keeps_the_live_tool(self):
        self.draft = PAIR_DRAFT
        await self.start(ow.BACKUP, "拍你们俩同框，顺便查下天气")
        await self.check_other_action()
        self.assertEqual(self.frames[1:], [("draw_receipt", True), ("draw_receipt", True)])

    async def test_photo_plus_another_task_keeps_the_query_executable(self):
        await self.start(words=SCENE + "，再查天气")
        await self.check_other_action()
        self.assertEqual(self.frames[1:], [("draw_receipt", True), ("draw_receipt", True)])

    async def test_unknown_first_clause_cannot_be_discarded_as_an_acknowledgement(self):
        await self.start(words="还是按原计划，给我看看这个画面嘛")
        await self.check_other_action()
        self.assertEqual(self.frames[1:], [("draw_receipt", True), ("draw_receipt", True)])

    async def test_an_action_inside_the_opening_is_not_just_an_exclamation(self):
        await self.start(ow.BACKUP, "挺惬意呀再查下天气，看看这里的风景吧")
        await self.check_other_action()
        self.assertEqual(self.frames[1:], [("draw_receipt", True), ("draw_receipt", True)])

    async def test_second_photo_is_not_a_framing_instruction_or_a_redraw_permission(self):
        await self.start(words=FRAME + "，再拍一张全身照")
        second = await self.continue_turn(receipt=True)
        self.assertEqual(self.frames[1], ("draw_receipt", True))
        self.assertEqual(second["tool_choice"], "auto")
        self.assertCountEqual(draw.names(second), ["world_now", "world_friends", draw.DRAW])
        await self.delivered_once()

    async def test_followup_captured_during_draw_keeps_its_own_query(self):
        self.follow = True
        await self.start(ow.BACKUP, SCENE)
        self.assertTrue(self.ticket.consumed)
        second = await self.check_other_action()
        self.assertIn(draw.FOLLOWUP, second["messages"][-1]["content"])
        self.assertEqual(self.frames[1], ("private", False))

    async def test_media_flag_does_not_close_other_actions(self):
        event = self.new_event(SCENE)
        event.set_extra("jingjing_original_input", {"text":SCENE, "image":True, "directed":False})
        with patch.object(self, "new_event", return_value=event):
            await self.start(words=SCENE)
        await self.check_other_action()
        self.assertEqual(self.frames[1], ("private", False))

    async def test_recall_of_this_exact_ticket_prevents_description_reuse(self):
        await self.start_tracked()
        mid = self.event.message_obj.message_id
        self.incoming.withdrawn_message(dict(post_type="notice", notice_type="friend_recall",
                                             self_id="22", user_id="11", message_id=mid))
        self.assertIn(mid, self.incoming.withdrawn)
        second = await self.continue_turn()
        self.assertNotIn(draw.DRAW, draw.names(second))
        self.assertEqual(self.frames[1], ("private", False))
        # Check the SDK decision before cancelling the separate, still-paused render.
        self.assert_pending()
        stop = self.new_event("取消拍照")
        draw.photos.background.cancel_requested(self.drawer, stop)
        self.assertTrue(stop.get_extra("dafeiyu_picture_stop"))
        await self.finish()
        self.wire.assert_not_awaited()
        self.assertFalse(self.drawer.works.recent("11", self.event.unified_msg_origin))

    async def test_expired_delivery_cannot_regain_the_schema_or_send(self):
        await self.start(words=SCENE)
        self.event.get_extra("dafeiyu_reply_delivery")["expired"] = True
        await self.check_revoked()

    async def test_revoked_conversation_cannot_regain_the_schema_or_send(self):
        await self.start(ow.BACKUP, SCENE)
        self.allowed.clear()
        await self.check_revoked()

    async def test_changed_tool_permissions_preserve_only_the_remaining_action(self):
        await self.start(words=SCENE)
        self.runner.req.func_tool.remove_tool("world_friends")
        second = await self.check_other_action()
        self.assertEqual(draw.names(second), ["world_now"])
        self.assertEqual(self.frames[1], ("private", False))

    async def test_primary_repeat_is_replaced_by_only_one_plain_request(self):
        self.fallback_providers = [self.providers[ow.BACKUP]]
        await self.check_text_retry(draw.DRAW, words=SCENE)
        self.assert_http(3)

    async def test_backup_discards_the_complete_mixed_proposal_and_spoken_claim(self):
        self.preface = draw.PREFACE
        self.fallback_providers = [self.providers[ow.PRIMARY]]
        await self.check_text_retry(("world_now", draw.DRAW), route=ow.BACKUP, words=VIEW)
        self.assert_http(3)
        self.speech.assert_awaited_once_with(self.event, draw.PREFACE)

    async def test_another_mixed_proposal_in_the_only_text_retry_cannot_reopen_tools(self):
        self.fallback_providers = [self.providers[ow.BACKUP]]
        await self.start(words=SCENE)
        self.reply = (draw.DRAW, "world_now")
        complete = self.complete
        proposals = []

        async def reject_text_mode(**packet):
            response = await complete(**packet)
            if len(self.packets) == 2:
                proposals.append(response.choices[0].message.model_copy(deep=True))
            elif len(self.packets) == 3:
                # Keep finish_reason=stop, but include the rejected calls and bogus claim.
                response.choices[0].message = proposals[0]
            return response

        with patch.object(self, "complete", reject_text_mode):
            second = await self.continue_turn(calls=3)
        self.assert_http(3)
        self.assertEqual(self.packets[2], {k:v for k, v in second.items() if k not in ("tools", "tool_choice")})
        final = self.runner.get_final_llm_resp()
        self.assertEqual(final.role, "err")
        self.assertFalse(final.tools_call_name or final.tools_call_args or final.tools_call_ids)
        for target in (self.outputs, final, self.runner.run_context.messages, self.event.sent):
            self.assertNotIn(draw.UNTRUSTED, str(target))
            self.assertNotIn("proposal_", str(target))
        await self.delivered_once()


class PrivateDiaryScene(SceneHTTP):
    """Filter public tools on a real owner excerpt before each native SDK call."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        root = Path(self.enterContext(TemporaryDirectory()))
        folder = root / private_diary.FOLDER
        folder.mkdir(parents=True)
        self.day = (datetime.now(private_diary.TZ) - timedelta(days=1)).date().isoformat()
        self.file = folder / (self.day + ".json")
        self.diary = NS(root=root, context=self.app.context, review_stats=Counter(),
                        natural=lambda: NS(actor_owner=lambda: "11"))
        self.extra_action = False
        self.public = sorted(private_diary.PUBLIC_TOOLS)
        prepare = self.drawer.prepare_drawing

        async def with_diary(event, request):
            for name in self.public:
                request.func_tool.add_tool(draw.FunctionTool(
                    name=name, description="hidden_public_schema_" + name, handler=partial(self.handle, name),
                    parameters={"type":"object", "properties":{}}))
            if self.extra_action:
                # The regular personal-action filter hides this additional, non-diary tool.
                action = draw.FunctionTool(name="world_do", description="synthetic action",
                    handler=partial(self.handle, "world_do"), parameters={"type":"object", "properties":{}})
                action.mcp_server_name = "fish-world"
                request.func_tool.add_tool(action)
                request._dafeiyu_personal_action = {"kind":"sleep", "started_now":True}
            await prepare(event, request)
            self.original = await self.attach_page(event, request, "甲")

        self.enterContext(patch.object(self.drawer, "prepare_drawing", with_diary))

    @staticmethod
    def new_event(words):
        event = draw.DrawHandoff.new_event(words)
        # A current-life photo without a separate city-action intent can recall a page.
        event.set_extra("dafeiyu_world_activity", {"auto":False})
        return event

    async def attach_page(self, event, request, label):
        text = f"{event.message_str}，合成青瓷书签{label}留在展柜上。"
        self.file.write_text(json.dumps(dict(date=self.day, text=text), ensure_ascii=False), encoding="utf-8")
        meta = await private_diary.prepare(self.diary, event, request, {"text":event.message_str})
        page, = request._dafeiyu_diary_pages
        self.assertEqual(page, dict(id=meta["id"], date=self.day, scope="owner", mode="excerpt", text=text))
        self.assertTrue(page["id"].startswith("diary:" + self.day + ":"))
        return dict(page)

    def assert_filtered(self):
        self.assertEqual((len(self.bodies), len(self.sdk)), (len(self.packets), len(self.packets)))
        self.assertEqual(self.live_draw, [True] + [False] * (len(self.packets) - 1))
        self.assertCountEqual(draw.names(self.packets[0]), ["world_now", "world_friends", draw.DRAW])
        self.assertCountEqual(private_diary.PUBLIC_TOOLS.intersection(self.registry.names()), self.public)
        for sdk, packet, body in zip(self.sdk, self.packets, self.bodies):
            for fields in (sdk, packet):
                self.assertTrue(private_diary.PUBLIC_TOOLS.isdisjoint(draw.names(fields)))
            self.assertNotIn(b"hidden_public_schema_", body)
        self.assertTrue(private_diary.PUBLIC_TOOLS.isdisjoint(self.executions))
        self.assertEqual(self.executions.count(draw.DRAW), 1)
        self.assertIsNone(self.runner.req.func_tool.get_tool(draw.DRAW))

    def assert_page(self, index, page):
        messages = str(self.packets[index]["messages"])
        self.assertIn(page["id"], messages)
        self.assertIn(page["text"], messages)

    async def check_private_view(self, route, words):
        await self.start(route, words)
        second = await self.continue_turn()
        self.assert_filtered()
        self.assert_page(0, self.original)
        self.assert_page(1, self.original)
        self.assert_aligned(second)
        self.assert_http(2)
        await self.delivered_once()

    async def test_primary_scene_reuses_only_the_filtered_sdk_tools(self):
        await self.check_private_view(ow.PRIMARY, SCENE)

    async def test_backup_pair_reuses_only_the_filtered_sdk_tools(self):
        self.draft = PAIR_DRAFT
        await self.check_private_view(ow.BACKUP, "拍你们俩同框，要竖版")

    async def test_filtered_public_action_and_redraw_are_discarded_as_one_proposal(self):
        await self.check_text_retry(("world_say", draw.DRAW, "world_now"), route=ow.BACKUP, words=VIEW)
        self.assert_filtered()
        self.assert_http(3)
        for i in range(3):
            self.assert_page(i, self.original)
        self.assertNotIn(b"proposal_", self.bodies[2])

    async def check_private_query(self, *, reused=False):
        second = await self.check_other_action()
        self.assert_filtered()
        if reused:
            self.assertEqual(self.frames[1:], [("draw_receipt", True), ("draw_receipt", True)])
            self.assertCountEqual(draw.names(second), ["world_now", "world_friends", draw.DRAW])
        else:
            self.assertEqual(self.frames[1], ("private", False))
            self.assertCountEqual(draw.names(second), ["world_now", "world_friends"])
        self.assert_page(0, self.original)
        return second

    async def test_replacement_excerpt_on_the_same_day_invalidates_the_offer(self):
        await self.start(words=SCENE)
        replacement = await self.attach_page(self.event, self.runner.req, "乙")
        self.assertNotEqual(replacement["id"], self.original["id"])
        second = await self.check_private_query()
        self.assert_page(1, replacement)
        self.assertNotIn(self.original["text"], str(second))

    async def test_changed_permission_hidden_by_the_same_filter_invalidates_the_offer(self):
        await self.start(words=SCENE)
        self.runner.req.func_tool.remove_tool("world_feed")
        await self.check_private_query()

    async def test_hidden_handler_replaced_in_place_invalidates_the_offer(self):
        await self.start(words=SCENE)
        hidden = self.runner.req.func_tool.get_tool("world_say")
        hidden.handler = partial(self.handle, "synthetic_replacement")
        await self.check_private_query()

    async def test_hidden_parameters_edited_in_place_invalidate_the_offer(self):
        await self.start(ow.BACKUP, VIEW)
        hidden = self.runner.req.func_tool.get_tool("dafeiyu_qzone_publish")
        hidden.parameters["properties"]["hidden_public_schema_target"] = {"type":"string"}
        await self.check_private_query()

    async def test_owner_page_with_no_public_tools_can_still_reuse_the_same_view(self):
        self.public = []
        await self.check_private_view(ow.PRIMARY, SCENE)

    async def test_different_page_with_no_public_tools_is_still_a_new_context(self):
        self.public = []
        await self.start(ow.BACKUP, VIEW)
        replacement = await self.attach_page(self.event, self.runner.req, "乙")
        await self.check_private_query()
        self.assert_page(1, replacement)

    async def test_other_filter_cannot_be_attributed_to_the_diary(self):
        self.extra_action = True
        await self.start(words=SCENE)
        self.assertIsNotNone(self.runner.req.func_tool.get_tool("world_do"))
        await self.check_private_query()

    async def test_diary_does_not_turn_an_additional_query_into_a_photo_only_turn(self):
        await self.start(words=SCENE + "，再查天气")
        await self.check_private_query(reused=True)

    async def change_during_response(self, change):
        req = self.runner.req
        if change == "replace":
            await self.attach_page(self.event, req, "乙")
        elif change == "edit":
            # Keep the original id to catch comparisons by id or object identity alone.
            req._dafeiyu_diary_pages[0]["text"] = "合成青瓷书签已更正。"
        elif change == "clear":
            req._dafeiyu_diary_pages.clear()
        elif change == "forget":
            self.event.set_extra("dafeiyu_semantic_forgetting", True)
        elif change == "identity":
            self.event.get_sender_id = lambda: "12"
        else:
            self.fail("unrecognized privacy transition")

    async def check_inflight(self, change, *, repair=False):
        # Mutate only after MockTransport has received the second HTTP body and
        # before it returns the proposal or malformed text to the SDK.
        route, backup = (ow.BACKUP, ow.PRIMARY) if repair else (ow.PRIMARY, ow.BACKUP)
        self.fallback_providers = [self.providers[backup]]
        await self.start(route, SCENE)
        if not repair:
            self.reply = ("world_feed", draw.DRAW, "world_now")
        complete = self.complete
        observed = []

        async def respond(**packet):
            result = await complete(**packet)
            if len(self.bodies) == 2:
                if repair:
                    result.choices[0].message.content = '{"reply":'
                if change:
                    await self.change_during_response(change)
                observed.append(len(self.packets))
            return result

        with patch.object(self, "complete", respond):
            events = [part async for part in self.runner.step()]
        self.assertEqual(observed, [2])
        self.assertNotIn("tool_call", [part.type for part in events])
        self.assertEqual(self.executions, [draw.DRAW])
        self.assertFalse(self.event.sent)
        self.assertNotIn(draw.UNTRUSTED, str(events))
        self.assertNotIn("proposal_", str(self.runner.run_context.messages))
        if repair:
            retry = getattr(self.runner.req, "_dafeiyu_retry_format", None)
            if not change:
                self.assertEqual(await retry(), draw.windows.native.base.envelope("我在窗边呢。"))
                with self.assertRaises(ValueError):
                    await retry()
                self.assertEqual(len(self.bodies), 3)
                self.assert_page(2, self.original)
            elif callable(retry):
                try:
                    await retry()
                except (ValueError, RuntimeError):
                    pass  # A stale format request may be rejected before transport.
        self.assertLessEqual(len(self.bodies), 3)
        for body in self.bodies[2:]:
            packet = json.loads(body)
            self.assertTrue({"tools", "tool_choice"}.isdisjoint(packet))
            if change:
                self.assertFalse(self.original["id"] in str(packet) or "合成青瓷书签" in str(packet),
                                 "a stale diary was projected into a later request")
        self.assert_filtered()
        self.assert_page(0, self.original)
        self.assert_page(1, self.original)
        self.assert_aligned(self.packets[1])
        self.assert_http(len(self.bodies))
        if change in ("forget", "identity"):
            self.assertFalse(self.job.live())
            await self.finish()
            self.render.assert_awaited_once()
            self.wire.assert_not_awaited()
            self.assertFalse(self.job.archived)
        else:
            await self.delivered_once()

    async def test_unchanged_diary_allows_exactly_one_private_format_repair(self):
        await self.check_inflight(None, repair=True)

    async def test_proposal_after_page_replacement_cannot_replay_old_text(self):
        await self.check_inflight("replace")

    async def test_proposal_after_in_place_correction_cannot_replay_old_text(self):
        await self.check_inflight("edit")

    async def test_proposal_after_page_removal_cannot_replay_old_text(self):
        await self.check_inflight("clear")

    async def test_proposal_after_forgetting_cannot_replay_old_text(self):
        await self.check_inflight("forget")

    async def test_proposal_after_sender_change_cannot_replay_old_text(self):
        await self.check_inflight("identity")

    async def test_repair_after_page_replacement_cannot_replay_old_text(self):
        await self.check_inflight("replace", repair=True)

    async def test_repair_after_in_place_correction_cannot_replay_old_text(self):
        await self.check_inflight("edit", repair=True)

    async def test_repair_after_page_removal_cannot_replay_old_text(self):
        await self.check_inflight("clear", repair=True)

    async def test_repair_after_forgetting_cannot_replay_old_text(self):
        await self.check_inflight("forget", repair=True)

    async def test_repair_after_sender_change_cannot_replay_old_text(self):
        await self.check_inflight("identity", repair=True)

    async def test_no_public_tools_still_guards_a_proposal_after_correction(self):
        self.public = []
        await self.check_inflight("edit")

    async def test_no_public_tools_still_guards_a_repair_after_page_removal(self):
        self.public = []
        await self.check_inflight("clear", repair=True)


if __name__ == "__main__":
    unittest.main(argv=[__file__])
