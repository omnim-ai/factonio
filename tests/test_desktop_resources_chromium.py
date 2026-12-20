"""The open Resources tab in headless Chromium with the host's real React reconciler, against the capture harness's
served board: it polls `GET /v2/resources` every three seconds (the harness request log), and through an outage of
that route (`window.__fcResourcesDown`) it keeps the tab, its last content and its polling with the error shown, then
recovers in place without any write."""

from __future__ import annotations

import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

STATE_JS = r"""(() => ({
  tabs: [...document.querySelectorAll('[role="tab"]')].map(t => t.dataset.tab),
  selected: document.querySelector('[role="tab"][aria-selected="true"]')?.dataset.tab ?? null,
  detail: document.querySelector('[data-resource-detail]')?.dataset.resourceDetail ?? null,
  error: document.querySelector('[data-refresh-error]')?.textContent ?? null,
  reads: (window.__harnessRequests || []).filter(r => r.path === '/v2/resources' && r.method === 'GET').map(r => r.at),
  writes: (window.__harnessRequests || []).filter(r => r.path.startsWith('/v2/resources') && r.method !== 'GET').length,
}))()"""


class TestResourcesTabOutageInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        def run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
            page.goto(f"{base}/__harness/dashboard.html?tab=resources")
            page.settle(400)
            seen = {"open": page.evaluate(STATE_JS)}
            page.settle(3300)
            seen["polled"] = page.evaluate(STATE_JS)
            page.evaluate("window.__fcResourcesDown = true")
            page.settle(3300)
            seen["down"] = page.evaluate(STATE_JS)
            page.settle(3300)
            seen["still_down"] = page.evaluate(STATE_JS)
            page.evaluate("window.__fcResourcesDown = false")
            page.settle(3300)
            seen["back"] = page.evaluate(STATE_JS)
            return seen

        cls.seen = _probe("real", run)

    def test_the_open_tab_polls_every_three_seconds(self):
        reads = self.seen["back"]["reads"]
        self.assertGreaterEqual(len(reads), 5, reads)
        gaps = [b - a for a, b in zip(reads[1:], reads[2:], strict=False)]  # after the open's reload
        self.assertTrue(all(2900 <= g <= 4000 for g in gaps), gaps)

    def test_an_outage_keeps_the_tab_its_content_and_its_polling_with_the_error_shown(self):
        for when in ("down", "still_down"):
            with self.subTest(when=when):
                s = self.seen[when]
                self.assertEqual((s["selected"], s["detail"]), ("resources", "browser"), s)
                self.assertIn("resources", s["tabs"])
                self.assertEqual(s["error"], "Couldn't refresh: resources.db is unreadable. Showing the last reading; "
                                             "retrying.")
        self.assertGreater(len(self.seen["still_down"]["reads"]), len(self.seen["down"]["reads"]))

    def test_it_recovers_in_place_without_writing(self):
        back = self.seen["back"]
        self.assertEqual((back["selected"], back["detail"], back["error"], back["writes"]), ("resources", "browser", None, 0))


if __name__ == "__main__":
    unittest.main()
