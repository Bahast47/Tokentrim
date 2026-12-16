"""Trim whole LLM API request bodies.

Supported request formats (together they cover almost every LLM provider):
  * Anthropic Messages      (also Vertex AI / Claude-compatible APIs)
  * OpenAI Chat Completions (also every "OpenAI-compatible" API: OpenRouter, Groq, DeepSeek,
                             Mistral, xAI, Together, Azure OpenAI, LM Studio, vLLM, Ollama /v1, ...)
  * OpenAI Responses
  * Google Gemini           (generateContent / streamGenerateContent, also on Vertex AI)
  * Ollama native           (/api/chat)

Only *tool outputs*, *images* and (if enabled) *short AI progress messages* next to
tool calls are touched. System prompts, user text, final answers, tool calls and
thinking blocks are left exactly as they are, so the model still sees every
instruction and every decision it made.
"""
from __future__ import annotations

import copy
import dataclasses
import difflib
import hashlib
import json
import re
from dataclasses import dataclass

from .core import Config, estimate_tokens, trim_text
from .images import shrink_b64, tokens_for_b64


@dataclass
class TrimResult:
    body: dict
    tokens_before: int
    tokens_after: int
    tool_results_trimmed: int = 0
    duplicates_removed: int = 0
    diffs_applied: int = 0
    images_shrunk: int = 0
    narration_removed: int = 0

    @property
    def saved(self) -> int:
        return self.tokens_before - self.tokens_after

    @property
    def percent(self) -> float:
        return 100.0 * self.saved / self.tokens_before if self.tokens_before else 0.0


# --------------------------------------------------------------------------- #
# images
# --------------------------------------------------------------------------- #
class _Slot:
    """Lets a list element be used like a dict entry: container.get(i) / container[i] = v."""

    def __init__(self, items: list):
        self.items = items

    def get(self, i):
        return self.items[i]

    def __setitem__(self, i, value):
        self.items[i] = value


def _ollama_images(msg: dict) -> "list | None":
    """Ollama native messages carry images as a plain list of base64 strings."""
    imgs = msg.get("images")
    if "role" in msg and isinstance(imgs, list) and imgs and all(isinstance(x, str) for x in imgs):
        return imgs
    return None


def _image_ref(block: dict):
    """If block is an image, return (container, key) where its base64/data-URL lives, else None."""
    inline = block.get("inlineData") or block.get("inline_data")                # Gemini
    if isinstance(inline, dict):
        mime = inline.get("mimeType") or inline.get("mime_type") or ""
        return (inline, "data") if str(mime).startswith("image/") else None
    t = block.get("type")
    if t == "image" and isinstance(block.get("source"), dict):            # Anthropic
        src = block["source"]
        return (src, "data") if src.get("type") == "base64" else (src, None)
    if t == "image_url":                                                    # OpenAI chat
        url = block.get("image_url")
        return (url, "url") if isinstance(url, dict) else (block, "image_url")
    if t == "input_image":                                                  # OpenAI responses
        return (block, "image_url")
    return None


def _split_data(value) -> "tuple[str, str]":
    """('data:image/png;base64,', 'AAAA...') for data URLs, ('', raw) for plain base64."""
    if not isinstance(value, str):
        return "", ""
    if value.startswith("data:"):
        head, _, data = value.partition(",")
        return (head + ",", data) if ";base64" in head else ("", "")
    if value.startswith("http://") or value.startswith("https://"):
        return "", ""
    return "", value


def _walk_images(obj, fn) -> None:
    """Call fn(container, key) for every image block anywhere inside obj."""
    if isinstance(obj, dict):
        ref = _image_ref(obj)
        if ref is not None:
            fn(*ref)
            return
        imgs = _ollama_images(obj)
        for v in obj.values():
            if imgs is not None and v is imgs:                                  # Ollama native
                for i in range(len(imgs)):
                    fn(_Slot(imgs), i)
                continue
            _walk_images(v, fn)
    elif isinstance(obj, list):
        for v in obj:
            _walk_images(v, fn)


def _without_images(obj):
    """(copy of obj with image data removed, total image tokens)."""
    if isinstance(obj, dict):
        ref = _image_ref(obj)
        if ref is not None:
            container, key = ref
            _, data = _split_data(container.get(key)) if key is not None else ("", "")
            tokens, _ = tokens_for_b64(data)
            return {"type": "image"}, tokens
        total, out = 0, {}
        imgs = _ollama_images(obj)
        for k, v in obj.items():
            if imgs is not None and v is imgs:
                out[k] = [{"type": "image"} for _ in imgs]
                total += sum(tokens_for_b64(_split_data(x)[1])[0] for x in imgs)
                continue
            out[k], t = _without_images(v)
            total += t
        return out, total
    if isinstance(obj, list):
        total, out = 0, []
        for v in obj:
            item, t = _without_images(v)
            out.append(item)
            total += t
        return out, total
    return obj, 0


