"""Saved settings (shared by the UI and the proxy) and proxy statistics."""
from __future__ import annotations

import json
import os
import threading

from .core import Config

HOME = os.path.expanduser(os.environ.get("TOKENTRIM_HOME", "~/.tokentrim"))
CONFIG_FILE = os.path.join(HOME, "config.json")
STATS_FILE = os.path.join(HOME, "stats.jsonl")


def load_saved() -> "Config | None":
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            return Config.from_dict(json.load(f))
    except (OSError, ValueError, TypeError):
        return None


def save(cfg: Config) -> None:
    os.makedirs(HOME, exist_ok=True)
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg.to_dict(), f, indent=2)
    os.replace(tmp, CONFIG_FILE)


class LiveConfig:
    """Returns the saved config, reloading it when the file changes (used by the proxy)."""

    def __init__(self, fallback: Config):
        self.fallback = fallback
        self._mtime = None
        self._cfg = fallback
        self._lock = threading.Lock()

    def get(self) -> Config:
        try:
            mtime = os.path.getmtime(CONFIG_FILE)
        except OSError:
            return self.fallback
        with self._lock:
            if mtime != self._mtime:
                self._cfg = load_saved() or self.fallback
                self._mtime = mtime
            return self._cfg


def read_stats(last: int = 20) -> dict:
    n = before = after = 0
    recent = []
    try:
        with open(STATS_FILE, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    n += 1
                    before += int(r["before"])
                    after += int(r["after"])
                except (ValueError, KeyError, TypeError):
                    continue
                recent.append(r)
                if len(recent) > last:
                    recent.pop(0)
    except OSError:
        pass
    return {"requests": n, "before": before, "after": after, "saved": before - after,
            "percent": 100.0 * (before - after) / before if before else 0.0, "recent": recent}
