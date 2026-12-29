"""Project supported character traits separately from conversation and memory budgets."""
from collections import Counter

from .retrieval import terms

AREAS=('思考判断','情感表达','社交相处','兴趣创作','生活习惯','做事方式','幽默','独立选择','关系默契','其他')
AREAS+=('好奇心','独立性','消费观','社交方式','耐心','幽默感','审美','风险判断','价值取舍','生活节奏')
FIELDS=('tendency','when','counterweight')
# Only the optional foreground view is sized. Whole traits always travel
# with their conditions and exceptions. The original profile stays intact.
FOREGROUND_CHARS=1500


def trait_area(row):
    if row.get('area') in AREAS:return row['area']
    if row.get('kind')=='expression':return '情感表达'
    # Old versions have no category. Use the subject only for presentation,
    # never as new evidence or as a revision to the original version.
    subject=str(row.get('tendency',''))
    for area,words in (('思考判断',('核对','可查','证据','推断','查证','推测')),
                       ('兴趣创作',('创作','写作','短文','时计','手帐','绘画','摄影')),
                       ('社交相处',('交流','聊天','交往')),('生活习惯',('家务','作息','收拾'))):
        if any(word in subject for word in words):return area
    return '其他'


def foreground(state,topic='',*,channel='chat'):
    """Pick complete relevant nuances, then give different areas a voice."""
    rows=[]
    for raw in state.get('tendencies') or ():
        if not isinstance(raw,dict) or not all(isinstance(raw.get(k),str) and raw[k].strip() for k in FIELDS):
            continue
        row={k:raw[k] for k in FIELDS}
        row['area']=trait_area(raw)
        if raw.get('kind')=='expression':row['kind']='expression'
        rows.append(row)
    view=dict(version=state.get('version',0),tendencies=rows,details_available=bool(rows))
    if state.get('observations') and channel in ('chat','world','initiative'):
        from .growth_archive import scene
        view.update(scene(state,topic,channel))
    if channel in ('chat','initiative') and state.get('own_rhythm'):
        view['own_rhythm']=state['own_rhythm']
    recent=state.get('recent_feelings') or []
    if recent:view['recent_feelings']=recent
    if state.get('current_feelings'):view['current_feelings']=state['current_feelings']
    def size(row):return sum(map(len,row.values()))+32
    if sum(map(size,rows))<=FOREGROUND_CHARS:return view
    keywords=terms(str(topic or '')[:1800]+' '+' '.join(x.get('activity','') for x in recent))
    scores=[]
    for i,row in enumerate(rows):
        overlap=keywords & terms(row['tendency']+' '+row['when'])
        mode=(channel=='world' and row['area'] in ('做事方式','生活习惯','独立选择') or
              channel!='world' and row.get('kind')=='expression')
        scores.append((len(overlap),int(mode),i))
    selected=[];seen=set();rest=[]
    for matches,mode,index in sorted(scores,reverse=True):
        row=rows[index]
        if matches or row['area'] not in seen:
            selected.append(row)
            seen.add(row['area'])
        else:rest.append(row)
    view['areas']=dict(Counter(row['area'] for row in rows))
    view['tendencies']=[]
    remaining=FOREGROUND_CHARS
    for row in selected+rest:
        if size(row)<=remaining:
            view['tendencies'].append(row)
            remaining-=size(row)
    return view


def default_character(character,*,channel=None,topic=''):
    value=dict(character or {})
    profile=value.get('stable_profile') or {}
    value['stable_profile']={key:profile[key] for key in ('version','name','tone','judgement') if key in profile}
    value['fictional_world']=None
    value.pop('previous_story',None)
    growth=dict(value.get('growth') or {})
    if channel and channel not in ('chat','initiative'):
        growth.pop('with_current_person',None)
        value['growth']=growth
    if 'global' in growth:
        state=growth['global'] or {}
        if channel:
            growth['global']=foreground(state,topic,channel=channel)
            if growth['global'].get('current_feelings') or growth['global'].get('recent_feelings'):
                growth['time_context']='current_feelings 是仍在延续的感受，recent_feelings 是前几天的反应。此刻可以有不同想法，曾经做过或感到开心都不自动代表长期爱好。'
            if private:=growth.get('with_current_person'):
                growth['with_current_person']=foreground(private,topic,channel=channel)
            if growth['global'].get('tendencies') and channel=='chat':
                growth['此刻']='按眼前的人和心情决定。习惯有适用场合，可以改变、开玩笑或认真听，不用解释成长过程。'
        else:
            # Explicit self lookups and callers without an admitted turn keep
            # their existing projection. Never expand an unrelated lookup.
            habits=[{k:row[k] for k in ('kind', *FIELDS)}
                    for row in state.get('tendencies', []) if row.get('kind')=='expression']
            growth['global']=dict(version=state.get('version',0),tendencies=habits,details_available=bool(state.get('tendencies')))
        value['growth']=growth
    value['details_available_on_request']=True
    return value


def relevant_growth(growth,query):
    from .retrieval import lexical_rank
    from .contracts import MemoryItem
    result=default_character({'growth':growth})['growth']
    rows=(growth.get('global') or {}).get('tendencies',[])
    indexed=[MemoryItem(str(i),'','','','tendency',' '.join(str(row.get(k,'')) for k in ('tendency','when','counterweight')),0,'own_history')
        for i,row in enumerate(rows)]
    if 'global' in result:
        result['global']=dict(result['global'],tendencies=[rows[int(item.id)] for item in lexical_rank(indexed,query,limit=3)])
    return result


def relevant_reflections(thoughts,query):
    """Explicit local lookup; ordinary current-intention lookup never primes old project prose."""
    from .retrieval import lexical_rank
    from .contracts import MemoryItem
    query=str(query or '').strip()
    result=dict(projects=[],reflections=[],intentions=list(thoughts.get('intentions',[]))[:1],
        older_details_available=bool(thoughts.get('projects') or thoughts.get('reflections')))
    if not query:return result
    for kind in ('projects','reflections'):
        rows=thoughts.get(kind,[]);indexed=[]
        for index,row in enumerate(rows):
            text=' '.join(str(row.get(key,'')) for key in ('title','question','insight','next_question'))
            indexed.append(MemoryItem(str(index),'','','',kind,text,float(row.get('updated') or row.get('recorded') or 0),'own_history'))
        result[kind]=[rows[int(item.id)] for item in lexical_rank(indexed,query,limit=3)]
    selected={p['id'] for p in result['projects']}
    linked=[r for r in thoughts.get('reflections',[]) if r.get('project_id') in selected]
    result['reflections']=list({r['work_id']:r for r in [*linked,*result['reflections']]}.values())[:3]
    return result
