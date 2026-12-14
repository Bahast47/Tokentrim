"""A tiny MCP server (stdio, standard library only) for the agent benchmark.

Its tools return full, unfiltered output, like many real MCP tools (CI, log, database and
issue-tracker servers). The model cannot add `| tail` or `grep` to a tool call, so whatever
the tool returns goes into the conversation. That is where a proxy like TokenTrim can help.

    python3 mcp_bench_server.py <task directory>

Tools:
  run_tests     python3 -m unittest discover -v   (every test, one line each)
  run_build     python3 build.py                  (full build log)
  get_logs      the last 1000 lines of logs/<service>.log
  query_orders  data/orders.json, pretty-printed, optionally filtered by status
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ".")
LOG_LINES = 1000

TOOLS = [
    {"name": "run_tests", "description": "Run the project's unit tests (verbose) and return the full output.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "run_build", "description": "Run the project's build (build.py) and return the full build log.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_logs", "description": f"Return the last {LOG_LINES} lines of a service log (logs/<service>.log).",
     "inputSchema": {"type": "object", "properties": {"service": {"type": "string",
                                                                  "description": "e.g. app, nginx_access, worker"}},
                     "required": ["service"]}},
    {"name": "query_orders", "description": "Return orders from the order database as JSON. "
                                            "Optional filter: status (paid, refunded, failed).",
     "inputSchema": {"type": "object", "properties": {"status": {"type": "string"}}}},
]


def _run(*cmd: str) -> str:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    p = subprocess.run([sys.executable, "-B", *cmd], cwd=ROOT, capture_output=True, text=True, timeout=300, env=env)
    return (p.stdout + p.stderr).rstrip() + f"\n[exit code {p.returncode}]"


def call(name: str, args: dict) -> str:
    if name == "run_tests":
        return _run("-m", "unittest", "discover", "-v")
    if name == "run_build":
        return _run("build.py")
    if name == "get_logs":
        service = os.path.basename(str(args.get("service", "")))
        path = os.path.join(ROOT, "logs", service + ".log")
        if not os.path.exists(path):
            names = sorted(f[:-4] for f in os.listdir(os.path.join(ROOT, "logs")) if f.endswith(".log"))
            return f"unknown service {service!r}; available: {', '.join(names)}"
        with open(path) as f:
            return "".join(f.readlines()[-LOG_LINES:])
    if name == "query_orders":
        with open(os.path.join(ROOT, "data", "orders.json")) as f:
            orders = json.load(f)
        status = args.get("status")
        if status:
            orders = [o for o in orders if o.get("status") == status]
        return json.dumps({"count": len(orders), "orders": orders}, indent=2)
    raise ValueError(f"unknown tool {name}")


def handle(msg: dict) -> "dict | None":
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:  # notification (e.g. notifications/initialized): no reply
        return None
    if method == "initialize":
        result = {"protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2025-06-18"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "bench-tools", "version": "1.0"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        p = msg.get("params") or {}
        try:
            result = {"content": [{"type": "text", "text": call(p.get("name"), p.get("arguments") or {})}],
                      "isError": False}
        except Exception as e:  # report tool errors to the model, never crash the server
            result = {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> None:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            reply = handle(json.loads(line))
        except ValueError:
            continue
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
