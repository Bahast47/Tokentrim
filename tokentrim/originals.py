"""Keep the full original of every tool output TokenTrim cuts, so the agent can get it back.

When a lossy step (capping a long output, collapsing similar lines, shrinking old history)
removes lines, the text the model would otherwise have seen is saved under an ID made from
its content, and one line is added to the trimmed output:

    [tokentrim: full output saved (812 lines). Get it back with: tokentrim show 3f9a1c0d2b7e
     (add --lines 120-200 or --grep PATTERN for a part)]

The agent runs that command with its normal shell tool, so this works with any agent and
any LLM. Output of `tokentrim show` starts with HEADER and is never trimmed again.

Saving is off until enable() is called (the proxy and the CLI do that), so previews in the
settings UI never write files. The ID depends only on the content: the same output always
gets the same note, which keeps prompt caching working.
"""
from __future__ import annotations

import hashlib
import os
import re
import time

HEADER = "[tokentrim original "
_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_dir: "str | None" = None


def enable(directory: str) -> None:
    global _dir
    os.makedirs(directory, exist_ok=True)
    _dir = directory


def disable() -> None:
    global _dir
    _dir = None


def enabled() -> bool:
    return _dir is not None


def make_id(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:12]


def save(text: str) -> "str | None":
    """Store text and return its ID, or None when saving is off or fails."""
    if _dir is None:
        return None
    oid = make_id(text)
    path = os.path.join(_dir, oid + ".txt")
    if not os.path.exists(path):
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8", errors="replace") as f:
                f.write(text)
            os.replace(tmp, path)
        except OSError:
            return None
    return oid


def load(oid: str, directory: "str | None" = None) -> "str | None":
    d = directory or _dir
    if not d or not _ID_RE.match(oid):
        return None
    try:
        with open(os.path.join(d, oid + ".txt"), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def note(oid: str, lines: int) -> str:
    return (f"[tokentrim: full output saved ({lines:,} lines). Get it back with: tokentrim show {oid} "
            f"(add --lines 120-200 or --grep PATTERN for a part)]")


def prune(directory: str, max_age_days: float = 14) -> int:
    """Delete originals older than max_age_days. Returns how many were removed."""
    removed, cutoff = 0, time.time() - max_age_days * 86400
    try:
        names = os.listdir(directory)
    except OSError:
        return 0
    for name in names:
        path = os.path.join(directory, name)
        try:
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
                removed += 1
        except OSError:
            pass
    return removed


def render(oid: str, text: str, lines: "str | None" = None, grep: "str | None" = None, context: int = 0) -> str:
    """What `tokentrim show` prints: a header line, then the text (numbered when filtered)."""
    all_lines = text.split("\n")
    head = f"{HEADER}{oid}: {len(all_lines):,} lines]"
    if not lines and not grep:
        return head + "\n" + text
    pick = range(len(all_lines))
    if lines:
        a, _, b = lines.partition("-")
        start = max(int(a or 1), 1)
        end = min(int(b) if b else start, len(all_lines))
        pick = range(start - 1, end)
    keep = set(pick)
    if grep:
        rx = re.compile(grep, re.IGNORECASE)
        hits = [i for i in pick if rx.search(all_lines[i])]
        keep = {j for i in hits for j in range(max(i - context, 0), min(i + context + 1, len(all_lines)))}
    out, prev = [head], None
    for i in sorted(keep):
        if prev is not None and i != prev + 1:
            out.append("--")
        out.append(f"{i + 1}: {all_lines[i]}")
        prev = i
    if len(out) == 1:
        out.append("(no matching lines)")
    return "\n".join(out)
