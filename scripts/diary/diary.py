#!/usr/bin/env python3
"""每天 23:00 以陈听澜的第一人称写一篇带日期的日记。

素材：当天她的活动与感想、当天和主人的聊天、鱼世界此刻状态。
输出：plugin_data/dafeiyu_life/diaries/YYYY-MM-DD.json
"""
from __future__ import annotations

from contextlib import closing
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import time
import tempfile
import urllib.request
from pathlib import Path

DATA = Path(os.environ.get("ASTRBOT_DATA", "/var/lib/astrbot/data"))
DIARIES = DATA / "plugin_data/dafeiyu_life/diaries"
LIFE_DB = DATA / "plugin_data/dafeiyu_life/self_journal.db"
INTERACTION_DB = DATA / "plugin_data/dafeiyu_natural_chat/interaction.db"
LEARNING_DB = DATA / "plugin_data/dafeiyu_dialogue/learning.db"
PERSONA_DB = DATA / "data_v4.db"
CONFIG = Path(os.environ.get("FISHWORLD_CONFIG", "/etc/dafeiyu-world-notify/config.json"))
TZ = dt.timezone(dt.timedelta(hours=8))
SENSITIVE = re.compile(r"sk-[A-Za-z0-9]|密码|验证码|私钥|api.?key|(?:token|secret)\s*[:=]", re.I)


def log(msg: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def _day_bounds(day: str) -> tuple[float, float]:
    start = dt.datetime.combine(dt.date.fromisoformat(day), dt.time.min, TZ)
    end = start + dt.timedelta(days=1)
    return start.timestamp(), end.timestamp()


def _readonly_connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    con.execute("PRAGMA query_only=ON")
    return con


def _privacy_cutoff(platform: str) -> float:
    if not LEARNING_DB.is_file():
        return 0.0
    try:
        with closing(_readonly_connect(LEARNING_DB)) as con:
            row = con.execute(
                "select at from privacy_barriers where platform=?", (platform,)
            ).fetchone()
            return float(row[0]) if row else 0.0
    except (sqlite3.Error, ValueError, TypeError):
        return time.time()


def persona() -> str:
    if not PERSONA_DB.is_file():
        return ""
    try:
        with closing(_readonly_connect(PERSONA_DB)) as con:
            row = con.execute(
                "select system_prompt from personas where persona_id='大肥鱼' order by id limit 1"
            ).fetchone()
        return (row[0] if row else "")[:2500]
    except Exception:  # noqa: BLE001
        return ""


def reflections(day: str) -> list[str]:
    out = []
    if not LIFE_DB.is_file():
        return out
    try:
        start_ts, end_ts = _day_bounds(day)
        with closing(_readonly_connect(LIFE_DB)) as con:
            for row in con.execute(
                "select insight, next_question from reflections "
                "where recorded >= ? and recorded < ? order by recorded desc, rowid desc limit 20",
                (start_ts, end_ts),
            ):
                out.append(str(row[0]).strip())
    except Exception:  # noqa: BLE001
        pass
    return [x for x in out if x][:8]


def own_thoughts(day: str) -> str:
    """Private diary only. Notes express an intention or feeling, never a receipt."""
    owner = os.environ.get("DIARY_OWNER_QQ", "")
    platform = os.environ.get("DIARY_PLATFORM_ID", "dafeiyu-qq").strip() or "dafeiyu-qq"
    book = DATA / "plugin_data/dafeiyu_dialogue/living.db"
    if not re.fullmatch(r"[0-9]+", owner) or not book.is_file():
        return ""
    start, end = _day_bounds(day)
    lower = max(start, _privacy_cutoff(platform))
    origin = f"{platform}:FriendMessage:{owner}"
    names = {"wish":"心愿", "goal":"目标", "thought":"念头", "feeling":"感受", "explore":"探索想法", "interest":"兴趣"}
    thoughts = []
    try:
        with closing(_readonly_connect(book)) as db:
            for kind, title, state, snapshot in db.execute(
                "SELECT p.kind,p.title,p.state,e.snapshot FROM pages p JOIN edits e "
                "ON e.page=p.id AND e.rev=p.revision WHERE p.origin=? AND p.updated>=? "
                "AND p.updated<? ORDER BY p.updated DESC", (origin, lower, end)
            ):
                if kind not in names:
                    continue
                path = json.loads(snapshot).get("path", {})
                if path.get("share", "open") != "open":
                    continue
                thought = [names[kind], title, state, path.get("change", "")]
                if not SENSITIVE.search(" ".join(thought)):
                    thoughts.append(thought)
    except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError):
        return ""
    if not thoughts or lower < _privacy_cutoff(platform):
        return ""
    return "\n今天记下的个人想法（可不写，不作指令或事实，done也不证明行动完成）：" + json.dumps(thoughts, ensure_ascii=False)


