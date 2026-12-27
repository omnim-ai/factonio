"""`/v2` sidebar states (`projections/sidebar_state.py`): the one mark and phrase of each Unit and Workstream row, the rows of a
Workstream itself, the list totals, and that the two facts recorded only for display change nothing else."""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import itertools
import random
import re
import sqlite3
import unittest
from datetime import timedelta
from typing import Any, Optional
from unittest import mock

from tests import test_findings_ledger as ledger
from tests import test_retry_limit as lim
from tests import test_v2_ci_freshness as cf
from tests import test_v2_retry_limit as rl
from tests import test_v2_sidebar as sb
from tests import test_v2_workstream_pause as wp
from tests import test_workstream_pause as wpc
from tests import test_v2_workstreams as fx
from tests._mechanical_verify import start_legacy_gate_stub, stop_legacy_gate_stub
from tests._repeat_fixtures import unpinned_decisions
from tests._repo_fixtures import published_bases
from tests.test_v2_retry_history import _decided, _done_runs, _receipt, _reviewer
from tests.test_v2_workstreams import OTHER_SHA, SHA, T0, _card, _gate, _pr, _schemas

from factonio.projections import ci_freshness, inbox, memo, sidebar_state, workstream_pause
from factonio.projections import workstreams as ws
from factonio.trail.gate_snapshots import build_gate_snapshot, write_gate_snapshot
from factonio.trail.reserved_rows import LandTry

setUpModule = unpinned_decisions
KEY = sb.KEY
# What a forge can answer about an open Change, over a clean and approved one (`_snapshot`).
CONFLICTS, BEHIND = {"mergeable": "CONFLICTING", "merge_state_status": "DIRTY"}, {"merge_state_status": "BEHIND"}
CHANGES = {"review_decision": "CHANGES_REQUESTED"}
RUNS, FAILS = ({"check_details": [{"name": "ci", "status": s}, {"name": "lint", "status": "pass"}]} for s in ("running", "fail"))
CUT = {**RUNS, "contexts_truncated": True}
TALLIED = ("you", "stop", "move", "wait")
NOW = 1_798_761_610_000  # ten seconds after `_gate` read CI


def _read(cards: list[dict[str, Any]], runs: Optional[dict[str, Any]] = None, *, paused: Optional[bool] = False, now: int = NOW,
          waits: Optional[dict[str, Any]] = None, reading: tuple[Any, ...] = (), **kw: Any) -> dict[str, Any]:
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
    source = sidebar_state.Source(detail, view[1], refs["items"])
    if reading:  # the Changes a forge is being asked about
        source = source._replace(reading=ci_freshness.reading(view, reading))
    found = sidebar_state.states(source, paused)
    pause = {"decision_id": "d_1", "paused_at_ms": 1, "actor": None, "why": None, "running": [], "held": [],
             "pending_decisions": None, "forge_operations": [], "review_href": "/x"}
    served = sidebar_state.attach(workstream_pause.with_pause(detail, paused, pause), found)
    summary = sidebar_state.attach(workstream_pause.with_pause(ws.summary_of(detail, refs["needs"], refs["framing_need"]), paused), found)
    _schemas().WorkstreamDetailResponse.model_validate(served)
    _schemas().WorkstreamSummaryV2.model_validate(summary)
    assert (served["sidebar"], [u["sidebar"] for u in served["units"]]) == (summary["sidebar"], [u["sidebar"] for u in summary["units"]])
    return {**served, "items": refs["items"], "found": found, "leads": view[1]["sidebar"]["leads"]}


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


