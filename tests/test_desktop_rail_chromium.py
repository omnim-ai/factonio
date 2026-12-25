"""The Desktop rail laid out by headless Chromium with the host's real React reconciler. The pinned `Needs you` stack
sticks right under the dynamically sized top bar while the pane scrolls, is capped at half the pane with every action
still reachable inside it, and `Show unit` lands below the whole pinned area, at a narrow and a wide pane. Real key
presses: Escape closes an open stage's detail from its row or its detail, and a control Tab focuses inside the capped
stack stays in its visible box through a re-render, under both renderers. A live Define row is one line; its model shows
once the step is opened. Checks sharing one served name stay one row each across polls."""

from __future__ import annotations

import importlib.util
import json
import unittest
from collections.abc import Callable
from typing import Any

from tests._env import PLUGIN_ROOT

PANES = (260, 560)
HEIGHT = 550  # px: the reviewed short pane, so both stacks below sit in a scrolling rail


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


def _pinned_rows() -> dict[tuple[str, int], dict[str, Any]]:
    def run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
        rows: dict[tuple[str, int], dict[str, Any]] = {}
        for pane in PANES:
            # verify-failure serves one 78px card; the default sidebar serves three, past half the pane even shut.
            rows[("short", pane)] = mod.run_pinned(page, base, "verify-failure", pane, HEIGHT)
            rows[("oversized", pane)] = mod.run_pinned(page, base, "", pane, HEIGHT)
            rows[("oversized-open", pane)] = mod.run_pinned(page, base, "", pane, HEIGHT, grow=True)
        return rows

    return _probe("real", run)


class TestPinnedNeedsStackInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rows = _pinned_rows()

    def test_the_stack_sticks_right_under_the_top_bar_however_tall_the_bar_wraps(self):
        for (kind, pane), r in self.rows.items():
            with self.subTest(kind=kind, pane=pane):
                top, end = r["top"], r["end"]
                self.assertEqual((top["position"], top["rail"]["height"]), ("sticky", HEIGHT))
                self.assertGreater(end["scroll"], 0)  # the rail really scrolled under it
                self.assertEqual(end["head"], top["head"])
                self.assertEqual(end["needs"]["top"], end["head"]["bottom"])
                self.assertEqual(end["needs"]["height"], top["needs"]["height"])
        # The bar wraps taller at the narrow pane, and the stack's offset follows it.
        self.assertGreater(self.rows[("short", 260)]["end"]["head"]["height"], self.rows[("short", 560)]["end"]["head"]["height"])

    def test_a_short_stack_keeps_its_full_height_without_scrolling_inside(self):
        for pane in PANES:
            with self.subTest(pane=pane):
                r = self.rows[("short", pane)]
                self.assertLess(r["top"]["needs"]["height"], HEIGHT / 2)
                self.assertEqual(r["end"]["inner"][0], r["end"]["inner"][1])

    def test_an_oversized_stack_is_capped_at_half_the_pane_and_scrolls_inside_with_every_action_reachable(self):
        for kind in ("oversized", "oversized-open"):
            for pane in PANES:
                with self.subTest(kind=kind, pane=pane):
                    r = self.rows[(kind, pane)]
                    end, last = r["end"], r["last"]
                    self.assertLessEqual(end["needs"]["height"], HEIGHT / 2 + 0.5)
                    self.assertGreater(end["inner"][0], end["inner"][1])
                    self.assertGreaterEqual(end["rail"]["bottom"] - end["needs"]["bottom"], HEIGHT / 4)  # workstreams stay usable
                    self.assertTrue(last["focused"])
                    self.assertGreaterEqual(last["box"]["top"], last["needs"]["top"])
                    self.assertLessEqual(last["box"]["bottom"], last["needs"]["bottom"])

    def test_show_unit_lands_the_focused_unit_below_the_pinned_area(self):
        for kind in ("oversized", "oversized-open"):
            for pane in PANES:
                with self.subTest(kind=kind, pane=pane):
                    shown = self.rows[(kind, pane)]["shown"]
                    self.assertIsNotNone(shown)
                    self.assertEqual(shown["action"], "toggle-unit")
                    self.assertGreaterEqual(shown["box"]["top"], shown["needs"]["bottom"])
                    self.assertLessEqual(shown["box"]["bottom"], shown["rail"]["bottom"])


# AI Verification rejected (open by default) and waiting (closed by default), at the reviewed narrow pane.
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


class TestCappedStackFocusInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rows = {react: _probe(react, lambda mod, page, base: {"rows": mod.run_stack_tab(page, base, 320, HEIGHT)})["rows"] for react in ("shim", "real")}

    def test_a_tab_focused_control_stays_inside_the_capped_stacks_visible_box_through_a_re_render(self):
        for react, rows in self.rows.items():
            with self.subTest(react=react):
                assert_capped_stack_traversal(self, rows)


