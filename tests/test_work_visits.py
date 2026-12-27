"""What a return restores in the Work tab belongs to the browser visit: every fold of the detail, its scroll and focus, and
the search, filters, pages and place of All. Focus goes to the Unit just left, else the section its link named, else the
detail; a return waits for its content and ends once the owner acts. In Chromium under the host's real React, with replies
held and released on purpose: the cases, the state of All, and one seeded walk against a small model of the visits."""

from __future__ import annotations

import json
import random
import unittest
from typing import Any, Optional

from tests.test_desktop_rail_chromium import _probe
from tests.test_work_active import ERRORS_JS
from tests.test_work_detail import FOLLOW_JS, HEAD, ORCHARD, REFRESH_JS, REPO_JS, REPORTS

PANE = "fc2-work-detail"
SIGN = "#fc2-ask-review_rejection-orchard-8200 [data-action=open-confirm]"
DONE_UNIT = "fc2-wunit-pr%3A7114"
FOLDS = {"done": "[data-section=done-units]", "define": "[data-section=define]", "design": "[data-section=design]", "rounds": "[data-section=history]"}
# Every control of the detail that can take focus.
CONTROLS_JS = r"""window.__controls = () => [...document.querySelectorAll('.fc2-work-detail :is(a[href],button,input,select,textarea,summary,[tabindex])')].filter(e => !e.disabled && e.getClientRects().length > 0);"""
# The visit on show: its route, folds, both scrolls, what holds focus and whether that is in view, where the text of
# its last section stands, and what All shows.
SEEN_JS = r"""(() => { const q = s => document.querySelector(s), a = document.activeElement, d = q('.fc2-work-detail'), l = q('.fc2-work-list'), box = a.getBoundingClientRect(), p = d.getBoundingClientRect();
  const fold = s => { const b = q(`.fc2-work-detail ${s} .fc2-disc-btn`); return b === null ? null : b.getAttribute('aria-expanded') === 'true'; };
  return { href: location.hash.split('?')[1] ?? '', focus: a.dataset.section ?? (a.id || a.className), seen: box.top >= p.top - 1 && box.bottom <= p.bottom + 1, edge: Math.min(Math.abs(box.top - p.top), Math.abs(box.bottom - p.bottom)) < 14,
    held: l.contains(a), top: Math.round(d.scrollTop), list: Math.round(l.scrollTop), folds: Object.fromEntries(Object.entries(%s).map(([k, s]) => [k, fold(s)])), q: q('[data-filter=q]')?.value ?? null, status: q('.fc2-work-bar [data-filter=status]')?.value ?? null,
    repo: q('.fc2-work-bar [data-filter=repo]')?.value ?? null, rows: l.querySelectorAll('[data-week] [data-row]').length, total: q('[data-part=total]')?.textContent ?? null, errors: window.__pageErrors.length,
    reads: (e => e === null || e.getClientRects().length === 0 ? null : Math.round(e.getBoundingClientRect().top - p.top))(q('.fc2-work-detail [data-section=define], .fc2-work-detail [data-section=retry-assessment]')) }; })()""" % json.dumps(FOLDS)
PICK_JS = "(s => { s.value = '%s'; s.dispatchEvent(new Event('change', { bubbles: true })); })(document.querySelector('.fc2-work-bar [data-filter=status]'))"
# The reads a return waits for. `__hold` takes some out of the cache and keeps their next replies, `__release` lets them go, or
# fail; `__rest` answers once nothing that is not held is loading and the page has drawn it.
READS = {"status": ("/status", ["status"]), "inbox": ("/v2/inbox", ["inbox", "global"]), "detail": ("/v2/workstreams/signal-orchard", ["workstream", "signal-orchard"]),
         "active": ("/v2/work/active", ["work", "active"]), "all": ("/v2/work/all", ["work", "all"])}
HOLD_JS = r"""(async () => { const READS = %s, held = new Map(), mock = await import('/__harness/mock-data.js'), client = (await import('@hermes/plugin-sdk')).useQueryClient(), frame = () => new Promise(requestAnimationFrame);
  window.__fcRestFault = path => { const name = Object.keys(READS).find(n => held.has(n) && path.split('?')[0] === READS[n][0]);
    return name === undefined ? undefined : new Promise((ok, no) => held.get(name).push(bad => (bad ? no({ status: 503, body: { detail: { code: 'store_unavailable', message: 'The store is down.' } } }) : ok(mock.v2Fixture(path))))); };
  window.__hold = (names, evict) => { for (const n of names) { held.set(n, []); if (evict) client.removeQueries({ queryKey: ['factonio', 'v2', ...READS[n][1]] }); } };
  window.__release = (names, bad) => { for (const n of names) { const waiting = held.get(n) ?? []; held.delete(n); for (const answer of waiting) answer(bad); } };
  window.__until = async (is, most = 5000) => { const end = Date.now() + most; while (!is()) { if (Date.now() > end) throw Error(`never: ${is}`); await new Promise(r => setTimeout(r, 10)); } };
  window.__rest = async () => { const until = Date.now() + 5000, loads = () => [...document.querySelectorAll('[data-state=loading]')].some(e => e.getClientRects().length > 0);
    do for (let i = 0; i < 4; i++) await frame(); while (held.size === 0 && loads() && Date.now() < until); return held.size > 0 || !loads(); };
  return true; })()""" % json.dumps({**READS, "review": ("/v2/workstreams/ledger-migration", ["workstream", "ledger-migration"])})
VIEW_JS = "[...document.querySelectorAll('.fc2-work-bar .fc2-seg-btn')].find(b => b.dataset.value === '%s').click()"


