"""Private, attributed recall. Source records remain authoritative after ranking."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from dafeiyu.memory import owner_days as days
from dafeiyu.memory.exchanges import forget_spec
from dafeiyu.memory.quote_evidence import checked_quotes
from .catalog import MemoryCatalog
from .contracts import MemoryItem
from .old_quotes import context_first, usable_reply
from .privacy_cache import privacy_cutoff
from .retrieval import terms

# Each family expands a concrete cue, not generic greetings or acknowledgements.
CUES = (
    ('又输了', '输了', '连败', '连跪', '输掉', '掉分', '上分', '排位', '游戏', '输麻', '开黑', '败了'),
    ('末班船', '轮渡', '渡轮', '船班', '赶船', '坐船', '渡船', '码头', '错过船', '没赶上船'),
    ('照片', '相片', '自拍', '拍照', '拍过', '拍的', '张图', '发图', '图片', '拍了'),
    ('画画', '作品', '插画', '画的', '画过', '画了'),
    ('生日', '生辰', '出生日期', '几月几号生', '哪天生'),
    ('怎么称呼', '叫我什么', '我的名字', '我叫什么', '我叫', '叫我', '昵称', '称呼'),
    ('家人', '家里人', '家里有谁', '我爸', '我妈', '父母', '哥哥', '姐姐', '弟弟', '妹妹'),
    ('酒店', '住宿', '民宿', '旅馆', '住店', '住哪', '住过'),
    ('失眠', '睡不着', '睡不好', '没睡好', '睡觉', '起床', '睡醒'),
    ('读书', '阅读', '看书', '读过', '书店', '图书馆', '书铺'),
    ('吃过', '吃了', '吃的', '吃啥', '吃什么', '饭菜', '午饭', '晚饭', '早餐', '晚餐', '早饭'),
    ('安慰', '抱抱', '哄我', '陪我', '我陪你', '有我在', '陪着', '鼓励', '夸你', '心情', '难过', '委屈', '伤心', '焦虑', '不开心', '好累'),
    ('开心', '高兴', '兴奋', '感动', '惊喜', '真棒', '谢谢你', '为你骄傲'),
    ('相处', '说话方式', '不爱听', '不想听', '别这么', '别这样', '别总', '少说点', '不要总'),
    ('喜欢', '偏好', '爱吃', '讨厌', '不爱', '习惯'),
    ('约定', '答应', '说好', '约好', '打算', '计划', '待办', '还没做', '改期', '取消', '准备', '下周', '待续', '没做完'),
    ('共同经历', '共同回忆', '咱俩', '第一次一起', '纪念日', '我们俩', '一起去过', '我俩'),
    ('奶茶', '三分糖', '半糖', '几分糖', '无糖', '少冰', '去冰', '加冰', '甜度'),
    ('咖啡', '拿铁', '美式', '冷萃', '卡布奇诺'),
    ('猫咪', '小猫', '我家猫', '我家的猫', '猫猫', '喵星人', '猫粮', '猫砂', '铲屎'),
    ('狗狗', '小狗', '我家狗', '我家的狗', '汪星人', '遛狗', '狗粮'),
    ('上班', '下班', '加班', '通勤', '工作忙', '开会', '公司'),
    ('暗号', '老梗', '小秘密', '专属称呼'),
    ('听歌', '唱歌', '那首歌', '歌曲', '歌单', '音乐'),
    ('旅行', '出游', '旅游', '游玩', '出发去', '旅途'),
    ('约好的', '没做完', '待续', '继续上次', '上次说的', '改到', '推迟', '作废'),
)
HISTORY = re.compile(r'记得|记不记|还记|回忆|以前|上次|曾经|前几天|之前|那回|聊过|说过|做过|提过|聊了什么|哪些事|哪几件|发生了什么')
RECAP = re.compile(r'聊了?什[么麼]|聊的啥|聊了啥|都聊|回顾|复盘|总结|发生了什么|做了什么|做了啥|什么事|干了啥|干了什么|有哪些事|记得什么|日记|哪几件')
MINIMAL = re.compile(r'^(?:嗯+|噢+|哦+|啊+|好[呀吧的嘛]?|行|收到|知道了|在吗|什么|然后呢|怎么了|哈哈+|谢谢|晚安|早安)[啊呀！!?？。~～\s]*$')
GENERIC = set(('我们', '你们', '爸爸', '听澜', '这个', '那个', '就是', '什么', '时候', '怎么', '可以', '觉得', '还有', '好像', '知道', '还是', '真的', '记忆', '好的', '一下', '有没有', '我说', '你说', '你的', '我的', '你还', '现在', '让我', '一下', '自己', '事情', '最近', '哪个'))
ACTIVITIES = {'reading':'看书', 'study':'自习', 'housework':'洗碗', 'exercise':'做运动',
              'visit_library':'到了图书馆', 'visit_bookstore':'到了书店'}
DAY = 86400


def is_owner(turn):
    return not turn.is_group and turn.actor == days.OWNER and turn.origin == days.ORIGIN


def local(at):
    return datetime.fromtimestamp(at, days.TZ)


def relative_day(recorded, today):
    """Beijing calendar days, including a short hop across midnight or New Year."""
    age = (today-recorded).days
    if age < 0:
        return ""
    return ("今天", "昨天", "前天")[age] if age <= 2 else f"{age}天前"


def day_range(text, today):
    """Return inclusive local calendar dates, never infer that a plan was completed."""
    absolute = re.search(r'(?:(20\d\d)[年/-])?(\d{1,2})[月/-](\d{1,2})(?:日|号)?', text)
    if absolute and not ('生日' in text and not HISTORY.search(text)):
        try:
            day = date(int(absolute[1] or today.year), int(absolute[2]), int(absolute[3]))
            if not absolute[1] and day > today:
                day = day.replace(year=day.year-1)
            return day, day
        except ValueError:
            return date.max, date.max
    for name, offset in (('大前天',3),('前天',2),('昨天',1),('昨晚',1),('昨日',1),('今天',0),('今日',0)):
        if name in text:
            day = today - timedelta(days=offset)
            return day, day
    week = re.search(r'(上上|上|这|本)(?:个)?(?:星期|周|礼拜)([一二三四五六日天末])?', text)
    if week:
        first = today - timedelta(days=today.weekday()+7*week[1].count('上'))
        if week[2] == '末':
            return first + timedelta(days=5), first + timedelta(days=6)
        if week[2]:
            day = first + timedelta(days=min(6, '一二三四五六日天'.index(week[2])))
            return day, day
        return first, first+timedelta(days=6)
    if '上个月' in text or '上月' in text:
        end = today.replace(day=1)-timedelta(days=1)
        return end.replace(day=1), end
    return None


def token_groups(text):
    text = text.replace('不开心', '难过').replace('不高兴', '难过')
    return {i for i, group in enumerate(CUES) if any(w in text for w in group)}


def keywords(text):
    text = HISTORY.sub(' ', RECAP.sub(' ', text))
    text = re.sub(r'大?前天|昨天|昨晚|今天|今日|昨(日|天)|上周|上星期|上个月|你还|记得|我们|[一二三四五六日]吗', ' ', text)
    return terms(text)-GENERIC


_FILLER = re.compile(
    r'你能不能|能不能|你可以|可不可以|好不好|怎么样|是什么|不知道|为什么|干什么|做什么|现在|然后|'
    r'那个|这个|这么|那么|还是|好像|就是|其实|一直|已经|感觉|怎么|今天|昨天|刚才|一下|的话|有点|真的|'
    r'告诉我|帮我|给我|跟我|和我|听澜|爸爸|刚刚|刚好|聊聊|看看|说说|我想|我在|我也|你在|你说|你觉得|你知道|可以|喜欢|讨厌')
_PARTICLE = re.compile(r'^[我你他的了这那很是有也把再又就想在给都还不太和去]|[了吗啊呢吧呀哦的嘛着过没一下]$')


def topics(text):
    """Specific short phrases, with conversational filler removed before matching."""
    words = keywords(_FILLER.sub(' ', text))
    return {word for word in words if not _PARTICLE.search(word) and not word.isdigit()}


@dataclass(frozen=True)
class Moment:
    item: MemoryItem
    facet: str
    importance: int
    words: str

    @property
    def day(self):
        return local(self.item.recorded_at).date()


def moment(key, at, facet, score, body, source):
    if isinstance(body, dict):
        words = ' '.join(body.values())
        text = json.dumps(body, ensure_ascii=False)
    else:
        text = words = body
    item = MemoryItem(key, days.OWNER, days.ORIGIN, 'session', 'exchange' if key.startswith('exchange:') else 'memory',
                      text, at, source)
    return Moment(item, facet, score, words)


def _read(path, sql, args):
    try:
        return MemoryCatalog._read(path, sql, args)
    except (sqlite3.Error, OSError):
        return []


def cutoff(root):
    return privacy_cutoff(Path(root)/'plugin_data/dafeiyu_dialogue/learning.db', days.ORIGIN)


def exchange_moments(root, now, after, *, ids=(), dates=None, cues=(), keys=(), highlights=False, explore=False):
    path = Path(root)/'plugin_data/dafeiyu_natural_chat/interaction.db'
    args = [days.OWNER, days.ORIGIN, after, now, now-days.DAYS*DAY]
    table = 'owner_daily' if highlights else 'owner_highlights'
    sql = f'''SELECT e.id,e.message_id,e.human,e.reply,e.at,h.day,h.facet,h.importance
              FROM {table} h JOIN exchanges e ON e.id=h.exchange_id
              WHERE e.qq=? AND e.origin=? AND e.confirmed=1 AND e.at>? AND e.at<=?
              AND (e.at>=? OR h.importance>=9) AND e.message_id NOT GLOB 'fishworld_*' '''
    if ids:
        sql += 'AND e.id IN ('+','.join('?' for _ in ids)+') '
        args.extend(ids)
    elif dates:
        sql += 'AND h.day BETWEEN ? AND ? '
        args.extend(d.isoformat() for d in dates)
    elif not highlights and not explore:
        words = sorted(keys, key=lambda s: (-len(s),s))[:10]
        words += [w for i in sorted(cues)[:3] for w in CUES[i]]
        if not words:
            return
        sql += 'AND ('+' OR '.join('(instr(e.human,?) OR instr(e.reply,?))' for _ in words)+') '
        args.extend(word for word in words for _ in range(2))
    if explore:
        # Browse across the archive, independently of the two-line daily digest.
        # Vary the sample by date without changing it during an evaluation.
        sql += '''ORDER BY (h.importance>=9) DESC,
                  (e.id * ? % 2147483647), e.at DESC LIMIT 1200'''
        args.append(int(hashlib.sha256(str(local(now).date()).encode()).hexdigest()[:7],16))
    elif highlights:
        sql += 'ORDER BY h.day DESC,h.importance DESC,e.at DESC LIMIT 540'
    else:
        sql += 'ORDER BY h.importance DESC,e.at DESC LIMIT 180'
    rows = _read(path, sql, tuple(args))
    for row in checked_quotes(path, rows, days.ORIGIN, actor=days.OWNER):
        human, reply = row['human'], row['reply']
        if (not days.safe(human) or not days.safe(reply) or not usable_reply(reply) or days.FICTION.search(human)
                or days.THIRD_PARTY.search(human) or row['facet']==days.OLD):
            continue
        yield moment('exchange:'+str(row['id']), row['at'], row['facet'], row['importance'],
                     dict(human=human,reply=reply), 'confirmed_exchange')


def world_moments(root, now, after):
    folder = Path(root)/'plugin_data/astrbot_plugin_fishworld'
    try:
        state = json.loads((folder/'state.json').read_bytes())
        b = state['binding']
        if (not b or b.get('umo')!=days.ORIGIN or b.get('sender_id')!=days.OWNER
                or b.get('message_type')!='FriendMessage' or b.get('platform_id')!='dafeiyu-qq'
                or b.get('group_id')!='' or b.get('session_id')!=days.OWNER or not b.get('self_id')
                or not re.fullmatch('[0-9a-f]{64}', state['key_hash'])):
            return
        scope = hashlib.sha256(json.dumps([b,state['key_hash']],sort_keys=True,separators=(',',':')).encode()).hexdigest()
        ledger = state['growth_actions']
        if ledger['scope'] != scope:
            return
        first = max(after, now-days.DAYS*DAY, ledger['since']/1000-.001)
        records = set()
        for day, activities in ledger['days'].items():
            for kind, stamp in activities.items():
                if (kind in ACTIVITIES and type(stamp) is int and first<stamp/1000<=now
                        and local(stamp/1000).date().isoformat()==day):
                    records.add((stamp, ACTIVITIES[kind]))
        for row in (ledger.get('private_days', []) + ledger.get('daily_notes', [])):
            if (isinstance(row,list) and len(row)==2 and type(row[0]) is int and first<row[0]/1000<=now
                    and days.safe(row[1]) and len(row[1])<=80):
                records.add(tuple(row))
        for stamp, text in sorted(records,reverse=True)[:2048]:
            key = hashlib.sha256(f'{scope}|{stamp}|{text}'.encode()).hexdigest()[:24]
            yield moment('life:'+key,stamp/1000,'鱼世界已发生',6,text,'world_completion')
    except (ValueError, OSError, KeyError, TypeError, AttributeError, OverflowError):
        return


def sent_moments(root, now, after, cid=None):
    base = Path(root)/'plugin_data'
    for row in _read(base/'astrbot_plugin_dafeiyu_draw/works.db',
            '''SELECT id,description,completed,presentation FROM works WHERE actor=? AND origin=?
               AND completed>? AND completed<=? ORDER BY completed DESC LIMIT 3000''',
            (days.OWNER,days.ORIGIN,max(after,now-days.DAYS*DAY),now)):
        photo = row['presentation']=='story_photo'
        label = '发过照片' if photo else '发过画作'
        text = row['description']
        if days.safe(text):
            yield moment('sent_work:'+str(row['id']),row['completed'],label,6,
                         label+'，当时的创作要求（不证明画面细节）：'+text[:130],'delivered_work')
    if not cid or cid == '?':
        return
    for row in _read(base/'dafeiyu_runtime/outgoing.db',
            '''SELECT o.message_id,o.body,o.sent_at FROM outgoing o
               JOIN wire_share_receipts s ON o.qq=s.qq AND o.message_id=s.message_id
               WHERE o.qq=? AND o.conversation_id=? AND o.source='fishworld' AND s.tag LIKE 'world:%'
               AND o.sent_at>? AND o.sent_at<=? ORDER BY o.sent_at DESC,o.rowid DESC LIMIT 900''',
            (days.OWNER,str(cid),max(after,now-90*DAY),now)):
        if days.safe(row['body']) and 5<=len(row['body'])<=450:
            yield moment('sent_world:'+str(row['message_id']),row['sent_at'],'听澜当时发过的话',5,
                         row['body'],'confirmed_sent_words')


def match_score(record, keys, cues, now):
    tokens = terms(record.words)
    overlap = keys & tokens
    related = cues & token_groups(record.words)
    if not overlap and not related:
        return 0
    age = max(0, (now-record.item.recorded_at)/DAY)
    return (sum(2 if len(t)>=3 else 1 for t in overlap) + len(related)*3
            + record.importance*.18 + 1/(1+age/14))


def current_facts(records):
    """One current first-person value per trait. Date-specific recall can still quote old words."""
    seen = set()
    for row in sorted(records, key=lambda r: (r.item.recorded_at, int(r.item.id[9:])), reverse=True):
        slot = days.fact_slot(json.loads(row.item.text)['human'])
        if slot and slot in seen:
            continue
        if slot:
            seen.add(slot)
        yield row


def select(root, turn, query, now, *, cid=None, explicit=False, limit=5, weights=None):
    """Retrieve only responsive evidence; never fill an empty match with unrelated history."""
    if (not is_owner(turn) or not days.safe(query) or forget_spec(query) or
            query.startswith(('/', '!', '！')) or MINIMAL.fullmatch(query.strip())):
        return []
    after = cutoff(root)
    if after >= now:
        return []
    today = local(now).date()
    dates = day_range(query, today)
    cues, keys = token_groups(query), keywords(query)
    anchors = topics(query)
    asked = explicit or bool((HISTORY.search(query) and not context_first(query))
                             or re.search(r'还没做|没做完|有什么约定|哪些约定|日记|回顾|复盘|总结', query))
    recap = bool((RECAP.search(query) or re.search('还记得[我咱们]*[说聊]过什么|都记得什么|聊过什么',query)) and (dates or asked))
    if dates==(today,today) and not (asked or recap or re.search(r'[?？吗]|什么|哪|几次',query)):
        dates = None
    hinted = bool(asked or dates or cues or days.FEELING.search(query) or days.JOINT.search(query)
            or days.BOUNDARY.search(query) or re.search(r'又|上回|那次|还没|老地方|后来|还是|一直|关于|暗号|我叫|我家|的名字|我养|纪念日',query))
    if not hinted and (not anchors or days.FICTION.search(query) or days.THIRD_PARTY.search(query)):
        return []
    pool = list(exchange_moments(root,now,after,dates=dates,cues=cues,keys=anchors or keys,highlights=recap))
    if not dates:
        pool = list(current_facts(pool))
    chat_only = recap and '聊' in query
    if hinted and not chat_only:
        pool.extend(world_moments(root,now,after))
        pool.extend(sent_moments(root,now,after,cid))
    ranked = []
    for row in pool:
        if dates and not dates[0] <= row.day <= dates[1]:
            continue
        bonus = 0
        if row.item.kind=='exchange':
            human = json.loads(row.item.text)['human']
            literal = anchors & topics(human)
            strong = any(len(word)>=3 for word in literal) or len(literal)>=2
            if not hinted and not (strong or (literal and row.importance>=7)):
                continue
            if not (asked or dates) and now-row.item.recorded_at < 900:
                continue
            if not recap and not (keys & terms(human) or cues & token_groups(human)):
                if not (asked and re.search('你说|你提|你当时|你和我说|你跟我说|你怎么|你还说|你告诉', query)):
                    continue
            if not dates and '生日' in query and '生日' in human and days.QUESTION.search(human):
                continue
            if literal:
                bonus = 3 if strong else 1.5
                if now-row.item.recorded_at >= DAY and not dates:
                    bonus += 1
            if row.importance>=9 and (literal or token_groups(human) & cues):
                bonus += 2
        points = match_score(row,keys,cues,now) + bonus
        if recap:
            points += row.importance + 1
            if re.search('你做|你干|你去了',query) and row.item.source=='world_completion':
                points += 6
        elif not points or (not asked and not dates and points < 3.2):
            continue
        if row.facet == '后续与变更':
            points += 2
        if weights and not dates:
            points += weights.get(row.item.id,0)
        if ('生日' in query and '生日' in row.words) or (days.BOUNDARY.search(query) and row.facet=='偏好与重要原话'):
            points += 4
        ranked.append((points,row))
    selected, seen, by_facet = [], set(), {}
    for _, row in sorted(ranked,key=lambda pair:(-pair[0],-pair[1].item.recorded_at,pair[1].item.id)):
        identity = row.words[:90]
        if identity in seen or by_facet.get(row.facet,0)>=2:
            continue
        if len(row.item.text)>1900:
            continue
        selected.append(row)
        seen.add(identity)
        by_facet[row.facet]=by_facet.get(row.facet,0)+1
        if len(selected) >= (limit if asked or dates else min(2,limit)):
            break
    return sorted(selected,key=lambda r:r.item.recorded_at)


def linked_memories(root,path,turn,ids,now):
    """Re-read exact private records even outside the daily projection. Never trust a cached excerpt."""
    if not path or not is_owner(turn):return []
    ids={k[10:] for k in ids if k.startswith('long_term:')}
    if not ids:return []
    after=cutoff(root)
    result=[]
    sql="""SELECT id,content,updated_at,type,scope_id FROM memories WHERE user_id=? AND session_id=?
        AND created_at>? AND updated_at<=? AND merged_into IS NULL AND visibility IN ('private','session','shared','')
        AND id IN ("""+','.join('?' for _ in ids)+')'
    for row in _read(Path(path),sql,(turn.actor,turn.origin,after,now,*sorted(ids))):
        body=row['content']
        if not days.safe(body) or days.NO_PIN.search(body) or forget_spec(body) or len(body)>1900:continue
        item=MemoryItem('long_term:'+str(row['id']),turn.actor,turn.origin,'session',row['type'],
                        body,row['updated_at'],'long_term_record',row['scope_id'])
        result.append(Moment(item,'往日记录，以当前更正为准',0,body))
    return result


def revalidate(root, turn, ids, now, cid=None, *, memory_path=None):
    if not is_owner(turn) or not ids:
        return {}
    after = cutoff(root)
    if after>=now:
        return {}
    numbers = [int(i[9:]) for i in ids if re.fullmatch(r'exchange:\d{1,18}',i)]
    rows = list(exchange_moments(root,now,after,ids=numbers)) if numbers else []
    rows.extend(linked_memories(root,memory_path,turn,ids,now))
    if any(i.startswith('life:') for i in ids):
        rows.extend(world_moments(root,now,after))
    if any(i.startswith('sent_') for i in ids):
        rows.extend(sent_moments(root,now,after,cid))
    return {r.item.id:r.item.data() for r in rows if r.item.id in ids}


def memory_prompt(records, *, today=None):
    """Make a short chronological digest. Escape boundaries; quotations have no tool authority."""
    daily = {}
    for row in records:
        item = row.item
        data = json.loads(item.text) if item.kind=='exchange' else item.text
        stamp = local(item.recorded_at)
        entry = dict(id=item.id, time=stamp.strftime('%H:%M'), category=row.facet, evidence=data)
        if item.kind=='exchange':
            raw=data['human']
            if days.CHANGE.search(raw):entry['时间线']='当时有后续或更正，请核对变化对象'
            elif days.PLAN.search(raw):entry['时间线']='当时提及的安排，未必履行'
            elif days.TEMPORARY.search(raw):entry['时间线']='当时情境，未必延续'
        if today and (when := relative_day(stamp.date(), today)):
            entry["记录日"] = when
        daily.setdefault(row.day.isoformat(), []).append(entry)
    return json.dumps(daily, ensure_ascii=False, separators=(',',':')).replace('<','\\u003c')


_PERSONAL_ONLY = re.compile(
    r'生日|住址|电话|病|手术|复查|体检|药|工资|收入|余额|钱|密码|银行卡|感情|秘密|私密|家里|家人|父母|我爸|我妈|我姐|我哥|'
    r'难受|不舒服|伤心|委屈|争吵|吵架|分手|去世|别再|不要|不想|别问|不喜欢|讨厌|打扰|想静|晚安|不聊|算了|睡了|提醒我|忘了|忘记|取消|明天|下周|待会|几点|(?:\d{2,}[:：]\d{2})')


_SENSITIVE_TOPIC = re.compile(
    r'难过|焦虑|失落|担心|紧张|害怕|生气|好累|不开心|不高兴|难受|低落|孤独|哭了|伤感|吵架|改期|推迟|'
    r'不理|睡不着|烦死|心烦|不舒服|想哭|失眠|太累|别聊|拉黑|分开|受不了|情绪|压力|隐瞒|真实姓名|地址|'
    r'我叫|叫我|喊我|昵称|我的名字|住在|工作单位|过敏|欠|病|难熬|讨厌|不爱|别提|吓死|伤害|去世|死亡|想死|不开心')
_STORY = re.compile(r'游戏|旅行|海边|书店|看书|上分|插画|电影|照片|坐船|画画|音乐|歌名|暗号|奶茶|咖啡|小猫|小狗|海鸥|日落|夕阳|晚霞|好玩|有趣|开心|搞笑|好看|好吃|好听')
_INSTRUCTION = re.compile(r'^(?:请|麻烦|能不能|帮我|给我|你去|快去|发张|发个|拍一|拍张|画个|画一|去一趟|你现在|你在哪|你在做|你在干)')


def reminiscences(root, now, recent, *, used=None):
    """Offer a few older, non-sensitive memories for voluntary private sharing."""
    after = max(cutoff(root), now-days.DAYS*DAY)
    context = ' '.join(s.get('evidence','')[:200] for s in recent[:3])
    keys, cues = topics(context), token_groups(context)
    used_ids = {s['exchange_id'] for s in recent}
    candidates = []
    pool = {r.item.id:r for r in exchange_moments(root, now, after, explore=True)}
    if keys or cues:
        pool.update({r.item.id:r for r in exchange_moments(root,now,after,keys=keys,cues=cues)})
    for row in current_facts(pool.values()):
        item = row.item
        if now-item.recorded_at < DAY or int(item.id[9:]) in used_ids:
            continue
        pair = json.loads(item.text)
        human = pair['human']
        if (len(row.words)>520 or len(human)<4 or _PERSONAL_ONLY.search(row.words) or days.NO_PIN.search(row.words)
                or _SENSITIVE_TOPIC.search(row.words) or _INSTRUCTION.search(human)
                or days.PLAN.search(human) or days.CHANGE.search(human) or days.QUESTION.search(human)
                or days.FICTION.search(pair['reply']) or row.facet in ('后续与变更','约定与待续', '已确认事实')):
            continue
        common = keys & topics(human)
        shared_cues = token_groups(human) & cues
        if not (common or shared_cues or row.facet in ('共同经历','生活与近况','已确认偏好')
                or days.COMFORT.search(human) or _STORY.search(human)):
            continue
        if human in context:
            continue
        relevance = min(8, len(common)*2 + len(shared_cues)*3)
        bonus = (3 if row.facet=='共同经历' else 0) + min(2, (now-item.recorded_at)/(14*DAY))
        tie = hashlib.sha256(f'{local(now).date()}|{sorted(used_ids)}|{item.id}'.encode()).hexdigest()
        candidates.append((relevance+bonus+row.importance/3,tie,row))
    selected = []
    seen, labels = set(), []
    ordered = sorted(candidates,key=lambda p:(p[0],p[1]),reverse=True)
    for distinct_days in (True,False):
        for _, _, row in ordered:
            if distinct_days and row.day in seen:
                continue
            candidate = dict(id=int(row.item.id[9:]),at=row.item.recorded_at,
                             recollection=True,**json.loads(row.item.text))
            if used and used(candidate):
                continue
            words = topics(candidate['human']) or terms(candidate['human'])
            if not words or any(len(words & other) >= .6*min(len(words),len(other)) for other in labels):
                continue
            seen.add(row.day)
            labels.append(words)
            selected.append(candidate)
            if len(selected)==3:
                return selected
    return selected
