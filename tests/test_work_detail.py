"""`work_view` of `GET /v2/workstreams/{workstream}` and the Work tab's detail: every started Unit and every inbox item once,
matched by served key; and, in Chromium, a Unit opened and left again with folds, scroll and focus as they were."""

from __future__ import annotations

import contextlib
import itertools
import json
import sqlite3
import unittest
from collections import Counter
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests.test_desktop_rail_chromium import _probe
from tests.test_v2_workstreams import API, _client
from tests.test_work_active import DAG, OUTLINE_JS, STATE_JS, _build, _insert, _merge, _start, _store, inbox_fx

from factonio.projections import memo, work  # isort: skip

QUIET = {"live": False, "running": False, "settled": True, "unconfirmed": False, "plan": "absent", "undated_ms": 0, "planned": []}


def _unit(key: str, activity: str = "running", title: str = "Same title", **over: Any) -> dict[str, Any]:
    return {"key": key, "title": title, "activity": activity, "status_line": f"line {key}", **over}


def _item(name: str, unit: Optional[str] = None, lane: str = "needs_you") -> dict[str, Any]:
    return {"id": name, "unit_key": unit, "lane": lane, "reason": f"why {name}"}


def _view(units: list[dict[str, Any]], items: list[dict[str, Any]] = [], *, paused: Optional[bool] = False,  # noqa: B006
          closed: bool = False, finished: bool = False, **facts: Any) -> dict[str, Any]:
    detail = {"units": units, "latest_activity_ms": 1_000, "finished": finished}
    return work.work_view(detail, {"closed": closed, "retry_reasons": {}, "work": {**QUIET, **facts}}, items, paused, 2_000)


def _ids(view: dict[str, Any]) -> list[str]:
    return [*view["item_ids"], *(i for e in (*view["open"], *view["done"]) for i in e["item_ids"])]


class TestWorkView(unittest.TestCase):
    def test_units_of_one_title_stay_apart_and_each_item_is_listed_once_on_its_own_key(self):
        items = [_item("b", "pr:2"), _item("own"), _item("lost", "pr:9"), _item("a", "pr:1"), _item("quiet", "pr:1", "handled")]
        view = _view([_unit("pr:1"), _unit("pr:2")], items)
        self.assertEqual([(e["key"], e["item_ids"], e["blocked_reason"]) for e in view["open"]],
                         [("pr:1", ["a", "quiet"], "why a"), ("pr:2", ["b"], "why b")])
        self.assertEqual(view["item_ids"], ["own", "lost"])  # an item of a Unit this read does not serve is not lost
        self.assertEqual(sorted(_ids(view)), sorted(i["id"] for i in items))

    def test_only_a_settled_unit_with_nothing_pending_is_done(self):
        for activity, item, done in (("merged", None, True), ("closed", None, True), ("waiting", None, False), ("a newer word", None, False),
                                     ("merged", _item("x", "pr:1"), False), ("merged", _item("x", "pr:1", "handled"), True)):
            with self.subTest(activity=activity, item=item):
                view = _view([_unit("pr:1", activity)], [item] if item else [])
                self.assertEqual((len(view["done"]), len(view["open"])), (int(done), int(not done)))

    def test_the_blocked_reason_is_the_reached_retry_limit_then_the_pending_item(self):
        for at_limit, items, want in (("No Build starts.", [_item("x", "k")], "No Build starts."), (None, [_item("x", "k")], "why x"),
                                      (None, [_item("x", "k", "handled")], None)):
            with self.subTest(want=want):
                self.assertEqual(work.blocked_reason(at_limit, items), want)

    def test_an_unknown_fact_is_named_and_a_settled_one_is_not_doubted(self):
        self.assertEqual(_view([], paused=None)["uncertain"], work.doubt({"latest_activity_ms": 1_000, "facts": QUIET}, None, 2_000))
        self.assertTrue(_view([], paused=None)["uncertain"])
        self.assertTrue(_view([], unconfirmed=True)["uncertain"])
        self.assertIsNone(_view([], unconfirmed=True, closed=True)["uncertain"])
        self.assertIsNone(_view([], finished=True)["uncertain"])

    def test_the_work_grows_with_the_sum_of_units_and_items(self):
        class Counted(dict[str, Any]):
            reads = 0

            def __getitem__(self, key: str) -> Any:
                Counted.reads += 1
                return super().__getitem__(key)

        def cost(n: int) -> int:
            units = [Counted(_unit(f"pr:{i}", retry_limit=None)) for i in range(n)]
            items = [Counted(_item(f"i{i}", f"pr:{i}")) for i in range(n)]
            Counted.reads = 0
            _view(units, items)  # type: ignore[arg-type]
            return Counted.reads

        self.assertEqual(cost(200), 4 * cost(50))


@contextlib.contextmanager
def _detail_store() -> Iterator[Path]:
    """`_store`, and `ws-two`: two Builds of one title, one question on the first of them, one to the Workstream."""
    with _store() as home:
        _start("ws-two")
        _insert(home, "ws-two", [_build("t_u1", 21, title="[build] Twin", status="running"), _build("t_u2", 22, title="[build] Twin", status="running"),
                                 inbox_fx._blocked("t_ask", title="[define] Scope", offset=1)])
        yield home


