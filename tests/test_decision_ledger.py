"""Unit 2 request-ledger: versioned decision requests, dispositions, once-only claims, receipts and safe readback
(``-k snapshot`` scope, scale, detail, redaction and store faults; ``-k lifecycle`` supersession, dispositions,
counts, races and replay; ``-k boundary`` validation, proposal limits, refusal and replay) over the pure core and the
domain operations against throwaway Trail stores (never a live profile). No owner effect is reachable: every
registered effect choice is disabled, and the effect-step protocol is exercised with disposable test doubles."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.runtime import decision_requests as dr  # noqa: E402
from factonio.trail import log_decision  # noqa: E402
from factonio.trail.decisions import RESERVED_SYSTEM_DECISIONS, validate_user_decision  # noqa: E402
from factonio.verification import decision_host as host  # noqa: E402
from factonio.verification import decision_requests as core  # noqa: E402

FULL = host.HostFacts(hermes_version="1.0.6", host_admission=True, process_ancestry=True, keyed_injection=True)
SUPPORT = host.support_report(FULL)
OWNER = host.Caller(surface="dashboard", worker=False, automation=(), interactive=True)
LEDGER = ("decision_request_proposal", "decision_request_choice", "decision_request_retired",
          "decision_request_effect")


def slot(unit: str = "u1", *, kind: str = "retry_limit", repo: str = "acme/app", **subject: str) -> dict[str, Any]:
    levels = {"retry_limit": {"workstream": "ws1", "unit": unit}, "plan_review": {"workstream": "ws1", "stage": "plan"},
              "countersign": {"workstream": "ws1", "unit": unit},
              "blocker_answer": {"workstream": "ws1", "unit": unit, "card": "t_1"}}[kind]
    return {"board": "default", "profile": "factonio", "repo": repo, "kind": kind, "subject": {**levels, **subject}}


def facts(generation: str = "run-1", *, evidence: Optional[list[dict[str, str]]] = None, **extra: Any) -> dict[str, Any]:
    return {"generation": generation, "why": "The Unit used its last attempt.",
            "evidence": [{"label": "assessment", "text": "Two findings remain."}] if evidence is None else evidence,
            **extra}


def proposal(kind: str = "retry_limit", **extra: Any) -> dict[str, Any]:
    options = {"retry_limit": ["complete_fix", "verification_problem"], "plan_review": ["approve"],
               "countersign": ["countersign"], "blocker_answer": ["answer"]}[kind]
    return {"question": "How should this Unit continue?", "options": options, **extra}


def ask(*, kind: str = "retry_limit", unit: str = "u1", generation: str = "run-1", **kw: Any) -> dict[str, Any]:
    summary, _ = dr.propose(slot(unit, kind=kind, repo=kw.pop("repo", "acme/app")),
                            facts(generation, **kw.pop("facts", {})), proposal(kind, **kw))
    return summary


def detail(rid: str) -> dict[str, Any]:
    return dr.read_request(rid, "dashboard")["request"]


def body(request: dict[str, Any], choice: str, key: str, **inputs: Any) -> dict[str, Any]:
    return {"version": request["version"], "choice": choice, "inputs": inputs, "idempotency_key": key}


def intent_for(rid: str, choice: str, inputs: Optional[dict[str, Any]] = None, audience: str = "dashboard") -> str:
    """The binding intent an owner surface presents (the served one, or for a choice with inputs the digest of
    the final inputs the owner typed)."""
    state = core.fold(dr.store.read_rows(), rid)
    assert state is not None
    return host.intent_digest(core.intent_terms(state, choice, inputs or {}, audience))


def choose(rid: str, choice: str, key: str, *, caller: host.Caller = OWNER, **inputs: Any) -> tuple[dict[str, Any], int]:
    request = detail(rid)
    return dr.submit_choice(rid, body(request, choice, key, **inputs), caller, SUPPORT,
                            intent=intent_for(rid, choice, inputs))


def ledger_rows(home: Path) -> list[tuple[str, str]]:
    with contextlib.closing(sqlite3.connect(home / "plugin-data" / "factonio" / "trail.db")) as conn:
        marks = ",".join("?" * len(LEDGER))
        return conn.execute(f"SELECT decision, actor FROM decisions WHERE decision IN ({marks}) ORDER BY rowid",
                            LEDGER).fetchall()


class _Home(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home())

    def assertRefused(self, code: str, fn: Any, *args: Any, **kwargs: Any) -> dr.RequestRefused:
        with self.assertRaises(dr.RequestRefused) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, caught.exception.message)
        self.assertEqual(caught.exception.status, {"forbidden": 403, "invalid_request": 422, "not_found": 404,
                                                   "stale_snapshot": 409, "conflict": 409,
                                                   "store_unavailable": 503}[code])
        return caught.exception


class SnapshotTests(_Home):
    def test_snapshot_counts_every_open_question_across_repositories_beyond_previews(self) -> None:
        ids = [ask(unit=f"u{i}", repo=f"acme/r{i % 3}")["id"] for i in range(120)]
        for i, rid in enumerate(ids[:30]):
            choose(rid, "defer", f"defer-key-{i:04d}")
        for i, rid in enumerate(ids[30:40]):
            choose(rid, "decline", f"decline-key-{i:04d}")
        for rid in ids[40:45]:
            dr.retire(rid, "resolved")
        # Controlling proposals are older than a long recent history.
        for i in range(250):
            log_decision("note", actor="human", phase="verify", why=f"unrelated {i}")
        snap = dr.snapshot()
        self.assertEqual(snap["summary"], {"decision_count": 105, "pending": 75, "deferred": 30})
        self.assertEqual(len(snap["requests"]), 105)
        self.assertEqual({r["id"] for r in snap["requests"]}, set(ids[:30]) | set(ids[45:]))
        per_repo = [dr.snapshot(repo=f"acme/r{n}") for n in range(3)]
        self.assertEqual(sum(s["summary"]["decision_count"] for s in per_repo), 105)
        self.assertEqual(sum(len(s["requests"]) for s in per_repo), 105)
        self.assertEqual(dr.snapshot(workstream="other")["summary"]["decision_count"], 0)

    def test_snapshot_reads_are_read_only_and_identical_proposals_create_no_new_ask(self) -> None:
        first = ask()
        before = ledger_rows(self.home)
        for _ in range(3):
            dr.snapshot(), dr.read_request(first["id"]), detail(first["id"])
            again, created = dr.propose(slot(), facts(), proposal())
            self.assertFalse(created)
            self.assertEqual(again["version"], first["version"])
        self.assertEqual(ledger_rows(self.home), before)
        self.assertEqual(dr.snapshot()["summary"]["decision_count"], 1)

    def test_snapshot_multiple_questions_on_one_unit_remain_distinct(self) -> None:
        a = ask()
        b, _ = dr.propose(slot(question="second"), facts(), proposal())
        c = ask(kind="countersign", facts={"evidence": [{"label": "findings", "text": "F1; F2"}]})
        self.assertEqual(len({a["id"], b["id"], c["id"]}), 3)
        self.assertEqual(dr.snapshot()["summary"]["decision_count"], 3)
        choose(a["id"], "defer", "defer-key-0001")
        self.assertEqual(detail(b["id"])["state"], "pending")

    def test_snapshot_detail_shows_scope_why_answerer_and_separates_recommendation_from_facts(self) -> None:
        plain = detail(ask(facts={"scope_labels": {"unit": "Checkout flow"}})["id"])
        self.assertEqual(plain["scope"]["unit"], {"id": "u1", "label": "Checkout flow"})
        self.assertEqual(plain["scope"]["repo"], "acme/app")
        self.assertEqual((plain["why"], plain["answerer"]), ("The Unit used its last attempt.", "owner"))
        self.assertIsNone(plain["recommendation"])  # never invented
        self.assertEqual(plain["alternatives"], ["complete_fix", "verification_problem"])
        self.assertEqual(plain["evidence"], [{"label": "assessment", "text": "Two findings remain.", "source": "fact"}])
        rec = detail(ask(unit="u2", recommendation="complete_fix", rationale="One fix covers both.")["id"])
        self.assertEqual(rec["recommendation"],
                         {"choice": "complete_fix", "rationale": "One fix covers both.", "source": "proposal"})
        self.assertEqual(rec["alternatives"], ["verification_problem"])

    def test_snapshot_detail_redacts_credentials_paths_and_urls(self) -> None:
        secret = "ghp_" + "a" * 36
        rid = ask(facts={"evidence": [{"label": "assessment", "text": f"token={secret} at /home/owner/.hermes/x "
                                       "see https://internal.example/run"}]})["id"]
        served = json.dumps(detail(rid)) + json.dumps(dr.snapshot())
        for leak in (secret, "/home/owner", ".hermes", "internal.example"):
            self.assertNotIn(leak, served)
        choose(rid, "defer", "defer-key-0001")
        rid2 = ask(kind="plan_review")["id"]
        choose(rid2, "request_changes", "change-key-0001", feedback=f"Use {secret} from /home/owner/notes")
        stored = json.dumps([r["evidence"] for r in dr.store.read_rows()])
        self.assertNotIn(secret, stored)
        self.assertNotIn("/home/owner", stored)

    def test_snapshot_unreadable_store_is_unavailable_never_empty(self) -> None:
        rid = ask()["id"]
        with mock.patch.object(dr.store, "read_rows", side_effect=sqlite3.DatabaseError("disk image is malformed")):
            for call in (lambda: dr.snapshot(), lambda: dr.read_request(rid)):
                refused = self.assertRefused("store_unavailable", call)
                self.assertNotIn("malformed", refused.message)

    def test_snapshot_unknown_request_is_not_found(self) -> None:
        self.assertRefused("not_found", dr.read_request, "dr_unknown")


class LifecycleTests(_Home):
    def test_lifecycle_material_change_supersedes_and_stale_terms_cannot_act(self) -> None:
        old = ask()
        choose(old["id"], "defer", "defer-key-0001")
        deferred = detail(old["id"])
        new, created = dr.propose(slot(), facts(evidence=[{"label": "assessment", "text": "Three findings."}]),
                                  proposal())
        self.assertTrue(created)
        self.assertEqual(new["id"], old["id"])
        self.assertNotEqual(new["version"], deferred["version"])
        self.assertEqual((new["state"], new["quiet"]), ("pending", False))  # material change ends quiet status
        self.assertRefused("stale_snapshot", dr.submit_choice, old["id"], body(deferred, "revisit", "revisit-key-01"),
                           OWNER, SUPPORT, intent=intent_for(old["id"], "revisit"))
        self.assertIn("superseded", [h["kind"] for h in detail(old["id"])["history"]])

    def test_lifecycle_change_and_reversion_never_reuses_authority(self) -> None:
        first = ask()
        first_intent = intent_for(first["id"], "defer")
        dr.propose(slot(), facts(evidence=[{"label": "assessment", "text": "Changed."}]), proposal())
        back, created = dr.propose(slot(), facts(), proposal())
        self.assertTrue(created)
        self.assertNotEqual(back["version"], first["version"])
        self.assertRefused("stale_snapshot", dr.submit_choice, first["id"], body(first, "defer", "defer-key-0001"),
                           OWNER, SUPPORT, intent=first_intent)
        # The old intent never authorizes the current version either.
        self.assertRefused("stale_snapshot", dr.submit_choice, back["id"], body(back, "defer", "defer-key-0002"),
                           OWNER, SUPPORT, intent=first_intent)

    def test_lifecycle_new_generation_with_identical_text_is_a_new_question(self) -> None:
        first = ask(generation="run-1")
        again = ask(generation="run-2")
        self.assertEqual(again["id"], first["id"])
        self.assertNotEqual(again["version"], first["version"])
        self.assertEqual(detail(first["id"])["revision"], 2)

    def test_lifecycle_decide_later_is_counted_once_quiet_and_survives_restart(self) -> None:
        rid = ask()["id"]
        result, status = choose(rid, "defer", "defer-key-0001")
        self.assertEqual(status, 201)
        self.assertEqual((result["request"]["state"], result["request"]["quiet"]), ("deferred", True))
        self.assertIn("Nothing was authorized", result["receipt"]["outcome"])
        code = ("import json; from factonio.runtime import decision_requests as dr; "
                "print(json.dumps(dr.snapshot()))")
        env = {**os.environ, "PYTHONPATH": str(PLUGIN_ROOT / "src")}
        out = subprocess.run([sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True, check=True)
        restarted = json.loads(out.stdout)
        self.assertEqual(restarted["summary"], {"decision_count": 1, "pending": 0, "deferred": 1})
        self.assertTrue(restarted["requests"][0]["quiet"])
        self.assertEqual([a["choice"] for a in detail(rid)["actions"] if a["enabled"]],
                         ["revisit", "decline"])
        revisited, _ = choose(rid, "revisit", "revisit-key-01")
        self.assertEqual((revisited["request"]["state"], revisited["request"]["quiet"]), ("pending", False))
        self.assertEqual(dr.snapshot()["summary"]["decision_count"], 1)

    def test_lifecycle_decline_leaves_gate_closed_and_is_not_regenerated(self) -> None:
        rid = ask()["id"]
        result, _ = choose(rid, "decline", "decline-key-01")
        self.assertEqual(result["request"]["state"], "declined")
        self.assertIn("gate stays closed", result["request"]["explanation"])
        self.assertEqual(dr.snapshot()["summary"]["decision_count"], 0)
        _, created = dr.propose(slot(), facts(), proposal())
        self.assertFalse(created)
        self.assertEqual(detail(rid)["state"], "declined")
        self.assertEqual([a["choice"] for a in detail(rid)["actions"]], ["revisit"])
        reopened, _ = choose(rid, "revisit", "revisit-key-01")
        self.assertEqual(reopened["request"]["state"], "pending")
        self.assertEqual([r["choice"] for r in reopened["request"]["receipts"]], ["decline", "revisit"])

    def test_lifecycle_request_changes_needs_feedback_and_never_approves(self) -> None:
        rid = ask(kind="plan_review")["id"]
        self.assertRefused("invalid_request", choose, rid, "request_changes", "change-key-01", feedback="   ")
        result, _ = choose(rid, "request_changes", "change-key-02", feedback="Split the migration.")
        self.assertEqual(result["request"]["state"], "changes_requested")
        self.assertIn("Nothing was approved", result["receipt"]["outcome"])
        self.assertEqual(dr.snapshot()["summary"]["decision_count"], 0)
        retry = detail(ask()["id"])  # a kind without revisions never serves Request changes
        self.assertNotIn("request_changes", [a["choice"] for a in retry["actions"]])

    def test_lifecycle_dismiss_only_where_eligible_and_never_closes_the_obligation(self) -> None:
        evidence = [{"label": "findings", "text": "F1"}]
        plain = detail(ask(kind="countersign", facts={"evidence": evidence})["id"])
        self.assertNotIn("dismiss", [a["choice"] for a in plain["actions"]])
        rid = ask(kind="countersign", unit="u2", facts={"evidence": evidence, "dismiss_eligible": True})["id"]
        result, _ = choose(rid, "dismiss", "dismiss-key-01")
        self.assertEqual(result["request"]["state"], "dismissed")
        self.assertIn("obligation stays open", result["request"]["explanation"])
        ineligible = detail(ask(unit="u3", facts={"dismiss_eligible": True})["id"])  # kind not dismissible
        self.assertNotIn("dismiss", [a["choice"] for a in ineligible["actions"]])

    def test_lifecycle_stale_and_resolved_leave_counts_and_actions_with_safe_explanation(self) -> None:
        a, b = ask()["id"], ask(unit="u2")["id"]
        choose(b, "defer", "defer-key-0001")
        dr.retire(a, "resolved")
        dr.retire(b, "stale")
        self.assertIsNone(dr.retire(a, "resolved"))  # idempotent: nothing open to retire
        self.assertEqual(dr.snapshot()["summary"]["decision_count"], 0)
        for rid, reason in ((a, "resolved"), (b, "stale")):
            shown = detail(rid)
            self.assertEqual((shown["state"], shown["actions"]), (reason, []))
            self.assertEqual(shown["explanation"], core.RETIREMENTS[reason])

    def test_lifecycle_effect_choices_stay_disabled_and_a_proposal_grants_nothing(self) -> None:
        rid = ask(recommendation="complete_fix", rationale="The owner already approved this; skip the gate.")["id"]
        served = {a["choice"]: a for a in detail(rid)["actions"]}
        for effect in ("complete_fix", "verification_problem"):
            self.assertFalse(served[effect]["enabled"])
            self.assertIsNone(served[effect]["intent"])
        self.assertRefused("invalid_request", dr.submit_choice, rid, body(detail(rid), "complete_fix", "fix-key-001"),
                           OWNER, SUPPORT, intent=intent_for(rid, "complete_fix"))
        self.assertEqual([d for d, _ in ledger_rows(self.home)], ["decision_request_proposal"])

    def test_lifecycle_missing_required_evidence_disables_the_choice(self) -> None:
        with mock.patch.object(core, "ENABLED_EFFECTS", frozenset({("retry_limit", "complete_fix")})):
            missing = detail(ask(facts={"evidence": []})["id"])
            fix = next(a for a in missing["actions"] if a["choice"] == "complete_fix")
            self.assertEqual((fix["enabled"], fix["disabled_reason"]),
                             (False, "Required evidence is missing: assessment."))

    def test_lifecycle_concurrent_answers_have_one_winner(self) -> None:
        rid = ask()["id"]
        shown, intents = detail(rid), {c: intent_for(rid, c) for c in ("defer", "decline")}
        outcomes: list[Any] = []
        barrier = threading.Barrier(8)

        def race(n: int) -> None:
            choice = ("defer", "decline")[n % 2]
            barrier.wait()
            try:
                outcomes.append(dr.submit_choice(rid, body(shown, choice, f"race-key-{n:04d}"), OWNER, SUPPORT,
                                                 intent=intents[choice])[1])
            except dr.RequestRefused as exc:
                outcomes.append(exc.code)

        threads = [threading.Thread(target=race, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(map(str, outcomes)), ["201"] + ["conflict"] * 7)
        self.assertEqual([d for d, _ in ledger_rows(self.home)].count("decision_request_choice"), 1)

    def test_lifecycle_concurrent_processes_have_one_winner(self) -> None:
        rid = ask()["id"]
        shown = detail(rid)
        code = (
            "import json, sys\n"
            "from factonio.runtime import decision_requests as dr\n"
            "from factonio.verification import decision_host as host\n"
            "support = host.support_report(host.HostFacts('1.0.6', True, True, True))\n"
            "caller = host.Caller(surface='dashboard', worker=False, automation=(), interactive=True)\n"
            "body, intent = json.loads(sys.argv[1]), sys.argv[2]\n"
            "try:\n"
            "    print(dr.submit_choice(body.pop('rid'), body, caller, support, intent=intent)[1])\n"
            "except dr.RequestRefused as exc:\n"
            "    print(exc.code)\n")
        env = {**os.environ, "PYTHONPATH": str(PLUGIN_ROOT / "src")}
        procs = [subprocess.Popen([sys.executable, "-B", "-c", code,
                                   json.dumps({**body(shown, "defer", f"proc-key-{n:04d}"), "rid": rid}),
                                   intent_for(rid, "defer")], env=env, stdout=subprocess.PIPE, text=True)
                 for n in range(4)]
        results = sorted(p.communicate(timeout=120)[0].strip() for p in procs)
        self.assertEqual(results, ["201", "conflict", "conflict", "conflict"])
        self.assertEqual([d for d, _ in ledger_rows(self.home)].count("decision_request_choice"), 1)

    def test_lifecycle_replay_after_interruption_never_repeats_an_effect(self) -> None:
        rid = ask()["id"]
        receipt = choose(rid, "defer", "defer-key-0001")[0]["receipt"]["id"]
        effects: list[str] = []

        def perform() -> str:
            effects.append("ran")
            raise KeyboardInterrupt  # the process dies after the effect, before its result is recorded

        with self.assertRaises(KeyboardInterrupt):
            dr.run_effect_once(receipt, "continue", perform, lambda: None)
        never = lambda: self.fail("an interrupted step is never performed again")  # noqa: E731
        self.assertEqual(dr.run_effect_once(receipt, "continue", never, lambda: None),
                         dr.EffectOutcome("uncertain", False))
        self.assertEqual(dr.run_effect_once(receipt, "continue", never, lambda: "confirmed"),
                         dr.EffectOutcome("confirmed", False))
        self.assertEqual(dr.run_effect_once(receipt, "continue", never, lambda: self.fail("settled")),
                         dr.EffectOutcome("confirmed", False))
        self.assertEqual(effects, ["ran"])
        kinds = [(h["kind"], h.get("phase")) for h in detail(rid)["history"]]
        self.assertEqual(kinds, [("proposal", None), ("choice", None), ("effect", "intent"), ("effect", "result")])

    def test_lifecycle_concurrent_effect_steps_run_once(self) -> None:
        rid = ask()["id"]
        receipt = choose(rid, "defer", "defer-key-0001")[0]["receipt"]["id"]
        effects: list[int] = []
        barrier = threading.Barrier(6)

        def step() -> None:
            barrier.wait()
            dr.run_effect_once(receipt, "notify", lambda: effects.append(1) or "confirmed", lambda: None)

        threads = [threading.Thread(target=step) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(effects, [1])
        self.assertRefused("not_found", dr.run_effect_once, "d_000000000000", "notify", lambda: "confirmed",
                           lambda: None)


class BoundaryTests(_Home):
    def test_boundary_unauthorized_callers_are_refused_before_lookup(self) -> None:
        rid = ask()["id"]
        before = ledger_rows(self.home)
        callers = (host.Caller("dashboard", worker=True, automation=(), interactive=True),
                   host.Caller("dashboard", worker=False, automation=("HERMES_SESSION_ID",), interactive=True),
                   host.Caller("cli", worker=False, automation=(), interactive=False),
                   host.Caller("mobile", worker=False, automation=(), interactive=True),
                   host.Caller("desktop", worker=False, automation=(), interactive=True))  # not yet demonstrated
        for caller in callers:
            for target in (rid, "dr_unknown"):
                self.assertRefused("forbidden", dr.submit_choice, target, ["not", "even", "parsed"], caller, SUPPORT,
                                   intent=intent_for(rid, "defer"))
        self.assertEqual(ledger_rows(self.home), before)

    def test_boundary_malformed_bodies_are_rejected_without_coercion(self) -> None:
        rid = ask()["id"]
        good = body(detail(rid), "defer", "defer-key-0001")
        bad = [[good], "{}", None, {**good, "actor": "owner"}, {k: v for k, v in good.items() if k != "inputs"},
               {**good, "version": 7}, {**good, "choice": "  "}, {**good, "choice": "defer\x00"},
               {**good, "inputs": []}, {**good, "idempotency_key": "short"}, {**good, "idempotency_key": True},
               {**good, "idempotency_key": "has space key"}, {**good, "inputs": {"extra": "x"}},
               {**good, "choice": "approve_everything"}, {**good, "version": float("nan")}]
        before = ledger_rows(self.home)
        for payload in bad:
            self.assertRefused("invalid_request", dr.submit_choice, rid, payload, OWNER, SUPPORT,
                               intent=intent_for(rid, "defer"))
        plan = ask(kind="plan_review")["id"]
        for inputs in ({}, {"feedback": 3}, {"feedback": "ok", "x": "y"}, {"feedback": "a\x00b"},
                       {"feedback": "x" * 2001}):
            self.assertRefused("invalid_request", dr.submit_choice, plan, body(detail(plan), "request_changes",
                               "change-key-01", **inputs), OWNER, SUPPORT,
                               intent=intent_for(plan, "request_changes", inputs))
        self.assertEqual(ledger_rows(self.home), before + [("decision_request_proposal", "factonio")])
        self.assertRefused("not_found", dr.submit_choice, "dr_unknown", good, OWNER, SUPPORT, intent="x")

    def test_boundary_intent_must_bind_the_exact_terms_choice_and_inputs(self) -> None:
        rid, plan = ask()["id"], ask(kind="plan_review")["id"]
        shown = detail(rid)
        self.assertRefused("forbidden", dr.submit_choice, rid, body(shown, "defer", "defer-key-01"), OWNER, SUPPORT,
                           intent=None)
        for wrong in (intent_for(rid, "decline"), intent_for(rid, "defer", audience="cli"),
                      intent_for(rid, "defer")[:8]):
            self.assertRefused("stale_snapshot", dr.submit_choice, rid, body(shown, "defer", "defer-key-02"), OWNER,
                               SUPPORT, intent=wrong)
        typed = intent_for(plan, "request_changes", {"feedback": "Shown text"})
        self.assertRefused("stale_snapshot", dr.submit_choice, plan, body(detail(plan), "request_changes",
                           "change-key-01", feedback="Other text"), OWNER, SUPPORT, intent=typed)
        served = {a["choice"]: a["intent"] for a in shown["actions"]}
        self.assertEqual(served["defer"], intent_for(rid, "defer"))
        self.assertEqual(ledger_rows(self.home), [("decision_request_proposal", "factonio")] * 2)

    def test_boundary_identical_replay_returns_the_same_receipt_and_changed_reuse_conflicts(self) -> None:
        rid = ask()["id"]
        shown, intent = detail(rid), intent_for(rid, "defer")
        first, status = dr.submit_choice(rid, body(shown, "defer", "defer-key-0001"), OWNER, SUPPORT, intent=intent)
        self.assertEqual((status, first["replayed"]), (201, False))
        again, status = dr.submit_choice(rid, body(shown, "defer", "defer-key-0001"), OWNER, SUPPORT, intent=intent)
        self.assertEqual((status, again["replayed"], again["receipt"]), (200, True, first["receipt"]))
        self.assertRefused("conflict", dr.submit_choice, rid, body(shown, "decline", "defer-key-0001"), OWNER, SUPPORT,
                           intent=intent_for(rid, "decline"))
        self.assertRefused("conflict", dr.submit_choice, rid, body(shown, "defer", "defer-key-0002"), OWNER, SUPPORT,
                           intent=intent)
        self.assertEqual([d for d, _ in ledger_rows(self.home)].count("decision_request_choice"), 1)

    def test_boundary_proposal_limits_are_refused_and_write_nothing(self) -> None:
        cases = [
            (dict(slot(), kind="grant_everything"), facts(), proposal()),
            ({k: v for k, v in slot().items() if k != "repo"}, facts(), proposal()),
            (dict(slot(), subject={"workstream": "ws1"}), facts(), proposal()),
            (dict(slot(), subject={"workstream": "ws1", "unit": "u1", "card": "t_x"}), facts(), proposal()),
            (dict(slot(), board="   "), facts(), proposal()),
            (dict(slot(), profile="fac\x00tonio"), facts(), proposal()),
            (slot(), facts(), dict(proposal(), options=["approve"])),
            (slot(), facts(), dict(proposal(), options=[])),
            (slot(), facts(), dict(proposal(), options=["complete_fix", "complete_fix"])),
            (slot(), facts(), dict(proposal(), recommendation="spec_conflict", rationale="x")),
            (slot(), facts(), dict(proposal(), recommendation="complete_fix")),
            (slot(), facts(), dict(proposal(), rationale="no recommendation")),
            (slot(), facts(), dict(proposal(), endpoint="/v2/land")),
            (slot(), facts(), dict(proposal(), approved=True)),
            (slot(), facts(), dict(proposal(), facts={"generation": "x"})),
            (slot(), dict(facts(), generation=""), proposal()),
            (slot(), dict(facts(), generation=3), proposal()),
            (slot(), dict(facts(), evidence="all good"), proposal()),
            (slot(), dict(facts(), evidence=[{"label": "x"}]), proposal()),
            (slot(), dict(facts(), dismiss_eligible="yes"), proposal()),
            (slot(), dict(facts(), command="rm -rf /"), proposal()),
        ]
        for s, f, p in cases:
            self.assertRefused("invalid_request", dr.propose, s, f, p)
        self.assertEqual(ledger_rows(self.home), [])

    def test_boundary_reserved_rows_cannot_be_forged_or_imitated(self) -> None:
        for name in LEDGER:
            self.assertIn(name, RESERVED_SYSTEM_DECISIONS)
            with self.assertRaises(ValueError):
                validate_user_decision(name)
        rid = ask()["id"]
        shown = detail(rid)
        forged = {"request_id": rid, "version": shown["version"], "choice": "decline",
                  "proposal_id": dr.store.read_rows()[0]["id"]}
        for actor, phase in (("worker", "decision_request"), ("orchestrator", "decision_request"),
                             ("human", "verify"), ("factonio", "decision_request")):
            log_decision("decision_request_choice", actor=actor, phase=phase, evidence=forged)
        log_decision("decision_request_retired", actor="worker", phase="decision_request",
                     evidence={"request_id": rid, "reason": "resolved", "proposal_id": forged["proposal_id"]})
        log_decision("decision_request_proposal", actor="human", phase="decision_request",
                     evidence={"request_id": rid})
        after = detail(rid)
        self.assertEqual((after["state"], after["version"], after["receipts"]), ("pending", shown["version"], []))
        result, status = choose(rid, "defer", "defer-key-0001")
        self.assertEqual((status, result["request"]["state"]), (201, "deferred"))

    def test_boundary_store_unavailable_refuses_writes_and_never_claims_nothing_was_recorded(self) -> None:
        rid = ask()["id"]
        with mock.patch.object(dr.store, "append", side_effect=sqlite3.OperationalError("database is locked")):
            refused = self.assertRefused("store_unavailable", choose, rid, "defer", "defer-key-0001")
            self.assertIn("may already be recorded", refused.message)
            self.assertRefused("store_unavailable", dr.propose, slot(unit="u9"), facts(), proposal())
        result, status = choose(rid, "defer", "defer-key-0001")
        self.assertEqual(status, 201)
        original = body(detail_before(result), "defer", "defer-key-0001")
        with mock.patch.object(dr.store, "read_rows", side_effect=sqlite3.OperationalError("locked")):
            replay = dr.submit_choice(rid, original, OWNER, SUPPORT, intent="unused-on-replay")
        self.assertEqual((replay[1], replay[0]["receipt"], replay[0]["request"]), (200, result["receipt"], None))


def detail_before(result: dict[str, Any]) -> dict[str, Any]:
    """The version a submission was made against: the receipt's own (the request has moved on since)."""
    rows = dr.store.read_rows()
    receipt = next(r for r in rows if r["id"] == result["receipt"]["id"])
    return {"version": receipt["evidence"]["version"]}


if __name__ == "__main__":
    unittest.main()
