"""Text-level compression transforms.

Every transform is deterministic: the same input always yields the same
output. That matters for prompt caching -- if an earlier message is trimmed
identically on every request, the cached prefix stays valid.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass, fields

from . import originals

try:  # optional: exact counts when tiktoken is installed
    import tiktoken  # type: ignore

    _ENC = tiktoken.get_encoding("cl100k_base")
except Exception:  # pragma: no cover - depends on environment
    _ENC = None

LEVELS = ("safe", "balanced", "aggressive")
REPLY_STYLES = ("off", "terse")


def estimate_tokens(text: str) -> int:
    """Token count (exact with tiktoken, otherwise a ~3.6 chars/token estimate)."""
    if not text:
        return 0
    if _ENC is not None:
        return len(_ENC.encode(text, disallowed_special=()))
    return math.ceil(len(text) / 3.6)


@dataclass(frozen=True)
class Config:
    level: str = "safe"
    # lossless / near-lossless
    strip_ansi: bool = True
    normalize_whitespace: bool = True
    minify_json: bool = True
    collapse_repeats: bool = True
    dedupe_tool_results: bool = True
    diff_similar_tool_results: bool = False  # near-identical re-reads/re-runs -> unified diff
    json_tables: bool = False              # lists of objects -> column names once + one row per object
    alias_prefixes: bool = False           # repeated long path/URL prefixes -> §1/ + a legend (lossless)
    group_grep: bool = False               # grep -n results: each file name once (lossless)
    table_tabs: bool = False               # aligned table columns -> tabs (cell text unchanged)
    collapse_progress: bool = False        # progress updates: keep only the last one (original saved)
    collapse_passing_tests: bool = False   # 20+ passing-test lines -> a count (original saved)
    fold_templates: bool = False           # 8+ look-alike lines (only numbers/ids differ) -> first + last (original saved)
    keep_originals: bool = True            # save what lossy steps cut, so the agent can get it back
    reply_style: str = "off"               # "off" | "terse": short instruction appended to the system prompt
    # lossy
    remove_narration: bool = False         # drop short "Let me check..." texts next to tool calls
    narration_max_chars: int = 400
    shrink_images: bool = False            # downscale screenshots/photos (needs Pillow)
    max_image_px: int = 1024               # long edge after shrinking
    near_duplicates: bool = False          # collapse runs of lines differing only by numbers
    max_tool_tokens: "int | None" = None   # cap per tool output (head + tail + error lines kept)
    shrink_old_tool_results: bool = False  # cap tool outputs that are far back in history
    keep_recent_messages: int = 8
    old_tool_tokens: int = 800
    shrink_step: int = 10                  # move the "old" boundary in steps (cache friendly)
    # thresholds
    min_run: int = 3
    json_min_chars: int = 200
    dedupe_min_chars: int = 400
    diff_min_chars: int = 600

    @classmethod
    def from_level(cls, level: str = "balanced", **overrides) -> "Config":
        if level not in LEVELS:
            raise ValueError(f"level must be one of {LEVELS}, got {level!r}")
        opts: dict = {"level": level}
        if level == "balanced":
            opts.update(max_tool_tokens=6000, diff_similar_tool_results=True, json_tables=True, alias_prefixes=True,
                        group_grep=True, table_tabs=True, collapse_progress=True, collapse_passing_tests=True,
                        fold_templates=True)
        elif level == "aggressive":
            opts.update(near_duplicates=True, max_tool_tokens=3000, shrink_old_tool_results=True, json_tables=True,
                        alias_prefixes=True, group_grep=True, table_tabs=True, collapse_progress=True,
                        collapse_passing_tests=True, fold_templates=True,
                        diff_similar_tool_results=True, shrink_images=True, remove_narration=True)
        opts.update({k: v for k, v in overrides.items() if v is not None})
        return cls(**opts)

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: dict) -> "Config":
        """Build a config from (possibly partial / user supplied) settings, with type checks."""
        base = cls.from_level("balanced").to_dict()
        base["level"] = "custom"
        for f in fields(cls):
            if f.name not in data:
                continue
            value = data[f.name]
            default = base[f.name]
            if f.name == "level":
                base["level"] = str(value)
            elif f.name == "max_tool_tokens":
                base[f.name] = None if value in (None, "", False, 0) else max(int(value), 50)
            elif f.name == "max_image_px":
                base[f.name] = max(int(value), 64)
            elif f.name == "reply_style":
                base[f.name] = value if value in REPLY_STYLES else "off"
            elif isinstance(default, bool):
                base[f.name] = bool(value)
            elif isinstance(default, int):
                base[f.name] = max(int(value), 1)
        return cls(**base)


# --------------------------------------------------------------------------- #
# individual transforms
# --------------------------------------------------------------------------- #
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


def strip_ansi(text: str) -> str:
    """Remove terminal colour/cursor codes and resolve carriage-return redraws."""
    text = _ANSI_RE.sub("", text)
    if "\r" not in text:
        return text
    out = []
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if "\r" in line:  # progress bar redraws: only the final state is visible
            line = line.split("\r")[-1]
        out.append(line)
    return "\n".join(out)


def normalize_whitespace(text: str) -> str:
    """Strip trailing spaces and squeeze 3+ blank lines down to one blank line."""
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip("\n")


def minify_json(text: str, min_chars: int = 200) -> str:
    """Re-serialise pretty-printed JSON compactly (semantically lossless)."""
    s = text.strip()
    if len(s) < min_chars or s[0] not in "{[":
        return text
    try:
        obj = json.loads(s)
    except ValueError:
        return text
    compact = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    return compact if len(compact) < len(s) else text


TABLE_NOTE = ('[tokentrim: object lists as {"__columns__","__rows__"}, one row per object; '
              '"__same__": value in every row; "a.b": nested key]')
_MISSING = object()


def _flatten(d: dict, prefix: str = "") -> "dict | None":
    """{"a": {"b": 1}} -> {"a.b": 1}. None if a key already contains a dot (would be ambiguous)."""
    out = {}
    for k, v in d.items():
        if "." in k:
            return None
        key = prefix + k
        if isinstance(v, dict) and v:
            sub = _flatten(v, key + ".")
            if sub is None:
                return None
            out.update(sub)
        else:
            out[key] = v
    return out


def _tabulate(obj, min_rows: int):
    if isinstance(obj, dict):
        return {k: _tabulate(v, min_rows) for k, v in obj.items()}
    if not isinstance(obj, list):
        return obj
    if len(obj) >= min_rows and all(isinstance(x, dict) and x for x in obj):
        # flattened if every object has the same shape, else one column per top-level key.
        # _flatten returns None if a key itself contains a dot (it would be read as a nested key).
        for rows in ([_flatten(x) for x in obj], obj):
            if any(r is None or (r is x and any("." in k for k in r)) for r, x in zip(rows, obj)):
                continue
            cols = list(rows[0])
            if all(list(r) == cols for r in rows):
                # columns with one value in every row are written once ("__same__")
                first = {c: json.dumps(rows[0][c], sort_keys=True) for c in cols}
                same = [c for c in cols if all(json.dumps(r[c], sort_keys=True) == first[c] for r in rows)]
                if len(same) == len(cols):
                    same = []
                vary = [c for c in cols if c not in same]
                table = {"__columns__": vary}
                if same:
                    table["__same__"] = {c: _tabulate(rows[0][c], min_rows) for c in same}
                table["__rows__"] = [[_tabulate(r[c], min_rows) for c in vary] for r in rows]
                return table
    return [_tabulate(x, min_rows) for x in obj]


def json_tables(text: str, min_chars: int = 200, min_rows: int = 3) -> str:
    """Write lists of same-shaped objects as column names once + one row per object.

    Lossless: every value is kept, only the repeated key names go. A note at the top tells
    the model how to read it. Only used when it is clearly (10%+) smaller than compact JSON.
    """
    s = text.strip()
    if len(s) < min_chars or s[0] not in "{[":
        return text
    try:
        obj = json.loads(s)
    except ValueError:
        return text
    tab = _tabulate(obj, min_rows)
    if tab == obj:
        return text
    compact = json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
    out = TABLE_NOTE + "\n" + json.dumps(tab, separators=(",", ":"), ensure_ascii=False)
    return out if len(out) < 0.9 * min(len(compact), len(s)) else text


def _col_order(table: dict, col: str) -> int:
    """Original column position isn't stored for __same__ columns; tests compare dicts, so order is cosmetic."""
    cols = table["__columns__"] + list(table.get("__same__", {}))
    return cols.index(col)


