"""Offline regression checks. Run inside this directory with python -m unittest."""
import datetime as dt
import gzip
import hashlib
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import records
import web


class Sample:
    def __init__(self, feed):
        self.feed = feed

    def read(self, name, **args):
        label = args.get("region") or args.get("before") or args.get("query")
        return self.feed[label] + "\n—— 现在 16:20 · 在某个地方"

    @staticmethod
    def public_map():
        return {"regions": [{"id": "north", "name": "北山区"}, {"id": "new", "name": "新城"}],
                "places": [{"id": "garden", "name": "菜园", "region": "north", "hours": None},
                           {"id": "night", "name": "烧烤", "region": "north", "hours": ["17:00", "02:00"]}]}


def sample_ledger(feed, old=None):
    world = Sample({**dict.fromkeys(records.SEARCH.values(), ""), **feed})
    now = dt.datetime(2027, 1, 1, 16, 20, tzinfo=records.BEIJING)
    with patch("records.dt.datetime", wraps=dt.datetime) as clock:
        clock.now.return_value = now
        return records.ledger(world, old)


class BoardTest(unittest.TestCase):
    def test_wages(self):
        rows = ("· 菜园 garden（北山区 · 租地种菜、打零工 30 贝一班（07:00–17:00））步行 4 分钟\n"
                "· 烧烤 night（北山区 · 打零工 55 贝一班）打车 11 贝")
        w = Sample({"打零工": rows, "north": rows, "new": "这里没岗位"})
        table = records.prices(w)
        self.assertEqual([j["hours"] for j in table["jobs"]], [["17:00", "02:00"], ["07:00", "17:00"]])
        self.assertNotIn("步行", str(table))
        self.assertEqual(len(table["regions"]), 2)
        w.feed["打零工"] += "\n—— 还有 1 个更远的没列"
        with self.assertRaises(ValueError):
            records.prices(w)

    def test_income(self):
        row = records.extract("pay", "下班了：在拾力健身（海滨店）打零工（23:20–00:20），处理了 4 件活、没顾上 0 件，拿到 57 贝工钱（活都处理了，多给了 10 贝），另外拿了 3 贝小费，现在有 999 贝")
        self.assertEqual(row["tip"] + row["wage"], 60)
        self.assertNotIn("999", str(row))
        s = records.extract("sales", "在海鲜排档卖了 1 条小杂鱼、2 条鲭鱼，得到 35 贝，现在有 901 贝")
        self.assertEqual(sum(v["qty"] for v in s["items"]), 3)
        self.assertEqual(s["amount"], 35)
        self.assertIsNone(records.extract("sales", "某人说：在海鲜排档卖了 1 条黑鲷，得到 200 贝"))
        self.assertIsNone(records.extract("sales", "在海鲜排档卖了 1 张纸，得到 12 贝"))

    def test_history(self):
        world = Sample({"钓鱼：": "昨天 17:42  钓鱼：钓上来一条黑鲷（得到 1 条黑鲷）\n—— 更早的还没查：before=t_1",
                        "t_1": "前天 10:00  钓鱼：钩上空空的\n昨天 17:36  钓鱼：还没等到鱼咬钩就收回了竿\n昨天 17:36  钓鱼：还没等到鱼咬钩就收回了竿"})
        result = records.timeline(world, "catch", dt.date(2027, 1, 1), "2026-12-31", [2])
        self.assertEqual([r["outcome"] for r in result], ["提前收竿", "提前收竿", "上鱼"])
        self.assertEqual(records.dated("12-31", dt.date(2027, 1, 1)), dt.date(2026, 12, 31))
        day = {"date": "2026-12-31"}
        rows = {"catch": result, "cast": [{**day, "time": "17:36", "bait": "面饵"}] * 2 +
                [{**day, "time": "17:37", "bait": "活虾饵"}],
                "coast": [{**day, "time": "17:33", "site": "南湾"}]}
        self.assertEqual([r["estimate"] for r in records.fishing(rows)], [0.8, 0.8, 3])
        self.assertIsNone(records.extract("catch", "钓鱼：裁判称重后放回海里"))

    def test_filtered_purchase_page(self):
        feed = {"买了": "今天 11:00 买了 1 盒牛奶，花了 3 贝\n—— 更早的还没查：before=p_1",
                "p_1": "昨天 17:20 买了 1 盒鱼饵，花了 15 贝",
                "打窝": "昨天 17:29 在防波堤边撒了 2 份玉米窝料打窝",
                "开始：钓鱼": "昨天 17:30 开始：钓鱼（用鱼饵）",
                "钓鱼：": "昨天 17:31 钓鱼：钩上空空的"}
        full = sample_ledger(feed)
        updated = sample_ledger(feed, sample_ledger({}))
        self.assertEqual(updated, full)
        self.assertEqual(sample_ledger(feed, updated), full)
        data = updated["data"]
        self.assertEqual(sum(r.get("paid", 0) for r in data["supplies"]), 15)
        self.assertEqual(sum(r.get("estimate", 0) for r in data["supplies"] + data["catches"]), 3.5)

    def test_duplicate_shift_receipts(self):
        shift = "今天 00:20 下班了：在小店打零工（23:20–00:20），处理了 4 件活、没顾上 0 件，拿到 57 贝工钱，另外拿了 3 贝小费"
        query = records.SEARCH["pay"]
        feed = {query: shift + "\n—— 更早的还没查：before=s_1", "s_1": shift}
        full = sample_ledger(feed)
        pay = full["data"]["pay"]
        self.assertEqual(sum(r["wage"] + r["tip"] for r in pay), 60)
        other = shift.replace("00:20", "01:20").replace("23:20", "00:20")
        distinct = "\n".join([shift.replace("今天", "昨天"), shift, shift.replace("小店", "菜园"), other])
        self.assertEqual(len(sample_ledger({query: distinct})["data"]["pay"]), 4)
        legacy = [dict(pay[0], date="2026-12-30")] * 2 + pay * 2
        old = {"day": full["day"], "raw": {"pay": legacy}}
        updated = sample_ledger({query: shift}, old)
        self.assertEqual(updated["raw"]["pay"], [legacy[0], pay[0]])
        self.assertEqual(updated["data"]["pay"], updated["raw"]["pay"])
        with self.assertRaisesRegex(ValueError, "coverage"):
            sample_ledger({query: other + "\n" + other}, updated)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            sample_ledger({query: shift + "\n" + shift.replace("57 贝", "47 贝")})

    def test_filtered_page_still_checks_cursor_and_budget(self):
        page = "今天 11:00 买了 1 盒牛奶，花了 3 贝\n—— 更早的还没查：before=p_1"
        world = Sample({"买了": page, "p_1": page})
        with self.assertRaisesRegex(ValueError, "repeated cursor"):
            records.timeline(world, "purchase", dt.date(2027, 1, 1), "2026-12-31", [2])
        with self.assertRaisesRegex(ValueError, "budget"):
            records.timeline(world, "purchase", dt.date(2027, 1, 1), "2026-12-31", [1])

    def test_stale_snapshot(self):
        import source
        with tempfile.TemporaryDirectory() as folder, patch("source.prices", side_effect=ValueError("private")):
            s = source.Snapshots(Path(folder), None)
            s.values["prices"] = {"updated": 1, "data": {"safe": 1}}
            s.get("prices")
            with s.locks["prices"]:
                pass
            value = s.get("prices")
            self.assertTrue(value["delayed"])
            self.assertEqual(value["data"], {"safe": 1})
            self.assertNotIn("private", str(value))

    def test_access(self):
        key = b"test-only"
        s = web.serve(hashlib.sha256(key).hexdigest(), port=0, reader=lambda k: {"data": k})
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        url = f"http://127.0.0.1:{s.server_port}/tinglan/"
        headers = {"Origin": web.ORIGIN, "X-Board": "1"}
        def fetch(path, body=None, **extra):
            req = urllib.request.Request(url + path, data=body, headers={**headers, **extra})
            try:
                return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=3)
            except urllib.error.HTTPError as e:
                return e
        self.assertEqual(fetch("api/prices").status, 200)
        script = fetch("board.js", **{"Accept-Encoding": "gzip"})
        self.assertEqual(script.headers["Content-Encoding"], "gzip")
        self.assertTrue(gzip.decompress(script.read()).startswith(b'"use strict";'))
        self.assertEqual(fetch("board.js", **{"Accept-Encoding": "gzip",
                                             "If-None-Match": script.headers["ETag"]}).status, 304)
        self.assertEqual(fetch("api/ledger").status, 401)
        self.assertEqual(fetch("api/login", key, Origin="https://other.example").status, 403)
        self.assertEqual(fetch("api/login", b"wrong").status, 403)
        cookie = fetch("api/login", key).headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        headers["Cookie"] = cookie.partition(";")[0]
        r = fetch("api/ledger")
        self.assertIn("no-store", r.headers["Cache-Control"])
        self.assertEqual(json.load(r)["data"], "ledger")
        self.assertEqual(fetch("api/logout", b"").status, 200)
        self.assertEqual(fetch("api/ledger").status, 401)
        self.assertEqual(fetch("../source.py").status, 404)

    def test_session_limit(self):
        auth = web.Access("f" * 64)
        for _ in range(10):
            self.assertEqual(auth.login("1", b"bad")[0], 403)
        self.assertEqual(auth.login("1", b"bad")[0], 429)
        self.assertEqual(auth.login("2", b"bad")[0], 403)

    def test_supplies_and_seaweed(self):
        self.assertIsNone(records.extract("purchase", "买了 1 盒牛奶，花了 3 贝"))
        bought = records.extract("purchase", "买了 4 袋面饵，花了 32 贝")
        self.assertEqual(bought["paid"], 32)
        self.assertNotIn("estimate", bought)
        chum = records.extract("chum", "在防波堤边撒了 1 份玉米窝料打窝")
        self.assertEqual(chum["estimate"], 1)
        self.assertNotIn("paid", chum)
        self.assertEqual(records.extract("catch", "钓鱼：等了好一会儿，只钓上来一缕海草"),
                         {"outcome": "海草"})


if __name__ == "__main__":
    unittest.main()
