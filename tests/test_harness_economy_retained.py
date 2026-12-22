"""Verification economics: a job listed again is only a reference, and an independent job answers only for itself.

The metamorphic suite adds verbatim copies of earlier jobs to later attempts and expects the very same report. Kept fast, like
`tests.test_harness_economy`, whose helpers it uses: `tools/mutation_check.py` reruns all three suites once per mutant.
"""

from __future__ import annotations

import copy
import itertools
import json
import random
import unittest
from typing import Any, Callable, Optional

from factonio.harness.economy import evaluate_economy
from tests.test_harness_economy import ATTEMPT, DOCS, LINT, PROPOSED_XML, Doc, Refusing, both, codes, deltas, example, metrics, put, report, row, suite
from tests.test_harness_economy_evidence import OTHER, SECOND, run_of, standing

OK, BAD, STOP = "success", "failure", "cancelled"
TESTS = "proposed.attempts.1.jobs.0."
RERUN = both(put(TESTS + "start_ms", 6000), put(TESTS + "end_ms", 7000))
ALL_VALID = [2000, -3000, 2000, -3000]
Change = Callable[[Doc], Any]


def attempts(doc: Doc, side: str = "proposed") -> list[Doc]:
    found: list[Doc] = doc[side]["attempts"]
    return found


def retry(jobs: Any, **fields: Any) -> Change:
    """Append a second attempt of the first run with exactly ``jobs``."""
    def change(doc: Doc) -> None:
        extra = {**copy.deepcopy(attempts(doc)[0]), **SECOND, "jobs": jobs, **fields}
        attempts(doc).append({key: value for key, value in extra.items() if value != "absent"})
    return change


def lint(**fields: Any) -> Doc:
    return {"id": "n", "name": "lint", "outcome": "failed", "start_ms": 6000, "end_ms": 7000, **fields}


class TestRetainedCopies(Refusing):
    """Adding or removing a verbatim copy of an earlier job changes nothing that a report decides, charges or compares."""

    GREEN = {"tests": (100, 0, 2000, OK), "lint": (101, 0, 2000, OK)}
    RED = {"tests": (100, 0, 2000, OK), "lint": (101, 0, 2000, BAD)}

    def unmoved(self, side: str, change: Change, which: tuple[str, ...] = ("tests", "lint")) -> Doc:
        """The report of ``change``, the same with every selection of round 1's jobs copied into every later round; with
        all of them also when no job states its round and the attempts are listed backwards."""
        plain = report(change=change)
        for count in range(1, len(which) + 1):
            for names in itertools.combinations(which, count):
                for silent, flip in ((False, False), (True, True)) if count == len(which) else ((False, False),):
                    def copied(doc: Doc, names: tuple[str, ...] = names, silent: bool = silent, flip: bool = flip) -> None:
                        change(doc)
                        first, *later = attempts(doc, side)
                        for attempt in later:
                            attempt["jobs"] += [copy.deepcopy(job) for job in first["jobs"] if job["name"] in names]
                        for job in (job for a in attempts(doc, side) for job in a["jobs"] if silent):
                            job.pop("run_attempt", None)
                        if flip:
                            attempts(doc, side).reverse()
                    self.assertEqual(standing(report(change=copied)), standing(plain), (side, names, silent, json.dumps(example(change=change)["proposed"]["attempts"])[:900]))
        return plain

    def rounds(self, side: str, *own: Doc, **second: Any) -> Change:
        """A run of the rounds ``own``; ``second`` updates round 2, where "absent" removes a field."""
        def change(doc: Doc) -> None:
            run_of(*own, side=side)(doc)
            attempts(doc, side)[1].update(copy.deepcopy(second))
            for key in [key for key, value in second.items() if value == "absent"]:
                del attempts(doc, side)[1][key]
        return change

    def test_a_retry_without_a_result_of_its_own(self) -> None:
        empty: Doc = {"jobs": [], "triggered_ms": 2000, "start_ms": 2000, "completed_ms": 3000}
        for side in ("baseline", "proposed"):
            for outcome in ("absent", "passed", "failed"):
                found = self.unmoved(side, self.rounds(side, self.GREEN, {"lint": (201, 2000, 3000, OK)}, **empty, outcome=outcome))
                self.assertEqual(({o[side] for o in found["obligations"]}, deltas(found)), ({"unknown"}, [None] * 4), (side, outcome))
                self.assertIn("result_not_reported", codes(found, side))
            found = self.unmoved(side, self.rounds(side, self.GREEN, {"lint": (201, 2000, 3000, OK)}, **empty, outcome="cancelled"))
            self.assertEqual({o[side] for o in found["obligations"]}, {"passed"})

    def test_an_unmeasured_round_stays_unmeasured(self) -> None:
        empty: Doc = {"jobs": [], "triggered_ms": 2000, "start_ms": 2000, "completed_ms": 3000}
        last = {"tests": (301, 3000, 4000, OK), "lint": (302, 3000, 4000, OK)}
        for outcome in ("cancelled", "failed", "passed"):
            found = self.unmoved("proposed", self.rounds("proposed", self.GREEN, {"lint": (201, 2000, 3000, OK)}, last, **empty, outcome=outcome))
            self.assertEqual([a["runner_ms"] for a in found["attempts"][1:]], [4000, None, 2000])
            self.assertEqual((metrics(found, "recurring")[1], metrics(found, "delivery")[1:5:3]), (2000, (None, 4000)))
            self.assertIsNone(found["delivery"]["runner_ms"]["delta"])

    def test_a_cancelled_round_keeps_the_delivery_comparison(self) -> None:
        for name in ("lint", "tests"):
            found = self.unmoved("proposed", self.rounds("proposed", self.GREEN, {name: (202, 2000, 3000, STOP)}, outcome="cancelled",
                                                         start_ms=2000, completed_ms=3000))
            self.assertEqual(([a["runner_ms"] for a in found["attempts"][1:]], deltas(found)[2:]), ([4000, 1000], [-5000, -6000]))

    def test_a_job_of_unknown_context_binds_no_attempt_that_holds_it(self) -> None:
        for second, protection in (({"lint": (201, 2000, 4000, OK), "tests": (200, 2000, 4000, OK)}, "intact"), ({"lint": (201, 2000, 4000, BAD)}, "failed")):
            clean = self.rounds("proposed", self.RED, second)
            found = self.unmoved("proposed", clean, ("tests",))
            self.assertEqual((found["protection"], found["attempts"][-1]["runner_ms"]), (protection, 2000 * len(second)))
            for odd in ({"repository": None}, {"head_sha": None}, {"change": None}, {"inputs": None}, {"runner_profile": None}, {"base_sha": None},
                        {"policy_version": None}, {"trigger": None}, {"scope": None}, {"head_sha": OTHER}, {"head_sha": "bad"},
                        {"inputs": {"plan": "other"}}, {"scope": "push"}, {"change": 7}):
                stained = both(clean, lambda d, odd=odd: attempts(d)[0]["jobs"][0].update(odd))
                self.assertIn(self.refused(stained)["attempts"][-1]["runner_ms"], (2000 * len(second),), odd)
                copied = both(stained, lambda d: attempts(d)[1]["jobs"].append(copy.deepcopy(attempts(d)[0]["jobs"][0])))
                self.assertFalse(any(a["credited"] for a in self.refused(copied)["attempts"][1:]), odd)

    def test_a_reference_to_an_unknown_run_or_round_has_no_origin(self) -> None:
        history = run_of(self.RED, {"lint": (201, 2000, 4000, OK), "tests": (200, 2000, 4000, OK)}, listed={1: ("tests@1",)})
        self.assertEqual(deltas(report(change=history))[0], -6000)
        for field, value in itertools.product(("run_id", "run_attempt"), ("unknown", "bad", 0, None, 4478, 3)):
            for places in (((0, 0), (1, 2)), ((1, 2),), ((0, 0),)):
                self.refused(both(history, *(put(f"proposed.attempts.{at}.jobs.{job}.{field}", value) for at, job in places)))

    def test_a_disputed_parent_keeps_its_results_and_cost(self) -> None:
        for first, second in (("unknown", "passed"), ("failed", "passed"), ("failed", "unknown"), ("passed", "unknown"), ("passed", "failed")):
            own = self.RED if first == "unknown" else self.GREEN
            told = both(self.rounds("proposed", own, {"lint": (201, 2000, 4000, OK)}, outcome=second), put(ATTEMPT + "outcome", first))
            found = self.unmoved("proposed", told, ("tests",))
            self.assertEqual((row(found, "unit-tests")["proposed"], found["protection"], deltas(found)),
                             ("passed", "insufficient_evidence", [None] * 4), (first, second))
        self.assertEqual(self.unmoved("proposed", self.rounds("proposed", self.RED, {"lint": (201, 2000, 4000, OK)}))["protection"], "intact")

    def test_random_histories(self) -> None:
        rng, intact = random.Random(801), 0
        for _ in range(15):
            own, now = [], 0
            for index in range(3):
                names = ("tests", "lint") if index == 0 else rng.choice((("tests",), ("lint",), ("tests", "lint")))
                own.append({name: (index * 10 + at, now, now + 1000, rng.choice((OK, OK, BAD, STOP))) for at, name in enumerate(names, 100)})
                now += 1000
            field, value = rng.choice((("outcome", "cancelled"), ("outcome", "unknown"), ("jobs", []), ("head_sha", OTHER), ("context", None),
                                       ("change", None), ("trigger", None), ("runner_id", "host"), ("completed_ms", now)))
            at = rng.randrange(3)
            found = self.unmoved("proposed", both(run_of(*own), put(f"proposed.attempts.{at}.{field}", copy.copy(value))), ("tests",))
            intact += found["protection"] == "intact"
        self.assertGreater(intact, 2)

    def test_a_job_two_runs_claim_disputes_only_the_round_that_ran_it(self) -> None:
        last = {"tests": (200, 2000, 4000, OK), "lint": (201, 2000, 4000, OK)}
        for claim in (lambda d: attempts(d, "baseline")[0]["jobs"][0].update(id=100),
                      lambda d: attempts(d).append({**copy.deepcopy(attempts(d)[0]), "run_id": 9, "receipt_id": "9", "scope": "push", "attempt": 1, "jobs": [
                          {**attempts(d)[0]["jobs"][0], "run_id": 9}]})):
            told = both(run_of(self.GREEN, last), claim)
            plain = report(change=told)
            copied = report(change=both(told, lambda d: attempts(d)[1]["jobs"].append(copy.deepcopy(attempts(d)[0]["jobs"][0]))))
            self.assertEqual(standing(copied), standing(plain))
            self.assertEqual({o["proposed"] for o in copied["obligations"]}, {"passed"})

    def test_a_retained_job_vouches_for_no_fresh_one(self) -> None:
        side = DOCS["normal"]["proposed"]
        stated = {key: side[key] for key in ("head_sha", "base_sha", "policy_version", "inputs", "runner_profile")}

        def change(copied: bool, **own: Any) -> Change:
            def apply(doc: Doc) -> None:
                first = attempts(doc)[0]
                first["outcome"] = first["jobs"][1]["outcome"] = "failed"
                first["jobs"][0].update(run_attempt=1, **stated)
                retry([*([copy.deepcopy(first["jobs"][0])] if copied else []), lint(outcome="passed", **own)], context="absent", outcome="passed")(doc)
            return apply
        for copied in (False, True):
            self.assertEqual((report(change=change(copied))["protection"], deltas(report(change=change(copied)))), ("insufficient_evidence", [None] * 4))
            self.assertEqual(report(change=change(copied, **stated))["protection"], "intact")

    def test_a_copy_that_says_otherwise_disputes_the_job(self) -> None:
        told = lambda **fields: both(retry([lint(outcome="passed")]), lambda d: attempts(d)[1]["jobs"].append(
            {**copy.deepcopy(attempts(d)[0]["jobs"][0]), "run_attempt": 1, **fields}))
        self.assertEqual(report(change=told())["protection"], "intact")
        for fields in ({"head_sha": OTHER}, {"change": 7}, {"base_sha": OTHER}, {"trigger": "push"}, {"inputs": {"plan": "other"}}):
            self.refused(told(**fields), "relisted_conflict")
        for fields in ({"outcome": "failed"}, {"start_ms": 1}, {"end_ms": 5000}, {"name": "other"}, {"shard": "2"}, {"junit_xml": suite(("A", "failed"), ("B", "passed"))},
                       {"quarantined_cases": [True]}):
            self.refused(told(**fields), "relisted_conflict")
        greener = lambda first: both(told(), put(ATTEMPT + "jobs.0.outcome", first), put(PROPOSED_XML, None), put("proposed.attempts.1.jobs.1.junit_xml", None))
        self.refused(greener("failed"), "relisted_conflict")
        self.assertNotIn("relisted_conflict", codes(self.refused(greener(None))))  # it contradicts nothing, and supplies nothing
        dated = lambda head: both(put(ATTEMPT + "workflow", "ci"), told(workflow=head))
        self.refused(dated("other.yml"), "relisted_conflict")
        self.assertEqual(report(change=dated("ci"))["protection"], "intact")