def fold_json_rows(text: str, min_rows: int = 8, min_count: int = 3) -> str:
    """In a JSON table (see json_tables), rows that only differ in numbers/ids keep the first and last
    one with a count of the rest. Rows that differ otherwise (another status, role, flag) stay."""
    if not text.startswith(TABLE_NOTE + "\n"):
        return text
    try:
        data = json.loads(text[len(TABLE_NOTE) + 1:])
    except ValueError:
        return text
    changed = False

    def walk(o):
        nonlocal changed
        if isinstance(o, list):
            return [walk(x) for x in o]
        if not isinstance(o, dict):
            return o
        o = {k: walk(v) for k, v in o.items()}
        rows = o.get("__rows__")
        if "__columns__" in o and isinstance(rows, list) and len(rows) >= min_rows:
            keys = [line_template(json.dumps(r, ensure_ascii=False)) for r in rows]
            counts = Counter(keys)
            fold = {k for k, n in counts.items() if n >= min_count}
            if fold:
                last = {k: i for i, k in enumerate(keys) if k in fold}
                out, seen = [], set()
                for i, (row, k) in enumerate(zip(rows, keys)):
                    if k not in fold or i == last[k]:
                        out.append(row)
                    elif k not in seen:
                        seen.add(k)
                        out.append(row)
                        out.append(f"… {counts[k] - 2} similar rows omitted …")
                o["__rows__"] = out
                changed = True
        return o

    folded = walk(data)
    return TABLE_NOTE + "\n" + json.dumps(folded, separators=(",", ":"), ensure_ascii=False) if changed else text


