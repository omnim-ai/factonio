"""Unit `retry-continuation` (#849): one answer about a decision's first action, for every caller.

A request by hand, the drain, a replayed key and a recovery after a crash all ask `retry_pins` what the decision approved,
whether it still holds and whether it was used. Each case here changes one recorded fact through the public host or a real
Git ref and counts what is left: Cards, branches, charged Retries, subscriptions and the public Trail.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import sqlite3
import time
import unittest
from datetime import datetime, timezone
from functools import partial
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests._retry_world import (
    BRANCH, CODE, SESSION, ContinuationCase, RetryWorld, drain_in_new_process, edit, observations, retry_world, rows, trail,
)
from tests._harness_fixtures import _git
from tests.test_findings_ledger import REPO, WS
from tests.test_orchestrator_unit_guards import _run_cli
from factonio import trail as store  # src/ is on the path by now
from factonio.config.config import spec_file_path
from factonio.foundation.retry_decision import DECIDE_AGAIN
from factonio.orchestrator import finding_retry, retry_pins, spawn_build_card, spawn_verification_pair
from factonio.orchestrator import retry_continuation as rc
from factonio.trail import trail_db_path
from factonio.verification import retry_wake_notice as rn

OTHER = "Another repair, from a later correction"
SUBS = "SELECT platform, chat_id, delivery_mode FROM kanban_notify_subs WHERE task_id = ? ORDER BY chat_id"
DRIVER = {"platform": "local", "chat_id": SESSION, "delivery_mode": "notify+wake"}
EFFECTS: tuple[dict[str, Any], ...] = (
    {}, {"mode": "quick", "choice": "different_approach"}, {"choice": "different_approach"}, {"choice": "spec_conflict", "unit": None})


def body_of(card_id: str) -> str:
    return str(rows("SELECT body FROM tasks WHERE id = ?", card_id)[0]["body"])


def correct(card_id: str, **fields: Any) -> None:
    """The host's public edit of a Card."""
    from hermes_cli.kanban_db import edit_task
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        assert edit_task(conn, card_id, **fields)


def rewrite(card_id: str, old: str, new: str) -> None:
    text = body_of(card_id)
    assert old in text, old
    correct(card_id, body=text.replace(old, new))


def subscribe(card_id: str, chat: str) -> None:
    from hermes_cli.kanban_db_connect import connect_closing
    from hermes_cli.kanban_db_notify import add_notify_sub

    with connect_closing() as conn:
        add_notify_sub(conn, task_id=card_id, platform="local", chat_id=chat, notifier_profile="default", delivery_mode="notify+wake")


class ProofCase(ContinuationCase):
    def by_hand(self, w: RetryWorld, **request: Any) -> str:
        return str(w.by_hand(**request)["task_id"])

    def state(self, w: RetryWorld) -> tuple[Any, ...]:
        return w.cards(), w.branches(), w.charged(), rows("SELECT task_id, platform, chat_id FROM kanban_notify_subs ORDER BY 1, 3")

    def drain(self, w: RetryWorld) -> list[tuple[str, str]]:
        w.make_due()
        return [(o.disposition, o.reason) for o in rc.drain(None)]

    def made(self, w: RetryWorld, before: set[str]) -> str:
        (card_id,) = w.cards() - before
        return card_id