class TestOriginTimes(Refusing):
    """A job belongs to the round it states, and every time stated of it, on either clock, must fit there."""

    def history(self, ran: Optional[int], *more: Change) -> Change:
        """Round 1 tested an earlier head and lists only lint. Round 2 reruns lint and lists the tests job of round ``ran``."""
        def change(doc: Doc) -> None:
            first = attempts(doc)[0]
            tests = first["jobs"].pop(0)
            first["head_sha"] = OTHER
            retry([{**tests, "run_attempt": ran}, lint(outcome="passed")], head_sha="c" * 40)(doc)
        return both(change, *more)

    def test_a_stated_round_must_have_room_for_the_job(self) -> None:
        self.refused(self.history(None), "execution_invalid")
        utc = both(put("proposed.attempts.1.triggered_ms", None), put("proposed.attempts.1.created_at", "2026-01-01T00:00:06Z"))
        for clock in ([], [utc], [put("proposed.attempts.1.triggered_ms", 0)]):  # nor does an early trigger make room
            self.refused(self.history(1, *clock), "origin_unresolved")
            self.refused(self.history(2, *clock), "order_conflict")
        for clock in ([], [utc]):
            self.assertEqual(report(change=self.history(2, *clock, RERUN))["protection"], "intact")
        self.refused(self.history(2, put(TESTS + "start_ms", None), put(TESTS + "end_ms", 5999)), "order_conflict")
        # nor can a fresh failure be passed off as the work of a round that was already over
        late = both(retry([lint(run_attempt=1)], outcome="failed"), put(ATTEMPT + "completed_ms", 6000))
        self.refused(late, "origin_unresolved")

    def test_an_ordinal_is_bounded_before_it_is_read(self) -> None:
        for value in ("1" * 4400, "1", "\u00b2", 10**9, 0, -1, 1.0, True, [1], {}):
            self.refused(put(ATTEMPT + "jobs.0.run_attempt", value), "execution_invalid")
        self.assertEqual(deltas(report(change=put(ATTEMPT + "jobs.0.run_attempt", 1))), ALL_VALID)


class TestUnresolvedAttempts(Refusing):
    """What cannot be read, placed or attributed is neither an interruption nor a failure nor spend."""

    def test_an_unreadable_attempt_is_one_of_unknown_place(self) -> None:
        told = [report(change=lambda d, odd=odd: attempts(d).append(odd)) for odd in ({}, None, "x", 3, [])]
        for found in told:
            self.assertEqual(deltas(found), [None] * 4)
            self.assertEqual((found["protection"], found["recurring"]), (told[0]["protection"], told[0]["recurring"]))
        self.assertEqual([("attempt_unreadable" in codes(found)) for found in told], [False, True, True, True, True])

    def test_only_work_that_never_ran_is_an_interruption(self) -> None:
        self.refused(retry([lint(outcome="not_run")], outcome="not_run"), "execution_conflict")
        for times in ({"end_ms": None}, {"start_ms": None}):
            self.refused(retry([lint(outcome="not_run", **times)]), "execution_conflict")
        idle: Doc = {"outcome": "not_run", "start_ms": None, "end_ms": None}
        for found in (retry([lint(**idle)], outcome="not_run"), retry([lint(outcome="cancelled")], outcome="cancelled")):
            self.assertEqual(report(change=found)["protection"], "intact")
        stub = {"id": "n", "name": "lint"}
        for outcome, times in (("absent", {"start_ms": 6000}), ("passed", {}), ("absent", {"completed_ms": 7000})):
            self.refused(retry([stub], outcome=outcome, **times))
            self.refused(retry([{**stub, "name": "other"}], outcome=outcome, **times), "result_not_reported")
        self.refused(retry([stub, {**stub, "id": "x", "name": "extra", "outcome": "passed", "start_ms": 6000}], outcome="absent"), "result_not_reported")
        for fields in ({"outcome": "cancelled", "start_ms": 6000}, {"outcome": "absent"}):
            self.assertEqual(report(change=retry([stub], **fields))["protection"], "intact")

    def test_no_doubtful_head_makes_a_failure_or_a_charge(self) -> None:
        sure = retry([lint()], outcome="failed", head_sha="c" * 40)
        known = report(change=sure)
        self.assertEqual((known["protection"], metrics(known, "delivery")[1], known["history"][1]["failed"]), ("failed", 13000, 1))
        for change, code in (*((retry([lint()], outcome="failed", head_sha=head), "unbound_failure") for head in (None, "bad", ["c" * 40], 7)),
                             (retry([lint(head_sha="bad")], outcome="failed"), "unbound_failure"),
                             (retry([lint(head_sha=OTHER)], outcome="failed", head_sha="c" * 40), "mixed_executions"),
                             (retry([lint(head_sha="c" * 40)], outcome="failed", head_sha=OTHER), "mixed_executions")):
            found = self.refused(change, code)
            history = found["history"][1]
            self.assertEqual((history["failed"], history["final_outcome"], found["attempts"][-1]["runner_ms"]), (0, "unknown", None))
            self.assertEqual((metrics(found, "delivery")[1], found["delivery"]["runner_ms"]["partial"]["proposed"]), (None, 12000))
        clash = self.refused(both(sure, lambda d: attempts(d).append({**attempts(d)[1], "head_sha": "bad"})), "head_sha_invalid")
        self.assertEqual((clash["history"][1]["failed"], metrics(clash, "delivery")[1], clash["delivery"]["runner_ms"]["partial"]["proposed"]), (1, None, 13000))

    def test_the_past_of_one_job_is_not_that_of_its_siblings(self) -> None:
        extra = lint(id="x", name="extra", outcome="passed", head_sha=OTHER)
        found = self.refused(retry([extra, lint()], outcome="failed"), "mixed_executions")
        self.assertFalse(found["attempts"][-1]["history_only"])
        self.refused(retry([extra, lint(head_sha=OTHER)], outcome="failed"), "mixed_executions")  # the attempt itself says otherwise
        self.assertEqual(report(change=retry([{**extra, "head_sha": "c" * 40}, lint()], outcome="failed"))["protection"], "failed")
        past = report(change=retry([extra, lint(head_sha=OTHER)], outcome="failed", head_sha=OTHER))
        self.assertEqual((past["protection"], past["attempts"][-1]["history_only"]), ("intact", True))

    def test_only_failed_cases_are_said_to_have_failed(self) -> None:
        found = report(change=put(PROPOSED_XML, suite(("A", "failed"), ("B", "skipped"))))
        self.assertEqual((found["protection"], found["cause"]), ("failed", "Owed checks failed: unit-tests (Suite.A)."))


class TestMixedWrappers(Refusing):
    """Pull request work inside a local receipt is evidence of nothing; the same work as an attempt of its own is."""

    def beside(self, job: Optional[Doc] = None, apart: bool = False, **wrapper: Any) -> Change:
        """A local receipt with one pull request job beside it, or that job in a run of its own."""
        def change(doc: Doc) -> None:
            doc["proposed"]["coverage"]["local"] = "complete"
            local = {"attempt": 2, "scope": "handoff", "trigger": "manual", "receipt_id": "local", "context": "side", "triggered_ms": 6000, "completed_ms": 7000,
                     "receipt": {"status": "passed", "hook_results": [{"name": "check", "ok": True}]}, **wrapper}
            own = {**lint(scope="pr", trigger="pull_request"), **(job or {})}
            attempts(doc).append({**local, **({} if apart else {"jobs": [own]})})
            if apart:
                attempts(doc).append({**local, "scope": "pr", "receipt_id": "pr", "trigger": "pull_request", "outcome": own["outcome"], "jobs": [own]})
                attempts(doc)[-1].pop("receipt")
        return change

    def history(self, found: Doc) -> dict[str, tuple[Any, ...]]:
        return {h["scope"]: (h["failed"], h["final_outcome"]) for h in found["history"] if h["side"] == "proposed"}

    def test_no_nested_job_is_recovered(self) -> None:
        named = both(*(put(path, "ci") for path in ("policy.obligations.1.workflow", "baseline.attempts.0.workflow", ATTEMPT + "workflow")))
        receipts = ({}, {"pr_number": 7}, {"repo": "other/repo"}, {"pr_number": 42}, {"head_sha": OTHER})
        jobs = ({}, {"outcome": "passed"}, {"name": "extra"}, {"scope": None}, {"scope": "odd"}, {"change": 42}, {"change": None}, {"change": 7}, {"repo": None},
                {"head_sha": None}, {"head_sha": OTHER}, {"workflow": "ci"}, {"workflow": None})
        wrappers: tuple[Doc, ...] = ({"trigger": None}, {"workflow": "local"})
        for own, receipt, wrapper in (*itertools.product(jobs, receipts, ({},)), *itertools.product(jobs[:2], receipts[:2], wrappers)):
            told = self.beside(own, receipt={"status": "passed", "hook_results": [{"name": "check", "ok": True}], **receipt}, **wrapper)
            found = self.refused(both(named, told), "mixed_executions")
            self.assertEqual(self.history(found), {"handoff": (0, "unknown"), "pr": (0, "passed")}, (own, receipt, wrapper))
            self.assertEqual((found["attempts"][-1]["jobs"], found["attempts"][-1]["runner_ms"]), ([], None))
        for own in ("trigger", "workflow"):  # a binding the job leaves out is not that of the local work either
            self.refused(both(named, self.beside(), lambda d, own=own: attempts(d)[1]["jobs"][0].pop(own, None)), "mixed_executions")

    def test_a_run_of_its_own_answers_for_itself(self) -> None:
        red = report(change=self.beside(apart=True))
        self.assertEqual((red["protection"], self.history(red)), ("failed", {"handoff": (0, "passed"), "pr": (1, "failed")}))
        green = report(change=self.beside({"outcome": "passed"}, apart=True))
        self.assertEqual((green["protection"], self.history(green)), ("intact", {"handoff": (0, "passed"), "pr": (0, "passed")}))
        other = report(change=self.beside({"name": "extra"}, apart=True))
        self.assertEqual((other["protection"], deltas(other)[2:]), ("intact", [None, None]))  # its scope still ended in a failure


class TestWorkIdentity(Refusing):
    """Jobs of one name in different workflows or events are different work; a branch name is never shown."""

    def twice(self, field: str, second: str, ends: tuple[Optional[int], int], name: str = "lint") -> Change:
        """Both sides run ``lint``; a separate run on the proposal, and on the baseline if it ``ends``, runs an optional one."""
        def change(doc: Doc) -> None:
            checks = doc["policy"]["obligations"]
            if field == "workflow":
                checks[1]["workflow"] = attempts(doc)[0]["workflow"] = attempts(doc, "baseline")[0]["workflow"] = "one"
            checks.append({**checks[1], "id": "opt", "required": False, "job": name, field: second})
            for side, end in zip(("baseline", "proposed"), ends, strict=True):
                if end is not None:
                    attempts(doc, side).append({"attempt": 1, "scope": "pr", "trigger": "pull_request", "context": "side", "receipt_id": f"x-{side}", "triggered_ms": 0,
                                                "jobs": [{"name": name, "id": f"x-{side}", "start_ms": 0, "end_ms": end, "outcome": "passed"}], field: second})
        return change

    def test_the_same_name_elsewhere_is_other_work(self) -> None:
        for field, second in (("workflow", "two"), ("trigger", "merge_group")):
            for name in ("lint", "extra"):
                found = report(change=both(self.twice(field, second, (1000, 10000), name), put(ATTEMPT + "jobs.0.end_ms", 2000)))
                for view in ("recurring", "delivery"):
                    self.assertEqual(metrics(found, view)[:3], (11000, 18000, 7000), (field, name))
                    self.assertIn(("opt", 10000), [(c["contributor"], c["runner_ms"]) for c in found["contributors"] if (c["view"], c["side"]) == (view, "proposed")])
                extra = report(change=self.twice(field, second, (None, 10000), name))
                self.assertEqual((deltas(extra), metrics(extra, "recurring")[1]), ([None] * 4, 22000))
                self.assertIn("owed_work_changed", codes(extra, None))

    def test_a_whole_rerun_replaces_the_run_before_it(self) -> None:
        def change(doc: Doc) -> None:
            attempts(doc)[0]["workflow"] = "ci"
            attempts(doc)[0]["jobs"].append({"id": "e", "name": "extra", "outcome": "failed", "start_ms": 0, "end_ms": 500})
            tests = {**attempts(doc)[0]["jobs"][0], "id": "t2", "start_ms": 6000, "end_ms": 8000}
            retry([tests, lint(outcome="passed"), lint(id="e2", name="extra", outcome="passed")], workflow="absent")(doc)
        self.assertEqual(metrics(report(change=change), "recurring")[1], 2000 + 1000 + 1000)

    def test_no_change_named_by_a_branch_is_shown(self) -> None:
        name = "customer-rollout"
        for field in ("change", "pr_number", "branch"):
            for path in ("proposed.attempts.0.", LINT, "baseline.attempts.0.receipt."):
                def change(doc: Doc, field: str = field, path: str = path) -> None:
                    doc["change"] = "topic"
                    attempts(doc, "baseline")[0]["receipt"] = {}
                    put(path + field, name)(doc)
                    for side in ("baseline", "proposed"):
                        attempts(doc, side)[0]["receipt_id"] = f"run-{name}-{side}"
                    doc["policy"]["obligations"][1]["id"] = doc["workstream"] = name
                self.assertNotIn(name, json.dumps(report(change=change)), (field, path))
        plain = report(change=both(put(ATTEMPT + "change", 77), put(ATTEMPT + "receipt_id", "run-77")))
        self.assertEqual(plain["attempts"][-1]["receipt"], "run-77")


