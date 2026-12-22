# TokenTrim: week planning

Two-week sprints from January. Every sprint ends with a demo and a retrospective, and the
Kanban board is updated. Columns: Backlog → To do → In progress → Review → Done.
Solo project: all work is done by Bahast47 (see [README](README.md)).

| Week | Dates | Sprint | Goals / deliverables | Owner |
|---|---|---|---|---|
| 49 | 30 Nov – 6 Dec | – | Team registered (deadline 4 Dec; solo project). Subject chosen, prototype built | Bahast47 |
| 50 | 7 – 13 Dec | 0 | **Public repo, README proposal, planning.md, teacher access (deadline 11 Dec).** Kanban board + backlog with must/should/nice labels | Bahast47 |
| 51 | 14 – 20 Dec | 0 | CI pipeline (tests on every PR), branch protection, coding conventions, refine backlog | Bahast47 |
| 52–53 | 21 Dec – 3 Jan | – | Christmas break: optional research (prompt caching, token counting, agent formats) | – |
| 1–2 | 4 – 17 Jan | 1 | Harden trimming engine: configurable rules, exact token counting, test coverage ≥ 80% | Bahast47 |
| | | | Proxy: Anthropic + OpenAI chat/responses, streaming, error handling | Bahast47 |
| | | | Dashboard wireframes + FastAPI skeleton | Bahast47 |
| 3–4 | 18 – 31 Jan | 2 | Dockerfile, stats stored in SQLite | Bahast47 |
| | | | Record real agent sessions as test data | Bahast47 |
| | | | Dashboard: savings per day / session | Bahast47 |
| 5–6 | 1 – 14 Feb | 3 | **CD:** GitHub Actions builds and publishes the Docker image to GitHub Container Registry on `main`. Health endpoint + structured logging | Bahast47 |
| | | | **Mid-term demo:** proxy running in Docker with a live agent | Bahast47 |
| 7–8 | 15 – 28 Feb | 4 | Benchmark harness: replay sessions, measure tokens saved per level | Bahast47 |
| | | | Dashboard served from the same container, reading SQLite | Bahast47 |
| 9–10 | 1 – 14 Mar | 5 | Quality evaluation: run real tasks with and without TokenTrim and compare success | Bahast47 |
| | | | **AI feature:** LLM summarisation of old tool outputs (opt-in level, Anthropic/OpenAI/Ollama) | Bahast47 |
| 11–12 | 15 – 28 Mar | 6 | LLM-as-judge quality guard, cost report in dashboard | Bahast47 |
| | | | Security review (key handling, logging), load/latency test | Bahast47 |
| 13 | 29 Mar – 4 Apr | – | Easter (reduced capacity): buffer for delays | – |
| 14–15 | 5 – 18 Apr | 7 | Nice-to-haves (rules YAML, plugin, PyPI), **feature freeze end of week 15** | Bahast47 |
| 16 | 19 – 25 Apr | – | Bug fixing, final documentation, results report (savings + quality numbers) | Bahast47 |
| 17 | 26 – 30 Apr | – | **Final presentation and delivery** | Bahast47 |

## Definition of done
Code is reviewed in a pull request, CI is green, unit tests are added or updated, docs are
updated, and the issue is moved to *Done* on the board.

