"""Source-linked Beijing-day highlights for the owner's confirmed private exchanges."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db

from .interaction import SENSITIVE
from .state import INDIRECT, OWNER, forbidden

ORIGIN = 'dafeiyu-qq:FriendMessage:' + OWNER
TZ = timezone(timedelta(hours=8))
DAYS = 180
# Query windows are independent of retention. Only transient rows belong to
# the cleanup indexes, even when a contact also speaks in very busy groups.
TRANSIENT = """(confirmed<>1 OR origin<>'dafeiyu-qq:FriendMessage:'||qq
                OR message_id GLOB 'fishworld_*')"""
# Categories guide retrieval. They never establish that a plan happened or a mood persists.
PRIVATE = re.compile(r'隐私|别告诉|别提|别记|不要记|不许说|身份证|银行卡|家庭住址|门牌号|手机号|https?://|(?:\d[ -]?){8,}|\x60{3}|\[CQ:|<system_reminder>|<!--|【鱼的世界后台', re.I)
FICTION = re.compile(r'假如|假设|如果|举例|比如|小说|剧本|台词|角色扮演|转发|引用|听说|他说|她说|朋友说|[“”「」『』"]')
COMFORT = re.compile(r'安慰|抱抱|暖心|谢谢你|陪着你|我陪你|辛苦了|别难过|做得好|真棒|夸你|有我在|为你骄傲')
FEELING = re.compile(r'开心|高兴|感动|难过|失落|委屈|伤心|焦虑|担心|紧张|害怕|生气|好累|想你|心情|想念|想死你了|难受|烦死|心烦|想哭|没劲|好烦|好困|无聊|放心了|有点累|不太舒服|被治愈|被你逗笑|暖暖的|陪陪我|想和你聊|有你真好')
BOUNDARY = re.compile(r'不喜欢|讨厌|别再|别总|不要总|不想听|别这样|别这么|说话.{0,4}(短|长|自然)|少说点')
PLAN = re.compile(r'约好|约定|答应|打算|准备|下次|明天|后天|下周|待会|周末|提醒我|说好了|等我|还没|比赛|面试|考试|复查|旅行')
CHANGE = re.compile(r'取消|改到|改期|不去了|不去啦|算了|结束了|办完|完成了|搞定|已经.{0,10}了|不用了|改成|说错了|更正|推迟|作废|考完|面试完|没通过|通过了')
JOINT = re.compile(r'咱们|我们俩|咱俩|我俩|我们两个|跟你一起|和你一起|一起|你陪我|我陪你|你给我(?:画|拍|取|起|做|唱|写|选|讲)|你上次|咱的|第一次|暗号|约好|纪念日|老梗')
MILESTONE = re.compile(r'纪念日|暗号|老梗|(?:一起|咱俩|我们俩|我俩|你陪我|我陪你).{0,20}(?:过|了|那次|那天)|第一次.{0,15}(?:一起|陪我|见面|遇见|给我)|(?:上次|那天|那次).{0,16}(?:一起|你给我|你陪我)')
STABLE = re.compile(
    r'我(?:一直|比较|平时|通常|更|最|只|还是|就|向来|以前|现在|从来|其实|一般|偏|可|特别|很|挺|蛮|真|也|都|不太){0,3}'
    r'(?:只(?:吃|喝|用|玩|看|听|要)|爱(?:吃|喝|听|看|玩)|喜欢|偏爱|偏好|习惯|不(?:吃|喝|碰|用|爱|太喜欢)|讨厌|怕辣|受不了)'
    r'|(?:对我|跟我|和我)(?:说话|聊天).{0,12}(?:短|简单|自然|温柔|直接|随意)'
    r'|以后(?:都|就|还是|你就|你要|跟我|和我)(?:叫|喊|称呼|用|发|说|聊)|我(?:的)?(?:昵称|小名|老家|家乡|星座|爱好|职业|属相)'
    r'|我(?:家|养的|家的)(?:小|有一只|有只)?(?:猫|狗|兔|宠物|鹦鹉)|我(?:养了|有)(?:一只|只)(?:猫|狗|兔|鹦鹉)')
TEMPORARY = re.compile(r'今天|今晚|这次|这回|这会儿|这一回|这一顿|暂时|现在先|突然|一下子|一会儿|刚才|这两天|最近几天')
THIRD_PARTY = re.compile(r'我(?:的)?(?:朋友|同事|同学|室友|邻居)|(?:别人|家人|爸妈|妈妈|爸爸|姐姐|哥哥)(?:说|觉得|想让)|替.{1,6}问|转述')
ACTIVITY = re.compile(r'(?:我|刚刚?|终于|已经|正在|又|今天|昨晚).{0,10}(?:打了|玩了|看完|读完|到了|买了|吃了|喝了|学了|去了|回来|下班|加班|排位|连跪|连败|开黑|出差|搬家|上班|出门|回家)|第一次|通关|拿到|赢了|输了|掉分|做了个梦')
CREATIVE = re.compile(r'画一|画个|画张|拍一|拍个|拍张|照片|自拍|相片|那幅画|这幅画|画得|拍得|发张|发个图|插画|那张图|这张图|再来一张|换一张|上一张|这张好|那张好')
FEEDBACK = re.compile(r'就这个|选这个|我选|选第|就它了|更喜欢|挺喜欢|还挺好|好看|好听|好吃|太甜|太辣|太咸|少放点|别加|换成|换一个|不要这个|就这样说|叫这个|喜欢这个|喜欢这种|好可爱|真可爱|太长了|短一点|自然点')
OLD = '已更新的原话'
PERSONAL = re.compile(r'(?:我(?:自己)?的?|本人)(?:生日|名字|叫(?!你|他|她|人|大家)|最?喜欢|爱吃|不爱吃|不喜欢|习惯|讨厌|家里|爸爸?|妈妈?|哥哥|姐姐|弟弟|妹妹|儿子|女儿)|(?:以后|请|可以)叫我.{1,12}$')
NO_PIN = re.compile(r'住址|电话|生病|手术|复查|体检|吃药|诊断|工资|收入|余额|借款|欠款|秘密|私密|我朋友|我同学|我同事')
QUESTION = re.compile(r'[?？]|吗[呀啊呢。！]*$|猜猜|你还记得|你觉得|是谁|几月|是哪|哪天|叫什么|叫啥|喜不喜欢|你知道|忘了没')
BIRTHDAY = re.compile(r'(?:我(?:的)?|本人)?生日(?:是|在|改成|其实是|应该是|[:：，, ]|[0-9一二三四五六七八九十农阳阴])|(?:月.{1,4}[日号]|今天)是我(?:的)?生日')
NAME = re.compile(r'(?:^|[，。！, ]|其实|记住)(?:我(?:的)?名字(?:是|叫)|我叫(?!你|他|她|人|大家))')
ADDRESS = re.compile(r'(?:以后|可以|还是|请|改成|改为|就|别再|不要再)叫我')
REQUEST = re.compile(r'请记住|帮我记住|你要记住|记住了?[，,：:]|别忘了我|以后叫我|请记得')
SMALL = re.compile(r'(?:[好嗯哦噢嘿哎啊呀哈行是的对吧呢啦嘛哇呜嘻？！!?。~～\s]|在吗|知道了|没事|收到|晚安|早安|早上好|可以|谢谢)+$')


def safe(text):
    return bool(isinstance(text, str) and text.strip() and not SENSITIVE.search(text)
                and not PRIVATE.search(re.sub(r'(?<!\d)20\d\d-[01]\d-[0-3]\d(?!\d)', '日期', text))
                and not forbidden(text))


def fact_slot(text):
    """Only collapse values which are unambiguously about the same person and trait."""
    if QUESTION.search(text) or FICTION.search(text):
        return None
    if BIRTHDAY.search(text) and (re.search(r'我(?:的)?生日',text) or not re.search(r'爸|妈|姐|妹|哥|弟|朋友|你|他|她|孩子|猫|狗', text.replace('你记住',''))):
        return 'birthday'
    if ADDRESS.search(text):
        return 'address'
    if NAME.search(text):
        return 'name'
    preference = re.search(r'我(?:现在|已经|以后|最|再也|也|更|一直|平时|一般|其实|特别|还是){0,3}(?:(?:不再|不)?(?:喜欢|爱吃|爱喝|偏爱|讨厌)|(?:只|不再|不)(?:吃|喝))([^，。！、\s]{1,16})', text)
    if preference:
        obj = re.sub(r'^(?:吃|喝)|(?:了|啦|呀|啊)+$', '', preference[1])
        if obj:
            return 'preference:' + obj
    return None


def classify(human, reply, learned=None):
    s = human.strip()
    if (not safe(s) or not safe(reply) or s.startswith(('/', '!', '！', '忘记', '删除', '忘掉'))
            or FICTION.search(s) or THIRD_PARTY.search(s) or SMALL.fullmatch(s)):
        return None
    if learned == 'superseded':
        return OLD, 1
    stated = not QUESTION.search(s) and not re.search(r'能不能|是不是|要不要|会不会|是啥|能否|怎么样|好不好|叫什么|建议我',s)
    pin = stated and not NO_PIN.search(s + reply)
    if pin and learned in ('preference', 'fact'):
        return ('已确认偏好' if learned == 'preference' else '已确认事实'), 10
    if pin and (REQUEST.search(s) or (not TEMPORARY.search(s) and
                (PERSONAL.search(s) or STABLE.search(s) or BOUNDARY.search(s) or fact_slot(s)))):
        return '偏好与重要原话', 10
    if CHANGE.search(s):
        return '后续与变更', 8
    if PLAN.search(s) or learned == 'planned':
        return '约定与待续', 8 if learned else 7
    if JOINT.search(s) and MILESTONE.search(s) and pin:
        return '共同经历', 9
    if COMFORT.search(s) or FEELING.search(s):
        return '感受与相处', 8
    if JOINT.search(s):
        return '共同经历', 7
    if CREATIVE.search(s):
        return '照片与创作话题', 6
    if ACTIVITY.search(s) or learned == 'event':
        return '生活与近况', 7
    if BOUNDARY.search(s) or STABLE.search(s) or FEEDBACK.search(s):
        return '当时的偏好话题', 6
    if len(s) < 3 or re.search(INDIRECT, s):
        return None
    return '聊天话题', 3


def learned_links(path, mid=None):
    """Read only owner-scoped, versioned labels. A message id alone is not proof."""
    path = Path(path).parent.parent/'dafeiyu_dialogue/learning.db'
    if not path.is_file():
        return {}
    sql = '''SELECT s.mid,s.human_hash,l.kind,l.payload FROM learned l
             JOIN learning_sources s ON s.id=l.source_id
             WHERE l.owner=? AND l.origin=? AND l.status='current'
             AND s.owner=l.owner AND s.origin=l.origin AND s.revoked=0'''
    args = [OWNER, ORIGIN]
    links = {}
    try:
        with closing(_connect_db(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            if mid is None:
                for key, digest in db.execute('''SELECT s.mid,s.human_hash FROM learned_versions v
                        JOIN learning_sources s ON s.id=v.source_id JOIN learned l ON l.id=v.entity_id
                        WHERE s.owner=? AND s.origin=? AND s.revoked=0 AND l.owner=s.owner
                        AND l.origin=s.origin AND l.version>v.version''', args):
                    links[key] = (digest, 'superseded')
            else:
                sql += ' AND s.mid=?'
                args.append(str(mid))
            for key, digest, kind, payload in db.execute(sql+' ORDER BY l.updated,l.id', args):
                if kind == 'event':
                    try:
                        if json.loads(payload).get('status') in ('ongoing','planned'):
                            kind = 'planned'
                    except (ValueError,AttributeError,TypeError):
                        continue
                if kind in ('preference','fact') or links.get(key,(None,None))[1] not in ('preference','fact'):
                    links[key] = (digest, kind)
    except (sqlite3.Error,OSError):
        return {}
    return links


def refresh(db, links, *, full=False):
    sql = """SELECT id,human,reply,at,message_id FROM exchanges WHERE qq=? AND origin=?
             AND confirmed=1 AND message_id NOT GLOB 'fishworld_*'"""
    if full:
        batches = [(sql, (OWNER,ORIGIN))]
    else:
        ids = list(links)
        batches = [(sql+' AND message_id IN ('+','.join('?' for _ in group)+')', (OWNER,ORIGIN,*group))
                   for group in (ids[i:i+400] for i in range(0,len(ids),400))]
    for query, args in batches:
        for eid, human, reply, at, mid in db.execute(query, args):
            update(db, eid, human, reply, at, links.get(mid))


def install(db, path):
    db.execute(f'CREATE INDEX IF NOT EXISTS exchange_transient_peer ON exchanges(qq,at,id) WHERE {TRANSIENT}')
    db.execute(f'CREATE INDEX IF NOT EXISTS exchange_transient_time ON exchanges(at,id) WHERE {TRANSIENT}')
    db.execute('CREATE INDEX IF NOT EXISTS exchange_origin_time ON exchanges(origin,at,id)')
    # Keep only references. Forgetting a source also removes its daily entry.
    db.execute('''CREATE TABLE IF NOT EXISTS owner_highlights(
        exchange_id INTEGER PRIMARY KEY, day TEXT NOT NULL, facet TEXT NOT NULL, importance INTEGER NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS owner_days ON owner_highlights(day,facet,importance DESC,exchange_id DESC)')
    db.execute('''CREATE TRIGGER IF NOT EXISTS forget_highlight AFTER DELETE ON exchanges
                BEGIN DELETE FROM owner_highlights WHERE exchange_id=OLD.id; END''')
    db.execute('''CREATE VIEW IF NOT EXISTS owner_daily AS
        SELECT * FROM (SELECT h.*,row_number() OVER (
            PARTITION BY day,facet ORDER BY importance DESC,exchange_id DESC) AS place
            FROM owner_highlights h) WHERE place<=2''')
    # Reclassify the existing archive as well. Keep the original exchanges intact.
    refresh(db, learned_links(path), full=True)


def update(db, eid, human, reply, at, link=None):
    learned = None
    if link and hashlib.sha256(json.dumps(human,ensure_ascii=False).encode()).hexdigest()==link[0]:
        learned = link[1]
    info = classify(human, reply, learned)
    if not info:
        db.execute('DELETE FROM owner_highlights WHERE exchange_id=?', (eid,))
        return
    day = datetime.fromtimestamp(at, TZ).date().isoformat()
    db.execute('''INSERT INTO owner_highlights VALUES(?,?,?,?) ON CONFLICT(exchange_id) DO UPDATE SET
        day=excluded.day,facet=excluded.facet,importance=excluded.importance
        WHERE (day,facet,importance)<>(excluded.day,excluded.facet,excluded.importance)''', (eid, day, *info))


def prune(db, now):
    return db.execute(f'DELETE FROM exchanges WHERE {TRANSIENT} AND at<?',(now-30*86400,)).rowcount


def trim(db, qq, origin):
    db.execute(f'''DELETE FROM exchanges WHERE id IN (
        SELECT id FROM exchanges WHERE {TRANSIENT} AND qq=?
        ORDER BY at DESC,id DESC LIMIT -1 OFFSET 100)''',(qq,))
    db.execute(f'''DELETE FROM exchanges WHERE id IN (
        SELECT id FROM exchanges WHERE {TRANSIENT}
        ORDER BY at DESC,id DESC LIMIT -1 OFFSET 2000)''')
