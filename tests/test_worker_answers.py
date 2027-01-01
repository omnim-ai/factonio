"""Worker questions: the owner's decision and the separate, guarded delivery to one Card."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import sqlite3
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from typing import Any
from unittest import mock

from tests import test_guarded_resume as gr
from tests import test_v2_workstreams as fx

from factonio import ledger
from factonio.config.config import in_worker_context
from factonio.orchestrator import actions, guarded_resume as guard, worker_questions as shell
from factonio.orchestrator.handoffs import handoff_question
from factonio.projections import guarded_resume as gc
from factonio.projections import inbox, interventions

REQUEST = {**gr.REQUEST, "attempts": [], "evidence": [], "schema": 1, "run_id": 7}
WAIT = gc.SavedWait(board="/b/kanban.db", generation="g", device=3, workstream="ws", card_id="t_a", block_event_id=20,
                    run_id=7, request_id="d_1", terms_digest="x", comment_id=4)


def _block(rows: list[dict[str, Any]] | None = None, kind: str = "blocked", **payload: Any) -> dict[str, Any]:
    row = {"id": "d_1", "ts_ms": 1, "decision": "intervention_request", "superseded": False, "evidence": REQUEST}
    return {"reason": "r", "replies_since": 0, "comments": {}, "rows": [row] if rows is None else rows,
            "event": {"id": 20, "run_id": 7, "kind": kind, "payload": {"kind": "needs_input", **payload}, "created_ms": 1}}


class _Boards(unittest.TestCase):
    """The disposable boards of `test_guarded_resume`, without its tests."""

    setUp = gr.TestGuardedResume.setUp
    _kb, _ask, _card, _read = (getattr(gr.TestGuardedResume, n) for n in ("_kb", "_ask", "_card", "_read"))

    def _question(self, card: str | None = None, **changes: Any) -> str:
        card = card or self._card()
        run = int(self._kb("claim_task", card).current_run_id)
        self.assertTrue(self._ask(card, run, **changes)["ok"])
        self.assertTrue(self._kb("block_task", card, reason="Which cases?", kind="needs_input", expected_run_id=run))
        handoff_question(task_id=card)
        return card

    def _other_block(self, card: str, waiting: bool = True) -> None:
        """Another kind of block, begun and over, before the Card's next question: it keeps that one out of triage."""
        if waiting:
            self.assertTrue(self._kb("unblock_task", card))
        self.assertIsNotNone(self._kb("claim_task", card))
        self.assertTrue(self._kb("block_task", card, reason="no access", kind="capability"))
        self.assertTrue(self._kb("unblock_task", card))

    def _item(self, card: str) -> Any:
        res = fx._client()[1].get(f"{fx.API}/v2/inbox")
        self.assertEqual(res.status_code, 200, res.text)
        return next((i for i in res.json()["items"] if i["card_id"] == card), None)

    def _actions(self, card: str) -> dict[str, Any]:
        return {a["pins"].get("option"): a for a in self._item(card)["actions"]}

    def _post(self, action: dict[str, Any], **changes: Any) -> tuple[int, Any]:
        body = {**action["pins"], "confirmed": True, **changes}
        res = fx._client()[1].post(f"{fx.API}{action['endpoint']}", json=body)
        return res.status_code, res.json() if res.status_code in (200, 201) else (res.json()["detail"]["code"], res.json()["detail"]["message"])

    def _effects(self, card: str) -> tuple[str, list[str], list[str], int]:
        """``(status, answer comments, events after the newest block, answer rows)``, read independently."""
        stream = self._read("tasks", card)[0]["tenant"]

        events = [e["kind"] for e in self._read("task_events", card)]
        after = events[len(events) - events[::-1].index("blocked"):] if "blocked" in events else events
        events = ledger.read(stream)
        asked = {e.id for e in events if e.type == "decision.asked" and e.data.get("facts", {}).get("card_id") == card}
        rows = [e for e in events if e.type == "decision.made" and e.cause in asked]
        return (self._read("tasks", card)[0]["status"], [c["body"] for c in self._read("task_comments", card) if c["author"] == "owner"],
                after, len(rows))

    def _release(self, card: str) -> Any:
        events = ledger.read(self._read("tasks", card)[0]["tenant"])
        return next(e for e in reversed(events) if e.type == "action.requested" and e.data["kind"] == "worker_question")

    def _pending(self, card: str, choice: str = "one") -> dict[str, Any]:
        action = self._actions(card)[choice]
        with mock.patch.object(guard, "resume_saved_wait", return_value=gc.ResumeOutcome("refused", "rolled_back")):
            status, result = self._post(action)
        self.assertEqual((status, result["delivery"]), (201, "pending"))
        self.assertIn("try again", result["message"])
        self.assertEqual(self._actions(card), {})
        return action


