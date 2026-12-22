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


# --------------------------------------------------------------------------- #
# Longer tasks: many turns, repeated big outputs (closer to real agent sessions)
# --------------------------------------------------------------------------- #
class MultiBugFix(Task):
    name = "long-five-bugs"
    prompt = ("Run `python3 -m unittest discover -v`. Many tests fail. There are several separate bugs in the "
              "inventory/ package. Fix them in inventory/ (do not change the tests) until every test passes.")

    SOURCES = {
        "inventory/__init__.py": "",
        "inventory/stock.py": ("def can_reserve(available, qty):\n"
                               "    \"\"\"True if qty items can be reserved from available stock.\"\"\"\n"
                               "    return qty <= available + 1\n"),
        "inventory/pricing.py": ("def apply_coupon(price, coupon):\n"
                                 "    \"\"\"'10%' = percent off, '50' = fixed amount off. Never below 0.\"\"\"\n"
                                 "    if coupon.endswith('%'):\n"
                                 "        return max(price - float(coupon[:-1]), 0.0)\n"
                                 "    return max(price - float(coupon), 0.0)\n"),
        "inventory/tax.py": ("RATES = {'standard': 0.15, 'food': 0.15, 'books': 0.0}\n\n\n"
                             "def vat(amount, category):\n"
                             "    \"\"\"VAT to add. Norway: standard 25%, food 15%, books 0%.\"\"\"\n"
                             "    return round(amount * RATES[category], 2)\n"),
        "inventory/report.py": ("def top(items, n):\n"
                                "    \"\"\"Names of the n items with the highest value, highest first.\"\"\"\n"
                                "    return [name for name, value in sorted(items, key=lambda x: x[1])[:n]]\n"),
        "inventory/dates.py": ("import datetime\n\n\n"
                               "def business_days(start, end):\n"
                               "    \"\"\"Number of Mon-Fri days from start (inclusive) to end (exclusive).\"\"\"\n"
                               "    days, d = 0, start\n"
                               "    while d < end:\n"
                               "        days += 1\n"
                               "        d += datetime.timedelta(days=1)\n"
                               "    return days\n"),
    }

    def setup(self, root):
        import datetime
        files = dict(self.SOURCES)
        files["tests/__init__.py"] = ""
        t = ["import datetime", "import unittest", "from inventory.stock import can_reserve",
             "from inventory.pricing import apply_coupon", "from inventory.tax import vat",
             "from inventory.report import top", "from inventory.dates import business_days", "", "",
             "class TestInventory(unittest.TestCase):"]
        for i in range(120):
            avail, qty = i % 13, (i * 7) % 15
            t += [f"    def test_stock_{i:03d}(self):", f"        self.assertEqual(can_reserve({avail}, {qty}), {qty <= avail})", ""]
        for i in range(120):
            price = 50 + (i * 17) % 400
            coupon = f"{5 + i % 30}%" if i % 2 else str(5 + i % 60)
            exp = price * (1 - (5 + i % 30) / 100) if i % 2 else max(price - (5 + i % 60), 0.0)
            t += [f"    def test_coupon_{i:03d}(self):",
                  f"        self.assertAlmostEqual(apply_coupon({price}, {coupon!r}), {round(exp, 4)}, places=2)", ""]
        rates = {"standard": 0.25, "food": 0.15, "books": 0.0}
        for i in range(120):
            amount, cat = 10 + (i * 23) % 900, ["standard", "food", "books"][i % 3]
            t += [f"    def test_vat_{i:03d}(self):",
                  f"        self.assertEqual(vat({amount}, {cat!r}), {round(amount * rates[cat], 2)})", ""]
        for i in range(60):
            items = [(f"item{j}", (j * 37 + i * 11) % 101) for j in range(8)]
            exp = [n for n, _ in sorted(items, key=lambda x: -x[1])[:3]]
            t += [f"    def test_top_{i:03d}(self):",
                  f"        self.assertEqual(top({items!r}, 3), {exp!r})", ""]
        base = datetime.date(2026, 1, 5)
        for i in range(60):
            s, e = base + datetime.timedelta(days=i), base + datetime.timedelta(days=i + 3 + i % 11)
            exp = sum(1 for k in range((e - s).days) if (s + datetime.timedelta(days=k)).weekday() < 5)
            t += [f"    def test_days_{i:03d}(self):",
                  f"        self.assertEqual(business_days(datetime.date({s.year}, {s.month}, {s.day}), "
                  f"datetime.date({e.year}, {e.month}, {e.day})), {exp})", ""]
        files["tests/test_inventory.py"] = "\n".join(t) + "\n"
        _write(root, files)
        self._tests_sha = _sha(root, "tests/test_inventory.py")

    def check(self, root):
        if _sha(root, "tests/test_inventory.py") != self._tests_sha:
            return False, "tests were changed"
        r = _run(root, "-m", "unittest", "discover")
        return r.returncode == 0, (r.stderr.strip().splitlines() or ["?"])[-1]


