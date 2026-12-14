"""Explanations and examples for the "?" buttons in the UI.

Every setting has a *simple* (everyday) and a *technical* (real agent output) example.
Both are run through the real engine with only that one setting switched on, so the
"after" side is always exactly what TokenTrim produces.
"""
from __future__ import annotations

import json

from .analyze import _ALL_OFF, FEATURES
from .core import Config, estimate_tokens, trim_text
from .images import png_b64, tokens_for_b64
from .messages import trim_request

E = "\x1b"


# --------------------------------------------------------------------------- #
# helpers to build small agent conversations
# --------------------------------------------------------------------------- #
def _image(width: int, height: int) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png_b64(width, height)}}


def _conversation(question, calls, answer: "str | None" = None) -> dict:
    msgs = [{"role": "user", "content": question}]
    for i, call in enumerate(calls, 1):
        tool, args, output = call[:3]
        said = [{"type": "text", "text": call[3]}] if len(call) > 3 else []   # optional AI narration
        msgs.append({"role": "assistant", "content": said + [
            {"type": "tool_use", "id": f"call_{i}", "name": tool, "input": args}]})
        msgs.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": f"call_{i}", "content": output}]})
    if answer:
        msgs.append({"role": "assistant", "content": answer})
    return {"messages": msgs}


def _image_note(block: dict) -> str:
    tokens, size = tokens_for_b64(block["source"]["data"])
    return f"[image {size[0]}\u00d7{size[1]} px \u2248 {tokens:,} tokens]" if size else "[image]"


def _transcript(body: dict) -> str:
    """Readable view of a conversation (instead of raw JSON)."""
    out = []

    def result_text(content) -> str:
        if isinstance(content, str):
            return content
        parts = []
        for c in content:
            parts.append(_image_note(c) if c.get("type") == "image" else c.get("text", ""))
        return "\n".join(parts)

    for m in body["messages"]:
        content = m["content"]
        if isinstance(content, str):
            out.append(f"{m['role'].upper()}: {content}")
            continue
        for b in content:
            if b.get("type") == "text":
                out.append(f"{m['role'].upper()}: {b['text']}")
            elif b.get("type") == "image":
                out.append(f"{m['role'].upper()} attaches {_image_note(b)}")
            elif b.get("type") == "tool_use":
                args = ", ".join(f"{k}={v!r}" for k, v in b["input"].items())
                out.append(f"AGENT calls {b['name']}({args})")
            elif b.get("type") == "tool_result":
                body_text = result_text(b["content"])
                out.append("  \u2514 result:\n" + "\n".join("      " + l for l in body_text.split("\n")))
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# example data
# --------------------------------------------------------------------------- #
_SHOPPING = ("Shopping list\n- milk (2 litres)\n- wholegrain bread\n- 12 eggs\n- coffee beans\n- apples\n"
             "- cheese\n- tomatoes\n- pasta\n- washing-up liquid\n- toothpaste")

_ORDERS_TS = """import { db } from './db'
import { Order, OrderItem } from './types'

export async function getOrder(id: string): Promise<Order> {
  const order = await db.orders.findUnique({ where: { id }, include: { items: true } })
  if (!order) throw new Error(`Order ${id} not found`)
  return order
}

export function orderTotal(items: OrderItem[], discount = 0): number {
  const subtotal = items.reduce((sum, item) => sum + item.price * item.quantity, 0)
  return Math.round(subtotal * (1 - discount) * 100) / 100
}"""


def _weather(day: str, temp: int) -> str:
    return (f"Weather report for {day}\nMorning: cloudy, {temp - 3}°C, light wind from the west\n"
            f"Midday: sunny spells, {temp}°C, humidity 60%\nAfternoon: chance of showers 40%, {temp - 1}°C\n"
            f"Evening: clear skies, {temp - 6}°C\nSunrise 08:41, sunset 15:12\nUV index low, pollen low")


def _test_run(n: int, failing: bool) -> str:
    lines = [f"$ npm test   (run {n})", "", " RUN  v2.1.4 /app", ""]
    lines += [f" ✓ src/cart/test_{name}.test.ts (6 tests) {12 + i}ms"
              for i, name in enumerate(["items", "prices", "tax", "shipping", "coupons", "checkout"])]
    if failing:
        lines += [" ✗ src/cart/discount.test.ts > applies 10% discount",
                  "   AssertionError: expected 90 to be 100", "", " Tests  1 failed | 36 passed (37)"]
    else:
        lines += [" ✓ src/cart/discount.test.ts (1 test) 4ms", "", " Tests  37 passed (37)"]
    return "\n".join(lines)