class TestCore(_Boards):
    def test_only_a_decision_bound_to_its_own_needs_input_block_is_a_question(self):
        card = self._question()
        stream = self._item(card)["workstream"]
        facts = shell.worker_facts(stream, card)
        self.assertIsNotNone(facts)
        from tests._repo_fixtures import seed_mode
        seed_mode("another-stream", "feature", "t_other")
        self.assertIsNone(shell.worker_facts("another-stream", card))
        with shell.open_board_ro() as conn:
            event = shell.intervention_reads.current_block(conn, card)
        for changed in (None, dict(event, kind="block_loop_detected"), dict(event, payload={"kind": "capability"}),
                        dict(event, run_id=event["run_id"] + 1)):
            with self.subTest(event=changed), mock.patch.object(shell.intervention_reads, "current_block", return_value=changed):
                self.assertIsNone(shell.worker_facts(stream, card))
        for rows in ([], [{**_block()["rows"][0], "superseded": True, "evidence": dict(REQUEST, run_id=event["run_id"])}]):
            with mock.patch.object(shell.intervention_reads, "card_trail_rows", return_value=rows):
                self.assertIsNone(shell.worker_facts(stream, card))
        with contextlib.closing(sqlite3.connect(self.board)) as db, db:
            db.execute("UPDATE tasks SET status='triage' WHERE id=?", (card,))
        self.assertIsNone(shell.worker_facts(stream, card))
        blocker = self._question(kind="blocker", options=[], recommendation=None)
        self.assertEqual(list(self._actions(blocker)), ["go_on"])

    def test_an_intent_is_bound_to_the_terms_the_operation_and_the_choice(self):
        from factonio.orchestrator.decisions import confirmation

        pins = self._actions(self._question())["one"]["pins"]
        intent = confirmation(**pins, note="")
        for key, value in (("option", "two"), ("question", "e_987654321abc"), ("digest", "b" * 64), ("stream", "other"), ("note", "OK")):
            self.assertNotEqual(intent, confirmation(**{**pins, "note": "", key: value}))

    def test_only_exact_served_pins_are_read(self):
        card = self._question()
        pins = self._actions(card)["one"]["pins"]
        client = fx._client()[1]
        bad = [None, [], pins, *[{**pins, "confirmed": True, k: v} for k, v in (
            ("confirmed", 1), ("confirmed", "true"), ("x", 0), ("op", "resume"), ("op", ["answer"]),
            ("digest", "0" * 63), ("question", "e_123456789abc\n"), ("option", "a\0"), ("option", []))]]
        for body in bad:
            with self.subTest(body=body):
                self.assertEqual(client.post(f"{fx.API}/v2/decide", content=json.dumps(body)).status_code, 422)
        self.assertEqual(self._effects(card), ("blocked", [], [], 0))

    def test_a_saved_answer_counts_only_with_the_exact_comment_it_added(self):
        card = self._question()
        one = self._actions(card)["one"]
        real = guard.host_add_comment()

        def changed(conn: Any, task: str, author: str, body: str) -> Any:
            return real(conn, task, author, body + " not this answer")

        with mock.patch.object(guard, "host_add_comment", return_value=changed):
            self.assertEqual(self._post(one)[1]["delivery"], "pending")
        self.assertEqual(self._effects(card), ("blocked", [], [], 1))
        actions.run(self._release(card))
        self.assertEqual(self._effects(card)[2], ["commented", "unblocked"])

    def test_delivery_on_restored_board_requires_the_same_history(self):
        card = self._question()
        one = self._pending(card)
        copy = self.board.with_name("copy.db")
        with contextlib.closing(sqlite3.connect(self.board)) as src, contextlib.closing(sqlite3.connect(copy)) as dst:
            src.backup(dst)
        os.replace(copy, self.board)
        actions.run(self._release(card))
        self.assertEqual(self._post(one)[1]["delivery"], "done")
        self.assertEqual(self._effects(card)[2:], (["commented", "unblocked"], 1))

    def test_no_delivery_on_a_replaced_board_with_a_different_history(self):
        card = self._question()
        one = self._pending(card)
        before = self._effects(card)
        copy = self.board.with_name("copy.db")
        with contextlib.closing(sqlite3.connect(self.board)) as src, contextlib.closing(sqlite3.connect(copy)) as dst:
            src.backup(dst)
            with dst:
                dst.execute("UPDATE task_events SET created_at=created_at-1 WHERE kind='blocked'")
        os.replace(copy, self.board)
        actions.run(self._release(card))
        self.assertEqual(self._post(one)[1]["delivery"], "refused")
        self.assertEqual(self._effects(card), before)


class TestRefusals(_Boards):
    """A Kanban worker (its Card is in the environment) and an agent of the worker profile without a Card."""

    WORKER = {"HERMES_KANBAN_TASK": "t_other", "HERMES_KANBAN_RUN_ID": "1"}
    AGENT = {"HERMES_PROFILE": "factonio"}

    def _refused(self, caller: dict[str, str], blocker: bool = False) -> None:
        card = self._question(kind="blocker", options=[], recommendation=None) if blocker else self._question()
        before = self._effects(card)
        with mock.patch.dict(os.environ, caller):
            item = self._item(card)
            self.assertEqual({(a["kind"], a["enabled"]) for a in item["actions"]}, {("decide", False)})
            self.assertTrue(all("owner" in a["disabled_reason"].lower() for a in item["actions"]))
            if not blocker:
                self.assertEqual(len(item["intervention"]["responses"]), 3)
            action = item["actions"][0]
            status, (code, message) = self._post(action)
            self.assertEqual((status, code), (403, "forbidden"))
            self.assertIn("owner-only", message)
            self.assertEqual(fx._client()[1].post(f"{fx.API}{action['endpoint']}", content=b"{").status_code, 403)
        self.assertEqual(self._effects(card), before)
        self.assertEqual(before, ("blocked", [], [], 0))

    def test_worker_answer_is_refused_403_before_the_body_is_read_and_changes_nothing(self):
        self._refused(self.WORKER)

    def test_worker_resume_is_refused_403_before_the_body_is_read_and_changes_nothing(self):
        self._refused(self.WORKER, blocker=True)

    def test_agent_answer_is_refused_403_before_the_body_is_read_and_changes_nothing(self):
        self._refused(self.AGENT)

    def test_agent_resume_is_refused_403_before_the_body_is_read_and_changes_nothing(self):
        self._refused(self.AGENT, blocker=True)

