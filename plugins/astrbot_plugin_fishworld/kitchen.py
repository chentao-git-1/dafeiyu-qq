"""Personal kitchen. Derive facts from city receipts and advice from those facts.

No MCP calls, transport, scheduler, payment code or generation of its own.
"""
import asyncio
from collections import Counter
from contextlib import closing
import copy
from datetime import datetime, timedelta
import hashlib
import json
import logging
import math
import re
import sqlite3
from dafeiyu.storage import connect as _connect_db
import time

from . import meal_evidence as evidence, meal_planner as planner
from dafeiyu.world.home_storage import Home
from dafeiyu.world import fishing_receipts, meal_receipts

LOG = logging.getLogger(__name__)
ZONE = evidence.ZONE
NAME = r"[\u3400-\u9fff·]{1,20}"
FISH = re.compile(r"鱼$|黑鲷$|黄花$|鳕$|海鲈$|鲷$")
FOOD = re.compile(r"大米|面粉|米粉|挂面|方便面|粉条|鸡蛋|玉米面?|豆腐|豆角|豆芽|黄豆|白?萝卜|胡萝卜|番茄|青菜|大白菜|小白菜|黄瓜|冬瓜|南瓜|土豆|猪肉|牛肉|鸡肉|白?糖|牛奶|葱|姜|蒜|食用油|酱油|大酱|醋|盐|蛤蜊|虾|辣椒|青椒|茄子|蘑菇|香菇|菠菜|洋葱|淀粉|胡椒粉?|香菜")
EXCLUDE = re.compile(r"鱼饵|钓具|鱼竿|饵|蚯蚓|种子|花盆|桌布|锅盖|衣|背带|吊坠|帽|裤|围巾|裙|鞋|发卡|海报|杯子|贴纸|面具|菜单|袋子|布偶|明信片|窝料|[籽种苗]$|肥料|鱼食")
TOPIC = re.compile(r"厨房|下厨|做(?:饭|菜)|买菜|冰箱|食材|拿手菜|吃点|菜谱|饭菜|吃啥|吃什么|吃了什么|吃过|吃饭|请客|招待|囤菜|钓鱼|鱼获|钓到|卖鱼|送鱼|做鱼|炒菜|早饭|午饭|晚饭|早餐|午餐|晚餐|夜宵|想吃|吃不吃|爱吃|口味|好吃|做什么吃|想做个菜")
SIGNAL = re.compile(r"钓鱼|鱼获|收获了|做好了|做饭：|开饭|吃完了|菜谱|买菜|做(?:饭|菜)|做什么吃|菜市场|厨具|给.{1,12}做菜|鱼汤")
FOUND = re.compile(r"(?P<name>"+NAME+r")[，：:]\s*一份(?P<needs>[^。\n），]{1,96})(?:，调料(?P<season>[食用油盐酱白糖醋葱姜蒜淀粉胡椒]+))?。记下来了，以后在家能做（(?P<id>cook-[a-z-]+)）")
BUY = re.compile(r"^(?:好的[，。]\s*)?你买了\s*(\d+)\s*([把粒颗个包条根瓶块袋头份斤盒罐只棵枚])("+NAME+r")(?:（一.\s*\d+\s*份）)?[，,]花了\s*(\d+)\s*贝[。，！]")
COOK = re.compile(r"^(?:做饭[：:]\s*)?(?:你)?做好了[：:]\s*("+NAME+r")(?:\s*(\d+)\s*份)?(?=[，。！\s]|$)")
CATCH = re.compile(r"得到\s*([1-9]\d*)\s*条\s*("+NAME+r")[）。，！]")
GIFT = re.compile(r"^你把\s*(?:(\d+)\s*([条份盘个块把只]))?\s*("+NAME+r")(?:（[^（）]*）)?送给了([\u3400-\u9fffA-Za-z·]{1,16})#\d+(?:[，。！]|$)")
MOVE = re.compile(r"^你把\s*[「“]?(?:(\d+)\s*([^\d\s]))?\s*("+NAME+r")(?:（[^（）]*）)*[」”]?(扔掉了|丢掉了|放进了冰箱|放进了储物柜)(?:[，。！]|$)")
SELL = re.compile(r"^(?:你(?:在[^，。#\n]{1,38})?|在海鲜排档)(?:卖了|卖掉了|卖出了)\s*"
                  r"((?:[1-9]\d*\s*条"+NAME+r")(?:、\s*[1-9]\d*\s*条"+NAME+r")*)[，,]\s*"
                  r"(?:共)?(?:换得|得到|得了|收入|赚了|收到|卖得|拿到|获得)了?\s*([1-9]\d*)\s*贝")
PEER = re.compile(r"^([\u3400-\u9fffA-Za-z·]{1,18})#(\d{1,12})（(?:消息|当面|留言)[，,]\s*"
                  r"(今天|昨天|前天|(?:\d{4}-)?\d\d-\d\d)\s+(\d\d:\d\d)(?:[，,][^（）]*)?）[：:]$")
