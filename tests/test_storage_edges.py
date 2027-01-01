"""What survives an interrupted write, an unreadable record or a missing assignment."""

from __future__ import annotations

import os
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from factonio import ledger
from factonio.config.config import list_repos
from factonio.entrypoints.agent_tools_verify_handoff import record_check
from factonio.foundation.git_cli import use_runner
from factonio.foundation.store_kanban import open_kanban_ro
from factonio.foundation.vocabulary import parse_iso
from factonio.ledger.cutoff import trail_rows
from factonio.metrics.history import metrics_history_payload
from factonio.metrics.kpi import measures
from factonio.repos import add_repo, restack_pr
from factonio.repos.specialist_gate import specialist_reviews
from factonio.runtime import otlp_sinks
from tests import test_land_gate_wiring as gate, test_stacked_prs as stack
from tests._env import isolated_hermes_home
from tests._gate_retry_fixtures import Glab
from tests._landing import landing
from tests._repo_fixtures import _git, _git_env, _no_plugin_scan, _set_repo_field, seed_check, seed_review
from tests.test_merge_method_and_ask_defaults import REPO, SHA, _register, _verify_card
from tests.test_otlp_export import _spans, _tick
from tests.test_switch_safety import _unpack


class TestRestackReceipts(unittest.TestCase):
    def setUp(self) -> None:
        home = self.enterContext(isolated_hermes_home(stores=True))
        self.enterContext(_git_env())
        self.fx = stack.StackFixture(home)
        self.main = self.fx.squash_merge_parent()

    def github(self, *, edit_rc: int = 0) -> dict:
        stack._register(self.fx.local)
        self.gh = stack._child_gh(self.fx)
        self.gh.edit_rc = edit_rc
        with patch("factonio.repos._run_gh", self.gh):
            return restack_pr(REPO, 7, parent_pr=5, workstream="acme-sample-t1")

    def test_rejected_push_leaves_the_old_head_and_settles_without_editing(self):
        _git(self.fx.origin, "config", "receive.denyNonFastForwards", "true")
        result = self.github()
        self.assertIn("git push --force-with-lease failed", result["error"])
        self.assertFalse(result["ok"] or result["pushed"])
        self.assertEqual(self.fx.origin_ref("feat/child"), self.fx.child_sha)
        self.assertEqual(self.gh.edits(), [])
        [(_, end)] = ledger.attempts(ledger.read("acme-sample-t1"), "restack")
        self.assertEqual(end.data["outcome"], "refused")

    def test_branch_moved_after_push_leaves_confirmation_pending(self):
        hook = self.fx.origin / "hooks/post-receive"
        hook.write_text("#!/bin/sh\ngit update-ref refs/heads/feat/child refs/heads/main\n")
        hook.chmod(0o700)
        result = self.github()
        self.assertEqual(self.fx.origin_ref("feat/child"), self.main)
        self.assertFalse(result["ok"] or result["verdict_continuous"])
        self.assertTrue(result["unconfirmed"] and result["reverify_required"])
        self.assertIn("Do not repeat the push", result["error"])
        self.assertEqual(self.gh.edits(), [])
        [request] = ledger.outstanding(ledger.read("acme-sample-t1"))
        self.assertEqual(request.data["kind"], "restack")

    def test_github_edit_failure_keeps_the_confirmed_push(self):
        result = self.github(edit_rc=1)
        self.assertEqual(result["error"], "gh pr edit --base main failed: edit failed")
        self.assertEqual((result["ok"], result["pushed"], result["retargeted"]), (False, True, False))
        [(_, end)] = ledger.attempts(ledger.read("acme-sample-t1"), "restack")
        self.assertEqual(end.data["new_head"], self.fx.origin_ref("feat/child"))
        self.assertNotEqual(end.data["new_head"], self.fx.child_sha)

    def test_gitlab_retarget_requires_readback_of_the_new_base(self):
        add_repo("https://gitlab.com/acme/sample", local_path=str(self.fx.local), clone=False, inspect_remote=False)
        glab = Glab(mr=dict(sha=self.fx.child_sha, source_branch="feat/child", target_branch="feat/parent"),
                    pipeline=dict(sha=self.fx.child_sha))

        def run(argv, **kwargs):
            if argv[:4] == ["glab", "api", "--method", "PUT"] and accept:
                glab.mr["target_branch"] = "main"
            return glab(argv, **kwargs)

        with use_runner(run):
            for accept in (False, True):
                with self.subTest(accept=accept):
                    glab.calls.clear()
                    result = restack_pr(REPO, 7, new_base="main", old_base_sha=self.fx.parent_tip, push=False)
                    self.assertEqual((result["ok"], result["retargeted"]), (accept, accept), result)
                    if not accept:
                        self.assertIn("retarget to main failed: glab api retarget readback", result["error"])
                    [put] = [c for c in glab.calls if "PUT" in c]
                    self.assertEqual(put[4:], ["projects/acme%2Fsample/merge_requests/7", "-f", "target_branch=main"])
        self.assertEqual(self.fx.origin_ref("feat/child"), self.fx.child_sha)


