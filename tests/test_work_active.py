"""`GET /v2/work/active`: the Work tab's index. Every Workstream once and in one group, every pending decision counted and
reachable, and no group that claims more than the stores prove."""

from __future__ import annotations

import contextlib
import json
import random
import sqlite3
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.projections import memo, work  # noqa: E402
from tests._repo_fixtures import definition, record_board, seed_plan  # noqa: E402
from factonio.projections.work_facts import plan_state, work_facts  # noqa: E402
from factonio.projections.workstream_pause import with_pause  # noqa: E402
from tests import test_v2_inbox as inbox_fx  # noqa: E402
from tests.test_desktop_rail_chromium import _probe  # noqa: E402
from tests.test_v2_workstreams import API, _card, _client, _facts, _gate  # noqa: E402

REPO = "acme/api"
DAY = 86_400
DAG = definition("core", "docs", dependencies={"docs": ["core"]})
ONE = definition("core")
QUIET = {"live": False, "running": False, "settled": True, "unconfirmed": False, "plan": "absent", "undated_ms": 0}


def _item(name: str, lane: str = "needs_you", unit: Optional[str] = None, label: str = "Decision") -> dict[str, Any]:
    return {"id": name, "unit_key": unit, "lane": lane, "label": label}


def _entry(name: str, *items: dict[str, Any], created: Optional[int] = 1_000, active: Optional[int] = 1_000,
           repo: Optional[str] = REPO, closed: bool = False, **facts: Any) -> dict[str, Any]:
    return {"id": name, "workstream": name, "title": name.title(), "repo": repo, "status": "done" if closed else "waiting",
            "status_label": "Done" if closed else "Waiting", "created_ms": created, "latest_activity_ms": active,
            "progress": None, "line": "Between units", "closed": closed, "facts": {**QUIET, **facts}, "items": list(items)}


