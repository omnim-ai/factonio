"""Verification economics (`harness/economy.py` and its CLI): replayed evidence, protection, cost and discovery.

Kept fast: `tools/mutation_check.py` reruns this module once per mutant. Every case starts from a public example.
"""

from __future__ import annotations

import ast
import contextlib
import copy
import io
import json
import random
import shutil
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from typing import Any, Callable, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.entrypoints import commands_economy as cli
from factonio.foundation.ports import CaseReportParser, ReportParseError
from factonio.foundation.registries import REPORT_PARSER_REGISTRY
from factonio.harness.economy import EconomyInputError, evaluate_economy
from factonio.harness.economy_parts import accounting, evidence, inventory, records

EXAMPLES = PLUGIN_ROOT / "docs" / "examples" / "economy"
NAMES = ("factonio", "normal", "skipped", "retry", "command-only")
TEXTS = {name: (EXAMPLES / f"{name}.json").read_text(encoding="utf-8") for name in NAMES}
DOCS = {name: json.loads(text) for name, text in TEXTS.items()}
Doc = dict[str, Any]


def example(name: str = "normal", change: Optional[Callable[[Doc], Any]] = None) -> Doc:
    doc: Doc = json.loads(TEXTS[name])
    if change is not None:
        change(doc)
    return doc


def numbered(doc: Doc) -> Doc:
    """``doc`` as a complete export states it: where a side has several attempts, each of them and each job it lists has a
    numeric run and round, a job listed again that of the attempt that first listed it. A stated value is never replaced
    by another one, only a label by its number."""
    told: Doc = copy.deepcopy(doc)
    for side in (told.get("baseline"), told.get("proposed")):
        if not isinstance(side, dict) or not isinstance(side.get("attempts"), list):
            continue
        rows = [a for a in side["attempts"] if isinstance(a, dict)]
        local = [isinstance(a.get("receipt"), dict) and not a.get("jobs") and a.get("scope") in ("handoff", None) for a in rows]
        if len({json.dumps(a, sort_keys=True, default=str) for a in side["attempts"]}) < 2 or len(rows) == 2 and sorted(local) == [False, True]:
            continue
        first: dict[tuple[Any, str], int] = {}
        for attempt in rows:
            attempt.setdefault("run_id", f"receipt-{attempt.get('receipt_id')}")
            attempt.setdefault("run_attempt", 1)
            for holder in (attempt, *(job for job in attempt.get("jobs") or () if isinstance(job, dict))):
                run = holder.get("run_id")
                if isinstance(run, str) and run.strip() and run != "unknown":
                    holder["run_id"] = int(run[4:]) if run[:4] == "run-" and run[4:].isdigit() else 10**6 + zlib.crc32(run.encode())
        for attempt in sorted(rows, key=lambda a: a["run_attempt"] if isinstance(a["run_attempt"], int) else 0):
            for job in (job for job in attempt.get("jobs") or () if isinstance(job, dict)):
                home = first.setdefault((str(attempt["run_id"]), str(job.get("id", object()))), attempt["run_attempt"])
                job.setdefault("run_id", attempt["run_id"])
                job.setdefault("run_attempt", home)
    return told


def report(name: str = "normal", change: Optional[Callable[[Doc], Any]] = None) -> Doc:
    """The report of a fully numbered history. The same one with any number left out must be refused."""
    bare = example(name, change)
    told = numbered(bare)
    if told != bare:
        refused = evaluate_economy(bare)
        if (refused["protection"], deltas(refused)) != ("insufficient_evidence", [None] * 4):
            raise AssertionError("an unnumbered history was compared")
    return evaluate_economy(told)


def put(path: str, value: Any) -> Callable[[Doc], None]:
    """Set the dotted ``path`` (integers index lists)."""
    def change(doc: Doc) -> None:
        *parents, leaf = [int(p) if p.isdigit() else p for p in path.split(".")]
        node: Any = doc
        for part in parents:
            node = node[part]
        node[leaf] = value
    return change


def both(*changes: Callable[[Doc], Any]) -> Callable[[Doc], None]:
    def change(doc: Doc) -> None:
        for one in changes:
            one(doc)
    return change


def suite(*cases: tuple[str, str]) -> str:
    tags = {"skipped": "<skipped/>", "failed": "<failure message='private words'/>", "passed": ""}
    return "<testsuite>" + "".join(f"<testcase classname='Suite' name='{n}'>{tags[o]}</testcase>"
                                   for n, o in cases) + "</testsuite>"


def codes(doc: Doc, side: Optional[str] = "proposed") -> set[str]:
    return {gap["code"] for gap in doc["gaps"] if gap["side"] == side}


def row(doc: Doc, name: str) -> Doc:
    return next(o for o in doc["obligations"] if o["id"] == name)


def metrics(doc: Doc, view: str) -> tuple[Any, ...]:
    return tuple(doc[view][m][k] for m in ("runner_ms", "elapsed_ms") for k in ("baseline", "proposed", "delta"))


def deltas(doc: Doc) -> list[Any]:
    return [doc[view][metric]["delta"] for view in ("recurring", "delivery") for metric in ("runner_ms", "elapsed_ms")]


PROPOSED_XML = "proposed.attempts.0.jobs.0.junit_xml"


class TestExamples(unittest.TestCase):
    def test_normal_shows_both_opposite_movements(self) -> None:
        found = report()
        self.assertEqual((found["schema_version"], found["report_only"], found["protection"], found["limits"]),
                         (1, True, "intact", []))
        for view in ("recurring", "delivery"):
            self.assertEqual(metrics(found, view), (10000, 12000, 2000, 9000, 6000, -3000))
            self.assertTrue(all(found[view][m]["valid"] and found[view][m]["reason"] is None for m in found[view]))
        self.assertEqual(found["gaps"], [])
        self.assertIn("+2000 ms", found["cause"])
        self.assertIn("-3000 ms", found["cause"])
        self.assertEqual([c["case"] for c in row(found, "unit-tests")["cases"]], ["Suite.A", "Suite.B"])
        self.assertEqual(row(found, "unit-tests")["evidence"]["proposed"],
                         {"status": "passed", "reason": None, "attempt": 1, "precision": "case", "rule": None})

    def test_skipped_with_the_same_case_count_earns_nothing(self) -> None:
        found = report("skipped")
        parser = REPORT_PARSER_REGISTRY.get("junit")
        counts = [parser.parse(DOCS[n]["proposed"]["attempts"][0]["jobs"][0]["junit_xml"].encode()).metrics["tests"]
                  for n in ("normal", "skipped")]
        self.assertEqual(counts, [2, 2])
        self.assertEqual(found["protection"], "insufficient_evidence")
        self.assertEqual([(c["case"], c["proposed"]) for c in row(found, "unit-tests")["cases"]],
                         [("Suite.A", "unknown"), ("Suite.B", "skipped")])
        self.assertEqual(deltas(found), [None] * 4)
        self.assertEqual(metrics(found, "delivery"), (10000, 10000, None, 9000, 6000, None))
        self.assertEqual(metrics(found, "recurring"), (10000, None, None, 9000, None, None))
        self.assertIn("No saving is claimed", found["cause"])
        self.assertIn("Suite.A, Suite.B", found["cause"])

    def test_retry_keeps_first_results_and_their_spend(self) -> None:
        found = report("retry")
        self.assertEqual(found["protection"], "intact")
        self.assertEqual(metrics(found, "recurring"), (10000, 12000, 2000, 9000, 6000, -3000))
        self.assertEqual(metrics(found, "delivery"), (10000, 15000, 5000, 9000, 9000, 0))
        rows = [a for a in found["attempts"] if a["side"] == "proposed"]
        self.assertEqual([(a["outcome"], a["runner_ms"], a["cancel_reason"], a["retry_delay_ms"]) for a in rows],
                         [("failed", 2000, None, None), ("cancelled", 1000, "superseded", 0), ("passed", 12000, None, 0)])
        self.assertEqual(found["history"][1], {
            "side": "proposed", "scope": "pr", "first_outcome": "failed", "final_outcome": "passed", "attempts": 3,
            "retries": 2, "failed": 1, "cancelled": 1})

    def test_command_only_claims_no_case_and_no_duration(self) -> None:
        found = report("command-only")
        self.assertEqual(found["protection"], "intact")
        self.assertEqual(row(found, "command:check")["evidence"]["proposed"]["precision"], "command")
        self.assertEqual((metrics(found, "recurring"), metrics(found, "delivery")), ((None,) * 6, (None,) * 6))
        self.assertIn("command_precision", codes(found))
        self.assertEqual(found["contributors"], [])

    def test_factonio_shows_owed_against_observed_at_each_scope(self) -> None:
        found = report("factonio")
        by_scope: dict[str, set[str]] = {}
        for ob in found["obligations"]:
            by_scope.setdefault(ob["scope"], set()).add(ob["proposed"])
        self.assertEqual(by_scope, {"handoff": {"passed"}, "pr": {"passed", "not_applicable"},
                                    "release": {"not_applicable"}})
        self.assertEqual({ob["baseline"] for ob in found["obligations"]}, {"unknown"})  # a push run is not PR evidence
        self.assertEqual(found["comparison"]["provenance"], "observed")
        self.assertEqual(deltas(found), [None] * 4)
        self.assertIsNone(found["recurring"]["runner_ms"]["proposed"])  # hook wall time measures no runner
        self.assertEqual(found["recurring"]["runner_ms"]["partial"]["proposed"], 3467000)
        bench = next(ob for ob in found["obligations"] if ob["job"] == "benchmarks")
        self.assertEqual(bench["evidence"]["proposed"]["rule"], "benchmarks-run-on-full-suite-dispatch-only")
        hook = next(j for a in found["attempts"] for j in a["jobs"] if j["job"] == "harness:tests-python")
        self.assertEqual(hook["execution_ms"], 16745)

    def test_replay_is_identical_and_input_order_and_copies_decide_nothing(self) -> None:
        rng = random.Random(7)

        def shuffle(value: Any) -> Any:
            if isinstance(value, dict):
                items = list(value.items())
                rng.shuffle(items)
                return {k: shuffle(v) for k, v in items}
            if isinstance(value, list):
                return rng.sample([shuffle(v) for v in value], len(value))
            return value

        for name in NAMES:
            first = json.dumps(report(name))
            self.assertEqual(json.dumps(report(name)), first)
            for _ in range(5):
                self.assertEqual(json.dumps(evaluate_economy(shuffle(example(name)))), first, name)
        for name in ("normal", "retry"):
            def repeat(doc: Doc) -> None:
                doc["proposed"]["attempts"] += copy.deepcopy(doc["proposed"]["attempts"])
            once, twice = report(name), report(name, repeat)
            for key in ("protection", "recurring", "delivery", "obligations", "contributors", "history"):
                self.assertEqual(twice[key], once[key], key)
            self.assertIn("repeated_reference", codes(twice))


