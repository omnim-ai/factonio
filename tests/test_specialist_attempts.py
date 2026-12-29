"""Specialist attempts (#477): which attempt of each reviewer counts in a Verify round, and what every reader does once an
accepted rerun replaced one. The ``rerun_specialist`` rows are recorded here directly; their writer is a later Unit."""

from __future__ import annotations

import contextlib
import copy
import functools
import json
import sys
import threading
import unittest
from typing import Any, Optional
from unittest import mock

from tests import test_countersign as cst, test_land_gate_wiring as lg
from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._repo_fixtures import _cli, _complete
from tests.test_merge_method_and_ask_defaults import FakeGh
from tests.test_non_code_findings import REVIEWERS, WS, FindingRetryCase

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import rounds as sa  # noqa: E402  (sys.path set above)

REPO, SHA, OTHER, POLICY = lg.REPO, lg.SHA, lg.OTHER, lg.POLICY
CHANGE = {"pr_number": 21}
TWO = [POLICY[0], {**POLICY[0], "id": "api", "name": "API surface"}, POLICY[1]]  # sdk, api: required; maint: advisory
UNFINISHED = ("pending", "crashed", "malformed", "not_started", "missing")


# --- The pure fold -----------------------------------------------------------------------------------------------------


ROW: dict[str, Any] = {
    "id": "d_round", "ts": "2026-01-01T00:00:00Z", "actor": "orchestrator", "workstream": "ws", "card_id": "t_build",
    "evidence": {"pr_number": 21, "branch": None, "head_sha": SHA.upper(), "unit": "one",
                 "mechanical_verify_decision_id": "d_mv",
                 "review_pins": sa.review_pins(base_commit="c" * 40, diff_base_sha=None, inputs={"specification": "1" * 64})}}
ROSTER: dict[str, Any] = {"policy_revision": "e" * 64, "base_branch": "main", "reviewers": [
    {"id": "sdk", "name": "SDK", "role": "required", "brief_sha256": "1" * 64, "card_id": "t_1"},
    {"id": "maint", "name": "Maint", "role": "advisory", "brief_sha256": "2" * 64, "card_id": None}]}


def record(at: int, prior: int, before: Any, after: str, *, reviewer: int = 0, **row: Any) -> dict[str, Any]:
    ev = sa.build_rerun_evidence(binding=sa.round_binding(ROW, ROSTER, REPO), reviewer=ROSTER["reviewers"][reviewer],
                                 change_id=21, prior_attempt=prior, prior_card_id=before, card_id=after)
    return {"id": f"d_{at}", "ts": f"2026-01-0{at}T00:00:00Z", "actor": "cli", "why": f"look {at}", "workstream": "ws",
            "card_id": after, "result": "admitted", "is_superseded": False, "evidence": ev, **row}


def fold(*records: dict[str, Any]) -> dict[str, Any]:
    return sa.effective_roster(ROW, ROSTER, records, repo=REPO)