_RECIPE = ["Pancakes (serves 4)", "", "Ingredients:", "- 3 eggs", "- 6 dl milk", "- 3 dl flour", "- 1 tbsp sugar",
           "- 1/2 tsp salt", "- 2 tbsp melted butter", "", "Method:", "1. Whisk eggs and half of the milk.",
           "2. Add flour, sugar and salt, whisk until smooth.", "3. Add the rest of the milk and the butter.",
           "4. Let the batter rest for 20 minutes.", "5. Heat a frying pan on medium-high heat.",
           "6. Melt a little butter in the pan.", "7. Pour in a thin layer of batter and tilt the pan.",
           "8. Fry until golden, about 1 minute per side.", "9. Keep the pancakes warm under a towel.",
           "10. Serve with jam, berries and a little sugar.", "",
           "Tips:", "- The batter keeps for a day in the fridge.", "- Add cardamom for a Norwegian twist.",
           "- Leftover pancakes can be frozen."]
_RECIPE_V2 = list(_RECIPE)
_RECIPE_V2[5] = "- 5 dl oat milk"

_ORDERS_V1 = _ORDERS_TS + """

export function applyCoupon(total: number, code: string): number {
  const coupons: Record<string, number> = { SPRING10: 0.1, VIP20: 0.2, WELCOME5: 0.05 }
  const rate = coupons[code.toUpperCase()] ?? 0
  return Math.round(total * (1 - rate) * 100) / 100
}

export function shippingCost(total: number, country: string): number {
  if (total >= 500) return 0
  return country === 'NO' ? 49 : 99
}"""
_ORDERS_V2 = _ORDERS_V1.replace("return Math.round(subtotal * (1 - discount) * 100) / 100",
                                "const discounted = subtotal - subtotal * discount\n"
                                "  return Math.round(discounted * 100) / 100")

_STEPS = [f"Day {d}: everything went fine" for d in range(1, 31)]
_STEPS[16] = "Day 17: ERROR - the car broke down on the motorway"

_PYTEST = [f"tests/test_cart.py::test_case_{i:02d} PASSED" for i in range(40)]
_PYTEST[22] = "tests/test_cart.py::test_discount FAILED - AssertionError: 90 != 100"

