"""Read the fish's own home menus. Only explicit storage verbs can produce moves."""
from dataclasses import dataclass, field
import re


_CODE = r"[a-z][a-z0-9-]{0,55}"
_ITEM = re.compile(r"([^、\s：]{1,42}) ("+_CODE+r") (\d{1,4})\s*([^\s\d、（）]{1,4})((?:（[^（）]*）)*)")
_DISH = re.compile(r"([^、\s：]{1,42}) (dish-\d{1,16}(?:、dish-\d{1,16})*)((?:（[^（）]*）)*)")
_PLATE = re.compile(r"· (.{1,42}?) (eat-dish-\d{1,16}(?:、eat-dish-\d{1,16})*) —— (.+)")
_EDIBLE = re.compile(r"· (.{1,42}?) eat-("+_CODE+r") —— 有\s*(\d{1,4})\s*([^\d\s，、（）]{1,4})(.*)")
_BAD = re.compile(r"不新鲜|已坏|坏了|坏掉|已腐|腐烂|腐坏|变质|过期|发霉|馊了|不能吃|不可食用|只能扔")
_URGENT = re.compile(r"(?:快要?|即将|马上要|快要到)(?:不新鲜|坏|过期|到期|变质|放坏|馊)|放不了多久")
_SPOILED = re.compile(r"(?:已(?:经)?)?(?:不新鲜|变质|过期|坏掉|坏|腐烂|腐坏|发霉|馊)了?")
_PART = re.compile(r"(?:其中)?(?:有)?\s*(\d{1,4}|[一二两三四五六七八九十])\s*([^\s\d，。]{1,2}?)\s*"
                   r"(?:已(?:经)?)?(?:不新鲜|变质|过期|坏掉|坏|腐烂|腐坏|发霉|馊)了?")
_NUMBER = {"一":1,"二":2,"两":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9,"十":10}
_FOOD_NAME = re.compile(r"鲜奶|牛奶|酸奶|奶酪|黄油|奶油|豆腐|豆浆|"
                   r"肉|排骨|鸡翅|鸡腿|鲜鱼|鱼片|虾|蟹|海鲜|贝肉|鱿鱼|鸡蛋|鸭蛋|"
                   r"果蔬|水果|青菜|西红柿|番茄|白菜|青椒|甜椒|胡萝卜|黄瓜|生菜|菜花|香菜|"
                   r"菠菜|茄子|西兰花|蘑菇|香菇|韭菜|豆芽|葱|豌豆|草莓|葡萄|西瓜|桃子|苹果|梨|"
                   r"蛋糕|面包|寿司|便当|三明治|饺子|包子|茶叶蛋|盒饭|打包的")
# world_guide(food) treats even rice, flour and oil as perishable. The
# exceptions are whole ingredients, not substrings of sweets or cooked food.
_STABLE = frozenset(("salt","soy","soy-sauce","sugar","vinegar"))
_STABLE_NAMES = frozenset(("盐","食盐","糖","白糖","酱油","醋","食醋"))
_MONTHS = frozenset(("oil","rice","flour","dried-noodles"))
_WEEKS = frozenset(("potato","onion","egg"))
_PERISHABLE = re.compile(r"会坏|易坏|不耐放|需冷藏|要冷藏|容易变质|会变质|需保鲜")
_NO_CHILL = re.compile(r"不会坏|不会变质|不会过期|不能冷藏|不能放进冰箱|不宜冷藏|正在晾晒|晒好没收")
_HOUSE = frozenset(("manure","fertilizer","cat-sand","cat-food","cat-wand","watering-can","shovel","hoe"))
_FISHING = re.compile(r"钓|渔具|打窝|甩竿|鱼饵|鱼竿|竹竿|海边|北堤|南湾|礁石|鱼塘|码头|fishing|pier|wharf|beach|fish-|rod-|bait-|bay|coast|reef|lake|harbor|dock",re.I)
_GARDEN = re.compile(r"种植|菜地|种菜|农场|田地|菜园|浇水|施肥|肥料|种子|farm|garden|planting",re.I)
_PET = re.compile(r"喂猫|小猫|猫咪|流浪猫|逗猫|收容所|宠物|cat-|shelter|pet-",re.I)
_EXCLUDED = re.compile(r"^(?:bait-|chum-|rod-|seed-|cat-|home-|outfit-|acc-|bike-|scrap-|book-)|(?:-med|-pill|-lock)$")
_MISSING = re.compile(r"…|\.\.\.|详见|另有|等\s*\d+\s*(?:样|种)|见下页|未列全|以下省略")


