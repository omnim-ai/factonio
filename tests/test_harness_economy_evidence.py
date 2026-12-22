"""Verification economics: records that contradict each other, are listed again or state only part of a fact.

Each test pairs evidence that must not earn credit or a delta with its nearest valid neighbour. Kept fast, like
`tests.test_harness_economy`, whose example helpers it uses: `tools/mutation_check.py` reruns both once per mutant.
"""

from __future__ import annotations

import copy
import json
import unittest
from typing import Any, Callable, Optional

from tests.test_harness_economy import (
    ATTEMPT, DOCS, LINT, PROPOSED_XML, Doc, again, both, codes, deltas, metrics, owe, put, report, rerun, row, suite,
)
from factonio.foundation.registries import REPORT_PARSER_REGISTRY
from factonio.harness.economy_parts import inventory

DOCS_RULE = {"id": "docs", "version": "v1", "obligation": "unit-tests", "base_sha": "b" * 40, "when": {"docs": True}}
SECOND: Doc = {"attempt": 2, "run_attempt": 2, "receipt_id": "retry", "triggered_ms": 6000}
OTHER = "d" * 40
FRESH: Doc = {"id": "fresh", "start_ms": 6000, "end_ms": 8000}


def relist(**first: Any) -> Callable[[Doc], None]:
    """List both jobs again, unchanged, in a second attempt; ``first`` updates the first attempt afterwards."""
    return both(again(**SECOND, completed_ms=6500), lambda doc: doc["proposed"]["attempts"][0].update(first))


def retest(index: int = 0, **job: Any) -> Callable[[Doc], None]:
    """Really run one job again in a second attempt."""
    return again(**SECOND, jobs=(index,), job={**FRESH, **job})


class Refusing(unittest.TestCase):
    def refused(self, change: Callable[[Doc], Any], code: Optional[str] = None, name: str = "normal") -> Doc:
        found = report(name, change)
        self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), code)
        if code is not None:
            self.assertIn(code, codes(found))
        return found


