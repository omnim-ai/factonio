"""Saving Factonio settings must not replace other plugins' data."""

import re
import unittest
from typing import Optional

from tests._env import isolated_hermes_home

_LEVEL = r"['\"`]?(?P<level>the document|plugins(?:\.[\w-]+)*)['\"`]?"
_REQUIREMENTS = [re.compile(form) for form in (
    rf"(?:the level )?{_LEVEL} (?:must be|needs to be|has to be|needs|requires) a (?:YAML )?mapping",
    rf"(?:expected a|a) (?:YAML )?mapping (?:(?:is|was) (?:required|needed|expected) )?at {_LEVEL}",
)]
_WAIVED = re.compile(r"\b(?:not|never|no longer) (?:be |a |required|needed|necessary)|\boptional\b|\bneed not\b|n't (?:be|need|have)\b")


def required_mapping_level(message: str) -> Optional[str]:
    """The one config level ``message`` names and says must be a mapping; ``None`` when it names another level too,
    says something else of it, or takes the requirement back."""
    names = re.findall(r"the document\b|[\w-]+(?:\.[\w-]+)*", message)
    named = {name for name in names if name == "the document" or "plugins" in name.split(".")}
    clauses = [clause.strip() for clause in re.split(r"[;:.](?:\s+|$)", message)]
    required = {found["level"] for clause in clauses for form in _REQUIREMENTS if (found := form.fullmatch(clause))}
    return required.pop() if len(named) == 1 and required == named and not _WAIVED.search(message) else None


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
                            self.assertEqual(required_mapping_level(str(caught.exception)), where, str(caught.exception))
                            self.assertNotIn("s3cret", str(caught.exception))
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