# These ingredients came from recorded city lessons. Never infer a recipe
# from its name. Only enrich dishes independently present in this kitchen.
LESSONS = {
    "白菜猪肉饺子":("面粉 猪肉 大白菜","盐酱油葱姜","读书"),
    "疙瘩汤":("面粉 鸡蛋 番茄","油盐葱","读书"),
    "土豆炖豆角":("土豆 豆角 猪肉","油盐酱油葱蒜","读书"),
    "玉米面窝头":("玉米面","","读书"),
    "醋溜白菜":("大白菜","油盐醋糖蒜","读书"),
    "土豆肉片汤":("土豆 猪肉","油盐葱姜","广播"),
    "红烧黑鲷":("黑鲷","油盐酱油糖葱姜蒜","钓鱼"),
    "鲭鱼烧土豆":("鲭鱼 土豆","油盐酱油糖葱姜蒜","钓鱼"),
    "鲻鱼豆腐汤":("鲻鱼 豆腐","油盐葱姜","钓鱼"),
    "干炸沙丁鱼":("沙丁鱼 沙丁鱼","油盐葱姜","钓鱼"),
    "青鳞鱼焖豆腐":("青鳞鱼 豆腐","油盐酱油葱姜蒜","钓鱼"),
}
TASTES = ("喜欢","想尝试","一般","吃腻了","不喜欢","没想好","放下")
GUIDE = ("小厨房只供你参考，不是待办。看心情、身体、天气、时令、口味和安排，自己决定吃什么、何时下厨、"
         "外食、买多少或改主意。进店以真实货架价格、包装、贝壳和营业时间为准，缺料不代表必须买。"
         "保鲜看实际标记，已不新鲜的按原规则处理。家中有哪些、还缺什么按本轮最新厨房优先，若与记录有出入就按现场。"
         "常做不等于爱吃，想试新菜、练厨艺或招待朋友都可以。鱼获可以留、冷藏、凑料、做菜、送人或出售，"
         "只操作城市当下支持的项目。想邀谁、是否跟爸爸聊、拍照或留作成长经历都随你，不用逐项汇报。"
         "可选在最终 JSON 的 fishworld_plan 内加 kitchen 对象。字段 menu 是菜名数组，buy 是食材名到想买的件数，"
         "taste 是菜名到喜欢/想尝试/一般/吃腻了/不喜欢/没想好/放下，fish 是鱼名到留着/冷藏/做菜/送人/卖掉/再钓/再想想/放下。"
         "仅写自己想记住或变更的字段；menu、buy 各自完整替换，空数组或空对象可清除。"
         "计划和意愿不等于已执行。需要行动时自己调用原有工具，仍可另选其他做法。")
SCHEMA = """
CREATE TABLE IF NOT EXISTS kitchen_home(
 scope TEXT PRIMARY KEY, epoch INTEGER NOT NULL, updated REAL NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kitchen_events(
 scope TEXT NOT NULL, identity TEXT NOT NULL, at REAL NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
 qty INTEGER, unit TEXT, amount INTEGER, detail TEXT, PRIMARY KEY(scope,identity));
CREATE INDEX IF NOT EXISTS kitchen_chronology ON kitchen_events(scope,at);
"""


def date(at):
    return datetime.fromtimestamp(at,ZONE).strftime("%m-%d %H:%M")


def food(name,home):
    return (not EXCLUDE.search(name) and (name in home["book"].get("pantry",{}).get("stock",{})
            or name in dishes(home) or bool(FOOD.fullmatch(name)) or bool(FISH.search(name))
            or any(name in r.get("needs",{}) for r in home["book"].get("recipes",{}).values())))


def dishes(home):
    book=home["book"]
    return set(book.get("recipes",{})) | set(book.get("available",{}).get("items",{})) | set(home["cooked"])


def enrich(home):
    recipes=home["book"].setdefault("recipes",{})
    for name in dishes(home):
        row=recipes.setdefault(name,{})
        if name in LESSONS:
            items,spices,source=LESSONS[name]
            row.setdefault("needs",dict(Counter(items.split())))
            row.setdefault("season",season(spices))
            row.setdefault("source",source)
        if name in ("红烧肉","六线鱼炖萝卜","萝卜炖肉"):
            row.setdefault("source","砂锅附赠")


def season(words):
    return ["食用油" if s=="油" else s for s in evidence.CONDIMENTS.findall(words)]


def learn(home,text,at):
    recipes=home["book"].setdefault("recipes",{})
    for m in FOUND.finditer(text):
        name=m["name"]
        amounts=[evidence.NEED.fullmatch(t.strip()) for t in m["needs"].split("、")]
        if not all(amounts):continue
        entry=recipes.setdefault(name,{})
        if entry.get("code") and entry.get("code")!=m["id"]:continue
        entry.setdefault("code",m["id"])
        entry.setdefault("needs",{v[1]:int(v[2])for v in amounts})
        entry.setdefault("season",season(m["season"]or ""))
        entry.setdefault("source","钓鱼" if "钓鱼" in text else "读书" if "读《" in text else "广播" if "广播" in text else "学菜")
        entry.setdefault("learned",at)
    if m:=re.search(r"菜谱：("+NAME+r"(?:、"+NAME+r")*)。记下来了，以后在家能做（(cook-[a-z-]+(?:、cook-[a-z-]+)*)）",text):
        names,ids=m[1].split("、"),m[2].split("、")
        if len(names)==len(ids):
            for name,ident in zip(names,ids):
                entry=recipes.setdefault(name,{})
                entry.setdefault("code",ident)
                entry.setdefault("source","随附菜谱")
                entry.setdefault("learned",at)


def spoken_at(day,clock,at):
    today=datetime.fromtimestamp(at,ZONE).date()
    try:
        if day in ("今天","昨天","前天"):
            day=(today-timedelta(days=("今天","昨天","前天").index(day))).isoformat()
        elif len(day)==5:
            year=today.year-int(day>today.strftime("%m-%d"))
            day=f"{year}-{day}"
        return datetime.fromisoformat(day+"T"+clock).replace(tzinfo=ZONE).timestamp()
    except (ValueError,OverflowError):
        return 0


