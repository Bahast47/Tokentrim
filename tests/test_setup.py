"""`tokentrim setup`: registers the MCP server in Claude Code / OpenCode without touching the real configs."""
import json
import os
import subprocess
import tempfile
import unittest

from tokentrim.agents import add_to_opencode_config, setup_claude, setup_opencode
from tokentrim.cli import main

CMD = ["/abs/tokentrim", "mcp-server"]


def no_cmd(_name):
    return None


class FakeRun:
    def __init__(self, get_rc=1, add_rc=0):
        self.calls, self.get_rc, self.add_rc = [], get_rc, add_rc

    def __call__(self, argv, **_kw):
        self.calls.append(argv)
        rc = self.get_rc if argv[2] == "get" else self.add_rc
        return subprocess.CompletedProcess(argv, rc, stdout=b"boom")


class OpenCodeConfig(unittest.TestCase):
    def test_new_layout_and_empty(self):
        for cfg in ({}, {"mcp": {"servers": {"other": {}}}}):
            self.assertTrue(add_to_opencode_config(cfg, CMD))
            self.assertEqual(cfg["mcp"]["servers"]["tokentrim"]["command"], CMD)
            self.assertEqual(cfg["mcp"]["servers"]["tokentrim"]["protocol"], "legacy")

    def test_old_layout(self):
        cfg = {"mcp": {"caveman": {"type": "local", "command": ["x"]}}}
        self.assertTrue(add_to_opencode_config(cfg, CMD))
        self.assertEqual(cfg["mcp"]["tokentrim"], {"type": "local", "command": CMD, "enabled": True})
        self.assertNotIn("servers", cfg["mcp"])

    def test_existing_entry_untouched(self):
        cfg = {"mcp": {"servers": {"tokentrim": {"command": ["mine"]}}}}
        self.assertFalse(add_to_opencode_config(cfg, CMD))
        self.assertEqual(cfg["mcp"]["servers"]["tokentrim"], {"command": ["mine"]})

    def test_writes_file_keeps_other_keys_and_backs_up(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "opencode.json")
        with open(path, "w") as f:
            json.dump({"permissions": [1], "mcp": {"servers": {"a": {}}}}, f)
        msg = setup_opencode(CMD, which=no_cmd, directory=d)
        self.assertIn("registered", msg)
        with open(path) as f:
            cfg = json.load(f)
        self.assertEqual(cfg["permissions"], [1])
        self.assertEqual(set(cfg["mcp"]["servers"]), {"a", "tokentrim"})
        self.assertTrue(os.path.exists(path + ".bak-tokentrim"))
        self.assertIn("already", setup_opencode(CMD, which=no_cmd, directory=d))  # idempotent

    def test_dry_run_writes_nothing(self):
        d = tempfile.mkdtemp()
        self.assertIn("would add", setup_opencode(CMD, dry_run=True, which=no_cmd, directory=d))
        self.assertFalse(os.path.exists(os.path.join(d, "opencode.json")))

    def test_skips_when_not_installed_or_unparseable(self):
        missing = os.path.join(tempfile.mkdtemp(), "nope")
        self.assertIn("not found", setup_opencode(CMD, which=no_cmd, directory=missing))
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "opencode.json"), "w") as f:
            f.write('{ // comment\n "a": 1 }')
        self.assertIn("not plain JSON", setup_opencode(CMD, which=no_cmd, directory=d))
        d2 = tempfile.mkdtemp()
        open(os.path.join(d2, "opencode.jsonc"), "w").close()
        self.assertIn("opencode.jsonc", setup_opencode(CMD, which=no_cmd, directory=d2))


class ClaudeCode(unittest.TestCase):
    def test_not_installed(self):
        self.assertIn("not found", setup_claude(CMD, which=no_cmd))

    def test_adds_with_absolute_command(self):
        run = FakeRun()
        msg = setup_claude(CMD, run=run, which=lambda _n: "claude")
        self.assertIn("registered", msg)
        self.assertEqual(run.calls[1], ["claude", "mcp", "add", "-s", "user", "tokentrim", "--", *CMD])

    def test_already_registered_and_dry_run(self):
        run = FakeRun(get_rc=0)
        self.assertIn("already", setup_claude(CMD, run=run, which=lambda _n: "claude"))
        self.assertEqual(len(run.calls), 1)
        run = FakeRun()
        self.assertIn("would run", setup_claude(CMD, dry_run=True, run=run, which=lambda _n: "claude"))
        self.assertEqual(len(run.calls), 1)

    def test_failure_reported(self):
        self.assertIn("FAILED", setup_claude(CMD, run=FakeRun(add_rc=3), which=lambda _n: "claude"))

    def test_cli_rejects_unknown_agent(self):
        self.assertEqual(main(["setup", "--agents", "cursor"]), 2)


if __name__ == "__main__":
    unittest.main()
