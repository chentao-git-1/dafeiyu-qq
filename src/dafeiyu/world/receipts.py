"""Native FishWorld action and payment receipts for the current private binding."""
from collections import deque
from dafeiyu.dialogue.free_expression import fact as finding
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import logging
logger = logging.getLogger(__name__)

from dafeiyu.world.observation import SHANGHAI, binding_scope
from dafeiyu.world import accessories
from dafeiyu.world import meal_receipts, drink_receipts
from dafeiyu.world import expenses as world_expenses
from dafeiyu.world import journey, verified_context
from dafeiyu.world.trade_memory import TradeMemory
from dafeiyu.life import vehicle_trades

TTL = 30 * 60
ITEM = r'[\w·（）() -]{1,36}?'
SPOKEN_ITEMS = r'[\w·（）() 、-]{1,72}?'
PORTION = re.compile(r'^(?P<count>[1-9]\d*|[一二两三四五六七八九十]+)\s*(?P<unit>份|个|把|盒|杯|盘|袋|根|片|块|碗|瓶|包|颗|条|只|斤)\s*(?=\S)')
DIGITS = str.maketrans('一二两三四五六七八九','1223456789')
TURN_ACKS = 'dafeiyu_native_action_acks'
QUOTED = re.compile(r'“[^”]*”|‘[^’\n]*’|「[^」]*」|『[^』]*』|"[^"\n]*"|\x60[^\x60]*\x60')
# Read only official event lines and labelled state fields. The list of available
# world_do commands in world_now is not evidence that any command was used.
DISCARD_RECEIPT = re.compile(r'(?:你|已)?把[「“]?(?P<item>'+ITEM+r')[」”]?(?:扔掉|丢掉)了?')
OUTCOMES = (
    ('store', re.compile(r'(?:你|已)?把[「“]?(?P<item>'+ITEM+r')[」”]?(?:放进|放入|收进)了?冰箱')),
    ('discard', DISCARD_RECEIPT),
    ('remove', re.compile(r'(?:你)?(?:把[「“]?(?P<item>'+ITEM+r')[」”]?从冰箱(?:取|拿)出|从冰箱(?:里)?(?:取出|拿出)了?[「“]?(?P<from_fridge>'+ITEM+r')[」”]?(?=[。！；，]|$))')),
    ('order', re.compile(r'(?:订单已确认|已下单|下单成功|订单已提交|已点餐)[：:]\s*[「“]?(?P<item>'+ITEM+r')[」”]?(?=[。，；！]|$)')),
    ('cancel', re.compile(r'(?:已取消订单|订单已取消)[：:]\s*[「“]?(?P<item>'+ITEM+r')[」”]?(?=[。，；！]|$)')),
)
COMMANDS = (('fridge-', 'store'), ('throw-', 'discard'), ('order-', 'order'))
LABELS = {'store':'放进冰箱','discard':'扔掉','remove':'取出','order':'下单','cancel':'取消订单','operation':'世界操作','sleep':'开始睡觉', 'accessory_on':'戴上','accessory_off':'摘下','shop_answer':'柜台答复', **meal_receipts.LABELS, **drink_receipts.LABELS}
NATIVE_SLEEP_START = re.compile(r"(?:好的[，,]\s*)?你开始睡觉了[。！!]?$")
SLEEP_FOOTER = re.compile(r"^—— 现在 ((?:[01]\d|2[0-3]):[0-5]\d) · [^\n]*在做：睡觉(?:$|[ ·（(])", re.M)
CLAUSE = re.compile(r'[^，,。！？!?；;\n]+[，,。！？!?；;\n]*|[，,。！？!?；;\n]+')
PREFIX = re.compile(r'^(?:(?:我(?:自己)?|已经|早就|刚才|刚刚|刚把|刚|现在|这次|今天早上|早上|上午|中午|之前|先前|当时|也|都|就|给你|确实|真的|先)\s*)*')
# Only unambiguously first-person completed reports (including dropped subjects).
FOOD = r'(?:饭|面|汤|粥|粉|饺子|包子|奶茶|咖啡|外卖|夜宵|午餐|晚餐|早餐|披萨|汉堡|便当|米线|馄饨|蛋糕|炒蛋|盒饭)'
ORDERED = re.compile(r'^(?:点好(?:了)?|点完(?:了)?|点了|订(?:好|了)|下单(?:了)?)(?:一?(?:碗|份|杯|单|盒))?(?P<item>[\w·]{0,20}?'+FOOD+r')(?:了|啦|呢)?$')
AWAITING = re.compile(r'^(?:那(?:碗|份|杯))?(?P<item>[\w·]{0,14}?'+FOOD+r')(?:还|也|都)?(?:没到|没送到|还在路上)(?:呢|啊)?$')
IN_FRIDGE = re.compile(r'^(?P<item>'+SPOKEN_ITEMS+r')(?:现在|已经|还|都)*在冰箱(?:里|里面)?(?:了|呢)?$')
STORED = re.compile(r'^(?:把|将)?[「“《]?(?P<item>'+SPOKEN_ITEMS+r')[」”》]?'
                    r'(?:(?:已经|已|都|全|也|刚|又|再次|重新|顺手|一并|一起|一块儿?))*'
                    r'(?:(?:放|收|装|塞|搁|存|摆|挪)(?:进|入|回|到)|进)了?冰箱(?:里面|里)?(?:了|啦)?$')
DISCARDED = re.compile(r'^(?:把|将)?[「“《]?(?P<item>'+SPOKEN_ITEMS+r')[」”》]?(?:已|已经|都|全)?(?:扔掉|丢掉|扔了|丢了)(?:了|啦)?$')
FRESHNESS = re.compile(r'[（(](?:不新鲜|变质|过期|坏掉|腐烂|坏)了?[）)]$')
GUARDED = re.compile(r'如果|假如|假设|要是|比如|举例|台词|故事里|你说|他说|她说|我说过|想|打算|准备|(?:并)?没(?:有)?|不要|别|(?:还)?未|应该|可能|的话|(?:吗|么|吧)[啊呢]?$')
OTHER = re.compile(r'^(?:你|他|她|爸爸|妈妈|店员|顾客|别人|朋友)')
# Recognize old bot notices if the model copies them from QQ history.
OLD_NOTICE = {'我还没确认这单有没有点成':'order','我还没确认这份吃的有没有放进冰箱':'store',
              '我还没确认这份吃的有没有扔掉':'discard'}
