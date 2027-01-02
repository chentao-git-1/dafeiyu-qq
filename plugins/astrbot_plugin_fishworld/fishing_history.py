"""Anonymous, per-cast observations for this fish's next voluntary outing."""
from datetime import datetime, timedelta
import re

from dafeiyu.world import fishing_receipts
from dafeiyu.world.journey import location
from . import growth_actions
from .core import BEIJING


KEY = "fishing_samples"
DAYS = 30
CAST_MS = 300_000
# Native-only turns have no dialogue epoch. They cannot see or replace an
# epoch-scoped book, and their own samples do not carry over to an epoch.
NATIVE_ONLY = -1
# Only keep public labels confirmed by the city. A rock is not a particular bay.
SITE = re.compile(r"(?:海边·)?(?:南湾|北堤)|海边·[\u3400-\u9fff]{1,6}(?:湾|堤|滩|岛|码头|礁|岸)")
BAIT = re.compile(r"活虾饵|鱼饵|面饵|蚯蚓饵|蚯蚓")
USED = re.compile(r"甩出了一竿[（(，,]\s*(?:用掉|消耗了?)\s*(?:一|1)\s*[只团份条颗个块撮粒段]\s*("+BAIT.pattern+r")(?=[，,）)。])")


def site(value):
    if not isinstance(value, str) or not SITE.fullmatch(value):
        return ""
    return value if "·" in value else "海边·"+value


def conditions(state, epoch, receipt, observed_site, now):
    """Called only after a successful native cast. Never guess from tool arguments."""
    owner = growth_actions.scope_for(state)
    if not owner or state.get("paused") or type(epoch) is not int or epoch < NATIVE_ONLY or not receipt:
        return None
    head = receipt.splitlines()[0]
    if re.search(r"说|朋友|听见|如果|上次|昨天|[「“]",head.partition("甩出了一竿")[0]):
        return None
    consumed = USED.search(head)
    spot = re.search(r"你在([^，。（]{1,18}?)甩出了一竿",head)
    place = site(spot[1]) if spot else ""
    if "\n—— 现在 " in receipt:
        footer = site((location("world_do",receipt,now) or "").removeprefix("在"))
        place = footer if not place or place == footer else ""
    elif not place:
        place = site(observed_site)
    return dict(scope=owner, epoch=epoch, place=place, bait=consumed[1] if consumed else "")


def _rows(ledger, epoch, now, *, writing=False):
    # Rolling local calendar days. Attribute a midnight crossing to the cast, not the poll.
    book = ledger.get(KEY)
    if (not isinstance(book,dict) or type(book.get("epoch")) is not int or book["epoch"] != epoch
            or not isinstance(book.get("rows"),list)):
        return []
    today = datetime.fromtimestamp(now,BEIJING).replace(hour=0,minute=0,second=0,microsecond=0)
    since = int((today-timedelta(days=DAYS-1)).timestamp()*1000)
    rows = []
    for row in book["rows"]:
        if not isinstance(row,list) or len(row)!=5:
            continue
        start,end,place,bait,won = row
        if (type(start) is int and type(end) is int and type(won) is bool
                and since<=start<end<=start+CAST_MS and (writing or end<=now*1000)
                and (not rows or start>=rows[-1][1]) and site(place)==place
                and isinstance(bait,str) and (not bait or BAIT.fullmatch(bait))):
            rows.append(row)
    return rows


