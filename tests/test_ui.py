import importlib.util
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())  # never touch the real ~/.tokentrim

from tokentrim import Config  # noqa: E402
from tokentrim import settings  # noqa: E402
from tokentrim.analyze import FEATURES, analyze, parse_request  # noqa: E402
from tokentrim.samples import SAMPLES  # noqa: E402
from tokentrim.ui import make_server  # noqa: E402


class ConfigDict(unittest.TestCase):
    def test_round_trip(self):
        cfg = Config.from_level("aggressive")
        self.assertEqual(Config.from_dict(cfg.to_dict()), cfg)

    def test_from_dict_sanitises_input(self):
        cfg = Config.from_dict({"strip_ansi": 0, "max_tool_tokens": "3", "old_tool_tokens": -5, "bogus": 1})
        self.assertFalse(cfg.strip_ansi)
        self.assertEqual(cfg.max_tool_tokens, 50)
        self.assertEqual(cfg.old_tool_tokens, 1)
        self.assertIsNone(Config.from_dict({"max_tool_tokens": None}).max_tool_tokens)

    def test_near_duplicates_work_without_exact_collapse(self):
        text = "\n".join(f"item {i}" for i in range(30))
        cfg = Config.from_dict({"collapse_repeats": False, "near_duplicates": True})
        from tokentrim import trim_text
        self.assertIn("similar lines omitted", trim_text(text, cfg))


class Analyze(unittest.TestCase):
    def test_every_sample_saves_tokens(self):
        cfg = Config.from_level("balanced")
        for key, (_, make) in SAMPLES.items():
            res = analyze(make(), cfg)
            self.assertGreater(res["saved"], 0, key)
            self.assertEqual(sum(s["saved"] for s in res["steps"]), res["saved"], key)

    def test_disabled_features_save_nothing(self):
        all_off = {k: False for k, *_ in FEATURES}
        all_off["max_tool_tokens"] = None
        res = analyze(SAMPLES["build_log"][1](), Config.from_dict(all_off))
        self.assertEqual(res["saved"], 0)
        self.assertTrue(all(not s["enabled"] for s in res["steps"]))

    def test_mode_detection(self):
        self.assertEqual(analyze(SAMPLES["conversation"][1](), Config()).get("mode"), "conversation")
        self.assertEqual(analyze(SAMPLES["api_json"][1](), Config()).get("mode"), "text")
        self.assertIsNotNone(parse_request('[{"role":"user","content":"hi"}]'))
        self.assertIsNone(parse_request('{"data": [1, 2]}'))

    def test_colour_checkbox_attribution(self):
        res = analyze(SAMPLES["build_log"][1](), Config.from_level("safe"))
        colour = next(s for s in res["steps"] if s["key"] == "strip_ansi")
        self.assertGreater(colour["saved"], 0)
        self.assertNotIn("\x1b", res["output"])


class HelpTexts(unittest.TestCase):
    def test_every_setting_has_a_simple_and_a_technical_example(self):
        from tokentrim.help import feature_help
        helps = feature_help()
        for key, *_ in FEATURES:
            h = helps[key]
            self.assertTrue(h["details"] and h["tip"], key)
            self.assertEqual([e["kind"] for e in h["examples"]], ["simple", "technical"], key)
            for e in h["examples"]:
                for field in ("title", "caption", "before", "after"):
                    self.assertTrue(e[field], f"{key}.{e['kind']}.{field}")
                # every example is produced by the real engine and must actually save tokens
                # (image shrinking needs the optional Pillow; without it the image stays as it is)
                if key == "shrink_images" and importlib.util.find_spec("PIL") is None:
                    continue
                self.assertLess(e["tokens_after"], e["tokens_before"], f"{key}.{e['kind']}")

    def test_cap_examples_keep_the_error(self):
        from tokentrim.help import feature_help
        simple, technical = feature_help()["max_tool_tokens"]["examples"]
        self.assertIn("car broke down", simple["after"])
        self.assertIn("FAILED", technical["after"])
        self.assertLessEqual(technical["tokens_after"], 120)

    def test_shrunk_history_keeps_failures(self):
        from tokentrim.help import feature_help
        technical = feature_help()["shrink_old_tool_results"]["examples"][1]
        self.assertIn("omitted by tokentrim", technical["after"])
        self.assertEqual(technical["after"].count("discount.test.ts"), 4)

    def test_dedupe_never_makes_output_longer(self):
        from tokentrim import trim_request
        body = {"messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "a", "content": "ok"},
            {"type": "tool_result", "tool_use_id": "b", "content": "ok"}]}]}
        res = trim_request(body, Config.from_dict({"dedupe_min_chars": 1}))
        self.assertEqual(res.body["messages"][0]["content"][1]["content"], "ok")


class SavedSettings(unittest.TestCase):
    def test_live_config_follows_saved_file(self):
        live = settings.LiveConfig(Config.from_level("balanced"))
        settings.save(Config.from_dict({"strip_ansi": False}))
        self.assertFalse(live.get().strip_ansi)
        os.utime(settings.CONFIG_FILE, (1, 1))  # force a different mtime
        settings.save(Config.from_dict({"strip_ansi": True}))
        os.utime(settings.CONFIG_FILE, (2, 2))
        self.assertTrue(live.get().strip_ansi)


class UIServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = make_server(port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _get(self, path):
        with urllib.request.urlopen(self.base + path) as r:
            return r.read()

    def _post(self, path, obj, ctype="application/json"):
        req = urllib.request.Request(self.base + path, data=json.dumps(obj).encode(),
                                     headers={"Content-Type": ctype}, method="POST")
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())

    def test_page_and_meta(self):
        self.assertIn(b"TokenTrim", self._get("/"))
        meta = json.loads(self._get("/api/meta"))
        self.assertEqual(set(meta["presets"]), {"safe", "balanced", "aggressive"})
        self.assertEqual(len(meta["features"]), len(FEATURES))

    def test_trim_endpoint(self):
        text = json.loads(self._get("/api/samples/npm_install"))["text"]
        res = self._post("/api/trim", {"text": text, "settings": {"near_duplicates": True}})
        self.assertGreater(res["percent"], 50)

    def test_save_settings(self):
        res = self._post("/api/settings", {"settings": {"minify_json": False}})
        self.assertTrue(res["ok"])
        self.assertFalse(settings.load_saved().minify_json)

    def test_rejects_non_json_posts(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post("/api/settings", {"settings": {}}, ctype="text/plain")
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
