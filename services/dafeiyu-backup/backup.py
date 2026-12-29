#!/usr/bin/env python3
"""在线备份听澜的数据库、配置、鱼世界状态、日记和作品。"""
from __future__ import annotations

import datetime as dt
import fcntl
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from contextlib import closing
from pathlib import Path
from typing import BinaryIO

DATA = Path("/root/workspace/napcat/astrbot/data")
OUT = Path("/root/backups/dafeiyu")
KEEP = 7
MANUAL_KEEP = 7
PROGRAM_MARKER = Path(".recovery/program-v1.json")
CODE_EXTENSIONS = {".py", ".yaml", ".yml", ".toml", ".md", ".txt", ".json",
                   ".css", ".js", ".html", ".svg", ".woff2", ".ttf", ".jpg", ".png", ".webp"}
DRAW = Path("plugin_data/astrbot_plugin_dafeiyu_draw")
PHOTO_MAP = Path(".recovery/private-photos-v1.json")
PHOTO_NAME = re.compile(r"drawing-(?:[0-9a-f-]{32,80}|[0-9a-f]{24}-hm-[0-9a-f]{20}-[0-9a-f]{20}-[0-9a-f]{32}|(?:qq|preview)-[0-9a-f]{64})\.(?:png|webp|jpg)")
OBJECT_NAME = re.compile(r"[a-f0-9]{64}\.blob")
RESERVE = 1536 * 1024**2
SKIP_DIRS = {"meme_manager", "temp", "imports", "attachments", "logs", "backups"}
ARCHIVE_NAME = re.compile(r"dafeiyu-\d{8}-\d{6}\.tar\.gz")
# Keep an explicit list. Private restaurant credentials and login files are
# stored beside plugin data and should not be swept up by a recursive JSON glob.
PLUGIN_FILES = (
    "*/state.json",
    "astrbot_plugin_group_chat_plus/attention_data.json",
    "astrbot_plugin_group_chat_plus/proactive_chat_states.json",
    "astrbot_plugin_group_chat_plus/chat_history/**/*.json",
    "astrbot_plugin_fishworld/heartbeat/**/*.md",
    "dafeiyu_life/world_day.json",
    "dafeiyu_life/world_days/*.json",
    "dafeiyu_life/diaries/*.json",
    "dafeiyu_life/works/*.json",
    "dafeiyu_life/works/*.jpg",
    "dafeiyu_life/works/*.png",
    "dafeiyu_life/works/*.webp",
    "dafeiyu_bailian_tts/relations.json",
)


def log(msg: str) -> None:
    print(time_stamp(), msg, flush=True)


def time_stamp() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def collect_db_files() -> list[Path]:
    files = [DATA / "data_v4.db"]
    plugin_root = DATA / "plugin_data"
    if not plugin_root.is_dir():
        raise FileNotFoundError(plugin_root)
    for path in sorted(plugin_root.rglob("*.db")):
        rel = path.relative_to(plugin_root)
        if not SKIP_DIRS.intersection(rel.parts[:-1]):
            files.append(path)
    files.extend(sorted((plugin_root / "meme_manager").glob("*.db")))
    return files


def backup_db(src: Path, dst: Path) -> None:
    uri = src.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as source:
        with closing(sqlite3.connect(dst)) as target:
            source.backup(target, pages=256)
            if target.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError(f"数据库副本校验失败 {src.name}")


def collect_files() -> list[Path]:
    files = [DATA / "cmd_config.json"]
    for name in ("mcp_server.json", "world-context.json"):
        path = DATA / name
        if path.exists():
            files.append(path)
    files.extend(sorted((DATA / "config").glob("*.json")))
    for pattern in PLUGIN_FILES:
        files.extend(sorted((DATA / "plugin_data").glob(pattern)))
    return files


def checksum(stream: BinaryIO) -> bytes:
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.digest()


def verify_archive(path: Path, expected: dict[str, bytes]) -> None:
    remaining = expected.copy()
    with gzip.open(path, "rb") as stream:
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            for member in archive:
                if member.isdir():
                    continue
                if not member.isfile() or member.name not in remaining:
                    raise ValueError("备份中出现异常条目")
                with archive.extractfile(member) as contents:
                    if checksum(contents) != remaining.pop(member.name):
                        raise ValueError("归档文件校验不一致")
        # Read through the gzip trailer so a truncated archive cannot be published.
        while stream.read(1024 * 1024):
            pass
    if remaining:
        raise ValueError("备份缺少文件")


def sync_directory(directory: Path):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def photo_pool() -> Path:
    pool = OUT / "photo-objects"
    if pool.resolve() != pool:
        raise ValueError("照片备份目录不能是链接")
    pool.mkdir(mode=0o700, exist_ok=True)
    if pool.stat().st_mode & 0o077:
        raise ValueError("照片备份目录权限过宽")
    return pool


