"""Saved settings (shared by the UI and the proxy) and proxy statistics."""
from __future__ import annotations

import json
import os
import threading
from dataclasses import replace

from . import security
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
    security.private_dir(HOME)
    security.write_private(CONFIG_FILE, json.dumps(cfg.to_dict(), indent=2))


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


# Price of a cached input token relative to a normal one (Anthropic: reads 10%, writes 125%).
CACHE_PRICE = {"anthropic count_tokens": (0.1, 1.25)}


def price_weight(method: str, usage: "dict | None") -> float:
    """What one input token of this request cost, relative to the full input price.

    Trimmed text would have been billed like the rest of the request: a new tool output is written
    to the cache once (125%), and read from it (10%) in every later request of the session. Weighting
    each request's saved tokens by its own billing mix adds that up over the session. Without usage
    data, or for providers without a known cache price, a token counts as full price."""
    rates = CACHE_PRICE.get(method)
    if not rates or not isinstance(usage, dict):
        return 1.0
    i, r, w = (max(int(usage.get(k, 0) or 0), 0) for k in ("input", "cache_read", "cache_write"))
    total = i + r + w
    return (i + rates[0] * r + rates[1] * w) / total if total else 1.0


def read_stats(last: int = 20) -> dict:
    """Totals from the proxy log: estimated trimming savings + real usage reported by the API."""
    n = before = after = cache_hits = with_usage = 0
    ex = {"requests": 0, "before": 0, "after": 0, "methods": {}, "saved_full_price": 0.0}
    usage = {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0}
    models: "dict[str, int]" = {}
    recent = []
    try:
        with open(STATS_FILE, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                    if r.get("kind") == "exact":  # exact counts measured after the response (--exact-count)
                        eb, ea = int(r["before"]), int(r["after"])
                        ex["requests"] += 1
                        ex["before"] += eb
                        ex["after"] += ea
                        ex["saved_full_price"] += (eb - ea) * price_weight(r.get("method", ""), r.get("usage"))
                        ex["methods"][r.get("method", "?")] = ex["methods"].get(r.get("method", "?"), 0) + 1
                        continue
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
            "models": models, "recent": recent,
            "exact": dict(ex, saved=ex["before"] - ex["after"], saved_full_price=round(ex["saved_full_price"]),
                          percent=100.0 * (ex["before"] - ex["after"]) / ex["before"] if ex["before"] else 0.0)}
