"""Tests for 'Shorten repeated paths' (alias_prefixes): lossless, deterministic, safe on code."""
import os
import tempfile
import unittest

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())

from tokentrim import Config, estimate_tokens, trim_text  # noqa: E402
from tokentrim.core import ALIAS_NOTE, alias_prefixes, alias_restore  # noqa: E402

GREP = "\n".join(f"/Users/kari/shop/src/components/widgets/Widget{i}.tsx:{i * 3}: import {{ useState }} from 'react'"
                 for i in range(200))
JAVA = "java.lang.IllegalStateException: boom\n" + "\n".join(
    f"\tat com.example.shop.service.order.OrderService.step{i}(OrderService.java:{i})" for i in range(80))
MIXED = "\n".join([f"https://api.example.com/v2/customers/{i}/orders?page=1 200 OK" for i in range(40)]
                  + [f"./node_modules/@company/design-system/dist/esm/components/{n}/index.js"
                     for n in ["Button", "Card", "Modal", "Table", "Tabs"] * 8])


class Aliases(unittest.TestCase):
    def test_lossless_and_smaller(self):
        for text in (GREP, JAVA, MIXED):
            out = alias_prefixes(text)
            self.assertTrue(out.startswith(ALIAS_NOTE), text[:60])
            self.assertEqual(alias_restore(out), text)
            self.assertLess(estimate_tokens(out), 0.8 * estimate_tokens(text))

    def test_legend_and_alias_form(self):
        out = alias_prefixes(GREP)
        self.assertIn("§1/ = /Users/kari/shop/src/components/widgets/\n", out)
        self.assertIn("\n§1/Widget7.tsx:21: import", out)

    def test_many_aliases_never_mixed_up(self):  # "§1_0.log" must not be read as alias §10_
        text = "\n".join(f"/srv/project_{k:02d}/very/deep/folder/structure/file_{i}.log: ok"
                         for k in range(15) for i in range(6))
        out = alias_prefixes(text)
        self.assertIn("§12_", out)
        self.assertEqual(alias_restore(out), text)

    def test_deterministic(self):
        self.assertEqual(alias_prefixes(MIXED), alias_prefixes(MIXED))

    def test_left_alone(self):
        code = "\n".join(f"from shop.service.order.handlers import handler_{i}\n\ndef f{i}():\n    return {i}\n"
                         for i in range(40))
        diff = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n" + GREP
        has_mark = GREP + "\n§ section sign already here"
        short = "/a/b/c/d/e/f/g/h.txt\n" * 3
        for text in (code, diff, has_mark, short):
            self.assertEqual(alias_prefixes(text), text)

    def test_no_alias_when_not_worth_it(self):
        text = "\n".join(f"/opt/app/{name}" for name in ["a", "bb", "ccc"]) + "\n" + "plain words " * 60
        self.assertEqual(alias_prefixes(text), text)

    def test_levels_and_pipeline(self):
        self.assertNotIn(ALIAS_NOTE, trim_text(GREP, Config.from_level("safe")))
        out = trim_text(GREP, Config.from_level("balanced", fold_templates=False))
        self.assertTrue(out.startswith(ALIAS_NOTE))
        self.assertEqual(alias_restore(out), GREP)


if __name__ == "__main__":
    unittest.main()
