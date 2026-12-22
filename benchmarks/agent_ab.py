"""Agent A/B benchmark: the same coding tasks with no trimmer, with TokenTrim, and with caveman.

Runs Claude Code headless (`claude -p`) on the tasks in agent_tasks.py, once per setup:

  direct     Claude Code without user settings, hooks, MCP servers or skills (nothing in between)
  tokentrim  same as direct, but every request goes through the TokenTrim proxy (balanced)
  caveman    plain Claude Code with the user's settings, where caveman is installed

Cost, tokens and turns come from Claude Code's own JSON report; pass/fail from each task's
check(). Every finished run is appended to results/agent-ab-runs.jsonl, so an interrupted
benchmark continues where it stopped.

Each run records the TokenTrim engine it ran with (`engine`: last commit that touched tokentrim/).
The report uses, per task, model and setup, only the runs of the newest engine, so results never
mix old and new trimming rules (older rows stay in the .jsonl). Costs are shown as mean ± standard
deviation, and the change against direct with a 95% bootstrap interval (resampled within each task).

    python3 benchmarks/agent_ab.py --workdir /tmp/ab --repeats 2 --model claude-sonnet-5-5
    python3 benchmarks/agent_ab.py --summary          # only rebuild the report from the .jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

from agent_tasks import EXTRA_TASKS, TASKS  # noqa: E402

from tokentrim import originals  # noqa: E402
from tokentrim.core import ALIAS_MARK, ALIAS_NOTE, Config, estimate_tokens, trim_text  # noqa: E402
from tokentrim.messages import can_recover, without_recoverable_cuts  # noqa: E402

CUT_NOTE = "[tokentrim cut this output"


def engine_version() -> dict:
    """Last commit that changed the trimming engine (tokentrim/), and whether it has local edits."""
    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    h, t = (git("log", "-1", "--format=%h %ct", "--", "tokentrim").split() + ["?", "0"])[:2]
    dirty = bool(git("status", "--porcelain", "--", "tokentrim"))
    return {"engine": h + ("+dirty" if dirty else ""), "engine_time": int(t)}

SETUPS = ["direct", "tokentrim", "caveman", "direct-plain", "tokentrim-plain", "tokentrim-mcp", "tokentrim-terse"]
# "tokentrim-mcp": no proxy; the MCP server is wrapped with `tokentrim mcp --` instead (MCP tasks only)
# "tokentrim-terse": the proxy with --reply-style terse (second proxy on TERSE_PORT)

# "-plain": a simple agent. Claude Code's own system prompt (which tells the model to keep tool output
# short) is replaced by a neutral one, and its limit on command output is raised, so long outputs reach
# the model in full, like in a home-made agent or an app that sends tool output straight to an LLM.
PLAIN_PROMPT = ("You are a coding agent. You work in the current directory and use the available tools to "
                "complete the user's task. When the task is done, reply with a short summary.")
PLAIN_MAX_OUTPUT = "200000"
RUNS_FILE = os.path.join(HERE, "results", "agent-ab-runs.jsonl")
REPORT_FILE = os.path.join(HERE, "results", "agent-ab.md")
TOKENTRIM_PORT = 8780  # not 8770/8771: those are the usual ports of a live proxy
TERSE_PORT = 8781
TOKENTRIM_HOME = os.path.join(HERE, "results", ".tokentrim-home")  # proxy stats + saved originals
_lock = threading.Lock()

ISOLATED = ["--setting-sources", "project,local", "--strict-mcp-config",
            "--settings", json.dumps({"disableAllHooks": True}), "--disable-slash-commands"]


MCP_SERVER = os.path.join(HERE, "mcp_bench_server.py")


def claude_cmd(setup: str, prompt: str, model: str, mcp_root: "str | None" = None) -> "tuple[list[str], dict]":
    cmd = ["claude", "-p", prompt, "--model", model, "--output-format", "stream-json", "--verbose",
           "--permission-mode", "bypassPermissions", "--max-turns", "40", "--no-session-persistence"]
    env = {k: v for k, v in os.environ.items()
           if k not in ("ANTHROPIC_BASE_URL", "_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL")}
    env["DO_NOT_TRACK"] = "1"
    if setup.startswith(("direct", "tokentrim")):
        cmd += ISOLATED
    if mcp_root:  # MCP task: information only through the bench MCP tools, no shell to filter with
        server = ({"command": sys.executable, "args": ["-m", "tokentrim", "mcp", "-l", "balanced", "--",
                                                       sys.executable, MCP_SERVER, mcp_root],
                   "env": {"PYTHONPATH": ROOT, "TOKENTRIM_HOME": TOKENTRIM_HOME}}
                  if setup == "tokentrim-mcp" else {"command": sys.executable, "args": [MCP_SERVER, mcp_root]})
        cmd += ["--mcp-config", json.dumps({"mcpServers": {"bench": server}}),
                "--disallowedTools", "Bash"]
        env["MAX_MCP_OUTPUT_TOKENS"] = "100000"  # like an agent without an output limit
    if setup.endswith("-plain"):
        cmd += ["--system-prompt", PLAIN_PROMPT]
        env["BASH_MAX_OUTPUT_LENGTH"] = PLAIN_MAX_OUTPUT
    if setup.startswith("tokentrim") and setup != "tokentrim-mcp":
        port = TERSE_PORT if setup == "tokentrim-terse" else TOKENTRIM_PORT
        env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{port}"
        env["_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL"] = "1"
    if setup.startswith("tokentrim"):
        env["TOKENTRIM_HOME"] = TOKENTRIM_HOME  # so the agent's `tokentrim show` finds the saved originals
    return cmd, env


def _events(stdout: str) -> "list[dict]":
    out = []
    for line in stdout.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def transcript_stats(events: "list[dict]") -> dict:
    """How many tool results TokenTrim (balanced) shortens with aliases, and whether the agent ever
    wrote an alias (§N) into a tool call instead of the real path. Trimming is deterministic, so
    re-running it on the local transcript shows exactly what the model saw through the proxy."""
    cfg = Config.from_level("balanced")
    init = next((e for e in events if e.get("type") == "system" and e.get("subtype") == "init"), {})
    if init.get("tools") and not can_recover({"tools": [{"name": n} for n in init["tools"]]}):
        cfg = without_recoverable_cuts(cfg)  # what the proxy does when the agent has no shell
    aliased = leaks = calls = text_leaks = tests_collapsed = out_before = out_after = cuts = shows = 0
    for ev in events:
        for block in ((ev.get("message") or {}).get("content") or []):
            if not isinstance(block, dict):
                continue
            if ev.get("type") == "assistant" and block.get("type") == "tool_use":
                calls += 1
                inp = json.dumps(block.get("input"), ensure_ascii=False)
                shows += "tokentrim show" in inp or str(block.get("name", "")).endswith("tokentrim_show")
                if ALIAS_MARK in json.dumps(block.get("input"), ensure_ascii=False):
                    leaks += 1
            elif ev.get("type") == "assistant" and block.get("type") == "text":
                text_leaks += ALIAS_MARK in block.get("text", "")
            elif ev.get("type") == "user" and block.get("type") == "tool_result":
                content = block.get("content")
                texts = [content] if isinstance(content, str) else [
                    b.get("text", "") for b in content or [] if isinstance(b, dict)]
                trimmed = [trim_text(t, cfg) for t in texts if t]
                out_before += sum(estimate_tokens(t) for t in texts if t)
                out_after += sum(estimate_tokens(t) for t in trimmed)
                aliased += any(ALIAS_NOTE in t for t in trimmed)
                tests_collapsed += any("passing tests omitted]" in t for t in trimmed)
                cuts += any(CUT_NOTE in t for t in texts + trimmed)
    final = next((e.get("result") or "" for e in reversed(events) if e.get("type") == "result"), "")
    return {"tool_calls": calls, "results_with_aliases": aliased, "alias_leaks": leaks,
            "text_alias_leaks": text_leaks, "results_tests_collapsed": tests_collapsed,
            "tool_output_tokens": out_before, "tool_output_tokens_balanced": out_after,
            "lossy_cuts": cuts, "recoveries": shows, "final_paths": sum(1 for l in final.split("\n") if "src/modules/" in l)}


def parse_report(stdout: str) -> dict:
    events = _events(stdout)
    results = [e for e in events if e.get("type") == "result"]
    if not results:
        return {"report_error": stdout[-500:]}
    rep = results[-1]
    u = rep.get("usage") or {}
    return {
        "cost_usd": rep.get("total_cost_usd"),
        "turns": rep.get("num_turns"),
        "duration_s": round((rep.get("duration_ms") or 0) / 1000, 1),
        "is_error": rep.get("is_error"),
        "subtype": rep.get("subtype"),
        "input": u.get("input_tokens", 0),
        "cache_write": u.get("cache_creation_input_tokens", 0),
        "cache_read": u.get("cache_read_input_tokens", 0),
        "output": u.get("output_tokens", 0),
        "models": sorted((rep.get("modelUsage") or {}).keys()),
        **transcript_stats(events),
    }


def run_one(task_cls, setup: str, repeat: int, model: str, workdir: str, engine: dict) -> dict:
    task = task_cls()
    root = os.path.join(workdir, f"{task.name}--{setup}--{repeat}")
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root)
    task.setup(root)
    cmd, env = claude_cmd(setup, task.prompt, model, root if getattr(task, "mcp", False) else None)
    t = time.time()
    try:
        p = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=1200)
        rep = parse_report(p.stdout)
        with open(root + ".transcript.jsonl", "w") as f:
            f.write(p.stdout)
        if p.returncode != 0 and "cost_usd" not in rep:
            rep["stderr"] = p.stderr[-800:]
    except subprocess.TimeoutExpired:
        rep = {"timeout": True}
    passed, note = task.check(root)
    row = {"task": task.name, "setup": setup, "repeat": repeat, "model": model, **engine, "passed": passed,
           "check": note, "wall_s": round(time.time() - t, 1), **rep}
    if row.get("tool_output_tokens"):
        note += f"  tool output ~{row['tool_output_tokens']:,} tok (balanced: ~{row['tool_output_tokens_balanced']:,})"
    if row.get("lossy_cuts") or row.get("recoveries"):
        note += f"  cuts={row.get('lossy_cuts')} recovered={row.get('recoveries')}"
    if row.get("results_tests_collapsed"):
        note += f"  test results shortened={row['results_tests_collapsed']}"
    if "alias_leaks" in row and task.name.startswith("alias-edit"):
        note += (f"  aliased results={row['results_with_aliases']} leaks: calls={row['alias_leaks']} "
                 f"text={row.get('text_alias_leaks', '?')} paths in reply={row.get('final_paths', '?')}")
    with _lock:
        os.makedirs(os.path.dirname(RUNS_FILE), exist_ok=True)
        with open(RUNS_FILE, "a") as f:
            f.write(json.dumps(row) + "\n")
        cost = row.get("cost_usd")
        print(f"  {task.name:24} {setup:9} #{repeat}  {'PASS' if passed else 'FAIL'}  "
              f"${cost if cost is not None else '?'}  turns={row.get('turns')}  {row['wall_s']}s  {note[:110]}",
              flush=True)
    return row


def load_runs() -> "list[dict]":
    if not os.path.exists(RUNS_FILE):
        return []
    with open(RUNS_FILE) as f:
        return [json.loads(line) for line in f if line.strip()]


# --------------------------------------------------------------------------- #
def start_tokentrim(level: str, port: int = TOKENTRIM_PORT, extra: "list[str] | None" = None) -> "subprocess.Popen":
    home = TOKENTRIM_HOME
    os.makedirs(home, exist_ok=True)
    env = {**os.environ, "TOKENTRIM_HOME": home, "PYTHONPATH": ROOT}
    log = open(os.path.join(home, "proxy.log"), "a")
    proc = subprocess.Popen([sys.executable, "-m", "tokentrim", "proxy", "--upstream", "anthropic",
                             "--port", str(port), "-l", level, *(extra or [])], env=env, stderr=log, stdout=log)
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)
            break
        except urllib.error.HTTPError:
            break  # proxy answered (upstream said 404): it is up
        except Exception:
            time.sleep(0.1)
    return proc


def caveman_ready() -> bool:
    try:
        out = subprocess.run(["caveman", "status"], capture_output=True, text=True, timeout=60,
                             env={**os.environ, "DO_NOT_TRACK": "1"}, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "wired" in out


# --------------------------------------------------------------------------- #
def _mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.mean(xs) if xs else None


def _sd(xs):
    xs = [x for x in xs if x is not None]
    return statistics.stdev(xs) if len(xs) > 1 else 0.0


def bootstrap_change(runs: "list[dict]", setup: str, base: str, n: int = 2000) -> "tuple[float, float] | None":
    """95% interval of the relative cost change (setup vs base), resampling runs within each task.
    Only tasks that ran with both setups count, so the task mix is the same on both sides."""
    by_task = {}
    for r in runs:
        if r.get("cost_usd") is not None and r["setup"] in (setup, base):
            by_task.setdefault(r["task"], {}).setdefault(r["setup"], []).append(r["cost_usd"])
    pairs = [(v[setup], v[base]) for v in by_task.values() if setup in v and base in v]
    if not pairs or sum(len(a) + len(b) for a, b in pairs) < 6:
        return None
    rng = random.Random(42)
    changes = []
    for _ in range(n):
        a = sum(statistics.mean(rng.choices(x, k=len(x))) for x, _ in pairs)
        b = sum(statistics.mean(rng.choices(y, k=len(y))) for _, y in pairs)
        changes.append(100 * (a - b) / b)
    changes.sort()
    return changes[int(0.025 * n)], changes[int(0.975 * n) - 1]


def newest_engine(runs: "list[dict]") -> "list[dict]":
    """Per task, model and setup: only the runs of the newest engine (rows without one count as oldest)."""
    best = {}
    for r in runs:
        k = (r["task"], r["model"], r["setup"])
        best[k] = max(best.get(k, -1), r.get("engine_time", 0))
    return [r for r in runs if r.get("engine_time", 0) == best[(r["task"], r["model"], r["setup"])]]


def summary(runs: "list[dict]") -> str:
    if not runs:
        return "no runs yet"
    model = ", ".join(sorted({r["model"] for r in runs}))
    out = [f"Model: {model}. {len(runs)} runs. Cost and tokens as reported by Claude Code "
           "(on a claude.ai subscription the cost is what the same usage would cost at API prices).", ""]

    engines = sorted({r.get("engine", "before engine tags") for r in runs})
    out[0] += f" Engine: {', '.join(engines)}."
    out += ["| Setup | Passed | Cost / run (mean ± sd) | Change vs direct [95% CI] | Avg input tokens (all) | "
            "of which cache write | Avg output | Avg turns | Avg time |", "|---|---|---|---|---|---|---|---|---|"]
    base = None
    base_name = None
    for s in SETUPS:
        rs = [r for r in runs if r["setup"] == s]
        if not rs:
            continue
        cost = _mean([r.get("cost_usd") for r in rs])
        total_in = _mean([r.get("input", 0) + r.get("cache_write", 0) + r.get("cache_read", 0) for r in rs])
        if s in ("direct", "direct-plain"):
            base, base_name = cost, s
        rel = "–"
        if base and cost is not None and s not in ("direct", "direct-plain"):
            rel = f"{100 * (cost - base) / base:+.0f}%"
            ci = bootstrap_change(runs, s, base_name)
            rel += f" [{ci[0]:+.0f}%, {ci[1]:+.0f}%]" if ci else " [too few runs]"
        out.append(f"| {s} | {sum(r['passed'] for r in rs)}/{len(rs)} | "
                   f"${cost:.3f} ± {_sd([r.get('cost_usd') for r in rs]):.3f} | {rel} | {total_in:,.0f} | "
                   f"{_mean([r.get('cache_write', 0) for r in rs]):,.0f} | {_mean([r.get('output', 0) for r in rs]):,.0f} | "
                   f"{_mean([r.get('turns') for r in rs]):.1f} | {_mean([r.get('wall_s') for r in rs]):.0f}s |")

    present = [s for s in SETUPS if any(r["setup"] == s for r in runs)]
    out += ["", "Per task: average cost (passed runs / all runs)", "",
            "| Task | " + " | ".join(present) + " |", "|---|" + "---|" * len(present)]
    for name in [t.name for t in TASKS + EXTRA_TASKS if any(r["task"] == t.name for r in runs)]:
        cells = []
        for s in present:
            rs = [r for r in runs if r["task"] == name and r["setup"] == s]
            if not rs:
                cells.append("–")
                continue
            c = _mean([r.get("cost_usd") for r in rs])
            cells.append(f"${c:.3f} ({sum(r['passed'] for r in rs)}/{len(rs)})" if c is not None else "?")
        out.append(f"| {name} | " + " | ".join(cells) + " |")
    tt = [r for r in runs if r["setup"].startswith("tokentrim") and "lossy_cuts" in r]
    if tt:
        cut_runs = [r for r in tt if r["lossy_cuts"]]
        out += ["", f"Lossy cuts (TokenTrim setups): {sum(r['lossy_cuts'] for r in tt)} tool results had text cut "
                    f"(in {len(cut_runs)} of {len(tt)} runs); the agent fetched the original "
                    f"{sum(r.get('recoveries', 0) for r in tt)} times; runs with a cut that failed: "
                    f"{sum(not r['passed'] for r in cut_runs)}."]
    checked = [r for r in runs if "alias_leaks" in r and r["setup"] == "tokentrim" and r["task"] == "alias-edit"]
    if checked:
        out += ["", f"Alias check (TokenTrim runs): {sum(r['results_with_aliases'] for r in checked)} tool results "
                    f"shown with §N aliases, {sum(r['alias_leaks'] for r in checked)} tool calls where the agent "
                    f"wrote an alias instead of the real path (out of {sum(r['tool_calls'] for r in checked)} calls)."]
    fails = [r for r in runs if not r["passed"]]
    if fails:
        out += ["", "Failed runs:", ""] + [f"- {r['task']} / {r['setup']} #{r['repeat']}: {r['check']}"
                                           + (f" ({r.get('subtype')})" if r.get("subtype") else "") for r in fails]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", help="where task directories are created (use a temp dir)")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--level", default="balanced", help="TokenTrim level")
    ap.add_argument("--setups", default="direct,tokentrim,caveman",
                    help=f"comma-separated, from: {', '.join(SETUPS)}")
    ap.add_argument("--tasks", help="comma-separated task names (default: all)")
    ap.add_argument("--summary", action="store_true", help="only print the report")
    args = ap.parse_args()

    if not args.summary:
        if not args.workdir:
            ap.error("--workdir is required")
        setups = args.setups.split(",")
        if "caveman" in setups and not caveman_ready():
            print("caveman is not wired into Claude Code (`caveman status`)", file=sys.stderr)
            return 1
        tasks = ([t for t in TASKS + EXTRA_TASKS if t.name in args.tasks.split(",")] if args.tasks else TASKS)
        engine = engine_version()
        # a run counts as done for this engine; direct/caveman runs do not depend on it, but re-running
        # them side by side keeps both sides under the same API conditions
        done = {(r["task"], r["setup"], r["repeat"], r["model"]) for r in load_runs()
                if r.get("engine") == engine["engine"]}
        jobs = [(t, s, rep) for rep in range(1, args.repeats + 1) for t in tasks for s in setups
                if (t.name, s, rep, args.model) not in done
                and (s != "tokentrim-mcp" or getattr(t, "mcp", False))]
        print(f"engine {engine['engine']}: {len(jobs)} runs to do ({len(done)} already done)", flush=True)
        originals.enable(os.path.join(TOKENTRIM_HOME, "originals"))  # so transcript_stats sees the cut notes
        procs = []
        if jobs and any(s.startswith("tokentrim") and s not in ("tokentrim-mcp", "tokentrim-terse") for s in setups):
            procs.append(start_tokentrim(args.level))
        if jobs and "tokentrim-terse" in setups:
            procs.append(start_tokentrim(args.level, TERSE_PORT, ["--reply-style", "terse"]))
        try:
            # the setups of one task run side by side, so they see the same API conditions
            with ThreadPoolExecutor(max_workers=len(setups)) as pool:
                list(pool.map(lambda j: run_one(j[0], j[1], j[2], args.model, args.workdir, engine), jobs))
        finally:
            for proc in procs:
                proc.terminate()

    runs = newest_engine(load_runs())
    groups = [("MCP tools with full output (the model cannot filter)",
               [r for r in runs if r["task"].startswith("mcp-")]),
              ("Simple agent without output filtering (\"-plain\" setups)",
               [r for r in runs if r["setup"].endswith("-plain")]),
              ("Alias check (does the agent write real paths after seeing §N aliases?)",
               [r for r in runs if r["task"].startswith("alias-edit") and not r["setup"].endswith("-plain")]),
              ("Long tasks (many turns, big outputs)", [r for r in runs if r["task"].startswith("long-")
                                                        and not r["setup"].endswith("-plain")]),
              ("Short tasks (3-5 turns)", [r for r in runs if not r["task"].startswith(("long-", "mcp-"))
                                           and not r["task"].startswith("alias-edit")
                                           and not r["setup"].endswith("-plain")])]
    sections = []
    for title, rs in groups:
        for model in sorted({r["model"] for r in rs}):
            sections.append(f"## {title}: {model}\n\n{summary([r for r in rs if r['model'] == model])}")
    report = "\n\n".join(sections)
    print("\n" + report)
    with open(REPORT_FILE, "w") as f:
        f.write("# Agent A/B: direct vs TokenTrim vs caveman\n\nGenerated by `benchmarks/agent_ab.py`. "
                "Per task, model and setup only the runs of the newest TokenTrim engine are counted (the engine "
                "is named in each section; older runs stay in agent-ab-runs.jsonl). Cost is mean ± standard "
                "deviation per run; the change against direct has a 95% bootstrap interval (runs resampled within "
                "each task). An interval that includes 0% means the difference is not clear from these runs.\n\n"
                + report + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
