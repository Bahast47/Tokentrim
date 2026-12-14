"""Tests for: group grep results, table tabs, progress lines, passing tests."""
import os
import tempfile
import unittest

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())

from tokentrim import Config, trim_text  # noqa: E402
from tokentrim.core import (collapse_passing_tests, collapse_progress, group_grep, grep_ungroup,  # noqa: E402
                            table_tabs)

GREP = "\n".join([f"src/services/user.ts:{n}:  fetchUser(id)" for n in (3, 9, 27)]
                 + ["src/pages/Home.tsx:12:  fetchUser(1)"]
                 + [f"src/pages/Profile.tsx:{n}-  // context line {n}" for n in (40, 41)]
                 + [f"src/pages/Profile.tsx:{n}:  fetchUser(p)" for n in (42,)])


class GroupGrep(unittest.TestCase):
    def test_grouped_and_lossless(self):
        out = group_grep(GREP)
        self.assertEqual(out.split("\n")[:4], ["src/services/user.ts:", "  3:  fetchUser(id)",
                                               "  9:  fetchUser(id)", "  27:  fetchUser(id)"])
        self.assertIn("src/pages/Home.tsx:12:  fetchUser(1)", out)   # single match stays as it was
        self.assertIn("  40-  // context line 40", out)              # grep -C context lines keep their '-'
        self.assertEqual(grep_ungroup(out), GREP)

    def test_not_grep_output(self):
        for text in ["just some text\nwith lines\nand more\nlines here", "a:1:x\nb:2:y\nplain\nplain\nplain\nplain"]:
            self.assertEqual(group_grep(text), text)


class TableTabs(unittest.TestCase):
    KUBECTL = ("NAME              READY   STATUS             RESTARTS   AGE\n"
               "api-1             1/1     Running            0          3d\n"
               "api-2             0/1     CrashLoopBackOff   17         3d\n"
               "worker-1          1/1     Running            2          5h\n"
               "worker-2          1/1     Running            0          5h")

    def test_columns_kept(self):
        out = table_tabs(self.KUBECTL)
        rows = [r.split("\t") for r in out.split("\n")]
        self.assertTrue(all(len(r) == 5 for r in rows))
        self.assertEqual(rows[2], ["api-2", "0/1", "CrashLoopBackOff", "17", "3d"])

    def test_empty_cell_never_shifts_columns(self):
        docker = ("CONTAINER ID   IMAGE     STATUS        PORTS                  NAMES\n"
                  "a1b2c3d4e5f6   api:1     Up 3 hours    0.0.0.0:80->80/tcp     api\n"
                  "b2c3d4e5f6a1   worker    Up 3 hours                           worker\n"
                  "c3d4e5f6a1b2   db:16     Up 5 hours    5432/tcp               db\n"
                  "d4e5f6a1b2c3   cache     Up 5 hours    6379/tcp               cache")
        out = table_tabs(docker)
        self.assertNotIn("\tworker\t", out.replace("worker\tworker", ""))  # worker row must not lose a column
        for row in out.split("\n"):
            if "\t" in row:
                self.assertEqual(len(row.split("\t")), 5, row)

    def test_prose_untouched(self):
        text = "This  is  a sentence with  double spaces.\nAnother  line.\nThird  line here.\nFourth  one."
        self.assertEqual(table_tabs(text), text)


class Progress(unittest.TestCase):
    def test_keeps_last_update(self):
        text = "Pulling image\n" + "\n".join(f"layer 3f9a1c0d2b7e: downloading {p}% ({p * 3} MB)" for p in range(0, 101, 5)) + "\nDone"
        out = collapse_progress(text).split("\n")
        self.assertEqual(out, ["Pulling image", "[tokentrim: 20 earlier progress updates omitted]",
                               "layer 3f9a1c0d2b7e: downloading 100% (300 MB)", "Done"])

    def test_metrics_errors_and_data_untouched(self):
        training = "\n".join(f"epoch {e}: loss 0.{90 - e} accuracy {60 + e}%" for e in range(20))
        errors = "\n".join(f"retry {i}: download failed: timeout after {i}s (50%)" for i in range(10))
        rows = "\n".join(f"order {i}, amount {i * 3} NOK" for i in range(30))   # numbers but no progress hint
        for text in (training, errors, rows):
            self.assertEqual(collapse_progress(text), text)

    def test_short_runs_untouched(self):
        text = "\n".join(f"downloading {p}%" for p in (25, 50, 75, 100))
        self.assertEqual(collapse_progress(text), text)


class PassingTests(unittest.TestCase):
    def test_pytest(self):
        text = ("\n".join(f"tests/test_a.py::test_{i} PASSED" for i in range(30))
                + "\ntests/test_a.py::test_total FAILED\nE   AssertionError: assert 90 == 100\n"
                + "\n".join(f"tests/test_b.py::test_handles_error_{i} PASSED" for i in range(25))
                + "\n==== 1 failed, 55 passed in 1.2s ====")
        out = collapse_passing_tests(text)
        self.assertEqual(out.split("\n"), ["[tokentrim: 30 passing tests omitted]", "tests/test_a.py::test_total FAILED",
                                           "E   AssertionError: assert 90 == 100",
                                           "[tokentrim: 25 passing tests omitted]",
                                           "==== 1 failed, 55 passed in 1.2s ===="])

    def test_other_runners(self):
        runners = {
            "unittest": "\n".join(f"test_{i} (tests.test_x.T.test_{i}) ... ok" for i in range(25)),
            "jest": "\n".join(f"    ✓ renders item {i} (3 ms)" for i in range(25)),
            "go": "\n".join(f"=== RUN   TestX{i}\n--- PASS: TestX{i} (0.00s)" for i in range(15)),
            "cargo": "\n".join(f"test tests::case_{i} ... ok" for i in range(25)),
        }
        for name, text in runners.items():
            self.assertTrue(collapse_passing_tests(text).startswith("[tokentrim:"), name)

    def test_small_suites_untouched(self):
        text = "\n".join(f"tests/test_a.py::test_{i} PASSED" for i in range(19))
        self.assertEqual(collapse_passing_tests(text), text)


class Levels(unittest.TestCase):
    def test_safe_has_none_balanced_has_all(self):
        safe, bal = Config.from_level("safe"), Config.from_level("balanced")
        for key in ("group_grep", "table_tabs", "collapse_progress", "collapse_passing_tests"):
            self.assertFalse(getattr(safe, key), key)
            self.assertTrue(getattr(bal, key), key)
        self.assertEqual(trim_text(GREP, safe), GREP)


if __name__ == "__main__":
    unittest.main()