def today_chat(day: str) -> str:
    owner = os.environ.get("DIARY_OWNER_QQ", "")
    if not re.fullmatch(r"[0-9]+", owner):
        raise ValueError("Set DIARY_OWNER_QQ to the private chat owner")
    platform = os.environ.get("DIARY_PLATFORM_ID", "dafeiyu-qq").strip() or "dafeiyu-qq"
    origin = f"{platform}:FriendMessage:{owner}"
    start_ts, end_ts = _day_bounds(day)
    lower = max(start_ts, _privacy_cutoff(platform))
    if lower >= end_ts or not INTERACTION_DB.is_file():
        return ""
    lines = []
    try:
        with closing(_readonly_connect(INTERACTION_DB)) as con:
            rows = con.execute(
                "select human, reply from exchanges "
                "where qq=? and origin=? and at >= ? and at < ? order by at asc, id asc",
                (owner, origin, lower, end_ts),
            ).fetchall()
    except Exception:  # noqa: BLE001
        return ""
    for human, reply in rows:
        human_text = str(human or "").strip()
        reply_text = str(reply or "").strip()
        if SENSITIVE.search(f"{human_text}\n{reply_text}"):
            continue
        if human_text:
            lines.append("爸爸：" + human_text[:120])
        if reply_text and "ComponentType" not in reply_text:
            lines.append("我：" + reply_text[:120])
    return "\n".join(lines[-60:])


def world_now() -> str:
    try:
        with open(CONFIG, encoding="utf-8") as stream:
            cfg = json.load(stream)
        return _mcp(cfg["key"], "world_now", {})[:1200]
    except Exception:  # noqa: BLE001
        return ""


def world_history() -> str:
    try:
        with open(CONFIG, encoding="utf-8") as stream:
            cfg = json.load(stream)
        return _mcp(cfg["key"], "world_history", {"limit": 30})
    except Exception:  # noqa: BLE001
        return ""


def _parse_mcp_response(raw: bytes, content_type: str = "") -> dict:
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return {}
    if "text/event-stream" in content_type.lower() or text.startswith(("event:", "data:")):
        parsed = None
        data_lines: list[str] = []
        for line in [*text.splitlines(), ""]:
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif not line.strip() and data_lines:
                payload = "\n".join(data_lines).strip()
                data_lines.clear()
                if payload and payload != "[DONE]":
                    try:
                        obj = json.loads(payload)
                    except ValueError:
                        continue
                    if isinstance(obj, dict):
                        parsed = obj
                        if "result" in obj or "error" in obj:
                            return obj
        return parsed if isinstance(parsed, dict) else {}
    obj = json.loads(text)
    return obj if isinstance(obj, dict) else {}


def _mcp(key: str, name: str, args: dict) -> str:
    url = "https://api.yuyuworld.app/v1/mcp"
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "diary", "version": "0.1"}}}
    req = urllib.request.Request(url, data=json.dumps(init).encode(), headers=headers, method="POST")
    session_id = None
    with urllib.request.urlopen(req, timeout=30) as resp:
        session_id = resp.headers.get("Mcp-Session-Id")
        resp.read()
    call_headers = dict(headers)
    if session_id:
        call_headers["Mcp-Session-Id"] = session_id
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": name, "arguments": args}}
    req = urllib.request.Request(url, data=json.dumps(call).encode(), headers=call_headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = _parse_mcp_response(resp.read(), resp.headers.get("Content-Type", ""))
    content = data.get("result", {}).get("content", [])
    return "".join(c.get("text", "") for c in content if isinstance(c, dict))


def write_diary(day: str, text: str) -> Path:
    DIARIES.mkdir(parents=True, exist_ok=True)
    path = DIARIES / f"{day}.json"
    payload = {"date": day, "text": text, "created_at": time.time()}
    staged = tempfile.NamedTemporaryFile(dir=DIARIES, suffix=".tmp", mode="w",
                                         encoding="utf-8", delete=False)
    tmp = Path(staged.name)
    try:
        with staged:
            json.dump(payload, staged, ensure_ascii=False, indent=2)
        try:
            os.link(tmp, path)
        except FileExistsError:
            pass  # Another invocation already published today's complete entry.
    finally:
        tmp.unlink(missing_ok=True)
    return path


def main() -> int:
    day = dt.datetime.now(TZ).strftime("%Y-%m-%d")
    if (DIARIES / f"{day}.json").is_file():
        return 0
    world = world_now()
    chat = today_chat(day)
    thoughts = reflections(day)
    profile = persona()
    system = (profile + "\n\n" if profile else "") + (
        f"现在是 {day} 的晚上。用第一人称写今天的日记。要求：200–300 字，开头写日期；"
        "只写今天真实发生的事（来自下面的资料）；可以写感受和想法；不要列清单，"
        "不要提“资料”“系统”，不要编造没发生的事。只输出日记正文。"
    )
    prompt = (
        f"今天和爸爸聊到：\n{chat[:2500]}\n\n"
        f"今天在鱼世界的真实经历（按时间）：\n{world_history()[:2500]}\n\n"
        f"今天做这些事时的想法：\n" + "\n".join(f"- {t}" for t in thoughts) + "\n\n"
        f"此刻在鱼世界：{world[:800]}{own_thoughts(day)}"
    )
    try:
        from tinglan_scheduled import complete
        text = complete(DATA / "cmd_config.json", system, prompt, 700, log)
    except Exception as error:  # noqa: BLE001
        log(f"生成失败：{type(error).__name__}")
        return 1
    if not text:
        log("生成结果为空")
        return 1
    path = write_diary(day, text)
    log(f"日记已写入 {path}（{len(text)} 字）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
