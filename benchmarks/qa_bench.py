"""Question-answering benchmark for context compressors, on data no tool was tuned on.

Stages (each cached in DATA_DIR, so an interrupted run continues):

  collect   real tool outputs: the user's own Claude Code history (benchmark runs excluded), real commands
            run on a django checkout, and public loghub system logs. Mechanical selection: every output
            >= MIN_CHARS, then a seeded random sample. The data stays in DATA_DIR (outside the repo).
  questions a model writes 3 questions with short answers from each ORIGINAL output: the main point,
            and two details from different parts of the text (not only errors).
  compress  every tool compresses every output (third-party tools run with a throwaway HOME).
  answer    a model answers the questions from each tool's text only, or says NOT_IN_TEXT.
  judge     a model compares each answer with the reference answer.
  report    per tool: tokens saved, answers correct, answers recoverable (NOT_IN_TEXT but the tool says
            how to get the cut text back).

Model calls go through `claude -p` with no settings, tools or proxy (ANTHROPIC_BASE_URL removed), so no
compressor sits between the benchmark and the model.

    python3 benchmarks/qa_bench.py all --bin DIR [--headroom-python PY]
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import compare_tools as ct  # noqa: E402
from tokentrim import Config, originals, trim_text  # noqa: E402
from tokentrim.messages import FILE_TOOL_RE  # noqa: E402

DATA_DIR = os.path.expanduser("~/.cache/tokentrim-bench/qa")
DJANGO = os.path.expanduser("~/.cache/tokentrim-bench/django")
RESULTS = os.path.join(HERE, "results", "qa-bench")
SEED = 20261222
MIN_CHARS, MAX_CHARS = 6000, 120_000
TAKE = {"history": 30, "django": 12, "loghub": 12}
Q_MODEL, A_MODEL, J_MODEL = "claude-sonnet-5-5", "claude-haiku-5-5", "claude-haiku-5-5"
TOOLS = ["original", "tokentrim", "caveman", "rtk", "sqz", "squeez", "ctxprune", "tare", "llmtrim", "headroom"]
RECOVER = {"tokentrim": r"tokentrim show [0-9a-f]{12}", "tokentrim-before": r"tokentrim show [0-9a-f]{12}", "caveman": r"caveman (retrieve|recall)|recovery",
           "sqz": r"§ref:|sqz expand", "squeez": r"squeez_retrieve", "tare": r"tare_expand"}
LOGHUB = ["Apache", "Linux", "Mac", "OpenSSH", "Spark", "HDFS", "Hadoop", "Zookeeper", "Android", "HealthApp",
          "Proxifier", "OpenStack", "Thunderbird", "BGL", "HPC", "Windows"]
DJANGO_CMDS = [  # fixed before any result was seen
    "grep -rn 'def get_queryset' django/",
    "grep -rn 'TODO\\|FIXME\\|XXX' --include=*.py django/ | head -400",
    "grep -rn 'deprecat' --include=*.py django/ | head -300",
    "find django/contrib -name '*.py' | sort | head -500",
    "ls -laR django/contrib/admin | head -600",
    "find . -name '*.py' -not -path './.git/*' -exec wc -l {} + | sort -n | tail -300",
    "grep -rn 'raise ValidationError' --include=*.py django/ | head -300",
    "cat django/db/models/query.py | head -700",
    "grep -rn 'import' django/core/management/commands/ | head -400",
    "find tests -maxdepth 1 -type d | sort",
    "grep -rln 'cached_property' --include=*.py . | sort",
    "cat docs/releases/5.1.txt",
]


# --------------------------------------------------------------------------- helpers
def _path(*p):
    return os.path.join(DATA_DIR, *p)


def _load(name, default=None):
    try:
        with open(_path(name)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save(name, obj):
    os.makedirs(DATA_DIR, mode=0o700, exist_ok=True)
    tmp = _path(name) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, _path(name))


def ask(prompt: str, model: str, system: str) -> "tuple[str, float]":
    """One model call, straight to the API (no settings, tools, MCP or proxy)."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("ANTHROPIC_BASE_URL", "_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL")}
    cmd = ["claude", "-p", "--model", model, "--output-format", "json", "--system-prompt", system,
           "--setting-sources", "", "--strict-mcp-config", "--tools", "", "--no-session-persistence",
           "--settings", json.dumps({"disableAllHooks": True})]
    for attempt in range(3):
        p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, env=env, timeout=600,
                           cwd=tempfile.gettempdir())
        try:
            rep = json.loads(p.stdout.strip().splitlines()[-1])
            if not rep.get("is_error"):
                return rep.get("result") or "", float(rep.get("total_cost_usd") or 0)
        except (ValueError, IndexError):
            pass
        time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"model call failed: {p.stderr[-300:]}")