class TestProtection(unittest.TestCase):
    def test_every_unproven_case_result_is_named_and_never_a_pass(self) -> None:
        for xml, status, code in (
            (suite(("A", "passed")), "unknown", "case_not_reported"),
            (suite(("A", "passed"), ("C", "passed")), "unknown", "case_not_reported"),
            (suite(("A", "passed"), ("B", "skipped")), "skipped", "case_skipped"),
            (suite(("A", "passed"), ("B", "passed"), ("B", "passed")), "unknown", "ambiguous_case"),
            ("<testsuite><testcase classname='S' name='uite.A'/><testcase classname='Suite.B'/></testsuite>",
             "unknown", "case_not_reported"),
            ("<!DOCTYPE x><testsuite/>", "unknown", "case_evidence_invalid"),
            (7, "unknown", "case_evidence_invalid"), ("\ud800", "unknown", "case_evidence_invalid"),
            (None, "unknown", "case_evidence_missing"),
        ):
            found = report(change=put(PROPOSED_XML, xml))
            self.assertEqual((found["protection"], row(found, "unit-tests")["proposed"]),
                             ("insufficient_evidence", status), xml)
            self.assertIn(code, codes(found))
            self.assertEqual(deltas(found), [None] * 4)

    def test_failures_stay_failed_whatever_else_is_green(self) -> None:
        red_case = put(PROPOSED_XML, suite(("A", "failed"), ("B", "passed")))
        red_job = put("proposed.attempts.0.jobs.0.outcome", "failure")
        for change in (red_case, red_job, both(red_case, put("proposed.attempts.0.jobs.1.outcome", None))):
            found = report(change=change)
            self.assertEqual((found["protection"], row(found, "unit-tests")["proposed"]), ("failed", "failed"))
            self.assertIn("failed: unit-tests", found["cause"])
            self.assertEqual(deltas(found), [None] * 4)
        self.assertNotIn("private words", json.dumps(report(change=red_case)))

    def test_quarantined_case_is_not_a_pass(self) -> None:
        found = report(change=put("proposed.attempts.0.jobs.0.quarantined_cases", [{"classname": "Suite", "name": "B"}, 3]))
        self.assertEqual((found["protection"], row(found, "unit-tests")["proposed"]),
                         ("insufficient_evidence", "quarantined"))

    def test_job_statuses_map_to_the_public_vocabulary(self) -> None:
        for fields, status in (
            ({"outcome": "success"}, "passed"), ({"outcome": None, "conclusion": "timed_out"}, "failed"),
            ({"outcome": None, "ok": True}, "passed"), ({"outcome": None, "ok": False}, "failed"),
            ({"outcome": None, "ok": 1}, "unknown"), ({"outcome": None, "exit_code": 0}, "passed"),
            ({"outcome": None, "exit_code": 2}, "failed"), ({"outcome": None, "exit_code": False}, "unknown"),
            ({"outcome": "passed", "exit_code": 1}, "unknown"), ({"outcome": "neutral"}, "unknown"),
            ({"outcome": ["passed"]}, "unknown"), ({"outcome": "cancelled"}, "unknown"),
            ({"outcome": "skipped"}, "skipped"), ({"outcome": "not_run", "start_ms": None, "end_ms": None}, "not_run"),
            ({"outcome": "not_run"}, "unknown"),
            ({"outcome": "quarantined"}, "quarantined"), ({"outcome": "not_applicable"}, "unknown"),
        ):
            def change(doc: Doc, fields: Doc = fields) -> None:
                doc["proposed"]["attempts"][0]["jobs"][1].update(fields)
            found = report(change=change)
            self.assertEqual(row(found, "static-checks")["proposed"], status, fields)
            self.assertEqual(found["protection"] == "intact", status == "passed", fields)

    def test_the_governing_result_is_the_latest_completed_one_not_the_best(self) -> None:
        def reorder(first: str, last: str) -> str:
            def change(doc: Doc) -> None:
                old = doc["proposed"]["attempts"][0]
                new = copy.deepcopy(old)
                new.update(attempt=2, run_attempt=2, receipt_id="second")
                for attempt, outcome, uid, start in ((old, first, "x", 0), (new, last, "y", 6000)):
                    attempt.update(outcome=None, triggered_ms=start)
                    for job in attempt["jobs"]:
                        job.update(id=f"{uid}-{job['name']}", start_ms=start, end_ms=start + 6000)
                    attempt["jobs"][1].update(outcome=outcome, id=uid, **({"start_ms": None, "end_ms": None} if outcome == "not_run" else {}))
                doc["proposed"]["attempts"] = [new, old]
            return row(report(change=change), "static-checks")["proposed"]

        self.assertEqual(reorder("passed", "failed"), "failed")
        self.assertEqual(reorder("failed", "passed"), "passed")
        self.assertEqual(reorder("passed", "skipped"), "skipped")
        self.assertEqual(reorder("passed", "cancelled"), "passed")
        self.assertEqual(reorder("failed", "cancelled"), "failed")
        self.assertEqual(reorder("passed", "not_run"), "passed")
        self.assertEqual(reorder("cancelled", "not_run"), "not_run")

    def test_distinct_runs_of_one_attempt_number_must_agree(self) -> None:
        def change(doc: Doc) -> None:
            other = copy.deepcopy(doc["proposed"]["attempts"][0])
            other.update(run_id="run-999", receipt_id="other", outcome=None)
            other["jobs"] = [{"id": "z", "name": "lint", "outcome": "failed", "start_ms": 0, "end_ms": 1}]
            doc["proposed"]["attempts"].append(other)
        found = report(change=change)
        self.assertEqual(row(found, "static-checks")["evidence"]["proposed"]["reason"], "conflicting_evidence")
        self.assertEqual(found["protection"], "insufficient_evidence")

    def test_a_part_never_proves_the_whole_and_one_job_answers_once(self) -> None:
        for field in ("shard", "target"):
            for path in (f"proposed.attempts.0.jobs.1.{field}", f"policy.obligations.1.{field}"):
                found = report(change=put(path, "1/2"))
                self.assertEqual(row(found, "static-checks")["evidence"]["proposed"]["reason"], "no_evidence", path)
        found = report(change=both(put("proposed.attempts.0.jobs.1.shard", "1/2"),
                                   put("policy.obligations.1.shard", "1/2")))
        self.assertEqual((row(found, "static-checks")["proposed"], row(found, "static-checks")["shard"]), ("passed", "1/2"))
        found = report(change=put("policy.obligations.1.workflow", "ci.yml"))
        self.assertEqual(row(found, "static-checks")["proposed"], "unknown")
        found = report(change=both(put("policy.obligations.1.workflow", "ci.yml"),
                                   put("proposed.attempts.0.workflow", "ci.yml")))
        self.assertEqual(row(found, "static-checks")["proposed"], "passed")
        found = report(change=lambda d: d["proposed"]["attempts"][0]["jobs"].append(
            {"id": "twin", "name": "lint", "outcome": "passed", "start_ms": 0, "end_ms": 1}))
        self.assertEqual(row(found, "static-checks")["evidence"]["proposed"]["reason"], "ambiguous_evidence")
        found = report(change=lambda d: d["policy"]["obligations"].append({**d["policy"]["obligations"][1], "id": "copy"}))
        self.assertEqual({row(found, n)["proposed"] for n in ("copy", "static-checks")}, {"unknown"})

    def test_a_run_for_another_trigger_is_not_evidence(self) -> None:
        found = report(change=put("proposed.attempts.0.trigger", "push"))
        self.assertEqual(found["protection"], "insufficient_evidence")

    def test_one_local_pass_linked_twice_never_becomes_pr_evidence(self) -> None:
        def linked(scope: str) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                handoff = {**doc["policy"]["obligations"][1], "id": "local-checks", "scope": "local", "trigger": "manual"}
                doc["policy"]["obligations"].append(handoff)
                local = {"attempt": 1, "scope": "local", "trigger": "manual", "receipt_id": "r-1", "context": "side", "triggered_ms": 0,
                         "jobs": [{"name": "lint", "ok": True, "start_ms": 0, "end_ms": 700}]}
                doc["proposed"]["attempts"] = [local, {**copy.deepcopy(local), "scope": scope}]
                doc["proposed"]["coverage"] = {"local": "complete", "ci": "none"}
            return change
        found = report(change=linked("local"))
        attempts = [a for a in found["attempts"] if a["side"] == "proposed"]
        self.assertEqual([(a["scope"], a["references"], a["runner_ms"]) for a in attempts], [("handoff", 2, 700)])
        self.assertEqual((row(found, "local-checks")["proposed"], row(found, "static-checks")["proposed"]), ("passed", "unknown"))
        self.assertEqual(found["delivery"]["runner_ms"]["proposed"], 700)
        self.assertIn("no_evidence", codes(found))
        renamed = report(change=linked("pr"))  # the same execution under a second scope is evidence for neither
        self.assertEqual({row(renamed, name)["proposed"] for name in ("local-checks", "static-checks")}, {"unknown"})
        self.assertIn("conflicting_records", codes(renamed))
        for told in (found, renamed):
            self.assertEqual((told["protection"], deltas(told)), ("insufficient_evidence", [None] * 4))

    def test_optional_work_is_shown_but_does_not_decide(self) -> None:
        def change(required: Any) -> Callable[[Doc], None]:
            return both(put("policy.obligations.1.required", required), put("proposed.attempts.0.jobs.1.outcome", "failed"),
                        put("proposed.attempts.0.outcome", "passed"))
        optional = report(change=change(False))
        self.assertEqual((optional["protection"], row(optional, "static-checks")["proposed"]), ("intact", "failed"))
        for unknown in (None, "false", 0):
            found = report(change=change(unknown))
            self.assertEqual(found["protection"], "failed")
            self.assertIn("required_unknown", codes(found, None))

    def test_an_empty_or_incomplete_or_unusable_inventory_is_never_all_clear(self) -> None:
        for change in (put("policy.obligations", []), put("policy.complete", False),
                       lambda d: d["policy"]["obligations"].append("x"), lambda d: d["policy"]["obligations"].append({}),
                       put("policy.version", None), put("policy.obligations.1.scope", "nightly"),
                       put("policy.obligations.1.job", " "), put("policy.obligations.1.level", "case"),
                       put("policy.obligations.0.level", "job"), put("policy.obligations.0.cases", []),
                       put("policy.obligations.0.cases", [{"name": "A"}, 1]),
                       put("policy.obligations.0.cases", [{"classname": "Suite", "name": "A"}] * 2),
                       lambda d: [ob.update(required=False) for ob in d["policy"]["obligations"]]):
            found = report(change=change)
            self.assertEqual(found["protection"], "insufficient_evidence")
            self.assertEqual(deltas(found), [None] * 4)

    def test_an_unexplained_attempt_failure_leaves_protection_open(self) -> None:
        found = report(change=put("proposed.attempts.0.outcome", "failed"))
        self.assertEqual(found["protection"], "insufficient_evidence")
        self.assertIn("unattributed_failure", codes(found))
        self.assertIn("no listed job", found["cause"])

    def test_removed_or_weakened_head_inventory_stays_owed(self) -> None:
        def head(change: Callable[[list[Doc]], Any]) -> Callable[[Doc], None]:
            def apply(doc: Doc) -> None:
                doc["proposed"]["inventory"] = copy.deepcopy(doc["policy"]["obligations"])
                change(doc["proposed"]["inventory"])
            return apply
        weaker = {"level": "job", "cases": None}
        for change, expected in (
            (lambda rows: rows.pop(1), [{"obligation": "static-checks", "change": "removed"}]),
            (lambda rows: rows[0].update(weaker), [{"obligation": "unit-tests", "change": "precision_reduced"}]),
            (lambda rows: rows[0]["cases"].pop(), [{"obligation": "unit-tests", "change": "precision_reduced"}]),
            (lambda rows: rows[1].update(level="command"), [{"obligation": "static-checks", "change": "precision_reduced"}]),
            (lambda rows: rows[1].update(required=False), [{"obligation": "static-checks", "change": "requirement_reduced"}]),
            (lambda rows: rows[1].update(stage="push"), [{"obligation": "static-checks", "change": "changed"},
                                                         {"obligation": "static-checks:added", "change": "added"}]),
        ):
            found = report(change=head(change))
            self.assertEqual(found["inventory_changes"], expected)
            moved = len(expected) > 1  # no run is known to be the one of the new stage
            self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence" if moved else "intact", [None] * 4))
            self.assertIn("inventory_changed", codes(found, None))
        added = report(change=head(lambda rows: rows.append({**rows[1], "id": "new", "job": "new"})))
        self.assertEqual(added["inventory_changes"], [{"obligation": "new", "change": "added"}])
        self.assertEqual((row(added, "new")["change"], added["protection"]), ("added", "insufficient_evidence"))
        self.assertNotIn("baseline_protection_insufficient_evidence", added["delivery"]["runner_ms"]["reason_codes"])
        self.assertEqual(report(change=head(lambda rows: rows.reverse()))["inventory_changes"], [])


class TestExclusions(unittest.TestCase):
    RULE = {"id": "docs-only", "version": "v1", "obligation": "static-checks", "base_sha": "b" * 40,
            "when": {"trigger": "pull_request"}}

    def excluded(self, outcome: Any = "skipped", facts: Any = None, **rule: Any) -> Doc:
        def change(doc: Doc) -> None:
            doc["policy"]["rules"] = [{**self.RULE, **rule}, "junk", {"obligation": 4}]
            doc["proposed"]["facts"] = {"trigger": "pull_request"} if facts is None else facts
            doc["proposed"]["attempts"][0]["jobs"][1].update(outcome=outcome, **({"start_ms": None, "end_ms": None} if outcome == "not_run" else {}))
        return report(change=change)

    def test_a_verified_prior_rule_excludes_without_counting_as_a_pass(self) -> None:
        for outcome in ("skipped", "not_run", "not_applicable"):
            found = self.excluded(outcome)
            self.assertEqual((row(found, "static-checks")["proposed"], found["protection"]), ("not_applicable", "intact"))
            self.assertEqual(row(found, "static-checks")["evidence"]["proposed"]["rule"], "docs-only")

    def test_an_unverifiable_rule_excludes_nothing(self) -> None:
        for rule in ({"version": "v2"}, {"base_sha": "c" * 40}, {"base_sha": None}, {"when": {}}, {"when": None},
                     {"when": {"trigger": "push"}}, {"when": {"other": 1}}, {"id": None}, {"obligation": "unit-tests"}):
            self.assertEqual(self.excluded(**rule)["protection"], "insufficient_evidence", rule)
        self.assertEqual(self.excluded(facts={})["protection"], "insufficient_evidence")
        self.assertEqual(self.excluded(facts=[1])["protection"], "insufficient_evidence")

    def test_a_missing_result_names_the_unverified_rule(self) -> None:
        def change(doc: Doc) -> None:
            doc["policy"]["rules"] = [{**self.RULE, "version": "v0"}]
            doc["proposed"]["attempts"][0]["jobs"].pop()
        self.assertIn("exclusion_unverified", codes(report(change=change)))

    def test_a_completed_result_outranks_a_rule(self) -> None:
        self.assertEqual(self.excluded("failed")["protection"], "failed")
        self.assertEqual(row(self.excluded("passed"), "static-checks")["proposed"], "passed")
        self.assertEqual(row(self.excluded("cancelled"), "static-checks")["proposed"], "unknown")

    def test_only_exclusions_prove_nothing(self) -> None:
        def change(doc: Doc) -> None:
            doc["policy"]["obligations"].pop(0)
            doc["policy"]["rules"] = [self.RULE]
            doc["proposed"].update(facts={"trigger": "pull_request"}, attempts=[])
        found = report(change=change)
        self.assertEqual((row(found, "static-checks")["proposed"], found["protection"]),
                         ("not_applicable", "insufficient_evidence"))

    def test_an_excluded_case_roster_is_marked_case_by_case(self) -> None:
        def change(doc: Doc) -> None:
            doc["policy"]["rules"] = [{**self.RULE, "obligation": "unit-tests"}]
            doc["proposed"]["facts"] = {"trigger": "pull_request"}
            doc["proposed"]["attempts"][0]["jobs"].pop(0)
        found = report(change=change)
        self.assertEqual([c["proposed"] for c in row(found, "unit-tests")["cases"]], ["not_applicable"] * 2)


