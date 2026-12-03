"""Prepare a shareable copy of a Tinglan diagnostic ZIP with NapCat WebUI credentials masked."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from zipfile import ZipFile


MANIFEST = "打包清单.json"
SUMMARY = "先看这里.txt"
MASK = b"[REDACTED]"
ANSI = rb"(?:\x1b\[[0-9;]*m)*"
TOKEN = re.compile(rb"(?:\bwebui\s+token\s*[:=]\s*" + ANSI +
                   rb"|[?&]token=)(?!\[REDACTED\])([^\s\x1b&\x23<>\"'\\]+)", re.I)
TEXT = {".log", ".txt", ".json", ".jsonl", ".csv", ".yaml", ".yml", ".md"}


def is_text(name):
    return name.startswith("logs/") or Path(name).suffix.lower() in TEXT


def redact_bundle(source, output):
    source, output = Path(source), Path(output)
    if source.resolve() == output.resolve() or output.exists() and source.samefile(output):
        raise ValueError("输入和输出必须是两个文件")
    temporary = None
    try:
        with ZipFile(source) as original:
            names = original.namelist()
            if len(names) != len(set(names)):
                raise ValueError("压缩包有重名条目，无法核对清单")
            tokens = set()
            for name in names:
                if is_text(name):
                    tokens.update(m[1] for m in TOKEN.finditer(original.read(name)) if m[1] != MASK)
            literal = re.compile(b"|".join(re.escape(t) for t in sorted(tokens, key=len, reverse=True))) if tokens else None

            def scrub(data):
                return literal.subn(lambda _: MASK, data) if literal else (data, 0)

            manifest = None
            manifest_bom = b""
            if MANIFEST in names:
                data, _ = scrub(original.read(MANIFEST))
                manifest_bom = b'\xef\xbb\xbf' if data.startswith(b'\xef\xbb\xbf') else b""
                manifest = json.loads(data.decode("utf-8-sig"))
            logs = {r["entry"]: r for r in (manifest or {}).get("logs", [])}
            if not logs.keys() <= set(names):
                raise ValueError("清单中有缺失的日志")
            total = 0
            with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".tinglan-log-", delete=False) as f:
                temporary = Path(f.name)
            with ZipFile(temporary, "w") as target:
                target.comment = scrub(original.comment)[0]
                for info in original.infolist():
                    name = info.filename
                    if name in (SUMMARY, MANIFEST):
                        continue
                    if is_text(name) or name in logs:
                        data, count = scrub(original.read(info))
                        if name in logs:
                            logs[name].update(sha256=hashlib.sha256(data).hexdigest(), exported_bytes=len(data),
                                              redactions=logs[name].get("redactions", 0) + count)
                        total += count
                        target.writestr(copy.copy(info), data)
                    else:
                        with original.open(info) as src, target.open(copy.copy(info), "w") as dst:
                            shutil.copyfileobj(src, dst)
                if SUMMARY in names:
                    summary, count = scrub(original.read(SUMMARY))
                    total += count
                    marker = "识别并遮盖疑似凭据 ".encode()
                    summary = re.sub(re.escape(marker) + rb"(\d+)",
                                     lambda m: marker + str(int(m[1]) + total).encode(), summary)
                    target.writestr(copy.copy(original.getinfo(SUMMARY)), summary)
                if manifest is not None:
                    data = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
                    target.writestr(copy.copy(original.getinfo(MANIFEST)), manifest_bom + data)
        os.replace(temporary, output)
        return total
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(f"已遮盖 {redact_bundle(args.source, args.output)} 处凭据。")
