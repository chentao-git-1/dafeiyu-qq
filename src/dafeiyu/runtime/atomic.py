"""Crash-safe atomic file persistence with mode 0600 staging files."""
import json
import os
from pathlib import Path
import tempfile


def write_text_atomic(path, text):
    """Write UTF-8 text to a mode-0600 temp file in the same directory, fsync, and replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(filename, target)
    finally:
        Path(filename).unlink(missing_ok=True)


def write_json_atomic(path, payload, *, indent=2, allow_nan=True):
    """Serialize JSON and write it atomically via write_text_atomic."""
    text = json.dumps(payload, ensure_ascii=False, indent=indent, allow_nan=allow_nan)
    write_text_atomic(path, text)
