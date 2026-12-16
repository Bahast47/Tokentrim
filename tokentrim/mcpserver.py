"""TokenTrim as its own MCP server (stdio), so it shows up in the agent's MCP list.

    tokentrim mcp-server                 # tools: tokentrim_show, tokentrim_stats
    tokentrim mcp-server --tools show    # only tokentrim_show (smallest per-request cost)

Tools:
  * tokentrim_show:  get back the full text of a tool output TokenTrim shortened (same as `tokentrim show`),
                     for agents that have no shell.
  * tokentrim_stats: how much TokenTrim has saved (same numbers as `tokentrim stats`).

Every tool's name, description and schema is sent to the model with *every* request, so the
descriptions are kept short. Measure the cost with `tokentrim proxy --exact-count`.
"""
from __future__ import annotations

import json
import os
import sys

from . import __version__, originals
from .mcpwrap import SHOW_SPEC, SHOW_TOOL, answer_show

STATS_TOOL = "tokentrim_stats"
STATS_SPEC = {
    "name": STATS_TOOL,
    "description": "Tokens TokenTrim has saved so far (proxy statistics).",
    "inputSchema": {"type": "object", "properties": {}},
}
TOOLS = {"show": SHOW_SPEC, "stats": STATS_SPEC}
PROTOCOL = "2025-06-18"


def stats_text() -> str:
    from .settings import read_stats
    s = read_stats()
    if not s["requests"]:
        return "No proxy statistics yet (start `tokentrim proxy`)."
    lines = [f"Requests through the proxy: {s['requests']:,}"]
    e = s["exact"]
    if e["requests"]:
        word = "saved" if e["saved"] >= 0 else "added"
        lines.append(f"Exact ({e['requests']:,} requests): {e['before']:,} -> {e['after']:,} input tokens, "
                     f"{word} {abs(e['saved']):,} ({abs(e['percent']):.1f}%); after cache discounts that "
                     f"{'saved' if e['saved_full_price'] >= 0 else 'cost'} {abs(e['saved_full_price']):,} "
                     f"full-price input tokens")
    word = "saved" if s["saved"] >= 0 else "added"
    lines.append(f"Estimated (all requests): {word} ~{abs(s['saved']):,} input tokens ({abs(s['percent']):.1f}%)")
    if s["requests_with_usage"]:
        lines.append(f"Prompt cache hit rate: {s['cache_hit_rate']:.1f}%")
    return "\n".join(lines)


class Server:
    def __init__(self, tools: "list[str]", log=sys.stderr):
        self.specs = [TOOLS[t] for t in tools]
        self.log = log

    def handle(self, msg: dict) -> "dict | None":
        """Answer one JSON-RPC message (None for notifications)."""
        method, mid = msg.get("method"), msg.get("id")
        if "id" not in msg:  # notification (e.g. notifications/initialized): no reply
            return None
        if method == "initialize":
            client = (msg.get("params") or {}).get("protocolVersion")
            result = {"protocolVersion": client if isinstance(client, str) else PROTOCOL,
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "tokentrim", "version": __version__}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": self.specs}
        elif method == "tools/call":
            name = (msg.get("params") or {}).get("name")
            if name == SHOW_TOOL and SHOW_SPEC in self.specs:
                return answer_show(msg, self.log)
            if name == STATS_TOOL and STATS_SPEC in self.specs:
                result = {"content": [{"type": "text", "text": stats_text()}], "isError": False}
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"unknown tool: {name}"}}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def run(self, stdin=None, stdout=None) -> int:
        stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
            else:
                batch = msg if isinstance(msg, list) else [msg]
                replies = [r for r in (self.handle(m) for m in batch if isinstance(m, dict)) if r]
                if not replies:
                    continue
                reply = replies if isinstance(msg, list) else replies[0]
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()
        return 0


def main(tools: "list[str]") -> int:
    from .settings import HOME
    directory = os.path.join(HOME, "originals")
    if os.path.isdir(directory):
        originals.enable(directory)  # read-only use: load() needs the directory
    return Server(tools).run()