def record(state, ledger, finished, now):
    """Copy on write inside the cursor transaction. Only ends_cast-approved events arrive here."""
    cast = state["fishing"]
    facts = cast.get("conditions")
    if (not isinstance(facts,dict) or state.get("paused") or not isinstance(ledger,dict)
            or not ledger.get("scope") or growth_actions.scope_for(state)!=ledger["scope"]
            or facts.get("scope") != ledger["scope"] or type(facts.get("epoch")) is not int
            or facts["epoch"] < NATIVE_ONLY or type(ledger.get("since")) is not int):
        return ledger
    epoch = facts["epoch"]
    prior = ledger.get(KEY)
    if isinstance(prior,dict) and type(prior.get("epoch")) is int and prior["epoch"]>epoch:
        return ledger
    # A repeated notice can have different delivery metadata. Two different results
    # cannot be safely assigned to one cast, even when one is more attractive.
    if len({(item["t"],item["text"]) for item in finished}) != 1:
        return ledger
    item = finished[0]
    start,end = int(cast["at"]*1000),item["t"]
    if not ledger["since"]<=start<end<=min(start+CAST_MS,now*1000) or now-cast["at"]>=DAYS*86400:
        return ledger
    text = item["text"]
    if re.search(r"上次|昨天|昨日|之前|上一竿|假设|据说|记得|回忆|差点|差一点|并非|不是|没有空竿|并不",text):
        return ledger
    tag = growth_actions.activity(item)
    if tag == "fishing":
        won = True
    elif (tag == "fishing:failed" and fishing_receipts.EMPTY.search(text)
          and not fishing_receipts.UNCONFIRMED.search(text) and not fishing_receipts.OTHER.search(text)):
        won = False
    else:
        return ledger
    # A clock rollback must not replace newer evidence with an earlier replay.
    rows = _rows(ledger,epoch,now,writing=True)
    if rows and start<rows[-1][1]:
        return ledger
    bait = facts.get("bait")
    rows.append([start,end,site(facts.get("place")),bait if isinstance(bait,str) and BAIT.fullmatch(bait) else "",won])
    return dict(ledger, **{KEY:dict(epoch=epoch,rows=rows)})


def reference(state, epoch, now, here):
    """Prefer comparisons differing in just one recorded condition, never rank by wins."""
    ledger = state.get("growth_actions")
    if (state.get("paused") or type(epoch) is not int or epoch<NATIVE_ONLY or not isinstance(ledger,dict) or not ledger.get("scope")
            or ledger["scope"]!=growth_actions.scope_for(state)):
        return ""
    groups = {}
    for start,_,place,bait,won in _rows(ledger,epoch,now):
        at = datetime.fromtimestamp(start/1000,BEIJING)
        key = (place,at.hour//4*4,bait)
        stats = groups.setdefault(key,dict(days=set(),wins=0,empty=0))
        stats["days"].add(at.date())
        stats["last"] = at
        stats["wins" if won else "empty"] += 1
    if not groups:
        return ""
    hour = datetime.fromtimestamp(now,BEIJING).hour//4*4
    ranked = sorted(groups,key=lambda k:(bool(here and k[0]==here),bool(k[0] and k[2]),
                                         k[1]==hour,groups[k]["last"]),reverse=True)
    first = ranked[0]
    picks = [first]
    if first[0] and first[2]:
        for dim in (2,0,1):
            match = next((k for k in ranked[1:] if k[0] and k[2] and
                          all(k[i]==first[i] for i in range(3) if i!=dim)),None)
            if match:
                picks.append(match)
    picks.extend([k for k in ranked if k not in picks][:4-len(picks)])
    lines = [f"近{DAYS}天自己的钓鱼记录（按抛竿时的北京时间，列出{min(4,len(groups))}/{len(groups)}组，优先同地点和可对照的条件）："]
    for key in picks:
        place,h,bait = key
        s = groups[key]
        lines.append(f"{place or '地点未知'} · {h:02d}–{h+4:02d}时 · {bait or '鱼饵未知'}："
                     f"{len(s['days'])}天{s['wins']+s['empty']}竿，有鱼{s['wins']}，空竿{s['empty']}，最近{s['last']:%Y-%m-%d}")
    lines.append("只算有明确结果的竿，未知条件可能不同。样本有限，潮汐和装备也未对照，不能据此断定哪处、何时或哪种饵更好。"
                 "是否再钓、换个条件试试或去做别的，结合眼前情况自己选。")
    return "\n"+"\n".join(lines)
