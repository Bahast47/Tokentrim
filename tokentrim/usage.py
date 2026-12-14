"""Read the real token usage that the API reports in its responses.

Works for normal JSON responses and streaming (SSE) responses from:
  * Anthropic Messages  (usage.input_tokens, cache_read_input_tokens, cache_creation_input_tokens, output_tokens)
  * OpenAI Chat         (usage.prompt_tokens, prompt_tokens_details.cached_tokens, completion_tokens)
  * OpenAI Responses    (usage.input_tokens, input_tokens_details.cached_tokens, output_tokens)
  * Google Gemini       (usageMetadata.promptTokenCount, cachedContentTokenCount, candidatesTokenCount,
                         thoughtsTokenCount); SSE, JSON or a streamed JSON array
  * Ollama native       (prompt_eval_count, eval_count); JSON or NDJSON stream

Everything is normalised to: input (normal price), cache_read, cache_write, output.
"""
from __future__ import annotations

import json

MAX_JSON_BUFFER = 20 * 1024 * 1024


class UsageTracker:
    def __init__(self, content_type: str = ""):
        self.sse = "event-stream" in (content_type or "")
        self._line_buf = b""
        self._json_buf = bytearray()
        self.raw: "dict[str, int]" = {}
        self.model: "str | None" = None

    # -- feeding ------------------------------------------------------------
    def feed(self, chunk: bytes) -> None:
        if self.sse:
            self._line_buf += chunk
            while b"\n" in self._line_buf:
                line, self._line_buf = self._line_buf.split(b"\n", 1)
                self._sse_line(line.strip())
        elif len(self._json_buf) < MAX_JSON_BUFFER:
            self._json_buf += chunk

    def _sse_line(self, line: bytes) -> None:
        if not line.startswith(b"data:"):
            return
        payload = line[5:].strip()
        if not payload or payload == b"[DONE]":
            return
        try:
            self._event(json.loads(payload))
        except ValueError:
            pass

    def _event(self, d) -> None:
        if isinstance(d, list):  # Gemini streamGenerateContent without alt=sse
            for item in d:
                self._event(item)
            return
        if not isinstance(d, dict):
            return
        if isinstance(d.get("usageMetadata"), dict):                     # Gemini
            self._merge(d["usageMetadata"])
        ollama = {k: d[k] for k in ("prompt_eval_count", "eval_count") if k in d}
        if ollama:                                                       # Ollama native
            self._merge(ollama)
        message = d.get("message") if isinstance(d.get("message"), dict) else {}
        response = d.get("response") if isinstance(d.get("response"), dict) else {}
        for usage in (d.get("usage"), message.get("usage"), response.get("usage")):
            if isinstance(usage, dict):
                self._merge(usage)
        model = d.get("model") or message.get("model") or response.get("model") or d.get("modelVersion")
        if isinstance(model, str):
            self.model = model

    def _merge(self, usage: dict) -> None:
        # streaming events repeat or grow the counters, so keep the maximum seen
        for k, v in usage.items():
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                self.raw[k] = max(self.raw.get(k, 0), int(v))
            elif isinstance(v, dict):
                for k2, v2 in v.items():
                    if isinstance(v2, (int, float)) and not isinstance(v2, bool):
                        key = f"{k}.{k2}"
                        self.raw[key] = max(self.raw.get(key, 0), int(v2))

    # -- result -------------------------------------------------------------
    def finish(self) -> "dict | None":
        if self.sse and self._line_buf:
            self._sse_line(self._line_buf.strip())
            self._line_buf = b""
        if not self.sse and self._json_buf:
            try:
                self._event(json.loads(bytes(self._json_buf)))
            except ValueError:  # NDJSON (Ollama streaming): one JSON object per line
                for line in bytes(self._json_buf).splitlines():
                    try:
                        self._event(json.loads(line))
                    except ValueError:
                        pass
        return normalise(self.raw)


def normalise(raw: dict) -> "dict | None":
    if not raw:
        return None
    if "promptTokenCount" in raw:                                # Gemini
        cached = raw.get("cachedContentTokenCount", 0)
        out = {"input": raw["promptTokenCount"] - cached, "cache_read": cached, "cache_write": 0,
               "output": raw.get("candidatesTokenCount", 0) + raw.get("thoughtsTokenCount", 0)}
    elif "prompt_eval_count" in raw or "eval_count" in raw:      # Ollama native
        out = {"input": raw.get("prompt_eval_count", 0), "cache_read": 0, "cache_write": 0,
               "output": raw.get("eval_count", 0)}
    elif "prompt_tokens" in raw:                                   # OpenAI chat
        cached = raw.get("prompt_tokens_details.cached_tokens", 0)
        out = {"input": raw["prompt_tokens"] - cached, "cache_read": cached, "cache_write": 0,
               "output": raw.get("completion_tokens", 0)}
    elif "cache_read_input_tokens" in raw or "cache_creation_input_tokens" in raw:  # Anthropic
        out = {"input": raw.get("input_tokens", 0), "cache_read": raw.get("cache_read_input_tokens", 0),
               "cache_write": raw.get("cache_creation_input_tokens", 0), "output": raw.get("output_tokens", 0)}
    elif "input_tokens" in raw or "output_tokens" in raw:        # OpenAI responses / plain Anthropic
        cached = raw.get("input_tokens_details.cached_tokens", 0)
        out = {"input": raw.get("input_tokens", 0) - cached, "cache_read": cached, "cache_write": 0,
               "output": raw.get("output_tokens", 0)}
    else:
        return None
    out = {k: max(int(v), 0) for k, v in out.items()}
    return out if any(out.values()) else None
