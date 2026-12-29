"""Private HTTPS frontend behind the existing Nginx. No bot or SSH credentials."""
from collections import OrderedDict,deque
from http import HTTPStatus
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import sys
import threading
import time

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from credentials import verify,valid_record

DOMAIN=os.environ.get('TINGLAN_DOMAIN','').strip()
ORIGIN='https://'+DOMAIN
BASE='/room/'
COOKIE='__Secure-tlroomv1'
BRIDGE='/run/tinglan-room-bridge.sock'
IDLE=1800
MAX_LIFE=12*3600
MAX_CONNECTIONS=10
PAGES=frozenset(('home','life','memory','growth','album','health','friends','bonds','kitchen'))
PRIVATE={'room.js','room.css','seal.svg','friends.js','friends.css','bonds.js','bonds.css','kitchen.js','kitchen.css'}
PUBLIC={'portal.js','portal.css'}
FORMATS={'.js':'text/javascript; charset=utf-8','.css':'text/css; charset=utf-8',
         '.html':'text/html; charset=utf-8','.svg':'image/svg+xml'}
JSON='application/json; charset=utf-8'
HEADERS=[
    ('Cache-Control','no-store, private, max-age=0'),('Pragma','no-cache'),
    ('X-Content-Type-Options','nosniff'),('X-Frame-Options','DENY'),
    ('Referrer-Policy','no-referrer'),('X-Robots-Tag','noindex, nofollow, noarchive, nosnippet'),
    ('Cross-Origin-Resource-Policy','same-origin'),('Cross-Origin-Opener-Policy','same-origin'),
    ('Permissions-Policy','camera=(), microphone=(), geolocation=(), payment=()'),
    ('Content-Security-Policy',"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"),
]
REF=re.compile(r'(?:[Lgrtmfp][0-9a-f]{14,20}|memory-[0-9a-f]{20})')

