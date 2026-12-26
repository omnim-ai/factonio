"""The owner's specialist rerun in real Chromium, on the capture harness's `?scene=specialist-rerun`: the whole journey by
keyboard alone, a conflict, an unconfirmed delivery and its retry, a refresh under an open form, the Rail's link, and the
layout and contrast of the narrow Inspector and the 480 px Rail in both themes."""

from __future__ import annotations

import json
import time
import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

SCENE = "tab=work&scene=specialist-rerun"
THEMES = ("light", "dark")
WHY = "Check the upgrade example.\nIt changed."
REQUESTS = "window.__harnessRequests.filter(r => r.path === '/specialists/rerun').map(r => r.body)"
STATE = """(() => { const sec = document.querySelector('#fc2-sr'), at = document.activeElement;
  const row = id => sec.querySelector(`.fc2-sr[data-reviewer="${id}"]`), docs = row('documentation');
  return { posts: %s.length, focus: at.getAttribute('aria-label') ?? (at.id || at.className), attempts: [...sec.querySelectorAll('.fc2-sr-ctl')].map(e => e.textContent),
    states: ['data-integrity', 'documentation'].map(id => row(id).dataset.state), why: docs.querySelector('textarea')?.value ?? null, locked: docs.querySelector('textarea')?.readOnly ?? null,
    confirm: docs.querySelector('[data-action=confirm]')?.innerText ?? null, ready: docs.querySelector('[data-action=confirm]')?.disabled === false,
    reruns: sec.querySelectorAll('[data-action=open-confirm]').length, held: docs.querySelector('.fc2-act-reason')?.innerText ?? null,
    retries: sec.querySelector('.fc2-sr-retries')?.innerText ?? null, notices: [...sec.querySelectorAll('.fc2-sr-notice')].map(e => e.innerText),
    alert: docs.querySelector('[role=alert]')?.innerText ?? null }; })()""" % REQUESTS
#: Everything in the section past its right edge or scrolling sideways, and every control under 24 px.
LAYOUT = """(root => { const box = document.querySelector(root), edge = box.getBoundingClientRect().right + 0.5;
  const shown = e => e.getClientRects().length > 0 && !e.closest('.fc2-sr-only');
  const all = [box, ...box.querySelectorAll('*')].filter(shown);
  return { width: Math.round(box.getBoundingClientRect().width), page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    wide: all.filter(e => e.getBoundingClientRect().right > edge || (e.clientWidth > 0 && getComputedStyle(e).overflowX !== 'hidden' && e.scrollWidth > e.clientWidth + 1)).map(e => e.className || e.tagName),
    small: all.filter(e => e.matches('button, textarea') && e.getBoundingClientRect().height < 24).map(e => e.innerText) }; })(%s)"""
#: The lowest contrast of enabled text under `root` against the background painted behind it.
CONTRAST = """(root => { const cv = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
  const rgba = c => { cv.clearRect(0, 0, 1, 1); cv.fillStyle = c; cv.fillRect(0, 0, 1, 1); return [...cv.getImageData(0, 0, 1, 1).data]; };
  const over = (a, b) => a.slice(0, 3).map((v, i) => v * a[3] / 255 + b[i] * (1 - a[3] / 255));
  const lum = c => c.slice(0, 3).map(v => v / 255).map(v => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)).reduce((s, v, i) => s + v * [0.2126, 0.7152, 0.0722][i], 0);
  const behind = e => { const stack = []; for (let n = e; n; n = n.parentElement) stack.push(rgba(getComputedStyle(n).backgroundColor)); return stack.reverse().reduce((b, c) => over(c, b), [255, 255, 255]); };
  const low = []; for (const e of document.querySelectorAll(root + ' *')) {
    const own = [...e.childNodes].some(n => n.nodeType === 3 && n.data.trim() !== '');
    if (!own || e.closest('.fc2-sr-only, :disabled') || e.getClientRects().length === 0) continue;
    const bg = behind(e), fg = over(rgba(getComputedStyle(e).color), bg), [a, b] = [lum(fg), lum(bg)].sort((x, y) => y - x), ratio = (a + 0.05) / (b + 0.05);
    if (ratio < 4.5) low.push([e.textContent.slice(0, 40), Math.round(ratio * 100) / 100]); }
  return low; })(%s)"""
