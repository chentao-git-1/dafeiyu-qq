#!/usr/bin/env python3
"""鱼的世界 /v1/notify 提醒转发服务（分级版）。

- 紧急事件（门铃、零工、好友申请）立即私聊转发给主人；
- 普通事件（当面说话、消息、留言）攒 10 分钟合成一条，避免刷屏；
- 23:00–07:00 只推紧急，普通事件留到早上一起发；
- 只读接口，不替她做任何事。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULTS = {
    "api": "https://api.yuyuworld.app/v1/notify",
    "onebot": "http://127.0.0.1:5700",
    "owner_qq": 0,
    "urgent": ["doorbell", "work", "friend_request"],
    "normal": ["talk", "message", "note"],
    "interval": 30,
    "digest_minutes": 10,
    "quiet_start": "23:00",
    "quiet_end": "07:00",
    "prefix": "【鱼的世界】",
    "timeout": 15,
}

stop = False


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def load_json(path: str, default: dict) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else dict(default)
    except FileNotFoundError:
        return dict(default)
    except (OSError, ValueError) as exc:
        log(f"读取 {path} 失败: {exc}")
        return dict(default)


def save_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


def http_json(url: str, headers: dict, payload: dict | None = None, timeout: int = 15):
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = dict(headers, **{"Content-Type": "application/json"})
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))


def send_private(cfg: dict, text: str) -> None:
    payload = {"user_id": int(cfg["owner_qq"]), "message": text}
    status, _, body = http_json(cfg["onebot"] + "/send_private_msg", {}, payload, cfg["timeout"])
    if status != 200 or body.get("status") != "ok":
        raise RuntimeError(f"NapCat 发送失败: {status} {body}")


def in_quiet_hours(cfg: dict, now: dt.datetime) -> bool:
    try:
        start = dt.datetime.strptime(cfg["quiet_start"], "%H:%M").time()
        end = dt.datetime.strptime(cfg["quiet_end"], "%H:%M").time()
    except (KeyError, ValueError):
        return False
    current = now.time()
    if start <= end:
        return start <= current < end
    return current >= start or current < end


def compose(cfg: dict, entries: list, urgent: bool) -> str:
    lines = [f"{e['time']} {e['text']}".strip() for e in entries if e.get("text")]
    if not lines:
        return ""
    head = cfg["prefix"] + ("（急）" if urgent else "")
    return head + "\n" + "\n".join(lines)


def run_once(cfg: dict, state_path: str) -> int:
    state = load_json(state_path, {"cursor": "", "pending": [], "last_digest": 0})
    cursor = state.get("cursor", "")
    pending = [x for x in state.get("pending", []) if isinstance(x, dict)][-50:]
    try:
        status, headers, body = http_json(
            cfg["api"] + (("?cursor=" + urllib.parse.quote(cursor)) if cursor else ""),
            {"Authorization": "Bearer " + cfg["key"], "Accept": "application/json"},
            timeout=cfg["timeout"],
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            wait = exc.headers.get("Retry-After") or "30"
            log(f"限流 429，等待 {wait}s")
            time.sleep(min(float(wait), 120))
            return 1
        log(f"HTTP {exc.code}: {exc.read()[:200]!r}")
        return 1
    except Exception as exc:  # noqa: BLE001
        log(f"请求失败: {exc}")
        return 1

    new_cursor = body.get("cursor") or cursor
    items = [x for x in (body.get("items") or []) if isinstance(x, dict)]
    urgent, normal = set(cfg["urgent"]), set(cfg["normal"])
    now = dt.datetime.now()

    immediate = [x for x in items if x.get("kind") in urgent]
    for item in items:
        if item.get("kind") in normal:
            pending.append({"time": item.get("time", ""), "text": (item.get("text") or "").strip()})

    sent_any = False
    if immediate:
        text = compose(cfg, [{"time": x.get("time", ""), "text": x.get("text", "")} for x in immediate], True)
        if text:
            try:
                send_private(cfg, text)
                sent_any = True
                log(f"紧急转发 {len(immediate)} 条")
            except Exception as exc:  # noqa: BLE001
                log(f"紧急转发失败（下轮重试）: {exc}")
                return 1

    quiet = in_quiet_hours(cfg, now)
    last = float(state.get("last_digest") or 0)
    due = (time.time() - last) >= cfg["digest_minutes"] * 60 or len(pending) >= 8
    if pending and not quiet and due:
        text = compose(cfg, pending, False)
        if text:
            try:
                send_private(cfg, text)
                sent_any = True
                log(f"汇总转发 {len(pending)} 条")
                pending = []
                state["last_digest"] = time.time()
            except Exception as exc:  # noqa: BLE001
                log(f"汇总转发失败（保留待发）: {exc}")
                return 1
    elif pending and quiet:
        log(f"静默时段，{len(pending)} 条留到 {cfg['quiet_end']}")

    skipped = body.get("skipped")
    if skipped:
        log(f"服务端跳过 {skipped} 条（太久没问）")
    state.update({"cursor": new_cursor, "pending": pending[-50:]})
    if new_cursor != cursor or sent_any or pending:
        save_json(state_path, state)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()

    cfg = dict(DEFAULTS)
    cfg.update(load_json(args.config, {}))
    if not cfg.get("key") or not cfg.get("owner_qq"):
        log("配置缺少 key 或 owner_qq")
        return 2

    if args.test:
        send_private(cfg, cfg["prefix"] + "提醒接口已接通（分级模式）：门铃/零工/好友申请立即提醒，其它攒 10 分钟汇总。")
        log("测试消息已发送")
        return 0

    def _stop(*_):
        global stop
        stop = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    log("notify watcher 启动（分级模式）")
    failures = 0
    while not stop:
        try:
            code = run_once(cfg, args.state)
            failures = failures + 1 if code else 0
        except Exception as exc:  # noqa: BLE001
            failures += 1
            log(f"未捕获异常: {exc}")
        delay = cfg["interval"] if failures == 0 else min(cfg["interval"] * (2 ** min(failures, 4)), 300)
        for _ in range(delay):
            if stop:
                break
            time.sleep(1)
    log("notify watcher 退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
