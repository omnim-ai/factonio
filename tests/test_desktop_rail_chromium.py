"""The Desktop rail laid out by headless Chromium with the host's real React reconciler. The pinned `Needs you` stack
sticks right under the dynamically sized top bar while the pane scrolls, is capped at half the pane with every action
still reachable inside it, and `Show unit` lands below the whole pinned area, at a narrow and a wide pane."""

from __future__ import annotations

import importlib.util
import unittest
from typing import Any

from tests._env import PLUGIN_ROOT

PANES = (260, 560)
HEIGHT = 550  # px: the reviewed short pane, so both stacks below sit in a scrolling rail


def _pinned_rows() -> dict[tuple[str, int], dict[str, Any]]:
    spec = importlib.util.spec_from_file_location("capture_readme_media_focus", PLUGIN_ROOT / "tools" / "capture_readme_media_focus.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    try:
        chrome = mod.media.find_chrome()
    except FileNotFoundError as exc:
        raise unittest.SkipTest(str(exc)) from exc
    httpd, base = mod.media._start_capture_server(mod.media.harness_handler("real"))
    page = mod.CdpPipe(chrome, 1400, 1600)
    rows: dict[tuple[str, int], dict[str, Any]] = {}
    try:
        page.open_page()
        for pane in PANES:
            # verify-failure serves one 78px card; the default sidebar serves three, past half the pane even shut.
            rows[("short", pane)] = mod.run_pinned(page, base, "verify-failure", pane, HEIGHT)
            rows[("oversized", pane)] = mod.run_pinned(page, base, "", pane, HEIGHT)
            rows[("oversized-open", pane)] = mod.run_pinned(page, base, "", pane, HEIGHT, grow=True)
    finally:
        page.close()
        httpd.shutdown()
        httpd.server_close()
    return rows


class TestPinnedNeedsStackInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rows = _pinned_rows()

    def test_the_stack_sticks_right_under_the_top_bar_however_tall_the_bar_wraps(self):
        for (kind, pane), r in self.rows.items():
            with self.subTest(kind=kind, pane=pane):
                top, end = r["top"], r["end"]
                self.assertEqual((top["position"], top["rail"]["height"]), ("sticky", HEIGHT))
                self.assertGreater(end["scroll"], 0)  # the rail really scrolled under it
                self.assertEqual(end["head"], top["head"])
                self.assertEqual(end["needs"]["top"], end["head"]["bottom"])
                self.assertEqual(end["needs"]["height"], top["needs"]["height"])
        # The bar wraps taller at the narrow pane, and the stack's offset follows it.
        self.assertGreater(self.rows[("short", 260)]["end"]["head"]["height"], self.rows[("short", 560)]["end"]["head"]["height"])

    def test_a_short_stack_keeps_its_full_height_without_scrolling_inside(self):
        for pane in PANES:
            with self.subTest(pane=pane):
                r = self.rows[("short", pane)]
                self.assertLess(r["top"]["needs"]["height"], HEIGHT / 2)
                self.assertEqual(r["end"]["inner"][0], r["end"]["inner"][1])

    def test_an_oversized_stack_is_capped_at_half_the_pane_and_scrolls_inside_with_every_action_reachable(self):
        for kind in ("oversized", "oversized-open"):
            for pane in PANES:
                with self.subTest(kind=kind, pane=pane):
                    r = self.rows[(kind, pane)]
                    end, last = r["end"], r["last"]
                    self.assertLessEqual(end["needs"]["height"], HEIGHT / 2 + 0.5)
                    self.assertGreater(end["inner"][0], end["inner"][1])
                    self.assertGreaterEqual(end["rail"]["bottom"] - end["needs"]["bottom"], HEIGHT / 4)  # workstreams stay usable
                    self.assertTrue(last["focused"])
                    self.assertGreaterEqual(last["box"]["top"], last["needs"]["top"])
                    self.assertLessEqual(last["box"]["bottom"], last["needs"]["bottom"])

    def test_show_unit_lands_the_focused_unit_below_the_pinned_area(self):
        for kind in ("oversized", "oversized-open"):
            for pane in PANES:
                with self.subTest(kind=kind, pane=pane):
                    shown = self.rows[(kind, pane)]["shown"]
                    self.assertIsNotNone(shown)
                    self.assertEqual(shown["action"], "toggle-unit")
                    self.assertGreaterEqual(shown["box"]["top"], shown["needs"]["bottom"])
                    self.assertLessEqual(shown["box"]["bottom"], shown["rail"]["bottom"])


if __name__ == "__main__":
    unittest.main()
