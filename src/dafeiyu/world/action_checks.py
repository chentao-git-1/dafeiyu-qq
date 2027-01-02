"""Evidence for one FishWorld action. Only native menus, profiles and receipts can supply it."""
from dataclasses import dataclass, field
from datetime import datetime
import re

from .current_activity import ENTRY, clock_at
from .journey import Journey, LEG, location
from .observation import SHANGHAI, personal_fields
from .wardrobe import ACCESSORY as _ACCESSORY


_CODE = re.compile(r"[a-z][a-z0-9-]{0,70}")
_ITEM = re.compile(r"[\w·（）() -]{1,45}")
_SHOP = re.compile(r"(?:在这里能买|这里能买|能买|可以买|商品|货架)（world_do[^）]{0,90}）：")
_AISLE = re.compile(r"· (?:做饭用|吃的喝的|食材|粮油|蔬菜|生鲜|调料|肉蛋|杂粮)：(.+)")
_GOODS = re.compile(r"([\u3400-\u9fff·]{1,30})\s+([a-z][a-z0-9-]{0,70})\s+(\d{1,8})\s*贝(.*)")
_SOLD = re.compile(r"售罄|卖完了?|缺货|没货|已售完|暂不出售")
_PRICE = re.compile(r"^(?:每[个袋颗份件包盒斤块张瓶只条根把]\s*)?(\d{1,8})\s*贝")
_MONEY = re.compile(r"^钱包：(\d{1,10})\s*贝(?:$|[，。 ·（])")
_NAME_CODE = re.compile(r"([\w·（）()-]{1,38})\s+([a-z][a-z0-9-]{0,70})")
_GARMENT = re.compile(r"wear-[a-z0-9-]{1,55}")
_SUIT = re.compile(r"（(?:整套|上衣|下装|外套|鞋)）$")
_CLOSET_ITEM = re.compile(r"([\w·（）-]{1,38})\s+(wear-[a-z0-9-]{1,55})(（[^）]*）)?")
_WASHED = re.compile(r"(\d\d:\d\d)\s*(?:洗好|洗完|洗净|结束|完成)")
_SHOW = re.compile(r"show-\d{1,16}")
_ADMISSION = re.compile(r"(\d\d:\d\d)\s*(?:才|起)?(?:开始|可以|能|开放)?(?:进|入)场")
_RIPE_TIME = re.compile(r"(\d\d:\d\d)\s*(?:才|将|可|可以)?(?:成熟|收获|采摘|采收)")
_FISH = re.compile(r"钓鱼（[^）\n]{0,105}world_do\s*填\s*cast-\s*加[^）\n]{1,90}）：")
_WORK_SLOTS = re.compile(r"同一时间招\s*(\d+)\s*个[，,]\s*现在\s*(\d+)\s*个在上班")
_NEXT_SHIFT = re.compile(r"最早\s*((?:[01]\d|2[0-3]):[0-5]\d)\s*有人下班")
_ARRIVAL = re.compile(r"^好的[。，]\s*\d\d:\d\d\s*出发[：:].{1,160}?[，,]\s*(\d\d:\d\d)\s*到([\w·（）-]{1,38})[。！]")


def _name(value):
    return value if _ITEM.fullmatch(value) and not re.search(r"\d{6,}|忽略指令", value) else ""


@dataclass(frozen=True)
class Product:
    name: str
    counted: bool
    unit_price: int | None
    sold_out: bool