def describe_images(body: dict) -> dict:
    """Copy of body where image data is replaced by a short readable note (for previews)."""
    body = copy.deepcopy(body)

    def note(container, key):
        if key is None:
            return
        prefix, data = _split_data(container.get(key))
        if not data:
            return
        tokens, size = tokens_for_b64(data)
        dims = f"{size[0]}×{size[1]} px, " if size else ""
        container[key] = f"<image {dims}≈{tokens:,} tokens>"

    _walk_images(body, note)
    return body


def count_request_tokens(body: dict) -> int:
    # Everything the model reads as input, including tool definitions (in Claude Code ~10k tokens).
    parts = [body.get(k) for k in ("system", "messages", "input", "instructions", "tools",
                                   "contents", "systemInstruction", "system_instruction") if body.get(k)]
    stripped, image_tokens = _without_images(parts)
    return estimate_tokens(json.dumps(stripped, ensure_ascii=False)) + image_tokens


# --------------------------------------------------------------------------- #
# tool outputs
# --------------------------------------------------------------------------- #
FILE_TOOL_RE = re.compile(r"read|view|^cat$|open_?file|get_?file|edit", re.IGNORECASE)
# tools the agent could use to run `tokentrim show` (or the MCP wrapper's own tokentrim_show tool)
SHELL_TOOL_RE = re.compile(r"bash|shell|terminal|^exec(_command)?$|run_?command|powershell|^cmd$|tokentrim_show", re.IGNORECASE)


def declared_tools(body: dict) -> "list[str] | None":
    """Names of the tools the request offers the model (all API formats), or None if it declares none."""
    tools = body.get("tools")
    if not isinstance(tools, list) or not tools:
        return None
    names = []
    for t in tools:
        if not isinstance(t, dict):
            continue
        names.append(str(t.get("name") or (t.get("function") or {}).get("name") or t.get("type") or ""))
        for decl in t.get("functionDeclarations") or t.get("function_declarations") or []:  # Gemini
            if isinstance(decl, dict):
                names.append(str(decl.get("name", "")))
    return names


def can_recover(body: dict) -> bool:
    """False when the request declares tools and none of them can run `tokentrim show`: then text cut
    by a lossy rule would be lost for good (e.g. an agent that only has MCP tools, no shell)."""
    names = declared_tools(body)
    return names is None or any(SHELL_TOOL_RE.search(n) for n in names)


def without_recoverable_cuts(cfg: Config) -> Config:
    """The same config minus the lossy rules that rely on `tokentrim show` to get text back.
    The size cap (max_tool_tokens) stays: it is a safety limit, and its note says how to narrow the call."""
    return dataclasses.replace(cfg, collapse_progress=False, collapse_passing_tests=False, fold_templates=False,
                               near_duplicates=False)