def copy_checked(src: Path, dst: Path, sha: str):
    if src.resolve() != src or not src.is_file() or dst.exists() or dst.is_symlink():
        raise ValueError("照片源文件或目标不符合要求")
    with src.open("rb") as inp, dst.open("xb") as out:
        shutil.copyfileobj(inp, out, length=256 * 1024)
        out.flush()
        os.fsync(out.fileno())
    with dst.open("rb") as saved:
        if checksum(saved).hex() != sha:
            raise ValueError("照片副本校验失败")


def stage_photos(staging: Path, workspace: Path):
    """Copy the file actually linked to each confirmed private work in this snapshot."""
    db = staging / DRAW / "works.db"
    binding_path = staging / "plugin_data/astrbot_plugin_fishworld/state.json"
    pool = photo_pool()
    mapping = {"version": 1, "files": {}, "missing": 0, "added": 0, "recovered": {}}
    if db.is_file():
        binding = (json.loads(binding_path.read_bytes()).get("binding") or {}) if binding_path.is_file() else {}
        actor, origin = str(binding.get("sender_id") or ""), binding.get("umo") or ""
        if not actor.isdigit() or not origin.endswith("FriendMessage:" + actor):
            raise ValueError("无法确认私聊图库归属")
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as con:
            has_recovery = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recovered_photos'").fetchone()
            if has_recovery:
                entries = con.execute("""SELECT id,artifact,sha,media_kind,original_sha,recovered
                                         FROM work_gallery WHERE actor=? AND origin=?""",(actor,origin)).fetchall()
                expected = con.execute("SELECT count(*) FROM recovered_photos WHERE actor=? AND origin=?",
                                       (actor,origin)).fetchone()[0]
                if sum(row[5] for row in entries) != expected:
                    raise ValueError("找回的照片与作品记录关联不完整")
            else:
                entries = con.execute("SELECT id,artifact,sha,'original',sha,0 FROM works WHERE actor=? AND origin=?",
                                      (actor, origin)).fetchall()
        for work, name, sha, kind, original_sha, recovered in entries:
            if not (isinstance(name,str) and PHOTO_NAME.fullmatch(name)
                    and isinstance(sha,str) and re.fullmatch("[0-9a-f]{64}",sha)):
                if recovered:raise ValueError("找回的照片记录无效")
                mapping["missing"] += 1
                continue
            if recovered:
                mapping["recovered"][name] = {"work":work, "kind":kind, "original_sha":original_sha}
            obj = pool / (sha+".blob")
            if obj.is_symlink():
                raise ValueError("照片备份对象不能是链接")
            if not obj.exists():
                candidates = [DATA / DRAW / folder / name for folder in ("delivered","images")]
                src = next((f for f in candidates if f.resolve()==f and f.is_file()),None)
                if src is None:
                    if recovered:raise ValueError("已关联的照片文件不可用")
                    mapping["missing"] += 1
                    continue
                if shutil.disk_usage(pool).free - src.stat().st_size < RESERVE:
                    raise OSError("照片备份可用空间不足，旧快照保持原样")
                temp = workspace / (sha+".part")
                copy_checked(src,temp,sha)
                os.replace(temp,obj)
                mapping["added"] += 1
            else:
                with obj.open("rb") as inp:
                    if checksum(inp).hex()!=sha:
                        raise ValueError("已有照片副本校验失败")
            if mapping["files"].setdefault(name,sha)!=sha:
                raise ValueError("照片文件名与校验值冲突")
    sync_directory(pool)
    target = staging / PHOTO_MAP
    target.parent.mkdir(mode=0o700)
    target.write_bytes(json.dumps(mapping,sort_keys=True,separators=(",",":")).encode())
    return mapping


def photo_index(archive: Path) -> dict[str,str]:
    if archive.parent not in (OUT, OUT/"manual") or archive.resolve()!=archive or not ARCHIVE_NAME.fullmatch(archive.name):
        raise ValueError("不是已发布的本机备份")
    key = (Path(archive.name[:-7]) / PHOTO_MAP).as_posix()
    with tarfile.open(archive,"r:gz") as tar:
        member = tar.getmember(key) if key in tar.getnames() else None
        if member is None:
            return {}  # Earlier database-only snapshots.
        if not member.isfile() or member.size>64*1024*1024:
            raise ValueError("照片清单无效")
        with tar.extractfile(member) as f:
            index = json.load(f)
    if index.get("version")!=1 or not isinstance(index.get("files"),dict):
        raise ValueError("照片清单格式不符")
    for name,sha in index["files"].items():
        if not PHOTO_NAME.fullmatch(name) or not re.fullmatch("[0-9a-f]{64}",sha):
            raise ValueError("照片清单条目不符合要求")
    for name,meta in index.get("recovered",{}).items():
        if (name not in index["files"] or meta["kind"] not in ("original","qq","preview")
                or not re.fullmatch("[0-9a-f]{64}",meta["original_sha"])
                or (meta["kind"]=="original")!=(meta["original_sha"]==index["files"][name])):
            raise ValueError("找回照片的版本清单无效")
    return index["files"]


