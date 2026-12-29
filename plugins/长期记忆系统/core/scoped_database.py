"""Source-scoped recall and owner-protected mutations."""
import json
import re
import sqlite3
from .database import MemoryDatabase, VALID_TYPES
from .scope import current_scope, requested_visibility, scope_from_values, owner_name, origin_kind, MEMORY_ADMIN, using_scope
from .utils import now_ts, parse_tags
from .quality import QualityDatabaseMixin
from .provenance import expected_revision, StaleSource
from dafeiyu.dialogue.contracts import long_term_filter

class ScopedMemoryDatabase(QualityDatabaseMixin, MemoryDatabase):
    async def initialize(self):
        await super().initialize()
        async with self._lock:
            await self._conn.execute('PRAGMA secure_delete=ON')
            cursor=await self._conn.execute('PRAGMA table_info(memories)')
            names={row[1] for row in await cursor.fetchall()}
            for name,definition in (('visibility',"TEXT NOT NULL DEFAULT ''"),('scope_id',"TEXT NOT NULL DEFAULT ''"),
                    ('owner_name',"TEXT NOT NULL DEFAULT ''"),('origin_kind',"TEXT NOT NULL DEFAULT ''"),('merged_into','INTEGER')):
                if name not in names:await self._conn.execute('ALTER TABLE memories ADD COLUMN '+name+' '+definition)
            cursor=await self._conn.execute("SELECT id,user_id,session_id,visibility,scope_id,owner_name,origin_kind FROM memories WHERE visibility IN ('','shared') OR scope_id='' OR owner_name='' OR origin_kind=''")
            for row in await cursor.fetchall():
                scope=scope_from_values(row[1],row[2])
                visibility,key=row[3],row[4]
                if visibility in ('','shared') or not key:
                    visibility='group' if scope.kind=='group' else 'private'
                    key=scope.key or 'legacy:private:'+scope.user_id
                await self._conn.execute('UPDATE memories SET visibility=?,scope_id=?,owner_name=?,origin_kind=? WHERE id=?',
                    (visibility,key,row[5] or owner_name(row[1]),row[6] or origin_kind(row[2],scope.kind),row[0]))
            await self._conn.execute('CREATE INDEX IF NOT EXISTS idx_memory_visibility ON memories(user_id,visibility,scope_id)')
            await self._conn.execute('CREATE INDEX IF NOT EXISTS idx_memory_session_time ON memories(session_id,updated_at)')
            await self._conn.execute("CREATE INDEX IF NOT EXISTS idx_memory_public ON memories(scope_id,updated_at) WHERE visibility='public'")
            await self._conn.execute('''CREATE TABLE IF NOT EXISTS memory_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,memory_id INTEGER NOT NULL,
                previous_record TEXT NOT NULL,changed_at REAL NOT NULL,action TEXT NOT NULL)''')
            await self._conn.execute('''CREATE TRIGGER IF NOT EXISTS memory_history_cleanup
                AFTER DELETE ON memories BEGIN
                DELETE FROM memory_history WHERE memory_id=OLD.id; END''')
            await self.initialize_quality()
            await self._conn.execute('CREATE TABLE IF NOT EXISTS memory_revision(id INTEGER PRIMARY KEY,version INTEGER NOT NULL)')
            await self._conn.execute('INSERT OR IGNORE INTO memory_revision VALUES(1,0)')
            await self._conn.commit()

    async def revision(self):
        async with self._lock:
            row=await (await self._conn.execute('SELECT version FROM memory_revision WHERE id=1')).fetchone()
            return int(row[0])

    async def assert_generation(self):
        expected=expected_revision.get()
        if expected is not None and expected[0]==self._db_path:
            row=await (await self._conn.execute('SELECT version FROM memory_revision WHERE id=1')).fetchone()
            if row is None or int(row[0])!=expected[1]:raise StaleSource('Source was withdrawn or corrected')

    async def bump_revision(self):
        await self._conn.execute('UPDATE memory_revision SET version=version+1 WHERE id=1')

    async def withdraw_pending(self):
        async with self._lock:
            await self.bump_revision()
            await self._conn.commit()

    @staticmethod
    def _scope_query(sql,params):
        scope=current_scope.get()
        clause='merged_into IS NULL'
        values=[]
        if scope is not None:
            if scope.kind not in ('group','private'):
                clause+=' AND 0'
            else:
                visible,values=long_term_filter(scope.user_id,scope.key,scope.platform,scope.kind=='group')
                clause+=' AND '+visible
        sql,count=re.subn(r'\bFROM\s+memories\b','FROM (SELECT * FROM memories WHERE '+clause+') AS memories',sql,count=1,flags=re.I)
        if not count:raise RuntimeError('Invalid scoped memory SELECT')
        return sql,tuple(values)+tuple(params)

    async def _fetchall(self,sql,params=()):
        sql,params=self._scope_query(sql,params)
        return await super()._fetchall(sql,params)

    async def _fetchone(self,sql,params=()):
        sql,params=self._scope_query(sql,params)
        return await super()._fetchone(sql,params)

    @staticmethod
    def _write_scope(user_id,session_id,content=None):
        scope=current_scope.get() or scope_from_values(user_id,session_id)
        if current_scope.get() is not None and (str(user_id)!=scope.user_id or scope.kind=='unknown'
                or session_id and session_id!=scope.key):
            raise ValueError('只能写入本人当前会话的记忆')
        if requested_visibility.get()=='public':
            if (not scope.allow_public or not scope.public_text
                    or content is not None and str(content).strip()!=scope.public_text):
                raise ValueError('公开内容必须与本人明确授权的原文一致。')
            return 'public',scope.platform+':public'
        return ('group' if scope.kind=='group' else 'private'),scope.key or 'legacy:private:'+scope.user_id

    async def add_memory(self,user_id,content,memory_type='user_fact',tags=None,importance=0.5,session_id='',source='auto'):
        visibility,key=self._write_scope(user_id,session_id,content)
        now=now_ts()
        tags_json=json.dumps(parse_tags(tags),ensure_ascii=False)
        scope=current_scope.get()
        if scope is not None:session_id=scope.key
        display_name=owner_name(user_id,scope.sender_name if scope else '')
        source_kind=origin_kind(session_id,scope.kind if scope else '')
        async with self._lock:
            await self.assert_generation()
            cursor=await self._conn.execute('SELECT id FROM memories WHERE merged_into IS NULL AND user_id=? AND session_id=? AND content=? AND visibility=? AND scope_id=? LIMIT 1',
                (str(user_id),session_id,content,visibility,key))
            previous=await cursor.fetchone()
            if previous:
                await self._conn.execute('UPDATE memories SET tags=?,importance=?,updated_at=?,source=?,owner_name=? WHERE id=?',
                    (tags_json,float(importance),now,source,display_name,previous[0]))
                await self._conn.commit()
                return int(previous[0]),False
            cursor=await self._conn.execute('''INSERT INTO memories
                (user_id,session_id,content,type,tags,importance,source,created_at,updated_at,last_accessed,access_count,visibility,scope_id,owner_name,origin_kind)
                VALUES (?,?,?,?,?,?,?,?,?,?,0,?,?,?,?)''',
                (str(user_id),session_id,content,memory_type if memory_type in VALID_TYPES else 'user_fact',tags_json,float(importance),source,now,now,now,visibility,key,display_name,source_kind))
            await self._conn.commit()
            return int(cursor.lastrowid),True

    async def _visible(self,memory_id):
        return current_scope.get() is None or bool(await self.get(int(memory_id)))

    async def touch(self,memory_id):
        if await self._visible(memory_id):return await super().touch(memory_id)

    async def _editable(self,memory_id):
        scope=current_scope.get()
        record=await self.get(int(memory_id))
        return bool(record) and (scope is None or scope.user_id in (str(record['user_id']),MEMORY_ADMIN))

    async def update_importance(self,memory_id,importance):
        if not await self._editable(memory_id):return False
        return await super().update_importance(memory_id,importance)

    async def delete_memory(self,memory_id):
        if not await self._editable(memory_id):return False
        async with self._lock:
            await self.bump_revision()
            cursor=await self._conn.execute('DELETE FROM memories WHERE id=?',(int(memory_id),))
            await self._conn.commit()
            return cursor.rowcount>0

    async def clear(self,user_id,session_id=None):
        scope=current_scope.get()
        if scope is not None and (str(user_id)!=scope.user_id or scope.kind=='unknown'
                or session_id and session_id!=scope.key):return 0
        async with self._lock:
            await self.bump_revision()
            if scope is not None:
                if scope.kind=='group' or session_id:
                    cursor=await self._conn.execute('DELETE FROM memories WHERE user_id=? AND session_id=?',
                        (scope.user_id,scope.key))
                else:
                    # An explicit private "forget all" continues to cover this user's platform.
                    cursor=await self._conn.execute("DELETE FROM memories WHERE user_id=? "
                        "AND (instr(session_id,?)=1 OR session_id='')",(scope.user_id,scope.platform+':'))
            else:
                sql='DELETE FROM memories WHERE user_id=?'+(' AND session_id=?' if session_id else '')
                cursor=await self._conn.execute(sql,(str(user_id),session_id) if session_id else (str(user_id),))
            await self._conn.commit()
            return cursor.rowcount

    async def clear_all(self):
        if current_scope.get() is not None:raise ValueError('聊天中不能清空全体用户记忆')
        async with self._lock:
            await self.bump_revision()
            cursor=await self._conn.execute('DELETE FROM memories')
            await self._conn.commit()
            return cursor.rowcount

    async def import_memories(self,records):
        scope=current_scope.get()
        if scope is not None and scope.kind=='private' and scope.user_id==MEMORY_ADMIN:
            with using_scope(None):return await super().import_memories(records)
        if scope is not None:
            records=[{**record,'user_id':scope.user_id,'session_id':scope.key} for record in records]
        return await super().import_memories(records)

    async def _archive(self,record,action):
        await self._conn.execute('INSERT INTO memory_history(memory_id,previous_record,changed_at,action) VALUES (?,?,?,?)',
            (record['id'],json.dumps(record,ensure_ascii=False),now_ts(),action))

    async def correct(self,memory_id,content):
        content=str(content or '').strip()
        if not content or len(content)>2000:raise ValueError('更正内容需要1到2000字')
        record=await self.get(int(memory_id))
        if not record or not await self._editable(memory_id):raise ValueError('只能更正自己的记忆；管理员可管理全体记忆')
        scope=current_scope.get()
        if scope and (record['session_id']!=scope.key or str(record['user_id'])!=scope.user_id):
            raise ValueError('请在原会话中由本人更正。')
        visibility,key=(self._write_scope(record['user_id'],record['session_id'],content) if scope else
                        (record['visibility'],record['scope_id']))
        async with self._lock:
            await self.assert_generation()
            await self.bump_revision()
            current=await (await self._conn.execute('SELECT * FROM memories WHERE id=?',(int(memory_id),))).fetchone()
            if current is None:raise ValueError('Memory no longer exists')
            record=self._to_dict(current)
            await self._archive(record,'correct')
            await self._conn.execute('UPDATE memories SET content=?,updated_at=?,visibility=?,scope_id=? WHERE id=?',
                                     (content,now_ts(),visibility,key,int(memory_id)))
            await self._conn.commit()
        return visibility

    async def set_visibility(self,memory_id,value):
        raise ValueError('记忆跟随原会话，只有本人明确授权的内容可以公开。')

    async def recall_candidates(self,user_id,limit=300):
        if current_scope.get() is None:
            return await self._fetchall('SELECT * FROM memories WHERE user_id=? ORDER BY updated_at DESC LIMIT ?',
                (str(user_id),max(1,int(limit))))
        return await self._fetchall('SELECT * FROM memories ORDER BY updated_at DESC LIMIT ?',(max(1,int(limit)),))

    async def list_memories(self,user_id,session_id=None,page=1,page_size=10):
        if current_scope.get() is None:return await super().list_memories(user_id,session_id,page,page_size)
        where='1=1';params=[]
        if session_id:where+=' AND session_id=?';params.append(session_id)
        total=await self._fetchone('SELECT COUNT(*) AS c FROM memories WHERE '+where,tuple(params))
        rows=await self._fetchall('SELECT * FROM memories WHERE '+where+' ORDER BY created_at DESC LIMIT ? OFFSET ?',
            tuple(params+[int(page_size),(max(1,int(page))-1)*int(page_size)]))
        return rows,int(total['c']) if total else 0

    async def search(self,user_id,keyword='',memory_type=None,tags=None,min_importance=0.0,limit=50):
        if current_scope.get() is None:return await super().search(user_id,keyword,memory_type,tags,min_importance,limit)
        where='importance>=?';params=[float(min_importance)]
        if keyword:
            where+=' AND (content LIKE ? OR owner_name LIKE ? OR user_id LIKE ?)';params.extend(['%'+keyword+'%']*3)
        if memory_type:where+=' AND type=?';params.append(memory_type)
        for tag in tags or []:where+=' AND tags LIKE ?';params.append('%"'+tag+'"%')
        return await self._fetchall('SELECT * FROM memories WHERE '+where+' ORDER BY importance DESC,updated_at DESC LIMIT ?',tuple(params+[int(limit)]))

    async def stats(self,user_id):
        if current_scope.get() is None:return await super().stats(user_id)
        rows=await self._fetchall('SELECT type,COUNT(*) AS c FROM memories GROUP BY type')
        totals=await self._fetchone('SELECT COUNT(*) AS total,IFNULL(AVG(importance),0) AS avg_importance,IFNULL(SUM(access_count),0) AS accesses FROM memories')
        return {'total':int(totals['total']),'by_type':{row['type']:row['c'] for row in rows},
            'avg_importance':round(float(totals['avg_importance']),3),'total_accesses':int(totals['accesses'])}

    async def export_all(self,user_id=None):
        scope=current_scope.get()
        if (scope and scope.kind=='private' and scope.user_id==MEMORY_ADMIN
                and scope.platform=='dafeiyu-qq' and str(user_id)==MEMORY_ADMIN):
            # Explicit self-export also includes older records without a usable session.
            with using_scope(None):return await super().export_all(MEMORY_ADMIN)
        return await super().export_all(scope.user_id if scope else user_id)