class TestBinding(unittest.TestCase):
    def test_every_unproven_binding_removes_credit(self) -> None:
        inputs = DOCS["normal"]["proposed"]["inputs"]
        for fields, code in (
            ({"head_sha": "d" * 40}, "earlier_head"), ({"base_sha": "d" * 40}, "base_sha_mismatch"),
            ({"policy_version": "v0"}, "policy_version_mismatch"), ({"runner_profile": "mac"}, "runner_profile_mismatch"),
            *(({"inputs": {**inputs, key: "f0"}}, f"{key}_mismatch") for key in inputs),
            ({"inputs": {}}, "plan_unverified"), ({"runner_profile": "Unknown"}, "runner_profile_unverified"),
            ({"context": None}, "head_sha_unverified"), ({"context": "SIDE"}, "base_sha_unverified"),
            ({"attempt": 0}, "attempt_unresolved"), ({"attempt": True}, "attempt_unresolved"),
            ({"attempt": "1"}, "attempt_unresolved"), ({"scope": "nightly"}, "unresolved_scope"),
            ({"scope": None}, "unresolved_scope"), ({"run_id": None}, "execution_invalid"),
            ({"change": 43}, "other_change"), ({"repository": "example/other"}, "other_change"),
        ):
            def change(doc: Doc, fields: Doc = fields) -> None:
                doc["proposed"]["attempts"][0].update(fields)
            found = report(change=change)
            self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), fields)
            self.assertIn(code, codes(found), fields)
        unnamed = report(change=lambda d: [d["proposed"]["attempts"][0].pop(key) for key in ("run_id", "receipt_id")])
        self.assertIn("execution_unidentified", codes(unnamed))

    def test_an_own_context_binds_without_the_side(self) -> None:
        def change(doc: Doc) -> None:
            attempt, side = doc["proposed"]["attempts"][0], doc["proposed"]
            del attempt["context"]
            attempt.update({k: side[k] for k in ("base_sha", "inputs", "runner_profile", "policy_version")},
                           head_sha=side["head_sha"].upper(), change="42", repository="example/project")
        self.assertEqual(report(change=change)["protection"], "intact")

    def test_forge_jobs_carry_their_own_head_and_run(self) -> None:
        def change(head: str) -> Callable[[Doc], None]:
            def apply(doc: Doc) -> None:
                attempt = doc["proposed"]["attempts"][0]
                del attempt["run_id"], attempt["run_attempt"]
                for job in attempt["jobs"]:
                    job.update(run_id=77, run_attempt=1, head_sha=doc["proposed"]["head_sha"])
                attempt["jobs"][1]["head_sha"] = head
            return apply
        self.assertEqual(report(change=change("c" * 40))["protection"], "intact")
        found = report(change=change("d" * 40))
        self.assertIn("mixed_executions", codes(found))
        self.assertEqual(found["protection"], "insufficient_evidence")

    def test_each_side_must_share_everything_but_its_head(self) -> None:
        for path, code in ((f"proposed.{k}", f"{k.split('.')[-1]}_changed") for k in (
                "inputs.workload", "inputs.fixtures", "inputs.dependencies", "inputs.plan", "runner_profile")):
            found = report(change=put(path, "0ther"))
            self.assertEqual((found["protection"], deltas(found)), ("intact", [None] * 4), path)
            self.assertEqual(found["recurring"]["runner_ms"]["reason_codes"], [code])
            self.assertEqual((found["recurring"]["runner_ms"]["baseline"], found["recurring"]["runner_ms"]["proposed"]),
                             (10000, 12000))
            self.assertIn("not comparable", found["cause"])
        found = report(change=put("baseline.head_sha", "d" * 40))
        self.assertEqual(found["recurring"]["runner_ms"]["reason_codes"], ["baseline_not_base"])
        for path in ("baseline.head_sha", "proposed.base_sha"):
            self.assertIn("base_sha_unverified", report(change=put(path, None))["delivery"]["runner_ms"]["reason_codes"])
        found = report(change=put("baseline.policy_version", "v0"))
        self.assertIn("policy_version_changed", found["recurring"]["runner_ms"]["reason_codes"])
        self.assertEqual(row(found, "unit-tests")["evidence"]["baseline"]["reason"], "policy_version_mismatch")
        self.assertIn("baseline_missing", report(change=put("baseline", None))["recurring"]["runner_ms"]["reason_codes"])

    def test_a_runner_profile_is_compared_per_owed_scope(self) -> None:
        def change(doc: Doc) -> None:
            doc["baseline"]["runner_profile"] = {"pr": "linux-4cpu", "release": "a"}
            doc["proposed"]["runner_profile"] = {"pr": "linux-4cpu", "release": "b"}
        found = report(change=change)
        self.assertEqual(deltas(found), [2000, -3000, 2000, -3000])
        self.assertEqual(found["comparison"]["runner_profiles"], {"pr": "linux-4cpu"})

    def test_a_recorded_policy_fingerprint_must_match_and_ignores_limits(self) -> None:
        mark = report()["comparison"]["policy_fingerprint"]
        limit = put("policy.limits", [{"view": "delivery", "metric": "runner_ms", "ceiling_ms": 1}])
        self.assertEqual(report(change=limit)["comparison"]["policy_fingerprint"], mark)
        self.assertEqual(report(change=put("policy.fingerprint", mark))["protection"], "intact")
        self.assertEqual(report(change=put("policy.fingerprint", "0" * 64))["protection"], "insufficient_evidence")

    def test_an_unbound_failure_raises_a_doubt_but_an_unbound_pass_does_not(self) -> None:
        def extra(outcome: str, **fields: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                other = copy.deepcopy(doc["proposed"]["attempts"][0])
                other.update({"attempt": 2, "run_attempt": 2, "receipt_id": "o", "runner_profile": "mac", "outcome": None,
                              **fields})
                other["triggered_ms"] = 6000
                for job in other["jobs"]:
                    job.update(id="rerun-" + job["name"], start_ms=6000, end_ms=7000)
                other["jobs"][1]["outcome"] = outcome
                doc["proposed"]["attempts"].append(other)
            return change
        self.assertIn("unbound_failure", codes(report(change=extra("failed"))))
        self.assertEqual(report(change=extra("passed"))["protection"], "intact")
        self.assertEqual(report(change=extra("failed", head_sha="d" * 40))["protection"], "intact")
        self.assertEqual(report(change=extra("failed", change=7, run_id="other"))["protection"], "intact")
        self.assertIn("conflicting_records", codes(report(change=extra("failed", change=7))))  # one run is no work of two Changes

    def test_one_execution_cannot_serve_both_sides(self) -> None:
        def change(doc: Doc) -> None:
            doc["proposed"]["attempts"] = copy.deepcopy(doc["baseline"]["attempts"])
        found = report(change=change)
        self.assertIn("shared_execution", codes(found) & codes(found, "baseline"))
        self.assertEqual({o[s] for o in found["obligations"] for s in ("baseline", "proposed")}, {"unknown"})


class TestCoalescing(unittest.TestCase):
    def wrapped(self, **fields: Any) -> Doc:
        def change(doc: Doc) -> None:
            again = copy.deepcopy(doc["proposed"]["attempts"][0])
            for key, value in fields.items():
                again["jobs"][1].update(value) if key == "job" else again.update({key: value})
            doc["proposed"]["attempts"].append(again)
        return report(change=change)

    def test_a_new_wrapper_id_is_the_same_execution(self) -> None:
        for fields in ({"receipt_id": "other"}, {"cancel_reason": "owner"}):
            found = self.wrapped(**fields)
            self.assertEqual(metrics(found, "delivery"), (10000, 12000, 2000, 9000, 6000, -3000), fields)
            self.assertEqual([a["references"] for a in found["attempts"]], [1, 2])
        for fields, code in (({"attempt": 5}, "conflicting_records"), ({"run_id": None}, "run_unnumbered"), ({"run_attempt": None}, "run_unnumbered")):
            found = self.wrapped(**fields)
            self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4))
            self.assertIn(code, codes(found))

    def test_contradicting_records_prove_nothing_and_never_win_by_order(self) -> None:
        found = self.wrapped(job={"outcome": "failed"})
        self.assertEqual(row(found, "static-checks")["evidence"]["proposed"]["reason"], "conflicting_evidence")
        found = self.wrapped(job={"end_ms": 1})
        self.assertIsNone(found["delivery"]["runner_ms"]["proposed"])
        self.assertIn("invalid_measurement", codes(found))
        found = self.wrapped(job={"name": "tests"})
        self.assertNotEqual(row(found, "static-checks")["proposed"], "passed")
        found = self.wrapped(outcome="failed")
        self.assertEqual(next(a for a in found["attempts"] if a["references"] == 2)["outcome"], "unknown")
        self.assertIsNone(self.wrapped(triggered_ms=1)["delivery"]["elapsed_ms"]["proposed"])

    def test_a_blank_is_filled_from_another_record(self) -> None:
        found = self.wrapped(job={"outcome": None, "start_ms": None, "end_ms": None}, outcome=None, triggered_ms=None,
                             context=None)
        self.assertEqual((found["protection"], deltas(found)), ("intact", [2000, -3000, 2000, -3000]))

    def test_distinct_reruns_are_not_collapsed_but_carried_over_jobs_are(self) -> None:
        def change(doc: Doc) -> None:
            first = doc["proposed"]["attempts"][0]
            first["outcome"] = None
            first["jobs"][1]["outcome"] = "failed"
            second = copy.deepcopy(first)
            second.update(attempt=2, run_attempt=2, receipt_id="rerun", triggered_ms=7000)
            second["jobs"][1].update(id="rerun-lint", outcome="passed", start_ms=7000, end_ms=8000)
            doc["proposed"]["attempts"].append(second)
        found = report(change=change)
        self.assertEqual(found["protection"], "intact")
        self.assertEqual(found["delivery"]["runner_ms"]["proposed"], 13000)
        self.assertEqual(found["delivery"]["elapsed_ms"]["proposed"], 8000)
        self.assertEqual(found["recurring"]["runner_ms"]["proposed"], 7000)
        self.assertIsNone(found["recurring"]["elapsed_ms"]["proposed"])  # 1000 ms was the lint rerun, not the plan
        self.assertEqual(found["recurring"]["elapsed_ms"]["reason_codes"], ["proposed_partial_rerun"])


class TestAccounting(unittest.TestCase):
    def costs(self, change: Callable[[Doc], Any], view: str = "delivery") -> tuple[Any, Any]:
        found = report(change=change)[view]
        return found["runner_ms"]["proposed"], found["elapsed_ms"]["proposed"]

    def test_unknown_or_invalid_time_is_never_zero(self) -> None:
        job = "proposed.attempts.0.jobs.1."
        for value in (None, -1, True, "6000", float("nan"), float("inf"), 10**400, 10**16):
            found = report(change=put(job + "end_ms", value))
            self.assertEqual(metrics(found, "delivery"), (10000, None, None, 9000, None, None), value)
            self.assertEqual(found["delivery"]["runner_ms"]["partial"], {"baseline": None, "proposed": 6000})
            self.assertEqual("invalid_measurement" in codes(found), value is not None)
        self.assertEqual(self.costs(both(put(job + "start_ms", 7), put(job + "end_ms", 6))), (None, None))
        self.assertEqual(self.costs(put(job + "end_ms", 0)), (6000, 6000))  # a measured zero is a value
        self.assertEqual(self.costs(put(job + "started_at", "2026-01-01T00:00:00Z")), (None, 6000))

    def test_one_unknown_boundary_invalidates_only_feedback(self) -> None:
        for value in (None, "x", 6001):
            self.assertEqual(self.costs(put("proposed.attempts.0.triggered_ms", value)), (12000, None))
        self.assertEqual(self.costs(put("proposed.attempts.0.triggered_ms", 5)), (12000, None))
        self.assertEqual(self.costs(put("proposed.attempts.0.completed_ms", 6500)), (12000, 6500))
        self.assertEqual(self.costs(put("proposed.attempts.0.completed_ms", 5999)), (12000, None))
        self.assertEqual(self.costs(put("proposed.attempts.0.completed_ms", "x")), (12000, None))

    def test_child_spans_waits_and_shared_runners_never_inflate(self) -> None:
        def add(**fields: Any) -> Callable[[Doc], None]:
            return lambda d: d["proposed"]["attempts"][0]["jobs"].append(
                {"id": "extra", "name": "extra", "outcome": "passed", "start_ms": 1000, "end_ms": 3000, **fields})
        self.assertEqual(self.costs(add()), (14000, 6000))
        self.assertEqual(self.costs(add(parent="200-tests")), (12000, 6000))
        self.assertEqual(self.costs(add(parent="nobody")), (None, 6000))
        self.assertEqual(self.costs(add(parent="extra")), (None, 6000))
        self.assertEqual(self.costs(add(outcome="skipped", start_ms=None, end_ms=None)), (12000, 6000))
        shared = both(add(runner_id="r1"), put("proposed.attempts.0.jobs.1.runner_id", "r1"))
        self.assertEqual(self.costs(shared), (12000, 6000))
        apart = both(add(runner_id="r1", start_ms=6000, end_ms=8000), put("proposed.attempts.0.jobs.1.runner_id", "r1"))
        self.assertEqual(self.costs(apart), (14000, 8000))

        def waits(doc: Doc) -> None:
            doc["proposed"]["attempts"][0]["jobs"][1].update(queue_ms=50, setup_ms=100, lock_wait_ms=-1, batch=2)
        found = report(change=waits)
        self.assertEqual(found["delivery"]["runner_ms"]["proposed"], 12000)
        shown = found["attempts"][1]["jobs"][0]
        self.assertEqual({k: shown[k] for k in ("job", "queue_ms", "setup_ms", "batch", "span_ms")},
                         {"job": "static-checks", "queue_ms": 50, "setup_ms": 100, "batch": 2, "span_ms": 6000})
        self.assertNotIn("lock_wait_ms", shown)

    def test_a_session_runner_is_charged_once_for_its_hooks(self) -> None:
        def change(doc: Doc) -> None:
            doc["policy"]["obligations"] = [{"id": "hook", "scope": "handoff", "required": True, "level": "command",
                                             "job": "mypy"}, {"id": "late", "scope": "handoff", "job": "late", "required": True},
                                            {"id": "lost", "scope": "handoff", "job": "lost", "required": False}]
            doc["proposed"]["attempts"] = [{
                "attempt": 1, "scope": "handoff", "receipt_id": "mv", "context": "side", "triggered_ms": 0, "start_ms": 100,
                "end_ms": 4100, "runner_id": "host", "receipt": {
                    "head_sha": doc["proposed"]["head_sha"], "required_hooks": [{"name": "mypy"}, {"name": "lost"}],
                    "hook_results": [{"name": "mypy", "ok": True, "duration_s": 2.5, "batch": 1, "resource_wait_s": 0.25,
                                      "host": {"lock_wait_s": 1}}],
                    "optional_hook_results": [{"name": "extra", "ok": False, "duration_s": 9}],
                    "not_run_hooks": ["late"]}}]
            doc["proposed"]["coverage"] = {"local": "complete", "ci": "none"}
        found = report(change=change)
        self.assertEqual((found["delivery"]["runner_ms"]["proposed"], found["delivery"]["elapsed_ms"]["proposed"]),
                         (4000, 4100))
        self.assertEqual([row(found, n)["proposed"] for n in ("hook", "late", "lost")], ["passed", "not_run", "unknown"])
        self.assertEqual(row(found, "lost")["evidence"]["proposed"]["reason"], "result_not_reported")
        pr = report(change=both(change, put(ATTEMPT + "scope", "pr")))  # a receipt is local, whatever its attempt says
        self.assertEqual((pr["protection"], pr["attempts"][-1]["scope"], pr["attempts"][-1]["jobs"]), ("insufficient_evidence", "handoff", []))
        self.assertIn("mixed_executions", codes(pr))
        attempt = found["attempts"][-1]
        self.assertEqual(attempt["scope"], "handoff")
        hook = next(j for j in attempt["jobs"] if j["job"] == "hook")
        self.assertEqual({k: hook[k] for k in ("execution_ms", "slot_wait_ms", "lock_wait_ms", "batch")},
                         {"execution_ms": 2500, "slot_wait_ms": 250, "lock_wait_ms": 1000, "batch": 1})

    def test_a_receipt_of_another_head_is_not_restamped(self) -> None:
        def change(doc: Doc) -> None:
            doc["proposed"]["attempts"][0]["receipt"] = {"head_sha": "d" * 40}
            doc["proposed"]["attempts"][0]["head_sha"] = doc["proposed"]["head_sha"]
        for told in (change, put("proposed.attempts.0.receipt", {"head_sha": "d" * 40})):  # its own head, or the side's by "context"
            self.assertIn("mixed_executions", codes(report("command-only", told)))
        past = both(put("proposed.attempts.0.receipt", {"head_sha": "d" * 40}), put("proposed.attempts.0.head_sha", "d" * 40))
        self.assertEqual(codes(report("command-only", past)) - {"no_evidence"}, {"earlier_head"})

    def test_forge_timestamps_share_one_utc_timeline(self) -> None:
        def change(doc: Doc) -> None:
            attempt = doc["proposed"]["attempts"][0]
            del attempt["triggered_ms"]
            attempt["created_at"] = "2026-01-01T00:00:00Z"
            for job in attempt["jobs"]:
                del job["start_ms"], job["end_ms"]
                job.update(created_at="2026-01-01T00:00:01Z", started_at="2026-01-01T01:00:03+01:00",
                           completed_at="2026-01-01T00:00:06.500Z")
        self.assertEqual(self.costs(change), (7000, 6500))
        self.assertEqual(report(change=change)["attempts"][1]["jobs"][0]["queue_ms"], 2000)
        mixed = both(change, put("proposed.attempts.0.created_at", None), put("proposed.attempts.0.triggered_ms", 0))
        self.assertEqual(self.costs(mixed), (7000, None))
        self.assertEqual(self.costs(both(change, put("proposed.attempts.0.jobs.0.started_at", "soon"))), (None, 6500))

    def test_earlier_heads_are_spend_and_history_but_never_credit(self) -> None:
        def change(**fields: Any) -> Callable[[Doc], None]:
            def apply(doc: Doc) -> None:
                old = copy.deepcopy(doc["proposed"]["attempts"][0])
                old.update({"run_id": "run-1", "receipt_id": "old", "head_sha": "e" * 40, "base_sha": "f" * 40, **fields})
                for job in old["jobs"]:
                    job["id"] += "-old"
                for time in ("start_ms", "end_ms"):
                    for job in doc["proposed"]["attempts"][0]["jobs"]:
                        job[time] += 10000
                doc["proposed"]["attempts"][0].update(attempt=2, triggered_ms=10000)
                doc["proposed"]["attempts"].insert(0, old)
            return apply
        found = report(change=change())
        self.assertEqual(metrics(found, "delivery"), (10000, 24000, 14000, 9000, 16000, 7000))
        self.assertEqual(metrics(found, "recurring"), (10000, 12000, 2000, 9000, 6000, -3000))
        old = found["attempts"][1]
        self.assertEqual((old["history_only"], old["credited"], old["reasons"]), (True, False, ["earlier_head"]))
        moved = report(change=change(runner_profile="mac"))["delivery"]["runner_ms"]
        self.assertEqual((moved["proposed"], moved["delta"], moved["reason_codes"]), (24000, None, ["delivery_context_mixed"]))
        foreign = report(change=change(change=7))  # its attempt 1 is another Change's, so this one's is missing
        self.assertEqual(foreign["delivery"]["runner_ms"]["partial"]["proposed"], 12000)
        self.assertIn("attempts_missing", codes(foreign))
        unknown = report(change=change(context=None, head_sha=None))["delivery"]["runner_ms"]
        self.assertEqual((unknown["proposed"], unknown["partial"]["proposed"]), (None, 12000))

    def test_known_missing_work_makes_delivery_partial(self) -> None:
        for value in ("partial", "unknown", None):
            found = report(change=put("proposed.coverage.local", value))
            self.assertEqual(metrics(found, "delivery"), (10000, None, None, 9000, None, None))
            self.assertEqual(found["delivery"]["runner_ms"]["partial"]["proposed"], 12000)
            self.assertEqual(found["recurring"]["runner_ms"]["delta"], 2000)
        self.assertIn("coverage_unstated", codes(report(change=lambda d: d["proposed"].pop("coverage"))))
        found = report(change=lambda d: d["proposed"]["attempts"].append("?"))
        self.assertIsNone(found["delivery"]["runner_ms"]["proposed"])
        self.assertIn("attempt_unreadable", codes(found))

    def test_leaving_out_an_attempt_never_earns_a_saving(self) -> None:
        for gone in (0, 1):
            found = report("retry", lambda d, gone=gone: d["proposed"]["attempts"].pop(gone))
            self.assertIn("attempts_missing", codes(found))
            self.assertEqual(metrics(found, "delivery"), (10000, None, None, 9000, None, None))
            self.assertEqual(found["recurring"]["runner_ms"]["delta"], 2000)

        def renumber(doc: Doc) -> None:
            doc["proposed"]["attempts"].pop(0)
            for number, attempt in enumerate(doc["proposed"]["attempts"], 1):
                attempt["attempt"] = number
        self.assertIsNone(report("retry", renumber)["delivery"]["runner_ms"]["delta"])
        self.assertNotIn("attempts_missing", codes(report("retry")))

    def test_the_recurring_run_is_whole_clean_and_latest_not_the_cheapest(self) -> None:
        def rerun(scale: int, **fields: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                again = copy.deepcopy(doc["proposed"]["attempts"][0])
                again.update(attempt=2, run_attempt=2, receipt_id="again", triggered_ms=6000, **fields)
                for index, job in enumerate(again["jobs"]):
                    job.update(id=f"again-{index}", start_ms=6000, end_ms=6000 + scale)
                doc["proposed"]["attempts"].append(again)
            return change
        self.assertEqual(self.costs(rerun(9000), "recurring"), (18000, 9000))
        # Protection rests on jobs of a run that was cancelled: no older run is measured in their place.
        self.assertEqual(self.costs(rerun(1, outcome="cancelled"), "recurring"), (None, None))
        stopped = both(rerun(1, outcome="cancelled"), lambda d: [job.update(outcome="cancelled", junit_xml=None)
                                                                 for job in d["proposed"]["attempts"][1]["jobs"]])
        self.assertEqual(self.costs(stopped, "recurring"), (12000, 6000))

        def split(doc: Doc) -> None:
            rerun(10)(doc)
            doc["proposed"]["attempts"][0]["jobs"].pop(0)
            doc["proposed"]["attempts"][1]["jobs"].pop(1)
        found = report(change=split)
        self.assertEqual(found["protection"], "intact")
        self.assertEqual(found["recurring"]["runner_ms"]["reason_codes"], ["proposed_no_complete_run"])

    def test_a_plan_over_two_scopes_adds_one_clean_run_of_each(self) -> None:
        def change(doc: Doc) -> None:
            doc["policy"]["obligations"][1]["scope"] = "handoff"
            for name in ("baseline", "proposed"):
                side = doc[name]
                local = copy.deepcopy(side["attempts"][0])
                local.update(scope="handoff", run_id=f"{name}-local", receipt_id=f"{name}-local", triggered_ms=20000,
                             jobs=[{"id": f"{name}-l", "name": "lint", "ok": True, "start_ms": 20000, "end_ms": 21000}])
                side["attempts"][0]["jobs"].pop(1)
                side["attempts"].append(local)
                side["coverage"]["local"] = "complete"
        found = report(change=change)
        self.assertEqual(metrics(found, "recurring"), (6000, 7000, 1000, 6000, 7000, 1000))
        self.assertEqual(metrics(found, "delivery"), (6000, 7000, 1000, 21000, 21000, 0))

    def test_contributors_rank_by_time_then_name(self) -> None:
        found = report(change=lambda d: d["proposed"]["attempts"][0]["jobs"].extend([
            {"id": "s", "name": "my private setup", "outcome": "passed", "start_ms": 0, "end_ms": 6500}]))
        rows = [(c["contributor"], c["runner_ms"]) for c in found["contributors"]
                if (c["view"], c["side"]) == ("delivery", "proposed")]
        self.assertEqual(rows, [("job#2", 6500), ("static-checks", 6000), ("unit-tests", 6000)])


LINT = "proposed.attempts.0.jobs.1."
ATTEMPT = "proposed.attempts.0."


def again(**fields: Any) -> Callable[[Doc], None]:
    """Append a copy of the first proposed attempt; ``jobs`` keeps those indexes and ``job`` updates the last kept one."""
    def change(doc: Doc) -> None:
        extra = copy.deepcopy(doc["proposed"]["attempts"][0])
        given = dict(fields)
        extra["jobs"] = [extra["jobs"][i] for i in given.pop("jobs", (0, 1))]
        extra["jobs"][-1].update(given.pop("job", {}))
        extra.update(given)
        doc["proposed"]["attempts"].append(extra)
    return change


def owe(**fields: Any) -> Callable[[Doc], None]:
    return lambda doc: doc["policy"]["obligations"].append({**doc["policy"]["obligations"][1], "id": "extra", **fields})


def rerun() -> Doc:
    """A clean, timed second attempt of the same run with its own job ids."""
    second = copy.deepcopy(DOCS["normal"]["proposed"]["attempts"][0])
    second.update(attempt=2, run_attempt=2, receipt_id="again", triggered_ms=6000)
    for job in second["jobs"]:
        job.update(id=job["id"] + "-again", start_ms=6000, end_ms=12000)
    return second


class Refusing(unittest.TestCase):
    """The one contract of evidence that must earn nothing, shared with `tests.test_harness_economy_evidence`."""

    def refused(self, change: Callable[[Doc], Any], code: Optional[str] = None, name: str = "normal") -> Doc:
        found = report(name, change)
        self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4), code)
        if code is not None:
            self.assertIn(code, codes(found))
        return found


