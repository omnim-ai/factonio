"""`/v2` sidebar states (`projections/sidebar_state.py`): the one mark and phrase of each Unit and Workstream row, the rows of a
Workstream itself, the list totals, and that the two facts recorded only for display change nothing else."""

from __future__ import annotations

import collections
import contextlib
import sqlite3
import unittest
from typing import Any, Optional
from unittest import mock

from tests import test_v2_sidebar as sb
from tests import test_v2_workstreams as fx
from tests._repo_fixtures import published_bases
from tests.test_v2_retry_history import _decided, _done_runs, _receipt, _reviewer
from tests.test_v2_workstreams import OTHER_SHA, SHA, T0, _card, _gate, _pr, _schemas

from factonio.projections import ci_freshness, inbox, sidebar_state, workstream_pause
from factonio.projections import workstreams as ws

KEY = sb.KEY
TALLIED = ("you", "stop", "move", "wait")
NOW = 1_798_761_610_000  # ten seconds after `_gate` read CI


def _read(cards: list[dict[str, Any]], runs: Optional[dict[str, Any]] = None, *, paused: Optional[bool] = False, now: int = NOW,
          waits: Optional[dict[str, Any]] = None, **kw: Any) -> dict[str, Any]:
    """The Workstream as the routes compose it, schema-validated, its ``sidebar`` facts equal on the list and the detail."""
    runs = _done_runs([c for c in cards if c["status"] in ("running", "done")]) if runs is None else runs
    live = [c for c in cards if c["status"] != "archived"]
    spans = {k: [(r["started_at"], r["ended_at"]) for r in v] for k, v in runs.items()}
    kw = {"repo_policies": {"acme/api": ("ask", "squash", "acme-api")}, "builds": [c for c in cards if c["phase"] == "build"],
          "gate_targets": [fx._target()], **kw}
    view = ws.project_view(fx._facts(live, attempts=ws.card_attempts(live, spans), runs=runs, **kw))
    refs = inbox.workstream_refs(view)
    detail = ws.with_attention(view[0], refs["units"], refs["framing_items"])
    detail = ci_freshness.apply(ws.stack_parent.apply(detail, waits or {}), ci_freshness.at(view, now))
    found = sidebar_state.states(sidebar_state.Source(detail, view[1], refs["items"]), paused)
    pause = {"decision_id": "d_1", "paused_at_ms": 1, "actor": None, "why": None, "running": [], "held": [],
             "pending_decisions": None, "forge_operations": [], "review_href": "/x"}
    served = sidebar_state.attach(workstream_pause.with_pause(detail, paused, pause), found)
    summary = sidebar_state.attach(workstream_pause.with_pause(ws.summary_of(detail, refs["needs"], refs["framing_need"]), paused), found)
    _schemas().WorkstreamDetailResponse.model_validate(served)
    _schemas().WorkstreamSummaryV2.model_validate(summary)
    assert (served["sidebar"], [u["sidebar"] for u in served["units"]]) == (summary["sidebar"], [u["sidebar"] for u in summary["units"]])
    return {**served, "items": refs["items"], "found": found}


def _unit(read: dict[str, Any], key: str = KEY) -> dict[str, Any]:
    state: dict[str, Any] = next(u["sidebar"]["state"] for u in read["units"] if u["key"] == key)
    return state


def _said(state: dict[str, Any]) -> tuple[str, str]:
    return state["mark"], state["phrase"]


def _built(**card: Any) -> list[dict[str, Any]]:
    return sb._stamped([_card("t_b1", "build", "done", T0, pr=_pr(), **card)])


def _ci(*states: str, **gate: Any) -> dict[str, Any]:
    return {"meta": {"change_gates": [{**_gate(ready=False), "ci": {"checks": [
        {"name": f"shard {n}", "status": s} for n, s in enumerate(states)]}, **gate}]}}


def _situations(read: dict[str, Any]) -> collections.Counter[str]:
    """What the owner sees: each row, and each Unit no row speaks for."""
    seen = [r["state"]["mark"] for r in read["sidebar"]["rows"]]
    held = {k for r in read["sidebar"]["rows"] for k in r["state"]["affected_units"]}
    return collections.Counter(seen + [u["sidebar"]["state"]["mark"] for u in read["units"] if u["key"] not in held])