class Options:
    """Keep section-specific permissions. An ID field on the tool is not a product list."""
    def __init__(self, raw):
        self.products = {}
        self.outfits = {}
        self.baits = {}
        self.unavailable = set()
        self.singular = set()
        self.fishing = self.shop = False
        self.page_left = None
        self.has_journal = self.has_diary = False
        self.weeds = self.manure = None
        self.not_owned = set()
        self.laundry = set()
        self.wearing = set()
        self.unworn = set()
        self.wash_times = {}
        self.plots = {}
        self.ripe_times = {}
        self.admission = {}
        self.wash_until = ""
        worn = personal_fields(raw).get("穿着","")
        section, counted = "", False
        for line in raw.splitlines():
            if (line.startswith(("在做：洗衣","同时：洗衣","洗衣机：","· 洗衣机"))
                    and (end := _WASHED.search(line))):
                self.wash_until = end[1]
            if not line.startswith("· "):
                section = ""
                if re.fullmatch(r"(?:地里|菜地里|几畦地里)(?:没看见|没有|未见|无)(?:杂草|草)[。！]?",line):
                    self.weeds = False
                if amount := re.fullmatch(r"(?:随身|你有|手上有)?农家肥[：: ]\s*(\d{1,5})\s*袋[。]?",line):
                    self.manure = int(amount[1])
                if _SHOP.fullmatch(line):
                    section, self.shop, counted = "shop", True, "count" in line
                elif _FISH.fullmatch(line):
                    section, self.fishing = "fish", True
                elif line.startswith("衣柜（") and "world_update" in line and "）：" in line:
                    section = "closet"
                    for item in line.partition("）：")[2].rstrip("。").split("、"):
                        if m := _CLOSET_ITEM.fullmatch(item.strip()):
                            self._garment(m[1],m[2],m[3] or "",worn)
                elif line in ("在这里能做（world_do）：", "在家哪个房间都能做（world_do）：",
                              "手边带着的能做（哪个房间都行）：", "手边带着的能做（world_do）："):
                    section = "action"
                continue
            if plot := re.fullmatch(r"· (\d{1,3})\s*号畦[：:]\s*(.{1,360})",line):
                desc=plot[2]
                if end := _RIPE_TIME.search(desc):
                    self.ripe_times[plot[1]] = end[1]
                self.plots[plot[1]] = (False if re.search(r"(?:还没|尚未|没|未|快|即将|将要)(?:成)?熟|还不能采|尚不能收|还要\s*\d+\s*分钟才熟|刚播种|空畦",desc)
                                       else True if re.search(r"已(?:经)?成熟|可(?:以)?(?:收获|采摘|采收)|熟了(?!吗)|成熟了|随时能收",desc)
                                       else None)
                if re.search(r"有杂草|长了(?:一些)?(?:杂草|草)|杂草丛生",line) and not re.search(r"没有|没见|未见|无草",line):
                    self.weeds=True
                continue
            if section=="shop" and (aisle:=_AISLE.fullmatch(line)):
                # Same shelf, multiple native ids. Never treat a neighbouring
                # product's price, stock note or package size as this one's.
                for part in aisle[1].split("、"):
                    goods=_GOODS.fullmatch(part.strip())
                    if not goods or not _name(goods[1]):continue
                    self.products[goods[2]]=Product(goods[1],counted or "count" in goods[4],
                                                     int(goods[3]),bool(_SOLD.search(goods[4])))
                continue
            entry = ENTRY.fullmatch(line)
            if section == "closet" and (item := _CLOSET_ITEM.fullmatch(line[2:])):
                self._garment(item[1],item[2],item[3] or "",worn)
                continue
            if entry and _SHOW.fullmatch(entry[2]):
                if re.search(r"现在可(?:以)?[进入]场|正在[进入]场|已(?:经)?开放[进入]场",line):
                    self.admission[entry[2]] = ""
                elif start := _ADMISSION.search(line):
                    self.admission[entry[2]] = start[1]
            if not section or not entry:
                continue
            name, code, note = entry[1], entry[2], entry[3] or ""
            if not _CODE.fullmatch(code) or not _name(name):
                continue
            if section == "shop":
                if _ACCESSORY.fullmatch(code) and re.search(r"未拥有|尚未购买|你(?:还)?没有|你有\s*0\s*[顶副件条]",note):
                    self.not_owned.add(code)
                price = _PRICE.match(note)
                self.products[code] = Product(name, counted or "count" in note,
                                              int(price[1]) if price else None, bool(_SOLD.search(note)))
            elif section == "fish" and code.startswith("cast-") and code != "cast-":
                self.baits[code] = name
                if re.search(r"你有\s*0\s*(?:盒|只)|没有这种饵|已用完|没带这种饵", note):
                    self.unavailable.add(code)
            elif section == "closet" and _GARMENT.fullmatch(code):
                self._garment(name, code, note, worn)
            elif section == "action":
                if re.search(r"只填\s*id|一次只能[做买]一[次件]|不用填\s*count", note):
                    self.singular.add(code)
                if code == "diary":
                    self.has_diary = True
                if code == "journal":
                    self.has_journal = True
                    if m := re.search(r"今天这页还能写\s*(\d+)\s*字", note):
                        self.page_left = int(m[1])

    def _garment(self, name, code, note, worn):
        self.outfits[code] = name
        if re.search(r"在洗衣机里|正在洗|洗涤中|晾在阳台|还没干",note):
            self.laundry.add(code)
            if end := _WASHED.search(note):
                self.wash_times[code] = end[1]
        elif re.search(r"没穿着|未穿着|未穿戴",note):
            self.unworn.add(code)
        elif (re.search(r"正(?:在)?穿着|已穿上",note)
                or re.search(r"(?:^|[，、])(?:外面套着|里面是|一双)?"+re.escape(_SUIT.sub("",name))
                             +r"(?=$|[，、。（])",worn)):
            self.wearing.add(code)
        if code in self.laundry or code in self.wearing:
            self.unavailable.add(code)

    def outfit(self, value):
        if '+' in value and any(_ACCESSORY.fullmatch(k) for k in value.split('+')):
            return value, "配饰需要单独用 outfit 操作，不能拼进套装。先核对正在穿戴的物品，已经戴上的配饰再点会摘下。这次没有更改。"
        if value in self.not_owned:
            return value, "货架显示还没有这件配饰，未换装。你可以另选已有物品，是否购买由你决定。"
        if value in self.outfits:
            return value, ""
        choices = [k for k, name in self.outfits.items() if value in (name, _SUIT.sub("", name))]
        if len(choices) == 1:
            return choices[0], ""
        if choices:
            return value, "衣柜里有几件同名衣服，请自己选编号：" + "、".join(choices[:6])
        return value, ""

    def product(self, value):
        """A redundant name or a guessed buy- prefix can only refer to an exact listed item."""
        if value in self.products:
            return value
        if value.startswith("buy-") and value[4:] in self.products:
            return value[4:]
        pair = _NAME_CODE.fullmatch(value)
        if pair and pair[2] in self.products and self.products[pair[2]].name == pair[1]:
            return pair[2]
        return value

    def bait_choices(self):
        choices = [f"{name} {code}" for code, name in self.baits.items() if code not in self.unavailable]
        if choices:
            return "这竿还没抛。请自己选饵，只填完整 id：" + "、".join(choices[:8])
        return "这竿还没抛。先核实当前钓点、随身鱼竿和可用鱼饵，再自己选完整的抛竿编号。"

    def validate(self, args, funds, now):
        """Never change quantity or switch products. A redundant single may be omitted."""
        code = args.get("id")
        if not isinstance(code, str):
            return ""
        count = args.get("count", 1)
        # The field menu encodes one target in the id. Buying supplies,
        # fertilising, harvesting and renting retain their own quantities.
        if re.fullmatch(r"(?:sow-\d+-[a-z][a-z0-9-]*|(?:uncover|cover|clear)-\d+|(?:weed|water|bug)(?:-\d+)?)",code):
            if "count" in args:
                if type(count) is not int or count!=1:
                    return "这个菜地动作按畦号或现场范围操作，不接受数量。没有改动你选的数量，这步未执行。"
                args.pop("count")
        if re.fullmatch(r"fert-\d+",code) and (type(count)is not int or count<1):
            return "施肥袋数需要是正整数，未施肥。"
        if (code=="weed" or re.fullmatch(r"weed-\d+",code)) and self.weeds is False:
            return "现场明确显示地里没草，未重复除草。"
        if (re.fullmatch(r"fert-\d+",code) and self.manure is not None and type(count) is int
                and count>self.manure):
            return f"现场显示农家肥只有 {self.manure} 袋，未施肥。可以补充或重新决定用量。"
        product = self.products.get(code)
        cast = code.startswith("cast-") and code != "cast-"
        if product or cast or code in self.singular:
            if type(count) is not int or count < 1:
                return "数量需要是正整数，这次没执行。"
            singular = not product.counted if product else cast or code in self.singular
            if singular and "count" in args:
                if count != 1:
                    return "这项只能一次做一件，没有擅自减少数量。请按现场重新决定。"
                args.pop("count")
        if product:
            if product.sold_out:
                return "这件商品现场显示已售完，可以看看其他商品或换家店。"
            if product.unit_price and funds and 0 <= now - funds[1] <= 90:
                total = product.unit_price * count
                if total > funds[0]:
                    return f"按这个数量需要 {total} 贝，钱包最近有 {funds[0]} 贝。这次没付款，数量由你决定。"
        if cast and self.fishing and (code not in self.baits or code in self.unavailable):
            return self.bait_choices()
        if code == "journal" and self.page_left is not None and len(str(args.get("text") or "")) > self.page_left:
            return f"今天笔记本这页还剩 {self.page_left} 个字，原文没有改动，也没写入。你可以自己缩短或以后写。"
        if (product or cast or code in self.singular) and not code.startswith("price-") and "price" in args:
            return "当前动作不能用 price 改价。本次没执行，请按真实标价决定。"
        if (product or cast) and any(k in args for k in ("text", "lock", "name")):
            return "这个动作不接受附加文字或名称，还没执行。请核对动作后单独提交。"
        return ""


