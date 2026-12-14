"""Tests for provider support: Google Gemini, Ollama native, provider names, proxy path matching."""
import base64
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())

from tokentrim import Config, trim_request  # noqa: E402
from tokentrim import settings  # noqa: E402
from tokentrim.images import have_pillow, image_size, png_b64  # noqa: E402
from tokentrim.messages import count_request_tokens  # noqa: E402
from tokentrim.providers import PROVIDERS, client_hint, resolve_upstream  # noqa: E402
from tokentrim.proxy import _TRIM_PATHS, make_handler  # noqa: E402
from tokentrim.usage import UsageTracker  # noqa: E402

NOISY = "".join(f"\x1b[32mPASS\x1b[0m   test_case_{i % 3}   \n" for i in range(300))


def _usage(ctype, data: bytes, chunk=11):
    t = UsageTracker(ctype)
    for i in range(0, len(data), chunk):
        t.feed(data[i:i + chunk])
    return t.finish(), t.model


# --------------------------------------------------------------------------- #
class Gemini(unittest.TestCase):
    def body(self, output=NOISY):
        return {
            "systemInstruction": {"parts": [{"text": "You are a coding agent."}]},
            "contents": [
                {"role": "user", "parts": [{"text": "run the tests"}]},
                {"role": "model", "parts": [{"text": "Let me run the tests."},
                                            {"functionCall": {"name": "bash", "args": {"cmd": "pytest"}}}]},
                {"role": "user", "parts": [{"functionResponse": {"name": "bash",
                                                                 "response": {"output": output, "exit_code": 0}}}]},
            ]}

    def test_tool_output_trimmed_everything_else_kept(self):
        body = self.body()
        res = trim_request(body, Config.from_level("balanced"))
        self.assertEqual(res.tool_results_trimmed, 1)
        self.assertLess(res.tokens_after, res.tokens_before * 0.6)
        resp = res.body["contents"][2]["parts"][0]["functionResponse"]["response"]
        self.assertNotIn("\x1b[", resp["output"])
        self.assertEqual(resp["exit_code"], 0)                         # non-text values untouched
        self.assertEqual(res.body["contents"][:2], body["contents"][:2])  # user text + model turn untouched
        self.assertEqual(res.body["systemInstruction"], body["systemInstruction"])
        self.assertIn("\x1b[", body["contents"][2]["parts"][0]["functionResponse"]["response"]["output"])  # input untouched

    def test_snake_case_and_dedupe(self):
        turn = {"role": "user", "parts": [{"function_response": {"name": "read", "response": {"content": "x" * 900}}}]}
        body = {"contents": [turn, json.loads(json.dumps(turn))]}
        res = trim_request(body, Config.from_level("balanced"))
        self.assertEqual(res.duplicates_removed, 1)
        self.assertIn("identical", res.body["contents"][1]["parts"][0]["function_response"]["response"]["content"])

    def test_narration_removed_but_thought_signatures_kept(self):
        body = self.body()
        body["contents"][1]["parts"].insert(0, {"text": "short", "thoughtSignature": "abc"})
        body["contents"].append({"role": "model", "parts": [{"text": "All tests pass."}]})  # final answer
        res = trim_request(body, Config.from_level("aggressive"))
        self.assertEqual(res.narration_removed, 1)
        self.assertEqual(res.body["contents"][1]["parts"],
                         [{"text": "short", "thoughtSignature": "abc"},
                          {"functionCall": {"name": "bash", "args": {"cmd": "pytest"}}}])
        self.assertEqual(res.body["contents"][-1], {"role": "model", "parts": [{"text": "All tests pass."}]})

    @unittest.skipUnless(have_pillow(), "Pillow not installed")
    def test_inline_images(self):
        body = {"contents": [{"role": "user", "parts": [
            {"inlineData": {"mimeType": "image/png", "data": png_b64(2400, 1600)}},
            {"inline_data": {"mime_type": "application/pdf", "data": "JVBERi0x"}}]}]}
        self.assertLess(count_request_tokens(body), 2000)  # counted by pixels, not base64 length
        res = trim_request(body, Config.from_level("aggressive"))
        self.assertEqual(res.images_shrunk, 1)
        self.assertEqual(image_size(base64.b64decode(res.body["contents"][0]["parts"][0]["inlineData"]["data"])),
                         (1024, 683))
        self.assertEqual(res.body["contents"][0]["parts"][1], body["contents"][0]["parts"][1])  # PDFs untouched

    def test_usage_sse(self):
        sse = (b'data: {"candidates":[],"usageMetadata":{"promptTokenCount":5000,"cachedContentTokenCount":4000,'
               b'"candidatesTokenCount":3},"modelVersion":"gemini-x"}\r\n\r\n'
               b'data: {"candidates":[],"usageMetadata":{"promptTokenCount":5000,"cachedContentTokenCount":4000,'
               b'"candidatesTokenCount":40,"thoughtsTokenCount":10},"modelVersion":"gemini-x"}\r\n\r\n')
        usage, model = _usage("text/event-stream", sse)
        self.assertEqual(usage, {"input": 1000, "cache_read": 4000, "cache_write": 0, "output": 50})
        self.assertEqual(model, "gemini-x")

    def test_usage_json_array_stream(self):
        arr = json.dumps([{"usageMetadata": {"promptTokenCount": 10}},
                          {"usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 7}}]).encode()
        self.assertEqual(_usage("application/json", arr)[0],
                         {"input": 10, "cache_read": 0, "cache_write": 0, "output": 7})


# --------------------------------------------------------------------------- #
class OllamaNative(unittest.TestCase):
    def test_tool_messages_trimmed(self):
        body = {"model": "llama3", "messages": [
            {"role": "user", "content": "run tests"},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "bash", "arguments": {}}}]},
            {"role": "tool", "content": NOISY}]}
        res = trim_request(body, Config.from_level("balanced"))
        self.assertEqual(res.tool_results_trimmed, 1)
        self.assertNotIn("\x1b[", res.body["messages"][2]["content"])
        self.assertEqual(res.body["messages"][:2], body["messages"][:2])

    @unittest.skipUnless(have_pillow(), "Pillow not installed")
    def test_images_list(self):
        body = {"messages": [{"role": "user", "content": "what is this?", "images": [png_b64(3000, 2000)]}]}
        self.assertLess(count_request_tokens(body), 2000)
        res = trim_request(body, Config.from_level("aggressive"))
        self.assertEqual(res.images_shrunk, 1)
        self.assertEqual(image_size(base64.b64decode(res.body["messages"][0]["images"][0])), (1024, 683))

    def test_usage_ndjson_stream(self):
        nd = (b'{"model":"llama3","message":{"content":"he"},"done":false}\n'
              b'{"model":"llama3","message":{"content":"llo"},"done":false}\n'
              b'{"model":"llama3","done":true,"prompt_eval_count":812,"eval_count":45}\n')
        usage, model = _usage("application/x-ndjson", nd)
        self.assertEqual(usage, {"input": 812, "cache_read": 0, "cache_write": 0, "output": 45})
        self.assertEqual(model, "llama3")


