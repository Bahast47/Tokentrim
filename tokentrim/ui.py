"""Local web UI: pick settings with checkboxes and see the token savings live.

    tokentrim ui            # opens http://127.0.0.1:8790
"""
from __future__ import annotations

import json
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import security, settings
from .analyze import FEATURES, analyze
from .help import feature_help
from .images import have_pillow
from .core import LEVELS, Config
from .samples import SAMPLES

MAX_BODY = 30 * 1024 * 1024
_HTML_PATH = os.path.join(os.path.dirname(__file__), "ui.html")


class UIHandler(BaseHTTPRequestHandler):
    server_version = "tokentrim-ui"

    def log_message(self, fmt, *args):
        pass

    # -- helpers ------------------------------------------------------------
    def _send(self, status: int, data: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, status: int = 200) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json")

    def _read_json(self):
        # Requiring application/json means browsers on other websites can't post here without CORS.
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            raise ValueError("Content-Type must be application/json")
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ValueError("input too large (max 30 MB)")
        return json.loads(self.rfile.read(length) or b"{}")

    def _refused(self) -> bool:
        problem = security.check_request(self.headers, getattr(self.server, "local_only", True))
        if problem:
            self._json({"error": problem}, 403)
        return bool(problem)

    # -- routes ---------------------------------------------------------------
    def do_GET(self):
        if self._refused():
            return
        path = self.path.split("?", 1)[0]
        if path == "/":
            with open(_HTML_PATH, "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif path == "/api/meta":
            saved = settings.load_saved()
            helps = feature_help()
            self._json({
                "features": [{"key": k, "label": l, "description": d, "lossless": ls, "help": helps[k]}
                             for k, l, d, ls in FEATURES],
                "presets": {lvl: Config.from_level(lvl).to_dict() for lvl in LEVELS},
                "saved": saved.to_dict() if saved else None,
                "samples": [{"id": k, "name": v[0]} for k, v in SAMPLES.items()],
                "pillow": have_pillow(),
            })
        elif path.startswith("/api/samples/"):
            sample = SAMPLES.get(path.rsplit("/", 1)[-1])
            if sample:
                self._json({"text": sample[1]()})
            else:
                self._json({"error": "unknown sample"}, 404)
        elif path == "/api/stats":
            self._json(settings.read_stats())
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if self._refused():
            return
        path = self.path.split("?", 1)[0]
        try:
            data = self._read_json()
            if path == "/api/trim":
                cfg = Config.from_dict(data.get("settings") or {})
                self._json(analyze(str(data.get("text") or ""), cfg))
            elif path == "/api/settings":
                cfg = Config.from_dict(data.get("settings") or {})
                settings.save(cfg)
                self._json({"ok": True, "path": settings.CONFIG_FILE, "settings": cfg.to_dict()})
            else:
                self._json({"error": "not found"}, 404)
        except (ValueError, TypeError) as e:
            self._json({"error": str(e)}, 400)


def make_server(port: int = 8790, host: str = "127.0.0.1", allow_remote: bool = False) -> ThreadingHTTPServer:
    problem = security.check_bind(host, allow_remote)
    if problem:
        raise ValueError(problem)
    server = ThreadingHTTPServer((host, port), UIHandler)
    server.daemon_threads = True
    server.local_only = security.is_loopback(host)
    return server


def serve(port: int = 8790, host: str = "127.0.0.1", open_browser: bool = True,
          allow_remote: bool = False) -> None:
    server = make_server(port, host, allow_remote)
    threading.Thread(target=feature_help, daemon=True).start()  # prepare help examples in the background
    url = f"http://{host}:{server.server_port}"
    sys.stderr.write(f"[tokentrim] UI running at {url}  (Ctrl+C to stop)\n")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