def observe_people(home,raw,at,cutoff=0):
    lines=raw.splitlines()
    for first,quote in zip(lines,lines[1:]):
        who=PEER.fullmatch(first)
        if not who or not quote.startswith("> "):continue
        match=re.fullmatch(r"我(?:最|很|挺)?(喜欢|爱|不喜欢|不爱)吃("+NAME+r")[。！!~～]?",quote[2:].strip())
        if not match or match[2] not in dishes(home):continue
        said=spoken_at(who[3],who[4],at)
        if not cutoff<said<=at:continue
        label=who[1]+"#"+who[2]
        taste="不爱吃" if match[1].startswith("不") else "喜欢吃"
        prior=home["guests"].setdefault(label,{}).get(match[2])
        if prior and prior[1]>said:continue
        if prior and prior[1]==said and prior[0]!=taste:taste="待核实"
        home["guests"][label][match[2]]=[taste,said]


def layout(home,raw,at):
    place=re.search(r"^你在：(家(?: · [^\n·]{1,16})?)$",raw,re.M)
    if not place or not (h:=Home.read(raw,place[1])):return
    rows={}
    for code,item in h.foods().items():
        stale=h.stale_count(item)
        notes=" ".join(d[code].notes for d in (h.owned,h.ingredients,h.cold,h.cabinet,h.plates) if d and code in d)
        status=("待核实" if stale<0 else f"{stale}{item.unit}不新鲜" if stale else
                "快不新鲜" if evidence.URGENT.search(notes) else
                "已标新鲜" if re.search("还很新鲜|刚买|仍新鲜|新鲜的",notes) else "未标")
        places={}
        for label,items in (("冰箱",h.cold),("储物柜",h.cabinet)):
            if items and code in items:places[label]=items[code].count
        if item.carried():places["随身"]=item.carried()
        if not places and code in h.plates and "冰箱" in notes:places["冰箱"]=1
        if not places and "电饭煲" in notes:places["电饭煲"]=1
        if sum(places.values())>item.count:places={}
        rows[code]=dict(name=item.name.partition("（")[0],unit=item.unit,count=item.count,places=places,status=status)
    if rows or h.ingredients or h.cold is not None:
        home["storage"]=dict(at=at,free=h.fridge_free,rows=list(rows.values()))


def sales(text):
    # A bundle can include several species but there is only one settlement.
    line=re.sub(r"^好的[，。]\s*","",text.splitlines()[0]).strip() if text else ""
    match=SELL.match(line)
    if not match:return []
    quantities=Counter()
    for n,name in re.findall(r"(\d+)\s*条("+NAME+r")",match[1]):
        if not FISH.search(name):return []
        quantities[name]+=int(n)
    return [("卖鱼",name,n,"条",int(match[2])if i==0 else None,
             (dict(bundle="合售总额" if i==0 else "收入已并入同笔") if len(quantities)>1 else {}))
            for i,(name,n) in enumerate(quantities.items())]


def native_event(text,home):
    """One confirmed action, without treating starts or quoted conversations as outcomes."""
    if not text or text.startswith((">","[")):return
    line=re.sub(r"^好的[，。]\s*","",text.splitlines()[0]).strip()
    if m:=COOK.match(line):
        if meal_receipts.DISPUTED_COOK.search(line):return
        name=m[1]
        rating="特别好吃" if "做得特别好吃" in line else "好吃" if "做得好吃" in line else ""
        milestone=re.search(r"做了\s*(\d+)\s*锅，"+re.escape(name)+r"算(拿手|熟手)了",line)
        return "出锅",name,int(m[2]or 1),"份",None,dict(rating=rating,skill=milestone[2]if milestone else "",total=int(milestone[1])if milestone else 0)
    if line.startswith("钓鱼：") and (m:=CATCH.search(line)) and fishing_receipts.possible(line):
        return "钓获",m[2],int(m[1]),"条",None,{}
    if line.startswith("吃"):
        # Keep kitchen-specific completion variants, but never infer a meal from fullness.
        result=meal_receipts.outcome(re.sub(r"吃(?:好|光)了(?=[，,。！!]|$)","吃完了",line))
        if result and result[0]=="meal_finished":
            return "吃过",re.sub(r"^一[个份碗盘杯]","",result[1]),1,"次",None,{}
    if (m:=BUY.match(line)) and food(m[3],home):
        return "买菜",m[3],int(m[1]),m[2],int(m[4]),{}
    if sale:=sales(line):return sale[0]
    if (m:=GIFT.match(line)) and food(m[3],home):
        return "送出",m[3],int(m[1] or 1),m[2]or ("条" if FISH.search(m[3]) else "份"),None,dict(guest=m[4])
    if (m:=MOVE.match(line)) and food(m[3],home):
        kind={"放进了冰箱":"冷藏","放进了储物柜":"收纳"}.get(m[4],"丢弃")
        return kind,m[3],int(m[1]or 1),m[2]or "份",None,{}


