"""tokentrim command line interface."""
from __future__ import annotations

import argparse
import json
import os
import re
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


def _no_originals(args) -> bool:
    return bool(getattr(args, "no_originals", False)) or os.environ.get("TOKENTRIM_NO_ORIGINALS", "") not in ("", "0")


def _enable_originals(args=None) -> "str | None":
    """Turn on saving cut text to ~/.tokentrim/originals (owner-only), unless the user opted out."""
    from . import originals, security
    from .settings import HOME
    security.private_dir(HOME)
    security.harden_tree(HOME)  # data from older versions was world-readable
    if args is not None and _no_originals(args):
        originals.disable()
        return None
    directory = os.path.join(HOME, "originals")
    originals.enable(directory)
    return directory


def _cfg(args) -> Config:
    return Config.from_level(args.level, max_tool_tokens=getattr(args, "max_tokens", None),
                             keep_originals=not _no_originals(args))


def _report(before: int, after: int) -> None:
    pct = 100.0 * (before - after) / before if before else 0.0
    sys.stderr.write(f"[tokentrim] ~{before:,} -> ~{after:,} tokens (-{pct:.1f}%)\n")


def cmd_trim(args) -> int:
    _enable_originals(args)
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
    _enable_originals(args)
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
    from .settings import LiveConfig
    extra = {"reply_style": args.reply_style} if args.reply_style else {}
    if _no_originals(args):
        extra["keep_originals"] = False
    if args.level is None and args.max_tokens is None:
        cfg = LiveConfig(Config.from_level("balanced"), **extra)  # follows settings saved in `tokentrim ui`
    else:
        cfg = Config.from_level(args.level or "balanced", max_tool_tokens=args.max_tokens, **extra)
    from .providers import client_hint, resolve_upstream
    try:
        upstream = resolve_upstream(args.upstream)
    except ValueError as e:
        sys.stderr.write(f"tokentrim: {e}\n")
        return 2
    from . import originals, security
    problem = security.check_bind(args.host, args.allow_remote)
    if problem:
        sys.stderr.write(f"tokentrim: {problem}\n")
        return 2
    directory = _enable_originals(args)
    if directory:
        removed = originals.prune(directory, args.keep_days)
        if removed:
            sys.stderr.write(f"[tokentrim] removed {removed} saved originals older than {args.keep_days:g} days\n")
    else:
        sys.stderr.write("[tokentrim] originals off: nothing is written to disk; only the size cap cuts text\n")
    hint = client_hint(args.upstream, args.port)
    if hint:
        sys.stderr.write(f"[tokentrim] point your agent at the proxy: {hint}\n")
    serve(upstream, args.port, cfg, host=args.host, verbose=args.verbose, cache_dir=args.cache,
          allow_remote=args.allow_remote, exact_count=args.exact_count)
    return 0


def cmd_show(args) -> int:
    from . import originals
    from .settings import HOME
    text = originals.load(args.id, os.path.join(HOME, "originals"))
    if text is None:
        sys.stderr.write(f"tokentrim: no saved output with id {args.id!r} (originals are kept for 14 days)\n")
        return 1
    try:
        out = originals.render(args.id, text, args.lines, args.grep, args.context)
    except (ValueError, re.error) as e:
        sys.stderr.write(f"tokentrim: {e}\n")
        return 2
    sys.stdout.write(out + "\n")
    return 0


def cmd_mcp(args) -> int:
    from .mcpwrap import Wrapper
    from .settings import LiveConfig
    command = args.command[1:] if args.command and args.command[0] == "--" else args.command
    if not command:
        sys.stderr.write("usage: tokentrim mcp [-l LEVEL] -- <mcp server command> [args...]\n")
        return 2
    _enable_originals(args)
    extra = {"keep_originals": False} if _no_originals(args) else {}
    if args.level is None and args.max_tokens is None:
        cfg = LiveConfig(Config.from_level("balanced"), **extra)  # follows settings saved in `tokentrim ui`
    else:
        cfg = Config.from_level(args.level or "balanced", max_tool_tokens=args.max_tokens, **extra)
    return Wrapper(command, cfg).run()


def cmd_mcp_server(args) -> int:
    from .mcpserver import TOOLS, main as serve_mcp
    tools = [t.strip() for t in args.tools.split(",") if t.strip()]
    bad = [t for t in tools if t not in TOOLS]
    if bad or not tools:
        sys.stderr.write(f"tokentrim: --tools must be a comma-separated list of: {', '.join(TOOLS)}\n")
        return 2
    return serve_mcp(tools)


def cmd_setup(args) -> int:
    from .agents import setup
    agents = [a.strip() for a in args.agents.split(",") if a.strip()]
    bad = [a for a in agents if a not in ("claude", "opencode")]
    if bad or not agents:
        sys.stderr.write("tokentrim: --agents must be a comma-separated list of: claude, opencode\n")
        return 2
    lines = setup(agents, dry_run=args.dry_run)
    print("\n".join(lines))
    return 1 if any("FAILED" in line for line in lines) else 0


def cmd_ui(args) -> int:
    from .ui import serve
    try:
        serve(args.port, args.host, open_browser=not args.no_browser, allow_remote=args.allow_remote)
    except ValueError as e:
        sys.stderr.write(f"tokentrim: {e}\n")
        return 2
    return 0


def _net(saved: int, pct: float, approx: str = "") -> str:
    """'saved: 1,627 (0.8%)', or 'added: 1,793 (0.6%)' when trimming made requests bigger overall."""
    word = "saved" if saved >= 0 else "added"
    return f"{word}: {approx}{abs(saved):,} ({abs(pct):.1f}%)"


