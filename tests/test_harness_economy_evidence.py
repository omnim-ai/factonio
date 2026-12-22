"""Verification economics: records that contradict each other, are listed again or state only part of a fact.

Each test pairs evidence that must not earn credit or a delta with its nearest valid neighbour. Kept fast, like
`tests.test_harness_economy`, whose example helpers it uses: `tools/mutation_check.py` reruns both once per mutant.
"""

from __future__ import annotations

import copy
import itertools
import json
import random
import unittest
from typing import Any, Callable, Optional

from tests.test_harness_economy import (
    ATTEMPT, DOCS, LINT, PROPOSED_XML, Doc, Refusing, again, both, codes, deltas, example, metrics, owe, put, report, rerun, row, suite,
)
from factonio.foundation.registries import REPORT_PARSER_REGISTRY
from factonio.harness.economy import evaluate_economy
from factonio.harness.economy_parts import inventory

DOCS_RULE = {"id": "docs", "version": "v1", "obligation": "unit-tests", "base_sha": "b" * 40, "when": {"docs": True}}
SECOND: Doc = {"attempt": 2, "run_attempt": 2, "receipt_id": "retry", "triggered_ms": 6000}
OTHER = "d" * 40
FRESH: Doc = {"id": "fresh", "start_ms": 6000, "end_ms": 8000}


STEP: Doc = {"id": "step", "name": "step", "outcome": "passed", "start_ms": 0, "end_ms": 0}


def stepped(change: Callable[[Doc], Any]) -> Callable[[Doc], None]:
    """``change``, with an instant job of its own in the attempt it adds: one that only lists work again has no result."""
    def ran(doc: Doc) -> None:
        change(doc)
        last = doc["proposed"]["attempts"][-1]
        now = last["triggered_ms"]
        last["jobs"].append({**STEP, "id": f"step-{last['attempt']}", "start_ms": now, "end_ms": now})
    return ran


def relist(**first: Any) -> Callable[[Doc], None]:
    """List both jobs again, unchanged, in a second attempt; ``first`` updates the first attempt afterwards."""
    return both(stepped(again(**SECOND, completed_ms=6500)), lambda doc: doc["proposed"]["attempts"][0].update(first))


def retest(index: int = 0, **job: Any) -> Callable[[Doc], None]:
    """Really run one job again in a second attempt."""
    return again(**SECOND, jobs=(index,), job={**FRESH, **job})


def stopped(index: int = 0, **job: Any) -> Callable[[Doc], None]:
    """A second attempt that was cancelled, as was the one job it ran again."""
    return both(retest(index, outcome="cancelled", **job), put("proposed.attempts.1.outcome", "cancelled"))


class TestExclusiveEvidence(Refusing):
    """One execution answers one obligation, for one run of one workflow, in the context it states itself."""

    def test_overlapping_obligations_are_not_both_answered_by_one_job(self) -> None:
        named = both(put("baseline.attempts.0.workflow", "ci.yml"), put(ATTEMPT + "workflow", "ci.yml"))
        silent = lambda d: d["policy"]["obligations"][-1].pop("trigger")
        self.refused(owe(trigger=None), "unresolved_trigger")  # a null is no wildcard, an absent one is
        for change in (both(named, owe(workflow="ci.yml")), both(owe(), silent), owe(level="command"),
                       both(named, owe(workflow="ci.yml"), silent),
                       owe(job="tests"), owe(job="tests", level="case", cases=[{"classname": "Suite", "name": "B"}])):
            self.refused(change, "obligation_repeated")
        self.assertEqual(report(change=both(named, put("policy.obligations.1.workflow", "ci.yml")))["protection"], "intact")
        failed = report(change=both(owe(), silent, put(LINT + "outcome", "failed")))
        self.assertEqual(failed["protection"], "failed")

        def split(doc: Doc) -> None:
            first = doc["policy"]["obligations"][0]
            doc["policy"]["obligations"].append({**first, "id": "b", "cases": [first["cases"].pop()]})
        self.assertEqual(report(change=split)["protection"], "intact")  # each case is its own observation

        def addition(doc: Doc) -> None:
            rows = doc["policy"]["obligations"]
            doc["proposed"]["inventory"] = [*rows, {k: v for k, v in {**rows[1], "id": "twin"}.items() if k != "trigger"}]
        found = report(change=addition)
        self.assertEqual((row(found, "static-checks")["baseline"], row(found, "static-checks")["proposed"]), ("passed", "unknown"))

    def test_a_context_stated_by_a_job_or_receipt_outranks_the_side(self) -> None:
        inputs = DOCS["normal"]["proposed"]["inputs"]
        for key in inputs:
            self.refused(put(ATTEMPT + "inputs", {**inputs, key: "other"}), f"{key}_mismatch")
            self.refused(put(LINT + "inputs", {**inputs, key: "other"}), "mixed_executions")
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
            self.refused(disputed, "mixed_executions" if head == OTHER else "head_sha_invalid")
        self.assertEqual(report(change=retest(1, outcome="failed", head_sha="c" * 40))["protection"], "failed")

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
        for fields, code in (({"base_sha": OTHER}, "mixed_executions"), ({"inputs": {"plan": "other"}}, "mixed_executions"),
                             ({"runner_profile": "mac"}, "mixed_executions"), ({"base_sha": "main"}, "base_sha_invalid"),
                             ({"exit_code": 1, "ok": True}, "conflicting_evidence")):
            self.refused(receipt(**fields), code, "command-only")
        for hook, code in (({"exit_code": 1}, "conflicting_evidence"), ({"conclusion": "failure"}, "conflicting_evidence"),
                           ({"ok": None, "exit_code": "0"}, "result_unrecognized"), ({"inputs": {"plan": "x"}}, "mixed_executions"),
                           ({"base_sha": OTHER}, "mixed_executions")):
            self.refused(receipt(hook), code, "command-only")

        def thinner(first: Doc, second: Doc) -> Callable[[Doc], None]:
            return both(receipt(**first), lambda d: d["proposed"]["attempts"].append(
                {**d["proposed"]["attempts"][0], "receipt": {"hook_results": [{"name": "check", "ok": True}], **second}}))
        self.refused(receipt(target_mode="pr"), "receipt_target_unverified", "command-only")
        for second in ({}, {"target_mode": "local"}, {"target_mode": "odd", "pr_number": 42}, {"target_mode": "pr", "pr_number": 42}):
            self.refused(thinner({"target_mode": "pr"}, second), "receipt_target_unverified", "command-only")
        supplied = report("command-only", thinner({"target_mode": "pr", "pr_number": 42}, {}))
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
                found = self.refused(split(second, same=True, flip=flip), "workflow_conflict" if second else "conflicting_records")
                self.assertEqual({o["proposed"] for o in found["obligations"]}, {"unknown"})
        relabelled = both(put("policy.obligations.1.workflow", "ci.yml"), put("baseline.attempts.0.workflow", "ci.yml"),
                          put(ATTEMPT + "workflow", "other.yml"), put(LINT + "workflow", "ci.yml"))
        self.refused(relabelled, "mixed_executions")
        self.assertEqual(report(change=both(relabelled, put(ATTEMPT + "workflow", "ci.yml")))["protection"], "intact")
        partial = both(put("policy.obligations.1.workflow", "ci.yml"), put("baseline.attempts.0.workflow", "ci.yml"),
                       again(workflow="ci.yml"))
        self.assertEqual(deltas(report(change=partial)), [2000, -3000, 2000, -3000])

    def test_a_dispute_inside_one_attempt_of_a_run_reaches_its_reruns(self) -> None:
        def change(field: str) -> Callable[[Doc], None]:
            return both(again(**{field: "x"}), put(ATTEMPT + "workflow", "ci.yml") if field == "workflow" else put("unit", "u"),
                        lambda d: d["proposed"]["attempts"].append({**rerun(), "workflow": "ci.yml"}))
        for field in ("trigger", "workflow"):
            self.refused(change(field), "conflicting_records")
        self.refused(both(again(), put(ATTEMPT + "trigger", [5])), "trigger_invalid")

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
        found = report(change=relist())
        self.assertEqual((found["protection"], metrics(found, "delivery")[1]), ("intact", 12000))
        self.assertEqual(metrics(found, "recurring")[1:5:3], (12000, None))
        self.refused(both(relist(), put("proposed.attempts.1.jobs.0.id", "listed-again")), "order_conflict")  # that would be other work

    def test_contradictory_listings_of_one_job_prove_nothing(self) -> None:
        for xml in (suite(("A", "failed"), ("B", "passed")), suite(("A", "skipped"), ("B", "passed"))):
            self.refused(both(relist(), put(PROPOSED_XML, xml)), "relisted_conflict")
        for field, value in (("outcome", "failed"), ("start_ms", 5), ("end_ms", 5000), ("name", "lint")):
            self.refused(both(relist(), put(ATTEMPT + "jobs.0." + field, value)), "relisted_conflict")
        recovered = report(change=both(retest(), put(PROPOSED_XML, suite(("A", "failed"), ("B", "passed")))))
        self.assertEqual((recovered["protection"], recovered["history"][1]["first_outcome"]), ("intact", "failed"))
        same_doubt = both(put(PROPOSED_XML, suite(("A", "passed"), ("B", "passed"))), retest(exit_code=1), stepped(lambda d: d["proposed"][
            "attempts"].append({**copy.deepcopy(d["proposed"]["attempts"][1]), "attempt": 3, "run_attempt": 3, "receipt_id": "3",
                                "triggered_ms": 9000, "completed_ms": 9100})))
        self.refused(same_doubt, "conflicting_evidence")
        later = report(change=both(relist(), put(PROPOSED_XML, suite(("A", "failed"), ("B", "passed"))), lambda d: d["proposed"][
            "attempts"].append({**rerun(), "attempt": 3, "run_attempt": 3, "triggered_ms": 6000})))
        self.assertEqual((later["protection"], later["history"][1]["first_outcome"]), ("insufficient_evidence", "failed"))  # no later success mends it

    def test_a_disputed_failure_stays_in_history(self) -> None:
        red = suite(("A", "failed"), ("B", "passed"))
        for path, value in ((PROPOSED_XML, red), (LINT + "outcome", "failed")):
            for copied in (relist(), again()):
                found = self.refused(both(copied, put(path, value)))
                self.assertEqual((found["history"][1]["first_outcome"], found["history"][1]["final_outcome"]), ("failed", "unknown"), path)
            recovered = report(change=both(relist(), put(path, value), lambda d: d["proposed"]["attempts"].append(
                {**rerun(), "attempt": 3, "run_attempt": 3, "triggered_ms": 6000})))
            self.assertEqual((recovered["protection"], recovered["history"][1]["first_outcome"]), ("insufficient_evidence", "failed"))
        stale = again(**SECOND, completed_ms=6500, base_sha=OTHER, jobs=(1, 0), job={"junit_xml": red})
        self.refused(both(stale, put(PROPOSED_XML, None)), "relisted_conflict")
        self.assertEqual(report(change=both(stale, put(PROPOSED_XML, None)))["history"][1]["first_outcome"], "unknown")

    def test_a_listing_that_leaves_quarantine_out_does_not_clear_it(self) -> None:
        listed = put(ATTEMPT + "jobs.0.quarantined_cases", [{"classname": "Suite", "name": "A"}])
        self.refused(both(relist(), listed), "case_quarantined")
        self.refused(both(relist(), put(ATTEMPT + "jobs.0.quarantined_cases", [True])), "quarantine_unreadable")

    def test_a_new_wrapper_lends_no_context_to_earlier_work(self) -> None:
        inputs = DOCS["normal"]["proposed"]["inputs"]
        for first in ({"head_sha": OTHER}, {"base_sha": OTHER}, {"inputs": {**inputs, "plan": "other"}}, {"policy_version": "v0"},
                      {"runner_profile": "mac"}, {"context": None}, {"change": 7}):
            for only in ([], [lambda d: d["proposed"]["attempts"][1]["jobs"][1].update({**FRESH, "end_ms": 6500})]):
                found = self.refused(both(relist(**first), *only))
                self.assertEqual(row(found, "unit-tests")["proposed"], "unknown", first)
        for first, code in (({"ok": False}, "conflicting_evidence"), ({"outcome": "failed"}, "unattributed_failure")):  # nor settles its doubt
            self.refused(relist(**first), code)
        fresh = both(put(ATTEMPT + "head_sha", OTHER), lambda d: d["proposed"]["attempts"].append({**rerun(), "head_sha": "c" * 40}))
        self.assertEqual(report(change=fresh)["protection"], "intact")

    def test_time_of_an_earlier_session_runner_is_charged_once_where_it_ran(self) -> None:
        for runner, cost in (("host", 6000), (True, None)):
            session = lambda d, runner=runner: d["proposed"]["attempts"][0].update(runner_id=runner, start_ms=0, end_ms=6000)
            found = report(change=both(relist(), session))
            self.assertEqual([metrics(found, view)[1] for view in ("recurring", "delivery")], [cost, cost])
            self.assertEqual([a["runner_ms"] for a in found["attempts"][1:]], [cost, 0])

    def test_listing_everything_again_does_not_settle_an_open_attempt(self) -> None:
        def third(doc: Doc) -> None:
            relist()(doc)
            last = {**copy.deepcopy(doc["proposed"]["attempts"][0]), "attempt": 3, "run_attempt": 3, "receipt_id": "3"}
            stepped(lambda d: d["proposed"]["attempts"].append({**last, "triggered_ms": 7000, "completed_ms": 7100}))(doc)
        self.assertEqual(report(change=third)["protection"], "intact")
        for field, value, code in (("outcome", "failed", "unattributed_failure"), ("outcome", "not_run", "execution_conflict"),
                                   ("ok", False, "conflicting_evidence")):
            self.refused(both(third, put(f"proposed.attempts.1.{field}", value)), code)

    def test_a_blank_in_one_listing_is_filled_by_the_other(self) -> None:
        for path in (PROPOSED_XML, LINT + "outcome", LINT + "start_ms"):
            self.assertEqual(report(change=both(again(), put(path, None)))["protection"], "intact", path)  # a copy of the same round
            pointed = report(change=both(relist(), put(path, None)))  # a pointer supplies nothing
            self.assertEqual(deltas(pointed)[0::2], [None] * 2, path)
            self.assertEqual(pointed["protection"], "intact" if path.endswith("start_ms") else "insufficient_evidence", path)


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
        silent = retest(1, outcome=None, start_ms=None, end_ms=None)
        self.refused(silent)  # the retry ran to its end, so a missing result is no interruption
        for whole in ("cancelled", None):
            self.assertEqual(report(change=both(silent, put("proposed.attempts.1.outcome", whole)))["protection"], "intact")
        self.assertEqual(report(change=retest())["protection"], "intact")
        self.assertEqual(report(change=stopped(1))["protection"], "intact")
        self.refused(retest(1, outcome="cancelled"), "result_not_reported")  # a green retry has more to show than a stopped job

    def test_a_partial_retry_does_not_settle_doubts_about_the_rest(self) -> None:
        quarantine = put(ATTEMPT + "jobs.0.quarantined_cases", [True])
        self.refused(both(retest(1), quarantine), "quarantine_unreadable")
        self.assertEqual(report(change=both(retest(0, quarantined_cases=None), quarantine))["protection"], "intact")
        for field, value, code in (("ok", False, "conflicting_evidence"), ("outcome", "failed", "unattributed_failure"),
                                   ("outcome", "odd", "result_unrecognized"), ("outcome", "not_run", "execution_conflict")):
            for index in (0, 1):
                self.refused(both(retest(index), put(ATTEMPT + field, value)), code)
            whole = both(put(ATTEMPT + field, value), lambda d: d["proposed"]["attempts"].append({**rerun(), "ok": None, "outcome": "passed"}))
            if code == "execution_conflict":  # work said not to have run although it did stays open, whatever came later
                self.refused(whole, code)
            else:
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