class TestCorrectedEvidence(ProofCase):
    """A correction of the decided assessment, on its same run, ends what was approved for every caller alike."""

    @staticmethod
    def inventory(w: RetryWorld) -> None:
        meta = w.outcome()
        correct(w.assessment_id, result="corrected", metadata={**meta, "inventory": [{**i, "fix": OTHER} for i in meta["inventory"]]})

    def test_neither_order_creates_work_or_spends_a_retry(self):
        changes: dict[str, Callable[[RetryWorld], Any]] = {
            "recommendation": lambda w: w.correct_assessment(OTHER), "inventory": self.inventory}
        for kwargs in EFFECTS:
            for name, change in changes.items():
                if name == "inventory" and kwargs:
                    continue
                for reviewed in (False, True):
                    for first in ("by hand", "automatic"):
                        with self.subTest(name, first=first, reviewed=reviewed, **kwargs), retry_world(**kwargs) as w:
                            w.commit(reviewed=reviewed)
                            change(w)
                            state = self.state(w)
                            if first == "automatic":
                                self.assertEqual(self.drain(w), [("stale", "evidence_changed")])
                            with self.assertRaisesRegex(ValueError, "the assessment was edited"):
                                self.by_hand(w)
                            self.drain(w)
                            self.assertEqual((self.state(w), self.last(w)["reason"], self.last(w)["within_target"]),
                                             (state, "evidence_changed", False))

    def test_an_unchanged_request_by_hand_is_the_reviewed_action_and_a_restored_one_too(self):
        for kwargs in EFFECTS:
            for restored in (False, True):
                with self.subTest(restored=restored, **kwargs), retry_world(**kwargs) as w:
                    w.commit()
                    cards, tips, charged, _ = self.state(w)
                    if restored:
                        w.correct_assessment(OTHER)
                        w.correct_assessment(w.outcome()["recommendation"])
                    self.by_hand(w)
                    made, builds = self.made(w, cards), kwargs.get("mode") == "quick" or not kwargs
                    self.assertIn(f"- Retry continuation: `manual` of `{BRANCH}@{w.head}`\n", body_of(made))
                    self.assertEqual([t for n, t in w.branches().items() if n not in tips], [w.head] if builds else [])
                    self.assertEqual(w.charged(), charged + builds)
                    self.assertEqual(self.drain(w), [("queued", "first_action")])
                    self.assertEqual((self.last(w)["origin"], self.last(w)["within_target"]), ("manual", False))

    def test_a_reviewed_decision_used_by_hand_after_a_rerun_still_follows_what_was_reviewed(self):
        changes: dict[str, Optional[Callable[[RetryWorld], Any]]] = {
            "only the run": None, "a moved delivery": lambda w: w.advance("a = 9\n"),
            "an edited accepted run": lambda w: edit("UPDATE task_runs SET metadata = replace(metadata, 're-read a', 'drop a') WHERE id = "
                                                     "(SELECT MIN(id) FROM task_runs WHERE task_id = ?)", w.assessment_id)}
        for name, change in changes.items():
            with self.subTest(name), retry_world() as w:
                w.commit(reviewed=True)
                w.rerun()
                cards, tips, *_ = self.state(w)
                if change is None:
                    self.by_hand(w)
                    self.assertIn("re-read a on every request", body_of(self.made(w, cards)))
                    self.assertEqual([t for n, t in w.branches().items() if n not in tips], [w.head], "from the reviewed commit")
                    continue
                change(w)
                state = self.state(w)
                with self.assertRaises(ValueError):
                    self.by_hand(w)
                self.assertEqual(self.state(w), state)


class TestDamagedCard(ProofCase):
    """A Card whose text no longer proves the action has used it all the same: nothing repeats it, nothing credits it."""

    BUILD = {"decision": ("- Retry decision:", "- Earlier decision:"), "delivery": ("- Retry continuation:", "- Earlier note:"),
             "seed": (f"- Seed branch: `{BRANCH}`", "- Seed branch: `main`"), "inventory": ("## Fix Inventory", "## Notes"),
             "owed": ("- Mandatory findings:", "- Other findings:")}
    AMENDMENT = {"decision": ("- Amendment for decision:", "- Earlier decision:"), "change": ("- Current Change:", "- Older Change:"),
                 "direction": ("## Owner Decision", "## Notes")}

    def test_an_interrupted_or_observed_action_is_neither_repeated_nor_credited(self):
        for kwargs, damages in (({}, self.BUILD), ({"choice": "different_approach"}, self.AMENDMENT)):
            for name, damage in damages.items():
                for observed in (False, True):
                    with self.subTest(name, observed=observed, **kwargs), retry_world(**kwargs) as w:
                        w.commit()
                        before = w.cards()
                        if observed:
                            self.drain(w)
                        else:
                            drain_in_new_process("amendment" if kwargs else "build")
                        made = self.made(w, before)
                        rewrite(made, *damage)
                        cards, tips, *_ = self.state(w)
                        for request in ({}, {} if kwargs else {"idempotency_key": "another-key"}):
                            with self.assertRaises(ValueError):
                                self.by_hand(w, **request)
                        self.drain(w)
                        self.assertEqual((w.cards(), w.branches()), (cards, tips))
                        self.assertEqual(sum(self.names_unit_work(c) for c in w.cards() - before), 1)
                        seen = self.last(w)
                        self.assertEqual((seen["disposition"], seen["within_target"]), ("queued", True) if observed else ("conflict", False))

    @staticmethod
    def names_unit_work(card_id: str) -> bool:
        return "- Unit: `u1`" in body_of(card_id)

    def test_a_build_by_hand_that_lost_its_stamp_before_the_trail_knew_it_is_not_repeated(self):
        from factonio.orchestrator import build

        for key in (None, "my-key"):
            with self.subTest(key), retry_world() as w:
                w.commit()
                before = w.cards()
                with mock.patch.object(build, "record_transition", side_effect=RuntimeError("power cut")), self.assertRaises(RuntimeError):
                    self.by_hand(w, idempotency_key=key)
                rewrite(self.made(w, before), "- Retry decision:", "- Earlier decision:")
                state = self.state(w)
                for again in (None, "my-key", "new-key"):
                    with self.assertRaises(ValueError):
                        self.by_hand(w, idempotency_key=again)
                self.assertEqual(self.drain(w)[0][0], "stale" if key else "conflict")
                self.assertEqual(self.state(w)[:2], state[:2])

    def test_an_intact_winner_stays_used_when_archived(self):
        with retry_world() as w:
            w.commit()
            drain_in_new_process("build")
            before = w.cards()
            edit("UPDATE tasks SET status = 'archived' WHERE title LIKE '[build]%' AND status = 'ready'")
            for key in (None, f"retry-continuation:{w.decision_id}"):
                with self.assertRaises(ValueError):
                    self.by_hand(w, idempotency_key=key)
            self.assertEqual(self.drain(w), [("queued", "first_action")])
            self.assertEqual(w.cards(), before)


