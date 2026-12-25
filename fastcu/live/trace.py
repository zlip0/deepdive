"""The session's log: one JSONL file per session, on this Mac only.

A log holds what was said and what was done. It never leaves the Mac; the folder ignores itself for git, and logs older than
KEEP_DAYS are deleted when a new session starts.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime

DEFAULT_DIR = "live_traces"
KEEP_DAYS = 7
SELF_IGNORE = "# private: what was said and done; never commit, never upload\n*\n"


class Trace:
    def __init__(self, folder: str | None = DEFAULT_DIR, now: datetime | None = None):
        self.t0, self.lock = time.monotonic(), threading.Lock()
        self.path = None
        if folder:
            os.makedirs(folder, exist_ok=True)
            gi = os.path.join(folder, ".gitignore")
            if not os.path.exists(gi):
                with open(gi, "w") as f:
                    f.write(SELF_IGNORE)
            prune(folder, KEEP_DAYS)
            self.path = os.path.join(folder, f"session-{(now or datetime.now()):%Y%m%d-%H%M%S}.jsonl")

    def log(self, event: str, **data) -> dict:
        rec = {"t": round(time.monotonic() - self.t0, 4), "event": event, **data}
        if self.path:
            with self.lock, open(self.path, "a") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        return rec


def prune(folder: str, days: float, now: float | None = None) -> int:
    """Delete this folder's session traces (session-*.jsonl) last written more than `days` ago. Returns how many."""
    cut = (time.time() if now is None else now) - days * 86400
    n = 0
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    for name in names:
        if not (name.startswith("session-") and name.endswith(".jsonl")):
            continue
        path = os.path.join(folder, name)
        try:
            if os.path.getmtime(path) < cut:
                os.remove(path)
                n += 1
        except OSError:
            pass
    return n
