"""Bound pending private turns during bursts. No message text or IDs go to disk."""
import json
import os
import tempfile
from collections import Counter, OrderedDict, deque
from pathlib import Path


class PendingTurns:
    """Keep normal follow-ups and debounce, then bound concurrent work on sustained bursts."""

    def __init__(self):
        self.recent = OrderedDict()
        self.pending = Counter()

    def busy(self, key, now):
        recent = self.recent.get(key)
        # A queue may outlive the 60 s window. Never add a sixth pending turn.
        return self.pending[key] >= 5 or (self.pending[key] >= 2 and bool(recent)
                and len(recent) == 5 and now - recent[0] < 60)

    def observe(self, key, now):
        # Sustained pressure includes discarded arrivals, even during slow replies.
        self.recent.setdefault(key, deque(maxlen=5)).append(now)
        self.recent.move_to_end(key)
        while len(self.recent) > 512:
            self.recent.popitem(last=False)

    def claim(self, key, now):
        if self.busy(key, now):
            return False
        self.observe(key, now)
        self.pending[key] += 1
        return True

    def finish(self, key):
        if self.pending[key] <= 1:
            self.pending.pop(key, None)
        else:
            self.pending[key] -= 1


class TurnWindow:
    """Count admissions as they happen, before delayed receipts can mask a surge."""

    def __init__(self):
        self.rows = deque(maxlen=10000)
        self.last_signal = None

    def add(self, now):
        self.rows.append(now)
        while self.rows and self.rows[0] <= now - 300:
            self.rows.popleft()
        if len(self.rows) < 20 or (self.last_signal is not None and now - self.last_signal < 30):
            return 0
        self.last_signal = now
        return len(self.rows)


def write_signal(directory, at, count, *, suppressed=False):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, mode="w", delete=False) as f:
        json.dump({"at": at, "count": count}, f)
    try:
        os.replace(f.name, directory / ("suppressed.json" if suppressed else "traffic.json"))
    finally:
        Path(f.name).unlink(missing_ok=True)