# The Build instruction as a worker needs it: stated here, never read from the renderer.
INVENTORY_RULE = {
    "a sound covered option proceeds": "use a cohesive, covered option within scope if one exists; it needs no owner question",
    "ask before the compromise": "split, duplicate or misplace a decision, lose coverage or force an unapproved compromise, ask first",
    "a no-edit limit still permits asking": "A no-edit limit restricts editing, not asking",
    "what the owner sees": "the failing check, the smallest exact inventory change, its impact, an alternative with its consequences, "
                           "and your recommendation with its reason",
    "request, then wait in this run": "Record `factonio_request_intervention(kind=\"decision\")`",
    "the wait": "then call `kanban_block(kind=\"needs_input\")` in this run",
    "no substitute": "A comment, a PR tradeoff or a generic blocker does not ask",
    "no weaker check": "a weaker check is never an option to offer",
    "exact terms only": "Without explicit owner permission for these exact terms, neither edit the inventory nor work around it",
    "refusal, silence and drift": "respect a refusal, read silence as no permission, and ask anew if the terms change",
    "existing permission": "Permission already given holds within its scope; do not ask for it again",
    "no agent approval": "No agent approves",
    "no implied permission": "A Retry, an unblock or an unchanged command digest is not edit permission",
    "execution is separate": "Edit permission is not the owner-only approval to execute Harness commands where that is required",
    "no fresh grant for normal checks": "validate-only and already authorized checks need no new grant",
    "kept: clean preflight": "fix every failure:",
    "kept: owner-only approval": "Never run `hermes factonio harness approve`: it is owner-only",
    "kept: no loosening": "Never loosen a hook, threshold, baseline or `sync_commit` to pass"}


def _undelivered(body: str) -> list[str]:
    """The parts of `INVENTORY_RULE` that the verification contract of a Card ``body`` does not state."""
    contract = body.partition("## Repo Verification Contract\n")[2].partition("## Information Barrier\n")[0]
    return [name for name, text in INVENTORY_RULE.items() if text not in contract]


def _show(title: str, **values: Any) -> None:
    sys.stderr.write(f"\n  [{title}]\n" + "".join(f"    {k}: {v}\n" for k, v in values.items()))


