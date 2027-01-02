"""Advisory calculations only. A scenario is not a tool request or a selected menu."""
from datetime import datetime
import hashlib
import json
import math
import re

from . import meal_evidence as evidence
from dafeiyu.world.shared_actions import summary as purchases

MAIN = re.compile(r"米饭|盖饭|炒饭|拌饭|杂粮饭|粥$|馒头|窝头|汤面|拌面|面条|挂面|面汤|饺子|馄饨|包子")
QUANTITY = re.compile(r"(.+?)\s*[×x*]\s*(\d+)\s*(?:份|盘)?")
UNITS = ("主食","菜")


def local(t):
    return datetime.fromtimestamp(t,evidence.ZONE)


def clock(t):
    return local(t).strftime("%m-%d %H:%M")


def parse_item(item):
    m=QUANTITY.fullmatch(item.strip())
    return (m[1].strip(),int(m[2])) if m else (item.strip(),None)


def decisions(change,prior,updates):
    """Do not erase her chosen quantities on a reminder-only update."""
    menu=[parse_item(w) for w in updates.get("menu",prior.get("menu",()))]
    names={name for name,_ in menu}
    chosen={k:v for k,v in prior.get("portions",{}).items() if k in names}
    if "menu" in updates:
        chosen.update({k:n for k,n in menu if n is not None})
    values=change.get("portions")
    if isinstance(values,dict):
        for k,n in values.items():
            if k not in names:continue
            if n is None:chosen.pop(k,None)
            elif type(n) is int and n>=0:chosen[k]=n
    if chosen!=prior.get("portions",{}):updates["portions"]=chosen
    goals=change.get("per_person")
    if isinstance(goals,dict):
        custom=dict(prior.get("per_person",{}))
        for k,n in goals.items():
            if k not in UNITS:continue
            if n is None:custom.pop(k,None)
            elif type(n) in (float,int) and math.isfinite(n) and n>=0:custom[k]=n
        if custom!=prior.get("per_person",{}):updates["per_person"]=custom
    if "shop_at" in change:
        from .plans import parse_time
        value=change["shop_at"]
        updates["shop_at"]=parse_time(value) if value else None


def servings(m,people):
    """A coverage reference, not an assertion about how full a fish will be."""
    groups={k:[]for k in UNITS}
    fixed={}
    for item in m.get("menu",()):
        name,num=parse_item(item)
        kind="主食" if MAIN.search(name) else "菜"
        if name not in groups[kind]:groups[kind].append(name)
        n=m.get("portions",{}).get(name,num)
        if n is not None:fixed[name]=n
    reference={}
    coverage={}
    for kind,names in groups.items():
        chosen=sum(fixed.get(name,0) for name in names)
        unspecified=[n for n in names if n not in fixed]
        row={"自定合计":chosen}
        if people is not None:
            goal=math.ceil(people*m.get("per_person",{}).get(kind,1))
            missing=max(0,goal-chosen)
            row.update(参考份数=goal,与自定差额=goal-chosen)
            if unspecified and missing:
                # Round up for a transparent comparison; do not save the calculation.
                each=math.ceil(missing/len(unspecified))
                reference.update({name:each for name in unspecified})
        if unspecified:row["份数未定"]=unspecified
        coverage[kind]=row
    return fixed,reference,coverage