STOCK_LABEL=re.compile(r'^冰箱（[^）\n]{1,160}）：')
STOCK_ITEM=re.compile(r'([\w·]{1,32})\s+([a-z][a-z0-9-]*)\b(?:\s*(\d+)\s*([份个把盒杯盘袋根片块碗瓶包]))?')
ALREADY_STORED=re.compile(r'^\[E_RULE\]\s*[「“]?([\w· -]{1,36}?)[」”]?已经在冰箱里了[。！!]?$')
FOOD_RECALL=re.compile(r'收(?:拾|的|的是|了|过)?(?:什么|啥|哪[些样个盘])(?:菜|食材|东西)|(?:早上|上午|之前|先前|当时|刚才).{0,14}(?:收菜|放.{0,4}冰箱|冷藏|收的菜)')
PAST=re.compile(r'早上|上午|之前|先前|当时|中午|今天早些时候|\d{1,2}[:：]\d\d')
CREATIVE=re.compile(r'写(?:一|个|段|篇|句)?.{0,5}(?:故事|小说|台词)|角色扮演|造句|模拟对话|复述原话|逐字|照念|翻译')
META_NOTICE=re.compile(r'(?:为什么|怎么|总是|老是|老|反复|这句|原话).{0,12}(?:说|出现|提示|确认这份吃的)|这句(?:话|提示).{0,8}(?:意思|哪来)')
NO_MORE=re.compile(r'^(?:所以|其实|现在|就|也|那|已经)*没(?:什么|啥|有东西)(?:要|需要|可)?(?:再)?收(?:拾)?的(?:了)?$')
FOOD_ASK={'store':re.compile(r'冰箱|冷藏|(?:菜|食材|东西).{0,6}收好|(?:收|放)好了?(?:吗|没)'),
          'order':re.compile(r'点[了好完单餐]|订[了好餐单]|下单|外卖|送到'),
          'discard':re.compile(r'扔|丢掉|丢了')}

def asks_fridge_status(text):
    if not isinstance(text,str) or CREATIVE.search(text) or META_NOTICE.search(text):return False
    human=QUOTED.sub('',text)
    related=re.search(r'(?:放|塞|收|存|搁|装|在|进|查|看|瞅).{0,6}冰箱|冰箱(?:里|中|有|还有|内)|冷藏',human)
    return bool(related and
        re.search(r'[？?]|有没有|有(?:什么|啥)|还在|哪些|多少|哪[些样个]|查|看看|瞅瞅|是不是|[吗嘛没](?:呀|啊|呢)?[。！! ]*$',human)
        and not re.search(r'昨天|上次|当时|明天|如果|假如',human))

@dataclass(frozen=True)
class Receipt:
    action: str
    item: str
    status: str
    observed: float
    when: str
    command: str = ''

def _state_inventory(line):
    label=STOCK_LABEL.match(line)
    if not label:return None
    values=line[label.end():].partition('。')[0]
    result=[]
    for entry in re.split(r'[、，,]',values):
        match=STOCK_ITEM.match(entry.strip())
        if match:
            item,code,count,unit=match.groups()
            if count=='0':continue
            result.append((count+' '+unit+item if count else item,code))
    return result

def _claim(clause, human):
    text = clause.strip().rstrip('，,。！？!?；;\n').strip()
    if not text or clause.rstrip().endswith(('?', '？')) or OTHER.search(text):
        return None
    text = PREFIX.sub('', text)
    # A delivery still on its way presupposes an order, even with 没到.
    match = AWAITING.fullmatch(text)
    if match and not GUARDED.search(match['item']):
        return 'order', match['item']
    if GUARDED.search(text):
        return None
    for action, rule in (('order', ORDERED), ('store', STORED), ('stored', IN_FRIDGE), ('discard', DISCARDED)):
        match = rule.fullmatch(text)
        if match and not OTHER.search(match['item']):
            return action, re.sub(r'(?:又|再次|重新|再一次)$','',match['item'])
    # “放好了” can answer many everyday questions. Constrain only when the
    # current speaker explicitly asked to put a named item into the fridge.
    if text in ('放好了','收好了'):
        match = re.search(r'(?:把|将)?([\w·]{1,24}?)(?:放进|放到|放|收进)冰箱',human)
        if match:
            return 'store',re.sub(r'^(?:请|帮我|你|把|将)+','',match[1])
    if text in ('点好了','订好了','下好了','下单了'):
        item=r'(?:一|这|那)?(?:碗|份|杯|盒)?(?P<item>[\w·]{0,20}?'+FOOD+r')'
        question=re.sub(r'^(?:请|帮我|那你|你|已经|刚才)+','',human.strip())
        match=re.match(item+r'(?:点|订|下单)',question) or re.search(
            r'(?:点|订|下单)(?:好|完)?(?:了)?'+item+r'(?:[了吧吗没呢嘛？?。！!\s]|$)',question)
        if match:
            return 'order',match['item']
    if text in ('扔掉了','丢掉了','扔了','丢了'):
        match=re.search(r'(?:把|将)[「“《]?(?P<item>'+ITEM+r')[」”》]?(?:扔|丢)(?:掉|了|吧)',human)
        if match:
            return 'discard',match['item']
    return None

def _portion_key(match):
    number=match['count'].translate(DIGITS)
    if number.count('十')==1:
        tens,ones=number.split('十')
        number=str(int(tens or 1)*10+int(ones or 0))
    return number,match['unit'],match.string[match.end():]

DISH_ID = re.compile(r'(?:^|-)(dish-[0-9]+)$')


def _dish_item(item):
    item = re.sub(r'^(?:剩下的?|剩余的?|余下的?)', '', item)
    item = re.sub(r'^(?:那|这)(?=[一二两三四五六七八九十0-9])', '', item)
    portion = PORTION.match(item)
    if portion and portion['unit'] in ('份', '个', '盘'):
        digits, _, name = _portion_key(portion)
        return name, int(digits) if digits.isdigit() else None
    return item, None


def _dish_name(spoken, names):
    # “荷包蛋” can refer back to “煎荷包蛋” only if the known portions identify one dish.
    names = set(names)
    if spoken in names or len(spoken) < 2:
        return spoken
    matches = [name for name in names if name.endswith(spoken)]
    return matches[0] if len(matches) == 1 else spoken