class TestContradictions(Refusing):
    """Evidence that contradicts itself or names someone else's work proves nothing and never earns a delta."""

    def test_a_run_answers_only_for_the_trigger_it_records(self) -> None:
        for ob in (0, 1):
            def silent(doc: Doc, ob: int = ob) -> None:
                doc["policy"]["obligations"].append({**doc["policy"]["obligations"][ob], "id": "merge", "trigger": "merge_group"})
                del doc["baseline"]["attempts"][0]["trigger"], doc["proposed"]["attempts"][0]["trigger"]
            found = self.refused(silent, "trigger_unverified")
            self.assertEqual({o[side] for o in found["obligations"] for side in ("baseline", "proposed")}, {"unknown"})
            self.assertEqual({c["proposed"] for o in found["obligations"] for c in o["cases"]}, {"unknown"})
        stated = report(change=owe(trigger="merge_group"))
        self.assertEqual((row(stated, "static-checks")["proposed"], row(stated, "extra")["proposed"]), ("passed", "unknown"))
        self.refused(again(trigger="merge_group"), "conflicting_records")
        self.refused(again(trigger="merge_group", run_attempt=2, attempt=2, receipt_id="b"), "trigger_conflict")
        self.refused(put("policy.obligations.1.trigger", [5]), "unresolved_trigger")
        failed = report(change=both(lambda d: d["proposed"]["attempts"][0].pop("trigger"), put(LINT + "outcome", "failed")))
        self.assertEqual(failed["protection"], "failed")
        self.refused(both(put(ATTEMPT + "trigger", None), put(LINT + "outcome", "failed")), "trigger_unverified")

    def test_one_run_has_one_scope(self) -> None:
        for trigger in ("pull_request", "push"):
            self.refused(again(scope="push", trigger=trigger), "conflicting_records")
        self.refused(again(scope="push", run_attempt=2, attempt=2, receipt_id="b", jobs=(0,), job={"id": "b"}), "scope_conflict")
        failed = self.refused(again(scope="push", job={"outcome": "failed"}, outcome="failed"), "conflicting_records")
        self.assertEqual((row(failed, "static-checks")["proposed"], failed["history"][1]["failed"]), ("unknown", 0))
        self.assertEqual(report(change=again())["protection"], "intact")

    def test_a_job_id_proves_one_execution_whatever_wraps_it(self) -> None:
        part = again(scope="push", trigger="push", receipt_id="other", run_id=None, run_attempt=None, jobs=(1,))
        self.refused(both(part, owe(scope="push", trigger="push")), "shared_job")
        for scope, trigger in (("release", "release"), ("handoff", "manual")):
            def twice(doc: Doc, scope: str = scope, trigger: str = trigger, apart: bool = False) -> None:
                for ob in doc["policy"]["obligations"][:2]:
                    doc["policy"]["obligations"].append({**ob, "id": f"{ob['id']}-2", "scope": scope, "trigger": trigger})
                for name in ("baseline", "proposed"):
                    other = copy.deepcopy(doc[name]["attempts"][0])
                    other.update(scope=scope, trigger=trigger, run_id=f"{name}-2", receipt_id=f"{name}-2")
                    for job in other["jobs"] if name == "baseline" or apart else []:
                        job["id"] += "-2"
                    doc[name]["attempts"].append(other)
                    doc[name]["coverage"]["local"] = "complete"
            found = self.refused(twice, "shared_job")
            self.assertEqual({o["proposed"] for o in found["obligations"]}, {"unknown"})
            apart = report(change=lambda d, twice=twice: twice(d, apart=True))
            self.assertEqual((apart["protection"], metrics(apart, "delivery")[:3]), ("intact", (20000, 24000, 4000)))
        self.refused(lambda d: d["proposed"]["attempts"][0]["jobs"][1].update(id="100-lint"), "shared_execution")

    def test_a_partial_wrapper_never_adds_a_charge(self) -> None:
        part: Doc = {"receipt_id": "other", "jobs": (1,)}
        same, clash = report(change=again(**part)), report(change=again(**part, job={"end_ms": 1000}))
        self.assertEqual(deltas(same), [2000, -3000, 2000, -3000])
        self.assertEqual(deltas(clash), [None] * 4)
        self.assertEqual(clash["delivery"]["runner_ms"]["partial"]["proposed"], 6000)
        unnamed = self.refused(again(**part, run_id=None, run_attempt=None), "run_unnumbered")
        self.assertIsNone(unnamed["attempts"][-1]["runner_ms"])

    def test_a_record_spanning_two_runs_joins_neither(self) -> None:
        def change(doc: Doc) -> None:
            attempts = doc["proposed"]["attempts"]
            attempts.append(rerun())
            attempts.append({"attempt": 1, "scope": "pr", "trigger": "pull_request", "context": "side", "receipt_id": "sum",
                             "outcome": "passed", "jobs": [attempts[0]["jobs"][1], attempts[1]["jobs"][1]]})
        found = self.refused(change, "shared_job")
        self.assertEqual([a["references"] for a in found["attempts"] if a["side"] == "proposed"], [1, 1, 1])

    def test_evidence_of_another_subject_or_context_is_not_adopted(self) -> None:
        for field, value in (("repository", "elsewhere/project"), ("change", 7), ("trigger", "push"), ("scope", "push"),
                             ("base_sha", "d" * 40), ("policy_version", "v0"), ("runner_profile", "mac")):
            self.refused(put(LINT + field, value), "mixed_executions" if field in ("repository", "change") else None)
        self.assertEqual(report(change=put(LINT + "repository", "example/project"))["protection"], "intact")
        everywhere = both(put(LINT + "change", 7), put(ATTEMPT + "jobs.0.change", 7))
        self.refused(everywhere, "other_change")

    def test_a_receipt_is_bound_by_its_own_target_and_result(self) -> None:
        def receipt(**fields: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                for ob in doc["policy"]["obligations"]:
                    ob.update(scope="handoff", trigger="manual", level="job", cases=None)
                doc["proposed"]["attempts"] = [{
                    "attempt": 1, "scope": "handoff", "trigger": "manual", "context": "side", "receipt_id": "mv", "receipt": {
                        "head_sha": doc["proposed"]["head_sha"],
                        "hook_results": [{"name": "tests", "ok": True}, {"name": "lint", "ok": True}], **fields}}]
            return change
        good: Doc = {"repo": "example/project", "pr_number": 42, "target_mode": "pr", "status": "pass", "ok": True,
                     "mechanical_checks": {"status": "pass", "ok": True, "doctor_ok": True}}
        for fields in ({}, good):
            self.assertEqual(report(change=receipt(**fields))["protection"], "intact", fields)
        for fields, code in (
            ({"pr_number": 700}, "other_change"), ({"repo": "example/other"}, "other_change"),
            ({"pr_number": None}, "receipt_target_unverified"), ({"target_mode": "local", "pr_number": None}, "receipt_target_unverified"), ({"target_mode": "x"}, "receipt_target_unverified"),
            ({"status": "fail", "ok": False}, "unattributed_failure"), ({"ok": False}, "conflicting_evidence"),
            ({"status": "pending", "ok": None, "mechanical_checks": None}, "result_unrecognized"),
            ({"mechanical_checks": {"doctor_ok": False}}, "conflicting_evidence"),
            ({"status": None, "ok": None, "mechanical_checks": {"doctor_ok": False}}, "unattributed_failure"),
            ({"status": None, "ok": None, "mechanical_checks": {"status": "fail"}}, "unattributed_failure"),
        ):
            self.refused(receipt(**{**good, **fields}), code)
        red = report(change=receipt(status="fail", ok=False))["history"][-1]
        self.assertEqual((red["first_outcome"], red["failed"]), ("failed", 1))

    def test_a_contradictory_or_unknown_attempt_result_leaves_protection_open(self) -> None:
        self.refused(again(outcome="failed"), "conflicting_evidence")
        self.refused(put(ATTEMPT + "ok", False), "conflicting_evidence")
        self.refused(put(ATTEMPT + "outcome", "sideways"), "result_unrecognized")
        for word in ("not_run", "skipped", "quarantined", "not_applicable"):
            found = self.refused(put(ATTEMPT + "outcome", word), "execution_conflict")
            self.assertIn("not executed", found["cause"])

        def recovered(doc: Doc) -> None:
            first = doc["proposed"]["attempts"][0]
            first["ok"] = False
            doc["proposed"]["attempts"].append(rerun())
        found = report(change=recovered)
        self.assertEqual((found["protection"], found["history"][1]["first_outcome"]), ("intact", "unknown"))
        self.assertIn("conflicting_evidence", codes(found))

    def test_a_final_run_that_did_not_pass_is_no_efficiency_result(self) -> None:
        def optional(outcome: str) -> Callable[[Doc], None]:
            return both(put("policy.obligations.1.required", False), put(LINT + "outcome", "failed"), put(ATTEMPT + "outcome", outcome))
        found = report(change=optional("failed"))
        self.assertEqual((found["protection"], deltas(found)), ("intact", [None] * 4))
        self.assertEqual(found["delivery"]["elapsed_ms"]["reason_codes"], ["proposed_run_not_passed"])
        self.assertEqual(deltas(report(change=optional("passed"))), [2000, -3000, 2000, -3000])
        self.assertEqual(deltas(report(change=put(ATTEMPT + "outcome", "cancelled"))), [None] * 4)
        limit = put("policy.limits", [{"view": "delivery", "metric": "runner_ms", "allowance_ms": 1}])
        self.assertEqual(report(change=both(limit, optional("failed")))["limits"][0]["applicable_ms"], 10001)
        base = report(change=both(limit, put("baseline.attempts.0.outcome", "cancelled")))
        self.assertIsNone(base["limits"][0]["applicable_ms"])
        self.assertEqual(report("retry")["delivery"]["runner_ms"]["delta"], 5000)

    def test_labels_that_contradict_the_order_of_work_decide_nothing(self) -> None:
        failed: Doc = {"attempt": 1, "receipt_id": "second", "run_attempt": 2, "triggered_ms": 6000, "outcome": "failed",
                       "jobs": (1,), "job": {"id": "rerun", "outcome": "failed", "start_ms": 6000, "end_ms": 7000}}
        for fields in (failed, {**failed, "run_id": "other", "run_attempt": 1}, {**failed, "triggered_ms": None}):
            found = self.refused(both(put(ATTEMPT + "attempt", 2), again(**fields)), "order_conflict")
            self.assertEqual((found["history"][1]["first_outcome"], found["history"][1]["final_outcome"]), ("unknown",) * 2)
        self.refused(again(**{**failed, "triggered_ms": 0}), "order_conflict")  # two attempts of one run, one number

        def swap(doc: Doc) -> None:
            attempts = doc["proposed"]["attempts"]
            attempts[0]["attempt"], attempts[2]["attempt"] = 3, 1
        self.refused(swap, "order_conflict", "retry")

        def untimed(doc: Doc) -> None:
            swap(doc)
            for index, attempt in enumerate(doc["proposed"]["attempts"]):
                for holder in (attempt, *attempt["jobs"]):
                    holder.update(run_id=900 + index, run_attempt=1)
                attempt["triggered_ms"] = None
        self.refused(untimed, "order_conflict", "retry")
        self.assertEqual(report(change=both(put(ATTEMPT + "attempt", 1), again(**{**failed, "attempt": 2})))["protection"], "failed")

    def test_unusable_keys_are_refused_and_join_nothing(self) -> None:
        for field in ("run_attempt", "run_id", "receipt_id"):
            for value in (False, 1.5, [], " "):
                self.refused(put(ATTEMPT + field, value), "execution_invalid")
        self.refused(put(ATTEMPT + "run_attempt", 0), "execution_invalid")

        def later(doc: Doc) -> None:
            doc["proposed"]["attempts"] = doc["proposed"]["attempts"][1:]
            for number, attempt in enumerate(doc["proposed"]["attempts"], 1):
                attempt.update(attempt=number, run_attempt=False)
        found = report("retry", later)
        self.assertEqual((found["history"][1]["retries"], found["protection"]), (1, "insufficient_evidence"))
        self.assertEqual(report(change=both(put(ATTEMPT + "run_id", 7), put(ATTEMPT + "receipt_id", 8)))["protection"], "intact")

    def test_references_keep_every_contradiction_and_what_none_verifies(self) -> None:
        self.refused(both(put(ATTEMPT + "inputs", {}), again()), "plan_unverified")
        self.refused(again(policy_version="v0"), "conflicting_records")
        self.assertEqual(report(change=again(inputs={}))["protection"], "intact")
        self.assertEqual(report(change=both(put(ATTEMPT + "completed_ms", 7000), again(completed_ms=9000)))["delivery"]["elapsed_ms"]["proposed"], None)
        added = both(put("proposed.inventory", [*DOCS["normal"]["policy"]["obligations"], {
            **DOCS["normal"]["policy"]["obligations"][1], "id": "new", "trigger": None}]), put("baseline.attempts.0.jobs.1.outcome", "skipped"))
        before = report(change=added)["attempts"][0]
        self.assertEqual([f["obligation"] for f in before["findings"]], ["static-checks"])

        def loose(doc: Doc) -> None:
            for name in ("baseline", "proposed"):
                doc[name]["attempts"][0].update(run_id=None, receipt_id="same")
        self.refused(loose, "shared_execution")
        self.refused(both(loose, put("baseline.attempts.0.run_id", "run-1")), "shared_execution")
        self.refused(both(loose, put(ATTEMPT + "run_id", "run-1")), "shared_execution")

    def test_an_identity_part_is_matched_or_unresolved_never_dropped(self) -> None:
        for value in (1, "1", True, [1], ""):
            self.refused(put(LINT + "shard", value), None)
            self.refused(put("policy.obligations.1.shard", value), None)
            self.refused(put(LINT + "target", value), None)
        numbered = both(put(LINT + "shard", 1), put("policy.obligations.1.shard", "1"),
                        put("baseline.attempts.0.jobs.1.shard", "1"))
        self.assertEqual(deltas(report(change=numbered)), [2000, -3000, 2000, -3000])
        self.refused(put("policy.obligations.1.shard", [1]), "unresolved_identity")

    def test_target_precision_needs_a_target(self) -> None:
        level = put("policy.obligations.1.level", "target")
        self.refused(level, "unresolved_precision")
        named = [put(p + ".target", "api") for p in ("policy.obligations.1", "baseline.attempts.0.jobs.1", "proposed.attempts.0.jobs.1")]
        self.assertEqual(row(report(change=both(level, *named)), "static-checks")["evidence"]["proposed"]["precision"], "target")

    def test_unreadable_records_are_gaps(self) -> None:
        found = report(change=lambda d: d["proposed"]["attempts"][0]["jobs"].append(None))
        self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4))
        self.assertEqual((found["delivery"]["runner_ms"]["partial"]["proposed"], found["attempts"][-1]["runner_ms"]), (0, None))  # it is nobody's charge
        self.assertEqual(report()["attempts"][-1]["runner_ms"], 12000)
        self.assertIn("job_unreadable", codes(found))
        for value in ("x", {"required_hooks": [1]}, {"hook_results": {}}, {"not_run_hooks": [4]}, {"not_run_hooks": "x"}):
            self.assertIn("job_unreadable", codes(report("command-only", put(ATTEMPT + "receipt", value))))
        self.refused(put("proposed.inventory", [*DOCS["normal"]["policy"]["obligations"], {}]), None)
        found = report(change=put("proposed.inventory", [*DOCS["normal"]["policy"]["obligations"], "?"]))
        self.assertEqual(found["recurring"]["runner_ms"]["reason_codes"],
                         ["head_inventory_unreadable", "protection_insufficient_evidence"])
        self.assertIn("head inventory", found["cause"])

    def test_disputed_detail_is_withheld_in_any_order(self) -> None:
        def change(doc: Doc, flip: bool = False) -> None:
            jobs = doc["proposed"]["attempts"][0]["jobs"]
            jobs.append({**jobs[1], "batch": 2, "queue_ms": 4, "setup_ms": 3})
            jobs[1].update(batch=1, queue_ms=5, setup_ms=3)
            if flip:
                jobs.reverse()
        found = report(change=change)
        self.assertEqual(found, report(change=lambda d: change(d, True)))
        job = found["attempts"][-1]["jobs"][0]
        self.assertEqual((job["job"], job["setup_ms"], "batch" in job, "queue_ms" in job), ("static-checks", 3, False, False))
        self.assertIn("conflicting_detail", codes(found))
        self.assertEqual(deltas(found), [2000, -3000, 2000, -3000])

        def reasons(doc: Doc, flip: bool = False) -> None:
            jobs = doc["proposed"]["attempts"][0]["jobs"]
            jobs.append({**jobs[0], "junit_xml": "<"})
            del jobs[0]["junit_xml"]
            if flip:
                jobs.reverse()
        self.assertEqual(report(change=reasons), report(change=lambda d: reasons(d, True)))

    def test_malformed_values_never_raise(self) -> None:
        paths = [ATTEMPT + k for k in ("attempt", "scope", "trigger", "run_id", "run_attempt", "receipt_id", "jobs", "outcome",
                                       "ok", "triggered_ms", "runner_id", "receipt", "workflow", "context", "inputs", "change")]
        paths += [LINT + k for k in ("id", "name", "shard", "parent", "runner_id", "batch", "host", "quarantined_cases",
                                     "junit_xml", "start_ms", "end_ms", "repository", "scope", "run_id")]
        paths += ["proposed." + k for k in ("coverage", "coverage.local", "runner_profile", "inputs", "facts", "policy_version")]
        paths += ["policy.obligations.1." + k for k in ("shard", "stage", "trigger", "cases", "level", "scope", "required", "source")]
        for path in paths:
            for value in ([], {}, [None], {"a": []}, True, -1, 1.5, "", "\ud800", "a\0b"):
                self.assertTrue(report(change=put(path, value))["report_only"], (path, value))