def third(**fields: Any) -> Callable[[Doc], None]:
    """List both jobs of the first attempt again, unchanged, in a third attempt."""
    return stepped(again(**{"attempt": 3, "run_attempt": 3, "receipt_id": "3", "triggered_ms": 8000, "completed_ms": 8500, **fields}))


class TestPhysicalOrder(Refusing):
    """Work is judged in the round that ran it, with the facts its own context states."""

    RED, SKIP = TestGoverningEvidence.RED, TestGoverningEvidence.SKIP

    def test_an_old_pass_listed_again_does_not_supersede_newer_work(self) -> None:
        failed = report(change=both(retest(junit_xml=self.RED), third()))
        self.assertEqual((failed["protection"], row(failed, "unit-tests")["proposed"], deltas(failed)), ("failed", "failed", [None] * 4))
        self.assertEqual((failed["history"][1]["failed"], failed["history"][1]["final_outcome"]), (1, "failed"))
        for job in ({"junit_xml": self.SKIP}, {"quarantined_cases": [{"classname": "Suite", "name": "A"}]}, {"junit_xml": "<"}):
            found = self.refused(both(retest(**job), third()))
            self.assertNotEqual(row(found, "unit-tests")["proposed"], "passed")
        self.refused(both(retest(1, outcome="skipped"), third(jobs=(1,))), "skipped")
        self.assertEqual(report(change=both(stopped(1), third()))["protection"], "intact")

        def recovered(doc: Doc) -> None:
            both(retest(junit_xml=self.RED), third())(doc)
            for name, job in zip("tls", doc["proposed"]["attempts"][2]["jobs"], strict=True):
                job.update(id=f"3-{name}", start_ms=8000, end_ms=8500)
        found = report(change=recovered)
        self.assertEqual((found["protection"], found["history"][1]["final_outcome"]), ("intact", "passed"))

    def test_an_unsettled_newer_attempt_outlives_a_later_listing(self) -> None:
        extra = {"id": "x", "name": "extra", "outcome": "passed", "start_ms": 6000, "end_ms": 7000}
        doubtful = both(retest(1), put("proposed.attempts.1.jobs", [extra]), put("proposed.attempts.1.outcome", "failed"))
        self.refused(doubtful, "unattributed_failure")
        self.refused(both(doubtful, third()), "unattributed_failure")

    def test_no_listing_of_another_context_fills_a_blank(self) -> None:
        inputs = DOCS["normal"]["proposed"]["inputs"]
        blanks = (PROPOSED_XML, LINT + "outcome")
        for donor in ({"repository": "different/repo"}, {"change": 88}, {"pr_number": 88}, {"head_sha": OTHER}, {"base_sha": OTHER},
                      {"inputs": {**inputs, "plan": "other"}}, {"inputs": {"plan": "other"}}, {"runner_profile": "mac"},
                      {"policy_version": "v2"}, {"context": None}, {"receipt": {"journey_base_sha": OTHER}}):
            for blank in blanks:
                for renamed in ([], [put("proposed.attempts.1.jobs.0.id", "b"), put("proposed.attempts.1.jobs.1.id", "c")]):
                    self.refused(both(again(**SECOND, completed_ms=6500, **donor), *renamed, put(blank, None)))
        for blank in blanks:
            self.refused(both(relist(), put(blank, None)))
            self.assertEqual(report(change=both(again(), put(blank, None)))["protection"], "intact")

        def shared(doc: Doc) -> None:  # the donor loses its credit only against the other side
            both(relist(), put(PROPOSED_XML, None))(doc)
            doc["baseline"]["attempts"][0]["receipt_id"] = "retry"
        self.refused(shared, "shared_execution")
        named = both(put("policy.obligations.1.workflow", "ci.yml"), put("baseline.attempts.0.workflow", "ci.yml"))
        self.refused(both(named, again(**SECOND, completed_ms=6500, base_sha=OTHER, workflow="ci.yml")), "no_evidence")
        for own, protection in ((None, "insufficient_evidence"), ("ci.yml", "intact")):  # only the round that ran it names its workflow
            told = both(named, stepped(again(**SECOND, completed_ms=6500, workflow="ci.yml")), *([put(ATTEMPT + "workflow", own)] if own else []))
            self.assertEqual(report(change=told)["protection"], protection)

    def test_an_unbound_listing_can_still_contradict(self) -> None:
        stale = again(**SECOND, completed_ms=6500, base_sha=OTHER, jobs=(1, 0), job={"junit_xml": self.RED})
        self.refused(stale, "relisted_conflict")
        foreign = again(**SECOND, completed_ms=6500, change=88, jobs=(1, 0), job={"junit_xml": self.RED})
        self.refused(foreign, "conflicting_records")  # one run is no work of two Changes
        apart = both(retest(junit_xml=self.RED), lambda d: d["proposed"]["attempts"][1].update(change=88, run_id="other", run_attempt=1))
        self.assertEqual(report(change=apart)["protection"], "intact")

    def test_a_record_of_another_change_never_erases_or_lends_a_result(self) -> None:
        def twin(doc: Doc) -> None:
            doc["proposed"]["attempts"].append({**copy.deepcopy(doc["proposed"]["attempts"][-1]), "change": 88})
        self.refused(both(retest(junit_xml=self.RED), twin), "unbound_failure")
        self.refused(both(retest(junit_xml=self.SKIP), twin), "unbound_result")
        self.refused(twin, "conflicting_records")
        self.refused(both(put(ATTEMPT + "run_id", None), twin), "execution_invalid")

        def stale(**fields: Any) -> Callable[[Doc], None]:
            return lambda d: d["proposed"]["attempts"].append({**copy.deepcopy(d["proposed"]["attempts"][-1]), **fields})
        for fields in ({"head_sha": OTHER}, {"base_sha": OTHER}, {"runner_profile": "mac"}):  # the same execution in two contexts
            self.refused(both(retest(junit_xml=self.RED), stale(**fields)), "unbound_failure")
            for job in ({"junit_xml": self.SKIP}, {"outcome": "skipped"}):
                self.refused(both(retest(**job), stale(**fields)), "unbound_result")
            lent = both(retest(junit_xml=None), stale(**fields), put("proposed.attempts.2.jobs.0.junit_xml", suite(("A", "passed"), ("B", "passed"))))
            self.refused(lent, "conflicting_records")
            clash = both(retest(junit_xml=None, outcome="skipped"), stale(**fields), put("proposed.attempts.2.jobs.0.outcome", "passed"))
            self.refused(clash, "conflicting_records")
            stopped = both(retest(outcome=None), stale(**fields), put("proposed.attempts.2.jobs.0.outcome", "cancelled"))
            self.refused(stopped, "conflicting_records")
            self.assertEqual(report(change=both(retest(junit_xml=self.SKIP), put("proposed.attempts.1.head_sha", OTHER)))["protection"], "intact")
        self.refused(both(again(**SECOND, completed_ms=6500, change=88), third()), "conflicting_records")
        between = both(retest(), lambda d: d["proposed"]["attempts"][1].update(change=88, run_id="other"), third(attempt=2, run_attempt=2))
        self.assertEqual(report(change=between)["protection"], "intact")

    def test_a_job_under_two_names_is_disputed_for_both(self) -> None:
        for alias in ("aaa", "zzz", "lint"):
            for xml in (self.RED, self.SKIP):
                def twice(doc: Doc, alias: str = alias, xml: str = xml) -> None:
                    retest(junit_xml=xml)(doc)
                    jobs = doc["proposed"]["attempts"][1]["jobs"]
                    jobs.append({**jobs[0], "name": alias})
                found = report(change=twice)
                self.assertEqual((found["protection"], deltas(found)),
                                 ("insufficient_evidence", [None] * 4), alias)
                self.assertIn("job_renamed", codes(found))
                self.refused(both(twice, lambda d: d["proposed"]["attempts"].append({**rerun(), "attempt": 3, "run_attempt": 3, "triggered_ms": 8000})), "job_renamed")
                self.assertEqual(found["history"][1]["failed"], int(xml == self.RED))
                self.assertNotEqual(row(found, "static-checks")["proposed"], "passed" if alias == "lint" else "failed")
        self.assertEqual(report(change=both(retest(), lambda d: d["proposed"]["attempts"][1]["jobs"].append(
            copy.deepcopy(d["proposed"]["attempts"][1]["jobs"][0]))))["protection"], "intact")

    def test_an_attempt_without_a_number_keeps_its_place(self) -> None:
        lost = put("proposed.attempts.1.attempt", None)
        self.assertEqual(report(change=retest(junit_xml=self.RED))["history"][1]["failed"], 1)
        for xml, code in ((self.RED, "unbound_failure"), (self.SKIP, "unbound_result")):
            found = self.refused(both(retest(junit_xml=xml), lost), code)
            history = found["history"][1]
            self.assertEqual([history[k] for k in ("first_outcome", "attempts", "retries", "failed")], ["unknown", 2, 1, 0])
            self.assertNotEqual(history["final_outcome"], "passed")
            elsewhere = both(retest(junit_xml=xml), lost, put("proposed.attempts.1.run_id", "other"), put("proposed.attempts.1.run_attempt", 1))
            unordered = self.refused(elsewhere, code)["history"][1]
            self.assertEqual((unordered["first_outcome"], unordered["final_outcome"]), ("unknown", "unknown"))
        first = both(put(PROPOSED_XML, self.RED), put(ATTEMPT + "attempt", None), lambda d: d["proposed"]["attempts"].append(rerun()))
        found = report(change=first)
        self.assertEqual((found["protection"], found["history"][1]["failed"]), ("insufficient_evidence", 0))
        self.assertEqual(deltas(found)[2:], [None, None])
        alone = report(change=put(ATTEMPT + "attempt", None))
        self.assertEqual((alone["protection"], alone["history"][1]["first_outcome"]), ("insufficient_evidence", "unknown"))

    def test_an_interruption_takes_back_nothing_that_was_reported(self) -> None:
        listed = [{"classname": "Suite", "name": "A"}]
        twice = suite(("A", "passed"), ("A", "passed"), ("B", "passed"))
        for job in ({"junit_xml": self.SKIP}, {"quarantined_cases": listed}, {"quarantined_cases": listed, "junit_xml": None},
                    {"junit_xml": "<"}, {"junit_xml": twice}, {"quarantined_cases": [True]}):
            for state in ({"outcome": "cancelled"}, {"outcome": None}, {"outcome": None, "end_ms": None}, {"outcome": "not_run"}):
                for whole in ({}, {"outcome": "cancelled"}, {"completed_ms": 8000}):
                    self.refused(both(retest(**{**job, **state}), lambda d, whole=whole: d["proposed"]["attempts"][1].update(whole)))
        for bare in ({"junit_xml": None}, {"junit_xml": "<testsuite/>"}, {"junit_xml": suite(("B", "passed"))}):
            self.assertEqual(report(change=stopped(**bare))["protection"], "intact", bare)

    def test_only_work_made_for_a_scope_answers_for_it(self) -> None:
        owed = handoff(profiles=False)
        self.refused(both(owed, again(scope="handoff", jobs=(0,)), put("proposed.attempts.1.jobs", [])), "conflicting_records")
        for own in ([], [put(ATTEMPT + "jobs.0.scope", "pr"), put(LINT + "scope", "pr")]):
            self.refused(both(owed, *own, put(ATTEMPT + "receipt", {"status": "pass"})), "mixed_executions")
        local = both(owed, put(ATTEMPT + "scope", "handoff"))
        for same in ([], [put(ATTEMPT + "receipt", {"status": "pass"})], [again()]):
            self.assertEqual(deltas(report(change=both(local, *same))), [2000, -3000, 2000, -3000])


class TestReceipts(Refusing):
    def hook(self, change: Any = 42, row: Optional[Doc] = None, **fields: Any) -> Callable[[Doc], None]:
        def apply(doc: Doc) -> None:
            doc["change"] = change
            attempt = doc["proposed"]["attempts"][0]
            del attempt["jobs"]
            attempt["receipt"] = {"status": "pass", "hook_results": [{"name": "check", "ok": True, **(row or {})}], **fields}
        return apply

    def test_nested_checks_only_take_away(self) -> None:
        for nested in ({"status": "failed"}, {"status": "fail"}, {"status": "error"}, {"status": "ERROR"}, {"status": "cancelled"},
                       {"status": "skipped"}, {"status": "odd"}, {"status": 0}, {"ok": False}, {"ok": "false"}, "failed", []):
            found = self.refused(self.hook(mechanical_checks=nested), None, "command-only")
            self.assertLessEqual({"conflicting_evidence"}, codes(found), nested)
        for nested in (None, {}, {"status": "pass"}, {"status": None, "ok": True}, {"status": "pass", "hooks_ok": True}):
            self.assertEqual(report("command-only", self.hook(mechanical_checks=nested))["protection"], "intact", nested)
        failed = self.refused(self.hook(status="fail", mechanical_checks={"status": "pass", "ok": True}), "unattributed_failure", "command-only")
        self.assertEqual(failed["history"][-1]["first_outcome"], "failed")

    def test_a_local_receipt_is_bound_to_its_branch_and_measured_base(self) -> None:
        local: Doc = {"target_mode": "local", "branch": "feat"}
        self.refused(self.hook(42, **local), "receipt_target_unverified", "command-only")  # no branch is a pull request
        for change, fields in (("feat", local), ("feat", {}), ("feat", {**local, "journey_base_sha": "b" * 40})):
            self.assertEqual(report("command-only", self.hook(change, **fields))["protection"], "intact", fields)
        for branch, code in (("other", "other_change"), (7, "change_invalid"), (None, "receipt_target_unverified")):
            self.refused(self.hook("feat", **{**local, "branch": branch}), code, "command-only")
        for base, code in ((OTHER, "mixed_executions"), ("main", "base_sha_invalid"), (None, "base_sha_unverified")):
            self.refused(self.hook("feat", **local, journey_base_sha=base), code, "command-only")
        self.refused(self.hook(base_sha="b" * 40, journey_base_sha=OTHER), "mixed_executions", "command-only")

    def test_the_verdict_of_a_hook_outranks_the_exit_of_its_command(self) -> None:
        gated = {"ok": False, "exit_code": 0, "report_violations": ["error_count 2 exceeds max_error_count 0"]}
        found = report("command-only", self.hook(row=gated, status="fail"))
        self.assertEqual((found["protection"], row(found, "command:check")["proposed"]), ("failed", "failed"))
        self.assertNotIn("max_error_count", json.dumps(found))
        self.assertFalse({"conflicting_evidence", "unattributed_failure"} & codes(found))
        self.refused(self.hook(row={"exit_code": 1}), "conflicting_evidence", "command-only")


