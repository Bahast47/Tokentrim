"""Measure how much each setting saves on a given input (used by the UI)."""
from __future__ import annotations

import json

from .core import Config, estimate_tokens, trim_text
from .messages import count_request_tokens, trim_request

# (config key, label, description, lossless?)
FEATURES = [
    ("strip_ansi", "Remove colour codes",
     "Strips ANSI colour/cursor codes and progress-bar redraws that terminals produce.", True),
    ("normalize_whitespace", "Clean up whitespace",
     "Removes trailing spaces and squeezes runs of blank lines. Indentation is kept.", True),
    ("minify_json", "Minify JSON",
     "Re-writes pretty-printed JSON without indentation. The data is identical.", True),
    ("collapse_repeats", "Collapse repeated lines",
     "Identical lines in a row become one line + “repeated N times”.", True),
    ("dedupe_tool_results", "Remove duplicate tool outputs",
     "If the agent gets the exact same output twice, the later copy is replaced by a reference "
     "(full conversations only).", True),
    ("near_duplicates", "Collapse similar lines",
     "Runs of 5+ lines that differ only by numbers keep first 2 + last line. Lossy: can hide data rows.", False),
    ("max_tool_tokens", "Cap very long outputs",
     "Outputs above the limit keep their start, end and every error/warning line.", False),
    ("shrink_old_tool_results", "Shrink old history",
     "Tool outputs far back in the conversation are cut down to a small size "
     "(full conversations only).", False),
]

_ALL_OFF = {key: (None if key == "max_tool_tokens" else False) for key, *_ in FEATURES}

_E = "\x1b"
_PRETTY = json.dumps({"user": {"id": 42, "name": "Kari Nordmann", "email": "kari@example.com",
                               "roles": ["admin", "editor"], "settings": {"theme": "dark", "language": "nb"}},
                      "status": "active"}, indent=4)
_TEST_LINES = [f"tests/test_cart.py::test_case_{i:02d} PASSED" for i in range(40)]
_TEST_LINES[22] = "tests/test_cart.py::test_discount FAILED - AssertionError: 90 != 100"

# Help texts for the "?" buttons. "example" is run through the real engine with only
# that setting enabled; "before"/"after" are written by hand for conversation-level settings.
HELP = {
    "strip_ansi": {
        "details": "Terminals colour their output with invisible control codes like ESC[32m (green) and "
                   "ESC[0m (reset). The model can't see colours, but it still pays for every code. Progress "
                   "bars redraw the same line many times with carriage returns, and only the last state matters.",
        "tip": "Lossless. The model sees exactly the text a human would see. Recommended always on.",
        "example": f"{_E}[32m✓{_E}[0m 41 tests passed\n{_E}[31m✗{_E}[0m {_E}[1m1 test failed{_E}[0m\n"
                   "Downloading 10%\rDownloading 55%\rDownloading 100%",
    },
    "normalize_whitespace": {
        "details": "Removes spaces at the end of lines and squeezes three or more empty lines down to one. "
                   "Indentation at the start of lines is never touched, so code stays valid.",
        "tip": "Lossless for meaning. The only rare edge case is Markdown that uses two trailing spaces for a line break.",
        "example": "def add(a, b):      \n    return a + b      \n\n\n\n\n\nprint(add(1, 2))      ",
    },
    "minify_json": {
        "details": "APIs and tools often return JSON with indentation and line breaks for humans. Those "
                   "spaces cost tokens. This rewrites the JSON compactly. The data is identical, "
                   "and the model reads compact JSON just as well.",
        "tip": "Lossless. Only applies when the whole output is valid JSON (200+ characters).",
        "example": _PRETTY,
    },
    "collapse_repeats": {
        "details": "When the same line appears three or more times in a row (retries, waiting loops, "
                   "spinners), it is kept once with a note saying how many times it was repeated.",
        "tip": "Lossless: the count is kept, so no information disappears.",
        "example": "Starting server...\n" + "Waiting for database connection...\n" * 8 + "Connected. Listening on :3000",
    },
    "dedupe_tool_results": {
        "details": "Agents often run the same command or read the same file twice. If a tool output is exactly "
                   "identical to an earlier one in the same conversation, the later copy is replaced by a short "
                   "reference. The first copy is kept, so earlier messages never change and prompt caching keeps working.",
        "tip": "Lossless: the full output is still in the conversation once. Only used for full conversations.",
        "saving": "Saves ~1,400 tokens on step 7 and on every later step, because the agent re-sends the conversation each time.",
        "before": "[step 3] read src/orders.ts → (120 lines of code, ~1,400 tokens)\n...\n"
                  "[step 7] read src/orders.ts → (the same 120 lines again, ~1,400 tokens)",
        "after": "[step 3] read src/orders.ts → (120 lines of code, ~1,400 tokens)\n...\n"
                 "[step 7] read src/orders.ts → [tokentrim: output identical to earlier tool result "
                 "toolu_3; omitted to save tokens]",
    },
    "near_duplicates": {
        "details": "Collapses runs of 5+ lines that are identical except for their numbers, such as progress "
                   "counters or download logs. It keeps the first two lines and the last one and says how "
                   "many were skipped.",
        "tip": "Lossy: in data like CSV rows or numbered tables, real values would be hidden. "
               "Good for logs, risky for data files.",
        "example": "\n".join(f"Progress: resolved {i * 25}, downloaded {i * 3}" for i in range(1, 11)) + "\nDone in 12.4s",
    },
    "max_tool_tokens": {
        "details": "If a single tool output is bigger than the limit, only the start, the end and every "
                   "line that looks like an error or warning are kept. A note tells the model how much was "
                   "cut and that it can re-run a narrower command (grep, head, tail) if it needs more.",
        "tip": "Lossy, but only for huge outputs. Errors are always kept. The example uses a tiny "
               "limit of 120 tokens to show the effect. Real limits are thousands of tokens.",
        "example": "\n".join(_TEST_LINES),
        "demo_max_tokens": 120,
    },
    "shrink_old_tool_results": {
        "details": "Tool outputs from far back in the conversation are rarely needed in full. Outputs "
                   "older than the last N messages are cut down to a small size (start, end and errors). "
                   "Recent outputs stay complete. The cut-off point moves in steps of 10 messages, so "
                   "prompt caching is only reset occasionally.",
        "tip": "Lossy: the model can no longer see the full early outputs. It saves the most in long sessions. "
               "Only used for full conversations.",
        "saving": "Saves ~10,400 tokens on every request after message 58 (8,200 + 2,200 in this example).",
        "before": "message 4:  npm test output (~9,000 tokens)\nmessage 12: build log (~3,000 tokens)\n"
                  "...\nmessage 58: latest npm test output (~9,000 tokens)",
        "after": "message 4:  npm test output (~800 tokens: start, errors, end)\n"
                 "message 12: build log (~800 tokens)\n...\nmessage 58: latest npm test output (~9,000 tokens, untouched)",
    },
}


