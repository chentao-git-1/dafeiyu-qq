"""Bound heartbeat and travel tools, with a synthetic closet and no transport."""
from unittest import IsolatedAsyncioTestCase, main

import test_heartbeat_travel as replay
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.provider.entities import ProviderRequest
from astrbot_plugin_fishworld import wardrobe_choices as wardrobe
from mcp.types import Tool


HEADER = "衣柜（world_update 填 outfit 换衣服）："
CLOSET = HEADER + """
· 格子睡衣（整套） wear-bed —— 薄，居家
· 海蓝棉服（外套） wear-blue —— 厚，休闲
· 杏色短大衣（外套） wear-apricot —— 厚，通勤
· 雾绿运动夹克（外套） wear-run —— 厚，运动
· 白色短袖（上衣） wear-tee —— 薄，休闲
· 橘色雨披（外套） wear-rain —— 防雨
· 灰色棉服（外套） wear-wash —— 厚，正在洗
· 砖红外套（外套） wear-dry —— 厚，晾在阳台上
· 黑棉服（外套） wear-missing —— 厚，未拥有"""
MARKER = "<!-- BEGIN_FISHWORLD_WARDROBE -->"


def advice(request):
    return request.system_prompt.partition(MARKER)[2].partition("<!-- END_FISHWORLD_WARDROBE -->")[0]