@dataclass(frozen=True)
class Item:
    name: str
    code: str
    count: int
    unit: str
    notes: str = ""
    shared_label: bool = False

    def carried(self):
        if "（带在身上）" in self.notes or "（随身）" in self.notes:
            return self.count
        unit = re.escape(self.unit)
        match = re.search(r"（(?:身上带着\s*(\d+)\s*"+unit+r"|(\d+)\s*"+unit+r"带在身上)(?:，|）)",self.notes)
        if not match:
            return 0
        amount = int(match[1] or match[2])
        return amount if 0 < amount <= self.count else 0

    def stale(self):
        """Positive = explicitly stale units, 0 = no stale label, -1 = unclear batch."""
        notes=" ".join((self.name[self.name.find("（"):] if "（" in self.name else "",self.notes))
        marks=[]
        for field in re.split(r"[（），。；,;()]",notes):
            label=field.strip()
            if _SPOILED.fullmatch(label):
                marks.append(self.count)
            elif m:=_PART.fullmatch(label):
                n=int(m[1]) if m[1].isdigit() else _NUMBER[m[1]]
                if m[2]!=self.unit or not 0<n<=self.count or self.code.startswith("dish-"):
                    return -1
                marks.append(n)
            elif _BAD.search(_PERISHABLE.sub("",_URGENT.sub("",label))):
                return -1
        if not marks:return 0
        if self.shared_label or len(marks)!=1 or re.search(r"部分|有的|有些|其余|另一|还新鲜|仍新鲜|没坏|未过期|不是不新鲜",notes):
            return -1
        return marks[0]


_REMAINDER = r"用了一些，还剩\s*([1-9]\d{0,3})\s*([份只])"
_OPEN_PACKET = re.compile(r"（"+_REMAINDER+r"）(?:（\d+\s*格）)?")
_SPLIT_PACKET = re.compile(r"（"+_REMAINDER+r"）（身上带着\s*1\s*([袋盒])，"+_REMAINDER+r"）")


def _split_bait(item, stored):
    """Two open portions may together be listed as just one packet."""
    if (not item.code.startswith(("bait-","chum-")) or not stored
            or item.count!=1 or stored.count!=1 or item.name!=stored.name
            or item.unit!=stored.unit or item.carried()!=1):
        return False
    split=_SPLIT_PACKET.fullmatch(item.notes)
    shelf=_OPEN_PACKET.fullmatch(stored.notes)
    if not split or not shelf:return False
    total,unit,packet,carried,carried_unit=split.groups()
    return (packet==item.unit and unit==carried_unit==shelf[2]
            and int(total)==int(carried)+int(shelf[1]))


@dataclass(frozen=True)
class Move:
    item: Item
    target: str
    amount: int
    urgent: bool = False

    @property
    def action(self):
        return self.target+"-"+self.item.code

    def arguments(self):
        args = {"id":self.action}
        if not self.item.code.startswith("dish-"):
            args["count"] = self.amount
        return args

    def seen_in_stock(self, before, after):
        """Reconcile an unfamiliar storage receipt, never infer a disposal."""
        if self.target not in ("leave", "fridge") or before.room != after.room:
            return False
        old, new = ((before.cabinet, after.cabinet) if self.target == "leave" else
                    (before.cold, after.cold))
        code = self.item.code
        if old is None or new is None or code not in new:
            return False
        for item in (old.get(code), new[code]):
            if item and (item.unit != self.item.unit or
                         item.name.partition("（")[0] != self.item.name.partition("（")[0]):
                return False
        prior = old[code].count if code in old else 0
        if self.target=="leave" and _split_bait(self.item,old.get(code)):
            # The packet count stays at one. Verify the exact merged remainder
            # in both lists and the disappearance of the carried portion.
            owned=after.owned.get(code)
            merged=_OPEN_PACKET.fullmatch(new[code].notes)
            return bool(self.amount==1 and owned and owned.name==self.item.name==new[code].name
                        and owned.unit==self.item.unit and owned.count==new[code].count==1
                        and merged and owned.notes==self.item.notes.partition("（身上")[0]
                        and new[code].notes.startswith(owned.notes))
        if new[code].count != prior + self.amount or new[code].count > self.item.count:
            return False
        if self.target == "leave":
            owned = after.owned.get(code)
            return bool(owned and owned.unit == self.item.unit and owned.count == self.item.count
                        and owned.name == self.item.name and not owned.carried())
        return True

    def cold_priority(self):
        """FishWorld shelf life orders the queue, never proves spoilage."""
        if self.urgent:return 0
        food=self.item
        if food.code.startswith(("dish-","takeout-","takeaway-")) or re.search("打包|外带|鱼丸|盒饭|便当",food.name+food.notes):
            return 1
        if food.code in _MONTHS or food.name in ("食用油","大米","面粉","挂面"):return 5
        if food.code in _WEEKS or food.name in ("土豆","洋葱","鸡蛋"):return 4
        if food.code.startswith("fish-") or _FOOD_NAME.search(food.name):return 2
        return 3

    def confirmed(self, raw):
        first = raw.partition("\n")[0]
        if self.target=="carry":
            return bool(re.match(r"^好的[，。]\s*你带上了\s*"+str(self.amount)+r"\s*"+re.escape(self.item.unit)
                                 +r"\s*"+re.escape(self.item.name)+r"(?:（[^（）]*）)*(?:[，。！]|$)",first))
        if self.target=="throw":
            name=re.escape(self.item.name.partition("（")[0])
            quantity="" if self.item.code.startswith("dish-") else str(self.amount)+r"\s*"+re.escape(self.item.unit)+r"\s*"
            return bool(re.match(r"^好的[，。]\s*你把\s*[「“]?"+quantity+name+
                                 r"(?:（[^（）]*）)*[」”]?(?:扔掉|丢掉)了(?:[，。！]|$)",first))
        container = "冰箱" if self.target=="fridge" else "储物柜"
        prefix = "" if self.item.code.startswith("dish-") else str(self.amount)+r"\s*"+re.escape(self.item.unit)
        return bool(re.match(r"^好的[，。]\s*你把\s*"+prefix+r"\s*"+re.escape(self.item.name)+
                             r"(?:（[^（）]*）)*放进了"+container+r"(?:[，。]|$)",first))


