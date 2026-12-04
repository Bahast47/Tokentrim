"""Tests for: real usage tracking, diff re-reads, image shrinking, local response cache."""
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
from tokentrim.images import have_pillow, image_size, image_tokens, make_png, png_b64, tokens_for_b64  # noqa: E402
from tokentrim.messages import count_request_tokens, describe_images  # noqa: E402
from tokentrim.proxy import ResponseCache, make_handler  # noqa: E402
from tokentrim.usage import UsageTracker  # noqa: E402


def _tool_turn(i, output):
    return [{"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": "read", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": output}]}]


# --------------------------------------------------------------------------- #
class Usage(unittest.TestCase):
    def _feed(self, ctype, data: bytes, chunk=7):
        t = UsageTracker(ctype)
        for i in range(0, len(data), chunk):  # split at awkward places, like a real stream
            t.feed(data[i:i + chunk])
        return t.finish(), t.model

    def test_anthropic_stream(self):
        sse = (b'event: message_start\ndata: {"type":"message_start","message":{"model":"claude-x","usage":'
               b'{"input_tokens":120,"cache_creation_input_tokens":2000,"cache_read_input_tokens":30000,'
               b'"output_tokens":1}}}\n\n'
               b'event: content_block_delta\ndata: {"type":"content_block_delta","delta":{"text":"hi"}}\n\n'
               b'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":345}}\n\n')
        usage, model = self._feed("text/event-stream", sse)
        self.assertEqual(usage, {"input": 120, "cache_read": 30000, "cache_write": 2000, "output": 345})
        self.assertEqual(model, "claude-x")

    def test_openai_chat_json(self):
        body = json.dumps({"model": "gpt-x", "usage": {"prompt_tokens": 5000, "completion_tokens": 80,
                                                        "prompt_tokens_details": {"cached_tokens": 4000}}}).encode()
        usage, _ = self._feed("application/json", body)
        self.assertEqual(usage, {"input": 1000, "cache_read": 4000, "cache_write": 0, "output": 80})

    def test_openai_responses_stream(self):
        sse = (b'data: {"type":"response.completed","response":{"model":"gpt-y","usage":{"input_tokens":900,'
               b'"input_tokens_details":{"cached_tokens":600},"output_tokens":50}}}\n\ndata: [DONE]\n\n')
        usage, model = self._feed("text/event-stream; charset=utf-8", sse)
        self.assertEqual(usage, {"input": 300, "cache_read": 600, "cache_write": 0, "output": 50})
        self.assertEqual(model, "gpt-y")

    def test_no_usage(self):
        self.assertEqual(self._feed("application/json", b'{"error":"x"}')[0], None)


# --------------------------------------------------------------------------- #
FILE_V1 = "\n".join(f"line {i}: some source code that does thing number {i}" for i in range(60))
FILE_V2 = FILE_V1.replace("line 30: some source code that does thing number 30", "line 30: CHANGED")


class Diffs(unittest.TestCase):
    def body(self, *outputs):
        msgs = [{"role": "user", "content": "go"}]
        for i, out in enumerate(outputs):
            msgs += _tool_turn(i, out)
        return {"messages": msgs}

    def results(self, res):
        return [m["content"][0]["content"] for m in res.body["messages"][2::2]]

    def test_reread_after_edit_becomes_diff(self):
        res = trim_request(self.body(FILE_V1, FILE_V2), Config.from_level("balanced"))
        first, second = self.results(res)
        self.assertEqual(first, FILE_V1)                    # earlier output untouched (cache-safe)
        self.assertIn("same as tool result t0", second)
        self.assertIn("-line 30: some source code", second)
        self.assertIn("+line 30: CHANGED", second)
        self.assertLess(len(second), len(FILE_V2) / 3)
        self.assertEqual(res.diffs_applied, 1)

    def test_diff_is_enough_to_rebuild_the_output(self):
        import difflib
        import re
        res = trim_request(self.body(FILE_V1, FILE_V2), Config.from_level("balanced"))
        diff = self.results(res)[1].split("\n", 1)[1]
        # apply the unified diff to v1 and check we get v2 back
        old, out, i = FILE_V1.split("\n"), [], 0
        lines = diff.split("\n")[2:]
        k = 0
        while k < len(lines):
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@", lines[k])
            start = int(m.group(1)) - 1
            out += old[i:start]
            i = start
            k += 1
            while k < len(lines) and not lines[k].startswith("@@"):
                tag, text = lines[k][:1], lines[k][1:]
                if tag in (" ", "-"):
                    i += 1
                if tag in (" ", "+"):
                    out.append(text)
                k += 1
        out += old[i:]
        self.assertEqual("\n".join(out), FILE_V2)
        self.assertTrue(difflib)  # keep import used

    def test_unrelated_outputs_are_not_diffed(self):
        other = "\n".join(f"completely different content {i * 7919}" for i in range(60))
        res = trim_request(self.body(FILE_V1, other), Config.from_level("balanced"))
        self.assertEqual(self.results(res)[1], other)

    def test_safe_level_never_diffs(self):
        res = trim_request(self.body(FILE_V1, FILE_V2), Config.from_level("safe"))
        self.assertEqual(self.results(res)[1], FILE_V2)


# --------------------------------------------------------------------------- #
class Images(unittest.TestCase):
    def test_png_size_and_tokens(self):
        self.assertEqual(image_size(make_png(321, 123)), (321, 123))
        self.assertEqual(image_tokens(1000, 750), 1000)
        self.assertLessEqual(image_tokens(4000, 3000), 1600)   # API downscales big images itself
        self.assertEqual(tokens_for_b64(png_b64(200, 150))[1], (200, 150))

    def test_jpeg_header_size(self):
        jpeg = (b"\xff\xd8" + b"\xff\xe0\x00\x10" + b"JFIF\x00" + b"\x00" * 9
                + b"\xff\xc0\x00\x11\x08" + (480).to_bytes(2, "big") + (640).to_bytes(2, "big") + b"\x00" * 12)
        self.assertEqual(image_size(jpeg), (640, 480))

    def test_count_tokens_uses_pixels_not_base64(self):
        body = {"messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png_b64(1500, 1000)}}]}]}
        self.assertLess(count_request_tokens(body), 2100)
        self.assertIn("1500×1000", json.dumps(describe_images(body), ensure_ascii=False))

    @unittest.skipUnless(have_pillow(), "Pillow not installed")
    def test_shrink_images_everywhere(self):
        img = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png_b64(2880, 1800)}}
        oa = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + png_b64(2000, 2000)}}
        body = {"messages": [
            {"role": "user", "content": [img, {"type": "text", "text": "look"}]},
            *_tool_turn(1, [json.loads(json.dumps(img)), {"type": "text", "text": "shot"}]),
            {"role": "user", "content": [oa]}]}
        res = trim_request(body, Config.from_level("aggressive"))
        self.assertEqual(res.images_shrunk, 3)
        self.assertLess(res.tokens_after, res.tokens_before * 0.7)
        data = res.body["messages"][0]["content"][0]["source"]["data"]
        self.assertEqual(image_size(base64.b64decode(data)), (1024, 640))
        url = res.body["messages"][3]["content"][0]["image_url"]["url"]
        self.assertTrue(url.startswith("data:image/png;base64,"))
        self.assertEqual(image_size(base64.b64decode(url.split(",", 1)[1])), (1024, 1024))
        self.assertEqual(body["messages"][0]["content"][0]["source"]["data"], img["source"]["data"])  # input untouched

    @unittest.skipUnless(have_pillow(), "Pillow not installed")
    def test_small_images_and_urls_untouched(self):
        small = png_b64(400, 300)
        body = {"messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": small}},
            {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}}]}]}
        res = trim_request(body, Config.from_level("aggressive"))
        self.assertEqual(res.images_shrunk, 0)
        self.assertEqual(res.body, body)


