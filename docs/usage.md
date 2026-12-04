# tokentrim

Cuts the input tokens an AI agent spends without hiding anything the model needs.

Most of an agent's context is **tool output**: build logs, test runs, `ls`, file
reads, JSON from APIs. Much of that is noise, such as ANSI colour codes,
progress bar redraws, repeated lines, pretty-printed JSON, the same output read
twice, or 50k-token logs where only the errors matter. tokentrim only removes
that noise. It never changes system prompts, user messages, thinking, tool
calls or final answers. Only in `aggressive` (or when you tick the box) does it
also drop short AI progress messages like "Let me run the tests..." from the history.

No dependencies (Python ≥ 3.9). `pip install tiktoken` gives exact token counts.

## Levels

| level | what it does | info loss |
|---|---|---|
| `safe` | strip ANSI/progress redraws, trailing whitespace, extra blank lines; minify JSON; collapse identical repeated lines; dedupe identical tool outputs | none (semantically lossless) |
| `balanced` (default) | safe + cap any single tool output at 12k tokens, keeping the head, the tail and every error/warning line, with a note telling the model how to get the rest | only in huge outputs |
| `aggressive` | balanced + 6k cap, collapse runs of lines that differ only by numbers, shrink tool outputs older than the last 8 messages to 800 tokens, shrink screenshots, remove short AI progress messages next to tool calls | moderate |

### Built to keep performance
- **Deterministic.** The same message always trims the same way, so **prompt caching keeps working**. Dedupe replaces the *later* copy, never the earlier one, so cached prefixes stay valid. In aggressive mode the "old history" boundary moves in steps of 10 messages, so the cache is only invalidated occasionally.
- **Errors survive truncation.** Lines matching error/exception/fail/warn/traceback/... in the middle of a truncated output are kept.
- **The model knows what was cut.** Truncation markers say how much was omitted and suggest re-running a narrower command.
- **Data stays intact by default.** Number-only variations (CSV rows, line-numbered files) are only collapsed in `aggressive`.

## Usage

```sh
# 0. Settings UI: tick the rules you want, see the savings live, save them for the proxy
tokentrim ui                                         # opens http://127.0.0.1:8790

# 1. Proxy: trims every request your agent sends (Anthropic, OpenAI chat & responses)
tokentrim proxy --upstream https://api.anthropic.com --port 8787   # uses the settings saved in the UI
export ANTHROPIC_BASE_URL=http://127.0.0.1:8787     # then start your agent
tokentrim stats                                      # savings + real usage reported by the API

# Local response cache (benchmarks/tests only): identical requests are answered from disk
tokentrim proxy --cache ./replay-cache

# OpenAI-compatible:
tokentrim proxy --upstream https://api.openai.com --port 8788
export OPENAI_BASE_URL=http://127.0.0.1:8788/v1

# 2. Wrap noisy commands (useful in agent instructions / AGENTS.md)
tokentrim run -- npm test          # trimmed output, original exit code
make 2>&1 | tokentrim trim -l aggressive

# 3. Offline: trim a saved request / message list
tokentrim messages request.json > trimmed.json
tokentrim count somefile.log
```

Python API:

```python
from tokentrim import trim_request, trim_text, Config
res = trim_request(body, Config.from_level("balanced"))
print(res.tokens_before, res.tokens_after, res.percent)
```

## Tests

```sh
python3 -m unittest discover -s tests
```

## Verify "same performance" on your own work
Token savings are easy to measure. Quality is not. Run a few real tasks with and
without the proxy (or with `safe` vs. `balanced`) and compare the results. If
something breaks, `safe` is the zero-loss fallback.