def inventory(value):
    """Preserve the distinction between packets carried and portions remaining."""
    value = value.partition("。")[0].strip()
    if value in ("","空","空的","无","没有","还没有东西","空着","什么也没有"):
        return {}
    if _MISSING.search(value):
        return None
    rows = {}
    # The fridge lists a shared name once, followed by each plate's own ID.
    for part in re.split(r"、(?!dish-\d)",value):
        if match := _ITEM.fullmatch(part.strip()):
            item = Item(match[1],match[2],int(match[3]),match[4],match[5])
            if item.code in rows or not item.count:return None
            rows[item.code] = item
        elif match := _DISH.fullmatch(part.strip()):
            name,ids,notes=match.groups()
            # A shared fridge label proves location, not which plate spoiled.
            shared="、" in ids
            for code in ids.split("、"):
                if code in rows:return None
                rows[code]=Item(name,code,1,"盘",notes,shared_label=shared)
        else:
            return None
    return rows


def _single(lines, start):
    rows = [line for line in lines if line.startswith(start)]
    return rows[0] if len(rows)==1 else ""


def _container(lines, title, verb):
    line = _single(lines,title+"（")
    header,sep,stock = line.partition("）：")
    if not sep or "world_do 填 "+verb+" 加" not in stock:
        return None,None
    if match := re.search(r"放了\s*(\d+)\s*格，最多\s*(\d+)\s*格",header):
        free = int(match[2])-int(match[1])
    elif match := re.search(r"(\d+)\s*格放了\s*(\d+)\s*格",header):
        free = int(match[1])-int(match[2])
    else:
        return None,None
    records = inventory(stock)
    return (records,max(0,free)) if records is not None else (None,None)


def _plates(lines):
    rows = {}
    food = False
    for line in lines:
        if line.startswith("能吃的（world_do"):
            food = True
        elif not line.startswith("· "):
            food = False
        elif food and (match := _PLATE.fullmatch(line)):
            name,ids,info = match.groups()
            if _MISSING.search(info):
                continue
            for code in ids.split("、"):
                key=code.removeprefix("eat-")
                if key in rows:return {}
                labels=name[len(name.partition("（")[0]):]
                rows[key]=Item(name.partition("（")[0],key,1,"盘",labels+" "+info)
    return rows


def _edibles(lines,stock):
    """An eat verb alone is not a disposal ID. Match it to real owned stock."""
    food=False
    rows={}
    for line in lines:
        if line.startswith("能吃的（world_do"):
            food=True
        elif not line.startswith("· "):
            food=False
        elif food and (m:=_EDIBLE.fullmatch(line)):
            name,code,qty,unit,detail=m.groups()
            item=stock.get(code)
            if (not item or _EXCLUDED.search(code) or _MISSING.search(detail)
                    or name.partition("（")[0]!=item.name.partition("（")[0]
                    or (int(qty),unit)!=(item.count,item.unit)):
                continue
            if code in rows:return {}
            rows[code]=Item(item.name,code,item.count,unit,name[len(name.partition("（")[0]):]+detail)
    return rows


