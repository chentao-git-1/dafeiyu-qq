"""Optional FishWorld dinner planning. No commerce, message or action calls here."""
from datetime import datetime
import math
import re

from .core import BEIJING
from . import meal_evidence, meal_planner
from dafeiyu.world.action_checks import Options, wallet
from dafeiyu.world.current_activity import ActivityView, clock_at
from dafeiyu.world.home_storage import Home

KEY = "dinner_preparation"
SLOTS = ("travel", "shopping", "cooking")
HOST = re.compile(r"乔迁(?:宴|饭)|暖房(?:宴|饭)|家宴|请(?:朋友|鱼友|大家|客人|.{1,15})来.{0,12}(?:吃|聚餐)|"
                  r"(?:来|到|在)(?:新家|我家|家里|家中).{0,16}(?:请客|聚餐|吃饭|吃顿饭|招待)|"
                  r"(?:请客|招待|聚餐).{0,14}(?:自己家|家里|新家|我家)")
AWAY = re.compile(r"去.{0,12}(?:家赴|家里赴|家吃|家蹭|家做客|家参加|吃.{0,8}乔迁)|去赴宴|受邀|参加.{0,12}(?:乔迁|家宴)|取消聚餐")
NOTE = (
    "这是你在鱼世界请客的安排。名单按同一餐的确切答复更新，含自己估份量；带菜的口头约定不算到货。"
    "先看冰箱、食材、可做的菜和贝数，缺资料可用 world_now(full=true) 或 world_profile 核对。"
    "按路程、店价、菜谱耗时倒推，自己决定去哪买、花多少、做几道、何时动手或改约。"
    "工作、行程、人数或库存有变化时重算，临近开饭考虑回家、看门铃迎客。时间提示不要求执行。"
    "库存不足、钱不够或时间紧可以换菜、调整份数或者商量变动；只有现场看到、收到或送达的才当作事实。"
    "按实际回执核对，计划不代表买到、做好或客人已到；只涉及鱼世界，不使用现实点餐。"
    "需要时可用同一轮顶层 fishworld_plan 记下自己的选择，op 填 prepare，id 填这项安排的 id。"
    "可选 menu（菜名数组）、list（采购清单数组，可写成菜名×数量）、travel、shopping、cooking（各自剩余分钟估计，路程含往返）、"
    "review_at（你想再看一眼的未来北京时间 YYYY-MM-DD HH:MM，留空撤销该提醒）。"
    "也能按自己想法写 portions（菜名到总份数的对象）、per_person（主食、菜各自的人均参考份数），"
    "shop_at 是你预想的到店时间，格式同 review_at。试算从不替你决定份数、菜单、采购或开火。"
    "客人的承诺不直接扣货，真正收到后以最新自家食材和成品为准。库存和价格注明的时间要看清，先核实缺的再拿主意。"
    "只改自己想改的项，随时可改主意。要改聚餐本身仍用 save 或 clear。"
)


def is_meal(plan):
    if not isinstance(plan,dict) or plan.get("event") is not None:return False
    text=str(plan.get("title",""))+" "+str(plan.get("intent",""))
    return bool(HOST.search(text) and not AWAY.search(text))


def stamp(t):
    return datetime.fromtimestamp(t, BEIJING).strftime("%Y-%m-%d %H:%M")


def active(state, now):
    return [p for p in state.get("world_plans",()) if is_meal(p) and p["until"]>now]


def memo(state,plan):
    data=state.get(KEY) or {}
    item=data.get(plan["id"]) if isinstance(data,dict) else None
    if (not isinstance(item,dict) or item.get("created")!=plan["created"]
            or item.get("opened")!=plan["opened"]):
        return {}
    return item


def prune(state):
    records={p["id"]:m for p in state.get("world_plans",()) if is_meal(p) and (m:=memo(state,p))}
    if records:state[KEY]=records
    else:state.pop(KEY,None)


def normalize(state,now):
    """Legacy code picked an arbitrary minute within a meal window."""
    changed=False
    for p in active(state,now):
        if p["due"]!=p["opened"]:
            p["due"]=p["opened"]
            changed=True
    prune(state)
    return changed