class TestReviewedWitnesses(Refusing):
    """Every history that once earned or lost credit through a guess, as it was reported: refused where it leaves something
    out, with the result it deserves once it is told in full."""

    def raw(self, change: Change, name: str = "normal") -> Doc:
        return evaluate_economy(example(name, change))

    def guess(self, change: Change, name: str = "normal") -> Doc:
        found = self.raw(change, name)
        self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4))
        self.assertFalse(any(found[view][metric]["valid"] for view in ("recurring", "delivery") for metric in ("runner_ms", "elapsed_ms")))
        return found

    def told(self, *own: Doc, listed: Optional[dict[int, tuple[str, ...]]] = None, side: str = "proposed", **second: Any) -> Change:
        """A numbered run whose later rounds also state when they began and ended; "absent" removes a field of round 2."""
        def change(doc: Doc) -> None:
            run_of(*own, listed=listed, side=side)(doc)
            two = attempts(doc, side)[1]
            two.update(second)
            for key in [key for key, value in second.items() if value == "absent"]:
                del two[key]
        return change

    GREEN = {"tests": (100, 0, 2000, OK), "lint": (101, 0, 2000, OK)}
    RED = {"tests": (100, 0, 2000, OK), "lint": (101, 0, 2000, BAD)}
    FULL = {"tests": (200, 2000, 4000, OK), "lint": (201, 2000, 4000, OK)}
    LINT = {"lint": (201, 2000, 4000, OK)}

    def test_a_retry_without_its_round_is_no_copy_of_the_first(self) -> None:
        for side, listed, outcome in itertools.product(("baseline", "proposed"), ([], ["tests"], ["lint"], ["tests", "lint"]), ("passed", "cancelled", "absent")):
            whole = self.told(self.GREEN, self.LINT, side=side, jobs=[], outcome=outcome, start_ms=2000, completed_ms=3000)
            listing = lambda d, side=side, listed=listed: attempts(d, side)[1].update(
                jobs=[copy.deepcopy(j) for j in attempts(d, side)[0]["jobs"] if j["name"] in listed])
            lost = lambda d, side=side: attempts(d, side)[1].pop("run_attempt")
            for more in ([], [lambda d, side=side: attempts(d, side).reverse()]):
                found = self.guess(both(whole, listing, lost, *more))
                self.assertEqual(len([a for a in found["attempts"] if a["side"] == side]), 2)
                self.assertIn("run_unnumbered", codes(found, side))
            identified = self.raw(both(whole, listing))
            self.assertEqual({o[side] for o in identified["obligations"]}, {"passed" if outcome == "cancelled" else "unknown"}, (side, listed, outcome))
            self.assertEqual(deltas(identified)[0] is None, outcome != "cancelled")
        self.assertEqual(self.raw(self.told(self.GREEN, self.FULL))["protection"], "intact")

    def test_an_unusable_old_claim_is_refused_with_or_without_its_copy(self) -> None:
        for bad, copied, omitted in itertools.product(({"run_attempt": "bad"}, {"run_attempt": 0}, {"run_attempt": "unknown"}, {"run_id": "unknown"}, {"run_id": 9}),
                                                      (False, True), (False, True)):
            for last in (self.FULL, {"lint": (201, 2000, 4000, BAD)}):
                def change(doc: Doc, bad: Doc = bad, copied: bool = copied, omitted: bool = omitted, last: Doc = last) -> None:
                    self.told(self.RED, last)(doc)
                    attempts(doc)[0]["jobs"][0].update(bad)
                    if copied:
                        attempts(doc)[1]["jobs"].append(copy.deepcopy(attempts(doc)[0]["jobs"][0]))
                    if copied and omitted:
                        attempts(doc)[1]["jobs"][-1].pop("run_attempt")
                self.guess(change)
        for listed in ({}, {1: ("tests@1",)}):
            clean, red = self.raw(self.told(self.RED, self.FULL, listed=listed)), self.raw(self.told(self.RED, {"lint": (201, 2000, 4000, BAD)}, listed=listed))
            self.assertEqual((clean["protection"], deltas(clean)[:2], red["protection"]), ("intact", [-6000, -7000], "failed"))
            self.assertEqual(([a["runner_ms"] for a in clean["attempts"][1:]], metrics(clean, "delivery")[1]), ([4000, 4000], 8000))

    def test_sessions_without_numbers_stay_apart(self) -> None:
        def bare(*fields: str) -> Change:
            return lambda d: [holder.pop(field, None) for a in attempts(d) for holder in (a, *a["jobs"]) for field in fields]
        for listed in ({}, {1: ("tests@1",)}):
            for fields in (("attempt", "run_attempt"), ("run_id",), ("run_attempt",), ("run_id", "run_attempt"), ("attempt",)):
                found = self.guess(both(self.told(self.RED, self.LINT, listed=listed), bare(*fields)))
                self.assertEqual((len(found["attempts"]), metrics(found, "recurring")[1]), (3, None), fields)
        plain, copied = (self.raw(self.told(self.RED, self.LINT, listed=listed)) for listed in ({}, {1: ("tests@1",)}))
        self.assertEqual((standing(copied), plain["protection"], metrics(plain, "recurring")[1:5:3]), (standing(plain), "intact", (None, None)))

    def test_an_untold_event_neither_proves_nor_supplies(self) -> None:
        copied = self.told(self.RED, self.LINT, listed={1: ("tests@1",)})
        for value in (None, "unknown", 7, ""):
            for path in ("proposed.attempts.1.jobs.1.", "proposed.attempts.0.jobs.0.", "proposed.attempts.0.", "proposed.attempts.1."):
                self.guess(both(copied, put(path + "trigger", value)))
            self.guess(both(copied, put(PROPOSED_XML, None), put("proposed.attempts.1.jobs.1.trigger", value)))
            for more in ([], [put(ATTEMPT + "trigger", value)], [put(ATTEMPT + "trigger", "push")]):
                self.guess(both(put("policy.obligations.0.trigger", value), put("policy.obligations.1.trigger", value), *more))
        self.assertEqual(self.raw(both(copied, put("proposed.attempts.1.jobs.1.trigger", "pull_request")))["protection"], "intact")

    def test_time_beside_the_plan_is_not_its_feedback(self) -> None:
        slower = lambda d: [attempts(d, side)[0]["jobs"][0].update(start_ms=0, end_ms=end) or attempts(d, side)[0].update(triggered_ms=0)
                            for side, end in (("baseline", 1000), ("proposed", 2000))]
        extra = {"id": "x", "name": "extra", "start_ms": 0, "end_ms": 8000, "outcome": "passed"}
        for scope in ("pr", None, "odd"):
            self.guess(both(slower, lambda d, s=scope: attempts(d, "baseline")[0]["jobs"].append({**extra, "scope": s})), "command-only")
        apart = lambda d: attempts(d, "baseline").append({"attempt": 1, "scope": "pr", "trigger": "pull_request", "receipt_id": "x", "context": "side", "triggered_ms": 0,
                                                          "run_id": 9, "run_attempt": 1, "jobs": [{**extra, "run_id": 9, "run_attempt": 1}]})
        numbers = lambda d: [h.update(run_id=8, run_attempt=1) for a in attempts(d, "baseline")[:1] for h in (a, *a["jobs"])]
        self.assertEqual(deltas(self.raw(both(slower, numbers, apart), "command-only"))[:2], [1000, 1000])

    def test_any_sign_of_execution_contradicts_not_run(self) -> None:
        idle: Doc = {"outcome": "not_run", "jobs": [{"id": 201, "name": "lint", "run_id": 4477, "run_attempt": 2, "outcome": "not_run"}]}
        signs: tuple[Doc, ...] = ({"execution_ms": 1000}, {"duration_s": 2}, {"start_ms": 2000}, {"end_ms": 3000}, {"started_at": "2026-01-01T00:00:00Z"},
                                  {"completed_at": "2026-01-01T00:00:00Z"}, {"junit_xml": suite(("A", "passed"))})
        for whole, more in itertools.product(("not_run", "cancelled"), ({}, *signs)):
            job = {**idle["jobs"][0], **more}
            found = self.raw(self.told(self.GREEN, self.LINT, outcome=whole, jobs=[job]))
            self.assertEqual(found["protection"], "insufficient_evidence" if more else "intact", (whole, more))
            stopped = self.raw(self.told(self.GREEN, self.LINT, outcome="cancelled", jobs=[{**job, "outcome": "cancelled"}]))
            self.assertEqual(stopped["protection"], "intact", more)
        for zero in ({"start_ms": 0}, {"end_ms": 0}):  # a time of zero is a time
            first = self.raw(lambda d, z=zero: [job.update({"outcome": "not_run", "start_ms": None, "end_ms": None, "junit_xml": None, **z}) for job in attempts(d)[0]["jobs"]])
            self.assertIn("execution_conflict", codes(first))
        for more in ({"execution_ms": 0}, {"duration_s": 0}):
            self.assertEqual(self.raw(self.told(self.GREEN, self.LINT, outcome="not_run", jobs=[{**idle["jobs"][0], **more}]))["protection"], "intact", more)
        hook = lambda **row: lambda d: attempts(d)[0].update(jobs=[], receipt={"status": "pass", "hook_results": [{"name": "check", "ok": None, "outcome": "not_run", **row}]})
        self.assertIn("execution_conflict", codes(self.guess(hook(duration_s=2), "command-only")))
        self.assertNotIn("execution_conflict", codes(self.guess(hook(), "command-only")))

    def test_an_early_trigger_never_reaches_into_the_round_before(self) -> None:
        def change(doc: Doc, trigger: int = 0) -> None:
            self.told(self.RED, self.FULL)(doc)
            one, two = attempts(doc)
            one.update(head_sha=OTHER, completed_ms=2000)
            for job in one["jobs"]:
                job["head_sha"] = OTHER
            two["triggered_ms"] = trigger
        self.assertIn("order_conflict", codes(self.guess(change)))
        self.guess(both(change, put("proposed.attempts.1.jobs.0.start_ms", 500), put("proposed.attempts.1.jobs.0.end_ms", 1000)))
        self.assertEqual(self.raw(lambda d: change(d, 2000))["protection"], "intact")

    def test_a_round_without_its_run_leaves_the_history_open(self) -> None:
        last = {"tests": (301, 3000, 4000, OK), "lint": (302, 3000, 4000, OK)}
        for side, name, fresh in itertools.product(("baseline", "proposed"), ("tests", "lint"), (True, False)):
            for listed in ({}, {1: (f"{name}@1",)}):
                whole = self.told(self.GREEN, {"lint": (202, 2000, 3000, STOP)}, last, listed=listed, side=side, outcome="cancelled", start_ms=2000, completed_ms=3000)
                kept = lambda d, side=side, fresh=fresh: None if fresh else attempts(d, side)[1]["jobs"].pop(0)
                lost = lambda d, side=side: [h.pop("run_id") for h in (attempts(d, side)[1], *attempts(d, side)[1]["jobs"]) if h.get("run_attempt") == 2]
                self.guess(both(whole, kept, lost))
                found = self.raw(both(whole, kept))
                self.assertEqual((found["protection"], next(h["retries"] for h in found["history"] if h["side"] == side)), ("intact", 2))
                self.assertEqual(found["delivery"]["runner_ms"][side], 7000 if fresh else None)