def record(db,token,home,ts,entry,source):
    if not entry:return False
    kind,name,n,unit,amount,detail=entry
    if not n or n<0 or not re.fullmatch(NAME,name):return False
    if kind=="吃过" and db.execute("SELECT 1 FROM kitchen_events WHERE scope=? AND at=? AND kind=? AND name=?",
                                  (token,ts,kind,name)).fetchone():return False
    identity=hashlib.sha256(repr((source,ts,kind,name,n,amount)).encode()).hexdigest()
    if not db.execute("INSERT OR IGNORE INTO kitchen_events VALUES(?,?,?,?,?,?,?,?,?)",
                (token,identity,ts,kind,name,n,unit,amount,json.dumps(detail,ensure_ascii=False))).rowcount:return False
    activity={"出锅":"cooking","钓获":"fishing","吃过":"meal"}.get(kind)
    if activity and source=="notice":
        day=datetime.fromtimestamp(ts,ZONE).date().isoformat()
        moments=home.setdefault("moments",{})
        moment=day+"-"+activity
        if moment not in moments:
            moments[moment]=[ts,{"出锅":"做好了","钓获":"钓到了","吃过":"吃过"}[kind]+name]
    if kind=="出锅":
        recipe=home["cooked"].setdefault(name,dict(runs=0,servings=0,good=0,last=0))
        recipe["runs"]+=1
        recipe["servings"]+=n
        if detail["rating"]:recipe["good"]+=1
        if detail["skill"]:
            recipe["skill"]=detail["skill"]
            recipe["milestone"]=detail["total"]
        recipe["last"]=max(ts,recipe["last"])
        for ingredient,count in home["book"].get("recipes",{}).get(name,{}).get("needs",{}).items():
            if FISH.search(ingredient):
                record(db,token,home,ts,("入菜",ingredient,n*count,"条",None,dict(dish=name)),source)
    elif kind=="吃过":
        known=home["eaten"].setdefault(name,[0,0])
        known[:]=[known[0]+1,max(ts,known[1])]
    elif kind=="买菜" and ts>=home["choice_at"].get("buy",0):
        buy=home["buy"]
        if name in buy:
            if n>=buy[name]:buy.pop(name)
            else:buy[name]-=n
            home["choice_at"]["buy"]=ts
    if kind=="钓获" or (kind in ("入菜","冷藏","卖鱼","送出","丢弃") and FISH.search(name)):
        fish=home["catch"].setdefault(name,dict(total=0,at=0))
        if kind=="钓获":fish["total"]+=n
        if ts>=fish["at"]:fish.update(at=ts,kind=kind,qty=n)
    if kind=="出锅" and name in home["menu"] and ts>=home["choice_at"].get("menu",0):
        home["menu"].remove(name)
        home["choice_at"]["menu"]=ts
    if kind in ("入菜","送出","卖鱼","冷藏","丢弃") and ts>=home["choice_at"].get("fish",0):
        desired=home["fish"].get(name)
        if desired and (kind=="丢弃" or desired=={"入菜":"做菜","送出":"送人","卖鱼":"卖掉","冷藏":"冷藏"}.get(kind)):
            home["fish"].pop(name)
            home["choice_at"]["fish"]=ts
    evidence.invalidate(home["book"],ts)
    return True


