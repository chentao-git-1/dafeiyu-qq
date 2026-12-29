"""Check the Git index before committing a public Tinglan snapshot. Never print values."""
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
LOCAL_FILES = {
    "agents.md",
    "services/tinglan-room/cover.png",
    "src/dafeiyu/media/drawing/tinglan-reference.jpg",
}
PRIVATE_DIRS = {".tinglan-draw", "data", "plugin_data", "logs", "backups",
                "dafeiyu-private-reviews"}
PRIVATE_NAME = re.compile(
    r"^(?:\.env(?:\..+)?|credentials\.json|local-identities\.json|听澜评测-.*\.csv)$"
    r"|\.(?:local|log|db(?:-.*)?|sqlite.*|zip|tar(?:\.\w+)?|pem|key|p12|pfx|jks|keystore)$"
)


def private_path(path):
    path = path.casefold()
    file = PurePosixPath(path)
    return (path in LOCAL_FILES or path.startswith("docs/协作/")
            or bool(PRIVATE_DIRS.intersection(file.parts[:-1]))
            or (file.name != ".env.example" and bool(PRIVATE_NAME.search(file.name))))


def git(*args, **kwargs):
    return subprocess.check_output(["git", *args], cwd=ROOT, **kwargs)


def main():
    if Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() != ROOT:
        raise SystemExit("Run from the Tinglan repository")
    paths = git("ls-files", "--cached", "-z").decode().split("\0")
    blocked = [p for p in paths if p and private_path(p)]
    for path in blocked:
        print("Private path in index:", path, file=sys.stderr)
    reader = "services/tinglan-room/reader.py"
    if reader in paths and not re.search(
        rb'''(?m)^OWNER_PIN\s*=\s*["']__BOUND_SESSION_SHA256__["']\s*$''',
        git("show", ":" + reader),
    ):
        blocked.append(reader)
        print("Room binding must be a template", file=sys.stderr)
    local = ROOT / "services/tinglan-domain.local"
    if local.exists():
        domain = local.read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", domain):
            raise SystemExit("Invalid local service domain")
        # Use stdin so the private host never appears on the command line.
        result = subprocess.run(
            ["git", "grep", "--cached", "-i", "-F", "-q", "-f", "-", "--"],
            input=domain.encode() + b"\n", cwd=ROOT,
        )
        if result.returncode != 1:
            raise SystemExit("Private host in index or Git search failed")
    if blocked:
        return 1
    print("Public snapshot index checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
