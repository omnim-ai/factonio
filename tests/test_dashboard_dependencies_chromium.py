"""The dashboard Work tab's Unit dependencies in headless Chromium, under the capture shim and the host's real React: every
`?scene=dependencies*` scene at 1024 and 1440 px in light and dark has zero horizontal overflow, readable new text
(contrast at least 4.5:1, nothing clipped) and new controls at least 24 by 24 px. Real key presses: Tab reaches a
Depends-on chip with visible focus, and Enter or Space focuses its plan row in view without navigating or fetching.
The legacy scene renders today's list without a table or reason line. The opt-in ``&stack=1`` variant (dashboard and
sidebar, plan and no plan): each ``stack_parent`` reference and parent Unit link is a sibling of every other control,
wraps unclipped at 4.5:1 and 24 by 24 px, and the keyboard reaches both; the reference never navigates."""

from __future__ import annotations

import itertools
import json
import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

SCENES = ("dependencies", "dependencies-no-plan", "dependencies-stress", "dependencies-legacy")
WIDTHS = (1024, 1440)
WS = "omnim-ai-factonio-insights-performance-plots"

# The new text and controls of the Work tab (list rows and the selected Workstream's Units), measured as rendered.
MEASURE_JS = r"""(() => {
  const parse = c => { const n = c.match(/[\d.]+/g).map(Number); return c.startsWith('color(') ? [n[0] * 255, n[1] * 255, n[2] * 255, n[3] ?? 1] : [n[0], n[1], n[2], n[3] ?? 1]; };
  const over = (top, under) => top.slice(0, 3).map((v, i) => v * top[3] + under[i] * (1 - top[3])).concat(1);
  const backdrop = el => { const layers = []; for (let e = el; e; e = e.parentElement) layers.push(parse(getComputedStyle(e).backgroundColor));
    return layers.reverse().reduce((under, top) => over(top, under), [255, 255, 255, 1]); };
  const lum = c => { const [r, g, b] = c.slice(0, 3).map(v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const ratio = el => { const bg = backdrop(el), fg = over(parse(getComputedStyle(el).color), bg); const [a, b] = [lum(fg), lum(bg)].sort((x, y) => y - x); return (a + 0.05) / (b + 0.05); };
  const work = [...document.querySelectorAll('.fc2-work-list, .fc2-work-detail')];
  const all = sel => work.flatMap(r => [...r.querySelectorAll(sel)]);
  const text = all('.fc2-unit-reason, .fc2-unit-ref, .fc2-deps th, .fc2-dep-num, .fc2-dep-open, .fc2-dep-plain, .fc2-dep-state, .fc2-dep-none, .fc2-dep-chip, .fc2-dep-outside');
  const controls = all('.fc2-dep-chip, .fc2-dep-open, .fc2-deps [data-action="open-change"]');
  const box = el => el.getBoundingClientRect();
  return {
    overflow: document.body.dataset.qaOverflow ?? null,
    scroll_x: document.documentElement.scrollWidth > document.documentElement.clientWidth,
    table: document.querySelectorAll('.fc2-work-detail .fc2-deps').length, rows: all('.fc2-dep-row').length,
    outside: all('.fc2-dep-outside').map(e => e.textContent), reasons: all('.fc2-unit-reason').length,
    contrast: Math.min(99, ...text.map(ratio)), low: text.filter(e => ratio(e) < 4.5).map(e => `${e.className}:${ratio(e).toFixed(2)}`),
    changes: all('.fc2-deps [data-action="open-change"]').map(e => [e.textContent, Number(ratio(e).toFixed(2))]),
    small: controls.filter(e => box(e).width < 24 || box(e).height < 24).map(e => `${e.className}:${box(e).width}x${box(e).height}`),
    short: controls.filter(e => e.dataset.action !== 'focus-dep' && e.textContent.length <= 2).map(e => [e.dataset.action, e.textContent, box(e).width, box(e).height]),
    clipped: all('.fc2-deps td, .fc2-deps td *, .fc2-unit-reason, .fc2-unit-reason *').filter(e => e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1).map(e => e.className || e.tagName),
    outside_table: all('.fc2-deps').filter(t => box(t).right > box(t.closest('.fc2-work-detail')).right + 0.5).length,
  };
})()"""

