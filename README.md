# TokenTrim: cut AI agent costs, not AI agent quality

> **Case study proposal (draft)** · Glasspaper Academy · Solo project: Bahast47
> Board: [GitHub Project](../../projects) · Plan: [planning.md](planning.md) · Usage: [docs/usage.md](docs/usage.md)

## Subject
AI coding agents (Claude Code, OpenCode, Copilot agents, Cursor) re-send the whole conversation
to the model on every step. Most of that context is **tool output**: build logs, test runs, file
listings and JSON. A lot of it is noise: colour codes, progress bars, repeated lines,
pretty-printed JSON, the same file read twice, or 50,000-token logs where only three error lines
matter. Teams pay for this noise on every request, and it also fills the model's context window.

## Description
**TokenTrim** is a proxy that sits between an AI agent and the LLM API. It compresses the
tool output in every request before forwarding it, **without changing the model's
instructions, the user's messages or the model's own reasoning**. The goal is to save 30–60%
of input tokens **with the same task success rate**, and to measure that claim rather than assume it.

- **Deterministic trimming** keeps provider prompt caching working, so it adds to the caching discount instead of cancelling it.
- **Diff instead of re-read:** when the agent re-reads a file after a small edit, only the changed lines are sent.
- **Screenshot shrinking:** large images are scaled down. Image cost depends on pixels, not on file size.
- **Real numbers:** the proxy reads the token usage the API reports (input, cache reads/writes, output) and shows the real cost and cache-hit rate.
- **Nothing lost for good:** when TokenTrim cuts an output, the original is saved and the agent can get it back with `tokentrim show <id>` (any agent, any LLM), or with the `tokentrim_show` tool the MCP wrapper adds. If an agent has no way to fetch it (no shell), the proxy does not make those cuts.
- **Three levels:** `safe` (lossless), `balanced` (caps huge outputs but keeps head, tail and error lines) and `aggressive`.
- **Dashboard** shows tokens and money saved per user, session and day.
- **Quality guard** is an evaluation harness that replays real agent tasks with and without TokenTrim and compares the results.

## Features
| Must have | Should have | Nice to have |
|---|---|---|
| Trimming engine (ANSI, whitespace, JSON minify, repeat collapse, dedupe, diff re-reads, smart truncation) | Docker image, published by CI/CD to GitHub Container Registry | **AI summarisation** of old tool outputs (LLM via Anthropic/OpenAI API or local Ollama) |
| Proxy that works with any LLM: Anthropic, OpenAI, Gemini, Ollama and every OpenAI-compatible API (OpenRouter, Groq, DeepSeek, Mistral, LM Studio, ...), with streaming | Real usage tracking from API responses (cache hits, cost) in the dashboard | **LLM-as-judge** quality check of trimmed and untrimmed runs |
| CLI (`trim`, `run`, `proxy`, `stats`, `ui`) + settings UI with live savings overview | Stats stored in SQLite | Per-tool rule configuration (YAML) |
| Unit tests + GitHub Actions CI | Benchmark harness (token savings + task success), with a local response cache for free replays | OpenCode / VS Code plugin |
| Documentation | Screenshot/image shrinking | Publish as a PyPI package |
| | Request/latency logging and a health endpoint | |

## Technical details
```
 AI agent ──HTTP──▶ TokenTrim proxy (Docker / local) ──HTTPS──▶ Anthropic / OpenAI API
                         │  trim engine (Python)
                         ├──▶ usage stats (tokens reported by the API) ──▶ Settings & savings UI
                         └──▶ structured logs (latency, errors)
```
- **Language:** Python 3.9+, standard library core (no dependencies). Optional: Pillow for image shrinking.
- **AI inside the app:** a small, cheap LLM (Anthropic/OpenAI API, or a local model via Ollama) summarises old tool outputs. An LLM judge scores answer quality in the evaluation harness.
- **Runs locally:** one Docker container (proxy + dashboard), SQLite for stats. No cloud account is needed; API keys stay on the user's machine.
- **DevOps:** Git and GitHub, feature branches + pull requests with review, GitHub Actions (tests on every PR, build and publish the Docker image to GitHub Container Registry on `main`), GitHub Projects Kanban board.
- **Testing:** `unittest` / pytest unit tests, proxy integration tests against a fake upstream, coverage target ≥ 80%.

## Team & responsibilities
| Member | Main area |
|---|---|
| Bahast47 | Everything: trimming engine, proxy, Docker, CI/CD, dashboard, AI features, tests and evaluation |

Progress and ownership are tracked on the Kanban board (issues labelled `must` / `should` / `nice`,
one milestone per sprint) and in the progress log in [planning.md](planning.md).