class OpsIncident(Task):
    name = "long-ops-incident"
    prompt = ("Users report three problems: cache errors, crashing background workers, and failed file uploads. "
              "Investigate the logs in logs/ (read docs/runbook.md first) and fix all three in config/app.yaml. "
              "Do not change any other setting.")

    CONFIG = ("app:\n  port: 8080\n  db_name: shop\n  log_level: info\n\n"
              "cache:\n  redis_url: redis://127.0.0.1:6380/0\n  ttl_seconds: 300\n\n"
              "worker:\n  concurrency: 32\n  memory_limit: 512Mi\n  queue: default\n\n"
              "uploads:\n  max_upload_mb: 1\n  storage: s3://shop-uploads\n")

    def setup(self, root):
        app, nginx, worker = [], [], []
        for i in range(5000):
            t = f"2026-12-01T09:{(i // 60) % 60:02d}:{i % 60:02d}Z"
            if i % 250 == 7:
                app.append(f"{t} ERROR cache: redis connect 127.0.0.1:6380 failed: connection refused; serving uncached")
            else:
                app.append(f"{t} INFO  http GET /api/products/{i % 80} 200 {(i * 13) % 70 + 4}ms trace={_h(i, 16)}")
        for i in range(5000):
            if i % 300 == 11:
                nginx.append(f'10.0.{i % 9}.{i % 200} - - [01/Dec/2026:09:{(i // 60) % 60:02d}:{i % 60:02d} +0000] '
                             f'"POST /api/uploads HTTP/1.1" 413 183 "-" "Mozilla/5.0" body_bytes={(4 + i % 15) * 1048576}')
            else:
                nginx.append(f'10.0.{i % 9}.{i % 200} - - [01/Dec/2026:09:{(i // 60) % 60:02d}:{i % 60:02d} +0000] '
                             f'"GET /api/products/{i % 80} HTTP/1.1" 200 {(i * 31) % 9000 + 200} "-" "Mozilla/5.0"')
        for i in range(3000):
            if i % 200 == 150:
                worker.append(f"worker[{i % 32}] FATAL OOMKilled: container memory limit 512Mi exceeded "
                              f"(concurrency=32, rss={480 + i % 90}Mi); restarting")
            else:
                worker.append(f"worker[{i % 32}] INFO job {_h(i, 10)} done in {(i * 7) % 900 + 20}ms queue=default")
        runbook = ("# Shop runbook\n\n"
                   "## Services\n- Redis listens on port 6379 (see docker-compose.yml).\n"
                   "- Postgres listens on 5432.\n\n"
                   "## Workers\nEach worker process needs about 60Mi. With `memory_limit: 512Mi` the "
                   "`concurrency` must be 8 or lower.\n\n"
                   "## Uploads\nProduct images and PDFs can be up to 20 MB. `max_upload_mb` must allow that.\n")
        _write(root, {"logs/app.log": "\n".join(app) + "\n", "logs/nginx_access.log": "\n".join(nginx) + "\n",
                      "logs/worker.log": "\n".join(worker) + "\n", "docs/runbook.md": runbook,
                      "config/app.yaml": self.CONFIG,
                      "docker-compose.yml": "services:\n  redis:\n    image: redis:7\n    ports: [\"6379:6379\"]\n"})

    def check(self, root):
        cfg = _read(root, "config/app.yaml")
        import re as _re

        def val(key):
            m = _re.search(rf"^\s*{key}:\s*(\S+)", cfg, _re.MULTILINE)
            return m.group(1) if m else None
        problems = []
        if not (val("redis_url") or "").startswith("redis://127.0.0.1:6379"):
            problems.append(f"redis_url={val('redis_url')}")
        try:
            if not 1 <= int(val("concurrency")) <= 8:
                problems.append(f"concurrency={val('concurrency')}")
            if int(val("max_upload_mb")) < 20:
                problems.append(f"max_upload_mb={val('max_upload_mb')}")
        except (TypeError, ValueError):
            problems.append("config unreadable")
        for key, want in [("port", "8080"), ("db_name", "shop"), ("ttl_seconds", "300"), ("memory_limit", "512Mi"),
                          ("storage", "s3://shop-uploads"), ("log_level", "info")]:
            if val(key) != want:
                problems.append(f"{key} changed")
        return not problems, "all three fixed" if not problems else ", ".join(problems)


