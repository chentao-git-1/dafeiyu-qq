"""Read-only Fish World data. Only explicitly selected fields leave this module."""
from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.request
from collections import Counter, deque
from pathlib import Path

BEIJING = dt.timezone(dt.timedelta(hours=8))
BASE = "https://api.yuyuworld.com/v1/"
SINCE = "2026-12-01"
CLOCK = r"(?:[01]\d|2[0-3]):[0-5]\d"
SPAN = rf"({CLOCK})[–—\-~至]({CLOCK})"
STAMP = re.compile(rf"(?:(今天|昨天|前天|大前天|(?:\d{{4}}-)?\d{{2}}-\d{{2}})\s+)?({CLOCK})\s+(.+)")
WAGE = re.compile(r"打零工\s*(\d+)\s*贝一班(?:（" + SPAN + r"）)?")
SHIFT = re.compile(r"下班了：在([^，。#\n]{1,24}?)打零工（" + SPAN +
                   r"），处理了\s*(\d+)\s*件活、没顾上\s*(\d+)\s*件，拿到\s*(\d+)\s*贝工钱")
SALE = re.compile(r"在(海鲜排档|(?:青螺屿)?(?:潮头渔村|渔村)?杂货铺)卖了\s*([^，。#]{1,240})，得到\s*(\d+)\s*贝")
FISH = re.compile(r"(\d+)\s*条([\u3400-\u9fff·]{1,14})")
BAITS = {"鱼饵": 1.5, "面饵": 0.8, "沙蚕": 2.5, "活虾饵": 3, "鱿鱼条": 3}
CHUM = {"玉米窝料": 1, "海藻窝料": 1.5, "虾粉窝料": 2, "鱼糜窝料": 2,
        "磷虾窝料": 2.5, "贝肉窝料": 3, "老范秘制窝料": 4}
