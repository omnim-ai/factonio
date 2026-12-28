"""Saving Factonio settings must not replace other plugins' data."""

import re
import unittest
from typing import Optional

from tests._env import isolated_hermes_home

_LEVEL = r"['\"`]?(?P<level>the document|plugins(?:\.[\w-]+)*)['\"`]?"
_REMEDY = (r"(?:please )?(?:correct|fix) (?:it|this)"
           r"(?:,? (?:before saving|(?:and |then |and then )(?:save|try))(?: (?:the )?(?:Factonio )?settings)?(?: again)?)?")
# The whole message, so anything it adds (a withdrawal, an exception, another level or type) is refused unread.
_REFUSALS = [re.compile(rf"(?:config\.yaml: )?{requirement}(?:[;.,] {_REMEDY})?\.?", re.IGNORECASE) for requirement in (
    rf"(?:the level )?{_LEVEL} (?:must be|needs to be|has to be|is required to be|needs|requires) a (?:YAML )?mapping",
    rf"(?:expected a (?:YAML )?mapping|a (?:YAML )?mapping is (?:required|needed|expected)) at {_LEVEL}",
)]


def required_mapping_level(message: str) -> Optional[str]:
    """The config level ``message`` says must be a mapping; ``None`` unless that, and at most how to go on, is all it
    says. An equivalent wording outside these few forms is refused too: add it here on purpose."""
    return next((found["level"] for form in _REFUSALS if (found := form.fullmatch(message))), None)


class SettingsSaveTests(unittest.TestCase):
    def test_refuses_non_mapping_entries_without_rewriting(self):
        from factonio.repos import save_settings

        with isolated_hermes_home(fresh=True) as home:
            path = home / "config.yaml"
            original = b"plugins: {entries: [existing]}\n"
            path.write_bytes(original)
            with self.assertRaises(ValueError):
                save_settings({"max_concurrent_workers": 7}, config_path=path)
            self.assertEqual(path.read_bytes(), original)

    def _save(self, original, workers=7):
        """The document that a real save over ``original`` (``None``: no file) leaves on disk."""
        import hermes_yaml
        from factonio.repos import save_settings

        with isolated_hermes_home(fresh=True) as home:
            path = home / "config.yaml"
            if original is not None:
                path.write_text(original, encoding="utf-8")
            for _ in range(2):  # a repeated save changes nothing more
                save_settings({"max_concurrent_workers": workers}, config_path=path)
                saved = hermes_yaml.safe_load(path.read_text(encoding="utf-8"))
                self.assertEqual(saved["plugins"]["entries"]["factonio"]["settings"]["max_concurrent_workers"], workers)
            return saved

    def test_refuses_every_wrong_shape_on_the_path_and_keeps_the_bytes(self):
        from factonio.repos import save_settings

        levels = {
            "the document": "%s\n",
            "plugins": "model: keep\nplugins: %s\n",
            "plugins.entries": "plugins: {enabled: [other], entries: %s}\n",
            "plugins.entries.factonio": "plugins: {entries: {other: {a: 1}, factonio: %s}}\n",
            "plugins.entries.factonio.settings": "plugins: {entries: {factonio: {enabled: true, settings: %s}}}\n",
        }
        for said in ("must be a mapping; this requirement does not apply", "must be a mapping; it does not require a mapping",
                     "must be a mapping; a list is also accepted", "must be a mapping unless it is a list",
                     "does not require a mapping"):
            self.assertIsNone(required_mapping_level(f"config.yaml: plugins {said}"), said)
        self.assertEqual(required_mapping_level("config.yaml: plugins needs a mapping"), "plugins")
        with isolated_hermes_home(fresh=True) as home:
            path = home / "config.yaml"
            for where, document in levels.items():
                for wrong in ("[s3cret]", "s3cret", "5", "true", "[]", "''", "0", "false"):
                    original = (document % wrong).encode()
                    path.write_bytes(original)
                    for attempt in (1, 2):
                        with self.subTest(where=where, wrong=wrong, attempt=attempt):
                            with self.assertRaises(ValueError) as caught:
                                save_settings({"max_concurrent_workers": 7}, config_path=path)
                            self.assertNotIn("s3cret", str(caught.exception))
                            self.assertEqual(required_mapping_level(str(caught.exception)), where, str(caught.exception))
                            self.assertEqual(path.read_bytes(), original)

    def test_initializes_missing_null_and_empty_levels(self):
        fresh = {"plugins": {"entries": {"factonio": {"settings": {"max_concurrent_workers": 7}}}}}
        for original in (
            None, "", "# comment only\n", "null\n", "{}\n",
            "plugins:\n", "plugins: {}\n",
            "plugins: {entries: null}\n", "plugins: {entries: {}}\n",
            "plugins: {entries: {factonio: null}}\n", "plugins: {entries: {factonio: {}}}\n",
            "plugins: {entries: {factonio: {settings: null}}}\n", "plugins: {entries: {factonio: {settings: {}}}}\n",
        ):
            with self.subTest(original=original):
                self.assertEqual(self._save(original), fresh)

    def test_changes_only_the_requested_setting(self):
        saved = self._save(
            "model: {default: keep}\n"
            "plugins:\n"
            "  enabled: [factonio, other]\n"
            "  entries:\n"
            "    other: {settings: {nested: [1, {deep: null}]}}\n"
            "    listed: [kept, as, is]\n"
            "    factonio: {enabled: true, settings: {max_concurrent_workers: 2, default_rigor: high}}\n"
        )
        self.assertEqual(saved, {
            "model": {"default": "keep"},
            "plugins": {
                "enabled": ["factonio", "other"],
                "entries": {
                    "other": {"settings": {"nested": [1, {"deep": None}]}},
                    "listed": ["kept", "as", "is"],
                    "factonio": {"enabled": True, "settings": {"max_concurrent_workers": 7, "default_rigor": "high"}},
                },
            },
        })

    def test_leaves_a_plugin_that_shares_our_mapping_by_alias_unchanged(self):
        saved = self._save("plugins: {entries: {other: &shared {settings: {max_concurrent_workers: 2}}, factonio: *shared}}\n")
        self.assertEqual(saved["plugins"]["entries"]["other"], {"settings": {"max_concurrent_workers": 2}})
