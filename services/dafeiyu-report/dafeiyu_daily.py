"""Generate numeric daily statistics without storing message or tool contents."""
from __future__ import annotations

import re
import sqlite3
from statistics import median_low
import subprocess
from contextlib import closing
from pathlib import Path

from watchdog_errors import ANSI, error_counts


INFO = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\S+Z (?:\[[^\]\n]+\]\s+)*?"
    r"\[INFO\]\s+(?:\[v[^\]]+\]\s+)?\[([\w.-]+):\d+\]\s*:\s*(.*)$"
)
ROUND = re.compile(r"^\[cache-round\] turn=[a-f0-9]+ input=(\d+) hit=(\d+) miss=(\d+)\b")
SCOPE = re.compile(r" scope=(private|world|other)\b")
DRAW = re.compile(r"^\[draw-stages\] outcome=(\w+) check=(\w+) prepare_ms=\d+ generate_ms=(\d+) "
                  r"check_ms=(\d+) recheck_ms=\d+ send_ms=\d+ record_ms=\d+ total_ms=(\d+)$")
RECEIPT = re.compile(r"^\[owner-delivery\] source=(owner_reply|world_share|world_progress)\b")
OWNER = re.compile(r"^\[[^\]]+\]\s+\[dafeiyu-qq\(aiocqhttp\)\]\s+(.*?)/(\d+): ")


def log_metrics(stdout, stderr, owner):
    inbox = replies = wake_sends = total = hit = calls = compressions = 0
    scopes, drawings = {}, []
    for stream in (stdout, stderr):
        for line in stream.splitlines():
            header = INFO.match(ANSI.sub("", line))
            if not header:
                continue
            source, body = header.groups()
            if source == "core.event_bus":
                event = OWNER.match(body)
                # Legacy FishWorld wakes reuse the owner's ID with a fixed system nickname.
                if (event and event[2] == str(owner) and event[1] != "鱼的世界后台提醒"
                        and body[event.end():].strip()):
                    inbox += 1
            elif source == "dafeiyu_runtime.delivery":
                receipt = RECEIPT.match(body)
                if receipt:
                    if receipt[1] == "owner_reply":
                        replies += 1
                    else:
                        wake_sends += 1
            elif source == "dafeiyu_dialogue.provider_contract":
                usage = ROUND.match(body)
                if usage:
                    size, cached, uncached = map(int, usage.groups())
                    if size and cached + uncached == size:
                        total += size
                        hit += cached
                        calls += 1
                        scope = SCOPE.search(body)
                        if scope:
                            group = scopes.setdefault(scope[1], {"calls": 0, "miss": 0})
                            group["calls"] += 1
                            group["miss"] += uncached
            elif source == "astrbot_plugin_dafeiyu_draw.main":
                drawing = DRAW.match(body.rstrip())
                if drawing and int(drawing[3]) > 0:
                    drawings.append((drawing[1], int(drawing[3]), int(drawing[4]), int(drawing[5])))
            elif body.startswith("Compress completed"):
                compressions += 1
    stats = dict(inbox=inbox, replies=replies, wake_sends=wake_sends, total=total, hit=hit,
                 calls=calls, compressions=compressions, errors=sum(error_counts(stdout, stderr).values()))
    if scopes:
        stats["scopes"] = scopes
    if drawings:
        stats["drawing"] = dict(attempted=len(drawings), sent=sum(r[0]=="sent" for r in drawings),
                                generate=median_low(r[1] for r in drawings),
                                verify=median_low(r[2] for r in drawings),
                                total=median_low(r[3] for r in drawings))
    return stats


def query_one(path, query, bounds):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        db.execute("PRAGMA query_only=ON")
        return db.execute(query, bounds).fetchone()


def summary(data, owner, end):
    """Use one half-open timestamp interval for activity, contacts and Docker logs."""
    bounds = (int(end) - 86400, int(end))
    root = Path(data) / "plugin_data"
    lines = []
    try:
        n, ack, slow = query_one(root / "dafeiyu_dialogue/experience.db",
            "SELECT count(*),count(first_ms),count(CASE WHEN first_ms>30000 THEN 1 END) "
            "FROM experience_turns WHERE received>=? AND received<?", bounds)
        lines.append(f"全部会话共 {n} 轮，{ack} 轮有首次回执，{slow} 轮等待超过 30 秒")
    except sqlite3.Error:
        lines.append("全部会话统计暂缺")
    try:
        sent, = query_one(root / "dafeiyu_companion/proactive.db",
            "SELECT count(*) FROM initiative_contacts WHERE delivered>=? AND delivered<?", bounds)
        lines.append(f"已确认主动联系 {sent} 次")
    except sqlite3.Error:
        lines.append("主动联系统计暂缺")
    try:
        out = subprocess.run(["docker", "logs", "--timestamps", "--since", str(bounds[0]),
                              "--until", str(bounds[1]), "dafeiyu-astrbot"],
                             capture_output=True, text=True, errors="replace", timeout=90, check=True)
        if not out.stdout.strip() and not out.stderr.strip():
            raise ValueError("no logs")
        counts = log_metrics(out.stdout, out.stderr, owner)
    except (OSError, ValueError, subprocess.SubprocessError):
        return lines + ["容器日志暂缺，主人收发、缓存和错误数无法统计"]
    lines.append(f"主人入站记录 {counts['inbox']} 条，已确认对话回复 {counts['replies']} 轮")
    if counts["total"]:
        rate = counts["hit"] / counts["total"]
        lines.append(f"主模型共调用 {counts['calls']} 次，输入 {counts['total']:,} token，缓存命中 {rate:.1%}")
        scopes = counts.get("scopes", {})
        if scopes:
            labeled = sum(row["calls"] for row in scopes.values())
            breakdown = "，".join(f"{name} {scopes[key]['miss']:,}" for key, name in
                                   (("private","私聊"), ("world","鱼世界后台"), ("other","其他")) if key in scopes)
            lines.append(f"未命中输入（{labeled}/{counts['calls']} 次有分类）{breakdown} token")
    else:
        lines.append("主模型缓存暂无样本")
    if draw := counts.get("drawing"):
        lines.append(f"绘图分段样本 {draw['attempted']} 次，确认发图 {draw['sent']} 次。"
                     f"总耗时中位数 {draw['total']/1000:.1f} 秒，生成 {draw['generate']/1000:.1f} 秒，"
                     f"验图 {draw['verify']/1000:.1f} 秒")
    lines.append(f"上下文压缩 {counts['compressions']} 次，错误事件 {counts['errors']} 次")
    return lines