def restore_photos(archive: Path, empty: Path) -> int:
    """Offline extraction only, never target the live gallery."""
    files=photo_index(archive)
    if not empty.is_absolute() or empty.resolve()!=empty or empty.is_relative_to(DATA) or empty.exists():
        raise ValueError("请指定全新、独立的绝对路径")
    if not files:
        raise ValueError("该快照没有可恢复的私聊照片清单")
    empty.mkdir(mode=0o700)
    pool=photo_pool()
    for name,sha in files.items():
        copy_checked(pool/(sha+".blob"),empty/name,sha)
    sync_directory(empty)
    return len(files)


def retire_objects(archives: list[Path]):
    # Fail closed on an unreadable index. Only our hash-named regular
    # objects can be removed, never the live originals or unrelated files.
    referenced = {sha+".blob" for a in archives for sha in photo_index(a).values()}
    if not referenced:
        return
    pool = photo_pool()
    for obj in pool.iterdir():
        if (OBJECT_NAME.fullmatch(obj.name) and obj.name not in referenced
                and not obj.is_symlink() and obj.is_file()):
            obj.unlink()


def software_files():
    # Snapshot the installed program, including live-only edits. Never sweep
    # personal account files from the web portal or platform credentials.
    dirs = ((DATA/"plugins", "plugins"), (DATA/"site-packages/dafeiyu","site-packages/dafeiyu"),
            (Path("/opt/tinglan-room"),"services/tinglan-room"),
            (Path("/opt/tinglan-remote"),"services/tinglan-remote"),
            (Path("/opt/dafeiyu-backup"),"services/dafeiyu-backup"),
            (DATA/"plugin_data/meme_manager/packs/tinglan-fishworld-chibi","stickers"))
    for folder, prefix in dirs:
        if not folder.exists():
            continue
        if folder.resolve()!=folder or not folder.is_dir():
            raise ValueError("程序目录异常")
        for f in sorted(folder.rglob("*")):
            rel=f.relative_to(folder)
            if any(x.startswith(".") or x in ("__pycache__","node_modules","logs","cache","temp","backups")
                   for x in rel.parts):
                continue
            if not f.is_file() or f.suffix.lower() not in CODE_EXTENSIONS:
                continue
            if f.suffix.lower()==".json" and prefix.startswith("services/"):
                continue
            if prefix.startswith("services/") and f.suffix.lower() not in (".css",".html",".js",".py",".png",".svg",".woff2",".ttf"):
                continue
            if f.resolve()!=f:
                raise ValueError("程序文件不能是链接")
            yield f,Path(prefix)/rel
    for name in ("dafeiyu-backup.timer","dafeiyu-backup.service","tinglan-room-web.service",
                 "tinglan-room-bridge.socket","tinglan-room-bridge@.service"):
        f=Path("/etc/systemd/system")/name
        if f.is_file() and f.resolve()==f:
            yield f,Path("units")/name


def stage_software(staging, channel):
    records={}
    folder=staging/".recovery"/"program"
    for original,relative in software_files():
        target=folder/relative
        target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        shutil.copyfile(original,target)
        with target.open("rb") as src:
            records[relative.as_posix()]=checksum(src).hex()
    image = ""
    if DATA==Path("/root/workspace/napcat/astrbot/data"):
        required = ("plugins/dafeiyu_runtime/main.py","plugins/dafeiyu_dialogue/main.py",
                    "site-packages/dafeiyu/dialogue/catalog.py","services/tinglan-room/reader.py",
                    "services/tinglan-remote/web.py","services/dafeiyu-backup/backup.py")
        if not all(k in records for k in required):
            raise ValueError("关键程序快照不完整")
        try:
            image=subprocess.check_output(["docker","inspect","--format","{{.Image}}","dafeiyu-astrbot"],
                                          stderr=subprocess.DEVNULL,text=True,timeout=8).strip()
        except (OSError,subprocess.SubprocessError):
            image="unavailable"
    marker=staging/PROGRAM_MARKER
    marker.parent.mkdir(parents=True,exist_ok=True)
    marker.write_text(json.dumps(dict(version=1,channel=channel,image=image,files=records),
                                 sort_keys=True,separators=(",",":")),encoding="utf-8")
    return len(records)


