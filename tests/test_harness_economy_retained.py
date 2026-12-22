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

    def decided(self, found: Doc) -> Any:
        """All of it but why work without any evidence has none: the reference to it is then named."""
        return json.loads(json.dumps(standing(found)).replace("carried_unbound", "no_evidence"))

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
                    self.assertEqual(self.decided(report(change=copied)), self.decided(plain), (side, names, silent, json.dumps(example(change=change)["proposed"]["attempts"])[:900]))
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

    def test_a_job_of_unknown_context_binds_only_the_round_that_ran_it(self) -> None:
        for odd in ({"repository": None}, {"head_sha": None}, {"change": None}, {"inputs": None}, {"runner_profile": None}, {"base_sha": None},
                    {"policy_version": None}, {"trigger": None}, {"scope": None}, {"head_sha": OTHER}, {"head_sha": "bad"},
                    {"inputs": {"plan": "other"}}, {"workflow": "other.yml"}, {"change": 7}):
            for second, protection in (({"lint": (201, 2000, 4000, OK), "tests": (200, 2000, 4000, OK)}, "intact"),
                                       ({"lint": (201, 2000, 4000, BAD)}, "failed")):
                stained = both(self.rounds("proposed", self.RED, second), lambda d, odd=odd: attempts(d)[0]["jobs"][0].update(odd))
                found = self.unmoved("proposed", stained, ("tests",))
                self.assertEqual((found["protection"], found["attempts"][-1]["runner_ms"]), (protection, 4000 if protection == "intact" else 2000), odd)

    def test_a_reference_to_an_unknown_run_leaves_the_run_known(self) -> None:
        lost = both(run_of(self.RED, {"lint": (201, 2000, 4000, OK), "tests": (200, 2000, 4000, OK)}, listed={1: ("tests@1",)}),
                    lambda d: [a["jobs"][at].update(run_id="unknown") for a, at in zip(attempts(d), (0, 2), strict=True)])
        found = report(change=lost)
        self.assertEqual((found["protection"], found["attempts"][-1]["reasons"], metrics(found, "recurring")[1]), ("intact", [], 4000))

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
            self.assertEqual(self.decided(copied), self.decided(plain))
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
            self.assertEqual((report(change=change(copied))["protection"], deltas(report(change=change(copied)))), ("failed", [None] * 4))
            self.assertEqual(report(change=change(copied, **stated))["protection"], "intact")

    def test_a_copy_that_says_otherwise_disputes_the_job(self) -> None:
        told = lambda **fields: both(retry([lint(outcome="passed")]), lambda d: attempts(d)[1]["jobs"].append(
            {**copy.deepcopy(attempts(d)[0]["jobs"][0]), "run_attempt": 1, **fields}))
        self.assertEqual(report(change=told())["protection"], "intact")
        for fields in ({"head_sha": OTHER}, {"change": 7}, {"base_sha": OTHER}, {"trigger": "push"}, {"inputs": {"plan": "other"}}):
            self.refused(told(**fields), "carried_unbound")


