"""Unit `retry-continuation` (#849): a decision's first action stays bound to what was reviewed until its Card is committed.

Each race is injected right at the step that creates something, on the disposable stores and the real Git checkout of
`tests._retry_world`; what counts is the committed Cards, refs, charges and Trail rows, never a returned header.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import threading
import time
import unittest
from functools import partial
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests._retry_world import (
    BRANCH, SESSION, RetryWorld, drain_in_new_process, edit, observations, race, retry_world, rows, trail,
)
from tests import test_merge_only_build as merged
from tests._env import isolated_hermes_home
from tests._gate_retry_fixtures import Glab
from tests.retry_continuation_probe import CHOICES, observe
from tests._harness_fixtures import _git
from tests.test_findings_ledger import REPO, WS, _seed, card, run
from tests.test_retry_continuation import enroll_many
from tests.test_rebase_only import fixture, used_builds
from tests.test_retry_limit import _complete, _mode, item
from factonio.foundation import store_kanban  # the imports above put src/ on the path
from factonio.foundation.git_cli import use_runner
from factonio.orchestrator import build, retry_limit, retry_pins, spawn_build_card
from factonio.orchestrator import retry_continuation as rc
from factonio.trail import audit_trail_evidence, trail_db_path
from factonio.trail import retry_continuations as rq
from factonio.verification import retry_wake_notice as rn

LATER = "Another repair, from a later correction"
SUBSCRIBERS = "SELECT platform, chat_id FROM kanban_notify_subs WHERE task_id = ?"
Move = Callable[[RetryWorld], Any]
MOVES: dict[str, tuple[bool, Move]] = {  # what changes: (on a hosted Change, how)
    "local commit": (False, lambda w: w.advance("a = 999\n")),
    "hosted head": (True, lambda w: w.publish(head_sha="d" * 40)),
    "hosted base": (True, lambda w: w.publish(baseRefName="release")),
    "assessment run": (False, lambda w: w.rerun()),
    "same-run correction": (True, lambda w: w.correct_assessment(LATER)),
}


def racing(owner: Any, name: str, change: Callable[[], Any]) -> Any:
    """``owner.name`` with ``change`` happening right before its first real call."""
    real, pending = getattr(owner, name), [change]

    def raced(*args: Any, **kwargs: Any) -> Any:
        while pending:
            pending.pop()()
        return real(*args, **kwargs)
    return mock.patch.object(owner, name, raced)


class BindingCase(unittest.TestCase):
    def last(self, w: RetryWorld) -> dict[str, Any]:
        return observations(w.decision_id)[-1]["evidence"]

    def assert_nothing_started(self, w: RetryWorld, state: tuple[Any, ...], reasons: tuple[str, ...]) -> None:
        refs = {name: tip for name, tip in w.branches().items() if name != BRANCH}
        self.assertEqual((w.cards(), refs, w.charged()), state)
        seen = self.last(w)
        self.assertEqual((seen["disposition"], seen["within_target"], seen["action"]), ("stale", False, {}), seen)
        self.assertIn(seen["reason"], reasons)

    def state(self, w: RetryWorld) -> tuple[Any, ...]:
        return w.cards(), {n: t for n, t in w.branches().items() if n != BRANCH}, w.charged()


class TestCreationRaces(BindingCase):
    def test_a_change_right_before_the_card_starts_nothing_for_either_build_kind(self):
        for kwargs in ({}, {"mode": "quick", "choice": "different_approach", "unit": None}):
            for name, (hosted, change) in MOVES.items():
                for reviewed in (False, True):
                    with self.subTest(name, reviewed=reviewed, **kwargs), retry_world(hosted=hosted, **kwargs) as w:
                        w.commit(reviewed=reviewed)
                        state = self.state(w)
                        with racing(build, "create_admitted_task", partial(change, w)):
                            rc.drain(None)
                        self.assert_nothing_started(w, state, ("delivery_moved", "evidence_changed"))

    def test_a_change_right_before_the_card_starts_no_amendment(self):
        for kwargs in ({"choice": "different_approach"}, {"choice": "spec_conflict", "unit": None}):
            for name, (hosted, change) in MOVES.items():
                with self.subTest(name, **kwargs), retry_world(hosted=hosted, **kwargs) as w:
                    w.commit()
                    state = self.state(w)
                    with racing(retry_limit, "_create_worker_card", partial(change, w)):
                        rc.drain(None)
                    self.assert_nothing_started(w, state, ("delivery_moved", "evidence_changed"))

    def test_a_commit_right_before_the_branch_is_seeded_reaches_no_card(self):
        with retry_world() as w:
            w.commit()
            state = self.state(w)
            with racing(build, "seed_worktree_branch", lambda: w.advance("a = 999\n")):
                rc.drain(None)
            self.assert_nothing_started(w, state, ("delivery_moved",))

    def test_a_request_by_hand_is_bound_in_the_same_way(self):
        for name, (hosted, change) in MOVES.items():
            with self.subTest(name), retry_world(hosted=hosted) as w:
                w.commit()
                state = self.state(w)
                with racing(build, "create_admitted_task", partial(change, w)), self.assertRaises(ValueError):
                    spawn_build_card(REPO, WS, "By hand", "Fix", unit=w.unit)
                self.assertEqual(self.state(w), state)

    def test_an_unchanged_delivery_is_continued_at_its_reviewed_commit(self):
        for hosted in (False, True):
            with self.subTest(hosted=hosted), retry_world(hosted=hosted) as w:
                w.commit()
                before, tips = w.cards(), w.branches()
                with racing(build, "create_admitted_task", lambda: None):
                    self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])
                self.assertEqual(len(w.cards() - before), 1)
                self.assertEqual([t for n, t in w.branches().items() if n not in tips], [] if hosted else [w.head])

    def test_the_fence_holds_without_a_registered_origin_recorder(self):
        with retry_world() as w, mock.patch.object(store_kanban, "_CARD_ORIGIN", []):
            w.commit()
            state = self.state(w)
            with racing(build, "create_admitted_task", w.rerun):
                rc.drain(None)
            self.assert_nothing_started(w, state, ("evidence_changed",))


class TestDeliveryIdentity(BindingCase):
    """The round a decision rests on reviewed what its Build delivered, not only a round linked to that Build."""

    @staticmethod
    def another_change(w: RetryWorld) -> dict[str, Any]:
        forge = w.forge
        if isinstance(forge, Glab):
            forge.mr["iid"] = 8
        else:
            forge.prs[8] = forge.views[8] = {**forge.prs[7], "number": 8, "headRefName": "feat/other"}
        return {"pr_number": 8}

    @staticmethod
    def another_branch(w: RetryWorld) -> dict[str, Any]:
        _git(w.repo, "branch", "feat/other", w.head)
        return {"branch": "feat/other"}

    @staticmethod
    def another_base(w: RetryWorld) -> dict[str, Any]:
        _git(w.repo, "branch", "release", "main")
        return {"base_branch": "release"}

    @staticmethod
    def later_head(w: RetryWorld) -> dict[str, Any]:
        w.head = w.advance("a = 77\n")
        w.publish()
        return {}

    def test_a_linked_round_of_another_delivery_proves_nothing(self):
        for hosted, review in ((True, self.another_change), (False, self.another_branch), (False, self.another_base)):
            for choice in ("complete_fix", "different_approach"):
                with self.subTest(review.__name__, choice=choice), retry_world(hosted=hosted, choice=choice, review=review) as w:
                    with self.assertRaisesRegex(ValueError, "does not name exactly the target"):
                        w.commit(reviewed=True)  # reviewed terms are refused before anything is recorded
                    w.commit()
                    state = self.state(w)
                    self.assertEqual([(o.disposition, "reviewed another delivery" in o.detail) for o in rc.drain(None)],
                                     [("unproven", True)])
                    self.assertEqual(self.state(w), state)
                    self.assertIs(self.last(w)["within_target"], False)

    def test_a_linked_round_of_a_later_head_of_the_same_delivery_is_continued(self):
        for hosted in (False, True, "gitlab"):
            with self.subTest(hosted=hosted), retry_world(hosted=hosted, review=self.later_head) as w:
                w.commit()
                cards, tips, _ = self.state(w)
                self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])
                (made,) = w.cards() - cards
                self.assertIn(f"{'#7' if hosted else BRANCH}@{w.head}`", rows("SELECT body FROM tasks WHERE id = ?", made)[0]["body"])
                self.assertEqual([t for n, t in self.state(w)[1].items() if n not in tips], [] if hosted else [w.head])


class TestLostCard(BindingCase):
    """A Card the Trail records under a decision used what it allows, also when the board no longer has it."""

    def by_hand(self, w: RetryWorld, key: Optional[str] = "fresh-key") -> dict[str, Any]:
        if w.choice == "complete_fix" or w.mode == "quick":
            return spawn_build_card(REPO, WS, "By hand", "Fix", unit=w.unit, idempotency_key=key)
        return retry_limit.spawn_amendment(REPO, WS, w.unit, "approach", "By hand")  # one per decision: it takes no key

    def assert_refused(self, w: RetryWorld, made: str) -> None:
        edit("DELETE FROM tasks WHERE id = ?", made)
        state, spawned = self.state(w), trail("SELECT id FROM decisions WHERE decision LIKE 'spawn_%'")
        for key in ("fresh-key", None):
            with self.assertRaisesRegex(ValueError, "the board no longer has; it is not created again"):
                self.by_hand(w, key)
        self.assertEqual((self.state(w), trail("SELECT id FROM decisions WHERE decision LIKE 'spawn_%'")), (state, spawned))
        w.make_due()
        rc.drain(None)
        self.assertEqual(self.state(w), state)

    def test_a_request_by_hand_never_repeats_a_card_the_board_lost(self):
        for kwargs in ({}, {"hosted": True}, {"mode": "quick", "choice": "different_approach"}, {"choice": "different_approach"}):
            for first in ("automatic", "by hand"):
                with self.subTest(first, **kwargs), retry_world(**kwargs) as w:
                    w.commit()
                    before = w.cards()
                    if first == "automatic":
                        rc.drain(None)
                    else:
                        self.by_hand(w, "first-key")
                    (made,) = w.cards() - before
                    self.assert_refused(w, made)

    def test_a_card_only_its_check_recorded_counts_too(self):
        with retry_world() as w:
            w.commit()
            before = w.cards()
            drain_in_new_process(crash_after="build")
            w.make_due()
            self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])
            (made,) = w.cards() - before
            self.assertEqual(retry_pins.recorded_cards(WS, w.decision_id), [made], "no spawn row was written")
            self.assert_refused(w, made)

    def test_a_card_of_a_decision_without_complete_evidence_counts_too(self):
        from factonio.config.config import spec_file_path

        for choice in ("complete_fix", "different_approach"):
            with self.subTest(choice), retry_world(choice=choice) as w:
                spec = spec_file_path(WS)
                kept = spec.read_bytes() if spec.exists() else b"# Promise\n"
                spec.write_bytes(b"\xff")
                w.commit()
                before = w.cards()
                spec.write_bytes(kept)
                self.by_hand(w, "first-key")
                (made,) = w.cards() - before
                rc.drain(None)
                self.assertEqual((self.last(w)["reason"], self.last(w)["origin"], self.last(w)["within_target"]),
                                 (rn.MANUAL_ACTION, "manual", False))
                self.assert_refused(w, made)

    def test_a_decision_its_records_speak_against_starts_nothing_by_hand_either(self):
        for choice in ("complete_fix", "different_approach"):
            with self.subTest(choice), retry_world(choice=choice, review=TestDeliveryIdentity.another_base) as w:
                w.commit()
                state = self.state(w)
                with self.assertRaisesRegex(ValueError, "reviewed another delivery"):
                    self.by_hand(w, "first-key")
                self.assertEqual(self.state(w), state)

    def test_the_same_request_still_gets_its_card(self):
        for choice in ("complete_fix", "different_approach"):
            with self.subTest(choice), retry_world(choice=choice) as w:
                w.commit()
                made = self.by_hand(w, "k")["task_id"]
                state = self.state(w)
                again = self.by_hand(w, "k")
                self.assertEqual((again["task_id"], self.state(w)), (made, state))

    def test_a_directed_decision_still_allows_its_later_build(self):
        for rerun in (False, True):  # its first Build continues the pinned delivery, or was requested on a newer assessment run
            for lost in (False, True):
                with self.subTest(rerun=rerun, lost=lost), retry_world(mode="quick", choice="different_approach") as w:
                    w.commit(reviewed=True)
                    before = w.cards()
                    if rerun:
                        w.rerun()
                        spawn_build_card(REPO, WS, "By hand", "Fix", unit=w.unit, seed_branch=BRANCH, base_branch="main")
                    rc.drain(None)
                    self.assertEqual(self.last(w)["disposition"], "conflict" if rerun else "queued")
                    (first,) = w.cards() - before
                    w.head = w.advance("a = 50\n")
                    target = {"branch": BRANCH, "base_branch": "main"}
                    _complete(first, {"repo": REPO, "head_sha": w.head, **target})
                    w.verified(first, "r9", target)
                    if lost:
                        self.assert_refused(w, first)
                        continue
                    state = self.state(w)
                    second = spawn_build_card(REPO, WS, "Next", "Fix", unit=w.unit, seed_branch=BRANCH, base_branch="main")
                    self.assertEqual(w.cards() - state[0], {second["task_id"]})
                    self.assertEqual(w.charged(), state[2] + 1)


class TestOvertakenCheck(BindingCase):
    """A check that outlived its lease changes nothing a later one recorded."""

    LATER = {"escalated": ("escalated:transient:-", 5, 9e9), "terminal": ("queued:first_action:t_1", 0, None),
             "same outcome, later": ("held:paused:-", 0, 9e9), "same outcome, more attempts": ("held:paused:-", 3, 60.0)}

    def settle(self, item: rq.Continuation, outcome: str, attempts: int, due_at: Optional[float]) -> bool:
        return rq.settle(item, outcome, attempts=attempts, due_at=due_at, row={
            "workstream": WS, "card_id": item.assessment_card_id, "why": outcome, "result": outcome.split(":")[0],
            "evidence": {"decision_id": item.decision_id}})

    def test_only_the_newest_claim_settles(self):
        stale = (("held:paused:-", 0, 70.0), ("retrying:transient:-", 1, 30.0), ("stale:evidence_changed:-", 0, None))
        with isolated_hermes_home(stores=True):
            board, now = os.path.realpath(os.environ["HERMES_KANBAN_DB"]), time.time()
            for name, held, (outcome, *later), late in ((n, h, v, x) for n, v in self.LATER.items() for h in (False, True) for x in stale):
                with self.subTest(name, held=held, late=late):  # held: the hold was recorded before both checks
                    with contextlib.closing(sqlite3.connect(trail_db_path())) as conn, conn:
                        conn.execute("UPDATE retry_continuations SET due_at = NULL")
                    (decision_id,) = enroll_many(1)
                    if held:
                        first = rq.claim(board, now, 1.0)
                        assert first is not None
                        self.assertTrue(self.settle(first, "held:paused:-", 0, 1.0))
                    old, new = rq.claim(board, now, 1.0), rq.claim(board, now + 2, 1.0)
                    assert old is not None and new is not None
                    self.assertEqual({old.decision_id, new.decision_id}, {decision_id})
                    self.assertFalse(self.settle(old, *late), "its lease went to another check")
                    self.assertEqual(rq.retry_continuation(decision_id), new)
                    self.settle(new, outcome, *later)
                    settled, told = rq.retry_continuation(decision_id), observations(decision_id)
                    assert settled is not None
                    self.assertEqual((settled.outcome, settled.attempts, settled.due_at), (outcome, *later))
                    self.assertFalse(self.settle(old, *late))
                    self.assertEqual((rq.retry_continuation(decision_id), observations(decision_id)), (settled, told))

    def test_a_hold_never_reopens_what_was_escalated_or_settled_meanwhile(self):
        for later in (("escalated:transient:-", 5, 9e9), ("stale:evidence_changed:-", 0, None)):
            with self.subTest(later), retry_world() as w:
                w.commit()
                w.pause()
                self.assertEqual([o.disposition for o in rc.drain(None)], ["held"])
                w.make_due()

                def overtake(newer: tuple[Any, ...] = later) -> None:
                    w.make_due()
                    item = rq.claim(os.path.realpath(os.environ["HERMES_KANBAN_DB"]), time.time(), 1.0)
                    assert item is not None
                    self.settle(item, *newer)
                with racing(rc, "settle", overtake):
                    rc.drain(None)
                self.assertEqual(tuple(w.schedule().values()), later)
                self.assertEqual([o["result"] for o in observations(w.decision_id)], ["held", later[0].split(":")[0]])


IDENTITY = {"state", "headRefOid", "baseRefName"}
UNRELATED = ("statusCheckRollup", "reviewDecision", "mergeable", "graphql", "--paginate", "page=", "/approvals", "/discussions",
             "/pipelines", "/jobs")
Answer = Callable[[], Any]


@contextlib.contextmanager
def watched_forge(w: RetryWorld, last: Callable[[Answer], Any] = lambda answer: answer()) -> Iterator[list[tuple[str, bool, float]]]:
    """Every call of the real adapter's forge CLI: ``(its arguments, whether another board writer had to wait for it, its time
    limit)``. ``last`` gives the answer of those made while the board is locked."""
    seen: list[tuple[str, bool, float]] = []
    forge = w.forge
    assert forge is not None

    def locked() -> bool:
        with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"], timeout=0.02, isolation_level=None)) as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("ROLLBACK")
            except sqlite3.OperationalError:
                return True
        return False

    def call(args: list[str], **kwargs: Any) -> Any:
        if args[0] == "git":
            return forge(args, **kwargs)
        seen.append((" ".join(args), locked(), kwargs["timeout"]))
        return last(lambda: forge(args, **kwargs)) if seen[-1][1] else forge(args, **kwargs)
    with use_runner(call) if isinstance(forge, Glab) else mock.patch("factonio.repos._run_gh", call):
        yield seen


class TestHostedIdentityRead(BindingCase):
    """The board's write lock is held for one bounded identity read of a hosted Change, and that read decides."""

    FORGES: tuple[Any, ...] = (True, "gitlab")
    CHANGED = {"head": {"head_sha": "d" * 40}, "base": {"baseRefName": "release"}, "closed": {"state": "CLOSED"},
               "merged": {"state": "MERGED"}}

    def assert_identity_reads(self, seen: list[tuple[str, bool, float]], locks: list[bool]) -> None:
        self.assertEqual([locked for _, locked, _ in seen], locks, seen)
        for argv, _, limit in seen:
            self.assertEqual([word for word in UNRELATED if word in argv], [])
            self.assertEqual(limit, retry_pins.LIVE_READ_S)
            if "--json" in argv:
                self.assertLessEqual(IDENTITY, set(argv.split("--json ")[1].split(",")))
            else:
                self.assertTrue(argv.endswith("/merge_requests/7"), argv)

    def test_each_action_reads_the_change_once_before_and_once_under_the_lock(self):
        self.assertLessEqual(retry_pins.LIVE_READ_S, 10)
        for hosted in self.FORGES:
            for kwargs in ({}, {"mode": "quick", "choice": "different_approach"}, {"choice": "spec_conflict", "unit": None}):
                for by_hand in (False, True) if not kwargs else (False,):
                    with self.subTest(hosted=hosted, by_hand=by_hand, **kwargs), retry_world(hosted=hosted, **kwargs) as w:
                        w.commit()
                        before = w.cards()
                        with watched_forge(w) as seen:
                            if by_hand:
                                spawn_build_card(REPO, WS, "By hand", "Fix", unit=w.unit)
                            else:
                                self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])
                        self.assertEqual(len(w.cards() - before), 1)
                        self.assert_identity_reads(seen, [False, True])

    def test_a_handoff_reads_the_change_once_and_never_under_the_lock(self):
        for hosted in self.FORGES:
            with self.subTest(hosted=hosted), retry_world(hosted=hosted, choice="verification_problem") as w:
                w.commit()
                with watched_forge(w) as seen:
                    self.assertEqual([o.disposition for o in rc.drain(None)], ["handoff"])
                self.assert_identity_reads(seen, [False])

    def test_a_change_seen_by_the_last_read_starts_nothing(self):
        for hosted in self.FORGES:
            for name, fields in self.CHANGED.items():
                for by_hand in (False, True):
                    with self.subTest(name, hosted=hosted, by_hand=by_hand), retry_world(hosted=hosted) as w:
                        w.commit()
                        state = self.state(w)

                        def moved(answer: Answer, now: dict[str, str] = fields) -> Any:
                            w.publish(**now)
                            return answer()
                        with watched_forge(w, moved) as seen:
                            if by_hand:
                                with self.assertRaises(ValueError):
                                    spawn_build_card(REPO, WS, "By hand", "Fix", unit=w.unit)
                                self.assertEqual(self.state(w), state)
                            else:
                                rc.drain(None)
                                self.assert_nothing_started(w, state, ("delivery_moved",))
                        self.assert_identity_reads(seen, [False, True])

    def unusable(self, hosted: Any) -> dict[str, Callable[[Answer], Any]]:
        """Answers that prove neither the reviewed identity nor another one."""
        gitlab = hosted == "gitlab"
        fields = {"no head": ("sha" if gitlab else "headRefOid", None), "short head": ("sha" if gitlab else "headRefOid", "d" * 12),
                  "no base": ("target_branch" if gitlab else "baseRefName", ""), "unknown state": ("state", "odd"),
                  "another Change": ("iid" if gitlab else "number", 8)}

        def changed(field: str, value: Any) -> Callable[[Answer], Any]:
            def answer(real: Answer) -> Any:
                done = real()
                return subprocess.CompletedProcess(done.args, 0, json.dumps({**json.loads(done.stdout), field: value}), "")
            return answer

        def late(real: Answer) -> Any:
            raise subprocess.TimeoutExpired("forge", retry_pins.LIVE_READ_S)
        return {**{name: changed(*change) for name, change in fields.items()}, "timeout": late,
                "not JSON": lambda real: subprocess.CompletedProcess([], 0, "<html>", ""),
                "offline": lambda real: subprocess.CompletedProcess([], 1, "", "HTTP 502")}

    def test_an_unusable_last_read_rolls_back_and_is_retried_until_it_can_be_read(self):
        for hosted in self.FORGES:
            for name, answer in self.unusable(hosted).items():
                with self.subTest(name, hosted=hosted), retry_world(hosted=hosted) as w:
                    w.commit()
                    state = self.state(w)
                    with watched_forge(w, answer) as seen:
                        self.assertEqual([o.disposition for o in rc.drain(None)], ["retrying"])
                    self.assert_identity_reads(seen, [False, True])
                    self.assertEqual(self.state(w), state)
                    self.assertEqual((self.last(w)["within_target"], self.last(w)["action"]), (False, {}))
                    self.assertIsNotNone(w.schedule()["due_at"])
                    w.make_due()
                    self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])
                    w.make_due()
                    self.assertEqual(rc.drain(None), [])
                    self.assertEqual((len(w.cards() - state[0]), w.charged()), (1, state[2] + 1))

    def test_a_last_read_that_stays_unusable_is_escalated_without_a_card(self):
        with retry_world(hosted=True) as w:
            w.commit()
            state = self.state(w)
            with watched_forge(w, self.unusable(True)["timeout"]) as seen:
                for _ in range(rn.ESCALATE_AFTER):
                    w.make_due()
                    rc.drain(None)
            self.assert_identity_reads(seen, [False, True] * rn.ESCALATE_AFTER)
            self.assertEqual((self.last(w)["disposition"], self.state(w)), ("escalated", state))

    def test_a_workstream_on_an_integration_branch_asks_no_forge(self):
        for hosted in self.FORGES:
            for by_hand in (False, True):
                for moved in (False, True):
                    with self.subTest(hosted=hosted, by_hand=by_hand, moved=moved), retry_world(hosted=hosted, bound=True) as w:
                        w.commit()
                        state = self.state(w)
                        change = (lambda: w.advance("a = 999\n")) if moved else (lambda: None)
                        with watched_forge(w) as seen, racing(build, "create_admitted_task", change), \
                                self.assertRaises(ValueError) if by_hand and moved else contextlib.nullcontext():
                            if by_hand:
                                spawn_build_card(REPO, WS, "By hand", "Fix", unit=w.unit)
                            else:
                                rc.drain(None)
                        self.assertEqual(seen, [])
                        if moved:
                            self.assertEqual(self.state(w), state)
                        else:
                            self.assertEqual(len(w.cards() - state[0]), 1)
                            self.assertEqual([t for n, t in self.state(w)[1].items() if n not in state[1]], [w.head])


