"""Read meal facts from native FishWorld output. Never call a tool or store dialogue."""
from datetime import datetime, timedelta, timezone
import hashlib
import re

from dafeiyu.world.action_checks import Options, wallet
from dafeiyu.world.current_activity import ActivityView
from dafeiyu.world.expenses import TAKEAWAY
from dafeiyu.world.home_storage import inventory, Home
from dafeiyu.world.shared_actions import GOODS as BOUGHT, BALANCE

ZONE = timezone(timedelta(hours=8))
FIELD = "meal_facts_v1"
NAME = r"[\u3400-\u9fff·]{1,30}"
CODE = r"[a-z][a-z0-9-]*"
DISH = re.compile(rf"· ({NAME}) (cook-{CODE}) —— (.+)")
NEED = re.compile(rf"({NAME})\s*([1-9]\d*)")
TOOL = re.compile(r"([大炒蒸砂汤]*锅|灶台|电饭煲|案板)一次\s*(\d+)\s*份")
PRICE = re.compile(rf"({NAME}) ({CODE}) (\d+)\s*贝(?:一(.)(?:（(\d+)\s*份）)?)?(.*)")
MARKET = re.compile(rf"({NAME}(?:超市|市场|菜场|商店|杂货铺)|露水集)")
FIND = re.compile(rf"· ({NAME}) ({CODE})（[^）]*）(.*)")
HOURS = re.compile(r"([0-2]\d:[0-5]\d)[–—-]([0-2]\d:[0-5]\d)")
CONDIMENTS = re.compile("食用油|酱油|淀粉|白糖|胡椒粉|葱|姜|蒜|醋|盐|糖|油")
UNITS = {"袋","瓶","罐","头","块","把","颗","包"}
URGENT = re.compile(r"(?:快要?|即将|马上要|快要到)(?:不新鲜|坏|过期|到期|变质|放坏|馊)|放不了多久")
NO_CREDIT = re.compile(r"不新鲜|坏了|变质|腐烂|馊了|过期|不能吃|已(?:经)?吃完|没吃完|吃剩")
RETRIEVED = re.compile(r"^(?:好的[，。]\s*)?你(?:把[^，。\n]{1,40}从冰箱(?:里)?(?:取|拿)出来了|从冰箱(?:里)?(?:取|拿)出了[^，。\n]+)[，。！]?")


def scope(state,epoch):
    origin=(state.get("binding") or {}).get("umo")
    key=state.get("key_hash")
    if not origin or not key or type(epoch) is not int:return ""
    return hashlib.sha256(repr((origin,key,epoch)).encode()).hexdigest()


def scoped(state,epoch):
    book=state.get(FIELD)
    token=scope(state,epoch)
    if not token or not isinstance(book,dict) or book.get("scope")!=token:return {}
    return book


def observe(state,epoch,kind,args,raw,now):
    """Called on a bound world turn, before its existing state checkpoint."""
    token=scope(state,epoch)
    if not token:return False
    book=scoped(state,epoch) or {"scope":token}
    if not receipt_delta(book,kind,args,raw,now):return False
    state[FIELD]=book
    return True


def market_name(place):
    text=place.split(" · ",1)[0].strip()
    return text if MARKET.fullmatch(text) else ""


def remember_price(book,store,name,price,pack,at,source,sold=False):
    if not (market_name(store)==store and store and re.fullmatch(NAME,name) and price>0 and pack>0):return
    row=book.setdefault("prices",{}).setdefault(store,{})
    old=row.get(name,{})
    if at<old.get("at",0):return
    row[name]=dict(price=price,pack=pack,at=at,source=source,sold=bool(sold))


