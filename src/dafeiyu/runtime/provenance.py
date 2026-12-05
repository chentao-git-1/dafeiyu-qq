"""Version of the core actually loaded by the running bot."""
from functools import lru_cache
from pathlib import Path
import re

from dafeiyu import __version__


@lru_cache(maxsize=1)
def build():
    try:
        revision = (Path(__file__).resolve().parents[1] / "source-revision").read_text().strip()
    except OSError:
        revision = ""
    if not re.fullmatch(r"[0-9a-f]{40}(?:-dirty)?", revision):
        revision = "unknown"
    return f"core={__version__} revision={revision}"