def warm_start(db,token,home,root,binding,key,epoch,cutoff):
    """Only once, from the bound resident's native activity, after privacy boundaries."""
    directory=hashlib.sha256(json.dumps([binding,key],ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    folder=root/"heartbeat"/directory/"activity"
    if folder.resolve()!=folder or not folder.is_dir() or epoch!=0 or cutoff:return
    entries=[]
    for file in sorted(folder.glob("????-??-??.md")):
        if file.resolve()!=file or not re.fullmatch(r"\d{4}-\d\d-\d\d",file.stem):continue
        for line in file.read_text(encoding="utf8").splitlines():
            m=re.match(r"^- (\d\d:\d\d:\d\d) (.+)",line)
            if not m:continue
            try:at=datetime.fromisoformat(file.stem+"T"+m[1]).replace(tzinfo=ZONE).timestamp()
            except ValueError:continue
            raw=m[2]
            if at<=cutoff or at>time.time() or raw.startswith((">", "「")) or "#" in raw.split("：")[0]:continue
            if "以后在家能做" in raw and raw.startswith(("钓鱼：","旁边钓鱼的人","读《","听广播：","砂锅的盒子")):
                learn(home,raw,at)
            if sale:=sales(raw):
                entries.extend((at,part,"日记") for part in sale)
            elif entry:=native_event(raw,home):entries.append((at,entry,"日记"))
    # A shop receipt and an activity note about that same purchase count once.
    prices=root.parent/"dafeiyu_dialogue/food_actions.db"
    if prices.is_file() and prices.resolve()==prices:
        purchases=Counter()
        try:
            with closing(_connect_db(prices.as_uri()+"?mode=ro",uri=True,timeout=.8))as c:
                rows=c.execute("SELECT occurred,amount,note FROM expenses WHERE scope=? ORDER BY occurred",(token,))
                for when,amount,line in rows:
                    entry=native_event(line,home)
                    if not entry or entry[0]!="买菜" or entry[4]!=amount:continue
                    at=datetime.fromisoformat(when).replace(tzinfo=ZONE).timestamp()
                    if not cutoff<at<=time.time():continue
                    purchases[int(at//60),entry[1],entry[2],amount]+=1
                    entries.append((at,entry,"账单"))
        except (sqlite3.Error,ValueError,TypeError):
            LOG.info("[kitchen] unavailable=historical_expense")
        kept=[]
        for at,entry,source in entries:
            k=next(((int(at//60)-lag,entry[1],entry[2],entry[4]) for lag in (0,1,2)
                    if purchases[int(at//60)-lag,entry[1],entry[2],entry[4]]),None)
            if source=="日记" and entry[0]=="买菜" and k is not None:
                purchases[k]-=1
            else:kept.append((at,entry,source))
        entries=kept
    for index,(at,entry,source)in enumerate(sorted(entries,key=lambda x:x[0])):
        record(db,token,home,at,entry,source+str(index))


def repair_origin(db,token,home,root,binding,key,epoch,cutoff):
    """Reclassify the original projection. Keep the source ledgers and verified orders intact."""
    if epoch!=0 or cutoff:return
    rows=db.execute("SELECT identity,at,name,qty,amount FROM kitchen_events WHERE scope=? AND kind='买菜' ORDER BY at",(token,)).fetchall()
    # The old expense source has minute precision. Only match a seconds-precision
    # copy when the recorded shop receipt has the same product, amount and count.
    from_store=Counter((int(t//60),name,qty,amount) for _,t,name,qty,amount in rows if t%60==0)
    for ident,at,name,qty,amount in rows:
        if EXCLUDE.search(name):reason="非食材"
        elif at%60!=0:
            found=next(((int(at//60)-d,name,qty,amount) for d in (0,1,2)
                        if from_store[int(at//60)-d,name,qty,amount]),None)
            if not found:continue
            from_store[found]-=1
            reason="重复摘要"
        else:continue
        db.execute("UPDATE kitchen_events SET kind=? WHERE scope=? AND identity=? AND kind='买菜'",(reason,token,ident))
    digest=hashlib.sha256(json.dumps([binding,key],ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    directory=root/"heartbeat"/digest/"activity"
    if directory.resolve()!=directory or not directory.is_dir():return
    for path in sorted(directory.glob("????-??-??.md")):
        if path.resolve()!=path or not re.fullmatch(r"\d{4}-\d\d-\d\d",path.stem):continue
        for line in path.read_text(encoding="utf8").splitlines():
            m=re.match(r"^- (\d\d:\d\d:\d\d) ((?:好的[，。]\s*)?在海鲜排档卖.+)",line)
            if not m:continue
            at=datetime.fromisoformat(path.stem+"T"+m[1]).replace(tzinfo=ZONE).timestamp()
            if not cutoff<at<=time.time():continue
            for part in sales(m[2]):
                if not db.execute("SELECT 1 FROM kitchen_events WHERE scope=? AND kind='卖鱼' AND name=? AND qty=? AND at BETWEEN ? AND ?",
                                  (token,part[1],part[2],at-30,at+5)).fetchone():
                    record(db,token,home,at,part,"销售摘要")


def apply_choice(home,choice,at):
    if not isinstance(choice,dict):return
    names=dishes(home)
    supplies=set(home["book"].get("pantry",{}).get("stock",{}))
    for r in home["book"].get("recipes",{}).values():
        supplies.update(r.get("needs",{}))
        supplies.update(r.get("season",[]))
    for r in home["book"].get("available",{}).get("items",{}).values():supplies.update(r.get("missing",[]))
    for goods in home["book"].get("prices",{}).values():
        supplies.update(k for k in goods if food(k,home))
    for k,v in choice.items():
        if k not in ("menu","buy","fish","taste") or at<home["choice_at"].get(k,0):continue
        if k=="menu":
            if not isinstance(v,list) or not all(isinstance(x,str) and x in names for x in v):continue
            home[k]=list(v)
        elif not isinstance(v,dict):continue
        elif k=="buy":
            if not all(x in supplies and type(n)is int and n>0 for x,n in v.items()):continue
            home[k]=dict(v)
        else:
            for name,wish in v.items():
                if k=="taste":
                    if name not in names or wish not in TASTES:continue
                elif ((name not in home["catch"] and not (name in supplies and FISH.search(name)))
                      or wish not in ("留着","冷藏","做菜","送人","卖掉","再钓","再想想","放下")):continue
                if wish=="放下":home[k].pop(name,None)
                else:home[k][name]=wish
        home["choice_at"][k]=at


def menu_needs(book,menu,now):
    needs=Counter()
    unverified=[]
    spices=set()
    for name,qty in Counter(menu).items():
        recipe=book["recipes"].get(name,{})
        if not recipe.get("needs"):unverified.append(name)
        for item,count in recipe.get("needs",{}).items():needs[item]+=count*qty
        spices.update(recipe.get("season",()))
    current=evidence.current_pantry(book,now)
    unverified.extend(item for item in needs if item in current.get("unknown",()))
    return dict(need=dict(needs),missing=evidence.current_shortages(book,needs,now),
                unverified=unverified,spices=sorted(spices),at=now)


def prepare(home,now):
    """Run away from the QQ request. Values in the preview never execute a purchase."""
    enrich(home)
    book=home["book"]
    current=evidence.current_pantry(book,now)
    stock=current.get("stock",{})
    available=book.get("available",{}).get("items",{})
    recipes=book["recipes"]
    home["offers"]={}
    home["use_for"]={}
    seen=set()
    for name,r in recipes.items():
        for item in r.get("needs",{}):
            home["use_for"].setdefault(item,[]).append(name)
            seen.add(item)
        seen.update(r.get("season",()))
    for name in available:
        seen.update(available[name].get("missing",[]))
    for shop,items in book.get("prices",{}).items():
        for item,price in items.items():
            if item in seen or item in stock or item in home["buy"]:
                home["offers"].setdefault(item,{})[shop]=price
    # Advice only. A bought package isn't credited until observed in the total.
    estimate=home["estimate"]=menu_needs(book,home["menu"],now)
    estimate["comparison"]=planner.compare(book,{"list":[f"{k}×{n}" for k,n in home["buy"].items()]},
                                            estimate["missing"],{},now,now+1,book.get("wallet",{}).get("amount"))
    home["ready"]=[k for k,v in evidence.current_menu(book,now).items() if v.get("can",0)>0]
    home["urgent"]=sorted(set(current.get("urgent",()))|set(current.get("urgent_plates",())))
    home["recent"]=sorted(home["eaten"],key=lambda k:-home["eaten"][k][1])[:4]
    home["familiar"]=sorted(home["cooked"],key=lambda k:-home["cooked"][k]["runs"])[:5]


def table_tastes(home,rosters,offer,options):
    """Match only accepted IDs at the active meal time. Never join on a nickname."""
    result={}
    for plan in offer.get("plans",()):
        if plan.get("id") not in offer.get("hosting",{}):continue
        when=plan["opened"]
        roster=rosters.get(when,{})
        people=roster.get("_accepted",{})
        if not people or len(people)!=roster.get("已答应人数"):continue
        table={}
        for peer,name in people.items():
            latest={}
            for label,tastes in home["guests"].items():
                if label.rpartition("#")[2]!=peer:continue
                for dish,(taste,at) in tastes.items():
                    old=latest.get(dish)
                    if not old or at>old[1]:latest[dish]=(taste,at)
                    elif at==old[1] and taste!=old[0]:latest[dish]=("待核实",at)
            if not latest:continue
            known={dish:row[0] for dish,row in latest.items()}
            liked=sorted(d for d,t in known.items() if t=="喜欢吃" and d in options)
            person={"曾明确说过":known}
            if liked:person["喜欢且本次可做或有现成"]=liked
            table[name+"#"+peer]=person
        if table:result[plan["id"]]={"约定开饭":date(when),"已答应":table}
    return result


def dish_options(home,book,pan,menu):
    """Show the evidence for each option, without choosing or allocating shared stock."""
    plates=pan.get("plates",{})
    urgent=set(pan.get("urgent",()))
    result={}
    for name in sorted(set(plates)|set(menu)):
        count=menu.get(name,{}).get("can",0)
        if not count and not plates.get(name):continue
        row={}
        if count:
            row["单独最多可做"]=count
            expiring=urgent.intersection(book["recipes"][name]["needs"])
            if expiring:row["用到临期食材"]=sorted(expiring)
        if plates.get(name):
            row["现成盘数"]=plates[name]
            if name in pan.get("urgent_plates",()):row["有临期标记"]=True
        if name in home["taste"]:row["自记口味"]=home["taste"][name]
        if name in home["eaten"]:row["上次吃过"]=date(home["eaten"][name][1])
        result[name]=row
    return result


def suggestion(home,raw,text,auto,now,*,offer=None,rosters=None,stamp=None,pending_at=0):
    if not home:return
    book=home["book"]
    focus=set(home["menu"])
    direct=bool(TOPIC.search(text))
    if not auto and not direct and not any(k in text for k in book["recipes"]):return
    current=raw[:1600]
    fish=bool(re.search(r"鱼获|钓|卖鱼|送鱼|海鲜|鱼市",text+current))
    shop=bool(re.search(r"买菜|采购|菜市场|超市|露水集|买点|食材",text+current))
    near=any(0<=now-r["at"]<900 for r in home["catch"].values() if r["kind"]=="钓获")
    hosting=(offer or {}).get("hosting",{})
    relevant=direct or shop or fish or near or home["menu"] or home["buy"] or home["fish"] or hosting
    if auto and not (relevant or SIGNAL.search(text) or re.search(r"你在：家(?: · 厨房)?(?:\n|$)|很饿|有点饿|肚子饿|饿了|刚下班|^做好了：",current,re.M)):return
    # The queue writes later. Use a new kitchen view immediately without mutating the cache.
    if pending_at:
        book=dict(book)
        evidence.invalidate(book,pending_at)
    at=book.get("pantry",{}).get("at",0)
    if stamp and stamp>=at and re.search(r"^你在：家(?: · [^·\n]{1,16})?$",raw,re.M):
        preview=dict(book,recipes=dict(book["recipes"]))
        if evidence.capture(preview,raw,stamp):book=preview
    at=book.get("pantry",{}).get("at")
    pan=evidence.current_pantry(book,now)
    menu=evidence.current_menu(book,now)
    options=dish_options(home,book,pan,menu)
    tables=table_tastes(home,rosters or {},offer or {},options)
    urgent=sorted(set(pan.get("urgent",()))|set(pan.get("urgent_plates",())))
    fresh=bool(pan)
    packet={"说明":GUIDE,"上次盘点":date(at) if at else "待查","核实":("数量仅供参考，行动前看当前菜单" if fresh else "库存可能有变化，不能当作现在的数量，必要时看厨房或物品清单"),
            "本次可选（共用食材不叠加）":options,"最近吃过":home["recent"],"常做":home["familiar"],
            "她自己的口味":home["taste"],"想做":home["menu"],"想买件数":home["buy"],"鱼获打算":home["fish"]}
    if fresh:
        packet.update(上次可用份数=pan.get("stock",{}),包装余量待查=pan.get("unknown"),现成菜记录=pan.get("plates",{}))
    if urgent:packet["上次快不新鲜"]=urgent
    if tables:packet["按饭约核实的口味"]=tables
    if not hosting and home["guests"] and re.search("请客|招待|口味|邀请|爱吃",text):
        packet["鱼友曾说过的口味（不代表赴约）"]={k:{n:x[0]for n,x in v.items()}for k,v in home["guests"].items()}
    if hosting or "请客" in text:packet["招待"]="结合你对鱼友的感受和已有约定，想请谁、做什么由你。未收到答复不算赴约。"
    if fish or near or home["fish"]:
        packet["近期鱼获去向"]={k:[date(r["at"]),r["kind"],r["qty"]]for k,r in home["catch"].items()}
        packet["鱼能做的菜"]={k:n for k,n in home["use_for"].items()if FISH.search(k)}
        for key in home["catch"]:
            if key in pan.get("stock",{}) or key in text or now-home["catch"][key]["at"]<900:
                focus.update(home["use_for"].get(key,[]))
    focus.update(k for k in book["recipes"] if k in text)
    focus.update(k for item in urgent for k in home["use_for"].get(item,[]) if k in options)
    if direct or "厨房" in raw[:120] or "菜谱" in text or home["menu"] or shop:
        packet["会做但上次有缺项"]={k:v.get("missing")or v.get("tool")for k,v in menu.items()if "can" not in v}
    if focus:
        packet["菜谱"]={k:[r.get("needs"),r.get("season"),r.get("tool"),r.get("minutes")]for k,r in book["recipes"].items()if k in focus}
        packet["菜谱列"]="食材份数、调料、厨具、分钟；空值待核实"
    if home["menu"] or home["buy"]:
        est=home["estimate"] if book is home["book"] else menu_needs(book,home["menu"],now)
        packet["菜单总需"]=est["need"]
        packet["另查调料"]=est["spices"]
        packet["用量待查"]=est["unverified"]
        if fresh:
            packet["按盘点尚缺"]=est["missing"]
            if est.get("comparison"):packet["买菜试算非决定"]=est["comparison"]
    if shop or home["buy"]:
        packet["上次看到的贝壳"]=book.get("wallet",{}).get("amount")
        packet["店铺营业记录"]={k:v.get("hours")for k,v in book.get("hours",{}).items()}
        packet["部分历史报价，件价和每件份数"]={k:{s:[p["price"],p["pack"],date(p["at"])]for s,p in shops.items() if not p["sold"]}
            for k,shops in home["offers"].items() if k in text or k in home["buy"] or k in home["estimate"]["need"] or not pan.get("stock",{}).get(k)}
    return {k:v for k,v in packet.items() if v or v==0}


def identity(state):
    binding=state.get("binding") or {}
    return binding.get("umo"),state.get("key_hash")


def eligible(plugin,event):
    return (plugin.follow_scope(event) and plugin.watch_key_matches()
            and not plugin.store.data.get("paused") and not any(event.get_extra(flag)for flag in
            ("fishworld_manual_test","fishworld_manual_wake","dafeiyu_resuming_private_chat",
             "dafeiyu_semantic_forgetting","dafeiyu_public_privacy","cron_job","cron_payload"))
            and type(event.get_extra("dafeiyu_context_epoch"))is int)


def permission(folder):
    path=folder.parent/"dafeiyu_dialogue/learning.db"
    if not path.is_file() or path.resolve()!=path:return None,None
    with closing(_connect_db(path.as_uri()+"?mode=ro",uri=True,timeout=2))as db:
        epoch=db.execute("SELECT epoch FROM context_privacy_clock WHERE id=1").fetchone()
        cutoff=db.execute("SELECT coalesce(max(at),0) FROM privacy_barriers WHERE platform=?",("dafeiyu-qq",)).fetchone()[0]
    return (epoch[0]if epoch else None),cutoff


def remember_view(home,raw,at,cutoff=0):
    book=home["book"]
    old=book.get("recipes",{}).copy()
    if not evidence.capture(book,raw,at):return
    for name,row in old.items():
        if name in book["recipes"]:book["recipes"][name]={**row,**book["recipes"][name]}
    if at>=home.get("storage",{}).get("at",0):layout(home,raw,at)
    observe_people(home,raw,at,cutoff)


def fresh_home(initial):
    return dict(book=copy.deepcopy(initial),menu=[],buy={},fish={},taste={},choice_at={},
                guests={},catch={},cooked={},eaten={},storage={})


def compute(folder,binding,key,initial,expected,items):
    """A single writer serializes batches. No database work on a message handler."""
    epoch,cutoff=permission(folder)
    if epoch is None or (expected is not None and epoch!=expected):return
    owner=binding["umo"]
    token=hashlib.sha256(repr((owner,key,epoch)).encode()).hexdigest()
    path=folder/"kitchen.db"
    if path.resolve()!=path:raise ValueError("kitchen path")
    with closing(_connect_db(path,timeout=3))as db,db:
        path.chmod(0o600)
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT payload FROM kitchen_home WHERE scope=? AND epoch=?",(token,epoch)).fetchone()
        if row:
            home=json.loads(row[0])
        else:
            home=fresh_home(initial if initial.get("scope")==token else {})
            enrich(home)
            warm_start(db,token,home,folder,binding,key,epoch,cutoff)
        if not home.get("ledger_v2"):
            if row:repair_origin(db,token,home,folder,binding,key,epoch,cutoff)
            home["ledger_v2"]=True
        for kind,at,value,code in items:
            if at<=cutoff:continue
            if kind=="view":
                remember_view(home,value,at,cutoff)
            elif kind=="find":
                evidence.find(home["book"],value,at)
            elif kind=="choice":
                apply_choice(home,value,at)
            elif kind in ("notice","action"):
                if "以后在家能做" in value:
                    learn(home,value.splitlines()[0],at)
                if kind=="action":
                    evidence.receipt_delta(home["book"],"world_do",{"id":code},value,at)
                    observe_people(home,value,at,cutoff)
                if sale:=sales(value):
                    for part in sale:record(db,token,home,at,part,kind)
                    continue
                entry=native_event(value,home)
                if entry:record(db,token,home,at,entry,kind)
                elif kind=="notice" and meal_receipts.outcome(value):
                    evidence.invalidate(home["book"],at)
                elif kind=="action" and code.startswith(("carry-","leave-","fridge-","throw-","cook-","eat-","pick-","sell-","give-")):
                    evidence.invalidate(home["book"],at)
        home["epoch"]=epoch
        prepare(home,time.time())
        serialized=json.dumps(home,ensure_ascii=False,allow_nan=False,separators=(",",":"))
        if permission(folder)!=(epoch,cutoff):raise PermissionError("kitchen scope changed")
        db.execute("INSERT OR REPLACE INTO kitchen_home VALUES (?,?,?,?)",(token,epoch,time.time(),serialized))
        if not row:LOG.info("[kitchen] recipes=%d meals=%d catches=%d",
                len(dishes(home)),sum(x["runs"]for x in home["cooked"].values()),sum(x["total"]for x in home["catch"].values()))
    return token,home


class Kitchen:
    def __init__(self,plugin):
        self.plugin=plugin
        self.queue=asyncio.Queue()
        self.cache=None
        self.job=None
        self.pending_at=0
        self.closed=False

    def push(self,items,expected=None):
        p=self.plugin
        if self.closed or not p.store or p.storage_error or not p.watch_key_matches():return
        s=p.store.data
        origin,key=identity(s)
        binding=s.get("binding")or {}
        if not origin or not key or binding.get("group_id") or not origin.startswith("dafeiyu-qq:FriendMessage:"):return
        # A live kitchen view may already be newer than a receipt waiting on SQLite.
        for kind,at,_,_ in items:
            if kind in ("view","action","notice"):self.pending_at=max(self.pending_at,at)
        self.queue.put_nowait(((origin,key),expected,items))
        if not self.job or self.job.done():self.job=asyncio.create_task(self.drain())

    async def drain(self):
        while not self.queue.empty():
            pair,epoch,items=self.queue.get_nowait()
            try:
                p=self.plugin
                state=p.store.data
                if pair!=identity(state) or not p.watch_key_matches():continue
                initial=state.get(evidence.FIELD) or {}
                seed=copy.deepcopy(initial) if not self.cache or self.cache[0]!=initial.get("scope") else {}
                for attempt in range(3):
                    try:
                        value=await asyncio.to_thread(compute,p.path.parent,dict(state["binding"]),pair[1],seed,epoch,items)
                        break
                    except sqlite3.OperationalError:
                        if attempt==2:raise
                        await asyncio.sleep(.25)
                if value and identity(p.store.data)==pair:self.cache=value
            except Exception as error:
                LOG.warning("[kitchen] record=%s",type(error).__name__)
            finally:self.queue.task_done()
        self.pending_at=0

    async def close(self):
        self.closed=True
        if self.job:await self.job

    def notices(self,payload,now):
        rows=[]
        for item in payload.get("items",[]):
            if item.get("from")is not None or item.get("kind")!="done":continue
            at=item.get("t")
            line=item.get("text","")
            if type(at)is not int or not 1e12<at<=(now+5)*1000:continue
            if line.startswith(("钓鱼：","做好了：","做饭：","吃","读《","听广播：")) or "以后在家能做" in line:
                rows.append(("notice",at/1000,line,""))
        if rows:self.push(rows)

    def tool(self,event,name,args,raw):
        if name not in ("world_now","world_do","world_find","world_say") or not raw or not eligible(self.plugin,event):return
        if name=="world_say":
            if not args.get("give") or not GIFT.match(re.sub(r"^好的[，。]\s*","",raw)):return
            name="world_do"
        if name=="world_do":
            action=str(args.get("id",""))
            if (not action.startswith(("fridge-","throw-","leave-","carry-","cook-","eat-","pick-","sell-","give-","take-"))
                    and not re.search(r"鱼获|以后在家能做|你买了|你卖|送给了|你把|喜欢吃|爱吃|收获了|上菜",raw)):return
        elif name=="world_find" and not re.search("超市|露水集|菜市场|菜场|杂货铺",raw):return
        elif name=="world_now" and not relevant_view(raw):return
        if raw.startswith(("[E_",">")):return
        self.push([({"world_now":"view","world_find":"find","world_do":"action"}[name],
                    time.time(),raw,str(args.get("id","")))],event.get_extra("dafeiyu_context_epoch"))

    def enrich_shared(self,rows,day,state):
        if not self.cache or self.cache[0]!=evidence.scope(state,self.cache[1].get("epoch")):return
        for row in rows:
            moment=self.cache[1].get("moments",{}).get(day+"-"+row.get("activity",""))
            if moment and moment[0]==row["at"]:
                row["note"]=moment[1]

    def offer(self,event,raw,auto,now,stamp,offer):
        p=self.plugin
        if not eligible(p,event):return
        epoch=event.get_extra("dafeiyu_context_epoch")
        token=evidence.scope(p.store.data,epoch)
        pending_at=self.pending_at
        if raw and relevant_view(raw):self.push([("view",stamp,raw,"")],epoch)
        if not self.cache or self.cache[0]!=token:
            self.cache=None
            self.push([],epoch)
            return
        home=self.cache[1]
        words=str(getattr(event,"message_str","")or "")
        if auto:
            words=" ".join([str((p.store.data.get("world_intention")or {}).get("next","")),
                           *[str(v.get("title")or "")for v in offer.get("plans",())]])
        packet=suggestion(home,raw,words,auto,now,offer=offer,rosters=event.get_extra("fishworld_meal_rosters"),
                          stamp=stamp,pending_at=pending_at)
        if packet:
            offer["kitchen"]=(token,epoch,now)
            LOG.info("[kitchen] context=%s recipes=%d", "world" if auto else "private",len(home["book"]["recipes"]))
            return packet

    def decide(self,event,offer,change):
        if not offer.get("kitchen") or not isinstance(change,dict) or not eligible(self.plugin,event):return
        choice=change.get("kitchen")
        token,epoch,stamp=offer["kitchen"]
        if (isinstance(choice,dict) and token==evidence.scope(self.plugin.store.data,event.get_extra("dafeiyu_context_epoch"))
                and event.get_extra("fishworld_intent_eligible") and not event.get_extra("dafeiyu_envelope_repaired")):
            self.push([("choice",stamp,copy.deepcopy(choice),"")],epoch)
            LOG.info("[kitchen] decision=received")


def relevant_view(raw):
    return bool(re.search(r"^你在：(?:家(?: · .+)?|[^。\n]{0,18}(?:超市|菜市场|菜场|露水集|杂货铺).*)$|^> 我(?:最|很|挺)?(?:不?喜欢|不?爱)吃",raw,re.M))