FORGES: tuple[Any, ...] = (False, True, "gitlab")
MOVES: dict[str, Callable[[RetryWorld], Any]] = {
    "head": lambda w: w.advance("a = 9\n") if w.local else w.publish(head_sha="d" * 40),
    "base": lambda w: w.publish(baseRefName="release"),
    "unreadable": lambda w: mock.patch.object(rc, "live_delivery", side_effect=OSError("offline")).start()}


def where(w: RetryWorld) -> str:
    return f"{BRANCH if w.local else f'{REPO}#7'}@{w.head}"


def newer_round(w: RetryWorld) -> None:
    w.verified(w.build_id, "new-rule", {"branch": BRANCH, "base_branch": "main"} if w.local else {"pr_number": 7})


def archive_build(w: RetryWorld) -> None:
    edit("UPDATE tasks SET status = 'archived' WHERE id = ?", w.build_id)


class TestFinalObservation(ProofCase):
    """The live delivery is the last thing checked before a first action commits. What moves after it is reported, not followed."""

    def observed(self, w: RetryWorld, move: str) -> Any:
        """``move`` right after the last matching observation, before the Card commits."""
        real = retry_pins.record_admission

        def then(*args: Any) -> None:
            real(*args)
            MOVES[move](w)
        self.addCleanup(mock.patch.stopall)
        return mock.patch.object(retry_pins, "record_admission", then)

    def test_a_move_after_the_observation_keeps_the_admitted_action_and_is_reported(self):
        for kwargs, hosted, move, first in itertools.product(EFFECTS, FORGES, MOVES, ("automatic", "by hand")):
            if move == "base" and not hosted or move == "unreadable" and kwargs:
                continue
            with self.subTest(move, first=first, hosted=hosted, **kwargs), retry_world(hosted=hosted, **kwargs) as w:
                w.commit()
                cards, tips, charged, _ = self.state(w)
                with self.observed(w, move):
                    self.drain(w) if first == "automatic" else self.by_hand(w)
                made, builds = self.made(w, cards), w.mode == "quick" or w.choice == "complete_fix"
                if first == "by hand":
                    self.drain(w)
                mock.patch.stopall()
                seen = self.last(w)
                self.assertIn(f"of `{where(w)}`\n", body_of(made), "bound to what was reviewed")
                self.assertEqual([t for n, t in w.branches().items() if n not in tips], [w.head] if builds and w.local else [])
                self.assertEqual((seen["disposition"], seen["within_target"], w.charged()), ("queued", first == "automatic", charged + builds))
                self.assertEqual([seen["admitted"][k] for k in ("card_id", "delivery", "base_branch")], [made, where(w), "main"])
                reviewed, now = seen["drift"]["reviewed"], seen["drift"]["observed"]
                self.assertEqual((reviewed, now is None), ({"head_sha": w.head, "base_branch": "main"}, move == "unreadable"))
                self.assertFalse(now and reviewed.items() <= now.items())
                state = self.state(w)
                with self.assertRaises(ValueError) if builds else contextlib.nullcontext():
                    self.by_hand(w, **({"idempotency_key": "again"} if builds else {}))
                self.assertEqual((self.drain(w), self.state(w)), ([], state), "neither repeated nor followed")

    def test_a_delivery_that_stays_or_that_its_own_worker_moved_is_no_drift(self):
        for started in (False, True):
            with self.subTest(started=started), retry_world() as w:
                w.commit()
                before = w.cards()
                drain_in_new_process("build")
                if started:
                    edit("INSERT INTO task_runs (task_id, status, started_at) VALUES (?, 'running', 5)", self.made(w, before))
                    MOVES["head"](w)
                self.assertEqual((self.drain(w), self.last(w)["drift"]), ([("queued", "first_action")], None))

    def test_stored_evidence_is_checked_first_and_what_is_recorded_during_the_last_read_starts_over(self):
        changes: tuple[tuple[Callable[[], Any], tuple[str, str]], ...] = (
            (lambda: store.log_decision("note", workstream=WS, repo_slug="acme-svc", result="ok", why="w"), ("queued", "first_action")),
            (lambda: spec_file_path(WS).write_text("# Other\n", encoding="utf-8"), ("stale", "evidence_changed")))
        for kwargs, (change, then) in itertools.product(EFFECTS, changes):
            with self.subTest(then=then, **kwargs), retry_world(**kwargs) as w:
                w.commit()
                cards, order = w.cards(), list[str]()

                def step(name: str, real: Any, order: list[str] = order, change: Any = change) -> Any:
                    def call(*args: Any, **kw: Any) -> Any:
                        out = real(*args, **kw)
                        order.append(name)
                        if len(order) == 4:  # stored and live before the transaction, then stored and live inside it
                            change()
                        return out
                    return mock.patch.object(retry_pins, name, call)
                with step("require_current", retry_pins.require_current), step("require_live_delivery", retry_pins.require_live_delivery):
                    self.assertEqual(self.drain(w), [("retrying", "transient")])
                self.assertEqual((order, w.cards()), (["require_current", "require_live_delivery"] * 2, cards))
                self.assertEqual((self.drain(w), len(w.cards() - cards)), ([then], then[0] == "queued"))

    def test_only_the_recorded_admission_proves_a_card(self):
        for kwargs in EFFECTS:
            action = "amendment" if kwargs and "mode" not in kwargs else "build"
            for crash, kept in (("admission", ""), (action, None), (action, '{"card_id": "t_other"}')):
                with self.subTest(crash, kept=kept, **kwargs), retry_world(**kwargs) as w:
                    w.commit()
                    cards = w.cards()
                    drain_in_new_process(crash)
                    if crash == "admission":  # lost right before the commit: there is no Card, and one follows
                        self.assertEqual((w.cards(), self.drain(w)), (cards, [("queued", "first_action")]))
                        self.assertEqual(self.last(w)["admitted"]["card_id"], self.made(w, cards))
                        continue
                    with contextlib.closing(sqlite3.connect(trail_db_path())) as conn, conn:
                        conn.execute("UPDATE retry_continuations SET admitted_json = ?", (kept,))
                    made, state = self.made(w, cards), self.state(w)[:3]
                    with self.assertRaises(ValueError):
                        self.by_hand(w)
                    self.assertEqual((self.drain(w), self.state(w)[:3]), ([("conflict", "other_action")], state))
                    self.assertEqual((self.last(w)["within_target"], self.last(w)["action"]["card_id"]), (False, made))


