"""The owner's review of a Publish request (#473): when it may start or be shown, and what ends it exactly once.

Real Repositories, boards, Decision Trails, Verify rounds and preview runs under an isolated home; only the forge is a
double. A lost notification is a decision made while nothing observes it: the next reader then has to find it.
"""

from __future__ import annotations

import contextlib
import os
import time
import unittest
from dataclasses import replace
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests import _env
from tests._env import write_spec
from tests._harness_fixtures import _commit_all, _git, _write
from tests._mechanical_verify import change_base_stub, skipped_mechanical_verify
from tests._repo_fixtures import PublishGh, _complete, _set_repo_field, known_workstream
from tests.test_archive_board import _add, _board, _Boards, _state
from tests.test_close_archive import FakeGh
from tests.test_fork_publish import _failed, _fork, _Fork, _losing
from tests.test_integration_verify import _checks
from tests.test_preview_host import HostCase
from tests.test_specialist_rerun import _Forge

from factonio import _register_preview_hooks, trail
from factonio.config.config import get_repo
from factonio.config.preview_store import PreviewStoreUnavailable
from factonio.harness.approval import approve_harness
from factonio.orchestrator import publish_preview as previews, spawn_verification_pair
from factonio.orchestrator.mechanical_verify import run_mechanical_verify
from factonio.orchestrator.specialist_rerun import rerun_specialist
from factonio.orchestrator.workstream_done import mark_workstream_done
from factonio.repos import archive_workstream, close_pr, preview_host as host, preview_lifecycle as lifecycle, publish_pr
from factonio.repos.preview_run import ENDS, STORE
from factonio.repos.publish_remote import base_target
from factonio.verification import preview as pv

WS = "acme-svc-w"
REF = pv.UnitRef("acme-svc", WS, "one")
POLICY = [{"id": "sdk", "name": "SDK compatibility", "role": "required", "brief": "Flag removed methods.", "model": None}]


def fire(event: str, **kwargs: Any) -> None:
    """``event`` as Hermes delivers it to the hooks this plugin registers."""
    ctx = mock.Mock()
    _register_preview_hooks(ctx)
    dict(call.args for call in ctx.register_hook.call_args_list)[event](board=None, **kwargs)


def tick(**kwargs: Any) -> None:
    fire("on_kanban_dispatch_tick", **{"dry_run": False, **kwargs})


def completed(card: str) -> None:
    fire("kanban_task_completed", task_id=card, assignee="factonio")