# --------------------------------------------------------------------------- #
class Providers(unittest.TestCase):
    def test_names_and_urls(self):
        self.assertEqual(resolve_upstream("gemini"), "https://generativelanguage.googleapis.com")
        self.assertEqual(resolve_upstream("OpenRouter"), "https://openrouter.ai/api")
        self.assertEqual(resolve_upstream("https://my-llm.example.com/"), "https://my-llm.example.com")
        with self.assertRaises(ValueError):
            resolve_upstream("not-a-provider")
        self.assertIn(":9000", client_hint("groq", 9000))
        self.assertIsNone(client_hint("https://x.example", 9000))
        for url, _ in PROVIDERS.values():
            self.assertFalse(url.endswith("/"))

    def test_paths_that_are_trimmed(self):
        llm = ["/v1/messages", "/v1/chat/completions", "/openai/deployments/d/chat/completions", "/v1/responses",
               "/api/chat", "/v1beta/models/gemini-2.5-pro:generateContent",
               "/v1beta/models/gemini-2.5-pro:streamGenerateContent",
               "/v1/projects/p/locations/l/publishers/anthropic/models/claude:streamRawPredict"]
        for path in llm:
            m = _TRIM_PATHS.search(path)
            self.assertTrue(m and not (m.group(1) or m.group(2)), path)
        for path in ["/v1/messages/count_tokens", "/v1beta/models/gemini-2.5-pro:countTokens"]:
            m = _TRIM_PATHS.search(path)
            self.assertTrue(m and (m.group(1) or m.group(2)), path)
        for path in ["/v1/models", "/api/tags", "/v1/embeddings", "/v1beta/models/x:embedContent"]:
            self.assertIsNone(_TRIM_PATHS.search(path), path)


# --------------------------------------------------------------------------- #
class _FakeGemini(BaseHTTPRequestHandler):
    received = None

    def log_message(self, *a):
        pass

    def do_POST(self):
        type(self).received = (self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'data: {"usageMetadata":{"promptTokenCount":70,"candidatesTokenCount":5},'
                         b'"modelVersion":"gemini-fake"}\r\n\r\n')
        self.close_connection = True


class GeminiThroughProxy(unittest.TestCase):
    def test_trimmed_forwarded_and_recorded(self):
        self.assertNotEqual(settings.HOME, os.path.expanduser("~/.tokentrim"))  # safety: temp dir only
        if os.path.exists(settings.STATS_FILE):
            os.remove(settings.STATS_FILE)
        up = ThreadingHTTPServer(("127.0.0.1", 0), _FakeGemini)
        px = ThreadingHTTPServer(("127.0.0.1", 0),
                                 make_handler(f"http://127.0.0.1:{up.server_port}", Config.from_level("balanced")))
        for s in (up, px):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        try:
            path = "/v1beta/models/gemini-x:streamGenerateContent?alt=sse"
            req = urllib.request.Request(f"http://127.0.0.1:{px.server_port}{path}", method="POST",
                                         data=json.dumps(Gemini().body()).encode(),
                                         headers={"content-type": "application/json", "x-goog-api-key": "k"})
            with urllib.request.urlopen(req) as r:
                r.read()
            got_path, got = _FakeGemini.received
            self.assertEqual(got_path, path)
            self.assertNotIn("\x1b[", got["contents"][2]["parts"][0]["functionResponse"]["response"]["output"])
            for _ in range(100):
                s = settings.read_stats()
                if s["requests"]:
                    break
                time.sleep(0.02)
            self.assertEqual(s["usage"], {"input": 70, "cache_read": 0, "cache_write": 0, "output": 5})
            self.assertEqual(s["models"], {"gemini-fake": 1})
        finally:
            for s in (px, up):
                s.shutdown()
                s.server_close()


if __name__ == "__main__":
    unittest.main()
