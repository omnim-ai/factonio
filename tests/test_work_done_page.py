"""`Review N for Mark Done` on the Work page, in Chromium under the host's real React, over the capture harness's synthetic
stores: what opens, drops and confirms a review, that one confirmation is one request, and what is said of it afterwards.
Replies are held and released on purpose and every step waits for what it needs. What the routes do:
`tests.test_work_done_review`, `tests.test_work_done_owner`."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.test_desktop_plugin import _capture_module
from tests.test_desktop_rail_chromium import _probe
from tests.test_work_active import ERRORS_JS, OUTLINE_JS, PANE_RING_JS
from tests.test_work_visits import LEDGER_JS

SIZES = {1440: 900, 650: 850}
REVIEW, CONFIRM, CANCEL = "[data-action=review-done]", "[data-action=confirm-done]", "[data-action=cancel-done]"
PANE = ".fc2-work-done"
FIN_ROW = "[data-section=finished] [data-row]"
UNKNOWN = "Outcome unknown. Refresh Work and check the Decision Trail before reviewing again."
MIXED = "56 marked Done · 1 already Done · 2 left open · 1 not found · 1 not confirmed"
OLDER = "Reviewing them all for Mark Done needs a newer Factonio backend."
# The visit `older`: from its first request on, a server without the two routes, which advertises neither. `__older` counts its
# answered `/status` reads: until one is in, the page cannot know what the server has.
OLDER_JS = r"""(() => { if (new URLSearchParams(location.search).get('visit') !== 'older') return;
  window.__older = 0;
  window.__fcRestFault = path => { const route = path.split('?')[0];
    if (route.startsWith('/v2/work/done')) return Promise.reject({ status: 404, body: { detail: 'Not Found' } });
    if (route !== '/status') return undefined;
    return import('/__harness/mock-data.js').then(mock => { const status = mock.v2Fixture(path); window.__older++;
      return { ...status, capabilities: status.capabilities.filter(c => !c.startsWith('v2_work_done')) }; }); }; })()"""
# `__hold(route)` keeps the replies of a route until `__answer(route, status)`: 0 lets them through, -1 loses the connection
# after the server did its work, any other fails with it.
SETUP_JS = r"""(async () => { const mock = await import('/__harness/mock-data.js'), held = new Map(), server = window.__fcRestFault;
  window.__fcRestFault = path => { const route = path.split('?')[0]; return !held.has(route) ? server?.(path) : new Promise((ok, no) => held.get(route).push([path, ok, no])); };
  window.__hold = route => { held.set(route, []); };
  window.__answer = (route, status) => { const waiting = held.get(route); held.delete(route); for (const [path, ok, no] of waiting) {
    if (status === 0) { ok(mock.v2Fixture(path)); continue; }
    if (status === -1) { mock.v2Fixture(path); no(new TypeError('Failed to fetch')); continue; }
    no({ status, body: { detail: { code: 'x', message: `Said with ${status}.` } } }); } };
  window.__until = async (is, most = 20000) => { const end = Date.now() + most; while (!is()) { if (Date.now() > end) throw Error(`never: ${is}`); await new Promise(r => setTimeout(r, 10)); }
    for (let i = 0; i < 3; i++) await new Promise(requestAnimationFrame); };
  window.__posts = () => window.__harnessRequests.filter(r => r.method === 'POST' && r.path.startsWith('/v2/work/')); return true; })()"""
SEEN_JS = r"""(() => { const q = s => document.querySelector(s), text = s => q(s)?.textContent.replaceAll('\u00a0', ' ') ?? null, a = document.activeElement, pane = q('.fc2-work-done');
  const shown = e => e !== null && e.getClientRects().length > 0;
  return { title: text('.fc2-work-done h2'), said: text('[data-part=done-said]'), held: text('[data-part=done-held]'), failed: text('[data-part=done-failed]'), note: text('[data-part=done-note] > span'),
    names: [...document.querySelectorAll('.fc2-work-done [data-ws]')].map(e => e.dataset.ws), outcomes: [...document.querySelectorAll('.fc2-work-done [data-ws]')].map(e => e.dataset.outcome ?? null),
    words: [...document.querySelectorAll('.fc2-dr-said')].map(e => e.textContent), confirm: (b => b === null ? null : [b.textContent, b.disabled])(q('[data-action=confirm-done]')),
    focus: a === pane ? 'pane' : a.dataset.action ?? a.dataset.row ?? a.className, posts: __posts().length, top: pane?.scrollTop ?? null, panes: [q('.fc2-work-list'), q('.fc2-work-detail'), pane].map(shown),
    counts: [...document.querySelectorAll('.fc2-work-bar .fc2-seg-btn')].map(e => e.textContent), finished: text('[data-section=finished] .fc2-wrow-n'), current: document.querySelectorAll('.fc2-wrow[aria-current]').length,
    moves: [...document.querySelectorAll('.fc2-work-done, .fc2-work-done *')].filter(e => { const s = getComputedStyle(e); return s.animationName !== 'none' || !(s.transitionDuration === '0s' || s.transitionProperty === 'none'); }).length,
    wide: document.documentElement.scrollWidth > innerWidth || (pane !== null && pane.scrollWidth > pane.clientWidth), errors: window.__pageErrors.length }; })()"""


class Page:
    """The owner at the page of `work-active`, or of another scene of it."""

    def __init__(self, page: Any, base: str, width: int) -> None:
        self.page, self.base, self.width = page, base, width
        page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": SIZES[width], "deviceScaleFactor": 1, "mobile": False})
        page.send("Page.enable")
        page.send("Page.addScriptToEvaluateOnNewDocument", {"source": ERRORS_JS})
        page.send("Page.addScriptToEvaluateOnNewDocument", {"source": OLDER_JS})

    def js(self, js: str) -> Any:
        return self.page.evaluate(js)

    def until(self, is_so: str) -> Any:
        self.js(f"__until(() => {is_so})")
        return self.js(SEEN_JS)

    def there(self, selector: str) -> Any:
        return self.until(f"document.querySelector({json.dumps(selector)}) !== null")

    def gone(self, selector: str = PANE) -> Any:
        return self.until(f"document.querySelector({json.dumps(selector)}) === null")

    def start(self, name: str, scene: str = "work-active", theme: str = "dark") -> None:
        self.page.goto(f"{self.base}/__harness/dashboard.html?tab=work&scene={scene}&theme={theme}&visit={name}#/factonio?tab=work")
        self.js(SETUP_JS)
        self.there("[data-section=finished]")

    def click(self, selector: str) -> None:
        self.js(f"document.querySelector({json.dumps(selector)}).click()")

    def key(self, selector: str, name: str = "Enter") -> None:
        self.js(f"document.querySelector({json.dumps(selector)}).focus()")
        self.page.press(name, 0)

    def fold(self) -> Any:
        if not self.js(f"document.querySelector('{REVIEW}') !== null"):
            self.click("[data-section=finished] .fc2-disc-btn")
        return self.there(REVIEW)

    def open(self) -> Any:
        """The review, opened with the keyboard."""
        self.fold()
        self.key(REVIEW)
        return self.there(f"{PANE} [data-ws]")

    def answered(self) -> Any:
        return self.there("[data-part=done-said]:not([data-phase=sending])")


def _probed(run: Any) -> dict[int, dict[str, Any]]:
    return _probe("real", lambda _mod, page, base: {w: run(Page(page, base, w)) for w in SIZES})


class TestBeforeItIsConfirmed(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.seen = _probed(cls._visit)

    @staticmethod
    def _visit(p: Page) -> dict[str, Any]:
        out: dict[str, Any] = {}
        p.start("drop")
        out["fold"] = p.fold()
        out["rows"] = p.js(f"[...document.querySelectorAll('{FIN_ROW}')].map(e => e.dataset.row)")
        out["open"] = p.open()
        out["ring"] = p.js(PANE_RING_JS)
        out["outlines"] = []
        for i in range(3):  # Cancel, then Mark N Done and Cancel after the names
            p.page.press("Tab", 0)
            out["outlines"].append((p.js(SEEN_JS)["focus"], p.js(OUTLINE_JS), p.js("(a => { const r = a.getBoundingClientRect(), p = a.closest('.fc2-work-done').getBoundingClientRect(); return r.top >= p.top && r.bottom <= p.bottom; })(document.activeElement)")))
            if i == 1:
                out["last"] = p.js(f"document.querySelector('{CONFIRM}').compareDocumentPosition([...document.querySelectorAll('{PANE} [data-ws]')].at(-1)) === Node.DOCUMENT_POSITION_PRECEDING")
        ways: dict[str, Any] = {}
        p.key(CANCEL)
        ways["cancel"] = p.gone()
        p.open()
        p.page.press("Escape", 0)
        ways["Escape"] = p.gone()
        p.open()
        p.js("(s => { s.value = 'orchard'; s.dispatchEvent(new Event('change', { bubbles: true })); })(document.querySelector('.fc2-work-bar [data-filter=repo]'))")
        ways["a filter"] = p.gone()
        p.there("[data-section=finished]")
        out["filtered"] = p.open()
        p.js("history.back()")
        ways["Back"] = p.gone()
        p.js("history.forward()")
        ways["Forward"] = p.until("document.querySelector('.fc2-work-bar [data-filter=repo]')?.value === 'orchard'")
        p.there("[data-section=finished]")
        p.open()
        p.js(LEDGER_JS)
        p.gone(".fc2-work")
        p.js("history.back()")
        ways["another tab and Back"] = p.there("[data-section=finished]")
        if p.width == 1440:
            p.open()
            p.click("[data-row=signal-orchard]")
            ways["a row"] = p.gone()
            p.open()
            p.click("[data-row=signal-orchard]")  # already the picked one
            ways["the same row"] = p.gone()
        p.open()
        p.js("__fcSetProfile('another')")
        ways["another profile"] = p.gone()
        out["ways"] = ways

        p.start("reads")
        p.js("__hold('/v2/work/done-review')")
        p.fold()
        p.key(REVIEW)
        out["loading"] = p.there(f"{PANE} [data-state=loading]")
        p.key(CANCEL)
        p.gone()
        p.js("__answer('/v2/work/done-review', 0)")
        out["late"] = p.until("true")
        p.js("__hold('/v2/work/done-review')")
        p.key(REVIEW)
        p.there(PANE)
        p.js("__answer('/v2/work/done-review', 503)")
        out["failed"] = p.there("[data-part=done-failed]")
        p.key("[data-action=reread-done]")
        out["reread"] = p.there(f"{PANE} [data-ws]")
        p.start("worker", "work-done-worker")
        out["worker"] = p.there("[data-part=done-held]")
        p.click(CONFIRM)
        out["worker pressed"] = p.until("true")

        p.start("older")
        p.until("window.__older > 0")
        p.key("[data-section=finished] .fc2-disc-btn")
        out["older"] = p.there(FIN_ROW)
        out["older fold"] = p.js("""(() => { const fold = document.querySelector('[data-section=finished]'), why = fold.querySelector('[data-part=done-older]');
          return { why: why?.textContent ?? null, seen: (why?.getClientRects().length ?? 0) > 0, rows: fold.querySelectorAll('[data-row]').length,
            offers: [...document.querySelectorAll('button')].map(b => b.textContent).filter(t => /Mark .*Done/.test(t)), sent: __harnessRequests.filter(r => r.path.startsWith('/v2/work/done')).map(r => [r.method, r.path]) }; })()""")
        return out

    def test_it_lists_every_finished_name_in_order_before_its_one_confirmation(self) -> None:
        for width, seen in self.seen.items():
            opened = seen["open"]
            self.assertEqual((opened["names"], len(opened["names"]), opened["title"]), (seen["rows"], 61, "Mark 61 Workstreams Done?"))
            self.assertEqual((opened["confirm"], opened["focus"], opened["top"], opened["posts"], seen["last"]), (["Mark 61 Done", False], "pane", 0, 0, True))
            self.assertEqual((opened["panes"], opened["current"]), ([width == 1440, False, True], 0))
            self.assertEqual((opened["moves"], opened["wide"], opened["errors"]), (0, False, 0))
            self.assertEqual((len(seen["filtered"]["names"]), seen["filtered"]["confirm"]), (20, ["Mark 20 Done", False]))

    def test_focus_is_in_view_and_its_outline_clear_of_text(self) -> None:
        for _, seen in self.seen.items():
            self.assertEqual((seen["ring"]["ring"], seen["ring"]["covered"], seen["ring"]["cut"]), (["solid", 2], [], False))
            self.assertEqual([(name, o["covered"], o["clipped"], inside) for name, o, inside in seen["outlines"]],
                             [(name, [], None, True) for name in ("cancel-done", "confirm-done", "cancel-done")])

    def test_every_way_out_writes_nothing_and_drops_it(self) -> None:
        for width, seen in self.seen.items():
            self.assertEqual(len(seen["ways"]), 9 if width == 1440 else 7)
            for way, after in seen["ways"].items():
                with self.subTest(way=way):
                    self.assertEqual((after["title"], after["confirm"], after["note"], after["posts"], after["errors"]), (None, None, None, 0, 0))
            for way in ("cancel", "Escape"):
                self.assertEqual((seen["ways"][way]["focus"], seen["ways"][way]["panes"]), ("review-done", [True, width == 1440, False]))

    def test_a_late_a_failed_and_a_workers_review_have_no_enabled_confirmation(self) -> None:
        for _, seen in self.seen.items():
            self.assertEqual((seen["loading"]["confirm"], seen["late"]["title"], seen["late"]["posts"]), (None, None, 0))
            self.assertEqual((seen["failed"]["confirm"], seen["failed"]["failed"]), (None, "Could not read the review: Said with 503."))
            self.assertEqual((seen["reread"]["confirm"], seen["reread"]["focus"]), (["Mark 61 Done", False], "pane"))
            for worker in (seen["worker"], seen["worker pressed"]):
                self.assertEqual((worker["confirm"], len(worker["names"]), worker["posts"]), (["Mark 61 Done", True], 61, 0))
            self.assertIn("Only the owner", seen["worker"]["held"])

    def test_an_older_server_gets_an_explanation_no_button_and_no_request(self) -> None:
        for _, seen in self.seen.items():
            self.assertEqual(seen["older fold"], {"why": OLDER, "seen": True, "rows": 61, "offers": [], "sent": []})
            self.assertEqual((seen["older"]["title"], seen["older"]["confirm"], seen["older"]["errors"], seen["older"]["wide"]), (None, None, 0, False))


class TestOnceConfirmed(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.seen = _probed(cls._visit)

    @staticmethod
    def _visit(p: Page) -> dict[str, Any]:
        out: dict[str, Any] = {}
        p.start("twice")
        p.open()
        p.js("__hold('/v2/work/done')")
        p.js(f"(b => {{ b.click(); b.click(); }})(document.querySelector('{CONFIRM}'))")
        out["sending"] = p.there("[data-phase=sending]")
        p.js("__answer('/v2/work/done', 0)")
        out["done"] = p.answered()
        out["sent"] = p.js("(async () => { const [post] = __posts(), mock = await import('/__harness/mock-data.js'); return { ...post, at: 0 }; })()")
        out["settled"] = p.until("[...document.querySelectorAll('.fc2-work-bar .fc2-seg-btn')].length === 2 && document.querySelector('[data-section=finished]') === null")
        out["link"] = p.js(f"document.querySelector('{PANE} [data-ws] a').getAttribute('href')")
        p.key("[data-action=close-done]")
        out["closed"] = p.gone()
        p.js("location.hash = '#/factonio?tab=work&ws=index-frost-warnings'")
        p.there(".fc2-inspector[data-ws=index-frost-warnings] .fc2-insp-head")
        out["detail"] = p.js("document.querySelector('.fc2-insp-head').textContent")
        p.js("location.hash = '#/factonio?tab=work&status=done'")
        p.there("[data-part=total]")
        out["all"] = p.js("document.querySelector('[data-part=total]').textContent")

        p.start("held key", "work-done-partial")  # its receipt is on show; the list still has what was left open
        out["partial"] = p.answered()
        p.key("[data-action=close-done]")
        p.gone()
        p.js("__hold('/v2/work/done')")
        p.open()
        p.js(f"document.querySelector('{CONFIRM}').focus()")
        enter = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13}
        for i in range(6):
            p.page.send("Input.dispatchKeyEvent", {**enter, "type": "keyDown", "text": "\r", "autoRepeat": i > 0})
        p.page.send("Input.dispatchKeyEvent", {**enter, "type": "keyUp"})
        out["held key"] = p.there("[data-phase=sending]")
        p.js(LEDGER_JS)
        p.gone(".fc2-work")
        p.js("history.back()")
        out["away"] = p.there("[data-part=done-note]")
        p.fold()
        p.key(REVIEW)
        out["no second"] = p.until("true")
        p.js("__answer('/v2/work/done', 0)")
        out["said"] = p.until("!document.querySelector('[data-part=done-note]').textContent.includes('Marking')")
        p.key("[data-action=show-done]")
        out["shown"] = p.there("[data-part=done-said]")

        for name, status in (("lost", -1), ("failed", 503), ("refused", 409)):
            p.start(name)
            p.open()
            p.js("__hold('/v2/work/done')")
            p.key(CONFIRM)
            p.there("[data-phase=sending]")
            p.js(f"__answer('/v2/work/done', {status})")
            out[name] = p.answered()
            p.key("[data-action=refresh-work]" if status != 409 else "[data-action=close-done]")
            out[f"{name} after"] = p.gone()
        return out

    def test_two_presses_and_a_held_key_send_the_served_review_once(self) -> None:
        for _, seen in self.seen.items():
            sent = seen["sent"]
            self.assertEqual((seen["sending"]["posts"], seen["sending"]["confirm"], seen["sending"]["focus"]), (1, None, "pane"))
            self.assertEqual((sent["path"], set(sent["body"]), sent["body"]["confirmed"]), ("/v2/work/done", {"review", "entries", "confirmed"}, True))
            self.assertEqual([e["workstream"] for e in sent["body"]["entries"]], seen["sending"]["names"])
            self.assertEqual({frozenset(e) for e in sent["body"]["entries"]}, {frozenset(("workstream", "title", "repo", "pin"))})
            self.assertEqual((seen["done"]["posts"], seen["closed"]["posts"]), (1, 1))
            self.assertEqual(seen["held key"]["posts"], 2)  # the scene sent one itself

    def test_after_it_the_list_all_and_the_detail_agree(self) -> None:
        for _, seen in self.seen.items():
            self.assertEqual((seen["done"]["said"], set(seen["done"]["outcomes"]), seen["done"]["focus"]), ("61 marked Done", {"done"}, "pane"))
            self.assertEqual((seen["settled"]["finished"], seen["settled"]["counts"]), (None, ["Active12", "All150"]))
            self.assertIn("workstream=", seen["link"])
            self.assertEqual((seen["closed"]["title"], seen["closed"]["note"], seen["closed"]["focus"]), (None, None, "fc2-work-list"))
            self.assertIn("Done", seen["detail"])
            self.assertEqual(seen["all"], "121 Workstreams")

    def test_a_mixed_receipt_counts_each_outcome_and_lists_what_is_open_first(self) -> None:
        for _, seen in self.seen.items():
            got = seen["partial"]
            self.assertEqual((got["said"], got["outcomes"][:4], set(got["outcomes"][4:])), (MIXED, ["changed", "refused", "not_found", "unreadable"], {"done", "already_done"}))
            self.assertEqual(got["words"][1], "Left open · Refused · 1 Card is not finished.")
            self.assertEqual((got["moves"], got["wide"], got["errors"], got["confirm"]), (0, False, 0, None))

    def test_what_was_sent_stays_said_after_leaving_and_nothing_else_is_sent(self) -> None:
        for _, seen in self.seen.items():
            self.assertEqual((seen["away"]["title"], seen["away"]["note"]), (None, "Marking 2 Workstreams Done…"))
            self.assertEqual((seen["no second"]["title"], seen["no second"]["posts"]), (None, seen["away"]["posts"]))
            self.assertEqual((seen["said"]["note"], seen["shown"]["said"], seen["shown"]["confirm"]), ("2 marked Done", "2 marked Done", None))

    def test_a_lost_answer_is_unknown_and_is_looked_up_not_sent_again(self) -> None:
        for _, seen in self.seen.items():
            for name in ("lost", "failed"):
                self.assertEqual((seen[name]["said"], seen[name]["confirm"], set(seen[name]["words"]), seen[name]["posts"]), (UNKNOWN, None, {"Not confirmed"}, 1))
                self.assertEqual((seen[f"{name} after"]["title"], seen[f"{name} after"]["posts"]), (None, 1))
            self.assertEqual((seen["refused"]["said"], seen["refused"]["confirm"], seen["refused"]["words"], seen["refused"]["posts"]), ("Said with 409.", None, [], 1))
            self.assertEqual((seen["refused after"]["focus"], seen["refused after"]["finished"]), ("review-done", "61"))


# The names and reasons served from here on are long: one unbroken, one a sentence, each beside a link.
LONG_JS = r"""(() => { const server = window.__fcRestFault; window.__fcRestFault = path => { const route = path.split('?')[0];
  if (!route.startsWith('/v2/work/done')) return server?.(path);
  return import('/__harness/mock-data.js').then(mock => { const body = mock.v2Fixture(path);
    const long = (rows, change) => rows.map((r, i) => (i === 0 ? { ...r, ...change('x'.repeat(240)) } : i === 1 ? { ...r, ...change('It changed since the review and is open again. '.repeat(8).trim()) } : r));
    return body.entries ? { ...body, entries: long(body.entries, title => ({ title })) } : { ...body, results: long(body.results, reason => ({ reason })) }; }); }; })()"""
IN_VIEW_JS = """(a => { const r = a.getBoundingClientRect(), p = a.closest('.fc2-work-list, .fc2-work-detail').getBoundingClientRect(), s = getComputedStyle(a);
  return [r.top >= p.top && r.bottom <= p.bottom, s.outlineStyle, s.outlineWidth, s.outlineOffset]; })(document.activeElement)"""
RESULT_LINK = "fc2-nav-link"


class TestEveryFocusStop(unittest.TestCase):
    """Tab through every stop of each state of the review and its result: the outline is in view and clear of all text."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.seen = _probe("real", lambda _mod, page, base: {(w, theme): cls._visit(Page(page, base, w), theme) for w in SIZES for theme in ("dark", "light")})

    @staticmethod
    def _stops(p: Page) -> list[Any]:
        """Each stop after the focused one, until the focus leaves the pane."""
        stops: list[Any] = []
        while len(stops) < 100:
            p.page.press("Tab", 0)
            ring = p.js(OUTLINE_JS)
            if ring is None:
                break
            stops.append((ring["name"], ring["covered"], ring["clipped"], p.js(IN_VIEW_JS)))
        return stops

    @classmethod
    def _visit(cls, p: Page, theme: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        p.start("mixed", "work-done-partial", theme)
        p.answered()
        out["mixed"] = cls._stops(p)

        p.start("held", "work-done-worker", theme)
        p.there("[data-part=done-held]")
        out["held"] = cls._stops(p)

        p.start("reads", theme=theme)
        p.fold()
        p.js("__hold('/v2/work/done-review')")
        p.key(REVIEW)
        p.there(f"{PANE} [data-state=loading]")
        out["loading"] = cls._stops(p)
        p.js("__answer('/v2/work/done-review', 503)")
        p.there("[data-part=done-failed]")
        p.js(f"document.querySelector('{PANE}').focus()")
        out["failed"] = cls._stops(p)

        p.start("lost", theme=theme)
        p.open()
        p.js("__hold('/v2/work/done')")
        p.key(CONFIRM)
        p.there("[data-phase=sending]")
        p.js("__answer('/v2/work/done', -1)")
        p.answered()
        out["unknown"] = cls._stops(p)

        p.start("long", theme=theme)
        p.js(LONG_JS)
        p.open()
        p.key(CONFIRM)
        out["long seen"] = p.answered()
        out["long"] = cls._stops(p)
        p.js(LEDGER_JS)
        p.gone(".fc2-work")
        p.js("history.back()")
        p.there("[data-part=done-note]")
        p.js("document.querySelector('.fc2-work-list').focus()")
        out["note"] = [stop for stop in cls._stops(p) if stop[0] == "show-done"]
        return out

    def test_each_outline_is_in_view_and_clear_of_text(self) -> None:
        stops = {"mixed": ["close-done"] + [RESULT_LINK] * 57, "held": ["cancel-done"] * 2, "loading": ["cancel-done"], "failed": ["reread-done", "cancel-done"],
                 "unknown": ["refresh-work", RESULT_LINK], "long": ["close-done"] + [RESULT_LINK] * 61, "note": ["show-done"]}
        self.assertEqual(len(self.seen), 4)
        for at, seen in self.seen.items():
            for state, names in stops.items():
                with self.subTest(at=at, state=state):
                    self.assertEqual([name for name, *_ in seen[state]], names)
                    self.assertEqual([stop for stop in seen[state] if stop[1:] != ([], None, [True, "solid", "2px", "2px"])], [])

    def test_a_long_name_and_a_long_reason_beside_a_link_wrap_in_the_pane(self) -> None:
        for at, seen in self.seen.items():
            with self.subTest(at=at):
                got = seen["long seen"]
                self.assertEqual((min(map(len, got["words"][:2])) > 240, got["wide"], got["moves"], got["errors"]), (True, False, 0, 0))


class TestCaptureScenes(unittest.TestCase):
    """The capture tool's own pictures of the review: one taken before its controls were there is an error, not a picture."""

    def capture(self, control: str = "") -> tuple[int, dict[str, Any], str]:
        """``(exit code, qa-overflow.json, stderr)`` of the scenes, with ``control`` renamed so that no page has it."""
        mod = _capture_module("capture_readme_media_work_done")
        try:
            mod.find_chrome()
        except FileNotFoundError as exc:
            raise unittest.SkipTest(str(exc)) from exc
        route = "/__harness/dashboard.html"
        kind, html = mod.VIRTUAL_ROUTES[route]
        if control:
            self.assertEqual(html.count(f"'{control}'"), 1)
            html = html.replace(f"'{control}'", "'[data-action=no-such-control]'")
        none: dict[str, Any] = {name: {} for name in ("STATIC_CAPTURES", "PUBLISHED_EXTRA_CAPTURES", "QA_STATIC_CAPTURES", "INTERVENTION_QA", "INSIGHTS_QA", "DEPENDENCIES_QA")}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.multiple(mod, **none), mock.patch.dict(mod.VIRTUAL_ROUTES, {route: (kind, html)}), \
                mock.patch("sys.argv", ["capture", "--capture", "--only", "dashboard", "--out", tmp, "--qa-dir", tmp]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = mod.main()
            return code, json.loads((Path(tmp) / "qa-overflow.json").read_text(encoding="utf-8")), err.getvalue()

    def test_the_three_scenes_pass(self) -> None:
        names = ("dashboard-work-done.png", "dashboard-work-done-partial-650-light.png", "dashboard-work-done-worker.png")
        code, report, err = self.capture()
        self.assertEqual((code, report, "Error:" in err), (0, dict.fromkeys(names, ""), False))

    def test_a_control_that_never_appears_fails_the_capture_by_its_name(self) -> None:
        for name, control, scenes in (("finished", "[data-section=finished] .fc2-disc-btn", 3), ("review-done", "[data-action=review-done]", 3),
                                      ("confirm-done", "[data-action=confirm-done]:enabled", 1)):
            with self.subTest(name=name):
                code, report, err = self.capture(control)
                failed = {scene: found for scene, found in report.items() if found != ""}
                self.assertEqual((code, len(report), len(failed)), (1, 3, scenes))
                for scene, found in failed.items():
                    self.assertEqual(found.split(",")[0], f"{name}:missing")
                    self.assertIn(f"Error: {scene} data-qa-overflow is", err)
