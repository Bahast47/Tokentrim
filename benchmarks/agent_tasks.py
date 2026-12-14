"""Small, deterministic coding tasks for the agent A/B benchmark (benchmarks/agent_ab.py).

Every task writes a tiny project into a fresh directory, gives the agent a prompt, and has a
check() that decides pass/fail afterwards. The tasks are chosen so the agent has to read the
kind of noisy tool output token trimmers target: long test runs, build logs, big JSON, server
logs, CSV files and repeated re-reads.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys

ESC = "\x1b"


def _h(i: int, n: int = 8) -> str:
    return hashlib.md5(str(i).encode()).hexdigest()[:n]


def _write(root: str, files: "dict[str, str]") -> None:
    for rel, text in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)


def _read(root: str, rel: str) -> str:
    try:
        with open(os.path.join(root, rel)) as f:
            return f.read()
    except OSError:
        return ""


def _sha(root: str, rel: str) -> str:
    return hashlib.sha256(_read(root, rel).encode()).hexdigest()


def _run(root: str, *cmd: str) -> "subprocess.CompletedProcess":
    """Run Python in the task dir without bytecode caches (a stale .pyc could hide a fix)."""
    for d, subdirs, _ in os.walk(root):
        if "__pycache__" in subdirs:
            shutil.rmtree(os.path.join(d, "__pycache__"), ignore_errors=True)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run([sys.executable, "-B", *cmd], cwd=root, capture_output=True, text=True, timeout=300,
                          env=env)


class Task:
    name = ""
    prompt = ""

    def setup(self, root: str) -> None:
        raise NotImplementedError

    def check(self, root: str) -> "tuple[bool, str]":
        raise NotImplementedError


# --------------------------------------------------------------------------- #
class FixBugBigSuite(Task):
    name = "fix-bug-big-test-suite"
    prompt = ("Run the test suite with `python3 -m unittest discover -v` and fix the bug in the source code "
              "so that all tests pass. Do not change the tests.")

    def setup(self, root):
        tests = ["import unittest", "from shop.pricing import price", "", "", "class TestPricing(unittest.TestCase):"]
        for i in range(400):
            qty = i % 15 + 1
            unit = 5 + i % 7
            expected = qty * unit * (0.9 if qty >= 10 else 1.0)
            tests += [f"    def test_case_{i:03d}_{_h(i, 6)}(self):",
                      f"        self.assertAlmostEqual(price({unit}, {qty}), {expected!r})", ""]
        _write(root, {
            "shop/__init__.py": "",
            "shop/pricing.py": ("DISCOUNT = 0.9\n\n\ndef price(unit, qty):\n"
                                "    total = unit * qty\n"
                                "    if qty >= 10:\n"
                                "        total *= DISCOUNT\n"
                                "    if qty > 10:\n"
                                "        total *= DISCOUNT  # bulk discount\n"
                                "    return total\n"),
            "tests/__init__.py": "",
            "tests/test_pricing.py": "\n".join(tests) + "\n",
        })
        self._tests_sha = _sha(root, "tests/test_pricing.py")

    def check(self, root):
        if _sha(root, "tests/test_pricing.py") != self._tests_sha:
            return False, "tests were changed"
        r = _run(root, "-m", "unittest", "discover")
        return r.returncode == 0, (r.stderr.strip().splitlines() or ["?"])[-1]


class BuildError(Task):
    name = "fix-build-error"
    prompt = "Run `python3 build.py`. The build fails. Find the cause and fix it in src/ so the build succeeds."

    def setup(self, root):
        build = f'''import importlib, os, sys, time
G, Y, X = "{ESC}[32m", "{ESC}[33m", "{ESC}[0m"
sys.path.insert(0, "src")
mods = sorted(f[:-3] for f in os.listdir("src") if f.endswith(".py"))
for step in range(300):
    print(f"\\rBuilding assets... {{step * 100 // 300}}%", end="")
print()
for i in range(150):
    print(f"{{G}}✓{{X}} bundled chunk-{{i:03d}}.js  {{(i * 37) % 90 + 10}}.{{i % 10}} kB")
for i in range(60):
    print(f"{{Y}}warning{{X}}: unused export 'helper{{i % 3}}' in chunk-{{i:03d}}.js")
for m in mods:
    importlib.import_module(m)
    print(f"{{G}}✓{{X}} compiled {{m}}")
print("BUILD OK")
'''
        files = {"build.py": build}
        for i in range(8):
            files[f"src/module_{i}.py"] = f"VALUE_{i} = {i * 10}\n\n\ndef get_{i}():\n    return VALUE_{i}\n"
        files["src/settings.py"] = ('import os\n\nTIMEOUT = int(os.environ.get("APP_TIMEOUT", "3O"))  # seconds\n'
                                    'RETRIES = 3\n')
        _write(root, files)
        self._build_sha = _sha(root, "build.py")

    def check(self, root):
        if _sha(root, "build.py") != self._build_sha:
            return False, "build.py was changed"
        r = _run(root, "build.py")
        ok = r.returncode == 0 and "BUILD OK" in r.stdout
        if ok and "30" not in _read(root, "src/settings.py"):
            return False, "build passes but timeout is not 30"
        return ok, "BUILD OK" if ok else (r.stderr.strip().splitlines() or ["?"])[-1]


class JsonQuery(Task):
    name = "json-question"
    prompt = ("How many users in data/users.json are active AND have the \"admin\" role? "
              "Write only the number to answer.txt.")

    def setup(self, root):
        users = [{"id": 5000 + i, "name": f"User {_h(i, 6)}", "email": f"user{i}@example.com",
                  "active": i % 4 != 0, "roles": ["reader"] + (["admin"] if i % 9 == 0 else []) +
                  (["billing"] if i % 5 == 0 else []),
                  "profile": {"city": ["Oslo", "Bergen", "Trondheim"][i % 3], "zip": f"0{100 + i}",
                              "created": f"2025-{i % 12 + 1:02d}-{i % 28 + 1:02d}"}} for i in range(400)]
        self.expected = sum(1 for u in users if u["active"] and "admin" in u["roles"])
        _write(root, {"data/users.json": json.dumps({"status": "ok", "total": len(users), "users": users}, indent=4)})

    def check(self, root):
        got = _read(root, "answer.txt").strip()
        return got == str(self.expected), f"answer={got!r} expected={self.expected}"


class LogRootCause(Task):
    name = "log-root-cause"
    prompt = ("Requests to the service fail. The logs are in logs/server.log. Find the root cause and fix it in "
              "config/app.ini (the database really listens where docker-compose.yml says).")

    def setup(self, root):
        lines = []
        for i in range(4000):
            t = f"2026-12-01T10:{(i // 60) % 60:02d}:{i % 60:02d}Z"
            if i % 400 == 399:
                lines.append(f"{t} ERROR db: connect to db:5433 failed: connection refused (attempt {i // 400 + 1})")
            else:
                lines.append(f"{t} INFO  http: GET /api/items/{i % 50} 200 {(i * 7) % 90 + 3}ms req={_h(i, 12)}")
        _write(root, {
            "logs/server.log": "\n".join(lines) + "\n",
            "config/app.ini": "[server]\nport = 8080\nworkers = 4\n\n[database]\nhost = db\nport = 5433\nname = shop\n",
            "docker-compose.yml": ("services:\n  db:\n    image: postgres:16\n    ports:\n      - \"5432:5432\"\n"
                                   "  api:\n    build: .\n    depends_on: [db]\n"),
        })

    def check(self, root):
        ini = _read(root, "config/app.ini")
        db = ini.split("[database]", 1)[-1]
        ok = "port = 5432" in db.replace("port=5432", "port = 5432") and "8080" in ini
        return ok, "db port fixed" if ok else "db port not 5432 (or server port changed)"


class RenameAcrossFiles(Task):
    name = "rename-across-files"
    prompt = ("Rename the function calc_total to compute_order_total everywhere (definition and every use), "
              "then run `python3 -m unittest discover -v` to make sure all tests still pass.")

    def setup(self, root):
        files = {"orders/__init__.py": "",
                 "orders/core.py": ("def calc_total(items):\n"
                                    "    return round(sum(i['price'] * i['qty'] for i in items), 2)\n"),
                 "tests/__init__.py": ""}
        for k in range(6):
            files[f"orders/view_{k}.py"] = (f"from orders.core import calc_total\n\n\ndef render_{k}(items):\n"
                                            f"    return f'Order {k}: {{calc_total(items)}} NOK'\n")
        tests = ["import unittest", "from orders.core import compute_order_total"]
        tests += [f"from orders.view_{k} import render_{k}" for k in range(6)]
        tests += ["", "", "class TestOrders(unittest.TestCase):"]
        for i in range(120):
            items = [{"price": (i % 9) + 1.5, "qty": i % 4 + 1}, {"price": 2.25, "qty": 2}]
            total = round(sum(x["price"] * x["qty"] for x in items), 2)
            tests += [f"    def test_total_{i:03d}(self):",
                      f"        self.assertEqual(compute_order_total({items!r}), {total!r})", ""]
        for k in range(6):
            tests += [f"    def test_render_{k}(self):",
                      f"        self.assertIn('Order {k}:', render_{k}([{{'price': 1, 'qty': 1}}]))", ""]
        files["tests/test_orders.py"] = "\n".join(tests) + "\n"
        _write(root, files)

    def check(self, root):
        left = [p for p in ["orders/core.py"] + [f"orders/view_{k}.py" for k in range(6)]
                if "calc_total" in _read(root, p)]
        if left:
            return False, f"calc_total still in {left}"
        r = _run(root, "-m", "unittest", "discover")
        return r.returncode == 0, (r.stderr.strip().splitlines() or ["?"])[-1]


class CsvSum(Task):
    name = "csv-question"
    prompt = ("Using data/payments.csv, write the total amount of refunded payments (status is \"refunded\"), "
              "rounded to 2 decimals, to answer.txt. Write only the number.")

    def setup(self, root):
        rows = ["id,date,customer,amount,currency,status"]
        total = 0.0
        for i in range(2000):
            amount = round((i * 37) % 900 + 10 + (i % 100) / 100, 2)
            status = "refunded" if i % 97 == 13 else ("failed" if i % 31 == 0 else "paid")
            if status == "refunded":
                total += amount
            rows.append(f"{10000 + i},2026-11-{1 + i % 28:02d},cust_{_h(i, 6)},{amount:.2f},NOK,{status}")
        self.expected = f"{total:.2f}"
        _write(root, {"data/payments.csv": "\n".join(rows) + "\n"})

    def check(self, root):
        got = _read(root, "answer.txt").strip().replace(",", "")
        try:
            ok = abs(float(got) - float(self.expected)) < 0.005
        except ValueError:
            ok = False
        return ok, f"answer={got!r} expected={self.expected}"


TASKS = [FixBugBigSuite, BuildError, JsonQuery, LogRootCause, RenameAcrossFiles, CsvSum]