class TestIncompleteEvidence(ProofCase):
    """A decision recorded while its Specification could not be read starts nothing, however whole the records are later."""

    def test_neither_order_starts_or_certifies_anything_and_the_review_stays_on_record(self):
        for kwargs, hosted, change, first in itertools.product(EFFECTS, FORGES, (None, MOVES["head"], newer_round, archive_build),
                                                               ("automatic", "by hand")):
            with self.subTest(change=change, first=first, hosted=hosted, **kwargs), retry_world(hosted=hosted, **kwargs) as w:
                with w.unreadable_spec():
                    w.commit()
                if change is not None:
                    change(w)
                state = self.state(w)
                if first == "automatic":
                    self.assertEqual(self.drain(w), [("unproven", "missing_proof")])
                routed = {"seed_branch": BRANCH, "base_branch": "main"} if w.local and not kwargs else {}
                for route in ({}, {"idempotency_key": "k"}, routed):
                    with self.assertRaises(ValueError):
                        self.by_hand(w, **route)
                self.drain(w)
                seen = self.last(w)
                self.assertEqual((self.state(w), seen["disposition"], seen["within_target"]), (state, "unproven", False))
                self.assertEqual([seen[k] for k in ("reviewed_delivery", "reviewed_base", "release")], [where(w), "main", DECIDE_AGAIN])
                self.assertTrue(seen["review"] and "spec.md cannot be read whole" in str(seen["missing_proof"]))

    def test_work_that_exists_under_it_is_a_conflict_and_a_lost_card_is_not_repeated(self):
        for lost in (False, True):
            with self.subTest(lost=lost), retry_world() as w:
                with w.unreadable_spec():
                    w.commit()
                if lost:
                    store.log_decision("spawn_build", workstream=WS, repo_slug="acme-svc", phase="build", card_id="t_x", result="spawned",
                                       evidence={"unit": "u1", "retry_decision_id": w.decision_id})
                else:
                    edit("INSERT INTO tasks (id, title, body, status, tenant, assignee, skills, created_at) SELECT 't_x', title, replace(body, "
                         "'- Default branch:', '- Retry decision: `' || ? || '`' || char(10) || '- Default branch:'), 'ready', tenant, assignee, "
                         "skills, 9000000000 FROM tasks WHERE id = ?", w.decision_id, w.build_id)
                state = self.state(w)[:2]
                with self.assertRaises(ValueError):
                    self.by_hand(w)
                self.assertEqual((self.drain(w), self.state(w)[:2]), ([("conflict", "card_missing" if lost else "other_action")], state))

    def test_an_archived_reviewed_build_is_continued_and_a_newer_round_at_its_commit_is_not(self):
        for kwargs, newer, first in itertools.product(EFFECTS, (False, True), ("automatic", "by hand")):
            with self.subTest(newer=newer, first=first, **kwargs), retry_world(**kwargs) as w:
                w.commit()
                if newer:
                    newer_round(w)
                archive_build(w)
                before = w.cards()
                if first == "by hand":
                    with self.assertRaisesRegex(ValueError, "a newer Verify round exists") if newer else contextlib.nullcontext():
                        self.by_hand(w)
                self.assertEqual(self.drain(w), [("stale", "evidence_changed") if newer else ("queued", "first_action")])
                self.assertEqual([f"of `{where(w)}`\n" in body_of(c) for c in w.cards() - before], [] if newer else [True])


