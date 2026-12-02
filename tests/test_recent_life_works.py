"""Exercise the public life-work boundary with real artifact files and the initiative adapter."""
import hashlib
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

import test_cognition
from dafeiyu.life.store import LifeStore, beijing_day
from dafeiyu.initiative.spontaneous_store import InitiativeStore
from data.plugins.dafeiyu_companion.spontaneous import InitiativeEngine
from data.plugins.dafeiyu_life.main import JingjingLife


class RecentLifeWorks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'works').mkdir()
        self.now = time.time()
        self.life = JingjingLife.__new__(JingjingLife)
        self.life.store = LifeStore(self.root)
        self.engine = InitiativeEngine(SimpleNamespace(context=None), InitiativeStore(self.root / 'initiative.db'),
                                       clock=lambda: self.now)
        self.engine.active = lambda name: self.life if name == 'dafeiyu_life' else None

    def add_work(self, key, age, status='completed'):
        at = self.now - age
        path = self.root / 'works' / (key + '.txt')
        path.write_text('已写完的段落：' + key, encoding='utf-8')
        record = dict(id='life:' + key, day=beijing_day(at), kind='writing', note='完成了段落 ' + key,
                      thought='末句还可以留白。', source={}, completed_at=at, story='公开故事',
                      presentation='text', artifact=path.relative_to(self.root).as_posix(),
                      sha256=hashlib.sha256(path.read_bytes()).hexdigest(), private_notes='私有底稿')
        with self.life.store.db() as db:
            db.execute('INSERT INTO activities(id,day,status,record,updated) VALUES(?,?,?,?,?)',
                       (key, record['day'], status, json.dumps(record), at))
        return record

    async def candidates(self):
        return [source async for source in self.engine.candidates()]

    async def test_only_completed_verified_work_is_public_and_initiative_uses_a_48_hour_window(self):
        fresh = self.add_work('fresh', 60)
        boundary = self.add_work('boundary', 48 * 3600)
        self.add_work('expired', 48 * 3600 + 1)
        self.add_work('future', -2)
        self.add_work('unfinished', 10, status='started')
        corrupted = self.add_work('corrupted', 1)
        (self.root / corrupted['artifact']).write_bytes(b'changed')
        works = self.life.recent_public_works()
        self.assertEqual([work['id'] for work in works], ['life:future', fresh['id'], boundary['id'], 'life:expired'])
        self.assertEqual(set(works[0]), {'id', 'day', 'kind', 'note', 'thought', 'source', 'completed_at',
                                         'story', 'presentation'})
        sources = await self.candidates()
        self.assertEqual([c['id'] for c in sources], [fresh['id'], boundary['id']])
        self.assertTrue(await self.engine.source_valid(sources[1]))
        self.now += 1
        self.assertFalse(await self.engine.source_valid(sources[1]))

    async def test_newer_work_does_not_invalidate_a_selection_but_edits_tampering_and_withdrawal_do(self):
        record = self.add_work('selected', 600)
        selected, = await self.candidates()
        for i in range(5):
            self.add_work('new' + str(i), 500 - i)
        self.assertEqual(len(self.life.recent_public_works()), 4)
        self.assertNotIn(selected, await self.candidates())
        self.assertTrue(await self.engine.source_valid(selected))
        record['thought'] = '重读后改变了想法。'
        with self.life.store.db() as db:
            db.execute('UPDATE activities SET record=? WHERE id=?', (json.dumps(record), 'selected'))
        self.assertFalse(await self.engine.source_valid(selected))
        revised = dict(selected, thought=record['thought'])
        self.assertTrue(await self.engine.source_valid(revised))
        path = self.root / record['artifact']
        original = path.read_bytes()
        path.write_bytes(b'changed')
        self.assertFalse(await self.engine.source_valid(revised))
        path.write_bytes(original)
        with self.life.store.db() as db:
            db.execute('DELETE FROM activities WHERE id=?', ('selected',))
        self.assertFalse(await self.engine.source_valid(revised))

    async def test_legacy_plugin_still_provides_one_work_and_revalidation_compares_content(self):
        self.add_work('legacy', 60)
        public = self.life.public_context()
        self.life = SimpleNamespace(public_context=lambda: public)
        chosen, = await self.candidates()
        self.assertTrue(await self.engine.source_valid(chosen))
        public['source']['title'] = '已更换的来源'
        self.assertFalse(await self.engine.source_valid(chosen))
        chosen, = await self.candidates()
        public['note'] = '旧版插件更正了摘要。'
        self.assertFalse(await self.engine.source_valid(chosen))
        public = None
        self.assertEqual(await self.candidates(), [])


if __name__ == '__main__':
    unittest.main()