class LifecycleCase(HostCase):
    """Unit ``one`` with revision A on ``feat/x``: built, verified and waiting only for the owner's Publish."""

    def setUp(self) -> None:
        super().setUp()
        _env.init_land_stores()
        self.origin = self.home.parent / "origin.git"
        _git(self.home.parent, "init", "-q", "--bare", "-b", "main", str(self.origin))
        _git(self.repo, "symbolic-ref", "HEAD", "refs/heads/main")
        _write(self.repo, "README", "hello\n")
        self.base = _commit_all(self.repo, "init")
        _git(self.repo, "remote", "add", "origin", str(self.origin))
        _git(self.repo, "push", "-q", "origin", "main")
        _git(self.repo, "checkout", "-q", "-b", "feat/x")
        self.a = self.commit().head_sha
        _set_repo_field("acme-svc", publish_policy="ask")
        entry = get_repo("acme/svc")
        assert entry is not None
        trail.record_remote_base(base_target(entry, "origin", "main"), "present", int(time.time() * 1000))
        self.enterContext(mock.patch("factonio.orchestrator.run_mechanical_verify", skipped_mechanical_verify))
        self.enterContext(change_base_stub())
        known_workstream(WS)
        write_spec(WS)
        self.build_a = self.deliver(self.a)

    # --- the factory -------------------------------------------------------------------------------------------------

    def revise(self, name: str) -> str:
        """A new commit at the tip of the current branch, with the same recipe."""
        _write(self.repo, "change.txt", name)
        return _commit_all(self.repo, name)

    def move(self, sha: str) -> None:
        _git(self.repo, "reset", "-q", "--hard", sha)

    @contextlib.contextmanager
    def failing(self, seam: str = "retire_preview") -> Iterator[None]:
        """The preview store refuses to retire anything, or (``read_all``) cannot even be read."""
        broken = mock.patch.object(lifecycle, seam, side_effect=OSError("no space")) if seam == "retire_preview" else \
            mock.patch.object(STORE, seam, side_effect=PreviewStoreUnavailable())
        with broken:
            yield

    @contextlib.contextmanager
    def losing(self, *writes: str) -> Iterator[None]:
        """Each of ``writes`` fails: the Trail's best-effort ``row`` of a decision, its ``pass`` row of a replacement, the
        ``end`` of the exact attempt, its retirement (``retire``), or every use of the reviews (``reviews``)."""
        faults: dict[str, Callable[[], Any]] = {
            "row": lambda: mock.patch("factonio.trail.record_transition", return_value=None),
            "pass": lambda: mock.patch.object(lifecycle, "log_decision_idempotent", side_effect=OSError("disk full")),
            "end": lambda: mock.patch.object(ENDS, "update", side_effect=PreviewStoreUnavailable()),
            "retire": self.failing, "reviews": lambda: self.failing("read_all")}
        with contextlib.ExitStack() as stack:
            for write in writes:
                stack.enter_context(faults[write]())
            yield

    @contextlib.contextmanager
    def real_checks(self) -> Iterator[None]:
        """Mechanical Verification runs and records its receipts; only the Repository's own checks are a stand-in."""
        with mock.patch("factonio.orchestrator.run_mechanical_verify", run_mechanical_verify):
            yield

    def build(self, head: str, *, unit: str = "one", **handoff: Any) -> str:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            card = kb.create_task(conn, title=f"[build] {unit}", assignee="factonio", tenant=WS, skills=["factonio:build"],
                                  body=f"## Factonio Build Card\n- Repository: `acme/svc`\n- Unit: `{unit}`\n")
        _complete(card, None, **{"repo": "acme/svc", "branch": "feat/x", "base_branch": "main", "head_sha": head, **handoff})
        return card

    def verify(self, build: Optional[str], head: str, *verdicts: str, unit: str = "one", notify: bool = True,
               change: Optional[int] = None, branch: str = "feat/x", base: str = "main", **checks: Any) -> dict[str, Any]:
        """A real Verify round of ``head``; each verdict finishes the next of its checks."""
        target = {"branch": branch, "base_branch": base} if change is None else {"pr_number": change}
        spawned = spawn_verification_pair("acme/svc", WS, head_sha=head, impl_card_id=build, unit=unit, **target, **checks)
        for kind, verdict in zip(("verify_code_task_id", "verify_behavior_task_id"), verdicts, strict=False):
            _complete(spawned[kind], verdict, head_sha=head)
            if notify:
                completed(spawned[kind])
        return spawned

    def deliver(self, head: str, *verdicts: str, **kwargs: Any) -> str:
        """A Build of ``head`` and its Verify round, passing by default."""
        unit = {k: kwargs[k] for k in ("unit",) if k in kwargs}
        build = self.build(head, **unit, **{k: kwargs[k] for k in ("branch",) if k in kwargs})
        self.verify(build, head, *(verdicts or ("pass", "pass")), **kwargs)
        return build

    def publish(self, head: str, workstream: Optional[str] = WS, **gh: Any) -> dict[str, Any]:
        with mock.patch("factonio.repos._run_gh", PublishGh(**{"head": head, **gh})):
            return publish_pr("acme/svc", "feat/x", expected_head_sha=head, title="Change", base_branch="main",
                              workstream=workstream)

    # --- the owner ---------------------------------------------------------------------------------------------------

    def row(self) -> dict[str, Any]:
        return next(r for r in previews.read_previews(WS) if r["unit"] == "one")

    def offered(self, action: str, row: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        found = [a for a in (row or self.row())["actions"] if a["action"] == action]
        self.assertEqual(len(found), 1, row or self.row())
        return dict(found[0])

    def choose(self, action: str, pins: Optional[dict[str, Any]] = None, **kwargs: Any) -> None:
        previews.choose(action, pins or self.offered(action)["pins"], **kwargs)

    def ready(self) -> str:
        """An owner-started preview of the current request, up and shown."""
        self.choose("start")
        self.drain()
        row = self.row()
        self.assertEqual((row["state"], row["available"]), ("ready", True), row)
        return str(row["preview_id"])

    def url(self, preview_id: str) -> Optional[str]:
        found = previews.open_material(REF, preview_id)
        return found.url if found else None

    def stored(self, preview_id: str) -> Optional[pv.Attempt]:
        review = STORE.read(REF.key)
        return review.find(preview_id) if review else None

    def assertEndedOnce(self, preview_id: str) -> None:
        """Retired with exactly one cleanup, whatever is repeated afterwards."""
        self.assertIsNone(self.url(preview_id))
        lifecycle.settle_previews()
        tick()
        self.drain()
        tick()
        self.drain()
        self.assertEqual(self.logged(f"stopped.{preview_id}"), ["x"])
        found = self.stored(preview_id)
        self.assertTrue(found is None or found.state == "closed", found)
        self.assertGone(preview_id)

    def assertUntouched(self, preview_id: str) -> None:
        tick()
        self.assertEqual(self.queue, [])
        found = self.stored(preview_id)
        self.assertEqual(found.state if found else None, "ready")
        self.assertEqual(self.logged(f"stopped.{preview_id}"), [])
        self.assertIsNone(ENDS.read(pv.attempt_end(REF, preview_id)))


class TestAdmission(LifecycleCase):
    def test_admission_an_owner_start_runs_the_committed_recipe_and_records_no_consent(self) -> None:
        before = [r["id"] for r in trail.query_decisions(limit=500)]
        row = self.row()
        self.assertEqual((row["state"], row["preview_id"], row["available"]), ("idle", None, False))
        preview_id = self.ready()
        url = self.url(preview_id)
        assert url is not None
        self.assertTrue(url.startswith("http://127.0.0.1:"))
        self.assertNotIn(url, repr(previews.read_previews(WS)))
        self.assertEqual([r["id"] for r in trail.query_decisions(limit=500)], before)

    def test_admission_a_worker_can_neither_read_nor_choose(self) -> None:
        pins = self.offered("start")["pins"]
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_1"}):
            for call in (lambda: previews.choose("start", pins), lambda: previews.read_previews(WS),
                         lambda: previews.open_material(REF, "a" * 32)):
                self.assertRaises(PermissionError, call)
        self.assertEqual((self.queue, STORE.read(REF.key)), ([], None))

    def test_admission_a_replayed_or_altered_choice_starts_nothing(self) -> None:
        pins = self.offered("start")["pins"]
        for field, value in (("head_sha", "b" * 40), ("base", "dev"), ("build", "t_0"), ("branch", "feat/y"), ("run", 999),
                             ("approval_digest", "0" * 64), ("kind", "artifact")):
            with self.subTest(field=field), self.assertRaises(pv.PreviewRefused):
                self.choose("start", {**pins, "candidate": {**pins["candidate"], field: value}})
        for broken in ({**pins, "unit": "two"}, {**pins, "version": 7}, {**pins, "candidate": None}, {}):
            with self.assertRaises(pv.PreviewRefused):
                previews.choose("start", broken)
        self.assertEqual(self.queue, [])
        self.ready()
        with self.assertRaises(pv.PreviewRefused):
            self.choose("start", pins)
        self.assertEqual(self.queue, [])

    def test_admission_only_a_request_that_waits_for_the_owner_alone_is_offered(self) -> None:
        pins = self.offered("start")["pins"]

        def refused(why: str) -> None:
            with self.subTest(why):
                self.assertEqual(previews.read_previews(WS), [])
                self.assertRaises(pv.PreviewRefused, self.choose, "start", pins)

        _set_repo_field("acme-svc", publish_policy="auto")
        refused("policy")
        _set_repo_field("acme-svc", publish_policy="ask", specialist_reviewers=POLICY)
        refused("a required review is missing")
        _set_repo_field("acme-svc", specialist_reviewers=[])
        self.revise("moved")
        refused("the branch moved")
        self.move(self.a)
        self.assertEqual(self.offered("start")["pins"], pins)
        self.assertEqual(self.queue, [])

    def test_admission_without_a_recipe_or_grant_nothing_runs(self) -> None:
        approve_harness(str(self.repo), revoke=True)
        offer = self.offered("start")
        self.assertEqual(offer["disabled_reason"], pv.REFUSALS["approval_missing"])
        self.assertRaises(pv.PreviewRefused, self.choose, "start", offer["pins"])
        (self.repo / ".factonio" / "harness.json").unlink()
        self.deliver(self.revise("no recipe"))
        self.assertEqual(previews.read_previews(WS), [])
        _write(self.repo, ".factonio/harness.json", "{}")
        self.deliver(self.revise("invalid"))
        self.assertEqual(previews.read_previews(WS), [])

    def test_admission_a_retry_needs_a_failed_clean_attempt_and_starts_fresh(self) -> None:
        head = self.commit("exit 3\n").head_sha
        self.deliver(head)
        self.choose("start")
        self.drain()
        failed = self.row()
        self.assertEqual((failed["state"], [a["action"] for a in failed["actions"]]), ("failed", ["retry"]))
        self.choose("retry")
        self.assertNotEqual(self.row()["preview_id"], failed["preview_id"])
        with self.assertRaises(pv.PreviewRefused):
            self.choose("retry", failed["actions"][0]["pins"])

    def test_admission_unreadable_evidence_withholds_the_result_and_ends_nothing(self) -> None:
        preview_id = self.ready()
        with mock.patch.object(lifecycle, "query_decisions_in_append_order", side_effect=OSError("gone")):
            self.assertRaises(previews.PreviewUnavailable, previews.read_previews, WS)
            self.assertRaises(previews.PreviewUnavailable, self.url, preview_id)
            lifecycle.settle_previews()
        self.assertUntouched(preview_id)
        self.assertIsNotNone(self.url(preview_id))

    def test_admission_a_lost_grant_or_changed_artifact_withholds_the_result(self) -> None:
        serve = 'echo report > "$FACTONIO_PREVIEW_DATA_DIR/r.txt"\n' \
                'printf \'{"artifact":"r.txt"}\' > "$FACTONIO_PREVIEW_RESULT_PATH"\n'
        self.deliver(self.commit(serve, kind="artifact").head_sha)
        preview_id = self.ready()
        shown = previews.open_material(REF, preview_id)
        assert shown is not None and shown.artifact is not None
        self.assertEqual((shown.url, shown.artifact.text), (None, "report\n"))
        host.material_paths(preview_id)[0].joinpath("r.txt").write_text("other!\n", encoding="utf-8")
        self.assertIsNone(previews.open_material(REF, preview_id))
        approve_harness(str(self.repo), revoke=True)
        self.assertFalse(self.row()["available"])


class TestContinuity(LifecycleCase):
    def test_continuity_a_pause_or_unconfirmed_base_keeps_the_review_and_holds_back_a_start(self) -> None:
        from factonio.orchestrator import pause_workstream, resume_workstream

        preview_id = self.ready()
        self.assertTrue(pause_workstream(WS, why="wait")["ok"])
        self.assertIsNotNone(self.url(preview_id))
        self.assertUntouched(preview_id)
        self.choose("stop")
        self.drain()
        offer = self.offered("start")
        self.assertIn("paused", str(offer["disabled_reason"]))
        self.assertRaises(pv.PreviewRefused, self.choose, "start", offer["pins"])
        self.assertTrue(resume_workstream(WS)["ok"])
        with mock.patch("factonio.projections.publish_bases.read_remote_bases", return_value={}):
            self.assertIn("not yet been confirmed", str(self.offered("start")["disabled_reason"]))
        self.assertEqual(self.queue, [])

    def test_continuity_an_unsuccessful_publish_keeps_the_review(self) -> None:
        preview_id = self.ready()
        for gh in ({"view_rc": 1}, {"create_rc": 1}, {"base": "other"}):
            with self.subTest(gh=gh):
                res = self.publish(self.a, **gh)
                self.assertEqual((res["published"], res["pushed"]), (False, True), res)
                self.assertIsNotNone(self.url(preview_id))
                self.assertUntouched(preview_id)

    def test_continuity_stop_withdraws_only_the_review(self) -> None:
        preview_id = self.ready()
        self.choose("stop")
        self.assertEndedOnce(preview_id)
        self.assertNotEqual(self.ready(), preview_id)
        self.assertTrue(self.publish(self.a)["published"])


class TestReplacement(LifecycleCase):
    def test_replacement_an_unverified_revision_hides_the_review_without_ending_it(self) -> None:
        preview_id = self.ready()
        b = self.revise("b")
        self.assertIsNone(self.url(preview_id))
        self.assertUntouched(preview_id)
        for verdicts in (("pass",), ("pass", "reject")):
            self.deliver(b, *verdicts)
            self.assertUntouched(preview_id)
        self.move(self.a)
        self.deliver(self.a, notify=False)
        self.assertUntouched(preview_id)
        self.assertEqual(trail.query_decisions_by_name("preview_replacement"), [])

    def test_replacement_a_verified_revision_ends_the_review_at_its_last_check_without_a_recipe(self) -> None:
        preview_id = self.ready()
        (self.repo / ".factonio" / "harness.json").unlink()
        b = self.revise("b")
        build = self.build(b)
        spawned = self.verify(build, b, "pass")
        self.assertUntouched(preview_id)
        _complete(spawned["verify_behavior_task_id"], "pass", head_sha=b)
        completed(spawned["verify_behavior_task_id"])
        self.assertEqual(len(self.queue), 1)
        self.assertEndedOnce(preview_id)

    def test_replacement_missed_while_down_is_found_with_the_old_revision_back_at_the_tip(self) -> None:
        preview_id = self.ready()
        self.deliver(self.revise("b"), notify=False)
        self.move(self.a)
        self.assertEqual(self.stored(preview_id).state, "ready")  # type: ignore[union-attr]
        self.assertIsNone(self.url(preview_id))
        self.assertEndedOnce(preview_id)

    def test_replacement_missed_is_not_hidden_by_any_later_round_and_spares_a_later_attempt(self) -> None:
        preview_id = self.ready()
        b = self.revise("b")
        with self.failing():  # neither the check nor any later Verify could retire it
            build = self.deliver(b)
            self.verify(build, b, "reject", "reject")
            self.move(self.a)
            self.deliver(self.a)
        self.assertEqual(self.stored(preview_id).state, "ready")  # type: ignore[union-attr]
        tick()
        self.assertEndedOnce(preview_id)
        later = self.ready()
        self.assertNotEqual(later, preview_id)
        host.retire_preview(REF, preview_id)
        self.assertUntouched(later)

    def test_replacement_missed_is_caught_when_the_next_round_starts(self) -> None:
        preview_id = self.ready()
        b = self.revise("b")
        build = self.deliver(b, notify=False)
        self.assertEqual(self.queue, [])
        self.verify(build, b, notify=False)
        self.assertEqual(len(self.queue), 1)
        self.assertEndedOnce(preview_id)

    def test_replacement_needs_every_required_review_and_may_be_a_change(self) -> None:
        preview_id = self.ready()
        _set_repo_field("acme-svc", specialist_reviewers=POLICY)
        c = self.revise("c")
        build = self.build(c, pr_number=7, published_pr="https://github.com/acme/svc/pull/7")
        spawned = self.verify(build, c, "pass", "pass", change=7)
        self.assertUntouched(preview_id)
        card = spawned["specialists"]["reviewers"][0]["card_id"]
        _complete(card, "pass", reviewer_id="sdk", head_sha=c, reason="checked", findings=[])
        _set_repo_field("acme-svc", specialist_reviewers=[{**POLICY[0], "brief": "Another brief."}])
        completed(card)
        self.assertEndedOnce(preview_id)

    def assertEndSurvives(self, seam: str) -> None:
        """B passed unnoticed, then A's next round was admitted while the preview store failed at ``seam``."""
        preview_id = self.ready()
        b = self.revise("b")
        self.build(b)
        self.verify(None, b, "pass", "pass", notify=False)
        self.move(self.a)
        with self.failing(seam):
            self.deliver(self.a, notify=False)
        self.assertEqual(self.stored(preview_id).state, "ready")  # type: ignore[union-attr]
        self.assertEndedOnce(preview_id)
        self.assertEqual([r["evidence"]["head_sha"] for r in trail.query_decisions_by_name("preview_replacement")], [b])
        self.assertUntouched(self.ready())

    def test_replacement_survives_a_retirement_that_failed_as_the_old_revision_returned(self) -> None:
        self.assertEndSurvives("retire_preview")

    def test_replacement_survives_unreadable_previews_as_the_old_revision_returned(self) -> None:
        self.assertEndSurvives("read_all")

    def test_replacement_by_an_unknown_build_is_not_undone_by_a_later_round_of_the_old_revision(self) -> None:
        preview_id = self.ready()
        _git(self.repo, "checkout", "-q", "-b", "feat/y")
        b = self.revise("b")
        pending = self.verify(None, b, branch="feat/y")
        _git(self.repo, "checkout", "-q", "feat/x")
        self.verify(self.build_a, self.a, "pass", "pass")
        self.assertUntouched(preview_id)
        for kind in ("verify_code_task_id", "verify_behavior_task_id"):
            _complete(pending[kind], "pass", head_sha=b)
        self.assertEndedOnce(preview_id)

    def test_replacement_survives_an_admitted_rerun_that_takes_the_pass_back(self) -> None:
        preview_id = self.ready()
        _set_repo_field("acme-svc", specialist_reviewers=POLICY)
        b = self.revise("b")
        report = {"reviewer_id": "sdk", "head_sha": b, "reason": "checked"}
        with self.real_checks():
            spawned = self.verify(self.build(b), b, "pass", "pass", notify=False, run_mechanical_checks_fn=_checks())
        _complete(spawned["specialists"]["reviewers"][0]["card_id"], "pass", **report, findings=[])
        round_id = trail.query_decisions_in_append_order(("spawn_verify",), workstream=WS)[-1]["id"]
        with self.failing(), mock.patch("factonio.orchestrator.rerun_target.repo_forge", lambda _repo: _Forge()):
            again = rerun_specialist({"repo": "acme/svc", "workstream": WS, "unit": "one", "change_id": "feat/x",
                                      "reviewer_id": "sdk", "round_id": round_id, "expected_attempt": 1,
                                      "why": "again"}, actor="cli")
        self.assertEqual((again["ok"], again["attempt"]), (True, 2))
        _complete(again["card_id"], "reject", **report, findings=["removed"])
        self.assertEqual(self.stored(preview_id).state, "ready")  # type: ignore[union-attr]
        self.assertEndedOnce(preview_id)

    def test_replacement_of_a_bound_unit_survives_a_later_failing_receipt(self) -> None:
        preview_id = self.ready()
        _git(self.repo, "branch", "integ", "main")
        trail.log_decision("integration_binding", workstream=WS, repo_slug="acme-svc", evidence={"integration_branch": "integ"})
        b = self.revise("b")
        with self.real_checks():
            build = self.build(b, base_branch="integ")
            passed = self.verify(build, b, "pass", "pass", base="integ", notify=False, run_mechanical_checks_fn=_checks())
            self.assertEqual(passed["base_branch"], "integ")
            self.move(self.a)  # so B's receipt is not reused: its branch moved
            with self.failing():
                again = self.verify(build, b, base="integ", run_mechanical_checks_fn=_checks("fail"))
        self.assertEqual((again["ok"], again["blocked_by"]), (False, "mechanical_verification"))
        self.assertEqual(self.stored(preview_id).state, "ready")  # type: ignore[union-attr]
        self.assertEndedOnce(preview_id)

    def test_replacement_ignores_older_equivalent_and_unrelated_verified_work(self) -> None:
        newest = self.revise("newest")
        self.deliver(newest)
        preview_id = self.ready()
        self.move(self.a)
        self.verify(self.build_a, self.a, "pass", "pass")  # an older delivery verified again
        self.move(newest)
        self.assertUntouched(preview_id)
        self.deliver(newest)  # the same revision delivered again
        self.assertUntouched(preview_id)
        _git(self.repo, "checkout", "-q", "-b", "feat/two")
        self.deliver(self.revise("other"), unit="two", branch="feat/two")
        self.assertUntouched(preview_id)

    def assertHiddenPassEnds(self, *lost: str) -> None:
        """B, on a branch of its own and without a recipe, passed and its next round hid the pass while ``lost`` failed."""
        preview_id = self.ready()
        _git(self.repo, "checkout", "-q", "-b", "feat/y")
        (self.repo / ".factonio" / "harness.json").unlink()
        b = self.revise("b")
        with self.losing(*lost):
            self.verify(self.deliver(b, branch="feat/y"), b, branch="feat/y")
        _git(self.repo, "checkout", "-q", "feat/x")
        self.assertEqual(self.stored(preview_id).state, "ready" if "retire" in lost else "cleaning")  # type: ignore[union-attr]
        self.assertEndedOnce(preview_id)
        self.deliver(self.a)
        self.assertUntouched(self.ready())

    def test_replacement_hidden_by_its_next_round_stays_ended(self) -> None:
        self.assertHiddenPassEnds()

    def test_replacement_hidden_after_its_record_was_lost_stays_ended(self) -> None:
        self.assertHiddenPassEnds("pass")

    def test_replacement_hidden_after_both_records_were_lost_stays_ended(self) -> None:
        self.assertHiddenPassEnds("pass", "end")

    def test_replacement_hidden_after_its_record_and_retirement_were_lost_stays_ended(self) -> None:
        self.assertHiddenPassEnds("pass", "retire")

    def test_replacement_hidden_after_its_end_and_retirement_were_lost_stays_ended(self) -> None:
        self.assertHiddenPassEnds("end", "retire")

    def test_replacement_unverified_ends_nothing_while_every_write_fails(self) -> None:
        preview_id = self.ready()
        _git(self.repo, "checkout", "-q", "-b", "feat/y")
        b = self.revise("b")
        with self.losing("pass", "end", "retire"):
            self.verify(self.deliver(b, "pass", "reject", branch="feat/y"), b, branch="feat/y")
        _git(self.repo, "checkout", "-q", "feat/x")
        self.assertUntouched(preview_id)
        self.assertIsNotNone(self.url(preview_id))


class TestClosure(LifecycleCase):
    def test_closure_a_confirmed_publish_ends_exactly_that_review(self) -> None:
        for workstream in (WS, None):
            with self.subTest(workstream=workstream):
                preview_id = self.ready()
                res = self.publish(self.a, workstream)
                self.assertTrue(res["published"], res)
                self.assertEqual(len(self.queue), 1)  # handed over, not waited for
                self.assertEndedOnce(preview_id)
                self.a = self.revise(f"next {workstream}")
                self.deliver(self.a)

    def test_closure_a_failing_preview_never_changes_a_publish_and_is_found_later(self) -> None:
        preview_id = self.ready()
        with mock.patch.object(host, "retire_preview", side_effect=RuntimeError("boom")), \
                mock.patch.object(lifecycle, "retire_preview", side_effect=RuntimeError("boom")), \
                self.assertLogs("factonio.preview_lifecycle", "WARNING"):
            res = self.publish(self.a)
        self.assertEqual((res["ok"], res["published"], res.get("error")), (True, True, None))
        self.assertEqual(len([r for r in trail.query_decisions(limit=500) if r["decision"] == "publish_change"]), 1)
        self.assertEqual(self.stored(preview_id).state, "ready")  # type: ignore[union-attr]
        self.assertIsNone(self.url(preview_id))
        self.assertEndedOnce(preview_id)

    def test_closure_a_publish_whose_record_was_lost_still_ends_the_review(self) -> None:
        preview_id = self.ready()
        with mock.patch("factonio.trail.record_transition", return_value=None):
            self.assertTrue(self.publish(self.a)["published"])
        self.assertEndedOnce(preview_id)

    def test_closure_a_confirmed_publish_survives_any_two_lost_writes(self) -> None:
        for lost in (("row",), ("retire",), ("row", "end"), ("row", "retire"), ("end", "retire"), ("row", "reviews")):
            with self.subTest(lost=lost):
                preview_id = self.ready()
                self.assertUntouched(preview_id)  # whatever was recorded of the attempts before it
                with self.losing(*lost):
                    self.assertFalse(self.publish(self.a, view_rc=1)["published"])
                self.assertUntouched(preview_id)
                with self.losing(*lost):
                    res = self.publish(self.a)
                self.assertEqual((res["ok"], res["published"], res.get("error")), (True, True, None))
                rows = trail.query_decisions(limit=500)
                self.assertEndedOnce(preview_id)
                self.assertEqual(trail.query_decisions(limit=500), rows)  # the publication is not repeated
                self.a = self.revise(f"after {lost}")
                self.deliver(self.a)

    def test_closure_a_recorded_end_needs_no_evidence_and_an_unreadable_one_withholds(self) -> None:
        preview_id = self.ready()
        with mock.patch.object(ENDS, "read", side_effect=PreviewStoreUnavailable()):
            self.assertRaises(previews.PreviewUnavailable, self.url, preview_id)
        self.assertUntouched(preview_id)
        with self.losing("row", "retire"):
            self.assertTrue(self.publish(self.a)["published"])
        with mock.patch.object(lifecycle, "query_decisions_in_append_order", side_effect=OSError("gone")):
            tick()
        self.assertEqual(len(self.queue), 1)
        self.assertEndedOnce(preview_id)

    def test_closure_every_attempt_of_a_unit_is_recorded_before_a_retirement_can_fail(self) -> None:
        preview_id, owed = self.ready(), "b" * 32

        def owing(old: Optional[pv.Review]) -> pv.Review:
            """An older attempt beside it, whose failed start would offer a retry once it is cleaned up."""
            assert old is not None and old.current is not None
            failed = replace(old.current, preview_id=owed, state="cleanup_failed", url=None, start_error="a", cleanup_error="b")
            return replace(old, generation=old.generation + 1, cleanup=(failed,))

        STORE.update(REF.key, owing)
        with self.losing("row", "retire"):
            self.assertTrue((res := archive_workstream(WS))["ok"], res)
        self.build(self.a, unit="two", branch="feat/two")
        tick()
        self.assertIsNone(self.stored(owed).start_error)  # type: ignore[union-attr]
        self.assertEndedOnce(preview_id)

    def test_closure_archive_ends_the_review_only_once_it_is_complete(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        preview_id = self.ready()
        open_build = self.verify(self.build(self.revise("b")), self.revise("c"))["verify_code_task_id"]
        with connect_closing() as conn:
            kb.archive_task(conn, self.build_a)
            conn.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (open_build,))
            conn.commit()
        self.assertTrue(archive_workstream(WS)["refused"])
        self.assertUntouched(preview_id)
        with connect_closing() as conn:
            conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (open_build,))
            conn.commit()
        self.assertTrue(archive_workstream(WS)["ok"])
        self.assertEqual(len(self.queue), 1)
        self.assertEndedOnce(preview_id)

    def test_closure_archive_survives_a_failed_retirement_and_new_work(self) -> None:
        preview_id = self.ready()
        with self.failing():
            self.assertTrue((res := archive_workstream(WS))["ok"], res)
        recorded = trail.query_decisions_by_name("archive_workstream", workstream=WS)
        self.assertIn(self.build_a, recorded[0]["evidence"]["archived_card_ids"])
        self.build(self.a, unit="two", branch="feat/two")  # the Workstream is open again before anything looked
        self.assertEqual(self.stored(preview_id).state, "ready")  # type: ignore[union-attr]
        self.assertEndedOnce(preview_id)
        self.deliver(self.a)
        self.assertUntouched(self.ready())

    def test_closure_archive_on_another_board_is_refused_and_only_the_owning_board_ends_the_review(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_boards import create_board

        preview_id = self.ready()
        url = self.url(preview_id)
        create_board("other")
        foreign = _add("other", ws=WS)  # an unrelated Build that only shares the Workstream's name
        boards = _Boards(self.home, kb.kanban_db_path(), kb.kanban_db_path(board="other"), mock.Mock())
        before = _state(boards)
        self.assertEqual(before["other"][0], [(foreign, "ready")])
        res = archive_workstream(WS, board="other")
        with self.subTest("refused"):
            self.assertEqual((res["ok"], res["refused"], res.get("blocked_by")), (False, True, "other_board"), res)
        with self.subTest("both boards and the Trail are unchanged"):
            self.assertEqual(_state(boards), before)
        with self.subTest("the review stays up"):
            for _ in range(3):
                lifecycle.settle_previews()
                self.assertUntouched(preview_id)
                self.assertEqual(self.url(preview_id), url)
        self.assertTrue((res := archive_workstream(WS))["ok"], res)
        self.assertEndedOnce(preview_id)
        self.assertEqual(_state(boards)["other"], before["other"])

    def assertCloseEnds(self, *lost: str) -> None:
        """Close of a sibling Unit's Change ends the review only with Archive of the whole Workstream."""
        for number, unit in ((21, "two"), (22, "three")):
            self.build(self.a, unit=unit, branch=f"feat/{unit}", pr_number=number,
                       published_pr=f"https://github.com/acme/svc/pull/{number}")
        preview_id = self.ready()
        with mock.patch("factonio.repos._run_gh", FakeGh({21: "OPEN", 22: "OPEN"})):
            self.assertTrue((res := close_pr("acme/svc", 21))["ok"], res)
            self.assertUntouched(preview_id)
            self.assertIsNotNone(self.url(preview_id))
            with self.losing(*lost):
                self.assertTrue((res := close_pr("acme/svc", 22, archive_workstream=True))["ok"], res)
        self.assertIn(self.build_a, res["archived_card_ids"])
        self.assertEqual(len(self.queue), 0 if "retire" in lost else 1)
        self.build(self.a, unit="four", branch="feat/four")  # new work before anything looked again
        self.assertEndedOnce(preview_id)
        self.deliver(self.a)
        self.assertUntouched(self.ready())

    def test_closure_close_with_archive_ends_the_review_of_a_sibling(self) -> None:
        self.assertCloseEnds()

    def test_closure_close_with_archive_survives_a_failed_retirement(self) -> None:
        self.assertCloseEnds("end", "retire")

    def test_closure_close_with_archive_survives_a_lost_record_and_retirement(self) -> None:
        self.assertCloseEnds("row", "retire")

    def archive_by_hand(self, board: Optional[str] = None) -> None:
        """Every Card of the Workstream on ``board``, through Hermes alone: no decision is recorded."""
        from hermes_cli import kanban_db as kb

        with _board(board) as conn:
            for (card,) in conn.execute("SELECT id FROM tasks WHERE tenant = ? AND status != 'archived'", (WS,)).fetchall():
                self.assertTrue(kb.archive_task(conn, card))

    def test_closure_a_same_named_workstream_archived_on_another_board_ends_nothing(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_boards import create_board

        preview_id = self.ready()
        create_board("other")
        _add("other", ws=WS)
        self.archive_by_hand("other")
        there = {"HERMES_KANBAN_DB": str(kb.kanban_db_path(board="other"))}
        for _ in range(2):
            with mock.patch.dict(os.environ, there):  # a worker of that board, then a tick while it is selected
                completed(_add("other", ws="unrelated-w"))
                tick()
            self.assertUntouched(preview_id)
            self.assertIsNotNone(self.url(preview_id))
        self.assertEqual(mark_workstream_done(WS, board="other").get("blocked_by"), "other_board")
        self.assertUntouched(preview_id)
        self.archive_by_hand()
        with mock.patch.dict(os.environ, there):
            tick()
        self.assertEqual(self.queue, [])
        tick()  # on the board of the review itself
        self.assertEqual(len(self.queue), 1)
        self.assertEndedOnce(preview_id)

    def retire_build(self) -> None:
        """Done refuses an unpublished Unit: its Build is archived, which alone is no archive of the Workstream."""
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            kb.archive_task(conn, self.build_a)

    def test_closure_done_ends_the_review_and_offers_no_other(self) -> None:
        preview_id = self.ready()
        pins = self.offered("stop")["pins"]
        self.retire_build()
        self.assertUntouched(preview_id)
        self.assertTrue((res := mark_workstream_done(WS))["done"], res)
        self.assertEqual(len(self.queue), 1)
        self.assertRaises(pv.PreviewRefused, self.choose, "stop", pins)
        self.assertEndedOnce(preview_id)
        self.assertEqual(self.row()["actions"], [])

    def test_closure_done_missed_ends_the_old_attempt_and_not_one_started_after_reopening(self) -> None:
        preview_id = self.ready()
        self.retire_build()
        with mock.patch.object(lifecycle, "settle"):
            self.assertTrue((res := mark_workstream_done(WS))["done"], res)
            self.deliver(self.a)  # new work reopens the Workstream at the same revision
        self.assertEndedOnce(preview_id)
        later = self.ready()
        self.assertUntouched(later)
        self.assertIsNotNone(self.url(later))


class TestForkClosure(unittest.TestCase):
    """The same end for a Unit published to its integration fork: a real route and push, the forge a double."""

    @contextlib.contextmanager
    def reviewed(self) -> Iterator[tuple[_Fork, Callable[[], tuple[str, int]]]]:
        """A bound Unit and what became of its ready review: ``(state, cleanups handed over)``."""
        with _fork() as v:
            ref, preview_id = pv.UnitRef(v.fx.slug, v.ws, "one"), "a" * 32
            candidate = pv.Candidate("local:one", "t_1", v.unit[0], "integ", v.unit[1], "c" * 64, "live")
            ready = pv.Attempt(preview_id, candidate, "ready", 1, 1, port=4000, url="http://127.0.0.1:4000/")
            STORE.update(ref.key, lambda _old: pv.Review(ref, 1, 1, ready))
            with mock.patch.object(host, "granted_digests", return_value={"c" * 64}), \
                    mock.patch.object(host, "_open_run", return_value=True) as opened:
                yield v, lambda: (STORE.read(ref.key).find(preview_id).state, opened.call_count)  # type: ignore[union-attr]

    def test_closure_a_fork_publish_ends_the_review_only_once_confirmed(self) -> None:
        with self.reviewed() as (v, review):
            v.on["create"] = _failed
            self.assertFalse(v.publish()["published"])
            self.assertEqual(review(), ("ready", 0))
            v.on.clear()
            v.change(v.unit[0], "integ")  # the request without an answer did open it
            with _losing("publish_change", results=("published",)):
                self.assertFalse(v.publish()["published"])
            lifecycle.settle_previews()
            self.assertEqual(review(), ("ready", 0))
            self.assertTrue(v.publish()["published"])
            self.assertEqual(review(), ("cleaning", 1))
            lifecycle.settle_previews()
            self.assertEqual((review(), len(v.creates)), (("cleaning", 1), 1))

    def test_closure_a_fork_publish_missed_or_half_recorded_is_found_later(self) -> None:
        missed = mock.patch("factonio.repos.after_publish")  # the process ended before it could act
        unretired = mock.patch.object(lifecycle, "retire_preview", side_effect=OSError("no space"))
        for fault in (missed, unretired):
            with self.subTest(fault=fault.attribute), self.reviewed() as (v, review):
                with fault:
                    self.assertTrue(v.publish()["published"])
                self.assertEqual(review(), ("ready", 0))
                for _ in range(2):
                    lifecycle.settle_previews()
                    self.assertEqual(review(), ("cleaning", 1))


class TestCleanup(LifecycleCase):
    def test_cleanup_without_a_grant_stays_blocked_and_recovers_without_a_request(self) -> None:
        preview_id = self.ready()
        approve_harness(str(self.repo), revoke=True)
        self.assertTrue(self.publish(self.a)["published"])
        self.drain()
        tick()
        self.assertEqual((self.logged(f"stopped.{preview_id}"), self.queue), ([], []))
        entry = self.row()["cleanup"][0]
        self.assertEqual((entry["preview_id"], entry["state"]), (preview_id, "cleanup_blocked"))
        self.assertRaises(pv.PreviewRefused, self.choose, "clear", self.offered("clear", entry)["pins"])
        from tests._harness_fixtures import approve_test_repo

        approve_test_repo(self.repo)
        self.choose("retry-cleanup", self.offered("retry-cleanup", self.row()["cleanup"][0])["pins"])
        self.assertEndedOnce(preview_id)

    def test_cleanup_interrupted_is_reported_after_a_restart_and_never_repeated_alone(self) -> None:
        preview_id = self.ready()
        self.assertTrue(self.publish(self.a)["published"])
        _request, lock = self.queue.pop()  # the cleanup process died before it did anything
        assert lock is not None
        os.close(lock)
        tick(dry_run=True)
        self.assertEqual(self.stored(preview_id).state, "cleaning")  # type: ignore[union-attr]
        tick()
        self.assertEqual((self.stored(preview_id).state, self.queue), ("cleanup_failed", []))  # type: ignore[union-attr]
        self.choose("retry-cleanup", self.offered("retry-cleanup", self.row()["cleanup"][0])["pins"])
        self.assertEndedOnce(preview_id)

    def test_cleanup_of_an_attempt_that_ends_while_starting_drops_its_late_result(self) -> None:
        self.choose("start")
        preview_id = str(self.row()["preview_id"])
        self.assertTrue(self.publish(self.a)["published"])
        self.drain()  # the superseded start, then the cleanup
        self.assertIsNone(self.url(preview_id))
        found = self.stored(preview_id)
        self.assertTrue(found is None or found.state == "closed", found)
        self.assertGone(preview_id)

    def test_cleanup_ends_the_retry_a_failed_attempt_offered(self) -> None:
        head = self.commit("exit 3\n").head_sha
        self.deliver(head)
        self.choose("start")
        self.drain()
        pins = self.offered("retry")["pins"]
        self.assertTrue(self.publish(head)["published"])
        self.assertRaises(pv.PreviewRefused, self.choose, "retry", pins)
        self.assertEqual((self.row()["state"], self.row()["actions"], self.queue), ("closed", [], []))


del HostCase, LifecycleCase  # shared bases, not cases of their own