class TestReviewRecords(unittest.TestCase):
    def test_bad_forge_blocks_only_the_review_needing_a_countersignature(self):
        with isolated_hermes_home(stores=True) as home:
            self.assertEqual(specialist_reviews({}, {}, kanban_conn=None), {})
            _register(home)
            policy = gate.POLICY[:1]
            _set_repo_field("acme-sample", specialist_reviewers=policy)
            cards = gate._round(policy)
            gate._finish(cards["sdk"], "reject", "sdk")
            req = dict(repo=REPO, target={"pr_number": 21}, live_head=SHA, target_base="main")
            valid = specialist_reviews({"one": req}, list_repos(), kanban_conn=None)
            self.assertTrue(valid["one"]["countersignable"], valid)
            _set_repo_field("acme-sample", forge="unknown")
            batch = specialist_reviews({"one": req, "two": dict(req, repo="other/project")},
                                       list_repos(), kanban_conn=None)
            self.assertEqual(batch["one"]["state"], "blocked")
            self.assertIn("forge must be one of", batch["one"]["reason"])
            self.assertFalse(batch["one"]["countersignable"])
            self.assertEqual(batch["two"]["state"], "not_applicable")

    def test_missing_card_and_unassigned_worker_cannot_add_a_verdict(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with isolated_hermes_home(stores=True):
            card = _verify_card("code", "orphan")
            with connect_closing() as conn, _no_plugin_scan():
                kb.claim_task(conn, card)
                run = kb.get_task(conn, card).current_run_id
            self.assertIsNotNone(run)
            before = ledger.latest_id()
            with patch.dict(os.environ, HERMES_KANBAN_RUN_ID=str(run)):
                with self.assertRaisesRegex(ValueError, "Cannot identify the review's Workstream"):
                    record_check("t_missing", "code", {})
                with self.assertRaisesRegex(ValueError, "No recorded review delivered this check"):
                    record_check(card, "code", {})
            self.assertEqual(ledger.latest_id(), before)


class TestStorageFailures(unittest.TestCase):
    def test_strict_read_distinguishes_absence_from_an_invalid_parent(self):
        with isolated_hermes_home(fresh=True) as home:
            path = home / "board" / "kanban.db"
            self.assertIsNone(open_kanban_ro(path, strict=True))
            path.parent.touch()
            with self.assertRaisesRegex(sqlite3.OperationalError, "cannot stat .*kanban.db"):
                open_kanban_ro(path, strict=True)

    def test_ledger_disappearing_during_permission_check_is_not_empty_history(self):
        with isolated_hermes_home():
            ledger.append("work", lambda _: [ledger.New("note.recorded", "owner", {"text": "Keep me"})])
            path, access = ledger.ledger_path(), os.access

            def remove_after_access(entry, mode):
                allowed = access(entry, mode)
                if entry == path and allowed:
                    path.unlink()
                return allowed

            with patch.object(os, "access", remove_after_access), self.assertRaisesRegex(ledger.LedgerUnavailable, "missing"):
                ledger.read("work")
            self.assertFalse(path.exists())

    def test_switch_flags_failed_integrity_but_salvages_readable_decisions(self):
        with isolated_hermes_home(fresh=True) as home:
            _unpack(home, "6-wait.zip")
            path = ledger.ledger_path().with_name("trail.db")
            status, rows = trail_rows(path)
            self.assertEqual(status, "read")
            self.assertTrue(rows)
            with closing(sqlite3.connect(path)) as db, db:
                # A constraint failure elsewhere in the file leaves the decisions themselves intact.
                db.execute("CREATE TABLE counters (n INTEGER CHECK(n >= 0))")
                db.execute("PRAGMA ignore_check_constraints=ON")
                db.execute("INSERT INTO counters VALUES (-1)")
            self.assertEqual(trail_rows(path), ("damaged", rows))

    def test_failure_to_open_the_private_copy_is_not_trail_damage(self):
        with isolated_hermes_home(fresh=True) as home:
            _unpack(home, "6-wait.zip")
            path = ledger.ledger_path().with_name("trail.db")
            error = sqlite3.OperationalError("unable to open database file")
            error.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN
            with patch.object(sqlite3, "connect", side_effect=error), self.assertRaises(sqlite3.OperationalError) as caught:
                trail_rows(path)
            self.assertIs(caught.exception, error)
            self.assertEqual(trail_rows(path)[0], "read")

    def test_trace_torn_at_an_inner_object_is_replaced_once(self):
        with isolated_hermes_home() as home:
            path = home / "trace.jsonl"
            _tick(home, path)
            first = path.read_bytes()
            with path.open("ab") as out:
                out.write(b'{"resourceSpans":[{"resource":{}}')
            _tick(home, path)
            otlp_sinks.drain()
            self.assertTrue(path.read_bytes().startswith(first))
            lines = path.read_text().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertNotEqual(_spans(lines[0])[0]["spanId"], _spans(lines[1])[0]["spanId"])

    def test_trace_sink_preserves_unrelated_json_and_does_not_acknowledge(self):
        with isolated_hermes_home() as home:
            path = home / "trace.jsonl"
            other = b'{"keep":true}'
            path.write_bytes(other)
            _tick(home, path)
            self.assertEqual(path.read_bytes(), other)
            path.unlink()
            otlp_sinks.drain()
            self.assertEqual(len(_spans(path.read_text())), 1)


class TestHistoricalCounts(unittest.TestCase):
    def incomplete_receipt(self, kind: str) -> None:
        # The event envelope is intact, but the action's completion lost its result.
        ledger.append("broken", lambda _: [
            ledger.New("action.requested", "orchestrator", {"kind": kind}),
            ledger.New("action.settled", "system", {"outcome": "done"}, cause=ledger.PREVIOUS),
        ])

    def test_incomplete_landing_makes_the_total_unknown_without_hiding_a_known_landing(self):
        with isolated_hermes_home():
            good = landing(workstream="shipped", repo_slug="acme-sample", evidence={"change_id": 7})
            self.incomplete_receipt("land")
            result = metrics_history_payload()
            self.assertEqual(result["unreadable_workstreams"], ["broken"])
            self.assertIsNone(result["summary"]["total"])
            self.assertEqual([p["id"] for p in result["snapshots"]], [good["id"]])

    def test_unmeasurable_plan_between_landings_leaves_the_earlier_point_intact(self):
        with isolated_hermes_home():
            landing(workstream="shipped", repo_slug="acme-sample", evidence={"change_id": 7})
            [before] = metrics_history_payload()["snapshots"]
            self.assertIsNotNone(before["trail_decisions_total"])
            self.incomplete_receipt("plan")
            later = landing(workstream="shipped", repo_slug="acme-sample", evidence={"change_id": 8})
            result = metrics_history_payload()
            self.assertEqual(result["unreadable_workstreams"], ["broken"])
            first, second = result["snapshots"]
            self.assertEqual(first, before)
            self.assertEqual(second["id"], later["id"])
            self.assertIsNone(second["trail_decisions_total"])

    def test_old_mechanical_pass_stays_out_but_later_code_vote_counts(self):
        with isolated_hermes_home():
            with patch("factonio.ledger.store.now_iso", return_value="2026-01-01T00:00:00.000000Z"):
                seed_review("work", {"code": "t_code"}, repository=REPO, head=SHA, change=7,
                            mechanical_checks_receipt={"ran": True, "ok": True, "hooks_ok": True})
            with patch("factonio.ledger.store.now_iso", return_value="2026-01-02T00:00:00.000000Z"):
                seed_check("work", "t_code", "pass")
            events = ledger.read("work")
            self.assertEqual(measures(events)["mechanical_only"], 1)
            recent = measures(events, cutoff=parse_iso(events[-1].at).timestamp())
            self.assertEqual((recent["mechanical_only"], recent["behavior_pass"], recent["code_pass"]), (0, 0, 1))
