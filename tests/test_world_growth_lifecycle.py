"""Verify the global growth boundary using the FishWorld reader contract and real SQLite."""
import asyncio
import hashlib
import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import test_personality_growth as fixtures
from data.plugins.dafeiyu_dialogue.growth_lifecycle import GrowthLifecycle
from dafeiyu.dialogue.growth import GLOBAL, GrowthStore, world_experiences


def identity(value):
    return hashlib.sha256(value.encode()).hexdigest()


def action(index, at, activity='reading'):
    return dict(id=identity(str(index)), version=1, at=at, activity=activity)


class WorldGrowth(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.now = time.time()
        self.actions = [action(i, self.now - (5 - i) * 86400) for i in range(3)]
        self.snapshot = {'scope': identity('bound fish'), 'actions': self.actions}
        self.broken = False
        self.life = None
        self.app = GrowthLifecycle()
        self.app.root = self.root
        self.app._growth = self.store = GrowthStore(self.root / 'growth.db', clock=lambda: self.now)
        self.app.growth_enabled = lambda: True
        self.app.review_stats = {'personality_growth_evaluation_failed': 0}
        self.app.growth_lock = asyncio.Lock()
        self.app.natural = lambda: SimpleNamespace(actor_owner=lambda: 'test-owner')
        self.app.context = SimpleNamespace(get_registered_star=self.star, get_using_provider_async=AsyncMock(return_value=object()))

    def star(self, name):
        if name == 'astrbot_plugin_fishworld':
            return SimpleNamespace(activated=True, star_cls=SimpleNamespace(growth_world_actions=self.read))
        if name == 'dafeiyu_life' and self.life is not None:
            return SimpleNamespace(activated=True, star_cls=SimpleNamespace(store=self.life))
        return None

    def read(self):
        if self.broken:
            raise RuntimeError('temporary local journal error')
        return self.snapshot

    def commit(self, name):
        claim = self.store.claim(GLOBAL)
        self.assertIsNotNone(claim)
        proposal = fixtures.proposal(claim)
        proposal['tendency'] = name
        self.assertTrue(self.store.finish(claim, proposal, True))
        return proposal

    def test_same_day_repeats_and_untrusted_data_cannot_become_independent_experiences(self):
        single = action(1, self.now - 86400)
        rows = [dict(single, human='PRIVATE', target='PRIVATE', note='PRIVATE'), single,
                action(2, single['at'] + 0.1), action(3, self.now, activity='world_say'),
                dict(action(4, self.now), id='PRIVATE'), dict(action(5, self.now), version=True)]
        snapshot = dict(self.snapshot, actions=rows)
        result = world_experiences(snapshot, self.now)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['payload']['nature'], 'verified_fishworld_action')
        self.assertNotIn('PRIVATE', json.dumps(result))
        self.store.reconcile(GLOBAL, result)
        self.assertIsNone(self.store.claim(GLOBAL))

    def test_bookstore_habit_needs_distinct_days_and_preserves_what_was_witnessed(self):
        rows = [action(n,self.now-3*86400+n,activity='visit_bookstore') for n in range(3)]
        snapshot = dict(self.snapshot, actions=rows)
        self.store.reconcile(GLOBAL, world_experiences(snapshot,self.now))
        self.assertIsNone(self.store.claim(GLOBAL))
        rows.extend(action(10+n,self.now-(2-n)*86400,activity='visit_bookstore') for n in range(2))
        self.store.reconcile(GLOBAL, world_experiences(snapshot,self.now))
        evidence = self.store.claim(GLOBAL)['packet']['experiences']
        self.assertEqual(len(evidence),3)
        self.assertEqual({r['details']['activity_context'] for r in evidence},{'在鱼世界抵达书店'})

    async def test_removed_action_and_rebinding_revoke_the_old_tendency(self):
        await self.app.sync_growth()
        self.commit('在阅读中留意新的细节')
        self.assertEqual(len((await self.app.growth_profile())['global']['tendencies']), 1)
        self.snapshot['actions'] = self.actions[1:]
        self.assertEqual((await self.app.growth_profile())['global']['tendencies'], [])
        self.now += 86401
        self.snapshot['scope'] = identity('another fish')
        self.snapshot['actions'] = self.actions
        await self.app.sync_growth()
        self.commit('在阅读前给自己留点时间')
        self.snapshot = dict(scope=identity('third fish'), actions=self.actions)
        self.assertEqual((await self.app.growth_profile())['global']['tendencies'], [])

    async def test_public_wording_cannot_count_reposts_or_unrelated_visits_as_style_lessons(self):
        quotes = ["弯月像谁偷咬过的一块饼。", "落叶像一群赶末班车的小鱼。", "这阵雨下得像打翻了一锅豆子。"]
        self.snapshot['wording'] = [dict(id=identity('post'+str(i)), at=row['at'], quote=quote)
                                    for i, (row, quote) in enumerate(zip(self.actions, quotes))]
        await self.app.sync_growth()
        claim = self.store.claim(GLOBAL)
        experiences = claim['packet']['experiences']
        public = [r['id'] for r in experiences if r['details']['nature'] == 'noticed_public_wording']
        visits = [r['id'] for r in experiences if r['id'] not in public]
        value = dict(fixtures.proposal(claim), kind='expression', evidence_ids=[public[0], *visits[:2]])
        with self.assertRaises(ValueError):
            fixtures.parse_proposal(json.dumps(value), claim['packet'])
        value.update(evidence_ids=public, tendency='聊景色时爱顺手打个比方')
        with self.assertRaises(ValueError):
            fixtures.parse_proposal(json.dumps(dict(value, kind='disposition')), claim['packet'])
        with self.assertRaises(ValueError):
            fixtures.parse_proposal(json.dumps(dict(value, tendency='每次都说'+quotes[0])), claim['packet'])
        self.assertTrue(self.store.finish(claim, value, True))
        duplicate = [dict(row, quote=quotes[0].rstrip('。')+'！') for row in self.snapshot['wording']]
        self.snapshot.update(wording=duplicate)
        result = await self.app.sync_growth()
        self.assertFalse(result['tendencies'])
        self.assertEqual(sum(r['payload']['nature']=='noticed_public_wording'
                             for r in world_experiences(self.snapshot, self.now)), 1)

    async def test_in_place_change_invalidates_cached_receipts_and_reuses_unchanged_reads(self):
        with patch('data.plugins.dafeiyu_dialogue.growth_lifecycle.world_experiences',
                   wraps=world_experiences) as collect:
            await self.app.sync_growth()
            self.assertEqual(collect.call_count, 1)
            self.commit('出门前想读一会儿书')
            self.actions[0]['id'] = identity('corrected receipt')
            self.assertFalse((await self.app.growth_profile())['global']['tendencies'])
            self.assertEqual(collect.call_count, 2)

    async def test_still_bound_reader_with_missing_verification_only_hides(self):
        await self.app.sync_growth()
        self.commit('读完一页会停一下')
        fish = self.star('astrbot_plugin_fishworld')
        fish.star_cls.store = SimpleNamespace(data={'binding': {'umo': 'fixture'}})
        fish.star_cls.growth_world_actions = lambda: None
        with patch.object(self.app.context, 'get_registered_star',
                          side_effect=lambda n: fish if n=='astrbot_plugin_fishworld' else self.star(n)):
            self.assertFalse((await self.app.growth_profile())['global']['tendencies'])
        self.assertEqual(len(self.store.current(GLOBAL)['tendencies']), 1)
        self.assertEqual(len((await self.app.growth_profile())['global']['tendencies']), 1)

    async def test_unavailable_world_hides_its_tendency_and_unbinding_preserves_independent_life_growth(self):
        await self.app.sync_growth()
        self.commit('慢慢养成阅读习惯')
        self.life = fixtures.seed_works(self.root / 'life')
        self.now += 86401
        await self.app.sync_growth()
        self.commit('写作时试着收短结尾')
        self.broken = True
        profile = (await self.app.growth_profile())['global']
        self.assertEqual([t['tendency'] for t in profile['tendencies']], ['写作时试着收短结尾'])
        self.assertEqual(len(self.store.current(GLOBAL)['tendencies']), 2)
        self.broken = False
        self.assertEqual(len((await self.app.growth_profile())['global']['tendencies']), 2)
        with patch.object(self.app.context, 'get_registered_star',
                          side_effect=lambda name: None if name == 'astrbot_plugin_fishworld' else self.star(name)):
            profile = (await self.app.growth_profile())['global']
            self.assertEqual([t['tendency'] for t in profile['tendencies']], ['写作时试着收短结尾'])
            self.assertEqual(len(self.store.current(GLOBAL)['tendencies']), 2)
        self.snapshot = None
        profile = (await self.app.growth_profile())['global']
        self.assertEqual([t['tendency'] for t in profile['tendencies']], ['写作时试着收短结尾'])
        self.assertEqual(len(self.store.current(GLOBAL)['tendencies']), 1)

    async def test_life_only_installation_keeps_processing_growth_while_fishworld_is_unavailable(self):
        self.life = fixtures.seed_works(self.root / 'life')
        self.broken = True
        state = await self.app.sync_growth()
        self.assertFalse(state.get('world_unavailable'))
        self.commit('组织文字时先读一遍结尾')
        self.assertEqual(len((await self.app.growth_profile())['global']['tendencies']), 1)

    async def test_withdrawing_a_revision_does_not_restore_the_tendency_it_superseded(self):
        self.life = fixtures.seed_works(self.root / 'life')
        self.snapshot = None
        await self.app.sync_growth()
        self.commit('写完之后回看结尾')
        self.now += 86401
        self.snapshot = {'scope': identity('bound fish'), 'actions': self.actions}
        await self.app.sync_growth()
        claim = self.store.claim(GLOBAL)
        revised = fixtures.proposal(claim)
        revised.update(target_id=claim['packet']['current']['tendencies'][0]['id'],
                       tendency='偶尔再回头读一遍')
        self.assertTrue(self.store.finish(claim, revised, True))
        self.snapshot = None
        self.assertEqual((await self.app.growth_profile())['global']['tendencies'], [])
        self.assertEqual(self.store.current(GLOBAL)['tendencies'], [])

    async def test_unbound_during_review_cannot_commit_stale_world_evidence(self):
        async def withdraw(packet, call):
            self.snapshot = None
            return fixtures.proposal({'packet': packet}), True

        with patch('data.plugins.dafeiyu_dialogue.growth_lifecycle.assess_growth', side_effect=withdraw):
            self.assertEqual(await self.app.review_growth(), 0)
        self.assertEqual(self.store.current(GLOBAL)['tendencies'], [])
        self.assertEqual(self.store.status()['reviews'], {'stale': 1})

    async def test_binding_changed_while_syncing_is_checked_before_exposing_a_tendency(self):
        await self.app.sync_growth()
        self.commit('慢慢养成阅读习惯')
        current = dict(scope=identity('replacement'), actions=[])
        with patch.object(self, 'read', side_effect=[self.snapshot, current, current, current]):
            self.assertEqual((await self.app.growth_profile())['global']['tendencies'], [])
        self.assertEqual(self.store.current(GLOBAL)['tendencies'], [])


if __name__ == '__main__':
    unittest.main(argv=[__file__])
