"""Ground the camera and the narrator in the same leg of a FishWorld journey."""
from datetime import datetime, timedelta
import re
import sqlite3

from dafeiyu.world.current_activity import clock_at
from dafeiyu.world.observation import SHANGHAI
from dafeiyu.world.receipts import ledger_for


WAIT = re.compile(r"等(?:候)?(出租车|公交车?|地铁|列车|车)(?:中|[），,。]|$)")
VEHICLE = re.compile(r"（(?:打车|出租车|公交|地铁|坐公交|坐地铁|乘车)|(?:正乘坐|正坐)\d*路|坐在.{0,8}车上")
INTERIOR = re.compile(r"(?:出租车|公交车?|地铁|列车|车)(?:的)?(?:后座|后排|内|里|厢里|窗外)|"
                      r"(?:公交车?|地铁|出租车)上(?:拍|坐|站)|"
                      r"(?:坐|靠|窝)在(?:了)?(?:车里|车上|后排|后座)|车上这几分钟|"
                      r"车(?:刚|已经|缓缓|正)(?:起步|开动)|坐在后排靠窗")
TURNED = re.compile(r"(?:^\s*|我(?:叫的|坐的|这辆))(?:这辆|这趟)?(?:出租车|公交车|车)(?:子|辆)?"
                    r"(?:已经|刚刚?|正|都)?(?:掉头|调头|开动|起步)")
RIDE_DETAIL = re.compile(r"窗外|坐得(?:挺|很|特别)?稳")
DEPARTURE = re.compile(r"^((?:[01]\d|2[0-3]):[0-5]\d)\s*出发[：:]\s*(打车|坐公交|坐地铁)到([^（，,。]+)")
VEHICLE_NAME = {"打车": "出租车", "坐公交": "公交车", "坐地铁": "地铁"}
BUS_ROUTE = re.compile(r"^(\d\d:\d\d) 出发[：:]\s*步行到[^（。\n]+（(\d+) 分钟[^）]*）\s*→\s*"
                       r"(\d\d:\d\d) 坐\s*[\w-]+\s*路到[^→。\n]+→\s*步行到[^（。\n]+"
                       r"（(\d+) 分钟[^）]*）[，,]\s*(\d\d:\d\d) 到([^。，\n]+)")
ALIGHTED = re.compile(r"(?:刚刚?|已经|我|才)?(?:下了(?:公交车?|车|地铁)|从(?:公交车?|车|地铁)上下来了|下(?:公交车?|车|地铁)了)")
CYCLE = re.compile(r"(?:我|现在|刚刚?|正在?|一路|已经)?骑(?:着|上了?|了)?(?:自行|电动|单)?车(?:回|来|去|到|往|过|走|呢|了|的)")


def bus_leg(schedule, recorded, now, view, waiting):
    start, board, end = (clock_at(schedule[i], recorded) for i in (1, 3, 5))
    if not all((start, board, end)) or not recorded <= now < end.timestamp():
        return view
    station = start + timedelta(minutes=int(schedule[2]))
    alight = end - timedelta(minutes=int(schedule[4]))
    if not start <= station <= board < alight <= end:
        return view
    eta = re.search(r"[，,]\s*(\d\d:\d\d)\s*到", view["text"])
    if eta and eta[1] != schedule[5]:
        return dict(view, waiting_for=waiting[1]) if waiting else view
    if re.search(r"（(?:骑|打车|出租车|地铁|等出租车)", view["text"]):
        return dict(view, waiting_for=waiting[1]) if waiting else view
    before = now < board.timestamp()
    result = dict(view, before_boarding=before)
    if waiting:
        return dict(result, waiting_for=waiting[1])
    if now < start.timestamp():
        return dict(result, leg="准备步行出发", departure=start.timestamp())
    if now < station.timestamp() or now >= alight.timestamp() or "（步行）" in view["text"]:
        return dict(result, leg="步行", departure=(station if now < station.timestamp() else end).timestamp())
    if before:
        return dict(result, waiting_for="公交车", departure=board.timestamp())
    # A generic “公交” travel mode does not attest that she boarded this service.
    onboard = re.search(r"(?:正(?:在)?(?:乘坐|坐)|已(?:经)?上了|公交车(?:上|内)|车厢内)",view["text"])
    return dict(result, boarding_unverified=not bool(onboard), departure=alight.timestamp())


def latest_route(plugin, event, now):
    ledger = ledger_for(plugin)
    rows = ledger.expense_day(plugin.context, event, None, now)
    local = datetime.fromtimestamp(now, SHANGHAI)
    if local.hour == 0:
        yesterday = (local.date() - timedelta(days=1)).isoformat()
        try:
            rows += ledger.expense_day(plugin.context, event, yesterday, now)
        except (OSError, sqlite3.Error):
            pass
    return next((row for row in rows if re.match(r"^(?:\d\d:\d\d )?出发[：:]", row["receipt"])), None)


def departure_fallback(plugin, event, now):
    row = latest_route(plugin,event,now)
    if not row or not (schedule := BUS_ROUTE.match(row["receipt"])):
        return None
    recorded = datetime.fromisoformat(row["at"]).replace(tzinfo=SHANGHAI)
    end = clock_at(schedule[5],recorded.timestamp())
    if end and recorded.timestamp() <= now < end.timestamp():
        # The booking establishes a trip. Only a recent native location footer
        # can establish the camera position if the live viewer is unavailable.
        return {"time":recorded.isoformat() if "的路上" in row["place"] else None,
                "kind":"trip", "text":row["place"], "to":row["command"]}


def with_departure(plugin, event, view, now):
    if not view or view.get("kind") != "trip":
        return view
    view = {k: v for k, v in view.items() if k not in ("departure", "waiting_for", "before_boarding", "leg", "boarding_unverified")}
    where = view.get("text", "")
    waiting = WAIT.search(where)
    # A paid trip's dated native receipt survives a restart. Only the latest
    # paid departure can describe this leg, and its destination must match.
    row = latest_route(plugin, event, now)
    if row:
        bus = BUS_ROUTE.match(row["receipt"])
        schedule = bus or DEPARTURE.match(row["receipt"])
        if not schedule:
            return dict(view, waiting_for=waiting[1]) if waiting else view
        dest = schedule[6 if bus else 3].strip()
        if row["command"] and view.get("to"):
            same_trip = row["command"] == view["to"]
        else:
            same_trip = (dest == view.get("to_name") or f"去{dest}的路上" in where
                         or dest == "家" and "回家的路上" in where)
        if not same_trip:
            return dict(view, waiting_for=waiting[1]) if waiting else view
        try:
            recorded = datetime.fromisoformat(row["at"]).replace(tzinfo=SHANGHAI).timestamp()
        except (TypeError, ValueError):
            return dict(view, waiting_for=waiting[1]) if waiting else view
        if bus:
            return bus_leg(bus, recorded, now, view, waiting)
        departs = clock_at(schedule[1], recorded)
        vehicle = VEHICLE_NAME[schedule[2]]
        if "（步行）" in where or waiting and waiting[1] not in (vehicle, "车"):
            return dict(view, waiting_for=waiting[1]) if waiting else view
        if departs and recorded <= now < departs.timestamp():
            return dict(view, waiting_for=waiting[1] if waiting else vehicle, departure=departs.timestamp())
    return dict(view, waiting_for=waiting[1]) if waiting else view


def waiting_text(view):
    text = "我还在等" + view["waiting_for"]
    if view.get("departure"):
        text += "，" + datetime.fromtimestamp(view["departure"], SHANGHAI).strftime("%H:%M") + " 出发"
    return text + "。"