OPEN_ALL = "document.querySelectorAll('#fc2-sr .fc2-disc-btn[aria-expanded=\"false\"]').forEach(b => b.click())"
KEYS = {"Tab": 9, "Enter": 13}


class _Keys:
    """A real keyboard on the page."""

    def __init__(self, page: Any) -> None:
        self.page = page

    def press(self, key: str) -> None:
        event = {"key": key, "code": key, "windowsVirtualKeyCode": KEYS[key]}
        text = {"text": "\r"} if key == "Enter" else {}
        self.page.send("Input.dispatchKeyEvent", {"type": "keyDown", **event, **text})
        self.page.send("Input.dispatchKeyEvent", {"type": "keyUp", **event})
        time.sleep(0.05)

    def write(self, text: str) -> None:
        self.page.send("Input.insertText", {"text": text})
        time.sleep(0.05)

    def focused(self) -> str:
        return str(self.page.evaluate("(e => (e.getAttribute('aria-label') ?? (e.id.endsWith('-why') ? 'Why' : e.innerText)).replace(/\\s+/g, ' ').trim())(document.activeElement)"))

    def tab_to(self, name: str) -> list[str]:
        """Tab until the control called ``name`` has the focus; every stop on the way."""
        stops: list[str] = []
        while len(stops) < 40 and (not stops or stops[-1] != name):
            self.press("Tab")
            stops.append(self.focused())
        return stops

    def until(self, expr: str, seconds: float = 8) -> dict[str, Any]:
        """The state once ``expr`` holds of it (``s``), else the last one read."""
        end = time.monotonic() + seconds
        while True:
            state = dict(self.page.evaluate(STATE))
            if time.monotonic() > end or self.page.evaluate(f"(s => {expr})({json.dumps(state)})"):
                return state
            time.sleep(0.05)


def _open(page: Any, base: str, extra: str = "") -> _Keys:
    """The scene with Documentation's confirmation opened by keyboard."""
    page.goto(f"{base}/__harness/dashboard.html?{SCENE}{extra}")
    page.settle(200)
    keys = _Keys(page)
    page.evaluate("document.querySelector('#fc2-sr').focus()")
    keys.tab_to("Rerun Documentation")
    keys.press("Enter")
    return keys


def _fault(js: str) -> str:
    """Answer the next rerun post with ``js`` instead of the scene."""
    return "(() => { let armed = true; globalThis.__fcRestFault = path => { if (path !== '/specialists/rerun' || !armed) return undefined; armed = false; return %s; }; })()" % js