class TestCaseHistory(unittest.TestCase):
    RED = suite(("A", "failed"), ("B", "passed"))
    SKIP = suite(("A", "skipped"), ("B", "passed"))
    RULE = {"id": "docs", "version": "v1", "obligation": "unit-tests", "base_sha": "b" * 40, "when": {"docs": True}}

    def test_quarantine_is_shown_beside_a_failure(self) -> None:
        listed = put(ATTEMPT + "jobs.0.quarantined_cases", [{"classname": "Suite", "name": "A"}])
        found = report(change=both(listed, put(PROPOSED_XML, self.RED)))
        self.assertEqual((found["protection"], row(found, "unit-tests")["cases"][0]["proposed"]), ("failed", "failed"))
        self.assertLessEqual({"case_failed", "case_failed_quarantined"}, codes(found))
        self.assertEqual((report(change=listed)["protection"], deltas(report(change=listed))), ("insufficient_evidence", [None] * 4))
        unreadable = report(change=put(ATTEMPT + "jobs.0.quarantined_cases", "Suite.A"))
        self.assertEqual(unreadable["protection"], "insufficient_evidence")
        self.assertIn("quarantine_unreadable", codes(unreadable))

    def test_a_rule_never_covers_cases_that_were_reported(self) -> None:
        rule = both(put("policy.rules", [self.RULE]), put("proposed.facts", {"docs": True}))
        listed = put(ATTEMPT + "jobs.0.quarantined_cases", [{"classname": "Suite", "name": "B"}])
        for changes, cases in (([], ["skipped", "passed"]), ([listed], ["skipped", "quarantined"]),
                               ([put(ATTEMPT + "jobs.0.outcome", "skipped")], ["skipped", "passed"])):
            found = report(change=both(rule, put(PROPOSED_XML, self.SKIP), *changes))
            self.assertEqual([c["proposed"] for c in row(found, "unit-tests")["cases"]], cases)
            self.assertEqual((found["protection"], deltas(found)), ("insufficient_evidence", [None] * 4))
        absent = report(change=both(rule, lambda d: d["proposed"]["attempts"][0]["jobs"].pop(0)))
        self.assertEqual((row(absent, "unit-tests")["proposed"], absent["protection"]), ("not_applicable", "intact"))

    def test_a_retry_keeps_the_first_case_result_under_a_green_parent(self) -> None:
        for xml, status in ((self.RED, "failed"), (self.SKIP, "skipped"), (self.RED.replace("failure", "error"), "failed")):
            def change(doc: Doc, xml: str = xml) -> None:
                first = doc["proposed"]["attempts"][0]
                first["jobs"][0]["junit_xml"] = xml
                doc["proposed"]["attempts"].append(rerun())
            found = report(change=change)
            self.assertEqual((found["protection"], row(found, "unit-tests")["proposed"]), ("intact", "passed"))
            first, second = (a for a in found["attempts"] if a["side"] == "proposed")
            self.assertEqual((first["outcome"], first["findings"], second["findings"]), ("passed", [{
                "obligation": "unit-tests", "status": status, "reason": f"case_{status}",
                "cases": [{"case": "Suite.A", "status": status, "reason": status}]}], []))
            history = found["history"][1]
            self.assertEqual((history["first_outcome"], history["final_outcome"], history["failed"]),
                             (status, "passed", int(status == "failed")))
            self.assertEqual([g["obligation"] for g in found["gaps"] if g["code"] == "superseded_result"], ["unit-tests"])
        clean = report(change=lambda d: d["proposed"]["attempts"].append(rerun()))
        self.assertEqual((clean["gaps"], clean["history"][1]["first_outcome"]), ([], "passed"))
        self.assertEqual(report(change=put(PROPOSED_XML, self.RED))["history"][1]["first_outcome"], "failed")

    def test_a_case_status_attribute_can_withdraw_a_pass(self) -> None:
        for attrs, status in (("status='notrun' result='suppressed' time='0'", "not_run"), ("status='skipped'", "skipped"),
                              ("status='failed'", "failed"), ("result='Error'", "failed"), ("status='odd'", "unknown"),
                              ("status='run' result='completed'", "passed"), ("status=' Passed '", "passed")):
            disabled = int(status == "not_run")  # totals that contradict the rows are a case of their own
            xml = (f"<testsuite disabled='{disabled}'><testcase classname='Suite' name='A' {attrs}/>"
                   "<testcase classname='Suite' name='B'/></testsuite>")
            for side in ("baseline", "proposed"):
                found = report(change=put(f"{side}.attempts.0.jobs.0.junit_xml", xml))
                self.assertEqual(row(found, "unit-tests")["cases"][0][side], status, attrs)
                self.assertEqual(deltas(found) == [None] * 4, status != "passed", attrs)
        self.assertIn("case_status_unsupported", codes(report(change=put(PROPOSED_XML, suite(("A", "passed"), ("B", "passed"))
                                                                         .replace("name='B'", "name='B' status='odd'")))))


