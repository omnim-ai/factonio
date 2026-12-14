"""Pure core of deferred Merge Gate criteria (`verification.deferred_criteria`): fail-closed parsing, structured
supersession of a deferral-only ``inconclusive`` Behavior Check, and the landing ``ci_status`` fact."""

from __future__ import annotations

import math
import unittest
from typing import Any

from factonio.verification.deferred_criteria import (
    DEFERRED_CRITERIA_KINDS,
    deferral_ci_status,
    deferred_kinds,
    superseded_card_ids,
)

CHECKS = {"criterion": "CI concludes success."}
REVIEW = {"criterion": "No unresolved review threads."}


def _crit(kind: str, **over: Any) -> dict[str, Any]:
    return {"kind": kind, "criterion": CHECKS["criterion"], **over}


def _lane(task_id: str, verdict: str, created_at: Any, *, phase: str = "verify-behavior", status: str = "done",
          panel_id: Any = None, base: str = "main", **meta: Any) -> dict[str, Any]:
    return {"task_id": task_id, "phase": phase, "status": status, "verdict": verdict, "panel_id": panel_id,
            "base": base, "created_at": created_at, "metadata": {"verdict": verdict, **meta}}


DEFER = [_crit("forge_checks")]
EARLIER: dict[str, Any] = {"deferred_criteria": DEFER, "inconclusive_cause": "deferred_criteria"}


class DeferredKinds(unittest.TestCase):
    def test_vocabulary_is_closed(self):
        self.assertEqual(DEFERRED_CRITERIA_KINDS, ("forge_checks", "forge_review"))

    def test_absent_is_empty_and_well_formed_lists_parse(self):
        self.assertEqual(deferred_kinds({}), frozenset())
        self.assertEqual(deferred_kinds({"verdict": "pass"}), frozenset())
        self.assertEqual(deferred_kinds({"deferred_criteria": []}), frozenset())
        both = [_crit("forge_checks"), {"kind": "forge_review", **REVIEW}, _crit("forge_checks")]
        self.assertEqual(deferred_kinds({"deferred_criteria": both}), frozenset(DEFERRED_CRITERIA_KINDS))

    def test_malformed_is_none(self):
        cases = {
            "not a mapping": None,
            "metadata list": [],
            "null value": {"deferred_criteria": None},
            "string value": {"deferred_criteria": "forge_checks"},
            "dict value": {"deferred_criteria": {"kind": "forge_checks", "criterion": "x"}},
            "non-object entry": {"deferred_criteria": ["forge_checks"]},
            "unknown kind": {"deferred_criteria": [_crit("deploy_preview")]},
            "kind case": {"deferred_criteria": [_crit("FORGE_CHECKS")]},
            "missing criterion": {"deferred_criteria": [{"kind": "forge_checks"}]},
            "missing kind": {"deferred_criteria": [{"criterion": "x"}]},
            "empty criterion": {"deferred_criteria": [_crit("forge_checks", criterion="")]},
            "blank criterion": {"deferred_criteria": [_crit("forge_checks", criterion=" \t\n")]},
            "NUL criterion": {"deferred_criteria": [_crit("forge_checks", criterion="ok\x00")]},
            "non-string criterion": {"deferred_criteria": [_crit("forge_checks", criterion=1)]},
            "extra key": {"deferred_criteria": [_crit("forge_checks", note="x")]},
            "one bad among good": {"deferred_criteria": [_crit("forge_checks"), _crit("forge_ci")]},
        }
        for name, meta in cases.items():
            with self.subTest(name):
                self.assertIsNone(deferred_kinds(meta))


