"""Offline comparison: TokenTrim vs other open-source context compressors on the same tool outputs.

Same 12 cases, token counter and "must keep" lines as compare_tools.py (caveman, rtk). Each tool gets the
text as one tool output and runs with its documented CLI / library call:

  sqz       `sqz compress --no-cache --cmd <command>` (per-command formatters)
  squeez    `squeez filter <command>`
  ctxprune  `ctxprune compress --command <command>` (its lossless `safe` pipeline)
  tare      `tare compress` on one tool block (kind: test_output / stack_trace / diff / file_read / tool_output)
  llmtrim   `llmtrim compress --provider anthropic` on a request whose last message is the tool result
  headroom  `compress()` with protect_recent=0 (default 4: the newest 4 messages are never compressed,
            so in an agent loop the newest tool output would pass unchanged)

Every third-party tool runs with HOME set to a throwaway folder: some of them install hooks into agent
configs under ~ on first run (squeez did, for Claude Code, OpenCode, Codex and Copilot).

    python3 benchmarks/compare_rivals.py --bin DIR [--headroom-python PY]
        DIR: a folder with the tools' executables (e.g. node_modules/.bin, a venv's bin/)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import compare_tools as ct  # noqa: E402
from tokentrim import originals  # noqa: E402

# command that would have produced each case (tools pick their formatter from it)
COMMAND = {
    "build log (ANSI, progress)": "npm run build",
    "npm install (progress lines)": "npm install",
    "pytest, 3000 tests, 1 fail": "pytest",
    "API JSON (pretty-printed)": "curl https://api.example.com/users",
    "docker build log": "docker build .",
    "stack trace (recursion)": "python app.py",
    "kubectl get pods": "kubectl get pods",
    "CSV export (400 rows)": "cat export.csv",
    "grep -rn across a project": "grep -rn TODO .",
    "Java stack trace": "java -jar app.jar",
    "git diff (12 hunks)": "git diff",
    "source file (dense code)": "cat src/engine.py",
}
TARE_KIND = {"pytest, 3000 tests, 1 fail": ("test_output", None), "stack trace (recursion)": ("stack_trace", None),
             "Java stack trace": ("stack_trace", None), "git diff (12 hunks)": ("diff", None),
             "source file (dense code)": ("file_read", None), "API JSON (pretty-printed)": ("tool_output", "json"),
             "CSV export (400 rows)": ("tool_output", "csv"), "kubectl get pods": ("tool_output", "table")}
# how each tool tells the model where to get cut text back
RECOVER = {"sqz": r"§ref:|sqz expand", "squeez": r"squeez_retrieve", "tare": r"tare_expand",
           "llmtrim": r"llmtrim (expand|recall)|retrieve", "headroom": r"headroom_retrieve|ccr",
           "ctxprune": r"ctxprune (expand|show)"}

HEADROOM_SNIPPET = r"""
import json, sys
from headroom import compress
from headroom.compress import CompressConfig
text = sys.stdin.read()
msgs = [{"role": "user", "content": "Run the command and tell me what is wrong."},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function",
         "function": {"name": "bash", "arguments": json.dumps({"command": sys.argv[1]})}}]},
        {"role": "tool", "tool_call_id": "c1", "content": text}]
