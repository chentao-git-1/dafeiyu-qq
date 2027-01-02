"""Reserve one shop purchase before the native call, including an uncertain delivery."""
import asyncio
from contextlib import closing
from datetime import datetime, timedelta
import re
import sqlite3
import time

from astrbot.api import logger
from dafeiyu.storage import connect as connect_db

from .world_observation import SHANGHAI
from .world_activity import raw_text
from .world_receipts import ledger_for
from .world_expenses import PURCHASE, read
from .takeaway import definitive_rejection, digest

PRODUCT = re.compile(r"(?:acc|wear)-[a-z0-9]+(?:-[a-z0-9]+)*")
ADDITIONAL = re.compile(r"(?:再|另|重新|多)(?:帮我)?买|多来|再来|追加|买.{0,15}送(?:给)?|"
                        r"^(?:请|你|帮我|给我|去|想让你)*买[一两二三四五六七八九十0-9]+[条副件套双顶]")
NOT_ORDER = re.compile(r"别|不要|不用|取消|不想|如果|假如|要不要|能不能|[吗？?]")
ALREADY = "这款今天已经付过钱了，这次没有再扣款，可以挑别的。"
UNKNOWN = "这笔同款的回执还没确认，先核对流水。"


def reserve(db, scope, code, occasion, day, additional, paid):
    db.execute("CREATE TABLE IF NOT EXISTS garment_orders(scope TEXT, code TEXT, occasion TEXT, day TEXT, "
               "confirmed INTEGER NOT NULL, PRIMARY KEY(scope,code,occasion))")
    db.execute("BEGIN IMMEDIATE")
    cutoff = (datetime.fromisoformat(day) - timedelta(days=30)).date().isoformat()
    db.execute("DELETE FROM garment_orders WHERE scope=? AND day<? AND confirmed=1", (scope, cutoff))
    rows = db.execute("SELECT occasion,day,confirmed FROM garment_orders WHERE scope=? AND code=?",
                      (scope, code)).fetchall()
    for mid, _, confirmed in rows:
        if mid == occasion:
            return "这笔同款已经成交，这次没有重复付款。" if confirmed else UNKNOWN
    if not additional and (paid or any(stamp == day and ok for _, stamp, ok in rows)):
        return ALREADY
    if any(not ok for _, _, ok in rows) and not additional:
        return UNKNOWN
    db.execute("INSERT INTO garment_orders VALUES(?,?,?,?,0)", (scope, code, occasion, day))
    return ""


async def purchase(plugin, event, turn, tool, context, args):
    from .action_continuity import call_once, failed, local_note, still_bound
    mem = turn["memory"]
    code = args["id"]
    mid = str(event.message_obj.message_id)
    now = time.time()
    day = datetime.fromtimestamp(now, SHANGHAI).date().isoformat()
    if getattr(tool.mcp_client, "session", None) is None:
        return local_note("还没连上鱼世界，这笔没有下单。")
    ledger = ledger_for(plugin)
    paid = any(row["command"] == code and PURCHASE.match(row["receipt"])
               for row in ledger.expense_day(plugin.context, event, day, now))
    mem.db.parent.mkdir(parents=True, exist_ok=True)
    additional = not turn["auto"] and ADDITIONAL.search(turn["human"]) and not NOT_ORDER.search(turn["human"])

    def _reserve():
        with closing(connect_db(mem.db, timeout=2)) as db, db:
            return reserve(db, mem.scope_id, code, mid, day, additional, paid)

    try:
        note = await asyncio.to_thread(_reserve)
    except sqlite3.Error as error:
        logger.warning("[shop] Could not reserve purchase (%s)", type(error).__name__)
        return local_note("这次没能记好订单，还没付款。")
    if note:
        return local_note(note)
    if "request_id" in tool.parameters.get("properties", {}):
        args["request_id"] = "shop-" + digest(mem.scope_id, mid, code)[:36]
    try:
        result = await call_once(tool, context, args)
    except Exception:
        return local_note(UNKNOWN)
    if not still_bound(plugin, event, turn):
        return local_note("购物期间绑定已变化，这笔交易的结果待核。")
    raw = raw_text(result)
    payment = read("world_do", args, raw, now) if not failed(result) and PURCHASE.match(raw) else []

    def _settle():
        with closing(connect_db(mem.db, timeout=2)) as db, db:
            key = (mem.scope_id, code, mid)
            if payment:
                db.execute("UPDATE garment_orders SET confirmed=1 WHERE scope=? AND code=? AND occasion=?", key)
            elif definitive_rejection(raw) or re.match(r"^\[E_(?:FUNDS|NOT_FOUND|BUSY)\]", raw) or (
                    "还在进行" in raw.partition("\n")[0] and "interrupt_activity" in raw.partition("\n")[0]):
                db.execute("DELETE FROM garment_orders WHERE scope=? AND code=? AND occasion=?", key)

    try:
        await asyncio.to_thread(_settle)
    except sqlite3.Error as error:
        # The receipt still belongs to this turn even if updating the local journal fails.
        logger.warning("[shop] Could not settle purchase reservation (%s)", type(error).__name__)
    return result
