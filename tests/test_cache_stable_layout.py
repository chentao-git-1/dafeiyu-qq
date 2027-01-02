"""Offline prefix checks with synthetic messages, offers and action receipts."""
from copy import deepcopy
import json
import sys
from types import SimpleNamespace as NS
import unittest

import data.plugins
data.plugins.__path__ = [sys.argv.pop(1), *data.plugins.__path__]
from data.plugins.dafeiyu_dialogue import provider_contract as provider, world_activity
from astrbot_plugin_fishworld import commitments, fishing_history, growth_actions, promise_progress
from astrbot_plugin_fishworld.wardrobe_choices import comparisons
from dafeiyu.dialogue import prompt_cache as cache
from dafeiyu.dialogue.context_builder import DATA_POLICY
from dafeiyu.dialogue.generation import request_contract
from dafeiyu.world import drink_receipts


NOW = 1800000000
LIFE = '今天实际日程的简短目录，仅用于相关近况；不是每轮话题或台词，计划不等于完成，详情按需查dafeiyu_self：'


def block(name, body):
    return f'\n<!-- BEGIN_{name} -->\n{body}\n<!-- END_{name} -->'


def state():
    binding = dict(umo='test:FriendMessage:77', sender_id='77', session_id='77', self_id='55',
                   platform_id='test', group_id='', message_type='FriendMessage')
    return dict(binding=binding, key_hash='a' * 64)


def fishing(won):
    data = state()
    cast = [(NOW-120)*1000, (NOW-60)*1000, '海边·南湾', '活虾饵', won]
    data['growth_actions'] = {'scope': growth_actions.scope_for(data),
                              fishing_history.KEY: {'epoch': 3, 'rows': [cast]}}
    text = fishing_history.reference(data, 3, NOW, '海边·南湾')
    assert text
    return block('FISHWORLD_FISHING_HISTORY', text.removeprefix('\n'))


def wardrobe(temp):
    ideas = comparisons({('wear-blue', '海蓝棉服（外套）'): {'保暖'}}, set(), temp, '晴')
    return block('FISHWORLD_WARDROBE', f'衣柜参考（室外晴 {temp:g}°C）。{ideas}。'
                 '可以照旧穿、重穿或换个风格，随心情决定。这里只是选项，实穿以最新状态和回执为准。')


def promises(at):
    data = state()
    assert commitments.create(data, 3, commitments.note_steps('先去钓鱼，然后去超市买菜。'), at, {'turn': 'fixture'})
    extra = {'dafeiyu_context_epoch': 3}
    event = NS(get_extra=extra.get, set_extra=extra.__setitem__)
    return promise_progress.present(data, event, {}, True, NOW)