class TestReviewProof(ProofCase):
    """The assessment, its Build, the round, its reports and the delivery are one relationship, or nothing starts."""

    @staticmethod
    def other_build(w: RetryWorld) -> None:
        rewrite(w.assessment_id, w.build_id, w.builds()[0])

    @staticmethod
    def malformed_unit(w: RetryWorld) -> None:
        text = body_of(w.assessment_id)
        correct(w.assessment_id, body=text.replace("\n", "\n- Unit: `bad unit!`\n", 1))

    @staticmethod
    def other_head(w: RetryWorld) -> None:
        correct(w.findings[-1]["id"].split("#")[0], result="corrected",
                metadata={"verdict": "reject", "head_sha": "a" * 40, "findings": [{**CODE, "rule": "r2"}]})

    @staticmethod
    def unfinished_round(w: RetryWorld) -> None:
        w.head = w.advance("a = 55\n")
        spawn_verification_pair(REPO, WS, head_sha=w.head, unit=w.unit, impl_card_id=w.build_id, branch=BRANCH, base_branch="main")

    def test_records_that_do_not_agree_start_nothing_automatically_or_by_hand(self):
        for change, unit in ((self.other_build, "u1"), (self.malformed_unit, None), (self.other_head, "u1"),
                             (self.unfinished_round, "u1")):
            for choice in ("complete_fix", "different_approach", "verification_problem"):
                with self.subTest(change.__name__, choice=choice), retry_world(choice=choice, unit=unit) as w:
                    change(w)
                    w.commit()
                    state = self.state(w)
                    self.assertEqual(self.drain(w), [("unproven", "missing_proof")])
                    if choice != "verification_problem":
                        with self.assertRaises(ValueError):
                            self.by_hand(w)
                    self.assertEqual((self.state(w), self.last(w)["within_target"]), (state, False))

    def test_a_later_reviewed_head_is_the_delivery_every_card_names(self):
        def later(w: RetryWorld) -> dict[str, Any]:
            w.head = w.advance("a = 77\n")
            return {}
        for kwargs in EFFECTS:
            with self.subTest(**kwargs), retry_world(review=later, **kwargs) as w:
                w.commit(reviewed=True)
                before = w.cards()
                self.assertEqual(self.drain(w), [("queued", "first_action")])
                body = body_of(self.made(w, before))
                self.assertIn(f"of `{BRANCH}@{w.head}`\n", body)
                if "- Current Change:" in body:
                    self.assertIn(f"- Current Change: `{BRANCH}@{w.head}`\n", body)

    def test_a_missing_base_starts_nothing_and_a_remote_one_is_enough(self):
        for name, keep in (("gone", False), ("remote only", True)):
            with self.subTest(name), retry_world() as w:
                w.commit()
                if keep:
                    _git(w.repo, "update-ref", "refs/remotes/origin/main", "refs/heads/main")
                _git(w.repo, "branch", "-m", "main", "renamed")
                state = self.state(w)
                self.assertEqual(self.drain(w), [("queued", "first_action") if keep else ("stale", "delivery_moved")])
                if not keep:
                    self.assertEqual(self.state(w), state)