class TestOriginTimes(Refusing):
    """Every time any listing states, on each clock of its own, limits which round can have run a job."""

    def history(self, *more: Change, third: Optional[Doc] = None) -> Change:
        """Round 1 tested an earlier head and lists only lint. Round 2, and ``third``, rerun lint and list the tests job."""
        def change(doc: Doc) -> None:
            first = attempts(doc)[0]
            tests = first["jobs"].pop(0)
            first["head_sha"] = OTHER
            for number in (2, 3) if third is not None else (2,):
                start = 1000 * number + 4000
                retry([{**tests, **((third or {}) if number == 3 else {})}, lint(id=f"l{number}", outcome="passed", start_ms=start, end_ms=start + 1000)],
                      attempt=number, run_attempt=number, receipt_id=f"r{number}", triggered_ms=start, head_sha="c" * 40)(doc)
        return both(change, *more)

    def test_times_of_every_listing_locate_the_job(self) -> None:
        untimed = both(put(TESTS + "start_ms", None), put(TESTS + "end_ms", None))
        for third in ({}, {"start_ms": None, "end_ms": None}):
            self.refused(self.history(third=third), "carried_unbound")
        self.refused(self.history(untimed, third={}), "carried_unbound")
        self.assertEqual(report(change=self.history(RERUN, third={"start_ms": 6000, "end_ms": 7000}))["protection"], "intact")

    def test_a_trigger_on_one_clock_hides_no_bound_on_the_other(self) -> None:
        utc = both(put("proposed.attempts.1.triggered_ms", None), put("proposed.attempts.1.created_at", "2026-01-01T00:00:06Z"))
        self.refused(self.history(utc), "carried_unbound")
        self.assertEqual(report(change=self.history(utc, RERUN))["protection"], "intact")

    def test_a_stated_round_must_have_room_for_the_job(self) -> None:
        stated = lambda number: put(TESTS + "run_attempt", number)
        self.refused(self.history(stated(2)), "relisted_conflict")
        self.refused(self.history(stated(2), put(TESTS + "start_ms", None)), "relisted_conflict")
        self.assertEqual(report(change=self.history(stated(2), RERUN))["protection"], "intact")
        # nor can a fresh failure be passed off as the work of a round that was already over
        late = both(retry([lint(run_attempt=1)], outcome="failed"), put(ATTEMPT + "completed_ms", 6000))
        self.refused(late, "relisted_conflict")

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
        known = report(change=retry([lint()], outcome="failed", head_sha="c" * 40))
        self.assertEqual((known["protection"], metrics(known, "delivery")[1], known["history"][1]["failed"]), ("failed", 13000, 1))
        clash = both(retry([lint()], outcome="failed", head_sha="c" * 40), lambda d: attempts(d).append({**attempts(d)[1], "head_sha": "bad"}))
        for change in (*(retry([lint()], outcome="failed", head_sha=head) for head in (None, "bad", ["c" * 40], 7)), clash,
                       retry([lint(head_sha=OTHER)], outcome="failed", head_sha="c" * 40), retry([lint(head_sha="c" * 40)], outcome="failed", head_sha=OTHER),
                       retry([lint(head_sha="bad")], outcome="failed")):
            found = self.refused(change, "unbound_failure")
            history = found["history"][1]
            self.assertEqual((history["failed"], history["final_outcome"], found["attempts"][-1]["runner_ms"]), (0, "unknown", None))
            self.assertEqual((metrics(found, "delivery")[1], found["delivery"]["runner_ms"]["partial"]["proposed"]), (None, 12000))

    def test_the_past_of_one_job_is_not_that_of_its_siblings(self) -> None:
        extra = lint(id="x", name="extra", outcome="passed", head_sha=OTHER)
        found = self.refused(retry([extra, lint()], outcome="failed"), "mixed_executions")
        self.assertFalse(found["attempts"][-1]["history_only"])
        self.assertEqual(report(change=retry([{**extra, "head_sha": "c" * 40}, lint()], outcome="failed"))["protection"], "failed")
        past = report(change=retry([extra, lint(head_sha=OTHER)], outcome="failed"))
        self.assertEqual((past["protection"], past["attempts"][-1]["history_only"]), ("intact", True))

    def test_only_failed_cases_are_said_to_have_failed(self) -> None:
        found = report(change=put(PROPOSED_XML, suite(("A", "failed"), ("B", "skipped"))))
        self.assertEqual((found["protection"], found["cause"]), ("failed", "Owed checks failed: unit-tests (Suite.A)."))


