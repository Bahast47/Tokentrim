"""Exact counts (--exact-count): count endpoints are called with the right body, URL and key, after the response."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())  # never touch the real ~/.tokentrim

from tokentrim import Config, exact, settings  # noqa: E402
from tokentrim.proxy import make_handler  # noqa: E402

NOISY = "\n".join(f"PASSED tests/test_mod.py::test_{i}" for i in range(300)) + "\n1 failed: test_x"


class _Fake(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Fake.seen.append((self.path, body, dict(self.headers)))
        if self.path.startswith("/v1/messages/count_tokens"):
            out = {"input_tokens": len(json.dumps(body)) // 4}
        elif ":countTokens" in self.path:
            out = {"totalTokens": len(json.dumps(body)) // 4}
        elif ":generateContent" in self.path:
            out = {"candidates": [], "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 1}}
        else:
            out = {"model": "claude-x", "usage": {"input_tokens": 5, "output_tokens": 1}}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _wait_exact(n, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        s = settings.read_stats()
        if s["exact"]["requests"] >= n:
            return s["exact"]
        time.sleep(0.05)
    raise AssertionError("no exact count recorded")


class Helpers(unittest.TestCase):
    def test_anthropic_body_only_allowed_fields(self):
        b = exact.anthropic_count_body({"model": "m", "messages": [], "max_tokens": 5, "stream": True, "system": "s"})
        self.assertEqual(b, {"model": "m", "messages": [], "system": "s"})

    def test_gemini_url_and_body(self):
        u = exact.gemini_count_url("https://g", "/v1beta/models/gemini-x:streamGenerateContent?alt=sse&key=K")
        self.assertEqual(u, "https://g/v1beta/models/gemini-x:countTokens?key=K")
        b = exact.gemini_count_body("/v1beta/models/gemini-x:generateContent", {"contents": [1], "safetySettings": []})
        self.assertEqual(b, {"generateContentRequest": {"contents": [1], "model": "models/gemini-x"}})

    def test_price_weight(self):
        w = settings.price_weight
        self.assertAlmostEqual(w("anthropic count_tokens", {"input": 0, "cache_read": 100, "cache_write": 0}), 0.1)
        self.assertAlmostEqual(w("anthropic count_tokens", {"input": 0, "cache_read": 0, "cache_write": 100}), 1.25)
        self.assertAlmostEqual(w("anthropic count_tokens", {"input": 50, "cache_read": 50, "cache_write": 0}), 0.55)
        self.assertEqual(w("anthropic count_tokens", None), 1.0)          # no billing data: full price
        self.assertEqual(w("o200k_base (local)", {"cache_read": 100}), 1.0)  # no known cache price

    def test_method_for(self):
        self.assertEqual(exact.method_for("anthropic", "claude-x"), "anthropic count_tokens")
        self.assertEqual(exact.method_for("gemini", None), "gemini countTokens")
        self.assertIsNone(exact.method_for(None, "x"))
        if exact._O200K is None:
            self.assertIsNone(exact.method_for("openai-chat", "gpt-5"))
        else:
            self.assertEqual(exact.method_for("openai-chat", "gpt-5"), "o200k_base (local)")
            self.assertIsNone(exact.method_for("openai-chat", "llama3"))  # not an OpenAI tokenizer


class ProxyExact(unittest.TestCase):
    def setUp(self):
        _Fake.seen = []
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), _Fake)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.px = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(
            f"http://127.0.0.1:{self.up.server_port}", Config.from_level("balanced"), exact_count=True))
        threading.Thread(target=self.px.serve_forever, daemon=True).start()
        self.start = settings.read_stats()["exact"]["requests"]

    def tearDown(self):
        for s in (self.px, self.up):
            s.shutdown()
            s.server_close()

    def post(self, path, body, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.px.server_port}{path}", method="POST",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **(headers or {})})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read()

    def test_anthropic_counts_original_and_trimmed(self):
        body = {"model": "claude-x", "max_tokens": 10, "stream": False, "messages": [
            {"role": "user", "content": "run tests"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": NOISY}]}]}
        self.post("/v1/messages?beta=true", body, {"x-api-key": "sk-test", "anthropic-version": "2023-06-01"})
        e = _wait_exact(self.start + 1)
        counts = [(p, b, h) for p, b, h in _Fake.seen if p.startswith("/v1/messages/count_tokens")]
        self.assertEqual(len(counts), 2)                       # original + trimmed
        p, b, h = counts[0]
        self.assertEqual(p, "/v1/messages/count_tokens?beta=true")
        self.assertNotIn("max_tokens", b)
        self.assertNotIn("stream", b)
        self.assertEqual(h.get("X-Api-Key") or h.get("x-api-key"), "sk-test")   # the client's own key
        self.assertGreater(e["saved"], 0)
        self.assertIn("anthropic count_tokens", e["methods"])
        with open(settings.STATS_FILE) as f:
            last = [json.loads(line) for line in f if '"exact"' in line][-1]
        self.assertEqual(last["usage"]["input"], 5)  # billing mix stored with the exact count

    def test_untrimmed_request_counted_once(self):
        self.post("/v1/messages", {"model": "claude-x", "max_tokens": 5, "messages": [{"role": "user", "content": "hi"}]})
        _wait_exact(self.start + 1)
        self.assertEqual(sum(1 for p, _, _ in _Fake.seen if "count_tokens" in p), 1)

    def test_gemini(self):
        body = {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}
        self.post("/v1beta/models/gemini-x:generateContent?key=K", body)
        _wait_exact(self.start + 1)
        p, b, _ = [x for x in _Fake.seen if ":countTokens" in x[0]][0]
        self.assertEqual(p, "/v1beta/models/gemini-x:countTokens?key=K")
        self.assertEqual(b["generateContentRequest"]["model"], "models/gemini-x")

    def test_off_by_default(self):
        px = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(
            f"http://127.0.0.1:{self.up.server_port}", Config.from_level("balanced")))
        threading.Thread(target=px.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{px.server_port}/v1/messages", method="POST",
                                         data=b'{"model": "claude-x", "messages": []}',
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).read()
            time.sleep(0.3)
            self.assertFalse(any("count_tokens" in p for p, _, _ in _Fake.seen))
        finally:
            px.shutdown()
            px.server_close()


if __name__ == "__main__":
    unittest.main()