## Results so far
All numbers are measured and can be re-run: `python3 benchmarks/compare_tools.py` (offline) and
`python3 benchmarks/agent_ab.py` (real Claude Code sessions). Raw data: [benchmarks/results/](benchmarks/results/).

**Real agent sessions with MCP tools** that return full output (test runs, build logs, service logs, JSON),
6 tasks × 5 runs per setup and model, Claude Code, current engine. Change vs no tool with a 95% bootstrap interval:

| Setup | Sonnet 5.5: cost / run | Haiku 5.5: cost / run | Tasks passed |
|---|---|---|---|
| No tool | $0.073 | $0.008 | 60/60 |
| **TokenTrim MCP wrapper** (`tokentrim mcp --`) | **$0.049 (−34% [−38, −27])** | **$0.004 (−49% [−60, −39])** | **60/60** |
| TokenTrim proxy (balanced) | $0.060 (−18% [−24, −10]) | $0.007 (−9% [−28, +12], not clear) | 60/60 |
| caveman | $0.090 (+23% [+14, +34]) | $0.008 (−1% [−22, +21]) | 60/60 |
| rtk | passes MCP results through unchanged (`rtk pipeline explain`), so same as no tool | | |

For MCP tools, use the wrapper. These agents have no shell, so the proxy skips the cuts the agent could only
undo with `tokentrim show` (otherwise data would be lost: on a task whose answer sat in a passing-test line, the
proxy failed before this fix). The wrapper makes those cuts and adds a `tokentrim_show` tool: across 60 runs it cut
111 results, the agent fetched the original 20 times when it needed it, and every run passed.

**Shell tasks** (5 runs per setup and model): short tasks, Sonnet: TokenTrim −24% [−33, −12], with
`--reply-style terse` −29% [−37, −18], caveman +66%. Haiku: −12% (not clear). Long tasks: within noise for
TokenTrim (Sonnet −7%, Haiku +3%), terse reply style −11% on Haiku, caveman +43% to +52%.

**Offline, 12 typical tool outputs** (o200k tokens; "lost" = an important line is gone for good):

| Tool | Saved | Lost | JSON | grep | Java trace |
|---|---|---|---|---|---|
| **TokenTrim balanced** | **95%** | **0** | **359** tokens | **223** | **162** |
| caveman (offline compressor) | 17% | 0 | 378 | 278 | 163 |
| rtk | 64% | 3 (crash-looping pod, 59 of 60 API rows, final npm line) | 93 (rows dropped) | 4,829 (unchanged) | 1,656 (unchanged) |

**Reply style** (10 developer questions, Sonnet 5.5, a fact check per answer):

| Setup | Correct | Reply tokens | Cost / answer |
|---|---|---|---|
| No instruction | 10/10 | 626 | $0.0161 |
| "Answer concisely." | 10/10 | 446 (−29%) | $0.0144 |
| **TokenTrim `--reply-style terse`** | **10/10** | **291 (−54%)** | **$0.0134** |
| caveman (`/caveman`) | 10/10 | 328 (−48%) | $0.0522 |

**Honest limits.** With shell commands, current models filter output themselves (`| tail`, `grep`), so the savings in
long shell sessions are within noise; caveman costs more there because of its fixed overhead. TokenTrim pays off where large tool results reach the model: MCP and API tools, CI and log tools, and
apps that send tool output straight to an LLM. Claude Code itself saves very large tool results (~100 KB+) to a
file, so the gain is on results below that size. 5 runs per task, setup and model; one agent (Claude Code); the
reply-style table above is an earlier, smaller run.

## Status
Working prototype: trimming engine (18 rules, lossless by default; anything cut is saved and the agent gets it
back with `tokentrim show <id>`), proxy for any LLM provider (Anthropic, OpenAI, Gemini, Ollama, every
OpenAI-compatible API) with real usage tracking, CLI, settings UI (`tokentrim ui`) with a checkbox, a live savings
overview and examples per rule, an MCP wrapper (`tokentrim mcp --`), an optional terse reply style, and a benchmark suite comparing TokenTrim with caveman and rtk. Localhost-only and locked down: Host/Origin checks against DNS rebinding and cross-site requests, owner-only files, optional `--no-originals` (see [docs/usage.md](docs/usage.md#security)). Exact savings with `--exact-count` (provider count endpoints / tiktoken). its own MCP server (`tokentrim mcp-server`). 160 unit tests (CI fails below 80%).
Install: `git clone https://github.com/Bahast47/Tokentrim.git && cd Tokentrim && python3 -m pip install --user . && tokentrim setup` (`setup` adds the MCP server to Claude Code / OpenCode; details and PATH help: [docs/usage.md](docs/usage.md#install)). Run `python3 -m unittest discover -s tests`.