def _journeys(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    page.goto(f"{base}/__harness/dashboard.html?{SCENE}")
    page.settle(200)
    keys = _Keys(page)
    out["start"] = page.evaluate(STATE)
    page.evaluate("document.querySelector('#fc2-sr').focus()")
    out["stops"] = keys.tab_to("Rerun Documentation")
    keys.press("Enter")
    out["opened"] = page.evaluate(STATE)
    keys.write("Check the upgrade example.")
    keys.press("Enter")  # a new line, never a submit
    keys.write("It changed.")
    out["typed"] = page.evaluate(STATE)
    out["form"] = keys.tab_to("Cancel rerun of Documentation")
    keys.press("Enter")
    out["cancelled"] = page.evaluate(STATE)
    keys.press("Enter")
    out["reopened"] = page.evaluate(STATE)
    keys.tab_to("Confirm rerun of Documentation")
    keys.press("Enter")
    keys.press("Enter")
    out["sending"] = page.evaluate(STATE)
    out["recorded"] = keys.until("s.states[1] === 'pending' && s.held !== null")
    out["bodies"] = page.evaluate(REQUESTS)

    keys = _open(page, base)
    page.evaluate(_fault("Promise.reject({ status: 409, body: { detail: { code: 'conflict', message: 'The last Retry was used elsewhere.' } } })"))
    keys.write("Again.")
    keys.tab_to("Confirm rerun of Documentation")
    keys.press("Enter")
    out["conflict"] = keys.until("s.notices.some(n => n.includes('Refreshed'))")

    keys = _open(page, base)
    page.evaluate(_fault("Promise.reject(new TypeError('Failed to fetch'))"))
    keys.write("Again.")
    keys.tab_to("Confirm rerun of Documentation")
    keys.press("Enter")
    out["lost"] = keys.until("s.alert !== null && s.focus.endsWith('-why')")
    keys.tab_to("Confirm rerun of Documentation")
    keys.press("Enter")
    out["retried"] = keys.until("s.states[1] === 'pending'")
    out["keys"] = [b["idempotency_key"] for b in page.evaluate(REQUESTS)]

    keys = _open(page, base)
    keys.write("Half a rea")
    page.evaluate("import('@hermes/plugin-sdk').then(sdk => { void sdk.useQueryClient().invalidateQueries({ queryKey: ['factonio', 'v2'] }); })")
    page.settle(300)
    keys.write("son")
    out["refreshed"] = page.evaluate(STATE)
    return out


def _views(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    for theme in THEMES:
        _open(page, base, f"&theme={theme}")
        page.evaluate(OPEN_ALL)
        page.evaluate("document.querySelector('.fc2-work-detail').style.cssText += ';width:390px;min-width:0;max-width:390px'")
        page.settle(200)
        out["inspector", theme] = [page.evaluate(LAYOUT % "'#fc2-sr'"), page.evaluate(CONTRAST % "'#fc2-sr'")]
        page.goto(f"{base}/__harness/sidebar.html?pane=480&scene=specialist-rerun&theme={theme}")
        page.settle(200)
        root = "'[data-stage=\"specialist_reviews\"]'"
        out["rail", theme] = [page.evaluate(LAYOUT % root), page.evaluate(CONTRAST % root)]
        out["rows", theme] = page.evaluate("[...document.querySelectorAll('[data-stage=\"specialist_reviews\"] .fc2-ln')].map(e => e.innerText.replace(/\\s+/g, ' '))")
        page.evaluate("document.querySelector('.fc2-sr-link a').focus()")
        _Keys(page).press("Enter")
        out["link", theme] = page.evaluate("location.hash")
        # What only shows once something went wrong: a refusal, an unconfirmed delivery, a reason over its limit.
        keys = _open(page, base, f"&theme={theme}")
        page.evaluate(_fault("Promise.reject({ status: 409, body: { detail: { code: 'conflict', message: 'The last Retry was used elsewhere.' } } })"))
        keys.write("Again.")
        page.evaluate("document.querySelector('#fc2-sr [data-action=confirm]').click()")
        keys.until("s.notices.some(n => n.includes('Refreshed'))")
        page.evaluate(_fault("Promise.reject(new TypeError('Failed to fetch'))"))
        page.evaluate("document.querySelector('#fc2-sr [data-reviewer=data-integrity] [data-action=open-confirm]').click()")
        page.settle(100)
        keys.write("Again.")
        page.evaluate("document.querySelector('#fc2-sr [data-action=confirm]').click()")
        page.settle(300)
        keys.write("x" * 4001)
        out["trouble", theme] = [page.evaluate("[...document.querySelectorAll('#fc2-sr :is(.fc2-sr-notice, .fc2-err, [data-over])')].map(e => e.className)"),
                                 page.evaluate(CONTRAST % "'#fc2-sr'")]
    # That very route in the dashboard: the Unit is selected and its section focused once it loads.
    page.goto(f"{base}/__harness/dashboard.html?scene=specialist-rerun&{out['link', 'light'].split('?')[1]}")
    page.settle(300)
    out["landed"] = page.evaluate("(e => [e.id, e.getBoundingClientRect().top < innerHeight])(document.activeElement)")
    return out


class TestRerunJourneyInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.got = _probe("real", _journeys)

    def test_tab_follows_the_reading_order_and_enter_opens_the_form_on_its_reason(self) -> None:
        self.assertEqual(self.got["start"]["attempts"], ["Controlling · Attempt 2", "Controlling · Attempt 1"])
        self.assertEqual(self.got["stops"], ["Details of Data integrity", "Previous attempts (1) of Data integrity", "Rerun Data integrity",
                                             "Details of Documentation", "Rerun Documentation"])
        self.assertEqual((self.got["opened"]["focus"], self.got["opened"]["ready"]), ("fc2-sr-current-documentation-rerun-why", False))
        self.assertEqual((self.got["typed"]["why"], self.got["typed"]["ready"], self.got["typed"]["posts"]), (WHY, True, 0))
        self.assertEqual(self.got["form"], ["Confirm rerun of Documentation", "Cancel rerun of Documentation"])

    def test_cancel_posts_nothing_returns_to_the_opener_and_keeps_the_reason_for_the_same_attempt(self) -> None:
        s = self.got["cancelled"]
        self.assertEqual((s["focus"], s["posts"], s["why"]), ("Rerun Documentation", 0, None))
        self.assertEqual(self.got["reopened"]["why"], WHY)

    def test_confirm_sends_once_locks_the_form_and_the_notice_takes_the_focus_once_running_is_served(self) -> None:
        s = self.got["sending"]
        self.assertEqual((s["posts"], s["locked"], s["confirm"], s["states"]), (1, True, "Submitting\u2026", ["pass", "pass"]))
        s = self.got["recorded"]
        said = "Documentation · Attempt 2 started. 1 Unit Retry used."
        self.assertEqual((s["posts"], s["states"], s["notices"], s["why"]), (1, ["pass", "pending"], [said], None))
        self.assertEqual((s["attempts"][1], s["retries"], s["focus"]), ("Controlling · Attempt 2", "Unit Retries: 2 of 3 used · 1 remaining", "fc2-sr-notice"))
        self.assertEqual(s["held"], "This reviewer is running; wait for its result.")
        [body] = self.got["bodies"]
        self.assertRegex(body.pop("idempotency_key"), "^ak_")
        self.assertEqual(body, {
            "repo": "acme-ledger", "workstream": "ledger-migration", "unit": None, "change_id": 184, "round_id": "t_3c1b4ef2", "expected_attempt": 1, "reviewer_id": "documentation",
            "expected_head_sha": "512e734550c9b271db553af14b20d47299835d10", "base_branch": "main", "policy_revision": "734bfa1e118697fa2050481179349c633bd792cdebe90e3c3a9ab65f2233bf53",
            "why": WHY, "confirmed": True})

    def test_a_conflict_closes_the_form_and_focuses_its_notice(self) -> None:
        s = self.got["conflict"]
        self.assertEqual(s["notices"], ["Rerun of Documentation refused. The last Retry was used elsewhere. Refreshed Unit shown below."])
        self.assertEqual((s["focus"], s["why"], s["posts"]), ("fc2-sr-notice", None, 1))

    def test_an_unconfirmed_delivery_keeps_the_reason_focused_and_the_unchanged_retry_reuses_its_key(self) -> None:
        s = self.got["lost"]
        self.assertEqual((s["why"], s["posts"], s["ready"]), ("Again.", 1, True))
        self.assertTrue(s["alert"].startswith("Connection lost. Submission not confirmed."), s["alert"])
        self.assertEqual(self.got["retried"]["posts"], 2)
        self.assertEqual(len(set(self.got["keys"])), 1)

    def test_an_unchanged_refresh_keeps_the_caret_in_the_open_form(self) -> None:
        s = self.got["refreshed"]
        self.assertEqual((s["why"], s["notices"]), ("Half a reason", []))


class TestRerunViewsInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.got = _probe("real", _views)

    def test_nothing_overflows_shrinks_or_loses_contrast_in_either_theme(self) -> None:
        for view in ("inspector", "rail"):
            for theme in THEMES:
                with self.subTest(view=view, theme=theme):
                    layout, low = self.got[view, theme]
                    self.assertLessEqual(layout.pop("width"), 390 if view == "inspector" else 480)
                    self.assertEqual((layout, low), ({"page": 0, "wide": [], "small": []}, []))

    def test_what_went_wrong_keeps_its_contrast_in_either_theme(self) -> None:
        for theme in THEMES:
            with self.subTest(theme=theme):
                self.assertEqual(self.got["trouble", theme], [["fc2-sr-notice", "fc2-help", "fc2-err"], []])

    def test_the_rail_marks_only_the_rerun_and_its_link_lands_on_the_focused_section(self) -> None:
        for theme in THEMES:
            with self.subTest(theme=theme):
                self.assertEqual(self.got["rows", theme], ["Data integrity Attempt 2 Passed", "Documentation Passed"])
                self.assertEqual(self.got["link", theme], "#/factonio?tab=work&ws=ledger-migration&unit=pr%3A184&section=specialist_reviews")
        self.assertEqual(self.got["landed"], ["fc2-sr", True])


if __name__ == "__main__":
    unittest.main()
