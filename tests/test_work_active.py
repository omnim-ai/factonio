"""`GET /v2/work/active`: the Work tab's index. Every Workstream once and in one group, every pending decision counted and
reachable, and no group that claims more than the stores prove."""

from __future__ import annotations

import contextlib
import json
import random
import sqlite3
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.projections import memo, work  # noqa: E402
from factonio.projections.work_facts import plan_state, work_facts  # noqa: E402
from tests import test_v2_inbox as inbox_fx  # noqa: E402
from tests.test_desktop_rail_chromium import _probe  # noqa: E402
from tests.test_v2_workstreams import API, _client, _gate  # noqa: E402

REPO = "acme/api"
DAY = 86_400
DAG = "# T\n## Task DAG\n1. `core`: the core (depends on: none)\n2. `docs`: the docs (depends on: 1)\n"
QUIET = {"live": False, "running": False, "settled": True, "unconfirmed": False, "plan": "absent"}


def _item(name: str, lane: str = "needs_you", unit: Optional[str] = None, label: str = "Decision") -> dict[str, Any]:
    return {"id": name, "unit_key": unit, "lane": lane, "label": label}


def _entry(name: str, *items: dict[str, Any], created: Optional[int] = 1_000, active: Optional[int] = 1_000,
           repo: Optional[str] = REPO, closed: bool = False, **facts: Any) -> dict[str, Any]:
    return {"id": name, "workstream": name, "title": name.title(), "repo": repo, "status": "done" if closed else "waiting",
            "status_label": "Done" if closed else "Waiting", "created_ms": created, "latest_activity_ms": active,
            "progress": None, "line": "Between units", "closed": closed, "facts": {**QUIET, **facts}, "items": list(items)}


def _loose(name: str, lane: str = "needs_you", repo: Optional[str] = None) -> dict[str, Any]:
    return {**_entry(name, _item(name, lane), repo=repo), "workstream": None, "status": None, "latest_activity_ms": None}


def _view(entries: list[dict[str, Any]], loose: tuple[dict[str, Any], ...] = (), *, now: int = 2_000,
          paused: Optional[dict[str, Optional[bool]]] = None, repo: Optional[work.RepoFilter] = None) -> dict[str, Any]:
    states = {**{e["id"]: False for e in entries}, **(paused or {})}
    body = work.active_view(work.WorkIndex(entries, list(loose)), states, now, repo)
    return dict(_schema().model_validate(body).model_dump(mode="json"))


def _schema() -> Any:
    from dashboard import plugin_api

    return plugin_api._schemas.WorkActiveResponse


def _placed(body: dict[str, Any]) -> dict[str, list[str]]:
    return {g["kind"]: [r["id"] for r in g["rows"]] for g in body["groups"] if g["rows"]}


