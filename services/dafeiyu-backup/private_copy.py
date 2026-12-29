"""Create an ordinary, dated Windows ZIP from one verified Tinglan snapshot."""
import argparse
import concurrent.futures
import contextlib
import datetime
import hashlib
import io
import json
import lzma
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shlex
import shutil
import sys
import tarfile
import tempfile
import threading
import zipfile
import zlib


LOCAL = Path.home() / "听澜备份"
BLOCK = 512 * 1024
ARCHIVE = re.compile(r"(?:manual/)?dafeiyu-[0-9]{8}-[0-9]{6}\.tar\.gz")
BLOB = re.compile(r"photo-objects/[a-f0-9]{64}\.blob")
NAME = re.compile(r"听澜备份-\d{4}-\d{2}-\d{2}\.zip")
INDEX = ".recovery/zip-v1.json"
PHOTO_MAP = ".recovery/private-photos-v1.json"
PROGRAM_MAP = ".recovery/program-v1.json"
GALLERY = "plugin_data/astrbot_plugin_dafeiyu_draw/delivered/"


def require(test, message):
    if not test:
        raise ValueError(message)


def validate(plan):
    require(plan.get("version") == 1 and plan.get("block") == BLOCK, "备份格式不匹配")
    files = plan["files"]
    require(0 < len(files) < 20000 and ARCHIVE.fullmatch(files[0]["path"]), "缺少数据备份")
    for i, row in enumerate(files):
        name, size, sha = row["path"], row["bytes"], row["sha"]
        require(0 < size < 8 * 1024**3 and re.fullmatch("[a-f0-9]{64}", sha), "清单格式错误")
        if i:
            require(BLOB.fullmatch(name) and name == "photo-objects/" + sha + ".blob", "照片清单错误")
    require(len({r["path"] for r in files}) == len(files), "清单条目重复")
    return files


def chunks(row):
    # An interrupted download of a new photograph retries only a small part.
    block = 96 * 1024 if BLOB.fullmatch(row["path"]) else BLOCK
    for offset in range(0, row["bytes"], block):
        yield offset, min(block, row["bytes"] - offset)


# This program runs as a read-only SSH command. All replies are confined to
# an existing archive or a content-addressed object listed in its photo map.
PATHS = r"""
from pathlib import Path
import sys,os,re,json,tarfile,hashlib
root=Path('/root/backups/dafeiyu')
assert root.resolve()==root
kind,name,offset,size=sys.argv[1:]
archive=re.compile(r'(?:manual/)?dafeiyu-[0-9]{8}-[0-9]{6}\.tar\.gz')
blob=re.compile(r'photo-objects/[a-f0-9]{64}\.blob')
def path(name):
 p=root/name
 assert (archive.fullmatch(name) or blob.fullmatch(name)) and p.is_file() and p.resolve()==p
 return p
"""
READER = PATHS + r"""
if kind=='list':
 if name=='latest':
  choices=[q for d in (root,root/'manual')for q in d.glob('dafeiyu-*.tar.gz')if archive.fullmatch(q.relative_to(root).as_posix()) and q.resolve()==q]
  name=max(choices,key=lambda q:q.stat().st_mtime).relative_to(root).as_posix()
 assert archive.fullmatch(name)
 p=path(name)
 with tarfile.open(p,'r:gz')as z:
  entry=z.getmember(p.name[:-7]+'/.recovery/private-photos-v1.json')
  assert entry.isfile() and 0<entry.size<64000000
  meta=json.load(z.extractfile(entry))
 assert meta['version']==1
 rows=[]
 for n in [name]+['photo-objects/'+v+'.blob' for v in sorted(set(meta['files'].values()))]:
  f=path(n)
  hasher=hashlib.sha256()
  with f.open('rb') as stream:
   for chunk in iter(lambda:stream.read(524288),b''):hasher.update(chunk)
  h=hasher.hexdigest()
  assert n==name or f.stem==h
  rows.append(dict(path=n,bytes=f.stat().st_size,sha=h))
 print(json.dumps(dict(version=1,block=524288,files=rows),separators=(',',':')))
else:
 assert kind in ('get','paced')
 p=path(name)
 a,b=int(offset),int(size)
 assert 0<=a and 0<b<=524288 and a+b<=p.stat().st_size
 with p.open('rb')as f:
  f.seek(a)
  s=f.read(b)
 assert len(s)==b
 data=hashlib.sha256(s).digest()+s
 if kind=='get':
  sys.stdout.buffer.write(data)
 else:
  import time
  for i in range(0,len(data),650):
   sys.stdout.buffer.write(data[i:i+650])
   time.sleep(.022)
"""