class TestMergeOnlyDelivery(unittest.TestCase):
    """The newest reviewed Build only merged the base: its head is the delivery, the repair Build before it the scope."""

    def reviewed_round(self, fx: Any, source: str, head: str) -> None:
        from factonio import trail
        from factonio.verification.review_correction import REVIEWED_BASE

        header = merged.CHANGE + f"- Expected HEAD SHA: `{head}`\n"
        _seed([{**card(name, lane, 0, header=header), "created_at": at, "parents": (source,)}
               for name, lane, at in (("t_vc", "code", 4000000000), ("t_vb", "behavior", 4000000001))],
              {"t_vc": [run("reject", [merged.FINDING], head_sha=head)], "t_vb": [run("pass", [], head_sha=head)]})
        trail.log_decision("spawn_verify", workstream=WS, repo_slug=merged.REPO, phase="verify", card_id=source, result="spawned",
                           evidence={"pr_number": merged.PR, "head_sha": head, "unit": "u1", "verify_code_task_id": "t_vc",
                                     "verify_behavior_task_id": "t_vb", "rigor": "standard", REVIEWED_BASE: "main"})

    def decide(self, reviewed: bool) -> str:
        """The assessment of the round and the owner's committed ``complete_fix`` on it; the decision's id."""
        from factonio import trail
        from factonio.foundation.host_bindings import retry_follow_up
        from factonio.orchestrator.retry_review import review_retry_terms
        from factonio.repos import get_repo
        from factonio.verification import retry_assessment as ra

        with self.assertRaises(ValueError):
            spawn_build_card(merged.REPO, WS, "Again", "x", unit="u1")
        ((assess, body),) = merged.sql("SELECT id, body FROM tasks WHERE title LIKE '[assess]%'")
        _complete(assess, {"outcome": "complete_fix", "why": "w", "recommendation": "r",
                           "inventory": [item(*ra.ledger_open_code_ids(body), fix="total it")]})
        args = (merged.REPO, WS, "u1", assess, "complete_fix")
        enrolling = retry_follow_up().pin(get_repo(merged.REPO) or {}, WS, "u1", "complete_fix", board=None)
        run_id = merged.sql("SELECT MAX(id) FROM task_runs WHERE task_id = ?", assess)[0][0]
        row = review_retry_terms(*args, run_id) if reviewed else retry_limit.validate_retry_decision(*args, "ok")
        decision_id = trail.new_decision_id()
        trail.log_decision_once("retry_limit_decision", row_id=decision_id, workstream=WS, repo_slug=row["repo_slug"],
                                phase="build", card_id=assess, actor="human", why="ok", evidence=row["evidence"], result="recorded",
                                existing=enrolling(lambda conn: None, decision_id, row["evidence"].get("reviewed")))
        return decision_id

    def test_a_merged_head_is_continued_in_the_scope_of_the_assessed_repair(self):
        for newest in ("repair", "merge-only", "two merge-only"):
            for reviewed in (False, True):
                tasks, runs = used_builds(2)
                with self.subTest(newest, reviewed=reviewed), \
                        fixture(merged.CONFLICT, tasks=tasks, runs=runs, max_retries=1) as fx, \
                        mock.patch("factonio.repos._run_gh", fx.forge):
                    _mode("feature")
                    source, head = "t_b1", fx.ref(merged.BRANCH)
                    for n in range(("repair", "merge-only", "two merge-only").index(newest)):
                        source, head = merged.admit(fx, f"mo-{n}", source)
                    self.reviewed_round(fx, source, head)
                    decision_id, before = self.decide(reviewed), set(merged.cards())
                    live = mock.Mock(state="open", head_sha=head, base_branch="main")
                    with mock.patch.object(retry_pins, "inspect_forge_change_identity", return_value=live):
                        self.assertEqual([(o.disposition, o.detail) for o in rc.drain(None)],
                                         [("queued", "the first action this decision allows exists")])
                    (made,) = set(merged.cards()) - before
                    title, body = merged.sql("SELECT title, body FROM tasks WHERE id = ?", made)[0]
                    self.assertEqual(title, "[build] t_b1")
                    self.assertIn("The scope stays that of Build Card `t_b1`", body)
                    self.assertIn(f"- Retry continuation: `automatic` of `{merged.REPO}#{merged.PR}@{head}`\n", body)
                    self.assertIn("total it", body)
                    self.assertEqual(observations(decision_id)[-1]["evidence"]["within_target"], True)

    def test_a_different_repair_build_after_the_review_still_starts_nothing(self):
        tasks, runs = used_builds(2)
        with fixture(merged.CONFLICT, tasks=tasks, runs=runs, max_retries=1) as fx, mock.patch("factonio.repos._run_gh", fx.forge):
            _mode("feature")
            source, head = merged.admit(fx, "mo-1")
            self.reviewed_round(fx, source, head)
            self.decide(True)
            _seed([{**card("t_b9", "build", 0), "created_at": 4000000100}], {})
            before = merged.cards()
            self.assertEqual([o.disposition for o in rc.drain(None)], ["stale"])
            self.assertEqual(merged.cards(), before)