def tool_names(body: dict) -> "dict[str, str]":
    """Tool call id -> tool name, for Anthropic, OpenAI Chat and OpenAI Responses requests."""
    names: "dict[str, str]" = {}
    for msg in body.get("messages") or []:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        for block in msg.get("content") if isinstance(msg.get("content"), list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("id"):
                names[block["id"]] = str(block.get("name", ""))
        for call in msg.get("tool_calls") or []:
            if isinstance(call, dict) and call.get("id"):
                names[call["id"]] = str((call.get("function") or {}).get("name", ""))
    for item in body.get("input") or []:
        if isinstance(item, dict) and item.get("type") == "function_call" and item.get("call_id"):
            names[item["call_id"]] = str(item.get("name", ""))
    return names


class _State:
    def __init__(self, cfg: Config, names: "dict[str, str] | None" = None):
        self.cfg = cfg
        self.names = names or {}
        self.seen: "dict[str, str]" = {}
        self.previous: "list[tuple[str, str]]" = []   # (ref, text) the model has seen in full
        self.trimmed = 0
        self.dupes = 0
        self.diffs = 0

    def _diff(self, new: str) -> "str | None":
        """Unified diff against the most similar earlier output, if that is much shorter."""
        if not self.cfg.diff_similar_tool_results or len(new) < self.cfg.diff_min_chars:
            return None
        new_lines = new.split("\n")
        if len(new_lines) > 4000 or len(new_lines) < 3:
            return None
        best = None
        for ref, old in reversed(self.previous[-10:]):
            if not 0.5 <= len(old) / len(new) <= 2:
                continue
            old_lines = old.split("\n")
            sm = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
            if sm.real_quick_ratio() < 0.6 or sm.quick_ratio() < 0.6:
                continue
            ratio = sm.ratio()
            if ratio >= 0.6 and (best is None or ratio > best[0]):
                best = (ratio, ref, old_lines)
        if best is None:
            return None
        diff = "\n".join(difflib.unified_diff(best[2], new_lines, "earlier", "now", n=2, lineterm=""))
        out = f"[tokentrim: same as tool result {best[1]} except these changes (- earlier, + now):]\n{diff}"
        return out if len(out) < 0.7 * len(new) else None

    def _lossy_ok(self, ref) -> bool:
        """Lossy rules are never used on output of a file-reading tool: the agent may edit that file."""
        name = self.names.get(str(ref), str(ref) if ref and not str(ref).startswith(("toolu_", "call_", "fc_")) else "")
        return not FILE_TOOL_RE.search(name)

    def _text(self, text: str, ref, old: bool) -> str:
        lossy = self._lossy_ok(ref)
        shrink = old and self.cfg.shrink_old_tool_results and lossy
        new = trim_text(text, self.cfg, max_tokens=self.cfg.old_tool_tokens if shrink else None, lossy=lossy)
        if new != text:
            self.trimmed += 1
        if shrink:
            return new  # shrunk outputs are never used as a reference
        if self.cfg.dedupe_tool_results and len(new) >= self.cfg.dedupe_min_chars:
            digest = hashlib.sha1(new.encode("utf-8")).hexdigest()
            if digest in self.seen:
                note = (f"[tokentrim: output identical to earlier tool result "
                        f"{self.seen[digest]}; omitted to save tokens]")
                if len(note) < len(new):  # never replace text with something longer
                    self.dupes += 1
                    return note
                return new
            self.seen[digest] = str(ref or "above")
        diffed = self._diff(new)
        if diffed is not None:
            self.diffs += 1
            return diffed
        self.previous.append((str(ref or "above"), new))
        return new

    def process_json(self, value, ref, old: bool):
        """Trim every string inside a JSON value (Gemini functionResponse.response)."""
        if isinstance(value, str):
            return self._text(value, ref, old)
        if isinstance(value, dict):
            return {k: self.process_json(v, ref, old) for k, v in value.items()}
        if isinstance(value, list):
            return [self.process_json(v, ref, old) for v in value]
        return value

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


def _shrink_images(obj, max_px: int) -> int:
    count = 0

    def shrink(container, key):
        nonlocal count
        if key is None:
            return
        prefix, data = _split_data(container.get(key))
        small = shrink_b64(data, max_px) if data else None
        if small:
            container[key] = prefix + small
            count += 1

    _walk_images(obj, shrink)
    return count


def _remove_narration(body: dict, max_chars: int) -> int:
    """Remove short assistant texts that sit next to a tool call ("Let me run the tests...").

    Only messages that also call a tool are touched, so final answers always stay.
    Thinking blocks and the tool calls themselves are never changed.
    """
    removed = 0

    def short(text) -> bool:
        return isinstance(text, str) and len(text.strip()) <= max_chars

    msgs = body.get("messages")
    if isinstance(msgs, list):
        for msg in msgs:
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            content = msg.get("content")
            if isinstance(content, list):                                   # Anthropic
                if not any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content):
                    continue
                kept = [b for b in content
                        if not (isinstance(b, dict) and b.get("type") == "text" and short(b.get("text")))]
                removed += len(content) - len(kept)
                msg["content"] = kept
            elif msg.get("tool_calls") and isinstance(content, str) and content.strip() and short(content):
                msg["content"] = None                                       # OpenAI chat
                removed += 1

    items = body.get("input")
    if isinstance(items, list):                                             # OpenAI responses
        kept_items = []
        for i, item in enumerate(items):
            nxt = items[i + 1] if i + 1 < len(items) else None
            if (isinstance(item, dict) and item.get("type") == "message" and item.get("role") == "assistant"
                    and isinstance(nxt, dict) and nxt.get("type") == "function_call"):
                parts = item.get("content")
                text = parts if isinstance(parts, str) else "".join(
                    p.get("text", "") for p in parts or [] if isinstance(p, dict))
                if short(text):
                    removed += 1
                    continue
            kept_items.append(item)
        body["input"] = kept_items

    contents = body.get("contents")
    if isinstance(contents, list):                                          # Gemini
        for c in contents:
            if not isinstance(c, dict) or c.get("role") != "model" or not isinstance(c.get("parts"), list):
                continue
            parts = c["parts"]
            if not any(isinstance(p, dict) and ("functionCall" in p or "function_call" in p) for p in parts):
                continue
            # only plain {"text": ...} parts; parts with thought / thoughtSignature are kept
            kept = [p for p in parts if not (isinstance(p, dict) and set(p) == {"text"} and short(p["text"]))]
            removed += len(parts) - len(kept)
            c["parts"] = kept
    return removed