class TestAttemptFold(unittest.TestCase):
    def assert_breaks(self, *records: dict[str, Any]) -> None:
        sdk, maint = fold(*records)["reviewers"]
        self.assertIn("contradicts", sdk["attempts_error"])
        self.assertIsNone(maint["attempts_error"])  # the contradiction is this reviewer's alone

    def test_the_roster_is_attempt_one_even_of_a_reviewer_that_never_started(self):
        out = fold()
        self.assertIsNone(out["attempts_error"])
        self.assertEqual([r["attempts"] for r in out["reviewers"]], [
            [{"attempt": 1, "card_id": card, "ts": ROW["ts"], "actor": "orchestrator", "why": None, "decision_id": "d_round"}]
            for card in ("t_1", None)])

    def test_each_record_adds_one_successor_in_append_order_whatever_its_timestamp(self):
        late, early = record(9, 1, "t_1", "t_2"), record(3, 2, "t_2", "t_3")
        sdk, maint = fold(late, early, record(4, 1, None, "t_m", reviewer=1))["reviewers"]
        self.assertEqual([(a["attempt"], a["card_id"], a["why"], a["decision_id"]) for a in sdk["attempts"]],
                         [(1, "t_1", None, "d_round"), (2, "t_2", "look 9", "d_9"), (3, "t_3", "look 3", "d_3")])
        self.assertEqual((sdk["card_id"], maint["card_id"], sdk["attempts_error"]), ("t_3", "t_m", None))
        self.assert_breaks(early, late)

    def test_a_record_that_does_not_follow_the_chain_is_never_skipped(self):
        first = record(1, 1, "t_1", "t_2")
        for name, bad in {
            "a repeated ordinal": record(2, 1, "t_1", "t_9"), "a skipped ordinal": record(2, 3, "t_2", "t_9"),
            "another prior Card": record(2, 2, "t_1", "t_9"), "a reused Card": record(2, 2, "t_2", "t_1"),
            "another row Card": record(2, 2, "t_2", "t_9", card_id="t_8"),
            "another Workstream": record(2, 2, "t_2", "t_9", workstream="other"),
            "a superseded row": record(2, 2, "t_2", "t_9", is_superseded=True),
            "a blank reason": record(2, 2, "t_2", "t_9", why=" "), "no reason": record(2, 2, "t_2", "t_9", why=None),
            "an unknown writer": record(2, 2, "t_2", "t_9", actor="worker"),
            "a refused result": record(2, 2, "t_2", "t_9", result="refused"),
        }.items():
            with self.subTest(name):
                self.assert_breaks(first, bad)
                self.assert_breaks(first, bad, record(3, 2, "t_2", "t_3"))  # nothing after it repairs the chain

    def test_only_an_unbroken_chain_of_the_rounds_own_repository_replaces_a_reviewer(self):
        row = {**ROW, "repo_slug": "acme-svc"}
        first, second = (record(n, n, f"t_{n}", f"t_{n + 1}", repo_slug="acme-svc") for n in (1, 2))
        advisory = record(3, 1, None, "t_m", reviewer=1, repo_slug="acme-svc")

        def replaced(*records: dict[str, Any], of: Any = row, roster: Any = ROSTER) -> list[tuple[str, tuple[str, ...]]]:
            return [(r.reviewer_id, r.card_ids) for r in sa.replaced_reviewers([(of, roster)], records)]

        sdk = ("sdk", ("t_1", "t_2", "t_3"))
        self.assertEqual(replaced(first, second, advisory), [sdk, ("maint", ("", "t_m"))])
        [one] = sa.replaced_reviewers([(row, ROSTER)], [first])
        self.assertEqual((one.repo, one.head_sha, one.card_ids), (REPO.lower(), SHA.lower(), ("t_1", "t_2")))
        self.assertEqual(one.admitted_at, (1767225600, 1767225600))
        for ts, at in (("2026-01-01T00:00:07.999999Z", 1767225607), ("", None), ("soon", None), (None, None), (7, None)):
            [one] = sa.replaced_reviewers([(row, ROSTER)], [{**first, "ts": ts}])
            self.assertEqual(one.admitted_at, (1767225600, at), ts)
        [one] = sa.replaced_reviewers([({**row, "ts": None}, ROSTER)], [first])
        self.assertEqual(one.admitted_at, (None, 1767225600))
        elsewhere = {**copy.deepcopy(first), "workstream": "other", "evidence": None}
        self.assertEqual(replaced(first, second, elsewhere), [sdk], "another Workstream's record says nothing here")
        foreign = copy.deepcopy(second)
        foreign["evidence"]["round"]["repo"] = "acme/other"
        nobody = copy.deepcopy(second)
        nobody["evidence"]["reviewer"]["id"] = "nobody"
        for name, got in {
            "no record": replaced(), "a gap": replaced(second), "a contradiction": replaced(first, first),
            "another Repository": replaced(first, foreign), "another registration": replaced(first, {**second, "repo_slug": "x"}),
            "an unknown reviewer": replaced(first, nobody), "a malformed roster": replaced(first, roster=None),
            "a record that names no round": replaced(first, {**second, "evidence": None}),
            "one that names no Workstream either": replaced(first, {**second, "evidence": None, "workstream": None}),
            "another round": replaced(first, of={**row, "id": "d_other"}),
            "an unreadable round": replaced(first, of={**row, "evidence": None}),
        }.items():
            with self.subTest(name):
                self.assertEqual(got, [])
        self.assertEqual(replaced(first, {**advisory, "why": None}), [("sdk", ("t_1", "t_2"))],
                         "a broken chain is that reviewer's alone")

    def test_every_pin_of_the_record_must_be_the_rounds_own(self):
        good = record(1, 1, "t_1", "t_2")
        changes: dict[str, Any] = {
            "repo": "acme/other", "round_id": "d_x", "workstream": "x", "unit": "two", "parent": "t_x",
            "target": {"pr_number": 22}, "head_sha": OTHER, "base_branch": "dev", "policy_revision": None,
            "base_commit": None, "diff_base_sha": "c" * 40, "mechanical_verify_decision_id": None}
        self.assertEqual(set(changes), set(good["evidence"]["round"]))
        for pin, value in changes.items():
            bad = copy.deepcopy(good)
            bad["evidence"]["round"][pin] = value
            with self.subTest(pin):
                self.assert_breaks(bad)
        for field, value in (("role", "advisory"), ("brief_sha256", "3" * 64)):
            bad = copy.deepcopy(good)
            bad["evidence"]["reviewer"][field] = value
            with self.subTest(field):
                self.assert_breaks(bad)
        for key, value in (("schema_version", 2), ("schema_version", True), ("charge", 0), ("charge", 1.0), ("extra", 1),
                           ("change_id", 22), ("change_id", True), ("change_id", "feat/x"), ("budget_epoch", "")):
            bad = copy.deepcopy(good)
            bad["evidence"][key] = value
            with self.subTest(key=key, value=value):
                self.assert_breaks(bad)

    def test_a_record_naming_no_rostered_reviewer_breaks_the_round(self):
        for ev in (None, {}, {"reviewer": {"id": "ghost"}}, {"reviewer": {"id": ["sdk"]}}):
            with self.subTest(ev=ev):
                self.assertEqual(fold({**record(1, 1, "t_1", "t_2"), "evidence": ev})["attempts_error"], sa.UNREADABLE_RERUN)

    def test_building_refuses_wrong_types_and_an_impossible_successor(self):
        good: dict[str, Any] = {"binding": sa.round_binding(ROW, ROSTER, REPO), "reviewer": ROSTER["reviewers"][0],
                                "change_id": 21, "prior_attempt": 1, "prior_card_id": "t_1", "card_id": "t_2"}
        built = sa.build_rerun_evidence(**good, budget_epoch="d_owner")
        self.assertEqual((built["prior"], built["next"], built["charge"], built["budget_epoch"]),
                         ({"attempt": 1, "card_id": "t_1"}, {"attempt": 2, "card_id": "t_2"}, 1, "d_owner"))
        for change in ({"prior_attempt": 0}, {"prior_attempt": True}, {"prior_attempt": 1.0}, {"card_id": "t_1"},
                       {"card_id": ""}, {"card_id": None}, {"card_id": " t_2"}, {"prior_card_id": ""},
                       {"prior_attempt": 2, "prior_card_id": None}, {"budget_epoch": " "}, {"reviewer": {"id": "sdk"}},
                       {"binding": {**good["binding"], "head_sha": "abc"}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                sa.build_rerun_evidence(**{**good, **change})
        local = {**good["binding"], "target": {"branch": "feat/a"}}
        for cid, ok in (("feat/a", True), (21, True), ("feat/b", False), (0, False), (True, False), (None, False)):
            with self.subTest(change_id=cid), contextlib.nullcontext() if ok else self.assertRaises(ValueError):
                sa.build_rerun_evidence(**{**good, "binding": local, "change_id": cid})

    def test_only_an_accepted_record_retires_a_card(self):
        good = record(1, 1, "t_1", "t_2")
        self.assertEqual(sa.replaced_card_ids([good, record(2, 1, None, "t_m", reviewer=1)]), {"t_1"})
        self.assertEqual(sa.replaced_card_ids([{**good, "is_superseded": True}, {**good, "evidence": {}}]), frozenset())

    def test_a_landing_keeps_the_attempts_up_to_the_card_it_recorded(self):
        roster = fold(record(1, 1, "t_1", "t_2"), record(2, 2, "t_2", "t_3"), record(3, 9, "t_3", "t_4"))
        broken = roster["reviewers"][0]
        for card, kept in (("t_1", 1), ("t_2", 2), ("t_3", 3)):
            sdk, maint = sa.pinned_roster(roster, {"sdk": card, "maint": None})["reviewers"]
            self.assertEqual((sdk["card_id"], len(sdk["attempts"]), sdk["attempts_error"]), (card, kept, None))
            self.assertEqual((maint["card_id"], len(maint["attempts"])), (None, 1))
        for cards in ({}, {"sdk": "t_gone"}, {"sdk": None}):
            self.assertEqual(sa.pinned_roster(roster, cards)["reviewers"][0], broken)

    def test_a_rounds_current_cards_are_its_controlling_attempts(self):
        stored = {"unit": "one", "specialists": {**ROSTER, "schema_version": 1}}
        now = sa.with_controlling_cards(stored, fold(record(1, 1, "t_1", "t_2"))["reviewers"])
        self.assertEqual([r["card_id"] for r in now["specialists"]["reviewers"]], ["t_2", None])
        self.assertEqual((now["unit"], stored["specialists"]["reviewers"][0]["card_id"]), ("one", "t_1"))
        self.assertEqual(sa.with_controlling_cards(stored, None), stored)
        self.assertEqual(sa.with_controlling_cards({"unit": "one"}, []), {"unit": "one"})

    def test_a_result_record_is_explicit_about_a_run_that_reported_nothing(self):
        attempt = {"attempt": 2, "card_id": "t_2", "decision_id": "d_1"}
        base = {"round_id": "d_round", "reviewer_id": "sdk", "attempt": attempt, "run_id": 7}
        linked = {"schema_version": 1, "round_id": "d_round", "reviewer_id": "sdk", "attempt": 2, "request_id": "d_1",
                  "card_id": "t_2", "run_id": 7}
        self.assertEqual(sa.build_result_evidence(**base, outcome="crashed", state="crashed", reported={}),
                         {**linked, "outcome": "crashed", "state": "crashed", "verdict": None, "reason": None,
                          "head_sha": None, "findings": []})
        said = {"verdict": "reject", "reason": "r", "head_sha": SHA, "findings": ["f"]}
        self.assertEqual(sa.build_result_evidence(**base, outcome="completed", state="reject", reported={**said, "x": 1}),
                         {**linked, "outcome": "completed", "state": "reject", **said})

    def test_the_generation_names_every_required_attempt_and_no_advisory_one(self):
        def decided(*attempts: int, advisory: int = 1) -> list[dict[str, Any]]:
            rows = [{"id": f"r{i}", "role": "required", "controlling_attempt": n, "card_id": f"t_{i}{n}",
                     "attempts": [{}] * n} for i, n in enumerate(attempts)]
            return [*rows, {"id": "adv", "role": "advisory", "controlling_attempt": advisory, "card_id": "t_adv",
                            "attempts": [{}] * advisory}]

        self.assertIsNone(sa.review_generation("d_1", decided(1, 1, advisory=3)))
        one = sa.review_generation("d_1", decided(1, 2))
        self.assertRegex(str(one), r"\Asg1_[0-9a-f]{32}\Z")
        self.assertEqual(sa.review_generation("d_1", list(reversed(decided(1, 2, advisory=4)))), one)
        others = {sa.review_generation("d_1", decided(2, 2)), sa.review_generation("d_1", decided(1, 3)),
                  sa.review_generation("d_2", decided(1, 2))}
        self.assertEqual(len(others | {one}), 4)

    def test_a_replacement_needs_the_seen_settled_attempt(self):
        row = {"id": "sdk", "controlling_attempt": 2, "attempts": [{}, {}]}
        for state in ("pass", "reject", "inconclusive", "crashed", "malformed", "not_started", "missing"):
            self.assertIsNone(sa.rerun_refusal(row, state=state, expected_attempt=2), state)
        for kw, needle in (({"state": "pending", "expected_attempt": 2}, "is pending"),
                           ({"state": "stale", "expected_attempt": 2}, "is stale"),
                           ({"state": "new", "expected_attempt": 2}, "is new"),
                           ({"state": "pass", "expected_attempt": 1}, "Attempt 2 controls"),
                           ({"state": "pass", "expected_attempt": 2.0}, "Attempt 2 controls")):
            self.assertIn(needle, str(sa.rerun_refusal(row, **kw)))
        self.assertIn("contradictory", str(sa.rerun_refusal({**row, "controlling_attempt": None}, state="malformed",
                                                            expected_attempt=2)))
        for absent in (None, {"id": "x", "controlling_attempt": None, "attempts": []}):
            self.assertIn("not on the roster", str(sa.rerun_refusal(absent, state="missing", expected_attempt=1)))

    def test_recorded_pins_are_never_inferred(self):
        nothing = {"base_commit": None, "diff_base_sha": None, "mechanical_verify_decision_id": None}
        self.assertEqual(sa.recorded_pins(ROW["evidence"]), {**nothing, "base_commit": "c" * 40,
                                                             "mechanical_verify_decision_id": "d_mv"})
        for pins in (None, [], {"base_commit": "c" * 40}, {"schema_version": True, "base_commit": "c" * 40},
                     {"schema_version": 2, "base_commit": "c" * 40}, {"schema_version": 1, "base_commit": "main"}):
            with self.subTest(pins=pins):
                self.assertEqual(sa.recorded_pins({"review_pins": pins, "mechanical_verify_decision_id": 5}), nothing)

    def test_a_pinned_specification_is_read_only_from_a_known_version(self):
        spec = "2" * 64
        self.assertEqual(sa.pinned_specification({"review_pins": {"schema_version": 1, "inputs": {"specification": spec}}}), spec)
        for pins in (None, {"inputs": {"specification": spec}}, {"schema_version": True, "inputs": {"specification": spec}},
                     {"schema_version": 2, "inputs": {"specification": spec}}, {"schema_version": 1, "inputs": None},
                     *({"schema_version": 1, "inputs": {"specification": bad}} for bad in (None, 7, "x", spec + "0", spec + "\n"))):
            with self.subTest(pins=pins):
                self.assertIsNone(sa.pinned_specification({"review_pins": pins}))

    def test_the_comparison_tells_a_match_a_difference_and_an_unknown_apart(self):
        seen = {"head_sha": SHA.upper(), "base_branch": "main", "diff_base_sha": "c" * 40, "policy_revision": None}

        def status(**now: Any) -> dict[str, str]:
            out = sa.compared_pins(seen, **{"head_sha": SHA, "base_branch": "main", "policy_revision": None, **now})
            assert out is not None
            return {k: v["status"] for k, v in out.items()}

        same = {"head_sha": "match", "base_branch": "match", "diff_base_sha": "unknown", "policy_revision": "match"}
        self.assertEqual(status(), same)
        self.assertEqual(status(head_sha=None, base_branch="dev", policy_revision="e" * 64),
                         {**same, "head_sha": "unknown", "base_branch": "differs", "policy_revision": "differs"})
        self.assertIsNone(sa.compared_pins(None, head_sha=SHA, base_branch="main", policy_revision=None))


# --- The one reader and every gate -------------------------------------------------------------------------------------


def rounds() -> list[dict[str, Any]]:
    from factonio.trail import query_decisions_in_append_order

    return query_decisions_in_append_order(("spawn_verify",), workstream=None)


def rerun(reviewer: str, card_id: Optional[str] = None, *, of: Optional[dict[str, Any]] = None, repo: str = REPO,
          target: Optional[str] = None, why: str = "second look", change_id: Any = 21, **row: Any) -> str:
    """Record one accepted rerun of ``reviewer`` in the round ``of`` (default: the newest); returns its new Card id."""
    from factonio import trail
    from factonio.config.config.specialists import parse_roster
    from factonio.trail.reserved_rows import specialist_reruns

    recorded = of or rounds()[-1]
    roster = parse_roster(recorded["evidence"]["specialists"])
    assert roster is not None
    now = sa.effective_roster(recorded, roster, [r for r in specialist_reruns()
                                                 if sa.rerun_round_id(r) == recorded["id"]], repo=repo)
    entry = next(r for r in now["reviewers"] if r["id"] == reviewer)
    card = card_id or lg._specialist_card(next(p for p in TWO if p["id"] == reviewer), roster["policy_revision"],
                                          target or lg._pr_lines(), repo=repo, workstream=recorded["workstream"])
    evidence = sa.build_rerun_evidence(
        binding=sa.round_binding(recorded, roster, repo), reviewer=entry, change_id=change_id,
        prior_attempt=entry["attempts"][-1]["attempt"], prior_card_id=entry["card_id"], card_id=card)
    trail.log_decision("rerun_specialist", **{
        "workstream": recorded["workstream"], "repo_slug": recorded["repo_slug"], "phase": "verify", "card_id": card,
        "actor": "cli", "why": why, "evidence": evidence, "result": "admitted", **row})
    return card


def set_card(card_id: str, status: str) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, card_id))
        conn.commit()


