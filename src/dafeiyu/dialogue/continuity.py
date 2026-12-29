"""Local conversation continuity and attributed tool receipts without summary-model calls."""
import hashlib
import json
import time

SCHEMA='''CREATE TABLE IF NOT EXISTS dialogue_tools(
 id TEXT PRIMARY KEY,owner TEXT,origin TEXT,source_id TEXT,tool TEXT,arguments TEXT,result TEXT,at REAL);
CREATE INDEX IF NOT EXISTS dialogue_tools_scope ON dialogue_tools(owner,origin,at);'''


def concise_result(text,limit=2200):
    """Preserve source records, never invent an abstract or silently truncate JSON."""
    if not isinstance(text,str):return None
    if len(text)<=limit:return dict(content=text,complete=True)
    try:value=json.loads(text)
    except (ValueError,TypeError):return dict(content=text[:limit],complete=False)
    if isinstance(value,dict) and isinstance(value.get('results'),list):
        rows=[];used=0
        for row in value['results']:
            if not isinstance(row,dict):continue
            item={k:row[k] for k in ('title','url','snippet','index') if k in row}
            if isinstance(item.get('snippet'),str) and len(item['snippet'])>650:
                item['snippet']=item['snippet'][:650];item['excerpt']=True
            cost=len(json.dumps(item,ensure_ascii=False))
            if used+cost>limit:break
            rows.append(item);used+=cost
        return dict(content=json.dumps(dict(results=rows,partial=True),ensure_ascii=False),complete=False)
    return dict(content=text[:limit],complete=False)


class ToolHistory:
    def __init__(self,learning):self.learning=learning

    def record(self,source,name,arguments,result):
        if not name or not isinstance(result,str) or not result.strip() or len(result)>64000:return False
        from dafeiyu.memory.interaction import SENSITIVE
        if SENSITIVE.search(result):return False
        raw=json.dumps(arguments,ensure_ascii=False,sort_keys=True,default=str)
        if len(raw)>5000 or SENSITIVE.search(raw):return False
        key='receipt:'+hashlib.sha256((source['id']+'\n'+name+'\n'+raw+'\n'+result).encode()).hexdigest()[:28]
        with self.learning.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute('SELECT * FROM learning_sources WHERE id=?',(source['id'],)).fetchone()
            if not old or old['revoked'] or old['epoch']!=self.learning._epoch(db,source['owner']):return False
            saved=db.execute('INSERT OR IGNORE INTO dialogue_tools VALUES(?,?,?,?,?,?,?,?)',
                (key,source['owner'],source['origin'],source['id'],name,raw,result,self.learning.clock())).rowcount==1
            db.execute('DELETE FROM dialogue_tools WHERE at<?',(self.learning.clock()-30*86400,))
            return saved

    def read(self,owner,origin,query='',limit=8):
        with self.learning.db() as db:
            rows=[dict(r) for r in db.execute('SELECT t.* FROM dialogue_tools t JOIN learning_sources s ON s.id=t.source_id '
                'WHERE t.owner=? AND t.origin=? AND s.revoked=0 AND t.at>=? ORDER BY t.at DESC LIMIT 60',
                (str(owner),origin,self.learning.clock()-30*86400))]
        if query:
            from .retrieval import lexical_rank
            from .contracts import MemoryItem
            indexed=[MemoryItem(r['id'],str(owner),origin,'session','tool',r['arguments']+' '+r['result'],r['at'],'tool_receipt') for r in rows]
            keys=[r.id for r in lexical_rank(indexed,query,limit)]
            rows=sorted((r for r in rows if r['id'] in keys),key=lambda r:keys.index(r['id']))
        return [dict(id=r['id'],tool=r['tool'],arguments=json.loads(r['arguments']),at=r['at'],
            current_turn=False,**concise_result(r['result'])) for r in rows[:limit]]


def local_recall(snapshot,query,limit=8):
    from .retrieval import lexical_rank
    selected=lexical_rank(snapshot.items,query,limit=limit)
    # An elliptical question may have no literal noun. The real recent exchange
    # remains available to the primary model, without a second semantic judge.
    recent=sorted((r for r in snapshot.items if r.kind=='exchange'),key=lambda r:r.recorded_at,reverse=True)[:8]
    return list({r.id:r for r in [*selected,*recent]}.values())[:limit+4]


def recent_context(items,contexts,budget=7000):
    """Restore only the recent chronological suffix from delivered pairs, once per turn."""
    from dafeiyu.memory.content import content_text
    rows=sorted((r for r in items if r.kind=='exchange'),key=lambda r:(r.recorded_at,r.id),reverse=True)
    selected=[];used=0
    existing='\n'.join(content_text(m.get('content')) for m in contexts if isinstance(m,dict))
    for row in rows[:14]:
        pair=json.loads(row.text);human=pair.get('human','');reply=pair.get('reply','')
        if not human or not reply:continue
        if human in existing and reply in existing:continue
        if used+len(human)+len(reply)>budget:break
        selected.append((row,human,reply));used+=len(human)+len(reply)
    # Add only records older than the first dated native message, avoiding an
    # uncertain merge of compressed summaries or later tool turns.
    from dafeiyu.runtime.outbound import user_minute
    dated=[user_minute(m) for m in contexts if isinstance(m,dict) and m.get('role')=='user']
    boundary=min((v for v in dated if v is not None),default=None)
    if contexts and boundary is None:return list(contexts)
    prefix=[]
    for row,human,reply in reversed(selected):
        if boundary is not None and row.recorded_at>=boundary:continue
        prefix.extend([dict(role='user',content=human),dict(role='assistant',content=reply)])
    return [*prefix,*contexts]