def _json_block(text: str):
    m = re.search(r"\{.*\}|\[.*\]", text, re.S)
    return json.loads(m.group(0)) if m else None


# --------------------------------------------------------------------------- collect
def _tool_texts(path):
    names, out = {}, []
    for line in open(path, errors="replace"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        content = (e.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                i = b.get("input") or {}
                names[b.get("id")] = (b.get("name", ""), str(i.get("command") or i.get("file_path") or ""))
            elif b.get("type") == "tool_result":
                c = b.get("content")
                t = c if isinstance(c, str) else "".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
                name, cmd = names.get(b.get("tool_use_id"), ("", ""))
                out.append({"tool": name, "command": cmd, "text": t})
    return out


def collect():
    if _load("items.json"):
        print("items already collected")
        return
    rng = random.Random(SEED)
    items = []
    # 1. the user's own Claude Code history, without benchmark / scratch runs
    hist = []
    for d in glob.glob(os.path.expanduser("~/.claude/projects/*")):
        if re.search(r"scratchpad|tmp|var-folders", os.path.basename(d)):
            continue
        for f in glob.glob(os.path.join(d, "**/*.jsonl"), recursive=True):
            hist += _tool_texts(f)
    seen = set()
    pool = []
    for h in hist:
        t = h["text"]
        key = hashlib.sha256(t.encode()).hexdigest()
        if not (MIN_CHARS <= len(t) <= MAX_CHARS) or key in seen:
            continue
        if re.search(r"\[tokentrim |squeez|§\d+/ = ", t):  # already compressed by some tool
            continue
        seen.add(key)
        pool.append({"source": "history", **h})
    items += rng.sample(pool, min(TAKE["history"], len(pool)))
    # 2. real commands on a django checkout
    pool = []
    for cmd in DJANGO_CMDS:
        p = subprocess.run(cmd, shell=True, cwd=DJANGO, capture_output=True, text=True)
        t = p.stdout + p.stderr
        if len(t) >= MIN_CHARS:
            pool.append({"source": "django", "tool": "Bash", "command": cmd, "text": t[:MAX_CHARS]})
    items += rng.sample(pool, min(TAKE["django"], len(pool)))
    # 3. public loghub sample logs (github.com/logpai/loghub), first 600 lines each
    pool = []
    for name in LOGHUB:
        url = f"https://raw.githubusercontent.com/logpai/loghub/master/{name}/{name}_2k.log"
        try:
            t = urllib.request.urlopen(url, timeout=60).read().decode(errors="replace")
        except Exception as e:  # noqa: BLE001
            print(f"  loghub {name}: {e}")
            continue
        t = "\n".join(t.split("\n")[:600])
        if len(t) >= MIN_CHARS:
            pool.append({"source": "loghub", "tool": "Bash", "command": f"tail -n 600 /var/log/{name.lower()}.log",
                         "text": t[:MAX_CHARS]})
    items += rng.sample(pool, min(TAKE["loghub"], len(pool)))
    for i, it in enumerate(items):
        it["id"] = f"{it['source']}-{i:03d}"
    _save("items.json", items)
    print(f"collected {len(items)} items: " + ", ".join(f"{s}={sum(i['source'] == s for i in items)}"
                                                         for s in TAKE))


# --------------------------------------------------------------------------- questions
Q_SYSTEM = "You write exam questions about a text. Output only JSON."
Q_PROMPT = """Below is the full output of a tool ({tool}: {command}) that an AI coding agent received.
Write exactly 3 questions that someone working with this output might need answered, each with a short,
unambiguous answer found in the text:
1. one about the main point or overall result of the output,
2. one about a specific detail near the beginning or middle,
3. one about a specific detail elsewhere (a name, number, path, value, or line), not necessarily an error.
Answers must be short (a few words, a number or a path) and checkable against the text.
Return JSON: {{"questions": [{{"q": "...", "a": "..."}}, ...]}}

<output>
{text}
</output>"""


def questions(items, workers):
    qs = _load("questions.json", {})
    todo = [it for it in items if it["id"] not in qs]

    def one(it):
        r, cost = ask(Q_PROMPT.format(tool=it["tool"], command=it["command"][:200], text=it["text"]),
                      Q_MODEL, Q_SYSTEM)
        return it["id"], (_json_block(r) or {}).get("questions", [])[:3], cost
    with ThreadPoolExecutor(workers) as ex:
        for iid, q, cost in ex.map(one, todo):
            qs[iid] = q
            _save("questions.json", qs)
            print(f"  questions {iid}: {len(q)}  ${cost:.4f}", flush=True)
    return qs


# --------------------------------------------------------------------------- compress
HEADROOM_SNIPPET = r"""
import json, sys
from headroom import compress
from headroom.compress import CompressConfig
text = sys.stdin.read()
msgs = [{"role": "user", "content": "Look at this output."},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function",
         "function": {"name": sys.argv[2], "arguments": json.dumps({"command": sys.argv[1]})}}]},
        {"role": "tool", "tool_call_id": "c1", "content": text}]
r = compress(msgs, model="gpt-4o", config=CompressConfig(protect_recent=0))
sys.stdout.write(r.messages[2]["content"])
"""


def _ext(argv, text, home, timeout=300):
    env = {**os.environ, "HOME": home, "NO_COLOR": "1", "DO_NOT_TRACK": "1"}
    try:
        p = subprocess.run(argv, input=text.encode(), capture_output=True, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
    return p.stdout.decode(errors="replace") if p.returncode == 0 and p.stdout else None


def compress_one(tool, it, bins, headroom_py, home):
    text, cmd, tname = it["text"], it["command"] or it["tool"], it["tool"] or "Bash"
    first = (cmd.split() or ["cat"])[0]
    exe = lambda n: os.path.join(bins, n)  # noqa: E731
    if tool == "original":
        return text
    if tool == "tokentrim":  # exactly what the proxy does to one tool result (file reads stay unchanged)
        return trim_text(text, Config.from_level("balanced"), lossy=not FILE_TOOL_RE.search(tname))
    if tool == "caveman":
        return _ext([shutil.which("caveman"), "tools", "compress"], text, os.path.expanduser("~"))
    if tool == "rtk":  # generic log filter: rtk's per-command filters need the real program to run
        return _ext([shutil.which("rtk"), "pipe", "-f", "log"], text, home)
    if tool == "sqz":
        return _ext([exe("sqz"), "compress", "--no-cache", "--cmd", first], text, home)
    if tool == "squeez":
        return _ext([exe("squeez"), "filter", cmd[:200]], text, home)
    if tool == "ctxprune":
        return _ext([exe("ctxprune"), "compress", "--command", cmd[:200]], text, home)
    if tool == "tare":
        out = _ext([exe("tare"), "compress"], json.dumps([{"role": "tool", "kind": "tool_output", "class": first,
                                                           "text": text}]), home)
        return out
    if tool == "llmtrim":
        req = {"model": "claude-sonnet-5-5", "max_tokens": 1000, "messages": [
            {"role": "user", "content": "Look at this output."},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": tname,
                                               "input": {"command": cmd}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": text}]}]}
        out = _ext([exe("llmtrim"), "compress", "--provider", "anthropic"], json.dumps(req), home)
        if out is None:
            return None
        c = json.loads(out)["messages"][2]["content"][0]["content"]
        return c if isinstance(c, str) else "".join(b.get("text", "") for b in c)
    if tool == "headroom":
        return _ext([headroom_py, "-c", HEADROOM_SNIPPET, cmd, tname], text, home, timeout=900) if headroom_py \
            else None
    raise ValueError(tool)


def compress_all(items, tools, bins, headroom_py):
    comp = _load("compressed.json", {})
    originals.enable(_path("tokentrim-originals"))
    home = tempfile.mkdtemp(prefix="qa-home-")
    for it in items:
        for tool in tools:
            key = f"{it['id']}|{tool}"
            if key in comp:
                continue
            out = compress_one(tool, it, bins, headroom_py, home)
            comp[key] = {"text": out, "tokens": ct.count(out) if out is not None else None}
        _save("compressed.json", comp)
        iid = it["id"]
        print(f"  compressed {iid}: " + " ".join(f"{t}={comp[iid + '|' + t]['tokens']}" for t in tools), flush=True)
    shutil.rmtree(home, ignore_errors=True)
    return comp


# --------------------------------------------------------------------------- answer + judge
A_SYSTEM = "You answer questions using only the given text. Output only JSON."
A_PROMPT = """Answer each question using ONLY the text below (an AI agent's tool output, possibly shortened by
a compression tool). If the answer is not in the text, answer exactly "NOT_IN_TEXT". Keep answers short.
Return JSON: {{"answers": ["...", "...", "..."]}}

Questions:
{qs}

<text>
{text}
</text>"""
J_SYSTEM = "You grade answers. Output only JSON."
J_PROMPT = """For each item, is the given answer correct, judged against the reference answer? Minor wording or
formatting differences are fine; a different value, name or number is wrong; NOT_IN_TEXT is wrong.
Return JSON: {{"correct": [true/false, ...]}} in the same order.

{rows}"""


def answer_all(items, tools, qs, comp, workers):
    ans = _load("answers.json", {})
    jobs = [(it, t) for it in items for t in tools
            if qs.get(it["id"]) and f"{it['id']}|{t}" not in ans and comp[f"{it['id']}|{t}"]["text"] is not None]
    total = [0.0]

    def one(job):
        it, t = job
        q = qs[it["id"]]
        r, cost = ask(A_PROMPT.format(qs="\n".join(f"{i + 1}. {x['q']}" for i, x in enumerate(q)),
                                      text=comp[f"{it['id']}|{t}"]["text"]), A_MODEL, A_SYSTEM)
        a = (_json_block(r) or {}).get("answers", [])
        a = [str(x) for x in a] + ["NOT_IN_TEXT"] * (len(q) - len(a))
        rows = "\n".join(f"{i + 1}. Q: {x['q']}\n   reference: {x['a']}\n   given: {a[i]}" for i, x in enumerate(q))
        j, cost2 = ask(J_PROMPT.format(rows=rows), J_MODEL, J_SYSTEM)
        verdict = [bool(v) for v in (_json_block(j) or {}).get("correct", [])][:len(q)]
        verdict += [False] * (len(q) - len(verdict))
        verdict = [v and a[i].strip() != "NOT_IN_TEXT" for i, v in enumerate(verdict)]
        return f"{it['id']}|{t}", {"answers": a[:len(q)], "correct": verdict}, cost + cost2

    with ThreadPoolExecutor(workers) as ex:
        for n, (key, res, cost) in enumerate(ex.map(one, jobs), 1):
            ans[key] = res
            total[0] += cost
            if n % 10 == 0 or n == len(jobs):
                _save("answers.json", ans)
                print(f"  answered {n}/{len(jobs)}  (${total[0]:.2f})", flush=True)
    _save("answers.json", ans)
    return ans


# --------------------------------------------------------------------------- report
def report(items, tools, qs, comp, ans):
    items = [it for it in items if qs.get(it["id"])]
    base = {it["id"]: [i for i, ok in enumerate(ans.get(f"{it['id']}|original", {}).get("correct", [])) if ok]
            for it in items}  # only questions the ORIGINAL text answers correctly count
    rows, lines = [], []
    for t in tools:
        before = after = n = correct = recov = errors = 0
        per_src = {}
        for it in items:
            c = comp.get(f"{it['id']}|{t}")
            orig_tok = comp[f"{it['id']}|original"]["tokens"]
            before += orig_tok
            if not c or c["text"] is None:
                errors += 1
                after += orig_tok
                ok_list = [True] * len(base[it["id"]])  # tool failed: agent sees the original
                rec_list = [False] * len(base[it["id"]])
            else:
                after += c["tokens"]
                a = ans.get(f"{it['id']}|{t}", {})
                ok_list = [a.get("correct", [False] * 3)[i] for i in base[it["id"]]]
                can = bool(re.search(RECOVER.get(t, r"$^"), c["text"]))
                rec_list = [(not ok) and can and a.get("answers", [""] * 3)[i].strip() == "NOT_IN_TEXT"
                            for i, ok in zip(base[it["id"]], ok_list)]
            n += len(ok_list)
            correct += sum(ok_list)
            recov += sum(rec_list)
            s = per_src.setdefault(it["source"], [0, 0])
            s[0] += sum(ok_list)
            s[1] += len(ok_list)
        rows.append({"tool": t, "saved_pct": 100 * (before - after) / before, "correct": correct, "n": n,
                     "recoverable": recov, "errors": errors, "per_source": per_src, "after": after, "before": before})
    counts = ", ".join("%s: %d" % (s, sum(i["source"] == s for i in items)) for s in TAKE)
    lines += [f"{len(items)} real tool outputs ({counts}), "
              f"{sum(len(v) for v in base.values())} questions the original text answers correctly "
              f"(questions by {Q_MODEL}, answers by {A_MODEL}, judged by {J_MODEL}). Tokenizer: {ct.TOKENIZER}.", "",
              "| Tool | Tokens saved | Answers still correct | + recoverable | " + " | ".join(
                  f"correct: {s}" for s in TAKE) + " | Tool failed on |",
              "|---|---|---|---|" + "---|" * len(TAKE) + "---|"]
    for r in sorted(rows, key=lambda r: (-r["correct"], -r["saved_pct"])):
        src = " | ".join(f"{r['per_source'].get(s, [0, 0])[0]}/{r['per_source'].get(s, [0, 0])[1]}" for s in TAKE)
        lines.append(f"| {r['tool']} | {r['saved_pct']:.0f}% | {r['correct']}/{r['n']} ({100 * r['correct'] / max(r['n'], 1):.0f}%) | "
                     f"{r['recoverable']} | {src} | {r['errors'] or ''} |")
    rep = "\n".join(lines)
    print("\n" + rep)
    os.makedirs(os.path.dirname(RESULTS), exist_ok=True)
    with open(RESULTS + ".md", "w") as f:
        f.write("# Question-answering benchmark: real tool outputs, no tool tuned on them\n\n"
                "Generated by `benchmarks/qa_bench.py`. Data (the user's own tool outputs) is not in the repo.\n\n"
                + rep + "\n")
    with open(RESULTS + ".json", "w") as f:
        json.dump(rows, f, indent=2)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["collect", "questions", "compress", "answer", "report", "all"])
    ap.add_argument("--bin", help="folder with sqz, squeez, tare, llmtrim, ctxprune")
    ap.add_argument("--headroom-python")
    ap.add_argument("--tools", default=",".join(TOOLS))
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()
    tools = args.tools.split(",")
    if args.stage in ("collect", "all"):
        collect()
    items = _load("items.json", [])
    if args.stage in ("questions", "all"):
        questions(items, args.workers)
    qs = _load("questions.json", {})
    if args.stage in ("compress", "all"):
        compress_all(items, tools, args.bin, args.headroom_python)
    comp = _load("compressed.json", {})
    if args.stage in ("answer", "all"):
        answer_all(items, tools, qs, comp, args.workers)
    if args.stage in ("report", "all", "answer"):
        report(items, tools, qs, comp, _load("answers.json", {}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
