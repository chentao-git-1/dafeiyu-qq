"""Shared SQLite connection defaults for concurrent WAL reads and writes."""
from pathlib import Path
import sqlite3
from urllib.parse import unquote, urlsplit


# Databases that must stay on rollback journals instead of WAL:
# - self_life.db / self_journal.db: cross-DB ATTACH super-journal atomic commit in life/agenda.py.
# - interaction.db / works.db / kitchen.db / outgoing.db: opened read-only by tinglan-room-bridge
#   under BindReadOnlyPaths where SQLite cannot create -shm/-wal files for read-only WAL access.
ROLLBACK_ONLY_DBS = frozenset({
    "self_life.db",
    "self_journal.db",
    "interaction.db",
    "works.db",
    "kitchen.db",
    "outgoing.db",
})


def _db_basename(target: str) -> str:
    if target.startswith("file:"):
        raw = unquote(urlsplit(target).path)
    else:
        raw = target
    return Path(raw).name.lower()


def configure(db, *, timeout=5.0, read_only=False, secure_delete=False, wal=True):
    """Apply busy_timeout and WAL defaults without altering callers' transaction semantics."""
    ms = max(0, int(round(float(timeout) * 1000)))
    try:
        db.execute(f"PRAGMA busy_timeout={ms}")
    except sqlite3.Error:
        pass
    if read_only:
        try:
            db.execute("PRAGMA query_only=ON")
        except sqlite3.Error:
            pass
        return db
    if wal:
        try:
            # Read-only header check avoids acquiring a write lock on already-WAL databases.
            row = db.execute("PRAGMA journal_mode").fetchone()
            if not row or str(row[0]).lower() != "wal":
                db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            pass
    if secure_delete:
        try:
            db.execute("PRAGMA secure_delete=ON")
        except sqlite3.Error:
            pass
    return db


def connect(path, *, timeout=5.0, uri=False, read_only=False, row_factory=None, secure_delete=False, wal=None, **kwargs):
    """Open a SQLite connection configured with explicit busy_timeout and WAL mode (for rw)."""
    target = str(path)
    if read_only and not uri:
        target = Path(path).resolve().as_uri() + "?mode=ro"
        uri = True
    is_ro = read_only or (uri and "mode=ro" in target)
    use_wal = (_db_basename(target) not in ROLLBACK_ONLY_DBS) if wal is None else bool(wal)
    db = sqlite3.connect(target, uri=uri, timeout=timeout, **kwargs)
    if row_factory is not None:
        db.row_factory = row_factory
    return configure(db, timeout=timeout, read_only=is_ro, secure_delete=secure_delete and not is_ro, wal=use_wal)