class TestSuiteTotals(Refusing):
    ROWS = "<testcase classname='Suite' name='A'/><testcase classname='Suite' name='B'/>"

    def test_totals_that_contradict_the_rows_leave_no_pass(self) -> None:
        for total in ("skipped='2'", "failures='2'", "errors='2'", "disabled='2'", "skipped='1'", "failures='-1'", "errors='two'",
                      "skipped='9999999999'", "x:failures='1' xmlns:x='u'"):
            for xml in (f"<testsuite tests='2' {total}>{self.ROWS}</testsuite>",
                        f"<testsuites tests='2' {total}><testsuite>{self.ROWS}</testsuite></testsuites>"):
                found = self.refused(put(PROPOSED_XML, xml), "case_totals_conflict")
                self.assertEqual([c["proposed"] for c in row(found, "unit-tests")["cases"]], ["unknown"] * 2)
                self.assertEqual(deltas(report(change=put("baseline.attempts.0.jobs.0.junit_xml", xml))), [None] * 4)
                retried = report(change=both(put(PROPOSED_XML, xml), lambda d: d["proposed"]["attempts"].append(rerun())))
                self.assertEqual((retried["protection"], retried["history"][1]["first_outcome"]), ("intact", "unknown"))
                self.assertIn("superseded_result", codes(retried))
                self.refused(both(retest(junit_xml=xml, outcome="cancelled")), None)

    def test_totals_the_rows_explain_change_nothing(self) -> None:
        other = "<testcase classname='Suite' name='C'>{}</testcase>"
        for total, child in (("skipped='0' failures='0' errors='' disabled=' 0 '", ""), ("skipped='1'", "<skipped/>"), ("disabled='1'", "<skipped/>"),
                             ("failures='1'", "<failure/>"), ("failures='1'", "<error/>"), ("errors='1' failures='1'", "<failure/><error/>"),
                             ("failures='1'", "<flakyFailure/>"), ("tests='9'", "")):
            inner = f"<testsuite {total}>{self.ROWS}{other.format(child)}</testsuite>"
            for xml in (inner, f"<testsuites {total}>{inner}</testsuites>"):
                self.assertEqual(report(change=put(PROPOSED_XML, xml))["protection"], "intact", xml)
        short = f"<testsuite failures='1' errors='1'>{self.ROWS}{other.format('<failure/>')}</testsuite>"
        self.refused(put(PROPOSED_XML, short), "case_totals_conflict")
        red = report(change=put(PROPOSED_XML, suite(("A", "failed"), ("B", "passed")).replace("<testsuite>", "<testsuite skipped='1'>")))
        self.assertEqual((red["protection"], [c["proposed"] for c in row(red, "unit-tests")["cases"]]), ("failed", ["failed", "unknown"]))

    def test_a_contradiction_stays_in_its_own_suite(self) -> None:
        other = "<testsuite skipped='2'><testcase classname='Other' name='C'/></testsuite>"
        for pair in (f"<testsuite>{self.ROWS}</testsuite>{other}", f"{other}<testsuite>{self.ROWS}</testsuite>"):
            self.assertEqual(report(change=put(PROPOSED_XML, f"<testsuites skipped='2'>{pair}</testsuites>"))["protection"], "intact")
            self.refused(put(PROPOSED_XML, f"<testsuites skipped='3'>{pair}</testsuites>"), "case_totals_conflict")


class TestAddedWork(Refusing):
    def head(self, index: int, **fields: Any) -> Callable[[Doc], None]:
        def change(doc: Doc) -> None:
            doc["proposed"]["inventory"] = copy.deepcopy(doc["policy"]["obligations"])
            doc["proposed"]["inventory"][index].update(fields)
        return change

    def test_a_prior_rule_covers_no_other_work_under_its_id(self) -> None:
        rule = both(put("policy.rules", [DOCS_RULE]), put("proposed.facts", {"docs": True}))
        cases = [*DOCS["normal"]["policy"]["obligations"][0]["cases"], {"classname": "Suite", "name": "C"}]
        for fields in ({"job": "other"}, {"job": "other", "scope": "release"}, {"scope": "release"}, {"trigger": "push"}, {"shard": "1/2"},
                       {"stage": "late", "cases": cases}):
            for gone in ([], [lambda d: d["proposed"]["attempts"][0]["jobs"].pop(0)]):
                found = report(change=both(rule, self.head(0, **fields), *gone))
                self.assertEqual((row(found, "unit-tests:added")["proposed"], found["protection"]), ("unknown", "insufficient_evidence"), fields)
        absent = both(rule, lambda d: d["proposed"]["attempts"][0]["jobs"].pop(0))
        for change in (absent, both(absent, self.head(0, cases=cases))):
            found = report(change=change)
            self.assertEqual(({o["proposed"] for o in found["obligations"]}, found["protection"]), ({"not_applicable", "passed"}, "intact"))
        ghost = put("policy.rules", [{**DOCS_RULE, "obligation": "ghost"}])
        new = lambda d: d["proposed"]["inventory"].append({**d["policy"]["obligations"][1], "id": "ghost", "job": "ghost"})
        found = report(change=both(rule, ghost, self.head(0), new))
        self.assertEqual((row(found, "ghost")["proposed"], found["protection"]), ("unknown", "insufficient_evidence"))

    def test_an_added_row_has_an_id_of_its_own(self) -> None:
        def failing(first: str) -> Doc:
            def change(doc: Doc) -> None:
                lint = doc["policy"]["obligations"][1]
                doc["policy"]["obligations"] = [lint, {**lint, "id": "static-checks:added", "job": "tests"}]
                self.head(0, job="extra")(doc)
                attempt = doc["proposed"]["attempts"][0]
                second = rerun()
                second["jobs"].append({**second["jobs"][1], "id": "x-again", "name": "extra"})
                for job in (*attempt["jobs"], *second["jobs"]):
                    job.pop("junit_xml", None)
                attempt.update(outcome=None, jobs=[{**attempt["jobs"][0], "name": first, "outcome": "failed"}])
                doc["proposed"]["attempts"].append(second)
            return report(change=change)
        tests, extra = failing("tests"), failing("extra")
        self.assertEqual([o["id"] for o in tests["obligations"]], ["static-checks", "static-checks:added2", "static-checks:added"])
        self.assertEqual([found["attempts"][1]["findings"][0]["obligation"] for found in (tests, extra)],
                         ["static-checks:added", "static-checks:added2"])
        self.assertEqual([found["attempts"][1]["jobs"][0]["job"] for found in (tests, extra)],
                         ["static-checks:added", "static-checks:added2"])

    def test_a_rule_does_not_excuse_a_job_that_reported_cases(self) -> None:
        def change(xml: str) -> Callable[[Doc], None]:
            return both(put("policy.rules", [DOCS_RULE]), put("proposed.facts", {"docs": True}), put("baseline.facts", {"docs": True}),
                        lambda d: d["baseline"]["attempts"][0]["jobs"].pop(0), put(ATTEMPT + "jobs.0.outcome", "skipped"), put(PROPOSED_XML, xml))
        for xml in (suite(("A", "failed"), ("A", "passed")), suite(("C", "passed")), "<"):
            self.assertEqual(self.refused(change(xml))["history"][-1]["first_outcome"] in ("failed", "skipped", "unknown"), True)
        self.assertEqual(self.refused(change(suite(("A", "failed"), ("A", "passed"))))["history"][-1]["failed"], 1)
        self.assertEqual(report(change=change("<testsuite/>"))["protection"], "intact")


class TestRounds(Refusing):
    """Totals and times that belong to one round, one allocation or one missing attempt."""

    def test_a_missing_beginning_is_not_a_clean_first_attempt(self) -> None:
        def history(*kept: int, **fields: Any) -> list[Any]:
            def change(doc: Doc) -> None:
                doc["proposed"]["attempts"] = [{**doc["proposed"]["attempts"][i], **fields} for i in kept]
                for job in (job for a in doc["proposed"]["attempts"] if "run_attempt" in fields for job in a["jobs"]):
                    job["run_attempt"] = fields["run_attempt"]
            found = report("retry", change)["history"][1]
            return [found[k] for k in ("first_outcome", "final_outcome", "attempts", "retries")]
        self.assertEqual([history(0, 1, 2), history(2), history(1, 2), history(0, 2)],
                         [["failed", "passed", 3, 2], ["unknown", "passed", 1, 2], ["unknown", "passed", 2, 2], ["failed", "passed", 2, 2]])
        self.assertEqual(history(2, attempt=1), ["unknown", "passed", 1, 2])
        self.assertEqual(history(2, attempt=2, run_attempt=2), ["unknown", "passed", 1, 1])
        gone = report("retry", lambda d: d["proposed"]["attempts"].pop(1))
        self.assertEqual([a["retry_delay_ms"] for a in gone["attempts"][1:]], [None, None])

    def test_one_job_has_one_parent_in_every_listing(self) -> None:
        def cost(*where: int) -> list[Any]:
            def change(doc: Doc) -> None:
                relist()(doc)
                for at in where:
                    doc["proposed"]["attempts"][at]["jobs"][0]["parent"] = "200-lint"
            found = report(change=change)
            return [found[view]["runner_ms"]["proposed"] for view in ("recurring", "delivery")]
        self.assertEqual([cost(0), cost(0, 1)], [[6000, 6000]] * 2)
        self.assertEqual([cost(1), cost()], [[12000, 12000]] * 2)  # what only a pointer says moves no charge
        clash = both(relist(), put(ATTEMPT + "jobs.0.parent", "200-lint"), put("proposed.attempts.1.jobs.0.parent", "other"))
        self.assertIsNone(report(change=clash)["delivery"]["runner_ms"]["proposed"])
        for field, value in (("parent", "200-lint"), ("runner_id", "r")):
            stale = both(stepped(again(**SECOND, completed_ms=6500, base_sha=OTHER)), put(f"proposed.attempts.1.jobs.0.{field}", value))
            self.assertEqual(report(change=stale)["delivery"]["runner_ms"]["proposed"], 12000, field)

    def test_a_copy_without_a_job_id_is_no_further_charge(self) -> None:
        def nameless(change: Callable[[Doc], None]) -> Callable[[Doc], None]:
            return both(change, lambda d: d["proposed"]["attempts"][-1]["jobs"][-1].pop("id"))
        found = report(change=nameless(again(jobs=(1, 0))))
        self.assertEqual((found["protection"], deltas(found)), ("intact", [2000, -3000, 2000, -3000]))
        self.refused(again(jobs=(1, 0), job={"id": None}), "job_identity_invalid")
        self.refused(nameless(again(jobs=(1, 0), job={"outcome": "failed"})), "conflicting_evidence")
        twin = report(change=nameless(lambda d: d["proposed"]["attempts"][0]["jobs"].append({**d["proposed"]["attempts"][0]["jobs"][1]})))
        self.assertEqual((twin["delivery"]["runner_ms"]["proposed"], twin["delivery"]["runner_ms"]["partial"]["proposed"]), (None, 12000))

        def two(doc: Doc) -> None:
            jobs = doc["proposed"]["attempts"][0]["jobs"]
            jobs.append({**jobs[1], "id": "twin"})
            nameless(again(jobs=(1,)))(doc)
        self.assertIsNone(report(change=two)["delivery"]["runner_ms"]["proposed"])

    def test_no_result_precedes_the_end_of_its_own_allocation(self) -> None:
        def feedback(**fields: Any) -> Any:
            def change(doc: Doc) -> None:
                attempt = doc["proposed"]["attempts"][0]
                attempt.update(fields)
                for job in attempt["jobs"]:
                    del job["start_ms"], job["end_ms"]
            return report(change=change)["delivery"]["elapsed_ms"]["proposed"]
        session: Doc = {"runner_id": "r", "start_ms": 0, "end_ms": 6000}
        self.assertEqual([feedback(**session, completed_ms=end) for end in (1, 5999, 6000, 6500)], [None, None, 6000, 6500])
        self.assertIsNone(feedback(**{**session, "start_ms": 1000}, completed_ms=1))
        self.assertIsNone(feedback(start_ms=9000, end_ms=10000, completed_ms=1))
        self.assertIsNone(report(change=put(ATTEMPT + "start_ms", 7000))["delivery"]["elapsed_ms"]["proposed"])

    def test_runs_of_one_round_share_its_feedback_and_wait_on_no_retry(self) -> None:
        def split(start: int) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                for name in ("baseline", "proposed"):
                    first = doc[name]["attempts"][0]
                    doc[name]["attempts"].append({**copy.deepcopy(first), "run_id": name + "-b", "receipt_id": name + "-b", "jobs": [first["jobs"].pop()]})
                one, two = doc["proposed"]["attempts"]
                one["jobs"][0]["end_ms"] = 1000
                two["triggered_ms"] = two["jobs"][0]["start_ms"] = start
            return change
        for start, runner in ((5000, 2000), (0, 7000)):
            found = report(change=split(start))
            self.assertEqual(metrics(found, "recurring")[1:6:3], (runner, 6000))
            self.assertEqual(deltas(found)[1::2], [-3000, -3000])
            self.assertEqual([a["retry_delay_ms"] for a in found["attempts"]], [None] * 4)

        def retried(doc: Doc) -> None:
            split(5000)(doc)
            for index, attempt in enumerate(copy.deepcopy(doc["proposed"]["attempts"])):
                attempt.update(attempt=2, run_attempt=2, receipt_id=f"r{index}", triggered_ms=7000 + index)
                attempt["jobs"][0].update(id=f"r{index}", start_ms=7000 + index, end_ms=9000)
                doc["proposed"]["attempts"].append(attempt)
        found = report(change=retried)
        self.assertEqual([a["retry_delay_ms"] for a in found["attempts"] if a["attempt"] == 2], [1000, None])


def handoff(profiles: bool = True) -> Callable[[Doc], None]:
    """Owe both checks locally: the baseline ran them so, and the proposal's own scope is left to each test."""
    def change(doc: Doc) -> None:
        for ob in doc["policy"]["obligations"]:
            ob.update(scope="handoff")
        doc["baseline"]["attempts"][0]["scope"] = "handoff"
        for side in (doc["baseline"], doc["proposed"]):
            side["coverage"]["local"] = "complete"
            side["runner_profile"] = {"pr": "linux", "handoff": "mac"} if profiles else side["runner_profile"]
    return change


def each_job(at: int, **fields: Any) -> Callable[[Doc], None]:
    return lambda doc: [job.update(fields) for job in doc["proposed"]["attempts"][at]["jobs"]]


