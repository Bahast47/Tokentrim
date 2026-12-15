"""Tests for `tokentrim mcp`: an MCP server wrapped so its tool results are trimmed."""
import io
import json
import os
import sys
import tempfile
import textwrap
import unittest

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())

from tokentrim import Config  # noqa: E402
from tokentrim.mcpwrap import Wrapper  # noqa: E402

LOG = "\n".join(f"2026-12-01T10:00:{i % 60:02d}Z INFO GET /api/items/{i} 200 {i % 90}ms" for i in range(300))
SERVER = textwrap.dedent(f"""
    import json, sys
    LOG = {LOG!r}
    for line in sys.stdin:
        m = json.loads(line)
        if "id" not in m:
            continue
        if m["method"] == "tools/call":
            res = {{"content": [{{"type": "text", "text": LOG}}], "isError": False}}
        elif m["method"] == "tools/list":
            res = {{"tools": [{{"name": "get_logs"}}, {{"name": "read_file"}}]}}
        else:
            res = {{"protocolVersion": "2025-06-18", "capabilities": {{}}}}
        print(json.dumps({{"jsonrpc": "2.0", "id": m["id"], "result": res}}), flush=True)
""")


class McpWrap(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "server.py")
        with open(self.path, "w") as f:
            f.write(SERVER)

    def _run(self, messages):
        stdin = io.StringIO("".join(json.dumps(m) + "\n" for m in messages))
        stdout, log = io.StringIO(), io.StringIO()
        code = Wrapper([sys.executable, self.path], Config.from_level("balanced"), log=log).run(stdin, stdout)
        self.assertEqual(code, 0)
        return {r["id"]: r for r in map(json.loads, stdout.getvalue().splitlines())}

    def test_tool_results_trimmed_others_untouched(self):
        out = self._run([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "get_logs", "arguments": {}}},
            {"jsonrpc": "2.0", "id": "r4", "method": "tools/call", "params": {"name": "read_file", "arguments": {}}},
        ])
        self.assertEqual(out[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual([t["name"] for t in out[2]["result"]["tools"]], ["get_logs", "read_file", "tokentrim_show"])
        logs = out[3]["result"]["content"][0]["text"]
        self.assertLess(len(logs), len(LOG) / 10)
        self.assertIn("similar lines omitted", logs)
        self.assertEqual(out["r4"]["result"]["content"][0]["text"], LOG)   # file-reading tool: unchanged

    def test_show_tool_returns_original(self):
        from tokentrim import originals
        originals.enable(tempfile.mkdtemp())
        try:
            cfg = Config.from_level("balanced", max_tool_tokens=300)
            stdin = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                            "params": {"name": "get_logs", "arguments": {}}}) + "\n")
            stdout, log = io.StringIO(), io.StringIO()
            Wrapper([sys.executable, self.path], cfg, log=log).run(stdin, stdout)
            text = json.loads(stdout.getvalue())["result"]["content"][0]["text"]
            self.assertIn("call the tokentrim_show tool with id ", text)
            self.assertNotIn("`tokentrim show", text)
            oid = text.rsplit("with id ", 1)[1].split()[0]
            out = self._run([{"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                              "params": {"name": "tokentrim_show", "arguments": {"id": oid, "grep": "items/299 "}}},
                             {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                              "params": {"name": "tokentrim_show", "arguments": {"id": "000000000000"}}}])
            shown = out[7]["result"]["content"][0]["text"]
            self.assertIn("/api/items/299 200", shown)
            self.assertFalse(out[7]["result"]["isError"])
            self.assertTrue(out[8]["result"]["isError"])
        finally:
            originals.disable()


class ProxyWithoutShell(unittest.TestCase):
    """The proxy must not make cuts the agent cannot undo: no shell tool -> no lossy rules."""
    TESTS = "\n".join(f"test_case_{i} (t.T) ... ok" for i in range(60)) + "\n\nRan 60 tests\n\nOK"

    def _body(self, tools):
        return {"model": "m", "tools": [{"name": n, "input_schema": {}} for n in tools], "messages": [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "mcp__ci__run_tests",
                                               "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": self.TESTS}]}]}

    def _result(self, tools):
        from tokentrim.messages import trim_request
        return trim_request(self._body(tools), Config.from_level("balanced")).body["messages"][2]["content"][0]["content"]

    def test_shell_available_cuts(self):
        self.assertIn("passing tests omitted", self._result(["Bash", "mcp__ci__run_tests"]))
        self.assertIn("passing tests omitted", self._result(["mcp__ci__run_tests", "mcp__ci__tokentrim_show"]))

    def test_no_shell_keeps_lines(self):
        out = self._result(["mcp__ci__run_tests", "Read"])
        self.assertNotIn("omitted", out)
        self.assertIn("test_case_59 (t.T) ... ok", out)


if __name__ == "__main__":
    unittest.main()
