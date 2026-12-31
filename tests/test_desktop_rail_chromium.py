"""The Desktop rail laid out by headless Chromium with the host's real React reconciler. Pending questions sit in their
own context: `Next` opens, scrolls to and focuses each one once under the dynamically sized top bar, `Show unit` lands
there too, nothing ever widens the pane, and late work never moves focus or the scroll offset. Real key presses: Escape
closes an open stage's detail from its row or its detail, and every control Tab reaches is in view with a visible
outline. A live Define row is one line; its model shows once the step is opened. Checks sharing one served name stay
one row each across polls."""

from __future__ import annotations

import importlib.util
import json
import unittest
from collections.abc import Callable
from typing import Any

from tests._env import PLUGIN_ROOT

PANES = (260, 320, 560)
HEIGHT = 550  # px: the reviewed short pane, so every question below sits in a scrolling rail


def _focus_module() -> Any:
    spec = importlib.util.spec_from_file_location("capture_readme_media_focus", PLUGIN_ROOT / "tools" / "capture_readme_media_focus.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _probe(react: str, run: Callable[[Any, Any, str], dict[Any, Any]]) -> dict[Any, Any]:
    """`run(mod, page, base)` against the capture harness served with `react` in one headless Chromium page."""
    mod = _focus_module()
    try:
        chrome = mod.media.find_chrome()
    except FileNotFoundError as exc:
        raise unittest.SkipTest(str(exc)) from exc
    httpd, base = mod.media._start_capture_server(mod.media.harness_handler(react))
    try:
        page = mod.CdpPipe(chrome, 1400, 1600)
        try:
            page.open_page()
            return run(mod, page, base)
        finally:
            page.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


class TestPendingQuestionsInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        def run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
            return {(scene, pane, theme): mod.run_pending(page, base, scene, pane, HEIGHT, theme)
                    for scene in ("", "sign") for pane in PANES for theme in ("dark", "light")}

        cls.rows = _probe("real", run)

    def test_nothing_is_open_focused_or_scrolled_on_the_first_view(self):
        for case, r in self.rows.items():
            with self.subTest(case=case):
                f = r["first"]
                self.assertEqual((f["open"], f["focus"], f["units"], f["scroll"]), ([], None, 0, 0))
                self.assertGreaterEqual(len(r["rows"]), 2)

    def test_next_opens_and_focuses_each_question_once_in_order_then_wraps_and_opens_no_unit(self):
        for case, r in self.rows.items():
            with self.subTest(case=case):
                self.assertEqual([v["open"] for v in r["visits"]], [[i] for i in [*r["rows"], r["rows"][0]]])
                self.assertEqual([(v["focus"], v["action"], v["units"], v["hash"]) for v in r["visits"]],
                                 [(v["open"][0], "toggle-item", 0, r["first"]["hash"]) for v in r["visits"]])

    def test_next_lands_the_question_right_under_the_top_bar_however_tall_it_wraps(self):
        for case, r in self.rows.items():
            for i, v in enumerate(r["visits"]):
                with self.subTest(case=case, visit=i):
                    self.assertGreaterEqual(v["box"]["top"], v["head"]["bottom"])
                    self.assertLessEqual(v["box"]["bottom"], v["rail"]["bottom"])
                    if 0 < v["scroll"] < v["max"] - 1:  # neither end of the list
                        self.assertLessEqual(v["box"]["top"], v["head"]["bottom"] + 12)
        self.assertGreater(self.rows[("", 260, "dark")]["first"]["head"]["height"], self.rows[("", 560, "dark")]["first"]["head"]["height"])

    def test_the_pane_never_scrolls_sideways_with_any_review_open(self):
        for case, r in self.rows.items():
            with self.subTest(case=case):
                self.assertEqual({v["wide"] for v in [r["first"], *r["visits"], r["closed"]]}, {0})

    def test_show_unit_lands_its_unit_under_the_top_bar_and_closing_returns_focus_to_the_question(self):
        for case, r in self.rows.items():
            with self.subTest(case=case):
                shown, closed = r["shown"], r["closed"]
                self.assertEqual((shown["action"], shown["units"]), ("toggle-unit", 1))
                self.assertGreaterEqual(shown["box"]["top"], shown["head"]["bottom"])
                self.assertLessEqual(shown["box"]["bottom"], shown["rail"]["bottom"])
                self.assertEqual((closed["open"], closed["focus"], closed["action"]), ([], r["rows"][0], "toggle-item"))


class TestLateWorkInChromium(unittest.TestCase):
    def test_a_new_question_and_failing_units_move_neither_focus_nor_scroll_and_open_nothing(self):
        for pane, r in _probe("real", lambda mod, page, base: {p: mod.run_late_work(page, base, p, HEIGHT) for p in PANES}).items():
            with self.subTest(pane=pane):
                before, after = r["before"], r["after"]
                self.assertEqual(before["scroll"], 120)
                self.assertEqual(after["rows"], before["rows"] + 1)
                self.assertGreater(after["failing"], before["failing"])
                self.assertEqual({k: after[k] for k in ("focus", "scroll", "open")}, {k: before[k] for k in ("focus", "scroll", "open")})


# An open review with its form open, its text half selected and focused, then what each poll of `__serve(change)` leaves of
# it. `change` edits the served list; `form` is the control that opens the form.
MOVED_REVIEW_JS = r"""(async (item, form) => {
  const wait = () => new Promise(r => setTimeout(r, 150));
  const row = () => document.querySelector(`.fc2-asks > [data-id="${item}"]`);
  const base = window.__fcV2Scene;
  let change = w => w;
  window.__fcV2Scene = (route, query) => {
    const served = base(route, query);
    return route === '/v2/workstreams' ? { ...served, workstreams: served.workstreams.flatMap(w => change(w)) } : served;
  };
  window.__serve = async next => {
    change = next;
    window.__fcMock.__version++;
    (await import('react')).__rerender();
    await wait();
    const at = document.activeElement, field = row()?.querySelector('textarea[name="why"],textarea[name="note"]');
    return { text: field?.value ?? null, focus: at === field ? 'field' : at?.dataset?.action ?? at?.tagName, selection: [field?.selectionStart, field?.selectionEnd],
      unit: row()?.closest('.fc2-u')?.dataset.activity ?? null, place: row()?.parentElement.getAttribute('aria-label') ?? null, scroll: document.querySelector('.fc2-rail').scrollTop };
  };
  window.__step = (ws, design) => w => (w.workstream !== ws ? w : { ...w, framing_steps: ['define', 'design'].map(phase => ({ phase, label: phase === 'define' ? 'Define' : 'Design',
    status: phase === 'define' ? 'pass' : design, card_count: 1, latest: null, wall_seconds: null, started_ms: null, ended_ms: null, need: null, arena_count: 0 })) });
  window.__without = ws => w => (w.workstream === ws ? [] : [w]);
  window.__done = ws => w => (w.workstream !== ws ? w : { ...w, units: w.units.map(u => ({ ...u, state: 'merged' })) });
  window.__open = async (first) => {
    await window.__serve(first);
    row().querySelector('[data-action="toggle-item"]').click();
    await wait();
    [...row().querySelectorAll('[data-action="open-confirm"]')].find(b => b.textContent === form).click();
    await wait();
    const field = row().querySelector('textarea[name="why"],textarea[name="note"]');
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(field, 'Split it in two');
    field.dispatchEvent(new Event('input', { bubbles: true }));
    await wait();
    field.focus();
    field.setSelectionRange(2, 5);
  };
})"""
PLAN = ("direct-gates", "plan_decision-5c19ab20d4e1f307", "Request changes")
SIGN = ("sign", "review_rejection-acme-accounts-418", "Countersign")
PLAN_WS = "omnim-ai-factonio-export-ledger"


class TestMovedReviewInChromium(unittest.TestCase):
    """A refresh that changes where an open review belongs keeps its form, text, selection and focus."""

    def _after(self, target: tuple[str, str, str], first: str, then: str, leave: bool = False) -> dict[str, Any]:
        scene, item, form = target

        def run(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
            page.goto(f"{base}/__harness/sidebar.html?scene={scene}&pane=320")
            page.evaluate(f"{MOVED_REVIEW_JS}({item!r}, {form!r})")
            page.evaluate(f"window.__open({first})")
            if leave:
                page.evaluate("document.querySelector('[data-action=\"next-pending\"]').focus()")
            return dict(page.evaluate(f"window.__serve({then})"))

        return _probe("real", run)

    def _kept(self, r: dict[str, Any]) -> None:
        self.assertEqual((r["text"], r["focus"], r["selection"]), ("Split it in two", "field", [2, 5]))

    def test_every_design_status_change_keeps_the_open_plan_form(self):
        for old, new in (("running", "pass"), ("awaiting", "pass"), ("pending", "skipped"), ("pass", "running"), ("running", "awaiting")):
            with self.subTest(old=old, new=new):
                r = self._after(PLAN, f"window.__step({PLAN_WS!r}, {old!r})", f"window.__step({PLAN_WS!r}, {new!r})")
                self._kept(r)
                self.assertEqual(r["place"], "Pending: Define")

    def test_a_workstream_off_the_served_page_keeps_the_form_in_its_labelled_group(self):
        for target, ws in ((PLAN, PLAN_WS), (SIGN, "ws-sign")):
            with self.subTest(ws=ws):
                r = self._after(target, "w => w", f"window.__without({ws!r})")
                self._kept(r)
                self.assertEqual(r["place"], f"Pending: {ws}")

    def test_a_unit_that_finishes_keeps_the_form(self):
        r = self._after(SIGN, "w => w", "window.__done('ws-sign')")
        self._kept(r)
        self.assertEqual(r["unit"], "merged")

    def test_a_moved_form_never_takes_back_focus_the_owner_moved_elsewhere(self):
        r = self._after(PLAN, "w => w", f"window.__without({PLAN_WS!r})", leave=True)
        self.assertEqual((r["text"], r["focus"]), ("Split it in two", "next-pending"))


# Any open review: `__review(item, forms)` opens it with those forms and all its details, `__hold(name)` focuses the control of
# that name and `__poll(gone)` serves the list with or without its Workstreams. A control's name is its form or option, then
# what it is.
HELD_REVIEW_JS = r"""(() => {
  const wait = () => new Promise(r => setTimeout(r, 150));
  const base = window.__fcV2Scene;
  let gone = false, id = '';
  window.__edit = served => served;
  window.__fcV2Scene = (route, query) => {
    if (window.__lost && route.endsWith('/answer')) return Promise.reject({ status: 503, body: { detail: { code: 'x', message: 'Nope.' } } });
    const served = window.__edit(base(route, query), route);
    return gone && route === '/v2/workstreams' ? { ...served, workstreams: [] } : served;
  };
  const row = () => document.querySelector(`.fc2-asks > [data-id="${id}"]`);
  const name = el => [el.closest('.fc2-act.fc2-confirm')?.getAttribute('aria-label').split(':')[0] ?? el.closest('[data-option]')?.dataset.option ?? el.dataset.response, el.dataset.action ?? el.dataset.part ?? el.name ?? '',
    el.matches('.fc2-disc-btn, .fc2-act:not(.fc2-confirm) button') ? el.textContent.trim() : ''].filter(Boolean).join(' / ') || el.tagName;
  const controls = () => [...row().querySelectorAll('button, a, input, textarea, [tabindex]')];
  window.__names = () => controls().map(name);
  window.__at = () => (row()?.contains(document.activeElement) ? name(document.activeElement) : document.activeElement.id || document.activeElement.tagName);
  window.__hold = held => { controls().find(el => name(el) === held).focus(); return window.__at(); };
  window.__place = () => row().parentElement.getAttribute('aria-label');
  window.__poll = async now => { gone = now; window.__fcMock.__version++; (await import('react')).__rerender(); await wait(); return window.__at(); };
  window.__review = async (item, forms) => {
    id = item;
    await window.__poll(false);
    const head = row().querySelector('[data-action="toggle-item"]');
    if (head.getAttribute('aria-expanded') === 'false') head.click();
    await wait();
    for (const label of forms) { [...row().querySelectorAll('[data-action="open-confirm"]')].find(b => b.textContent === label).click(); await wait(); }
    for (let shut; (shut = row().querySelector('.fc2-disc-btn[aria-expanded="false"]')) !== null;) { shut.click(); await wait(); }
    const field = [...row().querySelectorAll('textarea[name="why"],textarea[name="note"]')].at(-1);
    if (!field) return;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(field, 'Split it in two');
    field.dispatchEvent(new Event('input', { bubbles: true }));
    await wait();
  };
})()"""
PLAN_ID, PLAN_FORMS = "plan_decision-5c19ab20d4e1f307", ["Approve plan", "Request changes"]
LIMIT_ID, LIMIT_FORMS = "merge_only_limit-3fa1c07be294d805", ["Grant one more", "Decline"]
ANSWER_ID, SAVED_ID = "reply_blocked-4d1e7a90c3b25f81", "reply_blocked-9a27c5e1d04b6f38"
HEAD = "toggle-item"
PLAN_SENT = "window.__harnessRequests.filter(r => r.path === '/v2/decide').map(r => [r.body.option, r.body.note ?? null])"
# The worker question's detail, with an earlier block of its Card.
EARLIER = """(served, route) => (!route.startsWith('/v2/inbox/reply_blocked') ? served : { ...served, prior_total: 1, prior: [{ type: 'decision', headline: 'Which month?',
  message: null, asked_ms: null, closed: null, replies: [], replies_total: 0, decisions: [], decisions_total: 0, decisions_next: null }] })"""
ANSWERS_SENT = "window.__harnessRequests.filter(r => r.path.endsWith('/answer')).length"


class TestMovedFocusInChromium(unittest.TestCase):
    """A refresh that moves an open review leaves focus on the very control that had it, else on its question's row: never
    on a sibling that only looks the same."""

    def _review(self, scene: str, item: str, forms: list[str], then: Callable[[Any], Any], edit: str = "s => s") -> Any:
        def run(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
            page.goto(f"{base}/__harness/sidebar.html?scene={scene}&pane=320")
            page.evaluate(HELD_REVIEW_JS)
            page.evaluate(f"window.__edit = {edit}")
            page.evaluate(f"window.__review({item!r}, {json.dumps(forms)})")
            return {"out": then(page)}

        return _probe("real", run)["out"]

    def test_every_control_of_an_open_review_keeps_focus_when_its_row_moves_and_moves_back(self):
        def walk(page: Any) -> Any:
            names, places, out = page.evaluate("window.__names()"), set(), {}
            for name in names:
                held = [page.evaluate(f"window.__hold({json.dumps(name)})")]
                for gone in ("false", "true", "false"):
                    held.append(page.evaluate(f"window.__poll({gone})"))
                    places.add(page.evaluate("window.__place()"))
                out[name] = held
            return names, places, out

        cases = {
            ("direct-gates", PLAN_ID): (PLAN_FORMS, {f"{form} / {do}" for form in PLAN_FORMS for do in ("confirm", "cancel")} | {f"{form} / note" for form in PLAN_FORMS}),
            ("direct-gates", LIMIT_ID): (LIMIT_FORMS, {f"{form} / {do}" for form in LIMIT_FORMS for do in ("confirm", "cancel")}),
            ("cards", "land_change:omnim-ai-factonio:521"): ([], {"hold / Land #521", "type-sha / Type SHA instead"}),
            ("sign", SIGN[1]): ([SIGN[2]], {f"Countersign / {do}" for do in ("hold", "cancel", "sha", "confirm-sha")}),
            ("answer", ANSWER_ID): ([], {"Card details", "Comments", "What the worker tried", "Technical details", "Earlier on this card"}),
        }
        for (scene, item), (forms, expected) in cases.items():
            names, places, out = self._review(scene, item, forms, walk, EARLIER)
            with self.subTest(item=item):
                self.assertEqual(sorted(names), sorted(set(names)))
                self.assertLessEqual(expected, set(names))
                self.assertEqual(len(places), 2)
            for name, held in out.items():
                with self.subTest(item=item, control=name):
                    # `Show unit` is only where the Unit is listed.
                    self.assertEqual(held, [name] * 4 if name != "show-unit" else [name, name, HEAD, HEAD])

    def test_enter_after_the_move_sends_the_choice_that_was_being_confirmed(self):
        def confirm(page: Any) -> Any:
            page.evaluate("window.__hold('Request changes / confirm')")
            at = page.evaluate("window.__poll(true)")
            page.press("Enter", 400)
            return at, page.evaluate(PLAN_SENT)

        self.assertEqual(self._review("direct-gates", PLAN_ID, PLAN_FORMS, confirm), ("Request changes / confirm", [["change_plan", "Split it in two"]]))

    def test_a_control_that_cannot_be_told_from_its_sibling_gives_focus_to_the_question(self):
        same = """(served, route) => (route !== '/v2/inbox' ? served : { ...served, items: served.items.map(i => ({ ...i,
          actions: i.actions.map(a => (a.kind === 'decide' ? { ...a, label: 'Decide' } : a)) })) })"""

        def confirm(page: Any) -> Any:
            page.evaluate("document.querySelector('textarea[name=\"note\"]').closest('.fc2-act').querySelector('[data-action=\"confirm\"]').focus()")
            at = [page.evaluate("window.__at()"), page.evaluate("window.__poll(true)")]
            page.press("Enter", 400)
            return at, page.evaluate(PLAN_SENT)

        self.assertEqual(self._review("direct-gates", PLAN_ID, ["Decide"] * 3, confirm, same), (["Decide / confirm", HEAD], []))

    def _send(self, page: Any) -> None:
        page.evaluate("document.querySelector('.fc2-asks [data-open=\"true\"] [data-action=\"answer_worker\"]').focus()")
        page.press("Enter", 700)

    def _ended(self, item: str, button: str, lost: bool, gone: bool) -> Any:
        """Send an answer that leaves `button`, then refresh with it focused and press Enter."""
        def answer(page: Any) -> Any:
            page.evaluate(f"window.__lost = {json.dumps(lost)}")
            self._send(page)
            at = [page.evaluate("window.__at()"), page.evaluate(f"window.__hold({button!r})"), page.evaluate(f"window.__poll({json.dumps(gone)})")]
            sent = page.evaluate(ANSWERS_SENT)
            page.press("Enter", 700)
            return at, page.evaluate(ANSWERS_SENT) - sent

        return self._review("answer", item, [], answer)

    def test_the_button_of_a_worker_answers_result_keeps_focus_when_its_row_moves(self):
        for item, button, lost, posts in ((SAVED_ID, "resume_worker", False, 1), (ANSWER_ID, "check-answer", True, 0)):
            for gone in (False, True):
                with self.subTest(button=button, gone=gone):
                    # The submission's own result takes focus first; a refresh then never does.
                    self.assertEqual(self._ended(item, button, lost, gone), (["answer-end", button, button], posts))

    def test_a_moved_result_takes_the_focus_its_button_can_no_longer_hold(self):
        def withheld(page: Any) -> Any:
            self._send(page)
            page.evaluate("window.__hold('resume_worker')")
            page.evaluate("""window.__edit = (served, route) => (route !== '/v2/inbox' ? served
              : { ...served, items: served.items.map(i => ({ ...i, actions: i.actions.map(a => ({ ...a, enabled: false, disabled_reason: 'Wait.' })) })) })""")
            return page.evaluate("window.__poll(true)")

        self.assertEqual(self._review("answer", SAVED_ID, [], withheld), "answer-end")

    def test_a_row_that_moves_while_its_answer_is_checked_keeps_focus_until_the_check_ends(self):
        def check(page: Any) -> Any:
            page.evaluate("window.__lost = true")
            self._send(page)
            page.evaluate("window.__hold('check-answer')")
            page.evaluate("""(() => { const held = new Promise(r => { window.__answer = r; });
              window.__edit = (served, route) => (route === '/v2/inbox' ? held.then(() => served) : served); })()""")
            page.press("Enter", 300)
            page.evaluate("window.__edit = served => served")
            at = [page.evaluate("window.__poll(true)")]
            page.evaluate("window.__answer()")
            page.settle(500)
            return [*at, page.evaluate("window.__at()")]

        self.assertEqual(self._review("answer", ANSWER_ID, [], check), ["check-answer", "answer-end"])


def assert_rail_traversal(test: unittest.TestCase, rows: list[dict[str, Any]]) -> None:
    """One whole ordered pass, every control in view under the bar with a visible outline."""
    test.assertEqual([(r["index"], r["count"]) for r in rows], [(i, len(rows)) for i in range(len(rows))])
    test.assertGreaterEqual(len(rows), 20)
    test.assertLessEqual({"toggle-item", "hold", "type-sha", "toggle-unit", "toggle-ws"}, {r["action"] for r in rows})
    test.assertEqual([r["label"] for r in rows if not (r["inside"] and r["top"] >= r["head"] - 0.5 and r["bottom"] <= r["end"] + 0.5)], [])
    test.assertEqual([r["label"] for r in rows if not (r["outline"].startswith("solid") and float(r["outline"].split()[1][:-2]) >= 2)], [])


class TestRailTabOrderInChromium(unittest.TestCase):
    def test_every_control_is_reached_once_in_order_in_view_under_the_bar_with_a_visible_outline(self):
        for react in ("shim", "real"):
            rows = _probe(react, lambda mod, page, base: {"rows": mod.run_rail_tab(page, base, 320, HEIGHT)})["rows"]
            with self.subTest(react=react):
                assert_rail_traversal(self, rows)


class _ScriptedPage:
    """Stands in for `CdpPipe` under `run_rail_tab`: each Tab moves focus to the script's next step, then "out". A step is
    "out" (a control outside the list), "body" (focus dropped to the page) or a control's index[, still inside once settled]."""

    def __init__(self, mod: Any, script: list[Any], count: int) -> None:
        self.mod, self.script, self.count, self.tabs = mod, script, count, 0

    def _step(self) -> Any:
        return self.script[self.tabs - 1] if 0 < self.tabs <= len(self.script) else "out"

    def send(self, method: str, params: Any = None) -> dict[str, Any]:
        return {}

    def goto(self, url: str) -> None:
        pass

    def settle(self, ms: int) -> None:
        pass

    def press(self, name: str, settle_ms: int = 150) -> None:
        assert name == "Tab"
        self.tabs += 1

    def focus(self) -> dict[str, Any]:
        return {"tag": "BODY" if self._step() == "body" else "BUTTON"}

    def evaluate(self, expr: str) -> Any:
        step = self._step()
        if expr != self.mod.RAIL_TAB_JS or isinstance(step, str):
            return None
        index, inside = step if isinstance(step, tuple) else (step, True)
        return {"label": f"control {index}", "action": ("toggle-item", "hold", "type-sha", "toggle-unit", "toggle-ws")[index % 5], "inside": inside,
                "index": index, "count": self.count, "top": 40, "bottom": 60, "head": 20, "end": 200, "outline": "solid 2px"}


class TestRailTabTraversalProbe(unittest.TestCase):
    """`run_rail_tab` keeps exactly one whole Tab pass through the list and fails clearly on a broken one, though every
    control it did reach is in view and outlined."""

    COUNT = 25  # controls in the scripted list

    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _focus_module()

    def run_script(self, script: list[Any], limit: int = 90) -> list[dict[str, Any]]:
        return list(self.mod.run_rail_tab(_ScriptedPage(self.mod, script, self.COUNT), "http://probe", 320, HEIGHT, limit=limit))

    def test_one_whole_ordered_pass_is_kept_whatever_focus_does_before_and_after_it(self):
        whole = list(range(self.COUNT))
        for script in (whole, ["out", *whole, "out", "body", *whole[:3]]):
            rows = self.run_script(script)
            assert_rail_traversal(self, rows)
            self.assertEqual([r["label"] for r in rows], [f"control {i}" for i in whole])

    def test_a_broken_traversal_fails_clearly(self):
        whole = list(range(self.COUNT))
        cases: dict[str, tuple[list[Any], int]] = {
            "never entered": ([], 90),
            "never left": (whole, self.COUNT),
            "expected control 0, focus went to 1 of 25": (whole[1:], 90),
            "expected control 20, focus went to 21 of 25": ([i for i in whole if i != 20], 90),
            "expected control 20, focus went to 19 of 25": ([*whole[:20], 19, *whole[20:]], 90),
            "expected control 25, focus went to 0 of 25": ([*whole, 0], 90),
            "left the list after 24 of its 25 controls": (whole[:-1], 90),
            "focus dropped to the page after 21": ([*whole[:21], "body", *whole[21:]], 90),
            "settled inside the list: False": ([*whole[:5], (5, False), *whole[6:]], 90),
        }
        for message, (script, limit) in cases.items():
            with self.subTest(message), self.assertRaisesRegex(self.mod.RailTabError, message):
                self.run_script(script, limit)

    def test_a_short_unordered_hidden_or_unoutlined_pass_fails_the_traversal_assertions(self):
        whole = self.run_script(list(range(self.COUNT)))
        broken = {
            "short": whole[:-1],
            "unordered": [whole[1], whole[0], *whole[2:]],
            "hidden": [{**r, "top": 0} if i == 5 else r for i, r in enumerate(whole)],
            "unoutlined": [{**r, "outline": "none 0px"} if i == 5 else r for i, r in enumerate(whole)],
        }
        for kind, rows in broken.items():
            with self.subTest(kind), self.assertRaises(AssertionError):
                assert_rail_traversal(self, rows)


# AI Verification rejected (the scene presses it open) and waiting (closed), at the reviewed narrow pane.
ESCAPE_SCENES = ("verify-failure", "verify-pending")


class TestStageEscapeInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rows = _probe("real", lambda mod, page, base: {s: mod.run_stage_escape(page, base, s, 320) for s in ESCAPE_SCENES})

    def test_escape_on_an_open_stage_row_or_inside_its_detail_closes_it_and_keeps_focus_on_its_row(self):
        for scene in ESCAPE_SCENES:
            for where in ("row", "detail"):
                with self.subTest(scene=scene, where=where):
                    r = self.rows[scene][where]
                    self.assertEqual(r["was"]["expanded" if where == "row" else "peek"], "true" if where == "row" else "ai_verification")
                    f = r["focus"]
                    self.assertEqual((f["action"], f["stage"], f["expanded"], f["peek"], f["focus_visible"]), ("stage", "ai_verification", "false", None, True))
                    # The unit and its workstream stay open, and the host never sees the Escape the stage consumed.
                    self.assertEqual(r["after"], r["before"])

    def test_escape_on_a_closed_stage_row_is_left_to_the_host(self):
        for scene in ESCAPE_SCENES:
            with self.subTest(scene=scene):
                r = self.rows[scene]["closed"]
                self.assertEqual((r["was"]["expanded"], r["focus"]["expanded"]), ("false", "false"))
                self.assertEqual(r["after"], {**r["before"], "host": r["before"]["host"] + 1})


# `?scene=cards`' Workstream with Define running (served model metadata) and Design queued: its closed rows' boxes, the
# model text on the Define row, the visible running marks, then the opened Define detail's models.
FRAMING_WS = "omnim-ai-factonio-assisted-evidence-drafting"
FRAMING_ROW_JS = r"""(async ws => {
  const box = el => { const r = el.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, height: r.height }; };
  const shown = el => el.getClientRects().length > 0;
  const sec = document.querySelector(`.fc2-rws[data-ws="${ws}"]`);
  const row = phase => sec.querySelector(`.fc2-sp--framing [data-action="framing-step"][data-stage="${phase}"]`);
  const define = row('define');
  const closed = { expanded: define.getAttribute('aria-expanded'), define: box(define), design: box(row('design')),
    parts: ['.fc2-sp-name', '.fc2-sp-word', '.fc2-sp-time'].map(s => box(define.querySelector(s))),
    models: define.querySelectorAll('[data-chip="vendor"], .fc2-ln-model').length, text: define.textContent,
    running: [...sec.querySelectorAll('[data-glyph="running"]')].filter(shown).length };
  define.click();
  await new Promise(r => setTimeout(r, 300));
  const peek = sec.querySelector('[aria-label="Define detail"]');
  return { closed, opened: { expanded: row('define').getAttribute('aria-expanded'),
    models: peek === null ? null : [...peek.querySelectorAll('.fc2-ln-model')].filter(shown).map(e => e.textContent) } };
})"""


class TestLiveFramingRowInChromium(unittest.TestCase):
    """A live Define row is one line (glyph, name, state word, clock); its model shows only once the step is opened."""

    @classmethod
    def setUpClass(cls) -> None:
        def run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
            out = {}
            for pane in (260, 320):
                page.goto(f"{base}/__harness/sidebar.html?scene=cards&pane={pane}")
                out[pane] = page.evaluate(f"{FRAMING_ROW_JS}({FRAMING_WS!r})")
            return out

        cls.rows = _probe("real", run)

    def test_a_closed_running_define_row_is_one_line_without_its_model(self):
        for pane, r in self.rows.items():
            with self.subTest(pane=pane):
                c = r["closed"]
                self.assertEqual((c["expanded"], c["models"], c["running"]), ("false", 0, 1))
                self.assertNotIn("claude-opus-5-5", c["text"])
                self.assertEqual(c["define"]["height"], c["design"]["height"])  # one row height, as the queued Design
                self.assertLessEqual(c["define"]["height"], 28)
                self.assertEqual({(p["top"], p["height"]) for p in c["parts"]}, {(c["parts"][0]["top"], 20)})  # one 20px line

    def test_opening_define_shows_its_cards_models(self):
        for pane, r in self.rows.items():
            with self.subTest(pane=pane):
                self.assertEqual(r["opened"], {"expanded": "true", "models": ["gpt-6.1", "claude-opus-5-5"]})


# `?scene=retry-3`'s running Build row with the longest approved counts line: whether its sentence is in view (else the
# compact form is, one box height above it), the compact form's width, and the line's box beside its row's name.
COUNTS_JS = r"""(() => {
  const line = document.querySelector('.fc2-sp-stage[data-stage="build"] .fc2-rc'), inner = line.firstElementChild, full = inner.firstElementChild;
  full.textContent = 'Restarted 4\u00d7 \u00b7 4 crashed \u00b7 3 waited for you';
  inner.dataset.short = '4 restarts \u00b7 4 crashes \u00b7 3 waits';
  const box = line.getBoundingClientRect(), f = full.getBoundingClientRect(), short = getComputedStyle(inner, '::after');
  return { sentence: f.top === box.top && f.right <= box.right, compact: parseFloat(short.top) === 0,
    fits: parseFloat(short.width) < box.width, height: box.height, aligned: box.left === line.parentElement.querySelector('.fc2-ln-name').getBoundingClientRect().left };
})()"""


class TestCountsLineInChromium(unittest.TestCase):
    """The counts line is one 16 px line: its sentence where that fits, else the whole compact form."""

    def test_quiet_run_history_the_sentence_shows_where_it_fits_and_compacts_at_260_px(self):
        def run(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
            out = {}
            for pane in (260, 320, 560):
                page.goto(f"{base}/__harness/sidebar.html?scene=retry-3&pane={pane}")
                out[pane] = page.evaluate(COUNTS_JS)
            return out

        for pane, r in _probe("real", run).items():
            with self.subTest(pane=pane):
                self.assertEqual(r, {"sentence": pane > 260, "compact": pane == 260, "fits": True, "height": 16, "aligned": True})


# `?scene=ci-freshness`' Unit with its served checks taken from `window.__checks`; `__poll(checks)` serves the next poll
# to the mounted page and reads its check rows (the Inspector's list or the open rail detail's) and repro commands.
POLLED_CHECKS_JS = r"""(() => {
  const base = window.__fcV2Scene;
  window.__fcV2Scene = (route, query) => {
    const served = base(route, query);
    if (!window.__checks || !served?.units?.[0]?.stage_flow) return served;
    const status = window.__checks.some(c => c.state === 'running') ? 'running' : 'fail';
    return { ...served, units: served.units.map(u => ({ ...u, checks: window.__checks,
      stage_flow: u.stage_flow.map(s => (s.stage === 'mechanical_verification' ? { ...s, status } : s)) })) };
  };
  window.__poll = async checks => {
    window.__checks = checks;
    window.__fcMock.__version++;
    (await import('react')).__rerender();
    await new Promise(r => setTimeout(r, 60));
    const row = document.querySelector('.fc2-sp-row[data-stage="mechanical_verification"][aria-expanded="false"]');
    if (row) { row.click(); await new Promise(r => setTimeout(r, 60)); }
    const list = document.querySelector('#fc2-stage-panel') ?? document.querySelector('.fc2-sp-peek[data-stage="mechanical_verification"]');
    return { rows: [...list.querySelectorAll('.fc2-check, .fc2-ck')].map(e => [e.dataset.name, e.dataset.state]),
      repro: [...list.querySelectorAll('.fc2-cmd code')].map(e => e.textContent) };
  };
})()"""
REDACTED = "[redacted]"
CHECK_PAGES = {
    "inspector": "dashboard.html?scene=ci-freshness&tab=work&ws=ws-ci&unit=pr%3A7&stage=mechanical_verification",
    "rail": "sidebar.html?scene=ci-freshness&pane=320",
}
Polls = list[list[tuple[str, str]]]


def _two_checks_settle(first: str, second: str, outcomes: tuple[str, str]) -> Polls:
    """An optional `docs` failure listed first while `first` runs; settled, the required checks lead. Polled again in each
    order, as a rerun is."""
    live = [("docs", "fail"), (first, "running"), (second, outcomes[1])]
    settled = [(first, outcomes[0]), (second, outcomes[1]), ("docs", "fail")]
    return [live, settled, settled, live, settled]


CHECK_POLLS: dict[str, Polls] = {
    "redacted pass": _two_checks_settle(REDACTED, REDACTED, ("pass", "pass")),
    "redacted fail": _two_checks_settle(REDACTED, REDACTED, ("fail", "fail")),
    "redacted mixed": _two_checks_settle(REDACTED, REDACTED, ("fail", "pass")),
    "distinct fail": _two_checks_settle("safe-1", "safe-2", ("fail", "fail")),
    "fresh mount": _two_checks_settle(REDACTED, REDACTED, ("fail", "fail"))[1:2],
}


class TestRepeatedCheckRowsInChromium(unittest.TestCase):
    """Checks that share one served name (`[redacted]`) stay one row each, in served order, as polls reorder them."""

    @classmethod
    def setUpClass(cls) -> None:
        def run(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
            out: dict[Any, Any] = {}
            for where, path in CHECK_PAGES.items():
                for case, polls in CHECK_POLLS.items():
                    page.goto(f"{base}/__harness/{path}")
                    page.evaluate(POLLED_CHECKS_JS)
                    out[(where, case)] = []
                    for poll in polls:
                        checks = [{"group": "harness", "name": name, "state": state, "url": None, "duration_seconds": None,
                                   "repro_command": f"run {i} {state}"} for i, (name, state) in enumerate(poll)]
                        out[(where, case)].append(page.evaluate(f"window.__poll({json.dumps(checks)})"))
            return out

        cls.seen = _probe("real", run)

    def test_every_poll_shows_exactly_the_served_rows_in_order(self):
        for (where, case), seen in self.seen.items():
            for i, poll in enumerate(CHECK_POLLS[case]):
                with self.subTest(where=where, case=case, poll=i):
                    # The rail lists only checks that are not green; the Inspector lists all of them.
                    shown = [(n, (name, state)) for n, (name, state) in enumerate(poll) if where == "inspector" or state != "pass"]
                    self.assertEqual(seen[i]["rows"], [list(row) for _, row in shown])
                    self.assertEqual(seen[i]["repro"], [f"run {n} {state}" for n, (_, state) in shown])


if __name__ == "__main__":
    unittest.main()
