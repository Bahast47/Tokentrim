"""Tests for 'Fold look-alike lines' and the file-read protection for lossy rules."""
import os
import tempfile
import unittest

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())

from tokentrim import Config, trim_request, trim_text  # noqa: E402
from tokentrim.core import fold_templates, line_template, looks_like_file  # noqa: E402

LOG = "\n".join(
    (f"2026-12-01T10:{i // 60:02d}:{i % 60:02d}Z ERROR db: connection refused (pool exhausted)" if i == 137 else
     f"2026-12-01T10:{i // 60:02d}:{i % 60:02d}Z INFO  http GET /api/items/{i % 50} 200 {(i * 7) % 90 + 3}ms "
     f"trace=4f9a{i:04x}c2") for i in range(240))
PODS = "\n".join(["NAME                     READY   STATUS             RESTARTS   AGE"] + [
    f"api-7d9f8b6c5-{i * 7919 % 99999:05x}        1/1     {'CrashLoopBackOff' if i == 30 else 'Running':<18} "
    f"{17 if i == 30 else 0:<10} {i % 9 + 1}d" for i in range(60)])


class Fold(unittest.TestCase):
    def test_template(self):
        self.assertEqual(line_template("2026-12-01T10:00:05Z GET /items/42 trace=4f9a00c2 api-7d9f8b6c5-x1"),
                         "# GET /items/# trace=# api-#-#")

    def test_log_keeps_error_first_and_last(self):
        out = fold_templates(LOG).split("\n")
        self.assertLess(len(out), 10)
        self.assertTrue(out[0].endswith("trace=4f9a0000c2"))
        text = "\n".join(out)
        self.assertIn("135 similar lines omitted", text)
        self.assertIn("100 similar lines omitted", text)
        err = out.index("2026-12-01T10:02:17Z ERROR db: connection refused (pool exhausted)")
        self.assertTrue(out[err - 1].startswith("2026-12-01T10:02:16Z INFO"))  # the line just before the error
        self.assertTrue(out[err + 1].startswith("2026-12-01T10:02:18Z INFO"))  # and just after it
        self.assertTrue(out[-1].endswith("trace=4f9a00efc2"))                  # last line, timeline intact

    def test_the_odd_one_out_stays(self):
        out = fold_templates(PODS)
        self.assertIn("CrashLoopBackOff", out)
        self.assertIn("NAME", out)
        self.assertLess(len(out), len(PODS) / 4)

    def test_left_alone(self):
        code = "\n".join(f"def handler_{i}(req):\n    return respond(req, {i})\n" for i in range(40))
        numbered = "\n".join(f"{n:6}\tvalue_{n} = {n * 3}" for n in range(1, 80))       # a file read (cat -n)
        few = "\n".join(f"GET /items/{i} 200" for i in range(7)) + "\n" + "\n".join(f"line {w}" for w in "abcdefghij" * 4)
        varied = "\n".join(f"{w} request handled" for w in ("alpha beta gamma delta epsilon zeta eta theta iota kappa "
                                                            "lambda mu nu xi omicron pi rho sigma tau upsilon " * 3).split())
        for text in (code, numbered, few, varied):
            self.assertEqual(fold_templates(text), text, text[:40])
        self.assertTrue(looks_like_file(numbered))


class StackFrames(unittest.TestCase):
    def test_java_keeps_top_frames(self):
        trace = "java.lang.IllegalStateException: boom\n" + "\n".join(
            f"\tat com.example.Handler{i}.step{i}(Handler{i}.java:{i + 10})" for i in range(30))
        out = fold_templates(trace).split("\n")
        self.assertEqual(out[1:3], ["\tat com.example.Handler0.step0(Handler0.java:10)",
                                    "\tat com.example.Handler1.step1(Handler1.java:11)"])
        self.assertIn("28 similar frames omitted", out[3])

    def test_python_keeps_bottom_frames(self):
        trace = ("Traceback (most recent call last):\n" + "\n".join(
            f'  File "app/mod{i}.py", line {i + 3}, in f{i}' for i in range(30)) + "\nValueError: bad value")
        out = fold_templates(trace).split("\n")
        self.assertIn("28 similar frames omitted", out[1])
        self.assertEqual(out[2:], ['  File "app/mod28.py", line 31, in f28', '  File "app/mod29.py", line 32, in f29',
                                   "ValueError: bad value"])


class FoldJsonRows(unittest.TestCase):
    def test_odd_rows_stay_and_original_rebuilds(self):
        import json
        from tokentrim.core import fold_json_rows, json_tables, json_tables_restore
        users = [{"id": 1000 + i, "email": f"user{i}@example.com", "active": i % 10 != 3,
                  "role": "admin" if i == 17 else "reader", "city": "Oslo"} for i in range(60)]
        tab = json_tables(json.dumps({"data": users}, indent=2))
        self.assertEqual(json_tables_restore(json.loads(tab.split("\n", 1)[1]))["data"], users)  # lossless step
        out = fold_json_rows(tab)
        body = json.loads(out.split("\n", 1)[1])["data"]
        self.assertEqual(body["__same__"], {"city": "Oslo"})
        text = json.dumps(body)
        self.assertIn('"admin"', text)                      # the one admin stays
        self.assertEqual(text.count("false"), 2)             # the 6 inactive users: a group, first + last
        self.assertEqual(text.count("similar rows omitted"), 2)
        self.assertIn("user59@example.com", text)            # last row stays
        self.assertIn("similar rows omitted", text)
        self.assertLess(len(out), len(tab) / 2)

    def test_not_a_table_untouched(self):
        from tokentrim.core import fold_json_rows
        self.assertEqual(fold_json_rows('{"a": 1}'), '{"a": 1}')


class FileReadsAreNeverCut(unittest.TestCase):
    def _body(self, tool):
        return {"messages": [
            {"role": "user", "content": "check"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": tool, "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": LOG}]}]}

    def test_read_tool_gets_lossless_only(self):
        for tool in ("Read", "read_file", "mcp__filesystem__read_text_file", "view", "str_replace_based_edit_tool"):
            res = trim_request(self._body(tool), Config.from_level("aggressive"))
            self.assertEqual(res.body["messages"][2]["content"][0]["content"], LOG, tool)

    def test_other_tools_are_folded(self):
        for tool in ("Bash", "mcp__logs__get_logs", "run_tests"):
            res = trim_request(self._body(tool), Config.from_level("balanced"))
            self.assertIn("similar lines omitted", res.body["messages"][2]["content"][0]["content"], tool)

    def test_openai_chat_tool_names(self):
        body = {"messages": [
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_a", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                {"id": "call_b", "type": "function", "function": {"name": "get_logs", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call_a", "content": LOG},
            {"role": "tool", "tool_call_id": "call_b", "content": LOG}]}
        res = trim_request(body, Config.from_level("balanced"))
        self.assertEqual(res.body["messages"][1]["content"], LOG)
        self.assertIn("similar lines omitted", res.body["messages"][2]["content"])

    def test_text_level(self):
        self.assertEqual(trim_text(LOG, Config.from_level("balanced"), lossy=False), LOG)


if __name__ == "__main__":
    unittest.main()
