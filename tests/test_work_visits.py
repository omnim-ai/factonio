"""What a return restores in the Work tab belongs to the browser visit: every fold of the detail, its scroll and focus, and
the search, filters, pages and place of All. In Chromium under the host's real React: the reported case, the state of All,
and one seeded walk against a small model of the visits."""

from __future__ import annotations

import json
import random
import unittest
from typing import Any, Optional

from tests.test_desktop_rail_chromium import _probe
from tests.test_work_active import ERRORS_JS
from tests.test_work_detail import FOLLOW_JS, HEAD, ORCHARD, REFRESH_JS, REPO_JS, REPORTS

DONE_UNIT = "fc2-wunit-pr%3A7114"
FOLDS = {"done": "[data-section=done-units]", "define": "[data-section=define]", "design": "[data-section=design]", "rounds": "[data-section=history]"}
# Every control of the detail that can take focus, and one's name to this test: where it is, its tag, id and words, nothing the page marks it with.
CONTROLS_JS = r"""window.__controls = () => [...document.querySelectorAll('.fc2-work-detail :is(a[href],button,input,select,textarea,summary,[tabindex])')].filter(e => !e.disabled && e.getClientRects().length > 0);
window.__nameOf = e => { const d = document.querySelector('.fc2-work-detail'); if (e === d) return 'the pane'; if (!d?.contains(e)) return `outside: ${e.tagName}`;
  return [__controls().indexOf(e), e.tagName, e.id, (e.getAttribute('aria-label') ?? e.textContent).trim().slice(0, 40)].join('|'); };"""
AT_JS = "__nameOf(document.activeElement)"
# The visit on show: its route, folds, both scrolls, what holds focus and whether that is in view, and what All shows.
SEEN_JS = r"""(() => { const q = s => document.querySelector(s), a = document.activeElement, d = q('.fc2-work-detail'), l = q('.fc2-work-list'), box = a.getBoundingClientRect(), p = d.getBoundingClientRect();
  const fold = s => { const b = q(`.fc2-work-detail ${s} .fc2-disc-btn`); return b === null ? null : b.getAttribute('aria-expanded') === 'true'; };
  return { href: location.hash.split('?')[1] ?? '', focus: a.dataset.section ?? (a.id || a.className), seen: box.top >= p.top - 1 && box.bottom <= p.bottom + 1, edge: Math.min(Math.abs(box.top - p.top), Math.abs(box.bottom - p.bottom)) < 14,
    held: l.contains(a), top: Math.round(d.scrollTop), list: Math.round(l.scrollTop), folds: Object.fromEntries(Object.entries(%s).map(([k, s]) => [k, fold(s)])), q: q('[data-filter=q]')?.value ?? null, status: q('.fc2-work-bar [data-filter=status]')?.value ?? null,
    repo: q('.fc2-work-bar [data-filter=repo]')?.value ?? null, rows: l.querySelectorAll('[data-week] [data-row]').length, total: q('[data-part=total]')?.textContent ?? null, at: __nameOf(a), errors: window.__pageErrors.length }; })()""" % json.dumps(FOLDS)
PICK_JS = "(s => { s.value = '%s'; s.dispatchEvent(new Event('change', { bubbles: true })); })(document.querySelector('.fc2-work-bar [data-filter=status]'))"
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
        self.page.settle(500)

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
                for back in (seen["other"][0], seen["other"][4]):
                    self.assertEqual((back["folds"]["done"], back["focus"], back["top"]), (False, HEAD, seen["head"]["top"]))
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


# Focus each control in turn, open Ledger, go Back: what had focus, and what has it. `bare`: the controls of an action that do not say which.
SWEEP_JS = r"""(async () => { const q = s => document.querySelector(s), rows = [], count = __controls().length;
  const until = async f => { for (let i = 0; i < 300 && !f(); i++) await new Promise(r => setTimeout(r, 10)); await new Promise(r => setTimeout(r, 20)); };
  const bare = __controls().filter(e => e.closest('.fc2-act') !== null && e.closest('[data-offer]') === null).map(__nameOf);
  for (let i = 0; i < count; i++) {
    __controls()[i]?.focus({ preventScroll: true });
    const before = __nameOf(document.activeElement);
    q('[role=tab][data-tab=ledger]').click();
    await until(() => q('.fc2-work-detail') === null);
    history.back();
    await until(() => q('.fc2-work-detail') !== null && __controls().length >= count);
    rows.push([before, __nameOf(document.activeElement)]);
  }
  return { rows, bare }; })()"""
