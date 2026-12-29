"""Resolve short private shopping questions against the current errand and native receipts."""
import asyncio
from dafeiyu.dialogue.free_expression import fact
from datetime import datetime
import sqlite3
from pathlib import Path
import re
import time

from . import old_quotes, world_prefetch
from .world_choices import NativeMenu
from .purchase_evidence import BARE_BUY, CHECK, prepare_purchase
from .route_receipts import fish_tool
from .world_observation import SHANGHAI, personal_fields
from .world_receipts import ledger_for
from .world_expenses import PURCHASE, read as expenses_from

EXCHANGE = re.compile(r"退换|退货|换货|换色|换.{0,5}颜色|换(?:成|件|个)别的色|能(?:不?能)?换[啊吗么嘛？?]|还能换|能退[吗么嘛？?]")
CLERK_QUERY = re.compile(r"(?:问(?:过|了)?(?:柜台|店员|售货员).{0,3}(?:没|吗)|(?:柜台|店员|售货员)(?:那边)?怎么说)")
CHASE = re.compile(r"(?:你|那|所以|都|去|到底|柜台|店员)*(?:问(?:过|完|好)?了?[吗没嘛么]|怎么样了|有结果了?[吗没]|然后呢|所以呢|[？?]+)[有了啊呀呢？?。！!\s]*")
ACK = re.compile(r"(?:嗯+|哦+|好[的吧呀]?|行[吧呀]?|知道了|买了吗|问了吗|怎么样了|[？?]+)[呀啊呢吧？?。！!\s]*")
GOODS = re.compile(r"买|挑|逛店|衣服|衣架|衣柜|毛衣|外套|手套|围巾|裤子|服装店|柜台|店员|报账|退换")
HISTORY = re.compile(r"日记|昨天|前天|那天|上次|以前|假如|如果|我(?:自己)?买|替别人")
APPAREL = re.compile(r"毛衣|外套|手套|围巾|帽子|耳罩|裤子|裙子|棉服")
DESK = re.compile(r"柜台|服务台|收银台|售后")
OPTION = re.compile(r"^(?:(?:办理|申请)?(?:退换|换货|换色|退货|换颜色)|(?:问|咨询|询问|找|和).{0,6}(?:店员|店主|柜台|售货员))")

def question(human):
    if HISTORY.search(human) or len(human) > 100:
        return ""
    if BARE_BUY.fullmatch(human):
        return "purchase"
    if EXCHANGE.search(human) or CLERK_QUERY.search(human) or CHASE.fullmatch(human):
        return "exchange"
    return ""


def recent_topic(plugin, event, source, check):
    """Conversation picks the subject only. Monetary and action claims come from the world."""
    previous = str(source.get("previous_text") or "")
    pairs = [(previous, check["last_reply"])]
    if "鱼的世界后台唤醒" in previous:
        pairs = []
    if isinstance(getattr(plugin, "root", None), Path):
        now = time.time()
        try:
            rows = old_quotes.private_rows(plugin.root, str(event.get_sender_id()), event.unified_msg_origin, now)
        except (OSError, sqlite3.Error):
            rows = []
        mid = str(getattr(getattr(event, "message_obj", None), "message_id", ""))
        recent = [(r["human"], r["reply"]) for r in rows
                  if str(r["message_id"]) != mid and 0 <= now - r["at"] < 1800][:5]
        if recent and (not pairs or previous == recent[0][0] or ACK.fullmatch(previous) or not previous):
            pairs = recent + pairs
    for human, reply in pairs:
        if "鱼的世界后台唤醒" in human:
            continue
        if HISTORY.search(human):
            break
        if "我那天写的是" in reply or "你指的是“" in reply:
            reply = ""
        words = (("" if ACK.fullmatch(human.strip()) else human) + " " + reply)[:650]
        if GOODS.search(words) or EXCHANGE.search(words):
            return words
        if human.strip() and not ACK.fullmatch(human.strip()):
            break
    return ""


def recent_purchases(plugin, event, place, now):
    purchases = []
    for row in ledger_for(plugin).expense_day(plugin.context, event, None, now):
        stamp = datetime.fromisoformat(row["at"]).replace(tzinfo=SHANGHAI).timestamp()
        item = PURCHASE.match(row["receipt"])
        if item and row["place"] == place and 0 <= now - stamp < 1800:
            purchases.append((item[1].strip(), row["amount"]))
    return purchases