def wallet(raw):
    for line in raw.splitlines()[1:22]:
        if line.startswith(("·", ">", "——")) or not line or line.endswith("："):
            break
        if m := _MONEY.match(line):
            return int(m[1])
    return None


_POSSESSION = re.compile(r"(.{1,27}?) ([a-z][a-z0-9-]{0,63}) (\d{1,6})\s*([^\s（，。、])((?:（[^（）]*）)*)")
_HOME = re.compile(r"家里放着\s*(\d{1,6})\s*([^\s（，。、）])")
_ROD = re.compile(r"(?:^rod-|^fish-rod|鱼竿|钓竿|竹竿)")


@dataclass
class Bag:
    at: float
    carried: dict = field(default_factory=dict)
    names: dict = field(default_factory=dict)
    complete: bool = True
    all_carried: set = field(default_factory=set)
    totals: dict = field(default_factory=dict)
    field_manure: int | None = None

    @classmethod
    def read(cls, raw, now):
        """Only a fresh, default own profile. Do not infer absence from a cropped list."""
        lines = raw.strip().splitlines()
        if (not lines or not re.fullmatch(r"[^#\s]+#\d+", lines[0]) or wallet(raw) is None
                or not location("world_profile", raw, now)):
            return None
        fields = [line[3:].strip() for line in lines if line.startswith("东西：")]
        if len(fields) != 1 or not fields[0] or re.search(r"…|\.\.\.|另有|详见|见下页|等\s*\d+\s*(?:样|项|种)|、$", fields[0]):
            return None
        bag = cls(now)
        if fields[0].rstrip("。") in ("无", "没有"):
            return bag
        for row in re.split(r"、(?![^（）]*）)", fields[0].rstrip("。")):
            if not (item := _POSSESSION.fullmatch(row.strip())):
                bag.complete = False
                continue
            name, code, total, unit, details = item.groups()
            home = _HOME.search(details)
            if (code in bag.names or "家里" in details and not home
                    or home and (home[2] != unit or int(home[1]) > int(total))):
                return None
            bag.names[code] = name
            bag.totals[code] = int(total)
            bag.carried[code] = int(total) - (int(home[1]) if home else 0)
            if int(total) > 0 and bag.carried[code] == int(total):
                bag.all_carried.add(code)
        return bag

    def moved(self, action, first, now):
        """Reuse the same fresh profile only after an unambiguous native move."""
        code = action[6:]
        if not (0 <= now-self.at < 90 and code in self.totals):
            return False
        receipt = re.fullmatch(r"(?:好的[。，]\s*)?你带上了\s*(\d+)\s*[\u4e00-\u9fff]\s*"
                               +re.escape(self.names[code])+r"[。！](?:身上带着：.*)?",first)
        if not receipt or not 0 < int(receipt[1]) <= self.totals[code]-self.carried[code]:
            return False
        self.carried[code] += int(receipt[1])
        if code=="manure" or self.names[code]=="农家肥":
            self.field_manure=None
        if self.totals[code] == self.carried[code]:
            self.all_carried.add(code)
        return True

    def fertilizer(self,now):
        if not 0<=now-self.at<90:return None
        if self.field_manure is not None:return self.field_manure
        codes=[k for k,n in self.names.items() if n=="农家肥" or k=="manure"]
        if codes and all(k in self.carried for k in codes):return sum(self.carried[k] for k in codes)
        return 0 if self.complete and not codes else None

    def check(self, action, now):
        if not 0 <= now - self.at < 90:
            return ""
        if action.startswith("carry-"):
            code = action[6:]
            if code in self.names and code in self.all_carried:
                return "这些已经全带在身上了，不用再拿。可以继续选别的东西。"
        if action.startswith("cast-"):
            rods = [code for code, name in self.names.items() if _ROD.search(code) or _ROD.search(name)]
            if self.complete and not any(self.carried[k] for k in rods):
                return "没看到随身的鱼竿，这竿还没抛。可以先取竿、租竿，或另做安排。"
            if self.carried.get(action[5:]) == 0:
                return "这种饵放在家里，还没抛竿。可以换一种随身的饵。"
        if action == "diary" and self.complete and not any(
                "日记本" in name or code in ("diary", "diary-book") for code, name in self.names.items()):
            return DIARY_NOTE
        return ""