class TestHandoffEvidence(BindingCase):
    def test_a_handoff_never_borrows_a_later_recommendation(self):
        for when, owner, name in (("before the check", rc, "require_current"), ("after the check", rc, "preflight_card_creation"),
                                  ("after the outcome", rc, "_card_facts")):
            with self.subTest(when), retry_world(choice="verification_problem", unit=None) as w:
                accepted, before = w.outcome()["recommendation"], w.cards()
                w.commit()
                with racing(owner, name, partial(w.correct_assessment, LATER)):
                    rc.drain(None)
                seen = self.last(w)
                self.assertEqual(w.cards(), before)
                self.assertNotIn(LATER, str(seen))
                self.assertEqual(seen.get("handoff", {}).get("repair_needed"), accepted if seen["disposition"] == "handoff" else None)
                self.assertEqual(seen["disposition"], "stale" if when == "before the check" else "handoff")


class TestPublicReport(unittest.TestCase):
    """`tests.retry_continuation_probe` shows what a Card carries, not only its section titles."""

    def report(self, mode: str, choice: str) -> tuple[dict[str, Any], dict[str, Any]]:
        report = observe("restart", unit="u1", mode=mode, choice=choice, driver="local")
        (made,) = report["observations"][-1]["new_cards"]
        self.assertNotIn(os.environ.get("TMPDIR") or "/tmp", str(report), "no path of the disposable home")
        return report["input"]["expected"], made["content"]

    def test_the_content_of_each_first_action_equals_what_was_recorded(self):
        for mode, choice in (("feature", "complete_fix"), ("quick", "different_approach"), ("feature", "different_approach")):
            with self.subTest(mode=mode, choice=choice):
                expected, content = self.report(mode, choice)
                self.assertEqual(content["binding_direction"], expected["binding_direction"])
                self.assertEqual((content["rationale_anywhere"], content["promise_digest"]),
                                 (choice == "complete_fix" and expected["owner_rationale"] in str(content), expected["promise_digest"]))
                self.assertEqual(content["promise_digest"] is None, (mode, choice) != ("feature", "different_approach"))
                for found in expected["open_findings"]:
                    self.assertIn(found["issue"], str(content["finding_evidence"][found["id"]]))
                if choice == "complete_fix":
                    for fix in expected["assessment"]["inventory"]:
                        self.assertIn(fix["fix"], content["fix_inventory"])
                        self.assertEqual(set(fix["finding_ids"]), set(content["mandatory_findings"]))
                    self.assertTrue(content["correction_report_owed"])


    def test_a_lost_reply_is_recovered_for_every_effect(self):
        for mode, choices in (("feature", CHOICES[1:]), ("quick", ("different_approach", "verification_problem"))):
            for choice in choices:
                with self.subTest(mode=mode, choice=choice):
                    seen = observe("lost-reply", unit="u1", mode=mode, choice=choice, driver="local")["observations"]
                    handoff = choice == "verification_problem"
                    self.assertEqual([(len(o["new_cards"]), len(o["outcomes"])) for o in seen[1:]],
                                     [(0, 1)] * 3 if handoff else [(1, 0), (1, 1), (1, 1)])
                    self.assertEqual(seen[-1]["state"], "handoff" if handoff else "queued")

    def test_an_overlap_leaves_one_action_for_every_effect(self):
        directed = "different_approach", "verification_problem"
        for mode, choices in (("feature", ("spec_conflict", "verification_problem")), ("quick", directed)):
            for choice in choices:
                with self.subTest(mode=mode, choice=choice):
                    last = observe("overlap", unit="u1", mode=mode, choice=choice, driver="local")["observations"][-1]
                    self.assertEqual(len(last["new_cards"]), 0 if choice == "verification_problem" else 1)