def cmd_stats(args) -> int:
    from .settings import read_stats
    s = read_stats()
    if not s["requests"]:
        print("no stats yet (run the proxy first)")
        return 0
    print(f"requests: {s['requests']:,}\n\nTrimming (estimated):\n  input tokens before: ~{s['before']:,}\n"
          f"  input tokens after:  ~{s['after']:,}\n  {_net(s['saved'], s['percent'], '~')}")
    e = s["exact"]
    if e["requests"]:
        methods = ", ".join(f"{m} ×{n:,}" for m, n in e["methods"].items())
        print(f"\nTrimming (exact, {e['requests']:,} requests: {methods}):\n"
              f"  input tokens before: {e['before']:,}\n  input tokens after:  {e['after']:,}\n"
              f"  {_net(e['saved'], e['percent'])}")
        w = e["saved_full_price"]
        print(f"  {'cost' if w < 0 else 'worth'}: {abs(w):,} full-price input tokens "
              f"(cache discounts applied; × your price per input token = money {'lost' if w < 0 else 'saved'})")
    if s["requests_with_usage"]:
        u = s["usage"]
        print(f"\nReal usage reported by the API ({s['requests_with_usage']:,} requests):\n"
              f"  input (full price):  {u['input']:,}\n  cache reads:         {u['cache_read']:,}\n"
              f"  cache writes:        {u['cache_write']:,}\n  output:              {u['output']:,}\n"
              f"  cache hit rate:      {s['cache_hit_rate']:.1f}%")
    if s["local_cache_hits"]:
        print(f"\nlocal response cache hits: {s['local_cache_hits']:,} (no API call)")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="tokentrim", description="Cut LLM agent token usage without losing signal.")
    p.add_argument("--version", action="version", version=f"tokentrim {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, default_level="balanced"):
        sp.add_argument("-l", "--level", choices=LEVELS, default=default_level,
                        help="safe = lossless-ish, balanced = + caps huge outputs, aggressive = + shrinks old history "
                             + (f"(default: {default_level})" if default_level else
                                "(default: settings saved in `tokentrim ui`, else balanced)"))
        sp.add_argument("-m", "--max-tokens", type=int, help="cap per tool output (overrides level default)")
        sp.add_argument("-q", "--quiet", action="store_true", help="no stats on stderr")
        sp.add_argument("--no-originals", action="store_true",
                        help="never save cut output to disk (also: TOKENTRIM_NO_ORIGINALS=1). "
                             "Lossy rules that need it are skipped; only the size cap still cuts")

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
    sp.add_argument("--upstream", default="anthropic",
                    help="provider name (anthropic, openai, gemini, openrouter, groq, deepseek, mistral, xai, "
                         "together, ollama, lmstudio) or any base URL (default: anthropic)")
    sp.add_argument("--port", type=int, default=8770)
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--allow-remote", action="store_true",
                    help="allow --host to be a network address (no login: anyone who can reach it can use it)")
    sp.add_argument("--exact-count", action="store_true",
                    help="measure exact savings after each response: Anthropic/Gemini free count endpoints "
                         "(with your key), OpenAI via tiktoken o200k")
    sp.add_argument("--keep-days", type=float, default=14, help="delete saved originals older than this (default 14)")
    sp.add_argument("-v", "--verbose", action="store_true")
    sp.add_argument("--reply-style", choices=["off", "terse"],
                    help="terse: ask the model for short answers (a short instruction added to the system prompt)")
    sp.add_argument("--cache", metavar="DIR",
                    help="local response cache for benchmarks/tests: identical requests are answered from DIR")
    common(sp, default_level=None)
    sp.set_defaults(func=cmd_proxy)

    sp = sub.add_parser("mcp", help="wrap an MCP server and trim its tool results (tokentrim mcp -- <server cmd>)")
    sp.add_argument("command", nargs=argparse.REMAINDER)
    common(sp, default_level=None)
    sp.set_defaults(func=cmd_mcp)

    sp = sub.add_parser("mcp-server", help="TokenTrim's own MCP server (tools: tokentrim_show, tokentrim_stats)")
    sp.add_argument("--tools", default="show,stats",
                    help="which tools to offer (default: show,stats). Each tool adds its description to every request")
    sp.set_defaults(func=cmd_mcp_server)

    sp = sub.add_parser("setup", help="add TokenTrim's MCP server to Claude Code and OpenCode (run once after install)")
    sp.add_argument("--agents", default="claude,opencode", help="which agents (default: claude,opencode)")
    sp.add_argument("--dry-run", action="store_true", help="only print what would change")
    sp.set_defaults(func=cmd_setup)

    sp = sub.add_parser("show", help="print a full tool output that TokenTrim shortened (ID from the note)")
    sp.add_argument("id")
    sp.add_argument("--lines", metavar="A-B", help="only these lines, e.g. 120-200")
    sp.add_argument("--grep", metavar="PATTERN", help="only lines matching this regex (case-insensitive)")
    sp.add_argument("-C", "--context", type=int, default=0, help="lines of context around --grep matches")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("ui", help="open the settings & savings overview in your browser")
    sp.add_argument("--port", type=int, default=8790)
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--allow-remote", action="store_true", help="allow --host to be a network address")
    sp.add_argument("--no-browser", action="store_true")
    sp.set_defaults(func=cmd_ui)

    sp = sub.add_parser("stats", help="show total savings recorded by the proxy")
    sp.set_defaults(func=cmd_stats)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except BrokenPipeError:
        return 0
