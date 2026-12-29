#!/usr/bin/env python3
"""每天早上 09:00 给主人发一条用量早报。"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import time
import urllib.request
from pathlib import Path

from dafeiyu_alerts import qq_result
from dafeiyu_daily import summary

DATA = Path("/root/workspace/napcat/astrbot/data")
OWNER = 7000000001
TZ = dt.timezone(dt.timedelta(hours=8))
STATE = "/var/lib/dafeiyu-report/state.json"
BALANCE = DATA / "plugin_data/astrbot_plugin_dafeiyu_balance/state.json"
DIARIES = DATA / "plugin_data/dafeiyu_life/diaries"
MEM_DB = DATA / "plugin_data/astrbot_plugin_memory_system/memory_system.db"
BACKUPS = Path("/root/backups/dafeiyu")


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def load_state() -> dict:
    try:
        return json.loads(Path(STATE).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save_state(state):
    path = Path(STATE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)



def balance() -> tuple[str, str]:
    try:
        d = json.loads(BALANCE.read_text(encoding="utf-8"))
        return str(d["last_balance"] if d.get("last_balance") is not None else "?"), str(d.get("last_checked_at") or "")
    except Exception:  # noqa: BLE001
        return "?", ""




def daily_memories() -> int | None:
    try:
        con = sqlite3.connect(f"file:{MEM_DB}?mode=ro", uri=True, timeout=10)
        since = time.time() - 86400
        n = con.execute(
            "select count(*) from memories where source='nightly' and created_at>=?", (since,)
        ).fetchone()[0]
        con.close()
        return int(n)
    except Exception:  # noqa: BLE001
        return None


def latest_backup() -> str:
    try:
        files = sorted(BACKUPS.glob("dafeiyu-*.tar.gz"), key=lambda p: p.stat().st_mtime)
        if not files:
            return "无"
        return dt.datetime.fromtimestamp(files[-1].stat().st_mtime, TZ).strftime("%m-%d %H:%M")
    except Exception:  # noqa: BLE001
        return "无"


def latest_diary() -> str:
    try:
        files = sorted(DIARIES.glob("*.json"))
        if not files:
            return "没写"
        data = json.loads(files[-1].read_text(encoding="utf-8"))
        return f"{data.get('date')}（{len(data.get('text', ''))} 字）"
    except Exception:  # noqa: BLE001
        return "没写"


def send(text: str) -> str:
    payload = json.dumps({"user_id": OWNER, "message": text}, ensure_ascii=False).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:5700/send_private_msg",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    result = qq_result(req, 15)
    log(f"OneBot 通知结果 {result}")
    return result


def build_report(now, state):
    bal, _ = balance()
    memories = daily_memories()
    delta = ""
    try:
        if state.get("balance") is not None:
            delta = f"（较上次 {float(bal)-float(state['balance']):+.2f} 元）"
    except (TypeError, ValueError):
        pass
    lines = [
        f"【大肥鱼日报 {now:%m-%d}】过去 24 小时",
        f"余额 {bal} 元{delta}",
        *summary(DATA, OWNER, now.timestamp()),
        f"最近日记 {latest_diary()}",
        f"昨晚新增记忆 {memories} 条" if memories is not None else "昨晚记忆统计暂缺",
        f"最近备份 {latest_backup()}",
    ]
    return "\n".join(lines), bal

def main() -> int:
    now = dt.datetime.now(TZ)
    day = now.date().isoformat()
    state = load_state()
    if state.get("sent_at") and dt.datetime.fromtimestamp(state["sent_at"], TZ).date() == now.date():
        log("今日日报已有发送记录，跳过重复调用")
        return 0
    if state.get("attempt_day") == day and state.get("delivery") in ("pending", "unknown", "sent"):
        log("今日已尝试发送日报，跳过重复调用")
        return 0 if state["delivery"] == "sent" else 1
    body, bal = build_report(now, state)
    state.update(attempt_day=day, delivery="pending", attempted_at=now.timestamp())
    save_state(state)
    state["delivery"] = send(body)
    if state["delivery"] == "sent":
        state.update(balance=bal, sent_at=time.time())
    save_state(state)
    return 0 if state["delivery"] == "sent" else 1


if __name__ == "__main__":
    raise SystemExit(main())
