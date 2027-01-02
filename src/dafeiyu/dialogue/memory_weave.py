"""Owner-only, rebuildable retrieval hints. Persist no messages, captions or identifying words."""
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import re

from dafeiyu.memory import owner_days as days
from dafeiyu.memory.exchanges import forget_spec
from .catalog import MemoryCatalog
from .growth import day, digest
from .growth_links import subjects
from .old_quotes import usable_reply
from .privacy_cache import privacy_cutoff
from .retrieval import terms


def ref(prefix,ident):
    # Same non-reversible public handle as the authenticated notebook.
    return prefix+hashlib.sha256(json.dumps((ident,),ensure_ascii=False,default=str).encode()).hexdigest()[:20]


def private_read(path,sql,params):
    if path.is_symlink():return []
    return MemoryCatalog._read(path,sql,params)


def safe_pair(human,reply):
    return (days.safe(human) and days.safe(reply) and usable_reply(reply)
            and not (days.FICTION.search(human) or days.THIRD_PARTY.search(human)
                     or days.NO_PIN.search(human+reply) or forget_spec(human)
                     or human.lstrip().startswith(('/','!','！'))))


def situation(text):
    if days.BOUNDARY.search(text):return '反馈'
    if days.COMFORT.search(text) or re.search('好累|累了|难过|委屈|不开心|难受|烦死|不高兴|担心|紧张|难熬|压力大|失落',text):return '倾诉'
    if re.search('哈哈|开玩笑|逗你|老梗|接梗|暗号|笑死',text):return '玩笑'
    if days.CREATIVE.search(text) or re.search('来一张|来张|拍个|换个角度|画个',text):return '创作'
    if re.search('你来选|你决定|自己决定|你想怎么|你更喜欢|你选吧|你自己选',text):return '征求想法'
    if re.search('晚安|早安|早上好|晚上好|我回来啦|我回来了',text):return '问候'
    if re.search('后来呢|怎么样了|继续说|接着说|上次说|你刚才|那然后呢',text):return '接续话题'
    if days.QUESTION.search(text):return '提问'
    if days.JOINT.search(text) or days.FEELING.search(text):return '相伴'
    return '随聊'


_WAYS=(
    ('带点玩笑',re.compile('哈哈|嘿嘿|噗|逗你|笑死|开玩笑|笑到|笑得|笑出声')),
    ('顺着追问',re.compile('[？?]|[吗呢][呀啊。！]*$')),
    ('说出自己的选择',re.compile('我(?:想|更|倒|偏|觉得|宁愿|还是|比较|喜欢|打算|会选|不太想|先选)')),
    ('说具体细节',re.compile('颜色|那件|这件|镜头|衣角|手里|左边|右边|旁边|边上|看着|光线|背景|那个小|身上')),
    ('打个比方',re.compile('就像|好像|像是|跟.{1,10}似的|简直|像个|仿佛')),
    ('说出当时的感受',re.compile('心里|好开心|吓我|我也想|我也会|我有点|舍不得|松了口气|忍不住|心情')),
    ('接住对方的感受',re.compile('辛苦|抱抱|慢慢来|听你说|陪你|别急|难受|不容易|我在呢|歇会')),
    ('讲清缘由',re.compile('因为|所以|主要是|毕竟|这样就|要不然|之所以|说起来')),
    ('分句回应',re.compile(r'[\n]|[。！？][^。！？\s]')),
    ('感叹语气',re.compile('[！!]|呀[～~]|哇|天哪|天呐')),
)


def expressions(text):
    # Count coexisting traits of a delivered reply. Do not train on the person's words.
    value=text.strip()
    ways=[name for name,pattern in _WAYS if pattern.search(value)]
    if len(value)<=22:ways.append('简短回应')
    elif len(value)>=85:ways.append('展开细说')
    return ways or ['平铺直叙']


def rhythms_for(styles,style_days,samples):
    """Compare with her own baseline, downweighting rare examples and generic habits."""
    total=sum(samples.values())
    totals=sum(styles.values(),Counter())
    result={}
    for mode,counts in styles.items():
        n=samples[mode]
        def score(label):
            common=(totals[label]+1)/(total+2)
            rate=(counts[label]+common*8)/(n+8)
            return (rate-common)/math.sqrt(common*(1-common)),counts[label]
        ways=sorted(counts,key=score,reverse=True)
        result[mode]=dict(days=len(style_days[mode]),samples=n,ways={k:counts[k] for k in ways},
                          features=[k for k in ways if score(k)[0]>0 and k!='平铺直叙'])
    return result


