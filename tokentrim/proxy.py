"""Local HTTP proxy that trims LLM requests before forwarding them upstream.

    tokentrim proxy --upstream https://api.anthropic.com --port 8787
    export ANTHROPIC_BASE_URL=http://127.0.0.1:8787

Responses (including SSE streams) are passed through untouched.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .core import Config
from .messages import trim_request

STATS_FILE = os.path.expanduser("~/.tokentrim/stats.jsonl")
_TRIM_PATHS = re.compile(r"/(messages|chat/completions|responses)(/count_tokens)?/?$")
_HOP = {"host", "content-length", "connection", "keep-alive", "proxy-connection",
        "transfer-encoding", "te", "trailer", "upgrade", "accept-encoding"}

_lock = threading.Lock()
_totals = {"requests": 0, "before": 0, "after": 0}


def _record(path: str, res) -> None:
    with _lock:
        _totals["requests"] += 1
        _totals["before"] += res.tokens_before
        _totals["after"] += res.tokens_after
        tot = dict(_totals)
    saved_all = tot["before"] - tot["after"]
    pct_all = 100.0 * saved_all / tot["before"] if tot["before"] else 0.0
    sys.stderr.write(
        f"[tokentrim] {path}  ~{res.tokens_before:,} -> ~{res.tokens_after:,} tokens "
        f"(-{res.percent:.1f}%, {res.tool_results_trimmed} trimmed, {res.duplicates_removed} dupes)"
        f"  | session: -{saved_all:,} ({pct_all:.1f}%)\n"
    )
    try:
        os.makedirs(os.path.dirname(STATS_FILE), exist_ok=True)
        with open(STATS_FILE, "a") as f:
            f.write(json.dumps({"t": time.time(), "path": path, "before": res.tokens_before,
                                "after": res.tokens_after}) + "\n")
    except OSError:
        pass


def make_handler(upstream: str, cfg: Config, verbose: bool = False):
    upstream = upstream.rstrip("/")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet default access log
            if verbose:
                super().log_message(fmt, *args)

        def do_GET(self):
            self._forward("GET")

        def do_POST(self):
            self._forward("POST")

        def do_PUT(self):
            self._forward("PUT")

        def do_DELETE(self):
            self._forward("DELETE")

        def _forward(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None

            path_only = self.path.split("?", 1)[0]
            if (body and method == "POST" and _TRIM_PATHS.search(path_only)
                    and not self.headers.get("Content-Encoding")):
                try:
                    res = trim_request(json.loads(body), cfg)
                    body = json.dumps(res.body, ensure_ascii=False).encode("utf-8")
                    _record(path_only, res)
                except Exception as e:  # never break the agent: fall back to original body
                    sys.stderr.write(f"[tokentrim] trim skipped ({e!r})\n")

            headers = {k: v for k, v in self.headers.items() if k.lower() not in _HOP}
            req = urllib.request.Request(upstream + self.path, data=body, headers=headers, method=method)
            try:
                resp = urllib.request.urlopen(req, timeout=900)
            except urllib.error.HTTPError as e:
                resp = e
            except Exception as e:
                msg = json.dumps({"error": {"type": "proxy_error", "message": str(e)}}).encode()
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
                return

            self.send_response(getattr(resp, "status", None) or resp.code)
            for k, v in resp.headers.items():
                if k.lower() not in _HOP:
                    self.send_header(k, v)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            reader = getattr(resp, "read1", None) or resp.read
            try:
                while True:
                    chunk = reader(65536)
                    if not chunk:
                        break
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                resp.close()

    return Handler


def serve(upstream: str, port: int, cfg: Config, host: str = "127.0.0.1", verbose: bool = False) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(upstream, cfg, verbose))
    server.daemon_threads = True
    sys.stderr.write(f"[tokentrim] level={cfg.level}  http://{host}:{port} -> {upstream}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