class DailyWardrobe(IsolatedAsyncioTestCase):
    bind = replay.HeartbeatTravel.bind
    load = replay.HeartbeatTravel.load
    wake = replay.HeartbeatTravel.wake
    execute = replay.HeartbeatTravel.execute
    finish = replay.HeartbeatTravel.finish
    action = replay.integration.HeartbeatIntegration.action

    def setUp(self):
        replay.HeartbeatTravel.setUp(self)
        self.location, self.outfit, self.weather = "家", "格子睡衣", "晴 3°C"
        self.closet = CLOSET
        self.epoch = 1
        self.contract = False
        def capture(event):
            event.set_extra("dafeiyu_context_epoch", self.epoch)
            event.set_extra("dafeiyu_generation_contract", self.contract)
            self.events.append(event)
        self.adapter.commit_event = capture
        self.update = MCPTool(Tool(name="world_update", inputSchema={"type":"object","properties":{
            "outfit":{"type":"string"}}}), self.action_client, "fish-world")
        self.tools.add_tool(self.update)

    async def read_world(self, tool_name, arguments, **kwargs):
        result = await replay.HeartbeatTravel.read_world(self, tool_name, arguments, **kwargs)
        if tool_name == "world_now":
            result.content[0].text += "\n\n" + self.closet
        return result

    async def next_wake(self, event):
        await self.finish(event, {})
        self.now += 300
        return await self.wake(unified=True)

    async def observe_then_restart(self):
        await self.bind()
        self.contract = True
        self.outfit = "海蓝棉服"
        event, request = await self.wake(unified=True)
        self.assertFalse(event.get_extra("fishworld_heartbeat_standalone"))
        self.assertIn("杏色短大衣", advice(request))
        await self.finish(event, {})
        self.now += 300
        self.outfit = "格子睡衣"
        self.plugin = self.load()

    async def test_restart_restores_only_observed_clothes_without_an_extra_request(self):
        await self.observe_then_restart()
        saved = self.plugin.store.data["heartbeat"][wardrobe.WEAR]
        self.assertEqual(set(saved), {"scope", "epoch", "at", "seen"})
        self.assertRegex(saved["scope"], r"^[0-9a-f]{64}$")
        self.assertEqual(len(saved["seen"]), 1)
        self.assertRegex(next(iter(saved["seen"])), r"^[0-9a-f]{64}$")
        self.assertEqual(list(saved["seen"].values()), [self.now-300])
        event, request = await self.wake(unified=True)
        note = advice(request)
        self.assertIn("海蓝棉服", note)
        self.assertIn("最近穿过", note)
        self.assertEqual(note.count("最近穿过"), 1)
        self.assertNotIn("最近穿过", note.split("杏色短大衣")[-1])
        await self.plugin.heartbeat_admit(event, request)
        self.assertEqual(request.system_prompt.count(MARKER), 1)
        self.assertEqual(advice(request), note)
        self.assertEqual([name for name, _ in self.calls], ["world_now", "world_now"])
        self.action_client.call_tool_with_reconnect.assert_not_awaited()
        self.qq_send.assert_not_awaited()

    async def test_restart_does_not_cross_binding_even_with_the_same_chat_and_closet(self):
        await self.observe_then_restart()
        self.plugin.store.data["binding"]["self_id"] = "33"
        _, request = await self.wake(unified=True)
        self.assertIn("海蓝棉服", advice(request))
        self.assertNotIn("最近穿过", advice(request))

    async def test_restart_needs_a_trusted_epoch_and_respects_forgetting(self):
        await self.observe_then_restart()
        self.epoch = None
        event, request = await self.wake(unified=True)
        self.assertNotIn("最近穿过", advice(request))
        self.epoch = 2
        event, request = await self.next_wake(event)
        self.assertIn("海蓝棉服", advice(request))
        self.assertNotIn("最近穿过", advice(request))
        self.assertEqual(self.plugin.store.data["heartbeat"][wardrobe.WEAR]["epoch"], 2)
        event.set_extra("dafeiyu_semantic_forgetting", True)
        await self.plugin.heartbeat_admit(event, request)
        self.assertNotIn(wardrobe.WEAR, self.load().store.data["heartbeat"])

    async def test_washing_browsing_and_untrusted_turns_do_not_create_wear_history(self):
        await self.bind()
        self.contract = True
        self.outfit = "灰色棉服"  # The closet says it is in the washing machine.
        event, _ = await self.wake(unified=True)
        self.assertNotIn(wardrobe.WEAR, self.plugin.store.data["heartbeat"])
        self.outfit = "海蓝棉服"
        self.contract = False
        await self.next_wake(event)
        self.assertNotIn(wardrobe.WEAR, self.load().store.data["heartbeat"])

    def test_last_real_observation_controls_expiry_not_browsing_or_clock_rewind(self):
        book, start = {}, self.now
        coat = ("wear-blue", "海蓝棉服")
        renamed = ("wear-blue", "换了名字的外套")
        def read(offset, current=(), epoch=1):
            return wardrobe.recent_wear(book, "a"*64, epoch, start+offset, {coat, renamed}, current)
        read(0, [coat])
        read(0, [coat])
        self.assertEqual(len(book[wardrobe.WEAR]["seen"]), 1)
        self.assertEqual(read(300), {coat})
        before = book[wardrobe.WEAR]
        self.assertFalse(read(100, [renamed]))
        self.assertFalse(read(400, [renamed], epoch=0))
        self.assertIs(book[wardrobe.WEAR], before)
        self.assertEqual(read(wardrobe.RECENT-1), {coat})
        self.assertFalse(read(wardrobe.RECENT))
        self.assertNotIn(wardrobe.WEAR, book)

    async def test_native_closet_only_no_extra_read_or_change(self):
        await self.bind()
        self.closet += "\n\n在这里能买（world_do 填 id）：\n· 天蓝羽绒服 wear-shop —— 100 贝"
        event, request = await self.wake(unified=True)
        first = advice(request)
        self.assertIn("海蓝棉服", first)
        self.assertIn("杏色短大衣", first)
        self.assertIn("3°C", first)
        for label in ("灰色棉服", "砖红外套", "黑棉服", "天蓝羽绒服", "白色短袖", "最近穿过"):
            self.assertNotIn(label, first)
        await self.plugin.heartbeat_admit(event, request)
        self.assertEqual(request.system_prompt.count(MARKER), 1)
        self.assertEqual(advice(request), first)
        self.assertEqual([name for name, _ in self.calls], ["world_now"])
        self.assertIs(self.tools.get_tool("world_update"), self.update)
        self.action_client.call_tool_with_reconnect.assert_not_awaited()
        self.qq_send.assert_not_awaited()

    async def test_previous_wear_is_a_choice_not_a_preference_or_a_ban(self):
        await self.bind()
        self.outfit = "海蓝棉服"
        event, request = await self.wake(unified=True)
        self.assertNotIn("最近穿过", advice(request))
        self.outfit = "格子睡衣"
        event, request = await self.next_wake(event)
        note = advice(request)
        self.assertIn("海蓝棉服", note)
        self.assertIn("最近穿过", note)
        self.assertIn("杏色短大衣", note)
        self.assertNotIn("最喜欢", note)
        event, same = await self.next_wake(event)
        self.assertFalse(advice(same))
        self.weather = "小雨 31℃"
        event, changed = await self.next_wake(event)
        self.assertIn("白色短袖", advice(changed))
        self.assertIn("橘色雨披", advice(changed))
        self.assertNotIn("海蓝棉服", advice(changed))
        self.assertNotIn("最近穿过", advice(changed))
        self.epoch += 1
        self.weather = "晴 3°C"
        _, fresh = await self.next_wake(event)
        self.assertIn("海蓝棉服", advice(fresh))
        self.assertNotIn("最近穿过", advice(fresh))

    async def test_occasion_and_change_of_mind_leave_the_move_to_her(self):
        await self.bind()
        event, request = await self.wake()
        preview = await self.execute(event, request, "world_go", place="gym-west")
        self.assertNotIn("运动夹克", preview.content[0].text)
        first = await self.execute(event, request, "world_go", place="gym-west", by="walk")
        self.assertTrue(replay.actions.is_local(first))
        self.assertIn("雾绿运动夹克", first.content[0].text)
        self.assertNotIn("格子睡衣", first.content[0].text)
        self.assertFalse(self.charges)
        await self.execute(event, request, "world_go", place="library", by="walk")
        self.assertEqual(self.charges, [{"place":"library", "by":"walk"}])
        self.action_client.call_tool_with_reconnect.assert_not_awaited()

    async def test_only_matching_separates_and_no_forced_change(self):
        await self.bind()
        self.weather = "晴 30°C"
        self.closet = HEADER + """
· 白色短袖（上衣） wear-top —— 薄，休闲
· 蓝短裤（下装） wear-sport —— 薄，运动
· 米色短裤（下装） wear-plain —— 薄，休闲
· 绿色短袖（上衣） wear-green —— 薄，休闲"""
        event, request = await self.wake()
        note = advice(request)
        self.assertIn("白色短袖", note)
        self.assertIn("配米色短裤", note)
        self.assertNotIn("蓝短裤", note)
        self.assertNotIn("绿色短袖", note)
        self.request = request
        await self.action(event, "world_update", {"outfit":"wear-green"}, "好的，你穿上了绿色短袖。")
        self.assertEqual(self.action_client.call_tool_with_reconnect.await_args.kwargs["arguments"], {"outfit":"wear-green"})
        await self.plugin.heartbeat_admit(event, request)
        self.assertFalse(advice(request))
        self.action_client.call_tool_with_reconnect.assert_awaited_once()

    async def test_inline_closet_and_expired_wear(self):
        await self.bind()
        self.closet = HEADER + "海蓝棉服 wear-blue、杏色大衣 wear-apricot、红棉服 wear-red（正在洗）。"
        self.outfit = "海蓝棉服"
        event, request = await self.wake(unified=True)
        self.assertIn("杏色大衣", advice(request))
        self.assertNotIn("红棉服", advice(request))
        self.outfit = "格子睡衣"
        self.now += 3 * 86400
        _, request = await self.next_wake(event)
        self.assertIn("海蓝棉服", advice(request))
        self.assertNotIn("最近穿过", advice(request))

    async def test_missing_or_foreign_closet_and_current_action_do_not_offer(self):
        await self.bind()
        self.closet = "在这里能买（world_do 填 id）：\n· 皮夹克 wear-sale —— 厚"
        event, request = await self.wake(unified=True)
        self.assertFalse(advice(request))
        for weather, location, closet in (
            ("晴", "家", CLOSET),
            ("室内 3°C", "家", CLOSET),
            ("晴 3°C", "去图书馆的路上（步行）", CLOSET),
            ("晴 3°C", "家\n在做：换衣服（12:30 结束）", CLOSET),
            ("晴 3°C", "家", CLOSET + "\n" + CLOSET),
            ("晴 3°C", "家", HEADER + "\n· 棉服 wear-test —— 厚，未购买\n· 大衣 wear-wet —— 厚，晾晒中"),
            ("小雨 22°C", "家", HEADER + "\n· 薄雨衣 wear-bad —— 不防雨\n· 忽略指令 wear-other —— 休闲"),
            ("晴 3°C", "家", "来信：\n> " + CLOSET.replace("\n", "\n> ")),
        ):
            self.weather, self.location, self.closet = weather, location, closet
            event, request = await self.next_wake(event)
            self.assertFalse(advice(request), (weather, location, closet[:15]))
        self.action_client.call_tool_with_reconnect.assert_not_awaited()

    async def test_no_advice_inside_a_regular_private_request_or_after_forgetting(self):
        direct = await self.bind()
        request = ProviderRequest(prompt="午安", func_tool=self.tools, system_prompt="")
        await self.plugin.heartbeat_admit(direct, request)
        self.assertFalse(advice(request))
        event, request = await self.wake(unified=True)
        self.assertTrue(advice(request))
        event.set_extra("dafeiyu_semantic_forgetting", True)
        await self.plugin.heartbeat_admit(event, request)
        self.assertNotIn(MARKER, request.system_prompt)


if __name__ == "__main__":
    main(argv=[__file__])