class Page:
    """The owner at one page of the capture harness."""

    def __init__(self, page: Any, base: str, scene: str, width: int, height: int = 700) -> None:
        self.page, self.url, self.wait = page, f"{base}/__harness/dashboard.html?tab=work&scene={scene}&width={width}", 150
        page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
        page.send("Page.enable")
        page.send("Page.addScriptToEvaluateOnNewDocument", {"source": f"{ERRORS_JS}\n{CONTROLS_JS}"})

    def start(self, name: str, route: str) -> None:
        self.page.goto(f"{self.url}&visit={name}#/factonio?{route}")
        self.page.send("Page.resetNavigationHistory")  # a full one (50) drops entries from its middle
        self.page.settle(500)
        self.page.evaluate(HOLD_JS)

    def rest(self) -> Any:
        """What is on show once everything not held has been read and drawn."""
        assert self.page.evaluate("__rest()"), "still loading"
        return self.look()

    def back_late(self, *names: str, evict: str = "") -> Any:
        """To Ledger and back, with the reads `names` out of the cache and their replies held."""
        self.page.evaluate(LEDGER_JS)
        self.page.evaluate("__until(() => document.querySelector('.fc2-work-detail') === null)")
        self.page.evaluate(evict or "0")
        self.hold(*names)
        return self.back()

    def back(self) -> Any:
        """Back, as soon as the browser is there."""
        self.page.evaluate("(async () => { const { key } = navigation.currentEntry; history.back(); await __until(() => navigation.currentEntry.key !== key && document.querySelector('.fc2-work-detail') !== null); })()")
        return self.rest()

    def hold(self, *names: str, evict: bool = True) -> None:
        self.page.evaluate(f"__hold({json.dumps(names)}, {json.dumps(evict)})")

    def release(self, *names: str, fail: bool = False) -> Any:
        self.page.evaluate(f"__release({json.dumps(names)}, {json.dumps(fail)})")
        return self.rest()

    def retry(self, pane: str = "detail") -> Any:
        self.page.evaluate(f"document.querySelector('.fc2-work-{pane} [data-action=retry-read]').focus()")
        self.page.press("Enter", 60)
        return self.rest()

    def on(self, control: str, how: str) -> Any:
        """The owner does `how` on `control`, with the real keys and pointer; what is on show once the page has heard it."""
        event, *key = {"a letter": ("keydown", "x", "KeyX", 88), "an arrow key": ("keydown", "ArrowDown", "ArrowDown", 40), "the wheel": ("wheel",)}.get(how, ("pointerdown",))
        at = self.page.evaluate(f"(e => {{ if ({json.dumps(bool(key))}) e.focus({{ preventScroll: true }}); const b = e.getBoundingClientRect(); return {{ x: b.x + b.width / 2, y: b.y + b.height / 2 }}; }})(document.querySelector({json.dumps(control)}))")
        self.page.evaluate(f"window.__heard = null; addEventListener('{event}', e => {{ window.__heard = e.target.closest({json.dumps(control)}) !== null; }}, {{ once: true, capture: true }}); 0")
        if key:
            for kind in ("keyDown", "keyUp"):
                self.page.send("Input.dispatchKeyEvent", {"type": kind, "key": key[0], "code": key[1], "windowsVirtualKeyCode": key[2], **({"text": "x"} if kind == "keyDown" and key[0] == "x" else {})})
        elif event == "wheel":
            self.page.send("Input.dispatchMouseEvent", {"type": "mouseWheel", **at, "deltaX": 0, "deltaY": 30})
        else:
            for kind in ("mousePressed", "mouseReleased"):
                self.page.send("Input.dispatchMouseEvent", {"type": kind, **at, "button": "right" if how == "a right click" else "left", "clickCount": 1})
        self.page.evaluate("__until(() => window.__heard !== null)")
        assert self.page.evaluate("window.__heard"), f"{how} went elsewhere"
        return self.look()

    def again(self, control: str, how: str = "Enter") -> Any:
        """`control`, a `Retry`, pressed by `how`; what is on show once its read has answered."""
        if how == "a click":
            self.on(control, how)
        else:
            self.page.evaluate(f"document.querySelector({json.dumps(control)}).focus({{ preventScroll: true }})")
            self.page.press(how, 0)
        self.page.evaluate(f"__until(() => document.querySelector({json.dumps(control)}) === null)")
        return self.rest()

    def act(self, how: str) -> Any:
        """The owner scrolls, types, clicks or tabs; what is on show then."""
        if how == "scrolls":
            at = self.page.evaluate("(b => ({ x: b.x + b.width / 2, y: b.y + b.height / 2 }))([...document.querySelectorAll('.fc2-work-detail, .fc2-work-list')].filter(e => e.getClientRects().length > 0).at(-1).getBoundingClientRect())")
            self.page.send("Input.dispatchMouseEvent", {"type": "mouseWheel", **at, "deltaX": 0, "deltaY": 30})
        elif how == "types":
            for kind in ("keyDown", "keyUp"):
                self.page.send("Input.dispatchKeyEvent", {"type": kind, "key": "x", "code": "KeyX", "windowsVirtualKeyCode": 88, **({"text": "x"} if kind == "keyDown" else {})})
        elif how == "clicks":
            self.page.evaluate("document.querySelector('.fc2-work-detail').click()")
        else:
            self.page.press("Tab", 0)
        self.page.settle(120)
        return self.look()

    def look(self) -> Any:
        return self.page.evaluate(SEEN_JS)

    def run(self, js: str) -> None:
        self.page.evaluate(js)
        self.page.settle(self.wait)

    def do(self, js: str) -> Any:
        self.run(js)
        return self.look()

    def press(self, selector: str, center: bool = False) -> Any:
        """Enter on the control; what was on show just before."""
        self.page.evaluate(f"(e => {{ e.focus(); if ({json.dumps(center)}) e.scrollIntoView({{ block: 'center' }}); }})(document.querySelector({json.dumps(selector)}))")
        self.page.settle(60)
        left = self.look()
        self.page.press("Enter", self.wait)
        return left

    def fold(self, name: str) -> Any:
        self.press(f".fc2-work-detail {FOLDS[name]} .fc2-disc-btn")
        return self.look()

    def type(self, text: str) -> Any:
        self.page.evaluate("(e => { e.focus(); e.select(); })(document.querySelector('[data-filter=q]'))")
        if text:
            self.page.send("Input.insertText", {"text": text})
        else:
            self.page.evaluate("document.execCommand('delete')")
        self.page.settle(450)
        return self.look()

    def go(self, *ways: str) -> list[Any]:
        return [self.do(f"history.{way}()") for way in ways]


def unit(key: str) -> str:
    return f'.fc2-wunits [data-unit="{key}"] [data-action=open-unit]'


UP = ".fc2-work-detail [data-action=crumb-ws]"


