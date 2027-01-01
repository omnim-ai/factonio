"""A check can arrive after another review has taken over. Its assignment and result remain history."""

from __future__ import annotations

import unittest

from factonio import ledger
from factonio.verification.review_record import reviews
from tests._promise_world import REVIEWERS, Work, finding, world


class TestReviewHistory(unittest.TestCase):
    def built(self) -> Work:
        w = self.enterContext(world())
        job = w.start(mode="feature")
        self.assertTrue(job.define(units=("value",))["ok"])
        self.assertTrue(job.spawn_build(unit="value")["ok"])
        self.assertTrue(job.build(3)["ok"])
        return job

    def test_old_reviewer_can_finish_after_the_next_build_without_charging_it_or_replacing_the_pass(self) -> None:
        job = self.built()
        code, behavior = REVIEWERS
        self.assertTrue(job.verify(unit="value")["ok"])
        old = job.ready(code)
        job.w.claim(old.id)
        report = job.result(old, code, "reject", [finding(code, "Wrong value on the previous commit")])
        self.assertTrue(job.report(behavior)["ok"])
        self.assertIn(old.id, job.spawn_build(unit="value")["error"])

        # A new commit can be reviewed on the same Build while the old worker is still running.
        job.head = job.advance(2)
        self.assertTrue(job.verify(unit="value", impl_card_id=job.cards("build")[0].id)["ok"])
        for role in REVIEWERS:
            card = job.ready(role)
            self.assertTrue(job.w.work(card.id, metadata=job.result(card, role))["ok"])
        self.assertTrue(job.spawn_build("Another", "Change something else.", unit="value")["ok"])
        before = ledger.read(job.id)
        starts = [e for e in before if e.type == "attempt.started"]
        self.assertEqual([e.data["charge"] for e in starts], [0, 0])
        governing = reviews(before)["value"][-1]
        self.assertTrue(governing.passed)

        self.assertTrue(job.w.work(old.id, metadata=report)["ok"])
        job.w.tick()
        after = ledger.read(job.id)
        self.assertEqual([e for e in after if e.type == "attempt.started"], starts)
        first, current = reviews(after)["value"]
        self.assertEqual(current, governing)
        check, = [c for c in first.checks if c.card == old.id]
        self.assertTrue(check.late)
        self.assertEqual(check.verdict, "reject")
        self.assertFalse(any(e.type == "decision.asked" for e in after[len(before):]))
        shown, = [c for u in job.shown()["units"] for r in u["rounds"] for c in r["cards"] if c["id"] == old.id]
        self.assertEqual((shown["title"], shown["verdict"]), ("Code Check (late)", "reject"))
        status, trail = job.w.api("GET", f"/v2/trail?workstream={job.id}")
        self.assertEqual(status, 200)
        row, = [r for r in trail["items"] if r["code"] == "check.reported" and r["card_id"] == old.id]
        self.assertEqual((row["result"], row["evidence"]["late"]), ("reject", True))

        # Nor does it charge the Build after that one.
        self.assertTrue(job.build(2, files={"more.py": "MORE = 1\n"})["ok"])
        job.review(unit="value")
        self.assertTrue(job.spawn_build("A third", "Change one more thing.", unit="value")["ok"])
        self.assertEqual([e.data["charge"] for e in ledger.read(job.id) if e.type == "attempt.started"], [0, 0, 0])

    def test_an_edited_report_and_a_missing_card_do_not_change_either_the_screen_or_figures(self) -> None:
        from unittest.mock import patch
        from factonio import metrics
        from factonio.runtime import summary_hooks
        from factonio.runtime.otlp_sinks import export_workstreams
        from tests.test_trace_record import spans
        from tests.test_build_record import change_the_report
        from tests.test_plan_record import tamper

        job = self.built()
        job.review(code="reject", unit="value")
        code = job.last(REVIEWERS[0]).id
        change_the_report(code, verdict="pass")
        db = metrics.default_kanban_db_path()
        with patch.object(summary_hooks, "_summary_enabled_anywhere", return_value=True), \
                patch.object(summary_hooks, "enqueue_best_effort") as queue:
            summary_hooks.on_task_completed(task_id=code, assignee=metrics.WORKER_PROFILE, summary="pass")
            self.assertEqual(queue.call_args.args[2]["verdict"], "reject")
            self.assertNotIn("pass", queue.call_args.args[2]["summary"])
        [trace] = export_workstreams(job.id)
        self.assertEqual([s["said"]["factonio.result"] for s in spans([trace.line])
                          if s["said"].get("factonio.card_id") == code], ["reject"])
        for deleted in (False, True):
            if deleted:
                tamper(code, "deleted")
            self.assertEqual(job.verdict_shown(REVIEWERS[0]), "reject")
            votes = metrics.compute_metrics(db, workstream=job.id)["verification"]
            self.assertEqual((votes["code"]["reject"], votes["code"]["pass"], votes["behavior"]["pass"]), (1, 0, 1))
            self.assertEqual(metrics.status_counts(db)["rejected"], 1)

    def test_accepting_a_rejection_keeps_the_reviewed_base_on_the_publish_action(self) -> None:
        w = self.enterContext(world(hosted=True))
        job = w.start()
        self.assertTrue(job.build()["ok"])
        job.review(code="reject")
        self.assertTrue(job.accept()["ok"])
        w.tick()
        unit, = job.shown()["units"]
        self.assertEqual(unit["state"], "countersigned")
        publish, = [a for a in unit["actions"] if a["kind"] == "publish_change"]
        self.assertEqual(publish["pins"]["base_branch"], "main")
        self.assertEqual(job.verdict_shown(REVIEWERS[0]), "reject")

    def test_panel_diversity_uses_assignments_not_model_names_a_worker_puts_in_its_report(self) -> None:
        job = self.built()
        models = ["openai/gpt-5", "anthropic/claude-opus-4-6"]
        self.assertTrue(job.verify(unit="value", rigor="high", panel_models=models)["ok"])
        for role in REVIEWERS:
            for card in job.cards(role, "ready"):
                result = job.result(card, role, vendor="openai", model="same-model")
                self.assertTrue(job.w.work(card.id, metadata=result)["ok"])
        reported = [e.data for e in ledger.read(job.id) if e.type == "check.reported" and e.data["lane"] == "code"]
        self.assertCountEqual([f"{c['vendor']}/{c['model']}" for c in reported], models)
        panel = job.shown()["units"][0]["panel"]
        self.assertEqual((panel["consensus"], panel["decided_lanes"]), ("pass", 3))
        self.assertCountEqual([c["vendor"] for c in panel["lanes"] if c["phase"] == "verify-code"], ["openai", "anthropic"])
