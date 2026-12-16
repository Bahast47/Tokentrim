"""Wrap any MCP server (stdio) and trim its tool results before the agent sees them.

    tokentrim mcp -- npx -y @modelcontextprotocol/server-github
    tokentrim mcp -l aggressive -- python3 my_server.py

In the agent's MCP config, put `tokentrim mcp --` in front of the server's command. Every message
passes through unchanged except:
  * the result of a `tools/call`, whose text content is trimmed with the same rules as the proxy
    (saved settings by default). Results of file-reading tools are never changed.
  * the `tools/list` result, which gets one extra tool, `tokentrim_show`. Anything a lossy rule cuts
    is saved, and the note in the trimmed result points to this tool, so an agent without a shell
    (common for MCP-only setups) can still get the full output back. Calls to `tokentrim_show` are
    answered by the wrapper itself and never reach the server.

Why next to the proxy: it works where you cannot change the API address (desktop apps, subscription
logins), and results get small before the agent's own size limit, so the agent reads them directly
instead of saving them to a file and searching it.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading

from . import originals
from .core import Config, estimate_tokens, trim_text
from .messages import FILE_TOOL_RE

SHOW_TOOL = "tokentrim_show"
SHOW_SPEC = {
    "name": SHOW_TOOL,
    "description": ("Get back the full text of a tool result that TokenTrim shortened. Use the id from the "
                    "'[tokentrim cut this output ...]' note. Optional: lines ('120-200') or grep (regex) for a part."),
    "inputSchema": {"type": "object", "properties": {
        "id": {"type": "string", "description": "12-character id from the note"},
        "lines": {"type": "string", "description": "line range, e.g. 120-200"},
        "grep": {"type": "string", "description": "only lines matching this regex (case-insensitive)"}},
        "required": ["id"]},
}
_SHELL_NOTE = re.compile(r"`tokentrim show ([0-9a-f]{12})` \(--lines A-B, --grep TEXT\)")


def answer_show(msg: dict, log=sys.stderr) -> dict:
    """JSON-RPC reply to a tokentrim_show tools/call (used by the wrapper and by `tokentrim mcp-server`)."""
    args = (msg.get("params") or {}).get("arguments") or {}
    oid = str(args.get("id", "")).strip().strip("`")
    text = originals.load(oid)
    if text is None:
        body, err = f"no saved output with id {oid!r} (originals are kept for 14 days)", True
    else:
        try:
            body, err = originals.render(oid, text, args.get("lines") or None, args.get("grep") or None), False
        except (ValueError, re.error) as e:
            body, err = f"tokentrim: {e}", True
    log.write(f"[tokentrim mcp] {SHOW_TOOL} {oid}{' (not found)' if text is None else ''}\n")
    log.flush()
    return {"jsonrpc": "2.0", "id": msg["id"], "result": {"content": [{"type": "text", "text": body}], "isError": err}}


class Wrapper:
    def __init__(self, command: "list[str]", cfg_source, log=sys.stderr, show_tool: bool = True):
        self.command = command
        self.cfg_source = cfg_source  # Config or LiveConfig
        self.log = log
        self.show_tool = show_tool
        self.pending: "dict[str, str]" = {}  # request id -> tool name ("" = tools/list)
        self.lock = threading.Lock()
        self.out_lock = threading.Lock()
        self.saved = 0
        self.shows = 0

    def cfg(self) -> Config:
        cfg = self.cfg_source.get() if hasattr(self.cfg_source, "get") else self.cfg_source
        if not cfg.keep_originals:  # cut text could not be fetched back: only keep the size cap
            from .messages import without_recoverable_cuts
            cfg = without_recoverable_cuts(cfg)
        return cfg

    # client -> server. Returns the line to forward, or None when the wrapper answered it itself.
    def note_request(self, line: str, reply=None) -> "str | None":
        try:
            msg = json.loads(line)
        except ValueError:
            return line
        if isinstance(msg, dict) and self.show_tool and msg.get("method") == "tools/call" \
                and (msg.get("params") or {}).get("name") == SHOW_TOOL and "id" in msg:
            if reply:
                reply(json.dumps(self.answer_show(msg), ensure_ascii=False))
            return None
        for m in msg if isinstance(msg, list) else [msg]:
            if isinstance(m, dict) and "id" in m and m.get("method") in ("tools/call", "tools/list"):
                with self.lock:
                    self.pending[json.dumps(m["id"])] = (str((m.get("params") or {}).get("name", ""))
                                                         if m["method"] == "tools/call" else "")
        return line

    def answer_show(self, msg: dict) -> dict:
        self.shows += 1
        return answer_show(msg, self.log)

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
            if tool == "" and isinstance(result, dict) and isinstance(result.get("tools"), list):
                if self.show_tool and not any(isinstance(t, dict) and t.get("name") == SHOW_TOOL
                                              for t in result["tools"]):
                    result["tools"].append(SHOW_SPEC)
                    changed = True
                continue
            if not tool or not isinstance(result, dict) or not isinstance(result.get("content"), list):
                continue
            lossy = not FILE_TOOL_RE.search(tool)
            for item in result["content"]:
                if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                    before = item["text"]
                    after = trim_text(before, self.cfg(), lossy=lossy)
                    if self.show_tool:
                        after = _SHELL_NOTE.sub(lambda mo: f"call the {SHOW_TOOL} tool with id {mo.group(1)} "
                                                           "(optional lines / grep)", after)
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

        def write(line: str) -> None:
            with self.out_lock:
                stdout.write(line + "\n")
                stdout.flush()

        def pump_in():
            try:
                for line in stdin:
                    fwd = self.note_request(line.rstrip("\n"), reply=write)
                    if fwd is not None:
                        proc.stdin.write(fwd + "\n")
                        proc.stdin.flush()
            except (BrokenPipeError, ValueError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        reader = threading.Thread(target=pump_in, daemon=True)
        reader.start()
        with proc.stdout:
            for line in proc.stdout:
                write(self.rewrite_response(line.rstrip("\n")))
        code = proc.wait()
        reader.join(timeout=1)  # replies the wrapper wrote itself after the server closed
        return code
