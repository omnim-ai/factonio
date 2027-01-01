"""What can still change between asking to deliver, sending and reading back."""

from __future__ import annotations

import unittest
from dataclasses import replace
from typing import Any, Callable
from unittest.mock import patch

from factonio import ledger, repos
from factonio.adapters.forges import GitLabForgeAdapter, LocalForgeAdapter
from factonio.foundation.ports import ChangeMerge, ChangeState, LandResult
from factonio.orchestrator.pause_actions import pause_workstream
from factonio.repos.publish_verify import verify_state_refusal
from tests._env import isolated_hermes_home
from tests._repo_fixtures import (
    PublishFixture, PublishGh, Repo, _commit, _git, _git_env, _set_repo_field,
    seed_local_verification, seed_move, seed_review,
)
from tests._review import specialist_round
from tests.test_land_gate_wiring import POLICY, _finish
from tests.test_local_and_ghes_repos import _local_git
from tests.test_v2_trail_ledger import _unlocked

REPO, SLUG, BRANCH, WS = "acme/sample", "acme-sample", "feat/x", "t-pub"


class TestAdmission(unittest.TestCase):
    def test_agent_needs_registration_and_a_readable_board_lock(self) -> None:
        with isolated_hermes_home(stores=True) as home, patch("factonio.repos._run_gh") as gh:
            missing = repos.land_change(REPO, 7, agent=True)
            self.assertTrue(missing["refused"])
            self.assertEqual(missing["error"], "Repository is not registered.")
            (home / "kanban.db.factonio-spawn.lock").mkdir()
            blocked = repos.land_change(REPO, 7)
            self.assertEqual((blocked["refused"], blocked["blocked_by"]), (True, "state_unknown"))
            self.assertIn("Cannot lock the board", blocked["error"])
            gh.assert_not_called()
            self.assertFalse(ledger.histories("action.requested"))

    def test_local_landing_needs_the_exact_head_and_a_readable_target(self) -> None:
        with isolated_hermes_home(stores=True) as home, _git_env():
            app = _local_git(home, branch="main")
            repos.add_repo("local/app", local_path=str(app))
            _git(app, "checkout", "-qb", BRANCH)
            head = _commit(app, {"feature": "ready"}, "feature")
            seed_local_verification("local/app", BRANCH, head)
            for opts, reason in (({}, "expected_head_sha is required"),
                                 (dict(expected_head_sha=head, allow_patch_continuity=True), "re-verify the live head")):
                result = repos.land_change("local/app", BRANCH, workstream=WS, **opts)
                self.assertTrue(result["refused"])
                self.assertIn(reason, result["error"])

            inspect = LocalForgeAdapter.inspect_change

            def lose_target(*args: Any, **kw: Any) -> ChangeState:
                state = inspect(*args, **kw)
                _git(app, "branch", "-D", "main")
                return state

            with patch.object(LocalForgeAdapter, "inspect_change", lose_target), patch.object(LocalForgeAdapter, "land_change") as send:
                result = repos.land_change("local/app", BRANCH, expected_head_sha=head, workstream=WS)
            self.assertEqual((result["refused"], result["blocked_by"]), (True, "state_unknown"))
            self.assertIn("Cannot check the landing now", result["error"])
            send.assert_not_called()


