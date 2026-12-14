"""Measure how much each setting saves on a given input (used by the UI)."""
from __future__ import annotations

import json

from .core import Config, estimate_tokens, trim_text
from .messages import count_request_tokens, describe_images, trim_request

# (config key, label, description, lossless?)
FEATURES = [
    ("strip_ansi", "Remove colour codes",
     "Strips ANSI colour/cursor codes and progress-bar redraws that terminals produce.", True),
    ("normalize_whitespace", "Clean up whitespace",
     "Removes trailing spaces and squeezes runs of blank lines. Indentation is kept.", True),
    ("minify_json", "Minify JSON",
     "Re-writes pretty-printed JSON without indentation. The data is identical.", True),
    ("json_tables", "JSON lists as tables",
     "Lists of objects with the same keys are written as column names once + one row per object. "
     "Every value is kept; only the repeated key names go.", True),
    ("alias_prefixes", "Shorten repeated paths",
     "Long path, URL and package prefixes that repeat get a short alias like §1/, listed once at the top. "
     "Every character can be rebuilt. Never used on code or diffs.", True),
    ("group_grep", "Group search results by file",
     "grep -n results write each file name once, with its matching lines under it. Nothing is lost.", True),
    ("table_tabs", "Compact table columns",
     "The spaces that line up table columns (kubectl, docker ps, ls -l) become one tab. Only when every row "
     "keeps the same number of columns, so no value moves to another column.", True),
    ("collapse_repeats", "Collapse repeated lines",
     "Identical lines (or blocks of up to 8 lines) in a row are kept once + “repeated N times”.", True),
    ("dedupe_tool_results", "Remove duplicate tool outputs",
     "If the agent gets the exact same output twice, the later copy is replaced by a reference "
     "(full conversations only).", True),
    ("diff_similar_tool_results", "Send only changes for re-reads",
     "If an output is almost the same as an earlier one (file re-read after a small edit, tests re-run), "
     "only the changed lines are sent as a diff (full conversations only).", True),
    ("remove_narration", "Remove AI progress messages",
     "Short texts the AI writes while working (\u201cLet me run the tests\u2026\u201d) are removed from the history "
     "when the same message also calls a tool. Final answers are always kept.", False),
    ("collapse_progress", "Keep only the last progress update",
     "Download/install/build progress lines that only change a number keep only the last one. Errors, "
     "warnings and training metrics are never touched. The full output is saved for `tokentrim show`.", False),
    ("collapse_passing_tests", "Count passing tests",
     "Runs of 20+ “test passed” lines become one count. Every failure, error and the summary stay. "
     "The full output is saved for `tokentrim show`.", False),
    ("fold_templates", "Fold look-alike lines",
     "Lines that only differ in numbers, ids or timestamps (log lines, grep matches, stack frames, table rows) "
     "keep the first and last one plus a count, when there are 8 or more. Lines with different words, errors "
     "and warnings always stay. The full output is saved for `tokentrim show`.", False),
    ("near_duplicates", "Collapse similar lines",
     "Runs of 5+ lines that differ only by numbers keep first 2 + last line. Lossy: can hide data rows.", False),
    ("max_tool_tokens", "Cap very long outputs",
     "Outputs above the limit keep their start, end and every error/warning line.", False),
    ("shrink_old_tool_results", "Shrink old history",
     "Tool outputs far back in the conversation are cut down to a small size "
     "(full conversations only).", False),
    ("shrink_images", "Shrink screenshots & images",
     "Large images are scaled down so their long edge is at most the set size. Image cost depends on "
     "pixels, so this saves up to ~50% per screenshot (full conversations only).", False),
]

_ALL_OFF = {key: (None if key == "max_tool_tokens" else False) for key, *_ in FEATURES}
_ALL_OFF["shrink_images"] = False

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
        output = json.dumps(describe_images(result.body), indent=2, ensure_ascii=False)
        extra = {"tool_results_trimmed": result.tool_results_trimmed,
                 "duplicates_removed": result.duplicates_removed,
                 "diffs_applied": result.diffs_applied, "images_shrunk": result.images_shrunk,
                 "narration_removed": result.narration_removed,
                 "input_preview": json.dumps(describe_images(body), indent=2, ensure_ascii=False),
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