class TestComparability(unittest.TestCase):
    def test_less_owed_or_run_work_is_not_a_saving(self) -> None:
        rule = {**TestCaseHistory.RULE, "obligation": "static-checks"}
        drop = both(put("policy.rules", [rule]), put("proposed.facts", {"docs": True}),
                    lambda d: d["proposed"]["attempts"][0]["jobs"].pop(1))
        for facts in ({"docs": False}, None):
            found = report(change=both(drop, put("baseline.facts", facts)))
            self.assertEqual((found["protection"], deltas(found)), ("intact", [None] * 4))
            self.assertEqual(found["recurring"]["runner_ms"]["reason_codes"], ["owed_work_changed"])
            self.assertEqual((metrics(found, "recurring")[:2], row(found, "static-checks")["evidence"]["proposed"]["rule"]),
                             ((10000, 6000), "docs"))
        equal = both(drop, put("baseline.facts", {"docs": True}), lambda d: d["baseline"]["attempts"][0]["jobs"].pop(1))
        self.assertEqual(deltas(report(change=equal)), [1000, 1000, 1000, 1000])
        optional = both(put("policy.obligations.1.required", False), lambda d: d["proposed"]["attempts"][0]["jobs"].pop(1))
        self.assertEqual(deltas(report(change=optional)), [None] * 4)

    def test_delivery_needs_equal_runners_in_every_scope_it_bills(self) -> None:
        def change(doc: Doc, fast: str = "fast") -> None:
            for name, profile, end in (("baseline", "slow", 9000), ("proposed", fast, 1000)):
                doc[name]["runner_profile"] = {"pr": "linux", "handoff": profile}
                doc[name]["coverage"]["local"] = "complete"
                doc[name]["attempts"].append({"attempt": 1, "scope": "handoff", "context": "side", "receipt_id": name, "triggered_ms": 0,
                                              "jobs": [{"name": "check", "exit_code": 0, "start_ms": 0, "end_ms": end}]})
        found = report(change=change)
        self.assertEqual(deltas(found), [2000, -3000, None, None])
        self.assertEqual(found["delivery"]["runner_ms"]["reason_codes"], ["runner_profile_changed"])
        self.assertIn("runner_profile_changed", codes(found, None))
        self.assertEqual(deltas(report(change=lambda d: change(d, "slow"))), [2000, -3000, -6000, -3000])

    def test_unstated_or_malformed_coverage_is_unknown(self) -> None:
        for change in (lambda d: d["proposed"]["coverage"].pop("local"), lambda d: d["proposed"].pop("coverage"),
                       put("proposed.coverage.local", None), put("proposed.coverage.local", []), put("proposed.coverage.ci", {}),
                       put("proposed.coverage", [])):
            found = report(change=change)
            self.assertEqual(deltas(found), [2000, -3000, None, None])
            self.assertEqual(found["delivery"]["runner_ms"]["partial"]["proposed"], 12000)
            self.assertIn("coverage_unstated", codes(found))

    def test_only_a_contained_child_is_free(self) -> None:
        def costs(*changes: Callable[[Doc], Any]) -> tuple[Any, Any, bool]:
            found = report(change=both(*changes))
            return (found["delivery"]["runner_ms"]["proposed"], found["delivery"]["runner_ms"]["delta"],
                    "child_unresolved" in codes(found))
        job = ATTEMPT + "jobs.0."
        under = put(job + "parent", "200-lint")
        self.assertEqual(costs(under), (6000, -4000, False))
        self.assertEqual(costs(under, put(LINT + "parent", "200-tests")), (None, None, True))
        self.assertEqual(costs(under, put(LINT + "end_ms", 1)), (None, None, True))
        self.assertEqual(costs(under, put(LINT + "start_ms", 1)), (None, None, True))
        self.assertEqual(costs(under, put(LINT + "runner_id", "r2"), put(job + "runner_id", "r1")), (None, None, True))
        self.assertEqual(costs(under, put(job + "runner_id", "r1")), (None, None, True))
        self.assertEqual(costs(under, put(LINT + "runner_id", "r1"), put(job + "runner_id", "r1"))[0], 6000)
        self.assertEqual(costs(under, put(LINT + "end_ms", None))[0], None)
        self.assertEqual(costs(put(job + "parent", True))[0], None)
        session = both(put(ATTEMPT + "runner_id", "host"), put(ATTEMPT + "start_ms", 0))
        self.assertEqual(costs(session, put(ATTEMPT + "end_ms", 6000))[0], 6000)
        self.assertEqual(costs(session, put(ATTEMPT + "end_ms", 1))[0], None)

    def test_runner_identity_is_normalized_or_unknown(self) -> None:
        def runners(one: Any, two: Any) -> Any:
            return report(change=both(put(ATTEMPT + "jobs.0.runner_id", one), put(LINT + "runner_id", two)))["delivery"]["runner_ms"]
        self.assertEqual([runners(321, 321)["proposed"], runners("321", 321)["proposed"], runners(1, 2)["proposed"]], [6000, 6000, 12000])
        self.assertIsNone(runners(True, True)["delta"])
        self.assertIsNone(report(change=put(ATTEMPT + "runner_id", True))["delivery"]["runner_ms"]["delta"])
        self.assertIsNone(report(change=both(
            put(LINT + "runner_id", "a"), again(job={"runner_id": "b"})))["delivery"]["runner_ms"]["delta"])

    def test_one_unusable_record_of_a_time_disputes_the_others(self) -> None:
        found = report(change=again(job={"start_ms": "soon"}))
        self.assertEqual(deltas(found), [None, -3000, None, -3000])
        self.assertEqual(found["delivery"]["runner_ms"]["partial"]["proposed"], 6000)
        session = both(put(ATTEMPT + "runner_id", "host"), put(ATTEMPT + "start_ms", 0), put(ATTEMPT + "end_ms", 6000))
        self.assertEqual(report(change=both(session, again()))["delivery"]["runner_ms"]["proposed"], 6000)
        self.assertIsNone(report(change=both(session, again(start_ms="soon")))["delivery"]["runner_ms"]["proposed"])

    def test_a_retry_delay_needs_one_timeline(self) -> None:
        def stamped(doc: Doc) -> None:
            last = doc["proposed"]["attempts"][2]
            last.update(triggered_ms=None, created_at="2026-01-01T00:00:00Z")
            for job in last["jobs"]:
                job.update(start_ms=None, end_ms=None, started_at="2026-01-01T00:00:01Z", completed_at="2026-01-01T00:00:06Z")
        rows = [a["retry_delay_ms"] for a in report("retry", stamped)["attempts"] if a["side"] == "proposed"]
        self.assertEqual(rows, [None, 0, None])

    def test_two_equal_jobs_of_one_attempt_are_two_charges(self) -> None:
        twin = {"id": "twin", "name": "lint", "outcome": "passed", "start_ms": 0, "end_ms": 6000}
        found = report(change=lambda d: d["proposed"]["attempts"][0]["jobs"].append(twin))
        self.assertEqual(found["delivery"]["runner_ms"]["proposed"], 18000)

    def test_work_before_its_trigger_needs_an_earlier_attempt(self) -> None:
        found = report(change=put(ATTEMPT + "triggered_ms", 6000))
        self.assertEqual(deltas(found), [2000, None, 2000, None])
        started = report(change=both(put(ATTEMPT + "triggered_ms", 6000), put(LINT + "start_ms", None), put(ATTEMPT + "jobs.0.start_ms", 6000)))
        self.assertIsNone(started["delivery"]["elapsed_ms"]["proposed"])

    def test_a_known_end_gives_feedback_without_a_start(self) -> None:
        found = report(change=lambda d: d["proposed"]["attempts"][0]["jobs"][1].pop("start_ms"))
        self.assertEqual(deltas(found), [None, -3000, None, -3000])
        late = both(put(ATTEMPT + "jobs.0.start_ms", None), put(ATTEMPT + "jobs.0.end_ms", 7500))
        self.assertEqual(deltas(report(change=late)), [None, -1500, None, -1500])

        def stamped(doc: Doc) -> None:
            attempt = doc["proposed"]["attempts"][0]
            del attempt["triggered_ms"]
            attempt["created_at"] = "2026-01-01T00:00:00Z"
            for second, job in enumerate(attempt["jobs"], 6):
                del job["start_ms"], job["end_ms"]
                job["completed_at"] = f"2026-01-01T00:00:0{second}Z"
        self.assertEqual(deltas(report(change=stamped)), [None, -2000, None, -2000])
        self.assertEqual(deltas(report(change=put(LINT + "end_ms", None))), [None] * 4)

    def test_a_job_of_another_workflow_is_not_labelled_as_the_owed_one(self) -> None:
        found = report(change=both(put("policy.obligations.1.workflow", "ci.yml"), put(ATTEMPT + "workflow", "other.yml")))
        self.assertEqual([j["job"] for j in found["attempts"][-1]["jobs"]], ["job#1", "unit-tests"])


class TestPublicIdentity(unittest.TestCase):
    def test_parameters_and_addresses_are_never_shown(self) -> None:
        for name in ("test_checkout[user@example.org]", "test_checkout[a=alice]", "test_checkout[alice]"):
            xml = f"<testsuite><testcase classname='Suite' name='{name}'/><testcase classname='Suite' name='B'/></testsuite>"
            for extra in ([], [put(PROPOSED_XML, xml)]):
                found = report(change=both(put("policy.obligations.0.cases.0.name", name), *extra))
                self.assertNotIn("alice", json.dumps(found))
                self.assertNotIn("example.org", json.dumps(found))
                self.assertEqual([(c["case"], c["proposed"]) for c in row(found, "unit-tests")["cases"]],
                                 [("Suite.B", "passed"), ("case#2", "passed" if extra else "unknown")])
        address = "ci-user@example.org"
        for path in (ATTEMPT + "receipt_id", "policy.obligations.1.id", "policy.obligations.1.job", "change",
                     "policy.obligations.1.stage", "proposed.runner_profile"):
            self.assertNotIn(address, json.dumps(report(change=put(path, address))), path)
        found = report(change=put(ATTEMPT + "receipt_id", 77))
        self.assertEqual([a["receipt"] for a in found["attempts"]], ["receipt-run-100-1", "77"])

    def test_two_cases_that_read_alike_stay_distinguishable(self) -> None:
        cases = [{"classname": "a.b", "name": "c"}, {"classname": "a", "name": "b.c"}]
        found = report(change=put("policy.obligations.0.cases", cases))
        self.assertEqual([c["case"] for c in row(found, "unit-tests")["cases"]], ["case#1", "case#2"])

    def test_a_command_keeps_its_name_wherever_it_is_listed(self) -> None:
        def ids(*commands: str) -> list[str]:
            return [r["id"] for r in inventory.command_inventory([("command", c) for c in commands]).rows]
        alpha, gamma = ids("Alpha")[0], ids("Gamma")[0]
        self.assertNotEqual(alpha, gamma)
        self.assertEqual((ids("Alpha", "Gamma"), ids("Gamma", " Alpha ", "Alpha")), ([alpha, gamma], [gamma, alpha]))
        self.assertNotIn("Alpha", alpha)
        self.assertEqual(records.public_name(alpha), alpha)
        hooks = [{"name": "/x"}, {"name": "/y"}]
        self.assertEqual({r["id"] for r in inventory.harness_inventory(hooks).rows},
                         {r["id"] for r in inventory.harness_inventory(hooks[::-1]).rows})

    def test_withheld_workflows_keep_distinct_rows(self) -> None:
        doc = {"on": "push", "jobs": {"tests": {}}}
        parts = [inventory.github_inventory(name, doc) for name in ("unit..yml", "lint..yml")]
        rows = [r for part in parts for r in part.rows]
        self.assertEqual((len({r["id"] for r in rows}), {r["workflow"] for r in rows}), (2, {"[withheld]"}))
        self.assertTrue(all("name_withheld" in {g["code"] for g in part.gaps} for part in parts))
        self.assertNotIn("..yml", json.dumps(parts))

    def test_a_gitlab_stage_survives_into_the_report(self) -> None:
        out = inventory.gitlab_inventory({"lint": {"stage": "build", "script": "PRIVATE"}, "b": {"script": "x"},
                                          "c": {"stage": "$PRIVATE", "script": "x"}})
        self.assertEqual([(r["stage"], r["scope"], r["required"]) for r in out.rows],
                         [("build", None, None), (None, None, None), ("[withheld]", None, None)])
        self.assertNotIn("PRIVATE", json.dumps(out))
        found = report(change=put("policy.obligations.1.stage", "build"))
        self.assertEqual((row(found, "static-checks")["stage"], found["protection"]), ("build", "intact"))


class TestOwnScope(Refusing):
    """Pull request work is an attempt of its own beside a local one: inside it, neither of them is evidence of anything."""

    def beside(self, *changes: Callable[[Doc], Any], mixed: bool = False, job: Optional[Doc] = None, **own: Any) -> Doc:
        """A local attempt of 2000 ms and a pull request one of 1000 ms with ``own`` context, or both in one wrapper."""
        def change(doc: Doc) -> None:
            for side, end in (("baseline", 9000), ("proposed", 2000)):
                doc[side]["attempts"][0]["triggered_ms"] = 0
                doc[side]["attempts"][0]["jobs"][0].update(start_ms=0, end_ms=end)
            local = doc["proposed"]["attempts"][0]
            extra = {"id": "x", "name": "extra", "outcome": "passed", "start_ms": 0, "end_ms": 1000, **(job or {})}
            if mixed:
                local["receipt"] = {"status": "pass"}
                local["jobs"].append({**extra, "scope": "pr", **own})
            else:
                doc["proposed"]["attempts"].append({"attempt": 1, "scope": "pr", "trigger": "pull_request", "receipt_id": "pr", "context": "side",
                                                    "triggered_ms": 0, "jobs": [extra], **own})
            doc["proposed"]["coverage"]["ci"] = "complete"
        return report("command-only", both(change, *changes))

    def spent(self, found: Doc) -> list[Any]:
        return sorted((c["scope"], c["runner_ms"]) for c in found["contributors"] if (c["view"], c["side"]) == ("delivery", "proposed"))

    def test_a_wrapper_of_two_scopes_is_refused_as_a_unit(self) -> None:
        for outcome in ("passed", "failed"):
            for own in ({}, {"scope": None}, {"scope": "odd"}, {"trigger": "pull_request"}, {"head_sha": "d" * 40}, {"change": 7}, {"change": None}):
                found = self.beside(mixed=True, job={"outcome": outcome}, **own)
                self.assertEqual((found["protection"], deltas(found), self.spent(found)), ("insufficient_evidence", [None] * 4, []), own)
                history = {h["scope"]: (h["failed"], h["final_outcome"]) for h in found["history"] if h["side"] == "proposed"}
                self.assertEqual(history, {"handoff": (0, "unknown")}, own)
                last = found["attempts"][-1]
                self.assertEqual((last["scope"], last["outcome"], last["credited"], last["runner_ms"]), ("handoff", "unknown", False, None))
                if own.get("scope", "pr") == "pr":
                    self.assertEqual((last["jobs"], last["findings"]), ([], []), own)

    def test_its_source_and_scope_are_its_own(self) -> None:
        found = self.beside()
        self.assertEqual((found["protection"], deltas(found)), ("intact", [-7000, -7000, -6000, -7000]))
        self.assertEqual(self.spent(found), [("handoff", 2000), ("pr", 1000)])
        hidden = self.beside(put("proposed.coverage.ci", "none"))
        self.assertIn("coverage_contradicted", codes(hidden))
        self.assertEqual((deltas(hidden)[2:], hidden["comparison"]["coverage"]["proposed"]["ci"]), ([None, None], "unknown"))
        alone = self.beside(put("proposed.coverage.ci", "none"), lambda d: d["proposed"]["attempts"].pop())
        self.assertEqual((deltas(alone)[2:], alone["comparison"]["coverage"]["proposed"]["ci"]), ([-7000, -7000], "none"))

    def test_a_failed_scope_blocks_a_delivery_saving(self) -> None:
        for own in ({}, {"outcome": "passed"}, {"outcome": "failed"}):  # a green parent hides no failed job
            found = self.beside(job={"outcome": "failed"}, **own)
            self.assertEqual((found["protection"], deltas(found), metrics(found, "delivery")[1]), ("intact", [-7000, -7000, None, None], 3000), own)
            self.assertIn("proposed_run_not_passed", found["delivery"]["runner_ms"]["reason_codes"])
            self.assertEqual({h["scope"]: h["final_outcome"] for h in found["history"] if h["side"] == "proposed"}, {"handoff": "passed", "pr": "failed"})
        optional = owe(scope="pr", trigger="pull_request", required=False, job="extra")
        base = lambda d: d["baseline"]["attempts"].append({**d["proposed"]["attempts"][1], "receipt_id": "b", "jobs": [
            {**d["proposed"]["attempts"][1]["jobs"][0], "id": "b"}]})
        told = [self.beside(lambda d: d["policy"]["obligations"].append(d["policy"]["obligations"][0]) or optional(d) or d["policy"]["obligations"].pop(1), base,
                            put("baseline.coverage.ci", "complete"), job={"outcome": "failed"}, outcome="passed")]
        self.assertEqual([deltas(found)[2:] for found in told], [[-7000, -7000]])  # the policy says that this one may fail

    def test_other_work_never_moves_the_recurring_comparison(self) -> None:
        slower = lambda d: [d[side]["attempts"][0]["jobs"][0].update(end_ms=end) for side, end in (("baseline", 1000), ("proposed", 2000))]
        for scope in ("pr", "push"):
            other = lambda d, scope=scope: d["baseline"]["attempts"].append({
                "attempt": 1, "scope": scope, "trigger": "x", "receipt_id": "o", "context": "side", "triggered_ms": 0,
                "jobs": [{"id": "o", "name": "extra", "outcome": "passed", "start_ms": 0, "end_ms": 8000}]})
            self.assertEqual(deltas(self.beside(slower, other))[:2], [1000, 1000])
        extra = {"id": "o", "name": "extra", "outcome": "passed", "start_ms": 0, "end_ms": 8000}
        same = self.beside(slower, lambda d: d["baseline"]["attempts"][0]["jobs"].append(extra))
        self.assertEqual((deltas(same)[:2], same["recurring"]["elapsed_ms"]["reason_codes"]), ([None, None], ["owed_work_changed"]))
        open_ = self.beside(slower, put("baseline.attempts.0.completed_ms", 8000))  # nor does a parent that stays open longer
        self.assertEqual(deltas(open_)[:2], [1000, 1000])

    def test_its_runner_must_match_too(self) -> None:
        for found in (self.beside(put("proposed.runner_profile", {"handoff": "linux-4cpu", "pr": "mac"})), self.beside(runner_profile="mac"),
                      self.beside(runner_profile={"pr": "mac"})):
            self.assertEqual((found["protection"], deltas(found)), ("intact", [-7000, -7000, None, None]))
        self.assertEqual((self.beside(runner_profile=None)["protection"]), "insufficient_evidence")
        self.assertEqual(deltas(self.beside(runner_profile="linux-4cpu"))[2:], [-6000, -7000])

    def test_its_head_decides_whether_it_is_charged(self) -> None:
        for value in ("unknown", None, "abc"):
            found = self.beside(head_sha=value)
            self.assertEqual((deltas(found), metrics(found, "delivery")[1], self.spent(found)), ([None] * 4, None, [("handoff", 2000)]))
            self.assertTrue({"head_sha_unverified", "head_sha_invalid"} & codes(found))
        past = self.beside(head_sha="d" * 40, job={"outcome": "failed"})
        self.assertEqual((past["protection"], self.spent(past)), ("intact", [("handoff", 2000), ("pr", 1000)]))
        self.assertIn(("earlier_head", "pr"), {(gap["code"], gap.get("scope")) for gap in past["gaps"]})
        for field in ("base_sha", "policy_version", "inputs"):
            self.assertEqual(deltas(self.beside(**{field: None})), [None] * 4, field)
        self.assertEqual(deltas(self.beside(head_sha="c" * 40, base_sha="b" * 40))[2:], [-6000, -7000])


