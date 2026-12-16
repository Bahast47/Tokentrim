"""TokenTrim's own MCP server: protocol basics, tokentrim_show, tokentrim_stats, tool selection."""
import io
import json
import os
import tempfile
import unittest

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())  # never touch the real ~/.tokentrim

from tokentrim import originals  # noqa: E402
from tokentrim.cli import main  # noqa: E402
from tokentrim.mcpserver import Server  # noqa: E402


def talk(server, *msgs):
    out = io.StringIO()
    server.run(io.StringIO("\n".join(json.dumps(m) for m in msgs) + "\n"), out)
    return [json.loads(line) for line in out.getvalue().splitlines()]


class McpServer(unittest.TestCase):
    def setUp(self):
        originals.enable(tempfile.mkdtemp())
        self.log = io.StringIO()

    def tearDown(self):
        originals.disable()

    def test_handshake_and_list(self):
        r = talk(Server(["show", "stats"], self.log),
                 {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                 {"jsonrpc": "2.0", "id": 3, "method": "ping"})
        self.assertEqual([m["id"] for m in r], [1, 2, 3])          # no reply to the notification
        self.assertEqual(r[0]["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(r[0]["result"]["serverInfo"]["name"], "tokentrim")
        self.assertEqual([t["name"] for t in r[1]["result"]["tools"]], ["tokentrim_show", "tokentrim_stats"])

    def test_show_returns_original(self):
        oid = originals.save("line one\nline two\nline three")
        r = talk(Server(["show"], self.log), {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                              "params": {"name": "tokentrim_show", "arguments": {"id": oid, "lines": "2"}}})
        text = r[0]["result"]["content"][0]["text"]
        self.assertIn("2: line two", text)
        self.assertFalse(r[0]["result"]["isError"])

    def test_show_unknown_id_is_error(self):
        r = talk(Server(["show"], self.log), {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                              "params": {"name": "tokentrim_show", "arguments": {"id": "000000000000"}}})
        self.assertTrue(r[0]["result"]["isError"])

    def test_stats(self):
        r = talk(Server(["stats"], self.log), {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                               "params": {"name": "tokentrim_stats", "arguments": {}}})
        self.assertIn("text", r[0]["result"]["content"][0])

    def test_only_selected_tools(self):
        r = talk(Server(["show"], self.log),
                 {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                 {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "tokentrim_stats"}})
        self.assertEqual([t["name"] for t in r[0]["result"]["tools"]], ["tokentrim_show"])
        self.assertEqual(r[1]["error"]["code"], -32602)

    def test_errors(self):
        out = io.StringIO()
        Server(["show"], self.log).run(io.StringIO('not json\n{"jsonrpc":"2.0","id":5,"method":"nope"}\n'), out)
        r = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(r[0]["error"]["code"], -32700)
        self.assertEqual(r[1]["error"]["code"], -32601)

    def test_cli_rejects_unknown_tool(self):
        self.assertEqual(main(["mcp-server", "--tools", "show,bogus"]), 2)


if __name__ == "__main__":
    unittest.main()
