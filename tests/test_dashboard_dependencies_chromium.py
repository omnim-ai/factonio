"""The dashboard Work tab's Unit dependencies in headless Chromium, under the capture shim and the host's real React: every
`?scene=dependencies*` scene at 1024 and 1440 px in light and dark has zero horizontal overflow, readable new text
(contrast at least 4.5:1, nothing clipped) and new controls at least 24 by 24 px. Real key presses: Tab reaches a
Depends-on chip with visible focus, and Enter or Space focuses its plan row in view without navigating or fetching.
A stacked reason's link is a separate Tab stop beside its row's own button, which still covers the rest of the row.
Refreshes that change a focused row's reason under real React keep that very button focused and the whole row clickable.
The detail lists the Units in the served `work_view` order, each with its plan number and chips; the legacy scene, whose
backend serves no `work_view`, renders the earlier detail without a table or reason line."""

from __future__ import annotations

import itertools
import json
import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

SCENES = ("dependencies", "dependencies-no-plan", "dependencies-stress", "dependencies-legacy", "dependencies-stacked",
          "dependencies-stacked-no-plan")
WIDTHS = (1024, 1440)
WS = "omnim-ai-factonio-insights-performance-plots"

# The new text and controls of the Work tab's All view (`status=all`: list rows and the selected Workstream's Units), measured as rendered.
MEASURE_JS = r"""(() => {
  const parse = c => { const n = c.match(/[\d.]+/g).map(Number); return c.startsWith('color(') ? [n[0] * 255, n[1] * 255, n[2] * 255, n[3] ?? 1] : [n[0], n[1], n[2], n[3] ?? 1]; };
  const over = (top, under) => top.slice(0, 3).map((v, i) => v * top[3] + under[i] * (1 - top[3])).concat(1);
  const backdrop = el => { const layers = []; for (let e = el; e; e = e.parentElement) layers.push(parse(getComputedStyle(e).backgroundColor));
    return layers.reverse().reduce((under, top) => over(top, under), [255, 255, 255, 1]); };
  const lum = c => { const [r, g, b] = c.slice(0, 3).map(v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const ratio = el => { const bg = backdrop(el), fg = over(parse(getComputedStyle(el).color), bg); const [a, b] = [lum(fg), lum(bg)].sort((x, y) => y - x); return (a + 0.05) / (b + 0.05); };
  const work = [...document.querySelectorAll('.fc2-work-list, .fc2-work-detail')];
  const all = sel => work.flatMap(r => [...r.querySelectorAll(sel)]);
  const text = all('.fc2-unit-reason, .fc2-unit-ref, .fc2-parent-ref, .fc2-wunit-open, .fc2-wunit-plain, .fc2-wunit-sub, .fc2-wunit-deps, .fc2-dep-chip');
  const shown = all('.fc2-parent-ref').filter(e => e.getClientRects().length > 0); // the list pane is hidden at 1024 px
  const controls = [...shown, ...all('.fc2-dep-chip, .fc2-wunit-open, .fc2-wunit [data-action="open-change"]')];
  const box = el => (el.matches('.fc2-wunit-open') ? el.closest('.fc2-wunit') : el).getBoundingClientRect(); // its button covers the row
  return {
    overflow: document.body.dataset.qaOverflow ?? null,
    scroll_x: document.documentElement.scrollWidth > document.documentElement.clientWidth,
    planned: all('.fc2-wunit[data-dep]').length, rows: all('.fc2-wunit').length,
    outside: all('.fc2-wunit-sub').filter(e => e.textContent.endsWith('Outside the plan')).length, reasons: all('.fc2-unit-reason').length,
    parents: all('.fc2-parent-ref').map(e => [e.textContent, e.href, e.closest('button') === null]),
    shown_parents: shown.length,
    contrast: Math.min(99, ...text.map(ratio)), low: text.filter(e => ratio(e) < 4.5).map(e => `${e.className}:${ratio(e).toFixed(2)}`),
    changes: all('.fc2-wunit [data-action="open-change"]').map(e => [e.textContent, Number(ratio(e).toFixed(2))]),
    small: controls.filter(e => box(e).width < 24 || box(e).height < 24).map(e => `${e.className}:${box(e).width}x${box(e).height}`),
    short: controls.filter(e => e.dataset.action !== 'focus-dep' && e.textContent.length <= 2).map(e => [e.dataset.action, e.textContent, box(e).width, box(e).height]),
    clipped: all('.fc2-wunit, .fc2-wunit *, .fc2-unit-reason, .fc2-unit-reason *').filter(e => e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1).map(e => e.className || e.tagName),
    outside_pane: all('.fc2-wunit').filter(t => box(t).right > box(t.closest('.fc2-work-detail')).right + 0.5).length,
  };
})()"""