def leave(card_id: str, state: str) -> None:
    """Bring a fresh ``sdk`` replacement Card into ``state``."""
    from hermes_cli.kanban_db_connect import connect_closing

    if state == "crashed":
        set_card(card_id, "archived")
    elif state == "malformed":
        lg._finish(card_id, "pass", "sdk", head=OTHER)
    elif state == "missing":
        with connect_closing() as conn:
            conn.execute("DELETE FROM tasks WHERE id = ?", (card_id,))
            conn.commit()
    elif state in ("pass", "reject", "inconclusive"):
        lg._finish(card_id, state, "sdk")


def row_of(review: dict[str, Any], reviewer: str) -> dict[str, Any]:
    return next(r for r in review["reviewers"] if r["id"] == reviewer)


class _Home(cst._SpecialistFixture):
    """``acme/sample`` requiring ``sdk`` and ``api``, with the advisory ``maint``."""

    def setUp(self) -> None:
        from tests._repo_fixtures import _set_repo_field

        super().setUp()
        _set_repo_field("acme-sample", specialist_reviewers=TWO)

    def round(self, sdk: str = "pass", api: str = "pass", **kw: Any) -> dict[str, str]:
        cards = lg._round(TWO, **kw)
        for rid, verdict in (("sdk", sdk), ("api", api)):
            lg._finish(cards[rid], verdict, rid, findings=[] if verdict == "pass" else [f"{rid} finding"])
        return cards

    def sign(self, *ids: str, **kw: Any) -> dict[str, Any]:
        return self._sign(specialist_reviewer_ids=list(ids), policy_revision=lg._revision(TWO), **kw)

    def state(self) -> str:
        return str(lg._review(CHANGE)["state"])