class TestUnitStates(unittest.TestCase):
    def test_a_build_and_its_checks_say_what_runs(self):
        cards, kw = sb._verified()
        ready = {"meta": {"change_gates": kw["meta"]["change_gates"]}}
        live = {**_receipt(T0 + 60, decision="", live=True), "hooks": [
            {"name": n, "kind": "test", "optional": False, "status": s} for n, s in (("a", "pass"), ("b", "pass"), ("c", "running"))]}
        for name, board, given, want in (
                ("queued", sb._stamped([_card("t_b1", "build", "ready", T0)]), {}, ("wait", "Waits for a worker")),
                ("held", sb._stamped([_card("t_b1", "build", "todo", T0)]), {}, ("stop", "Queued, no reason recorded")),
                ("building", sb._stamped([_card("t_b1", "build", "running", T0)]), {}, ("move", "Building")),
                ("checks", _built(), {"receipts": [live], "meta": {"mechanical_verifications": [live]}}, ("move", "Mechanical checks · 2 of 3")),
                ("queued checks", [cards[0], {**cards[1], "status": "ready", "verdict": None}], ready, ("move", "Starting Verify")),
                ("AI", [cards[0], cards[1], {**cards[2], "status": "running", "verdict": None}], ready, ("move", "AI checks · 1 of 2")),
                ("no Verify", _built(), _ci("pass"), ("stop", "Verify never started")),
                ("checks passed, no Cards", _built(), kw, ("stop", "Verify has not resumed"))):
            with self.subTest(name):
                self.assertEqual(_said(next(iter(_read(board, **given)["units"]))["sidebar"]["state"]), want)

    def test_ci_reads_as_what_was_last_seen_of_this_commit(self):
        for name, given, want in (
                ("never read", {}, ("move", "Checking CI")),
                ("running", _ci("pass", "pass", "running", "skipped"), ("move", "CI · 2 of 3")),
                ("running in a list cut short", _ci("pass", "running", ci={"checks": [{"name": "a", "status": "running"}], "checks_truncated": True}),
                 ("move", "CI · 0 of 1")),
                ("failed", _ci("pass", "fail"), ("stop", "CI failed")),
                ("unreadable", _ci("running", ok=False), ("stop", "Lost sight of CI")),
                ("of the commit before this Build", _ci("pass", head_sha=OTHER_SHA, checked_at=sb._iso(T0 + 4.9)), ("move", "Checking CI")),
                ("of another commit after it", _ci("pass", head_sha=OTHER_SHA), ("stop", "Lost sight of CI"))):
            with self.subTest(name):
                self.assertEqual(_said(_unit(_read(_built(), **given))), want)
        self.assertEqual(_said(_unit(_read(_built(), now=NOW + 3_600_000, **_ci("pass", "running")))), ("move", "CI · 1 of 2"))
        self.assertIsNone(_unit(_read(_built(), **_ci("fail")))["since_ms"])  # when it was read is not when it failed

    def test_a_result_stops_a_unit_and_names_what_still_runs(self):
        cards, kw = sb._verified()
        rejected, warned = [cards[0], {**cards[1], "verdict": "reject"}, cards[2]], [cards[0], {**cards[1], "verdict": "inconclusive"}, cards[2]]
        failed = _receipt(T0 + 60, "fail", decision="d1", passed=1)
        broken = {"receipts": [failed], "meta": {"mechanical_verifications": [failed], "change_gates": [_gate()]}}
        both = {**kw, "meta": {**kw["meta"], **_ci("fail")["meta"]}}
        unasked = {**kw, "meta": {**kw["meta"], "change_gates": []}}  # nobody confirmed the Change open, so the owner is not asked
        for name, board, given, want in (
                ("mechanical", cards[:1], broken, ("stop", "Mechanical checks failed")),
                ("AI", rejected, unasked, ("stop", "AI checks rejected it")),
                ("two", cards[:1], {**broken, "meta": {**broken["meta"], **_ci("fail")["meta"]}}, ("stop", "Mechanical and CI checks failed")),
                ("inconclusive", warned, unasked, ("stop", "AI checks were inconclusive")),
                ("blocked", sb._stamped([_card("t_b1", "build", "blocked", T0, pr=_pr())]), {}, ("stop", "Build is blocked"))):
            with self.subTest(name):
                self.assertEqual(_said(_unit(_read(board, **given))), want)
        beside = _unit(_read([cards[0], cards[1], {**cards[2], "status": "running", "verdict": None}], **both))
        self.assertEqual((_said(beside), beside["reason"]), (("stop", "CI failed"), "shard 0. AI is still running."))

    def test_a_required_review_stops_a_unit_and_advice_never_does(self):
        for role, state, want in (("required", "crashed", ("stop", "sec crashed")), ("required", "missing", ("stop", "sec never reviewed it")),
                                  ("required", "pending", ("move", "Reviewers · 0 of 1")), ("advisory", "pending", ("you", "Approve the merge")),
                                  ("advisory", "reject", ("you", "Approve the merge"))):
            cards, kw = sb._verified()
            kw["specialist_reviews"] = {KEY: _decided("pass" if role == "advisory" else "blocked", [_reviewer("sec", role, state)])}
            with self.subTest(role=role, state=state):
                self.assertEqual(_said(_unit(_read(cards, **kw))), want)

    def test_a_verified_unit_says_what_holds_its_merge(self):
        auto = {"merge_policy": "auto", "repo_policies": {"acme/api": ("auto", "squash", "acme-api")}}
        for name, gate, want in (
                ("ready", {}, ("unknown", "Ready to merge")),
                ("conflicts", {"ready_to_merge": False, "branch": {"conflicts": True}}, ("stop", "Conflicts with its base")),
                ("behind", {"ready_to_merge": False, "branch": {"behind": True}}, ("stop", "Behind its base")),
                ("changes requested", {"ready_to_merge": False, "reviews": {"approved": False}}, ("stop", "Changes requested on the pull request")),
                ("review pending", {"ready_to_merge": False, "reviews": {}}, ("wait", "Waits for a review on the pull request")),
                ("held by nothing it names", {"ready_to_merge": False}, ("unknown", "Can’t tell what it waits for"))):
            cards, kw = sb._verified(**gate)
            with self.subTest(name):
                self.assertEqual(_said(_unit(_read(cards, **auto, **kw))), want)
        cards, kw = sb._verified()
        self.assertEqual(_said(_unit(_read(cards, **kw))), ("you", "Approve the merge"))

    def test_an_ended_unit_is_never_open_work(self):
        cards, kw = sb._verified()
        for state, want in (("merged", ("done", "Merged")), ("closed", ("closed", "Closed, not merged"))):
            kw["meta"]["change_gates"][0]["state"] = state
            read = _read(cards, **kw)
            self.assertEqual((_said(_unit(read)), _situations(read)["you"]), (want, 0))