class TestRoute(unittest.TestCase):
    def _get(self, client: Any, name: str) -> dict[str, Any]:
        res = client.get(f"{API}/v2/workstreams/{name}")
        self.assertEqual(res.status_code, 200, res.text)
        return dict(res.json())

    def test_every_unit_and_item_is_listed_once_and_agrees_with_the_index_and_the_inbox(self):
        with _detail_store():
            _, client = _client()
            rows = {r["id"]: r for g in client.get(f"{API}/v2/work/active").json()["groups"] for r in g["rows"]}
            inbox = client.get(f"{API}/v2/inbox").json()["items"]
            for name in ("ws-ask", "ws-fin", "ws-left", "ws-idle", "ws-run", "ws-done", "ws-two"):
                with self.subTest(workstream=name):
                    body = self._get(client, name)
                    view = body["work_view"]
                    self.assertEqual(Counter(e["key"] for e in (*view["open"], *view["done"])), Counter(u["key"] for u in body["units"]))
                    self.assertEqual(sorted(_ids(view)), sorted(i["id"] for i in inbox if i["workstream"] == name))
                    lines = {u["key"]: u["status_line"] for u in body["units"]}
                    self.assertTrue(all(lines[e["key"]] == e["status_label"] for e in (*view["open"], *view["done"])))
                    if name in rows:
                        self.assertEqual(view["uncertain"], rows[name]["uncertain"])
                        self.assertEqual(sorted(_ids(view)), sorted(i["id"] for i in rows[name]["items"]))
            twins = self._get(client, "ws-two")
            self.assertEqual(len({e["key"] for e in twins["work_view"]["open"]} & {"pr:acme/api#21", "pr:acme/api#22"}), 2)

    def test_a_plan_lists_what_no_unit_started_and_an_unmatched_or_absent_plan_invents_nothing(self):
        with _detail_store() as home:
            _, client = _client()
            left = self._get(client, "ws-left")["work_view"]
            self.assertEqual((left["planned"], len(left["done"]), left["open"]), ([{"number": 2, "slug": "docs", "title": "Docs"}], 1, []))
            self.assertEqual(self._get(client, "ws-two")["work_view"]["planned"], [])
            spec = home / "plugin-data" / "factonio" / "runs" / "ws-two" / "spec.md"
            spec.parent.mkdir(parents=True)
            spec.write_text(DAG, encoding="utf-8")
            memo.clear()
            body = self._get(client, "ws-two")
            nodes = [n["number"] for n in (body["dependency_plan"] or {"nodes": []})["nodes"] if n["unit_key"] is None]
            self.assertEqual([p["number"] for p in body["work_view"]["planned"]], nodes)
            self.assertLessEqual({"pr:acme/api#21", "pr:acme/api#22"}, {e["key"] for e in body["work_view"]["open"]})  # no Unit is taken for a plan slug by title

    def test_an_unknown_workstream_is_404_and_an_unreadable_store_503(self):
        with _store() as home:
            _, client = _client()
            self.assertEqual(client.get(f"{API}/v2/workstreams/no-such").status_code, 404)
            self.assertEqual(client.get(f"{API}/v2/workstreams/ws-fin", params={"x": "1"}).status_code, 422)
            (home / "kanban.db").write_bytes(b"\x00garbage" * 512)
            memo.clear()
            res = client.get(f"{API}/v2/workstreams/ws-fin")
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))

    def test_an_unknown_pause_state_or_plan_is_named_and_never_finished(self):
        with _store() as home:
            api, client = _client()
            self.assertEqual((self._get(client, "ws-fin")["finished"], self._get(client, "ws-fin")["work_view"]["uncertain"]), (True, None))
            with mock.patch.object(api._orchestrator, "listed_paused", lambda names: dict.fromkeys(names)), \
                    mock.patch.object(api._orchestrator, "pause_state", side_effect=OSError("unreadable"), create=True):
                row = {r["id"]: r for g in client.get(f"{API}/v2/work/active").json()["groups"] for r in g["rows"]}["ws-fin"]
            self.assertTrue(row["uncertain"])
            spec = home / "plugin-data" / "factonio" / "runs" / "ws-fin" / "spec.md"
            spec.mkdir(parents=True)
            memo.clear()
            body = self._get(client, "ws-fin")
            self.assertEqual((body["finished"], body["work_view"]["uncertain"], len(body["work_view"]["done"])), (False, "Plan could not be read", 1))

    def test_a_detail_costs_the_same_reads_whatever_its_number_of_units(self):
        def cost(units: int) -> tuple[int, int]:
            with _store() as home:
                _start("ws-many")
                _insert(home, "ws-many", [_build(f"t_m{i}", 500 + i) for i in range(units)])
                for i in range(units):
                    _merge("ws-many", 500 + i)
                _, client = _client()
                self._get(client, "ws-fin")  # what a first request imports is not a read of this one
                memo.clear()
                with mock.patch.object(sqlite3, "connect", side_effect=sqlite3.connect) as opened, \
                        mock.patch.object(Path, "open", autospec=True, side_effect=Path.open) as files:
                    self.assertEqual(len(self._get(client, "ws-many")["work_view"]["done"]), units)
                return opened.call_count, files.call_count

        self.assertEqual(cost(3), cost(30))

    def test_the_wire_model_rejects_a_lost_unit_a_doubled_item_and_a_wrong_plan(self):
        with _detail_store():
            api, client = _client()
            model = api._schemas.WorkstreamDetailResponse
            body = self._get(client, "ws-two")
            view = body["work_view"]
            model.model_validate({**body, "work_view": None})  # an older backend's answer
            for name, bad in {"lost": {"open": view["open"][1:]}, "doubled": {"item_ids": _ids(view)},
                              "planned": {"planned": [{"number": 1, "slug": "x", "title": "X"}]}}.items():
                with self.subTest(name=name), self.assertRaises(ValueError):
                    model.model_validate({**body, "work_view": {**view, **bad}})