class TestReplay(ProofCase):
    def test_a_replay_of_the_first_action_only_reads_it_back(self):
        for first in ("automatic", "by hand"):
            with self.subTest(first), retry_world() as w:
                w.commit()
                before, key = w.cards(), "my-key" if first == "by hand" else f"retry-continuation:{w.decision_id}"
                self.drain(w) if first == "automatic" else self.by_hand(w, idempotency_key=key)
                made, state = self.made(w, before), self.state(w)
                spawned = trail("SELECT id FROM decisions WHERE decision = 'spawn_build'")
                again = partial(self.by_hand, w, idempotency_key=key, session_id="somebody-else")
                for asked in ({}, {"base_branch": "main"}, {"base_branch": "main", "seed_branch": BRANCH}):
                    self.assertEqual(again(**asked), made)
                _git(w.repo, "branch", "other", "main")
                for asked in ({"base_branch": "release"}, {"base_branch": "main", "seed_branch": "other"}):
                    with self.assertRaisesRegex(ValueError, "contradicts the delivery"):
                        again(**asked)
                with self.assertRaisesRegex(ValueError, "another Unit"):
                    spawn_build_card(REPO, WS, "By hand", "Fix", unit="u2", idempotency_key=key)
                _git(w.repo, "branch", "-D", "other")
                self.assertEqual((self.state(w), trail("SELECT id FROM decisions WHERE decision = 'spawn_build'")), (state, spawned))

    def test_the_replay_of_an_ordinary_build_keeps_its_rules(self):
        with retry_world():
            first = spawn_build_card(REPO, WS, "Else", "Do", unit="u9", idempotency_key="plain")["task_id"]
            again = spawn_build_card(REPO, WS, "Else", "Do", unit="u9", idempotency_key="plain", session_id="late")
            self.assertEqual((again["task_id"], again["subscribed"]), (first, True))
            self.assertEqual([s["chat_id"] for s in rows(SUBS, first)], ["late"])


