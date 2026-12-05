"""Prepare a shareable copy of a Tinglan diagnostic ZIP with NapCat WebUI and QQ login credentials masked."""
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


MANIFESTS = {"打包清单.json": ("logs", "exported_bytes", "redactions"),
             "日志清单.json": ("entries", "bytes", "masked")}
SUMMARY = "先看这里.txt"
MASK = b"[REDACTED]"
ANSI = rb"(?:(?:\x1b|\\u001b|\\x1b)\[[0-9;]*m)*"
TOKEN = re.compile(rb"(?:\bwebui\s+token\s*[:=]\s*" + ANSI +
                   rb"|[?&]token=)(?!\[REDACTED\])([^\s\x1b&\x23<>\"'\\]+)", re.I)
TEXT = {".log", ".txt", ".json", ".jsonl", ".csv", ".yaml", ".yml", ".md"}


QR_URL = re.compile(rb"""https?://txz\.qq\.com/p\?[^\s\x1b<>"'\\\[\]]+""", re.I)
QR_KEY = re.compile(rb"(?:\?|&)k=([^&#\s]+)(?=[&#]|$)", re.I)
QR_ROW = re.compile(rb"(?m)^(?P<stamp>(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d) )?)"
                    + ANSI + "(?=[ ▀▄█]*[▀▄█])[ ▀▄█]+".encode() + ANSI + rb"(?=\r?$)")
QR_MASK = "[QQ 登录二维码已遮盖]".encode()


def login_links(data):
    for match in QR_URL.finditer(data):
        key = QR_KEY.search(match[0])
        if key:
            yield key[1]


def scrub_text(data, literal, *, napcat=False):
    # Keep the QR's original line positions and container timestamps for diagnostics.
    if napcat or "扫描下面的二维码".encode() in data or next(login_links(data), None):
        data, count = QR_ROW.subn(lambda m: m["stamp"] + QR_MASK, data)
    else:
        count = 0
    def replace_link(match):
        nonlocal count
        if QR_KEY.search(match[0]):
            count += 1
            return MASK
        return match[0]
    data = QR_URL.sub(replace_link, data)
    if literal:
        data, occurrences = literal.subn(lambda _: MASK, data)
        count += occurrences
    return data, count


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
                    data = original.read(name)
                    tokens.update(m[1] for m in TOKEN.finditer(data) if m[1] != MASK)
                    tokens.update(key for key in login_links(data) if len(key) >= 8)
            literal = re.compile(b"|".join(re.escape(t) for t in sorted(tokens, key=len, reverse=True))) if tokens else None

            def scrub(data, name=""):
                return scrub_text(data, literal, napcat="napcat" in name.lower())

            total = 0
            manifests, logs = {}, {}
            for name, (entries, size, masked) in MANIFESTS.items():
                if name not in names:
                    continue
                raw, count = scrub(original.read(name))
                total += count
                manifest = json.loads(raw.decode("utf-8-sig"))
                manifests[name] = manifest, raw
                for row in manifest[entries]:
                    if row["entry"] not in names:
                        raise ValueError("清单中有缺失的日志")
                    logs.setdefault(row["entry"], []).append((row, size, masked))
            with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".tinglan-log-", delete=False) as f:
                temporary = Path(f.name)
            with ZipFile(temporary, "w") as target:
                target.comment = scrub(original.comment)[0]
                for info in original.infolist():
                    name = info.filename
                    if name == SUMMARY or name in manifests:
                        continue
                    if is_text(name) or name in logs:
                        data, count = scrub(original.read(info), name)
                        for row, size, masked in logs.get(name, ()):
                            row.update(sha256=hashlib.sha256(data).hexdigest())
                            row[size] = len(data)
                            row[masked] = row.get(masked, 0) + count
                        total += count
                        target.writestr(copy.copy(info), data)
                    else:
                        with original.open(info) as src, target.open(copy.copy(info), "w") as dst:
                            shutil.copyfileobj(src, dst)
                if SUMMARY in names:
                    summary, count = scrub(original.read(SUMMARY))
                    total += count
                    marker = "遮盖疑似凭据 ".encode()
                    summary = re.sub(re.escape(marker) + rb"(\d+)",
                                     lambda m: marker + str(int(m[1]) + total).encode(), summary)
                    target.writestr(copy.copy(original.getinfo(SUMMARY)), summary)
                for name, (manifest, raw) in manifests.items():
                    if name == "日志清单.json":
                        manifest["summary"]["masked"] += total
                    if json.loads(raw.decode("utf-8-sig")) == manifest:
                        data = raw
                    else:
                        data = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
                        if raw.rstrip(b"\r\n") != raw:
                            data += b"\n"
                        if b"\r\n" in raw:
                            data = data.replace(b"\n", b"\r\n")
                        if raw.startswith(b"\xef\xbb\xbf"):
                            data = b"\xef\xbb\xbf" + data
                    target.writestr(copy.copy(original.getinfo(name)), data)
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
