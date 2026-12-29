"""Owner-editable FishWorld tasks and a daily activity journal for one binding."""
import errno
import hashlib
import json
import os
import re
import tempfile
import threading
from datetime import datetime
from pathlib import Path

from .core import BEIJING


_LOCK = threading.Lock()
_HEADER = (
    "# 待办\n\n"
    "每行写一项，例如 `- [ ] P1 去看看码头`。P0 最优先，P2 最低。"
    "完成后将方框改为 `[x]`。\n"
)
_ITEM = re.compile(
    r"^ {0,3}[-*+]\s+\[(?P<check>[ xX])\]\s+"
    r"(?:\[(?P<bracket>P[012])\]|(?P<plain>P[012]))[ \t]+(?P<body>.+)$"
)
_TAG = re.compile(r"\s*<!-- heartbeat:([0-9a-f]{24}) -->$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _scan(document, scope):
    rows = []
    counts = {}
    fence = ""
    comment = False
    for index, line in enumerate(document.splitlines(keepends=True)):
        body = line.rstrip("\r\n")
        marker = _FENCE.match(body)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if comment:
            comment = "-->" not in body
            continue
        if marker:
            fence = marker[1]
            continue
        if body.lstrip().startswith("<!--"):
            comment = "-->" not in body
            continue
        match = _ITEM.match(body)
        if not match:
            continue
        text = match["body"].strip()
        tag = _TAG.search(text)
        if tag:
            text = text[:tag.start()].rstrip()
        if not text:
            continue
        priority = match["plain"] or match["bracket"]
        base_id = tag[1] if tag else _digest([scope, priority, text])[:24]
        count = counts.get(base_id, 0)
        counts[base_id] = count + 1
        task_id = _digest([base_id, count])[:24] if count else base_id
        rows.append((dict(id=task_id, priority=priority, text=text), index,
                     match.start("check"), match["check"] != " "))
    return rows, bool(fence or comment)


def _append_line(document, line):
    newline = "\r\n" if "\r\n" in document else "\n"
    if document and not document.endswith(("\r", "\n")):
        document += newline
    return document + line + newline


def _edit(path, initial, transform):
    """Publish whole files and retry if an outside editor changed the input."""
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(4):
            try:
                original = path.read_bytes()
            except FileNotFoundError:
                original = None
            content = initial if original is None else original.decode("utf-8")
            revised, result = transform(content)
            if original is not None and revised == content:
                return result
            descriptor, name = tempfile.mkstemp(dir=path.parent)
            tmp_path = Path(name)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(revised.encode("utf-8"))
                    stream.flush()
                    os.fsync(stream.fileno())
                if original is None:
                    try:
                        os.link(tmp_path, path)
                    except FileExistsError:
                        continue
                else:
                    try:
                        if path.read_bytes() != original:
                            continue
                    except FileNotFoundError:
                        continue
                    os.replace(tmp_path, path)
                return result
            finally:
                tmp_path.unlink(missing_ok=True)
        raise OSError(errno.EBUSY, "文档正在被编辑，请稍后重试", str(path))


class HeartbeatNotes:
    def __init__(self, directory: Path, binding: dict, key_hash: str):
        if not isinstance(binding, dict) or not binding or not isinstance(key_hash, str) or not key_hash:
            raise ValueError("待办需要有效绑定和观看密钥摘要")
        self._scope = _digest([binding, key_hash])
        self.directory = Path(directory) / "heartbeat" / self._scope
        self.path = self.directory / "待办.md"

    def pending(self) -> list[dict]:
        def read(content):
            rows, _ = _scan(content, self._scope)
            pending = [task for task, _, _, done in rows if not done]
            return content, sorted(pending, key=lambda task: task["priority"])

        return _edit(self.path, _HEADER, read)

    def add(self, priority: str, text: str, *, occasion: str = "") -> str:
        if priority not in ("P0", "P1", "P2"):
            raise ValueError("优先级须为 P0、P1 或 P2")
        if not isinstance(text, str) or len(text.splitlines()) != 1 or not text.strip():
            raise ValueError("待办内容须为单行文字")
        text = text.strip()
        if _TAG.search(text):
            raise ValueError("待办正文末尾不能包含内部编号")
        identity = [self._scope, priority, text]
        if occasion:
            identity.append(occasion)
        task_id = _digest(identity)[:24]

        def insert(content):
            rows, open_block = _scan(content, self._scope)
            for task, _, _, done in rows:
                same_task = task["priority"] == priority and task["text"] == text
                if task["id"] == task_id or (same_task and (not occasion or not done)):
                    return content, task["id"]
            line = f"- [ ] {priority} {text} <!-- heartbeat:{task_id} -->"
            if open_block:
                newline = "\r\n" if "\r\n" in content else "\n"
                return line + newline + content, task_id
            return _append_line(content, line), task_id

        return _edit(self.path, _HEADER, insert)

    def complete(self, task_id: str, expected_text: str) -> bool:
        def finish(content):
            rows, _ = _scan(content, self._scope)
            for task, index, offset, done in rows:
                if task["id"] == task_id and not done and task["text"] == expected_text:
                    lines = content.splitlines(keepends=True)
                    line = lines[index]
                    lines[index] = line[:offset] + "x" + line[offset + 1:]
                    return "".join(lines), True
            return content, False

        return _edit(self.path, _HEADER, finish)

    def cancel(self, task_id: str, expected_text: str, reason: str = "") -> bool:
        note = " ".join(str(reason or "").split())[:80].replace("<!--", "").replace("-->", "")

        def drop(content):
            rows, _ = _scan(content, self._scope)
            for task, index, offset, done in rows:
                if task["id"] == task_id and not done and task["text"] == expected_text:
                    lines = content.splitlines(keepends=True)
                    line = lines[index]
                    eol = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
                    body = line[:-len(eol)] if eol else line
                    body = body[:offset] + "x" + body[offset + 1:]
                    if note:
                        tag = _TAG.search(body)
                        if tag:
                            body = body[:tag.start()].rstrip() + f"（已取消：{note}）" + tag.group(0)
                        else:
                            body = body.rstrip() + f"（已取消：{note}）"
                    lines[index] = body + eol
                    return "".join(lines), True
            return content, False

        return _edit(self.path, _HEADER, drop)

    _IDLE_REPEAT_SUMMARIES = frozenset({
        "不动，继续睡。",
        "已查看世界，沿用上轮打算。",
        "已查看世界，处于免打扰时段。",
        "已查看世界，正在和爸爸私聊，先不空转。",
    })

    def record(self, now: float, summary: str) -> None:
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("活动摘要不能为空")
        local = datetime.fromtimestamp(now, BEIJING)
        day = local.date().isoformat()
        path = self.directory / "activity" / f"{day}.md"
        clean_summary = " ".join(summary.split())
        line = f"- {local:%H:%M:%S} {clean_summary}"

        def append(content: str):
            if clean_summary in self._IDLE_REPEAT_SUMMARIES:
                for prev in reversed(content.splitlines()):
                    stripped = prev.strip()
                    if stripped.startswith("- "):
                        if stripped.endswith(" " + clean_summary):
                            return content, None
                        break
            return _append_line(content, line), None

        _edit(path, f"# {day} 活动记录（北京时间）\n\n", append)
