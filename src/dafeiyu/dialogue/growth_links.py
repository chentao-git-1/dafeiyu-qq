"""Derived links between dated observations. A link never grants authority to make a claim."""
from collections import defaultdict
import json
import re

from .retrieval import terms

# Categories name subjects. Neither frequency nor the outcome of an attempt is a vote for a trait.
SUBJECTS = (
    ('读书', '兴趣创作', 'reading study visit_library visit_bookstore', '看书 阅读 书店 图书馆 读书 自习'),
    ('钓鱼', '兴趣创作', 'fishing', '钓鱼 抛竿 鱼竿 鱼饵 鱼获 收竿 上钩'),
    ('做饭', '生活习惯', 'meal cooking', '做饭 下厨 做菜 吃饭 午饭 晚饭 早餐 午餐 晚餐 早饭 晚餐 饭菜 外卖 餐厅'),
    ('饮品', '生活习惯', 'tea', '咖啡 饮料 奶茶 茶叶 喝茶 泡茶 拿铁 少冰 冰美式'),
    ('打工', '做事方式', 'shift shift_task', '下班 上班 打工 班上 工作 加班'),
    ('日常整理', '生活习惯', 'housework laundry cleaning', '洗碗 洗衣 收拾 整理 打扫 家务 家里'),
    ('作息', '生活习惯', 'hygiene foot_soak', '泡脚 洗漱 睡觉 晚安 失眠 睡醒 起床'),
    ('出行', '独立选择', 'visit walk', '出门 出去 逛街 散步 旅行 路上 出行'),
    ('穿搭', '独立选择', '', '穿搭 衣服 毛衣 裙子 外套 穿什么'),
    ('锻炼', '生活习惯', 'exercise yoga', '锻炼 瑜伽 运动 跑步'),
    ('种植', '做事方式', 'garden harvest planting', '种植 收获 菜地 菜园 作物 浇水'),
    ('买卖', '独立选择', 'purchase sale', '买东西 卖掉 购买 购物 逛店 花钱'),
    ('来往', '社交相处', 'conversation meeting invitation gift help', '鱼友 朋友 帮忙 送礼 见面 邀请'),
    ('游戏', '兴趣创作', 'game', '游戏 上分 连跪 排位 开黑 对局'),
    ('写作', '兴趣创作', 'journal writing', '创作 故事 随笔 写作 写了 写日记 文章'),
    ('影像', '兴趣创作', 'drawing', '照片 自拍 拍照 相片 发图 插画 画画 画了 画的 摄影'),
    ('探索', '思考判断', 'exploring', '探索 搜索 研究 查证 科普 核实 证据'),
    ('思考', '思考判断', '', '想法 判断 证据 推测 猜测 道理 根据 看法 核对'),
    ('表达', '情感表达', '', '聊天 语气 说话 表达 表情包 回话 回答 讲解 解释'),
    ('玩笑', '幽默', '', '哈哈 玩笑 逗我 开玩笑 好笑 老梗 接梗 笑死'),
    ('相伴', '关系默契', '', '陪着 陪我 安慰 想你 分享 我们俩 咱俩 约好 约定 暗号 一起'),
    ('感受', '情感表达', '', '心情 高兴 开心 难过 伤心 委屈 紧张 烦恼 担心 难受 想哭 焦虑'),
    ('自己拿主意', '独立选择', '', '自己决定 自己选 自由 拿主意 自己想 自主'),
)
ACTIVITY = {a: title for title, _, activities, _ in SUBJECTS for a in activities.split()}
AREA = {title: area for title, area, _, _ in SUBJECTS}
AREA.update({'相处':'关系默契','见闻':'情感表达','生活':'生活习惯'})
PATTERNS = [(name,re.compile('|'.join(cues.split()))) for name,_,_,cues in SUBJECTS]
OLD_CONTEXT = {'生活','见闻','相处','感受','表达','相伴','自己拿主意','思考'}
GENERIC = set('的时候 我觉得 感觉 自己的 觉得自 希望他 希望你 更愿意 更喜欢 听澜的 爸爸的 可以用 的时候 喜欢的 希望能 意味着 知道了 再考虑 提到的'.split())