def archives(folder):
    return sorted((p for p in folder.glob("dafeiyu-*.tar.gz") if ARCHIVE_NAME.fullmatch(p.name)
                   and p.is_file() and p.resolve()==p),key=lambda p:p.name,reverse=True)


def rotation_plan(daily, manual):
    # One slot per successful local date. A manual snapshot must never evict a day.
    keep,extras=[],[]
    days=set()
    for item in sorted(daily,key=lambda p:p.name,reverse=True):
        date=item.name[8:16]
        if date not in days and len(days)<KEEP:
            keep.append(item)
            days.add(date)
        else:
            extras.append(item)
    keep_manual=sorted(manual,key=lambda p:p.name,reverse=True)[:MANUAL_KEEP]
    return keep+keep_manual,extras+[v for v in manual if v not in keep_manual]


def rotate_archives():
    manual=OUT/"manual"
    if manual.resolve()!=manual:raise ValueError("临时备份目录异常")
    manual.mkdir(mode=0o700,exist_ok=True)
    daily=archives(OUT)
    # Preserve same-day pre-upgrade / --keep-existing copies as manual copies.
    grouped={}
    for f in daily:
        grouped.setdefault(f.name[8:16],[]).append(f)
    for siblings in grouped.values():
        if len(siblings)<2:continue
        preferred=next((p for p in siblings if p.name[17:21]=="2100"),siblings[0])
        for old in siblings:
            if old==preferred:continue
            dst=manual/old.name
            if dst.exists() or dst.is_symlink():raise FileExistsError("临时快照重名")
            old.rename(dst)
    keep,expired=rotation_plan(archives(OUT),archives(manual))
    for p in keep:photo_index(p)
    for old in expired:
        old.unlink()
        log(f"按独立保留策略清理旧备份 {old.name}")
    retire_objects(keep)
    sync_directory(manual)
    sync_directory(OUT)


def snapshot(*, rotate=True, manual=False) -> int:
    os.umask(0o077)
    prefix = "dafeiyu-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    OUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination=OUT/"manual" if manual else OUT
    if destination.resolve()!=destination:raise ValueError("备份目录异常")
    destination.mkdir(mode=0o700,exist_ok=True)
    archive = destination / f"{prefix}.tar.gz"
    if archive.exists() or archive.is_symlink():raise FileExistsError("同秒备份已存在")
    expected = {}
    with tempfile.TemporaryDirectory(prefix=".snapshot-", dir=OUT) as workspace:
        staging = Path(workspace) / prefix
        for src in collect_db_files() + collect_files():
            if not src.is_file() or src.resolve() != src:
                raise ValueError(f"数据源缺失或为链接 {src.name}")
            dst = staging / src.relative_to(DATA)
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.suffix == ".db":
                backup_db(src, dst)
            else:
                shutil.copyfile(src, dst)
                if dst.suffix == ".json":
                    json.loads(dst.read_text(encoding="utf-8-sig"))
            with dst.open("rb") as f:
                expected[dst.relative_to(workspace).as_posix()] = checksum(f)

        photos = stage_photos(staging, Path(workspace))
        count=stage_software(staging,"manual" if manual or not rotate else "daily")
        for p in (staging/".recovery").rglob("*"):
            if not p.is_file():continue
            with p.open("rb") as f:
                expected[p.relative_to(workspace).as_posix()]=checksum(f)
        log(f"已保存 {count} 个当前部署的程序文件和版本清单")
        partial = Path(workspace) / "snapshot.part"
        with tarfile.open(partial, "w:gz") as tar:
            tar.add(staging, arcname=prefix)
        verify_archive(partial, expected)
        with partial.open("rb") as f:
            os.fsync(f.fileno())
        os.replace(partial, archive)
        sync_directory(destination)
        log(f"私聊照片 {len(photos['files'])} 张，含找回的 {len(photos['recovered'])} 张，新增独立副本 {photos['added']} 份，无可用图片 {photos['missing']} 条")

    size_mb = archive.stat().st_size / 1048576
    log(f"备份完成并校验通过 {archive}（{len(expected)} 个文件，{size_mb:.1f} MiB）")

    if not rotate:
        return 0
    rotate_archives()
    return 0


def main() -> int:
    os.umask(0o077)
    OUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (OUT/".snapshot.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if len(sys.argv)==4 and sys.argv[1]=="--restore-photos":
            count=restore_photos(Path(sys.argv[2]), Path(sys.argv[3]))
            log(f"已复核并取出 {count} 张照片")
            return 0
        if sys.argv[1:] not in ([],["--keep-existing"],["--manual"]):
            raise ValueError("仅支持 --manual、--keep-existing 或 --restore-photos 归档路径 新目录")
        return snapshot(rotate=not sys.argv[1:],manual=bool(sys.argv[1:]))


if __name__ == "__main__":
    sys.exit(main())