def unavailable_meals(raw):
    """Do not recommend a stale plate just because the world still lists an eat verb."""
    lines=raw.splitlines()
    place=_single(lines,"你在：").removeprefix("你在：")
    home=Home.read(raw,place) if place.startswith("家") else None
    foods=home.foods() if home else _plates(lines)
    return {"eat-"+code for code,item in foods.items() if (home.stale_count(item) if home else item.stale())!=0}


def _gear(code):
    return code.startswith(("rod-","bait-","chum-")) or code=="fish-stool"


def keep(item, plan, carried):
    """A named choice, a recent retrieval or a plan needing the gear wins."""
    code=item.code
    if code in carried or item.name in plan or re.search(r"(?<![a-z0-9-])"+re.escape(code)+r"(?![a-z0-9-])",plan):
        return True
    if code.startswith("chum-") and "窝料" in plan:return True
    if _gear(code):return bool(_FISHING.search(plan) or any(_gear(c) for c in carried))
    if code.startswith("cat-"):return bool(_PET.search(plan) or item.name.removeprefix("旺福") in plan)
    if code.startswith("seed-") or code in _HOUSE:return bool(_GARDEN.search(plan))
    if code.startswith("scrap-"):return bool(re.search("卖|回收|废品|recycl|scrap",plan))
    return False


