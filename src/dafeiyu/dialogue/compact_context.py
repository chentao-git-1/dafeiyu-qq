"""Lossless references inside one already-authorized provider request."""
from collections import Counter
import json
import re


_CALL_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_MENU = re.compile(r"[^>·（：\r\n]{1,50}（world_(?:do|go|update|find)\b[^）\r\n]*）[：:]")


def _menus(text):
    """Only complete native action lists. Never fold facts, speech or receipts."""
    lines = text.split("\n")
    start = 0
    while start < len(lines):
        header = lines[start]
        start += 1
        if not _MENU.fullmatch(header):
            continue
        end = start
        while end < len(lines) and lines[end].startswith("· "):
            end += 1
        if end > start:
            yield header, start, end, tuple(lines[start:end])
            start = end


def reference_menus(messages, current):
    """Keep the first exact menu in the surviving prefix, never across turns in storage."""
    boundary = current - 14  # the adapter's entire historical_tools evidence range
    if boundary < 4:
        return 0
    calls, results = Counter(), Counter()
    for msg in messages:
        tools = msg.get("tool_calls")
        if tools is not None and not isinstance(tools, list):
            return 0
        for call in tools or ():
            if isinstance(call, dict) and isinstance(call.get("id"), str):
                calls[call["id"]] += 1
        if msg.get("role") == "tool" and isinstance(msg.get("tool_call_id"), str):
            results[msg["tool_call_id"]] += 1
    saved, originals = 0, {}
    for i in range(1, boundary):
        row, previous = messages[i], messages[i - 1]
        key = row.get("tool_call_id")
        if (row.get("role") != "tool" or not isinstance(key, str) or not _CALL_ID.fullmatch(key)
                or calls[key] != 1 or results[key] != 1 or previous.get("role") != "assistant"):
            continue
        tools = previous.get("tool_calls")
        if not isinstance(tools, list) or len(tools) != 1 or not isinstance(tools[0], dict):
            continue
        tool = tools[0]
        func = tool.get("function")
        if tool.get("id") != key or not isinstance(func, dict) or func.get("name") != "world_now":
            continue
        content = row.get("content")
        single = (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                  and set(content[0]) == {"type", "text"} and content[0]["type"] == "text")
        text = content[0]["text"] if single else content
        if (not isinstance(text, str) or not 160 <= len(text) <= 65536 or "你在：" not in text
                or "[SYSTEM NOTICE]" in text or "\r" in text or text.lstrip().startswith("[E_")):
            continue
        menus = list(_menus(text))
        counts = Counter(m[0] for m in menus)
        lines = None
        for title, start, end, items in reversed(menus):
            if counts[title] != 1:
                continue
            original = originals.setdefault((title, items), key)
            if original == key:
                continue
            ref = "〔此历史菜单逐项同前面 tool_call_id=" + original + " 的同名栏目〕"
            size = sum(map(len, items)) + len(items) - 1
            if size <= len(ref) + 32:
                continue
            if lines is None:
                lines = text.split("\n")
            lines[start:end] = [ref]
            saved += size - len(ref)
        if lines is not None:
            body = "\n".join(lines)
            messages[i] = dict(row, content=[dict(content[0], text=body)] if single else body)
    return saved


def reference_memories(rows):
    """Share only equal text; IDs, sources, timestamps and conditions stay distinct."""
    if not isinstance(rows, list) or len(rows) < 2:
        return 0
    ids = Counter(row["id"] for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str))
    seen = {}
    saved = 0
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        key, text = row.get("id"), row.get("text")
        if (not isinstance(text, str) or len(text) < 80 or not isinstance(key, str)
                or not _CALL_ID.fullmatch(key) or ids[key] != 1 or "正文同编号" in row
                or row.get("visibility") != "session"
                or not all(isinstance(row.get(k), str) and row[k] for k in ("owner","origin","kind","source"))):
            continue
        # Compare all fields except attribution. A correction, different owner,
        # changed state or version cannot borrow text from another item.
        signature = json.dumps({k: v for k, v in row.items() if k not in ("id", "recorded_at", "source")},
                               sort_keys=True, ensure_ascii=False, allow_nan=False)
        original = seen.setdefault(signature, key)
        if key != original and len(text) > len(original) + 24:
            replacement = dict(row)
            del replacement["text"]
            replacement["正文同编号"] = original
            rows[index] = replacement
            saved += len(text) - len(original) - 1
    return saved