class TestControllingAttemptGates(_Home):
    def test_no_earlier_pass_returns_whatever_became_of_a_required_replacement(self):
        for state in ("pending", "crashed", "malformed", "missing", "reject", "inconclusive", "pass"):
            with self.subTest(state=state):
                self.setUp()
                old = self.round()
                self.assertEqual(self.state(), "pass")
                card = rerun("sdk")
                leave(card, state)
                review = lg._review(CHANGE)
                sdk = row_of(review, "sdk")
                self.assertEqual((review["state"], sdk["state"], sdk["card_id"], sdk["controlling_attempt"]),
                                 ("pass" if state == "pass" else "blocked", state, card, 2))
                self.assertEqual([(a["attempt"], a["card_id"], a["state"]) for a in sdk["attempts"]],
                                 [(1, old["sdk"], "pass"), (2, card, state)])
                self.assertEqual(sdk["verdict"], None if state in UNFINISHED else state)

    def test_a_late_result_of_a_replaced_card_never_votes(self):
        cards = lg._round(TWO)
        lg._finish(cards["api"], "pass", "api")
        set_card(cards["sdk"], "archived")
        self.assertEqual(row_of(lg._review(CHANGE), "sdk")["state"], "crashed")
        lg._finish(rerun("sdk"), "reject", "sdk")
        set_card(cards["sdk"], "running")
        lg._finish(cards["sdk"], "pass", "sdk")
        sdk = row_of(lg._review(CHANGE), "sdk")
        self.assertEqual((sdk["state"], [a["state"] for a in sdk["attempts"]], self.state()),
                         ("reject", ["pass", "reject"], "blocked"))

    def test_a_reviewer_that_never_started_is_attempt_one(self):
        lg._round(TWO, ids={"sdk": None, "api": None, "maint": None})
        sdk = row_of(lg._review(CHANGE), "sdk")
        self.assertEqual((sdk["state"], sdk["controlling_attempt"], sdk["attempts"][0]["card_id"], sdk["attempts"][0]["state"]),
                         ("not_started", 1, None, "not_started"))
        for rid in ("sdk", "api"):
            lg._finish(rerun(rid), "pass", rid)
        self.assertEqual(self.state(), "pass")

    def test_an_advisory_replacement_shows_and_never_blocks_or_unsigns(self):
        self.round(sdk="reject")
        signed = self.sign("sdk")["countersign"]["id"]
        for verdict in (None, "reject"):
            card = rerun("maint")
            if verdict:
                lg._finish(card, verdict, "maint", findings=["duplicated parser"])
            review = lg._review(CHANGE)
            self.assertEqual((review["state"], review["countersign_id"], review["generation"]), ("countersigned", signed, None))
            if verdict is None:
                set_card(card, "archived")
        self.assertEqual((row_of(review, "maint")["controlling_attempt"], row_of(review, "maint")["findings"]),
                         (3, ["duplicated parser"]))

    def test_a_replacement_card_must_be_this_rounds_own(self):
        rev = lg._revision(TWO)
        for name, card in {
            "another reviewer's": lambda: lg._specialist_card(TWO[1], rev, lg._pr_lines()),
            "another head": lambda: lg._specialist_card(TWO[0], rev, lg._pr_lines(head=OTHER)),
            "another Change": lambda: lg._specialist_card(TWO[0], rev, lg._pr_lines(22)),
            "another revision": lambda: lg._specialist_card(TWO[0], "f" * 64, lg._pr_lines()),
            "another Workstream": lambda: lg._specialist_card(TWO[0], rev, lg._pr_lines(), workstream="t-other"),
            "another Unit": lambda: lg._specialist_card(TWO[0], rev, lg._pr_lines() + "- Unit: `two`\n"),
        }.items():
            with self.subTest(name):
                self.setUp()
                self.round()
                lg._finish(rerun("sdk", card()), "pass", "sdk")
                self.assertEqual((row_of(lg._review(CHANGE), "sdk")["state"], self.state()), ("malformed", "blocked"))

    def test_a_replacement_card_keeps_the_rounds_build_as_its_only_parent(self):
        from factonio import trail
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            build, other = (kb.create_task(conn, title="[build]", body="b", assignee="factonio", tenant="t-sp") for _ in "ab")
        for card in (build, other):
            _complete(card, None)
        for parents, state in (([build], "pass"), ([other], "malformed"), ([], "malformed"), ([build, other], "malformed")):
            with self.subTest(parents=len(parents), state=state):
                with mock.patch("factonio.trail.log_decision", functools.partial(trail.log_decision, card_id=build)):
                    self.round()
                card = lg._specialist_card(TWO[0], lg._revision(TWO), lg._pr_lines())
                with connect_closing() as conn:
                    conn.executemany("INSERT INTO task_links(parent_id, child_id) VALUES (?, ?)", [(p, card) for p in parents])
                    conn.commit()
                lg._finish(card, "pass", "sdk")
                rerun("sdk", card)
                self.assertEqual(row_of(lg._review(CHANGE), "sdk")["state"], state)

    def test_contradictory_or_unreadable_records_block_until_a_fresh_verify(self):
        from factonio import trail

        self.round()
        good = rerun("sdk")
        lg._finish(good, "pass", "sdk")
        self.assertEqual(self.state(), "pass")
        rerun("sdk", lg._specialist_card(TWO[0], lg._revision(TWO), lg._pr_lines()), result="refused")
        sdk = row_of(lg._review(CHANGE), "sdk")
        self.assertEqual((self.state(), sdk["state"], sdk["controlling_attempt"], len(sdk["attempts"])),
                         ("blocked", "malformed", None, 2))
        self.round()
        self.assertEqual(self.state(), "pass")
        for evidence in ({"round": {"round_id": rounds()[-1]["id"]}}, {"note": "no round named"}):
            with self.subTest(evidence=evidence):
                trail.log_decision("rerun_specialist", workstream="t-sp", repo_slug="acme-sample", why="?", result="admitted",
                                   evidence=evidence)
                review = lg._review(CHANGE)
                self.assertEqual(review["state"], "blocked")
                self.assertIn("a recorded specialist rerun cannot be read", review["reason"])
                self.round()
                self.assertEqual(self.state(), "pass")

    def test_every_landing_and_publication_path_refuses_a_pending_replacement(self):
        from factonio.repos import merge_pr
        from tests.test_merge_method_and_ask_defaults import _merge_rows, _verify_card

        code, behavior = _verify_card("code"), _verify_card("behavior")
        _complete(code, "pass")
        _complete(behavior, "pass")
        self.round(workstream="t-m", verify_code_task_id=code, verify_behavior_task_id=behavior)
        card, gh = rerun("sdk"), FakeGh()
        with mock.patch("factonio.repos._run_gh", gh):
            refused = merge_pr(REPO, 21, expected_head_sha=SHA)
            self.assertEqual((refused["merged"], refused["check"], lg._merges(gh)), (False, "specialist_review", []), refused)
            self.assertIn("sdk is pending", refused["error"])
            lg._finish(card, "pass", "sdk")
            landed = merge_pr(REPO, 21, expected_head_sha=SHA)
        self.assertTrue(landed["merged"], landed)
        self.assertEqual([r["card_id"] for r in _merge_rows()[-1]["evidence"]["specialist_review"]["reviewers"]][0], card)

    def test_publication_and_local_landing_refuse_a_pending_replacement(self):
        from factonio import repos
        from tests._repo_fixtures import _set_repo_field, seed_local_verification

        with isolated_hermes_home() as home, lg._git_env():
            fx = lg.PublishFixture(home)
            app = lg._local_git(home, branch="main")
            lg._git(app, "checkout", "-q", "-b", "feat/x")
            sha = lg._commit(app, {"y.txt": "y\n"}, "feat")
            lg._git(app, "checkout", "-q", "main")
            repos.add_repo("local/app", local_path=str(app))
            gh = lg.PublishGh(head=fx.sha)
            calls = {
                (REPO, "acme-sample", fx.sha): lambda: repos.publish_pr(REPO, "feat/x", expected_head_sha=fx.sha, title="t"),
                ("local/app", "local-app", sha): lambda: repos.land_change(
                    "local-app", "feat/x", expected_head_sha=sha, delete_branch=False, workstream="t-pub")}
            for (repo, slug, head), act in calls.items():
                with self.subTest(repo=repo), mock.patch("factonio.repos._run_gh", gh):
                    _set_repo_field(slug, specialist_reviewers=TWO)
                    code, behavior = seed_local_verification(repo, "feat/x", head, "main")
                    where = {"repo": repo, "workstream": "t-pub"}
                    cards = lg._round(TWO, pr=None, branch="feat/x", head=head, slug=slug, verify_code_task_id=code,
                                      verify_behavior_task_id=behavior, **where)
                    for rid in ("sdk", "api"):
                        lg._finish(cards[rid], "pass", rid, head=head)
                    card = rerun("sdk", repo=repo, target=lg._local_lines("feat/x", head=head), change_id="feat/x")
                    refused = act()
                    self.assertEqual((refused["check"], refused["specialist_review"]["state"]), ("specialist_review", "blocked"))
                    self.assertIn("sdk is pending", refused["error"])
                    lg._finish(card, "pass", "sdk", head=head)
                    done = act()
                    self.assertTrue(done.get("published") or done.get("merged"), done)

    def _races(self, admit: Any) -> dict[str, tuple[dict[str, Any], bool]]:
        """``{path: (result, whether its write happened)}`` of a GitHub merge, a publication and a local landing
        whose review passed, each running ``admit(**rerun arguments)`` after its last other check."""
        from factonio import repos
        from factonio.repos import publish_change as pc, publish_merge as pm
        from tests._repo_fixtures import _set_repo_field, seed_local_verification
        from tests.test_merge_method_and_ask_defaults import _verify_card

        def after(module: Any, name: str, **kw: Any) -> Any:
            real = getattr(module, name)

            def checked(*a: Any, **k: Any) -> Any:
                out = real(*a, **k)
                admit(**kw)
                return out
            return mock.patch.object(module, name, checked)

        out: dict[str, tuple[dict[str, Any], bool]] = {}
        code, behavior = _verify_card("code"), _verify_card("behavior")
        _complete(code, "pass")
        _complete(behavior, "pass")
        self.round(workstream="t-m", verify_code_task_id=code, verify_behavior_task_id=behavior)
        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh), after(pm, "land_store_refusal"):
            out["merge"] = repos.merge_pr(REPO, 21, expected_head_sha=SHA), bool(lg._merges(gh))
        with isolated_hermes_home() as home, lg._git_env():
            fx = lg.PublishFixture(home)
            app = lg._local_git(home, branch="main")
            lg._git(app, "checkout", "-q", "-b", "feat/x")
            sha = lg._commit(app, {"y.txt": "y\n"}, "feat")
            lg._git(app, "checkout", "-q", "main")
            base = lg._git(app, "rev-parse", "main")
            repos.add_repo("local/app", local_path=str(app))
            for repo, slug, head in ((REPO, "acme-sample", fx.sha), ("local/app", "local-app", sha)):
                _set_repo_field(slug, specialist_reviewers=TWO)
                code, behavior = seed_local_verification(repo, "feat/x", head, "main")
                cards = lg._round(TWO, pr=None, branch="feat/x", head=head, slug=slug, verify_code_task_id=code,
                                  verify_behavior_task_id=behavior, repo=repo, workstream="t-pub")
                for rid in ("sdk", "api"):
                    lg._finish(cards[rid], "pass", rid, head=head)
                at = {"repo": repo, "target": lg._local_lines("feat/x", head=head), "change_id": "feat/x",
                      "of": rounds()[-1]}
                if repo == REPO:
                    with mock.patch("factonio.repos._run_gh", lg.PublishGh(head=head)), after(pc, "check_base", **at):
                        res = repos.publish_pr(repo, "feat/x", expected_head_sha=head, title="t")
                    out["publish"] = res, fx.origin_ref("feat/x") is not None
                else:
                    with after(pm, "land_store_refusal", **at):
                        res = repos.land_change(slug, "feat/x", expected_head_sha=head, delete_branch=False,
                                                workstream="t-pub")
                    out["local"] = res, lg._git(app, "rev-parse", "main") != base
        return out

    def test_a_required_replacement_admitted_after_authorization_stops_every_write(self):
        def passed_again(**kw: Any) -> None:
            head = kw["of"]["evidence"]["head_sha"] if kw else SHA
            lg._finish(rerun("sdk", **kw), "pass", "sdk", head=head)

        for name, admit, needle in (("pending", functools.partial(rerun, "sdk"), "sdk is pending"),
                                    ("passed again", passed_again, "evidence changed")):
            for path, (res, wrote) in self._races(admit).items():
                with self.subTest(name, path=path):
                    self.assertEqual((wrote, res["ok"], res.get("refused"), res.get("check")),
                                     (False, False, True, "specialist_review"), res)
                    self.assertIn(needle, res["error"])
                    self.assertEqual(row_of(res["specialist_review"], "sdk")["controlling_attempt"], 2)
            self.setUp()

    def test_an_advisory_replacement_or_none_never_stops_a_write(self):
        for attempt, admit in ((2, functools.partial(rerun, "maint")), (1, lambda **_kw: None)):
            for path, (res, wrote) in self._races(admit).items():
                with self.subTest(path=path, attempt=attempt):
                    self.assertTrue(wrote and res["ok"], res)
                    self.assertEqual((res["specialist_review"]["state"],
                                      row_of(res["specialist_review"], "maint")["controlling_attempt"]), ("pass", attempt))
            self.setUp()

    def test_no_replacement_is_admitted_while_a_write_runs(self):
        from factonio.config.config import kanban_spawn_lock
        from factonio.foundation.store_kanban import resolve_kanban_db_path
        from factonio.repos.specialist_clearance import SpecialistClearance

        self.round()
        clearance, admitted = SpecialistClearance(), threading.Event()
        clearance.decide(lambda: lg._review(CHANGE))

        def admit() -> None:
            with kanban_spawn_lock(resolve_kanban_db_path()):
                admitted.set()

        other = threading.Thread(target=admit)
        with clearance.held() as moved:
            self.assertIsNone(moved)
            other.start()
            self.assertFalse(admitted.wait(0.3))
        other.join(10)
        self.assertTrue(admitted.is_set())

    def test_a_board_that_cannot_be_locked_refuses_and_a_target_without_reviewers_takes_no_lock(self):
        from factonio.foundation.store_kanban import BoardUnavailable
        from factonio.repos import specialist_clearance as sc

        self.round()
        none = {"state": "not_applicable", "reviewers": [], "round": None}
        with mock.patch.object(sc, "kanban_spawn_lock", side_effect=BoardUnavailable("locked out")):
            for read, needle in ((lambda: lg._review(CHANGE), "locked out"), (lambda: none, None)):
                clearance = sc.SpecialistClearance()
                clearance.decide(read)
                with clearance.held() as moved:
                    self.assertEqual(moved if needle is None else needle in str(moved), needle and True)

    def test_a_gitlab_landing_is_held_to_the_same_review(self):
        from types import SimpleNamespace

        from factonio.repos import publish_merge as pm
        from factonio.repos.specialist_clearance import SpecialistClearance

        for reviewer, landed in (("sdk", False), ("maint", True)):
            with self.subTest(reviewer=reviewer):
                self.setUp()
                self.round()
                clearance, res = SpecialistClearance(), {"url": None, "countersigned": True, "countersign_decision_id": "d_1"}
                clearance.decide(lambda: lg._review(CHANGE))
                rerun(reviewer)
                forge = mock.Mock()
                forge.land_change.return_value = SimpleNamespace(
                    ok=True, merged=True, state="MERGED", refused=False, landed_sha=SHA, url="u", error=None, merged_at=None,
                    merged_base_branch="main", merge_commit_sha=SHA)
                with mock.patch.object(pm, "repo_forge", return_value=forge), mock.patch.object(pm, "repo_identity"):
                    done = pm._land_with_adapter(res, {"repo": REPO}, 21, SHA, "squash", {"base_branch": "main"}, False, clearance,
                                                 lambda gate: None)
                self.assertEqual((done, forge.land_change.called, res.get("check"), res["countersign_decision_id"]),
                                 (True, True, None, "d_1") if landed else (False, False, "specialist_review", None))

    def test_a_local_branch_and_the_change_it_became_share_the_replacement(self):
        from factonio import trail

        lines = lg._local_lines("feat/a")
        cards = lg._round(TWO, pr=None, branch="feat/a")
        for rid in ("sdk", "api"):
            lg._finish(cards[rid], "pass", rid)
        trail.log_decision("publish_change", repo_slug="acme-sample", phase="publish", why="link", result="published",
                           evidence={"branch": "feat/a", "change_id": 21, "head_sha": SHA, "base_branch": "main"})
        targets: tuple[dict[str, Any], ...] = ({"branch": "feat/a"}, CHANGE)
        self.assertEqual([lg._review(t)["state"] for t in targets], ["pass", "pass"])
        card = rerun("sdk", target=lines)  # asked through the Change
        self.assertEqual([lg._review(t)["state"] for t in targets], ["blocked", "blocked"])
        lg._finish(card, "pass", "sdk")
        self.assertEqual([lg._review(t)["state"] for t in targets], ["pass", "pass"])

    def test_another_units_round_with_the_same_reviewers_is_untouched(self):
        from factonio.verification.rounds import SubjectClaim

        self.round(unit="one")
        one = rounds()[-1]
        self.round(unit="two")
        rerun("sdk", of=one)
        states = {u: lg._review(CHANGE, claim=SubjectClaim("t-sp", unit=u))["state"] for u in ("one", "two")}
        self.assertEqual(states, {"one": "blocked", "two": "pass"})

    def test_a_landed_review_stays_on_the_attempt_it_landed_on(self):
        from contextlib import closing

        from factonio import trail
        from factonio.config.config import list_repos
        from factonio.foundation.store_kanban import open_kanban_ro, resolve_kanban_db_path
        from factonio.repos import specialist_gate as sg
        from factonio.trail.store import query_trail_ro, resolve_db_path

        cards = self.round()
        trail.log_decision("land_change", workstream="t-sp", repo_slug="acme-sample", phase="merge", why="landed", result="merged",
                           evidence={"change_id": 21, "head_sha": SHA, **sg.specialist_row_evidence(lg._review(CHANGE))})
        rerun("sdk")
        kanban = open_kanban_ro(resolve_kanban_db_path(), strict=True)
        assert kanban is not None
        with closing(query_trail_ro(resolve_db_path(None))) as tconn, closing(kanban) as kconn:
            request = {"repo": REPO, "target": CHANGE, "live_head": None, "target_base": None, "landed": True}
            review = sg.specialist_reviews({"u": request}, list_repos(), trail_conn=tconn, kanban_conn=kconn)["u"]
        sdk = row_of(review, "sdk")
        self.assertEqual((review["state"], sdk["card_id"], sdk["state"], sdk["controlling_attempt"]),
                         ("pass", cards["sdk"], "pass", 1))


