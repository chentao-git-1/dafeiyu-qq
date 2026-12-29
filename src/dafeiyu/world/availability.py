"""Scoped facts from native city views and replies. No chat text or guessed quantities."""
import re
from dataclasses import dataclass, field
from datetime import datetime
from .observation import SHANGHAI
from .action_checks import day

_CAP = re.compile(r'^(冰箱|储物柜)（([^）\n]+)）[：:]')
_SLOTS = re.compile(r'(\d+)\s*格放了\s*(\d+)\s*格')
_STOCK = re.compile(r'放了\s*(\d+)\s*格，最多\s*(\d+)\s*格')
_RECIPE = re.compile(r'^· [^#\n]{1,35} (cook-[a-z0-9-]+) (?:——|—) .{0,240}?[｜|]够做\s*(\d+)\s*份')
_WAIT = re.compile(r'^\[E_RATE\].{0,80}?(\d{1,4})\s*秒后再(?:调|试)')
_SAY_FULL = re.compile(r'^\[E_QUOTA\].{0,8}今天发消息的次数用完了.{0,45}明天')
SAY_NOTICE='城市提示今天的远程消息次数已经用完，跨日再看。可以继续自己的事、查看新消息或见面聊。'
_CONTAINER = {'fridge':'冰箱','leave':'储物柜','carry':'随身小物'}
_MUTATES = ('fridge-', 'leave-', 'carry-', 'throw-', 'cook-', 'eat-', 'sell-', 'take-', 'give-', 'buy-', 'pick-')


def _capacity(text):
    """Only native, unquoted menu headers are authoritative."""
    for line in text.splitlines():
        if m:=_CAP.match(line):
            if stock:=_STOCK.search(m[2]):
                yield m[1],max(0,int(stock[2])-int(stock[1]))
            elif stock:=_SLOTS.search(m[2]):
                yield m[1],max(0,int(stock[1])-int(stock[2]))
        if m:=re.match(r'^身上带着：小东西\s*(\d+)\s*样[（(，/ ]+(?:最多\s*)?(\d+)\s*样',line):
            yield '随身小物',max(0,int(m[2])-int(m[1]))


def evidence(mem):
    if getattr(mem,"availability",None) is None:
        mem.availability=Evidence()
    return mem.availability