class TestMergeTries(unittest.TestCase):
    """The last recorded try to land a Unit at its commit, and that nothing but these words reads whether it was confirmed."""

    AUTO = {"merge_policy": "auto", "repo_policies": {"acme/api": ("auto", "squash", "acme-api")}}

    def _tried(self, result: str, at: str = "2027-01-01T00:00:05+00:00", head: str = SHA, policy: Any = None, **evidence: Any) -> dict[str, Any]:
        cards, kw = sb._verified()
        kw["meta"]["governing_trail"] = [{"id": "d_l", "decision": "land_change", "ts": at, "result": result, "is_superseded": False, "evidence": {
            "change_id": 7, "repo": "acme/api", "head_sha": head, **evidence}}]
        return _read(cards, **(self.AUTO if policy is None else policy), **kw)

    def test_a_try_reads_as_what_the_forge_last_answered(self):
        for name, read, want in (
                ("queued", self._tried("queued"), ("move", "Merging")),
                ("refused", self._tried("refused"), ("stop", "The merge was refused")),
                ("unanswered", self._tried("refused", unconfirmed=True), ("stop", "Can’t tell if it merged")),
                ("answered by a later read", self._tried("refused", "2026-12-31T23:59:59+00:00", unconfirmed=True), ("stop", "The merge was refused")),
                ("of another commit", self._tried("queued", head=OTHER_SHA), ("unknown", "Ready to merge"))):
            with self.subTest(name):
                self.assertEqual(_said(_unit(read)), want)
        ask = _unit(self._tried("refused", unconfirmed=True, policy={}))
        self.assertEqual((_said(ask), ask["reason"]), (("you", "Approve the merge"), sidebar_state.UNCONFIRMED))

    def test_whether_it_was_confirmed_changes_no_state_need_or_offer(self):
        for policy in (self.AUTO, {}):
            told, untold = (self._tried("refused", policy=policy, **more) for more in ({"unconfirmed": True}, {}))
            for read in (told, untold):
                del read["found"], read["sidebar"]
                for unit in read["units"]:
                    del unit["sidebar"]
            self.assertEqual(told, untold)


