# tokentrim

Cuts the input tokens an AI agent spends without hiding anything the model needs.

Most of an agent's context is **tool output**: build logs, test runs, `ls`, file
reads, JSON from APIs. Much of that is noise, such as ANSI colour codes,
progress bar redraws, repeated lines, pretty-printed JSON, the same output read
twice, or 50k-token logs where only the errors matter. tokentrim only removes
that noise. It never changes system prompts, user messages, thinking, tool
calls or final answers. Only in `aggressive` (or when you tick the box) does it
also drop short AI progress messages like "Let me run the tests..." from the history.

## Install

Needs Python 3.9 or newer and git. No other dependencies.

```sh
git clone https://github.com/Bahast47/Tokentrim.git
cd Tokentrim
python3 -m pip install --user .             # or inside a virtualenv: pip install .
python3 -m pip install --user tiktoken      # optional: exact OpenAI counts, better estimates
tokentrim --version
tokentrim setup                             # add TokenTrim's MCP server to Claude Code / OpenCode
```

`tokentrim setup` registers `tokentrim mcp-server` (see [below](#tokentrims-own-mcp-server)) in every
agent it finds: Claude Code via `claude mcp add -s user`, OpenCode in `~/.config/opencode/opencode.json`
(a backup is saved as `opencode.json.bak-tokentrim`). It writes the full path to `tokentrim`, because
agents may start MCP servers with a different PATH than your terminal. Running it again changes nothing.
`--dry-run` shows what it would do; `--agents claude` or `--agents opencode` limits it to one agent.
pip itself cannot run setup steps during install, so this is a separate command.

To update later: `git pull` and run the same install command again. Developers who want
`pip install -e .` (edits take effect without reinstalling) need pip ≥ 21.3; older pip, such as
the one shipped with macOS, fails with "setup.py not found". Upgrade it first:
`python3 -m pip install --user --upgrade pip`.

If `tokentrim: command not found`: the user scripts folder is not on your PATH. Either run
`python3 -m tokentrim ...` instead, or add the folder pip printed (macOS: `~/Library/Python/3.X/bin`,
Linux: `~/.local/bin`, Windows: `%APPDATA%\Python\Python3X\Scripts`) to PATH.

Then start the proxy and point your agent at it (see Usage below), for example:

```sh
tokentrim proxy --upstream anthropic &
export ANTHROPIC_BASE_URL=http://127.0.0.1:8770   # Claude Code: or "env" in ~/.claude/settings.json
```

### Windows (PowerShell)

On Windows, `python3` usually opens the Microsoft Store shortcut and fails with "Python was not
found". Use `python` (or the `py` launcher) instead. Python from python.org or
`winget install Python.Python.3.12` both work; tick "Add python.exe to PATH" in the installer.

```powershell
git clone https://github.com/Bahast47/Tokentrim.git
cd Tokentrim
python -m pip install --user .
python -m pip install --user tiktoken   # optional
tokentrim --version                      # if not found: python -m tokentrim --version
tokentrim setup                          # MCP server for Claude Code / OpenCode (python -m tokentrim setup)
```

`--user` puts `tokentrim.exe` in `%APPDATA%\Python\Python3X\Scripts`. To add it to your PATH for good
(open a new terminal afterwards):

```powershell
$scripts = python -c "import sysconfig; print(sysconfig.get_path('scripts', 'nt_user'))"
[Environment]::SetEnvironmentVariable('Path', "$scripts;" + [Environment]::GetEnvironmentVariable('Path','User'), 'User')
```

PowerShell has no `&` background jobs or `export`. Start the proxy in its own window, then set the
variable in the terminal where you start your agent:

```powershell
Start-Process tokentrim -ArgumentList 'proxy','--upstream','anthropic'   # or run it in a second terminal
$env:ANTHROPIC_BASE_URL = "http://127.0.0.1:8770"                        # this terminal only
# for every new terminal: [Environment]::SetEnvironmentVariable('ANTHROPIC_BASE_URL','http://127.0.0.1:8770','User')
```

In cmd.exe, use `set ANTHROPIC_BASE_URL=http://127.0.0.1:8770` instead.


## Levels

| level | what it does | info loss |
|---|---|---|
| `safe` | strip ANSI/progress redraws, trailing whitespace, extra blank lines; minify JSON; collapse identical repeated lines and repeating blocks; dedupe identical tool outputs | none (semantically lossless) |
| `balanced` (default) | safe + JSON lists as tables, repeated long paths shortened to `§1/` aliases (lossless, never in code or diffs), grep results grouped by file, table padding → tabs, progress updates → last one only, 20+ passing-test lines → a count (failures and summary kept), look-alike lines and JSON rows folded (first + last + a count; lines that differ in words and every error stay; stack traces keep the 2 nearest frames), diffs for re-reads, cap any single tool output at 6k tokens (keeping the head, the tail and every error/warning line) | only in long outputs, and the original can be fetched with `tokentrim show` |
| `aggressive` | balanced + 3k cap, collapse runs of lines that differ only by numbers (never in diffs or code), shrink tool outputs older than the last 8 messages to 800 tokens, shrink screenshots, remove short AI progress messages next to tool calls | moderate; cut text can be fetched with `tokentrim show` |

### Built to keep performance
- **Deterministic.** The same message always trims the same way, so **prompt caching keeps working**. Dedupe replaces the *later* copy, never the earlier one, so cached prefixes stay valid. In aggressive mode the "old history" boundary moves in steps of 10 messages, so the cache is only invalidated occasionally.
- **Errors survive truncation.** Lines matching error/exception/fail/warn/traceback/... in the middle of a truncated output are kept.
- **The model knows what was cut.** Truncation markers say how much was omitted and suggest re-running a narrower command.
- **Files the agent reads are never changed.** Output of file-reading tools (Read, read_file, view, editors) passes through exactly, because the agent copies from it to edit.
- **Nothing is lost for good.** When a lossy step cuts an output, the full original is saved in `~/.tokentrim/originals/` (kept 14 days) and one line is added: `[tokentrim cut this output (812 lines); full: \`tokentrim show 3f9a1c0d2b7e\` (--lines A-B, --grep TEXT)]`. The agent runs that with its normal shell tool, so it works with any agent. `tokentrim show ID --lines 120-200` or `--grep PATTERN -C 2` return only a part. Output of `tokentrim show` is never trimmed again. The `tokentrim` command must be on the PATH where the agent runs (with Docker: mount `~/.tokentrim` and install tokentrim on the host). Agents without a shell: the MCP wrapper adds its own `tokentrim_show` tool (same id, `lines`, `grep`) and its notes point to it. The proxy checks the tools each request offers; if none can run `tokentrim show` (no Bash/shell tool and no `tokentrim_show`), it skips the rules that rely on it (progress lines, passing tests, folding, near-duplicates), so nothing is cut that the agent could not get back. The size cap stays as a safety limit.
- **Data stays intact by default.** Number-only variations (CSV rows, line-numbered files) are only collapsed in `aggressive`.

## Usage

```sh
# 0. Settings UI: tick the rules you want, see the savings live, save them for the proxy
tokentrim ui                                         # opens http://127.0.0.1:8790

# 1. Proxy: trims every request your agent sends, for any LLM provider
tokentrim proxy --upstream anthropic --port 8770    # uses the settings saved in the UI
export ANTHROPIC_BASE_URL=http://127.0.0.1:8770     # then start your agent
tokentrim stats                                      # savings + real usage reported by the API
tokentrim proxy --exact-count                       # + exact savings, counted after each response (see below)

# Other providers: a short name or any base URL. The proxy prints how to point your agent at it.
tokentrim proxy --upstream openai --port 8771       # export OPENAI_BASE_URL=http://127.0.0.1:8771/v1
tokentrim proxy --upstream gemini                   # Google Gemini (native API)
tokentrim proxy --upstream ollama                   # local models: export OLLAMA_HOST=http://127.0.0.1:8770
tokentrim proxy --upstream https://my-llm.example.com   # any OpenAI-compatible server (vLLM, LiteLLM, ...)

# Local response cache (benchmarks/tests only): identical requests are answered from disk
tokentrim proxy --cache ./replay-cache

# MCP servers: put `tokentrim mcp --` in front of the server command in your agent's MCP config.
# Tool results are trimmed at the source (works in desktop apps too, no API address needed).
tokentrim mcp -- npx -y @modelcontextprotocol/server-github

# Shorter answers (off by default): instruction added to the system prompt (163 tokens, counted with Anthropic count_tokens; mostly served from the prompt cache)
tokentrim proxy --reply-style terse

# 2. Wrap noisy commands (useful in agent instructions / AGENTS.md)
tokentrim run -- npm test          # trimmed output, original exit code
make 2>&1 | tokentrim trim -l aggressive

# 3. Offline: trim a saved request / message list
tokentrim messages request.json > trimmed.json
tokentrim count somefile.log
```

### TokenTrim's own MCP server

`tokentrim mcp-server` makes TokenTrim show up in the agent's MCP list with two tools:
`tokentrim_show` (get back the full text of a cut output, for agents without a shell) and
`tokentrim_stats` (the numbers from `tokentrim stats`). `--tools show` offers only the first.

`tokentrim setup` adds it for you. To do it by hand:

```sh
claude mcp add tokentrim -- tokentrim mcp-server          # Claude Code
```
```jsonc
// OpenCode (opencode.json)
{ "mcp": { "servers": { "tokentrim": { "type": "local", "command": ["tokentrim", "mcp-server"], "protocol": "legacy" } } } }
```

Every MCP tool is described to the model in every request. Measured with exact counts:
**+85 tokens** per request (`show` only) and **+104** (`show` + `stats`) in Claude Code, **+20** in OpenCode
(Code Mode loads tool details only when used). Mostly billed at cache-read prices.

### Exact token counts

By default the savings are estimated (~3.6 characters per token, or tiktoken `cl100k` when installed). The
tokens your provider actually billed are always exact: the proxy reads them from each response.
`--exact-count` makes the savings exact too. After each response has been sent (so your agent does not
wait), the original and the trimmed request are both counted:

| Provider | How | Cost |
|---|---|---|
| Anthropic | `POST /v1/messages/count_tokens` with your own key (Claude's tokenizer is not public) | free, own rate limit |
| Gemini | `:countTokens` with your own key | free |
| OpenAI (GPT-4o, 4.1, 5, o-series) | locally with tiktoken `o200k_base` (`pip install tiktoken`) | none |
| others (Ollama, LM Studio, ...) | not counted; the estimate is shown | none |

`tokentrim stats` and the UI show the exact numbers next to the estimate, plus what the saving is
**worth in full-price input tokens**: each request's saved tokens are weighted by how that request was
billed (Anthropic cache reads 10%, cache writes 125%), so a cut tool output counts once as a cache write
and then as a cheap cache read in every later request. Multiply by your input price for money (the UI does).
The estimate counts everything the model reads, tool definitions included; with tiktoken installed it is
within ~30% of Claude's real count (its tokenizer differs), and its percentages match the exact ones closely. Trimming itself still uses the
fast local counter, so turning this on never changes what is cut or breaks prompt caching. A failed count
(rate limit, unusual auth) is skipped; add `-v` to see why.

### Security

TokenTrim runs on your machine and has no login, so it is locked down to this machine:

- **Localhost only.** The proxy and the UI listen on `127.0.0.1`. Any other `--host` is refused unless you also pass `--allow-remote`. Even then it prints a warning: anyone who can reach that address can use it. With `ollama`/`lmstudio` that means free use of your model.
- **No DNS rebinding, no cross-site requests.** Requests whose `Host` header is not `localhost`, `127.x.x.x` or `::1` get a 403. So do requests a browser sends for another website (`Origin` header not localhost). A malicious web page can't send requests through the proxy, read your stats or change your settings. The UI also sends `X-Frame-Options: DENY`, `nosniff` and `no-referrer`.
- **API keys are never stored.** The proxy forwards your client's `Authorization` / `x-api-key` headers to the provider and keeps nothing. Cloud providers are reached over HTTPS with certificate checks. A plain `http://` upstream that isn't on this machine prints a warning.
- **Private files.** `~/.tokentrim` (settings, stats, saved originals) and `--cache` directories are owner-only (dirs `0700`, files `0600`). Files left world-readable by older versions are fixed when the proxy, `mcp`, `trim` or `run` starts.
- **Saved originals can contain secrets** that a tool printed, such as `.env` files or tokens. They are deleted after `--keep-days` (default 14). To never write them, use `--no-originals` (or `TOKENTRIM_NO_ORIGINALS=1`) on `proxy`, `mcp`, `trim` and `run`. The rules that rely on `tokentrim show` are then skipped, so nothing is cut that can't be fetched back. The size cap still applies, and you can disable it with `-m 0` or in the UI.
- **Limits.** Request bodies over 100 MB are refused (413). Only paths starting with `/` are forwarded, so the proxy can't be used as an open proxy to other hosts.

### Supported providers

| API format | Providers | Short names |
|---|---|---|
| Anthropic Messages | Anthropic, Claude on Vertex AI (`:rawPredict`) | `anthropic` |
| OpenAI Chat Completions | OpenAI, Azure OpenAI and every OpenAI-compatible API: OpenRouter, Groq, DeepSeek, Mistral, xAI, Together, LM Studio, vLLM, LiteLLM, Ollama `/v1`, Gemini's OpenAI endpoint | `openai`, `openrouter`, `groq`, `deepseek`, `mistral`, `xai`, `together`, `lmstudio` |
| OpenAI Responses | OpenAI | `openai` |
| Google Gemini | Gemini API, Gemini on Vertex AI | `gemini` |
| Ollama native (`/api/chat`) | Ollama | `ollama` |

Any provider not in the list works with its base URL: `--upstream https://...`.
Not supported: **AWS Bedrock**, because its requests are signed (SigV4) and changing the body breaks the signature.
Use Bedrock through an OpenAI-compatible gateway such as LiteLLM instead.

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