# Observe after scroll events have reached React. Require the condition across a paint so the
# first frame of a route change (e.g. the new hash with the old Inspector) is not a landing.
WAIT_JS = """ready => new Promise((resolve, reject) => {
  let frame, matched = false;
  const timer = setTimeout(() => {
    cancelAnimationFrame(frame);
    const title = document.querySelector('.fc2-insp-head h2')?.textContent;
    const focus = document.activeElement?.outerHTML.slice(0, 180);
    reject(new Error(`Timed out waiting for ${String(ready).split('\\n')[0]} at ${location.hash}; title: ${title}; focus: ${focus}`));
  }, 8000);
  function check() {
    try {
      const now = !!ready();
      if (now && matched) { clearTimeout(timer); resolve(); return; }
      matched = now;
      frame = requestAnimationFrame(check);
    } catch (error) { clearTimeout(timer); reject(error); }
  }
  frame = requestAnimationFrame(check);
})"""


def _wait(page: Any, condition: str) -> None:
    page.evaluate(f"({WAIT_JS})(() => {condition})")


# The route, toolbar, selected pane, Inspector and focus must agree. On a return from a Unit,
# the restored opener is in the Workstream, not the detail container itself.
RENDERED_JS = """(previous => {
  const route = new URLSearchParams(location.hash.split('?')[1]), old = new URLSearchParams(previous);
  const ws = route.get('ws'), q = s => document.querySelector(s), a = document.activeElement;
  const work = q('.fc2-work'), detail = q('.fc2-work-detail');
  if (work?.dataset.view !== (route.has('status') ? 'all' : 'active') ||
      q('.fc2-work-bar [data-filter=repo]')?.value !== (route.get('repo') ?? '') ||
      work.dataset.picked !== String(!!ws)) return false;
  if (!ws && !old.has('unit')) return q('.fc2-wrow') && (!previous || a.matches('.fc2-wrow'));
  if (q('.fc2-work-detail .fc2-inspector')?.dataset.ws !== (ws ?? 'signal-orchard') ||
      !detail.querySelector('.fc2-insp-head h2') || !detail.contains(a)) return false;
  if (route.has('unit')) return detail.querySelector('[data-action=crumb-ws]');
  if (old.has('unit') && (!ws || old.get('ws') === ws) && a === detail) return false;
  return detail.querySelector('.fc2-wunit');
})"""


def _link_ready(route: str) -> str:
    """An address can repeat: a fresh link must focus the named section again."""
    target = f"location.hash === {json.dumps('#/factonio?' + route)}"
    if "&stage=design" in route:
        return (target + " && document.activeElement.dataset.section === 'design'"
                " && document.querySelector('[data-section=design] .fc2-disc-btn')?.ariaExpanded === 'true'")
    if "&stage=retry_limit" in route:
        return target + " && document.activeElement.dataset.section === 'retry-assessment'"
    return target


def _start_visit(page: Any, url: str, route: str) -> None:
    page.goto(f"{url}#/factonio?{route}")
    _wait(page, f"{_link_ready(route)} && {RENDERED_JS}('')")


def _move(page: Any, js: str | None = None, *, ready: str | None = None) -> None:
    """Act once, then wait for a new route (or an explicit same-route effect) to render."""
    previous = json.dumps(page.evaluate("location.hash.split('?')[1]"))
    if js is None:
        page.press("Enter", 0)
    else:
        page.evaluate(js)
    condition = ready or f"location.hash.split('?')[1] !== {previous}"
    _wait(page, f"({condition}) && {RENDERED_JS}({previous})")


# Where the detail is: its route, scroll, focused control, folds and what overflows.
PLACE_JS = r"""(() => { const d = document.querySelector('.fc2-work-detail'), a = document.activeElement, box = a.getBoundingClientRect(), p = d.getBoundingClientRect();
  return { href: location.hash || location.search, top: d.scrollTop, focus: a.id || a.className, seen: box.top >= p.top - 1 && box.bottom <= p.bottom + 1,
    title: d.querySelector('.fc2-insp-head h2')?.textContent ?? null, open: [...d.querySelectorAll('.fc2-disc-btn[aria-expanded=true]')].map(e => e.textContent),
    drafts: [...d.querySelectorAll('textarea')].map(e => e.value), wide: d.scrollWidth > d.clientWidth || document.documentElement.scrollWidth > innerWidth }; })()"""