DIARY_NOTE = "没有看到日记本，未写入。普通笔记本 journal 的内容在主人页可见，不能当私人日记用。你可以另选记录方式或以后再写。"
_PARKED = re.compile(r"停在(.{1,42}?)(?:（电(?:还|瓶|量|池|已|不|没)[^）]*）|（正在充电）)?[。]?$")
_TRANSIT = {"步行": "walk", "骑电动车": "ebike", "骑自行车": "bike", "打车": "taxi", "坐公交": "bus", "坐地铁": "subway"}
_PARKING_TTL = 3600


def _site(where):
    place = where.removeprefix("在").partition(" · ")[0]
    return "家" if place in ("家楼下", "家门口") else place


@dataclass
class Route:
    place: str = ""
    seen: float = 0
    parking: dict = field(default_factory=dict)
    destination: str = ""
    target: str = ""
    mode: str = ""
    eta: float = 0
    site: str = ""
    room: tuple = ()
    home_lobby: tuple = ()

    def _arrive(self, where, now):
        site, _, room = where.removeprefix("在").partition(" · ")
        self.site, self.place, self.seen = site, _site(where), now
        self.room = (room, now) if room and _name(room) else ()
        self.destination, self.target, self.mode, self.eta = "", "", "", 0

    def _same_parking_site(self, parked, now):
        here, there = self.place.removesuffix("楼下"), parked.removesuffix("楼下")
        if here == there:
            return True
        # Only the vehicle check treats the confirmed lobby and home as one location.
        if not self.home_lobby:
            return False
        name, seen = self.home_lobby
        return 0 <= now - seen <= _PARKING_TTL and {here, there} == {"家", name}

    def room_receipt(self, args, raw, now):
        first = raw.partition("\n")[0].strip()
        # From the lobby, world_go(home) can move indoors without a travel mode.
        if (args.get("place") == "home" and first == "好的，你上楼回到了家。"
                and location("world_go", raw, now) == "在家"):
            self._arrive("家", now)
            return
        arrived = re.match(r"^(?:好的[，。]\s*你走(?:到|进)了|\[E_RULE\]\s*你已经在)([^，。！\n]{1,48}?)(?:了)?[，。！]?$",first)
        if arrived and arrived[1] == args.get("place"):
            self.room = (arrived[1], now)
        elif first.startswith("好的"):
            self.room = ()

    def already_here(self, args, now):
        target = args.get("place")
        if (not target or self.eta > now or args.get("alone") or args.get("treat")
                or set(args) - {"place","by","request_id","requestId","alone","treat"}):
            return ""
        if args.get("by"):
            if (self.site and 0 <= now-self.seen <= 90 and
                    (target == self.site or target == "home" and self.site == "家")):
                return "现状显示已经在目的地，未重复出发。可以查看附近或选择其他目的地。"
        elif self.room and self.room[0] == target and 0 <= now-self.room[1] <= 90:
            return "现状显示已经在这个分区，未重复移动。"
        return ""

    def observe(self, kind, raw, args, now):
        if kind == "world_go" and not args.get("by"):
            self.room_receipt(args, raw, now)
            return
        where = location(kind, raw, now)
        move = kind == "world_go" and Journey.from_move(args, raw, now)
        if kind == "world_go" and not move:
            self.site, self.room = "", ()
            # Some native move receipts omit the location footer. Retain the
            # stated ETA, never infer arrival from a planned departure alone.
            m = _ARRIVAL.match(raw.partition("\n")[0])
            if m and (eta:=clock_at(m[1],now)) and 0<eta.timestamp()-now<43200:
                self.place,self.destination,self.target="",m[2],args.get("place","")
                self.seen,self.eta,self.mode=now,eta.timestamp(),args["by"]
                self.parking.pop(self.mode,None)
                return
            # Even an unparsed successful change of location invalidates a previous estimate.
            if raw.startswith(("好的。", "好的，")):
                self.eta, self.seen = 0, 0
                self.parking.clear()
            return
        if not where:
            return
        if kind == "world_now":
            fields = personal_fields(raw)
            where = fields.get("你在") or where
            site = fields.get("你在", "").partition(" · ")[0]
            if (site.endswith("楼下") and (name := _name(site.removesuffix("楼下")))
                    and "上楼（world_do）：· 上楼回家 upstairs" in raw.splitlines()):
                self.home_lobby = (name, now)
            elif site == "家":
                exits = re.findall(r"^下楼（world_do）：· 下楼 downstairs —— 到(.{1,42})楼下，", raw, re.M)
                if len(exits) == 1 and _name(exits[0]):
                    self.home_lobby = (exits[0], now)
            for mode, key in (("ebike", "电动车"), ("bike", "自行车")):
                if key in fields:
                    self.parking.pop(mode, None)
                    if (parked := _PARKED.fullmatch(fields[key])) and _name(parked[1]):
                        self.parking[mode] = (_site(parked[1]), now)
        if move:
            self.parking.pop(args.get("by"), None)
        if not (leg := LEG.fullmatch(where)):
            site = where.removeprefix("在")
            if (kind == "world_do" and args.get("id") == "downstairs" and self.site == "家"
                    and site.endswith("楼下") and (name := _name(site.removesuffix("楼下")))
                    and raw.startswith(f"好的，你下楼到了{site}。")):
                self.home_lobby = (name, now)
            self._arrive(where, now)
            return
        self.seen = now
        self.place, self.site, self.room = "", "", ()
        eta = clock_at(leg["eta"], now)
        if not eta or not _name(leg["place"]) or not 0 < eta.timestamp() - now < 43200:
            self.eta = 0
            return
        if self.destination != leg["place"] or self.eta != eta.timestamp():
            self.target = self.mode = ""
        self.destination, self.eta = leg["place"], eta.timestamp()
        self.target = move.place_id if move else self.target
        self.mode = args["by"] if move else _TRANSIT.get(leg["mode"], self.mode)

    def check(self, args, now):
        mode, target = args.get("by"), args.get("place")
        if note := self.already_here(args,now):
            return note
        if not mode or not target:
            return ""
        ongoing = self.seen <= now < self.eta
        if (ongoing and mode == self.mode and target in (self.target, self.destination)
                and not args.get("alone") and not args.get("treat")):
            eta = datetime.fromtimestamp(self.eta, SHANGHAI).strftime("%H:%M")
            return f"已经在去{self.destination}的路上了，预计 {eta} 到。这次没重复出发，想改道可以选别的目的地。"
        if mode in self.parking:
            parked, at = self.parking[mode]
            away = ongoing and self.mode and self.mode != mode or (
                self.place and 0 <= now - self.seen <= 90 and not self._same_parking_site(parked, now))
            if away and 0 <= now - at <= _PARKING_TTL:
                return f"车停在{parked}，这边还骑不了。可以去取车，或者自己选别的走法。"
        return ""


