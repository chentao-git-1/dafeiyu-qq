"""Open the owner's existing SSH connection. No credentials in the web page."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from http.cookies import SimpleCookie
import contextlib
import hashlib
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import time
import webbrowser
import zlib

HERE=Path(__file__).resolve().parent
STATIC=HERE/"static"
BRIDGE=HERE.parents[2]/"tmp"/"colab-bridge-20261214"
sys.path.insert(0,str(BRIDGE))
ASSETS={"":"index.html","index.html":"index.html","room.js":"room.js","room.css":"room.css","seal.svg":"seal.svg"}
ASSETS.update({"friends.js":"friends.js","friends.css":"friends.css"})
ASSETS.update({"bonds.js":"bonds.js","bonds.css":"bonds.css"})
ASSETS.update({"kitchen.js":"kitchen.js","kitchen.css":"kitchen.css"})
PAGES={"home","life","memory","growth","album","health","friends","bonds","kitchen"}
SESSION=secrets.token_urlsafe(32)
FIRST=secrets.token_urlsafe(32)
COOKIE="tinglan_"+secrets.token_hex(6)
PINS=re.compile(r"(?:[Lgrtmfp][0-9a-f]{14,20}|memory-[0-9a-f]{20})")


class Reader:
    def __init__(self):
        self.conn=self.channel=None
        self.lock=threading.Lock()
        self.cover_path=HERE/"cover.png"

    def connect(self):
        import ops
        self.conn=ops.connect()
        self.i,self.o,self.e=self.conn.exec_command("sudo -n /usr/bin/python3 -I -B -u /opt/tinglan-room/reader.py",timeout=28)
        self.channel=self.i.channel

    def close(self):
        for item in (self.channel,self.conn):
            with contextlib.suppress(Exception):
                if item:item.close()
        self.conn=self.channel=None

    def read(self,msg):
        # Re-establish read-only requests on disconnect. Never replay a write.
        cover=None
        if msg.get("page")=="photo" and msg.get("ref")=="cover":
            # Keep the cover outside ASSETS. The remote reader still checks the
            # binding and the live file before approving the local bytes.
            path=self.cover_path
            with contextlib.suppress(OSError):
                if path.resolve()==path and path.is_file() and path.stat().st_size<=1048576:
                    cached=path.read_bytes()
                    if cached.startswith(b"\x89PNG\r\n\x1a\n"):
                        cover=cached
                        msg=dict(msg,cover_sha256=hashlib.sha256(cover).hexdigest())
        with self.lock:
            for attempt in range(1 if msg['page']=='pin' else 2):
                try:
                    if not self.channel or self.channel.closed:self.connect()
                    self.channel.sendall(json.dumps(msg,separators=(',',':')).encode()+b'\n')
                    header=self.o.read(4)
                    if len(header)!=4:raise EOFError()
                    length=int.from_bytes(header,'big')
                    if not 1<=length<=22*1024*1024:raise ValueError()
                    raw=self.o.read(length)
                    if len(raw)!=length:raise EOFError()
                    if raw==b'P' and cover is not None:return cover
                    if raw[:1]==b'P'and msg['page']in ('photo','thumb'):
                        return raw[1:]
                    if raw[:1]==b'J'and msg['page']not in ('photo','thumb'):
                        obj=json.loads(zlib.decompress(raw[1:]))
                        if msg.get('page') in ('home','friends','bonds'):
                            avatar=obj.get('avatar')or{}
                            idx,name=avatar.get('slot'),avatar.get('title')
                            self.cover_path=HERE/'cover.png'
                            if type(idx)is int and 1<=idx<=96 and idx!=87 and isinstance(name,str) and re.fullmatch(r'[\u3400-\u9fff]{1,16}',name):
                                gallery=HERE.parents[2]/'output/dafeiyu-chibi-20261224-1955/陈听澜Q版表情包'
                                self.cover_path=gallery/f'{idx:03}-{name}.png'
                        return obj
                    raise ValueError('response rejected')
                except (EOFError,ConnectionError,OSError):
                    self.close()
                    if attempt or msg['page']=='pin':raise
                except Exception:
                    self.close()
                    raise


class Handler(BaseHTTPRequestHandler):
    server_version="Room"
    sys_version=""
    def log_message(self,*args):pass

    def send(self,obj,code=200,kind="application/json; charset=utf-8",ticket=False):
        if not isinstance(obj,bytes):obj=json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode()
        self.send_response(code)
        self.send_header('Cache-Control','no-store, private')
        self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(len(obj)))
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Cross-Origin-Resource-Policy','same-origin')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'none'")
        if ticket:self.send_header('Set-Cookie',f'{COOKIE}={SESSION}; HttpOnly; SameSite=Strict; Path=/')
        self.end_headers()
        with contextlib.suppress(OSError):self.wfile.write(obj)

    def same_host(self):
        return self.headers.get('Host')==self.server.netloc

    def private(self):
        try:
            c=SimpleCookie(self.headers.get("Cookie",""))
            return bool(self.same_host()and COOKIE in c and secrets.compare_digest(c[COOKIE].value,SESSION)
                        and self.headers.get("Sec-Fetch-Site","same-origin")in ("same-origin","none"))
        except Exception:return False

    def do_GET(self):
        if not self.same_host():return self.send({},403)
        path=urlsplit(self.path).path
        if path[1:]in ASSETS:
            file=STATIC/ASSETS[path[1:]]
            return self.send(file.read_bytes(),kind={".svg":"image/svg+xml",".css":"text/css",".js":"text/javascript",".html":"text/html"}[file.suffix]+"; charset=utf-8")
        if not self.private():return self.send({},403)
        self.server.at=time.monotonic()
        try:
            if path.startswith("/api/") and path[5:] in PAGES:
                return self.send(self.server.reader.read(dict(page=path[5:])))
            m=re.fullmatch(r"/(photo|thumb)/(p[0-9a-f]{20}|cover)",path)
            if m:
                data=self.server.reader.read(dict(page=m[1],ref=m[2]))
                mime="image/png" if data.startswith(b"\x89PNG")else "image/jpeg" if data.startswith(b"\xff\xd8")else "image/webp" if data.startswith(b"RIFF")else None
                if mime:return self.send(data,kind=mime)
            self.send({},404)
        except Exception:self.send({"unavailable":True},503)

    def do_POST(self):
        if (not self.same_host() or self.headers.get("Origin")!="http://"+self.server.netloc
                or self.headers.get("Content-Type","").split(";")[0]!="application/json"):return self.send({},403)
        try:
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<600:raise ValueError()
            obj=json.loads(self.rfile.read(length))
            if not isinstance(obj,dict):raise ValueError()
        except Exception:return self.send({},400)
        if self.path=="/session":
            supplied=obj.get("entry")
            if self.private():return self.send({"ok":True})
            with self.server.gate:
                if (not isinstance(supplied,str) or not supplied.isascii() or not self.server.entry
                        or not secrets.compare_digest(self.server.entry,supplied)):
                    return self.send({},403)
                self.server.entry=None
            return self.send({"ok":True},ticket=True)
        if not self.private():return self.send({},403)
        self.server.at=time.monotonic()
        if self.path=="/api/pin"and obj.get("section")in ("memory","life","album","growth")and type(obj.get("enabled"))is bool and PINS.fullmatch(str(obj.get("ref",""))):
            try:
                return self.send(self.server.reader.read(dict(page="pin",section=obj["section"],ref=obj["ref"],enabled=obj["enabled"])))
            except Exception:return self.send({"unavailable":True},503)
        if self.path=="/close":
            self.server.stopped=True
            return self.send({"ok":True})
        return self.send({},404)


def server(reader):
    box=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    box.at=time.monotonic()
    box.entry=FIRST
    box.gate=threading.Lock()
    box.timeout=2
    box.reader=reader
    box.stopped=False
    box.netloc=f"127.0.0.1:{box.server_address[1]}"
    return box


def main():
    reader=Reader()
    with server(reader) as box:
        try:
            page={"--friends":"&page=friends","--bonds":"&page=bonds"}.get(sys.argv[1],"") if len(sys.argv)==2 else ""
            webbrowser.open("http://"+box.netloc+"/#entry="+FIRST+page)
            while not box.stopped and time.monotonic()-box.at<2700:box.handle_request()
        finally:reader.close()

if __name__=="__main__":main()