def _dish_inventory(rows, *, current):
    """Each cooked portion has a native dish ID, even when the labels are identical."""
    dishes = {}
    for row in rows:
        code = DISH_ID.search(row.command)
        if row.action == 'store' and code and row.status in ('confirmed', 'observed'):
            dishes[code[1]] = row.item
        elif current and row.action in ('remove', 'discard', 'meal_started') and row.status == 'confirmed':
            if code:
                dishes.pop(code[1], None)
            else:
                # An unnamed portion ID cannot identify which of the same dish remains.
                dishes = {key: name for key, name in dishes.items() if name != row.item}
    return dishes


def _turn_portions(acks):
    counts = {}
    for command, fact in acks.items():
        if command.startswith('fridge-dish-') and DISH_ID.search(command) and (put := OUTCOMES[0][1].match(fact)):
            name = put['item'].strip()
            counts[name] = counts.get(name, 0) + 1
    return counts


def _portion_label(name, count):
    return ('一' if count == 1 else '两' if count == 2 else str(count)) + '份' + name


def _matches(action, item, recorded):
    # FishWorld annotates discarded food with its condition. Keep that
    # qualifier in the journal, but do not mistake it for part of the name.
    if action == 'discard':
        item = FRESHNESS.sub('', item.strip()).strip()
        recorded = FRESHNESS.sub('', recorded.strip()).strip()
    if action in ('store','discard','remove'):
        item=re.sub(r'^(?:这|那|刚才那)(?:一)?[盘份把个盒袋](?=\S)', '',item)
    if item == recorded:
        return True
    if action in ('store','discard','remove'):
        supplied=PORTION.match(recorded)
        requested=PORTION.match(item)
        if supplied and not requested:return item==recorded[supplied.end():]
        if supplied and requested:
            # Compare both the stated quantity and unit; an unqualified item
            # name can omit them, but a counted claim cannot change them.
            return _portion_key(supplied)==_portion_key(requested)
    return bool(action == 'order' and recorded and
                (item == '外卖' or recorded.endswith(item) and re.fullmatch(FOOD,item)))

def _confirmed_line(name, line):
    """Read result prose, never instructions, conversation or menu entries."""
    if name=='world_do':
        line=line.partition('。')[0]
    if len(line)>145 or re.search(r'world_|[【#@]|https?://|私[聊信]|留言|说[：:]|可以|如果|还没|无法|失败|尚未|不能|需要|打算|将要|计划|请先',line):
        return ''
    timed=re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d\s+(.+)',line)
    if timed:
        detail=timed[1]
        if re.match(r'完成[：:]|做好了[：:]|已下单[：:]|订单已确认[：:]|把[「“]|买了|卖了|换了衣服[：:]',detail):
            return re.sub(r'^完成[：:]','',detail).split('。')[0].strip()
    elif name=='world_do' and re.match(r'^(?:好的[，,]\s*你|你(?:已经|成功))',line):
        detail=re.sub(r'^好的[，,]\s*','',line).split('。')[0].strip()
        if '了' in detail or re.search(r'已经|成功|完成|^你开始',detail):
            return detail
    return ''

def _action_key(text):
    # Preserve the order of action and object; grammatical particles and a
    # first-person/second-person change are natural when reporting a receipt.
    text=re.sub(r'^(?:好的[，,]|我|你|已经|刚刚|刚才|刚|确实|成功|已)+','',text.strip())
    return re.sub(r'[了\s。！!「」“”]','',text)

def _current_place(line):
    match = re.fullmatch(r'(?:[—\s]*现在\s+\d\d?:\d\d\s*·\s*在|(?:当前)?位置[：:]\s*在?)([^，。；·\n]{1,30})', line.strip())
    return '在' + match[1].strip() if match else ''


def unsupported_world_spans(generated, sources):
    unsupported=[]
    for claim in generated.claims:
        if claim['kind']!='external_action':
            continue
        span=claim['span'].strip()
        if (not re.search(r'了|已(?:经)?|做完|办完|完成',span) or OTHER.match(span) or
                GUARDED.search(span) or QUOTED.search(span) or
                re.match(r'^(?:我)?(?:刚|已经|刚刚)?(?:查|看)(?:到|过|了)',span)):
            continue
        if _claim(span,''):
            continue  # Food actions have more precise object, time and state checks.
        rows=[sources[key]['data'] for key in claim['evidence_ids'] if key in sources]
        world=[row for row in rows if row.get('tool') in ('world_now','world_history','world_do')
               or row.get('id','').startswith('world_action:')]
        fish_ref=any(k.startswith(('tool:world_now','tool:world_history','tool:world_do','world_action:')) for k in claim['evidence_ids'])
        if (not world and not fish_ref) or any(row not in world and row.get('tool')!='send_message_to_user' for row in rows):
            continue
        amounts = {str(row['amount']) for row in world if row.get('currency') == '贝' and 'amount' in row}
        stated = set(re.findall(r'(\d+)\s*贝', span))
        if stated and stated <= amounts:
            continue
        key=_action_key(span)
        if not key:
            continue
        snippets=[]
        for row in world:
            if row.get('id','').startswith('world_action:') and row.get('status')=='confirmed':
                snippets.append(row.get('item') or row.get('receipt',''))
            for line in str(row.get('result') or '').splitlines():
                if row.get('tool') == 'world_now' and (place := _current_place(line)):
                    snippets.append(place)
                fact=_confirmed_line(row.get('tool'),line.strip())
                if fact: snippets.append(fact)
        if not any(key==_action_key(line) for line in snippets):
            unsupported.append(span)
    return unsupported


def _join_items(items):
    return '、'.join(items[:-1])+'和'+items[-1] if len(items)>1 else items[0]

def _join_clauses(edits):
    kept=[]
    for original,replacement in edits:
        if replacement is not None:
            kept.append(replacement)
        elif kept:
            end=re.search(r'([。！？!?\n]+\s*)$',original)
            if end:
                kept[-1]=re.sub(r'[，,；;：:][ \t]*$',lambda _:end[1],kept[-1])
    return ''.join(kept).strip('，,；; \n')


