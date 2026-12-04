# TokenTrim: week planning

Two-week sprints from January. Every sprint ends with a demo and a retrospective, and the
Kanban board is updated. Columns: Backlog → To do → In progress → Review → Done.
M1/M2/M3 = Member 1/2/3 (see [README](README.md)).

| Week | Dates | Sprint | Goals / deliverables | Owner |
|---|---|---|---|---|
| 49 | 30 Nov – 6 Dec | – | Team formed (deadline 4 Dec). Subject chosen, prototype built | All |
| 50 | 7 – 13 Dec | 0 | **Public repo, README proposal, planning.md, teacher access (deadline 11 Dec).** Kanban board + backlog with must/should/nice labels | All |
| 51 | 14 – 20 Dec | 0 | CI pipeline (tests on every PR), branch protection, coding conventions, refine backlog | M2 |
| 52–53 | 21 Dec – 3 Jan | – | Christmas break: optional research (prompt caching, token counting, agent formats) | – |
| 1–2 | 4 – 17 Jan | 1 | Harden trimming engine: configurable rules, exact token counting, test coverage ≥ 80% | M1 |
| | | | Proxy: Anthropic + OpenAI chat/responses, streaming, error handling | M2 |
| | | | Dashboard wireframes + FastAPI skeleton | M3 |
| 3–4 | 18 – 31 Jan | 2 | Dockerfile, stats stored in SQLite | M2 |
| | | | Record real agent sessions as test data | M1 |
| | | | Dashboard: savings per day / session | M3 |
| 5–6 | 1 – 14 Feb | 3 | **CD:** GitHub Actions builds and publishes the Docker image to GitHub Container Registry on `main`. Health endpoint + structured logging | M2 |
| | | | **Mid-term demo:** proxy running in Docker with a live agent | All |
| 7–8 | 15 – 28 Feb | 4 | Benchmark harness: replay sessions, measure tokens saved per level | M1 |
| | | | Dashboard served from the same container, reading SQLite | M3 |
| 9–10 | 1 – 14 Mar | 5 | Quality evaluation: run real tasks with and without TokenTrim and compare success | M1, M3 |
| | | | **AI feature:** LLM summarisation of old tool outputs (opt-in level, Anthropic/OpenAI/Ollama) | M3 |
| 11–12 | 15 – 28 Mar | 6 | LLM-as-judge quality guard, cost report in dashboard | M3 |
| | | | Security review (key handling, logging), load/latency test | M2 |
| 13 | 29 Mar – 4 Apr | – | Easter (reduced capacity): buffer for delays | – |
| 14–15 | 5 – 18 Apr | 7 | Nice-to-haves (rules YAML, plugin, PyPI), **feature freeze end of week 15** | All |
| 16 | 19 – 25 Apr | – | Bug fixing, final documentation, results report (savings + quality numbers) | All |
| 17 | 26 – 30 Apr | – | **Final presentation and delivery** | All |

## Definition of done
Code is reviewed in a pull request, CI is green, unit tests are added or updated, docs are
updated, and the issue is moved to *Done* on the board.

## Progress log
| Week | Done | Who | Notes |
|---|---|---|---|
| 49 | Prototype: trimming engine, proxy, CLI, 15 unit tests | | |
| 49 | Settings UI: checkbox per rule, live token/cost overview, example inputs, settings shared with proxy (27 tests) | | |
| 49 | Help pop-ups with a simple + technical example per rule | | |
| 49 | Diff re-reads, screenshot shrinking, real usage + cache-hit tracking, local response cache (45 tests) | | |
