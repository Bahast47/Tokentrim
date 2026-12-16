"""Exact token counts for the proxy's savings numbers (opt-in: `tokentrim proxy --exact-count`).

Trimming itself keeps using the fast local counter (core.estimate_tokens), so what gets cut and
prompt caching do not change. This module only *measures*, after the response has been sent:

* Anthropic: the free `POST /v1/messages/count_tokens` endpoint, with the client's own key.
  Claude's tokenizer is not public, so this is the only exact source.
* Gemini:    the free `:countTokens` endpoint, with the client's own key.
* OpenAI:    locally with tiktoken's o200k_base (the tokenizer of GPT-4o, GPT-4.1, GPT-5 and o-series
             models). Needs `pip install tiktoken`. Counts the text of the messages, so the per-message
             framing (a few tokens) is left out; it is the same before and after, so savings are exact.

Each count gives the original request and the trimmed request, measured the same way.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from urllib.parse import parse_qsl, urlencode, urlsplit

TIMEOUT = 30
# Fields /v1/messages/count_tokens accepts; anything else (max_tokens, stream, ...) is rejected.
_ANTHROPIC_FIELDS = ("model", "messages", "system", "tools", "tool_choice", "thinking", "mcp_servers")
_OPENAI_MODEL = re.compile(r"^(gpt-4o|gpt-4\.1|gpt-4\.5|gpt-5|o\d|chatgpt|codex)", re.IGNORECASE)

try:  # optional
    import tiktoken  # type: ignore

    _O200K = tiktoken.get_encoding("o200k_base")
except Exception:  # pragma: no cover - depends on environment
    _O200K = None


def method_for(api: "str | None", model: "str | None") -> "str | None":
    """How this request can be counted exactly, or None if it can't."""
    if api == "anthropic":
        return "anthropic count_tokens"
    if api == "gemini":
        return "gemini countTokens"
    if api in ("openai-chat", "openai-responses") and _O200K is not None and _OPENAI_MODEL.match(model or ""):
        return "o200k_base (local)"
    return None


# -- Anthropic ----------------------------------------------------------------
def anthropic_count_body(body: dict) -> dict:
    return {k: body[k] for k in _ANTHROPIC_FIELDS if k in body}


def _post_json(url: str, payload: dict, headers: dict) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    h = {k: v for k, v in headers.items() if k.lower() not in ("content-length", "content-type", "accept")}
    h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read())


def count_anthropic(upstream: str, path: str, body: dict, headers: dict) -> int:
    base, _, query = path.partition("?")
    url = upstream + base.rstrip("/") + "/count_tokens" + ("?" + query if query else "")  # keeps ?beta=true
    return int(_post_json(url, anthropic_count_body(body), headers)["input_tokens"])


# -- Gemini -------------------------------------------------------------------
def gemini_count_url(upstream: str, path: str) -> str:
    """.../models/X:streamGenerateContent?alt=sse&key=K -> .../models/X:countTokens?key=K"""
    p = urlsplit(path)
    route = re.sub(r":(stream)?[gG]enerateContent$", ":countTokens", p.path)
    query = urlencode([(k, v) for k, v in parse_qsl(p.query) if k != "alt"])
    return upstream + route + ("?" + query if query else "")


def gemini_count_body(path: str, body: dict) -> dict:
    m = re.search(r"/models/([^/:]+)", path)
    req = {k: body[k] for k in ("contents", "systemInstruction", "system_instruction", "tools", "toolConfig",
                                "tool_config", "cachedContent", "generationConfig") if k in body}
    if m:
        req["model"] = "models/" + m.group(1)
    return {"generateContentRequest": req}


def count_gemini(upstream: str, path: str, body: dict, headers: dict) -> int:
    out = _post_json(gemini_count_url(upstream, path), gemini_count_body(path, body), headers)
    return int(out.get("totalTokens", 0))


# -- OpenAI (local) -------------------------------------------------------------
def _strings(node, out: list) -> None:
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, list):
        for x in node:
            _strings(x, out)
    elif isinstance(node, dict):
        for k, v in node.items():
            if k in ("image_url", "data", "file_data") and isinstance(v, (str, dict)):
                continue  # images / files are billed separately, not as text
            _strings(v, out)


def count_openai_local(body: dict) -> int:
    parts: list = []
    for k in ("messages", "input", "instructions", "tools"):
        _strings(body.get(k), parts)
    return len(_O200K.encode("\n".join(parts), disallowed_special=())) if _O200K else 0


# -- entry point ------------------------------------------------------------------
def measure(upstream: str, path: str, api: "str | None", model: "str | None",
            original: dict, trimmed: dict, headers: dict) -> "dict | None":
    """{'before', 'after', 'method'} with exact counts, or None if this request can't be counted.
    Raises urllib errors / ValueError when the count endpoint fails."""
    method = method_for(api, model)
    if method is None:
        return None
    if api == "anthropic":
        fn = lambda b: count_anthropic(upstream, path, b, headers)  # noqa: E731
    elif api == "gemini":
        fn = lambda b: count_gemini(upstream, path, b, headers)  # noqa: E731
    else:
        fn = count_openai_local
    before = fn(original)
    after = before if trimmed is original or trimmed == original else fn(trimmed)
    return {"before": before, "after": after, "method": method}