class TestCountersignGeneration(_Home):
    def test_a_replaced_passing_sibling_retires_the_signature_for_good(self):
        self.round(sdk="reject")
        self.sign("sdk")
        self.assertEqual(self.state(), "countersigned")
        card = rerun("api")
        self.assertEqual(self.state(), "blocked")
        lg._finish(card, "pass", "api")  # pass -> pass: the failing set, Cards and Verdicts are those the owner signed
        review = lg._review(CHANGE)
        self.assertEqual((review["state"], review["countersign_id"], review["failing_reviewer_ids"]), ("blocked", None, ["sdk"]))
        again = self.sign("sdk", specialist_generation=review["generation"])["countersign"]
        self.assertEqual([(a["id"], a["attempt"]) for a in again["evidence"]["attempts"]], [("api", 2), ("sdk", 1)])
        self.assertEqual((again["evidence"]["schema_version"], self.state()), (2, "countersigned"))
        lg._finish(rerun("api"), "pass", "api")
        self.assertEqual(self.state(), "blocked")  # and the new signature covers only the attempts it names

    def test_an_identical_new_rejection_needs_a_new_signature(self):
        self.round(sdk="reject")
        self.sign("sdk")
        lg._finish(rerun("sdk"), "reject", "sdk", findings=["sdk finding"])
        self.assertEqual(self.state(), "blocked")

    def test_a_confirmation_never_carries_over_to_replacement_evidence(self):
        from factonio.repos.countersign import CountersignConflictError

        self.round(sdk="reject")
        with self.assertRaises(CountersignConflictError):
            self.sign("sdk", specialist_generation="sg1_" + "0" * 32)  # nothing was rerun
        lg._finish(rerun("sdk"), "reject", "sdk")
        current = lg._review(CHANGE)["generation"]
        for seen in (None, "sg1_" + "0" * 32):
            with self.subTest(seen=seen), self.assertRaisesRegex(CountersignConflictError, "was rerun") as ctx:
                self.sign("sdk", specialist_generation=seen)
            self.assertEqual(ctx.exception.expected["specialist_generation"], current)
        for bad in ("sg1_x", "", 5, True):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.sign("sdk", specialist_generation=bad)
        self.assertEqual(cst.TestCountersignLandFlow._rows("countersign_specialist"), [])
        self.assertTrue(self.sign("sdk", specialist_generation=current)["ok"])

    def test_a_rerun_accepted_while_the_countersign_is_checked_refuses_it(self):
        from factonio.repos import countersign

        real = countersign.countersign_expectation
        for reviewer, refused in (("maint", False), ("api", True)):
            with self.subTest(reviewer=reviewer):
                self.setUp()
                self.round(sdk="reject")

                def raced(*args: Any, rid: str = reviewer, **kw: Any) -> Any:
                    rerun(rid)
                    return real(*args, **kw)

                with mock.patch.object(countersign, "countersign_expectation", raced), \
                        self.assertRaisesRegex(countersign.CountersignConflictError, "while this countersign was checked") \
                        if refused else contextlib.nullcontext():
                    self.assertTrue(self.sign("sdk")["ok"])
                self.assertEqual(len(cst.TestCountersignLandFlow._rows("countersign_specialist")), 0 if refused else 1)

    def test_every_owner_surface_carries_the_generation_it_showed(self):
        from factonio.projections import specialists

        self.round(sdk="reject")

        def pins() -> dict[str, Any]:
            request = {"live_head": SHA, "change_id": 21, "target_base": "main"}
            [action] = specialists.review_actions(lg._review(CHANGE), request, slug="acme-sample")
            return dict(action["pins"])

        self.assertNotIn("specialist_generation", pins())  # an earlier client keeps the pins it knows
        old = lg._review(CHANGE)
        new = rerun("sdk")
        lg._finish(new, "reject", "sdk")
        now = lg._review(CHANGE)
        self.assertEqual(pins()["specialist_generation"], now["generation"])
        self.assertLessEqual({row_of(old, "sdk")["card_id"], new}, specialists._roster_cards(now))
        cli = functools.partial(cst.TestSpecialistCountersignCli._cli, self)  # type: ignore[arg-type]
        argv = (REPO, "21", "--expected-head-sha", SHA, "--specialist", "sdk", "--policy-revision", lg._revision(TWO),
                "--why", "ok", "--confirm")
        code, res = cli(*argv)
        self.assertEqual(code, 1)
        self.assertIn(f"specialist_generation '{now['generation']}'", res["error"])
        code, res = cli(*argv, "--specialist-generation", now["generation"])
        self.assertEqual((code, self.state()), (0, "countersigned"), res)
        code, res = cli(REPO, "21", "--revoke", res["countersign"]["id"], "--specialist-generation", now["generation"],
                        "--why", "x", "--confirm")
        self.assertIn("--revoke takes only", res["error"])

    def test_evidence_with_attempts_is_strict(self):
        from factonio.trail import countersign as cs

        reviewers = cst._SP_EVIDENCE["reviewers"]
        first = reviewers[0]
        named = [{"id": first["id"], "attempt": 2, "card_id": first["card_id"]}, {"id": "zz", "attempt": 1, "card_id": "t_zz"}]
        good = cs.build_specialist_countersign_evidence(**{**cst._SP_EVIDENCE, "reviewers": [first], "attempts": named})
        self.assertTrue(cs.specialist_countersign_covers(cst._sp_row(evidence=good), good))
        old = cs.build_specialist_countersign_evidence(**{**cst._SP_EVIDENCE, "reviewers": [first]})
        self.assertFalse(cs.specialist_countersign_covers(cst._sp_row(evidence=old), good))
        self.assertFalse(cs.specialist_countersign_covers(cst._sp_row(evidence={**good, "schema_version": 1}), good))
        self.assertFalse(cs.specialist_countersign_covers(cst._sp_row(evidence={**good, "attempts": None}), good))
        for bad in ([], named[1:], [named[0], named[0]], [{**named[0], "card_id": "t_other"}], [{**named[0], "attempt": True}],
                    [{**named[0], "attempt": 0}], [{**named[0], "extra": 1}], "x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cs.build_specialist_countersign_evidence(**{**cst._SP_EVIDENCE, "reviewers": [first], "attempts": bad})


class TestReservedRecords(_Home):
    def test_no_public_note_writes_or_supersedes_an_attempt_record(self):
        from factonio import trail

        self.round()
        rerun("sdk")
        [row] = [r for r in trail.query_decisions(limit=50) if r["decision"] == "rerun_specialist"]
        for decision, extra in (("rerun_specialist", {}), (" Specialist_Result ", {}), ("note", {"supersedes_id": row["id"]})):
            with self.subTest(decision=decision), self.assertRaisesRegex(ValueError, "reserved"):
                trail.log_decision(decision, why="x", reject_reserved=True, **extra)
        self.assertEqual(self.state(), "blocked")


class TestAttemptResults(_Home):
    @staticmethod
    def _results() -> list[dict[str, Any]]:
        from factonio.trail import query_decisions_in_append_order

        return query_decisions_in_append_order(("specialist_result",), workstream=None)

    @staticmethod
    def _run(card_id: str) -> int:
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            return int(conn.execute("SELECT MAX(id) FROM task_runs WHERE task_id = ?", (card_id,)).fetchone()[0])

    def _event(self, card_id: str, name: str = "on_task_completed", **kw: Any) -> Any:
        from factonio.repos import specialist_results

        return getattr(specialist_results, name)(**{"task_id": card_id, "assignee": "factonio", "board": None,
                                                    "run_id": self._run(card_id), **kw})

    def test_each_attempts_result_is_recorded_once_and_outlives_its_replacement(self):
        old = self.round(sdk="reject")
        first = self._event(old["sdk"])
        new = rerun("sdk")
        lg._finish(new, "pass", "sdk")
        second = self._event(new)
        self.assertEqual((self._event(new), self._event(new, "on_worker_exited", run_id=None)), (second, second))
        found = [(r["id"], r["card_id"], r["result"], *(r["evidence"][k] for k in ("attempt", "verdict", "findings", "outcome")))
                 for r in self._results()]
        self.assertEqual(found, [(first, old["sdk"], "reject", 1, "reject", ["sdk finding"], "completed"),
                                 (second, new, "pass", 2, "pass", [], "completed")])
        [request] = [r for r in lg._trail_rows("rerun_specialist")]
        self.assertEqual([r["evidence"]["request_id"] for r in self._results()], [rounds()[-1]["id"], request["id"]])

    def test_a_run_without_a_usable_result_is_explicit_and_a_later_run_has_its_own_row(self):
        from hermes_cli.kanban_db_connect import connect_closing

        cards = lg._round(TWO)
        with connect_closing() as conn:
            conn.execute("INSERT INTO task_runs(task_id, status, outcome, started_at, ended_at) VALUES (?, 'crashed', 'crashed', 1, 2)",
                         (cards["sdk"],))
            conn.commit()
        self._event(cards["sdk"], "on_worker_exited")  # the Card is ready again for its next run
        lg._finish(cards["sdk"], "pass", "sdk", head=OTHER)
        self._event(cards["sdk"])
        self.assertEqual([(r["result"], r["evidence"]["outcome"], r["evidence"]["verdict"], r["evidence"]["findings"])
                          for r in self._results()], [("crashed", "crashed", None, []), ("malformed", "completed", None, [])])

    def test_a_missed_or_failed_notification_changes_no_decision(self):
        cards = self.round()
        self.assertEqual((self._results(), self.state()), ([], "pass"))
        with mock.patch("factonio.repos.specialist_gate.query_trail_ro", side_effect=OSError("disk")), \
                self.assertLogs("factonio.specialist_results", "WARNING"):
            self.assertIsNone(self._event(cards["sdk"]))
        rerun("sdk")
        self._event(cards["sdk"])  # the replaced attempt's own late notification
        self.assertEqual(([r["evidence"]["attempt"] for r in self._results()], self.state()), ([1], "blocked"))

    def test_other_cards_are_ignored(self):
        from tests.test_merge_method_and_ask_defaults import _verify_card

        code = _verify_card("code")
        lg._finish(code, "pass", "sdk")
        loose = lg._specialist_card(TWO[0], lg._revision(TWO), lg._pr_lines())
        lg._finish(loose, "pass", "sdk")
        rostered = self.round()["sdk"]
        self.assertEqual([self._event(code), self._event(loose), self._event(rostered, assignee="other"),
                          self._event(rostered, run_id=999999)], [None] * 4)
        self.assertEqual(self._results(), [])


# --- `specialists status` ----------------------------------------------------------------------------------------------


class TestStatusCli(_Home):
    def _status(self, *argv: str, ok: bool = True) -> dict[str, Any]:
        code, out, _ = _cli()("specialists", "status", REPO, "--change", "21", "--head-sha", SHA, "--base-branch", "main",
                                 *argv, "--json")
        res: dict[str, Any] = json.loads(out)
        self.assertEqual((code == 0, res["ok"]), (ok, ok), res)
        return res

    def test_a_scoped_read_names_its_own_unit_whatever_ran_later_on_the_same_head(self):
        self.round(sdk="reject", unit="one", mechanical_verify_decision_id="d_mv",
                   review_pins=sa.review_pins(base_commit="c" * 40, diff_base_sha="d" * 40, inputs={}))
        one = rounds()[-1]["id"]
        self.round(unit="two")
        two = rounds()[-1]["id"]
        self.assertEqual(self._status()["specialist_review"]["round"]["id"], two)  # the legacy read: the target's newest
        res = self._status("--workstream", "t-sp", "--unit", "one")
        round_ = res["specialist_review"]["round"]
        self.assertEqual({k: round_[k] for k in ("id", "unit", "head_sha", "base_branch", "base_commit", "diff_base_sha",
                                                 "policy_revision", "mechanical_verify_decision_id")},
                         {"id": one, "unit": "one", "head_sha": SHA, "base_branch": "main", "base_commit": "c" * 40,
                          "diff_base_sha": "d" * 40, "policy_revision": lg._revision(TWO),
                          "mechanical_verify_decision_id": "d_mv"})
        self.assertEqual((res["specialist_review"]["state"], res["specialist_review"]["history"]), ("blocked", []))
        self.assertEqual({k: v["status"] for k, v in res["comparison"].items()},
                         {"head_sha": "match", "base_branch": "match", "diff_base_sha": "unknown", "policy_revision": "match"})
        other = self._status("--workstream", "t-sp", "--unit", "two")["specialist_review"]
        self.assertEqual((other["round"]["id"], other["round"]["diff_base_sha"], other["state"]), (two, None, "pass"))

    def test_an_ambiguous_or_absent_scope_is_refused(self):
        self.round(unit="one")
        self.assertEqual(self._status("--workstream", "t-sp")["specialist_review"]["round"]["unit"], "one")
        self.round(unit="two")
        for argv, needle in ((("--workstream", "t-sp"), "cannot be determined"), (("--unit", "one"), "needs its --workstream"),
                             (("--workstream", "t-other"), "has no Verification"), (("--workstream", "t sp"), "workstream"),
                             (("--workstream", "t-sp", "--unit", "three"), "Unit three"),
                             (("--workstream", "t-sp", "--unit=-x"), "unit")):
            with self.subTest(argv=argv):
                self.assertIn(needle, self._status(*argv, ok=False)["error"])

    def test_the_append_order_and_not_the_clock_picks_the_governing_round(self):
        self.round(sdk="reject", unit="one")
        with mock.patch("factonio.trail.decisions.now_iso", return_value="2001-01-01T00:00:00Z"):
            self.round(unit="one")
        older, newer = (r["id"] for r in rounds())
        self.assertEqual(self._status("--workstream", "t-sp", "--unit", "one")["specialist_review"]["round"]["id"], newer)
        self.assertEqual([h["id"] for h in self._status("--workstream", "t-sp")["specialist_review"]["history"]], [older])

    def test_attempts_are_whole_ordered_and_marked_in_json_and_text(self):
        import os

        cards = self.round(sdk="reject")
        why = "line one\n" + "x" * 3900 + "\nthe end"
        second = rerun("sdk", why=why)
        set_card(second, "archived")
        lg._finish(rerun("sdk", why=f"see {os.environ['HERMES_HOME']}/notes\nkeep this line"), "pass", "sdk")
        sdk = row_of(self._status()["specialist_review"], "sdk")
        self.assertEqual((sdk["controlling_attempt"], sdk["state"], sdk["verdict"], sdk["findings"]), (3, "pass", "pass", []))
        self.assertEqual([set(a) for a in sdk["attempts"]], [{"attempt", "card_id", "ts", "actor", "why", "state", "verdict",
                                                             "reason", "findings"}] * 3)
        self.assertEqual([(a["attempt"], a["actor"], a["state"], a["verdict"], a["reason"], a["findings"])
                          for a in sdk["attempts"]],
                         [(1, "orchestrator", "reject", "reject", "checked the diff", ["sdk finding"]),
                          (2, "cli", "crashed", None, None, []), (3, "cli", "pass", "pass", "checked the diff", [])])
        self.assertEqual([a["why"] for a in sdk["attempts"]], [None, why, "[redacted]\nkeep this line"])
        code, text, _ = _cli()("specialists", "status", REPO, "--change", "21", "--head-sha", SHA, "--base-branch", "main")
        self.assertEqual(code, 0)
        self.assertIn(f"Attempt 1: reject, Card {cards['sdk']}", text)
        self.assertIn(f"Attempt 2: crashed, Card {second}", text)
        self.assertIn("Attempt 3 [counts]: pass", text)
        for shown in ("x" * 3900, "the end", "finding: sdk finding", "diff_base_sha: not recorded", "diff_base_sha: unknown",
                      "head_sha: match", "generation sg1_"):
            self.assertIn(shown, text)
        self.assertNotIn(os.environ["HERMES_HOME"], text)

    def test_an_unrostered_reviewer_has_no_attempt(self):
        lg._round(TWO[:1], revision=lg._revision(TWO))
        api = row_of(self._status()["specialist_review"], "api")
        self.assertEqual((api["state"], api["controlling_attempt"], api["attempts"]), ("missing", None, []))

    def test_the_read_writes_nothing_and_list_takes_no_scope(self):
        self.round()
        rerun("sdk")
        before = {p: p.read_bytes() for p in self.home.rglob("*.db")}  # type: ignore[attr-defined]
        self._status("--workstream", "t-sp")
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        code, out, _ = _cli()("specialists", "list", REPO, "--workstream", "t-sp", "--json")
        self.assertEqual((code, json.loads(out)["ok"]), (1, False))


# --- Findings selection ------------------------------------------------------------------------------------------------


class TestReplacedFindings(FindingRetryCase):
    def _rerun(self, reviewer: str, old: str, build: str) -> str:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            body = conn.execute("SELECT body FROM tasks WHERE id = ?", (old,)).fetchone()[0]
            card = kb.create_task(conn, title="again", body=body, assignee="factonio", tenant=WS, parents=[build],
                                  skills=["factonio:verify-specialist"])
        return rerun(reviewer, card, repo="acme/svc", change_id=7)

    def test_only_the_controlling_attempts_findings_fund_a_retry(self):
        with self.factory(reviewers=REVIEWERS):
            build = self.build()
            cards = self.verify(build)
            self.reviewed(cards, sdk=["old finding"], api=["duplicate helper"])
            new = self._rerun("sdk", cards["sdk"], build)
            before = self.state()
            for fid in (f"{cards['sdk']}#1", f"{cards['api']}#1"):
                self.assert_refused(self.retry(fid), "unfinished", before)  # the required replacement is still running
            self.report(new, "reject", ["new finding"], reviewer_id="sdk", reason="r")
            self.assert_refused(self.retry(f"{cards['sdk']}#1"), "not from the current Verify round", before)
            body = self.assert_built(self.retry(f"{new}#1"), f"{new}#1")
            self.assertIn("new finding", body)
            self.assertNotIn("old finding", body)
            self.assertNotIn(f"{cards['sdk']}#1", body)

    def test_a_passing_replacement_leaves_no_finding_of_the_attempt_it_replaced(self):
        with self.factory(reviewers=REVIEWERS):
            build = self.build()
            cards = self.verify(build)
            self.reviewed(cards, sdk=["old finding"], api=["duplicate helper"])
            new = self._rerun("sdk", cards["sdk"], build)
            self.report(new, "pass", (), reviewer_id="sdk", reason="r")
            self.assert_refused(self.retry(f"{cards['sdk']}#1"), "not from the current Verify round", self.state())
            body = self.assert_built(self.retry(f"{cards['api']}#1"), f"{cards['api']}#1")
            self.assertNotIn("old finding", body)

    def test_the_round_records_what_a_later_replacement_must_prove(self):
        import hashlib

        from factonio.config.config import spec_file_path

        with self.factory(reviewers=REVIEWERS):
            self.verify(self.build())
            pins = rounds()[-1]["evidence"]["review_pins"]
            digest = hashlib.sha256(spec_file_path(WS).read_bytes()).hexdigest()
        self.assertEqual((pins["schema_version"], pins["inputs"]), (1, {"specification": digest}))
        self.assertRegex(pins["base_commit"], r"\A[0-9a-f]{40}\Z")


class TestReviewInputDigests(unittest.TestCase):
    def test_a_digest_covers_every_file_and_an_unprovable_input_has_none(self):
        from pathlib import Path

        from factonio.orchestrator.run_documents import review_input_digests

        with isolated_hermes_home() as home:
            spec, design = Path(home) / "spec.md", Path(home) / "design"
            spec.write_text("spec")
            (design / "tokens").mkdir(parents=True)
            (design / "DESIGN.md").write_text("design")
            (design / "tokens" / "a.json").write_text("{}")

            def digests(at: Any = design) -> dict[str, Optional[str]]:
                return review_input_digests({"common": {"spec_path": spec, "design_dir": at}})

            first = digests()
            self.assertEqual((digests(), set(first), None in first.values()), (first, {"specification", "design"}, False))
            self.assertNotIn(str(home), json.dumps(first))
            self.assertEqual(set(digests(None)), {"specification"})
            (design / "tokens" / "a.json").write_text("{ }")
            edited = digests()
            (design / "tokens" / "a.json").rename(design / "tokens" / "b.json")
            self.assertEqual(len({first["design"], edited["design"], digests()["design"]}), 3)
            (design / "link").symlink_to(spec)
            self.assertIsNone(digests()["design"])
            self.assertIsNone(digests(Path(home) / "absent")["design"])
            spec.unlink()
            self.assertIsNone(digests(None)["specification"])


if __name__ == "__main__":
    unittest.main()