LEDGER_JS = "document.querySelector('[role=tab][data-tab=ledger]').click()"
REJECTION, RETRY = "#fc2-ask-review_rejection-orchard-8200", "#fc2-ask-retry_limit_decision-orchard-8200"
SIGN, DETAILS = f"{REJECTION} [data-action=open-confirm]", ".fc2-disc-btn:not([id])"
# From now on `/v2/workstreams/signal-orchard` and the Inbox are served as `change` leaves them.
SERVE_JS = r"""(() => { const base = window.__fcV2Scene; window.__fcV2Scene = Object.assign((route, query) => { const served = structuredClone(base(route, query)); (%s)(route, served); return served; }, base); })()"""
LATER_ROUND = r"""(route, served) => { const later = a => { if (a.kind === 'countersign') a.pins = { ...a.pins, expected_head_sha: 'f'.repeat(40) }; };
  if (route === '/v2/inbox') for (const i of served.items) i.actions.forEach(later);
  if (route === '/v2/workstreams/signal-orchard') for (const u of served.units) u.actions.forEach(later); }"""
WITHOUT_ROW = "(route, served) => { if (route === '/v2/workstreams/signal-orchard') served.units = served.units.filter(u => u.key !== 'pr:9200'); }"


class TestFocusInChromium(unittest.TestCase):
    """The `work-detail` scene: Back and Forward give focus to the control the visit was left on, and never to another."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.seen = _probe("real", lambda _mod, page, base: {w: cls._visit(Page(page, base, "work-detail", w)) for w in (1440, 650)})

    @staticmethod
    def _visit(p: Page) -> dict[str, Any]:
        out: dict[str, Any] = {}

        def at(selector: str) -> str:
            return str(p.page.evaluate(f"(e => {{ e.focus({{ preventScroll: true }}); return {AT_JS}; }})(document.querySelector({json.dumps(selector)}))"))

        def now(*ways: str) -> list[str]:
            return [str((p.do(f"history.{way}()"), p.page.evaluate(AT_JS))[1]) for way in ways]

        def away(change: str = "0") -> str:
            p.run(LEDGER_JS)
            p.page.evaluate(change)
            p.run(REFRESH_JS)
            p.go("back")
            p.page.settle(300)
            return str(p.page.evaluate(AT_JS))

        p.start("links", f"{ORCHARD}&stage=define")
        out["links"] = []
        for step in ("define", "design"):
            if step == "design":
                p.do(FOLLOW_JS % f"{ORCHARD}&stage=design")
            p.do("(d => { d.scrollTop -= 40; })(document.querySelector('.fc2-work-detail'))")
            left = p.look()
            p.run(LEDGER_JS)
            out["links"].append((step, left, *p.go("back")))
        out["button"] = (at("#fc2-before-define-b"), away())

        # Another Workstream, then a Unit of the first one, then a Unit from that one.
        p.do(FOLLOW_JS % ORCHARD)
        left = [at("[data-action=next-ask]")]
        for route, selector in ((REPORTS, "[data-section=define]"), (f"{ORCHARD}&unit=pr%3A8200", f"{RETRY} {DETAILS}"), (f"{ORCHARD}&unit=pr%3A7114", "[data-action=open-pause]")):
            p.do(FOLLOW_JS % route)
            left.append(at(selector))
        p.run(LEDGER_JS)
        out["visits"] = (left, now("back", "back", "back", "back", "forward", "forward", "back"))

        p.start("alike", ORCHARD)
        p.do(f"for (const b of document.querySelectorAll('.fc2-work-detail {DETAILS}, .fc2-wunits-done .fc2-disc-btn')) b.click()")
        out["alike"] = [(at(s), away()) for s in (f"{REJECTION} {DETAILS}", f"{RETRY} {DETAILS}", SIGN, '[data-unit="pr:9200"] [data-dep="18"]', '[data-unit="pr:9301"] [data-dep="18"]', ".fc2-wunits-done li:last-child [data-action=focus-dep]")]
        p.press(SIGN)
        out["form"] = (at(f"{REJECTION} [data-action=cancel]"), away())
        out["row"] = (at('[data-unit="pr:9200"] [data-action=focus-dep]'), away(SERVE_JS % WITHOUT_ROW))
        out["later"] = (at(SIGN), away(SERVE_JS % LATER_ROUND), p.page.evaluate(f"document.querySelector({json.dumps(SIGN)}) !== null"))
        out["settled"] = (at(SIGN), away("window.__fcV2Scene('/countersign')"), p.page.evaluate(f"document.querySelector({json.dumps(SIGN)}) !== null"))
        if p.page.evaluate("document.querySelector('.fc2-work-list').getClientRects().length > 0"):
            at("[data-action=next-ask]")
            p.press('[data-row="align-evening-reports"]')
            out["list"] = p.go("back")[0]
            p.do(FOLLOW_JS % "tab=work")  # the detail shown by default
            out["default"] = (away(), at("[data-section=design]"), away())

        p.start("sweep", ORCHARD)
        out["sweep"] = {}
        for name, route in (("Workstream", ORCHARD), ("open Unit", f"{ORCHARD}&unit=pr%3A8200"), ("completed Unit", f"{ORCHARD}&unit=pr%3A7114")):
            p.do(FOLLOW_JS % route)
            out["sweep"][name] = p.page.evaluate(SWEEP_JS)
        return out

    def test_a_section_a_link_led_to_has_focus_again_with_its_folds_and_scroll(self) -> None:
        for width, seen in self.seen.items():
            for step, left, back in seen["links"]:
                with self.subTest(width=width, step=step):
                    self.assertEqual((left["focus"], left["folds"][step]), (step, True))
                    self.assertEqual({k: back[k] for k in ("focus", "folds", "top")}, {k: left[k] for k in ("focus", "folds", "top")})

    def test_a_button_in_that_section_has_it_again_rather_than_the_section(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                self.assertIn("|BUTTON|fc2-before-define-b|", seen["button"][0])
                self.assertEqual(seen["button"][1], seen["button"][0])

    def test_every_control_that_can_have_focus_gets_it_back(self) -> None:
        for width, seen in self.seen.items():
            for name, least in (("Workstream", 40), ("open Unit", 20), ("completed Unit", 7)):
                with self.subTest(width=width, detail=name):
                    rows = seen["sweep"][name]["rows"]
                    self.assertGreaterEqual(len({before for before, _ in rows if before[0].isdigit()}), least)
                    self.assertEqual([r for r in rows if r[0] != r[1]], [])
                    self.assertEqual(seen["sweep"][name]["bare"], [], "an action's control names its offer (`data-offer`)")

    def test_each_visit_has_its_own_control_whatever_it_was_left_for(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                left, back = seen["visits"]
                self.assertEqual(len(set(left)), 4, left)
                self.assertEqual(back, [left[i] for i in (3, 2, 1, 0, 1, 2, 1)])

    def test_of_controls_that_look_alike_the_one_left_has_it(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                self.assertEqual(len({left for left, _ in seen["alike"]}), len(seen["alike"]))
                self.assertEqual([back for _, back in seen["alike"]], [left for left, _ in seen["alike"]])

    def test_the_pane_has_it_when_the_control_is_gone_or_is_another_decisions(self) -> None:
        for width, seen in self.seen.items():
            for case in ("form", "row", "later", "settled"):
                with self.subTest(width=width, case=case):
                    self.assertRegex(seen[case][0], r"^\d+\|BUTTON")
                    self.assertEqual(seen[case][1], "the pane")
            with self.subTest(width=width):
                self.assertEqual((seen["later"][2], seen["settled"][2]), (True, False))

    def test_the_list_keeps_focus_beside_the_detail(self) -> None:
        self.assertEqual((self.seen[1440]["list"]["held"], self.seen[1440]["list"]["focus"]), (True, "fc2-wrow-align-evening-reports"))

    def test_the_detail_shown_by_default_gives_focus_back_but_never_takes_it(self) -> None:
        untouched, left, back = self.seen[1440]["default"]
        self.assertEqual((untouched, back), ("outside: BODY", left))
        self.assertIn("|DIV||Design", left)


class TestAllPlaceInChromium(unittest.TestCase):
    """The `work-all` scene: the search, filters, pages, scroll and focus of All belong to the visit."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.seen = _probe("real", lambda _mod, page, base: {w: cls._visit(Page(page, base, "work-all", w)) for w in (1440, 650)})

    @staticmethod
    def _visit(p: Page) -> dict[str, Any]:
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
        return out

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
        self.visits: list[dict[str, Any]] = [{"unit": None, "stage": None, "view": "active", "repo": "", "status": "", "shelf": "", "q": "", "pages": ("", 1), "folds": {}, "opener": None, "ahead": None, "top": 0, "held": None}]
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
        if "unit" in change:
            to["held"] = None
        if left is not None and was["opener"] is not None:  # the Workstream is as it was when the Unit was opened
            own = {k: v for k, v in was["opener"]["folds"].items() if k.startswith("None ")}
            to["folds"] = {**{k: v for k, v in to["folds"].items() if not k.startswith("None ")}, **own}
        if to["stage"] is not None and to["unit"] is None and "stage" in change:
            to["folds"][f"None {to['stage']}"] = True
        elif left is not None and left.startswith("pr:71"):
            to["folds"].setdefault("None done", True)
        same = all(to[k] == was[k] for k in ("unit", "stage", "view", "repo", "status"))
        if same:  # the browser replaces the entry in place
            was.update({**to, "ahead": was["ahead"]})
            return
        was["ahead"] = ahead
        self.visits[self.at + 1:] = [to]
        self.at += 1

    def move(self, by: int) -> None:
        left = self.now["unit"]
        self.at += by
        if self.now["unit"] is None and left is not None and left.startswith("pr:71"):
            if self.now["ahead"] == left:
                self.now["folds"]["None done"] = True
            self.now["folds"].setdefault("None done", True)


