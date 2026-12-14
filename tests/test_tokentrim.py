import json
import os
import tempfile
import unittest

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())  # never touch the real ~/.tokentrim

from tokentrim import Config, estimate_tokens, trim_request, trim_text
from tokentrim.core import collapse_blocks, collapse_repeats, json_tables, json_tables_restore, minify_json, normalize_whitespace, strip_ansi, truncate_middle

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


class BlockRepeats(unittest.TestCase):
    TRACE = ("Traceback (most recent call last):\n" + '  File "tree.py", line 41, in walk\n    return walk(n.child)\n' * 50
             + "RecursionError: maximum recursion depth exceeded")

    def test_repeating_block_kept_once_with_count(self):
        out = collapse_repeats(self.TRACE)
        self.assertEqual(out.count('line 41, in walk'), 1)
        self.assertIn("[previous 2 lines repeated 49 more times]", out)
        self.assertTrue(out.startswith("Traceback") and out.endswith("RecursionError: maximum recursion depth exceeded"))

    def test_lossless_block_can_be_rebuilt(self):
        block = ["retry 1: connecting", "  error: refused", "  waiting"]
        text = "start\n" + "\n".join(block * 6) + "\nend"
        out = collapse_blocks(text).split("\n")
        self.assertEqual(out, ["start", *block, "[previous 3 lines repeated 5 more times]", "end"])

    def test_two_repeats_and_normal_code_untouched(self):
        twice = "a\nb\na\nb\nc"
        self.assertEqual(collapse_blocks(twice), twice)
        code = "\n".join(f"def f{i}():\n    return {i}\n" for i in range(30))
        self.assertEqual(collapse_repeats(code), code)

    def test_blank_blocks_ignored(self):
        self.assertEqual(collapse_blocks("x\n\n\n\n\n\n\ny"), "x\n\n\n\n\n\n\ny")

    def test_near_blocks_keep_first_and_last(self):
        text = "\n".join(f"step {i}: download\nstep {i}: done in {i * 3}ms" for i in range(20))
        out = collapse_repeats(text, near=True, exact=False).split("\n")
        self.assertEqual(out[:2], ["step 0: download", "step 0: done in 0ms"])
        self.assertIn("repeated 18 more times with different numbers", out[2])
        self.assertEqual(out[3:], ["step 19: download", "step 19: done in 57ms"])

    def test_near_blocks_never_touch_diffs_or_code(self):
        diff = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n" + "".join(
            f"@@ -{k * 9},3 +{k * 9},3 @@\n-    rate = 0.{k}\n+    rate = 0.{k}5\n" for k in range(9))
        self.assertEqual(collapse_repeats(diff, near=True, exact=False), diff)
        code = "\n".join(f"{n + 1}\tclass Model{n}:\n\tid = {n}" for n in range(20))
        self.assertEqual(collapse_repeats(code, near=True, exact=False), code)

    def test_safe_level_collapses_stack_trace(self):
        self.assertLess(estimate_tokens(trim_text(self.TRACE, Config.from_level("safe"))),
                        estimate_tokens(self.TRACE) / 10)


class JsonTables(unittest.TestCase):
    DATA = {"status": "ok", "total": 40, "data": [
        {"id": i, "email": f"u{i}@example.com", "active": i % 2 == 0, "roles": ["reader"] + (["admin"] if i == 3 else []),
         "address": {"city": "Oslo", "geo": {"lat": 59.9, "lon": 10.7}}, "note": None} for i in range(40)]}

    def _parse(self, out):
        note, body = out.split("\n", 1)
        self.assertIn("__columns__", note)
        return json.loads(body)

    def test_lossless_round_trip_and_smaller(self):
        text = json.dumps(self.DATA, indent=2)
        out = json_tables(text)
        tab = self._parse(out)
        self.assertEqual(tab["data"]["__columns__"], ["id", "email", "active", "roles"])
        self.assertEqual(tab["data"]["__same__"], {"address.city": "Oslo", "address.geo.lat": 59.9,
                                                   "address.geo.lon": 10.7, "note": None})
        self.assertEqual(json_tables_restore(tab), self.DATA)
        self.assertLess(len(out), 0.6 * len(json.dumps(self.DATA, separators=(",", ":"))))

    def test_different_shapes_fall_back(self):
        mixed = [{"a": 1, "b": 2}, {"a": 1}, {"a": 3, "b": 4}] * 30
        self.assertEqual(json_tables(json.dumps(mixed)), json.dumps(mixed))
        # same keys but nested objects of different shape: rows without flattening
        nested = [{"id": i, "meta": {"x": 1} if i % 2 else {"y": 2}} for i in range(30)]
        tab = self._parse(json_tables(json.dumps(nested)))
        self.assertEqual(tab["__columns__"], ["id", "meta"])
        self.assertEqual(json_tables_restore(tab), nested)

    def test_small_or_not_json_untouched(self):
        for text in ['[{"a":1},{"a":2},{"a":3}]', "not json " * 50, json.dumps({"x": list(range(200))})]:
            self.assertEqual(json_tables(text), text)

    def test_dotted_keys_stay_plain_json(self):
        data = [{"a.b": i, "c": {"d": i}} for i in range(30)]
        self.assertEqual(json_tables(json.dumps(data)), json.dumps(data))

    def test_levels(self):
        text = json.dumps(self.DATA, indent=2)
        self.assertNotIn("__columns__", trim_text(text, Config.from_level("safe")))
        self.assertIn("__columns__", trim_text(text, Config.from_level("balanced")))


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
        res = trim_request(_anthropic_body(3, big), Config.from_level("balanced", fold_templates=False))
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
        self.assertGreater(sizes[-1], 2000)      # recent -> only capped at max_tool_tokens
        self.assertGreater(res.percent, 50)

    def test_safe_never_truncates(self):
        big = "\n".join(f"unique {i}" for i in range(20000))
        res = trim_request(_anthropic_body(1, big), SAFE)
        self.assertEqual(res.body["messages"][2]["content"][0]["content"], big)


if __name__ == "__main__":
    unittest.main()