def json_tables_restore(obj):
    """Inverse of json_tables (used by tests to prove nothing is lost)."""
    if isinstance(obj, list):
        return [json_tables_restore(x) for x in obj]
    if not isinstance(obj, dict):
        return obj
    if set(obj) in ({"__columns__", "__rows__"}, {"__columns__", "__same__", "__rows__"}):
        out = []
        same = obj.get("__same__", {})
        for row in obj["__rows__"]:
            item: dict = {}
            pairs = list(zip(obj["__columns__"], row)) + list(same.items())
            pairs.sort(key=lambda cv: _col_order(obj, cv[0]))
            for col, val in pairs:
                node = item
                *parents, last = col.split(".")
                for p in parents:
                    node = node.setdefault(p, {})
                node[last] = json_tables_restore(val)
            out.append(item)
        return out
    return {k: json_tables_restore(v) for k, v in obj.items()}


# --------------------------------------------------------------------------- #
# grep results, tables, progress lines, passing tests
# --------------------------------------------------------------------------- #
# path must look like a file path (a / or a .ext, no spaces), so "2026-12-01T10:00:00Z ..." is not grep output
_GREP_RE = re.compile(r"^(?P<path>[^\s:]*(?:/|\.[A-Za-z]\w{0,7})[^\s:]*):(?P<line>\d+)(?P<sep>[:-])(?P<rest>.*)$")


def group_grep(text: str, min_share: float = 0.7) -> str:
    """`path:12:match` lines of the same file in a row -> the path once, then `  12:match` lines.

    Lossless (grep_ungroup() rebuilds it). Only used when most lines look like grep -n output.
    """
    lines = text.split("\n")
    parsed = [_GREP_RE.match(l) for l in lines]
    nonempty = [l for l in lines if l.strip()]
    if len(nonempty) < 4 or sum(1 for m in parsed if m) < min_share * len(nonempty):
        return text
    out, i, grouped = [], 0, False
    while i < len(lines):
        m = parsed[i]
        j = i + 1
        while m and j < len(lines) and parsed[j] and parsed[j].group("path") == m.group("path"):
            j += 1
        if m and j - i >= 2:
            out.append(m.group("path") + ":")
            out.extend(f"  {p.group('line')}{p.group('sep')}{p.group('rest')}" for p in parsed[i:j])
            grouped = True
            i = j
        else:
            out.append(lines[i])
            i += 1
    return "\n".join(out) if grouped else text