class TestLostClaims(Refusing):
    """One valid history of each side: told in another order it stays the same; one claim of it corrupted, it compares nothing."""

    ROUNDS = ({"tests": (100, 0, 2000, OK), "lint": (101, 0, 2000, BAD)}, {"lint": (201, 2000, 4000, OK)})
    OTHERS: Doc = {"repository": "o/p", "repo": "o/p", "change": 9, "pr_number": 9, "head_sha": OTHER, "base_sha": OTHER, "journey_base_sha": OTHER,
                   "trigger": "push", "workflow": "other", "scope": "push", "run_id": 5, "run_attempt": 9}

    def history(self, side: str, listed: bool = True) -> Doc:
        doc = example(change=run_of(*self.ROUNDS, listed={1: ("tests@1",)} if listed else None, side=side))
        for attempt in attempts(doc, side):
            attempt["workflow"] = "ci"
        return doc

    def test_order_copies_and_pointers_change_nothing(self) -> None:
        for side in ("baseline", "proposed"):
            plain = evaluate_economy(self.history(side, listed=False))
            self.assertEqual((plain["protection"], metrics(plain, "delivery")[side == "proposed"]), ("intact", 6000))
            for flip, twice, again_ in itertools.product((False, True), repeat=3):
                doc = self.history(side)
                rows = attempts(doc, side)
                rows += copy.deepcopy(rows) if twice else []
                for attempt in rows:
                    attempt["jobs"] = [*attempt["jobs"], *(copy.deepcopy(attempt["jobs"]) if again_ else [])][::-1 if flip else 1]
                rows[:] = rows[::-1 if flip else 1]
                self.assertEqual(standing(evaluate_economy(doc)), standing(plain), (side, flip, twice, again_))

    def test_no_corrupted_claim_leaves_a_saving(self) -> None:
        for side, at, job, field in itertools.product(("baseline", "proposed"), (0, 1), (None, 0, 1), self.OTHERS):
            for value in (None, "unknown", "", 1.5, self.OTHERS[field]):
                doc = self.history(side)
                attempt = attempts(doc, side)[at]
                (attempt if job is None else attempt["jobs"][job])[field] = value
                found, case = evaluate_economy(doc), (side, at, job, field, value)
                self.assertEqual(deltas(found), [None] * 4, case)
                if value != OTHER or job is not None or field == "head_sha":  # a whole attempt on another base just is no evidence
                    self.assertEqual(found["protection"], "insufficient_evidence", case)

    def test_no_lost_result_or_time_leaves_what_it_proved(self) -> None:
        for side, at, job in (("baseline", 0, 0), ("baseline", 1, 0), ("proposed", 0, 0), ("proposed", 1, 0)):
            for field in ("conclusion", "start_ms", "end_ms"):
                doc = self.history(side)
                attempts(doc, side)[at]["jobs"][job][field] = None
                found = evaluate_economy(doc)
                self.assertEqual([found[view]["runner_ms"]["delta"] for view in ("recurring", "delivery")], [None, None], (side, at, field))


class TestPrivateBranches(Refusing):
    def test_no_reference_field_shows_a_branch(self) -> None:
        def local(receipt: Any, change: Any = "customer-rollout") -> Callable[[Doc], None]:
            def apply(doc: Doc) -> None:
                doc["change"] = change
                first = doc["proposed"]["attempts"][0]
                del first["jobs"]
                first.update(receipt_id=receipt, receipt={"status": "pass", "target_mode": "local", "branch": "customer-rollout",
                                                          "hook_results": [{"name": "check", "ok": True}]})
            return apply
        for change, protection in (("customer-rollout", "intact"), (42, "insufficient_evidence")):
            for receipt, shown in (("customer-rollout", "receipt#1"), ("run-customer-rollout-2", "receipt#1"), ("mv-17", "mv-17")):
                found = report("command-only", local(receipt, change))
                self.assertEqual((found["protection"], found["attempts"][-1]["receipt"]), (protection, shown))
                self.assertNotIn("customer-rollout", json.dumps(found))
        named = both(*(put(path, "customer-rollout") for path in ("change", "workstream", "unit", "policy.version", "policy.obligations.1.id",
                                                                  "baseline.policy_version", "proposed.policy_version", "proposed.runner_profile",
                                                                  "baseline.runner_profile", "policy.obligations.1.stage")))
        found = report(change=named)
        self.assertEqual(deltas(found), [2000, -3000, 2000, -3000])
        self.assertNotIn("customer-rollout", json.dumps(found))


class TestClaimsOfTheWhole(Refusing):
    """The input, its sides and every identity in it are held to one rule: what is stated must be usable and agree."""

    def test_an_input_selects_one_usable_change(self) -> None:
        for path, value, code in (("change", "unknown", "change_unverified"), ("change", "0", "change_invalid"), ("change", "-7", "change_invalid"), ("repo", None, "repository_unverified"),
                                  ("repo", "elsewhere/project", "repository_conflict"), ("pr_number", 7, "change_conflict"), ("pr_number", None, "change_unverified"),
                                  ("pr_number", 0, "change_invalid"), ("pr_number", "42", "change_invalid")):
            found = report(change=put(path, value))
            self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), (path, value))
            self.assertIn(code, codes(found, None))
            self.assertEqual(found["comparison"]["change"], "[withheld]" if code.startswith("change_") else "42")
        for usable in (put("change", "topic"), put("change", "42"), both(put("repo", "example/project"), put("pr_number", 42))):
            self.assertEqual(deltas(report(change=usable)), ALL_VALID)

    def test_a_side_states_the_context_its_attempts_refer_to(self) -> None:
        odd = (("repository", "elsewhere/project", None, "repository"), ("repo", "elsewhere/project", None, "repository"), ("change", 99, None, "change"), ("pr_number", 43, None, "change"),
               ("trigger", "push", None, "trigger"), ("workflow", 7, None, "workflow"), ("scope", "push", "odd", "scope"), ("journey_base_sha", OTHER, None, "base_sha"),
               ("base_sha", None, None, "base_sha"), ("head_sha", None, None, "head_sha"))
        for side, (field, *values, name) in itertools.product(("baseline", "proposed"), odd):
            for value in values:
                found = report(change=put(f"{side}.{field}", value))
                self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), (side, field, value))
                self.assertTrue(any(code.startswith(name) for code in codes(found, side)), (side, field, value))
        agreed = both(*(put(f"{side}.{field}", value) for side in ("baseline", "proposed") for field, value in (
            ("repo", "example/project"), ("pr_number", 42), ("trigger", "pull_request"), ("workflow", "ci"), ("scope", "pr"))))
        self.assertEqual(deltas(report(change=agreed)), ALL_VALID)
        self.assertEqual(deltas(report(change=both(agreed, put("proposed.workflow", "qa")))), [None, None, 2000, -3000])  # what an attempt leaves out is that of its side

    def test_an_identity_that_is_not_known_is_none_left_out(self) -> None:
        numbers = run_of({"tests": (100, 0, 2000, BAD), "lint": (101, 0, 2000, OK)}, {"tests": (200, 2000, 4000, OK)}, listed={1: ("lint@1",)})
        for at, job, field, value in itertools.product((0, 1), (0, 1), ("id", "shard", "target"), (None, "unknown", "")):
            self.refused(both(numbers, put(f"proposed.attempts.{at}.jobs.{job}.{field}", value)), "job_identity_invalid")
        for value in (None, "unknown", ""):
            self.refused(put(ATTEMPT + "receipt_id", value), "execution_invalid")
        self.assertEqual(report(change=numbers)["protection"], "intact")

    def test_an_unusable_policy_concludes_nothing_even_of_a_failure(self) -> None:
        failed = put(ATTEMPT + "jobs.0.outcome", "failed")
        self.assertEqual(report(change=failed)["protection"], "failed")
        found = self.refused(both(failed, put("policy.obligations.1.trigger", None)))
        self.assertEqual((row(found, "unit-tests")["proposed"], codes(found, None) >= {"unresolved_trigger"}), ("failed", True))


class TestLoneRetries(Refusing):
    """An attempt that is not the first says so itself, and needs the numbers of one."""

    def test_no_later_round_passes_for_a_first_one(self) -> None:
        for side in ("baseline", "proposed"):
            def told(doc: Doc, side: str = side, number: int = 1) -> None:
                first = attempts(doc, side)[0]
                first["attempt"] = number
                for holder in (first, *first["jobs"]):
                    holder.update(run_id=4477, run_attempt=2)
            whole = report(change=told)
            self.assertEqual((whole["protection"], deltas(whole)), ("intact", [2000, -3000, None, None]))
            history = next(h for h in whole["history"] if h["side"] == side)
            self.assertEqual((history["first_outcome"], history["retries"]), ("unknown", 1))
            for number, (who, field) in itertools.product((1, 2), (("all", "run_id"), ("wrapper", "run_id"), ("wrapper", "run_attempt"), ("job", "run_attempt"), ("job", "run_id"))):
                doc = example(change=lambda d, n=number: told(d, number=n))
                first = attempts(doc, side)[0]
                for holder in {"wrapper": [first], "job": first["jobs"][:1], "all": [first, *first["jobs"]]}[who]:
                    del holder[field]
                found = evaluate_economy(doc)
                self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), (side, number, who, field))
                self.assertIn("run_unnumbered", codes(found, side))
            self.assertIn("run_unnumbered", codes(report(change=put(f"{side}.attempts.0.attempt", 2)), side))


class TestPointersApart(Refusing):
    """The context of a round is what its own work says; a pointer is checked against its original alone."""

    def test_a_pointer_neither_binds_nor_unbinds_the_round_that_lists_it(self) -> None:
        side = DOCS["normal"]["proposed"]
        first, last = {"tests": (100, 0, 2000, OK), "lint": (101, 0, 2000, BAD)}, {"tests": (200, 2000, 4000, OK), "lint": (201, 2000, 4000, OK)}
        for field, value in (("scope", "pr"), ("trigger", "pull_request"), ("workflow", "ci"), ("head_sha", side["head_sha"]), ("base_sha", side["base_sha"]), ("change", 42)):
            for own, old in itertools.product((True, False), repeat=2):
                def told(doc: Doc, listed: bool = True, field: str = field, value: Any = value, own: bool = own, old: bool = old) -> None:
                    run_of(first, last, listed={1: ("tests@1",)} if listed else None)(doc)
                    one, two = attempts(doc)
                    for attempt in (one, two):
                        attempt.update({key: side[key] for key in ("head_sha", "base_sha", "policy_version", "inputs", "runner_profile")})
                        del attempt["context"]
                    two.pop(field, None)
                    one["workflow"] = "ci"
                    for job in two["jobs"]:
                        job.pop(field, None)
                        if job["run_attempt"] == 2 and own or job["run_attempt"] == 1 and old:
                            job[field] = value
                copied, plain = report(change=told), report(change=lambda d: told(d, False))
                self.assertEqual(standing(copied), standing(plain), (field, own, old))
                self.assertEqual(plain["protection"], "intact" if own or field in ("change", "workflow") else "insufficient_evidence", (field, own))

    def test_no_wrong_head_is_lost_between_two_records_of_a_round(self) -> None:
        numbers = run_of({"tests": (100, 0, 2000, OK), "lint": (101, 0, 2000, OK)})

        def split(doc: Doc, head: str = OTHER) -> None:
            numbers(doc)
            second = copy.deepcopy(attempts(doc)[0])
            del second["context"], second["jobs"][0]["head_sha"]
            second["jobs"][1]["head_sha"] = head
            attempts(doc)[0]["jobs"].pop()
            attempts(doc).append(second)
        self.refused(split, "conflicting_records")
        self.assertEqual(report(change=lambda d: split(d, "c" * 40))["protection"], "intact")

    def test_a_pointer_with_another_duration_is_no_copy(self) -> None:
        for told, kept in (({"execution_ms": 2000}, True), ({"duration_s": 2}, True), ({}, True), ({"execution_ms": 1}, False), ({"duration_s": 1}, False), ({"execution_ms": "x"}, False)):
            def change(doc: Doc, told: Doc = told) -> None:
                run_of({"tests": (100, 0, 2000, OK), "lint": (101, 0, 2000, OK)}, {"lint": (201, 2000, 4000, OK)}, listed={1: ("tests@1",)})(doc)
                next(job for job in attempts(doc)[1]["jobs"] if job["run_attempt"] == 1).update(told)
                attempts(doc)[0]["jobs"][0]["execution_ms"] = 2000
            found = report(change=change)
            self.assertEqual((found["protection"], "relisted_conflict" in codes(found)), ("intact", False) if kept else ("insufficient_evidence", True), told)


