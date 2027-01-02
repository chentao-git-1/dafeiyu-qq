"""Background materialization of the notebook. The foreground only reads a scoped in-memory view."""
from collections import Counter
import json
import re

from .growth import GLOBAL, digest, experience_id, relation
from .growth_links import observation, subjects, directions, classify, ANGLES
from .memory_weave import days, prepare, private_index, ref

OWNER_SCOPE=relation(days.OWNER,days.ORIGIN)


def encode(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':'))


def record_insight(db,claim,proposal,now):
    """Retain the speaker's optional review separately. A thought is never recycled as evidence."""
    note=proposal.get('reflection',{})
    ids=note.get('evidence_ids') or proposal.get('evidence_ids') or claim['packet']['new_evidence_ids']
    # Old rows can be shown for contrast. A note citing only those rows is a replay.
    if not set(ids).intersection(claim['packet']['new_evidence_ids']):return
    details=[r.get('details',{}) for r in claim['packet']['experiences']]
    if any(d.get('nature')=='noticed_public_wording' for d in details):return
    safe={}
    for field,text in dict(note,reason=proposal.get('reason','')).items():
        if field not in ('reason','finding','feeling','next_time','changed_mind','situation','alternative'):continue
        if (not days.safe(text) or days.NO_PIN.search(text) or re.search(r'[\d]{5,}|[<>@]|https?://|[「“"]',text)):continue
        if claim['scope']!=GLOBAL and any(any(v[i:i+8] in text for i in range(len(v)-7))
                for d in details for v in (d.get('summary',''),d.get('condition','')) if isinstance(v,str)):continue
        safe[field]=text
    if safe:
        added=db.execute('INSERT OR IGNORE INTO growth_insights VALUES(?,?,?,?,?,?)',
            (claim['id'],claim['scope'],now,proposal['decision'],encode(ids),encode(safe))).rowcount
        if added and claim['scope']==GLOBAL and ('changed_mind' in safe or 'next_time' in safe):
            topics={classify(r['details']) for r in claim['packet']['experiences'] if r['id'] in ids}
            if len(topics)==1:claim['revisited_topic']=topics.pop()


def earlier_thoughts(db,scope,rows,fresh,traits=()):
    """Revisit a previous intention when a related outcome arrives. Not an evidence ID."""
    recent={}
    for row in fresh:
        subject=classify(json.loads(row['payload']))
        recent[subject]=max(row['at'],recent.get(subject,0))
    countered={key for trait in traits for key in trait.get('counter_ids',())}
    lookup={r['id']:r for r in rows}
    out={}
    for r in db.execute("SELECT at,note,links FROM growth_insights WHERE scope=? ORDER BY at DESC",(scope,)):
        ids=json.loads(r['links'])
        if not ids or not set(ids)<=lookup.keys():continue
        note=json.loads(r['note'])
        brief={k:note[k] for k in ('situation','next_time','changed_mind','alternative') if note.get(k)}
        if not brief:continue
        details=[json.loads(lookup[key]['payload']) for key in ids]
        topics={classify(d) for d in details}
        if len(topics)!=1:continue
        subject=topics.pop()
        if subject=='见闻' or recent.get(subject,0)<=r['at'] or subject in out:continue
        if countered.intersection(ids):
            brief.pop('next_time',None)
            brief['已有反例']=True
        outcomes=list(dict.fromkeys(OUTCOME.get(d['outcome'],'未确定') for d in details if d.get('outcome')))
        if outcomes:brief['所据结果']=outcomes
        out[subject]=dict(记录日=max(lookup[key]['day'] for key in ids),**brief)
        if recent.keys()<=out.keys():break
    return out


