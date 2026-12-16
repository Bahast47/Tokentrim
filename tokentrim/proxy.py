"""Local HTTP proxy that trims LLM requests before forwarding them upstream.

    tokentrim proxy --upstream https://api.anthropic.com --port 8770
    export ANTHROPIC_BASE_URL=http://127.0.0.1:8770

Responses (including SSE streams) are passed through untouched. While streaming,
the proxy reads the real token usage the API reports and records it.

    tokentrim proxy --cache ./replay-cache

turns on a *local response cache* for benchmarks/tests: an identical request is
answered from disk without calling (or paying for) the API. Not meant for normal
agent use. Agents rarely send the same request twice.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .core import Config
from .messages import api_kind, trim_request
from . import exact, security, settings
from .settings import LiveConfig
from .usage import UsageTracker

# Anthropic / OpenAI / OpenAI-compatible / Ollama paths, and Gemini + Vertex AI ":method" paths.
# Group 1 or 2 set = token counting only: trimmed, but not recorded as an LLM call.
_TRIM_PATHS = re.compile(r"(?:/(?:messages|chat/completions|responses|api/chat)(/count_tokens)?/?"
                         r"|:(?:generateContent|streamGenerateContent|rawPredict|streamRawPredict|(countTokens)))$")
_HOP = {"host", "content-length", "connection", "keep-alive", "proxy-connection",
        "transfer-encoding", "te", "trailer", "upgrade", "accept-encoding"}
MAX_CACHE_BODY = 50 * 1024 * 1024
MAX_REQUEST_BODY = 100 * 1024 * 1024  # far above any provider's own request limit

_lock = threading.Lock()
_totals = {"requests": 0, "before": 0, "after": 0}


def _change(saved: int, before: int) -> str:
    """'-1,234 tokens, -12.3%' when tokens were saved, '+163 tokens, +1.0%' when the request grew."""
    if saved == 0:
        return "0 tokens, 0.0%"
    pct = 100.0 * abs(saved) / before if before else 0.0
    sign = "-" if saved >= 0 else "+"
    return f"{sign}{abs(saved):,} tokens, {sign}{pct:.1f}%"


def _append_stats(entry: dict) -> None:
    try:
        security.private_dir(os.path.dirname(settings.STATS_FILE))
        with _lock, security.open_private(settings.STATS_FILE, "a") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def _measure_exact(upstream: str, path: str, api, model, original: dict, trimmed: dict, headers: dict,
                   verbose: bool, usage: "dict | None" = None) -> None:
    """Runs in a background thread after the response was sent: exact before/after counts."""
    try:
        m = exact.measure(upstream, path, api, model, original, trimmed, headers)
    except Exception as e:  # count endpoint down, rate limited, auth type not accepted, ...
        if verbose:
            sys.stderr.write(f"[tokentrim] exact count failed ({e!r})\n")
        return
    if m is None:
        return
    sys.stderr.write(f"[tokentrim] exact ({m['method']}): {m['before']:,} -> {m['after']:,} tokens "
                     f"({_change(m['before'] - m['after'], m['before'])})\n")
    entry = {"t": time.time(), "kind": "exact", "path": path.split("?", 1)[0], "model": model, **m}
    if usage:
        entry["usage"] = usage  # billing mix of this request, to price the saved tokens (settings.read_stats)
    _append_stats(entry)


def _record(path: str, res, usage: "dict | None", model: "str | None", cache_hit: bool) -> None:
    before = res.tokens_before if res else 0
    after = res.tokens_after if res else 0
    with _lock:
        _totals["requests"] += 1
        _totals["before"] += before
        _totals["after"] += after
        tot = dict(_totals)
    saved_all = tot["before"] - tot["after"]
    line = f"[tokentrim] {path}"
    if res:
        line += (f"  ~{before:,} -> ~{after:,} tokens ({_change(before - after, before)}, {res.tool_results_trimmed} trimmed, "
                 f"{res.duplicates_removed} dupes, {res.diffs_applied} diffs, {res.images_shrunk} images, "
                 f"{res.narration_removed} narration)")
    if cache_hit:
        line += "  [local cache hit: no API call]"
    elif usage:
        line += (f"  | API: in {usage['input']:,} + cache read {usage['cache_read']:,} + "
                 f"cache write {usage['cache_write']:,}, out {usage['output']:,}")
    sys.stderr.write(line + f"  | session: {_change(saved_all, tot['before'])}\n")
    entry = {"t": time.time(), "path": path, "before": before, "after": after}
    if usage:
        entry["usage"] = usage
    if model:
        entry["model"] = model
    if cache_hit:
        entry["local_cache_hit"] = True
    _append_stats(entry)


class ResponseCache:
    """Stores complete upstream responses on disk, keyed by the (trimmed) request."""

    def __init__(self, directory: str):
        self.dir = security.private_dir(os.path.expanduser(directory))

    @staticmethod
    def key(method: str, path: str, body: bytes) -> str:
        return hashlib.sha256(method.encode() + b" " + path.encode() + b"\n" + body).hexdigest()

    def _file(self, key: str) -> str:
        return os.path.join(self.dir, key + ".json")

    def get(self, key: str) -> "dict | None":
        try:
            with open(self._file(key), encoding="utf-8") as f:
                entry = json.load(f)
            entry["body"] = base64.b64decode(entry["body"])
            return entry
        except (OSError, ValueError, KeyError):
            return None

    def put(self, key: str, status: int, headers: "list[tuple[str, str]]", body: bytes) -> None:
        security.write_private(self._file(key), json.dumps(
            {"status": status, "headers": headers, "body": base64.b64encode(body).decode()}))


def make_handler(upstream: str, cfg: "Config | LiveConfig", verbose: bool = False,
                 cache: "ResponseCache | None" = None, local_only: bool = True, exact_count: bool = False):
    """cfg is a fixed Config, or a LiveConfig that follows the settings saved from the UI.
    local_only: only answer requests addressed to localhost (see security.check_request)."""
    upstream = upstream.rstrip("/")
    current = cfg.get if isinstance(cfg, LiveConfig) else (lambda: cfg)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet default access log
            if verbose:
                super().log_message(fmt, *args)

        def handle(self):
            try:
                super().handle()
            except (ConnectionResetError, BrokenPipeError):
                pass  # the client closed an idle keep-alive connection: normal, not an error

        def do_GET(self):
            self._forward("GET")

        def do_HEAD(self):  # e.g. Claude Code's connectivity check (HEAD /api/hello)
            self._forward("HEAD")

        def do_PATCH(self):
            self._forward("PATCH")

        def do_POST(self):
            self._forward("POST")

        def do_PUT(self):
            self._forward("PUT")

        def do_DELETE(self):
            self._forward("DELETE")

        def _send_cached(self, entry: dict) -> None:
            self.send_response(entry["status"])
            for k, v in entry["headers"]:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(entry["body"])))
            self.end_headers()
            self.wfile.write(entry["body"])

        def _error(self, status: int, message: str) -> None:
            msg = json.dumps({"error": {"type": "tokentrim_proxy_error", "message": message}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(msg)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(msg)
            self.close_connection = True

        def _forward(self, method: str) -> None:
            problem = security.check_request(self.headers, local_only)
            if problem is None and not self.path.startswith("/"):
                problem = "only paths like /v1/messages are forwarded"
            if problem:
                sys.stderr.write(f"[tokentrim] refused {method} {self.path[:200]!r}: {problem}\n")
                self._error(403, problem)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0:
                    raise ValueError
            except ValueError:
                self._error(400, "bad Content-Length")
                return
            if length > MAX_REQUEST_BODY:
                self._error(413, f"request body too large (max {MAX_REQUEST_BODY // (1024 * 1024)} MB)")
                return
            body = self.rfile.read(length) if length else None

            path_only = self.path.split("?", 1)[0]
            match = _TRIM_PATHS.search(path_only) if method == "POST" else None
            is_llm_call = bool(match) and not (match.group(1) or match.group(2))
            res = None
            original = None
            if body and match and not self.headers.get("Content-Encoding"):
                try:
                    original = json.loads(body)
                    res = trim_request(original, current(), api_kind(path_only))
                    body = json.dumps(res.body, ensure_ascii=False).encode("utf-8")
                except Exception as e:  # never break the agent: fall back to original body
                    res = None
                    sys.stderr.write(f"[tokentrim] trim skipped ({e!r})\n")

            cache_key = None
            if cache is not None and is_llm_call and body:
                cache_key = ResponseCache.key(method, self.path, body)
                entry = cache.get(cache_key)
                if entry is not None:
                    self._send_cached(entry)
                    _record(path_only, res, None, None, cache_hit=True)
                    return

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

            status = getattr(resp, "status", None) or resp.code
            out_headers = [(k, v) for k, v in resp.headers.items() if k.lower() not in _HOP]
            self.send_response(status)
            for k, v in out_headers:
                self.send_header(k, v)
            if method == "HEAD":  # headers only, no body
                self.send_header("Content-Length", resp.headers.get("Content-Length", "0"))
                self.end_headers()
                resp.close()
                return
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()

            tracker = UsageTracker(resp.headers.get("Content-Type", "")) if is_llm_call else None
            keep = bytearray() if cache_key and status == 200 else None
            reader = getattr(resp, "read1", None) or resp.read
            complete = False
            try:
                while True:
                    chunk = reader(65536)
                    if not chunk:
                        complete = True
                        break
                    if tracker:
                        tracker.feed(chunk)
                    if keep is not None:
                        if len(keep) + len(chunk) > MAX_CACHE_BODY:
                            keep = None
                        else:
                            keep += chunk
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                resp.close()

            # Save cache + stats *before* telling the client we're done, so an immediate
            # follow-up request already sees them.
            if complete and keep is not None:
                try:
                    cache.put(cache_key, status, out_headers, bytes(keep))
                except OSError as e:
                    sys.stderr.write(f"[tokentrim] could not write cache ({e})\n")
            if is_llm_call:
                usage = tracker.finish() if tracker else None
                _record(path_only, res, usage, tracker.model if tracker else None, cache_hit=False)
                if exact_count and complete and status == 200 and res is not None and isinstance(original, dict):
                    model = original.get("model") if isinstance(original.get("model"), str) else None
                    threading.Thread(target=_measure_exact, daemon=True, args=(
                        upstream, self.path, api_kind(path_only), model or (tracker.model if tracker else None),
                        original, res.body, headers, verbose, usage)).start()
            if complete:
                try:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

    return Handler


def serve(upstream: str, port: int, cfg: "Config | LiveConfig", host: str = "127.0.0.1",
          verbose: bool = False, cache_dir: "str | None" = None, allow_remote: bool = False,
          exact_count: bool = False) -> None:
    problem = security.check_bind(host, allow_remote)
    if problem:
        raise ValueError(problem)
    cache = ResponseCache(cache_dir) if cache_dir else None
    local_only = security.is_loopback(host)
    server = ThreadingHTTPServer((host, port), make_handler(upstream, cfg, verbose, cache, local_only,
                                                                exact_count))
    server.daemon_threads = True
    mode = "saved UI settings (live)" if isinstance(cfg, LiveConfig) else f"level={cfg.level}"
    sys.stderr.write(f"[tokentrim] {mode}  http://{host}:{port} -> {upstream}\n")
    if not local_only:
        sys.stderr.write(f"[tokentrim] WARNING: listening on {host}, not localhost. There is no login: anyone "
                         "who can reach this address can send requests through it.\n")
    if upstream.startswith("http://") and not security.is_loopback(urlsplit(upstream).hostname or ""):
        sys.stderr.write(f"[tokentrim] WARNING: upstream {upstream} is plain HTTP; API keys and prompts "
                         "travel unencrypted. Use https:// for anything not on this machine.\n")
    if exact_count:
        sys.stderr.write("[tokentrim] exact counts ON: after each response, the original and trimmed request "
                         "are counted (Anthropic/Gemini count endpoints with your key, free; OpenAI with "
                         "tiktoken o200k)\n")
    if cache:
        sys.stderr.write(f"[tokentrim] local response cache ON ({cache.dir}): identical requests are "
                         "answered from disk. Use for benchmarks/tests only.\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