def demands(book,portions,now=None):
    if now is None:now=datetime.now(evidence.ZONE).timestamp()
    stock=book.get("pantry",{})
    kitchen=evidence.current_menu(book,now)
    fresh=bool(evidence.current_pantry(book,now))
    needs={}
    partial={}
    pending={}
    seasoning=set()
    known={}
    vessels={}
    remaining={}
    for name,num in portions.items():
        if not num:continue
        count=max(0,num-(stock.get("plates",{}).get(name,0) if fresh else 0))
        if count==0:continue
        remaining[name]=count
        recipe=book.get("recipes",{}).get(name,{})
        constraints=kitchen.get(name,{})
        if "tool" in constraints:vessels[name]=constraints["tool"]
        if "can" in constraints:known[name]=constraints["can"]
        for item in constraints.get("missing",()):partial.setdefault(item,[]).append(name)
        if not recipe.get("needs"):
            pending[name]=count
            continue
        for item,qty in recipe["needs"].items():
            needs[item]=needs.get(item,0)+qty*count
        seasoning.update(recipe.get("season",()))
    unknown=set(stock.get("unknown",())) if fresh else set()
    shopping=evidence.current_shortages(book,needs,now)
    report={}
    if stock:report["上次厨房核对"]=clock(stock["at"])
    if fresh:
        report["抵扣过的现成菜"]={k:portions[k]-remaining.get(k,0) for k in portions
                                     if portions[k]>remaining.get(k,0)}
        urgent=set(stock.get("urgent",())).intersection(needs)
        urgent.update(set(stock.get("urgent_plates",())).intersection(report["抵扣过的现成菜"]))
        if urgent:report["有临期标记，开饭前再核对"]=sorted(urgent)
        if stock.get("increase"):
            report["库存已增加（已计入，不另加）"]=stock["increase"]
            report["增量核实时间"]=clock(stock.get("increased_at",stock["at"]))
    else:
        report["库存状态"]="库存未核实或已变化，先复核再购买"
        if stock and local(now).date()!=local(stock["at"]).date():
            report["跨日复核"]="未抵扣上次的食材和现成菜，当天再看数量和新鲜度"
    if needs:report["已知菜谱合计用量"]=needs
    if shopping:report["按库存尚缺（食材份数）"]=shopping
    if pending:report["每份用量待查的菜"]=pending
    if partial:report["城市列出的缺料与对应菜"]=partial
    if vessels:report["缺少厨具"]=vessels
    if known:report["逐道单独最多可做（不能重复占用食材）"]=known
    if seasoning:report["另核对调料"]=sorted(seasoning)
    if unknown.intersection(needs):report["包装余量待查"]=sorted(unknown.intersection(needs))
    return remaining,shopping,partial,report


def batches(recipes,remaining,arrival):
    """Shared burner, independent cooker and board. Unknown durations are never zero."""
    lanes={}
    missing=[]
    for name,qty in remaining.items():
        r=recipes.get(name,{})
        if not r.get("tool") or not r.get("batch"):
            missing.append(name)
            continue
        resource=r["tool"] if r["tool"] in ("案板","电饭煲") else "灶台"
        batches,last=divmod(qty,r["batch"])
        runs=batches+int(bool(last))
        mins=r.get("minutes")
        record=dict(菜=name,需做份数=qty,每次最多=r["batch"],批次=runs,末批份数=last or r["batch"])
        if mins:record.update(一份分钟=mins,排期估计分钟=mins*runs)
        else:missing.append(name)
        lanes.setdefault(resource,[]).append(record)
    critical=0
    for tasks in lanes.values():
        total=sum(row.get("排期估计分钟",0) for row in tasks)
        critical=max(total,critical)
        cursor=arrival-60*total
        for row in tasks:
            if "排期估计分钟" not in row:continue
            row["参考开始"]=clock(cursor)
            cursor+=60*row["排期估计分钟"]
    result={}
    if lanes:
        result["可并行，同一栏依次"]=lanes
        result["已知批次估时分钟"]=critical
        result["口径"]="用一份耗时逐批倒推；多份炒菜可能更久。未计未知菜和换锅，按实际完工调整。"
    if missing:result["缺少容量或耗时"]=missing
    return result


def is_open(hours,when):
    if not hours or len(hours)!=2:return None
    cur=local(when).strftime("%H:%M")
    a,b=hours
    if a==b:return None
    return a<=cur<b if a<b else cur>=a or cur<b