def pending(state):
    # Keep the host's current event available until the end of the window even
    # after its opening reminder, without waking the model again for it.
    return [p for p in state.get("world_plans",()) if not (is_meal(p) and memo(state,p).get("opened_seen"))]


def update(state,plan,values):
    fields=dict(memo(state,plan),created=plan["created"],opened=plan["opened"])
    fields.update(values)
    state.setdefault(KEY,{})[plan["id"]]=fields


def consumed(state,plans):
    remove=set()
    current={p["id"]:p for p in state["world_plans"]}
    for p in plans:
        if current.get(p["id"])!=p:continue
        if is_meal(p):
            update(state,p,{"opened_seen":True})
        else:
            remove.add(p["id"])
    return remove


def minutes(m):
    return {k:m[k] for k in SLOTS if type(m.get(k)) is int and m[k]>=0}


def due_reviews(state, now):
    """Soft planning cues. None of these times gates or authorizes an action."""
    result={}
    for p in active(state,now):
        m=memo(state,p)
        chosen=m.get("review_at")
        if chosen:
            if chosen<=now:result[p["id"]]="自己选的复看时间"
            continue
        left=(p["opened"]-now)/60
        if left<=0:continue
        estimates=minutes(m)
        # With no estimate, offer a planning opportunity on the event day.
        # Timings for actual purchases and cooking are always hers.
        # Fallback lead is only a chance to review. A chosen review takes precedence.
        fallback=45+10*m.get("guests",0)
        if not m.get("day_seen") and stamp(now)[:10]==stamp(p["opened"])[:10]:
            result[p["id"]]="今天有客人，可以安排准备"
        elif not m.get("prep_seen") and left<=max(sum(estimates.values()),fallback if len(estimates)<3 else 0):
            result[p["id"]]="核对余下时间与准备进度"
        elif not m.get("welcome_seen") and left<=max(estimates.get("travel",0),10):
            result[p["id"]]="看看返家、开门和接待"
    return result


def deadlines(state,now):
    return [t for p in active(state,now) if (t:=memo(state,p).get("review_at")) and now<=t<p["until"]]


def observed(raw,now):
    """Only parse the existing verified native overview. Unknown is not zero."""
    view=ActivityView()
    if not raw or not view.snapshot(raw,now):return {}
    facts={"地点":view.place,"当前活动":list(view.running)}
    finishes=[v for v in view.running.values() if v and v>now]
    for s in raw.partition("\n\n")[0].splitlines():
        if not s.startswith(("你在：","在做：","同时：")):continue
        for m in re.finditer(r"(\d\d:\d\d)\s*(?:下班|到达|到家|做好|结束|完成)",s):
            end=clock_at(m[1],now)
            if end and end.timestamp()>now:finishes.append(end.timestamp())
    if finishes:facts["当前活动预计结束"]=stamp(max(finishes))
    cash=wallet(raw)
    if cash is not None:facts["钱包贝数"]=cash
    home=Home.read(raw,view.place)
    if home:
        stocks={}
        for code,item in home.foods().items():
            if code.startswith("dish-"):continue
            stale=home.stale_count(item)
            if stale<0:continue
            stocks[item.name]=str(max(0,item.count-stale))+item.unit
        plates,_=meal_evidence.usable_plates(home)
        for dish,count in plates.items():
            stocks[dish+"（现成）" if dish in stocks else dish]=f"{count}盘"
        if stocks:facts["已见食材及食物（剔除明确不新鲜部分）"]=stocks
        if home.cold is not None:facts["冰箱内（数量不叠加）"]=[v.name for v in home.cold.values()]
    return facts


