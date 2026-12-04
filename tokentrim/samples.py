"""Deterministic example inputs for the UI (typical noisy agent tool outputs)."""
from __future__ import annotations

import hashlib
import json

ESC = "\x1b"


def _h(i: int, n: int = 8) -> str:
    return hashlib.md5(str(i).encode()).hexdigest()[:n]


def build_log() -> str:
    g, y, r, b, x = f"{ESC}[32m", f"{ESC}[33m", f"{ESC}[31m", f"{ESC}[1m", f"{ESC}[0m"
    lines = [f"{b}> webapp@2.4.0 build{x}", f"{b}> tsc && vite build{x}", ""]
    lines.append("".join(f"\rBuilding... {p}%" for p in range(0, 101, 5)))
    for i in range(120):
        lines.append(f"{g}✓{x} transformed src/components/Widget{i}.tsx")
    for i in range(40):
        lines.append(f"{y}warning{x}: 'React' is defined but never used   ")
    lines += ["", "", "", f"{r}error{x} TS2345: Argument of type 'string' is not assignable to "
              "parameter of type 'number'.", "  src/api/client.ts:42:17", "", "",
              f"{r}Build failed with 1 error.{x}"]
    return "\n".join(lines)


def npm_install() -> str:
    y, d, x = f"{ESC}[33m", f"{ESC}[2m", f"{ESC}[0m"
    spinner = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    lines = []
    for i in range(12):
        lines.append(f" {y}WARN{x}  deprecated package-{_h(i, 5)}@1.{i}.0: no longer supported")
    for i in range(1, 181):  # pnpm prints a new progress line every few hundred ms
        lines.append(f"Progress: resolved {i * 7}, reused {i * 6}, downloaded {i}, added {max(i * 7 - 40, 0)}")
    lines.append("".join(f"\r{d}{spinner[i % 10]} linking dependencies {i * 4}%{x}" for i in range(26)))
    lines += ["", "", "", f"dependencies:", "+ express 4.19.2", "+ zod 3.23.8", "",
              f"devDependencies:", "+ typescript 5.6.3", "+ vitest 2.1.4", "", "Done in 41.2s"]
    return "\n".join(lines)


def api_json() -> str:
    users = [{"id": 1000 + i, "name": f"User {_h(i, 6)}", "email": f"user{i}@example.com",
              "active": i % 3 != 0, "roles": ["reader"] + (["admin"] if i % 7 == 0 else []),
              "address": {"city": "Oslo", "zip": f"0{150 + i}"}} for i in range(60)]
    return json.dumps({"status": "ok", "page": 1, "total": 60, "data": users}, indent=4)


def test_log() -> str:
    lines = ["============================= test session starts =============================",
             "platform linux -- Python 3.12.1, pytest-8.0.0", "collected 3000 items", ""]
    for i in range(3000):
        name = f"tests/test_module_{i // 100}.py::test_case_{_h(i)}"
        if i == 1717:
            lines += [f"{name} FAILED",
                      "    def test_case_total():",
                      ">       assert order.total() == 100",
                      "E       AssertionError: assert 90 == 100",
                      "tests/test_module_17.py:88: AssertionError"]
        else:
            lines.append(f"{name} PASSED")
    lines += ["", "=========================== short test summary info ===========================",
              "FAILED tests/test_module_17.py::test_case_total - AssertionError: assert 90 == 100",
              "================= 1 failed, 2999 passed in 48.12s ================="]
    return "\n".join(lines)


def conversation() -> str:
    source = "\n".join(f"{n + 1}: " + line for n, line in enumerate(
        ("import { db } from './db'\n\nexport async function getOrder(id: string) {\n"
         "  const order = await db.orders.find(id)\n  if (!order) throw new Error('not found')\n"
         "  return { ...order, total: order.items.reduce((s, i) => s + i.price, 0) }\n}\n" * 12).split("\n")))
    msgs = [{"role": "user", "content": "The order total test fails, please fix it."}]

    def step(i, tool, inp, output):
        msgs.append({"role": "assistant", "content": [
            {"type": "text", "text": f"Let me run {tool}."},
            {"type": "tool_use", "id": f"toolu_{i}", "name": tool, "input": inp}]})
        msgs.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"toolu_{i}", "content": output}]})

    step(1, "bash", {"command": "npm install"}, npm_install())
    step(2, "bash", {"command": "npm test"}, test_log())
    step(3, "read", {"path": "src/orders.ts"}, source)
    step(4, "bash", {"command": "curl localhost:3000/api/users"}, api_json())
    step(5, "read", {"path": "src/orders.ts"}, source)          # same file read twice
    step(6, "bash", {"command": "npm run build"}, build_log())
    step(7, "bash", {"command": "npm test"}, test_log())
    msgs.append({"role": "assistant", "content": "The bug is in the discount calculation; fixing it now."})
    body = {"model": "claude-sonnet", "max_tokens": 4096,
            "system": "You are a coding agent. Use the tools to complete the task.", "messages": msgs}
    return json.dumps(body, indent=2)


SAMPLES = {
    "build_log": ("Build log with colours", build_log),
    "npm_install": ("pnpm install output", npm_install),
    "api_json": ("Pretty-printed JSON API response", api_json),
    "test_log": ("Huge test log (3000 tests, 1 failure)", test_log),
    "conversation": ("Full agent conversation (7 tool calls)", conversation),
}