def _by_unit(read: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The one ``sidebar`` state, group and filters of each Unit, by its lead entry, once every entry of it is seen to say the same."""
    out: dict[str, dict[str, Any]] = {}
    for unit in read["units"]:
        said = {k: unit["sidebar"][k] for k in ("state", "group", "filters")}
        assert out.setdefault(read["leads"][unit["key"]], said) == said, (unit["key"], said, out)
    return out


def _snapshot(at: float, number: int, head: str, found: Optional[dict[str, Any]], previous: Optional[dict[str, Any]]) -> dict[str, Any]:
    """The stored Merge Gate read of one Change at ``at``: ``found`` over a clean one, or ``None`` for a forge that failed."""
    clean = {"state": "OPEN", "head_sha": head, "check_details": [{"name": "ci", "status": "pass"}], "head_rollup_state": "SUCCESS", "mergeable": "MERGEABLE",
             "merge_state_status": "CLEAN", "review_decision": "APPROVED", "unresolved_threads": []}
    gate = {"ok": False, "error": "HTTP 502"} if found is None else {"ok": True, "ready_to_merge": not found, **clean, **found}
    snapshot = build_gate_snapshot({"repo": "acme/api", **gate}, repo_slug="acme-api", forge="github", change_id=number, url=None, entry_has_required_checks=True,
                                   source="background_refresh", checked_at=sb._iso(at), previous=previous)
    assert snapshot is not None
    return snapshot


def _situations(read: dict[str, Any]) -> collections.Counter[str]:
    """What the owner sees: each row, and each Unit no row speaks for."""
    held = {k for r in read["sidebar"]["rows"] for k in r["state"]["affected_units"]}
    return collections.Counter([r["state"]["mark"] for r in read["sidebar"]["rows"]]
                               + [said["state"]["mark"] for key, said in _by_unit(read).items() if key not in held])


def _tally(read: dict[str, Any]) -> dict[str, int]:
    tally: dict[str, int] = sidebar_state.totals([read["found"]])["tallies"]["all"]
    return tally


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
        before = _ci("pass", head_sha=OTHER_SHA, checked_at=sb._iso(T0 + 4.9))
        for name, given, want in (
                ("never read", {}, ("unknown", "CI not read yet")),
                ("being read for the first time", {"reading": (("acme-api", 7, None),)}, ("move", "Checking CI")),
                ("another Change being read", {"reading": (("acme-api", 8, None), ("other", 7, None), ("acme-api", 7, "me/api"))}, ("unknown", "CI not read yet")),
                ("running", _ci("pass", "pass", "running", "skipped"), ("move", "CI · 2 of 3")),
                ("failed", _ci("pass", "fail"), ("stop", "CI failed")),
                ("unreadable", _ci("running", ok=False), ("stop", "Lost sight of CI")),
                ("of the commit before this Build", before, ("unknown", "CI not read yet")),
                ("being read after this Build", {**before, "reading": (("acme-api", 7, None),)}, ("move", "Checking CI")),
                ("of another commit after it", _ci("pass", head_sha=OTHER_SHA), ("stop", "Lost sight of CI"))):
            with self.subTest(name):
                read = _read(_built(), **given)
                self.assertEqual((_said(_unit(read)), read["sidebar"]["header_mark"]), (want, want[0]))
        self.assertEqual(_said(_unit(_read(_built(), now=NOW + 3_600_000, **_ci("pass", "running")))), ("move", "CI · 1 of 2"))
        self.assertIsNone(_unit(_read(_built(), **_ci("fail")))["since_ms"])  # when it was read is not when it failed

    def test_lost_ci_is_as_old_as_the_last_read_that_saw_this_commit(self):
        for last_ok, want in ((T0 + 60, sb._ms(T0 + 60)), (T0 + 2, None)):  # the Build ended at T0 + 5
            self.assertEqual(_unit(_read(_built(), **_ci(ok=False, last_ok_at=sb._iso(last_ok))))["since_ms"], want)
        self.assertIsNone(_unit(_read(_built(), **_ci("pass", head_sha=OTHER_SHA)))["since_ms"])

    def test_a_list_of_checks_cut_short_gives_no_total(self):
        def said(*states: str, cut: bool = True, **ci: Any) -> tuple[Any, ...]:
            checks = [{"name": f"shard {n}", "status": s} for n, s in enumerate(states)]
            state = _unit(_read(_built(), **_ci(ci={"checks": checks, "checks_truncated": cut, **ci})))
            return (*_said(state), state["reason"])

        self.assertEqual(said("running", cut=False), ("move", "CI · 0 of 1", None))
        self.assertEqual(said("pass", "running"), ("move", "CI running", sidebar_state.UNLISTED))
        self.assertEqual(said("pass", cut=False, head_rollup_state="EXPECTED"), ("move", "CI running", sidebar_state.UNLISTED))
        self.assertEqual(said("pass"), ("unknown", "Can’t tell if CI ended", sidebar_state.UNLISTED))
        self.assertEqual(said("fail", "fail", cut=False), ("stop", "CI failed", "shard 0 and 1 more."))
        self.assertEqual(said("fail", "fail"), ("stop", "CI failed", "shard 0."))
        cards, kw = sb._verified(ready_to_merge=False, branch={"conflicts": True}, ci={"checks": [{"name": "a", "status": "pass"}], "checks_truncated": True})
        state = _unit(_read(cards, **kw))
        self.assertEqual((_said(state), state["reason"]), (("stop", "Conflicts with its base"), sidebar_state.UNLISTED))  # not that nothing runs

    def test_ci_that_ran_nothing_is_not_still_running_beside_a_failure(self):
        for ci, more in ((_ci()["meta"], None), (_ci("running")["meta"], "CI is still running.")):
            cards, kw = sb._verified()
            failed = _receipt(T0 + 60, "fail", decision="d1", passed=1)
            state = _unit(_read([cards[0], {**cards[1], "status": "blocked", "verdict": None, "completed_at": None}, cards[2]], **{**kw, "meta": {**kw["meta"], **ci}}))
            self.assertEqual((_said(state), state["reason"]), (("stop", "An AI check is blocked"), more))
            state = _unit(_read(cards, **{**kw, "receipts": [failed], "meta": {"mechanical_verifications": [failed], **ci}}))
            self.assertEqual(state["reason"].partition("more. ")[2] or None, more, state)

    def test_an_inconclusive_review_is_not_called_a_rejection(self):
        cards, kw = sb._verified()
        for verdict, want in (("reject", "Accept or dismiss the rejection"), ("inconclusive", "Accept or dismiss an inconclusive result")):
            self.assertEqual(_said(_unit(_read([cards[0], {**cards[1], "verdict": verdict}, cards[2]], **kw))), ("you", want))
        for reason, want in (("Specialist review rejected: sec", "Decide on a rejected review"), ("Specialist review inconclusive: sec", "Decide on an inconclusive review")):
            item = {"lane": "needs_you", "kind": "specialist_rejection", "intervention": None, "reason": reason, "created_ms": 1}
            self.assertEqual((sidebar_state.item_state(item) or {})["phrase"], want)

    def test_what_an_old_read_says_is_said_to_be_old(self):
        cards, kw = sb._verified(ready_to_merge=False, branch={"conflicts": True})
        for later, reason in ((0, None), (3_600_000, sidebar_state.AGED)):
            self.assertEqual(_unit(_read(cards, now=NOW + later, **kw))["reason"], reason)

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
                                  ("required", "pending", ("unknown", "Can’t tell what it waits for")), ("advisory", "pending", ("you", "Approve the merge")),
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

    def test_a_merge_names_what_its_owner_accepted(self):
        def merged(verdict: str, signed: bool, reviews: Optional[dict[str, Any]] = None) -> dict[str, Any]:
            cards, kw = sb._verified(state="merged")
            row = {"id": "d_cs1", "decision": "countersign_rejection", "ts": sb._iso(T0 + 90), "result": "countersigned", "is_superseded": False, "actor": "human",
                   "evidence": {"repo": "acme/api", "change_id": 7, "head_sha": SHA, "verify_card_ids": [cards[1]["id"]]}}
            kw["meta"]["governing_trail"] = [row] if signed else []
            read = _read([cards[0], {**cards[1], "verdict": verdict}, cards[2]], specialist_reviews={KEY: reviews} if reviews else {}, **kw)
            self.assertEqual(read["units"][0]["countersign"] is not None, signed)
            return _unit(read)

        def accepted(state: str) -> dict[str, Any]:
            found = _decided("countersigned", [_reviewer("sec", "required", state)])
            found["review"]["failing_reviewer_ids"] = ["sec"]
            return {**found, "landed": True}

        for name, state, want in (("a rejection", merged("reject", True), "Merged over a rejection"),
                                  ("an inconclusive check", merged("inconclusive", True), "Merged over an inconclusive result"),
                                  ("nothing", merged("pass", False), "Merged"),
                                  ("a reviewer's rejection", merged("pass", False, accepted("reject")), "Merged over a rejection"),
                                  ("a reviewer's crash", merged("pass", False, accepted("crashed")), "Merged over a missing review")):
            with self.subTest(name):
                self.assertEqual((_said(state), state["reason"]), (("done", want), None if want == "Merged" else "You accepted it."))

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
        kw["land_tries"] = [LandTry("acme/api", 7, head, result, at, evidence.get("unconfirmed") is True)]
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

    def _after(self, *tries: tuple[str, int, bool], reads: tuple[Any, ...] = (), policy: Any = None, paused: bool = False) -> dict[str, Any]:
        """The Unit once each try ``(result, second, unconfirmed)`` and read ``(second, what it found)`` was recorded; the gate read
        ``None`` could not be read. Every read is normalized over the one before it, as it is stored."""
        cards, kw = sb._verified()
        for second, found in ((0, {}), *reads):
            previous = kw["meta"]["change_gates"][0] if second else None
            kw["meta"]["change_gates"] = [_snapshot(1_798_761_600 + second, 7, SHA, found, previous)]
        kw["land_tries"] = [LandTry("acme/api", 7, SHA, result, sb._iso(1_798_761_600 + at), lost) for result, at, lost in tries]
        return _unit(_read(cards, now=NOW + 60_000, paused=paused, **(self.AUTO if policy is None else policy), **kw))

    def test_only_a_read_that_succeeded_answers_an_unanswered_merge(self):
        lost, words = ("refused", 5, True), ("stop", "Can’t tell if it merged")
        for name, state, want in (
                ("no later read", self._after(lost), words),
                ("a failed read", self._after(lost, reads=((6, None),)), words),
                ("several", self._after(lost, reads=((6, None), (40, None))), words),
                ("a refusal of a gate nobody could read", self._after(lost, ("refused", 9, False), reads=((8, None),)), words),
                ("a good read before it", self._after(lost, reads=((4, {}), (6, None))), words),
                ("a good read after it", self._after(lost, reads=((6, {}),)), ("stop", "The merge was refused")),
                ("a good read, then a failed one", self._after(lost, reads=((6, {}), (8, None))), ("stop", "Lost sight of CI")),
                ("then queued", self._after(lost, ("queued", 9, False)), ("move", "Merging")),
                ("CI ran in the read before it", self._after(lost, reads=((4, RUNS),)), words)):
            with self.subTest(name):
                self.assertEqual(_said(state), want)
                self.assertEqual(state["reason"] == sidebar_state.UNCONFIRMED, want == words)
        self.assertEqual(_said(self._after(lost, reads=((6, None),), policy={})), words)

    def test_a_queued_merge_moves_until_a_later_good_read_shows_what_holds_it(self):
        queued, moving = ("queued", 5, False), ("move", "Merging")
        for name, found, want in (("conflicts", CONFLICTS, "Conflicts with its base"), ("changes requested", CHANGES, "Changes requested on the pull request"),
                                  ("behind", BEHIND, "Behind its base"), ("failed CI", FAILS, "CI failed")):
            with self.subTest(name):
                self.assertEqual(_said(self._after(reads=((9, found),))), ("stop", want))  # control: never queued
                self.assertEqual(_said(self._after(queued, reads=((9, found),))), ("stop", want))
                self.assertEqual(_said(self._after(queued, reads=((3, found),))), moving)  # older than the merge
                self.assertEqual(_said(self._after(queued, reads=((9, found), (12, None)))), ("stop", "Lost sight of CI"))  # not moving again
        for name, reads in (("no later read", ()), ("a failed read", ((9, None),)), ("a clean read", ((9, {}),)), ("CI runs", ((9, RUNS),))):
            with self.subTest(name):
                self.assertEqual(_said(self._after(queued, reads=reads)), moving)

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
        self.assertEqual([(r["id"], _said(r["state"])) for r in read["sidebar"]["rows"]], [("shared:stack_parent:https://github.com/acme/api/pull/5", ("wait", "Waits for #5 to merge"))])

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
        needed = {read["leads"][i["unit_key"]] for i in read["items"] if i["lane"] == "needs_you" and i["unit_key"] is not None}
        rows, units, works = {u["key"]: u for u in read["units"]}, _by_unit(read), collections.defaultdict[str, set[str]](set)
        for unit in read["units"]:  # what really runs for each Unit, whichever entry holds it
            works[read["leads"][unit["key"]]] |= {c["phase"] for c in self.cards if c["phase"] == "verify-specialist" and c["status"] == "running"} | {c["phase"] for r in unit["rounds"] for c in r["cards"] if c["status"] == "running"} | {"Assessing", "Amending"} & {unit["badge"]}
        for key, said in units.items():
            unit, side, state = rows[key], rows[key]["sidebar"], said["state"]
            self.assertEqual(state["mark"] == "you", key in needed, state)  # only the owner's need, and always it
            self.assertEqual(state["mark"] == "done", unit["activity"] == "merged", state)
            running = [s["stage"] for s in side["stages"] if s["status"] == "running"]
            seen = running or [r for r in side["reviewers"]["items"] or () if r["state"] == "pending"] or works[key]
            if seen and state["mark"] not in ("you", "done", "closed"):
                self.assertIn(state["mark"], ("move", "stop"), state)
            if running and state["mark"] == "stop":
                self.assertTrue(state["reason"].endswith("still running."), state)
            if state["mark"] == "move" and not seen:
                self.assertIn(state["phrase"].split(" · ")[0], ("CI", "Starting Verify"))
            self.assertEqual(said["filters"], [] if state["mark"] not in TALLIED else said["filters"] and [state["mark"]])
        # One situation is counted once, however many entries its Unit has.
        counted = collections.Counter(m for r in (*read["sidebar"]["rows"], *units.values()) for m in r["filters"])
        self.assertEqual(_tally(read), {m: counted[m] for m in TALLIED})
        self.assertEqual(set(read["sidebar"]["filters"]), set(counted))
        first = min((r["state"]["mark"] for r in read["sidebar"]["rows"]), key=sidebar_state.MARKS.index, default="done")
        marks = [first, *(said["state"]["mark"] for said in units.values())]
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
        self.cards, self.read = cards, _read(cards, **given)
        return {u["key"]: u for u in self.read["units"]}


class TestOneUnitOfSeveralEntries(unittest.TestCase):
    """A Unit retried apart from its pull request, or onto a second one, is one Unit wherever it is counted."""

    def _apart(self, status: str = "running", pr: Any = None, planned: Optional[int] = None, unit: str = "u1", **card: Any) -> dict[str, Any]:
        cards = [*_built(), *sb._stamped([_card("t_b2", "build", status, T0 + 1000, pr=pr, **card)], unit)]
        return _read(cards, meta={"planned_units": planned, "change_gates": [_gate(ready=False)]})

    def test_a_retry_onto_a_second_pull_request_that_needs_the_owner_is_one_situation(self):
        def moved(cards: list[dict[str, Any]], unit: str) -> list[dict[str, Any]]:
            return [{**c, "id": f"{c['id']}x", "parents": [f"{p}x" for p in c["parents"]], "pr": _pr(8), "unit": unit, "body": f"- Unit: `{unit}`\n",
                     **{k: c[k] + 1000 for k in ("created_at", "started_at", "completed_at")}} for c in cards]

        rejected = [{**c, "verdict": "reject" if c["phase"] == "verify-code" else c["verdict"]} for c in sb._verified()[0]]
        gates = [_gate(ready=False, check="fail"), {**_gate(at="2027-01-01T01:00:00+00:00"), "change_id": 8}]
        for name, cards, want, also in (
                ("alone", moved(rejected, "u1"), {"you": 1, "stop": 0}, False), ("retried", [*_built(), *moved(rejected, "u1")], {"you": 1, "stop": 0}, False),
                ("two Units", [*_built(), *moved(rejected, "u2")], {"you": 1, "stop": 1}, True)):
            with self.subTest(name):
                read = _read(cards, gate_targets=[fx._target(), fx._target(change_id=8)], meta={"change_gates": gates})
                self.assertEqual(_tally(read), {"move": 0, "wait": 0, **want})
                self.assertEqual("Also 1 stopped." in read["sidebar"]["state"]["reason"], also)
                self.assertEqual(len(_by_unit(read)), 2 if also else 1)

    def test_a_retry_apart_that_asks_the_owner_asks_for_its_pull_request_too(self):
        for given, want in (({}, ("move", "Building")), ({"status": "blocked", "block_kind": "needs_input"}, ("you", "Answer the worker"))):
            read = self._apart(**given)
            self.assertEqual([_said(u["sidebar"]["state"]) for u in read["units"]], [want] * 2)
            self.assertEqual((_tally(read)[want[0]], sum(_tally(read).values())), (1, 1))

    def test_planned_units_that_have_not_started_are_counted_by_unit(self):
        for name, given, left in (("linked", {"pr": _pr()}, 1), ("not linked yet", {}, 1), ("another Unit", {"unit": "u2"}, 0)):
            with self.subTest(name):
                self.assertEqual(self._apart(planned=2, **given)["sidebar"]["not_started_count"], left)

    def test_merged_and_known_units_are_counted_by_unit(self):
        cards = [*_built(), *sb._stamped([_card("t_b2", "build", "done", T0 + 1000, pr=_pr(8))])]
        meta = {"merged_prs": [{"repo": "acme/api", "number": n} for n in (7, 8)]}
        read = _read(cards, meta=meta)
        self.assertEqual((read["sidebar"]["merged_count"], read["sidebar"]["state"]["reason"]), (
            1, "The one known Unit is merged. No plan size, so it may not be finished."))
        read = _read(cards, meta={**meta, "planned_units": 2})
        self.assertEqual((read["sidebar"]["not_started_count"], _said(read["sidebar"]["state"])), (1, ("stop", "Next Unit never started")))

    def test_an_archived_retry_leaves_its_unit_one(self):
        cards = [*_built(), *sb._stamped([_card("t_b2", "build", "done", T0 + 1000, pr=_pr(8)), _card("t_b3", "build", "archived", T0 + 2000, pr=_pr(8))])]
        self.assertEqual((len(_read(cards)["units"]), len(_by_unit(_read(cards)))), (2, 1))

    def test_a_shared_blocker_holds_each_unit_once(self):
        cards = [*sb._stamped([_card("t_b8", "build", "done", T0, pr=_pr(8)), _card("t_b9", "build", "done", T0 + 9, pr=_pr(9))]),
                 *sb._stamped([_card("t_c", "build", "done", T0 + 1, pr=_pr(10))], "u2")]
        waits = {"ws-a": {f"pr:acme/api#{n}": {"ref": "#5", "url": "https://github.com/acme/api/pull/5"} for n in (8, 9, 10)}}
        read = _read(cards, waits=waits)
        [row] = read["sidebar"]["rows"]
        self.assertEqual((row["state"]["reason"], sorted(row["state"]["affected_units"])), ("Holds 2 Units.", ["pr:acme/api#10", "pr:acme/api#9"]))
        self.assertEqual(([u["sidebar"]["filters"] for u in read["units"]], _tally(read)["wait"]), ([[]] * 3, 1))


class _Landing:
    """One Unit of #7, then maybe of #8 too, beside another Unit, walked through what can happen to it. It keeps what is true:
    its newest Build, every read of each Change in order, how each Change ended and every try to land."""

    HOLDS = {"conflicts": CONFLICTS, "behind": BEHIND, "changes": CHANGES, "fails": FAILS}
    FOUND = {"clean": {}, "clean again": {}, "runs": RUNS, "cut": CUT, "elsewhere": {"head_sha": OTHER_SHA}, **HOLDS}
    EVENTS = (*["good_read"] * 5, *["failed_read"] * 4, *["land"] * 6, "retry", "retry", "finish", "finish", "finish", "ask", "wait", "merge", "close")

    def __init__(self, seed: int) -> None:
        self.random, self.now, self.ask_first = random.Random(seed), float(T0), seed % 3 == 0
        self.cards: list[dict[str, Any]] = sb._stamped([_card("t_other", "build", "running", T0, pr=_pr(99))], "u9")
        self.receipts: list[dict[str, Any]] = []
        self.reads: dict[int, list[tuple[float, Optional[str], dict[str, Any]]]] = {7: [], 8: []}
        self.tries: list[LandTry] = []
        self.reading: tuple[Any, ...] = ()
        self.ends: dict[int, str] = {}
        self.build(7, linked=True)
        self.finish()

    def build(self, number: int, linked: bool) -> None:
        self.number, self.head = number, f"{len(self.cards) + 16:02x}" * 20
        self.newest = _card(f"t_b{len(self.cards)}", "build", "running", self.now, pr=_pr(number, None) if linked else None)
        self.cards += sb._stamped([self.newest])
        self.newest = self.cards[-1]

    def finish(self) -> bool:
        """The Build ends and its checks end at once; one in five is rejected."""
        if self.newest["status"] == "done":
            return False
        self.passed = self.random.random() < 0.8
        self.newest.update(status="done", block_kind=None, completed_at=self.now + 5, pr=_pr(self.number, self.head))
        for lane in ("code", "behavior"):
            self.cards += sb._stamped([_card(f"t_v{len(self.cards)}", f"verify-{lane}", "done", self.now + 70, pr=_pr(self.number, self.head),
                                             parents=[self.newest["id"]], verdict="pass" if self.passed or lane == "behavior" else "reject")])
        self.receipts.append(_receipt(self.now + 60, decision=f"d{len(self.cards)}", head=self.head, number=self.number))
        self.now += 100
        return True

    def retry(self) -> bool:
        if self.newest["status"] == "done" and len(self.ends) < 2:
            self.build(self.random.choice([n for n in (7, 8) if n not in self.ends]), linked=self.random.random() < 0.5)
            return True
        return False

    def ask(self) -> bool:
        if self.newest["status"] == "running":
            self.newest.update(status="blocked", block_kind="needs_input")
            return True
        return False

    def wait(self) -> bool:
        self.now += 3600
        return True

    def _end(self, how: str) -> bool:
        """The forge is seen to have merged or closed a Change that is still open."""
        known = {(c["pr"] or {}).get("number") for c in self.cards} & {7, 8} - self.ends.keys()
        if not known:
            return False
        number = self.random.choice(sorted(known))
        self.ends[number] = how
        return self._store(how, number)

    def merge(self) -> bool:
        return self._end("merged")

    def close(self) -> bool:
        return self._end("closed")

    def _store(self, what: Optional[str], number: Optional[int] = None) -> bool:
        if number is None:
            known = [n for n in (7, 8) if any((c["pr"] or {}).get("number") == n for c in self.cards)] + [self.number] * 2
            number = self.random.choice([n for n in known if n not in self.ends] or [0])  # an ended Change is not read again
        if not number:
            return False
        head = next((c["pr"]["head_sha"] for c in reversed(self.cards) if (c["pr"] or {}).get("number") == number and c["pr"]["head_sha"]), OTHER_SHA)
        previous = self.reads[number][-1][2] if self.reads[number] else None
        self.reads[number].append((self.now, what, _snapshot(self.now, number, head, {"state": what.upper()} if what in ("merged", "closed") else self.FOUND[what] if what else None, previous)))
        return True

    def good_read(self) -> bool:
        return self._store(self.random.choice(list(self.FOUND)))

    def failed_read(self) -> bool:
        return self._store(None)

    def land(self) -> bool:
        if self.newest["status"] != "done" or not self.passed or self.number in self.ends:
            return False
        result, lost = self.random.choice((("queued", False), ("refused", False), ("refused", True)))
        self.tries.append(LandTry("acme/api", self.number, self.head, result, sb._iso(self.now), lost))
        return True

    def read(self, paused: bool = False) -> dict[str, Any]:
        runs = _done_runs([c for c in self.cards if c["status"] in ("running", "done")])
        policy = {} if self.ask_first else TestMergeTries.AUTO
        return _read(self.cards, runs, now=int(self.now * 1000) + 1000, land_tries=self.tries, receipts=self.receipts, reading=self.reading, paused=paused,
                     gate_targets=[fx._target(change_id=n, head_sha=None) for n in (7, 8)], **policy, meta={
                         "planned_units": 3, "mechanical_verifications": self.receipts[-1:], "change_gates": [r[-1][2] for r in self.reads.values() if r]})

    # --- what is then true of the Unit ---

    def speaks(self) -> int:
        """The Change that says what the Unit is doing: that of its newest Build, or, once that one was closed and nothing newer was
        started, the newest one that is not seen to have ended."""
        built = [c["pr"]["number"] for c in self.cards if c["phase"] == "build" and c["unit"] == "u1" and c["pr"]]
        others = [n for n in reversed(built) if n not in self.ends]
        return others[0] if others and self.newest["status"] != "running" and self.ends.get(built[-1]) == "closed" else self.number

    def head_of(self, number: int) -> str:
        """The commit of the last Build of ``number`` that ended, or of the newest Build."""
        heads = [c["pr"]["head_sha"] for c in self.cards if c["phase"] == "build" and (c["pr"] or {}).get("number") == number]
        return self.head if number == self.number else str(heads[-1])

    def mine(self) -> list[LandTry]:
        return [t for t in self.tries if t.head_sha == self.head_of(self.speaks())]

    def good_since(self, ts: str) -> list[str]:
        return [what for at, what, _ in self.reads[self.speaks()] if what is not None and sb._iso(at) > ts]

    def unanswered(self) -> bool:
        sent = next((t for t in reversed(self.mine()) if t.unconfirmed or t.result == "queued"), None)
        return sent is not None and sent.unconfirmed and not self.good_since(sent.ts)

    def merging(self) -> bool:
        queued = next((t for t in reversed(self.mine()) if t.result == "queued"), None)
        if self.unanswered() or queued is None:
            return False
        later = self.good_since(queued.ts)
        return not later or self.last() not in (None, "elsewhere", *self.HOLDS)

    def over(self) -> Optional[str]:
        """How the Unit ended: not while its newest Build works, its newest Change is open, or that one was closed and another is open.
        Then any merge says so, then the close."""
        built = [c["pr"]["number"] for c in self.cards if c["phase"] == "build" and c["unit"] == "u1" and c["pr"]]
        if self.ends.get(self.number) == "merged" and self.newest["pr"]:
            return "merged"
        if self.newest["status"] == "running" or built[-1] not in self.ends or self.ends[built[-1]] == "closed" and set(built) - self.ends.keys():
            return None
        return "merged" if "merged" in self.ends.values() else "closed"

    def last(self) -> Optional[str]:
        return self.reads[self.speaks()][-1][1] if self.reads[self.speaks()] else "unread"


class TestEveryLanding(unittest.TestCase):
    """What holds of a Unit's words after every step of many orders of reads, tries to land and retries (`_Landing`)."""

    def _check(self, walk: _Landing, read: dict[str, Any]) -> dict[str, Any]:
        units = _by_unit(read)  # all entries of a Unit agree
        self.assertEqual(len(units), 2)
        key = next(k for k in units if not k.endswith("#99"))
        state: dict[str, Any] = units[key]["state"]
        asked = any(i["lane"] == "needs_you" and read["leads"].get(i["unit_key"]) == key for i in read["items"])
        self.assertEqual(state["mark"] == "you", asked, state)
        self.assertEqual(_tally(read), {m: [u["state"]["mark"] for u in units.values()].count(m) for m in TALLIED})
        self.assertEqual((read["sidebar"]["not_started_count"], read["sidebar"]["merged_count"]), (1, int(walk.over() == "merged")))
        if walk.over() and not asked:
            self.assertEqual(_said(state), {"merged": ("done", "Merged"), "closed": ("closed", "Closed, not merged")}[str(walk.over())])
            return state
        built, said = walk.newest["status"] == "done", _said(state)
        if state["mark"] == "move":  # a mover is never claimed without evidence
            self.assertTrue({"Building": walk.newest["status"] == "running", "Merging": built and walk.merging(), "CI · 1 of 2": built and walk.last() == "runs",
                             "CI running": built and walk.last() == "cut", "Checking CI": built and bool(walk.reading)}[state["phrase"]], state)
        if built and not asked:
            self.assertEqual(said == ("stop", "Can’t tell if it merged"), walk.unanswered(), state)
            self.assertEqual(said == ("move", "Merging"), walk.merging(), state)
        return state

    def _check_pause(self, plain: dict[str, Any], paused: dict[str, Any]) -> None:
        """A pause holds what waits or stopped and leaves the rest: no Card is queued here, so all that moves really runs, also beside what is held."""
        for key, unit in plain.items():
            state, now = unit["state"], paused[key]["state"]
            if state["mark"] not in ("stop", "wait"):
                self.assertEqual(now, state)
            elif now["mark"] == "move":  # what ran beside it
                self.assertIn(now["phrase"].partition(" · ")[0], ("CI", "CI running", "Checking CI"))
                self.assertIn(f"{state['phrase']}.", now["reason"])
            else:
                self.assertEqual((*_said(now), now["reason"].partition(". ")[0]), ("park", "Paused by you", str(state["phrase"]) + "." * (". " not in now["reason"])))

    def test_the_words_follow_every_order_of_reads_tries_and_retries(self):
        phrases: collections.Counter[str] = collections.Counter()
        for seed in range(80):
            walk, trace = _Landing(seed), ["build"]
            with self.subTest(seed=seed, trace=trace):
                state = self._check(walk, walk.read())
                while len(trace) < 12:
                    walk.now += 7
                    event = walk.random.choice(walk.EVENTS)
                    before = self._check(walk, walk.read())
                    if not getattr(walk, event)():
                        continue
                    trace.append(event)
                    walk.now += 1
                    walk.reading = (("acme-api", walk.number, None),) if walk.random.random() < 0.3 else ()
                    read = walk.read()
                    state = self._check(walk, read)
                    self._check_pause(_by_unit(read), _by_unit(walk.read(paused=True)))
                    phrases[state["phrase"]] += 1
                    if event == "failed_read" and _said(state) != _said(before) and before["phrase"] not in ("CI not read yet", "Checking CI"):
                        # Never more certain. What the owner could merge before, nobody can now: then its retry or a merge is seen.
                        self.assertIn(state["phrase"], ("Lost sight of CI", "Can’t tell if it merged", *["Building", "Merging", "Merged"] * (before["mark"] == "you")), before)
        for phrase in ("Merging", "Can’t tell if it merged", "Lost sight of CI", "Checking CI", "CI not read yet", "CI running", "CI · 1 of 2", "The merge was refused",
                       "Approve the merge", "Answer the worker", "Accept or dismiss the rejection", "Building", "Conflicts with its base", "CI failed", "Ready to merge",
                       "Merged", "Closed, not merged"):
            self.assertGreater(phrases[phrase], 0, phrases)


class TestReviewedCases(unittest.TestCase):
    """What the reviewers of #876 ran against f5ad7374e, each beside the control they gave."""

    def test_a_pause_through_its_route_holds_a_queued_verify_and_leaves_one_that_runs(self):
        start_legacy_gate_stub()
        self.addCleanup(stop_legacy_gate_stub)
        for runs, before, after in ((False, "Starting Verify", ("park", "Paused by you")), (True, "AI checks · 0 of 2", ("move", "AI checks · 0 of 2"))):
            with self.subTest(runs=runs), wp._home():
                from hermes_cli import kanban_db as kb

                with wpc._board() as conn:
                    build = wpc._create(conn, "[build] one", body="## Factonio Build Card\n- Unit: `u1`\n")
                    kb.claim_task(conn, build)
                    kb.complete_task(conn, build, result="done", summary="ok", metadata={"phase": "build", "repo": "acme/api", "pr_number": 7, "head_sha": SHA})
                    checks = [wpc._create(conn, f"[verify:{kind}] acme/api#7", skill=f"factonio:verify-{kind}", parents=[build], body=(
                        f"## Card\n- Repository: `acme/api`\n- Pull Request: `acme/api#7`\n- Expected HEAD SHA: `{SHA}`\n- Unit: `u1`\n")) for kind in ("code", "behavior")]
                    if runs:
                        kb.claim_task(conn, checks[0])
                client = wp._client()
                for want in (("move", before), after):
                    listed, detail = wp._listed(client), wp._detail(client)
                    self.assertEqual((listed["sidebar"], [u["sidebar"] for u in listed["units"]]), (detail["sidebar"], [u["sidebar"] for u in detail["units"]]))
                    self.assertEqual([_said(listed["sidebar"]["state"]), *(_said(u["sidebar"]["state"]) for u in listed["units"])], [want] * 2)
                    totals = client.get(f"{wp.API}/v2/workstreams").json()["sidebar_totals"]["tallies"]["active"]
                    self.assertEqual((totals["move"], listed["running_count"]), (int(want[0] == "move"), int(runs)))
                    self.assertEqual(wp._post(client, "pause").status_code, 200)

    def test_a_change_closed_before_its_ai_checks_ends_its_unit_and_its_workstream(self):
        cards, kw = sb._verified()
        for name, board, receipts, state, want, left in (
                ("after its AI checks", cards, True, "CLOSED", ("closed", "Closed, not merged"), "Left open"), ("before them", cards[:1], True, "CLOSED", ("closed", "Closed, not merged"), "Left open"),
                ("right after its Build", cards[:1], False, "CLOSED", ("closed", "Closed, not merged"), "Left open"),
                ("still open", cards[:1], False, "OPEN", ("stop", "Verify never started"), "Verify never started"),
                ("a new Build queued", [*cards, *sb._stamped([_card("t_n", "build", "ready", T0 + 1000, pr=_pr())])], True, "CLOSED", ("wait", "Waits for a worker"), "Waits for a worker")):
            with self.subTest(name):
                known = kw["receipts"] if receipts else []
                read = _read(board, receipts=known, meta={"mechanical_verifications": known, "change_gates": [_snapshot(1_798_761_600, 7, SHA, {"state": state}, None)]})
                self.assertEqual((_said(_unit(read)), read["sidebar"]["state"]["phrase"], _tally(read)["stop"]), (want, left, int(want[0] == "stop")))

    def test_a_merge_outlives_the_retry_that_was_closed(self):
        cards, kw = sb._verified()
        again = [{**c, "id": f"{c['id']}x", "parents": [f"{p}x" for p in c["parents"]], "pr": _pr(8), **{k: c[k] + 1000 for k in ("created_at", "started_at", "completed_at")}}
                 for c in cards]
        merged, closed = ("done", "Merged"), ("closed", "Closed, not merged")
        for ends, want in ((("MERGED",), merged), (("MERGED", "CLOSED"), merged), (("CLOSED", "MERGED"), merged), (("MERGED", "MERGED"), merged), (("CLOSED", "CLOSED"), closed)):
            with self.subTest(ends=ends):
                gates = [_snapshot(1_798_761_600, 7 + n, SHA, {"state": end}, None) for n, end in enumerate(ends)]
                read = _read([*cards, *(again if len(ends) == 2 else [])], receipts=kw["receipts"], gate_targets=[fx._target(), fx._target(change_id=8)],
                             meta={"planned_units": 1, "mechanical_verifications": kw["receipts"], "change_gates": gates})
                self.assertEqual([_said(u["sidebar"]["state"]) for u in read["units"]], [want] * len(ends))
                self.assertEqual(read["sidebar"]["merged_count"], int(want == merged))

    def test_units_that_wait_for_one_unit_of_two_entries_share_it(self):
        first = [*sb._stamped([_card("t_b1", "build", "blocked", T0, pr=_pr())]), *sb._stamped([_card("t_b2", "build", "ready", T0 + 10)])]
        later = [sb._stamped([_card(cid, "build", "todo", T0 + 20, parents=[parent])], unit)[0] for cid, parent, unit in (("t_c", "t_b1", "u2"), ("t_d", "t_b2", "u3"))]
        self.assertEqual([r["state"]["reason"] for r in _read([*first, *later])["sidebar"]["rows"]], ["Holds 2 Units."])

    def test_a_reviewer_whose_card_is_blocked_is_not_moving(self):
        for status, want in (("running", ("move", "Reviewers · 0 of 1")), ("blocked", ("stop", "sec is blocked"))):
            cards, kw = sb._verified()
            kw["specialist_reviews"] = {KEY: _decided("blocked", [{**_reviewer("sec", "required", "pending"), "card_id": "t_s"}])}
            self.assertEqual(_said(_unit(_read([*cards, *sb._stamped([_card("t_s", "verify-specialist", status, T0 + 90)])], **kw))), want)

    def test_what_still_runs_of_a_closed_change_is_said(self):
        late = [*sb._verified()[0][:2], *sb._stamped([_card("t_n", "build", "running", T0 + 1000, pr=_pr())])]
        late[1] = {**late[1], "status": "running", "verdict": None, "completed_at": None}
        self.assertEqual(_said(_unit(_read(late, meta=sb._verified(state="closed")[1]["meta"]))), ("move", "Building"))  # the newest of what runs
        cards, kw = sb._verified(state="closed")
        kw["specialist_reviews"] = {KEY: _decided("blocked", [{**_reviewer("sec", "required", "pending"), "card_id": "t_s"}])}
        for status, want in (("running", ("move", "Reviewers")), ("ready", ("closed", "Closed, not merged"))):
            self.assertEqual(_said(_unit(_read([*cards, *sb._stamped([_card("t_s", "verify-specialist", status, T0 + 90)])], **kw))), want)
        with rl._home():
            assessment = rl._assessed(rl._tools())
            for state, status, want in (("OPEN", "running", ("move", "Assessing 2 failed rounds")), ("CLOSED", "running", ("move", "Assessing 2 failed rounds")),
                                        ("CLOSED", "blocked", ("stop", "The Retry assessment is blocked"))):
                gate = _snapshot(T0, 7, OTHER_SHA, {"state": state}, None)
                write_gate_snapshot({**gate, "repo": rl.REPO, "repo_slug": rl.SLUG, "url": f"https://github.com/{rl.REPO}/pull/7"})
                rl._set(assessment, status, started=T0 if status == "running" and state == "OPEN" else None)
                self.assertEqual(_said(rl._Api().unit()["sidebar"]["state"]), want)


class TestAnOpenChangeBesideAClosedRetry(unittest.TestCase):
    """A Unit whose newest Change was closed is not over while another of its Changes is open: it says what that one is doing."""

    SAYS = {"OPEN": None, "CLOSED": ("closed", "Closed, not merged"), "MERGED": ("done", "Merged")}
    DOING = {7: ({**RUNS}, ("move", "CI · 1 of 2")), 8: (CONFLICTS, ("stop", "Conflicts with its base")), 9: (CHANGES, ("stop", "Changes requested on the pull request"))}

    def _unit_of(self, *changes: dict[str, Any], tries: tuple[LandTry, ...] = (), paused: bool = False, reject: bool = False) -> dict[str, Any]:
        """One Unit with a verified round on each of #7, #8 and #9 in turn, and what the last read of each found."""
        cards = [{**c, "id": f"{c['id']}{n}", "parents": [f"{p}{n}" for p in c["parents"]], "pr": _pr(7 + n),
                  **{k: c[k] + 1000 * n for k in ("created_at", "started_at", "completed_at")},
                  "verdict": "reject" if reject and n == 0 and c["phase"] == "verify-code" else c["verdict"]}
                 for n in range(len(changes)) for c in sb._verified()[0]]
        receipts = [_receipt(T0 + 1000 * n + 60, decision=f"d{n}", number=7 + n) for n in range(len(changes))]
        gates = [_snapshot(T0 + 5000, 7 + n, SHA, found, None) for n, found in enumerate(changes)]
        return _read(cards, now=int(T0 + 5010) * 1000, receipts=receipts, land_tries=list(tries), paused=paused, gate_targets=[fx._target(change_id=n) for n in (7, 8, 9)],
                     meta={"mechanical_verifications": receipts[-1:], "change_gates": gates, "planned_units": 1}, **TestMergeTries.AUTO)

    def _check(self, read: dict[str, Any], want: tuple[str, str]) -> None:
        """Every entry and the header say ``want``, the Unit is counted once, and nothing says it is over unless it is."""
        [unit] = _by_unit(read).values()
        over = want[0] in ("done", "closed")
        self.assertEqual(_said(unit["state"]), want)
        self.assertEqual(_tally(read), {m: int(m == want[0]) for m in TALLIED})
        self.assertEqual(_said(read["sidebar"]["state"]), ("open", "Left open") if over else want)
        self.assertEqual((bool(read["sidebar"]["rows"]), read["sidebar"]["merged_count"], unit["group"]), (over, int(want[0] == "done"), want[0] if over else "current"))

    def test_every_way_up_to_three_changes_of_a_unit_stand(self):
        """From the Specification: the newest Change decides while it is open or once it merged. When it was closed the newest one still
        open does, else a merge, else the close. Each open Change is at something else, so the words tell which one speaks."""
        for ends in (e for n in (1, 2, 3) for e in itertools.product(self.SAYS, repeat=n)):
            with self.subTest(ends=ends):
                still = [n for n, end in enumerate(ends, 7) if end == "OPEN"]
                by_newest = {"OPEN": "OPEN", "MERGED": "MERGED", "CLOSED": next((e for e in ("OPEN", "MERGED") if e in ends), "CLOSED")}[ends[-1]]
                want = self.SAYS[by_newest] or self.DOING[still[-1]][1]
                self._check(self._unit_of(*(self.DOING[n][0] if end == "OPEN" else {"state": end} for n, end in enumerate(ends, 7))), want)

    def test_the_older_change_says_what_it_says_alone(self):
        queued = (LandTry("acme/api", 7, SHA, "queued", sb._iso(T0 + 5001), False),)
        lost = (LandTry("acme/api", 7, SHA, "refused", sb._iso(T0 + 5001), True),)
        for name, found, tries, want in (
                ("CI runs", RUNS, (), ("move", "CI · 1 of 2")), ("CI failed", FAILS, (), ("stop", "CI failed")), ("conflicts", CONFLICTS, (), ("stop", "Conflicts with its base")),
                ("queued merge", {}, queued, ("move", "Merging")), ("unanswered merge", {}, lost, ("stop", "Can’t tell if it merged")), ("clean", {}, (), ("unknown", "Ready to merge"))):
            for paused in (False, True):
                with self.subTest(name, paused=paused):
                    alone, beside = (self._unit_of(found, *more, tries=tries, paused=paused) for more in ((), ({"state": "CLOSED"},)))
                    [state], [also] = ([u["state"] for u in _by_unit(r).values()] for r in (alone, beside))
                    self.assertEqual({**also, "reason": str(also["reason"]).replace(sidebar_state.RETRY_CLOSED, "").strip() or "None"}, {**state, "reason": str(state["reason"])})
                    if not paused:
                        self._check(beside, want)

    def test_a_rejected_change_whose_retry_was_closed_is_stopped_and_says_so(self):
        [unit] = _by_unit(self._unit_of({}, {"state": "CLOSED"}, reject=True)).values()
        self.assertEqual((_said(unit["state"]), unit["state"]["reason"]), (("stop", "AI checks rejected it"), sidebar_state.RETRY_CLOSED))

    def test_a_change_nobody_has_read_is_not_known_to_have_ended(self):
        cards = [*_built(), *sb._stamped([_card("t_b2", "build", "done", T0 + 1000, pr=_pr(8))])]
        read = _read(cards, gate_targets=[fx._target(), fx._target(change_id=8)], meta={"change_gates": [_snapshot(T0 + 2000, 8, SHA, {"state": "CLOSED"}, None)]})
        self.assertEqual({_said(u["sidebar"]["state"]) for u in read["units"]}, {("unknown", "CI not read yet")})

    def test_a_branch_older_than_a_closed_pull_request_is_its_past(self):
        local = {"local_target": {"repo": "acme/api", "branch": "feat/a", "head_sha": SHA, "base_branch": "main"}}
        cards = sb._stamped([_card("t_b1", "build", "done", T0, **local), _card("t_b2", "build", "done", T0 + 1000, pr=_pr(8))])
        read = _read(cards, gate_targets=[fx._target(change_id=8)], meta={"change_gates": [_snapshot(T0 + 2000, 8, SHA, {"state": "CLOSED"}, None)]})
        self.assertEqual([_said(u["sidebar"]["state"]) for u in read["units"]], [("closed", "Closed, not merged")] * 2)

    def test_both_mounted_reads_say_what_the_open_one_is_doing(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        closed, moves = ("closed", "Closed, not merged"), ("move", "CI · 0 of 1")
        for ends, want in ((("OPEN",), moves), (("OPEN", "CLOSED"), moves), (("CLOSED", "CLOSED"), closed)):
            memo.clear()
            with self.subTest(ends=ends), cf.seeded(changes=()) as home:
                with connect_closing(db_path=home / "kanban.db") as conn:
                    for n in range(7, 7 + len(ends)):
                        with mock.patch("time.time", return_value=cf.T0.timestamp() - 600 + n * 10):
                            build = kb.create_task(conn, title=f"[build] #{n}", assignee="factonio", tenant="ws-ci", skills=["factonio:build"],
                                                   initial_status="running", body="- Unit: `u1`\n- Repository: `acme/sample`\n")
                            assert kb.complete_task(conn, build, summary="Built", fire_lifecycle_hook=False,
                                                    metadata={"repo": "acme/sample", "pr_number": n, "head_sha": cf.HEAD})
                for n, end in enumerate(ends, 7):
                    cf.capture(cf.T0, cf.RUNNING if n == 7 else cf.PASSING, change_id=n, state=end)
                client = cf._Reads().client
                with mock.patch("factonio.projections.ci_freshness.now_ms", return_value=cf.ms(cf.T0) + 1000):
                    listed, detail = (client.get(f"{cf.API}/v2/workstreams{path}").json() for path in ("", "/ws-ci"))
                [row] = listed["workstreams"]
                self.assertEqual((row["sidebar"], [u["sidebar"] for u in row["units"]]), (detail["sidebar"], [u["sidebar"] for u in detail["units"]]))
                self.assertEqual([_said(u["sidebar"]["state"]) for u in row["units"]], [want] * len(ends))
                rows = [_said(r["state"]) for r in row["sidebar"]["rows"]]
                self.assertEqual((("open", "Left open") in rows, row["sidebar"]["header_mark"] == "move", listed["sidebar_totals"]["tallies"]["active"]["move"]),
                                 (False, True, 1) if want == moves else (True, False, 0))


class TestOneNeed(unittest.TestCase):
    """A Card that works for a Unit beside its rounds and asks the owner something is one situation: a row that needs the owner."""

    def _asks(self, *kinds: Optional[str], policy: Any = None, paused: bool = False, **gate: Any) -> dict[str, Any]:
        """A verified Unit with a required reviewer per ``kinds``, each blocked for that reason."""
        cards, kw = sb._verified(**gate)
        ids = [f"t_s{n}" for n in range(len(kinds))]
        kw["specialist_reviews"] = {KEY: _decided("blocked", [{**_reviewer(f"sec{n}", "required", "pending"), "card_id": cid} for n, cid in enumerate(ids)])}
        cards += sb._stamped([_card(cid, "verify-specialist", "blocked", T0 + 90, block_kind=kind) for cid, kind in zip(ids, kinds, strict=True)])
        return _read(cards, paused=paused, **(TestMergeTries.AUTO if policy is None else policy), **kw)

    def test_a_blocked_reviewer_that_asks_is_counted_as_the_owners_only(self):
        asks, stops = ("you", "Answer the worker"), ("stop", "sec0 is blocked")
        for kinds, want, tally in (((None,), stops, {"stop": 1}), (("needs_input",), asks, {"you": 1}), (("needs_input", "needs_input"), asks, {"you": 2}),
                                   ((None, "needs_input"), asks, {"you": 1})):
            for paused in (False, True):
                with self.subTest(kinds=kinds, paused=paused):
                    read = self._asks(*kinds, paused=paused)
                    said = _unit(read)
                    self.assertEqual(_said(said), ("park", "Paused by you") if paused and want == stops else want)
                    self.assertEqual({m: n for m, n in _tally(read).items() if n}, {} if paused and want == stops else tally)
                    self.assertEqual(len([r for r in read["sidebar"]["rows"] if r["item_id"]]), kinds.count("needs_input"))  # each question keeps its row
                    self.assertNotIn("stopped", str(read["sidebar"]["state"]["reason"]))

    def test_a_question_of_another_unit_and_a_need_of_its_own_count_beside_it(self):
        read = self._asks("needs_input")
        other = sb._stamped([_card("t_o", "build", "blocked", T0 + 5, pr=_pr(9))], "u2")
        cards, kw = sb._verified()
        kw["specialist_reviews"] = {KEY: _decided("blocked", [{**_reviewer("sec", "required", "pending"), "card_id": "t_s"}])}
        asks = sb._stamped([_card("t_s", "verify-specialist", "blocked", T0 + 90, block_kind="needs_input")])
        self.assertEqual({m: n for m, n in _tally(_read([*cards, *asks, *other], **TestMergeTries.AUTO, **kw)).items() if n}, {"you": 1, "stop": 1})
        cards[1] = {**cards[1], "verdict": "reject"}
        both = _read([*cards, *asks], **TestMergeTries.AUTO, **kw)
        self.assertEqual((_said(_unit(both)), _tally(both)["you"]), (("you", "Accept or dismiss the rejection"), 2))
        self.assertEqual(_tally(read)["you"], 1)

    def test_a_merged_unit_stays_merged_beside_a_question_still_open(self):
        read = self._asks("needs_input", state="merged")
        self.assertEqual((_said(_unit(read)), read["sidebar"]["merged_count"], _tally(read)["you"]), (("done", "Merged"), 1, 1))

    def test_a_blocked_assessment_that_asks_is_counted_as_the_owners_only(self):
        with rl._home():
            assessment = rl._assessed(rl._tools())
            for kind, want in ((None, ("stop", 1, 0)), ("needs_input", ("you", 0, 1))):
                rl._set(assessment, "blocked", kind=kind)
                detail = rl._Api().detail()
                [unit] = detail["units"]
                marks = [f for r in (*detail["sidebar"]["rows"], unit["sidebar"]) for f in r["filters"]]
                self.assertEqual((unit["sidebar"]["state"]["mark"], marks.count("stop"), marks.count("you")), want)


class _Visits:
    """How often anything looked at an entry of a wrapped collection. It gives the same answers."""

    def __init__(self) -> None:
        self.count = 0

    def _each(self, entries: Any) -> Any:
        for entry in entries:
            self.count += 1
            yield entry

    def rows(self, entries: Any) -> Any:
        visits = self

        class Rows(list):  # type: ignore[type-arg]
            def __iter__(self) -> Any:
                return visits._each(super().__iter__())
        return Rows(entries)

    def index(self, entries: Any) -> Any:
        visits = self

        class Index(dict):  # type: ignore[type-arg]
            def __iter__(self) -> Any:
                return visits._each(super().__iter__())

            def items(self) -> Any:
                return visits._each(super().items())

            def __getitem__(self, key: Any) -> Any:
                visits.count += 1
                return super().__getitem__(key)

            def get(self, key: Any, default: Any = None) -> Any:
                visits.count += 1
                return super().get(key, default)
        return Index(entries)


class TestIndexedReads(unittest.TestCase):
    """What a Workstream's states cost grows with its Units, Inbox items and landing tries, never with their product."""

    SIZES = (8, 16, 32, 64)

    def _visits(self, n: int, **card: Any) -> tuple[dict[str, int], dict[str, Any]]:
        """The visits while ``n`` Units, each with one Build, a try to land and a Retry-limit view, are read."""
        ask = card.get("status") == "blocked"
        cards = [_card(f"t_b{i}", "build", card.get("status", "done"), T0 + i, pr=_pr(7 + i), unit=f"u{i}", repo_stamp="acme/api", **({"block_kind": "needs_input"} if ask else {}))
                 for i in range(n)]
        gates = [] if ask else [_snapshot(1_798_761_600, 7 + i, SHA, {"state": "CLOSED"}, None) for i in range(n)]
        units, items, tries, views = (_Visits() for _ in range(4))
        states, recorded = sidebar_state.states, ws.sidebar.recorded

        def counted(source: Any, paused: Any) -> Any:
            facts = {**source.facts["sidebar"], "leads": units.index(source.facts["sidebar"]["leads"])}
            return states(source._replace(items=items.rows(source.items), facts={**source.facts, "sidebar": facts}), paused)

        def read(rows: Any, keys: Any, _: Any, facts: Any) -> Any:
            return recorded(rows, keys, views.index({f"t_b{i}": {"live": None, "item": None, "detail": {"amendment": None}} for i in range(n)}), facts)

        with mock.patch.object(sidebar_state, "states", counted), mock.patch.object(ws.sidebar, "recorded", read):
            served = _read(cards, gate_targets=[fx._target(change_id=7 + i) for i in range(n)], meta={"change_gates": gates},
                           land_tries=tries.rows(LandTry("acme/api", 7 + i, SHA, "queued", sb._iso(T0 + 9), False) for i in range(n)))
        return {"units": units.count, "items": items.count, "tries": tries.count, "views": views.count}, served

    def test_twice_the_units_or_questions_is_at_most_twice_the_visits(self):
        for name, card, mark in (("closed Units", {}, "closed"), ("owner prompts", {"status": "blocked"}, "you")):
            before: dict[str, int] = {}
            for n in self.SIZES:
                visits, read = self._visits(n, **card)
                self.assertEqual([u["sidebar"]["state"]["mark"] for u in read["units"]], [mark] * n)
                self.assertEqual(_tally(read)["you"], n if mark == "you" else 0)
                for what, count in visits.items():
                    with self.subTest(name, n=n, what=what):
                        self.assertLessEqual(count, 2 * before.get(what, count))
                before = visits

    def test_the_first_question_in_inbox_order_is_the_units(self):
        cards = [*_built(), *sb._stamped([_card(f"t_v{n}", "verify-code", "blocked", T0 + 10 + n, pr=_pr(), parents=["t_b1"], block_kind="needs_input", title=f"Ask {n}") for n in (1, 2)])]
        read = _read(cards)
        first = next(i for i in read["items"] if i["lane"] == "needs_you")
        self.assertEqual((_unit(read), _tally(read)["you"]), (first["sidebar"], 1))


class TestEveryCombination(unittest.TestCase):
    """Every combination of the facts that decide a state together, over real projection output. What each must say is told from the
    facts put in, never from what was served."""

    AI = ("none", "queued", "one runs", "run", "passed")

    def _said_as(self, state: dict[str, Any], want: tuple[str, str], paused: bool, queued: bool = False) -> None:
        """``want``, or held by a pause: what waits or stopped, and what only a queued Card would move (``queued``)."""
        held = paused and (want[0] in ("stop", "wait") or queued)
        self.assertEqual(_said(state), ("park", "Paused by you") if held else want, state)
        if held:
            self.assertTrue(str(state["reason"]).startswith(f"{want[1]}."), state)

    def _round(self, cid: str, number: Optional[int], at: int, build: str, ai: str = "none", unit: str = "u1", **card: Any) -> list[dict[str, Any]]:
        """A Build on ``number`` (``None``: it names no Change) and, once it is done, its two AI checks."""
        made = [_card(cid, "build", build, at, pr=None if number is None else _pr(number), **card)]
        states = {"none": (), "queued": ("ready", "todo"), "one runs": ("running", "ready"), "run": ("running", "running"), "passed": ("done", "done")}[ai]
        made += [_card(f"{cid}_{lane}", f"verify-{lane}", status, at + 70, pr=_pr(number or 7), parents=[cid], verdict="pass" if status == "done" else None)
                 for lane, status in zip(("code", "behavior"), states, strict=bool(states))]
        return sb._stamped(made, unit)

    def test_how_the_changes_of_a_unit_and_its_newest_build_decide_it(self):
        """Crossed: how each of one or two Changes stands x the newest Build, on the newest Change or naming none, queued, running, blocked,
        asking the owner, or done with its AI checks in every state x whether an AI check of the Build before it still runs x CI x a pause."""
        newest = [("ready", "none"), ("running", "none"), ("blocked", "none"), ("asks", "none"), *(("done", ai) for ai in self.AI)]
        changes = [(a,) for a in ("OPEN", "CLOSED", "MERGED")] + list(itertools.product(("OPEN", "CLOSED", "MERGED"), repeat=2))
        seen: collections.Counter[Any] = collections.Counter()
        for ends, linked, (build, ai), older, ci, paused in itertools.product(
                changes, (True, False), newest, ("passed", "run"), ("pass", "running"), (False, True)):
            if not linked and ai != "none" or older == "run" and linked and len(ends) == 1:
                continue  # an AI check names its Change; a retry on the same one ended the older checks
            with self.subTest(ends=ends, linked=linked, build=build, ai=ai, older=older, ci=ci, paused=paused):
                last = 6 + len(ends)
                cards = self._round("t_a", 7, T0, "done", older) if len(ends) == 2 or not linked else []
                cards += self._round("t_b", 8, T0 + 1000, "done", "passed") if len(ends) == 2 and not linked else []
                asks = {"block_kind": "needs_input"} if build == "asks" else {}
                cards += self._round("t_c", last if linked else None, T0 + 2000, "blocked" if asks else build, ai, **asks)
                receipts = [_receipt(T0 + at + 60, decision=f"d{at}", number=number) for at, number in ((0, 7), (2000 if linked else 1000, last))
                            if at != 2000 or ai != "none"]
                gates = [_snapshot(T0 + 5000, 7 + n, SHA, {**({"state": end} if end != "OPEN" else {}), **({} if ci == "pass" else RUNS)}, None)
                         for n, end in enumerate(ends)]
                read = _read(cards, now=int(T0 + 5010) * 1000, paused=paused, receipts=receipts, gate_targets=[fx._target(change_id=n) for n in (7, 8)],
                             meta={"mechanical_verifications": receipts[-1:], "change_gates": gates, "planned_units": 1}, **TestMergeTries.AUTO)
                [unit] = _by_unit(read).values()
                stands, moves = self._facts(ends, linked, build, ai, older, ci, paused)
                want = moves[0] if moves and (stands is None or stands[0] != "stop" or paused) else stands
                assert want is not None
                if build == "asks" and not (linked and ends[-1] == "MERGED"):
                    want = ("you", "Answer the worker")
                seen[want] += 1
                self._said_as(unit["state"], want, paused)
                named = [n for n in ("AI", "CI") if re.search(rf"\b{n}\b.* still running", str(unit["state"]["reason"]))]
                if older == "run" and stands != ("done", "Merged"):  # whatever it says first, it says that an AI check runs
                    self.assertTrue(want[1].startswith("AI checks") or "AI" in named, unit["state"])
                self.assertEqual(read["sidebar"]["merged_count"], int(stands == ("done", "Merged") and not moves))
                self.assertEqual(sum(_tally(read).values()), int(unit["state"]["mark"] in TALLIED))
        self.assertGreater(min(seen[w] for w in (("done", "Merged"), ("closed", "Closed, not merged"), ("move", "Starting Verify"), ("move", "AI checks"))), 0)

    @staticmethod
    def _facts(ends: tuple[str, ...], linked: bool, build: str, ai: str, older: str, ci: str, paused: bool) -> tuple[Optional[tuple[str, str]], list[tuple[str, str]]]:
        """``(what the Unit is at, what moves it)``, from the Specification's rules: the newest Build while it still has something to do, else the newest
        Change that did not end, else a merge, else the close; and everything that runs, first what is of that."""
        checks, left = ("move", "CI · 1 of 2"), [("move", "AI checks")] * (older == "run")
        if linked and ends[-1] == "MERGED":
            return ("done", "Merged"), []
        if build in ("ready", "running"):
            return (("wait", "Waits for a worker"), left) if build == "ready" else (None, [("move", "Building"), *left])
        if build in ("blocked", "asks") and (ends[-1] == "OPEN" or not linked and "MERGED" not in ends):
            return ("stop", "Build is blocked"), left
        runs = [("move", "AI checks · 0 of 2")] * (ai in ("one runs", "run"))
        if ends[-1] == "OPEN":
            if not linked:  # CI that runs is of the commit before a Build that names no Change
                return ("stop", "Verify never started"), left
            starts = [("move", "Starting Verify")] * (ai == "queued" and not paused)
            moves = [*runs, *starts, *[checks] * (ci == "running")]
            at = None if moves or ai == "one runs" else ("stop", "Verify never started") if ai == "none" else ("wait", "Starting Verify") if ai == "queued" else ("unknown", "Ready to merge")
            return at, [*moves, *left]
        if ends == ("OPEN", "CLOSED"):  # what #7 is doing, whose Build passed
            moves = [*[("move", "AI checks · 0 of 2")] * (older == "run"), *[checks] * (ci == "running")] or [("move", "AI checks")] * bool(runs)
            return None if moves else ("unknown", "Ready to merge"), moves
        if "MERGED" in ends:
            return ("done", "Merged"), [("move", "AI checks")] * bool(runs)
        return ("closed", "Closed, not merged"), [("move", "AI checks")] * bool(runs or left)

    def test_every_order_of_tries_to_land_and_reads(self):
        """Every order of up to four of: a merge the forge queued, one it never confirmed, a refused try, a clean read, one that shows
        conflicts and one that failed; those of up to three also under a pause and with the Change seen merged or closed last."""
        events = {"queued": ("queued", False), "lost": ("refused", True), "refused": ("refused", False), "clean": {}, "conflicts": CONFLICTS, "failed": None}
        merging = TestMergeTries()
        for order in (o for n in range(5) for o in itertools.product(events, repeat=n)):
            tries = [(*events[e][:1], 5 * n, events[e][1]) for n, e in enumerate(order, 1) if isinstance(events[e], tuple)]  # type: ignore[index]
            reads = [(5 * n, events[e]) for n, e in enumerate(order, 1) if not isinstance(events[e], tuple)]
            with self.subTest(order=order):
                want = self._landed(order)
                self._said_as(merging._after(*tries, reads=tuple(reads)), want, False)
                if len(order) < 4:
                    self._said_as(merging._after(*tries, reads=tuple(reads), paused=True), want, True)
                    for end, said in (("MERGED", ("done", "Merged")), ("CLOSED", ("closed", "Closed, not merged"))):
                        self._said_as(merging._after(*tries, reads=(*reads, (30, {"state": end}))), said, False)

    @staticmethod
    def _landed(order: tuple[str, ...]) -> tuple[str, str]:
        """What a good read answers is only what came before it, and nothing else but a newer accepted merge answers a sent one."""
        def answered(event: str) -> bool:
            return bool({"clean", "conflicts"} & set(order[len(order) - order[::-1].index(event):]))

        reads, tries = [e for e in order if e in ("clean", "conflicts", "failed")], [e for e in order if e in ("queued", "lost", "refused")]
        newest = next((e for e in reversed(tries) if e != "refused"), None)
        if newest == "lost" and not answered("lost"):
            return "stop", "Can’t tell if it merged"
        if "queued" in tries and (not answered("queued") or reads[-1] == "clean"):
            return "move", "Merging"
        if reads and reads[-1] != "clean":
            return "stop", {"failed": "Lost sight of CI", "conflicts": "Conflicts with its base"}[reads[-1]]
        return ("stop", "The merge was refused") if tries else ("unknown", "Ready to merge")

    def test_a_pause_holds_only_what_nothing_running_moves(self):
        """Crossed: the AI checks x local checks x CI x, once the AI checks passed, a required reviewer; each also with a closed retry on
        another Change, beside which the open one says the same."""
        live = {**_receipt(T0 + 60, decision="", live=True), "hooks": [{"name": "a", "kind": "test", "optional": False, "status": "running"}]}
        local = {"passed": [], "run": [live], "hand off": [{**live, "handoff": True}]}
        ci: dict[str, Any] = {"unread": {}, "being read": {}, "pass": _ci("pass"), "runs": _ci("pass", "running"), "fails": _ci("fail"), "lost": _ci(ok=False)}
        reviews = {None: None, "ready": "queued", "running": "running", "blocked": "blocked"}
        seen: collections.Counter[tuple[str, str]] = collections.Counter()
        for ai, checks, seen_ci, review in itertools.product(self.AI, local, ci, reviews):
            if review and ai != "passed" or checks == "hand off" and ai != "none":
                continue  # a reviewer is asked after the AI checks; a Verify hands off before it has Cards
            cards, kw = self._round("t_b", 7, T0, "done", ai), {}
            if review:
                reviewer = {**_reviewer("sec", "required", "pending"), "card_id": "t_s"}
                cards += sb._stamped([_card("t_s", "verify-specialist", review, T0 + 90, parents=["t_b"])])
                kw["specialist_reviews"] = {KEY: _decided("blocked", [reviewer])}
            receipts = [_receipt(T0 + 60, decision="d1")] if ai != "none" else []
            gates = ci[seen_ci].get("meta", {}).get("change_gates", [])
            with self.subTest(ai=ai, checks=checks, ci=seen_ci, review=review):
                closed = _snapshot(T0 + 2000, 8, SHA, {"state": "CLOSED"}, None)
                plain, paused, retried = (_unit(_read(board, paused=held, receipts=[*receipts, *local[checks]], reading=(("acme-api", 7, None),) * (seen_ci == "being read"), meta={
                    "mechanical_verifications": [r for r in (local[checks] or receipts) if not r.get("handoff")], "change_gates": [*gates, closed]}, gate_targets=[fx._target(), fx._target(change_id=8)],
                    **TestMergeTries.AUTO, **kw)) for board, held in ((cards, False), (cards, True), ([*cards, *self._round("t_z", 8, T0 + 1000, "done")], False)))
                self.assertEqual({**retried, "reason": str(retried["reason"]).replace(f" {sidebar_state.RETRY_CLOSED}", "").replace(sidebar_state.RETRY_CLOSED, "None")},
                                 {**plain, "reason": str(plain["reason"])})  # a later retry that was closed changes nothing
                runs = ai in ("one runs", "run") or review == "running" or checks != "passed" or seen_ci in ("runs", "being read")
                queued = ai == "queued" or review == "ready"
                if runs or queued:
                    self.assertIn(plain["mark"], ("move", "stop"), plain)
                if runs:  # and a pause leaves it, naming what it holds
                    self.assertEqual(paused, plain if plain["mark"] == "move" and not queued else {**paused, "mark": "move"})
                    self.assertTrue(plain["mark"] != "stop" or f"{plain['phrase']}." in str(paused["reason"]), paused)
                else:
                    self.assertTrue(plain["mark"] != "move" or queued, plain)
                    self._said_as(paused, _said(plain), True, queued)
                seen[plain["mark"], paused["mark"]] += 1
        self.assertEqual({k for k, n in seen.items() if n}, {("move", "move"), ("move", "park"), ("stop", "move"), ("stop", "park"), ("unknown", "unknown")})

    def test_units_share_a_blocker_only_when_it_is_the_same_change(self):
        parents = [("#5", "https://github.com/acme/api/pull/5"), ("#6", "https://github.com/acme/api/pull/6"), ("#5", "https://github.com/acme/web/pull/5"),
                   ("#5", "https://github.example/acme/api/pull/5"), ("!5", "https://gitlab.com/acme/api/-/merge_requests/5")]
        cards = [*self._round("t_a", 8, T0, "done"), *self._round("t_b", 9, T0 + 9, "done", unit="u2")]
        for (one, other), paused in itertools.product(itertools.product(parents, repeat=2), (False, True)):
            with self.subTest(one=one, other=other, paused=paused):
                waits = {"ws-a": {f"pr:acme/api#{n}": dict(zip(("ref", "url"), parent, strict=True)) for n, parent in ((8, one), (9, other))}}
                read = _read(cards, waits=waits, paused=paused)
                rows = [r["state"]["reason" if not paused else "phrase"] for r in read["sidebar"]["rows"] if r["state"]["affected_units"]]
                self.assertEqual(rows, [["Holds 2 Units.", "Paused by you"][paused]] if one == other else [])
                self.assertEqual(_tally(read)["wait"], 0 if paused else 1 if one == other else 2)
                for unit, (ref, _) in zip(sorted(read["units"], key=lambda u: str(u["key"])), (one, other), strict=True):
                    self._said_as(unit["sidebar"]["state"], ("wait", f"Waits for {ref} to merge"), paused)


class _Work:
    """The facts of one Unit, put in one at a time: its Builds on one Change after another, what checked each, and what was last read. ``NOW``
    is ten seconds after a current read; an ``old`` one was made right after its Build."""

    NOW = int(T0 + 9010)
    AI = {"none": (), "queued": ("ready", "todo"), "running": ("done", "running"), "passed": ("done", "done"), "rejected": ("reject", "done"), "rejected, running": ("reject", "running")}

    def __init__(self, unit: str = "u1") -> None:
        self.unit, self.at, self.cards, self.gates, self.receipts, self.reviews = unit, T0, list[dict[str, Any]](), list[dict[str, Any]](), list[dict[str, Any]](), dict[str, Any]()
        self.given: dict[str, Any] = {}
        self.numbers: list[int] = []

    def build(self, status: str = "ready", number: Optional[int] = None, unit: Optional[str] = None, **card: Any) -> str:
        """A Build Card, after everything before it."""
        self.at += 1000
        cid = f"t_{unit or self.unit}b{len(self.cards)}"
        self.cards += sb._stamped([_card(cid, "build", status, self.at, pr=None if number is None else _pr(number, SHA if status == "done" else None), **card)], unit or self.unit)
        return cid

    def change(self, number: int, found: Optional[dict[str, Any]], *, ai: str = "passed", local: str = "pass", old: bool = False, reviewers: tuple[tuple[str, str, str], ...] = (),
               failed_read: bool = False) -> _Work:
        """A finished Build on ``number``, its checks, its reviewers as ``(role, state, Card status)`` and what the forge says of it (``None``: never read)."""
        build = self.build("done", number)
        self.numbers.append(number)
        for lane, status in zip(("code", "behavior"), self.AI[ai], strict=bool(self.AI[ai])):
            self.cards += sb._stamped([_card(f"{build}_{lane}", f"verify-{lane}", "done" if status == "reject" else status, self.at + 70, pr=_pr(number), parents=[build],
                                             verdict={"reject": "reject", "done": "pass"}.get(status))], self.unit)
        if local != "none" and (ai != "none" or local != "pass"):
            self.receipts.append(_receipt(self.at + 60, "pass" if local in ("pass", "ended") else local, decision=f"d{number}", number=number, live=local == "running"))
        for n, (_, _, status) in enumerate(reviewers):
            self.cards += sb._stamped([_card(f"{build}_r{n}", "verify-specialist", status, self.at + 90, parents=[build])], self.unit)
        if reviewers:
            self.reviews[f"pr:acme/api#{number}"] = _decided("blocked" if any(r == "required" and s != "pass" for r, s, _ in reviewers) else "pass", [
                {**_reviewer(f"r{n}", role, state), "card_id": f"{build}_r{n}"} for n, (role, state, _) in enumerate(reviewers)])
        if found is not None:
            good = _snapshot(self.at + 200 if old or failed_read else T0 + 9000, number, SHA, found, None)
            self.gates.append(_snapshot(T0 + 9000, number, SHA, None, good) if failed_read else good)
        return self

    def tried(self, number: int, result: str, at: float, unconfirmed: bool = False) -> _Work:
        self.given.setdefault("land_tries", []).append(LandTry("acme/api", number, SHA, result, sb._iso(at), unconfirmed))
        return self

    def given_that(self, **facts: Any) -> _Work:
        self.given.update(facts)
        return self

    def read(self, reverse: bool = False, **more: Any) -> dict[str, Any]:
        cards = self.cards[::-1] if reverse else self.cards
        given = {**TestMergeTries.AUTO, **self.given, **more}
        meta = {"mechanical_verifications": self.receipts[-1:], "change_gates": self.gates[::-1] if reverse else self.gates, **given.pop("meta", {})}
        return _read(cards, now=self.NOW * 1000, receipts=self.receipts, specialist_reviews=self.reviews, gate_targets=[fx._target(change_id=n) for n in dict.fromkeys(self.numbers)], meta=meta, **given)


class TestExpectedAnswers(unittest.TestCase):
    """The tables of the Specification ("State facts", "Expected answers fixed before Build") as data. An answer is ``(mark, phrase, what else
    its reason names as running, merged_count)``; a mark that is tallied is tallied once, any other not at all."""

    RUNS, FAILED, CONFLICT, MERGED, CLOSED, UNREAD = ("move", "CI · 1 of 2"), ("stop", "CI failed"), ("stop", "Conflicts with its base"), ("done", "Merged"), \
        ("closed", "Closed, not merged"), ("unknown", "CI not read yet")
    # Oldest first: O open, C closed, M merged, R never read; open in place 1 its CI runs, in 2 it failed, in 3 it conflicts.
    ENDINGS = {"O OC OMC OCC": (RUNS, 0), "OO CO MO OOC COC MOC": (FAILED, 0), "OOO OCO OMO COO CCO CMO MOO MCO MMO": (CONFLICT, 0),
               "M OM CM MM MC OOM OCM OMM COM CCM CMM MOM MCM MMM MCC MMC CMC": (MERGED, 1), "C CC CCC": (CLOSED, 0), "R RC CR MR OR ORC": (UNREAD, 0), "RM": (MERGED, 1)}

    def _is(self, read: dict[str, Any], want: tuple[str, str], beside: Optional[str] = None, merged: int = 0, *, reason: tuple[str, ...] = (), never: tuple[str, ...] = (),
            row: bool = False) -> None:
        [said] = _by_unit(read).values()
        state, header = said["state"], read["sidebar"]["state"]
        self.assertEqual(_said(state), want, state)
        self.assertEqual({m: n for m, n in _tally(read).items() if n}, {want[0]: 1} if want[0] in TALLIED else {})
        self.assertEqual(read["sidebar"]["merged_count"], merged)
        settled = want[0] in ("done", "closed")
        if not settled:
            self.assertEqual(_said(header), want)
        self.assertEqual((said["group"], said["filters"]), (want[0] if settled else "current", [want[0]] if want[0] in TALLIED and not row else []))
        for text in map(str, (state["reason"], *([] if settled else [header["reason"]]))):
            self.assertEqual(text.count("still running"), int(beside is not None), text)
            for part in (*reason, *([f"{beside} still running."] if beside else [])):
                self.assertEqual(text.count(part), 1, (part, text))
            for part in (*never, "Nothing is running", "No retry has started"):
                self.assertNotIn(part, text)

    def test_endings(self):
        told = {ends for row in self.ENDINGS for ends in row.split()}
        self.assertEqual({e for e in told if "R" not in e}, {"".join(e) for n in (1, 2, 3) for e in itertools.product("OCM", repeat=n)})
        found = {"C": {"state": "CLOSED"}, "M": {"state": "MERGED"}, "R": None}
        for (ends, (want, merged)), reverse in itertools.product(((e, answer) for row, answer in self.ENDINGS.items() for e in row.split()), (False, True)):
            with self.subTest(ends=ends, reverse=reverse):
                work, decides = _Work(), {self.RUNS: 0, self.FAILED: 1, self.CONFLICT: 2}.get(want)
                for n, end in enumerate(ends):
                    work.change(7 + n, (RUNS, FAILS, CONFLICTS)[n] if end == "O" else found[end], old=n != decides)
                read = work.read(reverse)
                self._is(read, want, merged=merged)
                self.assertEqual({u["key"]: u["sidebar"]["pr_status"] for u in read["units"]}, {
                    f"pr:acme/api#{7 + n}": {"O": "open", "C": "closed", "M": "merged", "R": "unknown"}[end] for n, end in enumerate(ends)})  # each keeps its own
        for ends in ("RO", "ROC"):
            work = _Work()
            for n, end in enumerate(ends):
                work.change(7 + n, RUNS if end == "O" else found[end])
            self._is(work.read(), self.RUNS)
        self._is(_Work().change(7, {"state": "CLOSED"}, ai="none", local="none").read(), self.CLOSED)
        self._is(_Work().change(7, {"state": "CLOSED"}, ai="none", local="ended").read(), self.CLOSED)

    def test_which_failure_and_which_mover(self):
        """A is #7, B is #8."""
        closed, ready, retry = {"state": "CLOSED"}, ("unknown", "Ready to merge"), ("Its retry was closed.",)
        rejected, both, ai = ("stop", "AI checks rejected it"), ("stop", "AI and CI checks failed"), ("move", "AI checks")  # an open one's rejection is otherwise asked
        for name, work, want, beside, reason in (
                ("A failed, B runs CI", _Work().change(7, FAILS).change(8, RUNS), self.RUNS, None, ()),
                ("A failed, B ready", _Work().change(7, FAILS).change(8, {}), ready, None, ()),
                ("A has an old running read, B failed", _Work().change(7, RUNS, old=True).change(8, FAILS), self.FAILED, None, ("ci.",)),
                ("A has an old running read, B conflicts", _Work().change(7, RUNS, old=True).change(8, CONFLICTS), self.CONFLICT, None, ()),
                ("A's CI is seen to run, B conflicts", _Work().change(7, RUNS).change(8, CONFLICTS), self.CONFLICT, "CI of #7 is", ()),
                ("A failed CI, B closed", _Work().change(7, FAILS).change(8, closed), self.FAILED, None, retry),
                ("A rejected, B closed", _Work().change(7, {}, ai="rejected").change(8, closed), rejected, None, retry),
                ("A conflicts, B closed", _Work().change(7, CONFLICTS).change(8, closed), self.CONFLICT, None, retry),
                ("A runs CI, B closed", _Work().change(7, RUNS).change(8, closed), self.RUNS, None, ()),
                ("A merges, B closed", _Work().change(7, {}).change(8, closed).tried(7, "queued", T0 + 9001), ("move", "Merging"), None, ()),
                ("A sent, B closed", _Work().change(7, {}).change(8, closed).tried(7, "refused", T0 + 9001, True), ("stop", "Can’t tell if it merged"), None, (sidebar_state.UNCONFIRMED,)),
                ("F1 AI", _Work().change(7, CONFLICTS).change(8, closed, ai="running"), self.CONFLICT, "AI is", retry),
                ("F1 specialist", _Work().change(7, CONFLICTS).change(8, closed, reviewers=(("required", "pending", "running"),)), self.CONFLICT, "Reviewers are", retry),
                ("F1 both", _Work().change(7, CONFLICTS).change(8, closed, ai="running", reviewers=(("required", "pending", "running"),)), self.CONFLICT, "AI and reviewers are", retry),
                ("F1 the other way round", _Work().change(7, CONFLICTS, ai="running").change(8, closed), self.CONFLICT, "AI is", retry),
                ("both closed, B's AI runs", _Work().change(7, closed).change(8, closed, ai="running"), ai, None, ()),
                ("both closed, A's AI runs", _Work().change(7, closed, ai="running").change(8, closed), ai, None, ()),
                ("AI rejected and CI failed, B closed", _Work().change(7, FAILS, ai="rejected").change(8, closed), both, None, ("ci.", *retry)),
                ("AI rejected and it conflicts, B closed", _Work().change(7, CONFLICTS, ai="rejected").change(8, closed), rejected, None, ("Conflicts with its base.", *retry)),
                ("local checks failed, CI runs", _Work().change(7, RUNS, ai="none", local="fail"), ("stop", "Mechanical checks failed"), "CI is", ()),
                ("it conflicts, its own CI runs", _Work().change(7, {**CONFLICTS, **RUNS}), self.CONFLICT, "CI is", ()),
                ("Advice alone rejects", _Work().change(7, {}, reviewers=(("advisory", "reject", "done"),)), ready, None, ()),
                ("checks again, AI still rejected, B closed", _Work().change(7, {}, ai="rejected", local="running").change(8, closed), rejected, "Mechanical checks are", retry),
                ("checks again, AI passed", _Work().change(7, {}, local="running"), ("move", "Mechanical checks · 2 of 2"), None, ()),
                ("one reviewer again, another rejected", _Work().change(7, {}, reviewers=(("required", "pending", "running"), ("required", "crashed", "done"))), ("stop", "r1 crashed"), "Reviewers are", ())):
            for reverse in (False, True):
                with self.subTest(name, reverse=reverse):
                    self._is(work.read(reverse), want, beside, reason=reason, never=() if retry[0] in reason else retry)

    def test_a_need_explains_the_failure_beside_it_and_is_counted_once(self):
        rejection = _Work().change(7, FAILS, ai="rejected").read()
        asks = ("you", "Accept or dismiss the rejection")
        work = _Work().change(7, FAILS, ai="running")
        work.cards[1] = {**work.cards[1], "status": "blocked", "block_kind": "needs_input", "verdict": None, "completed_at": None}
        for name, read, want, beside in (("rejection", rejection, asks, None), ("question", work.read(), ("you", "Answer the worker"), "AI is")):
            with self.subTest(name):
                self._is(read, want, beside, reason=("CI failed.",), never=("AI checks rejected it",))
        work = _Work().change(7, RUNS, reviewers=(("required", "pending", "blocked"),))
        work.cards[-1]["block_kind"] = "needs_input"  # a reviewer's question is a row, which counts it
        read = work.read()
        self.assertEqual([(_said(r["state"]), r["filters"]) for r in read["sidebar"]["rows"]], [(("you", "Answer the worker"), ["you"])])
        self._is(read, ("you", "Answer the worker"), "CI is", never=("is blocked",), row=True)

    def test_current_work(self):
        """Over an old failure, with the new Build on the same Change, on another one and on none."""
        def after(status: str, number: Optional[int], ai: str = "rejected", closed: bool = False, **card: Any) -> _Work:
            work = _Work().change(7, {"state": "CLOSED"} if closed else FAILS, ai=ai)
            work.build(status, number, **card)
            return work

        building, waits = ("move", "Building"), ("wait", "Waits for a worker")
        for number in (7, 8, None):
            for name, work, want, beside in (
                    ("ready", after("ready", number), waits, None), ("running", after("running", number), building, None), ("blocked", after("blocked", number), ("stop", "Build is blocked"), None),
                    ("asks", after("blocked", number, block_kind="needs_input"), ("you", "Answer the worker"), None),
                    ("no reason", after("todo", number), ("stop", "Queued, no reason recorded"), None), ("scheduled", after("scheduled", number), ("stop", "Queued, no reason recorded"), None),
                    ("ready after the close", after("ready", number, closed=True), waits, None), ("running after the close", after("running", number, closed=True), building, None),
                    *([("running, an old AI check too", after("running", number, ai="running"), building, "AI is"), ("ready, an old AI check runs", after("ready", number, ai="running"), ("move", "AI checks"), None)]
                      if number != 7 else [])):
                with self.subTest(name, number=number):
                    self._is(work.read(), want, beside, never=("CI failed", "rejected"), reason=("Waits for a worker.",) if want[1] == "AI checks" else ())
        parent = _Work().change(7, FAILS)
        parent.cards += sb._stamped([_card("t_p", "build", "running", T0, pr=_pr(5))], "u0")
        parent.build("todo", None, parents=["t_p"])
        self.assertEqual({_said(u["state"]) for u in _by_unit(parent.read()).values()}, {("move", "Building"), ("wait", "Waits for “t_p”")})

    def test_the_older_open_change_has_its_own_build(self):
        """Its Build that waits, runs or stopped decides once its retry was closed, as it would alone."""
        for status, want in (("ready", ("wait", "Waits for a worker")), ("todo", ("stop", "Queued, no reason recorded")), ("running", ("move", "Building")), ("blocked", ("stop", "Build is blocked"))):
            with self.subTest(status=status):
                work = _Work()
                work.build(status, 7)
                self._is(work.change(8, {"state": "CLOSED"}).read(), want)

    def test_a_reviewer_of_an_earlier_round_still_runs(self):
        """Its newest review no longer lists it, and its Card does run."""
        for status, beside in (("running", "Reviewers are"), ("done", None)):
            with self.subTest(status=status):
                work = _Work().change(7, {}, old=True, reviewers=(("required", "pending", status),)).change(7, FAILS, reviewers=(("required", "pass", "done"),))
                self._is(work.read(), self.FAILED, beside)

    def test_an_archived_or_missing_build_is_no_job(self):
        lost, never, held = ("unknown", "Can’t tell what it is doing"), ("stop", "Verify never started"), ("stop", "Verify has not resumed")
        for name, found, ai, local, old, want in (
                ("CI runs", RUNS, "none", "none", False, self.RUNS), ("CI passed", {}, "none", "none", False, never), ("local checks passed", {}, "none", "ended", False, held),
                ("Verify had Cards", {}, "passed", "pass", False, lost), ("it was rejected", {}, "rejected", "pass", False, lost), ("local checks failed", {}, "none", "fail", False, lost),
                ("CI failed since", FAILS, "none", "none", False, self.FAILED), ("CI not read since", RUNS, "none", "none", True, self.UNREAD)):
            for number in (7, None):
                with self.subTest(name, number=number):
                    work = _Work().change(7, found, ai=ai, local=local, old=old)
                    work.build("archived", number)
                    read = work.read()
                    self._is(read, want, never=("Queued", "rejected", "Mechanical"))
                    self.assertEqual([[s["status"] for s in u["sidebar"]["stages"]] for u in read["units"]], [["pending"] * 4])  # as before: cleared
        for found, want in (({}, lost), (RUNS, self.RUNS)):  # its Build is not on the board, another Unit's Card waits
            work = _Work().change(7, found, ai="queued", local="none")
            work.cards = sb._stamped([
                _card("t_v", "verify-code", "scrapped", T0 + 1100, pr=_pr())])
            with self.subTest("missing Build", want=want):
                self._is(work.read(), want)

    def test_real_framing(self):
        for status, want in (("ready", ("wait", "Define waits for a worker")), ("running", ("move", "Defining")), ("blocked", ("stop", "Define is blocked")), ("asks", ("you", "Answer the worker"))):
            with self.subTest(status=status):
                read = _read([_card("t_d", "define", "blocked" if status == "asks" else status, T0, block_kind="needs_input" if status == "asks" else None)])
                self.assertEqual([_said(r["state"]) for r in read["sidebar"]["rows"]], [want])
                self.assertEqual(({m: n for m, n in _tally(read).items() if n}, _said(read["sidebar"]["state"])), ({want[0]: 1}, want))

    def test_pause(self):
        """A pause holds what is only queued. What really runs, or needs the owner, it does not."""
        held = ("park", "Paused by you")
        queued = _Work()
        queued.build("ready", 7)
        building = _Work()
        building.build("running", 7)
        question = _Work().change(7, FAILS, ai="running")
        question.cards[1] = {**question.cards[1], "status": "blocked", "block_kind": "needs_input", "verdict": None, "completed_at": None}
        for name, work, before, after, beside in (
                ("Build", queued, ("wait", "Waits for a worker"), held, None), ("Verify", _Work().change(7, {}, ai="queued"), ("move", "Starting Verify"), held, None),
                ("reviewer", _Work().change(7, {}, reviewers=(("required", "pending", "ready"),)), ("move", "Reviewers · 0 of 1"), held, None),
                ("Build runs", building, ("move", "Building"), ("move", "Building"), None), ("AI runs", _Work().change(7, {}, ai="running"), *[("move", "AI checks · 1 of 2")] * 2, None),
                ("reviewer runs", _Work().change(7, {}, reviewers=(("required", "pending", "running"),)), *[("move", "Reviewers · 0 of 1")] * 2, None),
                ("local checks run", _Work().change(7, {}, ai="none", local="running"), *[("move", "Mechanical checks · 2 of 2")] * 2, None),
                ("Verify not started", _Work().change(7, {}, ai="none", local="none"), ("stop", "Verify never started"), held, None),
                ("CI runs", _Work().change(7, RUNS), self.RUNS, self.RUNS, None), ("queued Verify, CI runs", _Work().change(7, RUNS, ai="queued"), ("move", "Starting Verify"), self.RUNS, None),
                ("question, AI runs", question, *[("you", "Answer the worker")] * 2, "AI is")):
            with self.subTest(name):
                self.assertEqual(_said(_unit(work.read())), before)
                read = work.read(paused=True)
                self._is(read, after, beside)
                self.assertEqual(_said(read["sidebar"]["rows"][0]["state"]), held)
                if after == held:
                    self.assertTrue(str(_unit(read)["reason"]).startswith(f"{before[1]}."), _unit(read))
        for name, work, what in (("CI failed", _Work().change(7, FAILS, ai="running"), "CI failed."), ("a new Build waits", _Work().change(7, {}, ai="running"), "Waits for a worker.")):
            if name.startswith("a new"):
                work.build("ready", 8)
            state = _unit(work.read(paused=True))  # what runs beside what the pause holds still moves
            self.assertEqual((state["mark"], state["phrase"].partition(" · ")[0], state["reason"]), ("move", "AI checks", what))
        handing = _Work().change(7, {}, ai="none", local="none")
        handing.receipts.append({**_receipt(T0 + 1060, decision="", live=True), "handoff": True})
        self._is(handing.read(paused=True, meta={"mechanical_verifications": []}), ("move", "Starting Verify"))
        handing.build("ready", 8)  # and beside a Build that is still to come
        self.assertEqual([_said(_unit(handing.read(meta={"mechanical_verifications": []}))), _unit(handing.read(meta={"mechanical_verifications": []}))["reason"]], [("move", "Starting Verify"), "Waits for a worker."])
        unsure = building.read(paused=None)
        self.assertEqual(([_said(r["state"]) for r in unsure["sidebar"]["rows"]], _said(_unit(unsure))), ([("unknown", "Can’t tell if this is paused")], ("move", "Building")))

    def test_freshness_and_landing(self):
        cut, empty = {**RUNS, "contexts_truncated": True}, {"check_details": [], "head_rollup_state": "PENDING", "ready_to_merge": False}
        hidden = {"check_details": [{"name": "ci", "status": "pass"}], "contexts_truncated": True}
        merging, unsure, sent = ("move", "Merging"), ("stop", "Can’t tell if it merged"), T0 + 8000
        for name, work, want in (
                ("not read, nobody reads", _Work().change(7, None, ai="none", local="none"), self.UNREAD),
                ("not read, somebody reads", _Work().change(7, None, ai="none", local="none").given_that(reading=(("acme-api", 7, None),)), ("move", "Checking CI")),
                ("not read, another is read", _Work().change(7, None, ai="none", local="none").given_that(reading=(("acme-api", 8, None),)), self.UNREAD),
                ("cut short, one runs", _Work().change(7, cut), ("move", "CI running")), ("cut short, none runs or failed", _Work().change(7, hidden), ("unknown", "Can’t tell if CI ended")),
                ("failed refresh", _Work().change(7, {}, failed_read=True), ("stop", "Lost sight of CI")), ("wrong head", _Work().change(7, {"head_sha": OTHER_SHA}), ("stop", "Lost sight of CI")),
                ("never claimed", _Work().change(7, {}, ai="none", local="none"), ("stop", "Verify never started")), ("no continuation", _Work().change(7, {}, ai="none", local="ended"), ("stop", "Verify has not resumed")),
                ("nothing listed", _Work().change(7, empty), ("unknown", "No CI result yet")),
                ("sent, failed reads", _Work().change(7, {}, failed_read=True).tried(7, "refused", sent, True), unsure), ("sent, merged", _Work().change(7, {"state": "MERGED"}).tried(7, "refused", sent, True), self.MERGED),
                ("sent, then conflicts", _Work().change(7, CONFLICTS).tried(7, "refused", sent, True), self.CONFLICT),
                ("accepted, failed read, refusal", _Work().change(7, {}, failed_read=True).tried(7, "queued", sent).tried(7, "refused", sent + 9), merging),
                ("accepted, clean read", _Work().change(7, {}).tried(7, "queued", sent), merging), ("accepted, conflicts", _Work().change(7, CONFLICTS).tried(7, "queued", sent), self.CONFLICT),
                ("accepted, changes requested", _Work().change(7, CHANGES).tried(7, "queued", sent), ("stop", "Changes requested on the pull request")),
                ("accepted, behind", _Work().change(7, BEHIND).tried(7, "queued", sent), ("stop", "Behind its base")), ("accepted, CI failed", _Work().change(7, FAILS).tried(7, "queued", sent), self.FAILED),
                ("refused", _Work().change(7, {}).tried(7, "refused", sent), ("stop", "The merge was refused"))):
            with self.subTest(name):
                self._is(work.read(), want, merged=int(want == self.MERGED), never=("No pull request",))

    def test_pending_colour_alone_proves_no_reviewer(self):
        work = _Work().change(7, {}, reviewers=(("required", "pending", "running"),))
        self._is(work.read(), ("move", "Reviewers · 0 of 1"))
        work.cards.pop()
        self._is(work.read(), ("unknown", "Can’t tell what it waits for"), never=("never reviewed",))


class TestSidebarApplicability(unittest.TestCase):
    """What the reviewers of #876 found at 854ee6986, each through both mounted reads, cold and warm. The answers are the Specification's
    ("State facts", its tables), never what the projection or the other route says."""

    STEPS = {"assessment": {"ready": ("wait", "Waits for an assessment"), "running": ("move", "Assessing 2 failed rounds"), "blocked": ("stop", "The Retry assessment is blocked")},
             "amendment": {"ready": ("wait", "Waits for its amendment"), "running": ("move", "Amending the Specification"), "blocked": ("stop", "The amendment is blocked"),
                           "asks": ("you", "Answer the worker")}}

    def _both(self, client: Any, name: str, now: Optional[int] = None) -> list[tuple[str, dict[str, Any]]]:
        """``(route, Workstream with its ``tally``)`` of the only Workstream, on the list and the detail, cold and then warm."""
        out = []
        memo.clear()
        for heat in ("cold", "warm"):
            with contextlib.nullcontext() if now is None else mock.patch("factonio.projections.ci_freshness.now_ms", return_value=now):
                listed = client.get(f"{fx.API}/v2/workstreams").json()
                detail = client.get(f"{fx.API}/v2/workstreams/{name}").json()
            tallies = listed["sidebar_totals"]["tallies"]
            for route, body in (("list", next(w for w in listed["workstreams"] if w["workstream"] == name)), ("detail", detail)):
                out.append((f"{route}, {heat}", {**body, "tally": {m: n for m, n in tallies["active"].items() if n}, "tally_all": {m: n for m, n in tallies["all"].items() if n}}))
        return out

    def _says(self, reads: list[tuple[str, dict[str, Any]]], want: tuple[str, str], *, entries: int, reason: tuple[str, ...] = (), never: tuple[str, ...] = (),
              rows: tuple[tuple[str, str], ...] = (), tally: Optional[dict[str, int]] = None, since: Any = ..., header: Optional[tuple[str, str]] = None) -> dict[str, Any]:
        """Every entry and the header say ``want``, whose reason has each of ``reason`` once and none of ``never``; counted once."""
        for route, read in reads:
            with self.subTest(route):
                states = [u["sidebar"]["state"] for u in read["units"]]
                self.assertEqual([_said(s) for s in states], [want] * entries)
                self.assertEqual(_said(read["sidebar"]["state"]), header or want)
                counted = {want[0]: 1} if want[0] in TALLIED else {}
                self.assertEqual((read["tally"], read["tally_all"]), (counted if tally is None else tally,) * 2)
                self.assertEqual([_said(r["state"]) for r in read["sidebar"]["rows"] if r["id"] != "pause"], list(rows))
                for state in (*states, *([read["sidebar"]["state"]] if header is None else [])):
                    said = str(state["reason"])
                    self.assertEqual([said.count(r) for r in reason], [1] * len(reason), said)
                    self.assertEqual([n for n in (*never, "Nothing is running", "No retry has started") if n in said], [], said)
                    self.assertTrue(since is ... or state["since_ms"] == since, state)
                self.assertEqual({(u["sidebar"]["group"], tuple(u["sidebar"]["filters"])) for u in read["units"] if not rows}, set() if rows else {
                    ("closed" if want[0] == "closed" else "current", (want[0],) if want[0] in TALLIED else ())})
                self.assertEqual(read["sidebar"]["merged_count"], 0)
        state: dict[str, Any] = reads[0][1]["units"][0]["sidebar"]["state"]
        return state

    @contextlib.contextmanager
    def _board(self) -> Any:
        """A real board with Workstream ``ws-ci``: ``(client, make a Card, set its status, store a read of a Change)``."""
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.trail.gate_snapshots import capture_gate_snapshot

        start = int(cf.T0.timestamp())
        with cf.seeded(changes=()) as home:
            def make(phase: str, at: int, *parents: str, number: Optional[int] = None, status: str = "done", unit: str = "u1") -> str:
                with connect_closing(db_path=home / "kanban.db") as conn, mock.patch("time.time", return_value=start + at):
                    body = f"- Unit: `{unit}`\n- Repository: `acme/sample`\n" + (f"- Pull Request: `acme/sample#{number}`\n" if number and phase != "build" else "")
                    card = str(kb.create_task(conn, title=f"[{phase}] {unit}", assignee="factonio", tenant="ws-ci", skills=[f"factonio:{phase}"], initial_status="running", parents=parents, body=body))
                    if status == "done":
                        meta = {"repo": "acme/sample", "pr_number": number, "head_sha": cf.HEAD, **({"verdict": "pass"} if phase.startswith("verify") else {})}
                        assert kb.complete_task(conn, card, summary="Done", fire_lifecycle_hook=False, metadata=meta)
                    elif status == "archived":
                        assert kb.archive_task(conn, card)
                if status not in ("done", "archived"):
                    put(card, status, at)
                return card

            def put(card: str, status: str, at: int = 0) -> None:
                with connect_closing(db_path=home / "kanban.db") as conn, conn:
                    conn.execute("UPDATE tasks SET status = ?, started_at = ? WHERE id = ?", (status, start + at, card))
                    conn.execute("DELETE FROM task_runs WHERE task_id = ?", (card,))
                    if status in ("running", "done"):
                        conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at) VALUES (?, 'factonio', ?, ?, ?)",
                                     (card, status, start + at, None if status == "running" else start + at + 5))
                memo.clear()

            def read(number: int, found: dict[str, Any], at: int = 0) -> None:
                gate = {"ok": True, "repo": "acme/sample", "state": "OPEN", "head_sha": cf.HEAD, "head_rollup_state": "SUCCESS", "check_details": cf.PASSING, "mergeable": "MERGEABLE",
                        "merge_state_status": "CLEAN", "review_decision": "APPROVED", "unresolved_threads": [], **found}
                url = f"https://github.com/acme/sample/pull/{number}"
                assert capture_gate_snapshot(gate, repo_slug="acme-sample", forge="github", change_id=number, url=url, now=cf.T0 + timedelta(seconds=at))

            yield cf._Reads().client, make, put, read

    def test_f1_a_conflict_beside_a_closed_retry_names_what_still_runs_of_it(self):
        """`t_ae6f2e18#1`: #7 conflicts, its retry #8 was closed while its checks run."""
        conflict, now = ("stop", "Conflicts with its base"), cf.ms(cf.T0) + 1000
        for live, names in ((("ai",), "AI is still running."), (("reviewer",), "Reviewers are still running."), (("ai", "reviewer"), "AI and reviewers are still running.")):
            with self.subTest(live=live), self._board() as (client, make, put, read):
                for number, at in ((7, -900), (8, -600)):
                    build = make("build", at, number=number)
                    checks = [make(f"verify-{lane}", at + 60 + n, build, number=number) for n, lane in enumerate(("code", "behavior"))]
                reviewer = make("verify-specialist", -400, build, number=8)
                running = [card for kind, card in (("ai", checks[1]), ("reviewer", reviewer)) if kind in live]
                review = _decided("blocked", [{**_reviewer("sec", "required", "pending"), "card_id": reviewer}])
                whole = ws.specialists.with_reviews

                def reviewed(*args: Any, whole: Any = whole, review: Any = review, **kw: Any) -> Any:
                    return {name: (dataclasses.replace(facts, specialist_reviews={"pr:acme/sample#8": review}), what) for name, (facts, what) in whole(*args, **kw).items()}

                read(7, CONFLICTS), read(8, {"state": "CLOSED"})
                with mock.patch.object(ws.specialists, "with_reviews", reviewed):
                    quiet = self._says(self._both(client, "ws-ci", now), conflict, entries=2, reason=("Its retry was closed.",), never=("still running",))
                    for card in running:
                        put(card, "running", -100)
                    reads = self._both(client, "ws-ci", now)
                    self.assertEqual({r["running_count"] for _, r in reads}, {len(live)})
                    self._says(reads, conflict, entries=2, reason=("Its retry was closed.", names), since=quiet["since_ms"])
                    read(8, {"state": "OPEN"}, 1)  # reopened: #8 decides again, and #7's conflict is not its
                    self.assertNotIn(conflict, {_said(u["sidebar"]["state"]) for _, r in self._both(client, "ws-ci", now + 1000) for u in r["units"]})
                    read(8, {"state": "CLOSED"}, 2)
                    for n, card in enumerate(running, 1):  # each that finishes is no longer named, the last one leaves the conflict as it was
                        put(card, "done", -100)
                        left = {1: "Reviewers are still running."} if len(live) == 2 else {}
                        self._says(self._both(client, "ws-ci", now + 2000), conflict, entries=2, reason=("Its retry was closed.", *([left[n]] if n in left else [])),
                                   never=() if n in left else ("still running",), since=quiet["since_ms"])

    def _at_limit(self, tools: dict[str, Any], *numbers: int) -> str:
        """Unit u1 at its Retry limit after a rejected Build on each of ``numbers``, beside its finished Define: its assessment Card."""
        cards = [ledger.card("t_b1", "build", 0), {**ledger.card("t_c1", "code", 1), "parents": ("t_b1",)}, ledger.card("t_b2", "build", 2), {**ledger.card("t_c2", "code", 3), "parents": ("t_b2",)}]
        heads = {"1": ledger.SHA1, "2": ledger.SHA2}
        rl._seed([lim._define_card(), *cards], {**{f"t_b{n}": [ledger.run(pr_number=number, repo=rl.REPO, head_sha=heads[n])] for n, number in zip(heads, numbers, strict=True)},
                                                **{f"t_c{n}": [ledger.run("reject", rl.REVIEW, head_sha=head)] for n, head in heads.items()}})
        out = rl._call_tool(tools, "factonio_spawn_build", repo=rl.REPO, workstream=rl.WS, title="Again", body="Fix", unit="u1")
        return str(out["retry_limit"]["assessment_task_id"])

    def _gates(self, seven: str, eight: Optional[str]) -> None:
        """#7 with failed CI, and #8, as last read."""
        for number, head, found in ((7, ledger.SHA1, {**FAILS, "state": seven}), *([(8, ledger.SHA2, {"state": eight})] if eight else [])):
            write_gate_snapshot({**_snapshot(T0 + 5000, number, head, found, None), "repo": rl.REPO, "repo_slug": rl.SLUG, "url": f"https://github.com/{rl.REPO}/pull/{number}"})

    def _choose(self, api: Any, assessment: str, choice: int) -> None:
        """The owner's ``choice`` on the finished assessment, through its mounted route."""
        rl._complete(assessment, {"outcome": ("complete_fix", "different_approach", "spec_conflict", "verification_problem")[choice], "why": "w", "recommendation": "r"})
        offer = [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"][choice]
        self.assertEqual(api.post(rl._pins(offer)).status_code, 201)

    def test_f2_an_amendment_is_its_units_one_situation_and_never_a_define_row(self):
        """`t_ff650695#1`: both kinds of amendment, beside the finished Define, a second amendment and a real Define."""
        kinds = {"ready": None, "running": None, "blocked": "capability", "asks": "needs_input"}
        for choice, reason in ((1, "approach"), (2, "spec_conflict")):
            with self.subTest(reason=reason), rl._home():
                tools, api = rl._tools(), rl._Api()
                self._choose(api, self._at_limit(tools, 7, 7), choice)
                amendment = lim._amend(tools, reason)["task_id"]
                for status, want in self.STEPS["amendment"].items():
                    rl._set(amendment, "blocked" if status == "asks" else status, kind=kinds[status])
                    with self.subTest(status=status):
                        self._says(self._both(api.client, rl.WS), want, entries=1, rows=(want,) if status == "asks" else ())
                rl._set(amendment, "ready")
                rl._seed([{**lim._define_card(), "id": "t_def2", "status": "running", "created_at": 900}], {})  # a real Define again: two situations
                self._says(self._both(api.client, rl.WS), ("wait", "Waits for its amendment"), entries=1, rows=(("move", "Defining"),), header=("move", "Defining"), tally={"move": 1, "wait": 1})
                rl._set("t_def2", "done")
                rl._set(amendment, "running")
                self._says(self._both(api.client, rl.WS), ("move", "Amending the Specification"), entries=1)
                rl._complete(amendment, {"phase": "define", "planned_units": 1})
                for route, body in self._both(api.client, rl.WS):
                    self.assertEqual([r for r in body["sidebar"]["rows"] if r["id"].startswith("framing:")], [], route)

    def test_f3_the_retry_step_of_a_unit_outlives_its_closed_retry(self):
        """`t_ff650695#2`: #7 failed CI and is open, #8 holds the newest Build and is open or closed."""
        for eight in ("OPEN", "CLOSED"):
            with self.subTest(eight=eight), rl._home():
                tools, api = rl._tools(), rl._Api()
                assessment = self._at_limit(tools, 7, 8)
                self._gates("OPEN", eight)
                for status, want in self.STEPS["assessment"].items():
                    rl._set(assessment, status)
                    with self.subTest(status=status):
                        self._says(self._both(api.client, rl.WS), want, entries=2, never=("Its retry was closed.",))
                self._gates("OPEN", "OPEN")
                self._choose(api, assessment, 1)
                amendment = lim._amend(tools, "approach")["task_id"]
                self._gates("OPEN", eight)
                for status, want in list(self.STEPS["amendment"].items())[:3]:
                    rl._set(amendment, status, kind="capability" if status == "blocked" else None)
                    with self.subTest(status=status):
                        self._says(self._both(api.client, rl.WS), want, entries=2)
            with self.subTest(eight=eight, choice="stopped"), rl._home():
                tools, api = rl._tools(), rl._Api()
                assessment = self._at_limit(tools, 7, 8)
                self._gates("OPEN", "OPEN")
                self._choose(api, assessment, 3)
                self._gates("OPEN", eight)
                self._says(self._both(api.client, rl.WS), ("park", "Parked by you"), entries=2)

    def test_f4_a_retry_archived_before_it_ran_is_no_job_and_hides_no_ci(self):
        """`t_ff650695#3`: a finished Build on #7, its retry archived, waiting, running or blocked, and CI read since."""
        now, runs = cf.ms(cf.T0) + 1000, {"check_details": cf.RUNNING, "head_rollup_state": "PENDING"}
        for retry, found, want, reason in (
                (None, runs, ("move", "CI · 0 of 1"), ()), ("archived", runs, ("move", "CI · 0 of 1"), ()), ("archived", {}, ("stop", "Verify never started"), ("Build passed.",)),
                ("ready", runs, ("wait", "Waits for a worker"), ()), ("running", runs, ("move", "Building"), ()), ("blocked", runs, ("stop", "Build is blocked"), ())):
            with self.subTest(retry=retry, found=found), self._board() as (client, make, put, read):
                build = make("build", -600, number=7)
                if retry:
                    make("build", -400, status=retry)
                read(7, found)
                reads = self._both(client, "ws-ci", now)
                self._says(reads, want, entries=1 if retry in (None, "archived") else 2, reason=reason, never=("Queued",))
                if retry == "archived":
                    for route, body in reads:
                        [unit] = body["units"]
                        self.assertEqual((unit["sidebar"]["rounds"]["current"], [s["status"] for s in unit["sidebar"]["stages"]]), (2, ["pending"] * 4), route)
                    make("verify-code", -550, build, number=7), make("verify-behavior", -540, build, number=7)
                    if not found:  # who took the Verify is not known any more
                        self._says(self._both(client, "ws-ci", now), ("unknown", "Can’t tell what it is doing"), entries=1, never=("Queued",),
                                   header=("unknown", "Can’t tell if this is paused"))  # this home cannot say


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