FOLD_JS = "document.querySelector('[data-section=done-units] .fc2-disc-btn').click()"
# Each open Unit opened in turn: the words of its row, those of its header, and its blocked reason in both.
WORDS_JS = r"""(async () => { const d = document.querySelector('.fc2-work-detail'), text = e => e?.textContent ?? null, wait = """ + WAIT_JS + r""", out = [];
  for (const id of [...d.querySelectorAll('[aria-labelledby=fc2-units-h] > .fc2-wunits [data-unit]')].filter(e => !e.closest('[data-section=done-units]')).map(e => e.dataset.unit)) {
    const row = d.querySelector(`.fc2-wunit[data-unit="${id}"]`), said = [text(row.querySelector('.fc2-wunit-sub')).split(' \u00b7 Unit ')[0].split(' \u00b7 Outside')[0], text(row.querySelector('[data-part=blocked-reason]'))];
    row.querySelector('[data-action=open-unit]').click();
    await wait(() => new URLSearchParams(location.hash.split('?')[1]).get('unit') === id && d.querySelector('[data-action=crumb-ws]') && d.querySelector('.fc2-insp-head .fc2-badge'));
    out.push([said, [text(d.querySelector('.fc2-insp-head .fc2-badge')), text(d.querySelector('[data-part=blocked-reason]'))]]);
    d.querySelector('[data-action=crumb-ws]').click();
    await wait(() => !location.hash.includes('&unit=') && d.querySelector(`.fc2-wunit[data-unit="${id}"]`)); } return out; })()"""
# The longest served status line in a 390 px pane: how far it runs out of it.
LONG_JS = """(() => { const d = document.querySelector('.fc2-work-detail'); d.style.cssText += ';width:390px;min-width:0;max-width:390px';
  d.querySelector('.fc2-insp-head .fc2-badge').lastChild.textContent = 'The Retry assessment is running. You decide what happens next when it finishes. '; const out = d.scrollWidth - d.clientWidth; d.removeAttribute('style'); return out; })()"""
DEEP_JS = "(e => { e.focus({ preventScroll: true }); e.scrollIntoView({ block: 'center' }); })([...document.querySelectorAll('[data-section=done-units] [data-action=open-unit]')][14])"
UP_JS = "document.querySelector('.fc2-work-detail [data-action=crumb-ws]').focus()"
# Every text of the detail under 4.5:1 against what is painted behind it, and every control under 24 px.
READS_JS = r"""(() => { const parse = c => { const n = c.match(/[\d.]+/g).map(Number); return c.startsWith('color(') ? [n[0] * 255, n[1] * 255, n[2] * 255, n[3] ?? 1] : [n[0], n[1], n[2], n[3] ?? 1]; };
  const over = (t, u) => t.slice(0, 3).map((v, i) => v * t[3] + u[i] * (1 - t[3])).concat(1), lum = c => { const [r, g, b] = c.slice(0, 3).map(v => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
  const back = el => { const l = []; for (let e = el; e; e = e.parentElement) l.push(parse(getComputedStyle(e).backgroundColor)); return l.reverse().reduce((u, t) => over(t, u), [255, 255, 255, 1]); };
  const ratio = el => { const bg = back(el), [a, b] = [lum(over(parse(getComputedStyle(el).color), bg)), lum(bg)].sort((x, y) => y - x); return (a + .05) / (b + .05); };
  const all = s => [...document.querySelectorAll(s)].filter(e => e.getClientRects().length > 0), hit = e => { const r = e.getBoundingClientRect(), o = getComputedStyle(e, '::after'); return o.position === 'absolute' && o.content !== 'none' ? e.closest('.fc2-wunit').getBoundingClientRect() : r; };
  return { low: all('.fc2-wunit-open, .fc2-wunit-plain, .fc2-wunit-sub, .fc2-wunit-deps span, .fc2-wait, .fc2-bc-up, .fc2-asked-jumps button, .fc2-insp-meta .fc2-help').filter(e => ratio(e) < 4.5).map(e => e.className),
    small: all('.fc2-wunit button, .fc2-asked-jumps button, .fc2-bc-up, .fc2-work-detail .fc2-disc-btn').filter(e => { const r = hit(e); return r.width < 24 || r.height < 24; }).map(e => `${e.className} ${e.textContent}`) }; })()"""


