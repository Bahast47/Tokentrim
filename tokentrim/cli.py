"""tokentrim command line interface."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

from . import __version__
from .core import LEVELS, Config, estimate_tokens, trim_text
from .messages import trim_request


def _read(path):
    if path in (None, "-"):
        return sys.stdin.read()
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def _cfg(args) -> Config:
    return Config.from_level(args.level, max_tool_tokens=getattr(args, "max_tokens", None))


def _report(before: int, after: int) -> None:
    pct = 100.0 * (before - after) / before if before else 0.0
    sys.stderr.write(f"[tokentrim] ~{before:,} -> ~{after:,} tokens (-{pct:.1f}%)\n")


def cmd_trim(args) -> int:
    text = _read(args.file)
    out = trim_text(text, _cfg(args))
    sys.stdout.write(out + ("\n" if out and not out.endswith("\n") else ""))
    if not args.quiet:
        _report(estimate_tokens(text), estimate_tokens(out))
    return 0


def cmd_run(args) -> int:
    if not args.command:
        sys.stderr.write("usage: tokentrim run -- <command> [args...]\n")
        return 2
    cmd = args.command[1:] if args.command[0] == "--" else args.command
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    text = proc.stdout.decode("utf-8", errors="replace")
    out = trim_text(text, _cfg(args))
    sys.stdout.write(out + ("\n" if out and not out.endswith("\n") else ""))
    if proc.returncode:
        sys.stdout.write(f"[exit code {proc.returncode}]\n")
    return proc.returncode


def cmd_messages(args) -> int:
    body = json.loads(_read(args.file))
    if isinstance(body, list):
        body = {"messages": body}
    res = trim_request(body, _cfg(args))
    json.dump(res.body, sys.stdout, ensure_ascii=False, indent=None if args.compact else 2)
    sys.stdout.write("\n")
    if not args.quiet:
        _report(res.tokens_before, res.tokens_after)
        sys.stderr.write(f"[tokentrim] {res.tool_results_trimmed} tool results trimmed, "
                         f"{res.duplicates_removed} duplicates removed\n")
    return 0


def cmd_count(args) -> int:
    print(estimate_tokens(_read(args.file)))
    return 0


def cmd_proxy(args) -> int:
    from .proxy import serve
    serve(args.upstream, args.port, _cfg(args), host=args.host, verbose=args.verbose)
    return 0


def cmd_stats(args) -> int:
    from .proxy import STATS_FILE
    if not os.path.exists(STATS_FILE):
        print("no stats yet (run the proxy first)")
        return 0
    n = before = after = 0
    with open(STATS_FILE) as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            n += 1
            before += r["before"]
            after += r["after"]
    pct = 100.0 * (before - after) / before if before else 0.0
    print(f"requests: {n:,}\ninput tokens before: ~{before:,}\ninput tokens after:  ~{after:,}\n"
          f"saved: ~{before - after:,} ({pct:.1f}%)")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="tokentrim", description="Cut LLM agent token usage without losing signal.")
    p.add_argument("--version", action="version", version=f"tokentrim {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, default_level="balanced"):
        sp.add_argument("-l", "--level", choices=LEVELS, default=default_level,
                        help=f"safe = lossless-ish, balanced = + caps huge outputs, aggressive = + shrinks old history "
                             f"(default: {default_level})")
        sp.add_argument("-m", "--max-tokens", type=int, help="cap per tool output (overrides level default)")
        sp.add_argument("-q", "--quiet", action="store_true", help="no stats on stderr")

    sp = sub.add_parser("trim", help="trim text from a file or stdin (e.g. `make 2>&1 | tokentrim trim`)")
    sp.add_argument("file", nargs="?")
    common(sp)
    sp.set_defaults(func=cmd_trim)

    sp = sub.add_parser("run", help="run a command and print its trimmed output (keeps exit code)")
    sp.add_argument("command", nargs=argparse.REMAINDER)
    common(sp)
    sp.set_defaults(func=cmd_run)

    sp = sub.add_parser("messages", help="trim an API request body / message list (JSON)")
    sp.add_argument("file", nargs="?")
    sp.add_argument("--compact", action="store_true")
    common(sp)
    sp.set_defaults(func=cmd_messages)

    sp = sub.add_parser("count", help="estimate tokens in a file or stdin")
    sp.add_argument("file", nargs="?")
    sp.set_defaults(func=cmd_count)

    sp = sub.add_parser("proxy", help="run a local proxy that trims every request your agent sends")
    sp.add_argument("--upstream", default="https://api.anthropic.com")
    sp.add_argument("--port", type=int, default=8787)
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("-v", "--verbose", action="store_true")
    common(sp)
    sp.set_defaults(func=cmd_proxy)

    sp = sub.add_parser("stats", help="show total savings recorded by the proxy")
    sp.set_defaults(func=cmd_stats)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except BrokenPipeError:
        return 0