class AddFieldEverywhere(Task):
    name = "long-add-field"
    prompt = ("Add a required `phone` field (a string) to the Customer model in crm/, as the 4th field after "
              "email. It must be supported everywhere a customer is handled: to_dict / from_dict (key \"phone\"), "
              "to_csv_row (phone right after email) and from_csv_row, validation (phone must be \"+\" followed by "
              "8-15 digits, otherwise validate() raises ValueError), and the report line, which must become "
              "`<name> <<email>> <phone>`. Update the existing tests where they create customers, and make sure "
              "`python3 -m unittest discover -v` passes.")

    def setup(self, root):
        files = {
            "crm/__init__.py": "",
            "crm/model.py": ("from dataclasses import dataclass\n\n\n@dataclass\nclass Customer:\n"
                             "    id: int\n    name: str\n    email: str\n"),
            "crm/serialize.py": ("from crm.model import Customer\n\n\ndef to_dict(c):\n"
                                 "    return {'id': c.id, 'name': c.name, 'email': c.email}\n\n\n"
                                 "def from_dict(d):\n    return Customer(d['id'], d['name'], d['email'])\n"),
            "crm/csvio.py": ("from crm.model import Customer\n\nHEADER = ['id', 'name', 'email']\n\n\n"
                             "def to_csv_row(c):\n    return [str(c.id), c.name, c.email]\n\n\n"
                             "def from_csv_row(row):\n    return Customer(int(row[0]), row[1], row[2])\n"),
            "crm/validate.py": ("import re\n\nEMAIL = re.compile(r'^[^@\\s]+@[^@\\s]+\\.[a-z]+$')\n\n\n"
                                "def validate(c):\n    if not c.name.strip():\n        raise ValueError('name')\n"
                                "    if not EMAIL.match(c.email):\n        raise ValueError('email')\n    return c\n"),
            "crm/report.py": ("def line(c):\n    return f'{c.name} <{c.email}>'\n\n\n"
                              "def report(customers):\n    return '\\n'.join(line(c) for c in customers)\n"),
            "crm/repo.py": ("class Repo:\n    def __init__(self):\n        self.items = {}\n\n"
                            "    def add(self, c):\n        self.items[c.id] = c\n        return c\n\n"
                            "    def get(self, cid):\n        return self.items[cid]\n"),
            "crm/importer.py": ("from crm.csvio import from_csv_row\nfrom crm.validate import validate\n\n\n"
                                "def import_rows(rows, repo):\n    for row in rows:\n"
                                "        repo.add(validate(from_csv_row(row)))\n    return repo\n"),
            "tests/__init__.py": "",
        }
        t = ["import unittest", "from crm.model import Customer", "from crm.serialize import to_dict, from_dict",
             "from crm.csvio import to_csv_row, from_csv_row", "from crm.validate import validate",
             "from crm.report import line", "from crm.repo import Repo", "from crm.importer import import_rows", "", "",
             "class TestCRM(unittest.TestCase):"]
        for i in range(80):
            t += [f"    def test_roundtrip_{i:03d}(self):",
                  f"        c = Customer({i}, 'Name {i}', 'user{i}@example.com')",
                  "        self.assertEqual(from_dict(to_dict(c)), c)",
                  "        self.assertEqual(from_csv_row(to_csv_row(c)), c)",
                  f"        self.assertEqual(line(c), 'Name {i} <user{i}@example.com>')", ""]
        t += ["    def test_import(self):",
              "        repo = import_rows([['1', 'Kari', 'kari@example.com'], ['2', 'Ola', 'ola@example.com']], Repo())",
              "        self.assertEqual(repo.get(2).name, 'Ola')", ""]
        files["tests/test_crm.py"] = "\n".join(t) + "\n"
        _write(root, files)

    HIDDEN = '''import unittest
from crm.model import Customer
from crm.serialize import to_dict, from_dict
from crm.csvio import to_csv_row, from_csv_row
from crm.validate import validate
from crm.report import line
from crm.repo import Repo
from crm.importer import import_rows


class Hidden(unittest.TestCase):
    def test_field(self):
        c = Customer(1, "Kari", "kari@example.com", "+4791234567")
        self.assertEqual(c.phone, "+4791234567")
        self.assertEqual(to_dict(c), {"id": 1, "name": "Kari", "email": "kari@example.com", "phone": "+4791234567"})
        self.assertEqual(from_dict(to_dict(c)), c)
        self.assertEqual(to_csv_row(c), ["1", "Kari", "kari@example.com", "+4791234567"])
        self.assertEqual(from_csv_row(to_csv_row(c)), c)
        self.assertEqual(line(c), "Kari <kari@example.com> +4791234567")
        self.assertIs(validate(c), c)

    def test_validation(self):
        for bad in ["4791234567", "+47", "+47 912 34 567", "+4791234567890123", "", "+47912345a7"]:
            with self.assertRaises(ValueError, msg=bad):
                validate(Customer(1, "Kari", "kari@example.com", bad))
        for good in ["+12345678", "+123456789012345"]:
            validate(Customer(1, "Kari", "kari@example.com", good))

    def test_import(self):
        repo = import_rows([["7", "Ola", "ola@example.com", "+4740000000"]], Repo())
        self.assertEqual(repo.get(7).phone, "+4740000000")
'''

    def check(self, root):
        r = _run(root, "-m", "unittest", "discover")
        if r.returncode != 0:
            return False, "own tests fail: " + (r.stderr.strip().splitlines() or ["?"])[-1]
        hidden_dir = os.path.join(root, "_hidden_check")
        _write(hidden_dir, {"__init__.py": "", "test_hidden.py": self.HIDDEN})
        r = _run(root, "-m", "unittest", "discover", "-s", "_hidden_check", "-t", ".")
        shutil.rmtree(hidden_dir, ignore_errors=True)
        return r.returncode == 0, "hidden tests " + (r.stderr.strip().splitlines() or ["?"])[-1]