class TestReceiptBinding(Refusing):
    """A native receipt is of one handoff of the selected Change, in everything it lists or only declares."""

    def test_no_part_of_a_receipt_is_of_another_change_or_scope(self) -> None:
        receipt = ATTEMPT + "receipt."
        clean = report("factonio")
        self.assertEqual({o["proposed"] for o in clean["obligations"] if o["scope"] == "handoff"}, {"passed"})
        everywhere = both(put(ATTEMPT + "scope", "pr"), put(receipt + "scope", "pr"), lambda d: [r.update(scope="pr") for r in attempts(d)[0]["receipt"]["hook_results"]])
        local = lambda **more: lambda d: attempts(d)[0]["receipt"].update({"target_mode": "local", "branch": "elsewhere", **more})
        branch = put("change", "topic")
        for change in (everywhere, *(put(f"{receipt}{rows}.0.{field}", value) for rows in ("required_hooks", "hook_results") for field, value in (("repo", "other/project"), ("pr_number", 7), ("change", 7))),
                       local(pr_number=None), local(), put(receipt + "target_mode", None), both(branch, local(pr_number=None)),
                       both(branch, local(target_mode="pr", pr_number="topic")), both(branch, put(receipt + "hook_results.0.pr_number", "topic"))):
            found = self.refused(change, name="factonio")
            self.assertNotIn("passed", {o["proposed"] for o in found["obligations"] if o["scope"] == "handoff"})
        for change in (local(target_mode="pr", branch=None, pr_number=699), both(branch, local(branch="topic", pr_number=None)), put(receipt + "required_hooks.0.pr_number", 699)):
            self.assertEqual({o["proposed"] for o in report("factonio", change)["obligations"] if o["scope"] == "handoff"}, {"passed"})

    def test_a_doubtful_event_books_nothing(self) -> None:
        for trigger, failed, charge in ((None, 0, None), ("unknown", 0, None), ("push", 0, None), ("pull_request", 1, 12000)):
            found = report(change=both(put(ATTEMPT + "jobs.0.trigger", trigger), put(ATTEMPT + "jobs.0.outcome", "failed")))
            self.assertEqual((found["history"][-1]["failed"], found["attempts"][-1]["runner_ms"]), (failed, charge), trigger)


class TestSignsOfWork(Refusing):
    """What started, ended or took time ran, whoever says so; only a result of its own settles a retry that did."""

    def test_a_retry_needs_a_result_of_its_own(self) -> None:
        idle: Doc = {"id": "n", "name": "lint", "outcome": "not_run"}
        signs: tuple[Doc, ...] = ({"start_ms": 6000}, {"completed_ms": 7000}, {"end_ms": 7000}, {"execution_ms": 1}, {"duration_s": 1}, {"started_at": "2026-01-01T00:00:00Z"})
        for sign, name in itertools.product(signs, ("lint", "extra")):
            self.refused(retry([{**idle, "name": name}], outcome="not_run", **sign), "execution_conflict")
        self.assertEqual(report(change=retry([idle], outcome="not_run"))["protection"], "intact")
        stub: Doc = {"id": "n", "name": "extra", "start_ms": 6000, "end_ms": 7000}
        for job in (idle, stub, {**stub, "outcome": "cancelled"}, {**stub, "name": "lint", "outcome": "cancelled"}, {**stub, "outcome": "skipped"}):
            self.refused(retry([job], completed_ms=7000), "result_not_reported")
        self.assertEqual(report(change=retry([lint(outcome="passed"), {**idle, "id": "x"}], completed_ms=7000))["protection"], "insufficient_evidence")
        for change in (retry([lint(outcome="passed")], completed_ms=7000), retry([lint(outcome="cancelled")], outcome="cancelled", completed_ms=7000), retry([lint(outcome="cancelled")], outcome="absent")):
            self.assertEqual(report(change=change)["protection"], "intact")

    def test_a_hook_shows_that_it_ran_like_a_job(self) -> None:
        def hook(**row: Any) -> Change:
            def change(doc: Doc) -> None:
                for side, end in (("baseline", 2000), ("proposed", 1000)):
                    attempts(doc, side)[0].update(triggered_ms=0)
                    attempts(doc, side)[0]["jobs"][0].update(start_ms=0, end_ms=end)
                attempts(doc)[0]["receipt"] = {"status": "pass", "hook_results": [{"name": "other", "outcome": "not_run", **row}]}
            return change
        for sign in ({"execution_ms": 1000}, {"duration_s": 1}, {"start_ms": 0}, {"end_ms": 500}, {"started_at": "2026-01-01T00:00:00Z"}, {"completed_at": "2026-01-01T00:00:00Z"},
                     {"junit_xml": suite(("A", "passed"))}, {"junit_xml": "<"}):
            self.refused(hook(**sign), "execution_conflict", "command-only")
        for idle in ({}, {"execution_ms": 0}, {"duration_s": 0}):
            self.assertEqual(deltas(report("command-only", hook(**idle))), [-1000] * 4)
        timed = report("command-only", hook(outcome="passed", start_ms=0, end_ms=500))
        self.assertEqual((timed["protection"], timed["delivery"]["runner_ms"]["proposed"]), ("intact", None))  # its times are no measure of a runner


class TestSameWork(Refusing):
    """Recurring cost compares what really ran, also where the policy leaves it open; delivery covers whatever did."""

    def test_another_workflow_or_event_is_other_recurring_work(self) -> None:
        neutral = lambda d: [ob.pop("trigger") for ob in d["policy"]["obligations"]]
        for field, one, two in (("workflow", "ci", "qa"), ("workflow", "ci", None), ("workflow", None, "ci"), ("trigger", "pull_request", "merge_group"), ("trigger", None, "push")):
            for name, delivered in (("normal", [2000, -3000]), ("retry", [5000, 0])):
                def ran(before: Any, after: Any, field: str = field) -> Change:
                    return both(neutral, lambda d: [a.update({field: value}) if value else a.pop(field, None) for side, value in (("baseline", before), ("proposed", after)) for a in attempts(d, side)])
                found = report(name, ran(one, two))
                self.assertEqual((found["protection"], deltas(found), metrics(found, "recurring")[1]), ("intact", [None, None, *delivered], 12000), (name, field, one, two))
                self.assertIn("owed_work_changed", codes(found, None))
                self.assertEqual(deltas(report(name, ran(one, one))), [2000, -3000, *delivered])

    def test_no_pass_of_its_own_round_hides_a_failed_job(self) -> None:
        extra: Doc = {"name": "extra", "start_ms": 0, "end_ms": 1000}
        for bad, good in (("a", "b"), ("b", "a")):
            pair = [{**extra, "id": bad, "outcome": "failed"}, {**extra, "id": good, "outcome": "passed"}]
            together = lambda d, pair=pair: attempts(d)[0]["jobs"].extend(pair)
            found = report(change=together)
            self.assertEqual((deltas(found)[2:], found["history"][-1]["final_outcome"]), ([None, None], "failed"))
            again_ = lint(id="z", name="extra", outcome="passed")
            self.assertEqual(report(change=both(together, retry([again_, lint(outcome="passed")])))["history"][-1]["final_outcome"], "passed")
            apart = lambda d, pair=pair: [attempts(d)[0]["jobs"].append(pair[0]), attempts(d).append({**attempts(d)[0], "run_id": 9, "receipt_id": "9", "jobs": [pair[1]]})]
            self.assertEqual(report(change=apart)["history"][-1]["final_outcome"], "failed")


SILENT = ("<unknown>", "\u200b", "\ufeff", "[None]", "<n/a>", "missing", "-", "unk\u200bnown")


class TestNamesOfNothing(Refusing):
    """A placeholder or a name nobody can see identifies nothing, even when both sides and the policy share it."""

    def everywhere(self, value: str, *places: str) -> Change:
        """``value`` at the dotted ``places``; ``*`` stands for both sides and for every attempt or job of one."""
        def change(doc: Doc) -> None:
            for place in places:
                nodes: list[Any] = [doc]
                *parents, leaf = place.split(".")
                for part in parents:
                    nodes = [found for node in nodes for found in ([node["baseline"], node["proposed"]] if node is doc and part == "*" else node if part == "*" else
                                                                   [node[int(part) if part.isdigit() else part]])]
                for node in nodes:
                    node[leaf] = value
        return change

    def test_no_shared_placeholder_binds_a_check_to_its_work(self) -> None:
        jobs = "*.attempts.*.jobs.1."
        shared = (("policy.obligations.*.trigger", "*.attempts.*.trigger"), ("policy.obligations.*.workflow", "*.attempts.*.workflow"), ("*.attempts.*.workflow",),
                  ("policy.obligations.1.job", jobs + "name"), ("policy.obligations.1.shard", jobs + "shard"), ("policy.obligations.1.target", jobs + "target"),
                  ("*.runner_profile",), ("*.inputs.plan",), ("policy.version", "*.policy_version"))
        for value, places in itertools.product(SILENT, shared):
            found = evaluate_economy(example(change=self.everywhere(value, *places)))
            self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), (value, places))
            real = evaluate_economy(example(change=self.everywhere("v1", *places)))
            self.assertEqual((real["protection"], deltas(real)), ("intact", ALL_VALID), places)

    def test_no_single_placeholder_is_an_identity(self) -> None:
        for value in SILENT:
            for path, code in (("change", "change_"), ("repository", "repository_"), ("proposed.repo", "repository_"), (ATTEMPT + "receipt_id", "execution_invalid"),
                               (ATTEMPT + "jobs.0.id", "job_identity_invalid"), ("trigger", "trigger_"), ("proposed.workflow", "workflow_")):
                found = report(change=put(path, value))
                self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), (path, value))
                self.assertTrue(any(gap["code"].startswith(code) for gap in found["gaps"]), (path, value))
                self.assertEqual(evaluate_economy(example(change=put(path, value))), found)
        self.assertEqual([report(change=put("repository", name))["comparison"]["repository"] for name in ("<unknown>", "o/p")], ["[withheld]", "o/p"])
        for real in ("none-such", "unknown-os", "n", "null_check", "a\u0301"):
            self.assertEqual(deltas(report(change=put(ATTEMPT + "receipt_id", real))), ALL_VALID, real)

    def test_every_job_and_hook_has_a_name(self) -> None:
        numbers = run_of({"tests": (100, 0, 2000, BAD), "lint": (101, 0, 2000, OK)}, {"tests": (200, 2000, 4000, OK)}, listed={1: ("lint@1",)})
        idle: Doc = {"id": "idle", "name": "idle", "outcome": "not_run"}
        for value in (None, "n/a", "<none>", "\u200b", ""):
            for at, job in ((0, 0), (1, 0), (1, 1)):
                self.refused(both(numbers, put(f"proposed.attempts.{at}.jobs.{job}.name", value)), "job_identity_invalid")
            self.refused(lambda d, v=value: attempts(d)[0]["jobs"].append({**idle, "name": v}), "job_identity_invalid")
            for rows in ("required_hooks", "hook_results"):
                self.refused(put(f"{ATTEMPT}receipt.{rows}.0.name", value), "job_identity_invalid", "factonio")
            self.assertIn("job_unreadable", codes(report("factonio", put(ATTEMPT + "receipt.not_run_hooks", [value]))))
        self.refused(lambda d: attempts(d)[0]["jobs"][1].pop("name"), "job_identity_invalid")
        self.assertEqual(deltas(report(change=lambda d: attempts(d)[0]["jobs"].append(dict(idle)))), ALL_VALID)


class TestEnclosingClaims(Refusing):
    """What the input or a side states of its attempts is checked against them before any of their work is booked."""

    FIELDS = ("head_sha", "base_sha", "journey_base_sha", "scope", "trigger", "workflow", "run_id", "run_attempt", "repo", "pr_number")

    def numbered(self, side: str = "proposed") -> Change:
        return lambda d: [holder.update(run_id=997, run_attempt=1) for holder in (attempts(d, side)[0], *attempts(d, side)[0]["jobs"])]

    def test_no_unusable_claim_reads_as_one_left_out(self) -> None:
        for where, field, value in itertools.product(("", "baseline.", "proposed."), self.FIELDS, (None, "unknown", 1.5)):
            found = report(change=put(where + field, value))
            self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), (where, field, value))
            name = {"journey_base_sha": "base_sha", "repo": "repository", "pr_number": "change"}.get(field, field)
            self.assertTrue({f"{name}_unverified", f"{name}_invalid"} & codes(found, where[:-1] or None), (where, field, value))

    def test_a_malformed_commit_is_a_gap_and_not_a_format_error(self) -> None:
        for side, field, value in itertools.product(("baseline", "proposed"), ("head_sha", "base_sha"), ("unknown", "abc1234", 7)):
            found = report(change=put(f"{side}.{field}", value))
            self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4))
            self.assertTrue({f"{field}_unverified", f"{field}_invalid"} & codes(found, side))

    def test_no_attempt_contradicts_what_encloses_it(self) -> None:
        for where in ("", "proposed."):
            for field, value, code in (("run_id", 998, "run_id_conflict"), ("run_attempt", 2, "run_attempt_conflict"), ("trigger", "push", "trigger_conflict"), ("scope", "push", "scope_conflict")):
                self.refused(both(self.numbered(), put(where + field, value)), code)
            agreed = both(self.numbered(), *(put(where + field, value) for field, value in (
                ("run_id", 997), ("run_attempt", 1), ("trigger", "pull_request"), ("scope", "pr"), ("head_sha", "c" * 40), ("base_sha", "b" * 40))))
            self.assertEqual(deltas(report(change=agreed)), ALL_VALID)
            self.refused(both(put(where + "run_attempt", 2), lambda d: attempts(d)[0].pop("run_attempt")), "run_unnumbered")  # it numbers no attempt
        for field in ("head_sha", "base_sha", "journey_base_sha"):
            self.refused(put(field, OTHER))
        self.assertEqual(deltas(report("retry", put("proposed.run_id", 202))), [2000, -3000, 5000, 0])
        self.refused(put("proposed.run_attempt", 3), "run_attempt_conflict", "retry")

    def test_work_of_another_subject_is_nobodys_here(self) -> None:
        failed = put(ATTEMPT + "jobs.0.outcome", "failed")
        for path, value in (("proposed.repo", "elsewhere/project"), ("proposed.repository", "elsewhere/project"), ("proposed.change", 99), ("pr_number", 7), ("repo", "elsewhere/project")):
            found = report(change=both(failed, put(path, value)))
            self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), path)
            self.assertEqual(({o["proposed"] for o in found["obligations"]}, found["history"][-1]["failed"], found["attempts"][-1]["runner_ms"]), ({"unknown"}, 0, None), path)
            self.assertFalse([c for c in found["contributors"] if c["side"] == "proposed"], path)
        for change in (failed, both(failed, put("pr_number", 42), put("proposed.repo", "example/project"))):
            found = report(change=change)
            self.assertEqual((found["protection"], found["history"][-1]["failed"], found["attempts"][-1]["runner_ms"]), ("failed", 1, 12000))