class TestScopedFacts(Refusing):
    """A physical link prevents a second charge; it never moves a fact from one scope to another."""

    def test_pull_request_facts_never_complete_local_work(self) -> None:
        self.refused(both(handoff(), again(scope="handoff")), "conflicting_records")  # one execution has one scope

        def linked(doc: Doc) -> None:
            both(handoff(), again(scope="handoff", run_id="local", receipt_id="local"))(doc)
            for job in doc["proposed"]["attempts"][1]["jobs"]:
                job["id"] += "-local"
        whole = report(change=linked)
        self.assertEqual((whole["protection"], whole["recurring"]["runner_ms"]["proposed"], whole["delivery"]["runner_ms"]["proposed"]),
                         ("intact", 12000, 24000))
        for blank in ("jobs.0.junit_xml", "jobs.1.outcome"):
            gone = put("proposed.attempts.1." + blank, None)
            for order in ([], [lambda d: d["proposed"]["attempts"].reverse()], [lambda d: d["proposed"]["attempts"].pop(0)]):
                self.refused(both(linked, gone, *order))
        timeless = report(change=both(linked, put("proposed.attempts.1.jobs.1.start_ms", None)))
        self.assertEqual([metrics(timeless, view)[1] for view in ("recurring", "delivery")], [None, None])
        self.refused(both(linked, put("proposed.attempts.1.context", None)), "head_sha_unverified")
        self.refused(both(linked, put("proposed.attempts.1.trigger", None)), "trigger_unverified")
        self.assertIsNone(report(change=both(linked, put("proposed.attempts.1.triggered_ms", None)))["recurring"]["elapsed_ms"]["proposed"])

    def test_a_receipt_beside_pull_request_jobs_lends_them_nothing(self) -> None:
        def beside(xml: Any, outcome: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                handoff()(doc)
                attempt = doc["proposed"]["attempts"][0]
                attempt["receipt"] = {"status": "pass"}
                tests, lint = attempt["jobs"]
                attempt["jobs"] += [{**tests, "scope": "handoff", "junit_xml": xml}, {**lint, "scope": "handoff", "outcome": outcome}]
                tests["scope"] = lint["scope"] = "pr"
            return change
        xml = DOCS["normal"]["proposed"]["attempts"][0]["jobs"][0]["junit_xml"]
        self.assertEqual({o["proposed"] for o in self.refused(beside(None, None))["obligations"]}, {"unknown"})
        self.refused(beside(None, "passed"))
        self.refused(beside(xml, None))
        self.refused(beside(xml, "passed"), "mixed_executions")
        apart = both(beside(xml, "passed"), put(ATTEMPT + "scope", "handoff"), lambda d: d["proposed"]["attempts"][0]["jobs"].__delitem__(slice(2)))
        self.assertEqual(deltas(report(change=apart)), [2000, -3000, 2000, -3000])

    def test_a_job_of_another_scope_supplies_no_context(self) -> None:
        def change(**fields: Any) -> Callable[[Doc], None]:
            def apply(doc: Doc) -> None:
                attempt, side = doc["proposed"]["attempts"][0], doc["proposed"]
                attempt.update(context=None, receipt={"status": "pass", "hook_results": [{"name": "check", "ok": True}], **fields})
                attempt["jobs"] = [{"name": "other", "scope": "pr", "outcome": "passed", **{
                    k: side[k] for k in ("head_sha", "base_sha", "inputs", "runner_profile", "policy_version")}}]
            return apply
        self.refused(change(), "mixed_executions", "command-only")
        own = {k: DOCS["command-only"]["proposed"][k] for k in ("head_sha", "base_sha", "inputs", "runner_profile", "policy_version")}
        self.refused(change(**own), "mixed_executions", "command-only")
        alone = lambda d: d["proposed"]["attempts"][0].pop("jobs")
        self.refused(both(change(), alone), "head_sha_unverified", "command-only")
        self.assertEqual(report("command-only", both(change(**own), alone))["protection"], "intact")


class TestExplicitUnknown(Refusing):
    """Absent, said to be unknown, unusable and contradictory are four different statements."""

    def test_one_value_is_not_four_fingerprints(self) -> None:
        for value in ("opaque", 7, ["opaque"], True):
            for sides in (("baseline", "proposed"), ("baseline",), ("proposed",)):
                found = report(change=both(*(put(f"{side}.inputs", value) for side in sides)))
                self.assertEqual(deltas(found), [None] * 4)
                self.assertLessEqual({f"{key}_unverified" for key in DOCS["normal"]["proposed"]["inputs"]}, codes(found, None))

        def alike(doc: Doc) -> None:
            doc["baseline"]["inputs"], doc["proposed"]["inputs"] = "a", dict.fromkeys(doc["proposed"]["inputs"], "a")
        self.assertEqual(deltas(report(change=alike)), [None] * 4)

    def test_an_unknown_value_inherits_nothing(self) -> None:
        for path in (ATTEMPT, LINT):
            for value in ("unknown", " N/A ", {"pr": "unknown"}, {"pr": "TBD"}):
                self.refused(put(path + "runner_profile", value), "runner_profile_unverified")
            for name in ("head_sha", "base_sha", "policy_version", "change", "repository"):
                self.refused(put(path + name, "unknown"), f"{name}_unverified")
            self.refused(put(path + "inputs", {"plan": "unknown"}), "plan_unverified")
            self.refused(put(path + "trigger", "unknown"), "trigger_unverified")
            self.assertEqual(report(change=put(path + "runner_profile", {"pr": "linux-4cpu"}))["protection"], "intact")
        stated = both(put(ATTEMPT + "head_sha", "c" * 40), put(LINT + "head_sha", "unknown"))
        self.refused(stated, "head_sha_unverified")

        def receipt(profile: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                attempt = doc["proposed"]["attempts"][0]
                del attempt["jobs"]
                attempt["receipt"] = {"status": "pass", "runner_profile": profile, "hook_results": [{"name": "check", "ok": True}]}
            return change
        self.refused(receipt({"handoff": "unknown"}), "runner_profile_unverified", "command-only")
        own = DOCS["command-only"]["proposed"]["runner_profile"]
        self.assertEqual(report("command-only", receipt({"handoff": own}))["protection"], "intact")

    def test_an_unknown_key_identifies_nothing(self) -> None:
        for field in ("run_id", "receipt_id"):
            self.refused(put(ATTEMPT + field, "unknown"), "execution_invalid")
        self.refused(both(put(LINT + "runner_id", "unknown"), put(ATTEMPT + "jobs.0.runner_id", "unknown")), "runner_id_invalid")

    def test_a_record_with_an_unknown_context_only_contradicts(self) -> None:
        unknown = again(head_sha="unknown")
        self.refused(unknown, "head_sha_unverified")
        for blank in (PROPOSED_XML, LINT + "outcome"):
            self.refused(both(unknown, put(blank, None)))
            self.assertEqual(report(change=both(again(), put(blank, None)))["protection"], "intact")
        self.refused(again(head_sha="unknown", job={"outcome": "failed"}), "conflicting_evidence")


class TestUnresolvedRetries(Refusing):
    """A retry that could affect the selected work holds the conclusion back without becoming a failure of it."""

    RED, SKIP = TestGoverningEvidence.RED, TestGoverningEvidence.SKIP

    def test_an_adverse_result_of_an_unknown_place_blocks_a_saving(self) -> None:
        for xml, code in ((self.RED, "unbound_failure"), (self.SKIP, "unbound_result")):
            for field, value in (("head_sha", None), ("head_sha", "unknown"), ("context", None), ("scope", None), ("scope", "nightly"),
                                 ("change", "unknown"), ("repository", []), ("run_id", None)):
                changes = [retest(junit_xml=xml), put(f"proposed.attempts.1.{field}", value)]
                changes += [put("proposed.attempts.1.head_sha", "unknown")] if field == "run_id" else []
                found = self.refused(both(*changes), code)
                attempt = next(a for a in found["attempts"] if a["receipt"] == "retry")
                self.assertEqual([c["case"] for f in attempt["findings"] for c in f["cases"]], ["Suite.A"], (field, value))
                self.assertEqual(row(found, "unit-tests")["proposed"], "unknown")
            history = both(retest(junit_xml=xml), put("proposed.attempts.1.head_sha", OTHER))
            self.assertEqual((report(change=history)["protection"], deltas(report(change=history))[:2]), ("intact", [2000, -3000]))
        clean = report(change=both(retest(), put("proposed.attempts.1.head_sha", None)))
        self.assertEqual((clean["protection"], clean["attempts"][-1]["runner_ms"]), ("insufficient_evidence", None))

    def test_a_retry_without_a_scope_stays_visible(self) -> None:
        unscoped = put("proposed.attempts.1.scope", None)
        for xml, told in ((self.RED, [["unknown"]]), (None, [])):
            found = self.refused(both(retest(**({"junit_xml": xml} if xml else {})), unscoped), "unresolved_scope")
            last = next(a for a in found["attempts"] if a["receipt"] == "retry")
            self.assertEqual((last["scope"], [[f["status"]] for f in last["findings"]]), (None, told))
            self.assertEqual(found["history"][1]["failed"], 0)  # it is no failure of a scope it does not name

    def test_a_job_whose_name_is_not_settled_may_be_the_owed_one(self) -> None:
        named = both(put("policy.obligations.1.workflow", "ci.yml"), put("baseline.attempts.0.workflow", "ci.yml"), put(ATTEMPT + "workflow", "ci.yml"))
        for field, value in (("workflow", "unknown"), ("name", None), ("name", []), ("shard", True), ("target", "unknown")):
            self.refused(both(named, retest(1, outcome="failed", **{field: value})), "unbound_failure")
        lost = both(named, retest(1, outcome="failed"), put("proposed.attempts.1.workflow", None))
        self.refused(lost, "unbound_failure")
        self.assertEqual(report(change=both(named, retest(1, outcome="failed", name="other")))["protection"], "intact")

    def test_a_missing_result_is_no_interruption(self) -> None:
        for whole in ({"completed_ms": 8000}, {}, {"outcome": None, "completed_ms": 8000}, {"outcome": None}):
            silent = both(retest(outcome=None, junit_xml=None, end_ms=None), lambda d, whole=whole: d["proposed"]["attempts"][1].update(whole))
            self.refused(silent, "result_incomplete")
        unfinished = both(retest(outcome=None, junit_xml=None, end_ms=None), put("proposed.attempts.1.outcome", "cancelled"))
        self.assertEqual(report(change=unfinished)["protection"], "intact")
        self.assertEqual(report(change=stopped(junit_xml=None))["protection"], "intact")


class TestAdverseDetail(Refusing):
    """Which case failed survives every reason not to believe the result."""

    CLEAN = suite(("A", "passed"), ("B", "passed"))
    REDS = (TestGoverningEvidence.RED, suite(("A", "passed"), ("B", "failed")))

    def cases(self, found: Doc, at: int = 1) -> dict[str, str]:
        return {c["case"]: c["status"] for f in found["attempts"][at]["findings"] for c in f["cases"]}

    def test_ambiguous_jobs_keep_what_each_reported(self) -> None:
        def twin(xml: str) -> Callable[[Doc], None]:
            return lambda d: d["proposed"]["attempts"][0]["jobs"].append({**d["proposed"]["attempts"][0]["jobs"][0], "id": "n", "junit_xml": xml})
        found = [self.refused(twin(xml), "ambiguous_evidence") for xml in (*self.REDS, self.CLEAN)]
        self.assertEqual([self.cases(f) for f in found], [{"Suite.A": "failed", "Suite.B": "unknown"}, {"Suite.A": "unknown", "Suite.B": "failed"},
                                                          {"Suite.A": "unknown", "Suite.B": "unknown"}])
        self.assertEqual([f["history"][1]["failed"] for f in found], [1, 1, 0])

        def retried(doc: Doc) -> None:
            retest(junit_xml=self.REDS[0])(doc)
            jobs = doc["proposed"]["attempts"][1]["jobs"]
            jobs.append({**jobs[0], "id": "m"})
        for relisted in ([], [third()]):
            twice = self.refused(both(retried, *relisted), "ambiguous_evidence")
            self.assertEqual((twice["history"][1]["failed"], self.cases(twice, 2)["Suite.A"]), (1, "failed"))

    def test_disputed_reports_keep_the_case_that_failed(self) -> None:
        for copied in (again, relist):
            found = [self.refused(both(copied(), put(PROPOSED_XML, xml))) for xml in self.REDS]
            self.assertEqual([self.cases(f) for f in found], [{"Suite.A": "failed", "Suite.B": "unknown"}, {"Suite.A": "unknown", "Suite.B": "failed"}])
        skipped = self.refused(both(again(), put(PROPOSED_XML, TestGoverningEvidence.SKIP)))
        self.assertEqual(self.cases(skipped), {"Suite.A": "skipped", "Suite.B": "unknown"})
        repeated = suite(("A", "failed"), ("A", "passed"), ("B", "passed"), ("B", "passed"))
        self.assertEqual(self.cases(self.refused(put(PROPOSED_XML, repeated))), {"Suite.A": "failed", "Suite.B": "unknown"})
        self.assertEqual(deltas(report(change=again())), [2000, -3000, 2000, -3000])


class TestExclusionLimits(Refusing):
    def excused(self, *changes: Callable[[Doc], Any]) -> Callable[[Doc], None]:
        return both(put("policy.rules", [DOCS_RULE]), put("proposed.facts", {"docs": True}), put("baseline.facts", {"docs": True}),
                    lambda d: d["baseline"]["attempts"][0]["jobs"].pop(0), *changes)

    def test_an_exclusion_does_not_follow_work_to_another_stage(self) -> None:
        def moved(stage: str) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                doc["proposed"]["inventory"] = copy.deepcopy(doc["policy"]["obligations"])
                doc["proposed"]["inventory"][0]["stage"] = stage
                doc["proposed"]["attempts"][0]["jobs"].pop(0)
            return change
        late = self.refused(self.excused(moved("late")))
        self.assertEqual((row(late, "unit-tests:added")["stage"], row(late, "unit-tests:added")["proposed"]), ("late", "unknown"))
        same = report(change=self.excused(moved("pr")))
        self.assertEqual((row(same, "unit-tests")["proposed"], same["protection"]), ("not_applicable", "intact"))

    def test_an_unreadable_quarantine_excuses_nothing(self) -> None:
        def skipped(listed: Any, outcome: str = "skipped") -> Callable[[Doc], None]:
            times = {"start_ms": None, "end_ms": None} if outcome == "not_run" else {}  # with a time it did run
            return self.excused(lambda d: d["proposed"]["attempts"][0]["jobs"][0].update(
                outcome=outcome, junit_xml=None, quarantined_cases=listed, **times))
        for outcome in ("skipped", "not_run", "not_applicable"):
            self.refused(skipped([True], outcome), "quarantine_unreadable")
            self.refused(skipped([{"classname": "Suite", "name": "A"}], outcome))
            self.assertEqual(report(change=skipped(None, outcome))["protection"], "intact")


class TestOriginalBounds(Refusing):
    """A time that is disputed, or belongs to an impossible interval, still limits what a feedback window can be."""

    def elapsed(self, *changes: Callable[[Doc], Any]) -> list[Any]:
        found = report(change=both(*changes))
        return [found[view]["elapsed_ms"]["proposed"] for view in ("recurring", "delivery")]

    def test_no_feedback_ends_before_any_reported_end(self) -> None:
        early = both(put(ATTEMPT + "completed_ms", 1), put(LINT + "end_ms", 1))
        copied = lambda d: d["proposed"]["attempts"][0]["jobs"].append({**d["proposed"]["attempts"][0]["jobs"][0], "end_ms": 5000})
        self.assertEqual(self.elapsed(early, copied), [None, None])
        for reversed_spans in ([put(ATTEMPT + "jobs.0.start_ms", 7000)], [put(ATTEMPT + "jobs.0.start_ms", 7000), put(LINT + "start_ms", 7000)]):
            self.assertEqual(self.elapsed(put(ATTEMPT + "completed_ms", 1), *reversed_spans), [None, None])
        self.assertEqual(self.elapsed(early, put(ATTEMPT + "jobs.0.end_ms", 1)), [1, 1])
        self.assertEqual(self.elapsed(copied, put(ATTEMPT + "completed_ms", 6000)), [None, 6000])  # the work itself has two ends
        later = both(relist(), put("proposed.attempts.1.jobs.0.end_ms", 6400), put(ATTEMPT + "completed_ms", 6000))
        self.refused(later, "relisted_conflict")

    def test_no_trigger_follows_any_reported_start(self) -> None:
        late = both(put(ATTEMPT + "triggered_ms", 5000), put(LINT + "start_ms", 5000))
        copied = lambda d: d["proposed"]["attempts"][0]["jobs"].append({**d["proposed"]["attempts"][0]["jobs"][0], "start_ms": 1000})
        self.assertEqual(self.elapsed(late, copied), [None, None])
        self.assertEqual(self.elapsed(late, put(ATTEMPT + "jobs.0.start_ms", 5000)), [1000, 1000])

    def test_one_runner_on_two_clocks_has_no_total(self) -> None:
        shared = both(put(ATTEMPT + "jobs.0.runner_id", "r"), put(LINT + "runner_id", "r"))
        utc = lambda d: d["proposed"]["attempts"][0]["jobs"][1].update(
            start_ms=None, end_ms=None, started_at="2026-01-01T00:00:00Z", completed_at="2026-01-01T00:00:06Z")
        found = report(change=both(shared, utc))
        self.assertEqual([metrics(found, view)[1:3] for view in ("recurring", "delivery")], [(None, None)] * 2)
        self.assertIsNone(found["attempts"][1]["runner_ms"])
        self.assertEqual([metrics(report(change=change), "delivery")[1] for change in (shared, utc)], [6000, 12000])


def run_of(*rounds: dict[str, tuple[int, int, int, str]], listed: Optional[dict[int, tuple[str, ...]]] = None, side: str = "proposed",
           stated: bool = True, iso: bool = False) -> Callable[[Doc], None]:
    """One run 4477: each round maps a job name to ``(id, start, end, outcome)``; ``listed`` adds, by round index, jobs
    of earlier rounds as ``name@round``. ``stated`` jobs name the run attempt that ran them."""
    def time(ms: int) -> Any:
        return f"2026-01-01T00:00:{ms // 1000:02d}.{ms % 1000:03d}Z" if iso else ms

    def change(doc: Doc) -> None:
        first = doc[side]["attempts"][0]
        xml = first["jobs"][0]["junit_xml"]
        start, end, trigger = ("started_at", "completed_at", "created_at") if iso else ("start_ms", "end_ms", "triggered_ms")

        def job(number: int, name: str) -> Doc:
            uid, begun, ended, outcome = rounds[number - 1][name]
            return {"id": uid, "name": name, "run_id": 4477, "head_sha": doc[side]["head_sha"], "conclusion": outcome, start: time(begun),
                    end: time(ended), **({"run_attempt": number} if stated else {}), **({"junit_xml": xml} if name == "tests" else {})}
        doc[side]["attempts"] = []
        for number, own in enumerate(rounds, 1):
            jobs = [job(number, name) for name in own]
            jobs += [job(int(ref.split("@")[1]), ref.split("@")[0]) for ref in (listed or {}).get(number - 1, ())]
            failed = any(outcome == "failure" for *_, outcome in own.values())
            doc[side]["attempts"].append({
                "attempt": number, "run_attempt": number, "run_id": 4477, "receipt_id": f"r-{side}-{number}", "scope": "pr", "context": "side",
                "trigger": "pull_request", "outcome": "failed" if failed else "passed", trigger: time(min(begun for _, begun, _, _ in own.values())),
                "jobs": jobs})
    return change


def standing(found: Doc) -> list[Any]:
    """Everything a report decides or charges, without how often it was told so."""
    rows = [(a["side"], a["attempt"], a["outcome"], a["runner_ms"], a["elapsed_ms"], a["retry_delay_ms"], a["findings"]) for a in found["attempts"]]
    return [found[k] for k in ("protection", "obligations", "recurring", "delivery", "contributors", "history")] + [rows]


class TestRoundsOfOneRun(Refusing):
    """Work belongs to the round that ran it, however often and by whatever attempt it is listed."""

    OK, BAD = "success", "failure"

    def shares(self, found: Doc, side: str = "proposed") -> list[Any]:
        return [a["runner_ms"] for a in found["attempts"] if a["side"] == side]

    def test_a_retained_job_keeps_both_rounds_apart(self) -> None:
        for kept, rerun_ in (("tests", "lint"), ("lint", "tests")):
            first = {kept: (100, 0, 6000, self.OK), rerun_: (101, 0, 6000, self.BAD)}
            second = {rerun_: (201, 6000, 12000, self.OK)}
            plain = report(change=run_of(first, second))
            self.assertEqual((plain["protection"], metrics(plain, "delivery")[1::3]), ("intact", (18000, 12000)))
            self.assertEqual([plain["history"][1][k] for k in ("first_outcome", "final_outcome", "retries", "failed")], ["failed", "passed", 1, 1])
            for stated in (True, False):
                for iso in (True, False):
                    whole = run_of(first, second, listed={1: (f"{kept}@1",)}, stated=stated, iso=iso)
                    copies = lambda d: d["proposed"]["attempts"].extend(copy.deepcopy(d["proposed"]["attempts"]))
                    for change in (whole, both(whole, lambda d: d["proposed"]["attempts"].reverse()), both(whole, copies)):
                        found = report(change=change)
                        self.assertEqual(standing(found), standing(plain), (kept, stated, iso))
                        self.assertNotIn("mixed_executions", codes(found))

    def test_work_is_charged_and_cited_in_its_own_round(self) -> None:
        rounds = ({"tests": (100, 0, 2000, self.OK), "lint": (101, 0, 6000, self.BAD)}, {"lint": (201, 6000, 8000, self.BAD)},
                  {"lint": (301, 8000, 9000, self.OK)})
        for listed in ({}, {1: ("tests@1",)}, {2: ("tests@1",)}, {1: ("tests@1",), 2: ("tests@1",)}, {2: ("tests@1", "lint@1", "lint@2")}):
            found = report(change=run_of(*rounds, listed=listed, stated=False))
            self.assertEqual((self.shares(found), metrics(found, "delivery")[1]), ([8000, 2000, 1000], 11000), listed)
            self.assertEqual(row(found, "unit-tests")["evidence"]["proposed"]["attempt"], 1)
            marks = [[job.get("reused_from") for job in a["jobs"]] for a in found["attempts"] if a["side"] == "proposed"]
            self.assertEqual([sum(mark is not None for mark in row_) for row_ in marks], [len(listed.get(i, ())) for i in range(3)])

    def test_work_its_own_round_does_not_list_has_no_origin(self) -> None:
        """Only round 2 lists a job, which states that round 1 ran it: nothing bound to round 1 bears that out."""
        rounds = ({"tests": (100, 0, 6000, self.OK), "lint": (101, 0, 6000, self.BAD)}, {"lint": (201, 6000, 12000, self.OK)})
        kept = report(change=run_of(*rounds, listed={1: ("tests@1",)}))
        self.assertEqual((kept["protection"], self.shares(kept), metrics(kept, "delivery")[1]), ("intact", [12000, 6000], 18000))
        move = lambda d: d["proposed"]["attempts"][1]["jobs"].append(d["proposed"]["attempts"][0]["jobs"].pop(0))
        extra = lambda d: d["proposed"]["attempts"][1]["jobs"].append(
            {**d["proposed"]["attempts"][1]["jobs"][0], "id": 77, "name": "setup", "run_attempt": 1, "start_ms": 0, "end_ms": 1000})
        for late, spent in ((move, 6000), (extra, 12000)):
            found = self.refused(both(run_of(*rounds), late), "origin_unresolved")
            self.assertEqual(self.shares(found), [spent, None])

    def test_recurring_measures_the_work_protection_rests_on(self) -> None:
        for quick, other in (("tests", "lint"), ("lint", "tests")):
            rounds = ({quick: (100, 0, 100, self.OK), other: (101, 0, 6000, self.BAD)},
                      {quick: (369, 6000, 18000, self.OK), other: (201, 6000, 18000, self.BAD)}, {other: (341, 18000, 19000, self.OK)})
            whole = (*rounds[:2], {**rounds[2], quick: (342, 18000, 20000, self.OK)})
            for side, (own, recurring, delivered) in itertools.product(("baseline", "proposed"), ((rounds, None, 31100), (whole, 3000, 33100))):
                found = [report(change=run_of(*own, listed=listed, side=side)) for listed in ({}, {2: (f"{quick}@1",)}, {2: (f"{quick}@1", f"{quick}@2")})]
                self.assertEqual([f["recurring"]["runner_ms"][side] for f in found], [recurring] * 3)
                self.assertEqual([metrics(f, "delivery")[0 if side == "baseline" else 1] for f in found], [delivered] * 3)
                self.assertEqual(standing(found[0]), standing(found[1]))
        self.assertEqual({(c["contributor"], c["attempt"], c["runner_ms"]) for c in found[0]["contributors"]
                          if (c["view"], c["side"]) == ("recurring", "proposed")}, {("static-checks", 3, 2000), ("unit-tests", 3, 1000)})

    def test_records_that_disagree_on_the_round_prove_nothing(self) -> None:
        rounds = ({"tests": (100, 0, 6000, self.OK), "lint": (101, 0, 6000, self.BAD)}, {"lint": (201, 6000, 12000, self.OK)})
        clash = both(run_of(*rounds, listed={1: ("tests@1",)}), put("proposed.attempts.1.jobs.1.run_attempt", 2))
        found = self.refused(clash, "shared_job")
        self.assertIsNone(found["delivery"]["runner_ms"]["proposed"])
        self.refused(both(run_of(*rounds), put("proposed.attempts.0.jobs.0.run_attempt", 2)), "origin_unresolved")
        self.refused(both(run_of(*rounds), put("proposed.attempts.0.jobs.0.run_attempt", False)), "execution_invalid")

    def test_no_missing_number_is_worked_out(self) -> None:
        """Whichever run or round is left out of a retried history, it is refused, although all else tells the order."""
        rounds = ({"tests": (100, 0, 6000, self.OK), "lint": (101, 0, 6000, self.BAD)}, {"lint": (201, 6000, 12000, self.OK)})
        for side in ("baseline", "proposed"):
            for listed in ({}, {1: ("tests@1",)}):
                whole = run_of(*rounds, listed=listed, side=side)
                self.assertEqual(evaluate_economy(example(change=whole))["protection"], "intact")
                holders = [(at, job) for at, jobs in enumerate((2, 1 + len(listed))) for job in (None, *range(jobs))]
                for field, (at, job) in itertools.product(("run_id", "run_attempt"), holders):
                    for lost in (None, "absent", "1", 1.0, True, 0, -1, 2**63):
                        def change(doc: Doc, holder: Any = (at, job), field: str = field, lost: Any = lost, whole: Any = whole, side: str = side) -> None:
                            whole(doc)
                            attempt = doc[side]["attempts"][holder[0]]
                            node = attempt if holder[1] is None else attempt["jobs"][holder[1]]
                            node.update({field: lost}) if lost != "absent" else node.pop(field)
                        found = evaluate_economy(example(change=change))
                        self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), (side, at, job, field, lost))
                        self.assertTrue({"run_unnumbered", "execution_invalid"} & codes(found, side))