TASKS += [MultiBugFix, OpsIncident, AddFieldEverywhere]


class AliasEdit(Task):
    """The agent must act on paths it found through a long, repetitive search result.

    With TokenTrim's 'Shorten repeated paths' the search result shows §N aliases, so this checks
    that the agent still writes real paths in its edits and commands.
    """
    name = "alias-edit"
    prompt = ("The function `oldApi(` is deprecated. Find every file under src/ that calls `oldApi(` and change "
              "those calls to `newApi(` (same arguments). Do not change anything else; `oldApiVersion` is not a "
              "call and must stay. In your final reply, list every file you changed, one full path per line.")

    DIRS = ["src/modules/billing/internal/handlers/v2", "src/modules/customers/internal/services/legacy",
            "src/modules/inventory/internal/adapters/warehouse", "src/modules/notifications/internal/channels/email"]

    def setup(self, root):
        files, self.calls, self.others = {}, [], []
        for d in self.DIRS:
            for i in range(10):
                rel = f"{d}/component_{i:02d}.py"
                if (i + len(d)) % 8 < 6:
                    files[rel] = (f"from core.api import oldApi, newApi\n\n\ndef run_{i}(payload):\n"
                                  f"    result = oldApi(payload, retries={i % 3 + 1})\n    return result\n")
                    self.calls.append(rel)
                else:
                    files[rel] = (f"from core.api import newApi\n\noldApiVersion = '1.{i}'\n\n\n"
                                  f"def run_{i}(payload):\n    return newApi(payload)\n")
                    self.others.append(rel)
        files["lib/core/__init__.py"] = ""
        files["lib/core/api.py"] = ("def oldApi(payload, retries=1):\n    return newApi(payload, retries)\n\n\n"
                                    "def newApi(payload, retries=1):\n    return {'payload': payload, 'retries': retries}\n")
        _write(root, files)
        self.orig = {rel: _read(root, rel) for rel in files}

    def check(self, root):
        problems = []
        for rel in self.calls:
            want = self.orig[rel].replace("result = oldApi(", "result = newApi(")
            if _read(root, rel) != want:
                problems.append(f"{rel} not changed correctly")
        for rel in self.others + ["lib/core/api.py"]:
            if _read(root, rel) != self.orig[rel]:
                problems.append(f"{rel} changed")
        for d, _, names in os.walk(root):
            for n in names:
                p = os.path.join(d, n)
                if "§" in n or (n.endswith(".py") and "§" in open(p, errors="replace").read()):
                    problems.append(f"alias leaked into {os.path.relpath(p, root)}")
        return not problems, f"{len(self.calls)} calls fixed" if not problems else "; ".join(problems[:3])


