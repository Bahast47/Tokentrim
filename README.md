# TokenTrim: cut AI agent costs, not AI agent quality

> **Case study proposal (draft)** · Glasspaper Academy · Team: _Member 1, Member 2, Member 3_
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
- **Three levels:** `safe` (lossless), `balanced` (caps huge outputs but keeps head, tail and error lines) and `aggressive`.
- **Dashboard** shows tokens and money saved per user, session and day.
- **Quality guard** is an evaluation harness that replays real agent tasks with and without TokenTrim and compares the results.

## Features
| Must have | Should have | Nice to have |
|---|---|---|
| Trimming engine (ANSI, whitespace, JSON minify, repeat collapse, dedupe, smart truncation) | Docker image, published by CI/CD to GitHub Container Registry | **AI summarisation** of old tool outputs (LLM via Anthropic/OpenAI API or local Ollama) |
| Proxy for Anthropic + OpenAI APIs, with streaming | Web dashboard for savings statistics | **LLM-as-judge** quality check of trimmed and untrimmed runs |
| CLI (`trim`, `run`, `proxy`, `stats`, `ui`) + settings UI with live savings overview | Stats stored in SQLite | Per-tool rule configuration (YAML) |
| Unit tests + GitHub Actions CI | Benchmark harness (token savings + task success) | OpenCode / VS Code plugin |
| Documentation | Request/latency logging and a health endpoint | Publish as a PyPI package |

## Technical details
```
 AI agent ──HTTP──▶ TokenTrim proxy (Docker / local) ──HTTPS──▶ Anthropic / OpenAI API
                         │  trim engine (Python)
                         ├──▶ SQLite (usage stats) ──▶ Dashboard (FastAPI + HTMX)
                         └──▶ structured logs (latency, errors)
```
- **Language:** Python 3.9+, standard library core (no dependencies). FastAPI for the dashboard.
- **AI inside the app:** a small, cheap LLM (Anthropic/OpenAI API, or a local model via Ollama) summarises old tool outputs. An LLM judge scores answer quality in the evaluation harness.
- **Runs locally:** one Docker container (proxy + dashboard), SQLite for stats. No cloud account is needed; API keys stay on the user's machine.
- **DevOps:** Git and GitHub, feature branches + pull requests with review, GitHub Actions (tests on every PR, build and publish the Docker image to GitHub Container Registry on `main`), GitHub Projects Kanban board.
- **Testing:** `unittest` / pytest unit tests, proxy integration tests against a fake upstream, coverage target ≥ 80%.

## Team & responsibilities
| Member | Main area |
|---|---|
| Member 1 | Trimming engine, unit tests, benchmark harness |
| Member 2 | Proxy, Docker, CI/CD |
| Member 3 | Dashboard, AI features (LLM summarisation), evaluation |

Progress and ownership are tracked on the Kanban board (issues labelled `must` / `should` / `nice`,
one milestone per sprint) and in the progress log in [planning.md](planning.md).

## Status
A working prototype exists: trimming engine, proxy, CLI, a settings UI (`tokentrim ui`) where each
trimming rule is a checkbox and the token and cost savings update live, and 27 passing unit tests.
Run `python3 -m unittest discover -s tests`.
