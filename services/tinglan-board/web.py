"""Loopback only. The web process never sees the Fish World credential."""
from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PREFIX = "/tinglan/"
DOMAIN = os.environ.get("TINGLAN_DOMAIN", "").strip()
ORIGIN = "https://" + (DOMAIN or "localhost")
COOKIE = "__Secure-tinglan_reader"
DURATION = 7 * 24 * 60 * 60
FILES = {"": ("index.html", "text/html"), "board.css": ("board.css", "text/css"),
         "board.js": ("board.js", "text/javascript"), "harbor.svg": ("harbor.svg", "image/svg+xml"),
         "logo.svg": ("logo.svg", "image/svg+xml")}
POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
          "connect-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'")


def read_source(kind):
    with socket.socket(socket.AF_UNIX) as stream:
        stream.settimeout(4)
        stream.connect("/run/tinglan-source/reader.sock")
        stream.sendall(kind.encode("ascii") + b"\n")
        with stream.makefile("rb") as f:
            packet = f.read(8_000_000)
    return json.loads(packet)


class Access:
    def __init__(self, digest):
        self.digest = digest
        self.sessions = {}
        self.failures = {}
        self.lock = threading.Lock()

    def login(self, ip, raw):
        with self.lock:
            now = time.monotonic()
            self.failures = {k: v for k, v in self.failures.items() if now - v[0] < 300}
            start, n = self.failures.get(ip, (now, 0))
            if n >= 10 or len(self.failures) >= 4096:
                return 429, None
            if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), self.digest):
                self.failures[ip] = (start, n + 1)
                return 403, None
            self.failures.pop(ip, None)
            self.sessions = {k: v for k, v in self.sessions.items() if now < v}
            if len(self.sessions) >= 32:
                self.sessions.pop(next(iter(self.sessions)))
            token = secrets.token_urlsafe(32)
            self.sessions[token] = now + DURATION
            return 200, token

    def check(self, token, logout=False):
        with self.lock:
            if logout:
                self.sessions.pop(token, None)
                return False
            return self.sessions.get(token, 0) > time.monotonic()


def cookie(value):
    return (f"{COOKIE}={value}; Path={PREFIX}; Max-Age={DURATION if value else 0}; "
            "Secure; HttpOnly; SameSite=Strict")


class Web(BaseHTTPRequestHandler):
    server_version = "Tinglan"
    sys_version = ""

    def log_message(self, *args):
        pass

    def reply(self, code, data, mime="application/json", token=None):
        raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        asset = mime != "application/json"
        compressed = asset and len(raw) >= 512 and "gzip" in self.headers.get("Accept-Encoding", "").split(", ")
        if compressed:
            raw = gzip.compress(raw, compresslevel=5, mtime=0)
        if asset:
            tag = '"' + hashlib.sha256(raw).hexdigest()[:24] + '"'
            if self.headers.get("If-None-Match") == tag:
                code = 304
        self.send_response(code)
        if asset:
            self.send_header("ETag", tag)
            self.send_header("Vary", "Accept-Encoding")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "private, no-store" if mime == "application/json" else "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        if token is not None:
            self.send_header("Set-Cookie", cookie(token))
        self.end_headers()
        if self.command != "HEAD" and code != 304:
            self.wfile.write(raw)

    def session(self, logout=False):
        try:
            token = SimpleCookie(self.headers.get("Cookie", ""))[COOKIE].value
        except Exception:
            token = ""
        return self.server.access.check(token, logout)

    def target(self):
        path = self.path.partition("?")[0]
        return path[len(PREFIX):] if path.startswith(PREFIX) else None

    def do_GET(self):
        path = self.target()
        if path in FILES:
            name, mime = FILES[path]
            return self.reply(200, (ROOT / "static" / name).read_bytes(), mime)
        if path == "api/session":
            return self.reply(200, {"active": self.session()})
        if path == "api/ledger" and not self.session():
            return self.reply(401, {"error": "private"})
        if path in ("api/prices", "api/ledger"):
            try:
                data = self.server.reader(path.split("/")[-1])
            except (OSError, ValueError):
                return self.reply(503, {"error": "offline"})
            return self.reply(200, {**data, "now": int(time.time())})
        return self.reply(404, {})

    do_HEAD = do_GET

    def do_POST(self):
        if (self.headers.get("Origin") != self.server.origin
                or self.headers.get("X-Board") != "1"
                or self.headers.get("Transfer-Encoding")):
            return self.reply(403, {})
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.reply(400, {})
        if not 0 <= size <= 128:
            return self.reply(413, {})
        body = self.rfile.read(size)
        if self.target() == "api/logout":
            self.session(logout=True)
            return self.reply(200, {"active": False}, token="")
        if self.target() == "api/login":
            code, token = self.server.access.login(self.headers.get("X-Real-IP", "local"), body)
            return self.reply(code, {"active": code == 200}, token=token)
        return self.reply(404, {})


def serve(digest, port=18084, reader=read_source, origin=ORIGIN):
    server = ThreadingHTTPServer(("127.0.0.1", port), Web)
    server.origin = origin
    server.reader = reader
    server.access = Access(digest)
    return server


if __name__ == "__main__":
    if not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", DOMAIN):
        raise RuntimeError("Set TINGLAN_DOMAIN before starting the board")
    digest = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "digest").read_text().strip()
    if len(digest) != 64:
        raise ValueError("invalid configuration")
    with serve(digest) as server:
        server.serve_forever()