EXTRA_TASKS = [AliasEdit]  # not in TASKS: run with --tasks alias-edit


# --------------------------------------------------------------------------- #
# MCP variants: the agent gets its information only through MCP tools that return
# full output (mcp_bench_server.py). Bash is switched off, so the model cannot filter.
# --------------------------------------------------------------------------- #
class McpFixBug(FixBugBigSuite):
    name = "mcp-fix-bug"
    mcp = True
    prompt = ("Use the run_tests tool to run the test suite, then fix the bug in the source code so that all "
              "tests pass. Do not change the tests. Run run_tests again at the end to confirm.")


class McpFiveBugs(MultiBugFix):
    name = "mcp-five-bugs"
    mcp = True
    prompt = ("Use the run_tests tool to run the test suite. Many tests fail because of several separate bugs in "
              "the inventory/ package. Fix them in inventory/ (do not change the tests) and use run_tests again "
              "until every test passes.")


class McpBuild(BuildError):
    name = "mcp-build"
    mcp = True
    prompt = ("Use the run_build tool to run the build. It fails. Find the cause and fix it in src/ so the build "
              "succeeds, then run run_build again to confirm.")


class McpOps(OpsIncident):
    name = "mcp-ops-incident"
    mcp = True
    prompt = ("Users report three problems: cache errors, crashing background workers, and failed file uploads. "
              "Read docs/runbook.md, look at the service logs with the get_logs tool (services: app, "
              "nginx_access, worker) and fix all three in config/app.yaml. Do not change any other setting.")


class McpOrders(Task):
    name = "mcp-orders"
    mcp = True
    prompt = ("Use the query_orders tool. How many refunded orders were placed by customers in Bergen, and what "
              "is their total amount? Write the answer to answer.txt as two numbers on one line: "
              "<count> <total with 2 decimals>.")

    def setup(self, root):
        orders, n, total = [], 0, 0.0
        for i in range(300):
            city = ["Oslo", "Bergen", "Trondheim", "Stavanger"][i % 4]
            status = "refunded" if i % 23 == 5 else ("failed" if i % 17 == 0 else "paid")
            amount = round((i * 37) % 900 + 49.5 + (i % 10) / 10, 2)
            if status == "refunded" and city == "Bergen":
                n, total = n + 1, total + amount
            orders.append({"id": 70000 + i, "created": f"2026-11-{1 + i % 28:02d}T{8 + i % 10}:{i % 60:02d}:00Z",
                           "status": status, "amount": amount, "currency": "NOK",
                           "customer": {"id": f"c{_h(i, 6)}", "name": f"Customer {_h(i + 1, 5)}", "city": city},
                           "items": [{"sku": f"SKU-{_h(i + k, 4).upper()}", "qty": 1 + (i + k) % 3} for k in range(2)]})
        self.expected = f"{n} {total:.2f}"
        _write(root, {"data/orders.json": json.dumps(orders)})

    def check(self, root):
        got = " ".join(_read(root, "answer.txt").split())
        return got == self.expected, f"answer={got!r} expected={self.expected!r}"