class TestCompletionRoute(ProofCase):
    def test_the_proven_driver_hears_whoever_won_and_an_explicit_caller_keeps_its_own(self):
        for kwargs in ({}, {"choice": "different_approach"}):
            for driver, caller, chats, routing in (("local", None, [SESSION], "recorded"), ("local", "me", ["me"], "caller"),
                                                   ("none", None, [], "none proven"), ("ambiguous", None, [], "none proven")):
                with self.subTest(driver, caller=caller, **kwargs), retry_world(driver=driver, **kwargs) as w:
                    w.commit()
                    before = w.cards()
                    self.by_hand(w, session_id=caller)
                    made = self.made(w, before)
                    self.drain(w)
                    self.assertEqual([s["chat_id"] for s in rows(SUBS, made)], chats)
                    self.assertEqual((self.last(w)["action"]["completion_routing"], self.last(w)["origin"]), (routing, "manual"))

    def test_another_subscriber_is_not_the_driver(self):
        with retry_world() as w:
            w.commit()
            before = w.cards()
            drain_in_new_process("build")
            made = self.made(w, before)
            subscribe(made, "an-observer")
            self.drain(w)
            self.assertEqual(rows(SUBS, made), [{**DRIVER, "chat_id": "an-observer"}, DRIVER])
            self.assertEqual(self.last(w)["action"]["completion_routing"], "recorded")

    def test_a_driver_that_turned_wakes_off_stays_as_it_chose(self):
        with retry_world() as w:
            w.commit()
            before = w.cards()
            with mock.patch.object(rc, "ensure_route", return_value="failed"):
                self.drain(w)
            made = self.made(w, before)
            edit("UPDATE kanban_notify_subs SET delivery_mode = 'notify' WHERE task_id = ?", made)
            self.drain(w)
            self.assertEqual((rows(SUBS, made), self.last(w)["action"]["completion_routing"]), ([{**DRIVER, "delivery_mode": "notify"}], "recorded"))


class TestHandoffGates(ProofCase):
    def close(self, w: RetryWorld) -> None:
        store.log_decision("close_workstream", workstream=WS, repo_slug="acme-svc", phase="gate", actor="human", result="done",
                           evidence={"card_ids": sorted(w.cards())})

    def test_a_pause_holds_the_handoff_and_a_closed_workstream_gets_none(self):
        with retry_world(choice="verification_problem") as w:
            w.commit()
            pause_id = w.pause()
            self.assertEqual(self.drain(w), [("held", "paused")])
            self.assertNotIn("handoff", self.last(w))
            w.resume(pause_id)
            self.assertEqual(self.drain(w), [("handoff", "verification_problem")])
        for paused in (False, True):
            with self.subTest(paused=paused), retry_world(choice="verification_problem") as w:
                w.commit()
                self.close(w)
                if paused:
                    w.pause()
                self.assertEqual(self.drain(w)[0][0], "stale")
                self.assertNotIn("handoff", self.last(w))
                self.assertIs(self.last(w)["within_target"], False)

    def test_a_product_repair_the_owner_did_not_choose_is_only_context(self):
        with retry_world() as w:
            w.correct_assessment("Change the product code, remove the cache")
            w.commit(choice="verification_problem")
            before = w.cards()
            self.assertEqual(self.drain(w), [("handoff", "verification_problem")])
            hand = self.last(w)["handoff"]
            self.assertNotIn("product code", hand["repair_needed"])
            self.assertEqual(hand["assessment_context"], {"outcome": "complete_fix", "recommendation": "Change the product code, remove the cache"})
            self.assertEqual((len(hand["affected_findings"]), w.cards()), (2, before))


