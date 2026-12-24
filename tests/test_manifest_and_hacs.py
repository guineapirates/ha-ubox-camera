"""Validate HACS/hassfest metadata, JSON translations, and Python syntax."""

from __future__ import annotations

import ast
import json
import os
import re
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
COMP = os.path.join(ROOT, "custom_components", "ubox_camera")


def _extract_keys_and_placeholders(obj, prefix=""):
    keys = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            full = f"{prefix}.{k}" if prefix else k
            keys.update(_extract_keys_and_placeholders(v, full))
    elif isinstance(obj, str):
        keys[prefix] = set(re.findall(r"\{([a-zA-Z0-9_]+)\}", obj))
    return keys


class TestManifestAndHACS(unittest.TestCase):
    def test_hacs_json(self) -> None:
        with open(os.path.join(ROOT, "hacs.json"), encoding="utf-8") as f:
            data = json.load(f)
        self.assertIn("name", data)
        self.assertIn("homeassistant", data)
        self.assertTrue(data.get("render_readme"))

    def test_manifest_hassfest_ordering_and_fields(self) -> None:
        with open(os.path.join(COMP, "manifest.json"), encoding="utf-8") as f:
            data = json.load(f)
        keys = list(data.keys())
        self.assertEqual(keys[0], "domain")
        self.assertEqual(keys[1], "name")
        rest = keys[2:]
        self.assertEqual(rest, sorted(rest), f"manifest keys not sorted: {rest}")
        self.assertEqual(data["domain"], "ubox_camera")
        self.assertEqual(data["requirements"], [])
        self.assertTrue(data["config_flow"])
        for req in ("codeowners", "documentation", "integration_type", "iot_class", "issue_tracker", "version"):
            self.assertIn(req, data)

    def test_translations_match_strings(self) -> None:
        with open(os.path.join(COMP, "strings.json"), encoding="utf-8") as f:
            base = _extract_keys_and_placeholders(json.load(f))
        for lang in ("en", "de"):
            path = os.path.join(COMP, "translations", f"{lang}.json")
            with open(path, encoding="utf-8") as f:
                trans = _extract_keys_and_placeholders(json.load(f))
            self.assertEqual(set(trans.keys()), set(base.keys()), f"key mismatch in {lang}.json")
            for k, ph in base.items():
                self.assertEqual(trans[k], ph, f"placeholder mismatch in {lang}.json at {k}")

    def test_all_python_files_parse(self) -> None:
        for dirpath, _dirnames, filenames in os.walk(COMP):
            for fn in filenames:
                if fn.endswith(".py"):
                    full = os.path.join(dirpath, fn)
                    with open(full, encoding="utf-8") as f:
                        ast.parse(f.read(), filename=full)

    def test_brand_assets_exist(self) -> None:
        brand_dir = os.path.join(COMP, "brand")
        expected = (
            "icon.png",
            "icon@2x.png",
            "dark_icon.png",
            "dark_icon@2x.png",
            "logo.png",
            "logo@2x.png",
            "dark_logo.png",
            "dark_logo@2x.png",
        )
        for name in expected:
            full = os.path.join(brand_dir, name)
            self.assertTrue(os.path.isfile(full), f"missing brand asset: {name}")
            with open(full, "rb") as f:
                self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n", f"not a PNG: {name}")


if __name__ == "__main__":
    unittest.main()