def receipt(book,store,first,at,amount=None):
    match=BOUGHT.match(first.strip())
    if not match or not store:return False
    count,unit,name,pack,total=match.groups()
    count,total=int(count),int(total)
    if not count or total%count or amount is not None and total!=amount:return False
    # A cabbage is bought by the head, but a recipe uses a fraction of it.
    remember_price(book,store,name,total//count,int(pack or 1),at,"购买")
    return True


def opening(book,name,hours,at):
    if not market_name(name) or not isinstance(hours,(list,tuple)) or len(hours)!=2:return
    if not all(isinstance(v,str) and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d|24:00",v) for v in hours):return
    saved=book.setdefault("hours",{})
    if at>=saved.get(name,{}).get("at",0):saved[name]=dict(hours=list(hours),at=at)


def find(book,text,at):
    for line in text.splitlines():
        m=FIND.fullmatch(line)
        if not m or not market_name(m[1]):continue
        if when:=HOURS.search(m[3]):opening(book,m[1],list(when.groups()),at)
        elif "24小时" in line or "24 小时" in line:opening(book,m[1],["00:00","24:00"],at)
        elif m2:=re.search(r"营业到\s*(\d\d:\d\d)",m[3]):
            # A closing time alone does not establish the next opening.
            book.setdefault("closing",{})[m[1]]=dict(until=m2[1],at=at)


def shelves(book,place,text,at):
    store=market_name(place)
    if not store:return
    section=False
    for s in text.splitlines():
        if re.fullmatch(r"(?:在这里能买|这里能买|能买|可以买|商品|货架)（world_do[^）]*）：",s):
            section=True
            continue
        if not s.startswith("· "):
            section=False
            continue
        if not section:continue
        group=s[2:].partition("：")
        if group[0] not in ("做饭用","食材","粮油","肉蛋","调料","杂粮","蔬菜","生鲜"):continue
        for part in group[2].split("、"):
            if not (m:=PRICE.fullmatch(part.strip())):continue
            name,code,price,unit,pack,tail=m.groups()
            if code in {"wok","steamer","clay-pot","rice-cooker"}:continue
            remember_price(book,store,name,int(price),int(pack or 1),at,"标价",
                           re.search(r"售罄|卖完|缺货|没货",tail))
    for product in Options(text).products.values():
        if not product.unit_price:continue
        previous=book.get("prices",{}).get(store,{}).get(product.name,{})
        remember_price(book,store,product.name,product.unit_price,previous.get("pack",1),
                       at,"标价",product.sold_out)


def recipes(book,text,at):
    known=book.setdefault("recipes",{})
    availability={}
    section=False
    for line in text.splitlines():
        if line.startswith("做饭（world_do") and "cook-" in line:
            section=True
            continue
        if not section:continue
        if line.startswith("会做、现在差东西的："):
            for name,reason in re.findall(rf"({NAME}) cook-{CODE}（([^（）]+)）",line):
                if reason.startswith("差"):
                    missing=reason[1:].split("、")
                    if all(re.fullmatch(NAME,v) for v in missing):availability[name]={"missing":missing}
                elif reason.startswith("要") and re.fullmatch(NAME,reason):availability[name]={"tool":reason[1:]}
        if not line.startswith("· "):
            section=False
            continue
        if not (m:=DISH.fullmatch(line)):continue
        name,code,details=m.groups()
        parts=details.split("｜")
        row=dict(at=at,code=code)
        goods=parts[0].split("、")
        amounts=[NEED.fullmatch(v.strip()) for v in goods]
        if amounts and all(amounts) and len({v[1]for v in amounts})==len(goods):
            row["needs"]={v[1]:int(v[2]) for v in amounts}
        for field in parts:
            if utensil:=TOOL.fullmatch(field):
                if int(utensil[2])>0:row.update(tool=utensil[1],batch=int(utensil[2]))
            elif duration:=re.fullmatch(r"(?:一份\s*)?(\d+)\s*分钟",field):
                if int(duration[1])>0:row["minutes"]=int(duration[1])
            elif valid:=re.match(r"够做\s*(\d+)\s*份",field):
                availability[name]={"can":int(valid[1])}
            elif re.fullmatch(NAME,field) and "".join(CONDIMENTS.findall(field))==field:
                row["season"]=[{"油":"食用油","白糖":"糖"}.get(v,v) for v in CONDIMENTS.findall(field)]
        if at>=known.get(name,{}).get("at",0) and len(row)>2:known[name]=row
    if (availability or "你的食材（" in text) and at>=book.get("available",{}).get("at",0):
        book["available"]={"at":at,"items":availability}


def package_size(book,name):
    seen={v[name]["pack"] for v in book.get("prices",{}).values() if name in v}
    return seen.pop() if len(seen)==1 else None


def invalidate(book,at):
    if at>=book.get("pantry",{}).get("at",0):
        book["dirty"]=max(at,book.get("dirty",0))


def current_pantry(book,now):
    """The existing five-minute observation window is not a shelf-life estimate."""
    data=book.get("pantry",{})
    at=data.get("at")
    if (type(at) not in (int,float) or book.get("dirty") or not isinstance(data.get("stock"),dict)
            or not 0<=now-at<300 or datetime.fromtimestamp(at,ZONE).date()!=datetime.fromtimestamp(now,ZONE).date()):
        return {}
    return data


def current_shortages(book,needs,now):
    """Only positive deficits supported by a current total. No result does not prove enough stock."""
    data=current_pantry(book,now)
    if not data:return {}
    return {name:n-data["stock"].get(name,0) for name,n in needs.items()
            if name not in data.get("unknown",()) and n>data["stock"].get(name,0)}


def current_menu(book,now):
    """A city limit and usable ingredients must refer to the same kitchen view."""
    stock=current_pantry(book,now)
    menu=book.get("available",{})
    if not stock or menu.get("at")!=stock["at"]:return {}
    rows={}
    for name,row in menu.get("items",{}).items():
        if "can" not in row:
            rows[name]=row
            continue
        needs=book.get("recipes",{}).get(name,{}).get("needs",{})
        if not needs or any(item in stock.get("unknown",()) for item in needs):continue
        limit=min(stock["stock"].get(item,0)//qty for item,qty in needs.items())
        rows[name]={"can":min(limit,row["can"])}
    return rows


def usable_plates(home):
    """One serving per edible dish ID, checked against its storage labels."""
    counts={}
    urgent=set()
    for dish in home.plates.values():
        notes=" ".join(rows[dish.code].notes for rows in (home.plates,home.cold,home.owned)
                       if rows and dish.code in rows)
        if NO_CREDIT.search(URGENT.sub("",notes)) or home.stale_count(dish)!=0:continue
        counts[dish.name]=counts.get(dish.name,0)+1
        if URGENT.search(notes):urgent.add(dish.name)
    return counts,urgent


def pantry(book,text,place,at):
    """One authoritative total. Fridge, bag and cupboard are not additional copies."""
    lines=text.splitlines()
    menus=[s for s in lines if s.startswith("你的食材（") and "）：" in s]
    if book.get("pantry",{}).get("at",0)>at or book.get("dirty",0)>=at:return
    if len(menus)!=1:
        if menus or place=="家 · 厨房":invalidate(book,at)
        return
    stock=inventory(menus[0].partition("）：")[2])
    if stock is None:
        invalidate(book,at)
        return
    home=Home.read(text,place)
    goods={}
    doubtful=[]
    urgent=set()
    for item in stock.values():
        stale=home.stale_count(item) if home else item.stale()
        if stale<0 or item.name in goods:
            doubtful.append(item.name)
            continue
        usable=item.count-stale
        partial=re.search(r"还剩\s*(\d+)\s*份",item.notes)
        pack=package_size(book,item.name)
        if usable<=0:amount=0
        elif partial:
            # When an opened pack is among several, count its remainder only once.
            if stale or (usable>1 and not pack) or (pack and int(partial[1])>pack):
                doubtful.append(item.name)
                continue
            amount=(usable-1)*(pack or 1)+int(partial[1])
        elif "用了一些" in item.notes:
            doubtful.append(item.name)
            continue
        elif item.unit in UNITS and pack is None and item.unit in ("袋","瓶","罐","包"):
            doubtful.append(item.name)
            continue
        else:amount=usable*(pack or 1)
        goods[item.name]=amount
        if amount and not stale:
            notes=[item.notes]
            if home:
                notes.extend(rows[item.code].notes for rows in (home.owned,home.cold,home.cabinet,home.edibles)
                             if rows and item.code in rows)
            if any(URGENT.search(note) for note in notes):urgent.add(item.name)
    for name in doubtful:goods.pop(name,None)
    urgent.intersection_update(goods)
    if home:
        plates,urgent_plates=usable_plates(home)
    else:
        plates={}
        urgent_plates=set()
        active=False
        seen=set()
        for line in lines:
            if line.startswith("能吃的（world_do"):active=True
            elif not line.startswith("· "):active=False
            elif active and not NO_CREDIT.search(URGENT.sub("",line)):
                plate=re.fullmatch(rf"· ({NAME})(?:（[^）]*）)? (eat-dish-\d+(?:、eat-dish-\d+)*) —— .+",line)
                if plate:
                    ids=set(plate[2].split("、"))-seen
                    seen.update(ids)
                    plates[plate[1]]=plates.get(plate[1],0)+len(ids)
                    if ids and URGENT.search(line):urgent_plates.add(plate[1])
    journal=dict(at=at,stock=goods,plates=plates,unknown=doubtful,
                 urgent=sorted(urgent),urgent_plates=sorted(urgent_plates))
    old=book.get("pantry",{})
    if old and old.get("stock")==goods and old.get("unknown")==doubtful:
        # Identical views, including replays, don't erase or repeat an arrival.
        if old.get("increase"):
            journal.update(increase=old["increase"],increased_at=old.get("increased_at",old["at"]))
    elif old and old["at"]<at:
        diff={name:n-old["stock"].get(name,0) for name,n in goods.items()
              if name not in old.get("unknown",()) and n>old["stock"].get(name,0)}
        if diff:journal.update(increase=diff,increased_at=at)
    book["pantry"]=journal
    book.pop("dirty",None)


def capture(book,raw,at):
    """Read a native overview only. Never use a chat quote as a location, price or count."""
    view=ActivityView()
    if not raw or not view.snapshot(raw,at):return False
    place=view.place
    amount=wallet(raw)
    if amount is not None and at>=book.get("wallet",{}).get("at",0):
        book["wallet"]={"amount":amount,"at":at}
    if market_name(place):
        shelves(book,place,raw,at)
    if re.fullmatch(r"家(?: · [^·\n]{1,16})?",place):
        recipes(book,raw,at)
        pantry(book,raw,place,at)
    return True


def receipt_delta(book,kind,args,raw,now):
    if not raw or raw.startswith(("[E_",">")):return False
    if kind=="world_find":
        find(book,raw,now)
        return True
    if kind=="world_now":return capture(book,raw,now)
    if kind!="world_do":return False
    first=raw.splitlines()[0].strip()
    match=re.match(r"^—— 现在 \d\d:\d\d · 在([^·\n]{1,34})",raw.splitlines()[-1])
    store=market_name(match[1].strip()) if match else ""
    if BOUGHT.match(first):
        if store:receipt(book,store,first,now)
        book["spent"]=max(now,book.get("spent",0))
        if (balance:=BALANCE.search(first)) and now>=book.get("wallet",{}).get("at",0):
            book["wallet"]={"amount":int(balance[1]),"at":now}
    elif str(args.get("id","")).startswith("take-"):
        if not (TAKEAWAY.fullmatch(first) or RETRIEVED.fullmatch(first)):return False
    elif not (re.match(r"^(?:好的[。，]\s*)?(?:你(?:正在|开始|已经|把|吃|做|收|买|送|拿)|开始做饭|已(?:经|送|完成))",first)
              and (str(args.get("id","")).startswith(("eat-","cook-","give-","throw-","pick-","sell-"))
                   or re.search("做饭|吃了一|食材|放进了冰箱",first))):
        return False
    invalidate(book,now)
    return True