class TestGitLab(unittest.TestCase):
    def setUp(self) -> None:
        home = self.enterContext(isolated_hermes_home(stores=True))
        self.enterContext(_git_env())
        fx = Repo(home)
        repos.add_repo(f"https://gitlab.com/{REPO}", local_path=str(fx.local), clone=False, inspect_remote=False)
        self.head = fx.head
        seed_review(WS, {"code": "t_code", "behavior": "t_behavior"}, repository=REPO, change=7, head=self.head,
                    verdicts={"code": "pass", "behavior": "pass"})
        self.open = ChangeState(forge="gitlab", change_id=7, state="open", head_sha=self.head, head_branch=BRANCH,
                                base_branch="main", mergeable=True, approved=True, is_cross_repository=False)
        self.read = ChangeMerge(7, "open", BRANCH, "main", self.head)
        self.gate = self.enterContext(patch.object(GitLabForgeAdapter, "inspect_change", return_value=self.open))
        self.confirm = self.enterContext(patch.object(GitLabForgeAdapter, "inspect_landing"))
        self.enterContext(patch.object(GitLabForgeAdapter, "list_open_changes", return_value=[]))
        self.send = self.enterContext(patch.object(GitLabForgeAdapter, "land_change"))

    def land(self) -> dict[str, Any]:
        return repos.land_change(REPO, 7, workstream=WS, expected_head_sha=self.head, method="merge", delete_branch=False)

    def pending(self) -> repos.Landing:
        # Admission succeeded but the first look failed before anything was sent.
        self.gate.side_effect = [self.open, OSError("offline")]
        waiting = self.land()
        self.assertFalse(waiting["merged"] or waiting["refused"], waiting)
        self.gate.side_effect = None
        self.send.assert_not_called()
        events = ledger.read(WS)
        [request] = ledger.outstanding(events)
        return repos.Landing(request, events)

    def test_paused_source_owner_found_only_after_reading_the_merge_request(self) -> None:
        seed_local_verification(REPO, BRANCH, self.head, workstream="other")
        self.assertTrue(pause_workstream("other")["paused"])
        result = self.land()
        self.assertEqual((result["workstream"], result["check"]), ("other", "workstream_paused"))
        self.assertIn("is paused", result["error"])
        self.send.assert_not_called()

    def test_recorded_move_requires_review_even_with_continuity_requested(self) -> None:
        new = "b" * 40
        seed_move(dict(repo=REPO, change_id=7, head_branch=BRANCH, old_head_sha=self.head, new_head_sha=new,
                       pushed=True, verdict_continuous=False), repo_slug=SLUG, workstream=WS)
        reason = verify_state_refusal(REPO, 7, head_sha=new, allow_patch_continuity=True)
        self.assertEqual(reason, "A recorded branch move requires a fresh review. Run Verify again.")

    def test_moved_or_closed_before_sending(self) -> None:
        action = self.pending()
        for change, reason in ((replace(self.open, head_sha="b" * 40), "change or its target moved"),
                               (replace(self.open, state="closed"), "closed without merging")):
            with self.subTest(reason=reason):
                self.gate.return_value = change
                attempt = repos.Landing(action.request, ledger.read(WS))
                self.assertEqual(attempt.look(), "refused")
                self.assertIn(reason, attempt.told())
        self.send.assert_not_called()

    def test_pause_keeps_an_admitted_landing_pending(self) -> None:
        action = self.pending()
        self.assertTrue(pause_workstream(WS)["paused"])
        waiting = self.land()
        self.assertEqual(waiting["check"], "workstream_paused")
        self.assertFalse(waiting["refused"] or waiting["merged"])
        self.assertIn(action.request, ledger.outstanding(ledger.read(WS)))
        self.send.assert_not_called()

    def test_redirected_after_look(self) -> None:
        action = self.pending()
        self.assertEqual(action.look(), "merge")
        _set_repo_field(SLUG, default_branch="release")
        self.assertEqual(action.perform("merge"), "refused")
        self.assertIn("registered destination changed", action.told())
        self.send.assert_not_called()

    def test_external_merge_during_final_check_needs_a_receipt(self) -> None:
        action = self.pending()
        self.assertEqual(action.look(), "merge")
        self.gate.return_value = replace(self.open, state="merged")
        self.assertIsNone(action.perform("merge"))
        merged = replace(self.read, state="merged", merge_sha="c" * 40)
        self.confirm.return_value = merged
        self.assertEqual(action.look(), "wait")
        self.assertFalse(action.result["merged"])
        self.confirm.return_value = replace(merged, merged_at="2026-12-30T10:00:00Z")
        self.assertEqual(action.look(), "done")
        action.confirmed()
        self.assertTrue(action.result["external"])
        self.assertEqual((action.result["landed_sha"], action.result["merged_base_branch"]), ("c" * 40, "main"))
        self.send.assert_not_called()

    def test_uncertain_send_waits_until_proven_open_and_off_the_train(self) -> None:
        self.send.return_value = LandResult(False, 7, "merge", False, unconfirmed=True)
        self.assertFalse(self.land()["merged"])
        self.confirm.side_effect = OSError("offline")
        waiting = self.land()
        self.assertIn("Factonio will check again", waiting["error"])
        self.assertFalse(waiting["refused"])
        self.confirm.side_effect = None
        self.confirm.return_value = self.read
        self.assertFalse(self.land()["merged"])
        self.send.assert_called_once()
        self.confirm.return_value = replace(self.read, queued=False)
        self.send.return_value = LandResult(True, 7, "merge", False)
        self.assertTrue(self.land()["queued"])
        self.assertEqual(self.send.call_count, 2)

    def test_lost_reply_then_queued_then_removed(self) -> None:
        self.send.return_value = LandResult(False, 7, "merge", False, unconfirmed=True)
        self.assertFalse(self.land()["merged"])
        self.confirm.return_value = replace(self.read, queued=True)
        self.assertTrue(self.land()["queued"])
        self.confirm.return_value = replace(self.read, head_sha="")
        partial = self.land()
        self.assertFalse(partial["merged"] or partial["refused"])
        self.confirm.return_value = replace(self.read, queued=False)
        lost = self.land()
        self.assertTrue(lost["refused"])
        self.assertIn("left the merge queue without landing", lost["error"])
        self.send.assert_called_once()

    def test_queued_merge_uses_the_forge_receipt_without_resending(self) -> None:
        self.send.return_value = LandResult(True, 7, "merge", False)
        self.assertTrue(self.land()["queued"])
        self.confirm.return_value = replace(self.read, state="merged", merge_sha="c" * 40, merged_at="2026-12-30T10:00:00Z")
        with patch.object(GitLabForgeAdapter, "source_branch_exists", return_value=True):
            done = self.land()
        self.assertEqual((done["merged"], done["queued"], done["landed_sha"]), (True, False, "c" * 40))
        self.assertEqual(self.land()["merged_at"], "2026-12-30T10:00:00Z")
        self.send.assert_called_once()

    def test_queue_never_credits_another_head_or_a_closed_request(self) -> None:
        self.send.return_value = LandResult(True, 7, "merge", False)
        self.assertTrue(self.land()["queued"])
        events = ledger.read(WS)
        [request] = ledger.outstanding(events)
        for read in (replace(self.read, state="closed"), replace(self.read, head_sha="b" * 40)):
            with self.subTest(read=read):
                self.confirm.return_value = read
                action = repos.Landing(request, events)
                self.assertEqual(action.look(), "refused")
                self.assertIn("changed or closed", action.told())
                self.assertFalse(action.result["merged"] or action.result["queued"])
        self.send.assert_called_once()