def materialize(store,scope,feelings,*,private=None,privacy=-1):
    """Build outside a write transaction. Publish atomically only for the exact source generation."""
    with store.db() as db:
        db.execute('BEGIN')
        meta=db.execute('SELECT epoch,revision,owner,origin FROM growth_scopes WHERE scope=?',(scope,)).fetchone()
        if not meta:return None
        if scope!=GLOBAL and (not meta['owner'] or scope!=relation(meta['owner'],meta['origin'])):return None
        state=store._current(db,scope)
        rows=[dict(r) for r in db.execute('SELECT * FROM growth_experiences WHERE scope=? ORDER BY at DESC,id',(scope,))]
        thoughts=[dict(r) for r in db.execute('SELECT at,note,links FROM growth_insights WHERE scope=? ORDER BY at DESC',(scope,))]
    for row in rows:
        for k in ('reference','payload'):row[k]=json.loads(row[k])
        if experience_id(row)!=row['id']:raise ValueError('Unverified growth record')
    graph=observation(rows,state['tendencies'],feelings if scope==GLOBAL else {})
    if private and scope==OWNER_SCOPE:
        panel,index=private
        graph['private']=panel
        for item,row in zip(graph['nodes'],rows):
            source=index.get('sources',{}).get(row['reference'].get('source_id'))
            if source:item['conversation']=source
    else:
        privacy=-1;index={}
    signature=digest([meta['epoch'],meta['revision'],privacy,graph])
    now=store.clock()
    ids={r['id'] for r in rows}
    body=encode(graph)
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        check=db.execute('SELECT epoch,revision,owner,origin FROM growth_scopes WHERE scope=?',(scope,)).fetchone()
        if check!=meta or ids!={r[0] for r in db.execute('SELECT id FROM growth_experiences WHERE scope=?',(scope,))}:
            return None
        prev=db.execute('SELECT signature FROM growth_network WHERE scope=?',(scope,)).fetchone()
        if not prev or prev[0]!=signature:
            db.execute('INSERT OR REPLACE INTO growth_network VALUES(?,?,?,?,?,?,?)',
                       (scope,meta['epoch'],meta['revision'],privacy,signature,now,body))
        if scope==OWNER_SCOPE and privacy>=0:
            db.execute('DELETE FROM growth_recalls WHERE scope=? AND privacy<>?',(scope,privacy))
            db.execute('DELETE FROM growth_recall_sources WHERE scope=? AND privacy<>?',(scope,privacy))
    # Only fixed category labels from verified global expression habits may inform
    # public style. No descriptions, names, private subjects, or anecdotes cross over.
    public=tuple(sorted({t.get('area') for t in state['tendencies']
                 if scope==GLOBAL and t.get('kind')=='expression' and t.get('area') in
                 ('幽默','情感表达','思考判断','兴趣创作','社交相处','独立选择')}))
    result=dict(revision=meta['revision'],version=state['version'],count=len(rows),themes=graph['themes'],
                nodes=graph['nodes'],index=index,updated=now,public=public)
    situations=result['situations']=directions(graph['nodes'])
    by_id={x['id']:x for x in graph['nodes']}
    decided=set()
    for thought in thoughts:
        refs=json.loads(thought['links'])
        if not refs or not set(refs)<=by_id.keys():continue
        note=json.loads(thought['note'])
        # Keep next steps situational. Never replay private wording into a
        # world decision, a public prompt or a different relationship.
        if scope!=GLOBAL or not (note.get('next_time') or note.get('changed_mind')):continue
        themes={by_id[x]['topic'] for x in refs}
        if len(themes)!=1:continue
        topic=themes.pop()
        if topic in decided or topic not in situations:continue
        # A correction without a replacement is still a decision. Keep the history.
        decided.add(topic)
        if note.get('next_time') and not any(by_id[x].get('qualifies') for x in refs):
            situations[topic]['曾想试试（可改变）']=note['next_time']
    result['projected']=projection(graph['nodes'])
    return result


def build_private(store,root,learning,memory_path,*,pause=None):
    epoch=learning.context_epoch()
    panel,index=private_index(root,store.clock(),epoch,memory_path=memory_path,pause=pause)
    if not index or (pause and pause()) or epoch!=learning.context_epoch():return None
    result=materialize(store,OWNER_SCOPE,{},private=(panel,prepare(index)),privacy=epoch)
    if learning.context_epoch()!=epoch:return None
    return result


def projection(nodes):
    recent=[]
    seen=set()
    for it in nodes:
        if it['topic'] in seen or it['source']=='见闻':continue
        seen.add(it['topic'])
        recent.append((it['topic'],it['day'],it.get('tones',[]),it.get('reflections',[]),it.get('outcome','')))
    return recent


def apply_view(state,cache):
    """Foreground work is independent of how many years of observations we retain."""
    if not cache or state.get('world_unavailable') or cache['revision']!=state['revision']:return {}
    recent=cache['projected'] if 'projected' in cache else projection(cache['nodes'])
    return dict(observations=recent,situations=cache.get('situations',{})) if recent else {}


