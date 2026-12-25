"""The owner countersign in real Chromium, on the capture harness's `?scene=sign`: a real mouse and keyboard hold, the
typed SHA, the receipt while slow reads answer, a refusal, and the review's layout at every sidebar width."""

from __future__ import annotations

import json
import time
import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

SIGN = '[data-kind="countersign"] '
POSTS = "window.__harnessRequests.filter(r => r.method === 'POST' && r.path === '/countersign').map(r => r.body)"
STATE = """(() => { const act = document.querySelector('.fc2-needs [data-kind="countersign"]'); return {
  posts: %s.length, items: document.querySelectorAll('.fc2-needs .fc2-item').length, text: act?.innerText ?? null,
  holding: act?.querySelector('[data-action=hold]')?.dataset.holding ?? null, hint: act?.querySelector('[data-part=hold-hint]')?.innerText ?? null,
  why: act?.querySelector('textarea')?.value ?? null, focus: document.activeElement.classList.contains('fc2-receipt'),
  offers: document.querySelectorAll('[data-kind="countersign"] :is([data-action=hold], [data-action=open-confirm])').length,
  count: document.querySelector('.fc2-beacon')?.innerText.replace(/\\s+/g, ' ') ?? null }; })()""" % POSTS
OVERFLOW = """(() => { const rail = document.querySelector('.fc2-rail'), edge = rail.getBoundingClientRect().right;
  return [rail.scrollWidth - rail.clientWidth, [...rail.querySelectorAll('.fc2-act, .fc2-act *')].filter(e => e.getBoundingClientRect().right > edge
    || (e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1)).map(e => e.dataset.action || e.className || e.tagName)]; })()"""


class _Hand:
    """A real mouse and keyboard on the page."""

    def __init__(self, page: Any) -> None:
        self.page = page

    def mouse(self, kind: str, at: list[float]) -> None:
        self.page.send("Input.dispatchMouseEvent", {"type": kind, "x": at[0], "y": at[1], "button": "left", "clickCount": 1})

    def at(self, selector: str) -> list[float]:
        return list(self.page.evaluate(f"""(() => {{ const e = document.querySelector({json.dumps('.fc2-needs ' + selector)}); e.scrollIntoView({{ block: 'center' }});
          const b = e.getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; }})()"""))

    def click(self, selector: str) -> None:
        at = self.at(selector)
        self.mouse("mousePressed", at)
        self.mouse("mouseReleased", at)
        time.sleep(0.1)

    def key(self, kind: str) -> None:
        self.page.send("Input.dispatchKeyEvent", {"type": kind, "key": " ", "code": "Space", "windowsVirtualKeyCode": 32, "text": " " if kind == "keyDown" else ""})

    def write(self, text: str) -> None:
        self.page.send("Input.insertText", {"text": text})

    def until(self, expr: str, seconds: float = 8) -> dict[str, Any]:
        """The state once ``expr`` holds of it (``s``), else the last one read."""
        end = time.monotonic() + seconds
        while True:
            state = dict(self.page.evaluate(STATE))
            if time.monotonic() > end or self.page.evaluate(f"(s => {expr})({json.dumps(state)})"):
                return state
            time.sleep(0.05)


def _run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    hand = _Hand(page)
    for pane, theme in ((260, "light"), (320, "dark"), (560, "light")):
        page.goto(f"{base}/__harness/sidebar.html?scene=sign&pane={pane}&theme={theme}")
        hand.click(SIGN + "[data-action=open-confirm]")
        hand.click(SIGN + "[data-action=type-sha]")
        out["overflow", pane] = page.evaluate(OVERFLOW)

    page.goto(f"{base}/__harness/sidebar.html?scene=sign&pane=320")
    out["start"] = page.evaluate(STATE)
    hand.click(SIGN + "[data-action=open-confirm]")
    hand.write("Fine for now.")  # the opened form's field has the focus
    hand.click(SIGN + "[data-action=hold]")
    out["click"] = page.evaluate(STATE)
    page.evaluate("document.querySelector('.fc2-needs [data-action=hold]').focus()")
    hand.key("keyDown")
    out["armed"] = hand.until("s.holding === 'true'", 2)
    hand.key("keyUp")
    out["released"] = hand.until("s.holding === 'false'", 2)
    hold = hand.at(SIGN + "[data-action=hold]")
    hand.mouse("mousePressed", hold)
    out["sending"] = hand.until("s.posts > 0")
    hand.mouse("mouseReleased", hold)
    out["recorded"] = hand.until("s.text === 'Recorded; refreshing\u2026'")
    out["settled"] = hand.until("s.items === 1")
    out["body"] = page.evaluate(POSTS)

    page.goto(f"{base}/__harness/sidebar.html?scene=sign&pane=320&refuse=1")
    hand.click(SIGN + "[data-action=open-confirm]")
    hand.write("Fine for now.")
    hand.click(SIGN + "[data-action=type-sha]")
    hand.click(SIGN + "[data-action=sha]")
    hand.write("7BE31C9")
    time.sleep(0.2)
    out["typed"] = page.evaluate(STATE)
    hand.click(SIGN + "[data-action=confirm-sha]")
    out["refused"] = hand.until("s.text.includes('Nothing was recorded')")
    return out


class TestCountersignInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.got = _probe("real", _run)

    def test_the_open_review_never_overflows_the_sidebar(self) -> None:
        for pane in (260, 320, 560):
            with self.subTest(pane=pane):
                self.assertEqual(self.got["overflow", pane], [0, []])

    def test_only_a_full_hold_sends_and_letting_go_keeps_the_reason(self) -> None:
        self.assertEqual((self.got["start"]["posts"], self.got["start"]["items"], self.got["start"]["count"]), (0, 2, "2 need you · nothing running"))
        self.assertEqual(self.got["armed"]["hint"], "Holding. Release to cancel.")
        for step in ("click", "released"):
            with self.subTest(step=step):
                s = self.got[step]
                self.assertEqual((s["posts"], s["holding"], s["hint"], s["why"]), (0, "false", "Canceled. Nothing was sent.", "Fine for now."))
        self.assertIn("Sending\u2026", self.got["sending"]["text"])
        [body] = self.got["body"]
        self.assertRegex(body.pop("idempotency_key"), "^ak_")
        self.assertEqual(body, {"repo": "acme/accounts", "change_id": 418, "expected_head_sha": "7be31c94d2a05f6e8b1c3d7a9f042e6b58c1d0a3",
                                "verify_card_ids": ["t_418c", "t_418b"], "workstream": "ws-sign", "why": "Fine for now.", "confirmed": True})

    def test_the_receipt_replaces_every_offer_and_takes_the_focus_until_fresh_reads_retire_the_item(self) -> None:
        s = self.got["recorded"]
        self.assertEqual((s["text"], s["items"], s["offers"], s["focus"], s["count"]), ("Recorded; refreshing\u2026", 2, 0, True, "1 needs you · nothing running"))
        s = self.got["settled"]
        self.assertEqual((s["items"], s["offers"], s["posts"], s["count"]), (1, 0, 1, "1 needs you · nothing running"))

    def test_a_typed_sha_waits_for_its_confirm_and_a_refusal_keeps_the_question_and_the_reason(self) -> None:
        self.assertEqual(self.got["typed"]["posts"], 0)
        s = self.got["refused"]
        self.assertIn("Change #418 moved to a new head while you were reviewing. Nothing was recorded.", s["text"])
        self.assertEqual((s["posts"], s["items"], s["why"], s["count"]), (1, 2, "Fine for now.", "2 need you · nothing running"))


if __name__ == "__main__":
    unittest.main()