async def prepare(plugin, event, req, check, source, read):
    human = check["human"]
    kind = question(human)
    if not kind:
        return None
    topic = await asyncio.to_thread(recent_topic, plugin, event, source, check)
    if kind == "exchange" and not (EXCHANGE.search(human) and GOODS.search(human + topic) or
                                   (CHASE.fullmatch(human) or CLERK_QUERY.search(human)) and (EXCHANGE.search(topic) or DESK.search(topic))):
        return None
    previous = str(source.get("previous_text") or "").strip()
    if kind == "purchase" and HISTORY.search(previous) and not topic:
        return None
    if kind == "purchase" and not (topic or "衣服" in human or not previous or ACK.fullmatch(previous)):
        return None
    raw = (world_prefetch.latest(plugin, event) or {}).get("result", "") if kind == "purchase" else ""
    if not personal_fields(raw):
        raw = await read(plugin, event, check, "world_now", {"full": True})
    place = personal_fields(raw).get("你在", "").partition(" · ")[0]
    if kind == "purchase":
        paid = recent_purchases(plugin, event, place, time.time()) if place else []
        if not topic and not paid and "衣服" not in human:
            return None
        if not paid and place and req.func_tool:
            # A purchase can predate installation of the local journal. Use the dated visit,
            # never an undated search hit, catalog price or yesterday's diary.
            await prepare_purchase(plugin, event, req, f"刚才在{place}买了吗", fish_tool(req.func_tool, "world_history"), check["scope"])
            history = event.get_extra(CHECK) or {}
            if history.get("scope") == check["scope"] and history.get("place") == place and history.get("arrival"):
                for item in history.get("items", [])[:3]:
                    paid.append((item, None))
        targets = set(APPAREL.findall(human + " " + topic))
        target = targets.pop() if len(targets) == 1 else ""
        return {"kind": kind, "place": place, "target": target, "paid": [p for p in paid if target in p[0]][:3]}
    shop = exchange_options(raw)
    if shop["place"] and CHASE.fullmatch(human):
        reply = ledger_for(plugin).counter_reply(plugin.context, event, shop["place"], time.time())
        if reply and reply in topic:
            shop["answer"] = reply
    return shop


def exchange_options(raw):
    place = personal_fields(raw).get("你在", "").partition(" · ")[0]
    menu = NativeMenu(raw, full=True) if place else None
    options = {code: label for label, codes in menu.names.items() if OPTION.search(label)
               for code, unavailable in codes.items() if not unavailable} if menu else {}
    desks = sorted(room for room in menu.local_places if DESK.search(room)) if menu else []
    return {"kind": "exchange", "place": place, "options": options, "desks": desks}


def observe(plugin, event, shop, tool, args, raw):
    if shop["kind"] == "purchase":
        if tool == "world_do" and (item := PURCHASE.match(raw)):
            for row in expenses_from(tool, args, raw, time.time()):
                name = item[1].strip()
                if row.place == shop["place"] and shop["target"] in name:
                    paid = (name, row.amount)
                    shop["paid"] = [paid, *(p for p in shop["paid"] if p != paid)][:3]
        return
    if tool == "world_now":
        menu = exchange_options(raw)
        if menu["place"]:
            if menu["place"] != shop["place"]:
                shop.pop("answer", None)
            shop.update(menu)
    elif tool == "world_do" and args.get("id") in shop["options"]:
        head = raw.partition("\n")[0].removeprefix("好的，")
        if (head.startswith(("店员", "柜员", "售货员")) or
                head.startswith(("你", "已")) and re.search(r"问了|问过|问到|办[好完]|退了|退回|换了|换成|换好|答复", head)):
            shop["answer"] = ("我" + head[1:] if head.startswith("你") else head)[:200]
            ledger_for(plugin).counter_reply(plugin.context, event, shop["place"], time.time(), shop["answer"])


def wording(shop, draft):
    if shop["kind"] == "purchase":
        paid = shop["paid"]
        if not paid:
            return fact("小票","指定商品未与本次购买记录匹配",mode="未核实")
        if len(paid) == 1:
            item, price = paid[0]
            if price is None:
                return fact("购买",shop["place"]+" 买了"+item,shop["place"],item,mode="已确认")
            name = re.sub(r"^\d+\s*[件套副条顶双个]\s*", "", item)
            # Keep the model's own short, fully grounded rendering when it got it right.
            if re.fullmatch(r"(?:嗯[，,]\s*)?(?:我)?(?:买(?:了|啦|到啦|到咯))[,，~～\s]*(?:[一两二三四五六七八九十0-9]+\s*[件套条副顶双个])?\s*"
                            + re.escape(name) + r"\s*[，,。]\s*(?:花了?\s*)?" + str(price) + r"\s*贝[呀啦呢。！!]*", draft.strip()):
                return draft
            return fact("购买",f"买了{item}，{price} 贝",item,price,"贝",mode="已确认")
        entries=[f"{item}（{amount} 贝）" if amount is not None else item for item,amount in reversed(paid)]
        return fact("购买","、".join(entries),*entries,mode="已确认")
    if shop.get("answer"):
        return shop["answer"]
    if shop["options"]:
        option=next(iter(shop["options"].values()))
        return fact("商品退换","可选「"+option+"」，结果未确认",option,mode="未核实")
    if shop["desks"]:
        return fact("退换咨询",shop["desks"][0]+" 可咨询，尚未确认能否换",shop["desks"][0],mode="未核实")
    if shop["place"]:
        if re.fullmatch(r"(?:这儿|这边|店里|我这边)?(?:暂时|还)?没(?:找到|看到|有看到)(?:能|可以)?(?:换色|退换|问店员)(?:的)?(?:选项|地方|入口)[啊呀呢。！!]*", draft.strip()):
            return draft
        return fact("换色",shop["place"]+" 没看到退换或咨询入口，能否换色不明",shop["place"],mode="未核实")
    return fact("店内退换","可选项目未知",mode="未核实")