class TestWorkstreamRows(unittest.TestCase):
    def _merged(self, n: int, meta: Optional[dict[str, Any]] = None, **kw: Any) -> dict[str, Any]:
        cards = [_card(f"t_b{i}", "build", "done", T0 + i, pr=_pr(i), unit=f"u{i}", repo_stamp="acme/api") for i in range(1, n + 1)]
        return _read(cards, meta={"merged_prs": [{"repo": "acme/api", "number": i} for i in range(1, n + 1)], **(meta or {})}, **kw)

    def test_seven_units_one_missing_base_holds_are_one_row_beside_the_one_that_checks(self):
        cards = []
        for n in range(8):
            target = {"local_target": {"repo": "acme/api", "branch": f"feat/{n}", "head_sha": SHA, "base_branch": "gone"}, "unit": f"u{n}", "repo_stamp": "acme/api"}
            cards += [_card(f"t_b{n}", "build", "done", T0, **target), *[
                _card(f"t_{lane}{n}", f"verify-{lane}", "running" if n == 7 and lane == "code" else "done", T0 + 10, parents=[f"t_b{n}"],
                      verdict=None if n == 7 and lane == "code" else "pass", **target) for lane in ("code", "behavior")]]
        read = _read(cards, publish_bases=published_bases("missing", base="gone"))
        [row] = read["sidebar"]["rows"]
        self.assertEqual((_said(row["state"]), row["state"]["reason"], len(row["state"]["affected_units"])), (
            ("stop", "Base branch missing"), "Holds 7 Units.", 7))
        self.assertEqual([_said(u["sidebar"]["state"]) for u in read["units"] if u["sidebar"]["filters"]], [("move", "AI checks · 1 of 2")])
        self.assertEqual((read["sidebar"]["header_mark"], read["sidebar"]["state"]["reason"]), ("stop", "Holds 7 Units. Also 1 moving."))
        self.assertEqual(_situations(read), {"stop": 1, "move": 1})

    def test_units_behind_one_other_are_one_row(self):
        cards, kw = sb._verified()
        more = [_card(f"t_b{n}", "build", "done", T0 + n, pr=_pr(n), unit=f"u{n}", repo_stamp="acme/api") for n in (8, 9)]
        waits = {"ws-a": {f"pr:acme/api#{n}": {"ref": "#5", "url": "https://github.com/acme/api/pull/5"} for n in (8, 9)}}
        read = _read([*cards, *more], waits=waits, **kw)
        self.assertEqual([(r["id"], _said(r["state"])) for r in read["sidebar"]["rows"]], [("shared:stack_parent:#5", ("wait", "Waits for #5 to merge"))])

    def test_between_units_left_open_done_and_abandoned_are_different(self):
        gone = _read(_built(), meta={"closed": True, "change_gates": [{**_gate(), "state": "closed"}]})
        for name, read, want, group, left in (
                ("a planned Unit is left", self._merged(2, {"planned_units": 5}), ("stop", "Next Unit never started"), "active", 3),
                ("plan size unknown", self._merged(3), ("open", "Left open"), "left_open", None),
                ("marked Done", self._merged(1, {"closed": True}), ("done", "Done"), "done", None),
                ("nothing of it merged", gone, ("closed", "Abandoned"), "done", None)):
            with self.subTest(name):
                [row] = read["sidebar"]["rows"]
                self.assertEqual((_said(row["state"]), read["sidebar"]["group"], read["sidebar"]["not_started_count"]), (want, group, left))
        self.assertIn("No plan size", self._merged(3)["sidebar"]["state"]["reason"])
        self.assertEqual(self._merged(3)["sidebar"]["merged_count"], 3)

    def test_a_pause_parks_what_waits_and_an_unknown_one_is_said(self):
        cards, kw = sb._verified()
        waiting = sb._stamped([_card("t_n", "build", "todo", T0 + 9, pr=_pr(9))], "u9")
        for board, marks in ((waiting, ["park"]), (cards, ["you"]), (sb._stamped([_card("t_b1", "build", "running", T0)]), ["move"])):
            read = _read(board, paused=True, **(kw if board is cards else {}))
            self.assertEqual([u["sidebar"]["state"]["mark"] for u in read["units"]], marks)
            self.assertEqual(_said(read["sidebar"]["rows"][0]["state"]), ("park", "Paused by you"))
        self.assertEqual(_said(_read(waiting, paused=None)["sidebar"]["rows"][-1]["state"]), ("unknown", "Can’t tell if this is paused"))

    def test_define_and_design_are_rows_of_the_workstream(self):
        for phase, status, mode, want in (("define", "running", "feature", ("move", "Defining")), ("design", "running", "feature", ("move", "Designing")),
                                          ("define", "running", "investigate", ("move", "Investigating")), ("define", "ready", "feature", ("wait", "Define waits for a worker")),
                                          ("define", "done", "feature", ("stop", "No Unit has started")), ("define", "done", "investigate", ("open", "Report ready"))):
            with self.subTest(phase=phase, status=status, mode=mode):
                read = _read([_card("t_d", phase, status, T0)], meta={"mode": mode})
                self.assertEqual([_said(r["state"]) for r in read["sidebar"]["rows"]], [want])

    def test_a_need_of_no_unit_is_its_own_row_and_dated_from_when_its_worker_asked(self):
        ask = _card("t_d", "define", "blocked", T0, block_kind="needs_input")
        read = _read([ask])
        [row] = read["sidebar"]["rows"]
        self.assertEqual((row["item_id"], row["state"]["mark"], row["filters"]), (read["items"][0]["id"], "you", ["you"]))
        self.assertEqual(row["state"], read["items"][0]["sidebar"])
        self.assertIsNone(row["state"]["since_ms"])  # no block event says when it asked: not the Card's own age


