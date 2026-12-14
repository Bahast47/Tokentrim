"""Wrap any MCP server (stdio) and trim its tool results before the agent sees them.

    tokentrim mcp -- npx -y @modelcontextprotocol/server-github
    tokentrim mcp -l aggressive -- python3 my_server.py

In the agent's MCP config, put `tokentrim mcp --` in front of the server's command. Every message
passes through unchanged except the result of a `tools/call`, whose text content is trimmed with
the same rules as the proxy (saved settings by default). Results of file-reading tools are never
changed, and anything a lossy rule cuts is saved for `tokentrim show`.

Why next to the proxy: it works where you cannot change the API address (desktop apps, subscription
logins), and results get small before the agent's own size limit, so the agent reads them directly
instead of saving them to a file and searching it.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading

from .core import Config, estimate_tokens, trim_text
from .messages import FILE_TOOL_RE


class Wrapper:
    def __init__(self, command: "list[str]", cfg_source, log=sys.stderr):
        self.command = command
        self.cfg_source = cfg_source  # Config or LiveConfig
        self.log = log
        self.pending: "dict[str, str]" = {}  # request id -> tool name
        self.lock = threading.Lock()
        self.saved = 0

    def cfg(self) -> Config:
        return self.cfg_source.get() if hasattr(self.cfg_source, "get") else self.cfg_source

    # client -> server
    def note_request(self, line: str) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            return
        for m in msg if isinstance(msg, list) else [msg]:
            if isinstance(m, dict) and m.get("method") == "tools/call" and "id" in m:
                with self.lock:
                    self.pending[json.dumps(m["id"])] = str((m.get("params") or {}).get("name", ""))

    # server -> client
    def rewrite_response(self, line: str) -> str:
        try:
            msg = json.loads(line)
        except ValueError:
            return line
        changed = False
        for m in msg if isinstance(msg, list) else [msg]:
            if not isinstance(m, dict) or "id" not in m:
                continue
            with self.lock:
                tool = self.pending.pop(json.dumps(m["id"]), None)
            result = m.get("result")
            if tool is None or not isinstance(result, dict) or not isinstance(result.get("content"), list):
                continue
            lossy = not FILE_TOOL_RE.search(tool)
            for item in result["content"]:
                if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                    before = item["text"]
                    after = trim_text(before, self.cfg(), lossy=lossy)
                    if after != before:
                        item["text"] = after
                        changed = True
                        saved = estimate_tokens(before) - estimate_tokens(after)
                        self.saved += saved
                        self.log.write(f"[tokentrim mcp] {tool}: ~{estimate_tokens(before):,} -> "
                                       f"~{estimate_tokens(after):,} tokens (session: -{self.saved:,})\n")
                        self.log.flush()
        return json.dumps(msg, ensure_ascii=False) if changed else line

    def run(self, stdin=None, stdout=None) -> int:
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
        proc = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=None,
                                text=True, encoding="utf-8", errors="replace", bufsize=1)

        def pump_in():
            try:
                for line in stdin:
                    self.note_request(line)
                    proc.stdin.write(line)
                    proc.stdin.flush()
            except (BrokenPipeError, ValueError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        threading.Thread(target=pump_in, daemon=True).start()
        with proc.stdout:
            for line in proc.stdout:
                out = self.rewrite_response(line.rstrip("\n"))
                stdout.write(out + "\n")
                stdout.flush()
        return proc.wait()