def receipts(**proposed: Any) -> Change:
    """Both sides of ``command-only`` as timed handoff receipts of the numbered Change; ``proposed`` updates that receipt."""
    def change(doc: Doc) -> None:
        for side, end in (("baseline", 2000), ("proposed", 1000)):
            first = attempts(doc, side)[0]
            del first["jobs"]
            first.update(runner_id="r", triggered_ms=0, start_ms=0, end_ms=end, completed_ms=end)
            first["receipt"] = {"status": "pass", "target_mode": "pr", "pr_number": 42, "required_hooks": [{"name": "check", "kind": "custom", "optional": False}],
                                "hook_results": [{"name": "check", "kind": "custom", "ok": True}], **(proposed if side == "proposed" else {})}
    return change


class TestStandIns(Refusing):
    """Nothing takes the place of the target, the hook or the event that the evidence is about."""

    def test_a_local_receipt_is_of_its_branch_alone(self) -> None:
        self.assertEqual(deltas(report("command-only", receipts())), [-1000] * 4)
        for branch, number in itertools.product(("elsewhere", None), (42, None)):
            self.refused(receipts(target_mode="local", branch=branch, pr_number=number), "receipt_target_unverified", "command-only")
        self.refused(receipts(target_mode="local"), "receipt_target_unverified", "command-only")

    def test_no_other_hook_passes_for_a_required_one(self) -> None:
        optional = {"name": "check", "kind": "property_test", "ok": True}
        for fields in ({"hook_results": []}, {"hook_results": [], "optional_hook_results": [optional]}, {"hook_results": [], "optional_hook_results": [{**optional, "kind": "custom"}]},
                       {"hook_results": [optional]}, {"hook_results": [{**optional, "kind": "custom", "optional": True}]}):
            self.assertEqual(row(self.refused(receipts(**fields), name="command-only"), "command:check")["proposed"], "unknown", fields)
        for fields in ({"hook_results": [{"name": "check", "ok": True}]}, {"required_hooks": [{"name": "check"}], "hook_results": [optional]}, {"optional_hook_results": [optional]}):
            self.assertEqual(deltas(report("command-only", receipts(**fields))), [-1000] * 4, fields)

    def test_a_fact_the_run_contradicts_excludes_nothing(self) -> None:
        def ruled(fact: Any, when: Any, *more: Change) -> Change:
            def change(doc: Doc) -> None:
                for side in ("baseline", "proposed"):
                    del attempts(doc, side)[0]["jobs"][1]
                    doc[side]["facts"] = {"trigger": fact, "docs": True}
                doc["policy"]["rules"] = [{"id": "r", "version": "v1", "obligation": "static-checks", "base_sha": "b" * 40, "when": when}]
            return both(change, *more)
        stated = both(put("baseline.trigger", "pull_request"), put("proposed.trigger", "pull_request"))
        for when in ({"trigger": "push"}, {"docs": True}):
            for more in ((), (stated,)):
                self.assertEqual(row(self.refused(ruled("push", when, *more), "exclusion_unverified"), "static-checks")["proposed"], "unknown")
        for more in ((), (stated,)):
            found = report(change=ruled("pull_request", {"trigger": "pull_request"}, *more))
            self.assertEqual((row(found, "static-checks")["proposed"], deltas(found)), ("not_applicable", [1000] * 4))
        for fact in (None, [], {}, 7, "unknown"):
            self.refused(ruled(fact, {"docs": True}), "exclusion_unverified")
        untold = lambda d: [attempts(d, side)[0].pop("trigger") for side in ("baseline", "proposed")]
        self.refused(ruled("<unknown>", {"trigger": "<unknown>"}, untold), "exclusion_unverified")


class TestDisputedWork(Refusing):
    """A dispute takes a result away, never the failure that was reported, and books work whose owner is open to nobody."""

    EXTRA: Doc = {"id": "bad", "name": "extra", "start_ms": 0, "end_ms": 1000}

    def last(self, found: Doc) -> tuple[Any, ...]:
        return tuple(found["history"][-1][key] for key in ("first_outcome", "final_outcome", "failed"))

    def ran(self, *rows: Doc, again_: bool = False) -> Change:
        """An extra job on both sides: it passed on the baseline, and is as ``rows`` say on the proposal, then rerun clean."""
        def change(doc: Doc) -> None:
            attempts(doc, "baseline")[0]["jobs"].append({**self.EXTRA, "outcome": "passed", "id": "b"})
            attempts(doc)[0]["jobs"] += [{**self.EXTRA, **more} for more in rows]
            if again_:
                retry([{**self.EXTRA, "id": "z", "outcome": "passed", "start_ms": 6000, "end_ms": 7000}])(doc)
        return change

    def test_no_green_parent_hides_a_disputed_failure(self) -> None:
        red, green = {"outcome": "failed"}, {"outcome": "passed"}
        case = {**green, "junit_xml": suite(("Z", "failed"))}
        for rows, final in (((red,), "failed"), ((red, green), "unknown"), (({**red, "ok": True},), "unknown"), ((case,), "unknown")):
            found = report(change=self.ran(*rows))
            self.assertEqual((found["protection"], deltas(found), self.last(found)), ("intact", [None] * 4, ("failed", final, 1)), rows)
            self.assertIn("proposed_run_not_passed", codes(found, None))
            recovered = report(change=self.ran(*rows, again_=True))
            self.assertEqual((self.last(recovered), recovered["delivery"]["runner_ms"]["valid"]), (("failed", "passed", 1), True), rows)
        clean = report(change=self.ran(green))
        self.assertEqual((deltas(clean), self.last(clean)), (ALL_VALID, ("passed", "passed", 0)))
        self.assertEqual(self.last(report(change=self.ran({"outcome": "cancelled", "ok": True})))[1:], ("unknown", 0))
        optional = lambda d: d["policy"]["obligations"].append({"id": "o", "scope": "pr", "trigger": "pull_request", "job": "extra", "required": False})
        spared = report(change=both(self.ran(red), optional))
        self.assertEqual((self.last(spared)[2], "proposed_run_not_passed" in codes(spared, None)), (0, False))

    def test_an_execution_of_both_sides_is_charged_to_neither(self) -> None:
        shared = both(put(LINT + "outcome", "failed"), put(LINT + "id", "100-lint"))
        found = self.refused(shared, "shared_execution")
        self.assertEqual(([a["runner_ms"] for a in found["attempts"]], self.last(found)[2], found["contributors"]), ([None, None], 0, []))
        apart = report(change=put(LINT + "outcome", "failed"))
        self.assertEqual(([a["runner_ms"] for a in apart["attempts"]], self.last(apart)[2]), ([10000, 12000], 1))

    def test_a_run_of_two_scopes_or_events_is_charged_to_neither(self) -> None:
        for field in ("scope", "trigger", "workflow"):
            found = self.refused(both(lambda d: [a.update(workflow="ci") for a in attempts(d)], put(ATTEMPT + field, "push")), f"{field}_conflict", "retry")
            self.assertEqual(([a["runner_ms"] for a in found["attempts"][1:]], sum(h["failed"] for h in found["history"])), ([None] * 3, 0), field)
        whole = report("retry")
        self.assertEqual(([a["runner_ms"] for a in whole["attempts"][1:]], self.last(whole)), ([2000, 1000, 12000], ("failed", "passed", 1)))

    def test_one_job_under_two_names_stays_a_fault(self) -> None:
        twin = lambda **more: lambda d: attempts(d)[0]["jobs"].append({**attempts(d)[0]["jobs"][0], **more})
        for more in ({"name": "different"}, {"shard": "2"}, {"target": "x"}):
            found = self.refused(twin(**more), "job_renamed", "retry")
            self.assertTrue(found["attempts"][1]["findings"])
        self.assertEqual(standing(report("retry", twin())), standing(report("retry")))

    def test_an_unseen_first_round_has_no_outcome(self) -> None:
        second = lambda d: [holder.update(run_id=200, run_attempt=2) for holder in (attempts(d)[0], *attempts(d)[0]["jobs"])]
        for outcome, failed in (("passed", 0), ("failed", 1)):
            self.assertEqual(self.last(report(change=both(second, put(LINT + "outcome", outcome)))), ("unknown", outcome, failed))
        self.assertEqual(self.last(report(change=put(LINT + "outcome", "failed")))[0], "failed")

    def test_work_said_not_to_have_run_stays_open(self) -> None:
        second = "proposed.attempts.1."
        extra = lambda **more: put(second + "jobs.1", {"id": "x", "name": "extra", "run_id": 202, "run_attempt": 2, "outcome": "not_run", **more})
        for signs, charge in (({"start_ms": 2000, "end_ms": 3000}, 2000), ({"execution_ms": 5}, None), ({"junit_xml": "<testsuite><testcase classname='S'><failure/></testcase></testsuite>"}, None)):
            found = self.refused(extra(**signs), "execution_conflict", "retry")
            self.assertEqual(found["attempts"][2]["runner_ms"], charge, signs)
        denied = both(put(second + "outcome", "not_run"), lambda d: attempts(d)[1]["jobs"].pop(0))
        found = self.refused(both(denied, put(second + "completed_ms", 3000)), "execution_conflict", "retry")
        self.assertEqual((found["attempts"][2]["runner_ms"], found["delivery"]["runner_ms"]["proposed"]), (None, None))
        for idle in (extra(), extra(execution_ms=0), denied):
            self.assertEqual(report("retry", idle)["protection"], "intact")


class TestEveryBound(Refusing):
    """A round lies between those before and after it, by every time that is known of it, and a pointer within its own."""

    def test_a_start_alone_places_a_round(self) -> None:
        first = ATTEMPT + "jobs.0."
        lost = lambda d: attempts(d)[0]["jobs"][0].pop("end_ms")
        self.refused(both(lost, put(first + "start_ms", 10000)), "order_conflict", "retry")
        self.assertEqual(deltas(report("retry", lost)), [2000, -3000, None, None])
        apart = lambda d: [holder.update(run_id=a["attempt"], run_attempt=1) for a in attempts(d) for holder in (a, *a["jobs"])]
        self.refused(both(lost, apart, put(first + "start_ms", 10000)), "order_conflict", "retry")  # nor of attempts that are runs of their own
        self.assertEqual(report("retry", both(lost, apart))["protection"], "intact")

    def test_a_pointer_fits_every_bound_of_its_original(self) -> None:
        def pointed(told: Doc, kept: Doc, **wrapper: Any) -> Change:
            """Round 3 lists the job of round 1 with ``told``; of its times that round itself only knows ``kept``."""
            def change(doc: Doc) -> None:
                one, _, three = attempts(doc)
                job = one["jobs"][0]
                del job["start_ms"], job["end_ms"]
                job.update(kept)
                one.update(wrapper)
                three["jobs"].append({**copy.deepcopy(job), **told})
            return change
        begun, over = {"start_ms": 0}, {"end_ms": 2000}
        for told, kept, wrapper in (({"end_ms": 1500}, begun, {"completed_ms": 1000}), ({"end_ms": 1500}, begun, {"end_ms": 1000}), ({"end_ms": 2500}, begun, {}),
                                    ({"end_ms": 1}, {"start_ms": 1000}, {}), ({"start_ms": 1500}, {"end_ms": 1000}, {}), ({"start_ms": 1500, "end_ms": 1000}, {}, {}),
                                    ({"start_ms": 100}, over, {"start_ms": 500})):
            self.refused(pointed(told, kept, **wrapper), "relisted_conflict", "retry")
        for told, kept, wrapper in (({"end_ms": 2000}, begun, {}), ({"end_ms": 0}, begun, {}), ({"end_ms": 1500}, begun, {"completed_ms": 1500}), ({"start_ms": 0}, over, {}), ({}, begun, {})):
            found, plain = report("retry", pointed(told, kept, **wrapper)), report("retry", both(pointed({}, kept, **wrapper), lambda d: attempts(d)[2]["jobs"].pop()))
            self.assertEqual(standing(found), standing(plain), (told, kept))
            self.assertEqual((found["protection"], found["attempts"][1]["runner_ms"]), ("intact", None))

    def test_a_pointer_is_not_before_the_round_that_precedes_its_own(self) -> None:
        def change(doc: Doc, start: int) -> None:
            run_of({"tests": (1, 0, 2000, BAD)}, {"tests": (2, 2000, 4000, BAD)}, {"tests": (3, 4000, 6000, OK), "lint": (4, 4000, 6000, OK)}, listed={2: ("tests@2",)})(doc)
            _, two, three = attempts(doc)
            del two["triggered_ms"], two["jobs"][0]["start_ms"]
            next(job for job in three["jobs"] if job["id"] == 2)["start_ms"] = start
        self.refused(lambda d: change(d, 1000), "relisted_conflict")
        self.assertEqual(report(change=lambda d: change(d, 2000))["protection"], "intact")