# Read two existing snapshots, never the changing live data. Keep all tar
# headers, ordering and padding. Zero only byte ranges available in the old
# local ZIP, then send a compact description of how to fill them in.
DELTA_READER = PATHS + r"""
import gzip,lzma,time
assert re.fullmatch(r'delta-[0-9]{1,8}-[0-5]',kind) and archive.fullmatch(name) and archive.fullmatch(offset)
_,start,attempt=kind.split('-')
new,old=path(name),path(offset)
if new.stat().st_size>128*1024**2 or old.stat().st_size>128*1024**2:sys.exit(2)
with old.open('rb') as f:
 assert hashlib.file_digest(f,'sha256').hexdigest()==size
step=4096
limit=160*1024**2
def members(p):
 prefix=p.name[:-7]+'/'
 total=0
 with tarfile.open(p,'r|gz',bufsize=256*1024) as tar:
  for m in tar:
   if m.isdir():continue
   total+=m.size
   assert m.isfile() and m.name.startswith(prefix) and total<=limit
   yield m.name[len(prefix):],m,tar
prior={}
for key,m,tar in members(old):
 with tar.extractfile(m) as f:
  prior[key]=[hashlib.sha256(f.read(step)).digest() for _ in range(0,m.size,step)]
with new.open('rb') as f:header=f.read(1024)
assert header[:3]==bytes([31,139,8]) and header[3] in (0,8)
end=10 if header[3]==0 else header.index(0,10)+1
with gzip.open(new,'rb') as f:
 body=bytearray(f.read(limit+1))
assert len(body)<=limit
ranges=[]
for key,m,tar in members(new):
 pages=prior.get(key,())
 for n,i in enumerate(range(0,m.size,step)):
  pos=m.offset_data+i
  count=min(step,m.size-i)
  if n>=len(pages) or hashlib.sha256(body[pos:pos+count]).digest()!=pages[n]:continue
  if (ranges and key==ranges[-1][0] and pos==ranges[-1][1]+ranges[-1][3]
      and i==ranges[-1][2]+ranges[-1][3]):
   ranges[-1][3]+=count
  else:ranges.append([key,pos,i,count])
  body[pos:pos+count]=bytes(count)
index=json.dumps([header[:end].hex(),ranges],separators=(',',':')).encode()
enc=lzma.LZMACompressor(preset=1)
packet=enc.compress(len(index).to_bytes(4,'big')+index)+enc.compress(body)+enc.flush()
if len(packet)>min(new.stat().st_size,12*1024**2):sys.exit(2)
print(len(packet),hashlib.sha256(packet).hexdigest(),flush=True)
assert 0<=int(start)<=len(packet)
chunk=560 if int(attempt)<2 else 400
delay=(.024,.035,.042,.052,.068,.080)[int(attempt)]
for i in range(int(start),len(packet),chunk):
 sys.stdout.buffer.write(packet[i:i+chunk])
 time.sleep(delay)
"""