r = compress(msgs, model="gpt-4o", config=CompressConfig(protect_recent=0))
sys.stdout.write(r.messages[2]["content"])
"""


def _run(argv, text, home, timeout=300):
    env = {**os.environ, "HOME": home, "NO_COLOR": "1", "DO_NOT_TRACK": "1"}
    t = time.perf_counter()
    p = subprocess.run(argv, input=text.encode(), capture_output=True, env=env, timeout=timeout)
    took = time.perf_counter() - t
    return (p.stdout.decode(errors="replace") if p.returncode == 0 and p.stdout else None), took, \
        p.stderr.decode(errors="replace")[-300:]


def run_tool(tool, case, text, bins, headroom_py, home):
    cmd = COMMAND[case]
    exe = lambda n: os.path.join(bins, n)  # noqa: E731
    if tool == "sqz":
        return _run([exe("sqz"), "compress", "--no-cache", "--cmd", cmd.split()[0]], text, home)
    if tool == "squeez":
        return _run([exe("squeez"), "filter", cmd], text, home)
    if tool == "ctxprune":
        return _run([exe("ctxprune"), "compress", "--command", cmd], text, home)
    if tool == "tare":
        kind, cls = TARE_KIND.get(case, ("tool_output", "log"))
        block = {"role": "tool", "kind": kind, "text": text, **({"class": cls} if cls else {})}
        return _run([exe("tare"), "compress"], json.dumps([block]), home)
    if tool == "llmtrim":
        req = {"model": "claude-sonnet-5-5", "max_tokens": 1000, "messages": [
            {"role": "user", "content": "Run the command and tell me what is wrong."},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash",
                                               "input": {"command": cmd}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": text}]}]}
        out, took, err = _run([exe("llmtrim"), "compress", "--provider", "anthropic"], json.dumps(req), home)
        if out is None:
            return None, took, err
        c = json.loads(out)["messages"][2]["content"][0]["content"]
        return (c if isinstance(c, str) else "".join(b.get("text", "") for b in c)), took, err
    if tool == "headroom":
        return _run([headroom_py, "-c", HEADROOM_SNIPPET, cmd], text, home, timeout=600)
    raise ValueError(tool)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True, help="folder with sqz, squeez, tare, llmtrim, ctxprune executables")
    ap.add_argument("--headroom-python", help="a Python (3.11+) with headroom-ai installed")
    ap.add_argument("--out", default=os.path.join(HERE, "results", "rivals-offline"))
    args = ap.parse_args()

    originals.enable(tempfile.mkdtemp(prefix="tokentrim-bench-"))
    home = tempfile.mkdtemp(prefix="rivals-home-")  # throwaway HOME: tools cannot touch real agent configs
    tools = ["tokentrim balanced"] + [t for t in ("sqz", "squeez", "ctxprune", "tare", "llmtrim")
                                      if os.path.exists(os.path.join(args.bin, t))]
    if args.headroom_python:
        tools.append("headroom")
    rows, totals = [], {t: {"after": 0, "lost": 0, "recoverable": 0, "errors": 0, "ms": 0.0} for t in tools}
    raw_total = 0
    for case, (build, must, _kind) in ct.CASES.items():
        text = build()
        before = ct.count(text)
        raw_total += before
        row = {"case": case, "before": before, "results": {}}
        for tool in tools:
            if tool.startswith("tokentrim"):
                out, took = ct.run_tokentrim(text, "balanced")
                err, recoverable = "", None
            else:
                out, took, err = run_tool(tool, case, text, args.bin, args.headroom_python, home)
                recoverable = None
            if out is None:
                row["results"][tool] = {"error": err.strip()[-160:]}
                totals[tool]["errors"] += 1
                totals[tool]["after"] += before  # an error leaves the output unchanged
                continue
            lost = ct.kept(out, must)
            if lost:
                recoverable = (ct.tokentrim_recoverable(out, text, must) if tool.startswith("tokentrim")
                               else bool(re.search(RECOVER.get(tool, "$^"), out)))
            after = ct.count(out)
            row["results"][tool] = {"after": after, "saved_pct": round(100 * (before - after) / before, 1),
                                    "lost": lost, "recoverable": recoverable, "ms": round(took * 1000, 1)}
            t = totals[tool]
            t["after"] += after
            t["ms"] += took * 1000
            if lost:
                t["recoverable" if recoverable else "lost"] += len(lost)
        rows.append(row)
        print(f"  {case:30} " + "  ".join(
            f"{tl.split()[0]}={'ERR' if 'error' in r else str(r['saved_pct']) + '%' + ('!' if r['lost'] else '')}"
            for tl, r in row["results"].items()), flush=True)

    lines = [f"Tokenizer: {ct.TOKENIZER}. Cells: tokens after (% saved). ⚠ = an important line is gone for good; "
             "↩ = hidden but the tool tells the model how to get it back; ERR = the tool failed (counted as unchanged).",
             "", "| Case | Tokens before | " + " | ".join(tools) + " |", "|" + "---|" * (len(tools) + 2)]
    for r in rows:
        cells = []
        for tool in tools:
            res = r["results"][tool]
            if "error" in res:
                cells.append("ERR")
                continue
            flag = ""
            if res["lost"]:
                flag = (" ↩ " if res["recoverable"] else " ⚠ lost: ") + ", ".join(f"`{x}`" for x in res["lost"])
            cells.append(f"{res['after']:,} ({res['saved_pct']:.0f}%){flag}")
        lines.append(f"| {r['case']} | {r['before']:,} | " + " | ".join(cells) + " |")
    tot = [f"**{t['after']:,} ({100 * (raw_total - t['after']) / raw_total:.0f}%)**, {t['lost']} lost, "
           f"{t['recoverable']} recoverable" + (f", {t['errors']} errors" if t["errors"] else "")
           for t in totals.values()]
    lines.append(f"| **Total** | **{raw_total:,}** | " + " | ".join(tot) + " |")
    lines += ["", "| Tool | Avg time per case |", "|---|---|"] + [
        f"| {tool} | {t['ms'] / len(rows):,.0f} ms |" for tool, t in totals.items()]
    lines += ["", "Notes:", "",
              "- headroom and tare never compress the newest messages by default (headroom `protect_recent=4`, "
              "tare `recency_keep`), so in an agent loop the newest tool output reaches the model unchanged. "
              "headroom is run with protect_recent=0 here. tare's lossless pass saved ~0 even on old blocks; its "
              "larger savings come from dropping old blocks that do not match the current task (`--task`, "
              "`--budget`), which a single tool output does not exercise.",
              "- headroom needs ONNX Runtime 1.24+ for content detection; there is no build for Intel Macs, so on "
              "such a Mac it runs its pure-Python fallback. Re-run on Windows/Linux/Apple Silicon for its full result.",
              "- llmtrim keeps no copy of what it cuts; it tells the model to re-run the tool. squeez keeps a copy "
              "(`squeez_retrieve`) only in its agent-hook mode, not in `squeez filter`. Both count as lost here.",
              "- squeez installed hooks into Claude Code, OpenCode, Codex and Copilot configs the first time its CLI "
              "ran; this benchmark therefore runs every third-party tool with a throwaway HOME."]
    report = "\n".join(lines)
    print("\n" + report)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out + ".md", "w") as f:
        f.write("# Offline: TokenTrim vs other context compressors\n\nGenerated by `benchmarks/compare_rivals.py`.\n\n"
                + report + "\n")
    with open(args.out + ".json", "w") as f:
        json.dump({"tokenizer": ct.TOKENIZER, "rows": rows, "totals": totals}, f, indent=2)
    shutil.rmtree(home, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