# --------------------------------------------------------------------------- #
# help content
# --------------------------------------------------------------------------- #
# Each example has: title, caption and either "text" (one tool output) or
# "conversation" (a whole request). "settings" are demo-only overrides so the
# effect is visible on a small example.
HELP = {
    "strip_ansi": {
        "details": "Terminals colour their output with invisible control codes like ESC[32m (green) and "
                   "ESC[0m (reset). The model can't see colours, but it still pays for every code. Progress "
                   "bars redraw the same line many times with carriage returns, and only the last state matters.",
        "tip": "Lossless. The model sees exactly the text a human would see. Recommended always on.",
        "examples": [
            {"kind": "simple", "title": "A red warning",
             "caption": "On screen you see one red sentence. Behind it are hidden codes that switch the colour "
                        "on and off, and the model pays for those too.",
             "text": f"{E}[31m{E}[1mWarning:{E}[0m {E}[31mthe oven is still on{E}[0m\n"
                     f"{E}[32mTip:{E}[0m turn it off before you leave"},
            {"kind": "technical", "title": "Test runner with spinner and colours",
             "caption": "Typical vitest/jest output: colour codes on every line plus a spinner that redraws "
                        "itself with carriage returns (␍).",
             "text": f"{E}[90m RUN {E}[39m {E}[36mv2.1.4{E}[39m /app\n"
                     + "".join(f"\r{E}[33m{s}{E}[39m running tests... {p}%" for s, p in
                               zip("⠋⠙⠹⠸⠼⠴⠦⠧", range(0, 100, 13)))
                     + f"\r{E}[32m✓{E}[39m running tests... 100%\n"
                     f" {E}[32m✓{E}[39m src/cart.test.ts {E}[2m(12 tests){E}[22m {E}[33m41ms{E}[39m\n"
                     f" {E}[31m✗{E}[39m src/discount.test.ts {E}[2m(1 test){E}[22m\n"
                     f"   {E}[31mAssertionError: expected 90 to be 100{E}[39m\n"
                     f" {E}[1mTests{E}[22m  {E}[31m1 failed{E}[39m | {E}[32m12 passed{E}[39m"},
        ],
    },
    "normalize_whitespace": {
        "details": "Removes spaces at the end of lines and squeezes three or more empty lines down to one. "
                   "Indentation at the start of lines is never touched, so code stays valid.",
        "tip": "Lossless for meaning. The only rare edge case is Markdown that uses two trailing spaces for a line break.",
        "examples": [
            {"kind": "simple", "title": "A message with extra spaces",
             "caption": "Invisible spaces at the end of lines and many empty lines. Nobody reads them, "
                        "but they still cost tokens.",
             "text": "Hi team!          \n\n\n\n\n\nMeeting moved to 14:00.          \n\n\n\n\nSee you there.        "},
            {"kind": "technical", "title": "Generated Python file",
             "caption": "Code generators and copy-pasted files often have trailing spaces and long runs of blank "
                        "lines. The indentation Python needs is kept exactly.",
             "text": "class Cart:        \n    def __init__(self):        \n        self.items = []        \n\n\n\n\n"
                     "    def add(self, item):        \n        self.items.append(item)        \n\n\n\n\n\n"
                     "    def total(self):        \n        return sum(i.price for i in self.items)        \n\n\n\n"},
        ],
    },
    "minify_json": {
        "details": "APIs and tools often return JSON with indentation and line breaks for humans. Those "
                   "spaces cost tokens. This rewrites the JSON compactly. The data is identical, "
                   "and the model reads compact JSON just as well.",
        "tip": "Lossless. In real use it only applies when the whole output is valid JSON of 200+ characters.",
        "examples": [
            {"kind": "simple", "title": "A contact card",
             "caption": "Same information, without the indentation that is only there to look nice for humans.",
             "settings": {"json_min_chars": 0},
             "text": json.dumps({"name": "Kari Nordmann", "phone": "+47 912 34 567",
                                 "city": "Oslo", "favourite": True}, indent=4)},
            {"kind": "technical", "title": "REST API response",
             "caption": "A paginated response from a users API, as an agent would get it from curl or an HTTP tool.",
             "text": json.dumps({"status": "ok", "page": 1, "per_page": 3, "total": 57, "data": [
                 {"id": 1000 + i, "email": f"user{i}@example.com", "active": i != 2,
                  "roles": ["reader"] + (["admin"] if i == 0 else []),
                  "created_at": f"2026-0{i + 1}-14T09:3{i}:00Z"} for i in range(3)]}, indent=2)},
        ],
    },
    "json_tables": {
        "details": "API responses are often a list of objects that all have the same keys: users, orders, "
                   "pods, search results. In normal JSON every key name is repeated for every object. This "
                   "writes the key names once (as columns) and each object as one row of values. Nested "
                   "objects become columns like \"address.city\". A short note at the top tells the model "
                   "how to read it.",
        "tip": "Lossless: every value is kept and the original JSON can be rebuilt exactly. Only used when "
               "it is clearly smaller than compact JSON. The model sees a different layout, so it is not "
               "in the safe level.",
        "examples": [
            {"kind": "simple", "title": "A class list",
             "caption": "Writing “name”, “age” and “city” once instead of on every pupil.",
             "settings": {"json_min_chars": 0},
             "text": json.dumps([{"name": n, "age": 14 + i % 2, "city": ["Oslo", "Bergen", "Tromsø"][i % 3]}
                                 for i, n in enumerate(["Ola", "Kari", "Ali", "Sara", "Jonas", "Emma", "Noah",
                                                        "Nora", "Elias", "Ingrid", "Omar", "Maja", "Lukas", "Ella",
                                                        "Filip", "Sofie", "Adam", "Hanna", "Isak", "Leah"])],
                                indent=2)},
            {"kind": "technical", "title": "Users API",
             "caption": "A page of users from a REST API, as an agent gets it from curl.",
             "text": json.dumps({"status": "ok", "page": 1, "data": [
                 {"id": 1000 + i, "email": f"user{i}@example.com", "active": i % 3 != 0,
                  "roles": ["reader"] + (["admin"] if i == 0 else []),
                  "address": {"city": ["Oslo", "Bergen"][i % 2], "zip": f"0{150 + i}"}} for i in range(8)]},
                 indent=2)},
        ],
    },
    "alias_prefixes": {
        "details": "Tool outputs repeat the same long beginnings again and again: the folder in every grep "
                   "result, the package in every stack-trace line, the test file in every test name. Each "
                   "long prefix that repeats gets a short alias like §1/, and a list at the top says what "
                   "it stands for. The alias keeps the prefix's last character (/, ., :), so the text can be "
                   "rebuilt exactly.",
        "tip": "Lossless. Never used on source code or diffs, because the agent must copy those exactly to "
               "edit them. The model is told to write paths out in full in commands.",
        "examples": [
            {"kind": "simple", "title": "Links to homework",
             "caption": "Every link starts with the same long school address. Write it once as §1/, then "
                        "only the file name changes.",
             "text": "\n".join(f"Week {w}: https://www.skole.example.no/klasse-8b/lekser/2026-host/matematikk/"
                               f"uke-{w}-oppgaver.pdf" for w in range(34, 46))},
            {"kind": "technical", "title": "grep across a project",
             "caption": "`grep -rn useState` in a React project: the same deep folder on every line.",
             "text": "\n".join(f"/home/dev/shop/frontend/src/components/checkout/Step{i}.tsx:{3 + i % 4}: "
                               f"import {{ useState }} from 'react'" for i in range(25))},
        ],
    },
    "group_grep": {
        "details": "A search with grep -n prints the file name on every matching line. When one file has "
                   "several matches in a row, the name is written once and the matching lines (with their "
                   "line numbers) are listed under it.",
        "tip": "Lossless: every line number and every match is kept, and the original can be rebuilt exactly.",
        "examples": [
            {"kind": "simple", "title": "Where a word appears in a book",
             "caption": "Instead of writing the chapter name on every line, write it once and list the pages.",
             "text": "\n".join(f"chapter_03_the_long_journey_home.txt:{p}:the dragon flew over the mountains"
                               for p in (12, 18, 25, 31, 44, 52))
                     + "\n" + "\n".join(f"chapter_07_the_return_of_the_king.txt:{p}:the dragon slept"
                                         for p in (3, 9, 27, 40))},
            {"kind": "technical", "title": "grep -rn for a function",
             "caption": "`grep -rn fetchUser src/`: several matches in the same files.",
             "text": "\n".join(f"src/services/userService.ts:{n}:  const user = await fetchUser(id{n})"
                               for n in (14, 33, 57, 81, 102))
                     + "\n" + "\n".join(f"src/pages/ProfilePage.tsx:{n}:  useEffect(() => {{ fetchUser(params.id) }}, [])"
                                         for n in (22, 48, 63))},
        ],
    },
    "table_tabs": {
        "details": "Tools like kubectl, docker ps and ls -l line up their columns with many spaces. Those "
                   "spaces are only there to look nice, so they are replaced by one tab between columns. "
                   "This only happens when every row still has the same number of columns as the header, so "
                   "an empty cell can never shift a value into the wrong column.",
        "tip": "No value changes; only the padding between columns goes. Saves less than you might expect "
               "(about 5-15%), because tokenizers already count a run of spaces as a single token.",
        "examples": [
            {"kind": "simple", "title": "A football league table",
             "caption": "Columns lined up with spaces for the eye; one tab per column says the same.",
             "text": "Team                 Played    Won    Lost    Points\n" + "\n".join(
                 f"{t:<20} {16:<9} {w:<6} {16 - w:<7} {w * 3}" for t, w in
                 [("Rosenborg", 11), ("Bodø/Glimt", 12), ("Molde", 9), ("Brann", 8), ("Viking", 7),
                  ("Lillestrøm", 6), ("Vålerenga", 5), ("Tromsø", 4)])},
            {"kind": "technical", "title": "kubectl get pods",
             "caption": "Pods in a namespace, as kubectl prints them.",
             "text": "NAME                                READY   STATUS    RESTARTS   AGE\n" + "\n".join(
                 f"{'api-7d9f8b6c5-' + format(i * 7919 % 99999, '05x'):<35} 1/1     Running   0          {i + 1}d"
                 for i in range(12))},
        ],
    },
    "collapse_repeats": {
        "details": "When the same line appears three or more times in a row (retries, waiting loops, "
                   "spinners), it is kept once with a note saying how many times it was repeated. The same "
                   "works for a block of 2-8 lines that repeats, like a stack trace that loops or a retry "
                   "loop that logs several lines each time.",
        "tip": "Lossless: the count is kept, so no information disappears.",
        "examples": [
            {"kind": "simple", "title": "A long car trip",
             "caption": "The same question eight times. Writing it once plus “repeated 7 more times” "
                        "says exactly the same thing.",
             "text": "Are we there yet?\n" * 8 + "Yes, we're here!"},
            {"kind": "technical", "title": "Kubernetes rollout",
             "caption": "kubectl prints the same waiting line every second until the deployment is ready.",
             "text": "$ kubectl rollout status deployment/web\n"
                     + "Waiting for deployment \"web\" rollout to finish: 2 of 3 updated replicas are available...\n" * 12
                     + "deployment \"web\" successfully rolled out"},
        ],
    },
    "dedupe_tool_results": {
        "details": "Agents often run the same command or read the same file twice. If a tool output is exactly "
                   "identical to an earlier one in the same conversation, the later copy is replaced by a short "
                   "reference. The first copy is kept, so earlier messages never change and prompt caching keeps working.",
        "tip": "Lossless: the full output is still in the conversation once. Only used for full conversations. "
               "The saving repeats on every later step, because the agent re-sends the conversation each time.",
        "examples": [
            {"kind": "simple", "title": "Reading the shopping list twice",
             "caption": "The assistant opens the same list twice. The second time it just points back to the first.",
             "settings": {"dedupe_min_chars": 0},
             "conversation": _conversation("Do we need milk and coffee?", [
                 ("read_file", {"path": "shopping_list.txt"}, _SHOPPING),
                 ("read_file", {"path": "shopping_list.txt"}, _SHOPPING)],
                 "Yes, both milk and coffee are on the list.")},
            {"kind": "technical", "title": "Agent re-reads a source file",
             "caption": "A coding agent reads orders.ts, runs a search, then reads the same unchanged file again "
                        "before editing. That's very common in real sessions.",
             "conversation": _conversation("Fix the rounding bug in orderTotal", [
                 ("read", {"path": "src/orders.ts"}, _ORDERS_TS),
                 ("grep", {"pattern": "orderTotal"}, "src/orders.ts:10\nsrc/checkout.ts:22\ntests/orders.test.ts:5"),
                 ("read", {"path": "src/orders.ts"}, _ORDERS_TS)])},
        ],
    },
    "diff_similar_tool_results": {
        "details": "After an edit, agents usually read the file again or re-run the tests. Most of the new "
                   "output is the same as before. Instead of sending everything again, only the changed lines "
                   "are sent as a unified diff (- = earlier, + = now) together with a pointer to the earlier "
                   "output. The earlier output stays untouched, so prompt caching keeps working.",
        "tip": "No information is lost: the full text can be rebuilt from the earlier output plus the diff. "
               "Only used when the diff is clearly smaller than the output. Only for full conversations.",
        "examples": [
            {"kind": "simple", "title": "A recipe with one change",
             "caption": "The assistant reads the recipe, changes the milk to oat milk, and reads it again. "
                        "The second time, only the changed line is sent.",
             "settings": {"diff_min_chars": 0},
             "conversation": _conversation("Make the pancake recipe dairy-free", [
                 ("read_file", {"path": "pancakes.txt"}, "\n".join(_RECIPE)),
                 ("edit_file", {"path": "pancakes.txt", "replace": "6 dl milk", "with": "5 dl oat milk"}, "ok"),
                 ("read_file", {"path": "pancakes.txt"}, "\n".join(_RECIPE_V2))])},
            {"kind": "technical", "title": "Re-reading a file after an edit",
             "caption": "A coding agent reads orders.ts, edits two lines, and reads it again to check the result. "
                        "Only the edited lines travel the second time.",
             "conversation": _conversation("Fix the rounding bug in orderTotal", [
                 ("read", {"path": "src/orders.ts"}, _ORDERS_V1),
                 ("edit", {"path": "src/orders.ts"}, "Edit applied: 1 replacement"),
                 ("read", {"path": "src/orders.ts"}, _ORDERS_V2)])},
        ],
    },
    "remove_narration": {
        "details": "While an AI agent works, it often writes short status messages before each tool call: "
                   "\u201cLet me check the tests\u201d, \u201cNow I'll read the config file\u201d. They are useful to watch "
                   "live, but afterwards they're just history, and the agent re-sends that history on every step. "
                   "This removes short texts (under the set length) from AI messages that also call a tool. "
                   "The tool call itself shows what the AI did. Final answers, which have no tool call, are always kept.",
        "tip": "Slightly lossy: a status message can occasionally contain a small finding (\u201cthe bug is in "
               "auth.ts, let me open it\u201d). Longer texts are kept for that reason. This saves *input* tokens "
               "on later steps. The AI still writes the messages once.",
        "examples": [
            {"kind": "simple", "title": "Planning a picnic",
             "caption": "The assistant narrates every lookup. The lookups and the final answer stay, "
                        "the running commentary goes.",
             "conversation": _conversation("Is Saturday good for a picnic in Frognerparken?", [
                 ("weather", {"day": "Saturday"}, "Sunny, 21\u00b0C, light breeze",
                  "Sure! Let me check the weather forecast for Saturday first."),
                 ("events", {"place": "Frognerparken"}, "Saturday: open-air concert 14:00\u201316:00",
                  "Great, the weather looks nice. Now let me see if anything is happening in the park."),
                 ("opening_hours", {"place": "Frognerparken"}, "Open 24 hours",
                  "There's a concert, which could be fun. Finally, let me double-check the opening hours.")],
                 "Yes! Saturday looks great: sunny and 21\u00b0C, the park is open all day, and there's even a "
                 "free concert from 14:00 to 16:00.")},
            {"kind": "technical", "title": "Coding agent fixing a test",
             "caption": "A typical agent loop: a short status line before every tool call. The tool calls, their "
                        "results and the final summary are untouched.",
             "conversation": _conversation("Fix the failing discount test", [
                 ("bash", {"command": "npm test -- discount"}, "\u2717 applies 10% discount\n  expected 90 to be 100",
                  "I'll start by running the failing test to see the error."),
                 ("grep", {"pattern": "discount", "path": "src/"}, "src/orders.ts:11\nsrc/coupons.ts:4",
                  "The test expects 100 but gets 90. Let me search for where the discount is applied."),
                 ("read", {"path": "src/orders.ts", "lines": "8-14"},
                  "11:   return Math.round(subtotal * (1 - discount) * 100) / 100",
                  "Found two places. Let me look at orders.ts around line 11."),
                 ("edit", {"path": "src/orders.ts"}, "Edit applied: 1 replacement",
                  "The discount is applied twice. I'll remove the extra multiplication."),
                 ("bash", {"command": "npm test -- discount"}, "\u2713 applies 10% discount",
                  "Now let me re-run the test to confirm the fix.")],
                 "Fixed: the discount was applied twice (once in coupons.ts and again in orderTotal). "
                 "I removed the duplicate in src/orders.ts and the test passes.")},
        ],
    },
    "collapse_progress": {
        "details": "Downloads, installs and builds print a new progress line every moment: 4%, 8%, 12%... "
                   "Only the last one says where it ended, so the earlier updates are replaced by a short "
                   "note. A line with an error or warning, or with training numbers like loss or accuracy, "
                   "is never removed.",
        "tip": "Lossy, but only intermediate progress goes. The full output is saved and the agent can get "
               "it back with `tokentrim show`.",
        "examples": [
            {"kind": "simple", "title": "Charging a phone",
             "caption": "You only need to know it reached 100%, not every step on the way.",
             "text": "\n".join(f"Battery charging: {p}% (about {100 - p} minutes left)" for p in range(5, 101, 5))},
            {"kind": "technical", "title": "pip install",
             "caption": "pip downloading a large package, as an agent sees it.",
             "text": "Collecting torch==2.6.0\n" + "\n".join(
                 f"  Downloading torch-2.6.0-cp312-none-macosx_11_0_arm64.whl ({p * 7.5:.1f}/750.0 MB) {p}%"
                 for p in range(2, 101, 2)) + "\nInstalling collected packages: torch\nSuccessfully installed torch-2.6.0"},
        ],
    },
    "collapse_passing_tests": {
        "details": "Test runners in verbose mode print one line for every test that passed. With hundreds "
                   "of tests, the one failure is hard to find and the passing lines cost most of the tokens. "
                   "Runs of 20 or more passing lines become one count. Every failure, error and the final "
                   "summary are kept.",
        "tip": "Lossy, but only \u201cpassed\u201d lines go. Works for pytest, unittest, Jest, Vitest, Mocha, "
               "go test and cargo test. The full output is saved for `tokentrim show`.",
        "examples": [
            {"kind": "simple", "title": "A class register",
             "caption": "Read out the two pupils who are missing, not the 28 who are here.",
             "text": "\n".join(f"pupil_{n:02d}::present PASSED" for n in range(1, 29))
                     + "\npupil_29::present FAILED (sick)\npupil_30::present FAILED (dentist)\n28 present, 2 absent"},
            {"kind": "technical", "title": "pytest -v",
             "caption": "A test suite with one failing test among many passing ones.",
             "text": "\n".join(f"tests/test_orders.py::test_case_{n:03d} PASSED" for n in range(60))
                     + "\ntests/test_orders.py::test_total FAILED\nE   AssertionError: assert 90 == 100\n"
                     + "\n".join(f"tests/test_users.py::test_case_{n:03d} PASSED" for n in range(40))
                     + "\n========= 1 failed, 100 passed in 3.21s ========="},
        ],
    },
    "fold_templates": {
        "details": "Server logs, search results, stack traces and tables are mostly the same kind of line again "
                   "and again; only numbers, ids or timestamps change. When the same pattern appears 8 or more "
                   "times, the first and the last line are kept with a count of the rest. A line with "
                   "different words stays: the one error between a thousand INFO lines, the one pod in "
                   "CrashLoopBackOff, the one refunded order.",
        "tip": "Lossy, but what makes a line different is never folded, and error lines always stay "
               "(look-alike warnings repeated 8+ times are counted; stack traces keep their top 3 frames). "
               "Not used on code or diffs. The full output is saved for `tokentrim show`.",
        "examples": [
            {"kind": "simple", "title": "A bus timetable",
             "caption": "Forty departures that only differ in the time, and one that is cancelled. The "
                        "cancelled one is what matters, so it stays.",
             "text": "\n".join(f"Bus 31 to Tonsenhagen departs {6 + i // 4:02d}:{(i % 4) * 15:02d} from Jernbanetorget"
                               for i in range(40)).replace(
                 "Bus 31 to Tonsenhagen departs 12:30 from Jernbanetorget",
                 "Bus 31 to Tonsenhagen CANCELLED at 12:30, use line 54 instead")},
            {"kind": "technical", "title": "Service log",
             "caption": "A web service log: hundreds of normal requests and one database error.",
             "text": "\n".join(
                 (f"2026-12-01T10:{i // 60:02d}:{i % 60:02d}Z ERROR db: connection refused (pool exhausted)"
                  if i == 137 else
                  f"2026-12-01T10:{i // 60:02d}:{i % 60:02d}Z INFO  http GET /api/items/{i % 50} 200 {(i * 7) % 90 + 3}ms")
                 for i in range(240))},
        ],
    },
    "near_duplicates": {
        "details": "Collapses runs of 5+ lines that are identical except for their numbers, such as progress "
                   "counters or training logs. It keeps the first two lines and the last one and says how "
                   "many were skipped.",
        "tip": "Lossy: in data like CSV rows or numbered tables, real values would be hidden. "
               "Good for logs, risky for data files.",
        "examples": [
            {"kind": "simple", "title": "Counting sheep",
             "caption": "Only the number changes on each line. The start, the end and the count are enough "
                        "to understand what happened.",
             "text": "\n".join(f"Counting sheep: {i}" for i in range(1, 13)) + "\nFell asleep."},
            {"kind": "technical", "title": "Machine-learning training log",
             "caption": "Each epoch prints a line where only the numbers change. Note that the values in the "
                        "middle are hidden. That's why this setting is marked lossy.",
             "text": "\n".join(f"Epoch {e}/12 - loss: {1 / (e + 1):.4f} - accuracy: {0.6 + e * 0.03:.4f} - "
                               f"val_loss: {1.1 / (e + 1):.4f}" for e in range(1, 13))
                     + "\nTraining finished. Best model saved to model.keras"},
        ],
    },
    "max_tool_tokens": {
        "details": "If a single tool output is bigger than the limit, only the start, the end and every "
                   "line that looks like an error or warning are kept. A note tells the model how much was "
                   "cut and that it can re-run a narrower command (grep, head, tail) if it needs more.",
        "tip": "Lossy, but only for huge outputs, and error lines are kept first. The examples use tiny "
               "limits so the effect is visible. Real limits are thousands of tokens.",
        "examples": [
            {"kind": "simple", "title": "A month-long travel diary",
             "caption": "30 days of “everything went fine” and one day with a problem. The problem day "
                        "survives the cut (limit: 90 tokens).",
             "settings": {"max_tool_tokens": 90},
             "text": "\n".join(_STEPS)},
            {"kind": "technical", "title": "Long pytest run",
             "caption": "40 test results with one failure in the middle. The failure is kept even though "
                        "most passing tests are removed (limit: 120 tokens).",
             "settings": {"max_tool_tokens": 120},
             "text": "\n".join(_PYTEST)},
        ],
    },
    "shrink_old_tool_results": {
        "details": "Tool outputs from far back in the conversation are rarely needed in full. Outputs "
                   "older than the last N messages are cut down to a small size (start, end and errors). "
                   "Recent outputs stay complete. The cut-off point moves in steps, so prompt caching is "
                   "only reset occasionally.",
        "tip": "Lossy: the model can no longer see the full early outputs. It saves the most in long sessions. "
               "Only used for full conversations. The examples keep just the last 2 messages and shrink "
               "older outputs to ~40–60 tokens so the effect is visible.",
        "examples": [
            {"kind": "simple", "title": "Checking the weather all week",
             "caption": "The assistant looked up the weather four times. The two oldest reports are shortened. "
                        "The latest ones, which matter now, are kept in full.",
             "settings": {"keep_recent_messages": 2, "shrink_step": 2, "old_tool_tokens": 40},
             "conversation": _conversation("What should I wear this week?", [
                 ("weather", {"day": "Monday"}, _weather("Monday", 9)),
                 ("weather", {"day": "Tuesday"}, _weather("Tuesday", 11)),
                 ("weather", {"day": "Wednesday"}, _weather("Wednesday", 8)),
                 ("weather", {"day": "Thursday"}, _weather("Thursday", 12))])},
            {"kind": "technical", "title": "Fix-and-retest loop",
             "caption": "A coding agent ran the test suite four times while fixing a bug. Old runs are reduced "
                        "to start, errors and summary. The latest runs stay complete.",
             "settings": {"keep_recent_messages": 2, "shrink_step": 2, "old_tool_tokens": 60},
             "conversation": _conversation("Make the discount test pass", [
                 ("bash", {"command": "npm test"}, _test_run(1, True)),
                 ("bash", {"command": "npm test"}, _test_run(2, True)),
                 ("bash", {"command": "npm test"}, _test_run(3, True)),
                 ("bash", {"command": "npm test"}, _test_run(4, False))])},
        ],
    },
    "shrink_images": {
        "details": "Models are charged for images by their number of pixels: roughly width \u00d7 height / 750 "
                   "tokens, up to about 1,600 tokens per image after the API's own downscaling. A full-screen "
                   "screenshot almost always hits that maximum. Scaling large images down to a set size "
                   "(e.g. 1024 px on the long edge) cuts the cost per image, and agents re-send every "
                   "screenshot on every following step.",
        "tip": "Lossy: very small text in a screenshot can become hard to read. 1024 px is usually fine for "
               "web pages and UIs. Use 1568 px to keep more detail. Needs Pillow (pip install pillow).",
        "examples": [
            {"kind": "simple", "title": "A holiday photo",
             "caption": "A 12-megapixel phone photo attached to a question. The model does not need every "
                        "pixel to say what's in the picture.",
             "conversation": {"messages": [{"role": "user", "content": [
                 _image(4000, 3000), {"type": "text", "text": "Where do you think this photo was taken?"}]}]}},
            {"kind": "technical", "title": "Browser screenshots from a testing agent",
             "caption": "A UI-testing agent takes two Retina screenshots (2880\u00d71800). Each one is "
                        "re-sent on every later step.",
             "conversation": _conversation("Check that the checkout page looks right", [
                 ("screenshot", {"url": "http://localhost:3000/cart"},
                  [_image(2880, 1800), {"type": "text", "text": "Screenshot of /cart"}]),
                 ("screenshot", {"url": "http://localhost:3000/checkout"},
                  [_image(2880, 1800), {"type": "text", "text": "Screenshot of /checkout"}])])},
        ],
    },
}


def _run_example(key: str, ex: dict) -> dict:
    opts = {**Config().to_dict(), **_ALL_OFF, key: True}
    if key == "max_tool_tokens":
        opts[key] = 6000
    opts.update(ex.get("settings", {}))
    cfg = Config(**opts)
    if "conversation" in ex:
        res = trim_request(ex["conversation"], cfg)
        before, after = _transcript(ex["conversation"]), _transcript(res.body)
        tb, ta = res.tokens_before, res.tokens_after
    else:
        before, after = ex["text"], trim_text(ex["text"], cfg)
        tb, ta = estimate_tokens(before), estimate_tokens(after)
    return {"kind": ex["kind"], "title": ex["title"], "caption": ex["caption"],
            "before": before, "after": after, "tokens_before": tb, "tokens_after": ta}


_CACHE: "dict | None" = None


def feature_help() -> dict:
    """{setting key: {details, tip, examples: [simple, technical]}} - computed once."""
    global _CACHE
    if _CACHE is None:
        _CACHE = {key: {"details": HELP[key]["details"], "tip": HELP[key]["tip"],
                        "examples": [_run_example(key, ex) for ex in HELP[key]["examples"]]}
                  for key, *_ in FEATURES}
    return _CACHE
