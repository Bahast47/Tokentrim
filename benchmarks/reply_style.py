"""Reply-style benchmark: how short are the answers, and are they still right?

Ten typical developer questions, each with the facts a correct answer must mention. Claude Code
answers them headless (`claude -p`, no tools) in four setups:

  direct     no style instruction
  concise    "Answer concisely." appended (the obvious baseline)
  tokentrim  through the TokenTrim proxy with --reply-style terse
  caveman    plain Claude Code with the user's settings, where caveman is installed

    python3 benchmarks/reply_style.py --workdir /tmp/rs --model claude-sonnet-5-5
    python3 benchmarks/reply_style.py --summary
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RUNS = os.path.join(HERE, "results", "reply-style-runs.jsonl")
REPORT = os.path.join(HERE, "results", "reply-style.md")
PORT = 8772
SETUPS = ["direct", "concise", "tokentrim", "caveman"]
ISOLATED = ["--setting-sources", "project,local", "--strict-mcp-config",
            "--settings", json.dumps({"disableAllHooks": True}), "--disable-slash-commands"]
NO_TOOLS = ["--disallowedTools", "Bash Read Edit Write Glob Grep WebSearch WebFetch Task NotebookEdit TodoWrite"]

# question, [groups of alternatives: each group must be matched by at least one alternative]
QUESTIONS = [
    ("Why does my React component re-render every time I pass an inline object as a prop, and how do I fix it?",
     [["usememo"], ["reference", "new object", "identity"]]),
    ("In Python, what's the difference between a list and a tuple, and when should I use each?",
     [["mutable", "immutable"]]),
    ("How do I undo the last git commit but keep the changes in my working directory?",
     [["reset"], ["--soft", "head~1", "head^", "--mixed"]]),
    ("What does HTTP status 429 mean and how should a client handle it?",
     [["too many requests", "rate limit", "rate-limit"], ["retry-after", "backoff", "back off", "back-off"]]),
    ("In SQL, what is the difference between INNER JOIN and LEFT JOIN?",
     [["null"], ["all rows", "every row", "all records", "all the rows", "keeps all", "all left"]]),
    ("Why is 0.1 + 0.2 not equal to 0.3 in JavaScript?",
     [["floating", "binary", "ieee"]]),
    ("How can I find which process is listening on port 8080 on macOS?",
     [["lsof"]]),
    ("What is a race condition? Give a short example.",
     [["thread", "concurren", "same time", "simultaneous", "parallel"]]),
    ("Should I store user passwords hashed with SHA-256? What should I use instead?",
     [["bcrypt", "argon2", "scrypt", "pbkdf2"]]),
    ("What is the difference between docker stop and docker kill?",
     [["sigterm"], ["sigkill"]]),
]


def correct(answer: str, groups) -> bool:
    a = answer.lower()
    return all(any(alt in a for alt in g) for g in groups)


def cmd_for(setup: str, question: str, model: str) -> "tuple[list[str], dict]":
    if setup == "caveman":  # caveman's voice is switched on with its /caveman skill
        question = "/caveman " + question
    cmd = ["claude", "-p", question, "--model", model, "--output-format", "json", "--max-turns", "2",
           "--no-session-persistence", *NO_TOOLS]
    env = {k: v for k, v in os.environ.items()
           if k not in ("ANTHROPIC_BASE_URL", "_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL")}
    env["DO_NOT_TRACK"] = "1"
    if setup != "caveman":
        cmd += ISOLATED
    if setup == "concise":
        cmd += ["--append-system-prompt", "Answer concisely."]
    if setup == "tokentrim":
        env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{PORT}"
        env["_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL"] = "1"
    return cmd, env


def run(setup: str, qi: int, model: str, workdir: str) -> dict:
    q, groups = QUESTIONS[qi]
    d = tempfile.mkdtemp(dir=workdir)
    cmd, env = cmd_for(setup, q, model)
    t = time.time()
    p = subprocess.run(cmd, cwd=d, env=env, capture_output=True, text=True, timeout=600)
    try:
        rep = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        rep = {}
    answer = rep.get("result") or ""
    u = rep.get("usage") or {}
    return {"setup": setup, "q": qi, "model": model, "correct": correct(answer, groups),
            "output_tokens": u.get("output_tokens"), "words": len(answer.split()), "cost_usd": rep.get("total_cost_usd"),
            "answer": answer, "wall_s": round(time.time() - t, 1), "error": None if rep else p.stderr[-400:]}


def load() -> "list[dict]":
    if not os.path.exists(RUNS):
        return []
    with open(RUNS) as f:
        return [json.loads(l) for l in f if l.strip()]


def summary(rows: "list[dict]") -> str:
    out = []
    for model in sorted({r["model"] for r in rows}):
        rs = [r for r in rows if r["model"] == model]
        out += [f"## {model}", "", "| Setup | Correct | Avg output tokens | vs direct | vs \"Answer concisely.\" | "
                "Avg words | Avg cost |", "|---|---|---|---|---|---|---|"]
        mean = lambda s, k: statistics.mean([r[k] for r in rs if r["setup"] == s and r[k] is not None] or [0])
        base, conc = mean("direct", "output_tokens"), mean("concise", "output_tokens")
        for s in SETUPS:
            sr = [r for r in rs if r["setup"] == s]
            if not sr:
                continue
            o = mean(s, "output_tokens")
            vs = lambda b: f"{100 * (o - b) / b:+.0f}%" if b and s not in ("direct",) else "—"
            out.append(f"| {s} | {sum(r['correct'] for r in sr)}/{len(sr)} | {o:.0f} | {vs(base)} | "
                       f"{vs(conc) if s != 'concise' else '—'} | {mean(s, 'words'):.0f} | ${mean(s, 'cost_usd'):.4f} |")
        wrong = [r for r in rs if not r["correct"]]
        if wrong:
            out += ["", "Answers missing a required fact:", ""] + [
                f"- {r['setup']} q{r['q']}: {QUESTIONS[r['q']][0]}" for r in wrong]
        out.append("")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir")
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--setups", default=",".join(SETUPS))
    ap.add_argument("--questions", default="all", help="'all' or comma-separated indexes")
    ap.add_argument("--summary", action="store_true")
    args = ap.parse_args()
    if not args.summary:
        os.makedirs(args.workdir, exist_ok=True)
        qs = range(len(QUESTIONS)) if args.questions == "all" else [int(x) for x in args.questions.split(",")]
        done = {(r["setup"], r["q"], r["model"]) for r in load()}
        proxy = None
        if "tokentrim" in args.setups:
            home = tempfile.mkdtemp(prefix="tokentrim-rs-")
            log = open(os.path.join(home, "proxy.log"), "w")
            proxy = subprocess.Popen([sys.executable, "-m", "tokentrim", "proxy", "--port", str(PORT), "-l", "balanced",
                                      "--reply-style", "terse"], env={**os.environ, "PYTHONPATH": ROOT,
                                                                       "TOKENTRIM_HOME": home}, stdout=log, stderr=log)
            for _ in range(50):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=1)
                    break
                except urllib.error.HTTPError:
                    break
                except Exception:
                    time.sleep(0.1)
        try:
            for qi in qs:
                for s in args.setups.split(","):
                    if (s, qi, args.model) in done:
                        continue
                    row = run(s, qi, args.model, args.workdir)
                    os.makedirs(os.path.dirname(RUNS), exist_ok=True)
                    with open(RUNS, "a") as f:
                        f.write(json.dumps(row) + "\n")
                    print(f"  q{qi} {s:9} {'OK ' if row['correct'] else 'MISS'} out={row['output_tokens']} "
                          f"words={row['words']} {row['wall_s']}s {row['error'] or ''}", flush=True)
        finally:
            if proxy:
                proxy.terminate()
    rep = summary(load())
    print(rep)
    with open(REPORT, "w") as f:
        f.write("# Reply style: direct vs \"Answer concisely.\" vs TokenTrim terse vs caveman\n\n"
                "Generated by `benchmarks/reply_style.py`.\n\n" + rep)
    return 0


if __name__ == "__main__":
    sys.exit(main())