def kept(*changes: Callable[[Doc], Any], first: Optional[Doc] = None, listed: bool = False) -> Callable[[Doc], None]:
    """Round 1 ran both jobs and round 2 lint again; ``listed`` adds a copy of the first tests job to round 2, once
    ``first`` and the ``changes`` are made."""
    def change(doc: Doc) -> None:
        one = doc["proposed"]["attempts"][0]
        two = {**copy.deepcopy(one), **SECOND}
        two["jobs"] = [{**two["jobs"][1], "id": "fresh-lint", "start_ms": 6000, "end_ms": 7000}]
        one.update(first or {})
        doc["proposed"]["attempts"].append(two)

    def copied(doc: Doc) -> None:
        one, two = doc["proposed"]["attempts"][:2]
        two["jobs"].append({**copy.deepcopy(one["jobs"][0]), "run_attempt": 1})
    return both(change, *changes, *([copied] if listed else []))


OWN_TESTS = ATTEMPT + "jobs.0."
REDS = {name: suite(("A", "failed" if name == "A" else "passed"), ("B", "failed" if name == "B" else "passed")) for name in "AB"}


class TestKeptJobs(Refusing):
    """A job kept from an earlier round is judged, timed and charged where it ran, whether or not a later one lists it.
    Listed only there, it has no origin."""

    def told(self, *changes: Callable[[Doc], Any], first: Optional[Doc] = None) -> Doc:
        plain, listed = (report(change=kept(*changes, first=first, listed=listed)) for listed in (False, True))
        self.assertEqual(standing(listed), standing(plain))
        self.refused(both(kept(*changes, first=first, listed=True), lambda d: d["proposed"]["attempts"][0]["jobs"].pop(0)), "origin_unresolved")
        return plain

    def test_only_the_round_that_ran_it_lends_its_context(self) -> None:
        inputs = {**DOCS["normal"]["proposed"]["inputs"], "plan": "other"}
        for first in ({"head_sha": OTHER}, {"change": 77}, {"context": None}, {"head_sha": "unknown"}, {"base_sha": OTHER}, {"inputs": inputs},
                      {"policy_version": "v0"}, {"runner_profile": "mac"}, {"repository": "example/other"}, {"trigger": None}):
            found = self.told(first=first)
            self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), first)
            self.assertEqual({c["proposed"] for c in row(found, "unit-tests")["cases"]}, {"unknown"}, first)
        found = self.told()
        self.assertEqual((found["protection"], metrics(found, "delivery")[1]), ("intact", 13000))

    def test_a_round_that_was_not_supplied_is_not_invented(self) -> None:
        def absent(doc: Doc) -> None:
            doc["proposed"]["attempts"][0]["run_attempt"] = 2
            for job in doc["proposed"]["attempts"][0]["jobs"]:
                job["run_attempt"] = 1
            doc["proposed"]["attempts"][0]["jobs"].append(STEP)
        found = self.refused(absent, "origin_unresolved")
        self.assertNotIn(0, [c["attempt"] for c in found["contributors"]])
        self.assertEqual({o["evidence"]["proposed"]["attempt"] for o in found["obligations"]}, {None})
        self.assertEqual([job.get("reused_from", 0) for job in found["attempts"][1]["jobs"] if job["job"] != "job#1"], [None, None])
        whole = report(change=both(absent, put(ATTEMPT + "run_attempt", 1)))
        self.assertEqual((whole["protection"], metrics(whole, "delivery")[1]), ("intact", 12000))

    def test_what_it_reported_first_stays_in_its_round(self) -> None:
        def recovered(doc: Doc) -> None:
            one, two = doc["proposed"]["attempts"]
            doc["proposed"]["attempts"].append({**copy.deepcopy(two), "attempt": 3, "run_attempt": 3, "receipt_id": "3", "triggered_ms": 7000, "jobs": [
                {**one["jobs"][0], "id": "u", "start_ms": 7000, "end_ms": 8000, "junit_xml": suite(("A", "passed"), ("B", "passed"))}]})
        for name, xml in (*REDS.items(), ("", suite(("A", "passed"), ("B", "passed")))):
            for then in ([], [recovered]):
                found = self.told(put(PROPOSED_XML, xml), *then)
                shown = [[c["case"] for f in a["findings"] for c in f["cases"]] for a in found["attempts"] if a["side"] == "proposed"]
                self.assertEqual(shown, [[f"Suite.{name}"] if name else [], *([[]] * (1 + len(then)))])
                history = found["history"][1]
                self.assertEqual((history["failed"], history["first_outcome"]), (int(bool(name)), "failed" if name else "passed"))
                self.assertEqual(found["protection"], "failed" if name and not then else "intact")
                self.assertEqual(metrics(found, "delivery")[1], 13000 + 1000 * len(then))

    def test_its_times_bound_the_round_that_ran_it(self) -> None:
        def elapsed(*changes: Callable[[Doc], Any], first: Optional[Doc] = None) -> list[Any]:
            told = self.told(*changes, first=first)
            return [metrics(told, "delivery")[1], metrics(told, "delivery")[4], told["attempts"][-1]["retry_delay_ms"]]
        self.assertEqual(elapsed(), [13000, 7000, 0])
        self.assertEqual(elapsed(put(LINT + "start_ms", 5000), first={"triggered_ms": 5000}), [8000, None, None])
        self.assertEqual(elapsed(put(LINT + "end_ms", 1), first={"completed_ms": 1}), [7001, None, None])
        self.assertEqual(elapsed(first={"completed_ms": 6000}), [13000, 7000, 0])

    def test_a_session_pays_only_for_work_it_covers(self) -> None:
        def cost(end: int, runner: Any = None) -> tuple[Any, Any]:
            found = self.told(put(LINT + "end_ms", min(end, 6000)), *([put(OWN_TESTS + "runner_id", runner)] if runner else []),
                              first={"runner_id": "mac", "start_ms": 0, "end_ms": end})
            return found["delivery"]["runner_ms"]["proposed"], found["delivery"]["runner_ms"]["delta"]
        self.assertEqual([cost(1), cost(6000), cost(6000, "mac"), cost(6000, "other")], [(None, None), (7000, -3000), (7000, -3000), (None, None)])

    def test_an_unsettled_listing_changes_nothing_of_the_round_that_ran_it(self) -> None:
        spent = lambda doc: sorted(c["runner_ms"] for c in doc["contributors"] if (c["view"], c["side"]) == ("delivery", "proposed"))
        for field in ("head_sha", "change"):
            lost = put(f"proposed.attempts.1.{field}", "unknown")
            for xml in ([], [put("proposed.attempts.1.jobs.1.junit_xml", REDS["A"])]):
                found = self.refused(both(kept(lost, listed=True), *xml), f"{field}_unverified")
                self.assertEqual(([len(a["findings"]) for a in found["attempts"][1:]], found["history"][1]["failed"], spent(found)), ([0, 0], 0, [6000, 6000]))
        self.assertEqual(spent(self.told(put("proposed.attempts.1.base_sha", OTHER))), [1000, 6000, 6000])