class TestInventoryHandoff(_Boards):
    """An inventory limit against the design: what the PM and each Build are told, and what the owner is then asked. Both
    prove delivery only: not that a model notices the conflict, nor that the owner can answer from this host."""

    LISTED, UNLISTED = "app/pricing.py", "app/rounding.py"
    KNOWN = ("Repair the rounding decision. Known conflict: the required inventory check lists only app/pricing.py; a separate "
             "app/rounding.py would be unlisted. Inventory edits are not authorized.")
    LATE = "Round every price the same way."  # names no inventory, check or permission
    TERMS: dict[str, Any] = {
        "headline": "Add app/rounding.py to the pricing inventory, or hold for a revised scope?",
        "why": "The required inventory check fails: app/rounding.py is not listed. Moving rounding into the API adapter would pass "
               "but split the pricing decision.",
        "options": [{"id": "add-one-source", "label": "Add only app/rounding.py to the pricing paths",
                     "consequence": "The check covers one more source. Every other path, hook and threshold stays."},
                    {"id": "hold", "label": "Hold for a revised scope, inventory unchanged",
                     "consequence": "The repair waits. Coverage and the current module boundaries stay."}],
        "recommendation": {"option_id": "add-one-source", "why": "It keeps rounding in one covered core module."},
        "evidence": [{"label": "Failing check", "detail": "inventory: app/rounding.py is outside every feature path"},
                     {"label": "Smallest change", "detail": "harness.json, feature_map pricing, paths: add app/rounding.py"}]}

    def setUp(self) -> None:
        super().setUp()
        from factonio.harness import bootstrap_verify_harness
        from tests._harness_fixtures import _commit_all, _write

        self.repo = self.home / "dev" / "sample"
        _write(self.repo, self.LISTED, "def price(x):\n    return x\n")
        bootstrap_verify_harness("acme/sample", hooks=[{"name": "inventory", "kind": "static_check", "command": "true", "optional": False}])
        self.manifest = self.repo / ".factonio" / "harness.json"
        data = json.loads(self.manifest.read_text(encoding="utf-8"))
        data["feature_map"] = [{**data["feature_map"][0], "id": "pricing", "paths": [self.LISTED]}]
        self.manifest.write_text(json.dumps(data, indent=2), encoding="utf-8")
        _commit_all(self.repo, "harness")

    def _build(self, brief: str, workstream: str = "") -> tuple[str, str, str]:
        """``(Card, its persisted body, Workstream)`` of a Build from the normal spawn path."""
        from factonio.orchestrator import spawn_build_card
        from factonio.config.config import run_data_dir
        from tests._repo_fixtures import complete_define, definition

        if not workstream:
            define = self._card()
            workstream = str(self._read("tasks", define)[0]["tenant"])
            (run_data_dir(workstream) / "definition.json").write_text(json.dumps(definition("rounding")))
            complete_define(workstream, define, has_ui=False)
        card = str(spawn_build_card("acme/sample", workstream, "Rounding", brief, unit="rounding")["task_id"])
        return card, str(self._read("tasks", card)[0]["body"]), workstream

    def _repair(self, brief: str) -> tuple[str, str, str]:
        """``(Card, its persisted body, finding id)`` of the Retry that a rejected first Build gets."""
        first, _, workstream = self._build(self.LATE)
        self._finish(first, {"phase": "build", "head_sha": "1" * 40})
        review = self._kb("create_task", title="[verify:code] rounding", body="## Factonio Code Check Card\n- Unit: `rounding`\n", assignee="factonio",
                          tenant=workstream, skills=["factonio:verify-code"], parents=[first])
        from tests._repo_fixtures import seed_review

        findings = [{"rule": "one rounding rule", "kind": "code", "severity": "blocking", "location": self.LISTED,
                     "issue": "refunds round differently"}]
        seed_review(workstream, {"code": review, "behavior": f"{review}_behavior"}, repository="acme/sample",
                    unit="rounding", build=first, head="1" * 40, verdicts={"code": "reject", "behavior": "pass"},
                    findings={"code": findings})
        self._finish(review, {"verdict": "reject", "head_sha": "1" * 40, "findings": findings})
        card, body, _ = self._build(brief, workstream)
        return card, body, f"{review}#1"

    def _finish(self, card: str, metadata: dict[str, Any]) -> None:
        from tests._repo_fixtures import _no_plugin_scan

        run = int(self._kb("claim_task", card).current_run_id)
        with _no_plugin_scan():
            self.assertTrue(self._kb("complete_task", card, summary="done", metadata=metadata, expected_run_id=run))

    def _requests(self, card: str) -> list[dict[str, Any]]:
        from factonio import trail

        return [r for r in trail.query_decisions(card_id=card) if r["decision"] == "intervention_request"]

    def _audit(self) -> tuple[list[str], bool]:
        """``(changed sources outside the inventory, a gate was loosened)`` from the real audit of the checkout."""
        from factonio.harness import audit_harness

        found = audit_harness(str(self.repo), base_ref="HEAD")
        return found["uncovered_changed_files"], found["gate_loosening"]["loosened"]

    def test_briefs(self):
        skill = self.mgr.find_plugin_skill("factonio:orchestrator").read_text(encoding="utf-8")
        fan_out = skill.partition("### 3. Fan-Out Build\n")[2].partition("\n### ")[0]
        errors = skill.partition("## Error Handling\n")[2]
        (flag,) = [line for line in fan_out.splitlines() if "inventory conflicts" in line]
        (waits,) = [line for line in errors.splitlines() if "`needs_input`" in line]
        for text in ("initial and repair briefs", "required check, design at risk, permission limits"):
            self.assertIn(text, flag)
        for text in ("decide routine choices", "Inventory exceptions are the owner's", "exact Inbox question; never answer it"):
            self.assertIn(text, waits)
        _show("PM guidance from the plugin", brief=flag, blocked_card=waits)

        first, first_body, _ = self._build(self.LATE)
        repair, repair_body, finding = self._repair(self.LATE)
        known, known_body, known_finding = self._repair(self.KNOWN)
        for name, card, body, brief, found in (("first Build, found late", first, first_body, self.LATE, None),
                                               ("repair, found late", repair, repair_body, self.LATE, finding),
                                               ("repair, flagged by the PM", known, known_body, self.KNOWN, known_finding)):
            with self.subTest(name):
                self.assertEqual(body.partition("## Unit\n")[2].partition("\n")[0], brief)
                self.assertEqual("## Findings Ledger" in body, found is not None)
                self.assertEqual(_undelivered(body), [])
                if found:
                    self.assertIn(f"- Mandatory findings: `{found}`", body)
                (rule,) = [line for line in body.splitlines() if line.startswith("Inventory conflicts:")]
                _show(name, card=card, supplied_brief=brief, mandatory_finding=found or "none (first Build)", delivered_rule=rule)
        for name, text in INVENTORY_RULE.items():  # each part lost from a repair is noticed, whatever else it says
            with self.subTest(lost=name):
                self.assertIn(name, _undelivered(repair_body.replace(text, "")))
        stripped = "\n".join(line for line in repair_body.splitlines() if not line.startswith("Inventory conflicts:"))
        self.assertEqual(_undelivered(stripped), [name for name in INVENTORY_RULE if not name.startswith("kept: ")])

        # The options such a Build weighs, under the real audit. The covered one asks nothing and nothing stops it.
        self._kb("claim_task", repair)
        manifest, listed = self.manifest.read_text(encoding="utf-8"), self.repo / self.LISTED
        listed.write_text(listed.read_text(encoding="utf-8") + "\n\ndef rounded(x):\n    return round(x, 2)\n", encoding="utf-8")
        covered = self._audit()
        (self.repo / self.UNLISTED).write_text("def rounded(x):\n    return round(x, 2)\n", encoding="utf-8")
        unlisted = self._audit()
        weaker = json.loads(manifest)
        weaker["hooks"] = [{**hook, "optional": True} for hook in weaker["hooks"]]
        self.manifest.write_text(json.dumps(weaker, indent=2), encoding="utf-8")
        weakened = self._audit()
        self.assertEqual((covered, unlisted, weakened), (([], False), ([self.UNLISTED], False), ([self.UNLISTED], True)))
        self.assertEqual((self._read("tasks", repair)[0]["status"], self._requests(repair), self._item(repair)), ("running", [], None))
        _show("options under the real audit (uncovered sources, gate loosened)", covered_module=covered, unlisted_source=unlisted,
              weaker_check=weakened, covered_card="running, no request, not in the Inbox")

    def test_question(self):
        card, body, finding = self._repair(self.KNOWN)
        self.assertEqual(_undelivered(body), [])
        run = int(self._kb("claim_task", card).current_run_id)
        before = self.manifest.read_bytes()
        self.assertFalse(self._ask(card, run + 1, **self.TERMS)["ok"])  # another run cannot supply the question
        self._kb("add_comment", card, "factonio", self.TERMS["headline"])
        with self._worker(card, run):
            (refused,) = self._block_check()
        self.assertEqual(refused["action"], "block")  # nor does a comment stand in for it
        self.assertEqual((self._requests(card), self._item(card)), ([], None))

        receipt = self._ask(card, run, **self.TERMS)
        self.assertEqual((receipt["ok"], receipt["card_id"], receipt["run_id"], receipt["kind"]), (True, card, run, "decision"))
        self.assertIsNone(self._item(card))  # asked, not yet waiting
        with self._worker(card, run):
            self.assertEqual(self._block_check(), [])
        self.assertTrue(self._kb("block_task", card, reason="Inventory decision", kind="needs_input", expected_run_id=run))

        task, item, detail = self._waiting(card, run, self.TERMS)
        sends = {a["pins"]["option"]: (a["enabled"], a["disabled_reason"]) for a in item["actions"]}
        _show("claimed repair", card=card, run=run, mandatory_finding=finding, delivered_rule="complete")
        _show("request sent by the fixture", **self.TERMS)
        _show("receipt", **{k: receipt[k] for k in ("request_id", "card_id", "run_id", "kind")})
        _show("board", status=task["status"], block_kind=task["block_kind"])
        _show("Inbox item", id=item["id"], kind=item["kind"], needs_you=item["needs_you"], **{
            k: item["intervention"][k] for k in ("type", "who_can_act", "headline", "why", "options", "recommendation", "answer", "request_key")})
        _show("Inbox detail", id=detail["item"]["id"], request_key=detail["request_key"], evidence=detail["evidence"])
        _show("direct Send (separate from visibility; may be off here)", **sends)

        # Drift: the same run corrects its terms. The question is a new one, and what was served for the old one no longer fits.
        drifted = {**self.TERMS, "headline": "Add app/money.py to the pricing inventory, or hold for a revised scope?"}
        again = self._ask(card, run, **drifted)
        self.assertEqual((again["ok"], again["supersedes_id"]), (True, receipt["request_id"]))
        _, moved, _ = self._waiting(card, run, drifted)
        self.assertNotEqual(moved["intervention"]["request_key"], item["intervention"]["request_key"])
        old, now = ({(a["pins"]["digest"], a["pins"]["option"]) for a in i["actions"]} for i in (item, moved))
        self.assertEqual((len(old), len(now), old & now), (2, 2, set()))
        with self.assertRaises(AssertionError):  # the check itself tells these terms from the earlier ones
            self._waiting(card, run, self.TERMS)
        with self.assertRaises(AssertionError):  # and this run from another
            self._waiting(card, run + 1, drifted)

        self.assertEqual(self._effects(card), ("blocked", [], [], 0))
        self.assertEqual(self.manifest.read_bytes(), before)
        from factonio.harness import get_harness_approval_status

        self.assertFalse(get_harness_approval_status(str(self.repo))["approved"])
        _show("after a changed proposal", request_key=moved["intervention"]["request_key"], status="blocked", answers=0,
              inventory="unchanged", command_approval="none")

    def _worker(self, card: str, run: int) -> Any:
        return mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card, "HERMES_KANBAN_RUN_ID": str(run)})

    def _block_check(self) -> list[Any]:
        return self.mgr.invoke_hook("pre_tool_call", tool_name="kanban_block", args={"reason": "Inventory decision", "kind": "needs_input"})

    def _waiting(self, card: str, run: int, terms: dict[str, Any]) -> tuple[dict[str, Any], Any, Any]:
        """``(board row, Inbox item, detail)`` once each shows ``card`` waiting in ``run`` for the owner on exactly ``terms``."""
        task, blocked = self._read("tasks", card)[0], [e for e in self._read("task_events", card) if e["kind"] == "blocked"][-1]
        self.assertEqual((task["status"], task["block_kind"], blocked["run_id"]), ("blocked", "needs_input", run))
        handoff_question(task_id=card)
        item = self._item(card)
        res = fx._client()[1].get(f"{fx.API}/v2/inbox/{item['id']}")
        self.assertEqual(res.status_code, 200, res.text)
        detail, asked = res.json(), item["intervention"]
        self.assertEqual((item["kind"], item["needs_you"], asked["type"], asked["who_can_act"], asked["answer"]),
                         ("reply_blocked", True, "decision", interventions.OWNER, None))
        self.assertEqual({k: asked[k] for k in ("headline", "why", "recommendation")}, {k: terms[k] for k in ("headline", "why", "recommendation")})
        self.assertEqual(asked["options"], [{**o, "recommended": o["id"] == terms["recommendation"]["option_id"]} for o in terms["options"]])
        self.assertEqual((detail["item"]["id"], detail["request_key"], detail["evidence"]), (item["id"], asked["request_key"], terms["evidence"]))
        self.assertEqual(detail["item"]["intervention"], asked)
        return task, item, detail