# Ways of asking about the same experience, not inferred personality attributes.
LENSES = {
    '好奇心':'探索 读书 思考 游戏', '独立性':'自己拿主意 出行 买卖',
    '消费观':'买卖 打工', '社交方式':'来往 相处 相伴', '情感表达':'感受 表达 相伴 相处',
    '耐心':'钓鱼 种植 打工 锻炼 日常整理', '幽默感':'玩笑 游戏', '审美':'穿搭 影像 写作',
    '风险判断':'思考 探索 出行 买卖', '价值取舍':'自己拿主意 来往 思考 打工',
    '生活节奏':'作息 做饭 饮品 锻炼 日常整理',
}
ANGLES={subject:[k for k,v in LENSES.items() if subject in v.split()] for subject in AREA}


def directions(nodes):
    """Keep distinct occasions, including counterexamples and non-successes, in date order."""
    episodes={}
    for row in nodes:
        if row['source']=='见闻':continue
        name=row['topic']
        result=episodes.setdefault(name,dict(角度=ANGLES.get(name,[])))
        if row.get('qualifies'):result.setdefault('例外',row['day'])
        if row.get('supports'):result.setdefault('依据',row['day'])
        if row.get('outcome'):
            if 'last' not in result:result['last']=(row['day'],row['outcome'])
            elif row['day']!=result['last'][0] and row['outcome']!=result['last'][1]:
                result.setdefault('earlier',(row['day'],row['outcome']))
    for context in episodes.values():
        context.pop('last',None)
        if not context['角度']:del context['角度']
    return episodes


def subjects(text):
    return [title for title, pattern in PATTERNS if pattern.search(text)]


def classify(payload):
    activity=payload.get('activity')
    if activity in ACTIVITY:
        return ACTIVITY[activity]
    if payload.get('nature')=='noticed_public_wording':return '见闻'
    found=subjects(payload.get('summary','')+' '+payload.get('condition',''))
    return next((k for k in found if k not in OLD_CONTEXT), found[0] if found else '相处')


def occasion(row):
    d=row.get('details',row.get('payload'))
    if not isinstance(d,dict):d=json.loads(d)
    if d.get('nature')=='verified_fishworld_action':
        return row['day'],d['activity']
    return row['episode']


def independent(rows):
    return (len({occasion(r) for r in rows})>=3 and len({r['day'] for r in rows})>=2
            and max(r['at'] for r in rows)-min(r['at'] for r in rows)>=86400)


def context_only(details,scope):
    """Judge provenance, not the wording of a subjective note or reaction."""
    nature=details.get('nature')
    if details.get('kind'):
        return not (scope=='relationship' and details['kind']=='confirmed_interaction_preference')
    if nature=='noticed_public_wording':return scope!='global'  # Expression only.
    if nature=='verified_fishworld_action':
        return scope!='global' or details.get('outcome') not in ('completed','abandoned')
    # Older digital work records may predate the nature field.
    return not (nature in (None,'verified_digital_work_not_physical_experience')
                and details.get('activity') in ('reading','writing','drawing','exploring')
                and details.get('outcome')=='completed')


def related_counters(rows,fresh,traits):
    """A prior exception is a comparison, never a new vote for a trait."""
    contrasts=[t for t in traits if t.get('counter_ids')]
    if not contrasts:return set()
    topics={classify(json.loads(row['payload'])) for row in fresh}
    by_id={row['id']:row for row in rows}
    priority=set()
    for trait in contrasts:
        refs=(*trait['evidence_ids'],*trait['counter_ids'])
        if any(key in by_id and classify(json.loads(by_id[key]['payload'])) in topics for key in refs):
            priority.update(trait['counter_ids'])
    return priority


def affinity(payload):
    """A private preference needs a shared subject or distinctive words, never just a shared owner."""
    text=' '.join(str(payload.get(k) or '') for k in ('summary','condition','thought','note'))
    exact={w for w in terms(text) if len(w)>=3 and w not in GENERIC}
    return classify(payload), exact, payload.get('activity'), payload.get('nature')