def grep_ungroup(text: str) -> str:
    """Inverse of group_grep (used by tests)."""
    out, path = [], None
    for line in text.split("\n"):
        g = re.match(r"^  (\d+[:-].*)$", line)
        if path is not None and g:
            out.append(f"{path}:{g.group(1)}")
            continue
        path = line[:-1] if line.endswith(":") and not line.startswith(" ") and ":" not in line[:-1] else None
        if path is None:
            out.append(line)
    return "\n".join(out)


_COLS_RE = re.compile(r" {2,}")


def table_tabs(text: str, min_rows: int = 4) -> str:
    """Column-aligned tables (kubectl, docker ps, ls -l): the padding spaces become one tab.

    Only for a block where every row then has exactly as many columns as the header, so an
    empty cell can never shift values into the wrong column. Cell text is unchanged.
    """
    lines = text.split("\n")
    out, i, changed = [], 0, False
    while i < len(lines):
        head = lines[i]
        ncols = len(_COLS_RE.split(head.strip())) if _COLS_RE.search(head.strip()) else 0
        j = i + 1
        if ncols >= 3:
            while (j < len(lines) and lines[j].strip()
                   and len(_COLS_RE.split(lines[j].strip())) == ncols and "\t" not in lines[j]):
                j += 1
        if ncols >= 3 and j - i >= min_rows and "\t" not in head:
            out.extend("\t".join(_COLS_RE.split(l.strip())) for l in lines[i:j])
            changed = True
            i = j
        else:
            out.append(head)
            i += 1
    return "\n".join(out) if changed else text


_PROGRESS_KEY = re.compile(r"\b[0-9a-f]{7,}\b|\d+(?:[.,]\d+)?")
_PROGRESS_HINT = re.compile(r"%|\b(progress|resolved|reused|downloaded|downloading|uploading|uploaded|extracting|"
                            r"pulling|pushing|transferred|eta|[kmg]i?b/s|it/s|[kmg]i?b)\b", re.IGNORECASE)
_METRIC = re.compile(r"\b(loss|acc|accuracy|precision|recall|f1|score)\b", re.IGNORECASE)


def collapse_progress(text: str, min_run: int = 5) -> str:
    """Runs of progress updates (same line, only numbers/hashes change, e.g. '... 4%', '... 8%')
    keep only the last one. Lines with errors/warnings or training metrics are never touched."""
    lines = text.split("\n")
    out, i, changed = [], 0, False
    while i < len(lines):
        line = lines[i]
        if _PROGRESS_HINT.search(line) and not IMPORTANT_RE.search(line) and not _METRIC.search(line):
            key = _PROGRESS_KEY.sub("#", line)
            j = i + 1
            while j < len(lines) and _PROGRESS_KEY.sub("#", lines[j]) == key:
                j += 1
            if j - i >= min_run:
                out.append(f"[tokentrim: {j - i - 1} earlier progress updates omitted]")
                out.append(lines[j - 1])
                changed = True
                i = j
                continue
        out.append(line)
        i += 1
    return "\n".join(out) if changed else text


_PASS_RE = re.compile(
    r"(::\S+ PASSED\b"                       # pytest -v
    r"|\.\.\. ok$"                           # unittest -v, cargo test
    r"|^\s*(✓|✔|√)\s"                        # jest, vitest, mocha
    r"|^\s*--- PASS: |^=== (RUN|PAUSE|CONT)\s"  # go test -v
    r"|^\s*PASS\s+\S+\.(test|spec)\.\w+"     # jest file lines
    r"|^ok\s+\S+\s+[\d.]+s$)"                # go test package lines
)


def collapse_passing_tests(text: str, min_run: int = 20) -> str:
    """Runs of 20+ 'test passed' lines become one count. Failures, errors and the summary stay."""
    lines = text.split("\n")
    out, i, changed = [], 0, False
    while i < len(lines):
        j = i
        while j < len(lines) and _PASS_RE.search(lines[j]):
            j += 1
        if j - i >= min_run:
            out.append(f"[tokentrim: {j - i} passing tests omitted]")
            changed = True
            i = j
        else:
            out.append(lines[i])
            i += 1
    return "\n".join(out) if changed else text


