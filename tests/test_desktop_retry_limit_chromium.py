"""A closed Unit's Retry assessment head line laid out by headless Chromium with the host's real React reconciler: one
18 px line in every served state at the 260, 320 and 560 px sidebar, light and dark. A label too long for the pane is
cut with an ellipsis; the line keeps the full `Retry assessment · {label}` as its text and its title. An open Unit's
folded stage row keeps its name and state on one 24 px line at 320 and 560 px and, with the reference two-line sentence,
adds 60 px before any extra content (the running amendment's Card row); at 260 px the state wraps under the name."""

from __future__ import annotations

import unittest
from typing import Any

from tests.test_desktop_rail_chromium import _probe

PANES = (260, 320, 560)
THEMES = ("light", "dark")
STATES = ("not_started", "assessment", "owner_decision", "build_allowed", "amendment", "stopped", "verify")

# The scene presses its live and needs-you Units open: close every Unit so each shows its head line.
CLOSE_UNITS_JS = r"""(() => { for (const b of document.querySelectorAll('[data-action="toggle-unit"][aria-expanded="true"]')) b.click(); })()"""

HEAD_LINES_JS = r"""(() => [...document.querySelectorAll('.fc2-rl[data-part="retry-limit"]')].map(p => {
  const text = p.lastElementChild;
  return { state: p.dataset.state, height: p.getBoundingClientRect().height, title: p.getAttribute('title'), full: p.textContent,
    lines: text === null ? null : Math.round(text.getBoundingClientRect().height / parseFloat(getComputedStyle(text).lineHeight)),
    cut: text !== null && text.scrollWidth > text.clientWidth + 0.5,
    overflow: p.getBoundingClientRect().right > p.closest('.fc2-rail, .hd-pane-mount').getBoundingClientRect().right + 0.5 };
}))()"""


# Per open Unit's folded Retry row: its heading, its chevron's offset from the row's top, the sentence's height, the extra
# content above the sentence, and how far the next stage (the Merge Gate) moves up once the row is removed.
STAGE_ROWS_JS = r"""(() => {
  const rows = [...document.querySelectorAll('.fc2-sp-stage[data-stage="retry_limit"][data-open="false"]')];
  const box = e => e.getBoundingClientRect();
  const seen = rows.map(li => {
    const hd = li.querySelector('.fc2-sp-hd'), live = li.querySelector('.fc2-sp-live'), say = li.querySelector('[data-part="retry-sentence"]');
    const next = li.nextElementSibling;
    return { state: li.querySelector('.fc2-spine-step').dataset.state, heading: box(hd).height,
      chevron: box(li.querySelector('.fc2-chev')).top - box(hd).top, sentence: box(say).height, extra: box(say).top - box(live).top,
      next: next.dataset.stage, list: li.parentElement, nextEl: next, before: box(next).top - box(li.parentElement).top };
  });
  rows.forEach(li => li.remove());
  return seen.map(({ list, nextEl, before, ...r }) => ({ ...r, added: before - (box(nextEl).top - box(list).top) }));
})()"""

DECIDED = ("owner_decision", "build_allowed", "amendment")


class TestRetryStageRowInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        def run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
            out: dict[Any, Any] = {}
            for theme in THEMES:
                for pane in PANES:
                    page.goto(f"{base}/__harness/sidebar.html?scene=retry-limit-all&pane={pane}&theme={theme}")
                    page.settle(200)
                    out[(theme, pane)] = {r["state"]: r for r in page.evaluate(STAGE_ROWS_JS)}
            return out

        cls.rows = _probe("real", run)

    def test_at_320px_the_folded_row_is_one_24px_line_adding_60px_with_its_two_line_sentence(self):
        for theme in THEMES:
            rows = self.rows[(theme, 320)]
            self.assertTrue(set(DECIDED) <= set(rows), rows)
            for state in DECIDED:
                with self.subTest(theme=theme, state=state):
                    r = rows[state]
                    self.assertEqual((r["next"], r["heading"], r["sentence"]), ("merge_gate", 24, 32))
                    self.assertEqual(r["added"] - r["extra"], 60)
            # The running amendment's Card row is the extra content; the others have none.
            self.assertEqual([rows[s]["extra"] > 0 for s in DECIDED], [False, False, True])

    def test_the_heading_is_one_line_at_560px_and_its_state_wraps_only_at_260px_under_a_first_line_chevron(self):
        for theme in THEMES:
            for state in DECIDED:
                with self.subTest(theme=theme, state=state):
                    self.assertEqual(self.rows[(theme, 560)][state]["heading"], 24)
                    narrow = self.rows[(theme, 260)][state]
                    self.assertEqual((narrow["heading"], narrow["chevron"]), (44, 7))


