"""A closed Unit's Retry assessment head line laid out by headless Chromium with the host's real React reconciler: one
18 px line in every served state at the 260, 320 and 560 px sidebar, light and dark. A label too long for the pane is
cut with an ellipsis; the line keeps the full `Retry assessment · {label}` as its text and its title."""

from __future__ import annotations

import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

PANES = (260, 320, 560)
THEMES = ("light", "dark")
STATES = ("not_started", "assessment", "owner_decision", "build_allowed", "amendment", "stopped", "verify")

# A live or needs-you Unit opens by default: close every Unit so each shows its head line.
CLOSE_UNITS_JS = r"""(() => { for (const b of document.querySelectorAll('[data-action="toggle-unit"][aria-expanded="true"]')) b.click(); })()"""

HEAD_LINES_JS = r"""(() => [...document.querySelectorAll('.fc2-rl[data-part="retry-limit"]')].map(p => {
  const text = p.lastElementChild;
  return { state: p.dataset.state, height: p.getBoundingClientRect().height, title: p.getAttribute('title'), full: p.textContent,
    lines: text === null ? null : Math.round(text.getBoundingClientRect().height / parseFloat(getComputedStyle(text).lineHeight)),
    cut: text !== null && text.scrollWidth > text.clientWidth + 0.5,
    overflow: p.getBoundingClientRect().right > p.closest('.fc2-rail, .hd-pane-mount').getBoundingClientRect().right + 0.5 };
}))()"""


class TestRetryHeadLineInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        def run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
            out: dict[Any, Any] = {}
            for theme in THEMES:
                for pane in PANES:
                    page.goto(f"{base}/__harness/sidebar.html?scene=retry-limit-all&pane={pane}&theme={theme}")
                    page.settle(200)
                    page.evaluate(CLOSE_UNITS_JS)
                    page.settle(200)
                    out[(theme, pane)] = page.evaluate(HEAD_LINES_JS)
            return out

        cls.rows = _probe("real", run)

    def test_every_state_is_one_18px_line_at_every_width_in_both_themes(self):
        for (theme, pane), lines in self.rows.items():
            with self.subTest(theme=theme, pane=pane):
                self.assertEqual(sorted(line["state"] for line in lines), sorted(STATES))
                got = [(line["state"], line["height"], line["lines"], line["overflow"]) for line in lines]
                self.assertEqual(got, [(line["state"], 18, 1, False) for line in lines])

    def test_a_cut_label_keeps_the_full_name_and_label_as_its_text_and_title(self):
        for (theme, pane), lines in self.rows.items():
            for line in lines:
                with self.subTest(theme=theme, pane=pane, state=line["state"]):
                    self.assertTrue(line["full"].startswith("Retry assessment \u00b7 "))
                    self.assertEqual(line["title"], line["full"])
        # The narrowest pane really cuts the longest labels (`You chose: a different approach`, the recommendation).
        self.assertTrue(any(line["cut"] for line in self.rows[("light", 260)]))


if __name__ == "__main__":
    unittest.main()