def _spoken_ack(acks, span, human, cited):
    """Recover only the current turn's successful, relevant action and its actual phase."""
    topic=span
    if re.fullmatch(r'(?:我|刚|已经|都|全|也)*(?:弄好|办好|收好|放好|做完|弄完|办完|开始|好了)(?:了|啦)?',span):
        topic+=' '+human
    if '冰箱' in topic or re.search('收好|收起|收进',span):
        items=[]
        portions = _turn_portions(acks)
        for command,fact in acks.items():
            match=OUTCOMES[0][1].match(fact) if command.startswith('fridge-') else None
            if match:
                item=PORTION.sub('',match['item'].strip())
                if portions.get(item, 0) > 1:
                    item = _portion_label(item, portions[item])
                if item not in items:items.append(item)
        if items:
            return finding("冰箱存入",_join_items(items),*items,mode="已确认")
    for command,fact in reversed(acks.items()):
        if command=='sleep' and fact.startswith('你开始睡觉') and re.search('睡|躺|床',topic):
            return finding("睡眠","已经开始睡觉",mode="已确认")
        meal=re.match(r'^你开始吃([^，,。]{1,32})',fact) if command.startswith('eat-') else None
        if meal and ('吃' in topic or meal[1] in topic):
            return finding("用餐",meal[1]+" 开始吃",meal[1],mode="已确认")
    # Other actions have their own native wording. Only substitute a direct
    # acknowledgement the claim actually cited and this bound turn observed.
    direct=[fact for fact in dict.fromkeys(acks.values()) if fact in cited]
    if len(direct)==1:return '我'+direct[0].removeprefix('你')
    return ''

def ledger_for(plugin):
    ledger = getattr(plugin,'world_receipts',None)
    if ledger is None:
        root=getattr(plugin,'root',None)
        path=root/'plugin_data/dafeiyu_dialogue/food_actions.db' if isinstance(root,Path) else None
        ledger = plugin.world_receipts = WorldReceipts(path)
    return ledger