OUTCOME={'completed':'已完成','failed':'未成功','not_completed':'未完成',
         'interrupted':'中断','abandoned':'主动放下'}


def scene(state,topic,channel):
    rows=state.get('observations')
    if not rows:return {}
    query=str(topic or '')[:1800]
    cues=set(subjects(query))
    if query:cues.update(k for k,angles in ANGLES.items() if any(a in query for a in angles))
    choices=[]
    for i,(name,date,tones,notes,outcome) in enumerate(rows):
        if name not in cues and channel not in ('world','initiative'):continue
        score=4*(name in cues)+1.0/(1+i)+.5*bool(notes)+.15*bool(tones)
        data={'主题':name,'记录日':date}
        if outcome:data['当时结果']=OUTCOME.get(outcome,'未确定')
        context=state.get('situations',{}).get(name,{})
        if context:
            data.update({k:v for k,v in context.items() if k!='earlier'})
            if outcome and (older:=context.get('earlier')):
                data['不同结果']=[older[0],OUTCOME.get(older[1],'未确定')]
        if tones:data['当时感受']=tones
        if notes:data['当时想法']=notes
        choices.append((score,data))
    if not choices:return {}
    return {'旧经历线索':[r for _,r in sorted(choices,key=lambda x:-x[0])[:2]],
            '想起时':'角度只供联想，看条件、感受和例外。可以继续、换做法、改变看法或不提，现状另查。'}


def private_signals(plugin,turn,privacy):
    """No raw text crosses a turn. Every request must present the current privacy clock."""
    if (privacy is None or turn.is_group or turn.actor!=days.OWNER or turn.origin!=days.ORIGIN
            or not plugin.growth_enabled()):return {}
    entry=getattr(plugin,'_growth_views',{}).get(OWNER_SCOPE) or {}
    data=entry.get('index') or {}
    return data if data.get('privacy')==privacy else {}


def trace(store,source,privacy,materials,claims,body):
    """Receipted delivery only. A prompt candidate is never reported as a citation."""
    if (source['owner']!=days.OWNER or source['origin']!=days.ORIGIN or type(privacy)is not int
            or str(source['mid']).startswith('fishworld_') or not body):return
    offered={};proofs={}
    turn=digest(source['id'])
    for row in [*materials.get('memory',[]),*materials.get('learned_context',[])]:
        key=str(row.get('id',''))
        if row.get('owner')!=days.OWNER or row.get('origin')!=days.ORIGIN:continue
        if key.startswith('exchange:') and key[9:].isdigit():handle=ref('memory-',int(key[9:]))
        elif key.startswith('long_term:'):handle=ref('r',key[10:])
        elif key.startswith('learned:'):handle=ref('l',key)
        elif key.startswith('episode:'):handle=ref('e',key)
        elif key.startswith('life:') and row.get('source')=='world_completion':
            handle=ref('a',key)
        elif key.startswith('sent_world:') and row.get('source')=='confirmed_sent_words':
            handle=ref('s',key)
        elif key.startswith('sent_work:') and row.get('source')=='delivered_work':
            handle=ref('p',key.partition(':')[2])
        else:continue
        kind=key.partition(':')[0]
        offered[key]=[handle,kind]
        stamp=row.get('recorded_at') or row.get('updated')
        version=row.get('version')
        if not version and kind=='learned' and isinstance(row.get('text'),str):
            try:version=json.loads(row['text']).get('version')
            except (AttributeError,ValueError):version=None
        # Source handles, dates and an equality check only. No second copy of a private conversation.
        proof=digest(row['text']) if kind in ('sent_world','life','sent_work') else ''
        proofs[handle]=(turn,OWNER_SCOPE,privacy,handle,stamp if type(stamp) in (float,int) else None,
                        version if type(version)is int else None,proof)
    if not offered:return
    cited={key for c in claims if c['kind']=='memory' and c['span'] and c['span'] in body
           for key in c['evidence_ids'] if key in offered}
    with store.db() as db:
        created=db.execute('INSERT OR IGNORE INTO growth_recalls VALUES(?,?,?,?,?,?)',
                   (turn,OWNER_SCOPE,privacy,source['at'],encode(list(offered.values())),
                    encode([offered[i][0] for i in sorted(cited)])))
        if created.rowcount:
            db.executemany('INSERT INTO growth_recall_sources VALUES(?,?,?,?,?,?,?)',proofs.values())