## Progress log
| Week | Done | Who | Notes |
|---|---|---|---|
| 49 | Prototype: trimming engine, proxy, CLI, 15 unit tests | Bahast47 | |
| 49 | Settings UI: checkbox per rule, live token/cost overview, example inputs, settings shared with proxy (27 tests) | Bahast47 | |
| 49 | Help pop-ups with a simple + technical example per rule | Bahast47 | |
| 49 | Diff re-reads, screenshot shrinking, real usage + cache-hit tracking, local response cache (45 tests) | Bahast47 | |
| 51 | Any LLM: Gemini + Ollama native formats, provider names (`--upstream gemini`), Vertex AI paths (61 tests) | Bahast47 | Bedrock not supported (signed requests) |
| 51 | Offline + agent A/B benchmark vs caveman (36 runs, all passed: TokenTrim −5%, caveman +82% on short tasks) | Bahast47 | Tasks too short; longer tasks next |
| 51 | Collapse repeating multi-line blocks (stack trace 0% → 99%, lossless); never on diffs/code | Bahast47 | |
| 51 | JSON lists as tables (lossless, balanced+): API JSON 42% → 61%. caveman's 92% drops 50 of 60 rows (recoverable) | Bahast47 | |
| 51 | Keep originals: cut text saved, agent gets it back with `tokentrim show <id>`; balanced cap 12k → 6k, aggressive 6k → 3k (84 tests) | Bahast47 | |
| 51 | Long-task A/B (18 runs, all passed): TokenTrim −4%, caveman +50%. Agent kept outputs small itself (tail/grep), TokenTrim trimmed ~0–4% per request → differences are noise | Bahast47 | Next: measure where outputs are big (other agents/models, no output limits) |
| 51 | Shorten repeated paths: long path/URL/package prefixes → `§1/` aliases + legend (lossless; pytest log 89% → 93%, grep 15%, Java trace 19%) | Bahast47 | |
| 51 | Real-agent alias check: 8 runs, agent saw 16 aliased results, wrote 0 aliases into tool calls or its reply, listed all 30 full paths, all passed | Bahast47 | |
| 51 | rtk added to offline benchmark (real commands via fake programs): rtk 64% with 3 important lines lost (crash-looping pod, 59 of 60 users, final npm line); TokenTrim balanced 66%, nothing lost for good; caveman 17% | Bahast47 | |
| 51 | 4 new rules (grep by file, table tabs, progress lines, passing tests): balanced 66% → 79%, aggressive 83% → 87%, nothing lost for good; docker 16% → 89%, pytest → 100% (103 tests) | Bahast47 | Table tabs only when column count stays the same |
| 51 | Real-agent check of new rules (4 runs, all passed): agent piped tests through tail/grep, so no passing-test lines reached the model; rules not triggered, no harm seen | Bahast47 | Needs a less careful agent/model to exercise the lossy rules |
| 51 | Haiku 5.5 check (8 runs, all passed): Haiku also piped tests through tail; passing-test rule fired once (run passed). Claude Code agents filter output themselves, even on the small model | Bahast47 | Next: test an agent that does not filter |
| 51 | "Plain" agent (Claude Code prompt replaced, output limit raised): Haiku still piped tests through tail by itself → filtering is a model habit, not only the agent's instructions | Bahast47 | Big outputs that the model cannot filter: MCP tools |
| 51 | MCP benchmark (tools return full output, Bash off; Haiku 5.5, 20 runs, all passed): TokenTrim −23% cost, −13% input tokens, −34% cache writes; requests trimmed 25–54%. First clear real-agent saving | Bahast47 | Claude Code itself saves MCP output > ~100 KB to a file |
| 51 | MCP benchmark, all tools (70 runs, all passed). Sonnet 5.5: TokenTrim −47%, caveman +2%. Haiku 5.5: TokenTrim −23%, caveman +15%. rtk: passes MCP results through (its own `pipeline explain`), = direct | Bahast47 | |
| 51 | Fold look-alike lines + JSON rows (odd ones and errors stay), file reads never changed: offline balanced 79% → 95%; beats caveman on JSON (359 vs 378), grep (223 vs 278), Java (162 vs 163) | Bahast47 | |
| 51 | Reply style `--reply-style terse` (~100-token instruction): 291 reply tokens vs caveman 328, "Answer concisely." 446; 40/40 correct | Bahast47 | |
| 51 | MCP wrapper `tokentrim mcp -- <server>`: Sonnet MCP tasks −40%, 10/10 passed (124 tests) | Bahast47 | |
| 51 | Proxy bug found by new `mcp-lossy-recall` task: lossy cuts with no shell = data lost for good (task failed). Proxy now skips recoverable-only cuts when no tool can run `tokentrim show`; MCP wrapper adds a `tokentrim_show` tool (127 tests) | Bahast47 | |
| 51 | Benchmark rerun on current engine, 5 runs/setup (600 runs, 599 passed; 1 caveman fail). Engine tag per run, mean ± sd, 95% bootstrap CI. MCP: wrapper −34% Sonnet / −49% Haiku, proxy −18% / −9% (n.s.), caveman +23% / −1%. Short Sonnet: TokenTrim −24%, terse −29%. Wrapper: 111 cuts, 20 recoveries, all passed | Bahast47 | Earlier MCP proxy −47% came from lossy cuts that could not be undone without a shell |
| 51 | CI: coverage gate (87%, fails < 80%) | Bahast47 | Branch protection: set in GitHub settings |
| 51 | Security hardening: proxy + UI refuse non-localhost binds without `--allow-remote`, 403 for non-local Host/Origin (DNS rebinding, cross-site), owner-only files (0700/0600, old files fixed), `--no-originals`, `--keep-days`, 100 MB request cap, UI security headers (143 tests, 89% coverage) | Bahast47 | Any local process can still use the proxy (needs OS sandboxing) |
| 51 | Settings UI: column headers + hover explanations in "What each setting saves" | Bahast47 | |
| 51 | Exact token counts (`--exact-count`): after each response, original + trimmed request counted with Anthropic `count_tokens` / Gemini `countTokens` (free, own key) or tiktoken o200k for OpenAI; shown in `stats` and UI next to the estimate; trimming unchanged (150 tests, 88% coverage) | Bahast47 | Claude has no public tokenizer; verified against fake upstreams, not yet on the live API |
| 51 | Live test of `--exact-count` (Claude Code, 3 tasks, 6 requests): all counted, 0 failures, 0 rate limits, within ~0.3% of billed input. Found: estimate ~2.7× too low (ignores tool definitions), terse adds 163 tokens/request (net +1% input on short tasks), HEAD /api/hello got 501. Fixed: HEAD/PATCH forwarded, +/- signs in log, idle connection resets no longer logged as errors | Bahast47 | Next: count tool definitions in the estimate; measure terse on longer sessions |
| 51 | Weakness fixes: estimate counts tool definitions (37% → 68% of Claude's real count, percentages now match exact); savings priced with cache discounts (`worth: N full-price input tokens`, $ in UI); tiktoken installed (offline benchmark reproduces stored results exactly). Shorter terse text A/B (Sonnet, 10 questions each): both 10/10, but replies +31% longer (153 → 201 output tokens) for −23 input tokens → kept the current text (153 tests) | Bahast47 | Next: tune the estimator on collected exact counts; decide on terse with a few days of real data |
| 51 | `tokentrim mcp-server` (tools: tokentrim_show, tokentrim_stats) so TokenTrim appears in the agent's MCP list. Cost measured with exact counts: Claude Code +85 (show) / +104 (both) tokens per request, OpenCode +20 (Code Mode). Both tools used successfully by Claude Code and OpenCode (160 tests) | Bahast47 | Found: OpenCode's Claude Agent provider bypassed the proxy (needs `providers.claude-agent.settings.baseURL`); terse adds 163 tokens (+14%) to small side requests like title generation |
| 52 | fastsh comparison: new `mixed-ops` task modelled on fastsh's published task design (django repo search, 60k-line logs, script leaving a 25 s orphan pipe, docs; 18 graded checks; own data). Sonnet 5.5, 5 runs each: stock Claude Code $0.060 ± 0.010, 23 s, 6.4 tool calls, 4/5 passed (1 wrote answers to the wrong folder); TokenTrim $0.063 ± 0.011 (+5%, noise), 5/5. Stock Claude Code on macOS already batches (writes one script), was never stalled by the orphan pipe, and often decoded the script instead of running it. fastsh's Windows baseline: $0.43, 39 s, 11 calls | Bahast47 | fastsh's gains target Windows problems (PowerShell startup, pipe stalls) absent on macOS; a batch tool would not help here. Windows run needed for a true head-to-head |
| 52 | Offline comparison with 6 other compressors (`benchmarks/compare_rivals.py`, same 12 cases, o200k): TokenTrim balanced 95% saved, 0 lost; squeez 87% (7 important lines lost); llmtrim 82% (8 lost); sqz 16% (0 lost, 2 recoverable); headroom 7%*; ctxprune 6%; tare 6% (0 lost). *headroom needs ONNX Runtime (no Intel-Mac build) and never compresses the newest 4 messages by default; re-run on Windows | Bahast47 | squeez installed itself into Claude Code, OpenCode, Codex and Copilot configs on first run (removed, backed up); rivals now run with a throwaway HOME |
| 52 | Fair QA benchmark (`benchmarks/qa_bench.py`): 50 real tool outputs none of the tools were tuned on (own sessions, django commands, loghub), 145 questions written from the originals, answered from each tool's text. Saved / still correct: TokenTrim 66% / 88% (+13 recoverable = 97%), sqz 36% / 89%, caveman 41% / 82%, headroom 20% / 96%*, tare 3% / 97%, ctxprune 0% / 95%, squeez 80% / 58%, llmtrim 83% / 39%, rtk 99% / 3%. Noise ~4 points | Bahast47 | TokenTrim weakest on system logs (24/35 direct, cut log lines recoverable via show); the earlier offline '95%, 0 lost' overstated it |
| 52 | Log improvement attempt, tuned on a separate dev set (20 loghub segments not in the test set): value notes on folded/cut lines (+1 question, noise) and a 10k cap for log-like outputs (dev: 70% → 83% correct, 84% → 76% saved). Did not transfer: first test set 66% → 58% saved for 88% → 90% correct; new fresh test set (17 real outputs from flask, requests, express) 50% → 41% saved, 94% → 92% correct. Reverted. Fresh set, all tools (saved / correct): TokenTrim 50% / 94%, headroom 28% / 92%*, caveman 8% / 90%, sqz 32% / 75%, ctxprune 0% / 98%, tare 0% / 94%, squeez 89% / 50%, llmtrim 85% / 33%, rtk 98% / 0% | Bahast47 | Needle questions in big logs need recovery (`tokentrim show --grep`), not a bigger cap |