class Remote:
    def __init__(self):
        root = Path(__file__).resolve().parents[3]
        opsdir = root / "tmp/colab-bridge-20261214"
        require((opsdir / "ops.py").is_file() and opsdir.resolve() == opsdir, "当前电脑的服务器连接组件不可用")
        sys.path.insert(0, str(opsdir))
        import ops
        self.connect = ops.connect
        self.local = threading.local()
        self.sessions = {}
        self.guard = threading.Lock()
        self.stopping = threading.Event()

    def close(self):
        self.stopping.set()
        with self.guard:
            sessions, self.sessions = self.sessions, {}
        for conn in sessions.values():
            with contextlib.suppress(Exception):
                conn.close()

    def refresh(self):
        # One command per click. Do not repeat a snapshot if the SSH reply
        # was lost; a retry may download the published file with --snapshot.
        with self.connect() as conn:
            command = shlex.join(["sudo","-n","env","TZ=Asia/Shanghai","/usr/bin/nice","-n","10",
                                  "/usr/bin/python3","-I","-B","/opt/dafeiyu-backup/backup.py","--manual"])
            i, stream, err=conn.exec_command(command,timeout=210)
            i.channel.shutdown_write()
            body=stream.read().decode("utf8","replace")
            if stream.channel.recv_exit_status()!=0:
                raise RuntimeError("新快照未完成")
            names=re.findall(r"/root/backups/dafeiyu/(manual/dafeiyu-[0-9]{8}-[0-9]{6}\.tar\.gz)",body)
            require(len(names)==1,"没有收到已完成的备份标识")
            return names[0]

    def read(self, kind, name, offset=0, size=0):
        require(name == "latest" or ARCHIVE.fullmatch(name) or BLOB.fullmatch(name), "非法归档名")
        for n in range(5):
            # Switch to smaller packets on retry if the link stalls on large SSH writes.
            verb = "paced" if kind == "get" and (n or BLOB.fullmatch(name)) else kind
            command = shlex.join(["sudo","-n","python3","-I","-B","-u","-c",READER,verb,name,str(offset),str(size)])
            if self.stopping.is_set():
                raise concurrent.futures.CancelledError()
            conn = getattr(self.local, "conn", None)
            try:
                if conn is None:
                    opened = self.connect()
                    with self.guard:
                        if not self.stopping.is_set():
                            conn = self.local.conn = opened
                            self.sessions[id(conn)] = conn
                    if conn is None:
                        opened.close()
                        raise concurrent.futures.CancelledError()
                i, stream, err = conn.exec_command(command, timeout=80 if verb == "list" else 25)
                i.channel.shutdown_write()
                body = stream.read()
                if stream.channel.recv_exit_status():
                    raise RuntimeError("远程清单或文件读取失败")
                if kind == "list":
                    return json.loads(body)
                require(len(body) == size + 32 and hashlib.sha256(body[32:]).digest() == body[:32], "传输校验失败")
                return body[32:]
            except Exception:
                if conn is not None:
                    with self.guard:
                        failed = self.sessions.pop(id(conn), None)
                    if failed is not None:
                        with contextlib.suppress(Exception):
                            failed.close()
                self.local.conn = None
                if n == 4 or self.stopping.wait(1 + n):
                    raise


def archive_info(row):
    # The server names the snapshot in Beijing time, even on a PC in another zone.
    root = PurePosixPath(row["path"]).name[:-7]
    stamp = datetime.datetime.strptime(root, "dafeiyu-%Y%m%d-%H%M%S")
    return root, stamp, LOCAL / f"听澜备份-{stamp:%Y-%m-%d}.zip"


def previous_copy():
    return max((p for p in LOCAL.glob("听澜备份-*.zip")
                if NAME.fullmatch(p.name) and p.is_file() and p.resolve() == p), default=None)


def reserved(name):
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(name)
    return PureWindowsPath(name).is_reserved()


def safe_path(name):
    path = PurePosixPath(name)
    return (name and not path.is_absolute() and name == path.as_posix()
            and all(p not in (".", "..") and not p.endswith((" ", "."))
                    and not re.search(r'[\x00-\x1f<>:"\\|?*]', p)
                    and not reserved(p) for p in path.parts))


def reconstruct(cached, previous, row, packet):
    """Only an exact match with the new server archive may enter pack()."""
    decoder = lzma.LZMADecompressor(memlimit=64 * 1024**2)
    data = decoder.decompress(packet, max_length=168 * 1024**2)
    require(decoder.eof and not decoder.unused_data, "差量数据不完整")
    end = 4 + int.from_bytes(data[:4], "big")
    require(4 < end < min(len(data), 8 * 1024**2), "差量目录异常")
    prefix, ranges = json.loads(data[4:end])
    header = bytes.fromhex(prefix)
    require(10 <= len(header) <= 1024 and header[:3] == bytes([31, 139, 8]), "快照头异常")
    body = bytearray(memoryview(data)[end:])
    del data
    last, current = 0, None
    for name, start, offset, size in ranges:
        require(safe_path(name) and name in previous["files"] and last <= start
                and 0 < size <= len(body) - start and offset >= 0, "差量范围异常")
        if name != current:
            require(cached.getinfo(name).file_size <= 160 * 1024**2, "旧文件超出复用范围")
            old = cached.read(name)
            require(hashlib.sha256(old).hexdigest() == previous["files"][name], "旧文件校验失败")
            current = name
        last = start + size
        require(offset + size <= len(old) and not any(memoryview(body)[start:last]), "差量块异常")
        body[start:last] = memoryview(old)[offset:offset + size]
    codec = zlib.compressobj(9 if header[8] == 2 else 6, zlib.DEFLATED, -15)
    footer = zlib.crc32(body).to_bytes(4, "little") + len(body).to_bytes(4, "little")
    result = header + codec.compress(body) + codec.flush() + footer
    require(len(result) == row["bytes"] and hashlib.sha256(result).hexdigest() == row["sha"],
            "差量重建与服务器快照不同")
    return result


