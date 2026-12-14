"""Offline comparison: TokenTrim vs caveman vs rtk on the same tool outputs.

Every case is a typical tool output an agent reads (build logs, test runs, JSON, source
files, ...). Each one goes through:

  * TokenTrim  - trim_text() at the levels safe / balanced / aggressive
  * caveman    - `caveman tools compress` (its rule-based compressor; trim-2, which reads
                 the user's question, only runs inside caveman's proxy and is not measured here)
  * rtk        - `rtk pipe -f <filter>` with the matching filter (`log` where rtk has no specific
                 one), or `rtk json` / `rtk read` on a file for JSON and source code

For each result we count tokens with the same tokenizer (tiktoken o200k_base when installed,
otherwise TokenTrim's estimate) and check that the lines a developer needs are still there
("must keep": the error, the failing test, the changed line, ...).

    python3 benchmarks/compare_tools.py              # prints a table, writes benchmarks/results/
    pip install tiktoken                               # optional, for exact o200k token counts
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import tempfile  # noqa: E402

from tokentrim import originals, samples  # noqa: E402
from tokentrim.core import Config, estimate_tokens, strip_ansi, trim_text  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ESC = "\x1b"

try:
    import tiktoken
    _enc = tiktoken.get_encoding("o200k_base")
    TOKENIZER = "o200k_base (tiktoken)"

    def count(text: str) -> int:
        return len(_enc.encode(text, disallowed_special=()))
except Exception:  # tiktoken missing or encoding not downloadable
    TOKENIZER = "TokenTrim estimate (install tiktoken for exact o200k counts)"

    def count(text: str) -> int:
        return estimate_tokens(text)


def _h(i: int, n: int = 8) -> str:
    return hashlib.md5(str(i).encode()).hexdigest()[:n]


# --------------------------------------------------------------------------- #
# extra cases (on top of the UI samples)
# --------------------------------------------------------------------------- #
def source_file() -> str:
    """Dense hand-written code: a good tool should leave it (almost) alone."""
    out = ["import json", "from dataclasses import dataclass", ""]
    for i in range(40):
        out += [f"@dataclass", f"class Model{i}:", f"    id: int", f"    name: str = 'm{i}'", "",
                f"    def score(self, x: float) -> float:",
                f"        return x * {i + 1} + len(self.name)  # weight {_h(i, 4)}", ""]
    return "\n".join(f"{n + 1}\t{line}" for n, line in enumerate(out))


def git_diff() -> str:
    out = ["diff --git a/src/order.py b/src/order.py", "index 3f2a1b0..9c8d7e6 100644",
           "--- a/src/order.py", "+++ b/src/order.py"]
    for k in range(12):
        out += [f"@@ -{k * 20 + 1},7 +{k * 20 + 1},7 @@ def handler_{k}(req):",
                f"     data = req.json()", f"     user = load_user(data['user_id'])",
                f"-    total = compute(data, rate=0.{k})", f"+    total = compute(data, rate=0.{k}, rounding=True)",
                f"     log.info('order %s', data['id'])", f"     return respond(total)", ""]
    return "\n".join(out)


def stack_trace() -> str:
    out = ["Traceback (most recent call last):", '  File "app.py", line 12, in <module>', "    main()"]
    for _ in range(300):
        out += ['  File "app/tree.py", line 41, in walk', "    return walk(node.child, depth + 1)"]
    out += ['  File "app/tree.py", line 38, in walk', "    if node.value > LIMIT:",
            "RecursionError: maximum recursion depth exceeded in comparison"]
    return "\n".join(out)


def csv_rows() -> str:
    out = ["id,date,customer,amount,currency,status"]
    for i in range(400):
        out.append(f"{10000 + i},2026-11-{1 + i % 28:02d},cust_{_h(i, 6)},{(i * 37) % 900 + 10}.{i % 100:02d},"
                   f"NOK,{'refunded' if i == 250 else 'paid'}")
    return "\n".join(out)


def docker_build() -> str:
    out = []
    for step in range(1, 13):
        out.append(f"#{step + 4} [{step}/12] RUN step-{step}")
        for p in range(0, 101, 4):
            out.append(f"#{step + 4} {p / 10:.1f} downloading layer sha256:{_h(step * 100 + p, 12)} {p}%")
        out.append(f"#{step + 4} DONE {step * 1.7:.1f}s")
    out += ["#17 [12/12] RUN npm run build",
            "#17 ERROR: process \"/bin/sh -c npm run build\" did not complete successfully: exit code: 2",
            "ERROR: failed to solve: exit code: 2"]
    return "\n".join(out)


def _pods():
    for i in range(150):
        status, restarts = ("CrashLoopBackOff", 17) if i == 97 else ("Running", 0)
        yield f"api-{_h(i, 10)}-{_h(i + 7, 5)}", status, restarts, i % 50 + 1


def k8s_pods() -> str:
    out = ["NAME                                  READY   STATUS             RESTARTS   AGE"]
    for name, status, restarts, age in _pods():
        out.append(f"{name}       1/1     {status:<18} {restarts:<10} {age}d")
    return "\n".join(out)


def k8s_pods_json() -> str:
    """What `kubectl get pods -o json` returns for the same pods (rtk asks for this)."""
    items = []
    for name, status, restarts, age in _pods():
        state = ({"waiting": {"reason": "CrashLoopBackOff"}} if status != "Running"
                 else {"running": {"startedAt": "2026-11-01T00:00:00Z"}})
        items.append({"apiVersion": "v1", "kind": "Pod",
                      "metadata": {"name": name, "namespace": "default", "labels": {"app": "api"}},
                      "spec": {"containers": [{"name": "api", "image": "shop/api:1.4.2"}]},
                      "status": {"phase": "Running", "containerStatuses": [
                          {"name": "api", "ready": status == "Running", "restartCount": restarts, "state": state}]}})
    return json.dumps({"apiVersion": "v1", "kind": "List", "items": items}, indent=4)


def grep_project() -> str:
    """`grep -rn "useState" src/` in a React project."""
    out = []
    for d in ["components/checkout", "components/cart", "pages/account", "hooks"]:
        for i in range(40):
            out.append(f"/home/dev/shop/frontend/src/{d}/Item{i}.tsx:{3 + i % 9}:  const [value{i}, setValue{i}] "
                       f"= useState(null)")
    out.append("/home/dev/shop/frontend/src/hooks/useAuth.ts:12:  const [user, setUser] = useState<User | null>(null)")
    return "\n".join(out)


def java_trace() -> str:
    out = ["Exception in thread \"main\" java.lang.IllegalStateException: order 4711 has no customer"]
    for i in range(60):
        pkg = ["service.order", "service.payment", "repository.jpa", "web.controller"][i % 4]
        out.append(f"\tat com.example.shop.{pkg}.Handler{i % 7}.step{i}(Handler{i % 7}.java:{40 + i})")
    out.append("Caused by: java.sql.SQLException: null value in column \"customer_id\"")
    for i in range(30):
        out.append(f"\tat org.postgresql.jdbc.PgPreparedStatement.executeInternal{i}(PgPreparedStatement.java:{100 + i})")
    return "\n".join(out)


# rtk: what rtk does when the agent runs the real command. rtk filters commands it knows; its hook
# passes every other command through unchanged. Commands are faked with tiny scripts that print the
# case's text, so rtk runs exactly as it would on the real tool.
#   ("cmd", [argv...], exit code)  run `rtk <argv>` with a fake program on PATH
#   ("pipe", filter)               rtk pipe -f <filter> (output of a command rtk has a filter for)
#   ("file", command, suffix)      rtk <command> <file>
#   ("none",)                      no rtk filter for this command: passed through unchanged
RTK_MODE = {
    "build log (ANSI, progress)": ("cmd", ["npm", "run", "build"], 1),
    "npm install (progress lines)": ("cmd", ["pnpm", "install"], 0),
    "pytest, 3000 tests, 1 fail": ("pipe", "pytest"),
    "API JSON (pretty-printed)": ("file", "json", ".json"),
    "docker build log": ("cmd", ["docker", "build", "."], 1),
    "stack trace (recursion)": ("none",),          # python3 app.py: no rtk filter
    "kubectl get pods": ("cmd", ["kubectl", "get", "pods"], 0),
    "CSV export (400 rows)": ("file", "read", ".csv"),
    "grep -rn across a project": ("pipe", "grep"),
    "Java stack trace": ("none",),                 # java -jar app.jar: no rtk filter
    "git diff (12 hunks)": ("pipe", "git-diff"),
    "source file (dense code)": ("file", "read", ".py"),
}


# name -> (builder, strings that must survive, kind)
CASES = {
    "build log (ANSI, progress)":   (samples.build_log, ["TS2345", "src/api/client.ts:42:17", "Build failed"], "noisy"),
    "npm install (progress lines)": (samples.npm_install, ["express 4.19.2", "Done in 41.2s"], "noisy"),
    "pytest, 3000 tests, 1 fail":   (samples.test_log, ["AssertionError: assert 90 == 100", "2999 passed"], "noisy"),
    "API JSON (pretty-printed)":    (samples.api_json, ["total", "user59@example.com"], "data"),
    "docker build log":             (docker_build, ["exit code: 2", "npm run build"], "noisy"),
    "stack trace (recursion)":      (stack_trace, ["RecursionError", "line 38"], "noisy"),
    "kubectl get pods":             (k8s_pods, ["CrashLoopBackOff"], "data"),
    "CSV export (400 rows)":        (csv_rows, ["refunded", "id,date,customer"], "data"),
    "grep -rn across a project":    (grep_project, ["useAuth.ts:12", "Item39.tsx"], "noisy"),
    "Java stack trace":             (java_trace, ["order 4711 has no customer", "customer_id"], "noisy"),
    "git diff (12 hunks)":          (git_diff, ["rounding=True", "handler_11"], "code"),
    "source file (dense code)":     (source_file, ["class Model39", "weight " + _h(39, 4)], "code"),
}


# --------------------------------------------------------------------------- #
def run_tokentrim(text: str, level: str) -> "tuple[str, float]":
    t = time.perf_counter()
    out = trim_text(text, Config.from_level(level))
    return out, time.perf_counter() - t


def tokentrim_recoverable(out: str, original: str, must: "list[str]") -> bool:
    """True if every lost line is in the original saved for `tokentrim show`."""
    m = re.search(r"tokentrim show ([0-9a-f]{12})", out)
    saved = originals.load(m.group(1)) if m else None
    return saved is not None and all(x in strip_ansi(saved) for x in must)


def run_caveman(text: str, exe: str) -> "tuple[str | None, float, dict]":
    env = {**os.environ, "DO_NOT_TRACK": "1"}
    t = time.perf_counter()
    p = subprocess.run([exe, "tools", "compress"], input=text.encode(), capture_output=True, env=env, timeout=120)
    took = time.perf_counter() - t
    meta = {}
    for line in p.stderr.decode(errors="replace").splitlines():
        if line.startswith("{"):
            try:
                meta = json.loads(line)
            except ValueError:
                pass
    return (p.stdout.decode(errors="replace") if p.returncode == 0 else None), took, meta


def run_rtk(text: str, case: str, exe: str) -> "tuple[str | None, float, dict]":
    mode = RTK_MODE.get(case, ("none",))
    d = tempfile.mkdtemp(prefix="rtk-bench-")
    env = {**os.environ}
    t = time.perf_counter()
    if mode[0] == "none":
        return text, 0.0, {"recoverable": False, "rtk_filter": "none (passed through)"}
    if mode[0] == "pipe":
        p = subprocess.run([exe, "pipe", "-f", mode[1]], input=text.encode(), capture_output=True, timeout=120)
    elif mode[0] == "file":
        # source code is passed without the line-number column the benchmark case adds
        body = "\n".join(l.split("\t", 1)[-1] for l in text.split("\n")) if mode[1] == "read" else text
        path = os.path.join(d, "input" + mode[2])
        with open(path, "w") as f:
            f.write(body)
        p = subprocess.run([exe, mode[1], path], capture_output=True, timeout=120, cwd=d)
    else:  # fake the real program
        argv, code = mode[1], mode[2]
        with open(os.path.join(d, "output.txt"), "w") as f:
            f.write(text + "\n")
        with open(os.path.join(d, "output.json"), "w") as f:  # for commands rtk runs with `-o json`
            f.write(k8s_pods_json() if argv[0] == "kubectl" else "{}")
        bindir = os.path.join(d, "bin")
        os.makedirs(bindir)
        if argv[0] == "npm":  # real npm, with a build script that prints the log
            with open(os.path.join(d, "package.json"), "w") as f:
                json.dump({"name": "webapp", "version": "2.4.0",
                           "scripts": {"build": f"cat output.txt; exit {code}"}}, f)
        else:
            fake = os.path.join(bindir, argv[0])
            with open(fake, "w") as f:
                f.write(f"#!/bin/sh\ncase \"$*\" in *'-o json'*) cat '{d}/output.json';; *) cat '{d}/output.txt';; esac\n"
                        f"exit {code}\n")
            os.chmod(fake, 0o755)
        env["PATH"] = bindir + os.pathsep + env["PATH"]
        p = subprocess.run([exe, *argv], capture_output=True, timeout=120, cwd=d, env=env)
    took = time.perf_counter() - t
    out = p.stdout.decode(errors="replace")
    label = " ".join(mode[1]) if mode[0] == "cmd" else " ".join(str(x) for x in mode[:2])
    return out, took, {"recoverable": "rtk recall" in out, "rtk_filter": label}


def kept(text: str, must: "list[str]") -> "list[str]":
    plain = strip_ansi(text)
    return [m for m in must if m not in plain]


def main() -> int:
    originals.enable(tempfile.mkdtemp(prefix="tokentrim-bench-"))
    exe = shutil.which("caveman")
    rtk = shutil.which("rtk")
    tools = (["tokentrim safe", "tokentrim balanced", "tokentrim aggressive"] + (["caveman"] if exe else [])
             + (["rtk"] if rtk else []))
    if not exe or not rtk:
        print("caveman and/or rtk not found on PATH: those columns are skipped", file=sys.stderr)

    rows, totals = [], {t: [0, 0, 0] for t in tools}  # tokens after, signal lost, cases
    raw_total = 0
    for name, (build, must, kind) in CASES.items():
        text = build()
        before = count(text)
        raw_total += before
        row = {"case": name, "kind": kind, "before": before, "results": {}}
        for tool in tools:
            if tool == "caveman":
                out, took, meta = run_caveman(text, exe)
                extra = {"recoverable": bool(meta.get("recovery_handle")), "caveman_type": meta.get("content_type")}
            elif tool == "rtk":
                out, took, extra = run_rtk(text, name, rtk)
            else:
                out, took = run_tokentrim(text, tool.split()[1])
                extra = {"recoverable": tokentrim_recoverable(out, text, must)}
            if out is None:
                row["results"][tool] = {"error": True}
                continue
            after = count(out)
            lost = kept(out, must)
            row["results"][tool] = {"after": after, "saved_pct": 100 * (before - after) / before,
                                    "lost": lost, "ms": round(took * 1000, 1), **extra}
            totals[tool][0] += after
            totals[tool][1] += len(lost)
            totals[tool][2] += 1
        rows.append(row)

    # ---- table ----
    head = "| Case | Tokens before | " + " | ".join(tools) + " |"
    lines = [f"Tokenizer: {TOKENIZER}. Cells: tokens after (% saved). ⚠ = an important line is gone; "
             "↩ = hidden from the model but the agent can fetch it back (tokentrim show / caveman retrieve).", "",
             head, "|" + "---|" * (len(tools) + 2)]
    for r in rows:
        cells = []
        for tool in tools:
            res = r["results"][tool]
            if res.get("error"):
                cells.append("error")
                continue
            sign = "↩ hidden, recoverable:" if res["recoverable"] else "⚠ lost:"
            flag = f" {sign} " + ", ".join(f"`{x}`" for x in res["lost"]) if res["lost"] else ""
            cells.append(f"{res['after']:,} ({res['saved_pct']:.0f}%){flag}")
        lines.append(f"| {r['case']} | {r['before']:,} | " + " | ".join(cells) + " |")
    tot = []
    for tool in tools:
        after = totals[tool][0]
        lost = sum(len(r["results"][tool].get("lost", [])) > 0 and not r["results"][tool].get("recoverable")
                   for r in rows)
        hidden = sum(len(r["results"][tool].get("lost", [])) > 0 and r["results"][tool].get("recoverable")
                     for r in rows)
        tot.append(f"**{after:,} ({100 * (raw_total - after) / raw_total:.0f}%)**, {lost} lost, {hidden} recoverable")
    lines.append(f"| **Total** | **{raw_total:,}** | " + " | ".join(tot) + " |")
    table = "\n".join(lines)
    print(table)

    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    with open(os.path.join(HERE, "results", "caveman-offline.json"), "w") as f:
        json.dump({"tokenizer": TOKENIZER, "cases": rows}, f, indent=2)
    with open(os.path.join(HERE, "results", "caveman-offline.md"), "w") as f:
        f.write("# Offline comparison: TokenTrim vs caveman vs rtk\n\nGenerated by `benchmarks/compare_tools.py`.\n\n"
                + table + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