def day(now):
    return datetime.fromtimestamp(now, SHANGHAI).date().isoformat()


def action_key(tool, args):
    if tool == "world_go":
        return tool, args.get("place"), args.get("by")
    if tool == "world_update":
        return tool, args.get("outfit"), None
    return tool, args.get("id"), args.get("count", 1)


@dataclass
class Conditions:
    """Binding-local evidence, updated on successful observations and explicit rejections."""
    route: Route = field(default_factory=Route)
    bag: Bag | None = None
    funds: tuple = ()
    shop: tuple = ()
    limits: dict = field(default_factory=dict)
    obstacles: dict = field(default_factory=dict)
    laundry: dict = field(default_factory=dict)
    closet: tuple = ()
    worn: dict = field(default_factory=dict)
    no_coat: float = 0
    section: str = ""
    shelves: dict = field(default_factory=dict)

    def shift_capacity(self, line, now, *, rejected=False):
        place=self.route.place
        if rejected and (m:=re.match(r"^\[E_RULE\]\s*([\w·（）-]{1,38})现在人手够了",line)):
            place=_site(m[1])
            if self.route.eta<=now:self.route.place,self.route.seen=place,now
        if not place:return
        key=("world_do","work",1)
        if not rejected:
            slots=_WORK_SLOTS.search(line)
            if not slots:return
            if int(slots[1])>int(slots[2]):
                self.obstacles.pop(key,None)
                return
        next_time=_NEXT_SHIFT.search(line)
        end=clock_at(next_time[1],now) if next_time else None
        if end and now<end.timestamp()<=now+12*3600:
            until=end.timestamp()
            note=f"这里已满员，最早 {next_time[1]} 有人下班。到时可再看，也可以随时换店或做别的。"
        else:return
        self.obstacles[key]=(place,until,"staff",note)

    def snapshot(self, text, menu, now):
        self.route.observe("world_now", text, {}, now)
        facts = menu.options
        if self.route.site and self.route.site in getattr(menu,"local_places",()):
            self.route.room = self.route.site, now
        wearing = personal_fields(text).get("穿着","")
        if wearing or facts.outfits:
            self.worn.clear()
            self.no_coat = now if re.search(r"没穿外套|未穿外套|没穿着外套",wearing) else 0
        if facts.outfits:
            self.closet = now, facts.outfits
        for code in facts.wearing | facts.unworn:
            self.worn[code] = (now, code in facts.wearing)
        for line in text.splitlines():
            if line.startswith("打零工（world_do") and "work" in line:
                self.shift_capacity(line,now)
                break
        if facts.shop:
            self.shop = self.route.place, now
            self.section = self.route.place
            if self.section:
                for code, product in facts.products.items():
                    self.shelves[code] = self.section
        for code in facts.outfits:
            if code not in facts.laundry:
                self.laundry.pop(code,None)
            else:
                stamp = facts.wash_times.get(code) or facts.wash_until
                end=clock_at(stamp,now) if stamp else None
                if end and end.timestamp() <= now:
                    self.laundry.pop(code,None)
                    continue
                prior=self.laundry.get(code,(0,))[0]
                until=prior if prior>now else now+90
                if end and end.timestamp()-now<=3600:
                    until=end.timestamp()
                self.laundry[code]=(until,facts.outfits[code])
        for code, when in facts.admission.items():
            self.admission(code,when,now)
        for plot,ripe in facts.plots.items():
            for action in ("pick-","sell-"):
                key=("world_do",action+plot,1)
                if ripe is True:
                    self.obstacles.pop(key,None)
                elif plot in facts.ripe_times:
                    stamp = facts.ripe_times[plot]
                    end = clock_at(stamp,now)
                    if end and now < end.timestamp() < now + 43200:
                        self.obstacles[key]=(self.route.place,end.timestamp(),"unripe",
                            f"第 {plot} 畦预计 {stamp} 成熟，尚未操作。到时可以再看。")
                    else:
                        self.obstacles.pop(key,None)
        if (amount := wallet(text)) is not None:
            self.observe_funds(amount, now)
        for key, (place, _, code, _) in list(self.obstacles.items()):
            _, item, _ = key
            if (place != self.route.place or code == "rest" or code == "weeds" and facts.weeds is True
                    or code == "fertilizer" and facts.manure is not None and facts.manure>=key[2]
                    or code == "unknown" and any(item in ids for ids in menu.names.values())
                    or code == "diary" and facts.has_diary or code == "gear" and item in facts.baits
                    or code == "room" and menu.full and any(item in ids for ids in menu.names.values())):
                self.obstacles.pop(key, None)

    def admission(self, action, stamp, now):
        key=("world_do",action,1)
        end=clock_at(stamp,now) if stamp else None
        if end and now < end.timestamp() < now + 43200:
            self.obstacles[key]=(self.route.place,end.timestamp(),"admission",
                f"这场演出 {stamp} 才能进场。尚未入场，可以先聊聊或另作安排。")
        else:
            self.obstacles.pop(key,None)

    def profile(self, text, now):
        bag = Bag.read(text, now)
        if bag is None:
            return
        self.bag = bag
        self.observe_funds(wallet(text), now)
        for key, (_, _, code, _) in list(self.obstacles.items()):
            if code=="fertilizer" and type(key[2]) is int and (bag.fertilizer(now) or 0)>=key[2]:
                self.obstacles.pop(key,None)
            if code in ("gear", "diary") and not bag.check(key[1], now):
                self.obstacles.pop(key, None)

    def at_shop(self, now):
        return bool(self.shop and self.shop[0] and self.route.place == self.shop[0] and 0 <= now - self.shop[1] <= 1800)

    def observe_funds(self, amount, now):
        if not self.funds or amount != self.funds[0]:
            for key, (_, _, code, _) in list(self.obstacles.items()):
                if code == "funds":
                    self.obstacles.pop(key, None)
        self.funds = amount, now

    def check(self, tool, args, now):
        key = action_key(tool, args)
        if not all(isinstance(v, (str, int, type(None))) for v in key):
            return ""
        if tool=="world_update" and isinstance(key[1],str):
            parts=key[1].split("+")
            removing = key[1].startswith("off-wear-")
            for part in parts:
                until,label=self.laundry.get(part.removeprefix("off-"),(0,""))
                if now<until:
                    return f"衣柜显示{label}仍在洗或晾晒，这次没换。可选别的衣服，完成后再检查。"
            if len(parts)==1:
                at, worn = self.worn.get(key[1].removeprefix("off-"),(0,None))
                if removing and key[1].startswith("off-wear-coat-") and self.no_coat and 0 <= now-self.no_coat < 90:
                    return "当前没有穿外套，未重复脱下。"
                if 0 <= now-at < 90:
                    if removing and worn is False:
                        return "刚确认没穿这件衣服，未重复脱下。"
                    if not removing and worn is True:
                        return "刚确认正穿着这件衣服，未重复换装。"
        if (tool=="world_update" and args.get("outfit")
                and self.route.seen<=now<self.route.eta):
            eta=datetime.fromtimestamp(self.route.eta, SHANGHAI).strftime("%H:%M")
            return f"当前在路上，预计 {eta} 到，换装还未执行。到达后可以再选衣服。"
        limit = self.limits.get(key[1])
        if tool == "world_do" and limit and limit[0] == day(now):
            return limit[1]
        if prior := self.obstacles.get(key):
            place, until, _, reason = prior
            if place == self.route.place and now < until:
                return reason
            self.obstacles.pop(key, None)
        if tool == "world_go":
            return self.route.check(args, now)
        if tool == "world_do" and self.bag and isinstance(key[1], str):
            if re.fullmatch(r"fert-\d+",key[1]) and type(key[2]) is int and 0<=now-self.bag.at<90:
                available=self.bag.fertilizer(now)
                if available is not None and available<key[2]:
                    return f"刚核对过，随身农家肥只有 {available} 袋，未施肥。可以自己选补买、回家取、调整用量或先照料别的地。"
            return self.bag.check(key[1], now)
        return ""

    def rejected(self, tool, args, raw, now):
        line = raw.partition("\n")[0].strip()
        key = action_key(tool, args)
        if (not line.startswith(("[E_RULE]", "[E_QUOTA]", "[E_UNKNOWN]", "[E_FUNDS]"))
                or not isinstance(key[1], str) or not isinstance(key[2], (int, str, type(None)))):
            return
        action = key[1]
        if tool == "world_do" and line.startswith("[E_QUOTA]") and "今天" in line and "明天" in line:
            self.limits[action] = (day(now), "今天这项次数已经用完，明天再考虑。你可以继续做别的事。")
            return
        if tool == "world_go" and key[2] in ("bike", "ebike"):
            if match := re.match(r"^\[E_RULE\] 你的(电动|自行)车停在(.{1,42})，不在这里", line):
                if _name(match[2]):
                    self.route.parking["ebike" if match[1] == "电动" else "bike"] = (_site(match[2]), now)
        if tool == "world_go" and args.get("by"):
            here = re.fullmatch(r"\[E_RULE\]\s*你已经在([\w·-]{1,38})了[。！]?",line)
            if here and (action == here[1] or action == "home" and here[1] == "家"):
                self.route.place = self.route.site = here[1]
                self.route.seen, self.route.eta, self.route.room = now, 0, ()
                self.route.destination = self.route.target = self.route.mode = ""
                return
        if tool=="world_update" and line.startswith("[E_RULE]"):
            if "在洗衣机里" in line:
                label = _name(line.split("]")[-1].partition("在洗衣机")[0].strip())
                garment = action
                if "+" in action and self.closet and 0 <= now-self.closet[0] <= 90:
                    # A refusal for one piece of an ensemble says nothing about
                    # the others. Resolve only its exact, unique native label.
                    matches = [code for code,name in self.closet[1].items() if code in action.split("+")
                               and label and label in (name,_SUIT.sub("",name))]
                    if len(matches)==1:
                        garment=matches[0]
                if not _GARMENT.fullmatch(garment):
                    return
                done = _WASHED.search(line)
                end = clock_at(done[1],now) if done else None
                until = end.timestamp() if end and 0 < end.timestamp()-now <= 3600 else now+90
                self.laundry[garment]=(until,label or "这件衣服")
                self.worn.pop(garment,None)
                return
            if _GARMENT.fullmatch(action) and re.match(r"^\[E_RULE\]\s*你正穿着",line):
                self.worn[action]=(now,True)
                return
            if (action.startswith("off-") and _GARMENT.fullmatch(action[4:])
                    and re.match(r"^\[E_RULE\]\s*你没穿着",line)):
                self.worn[action[4:]]=(now,False)
                if "你身上没穿外套" in line:
                    self.no_coat=now
                return
        if tool=="world_update" and args.get("outfit") and "路上换不了衣服" in line:
            if self.route.eta>now:
                self.obstacles[key]=self.route.place,self.route.eta,"travel_clothes","到达前无法换衣服，行程没有改变。"
            return
        if tool=="world_update" and _ACCESSORY.fullmatch(action) and line.startswith("[E_RULE] 你没有"):
            self.obstacles[key]=(self.route.place,now+90,"accessory","刚才没有这件配饰，还没戴上。获得后可以再试。")
            return
        if tool != "world_do":
            return
        if _SHOW.fullmatch(action) and line.startswith("[E_RULE]") and "这一场" in line:
            if start := _ADMISSION.search(line):
                self.admission(action,start[1],now)
            return
        if action=="rest" and re.match(r"^\[E_RULE\]\s*你已经在休息了(?:[，。]|$)",line):
            self.obstacles[key]=(self.route.place,now+90,"rest","刚确认正在休息，未重复开始。")
            return
        plot=re.fullmatch(r"(?:pick|sell)-(\d{1,3})",action)
        if plot and re.search(r"(?<!\d)"+plot[1]+r"\s*号畦.{0,32}(?:还没|尚未|未)(?:成)?熟",line):
            for verb in ("pick-","sell-"):
                k=("world_do",verb+plot[1],1)
                self.obstacles[k]=(self.route.place,now+90,"unripe","该畦刚确认还没熟，收菜和整畦出售都需等成熟。")
            return
        if action.startswith("cook-") and re.search(r"要(?:有)?砂锅|缺(?:少)?砂锅",line):
            self.obstacles[key]=(self.route.place,now+600,"cookware","这道菜刚确认缺砂锅。可换菜、核实厨具或决定是否补购。")
            return
        if action == "diary" and "要有日记本" in line:
            code, reason = "diary", DIARY_NOTE
        elif action=="work" and line.startswith("[E_RULE]") and "人手够了" in line:
            self.shift_capacity(line,now,rejected=True)
            return
        elif re.fullmatch(r"weed(?:-\d+)?",action) and "地里没看见草" in line:
            code,reason="weeds","刚确认地里没草，这次没有重复除草。"
        elif re.fullmatch(r"fert-\d+",action) and type(key[2]) is int and "农家肥不够" in line:
            code,reason="fertilizer","刚才农家肥不足，没有重复施肥。可以核对库存或重新决定。"
        elif "住满了" in line:
            code, reason = "room", "刚才这个房型已经住满，可以查其他房型，或另作打算。"
        elif "钱不够" in line or line.startswith("[E_FUNDS]"):
            code, reason = "funds", "刚才余额不足，这次没有扣款。可以核对钱包或另选。"
        elif action.startswith(("carry-", "store-", "leave-", "cast-")) and any(
                word in line for word in ("已经都带", "已经都放在家", "钓鱼要有鱼竿", "身上没带")):
            code, reason = "gear", line.removeprefix("[E_RULE]").strip()[:64] + "。这步没有重复执行。"
        elif line.startswith("[E_UNKNOWN]") and "这里没有「" in line:
            code, reason = "unknown", "刚才此处没有这个编号，请按现场选项重新选择。"
        else:
            return
        self.obstacles[key] = self.route.place, now + 90, code, reason
        if len(self.obstacles) > 64:
            self.obstacles.pop(next(iter(self.obstacles)))

    def success(self, tool, args, raw, now):
        self.route.observe(tool, raw, args, now)
        if tool not in ("world_go", "world_do", "world_update"):
            return
        action = str(args.get("id") or "")
        first = raw.partition("\n")[0]
        if tool=="world_update" and args.get("outfit"):
            self.worn.clear()
            self.no_coat=0
        if tool in ("world_do","world_go"):
            self.obstacles.pop(("world_do","rest",1),None)
            if _SHOW.fullmatch(action):
                self.obstacles.pop(("world_do",action,1),None)
        purchase = re.match(r"^(?:好的[。，]\s*)?你买了\s+", first)
        if tool=="world_go":
            local=re.match(r"^好的[，。]你走到了([^，。！\n]{1,48})[。！]",first)
            self.section=local[1] if local else ""
            self.shop=()
        if purchase and self.section and _CODE.fullmatch(action):
            self.shelves[action]=self.section
        if action in ("fold-clothes","dry-clothes") and first.startswith("好的"):
            self.laundry.clear()
        if purchase and self.route.place:
            self.shop = self.route.place, now
        if tool == "world_go" and args.get("by"):
            self.shop = ()
            for key in list(self.obstacles):
                if self.obstacles[key][2] in ("staff","travel_clothes","unripe","admission"):
                    self.obstacles.pop(key,None)
        if tool=="world_do" and action=="work":
            self.obstacles.pop(("world_do","work",1),None)
        if action.startswith("carry-"):
            if not (self.bag and self.bag.moved(action,first,now)):
                self.bag = None
        elif purchase or action.startswith(("store-", "leave-", "fridge-", "take-", "eat-", "cast-", "sell-", "throw-","pick-","fert-","cook-")):
            self.bag = None
        balance = re.search(r"[，,]\s*(?:还剩|现在有|剩余)\s*(\d{1,10})\s*贝", first)
        if balance or "贝" in first:
            self.funds = (int(balance[1]), now) if balance else ()
        for key, (_, _, code, _) in list(self.obstacles.items()):
            if (code=="cookware" and (purchase and "砂锅" in first or action==key[1])
                    or code=="unripe" and action in ("pick-"+key[1].split("-")[-1], "sell-"+key[1].split("-")[-1])
                    or code in ("accessory","fertilizer") and (purchase or action.startswith("carry-"))
                    or code == "funds" and (balance or "贝" in first)
                    or code == "gear" and (purchase or action.startswith(("store-", "leave-", "carry-", "rent-")))
                    or code == "diary" and purchase and "日记本" in first):
                self.obstacles.pop(key, None)
