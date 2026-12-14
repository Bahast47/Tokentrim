"""Saved settings (shared by the UI and the proxy) and proxy statistics."""
from __future__ import annotations

import json
import os
import threading
from dataclasses import replace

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

    def __init__(self, fallback: Config, **overrides):
        self.overrides = overrides  # e.g. reply_style from the command line, applied on top of saved settings
        self.fallback = replace(fallback, **overrides) if overrides else fallback
        self._mtime = None
        self._cfg = self.fallback
        self._lock = threading.Lock()

    def get(self) -> Config:
        try:
            mtime = os.path.getmtime(CONFIG_FILE)
        except OSError:
            return self.fallback
        with self._lock:
            if mtime != self._mtime:
                saved = load_saved()
                self._cfg = replace(saved, **self.overrides) if saved and self.overrides else (saved or self.fallback)
                self._mtime = mtime
            return self._cfg


def read_stats(last: int = 20) -> dict:
    """Totals from the proxy log: estimated trimming savings + real usage reported by the API."""
    n = before = after = cache_hits = with_usage = 0
    usage = {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0}
    models: "dict[str, int]" = {}
    recent = []
    try:
        with open(STATS_FILE, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    b, a = int(r["before"]), int(r["after"])
                except (ValueError, KeyError, TypeError):
                    continue
                n += 1
                before += b
                after += a
                if r.get("local_cache_hit"):
                    cache_hits += 1
                u = r.get("usage")
                if isinstance(u, dict):
                    with_usage += 1
                    for k in usage:
                        usage[k] += int(u.get(k, 0) or 0)
                if r.get("model"):
                    models[r["model"]] = models.get(r["model"], 0) + 1
                recent.append(r)
                if len(recent) > last:
                    recent.pop(0)
    except OSError:
        pass
    total_in = usage["input"] + usage["cache_read"] + usage["cache_write"]
    return {"requests": n, "before": before, "after": after, "saved": before - after,
            "percent": 100.0 * (before - after) / before if before else 0.0,
            "usage": usage, "requests_with_usage": with_usage, "local_cache_hits": cache_hits,
            "cache_hit_rate": 100.0 * usage["cache_read"] / total_in if total_in else 0.0,
            "models": models, "recent": recent}