def json_bytes(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()

def unique_pairs(items):
    obj=dict(items)
    if len(obj)!=len(items):raise ValueError
    return obj

def bridge(msg):
    payload=json_bytes(msg)
    if len(payload)>1023:raise ValueError
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)as conn:
        conn.settimeout(22)
        conn.connect(BRIDGE)
        _,uid,_=struct.unpack('3i',conn.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
        if uid!=0:raise PermissionError
        conn.sendall(payload+b'\n')
        conn.shutdown(socket.SHUT_WR)
        with conn.makefile('rb')as stream:
            header=stream.read(4)
            if len(header)!=4:raise EOFError
            size=int.from_bytes(header,'big')
            if not 2<=size<=32*1024*1024+1:raise ValueError
            data=stream.read(size)
    if len(data)!=size:raise EOFError
    if msg['page']in ('photo','thumb'):
        if data[:1]!=b'P' or len(data)>20*1024*1024+1:raise ValueError
        picture=data[1:]
        if picture.startswith(b'\x89PNG\r\n\x1a\n'):kind='image/png'
        elif picture.startswith(b'\xff\xd8\xff'):kind='image/jpeg'
        elif picture[:4]==b'RIFF' and picture[8:12]==b'WEBP':kind='image/webp'
        else:raise ValueError
        return picture,kind
    if data[:2]!=b'J{':raise ValueError
    return data[1:],JSON

class Auth:
    def __init__(self,record,clock=time.monotonic):
        self.clock=clock
        self.record=record
        self.sessions=OrderedDict()
        self.lock=threading.Lock()
        self.hasher=threading.BoundedSemaphore(1)
        self.limits=OrderedDict()
        self.fails=deque()
        if record!={'pending':True} and not valid_record(record):raise ValueError('Invalid account state')

    @staticmethod
    def digest(raw):
        if not raw or not re.fullmatch('[A-Za-z0-9_-]{43}',raw):return ''
        return hashlib.sha256(raw.encode('ascii')).digest()

    def prune(self,now):
        for k,(start,at) in list(self.sessions.items()):
            if now-start>=MAX_LIFE or now-at>=IDLE:self.sessions.pop(k,None)

    def lookup(self,raw,touch=False):
        key=self.digest(raw)
        if not key:return 0
        with self.lock:
            now=self.clock()
            self.prune(now)
            if key not in self.sessions:return 0
            start,at=self.sessions[key]
            if touch:
                self.sessions[key]=(start,now)
                self.sessions.move_to_end(key)
                at=now
            return max(1,int(min(start+MAX_LIFE,at+IDLE)-now))

    def logout(self,raw):
        with self.lock:self.sessions.pop(self.digest(raw),None)

    def login(self,ip,previous,name,password):
        if self.record=={'pending':True}:return 409,None
        if not self.hasher.acquire(blocking=False):return 429,None
        try:
            now=self.clock()
            with self.lock:
                while self.fails and self.fails[0]<=now-300:self.fails.popleft()
                # Single-owner site. Limit distributed guesses as well as a single source.
                if len(self.fails)>=30:return 429,None
                bucket=self.limits.setdefault(ip,deque())
                self.limits.move_to_end(ip)
                while len(self.limits)>128:self.limits.popitem(last=False)
                while bucket and bucket[0]<=now-300:bucket.popleft()
                if len(bucket)>=5:return 429,None
            good=verify(self.record,name,password)
            with self.lock:
                now=self.clock()
                if not good:
                    bucket.append(now)
                    self.fails.append(now)
                    return 401,None
                bucket.clear()
                self.prune(now)
                self.sessions.pop(self.digest(previous),None)
                while len(self.sessions)>=MAX_CONNECTIONS:self.sessions.popitem(last=False)
                token=secrets.token_urlsafe(32)
                self.sessions[self.digest(token)]=(now,now)
                return 200,token
        finally:self.hasher.release()

def cookie(token):
    value=COOKIE+'='+token+'; Secure; HttpOnly; SameSite=Strict; Path='+BASE
    return value if token else value+'; Max-Age=0'

class Portal:
    def __init__(self,record,service=bridge,files=None):
        self.auth=Auth(record)
        self.reader=service
        self.assets={}
        if files is not None:self.assets=files
        else:
            for k in (PUBLIC|{'portal.html'}|PRIVATE|{'index.html'}):
                p=HERE/k if k in PUBLIC or k=='portal.html' else HERE/'static'/k
                if not p.is_file() or p.resolve()!=p:raise ValueError('Missing asset')
                self.assets[k]=p.read_bytes()

    def __call__(self,env,start_response):
        method=env.get('REQUEST_METHOD','')
        def respond(status,body=b'{}',mime=JSON,extra=()):
            headers=HEADERS+list(extra)
            if status!=204:headers+=[('Content-Type',mime),('Content-Length',str(len(body)))]
            start_response(str(status)+' '+HTTPStatus(status).phrase,headers)
            return [b'' if method=='HEAD' or status==204 else body]
        def file_response(name,extra=()):
            return respond(200,self.assets[name],FORMATS[Path(name).suffix],extra)
        if (env.get('REMOTE_ADDR')!='127.0.0.1' or env.get('HTTP_HOST')!=DOMAIN or
                env.get('HTTP_X_TL_SCHEME')!='https'):return respond(403)
        try:
            addr=ipaddress.ip_address(env.get('HTTP_X_TL_ADDRESS',''))
            ip=str(addr) if addr.version==4 else str(ipaddress.ip_network((addr,64),strict=False))
        except ValueError:return respond(403)
        path=env.get('PATH_INFO','')
        if not path.startswith(BASE):return respond(404)
        part=path[len(BASE):]
        if method not in ('GET','HEAD','POST'):return respond(405)
        site=env.get('HTTP_SEC_FETCH_SITE','')
        token=env.get('HTTP_X_TL_SESSION','')
        if method=='POST':
            if (env.get('HTTP_ORIGIN')!=ORIGIN or site not in ('same-origin','') or
                    env.get('CONTENT_TYPE','').split(';',1)[0].strip().lower()!='application/json'):
                return respond(403)
            if part not in ('auth','api/pin','close'):return respond(404)
            try:
                length=int(env.get('CONTENT_LENGTH','0'))
                if not 2<=length<=3072:return respond(413)
                body=json.loads(env['wsgi.input'].read(length).decode('utf8'),object_pairs_hook=unique_pairs)
                if not isinstance(body,dict):return respond(400)
            except (UnicodeError,ValueError,RecursionError,KeyError,TypeError):return respond(400)
            if part=='auth':
                if set(body)!={'username','password'}:return respond(400)
                status,issued=self.auth.login(ip,token,body['username'],body['password'])
                if status==200:return respond(200,b'{"ok":true}',extra=[('Set-Cookie',cookie(issued))])
                return respond(status,extra=[('Retry-After','300')] if status==429 else [])
            if part=='close':
                self.auth.logout(token)
                return respond(204,extra=[('Set-Cookie',cookie(''))])
        elif not part:
            if self.auth.lookup(token,True):return file_response('index.html')
            return file_response('portal.html')
        elif part in PUBLIC:return file_response(part)
        if site not in ('same-origin','none',''):return respond(403)
        remaining=self.auth.lookup(token,touch=part.startswith('api/'))
        if not remaining:return respond(401)
        extra=[('X-Tinglan-Expires',str(remaining))]
        if part in PRIVATE:return file_response(part,extra)
        if method=='POST' and part=='api/pin':
            if (set(body)!={'section','ref','enabled'} or body['section'] not in ('memory','life','album','growth')
                    or not isinstance(body['ref'],str) or not REF.fullmatch(body['ref']) or type(body['enabled']) is not bool):
                return respond(400)
            msg=dict(page='pin',**body)
        elif method=='GET' and part.startswith('api/') and part[4:] in PAGES:
            msg=dict(page=part[4:])
        elif method=='GET' and (m:=re.fullmatch(r'(photo|thumb)/(cover|p[0-9a-f]{20})',part)):
            msg=dict(page=m[1],ref=m[2])
        else:return respond(404)
        try:
            raw,mime=self.reader(msg)
        except Exception:
            return respond(503)
        remaining=self.auth.lookup(token)
        if not remaining:return respond(401)
        return respond(200,raw,mime,[('X-Tinglan-Expires',str(remaining))])

def main():
    if not re.fullmatch(r'[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+',DOMAIN):
        raise RuntimeError('Set TINGLAN_DOMAIN before starting the room')
    # Waitress is extracted from the verified Ubuntu package only for this service.
    sys.path.insert(0,str(HERE/'lib'))
    from waitress import serve
    credential=Path(os.environ['CREDENTIALS_DIRECTORY'])/'account'
    app=Portal(json.loads(credential.read_bytes()))
    serve(app,host='127.0.0.1',port=18085,threads=5,connection_limit=64,channel_timeout=32,
          max_request_body_size=4096,max_request_header_size=12288,ident='',
          expose_tracebacks=False,log_socket_errors=False,clear_untrusted_proxy_headers=True)

if __name__=='__main__':main()