class TestReceiptClaims(Refusing):
    def test_every_record_binds_its_measured_base_and_branch(self) -> None:
        def local(at: str = "hook", mode: str = "local", **fields: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                doc["change"] = "feat" if mode == "local" else 42
                attempt = doc["proposed"]["attempts"][0]
                job = attempt.pop("jobs")[0]
                hook: Doc = {"name": "check", "ok": True}
                unused = {"pr_number": None} if mode == "local" else {"branch": None, "pr_number": 42}
                attempt["receipt"] = {"status": "pass", "target_mode": mode, "branch": "feat", **unused, "base_sha": None, "hook_results": [hook]}
                if at == "job":
                    attempt["jobs"] = [{**job, "name": "extra"}]
                {"hook": hook, "job": (attempt.get("jobs") or [{}])[0], "attempt": attempt, "receipt": attempt["receipt"]}[at].update(fields)
            return change
        for at in ("hook", "job", "attempt", "receipt"):
            for value, code in (("d" * 40, "mixed_executions" if at != "attempt" else "base_sha_mismatch"), ("main", "base_sha_invalid"), (None, "base_sha_unverified")):
                self.refused(local(at, journey_base_sha=value), None if code == "base_sha_mismatch" else code, "command-only")
            for branch, code in (("other", None), ("unknown", "change_unverified"), (None, "change_unverified")):
                self.refused(local(at, branch=branch), code, "command-only")
            for field in ("base_sha", "pr_number"):
                if at != "receipt":  # only the receipt itself may say that they do not apply
                    self.refused(local(at, **{field: None}), None, "command-only")
            self.assertEqual(report("command-only", local(at, branch="feat", journey_base_sha="b" * 40))["protection"], "intact")
        for mode in ("local", "pr"):  # a receipt says with a null that the other name of a Change does not apply to it
            self.assertEqual(report("command-only", local(mode=mode))["protection"], "intact")
            self.refused(local("receipt", mode, repo=None), "repository_unverified", "command-only")
        self.refused(local("receipt", "pr", pr_number=None), "change_unverified", "command-only")


class TestStatedTimes(Refusing):
    def test_a_time_stated_twice_still_orders_the_rounds(self) -> None:
        iso = "2026-01-01T00:00:0"

        def pair(trigger: Any = None, **times: Any) -> Callable[[Doc], None]:
            """Round 1 fails lint from 7000 to 8000; round 2 is another run with ``times``."""
            def change(doc: Doc) -> None:
                one = doc["proposed"]["attempts"][0]
                two = {**copy.deepcopy(one), "attempt": 2, "run_id": "new", "receipt_id": "n", "triggered_ms": trigger}
                one["triggered_ms"] = 7000
                for job, later in zip(one["jobs"], two["jobs"], strict=True):
                    job.update(start_ms=7000, end_ms=8000)
                    later.update({"id": later["id"] + "-new", "start_ms": None, "end_ms": None, **times})
                one["jobs"][1]["outcome"] = "failed"
                doc["proposed"]["attempts"].append(two)
            return change
        start, end = {"start_ms": 0, "started_at": iso + "0Z"}, {"end_ms": 6000, "completed_at": iso + "6Z"}
        for times in (start, end, {**start, **end}, {"end_ms": 6000}, {"start_ms": 0}):
            self.refused(pair(**times), "order_conflict")
        self.refused(both(pair(start_ms=8000, end_ms=9000, trigger=0), put("proposed.attempts.1.created_at", iso + "0Z")), "order_conflict")
        for times in ({"start_ms": 8000, "end_ms": 9000}, {"start_ms": 8000, "started_at": iso + "8Z", "end_ms": 9000}):
            self.assertEqual(report(change=pair(**times))["protection"], "intact")

    def test_only_verified_work_ends_the_feedback(self) -> None:
        extra = {"id": "x", "name": "extra", "outcome": "passed", "start_ms": 0, "end_ms": 20000}
        for fields, shown in (({"head_sha": "unknown"}, None), ({"change": "unknown"}, None), ({}, 20000)):
            found = report(change=lambda d, f=fields: d["baseline"]["attempts"].append({**d["baseline"]["attempts"][0], "jobs": [extra], **f}))
            self.assertEqual([metrics(found, view)[3] for view in ("recurring", "delivery")], [shown, shown], fields)
            self.assertEqual(found["delivery"]["elapsed_ms"]["valid"], shown is not None)


class TestStages(Refusing):
    def test_one_run_does_not_answer_two_stages(self) -> None:
        def split(stage: Any) -> Callable[[Doc], None]:
            def change(doc: Doc) -> None:
                first = doc["policy"]["obligations"][0]
                doc["policy"]["obligations"].append({**first, "id": "late-tests", "stage": stage, "cases": [first["cases"].pop()]})
            return change
        for stage in ("late", None):
            found = self.refused(split(stage), "obligation_repeated")
            self.assertEqual({row(found, name)[side] for name in ("unit-tests", "late-tests") for side in ("baseline", "proposed")}, {"unknown"})
        self.assertEqual(deltas(report(change=split("pr"))), [2000, -3000, 2000, -3000])
        red = report(change=both(split("late"), put(PROPOSED_XML, suite(("A", "failed"), ("B", "passed")))))
        self.assertEqual((red["protection"], row(red, "unit-tests")["proposed"], row(red, "late-tests")["proposed"]), ("failed", "failed", "unknown"))


class TestBranchNames(unittest.TestCase):
    """No name that holds a branch the input states is shown anywhere in a report."""

    def hidden(self, branch: str, *changes: Callable[[Doc], Any], name: str = "normal") -> Doc:
        found = report(name, both(*changes))
        self.assertNotIn(branch.lower(), json.dumps(found).lower())
        return found

    def test_no_field_shows_a_branch(self) -> None:
        branch = "customer-rollout"
        jobs = [f"{side}.attempts.0.jobs.0." for side in ("baseline", "proposed")]
        for value, stated in ((branch, put("change", branch)), (f"x-{branch}", put(ATTEMPT + "branch", branch)),
                              (f"{branch}2", put("proposed.facts", {"branch": branch})),
                              (branch.title(), put(ATTEMPT + "receipt", {"hook_results": [{"name": "h", "branch": branch}]}))):
            for field, at in (("shard", jobs), ("target", jobs), ("workflow", ["baseline.attempts.0.", ATTEMPT])):
                found = self.hidden(branch, stated, put(f"policy.obligations.0.{field}", value), *(put(path + field, value) for path in at))
                self.assertEqual(found["protection"] == "intact", "receipt" not in example(change=stated)["proposed"]["attempts"][0])
            self.hidden(branch, stated, put(jobs[1] + "shard", value))
            for path in ("policy.obligations.0.id", "policy.obligations.0.stage", "policy.obligations.0.trigger", "policy.version", "workstream",
                         "unit", "proposed.runner_profile", ATTEMPT + "receipt_id", "policy.obligations.0.cases.0.name",
                         "policy.obligations.0.cases.0.classname"):
                self.hidden(branch, stated, put(path, value))
        self.hidden("rollout-tool", put("repository", "example/rollout-tool"), put("change", "rollout-tool"))

    def test_a_case_that_holds_a_branch_keeps_its_result(self) -> None:
        for change, labels in (("Suite.A", ["case#1", "Suite.B"]), ("B", ["Suite.A", "case#2"]), ("Suite", ["case#1", "case#2"]), ("feature-x", ["Suite.A", "Suite.B"])):
            found = report(change=put("change", change))
            self.assertEqual((found["protection"], [case["case"] for case in row(found, "unit-tests")["cases"]]), ("intact", labels), change)
        renamed = both(put("change", "customer-rollout"), put("policy.obligations.0.cases.0.name", "customer-rollout"))
        found = self.hidden("customer-rollout", renamed)
        self.assertIn("case#", found["cause"])
        plain = report(change=both(put("change", "customer-rollout"), *(put(path, "linux") for path in (
            "policy.obligations.0.shard", "proposed.attempts.0.jobs.0.shard", "baseline.attempts.0.jobs.0.shard"))))
        self.assertEqual((plain["protection"], {job["shard"] for job in plain["attempts"][-1]["jobs"]}, row(plain, "unit-tests")["shard"]),
                         ("intact", {"linux", None}, "linux"))


class TestLimits(unittest.TestCase):
    def limit(self, change: Optional[Callable[[Doc], Any]] = None, **bounds: Any) -> tuple[Doc, Doc]:
        given = {"view": "recurring", "metric": "runner_ms", **bounds}
        found = report(change=both(put("policy.limits", [given]), *([change] if change else [])))
        return found, found["limits"][0] if found["limits"] else {}

    def test_both_bounds_are_shown_and_the_tighter_applies(self) -> None:
        found, limit = self.limit(ceiling_ms=13000, allowance_ms=1000)
        self.assertEqual(limit, {
            "view": "recurring", "metric": "runner_ms", "ceiling_ms": 13000, "allowance_ms": 1000, "baseline_ms": 10000,
            "relative_ms": 11000, "applicable_ms": 11000, "observed_ms": 12000, "exceeded": True, "reason": None})
        self.assertEqual({k: v for k, v in found.items() if k != "limits"},
                         {k: v for k, v in report().items() if k != "limits"})
        self.assertEqual(self.limit(ceiling_ms=10500, allowance_ms=1000)[1]["applicable_ms"], 10500)
        self.assertIs(self.limit(ceiling_ms=12000)[1]["exceeded"], False)
        self.assertIs(self.limit(allowance_ms=0)[1]["exceeded"], True)

    def test_an_allowance_needs_a_valid_baseline(self) -> None:
        _, limit = self.limit(put("proposed.inputs.plan", "other"), ceiling_ms=11000, allowance_ms=500)
        self.assertEqual((limit["relative_ms"], limit["applicable_ms"], limit["exceeded"], limit["reason"]),
                         (None, 11000, True, "baseline_unavailable"))
        _, limit = self.limit(put(PROPOSED_XML, None), allowance_ms=500)
        self.assertEqual((limit["applicable_ms"], limit["observed_ms"], limit["exceeded"]), (10500, None, None))

    def test_an_unusable_limit_is_a_gap(self) -> None:
        for bad in ({}, {"ceiling_ms": -1}, {"ceiling_ms": True}, {"ceiling_ms": 1, "allowance_ms": "2"},
                    {"ceiling_ms": 1, "view": "x"}, {"ceiling_ms": 1, "metric": "cost"}):
            found, limit = self.limit(**bad)
            self.assertEqual((limit, found["protection"]), ({}, "intact"))
            self.assertIn("invalid_limit", codes(found, None))


class TestEnvelopeAndRedaction(unittest.TestCase):
    def test_unsupported_envelopes_are_refused(self) -> None:
        for change in (put("schema_version", 2), put("schema_version", True), put("schema_version", "1"),
                       put("repository", "project"), put("repository", 5), put("change", None), put("change", True),
                       put("change", 0), put("change", " "), put("policy", []), put("policy.obligations", {}),
                       put("policy.rules", None), put("policy.limits", {}), put("proposed", None), put("baseline", []),
                       put("proposed.attempts", None),
                       put("proposed.inventory", {}), put("unit", ""),
                       lambda d: d["policy"]["obligations"].append(d["policy"]["obligations"][0])):
            with self.assertRaises(EconomyInputError):
                report(change=change)
        for bad in (None, [], "x", 1):
            with self.assertRaises(EconomyInputError):
                evaluate_economy(bad)

    def test_no_untrusted_text_reaches_a_report(self) -> None:
        marker = "Zebra words /home/zebra/x"

        def change(doc: Doc) -> None:
            doc.update(workstream=marker, unit=marker, change=marker, provenance={"kind": marker})
            doc["policy"]["obligations"][0].update(id=marker, trigger=marker, source=marker)
            doc["policy"]["obligations"][0]["cases"][0]["name"] = marker
            doc["policy"]["obligations"][1].update(shard=marker, target=marker, workflow=marker)
            doc["proposed"].update(runner_profile=marker, coverage={"local": marker, "ci": [marker]})
            doc["proposed"]["attempts"][0].update(receipt_id=marker, cancel_reason=marker, trigger=marker, outcome=marker)
            doc["proposed"]["attempts"][0]["jobs"][0].update(name=marker, junit_xml=marker, id=marker, runner_id=marker)
            doc["proposed"]["attempts"][0]["jobs"][1].update(name=marker, outcome=marker, start_ms=marker)
        found = json.dumps(report(change=change))
        self.assertNotIn("ebra", found)
        self.assertIn("obligation#", found)
        self.assertIn("case#", found)

    def test_a_branch_is_never_shown(self) -> None:
        def local(branch: str, change: str) -> Callable[[Doc], None]:
            def apply(doc: Doc) -> None:
                doc["change"] = change
                doc["proposed"]["attempts"][0].pop("jobs")
                doc["proposed"]["attempts"][0]["receipt"] = {"target_mode": "local", "branch": branch, "status": "pass",
                                                             "hook_results": [{"name": "check", "ok": True}]}
            return apply
        shown = set()
        for branch in ("customer-rollout", "customer/rollout", "customer_rollout.1"):
            for found in (report("command-only", local(branch, branch)), report("command-only", put("change", branch))):
                self.assertEqual(found["protection"], "intact")
                self.assertNotIn("customer", json.dumps(found))
                shown.add(found["comparison"]["change"])
            self.assertIn("other_change", codes(report("command-only", local("other", branch))))
        self.assertEqual(len(shown), 3)
        self.assertEqual({report(change=put("change", value))["comparison"]["change"] for value in (42, "42")}, {"42"})

    def test_public_names(self) -> None:
        for good in ("Suite.A", "ci:ci.yml:tests[shard=1]:push", "a" * 120, "3_x"):
            self.assertEqual(records.public_name(good), good)
        for bad in ("", " a", "a b", "a/b", "../x", "a..b", "a" * 121, "my-scenario", "FixtureX", "ghp_" + "a" * 20,
                    "hold" + "out.x", "secret", "password1", "a\0", "é", None, 5, ".hidden"):
            self.assertIsNone(records.public_name(bad), bad)
        self.assertEqual([records.public_shard(v) for v in (None, "1/6", "a", "x/y")], [None, "1/6", "a", "[withheld]"])

    def test_stories_name_at_most_three_checks(self) -> None:
        def change(doc: Doc) -> None:
            doc["policy"]["obligations"] = [{"id": f"c{i}", "scope": "pr", "required": True, "job": f"c{i}"}
                                            for i in range(5)]
        self.assertIn("c0, c1, c2 and 2 more", report(change=change)["cause"])


class TestCaseTraversal(unittest.TestCase):
    def test_cases_keep_structured_names_in_document_order(self) -> None:
        parser = REPORT_PARSER_REGISTRY.get("junit")
        assert isinstance(parser, CaseReportParser)
        xml = (b"<testsuites><testsuite><testcase name='o'><error/></testcase><testsuite><testcase classname='a.b' name='c'/>"
               b"</testsuite><testcase/></testsuite></testsuites>")
        self.assertEqual(parser.cases(xml), ((None, "o", "error"), ("a.b", "c", "passed"), (None, None, "passed")))
        for bad in (b"<!DOCTYPE x><testsuite/>", b"<x/>", b"<testsuite>", "<testsuite/>"):
            with self.assertRaises(ReportParseError):
                parser.cases(bad)  # type: ignore[arg-type]
        with mock.patch.object(type(parser), "max_bytes", 5), self.assertRaises(ReportParseError):
            parser.cases(b"<testsuite/>")

    def test_classname_and_name_are_never_joined(self) -> None:
        xml = "<testsuite><testcase classname='Suite.A' name='x'/><testcase classname='Suite' name='A.x'/></testsuite>"
        cases = [{"classname": "Suite", "name": "A.x"}]
        found = report(change=both(put(PROPOSED_XML, xml), put("policy.obligations.0.cases", cases)))
        self.assertEqual(row(found, "unit-tests")["proposed"], "passed")


GITHUB = {
    "on": {"pull_request": {"paths": ["x"]}, "push": None, "schedule": [{"cron": "x"}]},
    "jobs": {
        "unit": {"strategy": {"matrix": {"os": ["linux", "mac"], "py": [3.12, True]}}, "steps": [{"run": "PRIVATE"}]},
        "dynamic": {"strategy": {"matrix": "${{ PRIVATE }}"}, "if": "PRIVATE", "continue-on-error": True},
        "call": {"uses": "./PRIVATE.yml"}, "bad": None, "PRIVATE scenario": {}}}


class TestInventory(unittest.TestCase):
    def found(self, part: inventory.Discovery) -> tuple[dict[str, Doc], dict[Optional[str], set[str]]]:
        doc = inventory.summarize([part])
        self.assertNotIn("PRIVATE", json.dumps(doc))
        gaps: dict[Optional[str], set[str]] = {}
        for gap in doc["gaps"]:
            gaps.setdefault(gap["obligation"], set()).add(gap["code"])
        return {r["id"]: r for r in doc["inventory"]}, gaps

    def test_github_jobs_keep_event_matrix_and_unresolved_facts(self) -> None:
        rows, gaps = self.found(inventory.github_inventory("ci.yml", GITHUB))
        self.assertEqual(len(rows), 3 * (4 + 1 + 1 + 1))
        unit = rows["ci:ci.yml:unit[os=linux,py=3.12]:push"]
        self.assertEqual({k: unit[k] for k in ("source", "trigger", "stage", "scope", "required", "level", "job", "workflow",
                                               "shard")},
                         {"source": "ci", "trigger": "push", "stage": "push", "scope": "push", "required": None,
                          "level": "job", "job": "unit", "workflow": "ci.yml", "shard": "os=linux,py=3.12"})
        self.assertIn("ci:ci.yml:unit[os=mac,py=true]:push", rows)
        self.assertNotIn("condition", unit)
        self.assertEqual(gaps[unit["id"]], {"required_unknown"})
        filtered = "ci:ci.yml:unit[os=linux,py=3.12]:pull_request"
        self.assertEqual((rows[filtered]["scope"], rows[filtered]["condition"]), ("pr", "unresolved"))
        self.assertEqual(gaps["ci:ci.yml:unit[os=linux,py=3.12]:schedule"], {"required_unknown", "scope_unresolved"})
        self.assertEqual(gaps["ci:ci.yml:dynamic:push"], {"condition_unresolved", "matrix_unresolved"})
        self.assertIs(rows["ci:ci.yml:dynamic:push"]["required"], False)
        self.assertIn("reusable_workflow", gaps["ci:ci.yml:call:push"])
        self.assertIn("name_withheld", gaps[f"ci:ci.yml:{inventory._alias('job', 'PRIVATE scenario')}:push"])

    def test_github_triggers_and_matrices(self) -> None:
        def ids(on: Any, matrix: Any = None, key: Any = "on") -> list[str]:
            doc = {key: on, "jobs": {"a": {"strategy": {"matrix": matrix}}}}
            return sorted(r["id"] for r in inventory.github_inventory("w.yml", doc).rows)
        self.assertEqual(ids("push"), ["ci:w.yml:a:push"])
        self.assertEqual(ids(["push", "merge_group"], key=True), ["ci:w.yml:a:merge_group", "ci:w.yml:a:push"])
        for bad in (None, [1], 4, {"${{x}}": 1}):
            self.assertEqual(ids(bad), ["ci:w.yml:a:unknown"])
        self.assertEqual(len(ids("push", {"n": list(range(64))})), 64)
        for bad in ({"n": list(range(65))}, {"n": []}, {"n": [[1]]}, {"n": [1], "include": []}, {"n": ["a b"]}, {}, [1],
                    {"a b": [1]}, {"n": [1], "exclude": []}):
            self.assertEqual(ids("push", bad), ["ci:w.yml:a:push"], bad)

    def test_unreadable_ci_is_a_gap(self) -> None:
        for part in (inventory.github_inventory("w.yml", None), inventory.github_inventory("w.yml", {"jobs": 1}),
                     inventory.gitlab_inventory(None)):
            self.assertEqual((part.rows, [g["code"] for g in part.gaps]), ([], ["workflow_unreadable"]))

    def test_gitlab_jobs(self) -> None:
        hidden = inventory._alias("job", "unit tests")
        rows, gaps = self.found(inventory.gitlab_inventory({
            "include": "PRIVATE", "stages": ["x"], "default": {"image": "PRIVATE"}, ".hidden": {"script": "PRIVATE"},
            "unit tests": {"script": ["PRIVATE"], "parallel": 2}, "lint": {"script": "PRIVATE", "allow_failure": True},
            "child": {"trigger": "PRIVATE", "rules": []}, "wide": {"script": "x", "parallel": {"matrix": []}}}))
        self.assertEqual(sorted(rows), sorted(["ci:gitlab:child:pipeline", "ci:gitlab:lint:pipeline",
                                               f"ci:gitlab:{hidden}[1/2]:pipeline", f"ci:gitlab:{hidden}[2/2]:pipeline",
                                               "ci:gitlab:wide:pipeline"]))
        free_text = rows[f"ci:gitlab:{hidden}[1/2]:pipeline"]
        self.assertEqual((free_text["shard"], free_text["job"]), ("1/2", "[withheld]"))
        self.assertIn("name_withheld", gaps[free_text["id"]])
        self.assertIs(rows["ci:gitlab:lint:pipeline"]["required"], False)
        self.assertEqual(gaps["ci:gitlab:lint:pipeline"], {"scope_unresolved"})
        self.assertEqual(gaps["ci:gitlab:child:pipeline"],
                         {"scope_unresolved", "condition_unresolved", "reusable_workflow", "required_unknown"})
        self.assertIn("matrix_unresolved", gaps["ci:gitlab:wide:pipeline"])
        self.assertEqual(gaps[None], {"external_include"})

    def test_harness_and_command_rows_are_valid_obligations(self) -> None:
        hooks = [{"name": "mypy", "command": "PRIVATE"}, {"name": "slow", "optional": True}, {"name": "/PRIVATE"}, 4]
        rows, gaps = self.found(inventory.harness_inventory(hooks))
        self.assertEqual({k: r["required"] for k, r in rows.items()},
                         {"harness:mypy": True, "harness:slow": False, (hidden := next(k for k in rows if "hook-" in k)): True})
        self.assertEqual(gaps, {hidden: {"name_withheld"}})
        commands, _ = self.found(inventory.command_inventory([("test", "PRIVATE"), ("test", "b"), ("lint", "c")]))
        self.assertEqual(sorted(k.rsplit("-", 1)[0] for k in commands), ["command:lint", "command:test", "command:test"])
        for raw in (*rows.values(), *commands.values()):
            found = records.read_obligation(raw, "x")
            self.assertEqual((found.problem, found.scope, found.level), (None, "handoff", "command"))


class TestCli(unittest.TestCase):
    def run_cli(self, *argv: str, stdin: bytes = b"") -> tuple[int, Any]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(cli.sys, "stdin", mock.Mock(buffer=io.BytesIO(stdin))):
            code = cli.main(argv)
        return code, json.loads(out.getvalue()) if "--json" in argv else out.getvalue()

    def test_every_example_reports_from_a_file_and_stdin_with_exit_zero(self) -> None:
        for name in NAMES:
            path = EXAMPLES / f"{name}.json"
            code, found = self.run_cli("report", str(path), "--json")
            self.assertEqual((code, found), (0, report(name)))
            self.assertEqual(self.run_cli("report", "-", "--json", stdin=path.read_bytes()), (0, found))
            text = self.run_cli("report", str(path))[1]
            self.assertIn(found["cause"], text)

    def test_unusable_input_is_one_safe_error_document(self) -> None:
        good = json.dumps(DOCS["normal"])
        bad = (b"", b"{", b"[]", b"\xff", good.replace('"change"', '"repository": "a/b", "change"', 1).encode(),
               b'{"a": NaN}', b'{"a": 1e999}', b"[" * 200000, good.replace('"schema_version": 1', '"schema_version": 9').encode(),
               b'{"PRIVATE": ')
        for data in bad:
            code, found = self.run_cli("report", "-", "--json", stdin=data)
            self.assertEqual((code, list(found), found["error"]["code"]), (2, ["error"], "invalid_input"))
            self.assertNotIn("PRIVATE", json.dumps(found))
        with mock.patch.object(cli, "MAX_INPUT_BYTES", 10):
            self.assertEqual(self.run_cli("report", "-", "--json", stdin=b" " * 11)[0], 2)
        for argv in (("report", "/nope/PRIVATE"), ("discover", "/nope/PRIVATE"), ("measure", "-"), ("measure", "/nope")):
            code, found = self.run_cli(*argv, "--json")
            self.assertEqual((code, found["error"]["code"]), (2, "invalid_input"))
            self.assertNotIn("PRIVATE", json.dumps(found))

    def test_deep_nesting_is_one_safe_error(self) -> None:
        def nested(depth: int, where: str) -> bytes:
            doc = example()
            holder = {"attempt": doc["proposed"]["attempts"][0], "policy": doc["policy"], "document": doc}[where]
            holder["extra"] = "DEEP"
            return json.dumps(doc).replace('"DEEP"', "[" * depth + "0" + "]" * depth).encode()
        for where in ("attempt", "policy", "document"):
            self.assertEqual(self.run_cli("report", "-", "--json", stdin=nested(2, where)), (0, report()))
            for depth in (records.MAX_DEPTH, 600, 100000):
                errors = io.StringIO()
                with contextlib.redirect_stderr(errors):
                    code, found = self.run_cli("report", "-", "--json", stdin=nested(depth, where))
                self.assertEqual((code, found["error"]["code"], errors.getvalue()), (2, "invalid_input", ""))

    def test_measure_reads_the_input_again_for_every_sample(self) -> None:
        path = str(EXAMPLES / "normal.json")
        with mock.patch.object(cli, "read_input", wraps=cli.read_input) as read, mock.patch.object(cli, "SAMPLES", 3):
            code, found = self.run_cli("measure", path, "--json")
        overhead = found["collection_overhead"]
        self.assertEqual((code, read.call_count, overhead["samples"]), (0, 4, 3))
        self.assertGreaterEqual(overhead["max_ms"], overhead["median_ms"])
        self.assertGreater(overhead["median_ms"], 0)
        self.assertEqual(overhead["workload"], {"input_bytes": Path(path).stat().st_size, "obligations": 2, "attempts": 2,
                                                "jobs": 4})
        text = self.run_cli("measure", path)[1]
        self.assertIn("median", text)
        self.assertIn("over 50 samples", text)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):  # not a public option
            self.run_cli("measure", path, "--samples", "3")

    def checkout(self, files: dict[str, str]) -> Path:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(_remove, root)
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        return root

    def discover(self, root: Path, *extra: str) -> tuple[list[str], set[str], Doc]:
        before = {p: p.stat().st_mtime_ns for p in root.rglob("*")}
        code, found = self.run_cli("discover", str(root), "--json", *extra)
        self.assertEqual((code, {p: p.stat().st_mtime_ns for p in root.rglob("*")}), (0, before))
        self.assertEqual((found["schema_version"], found["report_only"]), (1, True))
        return [r["id"] for r in found["inventory"]], {g["code"] for g in found["gaps"]}, found

    def test_discover_previews_without_writing_running_or_quoting(self) -> None:
        root = self.checkout({})
        self.assertEqual(self.discover(root)[:2], ([], {"no_checks_found"}))
        self.assertEqual(self.discover(root, "--command", "touch PRIVATE", "--command", " ")[0],
                         ["command:" + inventory._alias("command", "touch PRIVATE")])
        root = self.checkout({"package.json": '{"scripts": {"test": "touch PRIVATE", "build": "x"}}'})
        ids, _, found = self.discover(root)
        self.assertEqual([i.rsplit("-", 1)[0] for i in ids], ["command:build", "command:test"])
        self.assertNotIn("PRIVATE", json.dumps(found))
        self.assertIn(ids[1], self.run_cli("discover", str(root))[1])

    def test_discover_reads_ci_and_harness_through_bounded_confined_reads(self) -> None:
        workflow = "on: push\njobs:\n  unit:\n    steps: [{run: PRIVATE}]\n"
        files = {".github/workflows/a.yml": workflow, ".gitlab-ci.yml": "lint:\n  script: PRIVATE\n", "Makefile": "test:\n",
                 ".factonio/harness.json": json.dumps({"schema_version": 4, "hooks": [{"name": "mypy", "command": "x"}]})}
        root = self.checkout(files)
        (root / ".github/workflows/link.yml").symlink_to(root / ".github/workflows/a.yml")
        with mock.patch("factonio.harness.profiles._yaml_loader", lambda: _toy_yaml):
            ids, _, found = self.discover(root)
            self.assertEqual(ids, ["ci:a.yml:unit:push", "ci:gitlab:lint:pipeline", "harness:mypy"])
            self.assertNotIn("PRIVATE", json.dumps(found))
            with mock.patch.object(cli, "MAX_WORKFLOWS", 0):
                self.assertIn("workflow_scan_partial", self.discover(root)[1])
        with mock.patch("factonio.harness.profiles._yaml_loader", lambda: None):
            ids, gaps, _ = self.discover(root)
            self.assertEqual((ids, "workflow_unreadable" in gaps), (["harness:mypy"], True))
        (root / ".factonio/harness.json").write_text("{", encoding="utf-8")
        self.assertIn("harness_unreadable", self.discover(root)[1])