def receive_delta(remote, row, name, digest):
    """Resume only the same immutable snapshot pair, in memory, without a server cache."""
    packet = bytearray()
    script = DELTA_READER.encode("utf-8")
    expected = None
    for attempt in range(6):
        verb = f"delta-{len(packet)}-{attempt}"
        command = shlex.join(["sudo", "-n", "nice", "-n", "10", "python3", "-I", "-B", "-u",
                              "-", verb, row["path"], name, digest])
        try:
            with remote.connect() as conn:
                stdin, stream, _ = conn.exec_command(command, timeout=28)
                for start in range(0, len(script), 550):
                    stdin.channel.sendall(script[start:start + 550])
                    remote.stopping.wait(.1)
                stdin.channel.shutdown_write()
                channel = stream.channel
                frame = bytearray()
                while b"\n" not in frame:
                    chunk = channel.recv(128)
                    if not chunk and not frame and channel.exit_status_ready() and channel.recv_exit_status() != 0:
                        raise ValueError("服务器未提供可用差量")
                    if not chunk:
                        raise EOFError
                    frame.extend(chunk)
                    require(len(frame) <= 256, "差量头异常")
                line, _, first = frame.partition(b"\n")
                length, sha = line.decode("ascii").split()
                size = int(length)
                require(0 < size <= 12 * 1024**2 and re.fullmatch("[a-f0-9]{64}", sha), "差量头异常")
                require(expected is None or expected == (size, sha), "重连时差量发生变化")
                expected = (size, sha)
                packet.extend(first)
                while len(packet) < size:
                    chunk = channel.recv(min(size - len(packet), 16384))
                    if not chunk:
                        raise EOFError
                    packet.extend(chunk)
                require(len(packet) == size and hashlib.sha256(packet).hexdigest() == sha, "差量传输校验失败")
                return packet
        except (OSError, EOFError):
            if attempt == 5 or remote.stopping.is_set():
                raise
            print(f"连接中断，已接收 {len(packet):,} 字节，正在续传。", flush=True)
    raise RuntimeError("差量传输未完成")


def try_delta(remote, row):
    previous_path = previous_copy()
    if previous_path is None or not 1024**2 < row["bytes"] <= 128 * 1024**2:
        return None
    try:
        with zipfile.ZipFile(previous_path) as cached:
            previous = json.loads(cached.read(INDEX))
            name, digest = previous["snapshot"], previous["snapshot_sha256"]
            require(previous["version"] == 1 and ARCHIVE.fullmatch(name)
                    and re.fullmatch("[0-9a-f]{64}", digest), "旧快照标识无效")
            print("正在核对可复用的备份内容。", flush=True)
            packet = receive_delta(remote, row, name, digest)
            result = reconstruct(cached, previous, row, packet)
            print(f"已传输差量 {len(packet):,} 字节，重建快照与服务器完整文件一致。", flush=True)
            return result
    except Exception as exc:
        # Fall back to the same pinned archive. Do not expose raw SSH errors.
        print(f"无法复用上次快照，改为完整下载同一快照（{type(exc).__name__}）。", flush=True)
        return None


@contextlib.contextmanager
def receive(row, read_at, pool):
    # Limit outstanding data and check the full digest before consuming a file.
    with tempfile.SpooledTemporaryFile(max_size=64 * 1024**2) as stream:
        digest = hashlib.sha256()
        work = iter(chunks(row))
        queue = []
        while True:
            while len(queue) < 6:
                pair = next(work, None)
                if pair is None:
                    break
                pos, length = pair
                queue.append((pool.submit(read_at, row, pos, length), length))
            if not queue:
                break
            task, size = queue.pop(0)
            data = task.result()
            require(len(data) == size, "收到的文件分块不完整")
            digest.update(data)
            stream.write(data)
        require(digest.hexdigest() == row["sha"], "下载文件校验失败")
        stream.seek(0)
        yield stream