def assert_capped_stack_traversal(test: unittest.TestCase, rows: list[dict[str, Any]]) -> None:
    test.assertGreaterEqual(len(rows), 10)  # every opened card's controls were traversed
    test.assertTrue(all(r["capped"] for r in rows))
    test.assertGreater(rows[-1]["scroll"], 0)  # the stack really scrolled inside itself
    hidden = [r["label"] for r in rows if not (r["inside"] and r["box"]["top"] >= r["needs"]["top"] - 0.5 and r["box"]["bottom"] <= r["needs"]["bottom"] + 0.5)]
    test.assertEqual(hidden, [])


# One scripted focus per Tab: "out" (a control outside the stack), "body" (focus dropped to the page) or a stack control
# (index, count, scroll[, still inside once settled]).
Step = str | tuple[Any, ...]


class _ScriptedPage:
    """Stands in for `CdpPipe` under `run_stack_tab`: each Tab moves focus to the script's next step, then "out"."""

    def __init__(self, mod: Any, script: list[Step]) -> None:
        self.mod, self.script, self.tabs = mod, script, 0

    def _step(self) -> Step:
        return self.script[self.tabs - 1] if 0 < self.tabs <= len(self.script) else "out"

    def send(self, method: str, params: Any = None) -> dict[str, Any]:
        return {}

    def goto(self, url: str) -> None:
        pass

    def press(self, name: str, settle_ms: int = 150) -> None:
        assert name == "Tab"
        self.tabs += 1

    def focus(self) -> dict[str, Any]:
        return {"tag": "BODY" if self._step() == "body" else "BUTTON"}

    def evaluate(self, expr: str) -> Any:
        step = self._step()
        if expr != self.mod.STACK_TAB_JS or isinstance(step, str):
            return None
        index, count, scroll, *settled = step
        row = {"label": f"control {index}", "inside": True, "box": {"top": 40, "bottom": 60}, "needs": {"top": 20, "bottom": 200},
               "scroll": scroll, "capped": True, "index": index, "count": count}
        return [row, {**row, "inside": settled[0] if settled else True}]


def _pass(count: int, scroll: int = 40, start: int = 0, stop: int | None = None) -> list[Step]:
    """Tabs to stack controls `start`..`stop` of `count`, each scrolled `scroll` px further than the one before."""
    return [(i, count, i * scroll) for i in range(start, count if stop is None else stop)]


class TestCappedStackTraversalProbe(unittest.TestCase):
    """`run_stack_tab` keeps exactly one Tab pass through the stack, whatever focus does after it, and fails clearly
    rather than measuring a broken one."""

    COUNT = 7  # controls in the scripted stack

    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _focus_module()

    def run_script(self, script: list[Step], limit: int = 60) -> list[dict[str, Any]]:
        return list(self.mod.run_stack_tab(_ScriptedPage(self.mod, script), "http://probe", 320, HEIGHT, limit=limit))

    def test_a_focus_drop_and_re_entry_after_the_exit_leave_the_one_traversal_intact(self):
        # A clock tick after the exit drops focus to the page; further Tabs re-enter the stack from the top, unscrolled.
        script = ["out", "out", *_pass(self.COUNT), "out", "out", "body", "out", *_pass(self.COUNT, scroll=0, stop=3)]
        rows = self.run_script(script)
        assert_capped_stack_traversal(self, rows)
        self.assertEqual([r["label"] for r in rows[::2]], [f"control {i}" for i in range(self.COUNT)])

    def test_a_broken_traversal_fails_clearly(self):
        n = self.COUNT
        cases = {
            "never entered": (["out"] * 70, 60),
            "never left": (["out", *_pass(n)], 1 + n),
            "after 3 of its 7 controls": (["out", *_pass(n, stop=3), "out"], 60),
            "expected Needs you control 2, focus went to 3": (["out", *_pass(n, stop=2), (3, n, 120)], 60),
            "expected Needs you control 3, focus went to 0": (["out", *_pass(n, stop=3), (0, n, 0)], 60),
            "settled inside the stack: False": (["out", *_pass(n, stop=2), (2, n, 80, False)], 60),
            "focus dropped to the page after 4": (["out", *_pass(n, stop=4), "body"], 60),
        }
        for message, (script, limit) in cases.items():
            with self.subTest(message), self.assertRaisesRegex(self.mod.StackTabError, message):
                self.run_script(script, limit)

    def test_an_unscrolled_uncapped_short_or_hidden_pass_still_fails_the_traversal_assertions(self):
        whole = self.run_script(["out", *_pass(self.COUNT)])
        broken = {
            "unscrolled": self.run_script(["out", *_pass(self.COUNT, scroll=0)]),
            "uncapped": [{**r, "capped": False} if i == 3 else r for i, r in enumerate(whole)],
            "short": self.run_script(["out", *_pass(4)]),
            "hidden": [{**r, "box": {"top": 0, "bottom": 18}} if i == 5 else r for i, r in enumerate(whole)],
        }
        assert_capped_stack_traversal(self, whole)
        for kind, rows in broken.items():
            with self.subTest(kind), self.assertRaises(AssertionError):
                assert_capped_stack_traversal(self, rows)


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