def compare(book,m,need,partial,now,arrival,cash,materials=None):
    """Compare exactly priced lines and selected quantities. Never assume the rest is free."""
    entries={}
    guessed=set()
    for word in m.get("list",()):
        name,n=parse_item(word)
        if n==0:continue
        if n is None:guessed.add(name)
        entries[name]=entries.get(name,0)+(n if n is not None else 1)
    # The list describes packages to buy, whereas recipe deficits already
    # account for the latest kitchen inventory. Do not subtract receipts twice.
    paid=purchases(book,m)
    for name in paid.keys() & entries.keys():
        entries[name]=max(0,entries[name]-paid[name])
        if entries[name]==0:
            entries.pop(name)
            guessed.discard(name)
    build=dict(entries)
    # Keep a personal shopping list separate from a re-priced meal scenario.
    # Don't discount duplicate ingredients when even one recipe is unresolved.
    reductions={}
    if materials and not pending_costs(materials):
        for name in materials.get("已知菜谱合计用量",{}):
            pack=evidence.package_size(book,name)
            if not pack or name not in entries:continue
            required=math.ceil(need.get(name,0)/pack)
            if required<entries[name]:
                reductions[name]=[entries[name],required]
                if required:build[name]=required
                else:build.pop(name)
                guessed.discard(name)
    for name,n in need.items():
        size=evidence.package_size(book,name)
        if size:build[name]=max(build.get(name,0),math.ceil(n/size))
    for name,recipes in partial.items():
        if name not in build:
            build[name]=1
            guessed.add(name)
        if name in guessed:
            size=evidence.package_size(book,name)
            if size:build[name]=max(build[name],math.ceil(len(recipes)/size))
    if not build and not need and not reductions:return {}
    when=m.get("shop_at") or now
    if not now<=when<arrival:when=now
    stores=set(book.get("hours",{}))|set(book.get("prices",{}))
    best={}
    unknown=set(build)|set(need)
    comparison={}
    for shop in sorted(stores):
        hours=book.get("hours",{}).get(shop,{}).get("hours")
        status=is_open(hours,when)
        prices=book.get("prices",{}).get(shop,{})
        at=book.get("closing",{}).get(shop)
        label="–".join(hours) if hours else ("当日营业到"+at["until"] if at and local(at["at"]).date()==local(when).date() else "待查")
        row={"营业参考":label}
        if status is not None:row["对应时间在营业时段内"]=status
        lines={}
        sold=[]
        subtotal=0
        dates=set()
        for name in sorted(set(build)|set(need)):
            if not (quote:=prices.get(name)):continue
            if quote["sold"]:
                sold.append(name)
                continue
            n=max(build.get(name,0),math.ceil(need.get(name,0)/quote["pack"]))
            if n<=0:continue
            p=quote["price"]
            dates.add(clock(quote["at"])[:5])
            lines[name]=[p,n]
            subtotal+=p*n
            unknown.discard(name)
            if status is not False and (name not in best or best[name][0]>p*n):
                best[name]=(p*n,shop,n)
        if lines:
            row.update(单价和试算件数=lines,已核价小计=subtotal,记录日期=sorted(dates))
        if sold:row["曾售罄"]=sold
        if lines or hours or sold:comparison[shop]=row
    result={"比较时点":clock(when),"商店":comparison,
            "口径":"标价和历史购买价仅作参考，逐项比较，不含路费。缺价不等于免费；出门前核对货架、路线和到店时间。"}
    if reductions:result["按这餐缺口可少买（原件数、试算件数，未改清单）"]=reductions
    if guessed:result["未定数量按件试算"]=sorted(guessed)
    if unknown:result["尚无单价"]=sorted(unknown)
    unpriced=set(need)|set(build)
    unpriced.difference_update(best)
    if unpriced-unknown:result["该时段未找到可比价格"]=sorted(unpriced-unknown)
    if best:
        total=sum(v[0] for v in best.values())
        result["分店参考（店、件数）"]={k:[v[1],v[2]]for k,v in best.items()}
        result["已核价部分合计"]=total
        if cash is not None:
            result["按现有钱包扣除已核价部分后"]=cash-total
            if total>cash:result["缺口贝"]=total-cash
    if need:
        small=[]
        for name,n in need.items():
            pack=evidence.package_size(book,name)
            if name not in entries or pack and name not in guessed and entries[name]*pack<n:small.append(name)
        if small:result["现有清单未覆盖或数量不足"]=sorted(small)
    return result