class StableLayout(unittest.TestCase):
    def project(self, extra='', *, lane='wake', tools=False, enabled=True, human='这会儿准备去哪儿？'):
        nonce = 'd' * 32
        flags = dict(fishworld_wake_id='a' * 32, fishworld_manual_wake=lane == 'manual')
        event = NS(message_obj=NS(message_id='fishworld_' + 'a' * 32),
                   get_extra=flags.get, set_extra=flags.__setitem__)
        private = lane == 'private'
        packet = dict(identity={'actor': '77'}, character={'name': '合成'},
                      current_human_source={'text': human}, memory=[{'id': 'fixture-memory'}])
        base = '固定角色' + block('DAFEIYU_DIALOGUE_V2', DATA_POLICY + cache.DIALOGUE_DATA
                               + json.dumps(packet, ensure_ascii=False))
        system = request_contract(base, {}, True, nonce, owner_bubbles=private) + extra + '\n固定规则'
        source = [dict(role='system', content=system), dict(role='user', content='上一轮'),
                  dict(role='assistant', content='之前的答复'), dict(role='user', content=human)]
        if tools:
            call = dict(id='call', type='function', function=dict(name='world_now', arguments='{}'))
            source.extend([dict(role='assistant', content='', tool_calls=[call]),
                           dict(role='tool', tool_call_id='call', content='本轮原始回执')])
        original = deepcopy(source)
        payload = dict(messages=source)
        if not private:
            provider.turn_audit.arm(event, nonce)
        try:
            with provider.turn_audit.provider_attempt(nonce):
                provider.constrain_payload(payload, True, private_chat=private, cache_window=enabled,
                                           private_input=(human, None) if private else (None, None),
                                           private_request=NS(_dafeiyu_history_window=NS(wire_kept=2)) if private else None)
        finally:
            provider.turn_audit.finish(event)
        self.assertEqual(original, source)
        rows = payload['messages']
        self.assertEqual(len(rows), len(source))
        self.assertEqual(rows[4:], source[4:])
        if private or enabled and lane == 'wake':
            self.assertTrue(rows[3]['content'].endswith(human))
        else:
            self.assertTrue(rows[3]['content'].startswith(human))
        return rows

    def test_turn_input_index_only_skips_a_final_notice_after_a_tool(self):
        for roles, ordinary, closing in (
            ('', None, None), ('system assistant tool', None, None),
            ('user tool user', 2, 2), ('system user tool user', 3, 1),
            ('system assistant tool user', 3, 3), ('system user assistant user', 3, 3),
            ('system user assistant tool user assistant', 4, 4),
            ('system user assistant user assistant tool tool user', 7, 3),
        ):
            rows = [dict(role=role) for role in roles.split()]
            with self.subTest(roles=roles):
                self.assertEqual(cache.turn_input_index(rows), ordinary)
                self.assertEqual(cache.turn_input_index(rows, closing=True), closing)

    def test_closing_wake_keeps_facts_on_original_input_and_notice_intact(self):
        system = request_contract('固定规则', {}, True, 'a' * 32) + fishing(True)
        call = dict(id='a', type='function', function=dict(name='world_now', arguments='{}'))
        source = [dict(role='system', content=system), dict(role='user', content='本轮观察'),
                  dict(role='assistant', content='', tool_calls=[call]),
                  dict(role='tool', tool_call_id='a', content='已经返回的资料')]
        notice = dict(role='user', content='[SYSTEM NOTICE] 收尾')
        first, closing = deepcopy(source), deepcopy(source) + [deepcopy(notice)]
        cache.project_turn_data(first, provider.MARKER, cache_window=True, world_wake=True)
        cache.project_turn_data(closing, provider.MARKER, cache_window=True, world_wake=True, closing=True)
        self.assertEqual(closing, first + [notice])
        self.assertEqual(closing[1]['content'].count(fishing(True).strip()), 1)
        self.assertEqual(closing[2:4], source[2:])

    def test_wake_optional_references_appear_change_and_disappear_after_history(self):
        baseline = self.project()
        for ref in (fishing(True), fishing(False), wardrobe(3), wardrobe(6), fishing(True) + wardrobe(3)):
            with self.subTest(ref=ref[:40]):
                rows = self.project(ref)
                self.assertEqual(rows[:3], baseline[:3])
                self.assertEqual(rows[3]['content'].count(ref.strip()), 1)
                self.assertEqual(self.project(ref, tools=True)[:4], rows)
        self.assertEqual(self.project(), baseline)

    def test_only_identical_complete_wake_references_collapse(self):
        first, second = fishing(True), fishing(False)
        rows = self.project(first + first + second)
        self.assertEqual(rows[:3], self.project()[:3])
        self.assertEqual(rows[3]['content'].count(first.strip()), 1)
        self.assertEqual(rows[3]['content'].count(second.strip()), 1)
        with_newline = first.replace('\n<!-- END_', '\n\n<!-- END_')
        self.assertEqual(self.project(with_newline)[:3], rows[:3])
        self.assertIn(with_newline.strip(), self.project(with_newline)[3]['content'])

    def test_todo_protocol_and_agenda_guidance_stay_in_system(self):
        for lane in ('private', 'wake'):
            layouts = []
            for age, status in ((120, 'pending'), (300, 'done')):
                body = json.dumps(dict(day='2027-01-01', plan_status='ready',
                                       activities=[dict(at='08:00', kind='writing', title='水边', status=status)]),
                                  ensure_ascii=False)
                plan = promises(NOW-age) if lane == 'wake' else ''
                rows = self.project(block('DAFEIYU_LIFE_OVERVIEW', LIFE + body) + plan, lane=lane)
                layouts.append(rows[:3])
                system, current = rows[0]['content'], rows[3]['content']
                self.assertIn(LIFE, system)
                self.assertNotIn(body, system)
                self.assertIn(body, current)
                if plan:
                    data = plan.splitlines()[-2]
                    self.assertIn(promise_progress.GUIDANCE, system)
                    self.assertNotIn(promise_progress.GUIDANCE, current)
                    self.assertNotIn(data, system)
                    self.assertIn(data, current)
            self.assertEqual(*layouts)

    def test_private_topic_changes_keep_actual_drink_stage_on_this_request_only(self):
        baseline = self.project(lane='private')
        for stage in ('drink_started', 'drink_finished', 'drink_interrupted'):
            receipt = NS(action=stage, status='confirmed', observed=NOW, item='罐装咖啡')
            human = '咖啡喝完了吗？'
            facts = drink_receipts.context([], [receipt], NOW, human)
            req = NS(system_prompt='')
            world_activity.add_packet(req, 'DRINK_RECEIPTS', facts)
            rows = self.project(req.system_prompt, lane='private', human=human)
            self.assertEqual(rows[:3], baseline[:3])
            self.assertEqual(rows[3]['content'].count(req.system_prompt.strip()), 1)
        self.assertEqual(self.project(lane='private'), baseline)

    def test_manual_disabled_unmarked_and_incomplete_sections_are_not_moved(self):
        ref = fishing(True) + wardrobe(2) + promises(NOW-300)
        for options in (dict(lane='private'), dict(lane='manual'), dict(enabled=False)):
            self.assertIn(ref, self.project(ref, **options)[0]['content'])
        for text in ('\n这竿还没有结束通知，系统四分钟后自动看鱼情。',
                     '\n近30天自己的钓鱼记录（普通文字）', block('FISHWORLD_SPOKEN_TODOS', '只有说明'),
                     block('DAFEIYU_LIFE_OVERVIEW', LIFE + '缺失数据'),
                     block('FISHWORLD_WARDROBE', '【资料结束】额外说明'),
                     block('FISHWORLD_FISHING_HISTORY', '未闭合' + block('UNKNOWN', '另一段系统规则')),
                     '\n<!-- BEGIN_FISHWORLD_FISHING_HISTORY -->\n不完整'):
            self.assertIn(text, self.project(text)[0]['content'])


if __name__ == '__main__':
    unittest.main()