class TestRetryHeadLineInChromium(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        def run(mod: Any, page: Any, base: str) -> dict[Any, Any]:
            out: dict[Any, Any] = {}
            for theme in THEMES:
                for pane in PANES:
                    page.goto(f"{base}/__harness/sidebar.html?scene=retry-limit-all&pane={pane}&theme={theme}")
                    page.settle(200)
                    page.evaluate(CLOSE_UNITS_JS)
                    page.settle(200)
                    out[(theme, pane)] = page.evaluate(HEAD_LINES_JS)
            return out

        cls.rows = _probe("real", run)

    def test_every_state_is_one_18px_line_at_every_width_in_both_themes(self):
        for (theme, pane), lines in self.rows.items():
            with self.subTest(theme=theme, pane=pane):
                self.assertEqual(sorted(line["state"] for line in lines), sorted(STATES))
                got = [(line["state"], line["height"], line["lines"], line["overflow"]) for line in lines]
                self.assertEqual(got, [(line["state"], 18, 1, False) for line in lines])

    def test_a_cut_label_keeps_the_full_name_and_label_as_its_text_and_title(self):
        for (theme, pane), lines in self.rows.items():
            for line in lines:
                with self.subTest(theme=theme, pane=pane, state=line["state"]):
                    self.assertTrue(line["full"].startswith("Retry assessment \u00b7 "))
                    self.assertEqual(line["title"], line["full"])
        # The narrowest pane really cuts the longest labels (`You chose: a different approach`, the recommendation).
        self.assertTrue(any(line["cut"] for line in self.rows[("light", 260)]))


class TestRetryLimitSceneInboxLinks(unittest.TestCase):
    """Every Retry inbox item of every `retry-limit-<name>` scene opens the Unit of its own Case (#616)."""

    def test_the_owner_sees_why_one_more_build_is_missing_and_can_choose_an_amendment(self):
        def run(mod: Any, page: Any, base: str) -> dict[str, Any]:
            page.goto(f"{base}/__harness/dashboard.html?scene=retry-limit-disabled")
            return page.evaluate(r"""(async () => {
              const card = () => document.querySelector('.fc2-question');
              const wait = async check => {
                for (let i = 0; i < 100; ++i) { if (check()) return; await new Promise(r => setTimeout(r, 25)); }
                throw Error(document.body.innerText);
              };
              await wait(() => card()?.querySelector('[data-action="open-confirm"]'));
              const why = card().innerText;
              const buttons = [...card().querySelectorAll('[data-action="open-confirm"]')];
              const labels = buttons.map(b => b.textContent.trim());
              buttons[0].click();
              await wait(() => card()?.querySelector('textarea'));
              const form = card().innerText;
              card().querySelector('[data-action="confirm"]').click();
              await wait(() => document.body.innerText.includes('You chose a different approach.'));
              return { why, labels, form, result: document.body.innerText,
                posts: window.__harnessRequests.filter(r => r.path === '/v2/decide').map(r => r.body) };
            })()""")

        seen = _probe("real", run)
        self.assertIn("One more Build is not offered: the assessment lists no complete fix inventory.", seen["why"])
        self.assertEqual(seen["labels"], ["Try another approach", "Change the request", "Fix the check"])
        self.assertIn("Note (optional)", seen["form"])
        self.assertIn("You chose a different approach. No Build starts until its amendment is done.", seen["result"])
        self.assertEqual([body["option"] for body in seen["posts"]], ["different_approach"])

    def test_each_retry_item_names_a_unit_of_its_scene_in_the_same_case(self):
        from tests.test_desktop_plugin import _HAS_NODE, _shim_probe
        if not _HAS_NODE:
            self.skipTest("node is required for the capture fixtures")
        v2 = _shim_probe()["v2"]
        scenes = sorted({p.split(" ")[0] for p in v2 if p.startswith("retry-limit-")})
        self.assertIn("retry-limit-all", scenes)
        checked = 0
        for scene in scenes:
            units = {(p.rsplit("/", 1)[1], u["key"]): u for p, (model, payload) in v2.items()
                     if p.startswith(f"{scene} ") and model == "WorkstreamDetailResponse" for u in payload["units"]}
            for item in v2[f"{scene} /v2/inbox?scope=session"][1]["items"]:
                self.assertIn(item["kind"], ("decision", "retry_assessment"))
                unit = units.get((item["workstream"], item["unit_key"]))
                self.assertIsNotNone(unit, (scene, item["id"], item["unit_key"]))
                assert unit is not None
                if item["needs_you"]:  # Case 2: the owner decides on the Unit that needs this item
                    self.assertEqual(item["kind"], "decision")
                    self.assertEqual(unit["need"], {"item_id": item["id"], "kind": "decision"})
                    self.assertEqual(unit["retry_limit"]["state"], "owner_decision")
                    self.assertNotIn("decide", [a["kind"] for a in unit["actions"]])
                    options = item["intervention"]["options"]
                    self.assertEqual([o["id"] for o in options if o["recommended"]], [unit["retry_limit"]["assessment"]["outcome"]])
                    self.assertEqual([a["pins"]["option"] for a in item["actions"]], [o["id"] for o in options])
                    for action in item["actions"]:
                        self.assertEqual((action["kind"], action["endpoint"], action["enabled"]), ("decide", "/v2/decide", True))
                        self.assertEqual(set(action["pins"]), {"stream", "question", "option", "digest"})
                        self.assertEqual(action["pins"]["stream"], item["workstream"])
                else:  # Case 1: the running assessment's Unit
                    self.assertEqual((item["kind"], item["lane"], item["actions"]), ("retry_assessment", "handled", []))
                    self.assertEqual((unit["need"], unit["retry_limit"]["state"]), (None, "assessment"), (scene, item["unit_key"]))
                checked += 1
        self.assertEqual(checked, 6)


if __name__ == "__main__":
    unittest.main()