# --------------------------------------------------------------------------- #
class Narration(unittest.TestCase):
    ON = Config.from_dict({"remove_narration": True})

    def test_anthropic_removes_short_text_next_to_tool_calls_only(self):
        long_text = "I found the root cause: " + "details " * 80
        body = {"messages": [
            {"role": "user", "content": "fix it"},
            {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "hmm", "signature": "sig"},
                {"type": "text", "text": "Let me run the tests."},
                {"type": "tool_use", "id": "t1", "name": "bash", "input": {"command": "npm test"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "1 failed"}]},
            {"role": "assistant", "content": [
                {"type": "text", "text": long_text},
                {"type": "tool_use", "id": "t2", "name": "read", "input": {"path": "a.ts"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2", "content": "code"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "Done, fixed."}]}]}
        res = trim_request(body, self.ON)
        m = res.body["messages"]
        self.assertEqual([b["type"] for b in m[1]["content"]], ["thinking", "tool_use"])  # thinking kept
        self.assertEqual(m[3]["content"][0]["text"], long_text)                          # long text kept
        self.assertEqual(m[5]["content"], [{"type": "text", "text": "Done, fixed."}])     # final answer kept
        self.assertEqual(res.narration_removed, 1)
        self.assertLess(res.tokens_after, res.tokens_before)

    def test_openai_chat(self):
        body = {"messages": [
            {"role": "assistant", "content": "Checking the file now.",
             "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "data"},
            {"role": "assistant", "content": "All good."}]}
        res = trim_request(body, self.ON)
        self.assertIsNone(res.body["messages"][0]["content"])
        self.assertEqual(res.body["messages"][2]["content"], "All good.")

    def test_openai_responses(self):
        body = {"input": [
            {"type": "message", "role": "user", "content": "hi"},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Let me look."}]},
            {"type": "function_call", "call_id": "c1", "name": "read", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "c1", "output": "x"},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Answer."}]}]}
        res = trim_request(body, self.ON)
        self.assertEqual([i["type"] for i in res.body["input"]],
                         ["message", "function_call", "function_call_output", "message"])
        self.assertEqual(res.narration_removed, 1)

    def test_off_by_default_except_aggressive(self):
        self.assertFalse(Config.from_level("balanced").remove_narration)
        self.assertTrue(Config.from_level("aggressive").remove_narration)


# --------------------------------------------------------------------------- #
class _FakeAPI(BaseHTTPRequestHandler):
    calls = 0

    def log_message(self, *a):
        pass

    def do_POST(self):
        type(self).calls += 1
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'event: message_start\ndata: {"type":"message_start","message":{"model":"fake",'
                         b'"usage":{"input_tokens":10,"cache_read_input_tokens":90,"cache_creation_input_tokens":0,'
                         b'"output_tokens":1}}}\n\n')
        self.wfile.flush()
        time.sleep(0.05)
        self.wfile.write(b'event: message_delta\ndata: {"type":"message_delta","usage":{"output_tokens":7}}\n\n')
        self.close_connection = True


class ProxyEndToEnd(unittest.TestCase):
    def setUp(self):
        _FakeAPI.calls = 0
        self.assertNotEqual(settings.HOME, os.path.expanduser("~/.tokentrim"))  # safety: temp dir only
        if os.path.exists(settings.STATS_FILE):
            os.remove(settings.STATS_FILE)
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), _FakeAPI)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.cache_dir = tempfile.mkdtemp()
        handler = make_handler(f"http://127.0.0.1:{self.up.server_port}", Config.from_level("balanced"),
                               cache=ResponseCache(self.cache_dir))
        self.px = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.px.serve_forever, daemon=True).start()

    def tearDown(self):
        for s in (self.px, self.up):
            s.shutdown()
            s.server_close()

    def call(self, body):
        req = urllib.request.Request(f"http://127.0.0.1:{self.px.server_port}/v1/messages",
                                     data=json.dumps(body).encode(), method="POST",
                                     headers={"content-type": "application/json"})
        with urllib.request.urlopen(req) as r:
            return r.read()

    def test_usage_recorded_and_local_cache_replays(self):
        body = {"model": "m", "stream": True, "messages": [{"role": "user", "content": "hi"}]}
        first = self.call(body)
        second = self.call(body)                       # identical request -> served from disk
        self.assertEqual(first, second)
        self.assertEqual(_FakeAPI.calls, 1)
        self.call({**body, "messages": [{"role": "user", "content": "different"}]})
        self.assertEqual(_FakeAPI.calls, 2)

        for _ in range(100):  # stats are written just after the response finishes
            s = settings.read_stats()
            if s["requests"] == 3:
                break
            time.sleep(0.02)
        self.assertEqual(s["requests"], 3)
        self.assertEqual(s["local_cache_hits"], 1)
        self.assertEqual(s["requests_with_usage"], 2)
        self.assertEqual(s["usage"], {"input": 20, "cache_read": 180, "cache_write": 0, "output": 14})
        self.assertAlmostEqual(s["cache_hit_rate"], 90.0)
        self.assertEqual(s["models"], {"fake": 2})


if __name__ == "__main__":
    unittest.main()