def anchors(text):
    # Opaque in-process tokens only. No vocabulary dictionary, no verbatim style samples.
    return {hash(t) for t in terms(text) if len(t)>=3 and t not in
            ('的时候','就是说','你知道','什么呀','我觉得','我想要','不知道','你觉得','可以吗','怎么了')}


_PAIR = re.compile(r'咱俩|我俩|我们俩|我们两个|我[跟和]你一起|你[跟和]我一起|你陪我|我陪你')
_AMEND = re.compile(r'说错|记错|更正|不是|没[有去做]|不曾|从没|取消|作废|撤回|弄错|认错|别再提')
_PAST = re.compile(r'^(?:上次|那次|那天|当时|以前|昨天|第一次|后来|还记得|[，, ]){0,5}'
                   r'(?:' + _PAIR.pattern + r').{0,28}(?:过|了|那次|那天)')
_RECALL = re.compile(r'最早|头一?[回次]|第一次|首次|最初|还记得|记不记得|那次|那回')


def joint_topic(query):
    """An explicit, concrete question about the pair. A name is not a participant ID."""
    if (not _PAIR.search(query) or not _RECALL.search(query)
            or not days.safe(query) or forget_spec(query) or days.FICTION.search(query)
            or days.THIRD_PARTY.search(query) or days.NO_PIN.search(query) or _AMEND.search(query)
            or days.PLAN.search(query) or query.lstrip().startswith(('/','!','！'))):
        return ''
    words=re.sub(r'一起|什么时候|在哪天|是哪天|哪一次|那时候|那一天|想起来|的事|吗|呢|那天',
                 ' ',_RECALL.sub(' ',_PAIR.sub(' ',query)))
    # Require the actual object, not a shared syllable in two similar names.
    parts=[re.sub(r'^(?:去了?|做了?|画了?|折了?|看了?|玩了?|拍了?|捡了?)','',s)
           for s in re.findall(r'[\u3400-\u9fff]{3,}',words)]
    concrete=[s for s in parts if anchors(s)]
    return concrete[0] if len(concrete)==1 else ''


def first_joint(index,topic):
    """Only a pointer to an eligible, confirmed exchange. The caller re-reads the source."""
    if not topic or not index.get('joint'):return None
    keys=anchors(topic)
    if not keys:return None
    hits=set.intersection(*(index['tokens'].get(term,set()) for term in keys))
    options=hits.intersection(index['joint'])
    if not options:return None
    key=min(options,key=lambda k:(index['labels'][k][1],k))
    at=index['labels'][key][1]
    if any(k in index['amended'] and index['labels'][k][1]>=at for k in hits):return None
    return key,at,index['joint'][key]


def newer_correction(rows,topic,at):
    # A correction can arrive after the most recent background index rebuild.
    for row in rows:
        if row.item.kind=='exchange' and row.item.recorded_at>=at:
            human=json.loads(row.item.text)['human']
            if topic in human and _AMEND.search(human):return True
    return False