@dataclass
class Home:
    room: str
    rooms: set
    owned: dict
    ingredients: dict
    plates: dict
    cold: dict | None
    cabinet: dict | None
    fridge_free: int | None
    cabinet_free: int | None
    throw_menu: str = ""
    edibles: dict = field(default_factory=dict)
    outside_first: bool = False
    cabinet_pickup: bool = False
    empty_bag: bool = False

    @classmethod
    def read(cls,raw,place):
        lines=raw.splitlines()
        if not re.fullmatch(r"家(?: · [^·\n]{1,16})?",place) or _single(lines,"你在：")!="你在："+place:
            return None
        title=_single(lines,"你的家（")
        if not title:return None
        start=lines.index(title)+1
        end=next((i for i in range(start,len(lines)) if not lines[i].strip()),len(lines))
        block=lines[start:end]
        things=_single(block,"你的东西：")
        if not things or (owned:=inventory(things.removeprefix("你的东西："))) is None:
            return None
        cold,left=_container(block,"冰箱","fridge-")
        cabinet,space=_container(block,"储物柜","leave-")
        kitchen=_single(lines,"你的食材（")
        ingredients=inventory(kitchen.partition("）：")[2]) or {}
        rooms=set()
        listing=False
        for line in lines:
            if "world_go" in line and "房间名" in line and line.endswith("）：") and not line.startswith((">","·")):
                listing=True
            elif not line.startswith("· "):
                listing=False
            elif listing and (("冰箱" in line and line.startswith("· 厨房：")) or
                              ("储物柜" in line and line.startswith("· 客厅："))):
                rooms.add(line[2:4])
        menu=title.partition("）")[2]
        enabled=bool(re.search(r"world_do\s*填\s*throw-\s*加\s*id\s*扔掉",menu))
        fridge_line=_single(block,"冰箱（")
        shelf_line=_single(block,"储物柜（")
        return cls(place.partition(" · ")[2],rooms,owned,ingredients,_plates(lines),cold,cabinet,left,space,
                   menu if enabled else "",_edibles(lines,{**owned,**ingredients}),
                   cold is not None and "carry- 加 id" in fridge_line and "冰箱外面也有的先拿外面的" in fridge_line,
                   cabinet is not None and "carry- 加 id 拿出来带上" in shelf_line and "count 带几件" in shelf_line,
                   bool(re.match(r"身上带着：小东西\s*0\s*样[、，]\s*中件\s*0\s*件(?:[。，（]|$)",_single(block,"身上带着："))))

    def pickup_for(self,move,cold_free):
        """A kitchen total is not the quantity in the locker. Prove both."""
        if self.room!="客厅" or not self.cabinet_pickup or not self.cabinet or "厨房" not in self.rooms:
            return None
        item=move.item
        row=self.cabinet.get(item.code)
        if (not row or item.code.startswith("dish-") or row.stale()!=0 or self.stale_count(row)!=0
                or (item.name,item.unit,move.amount)!=(row.name,row.unit,row.count)
                or item.carried() or row.carried() or _NO_CHILL.search(row.notes)):
            return None
        space=re.search(r"（(\d+)\s*格）",row.notes)
        if not space or not 0<int(space[1])<=cold_free:return None
        return Move(row,"carry",row.count)

    def foods(self,*,for_storage=False):
        # Ingredients include stock already in the fridge or the cupboard.
        # A storage row is evidence of location, not another copy of the food.
        result={**self.owned,**self.ingredients,**self.plates}
        for stock in (self.cold,self.cabinet):
            for code,item in (stock or {}).items():
                result.setdefault(code,item)
        foods={}
        for k,v in result.items():
            if _EXCLUDED.search(k) or k in _HOUSE or re.search("书签|《|钥匙扣|药片|鱼饵|猫粮|种子",v.name):
                continue
            if (k in self.ingredients or k in self.plates or k in self.edibles or k in (self.cold or {})
                    or k.startswith("fish-") and v.unit=="条" or _FOOD_NAME.search(v.name) or _URGENT.search(v.notes)):
                foods[k]=v
            # A loose pack may appear before the full kitchen menu. These
            # extra hints only permit chilling, never automatic disposal.
            elif for_storage and (k in _MONTHS or k in _WEEKS or _PERISHABLE.search(v.notes)
                    or k.startswith(("takeout-","takeaway-")) or v.name in ("鱼丸","鱼松","鱼干","咸鱼")):
                foods[k]=v
        return foods

    def stale_count(self,item):
        """Never use a total to discard a fraction, or add a fridge row to a total."""
        counts=set()
        for stock in (self.ingredients,self.plates,self.edibles,self.owned,self.cold,self.cabinet):
            row=(stock or {}).get(item.code)
            if not row:continue
            if (row.unit!=item.unit or row.count>item.count or
                    row.name.partition("（")[0]!=item.name.partition("（")[0]):
                return -1
            n=row.stale()
            if n<0:return -1
            if n:counts.add(n)
        if len(counts)>1:return -1
        return next(iter(counts),0)

    def discard(self):
        """Use only the current own-home disposal menu and an explicit freshness field."""
        if not self.throw_menu:return []
        moves=[]
        for code,item in self.foods().items():
            n=self.stale_count(item)
            if n<=0:continue
            if code.startswith("dish-"):
                if not re.fullmatch(r"dish-\d{1,16}",code) or item.count!=1:continue
            else:
                if "count" not in self.throw_menu:continue
                if n<item.count and "坏了的先扔" not in self.throw_menu:continue
            moves.append(Move(item,"throw",n))
        return moves

    def shelf_stable(self,item,rules):
        if item.code not in rules:return False
        # Fresh batch details supersede an earlier general rule. A stale
        # label never authorizes a fridge move and is handled by discard().
        for stock in (self.owned,self.ingredients,self.plates,self.edibles,self.cabinet):
            row=stock.get(item.code) if stock else None
            if not row:continue
            words=_NO_CHILL.sub("",row.name+" "+row.notes)
            if _PERISHABLE.search(words) or _URGENT.search(words) or re.search(
                    r"保质期|保鲜期|新鲜度|保鲜至|到期|新批次|批号|剩余\s*\d+\s*(?:天|小时)|建议冷藏|冷藏保存",words):
                return False
        return True

    def refrigerate(self,plan="",carried=(),*,shelf_rules=()):
        if not self.fridge_free:return []
        moves=[]
        for code,item in self.foods(for_storage=True).items():
            words=" ".join(row.name+" "+row.notes for stock in (self.owned,self.ingredients,self.plates,
                          self.edibles,self.cabinet) if (row:=(stock or {}).get(code)))
            if (code in _STABLE or item.name in _STABLE_NAMES or _NO_CHILL.search(words) or self.shelf_stable(item,shelf_rules)
                    or self.stale_count(item)!=0 or keep(item,plan,carried)
                    or code in self.plates and "冰箱" in item.notes):
                continue
            stored=self.cold.get(code)
            if stored and (stored.unit!=item.unit or stored.count>=item.count):continue
            amount=item.count-(stored.count if stored else 0)
            moves.append(Move(item,"fridge",amount,bool(_URGENT.search(words))))
        return sorted(moves,key=Move.cold_priority)

    def put_away(self,plan="",carried=()):
        moves=[]
        if self.cabinet is not None and not self.cabinet_free:return moves
        for code,item in self.owned.items():
            if not (_gear(code) or code in _HOUSE or code in _STABLE or code.startswith(("scrap-","seed-"))):
                continue
            if keep(item,plan,carried) or self.stale_count(item)!=0 or _URGENT.search(item.notes):continue
            amount=item.carried()
            stored=(self.cabinet or {}).get(code)
            if stored and not _split_bait(item,stored):
                if stored.unit!=item.unit:continue
                amount=min(amount,item.count-stored.count)
            if amount>0:moves.append(Move(item,"leave",amount))
        return moves