class TestReturnInChromium(unittest.TestCase):
    """The `work-detail` scene under the host's real React."""

    @classmethod
    def setUpClass(cls) -> None:
        def run(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
            return {(w, theme): cls._visit(page, f"{base}/__harness/dashboard.html?tab=work&scene=work-detail&theme={theme}", w, h)
                    for (w, h), theme in itertools.product(((1440, 900), (650, 850)), ("dark", "light"))}

        cls.seen = _probe("real", run)

    @staticmethod
    def _visit(page: Any, url: str, width: int, height: int) -> dict[str, Any]:
        page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
        out: dict[str, Any] = {}

        def open_done(visit: str, start: str) -> None:
            _start_visit(page, f"{url}&visit={visit}", f"tab=work{start}")
            _wait(page, "document.querySelector('[data-section=done-units] .fc2-disc-btn')")
            page.evaluate(FOLD_JS)
            _wait(page, "document.querySelectorAll('[data-section=done-units] [data-action=open-unit]').length > 14")

        for start in ("", "&ws=signal-orchard") if width > 1000 else ("&ws=signal-orchard",):
            for way in ("breadcrumb", "history"):
                open_done(str(len(out)), start)
                page.evaluate(DEEP_JS)
                _wait(page, "document.activeElement.matches('[data-action=open-unit]') && document.querySelector('.fc2-work-detail').scrollTop > 0")
                before = page.evaluate(PLACE_JS)
                _move(page)
                unit = page.evaluate(PLACE_JS)
                if way == "breadcrumb":
                    page.evaluate(UP_JS)
                    _move(page)
                else:
                    _move(page, "history.back()")
                out[(start, way)] = (before, unit, page.evaluate(PLACE_JS))
        open_done("reads", "&ws=signal-orchard")
        out["reads"] = [page.evaluate(READS_JS)]
        page.evaluate("document.querySelector('.fc2-work-detail').focus()")
        out["outlines"] = []
        for _ in range(70):
            page.press("Tab", 0)
            ring = page.evaluate(OUTLINE_JS)
            if ring is None:
                break
            out["outlines"].append(ring)
        out["state"] = [page.evaluate(STATE_JS)]
        page.evaluate("[...document.querySelectorAll('.fc2-work-detail [data-id=\"review_rejection-orchard-8200\"] [data-action=open-confirm]')].at(-1).click()")
        _wait(page, "document.querySelector('.fc2-work-detail textarea')")
        page.evaluate("document.querySelector('.fc2-work-detail textarea').focus()")
        page.send("Input.insertText", {"text": "half a reason"})
        _wait(page, "document.querySelector('.fc2-work-detail textarea')?.value === 'half a reason'")
        drafts = [page.evaluate(PLACE_JS)]
        _move(page, "document.querySelector('.fc2-wunits [data-unit=\"pr:9300\"] [data-action=open-unit]').click()")
        drafts.append(page.evaluate(PLACE_JS))
        out["reads"].append(page.evaluate(READS_JS))
        out["state"].append(page.evaluate(STATE_JS))
        out["long"] = page.evaluate(LONG_JS)
        page.evaluate(UP_JS)
        _move(page)
        _wait(page, "document.querySelector('.fc2-work-detail textarea')?.value === 'half a reason'")
        out["drafts"] = [*drafts, page.evaluate(PLACE_JS)]
        out["words"] = page.evaluate(WORDS_JS)
        return out

    def test_a_deep_completed_unit_returns_to_the_same_fold_place_and_focus(self):
        for at, seen in self.seen.items():
            for key, trip in seen.items():
                if not isinstance(key, tuple):
                    continue
                with self.subTest(at=at, trip=key):
                    before, unit, back = trip
                    self.assertGreater(before["top"], 0)
                    self.assertIn("ws=signal-orchard&unit=", unit["href"])
                    self.assertEqual(unit["top"], 0)
                    self.assertNotEqual(unit["title"], "Signal Orchard")
                    self.assertEqual({k: back[k] for k in ("top", "focus", "open", "title")}, {k: before[k] for k in ("top", "focus", "open", "title")})
                    self.assertEqual((back["seen"], back["focus"].startswith("fc2-wunit-")), (True, True))

    def test_an_open_form_and_its_draft_survive_a_unit_and_are_not_shown_in_another(self):
        for at, seen in self.seen.items():
            with self.subTest(at=at):
                typed, other, back = seen["drafts"]
                self.assertEqual((typed["drafts"], other["drafts"], back["drafts"]), (["half a reason"], [], ["half a reason"]))

    def test_it_reads_in_both_themes_fits_and_nothing_moves(self):
        for at, seen in self.seen.items():
            with self.subTest(at=at):
                self.assertEqual(seen["reads"], [{"low": [], "small": []}] * 2)
                self.assertEqual([(s["page"], s["moves"]) for s in seen["state"]], [([False] * 3, 0)] * 2)
                self.assertEqual(seen["long"], 0)
                self.assertFalse(any(p["wide"] for p in seen["drafts"]))

    def test_a_unit_says_what_its_row_says(self):
        for at, seen in self.seen.items():
            with self.subTest(at=at):
                self.assertEqual([row for row, _ in seen["words"]], [unit for _, unit in seen["words"]])
                self.assertEqual(seen["words"][0][0], ["Retry limit reached", "The Retry assessment lists 4 violations for one more Build to fix. No Build starts until you decide."])
                self.assertEqual(len(seen["words"]), 5)

    def test_no_focus_outline_covers_or_loses_text(self):
        for at, seen in self.seen.items():
            with self.subTest(at=at):
                self.assertGreater(len(seen["outlines"]), 20)
                self.assertEqual([o for o in seen["outlines"] if o["covered"] or o["clipped"]], [])


# What holds focus (its section, else its id, else its row in the list), whether it is in view, and whether Design is open.
LANDED_JS = r"""(() => { const a = document.activeElement, box = a.getBoundingClientRect(), p = (a.closest('.fc2-work-detail, .fc2-work-list') ?? document.body).getBoundingClientRect();
  return { focus: a.dataset.section ?? (a.id || a.className), seen: box.top < p.bottom && box.top >= p.top - 1, href: location.hash.split('?')[1],
    design: document.querySelector('[data-section=design] .fc2-disc-btn')?.getAttribute('aria-expanded') ?? null }; })()"""
ORCHARD, REPORTS = "tab=work&ws=signal-orchard", "tab=work&ws=align-evening-reports"


class TestLandingInChromium(unittest.TestCase):
    """The `work-detail` scene under the host's real React: a link lands on what it names, Back and Forward where each Unit was opened."""

    @classmethod
    def setUpClass(cls) -> None:
        def run(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
            return {(w, theme): cls._visit(page, f"{base}/__harness/dashboard.html?tab=work&scene=work-detail&theme={theme}", w, h)
                    for (w, h), theme in itertools.product(((1440, 900), (650, 850)), ("dark", "light"))}

        cls.seen = _probe("real", run)

    @staticmethod
    def _visit(page: Any, url: str, width: int, height: int) -> dict[str, Any]:
        page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})

        def do(js: str, ready: str | None = None) -> Any:
            _move(page, js, ready=ready)
            return page.evaluate(LANDED_JS)

        def press(selector: str, ready: str | None = None) -> Any:
            """Enter on the control, as the owner's keyboard does."""
            page.evaluate(f"document.querySelector({selector!r}).focus()")
            _move(page, ready=ready)
            return page.evaluate(LANDED_JS)

        def start(name: str, route: str) -> None:
            _start_visit(page, f"{url}&visit={name}", route)

        def unit(key: str) -> str:
            return f'.fc2-wunits [data-unit="{key}"] [data-action=open-unit]'

        up, out = ".fc2-work-detail [data-action=crumb-ws]", {}
        to_design = "location.hash = '#/factonio?tab=work&ws=signal-orchard&unit=pr%3A9200&stage=design'"
        fold = "document.querySelector('[data-section=design] .fc2-disc-btn').click()"
        framing = "location.hash.endsWith('&unit=pr%3A9200&stage=design') && document.querySelector('[data-action=open-framing]')"
        closed = "document.querySelector('[data-section=design] .fc2-disc-btn')?.ariaExpanded === 'false'"
        start("link", ORCHARD)
        press(unit("pr:9200"))
        do(to_design, framing)
        design = _link_ready(f"{ORCHARD}&stage=design")
        out["link"] = [press("[data-action=open-framing]", design)]
        do(fold, closed)
        do(to_design, framing)
        out["link"].append(press("[data-action=open-framing]", design))
        out["closed"] = [do(fold, closed)]
        press(unit("pr:9200"))
        out["closed"].append(do("history.back()"))
        press(unit("pr:9200"))
        out["closed"].append(press(up))
        press(unit("pr:9200"))
        out["pause"] = press("[data-action=open-pause]", "document.activeElement.id === 'fc2-pause-h'")
        start("units", ORCHARD)
        press("#fc2-asked-pr\\%3A8200")
        press(up)
        press(unit("pr:9300"))
        out["units"] = [do(f"history.{way}()") for way in ("back", "back", "back", "forward", "forward", "forward", "back")]
        do("location.hash = '#/factonio?tab=work&ws=align-evening-reports'")
        press(unit("pr:3051"))
        out["workstreams"] = [do(f"history.{way}()") for way in (*["back"] * 4, *["forward"] * 4, "back")]
        if width < 1000:
            start("rows", "tab=work")
            for name in ("signal-orchard", "align-evening-reports"):
                press(f'.fc2-work-list [data-row="{name}"]')
                press("[data-action=back-to-work]")
            out["rows"] = [do("history.back()") for _ in range(4)]
        return out

    def test_a_link_to_a_section_opens_it_in_view_with_focus_each_time(self) -> None:
        for at, seen in self.seen.items():
            with self.subTest(at=at):
                self.assertEqual(seen["link"], [{"focus": "design", "seen": True, "href": f"{ORCHARD}&stage=design", "design": "true"}] * 2)
                self.assertEqual((seen["pause"]["focus"], seen["pause"]["seen"]), ("fc2-pause-h", True))

    def test_a_section_closed_by_hand_stays_closed_and_a_return_restores_the_row(self) -> None:
        for at, seen in self.seen.items():
            with self.subTest(at=at):
                self.assertEqual([s["design"] for s in seen["closed"]], ["false"] * 3)
                self.assertEqual([(s["focus"], s["seen"], s["href"]) for s in seen["closed"][1:]],
                                 [("fc2-wunit-pr%3A9200", True, f"{ORCHARD}&stage=design"), ("fc2-wunit-pr%3A9200", True, ORCHARD)])

    def test_back_and_forward_return_to_what_opened_each_unit(self) -> None:
        head, row, other = "fc2-asked-pr%3A8200", "fc2-wunit-pr%3A9300", "fc2-wunit-pr%3A3051"
        for at, seen in self.seen.items():
            with self.subTest(at=at):
                def landed(name: str) -> list[Any]:
                    return [s["focus"] for s in seen[name] if "&unit=" not in s["href"] and s["seen"]]  # noqa: B023

                self.assertEqual([s["href"].partition("&unit=")[2] for s in seen["units"]], ["", "pr%3A8200", "", "pr%3A8200", "", "pr%3A9300", ""])
                self.assertEqual(landed("units"), [row, head, head, row])
                self.assertEqual([s["href"] for s in seen["workstreams"][:2]], [REPORTS, ORCHARD])
                self.assertEqual([landed("workstreams")[0], landed("workstreams")[-1]], [other, other])
                self.assertEqual([s["focus"] for s in seen["workstreams"] if s["href"] == ORCHARD][1:3], [head, head])

    def test_back_to_the_list_returns_to_the_row_each_workstream_was_picked_from(self) -> None:
        for at, seen in self.seen.items():
            if at[0] < 1000:  # beside the detail the list never gives up its focus
                with self.subTest(at=at):
                    self.assertEqual([s["focus"] for s in seen["rows"][1::2]], ["fc2-wrow-align-evening-reports", "fc2-wrow-signal-orchard"])


