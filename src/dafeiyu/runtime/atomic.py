"""Crash-safe atomic file persistence with mode 0600 staging files."""
import json
import os
from pathlib import Path
import tempfile


def write_json_atomic(path, payload, *, indent=2, allow_nan=True):
    """Write JSON to a mode-0600 temp file in the same directory, fsync, and replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=indent, allow_nan=allow_nan)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(filename, target)
    finally:
        Path(filename).unlink(missing_ok=True)