_TEMPLATE_RE = re.compile(
    r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:[.,]\d+)?)?(?:Z|[+-]\d\d:?\d\d)?"   # timestamps
    r"|\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"          # UUIDs
    r"|\b[a-z_]*\d[a-z0-9_]*\b"                                                   # words with digits: ids, hashes
    r"|\d+(?:\.\d+)?", re.IGNORECASE)


def line_template(line: str) -> str:
    """The line with timestamps, ids, hashes and numbers replaced by '#'."""
    return _TEMPLATE_RE.sub("#", line)


ERROR_RE = re.compile(r"error|exception|traceback|fail|fatal|panic|denied|refused|segfault|"
                      r"timeout|exit code|✗|✘|❌", re.IGNORECASE)
_FRAME_RE = re.compile(r"^\s+(at |File \")")


def fold_templates(text: str, min_count: int = 8, min_lines: int = 20, min_saving: float = 0.1) -> str:
    """Fold look-alike lines: lines that only differ in numbers, ids, hashes or timestamps.

    For every such template that occurs min_count+ times, the first and the last line are kept (at the
    first one's position) with a count of the omitted ones. Lines whose words differ (an error, a
    'CrashLoopBackOff' pod, a 'refunded' row) have their own template and stay visible. Error and
    warning lines, code and diffs are never folded.
    """
    lines = text.split("\n")
    if len(lines) < min_lines or looks_like_code(text) or looks_like_file(text):
        return text
    keys = [line_template(l) for l in lines]
    counts = Counter(keys)
    fold = {k for k, n in counts.items()
            if n >= min_count and len(k.replace("#", "").strip()) >= 6 and not ERROR_RE.search(k)}
    if not fold:
        return text
    # Each block of consecutive foldable lines keeps the first line of every kind in it (so you still
    # see which kinds occur), one count, and its last line. Other lines (errors, odd ones) break the
    # block and stay in place, so the lines just before and after them stay visible too.
    out, i = [], 0
    while i < len(lines):
        if keys[i] not in fold:
            out.append(lines[i])
            i += 1
            continue
        j = i
        while j < len(lines) and keys[j] in fold:
            j += 1
        block, kinds, firsts = list(range(i, j)), set(), []
        for b in block:
            if keys[b] not in kinds:
                kinds.add(keys[b])
                firsts.append(b)
        frames = all(_FRAME_RE.match(lines[b]) for b in block)
        tail = [] if j - 1 in firsts else [j - 1]
        if frames:  # stack frames: keep the 2 nearest to where it was thrown
            if lines[i].lstrip().startswith("File \""):   # Python: most recent call last
                firsts, tail = [], block[-2:]
            else:                                         # Java, JS, C#: most recent call first
                firsts, tail = block[:2], []
        keep = firsts + tail
        if len(block) - len(keep) >= 2:
            out.extend(lines[b] for b in firsts)
            out.append(f"[… {len(block) - len(keep)} similar {'frames' if frames else 'lines'} omitted …]")
            out.extend(lines[b] for b in tail)
        else:
            out.extend(lines[b] for b in block)
        i = j
    result = "\n".join(out)
    return result if len(result) <= (1 - min_saving) * len(text) else text


ALIAS_MARK = "§"
ALIAS_NOTE = f"[tokentrim: {ALIAS_MARK}N = prefix listed below; write full paths in commands]"
_ALIAS_TOKEN_RE = re.compile(r"[\w.~@+%=-]*(?:[/\\:][\w.~@+%=-]*)+|\w+(?:\.\w+){2,}\.?")
_ALIAS_DELIMS = "/\\.:_-"
_ALIAS_USE_RE = re.compile(re.escape(ALIAS_MARK) + r"\d+[/\\.:_-]")


def _prefixes(tok: str, min_len: int) -> "list[str]":
    """Prefixes of tok that end in a delimiter and are at least min_len long (never tok itself)."""
    return [tok[:i + 1] for i in range(min_len - 1, len(tok) - 1) if tok[i] in _ALIAS_DELIMS]