class Supersession(unittest.TestCase):
    def test_strictly_newer_pass_deferring_a_superset_supersedes(self):
        lanes = [_lane("old", "inconclusive", 100, **EARLIER), _lane("new", "pass", 101, deferred_criteria=DEFER),
                 _lane("code", "pass", 100, phase="verify-code")]
        self.assertEqual(superseded_card_ids(lanes), frozenset({"old"}))
        wider = [*DEFER, {"kind": "forge_review", **REVIEW}]
        self.assertEqual(superseded_card_ids([lanes[0], _lane("new", "pass", 100.5, deferred_criteria=wider)]),
                         frozenset({"old"}))

    def test_never_superseded(self):
        later = _lane("new", "pass", 101, deferred_criteria=DEFER)
        cases = {
            "reject": _lane("old", "reject", 100, **EARLIER),
            "code check": _lane("old", "inconclusive", 100, phase="verify-code", **EARLIER),
            "panel lane": _lane("old", "inconclusive", 100, panel_id="vp_1", **EARLIER),
            "not done": _lane("old", "inconclusive", 100, status="blocked", **EARLIER),
            "no cause": _lane("old", "inconclusive", 100, deferred_criteria=DEFER),
            "other cause": _lane("old", "inconclusive", 100, deferred_criteria=DEFER, inconclusive_cause="other"),
            "cause without deferral": _lane("old", "inconclusive", 100, inconclusive_cause="deferred_criteria"),
            "empty deferral": _lane("old", "inconclusive", 100, deferred_criteria=[],
                                    inconclusive_cause="deferred_criteria"),
            "malformed deferral": _lane("old", "inconclusive", 100, deferred_criteria=[_crit("x")],
                                        inconclusive_cause="deferred_criteria"),
            "bad created_at": _lane("old", "inconclusive", "100", **EARLIER),
        }
        for name, earlier in cases.items():
            with self.subTest(name):
                self.assertEqual(superseded_card_ids([earlier, later]), frozenset())

    def test_the_later_pass_must_qualify(self):
        earlier = _lane("old", "inconclusive", 100, **EARLIER)
        cases = {
            "same second": _lane("new", "pass", 100, deferred_criteria=DEFER),
            "older": _lane("new", "pass", 99, deferred_criteria=DEFER),
            "drops the deferral": _lane("new", "pass", 101),
            "defers another kind": _lane("new", "pass", 101, deferred_criteria=[{"kind": "forge_review", **REVIEW}]),
            "malformed deferral": _lane("new", "pass", 101, deferred_criteria=[_crit("x")]),
            "another base": _lane("new", "pass", 101, base="release", deferred_criteria=DEFER),
            "inconclusive": _lane("new", "inconclusive", 101, **EARLIER),
            "not done": _lane("new", "pass", 101, status="running", deferred_criteria=DEFER),
            "code check": _lane("new", "pass", 101, phase="verify-code", deferred_criteria=DEFER),
            "panel lane": _lane("new", "pass", 101, panel_id="vp_1", deferred_criteria=DEFER),
            "NaN created_at": _lane("new", "pass", math.nan, deferred_criteria=DEFER),
            "bool created_at": _lane("new", "pass", True, deferred_criteria=DEFER),
        }
        for name, later in cases.items():
            with self.subTest(name):
                self.assertEqual(superseded_card_ids([earlier, later]), frozenset())

    def test_a_later_inconclusive_is_never_superseded_by_an_earlier_pass(self):
        lanes = [_lane("pass", "pass", 100, deferred_criteria=DEFER), _lane("late", "inconclusive", 101, **EARLIER)]
        self.assertEqual(superseded_card_ids(lanes), frozenset())


def _checks(passed: int = 1, failed: int = 0, pending: int = 0) -> dict[str, list[str]]:
    return {"passed": [f"p{i}" for i in range(passed)], "failed": [f"f{i}" for i in range(failed)],
            "pending": [f"w{i}" for i in range(pending)]}


def _details(*statuses: str) -> list[dict[str, Any]]:
    return [{"name": f"c{i}", "status": s} for i, s in enumerate(statuses)]


CLEAR = {"review_threads": [], "human_approval": [], "ci_failed": []}


