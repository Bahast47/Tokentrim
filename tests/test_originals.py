"""Tests for keeping originals: what lossy steps cut can always be fetched back."""
import io
import os
import re
import tempfile
import unittest
from contextlib import redirect_stdout

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())

from tokentrim import Config, trim_request, trim_text  # noqa: E402
from tokentrim import originals, settings  # noqa: E402
from tokentrim.cli import main  # noqa: E402

LOG = "\n".join(f"step {i}: compiled module_{i}.py in {i % 7}ms" for i in range(3000)) + \
      "\nERROR: module_2999.py failed: exit code 2"


def _id(text: str) -> str:
    m = re.search(r"tokentrim show ([0-9a-f]{12})", text)
    assert m, text[-300:]
    return m.group(1)


class Originals(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        originals.enable(self.dir)

    def tearDown(self):
        originals.disable()

    def test_cut_output_is_saved_and_noted(self):
        out = trim_text(LOG, Config.from_level("balanced"))
        self.assertLess(len(out), len(LOG) / 3)
        self.assertIn("ERROR: module_2999.py failed", out)
        oid = _id(out)
        self.assertEqual(originals.load(oid), LOG)       # nothing lossless changed this log
        self.assertTrue(out.endswith("--grep PATTERN for a part)]"))

    def test_same_output_same_note(self):                  # deterministic -> prompt cache keeps working
        cfg = Config.from_level("balanced")
        self.assertEqual(trim_text(LOG, cfg), trim_text(LOG, cfg))

    def test_lossless_changes_are_not_saved(self):
        text = "\x1b[32mok\x1b[0m\n" * 10 + "done"
        out = trim_text(text, Config.from_level("balanced"))
        self.assertNotIn("tokentrim show", out)
        self.assertEqual(os.listdir(self.dir), [])

    def test_option_off(self):
        out = trim_text(LOG, Config.from_level("balanced", keep_originals=False))
        self.assertNotIn("tokentrim show", out)

    def test_show_output_is_never_trimmed_again(self):
        oid = _id(trim_text(LOG, Config.from_level("balanced")))
        shown = originals.render(oid, originals.load(oid))
        self.assertEqual(trim_text(shown, Config.from_level("aggressive")), shown)

    def test_render_lines_and_grep(self):
        text = "\n".join(f"line {i}" for i in range(1, 101))
        r = originals.render("abc", text, lines="10-12")
        self.assertEqual(r.split("\n")[1:], ["10: line 10", "11: line 11", "12: line 12"])
        r = originals.render("abc", text, grep=r"line (5|50)$", context=1)
        self.assertEqual(r.split("\n")[1:], ["4: line 4", "5: line 5", "6: line 6", "--",
                                             "49: line 49", "50: line 50", "51: line 51"])
        self.assertIn("(no matching lines)", originals.render("abc", text, grep="nope"))

    def test_old_history_shrink_is_recoverable(self):
        msgs = []
        for i in range(30):
            msgs += [{"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": "b", "input": {}}]},
                     {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}",
                                                   "content": LOG.replace("step", f"run{i}")}]}]
        res = trim_request({"messages": msgs}, Config.from_level("aggressive"))
        first = res.body["messages"][1]["content"][0]["content"]
        self.assertEqual(originals.load(_id(first)), LOG.replace("step", "run0"))

    def test_bad_ids_rejected(self):
        for bad in ["../../etc/passwd", "ABC", "x" * 12, ""]:
            self.assertIsNone(originals.load(bad))

    def test_prune(self):
        oid = originals.save("old output")
        path = os.path.join(self.dir, oid + ".txt")
        os.utime(path, (0, 0))
        self.assertEqual(originals.prune(self.dir), 1)
        self.assertIsNone(originals.load(oid))


class Disabled(unittest.TestCase):
    def test_nothing_saved_when_not_enabled(self):  # e.g. previews in the settings UI
        originals.disable()
        self.assertNotIn("tokentrim show", trim_text(LOG, Config.from_level("balanced")))


class ShowCommand(unittest.TestCase):
    def test_cli_trim_then_show(self):
        self.assertNotEqual(settings.HOME, os.path.expanduser("~/.tokentrim"))  # temp dir only
        try:
            path = os.path.join(tempfile.mkdtemp(), "log.txt")
            with open(path, "w") as f:
                f.write(LOG)
            buf = io.StringIO()
            with redirect_stdout(buf):
                main(["trim", path, "-q"])
            oid = _id(buf.getvalue())
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(main(["show", oid, "--grep", "ERROR"]), 0)
            self.assertIn("3001: ERROR: module_2999.py failed", buf.getvalue())
            self.assertEqual(main(["show", "0" * 12]), 1)
        finally:
            originals.disable()


if __name__ == "__main__":
    unittest.main()