def alias_prefixes(text: str, min_len: int = 12, max_aliases: int = 40, min_saving: float = 0.05) -> str:
    """Replace long prefixes that repeat (paths, URLs, test ids, package names) with short aliases.

    /Users/kari/shop/src/components/Button.tsx   ->   §1/Button.tsx
    with a legend at the top: §1/ = /Users/kari/shop/src/components/

    Lossless: the alias keeps the prefix's last character (/, ., :, _ or -), so §1/ and §12/ can't be
    mixed up, and the original is rebuilt exactly by alias_restore(). Not used when the text already
    contains the alias mark, looks like code or a diff (the agent must copy those exactly), or when
    it saves less than min_saving.
    """
    if ALIAS_MARK in text or len(text) < 400 or looks_like_code(text):
        return text
    tokens = Counter(m.group(0) for m in _ALIAS_TOKEN_RE.finditer(text) if len(m.group(0)) > min_len)
    if sum(tokens.values()) < 3:
        return text
    holders: "dict[str, list[str]]" = {}  # prefix -> distinct tokens that start with it
    for tok in tokens:
        for p in _prefixes(tok, min_len):
            holders.setdefault(p, []).append(tok)
    covered = dict.fromkeys(tokens, 0)  # chars already saved on each token by a chosen (shorter) prefix
    chosen: "list[str]" = []
    while len(chosen) < max_aliases and holders:
        alias_len = len(ALIAS_MARK) + len(str(len(chosen) + 1)) + 1

        def gain(p: str) -> int:  # extra characters saved by also using p, minus its legend line
            per = len(p) - alias_len
            return (sum(tokens[t] * max(per - covered[t], 0) for t in holders[p])
                    - (len(p) + alias_len + 4))
        best = max(holders, key=lambda p: (gain(p), len(p)))
        if gain(best) < 40 or sum(tokens[t] for t in holders[best]) < 3:
            break
        chosen.append(best)
        for t in holders.pop(best):
            covered[t] = max(covered[t], len(best) - alias_len)
    # drop aliases that ended up unused (every token they matched got a longer one)
    used = set()
    for t in tokens:
        match = max((p for p in chosen if t.startswith(p) and len(t) > len(p)), key=len, default=None)
        if match:
            used.add(match)
    chosen = [p for p in chosen if p in used]
    if not chosen:
        return text
    by_len = sorted(range(len(chosen)), key=lambda k: -len(chosen[k]))

    def repl(m: "re.Match") -> str:
        tok = m.group(0)
        for k in by_len:
            p = chosen[k]
            if tok.startswith(p) and len(tok) > len(p):
                return f"{ALIAS_MARK}{k + 1}{p[-1]}" + tok[len(p):]
        return tok
    body = _ALIAS_TOKEN_RE.sub(repl, text)
    legend = "\n".join(f"{ALIAS_MARK}{k + 1}{p[-1]} = {p}" for k, p in enumerate(chosen))
    out = f"{ALIAS_NOTE}\n{legend}\n\n{body}"
    return out if estimate_tokens(out) <= (1 - min_saving) * estimate_tokens(text) else text


def alias_restore(text: str) -> str:
    """Inverse of alias_prefixes (tests use it to prove nothing is lost)."""
    if not text.startswith(ALIAS_NOTE + "\n"):
        return text
    head, _, body = text[len(ALIAS_NOTE) + 1:].partition("\n\n")
    table = dict(line.split(" = ", 1) for line in head.split("\n"))
    return _ALIAS_USE_RE.sub(lambda m: table.get(m.group(0), m.group(0)), body)


_DIGITS = re.compile(r"\d+")


MAX_BLOCK = 8  # longest repeating block (in lines) that collapse_blocks looks for


