"""The owner countersign in real Chromium, on the capture harness's `?scene=sign`: a real mouse and keyboard hold, the
typed SHA, a hold after a corrected reason, Back and Forward or an invalidation during a hold, the receipt while slow reads answer, a refusal, where focus stays when a form's
write fails, and the review's layout at every sidebar width."""

from __future__ import annotations

import json
import time
import unittest
from typing import Any
from unittest import mock

import tests.test_desktop_rail_chromium as rail
from tests.test_desktop_rail_chromium import _probe

SIGN = '[data-kind="countersign"] '
REVIEW = '[data-action="toggle-item"]'  # the first pending question's row
POSTS = "window.__harnessRequests.filter(r => r.method === 'POST' && r.path === '/countersign').map(r => r.body)"
STATE = """(() => { const act = document.querySelector('.fc2-asks [data-kind="countersign"]'), line = act?.querySelector('[data-part=progress]'); return {
  posts: %s.length, items: document.querySelectorAll('.fc2-asks .fc2-item').length, text: act?.innerText ?? null,
  holding: act?.querySelector('[data-action=hold]')?.dataset.holding ?? null, hint: act?.querySelector('[data-part=hold-hint]')?.innerText ?? null,
  why: act?.querySelector('textarea')?.value ?? null, focus: document.activeElement.classList.contains('fc2-receipt'),
  offers: document.querySelectorAll('[data-kind="countersign"] :is([data-action=hold], [data-action=open-confirm])').length,
  count: document.querySelector('.fc2-beacon')?.innerText.replace(/\\s+/g, ' ') ?? null,
  answered: window.__answered ?? null, progress: line?.checkVisibility({ visibilityProperty: true, opacityProperty: true }) ? line.innerText : null }; })()""" % POSTS
#: Count the countersign requests the scene has answered, in `window.__answered`.
ANSWERED = """(() => { const answer = window.__fcV2Scene, done = () => { window.__answered++; }; window.__answered = 0;
  window.__fcV2Scene = (path, ...rest) => { const served = answer(path, ...rest); if (path === '/countersign') served.then(done, done); return served; }; })()"""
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
        return list(self.page.evaluate(f"""(() => {{ const e = document.querySelector({json.dumps('.fc2-asks ' + selector)}); e.scrollIntoView({{ block: 'center' }});
          const b = e.getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2]; }})()"""))

    def review(self, kind: str) -> None:
        """Open the question that offers `kind`."""
        self.click(f'[data-id^="{SCOPES[kind]}"] [data-action="toggle-item"]')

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


SCOPES = {"countersign": "review_rejection", "countersign_specialists": "specialist_rejection"}  # each action's question kind
HELD = """(() => { const act = document.querySelector('.fc2-asks [data-kind="%s"]'); return [location.hash, %s.length,
  act.querySelector('[data-action=hold]')?.dataset.holding, act.querySelector('[data-part=hold-hint]')?.innerText, act.querySelector('textarea')?.value]; })()"""


def _navigate_while_holding(page: Any, base: str, kind: str) -> list[Any]:
    """The state after each navigation made 150 ms into a hold and 1.1 s later, then the bodies one whole hold sends."""
    hand, act, out = _Hand(page), f'[data-kind="{kind}"] ', []
    page.goto(f"{base}/__harness/sidebar.html?scene=sign&pane=320")
    page.evaluate("location.hash = '#/one'; history.pushState(null, '', '#/two')")
    hand.review(kind)
    hand.click(act + "[data-action=open-confirm]")
    hand.write("Fine for now.")

    def travel(step: int) -> None:
        nav = page.send("Page.getNavigationHistory", {})
        page.send("Page.navigateToHistoryEntry", {"entryId": nav["entries"][nav["currentIndex"] + step]["id"]})

    for by, go in (("mouse", lambda: travel(-1)), ("Space", lambda: travel(1)), ("mouse", lambda: page.evaluate("history.pushState(null, '', '#/three')"))):
        at = hand.at(act + "[data-action=hold]")
        page.evaluate(f"document.querySelector('.fc2-asks {act}[data-action=hold]').focus()")
        hand.mouse("mousePressed", at) if by == "mouse" else hand.key("keyDown")
        time.sleep(0.15)
        armed = page.evaluate(HELD % (kind, POSTS))[2]
        go()
        time.sleep(1.1)
        out.append([armed, *page.evaluate(HELD % (kind, POSTS))])
        hand.mouse("mouseReleased", at) if by == "mouse" else hand.key("keyUp")
    at = hand.at(act + "[data-action=hold]")
    hand.mouse("mousePressed", at)
    time.sleep(1.3)
    hand.mouse("mouseReleased", at)
    return [*out, page.evaluate(POSTS)]