class TestHonestObservation(ProofCase):
    def public(self, w: RetryWorld) -> list[dict[str, Any]]:
        code, out = _run_cli("trail", "--card", w.assessment_id, "--json")
        self.assertEqual(code, 0, out)
        return [r for r in json.loads(out)["decisions"] if r["decision"] == "retry_continuation"]

    def test_a_hold_counts_only_when_the_action_was_otherwise_ready(self):
        with retry_world() as w:
            w.commit()
            w.advance("a = 44\n")
            w.pause()
            self.assertEqual(self.drain(w), [("stale", "delivery_moved")])
            self.assertIs(self.last(w)["within_target"], False)
        with retry_world(hosted=True) as w:
            w.commit()
            w.pause()
            assert w.forge is not None
            w.forge.views.clear()
            w.forge.prs.clear()
            self.assertEqual(self.drain(w), [("held", "paused")])
            self.assertIs(self.last(w)["within_target"], False, "nobody could say the Change is still there")

    def test_a_delivery_that_moves_during_the_pause_starts_nothing_after_it(self):
        with retry_world() as w:
            w.commit()
            pause_id = w.pause()
            self.assertEqual(self.drain(w), [("held", "paused")])
            w.advance("a = 44\n")
            w.resume(pause_id)
            before = w.cards()
            self.assertEqual((self.drain(w), w.cards()), ([("stale", "delivery_moved")], before))
            self.assertEqual([o["evidence"]["within_target"] for o in observations(w.decision_id)], [True, False])

    def test_a_decision_counts_once_by_its_first_observation(self):
        with retry_world() as w:
            w.commit()
            pause_id = w.pause()
            self.drain(w)
            w.resume(pause_id)
            self.assertEqual(self.drain(w), [("queued", "first_action")])
            held, queued = observations(w.decision_id)
            self.assertEqual([(o["evidence"]["within_target"], o["evidence"]["counted_in"]) for o in (held, queued)],
                             [(True, None), (False, held["id"])])

    def test_the_public_trail_shows_the_next_check_of_now_without_new_rows(self):
        with retry_world() as w:
            w.commit()
            w.pause()
            self.drain(w)
            first = observations(w.decision_id)[0]["evidence"]["next_check_at"]
            for _ in range(2):
                time.sleep(0.01)
                self.drain(w)
                (row,) = self.public(w)
                self.assertEqual(row["evidence"]["next_check_at"], first)
                self.assertGreater(row["current_check"]["next_check_at"], first)
                self.assertEqual(row["current_check"]["next_check_at"], w.schedule()["due_at"])

    def test_only_the_run_the_board_names_is_running(self):
        for active in (True, False):
            with self.subTest(active=active), retry_world() as w:
                w.commit()
                before = w.cards()
                drain_in_new_process("build")
                made = self.made(w, before)
                edit("INSERT INTO task_runs (task_id, status, started_at) VALUES (?, 'running', 5)", made)
                run = rows("SELECT MAX(id) AS id FROM task_runs WHERE task_id = ?", made)[0]["id"]
                edit("UPDATE tasks SET status = 'running', current_run_id = ? WHERE id = ?", run if active else run + 1, made)
                self.drain(w)
                self.assertIs(self.last(w)["action"]["running"], active)

    def test_the_boundary_is_judged_by_the_latest_second_a_card_can_be_from(self):
        for late, hit in ((118.0, True), (121.0, False), (-5.0, False)):
            with self.subTest(late=late), retry_world() as w:
                w.commit()
                before = w.cards()
                drain_in_new_process("build")
                item = datetime.fromisoformat(trail("SELECT ts FROM decisions WHERE id = ?", w.decision_id)[0]["ts"].replace("Z", "+00:00"))
                created = int(item.astimezone(timezone.utc).timestamp() + late)
                edit("UPDATE tasks SET created_at = ? WHERE id = ?", created, self.made(w, before))
                with mock.patch.object(rc.time, "time", return_value=created + 3600.0):
                    self.assertEqual([o.disposition for o in rc.drain(None)] or self.drain(w)[0][0], ["queued"])
                self.assertIs(self.last(w)["within_target"], hit)


class TestUnreadableProof(ProofCase):
    """What cannot be read now is retried and then the PM's, before and after the Card exists. It is never a change."""

    @contextlib.contextmanager
    def unreadable(self, owner: Any, name: str, error: Exception) -> Iterator[None]:
        with mock.patch.object(owner, name, side_effect=error):
            yield

    def test_a_lost_read_is_retried_then_escalated_and_recovers_to_one_action(self):
        for owner, name, cards in ((finding_retry, "query_decisions_in_append_order", 0), (rc, "card_runs", 1)):
            for error in (OSError("gone"), sqlite3.OperationalError("disk I/O error")):
                with self.subTest(name, error=type(error).__name__), retry_world() as w:
                    w.commit()
                    before, charged = w.cards(), w.charged()
                    with self.unreadable(owner, name, error):
                        seen = [self.drain(w)[0][0] for _ in range(rn.ESCALATE_AFTER)]
                        self.assertEqual(w.schedule()["attempts"], rn.ESCALATE_AFTER)
                    self.assertEqual((seen, len(w.cards() - before)), (["retrying"] * (rn.ESCALATE_AFTER - 1) + ["escalated"], cards))
                    self.assertEqual((self.last(w)["responsible"], self.last(w)["within_target"]), (rn.PM, False))
                    self.assertEqual(self.drain(w), [("queued", "first_action")])
                    self.assertEqual((len(w.cards() - before), w.charged(), w.schedule()["due_at"]), (1, charged + 1, None))

    def test_a_request_by_hand_waits_for_the_proof_too(self):
        with retry_world() as w:
            w.commit()
            state = self.state(w)
            with self.unreadable(finding_retry, "query_decisions_in_append_order", OSError("gone")), self.assertRaises(ValueError):
                self.by_hand(w)
            self.assertEqual(self.state(w), state)
            self.assertEqual(self.drain(w), [("queued", "first_action")])


if __name__ == "__main__":
    unittest.main()