class TestExclusiveEvidence(Refusing):
    """One execution answers one obligation, for one run of one workflow, in the context it states itself."""

    def test_overlapping_obligations_are_not_both_answered_by_one_job(self) -> None:
        named = both(put("baseline.attempts.0.workflow", "ci.yml"), put(ATTEMPT + "workflow", "ci.yml"))
        for change in (both(named, owe(workflow="ci.yml")), owe(trigger=None), owe(level="command"),
                       both(named, owe(workflow="ci.yml", trigger=None)),
                       owe(job="tests"), owe(job="tests", level="case", cases=[{"classname": "Suite", "name": "B"}])):
            self.refused(change, "obligation_repeated")
        self.assertEqual(report(change=both(named, put("policy.obligations.1.workflow", "ci.yml")))["protection"], "intact")
        failed = report(change=both(owe(trigger=None), put(LINT + "outcome", "failed")))
        self.assertEqual(failed["protection"], "failed")

        def split(doc: Doc) -> None:
            first = doc["policy"]["obligations"][0]
            doc["policy"]["obligations"].append({**first, "id": "b", "cases": [first["cases"].pop()]})
        self.assertEqual(report(change=split)["protection"], "intact")  # each case is its own observation

        def addition(doc: Doc) -> None:
            rows = doc["policy"]["obligations"]
            doc["proposed"]["inventory"] = [*rows, {**rows[1], "id": "twin", "trigger": None}]
        found = report(change=addition)
        self.assertEqual((row(found, "static-checks")["baseline"], row(found, "static-checks")["proposed"]), ("passed", "unknown"))

    def test_a_context_stated_by_a_job_or_receipt_outranks_the_side(self) -> None:
        inputs = DOCS["normal"]["proposed"]["inputs"]
        for key in inputs:
            self.refused(put(LINT + "inputs", {**inputs, key: "other"}), f"{key}_mismatch")
        self.refused(put(LINT + "inputs", {"plan": 7}), "plan_invalid")
        self.refused(put(LINT + "inputs", []), "plan_invalid")
        self.refused(put(LINT + "inputs", {"plan": "unknown"}), "plan_unverified")
        self.refused(both(put(LINT + "inputs", inputs), put(ATTEMPT + "jobs.0.inputs", {**inputs, "plan": "x"})), "mixed_executions")
        for field, value, code in (("head_sha", "abc", "head_sha_invalid"), ("base_sha", 5, "base_sha_invalid"),
                                   ("pr_number", 43, "mixed_executions"), ("repo", "example/other", "mixed_executions")):
            self.refused(put(LINT + field, value), code)
        same = {"inputs": inputs, "base_sha": "b" * 40, "head_sha": "c" * 40, "pr_number": 42, "repo": "example/project"}
        self.assertEqual(deltas(report(change=lambda d: d["proposed"]["attempts"][0]["jobs"][1].update(same))),
                         [2000, -3000, 2000, -3000])
        self.assertEqual(report(change=put(LINT + "run_id", "run-200"))["protection"], "intact")

    def test_a_failure_on_a_disputed_head_still_raises_a_doubt(self) -> None:
        for head in (OTHER, "abc"):
            disputed = both(retest(1, outcome="failed", head_sha=head), put("proposed.attempts.1.head_sha", "c" * 40))
            self.refused(disputed, "unbound_failure")

    def test_a_receipt_is_never_restamped_with_the_context_of_the_side(self) -> None:
        inputs = DOCS["command-only"]["proposed"]["inputs"]

        def receipt(hook: Optional[Doc] = None, **fields: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                attempt = doc["proposed"]["attempts"][0]
                del attempt["jobs"]
                attempt["receipt"] = {"hook_results": [{"name": "check", "ok": True, **(hook or {})}], **fields}
            return change
        for good in ({}, {"base_sha": "b" * 40, "inputs": inputs}, {"base_sha": None}):
            self.assertEqual(report("command-only", receipt(**good))["protection"], "intact", good)
        for good in ({"exit_code": 0}, {"outcome": "passed", "inputs": inputs}):
            self.assertEqual(report("command-only", receipt(good))["protection"], "intact", good)
        for fields, code in (({"base_sha": OTHER}, "base_sha_mismatch"), ({"inputs": {"plan": "other"}}, "plan_mismatch"),
                             ({"runner_profile": "mac"}, "runner_profile_mismatch"), ({"base_sha": "main"}, "base_sha_invalid"),
                             ({"exit_code": 1, "ok": True}, "conflicting_evidence")):
            self.refused(receipt(**fields), code, "command-only")
        for hook, code in (({"exit_code": 1}, "conflicting_evidence"), ({"conclusion": "failure"}, "conflicting_evidence"),
                           ({"ok": None, "exit_code": "0"}, "result_unrecognized"), ({"inputs": {"plan": "x"}}, "plan_mismatch"),
                           ({"base_sha": OTHER}, "base_sha_mismatch")):
            self.refused(receipt(hook), code, "command-only")

        def thinner(first: Doc, second: Doc) -> Callable[[Doc], None]:
            return both(receipt(**first), lambda d: d["proposed"]["attempts"].append(
                {**d["proposed"]["attempts"][0], "receipt": {"hook_results": [{"name": "check", "ok": True}], **second}}))
        self.refused(receipt(target_mode="pr"), "receipt_target_unverified", "command-only")
        for second in ({}, {"target_mode": "local"}, {"target_mode": "odd", "pr_number": 42}):
            self.refused(thinner({"target_mode": "pr"}, second), "receipt_target_unverified", "command-only")
        supplied = report("command-only", thinner({"target_mode": "pr"}, {"target_mode": "pr", "pr_number": 42}))
        self.assertEqual(supplied["protection"], "intact")

    def test_one_run_has_one_workflow(self) -> None:
        def owed(doc: Doc) -> None:
            for ob, name in zip(doc["policy"]["obligations"], ("tests.yml", "lint.yml"), strict=True):
                ob["workflow"] = name

        def split(second: Doc, same: bool = False, flip: bool = False) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                owed(doc)
                for name in ("baseline", "proposed"):
                    first = doc[name]["attempts"][0]
                    first["workflow"] = "tests.yml"
                    other = {**copy.deepcopy(first), "workflow": "lint.yml", "receipt_id": f"{name}-lint", "run_id": f"{name}-lint",
                             "jobs": [first["jobs"].pop()]}
                    if name == "proposed":
                        other.update({"run_id": first["run_id"], **second} if same else second)
                    doc[name]["attempts"].append(other)
                    if flip:
                        doc[name]["attempts"].reverse()
            return change
        self.assertEqual(deltas(report(change=split({}))), [2000, -3000, 2000, -3000])
        for second in ({}, {"attempt": 2, "run_attempt": 2}):
            for flip in (False, True):
                found = self.refused(split(second, same=True, flip=flip), "workflow_conflict")
                self.assertEqual({o["proposed"] for o in found["obligations"]}, {"unknown"})
        relabelled = both(put("policy.obligations.1.workflow", "ci.yml"), put("baseline.attempts.0.workflow", "ci.yml"),
                          put(ATTEMPT + "workflow", "other.yml"), put(LINT + "workflow", "ci.yml"))
        self.refused(relabelled, "workflow_conflict")
        self.assertEqual(report(change=both(relabelled, put(ATTEMPT + "workflow", "ci.yml")))["protection"], "intact")
        partial = both(put("policy.obligations.1.workflow", "ci.yml"), put("baseline.attempts.0.workflow", "ci.yml"),
                       again(workflow="ci.yml"))
        self.assertEqual(deltas(report(change=partial)), [2000, -3000, 2000, -3000])

    def test_a_dispute_inside_one_attempt_of_a_run_reaches_its_reruns(self) -> None:
        def change(field: str) -> Callable[[Doc], None]:
            return both(again(**{field: "x"}), put(ATTEMPT + "workflow", "ci.yml") if field == "workflow" else put("unit", "u"),
                        lambda d: d["proposed"]["attempts"].append({**rerun(), "workflow": "ci.yml"}))
        for field in ("trigger", "workflow"):
            self.refused(change(field), f"{field}_conflict")
        self.refused(both(again(), put(ATTEMPT + "trigger", [5])), "trigger_conflict")

    def test_an_alias_never_hides_what_both_sides_claim(self) -> None:
        shared = both(put("baseline.attempts.0.run_id", None), put("baseline.attempts.0.receipt_id", "receipt-run-200-1"))
        self.refused(shared, "shared_execution")
        for alias in ("alias", "zz", "0"):
            self.refused(both(shared, again(receipt_id=alias)), "shared_execution")

        def named(doc: Doc) -> None:
            shared(doc)
            doc["baseline"]["attempts"].append({**copy.deepcopy(doc["baseline"]["attempts"][0]), "run_id": "run-100"})
        self.refused(named, "shared_execution")
        self.refused(both(put("baseline.attempts.0.run_id", "run-200"), put(ATTEMPT + "run_attempt", 2)), "shared_execution")


    def test_one_receipt_is_no_evidence_for_two_runs(self) -> None:
        def other(**fields: Any) -> Callable[[Doc], None]:
            return lambda d: d["proposed"]["attempts"].append({**rerun(), "run_id": "run-9", "run_attempt": 1, **fields})
        self.refused(other(receipt_id="receipt-run-200-1"), "shared_receipt")
        self.assertEqual(report(change=other())["protection"], "intact")
        self.assertEqual(report(change=other(receipt_id="receipt-run-200-1", run_id="run-200", run_attempt=2))["protection"], "intact")


class TestRelistedJobs(Refusing):
    """A later attempt that lists a job again neither runs it again nor lends it another context."""

    def test_unchanged_jobs_of_a_sound_attempt_keep_their_credit(self) -> None:
        for change in (relist(), both(relist(), put("proposed.attempts.1.jobs.0.id", "listed-again"))):
            found = report(change=change)
            self.assertEqual((found["protection"], metrics(found, "delivery")[1]), ("intact", 12000))
            self.assertEqual(metrics(found, "recurring")[1:5:3], (12000, None))

    def test_contradictory_listings_of_one_job_prove_nothing(self) -> None:
        for xml in (suite(("A", "failed"), ("B", "passed")), suite(("A", "skipped"), ("B", "passed"))):
            for other in ([], [put("proposed.attempts.1.jobs.0.id", "listed-again")]):
                self.refused(both(relist(), put(PROPOSED_XML, xml), *other), "relisted_conflict")
        for field, value in (("outcome", "failed"), ("start_ms", 5), ("end_ms", 5000), ("name", "lint")):
            self.refused(both(relist(), put(ATTEMPT + "jobs.0." + field, value)), "relisted_conflict")
        recovered = report(change=both(retest(), put(PROPOSED_XML, suite(("A", "failed"), ("B", "passed")))))
        self.assertEqual((recovered["protection"], recovered["history"][1]["first_outcome"]), ("intact", "failed"))
        same_doubt = both(put(PROPOSED_XML, suite(("A", "passed"), ("B", "passed"))), retest(exit_code=1), lambda d: d["proposed"][
            "attempts"].append({**copy.deepcopy(d["proposed"]["attempts"][1]), "attempt": 3, "run_attempt": 3, "receipt_id": "3",
                                "triggered_ms": 9000, "completed_ms": 9100}))
        self.refused(same_doubt, "conflicting_evidence")
        later = report(change=both(relist(), put(PROPOSED_XML, suite(("A", "failed"), ("B", "passed"))), lambda d: d["proposed"][
            "attempts"].append({**rerun(), "attempt": 3, "run_attempt": 3, "triggered_ms": 6000})))
        self.assertEqual(later["protection"], "intact")

    def test_a_listing_that_leaves_quarantine_out_does_not_clear_it(self) -> None:
        listed = put(ATTEMPT + "jobs.0.quarantined_cases", [{"classname": "Suite", "name": "A"}])
        self.refused(both(relist(), listed), "case_quarantined")
        self.refused(both(relist(), put(ATTEMPT + "jobs.0.quarantined_cases", [True])), "quarantine_unreadable")

    def test_a_new_wrapper_lends_no_context_to_earlier_work(self) -> None:
        inputs = DOCS["normal"]["proposed"]["inputs"]
        for first in ({"head_sha": OTHER}, {"base_sha": OTHER}, {"inputs": {**inputs, "plan": "other"}}, {"policy_version": "v0"},
                      {"runner_profile": "mac"}, {"context": None}, {"ok": False}, {"outcome": "failed"}, {"change": 7}):
            for only in ([], [lambda d: d["proposed"]["attempts"][1]["jobs"][1].update({**FRESH, "end_ms": 6500})]):
                found = self.refused(both(relist(**first), *only), "carried_unbound")
                self.assertEqual(row(found, "unit-tests")["proposed"], "unknown", first)
        fresh = both(put(ATTEMPT + "head_sha", OTHER), lambda d: d["proposed"]["attempts"].append({**rerun(), "head_sha": "c" * 40}))
        self.assertEqual(report(change=fresh)["protection"], "intact")

    def test_time_of_an_earlier_session_runner_is_not_charged_job_by_job(self) -> None:
        for runner in ("host", True):
            session = lambda d, runner=runner: d["proposed"]["attempts"][0].update(runner_id=runner, start_ms=0, end_ms=6000)
            found = report(change=both(relist(), session))
            self.assertEqual([metrics(found, view)[1] for view in ("recurring", "delivery")], [None, None])

    def test_listing_everything_again_does_not_settle_an_open_attempt(self) -> None:
        def third(doc: Doc) -> None:
            relist()(doc)
            last = {**copy.deepcopy(doc["proposed"]["attempts"][0]), "attempt": 3, "run_attempt": 3, "receipt_id": "3"}
            doc["proposed"]["attempts"].append({**last, "triggered_ms": 7000, "completed_ms": 7100})
        self.assertEqual(report(change=third)["protection"], "intact")
        for field, value in (("outcome", "failed"), ("outcome", "not_run"), ("ok", False)):
            self.refused(both(third, put(f"proposed.attempts.1.{field}", value)), "carried_unbound")

    def test_a_blank_in_one_listing_is_filled_by_the_other(self) -> None:
        for path in (PROPOSED_XML, LINT + "outcome", LINT + "start_ms"):
            self.assertEqual(report(change=both(relist(), put(path, None)))["protection"], "intact", path)


class TestGoverningEvidence(Refusing):
    """What an earlier attempt left open or failed stays so until a completed result settles that very check."""

    RED = suite(("A", "failed"), ("B", "passed"))
    SKIP = suite(("A", "skipped"), ("B", "passed"))

    def test_an_exclusion_never_covers_an_observed_failure(self) -> None:
        def change(first: str, outcome: str = "skipped", gone: bool = False) -> Callable[[Doc], None]:
            def apply(doc: Doc) -> None:
                doc["policy"]["rules"] = [DOCS_RULE]
                doc["proposed"]["facts"] = doc["baseline"]["facts"] = {"docs": True}
                del doc["baseline"]["attempts"][0]["jobs"][0]
                put(PROPOSED_XML, first)(doc)
                second = rerun()
                second["jobs"][0].update(outcome=outcome)
                del second["jobs"][0]["junit_xml"]
                doc["proposed"]["attempts"].append(second)
                if gone:
                    doc["proposed"]["attempts"].pop(0)
                    second.update(attempt=1, run_attempt=1)
            return apply
        for xml, status in ((self.RED, "failed"), (self.SKIP, "skipped")):
            found = self.refused(change(xml))
            self.assertEqual([f["obligation"] for a in found["attempts"][1:] for f in a["findings"]][:1], ["unit-tests"])
            self.assertEqual((found["history"][1]["first_outcome"], found["history"][1]["failed"]), (status, int(status == "failed")))
        absent = report(change=change(self.RED, gone=True))
        self.assertEqual((row(absent, "unit-tests")["proposed"], absent["protection"]), ("not_applicable", "intact"))
        self.assertEqual(absent["attempts"][-1]["findings"], [])

    def test_a_completed_result_without_a_usable_status_governs(self) -> None:
        for outcome in ("neutral", None, ["passed"]):
            found = self.refused(retest(outcome=outcome, junit_xml=self.SKIP))
            self.assertEqual(row(found, "unit-tests")["cases"][0]["proposed"], "skipped")
            self.refused(retest(1, outcome=outcome))
        self.refused(retest(outcome="not_run"), "execution_conflict")
        self.assertEqual(report(change=retest(1, outcome=None, start_ms=None, end_ms=None))["protection"], "intact")
        self.assertEqual(report(change=retest())["protection"], "intact")
        self.assertEqual(report(change=retest(1, outcome="cancelled"))["protection"], "intact")

    def test_a_partial_retry_does_not_settle_doubts_about_the_rest(self) -> None:
        quarantine = put(ATTEMPT + "jobs.0.quarantined_cases", [True])
        self.refused(both(retest(1), quarantine), "quarantine_unreadable")
        self.assertEqual(report(change=both(retest(0, quarantined_cases=None), quarantine))["protection"], "intact")
        for field, value, code in (("ok", False, "conflicting_evidence"), ("outcome", "failed", "unattributed_failure"),
                                   ("outcome", "odd", "result_unrecognized"), ("outcome", "not_run", "execution_conflict")):
            for index in (0, 1):
                self.refused(both(retest(index), put(ATTEMPT + field, value)), code)
            whole = both(put(ATTEMPT + field, value), lambda d: d["proposed"]["attempts"].append({**rerun(), "ok": None, "outcome": "passed"}))
            self.assertEqual(report(change=whole)["protection"], "intact", value)

    def test_no_repetition_settles_an_unreadable_or_disputed_statement(self) -> None:
        self.refused(again(outcome="neutral"), "conflicting_evidence")
        self.refused(again(job={"outcome": "neutral"}), "conflicting_evidence")
        self.assertEqual(report(change=again(outcome=None))["protection"], "intact")
        self.refused(both(again(), put(PROPOSED_XML, "<")), "case_evidence_invalid")
        self.refused(both(again(), put(ATTEMPT + "base_sha", "main")), "base_sha_invalid")

        def batches(outside: bool) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                attempt = doc["proposed"]["attempts"][0]
                attempt["jobs"][1]["batch"] = 1
                attempt["jobs"].append({**attempt["jobs"][1], "batch": 2})
                extra = {**copy.deepcopy(attempt), "jobs": [copy.deepcopy(attempt["jobs"][1])]}
                doc["proposed"]["attempts"] += [extra] if outside else []
            return change
        for outside in (False, True):
            found = report(change=batches(outside))
            self.assertNotIn("batch", found["attempts"][-1]["jobs"][0])
            self.assertIn("conflicting_detail", codes(found))
        agreed = report(change=both(put(LINT + "batch", 1), again()))
        self.assertEqual(agreed["attempts"][-1]["jobs"][0]["batch"], 1)
        for times, shown in (({"created_at": "soon"}, None), ({"queued_ms": 0, "start_ms": 5, "queue_ms": 9}, None), ({"queue_ms": 9}, 9),
                             ({"queued_ms": 0, "start_ms": 5, "queue_ms": 5}, 5), ({"queued_ms": 7, "start_ms": 5}, None),
                             ({"duration_s": 1, "execution_ms": 5}, None)):
            found = report(change=lambda d, times=times: d["proposed"]["attempts"][0]["jobs"][1].update(times))
            job = next(j for j in found["attempts"][-1]["jobs"] if j["job"] == "static-checks")
            self.assertEqual((job.get("queue_ms"), "execution_ms" in job), (shown, False), times)
            self.assertEqual("detail_unreadable" in codes(found), shown is None and times.get("queued_ms") != 7, times)
        unusable = report(change=both(put(LINT + "queue_ms", -1), again(job={"queue_ms": 5, "batch": "x"})))
        self.assertLessEqual({"detail_unreadable"}, codes(unusable))
        self.assertFalse({"queue_ms", "batch"} & {*unusable["attempts"][-1]["jobs"][0]})

    def test_a_case_newly_required_under_a_prior_id_is_judged_on_its_own(self) -> None:
        def head(xml: Optional[str] = None, index: int = 0, **fields: Any) -> Doc:
            def change(doc: Doc) -> None:
                rows = doc["proposed"]["inventory"] = copy.deepcopy(doc["policy"]["obligations"])
                rows[index].update(fields or {"cases": [*rows[0]["cases"], {"classname": "Suite", "name": "C"}]})
                if xml is not None:
                    put(PROPOSED_XML, xml)(doc)
            return report(change=change)
        clean = (("A", "passed"), ("B", "passed"))
        for xml, status, protection in ((None, "unknown", "insufficient_evidence"), (suite(*clean, ("C", "skipped")), "skipped", "insufficient_evidence"),
                                        (suite(*clean, ("C", "failed")), "failed", "failed"), (suite(*clean, ("C", "passed")), "passed", "intact")):
            found = head(xml)
            added = row(found, "unit-tests:added")
            self.assertEqual((added["proposed"], [c["case"] for c in added["cases"]], found["protection"]), (status, ["Suite.C"], protection))
            self.assertEqual((row(found, "unit-tests")["proposed"], deltas(found)), ("passed", [None] * 4))
            self.assertEqual(found["inventory_changes"], [{"obligation": "unit-tests", "change": "changed"},
                                                          {"obligation": "unit-tests:added", "change": "added"}])
            self.assertNotIn("baseline_protection_insufficient_evidence", found["delivery"]["runner_ms"]["reason_codes"])
        self.assertEqual(row(head(index=1, job="other"), "static-checks:added")["proposed"], "unknown")
        self.assertEqual(row(head(index=1, shard=[]), "static-checks:added")["evidence"]["proposed"]["reason"], "unresolved_identity")
        self.assertEqual([o["id"] for o in head(index=1, required=False)["obligations"]], ["static-checks", "unit-tests"])

        def raised(doc: Doc) -> None:
            doc["proposed"]["inventory"] = copy.deepcopy(doc["policy"]["obligations"])
            doc["policy"]["obligations"][1]["required"] = False
            doc["proposed"]["attempts"][0]["jobs"].pop()
        self.assertEqual(report(change=raised)["protection"], "insufficient_evidence")

    def test_a_policy_is_only_order_free_where_order_means_nothing(self) -> None:
        def sequence(*order: str) -> Callable[[Doc], None]:
            rule = {**DOCS_RULE, "when": {"sequence": list(order)}}
            return both(put("policy.rules", [rule]), put("proposed.facts", {"sequence": ["B", "A"]}),
                        lambda d: d["proposed"]["attempts"][0]["jobs"].pop(0))
        mark = report(change=sequence("A", "B"))["comparison"]["policy_fingerprint"]
        self.assertNotEqual(report(change=sequence("B", "A"))["comparison"]["policy_fingerprint"], mark)
        self.assertEqual(report(change=both(sequence("B", "A"), put("policy.fingerprint", mark)))["protection"], "insufficient_evidence")

        def reorder(doc: Doc) -> None:
            doc["policy"]["obligations"].reverse()
            doc["policy"]["obligations"][1]["cases"].reverse()
        self.assertEqual(report(change=reorder)["comparison"]["policy_fingerprint"], report()["comparison"]["policy_fingerprint"])

    def test_only_a_boolean_states_that_a_policy_is_complete(self) -> None:
        for value in ("false", "true", 0, 1, [], False):
            self.assertIn("inventory_incomplete", report(change=put("policy.complete", value))["recurring"]["runner_ms"]["reason_codes"])
        for value in (True, None):
            self.assertEqual(report(change=put("policy.complete", value))["protection"], "intact")


class TestKnownTimes(Refusing):
    """Each known boundary counts on its own: a missing one never hides what the other contradicts."""

    def test_a_child_with_one_known_boundary_outside_is_not_covered(self) -> None:
        under = put(ATTEMPT + "jobs.0.parent", "200-lint")
        for start, end, parent_end, cost in ((None, 6000, 1, None), (5000, None, 1, None), (None, 1, 6000, 6000), (5, None, 6000, 6000),
                                             (0, 1, 6000, 6000), (None, None, 6000, 6000)):
            found = report(change=both(under, put(LINT + "end_ms", parent_end), put(ATTEMPT + "jobs.0.start_ms", start),
                                       put(ATTEMPT + "jobs.0.end_ms", end)))
            self.assertEqual((found["delivery"]["runner_ms"]["proposed"], "child_unresolved" in codes(found)), (cost, cost is None), (start, end))

    def test_a_partial_record_can_dispute_a_boundary(self) -> None:
        def second(**times: Any) -> Doc:
            return report(change=lambda d: d["proposed"]["attempts"][0]["jobs"].append({**d["proposed"]["attempts"][0]["jobs"][1], **times}))
        self.assertEqual(deltas(second(start_ms=5000, end_ms=None)), [None, -3000, None, -3000])
        self.assertEqual(deltas(second(start_ms=None, end_ms=1000)), [None] * 4)
        for times in ({"start_ms": None}, {"end_ms": None}, {"start_ms": 0.0}):
            self.assertEqual(deltas(second(**times)), [2000, -3000, 2000, -3000])
        session = both(put(ATTEMPT + "runner_id", "host"), put(ATTEMPT + "start_ms", 0), put(ATTEMPT + "end_ms", 6000))
        self.assertIsNone(report(change=both(session, again(start_ms=5, end_ms=None)))["delivery"]["runner_ms"]["proposed"])

    def test_nothing_measured_may_precede_its_trigger(self) -> None:
        def session(trigger: Any, **times: Any) -> list[Any]:
            def change(doc: Doc) -> None:
                attempt = doc["proposed"]["attempts"][0]
                attempt.update(runner_id="host", start_ms=0, end_ms=6000, triggered_ms=trigger, **times)
                for job in attempt["jobs"]:
                    del job["start_ms"], job["end_ms"]
            return metrics(report(change=change), "delivery")[1::3]
        self.assertEqual((session(0), session(6000), session(5)), ((6000, 6000), (6000, None), (6000, None)))
        self.assertEqual(session(6000, completed_ms=9000), (6000, None))

        def open_ended(trigger: Any, start: Any = 0) -> Any:
            def change(doc: Doc) -> None:
                doc["proposed"]["attempts"][0].update(triggered_ms=trigger, completed_ms=6000)
                for job in doc["proposed"]["attempts"][0]["jobs"]:
                    job.update(start_ms=start, end_ms=None)
            return metrics(report(change=change), "delivery")[4]
        self.assertEqual([open_ended(0), open_ended(6000), open_ended(6000, None), open_ended(0, 7000), open_ended(6000, 6000)],
                         [6000, None, None, None, 0])

    def test_no_known_time_may_contradict_the_attempt_order(self) -> None:
        def pair(first: Doc, second: Doc) -> Callable[[Doc], None]:
            """Attempt 1 fails lint, attempt 2 (another run) passes it: ``[trigger, start, end]`` each."""
            def change(doc: Doc) -> None:
                one = doc["proposed"]["attempts"][0]
                two = copy.deepcopy(one)
                two.update(attempt=2, run_id="second", receipt_id="second")
                for attempt, times, uid in ((one, first, "a"), (two, second, "b")):
                    attempt.update(triggered_ms=times[0], outcome=None)
                    for job in attempt["jobs"]:
                        job.update(id=f"{uid}-{job['name']}", start_ms=times[1], end_ms=times[2])
                one["jobs"][1]["outcome"] = "failed"
                doc["proposed"]["attempts"].append(two)
            return change
        for first, second in (([2000, 2000, 6000], [None, 0, 1000]), ([7000, 7000, 8000], [None, 0, 6000]),
                              ([7000, 7000, 8000], [None, None, 6000]), ([7000, None, None], [None, 0, None]),
                              ([None, 7000, 8000], [0, 0, 6000]), ([None, 7000, None], [None, None, 6000]),
                              ([None, None, 8000], [0, 0, 6000]), ([None, 0, 8000], [None, 1, 6000]), ([5, 5, 6], [4, 6, 7])):
            found = self.refused(pair(first, second), "order_conflict")
            self.assertEqual({found["history"][1][k] for k in ("first_outcome", "final_outcome")}, {"unknown"})
        for first, second in (([0, 0, 2000], [2000, 2000, 6000]), ([0, 0, 2000], [None, 2000, 6000]), ([None, 0, 2000], [2000, 2000, 6000]),
                              ([None, 0, 2000], [None, None, 6000]), ([0, 100, 9000], [50, 60, 200]), ([None, None, None], [0, 0, 1])):
            self.assertEqual(report(change=pair(first, second))["protection"], "intact", (first, second))

    def test_recurring_compares_the_optional_work_of_the_runs_it_measures(self) -> None:
        optional = put("policy.obligations.1.required", False)
        found = report(change=both(optional, retest()))
        self.assertEqual([found[view]["runner_ms"]["reason_codes"] for view in ("recurring", "delivery")], [["owed_work_changed"], []])
        both_again = report(change=both(optional, lambda d: d["proposed"]["attempts"].append(rerun())))
        self.assertEqual(metrics(both_again, "recurring")[2], 2000)
        self.assertEqual(both_again["delivery"]["runner_ms"]["proposed"], 24000)

    def test_coverage_none_is_contradicted_by_work_of_that_source(self) -> None:
        found = report(change=put("proposed.coverage.ci", "none"))
        self.assertEqual((deltas(found), found["comparison"]["coverage"]["proposed"]["ci"]), ([2000, -3000, None, None], "unknown"))
        self.assertIn("coverage_contradicted", codes(found))
        local = report("command-only", put("proposed.coverage.local", "none"))
        self.assertIn("coverage_contradicted", codes(local))
        self.assertNotIn("coverage_contradicted", codes(report("command-only")))


class TestStrictCases(Refusing):
    def xml(self, child: str = "", inside: str = "", root: str = "") -> str:
        """Case A with ``child``, and B either directly in the suite or ``inside`` another element."""
        b = "<testcase classname='Suite' name='B'/>"
        b = f"<{inside}>{b}</{inside}>" if inside else b
        return f"<testsuite{root}><testcase classname='Suite' name='A'>{child}</testcase>{b}</testsuite>"

    def test_an_adverse_child_counts_under_any_prefix(self) -> None:
        spaces = " xmlns='urn:junit' xmlns:j='urn:junit'"
        for tag, status in (("failure", "failed"), ("error", "failed"), ("skipped", "skipped")):
            for name, root in ((tag, ""), (tag, spaces), (f"j:{tag}", spaces), (f"x:{tag}", " xmlns:x='urn:other'")):
                found = report(change=put(PROPOSED_XML, self.xml(f"<{name}/>", root=root)))
                self.assertEqual((row(found, "unit-tests")["cases"][0]["proposed"], deltas(found)), (status, [None] * 4), name)
        self.assertEqual(report(change=put(PROPOSED_XML, self.xml(root=spaces)))["protection"], "intact")
        everywhere = self.xml(root=spaces).replace("<test", "<j:test").replace("</test", "</j:test")
        self.assertEqual(report(change=put(PROPOSED_XML, everywhere))["protection"], "intact")
        self.refused(put(PROPOSED_XML, self.xml("<j:failure/>")), "case_evidence_invalid")  # an undeclared prefix
        self.refused(put(PROPOSED_XML, self.xml(root=" xmlns:x='u'").replace("<testcase", "<x:testcase").replace(
            "</testcase", "</x:testcase")), "case_not_reported")
        stated = put(PROPOSED_XML, self.xml(root=" xmlns:x='u'").replace("name='A'", "name='A' x:status='failed'"))
        self.assertEqual(report(change=stated)["protection"], "failed")

    def test_only_a_direct_child_of_a_suite_is_a_result(self) -> None:
        for inside in ("system-out", "system-err", "properties", "testcase", "odd"):
            self.refused(put(PROPOSED_XML, self.xml(inside=inside)), "case_not_reported")
        nested = self.xml().replace("<testsuite>", "<testsuite><system-out><testsuite>").replace("</testsuite>", "</testsuite></system-out></testsuite>")
        self.refused(put(PROPOSED_XML, nested), "case_not_reported")
        self.refused(put(PROPOSED_XML, self.xml().replace("testsuite", "testsuites")), "case_not_reported")
        for good in (f"<testsuites>{self.xml()}</testsuites>", self.xml(inside="testsuite")):
            self.assertEqual(report(change=put(PROPOSED_XML, good))["protection"], "intact")

    def test_a_failure_recorded_beside_a_pass_is_kept(self) -> None:
        for tag in ("flakyFailure", "flakyError", "rerunFailure", "rerunError", "rerun"):
            xml = self.xml(f"<{tag} type='E' message='private words'><stackTrace>x</stackTrace></{tag}>")
            found = self.refused(put(PROPOSED_XML, xml), "case_rerun")
            self.assertEqual([found["history"][1][k] for k in ("first_outcome", "final_outcome", "failed")], ["failed", "unknown", 1])
            self.assertNotIn("private", json.dumps(found))
            recovered = report(change=both(put(PROPOSED_XML, xml), lambda d: d["proposed"]["attempts"].append(rerun())))
            self.assertEqual([recovered["history"][1][k] for k in ("first_outcome", "final_outcome", "failed", "retries")],
                             ["failed", "passed", 1, 1])
            self.assertEqual(recovered["protection"], "intact")
            self.assertIn("superseded_result", codes(recovered))
        twice = self.refused(put(PROPOSED_XML, suite(("A", "failed"), ("A", "passed"), ("B", "passed"))), "ambiguous_case")
        self.assertEqual(twice["history"][1]["first_outcome"], "failed")
        red = report(change=put(PROPOSED_XML, self.xml("<failure/><rerunFailure/>")))
        self.assertEqual((red["protection"], red["history"][1]["final_outcome"]), ("failed", "failed"))
        report_words = REPORT_PARSER_REGISTRY.get("junit").parse(self.xml("<flakyFailure/>").encode()).metrics
        self.assertEqual((report_words["passed"], report_words["failures"]), (2, 0))  # the report gate keeps its own contract


class TestInventoryNames(unittest.TestCase):
    def test_free_text_job_and_stage_names_are_never_shown(self) -> None:
        for name in ("run python /home/zebra/x.py", "unit (zebra)", "zebra words", "a/zebra", "zebra@example.org"):
            found = inventory.summarize([inventory.gitlab_inventory({name: {"script": "x", "stage": name}, "lint": {"script": "x", "stage": "build"}}),
                                         inventory.github_inventory("ci.yml", {"on": "push", "jobs": {name: {}}}),
                                         inventory.harness_inventory([{"name": name}])])
            self.assertNotIn("zebra", json.dumps(found))
            self.assertEqual([(r["job"], r["stage"]) for r in found["inventory"] if r["id"] == "ci:gitlab:lint:pipeline"], [("lint", "build")])
            self.assertEqual(sum(g["code"] == "name_withheld" for g in found["gaps"]), 3)

    def test_the_order_of_matrix_axes_does_not_rename_a_shard(self) -> None:
        def ids(matrix: Doc) -> list[str]:
            doc = {"on": "push", "jobs": {"build": {"strategy": {"matrix": matrix}}}}
            return sorted(r["id"] for r in inventory.github_inventory("ci.yml", doc).rows)
        self.assertEqual(ids({"os": ["linux"], "n": [1]}), ["ci:ci.yml:build[n=1,os=linux]:push"])
        self.assertEqual(ids({"os": ["linux", "mac"], "n": [1, 2]}), ids({"n": [2, 1], "os": ["mac", "linux"]}))
        self.assertEqual(len(ids({"os": ["linux", "mac"], "n": [1, 2]})), 4)


if __name__ == "__main__":
    unittest.main()