class TestOriginRound(Refusing):
    """What the round that ran a job leaves open, or does not say, stays so whichever later attempt lists the job."""

    def test_a_later_listing_settles_no_doubt_about_the_origin(self) -> None:
        for first, code in (({"outcome": "failed"}, "unattributed_failure"), ({"ok": False}, "conflicting_evidence"),
                            ({"outcome": "odd"}, "result_unrecognized"), ({"outcome": "not_run"}, "execution_conflict")):
            for listed in (False, True):
                self.refused(kept(first=first, listed=listed), code)
        explained = report(change=kept(put(LINT + "outcome", "failed"), first={"outcome": "failed"}, listed=True))
        self.assertEqual((explained["protection"], metrics(explained, "delivery")[1]), ("intact", 13000))
        fresh = kept(lambda d: d["proposed"]["attempts"][1]["jobs"].append(
            {**d["proposed"]["attempts"][0]["jobs"][0], "id": "t", "start_ms": 6000, "end_ms": 7000}), first={"ok": False}, listed=True)
        self.assertEqual(report(change=fresh)["protection"], "intact")

    def test_a_job_of_a_completed_round_is_no_interruption_when_a_cancelled_one_lists_it(self) -> None:
        silent = {"id": "r2-lint", "name": "lint", "run_attempt": 2}
        for at in (1, 2):
            def change(doc: Doc, at: int = at) -> None:
                both(again(**SECOND, completed_ms=7000, jobs=(1,)), third(outcome="cancelled", completed_ms=8000, triggered_ms=7000, jobs=(1,)))(doc)
                for number, attempt in enumerate(doc["proposed"]["attempts"][1:], 1):
                    attempt["jobs"] = [silent] if number == at else []
            self.refused(change)

    def test_one_attempt_needs_no_run_until_its_jobs_name_another_round(self) -> None:
        def unnamed(wrapper: Any, job: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                first = doc["proposed"]["attempts"][0]
                del first["run_id"]
                for number, holders in ((wrapper, [first]), (job, first["jobs"])):
                    for holder in holders if number is not None else ():
                        holder["run_attempt"] = number
            return change
        for wrapper, job in ((1, 1), (None, None), (None, 1)):
            found = report(change=unnamed(wrapper, job))
            self.assertEqual((found["protection"], deltas(found)[:2]), ("intact", [2000, -3000]), (wrapper, job))
        for wrapper, job in ((2, 2), (2, None), (None, 2)):  # a retry is no first attempt, however alone it is
            self.refused(unnamed(wrapper, job), "run_unnumbered")
        for wrapper, job in ((2, 1), (1, 2)):  # an earlier round was not supplied, a later one cannot be
            found = self.refused(unnamed(wrapper, job), "origin_unresolved")
            self.assertIsNone(metrics(found, "delivery")[1])

    def test_work_belongs_to_the_round_it_states_and_must_fit_there(self) -> None:
        def thirds(*times: int, ran: int, **middle: Any) -> Callable[[Doc], None]:
            """Round ``ran`` of three ran the tests job at ``times``; round 2 reran lint from 6000 to 7000."""
            def change(doc: Doc) -> None:
                kept(lambda d: d["proposed"]["attempts"][1].update(middle))(doc)
                one, two = doc["proposed"]["attempts"]
                tests = {**one["jobs"].pop(0), "start_ms": times[0], "end_ms": times[1]}
                doc["proposed"]["attempts"].append({**copy.deepcopy(two), "attempt": 3, "run_attempt": 3, "receipt_id": "3", "triggered_ms": 9000,
                                                    "jobs": [{**two["jobs"][0], "id": "l3", "start_ms": 9000, "end_ms": 9500}]})
                for attempt in doc["proposed"]["attempts"][ran - 1:]:
                    attempt["jobs"].append({**tests, "run_attempt": ran})
            return change
        for middle in ({}, {"triggered_ms": None}):
            for times, ran in (((0, 6000), 1), ((6000, 7000), 2), ((9000, 9500), 3)):
                found = report(change=thirds(*times, ran=ran, **middle))
                self.assertEqual((found["protection"], row(found, "unit-tests")["evidence"]["proposed"]["attempt"]), ("intact", ran))
            for times, ran in (((0, 6000), 2), ((0, 6000), 3), ((6000, 7000), 3), ((6000, 9500), 1)):
                self.refused(thirds(*times, ran=ran, **middle), "order_conflict")

    def test_only_the_origin_names_the_workflow(self) -> None:
        named = both(put("policy.obligations.0.workflow", "tests.yml"), put("baseline.attempts.0.workflow", "tests.yml"))
        rounds = ({"tests": (100, 0, 2000, "success"), "lint": (101, 0, 2000, "failure")}, {"lint": (201, 2000, 4000, "success")})
        for xml in (None, REDS["A"]):
            seen = []
            for listed in ({}, {1: ("tests@1",)}):
                for own in (None, "unknown"):
                    told = both(named, run_of(*rounds, listed=listed), put("proposed.attempts.1.workflow", "tests.yml"), put(ATTEMPT + "workflow", own),
                                *([each_tests(junit_xml=xml)] if xml else []))
                    seen.append(self.refused(told)["obligations"])
                    self.refused(both(told, each_tests(workflow=None)))
            self.assertEqual(seen, [seen[0]] * 4)
        told = both(named, run_of(*rounds, listed={1: ("tests@1",)}), put(ATTEMPT + "workflow", "tests.yml"))
        self.assertEqual(report(change=told)["protection"], "intact")

    def test_an_adverse_report_of_an_unverified_copy_is_open_not_proven(self) -> None:
        def copied(xml: Optional[str], head: str = "unknown", **job: Any) -> Callable[[Doc], None]:
            return both(stopped(junit_xml=None, end_ms=7000), lambda d: d["proposed"]["attempts"].append(
                {**copy.deepcopy(d["proposed"]["attempts"][1]), "head_sha": head}), put("proposed.attempts.2.jobs.0.junit_xml", xml),
                lambda d: d["proposed"]["attempts"][2]["jobs"][0].update(job))
        for name, xml in REDS.items():
            found = self.refused(copied(xml), "unbound_failure")
            self.assertEqual([(c["case"], c["status"]) for a in found["attempts"][2:] for f in a["findings"] for c in f["cases"] if c["status"] != "unknown"],
                             [(f"Suite.{name}", "failed")])
            self.assertEqual((found["history"][1]["failed"], row(found, "unit-tests")["proposed"]), (0, "unknown"))
            self.assertEqual(report(change=copied(xml, "c" * 40))["protection"], "failed")
            recovered = both(copied(xml), lambda d: d["proposed"]["attempts"].append({**rerun(), "attempt": 3, "run_attempt": 3}))
            self.refused(recovered, "head_sha_unverified")
        for xml in ("<", TestGoverningEvidence.SKIP):
            self.refused(copied(xml), "unbound_result")
        for xml in (None, suite(("A", "passed"), ("B", "passed"))):
            self.refused(copied(xml), "head_sha_unverified")
            self.assertEqual(report(change=copied(xml, "c" * 40))["protection"], "intact")


def each_tests(**fields: Any) -> Callable[[Doc], None]:
    return lambda doc: [job.update(fields) for a in doc["proposed"]["attempts"] for job in a["jobs"] if job["name"] == "tests"]


class TestLostResults(Refusing):
    def test_a_retry_that_ran_without_results_restores_no_older_pass(self) -> None:
        def retry(jobs: Any = None, **fields: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                first = {key: value for key, value in doc["proposed"]["attempts"][0].items() if key not in ("jobs", "outcome")}
                doc["proposed"]["attempts"].append({**first, **SECOND, **fields, **({} if jobs is None else {"jobs": jobs})})
            return change
        for times in ({"completed_ms": 7000}, {"start_ms": 6000}, {"completed_at": "2026-01-01T00:00:06Z"}):
            for jobs in ([], None):
                for more in ({}, {"change": "unknown"}, {"head_sha": None}, {"outcome": "failed", "change": "unknown"}, {"outcome": "not_run"},
                             {"outcome": "cancelled", "ok": True}):
                    self.refused(retry(jobs=jobs, **times, **more))
                self.assertEqual(report(change=retry(jobs=jobs, outcome="cancelled", **times))["protection"], "intact")
        self.refused(retry(outcome="failed", change="unknown"))
        green = {"id": "g", "name": "lint", "outcome": "passed", "start_ms": 6000, "end_ms": 7000}
        self.refused(retry(outcome="failed", change="unknown", jobs=[green]), "result_not_reported")
        for idle in ({"outcome": "not_run"}, {"outcome": "skipped"}, {}):
            self.assertEqual(report(change=retry(**idle))["protection"], "intact", idle)
        recovered = both(retry(completed_ms=6000), lambda d: d["proposed"]["attempts"].append({**rerun(), "attempt": 3, "run_attempt": 3}))
        self.assertEqual(report(change=recovered)["protection"], "intact")

    def test_every_job_that_may_be_the_owed_one_keeps_its_cases(self) -> None:
        def told(xml: Any) -> Doc:
            def change(doc: Doc) -> None:
                both(put("policy.obligations.0.workflow", "ci"), put("baseline.attempts.0.workflow", "ci"))(doc)
                first = doc["proposed"]["attempts"][0]
                first["jobs"].append({**first["jobs"][0], "id": "n", "junit_xml": xml})
                doc["proposed"]["attempts"].append({**rerun(), "workflow": "ci", "run_id": "clean", "run_attempt": 1})
            return report(change=change)
        clean = suite(("A", "passed"), ("B", "passed"))
        found = [told(xml) for xml in (clean, REDS["A"], REDS["B"])]
        self.assertEqual([f["protection"] for f in found], ["intact"] * 3)
        failed = [[c["case"] for f in doc["attempts"][1]["findings"] for c in f["cases"] if c["status"] == "failed"] for doc in found]
        self.assertEqual(failed, [[], ["Suite.A"], ["Suite.B"]])


class TestEveryClock(Refusing):
    def test_a_time_only_a_later_listing_states_must_fit_the_round(self) -> None:
        def change(start: int, stated: bool = False, listed: bool = True) -> Callable[[Doc], None]:
            def apply(doc: Doc) -> None:
                kept(put("proposed.attempts.1.triggered_ms", None), first={"triggered_ms": None})(doc)
                one, two = doc["proposed"]["attempts"]
                first = {**one["jobs"][1], "outcome": "failed", "start_ms": start, "end_ms": start + 1000}
                two["jobs"] += [{**first, "run_attempt": 1}] if listed else []
                one["jobs"] = [first if stated else {**first, "start_ms": None, "end_ms": None}]
            return apply
        self.refused(change(7000), "relisted_conflict")
        self.refused(change(7000, stated=True), "order_conflict")
        for stated in (True, False):
            plain, found = (report(change=change(0, stated, listed)) for listed in (False, True))
            self.assertEqual(standing(found), standing(plain))
            self.assertFalse({"order_conflict", "relisted_conflict"} & codes(found))

    def test_an_unverified_copy_never_hides_an_impossible_order(self) -> None:
        def change(doc: Doc) -> None:
            one = doc["proposed"]["attempts"][0]
            two = {**copy.deepcopy(one), "attempt": 2, "run_id": "new", "receipt_id": "n", "triggered_ms": None}
            one["triggered_ms"] = None
            for job, later in zip(one["jobs"], two["jobs"], strict=True):
                job.update(start_ms=7000, end_ms=8000)
                later["id"] += "-new"
            one["jobs"][1]["outcome"] = "failed"
            extra = {"id": "x", "name": "extra", "outcome": "passed", "start_ms": 8000, "end_ms": 9000}
            doc["proposed"]["attempts"] += [two, {**two, "head_sha": "unknown", "jobs": [extra]}]
        self.refused(change, "order_conflict")

    def test_a_kept_session_is_charged_whole_or_not_at_all(self) -> None:
        def cost(start: int, end: int, lint: int, first: Optional[Doc] = None) -> list[Any]:
            change = kept(put("proposed.attempts.1.runner_id", "mac"), put("proposed.attempts.1.start_ms", start), put("proposed.attempts.1.end_ms", end),
                          put("proposed.attempts.1.jobs.0.start_ms", lint), put("proposed.attempts.1.jobs.0.end_ms", lint + 1000), first=first, listed=True)
            return [report(change=change)[view]["runner_ms"]["proposed"] for view in ("recurring", "delivery")]
        self.assertEqual(cost(6000, 17000, 16000), [None, 23000])  # two rounds did the plan between them, so neither is one run of it
        self.assertEqual(cost(6000, 7000, 6000), [None, 13000])
        self.assertEqual(cost(6000, 6001, 6000), [None, None])
        for end, spent in ((6000, 7000), (9000, 10000)):  # a session is charged for all the time it held its runner
            self.assertEqual(cost(6000, 7000, 6000, {"runner_id": "host", "start_ms": 0, "end_ms": end}), [None, spent])


class TestStatedTwice(Refusing):
    """A start or end given on two timelines is no known instant, but neither statement may be ignored."""

    def elapsed(self, *changes: Callable[[Doc], Any]) -> list[Any]:
        found = report(change=both(*changes))
        return [found[view]["elapsed_ms"]["proposed"] for view in ("recurring", "delivery")]

    def test_both_statements_still_limit_the_window(self) -> None:
        for field, stamp, whole in (("completed_at", "2026-01-01T00:00:06Z", both(put(ATTEMPT + "completed_ms", 1), put(LINT + "end_ms", 1))),
                                    ("started_at", "2026-01-01T00:00:00Z", both(put(ATTEMPT + "triggered_ms", 5000), put(LINT + "start_ms", 5000)))):
            for twice in ([], [put(ATTEMPT + "jobs.0." + field, stamp)]):
                self.assertEqual(self.elapsed(whole, *twice), [None, None], field)
        self.assertEqual(self.elapsed(put(LINT + "started_at", "2026-01-01T00:00:00Z")), [6000, 6000])
        for own in ("start", "end"):  # a time on the other timeline alone is work this window cannot place
            field = "started_at" if own == "start" else "completed_at"
            alone = both(put(ATTEMPT + "completed_ms", 6000), put(LINT + f"{own}_ms", None), put(LINT + field, "2026-01-01T00:00:00Z"))
            self.assertEqual(self.elapsed(alone), [None, None], own)
        on_utc = both(put(ATTEMPT + "triggered_ms", None), put(ATTEMPT + "created_at", "2026-01-01T00:00:00Z"),
                      put(ATTEMPT + "completed_at", "2026-01-01T00:00:01Z"))
        times = lambda end, **more: lambda d: [job.update(start_ms=None, end_ms=None, started_at="2026-01-01T00:00:00Z", completed_at=end, **more)
                                               for job in d["proposed"]["attempts"][0]["jobs"]]
        self.assertEqual(self.elapsed(on_utc, times("2026-01-01T00:00:01Z")), [1000, 1000])
        self.assertEqual(self.elapsed(on_utc, times("2026-01-01T00:00:06Z"), put(LINT + "end_ms", 1)), [None, None])
        session = both(put(ATTEMPT + "completed_ms", 1), put(ATTEMPT + "end_ms", 6000), put(ATTEMPT + "completed_at", "2026-01-01T00:00:06Z"))
        self.assertEqual(self.elapsed(session), [None, None])


class TestUnverifiedPeers(Refusing):
    """A record that does not know its own context vouches for no other record and adds nothing to the bill."""

    def test_two_unknowns_do_not_complete_each_other(self) -> None:
        inputs = DOCS["normal"]["proposed"]["inputs"]
        plan = put(ATTEMPT + "inputs", {**inputs, "plan": "unknown"})
        self.refused(both(plan, again(inputs=inputs, head_sha="unknown")), "plan_unverified")
        self.refused(both(plan, again(inputs=inputs, head_sha="unknown")), "head_sha_unverified")
        self.refused(both(plan, again(inputs=inputs)), "plan_unverified")  # nor does a known value replace one said to be unknown
        self.assertEqual(deltas(report(change=again(inputs=inputs))), [2000, -3000, 2000, -3000])

    def test_a_receipt_is_named_only_by_a_usable_name(self) -> None:
        def receipts(mode: str, field: str, *values: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                doc["change"] = "feat" if mode == "local" else 42
                first = doc["proposed"]["attempts"][0]
                first.pop("jobs")
                doc["proposed"]["attempts"] = [{**first, "receipt": {"target_mode": mode, "hook_results": [{"name": "check", "ok": True}],
                                                                     **({} if value is None else {field: value})}} for value in values]
            return change
        for mode, field, good in (("pr", "pr_number", 42), ("local", "branch", "feat")):
            for values in ((None,), (None, None), (None, "unknown"), ("unknown", None), ("unknown",), (None, []), (None, good)):
                self.refused(receipts(mode, field, *values), "receipt_target_unverified", "command-only")
            self.assertEqual(report("command-only", receipts(mode, field, good, good))["protection"], "intact")

    def test_work_only_an_unverified_record_states_is_no_known_charge(self) -> None:
        extra = {"id": "x", "name": "extra", "outcome": "passed", "start_ms": 0, "end_ms": 5000}
        for fields in ({"head_sha": "unknown"}, {"change": "unknown"}, {"inputs": None}):
            found = report(change=both(again(jobs=(0,)), put("proposed.attempts.1.jobs", [extra]), lambda d, f=fields: d["proposed"]["attempts"][1].update(f)))
            self.assertEqual([metrics(found, view)[1] for view in ("recurring", "delivery")], [None, None], fields)
            self.assertEqual(found["delivery"]["runner_ms"]["partial"]["proposed"], 12000, fields)
            self.assertNotIn(5000, [c["runner_ms"] for c in found["contributors"] if c["side"] == "proposed"])
        found = report(change=both(again(jobs=(0,)), put("proposed.attempts.1.jobs", [extra, extra])))
        self.assertEqual([metrics(found, view)[1] for view in ("recurring", "delivery")], [17000, 17000])

    def test_a_retry_of_an_unknown_change_is_neither_its_failure_nor_its_spend(self) -> None:
        for run in ({}, {"run_id": "side-run", "run_attempt": 1}):
            for field, value in (("change", "unknown"), ("change", []), ("repository", "unknown"), ("pr_number", "unknown"), ("change", 42)):
                known = value == 42
                retry = both(retest(1, outcome="failed", end_ms=7000), lambda d, run=run: d["proposed"]["attempts"][1].update(run),
                             put(f"proposed.attempts.1.{field}", value))
                found = report(change=retry)
                self.assertEqual(found["protection"], "failed" if known else "insufficient_evidence")
                self.assertEqual((metrics(found, "delivery")[1], found["attempts"][-1]["runner_ms"]), (13000, 1000) if known else (None, None))
                self.assertEqual(sum(c["runner_ms"] for c in found["contributors"] if (c["view"], c["side"]) == ("delivery", "proposed")),
                                 13000 if known else 12000)
                history = found["history"][1]
                self.assertEqual([history[k] for k in ("attempts", "retries", "failed", "final_outcome")],
                                 [2, 1, 1, "failed"] if known else [2, 1, 0, "unknown"])
                self.assertEqual([f["obligation"] for f in found["attempts"][-1]["findings"]], ["static-checks"])

    def test_a_retry_whose_jobs_are_lost_restores_no_older_pass(self) -> None:
        for jobs in ([None], [{}], ["x", None], "x", [], [None, {"id": "l", "name": "lint", "outcome": "passed", "start_ms": 6000, "end_ms": 7000}]):
            lost = both(put(ATTEMPT + "jobs.0.end_ms", 2000), retest(), put("proposed.attempts.1.jobs", jobs))
            found = self.refused(lost)
            self.assertEqual((row(found, "unit-tests")["proposed"], found["history"][1]["final_outcome"]), ("unknown", "unknown"), jobs)
            self.refused(both(lost, third()))
            clean = report(change=both(lost, lambda d: d["proposed"]["attempts"].append({**rerun(), "attempt": 3, "run_attempt": 3})))
            whole = jobs == []  # what cannot be read or has no name may be anything, whatever came later
            self.assertEqual(clean["protection"], "intact" if whole else "insufficient_evidence", jobs)
            for fields in ({"head_sha": OTHER}, {"base_sha": OTHER}, {"change": 7, "run_id": "p", "run_attempt": 1}, {"scope": "push", "trigger": "push", "run_id": "p", "run_attempt": 1}):
                other = report(change=both(lost, lambda d, f=fields: d["proposed"]["attempts"][1].update(f)))
                self.assertEqual(other["protection"], "intact" if whole else "insufficient_evidence", (jobs, fields))
        self.assertEqual(report(change=both(retest(), put("proposed.attempts.1.jobs", []), put("proposed.attempts.1.outcome", "cancelled")))["protection"], "intact")
        red = both(put(PROPOSED_XML, REDS["A"]), retest(), put("proposed.attempts.1.jobs", [None]))
        found = self.refused(red, "job_unreadable")
        self.assertEqual((row(found, "unit-tests")["proposed"], found["history"][1]["failed"]), ("failed", 1))


class TestOpenQuestions(Refusing):
    """A result that may answer one owed check or another settles neither, and is told once with all its detail."""

    SKIP = TestGoverningEvidence.SKIP

    def findings(self, found: Doc, at: int = -1) -> list[tuple[str, str, dict[str, str]]]:
        return [(f["obligation"], f["status"], {c["case"]: c["status"] for c in f["cases"]}) for f in found["attempts"][at]["findings"]]

    def test_a_job_without_a_name_keeps_its_case_detail(self) -> None:
        for field in ("name", "shard"):
            unnamed = lambda xml, field=field: retest(junit_xml=xml, **{field: None if field == "name" else "unknown"})
            for xml, case, status in ((REDS["A"], "Suite.A", "failed"), (REDS["B"], "Suite.B", "failed"), (self.SKIP, "Suite.A", "skipped")):
                found = self.refused(unnamed(xml), "unbound_failure" if status == "failed" else "unbound_result")
                (labels, state, cases), = self.findings(found)
                self.assertEqual((state, cases), ("unknown", {case: status}))
                self.assertIn("unit-tests", labels.split("+"))
                self.assertEqual(found["history"][1]["failed"], 0)
            self.assertEqual(self.findings(report(change=unnamed(suite(("A", "passed"), ("B", "passed"))))), [])
        beside = both(retest(), lambda d: d["proposed"]["attempts"][1]["jobs"].append(
            {**d["proposed"]["attempts"][1]["jobs"][0], "id": "n", "name": None, "junit_xml": REDS["B"]}))
        self.assertEqual(self.findings(self.refused(beside))[0][2], {"Suite.B": "failed"})
        self.assertEqual(report(change=retest(junit_xml=REDS["A"]))["protection"], "failed")

    def test_only_the_case_that_failed_is_said_to_have_failed(self) -> None:
        unknown_head = put("proposed.attempts.1.head_sha", None)
        for named in ({"name": None}, {}):
            for name, xml in REDS.items():
                found = self.refused(both(retest(junit_xml=xml, **named), *([] if named else [unknown_head])), "unbound_failure")
                told = {g["case"]: g["code"] for g in found["gaps"] if g["obligation"] == "unit-tests" and g["case"]}
                self.assertEqual(told, {f"Suite.{n}": "unbound_failure" if n == name else "case_unbound" for n in "AB"})
        pair = both(retest(junit_xml=REDS["A"], name=None), lambda d: d["proposed"]["attempts"][1]["jobs"].append(
            {**d["proposed"]["attempts"][1]["jobs"][0], "id": "n", "junit_xml": self.SKIP.replace("'A'", "'C'").replace("'B'", "'A'").replace("'C'", "'B'")}))
        told = {g["case"]: g["code"] for g in self.refused(pair, "unbound_failure")["gaps"] if g["obligation"] == "unit-tests" and g["case"]}
        self.assertEqual(told, {"Suite.A": "unbound_failure", "Suite.B": "unbound_result"})

    def two_events(self, trigger: Any = None, side: str = "proposed", retry: bool = False, **job: Any) -> Callable[[Doc], None]:
        """The tests job is owed on two events; only one of the sides says which event each run was for."""
        def change(doc: Doc) -> None:
            tests = doc["policy"]["obligations"][0]
            doc["policy"]["obligations"] = [tests, {**tests, "id": "other", "trigger": "workflow_dispatch"}]
            for name in ("baseline", "proposed"):
                first = doc[name]["attempts"][0]
                first["jobs"] = first["jobs"][:1]
                if name != side:
                    second = {**copy.deepcopy(first), "trigger": "workflow_dispatch", "run_id": f"{name}-2", "receipt_id": f"{name}-2"}
                    second["jobs"][0]["id"] = f"{name}-2"
                    doc[name]["attempts"].append(second)
            first = doc[side]["attempts"][0]
            attempt = {**copy.deepcopy(first), **SECOND} if retry else first
            attempt["trigger"] = trigger
            attempt["jobs"][0].update({**job, **({"id": "retry-tests", "start_ms": 6000, "end_ms": 7000} if retry else {})})
            if retry:
                first.update(run_id="first-run")
                doc[side]["attempts"].append(attempt)
        return change

    def test_an_untold_event_settles_neither_of_two(self) -> None:
        clean = suite(("A", "passed"), ("B", "passed"))
        for side in ("baseline", "proposed"):
            at = 0 if side == "baseline" else -1
            for trigger in (None, "unknown"):
                for job, cases in (({"junit_xml": REDS["A"]}, {"Suite.A": "failed", "Suite.B": "unknown"}),
                                    ({"junit_xml": self.SKIP}, {"Suite.A": "skipped", "Suite.B": "unknown"}),
                                    ({"junit_xml": clean}, {"Suite.A": "unknown", "Suite.B": "unknown"}),
                                    ({"outcome": "failed", "junit_xml": None}, {"Suite.A": "unknown", "Suite.B": "unknown"})):
                    for copies in ([], [lambda d, side=side: d[side]["attempts"].append(copy.deepcopy(d[side]["attempts"][-1 if side == "proposed" else 0]))]):
                        found = report(change=both(self.two_events(trigger, side, **job), *copies))
                        self.assertEqual({o[side] for o in found["obligations"]} | {c[side] for o in found["obligations"] for c in o["cases"]}, {"unknown"})
                        self.assertEqual(deltas(found), [None] * 4)
                        self.assertIn("trigger_unverified", codes(found, side))
                        self.assertEqual(self.findings(found, at), [("other+unit-tests", "unknown", cases)])
                        self.assertEqual(next(h for h in found["history"] if h["side"] == side)["failed"], 0)  # shown, but not booked
        later = self.refused(self.two_events(None, retry=True, junit_xml=REDS["A"]), "trigger_unverified")
        self.assertEqual({c["proposed"] for o in later["obligations"] for c in o["cases"]}, {"unknown"})
        for trigger, hit in (("pull_request", "unit-tests"), ("workflow_dispatch", "other")):
            told = report(change=self.two_events(trigger, junit_xml=REDS["A"]))
            self.assertEqual({o["id"]: o["proposed"] for o in told["obligations"]}, {"unit-tests": "unknown", "other": "unknown", hit: "failed"})
            self.assertEqual(self.findings(told), [(hit, "failed", {"Suite.A": "failed"})])

    def test_a_failed_hook_of_an_untold_event_is_one_failure(self) -> None:
        def change(doc: Doc) -> None:
            doc["policy"]["obligations"].append({**doc["policy"]["obligations"][0], "id": "nightly", "trigger": "schedule"})
            attempt = doc["proposed"]["attempts"][0]
            del attempt["jobs"], attempt["trigger"]
            attempt["receipt"] = {"status": "fail", "hook_results": [{"name": "check", "ok": False}]}
        found = self.refused(change, "trigger_unverified", "command-only")
        self.assertEqual({o["proposed"] for o in found["obligations"]}, {"unknown"})
        self.assertEqual((self.findings(found), found["history"][-1]["failed"]), ([("command:check+nightly", "unknown", {})], 1))

    def test_a_failure_without_an_event_clears_no_other_case(self) -> None:
        found = report(change=both(lambda d: d["proposed"]["attempts"][0].pop("trigger"), put(PROPOSED_XML, REDS["A"])))
        self.assertEqual([c["proposed"] for c in row(found, "unit-tests")["cases"]], ["failed", "unknown"])

    def test_one_run_does_not_answer_for_a_new_stage(self) -> None:
        def staged(**fields: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                doc["proposed"]["inventory"] = copy.deepcopy(doc["policy"]["obligations"])
                doc["proposed"]["inventory"][0].update(fields)
            return change
        found = self.refused(staged(stage="late"), "stage_unverified")
        self.assertEqual([row(found, name)[side] for name in ("unit-tests", "unit-tests:added") for side in ("baseline", "proposed")],
                         ["passed", "passed", "unknown", "unknown"])
        self.assertEqual(found["attempts"][-1]["findings"], [])
        red = report(change=both(staged(stage="late"), put(PROPOSED_XML, REDS["A"])))
        self.assertEqual((red["protection"], self.findings(red)), ("failed", [("unit-tests", "failed", {"Suite.A": "failed"})]))
        self.assertEqual(deltas(report(change=staged())), [2000, -3000, 2000, -3000])
        self.assertEqual(report(change=staged(stage="late", job="lint", cases=None, level="job"))["protection"], "insufficient_evidence")


class TestExplicitNull(Refusing):
    def test_a_null_borrows_nothing_from_the_side(self) -> None:
        for path in (ATTEMPT, LINT, ATTEMPT + "jobs.0."):
            for field, value, code in (("runner_profile", {"pr": None}, "runner_profile"), ("runner_profile", None, "runner_profile"),
                                       ("head_sha", None, "head_sha"), ("base_sha", None, "base_sha"), ("policy_version", None, "policy_version"),
                                       ("inputs", {"plan": None}, "plan"), ("inputs", None, "workload")):
                self.refused(put(path + field, value), f"{code}_unverified")
            for good in ({"pr": "linux-4cpu"}, {"push": None}, {}):
                self.assertEqual(deltas(report(change=put(path + "runner_profile", good))) != [None] * 4, path != ATTEMPT or "pr" in good)

    def test_a_null_subject_event_or_scope_inherits_nothing(self) -> None:
        named = both(*(put(path, "ci") for path in ("policy.obligations.0.workflow", "policy.obligations.1.workflow",
                                                    "baseline.attempts.0.workflow", ATTEMPT + "workflow")))
        fields = {"repository": "repository_unverified", "repo": "repository_unverified", "change": "change_unverified",
                  "pr_number": "change_unverified", "trigger": "trigger_unverified", "workflow": None, "scope": "unresolved_scope",
                  "journey_base_sha": "base_sha_unverified"}
        same = {"repository": "example/project", "repo": "example/project", "change": 42, "pr_number": 42, "trigger": "pull_request",
                "workflow": "ci", "scope": "pr", "journey_base_sha": "b" * 40}
        self.assertEqual(fields.keys(), same.keys())
        for field, code in fields.items():
            for path in (ATTEMPT, LINT, ATTEMPT + "jobs.0."):
                self.refused(both(named, put(path + field, None)), code)
                self.assertEqual(deltas(report(change=both(named, put(path + field, same[field])))), [2000, -3000, 2000, -3000], field)
            for path in ("proposed.attempts.1.", "proposed.attempts.1.jobs.0."):  # nor does such a retry replace a bound failure
                retried = both(named, put(PROPOSED_XML, REDS["A"]), lambda d: d["proposed"]["attempts"].append({**rerun(), "workflow": "ci"}))
                self.assertEqual(report(change=retried)["protection"], "intact")
                self.assertNotEqual(report(change=both(retried, put(path + field, None)))["protection"], "intact", (path, field))
        for field in ("change", "repository"):
            lost = report(change=both(retest(1, outcome="failed", end_ms=7000), put(f"proposed.attempts.1.{field}", None)))
            self.assertEqual((lost["protection"], metrics(lost, "delivery")[1], lost["history"][1]["failed"]), ("insufficient_evidence", None, 0))

    def test_a_null_in_a_receipt_is_unknown_too(self) -> None:
        def receipt(hook: Doc, **fields: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                attempt = doc["proposed"]["attempts"][0]
                del attempt["jobs"]
                attempt["receipt"] = {"status": "pass", "hook_results": [{"name": "check", "ok": True, **hook}], **fields}
            return change
        for name, value in (("runner_profile", {"handoff": None}), ("runner_profile", None), ("head_sha", None), ("inputs", {"plan": None})):
            code = f"{'plan' if name == 'inputs' else name}_unverified"
            self.refused(receipt({}, **{name: value}), code, "command-only")
            self.refused(receipt({name: value}), code, "command-only")
        self.refused(receipt({}, journey_base_sha=None), "base_sha_unverified", "command-only")
        for good in ({}, {"runner_profile": {"pr": None}}, {"base_sha": None}):
            self.assertEqual(report("command-only", receipt({}, **good))["protection"], "intact", good)


class TestEquivalentHistories(unittest.TestCase):
    """Random histories of both sides: how a fact is told changes nothing, and losing one never helps."""

    def history(self, rng: random.Random, side: str) -> tuple[list[dict[str, tuple[int, int, int, str]]], dict[int, tuple[str, ...]]]:
        rounds: list[dict[str, tuple[int, int, int, str]]] = []
        listed, now, uid = {}, 0, 1000 if side == "baseline" else 2000
        for index in range(rng.randint(1, 4)):
            names = ("tests", "lint") if index == 0 else rng.choice((("tests", "lint"), ("tests",), ("lint",)))
            own, begun = {}, now
            for name in names:
                uid += 1
                own[name] = (uid, begun, begun + rng.randint(1, 9) * 1000, rng.choice(("success", "success", "failure")))
            now = max(end for _, _, end, _ in own.values())
            old = [f"{name}@{at + 1}" for at, past in enumerate(rounds) for name in past]
            listed[index] = tuple(rng.sample(old, rng.randint(0, len(old))))
            rounds.append(own)
        return rounds, listed

    def build(self, plans: dict[str, Any], listed: bool = True, stated: bool = True) -> Callable[[Doc], None]:
        return both(*(run_of(*rounds, listed=refs if listed else {}, side=side, stated=stated) for side, (rounds, refs) in plans.items()),
                    lambda d: [holder.update(run_id=101 if side == "baseline" else 202) for side in plans for a in d[side]["attempts"] for holder in (a, *a["jobs"])])

    def assert_no_new_credit(self, before: Doc, after: Doc, case: Any) -> None:
        self.assertTrue(before["protection"] == "intact" or after["protection"] != "intact", case)
        gained = [(view, metric) for view in ("recurring", "delivery") for metric in ("runner_ms", "elapsed_ms")
                  if after[view][metric]["valid"] and not before[view][metric]["valid"]]
        self.assertEqual(gained, [], case)

    def test_a_job_that_only_a_later_round_lists_has_no_origin(self) -> None:
        rng, moved = random.Random(703), 0
        for _ in range(40):
            plans = {side: self.history(rng, side) for side in ("baseline", "proposed")}
            whole = self.build(plans)
            kept_ = [(side, number, uid) for side, (rounds, listed) in plans.items() for refs in listed.values() for name, number in (
                (ref.split("@")[0], int(ref.split("@")[1])) for ref in refs) for uid in [rounds[number - 1][name][0]]]
            if not kept_:
                continue
            side, number, uid = rng.choice(kept_)

            def gone(doc: Doc, side: str = side, number: int = number, uid: int = uid) -> None:
                jobs = doc[side]["attempts"][number - 1]["jobs"]
                jobs[:] = [job for job in jobs if job["id"] != uid]
            found = report(change=both(whole, gone))
            self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), plans)
            self.assertIn("origin_unresolved", codes(found, side))
            moved += 1
        self.assertGreater(moved, 10)

    def test_how_a_history_is_told_decides_nothing(self) -> None:
        rng, compared, measured = random.Random(701), 0, 0
        for _ in range(60):
            plans = {side: self.history(rng, side) for side in ("baseline", "proposed")}
            plain = report(change=self.build(plans, listed=False))

            def scramble(doc: Doc) -> None:
                for side in ("baseline", "proposed"):
                    attempts = doc[side]["attempts"]
                    attempts += copy.deepcopy(rng.sample(attempts, rng.randint(0, len(attempts))))
                    rng.shuffle(attempts)
                    for attempt in attempts:
                        attempt["jobs"] += copy.deepcopy(attempt["jobs"][:rng.randint(0, 1)])
                        rng.shuffle(attempt["jobs"])
            for stated in (True, False):
                self.assertEqual(standing(report(change=both(self.build(plans, stated=stated), scramble))), standing(plain), plans)
            compared += plain["recurring"]["runner_ms"]["valid"]
            for side, (rounds, _) in plans.items():
                spent = [sum(end - begun for _, begun, end, _ in own.values()) for own in rounds]
                self.assertEqual([a["runner_ms"] for a in plain["attempts"] if a["side"] == side], spent)
                self.assertEqual(plain["delivery"]["runner_ms"][side], sum(spent))
                last = {name: own[name] for own in rounds for name in own}
                clean = all(outcome == "success" for *_, outcome in last.values())
                cost = spent[-1] if clean and len(rounds[-1]) == 2 else None  # what several rounds did in part is no run of the plan
                measured += cost is not None
                self.assertEqual(plain["recurring"]["runner_ms"][side], cost)
                self.assertEqual({o[side] for o in plain["obligations"]} == {"passed"}, clean)
        self.assertGreater(measured, 20)
        self.assertGreater(compared, 2)

    def lost(self, field: str, side: str, at: int, uid: int) -> Callable[[Doc], None]:
        """Leave one fact out of attempt ``at``, or out of every record of the job ``uid``."""
        def change(doc: Doc) -> None:
            attempts = doc[side]["attempts"]
            holders = [attempts[at]] if field in ("context", "scope", "trigger") else [
                job for attempt in attempts for job in attempt["jobs"] if job["id"] == uid]
            for holder in holders:
                holder[field] = "unknown" if field in ("head_sha", "runner_profile") else None
        return change

    def test_losing_a_fact_earns_nothing(self) -> None:
        rng = random.Random(702)
        for _ in range(80):
            plans = {side: self.history(rng, side) for side in ("baseline", "proposed")}
            side = rng.choice(("baseline", "proposed"))
            at = rng.randrange(len(plans[side][0]))
            uid = rng.choice([uid for uid, *_ in plans[side][0][at].values()])
            field = rng.choice(("conclusion", "junit_xml", "head_sha", "context", "scope", "runner_profile", "trigger"))
            whole, case = self.build(plans), (plans, side, at, uid, field)
            before, after = report(change=whole), report(change=both(whole, self.lost(field, side, at, uid)))
            self.assert_no_new_credit(before, after, case)
            self.assertEqual(self.failures_reported(after, uid if field in ("conclusion", "junit_xml", "scope") else 0),
                             self.failures_reported(before, uid if field in ("conclusion", "junit_xml", "scope") else 0), case)

    def failures_reported(self, found: Doc, changed: int) -> Any:
        """Which checks each attempt says failed; nothing when the result itself was taken away."""
        return None if changed else [(a["side"], a["receipt"], sorted(f["obligation"] for f in a["findings"] if f["status"] == "failed"))
                                     for a in found["attempts"]]


class TestInventoryNames(unittest.TestCase):
    def test_a_conditional_step_is_an_unresolved_condition(self) -> None:
        def conditional(*steps: Any, **job: Any) -> bool:
            doc = {"on": "push", "jobs": {"test": {"steps": list(steps), **job}}}
            found = inventory.summarize([inventory.github_inventory("ci.yml", doc)])
            self.assertNotIn("zebra", json.dumps(found))
            self.assertEqual("condition" in found["inventory"][0], "condition_unresolved" in {g["code"] for g in found["gaps"]})
            return "condition" in found["inventory"][0]
        for value in ("github.zebra", "failure()", "${{ always() && github.zebra }}", False, None):
            self.assertTrue(conditional({"uses": "x"}, {"run": "check", "if": value}), value)
        for value in ("always()", "${{ always() }}", "${{success()}}", True):
            self.assertFalse(conditional({"run": "check", "if": value}), value)
        self.assertFalse(conditional({"run": "check"}, "odd"))
        self.assertFalse(conditional(steps=None))

    def test_a_conditional_pipeline_is_an_unresolved_condition(self) -> None:
        jobs = {"lint": {"script": "check", "stage": "build"}, "unit": {"script": "check"}}
        tag = {"if": "$CI_COMMIT_TAG == 'zebra'"}

        def conditional(*workflow: Any) -> set[bool]:
            found = inventory.gitlab_inventory({**jobs, **({"workflow": workflow[0]} if workflow else {})})
            self.assertNotIn("zebra", json.dumps(found))
            self.assertEqual([r["stage"] for r in found.rows], ["build", None])
            gaps = {g["obligation"] for g in found.gaps if g["code"] == "condition_unresolved"}
            self.assertEqual(gaps, {r["id"] for r in found.rows if "condition" in r})
            return {"condition" in r for r in found.rows}
        for workflow in ({"rules": [tag]}, {"rules": [{**tag, "when": "never"}, {"when": "always"}]}, {"rules": []}, {"rules": "zebra"}, "zebra",
                         {"rules": [{"changes": ["zebra"]}]}, {"rules": ["zebra"]}, {"rules": [{"when": "never"}]}):
            self.assertEqual(conditional(workflow), {True}, workflow)
        for workflow in ({"name": "zebra"}, {"rules": [{"when": "always"}]}, {"rules": [tag, {"when": "always"}]}, None):
            self.assertEqual(conditional(workflow), {False}, workflow)
        self.assertEqual(conditional(), {False})

    def test_a_step_whose_failure_is_ignored_is_a_gap(self) -> None:
        def gaps(value: Any, **job: Any) -> set[str]:
            doc = {"on": "push", "jobs": {"test": {"steps": [{"run": "check", "continue-on-error": value}], **job}}}
            return {g["code"] for g in inventory.github_inventory("ci.yml", doc).gaps}
        for value in (True, "${{ matrix.experimental }}", "true"):
            self.assertEqual(gaps(value), {"required_unknown", "step_failure_ignored"})
        for value in (False, None, "${{ false }}"):
            self.assertEqual(gaps(value), {"required_unknown"})
        self.assertEqual(gaps(None, **{"continue-on-error": True}), set())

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