class TestPriorAnswers(unittest.TestCase):
    def test_an_answer_is_a_decision_only_of_the_block_its_wait_names(self):
        def answer(row_id: str, block: Any, ts_ms: int) -> dict[str, Any]:
            return {"id": row_id, "ts_ms": ts_ms, "decision": "decision.made", "actor": "human", "why": row_id, "result": "recorded",
                    "superseded": False, "evidence": {"wait": {**asdict(WAIT), "block_event_id": block}}}

        def prior(*rows: dict[str, Any]) -> list[list[str]]:
            events = [{"id": i, "run_id": i, "kind": k, "created_ms": ms, "payload": {}}
                      for i, k, ms in ((20, "blocked", 1000), (21, "unblocked", 3000), (30, "blocked", 5000), (31, "unblocked", 5000), (40, "blocked", 5000))]
            facts = {"assignee": "factonio", "runs": [], "comments": [], "events": events, "rows": list(rows)}
            served = interventions.detail({"id": "x", "kind": "reply_blocked", "card_id": "t_a", "intervention": None}, facts)["prior"]
            return [[d["id"] for d in p["decisions"]] for p in served]  # newest block (30) first

        note = {**answer("note", 0, 5400), "decision": "note", "evidence": None}
        # Every time shares the second the current block (40) started in: only the stored wait tells them apart.
        self.assertEqual(prior(answer("a", 20, 5100), answer("b", 30, 5200), answer("current", 40, 5300), note), [["note", "b"], ["a"]])
        self.assertEqual(prior(answer("a", 20, 2000), answer("none", None, 2000), answer("text", "20", 2000), {**note, "ts_ms": 2000}), [[], ["note", "a"]])


