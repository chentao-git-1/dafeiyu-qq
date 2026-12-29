"""The credential lives in this isolated reader. Serve two cached projections over Unix IPC."""
from __future__ import annotations

import json
import os
import socket
import socketserver
import struct
import threading
import time
from pathlib import Path

from records import World, prices, ledger


LIFETIME = {"prices": 1800, "ledger": 300}
ENDPOINT = "/run/tinglan-source/reader.sock"


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


class Snapshots:
    def __init__(self, folder, world):
        self.folder, self.world = folder, world
        self.locks = {k: threading.Lock() for k in LIFETIME}
        self.upstream = threading.Lock()
        self.retry = {}
        self.values = {}
        for name in LIFETIME:
            file = self.folder / (name + ".json")
            if file.exists():
                self.values[name] = json.loads(file.read_bytes())

    def update(self, name):
        try:
            with self.upstream:
                if name == "prices":
                    fresh = {"data": prices(self.world)}
                else:
                    fresh = ledger(self.world, self.values.get(name))
                fresh["updated"] = int(time.time())
                dest = self.folder / (name + ".json")
                temp = dest.with_suffix(".new")
                temp.write_bytes(encode(fresh))
                temp.replace(dest)
                self.values[name] = fresh
                self.retry.pop(name, None)
        except Exception as exc:
            # No upstream response, private fields, URLs or keys in journal.
            self.retry[name] = time.monotonic() + 120
            print("reader", name, type(exc).__name__, flush=True)
        finally:
            self.locks[name].release()

    def get(self, name):
        old = self.values.get(name)
        ttl = LIFETIME[name]
        lock = self.locks[name]
        migrate = name == "ledger" and old and "supplies" not in old["data"]
        if (migrate or not old or time.time() >= old["updated"] + ttl) and (
                time.monotonic() >= self.retry.get(name, 0)) and lock.acquire(blocking=False):
            threading.Thread(target=self.update, args=(name,), daemon=True).start()
        value = self.values.get(name)
        return {"updated": value["updated"] if value else None, "ttl": ttl, "loading": lock.locked(),
                "delayed": name in self.retry, "data": value["data"] if value else None}


class Reader(socketserver.BaseRequestHandler):
    def handle(self):
        import pwd
        who = self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        uid = struct.unpack("3i", who)[1]
        if uid and pwd.getpwuid(uid).pw_name != "tlboard":
            return
        self.request.settimeout(2)
        with self.request.makefile("rb") as f:
            key = f.readline(12).strip().decode("ascii")
        if key in LIFETIME:
            self.request.sendall(encode(self.server.snapshots.get(key)))


if __name__ == "__main__":
    os.umask(0o077)
    Path(ENDPOINT).unlink(missing_ok=True)
    reader = World(Path(os.environ["CREDENTIALS_DIRECTORY"]) / "world")
    with socketserver.UnixStreamServer(ENDPOINT, Reader) as server:
        server.snapshots = Snapshots(Path(os.environ["STATE_DIRECTORY"]), reader)
        # Dynamic systemd users are authenticated by the kernel's peer credentials.
        os.chmod(ENDPOINT, 0o666)
        server.serve_forever()
