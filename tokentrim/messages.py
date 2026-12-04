"""Trim whole LLM API request bodies (Anthropic Messages, OpenAI Chat & Responses).

Only *tool outputs* are touched. System prompts, user text, assistant text,
tool calls and thinking blocks are left exactly as they are, so the model
still sees every instruction and every decision it made.
"""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass

from .core import Config, estimate_tokens, trim_text


@dataclass
class TrimResult:
    body: dict
    tokens_before: int
    tokens_after: int
    tool_results_trimmed: int = 0
    duplicates_removed: int = 0

    @property
    def saved(self) -> int:
        return self.tokens_before - self.tokens_after

    @property
    def percent(self) -> float:
        return 100.0 * self.saved / self.tokens_before if self.tokens_before else 0.0


def count_request_tokens(body: dict) -> int:
    parts = [body.get(k) for k in ("system", "messages", "input", "instructions") if body.get(k)]
    return estimate_tokens(json.dumps(parts, ensure_ascii=False))


class _State:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.seen: "dict[str, str]" = {}
        self.trimmed = 0
        self.dupes = 0

    def _text(self, text: str, ref, old: bool) -> str:
        shrink = old and self.cfg.shrink_old_tool_results
        new = trim_text(text, self.cfg, max_tokens=self.cfg.old_tool_tokens if shrink else None)
        if new != text:
            self.trimmed += 1
        if self.cfg.dedupe_tool_results and len(new) >= self.cfg.dedupe_min_chars:
            digest = hashlib.sha1(new.encode("utf-8")).hexdigest()
            if digest in self.seen:
                note = (f"[tokentrim: output identical to earlier tool result "
                        f"{self.seen[digest]}; omitted to save tokens]")
                if len(note) < len(new):  # never replace text with something longer
                    self.dupes += 1
                    return note
                return new
            if not shrink:  # only point at results the model can still see in full
                self.seen[digest] = str(ref or "above")
        return new

    def process(self, content, ref, old: bool):
        if isinstance(content, str):
            return self._text(content, ref, old)
        if isinstance(content, list):
            for block in content:
                if (isinstance(block, dict)
                        and block.get("type") in ("text", "input_text", "output_text")
                        and isinstance(block.get("text"), str)):
                    block["text"] = self._text(block["text"], ref, old)
        return content


def _old_boundary(n: int, cfg: Config) -> int:
    """Messages before this index count as 'old'. Moves in steps to keep cache hits."""
    if not cfg.shrink_old_tool_results:
        return 0
    b = n - cfg.keep_recent_messages
    if b <= 0:
        return 0
    step = max(cfg.shrink_step, 1)
    return (b // step) * step


def trim_request(body: dict, cfg: "Config | None" = None) -> TrimResult:
    cfg = cfg or Config.from_level("balanced")
    body = copy.deepcopy(body)
    before = count_request_tokens(body)
    st = _State(cfg)

    msgs = body.get("messages")
    if isinstance(msgs, list):
        boundary = _old_boundary(len(msgs), cfg)
        for idx, msg in enumerate(msgs):
            if not isinstance(msg, dict):
                continue
            old = idx < boundary
            role = msg.get("role")
            if role == "tool":  # OpenAI chat completions
                msg["content"] = st.process(msg.get("content"), msg.get("tool_call_id"), old)
            elif role == "user" and isinstance(msg.get("content"), list):  # Anthropic
                for block in msg["content"]:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        block["content"] = st.process(block.get("content"), block.get("tool_use_id"), old)

    items = body.get("input")
    if isinstance(items, list):  # OpenAI Responses API
        boundary = _old_boundary(len(items), cfg)
        for idx, item in enumerate(items):
            if isinstance(item, dict) and item.get("type") == "function_call_output":
                item["output"] = st.process(item.get("output"), item.get("call_id"), idx < boundary)

    return TrimResult(body, before, count_request_tokens(body), st.trimmed, st.dupes)