class DeferralCiStatus(unittest.TestCase):
    def _decide(self, kinds: Any, *, ci: Any = "green", forge: Any = "github", checks: Any = None,
                categories: Any = None, details: Any = None) -> tuple[Any, Any]:
        return deferral_ci_status(ci, kinds, forge=forge, checks=_checks() if checks is None else checks,
                                  check_details=_details("pass") if details is None else details,
                                  blocker_categories=CLEAR if categories is None else categories)

    def test_no_deferral_keeps_the_gate_unchanged(self):
        for ci in ("green", "pending", "failing", "error", None):
            for forge in ("github", "gitlab", "local"):
                with self.subTest(ci=ci, forge=forge):
                    self.assertEqual(self._decide(frozenset(), ci=ci, forge=forge, checks=_checks(0)), (ci, None))

    def test_forge_checks_needs_a_reported_green_check_at_the_head(self):
        kinds = frozenset({"forge_checks"})
        self.assertEqual(self._decide(kinds), ("green", None))
        cases = {"zero checks": (_checks(0), "pending", "no checks reported"),
                 "pending": (_checks(1, pending=1), "pending", "pending"),
                 "failed": (_checks(1, failed=1), "failing", "failed"),
                 "unreadable": ({"passed": ["a"]}, "failing", "no readable checks"),
                 "not a mapping": ("green", "failing", "no readable checks")}
        for name, (checks, status, phrase) in cases.items():
            with self.subTest(name):
                got, why = self._decide(kinds, checks=checks)
                self.assertEqual(got, status)
                self.assertIn("forge_checks", why)
                self.assertIn(phrase, why)

    def test_forge_checks_needs_a_genuinely_successful_check_never_only_skipped_ones(self):
        kinds = frozenset({"forge_checks"})
        for name, details in {"only skipped": _details("skipped"), "skipped twice": _details("skipped", "skipped"),
                              "no details": [], "malformed rows": ["pass", {"status": "PASS"}, None]}.items():
            with self.subTest(name):
                got, why = self._decide(kinds, checks=_checks(len(details) or 1), details=details)
                self.assertEqual(got, "failing")
                self.assertIn("forge_checks", why)
                self.assertIn("no check succeeded", why)
        for name, details in {"unreadable": None, "not a list": {"status": "pass"}}.items():
            with self.subTest(name):
                got, why = deferral_ci_status("green", kinds, forge="github", checks=_checks(),
                                              check_details=details, blocker_categories=CLEAR)
                self.assertEqual((got, "no readable checks" in why), ("failing", True))
        self.assertEqual(self._decide(kinds, checks=_checks(2), details=_details("skipped", "pass")), ("green", None))
        self.assertEqual(self._decide(frozenset(), details=_details("skipped")), ("green", None))  # no deferral

    def test_forge_review_needs_clear_review_rules(self):
        kinds = frozenset({"forge_review"})
        self.assertEqual(self._decide(kinds, checks=_checks(0)), ("green", None))
        for name, categories in {"threads": {**CLEAR, "review_threads": ["Unresolved review threads (1)"]},
                                 "decision": {**CLEAR, "human_approval": ["Review decision is CHANGES_REQUESTED"]},
                                 "malformed category": {**CLEAR, "review_threads": "x"},
                                 "unreadable": None}.items():
            with self.subTest(name):
                got, why = deferral_ci_status("green", kinds, forge="gitlab", checks=_checks(),
                                              check_details=_details("pass"), blocker_categories=categories)
                self.assertEqual(got, "failing")
                self.assertIn("forge_review", why)

    def test_both_kinds_report_every_unmet_one(self):
        got, why = self._decide(frozenset(DEFERRED_CRITERIA_KINDS), checks=_checks(0),
                                categories={**CLEAR, "review_threads": ["t"]})
        self.assertEqual(got, "failing")
        self.assertIn("forge_checks", why)
        self.assertIn("forge_review", why)

    def test_malformed_or_local_refuses_and_a_refusing_gate_is_kept(self):
        got, why = self._decide(None)
        self.assertEqual(got, "failing")
        self.assertIn("malformed", why)
        for forge in ("local", "bitbucket", None):
            with self.subTest(forge=forge):
                got, why = self._decide(frozenset({"forge_review"}), forge=forge)
                self.assertEqual(got, "failing")
                self.assertIn("forge_review", why)
        self.assertEqual(self._decide(frozenset({"forge_checks"}), ci="failing", checks=_checks(0))[0], "failing")
        self.assertEqual(self._decide(None, ci="pending")[0], "pending")


if __name__ == "__main__":
    unittest.main()