class TestFoldsInChromium(unittest.TestCase):
    """The `work-detail` scene: each visit of a Workstream or Unit keeps its own folds."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.seen = _probe("real", lambda _mod, page, base: {w: cls._visit(Page(page, base, "work-detail", w)) for w in (1440, 650)})

    @staticmethod
    def _visit(p: Page) -> dict[str, Any]:
        out: dict[str, Any] = {}
        p.start("closed", ORCHARD)
        p.fold("done")
        out["left"] = p.press(unit("pr:7114"), center=True)
        p.press(UP)
        out["crumb"] = p.look()
        out["later"] = p.fold("done")
        out["closed"] = p.go("back", "back")
        p.go("forward", "forward")
        out["head"] = p.press("#fc2-asked-pr\\%3A8200")
        out["other"] = p.go("back", "back", "back", "forward", "forward", "forward")

        p.start("each", ORCHARD)
        p.fold("define")
        p.press(unit("pr:8200"))
        p.fold("rounds")
        p.press(UP)
        p.fold("define")
        p.fold("design")
        p.press(unit("pr:8200"))
        p.fold("rounds")
        out["each"] = [p.look(), *p.go("back", "back", "back", "forward", "forward", "forward")]

        p.start("hand", ORCHARD)
        p.fold("done")
        p.press(unit("pr:7114"), center=True)
        p.go("back")
        out["hand"] = [p.fold("done"), p.do(REFRESH_JS), p.do(REPO_JS % "orchard"), p.do(REFRESH_JS), *p.go("back")]

        p.start("inner", f"{ORCHARD}&unit=pr%3A8200")
        inner = "[...document.querySelectorAll('.fc2-work-detail .fc2-disc-btn')].map(b => `${b.getAttribute('aria-controls')} ${b.getAttribute('aria-expanded')}`)"
        out["inner"] = [p.page.evaluate(inner)]
        for _ in range(12):  # each closed fold of the Unit, those inside another included
            if p.page.evaluate("(b => { b?.click(); return b === null; })(document.querySelector('.fc2-work-detail .fc2-disc-btn[aria-expanded=false]'))"):
                break
            p.page.settle(80)
        out["inner"].append(p.page.evaluate(inner))
        p.do(FOLLOW_JS % f"{ORCHARD}&unit=pr%3A8200&stage=build")
        p.do("for (const b of document.querySelectorAll('.fc2-work-detail .fc2-disc-btn[aria-expanded=true]')) b.click()")
        out["inner"].append(p.page.evaluate(inner))
        p.go("back")
        out["inner"].append(p.page.evaluate(inner))
        return out

    def test_a_visit_left_from_a_completed_unit_shows_its_row_though_done_was_closed_on_a_later_one(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                self.assertGreater(seen["left"]["top"], 0)
                want = {"focus": DONE_UNIT, "seen": True, "top": seen["left"]["top"], "done": True}
                for back in (seen["crumb"], seen["closed"][1], seen["other"][2]):
                    self.assertEqual({k: back.get(k, back["folds"]["done"]) for k in want}, want)
                self.assertFalse(seen["later"]["folds"]["done"])

    def test_the_later_visit_stays_as_it_was_left(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                self.assertEqual(seen["head"]["focus"], HEAD)
                # Back from the Unit its heading opened; then forward from another Unit, whose row this visit does not show.
                for back, focus in ((seen["other"][0], HEAD), (seen["other"][4], PANE)):
                    self.assertEqual((back["folds"]["done"], back["focus"], back["top"]), (False, focus, seen["head"]["top"]))
                self.assertEqual([s["href"].partition("&unit=")[2] for s in seen["other"]], ["", "pr%3A7114", "", "pr%3A7114", "", "pr%3A8200"])

    def test_each_visit_keeps_its_own_folds(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                self.assertEqual([(s["folds"]["define"], s["folds"]["design"], s["folds"]["rounds"]) for s in seen["each"]],
                                 [(None, None, False), (False, True, None), (None, None, True), (True, False, None), (None, None, True), (False, True, None), (None, None, False)])

    def test_a_refresh_or_a_repository_filter_does_not_reopen_a_fold_closed_by_hand(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                self.assertEqual([s["folds"]["done"] for s in seen["hand"]], [False] * 5)
                self.assertEqual({s["top"] for s in seen["hand"]}, {seen["hand"][0]["top"]})

    def test_the_folds_inside_cards_and_reviews_follow_the_visit_too(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                first, opened, closed, back = seen["inner"]
                self.assertGreater(len({f.split()[0] for f in opened if not f.startswith('fc2-all-rounds ')}), 1, opened)
                self.assertNotEqual(first, opened)
                self.assertTrue(all(f.endswith("true") for f in opened), opened)
                self.assertTrue(all(f.endswith("false") for f in closed), closed)
                self.assertEqual(back, opened)


LEDGER_JS = "document.querySelector('[role=tab][data-tab=ledger]').click()"
RETRY_LINK = f"{ORCHARD}&unit=pr%3A8200&stage=retry_limit"
# Focus one control of each kind the detail has, go to Ledger and back, every other time with the detail read anew: what has focus then.
SWEEP_JS = r"""(async () => { const q = s => document.querySelector(s), rows = [], kinds = () => [...new Map(__controls().map(e => [[e.tagName, e.className, e.dataset.action, e.dataset.section].join('|'), e])).entries()], count = kinds().length;
  for (let i = 0; i < count; i++) {
    const [kind, e] = kinds()[i];
    e.focus({ preventScroll: true });
    const had = document.activeElement === e;
    q('[role=tab][data-tab=ledger]').click();
    await __until(() => q('.fc2-work-detail') === null);
    if (i % 2 === 1) { __hold(['detail'], true); __release(['detail'], false); }
    history.back();
    await __until(() => q('.fc2-work-detail') !== null && kinds().length >= count);
    await __rest();
    const a = document.activeElement;
    rows.push([kind, had, a.dataset.section ?? (a.id || a.className)]);
  }
  return rows; })()"""
ACTS = ("scrolls", "types", "clicks", "tabs")
# What on a `Retry` is no press of it.
NO_PRESS = ("a letter", "an arrow key", "the wheel", "a right click")
RETRY = ".fc2-work-detail [data-action=retry-read]"


def retry_of(read: str) -> str:
    """The `Retry` of the list's note on `read`."""
    return f".fc2-work-list [data-read={read}] [data-action=retry-read]"


# From now on every read is served as `change` leaves it.
SERVE_JS = r"""(() => { const base = window.__fcV2Scene; window.__fcV2Scene = Object.assign((route, query) => { const served = structuredClone(base(route, query)); (%s)(route, served); return served; }, base); })()"""
# The worker asks something else under the same item, and the plan's Unit 18 is another one.
REPLACED = r"""(route, served) => { for (const i of route === '/v2/inbox' ? served.items : route.startsWith('/v2/inbox/') ? [served.item] : []) if (i?.intervention?.request_key) { i.title = 'Another question'; i.intervention.request_key = 'k0123012301230123'; }
  for (const n of route === '/v2/workstreams/signal-orchard' ? served.dependency_plan.nodes : []) if (n.number === 18) n.unit_key = 'pr:7116'; }"""
WITHOUT_UNIT = "(route, served) => { if (route === '/v2/workstreams/signal-orchard') served.units = served.units.filter(u => u.key !== 'pr:9300'); }"
WITHOUT_ASKS = "(route, served) => { if (route === '/v2/inbox') served.items = served.items.filter(i => i.unit_key !== 'pr:8200'); }"
COMPLETED = """(route, served) => { if (route === '/v2/workstreams/signal-orchard') Object.assign(served.units.find(u => u.key === 'pr:9200'), { activity: 'merged', state: 'merged', status_line: 'Merged' }); }"""
UP_JS = "document.querySelector('.fc2-work-detail').scrollTop -= 40"


# The scene of one Unit with Specialist reviews, and what `orchard`'s Unit at its Retry limit shows with those too.
REVIEWED = "specialist-rerun&ws=ledger-migration"
REVIEW, REVIEW_LINK = "specialist-reviews", "tab=work&ws=ledger-migration&unit=pr%3A184&section=specialist_reviews"
STAGES = ("build", "mechanical_verification", "ai_verification", "merge_gate")
WITH_REVIEW_JS = r"""(async () => { const mock = await import('/__harness/mock-data.js');
  window.__review = mock.specialistRerunScene('specialist-rerun').answer('/v2/workstreams/ledger-migration').units[0].specialist_review; })()"""
WITH_REVIEW = "(route, served) => { if (route === '/status') served.capabilities.push('specialist_reviewers'); if (route === '/v2/workstreams/signal-orchard') served.units.find(u => u.key === 'pr:8200').specialist_review = window.__review; }"


def place(seen: Any, **change: Any) -> dict[str, Any]:
    """Where a visit is: what has focus, whether that is in view, the detail's scroll and its folds."""
    return {**{k: seen[k] for k in ("focus", "seen", "top", "folds")}, **change}


def still(then: Any, now: Any) -> tuple[Any, Any]:
    """The same focus, and nothing moved under the owner: the same scroll, or, when more came above it, the same text at the same height."""
    moved = min(abs(now[k] - then[k]) if None not in (now[k], then[k]) else 9999 for k in ("top", "reads"))
    return (now["focus"], moved > 1), (then["focus"], False)


class Cases(unittest.TestCase):
    """`seen` holds, by width and test, each case as what it shows and what it should."""

    seen: dict[Any, Any]

    def check(self, name: str, least: int = 1) -> None:
        self.assertTrue(any(name in seen for seen in self.seen.values()))
        for width, seen in self.seen.items():
            cases = seen.get(name)
            if cases is None:
                continue
            self.assertGreaterEqual(len(cases), least)
            for case, (got, want) in cases.items():
                with self.subTest(width=width, case=case):
                    self.assertEqual(got, want)