class TestEveryHistory(unittest.TestCase):
    """What holds of the words after every step of many orders of what can happen to a Unit (`test_v2_sidebar._Walk`)."""

    def _check(self, read: dict[str, Any]) -> None:
        needed = {i["unit_key"] for i in read["items"] if i["lane"] == "needs_you"}
        for unit in read["units"]:
            side, state = unit["sidebar"], unit["sidebar"]["state"]
            self.assertEqual(state["mark"] == "you", unit["key"] in needed, state)  # only the owner's need, and always it
            self.assertEqual(state["mark"] == "done", unit["activity"] == "merged", state)
            running = [s["stage"] for s in side["stages"] if s["status"] == "running"]
            seen = running or [r for r in side["reviewers"]["items"] or () if r["state"] == "pending"] or unit["badge"] in ("Assessing", "Amending")
            if seen and state["mark"] not in ("you", "done", "closed"):
                self.assertIn(state["mark"], ("move", "stop"), state)
            if running and state["mark"] == "stop":
                self.assertTrue(state["reason"].endswith("is still running."), state)
            if state["mark"] == "move" and not seen:
                self.assertIn(state["phrase"].split(" · ")[0], ("CI", "Checking CI", "Starting Verify"))
            self.assertEqual(side["filters"], [] if state["mark"] not in TALLIED else side["filters"] and [state["mark"]])
        # One situation is counted once: the two entries of a Unit retried apart say the same.
        said = collections.Counter(m for r in (*read["sidebar"]["rows"], *(u["sidebar"] for u in read["units"])) for m in r["filters"])
        self.assertEqual(sidebar_state.totals([read["found"]])["tallies"]["all"], {m: said[m] for m in TALLIED})
        self.assertEqual(set(read["sidebar"]["filters"]), set(said))
        first = min((r["state"]["mark"] for r in read["sidebar"]["rows"]), key=sidebar_state.MARKS.index, default="done")
        marks = [first, *(u["sidebar"]["state"]["mark"] for u in read["units"])]
        self.assertEqual(read["sidebar"]["header_mark"], min(marks, key=sidebar_state.MARKS.index))

    def test_the_words_follow_the_evidence_after_every_step(self):
        phrases: collections.Counter[str] = collections.Counter()
        for seed in range(40):
            walk, trace = sb._Walk(seed), ["build"]
            with self.subTest(seed=seed, trace=trace), mock.patch.object(sb, "_opened", self._opened):
                while len(trace) < 14 and not walk.merged:
                    walk.tick(100)
                    event = walk.random.choice(sb.TestEveryOrder.EVENTS)
                    if getattr(walk, event)():
                        trace.append(event)
                        walk.read()
                        self._check(self.read)
                        phrases.update(u["sidebar"]["state"]["mark"] for u in self.read["units"])
        self.assertGreater(min(phrases[m] for m in ("you", "stop", "move", "wait", "done")), 0, phrases)

    def _opened(self, cards: list[dict[str, Any]], **given: Any) -> dict[str, dict[str, Any]]:
        self.read = _read(cards, **given)
        return {u["key"]: u for u in self.read["units"]}


