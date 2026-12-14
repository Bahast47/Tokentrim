"""Tests for the optional reply style (a short instruction appended to the system prompt)."""
import copy
import os
import tempfile
import unittest

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())

from tokentrim import Config, trim_request  # noqa: E402
from tokentrim.messages import REPLY_STYLE_TEXT, api_kind, apply_reply_style  # noqa: E402

TEXT = REPLY_STYLE_TEXT["terse"]
TERSE = Config.from_level("balanced", reply_style="terse")


class ReplyStyle(unittest.TestCase):
    def test_off_by_default(self):
        body = {"model": "m", "max_tokens": 10, "system": "You are helpful.", "messages": [{"role": "user", "content": "hi"}]}
        for level in ("safe", "balanced", "aggressive"):
            self.assertEqual(trim_request(body, Config.from_level(level)).body, body)

    def test_anthropic(self):
        body = {"system": "You are helpful.", "messages": [{"role": "user", "content": "hi"}]}
        self.assertEqual(trim_request(body, TERSE, "anthropic").body["system"], "You are helpful.\n\n" + TEXT)
        blocks = {"system": [{"type": "text", "text": "A", "cache_control": {"type": "ephemeral"}}], "messages": []}
        out = trim_request(blocks, TERSE, "anthropic").body["system"]
        self.assertEqual(out[0], blocks["system"][0])          # cached block untouched
        self.assertEqual(out[1], {"type": "text", "text": TEXT})
        self.assertEqual(trim_request({"messages": []}, TERSE, "anthropic").body["system"], TEXT)

    def test_openai_chat_and_ollama(self):
        with_sys = {"messages": [{"role": "system", "content": "Be good."}, {"role": "user", "content": "hi"}]}
        self.assertEqual(trim_request(with_sys, TERSE, "openai-chat").body["messages"][0]["content"],
                         "Be good.\n\n" + TEXT)
        no_sys = {"max_tokens": 5, "messages": [{"role": "user", "content": "hi"}]}  # looks Anthropic-ish, isn't
        msgs = trim_request(no_sys, TERSE, "openai-chat").body["messages"]
        self.assertEqual(msgs[0], {"role": "system", "content": TEXT})
        self.assertNotIn("system", trim_request(no_sys, TERSE, "openai-chat").body)

    def test_responses_and_gemini(self):
        self.assertEqual(trim_request({"input": "hi", "instructions": "X"}, TERSE, "openai-responses")
                         .body["instructions"], "X\n\n" + TEXT)
        g = trim_request({"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}, TERSE, "gemini").body
        self.assertEqual(g["systemInstruction"], {"parts": [{"text": TEXT}]})

    def test_deterministic_for_caching(self):
        body = {"system": "S", "messages": [{"role": "user", "content": "hi"}]}
        self.assertEqual(trim_request(copy.deepcopy(body), TERSE, "anthropic").body,
                         trim_request(copy.deepcopy(body), TERSE, "anthropic").body)

    def test_api_kind(self):
        self.assertEqual(api_kind("/v1/messages"), "anthropic")
        self.assertEqual(api_kind("/v1/chat/completions"), "openai-chat")
        self.assertEqual(api_kind("/api/chat"), "openai-chat")
        self.assertEqual(api_kind("/v1/responses"), "openai-responses")
        self.assertEqual(api_kind("/v1beta/models/g:streamGenerateContent"), "gemini")
        self.assertIsNone(api_kind("/v1/models"))

    def test_short(self):
        self.assertLess(len(TEXT) / 3.6, 150)   # ~100-135 tokens, vs ~1,160 for caveman's rules

    def test_unknown_style_ignored(self):
        self.assertFalse(apply_reply_style({"system": "S"}, "shouty"))
        self.assertEqual(Config.from_dict({"reply_style": "shouty"}).reply_style, "off")


if __name__ == "__main__":
    unittest.main()
