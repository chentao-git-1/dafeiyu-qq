#!/usr/bin/env python3
"""每晚 23:30 把当天的私聊整理成几条长期记忆，写进记忆系统。

数据来源：AstrBot 容器当天与主人的私聊日志（in / out 两侧）。
输出：memory_system.db 的 memories 表，type=daily，importance=0.7。
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

CONFIG = "/root/workspace/napcat/astrbot/data/cmd_config.json"
DB = "/root/workspace/napcat/astrbot/data/plugin_data/astrbot_plugin_memory_system/memory_system.db"
OWNER = "7000000001"
SESSION = "dafeiyu-qq:FriendMessage:7000000001"
TZ = dt.timezone(dt.timedelta(hours=8))
MAX_ITEMS = 5


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def read_today() -> str:
    midnight = dt.datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    since = midnight.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        out = subprocess.run(
            ["docker", "logs", "--since", since, "dafeiyu-astrbot"],
            capture_output=True, text=True, timeout=60,
        )
        raw = (out.stdout or "") + (out.stderr or "")
    except Exception as error:  # noqa: BLE001
        log(f"读取日志失败：{error}")
        return ""
    raw = re.sub(r"\x1b\[[0-9;]*m", "", raw)
    lines = []
    user = re.compile(r"MC:him/7000000001: (.*)$")
    bot = re.compile(r"Prepare to send - MC:him/7000000001: (.*)$")
    for line in raw.splitlines():
        m = bot.search(line)
        if m:
            text = m.group(1).strip()
            if text and text not in ("[ComponentType.Record]",):
                lines.append("她：" + text[:300])
            continue
        m = user.search(line)
        if m and m.group(1).strip():
            lines.append("爸爸：" + m.group(1).strip()[:300])
    return "\n".join(lines[-400:])


def world_history(day: str) -> str:
    """Use the same date check as the evening snapshot. Never summarize a tool error."""
    try:
        import importlib.util
        script = Path(__file__).resolve().parents[1] / "dafeiyu-world-day" / "world_day.py"
        spec = importlib.util.spec_from_file_location("world_day", script)
        archive = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(archive)
        date = dt.date.fromisoformat(day)
        try:
            return "\n".join(archive.history_for(date))
        except Exception as error:
            log(f"鱼世界查询未完成（{type(error).__name__}），核对当天归档")
        snapshot = json.loads(archive.OUT.read_text(encoding="utf-8"))
        if snapshot.get("date") == snapshot.get("history_date") == day:
            return "\n".join(archive.timeline("\n".join(snapshot["timeline"]), date, date))
    except Exception as error:
        log(f"无可用鱼世界归档（{type(error).__name__}），仅整理私聊")
        return ""
    return ""


def summarize(day: str, text: str) -> list[str]:
    from tinglan_scheduled import complete
    if not text.strip():
        return []
    system = (
        "你是记忆整理助手。把当天聊天整理成不超过 5 条值得长期记住的事实，每条一行。"
        "要求：具体、可核对、含日期；只写聊天里真实出现过的内容，不编造、不评价、不推测；"
        "优先保留人物、地点、计划、偏好、发生的重要事。只输出这几行文字。"
    )
    prompt = f"日期：{day}\n聊天记录：\n{text[:8000]}"
    world = world_history(day)
    if world:
        prompt += f"\n\n她在鱼世界今天的真实经历：\n{world[:2500]}"
    content = complete(CONFIG, system, prompt, 600, log)
    items = []
    for line in content.splitlines():
        line = re.sub(r"^[\s\-*•]+", "", line.strip())
        line = re.sub(r"^\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?[，,：:\s]*", "", line)
        line = line.lstrip("，,：:、。 ")
        line = line.strip("` ")
        if 6 <= len(line) <= 120:
            items.append(f"{day}：{line}")
    return items[:MAX_ITEMS]


def store(day: str, items: list[str]) -> int:
    con = sqlite3.connect(DB, timeout=20)
    added = 0
    now = time.time()
    try:
        existing = [row[0] for row in con.execute(
            "select content from memories where user_id=?", (OWNER,)
        ).fetchall()]
        with con:
            for item in items:
                if any(difflib.SequenceMatcher(None, item, old).ratio() >= 0.8 for old in existing):
                    continue
                con.execute(
                    "insert into memories(user_id, session_id, content, type, tags, importance,"
                    " source, created_at, updated_at, last_accessed, access_count, visibility,"
                    " scope_id, owner_name, origin_kind, merged_into)"
                    " values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        OWNER, SESSION, item, "daily",
                        json.dumps(["日常", day], ensure_ascii=False), 0.7,
                        "nightly", now, now, now, 0,
                        "shared", "dafeiyu-qq:shared", "爸爸", "private", None,
                    ),
                )
                existing.append(item)
                added += 1
    finally:
        con.close()
    return added


def main() -> int:
    day = dt.datetime.now(TZ).strftime("%Y-%m-%d")
    text = read_today()
    if not text:
        log("今天没有可整理的私聊记录")
        return 0
    try:
        items = summarize(day, text)
    except Exception as error:  # noqa: BLE001
        log(f"总结失败：{type(error).__name__}")
        return 1
    added = store(day, items)
    log(f"整理完成：候选 {len(items)} 条，新写入 {added} 条")
    for item in items:
        log("  · " + item)
    return 0


if __name__ == "__main__":
    sys.exit(main())