class TestListTotals(unittest.TestCase):
    """The mounted list: its totals are of the whole scope, whatever the page, and a read asks nobody and writes nothing."""

    def _seed(self, home: Any) -> None:
        for n, status in enumerate(("ready", "running", "blocked", "done", "running")):
            fx._fixtures()[1]._insert_cards(home / "kanban.db", f"ws-{n}", [{"id": f"t_{n}", "title": f"[build] U{n}", "status": status,
                                            "skill": "factonio:build", "offset": n, "body": f"- Unit: `u{n}`"}])
        with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
            conn.execute("UPDATE tasks SET block_kind = 'needs_input' WHERE status = 'blocked'")

    def test_every_page_carries_the_totals_of_all_of_them(self):
        with fx._home() as home:
            self._seed(home)
            api, client = fx._client()
            whole = client.get(f"{fx.API}/v2/workstreams").json()
            want = collections.Counter(m for w in whole["workstreams"] for r in (*w["sidebar"]["rows"], *(u["sidebar"] for u in w["units"])) for m in r["filters"])
            totals = whole["sidebar_totals"]
            self.assertEqual(totals["tallies"]["all"], {m: want[m] for m in TALLIED})
            self.assertGreater(len(+want), 1)
            self.assertEqual(totals["all"], whole["total_count"])
            before, seen = None, []
            while True:
                page = client.get(f"{fx.API}/v2/workstreams", params={"limit": 2, **({"before": before} if before else {})}).json()
                self.assertEqual(page["sidebar_totals"], totals)
                seen += page["workstreams"]
                before = page["next_cursor"]
                if before is None:
                    break
            self.assertEqual(seen, whole["workstreams"])
            for status, count in whole["counts"].items():
                page = client.get(f"{fx.API}/v2/workstreams", params={"limit": 1, "status": status}).json()
                self.assertEqual(page["sidebar_totals"]["all"], count)

    def test_list_and_detail_agree_cold_and_warm_and_a_read_asks_nobody_and_writes_nothing(self):
        boom = mock.Mock(side_effect=AssertionError("a read reached out"))
        with fx._home() as home:
            self._seed(home)
            api, client = fx._client()
            files = {str(p): p.read_bytes() for p in home.rglob("*.db")}
            with mock.patch("factonio.repos.inspect_pr_gate", boom), mock.patch("factonio.repos.kick_gate_refresh_if_due", boom):
                reads = []
                for _ in range(2):
                    listed = client.get(f"{fx.API}/v2/workstreams").json()["workstreams"]
                    reads.append(listed)
                    for row in listed:
                        detail = client.get(f"{fx.API}/v2/workstreams/{row['workstream']}").json()
                        self.assertEqual((detail["sidebar"], [u["sidebar"] for u in detail["units"]]), (row["sidebar"], [u["sidebar"] for u in row["units"]]))
            self.assertEqual(*reads)
            self.assertEqual(fx._changed(files, {str(p): p.read_bytes() for p in home.rglob("*.db")}, ()), set())

    def test_every_needs_you_item_carries_its_own_line_and_no_other_does(self):
        with fx._home() as home:
            self._seed(home)
            items = fx._client()[1].get(f"{fx.API}/v2/inbox").json()["items"]
            self.assertTrue(items)
            for item in items:
                self.assertEqual(item["sidebar"] is not None and item["sidebar"]["mark"], "you" if item["needs_you"] else False)


if __name__ == "__main__":
    unittest.main()