class WorldReceipts:
    def __init__(self,path=None):
        self.path=path
        self.scope = None
        self.day = ''
        self.rows = deque(maxlen=24)
        self.completed = deque(maxlen=24)
        self.expenses = deque(maxlen=24)
        self.stock = ()
        self.stock_at = None

    def _bound(self, context, event, now):
        scope = binding_scope(context, event)
        if not scope or event.get_extra("dafeiyu_semantic_forgetting"):
            return False
        identity = (*scope,event.get_extra('dafeiyu_context_epoch',None))
        if event.get_extra('dafeiyu_world_action_scope',identity)!=identity:
            return False
        day=datetime.fromtimestamp(now,SHANGHAI).date().isoformat()
        if (self.scope and self.scope[:2]==scope and isinstance(self.scope[2],int)
                and isinstance(identity[2],int) and identity[2]<self.scope[2]):
            return False
        if self.scope != identity:
            self.evidence = verified_context.Evidence()
            self.trades = TradeMemory(self.path, sha256(repr(identity).encode()).hexdigest())
            self.rows.clear()
            self.stock,self.stock_at=(),None
        if self.scope!=identity or self.day!=day:
            self.scope,self.day=identity,day
            self.completed.clear()
            self.expenses.clear()
            self._journal()
        while self.rows and self.rows[0].observed < now - TTL:
            self.rows.popleft()
        if self.stock_at is not None and self.stock_at<now-TTL:
            self.stock,self.stock_at=(),None
        return True

    def _journal(self,entry=None,*,expense=None):
        """Save only dated native successes. Positions and uncertain attempts stay transient."""
        if self.path is None or (entry is None and expense is None and not self.path.is_file()):return
        try:
            self.path.parent.mkdir(parents=True,exist_ok=True)
            scope=sha256(repr(self.scope).encode()).hexdigest()
            with closing(_connect_db(self.path,timeout=1)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS actions(scope TEXT, day TEXT, action TEXT, item TEXT, '
                           'at REAL, occurred TEXT, command TEXT, UNIQUE(scope,day,action,item,occurred,command))')
                self.path.chmod(0o600)
                db.execute('BEGIN IMMEDIATE')
                db.execute('CREATE TABLE IF NOT EXISTS journal_clock(id INTEGER PRIMARY KEY, day TEXT, epoch INTEGER)')
                db.execute('CREATE TABLE IF NOT EXISTS expenses(scope TEXT NOT NULL, occurred TEXT NOT NULL, '
                           'place TEXT, command TEXT, amount INTEGER, note TEXT, fingerprint TEXT NOT NULL, '
                           'PRIMARY KEY(scope,occurred,command,fingerprint))')
                epoch=self.scope[2] if isinstance(self.scope[2],int) else -1
                clock=db.execute('SELECT day,epoch FROM journal_clock WHERE id=1').fetchone()
                if clock and (self.day<clock[0] or epoch<clock[1]):return
                db.execute('INSERT OR REPLACE INTO journal_clock VALUES(1,?,?)',(self.day,epoch))
                db.execute('DELETE FROM actions WHERE scope!=? OR day!=?',(scope,self.day))
                if expense is not None:
                    if expense.command:
                        db.execute("DELETE FROM expenses WHERE scope=? AND occurred=? AND place=? AND amount=? AND command=''",
                                   (scope,expense.when,expense.place,expense.amount))
                    elif db.execute("SELECT 1 FROM expenses WHERE scope=? AND occurred=? AND place=? AND amount=? AND command!='' LIMIT 1",
                                    (scope,expense.when,expense.place,expense.amount)).fetchone():
                        return
                    db.execute('INSERT OR IGNORE INTO expenses VALUES(?,?,?,?,?,?,?)',
                               (scope,expense.when,expense.place,expense.command,expense.amount,expense.note,expense.fingerprint))
                elif entry is None:
                    db.execute('DELETE FROM expenses WHERE scope!=?',(scope,))
                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='vehicle_trades'").fetchone():
                        db.execute('DELETE FROM vehicle_trades WHERE scope!=?',(scope,))
                    self.expenses.extend(reversed(self._expense_query(db,self.day)))
                    rows=db.execute('SELECT action,item,at,occurred,command FROM actions ORDER BY at DESC LIMIT 24').fetchall()
                    self.completed.extend(Receipt(a,i,'confirmed',t,w,c) for a,i,t,w,c in reversed(rows))
                else:
                    db.execute('INSERT OR IGNORE INTO actions VALUES(?,?,?,?,?,?,?)',
                               (scope,self.day,entry.action,entry.item,entry.observed,entry.when,entry.command))
                    db.execute('DELETE FROM actions WHERE rowid NOT IN (SELECT rowid FROM actions ORDER BY at DESC LIMIT 24)')
        except (OSError,sqlite3.Error) as exc:
            logger.warning('[world-food] Day receipt storage unavailable (%s)',type(exc).__name__)

    def _expense_query(self, db, day):
        scope=sha256(repr(self.scope).encode()).hexdigest()
        rows=db.execute('SELECT occurred,place,command,amount,note,fingerprint FROM expenses '
                        'WHERE scope=? AND occurred>=? AND occurred<? ORDER BY occurred DESC,rowid DESC LIMIT 24',
                        (scope,day+'T00:00',day+'T24:00'))
        return [world_expenses.Expense(*r) for r in rows]

    def expense_day(self, context, event, day, now):
        if not self._bound(context,event,now):
            return []
        day=day or self.day
        if day==self.day:
            return [self._expense_fact(e) for e in reversed(self.expenses)]
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',day) or self.path is None or not self.path.is_file():
            return []
        with closing(_connect_db(self.path,timeout=1)) as db:
            return [self._expense_fact(e) for e in self._expense_query(db,day)]

    def _expense_fact(self, entry):
        identity=sha256(repr((self.scope,entry)).encode()).hexdigest()[:16]
        return dict(id='world_action:'+identity,action='已支付',status='confirmed',**entry.data())

    def _remember_expense(self, entry):
        if entry in self.expenses:
            return
        key=(entry.when,entry.place,entry.amount)
        same=[e for e in self.expenses if (e.when,e.place,e.amount)==key]
        if not entry.command and any(e.command for e in same):
            return
        for e in same:
            if entry.command and not e.command:
                self.expenses.remove(e)
        self._journal(expense=entry)
        if entry.when[:10]==self.day:
            entries=sorted([*self.expenses,entry],key=lambda e:e.when)
            self.expenses=deque(entries[-self.expenses.maxlen:],maxlen=self.expenses.maxlen)

    def wake_completions(self,context,event,now):
        if not event.get_extra('fishworld_wake_id') or not self._bound(context,event,now):
            return []
        return [dict(时间=r.when,操作=r.command,实际结果=LABELS[r.action]+r.item)
                for r in list(self.completed)[-6:]]

    def meal_signals(self, context, event, signals, now):
        if not self._bound(context, event, now):
            return
        for row in signals:
            if not isinstance(row, dict) or row.get("kind") != "done" or type(row.get("t")) is not int:
                continue
            if not (now - TTL) * 1000 <= row["t"] <= now * 1000 or not isinstance(row.get("text"), str):
                continue
            result = meal_receipts.outcome(row["text"].strip()) or drink_receipts.outcome(row["text"].strip())
            if result:
                at = row["t"] / 1000
                when = datetime.fromtimestamp(at, SHANGHAI).isoformat(timespec="seconds")[:19]
                if when[:10] == self.day:
                    self._add(*result, "confirmed", at, when)

    def last_takeaway(self,context,event,now,command=None,place=None):
        """A payment identifies the dish and purchase time, never its present location."""
        if not self._bound(context,event,now):return None
        def unpack(entry):
            packed=world_expenses.PACKED_NOTE.fullmatch(entry.note)
            if packed and entry.command.startswith("take-") and (not command or entry.command==command) and (not place or entry.place==place):
                return dict(action=entry.command,meal=packed["meal"],dish=packed["dish"] or "",
                            amount=entry.amount,when=entry.when,place=entry.place)
        for entry in reversed(self.expenses):
            if found:=unpack(entry):return found
        if command and self.path and self.path.is_file():
            scope=sha256(repr(self.scope).encode()).hexdigest()
            with closing(_connect_db(self.path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
                row=db.execute("SELECT occurred,place,command,amount,note,fingerprint FROM expenses "
                               "WHERE scope=? AND command=? ORDER BY occurred DESC,rowid DESC LIMIT 1",(scope,command)).fetchone()
            if row:return unpack(world_expenses.Expense(*row))
        return None

    def takeaway_payment(self,context,event,command,raw,occurred,now):
        if self._bound(context,event,now):
            for entry in world_expenses.read("world_do",{"id":command},raw,occurred):
                self._remember_expense(entry)

    def counter_reply(self, context, event, place, now, answer=None):
        if not place or not self._bound(context, event, now):
            return None
        if answer:
            when = datetime.fromtimestamp(now, SHANGHAI).isoformat(timespec="microseconds")
            self._add("shop_answer", answer, "confirmed", now, when, place)
        return next((r.item for r in reversed(self.completed) if r.action == "shop_answer" and r.command == place
                     and 0 <= now - r.observed < TTL), None)

    def worn_accessories(self, context, event, now, field=None, observed=0):
        if not self._bound(context, event, now):
            return ()
        current = accessories.visible(field) if 0 <= now-observed < 90 else None
        since = observed if current is not None else now-TTL
        worn = dict(current or {})
        for row in self.completed:
            if row.action not in ('accessory_on','accessory_off') or not since <= row.observed <= now:
                continue
            slot = accessories.SLOTS.search(row.item)[0]
            if row.action == 'accessory_on':
                worn[slot] = row.item
            else:
                worn.pop(slot, None)
        return tuple(sorted(worn.values()))

    def last_inventory_action(self,context,event,command,now):
        if not event.get_extra('fishworld_wake_id') or not self._bound(context,event,now):
            return None
        return next((r for r in reversed(self.completed) if r.command==command),None)

    def sleep_start(self, context, event, now):
        if self._bound(context, event, now):
            row = next((r for r in reversed(self.completed) if r.action == "sleep"), None)
            if row:
                return datetime.fromisoformat(row.when).replace(tzinfo=SHANGHAI)
        return None

    def _add(self, action, item, status, now, when, command=''):
        entry = Receipt(action,item,status,now,when,command)
        if self.rows and self.rows[-1] == entry:
            return self.rows[-1]
        self.rows.append(entry)
        if status=='confirmed' and when[:10]==self.day and (action in meal_receipts.LABELS or action in drink_receipts.LABELS or
                command and action in ('store','remove','discard','sleep','accessory_on','accessory_off','shop_answer')):
            if not any((r.action,r.item,r.when)==(action,item,when)
                       and (not DISH_ID.search(command) or r.command==command) for r in self.completed):
                self.completed.append(entry)
                self._journal(entry)
        return entry

    def pending(self, context, event, tool, args, now):
        name=getattr(tool,'name',None)
        if name not in ('world_do','world_go','world_history','world_update') or getattr(tool,'mcp_server_name',None) != 'fish-world':
            return
        if not self._bound(context,event,now):
            event.set_extra('dafeiyu_world_action_scope',None)
            return
        # Keep the original binding while a native call is in flight.
        event.set_extra('dafeiyu_world_action_scope', self.scope)
        if name!='world_do':return
        command = str((args or {}).get('id') or '')[:80]
        scope,acks=event.get_extra(TURN_ACKS,(None,{}))
        if scope==self.scope:
            acks.pop(command,None)
        for prefix,action in COMMANDS:
            if command.startswith(prefix):
                item = next((r.item for r in reversed(self.rows) if r.command==command and r.item),'')
                pending=event.get_extra('dafeiyu_pending_food_commands',{})
                pending[command]=self._add(action,item,'unknown',now,'',command)
                event.set_extra('dafeiyu_pending_food_commands',pending)
                break

    def clear_pending(self,event,command):
        row=event.get_extra('dafeiyu_pending_food_commands',{}).pop(command,None)
        if row is not None and row in self.rows:
            self.rows.remove(row)

    def observe(self, context, event, tool, args, text, failed, now):
        name = getattr(tool,'name','')
        if getattr(tool,'mcp_server_name',None) != 'fish-world' or name not in ('world_do','world_go','world_history','world_now','world_update'):
            return
        if not self._bound(context,event,now):
            return
        command = str((args or {}).get('id') or '')[:80] if name=='world_do' else ''
        local = datetime.fromtimestamp(now,SHANGHAI)
        when_now=local.isoformat(timespec='minutes')[:16]
        if name == 'world_update':
            if not failed and isinstance(text, str) and (change := accessories.change((args or {}).get("outfit"), text)):
                self._add(*change, 'confirmed', now, local.isoformat(timespec='microseconds'), args["outfit"])
            return
        if not failed and (trade := vehicle_trades.receipt(command, text)):
            self.trades.finish(command, str(event.message_obj.message_id), now, trade)
        if not failed:
            for payment in world_expenses.read(name,args or {},text,now):
                self._remember_expense(payment)
            if sale := self.evidence.observe(name, args or {}, text, now):
                event.set_extra('dafeiyu_confirmed_sale', sale)
        # Only an executed move can establish a trip. Its later native snapshots can
        # advance the same turn to travelling or arrived without another world call.
        current_trip = event.get_extra('dafeiyu_journey')
        if name == 'world_go':
            if (args or {}).get('by'):
                trip = journey.Journey.from_move(args, text, now) if not failed and isinstance(text, str) else None
                event.set_extra('dafeiyu_journey', (self.scope, trip) if trip else None)
            return
        if current_trip and current_trip[0] == self.scope and not failed and isinstance(text, str) and name in ('world_now', 'world_do'):
            where = journey.location(name, text, now)
            if where:
                trip = current_trip[1].update(where, now)
                event.set_extra('dafeiyu_journey', (self.scope, trip) if trip else None)
        if failed or not text or text.lstrip().lower().startswith(('error:', '错误：','[e_')):
            already=ALREADY_STORED.fullmatch(text.strip()) if isinstance(text,str) and command.startswith('fridge-') else None
            if already:
                # A duplicate put confirms a location, not another successful put.
                self.clear_pending(event,command)
                self._add('store',already[1].strip(),'observed',now,when_now,command)
                return
            if name=='world_do':
                self.pending(context,event,tool,args,now)
            return
        day = str((args or {}).get('date') or local.date().isoformat()) if name=='world_history' else local.date().isoformat()
        if day != local.date().isoformat():
            return
        if command and (started := meal_receipts.START.match(text.partition("\n")[0])):
            self._add("meal_started", started[1], "confirmed", now, local.isoformat(timespec="seconds")[:19], command)
        if command and (drink := drink_receipts.START.match(text.partition("\n")[0])):
            self._add("drink_started", drink[1], "confirmed", now, local.isoformat(timespec="seconds")[:19], command)
        if command:
            scope,acks=event.get_extra(TURN_ACKS,(None,{}))
            if scope!=self.scope:acks={}
            # The footer is a world snapshot, not part of the operation acknowledgement.
            for line in text.partition('—— 现在')[0].splitlines():
                fact=_confirmed_line(name,line.strip())
                if fact and fact.startswith('你'):
                    acks[command]=fact
                    event.set_extra(TURN_ACKS,(self.scope,acks))
                    break
        if command == "sleep" and NATIVE_SLEEP_START.fullmatch(text.partition("\n")[0].strip()):
            footer = SLEEP_FOOTER.search(text)
            if footer:
                stamp = datetime.fromisoformat(f"{day}T{footer[1]}").replace(tzinfo=SHANGHAI)
                if timedelta(0) <= local - stamp < timedelta(minutes=3):
                    self._add("sleep", "", "confirmed", now, stamp.strftime("%Y-%m-%dT%H:%M"), command)
                    return
        for line in text[:18000].splitlines():
            line=line.strip()
            if name=='world_now':
                inventory=_state_inventory(line)
                if inventory is not None:
                    self.stock=tuple(Receipt('store',item,'observed',now,when_now,'fridge-'+item_id)
                                     for item,item_id in inventory)
                    self.stock_at=now
            timed=re.fullmatch(r'((?:[01]\d|2[0-3]):[0-5]\d)\s+(.+)',line)
            if name!='world_do' and not timed:
                # Accept a labelled order confirmation as an explicit world_now field.
                if name!='world_now' or not line.startswith(('已下单：','订单已确认：','订单已提交：','订单已取消：')):
                    continue
            detail=timed[2] if timed else line
            detail=re.sub(r'^(?:(?:好的|成功)[，,]\s*|完成[：:]\s*)','',detail)
            when=(day+'T'+timed[1]) if timed else local.isoformat(timespec='minutes')[:16]
            if re.search(r'未成功|失败|未执行|没有执行|未完成|不能|无法|请先|如果|可用操作', detail):
                continue
            for action,pattern in OUTCOMES:
                match=pattern.match(detail)
                if match:
                    item=(match.groupdict().get('item') or match.groupdict().get('from_fridge') or '').strip()
                    if item:
                        if ((action == 'store' and command.startswith('fridge-')) or
                                (action == 'discard' and command.startswith('throw-'))):
                            self.clear_pending(event, command)
                        self._add(action,item,'confirmed',now,when,command)
                    break
            else:
                fact=_confirmed_line(name,line)
                if fact:self._add('operation',fact,'confirmed',now,when,command)

    def facts(self, context, event, now):
        if not self._bound(context,event,now):
            return []
        facts=self.trade_facts()
        human=getattr(event,'message_str','') or ''
        rows=list(self.rows)
        if FOOD_RECALL.search(human):
            # Old actions answer what happened earlier today, not where food is now.
            rows=list(dict.fromkeys([*list(self.completed)[-4:],*rows[-2:]]))
        elif asks_fridge_status(human):
            rows=sorted([*self.stock,*rows],key=lambda r:r.observed)
        for r in rows[-6:]:
            identity=sha256(repr((self.scope,r)).encode()).hexdigest()[:16]
            facts.append(dict(id='world_action:'+identity,action=LABELS[r.action],item=r.item,status=r.status,at=r.when))
        facts.extend(self._expense_fact(e) for e in list(self.expenses)[-3:])
        for day in event.get_extra('dafeiyu_expense_days',()):
            facts.extend(self.expense_day(context,event,day,now))
        return list({row['id']:row for row in facts}.values())

    def trade_facts(self):
        return self.trades.facts(lambda t: datetime.fromtimestamp(t, SHANGHAI).isoformat(timespec="minutes"))

    def current_acks(self,context,event,now):
        scope,acks=event.get_extra(TURN_ACKS,(None,{}))
        return tuple(acks.values()) if self._bound(context,event,now) and scope==self.scope else ()

    def repair_spans(self,context,event,text,spans,human,now,claims,sources):
        if not spans:return text
        scope,acks=event.get_extra(TURN_ACKS,(None,{}))
        if not self._bound(context,event,now) or scope!=self.scope:acks={}
        # Keep the model's other clauses intact. A failed claim about one action
        # must not turn an entire multi-action reply into an uncertainty notice.
        omitted='\0'
        used=set()
        for span in sorted(set(spans),key=len,reverse=True):
            words=span.rstrip('。！？!?，,；;')
            if not words or words not in text:continue
            cited=set()
            for claim in claims:
                if claim['span'].strip()!=span:continue
                for key in claim['evidence_ids']:
                    row=sources.get(key,{}).get('data',{})
                    if row.get('tool')=='world_do':
                        for line in str(row.get('result') or '').partition('—— 现在')[0].splitlines():
                            cited.add(_confirmed_line('world_do',line.strip()))
            replacement=_spoken_ack(acks,words,human,cited)
            def substitute(match):
                if not replacement or replacement in used:return omitted
                used.add(replacement)
                return replacement
            text=re.sub(re.escape(words),substitute,text)
        if omitted in text:
            text=''.join(m[0] for m in CLAUSE.finditer(text) if omitted not in m[0])
        return text.strip('，,；; \n') if text.strip('，,；;。！？!? \n') else finding("行动结果","证据不足",mode="未核实")

    def _current_dishes(self, now):
        stock = [*self.stock, *(r for r in self.rows if r.observed >= max(now - TTL, self.stock_at or 0))]
        return _dish_inventory(stock, current=True)

    def _supports(self, action, item, clause, now, *, past=False):
        if action == 'discard' and re.search(r'、|以及|还有|和', item):
            items = [s.strip() for s in re.split(r'、|以及|还有|和', item) if s.strip()]
            if len(items) > 1:
                return all(self._supports(action, s, clause, now, past=past) for s in items)
        # A later query can return events older than a cancellation or removal.
        # Compare occurrence time, not the order in which pages were read.
        current_state = action == 'stored'
        action = 'store' if current_state else action
        relevant = {'store': {'store','discard','remove'}, 'order': {'order','cancel'}, 'discard': {'discard'}}[action]
        fresh=bool(re.search(r'刚刚|刚才|我刚|刚把|刚点|刚放|又放|又点|重新|再次',clause))
        repeated=bool(re.search(r'又放|又点|重新|再次',clause))
        if action == 'store':
            name, quantity = _dish_item(item)
            if current_state:
                inventory = self._current_dishes(now)
            else:
                stock = [r for r in self.completed if not fresh or 0 <= now-r.observed <= 120]
                inventory = _dish_inventory(stock, current=False)
            known = set(inventory.values())
            if current_state:
                known.update(r.item for r in self.rows if r.action == 'store' and DISH_ID.search(r.command))
            name = _dish_name(name, known)
            portions = sum(label == name for label in inventory.values())
            if current_state and name in known and not portions:
                return False
            if portions and (not repeated or portions >= 2):
                if quantity is not None:
                    return portions == quantity
                if current_state:
                    return True
        if past and not current_state and not fresh and not repeated and any(
                r.action==action and _matches(action,item,r.item) for r in self.completed):
            return True
        confirmations=set()
        rows=self.rows
        if action == 'discard':
            rows = [*(r for r in self.completed if r.action == 'discard' and r not in self.rows), *rows]
        if current_state and self.stock_at is not None:
            rows=[*self.stock,*(r for r in self.rows if r.observed>=self.stock_at)]
        known_commands={r.command for r in rows if r.command and _matches(action,item,r.item)}
        best = None
        for seq, row in enumerate(rows):
            if row.action not in relevant or not (_matches(action,item,row.item) or
                    (not row.item and row.action==action and row.status=='unknown'
                     and (not known_commands or row.command in known_commands))):
                continue
            if not current_state and row.status == 'observed':
                continue
            stamp = row.observed
            if row.when:
                minute = datetime.fromisoformat(row.when).replace(tzinfo=SHANGHAI).timestamp()
                # History records are minute-precision; direct responses are ordered to the second.
                stamp = minute if not row.command else row.observed
            if current_state and (stamp<now-TTL or self.stock_at is not None and stamp<self.stock_at):
                continue
            if row.action==action and row.status=='confirmed':
                confirmations.add(row.when)
            if best is None or (stamp,seq)>best[:2]:
                best = (stamp,seq,row)
        return bool(best and best[2].action==action and best[2].status in ('confirmed','observed')
                    and (not fresh or 0<=now-best[0]<=120)
                    and (not repeated or len(confirmations)>=2))

    def wording(self, context, event, text, human, now):
        if not self._bound(context,event,now) or not isinstance(text,str):
            return text
        if CREATIVE.search(human):
            return text
        direct = not event.get_extra("fishworld_wake_id")
        text = verified_context.revise(text, self.evidence.packet(self.expenses, now), now,
                                       owner_words=(human,) if direct else (), direct=direct)
        trip = event.get_extra('dafeiyu_journey')
        if trip and trip[0] == self.scope:
            text = trip[1].wording(text, now)
        if any(word in text for word in ("自行车","旧车","单车")):
            text = self.trades.wording(text)
        if "吃" in text:
            text = meal_receipts.wording(text, (r for r in self.completed
                if r.action in meal_receipts.LABELS and 0 <= now - r.observed <= TTL))
        text=drink_receipts.wording(text,human or "",self.expenses,self.completed,now)
        ack_scope, acks = event.get_extra(TURN_ACKS, (None, {}))
        discarded = []
        if ack_scope == self.scope and FOOD_ASK['discard'].search(human) and not META_NOTICE.search(human):
            for command, ack in acks.items():
                if command.startswith('throw-') and (match := DISCARD_RECEIPT.match(ack)):
                    item = FRESHNESS.sub('', match['item'].strip()).strip()
                    if item and self._supports('discard', item, '刚扔了', now):
                        discarded.append(item)
        discard_summary = finding("丢弃",_join_items(discarded)+" 已扔掉",*discarded,mode="已确认") if discarded and not QUOTED.search(text) else ""
        if discard_summary:
            # Name only the confirmed part of a mixed batch, never imply all
            # intended items were removed when one of the calls failed.
            text = re.sub(r'(?m)(^|(?<=[，,。！？!\n]))(?:扔了没[，,]\s*我还说不准|我还没确认这份吃的有没有扔掉|'
                          r'(?:我|已经|都|全|刚才)*(?:扔掉|丢掉|扔|丢)了)(?=[。！!\n]|$)', lambda m: discard_summary, text)
        portions = _turn_portions(acks) if ack_scope == self.scope and FOOD_ASK['store'].search(human) else {}
        if portions and not QUOTED.search(text):
            # Only current-turn successes can answer a pronoun such as “把剩下的收好”.
            # The native sleep receipt can follow them in the very same turn.
            summary = _join_items([_portion_label(name, n) for name, n in portions.items()])
            text = re.sub(r'(^|(?<=[。！？!\n]))(?:现在放在哪儿[，,]\s*我还说不准|我还没确认这份吃的有没有放进冰箱)(?=[。！？!\n]|$)',
                          lambda m: finding("冰箱存入",summary,summary,mode="已确认"), text)
        masked=QUOTED.sub(lambda m:' ' * len(m[0]),text)
        edits=[]
        unresolved=set()
        answered=set()
        last_resort=''
        inquiry=QUOTED.sub('',human)
        recall=bool(FOOD_RECALL.search(inquiry))
        conditional=False
        for part in CLAUSE.finditer(masked):
            clause=text[part.start():part.end()]
            conditional = conditional or bool(re.search(r'如果|假如|假设|举个例子|比方说',part[0]))
            notice=OLD_NOTICE.get(part[0].strip('，,。！？!?；; \n')) if not conditional and not META_NOTICE.search(human) else None
            claim=None if conditional else _claim(clause,human)
            if re.search(r'[。！？!?；;\n]',part[0]):
                conditional=False
            past=recall or bool(PAST.search(clause))
            if claim and claim[0] == 'store' and portions and not past:
                dish, quantity = _dish_item(claim[1])
                implicit = not dish and len(portions) == 1
                dish = _dish_name(dish, portions)
                if implicit:
                    dish = next(iter(portions))
                pending = event.get_extra('dafeiyu_pending_food_commands', {})
                unconfirmed_batch = ('都' in clause or '全' in clause) and any(key.startswith('fridge-dish-') for key in pending)
                if dish in portions and (quantity is not None or implicit or unconfirmed_batch):
                    portion=_portion_label(dish,portions[dish])
                    replacement=clause if quantity==portions[dish] else finding("冰箱存入",portion,portion,mode="已确认")
                    edits.append((clause, replacement))
                    continue
            if not notice and (claim is None or self._supports(*claim,clause,now,past=past)):
                edits.append((clause,clause))
                continue
            action,item=claim if claim else (notice,'')
            kind='store' if action=='stored' else action
            direct=bool(FOOD_ASK[kind].search(inquiry))
            if kind == 'discard' and discard_summary and not past and direct:
                edits.append((clause, discard_summary + '。' if kind not in answered else None))
                answered.add(kind)
                continue
            if kind=='store':
                dish, quantity = _dish_item(item)
                if action == 'stored' and quantity is not None:
                    current = self._current_dishes(now)
                    dish = _dish_name(dish, current.values())
                    count = sum(name == dish for name in current.values())
                    if count:
                        label=_portion_label(dish,count)
                        edits.append((clause,finding("冰箱现存",label,label,mode="已确认")))
                        continue
                items=[s.strip() for s in re.split(r'、|以及|还有|和',item) if s.strip()]
                if len(items)>1:
                    confirmed=[s for s in items if self._supports(action,s,clause,now,past=past)]
                    if len(confirmed)==len(items):
                        edits.append((clause,clause))
                        continue
                    if confirmed:
                        summary=finding("冰箱现存" if action=="stored" else "冰箱存入",_join_items(confirmed),*confirmed,mode="已确认")
                        outstanding=[s for s in items if s not in confirmed and s in human]
                        if outstanding:summary+=finding("冷藏待核实",_join_items(outstanding),*outstanding,mode="未核实")
                        edits.append((clause,summary));unresolved.add(kind)
                        continue
                if notice and direct:
                    names={PORTION.sub('',r.item) for r in (*self.stock,*self.rows) if r.action=='store' and r.item}
                    matching=[n for n in names if n in inquiry and self._supports('stored',n,'',now)]
                    if len(matching)==1:item=matching[0]
                if item and self._supports('stored',item,'',now):
                    edits.append((clause,finding("冰箱现存",item,item,mode="已确认")))
                    continue
            # A side remark about an unproved action needn't interrupt the answer
            # to a different question. When it is the question, address it plainly.
            unresolved.add(kind)
            name=item if item and item in inquiry else ''
            actions={"store":"存放位置","order":"点餐结果","discard":"丢弃情况"}
            last_resort=finding(actions[kind],(name+" " if name else "")+"无可靠回执",name,mode="未核实")
            identity=(kind,name)
            if direct and identity not in answered:
                edits.append((clause,last_resort));answered.add(identity)
            else:edits.append((clause,None))
        if all(old==new for old,new in edits):return text
        if 'store' in unresolved:
            edits=[(old,None if NO_MORE.fullmatch(old.strip('，,。！？!?；; \n')) else new) for old,new in edits]
        spoken=_join_clauses(edits)
        if spoken:return spoken
        if recall and self.completed:
            stored=list(dict.fromkeys(PORTION.sub('',r.item) for r in self.completed if r.action=='store'))
            if stored:return finding("今天存入冰箱",_join_items(stored[-4:]),*stored[-4:],mode="已确认")
        return last_resort if answered else finding("操作结果","无可靠依据",mode="未核实")
