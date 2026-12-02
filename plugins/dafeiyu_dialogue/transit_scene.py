"""Ground the camera and the narrator in the same leg of a FishWorld journey."""
from datetime import datetime, timedelta
import re
import sqlite3

from .current_activity import clock_at
from .world_observation import SHANGHAI
from .world_receipts import ledger_for


WAIT = re.compile(r"等(?:候)?(出租车|公交车?|地铁|列车|车)(?:中|[），,。]|$)")
VEHICLE = re.compile(r"（(?:打车|出租车|公交|地铁|坐公交|坐地铁|乘车)|(?:正乘坐|正坐)\d*路|坐在.{0,8}车上")
INTERIOR = re.compile(r"(?:出租车|公交车?|地铁|列车|车)(?:的)?(?:后座|后排|内|厢里|窗外)|"
                      r"(?:坐|靠|窝)在(?:了)?(?:车里|车上|后排|后座)|车上这几分钟|"
                      r"车(?:刚|已经|缓缓|正)(?:起步|开动)|坐在后排靠窗")
RIDE_DETAIL = re.compile(r"窗外|坐得(?:挺|很|特别)?稳")
DEPARTURE = re.compile(r"^((?:[01]\d|2[0-3]):[0-5]\d)\s*出发[：:]\s*(打车|坐公交|坐地铁)到([^（，,。]+)")
VEHICLE_NAME = {"打车": "出租车", "坐公交": "公交车", "坐地铁": "地铁"}


def with_departure(plugin, event, view, now):
    if not view or view.get("kind") != "trip":
        return view
    view = {k: v for k, v in view.items() if k not in ("departure", "waiting_for")}
    where = view.get("text", "")
    waiting = WAIT.search(where)
    # A paid trip's dated native receipt survives a restart. Only the latest
    # paid departure can describe this leg, and its destination must match.
    ledger = ledger_for(plugin)
    rows = ledger.expense_day(plugin.context, event, None, now)
    local = datetime.fromtimestamp(now, SHANGHAI)
    if local.hour == 0:
        yesterday = (local.date() - timedelta(days=1)).isoformat()
        try:
            rows += ledger.expense_day(plugin.context, event, yesterday, now)
        except (OSError, sqlite3.Error):
            pass  # The live location can still establish that she is waiting.
    for row in rows:
        schedule = DEPARTURE.match(row["receipt"])
        if not schedule:
            continue
        dest = schedule[3].strip()
        if row["command"] and view.get("to"):
            same_trip = row["command"] == view["to"]
        else:
            same_trip = (dest == view.get("to_name") or f"去{dest}的路上" in where
                         or dest == "家" and "回家的路上" in where)
        if not same_trip:
            break
        try:
            recorded = datetime.fromisoformat(row["at"]).replace(tzinfo=SHANGHAI).timestamp()
        except (TypeError, ValueError):
            break
        departs = clock_at(schedule[1], recorded)
        if departs and recorded <= now < departs.timestamp():
            return dict(view, waiting_for=waiting[1] if waiting else VEHICLE_NAME[schedule[2]], departure=departs.timestamp())
        break
    return dict(view, waiting_for=waiting[1]) if waiting else view


def waiting_text(view):
    text = "我还在等" + view["waiting_for"]
    if view.get("departure"):
        text += "，" + datetime.fromtimestamp(view["departure"], SHANGHAI).strftime("%H:%M") + " 出发"
    return text + "。"
