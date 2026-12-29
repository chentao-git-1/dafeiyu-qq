"""One-use local setup page. The remote endpoint only receives a verifier over pinned SSH."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import hashlib
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import webbrowser
from urllib.parse import urlsplit

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from credentials import enroll,valid_name,valid_password
BRIDGE=HERE.parents[3]/'tmp/colab-bridge-20261214'

def room_domain():
    domain=os.environ.get('TINGLAN_DOMAIN','').strip()
    if not domain:
        try:
            domain=(HERE.parents[1]/'tinglan-domain.local').read_text(encoding='utf-8').strip()
        except (OSError,UnicodeError):
            return ''
    return domain if re.fullmatch(r'[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+',domain) else ''

def install(record):
    # The same value may be retried if the remote connection broke after the
    # system accepted it. No command line, environment or log contains it.
    if not __debug__ or not (BRIDGE/'ops.py').is_file():raise RuntimeError('Missing verified local bridge')
    sys.path.insert(0,str(BRIDGE))
    import ops
    payload=json.dumps(record,separators=(',',':')).encode()
    with ops.connect()as c:
        code,raw,_=ops.run(c,'/usr/bin/python3 -I -B /opt/tinglan-remote/owner.py',payload,timeout=40)
    if code==0 and raw.strip()==b'created':return 200
    if code==0 and raw.strip()==b'already':return 409
    return 503

class Handler(BaseHTTPRequestHandler):
    server_version='Tinglan'
    sys_version=''
    def log_message(self,*a):pass

    def send(self,status=200,body=b'{}',kind='application/json; charset=utf-8'):
        self.send_response(status)
        self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store, private')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Cross-Origin-Opener-Policy','same-origin')
        self.send_header('Cross-Origin-Resource-Policy','same-origin')
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'; connect-src 'self'; form-action 'self'")
        self.send_header('X-Content-Type-Options','nosniff')
        self.end_headers()
        try:self.wfile.write(body)
        except OSError:pass

    def local(self):
        return self.headers.get('Host')==self.server.netloc and self.client_address[0]=='127.0.0.1'

    def do_GET(self):
        if not self.local():return self.send(403)
        path=urlsplit(self.path).path
        types={'/':('portal.html','text/html'),'/portal.css':('portal.css','text/css'),'/portal.js':('portal.js','text/javascript')}
        if path not in types:return self.send(404)
        name,mime=types[path]
        data=(HERE/name).read_bytes()
        if path=='/':
            if data.count(b'data-mode="login"')!=1:return self.send(503)
            data=data.replace(b'data-mode="login"',b'data-mode="setup"')
        self.send(200,data,mime+'; charset=utf-8')

    def do_POST(self):
        if (not self.local() or self.path!='/setup' or self.headers.get('Origin')!='http://'+self.server.netloc
                or self.headers.get('Sec-Fetch-Site','same-origin')!='same-origin'
                or self.headers.get('Content-Type','').split(';')[0].strip()!='application/json'
                or self.headers.get('Transfer-Encoding')):return self.send(403)
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 2<=n<=3072:return self.send(400)
            body=json.loads(self.rfile.read(n))
            if not isinstance(body,dict) or set(body)!={'username','password','entry'}:return self.send(400)
        except (ValueError,UnicodeError,RecursionError,OSError):return self.send(400)
        host=self.server
        with host.lock:
            entry=body.pop('entry')
            if (not host.ticket or not isinstance(entry,str) or not entry.isascii()
                    or not secrets.compare_digest(host.ticket,entry) or time.monotonic()>=host.due):
                return self.send(403)
            if not valid_name(body['username']) or not valid_password(body['password']):return self.send(400)
            try:
                record=enroll(body['username'],body['password'])
                body.clear()
                status=host.submit(record)
            except Exception:
                status=503
            if status in (200,409):
                host.ticket=None
                host.due=time.monotonic()+20
            payload={'ok':True,'domain':room_domain()} if status==200 else {}
            self.send(status,json.dumps(payload).encode())

class LocalSetup(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=False
    def get_request(self):
        conn,addr=super().get_request()
        conn.settimeout(12)
        return conn,addr
    def handle_error(self,*args):pass

def start(submit=install):
    host=LocalSetup(('127.0.0.1',0),Handler)
    host.timeout=.6
    host.netloc='127.0.0.1:'+str(host.server_address[1])
    host.lock=threading.Lock()
    host.ticket=secrets.token_urlsafe(32)
    host.due=time.monotonic()+900
    host.submit=submit
    return host

def main():
    with start()as host:
        if not webbrowser.open('http://'+host.netloc+'/#entry='+host.ticket):
            raise RuntimeError('Browser unavailable')
        while host.lock.locked() or time.monotonic()<host.due:host.handle_request()

if __name__=='__main__':
    try:main()
    except Exception:
        if os.name=='nt':
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,'未能打开账号设置页。请关闭窗口后重试。','听澜手记',0x10)
        raise SystemExit(1)
