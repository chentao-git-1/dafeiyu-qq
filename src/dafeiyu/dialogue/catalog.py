"""Read existing stores without creating, pruning, migrating or touching records."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from dafeiyu.storage import connect as _connect_db

from dafeiyu.memory.quote_evidence import checked_quotes
from .contracts import CatalogSnapshot, MemoryItem, long_term_filter
from .privacy_cache import privacy_cutoff

_LEGACY_PRIVATE = ("SELECT * FROM exchanges WHERE qq=? AND origin=? AND confirmed=1 "
                   "AND message_id NOT GLOB 'fishworld_*' AND at>? AND at<=? ORDER BY at DESC LIMIT 100")
_PRIVATE = ('SELECT e.id,e.qq,e.origin,e.message_id,e.at,e.reply,e.human AS source_human,coalesce(t.observed,e.human) AS human '
            'FROM exchanges e LEFT JOIN qq_transcripts t ON t.exchange_id=e.id AND e.confirmed=1 '
            "WHERE e.qq=? AND e.origin=? AND e.confirmed=1 AND e.message_id NOT GLOB 'fishworld_*' "
            'AND e.at>? AND e.at<=? ORDER BY e.at DESC LIMIT 100')


class MemoryCatalog:
    def __init__(self, root, long_term_path=None, include_long_term=True, public_space=None):
        self.root = Path(root)
        self.long_term_path = Path(long_term_path) if long_term_path else (
            self.root / 'plugin_data/astrbot_plugin_memory_system/memory_system.db')
        self.include_long_term = include_long_term
        self.public_space = public_space

    @staticmethod
    def _read(path, sql, params):
        if not path.is_file():
            return []
        with closing(_connect_db(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=.3)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA query_only=ON')
            try:
                return [dict(row) for row in db.execute(sql, params)]
            except sqlite3.OperationalError as exc:
                if sql!=_PRIVATE or not str(exc).startswith(('no such table: qq_transcripts','no such column:')):raise
                return [dict(row) for row in db.execute(_LEGACY_PRIVATE,params)]

    def read(self, turn, now):
        items, unavailable = [], []
        cached_after=privacy_cutoff(self.root/'plugin_data/dafeiyu_dialogue/learning.db',turn.origin)
        visible,params=long_term_filter(turn.actor,turn.origin,turn.platform,turn.is_group)
        long_term=('long_term',self.long_term_path,
            f"SELECT * FROM (SELECT * FROM memories WHERE merged_into IS NULL AND {visible} "
            "AND type!='daily' ORDER BY updated_at DESC LIMIT 200) UNION ALL "
            f"SELECT * FROM (SELECT * FROM memories WHERE merged_into IS NULL AND {visible} "
            "AND type='daily' ORDER BY updated_at DESC LIMIT 120)",params+params)
        sources = (
            long_term,
            ('episodes', self.root / 'plugin_data/dafeiyu_natural_chat/episodes.db',
             'SELECT * FROM episodes WHERE owner=? AND origin=? ORDER BY updated DESC LIMIT 200',
             (turn.actor,turn.origin)),
            # Only the originally observed prefix belongs in the model's conversation.
            ('exchanges', self.root / 'plugin_data/dafeiyu_natural_chat/interaction.db',
             _PRIVATE, (turn.actor, turn.origin, max(now-30*86400,cached_after), now)),
            ('learned', self.root / 'plugin_data/dafeiyu_dialogue/learning.db',
             "SELECT l.* FROM learned l JOIN learning_sources s ON s.id=l.source_id "
             "WHERE l.status='current' AND s.revoked=0 AND "
             "l.owner=? AND l.origin=? AND s.owner=l.owner AND s.origin=l.origin "
             "ORDER BY l.updated DESC LIMIT 200", (turn.actor, turn.origin)),
        )
        if turn.is_group:
            sources=(
                long_term,
                ('episodes',self.root/'plugin_data/dafeiyu_natural_chat/episodes.db',
                    'SELECT * FROM episodes WHERE origin=? ORDER BY updated DESC LIMIT 200',(turn.origin,)),
                ('exchanges',self.root/'plugin_data/dafeiyu_natural_chat/interaction.db',
                    "SELECT * FROM exchanges WHERE origin=? AND confirmed=1 AND message_id NOT GLOB 'fishworld_*' "
                    "AND at>? AND at<=? ORDER BY at DESC LIMIT 100",
                    (turn.origin,max(now-30*86400,cached_after),now)),
                ('learned',self.root/'plugin_data/dafeiyu_dialogue/learning.db',
                    "SELECT l.* FROM learned l JOIN learning_sources s ON s.id=l.source_id WHERE l.status='current' AND s.revoked=0 "
                    "AND l.origin=? AND s.owner=l.owner AND s.origin=l.origin AND (l.visibility IN ('group','shared') OR l.owner=?) ORDER BY l.updated DESC LIMIT 200",(turn.origin,turn.actor)))
        for source, path, sql, params in sources:
            if source == 'long_term' and not self.include_long_term:
                continue
            try:
                rows = self._read(path, sql, params)
                if source == 'exchanges':
                    rows = checked_quotes(path, rows, turn.origin, strict=True)
                for row in rows:
                    if source == 'long_term':
                        visibility=row['visibility']
                        if visibility in ('','shared','private'):
                            visibility='group' if turn.is_group and visibility!='private' else 'session'
                        item = MemoryItem('long_term:' + str(row['id']), str(row['user_id']),
                            row['session_id'], visibility, row['type'], row['content'],
                            row['updated_at'], 'long_term_record', row['scope_id'])
                    elif source == 'episodes':
                        if now - row['updated'] > (180 if row['kind'] == 'event' else 3650) * 86400:
                            continue
                        if row['phase'] in ('resolved', 'cancelled') and now - row['updated'] > 90 * 86400:
                            continue
                        body = json.dumps({k: row[k] for k in ('topic', 'detail', 'evidence', 'event_day')}, ensure_ascii=False)
                        item = MemoryItem('episode:' + str(row['id']), row['owner'], row['origin'],
                            'group' if turn.is_group else 'session', row['kind'], body, row['updated'],
                            'human_evidence', status=row['phase'])
                    elif source == 'exchanges':
                        body = json.dumps({'human': row['human'], 'reply': row['reply']}, ensure_ascii=False)
                        item = MemoryItem('exchange:' + str(row['id']), row['qq'], row['origin'],
                            'group' if turn.is_group else 'session', 'exchange', body, row['at'], 'confirmed_exchange')
                    else:
                        body = json.loads(row['payload'])
                        if row['kind'] == 'event' and now - row['updated'] > 180 * 86400:
                            continue
                        body['version'] = row['version']
                        visibility=row['visibility']
                        if visibility=='shared':visibility='group' if turn.is_group else 'session'
                        item = MemoryItem(row['id'], row['owner'], row['origin'], visibility, row['kind'],
                            json.dumps(body, ensure_ascii=False), row['updated'], 'versioned_human_evidence',status=body['status'])
                    if item.visible_to(turn) and 0 < item.recorded_at <= now + 5 and len(item.text) <= 3000:
                        items.append(item)
            except (sqlite3.Error, KeyError, TypeError, ValueError):
                unavailable.append(source)
        if self.public_space:
            try:
                from .public_memory import own_space_items
                items.extend(own_space_items(self._read,self.public_space,turn,now))
            except (OSError,sqlite3.Error,KeyError,TypeError,ValueError):
                unavailable.append('own_space')
        return CatalogSnapshot(tuple(items), tuple(unavailable), cached_after)

    def owned_group_legacy_ids(self,turn):
        if not turn.is_group:return []
        return [r['id'] for r in self._read(self.long_term_path,
            'SELECT id FROM memories WHERE user_id=? AND session_id=?',(turn.actor,turn.origin))]