def review_context(rows,fresh,held_ids,room,*,reserve=0):
    """Find eligible past cases per fresh anchor. Keep contrasts and distant dates reachable."""
    if not fresh or not room:return [],{}
    features={}
    for row in rows:
        if row['id'] not in held_ids:continue
        payload=json.loads(row['payload'])
        if not context_only(payload,'global' if row['scope']=='global' else 'relationship'):
            features[row['id']]=affinity(payload)
    proposals=defaultdict(list)
    by_id={r['id']:r for r in rows}
    for f in fresh:
        title,words,activity,nature=affinity(json.loads(f['payload']))
        for key,(prior,other,old_activity,old_nature) in features.items():
            old=by_id[key]
            if key==f['id'] or occasion(f)==occasion(old):continue
            common=len(words & other)
            same=title==prior and title not in OLD_CONTEXT
            if not same and common<2:continue
            if 'noticed_public_wording' in (nature,old_nature) and nature!=old_nature:continue
            score=(int(old['day']!=f['day']),int(bool(activity) and activity==old_activity),
                   int(same),min(common,6),abs(f['at']-old['at']),key)
            proposals[f['id']].append(score)
    # Round-robin among subjects instead of using whatever happened most recently.
    selected={};seen=set()
    pools={key:sorted(options,reverse=True) for key,options in proposals.items()}
    for index in range(max(map(len,pools.values()),default=0)):
        for pool in pools.values():
            if index>=len(pool):continue
            key=pool[index][-1]
            slot=occasion(by_id[key])
            if slot in seen:continue
            seen.add(slot);selected[key]=by_id[key]
            if len(selected)>=room:break
        if len(selected)>=room:break
    # Make room for prior exceptions only after preserving the gate for this
    # review. A comparison can never help meet the independence requirement.
    while selected and len(selected)+reserve>room and independent(fresh+list(selected.values())[:-1]):
        selected.popitem()
    links={f:[item[-1] for item in options if item[-1] in selected] for f,options in pools.items()}
    return list(selected.values()),{k:v for k,v in links.items() if v}


def feeling(row,snapshot):
    ref=row['reference']
    d=row['payload']
    if (d.get('nature')!='verified_fishworld_action' or ref.get('source')=='world_history'
            or not ref.get('world_scope') or ref['world_scope']!=snapshot.get('scope')):return {}
    item=snapshot.get('items',{}).get(ref['action_id']) or {}
    tag=d['activity']+('' if d['outcome']=='completed' else ':'+d['outcome'])
    if tag!=item.get('tag') or row['day']!=item.get('day'):return {}
    return {k:item[k] for k in ('tones','reflections') if item.get(k)}


def describe(row,snapshot):
    d=row['payload'];topic=classify(d)
    item=dict(id=row['id'],day=row['day'],topic=topic,area=AREA[topic],activity=d.get('activity',''),
              outcome=d.get('outcome',''),source='相处' if row['scope']!='global' else
              '见闻' if topic=='见闻' else '鱼世界' if row['episode'].startswith('fishworld:') else '作品')
    if item['source']!='见闻':item['angles']=ANGLES.get(topic,[])
    item.update(feeling(row,snapshot))
    if d.get('reflection'):item['reflected']=True
    if d.get('kind')=='subjective_relationship_view':item['view']=True
    if row['scope']!='global' and d.get('condition'):item['conditional']=True
    return item


def observation(rows,traits,snapshot):
    """A derived topic can be emerging. Only a separately accepted version is in force."""
    groups=defaultdict(list)
    nodes=[]
    evidence={key:t['id'] for t in traits for key in t['evidence_ids']}
    exceptions={key:t['id'] for t in traits for key in t.get('counter_ids',())}
    for row in rows:
        item=describe(row,snapshot)
        if row['id'] in evidence:item['supports']=evidence[row['id']]
        if row['id'] in exceptions:item['qualifies']=exceptions[row['id']]
        groups[item['topic']].append((row,item))
        nodes.append(item)
    themes=[]
    for label,items in groups.items():
        cases={occasion(r) for r,_ in items}
        days=sorted({r['day'] for r,_ in items})
        votes=[it['id'] for _,it in items if it.get('supports')]
        contrasts=[it['id'] for _,it in items if it.get('qualifies')]
        # An explicit change of plan is a possible nuance, not a permanent dislike.
        pauses=[it['id'] for _,it in items if it['outcome']=='abandoned' or
                any(note.get('outlook') in ('想换做法','暂时放下') for note in it.get('reflections',()))]
        phase='已有关联倾向' if votes else '跨日印证中' if len(days)>1 and len(cases)>=3 else (
            '初步观察' if len(cases)>1 else '初次留意')
        themes.append(dict(topic=label,area=AREA[label],phase=phase,days=len(days),cases=len(cases),
            first=days[0],last=days[-1],ids=[r['id'] for r,_ in items],
            supports=votes,contrasts=contrasts,pauses=pauses))
    return dict(nodes=nodes,themes=themes)
