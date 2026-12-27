"""Unit `retry-continuation` (#849): every place the owner can record a Retry-limit decision starts its one first action.

The CLI, the approved agent tool and both bodies of `POST /retry-decision` write to disposable stores (`tests._retry_world`),
then the plugin is registered again, as a restarted gateway does, and only its ``on_kanban_dispatch_tick`` hooks run. The
Cards, refs and Trail are read back from the stores. What the drain does with a committed decision is
`tests.test_retry_continuation`'s.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import sqlite3
import unittest
from functools import partial
from typing import Any, Callable, Optional
from unittest import mock

from tests._env import worker_origin
from tests._retry_world import BRANCH, ORDER, SESSION, WHY, ContinuationCase, RetryWorld, edit, host, observations, race, retry_world, rows, trail
from tests.test_findings_ledger import REPO, WS
from tests.test_orchestrator_unit_guards import _run_cli
from tests.test_retry_continuation import join_drain
from tests.test_v2_workstreams import API, _client
import factonio  # the imports above put src/ on the path
from factonio.entrypoints import agent_tools
from factonio.config.config import spec_file_path
from factonio.foundation.retry_decision import ARCHIVED_FIRST, DECIDE_AGAIN, decide_again
from factonio.orchestrator import retry_continuation, retry_limit, retry_review, spawn_build_card
from factonio.orchestrator.retry_limit import RetryLimitReached
from factonio.projections import memo
from factonio.projections.retry_limit import DECIDED_BEFORE, DECIDED_UNPROVEN
from factonio.trail import log_decision_once
from factonio.trail import retry_continuations as rq

SLUG = REPO.replace("/", "-")
QUOTE = "> Remove the cache module.\n> - Keep the public name.\n"
TOOL = "factonio_record_retry_decision"
DECISIONS = "SELECT id, actor, evidence_json FROM decisions WHERE decision = 'retry_limit_decision'"
Fields = dict[str, Any]


class Gateway:
    """One registration of the plugin with a host that only keeps what was registered."""

    def __init__(self) -> None:
        self.hooks: dict[str, list[Callable[..., Any]]] = {}
        self.tools: dict[str, Callable[..., Any]] = {}
        self.state = mock.Mock(**{"get.side_effect": lambda _key, default=None: default})
        factonio.register(self)

    def register_hook(self, name: str, callback: Callable[..., Any]) -> None:
        self.hooks.setdefault(name, []).append(callback)

    def register_tool(self, *, name: str, handler: Callable[..., Any], **_: Any) -> None:
        self.tools[name] = handler

    def __getattr__(self, name: str) -> Any:
        return lambda *args, **kwargs: None

    def tick(self) -> None:
        for callback in self.hooks["on_kanban_dispatch_tick"]:
            callback(board=None, dry_run=False)
        join_drain()


def by_cli(w: RetryWorld, *, confirm: bool = True, why: str = WHY) -> Fields:
    unit = ("--unit", w.unit) if w.unit else ()
    code, out = _run_cli("retry-decision", REPO, "--workstream", WS, *unit, "--assessment", w.assessment_id, "--choice", w.choice,
                         "--why", why, *(("--confirm",) if confirm else ()), "--json")
    return {**json.loads(out), "accepted": code == 0}


def by_tool(w: RetryWorld, *, approve: bool = True, meanwhile: Callable[[], Any] = lambda: None) -> Fields:
    """``meanwhile`` happens after the human approved and before the tool runs."""
    args = {"repo": REPO, "workstream": WS, "assessment_card_id": w.assessment_id, "choice": w.choice, "why": WHY,
            **({"unit": w.unit} if w.unit else {})}
    gateway = Gateway()
    with contextlib.ExitStack() as stack:
        for name, value in (("_approvals_off", False), ("_yolo_active", False), ("_interactive_human", True)):
            stack.enter_context(mock.patch.object(agent_tools, name, return_value=value))
        asked = agent_tools.make_pre_tool_call_hook(None)(tool_name=TOOL, args=args)
        if approve:
            agent_tools.post_approval_response(pattern_key=f"plugin_rule:{asked['rule_key']}", choice="once")
        meanwhile()
        out = json.loads(gateway.tools[TOOL](args))
    return {**out, "accepted": out["ok"]}


def post(body: Fields) -> Fields:
    memo.clear()
    res = _client()[1].post(f"{API}/retry-decision", json=body)
    return {**res.json(), "status": res.status_code, "accepted": res.status_code == 201}


def pins(w: RetryWorld) -> Fields:
    return {"repo": SLUG, "workstream": WS, "unit": w.unit, "assessment_card_id": w.assessment_id, "expected_run_id": w.run_id(),
            "choice": w.choice, "confirmed": True}


def by_dashboard(w: RetryWorld, **changed: Any) -> Fields:
    directed = w.mode == "quick" and w.choice in ("different_approach", "spec_conflict")
    return post({**pins(w), **({"why": WHY} if directed else {}), **changed})


def offer(w: RetryWorld, **changed: Any) -> Fields:
    """The confirmed body of the choice on the terms the stores hold now."""
    from factonio.orchestrator.retry_review import review_retry_terms

    terms = review_retry_terms(SLUG, WS, w.unit, w.assessment_id, w.choice, w.run_id())["evidence"]
    return {**pins(w), "terms_digest": terms["terms_digest"], "why": WHY, **(
        {"instructions": ORDER} if w.choice in ("different_approach", "spec_conflict") else {}), **changed}


def by_review(w: RetryWorld, **changed: Any) -> Fields:
    return post(offer(w, **changed))


SEED = {"seed_branch": BRANCH, "base_branch": "main"}
SURFACES: dict[str, Callable[..., Fields]] = {"cli": by_cli, "tool": by_tool, "dashboard": by_dashboard, "review": by_review}
owned = partial(retry_world, owner=True)


class OwnerCase(ContinuationCase):
    def record(self, w: RetryWorld, surface: str) -> None:
        """Record through ``surface``: one row, its schedule beside it, and nothing started by the write itself."""
        before = w.cards()
        out = SURFACES[surface](w)
        self.assertTrue(out["accepted"], out)
        (row,) = trail(DECISIONS)
        self.assertEqual((out["decision_id"], row["actor"]), (row["id"], "cli" if surface == "cli" else "human"))
        self.assertEqual([r["decision_id"] for r in trail("SELECT decision_id FROM retry_continuations")], [row["id"]])
        self.assertEqual(w.cards(), before)
        w.decision_id = row["id"]

    def one_card(self, w: RetryWorld, before: set[str]) -> str:
        """The one Card two ticks of two registrations left, whose observed outcome names it; its body."""
        Gateway().tick()
        w.make_due()
        Gateway().tick()
        (made,) = w.cards() - before
        seen = self.last(w)
        self.assertEqual((seen["disposition"], seen["origin"], seen["within_target"], seen["action"]["card_id"]),
                         ("queued", "automatic", True, made))
        self.assertEqual(len(observations(w.decision_id)), 1)
        return str(rows("SELECT body FROM tasks WHERE id = ?", made)[0]["body"])

    def assert_nothing_owed(self, w: RetryWorld, before: set[str]) -> None:
        Gateway().tick()
        self.assertEqual((w.cards(), trail(DECISIONS), trail("SELECT * FROM retry_continuations")), (before, [], []))

    def served(self) -> Fields:
        memo.clear()
        detail = _client()[1].get(f"{API}/v2/workstreams/{WS}").json()
        (unit,) = detail["units"]
        entries = [e for part in ("open", "done") for e in detail["work_view"][part] if e["key"] == unit["key"]]
        return {**unit["retry_limit"], "blocked_reason": entries[0]["blocked_reason"], "offered": [a for a in unit["actions"] if "choice" in str(a)]}

    def refused_build(self, w: RetryWorld) -> tuple[str, Fields]:
        with self.assertRaises(RetryLimitReached) as caught:
            spawn_build_card(REPO, WS, "Again", "Fix", unit=w.unit, **SEED)
        return str(caught.exception), dict(caught.exception.retry_limit)


class TestEverySurfaceContinues(OwnerCase):
    def test_a_complete_fix_from_any_surface_is_one_build_of_the_reviewed_inventory(self):
        for surface in SURFACES:
            for hosted in (False, True):
                with self.subTest(surface, hosted=hosted), owned(hosted=hosted) as w:
                    before, tips = w.cards(), w.branches()
                    self.record(w, surface)
                    body = self.one_card(w, before)
                    where = f"{REPO}#7" if hosted else BRANCH
                    self.assertIn(f"- Retry continuation: `automatic` of `{where}@{w.head}`\n", body)
                    self.assertIn("re-read a on every request", body)
                    self.assertNotIn("gh pr create", body)
                    self.assertEqual([tip for name, tip in w.branches().items() if name not in tips], [w.head])

    def test_only_the_direction_each_surface_records_directs_the_work(self):
        for surface in SURFACES:
            reviewed = surface == "review"
            for mode, choice, phase in (("quick", "spec_conflict", "Build"), ("quick", "different_approach", "Build"),
                                        ("feature", "different_approach", "Define"), ("feature", "spec_conflict", "Define")):
                with self.subTest(surface, mode=mode, choice=choice), owned(mode=mode, choice=choice, unit=None) as w:
                    before = w.cards()
                    self.record(w, surface)
                    body = self.one_card(w, before)
                    self.assertIn(f"## Factonio {phase} Card", body)
                    self.assertEqual(QUOTE in body, reviewed)
                    if reviewed:
                        self.assertNotIn(WHY, body)
                    elif mode == "quick":
                        self.assertIn(WHY, body)

    def test_a_verification_problem_from_any_surface_is_a_pm_handoff(self):
        for surface in SURFACES:
            with self.subTest(surface), owned(choice="verification_problem") as w:
                before = w.cards()
                self.record(w, surface)
                Gateway().tick()
                self.assertEqual((w.cards(), self.last(w)["disposition"], self.last(w)["within_target"]), (before, "handoff", False))
                self.assertNotIn(WHY, json.dumps(self.last(w)["handoff"]))

    def test_the_wake_decides_nothing(self):
        for name, wake in (("absent", None), ("refused", mock.Mock(return_value=False)), ("accepted", mock.Mock(return_value=True)),
                           ("failed", mock.Mock(side_effect=RuntimeError("host gone")))):
            plugin_host = None if wake is None else mock.Mock(inject_message=wake)
            with self.subTest(name), owned(driver="tui") as w, \
                    mock.patch("factonio.summaries.worker.get_plugin_host", return_value=plugin_host), \
                    mock.patch("hermes_cli.profiles.current_profile_name", return_value="default"):
                before = w.cards()
                out = by_review(w)
                self.assertEqual((out["accepted"], out["notified"]), (True, name == "accepted"), out)
                w.decision_id = out["decision_id"]
                self.one_card(w, before)
                self.assertEqual(wake.call_count if wake else 0, 1 if wake else 0)
                (made,) = w.cards() - before
                self.assertEqual(rows("SELECT platform, chat_id FROM kanban_notify_subs WHERE task_id = ?", made),
                                 [{"platform": "tui", "chat_id": SESSION}])

    def test_a_reply_lost_after_the_commit_loses_no_work(self):
        from factonio.orchestrator import retry_wake

        with owned() as w:
            before, body = w.cards(), offer(w)
            with mock.patch.object(retry_wake, "wake_driving_session", side_effect=RuntimeError("connection dropped")), \
                    self.assertRaises(RuntimeError):
                post(body)
            self.assertEqual(post(body)["status"], 409, "it is decided once")
            w.decision_id = trail(DECISIONS)[0]["id"]
            self.one_card(w, before)


class TestStoredDecisionReadBack(OwnerCase):
    def test_a_receipt_is_history_whether_or_not_the_decision_still_counts(self):
        def unit() -> Fields:
            memo.clear()
            return dict(_client()[1].get(f"{API}/v2/workstreams/{WS}").json()["units"][0])

        for surface, hosted, counts in (("review", False, True), ("review", True, True), ("cli", False, False), ("dashboard", True, False)):
            with self.subTest(surface, hosted=hosted), owned(hosted=hosted) as w:
                shown = {o["action"]["pins"]["choice"]: o["action"] for o in unit()["retry_review"]["options"]}[w.choice]
                self.assertEqual(shown["pins"]["terms_digest"], offer(w)["terms_digest"])  # what is offered is what is recorded
                self.record(w, surface)
                before, saved = w.cards(), unit()["decision_receipts"]
                self.assertEqual([(r["decision_id"], r["why"]) for r in saved], [(w.decision_id, None if surface == "dashboard" else WHY)])
                if surface == "review":
                    self.assertEqual((saved[0]["target"]["head_sha"], saved[0]["target"]["change_id"]), (w.head, 7 if hosted else BRANCH))
                self.assertEqual(self.served()["state"], "build_allowed")
                w.rerun()
                again = unit()
                self.assertEqual((again["decision_receipts"], again["retry_review"], w.cards()), (saved, None, before))
                self.assertEqual(self.served()["state"], "build_allowed" if counts else "owner_decision")
                self.assertFalse([a for a in self.served()["offered"] if a["enabled"]])


class TestRefusalsOweNothing(OwnerCase):
    def test_a_refused_or_unconfirmed_write_leaves_neither_decision_nor_work(self):
        stale = {"expected_run_id": 9999}
        cases: dict[str, Callable[[RetryWorld], Fields]] = {
            "cli without --confirm": lambda w: by_cli(w, confirm=False), "cli with a blank why": lambda w: by_cli(w, why=" "),
            "tool without an approval": lambda w: by_tool(w, approve=False),
            "dashboard on another run": lambda w: by_dashboard(w, **stale),
            "dashboard unconfirmed": lambda w: by_dashboard(w, confirmed=False),
            "review on another run": lambda w: by_review(w, **stale),
            "review of other terms": lambda w: by_review(w, terms_digest="0" * 64),
            "review with a direction it does not take": lambda w: by_review(w, instructions=ORDER),
        }
        with owned() as w:
            before = w.cards()
            for name, write in cases.items():
                with self.subTest(name):
                    self.assertFalse(write(w)["accepted"])
                    self.assert_nothing_owed(w, before)

    def test_a_worker_records_nothing_and_its_ticks_start_nothing(self):
        with owned() as w:
            before = w.cards()
            for kind in ("workspace", "ancestor"):
                with worker_origin(kind):
                    for surface, write in SURFACES.items():
                        with self.subTest(surface, kind=kind):
                            self.assertFalse(write(w)["accepted"])
            self.assert_nothing_owed(w, before)
            self.record(w, "review")
            with worker_origin("ancestor"):
                Gateway().tick()
            self.assertEqual((w.cards(), observations(w.decision_id)), (before, []))
            self.one_card(w, before)

    def test_a_commit_that_fails_leaves_neither_and_the_next_one_continues(self):
        real = rq.enroll_on

        def lost(conn: sqlite3.Connection, *args: Any) -> None:
            real(conn, *args)
            raise sqlite3.OperationalError("disk I/O error")
        for surface in SURFACES:
            with self.subTest(surface), owned() as w:
                before = w.cards()
                with mock.patch("factonio.orchestrator.retry_continuation.enroll_on", lost), contextlib.suppress(sqlite3.Error):
                    self.assertFalse(SURFACES[surface](w)["accepted"])
                self.assert_nothing_owed(w, before)
                self.record(w, surface)
                self.one_card(w, before)


class TestApprovalBinding(OwnerCase):
    """An approval is given on the evidence shown then. It authorizes no other one, at whichever step that changed."""

    CHANGES: dict[str, Callable[[RetryWorld], Any]] = {
        "re-run": lambda w: w.rerun(), "same-run correction": lambda w: w.correct_assessment("Something else"),
        "newer round": lambda w: w.verified(w.build_id, "new", {"branch": BRANCH, "base_branch": "main"})}

    def test_evidence_replaced_after_the_approval_needs_a_new_approval(self):
        for name, change in self.CHANGES.items():
            with self.subTest(name), owned() as w:
                out = by_tool(w, meanwhile=partial(change, w))
                self.assertFalse(out["accepted"])
                self.assertIn("no human approval", out["error"])
                self.assertEqual((trail(DECISIONS), trail("SELECT * FROM retry_continuations")), ([], []))
                before = w.cards()
                self.assertTrue(by_tool(w)["accepted"], "a fresh approval is given on what is there now")
                self.assertEqual(w.cards(), before)

    def test_evidence_replaced_inside_the_recording_records_nothing(self):
        for name, change in self.CHANGES.items():
            for step, owner, attr in (("before the read", retry_continuation, "read_pins"), ("before the append", retry_limit, "log_decision_once")):
                with self.subTest(name, step=step), owned() as w:
                    real, pending = log_decision_once if attr == "log_decision_once" else retry_continuation.read_pins, [change]

                    def raced(*args: Any, w: RetryWorld = w, real: Any = real, pending: list[Any] = pending, **kwargs: Any) -> Any:
                        while pending:
                            pending.pop()(w)
                        return real(*args, **kwargs)
                    with mock.patch.object(owner, attr, raced):
                        out = by_tool(w)
                    self.assertFalse(out["accepted"])
                    self.assertIn("ask for a new approval", out["error"])
                    self.assertEqual((trail(DECISIONS), trail("SELECT * FROM retry_continuations")), ([], []))


class TestRerunAfterADecision(OwnerCase):
    """A decision ends when its assessment runs again (unpinned), and never counts when its evidence could not be read: every
    reader agrees, and one named way leads on."""

    def test_every_surface_names_the_same_recovery_and_it_allows_exactly_one_build(self):
        for surface, incomplete in itertools.product(("cli", "tool", "dashboard"), (False, True)):
            with self.subTest(surface, incomplete=incomplete), owned() as w:
                with w.unreadable_spec() if incomplete else contextlib.nullcontext():
                    self.record(w, surface)
                if not incomplete:
                    self.assertEqual(self.served()["state"], "build_allowed")
                    w.rerun()
                first, before, charged = w.assessment_id, w.cards(), w.charged()
                view, says = self.served(), DECIDED_UNPROVEN if incomplete else DECIDED_BEFORE
                self.assertEqual((view["state"], view["sentence"], view["decision"]), ("owner_decision", says, None))
                self.assertEqual({a["disabled_reason"] for a in view["offered"]} | {view["blocked_reason"]}, {says})
                self.assertIn(DECIDE_AGAIN, self.refused_build(w)[0])
                self.assertIn(DECIDE_AGAIN, json.dumps(by_cli(w)))
                Gateway().tick()
                seen = self.last(w)
                self.assertEqual((seen["disposition"], seen["release"], seen["reviewed_delivery"], w.cards(), w.charged()),
                                 ("unproven" if incomplete else "stale", DECIDE_AGAIN, f"{BRANCH}@{w.head}", before, charged))
                edit("UPDATE tasks SET status = 'archived' WHERE id = ?", first)
                w.assessment_id = self.refused_build(w)[1]["assessment_task_id"]
                self.assertNotEqual(w.assessment_id, first)
                w.rerun()  # the new Card's first run
                old, before = w.decision_id, w.cards()
                self.assertTrue(by_cli(w)["accepted"])
                w.decision_id = next(r["id"] for r in trail(DECISIONS) if r["id"] != old)
                self.one_card(w, before)

    def test_a_reviewed_decision_and_one_without_a_schedule_keep_their_effect(self):
        for surface in ("review", "cli"):
            with self.subTest(surface), owned() as w:
                # the cli decision is one recorded before decisions had a schedule
                with mock.patch("factonio.orchestrator.retry_continuation.enroll_on") if surface == "cli" else \
                        contextlib.nullcontext():
                    self.assertTrue(SURFACES[surface](w)["accepted"])
                w.rerun()
                self.assertEqual(self.served()["state"], "build_allowed")
                self.assertTrue(w.by_hand(**SEED)["task_id"])

    def test_evidence_that_changed_at_the_append_starts_nothing_by_hand_either(self):
        def changed(*args: Any, **kwargs: Any) -> Any:
            spec_file_path(WS).write_text("# Changed\n", encoding="utf-8")
            return log_decision_once(*args, **kwargs)
        with owned() as w:
            with mock.patch.object(retry_limit, "log_decision_once", changed):
                w.decision_id = by_cli(w)["decision_id"]
            before, charged = w.cards(), w.charged()
            with self.assertRaisesRegex(ValueError, DECIDE_AGAIN):
                w.by_hand(**SEED)
            Gateway().tick()
            seen = self.last(w)
            self.assertEqual((seen["disposition"], seen["within_target"], w.cards(), w.charged()), ("unproven", False, before, charged))
            self.assertIn(DECIDE_AGAIN, seen["release"])
            edit("UPDATE tasks SET status = 'archived' WHERE id = ?", w.assessment_id)
            self.assertNotEqual(self.refused_build(w)[1]["assessment_task_id"], w.assessment_id, "the named way")

    def test_an_archived_build_stays_archived_on_every_surface(self):
        with owned() as w:
            with w.unreadable_spec():
                self.record(w, "cli")
            self.assertTrue(host(lambda kb, conn: kb.archive_task(conn, w.build_id)))
            before, charged = w.cards(), w.charged()
            Gateway().tick()
            told = self.refused_build(w)
            self.assertIsNone(told[1]["assessment_task_id"])
            self.assertIn("spec.md cannot be read whole", told[0])
            for text in (told[0], self.last(w)["release"]):
                self.assertIn(decide_again(w.build_id), text)
            self.assertIn(ARCHIVED_FIRST, json.dumps(by_cli(w)))
            memo.clear()
            self.assertNotIn(DECIDED_UNPROVEN, _client()[1].get(f"{API}/v2/workstreams/{WS}").text, "the Desktop offers no new one either")
            self.assertEqual((w.cards(), w.charged(), self.last(w)["within_target"]), (before, charged, False))


class TestRunsTargetsAndRaces(OwnerCase):
    def test_a_rerun_or_moved_target_after_the_decision_starts_nothing(self):
        moves: dict[str, Callable[[RetryWorld], Any]] = {
            "evidence_changed": lambda w: w.rerun(), "delivery_moved": lambda w: w.advance("a = 9\n")}
        for surface in SURFACES:
            for reason, move in moves.items():
                with self.subTest(surface, reason=reason), owned() as w:
                    self.record(w, surface)
                    move(w)
                    before, tips = w.cards(), w.branches()
                    Gateway().tick()
                    self.assertEqual((w.cards(), w.branches(), self.last(w)["disposition"], self.last(w)["reason"]),
                                     (before, tips, "stale", reason))

    def test_a_rerun_while_recording_is_refused_or_never_continued(self):
        for surface, module in (("cli", retry_limit), ("tool", retry_limit), ("dashboard", retry_limit), ("review", retry_review)):
            with self.subTest(surface), owned() as w:
                before = w.cards()

                def rerun_first(*args: Any, w: RetryWorld = w, **kwargs: Any) -> Any:
                    w.rerun()
                    return log_decision_once(*args, **kwargs)
                sent: Optional[Fields] = offer(w) if surface == "review" else None
                with mock.patch.object(module, "log_decision_once", rerun_first):
                    out = SURFACES[surface](w) if sent is None else post(sent)
                if surface in ("dashboard", "review"):
                    self.assertEqual(out["status"], 409, out)
                if surface != "cli":
                    self.assertFalse(out["accepted"], "only the CLI confirms and records in one step")
                    self.assert_nothing_owed(w, before)
                    continue
                w.decision_id = out["decision_id"]  # no surface run pin: recorded as before, but on no proven run
                Gateway().tick()
                self.assertEqual((w.cards(), self.last(w)["disposition"]), (before, "unproven"))

    def test_a_manual_request_racing_the_tick_leaves_one_first_action(self):
        for surface in SURFACES:
            for choice in ("complete_fix", "different_approach"):
                with self.subTest(surface, choice=choice), owned(choice=choice) as w:
                    before, tips = w.cards(), w.branches()
                    self.record(w, surface)
                    race(Gateway().tick, by_hand=[partial(w.by_hand, idempotency_key="k")])
                    w.make_due()
                    Gateway().tick()
                    (made,) = w.cards() - before
                    self.assertEqual((self.last(w)["disposition"], self.last(w)["action"]["card_id"]), ("queued", made))
                    self.assertEqual(len(w.branches()) - len(tips), 1 if choice == "complete_fix" else 0)

    def test_a_reviewed_grant_used_by_hand_after_a_rerun_is_not_repeated(self):
        with owned() as w:
            self.record(w, "review")
            w.rerun()  # the reviewed run stays the one its inventory is read from
            made = w.by_hand()["task_id"]
            before = w.cards()
            Gateway().tick()
            seen = self.last(w)
            self.assertEqual((w.cards(), seen["disposition"], seen["origin"], seen["within_target"], seen["action"]["card_id"]),
                             (before, "queued", "manual", False, made))


if __name__ == "__main__":
    unittest.main()
