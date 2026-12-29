"""One authenticated local request per systemd-accepted Unix connection."""
import importlib.util
import json
from pathlib import Path
import re
import socket
import stat
import struct


READER = Path("/opt/tinglan-room/reader.py")
WEB_USER = "tlroomweb"
PAGES = frozenset(("home", "life", "memory", "growth", "album", "health", "friends", "bonds", "kitchen"))
IMAGE_REF = re.compile(r"cover|p[0-9a-f]{20}")
PIN_REFS = {
    "memory": re.compile(r"(?:r|memory-)[0-9a-f]{20}"),
    "life": re.compile(r"L[0-9a-f]{14}|[mf][0-9a-f]{20}"),
    "album": re.compile(r"p[0-9a-f]{20}"),
    "growth": re.compile(r"[gt][0-9a-f]{20}"),
}
MAX_REQUEST = 1024
MAX_JSON = 32 * 1024 * 1024
MAX_IMAGE = 20 * 1024 * 1024


def check_peer(conn):
    import pwd

    if conn.family != socket.AF_UNIX:
        raise PermissionError()
    credentials = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    _, uid, _ = struct.unpack("=iII", credentials)
    if not uid or uid != pwd.getpwnam(WEB_USER).pw_uid:
        raise PermissionError()


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError()
    return obj


def parse_request(line):
    if not line.endswith(b"\n") or len(line) > MAX_REQUEST:
        raise ValueError()
    obj = json.loads(line.decode("utf-8"), object_pairs_hook=unique_fields)
    if not isinstance(obj, dict) or not isinstance(obj.get("page"), str):
        raise ValueError()
    page = obj["page"]
    if page in PAGES and obj.keys() == {"page"}:
        return obj
    ref = obj.get("ref")
    if not isinstance(ref, str):
        raise ValueError()
    if page in ("photo", "thumb") and obj.keys() == {"page", "ref"} and IMAGE_REF.fullmatch(ref):
        return obj
    if page == "pin" and obj.keys() == {"page", "section", "ref", "enabled"}:
        section = obj["section"]
        if (type(obj["enabled"]) is bool and isinstance(section, str)
                and section in PIN_REFS and PIN_REFS[section].fullmatch(ref)):
            return obj
    raise ValueError()


def load_reader():
    info = READER.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077
            or READER.resolve(strict=True) != READER):
        raise PermissionError()
    spec = importlib.util.spec_from_file_location("tinglan_private_reader", READER)
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    return reader.handle


def encode_response(page, body):
    if page in ("photo", "thumb"):
        if not isinstance(body, bytes) or not 0 < len(body) <= MAX_IMAGE:
            raise ValueError()
        if not (body.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"))
                or (body.startswith(b"RIFF") and body[8:12] == b"WEBP")):
            raise ValueError()
        return b"P" + body
    if not isinstance(body, dict):
        raise ValueError()
    data = json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_JSON:
        raise ValueError()
    return b"J" + data


def serve(conn):
    try:
        check_peer(conn)
        conn.settimeout(3)
        with conn.makefile("rb") as stream:
            request = parse_request(stream.readline(MAX_REQUEST + 1))
            # The web client half-closes its write side after exactly one line.
            if stream.read(1):
                raise ValueError()
        handle = load_reader()
        payload = encode_response(request["page"], handle(request))
    except Exception:
        payload = b"E"
    try:
        conn.settimeout(6)
        conn.sendall(struct.pack("!I", len(payload)))
        conn.sendall(payload)
    except OSError:
        pass


if __name__ == "__main__":
    # The inherited fd is full-duplex. Never open a listener or use argv as input.
    with socket.socket(fileno=0) as client:
        serve(client)