class TestStores(_Boards):
    def _ledger(self, query: str = "") -> list[tuple[str, Any, str, str]]:
        res = fx._client()[1].get(f"{fx.API}/v2/trail{query}")
        self.assertEqual(res.status_code, 200, res.text)
        return [(i["label"], i["result"], i["result_label"], i["why"]) for i in res.json()["items"] if i["code"] == "decision.made"]

    def test_a_rolled_back_answer_is_never_shown_as_answered_or_recorded(self):
        card = self._question()
        one = self._actions(card)["one"]
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("disk full")):
            self.assertEqual(self._post(one)[0], 503)
        self.assertEqual(self._ledger(), [])
        self.assertEqual(self._effects(card), ("blocked", [], [], 0))
        self.assertEqual(self._post(self._actions(card)["two"])[0], 201)
        saved = ("Owner chose: 1x and 2x", "recorded", "Recorded", REQUEST["headline"])
        for query in ("", "?preset=human", "?q=recorded"):
            self.assertEqual(self._ledger(query), [saved])
        self._question(card, headline="Another question?")
        res = fx._client()[1].get(f"{fx.API}/v2/inbox/{self._item(card)['id']}")
        self.assertEqual([(d["label"], d["result"], d["why"]) for p in res.json()["prior"] for d in p["decisions"]
                          if d["label"] != "Workstream started"], [("Owner answered", "recorded", "1x and 2x")])

    def test_an_answer_whose_board_cannot_be_read_is_not_shown_as_recorded(self):
        card = self._question()
        one = self._actions(card)["one"]
        for error in (sqlite3.OperationalError("unreadable"), OSError("missing")):
            with self.subTest(error=error), mock.patch.object(shell, "open_board_ro", side_effect=error):
                self.assertEqual(self._post(one)[0], 503)
                self.assertEqual(self._ledger(), [])
        self.assertEqual(self._post(one)[0], 201)
        self.assertEqual([row[:2] for row in self._ledger()], [("Owner chose: 1x only", "recorded")])

    def test_the_saved_answer_of_the_current_question_is_not_in_the_history_of_the_one_before(self):
        card = self._question()
        self._pending(card)
        self._other_block(card)
        self._question(card, headline="Another question?")
        self._pending(card, "two")
        res = fx._client()[1].get(f"{fx.API}/v2/inbox/{self._item(card)['id']}")
        self.assertEqual([[d["why"] for d in p["decisions"] if d["label"] == "Owner answered"] for p in res.json()["prior"]],
                         [[], ["1x only"]])
        self.assertEqual(res.json()["item"]["intervention"]["answer"], {"option_id": "two", "label": "1x and 2x"})

    def test_a_refused_release_is_reported_by_what_the_card_waits_on_afterwards(self):
        card = self._question()
        one = self._pending(card)
        request = self._release(card)
        with mock.patch.object(shell, "open_board_ro", side_effect=sqlite3.OperationalError("unreadable")):
            actions.run(request)
        self.assertEqual(self._post(one)[1]["delivery"], "pending")
        self._other_block(card)
        self._question(card, headline="Another question?")
        before = self._read("task_events", card)
        actions.run(request)
        self.assertEqual(self._post(one)[1]["delivery"], "done")  # its own comment and an unblock since that stop
        self.assertEqual(self._read("task_events", card), before)
        self.assertEqual(sorted(self._actions(card)), ["one", "two"])

    def test_an_unavailable_lock_says_a_saved_answer_is_kept_and_an_unsent_one_was_not_saved(self):
        card, fresh = self._question(), self._question()
        one = self._pending(card)
        unsent = self._actions(fresh)["one"]
        before = [(self._effects(c), self._read("task_events", c)) for c in (card, fresh)]
        lock = f"{self.board}.factonio-spawn.lock"
        if os.path.exists(lock):
            os.unlink(lock)
        os.mkdir(lock)
        actions.run(self._release(card))
        self.assertEqual(self._post(one)[1]["delivery"], "pending")
        self.assertEqual([(self._effects(c), self._read("task_events", c)) for c in (card, fresh)], before)
        self.assertEqual(self._item(card)["intervention"]["answer"], {"option_id": "one", "label": "1x only"})
        status, result = self._post(unsent)  # a failed release lock no longer prevents saving a new answer
        self.assertEqual((status, result["delivery"], self._effects(fresh)), (201, "pending", ("blocked", [], [], 1)))
        os.rmdir(lock)
        for c in (card, fresh):
            actions.run(self._release(c))
            status, comments, _, rows = self._effects(c)
            self.assertEqual((status, len(comments), rows), ("ready", 1, 1))