# Focus row 4's title, Tab to its first chip, then activate it (`key`).
OPEN_DONE_JS = "document.querySelector('.fc2-work-detail [data-section=done-units] .fc2-disc-btn[aria-expanded=false]')?.click()"
CHIP_JS = r"""(() => { document.querySelector('.fc2-dep-row[data-dep="4"] [data-action="open-unit"]').focus(); window.__fcProbeHref = location.href; })()"""
ROW_JS = r"""(() => { const a = document.activeElement, r = a.getBoundingClientRect();
  return { id: a.id, tag: a.tagName, href_same: location.href === window.__fcProbeHref, in_view: r.top >= 0 && r.bottom <= innerHeight,
    outline: getComputedStyle(a).outlineStyle }; })()"""

# What a click lands on at each spot of the first stacked list row: its spine, state words, reason text and link.
HITS_JS = r"""(() => { const row = document.querySelector('.fc2-work-list .fc2-unit-row--link'); row.scrollIntoView({ block: 'center' });
  const at = (x, y) => document.elementFromPoint(x, y)?.closest('[data-action]')?.dataset.action ?? null;
  const mid = el => { const r = el.getBoundingClientRect(); return at(r.left + r.width / 2, r.top + r.height / 2); };
  const why = row.querySelector('.fc2-unit-reason').getBoundingClientRect();
  row.querySelector('[data-action="open-unit"]').focus();
  return { spine: mid(row.querySelector('.fc2-spine')), state: mid(row.querySelector('.fc2-unit-state')), reason: at(why.left + 4, why.top + 8),
    link: mid(row.querySelector('.fc2-parent-ref')) }; })()"""


# One served Unit of the list whose `queue_reason` each refresh replaces; its button is focused once, before the first.
UNIT = "pr:571"
VERIFY = "Its Build passed. Verify hasn't started yet."
STACKED = "Its Build passed. It's stacked on #568, which hasn't landed yet."
URL = "https://github.com/omnim-ai/factonio/pull/568"
LINKED = {"kind": "stack_parent", "sentence": STACKED, "on": [], "parent": {"ref": "#568", "url": URL, "unit_key": None}}
ORDINARY = {"kind": "verify_not_started", "sentence": VERIFY, "on": [], "parent": None}
UNUSABLE = (None, {}, {"ref": "#568", "url": "http://forge.example/pull/568"}, {"ref": "#568", "url": "javascript:alert(1)"},
            {"ref": "#568", "url": "https://user:pw@forge.example/pull/568"}, {"ref": "#568"}, {"ref": 568, "url": URL}, {"ref": "", "url": URL},
            {"ref": "x#568", "url": URL}, {"ref": "#568x", "url": URL}, {"ref": "#56", "url": URL}, {"ref": "#569", "url": URL},
            {"ref": "stacked", "url": URL})
REFRESHES: tuple[Any, ...] = (ORDINARY, LINKED, ORDINARY, LINKED, None, LINKED, *({**LINKED, "parent": p} for p in UNUSABLE), LINKED)
WATCH_JS = r"""(() => { const answer = window.__fcV2Scene;
  const served = v => Array.isArray(v) ? v.map(served) : v === null || typeof v !== 'object' ? v
    : { ...Object.fromEntries(Object.entries(v).map(([k, x]) => [k, served(x)])), ...(v.key === '__UNIT__' && 'queue_reason' in v ? { queue_reason: window.__reason } : {}) };
  window.__fcV2Scene = (route, query) => served(answer(route, query));
  window.__row = () => document.querySelector('.fc2-work-list .fc2-unit[data-unit="__UNIT__"]');
  window.__button = window.__row().querySelector('[data-action="open-unit"]'); window.__button.focus(); })()""".replace("__UNIT__", UNIT)
ROW_STATE_JS = r"""(() => { const row = window.__row(), a = document.activeElement; row.scrollIntoView({ block: 'center' });
  const hit = (x, y) => document.elementFromPoint(x, y)?.closest('[data-action]');
  const mid = el => { const r = el.getBoundingClientRect(); return hit(r.left + r.width / 2, r.top + r.height / 2); };
  const why = row.querySelector('.fc2-unit-reason'), link = row.querySelector('.fc2-parent-ref'), box = row.getBoundingClientRect(), w = why?.getBoundingClientRect();
  const spots = [mid(row.querySelector('.fc2-spine')), mid(row.querySelector('.fc2-unit-state')), hit(box.left + 2, box.bottom - 2), hit(box.right - 2, box.top + 3),
    ...(w ? [hit(w.left + 4, w.top + 8)] : [])];
  return { same: window.__button.isConnected && row.querySelector('[data-action="open-unit"]') === window.__button && a === window.__button,
    ring: getComputedStyle(a, '::after').outlineStyle, reason: why ? why.textContent : null, links: row.querySelectorAll('a').length,
    row_opens: spots.every(s => s === window.__button), link_opens: link ? mid(link) === link : null }; })()"""


