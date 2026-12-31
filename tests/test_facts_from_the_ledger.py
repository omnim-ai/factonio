"""Decisions move to the ledger and never back. Written by the reviewer.

A module that decides something may not start to read facts out of a Card's text or a run's report, or write another row that only the
old Trail keeps. Each number below may only go down. A number that is too high fails as well, so that what a change gained is kept.
All of them are gone when Builds, reviews and the remaining Cards are events.

It counts uses of the readers named here. Text that a module takes apart by itself is not seen: that is for the review of a change.
Screens, metrics, summaries and the Trail itself only show things. They move afterwards and are not counted.
"""

from __future__ import annotations

import ast
import unittest

from tests import test_architecture_invariants as arch

SHOWS_ONLY = ("projections", "metrics", "summaries", "trail", "evals")
CARD_TEXT = frozenset({
    "card_header_block", "header_stamp", "header_once", "header_stamps", "classify_phase", "parse_arena_tag", "parse_workstream_mode",
    "parse_unit_slug", "parse_panel_tag", "parse_specialist_stamp", "parse_prior_findings_stamp", "parse_prior_sources_stamp",
    "parse_prior_sources", "parse_retry_decision_stamp", "parse_amendment_stamp", "parse_amendment_reason", "parse_promise_digest",
    "amendment_stamps", "stamped_delivery_work", "parse_repeated_blockers", "parse_mandatory_findings", "stamped_for", "stamped_parent",
    "stamped_version", "declared_outputs", "define_card_from_row"})
RUN_RESULTS = frozenset({
    "load_runs_by_task", "explicit_verify_verdict", "newest_verdict_run", "card_verdict", "local_target_from_metadata", "has_pr_metadata",
    "task_budgeted_runs", "task_run_count", "run_spends_retry", "stamped_run_seen"})
OLD_RECORD = frozenset({"record_transition"})
READERS = CARD_TEXT | RUN_RESULTS | OLD_RECORD

# Module: how often it uses a reader. Only ever lower a number or remove a line.
LEFT: dict[str, int] = {
    "arena.arena": 2,
    "dashboard.evidence_drafter": 1,
    "entrypoints.agent_tools_intervention": 1,
    "entrypoints.agent_tools_verify_handoff": 3,
    "foundation.store_kanban": 3,
    "harness.audit": 1,
    "harness.prove_parts.bootstrap_steps": 3,
    "orchestrator.build": 3,
    "orchestrator.common": 1,
    "orchestrator.define_guardrails": 1,
    "orchestrator.design": 2,
    "orchestrator.guards": 1,
    "orchestrator.handoffs": 3,
    "orchestrator.panel": 1,
    "orchestrator.pause": 1,
    "orchestrator.pause_resume": 4,
    "orchestrator.plan_design": 4,
    "orchestrator.repair_questions": 2,
    "orchestrator.retry_limit": 2,
    "orchestrator.review_questions": 2,
    "orchestrator.specialists": 2,
    "orchestrator.start": 1,
    "orchestrator.verify_identity": 5,
    "orchestrator.verify_prior": 3,
    "repos.build_records": 2,
    "repos.close_archive": 2,
    "repos.issues": 2,
    "repos.land_evidence": 4,
    "repos.pause_gate": 1,
    "repos.pr_gate": 1,
    "repos.publish_verify": 6,
    "repos.rebase_provenance": 1,
    "repos.registry": 1,
    "repos.restack": 1,
    "repos.round_scope": 4,
    "repos.specialist_gate": 5,
    "repos.specialist_results": 1,
    "repos.worktree_hooks": 1,
    "runtime.otlp_sinks": 5,
    "runtime.summary_hooks": 4,
    "runtime.watchdog": 3,
    "verification.define_outputs": 9,
    "verification.findings_ledger": 12,
    "verification.panel": 28,
    "verification.panel_parts.refs": 3,
    "verification.panel_parts.stamps": 4,
    "verification.pause": 3,
    "verification.promise_wait": 1,
    "verification.retry_assessment": 21,
    "verification.retry_charges": 4,
    "verification.review_correction": 19,
    "verification.specialist_rerun": 1,
}


def uses(source: str) -> int:
    """How often the code uses a reader: called, or passed on. Importing or defining one is not a use."""
    names = (node.id if isinstance(node, ast.Name) else node.attr for node in ast.walk(ast.parse(source))
             if isinstance(node, (ast.Name, ast.Attribute)))
    return sum(name.lstrip("_") in READERS for name in names)


class TestFactsComeFromTheLedger(unittest.TestCase):
    maxDiff = None

    def test_no_decision_reads_more_from_cards_or_reports_than_before(self) -> None:
        found = {mod: n for mod in arch.MODULES if mod.split(".")[0] not in SHOWS_ONLY and (n := uses(arch._source(mod)))}
        self.assertEqual({m: (n, LEFT.get(m, 0)) for m, n in found.items() if n > LEFT.get(m, 0)}, {},
                         "as (now, before): decide from the ledger instead")
        self.assertEqual({m: (found.get(m, 0), n) for m, n in LEFT.items() if found.get(m, 0) < n}, {},
                         "as (now, before): fewer than before, so lower the number or remove the line")

    def test_every_reader_named_here_still_exists(self) -> None:
        defined = {node.name.lstrip("_") for mod in arch.MODULES for node in ast.walk(ast.parse(arch._source(mod)))
                   if isinstance(node, ast.FunctionDef)}
        self.assertEqual(READERS - defined, set(), "it is gone: remove its name")

    def test_the_count_sees_a_call_an_alias_and_a_function_passed_on(self) -> None:
        self.assertEqual(uses("from x import classify_phase\n"), 0)
        self.assertEqual(uses("def classify_phase(task): ...\n"), 0)
        self.assertEqual(uses("phase = classify_phase(task)\n"), 1)
        self.assertEqual(uses("phase = stamps.classify_phase(task)\nrun(_classify_phase, key=card_verdict)\n"), 3)


if __name__ == "__main__":
    unittest.main()