def feature_help() -> dict:
    """Explanations + before/after examples for every setting."""
    out = {}
    for key, *_ in FEATURES:
        h = dict(HELP[key])
        example = h.pop("example", None)
        demo_max = h.pop("demo_max_tokens", None)
        if example is not None:
            only = Config(**{**Config().to_dict(), **_ALL_OFF, key: demo_max if key == "max_tool_tokens" else True})
            h["before"] = example
            h["after"] = trim_text(example, only)
            h["tokens_before"] = estimate_tokens(example)
            h["tokens_after"] = estimate_tokens(h["after"])
        out[key] = h
    return out


def parse_request(text: str):
    """Return an API request dict if the text is a conversation JSON, else None."""
    s = text.lstrip()
    if not s or s[0] not in "{[":
        return None
    try:
        data = json.loads(s)
    except ValueError:
        return None
    if isinstance(data, list) and data and all(isinstance(m, dict) and "role" in m for m in data):
        return {"messages": data}
    if isinstance(data, dict) and (isinstance(data.get("messages"), list) or isinstance(data.get("input"), list)):
        return data
    return None


def analyze(text: str, cfg: Config) -> dict:
    body = parse_request(text)
    if body is not None:
        mode = "conversation"
        before = count_request_tokens(body)

        def run(c: Config):
            res = trim_request(body, c)
            return res.tokens_after, res
    else:
        mode = "text"
        before = estimate_tokens(text)

        def run(c: Config):
            out = trim_text(text, c)
            return estimate_tokens(out), out

    # Turn features on one at a time (in pipeline order) to attribute the savings.
    current = cfg.to_dict()
    current.update(_ALL_OFF)
    prev, result = run(Config(**current))  # baseline: everything off
    steps = []
    for key, label, desc, lossless in FEATURES:
        value = getattr(cfg, key)
        enabled = value not in (None, False)
        saved = 0
        if enabled:
            current[key] = value
            after, result = run(Config(**current))
            saved = prev - after
            prev = after
        steps.append({"key": key, "label": label, "enabled": enabled, "saved": saved, "lossless": lossless})

    if mode == "conversation":
        output = json.dumps(result.body, indent=2, ensure_ascii=False)
        extra = {"tool_results_trimmed": result.tool_results_trimmed,
                 "duplicates_removed": result.duplicates_removed,
                 "messages": len(body.get("messages") or body.get("input") or [])}
    else:
        output = result
        extra = {"lines_before": text.count("\n") + 1, "lines_after": output.count("\n") + 1}

    return {
        "mode": mode,
        "tokens_before": before,
        "tokens_after": prev,
        "saved": before - prev,
        "percent": round(100.0 * (before - prev) / before, 1) if before else 0.0,
        "steps": steps,
        "output": output,
        **extra,
    }