# The Unit rows of All are what a backend without `/v2/work/all` still shows; the detail pane is the same on both.
OLDER_JS = "globalThis.__fcRestFault = path => path.startsWith('/v2/work/all') ? Promise.reject({ status: 404, body: { detail: { code: 'not_found', message: 'Not Found' } } }) : undefined"


def _older(page: Any) -> None:
    page.send("Page.enable")
    page.send("Page.addScriptToEvaluateOnNewDocument", {"source": OLDER_JS})


def _refresh(mod: Any, page: Any, base: str) -> dict[str, Any]:
    _older(page)
    page.goto(f"{base}/__harness/dashboard.html?scene=dependencies-stacked-no-plan&status=all")
    page.settle(300)
    page.evaluate(WATCH_JS)
    steps = []
    for reason in REFRESHES:
        page.evaluate(f"window.__reason = {json.dumps(reason)}")
        page.evaluate(mod.REFRESH_JS)
        steps.append(page.evaluate(ROW_STATE_JS))
    page.press("Tab")
    out: dict[str, Any] = {"steps": steps, "tab": page.evaluate("document.activeElement === window.__row().querySelector('.fc2-parent-ref')"), "opened": {}}
    for key in ("Enter", "Space"):
        page.evaluate("window.__fcMock.lastNav = null; window.__button.focus()")
        page.press(key, 300)
        out["opened"][key] = page.evaluate("[window.__fcMock.lastNav, window.__button.isConnected && window.__button.getAttribute('aria-current')]")
    return out


def _run(mod: Any, page: Any, base: str) -> dict[str, Any]:
    _older(page)
    out: dict[str, Any] = {}
    for scene in SCENES:
        for width in WIDTHS:
            for theme in ("dark", "light"):
                page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": 1100, "deviceScaleFactor": 1, "mobile": False})
                page.goto(f"{base}/__harness/dashboard.html?scene={scene}&status=all&theme={theme}")
                page.settle(300)
                page.evaluate(OPEN_DONE_JS)
                page.settle(100)
                out[f"{scene} {width} {theme}"] = page.evaluate(MEASURE_JS)
    page.goto(f"{base}/__harness/dashboard.html?scene=dependencies-stacked-no-plan&status=all")
    page.settle(300)
    hits = page.evaluate(HITS_JS)
    page.press("Tab")
    out["chip link"] = {"hits": hits, "focus": page.focus()}
    page.send("Emulation.setDeviceMetricsOverride", {"width": 1024, "height": 500, "deviceScaleFactor": 1, "mobile": False})
    for key in ("Enter", "Space"):
        page.goto(f"{base}/__harness/dashboard.html?scene=dependencies&status=all")
        page.settle(300)
        page.evaluate(CHIP_JS)
        page.press("Tab")
        chip = page.focus()
        page.evaluate("window.scrollTo(0, 0); document.querySelectorAll('*').forEach(e => { e.scrollTop = 0; })")
        page.press(key, 300)
        out[f"chip {key}"] = {"chip": chip, "row": page.evaluate(ROW_JS), "after": page.focus()}
    return out


class TestWorkDependenciesInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.runs = {react: _probe(react, _run) for react in ("shim", "real")}
        cls.rows = {f"{react} {name}": r for react, rows in cls.runs.items() for name, r in rows.items()}

    def test_every_scene_fits_without_horizontal_overflow_or_clipped_text(self):
        for name, r in self.rows.items():
            if " chip " in name:
                continue
            with self.subTest(scene=name):
                self.assertEqual((r["overflow"], r["scroll_x"], r["clipped"], r["outside_pane"]), ("", False, [], 0), json.dumps(r))

    def test_new_text_reads_at_4_5_to_1_and_new_controls_are_24_px(self):
        for name, r in self.rows.items():
            if " chip " in name or " dependencies-legacy " in name:
                continue
            with self.subTest(scene=name):
                self.assertEqual((r["low"], r["small"]), ([], []))
                self.assertGreaterEqual(r["contrast"], 4.5)

    def test_plan_row_change_links_read_at_4_5_to_1_in_both_themes(self):
        for (react, rows), scene, width, theme in itertools.product(self.runs.items(), ("dependencies", "dependencies-stress"), WIDTHS, ("dark", "light")):
            changes = rows[f"{scene} {width} {theme}"]["changes"]
            with self.subTest(react=react, scene=scene, width=width, theme=theme):
                self.assertTrue(changes)
                self.assertEqual([c for c in changes if c[1] < 4.5], [], json.dumps(changes))

    def test_one_character_title_and_one_digit_change_are_24_px_targets(self):
        for (react, rows), width, theme in itertools.product(self.runs.items(), WIDTHS, ("dark", "light")):
            short = rows[f"dependencies-stress {width} {theme}"]["short"]
            with self.subTest(react=react, width=width, theme=theme):
                self.assertEqual(sorted((a, t) for a, t, _, _ in short), [("open-change", "#3"), ("open-unit", "A")], json.dumps(short))
                for action, label, w, h in short:
                    self.assertGreaterEqual(min(w, h), 24, f"{action} {label}: {w}x{h}")

    def test_each_scene_renders_its_served_fields_only(self):
        for (react, rows), width, theme in itertools.product(self.runs.items(), WIDTHS, ("dark", "light")):
            got = {s: tuple(rows[f"{s} {width} {theme}"][k] for k in ("planned", "rows", "outside", "reasons")) for s in SCENES}
            with self.subTest(react=react, width=width, theme=theme):
                # Rows with a plan number, all rows, those outside the plan. Reasons: the detail and the list each show every
                # served one (2 Queued Units; 5 under stress).
                self.assertEqual(got, {"dependencies": (5, 6, 1, 4), "dependencies-no-plan": (0, 5, 0, 4), "dependencies-stress": (12, 14, 2, 10),
                                       "dependencies-legacy": (0, 0, 0, 0), "dependencies-stacked": (5, 6, 1, 6), "dependencies-stacked-no-plan": (0, 5, 0, 6)})

    def test_a_stacked_reason_links_only_its_reference_outside_every_button(self):
        for name, r in self.rows.items():
            if " chip " not in name:
                with self.subTest(scene=name):
                    link = ["#568", "https://github.com/omnim-ai/factonio/pull/568", True]
                    self.assertEqual(r["parents"], [link] * 4 if "-stacked" in name else [])
                    self.assertEqual(r["shown_parents"], (2 if " 1024 " in name else 4) if "-stacked" in name else 0)

    def test_a_linked_row_opens_its_unit_everywhere_but_on_the_link_which_is_the_next_tab_stop(self):
        for react, rows in self.runs.items():
            with self.subTest(react=react):
                r = rows["chip link"]
                self.assertEqual(r["hits"], {"spine": "open-unit", "state": "open-unit", "reason": "open-unit", "link": "open-parent"})
                self.assertEqual((r["focus"]["action"], r["focus"]["focus_visible"]), ("open-parent", True))

    def test_a_refresh_that_changes_the_reason_keeps_the_focused_button_and_the_whole_row_clickable(self):
        r = _probe("real", _refresh)
        for n, (reason, step) in enumerate(zip(REFRESHES, r["steps"], strict=True)):
            linked = reason is LINKED
            with self.subTest(refresh=n, reason=reason):
                self.assertEqual(step, {"same": True, "ring": "solid", "reason": reason and reason["sentence"], "links": int(linked),
                                        "row_opens": True, "link_opens": True if linked else None})
        self.assertTrue(r["tab"])  # the link is the next Tab stop
        for key, (nav, current) in r["opened"].items():
            with self.subTest(key=key):
                self.assertIn("unit=pr%3A571", nav or "")
                self.assertEqual(current, "true")

    def test_tab_reaches_a_chip_with_visible_focus_and_enter_or_space_focuses_its_row_without_navigating(self):
        for react, key in itertools.product(self.runs, ("Enter", "Space")):
            with self.subTest(react=react, key=key):
                r = self.runs[react][f"chip {key}"]
                self.assertEqual((r["chip"]["action"], r["chip"]["label"], r["chip"]["focus_visible"]), ("focus-dep", "Go to Unit 2", True))
                self.assertNotEqual(r["chip"]["outline"].split()[0], "none")
                self.assertEqual(r["row"], {"id": f"fc2-dep-{WS}-2", "tag": "LI", "href_same": True, "in_view": True, "outline": "solid"})
                self.assertEqual(r["after"]["rest_calls"], r["chip"]["rest_calls"])  # no fetch on dependency navigation


if __name__ == "__main__":
    unittest.main()