def _run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    hand = _Hand(page)
    for pane, theme in ((260, "light"), (320, "dark"), (560, "light")):
        page.goto(f"{base}/__harness/sidebar.html?scene=sign&pane={pane}&theme={theme}")
        hand.click(REVIEW)
        hand.click(SIGN + "[data-action=open-confirm]")
        hand.click(SIGN + "[data-action=type-sha]")
        out["overflow", pane] = page.evaluate(OVERFLOW)

    page.goto(f"{base}/__harness/sidebar.html?scene=sign&pane=320")
    page.evaluate(ANSWERED)
    out["start"] = page.evaluate(STATE)
    hand.click(REVIEW)
    hand.click(SIGN + "[data-action=open-confirm]")
    hand.write("Fine for now.")  # the opened form's field has the focus
    hand.click(SIGN + "[data-action=hold]")
    out["click"] = page.evaluate(STATE)
    page.evaluate("document.querySelector('.fc2-asks [data-action=hold]').focus()")
    hand.key("keyDown")
    out["armed"] = hand.until("s.holding === 'true'", 2)
    hand.key("keyUp")
    out["released"] = hand.until("s.holding === 'false'", 2)
    hold = hand.at(SIGN + "[data-action=hold]")
    hand.mouse("mousePressed", hold)
    # The request is logged before React renders its progress, so wait for both at once, until the answer.
    out["sending"] = hand.until("s.answered > 0 || s.posts === 1 && s.progress === 'Sending\u2026'")
    hand.mouse("mouseReleased", hold)
    out["recorded"] = hand.until("s.text === 'Recorded; refreshing\u2026'")
    out["settled"] = hand.until("s.items === 1")
    out["body"] = page.evaluate(POSTS)

    page.goto(f"{base}/__harness/sidebar.html?scene=sign&pane=320&refuse=1")
    hand.click(REVIEW)
    hand.click(SIGN + "[data-action=open-confirm]")
    hand.write("Fine for now.")
    hand.click(SIGN + "[data-action=type-sha]")
    hand.click(SIGN + "[data-action=sha]")
    hand.write("7BE31C9")
    time.sleep(0.2)
    out["typed"] = page.evaluate(STATE)
    hand.click(SIGN + "[data-action=confirm-sha]")
    out["refused"] = hand.until("s.text.includes('Nothing was recorded')")
    for kind in SCOPES:
        out["navigated", kind] = _navigate_while_holding(page, base, kind)
    return out