@dataclass
class Evidence:
    available: dict = field(default_factory=dict)
    sizes: dict = field(default_factory=dict)
    recipes: dict = field(default_factory=dict)
    denied: dict = field(default_factory=dict)
    retry_at: float = 0.
    say_day: str = ''
    gifts: dict = field(default_factory=dict)
    refused: dict = field(default_factory=dict)
    quota_peers: dict = field(default_factory=dict)

    def overview(self, raw, now):
        for name,free in _capacity(raw):
            prior=self.available.get(name)
            self.available[name]=(free,now)
            if prior and free!=prior[0]:
                for key in tuple(self.denied):
                    if key[0]==name:self.denied.pop(key)
        for line in raw.splitlines():
            if m:=_RECIPE.match(line):
                self.recipes[m[1]]=(int(m[2]),now)
                self.refused.pop(m[1],None)
            if line.startswith(('你的东西：','你的食材（','能吃的：')):
                for action in tuple(self.refused):
                    if action.startswith('fridge-') and re.search(r'\b'+re.escape(action[7:])+r'\b',line):
                        self.refused.pop(action,None)
            if m:=re.match(r'^[^#\s>]{1,24}#(\d+)（(?:消息|留言|当面)[，,]',line):
                self.gifts.pop(m[1],None)

    def observe(self, tool, args, raw, now):
        """A rejected operation never consumes space or changes stock."""
        if not raw or not isinstance(raw,str):return
        head=raw.partition('\n')[0].strip()
        if m:=_WAIT.match(head):
            self.retry_at=max(self.retry_at,now+int(m[1]))
            return
        if tool=='world_say':
            if _SAY_FULL.search(head):
                self.say_day=day(now)
                if p:=re.search(r'#(\d+)$',str(args.get('fish',''))):
                    self.quota_peers[p[1]]=now
            if args.get('give') and (p:=re.search(r'#(\d+)$',str(args.get('fish','')))):
                if head.startswith('[E_RULE]') and '等' in head and '回话' in head:
                    self.gifts[p[1]]=now
                elif not head.startswith('['):
                    self.gifts.pop(p[1],None)
            if not head.startswith('[') and (args.get('give') or args.get('answer')):
                self.stock_changed()
            return
        if tool=='world_go' and not head.startswith('['):
            self.quota_peers.clear()
            self.refused.clear()
        if tool!='world_do':return
        action=str(args.get('id') or '')
        op,_,code=action.partition('-')
        target=_CONTAINER.get(op)
        if head.startswith('[E_UNKNOWN]') and op=='fridge' and '你没有「'+code+'」' in head:
            self.refused[action]=(1,now,'刚才没找到这件食材，尚未冷藏。可核对最新清单中的食材编号。')
        if head.startswith('[E_RULE]'):
            if target and ('放满了' in head or '放不下' in head or '拿不下了' in head):
                free=None
                if m:=_SLOTS.search(head):free=max(0,int(m[1])-int(m[2]))
                elif m:=re.search(r'最多\s*(\d+)\s*格，放了\s*(\d+)\s*格',head):
                    free=max(0,int(m[1])-int(m[2]))
                elif '放满了' in head:free=0
                if op=='carry' and '小东西' in head:free=0
                if free is not None:self.available[target]=(free,now)
                if code and (m:=re.search(r'要\s*(\d+)\s*格',head)) and args.get('count',1)==1 and re.search(r'[，,]\s*1\s*[\u4e00-\u9fff]',head):
                    self.sizes[target,code]=int(m[1])
                if code:self.denied[target,code]=(args.get('count'),now)
            if op=='cook' and (m:=re.match(r'^\[E_RULE\]\s*做\s*(\d+)\s*份.{1,30}还差：',head)):
                self.recipes.pop(action,None)
                self.refused[action]=(int(m[1]),now,'刚才食材不足，没有开锅。可查看新菜谱、调整份数或补买。')
            if op=='eat' and '放在家里，回家才能吃' in head:
                self.refused[action]=(1,now,'这份食物还在家中。可以选身上带着的，或回家后再取。')
        elif not head.startswith('[') and (action.startswith(_MUTATES) or
                re.search(r'买了|收到了|拿了|放进了|取出|吃了|做了|买下|用掉',head)):
            self.stock_changed()

    def stock_changed(self):
        self.available.clear()
        self.denied.clear()
        self.recipes.clear()
        self.refused.clear()

    def rate(self,now):
        if self.retry_at>now:
            stamp=datetime.fromtimestamp(self.retry_at,SHANGHAI).strftime('%H:%M:%S')
            return f'城市刚返回调用过快，按平台回执等到 {stamp} 再核实。本步尚未提交，仍可先聊天或作别的安排。'
        return ''

    def stock_note(self, action, amount, now, home=None):
        if not isinstance(action,str):return ''
        if prior:=self.refused.get(action):
            if 0<=now-prior[1]<=90 and type(amount) in (type(None),int) and (amount or 1)>=prior[0]:
                return prior[2]
        if action.startswith('cook-'):
            entry=self.recipes.get(action)
            if entry and 0<=now-entry[1]<=90 and type(amount) in (type(None),int) and (amount or 1)>entry[0]:
                return f'现场菜谱只够做 {entry[0]} 份，这次没有开锅。可以自己改份数、补食材或换菜。'
            return ''
        op,_,code=action.partition('-')
        target=_CONTAINER.get(op)
        if not target or not code:return ''
        entry=self.available.get(target)
        if not entry or not 0<=now-entry[1]<=90:return ''
        free=entry[0]
        previous=self.denied.get((target,code))
        rejected=previous and (previous[0] or 1)==(amount or 1) and 0<=now-previous[1]<=90
        if op=='carry':
            if not rejected:return ''
        else:
            stored=(home.cold if op=='fridge' else home.cabinet) if home else None
            if code in (stored or {}) and not rejected:return ''
        need=self.sizes.get((target,code))
        if not need and home:
            item=home.owned.get(code) or home.ingredients.get(code)
            if item and (m:=re.search(r'（(\d+)\s*格）',item.notes)):need=int(m[1])
        if not rejected and free>0 and (not need or need<=free):return ''
        hint=f'，这一件需要 {need} 格' if need and op!='carry' else ''
        if op=='carry':return '上次带这件东西时随身小物已满，库存未变。本次未拿，可以重新查看或自己整理。'
        return f'{target}当前还剩 {free} 格{hint}，这次没放入。可以重新核实、先使用或整理已有物品，不要为腾位置直接丢掉新鲜食物。'

    def say_note(self, args, number, nearby, now):
        if (args.get('give') and number in self.gifts and 0<=now-self.gifts[number]<=90):
            return '上次递出的物品仍在等这位鱼友回话。本次没再递，普通交流可以继续。'
        remote=nearby is False or nearby is None and 0<=now-self.quota_peers.get(number,0)<=90
        if (self.say_day==day(now) and remote and number and
                not any(args.get(k)for k in ('answer','invite','end','give','treat','with'))):
            return SAY_NOTICE
        return ''

    def group_note(self,raw,args,now):
        from .companion_scene import parse_scene
        others=args.get('with')
        if not others or not raw:return ''
        scene=parse_scene(raw,now)
        if not scene:return ''
        peers=[args.get('fish')]+(others if isinstance(others,list) else [others])
        ids={m[1] for key in peers if isinstance(key,str) and (m:=re.fullmatch(r'[^#\s]*#(\d+)',key))}
        for label,state in scene['nearby'].items():
            if label.partition('#')[2] in ids and re.fullmatch(r'在发呆|在睡觉|睡着了',state):
                return '当前名单里有鱼友正在发呆或睡觉，这次多人聊天还没发。可单独聊、另选伙伴或等对方醒来。'
        return ''

    def hints(self, now):
        facts={k:q for k,(q,t) in self.available.items() if 0<=now-t<=90}
        return {k:v for k,v in (('可用格数或随身种类余量',facts),('城市通知',self.rate(now)),
            ('鱼世界远程私信',SAY_NOTICE if self.say_day==day(now) else '')) if v}
