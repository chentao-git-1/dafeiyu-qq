"""Offline contract tests for Batch 3 KV cache prefix stability optimizations."""
from collections import Counter
import copy
from functools import partial
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import test_private_draw_cache_contract as draw
from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.tool import FunctionTool, ToolSet
from dafeiyu.dialogue import prompt_cache as cache, turn_audit
from dafeiyu.dialogue.context_builder import DATA_POLICY
from dafeiyu.dialogue.generation import request_contract
from dafeiyu.memory.owner_days import ORIGIN
from data.plugins.dafeiyu_dialogue import (
    action_continuity,
    action_state,
    fact_check,
    living,
    owner_window as ow,
    photo_reply,
    private_diary,
    provider_contract as pc,
    turn_progress,
    wire_prefix,
)
from astrbot_plugin_tieba_reader.heartbeat import SESSION as TIEBA_SESSION
from astrbot_plugin_tieba_reader.main import TiebaReader
from openai.types.chat import ChatCompletion


def _make_tool(name, props=None, *, mcp=None, description=None):
    params = {'type': 'object', 'properties': copy.deepcopy(props or {})}
    if mcp:
        tool = MCPTool(
            mcp_tool=NS(name=name, description=description or f'synthetic {name}', inputSchema=params),
            mcp_client=NS(),
            mcp_server_name=mcp,
        )
    else:
        tool = FunctionTool(
            name=name,
            description=description or f'synthetic {name}',
            parameters=params,
        )
    return tool


def _private_tools():
    return ToolSet(tools=[
        _make_tool('world_now', {}, mcp='fish-world'),
        _make_tool('world_do', {'id': {'type': 'string', 'description': '活动编号'}}, mcp='fish-world'),
        _make_tool('world_say', {'fish': {'type': 'string'}, 'text': {'type': 'string'}}, mcp='fish-world'),
        _make_tool('dafeiyu_draw', {'prompt': {'type': 'string'}}, description='画图工具'),
    ])


def _private_event(text='你好呀'):
    extra = dict(dafeiyu_generation_contract=True, dafeiyu_context_epoch=4)
    return NS(
        unified_msg_origin=ORIGIN,
        message_str=text,
        get_sender_id=lambda: '11',
        get_group_id=lambda: '',
        is_private_chat=lambda: True,
        message_obj=NS(message_id='42', raw_message={'post_type': 'message', 'message_type': 'private'}),
        is_stopped=lambda: False,
        get_extra=extra.get,
        set_extra=extra.__setitem__,
    )


def _attach_action_continuity(root, ev, req, *, auto=False, inspection=False, place='', at_home_storage=False):
    plugin = NS(root=root, review_stats=Counter(), context=NS(get_registered_star=lambda _n: None))
    mem = action_state.ActionMemory(plugin, (('scope-1', 'k'), 1))
    if place:
        mem.view.place = place
    turn = dict(
        memory=mem,
        revision=0,
        wardrobe_start=0,
        order=None,
        tidy_version=0,
        decision_started=1800000000.0,
        track_pay=False,
        human=ev.message_str,
        previous='',
        auto=auto,
        said={},
        checked=None,
    )
    ev.set_extra(action_continuity.KEY, turn)
    with patch.object(action_continuity, 'still_bound', return_value=True), \
            patch.object(action_continuity, 'formal_question', return_value=inspection):
        action_continuity.attach(plugin, ev, req)


def _wire_prepare(req, *, owner_pages=False):
    if owner_pages:
        req._dafeiyu_diary_pages = [{'id': 'diary:2027-01-01:abc', 'date': '2027-01-01', 'scope': 'owner', 'text': '私密'}]
    schemas = req.func_tool.openai_schema(omit_empty_parameter_field=False)
    payload = {
        'model': ow.ROUTES[ow.PRIMARY][1],
        'messages': [{'role': 'system', 'content': 'base'}, {'role': 'user', 'content': '你好呀'}],
        'tools': schemas,
        'tool_choice': 'auto',
    }
    provider = NS(provider_config={'provider_source_id': ow.ROUTES[ow.PRIMARY][0], 'model': ow.ROUTES[ow.PRIMARY][1]})
    window = NS(extended=True, lane='owner', can_restore_tools=lambda *_a, **_kw: True)
    private_turn = NS(private_request=req, request=req, private_input=('你好呀', None))
    prefix = wire_prefix._WirePrefix(window, 'nonce-shadow-1', private_turn=private_turn)
    prefix.prepare(provider, payload, {}, private=True)
    return prefix, payload


class ShadowAndStaticSchemaTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_privacy_guards_shadow_wire_tools_byte_identically_and_respect_diary_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Baseline normal private turn with full live tools + action_continuity + turn_progress.
            base_ev = _private_event('随便聊聊')
            base_req = NS(func_tool=_private_tools(), system_prompt='')
            base_ev.set_extra('dafeiyu_native_request', base_req)
            _attach_action_continuity(root, base_ev, base_req, auto=False)
            turn_progress.prepare(base_ev, base_req, 5)
            base_prefix, base_payload = _wire_prepare(base_req)
            base_json = json.dumps(base_payload['tools'], ensure_ascii=False)
            self.assertEqual(base_prefix.mode, 'draw_last')
            self.assertEqual(base_prefix.shadowed_tools, frozenset())

            # Case 1: photo_reply.restrict_redraw removes dafeiyu_draw from req.func_tool, shadows on wire.
            ack_ev = _private_event('好看！')
            ack_ev.set_extra(photo_reply.PRIOR, True)
            ack_req = NS(func_tool=_private_tools(), system_prompt='')
            ack_ev.set_extra('dafeiyu_native_request', ack_req)
            with patch.object(photo_reply, 'private_owner', return_value=True):
                photo_reply.restrict_redraw(ack_ev, ack_req, '好看！')
            self.assertIsNone(ack_req.func_tool.get_tool('dafeiyu_draw'))
            _attach_action_continuity(root, ack_ev, ack_req, auto=False)
            turn_progress.prepare(ack_ev, ack_req, 5)
            ack_prefix, ack_payload = _wire_prepare(ack_req)
            self.assertEqual(ack_prefix.mode, 'private_shadow')
            self.assertEqual(ack_prefix.shadowed_tools, frozenset({'dafeiyu_draw'}))
            self.assertEqual(json.dumps(ack_payload['tools'], ensure_ascii=False), base_json)

            # Case 2: fact_check social narrows world_say from req.func_tool, shadows on wire.
            soc_ev = _private_event('她跟你说了什么呀')
            soc_req = NS(func_tool=_private_tools(), system_prompt='')
            soc_ev.set_extra('dafeiyu_native_request', soc_req)
            token = object()
            soc_plugin = NS(_latest_fact_turn=token, context=NS(get_registered_star=lambda _n: None))
            soc_ev.set_extra(fact_check.KEY, {
                'scope': ('scope-1', 'k'), 'epoch': 4, 'turn': token,
                'packet': {'鱼友往来': {'查询成功': True}}, 'social': {'name': '青禾'},
            })
            with patch.object(fact_check, 'bound', return_value=True), \
                    patch.object(fact_check, 'binding_scope', return_value=('scope-1', 'k')):
                await fact_check.prepare(soc_plugin, soc_ev, soc_req, {'text': '她跟你说了什么呀'})
            self.assertIsNone(soc_req.func_tool.get_tool('world_say'))
            _attach_action_continuity(root, soc_ev, soc_req, auto=False)
            turn_progress.prepare(soc_ev, soc_req, 5)
            soc_prefix, soc_payload = _wire_prepare(soc_req)
            self.assertEqual(soc_prefix.shadowed_tools, frozenset({'world_say'}))
            self.assertIsNone(soc_prefix.draw_offer)
            self.assertEqual(json.dumps(soc_payload['tools'], ensure_ascii=False), base_json)

            # Case 3: inspection in action_continuity removes world_say, shadows on wire.
            insp_ev = _private_event('我测试一下你的回答')
            insp_req = NS(func_tool=_private_tools(), system_prompt='')
            insp_ev.set_extra('dafeiyu_native_request', insp_req)
            _attach_action_continuity(root, insp_ev, insp_req, auto=False, inspection=True)
            self.assertIsNone(insp_req.func_tool.get_tool('world_say'))
            turn_progress.prepare(insp_ev, insp_req, 5)
            insp_prefix, insp_payload = _wire_prepare(insp_req)
            self.assertEqual(insp_prefix.shadowed_tools, frozenset({'world_say'}))
            self.assertEqual(json.dumps(insp_payload['tools'], ensure_ascii=False), base_json)

            # Case 4: Both world_say and dafeiyu_draw shadowed (handovers pattern) -> byte-identical wire tools.
            both_ev = _private_event('都拍到了吗？')
            both_req = NS(func_tool=_private_tools(), system_prompt='')
            both_ev.set_extra('dafeiyu_native_request', both_req)
            removed = [t for t in both_req.func_tool.tools if t.name in ('world_say', 'dafeiyu_draw')]
            wire_prefix.record_shadow_tools(both_req, removed)
            both_req.func_tool = copy.copy(both_req.func_tool)
            both_req.func_tool.tools = [t for t in both_req.func_tool.tools if t.name not in ('world_say', 'dafeiyu_draw')]
            _attach_action_continuity(root, both_ev, both_req, auto=False)
            turn_progress.prepare(both_ev, both_req, 5)
            both_prefix, both_payload = _wire_prepare(both_req)
            self.assertEqual(both_prefix.mode, 'private_shadow')
            self.assertEqual(both_prefix.shadowed_tools, frozenset({'world_say', 'dafeiyu_draw'}))
            self.assertEqual(json.dumps(both_payload['tools'], ensure_ascii=False), base_json)

            # Case 5: PRIVACY BOUNDARY — owner diary loaded: PUBLIC_TOOLS (world_say) MUST NEVER be shadowed!
            diary_prefix, diary_payload = _wire_prepare(both_req, owner_pages=True)
            diary_names = [t['function']['name'] for t in diary_payload['tools']]
            self.assertTrue(private_diary.PUBLIC_TOOLS.isdisjoint(diary_names))
            self.assertNotIn('world_say', diary_prefix.shadowed_tools)
            self.assertIn('dafeiyu_draw', diary_prefix.shadowed_tools)

    def test_world_do_schema_is_static_per_lane(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def render_schema(auto, text, place, at_home_storage):
                ev = _private_event(text)
                req = NS(func_tool=_private_tools(), system_prompt='')
                _attach_action_continuity(root, ev, req, auto=auto, place=place, at_home_storage=at_home_storage)
                tool = req.func_tool.get_tool('world_do')
                return json.dumps(tool.parameters, ensure_ascii=False, sort_keys=True)

            priv_variants = [
                render_schema(False, '休息一下吧', '海边', False),
                render_schema(False, '顺便拿伞带着出门', '家 · 客厅', True),
                render_schema(False, '在家看书', '家 · 卧室', False),
            ]
            self.assertEqual(len(set(priv_variants)), 1)
            self.assertIn('also_carry', priv_variants[0])
            self.assertNotIn('skip_tidy', priv_variants[0])

            auto_variants = [
                render_schema(True, '自主心跳', '海边', False),
                render_schema(True, '自主心跳', '家 · 客厅', True),
                render_schema(True, '自主心跳', '家 · 卧室', False),
            ]
            self.assertEqual(len(set(auto_variants)), 1)
            self.assertIn('also_carry', auto_variants[0])
            self.assertIn('skip_tidy', auto_variants[0])


class CompoundDrawReceiptAndShadowFallbackTests(draw.DrawHandoff):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.script = None

    async def complete(self, **packet):
        if self.script is None:
            return await super().complete(**packet)
        self.record_packet(packet)
        index = len(self.packets)
        action = self.script[index - 1] if index <= len(self.script) else 'text'
        if isinstance(action, tuple):
            calls = [dict(id=f'proposal_{i}', type='function', function=dict(name=name, arguments='{}'))
                     for i, name in enumerate(action)]
            message = dict(role='assistant', content=draw.windows.native.base.envelope(draw.UNTRUSTED), tool_calls=calls)
        elif action != 'text':
            args = ({'prompt': '听澜在窗前翻书', 'presentation': 'story_photo', 'shows_face': True}
                    if action == draw.DRAW else {})
            call = dict(id=f'call_{index}', type='function', function=dict(name=action, arguments=json.dumps(args)))
            message = dict(role='assistant', content=None, tool_calls=[call])
        else:
            message = dict(role='assistant', content=draw.windows.native.base.envelope('我在窗边呢。'))
        usage = dict(prompt_tokens=self.input_tokens, completion_tokens=20, total_tokens=self.input_tokens + 20)
        return ChatCompletion(
            id='fixture', created=0, object='chat.completion', model=packet['model'],
            choices=[dict(index=0, finish_reason='stop' if action == 'text' else 'tool_calls', message=message)],
            usage=usage,
        )

    async def test_compound_draw_reuses_schema_across_all_three_steps(self):
        await self.start(words=draw.REQUEST + '，' + draw.FOLLOWUP)
        self.reply = 'world_now'
        second = await self.continue_turn(allow_tool=True)
        self.assertEqual(self.frames[1], ('draw_receipt', True))
        self.assertEqual(second['tool_choice'], 'auto')
        self.assertEqual(json.dumps(second['tools'], ensure_ascii=False),
                         json.dumps(self.packets[0]['tools'], ensure_ascii=False))
        self.reply = 'text'
        await self.continue_turn(calls=3, allow_tool=True)
        self.assertEqual(self.frames[2], ('draw_receipt', True))
        self.assertEqual(json.dumps(self.packets[2]['tools'], ensure_ascii=False),
                         json.dumps(self.packets[0]['tools'], ensure_ascii=False))
        self.assertEqual(self.executions, [draw.DRAW, 'world_now'])
        self.assertEqual(self.live_draw, [True, False, False])
        await self.delivered_once()

    async def test_compound_draw_discards_repeat_proposal_on_step2_before_runner(self):
        await self.start(words=draw.REQUEST + '，' + draw.FOLLOWUP)
        # Step 2 proposes mixed (world_now, dafeiyu_draw); fallback retry returns plain text.
        self.reply = ('world_now', draw.DRAW)
        second = await self.continue_turn(calls=3, receipt=True)
        self.assertEqual(self.frames[1], ('draw_receipt', True))
        self.assertEqual(self.frames[2], ('draw_receipt', False))
        self.assertIn(draw.DRAW, draw.names(second))
        self.assertNotIn(draw.DRAW, draw.names(self.packets[2]))
        self.assertEqual(self.packets[2]['tool_choice'], 'auto')
        self.assertEqual(self.executions, [draw.DRAW])
        self.assertEqual(self.live_draw, [True, False, False])
        await self.delivered_once()

    async def test_compound_draw_discards_repeat_proposal_on_step3_before_runner(self):
        self.script = [draw.DRAW, 'world_now', draw.DRAW, 'text']
        await self.start(words=draw.REQUEST + '，' + draw.FOLLOWUP)
        # Step 2 runs world_now; Step 3 tries to re-invoke dafeiyu_draw -> caught & retried cleanly.
        await self.continue_turn(calls=2, allow_tool=True)
        await self.continue_turn(calls=4, allow_tool=True)
        self.assertEqual(self.frames[1], ('draw_receipt', True))
        self.assertEqual(self.frames[2], ('draw_receipt', True))
        self.assertEqual(self.frames[3], ('draw_receipt', False))
        self.assertIn(draw.DRAW, draw.names(self.packets[2]))
        self.assertNotIn(draw.DRAW, draw.names(self.packets[3]))
        self.assertEqual(self.executions, [draw.DRAW, 'world_now'])
        self.assertEqual(self.live_draw, [True, False, False, False])
        await self.delivered_once()

    async def test_compound_draw_revoked_job_never_reuses_schema(self):
        await self.start(words=draw.REQUEST + '，' + draw.FOLLOWUP)
        self.allowed.clear()
        self.assertFalse(self.job.live())
        second = await self.continue_turn(allow_tool=True)
        self.assertEqual(self.frames[1], ('private', False))
        self.assertNotIn(draw.DRAW, draw.names(second))
        await self.finish()
        self.wire.assert_not_awaited()

    async def test_shadowed_tool_proposal_is_intercepted_before_runner_and_retried_narrowed(self):
        # Simulate a turn where handovers/restrict_redraw shadowed dafeiyu_draw on wire only.
        self.script = [draw.DRAW, 'text']
        event = self.new_event('好看！')
        self.event = event
        registry = self.registry = ToolSet()
        draw_tool = copy.copy(draw.llm_tools.get_func(draw.DRAW))
        draw_tool.handler = partial(self.handle, draw.DRAW)
        registry.add_tool(draw_tool)
        for name in ('world_now', 'world_friends'):
            registry.add_tool(FunctionTool(
                name=name, description='synthetic ' + name,
                handler=partial(self.handle, name),
                parameters={'type': 'object', 'properties': {}},
            ))
        req = draw.windows.native.ProviderRequest(prompt='好看！', func_tool=registry, contexts=self.history)
        req.conversation = NS(cid='fixture', token_usage=0)
        req._owner_private_memory = True
        event.set_extra('dafeiyu_native_request', req)
        await self.drawer.prepare_drawing(event, req)
        removed = [t for t in req.func_tool.tools if t.name == draw.DRAW]
        wire_prefix.record_shadow_tools(req, removed)
        req.func_tool = copy.copy(req.func_tool)
        req.func_tool.tools = [t for t in req.func_tool.tools if t.name != draw.DRAW]
        turn_progress.prepare(event, req, 5)
        nonce = pc.arm_contract(True)
        req.system_prompt = draw.windows.native.request_contract(req.system_prompt, {}, True, nonce=nonce)
        self.hooks.bind_request(req, nonce, private_chat=True, owner_cache_window=True, human='好看！')
        runner = self.runner = draw.windows.native.ToolLoopAgentRunner()
        await runner.reset(
            self.providers[ow.PRIMARY], req,
            draw.windows.native.ContextWrapper(context=NS(event=event)),
            draw.FunctionToolExecutor(), draw.MainAgentHooks(),
            enforce_max_turns=48, truncate_turns=5, fallback_providers=[],
        )
        events = [part async for part in runner.step()]
        self.assertEqual(self.executions, [])
        self.assertEqual(self.live_draw, [False, False])
        self.assertEqual(len(self.packets), 2)
        self.assertIn(draw.DRAW, draw.names(self.packets[0]))
        self.assertNotIn(draw.DRAW, draw.names(self.packets[1]))
        self.assertEqual(self.frames[0][0], 'private_shadow')
        self.assertEqual(req._dafeiyu_wire_shadow_tools, {})
        self.assertEqual(runner.get_final_llm_resp().role, 'assistant')
        self.assertFalse(any(p.type == 'tool_call' for p in events))


class AutoWakeSystemPrefixTests(unittest.TestCase):
    def _project_wake(self, extra_blocks):
        nonce = 'e' * 32
        flags = dict(fishworld_wake_id='a' * 32, fishworld_manual_wake=False)
        event = NS(message_obj=NS(message_id='fishworld_' + 'a' * 32),
                   get_extra=flags.get, set_extra=flags.__setitem__)
        packet = dict(identity={'actor': '77'}, character={'name': '合成'},
                      current_human_source={'text': '心跳醒来'}, memory=[{'id': 'm1'}])
        base = '固定角色' + (
            f'\n<!-- BEGIN_DAFEIYU_DIALOGUE_V2 -->\n{DATA_POLICY}{cache.DIALOGUE_DATA}'
            f'{json.dumps(packet, ensure_ascii=False)}\n<!-- END_DAFEIYU_DIALOGUE_V2 -->'
        )
        system = request_contract(base, {}, True, nonce, owner_bubbles=False) + extra_blocks + '\n固定规则'
        source = [
            dict(role='system', content=system),
            dict(role='user', content='上一轮唤醒'),
            dict(role='assistant', content='上一轮回复'),
            dict(role='user', content='当前唤醒观察'),
        ]
        payload = dict(messages=source)
        turn_audit.arm(event, nonce)
        try:
            with turn_audit.provider_attempt(nonce):
                pc.constrain_payload(payload, True, private_chat=False, cache_window=True)
        finally:
            turn_audit.finish(event)
        return payload['messages']

    def test_automatic_wake_system_prompt_stays_byte_identical_across_conditional_blocks(self):
        interest = (
            '\n<!-- BEGIN_FISHWORLD_INTEREST -->\n'
            '你的兴趣参考（仅用于空闲时随心挑想做的事，别为凑数机械执行）：\n'
            '1. 喜欢看海边夕阳\n'
            '<!-- END_FISHWORLD_INTEREST -->'
        )
        plan = (
            '\n<!-- BEGIN_DAFEIYU_WORLD_PLAN -->\n'
            '待办计划说明：\n'
            '[{"title": "去公园散步"}]\n'
            '<!-- END_DAFEIYU_WORLD_PLAN -->'
        )
        reflection = (
            '\n<!-- BEGIN_FISHWORLD_REFLECTION -->\n'
            '最近有过一次新发现，有想法时可以顺便反思。\n'
            '<!-- END_FISHWORLD_REFLECTION -->'
        )
        tieba = (
            '\n<!-- BEGIN_FISHWORLD_TIEBA_OPTION -->\n'
            '现在空闲，如果感兴趣也可以用贴吧工具逛逛。\n'
            '<!-- END_FISHWORLD_TIEBA_OPTION -->'
        )
        avatar = (
            '\n<!-- BEGIN_DAFEIYU_AVATAR_POLICY -->\n'
            '头像仅在必要时表达偏好。\n'
            '手记Q版图名为 chibi_blue.png\n'
            '<!-- END_DAFEIYU_AVATAR_POLICY -->'
        )
        baseline = self._project_wake('')
        combos = [
            interest,
            plan,
            reflection + tieba + avatar,
            interest + plan + reflection + tieba + avatar,
        ]
        for extra in combos:
            rows = self._project_wake(extra)
            self.assertEqual(rows[0]['content'], baseline[0]['content'])
        full = self._project_wake(combos[-1])
        tail = full[3]['content']
        for expected in ('喜欢看海边夕阳', '你的兴趣参考', '去公园散步', '待办计划说明',
                         '顺便反思', '贴吧工具', 'chibi_blue.png'):
            self.assertIn(expected, tail)

    def test_tieba_and_living_wrap_conditional_prompt_blocks(self):
        # TiebaReader.heartbeat_option wraps OPTION in BEGIN/END_FISHWORLD_TIEBA_OPTION.
        reader = TiebaReader.__new__(TiebaReader)
        reader.reader = NS()
        session = NS(enabled=False, history=lambda: [], learns_wording=lambda: False, share_text=lambda s: s)
        extra = {TIEBA_SESSION: session}
        ev = NS(get_extra=extra.get, set_extra=extra.__setitem__)
        t1 = FunctionTool(name='tieba_forum', description='b', parameters={'type': 'object', 'properties': {}})
        t2 = FunctionTool(name='tieba_thread', description='r', parameters={'type': 'object', 'properties': {}})
        t1.handler = t2.handler = NS(__self__=reader)
        req = NS(func_tool=ToolSet(tools=[t1, t2]))
        block = reader.heartbeat_option(ev, req, NS())
        self.assertIn('<!-- BEGIN_FISHWORLD_TIEBA_OPTION -->', block)
        self.assertIn('<!-- END_FISHWORLD_TIEBA_OPTION -->', block)

        # living.avatar_context wraps avatar policy in BEGIN/END_DAFEIYU_AVATAR_POLICY.
        liv_ev = _private_event('看看房间')
        liv_req = NS(system_prompt='base', func_tool=ToolSet(tools=[]))
        book = NS(data={'avatar': {'scope': 'scope-1', 'title': '初雪'}, 'moments': []}, avatar_assets={'ok': True})
        ctx = {'peer_scope': ('scope-1', 'k'), 'at': 1800000000, 'moments': []}
        page = {}
        living.avatar_context(None, book, liv_ev, liv_req, ctx, page, {}, {}, '')
        self.assertIn('<!-- BEGIN_DAFEIYU_AVATAR_POLICY -->', liv_req.system_prompt)
        self.assertIn('<!-- END_DAFEIYU_AVATAR_POLICY -->', liv_req.system_prompt)
        self.assertIn('手记头像', page)

    def test_meal_intent_and_fishing_wait_relocate_without_mutating_system_prompt(self):
        meal = (
            '\n<!-- BEGIN_DAFEIYU_MEAL_INTENT -->\n'
            '【给爸爸的现实点餐】麦当劳（麦乐送到家）。\n'
            '【你的私人零花钱】余额100.00元。\n'
            '<!-- END_DAFEIYU_MEAL_INTENT -->'
        )
        fish_wait = (
            '\n<!-- BEGIN_FISHWORLD_FISHING_WAIT -->\n'
            '这竿还没有结束通知，系统四分钟后自动看鱼情。收到本竿结果就可以自行决定下一步。等待时可以照常聊天。\n'
            '<!-- END_FISHWORLD_FISHING_WAIT -->'
        )
        baseline = self._project_wake('')
        for extra in (meal, fish_wait, meal + fish_wait):
            rows = self._project_wake(extra)
            self.assertEqual(rows[0]['content'], baseline[0]['content'])
        full = self._project_wake(meal + fish_wait)
        self.assertIn('【给爸爸的现实点餐】', full[3]['content'])
        self.assertIn('这竿还没有结束通知', full[3]['content'])

        # Private chat with cache_window also relocates DAFEIU_MEAL_INTENT cleanly.
        nonce = 'f' * 32
        packet = dict(identity={'actor': '11'}, character={'name': '合成'},
                      current_human_source={'text': '今天吃什么'}, memory=[])
        base = '固定角色' + (
            f'\n<!-- BEGIN_DAFEIYU_DIALOGUE_V2 -->\n{DATA_POLICY}{cache.DIALOGUE_DATA}'
            f'{json.dumps(packet, ensure_ascii=False)}\n<!-- END_DAFEIYU_DIALOGUE_V2 -->'
        )
        sys_plain = request_contract(base, {}, True, nonce, owner_bubbles=True) + '\n固定规则'
        sys_meal = request_contract(base, {}, True, nonce, owner_bubbles=True) + meal + '\n固定规则'
        m_plain = [dict(role='system', content=sys_plain), dict(role='user', content='今天吃什么')]
        m_meal = [dict(role='system', content=sys_meal), dict(role='user', content='今天吃什么')]
        cache.project_turn_data(m_plain, pc.MARKER, private_chat=True, private_input=('今天吃什么', None), cache_window=True)
        cache.project_turn_data(m_meal, pc.MARKER, private_chat=True, private_input=('今天吃什么', None), cache_window=True)
        self.assertEqual(m_plain[0]['content'], m_meal[0]['content'])
        self.assertIn('【你的私人零花钱】', m_meal[1]['content'])

    def test_sanitized_system_diff_reports_section_and_offset_without_leaking_text(self):
        secret = '绝密私聊原话123456'
        s1 = 'A' * 2048 + '\n<!-- BEGIN_DAFEIYU_LIFE_OVERVIEW -->\n头\n<!-- END_DAFEIYU_LIFE_OVERVIEW -->'
        s2 = s1 + f'\n<!-- BEGIN_FISHWORLD_SPOKEN_TODOS -->\n{secret}\n<!-- END_FISHWORLD_SPOKEN_TODOS -->'
        s3 = 'A' * 2048 + f'\n{secret}\n' + s1[2048:]
        p1, p2, p3 = wire_prefix._system_profile(s1), wire_prefix._system_profile(s2), wire_prefix._system_profile(s3)
        diff_sec = wire_prefix._system_diff(p2, p1)
        self.assertIn('sec:+FISHWORLD_SPOKEN_TODOS', diff_sec)
        self.assertIn('at:2k/', diff_sec)
        self.assertNotIn(secret, diff_sec)
        diff_bare = wire_prefix._system_diff(p3, p1)
        self.assertIn('bare', diff_bare)
        self.assertIn('at:2k/', diff_bare)
        self.assertNotIn(secret, diff_bare)


class WakeIsolationHookTests(unittest.IsolatedAsyncioTestCase):
    async def test_draw_and_own_space_skip_user_intent_on_world_wake(self):
        from data.plugins.astrbot_plugin_dafeiyu_draw import main as draw_mod
        from data.plugins.astrbot_plugin_qzone.core.own_space import OwnSpace

        # DafeiyuDraw.prepare_drawing skips TECHNICAL_ERROR_QUERY and _intent on world wakes.
        drawer = draw_mod.DafeiyuDraw.__new__(draw_mod.DafeiyuDraw)
        drawer._allowed = lambda _e: True
        drawer.works = None
        called_intent = []
        drawer._intent = lambda _e: called_intent.append(True) or {'mode': 'new'}
        drawer._error_context = lambda: NS(get=lambda _e: {'status': 500})
        extra = {'fishworld_wake_id': 'wake-1'}
        ev = NS(
            unified_msg_origin=ORIGIN,
            message_str='给我拍一张自拍，刚才画图报错怎么回事',
            get_sender_id=lambda: '11',
            get_messages=lambda: [],
            get_extra=extra.get,
            set_extra=extra.__setitem__,
        )
        req = NS(system_prompt='base', func_tool=ToolSet(tools=[]))
        await drawer.prepare_drawing(ev, req)
        self.assertEqual(called_intent, [])
        self.assertIn('【由AI判断是否生图】', req.system_prompt)
        self.assertNotIn('【可能的生图表达】', req.system_prompt)
        self.assertNotIn('最近一次画图错误', req.system_prompt)

        # OwnSpace.prepare skips world wakes cleanly without checking/reading Qzone.
        space = OwnSpace.__new__(OwnSpace)
        space.allowed = lambda _e: (_ for _ in ()).throw(AssertionError('should not run on wake'))
        space_req = NS(system_prompt='base')
        await space.prepare(ev, space_req)
        self.assertEqual(space_req.system_prompt, 'base')


if __name__ == '__main__':
    unittest.main()