def collapse_blocks(text: str, min_run: int = 3, near: bool = False) -> str:
    """Collapse a block of 2-8 lines that repeats back to back (recursive stack traces,
    retry loops in logs, ...).

    exact: the block is kept once, then a note says how often it repeated (no information lost).
    near:  blocks may differ only by numbers; the first and last block are kept.
    """
    lines = text.split("\n")
    n = len(lines)
    if n < 2 * min_run:
        return text
    keys = [_DIGITS.sub("#", l) for l in lines] if near else lines
    out = []
    i = 0
    while i < n:
        best = None  # (saved_lines, period, repeats)
        for p in range(2, MAX_BLOCK + 1):
            if i + p * min_run > n:
                break
            block = keys[i:i + p]
            if not any(l.strip() for l in block):
                continue
            k = 1
            while i + (k + 1) * p <= n and keys[i + k * p:i + (k + 1) * p] == block:
                k += 1
            if k >= min_run:
                saved = p * (k - (2 if near else 1))
                if best is None or saved > best[0]:
                    best = (saved, p, k)
        if best is None:
            out.append(lines[i])
            i += 1
            continue
        _, p, k = best
        out.extend(lines[i:i + p])
        if near:
            out.append(f"[... previous {p} lines repeated {k - 2} more times with different numbers ...]")
            out.extend(lines[i + (k - 1) * p:i + k * p])
        else:
            out.append(f"[previous {p} lines repeated {k - 1} more times]")
        i += k * p
    return "\n".join(out)


def collapse_repeats(text: str, min_run: int = 3, near: bool = False, exact: bool = True) -> str:
    """Collapse runs of identical lines and/or lines differing only by numbers,
    then repeating blocks of several lines."""
    text = _collapse_lines(text, min_run, near, exact)
    if exact:
        text = collapse_blocks(text, min_run)
    if near and not looks_like_code(text):  # never drop diff hunks or code the agent may edit
        text = collapse_blocks(text, min_run, near=True)
    return text


_DIFF_RE = re.compile(r"^(diff --git |@@ .* @@|\+\+\+ |--- a/)", re.MULTILINE)
_CODE_RE = re.compile(r"^\s*(\d+\s+)?(def |class |return\b|import |from \S+ import|function |const |let |var |"
                      r"public |private |fn |func |if\b|for\b|while\b|[{}]\s*$|@\w+)")


_NUMBERED_RE = re.compile(r"^\s*\d+(\t|→|: |\s{2})")


def looks_like_file(text: str) -> bool:
    """True for file contents shown with a line number on every line (cat -n, Claude Code's Read tool)."""
    lines = [l for l in text.split("\n")[:200] if l.strip()]
    return len(lines) >= 5 and sum(1 for l in lines if _NUMBERED_RE.match(l)) / len(lines) > 0.9


def looks_like_code(text: str) -> bool:
    """True for diffs and source code, where lines that differ only by numbers still matter."""
    if _DIFF_RE.search(text):
        return True
    lines = [l for l in text.split("\n") if l.strip()]
    if not lines:
        return False
    sample = lines[:400]
    return sum(1 for l in sample if _CODE_RE.match(l)) / len(sample) > 0.2


def _collapse_lines(text: str, min_run: int, near: bool, exact: bool) -> str:
    lines = text.split("\n")
    out = []
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        j = i + 1
        while j < n and lines[j] == line:
            j += 1
        run = j - i
        marker = f"[previous line repeated {run - 1} more times]"
        if exact and run >= min_run and line.strip() and len(line) * (run - 1) > len(marker):
            out.extend((line, marker))
            i = j
            continue
        if near and _DIGITS.search(line):
            key = _DIGITS.sub("#", line)
            j = i + 1
            while j < n and _DIGITS.sub("#", lines[j]) == key:
                j += 1
            run = j - i
            if run >= max(min_run, 5):
                out.extend(lines[i:i + 2])
                out.append(f"[... {run - 3} similar lines omitted ...]")
                out.append(lines[j - 1])
                i = j
                continue
        out.append(line)
        i += 1
    return "\n".join(out)


IMPORTANT_RE = re.compile(
    r"error|exception|traceback|fail|fatal|panic|warn|assert|denied|refused|"
    r"not found|undefined|cannot|segfault|timeout|exit code|✗|✘|❌",
    re.IGNORECASE,
)


def _cut_line(line: str, max_chars: int) -> str:
    if len(line) <= max_chars:
        return line
    head = int(max_chars * 0.6)
    tail = max_chars - head
    omitted = len(line) - head - tail
    return f"{line[:head]}[... {omitted} chars omitted by tokentrim ...]{line[-tail:] if tail else ''}"