def _invalidate_while_holding(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
    """Per scope, one hold left alone, then one whose reads are invalidated 150 ms in and answer, unchanged, long after it
    would have sent: its state once canceled, past its deadline, pressed again before they answer, and the bodies sent by
    one whole hold after they did."""
    hand, out = _Hand(page), {}
    for kind in SCOPES:
        act = f'[data-kind="{kind}"] '
        for invalidated in (False, True):
            page.goto(f"{base}/__harness/sidebar.html?scene=sign&pane=320")
            page.evaluate("import('@hermes/plugin-sdk').then(sdk => { window.__client = sdk.useQueryClient(); })")
            hand.review(kind)
            hand.click(act + "[data-action=open-confirm]")
            hand.write("Fine for now.")
            at = hand.at(act + "[data-action=hold]")
            hand.mouse("mousePressed", at)
            time.sleep(0.15)
            steps = [page.evaluate(HELD % (kind, POSTS))[1:]]
            if invalidated:
                page.evaluate("window.__readDelay = 2500; void window.__client.invalidateQueries({ queryKey: ['factonio', 'v2'] })")
                steps.append(page.evaluate(HELD % (kind, POSTS))[1:])
                time.sleep(1.2)
                steps.append(page.evaluate(HELD % (kind, POSTS))[1:])
                hand.mouse("mouseReleased", at)
                if steps[-1][0] != 0:  # sent although canceled: there is no hold left to press
                    out[kind, invalidated] = [steps, []]
                    continue
                hand.mouse("mousePressed", at)
                time.sleep(0.1)
                steps.append(page.evaluate(HELD % (kind, POSTS))[1:])
                hand.mouse("mouseReleased", at)
                end = time.monotonic() + 8
                while page.evaluate("window.__reads") and time.monotonic() < end:
                    time.sleep(0.05)
                time.sleep(0.1)
                at = hand.at(act + "[data-action=hold]")
                hand.mouse("mousePressed", at)
            time.sleep(1.3)
            hand.mouse("mouseReleased", at)
            out[kind, invalidated] = [steps, [body["why"] for body in page.evaluate(POSTS)]]
    return out


#: The open form's field error, the bodies sent, its hold hint, and how far its hold button has moved since `WATCH`.
CORRECTED = """(() => { const act = document.querySelector('.fc2-asks [data-kind="%s"]'); return [act.querySelector('.fc2-field .fc2-err')?.innerText ?? null, %s.map(b => b.why),
  act.querySelector('[data-part=hold-hint]')?.innerText ?? null, window.__moved ?? null]; })()"""
#: Follow the hold button on every frame until its request is sent.
WATCH = """(() => { const hold = document.querySelector('.fc2-asks [data-kind="%s"] [data-action=hold]'), top = hold.getBoundingClientRect().top; window.__moved = 0;
  const frame = () => { if (%s.length > 0 || !hold.isConnected) return; window.__moved = Math.max(window.__moved, Math.abs(hold.getBoundingClientRect().top - top)); requestAnimationFrame(frame); }; frame(); })()"""


def _correct_a_blank_reason(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
    """Per scope and width: the form after a whole hold without a reason, once the reason is typed, and after the next
    hold, whose pointer stays still (``leaves``: goes off the button halfway)."""
    hand, out = _Hand(page), {}
    for kind in SCOPES:
        for pane, leaves in ((260, False), (320, False), (560, False), (320, True)):
            page.goto(f"{base}/__harness/sidebar.html?scene=sign&pane={pane}")
            hand.review(kind)
            hand.click(f'[data-kind="{kind}"] [data-action=open-confirm]')
            steps = []
            for reason in (None, "Accepted."):
                if reason is not None:
                    hand.write(reason)  # the refused attempt left the focus on the field
                    time.sleep(0.1)
                    steps.append(page.evaluate(CORRECTED % (kind, POSTS))[:2])
                at = hand.at(f'[data-kind="{kind}"] [data-action=hold]')
                page.evaluate(WATCH % (kind, POSTS))
                hand.mouse("mousePressed", at)
                if leaves and reason is not None:
                    time.sleep(0.4)
                    hand.mouse("mouseMoved", [at[0], at[1] + 60])
                time.sleep(1.2)
                hand.mouse("mouseReleased", at)
                steps.append(page.evaluate(CORRECTED % (kind, POSTS))[: 2 if reason is None else 4])
            out[kind, pane, leaves] = steps
    return out


MOCK = "/__harness/mock-data.js"
#: The scene's reads wait `window.__readDelay` ms once set; `window.__reads` counts those not answered yet.
SLOW_READS = (("const wait = settled - Date.now();", "const wait = Math.max(window.__readDelay ?? 0, settled - Date.now());"),
              ("new Promise(resolve => setTimeout(() => resolve(servedPayload(now)), wait));",
               "(window.__reads = (window.__reads ?? 0) + 1, new Promise(resolve => setTimeout(() => { window.__reads--; resolve(servedPayload(now)); }, wait)));"))
#: The scene's first question alone, with both actions: a plain confirm form whose write fails, and the specialist countersign.
FAILING_FORM = (("Object.entries(SG_ITEMS).filter(", "[['checks', { ...SG_ITEMS.checks, actions: Object.values(SG_ITEMS).flatMap(i => i.actions) }]].filter("),
                ("sgSign({ kind: 'countersign', label: 'Countersign',\n", "sgSign({ kind: 'revoke_countersign', confirmation: 'confirm', label: 'Revoke',\n"),
                ("status: 409, body: { detail: { ok: false, error: SG_REFUSAL } }", "status: 500, body: { detail: 'The write failed.' }"))
FORM, OTHER = '[data-kind="revoke_countersign"] ', '[data-kind="countersign_specialists"] '
FOCUS = """(() => { const act = k => document.querySelector(`.fc2-asks [data-kind="${k}"]`), e = document.activeElement, form = act('revoke_countersign');
  return [e.closest('[data-kind]')?.dataset.kind ?? null, e.tagName, form.querySelector('textarea')?.value ?? null, act('countersign_specialists').querySelector('textarea')?.value ?? null,
    form.innerText.includes('The write failed.')]; })()"""


def _fail_a_form(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
    """Where focus and the text typed next are once the form's write failed, by where the owner was meanwhile."""
    out: dict[Any, Any] = {}
    hand = _Hand(page)
    for where in ("moved", "canceled", "stayed"):
        page.goto(f"{base}/__harness/sidebar.html?scene=sign&pane=320&refuse=1")
        hand.click(REVIEW)
        hand.click(OTHER + "[data-action=open-confirm]")
        hand.click(FORM + "[data-action=open-confirm]")
        if where == "stayed":
            hand.click(FORM + "[data-action=confirm]")  # refused for its blank reason, before anything is sent
            out["blank"] = page.evaluate(FOCUS)
        hand.write("first")
        hand.click(FORM + "[data-action=confirm]")
        if where == "canceled":
            hand.click(FORM + "[data-action=cancel]")
        if where != "stayed":
            hand.click(OTHER + "textarea")
            hand.write("half ")
        end = time.monotonic() + 8
        while not page.evaluate(FOCUS)[-1] and time.monotonic() < end:
            time.sleep(0.05)
        time.sleep(0.1)
        held = page.evaluate(FOCUS)[:2]
        hand.write("typed")
        out[where] = [*held, *page.evaluate(FOCUS)[2:]]
    return out


def _probe_edited(edits: tuple[tuple[str, str], ...], run: Any) -> dict[Any, Any]:
    """`_probe` of ``run`` over the scene's mock data with ``edits``."""
    mod = rail._focus_module()
    kind, js = mod.media.VIRTUAL_ROUTES[MOCK]
    for old, new in edits:
        if js.count(old) != 1:
            raise AssertionError(f"the mock data no longer has exactly one: {old}")
        js = js.replace(old, new)
    with mock.patch.dict(mod.media.VIRTUAL_ROUTES, {MOCK: (kind, js)}), mock.patch.object(rail, "_focus_module", return_value=mod):
        return _probe("real", run)


class TestCorrectedReasonInChromium(unittest.TestCase):
    def test_a_typed_reason_clears_its_error_so_the_next_hold_stays_under_the_pointer_and_sends_once(self) -> None:
        got = _probe("real", _correct_a_blank_reason)
        self.assertEqual(len(got), 8)
        for (kind, pane, leaves), (blank, typed, held) in got.items():
            with self.subTest(kind=kind, pane=pane, leaves=leaves):
                sent, hint = ([], "Canceled. Nothing was sent.") if leaves else (["Accepted."], held[2])
                self.assertEqual([blank, typed, held], [["Why is required.", []], [None, []], [None, sent, hint, 0]])


class TestInvalidatedHoldInChromium(unittest.TestCase):
    def test_invalidated_reads_cancel_the_hold_and_only_a_whole_new_one_after_they_answer_sends(self) -> None:
        got = _probe_edited(SLOW_READS, _invalidate_while_holding)
        why = "Fine for now."
        armed, canceled = [0, "true", "Holding. Release to cancel.", why], [0, "false", "Canceled. Nothing was sent.", why]
        refused = [0, "false", "Review refreshing. Hold again.", why]
        for kind in SCOPES:
            with self.subTest(kind=kind):
                self.assertEqual(got[kind, False], [[armed], [why]])
                self.assertEqual(got[kind, True], [[armed, canceled, canceled, refused], [why]])


class TestFailedFormFocusInChromium(unittest.TestCase):
    def test_a_failed_write_leaves_focus_where_the_owner_went_and_a_missing_reason_takes_it_at_once(self) -> None:
        got = _probe_edited(FAILING_FORM, _fail_a_form)
        self.assertEqual(got, {
            "moved": ["countersign_specialists", "TEXTAREA", "first", "half typed", True],
            "canceled": ["countersign_specialists", "TEXTAREA", None, "half typed", True],
            "blank": ["revoke_countersign", "TEXTAREA", "", "", False],
            "stayed": ["revoke_countersign", "TEXTAREA", "firsttyped", "", True],
        })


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
        s = self.got["sending"]
        self.assertEqual((s["posts"], s["answered"], s["progress"]), (1, 0, "Sending\u2026"))
        self.assertIn("Sending\u2026", s["text"])
        [body] = self.got["body"]
        self.assertRegex(body.pop("idempotency_key"), "^ak_")
        self.assertEqual(body, {"repo": "acme/accounts", "change_id": 418, "expected_head_sha": "7be31c94d2a05f6e8b1c3d7a9f042e6b58c1d0a3",
                                "verify_card_ids": ["t_418c", "t_418b"], "workstream": "ws-sign", "why": "Fine for now.", "confirmed": True})

    def test_a_navigation_cancels_the_hold_in_a_sidebar_that_stays_and_only_a_whole_new_hold_sends(self) -> None:
        for kind in SCOPES:
            with self.subTest(kind=kind):
                *moves, sent = self.got["navigated", kind]
                self.assertEqual(moves, [["true", route, 0, "false", "Canceled. Nothing was sent.", "Fine for now."] for route in ("#/one", "#/two", "#/three")])
                self.assertEqual([body["why"] for body in sent], ["Fine for now."])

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
