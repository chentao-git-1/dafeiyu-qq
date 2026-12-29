#!/usr/bin/env python3
"""每天 21:40 把她在鱼世界的当天经历整理成 world_day.json，供 QQ 空间等使用。"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

CONFIG = "/etc/dafeiyu-world-notify/config.json"
OUT = Path("/root/workspace/napcat/astrbot/data/plugin_data/dafeiyu_life/world_day.json")
TZ = dt.timezone(dt.timedelta(hours=8))
URL = "https://api.yuyuworld.com/v1/mcp"
TIMED = re.compile(r"(?:(今天|昨天|前天|大前天|\d{2}-\d{2}|\d{4}-\d{2}-\d{2})\s+)?((?:[01]\d|2[0-3]):[0-5]\d)\s+(.+)")


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def mcp(key: str, name: str, args: dict) -> str:
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(packet):
        req = urllib.request.Request(URL, data=json.dumps(packet).encode(), headers=headers, method="POST")
        with client.open(req, timeout=15) as response:
            if session := response.headers.get("Mcp-Session-Id"):
                headers["Mcp-Session-Id"] = session
            for line in response:
                if line.startswith(b"data:"):
                    data = json.loads(line[5:])
                    if data.get("id") == packet["id"]:
                        break
                elif line.lstrip().startswith(b"{"):
                    data = json.loads(line + response.read())
                    break
            else:
                raise ValueError("No MCP response")
        if data.get("id") != packet["id"] or data.get("error") or not isinstance(data.get("result"), dict):
            raise ValueError("Invalid MCP response")
        return data["result"]

    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "world-day", "version": "0.1"}}}
    request(init)
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": name, "arguments": args}}
    result = request(call)
    if result.get("isError"):
        raise ValueError("World tool failed")
    content = result.get("content", [])
    return "\n".join(c["text"] for c in content if isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str))


def timeline(text: str, day: dt.date, today: dt.date) -> list[str]:
    """A past day must carry its own date. Discard headings, pagination and service notices."""
    valid = {day.isoformat(), day.strftime("%m-%d")}
    age = (today - day).days
    if 0 <= age <= 3:
        valid.add(("今天", "昨天", "前天", "大前天")[age])
    lines = []
    for row in text.splitlines():
        m = TIMED.fullmatch(row.strip())
        if m and (m[1] in valid or not m[1] and day == today):
            lines.append(f"{m[2]}  {m[3]}")
    if not lines:
        raise ValueError("No matching history rows")
    return lines[-30:]


def history_for(day: dt.date) -> list[str]:
    key = json.loads(Path(CONFIG).read_text(encoding="utf-8-sig"))["key"]
    for attempt in range(2):
        try:
            text = mcp(key, "world_history", {"date": day.isoformat(), "limit": 30})
            return timeline(text, day, dt.datetime.now(TZ).date())
        except urllib.error.HTTPError as error:
            if error.code not in (502, 503, 504) or attempt:
                raise
        except (TimeoutError, urllib.error.URLError):
            if attempt:
                raise
        time.sleep(1)
    raise RuntimeError("History unavailable")


def save(target: Path, day: dt.date, lines: list[str]) -> None:
    if not lines or any(not TIMED.fullmatch(row) for row in lines):
        raise ValueError("Invalid history")
    payload = {
        "date": day.isoformat(),
        "history_date": day.isoformat(),
        "generated_at": time.time(),
        "timeline": lines[-30:],
    }
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".world-day-", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)


def main() -> int:
    day = dt.datetime.now(TZ).date()
    try:
        lines = history_for(day)
        save(OUT, day, lines)
    except Exception as error:
        log(f"world_history 失败，已保留原归档（{type(error).__name__}）")
        return 1
    log(f"已写入 {OUT}（{len(lines)} 条时间线）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
