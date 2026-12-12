"""Mutation hardening for the cold sidebar read's exact fast paths (`vocabulary`, `panel_parts.refs` /
`panel_parts.stamps`, `summaries.core`): each case pins an input a fast-path mutant would decide differently from the
general path it short-circuits. Re-exported by the `mutation-core` modules that own those files.
"""

from __future__ import annotations

import sys
import unittest

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import vocabulary
from factonio.summaries import core as summaries_core
from factonio.verification.panel_parts import refs, stamps


class TestColdReadFastPathHardening(unittest.TestCase):
    def test_host_path_markers_without_separators_are_host_paths(self):
        for marker in ("HERMES_HOME", "plugin-data", "x.hermes", "Plugin-Data"):
            self.assertTrue(vocabulary.is_host_path_value(marker), marker)
        for plain in ("hermes", "plugin", "data", "factonio:build", ""):
            self.assertFalse(vocabulary.is_host_path_value(plain), plain)

    def test_scrub_public_redacts_inside_tuples_and_lists(self):
        for container in (tuple, list):
            self.assertEqual(vocabulary.scrub_public(container(["holdout/s1.md", "ok", 1])),
                             [vocabulary.HOLDOUT_REDACTED, "ok", 1])

    def test_pr_url_alone_may_hold_a_pr_ref(self):
        for text in ("see https://github.com/o/r/pull/7", "https://gl.example/g/r/-/merge_requests/3", "o/r#12"):
            self.assertTrue(refs.may_hold_pr_ref(text), text)
        for text in ("https://github.com/o/r", "/pull/7", "https://x/-/issues/3", "o/r#0", "#5", ""):
            self.assertFalse(refs.may_hold_pr_ref(text), text)

    def test_single_string_json_list_fast_path_keeps_escapes_and_quotes_exact(self):
        self.assertEqual(stamps.parse_json_list('["factonio:build"]'), ["factonio:build"])
        self.assertEqual(stamps.parse_json_list('["a\\"b"]'), ['a"b'])
        self.assertEqual(stamps.parse_json_list('["x", "y"]'), ["x", "y"])
        self.assertEqual(stamps.parse_json_list('["\\u0041"]'), ["A"])
        self.assertEqual(stamps.parse_json_list('[""]'), [""])

    def test_clean_token_ascii_fast_path(self):
        self.assertEqual(summaries_core._clean_token(" abc "), "abc")
        for bad in ("a b", "", "   ", "a\tb", "a\x7fb"):
            self.assertIsNone(summaries_core._clean_token(bad), repr(bad))