class TestRaceHelper(unittest.TestCase):
    """The overlap tests and probes fail on any actor that fails or hangs, whatever the others did."""

    def test_only_a_refused_request_by_hand_may_fail(self):
        def refused() -> None:
            raise ValueError("another action exists")

        def broken() -> None:
            raise RuntimeError("actor broke")

        def nested() -> None:
            inner = threading.Thread(target=broken)
            inner.start()
            inner.join()

        def unrecorded() -> None:
            rc._log.warning("could not be recorded")
        release = threading.Event()
        self.addCleanup(release.set)
        race(lambda: ["queued"], by_hand=[refused])
        for name, drains, by_hand in (("drain", [broken], [refused]), ("by hand", [lambda: None], [broken]),
                                      ("refused drain", [refused], []), ("nested thread", [nested], []),
                                      ("unrecorded", [unrecorded], []), ("failed check", [lambda: ["retrying"]], []),
                                      ("hung", [release.wait], [])):
            with self.subTest(name), self.assertRaisesRegex(AssertionError, "did not end cleanly"):
                race(*drains, by_hand=by_hand, timeout=1 if name == "hung" else 30)


class TestSpecificationIdentity(BindingCase):
    DAMAGE = {"invalid UTF-8": b"\xff not text", "NUL": b"a\x00b", "oversize": b"a" * ((1 << 20) + 1)}

    def test_an_unreadable_specification_proves_nothing_and_a_readable_or_absent_one_does(self):
        from factonio.config.config import spec_file_path

        for name, raw in {**self.DAMAGE, "readable": b"# Promise\n", "absent": None}.items():
            with self.subTest(name), retry_world() as w:
                spec_file_path(WS).unlink(missing_ok=True)
                if raw is not None:
                    spec_file_path(WS).write_bytes(raw)
                before = w.cards()
                w.commit()
                rc.drain(None)
                seen = self.last(w)
                if name in self.DAMAGE:
                    self.assertEqual((seen["disposition"], w.cards()), ("unproven", before))
                    self.assertIn("repair", seen["release"])
                    self.assertIn("spec.md cannot be read whole", observations(w.decision_id)[-1]["why"])
                else:
                    self.assertEqual((seen["disposition"], len(w.cards() - before)), ("queued", 1))

    def test_a_specification_damaged_after_the_decision_is_retried_and_continues_once_repaired(self):
        from factonio.config.config import spec_file_path

        with retry_world() as w:
            spec_file_path(WS).write_text("# Promise\n", encoding="utf-8")
            w.commit()
            before = w.cards()
            spec_file_path(WS).write_bytes(b"\xff")
            self.assertEqual([o.disposition for o in rc.drain(None)], ["retrying"])
            self.assertEqual(w.cards(), before)
            spec_file_path(WS).write_text("# Promise\n", encoding="utf-8")
            w.make_due()
            self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])
            self.assertEqual(len(w.cards() - before), 1)