class TestOwner(_Boards):
    """Outside a Kanban worker only."""

    def setUp(self) -> None:
        if in_worker_context():  # read before the isolated home, which hides the worker running this suite
            if os.environ.get("FACTONIO_REQUIRE_OWNER_CLI_TESTS") == "1":
                self.fail("FACTONIO_REQUIRE_OWNER_CLI_TESTS=1 requires running outside Kanban worker context")
            self.skipTest("the owner's answer runs outside Kanban worker context (enforced in CI)")
        super().setUp()

    def _answered(self, card: str, label: str = "1x only", status: str = "ready", between: tuple[str, ...] = ()) -> None:
        got = self._effects(card)
        self.assertEqual((got[0], got[2], got[3]), (status, ["commented", *between] + ["unblocked"] * (status == "ready"), 1))
        (comment,) = got[1]
        self.assertTrue(comment.startswith(f"Owner's answer: {label}\n"), comment)

    def test_one_click_comments_once_and_resumes_only_the_card_that_asked(self):
        card, other = self._question(), self._question()
        item = self._item(card)
        self.assertEqual([(a["kind"], a["label"], a["enabled"], a["confirmation"], a["pins"]["option"]) for a in item["actions"]],
                         [("decide", "1x only", True, "confirm", "one"), ("decide", "1x and 2x", True, "confirm", "two")])
        self.assertEqual(self._post(self._actions(card)["two"])[0], 201)
        self._answered(card, "1x and 2x")
        self.assertIsNone(self._item(card))
        self.assertEqual(self._effects(other), ("blocked", [], [], 0))

    def test_competing_and_repeated_clicks_have_one_effect(self):
        card = self._question()
        actions = self._actions(card)
        with ThreadPoolExecutor(4) as pool:
            got = list(pool.map(self._post, [actions["one"], actions["two"]] * 2))
        self.assertEqual(sorted(status for status, _ in got), [200, 201, 409, 409])
        winner = ("1x only", "1x and 2x")[[s for s, _ in got].index(201) % 2]
        self.assertEqual(len({r["decision_id"] for s, r in got if s in (200, 201)}), 1)
        self._answered(card, winner)
        for action in actions.values():  # a second tab, after the Card left the Inbox
            status, result = self._post(action)
            if action["label"] == winner:
                self.assertEqual((status, result["delivery"]), (200, "done"))
            else:
                self.assertEqual((status, result[0]), (409, "conflict"))
                self.assertIn(f"Already answered: {winner}.", result[1])
        self._answered(card, winner)

    def test_a_malformed_forged_or_foreign_choice_changes_nothing(self):
        card, other = self._question(), self._question()
        one = self._actions(card)["one"]
        for changes, status in (({"confirmed": False}, 422), ({"extra": 1}, 422), ({"op": "land"}, 422),
                                ({"option": "three"}, 409), ({"digest": "0" * 64}, 409), ({"note": "a\0"}, 422)):
            with self.subTest(changes=changes):
                self.assertEqual(self._post(one, **changes)[0], status)
        for key in ("stream", "question", "digest"):
            self.assertEqual(self._post(one, **{key: self._actions(other)["one"]["pins"][key]})[0], 409)
        self.assertEqual(self._post(one, question="nope")[0], 422)
        raw = '{"option":"one","option":"two"}'
        self.assertEqual(fx._client()[1].post(f"{fx.API}{one['endpoint']}", content=raw).status_code, 422)
        for each in (card, other):
            self.assertEqual(self._effects(each), ("blocked", [], [], 0))

    def test_a_replaced_or_closed_question_is_never_answered(self):
        card = self._question()
        stale = self._actions(card)["one"]
        run = int(self._read("task_runs", card)[-1]["id"])
        self.assertTrue(self._ask(card, run, headline="Another question?")["ok"])
        self.assertEqual(self._post(stale)[0], 409)
        handoff_question(task_id=card)
        self.assertEqual(self._effects(card), ("blocked", [], [], 0))
        current = self._actions(card)["one"]
        self.assertTrue(self._kb("unblock_task", card))
        self.assertEqual(self._post(current)[0], 409)
        self.assertEqual(self._effects(card), ("ready", [], ["unblocked"], 0))

    def test_a_correction_racing_the_click_is_refused_inside_the_board_lock(self):
        card = self._question()
        one = self._actions(card)["one"]
        run = int(self._read("task_runs", card)[-1]["id"])
        real = guard.answer_board

        @contextlib.contextmanager
        def changed() -> Any:
            self.assertTrue(self._ask(card, run, headline="Another question?")["ok"])
            with real() as opened:
                yield opened

        with mock.patch.object(guard, "answer_board", changed):
            status, result = self._post(one)
        self.assertEqual((status, result["delivery"]), (201, "refused"))
        self.assertEqual(self._effects(card), ("blocked", [], [], 1))

    def test_a_failed_resume_is_shown_after_refresh_and_retried_without_answering_again(self):
        card = self._question()
        retry = self._pending(card)
        self._answered(card, status="blocked")
        item = self._item(card)
        self.assertEqual((item["intervention"]["answer"], item["intervention"]["responses"], item["needs_you"]),
                         ({"option_id": "one", "label": "1x only"}, [], False))
        self.assertIn("waiting", item["sentence"])
        actions.run(self._release(card))
        self.assertEqual(self._post(retry)[1]["delivery"], "done")
        self._answered(card)

    def test_concurrent_retries_resume_once_and_the_others_say_it_was_answered(self):
        card = self._question()
        retry = self._pending(card)
        request = self._release(card)
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(actions.run, [request] * 4)), [True] * 4)
        self.assertEqual(self._post(retry)[1]["delivery"], "done")
        self.assertEqual(len([e for e in ledger.read(request.stream) if e.type == "action.settled" and e.cause == request.id]), 1)
        self._answered(card)

    def _overtaken(self, card: str, then: Any) -> tuple[int, Any]:
        """The reply to answering ``card`` with ``one`` while ``then`` happens after the save and before its release."""
        real = guard.resume_saved_wait

        def release(wait: Any) -> Any:
            self.assertEqual(len(self._effects(card)[1]), 1)  # the answer is on the Card by now
            self.assertTrue(then())
            return real(wait)

        with mock.patch.object(guard, "resume_saved_wait", release):
            return self._post(self._actions(card)["one"])

    def test_an_answer_saved_before_another_client_resumed_the_card_is_reported_as_saved(self):
        card = self._question()
        late = self._actions(card)["two"]
        status, result = self._overtaken(card, lambda: self._kb("unblock_task", card))
        self.assertEqual((status, result["delivery"]), (201, "done"))
        self._answered(card)  # one comment, one unblock, one row
        self.assertIsNone(self._item(card))
        status, (code, message) = self._post(late)
        self.assertEqual((status, code), (409, "conflict"))
        self.assertIn("Already answered: 1x only.", message)
        self._answered(card)

    def test_an_answer_saved_before_the_worker_corrected_its_question_is_reported_as_saved_for_the_earlier_one(self):
        card = self._question()
        late, run = self._actions(card)["two"], int(self._read("task_runs", card)[-1]["id"])
        got = self._overtaken(card, lambda: self._ask(card, run, headline="Another question?")["ok"])
        self.assertEqual((got[0], got[1]["delivery"]), (201, "refused"))
        self.assertIn("no longer waits", got[1]["message"])
        handoff_question(task_id=card)
        self._answered(card, status="blocked")  # one comment, no unblock
        item = self._item(card)
        self.assertEqual((item["intervention"]["headline"], item["intervention"]["answer"], sorted(self._actions(card))),
                         ("Another question?", None, ["one", "two"]))
        self.assertEqual(self._post(late)[1][0], "conflict")
        self._answered(card, status="blocked")

    def test_an_answer_to_an_unresumed_question_names_the_saved_one(self):
        card = self._question()
        late = self._actions(card)["two"]
        self._pending(card)
        status, (code, message) = self._post(late)
        self.assertEqual((status, code), (409, "conflict"))
        self.assertIn("Already answered: 1x only.", message)
        self._answered(card, status="blocked")

    def test_an_old_retry_never_touches_a_later_block(self):
        card = self._question()
        retry = self._pending(card)
        actions.run(self._release(card))
        self.assertEqual(self._post(retry)[0], 200)
        self._other_block(card, waiting=False)
        self._question(card)
        before = self._read("task_events", card)
        actions.run(self._release(card))
        status, result = self._post(retry)
        self.assertEqual((status, result["delivery"], result["replayed"]), (200, "done", True))
        self.assertEqual((self._read("task_events", card), self._read("tasks", card)[0]["status"]), (before, "blocked"))
        self.assertEqual(sorted(self._actions(card)), ["one", "two"])  # the earlier answer is not this question's

    def test_a_comment_like_the_answer_never_counts_as_one(self):
        card = self._question()
        self._kb("add_comment", card, "owner", "Owner's answer: 1x only")
        self.assertEqual(sorted(self._actions(card)), ["one", "two"])
        self.assertIsNone(self._item(card)["intervention"]["answer"])

    def test_a_store_failing_midway_keeps_nothing_and_the_next_click_answers_once(self):
        card = self._question()
        one = self._actions(card)["one"]
        with mock.patch.object(guard, "wait_refusal", side_effect=sqlite3.OperationalError("disk I/O error")):
            self.assertEqual(self._post(one)[1]["delivery"], "pending")
        self.assertEqual(self._effects(card), ("blocked", [], [], 1))
        self.assertEqual(self._post(one)[0], 200)
        actions.run(self._release(card))
        self._answered(card)

    def test_a_lost_commit_reply_is_settled_by_reading_and_never_repeated(self):
        card, real = self._question(), guard.answer_board

        @contextlib.contextmanager
        def lost() -> Any:
            with real() as opened:
                yield opened
            raise sqlite3.OperationalError("reply lost")

        with mock.patch.object(guard, "answer_board", lost):
            self.assertEqual(self._post(self._actions(card)["one"])[1]["delivery"], "pending")
        actions.run(self._release(card))
        self._answered(card)

    def test_an_unconfirmed_save_or_resume_is_never_reported_as_success(self):
        card = self._question()
        one = self._pending(card)
        self._answered(card, status="blocked")
        with mock.patch.object(guard, "resume_saved_wait", return_value=gc.ResumeOutcome("unknown", "x")):
            actions.run(self._release(card))
        self.assertEqual(self._post(one)[1]["delivery"], "pending")
        self._answered(card, status="blocked")

    def test_a_pause_withholds_both_and_cannot_slip_past_the_release(self):
        from factonio.orchestrator import pause_workstream, resume_workstream

        card, fresh = self._question(), self._question()
        retry, one = self._pending(card), self._actions(fresh)["one"]
        for each in (card, fresh):
            pause_workstream(self._item(each)["workstream"], why="hold")
        self.assertTrue(all(a["enabled"] for a in self._item(fresh)["actions"]))
        for action, expected in ((retry, 200), (one, 201)):
            status, result = self._post(action)
            self.assertEqual((status, result["delivery"]), (expected, "pending"))
        actions.run(self._release(card))
        self._answered(card, status="blocked", between=("linked",))
        self.assertEqual(self._effects(fresh), ("blocked", [], ["linked"], 1))
        self.assertTrue(resume_workstream(self._item(card)["workstream"])["ok"])
        actions.run(self._release(card))
        self._answered(card, between=("linked",))

        third, held = self._question(), []
        real = guard.resume_saved_wait

        def releasing(wait: Any) -> Any:
            with open(f"{self.board}.factonio-spawn.lock", "r+b") as lock:  # every pause waits for this lock
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held.append(True)
            return real(wait)

        with mock.patch.object(guard, "resume_saved_wait", releasing):
            self.assertEqual(self._post(self._actions(third)["one"])[0], 201)
        self.assertEqual(held, [True])

    def test_an_unknown_pause_state_or_an_unsupported_hermes_sends_nothing(self):
        card = self._question()
        one = self._actions(card)["one"]
        with mock.patch.object(guard, "host_supported", return_value=False):
            self.assertTrue(all(a["enabled"] for a in self._item(card)["actions"]))
            status, result = self._post(one)
            self.assertEqual((status, result["delivery"]), (201, "pending"))
            self.assertIn(guard.WAIT_FOR_HOST, result["message"])
        with mock.patch.object(actions, "gate_state", side_effect=sqlite3.OperationalError("unknown")):
            actions.run(self._release(card))
        self.assertEqual(self._effects(card), ("blocked", [], [], 1))


class TestGoal(unittest.TestCase):
    def test_the_goal_is_served_only_when_it_adds_to_the_title(self):
        def goal(value: Any, title: str = "Export orders") -> Any:
            fact = {"card_id": "t_a", "title": title, "status": "blocked", "unit_key": None, "created_ms": 1, "block": _block(), "reason": "r", "message": "r"}
            (item,) = inbox.reply_items([fact], goal=value, workstream="ws", repo="acme-sample", deep_link="/v2/workstreams/ws")
            return item["intervention"]["goal"]

        self.assertEqual(goal("Order history export"), "Order history export")
        self.assertEqual([goal("Export orders"), goal("ws"), goal(None)], [None, None, None])


if __name__ == "__main__":
    unittest.main()