class TestConservedCost(Refusing):
    def test_a_plan_run_twice_is_no_dearer_plan(self) -> None:
        def runs(doc: Doc, sides: tuple[str, ...]) -> None:
            for number, side in enumerate(sides, 1):
                first = attempts(doc, side)[0]
                for holder in (first, *first["jobs"]):
                    holder.update(run_id=number, run_attempt=1)
                second = {**copy.deepcopy(first), "receipt_id": f"{side}-2"}
                for holder in (second, *second["jobs"]):
                    holder["run_id"] = 90 + number
                for job in second["jobs"]:
                    job["id"] += "-2"
                attempts(doc, side).append(second)
        for sides in (("baseline",), ("proposed",)):
            found = report(change=lambda d, s=sides: runs(d, s))
            self.assertEqual((found["protection"], deltas(found)[:2]), ("intact", [None, None]), sides)
            self.assertIn("owed_work_changed", codes(found, None))
            self.assertIsNotNone(deltas(found)[2])  # what was observed stays comparable
        twice = report(change=lambda d: runs(d, ("baseline", "proposed")))
        self.assertEqual((twice["recurring"]["runner_ms"]["reason_codes"], deltas(twice)), (["baseline_plan_repeated", "proposed_plan_repeated"], [None, None, 4000, -3000]))
        self.assertEqual(deltas(report(change=lambda d: attempts(d, "baseline").append(copy.deepcopy(attempts(d, "baseline")[0])))), ALL_VALID)

    def test_shown_shares_add_up_to_the_shown_total(self) -> None:
        rng = random.Random(15)
        for ends in ((1999.9996, 2999.9996), *((2000 - rng.random(), 3000 - rng.random()) for _ in range(8))):
            found = report("retry", both(put(ATTEMPT + "jobs.0.end_ms", ends[0]), put("proposed.attempts.1.jobs.0.end_ms", ends[1])))
            total = found["delivery"]["runner_ms"]["proposed"]
            for shares in ([a["runner_ms"] for a in found["attempts"][1:]], [c["runner_ms"] for c in found["contributors"] if (c["view"], c["side"]) == ("delivery", "proposed")]):
                self.assertEqual(round(sum(shares) * 1000), round(total * 1000), ends)
        self.assertEqual(report("retry")["delivery"]["runner_ms"]["proposed"], 15000)

    def test_one_case_explains_one_failure(self) -> None:
        rows = "<testcase classname='Suite' name='A'/><testcase classname='Suite' name='B'/><testcase classname='Suite' name='C'>{}</testcase>"
        for totals, child, fits in (("failures='2'", "<failure/><flakyFailure/>", False), ("failures='2'", "<failure/><error/>", False), ("errors='2'", "<failure/><error/>", False),
                                    ("failures='1' errors='1'", "<failure/><error/>", True), ("failures='1'", "<failure/><flakyFailure/>", True)):
            found = report(change=put(PROPOSED_XML, f"<testsuite tests='3' {totals}>{rows.format(child)}</testsuite>"))
            self.assertEqual((found["protection"], "case_totals_conflict" in codes(found)), ("intact", False) if fits else ("insufficient_evidence", True), (totals, child))


class TestStatedIdentities(Refusing):
    """A case, a qualifier, a source, a stage, a runner or an event is usable wherever it is stated, or it proves nothing."""

    def test_no_placeholder_names_a_case(self) -> None:
        def named(field: str, value: str, inventory: bool = False) -> Change:
            def change(doc: Doc) -> None:
                doc["policy"]["obligations"][0]["cases"][0][field] = value
                case = {"classname": "Suite", "name": "A", field: value}
                xml = "<testsuite><testcase classname='{classname}' name='{name}'/><testcase classname='Suite' name='B'/></testsuite>"
                for side in ("baseline", "proposed"):
                    attempts(doc, side)[0]["jobs"][0]["junit_xml"] = xml.format(**{k: v.replace("<", "&lt;").replace(">", "&gt;") for k, v in case.items()})
                if inventory:
                    doc["proposed"]["inventory"] = copy.deepcopy(doc["policy"]["obligations"])
            return change
        for field in ("classname", "name"):
            for value, inventory in itertools.product(("<unknown>", "\u200b", "n/a"), (False, True)):
                found = self.refused(named(field, value, inventory))
                self.assertIn("unresolved_precision", codes(found, None))
            self.assertEqual(deltas(report(change=named(field, "unknown_user", True))), ALL_VALID)
        head = lambda d: d["proposed"].update(inventory=copy.deepcopy(d["policy"]["obligations"])) or d["proposed"]["inventory"][0]["cases"][0].update(name="<unknown>")
        self.refused(head)
        self.refused(put(PROPOSED_XML, suite(("A", "passed"), ("&lt;unknown&gt;", "passed"))), "case_not_reported")
        self.refused(both(put(ATTEMPT + "jobs.0.quarantined_cases", [{"classname": "Suite", "name": "<unknown>"}])), "quarantine_unreadable")

    def test_every_obligation_states_what_it_is(self) -> None:
        for field, values, code in (("shard", (None, "", "<unknown>", []), "unresolved_identity"), ("target", (None, "\u200b", []), "unresolved_identity"),
                                    ("source", (None, [], "elsewhere", "absent"), "unresolved_source"), ("stage", (None, [], "<unknown>", "absent"), "unresolved_stage")):
            for value, where in itertools.product(values, ("policy", "head", "both")):
                def change(doc: Doc, field: str = field, value: Any = value, where: str = where) -> None:
                    head = doc["proposed"]["inventory"] = copy.deepcopy(doc["policy"]["obligations"])
                    for rows in {"policy": [doc["policy"]["obligations"]], "head": [head], "both": [doc["policy"]["obligations"], head]}[where]:
                        rows[1].update({field: value}) if value != "absent" else rows[1].pop(field)
                self.assertIn(code, codes(self.refused(change), None), (field, value, where))
        shared = lambda d: [row_.update(shard="1/2", target="x") for row_ in (d["policy"]["obligations"][1], attempts(d)[0]["jobs"][1], attempts(d, "baseline")[0]["jobs"][1])]
        self.assertEqual(deltas(report(change=shared)), ALL_VALID)

    def test_a_runner_is_named_or_left_out(self) -> None:
        for value in (None, "<unknown>", "", []):
            for side in ("baseline", "proposed"):
                for where in ("", "jobs.0."):
                    self.assertIn("runner_id_invalid", codes(report(change=put(f"{side}.attempts.0.{where}runner_id", value)), side))
            self.refused(put(LINT + "runner_id", value), "runner_id_invalid")
            self.refused(both(receipts(), put(ATTEMPT + "runner_id", value)), "runner_id_invalid", "command-only")
            self.refused(receipts(runner_id=value), "runner_id_invalid", "command-only")
        self.assertEqual(deltas(report(change=put(LINT + "runner_id", 7))), ALL_VALID)

    def test_a_recorded_event_is_that_of_the_run(self) -> None:
        for name, side in itertools.product(("normal", "retry"), ("baseline", "proposed")):
            for value, code in ((None, "trigger_unverified"), ("<unknown>", "trigger_unverified"), ([], "trigger_invalid"), ("push", "trigger_conflict")):
                found = report(name, put(f"{side}.facts", {"trigger": value}))
                self.assertEqual((found["protection"], deltas(found), code in codes(found, side)), ("insufficient_evidence", [None] * 4, True), (name, side, value))
            for facts in ({"trigger": "pull_request"}, {"docs": True}):
                self.assertEqual(deltas(report(name, put(f"{side}.facts", facts))), deltas(report(name)))

    def test_no_earlier_head_vouches_for_an_event(self) -> None:
        def change(doc: Doc, fact: str = "workflow_dispatch") -> None:
            doc["policy"]["rules"] = [{"id": "r", "version": "v1", "obligation": "static-checks", "base_sha": "b" * 40, "when": {"trigger": fact}}]
            for number, side in enumerate(("baseline", "proposed"), 1):
                now = attempts(doc, side)[0]
                now["jobs"].pop()
                now["attempt"], doc[side]["facts"] = 2, {"trigger": fact}
                past = {**now, "attempt": 1, "receipt_id": f"past-{side}", "trigger": "workflow_dispatch", "head_sha": OTHER, "triggered_ms": 0,
                        "jobs": [{"id": f"p-{side}", "name": "extra", "outcome": "passed", "start_ms": 0, "end_ms": 0}]}
                for run, attempt in ((number * 100, now), (number * 100 + 1, past)):
                    for holder in (attempt, *attempt["jobs"]):
                        holder.update(run_id=run, run_attempt=1)
                attempts(doc, side).insert(0, past)
        self.assertEqual(row(self.refused(change, "trigger_conflict"), "static-checks")["proposed"], "unknown")
        self.assertEqual(row(report(change=lambda d: change(d, "pull_request")), "static-checks")["proposed"], "not_applicable")


class TestListingsAgainstEachOther(Refusing):
    """Two listings of one job may each fit a round that says little and still not both be true."""

    def listings(self, one: Doc, two: Doc, kept: tuple[str, ...] = (), at: int = 1) -> Change:
        """Round 1's tests job without the times ``kept`` leaves out, listed as ``one`` by round ``at`` + 1 and as ``two`` by round 3."""
        def change(doc: Doc) -> None:
            job = attempts(doc)[0]["jobs"][0]
            for key in kept:
                del job[key]
            for index, told in ((at, one), (2, two)):
                attempts(doc)[index]["jobs"].append({**copy.deepcopy(job), **told})
        return change

    def test_no_two_listings_contradict_each_other(self) -> None:
        both_ends = ("start_ms", "end_ms")
        for one, two, kept in (({"end_ms": 1000}, {"end_ms": 1500}, ("end_ms",)), ({"start_ms": 100}, {"start_ms": 200}, ("start_ms",)), ({"start_ms": 1500}, {"end_ms": 500}, both_ends),
                               ({"workflow": "aa"}, {"workflow": "bb"}, ()), ({"runner_id": "rs1"}, {"runner_id": "rs2"}, ()), ({"execution_ms": 1}, {"execution_ms": 2}, ()),
                               ({"execution_ms": 1000}, {"duration_s": 2}, ()), ({"execution_ms": 1, "duration_s": 1}, {}, ()), ({"parent": "202-1-lint"}, {"parent": "x"}, ())):
            for at, flip in itertools.product((1, 2), (False, True)):
                self.refused(self.listings(*((two, one) if flip else (one, two)), kept, at), "relisted_conflict", "retry")
        for told, kept in (({"workflow": "aa"}, ()), ({"runner_id": "rs1"}, ()), ({"execution_ms": 2000}, ())):
            self.assertEqual(standing(report("retry", self.listings(told, told, kept))), standing(report("retry")), told)
        own = report(change=both(put(LINT + "execution_ms", 1), lambda d: attempts(d)[0]["jobs"].append({**attempts(d)[0]["jobs"][1], "execution_ms": 2})))
        self.assertEqual((deltas(own), "conflicting_detail" in codes(own)), ([None, -3000, None, -3000], True))
        for one, two, kept in (({"end_ms": 1500}, {"end_ms": 1500}, ("end_ms",)), ({"start_ms": 1500}, {"end_ms": 1800}, both_ends)):
            found = report("retry", self.listings(one, two, kept))
            self.assertEqual((found["protection"], deltas(found), found["attempts"][1]["runner_ms"]), ("intact", [2000, -3000, None, None], None))

    def test_a_listing_of_another_context_books_nothing(self) -> None:
        for told in ({"change": 77}, {"repo": "elsewhere/project"}, {"head_sha": OTHER}, {"scope": "push"}, {"trigger": "push"}, {"change": 42}):
            found = report("retry", both(lambda d, t=told: attempts(d)[2]["jobs"].append({**attempts(d)[0]["jobs"][0], **t}), put("proposed.attempts.2.jobs.1.outcome", "failed")))
            ours = told == {"change": 42}
            self.assertEqual((found["attempts"][-1]["runner_ms"], found["history"][-1]["failed"], "relisted_conflict" in codes(found)), (12000, 2, False) if ours else (None, 1, True), told)
        named = lambda flow: both(put(ATTEMPT + "workflow", "ci"), lambda d: attempts(d)[2]["jobs"].append({**attempts(d)[0]["jobs"][0], "workflow": flow}))
        self.assertIsNone(self.refused(named("other"), "relisted_conflict", "retry")["attempts"][-1]["runner_ms"])  # only the original says which it was
        self.assertEqual(report("retry", named("ci"))["protection"], "intact")
        split = self.refused(self.listings({"workflow": "aa"}, {"workflow": "bb"}), name="retry")
        self.assertEqual([a["runner_ms"] for a in split["attempts"][2:]], [None, None])