class TestRouteRecovery(BindingCase):
    def failing(self) -> Any:
        from hermes_cli import kanban_db_notify

        return mock.patch.object(kanban_db_notify, "add_notify_sub", side_effect=sqlite3.OperationalError("database is locked"))

    def test_a_route_that_could_not_be_stored_is_stored_later_on_the_same_card(self):
        with retry_world() as w:
            w.commit()
            before = w.cards()
            with self.failing():
                self.assertEqual([(o.disposition, o.reason) for o in rc.drain(None)], [("queued", rn.ROUTE_RETRYING)])
            (made,) = w.cards() - before
            charged = w.charged()
            self.assertEqual((rows(SUBSCRIBERS, made), self.last(w)["action"]["completion_routing"]), ([], "failed"))
            self.assertTrue(self.last(w)["within_target"], "the Card itself was in time")
            w.make_due()
            self.assertEqual(drain_in_new_process(), ["queued"])
            self.assertEqual(rows(SUBSCRIBERS, made), [{"platform": "local", "chat_id": SESSION}])
            self.assertEqual((w.cards() - before, w.charged(), w.schedule()["due_at"]), ({made}, charged, None))
            self.assertEqual(self.last(w)["action"]["completion_routing"], "recorded")

    def test_a_route_that_stays_unstored_is_escalated_and_closed_by_its_recovery(self):
        with retry_world() as w:
            w.commit()
            before = w.cards()
            with self.failing():
                for _ in range(rn.ESCALATE_AFTER):
                    w.make_due()
                    rc.drain(None)
            self.assertEqual((observations(w.decision_id)[-1]["result"], self.last(w)["responsible"]), ("escalated", rn.PM))
            self.assertEqual(len(w.cards() - before), 1)
            self.assertEqual(open_escalations(w), 1)
            w.make_due()
            rc.drain(None)
            self.assertEqual((open_escalations(w), w.schedule()["due_at"], len(w.cards() - before)), (0, None, 1))

    def test_a_card_that_finished_meanwhile_owes_no_route(self):
        with retry_world() as w:
            w.commit()
            before = w.cards()
            with self.failing():
                rc.drain(None)
                (made,) = w.cards() - before
                edit("UPDATE tasks SET status = 'done' WHERE id = ?", made)
                w.make_due()
                rc.drain(None)
            self.assertEqual((self.last(w)["action"]["completion_routing"], w.schedule()["due_at"]), ("missed", None))

    def finish(self, before: set[str]) -> None:
        """The new Card ends as a worker ends it."""
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        (made,) = {r["id"] for r in rows("SELECT id FROM tasks")} - before
        with connect_closing() as conn:
            self.assertTrue(kanban_db.complete_task(conn, made, result="done"))

    def test_a_card_that_ended_right_before_its_subscription_was_stored_is_missed(self):
        from hermes_cli import kanban_db_notify

        for when in ("at creation", "at a later check"):
            with self.subTest(when), retry_world() as w:
                w.commit()
                before = w.cards()
                if when != "at creation":
                    with self.failing():
                        rc.drain(None)
                    w.make_due()
                with racing(kanban_db_notify, "add_notify_sub", partial(self.finish, before)):
                    self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])
                (made,) = w.cards() - before
                self.assertEqual(len(rows(SUBSCRIBERS, made)), 1)
                self.assertEqual((self.last(w)["action"]["completion_routing"], w.schedule()["due_at"]), ("missed", None))

    def test_a_card_that_ended_after_its_subscription_was_stored_is_heard(self):
        with retry_world() as w:
            w.commit()
            before = w.cards()
            with racing(rc, "_card_facts", partial(self.finish, before)):
                rc.drain(None)
            self.assertEqual(self.last(w)["action"]["completion_routing"], "recorded")

    def test_no_driver_is_ever_inferred(self):
        for driver in ("none", "ambiguous"):
            with self.subTest(driver), retry_world(driver=driver) as w, self.failing() as add:
                w.commit()
                before = w.cards()
                rc.drain(None)
                (made,) = w.cards() - before
                self.assertEqual((add.call_count, rows(SUBSCRIBERS, made), w.schedule()["due_at"]), (0, [], None))
                self.assertEqual(self.last(w)["action"]["completion_routing"], "none proven")