def _toy_yaml(text: str) -> Any:
    """The two literal documents above, so discovery is tested with or without a YAML package."""
    if text.startswith("on:"):
        return {"on": "push", "jobs": {"unit": {"steps": [{"run": "PRIVATE"}]}}}
    return {"lint": {"script": "PRIVATE"}}


def _remove(root: Path) -> None:
    shutil.rmtree(root, ignore_errors=True)


class TestReportOnly(unittest.TestCase):
    def test_nothing_but_the_cli_reads_the_evaluator(self) -> None:
        src = PLUGIN_ROOT / "src" / "factonio"
        users = set()
        for path in [*src.rglob("*.py"), *(PLUGIN_ROOT / "dashboard").rglob("*.py")]:
            text = path.read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(text)) if "economy" in text else ():
                if isinstance(node, ast.ImportFrom) and "economy" in f"{node.module} {[a.name for a in node.names]}":
                    users.add(path.name)
        self.assertEqual(users, {"economy.py", "commands_economy.py"})

    def test_the_core_calls_no_clock_environment_or_file(self) -> None:
        for module in (accounting, evidence, inventory, records):
            tree = ast.parse(Path(str(module.__file__)).read_text(encoding="utf-8"))
            names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
            self.assertLessEqual(names, {"dataclasses", "hashlib", "itertools", "json", "re"})
            calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
            self.assertFalse(calls & {"open", "eval", "exec", "__import__", "print", "input"})


if __name__ == "__main__":
    unittest.main()
