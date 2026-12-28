"""Saving Factonio settings must not replace other plugins' data."""

import unittest

from tests._env import isolated_hermes_home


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
