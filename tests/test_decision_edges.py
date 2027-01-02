"""What survives changed terms, a repeated stop and an unreadable board."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from factonio import ledger
from factonio.entrypoints.agent_tools_intervention import tool_request_intervention
from factonio.foundation.run_files import DOCUMENT_MAX_BYTES
from factonio.foundation.store_kanban import CardStateUnknown
from factonio.foundation.vocabulary import StateUnknown
from factonio.ledger import checks
from factonio.ledger.questions import questions
from factonio.orchestrator import actions, command_questions, decisions, repair_questions, specialist_rerun
from factonio.orchestrator.cutoff import preview
from factonio.orchestrator.handoffs import handoff_question
from factonio.orchestrator.plan_design import current_design, record_design
from factonio.verification.decision_host import Caller
from factonio.verification.plan_review import PlanRefused, PlanUnavailable
from tests import test_specialist_rerun as reruns
from tests._env import isolated_hermes_home
from tests._harness_fixtures import HAND_VERIFY_MD, _commit_all, _git, _write
from tests._promise_world import _host
from tests._publication import publication
from tests._repo_fixtures import _cli, _get_task, _register, _set_repo_field, _task_count, seed_mode
from tests.test_guarded_resume import REQUEST
from tests.test_plan_review import WS, _owner
from tests.test_switch import SwitchCase


def claim(card: str) -> int:
    return _host(lambda kb, db: kb.claim_task(db, card).current_run_id)


def question(identity: str) -> dict[str, Any]:
    view = decisions.read_question(identity)
    assert view is not None, identity
    return view


@contextlib.contextmanager
def unreadable_runs(after: int = 0):
    """Have SQLite deny one read of the board's run results, leaving earlier snapshots intact."""
    connect = sqlite3.connect

    def authorize(action, table, column, *_):
        nonlocal after
        if (action, table, column) == (sqlite3.SQLITE_READ, "task_runs", "metadata"):
            after -= 1
            if after == -1:
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def open_db(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_authorizer(authorize)
        return conn

    with patch.object(sqlite3, "connect", open_db):
        yield
    assert after < 0, "the board never reached the interrupted read"


class TestQuestions(unittest.TestCase):
    def land(self, number: int) -> str:
        terms = dict(kind="land", slug="acme-svc", repo="acme/svc", workstream="repo:acme-svc", surface="cli",
                     change_id=number, head=f"{number:040x}", branch=f"fix-{number}", base="main", host="github.com",
                     target="github.com/acme/svc", base_sha="b" * 40, fetch=None, card_id=None,
                     source="acme/svc", method="squash", delete_branch=False, allow_stacked_merge=False,
                     allow_patch_continuity=False, initial={"authorization": {"checks": [], "verify_state": "pass"}})
        return decisions.ask("repo:acme-svc", "land", terms, None)["question_id"]

    def test_another_change_does_not_replace_a_landing_question(self):
        with isolated_hermes_home(stores=True) as home:
            _register(home)
            first, second = self.land(11), self.land(12)
            self.assertNotEqual(first, second)
            for number, identity in ((11, first), (12, second)):
                view = question(identity)
                self.assertEqual(view["state"], "open")
                self.assertIn(f"Land #{number} onto branch main", view["question"])

    def test_repeated_stop_is_silent_and_new_commands_replace_only_the_old_commands(self):
        with isolated_hermes_home(stores=True) as home:
            repo = _register(home, git_repo=True)
            landing = self.land(13)
            _git(repo, "checkout", "-qb", "feature")

            def stop(command):
                _write(repo, ".factonio/verify.md", HAND_VERIFY_MD.replace("## Doctor\n```bash\ntrue", f"## Doctor\n```bash\n{command}"))
                head = _commit_all(repo, command)
                receipt = dict(repo="acme/svc", branch="feature", head_sha=head, status="fail", owner_check="commands")
                run = checks.record(WS, receipt, slug="acme-svc", card="t_build", why="Approval needed.")
                command_questions.stopped(checks.summary(run))
                return run

            run = stop("echo first")
            before = ledger.read("repo:acme-svc")
            command_questions.stopped(checks.summary(run))
            self.assertEqual(ledger.read("repo:acme-svc"), before)
            stop("echo second")
            history = questions(ledger.read("repo:acme-svc"))
            self.assertEqual(history[landing].view()["state"], "open")
            old, new = [q.view() for q in history.values() if q.asked.data["kind"] == "commands"]
            self.assertEqual((old["state"], new["state"]), ("withdrawn", "open"))
            self.assertIn("echo first", old["why"])
            self.assertIn("echo second", new["why"])
            self.assertNotIn("echo first", new["why"])

    def test_question_with_a_mismatched_fingerprint_is_not_open(self):
        with isolated_hermes_home(stores=True) as home:
            _register(home)
            self.land(14)
            stream = "repo:acme-svc"
            [original] = questions(ledger.read(stream)).values()
            damaged = dict(original.asked.data, why="Different terms.")
            [asked] = ledger.append(stream, lambda _: [ledger.New("decision.asked", "orchestrator", damaged)])
            self.assertEqual(question(asked.id)["state"], "changed")
            self.assertEqual(question(original.asked.id)["state"], "open")

    def test_worker_answer_receipt_distinguishes_recorded_from_resumed(self):
        with _owner() as fx:
            card = fx.start()
            run = claim(card)
            with patch.dict(os.environ, HERMES_KANBAN_TASK=card, HERMES_KANBAN_RUN_ID=str(run)):
                self.assertTrue(tool_request_intervention(REQUEST)["ok"])
            self.assertTrue(_host(lambda kb, db: kb.block_task(db, card, reason=REQUEST["headline"],
                                                               kind="needs_input", expected_run_id=run)))
            handoff_question(task_id=card)
            [q] = questions(ledger.read(WS)).values()
            self.assertEqual(fx.run("pause", WS, "--json")[0], 0)
            decisions.decide(WS, q.asked.id, "one", "", q.asked.data["digest"], Caller("desktop", False, (), True))
            saved = question(q.asked.id)
            self.assertEqual((saved["state"], saved["option"], saved["card_id"]), ("answered", "one", card))
            self.assertIn("The Card is waiting.", saved["delivery"])
            self.assertEqual(_get_task(card).status, "blocked")
            self.assertEqual(_host(lambda kb, db: kb.list_comments(db, card)), [])
            self.assertEqual(_cli(owner=True)("resume", WS, "--json")[0], 0)
            [release] = [e for e in ledger.outstanding(ledger.read(WS)) if e.data["kind"] == "worker_question"]
            actions.run(release)
            self.assertEqual(_get_task(card).status, "ready")
            [comment] = _host(lambda kb, db: kb.list_comments(db, card))
            self.assertIn("Owner's answer: 1x only", comment.body)
            self.assertIn("The Card resumed.", question(q.asked.id)["delivery"])


class TestSwitchBack(SwitchCase):
    def test_publication_replaces_only_its_branch_in_the_list_of_waits(self):
        w = self.old()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        ledger.append(WS, lambda _: [ledger.New("attempt.reported", "worker", dict(unit=u, branch=u, head=h * 40))
                                     for u, h in (("api", "a"), ("ui", "b"))])
        publication(workstream=WS, repo_slug=w.slug, evidence=dict(branch="api", change_id=57, head_sha="a" * 40))
        waits = preview("switch-back")["waiting"]
        self.assertCountEqual([(r["reason"], r["pr"]) for r in waits if r["workstream"] == WS],
                              [("published", 57), ("build", None)])


class TestRevisions(unittest.TestCase):
    def test_linked_directory_and_oversized_document_block_design_handoff(self):
        with _owner() as fx:
            fx.defined(has_ui=True)
            made = fx.tool("factonio_spawn_design", title="Ledger screen")
            card, folder = made["task_id"], Path(made["design_dir"])
            run = claim(card)
            before = ledger.read(WS)
            doc = folder / "DESIGN.md"
            doc.write_text("# Screen\n")
            link = folder / "linked"
            link.symlink_to(fx.repo, target_is_directory=True)
            with self.assertRaisesRegex(PlanUnavailable, "linked Design directory"):
                record_design(card, run)
            link.unlink()
            doc.write_bytes(b"x" * (DOCUMENT_MAX_BYTES + 1))
            with self.assertRaisesRegex(PlanRefused, r"DESIGN\.md is larger than 1 MB\. Make it smaller"):
                record_design(card, run)
            self.assertEqual(ledger.read(WS), before)
            doc.write_text("# Revised screen\n")
            record_design(card, run)
            design = current_design(WS, "acme-svc")
            assert design is not None
            self.assertEqual((design["card_id"], design["names"]), (card, ["DESIGN.md"]))

    def test_design_no_longer_up_for_approval_is_not_revised_on_resume(self):
        with _owner() as fx:
            fx.defined(has_ui=True)
            design = fx.designed()
            self.assertEqual(fx.run("pause", WS, "--json")[0], 0)
            fx.decide_design(design, "change_design")
            [request] = [e for e in ledger.outstanding(ledger.read(WS)) if e.data["kind"] == "design"]
            _set_repo_field("acme-svc", design_approval="auto")
            self.assertEqual(_cli(owner=True)("resume", WS, "--json")[0], 0)
            count = _task_count()
            actions.run(request)
            [(_, end)] = ledger.attempts(ledger.read(WS), "design")
            assert end is not None
            self.assertEqual((end.data["outcome"], end.data["result"]["error"]), ("refused", "The Design changed."))
            self.assertEqual(_task_count(), count)

    def return_plan(self, fx):
        fx.policy("ask")
        card = fx.start()
        fx.write(approach="Follow migration.md before switching.")
        fx.complete(card)
        self.assertEqual(fx.run("pause", WS, "--json")[0], 0)
        self.assertEqual(fx.request()["delivery"], "unconfirmed")
        self.assertEqual(_cli(owner=True)("resume", WS, "--json")[0], 0)
        return fx.owed()

    def test_an_unreadable_board_at_closure_or_before_creation_keeps_one_revision_due(self):
        with _owner() as fx:
            request = self.return_plan(fx)
            for snapshots in (0, 1):
                with self.subTest(read=snapshots), unreadable_runs(after=snapshots):
                    actions.run(request)
                    self.assertEqual(fx.revisions(), [])
                    self.assertEqual(fx.owed(), request)
            actions.run(request)
            actions.run(request)
            [(_, body)] = fx.revisions()
            self.assertIn("Add a rollback step.", body)

    def test_plan_no_longer_safe_to_share_is_not_sent_back_to_define(self):
        with _owner() as fx:
            request = self.return_plan(fx)
            (fx.dir / "holdout" / "migration.md").write_text("Private steps.\n")
            actions.run(request)
            [(_, end)] = ledger.attempts(ledger.read(WS), "plan")
            assert end is not None
            self.assertEqual((end.data["outcome"], end.data["result"]["error"]), ("refused", "The plan changed."))
            self.assertEqual(fx.revisions(), [])


class TestRepairAndRerun(unittest.TestCase):
    def test_unreadable_board_is_not_evidence_that_a_promise_changed(self):
        with _owner() as fx:
            card = fx.start()
            with unreadable_runs(), self.assertRaisesRegex(StateUnknown, "Cannot verify the terms right now") as caught:
                repair_questions.read_facts(WS, "promise_change", card, None)
            self.assertIn("Cannot read the board", str(caught.exception.__cause__))

    def test_an_amendment_receipt_without_the_original_plan_cannot_offer_a_promise(self):
        with isolated_hermes_home(stores=True) as home:
            _register(home)
            seed_mode(WS, "feature", "t_define", "acme/svc")
            # Incomplete history: an amendment was delivered but there is no prior submission.
            ledger.append(WS, lambda _: [
                ledger.New("action.requested", "orchestrator", dict(kind="amendment", reason="scenario_fix", unit="api")),
                ledger.New("action.settled", "system", dict(outcome="done", result={"card_id": "t_amend"}), cause=ledger.PREVIOUS),
            ])
            with self.assertRaisesRegex(repair_questions.Changed, "The original promise is unavailable"):
                repair_questions.read_facts(WS, "promise_change", "t_amend", "api")
            self.assertEqual(questions(ledger.read(WS)), {})

    def test_rerun_needs_a_readable_board_and_its_own_workstream(self):
        with reruns.fixture() as fx:
            fx.settle()
            seed_mode("other", "feature", "t_define", "acme/svc")
            before = _task_count(), ledger.read(reruns.WS), ledger.read("other")
            with self.assertRaisesRegex(ValueError, "Workstream other has no Verification"):
                specialist_rerun.rerun_specialist(fx.request(workstream="other"), actor="cli")
            with unreadable_runs(), self.assertRaisesRegex(CardStateUnknown, "kanban.db is unreadable"):
                specialist_rerun.rerun_specialist(fx.request(), actor="cli")
            self.assertEqual((_task_count(), ledger.read(reruns.WS), ledger.read("other")), before)
            admitted = specialist_rerun.rerun_specialist(fx.request(), actor="cli")
            self.assertEqual((admitted["attempt"], admitted["retries"]), (2, 1))