def check_maps(package, hashes):
    programs = json.loads(package.read(PROGRAM_MAP))
    pictures = json.loads(package.read(PHOTO_MAP))
    require(programs["version"] == pictures["version"] == 1, "程序或照片清单格式未知")
    for prefix, record in ((".recovery/program/", programs), (GALLERY, pictures)):
        for key, sha in record["files"].items():
            require(hashes.get(prefix + key) == sha, "原图或程序与服务器清单不一致")
    for name, info in pictures.get("recovered", {}).items():
        require(name in pictures["files"] and info["kind"] in ("original", "qq", "preview")
                and re.fullmatch("[0-9a-f]{64}", info["original_sha"])
                and (info["kind"] == "original") == (pictures["files"][name] == info["original_sha"]),
                "找回照片的文件和版本不一致")
    return len(programs["files"]), len(pictures["files"])


def verify(path):
    with zipfile.ZipFile(path) as z:
        index = json.loads(z.read(INDEX))
        require(index["version"] == 1 and ARCHIVE.fullmatch(index["snapshot"]), "不是听澜 ZIP 备份")
        seen, hashes = set(), {}
        for item in z.infolist():
            name = item.filename.rstrip("/")
            require(safe_path(name) and name.casefold() not in seen and not item.flag_bits & 1
                    and item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                    "ZIP 包含不兼容的路径或格式")
            seen.add(name.casefold())
            if item.is_dir() or name == INDEX:
                continue
            with z.open(item) as source:
                hashes[name] = hashlib.file_digest(source, "sha256").hexdigest()
        require(hashes == index["files"], "ZIP 内容不完整")
        programs, photos = check_maps(z, hashes)
        recovered = len(json.loads(z.read(PHOTO_MAP)).get("recovered", {}))
        print(f"已核对 {len(hashes)} 个文件，含 {programs} 个程序及资源文件、{photos} 张照片，其中 {recovered} 张为历史找回。", flush=True)
        return index