def open_escalations(w: RetryWorld) -> int:
    return sum(f["kind"] == "unclosed_escalation" for f in audit_trail_evidence(workstream=WS)["findings"])


class TestEscalationClosure(BindingCase):
    def test_a_recovery_closes_its_own_escalation_and_no_other(self):
        from factonio import trail

        with retry_world(hosted=True) as w:
            w.commit()
            other = trail.log_decision("review", workstream=WS, repo_slug="acme-svc", phase="gate", card_id=w.assessment_id,
                                       result="escalated", why="something else")
            forge = w.forge
            assert forge is not None
            views = dict(forge.views)
            forge.views.clear()
            forge.prs.clear()
            for _ in range(rn.ESCALATE_AFTER):
                w.make_due()
                rc.drain(None)
            self.assertEqual((observations(w.decision_id)[-1]["result"], open_escalations(w)), ("escalated", 2))
            forge.views.update(views)
            forge.prs.update(views)
            w.make_due()
            self.assertEqual([o.disposition for o in rc.drain(None)], ["queued"])
            left = [f for f in audit_trail_evidence(workstream=WS)["findings"] if f["kind"] == "unclosed_escalation"]
            self.assertEqual(len(left), 1, left)
            self.assertIn(other["id"], str(left[0]))


if __name__ == "__main__":
    unittest.main()