def truncate_middle(text: str, max_tokens: int) -> str:
    """Keep the head and tail of a long output plus any error-looking lines in between."""
    total = estimate_tokens(text)
    if total <= max_tokens:
        return text
    chars_per_token = max(len(text) / max(total, 1), 1.0)

    # 1. a single giant line (minified JSON, base64, ...) is cut at char level
    max_line_chars = int(max_tokens * 0.3 * chars_per_token)
    lines = [_cut_line(l, max_line_chars) for l in text.split("\n")]
    text = "\n".join(lines)
    if estimate_tokens(text) <= max_tokens:
        return text

    # 2. error/warning lines first (up to 40%), then split the rest between head and tail.
    #    Room is reserved for the "lines omitted" notes so the result stays under the limit.
    budget = max(max_tokens - 45, max_tokens // 2)
    cost = [estimate_tokens(l) + 1 for l in lines]
    important, mid_b = [], 0
    for k, line in enumerate(lines):
        if IMPORTANT_RE.search(line):
            # the first error line may use up to 60% so it survives even tiny limits
            if mid_b + cost[k] > budget * (0.4 if important else 0.6):
                break
            important.append(k)
            mid_b += cost[k]
    head_b = (budget - mid_b) // 2
    tail_b = budget - mid_b - head_b

    head_end, used = 0, 0
    while head_end < len(lines) and used + cost[head_end] <= head_b:
        used += cost[head_end]
        head_end += 1
    tail_start, used = len(lines), 0
    while tail_start > head_end and used + cost[tail_start - 1] <= tail_b:
        used += cost[tail_start - 1]
        tail_start -= 1

    kept = [k for k in important if head_end <= k < tail_start]

    out = lines[:head_end]
    first_gap = True
    prev = head_end - 1

    def gap(count: int) -> None:
        nonlocal first_gap
        if count <= 0:
            return
        if first_gap:
            out.append(
                f"[... {count} lines omitted by tokentrim (output was ~{total} tokens). "
                "Re-run with grep/head/tail or a narrower command if you need them ...]"
            )
            first_gap = False
        else:
            out.append(f"[... {count} lines omitted ...]")

    for k in kept:
        gap(k - prev - 1)
        out.append(lines[k])
        prev = k
    gap(tail_start - prev - 1)
    out.extend(lines[tail_start:])
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# pipeline
# --------------------------------------------------------------------------- #
def trim_text(text: str, cfg: "Config | None" = None, max_tokens: "int | None" = None,
              lossy: bool = True) -> str:
    """Run the full pipeline on one piece of text (typically a tool output).

    If a lossy step removed something and saving originals is on (proxy / CLI), the text
    before the lossy steps is saved and a note tells the agent how to get it back.
    """
    if text.startswith(originals.HEADER):  # output of `tokentrim show`: the agent asked for it in full
        return text
    if not lossy:  # output of a file-reading tool: the agent copies from it to edit, so it stays exact
        return text
    cfg = cfg or Config.from_level("balanced")
    if cfg.strip_ansi:
        text = strip_ansi(text)
    if cfg.normalize_whitespace:
        text = normalize_whitespace(text)
    if cfg.json_tables:
        text = json_tables(text, cfg.json_min_chars)
    if cfg.minify_json:
        text = minify_json(text, cfg.json_min_chars)
    if cfg.collapse_repeats:
        text = collapse_repeats(text, cfg.min_run)
    if cfg.group_grep:
        text = group_grep(text)
    if cfg.table_tabs:
        text = table_tabs(text)
    lossless = text
    if cfg.collapse_progress:
        text = collapse_progress(text)
    if cfg.collapse_passing_tests:
        text = collapse_passing_tests(text)
    if cfg.fold_templates:
        text = fold_json_rows(text)
        text = fold_templates(text)
    if cfg.near_duplicates:
        text = collapse_repeats(text, cfg.min_run, near=True, exact=False)
    limit = max_tokens if max_tokens is not None else cfg.max_tool_tokens
    if limit:
        text = truncate_middle(text, limit)
    cut = text != lossless
    if cfg.alias_prefixes:  # last: shorten what the model actually sees; saved originals keep full paths
        text = alias_prefixes(text)
    if cut and cfg.keep_originals:
        oid = originals.save(lossless)
        if oid:
            text += "\n" + originals.note(oid, lossless.count("\n") + 1)
    return text
