"""Where keyboard focus is after the owner answers a worker's question, in real Chromium with the host's real React
(`?scene=answer`): Enter on `Send` and on `Retry resume`, before and after the refreshed list drops the question."""

from __future__ import annotations

import itertools
import json
import time
import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

SENT_ID, SAVED_ID = "reply_blocked-4d1e7a90c3b25f81", "reply_blocked-9a27c5e1d04b6f38"
LAYOUTS = tuple(itertools.product((1440, 390), ("light", "dark")))
# What holds focus, how the submission ended, and whether the list has dropped the question (`ClosedGate`'s receipt).
STATE = """(() => { const at = document.activeElement, end = document.querySelector('.fc2-work-detail [data-part="answer-end"]');
  return { focus: at === document.body ? 'BODY' : at.dataset.part ?? at.dataset.action ?? at.className, end: end?.dataset.end ?? null,
    title: end?.querySelector('strong')?.innerText ?? null, receipt: document.querySelector('.fc2-work-detail [data-part="answer-receipt"]') !== null }; })()"""
FOCUS = "(() => { const b = document.querySelector('.fc2-work-detail [data-action=\"%s\"]'); b.focus(); return b.getAttribute('aria-label'); })()"


def _until(page: Any, expr: str) -> dict[str, Any]:
    """The state once ``expr`` holds of it (``s``) and the page has settled, else the last one read."""
    end = time.monotonic() + 8
    while time.monotonic() < end and not page.evaluate(f"(s => {expr})({STATE})"):
        time.sleep(0.05)
    page.settle(400)
    return dict(page.evaluate(STATE))


def _run(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
    out: dict[Any, Any] = {}

    def show(item: str, width: int = 1440, theme: str = "light") -> None:
        page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": 1000, "deviceScaleFactor": 1, "mobile": False})
        page.goto(f"{base}/__harness/dashboard.html?scene=answer&tab=work&item={item}&theme={theme}")
        page.settle(300)

    def enter(action: str, expr: str) -> list[Any]:
        name = page.evaluate(FOCUS % action)
        page.press("Enter")
        return [name, _until(page, expr)]

    for width, theme in LAYOUTS:
        show(SENT_ID, width, theme)
        out["send", width, theme] = enter("answer_worker", "s.receipt")
        show(SAVED_ID, width, theme)
        out["saved", width, theme] = enter("answer_worker", "s.title?.startsWith('Answer saved: ')")
        out["retry", width, theme] = enter("resume_worker", "s.receipt")
    # The owner moves on while the answer is still being sent.
    show(SENT_ID)
    page.evaluate(FOCUS % "answer_worker")
    page.evaluate("document.activeElement.click(); (window.__other = document.querySelector('button[data-id=\"%s\"]')).focus()" % SAVED_ID)
    out["moved"] = [_until(page, "s.receipt")["receipt"], page.evaluate("document.activeElement === window.__other")]
    # The sidebar drops the answered question with its card.
    page.goto(f"{base}/__harness/sidebar.html?scene=answer&pane=320")
    page.settle(300)
    page.evaluate("document.querySelector('.fc2-asks [data-action=answer_worker]').focus()")
    page.press("Enter", 700)
    out["sidebar"] = page.evaluate("[document.querySelectorAll('.fc2-asks .fc2-item').length, document.activeElement.id]")
    return out


class TestAnswerFocusInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rows = _probe("real", _run)

    def _held(self, step: str, action: str, end: str, title: str, receipt: bool) -> None:
        for width, theme in LAYOUTS:
            with self.subTest(width=width, theme=theme):
                name, state = self.rows[step, width, theme]
                self.assertTrue(name.startswith(f"{action}: "), name)
                self.assertTrue(state.pop("title").startswith(title), json.dumps(state))
                self.assertEqual(state, {"focus": "answer-end", "end": end, "receipt": receipt})

    def test_enter_on_send_keeps_focus_on_the_receipt_after_the_list_drops_the_question(self):
        self._held("send", "Send", "sent", "Answered: ", True)

    def test_enter_on_retry_resume_keeps_focus_on_the_receipt_after_the_list_drops_the_question(self):
        self._held("retry", "Retry resume", "sent", "Answered: ", True)

    def test_a_saved_answer_that_did_not_resume_holds_focus_above_its_retry(self):
        self._held("saved", "Send", "refused", "Answer saved: ", False)

    def test_focus_the_owner_moved_before_the_answer_was_sent_stays_there(self):
        self.assertEqual(self.rows["moved"], [True, True])

    def test_in_the_sidebar_focus_moves_to_the_pending_count_once_the_answered_question_is_gone(self):
        self.assertEqual(self.rows["sidebar"], [1, "fc2-needs-h"])


if __name__ == "__main__":
    unittest.main()