# The stack_parent links of either surface (open every inline `Queued — why?` first), measured as rendered.
STACK_JS = MEASURE_JS.split("  const work =")[0] + r"""  for (const w of document.querySelectorAll('[data-action="why"]:not([aria-expanded="true"])')) w.click();  // a plan: opens Dependencies
  return new Promise(done => setTimeout(() => {
    const box = el => el.getBoundingClientRect();
    const host = el => el.closest('.fc2-unit-reason, .fc2-dep');
    const links = [...document.querySelectorAll('[data-action="open-parent-change"]')].filter(l => box(l).width > 0);  // rendered only
    // A parent Unit link: the rail's next sibling of the sentence (`on` is empty), the list's link in its reason line.
    const unitOf = l => { const p = l.closest('.fc2-dep-why'); const n = p?.nextElementSibling;
      return p ? (n?.dataset.action === 'go-unit' ? [n] : []) : [...host(l).querySelectorAll('[data-action="go-unit"]')]; };
    const units = links.flatMap(unitOf);
    const said = l => { const t = (l.closest('.fc2-dep-why, .fc2-unit-reason') ?? l.parentElement).textContent.trim(); return t.slice(0, t.indexOf('yet.') + 4); };
    const row = el => [el.dataset.action, el.textContent.trim(), Math.min(box(el).width, box(el).height) >= 24, Number(ratio(el).toFixed(2)) >= 4.5,
      !!el.parentElement.closest('button'), host(el).scrollWidth <= host(el).clientWidth + 1];
    done({ overflow: document.body.dataset.qaOverflow ?? null, scroll_x: document.documentElement.scrollWidth > document.documentElement.clientWidth,
      sentences: [...new Set(links.map(said))].sort(), links: links.map(row), units: units.map(row),
      stale: document.body.textContent.includes('#567') });  // Insights 2's parent outside this Workstream: never shown
  }, 200));
})()"""
STACK_SENTENCE = "Its Build passed. It's stacked on #{}, which hasn't landed yet."
STACK_PAGES = {f"{page} {scene}": f"/__harness/{page}.html?scene={scene}&stack=1" + ("&pane=260" if page == "sidebar" else "")
               for page in ("dashboard", "sidebar") for scene in ("dependencies", "dependencies-no-plan")}

# Focus row 4's Change link, Tab to its first chip, then activate it (`key`).
CHIP_JS = r"""(() => { document.querySelector('.fc2-dep-row[data-dep="4"] [data-action="open-change"]').focus(); window.__fcProbeHref = location.href; })()"""
ROW_JS = r"""(() => { const a = document.activeElement, r = a.getBoundingClientRect();
  return { id: a.id, tag: a.tagName, href_same: location.href === window.__fcProbeHref, in_view: r.top >= 0 && r.bottom <= innerHeight,
    outline: getComputedStyle(a).outlineStyle }; })()"""


def _measure(page: Any, base: str, paths: dict[str, str], probe: str, prefix: str = "") -> dict[str, Any]:
    """``probe`` on every page of ``paths`` (name -> harness path with a query) at each width and theme."""
    out: dict[str, Any] = {}
    for (name, path), width, theme in itertools.product(paths.items(), WIDTHS, ("dark", "light")):
        page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": 1100, "deviceScaleFactor": 1, "mobile": False})
        page.goto(f"{base}{path}&theme={theme}")
        page.settle(300)
        out[f"{prefix}{name} {width} {theme}"] = page.evaluate(probe)
    return out


def _run(mod: Any, page: Any, base: str) -> dict[str, Any]:
    out = _measure(page, base, {scene: f"/__harness/dashboard.html?scene={scene}" for scene in SCENES}, MEASURE_JS)
    page.send("Emulation.setDeviceMetricsOverride", {"width": 1024, "height": 500, "deviceScaleFactor": 1, "mobile": False})
    for key in ("Enter", "Space"):
        page.goto(f"{base}/__harness/dashboard.html?scene=dependencies")
        page.settle(300)
        page.evaluate(CHIP_JS)
        page.press("Tab")
        chip = page.focus()
        page.evaluate("window.scrollTo(0, 0); document.querySelectorAll('*').forEach(e => { e.scrollTop = 0; })")
        page.press(key, 300)
        out[f"chip {key}"] = {"chip": chip, "row": page.evaluate(ROW_JS), "after": page.focus()}
    out.update(_measure(page, base, STACK_PAGES, STACK_JS, "stack "))
    page.goto(f"{base}/__harness/dashboard.html?scene=dependencies&stack=1")
    page.settle(300)
    page.evaluate("""(() => { document.querySelector('.fc2-work-detail .fc2-dep-row[data-unit="pr:571"] [data-action="open-unit"]').focus();
      window.__fcProbeHref = location.href; })()""")
    keys: list[Any] = []
    for key in ("Tab", "Enter", "Tab"):
        page.press(key, 300)
        keys.append({**page.focus(), "href_same": page.evaluate("location.href === window.__fcProbeHref")})
    page.press("Enter", 300)
    keys.append({"href": page.evaluate("location.href")})
    out["stack keys"] = keys
    return out


class TestWorkDependenciesInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.runs = {react: _probe(react, _run) for react in ("shim", "real")}
        cls.rows = {f"{react} {name}": r for react, rows in cls.runs.items() for name, r in rows.items()}

    def test_every_scene_fits_without_horizontal_overflow_or_clipped_text(self):
        for name, r in self.rows.items():
            if " chip " in name or " stack " in name:
                continue
            with self.subTest(scene=name):
                self.assertEqual((r["overflow"], r["scroll_x"], r["clipped"], r["outside_table"]), ("", False, [], 0), json.dumps(r))

    def test_new_text_reads_at_4_5_to_1_and_new_controls_are_24_px(self):
        for name, r in self.rows.items():
            if " chip " in name or " stack " in name or " dependencies-legacy " in name:
                continue
            with self.subTest(scene=name):
                self.assertEqual((r["low"], r["small"]), ([], []))
                self.assertGreaterEqual(r["contrast"], 4.5)

    def test_plan_table_change_links_read_at_4_5_to_1_in_both_themes(self):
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
            got = {s: tuple(rows[f"{s} {width} {theme}"][k] for k in ("table", "rows", "outside", "reasons")) for s in SCENES}
            with self.subTest(react=react, width=width, theme=theme):
                # Reasons: the detail and the list each show every served one (2 Queued Units; 5 under stress).
                self.assertEqual(got, {"dependencies": (1, 5, ["Outside the plan"], 4), "dependencies-no-plan": (0, 0, [], 4),
                                       "dependencies-stress": (1, 12, ["Outside the plan"], 10), "dependencies-legacy": (0, 0, [], 0)})

    def test_tab_reaches_a_chip_with_visible_focus_and_enter_or_space_focuses_its_row_without_navigating(self):
        for react, key in itertools.product(self.runs, ("Enter", "Space")):
            with self.subTest(react=react, key=key):
                r = self.runs[react][f"chip {key}"]
                self.assertEqual((r["chip"]["action"], r["chip"]["label"], r["chip"]["focus_visible"]), ("focus-dep", "Go to Unit 2", True))
                self.assertNotEqual(r["chip"]["outline"].split()[0], "none")
                self.assertEqual(r["row"], {"id": f"fc2-dep-{WS}-2", "tag": "TR", "href_same": True, "in_view": True, "outline": "solid"})
                self.assertEqual(r["after"]["rest_calls"], r["chip"]["rest_calls"])  # no fetch on dependency navigation

    def test_stack_parent_links_wrap_read_and_never_nest_on_both_surfaces(self):
        ok = [True, True, False, True]  # >= 24 px, >= 4.5:1, inside no button, its line unclipped
        for react, name in itertools.product(self.runs, (f"{p} {w} {t}" for p in STACK_PAGES for w in WIDTHS for t in ("dark", "light"))):
            r = self.runs[react][f"stack {name}"]
            with self.subTest(react=react, page=name):
                self.assertEqual((r["overflow"] or "", r["scroll_x"]), ("", False), json.dumps(r))
                # Only the #568 child is stacked (its parent Unit served here); Insights 2's parent #567 is outside
                # this Workstream, so no #567 sentence or link renders anywhere.
                self.assertEqual(r["sentences"], [STACK_SENTENCE.format(568)], json.dumps(r))
                self.assertEqual({x[1] for x in r["links"]}, {"#568"}, json.dumps(r))
                self.assertFalse(r["stale"], json.dumps(r))
                self.assertEqual({x[1] for x in r["units"]}, {"Insights 2: performance summary API" if name.startswith("dashboard")
                                                              else "Insights 2: performance summary API (stacked on #556)"}, json.dumps(r))
                self.assertEqual([x[2:] for x in r["links"] + r["units"]], [ok] * (len(r["links"]) + len(r["units"])), json.dumps(r))

    def test_stack_parent_keyboard_reaches_the_change_then_the_unit_and_only_the_unit_navigates(self):
        for react in self.runs:
            change, pressed, unit, went = self.runs[react]["stack keys"]
            with self.subTest(react=react):
                self.assertEqual((change["action"], change["label"], change["focus_visible"], change["href_same"]), ("open-parent-change", "#568", True, True))
                self.assertEqual((pressed["action"], pressed["href_same"], pressed["rest_calls"]), ("open-parent-change", True, change["rest_calls"]))
                self.assertEqual((unit["action"], unit["label"], unit["focus_visible"]), ("go-unit", "Insights 2: performance summary API", True))
                self.assertIn("unit=pr%3A568", went["href"])


if __name__ == "__main__":
    unittest.main()
