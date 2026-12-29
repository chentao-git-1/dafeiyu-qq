#!/usr/bin/env python3
"""大肥鱼健康监控：面板 / 容器 / OneBot 三项，连续两次失败就私聊主人。"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from watchdog_errors import check_recent_errors
from dafeiyu_alerts import check_health, notify_once, qq_result
from dafeiyu_traffic import observe as observe_traffic, recent_count, suppressed_count

PANEL = "http://127.0.0.1:6185/"
ONEBOT = "http://127.0.0.1:5700/get_status"
OWNER = 7000000001
INTERVAL = 300
STATE_PATH = "/var/lib/dafeiyu-watch/state.json"
FAIL_THRESHOLD = 2
CONTAINERS = ("dafeiyu-astrbot", "napcat-qq-7000000002")
BALANCE_DIR = "/root/workspace/napcat/astrbot/data/plugin_data/astrbot_plugin_dafeiyu_balance"
BALANCE_EVERY = 1800
BALANCE_WARN = 10.0
BALANCE_URGENT = 5.0
ERROR_LOG_EVERY = 600
ERROR_LOG_LIMIT = 3


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def http_ok(url: str, timeout: int = 5) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 400, f"HTTP {resp.status}"
    except Exception as error:  # noqa: BLE001
        return False, type(error).__name__


def onebot_online() -> tuple[bool, str]:
    req = urllib.request.Request(
        ONEBOT,
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return bool(body.get("data", {}).get("online")), "online" if body.get("data", {}).get("online") else "offline"
    except Exception as error:  # noqa: BLE001
        return False, type(error).__name__


def container_state(name: str) -> tuple[bool, str]:
    try:
        out = subprocess.run(
            ["docker", "inspect", name, "--format", "{{.State.Status}}/{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}"],
            capture_output=True, text=True, timeout=15,
        )
        state = out.stdout.strip()
        ok = state.startswith("running") and not state.endswith("unhealthy")
        return ok, state or out.stderr.strip()[:80]
    except Exception as error:  # noqa: BLE001
        return False, type(error).__name__


def notify(text: str) -> str:
    payload = json.dumps({"user_id": OWNER, "message": text}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:5700/send_private_msg",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    result = qq_result(req, 10)
    log(f"OneBot 通知结果 {result}")
    return result


def load_state() -> dict:
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return {"failures": 0, "alerting": False}


def save_state(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False)
    os.replace(tmp, STATE_PATH)


def check() -> list[str]:
    problems = []
    ok, detail = http_ok(PANEL)
    if not ok:
        problems.append(f"面板 {detail}")
    ok, detail = onebot_online()
    if not ok:
        problems.append(f"OneBot {detail}")
    for name in CONTAINERS:
        ok, detail = container_state(name)
        if not ok:
            problems.append(f"{name} {detail}")
    return problems


def read_balance() -> tuple[float, float]:
    """从余额插件状态文件读取 (余额, 采集时间)。"""
    try:
        for name in os.listdir(BALANCE_DIR):
            if not name.endswith(".json"):
                continue
            with open(os.path.join(BALANCE_DIR, name), "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if "last_balance" in data:
                return float(data["last_balance"]), float(data.get("last_checked_at") or 0)
    except Exception as error:  # noqa: BLE001
        log(f"读取余额失败：{error}")
    return 0.0, 0.0


def check_balance(state: dict) -> None:
    now = time.time()
    bal_state = state.setdefault("balance", {"history": [], "last_check": 0, "last_alert": 0})
    if now - float(bal_state.get("last_check") or 0) < BALANCE_EVERY:
        return
    balance, checked = read_balance()
    bal_state["last_check"] = now
    if not checked or now - checked > 3600:
        log("余额数据过期，本轮跳过")
        return
    history = [h for h in bal_state.get("history", []) if isinstance(h, list) and len(h) == 2 and now - h[0] <= 7 * 86400]
    history.append([now, balance])
    bal_state["history"] = history[-500:]

    burn = 0.8
    if len(history) >= 2:
        first, last = history[0], history[-1]
        days = (last[0] - first[0]) / 86400
        if days >= 0.5 and first[1] > last[1]:
            burn = (first[1] - last[1]) / days
    days_left = balance / max(burn, 0.05)

    level = "urgent" if balance < BALANCE_URGENT else ("warn" if balance < BALANCE_WARN else "")
    if not level:
        for label in ("warn", "urgent"):
            state.get("notifications", {}).pop("balance_" + label, None)
    if level:
        gap = 6 * 3600 if level == "urgent" else 86400
        if now - float(bal_state.get("last_alert") or 0) >= gap:
            confirmed = notify_once(state, "balance_" + level, (
                f"【余额提醒】DeepSeek 余额 {balance:.2f} 元，按近期每天约 {burn:.2f} 元算，"
                f"预计还能用 {days_left:.0f} 天。"
            ), now, notify, save_state, repeat=gap)
            if not confirmed:
                return
            bal_state["last_alert"] = now
            log(f"余额提醒已发送：{balance:.2f} 元，约 {days_left:.0f} 天")
    state["balance"] = bal_state


def check_error_rate(state: dict) -> None:
    def send(text):
        # An unconfirmed delivery is not retried for the same alert window.
        now = time.time()
        row = state.get("notifications", {}).get("errors", {})
        if now - row.get("last_attempt_at", 0) >= 3600:
            row.clear()
        return notify_once(state, "errors", text, now, notify, save_state, repeat=3600)
    check_recent_errors(state, send, log, interval=ERROR_LOG_EVERY, threshold=ERROR_LOG_LIMIT)


def poll(state, now):
    if now - state.get("checked_at", 0) >= INTERVAL:
        check_health(state, check(), now, FAIL_THRESHOLD, notify, save_state, log)
        for task in (check_balance, check_error_rate):
            try:
                task(state)
            except Exception as error:
                log(f"{task.__name__} 异常 {type(error).__name__}")
        state["checked_at"] = now
    try:
        directory = os.path.join(os.path.dirname(BALANCE_DIR), "dafeiyu_dialogue")
        count = recent_count(directory, now)
        observe_traffic(state, count, now, notify, save_state, log,
                        suppressed=suppressed_count(directory, now))
        state.pop("traffic_unavailable", None)
    except Exception as error:
        if not state.get("traffic_unavailable"):
            log(f"流量统计暂缺 {type(error).__name__}")
        state["traffic_unavailable"] = True
    save_state(state)

def main() -> None:
    log("健康监控启动，已启用回执核验和流量预警")
    state = load_state()
    while True:
        try:
            poll(state, time.time())
        except Exception as error:
            log(f"监控检查异常 {type(error).__name__}")
        time.sleep(30)


if __name__ == "__main__":
    main()