def private_index(root,now,privacy,*,memory_path=None,pause=None):
    """Scan off the request path. All databases are opened read-only and separately scoped."""
    pd=Path(root)/'plugin_data'
    learning=pd/'dafeiyu_dialogue/learning.db'
    chat=pd/'dafeiyu_natural_chat/interaction.db'
    photos=pd/'astrbot_plugin_dafeiyu_draw'
    who,where=days.OWNER,days.ORIGIN
    pair=(who,where)
    after=privacy_cutoff(learning,where)
    if after>=now:raise ValueError('Cannot establish privacy boundary')
    if (not learning.is_file() or not chat.is_file()):return {},{}
    base=private_read(learning,'''SELECT id,mid,human_hash,at FROM learning_sources
        WHERE owner=? AND origin=? AND revoked=0 AND at>? AND at<=? AND mid NOT GLOB 'fishworld_*' ''',
        (*pair,after,now))
    valid={r['mid']:r for r in base}
    latest=private_read(learning,'''SELECT l.id,l.kind,l.version,l.payload,l.updated,l.source_id,s.mid
        FROM learned l JOIN learning_sources s ON s.id=l.source_id AND s.owner=l.owner AND s.origin=l.origin
        WHERE l.owner=? AND l.origin=? AND l.status='current' AND s.revoked=0 AND s.at>? AND s.at<=?
        AND s.mid NOT GLOB 'fishworld_*' ORDER BY l.updated''',(*pair,after,now))
    old=private_read(learning,'''SELECT v.entity_id,v.version,v.updated,v.payload,s.mid FROM learned_versions v
        JOIN learning_sources s ON s.id=v.source_id JOIN learned l ON l.id=v.entity_id
        WHERE s.owner=? AND s.origin=? AND s.revoked=0 AND s.at>? AND s.at<=?
        AND l.owner=s.owner AND l.origin=s.origin AND v.version<l.version ORDER BY v.updated''',(*pair,after,now))
    # Active facts from a mixed source survive, but its entire quote may be stale.
    retired={r['mid'] for r in old}
    if private_read(learning,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='retired_quote_sources'",()):
        retired.update(r['mid'] for r in private_read(learning,'''SELECT s.mid FROM learning_sources s
            JOIN retired_quote_sources q ON q.source_id=s.id WHERE s.owner=? AND s.origin=?''',pair))
    counts=Counter()
    styles=defaultdict(Counter)
    samples=Counter()
    style_days=defaultdict(set)
    subjects_by_day=defaultdict(set)
    sources={};labels={};bridges=defaultdict(lambda:defaultdict(list))
    joint={};amended=set()
    tokens=defaultdict(set)
    timeline=[]
    def add(key,kind,at,text,reference,*,important=False,emotive=False,phase=''):
        names=subjects(text)
        counts[kind]+=1
        if key:
            labels[key]=(names,at,bool(important),bool(emotive),phase)
            for term in anchors(text):tokens[term].add(key)
        for tag in names:
            subjects_by_day[tag].add(day(at))
            bridges[tag][kind].append([reference,day(at)])
    previous=defaultdict(list)
    for row in old:
        d=json.loads(row['payload'])
        previous[row['entity_id']].append([row['version'],day(row['updated']),d.get('status','')])
    for row in latest:
        d=json.loads(row['payload'])
        if not days.safe(d.get('summary','')):continue
        add(row['id'],'认知',row['updated'],d['summary']+' '+(d.get('condition') or ''),
            ref('l',row['id']),important=True,phase=d.get('status',''))
        if previous[row['id']]:
            timeline.append(dict(ref=ref('l',row['id']),kind=row['kind'],prior=previous[row['id']],
                current=row['version'],day=day(row['updated']),status=d.get('status','')))
    rows=private_read(chat,'''SELECT e.id,e.at,e.message_id,e.human,e.reply,h.facet,h.importance
        FROM exchanges e LEFT JOIN owner_highlights h ON h.exchange_id=e.id
        WHERE e.qq=? AND e.origin=? AND e.confirmed=1 AND e.at>? AND e.at<=?
        AND e.message_id NOT GLOB 'fishworld_*' ORDER BY e.at,e.id''',(*pair,after,now))
    pairs=set()
    for n,r in enumerate(rows):
        if n%32==0 and pause and pause():return {},{}
        mid=r['message_id'];h=r['human'];a=r['reply']
        src=valid.get(mid)
        if (not src or mid in retired or r['facet']==days.OLD or src['human_hash']!=digest(h)
                or src['id']!='source:'+digest([who,where,mid]) or not safe_pair(h,a)):continue
        key='exchange:'+str(r['id'])
        if _AMEND.search(h):
            amended.add(key)
        elif (r['facet']=='共同经历' and _PAST.search(h) and not days.QUESTION.search(h)
              and not days.PLAN.search(h) and not re.search(r'差点|可能|想要|本来|准备|打算|希望|要是|想象|梦里|也许|没|还要|将来',h)):
            joint[key]=(src['id'],digest([h,a]))
        reference=ref('memory-',r['id'])
        sources[src['id']]=reference
        mode=situation(h)
        if (h,a) not in pairs:
            styles[mode].update(expressions(a))
            samples[mode]+=1
            style_days[mode].add(day(r['at']))
            pairs.add((h,a))
        # A reply is evidence of her expression, never a fact about the person.
        add(key,'对话',r['at'],h,reference,important=(r['importance'] or 0)>=8,
            emotive=bool(days.FEELING.search(h) or days.MILESTONE.search(h)))
    if memory_path:
        if pause and pause():return {},{}
        for r in private_read(Path(memory_path),'''SELECT id,type,updated_at,content,importance
                FROM memories WHERE user_id=? AND session_id=? AND merged_into IS NULL
                AND visibility IN ('private','session','shared','') AND created_at>? AND updated_at<=?
                ORDER BY updated_at''',(*pair,after,now)):
            body=r['content']
            if not days.safe(body) or forget_spec(body) or days.NO_PIN.search(body):continue
            add('long_term:'+str(r['id']),'记忆',r['updated_at'],body,ref('r',r['id']),
                important=r['type']!='daily' or float(r['importance'] or 0)>=7,
                emotive=bool(days.FEELING.search(body)))
    if (photos/'works.db').is_file():
        if pause and pause():return {},{}
        for r in private_read(photos/'works.db','''SELECT g.id,g.completed,g.artifact,g.description,v.visual
                FROM work_gallery g LEFT JOIN album_views v ON g.id=v.work AND g.sha=v.sha
                AND v.epoch=? AND v.state='ready'
                WHERE g.actor=? AND g.origin=? AND g.completed>? AND g.completed<=? ORDER BY g.completed''',
                (privacy,*pair,after,now)):
            name=r['artifact']
            if not re.fullmatch(r'drawing-[a-z0-9_-]{8,155}\.(png|jpg|webp)',name or ''):continue
            if not any((p:=photos/d/name).is_file() and p.resolve()==p for d in ('images','delivered')):continue
            # Creation briefs are useful for discovery but must not become descriptions of a photo.
            text=' '.join(v for v in (r['visual'],r['description']) if days.safe(v))
            add('photo:'+r['id'],'影像',r['completed'],text,ref('p',r['id']))
    rhythms=rhythms_for(styles,style_days,samples)
    panel=dict(statistics=counts,topics={k:dict(v) for k,v in bridges.items()},
               styles=rhythms,changes=timeline)
    return panel,dict(privacy=privacy,labels=labels,styles=rhythms,sources=sources,joint=joint,amended=amended,
                      frequency={k:len(v) for k,v in subjects_by_day.items()},tokens=dict(tokens))


def affinity(index,query,now):
    """Small in-memory boosts for related candidates, never a gate or a source of truth."""
    if not index or not query:return {}
    tags=set(subjects(query))
    hits=Counter()
    for word in anchors(query):hits.update(index['tokens'].get(word,()))
    # Match a specific phrase or a shared subject. Scores influence order only within verified sources.
    relevant=set(hits)
    for label in tags:relevant.update(index.get('by_topic',{}).get(label,()))
    result={}
    for key in relevant:
        names,at,important,emotion,status=index['labels'][key]
        overlap=tags.intersection(names)
        age=max(0,(now-at)/86400)
        recurring=max((index['frequency'].get(t,0) for t in overlap),default=0)
        points=(.55*min(4,hits[key])+.32*min(2,len(overlap))+.24*important+.27*emotion
                +.42/(1+age/12)+.12*math.log1p(recurring))
        if status in ('cancelled','resolved'):points+=.4
        result[key]=points
    return result


def prepare(index):
    by_topic=defaultdict(list)
    for key,row in index.get('labels',{}).items():
        for name in row[0]:by_topic[name].append(key)
    index['by_topic']=dict(by_topic)
    return index


def reorder(ranked,weights):
    if not ranked or not weights:return ranked
    # Keep every admitted item. Existing retrieval order breaks ties.
    return [item for _,item in sorted(enumerate(ranked),key=lambda x:x[0]-weights.get(x[1].id,0))]


def voice(index,query):
    if not index or not isinstance(query,str) or not query.strip():return {}
    mode=situation(query)
    row=index['styles'].get(mode)
    if not row:return {}
    ways=row.get('features',list(row['ways']))
    if not ways:return {}
    return {'场合':mode,'以往自己的表达':ways[:2],'记录天数':row['days'],
            '取舍':'仅为过去的表达特点，样本少时尤其偶然。按当下感受自由发挥，不套用原句。'}


def conversation_voice(index,recent):
    """Use the newest admitted human line from recent_interactions, never her own answer."""
    if not recent:return {}
    text=recent[0].get('主人原话')
    if not days.safe(text) or forget_spec(text) or days.NO_PIN.search(text):return {}
    return voice(index,text)