def _loose(name: str, lane: str = "needs_you", repo: Optional[str] = None) -> dict[str, Any]:
    return {**_entry(name, _item(name, lane), repo=repo), "id": f"item:{name}", "workstream": None, "status": None, "latest_activity_ms": None}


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
                ("absent", (None, None, 1, None, True)), ("absent", (None, 1, 1, None, True)),
                ("complete", (plan("a", "b"), 2, 2, DAG, True)), ("left", (plan("a", None), None, 1, DAG, True)),
                ("left", (None, 2, 1, None, True)), ("left", (plan("a"), 2, 1, DAG, True)),
                ("unproven", (None, None, 2, DAG, True)), ("unproven", (None, 2, 2, DAG, True)),
                ("unproven", (None, 3, 1, DAG, True)),
                ("unreadable", (None, None, 1, None, False))):
            with self.subTest(want=want, args=args):
                plan_view, count, started, spec, readable = args
                self.assertEqual(plan_state(plan_view, count, started, spec and spec["units"], readable), want)

    def test_last_activity_is_the_newest_recorded_time_and_an_unrecorded_one_is_bounded_or_open(self):
        def iso(at: float) -> str:
            return datetime.fromtimestamp(at, timezone.utc).isoformat()

        old, new = 1_800_000_000, 1_800_500_000
        merged = {"id": "d", "ts": iso(new), "decision": "land_change", "result": "merged", "is_superseded": False}
        design = {**merged, "decision": "approve_design", "result": None}
        run = {"started_at": old, "ended_at": old + 9}
        done = _card("t1", "build", "done", old)
        gate = {**_gate(at=iso(new)), "state": "merged"}
        blocked = _card("t1", "build", "blocked", old, block_kind="transient")
        at = new * 1000
        for name, want, card, kw in (
                ("completion", (at, 0), {**done, "completed_at": new}, {}),
                ("start", (at + 5000, 0), {**done, "started_at": new, "completed_at": new + 5}, {}),
                ("run start", (at, 0), {**done, "status": "running", "completed_at": None}, {"runs": {"t1": [run, {"started_at": new, "ended_at": None}]}}),
                ("run end", (at, 0), {**done, "completed_at": None}, {"runs": {"t1": [run, {"started_at": old, "ended_at": new}]}}),
                ("landing", (at, 0), done, {"meta": {"governing_trail": [merged]}}),
                ("landing of another Workstream's row", (at, 0), done, {"meta": {"merged_prs": [{"repo": REPO, "number": 7, "ts": iso(new)}]}}),
                ("design decision", (at, 0), done, {"meta": {"governing_trail": [design]}}),
                ("receipt", (at, 0), done, {"receipts": [{"ts": iso(new)}]}),
                ("block", (at, 0), blocked, {"block_reasons": {"t1": {"event": {"created_ms": at}, "rows": []}}}),
                ("answer", (at, 0), blocked, {"block_reasons": {"t1": {"event": {"created_ms": old * 1000}, "rows": [{"ts_ms": at}]}}}),
                ("block of another Workstream", (old * 1000 + 5000, 0), done, {"block_reasons": {"t9": {"event": {"created_ms": at}, "rows": []}}}),
                ("queued, never ran", (old * 1000, 0), _card("t1", "build", "todo", old, started_at=None), {}),
                ("settled outside Factonio", (old * 1000 + 5000, at), done, {"meta": {"change_gates": [gate]}}),
                ("settled here too", (old * 1000 + 5000, 0), done, {"meta": {"change_gates": [gate], "merged_prs": [{"repo": REPO, "number": 7, "ts": iso(old)}]}}),
                ("no completion time", (old * 1000, None), {**done, "completed_at": None}, {}),
                ("no block time", (old * 1000, None), blocked, {}),
                ("back in the queue", (old * 1000 + 9000, None), _card("t1", "build", "ready", old), {"runs": {"t1": [run]}}),
                ("unblocked before it ran", (old * 1000, None), _card("t1", "build", "ready", old, started_at=None, block_kind="transient"), {}),
                ("landings unread", (old * 1000 + 5000, None), done, {"meta": {"governing_trail": None}}),
                ("no times", (None, None), {**done, "created_at": None, "started_at": None, "completed_at": float("inf")}, {})):
            with self.subTest(name=name):
                detail, more = inbox_fx.ws.project_view(_facts([card], **kw))
                self.assertEqual((detail["latest_activity_ms"], more["work"].get("undated_ms", "not served")), want)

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

    def test_old_work_that_may_have_moved_since_stays_visible_until_that_is_fourteen_days_ago(self):
        words, now = "Last activity not confirmed", work.IDLE_MS * 2
        for undated, kind, said in ((None, "in_progress", words), (now - work.IDLE_MS + 1, "in_progress", words), (now - work.IDLE_MS, "idle", None)):
            for plan, more in (("left", None), ("unproven", "Plan not confirmed")):
                with self.subTest(undated=undated, plan=plan):
                    body = _view([_entry("w", active=5, plan=plan, undated_ms=undated)], now=now)
                    self.assertEqual((_placed(body), _rows(body)["w"]["uncertain"], body["partial"]),
                                     ({kind: ["w"]}, " · ".join(filter(None, [said, more])) or None, False))
        fresh = _rows(_view([_entry("w", active=now, plan="left", undated_ms=None)], now=now))["w"]
        self.assertIsNone(fresh["uncertain"])  # known to be recent: nothing hangs on it
        body = _view([_entry("w", active=5, undated_ms=None)], now=now)
        self.assertEqual((_placed(body), _rows(body)["w"]["summary"], _rows(body)["w"]["uncertain"]), ({"finished": ["w"]}, "Finished", None))

    def test_a_workstream_named_like_a_loose_item_keeps_its_own_row(self):
        twin = _entry("reply_blocked-1", _item("a"))
        body = _view([twin, _entry("z", _item("b"))], (_loose("reply_blocked-1"), _loose("q")))
        self.assertEqual(_placed(body)["needs_you"], ["item:q", "item:reply_blocked-1", "reply_blocked-1", "z"])
        self.assertEqual((body["active_count"], body["decision_count"]), (4, 4))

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
        self.assertEqual(_placed(body), {"maintenance": ["item:lone", "item:running", "stale"]})
        self.assertEqual((body["active_count"], body["all_count"], body["decision_count"]), (0, 2, 0))

    def test_decisions_are_counted_by_question_and_named_by_target(self):
        asks = [_item("a", unit="u1"), _item("b", unit="u1"), _item("c", unit="u2"), _item("d"), _item("e", "handled")]
        body = _view([_entry("many", *asks), _entry("two", _item("f"), _item("g")),
                      _entry("unit", _item("h", unit="u"), _item("i", unit="u"), _item("j"), _item("k")),
                      _entry("one", _item("z", label="Plan approval"))], (_loose("q"),))
        rows = _rows(body)
        self.assertEqual({k: (r["decision_count"], r["summary"]) for k, r in rows.items() if k != "item:q"}, {
            "many": (4, "4 decisions · 2 Units + 1 question"), "two": (2, "2 decisions"),
            "unit": (4, "4 decisions · 1 Unit + 2 questions"), "one": (1, "Plan approval")})
        self.assertEqual([i["id"] for i in rows["many"]["items"]], ["a", "b", "c", "d", "e"])
        self.assertEqual((rows["item:q"]["workstream"], body["decision_count"], body["all_count"]), (None, 12, 4))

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
        self.assertEqual(_placed(body), {"needs_you": ["item:harness", "mine"]})
        self.assertEqual((body["active_count"], body["all_count"], body["decision_count"]), (2, 1, 2))
        self.assertEqual([r["id"] for r in body["outside"]["rows"]], ["item:q", "unknown"])
        self.assertEqual((body["outside"]["count"], body["outside"]["decision_count"]), (2, 2))

    def test_a_failed_read_of_a_row_outside_the_filter_makes_the_answer_partial(self):
        ask, unread = _item("q"), {"plan": "unreadable"}
        for name, entry, paused, partial in (
                ("plan", _entry("w", ask, repo=None, **unread), False, True), ("pause", _entry("w", ask, repo=None), None, True),
                ("closed", _entry("w", ask, repo=None, closed=True, **unread), None, False),
                ("unproven", _entry("w", ask, repo=None, plan="unproven"), False, False), ("readable", _entry("w", ask, repo=None), False, False),
                ("not shown", _entry("w", repo=None, **unread), None, False), ("elsewhere", _entry("w", ask, repo="acme/web", **unread), None, False)):
            with self.subTest(name=name):
                body = _view([_entry("mine"), entry], (_loose("lone"),), paused={"w": paused}, repo=work.RepoFilter("api", REPO))
                self.assertEqual((body["partial"], body["all_count"], body["decision_count"]), (partial, 1, 0))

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