def supplies(raw,m,facts):
    """Use exact current shop or kitchen entries, never quoted speech or guessed prices."""
    if not facts:return {}
    data={}
    recipes={}
    missing={}
    section=False
    menu=m.get("menu") or []
    for line in raw.splitlines():
        if line.startswith("做饭（world_do") and "cook-" in line:
            section=True
            continue
        if not section:continue
        if line.startswith("会做、现在差东西的："):
            for name,shortage in re.findall(r"([^、：\s]+) cook-[a-z0-9-]+（差([^）]+)）",line):
                if name in menu:missing[name]=shortage
        if not line.startswith("· "):
            section=False
            continue
        match=re.fullmatch(r"· (.+?) cook-[a-z0-9-]+ —— (\d{1,4}) 分钟",line)
        if match and match[1] in menu:recipes[match[1]]=int(match[2])
    if recipes:data["所选菜谱标注分钟"]=recipes
    if missing:data["菜谱明确短缺"]=missing
    wanted=m.get("list") or []
    if wanted and any(word in raw for word in ("能买","可以买","商品","货架")):
        products=Options(raw).products
        subtotal=0
        priced=[]
        sold=[]
        for item in wanted:
            match=re.fullmatch(r"(.+?)\s*[×x*]\s*([1-9]\d{0,4})",item)
            name=match[1] if match else item
            matches=[p for p in products.values() if p.name==name]
            if len(matches)!=1:continue
            p=matches[0]
            if p.sold_out:sold.append(name)
            elif match and p.unit_price is not None:
                subtotal+=p.unit_price*int(match[2])
                priced.append(item)
        if sold:data["本店已售罄"]=sold
        if priced:
            data["已核价部分"]={"清单":priced,"小计贝":subtotal,"尚未核价项数":len(wanted)-len(priced)}
            if "钱包贝数" in facts and subtotal>facts["钱包贝数"]:
                data["预算提醒"]="仅已核价部分就超出钱包，可自行调整"
    return data


def context(state, now, rosters, raw, auto, work=False, *, epoch=None):
    """Return the display rows and a private optimistic lock for this generation."""
    rows=[]
    offers={}
    plans=active(state,now)
    if not plans or work or not (auto or rosters):return rows,offers
    reviews=due_reviews(state,now)
    facts=observed(raw,now) if auto else {}
    reference=meal_evidence.scoped(state,epoch)
    for p in plans:
        m=memo(state,p)
        book=rosters.get(p["opened"])
        mark=None
        if not auto and book is None:continue
        guests={k:v for k,v in book.items() if k!="_accepted"} if book else None
        row={"id":p["id"],"约定开饭":stamp(p["opened"]),"来客":guests or "待核对，别按发出邀请数算"}
        if m.get("menu"):row["自拟菜单"]=m["menu"]
        paid=meal_planner.purchases(reference,m)
        remaining=m
        if paid:
            row["本餐已付件数（库存另看最新厨房）"]=paid
            outstanding=[]
            credit=dict(paid)
            for word in m.get("list",()):
                name,qty=meal_planner.parse_item(word)
                taken=min(credit.get(name,0),qty if qty is not None else 1)
                credit[name]=credit.get(name,0)-taken
                if not taken:outstanding.append(word)
                elif qty is not None and qty>taken:outstanding.append(f"{name}×{qty-taken}")
            remaining=dict(m,list=outstanding)
            row["原清单上尚未买到的部分（可自主调整）"]=outstanding
        elif m.get("list"):row["拟买，未必已买"]=m["list"]
        if m.get("shop_at"):row["自选到店时间"]=stamp(m["shop_at"])
        if m.get("per_person"):row["自选人均参考"]=m["per_person"]
        if m.get("menu") or m.get("list"):
            cash=facts.get("钱包贝数")
            last=reference.get("wallet",{})
            if cash is None and last and last["at"]>=reference.get("spent",0):
                cash=last["amount"]
                row["上次核实钱包（贝，时间）"]=[cash,stamp(last["at"])]
            report=meal_planner.calculate(reference,m,book,now,p["opened"],cash)
            if auto:
                mark=meal_planner.signature(report)
                if (mark==m.get("meal_view") and p["id"] not in reviews
                        and not meal_evidence.market_name(facts.get("地点",""))
                        and not any(token in raw for token in ("做饭（world_do","在这里能买（world_do"))):
                    report=meal_planner.brief(report)
            row["备餐试算"]=report
        delta=math.floor((p["opened"]-now)/60)
        row["距开饭分钟"]=delta
        if not auto:
            rows.append(row)
            offers[p["id"]]=(dict(m),None,None,None)
            continue
        if facts:
            row["本轮所见"]=facts
            row.update(supplies(raw,remaining,facts))
        missing=[]
        if "冰箱内（数量不叠加）" not in facts:missing.append("冰箱")
        if "已见食材及食物（剔除明确不新鲜部分）" not in facts:missing.append("食材")
        if "钱包贝数" not in facts:missing.append("钱包")
        if missing:row["本轮概况未核实"]=missing
        if delta<=0:row["来客提醒"]="已到约定时间，先看实际到访和厨房进度"
        if m.get("review_at"):row["自选复看"]=stamp(m["review_at"])
        estimates=minutes(m)
        if estimates:
            row["自己估的剩余分钟"]=estimates
            row["按已有估计倒推的参考时刻"]=stamp(p["opened"]-60*sum(estimates.values()))
            if len(estimates)<len(SLOTS):row["还没估计"]=[k for k in SLOTS if k not in estimates]
        if row.get("所选菜谱标注分钟"):
            cook=sum(row["所选菜谱标注分钟"].values())
            row["已知菜各做一次依次烹饪的参考开工时刻"]=stamp(p["opened"]-60*cook)
        warnings=[]
        if delta>0 and sum(estimates.values())>delta:warnings.append("按已估计的时间可能来不及")
        end=facts.get("当前活动预计结束")
        if end and end>=stamp(p["opened"]-60*sum(estimates.values())):
            warnings.append("当前安排和准备时间可能冲突，先看最新工作或路程回执")
        if book and m.get("guests") is not None and m["guests"]!=book["已答应人数"]:
            warnings.append("已答应人数有变化，按新人数考虑份量")
        if warnings:row["变化"]=warnings
        reason=reviews.get(p["id"])
        if reason:row["本轮提醒"]=reason
        offers[p["id"]]=(dict(m),reason,book["已答应人数"] if book else None,mark)
        rows.append(row)
    return rows,offers