# A link the owner follows, wherever it came from: the browser gives it its own history entry, or a new one in place at the same address.
FOLLOW_JS = "((a) => { a.href = '#/factonio?%s'; document.body.append(a); a.click(); a.remove(); })(document.createElement('a'))"
REFRESH_JS = "(async () => { window.__harnessRequests.length = 0; window.__fcMock.__version++; (await import('react')).__rerender(); })()"
REPO_JS = "(s => { s.value = '%s'; s.dispatchEvent(new Event('change', { bubbles: true })); })(document.querySelector('.fc2-work-bar [data-filter=repo]'))"
# A browser without the Navigation API, for the visits named `plain`.
PLAIN_JS = "if (location.search.includes('visit=plain')) Object.defineProperty(window, 'navigation', { value: undefined })"
HEAD, ROW = "fc2-asked-pr%3A8200", "fc2-wunit-pr%3A8200"


def _snapshot(page: Any) -> dict[str, Any]:
    tops = page.evaluate("['detail', 'list'].map(p => Math.round(document.querySelector(`.fc2-work-${p}`).scrollTop))")
    return {**page.evaluate(LANDED_JS), "top": tops[0], "list": tops[1]}


class TestVisitsInChromium(unittest.TestCase):
    """The `work-detail` scene under the host's real React: what a link opens and what a return restores belong to the visit."""

    @classmethod
    def setUpClass(cls) -> None:
        def run(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
            page.send("Page.enable")
            page.send("Page.addScriptToEvaluateOnNewDocument", {"source": PLAIN_JS})
            return {w: cls._visit(page, f"{base}/__harness/dashboard.html?tab=work&scene=work-detail", w) for w in (1440, 650)}

        cls.seen = _probe("real", run)

    @staticmethod
    def _visit(page: Any, url: str, width: int) -> dict[str, Any]:
        page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": 700, "deviceScaleFactor": 1, "mobile": False})
        out: dict[str, Any] = {}

        def do(js: str, ready: str | None = None) -> Any:
            _move(page, js, ready=ready)
            return _snapshot(page)

        def follow(route: str) -> Any:
            return do(FOLLOW_JS % route, _link_ready(route))

        def start(name: str, route: str) -> None:
            _start_visit(page, f"{url}&visit={name}", route)

        def press(selector: str) -> Any:
            """Enter on the control, where it is on screen; the place it was left at."""
            page.evaluate(f"document.querySelector({selector!r}).focus({{ preventScroll: true }})")
            _wait(page, f"document.activeElement === document.querySelector({selector!r})")
            left = _snapshot(page)
            _move(page, ready="document.activeElement.ariaExpanded === 'false'" if selector == fold else None)
            return left

        def scroll(pane: str, top: int) -> Any:
            position = f"document.querySelector('.fc2-work-{pane}').scrollTop"
            page.evaluate(f"{position} = {top}")
            _wait(page, f"{position} === {top}")
            return _snapshot(page)

        def go(*ways: str) -> list[Any]:
            return [do(f"history.{way}()") for way in ways]

        def twice() -> list[Any]:
            """One Unit opened from its decision, then from its row."""
            scroll("detail", 37)
            first = press(head)
            press(up)
            page.evaluate(f"document.querySelector({row!r}).scrollIntoView({{ block: 'center' }})")
            return [first, press(row)]

        up, head, row = ".fc2-work-detail [data-action=crumb-ws]", "#fc2-asked-pr\\%3A8200", '.fc2-wunits [data-unit="pr:8200"] [data-action=open-unit]'
        fold, design = "[data-section=design] .fc2-disc-btn", f"{ORCHARD}&stage=design"
        start("again", design)
        out["again"] = []
        for link in (design, f"{design}&repo=orchard", f"{design}&repo=orchard", design):
            press(fold)
            scroll("detail", 0)
            out["again"].append(follow(link))
        start("retry", f"{ORCHARD}&unit=pr%3A8200&stage=retry_limit")
        page.evaluate("document.querySelector('.fc2-work-detail').focus()")
        out["retry"] = follow(f"{ORCHARD}&unit=pr%3A8200&stage=retry_limit&repo=orchard")

        start("filter", design)
        press(fold)
        refreshed = "window.__harnessRequests.some(r => r.path === '/v2/workstreams/signal-orchard')"
        out["filter"] = [_snapshot(page), do(REPO_JS % "orchard"), do(REFRESH_JS, refreshed)]
        out["reads"] = page.evaluate("window.__harnessRequests.length")
        out["filter"] += [do(REPO_JS % ""), *(do(f"[...document.querySelectorAll('.fc2-work-bar button')].find(b => b.textContent.startsWith('{v}')).click()") for v in ("All", "Active"))]
        out["filter"] += go("back", "back", "back", "forward")
        out["after_filter"] = follow(f"{design}&repo=orchard")
        out["closed"] = [*go("back", "forward", "back")]
        press(row)
        out["closed"] += go("back")

        start("twice", ORCHARD)
        out["left"] = twice()
        out["twice"] = go("back", "back", "back", "forward", "forward", "forward", "back", "back", "back")
        follow(f"{ORCHARD}&unit=pr%3A8200")
        out["dropped"] = go("back")
        page.evaluate(f"document.querySelector({head!r}).id = 'gone'")
        press("#gone")
        out["gone"] = go("back")

        start("plain", ORCHARD)
        out["api"] = page.evaluate("typeof window.navigation")
        twice()
        out["plain"] = go("back", "back", "back", "forward")
        press(up)
        press('.fc2-wunits [data-unit="pr:9300"] [data-action=open-unit]')
        out["plain"] += go("back", "back", "back")
        out["plain_link"] = follow(design)
        press(fold)
        out["plain_link"] = [out["plain_link"], do(REPO_JS % "orchard"), follow(design)]
        if width < 1000:
            start("lists", "tab=work")
            out["lists"] = [scroll("list", 20)]
            press('.fc2-work-list [data-row="signal-orchard"]')
            press("[data-action=back-to-work]")
            out["lists"].append(scroll("list", 160))
            press('.fc2-work-list [data-row="align-evening-reports"]')
            out["lists"] += go("back", "back", "back")
        return out

    def test_a_new_link_to_the_section_already_named_opens_it_in_view_with_focus(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                self.assertEqual([(s["design"], s["focus"], s["seen"]) for s in seen["again"]], [("true", "design", True)] * 4)
                self.assertEqual((seen["retry"]["focus"], seen["retry"]["seen"]), ("retry-assessment", True))
                self.assertEqual((seen["after_filter"]["design"], seen["after_filter"]["focus"]), ("true", "design"))

    def test_a_filter_or_a_refresh_moves_nothing_in_the_detail(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                self.assertGreater(seen["reads"], 0)
                closed = {k: seen["filter"][0][k] for k in ("design", "focus", "top")}
                self.assertEqual((closed["design"], closed["focus"]), ("false", "fc2-before-design-b"))
                # The filters themselves leave focus where it is; Back and Forward give it to the section the link named.
                self.assertEqual([{k: s[k] for k in closed} for s in seen["filter"]], [closed] * 6 + [{**closed, "focus": "design"}] * 4)
                self.assertEqual([s["href"] for s in seen["filter"][1:5]], [f"{ORCHARD}&stage=design&repo=orchard"] * 2 + [f"{ORCHARD}&stage=design", "tab=work&status=all&ws=signal-orchard&stage=design"])

    def test_back_and_forward_keep_the_section_as_each_visit_left_it(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                self.assertEqual([s["design"] for s in seen["closed"]], ["false", "true", "false", "false"])

    def test_one_unit_opened_twice_returns_to_the_control_and_scroll_of_each_visit(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                first, second = [(s["focus"], s["top"], True) for s in seen["left"]]
                self.assertEqual((first, second[0]), ((HEAD, 37, True), ROW))
                self.assertGreater(second[1], 37)
                self.assertEqual([(s["focus"], s["top"], s["seen"]) for s in seen["twice"] if "&unit=" not in s["href"]], [second, first, second, second, first])

    def test_a_dropped_visit_or_a_control_that_is_gone_gives_way_to_the_row(self) -> None:
        for width, seen in self.seen.items():
            for case in ("dropped", "gone"):
                with self.subTest(width=width, case=case):
                    self.assertEqual([(s["focus"], s["seen"], s["href"]) for s in seen[case]], [(ROW, True, ORCHARD)])

    def test_without_the_navigation_api_a_return_never_lands_on_another_unit(self) -> None:
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                self.assertEqual(seen["api"], "undefined")
                self.assertEqual([(s["focus"], s["seen"]) for s in seen["plain"] if "&unit=" not in s["href"]], [(ROW, True)] * 2 + [("fc2-wunit-pr%3A9300", True), (ROW, True)])
                self.assertEqual([(s["design"], s["focus"]) for s in seen["plain_link"]], [("true", "design"), ("false", "fc2-before-design-b"), ("true", "design")])

    def test_back_to_the_list_returns_to_the_row_and_scroll_of_each_visit(self) -> None:
        s = self.seen[650]["lists"]  # beside the detail the list never gives up its focus
        self.assertEqual([(v["focus"], v["list"]) for v in (s[2], s[4])], [("fc2-wrow-align-evening-reports", 160), ("fc2-wrow-signal-orchard", 20)])


if __name__ == "__main__":
    unittest.main()