class TestWalkInChromium(unittest.TestCase):
    """A seeded walk over the `work-detail` scene: after every step the page is what the model of its visits says."""

    SEED = 20261226

    @classmethod
    def setUpClass(cls) -> None:
        cls.found = _probe("real", lambda _mod, page, base: {w: cls._walk(Page(page, base, "work-detail", w), w, steps) for w, steps in ((1440, 90), (650, 50))})

    @classmethod
    def _choices(cls, m: Model, wide: bool, rows: int, total: int) -> list[tuple[str, str]]:
        now = m.now
        out = [("fold", n) for n in FOLDS if m.shows(n) is not None] * 2
        out += [("move", way) for way, ok in (("back", m.at > 0), ("forward", m.at + 1 < len(m.visits))) if ok] * 4
        out += [("repo", "" if now["repo"] else "orchard"), ("view", "all" if now["view"] == "active" else "active"), ("section", "design"), ("section", "define"), ("scroll", ""), *[("focus", "")] * 3]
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
        elif act == "focus":  # a control without an id, by its place among them
            p.do(f"(all => all[{arg} % all.length].focus({{ preventScroll: true }}))(__controls().filter(e => e.id === ''))")
        elif act == "crumb":
            left = p.press(UP)
            now.update(top=left["top"], held=left["at"])
            m.link(unit=None, stage=None)
        else:
            left = p.press(unit(arg) if act == "open" else "#fc2-asked-pr\\%3A8200")
            now.update(top=left["top"], held=left["at"])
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
            m.now["held"] = seen["at"] if seen["at"][0].isdigit() else m.now["held"]
            arg = str(rng.randrange(1000)) if act == "focus" else arg
            left = m.now["unit"]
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
            if act == "move" and not (seen["top"] == now["top"] or (left is not None and now["unit"] is None and (seen["edge"] or seen["held"]))):
                wrong.append((trail[-12:], "scroll", seen["top"], now["top"]))
            # What has focus after a move, but for the Unit just left (below) and a list that has it.
            wrong += [(trail[-12:], "held", seen["at"], now["held"])] * (act == "move" and (left is None or now["unit"] is not None) and not seen["held"] and now["held"] not in (None, seen["at"]))
            led = left is not None and now["unit"] is None and act in ("move", "crumb") and not seen["held"]  # beside the detail the list keeps its focus
            if led and (m.shows("done") or not left.startswith("pr:71")) and not (seen["seen"] and seen["focus"].startswith(("fc2-wunit-", "fc2-asked-")) and seen["focus"].endswith(left[3:])):
                wrong.append((trail[-12:], "focus", seen["focus"], left))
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
                self.assertLessEqual({"fold", "focus", "move", "repo", "view", "section", "open", "crumb", *(("search", "status", "more") if width > 1000 else ())}, found["done"])


if __name__ == "__main__":
    unittest.main()