def calculate(book,m,roster,now,arrival,cash=None):
    count=roster.get("已答应人数") if isinstance(roster,dict) else None
    people=count+1 if type(count)is int and count>=0 else None
    fixed,scenario,coverage=servings(m,people)
    portions={**fixed,**scenario}
    remaining,need,partial,materials=demands(book,portions,now)
    timeline=batches(book.get("recipes",{}),remaining,arrival)
    known=timeline.get("已知批次估时分钟",0)
    previous=m.get("guests")
    note={"份量核对":coverage,"依据":"按已答应人数加自己，未设目标时每人一份主食和一份菜作比较，不承诺一定吃饱。"}
    if people is None:note["来客"]="人数还未核实，不按发出邀请数估算"
    elif previous is not None and previous!=count:note["用餐人数变化"]=count-previous
    if fixed:note["自定份数"]=fixed
    if scenario:note["未定部分的试算（未写入决定）"]=scenario
    if bought:=purchases(book,m):
        note["本餐清单已有付款（件数，已从拟购量扣除）"]=bought
    if materials:note["用料核对"]=materials
    if timeline:note["分锅参考"]=timeline
    if known:
        lead=max(known,m.get("cooking",0))+m.get("travel",0)+m.get("shopping",0)
        note["倒推准备参考"]=clock(arrival-60*lead)
        note["含已填路程购物和较长做饭估时的分钟"]=lead
    prices=compare(book,m,need,partial,now,arrival,cash,materials)
    if prices:note["采购比较"]=prices
    problems=[]
    if "缺口贝"in prices:problems.append("仅核价部分已经超出钱包，考虑不同店、份量、菜单或现有替代品")
    if prices.get("尚无单价") or prices.get("该时段未找到可比价格") or pending_costs(materials):
        problems.append("未查全，不要判断总价已够；有些货要去别的市场确认")
    if timeline.get("缺少容量或耗时"):problems.append("请留意灶台冲突，未计入的菜需要另留时间")
    if known>m.get("cooking",known) or known*60>arrival-now>0:
        problems.append("已知批次可能超出原先时间，做饭进度看实际回执")
    if problems:note["重新考虑"]=problems
    return note


def pending_costs(materials):
    return any(k in materials for k in ("每份用量待查的菜","包装余量待查","库存状态","缺少厨具","跨日复核"))


def signature(note):
    """A repeated observation on the same terms should not repeat the whole table."""
    content=dict(note)
    for section,timekey in (("采购比较","比较时点"),("用料核对","上次厨房核对")):
        if section in content:
            content[section]={k:v for k,v in content[section].items() if k!=timekey}
    return hashlib.sha256(json.dumps(content,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def brief(note):
    result={k:note[k] for k in ("份量核对","自定份数","倒推准备参考","重新考虑","本餐清单已有付款（件数，已从拟购量扣除）") if k in note}
    for section,keys in (("采购比较",("已核价部分合计","按现有钱包扣除已核价部分后","尚无单价","缺口贝")),
                         ("用料核对",("按库存尚缺（食材份数）","跨日复核","库存状态","有临期标记，开饭前再核对")),
                         ("分锅参考",("已知批次估时分钟",))):
        data={k:v for k,v in note.get(section,{}).items() if k in keys}
        if data:result[section]=data
    result["说明"]="与上轮试算相同，只作参考，份数和开工时间由你决定。"
    return result