class TestPublication(unittest.TestCase):
    def setUp(self) -> None:
        home = self.enterContext(isolated_hermes_home(stores=True))
        self.enterContext(_git_env())
        self.fx = PublishFixture(home)
        _set_repo_field(SLUG, publish_policy="auto")
        self.gh = PublishGh(head=self.fx.sha)
        self.enterContext(patch.object(repos, "_run_gh", self.gh))

    def publish(self) -> dict[str, Any]:
        return repos.publish_pr(REPO, BRANCH, expected_head_sha=self.fx.sha, title="Feature", workstream=WS, agent=True)

    def ready(self) -> repos.Publication:
        with patch.object(repos, "_run_gh", side_effect=OSError("offline")):
            self.assertEqual(self.publish()["check"], "change_check_failed")
        events = ledger.read(WS)
        [request] = ledger.outstanding(events)
        action = repos.Publication(request, events)
        self.assertEqual(action.look(), "push")
        return action

    def stopped(self, action: repos.Publication, check: str, outcome: str = "refused") -> None:
        self.assertEqual(action.perform("push"), outcome, action.result)
        self.assertEqual(action.result["check"], check)
        self.assertIsNone(self.fx.origin_ref(BRANCH))
        self.assertIsNone(self.gh.body_path)

    def test_pause_keeps_the_push_pending(self) -> None:
        action = self.ready()
        self.assertTrue(pause_workstream(WS)["paused"])
        self.stopped(action, "workstream_paused", "wait")
        self.assertIn("is paused", action.result["error"])

    def test_target_deleted_after_look(self) -> None:
        action = self.ready()
        _git(self.fx.origin, "update-ref", "-d", "refs/heads/main")
        self.stopped(action, "base_missing")
        self.assertIn("main", action.result["error"])

    def test_registration_changed_after_look(self) -> None:
        action = self.ready()
        _set_repo_field(SLUG, default_branch="release")
        self.stopped(action, "target_changed")

    def test_agent_lost_permission_after_look(self) -> None:
        action = self.ready()
        _set_repo_field(SLUG, publish_policy="ask")
        self.stopped(action, "publish_policy")

    def after_ref_check(self, change: Callable[[], None]) -> None:
        git = repos._run_git

        def run(args: list[str], **kw: Any) -> Any:
            result = git(args, **kw)
            if args[0] == "for-each-ref":
                change()
            return result

        self.enterContext(patch.object(repos, "_run_git", run))

    def test_push_becomes_ambiguous_after_checking_the_base(self) -> None:
        action = self.ready()
        def split() -> None:
            for path in (self.fx.origin, self.fx.local):
                _git(self.fx.local, "config", "--add", "remote.origin.pushurl", str(path))
        self.after_ref_check(split)
        self.stopped(action, "base_check_failed", "wait")

    def test_specialist_requirement_changes_before_push(self) -> None:
        _set_repo_field(SLUG, specialist_reviewers=POLICY)
        cards = specialist_round(POLICY, pr=None, branch=BRANCH, head=self.fx.sha, workstream=WS)
        _finish(cards["sdk"], "pass", "sdk", head=self.fx.sha)
        action = self.ready()
        changed = [dict(POLICY[0], brief="Also check the public types.")]
        self.after_ref_check(lambda: _set_repo_field(SLUG, specialist_reviewers=changed))
        self.stopped(action, "specialist_review")
        self.assertIn("no longer clears", action.result["error"])

    def test_closed_before_readback_is_not_recreated(self) -> None:
        live = self.gh.live
        with patch.object(self.gh, "live", side_effect=lambda: dict(live(), state="CLOSED")):
            first = self.publish()
        self.assertEqual(first["check"], "request_ended")
        self.assertIn("#42 was closed", first["error"])
        self.assertTrue(first["refused"])
        self.assertEqual(self.publish(), first)
        self.assertEqual(sum(call[:2] == ["pr", "create"] for call in self.gh.calls), 1)

    def test_a_damaged_outcome_allows_no_second_request(self) -> None:
        """Nobody can tell from it how the first one ended, so nothing is sent again."""
        live = self.gh.live
        with patch.object(self.gh, "live", side_effect=lambda: dict(live(), state="CLOSED")):
            first = self.publish()
            [(_, end)] = ledger.attempts(ledger.read(WS), "publish")
            with _unlocked() as db:
                changed = db.execute("UPDATE events SET data=json_set(data, '$.outcome', 'refuseD') WHERE id=?", (end.id,)).rowcount
            self.assertEqual(changed, 1)
            again = self.publish()
        self.assertEqual(sum(call[:2] == ["pr", "create"] for call in self.gh.calls), 1)
        self.assertEqual(again, first)
        self.assertEqual(len(ledger.attempts(ledger.read(WS), "publish")), 1)

    def test_unattributed_request_still_awaits_the_owner_on_repeat(self) -> None:
        _git(self.fx.local, "push", "origin", BRANCH)
        self.gh.branch, self.gh.body_path, self.gh.body_text = BRANCH, "existing", "Opened by hand."
        first = self.publish()
        self.assertTrue(first["waiting_for_owner"])
        self.assertFalse(first["published"])
        self.assertEqual(self.publish(), first)
        self.assertEqual(len(ledger.attempts(ledger.read(WS), "publish")), 1)
        self.assertFalse(any(call[:2] == ["pr", "create"] for call in self.gh.calls))
