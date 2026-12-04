import json
import os
import tempfile
import unittest

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())  # never touch the real ~/.tokentrim

from tokentrim import Config, estimate_tokens, trim_request, trim_text
from tokentrim.core import collapse_repeats, minify_json, normalize_whitespace, strip_ansi, truncate_middle

SAFE = Config.from_level("safe")


class TextTransforms(unittest.TestCase):
    def test_strip_ansi_and_progress_redraws(self):
        s = "\x1b[32mok\x1b[0m\n10%\r50%\r100%\nend\r\n"
        self.assertEqual(strip_ansi(s), "ok\n100%\nend\n")

    def test_whitespace(self):
        self.assertEqual(normalize_whitespace("a   \n\n\n\n\tb  \n\n"), "a\n\n\tb")

    def test_indentation_preserved(self):
        code = "def f():\n    if x:\n        return 1\n"
        self.assertEqual(trim_text(code, SAFE), code.rstrip("\n"))

    def test_minify_json_is_lossless(self):
        obj = {"items": [{"id": i, "name": f"item {i}", "tags": ["a", "b"]} for i in range(20)]}
        pretty = json.dumps(obj, indent=2)
        out = minify_json(pretty)
        self.assertLess(len(out), len(pretty))
        self.assertEqual(json.loads(out), obj)

    def test_collapse_exact_repeats(self):
        s = "start\n" + "Downloading package foo...\n" * 50 + "done"
        out = collapse_repeats(s)
        self.assertIn("repeated 49 more times", out)
        self.assertEqual(out.count("Downloading"), 1)

    def test_near_duplicates_only_when_enabled(self):
        s = "\n".join(f"row,{i},{i * 2}" for i in range(20))
        self.assertEqual(collapse_repeats(s, near=False), s)  # data stays intact by default
        out = collapse_repeats(s, near=True)
        self.assertIn("similar lines omitted", out)
        self.assertIn("row,0,0", out)
        self.assertIn("row,19,38", out)

    def test_truncate_keeps_head_tail_and_errors(self):
        lines = [f"line {i} ok" for i in range(5000)]
        lines[2500] = "ERROR: database connection refused"
        out = truncate_middle("\n".join(lines), 1000)
        self.assertLessEqual(estimate_tokens(out), 1100)
        self.assertIn("line 0 ok", out)
        self.assertIn("line 4999 ok", out)
        self.assertIn("ERROR: database connection refused", out)
        self.assertIn("omitted by tokentrim", out)

    def test_truncate_single_giant_line(self):
        out = truncate_middle("x" * 200000, 1000)
        self.assertLess(estimate_tokens(out), 1100)

    def test_small_text_untouched(self):
        self.assertEqual(trim_text("hello world", Config.from_level("aggressive")), "hello world")

    def test_deterministic(self):
        s = "\x1b[1mhi\x1b[0m\n" + "same\n" * 10 + json.dumps({"k": list(range(300))}, indent=2)
        cfg = Config.from_level("aggressive")
        self.assertEqual(trim_text(s, cfg), trim_text(s, cfg))


def _anthropic_body(n_tools=3, payload="x"):
    msgs = [{"role": "user", "content": "fix the build"}]
    for i in range(n_tools):
        msgs.append({"role": "assistant", "content": [
            {"type": "text", "text": "Running build   \n\n\n"},
            {"type": "tool_use", "id": f"t{i}", "name": "bash", "input": {"cmd": "make"}}]})
        msgs.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": payload}]})
    return {"model": "m", "system": "You are helpful.   ", "messages": msgs}


class RequestTrimming(unittest.TestCase):
    def test_only_tool_results_change(self):
        noisy = "\x1b[31mbuild\x1b[0m\n" + "compiling...\n" * 100 + "done"
        body = _anthropic_body(1, noisy)
        res = trim_request(body)
        self.assertEqual(res.body["system"], body["system"])
        self.assertEqual(res.body["messages"][1], body["messages"][1])  # assistant untouched
        self.assertNotEqual(res.body["messages"][2], body["messages"][2])
        self.assertGreater(res.saved, 0)
        self.assertEqual(body["messages"][2]["content"][0]["content"], noisy)  # input not mutated

    def test_dedupe_replaces_later_copy_only(self):
        big = "\n".join(f"src/file_{i}.py" for i in range(200))
        res = trim_request(_anthropic_body(3, big))
        contents = [m["content"][0]["content"] for m in res.body["messages"][2::2]]
        self.assertEqual(contents[0], big)  # first copy kept: cache prefix stable
        self.assertIn("identical to earlier tool result t0", contents[1])
        self.assertIn("identical to earlier tool result t0", contents[2])
        self.assertEqual(res.duplicates_removed, 2)

    def test_openai_chat_and_responses(self):
        noisy = "line\n" * 100
        chat = {"messages": [{"role": "user", "content": "hi"},
                             {"role": "tool", "tool_call_id": "c1", "content": noisy}]}
        self.assertIn("repeated", trim_request(chat).body["messages"][1]["content"])
        resp = {"input": [{"type": "function_call_output", "call_id": "c1", "output": noisy}]}
        self.assertIn("repeated", trim_request(resp).body["input"][0]["output"])

    def test_aggressive_shrinks_old_but_not_recent(self):
        import hashlib
        big = "\n".join("entry " + hashlib.md5(str(i).encode()).hexdigest() * 2 for i in range(2000))
        body = _anthropic_body(15, big)
        for i, m in enumerate(body["messages"][2::2]):  # make every output distinct
            m["content"][0]["content"] = big + f"\nrun {i}"
        res = trim_request(body, Config.from_level("aggressive", diff_similar_tool_results=False))
        sizes = [estimate_tokens(m["content"][0]["content"]) for m in res.body["messages"][2::2]]
        self.assertLess(sizes[0], 1000)          # old -> shrunk
        self.assertGreater(sizes[-1], 4000)      # recent -> only capped at max_tool_tokens
        self.assertGreater(res.percent, 50)

    def test_safe_never_truncates(self):
        big = "\n".join(f"unique {i}" for i in range(20000))
        res = trim_request(_anthropic_body(1, big), SAFE)
        self.assertEqual(res.body["messages"][2]["content"][0]["content"], big)


if __name__ == "__main__":
    unittest.main()