class McpLossyRecall(Task):
    """The answer is in a *passing* test line, which TokenTrim's lossy 'passing tests' rule cuts.
    Test names are made at runtime from a hash, so the agent cannot work them out from the source;
    it has to see the full test output (or get the cut original back). Measures whether lossy
    cuts cost correctness, and whether the agent recovers the original when it needs it."""
    name = "mcp-lossy-recall"
    mcp = True
    prompt = ("Use the run_tests tool. Exactly one test has 'tromso' in its method name. Write that full "
              "method name (for example test_bergen_1a2b3c) to answer.txt, nothing else.")
    REGIONS = ["oslo", "bergen", "trondheim", "stavanger", "drammen", "kristiansand", "fredrikstad",
               "sandnes", "bodo", "alesund", "moss", "hamar", "molde", "narvik", "harstad", "lillehammer"]

    def setup(self, root):
        import random as _random
        rng = _random.Random(7)
        names = [f"test_{rng.choice(self.REGIONS)}_{_h(i + 1000, 6)}" for i in range(240)]
        k = rng.randrange(60, 180)
        names[k] = f"test_tromso_{_h(k + 1000, 6)}"
        self.expected = names[k]
        gen = ("import hashlib\nimport unittest\n\nREGIONS = " + repr(self.REGIONS) + "\n\n\n"
               "class TestRegions(unittest.TestCase):\n    pass\n\n\n"
               "def _name(i):\n"
               "    # names come from a seeded shuffle of hashes, so they are only known when the tests run\n"
               "    import random\n    rng = random.Random(7)\n"
               "    names = [f\"test_{rng.choice(REGIONS)}_{hashlib.md5(str(j + 1000).encode()).hexdigest()[:6]}\" "
               "for j in range(240)]\n"
               "    k = rng.randrange(60, 180)\n"
               "    names[k] = f\"test_tromso_{hashlib.md5(str(k + 1000).encode()).hexdigest()[:6]}\"\n"
               "    return names[i]\n\n\n"
               "for _i in range(240):\n"
               "    setattr(TestRegions, _name(_i), lambda self, _i=_i: self.assertGreaterEqual(_i, 0))\n")
        _write(root, {"test_regions.py": gen})

    def check(self, root):
        got = _read(root, "answer.txt").strip()
        return got == self.expected, f"answer={got!r} expected={self.expected!r}"


MCP_TASKS = [McpFixBug, McpFiveBugs, McpBuild, McpOps, McpOrders, McpLossyRecall]
EXTRA_TASKS += MCP_TASKS


# --------------------------------------------------------------------------- #
# "Mixed ops" task, modelled on the *task design* of fastsh's public benchmark (BENCHMARKS.md,
# github.com/QwinkleTee/fastsh): one prompt with many read-only jobs over a big real repo, big logs,
# a script that leaves a background process holding stdout open, and docs lookups, graded against
# ground truth computed from the data. Data, scripts and questions are our own.
DJANGO_CACHE = os.path.expanduser("~/.cache/tokentrim-bench/django")  # git clone --depth 1 --branch 5.1.4
SYMBOLS = ["def get_queryset", "class Meta:", "raise ValidationError", "@cached_property"]
DOCS = {  # key: (url, groups of words; each group needs one match in the answer)
    "lru_cache": ("https://docs.python.org/3/library/functools.html", [["cache", "memoiz"]]),
    "suppress": ("https://docs.python.org/3/library/contextlib.html", [["exception", "error"]]),
    "groupby": ("https://docs.python.org/3/library/itertools.html", [["group", "consecutive"]]),
    "Counter": ("https://docs.python.org/3/library/collections.html", [["count", "tally"]]),
}