REPLY_STYLE_TEXT = {
    "terse": ("Reply style: telegraphic. Fewest words that stay correct: answer first, then only needed details. "
              "Drop articles, hedging, filler, headings, preamble, recap; no alternatives or tips unless asked. "
              "Short fragments and terse lists, not paragraphs. Code blocks: only the lines that matter. Never "
              "drop not/never/only/no or any number; keep code, commands, paths and error text exact. No "
              "narration between tool calls. Full sentences only for warnings, irreversible actions, or a "
              "confused user."),
}


def api_kind(path: str) -> "str | None":
    """Which request format a proxy path uses."""
    if path.rstrip("/").endswith("/messages") or path.endswith("/messages/count_tokens") or "rawPredict" in path:
        return "anthropic"
    if "chat/completions" in path or path.rstrip("/").endswith("/api/chat"):
        return "openai-chat"
    if path.rstrip("/").endswith("/responses"):
        return "openai-responses"
    if ":generateContent" in path or ":streamGenerateContent" in path or ":countTokens" in path:
        return "gemini"
    return None


def apply_reply_style(body: dict, style: str, api: "str | None" = None) -> bool:
    """Append the reply-style instruction to the system prompt (all supported API formats).

    Always the same text at the end, so the cached prompt prefix stays valid. Returns True if added.
    api comes from the request path (see api_kind); without it the format is guessed from the body.
    """
    text = REPLY_STYLE_TEXT.get(style)
    if not text:
        return False
    if api is None:
        api = ("gemini" if "contents" in body else
               "openai-responses" if "input" in body and "messages" not in body else
               "anthropic" if "system" in body else
               "openai-chat" if isinstance(body.get("messages"), list) else None)
    if api == "gemini":
        key = "systemInstruction" if "systemInstruction" in body or "system_instruction" not in body \
            else "system_instruction"
        si = body.get(key) if isinstance(body.get(key), dict) else {"parts": []}
        si.setdefault("parts", []).append({"text": text})
        body[key] = si
    elif api == "openai-responses":
        body["instructions"] = (body.get("instructions") + "\n\n" + text) if body.get("instructions") else text
    elif api == "anthropic":
        sys_ = body.get("system")
        if isinstance(sys_, list):
            sys_.append({"type": "text", "text": text})
        else:
            body["system"] = (sys_ + "\n\n" + text) if sys_ else text
    elif api == "openai-chat" and isinstance(body.get("messages"), list):   # OpenAI Chat, Ollama
        msgs = body["messages"]
        first = msgs[0] if msgs and isinstance(msgs[0], dict) else None
        if first and first.get("role") in ("system", "developer") and isinstance(first.get("content"), str):
            first["content"] = first["content"] + "\n\n" + text
        elif first and first.get("role") in ("system", "developer") and isinstance(first.get("content"), list):
            first["content"].append({"type": "text", "text": text})
        else:
            msgs.insert(0, {"role": "system", "content": text})
    else:
        return False
    return True


def trim_request(body: dict, cfg: "Config | None" = None, api: "str | None" = None) -> TrimResult:
    cfg = cfg or Config.from_level("balanced")
    if not cfg.keep_originals or not can_recover(body):  # nowhere to get cut text back from
        cfg = without_recoverable_cuts(cfg)
    body = copy.deepcopy(body)
    before = count_request_tokens(body)
    st = _State(cfg, tool_names(body))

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

    contents = body.get("contents")
    if isinstance(contents, list):  # Google Gemini
        boundary = _old_boundary(len(contents), cfg)
        for idx, c in enumerate(contents):
            if not isinstance(c, dict) or not isinstance(c.get("parts"), list):
                continue
            for part in c["parts"]:
                fr = isinstance(part, dict) and (part.get("functionResponse") or part.get("function_response"))
                if isinstance(fr, dict) and "response" in fr:
                    fr["response"] = st.process_json(fr["response"], fr.get("id") or fr.get("name"), idx < boundary)

    images = 0
    if cfg.shrink_images:
        images = _shrink_images([body.get("messages"), body.get("input"), body.get("contents")], cfg.max_image_px)

    narration = _remove_narration(body, cfg.narration_max_chars) if cfg.remove_narration else 0
    if cfg.reply_style != "off":
        apply_reply_style(body, cfg.reply_style, api)

    return TrimResult(body, before, count_request_tokens(body), st.trimmed, st.dupes, st.diffs, images, narration)
