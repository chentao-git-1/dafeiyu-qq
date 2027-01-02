"""Synthetic delivered pairs, real retrieval and privacy transactions. No remote I/O."""
import json
import time
import unittest
from unittest.mock import AsyncMock

import test_semantic_dialogue as f
from dafeiyu.dialogue import old_quotes, owner_recall
from dafeiyu.dialogue.learning import LearningStore
from dafeiyu.memory.exchanges import ExchangeStore


def preference(text, old='', version=0):
    return dict(kind='preference', summary=text, evidence=text, subject='speaker', modality='direct',
                retention='persistent', status='active', event_day='', condition='',
                supersedes=old, expected_version=version)


class QuoteEvidence(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await f.NativeHooks.asyncSetUp(self)
        self.plugin.config.update(learning_v2=True, generation_contract=True, all_allowed_private=True,
                                  chat_model_verification=False)
        self.context.get_using_provider_async = AsyncMock(side_effect=AssertionError('offline'))
        self.trail = self.plugin.learning_store()
        self.x = self.natural.exchange_store()
        self.at = time.time() - 60
        self.x.clock = self.trail.clock = lambda: self.at
        self.turn = f.identity()

    async def asyncTearDown(self):
        await self.plugin.terminate()
        await f.NativeHooks.asyncTearDown(self)

    def source(self, mid, human, actor=f.OWNER, origin=f.ORIGIN):
        self.at += 1
        return self.trail.begin(f.TurnContext(actor, origin, 'dafeiyu-qq', mid, self.at), human)

    def pair(self, mid, human, items=(), *, actor=f.OWNER, origin=f.ORIGIN, followups=()):
        source = self.source(mid, human, actor, origin)
        self.assertTrue(self.x.record(actor, origin, mid, human, '那我就照你说的来。', confirmed=True,
                                      followups=followups))
        versions = {i['supersedes']: i['expected_version'] for i in items if i['supersedes']}
        return source, self.trail.commit(source, human, list(items), versions, confirmed=True)

    def restart(self):
        self.trail = LearningStore(self.trail.path, clock=lambda: self.at)
        self.x = ExchangeStore(self.x.path, clock=lambda: self.at)

    def catalog(self, turn=None):
        snapshot = self.plugin.catalog().read(turn or self.turn, self.at)
        self.assertFalse(snapshot.unavailable)
        return [json.loads(row.text)['human'] for row in snapshot.items if row.kind == 'exchange']

    def routes(self):
        yield 'catalog', self.catalog()
        for history in (False, True):
            rows = old_quotes.private_rows(self.root, f.OWNER, f.ORIGIN, self.at, verified_history=history)
            yield 'quotes' if history else 'context', [r['human'] for r in rows]
        for query in ('奶茶甜度', '你还记得奶茶甜度吗'):
            yield query, [r['human'] for r in self.x.recall(f.OWNER, f.ORIGIN, query)]
        moments = owner_recall.select(self.root, self.turn, '奶茶甜度', self.at, explicit=True)
        yield 'owner', [json.loads(m.item.text)['human'] for m in moments if m.item.kind == 'exchange']

    def assert_routes(self, expected):
        for route, rows in self.routes():
            with self.subTest(route=route):
                self.assertCountEqual(rows, expected)

    def correction(self):
        old, new = '奶茶甜度选三分糖', '奶茶甜度改成半糖'
        _, (key,) = self.pair('101', old, [preference(old)])
        self.x.refresh_owner_links()
        first, = owner_recall.select(self.root, self.turn, '奶茶甜度', self.at, explicit=True)
        _, (updated,) = self.pair('102', new, [preference(new, key, 1)])
        self.assertEqual(updated, key)
        return key, first.item.id, new

    async def test_correction_before_projection_refresh_and_native_tool(self):
        key, old_id, new = self.correction()
        self.assert_routes([new])
        self.assertFalse(owner_recall.revalidate(self.root, self.turn, {old_id}, self.at))
        event = f.event('你还记得奶茶甜度吗')
        event.set_extra(f.ACTIVE_KEY, True)
        response = json.loads(await self.plugin.recall(event, '奶茶甜度'))
        self.assertNotIn('三分糖', str(response['records']))
        self.assertIn(new, str(response['records']))
        self.assertIn(key, [r['id'] for r in response['records']])
        event.send.assert_not_awaited()
        self.context.get_using_provider_async.assert_not_awaited()
        self.restart()
        self.assert_routes([new])
        self.assertEqual(self.x.count(), 2)
        self.assertEqual(self.trail.counts()['versions'], 1)

    async def test_reviewed_forget_cannot_resurrect_previous_version_on_restart(self):
        key, _, new = self.correction()
        with self.assertRaises(ValueError):
            self.trail.forget_entities(f.OWNER, {key: 1})
        self.assertEqual(self.trail.current(f.OWNER, f.ORIGIN)[0]['summary'], new)
        self.assertEqual(self.trail.forget_entities(f.OWNER, {key: 2}), 1)
        self.restart()
        self.assertEqual(self.trail.current(f.OWNER, f.ORIGIN), [])
        self.assert_routes([])
        self.assertEqual(self.x.count(), 2)

    async def test_selected_forget_keeps_an_independent_fact_from_the_same_pair(self):
        one, two = '奶茶甜度选半糖', '我更喜欢桂花茶'
        _, (a, b) = self.pair('111', one + '，' + two, [preference(one), preference(two)])
        request = self.source('112', '忘掉奶茶甜度')
        self.assertEqual(self.trail.apply_privacy(request, dict(action='forget_selected', ids=[a]), [a, b]), 1)
        self.restart()
        self.assert_routes([])
        self.assertEqual([(r['id'], r['summary']) for r in self.trail.current(f.OWNER, f.ORIGIN)], [(b, two)])
        self.assertEqual(self.x.count(), 1)

    async def test_denied_source_is_scoped_across_peer_and_group_rebinding(self):
        text = '奶茶甜度是七分糖'
        origin = f.identity(f.FRIEND).origin
        group = 'dafeiyu-qq:GroupMessage:801'
        source, _ = self.pair('121', text)
        self.pair('121', text, actor=f.FRIEND, origin=origin)
        self.pair('121', text, origin=group)
        peer, _ = self.pair('121', text, actor=f.FRIEND, origin=group)
        self.trail.apply_privacy(source, dict(action='deny_turn', ids=[]), [])
        self.trail.apply_privacy(peer, dict(action='deny_turn', ids=[]), [])
        self.restart()
        self.assert_routes([])
        self.assertEqual(self.catalog(f.identity(f.FRIEND)), [text])
        turn = f.TurnContext(f.OWNER, group, 'dafeiyu-qq', '130', self.at)
        rows = [r for r in self.plugin.catalog().read(turn, self.at).items if r.kind=='exchange']
        self.assertEqual([r.owner for r in rows], [f.OWNER])
        self.assertEqual(self.x.count(), 4)

    async def test_conflicting_source_and_unlinked_legacy_pair(self):
        self.source('131', '奶茶甜度选全糖')
        self.assertTrue(self.x.record(f.OWNER, f.ORIGIN, '131', '奶茶甜度选无糖', '我记住了。', confirmed=True))
        legacy = '奶茶甜度按季节调整'
        self.assertTrue(self.x.record(f.OWNER, f.ORIGIN, '132', legacy, '好呀，我听你的。', confirmed=True))
        self.restart()
        self.assert_routes([legacy])
        self.assertEqual(self.x.count(), 2)

    async def test_joined_followup_survives_until_its_own_source_is_revoked(self):
        start, extra = '说说奶茶甜度\n甜一点也行', '我今天想喝七分糖'
        self.pair('141', start, followups=[('142', extra, self.at + 1)])
        follow = self.source('142', extra)
        self.assert_routes([start + '\n' + extra])
        self.trail.apply_privacy(follow, dict(action='deny_turn', ids=[]), [])
        self.assert_routes([])
        self.assertEqual(self.x.count(), 1)

    async def test_rebinding_conflict_matches_neither_old_id_nor_new_scope(self):
        human = '奶茶甜度我选全糖'
        peer = f.identity(f.FRIEND)
        source, _ = self.pair('151', human)
        self.assertTrue(self.x.record(f.FRIEND, peer.origin, '151', human, '嗯，我知道了。', confirmed=True))
        self.assert_routes([human])
        with self.trail.db() as db:
            db.execute('UPDATE learning_sources SET owner=?,origin=? WHERE id=?',
                       (f.FRIEND, peer.origin, source['id']))
        self.restart()
        self.assert_routes([])
        self.assertEqual(self.catalog(peer), [])
        self.assertEqual(self.x.count(), 2)

    async def test_read_only_before_upgrade_and_withdrawn_successor_never_restore_old_evidence(self):
        key, _, new = self.correction()
        source = self.source('102', new)
        # Simulate a database created by the previous release, in this fixture only.
        with self.trail.db() as db:
            db.execute('DROP TABLE IF EXISTS retired_quote_sources')
            db.execute('DROP INDEX IF EXISTS learned_versions_by_source')
        before = self.trail.path.read_bytes()
        self.assert_routes([new])
        self.assertEqual(before, self.trail.path.read_bytes())
        self.restart()
        self.trail.apply_privacy(source, dict(action='deny_turn', ids=[]), [])
        self.assert_routes([])
        self.assertEqual(self.trail.forget_entities(f.OWNER, {key: 2}), 1)
        self.restart()
        self.assert_routes([])
        self.assertEqual(self.x.count(), 2)

    async def test_broken_provenance_is_reported_without_hiding_independent_records(self):
        note = '奶茶甜度按季节调整'
        _, (key,) = self.pair('161', note, [preference(note)])
        with self.trail.db() as db:
            db.execute('ALTER TABLE learned_versions RENAME TO missing_versions')
        snapshot = self.plugin.catalog().read(self.turn, self.at)
        self.assertIn('exchanges', snapshot.unavailable)
        self.assertIn(key, [r.id for r in snapshot.items])
        self.assertFalse([r for r in snapshot.items if r.kind == 'exchange'])
        self.assertFalse(self.x.recall(f.OWNER, f.ORIGIN, '奶茶甜度'))
        self.assertFalse(old_quotes.private_rows(self.root, f.OWNER, f.ORIGIN, self.at))
        self.assertEqual(self.x.count(), 1)

    async def test_more_than_one_batch_uses_source_identity_and_preserves_the_archive(self):
        old = '奶茶甜度我想要少糖'
        source, _ = self.pair('170', old)
        self.trail.apply_privacy(source, dict(action='deny_turn', ids=[]), [])
        self.at += 1
        with self.x.connect() as db:
            db.executemany('''INSERT INTO exchanges(qq,origin,message_id,human,reply,at,confirmed)
                              VALUES(?,?,?,?,?,?,1)''',
                           ((f.OWNER, f.ORIGIN, str(200+i), old, '当时聊过这件事。', self.at)
                            for i in range(310)))
        before = self.x.path.read_bytes()
        rows = old_quotes.private_rows(self.root, f.OWNER, f.ORIGIN, self.at)
        self.assertEqual([r['message_id'] for r in rows], [str(i) for i in range(509, 199, -1)])
        self.assertEqual(self.x.path.read_bytes(), before)
        self.assertEqual(self.x.count(), 311)

    async def test_forgotten_quote_cannot_displace_a_later_joint_source_after_rebuild(self):
        from dafeiyu.dialogue import memory_weave
        from data.plugins.dafeiyu_dialogue import owner_context

        older = '咱俩一起做了纸风车，叶片是蓝的。'
        newer = '咱俩一起做了纸风车，叶片是红的。'
        original, (key,) = self.pair('601', older, [preference('叶片是蓝的')])
        later, _ = self.pair('602', newer)
        topic = memory_weave.joint_topic('咱俩第一次一起做纸风车是哪天？')

        def rebuild():
            return memory_weave.private_index(self.root, self.at, self.trail.context_epoch())[1]

        old_pointer = memory_weave.first_joint(rebuild(), topic)
        self.assertEqual(old_pointer[2][0], original['id'])
        self.assertIsNotNone(owner_context.joint_record(self.root, old_pointer, self.at, topic))
        self.assertEqual(self.trail.forget_entities(f.OWNER, {key: 1}), 1)
        self.restart()
        self.assertIsNone(owner_context.joint_record(self.root, old_pointer, self.at, topic))
        current = rebuild()
        self.assertNotIn(original['id'], current['sources'])
        pointer = memory_weave.first_joint(current, topic)
        self.assertEqual(pointer[2][0], later['id'])
        self.assertIn(newer, owner_context.joint_record(self.root, pointer, self.at, topic).words)
        self.assertEqual(self.x.count(), 2)


if __name__ == '__main__':
    unittest.main()
