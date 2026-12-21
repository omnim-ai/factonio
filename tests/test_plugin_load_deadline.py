"""The plugin-load deadline each shared fixture config gives Hermes (owner decision d_11e29d4bb344)."""

from __future__ import annotations

import unittest

from tests._env import BEHAVIOR_PLUGIN_CONFIG, PLUGIN_CONFIG, isolated_hermes_home


def _deadline(config: str) -> float:
    from hermes_cli.plugins_loader import _resolve_plugin_load_timeout

    with isolated_hermes_home() as home:
        (home / "config.yaml").write_text(config, encoding="utf-8")
        return _resolve_plugin_load_timeout()


class TestPluginLoadDeadline(unittest.TestCase):
    def test_clean_load_config_keeps_the_host_default_deadline(self):
        from hermes_cli.plugins_loader import _LOAD_TIMEOUT_SECS

        self.assertEqual(_LOAD_TIMEOUT_SECS, 10.0)
        self.assertEqual(_deadline(PLUGIN_CONFIG), 10.0)

    def test_behavior_fixture_config_raises_the_deadline_to_the_authorized_bound(self):
        self.assertEqual(_deadline(BEHAVIOR_PLUGIN_CONFIG), 600.0)


if __name__ == "__main__":
    unittest.main()