def pack(path, files, read_at, pool, cached):
    root, stamp, _ = archive_info(files[0])
    names, hashes = set(), {}
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as z:
        def add(name, source, mode=0o600):
            require(safe_path(name) and name.casefold() not in names and name.casefold() != INDEX.casefold(),
                    "快照包含不安全或重复路径")
            names.add(name.casefold())
            info = zipfile.ZipInfo(name, stamp.timetuple()[:6])
            info.create_system = 3
            info.external_attr = (0o100000 | mode & 0o777) << 16
            if not name.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".woff2")):
                info.compress_type = zipfile.ZIP_DEFLATED
            digest = hashlib.sha256()
            with z.open(info, "w") as dest:
                while data := source.read(BLOCK):
                    dest.write(data)
                    digest.update(data)
            hashes[name] = digest.hexdigest()

        with receive(files[0], read_at, pool) as stream, tarfile.open(fileobj=stream, mode="r:gz") as archive:
            for member in archive:
                require(member.name == root or member.name.startswith(root + "/"), "快照目录不匹配")
                name = member.name[len(root)+1:]
                if member.isdir():
                    if name:
                        require(safe_path(name) and name.casefold() not in names, "快照目录不安全")
                        names.add(name.casefold())
                        z.mkdir(name, mode=0o700)
                    continue
                require(member.isfile(), "快照包含非常规文件")
                with archive.extractfile(member) as source:
                    add(name, source, member.mode)
        photos = json.loads(z.read(PHOTO_MAP))["files"]
        objects = {row["sha"]: row for row in files[1:]}
        require(set(photos.values()) == set(objects), "原图对象清单不匹配")
        reused = 0
        for name, sha in photos.items():
            require(PurePosixPath(name).name == name and safe_path(name), "照片文件名无效")
            target = GALLERY + name
            if cached is not None:
                # Only reuse an original whose bytes still match the new server manifest.
                try:
                    old = cached.read(target)
                except (KeyError, OSError, zipfile.BadZipFile, RuntimeError):
                    old = None
                if old is not None and hashlib.sha256(old).hexdigest() == sha:
                    add(target, io.BytesIO(old))
                    reused += 1
                    continue
            with receive(objects[sha], read_at, pool) as source:
                add(target, source)
        check_maps(z, hashes)
        index = dict(version=1, snapshot=files[0]["path"], snapshot_sha256=files[0]["sha"], files=hashes)
        z.writestr(INDEX, json.dumps(index, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
        print(f"照片共 {len(photos)} 张，已复用 {reused} 张校验一致的本机照片。", flush=True)
    return index


def publish(plan, read_at):
    files = validate(plan)
    root, stamp, dest = archive_info(files[0])
    require(LOCAL.is_dir() and LOCAL.resolve() == LOCAL, "请检查备份目录")
    require(dest.resolve() == dest and not dest.is_symlink(), "目标文件路径异常")
    require(shutil.disk_usage(LOCAL).free > sum(v["bytes"] for v in files) * 2 + 32 * 1024**2,
            "本机备份剩余空间不足")
    if dest.exists():
        with zipfile.ZipFile(dest) as existing:
            current = json.loads(existing.read(INDEX))
            require(current["version"] == 1 and ARCHIVE.fullmatch(current["snapshot"])
                    and PurePosixPath(current["snapshot"]).name <= root + ".tar.gz",
                    "同名文件不属于本次备份或已有更新的快照")
    print(f"正在打包 {stamp:%Y-%m-%d %H:%M:%S}（北京时间）的快照。", flush=True)
    with tempfile.TemporaryDirectory(dir=LOCAL, prefix=".packing-") as tmp:
        partial = Path(tmp) / dest.name
        with contextlib.ExitStack() as stack:
            pool = stack.enter_context(concurrent.futures.ThreadPoolExecutor(max_workers=3))
            previous = previous_copy()
            cached = None
            if previous:
                with contextlib.suppress(OSError, zipfile.BadZipFile):
                    cached = stack.enter_context(zipfile.ZipFile(previous))
            expected = pack(partial, files, read_at, pool, cached)
        require(verify(partial) == expected, "ZIP 清单复核失败")
        with partial.open("r+b") as output:
            os.fsync(output.fileno())
        os.replace(partial, dest)
    return dest


def update(snapshot, refresh):
    import msvcrt
    LOCAL.mkdir(mode=0o700, exist_ok=True)
    require(LOCAL.resolve() == LOCAL, "备份目录不能是链接")
    # Remove the transient lock on close, including when the program exits unexpectedly.
    def temporary(path, flags):
        return os.open(path, flags | os.O_TEMPORARY)
    with open(LOCAL / ".update.lock", "a+b", opener=temporary) as lock, contextlib.closing(Remote()) as remote:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        if refresh:
            print("正在生成服务器快照，请保持此窗口打开。", flush=True)
            snapshot = remote.refresh()
        plan = remote.read("list", snapshot)
        archive = validate(plan)[0]
        if snapshot != "latest":
            require(archive["path"] == snapshot, "服务器返回了其他快照")
        data = try_delta(remote, archive)

        def read_at(row, pos, size):
            if data is not None and row["path"] == archive["path"]:
                return data[pos:pos + size]
            return remote.read("get", row["path"], pos, size)

        return publish(plan, read_at)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    op = parser.add_mutually_exclusive_group()
    op.add_argument("--snapshot", default="latest", help="下载指定的已完成快照")
    op.add_argument("--verify", action="store_true", help="离线检查已有 ZIP")
    op.add_argument("--refresh", action="store_true", help="生成服务器快照并更新本机 ZIP")
    parser.add_argument("--file", type=Path, help="指定离线检查的 ZIP 文件")
    args = parser.parse_args()
    if args.verify:
        path = args.file or previous_copy()
        require(path and path.is_file(), "尚无可核对的备份")
        verify(path)
        print("核对通过", path)
        return
    require(os.name == "nt" and __debug__ and not args.file, "请从本机入口运行")
    print("已保存普通 ZIP", update(args.snapshot, args.refresh))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("操作未完成。", type(exc).__name__,
              str(exc) if type(exc) is ValueError and len(str(exc)) < 50 else "", flush=True)
        raise SystemExit(1) from None