def _insert(home: Path, workstream: Optional[str], rows: list[dict[str, Any]]) -> None:
    """Cards as Hermes keeps them: a done one has its completion time."""
    inbox_fx._insert(home, workstream, rows)  # type: ignore[arg-type]
    if workstream and (report := next((row["meta"] for row in rows if row.get("meta", {}).get("pr_number")
                                       and row.get("status") == "done"), None)):
        record_board(home / "kanban.db", workstream, report["repo"])
    with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
        conn.execute("UPDATE tasks SET completed_at = started_at + 5 WHERE status = 'done' AND completed_at IS NULL")


def _start(*names: str) -> None:
    """A recorded start: without one a Workstream's pause state is unknown."""
    from factonio.orchestrator.run_documents import record_request

    for name in names:
        record_request(name, None, mode=None, first_card=True, title=name, request="seed", repo="acme-api", repository=REPO)


def _set(home: Path, card: str, **ages: Optional[float]) -> None:
    """Card times by their age in seconds."""
    now = time.time()
    with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
        for column, age in ages.items():
            conn.execute(f"UPDATE tasks SET {column} = ? WHERE id = ?", (None if age is None else now - age, card))


def _forge(workstream: str, number: int, state: str) -> None:
    """What the forge last said of the Change of ``workstream``."""
    from factonio.trail.gate_snapshots import capture_gate_snapshot

    if state == "CLOSED":
        from factonio.ledger import closures
        action = closures.request(workstream, "close_change", "owner", repo=REPO, change_id=number)
        closures.settle(action, dict(workstream=workstream, repo_slug=REPO, card_id="", result="abandoned",
                                     evidence=dict(change_id=number, change_closed=True, repo=REPO)))
    url = f"https://github.com/{REPO}/pull/{number}"
    gate = {"ok": True, "repo": REPO, "url": url, "state": state, "head_sha": "a" * 40, "head_rollup_state": "SUCCESS", "check_details": []}
    assert capture_gate_snapshot(gate, repo_slug="acme-api", forge="github", change_id=number, url=url, now=datetime.now(timezone.utc)), workstream


def _merge(workstream: str, number: int, age_days: float = 0) -> None:

    from factonio.foundation.vocabulary import iso

    at = iso(datetime.fromtimestamp(time.time() - age_days * DAY, timezone.utc))
    with mock.patch("factonio.ledger.store.now_iso", return_value=at):
        from tests._landing import landing
        landing(workstream=workstream, repo_slug=REPO, phase="merge", why="merged",
                           evidence={"change_id": number}, result="merged")