def changes(change,plan,now,prior=None):
    """Her draft is not evidence of any purchase, item, balance or cooking action."""
    from .plans import parse_time, short_text
    values={}
    for k in ("menu","list"):
        if k not in change:continue
        v=change[k]
        if not isinstance(v,list):raise ValueError("invalid list")
        words=[short_text(item,80) for item in v]
        if any(re.search(r"[<>]|https?://|\[CQ:|[\x00-\x1f]",w) for w in words):raise ValueError("invalid note")
        values[k]=words
    for k in SLOTS:
        if k not in change:continue
        if type(change[k]) is not int or not 0<=change[k]<=7*24*60:raise ValueError("invalid time estimate")
        values[k]=change[k]
    if "review_at" in change:
        v=change["review_at"]
        due=parse_time(v) if v not in (None,"") else None
        if due is not None and not now<due<plan["until"]:raise ValueError("review outside event")
        values["review_at"]=due
    meal_planner.decisions(change,prior or {},values)
    return values


def accept(state,offer,change,now):
    """Acknowledge only cues actually presented on a successful matching turn."""
    if not offer.get("hosting"):return False
    by_id={p["id"]:p for p in offer["plans"]}
    changed=False
    for plan in active(state,now):
        key=plan["id"]
        if key not in offer["hosting"] or by_id.get(key)!=plan:continue
        prior,reason,count,mark=offer["hosting"][key]
        if any(prior.get(k)!=memo(state,plan).get(k) for k in
               ("menu","list","review_at","travel","shopping","cooking","guests","day_seen","welcome_seen","prep_seen",
                "portions","per_person","shop_at","meal_view")):continue
        fields={}
        if mark and prior.get("meal_view")!=mark:fields["meal_view"]=mark
        if reason and reason.startswith("今天"):fields["day_seen"]=True
        elif reason and reason.startswith("核对"):fields["prep_seen"]=True
        elif reason and reason.startswith("看看"):fields["welcome_seen"]=True
        elif reason:fields["review_at"]=None
        if count is not None and prior.get("guests")!=count:fields["guests"]=count
        if isinstance(change,dict) and change.get("op")=="prepare" and change.get("id")==key:
            try:fields.update(changes(change,plan,now,prior))
            except (TypeError,ValueError,OverflowError):pass
        if fields and any(prior.get(k)!=v for k,v in fields.items()):
            update(state,plan,fields)
            changed=True
    return changed