class TestIndependentJobs(Refusing):
    """A job of another scope beside a local receipt has a scope, an event, a workflow, a head and a history of its own."""

    def beside(self, job: Doc, status: str = "passed", number: int = 2, **wrapper: Any) -> Change:
        """A local receipt with one independent pull request job beside it."""
        def change(doc: Doc) -> None:
            doc["proposed"]["coverage"]["local"] = "complete"
            attempts(doc).append({"attempt": number, "scope": "handoff", "trigger": "pull_request", "receipt_id": "local", "context": "side", "triggered_ms": 6000,
                                  "receipt": {"status": status, "hook_results": [{"name": "check", "ok": status == "passed"}]},
                                  "jobs": [{**lint(scope="pr", trigger="pull_request"), **job}], **wrapper})
        return change

    def test_its_own_event_and_workflow_decide_what_it_answers(self) -> None:
        named = both(*(put(path, "ci") for path in ("policy.obligations.1.workflow", "baseline.attempts.0.workflow", ATTEMPT + "workflow")))
        for wrapper in ({}, {"trigger": "manual"}, {"trigger": None}, {"workflow": "local"}, {"workflow": "ci"}):
            for number in (1, 2):
                found = report(change=both(named, self.beside({"workflow": "ci"}, number=number, **wrapper)))
                self.assertNotEqual((found["protection"], row(found, "static-checks")["proposed"]), ("intact", "passed"), wrapper)
                self.assertEqual(deltas(found), [None] * 4)
            for job in ({"workflow": "ci", "trigger": "push"}, {"workflow": "other"}):
                self.assertEqual(row(report(change=both(named, self.beside(job, **wrapper))), "static-checks")["proposed"], "passed", (wrapper, job))
        self.refused(both(named, self.beside({"workflow": "ci", "trigger": None})))

    def test_its_failure_is_no_failure_of_the_receipt(self) -> None:
        def history(change: Change) -> dict[str, tuple[Any, ...]]:
            return {h["scope"]: (h["failed"], h["final_outcome"]) for h in report(change=change)["history"] if h["side"] == "proposed"}
        self.assertEqual(history(self.beside({})), {"handoff": (0, "passed"), "pr": (1, "failed")})
        self.assertEqual(history(self.beside({"outcome": "passed"}, "failed")), {"handoff": (1, "failed"), "pr": (0, "passed")})
        self.assertEqual(history(self.beside({"head_sha": None})), {"handoff": (0, "passed"), "pr": (0, "unknown")})
        self.assertEqual(history(self.beside({"name": "extra"})), {"handoff": (0, "passed"), "pr": (1, "failed")})
        found = report(change=self.beside({}, "failed", receipt={"status": "failed"}))
        self.assertIn("unattributed_failure", codes(found))  # nor does it explain one

    def test_a_past_receipt_leaves_it_current(self) -> None:
        for head in ("c" * 40, OTHER):
            receipt = {"status": "passed", "head_sha": head, "hook_results": [{"name": "check", "ok": True}]}
            self.refused(self.beside({"head_sha": None}, receipt=receipt), "head_sha_unverified")
        past = report(change=self.beside({"head_sha": OTHER}))
        self.assertEqual(row(past, "static-checks")["proposed"], "passed")

    def test_an_unknown_scope_is_not_local(self) -> None:
        def change(scope: Any, **side: Any) -> Change:
            def apply(doc: Doc) -> None:
                for name, end in (("baseline", 9000), ("proposed", 2000)):
                    attempts(doc, name)[0]["triggered_ms"] = 0
                    attempts(doc, name)[0]["jobs"][0].update(start_ms=0, end_ms=end)
                attempts(doc)[0]["receipt"] = {"status": "pass"}
                attempts(doc)[0]["jobs"].append({"id": "x", "scope": scope, "name": "extra", "start_ms": 0, "end_ms": 1000, "outcome": "passed"})
                doc["proposed"].update(side)
            return apply
        complete: Doc = {"coverage": {"local": "complete", "ci": "complete"}, "runner_profile": {"handoff": "linux-4cpu", "pr": "mac"}}
        for scope in (None, "unknown", "odd", 7):
            for side in ({}, complete):
                found = report("command-only", change(scope, **side))
                self.assertEqual(deltas(found)[2:], [None, None], scope)
                self.assertIn("scope_unverified", codes(found))
                self.assertEqual([c["scope"] for c in found["contributors"] if (c["view"], c["side"], c["runner_ms"]) == ("delivery", "proposed", 1000)], [None])
            self.assertIn("coverage_contradicted", codes(report("command-only", change(scope))))
            self.refused(self.beside({"scope": scope}), "unbound_failure")
        self.assertEqual(deltas(report("command-only", change("handoff"))), [-6000, -7000] * 2)
        self.assertEqual(deltas(report("command-only", change("pr", **complete)))[2:], [None, None])
        matched = {**complete, "runner_profile": "linux-4cpu"}
        self.assertEqual(deltas(report("command-only", change("pr", **matched)))[2:], [-6000, -7000])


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

    def test_a_rerun_still_replaces_the_job_of_its_own_run(self) -> None:
        def change(doc: Doc) -> None:
            attempts(doc)[0]["workflow"] = "ci"
            attempts(doc)[0]["jobs"].append({"id": "e", "name": "extra", "outcome": "failed", "start_ms": 0, "end_ms": 500})
            retry([lint(outcome="passed"), lint(id="e2", name="extra", outcome="passed")], workflow="absent")(doc)
        self.assertEqual(metrics(report(change=change), "recurring")[1], 6000 + 1000 + 1000)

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
        for change in ("customer-rollout", 42):
            for receipt, shown in (("customer-rollout", "receipt#1"), ("run-customer-rollout-2", "receipt#1"), ("mv-17", "mv-17")):
                found = report("command-only", local(receipt, change))
                self.assertEqual((found["protection"], found["attempts"][-1]["receipt"]), ("intact", shown))
                self.assertNotIn("customer-rollout", json.dumps(found))
        named = both(*(put(path, "customer-rollout") for path in ("change", "workstream", "unit", "policy.version", "policy.obligations.1.id",
                                                                  "baseline.policy_version", "proposed.policy_version", "proposed.runner_profile",
                                                                  "baseline.runner_profile", "policy.obligations.1.stage")))
        found = report(change=named)
        self.assertEqual(deltas(found), [2000, -3000, 2000, -3000])
        self.assertNotIn("customer-rollout", json.dumps(found))


if __name__ == "__main__":
    unittest.main()
