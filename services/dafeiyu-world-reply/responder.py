#!/usr/bin/env python3
"""让陈听澜自动回应鱼世界里别人的话。

轮询 /v1/notify → 遇到 talk / message / note → 调 world_now 看原话 →
用当前模型按人设生成一句回复 → 调 world_say 说出去。

限制：每轮最多处理 3 条、每小时最多 8 条、每天最多 20 条；23:30–07:00 不回复；
同一条鱼 10 分钟内不重复回；事件超过 20 分钟就跳过。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import signal
import sqlite3
import time
import urllib.parse
import urllib.request

CONFIG = "/etc/dafeiyu-world-notify/config.json"
STATE = "/var/lib/dafeiyu-world-reply/state.json"
DB = "/root/workspace/napcat/astrbot/data/data_v4.db"
MODEL = "deepseek-flash"
TZ = dt.timezone(dt.timedelta(hours=8))

KINDS = {"talk", "message", "note"}
MAX_PER_CYCLE = 3
MAX_PER_HOUR = 8
MAX_PER_DAY = 20
SAME_FISH_GAP = 600
EVENT_TTL = 1200
QUIET_START = (23, 30)
QUIET_END = (7, 0)
INTERVAL = 60

stop = False


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def load_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else dict(default)
    except Exception:  # noqa: BLE001
        return dict(default)


def save_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


def http_json(url: str, headers: dict, payload: dict | None = None, timeout: int = 30):
    data = json.dumps(payload).encode() if payload is not None else None
    if payload is not None:
        headers = dict(headers, **{"Content-Type": "application/json"})
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def mcp_call(key: str, name: str, arguments: dict) -> str:
    url = "https://api.yuyuworld.app/v1/mcp"
    headers = {
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "world-reply", "version": "0.1"}}}
    http_json(url, headers, init)
    body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": name, "arguments": arguments}}
    result = http_json(url, headers, body)
    content = result.get("result", {}).get("content", [])
    return "".join(c.get("text", "") for c in content if isinstance(c, dict))


def persona() -> str:
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
        row = con.execute(
            "select system_prompt from personas where persona_id='大肥鱼' order by id limit 1"
        ).fetchone()
        con.close()
        return (row[0] if row else "")[:3000]
    except Exception:  # noqa: BLE001
        return ""


def llm_reply(key: str, event: dict, world: str) -> dict | None:
    system = (persona() + "\n\n" if persona() else "") + (
        "你正在鱼的世界里生活。看完世界现状后，决定要不要回应刚发生的事。"
        "只输出一个 JSON 对象：{\"reply\": true 或 false, \"fish\": \"名字#编号\", "
        "\"text\": \"不超过 60 字的自然回复\", \"end\": true 或 false}。"
        "不想回就输出 {\"reply\": false}。只能引用世界现状里真实出现的内容，不编造。"
    )
    prompt = (
        f"刚发生：{event.get('text', '')}\n\n世界现状：\n{world[:6000]}"
    )
    body = {
        "model": MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "max_tokens": 400,
        "thinking": {"type": "disabled"},
    }
    data = http_json(
        "https://api.deepseek.com/v1/chat/completions",
        {"Authorization": "Bearer " + key},
        body,
        timeout=60,
    )
    text = (data.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
    start = text.find("{")
    if start < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[start:])
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001
        return None


def in_quiet(now: dt.datetime) -> bool:
    start = now.replace(hour=QUIET_START[0], minute=QUIET_START[1], second=0, microsecond=0)
    end = now.replace(hour=QUIET_END[0], minute=QUIET_END[1], second=0, microsecond=0)
    return now >= start or now < end


def run_cycle(cfg: dict, state: dict) -> dict:
    key = cfg["key"]
    cursor = state.get("cursor", "")
    url = cfg.get("api", "https://api.yuyuworld.app/v1/notify")
    data = http_json(
        url + (("?cursor=" + urllib.parse.quote(cursor)) if cursor else ""),
        {"Authorization": "Bearer " + key, "Accept": "application/json"},
        timeout=20,
    )
    items = [x for x in (data.get("items") or []) if isinstance(x, dict)]
    state["cursor"] = data.get("cursor") or cursor
    state["cycles"] = int(state.get("cycles") or 0) + 1

    now = dt.datetime.now(TZ)
    now_ts = now.timestamp()
    if items:
        kinds = {}
        for item in items:
            kinds[item.get("kind")] = kinds.get(item.get("kind"), 0) + 1
        log(f"本轮 {len(items)} 条事件：{kinds}")
    elif state["cycles"] % 30 == 0:
        log(f"心跳：连续 {state['cycles']} 轮无事件（cursor={state['cursor']}）")

    if in_quiet(now):
        if items:
            log("安静时段，等待：不回复")
        return state

    hour_marks = [t for t in state.get("recent", []) if now_ts - t < 3600]
    day_marks = [t for t in state.get("daily", []) if now_ts - t < 86400]
    if len(hour_marks) >= MAX_PER_HOUR or len(day_marks) >= MAX_PER_DAY:
        if items:
            log(f"触发频率上限（本小时 {len(hour_marks)} / 今天 {len(day_marks)}），本轮不回复")
        state["recent"], state["daily"] = hour_marks, day_marks
        return state

    handled = 0
    for item in items:
        if handled >= MAX_PER_CYCLE:
            log(f"单轮上限 {MAX_PER_CYCLE} 条，剩余事件留到下一轮")
            break
        kind = item.get("kind")
        if kind not in KINDS:
            log(f"跳过（类型 {kind} 不自动回）：{str(item.get('text',''))[:40]}")
            continue
        t_ms = item.get("t") or 0
        if t_ms and now_ts - t_ms / 1000 > EVENT_TTL:
            log(f"跳过（事件已超过 20 分钟）：{str(item.get('text',''))[:40]}")
            continue
        last_by_fish = state.get("last_fish", {})
        if now_ts - float(last_by_fish.get(_fish_of(item), 0)) < SAME_FISH_GAP:
            log(f"跳过（同一条鱼 10 分钟内已回）：{_fish_of(item)}")
            continue
        try:
            world = mcp_call(key, "world_now", {})
            decision = llm_reply(key, item, world)
        except Exception as error:  # noqa: BLE001
            log(f"处理事件失败：{error}")
            continue
        if not decision or not decision.get("reply"):
            log(f"决定不回：{item.get('text','')[:40]}")
            continue
        fish = str(decision.get("fish") or "").strip()
        text = str(decision.get("text") or "").strip()
        if not fish or not text:
            continue
        try:
            result = mcp_call(key, "world_say", {
                "fish": fish, "text": text[:200], "end": bool(decision.get("end")),
            })
            log(f"已回复 {fish}：{text[:60]} -> {result[:60]}")
        except Exception as error:  # noqa: BLE001
            log(f"world_say 失败：{error}")
            continue
        handled += 1
        now_ts = time.time()
        hour_marks.append(now_ts)
        day_marks.append(now_ts)
        last_by_fish[_fish_of(item)] = now_ts
        state["last_fish"] = last_by_fish
        time.sleep(2)

    state["recent"], state["daily"] = hour_marks[-50:], day_marks[-200:]
    return state


def _fish_of(item: dict) -> str:
    text = str(item.get("text") or "")
    match = re.search(r"([^\s#，。、]{1,12}#\d{2,})", text)
    return match.group(1) if match else "unknown"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    def _stop(*_):
        global stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    cfg = load_json(CONFIG, {})
    if not cfg.get("key"):
        log("缺少鱼的世界密钥")
        return 2
    state = load_json(STATE, {"cursor": "", "recent": [], "daily": [], "last_fish": {}})

    if args.dry_run:
        world = mcp_call(cfg["key"], "world_now", {})
        print(world[:1500])
        return 0

    log("自动回应服务启动")
    while not stop:
        try:
            state = run_cycle(cfg, state)
            save_json(STATE, state)
        except Exception as error:  # noqa: BLE001
            log(f"本轮失败：{error}")
        if args.once:
            break
        for _ in range(INTERVAL):
            if stop:
                break
            time.sleep(1)
    log("自动回应服务退出")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