SEARCH = {"pay": "下班了：在", "sales": "卖了", "catch": "钓鱼：",
          "cast": "开始：钓鱼", "coast": "到达：海边·", "purchase": "买了", "chum": "打窝"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class World:
    """Calls only the fixed public map, world_find and world_history. No user parameters."""
    def __init__(self, credential: Path):
        self.key = json.loads(credential.read_text(encoding="utf-8-sig"))["key"]
        self.client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.requests = deque(maxlen=16)

    def public_map(self):
        with self.client.open(BASE + "public/map", timeout=9) as reply:
            return json.loads(reply.read(4_000_000))

    def read(self, tool, **args):
        if tool not in ("world_find", "world_history"):
            raise ValueError("read-only")
        # Keep room for the character's own calls on long initial imports.
        if len(self.requests) == self.requests.maxlen:
            time.sleep(max(0, self.requests[0] + 62 - time.monotonic()))
        self.requests.append(time.monotonic())
        payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": tool, "arguments": args}}
        headers = {"Authorization": "Bearer " + self.key, "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        req = urllib.request.Request(BASE + "mcp", data=json.dumps(payload).encode(), headers=headers)
        with self.client.open(req, timeout=10) as reply:
            raw = reply.read(1_000_000).decode()
        if not raw.lstrip().startswith("{"):
            raw = next(x[5:].strip() for x in raw.splitlines() if x.startswith("data:"))
        result = json.loads(raw)["result"]
        text = "\n".join(x["text"] for x in result["content"] if x.get("type") == "text")
        if result.get("isError") or not text or text.lstrip().startswith("[E_"):
            raise ValueError("world response unavailable")
        return text


def prices(world):
    city = world.public_map()
    regions = {r["id"]: r["name"] for r in city["regions"]}
    places = {p["id"]: p for p in city["places"]}
    total = world.read("world_find", query="打零工")
    expected = sum(l.startswith("· ") for l in total.splitlines())
    more = re.search(r"还有\s*(\d+)\s*个更远的没列", total)
    expected += int(more[1]) if more else 0
    jobs = {}
    for region in regions:
        block = world.read("world_find", region=region)
        if "没列" in block or "—— 现在" not in block:
            raise ValueError("incomplete region")
        for line in block.splitlines():
            if not line.startswith("· ") or "打零工" not in line:
                continue
            match = WAGE.search(line)
            place = re.search(r"\s([a-z0-9-]+)（", line)
            if not place or not match or place[1] not in places:
                raise ValueError("unrecognized wage")
            site = places[place[1]]
            if site["region"] != region or site["id"] in jobs:
                raise ValueError("place mismatch")
            hours = [match[2], match[3]] if match[2] else site["hours"]
            if hours and (len(hours) != 2 or not all(re.fullmatch(CLOCK, t) for t in hours)):
                raise ValueError("unsupported hours")
            jobs[site["id"]] = {"id": site["id"], "name": site["name"], "region": region,
                                "pay": int(match[1]), "hours": hours, "shiftHours": bool(match[2])}
    if not expected or len(jobs) != expected:
        raise ValueError("city count mismatch")
    return {"regions": regions, "jobs": sorted(jobs.values(), key=lambda j: -j["pay"])}


def dated(label, today):
    if not label:
        return today
    if label in ("今天", "昨天", "前天", "大前天"):
        return today - dt.timedelta(days=("今天", "昨天", "前天", "大前天").index(label))
    if len(label) == 10:
        return dt.date.fromisoformat(label)
    for year in range(today.year, today.year - 5, -1):
        try:
            day = dt.date.fromisoformat(f"{year}-{label}")
            if day <= today:
                return day
        except ValueError:
            continue
    raise ValueError("unknown date")


def extract(kind, text):
    if kind == "pay" and (m := SHIFT.match(text)):
        tip = re.search(r"另外拿了\s*(\d+)\s*贝小费", text)
        return {"shop": m[1], "start": m[2], "end": m[3], "done": int(m[4]),
                "missed": int(m[5]), "wage": int(m[6]), "tip": int(tip[1]) if tip else 0}
    if kind == "sales" and (m := SALE.match(text)):
        items = [FISH.fullmatch(t.strip()) for t in m[2].split("、")]
        if items and all(items):
            return {"shop": m[1], "amount": int(m[3]),
                    "items": [{"name": t[2], "qty": int(t[1])} for t in items]}
    if kind == "coast" and (m := re.match(r"到达：海边·(南湾|北堤)", text)):
        return {"site": m[1]}
    if kind == "cast" and (m := re.match(r"开始：钓鱼（用([\u3400-\u9fff]{1,10})）", text)):
        return {"bait": m[1]}
    if kind == "purchase" and (m := re.match(r"买了\s*(\d+)\s*(盒|袋)([\u3400-\u9fff]{1,12})，花了\s*(\d+)\s*贝", text)):
        if m[3] in BAITS or m[3] in CHUM:
            return {"item": m[3], "qty": int(m[1]), "unit": m[2], "paid": int(m[4])}
    if kind == "chum" and (m := re.match(r"在[\u3400-\u9fff·]{1,14}撒了\s*(\d+)\s*份([\u3400-\u9fff]{1,12})打窝", text)):
        if m[2] in CHUM:
            return {"item": m[2], "qty": int(m[1]), "unit": "份", "estimate": int(m[1])*CHUM[m[2]]}
    if kind == "catch" and text.startswith("钓鱼："):
        if "裁判" in text or "放回" in text:
            return None
        fish = re.search(r"（得到\s*1\s*条([\u3400-\u9fff·]{1,14})）", text)
        if fish:
            return {"outcome": "上鱼", "fish": fish[1]}
        if "还没等到鱼咬钩" in text:
            return {"outcome": "提前收竿"}
        if "钓上来一缕海草" in text:
            return {"outcome": "海草"}
        if re.search("空空|什么也没有|什么都没有|没钓到|空竿", text):
            return {"outcome": "空竿"}
        return {"outcome": "待核对"}
    return None


def shift_key(row):
    return row["date"], row["shop"], row["start"], row["end"]


def unique_shifts(rows):
    shifts = {}
    for row in rows:
        first = shifts.setdefault(shift_key(row), row)
        if any(first[k] != row[k] for k in ("wage", "tip", "done", "missed")):
            raise ValueError("conflicting shift receipts")
    return list(shifts.values())


def timeline(world, kind, today, since, budget):
    """Game returns oldest first inside a page. Never deduplicate same-minute casts."""
    before, pages = {}, []
    while True:
        if budget[0] <= 0:
            raise ValueError("initial history budget reached")
        budget[0] -= 1
        body = world.read("world_history", query=SEARCH[kind], limit=30, **before)
        if "—— 现在" not in body:
            raise ValueError("incomplete history")
        rows, older = [], False
        for line in body.splitlines():
            stamp = STAMP.fullmatch(line.strip())
            if not stamp:
                continue
            day = dated(stamp[1], today).isoformat()
            if day < since:
                older = True
                continue
            if result := extract(kind, stamp[3]):
                rows.append({"date": day, "time": stamp[2], **result})
        pages.append(rows)
        cursor = re.search(r"^—— .*?before=([\w-]+)", body, flags=re.M)
        # A page can contain only unrelated purchases while older bait receipts are in range.
        if older or not cursor:
            break
        if before.get("before") == cursor[1]:
            raise ValueError("repeated cursor")
        before = {"before": cursor[1]}
    rows = [r for page in reversed(pages) for r in page]
    return unique_shifts(rows) if kind == "pay" else rows


def stamp(row):
    return dt.datetime.fromisoformat(row["date"] + "T" + row["time"])


def fishing(rows):
    casts = list(rows["cast"])
    report = []
    for catch in rows["catch"]:
        at = stamp(catch)
        row = catch.copy()
        match = next((i for i, c in enumerate(casts)
                      if dt.timedelta() <= at - stamp(c) <= dt.timedelta(minutes=5)), None)
        if match is not None:
            cast = casts.pop(match)
            row.update(bait=cast["bait"], start=cast["time"], estimate=BAITS.get(cast["bait"]))
            at = stamp(cast)
        beach = next((r for r in reversed(rows["coast"]) if dt.timedelta() <= at - stamp(r)
                      <= dt.timedelta(hours=3)), None)
        if beach:
            row["site"] = beach["site"]
        report.append(row)
    return report


def ledger(world, old=None):
    today = dt.datetime.now(BEIJING).date()
    last = dt.date.fromisoformat(old["day"]) if old else None
    budget = [max(40, (today - (last or dt.date.fromisoformat(SINCE))).days * 6)]
    rows = {}
    for kind in SEARCH:
        existing = last and kind in old["raw"]
        source = old["raw"][kind] if existing else []
        since = max(SINCE, (last - dt.timedelta(days=1)).isoformat()) if existing else SINCE
        fresh = timeline(world, kind, today, since, budget)
        retained = [r for r in source if r["date"] < since]
        if kind == "pay":
            # Old snapshots may count replays both inside and outside the refresh window.
            retained = unique_shifts(retained)
            previous = {shift_key(r) for r in source if r["date"] >= since}
            missing = previous.difference(map(shift_key, fresh))
        else:
            previous = Counter(r["date"] for r in source if r["date"] >= since)
            missing = previous - Counter(r["date"] for r in fresh)
        if missing:
            raise ValueError("history coverage decreased")
        rows[kind] = retained + fresh
    if dt.datetime.now(BEIJING).date() != today:
        raise ValueError("midnight during update")
    return {"day": today.isoformat(), "raw": rows, "data": {
        "since": SINCE, "pay": rows["pay"], "sales": rows["sales"], "catches": fishing(rows),
        "supplies": sorted(rows["purchase"] + rows["chum"], key=stamp),
        "baits": BAITS, "priceDate": "2026-12-24"}}