@contextlib.contextmanager
def _store() -> Iterator[Path]:
    """One Workstream per case on Hermes's real schema: a decision-heavy one, a quiet settled one, one with a planned
    Unit left, an idle one, a running one, a Done one, and a question outside every Workstream."""
    from factonio.repos import add_repo

    with inbox_fx._home() as home:
        (home / "dev" / "api").mkdir(parents=True)
        add_repo(REPO, local_path=str(home / "dev" / "api"), clone=False, inspect_remote=False)
        _start("ws-fin", "ws-left", "ws-idle", "ws-run", "ws-done")
        from factonio.orchestrator.run_documents import record_request
        record_request("ws-ask", None, mode=None, first_card=True, title="ws-ask", request="seed", repo=None, repository=None)
        _insert(home, "ws-ask", [inbox_fx._blocked("t_a1", offset=1), inbox_fx._blocked("t_a2", title="[define] Scope", offset=2)])
        _insert(home, "ws-fin", [_build("t_f", 11, age_days=20)])
        _insert(home, "ws-left", [_build("t_l", 12, body="- Unit: `core`\n")])
        _insert(home, "ws-idle", [_build("t_i", None, age_days=15)])
        _insert(home, "ws-run", [_build("t_r", 13, age_days=40, status="running")])
        _insert(home, "ws-done", [_build("t_d", 14)])
        _insert(home, None, [inbox_fx._blocked("t_q", title="Which legend?")])
        for name, number, age in (("ws-fin", 11, 20), ("ws-left", 12, 0), ("ws-done", 14, 0)):
            _merge(name, number, age)
        seed_plan("ws-left", DAG)
        from factonio.orchestrator.decisions import record_command
        record_command("ws-done", "done", "owner", {"card_ids": ["t_d"]}, note="done")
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
            loose = "item:" + next(i["id"] for i in inbox["items"] if i["workstream"] is None and i["needs_you"])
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
            _start("ws-closed")
            _insert(home, "ws-closed", [_build("t_closed", 21, body="- Unit: `core`\n")])
            _forge("ws-closed", 21, "CLOSED")  # eligible for review, not automatically Done
            spec = seed_plan("ws-closed", ONE)
            saved = spec.rename(home / "saved.md")
            body = self._get(client).json()
            row = _rows(body)["ws-closed"]
            self.assertIn("ws-closed", _placed(body)["in_progress"])
            self.assertEqual((row["uncertain"], body["partial"]), ("Plan could not be read", True))
            saved.rename(spec)
            self.assertCountEqual(_placed(self._get(client).json())["finished"], ["ws-closed", "ws-fin"])

    def test_a_failed_read_outside_the_filter_is_partial(self):
        with _store() as home:
            _start("ws-lost")
            _insert(home, "ws-lost", [inbox_fx._blocked("t_lost")])
            (home / "dev" / "web").mkdir()
            from factonio.repos import add_repo

            add_repo("acme/web", local_path=str(home / "dev" / "web"), clone=False, inspect_remote=False)
            api, client = _client()
            real = api._orchestrator.listed_paused
            entry = work._workstream_entry

            def unknown_repo(*args: Any, **kwargs: Any) -> Any:
                # A recorded plan always names a repo. Simulate losing only that association at the filter.
                row = entry(*args, **kwargs)
                return {**row, "repo": None} if row["id"] == "ws-lost" else row

            def read(slug: str = "acme-api", unknown: str = "") -> tuple[Any, ...]:
                with mock.patch.object(work, "_workstream_entry", unknown_repo), \
                        mock.patch.object(api._orchestrator, "listed_paused", lambda names: {**real(names), **({unknown: None} if unknown else {})}):
                    res = self._get(client, repo=slug)
                self.assertEqual(res.status_code, 200, res.text)
                body = res.json()
                self.assertTrue(any(r["workstream"] is None for r in body["outside"]["rows"]))  # the loose question
                return body["partial"], [r["id"] for r in body["outside"]["rows"] if r["workstream"]], body["outside"]["count"], body["all_count"]

            api_all, web_all = read()[3], read("acme-web")[3]
            count = 3
            self.assertEqual((read()[0], set(read()[1]), read()[2]), (False, {"ws-lost", "ws-ask"}, count))
            self.assertEqual((read(unknown="ws-lost")[0], read(unknown="ws-lost")[2:]), (True, (count, api_all)))
            spec = seed_plan("ws-lost", DAG)
            saved = spec.rename(home / "saved.md")
            self.assertEqual((read()[0], read()[2:]), (True, (count, api_all)))
            self.assertTrue(read("acme-web")[0])
            saved.rename(spec)
            self.assertEqual((read()[0], read()[2:]), (False, (count, api_all)))
            _insert(home, "ws-lost", [_build("t_unstamped", 19)])  # readable but unconfirmed
            self.assertEqual((read()[0], read()[2:]), (False, (count, api_all)))
            seed_plan("ws-fin", DAG).unlink()  # of the other Repository
            self.assertEqual((read("acme-web")[0], read("acme-web")[3], read()[0]), (False, web_all, True))

    def test_the_detail_and_the_history_say_finished_by_their_own_read(self):
        with _store() as home:
            api, client = _client()
            real = api._orchestrator.listed_paused

            def said() -> dict[str, tuple[Any, ...]]:
                memo.clear()
                listed = {w["workstream"]: w for w in client.get(f"{API}/v2/workstreams").json()["workstreams"]}
                index = _placed(self._get(client).json()).get("finished", [])
                out = {}
                for name, w in listed.items():
                    detail = client.get(f"{API}/v2/workstreams/{name}").json()
                    self.assertEqual((w["finished"], detail["finished"]), (name in index, name in index), name)
                    out[name] = (detail["finished"], detail["status"], detail["status_label"], detail["latest_activity_ms"])
                return out

            before = said()
            self.assertEqual([n for n, s in before.items() if s[0]], ["ws-fin"])
            self.assertEqual(before["ws-fin"][1:3], ("waiting", "Waiting"))  # the served status is not changed
            _insert(home, "ws-planned", [_build("t_p", 21, age_days=1, body="- Unit: `core`\n")])
            _start("ws-planned")
            _forge("ws-planned", 21, "CLOSED")
            seed_plan("ws-planned", ONE)
            whole = said()["ws-planned"]
            seed_plan("ws-planned", DAG)  # one more Unit, and nothing else
            edited = said()["ws-planned"]
            self.assertEqual((whole[0], edited[0], edited[1:]), (True, False, whole[1:]))
            with mock.patch.object(api._orchestrator, "listed_paused", lambda names, *a: {**real(names, *a), **({"ws-fin": None} if "ws-fin" in names else {})}):
                self.assertFalse(said()["ws-fin"][0])
        for paused, finished in ((False, True), (True, False), (None, False)):
            self.assertIs(with_pause({"finished": True}, paused)["finished"], finished)

    def test_an_unconfirmed_plan_is_named_and_folds_only_when_quiet(self):
        with _store() as home:
            _insert(home, "ws-new", [_build("t_n", 15, age_days=2)])
            _insert(home, "ws-known", [_build("t_k", 16, age_days=20, body="- Unit: `core`\n")])
            _start("ws-new", "ws-known")
            for name in ("ws-fin", "ws-new"):
                record_board(home / "kanban.db", name, REPO)
            for name, number, age in (("ws-new", 15, 2), ("ws-known", 16, 20)):
                _merge(name, number, age)
            _, client = _client()
            seed_plan("ws-known", DAG)
            self.assertEqual(set(_placed(self._get(client).json())["finished"]), {"ws-fin", "ws-new"})
            for text in (DAG, ONE):  # the Builds carry no Unit slug, even when counts agree
                with self.subTest(text=text):
                    for name in ("ws-fin", "ws-new"):
                        seed_plan(name, text)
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

    def test_quiet_is_judged_by_the_newest_recorded_activity_and_the_detail_shows_the_same_time(self):
        old, minute = 20 * DAY, 60
        with _store() as home:
            for name, number in (("ws-just", None), ("ws-old", None), ("ws-new", None), ("ws-again", None), ("ws-open", None), ("ws-landed", 17), ("ws-finnow", 18)):
                _start(name)
                _insert(home, name, [_build(f"t_{name[3:]}", number, age_days=20)])
            _set(home, "t_just", completed_at=minute)
            _set(home, "t_old", completed_at=19 * DAY)
            _set(home, "t_new", started_at=2 * DAY, completed_at=minute)
            _set(home, "t_open", completed_at=None)
            _set(home, "t_finnow", completed_at=minute)
            now = time.time()
            with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:  # blocked, resumed, stopped again
                conn.execute("UPDATE tasks SET status = 'ready', completed_at = NULL WHERE id = 't_again'")
                for start, end in ((old, old - 5), (minute * 2, minute)):
                    conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome) VALUES "
                                 "('t_again', 'factonio', 'reclaimed', ?, ?, 'reclaimed')", (now - start, now - end))
            _merge("ws-landed", 17)
            _merge("ws-finnow", 18)
            seed_plan("ws-landed", ONE)
            _, client = _client()
            res = self._get(client)
            self.assertEqual(res.status_code, 200, res.text)
            body, rows = res.json(), _rows(res.json())
            kinds = {name: kind for kind, names in _placed(body).items() for name in names}
            self.assertEqual({n: kinds[n] for n in ("ws-just", "ws-old", "ws-new", "ws-again", "ws-landed", "ws-open", "ws-finnow", "ws-fin")}, {
                "ws-just": "in_progress", "ws-old": "idle", "ws-new": "in_progress", "ws-again": "in_progress", "ws-landed": "in_progress",
                "ws-open": "in_progress", "ws-finnow": "finished", "ws-fin": "finished"})
            self.assertEqual({n: rows[n]["uncertain"] for n in ("ws-just", "ws-old", "ws-again", "ws-landed", "ws-open")}, {
                "ws-just": None, "ws-old": None, "ws-again": None, "ws-landed": "Plan not confirmed", "ws-open": "Last activity not confirmed"})
            for name in ("ws-just", "ws-again", "ws-landed"):
                self.assertLess(now * 1000 - rows[name]["latest_activity_ms"], 2 * minute * 1000)
            for name, row in rows.items():
                if row["workstream"] is not None:
                    self.assertEqual(client.get(f"{API}/v2/workstreams/{name}").json()["latest_activity_ms"], row["latest_activity_ms"])

    def test_the_fourteenth_day_is_counted_from_the_completion(self):
        with _store() as home:
            _start("ws-edge")
            _insert(home, "ws-edge", [_build("t_edge", None, age_days=20)])
            done = 1_800_000_000
            with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
                conn.execute("UPDATE tasks SET created_at = ?, started_at = ?, completed_at = ? WHERE id = 't_edge'", (done - DAY, done - DAY, done))
            api, client = _client()
            for after, kind in ((14 * DAY - 0.001, "in_progress"), (14 * DAY, "idle")):
                with self.subTest(after=after), mock.patch.object(api._work, "time", mock.Mock(time=mock.Mock(return_value=done + after))):
                    self.assertIn("ws-edge", _placed(self._get(client).json())[kind])

    def test_a_workstream_may_be_named_like_a_loose_question(self):
        with _store() as home:
            _, client = _client()
            loose = next(r for r in _rows(self._get(client).json()).values() if r["workstream"] is None)
            twin = loose["items"][0]["id"]
            _insert(home, twin, [_build("t_twin", None)])
            res = self._get(client)
            self.assertEqual(res.status_code, 200, res.text)
            rows = _rows(res.json())
            self.assertEqual((rows[twin]["workstream"], rows[loose["id"]]["items"][0]["id"]), (twin, twin))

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
        for store in ("kanban.db", "plugin-data/factonio/ledger.db", "plugin-data/factonio/repos.json"):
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
                    _insert(home, f"ws-x{i}", [_build(f"t_x{i}", 100 + i)])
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
  decisions: '[data-section=decisions-needed]', details: '.fc2-pause-groups', units: '[data-section=units]', before: '[data-section=before-build]' };
  return Object.entries(at).map(([name, s]) => [name, d.querySelector(s)?.getBoundingClientRect().top ?? -1]).sort((a, b) => a[1] - b[1]).map(([name]) => name); })()"""
# The focused pane's own ring: its look, and any text of the page it touches or clip that cuts it.
PANE_RING_JS = r"""(() => { const a = document.activeElement, cs = getComputedStyle(a), r = a.getBoundingClientRect(), w = parseFloat(cs.outlineWidth), o = parseFloat(cs.outlineOffset);
  if (!a.matches('.fc2-work-list, .fc2-work-detail')) return { pane: null, focus: a.className };
  const outer = { l: r.left - o - w, t: r.top - o - w, r: r.right + o + w, b: r.bottom + o + w }, inner = { l: r.left - o, t: r.top - o, r: r.right + o, b: r.bottom + o }, covered = [];
  const texts = document.createTreeWalker(document.querySelector('.fc2-page'), NodeFilter.SHOW_TEXT);
  while (texts.nextNode()) { const n = texts.currentNode, box = document.createRange(); box.selectNodeContents(n);
    if (!n.data.trim() || n.parentElement.closest('.fc2-sr-only, .fc2-label, option, [hidden]')) continue;
    for (const q of box.getClientRects()) { const row = n.parentElement.closest('.fc2-wrow-title, .fc2-wrow-sub')?.getBoundingClientRect(), pane = n.parentElement.closest('.fc2-work-list, .fc2-work-detail')?.getBoundingClientRect();
      const t = { l: Math.max(q.left, pane?.left ?? 0), r: Math.min(q.right, pane?.right ?? q.right, row?.right ?? q.right), t: Math.max(q.top, pane?.top ?? 0), b: Math.min(q.bottom, pane?.bottom ?? q.bottom) };  // as painted
      if (t.l >= t.r || t.t >= t.b) continue;
      const touches = t.l < outer.r && t.r > outer.l && t.t < outer.b && t.b > outer.t, inside = t.l >= inner.l && t.r <= inner.r && t.t >= inner.t && t.b <= inner.b;
      if (touches && !inside) covered.push(n.data.slice(0, 40)); } }
  const cut = [...(function* () { for (let e = a.parentElement; e; e = e.parentElement) yield e; })()].some(e => { const s = getComputedStyle(e), x = e.getBoundingClientRect();
    return s.overflow !== 'visible' && (outer.l < x.left - .5 || outer.r > x.left + e.clientLeft + e.clientWidth + .5 || outer.t < x.top - .5 || outer.b > x.bottom + .5); });
  return { pane: a.classList[0], ring: cs.outlineStyle === 'none' ? null : [cs.outlineStyle, w], seen: cs.outlineColor !== getComputedStyle(document.querySelector('.fc2-page')).backgroundColor, covered, cut }; })()"""
# Where the preview's index puts a finished, an idle and a Done Workstream: before, while and after each is paused.
PAUSED_ROWS_JS = r"""(async () => { const m = await import('/__harness/mock-data.js'), send = globalThis.__fcV2Scene, groups = () => m.v2Fixture('/v2/work/active').groups;
  const at = id => { for (const g of groups()) for (const r of g.rows) if (r.id === id) return [g.kind, r.status_label, r.summary]; return null; };
  const of = kind => groups().find(g => g.kind === kind).rows[0].id, done = send.wkAll().find(w => w.status === 'done').workstream;
  return Object.fromEntries(Object.entries({ finished: of('finished'), idle: of('idle'), done }).map(([name, id]) =>
    [name, [null, 'pause', 'resume'].map(verb => { if (verb !== null) send(`/workstreams/${id}/${verb}`); return at(id); })])); })()"""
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
        if width > 1000:
            out["rings"] = TestPanesInChromium._rings(page)
        page.evaluate("document.querySelector('.fc2-work-detail').scrollTop = 400")
        page.evaluate(OPEN_JS)
        page.settle(100)
        page.evaluate(FOCUS_JS)
        page.settle(100)
        out["before"] = page.evaluate(STATE_JS)
        page.press("Enter", 400)
        out["picked"] = page.evaluate(STATE_JS)
        if width < 1000:
            out["rings"] = [page.evaluate(PANE_RING_JS)]
        page.evaluate("history.back()" if width > 1000 else "document.querySelector('[data-action=back-to-work]').click()")
        page.settle(400)
        out["back"] = page.evaluate(STATE_JS)
        if width > 1000:
            out.update(TestPanesInChromium._bar(page))
            out.update(TestPanesInChromium._use_default(page, url))
        return out

    @staticmethod
    def _bar(page: Any) -> dict[str, Any]:
        """The list's controls at several scroll places, then every row reached backwards with Shift+Tab."""
        top = "document.querySelector('.fc2-work-list').scrollTop"
        bar = [page.evaluate(f"{top} = {y}; {BAR_JS}") for y in (0, 30, 700, 99_999)]
        page.evaluate("[...document.querySelectorAll('.fc2-work-list .fc2-wrow')].at(-1).focus()")
        back_tab: list[dict[str, Any]] = []
        for _ in range(120):
            back_tab.append(page.evaluate(EDGES_JS))
            if back_tab[-1]["bar"]:
                break
            for kind in ("rawKeyDown", "keyUp"):  # Shift+Tab
                page.send("Input.dispatchKeyEvent", {"type": kind, "key": "Tab", "code": "Tab", "windowsVirtualKeyCode": 9, "modifiers": 8})
            page.settle(10)
        return {"bar": bar, "back_tab": back_tab}

    @staticmethod
    def _use_default(page: Any, url: str) -> dict[str, Any]:
        """A Unit, then one of its stages, opened from the Workstream shown by default; then the switch to All."""
        page.goto(url)
        page.settle(500)
        at = "[location.hash || location.search, document.querySelector('.fc2-work-detail').scrollTop, document.activeElement.dataset.stage ?? document.activeElement.className]"
        default = page.evaluate(at)[0]
        page.evaluate("document.querySelector('.fc2-work-detail .fc2-wunit [data-action=open-unit]').click()")
        page.settle(300)
        unit = [default, page.evaluate(at)[0]]
        page.evaluate("(e => { e.scrollIntoView({ block: 'center' }); e.focus({ preventScroll: true }); })(document.querySelector('.fc2-step[tabindex=\"0\"]'))")
        stage = [page.evaluate(at)]
        page.press("ArrowRight", 300)
        stage.append(page.evaluate(at))
        page.evaluate("document.querySelector('[aria-label=View] [data-value=all]').click()")
        page.settle(300)
        return {"stage": stage, "unit": unit, "in_all": page.evaluate(STATE_JS)["head"]}

    @staticmethod
    def _rings(page: Any) -> list[dict[str, Any]]:
        """Each pane focused after a key, scrolled in its middle, then the detail after a mouse click."""
        out = []
        for pane in (".fc2-work-list", ".fc2-work-detail"):
            page.press("Tab", 10)
            page.evaluate(f"(e => {{ e.scrollTop = 333; e.focus(); }})(document.querySelector('{pane}'))")
            out.append(page.evaluate(PANE_RING_JS))
        page.evaluate("document.activeElement.blur()")
        x, y = page.evaluate("(r => [r.left + 2, r.bottom - 6])(document.querySelector('.fc2-work-detail').getBoundingClientRect())")
        for kind in ("mousePressed", "mouseReleased"):
            page.send("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})
        out.append(page.evaluate(PANE_RING_JS))
        page.evaluate("document.querySelector('.fc2-work-list').scrollTop = 0")
        return out

    def test_a_pane_focused_by_keyboard_shows_a_ring_clear_of_text_and_a_click_shows_none(self):
        for at, seen in self.seen.items():
            with self.subTest(at=at):
                *keyed, last = seen["rings"]
                clicked = [last] if at[0] == 1440 else []
                keyed = keyed or [last]
                self.assertEqual([r["pane"] for r in keyed], ["fc2-work-list", "fc2-work-detail"] if clicked else ["fc2-work-detail"])
                for ring in keyed:
                    self.assertEqual((ring["ring"], ring["seen"], ring["covered"], ring["cut"]), (["solid", 2], True, [], False))
                self.assertEqual([(r["pane"], r["ring"]) for r in clicked], [("fc2-work-detail", None)] if clicked else [])

    def test_the_workstream_shown_by_default_is_named_once_used_and_stays_in_place(self):
        for theme in ("dark", "light"):
            with self.subTest(theme=theme):
                seen = self.seen[(1440, theme)]
                (before, top, first), (after, still, second) = seen["stage"]
                self.assertNotIn("ws=", seen["unit"][0])
                self.assertIn("ws=signal-orchard&unit=", seen["unit"][1])
                self.assertNotIn("stage=", before)
                self.assertGreater(top, 0)
                self.assertEqual(still, top)
                self.assertNotEqual(first, second)
                self.assertIn(f"stage={second}", after)  # focus is on the stage it opened, not on the pane
                self.assertIn("Collect readings", seen["in_all"])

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
                self.assertEqual(self.seen[(1440, theme)]["order"], [["title", "badge", "resume", "decisions", "details", "units", "before"]] * 3)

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


ERRORS_JS = "(() => { window.__pageErrors = []; for (const k of ['error', 'unhandledrejection']) addEventListener(k, e => window.__pageErrors.push(String(e.message ?? e.reason?.message ?? e.reason))); })()"
PLACE_JS = r"""(() => { const q = s => document.querySelector(s), shown = e => e.getClientRects().length > 0, a = document.activeElement;
  const texts = s => [...document.querySelectorAll('.fc2-work ' + s)].filter(shown).map(e => e.textContent);
  return { errors: window.__pageErrors, detail: q('.fc2-work-detail')?.innerText ?? null, panes: [q('.fc2-work-list'), q('.fc2-work-detail')].map(e => e !== null && shown(e)),
    alerts: texts('[role=alert]'), back: texts('[data-action=back-to-work]').length, rows: texts('.fc2-wrow').length, focus: a.dataset.row ?? a.classList[0] ?? null, inList: q('.fc2-work-list')?.contains(a) ?? false,
    draft: q('.fc2-work-detail :is(textarea, input[type=text])')?.value ?? null, top: q('.fc2-work-detail')?.scrollTop ?? null, wide: document.documentElement.scrollWidth > innerWidth }; })()"""
# Read the Inbox again, answering 503 while `down`.
REREAD_JS = r"""(async (down) => { globalThis.__fcRestFault = p => (down && p.split('?')[0] === '/v2/inbox' ? Promise.reject({ status: 503, body: { detail: { code: 'store_unavailable', message: 'kanban.db is unreadable.' } } }) : undefined);
  await (await import('@hermes/plugin-sdk')).useQueryClient().invalidateQueries({ queryKey: ['factonio', 'v2', 'inbox'] }); })"""


class TestReadsInChromium(unittest.TestCase):
    """What the capture preview shows, under the host's real React, for a target that is not there and a read that fails."""

    @classmethod
    def setUpClass(cls) -> None:
        def run(_mod: Any, page: Any, base: str) -> dict[Any, Any]:
            page.send("Page.enable")
            page.send("Page.addScriptToEvaluateOnNewDocument", {"source": ERRORS_JS})
            return {w: cls._visit(page, f"{base}/__harness/dashboard.html?tab=work", w, h) for w, h in ((1440, 900), (650, 850))}

        cls.seen = _probe("real", run)

    @staticmethod
    def _visit(page: Any, url: str, width: int, height: int) -> dict[str, Any]:
        page.send("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False})
        out: dict[str, Any] = {}

        def look(target: str, scene: str = "&scene=work-active") -> Any:
            page.goto(f"{url}{scene}#/factonio?tab=work{target}")
            page.settle(400)
            return page.evaluate(PLACE_JS)

        for name, scene in (("scene", "&scene=work-active"), ("no scene", ""), ("another scene", "&scene=dependencies-no-plan&ws=no-such-synthetic-target")):
            first = look("&ws=no-such-synthetic-target", scene)
            page.evaluate("[...document.querySelectorAll('[data-action=back-to-work]')].find(e => e.getClientRects().length > 0)?.click()")
            page.settle(400)
            out[name] = (first, page.evaluate(PLACE_JS))
        out["known"] = look("&ws=signal-orchard")
        out["item"] = look("&item=no-such-item")
        out["unit"] = look("&ws=signal-orchard&unit=no-such-unit")
        look("" if width > 1000 else "&ws=signal-orchard")
        for i in range(page.evaluate("document.querySelectorAll('.fc2-work-detail [data-action=open-confirm]').length")):  # the first choice that takes a reason
            page.evaluate(f"document.querySelectorAll('.fc2-work-detail [data-action=open-confirm]')[{i}].click()")
            page.settle(100)
            if page.evaluate("(e => { e?.focus(); return e !== null; })(document.querySelector('.fc2-work-detail :is(textarea, input[type=text])'))"):
                break
            page.evaluate("document.querySelector('.fc2-work-detail [data-action=cancel]').click()")
            page.settle(100)
        page.send("Input.insertText", {"text": "half a reason"})
        page.settle(100)
        out["reads"] = [page.evaluate(PLACE_JS)]
        for down in ("true", "false"):
            page.evaluate(f"{REREAD_JS}({down})")
            page.settle(300)
            out["reads"].append(page.evaluate(PLACE_JS))
        look("")
        page.evaluate(f"{REREAD_JS}(true)")
        page.settle(300)
        out["unpicked"] = page.evaluate(PLACE_JS)
        out["paused"] = page.evaluate(PAUSED_ROWS_JS)
        return out

    def test_an_unknown_workstream_is_explained_and_leads_back_to_a_usable_list(self):
        for width, seen in self.seen.items():
            for name in ("scene", "no scene", "another scene"):
                with self.subTest(width=width, name=name):
                    first, back = seen[name]
                    self.assertEqual((first["errors"], back["errors"]), ([], []))
                    self.assertIn("That workstream is not here", first["detail"])
                    self.assertEqual((first["back"], first["panes"]), (1, [width == 1440, True]))
                    self.assertTrue(back["panes"][0])
                    self.assertGreater(back["rows"], 0)
                    self.assertTrue(back["inList"], back["focus"])

    def test_the_preview_places_a_paused_workstream_as_the_server_does(self):
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                self.assertEqual(seen["paused"], {
                    "finished": [["finished", "Finished", "Finished"], ["in_progress", "Paused", "Paused"], ["finished", "Finished", "Finished"]],
                    "idle": [["idle", "Waiting", "Between units"], ["in_progress", "Paused", "Paused"], ["idle", "Waiting", "Between units"]],
                    "done": [None, None, None]})

    def test_a_known_workstream_and_a_missing_item_or_unit_read_as_before(self):
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                for name, words in (("known", "Signal Orchard"), ("item", "That gate is closed"), ("unit", "That unit is not in this workstream")):
                    self.assertIn(words, seen[name]["detail"])
                    self.assertEqual((seen[name]["errors"], seen[name]["alerts"]), ([], []))

    def test_a_failed_inbox_refresh_is_said_once_and_moves_no_draft_or_focus(self):
        words = "Could not refresh the decisions: kanban.db is unreadable.Retry"
        for width, seen in self.seen.items():
            with self.subTest(width=width):
                before, down, good = seen["reads"]
                self.assertEqual(before["draft"], "half a reason")
                self.assertEqual([s["alerts"] for s in (before, down, good)], [[], [words], []])
                for state in (down, good):
                    self.assertEqual((state["draft"], state["focus"], state["errors"], state["wide"]), (before["draft"], before["focus"], [], False))
                self.assertEqual(seen["unpicked"]["alerts"], [words])


if __name__ == "__main__":
    unittest.main()
