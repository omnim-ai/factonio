"""Where keyboard focus is after the owner answers a worker's question, in real Chromium with the host's real React
(`?scene=answer`): Enter on the option and its confirmation, before and after the refreshed list drops it."""

from __future__ import annotations

import itertools
import json
import time
import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

SENT_ID, SAVED_ID = "reply_blocked-4d1e7a90c3b25f81", "reply_blocked-9a27c5e1d04b6f38"
LAYOUTS = tuple(itertools.product((1440, 390), ("light", "dark")))
STATE = """(() => { const at = document.activeElement, end = document.querySelector('.fc2-work-detail [data-part="question-result"]');
  return { focus: at === document.body ? 'BODY' : at.dataset.part ?? at.dataset.action ?? at.className, title: end?.innerText ?? '',
    posts: window.__harnessRequests.filter(r => r.path === '/v2/decide').length,
    controls: document.querySelectorAll('.fc2-work-detail [data-action="open-confirm"]').length }; })()"""
FOCUS = "(() => { const b = document.querySelector('.fc2-work-detail [data-action=%s]'); b.focus(); return b.innerText; })()"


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

    def choose() -> str:
        name = page.evaluate(FOCUS % 'open-confirm')
        page.press('Enter', 200)
        page.evaluate(FOCUS % 'confirm')
        return str(name)

    def enter() -> list[Any]:
        name = choose()
        page.press('Enter')
        return [name, _until(page, "s.title.includes('You chose:')")]

    for width, theme in LAYOUTS:
        show(SENT_ID, width, theme)
        out['send', width, theme] = enter()
        show(SAVED_ID, width, theme)
        out['saved', width, theme] = enter()
    # The owner moves on while the answer is still being sent.
    show(SENT_ID)
    choose()
    page.evaluate("document.activeElement.click(); (window.__other = document.querySelector('.fc2-wrow:not([aria-current])')).focus()")
    out['moved'] = [_until(page, "s.title.includes('You chose:')")['posts'], page.evaluate('document.activeElement === window.__other')]
    # The sidebar drops the answered question from the list and keeps its result.
    page.goto(f"{base}/__harness/sidebar.html?scene=answer&pane=320")
    page.settle(300)
    for action in ('open-confirm', 'confirm'):
        page.evaluate(f"document.querySelector('.fc2-asks [data-action={action}]').focus()")
        page.press('Enter', 700)
    out["sidebar"] = page.evaluate("[document.querySelectorAll('.fc2-asks .fc2-item').length, document.activeElement.dataset.part, document.activeElement.textContent]")
    return out


class TestAnswerFocusInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rows = _probe("real", _run)

    def _held(self, step: str, message: str) -> None:
        for width, theme in LAYOUTS:
            with self.subTest(width=width, theme=theme):
                name, state = self.rows[step, width, theme]
                self.assertEqual(state['title'], f'You chose: {name}. {message}', json.dumps(state))
                self.assertEqual((state['focus'], state['posts'], state['controls']), ('question-result', 1, 0))

    def test_enter_on_send_keeps_focus_on_the_receipt_after_the_list_drops_the_question(self):
        self._held('send', 'The Card resumed.')

    def test_a_saved_answer_that_did_not_resume_holds_focus_above_its_retry(self):
        self._held('saved', 'The Card is waiting. Factonio will try again automatically.')

    def test_focus_the_owner_moved_before_the_answer_was_sent_stays_there(self):
        self.assertEqual(self.rows["moved"], [1, True])

    def test_in_the_sidebar_focus_stays_on_the_result_once_the_answered_question_is_gone(self):
        self.assertEqual(self.rows["sidebar"], [1, "question-result", "You chose: Restart at 1x only. The Card resumed."])


if __name__ == "__main__":
    unittest.main()