class TestReturnsInChromium(Cases):
    """The `work-detail` scene: a return waits for its content, leads to the Unit just left, the section named or the detail,
    and ends once the owner acts."""

    @classmethod
    def setUpClass(cls) -> None:
        def run(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
            out = {}
            for width in (1440, 650):
                p = Page(page, base, "work-detail", width)
                out[width] = {**cls._sections(p), **cls._owner(p), **cls._retry(p), **cls._units(p), **cls._changed(p), **cls._scopes(p), **(cls._default(p) if width > 1000 else cls._narrow(p)), **cls._links(p, Page(page, base, REVIEWED, width))}
            return out

        cls.seen = _probe("real", run)

    @staticmethod
    def _sections(p: Page) -> dict[str, Any]:
        late, failed, other = {}, {}, {}
        p.start("sections", f"{ORCHARD}&stage=define")
        left = p.do(UP_JS)
        assert left["focus"] == "define" and left["top"] > 0
        late["read before"] = (place(p.back_late()), place(left))
        for names in (["detail"], ["status"], ["inbox"], ["detail", "status"], ["inbox", "detail", "status", "active"]):
            p.back_late(*names)
            for name in names:
                back = p.release(name)
            late[" then ".join(names)] = (place(back), place(left))
        for name in ("detail", "status", "inbox"):
            p.back_late(name)
            p.release(name, fail=True)
            failed[f"{name}, Retry"] = (place(p.retry()), place(left))
            p.back_late(name)
            p.release(name, fail=True)
            p.run(REFRESH_JS)
            failed[f"{name}, by itself"] = (place(p.rest()), place(left))
        left = p.look()
        p.back_late("detail")  # Tab leads to the way back or on to `Retry`, which goes on with the return
        p.act("tabs")
        p.release("detail", fail=True)
        failed["detail, Retry by keyboard"] = (place(p.retry()), place(left))
        for named, want in ((ORCHARD, PANE), (f"{ORCHARD}&stage=design", "design"), (RETRY_LINK, "retry-assessment")):
            p.do(FOLLOW_JS % named)
            p.do(UP_JS)
            for held in ((), ("detail",)):
                p.page.evaluate("document.querySelector('.fc2-work-detail :is(.fc2-disc-btn, a, button)').focus({ preventScroll: true })")
                at = p.look()
                back = p.back_late(*held)
                back = p.release(*held)
                other[f"{want}, {'late' if held else 'read before'}"] = ((back["focus"], back["top"]), (want, at["top"]))
        sweep = {}
        for name, route, want in (("Workstream", ORCHARD, PANE), ("open Unit", RETRY_LINK, "retry-assessment"), ("completed Unit", f"{ORCHARD}&unit=pr%3A7114", PANE)):
            p.do(FOLLOW_JS % route)
            for kind, had, focus in p.page.evaluate(SWEEP_JS):
                sweep[f"{name}: {kind}"] = ((had, focus), (True, want))
        return {"late": late, "failed": failed, "other": other, "sweep": sweep}

    @staticmethod
    def _owner(p: Page) -> dict[str, Any]:
        owner: dict[str, Any] = {}
        p.start("owner", f"{ORCHARD}&stage=define")
        p.do(UP_JS)
        for how in ACTS:
            for name in ("detail", "inbox"):
                p.back_late(name)
                then = p.act(how)
                owner[f"{how}, {name}"] = still(then, p.release(name))
                p.do(FOLLOW_JS % f"{ORCHARD}&stage=define")
                p.do(UP_JS)
        for name, link in (("Retry assessment", RETRY_LINK), ("Define", f"{ORCHARD}&stage=define")):  # not even a new link
            p.do(FOLLOW_JS % REPORTS)
            p.hold("detail")
            p.run(FOLLOW_JS % link)
            then = p.act("tabs")
            owner[f"tabs, a link to {name}"] = still(then, p.release("detail"))
        return {"owner": owner}

    @staticmethod
    def _retry(p: Page) -> dict[str, Any]:
        """The detail's read fails; what the owner does on its `Retry` before pressing it, and how it is pressed."""
        out: dict[str, Any] = {}
        p.start("retry", ORCHARD)

        def fails() -> None:
            p.run("document.querySelector('.fc2-work-detail').scrollTop = 500")
            assert p.rest()["top"] == 500
            p.back_late("detail")
            assert p.release("detail", fail=True)["top"] == 0

        def tab(back: bool) -> bool:
            for kind in ("rawKeyDown", "keyUp"):
                p.page.send("Input.dispatchKeyEvent", {"type": kind, "key": "Tab", "code": "Tab", "windowsVirtualKeyCode": 9, "modifiers": 8 if back else 0})
            return bool(p.page.evaluate(f"document.activeElement === document.querySelector({json.dumps(RETRY)})"))

        for how in ("Enter", "Space", "a click"):
            fails()
            back = p.again(RETRY, how)
            out[f"pressed by {how}"] = ((back["focus"], back["top"]), (PANE, 500))
        fails()
        p.page.evaluate(f"document.querySelector({json.dumps(RETRY)}).focus({{ preventScroll: true }})")
        assert (tab(back=False), tab(back=True)) == (False, True)  # the other way round scrolls the list, which ends the wait
        back = p.again(RETRY)
        out["Tab away and back"] = ((back["focus"], back["top"]), (PANE, 500))
        for how in NO_PRESS:
            fails()
            p.on(RETRY, how)
            back = p.again(RETRY)
            out[how] = ((back["focus"], back["top"]), ("", 0))
        fails()
        p.on(".fc2-work-detail", "a letter")
        back = p.again(RETRY)
        out["a letter elsewhere"] = ((back["focus"], back["top"]), ("", 0))
        return {"retry": out}

    @staticmethod
    def _units(p: Page) -> dict[str, Any]:
        out: dict[str, Any] = {}
        p.start("done", ORCHARD)
        p.fold("done")
        left = p.press(unit("pr:7114"), center=True)
        p.hold("inbox")
        p.go("back")
        out["the row of a completed Unit"] = (place(p.release("inbox")), place(left))
        p.go("forward")
        out["the row again"] = (place(p.go("back")[0]), place(left))
        p.run("document.querySelector('.fc2-work-detail').scrollTop = 37")
        left = p.press("#fc2-asked-pr\\%3A8200")
        assert left["top"] == 37
        for way in ("back", "crumb"):
            p.hold("inbox")
            if way == "crumb":
                p.press(UP)
            else:
                p.go("back")
            out[f"the heading, {way}"] = (place(p.release("inbox")), place(left))
            p.go("forward") if way == "back" else None

        p.start("quick", f"{REPORTS}&stage=define")
        first = p.look()
        p.do(FOLLOW_JS % f"{ORCHARD}&stage=define")
        middle = p.do(UP_JS)
        p.back_late("detail")
        out["two Backs, the first"] = (place(p.go("back")[0]), place(first))
        out["and once the other has loaded"] = (place(p.release("detail")), place(first))
        out["then Forward"] = (place(p.go("forward")[0]), place(middle))
        return {"units": out}

    @staticmethod
    def _changed(p: Page) -> dict[str, Any]:
        out: dict[str, Any] = {}

        def away(selector: str, change: str) -> tuple[Any, Any]:
            p.page.evaluate(f"document.querySelector({json.dumps(selector)}).focus({{ preventScroll: true }})")
            p.back_late(evict=SERVE_JS % change)
            p.run(REFRESH_JS)
            return p.rest()["focus"], PANE

        p.start("changed", ORCHARD)
        out["a question replaced"] = away("[data-action=draft-response]", REPLACED)
        out["a plan link to another Unit"] = away('.fc2-work-detail [data-action=focus-dep][data-dep="18"]', "() => {}")
        p.press(unit("pr:9300"))
        p.run(SERVE_JS % WITHOUT_UNIT)
        p.page.evaluate("window.__fcMock.__version++")  # shown from the cache first, then read again without the row
        p.go("back")
        out["the row is gone"] = (p.rest()["focus"], PANE)
        p.press("#fc2-asked-pr\\%3A8200")
        p.run(SERVE_JS % WITHOUT_ASKS)
        p.run(REFRESH_JS)
        back = p.go("back")[0]
        out["the heading is gone"] = ((back["focus"], back["seen"]), ("fc2-wunit-pr%3A8200", True))
        p.fold("done")
        p.fold("done")
        p.press(unit("pr:9200"), center=True)
        p.run(SERVE_JS % COMPLETED)
        p.run(REFRESH_JS)
        p.press(UP)
        back = p.look()
        out["completed while it was open"] = ((back["focus"], back["seen"], back["folds"]["done"]), ("fc2-wunit-pr%3A9200", True, True))
        return {"changed": out}

    @staticmethod
    def _scopes(p: Page) -> dict[str, Any]:
        """Another profile comes in front and goes again, over the same visits."""
        out: dict[str, Any] = {}
        keys = ("focus", "top", "folds")
        fresh = dict.fromkeys(("done", "define", "design"), False) | {"rounds": None}

        def switch(to: str, focus: str) -> Any:
            p.page.evaluate(f"document.querySelector({json.dumps(focus)}).focus({{ preventScroll: true }})")
            p.do(f"window.__fcSetProfile('{to}')")
            return {k: v for k, v in p.rest().items() if k in keys}

        p.start("scopes", ORCHARD)
        p.fold("done")
        mine = {k: v for k, v in p.do("document.querySelector('.fc2-work-detail').scrollTop = 200").items() if k in keys}
        tab, button = "[role=tab][data-tab=ledger]", ".fc2-work-detail .fc2-disc-btn"
        chat = p.do(f"document.querySelector('{tab}').focus()")["focus"]
        out["another, from elsewhere"] = (switch("work", tab), {"focus": chat, "top": 0, "folds": fresh})
        out["back, from elsewhere"] = (switch("default", tab), {**mine, "focus": chat})
        out["another, from the detail"] = (switch("third", button), {"focus": PANE, "top": 0, "folds": fresh})
        out["back, from the detail"] = (switch("default", button), {**mine, "focus": PANE})
        p.do(FOLLOW_JS % f"{ORCHARD}&stage=define")
        out["a section never shown there"] = (switch("work", tab)["focus"], chat)
        p.do(FOLLOW_JS % f"{ORCHARD}&stage=design")
        out["the next link"] = (p.look()["focus"], "design")
        p.go("back")
        out["and Back"] = (p.look()["focus"], "define")
        return {"scopes": out}

    @staticmethod
    def _links(p: Page, reviewed: Page) -> dict[str, Any]:
        """Links that name a stage and a section: focus goes to the section, and the stage is the one selected."""
        both: dict[str, Any] = {}
        other: dict[str, Any] = {}

        def look(p: Page) -> Any:
            return {**p.look(), "stage": p.page.evaluate("document.querySelector('.fc2-step[aria-selected=true]')?.dataset.stage ?? null")}

        def led(p: Page, js: str, focus: str) -> Any:
            """What is on show once `js` has led to `focus`, or has not in two seconds."""
            p.page.evaluate(js)
            p.page.evaluate(f"__until(() => (a => a?.dataset.section ?? a?.className)(document.activeElement) === {json.dumps(focus)}, 2000).catch(() => null)")
            p.rest()
            return look(p)

        def at(seen: Any) -> tuple[Any, ...]:
            return seen["focus"], seen["stage"], seen["top"]

        r = reviewed
        r.start("links", f"{REVIEW_LINK}&stage=build")
        seen = led(r, "0", REVIEW)
        both["opened directly"] = (at(seen)[:2], (REVIEW, "build"))
        featured = led(r, FOLLOW_JS % REVIEW_LINK, REVIEW)
        both["the section alone"] = ((featured["focus"], featured["stage"] in STAGES), (REVIEW, True))
        before = None
        for stage in STAGES:
            r.page.evaluate("document.querySelector('.fc2-work-detail [data-action=crumb-ws]').focus({ preventScroll: true })")
            seen = led(r, FOLLOW_JS % f"{REVIEW_LINK}&stage={stage}", REVIEW)
            both[f"{stage}, followed on the open page"] = (at(seen)[:2], (REVIEW, stage))
            r.do(f"document.querySelector('.fc2-work-detail').scrollTop = {200 + 20 * STAGES.index(stage)}")
            left = look(r)
            assert left["top"] >= 200
            if before is not None:
                both[f"{stage}, Back from it"] = (at(led(r, "history.back()", REVIEW)), at(before))
                both[f"{stage}, Forward to it"] = (at(led(r, "history.forward()", REVIEW)), (REVIEW, stage, left["top"]))
            for held in ((), ("review",)):
                r.back_late(*held)
                r.release(*held)
                both[f"{stage}, Back from Ledger, {'late' if held else 'read before'}"] = (at(look(r)), (REVIEW, stage, left["top"]))
            r.page.evaluate(LEDGER_JS)
            r.page.evaluate("__until(() => document.querySelector('.fc2-work-detail') === null)")
            r.hold("review")
            r.page.evaluate(FOLLOW_JS % f"{REVIEW_LINK}&stage={stage}")
            r.page.evaluate("__until(() => document.querySelector('.fc2-work-detail [data-state=loading]') !== null)")
            before = led(r, "__release(['review'], false)", REVIEW)
            both[f"{stage}, opened, late"] = (at(before)[:2], (REVIEW, stage))

        p.start("fallback", f"{ORCHARD}&unit=pr%3A9200")
        p.page.evaluate(WITH_REVIEW_JS)
        for route, focus in ((f"{ORCHARD}&stage=define", "define"), (f"{ORCHARD}&stage=design", "design"), (RETRY_LINK, "retry-assessment"),
                             *[(f"{ORCHARD}&unit=pr%3A9200&stage={stage}", "fc2-link") for stage in STAGES]):
            ends = []
            for section in ("", "", "&section=specialist_reviews"):  # these have none; the first visit alone still opens its fold
                p.do(FOLLOW_JS % f"{ORCHARD}&unit=pr%3A9200")
                p.page.evaluate("document.querySelector('.fc2-work-detail [data-action=crumb-ws]').focus({ preventScroll: true })")
                ends.append(at(led(p, FOLLOW_JS % f"{route}{section}", focus)))
            other[route] = (ends[2], ends[1])
            other[f"{route}, its focus"] = (focus in ends[1][0], True)
        p.run(SERVE_JS % WITH_REVIEW)
        p.run(REFRESH_JS)
        p.rest()
        other["Retry assessment and the section"] = (led(p, FOLLOW_JS % f"{RETRY_LINK}&section=specialist_reviews", REVIEW)["focus"], REVIEW)
        other["and Back to it"] = (p.back_late("detail") and p.release("detail")["focus"], REVIEW)
        return {"both": both, "fallback": other}

    @staticmethod
    def _default(p: Page) -> dict[str, Any]:
        out: dict[str, Any] = {}
        p.start("default", "tab=work")
        untouched = p.back_late()
        out["it takes no focus by itself"] = (untouched["focus"], "")
        p.fold("done")
        left = p.press(unit("pr:7114"), center=True)
        p.hold("active")
        p.go("back")
        out["the Unit just left, Active late"] = (place(p.release("active")), place(left))
        p.go("forward")
        p.hold("active")
        p.go("back")
        then = p.act("tabs")
        back = p.release("active")
        out["the owner tabs meanwhile"] = (back["focus"], then["focus"])
        p.start("used", "tab=work")
        p.page.evaluate("document.querySelector('.fc2-work-detail .fc2-disc-btn').focus()")
        left = p.rest()
        for held in ((), ("active",), ("detail",)):
            p.back_late(*held)
            back = p.release(*held)
            out[f"left from a control in it, {held or 'read before'}"] = ((back["focus"], back["top"]), (PANE, left["top"]))
        for selector in ('[data-row="align-evening-reports"]', "[data-filter=repo]"):
            p.page.evaluate(f"document.querySelector('.fc2-work-detail .fc2-disc-btn').focus(); document.querySelector({json.dumps(selector)}).focus()")
            out[f"used, then {selector}"] = (p.back_late()["focus"], "")
        for selector in ('[data-row="align-evening-reports"]', "[data-filter=repo]"):  # last in the list, then away
            p.do(FOLLOW_JS % ORCHARD)
            p.page.evaluate(f"document.querySelector({json.dumps(SIGN)}).focus(); document.querySelector({json.dumps(selector)}).focus()")
            out[f"focus was last on {selector}"] = (p.back_late()["focus"], PANE)
        p.page.evaluate("document.querySelector('[data-action=next-ask]').focus()")
        p.press('[data-row="align-evening-reports"]')
        back = p.go("back")[0]
        out["the list keeps it beside the detail"] = ((back["held"], back["focus"]), (True, "fc2-wrow-align-evening-reports"))
        for read, focus in (("status", "fc2-wunit-pr%3A8200"), ("index", "")):  # the detail waits for the first alone
            p.do(FOLLOW_JS % f"{ORCHARD}&unit=pr%3A8200")
            names = ("detail", "active" if read == "index" else read)
            p.hold(*names, evict=False)
            p.run(REFRESH_JS)
            p.release(*names, fail=True)
            p.press(UP)
            assert p.look()["focus"] == "fc2-wunit-pr%3A8200"
            p.again(retry_of(read))
            out[f"Retry of the list's {read}, then of the detail"] = (p.again(RETRY)["focus"], focus)
        return {"default": out}

    @staticmethod
    def _narrow(p: Page) -> dict[str, Any]:
        out: dict[str, Any] = {}
        row = '[data-row="align-evening-reports"]'
        p.start("narrow", "tab=work")
        for way in ("Back to Work", "browser Back"):
            for how in ("late", "failed, Retry"):
                left = p.press(row, center=True)
                p.hold("active")
                if way == "Back to Work":
                    p.press("[data-action=back-to-work]")
                else:
                    p.go("back")
                back = p.release("active", fail=how != "late")
                back = back if how == "late" else p.retry("list")
                out[f"{way}, {how}"] = ((back["focus"], back["list"]), (left["focus"], left["list"]))
                assert left["list"] > 0
        for how in (*NO_PRESS, "Retry of the decisions", "nothing, the decisions unread"):  # which the list does not wait for
            left = p.press(row, center=True)
            assert left["list"] > 0
            names = ("active",) if how in NO_PRESS else ("active", "inbox")
            p.hold(*names)
            p.press("[data-action=back-to-work]")
            p.release(*names, fail=True)
            if how in NO_PRESS:
                p.on(retry_of("index"), how)
            elif how == "Retry of the decisions":
                p.again(retry_of("inbox"))
            back = p.again(retry_of("index"))
            out[f"Back to Work, {how}"] = ((back["focus"], back["list"]), (left["focus"], left["list"]) if how.startswith("nothing") else ("", 0))
        return {"narrow": out}

    def test_a_return_to_a_named_section_waits_for_every_read(self) -> None:
        self.check("late", 6)

    def test_a_return_outlives_a_read_that_fails_first(self) -> None:
        self.check("failed", 7)

    def test_nothing_moves_once_the_owner_acts(self) -> None:
        self.check("owner", 10)

    def test_only_pressing_retry_goes_on_with_a_return(self) -> None:
        self.check("retry", 9)

    def test_whatever_had_focus_the_section_named_else_the_detail_has_it_at_the_same_scroll(self) -> None:
        self.check("other", 6)

    def test_no_control_of_any_kind_the_pages_have_gets_focus_again(self) -> None:
        self.check("sweep", 25)

    def test_the_unit_just_left_and_each_visits_own_place(self) -> None:
        self.check("units", 7)

    def test_what_changed_while_away_never_has_focus_and_a_unit_completed_meanwhile_is_shown(self) -> None:
        self.check("changed", 5)

    def test_the_workstream_shown_by_default_and_a_list_that_has_focus(self) -> None:
        self.check("default", 8)

    def test_another_connection_or_profile_has_its_own_visits_and_takes_no_focus_from_elsewhere(self) -> None:
        self.check("scopes", 7)

    def test_a_link_with_a_stage_and_a_section_leads_to_the_section_and_selects_the_stage(self) -> None:
        self.check("both", 24)

    def test_a_section_that_is_not_here_leaves_the_link_to_its_stage(self) -> None:
        self.check("fallback", 16)

    def test_back_to_work_waits_for_the_list(self) -> None:
        self.check("narrow", 10)


class TestAllPlaceInChromium(Cases):
    """The `work-all` scene: the search, filters, pages, scroll and focus of All belong to the visit."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.seen = _probe("real", lambda _mod, page, base: {w: cls._visit(Page(page, base, "work-all", w), w) for w in (1440, 650)})

    @classmethod
    def _visit(cls, p: Page, width: int) -> dict[str, Any]:
        out: dict[str, Any] = {}
        p.start("all", "tab=work")
        p.do(VIEW_JS % "all")
        p.type("  Chart ")
        p.type("")
        p.press("[data-action=load-more]")
        out["left"] = p.press('[data-row="map-storm-tracks"]', center=True)
        narrow = p.page.evaluate("document.querySelector('.fc2-work-list').getClientRects().length === 0")
        if narrow:
            p.press("[data-action=back-to-work]")
        else:
            p.do("document.querySelector('.fc2-work-list').scrollTop = 0")
        out["again"] = p.look()
        p.type("lake")
        out["search"] = p.do(PICK_JS % "done")
        if narrow:
            p.press('[data-row="chart-lake-ice"]')
        out["back"] = p.go(*["back"] * (4 if narrow else 3))
        out["forward"] = p.go(*["forward"] * (4 if narrow else 3))
        p.start("tabs", "tab=work&status=all")
        p.type("copper")
        p.page.evaluate("location.hash = '#/factonio?tab=ledger'")
        p.page.settle(300)
        out["tabs"] = p.go("back")
        out["late"] = cls._late(p, narrow)
        out["more"] = cls._more(p, width)
        return out

    @staticmethod
    def _late(p: Page, narrow: bool) -> dict[str, Any]:
        """Page two, and a row picked there; its data is read anew."""
        out: dict[str, Any] = {}
        keys = ("rows", "list", "focus") if narrow else ("rows", "list")
        p.start("late", "tab=work&status=all")
        p.press("[data-action=load-more]")
        left = p.press('[data-row="map-storm-tracks"]', center=True)
        assert left["list"] > 0 and left["rows"] == 100
        for names in (("all", "status"), ("status", "all")):
            for fail in (False, True):
                p.back_late(*names)
                if narrow:
                    p.press("[data-action=back-to-work]")
                p.release(names[0])
                back = p.release(names[1], fail=fail)
                if fail:  # `Retry`, or the next read
                    p.run(REFRESH_JS)
                    back = p.rest()
                out[f"{names[1]} last{', failed first' if fail else ''}"] = ({k: back[k] for k in keys}, {k: left[k] for k in keys})
                if narrow:
                    p.go("back")
        return out

    @staticmethod
    def _more(p: Page, width: int) -> dict[str, Any]:
        """`Load more`, and what the owner does before the rows are read."""
        out: dict[str, Any] = {}
        for how in ("nothing", "scrolls", "tabs", "Back"):
            p.start(f"more-{how}".lower(), "tab=work&status=all")
            if how == "Back":
                p.press("[data-action=load-more]")
                p.do(PICK_JS % "waiting")
                p.go("back")
                first = p.do("document.querySelector('.fc2-work-list').scrollTop = 500")
                p.go("forward")
            p.hold("all", evict=False)
            p.press("[data-action=load-more]")
            then = p.go("back")[0] if how == "Back" else p.look() if how == "nothing" else p.act(how)
            back = p.release("all")
            if how == "nothing":
                out[how] = ((back["rows"], back["focus"].startswith("fc2-wrow-"), back["list"] >= then["list"]), (100, True, True))
            else:
                out[how] = ((back["rows"], back["list"], back["focus"]), (100, then["list"], then["focus"]))
            if how == "Back":
                out["Back, its place"] = (then["list"], first["list"])
        p.page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": 3000, "deviceScaleFactor": 1, "mobile": False})
        p.start("more-retry", "tab=work&status=all")  # `Retry`, above the rows, and `Load more`, below them, both in view
        for how, q in zip(("nothing", *NO_PRESS, "Retry of the counts"), "aeiort", strict=True):
            first = p.type(q)  # another search starts at its first page
            assert first["rows"] == 50 and int(first["total"].split()[0]) >= 100
            if how == "Retry of the counts":
                p.hold("active", evict=False)
                p.run(REFRESH_JS)
                p.release("active", fail=True)
            p.hold("all", evict=False)
            p.press("[data-action=load-more]")
            p.release("all", fail=True)
            if how in NO_PRESS:
                p.on(retry_of("history"), how)
            elif how != "nothing":
                p.again(retry_of("index"))
            back = p.again(retry_of("history"))
            out[f"{how}, then Retry"] = ((back["rows"], back["focus"].startswith("fc2-wrow-"), back["focus"]), (100, how == "nothing", back["focus"] if how == "nothing" else ""))
        return out

    def test_page_two_comes_back_with_its_rows_and_place_whatever_is_read_last(self) -> None:
        self.check("late", 4)

    def test_more_rows_take_focus_only_while_the_owner_waits_for_them(self) -> None:
        self.check("more", 11)

    def test_a_workstream_and_back_returns_to_the_same_rows_place_and_row(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                left, again = seen["left"], seen["again"]
                self.assertEqual((left["rows"], left["focus"]), (100, "fc2-wrow-map-storm-tracks"))
                self.assertGreater(left["list"], 0)
                self.assertEqual((again["rows"], again["q"]), (100, ""))
                if width < 1000:
                    self.assertEqual((again["list"], again["focus"]), (left["list"], left["focus"]))
                first = next(s for s in seen["back"] if s["href"] == "tab=work&status=all" and s["rows"] == 100 and s is not seen["back"][0])
                self.assertEqual((first["list"], first["q"], first["rows"]), (left["list"], "", 100))

    def test_a_search_and_its_filters_come_back_with_their_visit(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                search, last = seen["search"], seen["forward"][-1 if width > 1000 else -2]
                self.assertEqual((search["q"], search["status"]), ("lake", "done"))
                self.assertGreater(search["rows"], 0)
                self.assertEqual({k: last[k] for k in ("q", "status", "rows", "total")}, {k: search[k] for k in ("q", "status", "rows", "total")})
                self.assertEqual((seen["tabs"][0]["q"], seen["tabs"][0]["total"]), ("copper", "1 Workstream"))


class Model:
    """The visits as the owner would expect them: a list, where in it the page is, and what each one keeps."""

    PAGE = 50

    def __init__(self) -> None:
        self.visits: list[dict[str, Any]] = [{"unit": None, "stage": None, "view": "active", "repo": "", "status": "", "shelf": "", "q": "", "pages": ("", 1), "folds": {}, "opener": None, "ahead": None, "top": 0}]
        self.at = 0

    @property
    def now(self) -> dict[str, Any]:
        return self.visits[self.at]

    def key(self, name: str, visit: Optional[dict[str, Any]] = None) -> str:
        return f"{(visit or self.now)['unit']} {name}"

    def shows(self, name: str) -> Optional[bool]:
        if (name == "rounds") is (self.now["unit"] is None):
            return None
        return bool(self.now["folds"].get(self.key(name), False))

    def toggle(self, name: str) -> None:
        self.now["folds"][self.key(name)] = not self.shows(name)

    def link(self, **change: Any) -> None:
        was, to = self.now, {**self.now, **change}
        to["folds"] = dict(was["folds"])
        left = was["unit"] if to["unit"] is None else None
        if to["unit"] is not None and was["unit"] is None:
            to["opener"] = was
        ahead = to["unit"] if was["unit"] is None else None
        to["ahead"] = None
        if left is not None and was["opener"] is not None:  # the Workstream is as it was when the Unit was opened
            own = {k: v for k, v in was["opener"]["folds"].items() if k.startswith("None ")}
            to["folds"] = {**{k: v for k, v in to["folds"].items() if not k.startswith("None ")}, **own}
        if to["stage"] is not None and to["unit"] is None and "stage" in change:
            to["folds"][f"None {to['stage']}"] = True
        elif left is not None and left.startswith("pr:71"):
            to["folds"]["None done"] = True
        same = all(to[k] == was[k] for k in ("unit", "stage", "view", "repo", "status"))
        if same:  # the browser replaces the entry in place
            was.update({**to, "ahead": was["ahead"]})
            return
        was["ahead"] = ahead
        self.visits[self.at + 1:] = [to]
        self.at += 1

    def move(self, by: int, acted: bool = False) -> None:
        """Back or Forward; `acted`: the owner did something before the page could show it."""
        left = self.now["unit"]
        self.at += by
        if self.now["unit"] is None and left is not None and left.startswith("pr:71"):
            if self.now["ahead"] == left and not acted:
                self.now["folds"]["None done"] = True
            self.now["folds"].setdefault("None done", True)


class TestWalkInChromium(unittest.TestCase):
    """A seeded walk over the `work-detail` scene: after every step the page is what the model of its visits says. A step `late`
    goes back from Ledger, or from there to the visit before, with some reads held: then they answer, or fail first, or the
    owner acts before they do."""

    SEED = 601844

    @classmethod
    def setUpClass(cls) -> None:
        cls.found = _probe("real", lambda _mod, page, base: {w: cls._walk(Page(page, base, "work-detail", w), w, steps) for w, steps in ((1440, 70), (650, 70))})

    @classmethod
    def _choices(cls, m: Model, wide: bool, rows: int, total: int) -> list[tuple[str, str]]:
        now = m.now
        out = [("fold", n) for n in FOLDS if m.shows(n) is not None] * 2
        out += [("move", way) for way, ok in (("back", m.at > 0), ("forward", m.at + 1 < len(m.visits))) if ok] * 4
        out += [("repo", "" if now["repo"] else "orchard"), ("view", "all" if now["view"] == "active" else "active"), ("section", "design"), ("section", "define"), ("scroll", ""), *[("focus", "")] * 3]
        out += [("late", way) for way in ("answers", "fails", *ACTS)]
        if now["unit"] is not None:
            return [*out, *[("crumb", "")] * 5]
        out += [("open", "pr:8200"), ("open", "pr:9300"), ("head", "pr:8200")]
        out += [("open", k) for k in ("pr:7100", "pr:7114")] * 3 if m.shows("done") else []
        if now["view"] == "all" and wide:
            out += [("search", q) for q in ("", "chart", "#3", "nothing at all") if q != now["q"]] + [("status", s) for s in ("", "done", "waiting") if s != now["status"]]
            out += [("more", "")] * 3 if rows < total else []
        return out

    @staticmethod
    def _detail(p: Page, m: Model, act: str, arg: str) -> None:
        """One step in the detail, on the page and in the model."""
        now = m.now
        if act == "fold":
            p.fold(arg)
            m.toggle(arg)
        elif act == "section":
            status = f"&status={now['status'] or 'all'}" if now["view"] == "all" else ""
            p.do(FOLLOW_JS % f"tab=work{status}&ws=signal-orchard&stage={arg}{'&repo=' + now['repo'] if now['repo'] else ''}")
            m.link(unit=None, stage=arg)
        elif act == "scroll":
            p.do("(d => { d.scrollTop = Math.round((d.scrollHeight - d.clientHeight) / 3); })(document.querySelector('.fc2-work-detail'))")
        elif act == "focus":  # any control, by its place among them
            p.do(f"(all => all[{arg} % all.length].focus({{ preventScroll: true }}))(__controls())")
        elif act == "crumb":
            left = p.press(UP)
            now["top"] = left["top"]
            m.link(unit=None, stage=None)
        else:
            left = p.press(unit(arg) if act == "open" else "#fc2-asked-pr\\%3A8200")
            now["top"] = left["top"]
            m.link(unit=arg, stage=None)

    @staticmethod
    def _list(p: Page, m: Model, act: str, arg: str) -> None:
        """One step in the list or the browser's history."""
        now = m.now
        if act == "move":
            p.do(f"history.{arg}()")
            m.move(-1 if arg == "back" else 1)
        elif act == "repo":
            p.do(REPO_JS % arg)
            m.link(repo=arg)
        elif act == "view":
            p.do(VIEW_JS % arg)
            m.link(view=arg, status=now["shelf"] if arg == "all" else "", shelf=now["status"] if arg == "active" else now["shelf"])
        elif act == "search":
            p.type(arg)
            now["q"] = arg
        elif act == "status":
            p.do(PICK_JS % arg)
            m.link(status=arg)
        else:
            p.press("[data-action=load-more]")
            now["pages"] = (now["pages"][0], now["pages"][1] + 1)

    @staticmethod
    def _late(p: Page, m: Model, how: str, rng: random.Random) -> list[Any]:
        """Back from Ledger with some reads held, half of the time on to the visit before; what moved though the owner acted."""
        del m.visits[m.at + 1:]  # Ledger is a new visit
        names = rng.sample(sorted(READS), rng.randint(1, len(READS)))
        p.back_late(*names)
        if m.at > 0 and rng.random() < 0.5:
            p.back()
            m.move(-1, acted=how in ACTS)
        then = p.act(how) if how in ACTS else None
        for i, name in enumerate(names):
            p.release(name, fail=how == "fails" and i == 0)
        p.run(REFRESH_JS if how == "fails" else "0")
        now = p.rest()
        if then is None:
            return []
        got, want = still(then, now)
        m.now["top"] = now["top"]
        return [] if got == want else [("moved", got, want)]

    @staticmethod
    def _focus(m: Model, seen: Any, left: Optional[str], back: bool) -> list[Any]:
        """Focus is on the Unit just left, else the section the link named, else the detail; or stays in a list beside it."""
        now = m.now
        if seen["held"]:
            return []
        if left is not None and now["unit"] is None and (m.shows("done") or not left.startswith("pr:71")):
            good = seen["seen"] and seen["focus"].startswith(("fc2-wunit-", "fc2-asked-")) and seen["focus"].endswith(left[3:])
            return [] if good else [("focus", seen["focus"], left)]
        want = now["stage"] or PANE
        return [] if not back or seen["focus"] == want else [("focus", seen["focus"], want)]

    @classmethod
    def _walk(cls, p: Page, width: int, steps: int) -> dict[str, Any]:
        rng, m, trail, totals = random.Random(cls.SEED + width), Model(), [], {}
        p.start("walk", ORCHARD)
        done, wrong = set(), []
        seen = p.look()
        for _ in range(steps):
            total = int((seen["total"] or "0").split()[0])
            act, arg = rng.choice(cls._choices(m, width > 1000, seen["rows"], total))
            m.now["top"] = seen["top"]
            arg = str(rng.randrange(1000)) if act == "focus" else arg
            left = m.now["unit"]
            if act == "late":
                at = m.at
                wrong += [([*trail[-11:], f"late {arg}"], *w) for w in cls._late(p, m, arg, rng)]
                left = left if m.at != at else None
            else:
                (cls._list if act in ("move", "repo", "view", "search", "status", "more") else cls._detail)(p, m, act, arg)
            trail.append(f"{act} {arg}".strip())
            done.add(act)
            seen, now = p.look(), m.now
            want = {"unit": now["unit"], "repo": now["repo"], "folds": {n: m.shows(n) for n in FOLDS}, "errors": 0}
            got = {"unit": "pr:" + seen["href"].partition("&unit=pr%3A")[2].partition("&")[0] if "&unit=" in seen["href"] else None, "repo": seen["repo"], "folds": seen["folds"], "errors": seen["errors"]}
            if now["view"] == "all":
                filters = f"{now['repo']} {now['status']} {now['q']}"
                if now["pages"][0] != filters:  # other filters start at their first page
                    now["pages"] = (filters, 1)
                found = int(seen["total"].split()[0])
                want |= {"q": now["q"], "status": now["status"], "total": totals.setdefault((now["q"], now["status"], now["repo"]), found), "rows": min(found, Model.PAGE * now["pages"][1])}
                got |= {"q": seen["q"], "status": seen["status"], "total": found, "rows": seen["rows"]}
            back = act == "move" or (act == "late" and arg not in ACTS)
            if back and not (seen["top"] == now["top"] or (left is not None and now["unit"] is None and (seen["edge"] or seen["held"]))):
                wrong.append((trail[-12:], "scroll", seen["top"], now["top"]))
            wrong += [(trail[-12:], *w) for w in cls._focus(m, seen, left if back or act == "crumb" else None, back)]
            if got != want:
                wrong.append((trail[-12:], {k: (got[k], want[k]) for k in want if got[k] != want[k]}))
            if wrong:
                break
        return {"wrong": wrong, "done": done, "steps": len(trail)}

    def test_every_step_shows_the_visit_as_it_was_left(self) -> None:
        for width, found in self.found.items():
            with self.subTest(width=width):
                self.assertEqual(found["wrong"], [])
                self.assertGreaterEqual(found["steps"], 50)
                self.assertLessEqual({"fold", "focus", "late", "move", "repo", "view", "section", "open", "crumb", *(("search", "status", "more") if width > 1000 else ())}, found["done"])


if __name__ == "__main__":
    unittest.main()