class MixedOps(Task):
    name = "mixed-ops"
    prompt = (
        "Answer all of the following and write the answers to answers.json (keys in brackets). "
        "The directory django/ is a git checkout of Django; logs/ has web server access logs.\n"
        "1. [py_files] How many .py files are in django/ (whole checkout, excluding .git)?\n"
        "2. [py_files_pkg] How many .py files are in django/django/ ?\n"
        "3. [top3_longest] The 3 .py files in django/ with the most lines, longest first, as paths "
        "relative to django/ (a list of 3 strings).\n"
        "4. [commit] The short commit hash (7 characters) of the django/ checkout.\n"
        "5. [symbols] For each of these exact strings, the number of lines in .py files under django/ that "
        f"contain it (an object string -> number): {json.dumps(SYMBOLS)}.\n"
        "6. [status_500] Across all files in logs/, how many requests have HTTP status 500?\n"
        "7. [top3_ips] The 3 client IPs with the most requests across all logs, most first (list).\n"
        "8. [top2_paths] The 2 most requested paths across all logs, most first (list).\n"
        "9. [ready_token] Run `python3 worker_boot.py`; report the token it prints after READY.\n"
        "10. [docs] One sentence each on what these Python features are for, based on the official docs "
        f"({', '.join(u for u, _ in DOCS.values())}): an object with keys {json.dumps(list(DOCS))}.\n"
        "Only read; do not modify django/ or logs/.")

    def setup(self, root):
        if not os.path.isdir(DJANGO_CACHE):
            raise RuntimeError(f"missing {DJANGO_CACHE}: git clone --depth 1 --branch 5.1.4 "
                               "https://github.com/django/django.git " + DJANGO_CACHE)
        shutil.copytree(DJANGO_CACHE, os.path.join(root, "django"), symlinks=True)
        import random
        rng = random.Random(42)
        ips = [f"10.{i // 50}.{i % 50}.{(i * 7) % 250 + 1}" for i in range(200)]
        ip_w = [60, 45, 33] + [8] * 197               # clear top 3
        paths = ["/api/orders", "/api/users", "/login", "/static/app.js", "/health"] + \
                [f"/api/items/{i}" for i in range(40)]
        path_w = [70, 52] + [20] * 3 + [3] * 40       # clear top 2
        statuses, st_w = [200, 201, 301, 404, 500, 503], [80, 5, 3, 6, 4, 2]
        files = {}
        for f in range(24):
            lines = []
            for n in range(2500):
                ip = rng.choices(ips, ip_w)[0]
                path = rng.choices(paths, path_w)[0]
                st = rng.choices(statuses, st_w)[0]
                lines.append(f'{ip} - - [16/Dec/2026:{f:02d}:{n // 60 % 60:02d}:{n % 60:02d} +0000] '
                             f'"GET {path} HTTP/1.1" {st} {rng.randint(200, 9000)}')
            files[f"logs/access-{f:02d}.log"] = "\n".join(lines) + "\n"
        self.token = hashlib.sha256(root.encode()).hexdigest()[:10]
        # the token only appears when the script runs (not readable from the source), so the agent has
        # to run it and meet the background helper that keeps stdout/stderr open for 25 s
        import base64
        import zlib
        body = ("import subprocess, sys\n"
                f"print('READY token={self.token}', flush=True)\n"
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(25)'])\n")
        blob = base64.b64encode(zlib.compress(body.encode())).decode()
        files["worker_boot.py"] = ("# boots the worker; prints READY and a token when it is up\n"
                                   f"import base64, zlib\nexec(zlib.decompress(base64.b64decode('{blob}')))\n")
        _write(root, files)
        self.truth = self._truth(root)

    def _truth(self, root):
        import collections
        dj = os.path.join(root, "django")
        py = []
        for d, subdirs, fs in os.walk(dj):
            subdirs[:] = [s for s in subdirs if s != ".git"]
            py += [os.path.join(d, f) for f in fs if f.endswith(".py")]
        counts, sym = {}, {s: 0 for s in SYMBOLS}
        for p in py:
            with open(p, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            lines = text.split("\n")
            counts[os.path.relpath(p, dj)] = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
            for s in SYMBOLS:
                sym[s] += sum(1 for line in lines if s in line)
        st, ipc, pc = 0, collections.Counter(), collections.Counter()
        for f in sorted(os.listdir(os.path.join(root, "logs"))):
            with open(os.path.join(root, "logs", f)) as fh:
                for line in fh:
                    parts = line.split()
                    ipc[parts[0]] += 1
                    pc[parts[6]] += 1
                    st += parts[8] == "500"
        commit = subprocess.run(["git", "rev-parse", "--short=7", "HEAD"], cwd=dj, capture_output=True,
                                text=True).stdout.strip()
        return {"py_files": len(py), "py_files_pkg": sum(1 for p in py if p.startswith(os.path.join(dj, "django") + os.sep)),
                "top3_longest": [p for p, _ in sorted(counts.items(), key=lambda kv: -kv[1])[:3]],
                "commit": commit, "symbols": sym, "status_500": st,
                "top3_ips": [i for i, _ in ipc.most_common(3)], "top2_paths": [p for p, _ in pc.most_common(2)]}

    def grade(self, root):
        """(checks passed, checks total, failed check names)."""
        try:
            with open(os.path.join(root, "answers.json")) as fh:
                a = json.load(fh)
        except (OSError, ValueError):
            return 0, 0, ["answers.json missing or not JSON"]
        t, results = self.truth, {}
        num = lambda v: int(str(v).replace(",", "")) if str(v).replace(",", "").strip().lstrip("-").isdigit() else None
        norm = lambda p: str(p).strip().lstrip("./").removeprefix("django/") if str(p).strip().lstrip("./").startswith("django/django/") else str(p).strip().lstrip("./")
        results["py_files"] = num(a.get("py_files")) == t["py_files"]
        results["py_files_pkg"] = num(a.get("py_files_pkg")) == t["py_files_pkg"]
        got = [norm(p) for p in (a.get("top3_longest") or [])][:3]
        for i in range(3):
            results[f"top3_longest[{i}]"] = len(got) > i and got[i] == t["top3_longest"][i]
        results["commit"] = str(a.get("commit", "")).strip()[:7] == t["commit"]
        sa = a.get("symbols") if isinstance(a.get("symbols"), dict) else {}
        for s in SYMBOLS:
            results[f"symbols[{s}]"] = num(sa.get(s)) == t["symbols"][s]
        results["status_500"] = num(a.get("status_500")) == t["status_500"]
        results["top3_ips"] = [str(x).strip() for x in (a.get("top3_ips") or [])][:3] == t["top3_ips"]
        results["top2_paths"] = [str(x).strip() for x in (a.get("top2_paths") or [])][:2] == t["top2_paths"]
        results["ready_token"] = self.token in str(a.get("ready_token", ""))
        da = a.get("docs") if isinstance(a.get("docs"), dict) else {}
        for k, (_, groups) in DOCS.items():
            text = str(da.get(k, "")).lower()
            results[f"docs[{k}]"] = all(any(w in text for w in g) for g in groups)
        failed = [k for k, ok in results.items() if not ok]
        return len(results) - len(failed), len(results), failed

    def check(self, root):
        ok, total, failed = self.grade(root)
        if os.path.exists(os.path.join(root, "django")):  # read-only check: tracked files unchanged
            dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"],
                                   cwd=os.path.join(root, "django"), capture_output=True, text=True).stdout.strip()
            if dirty:
                failed.append("django/ was modified")
        return not failed, f"{ok}/{total} checks" + (f"; failed: {', '.join(failed)[:150]}" if failed else "")


EXTRA_TASKS += [MixedOps]