def _rows(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {r["id"]: r for g in body["groups"] for r in g["rows"]}


class TestWorkFacts(unittest.TestCase):
    def test_only_a_fully_started_or_truly_absent_plan_leaves_nothing_to_do(self):
        def plan(*keys: Optional[str]) -> dict[str, Any]:
            return {"nodes": [{"unit_key": k} for k in keys], "outside_unit_keys": []}

        for want, args in (
                ("absent", (None, None, 1, None, True)), ("absent", (None, 1, 1, "# Goals\nNo list of Units.", True)),
                ("complete", (plan("a", "b"), 2, 2, DAG, True)), ("left", (plan("a", None), None, 1, DAG, True)),
                ("left", (None, 2, 1, None, True)), ("left", (plan("a"), 2, 1, DAG, True)),
                ("unproven", (None, None, 2, DAG, True)), ("unproven", (None, 2, 2, "### The task DAG\nprose", True)),
                ("unproven", (None, 3, 1, DAG, True)),
                ("unreadable", (None, None, 1, None, False))):
            with self.subTest(want=want, args=args):
                self.assertEqual(plan_state(*args), want)

    def test_settled_needs_a_started_unit_and_every_change_confirmed(self):
        def unit(kind: str = "pr", *, merged: bool = False, number: int = 7, phase: str = "build", status: str = "done"
                 ) -> dict[str, Any]:
            return {"kind": kind, "merged": merged, "number": number, "repo": REPO,
                    "cards": [{"id": f"t{number}", "phase": phase, "status": status}]}

        def facts(*units: dict[str, Any], state: Optional[str] = None, checks: bool = False) -> dict[str, Any]:
            gates = [] if state is None else [{**_gate(), "state": state}]
            return work_facts(units, [c for u in units for c in u["cards"]], gates, checks, None, None, None, True)

        self.assertFalse(facts()["settled"])  # nothing started
        self.assertTrue(facts(unit(merged=True))["settled"])
        self.assertTrue(facts(unit(), state="closed")["settled"])
        self.assertFalse(facts(unit(), state="open")["settled"])
        unread = facts(unit())
        self.assertEqual((unread["settled"], unread["unconfirmed"]), (False, True))
        unpublished = facts(unit(merged=True), unit("card", number=8))
        self.assertEqual((unpublished["settled"], unpublished["unconfirmed"]), (False, False))
        self.assertFalse(facts(unit(merged=True, phase="verify-code"))["settled"])  # a review started no Unit
        self.assertFalse(facts(unit(merged=True, status="archived"))["settled"])
        for status, live, running in (("running", True, True), ("todo", True, False), ("review", True, False),
                                      ("done", False, False)):
            with self.subTest(status=status):
                got = facts(unit(merged=True, status=status))
                self.assertEqual((got["live"], got["running"]), (live, running))
        self.assertTrue(facts(unit(merged=True), checks=True)["running"])


class TestGroups(unittest.TestCase):
    def test_a_pending_decision_wins_over_every_other_group(self):
        ask = _item("q")
        body = _view([_entry("closed", ask, closed=True), _entry("settled", ask), _entry("old", ask, active=0),
                      _entry("busy", ask, running=True, live=True), _entry("held", ask)],
                     now=work.IDLE_MS * 3, paused={"held": True})
        self.assertEqual(_placed(body), {"needs_you": ["busy", "closed", "held", "old", "settled"]})
        self.assertEqual((body["active_count"], body["all_count"], body["decision_count"]), (5, 5, 5))
        self.assertEqual(_rows(body)["held"]["summary"], "Paused · Decision")

    def test_finished_requires_every_proof_and_reads_finished(self):
        body = _view([_entry("fin")])
        self.assertEqual(_placed(body), {"finished": ["fin"]})
        row = _rows(body)["fin"]
        self.assertEqual((row["status_label"], row["summary"], row["status"]), ("Finished", "Finished", "waiting"))
        self.assertEqual(_placed(_view([_entry("fin", plan="complete")])), {"finished": ["fin"]})
        for name, facts in {"live": {"live": True}, "open": {"settled": False}, "left": {"plan": "left"},
                            "unproven": {"plan": "unproven"}, "unreadable": {"plan": "unreadable"},
                            "unconfirmed": {"unconfirmed": True}, "undated": {"active": None}}.items():
            with self.subTest(missing=name):
                self.assertEqual(_placed(_view([_entry("fin", **facts)])), {"in_progress": ["fin"]})
        for paused in (True, None):
            with self.subTest(paused=paused):
                self.assertEqual(_placed(_view([_entry("fin")], paused={"fin": paused})), {"in_progress": ["fin"]})
        self.assertEqual(_placed(_view([_entry("fin", _item("h", "handled"))])), {"in_progress": ["fin"]})
        self.assertEqual(_placed(_view([_entry("fin", _item("m", "maintenance"))])), {"finished": ["fin"]})

    def test_idle_starts_at_exactly_fourteen_days_and_never_hides_moving_or_uncertain_work(self):
        old: dict[str, Any] = {"settled": False, "active": 5}
        for now, kind in ((5 + work.IDLE_MS - 1, "in_progress"), (5 + work.IDLE_MS, "idle")):
            with self.subTest(now=now):
                self.assertEqual(_placed(_view([_entry("w", **old)], now=now)), {kind: ["w"]})
        now = work.IDLE_MS * 2
        self.assertEqual(_placed(_view([_entry("w", **old, live=True)], now=now)), {"idle": ["w"]})  # queued, not moving
        self.assertEqual(_placed(_view([_entry("w", active=5)], now=now)), {"finished": ["w"]})  # finished comes first
        for name, facts, paused in (("running", {"running": True}, False), ("paused", {}, True), ("unknown", {}, None),
                                    ("change", {"unconfirmed": True}, False), ("plan", {"plan": "unreadable"}, False)):
            with self.subTest(kept=name):
                body = _view([_entry("w", **{**old, **facts})], now=now, paused={"w": paused})
                self.assertEqual(_placed(body), {"in_progress": ["w"]})
        self.assertEqual(_placed(_view([_entry("w", _item("h", "handled"), **old)], now=now)), {"in_progress": ["w"]})

    def test_a_plan_that_is_only_unconfirmed_is_named_never_finished_and_folds_when_quiet(self):
        words = "Plan not confirmed"
        for now, kind in ((5 + work.IDLE_MS - 1, "in_progress"), (5 + work.IDLE_MS, "idle")):
            for settled in (True, False):
                with self.subTest(now=now, settled=settled):
                    body = _view([_entry("w", active=5, plan="unproven", settled=settled)], now=now)
                    row = _rows(body)["w"]
                    self.assertEqual((_placed(body), row["uncertain"], row["summary"], body["partial"]),
                                     ({kind: ["w"]}, words, f"Between units · {words}", False))
        for blocked, facts, paused in (("Pause state unknown", {}, None), ("Change state not confirmed", {"unconfirmed": True}, False),
                                       ("Last activity unknown", {"active": None}, False)):
            with self.subTest(blocked=blocked):
                body = _view([_entry("w", **{"active": 5, "plan": "unproven", **facts})], now=work.IDLE_MS * 2, paused={"w": paused})
                self.assertEqual((_placed(body), _rows(body)["w"]["uncertain"]), ({"in_progress": ["w"]}, f"{blocked} · {words}"))

    def test_doubt_is_named_and_a_failed_read_makes_the_answer_partial(self):
        for facts, paused, words, partial in (
                ({}, None, "Pause state unknown", True), ({"plan": "unreadable"}, False, "Plan could not be read", True),
                ({"unconfirmed": True}, False, "Change state not confirmed", False),
                ({"active": None}, False, "Last activity unknown", False), ({"settled": False}, False, None, False)):
            with self.subTest(words=words):
                body = _view([_entry("w", **facts)], paused={"w": paused})
                self.assertEqual((_rows(body)["w"]["uncertain"], body["partial"]), (words, partial))
                self.assertEqual(_rows(body)["w"]["summary"], " · ".join(filter(None, ["Between units", words])))
        self.assertFalse(_view([_entry("w", closed=True)], paused={"w": None})["partial"])  # history asks for neither

    def test_history_is_left_out_but_its_maintenance_stays_reachable_once(self):
        body = _view([_entry("done", closed=True), _entry("stale", _item("m", "maintenance"), closed=True)],
                     (_loose("lone", "maintenance"), _loose("running", "handled")))
        self.assertEqual(_placed(body), {"maintenance": ["lone", "running", "stale"]})
        self.assertEqual((body["active_count"], body["all_count"], body["decision_count"]), (0, 2, 0))

    def test_decisions_are_counted_by_question_and_named_by_target(self):
        asks = [_item("a", unit="u1"), _item("b", unit="u1"), _item("c", unit="u2"), _item("d"), _item("e", "handled")]
        body = _view([_entry("many", *asks), _entry("two", _item("f"), _item("g")),
                      _entry("unit", _item("h", unit="u"), _item("i", unit="u"), _item("j"), _item("k")),
                      _entry("one", _item("z", label="Plan approval"))], (_loose("q"),))
        rows = _rows(body)
        self.assertEqual({k: (r["decision_count"], r["summary"]) for k, r in rows.items() if k != "q"}, {
            "many": (4, "4 decisions · 2 Units + 1 question"), "two": (2, "2 decisions"),
            "unit": (4, "4 decisions · 1 Unit + 2 questions"), "one": (1, "Plan approval")})
        self.assertEqual([i["id"] for i in rows["many"]["items"]], ["a", "b", "c", "d", "e"])
        self.assertEqual((rows["q"]["workstream"], body["decision_count"], body["all_count"]), (None, 12, 4))

    def test_groups_are_newest_created_first_whatever_the_input_order(self):
        rows = [_entry("b", created=5), _entry("a", created=5), _entry("new", created=9), _entry("undated", created=None)]
        for seed in range(6):
            random.Random(seed).shuffle(rows)
            self.assertEqual(_placed(_view(rows))["finished"], ["new", "a", "b", "undated"])

    def test_a_repository_filter_keeps_unplaceable_decisions_apart(self):
        chosen = work.RepoFilter("api", REPO)
        body = _view([_entry("mine", _item("a")), _entry("other", _item("b"), repo="acme/web"),
                      _entry("unknown", _item("c"), repo=None), _entry("quiet", repo=None)],
                     (_loose("q"), _loose("harness", repo="API"), _loose("web", repo="web"), _loose("m", "maintenance")),
                     repo=chosen)
        self.assertEqual(_placed(body), {"needs_you": ["harness", "mine"]})
        self.assertEqual((body["active_count"], body["all_count"], body["decision_count"]), (2, 1, 2))
        self.assertEqual([r["id"] for r in body["outside"]["rows"]], ["q", "unknown"])
        self.assertEqual((body["outside"]["count"], body["outside"]["decision_count"]), (2, 2))

    def test_the_wire_model_rejects_a_doubled_row_or_a_wrong_count(self):
        body = _view([_entry("a", _item("x")), _entry("b")])
        for name, change in {"active": {"active_count": 2}, "decisions": {"decision_count": 0},
                             "doubled": {"outside": {**body["outside"], "count": 1, "rows": [_rows(body)["b"]]}}}.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                _schema().model_validate({**body, **change})


def _build(cid: str, number: Optional[int], *, age_days: float = 0, status: str = "done", **row: Any) -> dict[str, Any]:
    meta = {} if number is None else {"meta": {"repo": REPO, "pr_number": number}}
    return {"id": cid, "title": f"[build] Unit {cid}", "status": status, "skill": "factonio:build",
            "offset": -age_days * DAY, **meta, **row}


def _merge(workstream: str, number: int) -> None:
    from factonio import trail

    trail.log_decision("land_change", workstream=workstream, repo_slug=REPO, phase="merge", why="merged",
                       evidence={"change_id": number}, result="merged")


@contextlib.contextmanager
def _store() -> Iterator[Path]:
    """One Workstream per case on Hermes's real schema: a decision-heavy one, a quiet settled one, one with a planned
    Unit left, an idle one, a running one, a Done one, and a question outside every Workstream."""
    from factonio import trail
    from factonio.repos import add_repo

    with inbox_fx._home() as home:
        (home / "dev" / "api").mkdir(parents=True)
        add_repo(REPO, local_path=str(home / "dev" / "api"), clone=False, inspect_remote=False)
        insert = inbox_fx._insert
        for name in ("ws-ask", "ws-fin", "ws-left", "ws-idle", "ws-run", "ws-done"):  # a pause state needs a recorded start
            trail.record_transition("start_workstream", workstream=name, phase="build", why="seed", result="spawned")
        insert(home, "ws-ask", [inbox_fx._blocked("t_a1", offset=1), inbox_fx._blocked("t_a2", title="[define] Scope", offset=2)])
        insert(home, "ws-fin", [_build("t_f", 11, age_days=20)])
        insert(home, "ws-left", [_build("t_l", 12, body="- Unit: `core`\n")])
        insert(home, "ws-idle", [_build("t_i", None, age_days=15)])
        insert(home, "ws-run", [_build("t_r", 13, age_days=40, status="running")])
        insert(home, "ws-done", [_build("t_d", 14)])
        insert(home, None, [inbox_fx._blocked("t_q", title="Which legend?")])  # type: ignore[arg-type]
        for name, number in (("ws-fin", 11), ("ws-left", 12), ("ws-done", 14)):
            _merge(name, number)
        spec = home / "plugin-data" / "factonio" / "runs" / "ws-left" / "spec.md"
        spec.parent.mkdir(parents=True)
        spec.write_text(DAG, encoding="utf-8")
        trail.log_decision("close_workstream", workstream="ws-done", phase="merge", why="done", result="done",
                           evidence={"card_ids": ["t_d"]})
        yield home


class TestRoute(unittest.TestCase):
    def _get(self, client: Any, **params: Any) -> Any:
        return client.get(f"{API}/v2/work/active", params=params)

    def test_the_index_agrees_with_the_inbox_and_the_list(self):
        with _store():
            _, client = _client()
            res = self._get(client)
            self.assertEqual(res.status_code, 200, res.text)
            body = res.json()
            inbox = client.get(f"{API}/v2/inbox").json()
            listed = client.get(f"{API}/v2/workstreams").json()
            loose = next(i["id"] for i in inbox["items"] if i["workstream"] is None and i["needs_you"])
            placed = _placed(body)
            self.assertEqual(set(placed["needs_you"]), {"ws-ask", loose})
            self.assertEqual((set(placed["in_progress"]), placed["finished"], placed["idle"]),
                             ({"ws-left", "ws-run"}, ["ws-fin"], ["ws-idle"]))
            self.assertEqual((body["active_count"], body["all_count"]), (4, listed["total_count"]))
            self.assertEqual(body["decision_count"], inbox["summary"]["need_you_count"])
            shown = [i["id"] for r in _rows(body).values() for i in r["items"]]
            self.assertEqual(sorted(shown), sorted(i["id"] for i in inbox["items"]))
            self.assertEqual(_rows(body)["ws-ask"]["decision_count"], 2)
            self.assertEqual(_rows(body)["ws-left"]["progress"], {"done": 1, "total": 2})
            by_name = {w["workstream"]: w for w in listed["workstreams"]}
            for name, row in _rows(body).items():
                if name in by_name:
                    self.assertEqual([row[k] for k in ("title", "repo", "status", "created_ms", "latest_activity_ms")],
                                     [by_name[name][k] for k in ("title", "repo", "status", "created_ms", "latest_activity_ms")])
            self.assertFalse(body["partial"])

    def test_an_unreadable_plan_is_not_an_absent_one(self):
        with _store() as home:
            _, client = _client()
            spec = home / "plugin-data" / "factonio" / "runs" / "ws-fin" / "spec.md"
            spec.mkdir(parents=True)
            body = self._get(client).json()
            row = _rows(body)["ws-fin"]
            self.assertIn("ws-fin", _placed(body)["in_progress"])
            self.assertEqual((row["uncertain"], body["partial"]), ("Plan could not be read", True))
            spec.rmdir()
            self.assertEqual(_placed(self._get(client).json())["finished"], ["ws-fin"])

    def test_an_unconfirmed_plan_is_named_and_folds_only_when_quiet(self):
        malformed = "# Goals\n## Task DAG\n1. core still needed\n"
        with _store() as home:
            inbox_fx._insert(home, "ws-new", [_build("t_n", 15, age_days=2)])
            inbox_fx._insert(home, "ws-known", [_build("t_k", 16, age_days=20, body="- Unit: `core`\n")])
            for name, number in (("ws-new", 15), ("ws-known", 16)):
                _merge(name, number)
            _, client = _client()
            runs = home / "plugin-data" / "factonio" / "runs"
            for name in ("ws-fin", "ws-new", "ws-known"):
                (runs / name).mkdir(parents=True)
            (runs / "ws-known" / "spec.md").write_text(DAG, encoding="utf-8")
            for text in (DAG, malformed):  # the Builds carry no Unit slug, so a valid plan matches none of them
                with self.subTest(text=text):
                    for name in ("ws-fin", "ws-new"):
                        (runs / name / "spec.md").write_text(text, encoding="utf-8")
                    res = self._get(client)
                    self.assertEqual(res.status_code, 200, res.text)
                    body, rows = res.json(), _rows(res.json())
                    self.assertIn("ws-fin", _placed(body)["idle"])
                    self.assertIn("ws-new", _placed(body)["in_progress"])
                    for name in ("ws-fin", "ws-new"):
                        self.assertEqual((rows[name]["uncertain"], rows[name]["summary"]),
                                         ("Plan not confirmed", "Between units · Plan not confirmed"))
                    self.assertFalse(body["partial"])
                    self.assertIn("ws-known", _placed(body)["idle"])  # a known unfinished plan is no doubt
                    self.assertIsNone(rows["ws-known"]["uncertain"])
            for name in ("ws-fin", "ws-new"):
                (runs / name / "spec.md").unlink()
            self.assertEqual(set(_placed(self._get(client).json())["finished"]), {"ws-fin", "ws-new"})

    def test_repository_filter_and_strict_queries(self):
        with _store() as home:
            _, client = _client()
            body = self._get(client, repo="acme-api").json()
            self.assertEqual({r["repo"] for r in _rows(body).values()}, {REPO})
            self.assertTrue(any(r["workstream"] is None for r in body["outside"]["rows"]))
            for url in ("repo=nope", "repo=", "repo=acme-api&repo=acme-api", "limit=5", "status=done"):
                with self.subTest(url=url):
                    res = client.get(f"{API}/v2/work/active?{url}")
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"))
                    self.assertNotIn("nope", res.text)
            self.assertNotIn(str(home), json.dumps(body))

    def test_an_unavailable_store_is_never_an_empty_list(self):
        for store in ("kanban.db", "plugin-data/factonio/trail.db", "plugin-data/factonio/repos.json"):
            with self.subTest(store=store), _store() as home:
                _, client = _client()
                (home / store).write_bytes(b"\x00garbage" * 512)
                memo.clear()
                res = self._get(client)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
                self.assertNotIn(str(home), res.text)

    def test_reads_cost_the_same_number_of_opens_and_pause_reads_whatever_the_size(self):
        from dashboard import work as shell

        def cost(extra: int) -> tuple[int, int]:
            with _store() as home:
                for i in range(extra):
                    inbox_fx._insert(home, f"ws-x{i}", [_build(f"t_x{i}", 100 + i)])
                _, client = _client()
                memo.clear()
                with mock.patch.object(sqlite3, "connect", side_effect=sqlite3.connect) as opened, \
                        mock.patch.object(shell._orchestrator, "listed_paused", side_effect=shell._orchestrator.listed_paused) as paused:
                    self.assertEqual(self._get(client).json()["all_count"], 6 + extra)
                return opened.call_count, paused.call_count

        self.assertEqual(cost(1), cost(25))

    def test_concurrent_reads_return_one_answer(self):
        with _store():
            _, client = _client()
            memo.clear()
            with ThreadPoolExecutor(6) as pool:
                bodies = list(pool.map(lambda _: self._get(client).json(), range(12)))
            self.assertTrue(all(b == bodies[0] for b in bodies))


# What the focused control's outline covers: another text (or its own, for an inset one) under the ring, or a clip.
OUTLINE_JS = r"""(() => { const a = document.activeElement, pane = a.closest('.fc2-work-list, .fc2-work-detail'); if (!pane) return null;
  const cs = getComputedStyle(a), o = parseFloat(cs.outlineOffset), w = parseFloat(cs.outlineWidth), r = a.getBoundingClientRect();
  if (cs.outlineStyle === 'none') return { name: a.dataset.action, covered: [], clipped: null };  // a list Unit's row draws its ring
  const grow = d => ({ l: r.left - d, t: r.top - d, r: r.right + d, b: r.bottom + d }), outer = grow(o + w), inner = grow(o), covered = [];
  const texts = document.createTreeWalker(pane, NodeFilter.SHOW_TEXT);
  while (texts.nextNode()) { const n = texts.currentNode, box = document.createRange(); box.selectNodeContents(n);
    if (!n.data.trim() || n.parentElement.closest('.fc2-sr-only, .fc2-work-bar .fc2-label, option, [hidden]')) continue;
    for (const q of box.getClientRects()) { const pad = Math.max(0, (q.height - 13) / 2), cut = n.parentElement.closest('.fc2-wrow-title, .fc2-wrow-sub')?.getBoundingClientRect();
      const t = { l: q.left, r: Math.min(q.right, cut?.right ?? q.right), t: q.top + pad, b: q.bottom - pad };
      const touches = t.l < outer.r && t.r > outer.l && t.t < outer.b && t.b > outer.t, inside = t.l >= inner.l - .5 && t.r <= inner.r + .5 && t.t >= inner.t - .5 && t.b <= inner.b + .5;
      if (touches && !inside) covered.push(n.data.slice(0, 40)); } }
  const clip = [...(function* () { for (let e = a.parentElement; e; e = e.parentElement) yield e; })()].find(e => { const s = getComputedStyle(e), x = e.getBoundingClientRect();
    return !(s.overflowX === 'visible' && s.overflowY === 'visible') && (outer.l < x.left - .5 || outer.r > x.left + e.clientLeft + e.clientWidth + .5 || outer.t < x.top - .5 || outer.b > x.bottom + .5); });
  return { name: a.dataset.action ?? a.className, covered, clipped: clip?.className ?? null }; })()"""
STATE_JS = r"""(() => { const q = s => document.querySelector(s), l = q('.fc2-work-list'), d = q('.fc2-work-detail'), p = q('.fc2-page'), a = document.activeElement;
  return { list: l.scrollTop, detail: d.scrollTop, row: a.dataset?.row ?? null, focus: a.className, shown: [l, d].map(e => e.getClientRects().length > 0),
    scrolls: [l, d].map(e => e.scrollHeight > e.clientHeight), page: [p.scrollHeight > p.clientHeight, p.scrollWidth > p.clientWidth, document.documentElement.scrollWidth > innerWidth],
    head: q('.fc2-insp-head')?.textContent ?? null, heights: [...new Set([...document.querySelectorAll('.fc2-wrow:not([data-one])')].map(e => e.getBoundingClientRect().height))],
    moves: [...document.querySelectorAll('.fc2-work *')].flatMap(e => [null, '::before', '::after'].map(x => getComputedStyle(e, x)))
      .filter(s => s.animationName !== 'none' || !(s.transitionDuration === '0s' || s.transitionProperty === 'none')).length }; })()"""
# Whether the view switch and the Repository filter are what is painted there, inside the list pane.
BAR_JS = r"""(() => { const l = document.querySelector('.fc2-work-list'), p = l.getBoundingClientRect();
  return [l.scrollTop, ...[...l.querySelectorAll('.fc2-work-bar :is(button, select)')].map(e => { const r = e.getBoundingClientRect();
    return r.top >= p.top && r.bottom <= p.bottom && document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)?.closest('button, select') === e; })]; })()"""
# The focused list control: its name, the list's scroll and whether its top and bottom edges are painted, not covered.
EDGES_JS = r"""(() => { const a = document.activeElement, r = a.getBoundingClientRect(), l = a.closest('.fc2-work-list');
  return { name: a.dataset.row ?? a.dataset.filter ?? a.textContent, scroll: l?.scrollTop ?? null, bar: a.closest('.fc2-work-bar') !== null,
    seen: [r.top + 1, r.bottom - 1].every(y => a.contains(document.elementFromPoint(r.left + r.width / 2, y))) }; })()"""
# The detail's blocks from top to bottom, by where they are painted.
ORDER_JS = r"""(() => { const d = document.querySelector('.fc2-work-detail'), at = { title: '.fc2-insp-head h2', badge: '.fc2-insp-head .fc2-badge', resume: ':is([data-action=resume], [data-action=confirm-resume])',
  decisions: '[data-section=decisions-needed]', details: '.fc2-pause-groups', stages: '.fc2-stepper' };
  return Object.entries(at).map(([name, s]) => [name, d.querySelector(s)?.getBoundingClientRect().top ?? -1]).sort((a, b) => a[1] - b[1]).map(([name]) => name); })()"""
OPEN_JS = "document.querySelector('[data-section=finished] .fc2-disc-btn').click()"
FOCUS_JS = "[...document.querySelectorAll('[data-section=finished] .fc2-wrow')][30].focus()"


class TestPanesInChromium(unittest.TestCase):
    """The `work-active` scene under the host's real React."""

    @classmethod
    def setUpClass(cls) -> None:
        def run(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
            return {(w, theme): cls._visit(page, f"{base}/__harness/dashboard.html?tab=work&scene=work-active&theme={theme}", w, h)
                    for w, h, theme in ((1440, 900, "dark"), (1440, 900, "light"), (650, 850, "dark"), (650, 850, "light"))}

        cls.seen = _probe("real", run)

    @staticmethod
    def _visit(page: Any, url: str, width: int, height: int) -> dict[str, Any]:
        page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
        page.goto(url)
        page.settle(500)
        out: dict[str, Any] = {"first": page.evaluate(STATE_JS), "outlines": []}
        if width > 1000:
            out["order"] = [page.evaluate(ORDER_JS)]
            for action in ("resume", "cancel-resume"):
                page.evaluate(f"document.querySelector('.fc2-work-detail [data-action={action}]').click()")
                page.settle(100)
                out["order"].append(page.evaluate(ORDER_JS))
        page.evaluate("document.querySelector('.fc2-tab[aria-selected=true]').focus()")
        for _ in range(60):
            page.press("Tab", 10)
            ring = page.evaluate(OUTLINE_JS)
            if ring is None:
                break
            out["outlines"].append(ring)
        page.evaluate("document.querySelector('.fc2-work-detail').scrollTop = 400")
        page.evaluate(OPEN_JS)
        page.settle(100)
        page.evaluate(FOCUS_JS)
        page.settle(100)
        out["before"] = page.evaluate(STATE_JS)
        page.press("Enter", 400)
        out["picked"] = page.evaluate(STATE_JS)
        page.evaluate("history.back()" if width > 1000 else "document.querySelector('[data-action=back-to-work]').click()")
        page.settle(400)
        out["back"] = page.evaluate(STATE_JS)
        if width > 1000:
            top = "document.querySelector('.fc2-work-list').scrollTop"
            out["bar"] = [page.evaluate(f"{top} = {y}; {BAR_JS}") for y in (0, 30, 700, 99_999)]
            page.evaluate("[...document.querySelectorAll('.fc2-work-list .fc2-wrow')].at(-1).focus()")
            out["back_tab"] = []
            for _ in range(120):
                out["back_tab"].append(page.evaluate(EDGES_JS))
                if out["back_tab"][-1]["bar"]:
                    break
                for kind in ("rawKeyDown", "keyUp"):  # Shift+Tab
                    page.send("Input.dispatchKeyEvent", {"type": kind, "key": "Tab", "code": "Tab", "windowsVirtualKeyCode": 9, "modifiers": 8})
                page.settle(10)
        return out

    def test_panes_scroll_apart_the_page_never_does_and_nothing_moves_by_itself(self):
        for at, seen in self.seen.items():
            with self.subTest(at=at):
                first = seen["first"]
                self.assertEqual((first["page"], first["moves"], first["heights"]), ([False, False, False], 0, [49]))
                self.assertEqual((first["row"], first["shown"]), (None, [True, at[0] == 1440]))
                if at[0] == 1440:
                    self.assertEqual(first["scrolls"], [True, True])

    def test_a_picked_row_keeps_list_place_and_focus_beside_the_detail(self):
        for theme in ("dark", "light"):
            with self.subTest(theme=theme):
                before, picked, back = (self.seen[(1440, theme)][k] for k in ("before", "picked", "back"))
                self.assertGreater(before["list"], 0)
                self.assertGreater(before["detail"], 0)
                self.assertEqual((picked["list"], picked["row"], picked["detail"]), (before["list"], before["row"], 0))
                self.assertIn("Finished", picked["head"])
                self.assertNotIn("Waiting", picked["head"])
                self.assertEqual((back["list"], back["row"]), (before["list"], before["row"]))

    def test_the_view_and_repository_stay_in_view_and_never_cover_a_focused_row(self):
        for theme in ("dark", "light"):
            with self.subTest(theme=theme):
                seen = self.seen[(1440, theme)]
                self.assertEqual([at[1:] for at in seen["bar"]], [[True] * 3] * 4)
                self.assertGreater(seen["bar"][-1][0], 1_000)
                *rows, last = seen["back_tab"]
                self.assertGreater(len(rows), 60)
                self.assertEqual([r["name"] for r in seen["back_tab"] if not r["seen"]], [])
                self.assertEqual((last["name"], last["bar"]), ("repo", True))

    def test_a_paused_workstreams_decisions_come_before_its_pause_details(self):
        for theme in ("dark", "light"):
            with self.subTest(theme=theme):  # as opened, while Resume asks for its confirmation, and after Cancel
                self.assertEqual(self.seen[(1440, theme)]["order"], [["title", "badge", "resume", "decisions", "details", "stages"]] * 3)

    def test_one_column_shows_the_detail_then_returns_to_the_row(self):
        for theme in ("dark", "light"):
            with self.subTest(theme=theme):
                before, picked, back = (self.seen[(650, theme)][k] for k in ("before", "picked", "back"))
                self.assertEqual((picked["shown"], picked["focus"]), ([False, True], "fc2-work-detail"))
                self.assertGreater(before["list"], 0)
                self.assertEqual((back["shown"], back["list"], back["row"]), ([True, False], before["list"], before["row"]))

    def test_no_focus_outline_covers_or_loses_text(self):
        for at, seen in self.seen.items():
            with self.subTest(at=at):
                self.assertGreater(len(seen["outlines"]), 12)
                self.assertEqual([o for o in seen["outlines"] if o["covered"] or o["clipped"]], [])


if __name__ == "__main__":
    unittest.main()