class TestDeniedWork(Refusing):
    """Work that some record says never ran, and another shows, stays open whatever else is said of it."""

    def test_no_second_statement_clears_a_denial(self) -> None:
        second = "proposed.attempts.1."
        times: Doc = {"start_ms": 2000, "end_ms": 3000}
        def twin(first: Doc, copy_: Doc) -> Change:
            return lambda d: [attempts(d)[1]["jobs"][1].update(first), attempts(d)[1]["jobs"].append({**attempts(d)[1]["jobs"][1], **copy_})]
        idle = lambda **more: lambda d: attempts(d)[1].update({"outcome": "not_run", "jobs": attempts(d)[1]["jobs"][1:], **more})
        again_ = lambda d: attempts(d).append({**attempts(d)[1], "outcome": "passed"})
        for change in (*(lambda d, ok=ok: attempts(d)[1]["jobs"][1].update(execution_ms=1, ok=ok) for ok in (True, False)), twin(times, {"outcome": "passed"}),
                       twin({}, {**times, "outcome": "passed"}), twin({"junit_xml": suite(("A", "passed"))}, {"junit_xml": suite(("B", "passed"))}),
                       idle(completed_ms=3000, ok=True), both(idle(completed_ms=3000), again_), put(second + "outcome", "not_run"),
                       both(put(second + "outcome", "not_run"), put(second + "ok", True)), both(put(second + "outcome", "skipped"))):
            self.refused(change, "execution_conflict", "retry")
        for change in (idle(), idle(ok=True), twin({}, {}), both(idle(), lambda d: attempts(d)[1]["jobs"][0].update(outcome="skipped", start_ms=2000, end_ms=2000)),
                       lambda d: attempts(d)[1]["jobs"][1].update(outcome="passed", **times)):
            self.assertEqual(report("retry", change)["protection"], "intact")
        self.refused(both(idle(), lambda d: attempts(d)[1]["jobs"][0].update(outcome="skipped", **times)), "execution_conflict", "retry")
        self.assertIsNone(report("retry", idle(completed_ms=3000, ok=True))["attempts"][2]["runner_ms"])

    def test_the_checks_inside_a_receipt_count_under_either_name(self) -> None:
        for block in ("mechanical_checks", "local_layer_a"):
            for told in ({"ran": False}, {"ran": "no"}, {"ran": 0}, {"ran": True, "ok": False}, {"ran": True, "doctor_ok": False}, {"status": "fail"}, 7):
                found = self.refused(receipts(**{block: told}), name="command-only")
                self.assertEqual("execution_conflict" in codes(found), isinstance(told, dict) and told.get("ran") is False, (block, told))
            self.assertEqual(deltas(report("command-only", receipts(**{block: {"ran": True, "ok": True, "doctor_ok": True}}))), [-1000] * 4)
        self.refused(receipts(mechanical_checks={"ran": True, "ok": True}, local_layer_a={"ok": False}), name="command-only")

    def test_a_run_beside_the_last_one_accounts_for_itself(self) -> None:
        def beside(place: int, jobs: Any = (), **last: Any) -> Change:
            def change(doc: Doc) -> None:
                for number, round_, own in ((1, 1, [{"id": "x1", "name": "extra", "outcome": "passed", "start_ms": 0, "end_ms": 1000}]), (place, 2, list(jobs))):
                    attempts(doc).append({**attempts(doc)[2], "attempt": number, "run_id": 203, "run_attempt": round_, "receipt_id": f"other-{round_}", "triggered_ms": 3000 * (round_ - 1),
                                          "jobs": [{**job, "run_id": 203, "run_attempt": round_} for job in own], **(last if round_ == 2 else {})})
            return change
        ran = {"id": "x2", "name": "extra", "outcome": "passed", "start_ms": 3000, "end_ms": 9000}
        for place in (2, 3, 4):  # nor does a lower number make it older than the work it ran beside
            self.refused(beside(place, completed_ms=9000), "result_not_reported", "retry")
        for change in (beside(3, [ran]), beside(3, [{**ran, "outcome": "skipped", "end_ms": 3000}]), beside(3, outcome="cancelled")):
            self.assertEqual(report("retry", change)["protection"], "intact")


class TestOptionalHooks(Refusing):
    """What a receipt calls optional, or ran for a part, is no required check, whatever else the receipt leaves out."""

    def test_an_optional_pass_is_never_a_required_one(self) -> None:
        passed = {"name": "check", "kind": "custom", "ok": True}
        spare = lambda d: d["policy"]["obligations"].append({**d["policy"]["obligations"][0], "id": "spare", "required": False, "job": "spare"})
        for fields in ({"optional_hook_results": [passed], "hook_results": []}, {"hook_results": [{**passed, "optional": True}]}, {"hook_results": [{**passed, "optional": "yes"}]}):
            for declared in ({"required_hooks": []}, {"required_hooks": None}, {}, {"required_hooks": [{"name": "check", "optional": True}]}):
                self.assertEqual(row(self.refused(receipts(**fields, **declared), name="command-only"), "command:check")["proposed"], "unknown", (fields, declared))
        self.refused(receipts(required_hooks=[{"name": "check", "optional": True}]), "optional_result", "command-only")
        beside = lambda d: attempts(d)[0].update(jobs=[{"name": "check"}])  # a job that says nothing lends the optional pass no standing
        self.refused(both(receipts(required_hooks=[], hook_results=[], optional_hook_results=[passed]), beside), "optional_result", "command-only")
        for fields in ({"required_hooks": []}, {"required_hooks": [], "optional_hook_results": [passed]}, {"required_hooks": [], "hook_results": [{**passed, "optional": False}]}):
            self.assertEqual(deltas(report("command-only", receipts(**fields))), [-1000] * 4, fields)
        red = report("command-only", receipts(required_hooks=[], hook_results=[{**passed, "ok": False}], optional_hook_results=[passed]))
        self.assertEqual((red["protection"], row(red, "command:check")["proposed"]), ("failed", "failed"))
        shown = report("command-only", both(receipts(optional_hook_results=[{**passed, "name": "spare"}]), spare))
        self.assertEqual((row(shown, "spare")["proposed"], shown["protection"]), ("passed", "intact"))

    def test_a_part_of_a_hook_is_not_the_whole(self) -> None:
        for part in ({"target": "other"}, {"shard": "1"}):
            told = receipts(hook_results=[{"name": "check", "kind": "custom", "ok": True, **part}])
            self.refused(told, name="command-only")
            owed = lambda d, part=part: [d["policy"]["obligations"][0].update(part), attempts(d, "baseline")[0]["receipt"]["hook_results"][0].update(part)]
            self.assertEqual(deltas(report("command-only", both(told, owed))), [-1000] * 4)
            lost = both(receipts(hook_results=[], required_hooks=[{"name": "check", **part}]), owed)
            self.assertIn("result_not_reported", codes(self.refused(lost, name="command-only")))


class TestLastingFailures(Refusing):
    """A failure that any record of a job reports is answered only by a clean rerun of that job."""

    RED = "<testsuite><testcase{}>{}</testcase></testsuite>"

    def beside(self, *rows: Doc, side: str = "proposed") -> Change:
        extra: Doc = {"id": "extra", "name": "extra", "outcome": "passed", "start_ms": 0, "end_ms": 1000}
        return lambda d: attempts(d, side)[0]["jobs"].extend({k: v for k, v in {**extra, **more}.items() if v != "absent"} for more in rows)

    def test_no_missing_verdict_or_copy_hides_a_failed_case(self) -> None:
        nameless, named, flaky = (self.RED.format(name, f"<{child}/>") for name, child in (("", "failure"), (" name='T'", "failure"), (" name='T'", "flakyFailure")))
        for xml in (nameless, named, flaky):
            for rows in (({},), ({"outcome": "absent"},), ({"outcome": "skipped"},), ({"outcome": "cancelled"},), ({}, {"junit_xml": "<"}), ({"quarantined_cases": [{"name": "T"}]},)):
                found = report(change=self.beside(*({"junit_xml": xml, **more} for more in rows)))
                history = found["history"][-1]
                self.assertEqual((history["first_outcome"], history["final_outcome"], history["failed"], deltas(found)), ("failed", "unknown", 1, [None] * 4), (xml, rows))
        clean = report(change=self.beside({"junit_xml": suite(("T", "passed"))}))
        self.assertEqual((clean["history"][-1]["failed"], deltas(clean)[2:]), (0, [3000, -3000]))
        self.assertEqual(report(change=self.beside({"junit_xml": "<testsuite failures='1'><testcase name='T'/></testsuite>"}))["history"][-1]["final_outcome"], "unknown")

    def test_no_head_declaration_rewrites_a_failure(self) -> None:
        optional = {"id": "o", "source": "ci", "stage": "pr", "scope": "pr", "trigger": "pull_request", "job": "extra", "required": False}
        head = lambda d: d["proposed"].update(inventory=[*d["policy"]["obligations"], optional])
        for at, side in enumerate(("baseline", "proposed")):
            red = self.beside({"outcome": "failed"}, side=side)
            for change in (red, both(red, head)):
                found = report(change=change)
                self.assertEqual([found["history"][at][key] for key in ("first_outcome", "final_outcome", "failed")], ["failed", "failed", 1], side)
                self.assertIn(f"{side}_run_not_passed", codes(found, None))
            self.assertEqual(report(change=both(red, lambda d: d["policy"]["obligations"].append(optional)))["history"][at]["failed"], 0)

    def test_a_quarantine_beside_an_unreadable_copy_hides_no_failure(self) -> None:
        listed = put(ATTEMPT + "jobs.0.quarantined_cases", [{"classname": "Suite", "name": "B"}])
        broken = lambda d: attempts(d)[0]["jobs"].append({**attempts(d)[0]["jobs"][0], "junit_xml": "<error"})
        for change in (listed, both(listed, broken)):
            found = report("retry", change)["attempts"][1]["findings"]
            self.assertIn(("Suite.B", "failed"), [(case["case"], case["status"]) for finding in found for case in finding["cases"]])


class TestOneRunOfThePlan(Refusing):
    def test_no_plan_is_put_together_from_several_rounds(self) -> None:
        for first in (BAD, OK):
            own = ({"tests": (100, 0, 2000, OK), "lint": (101, 0, 2000, first)}, {"lint": (201, 2000, 4000, OK)})
            for listed in ({}, {1: ("tests@1",)}):
                found = report(change=run_of(*own, listed=listed))
                self.assertEqual((found["protection"], deltas(found)), ("intact", [None, None, -4000, -5000]))
                self.assertEqual(found["recurring"]["runner_ms"]["reason_codes"], ["proposed_no_complete_run"])
            whole = report(change=run_of(own[0], {**own[1], "tests": (200, 2000, 4000, OK)}))
            self.assertEqual(metrics(whole, "recurring")[1::3], (4000, 2000))

    def test_no_job_is_older_than_its_attempt(self) -> None:
        for start, end, recurring, delivered in ((7000, 8000, None, None), (4000, 8000, None, None), (1, 8000, None, None), (0, 8000, -3000, -1000)):
            found = report(change=both(put(ATTEMPT + "start_ms", start), put(ATTEMPT + "completed_ms", end)))
            self.assertEqual((found["protection"], deltas(found)), ("intact", [2000, recurring, 2000, delivered]), start)
        ends = lambda d: [job.pop("start_ms") for job in attempts(d)[0]["jobs"]]
        self.assertIsNone(deltas(report(change=both(ends, put(ATTEMPT + "start_ms", 7000), put(ATTEMPT + "completed_ms", 8000))))[1])


if __name__ == "__main__":
    unittest.main()
