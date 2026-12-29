"""Read only numeric traffic counters. Alert on a surge, never reject chat here."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from dafeiyu_alerts import notify_once

WINDOW = 300
THRESHOLD = 20


def signal_count(path, now):
    try:
        burst = json.loads(path.read_text(encoding="utf-8"))
        if 0 <= now - burst["at"] <= 75 and type(burst["count"]) is int:
            return max(0, burst["count"])
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return 0


def suppressed_count(directory, now):
    return signal_count(Path(directory) / "suppressed.json", now)


def recent_count(directory, now):
    directory = Path(directory)
    live = signal_count(directory / "traffic.json", now)
    try:
        uri = (directory / "experience.db").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            count, = db.execute("SELECT count(*) FROM experience_turns WHERE received>? AND received<=?",
                                (now-WINDOW, now)).fetchone()
    except sqlite3.Error:
        if live:
            return live
        raise
    # The on-admission counter and completed rows cover the same turns.
    return max(count, live)


def observe(state, count, now, send, persist, log, *, suppressed=0):
    row = state.setdefault("traffic", {})
    row.update(last_check=now, count=count, suppressed_signal=suppressed)
    if max(count, suppressed) < THRESHOLD:
        if row.get("active") and now - row.get("last_high", now) >= 600:
            row["active"] = False
            state.get("notifications", {}).pop("traffic", None)
            log("对话流量已恢复")
        return
    detail = f"近 5 分钟进入了 {count} 轮对话"
    if suppressed:
        detail += f"，另有 {suppressed} 条高频私聊因积压被拦截"
    if not row.get("active"):
        log("对话流量异常，" + detail)
        row.update(active=True, started=now)
    row["last_high"] = now
    if now - row.get("last_sent_at", 0) < 3600:
        return
    text = f"【大肥鱼监控】{detail}。请留意机器人互相回复或消息积压。"
    if notify_once(state, "traffic", text, now, send, persist):
        row["last_sent_at"] = now
