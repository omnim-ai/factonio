"""From the owner's repair answer to the Card, its worker and the session that hears back."""

from __future__ import annotations

import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator
from unittest import mock

from tests._promise_world import SESSION, Work, World, _host, world
from tests._repo_fixtures import _git, _set_repo_field
from tests.test_limit_choice import NOTE, LimitCase
from tests.test_retry_limit import _complete

from factonio import ledger
from factonio.orchestrator import actions, build, pause_actions, retry_limit

MORE = "one more Build"
ANOTHER = "another approach"


def lose_receipt() -> Any:
    append = ledger.append

    def lose(stream: str, change: Any, **kw: Any) -> Any:
        def checked(events: list[ledger.Event]) -> Any:
            writes = change(events)
            if any(e.type == "action.settled" for e in writes):
                raise ledger.LedgerUnavailable("lost receipt")
            return writes
        return append(stream, checked, **kw)

    return mock.patch.object(ledger, "append", lose)


def branches(w: World) -> dict[str, str]:
    return dict(line.split() for line in w.git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads").splitlines())


def manual(j: Work, **args: Any) -> dict[str, Any]:
    return j.spawn_build(**{"seed_branch": j.branch, "base_branch": "main", **args})


def report(card: str) -> dict[str, Any]:
    return dict(_host(lambda kb, db: kb.latest_run(db, card).metadata))


def correct(card: str, **fields: Any) -> None:
    data = {**report(card), **fields}
    assert _host(lambda kb, db: kb.edit_task(db, card, result="corrected", metadata=data))


@contextmanager
def just_before(module: Any, name: str, change: Callable[[], Any]) -> Iterator[None]:
    """Change the world, not the result of the call. A missed injection must fail the test."""
    real, changed = getattr(module, name), []

    def call(*args: Any, **kwargs: Any) -> Any:
        if not changed:
            change()
            changed.append(True)
        return real(*args, **kwargs)

    with mock.patch.object(module, name, call):
        yield
    assert changed, name


class RepairCase(LimitCase):
    def answer(self, j: Work, choice: str = MORE) -> None:
        status, receipt = self.pressed(j.w, j.w.offers(j.id, "limit")[choice], NOTE)
        self.assertEqual(status, 201, receipt)

    def owed(self, j: Work, choice: str = MORE) -> None:
        """The process stopped after accepting the answer but before it could act."""
        before = self.cards(j)
        with mock.patch.object(actions, "run"):
            self.answer(j, choice)
        self.assertEqual(self.cards(j), before)
        self.assertFalse(j.w.offers(j.id, "limit"))

    def new_build(self, j: Work, before: dict[str, str]) -> Any:
        [made] = set(self.cards(j)) - before.keys()
        card = j.ready("build")
        self.assertEqual(card.id, made)
        self.assertIn(NOTE, card.body)
        self.assertIn(j.head, card.body)
        self.assertEqual(j.w.git("rev-parse", f"refs/heads/{card.branch_name}"), j.head)
        return card

    def finish_build(self, j: Work) -> None:
        body = j.ready("build").body
        ids = re.findall(r"\bt_[0-9a-f]+#\d+", body.split("- Mandatory findings:")[1].splitlines()[0])
        self.assertTrue(ids)
        fixes = [{"finding_ids": [i], "scope": "app.py", "proof": "python3 -c 'import app; assert app.VALUE == 2'"} for i in ids]
        self.assertTrue(j.build(5, corrections=fixes)["ok"])


class TestOneStart(RepairCase):
    def test_two_turns_and_the_orchestrator_start_one_build(self) -> None:
        from hermes_cli.plugins import invoke_hook

        w, j = self.at_limit()
        self.owed(j)
        before, tips = self.cards(j), branches(w)
        start = threading.Barrier(3, timeout=15)

        def turn() -> None:
            start.wait()
            invoke_hook("on_kanban_dispatch_tick", board=None, dry_run=False)

        # Join the dispatcher after both hooks return: World.tick would also join the competing caller.
        threads = set(threading.enumerate())
        with ThreadPoolExecutor(2) as pool:
            turns = [pool.submit(turn) for _ in range(2)]
            start.wait()
            reply = manual(j)
            for future in turns:
                future.result(timeout=30)
        for thread in set(threading.enumerate()) - threads:
            thread.join(30)
            self.assertFalse(thread.is_alive(), thread.name)
        new = self.new_build(j, before)
        self.assertEqual(branches(w), {**tips, new.branch_name: j.head})
        if reply.get("ok"):
            self.assertEqual(reply["task_id"], new.id)
        else:
            self.assertRegex(reply["error"], "first action|spent|newest Build")
        self.assertEqual(w.hears(new.id), [SESSION])

    def test_a_start_by_hand_waits_for_what_the_owner_answered(self) -> None:
        """The answer starts the Card. The orchestrator is told so and starts no second one, before or after."""
        w, j = self.at_limit()
        self.owed(j)
        before, tips = self.cards(j), branches(w)
        early = manual(j, idempotency_key="continue-once")
        self.assertFalse(early.get("ok"), early)
        self.assertIn("owner's first action", early["error"])
        self.assertEqual((self.cards(j), branches(w)), (before, tips))
        w.tick()
        card = self.new_build(j, before)
        self.assertIn("Set it to 2.", card.body)
        tips = branches(w)
        self.assertFalse(manual(j, idempotency_key="continue-once").get("ok"))
        w.tick()
        self.assertEqual((self.new_build(j, before).id, branches(w)), (card.id, tips))

    def test_another_target_by_hand_does_not_spend_the_answer(self) -> None:
        w, j = self.at_limit()
        self.owed(j)
        w.git("branch", "other", "main")
        before, tips = self.cards(j), branches(w)
        self.assertFalse(manual(j, seed_branch="other").get("ok"))
        self.assertEqual((self.cards(j), branches(w)), (before, tips))
        w.tick()
        self.new_build(j, before)

    def test_an_ordinary_build_replayed_by_another_session_still_subscribes_it(self) -> None:
        with world() as w:
            j = w.start(mode="feature")
            self.assertTrue(j.define()["ok"])
            args = dict(repo=w.name, workstream=j.id, unit="value", title="Value", body="Set VALUE.", idempotency_key="plain")
            first = w.tool("factonio_spawn_build", **args)
            again = w.tool_from("late", "factonio_spawn_build", **args)
            self.assertEqual(again["task_id"], first["task_id"])
            self.assertIn("late", w.hears(first["task_id"]))
            self.assertEqual(len(j.cards("build")), 1)

    def test_an_archived_card_stays_archived_even_if_the_receipt_was_lost(self) -> None:
        for mode, choice, role in (("quick", MORE, "build"), ("feature", ANOTHER, "define")):
            with self.subTest(role=role):
                w, j = self.at_limit(mode)
                self.owed(j, choice)
                with lose_receipt():
                    w.tick()
                first = j.ready(role)
                self.assertTrue(_host(lambda kb, db, card=first.id: kb.archive_task(db, card)))
                before, tips = self.cards(j), branches(w)
                w.tick()
                w.tick()
                self.assertFalse(manual(j, **({"unit": j.unit} if j.unit else {})).get("ok"))
                self.assertEqual(w.card(first.id).status, "archived")
                self.assertEqual((self.cards(j), branches(w)), (before, tips))

    def test_restoring_the_board_does_not_spend_the_answer_again(self) -> None:
        w, j = self.at_limit()
        before = self.cards(j)
        offer = w.offers(j.id, "limit")[MORE]
        with closing(sqlite3.connect(":memory:")) as saved:
            _host(lambda kb, db: db.backup(saved))
            self.assertEqual(self.pressed(w, offer, NOTE)[0], 201)
            first = self.new_build(j, before)
            tips = branches(w)
            _host(lambda kb, db: saved.backup(db))
        self.assertIsNone(w.card(first.id))
        self.assertEqual(self.pressed(w, offer, NOTE)[0], 200)
        w.tick()
        refused = manual(j)
        self.assertFalse(refused.get("ok"), refused)
        self.assertIn("error", refused)
        w.tick()
        self.assertEqual((self.cards(j), branches(w)), (before, tips))

    def test_restoring_the_board_between_creation_and_receipt_stops_for_the_owner(self) -> None:
        w, j = self.at_limit()
        self.owed(j)
        before = self.cards(j)
        with closing(sqlite3.connect(":memory:")) as saved:
            _host(lambda kb, db: db.backup(saved))
            with lose_receipt():
                w.tick()
            first = self.new_build(j, before)
            tips = branches(w)
            _host(lambda kb, db: saved.backup(db))
        self.assertIsNone(w.card(first.id))
        with w.messages() as told:
            w.tick()
            w.tick()
        self.assertEqual((self.cards(j), branches(w)), (before, tips))
        self.assertFalse(any("is continuing" in m["content"] for m in told))
        self.assertTrue(any(stream == j.id and topic in ("limit", "question") for stream, topic in w.waiting()))

    def test_a_lost_subscription_is_recovered_on_the_same_card(self) -> None:
        from hermes_cli import kanban_db_notify as notify

        w, j = self.at_limit()
        before = self.cards(j)
        with mock.patch.object(notify, "add_notify_sub", side_effect=OSError("host unavailable")) as down:
            self.answer(j)
            self.assertTrue(down.called)
        card = self.new_build(j, before)
        self.assertEqual(w.hears(card.id), [])
        _host(lambda kb, db: notify.add_notify_sub(db, task_id=card.id, platform="local", chat_id="observer"))
        w.tick()
        w.tick()
        self.assertEqual(self.new_build(j, before).id, card.id)
        self.assertCountEqual(w.hears(card.id), [SESSION, "observer"])

    def test_an_observer_does_not_become_the_driver(self) -> None:
        from hermes_cli import kanban_db_notify as notify

        w, j = self.at_limit()
        first = j.started["task_id"]
        self.assertTrue(_host(lambda kb, db: notify.remove_notify_sub(db, task_id=first, platform="local", chat_id=SESSION)))
        _host(lambda kb, db: notify.add_notify_sub(db, task_id=first, platform="local", chat_id="observer",
                                                   notifier_profile="default"))
        self.assertEqual(w.hears(first), ["observer"])
        self.answer(j)
        w.tick()
        self.assertEqual(w.hears(j.ready("build").id), [])

    def test_a_moved_branch_after_creation_cannot_redirect_recovery(self) -> None:
        w, j = self.at_limit()
        before = self.cards(j)
        self.owed(j)
        with lose_receipt():
            w.tick()
        first = self.new_build(j, before)
        j.advance(7)
        tips = branches(w)
        with w.messages() as told:
            w.tick()
            w.tick()
        self.assertEqual(self.new_build(j, before).id, first.id)
        self.assertEqual(branches(w), tips)
        self.assertEqual(sum(first.id in m["content"] for m in told), 1)

    def test_a_directed_build_gets_a_later_repair_only_after_rejection(self) -> None:
        w, j = self.at_limit()
        self.answer(j, ANOTHER)
        self.finish_build(j)
        self.assertFalse(manual(j).get("ok"))
        self.assertEqual(len(j.cards("build")), 3)
        j.review(code="reject", issue="VALUE is never computed")
        later = manual(j)
        self.assertTrue(later.get("ok"), later)
        w.tick()
        self.assertEqual(j.ready("build").id, later["task_id"])
        self.assertEqual(len(j.cards("build")), 4)

    def test_recovery_does_not_turn_wakes_back_on(self) -> None:
        from hermes_cli import kanban_db_notify as notify

        w, j = self.at_limit()
        self.owed(j)
        with lose_receipt():
            w.tick()
        card = j.ready("build")
        self.assertEqual(w.hears(card.id), [SESSION])
        _host(lambda kb, db: notify.add_notify_sub(db, task_id=card.id, platform="local", chat_id=SESSION,
                                                   notifier_profile="default", delivery_mode="notify"))
        w.tick()
        [subscription] = _host(lambda kb, db: notify.list_notify_subs(db, card.id))
        self.assertEqual(subscription["delivery_mode"], "notify")

    def test_the_limit_holds_after_the_extra_build_is_reviewed(self) -> None:
        w, j = self.at_limit()
        before = self.cards(j)
        self.answer(j)
        card = self.new_build(j, before)
        for text in ("Set it to 2.", "VALUE has a new problem", "Correction Report", "Compute it."):
            self.assertIn(text, card.body)
        self.finish_build(j)
        j.review(code="reject", issue="VALUE is never computed")
        refused = manual(j)
        self.assertFalse(refused.get("ok"), refused)
        self.assertEqual(refused["retry_limit"]["retries_used"], 2)
        self.assertEqual(refused["retry_limit"]["assessment_task_id"], j.ready("assess").id)
        self.assertTrue(j.assess()["ok"])
        w.tick()
        self.assertEqual((len(j.cards("build")), len(j.cards("assess"))), (3, 2))
        self.assertEqual(w.waiting().count((j.id, "limit")), 1)

    def test_an_amendment_then_a_build_by_hand_is_not_repeated(self) -> None:
        w, j = self.at_limit("feature")
        self.answer(j, ANOTHER)
        amendment = j.ready("define")
        self.assertIn(NOTE, amendment.body)
        self.assertFalse(manual(j, unit=j.unit).get("ok"))
        w.claim(amendment.id)
        j.edit_plan("Edit the constant.", "Compute the value instead.")
        self.assertTrue(j.hand_off(amendment.id)["ok"])
        first = manual(j, unit=j.unit)
        self.assertTrue(first.get("ok"), first)
        w.tick()
        self.assertEqual(j.ready("build").id, first["task_id"])
        self.assertEqual((len(j.cards("define")), len(j.cards("build"))), (2, 3))


def kept_spec(stream: str) -> Path:
    from factonio import ledger
    from factonio.config.config import contract_version_path
    from factonio.ledger.plans import governing_plan

    plan = governing_plan(ledger.read(stream)).submission
    assert plan
    return contract_version_path(stream, plan.data["documents"]["spec.md"])


def replace_plan(stream: str) -> None:
    from factonio import ledger
    from factonio.ledger.plans import governing_plan
    from tests._repo_fixtures import complete_define
    from tests._repo_fixtures import definition

    # A pending amendment already superseded the old Card. In that case the
    # replacement answers a different request, not the one awaiting delivery.
    card = governing_plan(ledger.read(stream)).card_id or "t_replacement"
    complete_define(stream, card, seeded=definition())


class TestCurrentTerms(RepairCase):
    def test_changes_at_card_creation_stop_the_build_and_undo_its_branch(self) -> None:
        from factonio.config.config import save_settings

        for change in ("nothing", "registration", "budget", "setting", "plan", "review", "head"):
            with self.subTest(change=change):
                w, j = self.at_limit("feature" if change == "plan" else "quick")
                self.owed(j)
                before, tips = self.cards(j), branches(w)

                def move(change: str = change, w: World = w, j: Work = j, tips: dict[str, str] = tips) -> None:
                    if change == "registration":
                        _set_repo_field(w.slug, repo="local/another")
                    elif change == "budget":
                        _set_repo_field(w.slug, max_retries=2)
                    elif change == "setting":
                        save_settings({"max_concurrent_workers": 7})
                    elif change == "plan":
                        replace_plan(j.id)
                    elif change == "review":
                        [code] = [c for c in j.cards("verify:code") if report(c.id)["head_sha"] == j.head]
                        correct(code.id, verdict="pass", findings=[])
                    elif change == "head":
                        tips[j.branch] = j.advance(7)

                with just_before(build, "_create_build", move):
                    w.tick()
                if change in ("nothing", "review"):  # Editing a run cannot undo the recorded rejection.
                    self.new_build(j, before)
                else:
                    self.assertEqual((self.cards(j), branches(w)), (before, tips))
                    w.tick()
                    self.assertEqual((self.cards(j), branches(w)), (before, tips))

    def test_an_amendment_cannot_start_on_a_replaced_plan(self) -> None:
        w, j = self.at_limit("feature")
        self.owed(j, ANOTHER)
        before = self.cards(j)
        with just_before(retry_limit, "_create_worker_card", lambda: replace_plan(j.id)):
            w.tick()
        self.assertEqual(self.cards(j), before)
        self.assertEqual(w.waiting().count((j.id, "limit")), 1)

    def test_a_commit_just_before_seeding_is_not_taken_instead(self) -> None:
        w, j = self.at_limit()
        self.owed(j)
        before, tips = self.cards(j), branches(w)
        with just_before(build, "seed_reviewed_branch", lambda: j.advance(7)):
            w.tick()
        tips[j.branch] = w.git("rev-parse", j.branch)
        self.assertNotEqual(tips[j.branch], j.head)
        self.assertEqual((self.cards(j), branches(w)), (before, tips))

    def test_a_missing_base_starts_nothing_but_a_remote_base_is_enough(self) -> None:
        for remote in (False, True):
            with self.subTest(remote=remote):
                w, j = self.at_limit()
                self.owed(j)
                if remote:
                    w.git("update-ref", "refs/remotes/origin/main", w.tip())
                w.git("branch", "-m", "main", "renamed")
                before, tips = self.cards(j), branches(w)
                w.tick()
                if remote:
                    self.new_build(j, before)
                else:
                    self.assertEqual((self.cards(j), branches(w)), (before, tips))

    def test_a_new_review_but_not_a_rewritten_card_ends_the_old_answer(self) -> None:
        for change in ("round", "assessment", "recommendation", "inventory", "target", "build run", "archived and reviewed again"):
            with self.subTest(change=change):
                w, j = self.at_limit()
                self.owed(j)
                assess = j.last("assess").id
                [source] = [c for c in j.cards("build") if report(c.id)["head_sha"] == j.head]
                if change in ("round", "archived and reviewed again"):
                    if change != "round":
                        self.assertTrue(_host(lambda kb, db, card=source.id: kb.archive_task(db, card)))
                    self.assertTrue(j.verify(force_rerun=True)["ok"])
                    self.assertEqual(len(j.cards("verify:code")), 3)
                elif change == "assessment":
                    from tests.test_v2_retry_limit import _later_run
                    _later_run(assess, report(assess))
                elif change == "recommendation":
                    correct(assess, recommendation="Read it from a file instead.")
                elif change == "inventory":
                    correct(assess, inventory=[dict(item, fix="Look it up.") for item in report(assess)["inventory"]])
                elif change == "build run":
                    _complete(source.id, report(source.id))
                else:
                    correct(source.id, branch="another")
                before, tips = self.cards(j), branches(w)
                with w.messages() as told:
                    w.tick()
                    w.tick()
                if change in ("target", "build run", "assessment", "recommendation", "inventory"):
                    self.new_build(j, before)
                    self.assertEqual(sum("is continuing" in m["content"] for m in told), 1)
                    before, tips = self.cards(j), branches(w)
                else:
                    self.assertEqual((self.cards(j), branches(w)), (before, tips))
                    self.assertFalse(any("is continuing" in m["content"] for m in told))
                self.assertFalse(manual(j).get("ok"))
                self.assertEqual((self.cards(j), branches(w)), (before, tips))

    def test_a_changed_run_during_confirmation_cannot_replace_the_recorded_recommendation(self) -> None:
        w, j = self.at_limit()
        before = self.cards(j)
        pins = w.offers(j.id, "limit")[MORE].action["pins"]
        done = w.owner_types("decide", pins["question"], "--option", pins["option"], "--note", NOTE,
                             meanwhile=lambda: correct(j.last("assess").id, recommendation="Read the value instead."))
        self.assertEqual(done["exit"], 0)
        w.tick()
        self.assertEqual(w.owner("questions")["questions"], [])
        card = self.new_build(j, before)
        self.assertNotIn("Read the value instead.", card.body)
        self.assertIn("Set it to 2.", card.body)

    def test_unreadable_plan_holds_both_callers_until_it_can_be_read(self) -> None:
        w, j = self.at_limit("feature")
        self.owed(j)
        before, tips = self.cards(j), branches(w)
        plan = kept_spec(j.id)
        saved = plan.rename(plan.with_suffix(".saved"))
        plan.mkdir()
        self.assertFalse(manual(j, unit=j.unit).get("ok"))
        w.tick()
        self.assertEqual((self.cards(j), branches(w)), (before, tips))
        plan.rmdir()
        saved.rename(plan)
        w.tick()
        self.new_build(j, before)

    def test_only_the_owner_can_release_a_waiting_plan(self) -> None:
        w, j = self.at_limit("feature")
        self.assertTrue(w.owner_types("plan", "policy", w.name, "--set", "ask")["ok"])
        w.tick()  # the repair question is now on the new policy
        before, tips = self.cards(j), branches(w)
        self.answer(j)
        w.tick()
        self.assertEqual((self.cards(j), branches(w)), (before, tips))
        self.assertTrue(w.offers(j.id, "plan")["approve"].press().taken)
        w.tick()
        self.new_build(j, before)

    def test_a_hosted_change_is_checked_again_at_creation(self) -> None:
        for change in ("closed", "unreadable"):
            with self.subTest(change=change):
                w, j = self.at_limit(hosted=True)
                self.owed(j)
                forge = w.forge
                assert forge is not None and j.change is not None
                before, tips = self.cards(j), branches(w)
                if change == "closed":
                    move = mock.Mock(side_effect=lambda f=forge, number=j.change, head=j.head:
                                     f.pr(number, state="CLOSED", head_sha=head))
                else:
                    move = mock.Mock(side_effect=lambda f=forge: f.set(down=True))
                with just_before(build, "_create_build", move):
                    w.tick()
                self.assertEqual((self.cards(j), branches(w)), (before, tips))
                forge.set(down=False)
                w.tick()
                if change == "closed":
                    self.assertEqual((self.cards(j), branches(w)), (before, tips))
                else:
                    card = self.new_build(j, before)
                    self.assertIn(f"{w.name}#{j.change}", card.body)
                    self.assertNotIn("gh pr create", card.body)
                    self.assertIn("Set it to 2.", card.body)

    def test_the_check_notice_waits_and_never_borrows_a_later_recommendation(self) -> None:
        w, j = self.at_limit(outcome="complete_fix")
        self.assertTrue(w.owner("pause", j.id)["paused"])
        before, tips = self.cards(j), branches(w)
        with w.messages() as told:
            self.answer(j, "fix the check")
            w.tick()
            self.assertFalse(any(NOTE in m["content"] for m in told))
            self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
            w.tick()
            correct(j.last("assess").id, recommendation="Replace the production code.")
            w.tick()
            w.tick()
        [notice] = [m["content"] for m in told if NOTE in m["content"]]
        self.assertIn("Fix the check", notice)
        self.assertNotIn("Replace the production code.", notice)
        self.assertEqual((self.cards(j), branches(w)), (before, tips))

    def test_a_merged_round_keeps_the_scope_of_the_assessed_repair(self) -> None:
        with world(hosted=True, publish_policy="auto", max_retries="1") as w:
            assert w.forge is not None
            j = w.start()
            self.assertTrue(j.build(3, opens_pr=True)["ok"])
            j.review(code="reject")
            repair = j.repair(4)["task_id"]
            base = w.forge.commit("main", "app.py", "VALUE = 7\n")
            merge = w.tool("factonio_spawn_merge_only_build", repo=w.name, workstream=j.id, idempotency_key="merge-main",
                           merge_only={"change_id": j.change, "card_id": repair, "expected_head_sha": j.head,
                                       "expected_base_sha": base, "reason": "semantic_conflict"})["task_id"]
            w.claim(merge)
            tree = Path(w.card(merge).workspace_path)
            _git(tree, "fetch", "-q", "origin", "main")
            _git(tree, "merge", "-X", "ours", "-m", "Merge main", "FETCH_HEAD")
            _git(tree, "push", "-q", "origin", f"HEAD:refs/heads/{j.branch}")
            j.head = _git(tree, "rev-parse", "HEAD").strip()
            self.assertTrue(w.work(merge, metadata={**report(repair), "head_sha": j.head})["ok"])
            j.review(code="reject", issue="VALUE has a new problem")
            self.assertFalse(j.repair(5).get("ok"))
            self.assertTrue(j.assess()["ok"])
            before = self.cards(j)
            [question] = w.owner("questions")["questions"]
            self.assertIn(j.head, question["why"])
            self.answer(j)
            card = self.new_build(j, before)
            self.assertIn(repair, card.body)
            self.assertNotIn(f"Continue Build {merge}", card.body)
            self.assertIn("Set it to 2.", card.body)
            self.assertNotIn("gh pr create", card.body)


class TestTurns(RepairCase):
    def test_a_pause_during_creation_holds_the_card_until_resume(self) -> None:
        from hermes_cli import kanban_db as kb

        w, j = self.at_limit()
        self.owed(j)
        creating, pausing = threading.Event(), threading.Event()

        def wait_for_pause() -> None:
            creating.set()
            self.assertTrue(pausing.wait(15))

        with ThreadPoolExecutor(1) as pool, just_before(pause_actions, "board_lock", pausing.set), \
                just_before(kb, "create_task", wait_for_pause):
            # The dispatcher holds the board until the Card commits. Pause must see and hold that Card.
            turn = pool.submit(w.tick)
            self.assertTrue(creating.wait(15))
            self.assertTrue(w.owner("pause", j.id)["paused"])
            turn.result(timeout=30)
        [held] = [c for c in j.cards("build") if c.status != "done"]
        self.assertNotIn(held.status, ("ready", "running"))
        w.tick()
        self.assertEqual(j.cards("build", "ready"), [])
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        w.tick()
        self.assertEqual(j.ready("build").id, held.id)
        self.assertEqual(len(j.cards("build")), 3)

    def test_a_move_during_the_pause_starts_nothing_on_resume(self) -> None:
        w, j = self.at_limit()
        self.assertTrue(w.owner("pause", j.id)["paused"])
        self.answer(j)
        j.advance(7)
        tips = branches(w)
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        w.tick()
        self.assertEqual((len(j.cards("build")), branches(w)), (2, tips))
        self.assertEqual(w.waiting().count((j.id, "limit")), 1)

    def test_a_broken_action_does_not_cost_another_its_turn(self) -> None:
        from hermes_cli import kanban_db as kb

        w, j = self.at_limit()
        k = w.start(title="Second change")
        self.assertTrue(k.build(3)["ok"])
        k.review(code="reject")
        self.assertTrue(k.repair(4)["ok"])
        k.review(code="reject", issue="VALUE is wrong again")
        self.assertFalse(k.repair(5).get("ok"))
        self.assertTrue(k.assess()["ok"])
        self.owed(j)
        self.owed(k)
        real, attempts = kb.create_task, []

        def fail_first(*args: Any, **kwargs: Any) -> Any:
            attempts.append(kwargs["tenant"])
            if len(attempts) == 1:
                raise sqlite3.OperationalError("disk I/O error")
            return real(*args, **kwargs)

        with mock.patch.object(kb, "create_task", fail_first):
            w.tick()
        self.assertCountEqual(attempts, [j.id, k.id])
        self.assertEqual([len(w.cards(stream, "build")) for stream in attempts], [2, 3])
        w.tick()
        self.assertEqual([len(w.cards(stream, "build")) for stream in attempts], [3, 3])

    def test_dry_runs_and_worker_turns_start_nothing(self) -> None:
        from hermes_cli.plugins import invoke_hook

        w, j = self.at_limit()
        self.owed(j)
        before, tips = self.cards(j), branches(w)
        threads = set(threading.enumerate())
        invoke_hook("on_kanban_dispatch_tick", board=None, dry_run=True)
        for thread in set(threading.enumerate()) - threads:
            thread.join(30)
            self.assertFalse(thread.is_alive(), thread.name)
        self.assertEqual((self.cards(j), branches(w)), (before, tips))
        with w.as_worker(j.last("assess").id):
            w.tick()
        self.assertEqual((self.cards(j), branches(w)), (before, tips))
        w.tick()
        self.new_build(j, before)
