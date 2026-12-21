"""Unit 2 request-ledger: versioned decision requests, dispositions, once-only claims, receipts and safe readback
(``-k snapshot`` scope, scale, detail, redaction and store faults; ``-k lifecycle`` supersession, dispositions,
stale retirement, counts, races and replay; ``-k boundary`` validation, proposal limits, refusal, final-input binding
and replay) over the pure core, the domain operations, real projected inbox items (#642's rejection retirement,
global and session scope) and the public `/v2` routes, all against throwaway homes and Trail stores (never a live
profile). No owner effect is reachable: every registered effect choice is disabled, and the effect-step protocol is
exercised with disposable test doubles."""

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
from typing import Any, Callable, Optional, Sequence
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from dashboard.bootstrap import schemas  # noqa: E402
from tests import test_decision_host as dh_tests  # noqa: E402
from tests import test_v2_rejection_retirement as rr  # noqa: E402

from factonio.projections import inbox  # noqa: E402
from factonio.projections import workstreams as ws  # noqa: E402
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
ITEM_KINDS = {"retry_limit": "retry_limit_decision", "plan_review": "approve_design", "countersign": "review_rejection",
              "blocker_answer": "reply_blocked"}
# The live served inbox items of the current test (item id -> what governs a request about it): a disposable stand-in
# for `inbox.governing` of one global inbox read; `RealInbox*` tests use real projected inbox items instead.
LIVE: dict[str, core.Governing] = {}


def live() -> dict[str, core.Governing]:
    return dict(LIVE)


def serve(item: str, generation: str = "run-1", lane: str = "needs_you", kind: str = "retry_limit_decision") -> None:
    LIVE[item] = core.Governing(generation, lane, kind)


def slot(unit: str = "u1", *, kind: str = "retry_limit", repo: str = "acme/app", **subject: str) -> dict[str, Any]:
    levels = {"retry_limit": {"workstream": "ws1", "unit": unit}, "plan_review": {"workstream": "ws1", "stage": "plan"},
              "countersign": {"workstream": "ws1", "unit": unit},
              "blocker_answer": {"workstream": "ws1", "unit": unit, "card": "t_1"}}[kind]
    return {"board": "default", "profile": "factonio", "repo": repo, "kind": kind, "subject": {**levels, **subject}}


def facts(generation: str = "run-1", *, item: str = "item-retry_limit-u1",
          evidence: Optional[list[dict[str, str]]] = None, **extra: Any) -> dict[str, Any]:
    return {"item_id": item, "generation": generation, "why": "The Unit used its last attempt.",
            "evidence": [{"label": "assessment", "text": "Two findings remain."}] if evidence is None else evidence,
            **extra}


def proposal(kind: str = "retry_limit", **extra: Any) -> dict[str, Any]:
    options = {"retry_limit": ["complete_fix", "verification_problem"], "plan_review": ["approve"],
               "countersign": ["countersign"], "blocker_answer": ["answer"]}[kind]
    return {"question": "How should this Unit continue?", "options": options, **extra}


def ask(*, kind: str = "retry_limit", unit: str = "u1", generation: str = "run-1", lane: str = "needs_you",
        **kw: Any) -> dict[str, Any]:
    """Propose one question about its own served item (``item-<kind>-<unit>``, at ``generation`` in ``lane``)."""
    item = kw.pop("item", f"item-{kind}-{unit}")
    serve(item, generation, lane, ITEM_KINDS[kind])
    summary, _ = dr.propose(slot(unit, kind=kind, repo=kw.pop("repo", "acme/app")),
                            facts(generation, item=item, **kw.pop("facts", {})), proposal(kind, **kw))
    return summary


def detail(rid: str) -> dict[str, Any]:
    return dr.read_request(rid, live, "dashboard")["request"]


def body(request: dict[str, Any], choice: str, key: str, **inputs: Any) -> dict[str, Any]:
    return {"version": request["version"], "choice": choice, "inputs": inputs, "idempotency_key": key}


def intent_for(rid: str, choice: str, inputs: Optional[dict[str, Any]] = None, audience: str = "dashboard") -> str:
    """The binding intent of a choice on the current terms with exactly ``inputs`` (what a served or prepared
    intent is; computed here so a test can also bind other terms)."""
    state = core.fold(dr.store.read_rows(), rid)
    assert state is not None
    return host.intent_digest(core.intent_terms(state, choice, inputs or {}, audience))


def submit(rid: str, payload: Any, intent: Optional[str], caller: host.Caller = OWNER) -> tuple[dict[str, Any], int]:
    return dr.submit_choice(rid, payload, caller, SUPPORT, intent=intent, governing=live)


def choose(rid: str, choice: str, key: str, *, caller: host.Caller = OWNER, **inputs: Any) -> tuple[dict[str, Any], int]:
    return submit(rid, body(detail(rid), choice, key, **inputs), intent_for(rid, choice, inputs), caller)


def counts() -> dict[str, Any]:
    """The decision counts and attached requests of the served `LIVE` items (`inbox.with_requests`)."""
    items = [{"id": i, "kind": g.kind, "lane": g.lane, "title": i, "intervention": {"request_key": g.generation}}
             for i, g in LIVE.items()]
    served = inbox.with_requests(items, dr.ledger()[1])
    summary = inbox.summarize(served, 0, 0)
    return {"decision_count": summary["decision_count"], "deferred": summary["decision_deferred_count"],
            "requests": [i["request"] for i in served if i["request"] is not None]}


def race(*jobs: Callable[[], Any]) -> list[Any]:
    """Run ``jobs`` together on their own threads and return their results: each one must finish, and an exception in
    any of them is raised here (a bare thread would only print it)."""
    barrier = threading.Barrier(len(jobs), timeout=60)
    results: dict[int, Any] = {}
    errors: list[BaseException] = []

    def run(n: int, job: Callable[[], Any]) -> None:
        try:
            barrier.wait()
            results[n] = job()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(n, job), daemon=True) for n, job in enumerate(jobs)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    if errors:
        raise errors[0]
    if len(results) != len(jobs):
        raise AssertionError(f"only {len(results)} of {len(jobs)} concurrent workers finished")
    return [results[n] for n in range(len(jobs))]


def outcome(call: Callable[[], Any]) -> str:
    """``ok``, or the code of the refusal ``call`` met."""
    try:
        call()
    except dr.RequestRefused as exc:
        return exc.code
    return "ok"


def second(**extra: Any) -> dict[str, Any]:
    """Propose another question about the same served item and generation as ``ask()``."""
    return dr.propose(slot(question="second"), facts(), proposal(**extra))[0]


def offered(rid: str) -> list[str]:
    return [a["choice"] for a in detail(rid)["actions"]]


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
        LIVE.clear()
        self.addCleanup(LIVE.clear)

    def assertRefused(self, code: str, fn: Any, *args: Any, **kwargs: Any) -> dr.RequestRefused:
        with self.assertRaises(dr.RequestRefused) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, caught.exception.message)
        self.assertEqual(caught.exception.status, {"forbidden": 403, "invalid_request": 422, "not_found": 404,
                                                   "stale_snapshot": 409, "conflict": 409,
                                                   "store_unavailable": 503}[code])
        return caught.exception

    def uncalled(self, why: str) -> mock.Mock:
        """A callback that must never run; checked at cleanup too, since an effect's own exception is contained."""
        never = mock.Mock(side_effect=AssertionError(why))
        self.addCleanup(never.assert_not_called)
        return never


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
        snap = counts()
        self.assertEqual((snap["decision_count"], snap["deferred"]), (105, 30))
        self.assertEqual({r["id"] for r in snap["requests"] if r["counted"]}, set(ids[:30]) | set(ids[45:]))
        self.assertEqual(len(snap["requests"]), 120)  # closed ones keep their safe state on their item
        self.assertEqual({r["scope"]["repo"] for r in snap["requests"]}, {"acme/r0", "acme/r1", "acme/r2"})

    def test_snapshot_reads_are_read_only_and_identical_proposals_create_no_new_ask(self) -> None:
        first = ask()
        before = ledger_rows(self.home)
        for _ in range(3):
            counts(), dr.read_request(first["id"], live), detail(first["id"]), dr.ledger()
            again, created = dr.propose(slot(), facts(), proposal())
            self.assertFalse(created)
            self.assertEqual(again["version"], first["version"])
        self.assertEqual(ledger_rows(self.home), before)
        self.assertEqual(counts()["decision_count"], 1)

    def test_snapshot_multiple_questions_on_one_unit_remain_distinct(self) -> None:
        a = ask()
        serve("item-second")
        b, _ = dr.propose(slot(question="second"), facts(item="item-second"), proposal())
        c = ask(kind="countersign", facts={"evidence": [{"label": "findings", "text": "F1; F2"}]})
        self.assertEqual(len({a["id"], b["id"], c["id"]}), 3)
        self.assertEqual(counts()["decision_count"], 3)
        choose(a["id"], "defer", "defer-key-0001")
        self.assertEqual(detail(b["id"])["state"], "pending")
        # One served item asks one question: another slot cannot also ask about it while that one is open.
        self.assertRefused("conflict", dr.propose, slot(question="third"), facts(item="item-second"), proposal())
        serve("item-second", "run-2")  # a new generation of that item: the old question is stale, never in the way
        third, created = dr.propose(slot(question="third"), facts("run-2", item="item-second"), proposal())
        self.assertTrue(created)
        self.assertEqual((detail(b["id"])["state"], detail(third["id"])["state"]), ("stale", "pending"))

    def test_snapshot_detail_shows_scope_why_answerer_and_separates_recommendation_from_facts(self) -> None:
        plain = detail(ask(facts={"scope_labels": {"unit": "Checkout flow"}})["id"])
        self.assertEqual(plain["scope"]["unit"], {"id": "u1", "label": "Checkout flow"})
        self.assertEqual((plain["scope"]["repo"], plain["scope"]["stage"]), ("acme/app", None))
        self.assertEqual((plain["why"], plain["answerer"]), ("The Unit used its last attempt.", "owner"))
        self.assertIsNone(plain["recommendation"])  # never invented
        self.assertEqual(plain["alternatives"], ["complete_fix", "verification_problem"])
        self.assertEqual(plain["evidence"], [{"label": "assessment", "text": "Two findings remain.", "source": "fact"}])
        self.assertEqual((plain["execution"], plain["continuation"]), ({"state": "not_started"},
                                                                      {"state": "not_requested"}))
        rec = detail(ask(unit="u2", recommendation="complete_fix", rationale="One fix covers both.")["id"])
        self.assertEqual(rec["recommendation"],
                         {"choice": "complete_fix", "rationale": "One fix covers both.", "source": "proposal"})
        self.assertEqual(rec["alternatives"], ["verification_problem"])

    def test_snapshot_detail_redacts_credentials_paths_and_urls(self) -> None:
        secret = "ghp_" + "a" * 36
        rid = ask(facts={"evidence": [{"label": "assessment", "text": f"token={secret} at /home/owner/.hermes/x "
                                       "see https://internal.example/run"}]})["id"]
        served = json.dumps(detail(rid)) + json.dumps(counts())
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
            for call in (dr.ledger, lambda: dr.read_request(rid, live)):
                refused = self.assertRefused("store_unavailable", call)
                self.assertNotIn("malformed", refused.message)

        def unreadable() -> dict[str, core.Governing]:
            raise sqlite3.OperationalError("unable to open database file")

        self.assertRefused("store_unavailable", dr.read_request, rid, unreadable)  # no inbox is not an empty one
        before = ledger_rows(self.home)
        self.assertRefused("store_unavailable", dr.submit_choice, rid, body(detail(rid), "defer", "defer-key-01"), OWNER,
                           SUPPORT, intent=intent_for(rid, "defer"), governing=unreadable)
        self.assertEqual(ledger_rows(self.home), before)

    def test_snapshot_a_read_the_store_changed_under_is_redone_then_refused(self) -> None:
        ask()
        changed = dr.store.StoreChangedError("trail.db changed during an immutable read")
        with mock.patch.object(dr.store, "_read_once", side_effect=[changed, changed, [{"id": "x"}]]) as read:
            self.assertEqual(dr.store.read_rows(), [{"id": "x"}])
        self.assertEqual(read.call_count, dr.store.READ_ATTEMPTS)
        with mock.patch.object(dr.store, "_read_once", side_effect=changed):
            self.assertRefused("store_unavailable", dr.ledger)

    def test_snapshot_unknown_request_is_not_found(self) -> None:
        self.assertRefused("not_found", dr.read_request, "dr_unknown", live)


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
        self.assertRefused("stale_snapshot", submit, old["id"], body(deferred, "revisit", "revisit-key-01"),
                           intent_for(old["id"], "revisit"))
        self.assertIn("superseded", [h["kind"] for h in detail(old["id"])["history"]])

    def test_lifecycle_change_and_reversion_never_reuses_authority(self) -> None:
        first = ask()
        first_intent = intent_for(first["id"], "defer")
        dr.propose(slot(), facts(evidence=[{"label": "assessment", "text": "Changed."}]), proposal())
        back, created = dr.propose(slot(), facts(), proposal())
        self.assertTrue(created)
        self.assertNotEqual(back["version"], first["version"])
        self.assertRefused("stale_snapshot", submit, first["id"], body(first, "defer", "defer-key-0001"),
                           first_intent)
        # The old intent never authorizes the current version either.
        self.assertRefused("stale_snapshot", submit, back["id"], body(back, "defer", "defer-key-0002"),
                           first_intent)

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
                "print(json.dumps([(s.id, s.status, s.quiet) for s in dr.ledger()[1]]))")
        env = {**os.environ, "PYTHONPATH": str(PLUGIN_ROOT / "src")}
        out = subprocess.run([sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(out.stdout), [[rid, "deferred", True]])  # a new process reads the same state
        self.assertEqual((counts()["decision_count"], counts()["deferred"]), (1, 1))  # counted once, quiet
        self.assertTrue(counts()["requests"][0]["quiet"])
        self.assertEqual([a["choice"] for a in detail(rid)["actions"] if a["enabled"]],
                         ["revisit", "decline"])
        revisited, _ = choose(rid, "revisit", "revisit-key-01")
        self.assertEqual((revisited["request"]["state"], revisited["request"]["quiet"]), ("pending", False))
        self.assertEqual((counts()["decision_count"], counts()["deferred"]), (1, 0))

    def test_lifecycle_decline_leaves_gate_closed_and_is_not_regenerated(self) -> None:
        rid = ask()["id"]
        result, _ = choose(rid, "decline", "decline-key-01")
        self.assertEqual(result["request"]["state"], "declined")
        self.assertIn("gate stays closed", result["request"]["explanation"])
        self.assertEqual(counts()["decision_count"], 0)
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
        self.assertEqual(counts()["decision_count"], 0)
        retry = detail(ask()["id"])  # a kind without revisions never serves Request changes
        self.assertNotIn("request_changes", [a["choice"] for a in retry["actions"]])

    def test_lifecycle_dismiss_only_an_eligible_notice_never_a_current_rejected_round(self) -> None:
        evidence = [{"label": "findings", "text": "F1"}]
        for lane in ("needs_you", "maintenance"):  # a current rejected round, even once its Change left the forge
            with self.subTest(lane=lane):
                rid = ask(kind="countersign", unit=f"u-{lane}", lane=lane, facts={"evidence": evidence})["id"]
                shown = detail(rid)
                self.assertNotIn("dismiss", [a["choice"] for a in shown["actions"]])
                before = ledger_rows(self.home)
                for choice in ("dismiss", "undo"):  # a direct write is refused too
                    refused = self.assertRefused("invalid_request", submit, rid, body(shown, choice, f"{choice}-key-1"),
                                                 intent_for(rid, choice))
                    self.assertIn("not offered", refused.message)
                self.assertEqual(ledger_rows(self.home), before)
                self.assertEqual(detail(rid)["state"], "pending")
        obligation = detail(ask(unit="u3")["id"])  # a needs-you obligation is never a notice
        self.assertNotIn("dismiss", [a["choice"] for a in obligation["actions"]])
        notice = ask(unit="u4", lane="maintenance")["id"]  # an eligible notice keeps Dismiss
        self.assertIn("dismiss", [a["choice"] for a in detail(notice)["actions"]])
        self.assertEqual(counts()["decision_count"], 2)  # maintenance notices are never owner counts
        result, _ = choose(notice, "dismiss", "dismiss-key-01")
        self.assertEqual(result["request"]["state"], "dismissed")
        self.assertIn("obligation stays open", result["request"]["explanation"])
        self.assertEqual([a["choice"] for a in detail(notice)["actions"]], [])  # no Undo
        self.assertRefused("invalid_request", choose, notice, "undo", "undo-key-0001")

    def test_lifecycle_stale_and_resolved_leave_counts_and_actions_with_safe_explanation(self) -> None:
        a, b = ask()["id"], ask(unit="u2")["id"]
        choose(b, "defer", "defer-key-0001")
        dr.retire(a, "resolved")
        dr.retire(b, "stale")
        self.assertIsNone(dr.retire(a, "resolved"))  # idempotent: nothing open to retire
        self.assertEqual(counts()["decision_count"], 0)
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
        self.assertRefused("invalid_request", submit, rid, body(detail(rid), "complete_fix", "fix-key-001"),
                           intent_for(rid, "complete_fix"))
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

        def answer(n: int) -> str:
            choice = ("defer", "decline")[n % 2]
            return outcome(lambda: submit(rid, body(shown, choice, f"race-key-{n:04d}"), intents[choice]))

        outcomes = race(*(lambda n=n: answer(n) for n in range(8)))
        self.assertEqual(sorted(outcomes), ["conflict"] * 7 + ["ok"])
        self.assertEqual([d for d, _ in ledger_rows(self.home)].count("decision_request_choice"), 1)

    def test_lifecycle_concurrent_processes_have_one_winner(self) -> None:
        rid = ask()["id"]
        shown = detail(rid)
        code = (
            "import json, sys\n"
            "from factonio.runtime import decision_requests as dr\n"
            "from factonio.verification import decision_host as host, decision_requests as core\n"
            "support = host.support_report(host.HostFacts('1.0.6', True, True, True))\n"
            "caller = host.Caller(surface='dashboard', worker=False, automation=(), interactive=True)\n"
            "body, intent = json.loads(sys.argv[1]), sys.argv[2]\n"
            "live = {k: core.Governing(*v) for k, v in json.loads(sys.argv[3]).items()}\n"
            "try:\n"
            "    print(dr.submit_choice(body.pop('rid'), body, caller, support, intent=intent,\n"
            "                           governing=lambda: live)[1])\n"
            "except dr.RequestRefused as exc:\n"
            "    print(exc.code)\n")
        env = {**os.environ, "PYTHONPATH": str(PLUGIN_ROOT / "src")}
        procs = [subprocess.Popen([sys.executable, "-B", "-c", code,
                                   json.dumps({**body(shown, "defer", f"proc-key-{n:04d}"), "rid": rid}),
                                   intent_for(rid, "defer"), json.dumps({k: [v.generation, v.lane, v.kind] for k, v in LIVE.items()})],
                                  env=env, stdout=subprocess.PIPE, text=True)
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
        never = self.uncalled("an interrupted step is never performed again")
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
        done = race(*[lambda: dr.run_effect_once(receipt, "notify", lambda: effects.append(1) or "confirmed",
                                                 lambda: None)] * 6)
        self.assertEqual([d.performed for d in done].count(True), 1)
        self.assertLessEqual({d.outcome for d in done}, {"confirmed", "uncertain"})  # uncertain: not settled yet
        self.assertEqual(effects, [1])
        self.assertRefused("not_found", dr.run_effect_once, "d_000000000000", "notify", lambda: "confirmed",
                           lambda: None)

    def test_lifecycle_the_race_helper_reports_a_failed_worker(self) -> None:
        with self.assertRaisesRegex(ValueError, "one worker failed"):
            race(lambda: None, mock.Mock(side_effect=ValueError("one worker failed")))

    def test_lifecycle_effect_outcomes_settle_once_or_stay_uncertain(self) -> None:
        receipt = choose(ask()["id"], "defer", "defer-key-0001")[0]["receipt"]["id"]
        never = self.uncalled("a begun step is never performed again")
        for settled in ("confirmed", "refused", "failed"):
            with self.subTest(settled):
                self.assertEqual(dr.run_effect_once(receipt, settled, lambda s=settled: s, never),
                                 dr.EffectOutcome(settled, True))
                self.assertEqual(dr.run_effect_once(receipt, settled, never, never), dr.EffectOutcome(settled, False))
        unclear = {"raised": mock.Mock(side_effect=OSError("connection reset")), "unknown": lambda: "probably",
                   "uncertain": lambda: "uncertain"}
        for step, perform in unclear.items():
            with self.subTest(step):
                self.assertEqual(dr.run_effect_once(receipt, step, perform, never), dr.EffectOutcome("uncertain", True))
                self.assertEqual(dr.run_effect_once(receipt, step, never, lambda: "maybe"),
                                 dr.EffectOutcome("uncertain", False))
                self.assertEqual(dr.run_effect_once(receipt, step, never, lambda: "failed"),
                                 dr.EffectOutcome("failed", False))
                self.assertEqual(dr.run_effect_once(receipt, step, never, never), dr.EffectOutcome("failed", False))

    def test_lifecycle_an_effect_never_runs_without_its_durable_claim(self) -> None:
        receipt = choose(ask()["id"], "defer", "defer-key-0001")[0]["receipt"]["id"]
        never = self.uncalled("no claim was recorded")
        with mock.patch.object(dr.store, "append", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertRefused("store_unavailable", dr.run_effect_once, receipt, "notify", never, never)
        self.assertEqual(dr.run_effect_once(receipt, "notify", lambda: "confirmed", never),
                         dr.EffectOutcome("confirmed", True))

    def test_lifecycle_an_effect_interrupted_or_raced_before_its_result_is_only_read_back(self) -> None:
        receipt = choose(ask()["id"], "defer", "defer-key-0001")[0]["receipt"]["id"]
        never = self.uncalled("a begun step is never performed again")
        with mock.patch.object(dr, "_settle", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            dr.run_effect_once(receipt, "publish", lambda: "confirmed", never)  # performed, result never recorded
        self.assertEqual(dr.run_effect_once(receipt, "publish", never, lambda: "confirmed"),
                         dr.EffectOutcome("confirmed", False))
        during: list[Any] = []

        def perform() -> str:  # another caller arrives while the step is still running
            during.append(dr.run_effect_once(receipt, "notify", never, lambda: None))
            return "confirmed"

        self.assertEqual(dr.run_effect_once(receipt, "notify", perform, never), dr.EffectOutcome("confirmed", True))
        self.assertEqual(during, [dr.EffectOutcome("uncertain", False)])
        self.assertEqual(dr.run_effect_once(receipt, "notify", never, never), dr.EffectOutcome("confirmed", False))

    def test_snapshot_the_latest_completed_question_of_an_item_is_shown_unless_one_is_open(self) -> None:
        a = ask()["id"]
        choose(a, "decline", "decline-key-01")
        b = second()["id"]
        self.assertEqual([r["id"] for r in counts()["requests"]], [b])  # the open one governs
        choose(b, "decline", "decline-key-02")
        snap = counts()
        self.assertEqual([(r["id"], r["state"], r["counted"]) for r in snap["requests"]], [(b, "declined", False)])
        self.assertEqual(snap["decision_count"], 0)
        choose(a, "revisit", "revisit-key-01")
        self.assertEqual(([r["id"] for r in counts()["requests"]], counts()["decision_count"]), ([a], 1))
        choose(a, "decline", "decline-key-03")  # completed last, although it was asked first
        self.assertEqual([r["id"] for r in counts()["requests"]], [a])
        receipt = detail(b)["receipts"][0]["id"]
        dr.run_effect_once(receipt, "notify", lambda: "confirmed", lambda: None)  # history, not a completion
        self.assertEqual([r["id"] for r in counts()["requests"]], [a])

    def test_lifecycle_revisit_never_opens_a_second_question_on_one_item_generation(self) -> None:
        a = ask()["id"]
        choose(a, "decline", "decline-key-01")
        before_b, revisit = detail(a), intent_for(a, "revisit")
        b = second()["id"]
        blocked = detail(a)
        self.assertEqual((blocked["state"], blocked["actions"]), ("declined", []))
        self.assertNotIn("Revisit to review", blocked["explanation"])
        self.assertIn("Another open question", blocked["explanation"])
        self.assertEqual([r["choice"] for r in blocked["receipts"]], ["decline"])
        rows = ledger_rows(self.home)
        self.assertRefused("conflict", submit, a, body(before_b, "revisit", "revisit-key-01"), revisit)
        self.assertRefused("conflict", dr.prepare_intent, a, {"version": before_b["version"], "choice": "revisit",
                                                              "inputs": {}}, OWNER, SUPPORT, live)
        self.assertEqual(ledger_rows(self.home), rows)
        self.assertEqual(([r["id"] for r in counts()["requests"]], counts()["decision_count"]), ([b], 1))
        choose(b, "defer", "defer-key-0001")
        self.assertEqual(offered(a), [])  # a deferred question is still open
        self.assertIn("revisit", offered(b))  # and its own Revisit is not blocked by itself
        choose(b, "decline", "decline-key-02")
        self.assertEqual((offered(a), offered(b)), (["revisit"], ["revisit"]))
        payload = body(before_b, "revisit", "revisit-key-01")
        first, status = submit(a, payload, revisit)
        self.assertEqual((status, first["request"]["state"], offered(b)), (201, "pending", []))
        choose(a, "decline", "decline-key-03")
        second(recommendation="complete_fix", rationale="Changed terms.")  # B holds the item again
        again, status = submit(a, payload, revisit)  # a replay returns its receipt and reopens nothing
        self.assertEqual((status, again["receipt"], again["request"]["state"]), (200, first["receipt"], "declined"))
        self.assertEqual(([r["id"] for r in counts()["requests"]], counts()["decision_count"]), ([b], 1))

    def test_lifecycle_concurrent_revisits_and_proposals_leave_one_open_question(self) -> None:
        a = ask()["id"]
        choose(a, "decline", "decline-key-01")
        b = second()["id"]
        choose(b, "decline", "decline-key-02")

        def revisit(rid: str, n: int) -> Callable[[], str]:
            payload, intent = body(detail(rid), "revisit", f"race-key-{n:04d}"), intent_for(rid, "revisit")
            return lambda: outcome(lambda: submit(rid, payload, intent))

        def propose() -> str:  # a new generation of the third question's terms each round
            n = len(ledger_rows(self.home))
            return outcome(lambda: dr.propose(slot(question="third"), facts(evidence=[
                {"label": "assessment", "text": f"Finding {n}."}]), proposal()))

        rounds = ([(a, 1), (b, 2), (a, 3), (b, 4)], [(a, 5), None], [None, (b, 6)])
        for jobs in rounds:
            with self.subTest(jobs=jobs):
                for rid in [s.id for s in dr.ledger()[1] if s.open]:
                    choose(rid, "decline", f"reset-{len(ledger_rows(self.home)):04d}")
                calls = [propose if job is None else revisit(*job) for job in jobs]
                self.assertEqual(sorted(race(*calls)), ["conflict"] * (len(jobs) - 1) + ["ok"])
                self.assertEqual(sum(s.open for s in dr.ledger()[1]), 1)
                self.assertEqual(counts()["decision_count"], 1)

    def test_lifecycle_a_declined_question_offers_no_revisit_once_its_item_moved_on(self) -> None:
        cases = {"gone": lambda item: LIVE.pop(item), "new run": lambda item: serve(item, "run-2"),
                 "no identity": lambda item: LIVE.update({item: core.Governing(None, "needs_you", "x")}),
                 "handled": lambda item: serve(item, lane="handled")}
        for n, (name, change) in enumerate(cases.items()):
            with self.subTest(name):
                item, rid = f"item-retry_limit-d{n}", ask(unit=f"d{n}")["id"]
                choose(rid, "decline", f"decline-key-{n}")
                current, intent = detail(rid), intent_for(rid, "revisit")
                self.assertEqual(offered(rid), ["revisit"])
                change(item)
                moved, rows = detail(rid), ledger_rows(self.home)
                self.assertEqual((moved["state"], moved["actions"]), ("declined", []))  # the recorded no stays
                self.assertEqual(moved["receipts"], current["receipts"])
                self.assertEqual(moved["history"], current["history"])
                self.assertIn(core.RETIREMENTS["stale"], moved["explanation"])
                payload = body(current, "revisit", f"revisit-key-{n}")
                self.assertRefused("stale_snapshot", submit, rid, payload, intent)
                self.assertRefused("stale_snapshot", dr.prepare_intent, rid, {
                    k: payload[k] for k in ("version", "choice", "inputs")}, OWNER, SUPPORT, live)
                self.assertEqual(ledger_rows(self.home), rows)
                self.assertEqual(counts()["decision_count"], 0)
                serve(item)  # the same request is live again: its Revisit is legitimate
                reopened, status = submit(rid, payload, intent)
                self.assertEqual((status, reopened["request"]["state"]), (201, "pending"))
                change(item)
                replay, status = submit(rid, payload, intent)
                self.assertEqual((status, replay["receipt"], replay["request"]["state"]),
                                 (200, reopened["receipt"], "stale"))
                LIVE.pop(item, None)

    def test_lifecycle_a_gone_changed_or_handled_item_retires_the_question_everywhere(self) -> None:
        cases = {"gone": lambda item: LIVE.pop(item), "new run": lambda item: serve(item, "run-2"),
                 "handled": lambda item: serve(item, lane="handled")}
        for n, (name, change) in enumerate(cases.items()):
            with self.subTest(name):
                rid = ask(unit=f"s{n}")["id"]
                shown = detail(rid)
                choose(rid, "defer", f"defer-key-{n:04d}")
                deferred = detail(rid)
                change(f"item-retry_limit-s{n}")
                stale = detail(rid)
                self.assertEqual((stale["state"], stale["quiet"], stale["actions"]), ("stale", False, []))
                self.assertEqual(stale["explanation"], core.RETIREMENTS["stale"])
                self.assertEqual([r["choice"] for r in stale["receipts"]], ["defer"])  # history stays inspectable
                self.assertNotIn(rid, [r["id"] for r in counts()["requests"] if r["counted"]])
                for version in (shown, deferred):
                    self.assertRefused("stale_snapshot", submit, rid, body(version, "revisit", f"late-key-{n:04d}"),
                                       intent_for(rid, "revisit"))
        self.assertEqual(counts()["decision_count"], 0)
        self.assertEqual([d for d, _ in ledger_rows(self.home)].count("decision_request_choice"), 3)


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
                self.assertRefused("forbidden", submit, target, ["not", "even", "parsed"], intent_for(rid, "defer"),
                                   caller)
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
            self.assertRefused("invalid_request", submit, rid, payload,
                               intent_for(rid, "defer"))
        plan = ask(kind="plan_review")["id"]
        for inputs in ({}, {"feedback": 3}, {"feedback": "ok", "x": "y"}, {"feedback": "a\x00b"},
                       {"feedback": "x" * 2001}):
            self.assertRefused("invalid_request", submit, plan, body(detail(plan), "request_changes",
                               "change-key-01", **inputs),
                               intent_for(plan, "request_changes", inputs))
        self.assertEqual(ledger_rows(self.home), before + [("decision_request_proposal", "factonio")])
        self.assertRefused("not_found", submit, "dr_unknown", good, "x")

    def test_boundary_intent_must_bind_the_exact_terms_choice_and_inputs(self) -> None:
        rid, plan = ask()["id"], ask(kind="plan_review")["id"]
        shown = detail(rid)
        self.assertRefused("forbidden", submit, rid, body(shown, "defer", "defer-key-01"),
                           None)
        for wrong in (intent_for(rid, "decline"), intent_for(rid, "defer", audience="cli"),
                      intent_for(rid, "defer")[:8]):
            self.assertRefused("stale_snapshot", submit, rid, body(shown, "defer", "defer-key-02"),
                               wrong)
        typed = intent_for(plan, "request_changes", {"feedback": "Shown text"})
        self.assertRefused("stale_snapshot", submit, plan, body(detail(plan), "request_changes",
                           "change-key-01", feedback="Other text"), typed)
        served = {a["choice"]: a["intent"] for a in shown["actions"]}
        self.assertEqual(served["defer"], intent_for(rid, "defer"))
        self.assertEqual(ledger_rows(self.home), [("decision_request_proposal", "factonio")] * 2)

    def test_boundary_final_inputs_bind_through_a_prepared_intent_that_records_nothing(self) -> None:
        plan = ask(kind="plan_review")["id"]
        shown = detail(plan)
        served = {a["choice"]: a for a in shown["actions"]}
        self.assertIsNone(served["request_changes"]["intent"])  # bound only once the owner typed the feedback
        typed = {"version": shown["version"], "choice": "request_changes", "inputs": {"feedback": "Split it."}}
        before = ledger_rows(self.home)
        prepared = dr.prepare_intent(plan, typed, OWNER, SUPPORT, live)
        self.assertEqual(prepared, {"request_id": plan, "version": shown["version"], "choice": "request_changes",
                                    "intent": intent_for(plan, "request_changes", {"feedback": "Split it."})})
        self.assertEqual(ledger_rows(self.home), before)
        other = body(shown, "request_changes", "change-key-01", feedback="Ship it as is.")
        self.assertRefused("stale_snapshot", submit, plan, other, prepared["intent"])  # other final text
        result, status = submit(plan, body(shown, "request_changes", "change-key-02", feedback="Split it."),
                                prepared["intent"])
        self.assertEqual((status, result["request"]["state"]), (201, "changes_requested"))
        fresh = ask(kind="plan_review", item="item-plan-2", repo="acme/two")["id"]
        good = {"version": detail(fresh)["version"], "choice": "request_changes", "inputs": {"feedback": "Split it."}}
        for bad in ([good], {**good, "idempotency_key": "prepare-key-1"}, {**good, "inputs": {"feedback": " "}},
                    {**good, "inputs": {}}, {**good, "choice": "approve"}, {**good, "intent": "x"}):
            self.assertRefused("invalid_request", dr.prepare_intent, fresh, bad, OWNER, SUPPORT, live)
        self.assertRefused("conflict", dr.prepare_intent, plan, typed, OWNER, SUPPORT, live)  # answered first
        for caller in (host.Caller("dashboard", worker=True, automation=(), interactive=True),
                       host.Caller("dashboard", worker=False, automation=("user-agent:curl/8",), interactive=True)):
            for target in (fresh, "dr_unknown"):
                self.assertRefused("forbidden", dr.prepare_intent, target, ["unparsed"], caller, SUPPORT, live)

    def test_boundary_identical_replay_returns_the_same_receipt_and_changed_reuse_conflicts(self) -> None:
        rid = ask()["id"]
        shown, intent = detail(rid), intent_for(rid, "defer")
        first, status = submit(rid, body(shown, "defer", "defer-key-0001"), intent)
        self.assertEqual((status, first["replayed"]), (201, False))
        again, status = submit(rid, body(shown, "defer", "defer-key-0001"), intent)
        self.assertEqual((status, again["replayed"], again["receipt"]), (200, True, first["receipt"]))
        self.assertRefused("conflict", submit, rid, body(shown, "decline", "defer-key-0001"),
                           intent_for(rid, "decline"))
        self.assertRefused("conflict", submit, rid, body(shown, "defer", "defer-key-0002"),
                           intent)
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
            (slot(), dict(facts(), dismiss_eligible=True), proposal()),  # eligibility is never a proposer's fact
            (slot(), {k: v for k, v in facts().items() if k != "item_id"}, proposal()),
            (slot(), dict(facts(), item_id="  "), proposal()),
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
            replay = submit(rid, original, "unused-on-replay")
        self.assertEqual((replay[1], replay[0]["receipt"], replay[0]["request"]), (200, result["receipt"], None))


def rejected_view(name: str, repo: str, units: Sequence[str], retry: Optional[str] = None,
                  retry_status: str = "running") -> Any:
    """A real `workstreams.project_view` of one Workstream with a rejected, uncountersigned round per Unit (each on its
    own open Change) and, with ``retry``, a newer Build stamped for that Unit (#642 retires the older round)."""
    cards, gates = [], []
    for n, unit in enumerate(units):
        cards += [{**c, "workstream": name} for c in rr._rejected(unit=unit, number=10 + n, prefix=f"t_{name}_{unit}",
                                                                 repo=repo)]
        gates.append(rr._gate(10 + n, repo=repo))
    if retry is not None:
        cards.append({**rr._retry(retry_status, unit=retry, cid=f"t_{name}_retry", repo_stamp=repo), "workstream": name})
    meta = {"merged_prs": [], "change_gates": gates, "governing_trail": [], "max_retries": 3, "repo": repo}
    return ws.project_view(ws.WorkstreamFacts(name, cards, meta, merge_method="squash", registered_repo=repo,
                                              repo_policies=rr.POLICIES,
                                              builds=[c for c in cards if c["phase"] == "build"]))


def global_and_session(views: Sequence[Any], session: Sequence[Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The global and one chat session's `GET /v2/inbox` bodies (the session's views a subset), each validated."""
    states = dr.ledger()[1]
    out = (inbox.build_inbox("global", views, {}, [], 0, requests=states),
           inbox.build_inbox("session", session, {}, [], 0, requests=states, global_need_you=sum(
               v[0]["needs_you_count"] for v in views)))
    for body_ in out:
        schemas.InboxResponse.model_validate(body_)
    return out


def ask_about(item: dict[str, Any], **subject: str) -> str:
    """Propose the countersign question of one served rejection item, as its domain operation would."""
    unit = str(item["unit_key"])
    summary, _ = dr.propose({"board": "default", "profile": "factonio", "repo": str(item["repo"]), "kind": "countersign",
                             "subject": {"workstream": str(item["workstream"]), "unit": unit, **subject}},
                            {"item_id": item["id"], "generation": item["intervention"]["request_key"],
                             "why": "Verification rejected this round.",
                             "evidence": [{"label": "findings", "text": "Two lanes rejected."}]},
                            {"question": "Accept this rejected round?", "options": ["countersign"]})
    return str(summary["id"])


def rejections(body_: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {i["unit_key"]: i for i in body_["items"] if i["kind"] == "review_rejection"}


class RealInboxTests(_Home):
    """Requests about real projected inbox items on this base: #642's rejection retirement, global and session scope."""

    def test_snapshot_global_and_session_counts_agree_beyond_previews_across_repositories(self) -> None:
        a = rejected_view("ws-a", "acme/api", [f"u{i}" for i in range(55)])
        b = rejected_view("ws-b", "acme/other", [f"u{i}" for i in range(56)])
        first, _ = global_and_session([a, b], [a])
        rids = [ask_about(i) for i in first["items"]]
        for n, rid in enumerate(rids[:20]):
            state = core.govern(core.fold(dr.store.read_rows(), rid), inbox.governing(first["items"]))
            dr.submit_choice(rid, {"version": state.version, "choice": "defer", "inputs": {},
                                   "idempotency_key": f"defer-key-{n:04d}"}, OWNER, SUPPORT,
                             intent=host.intent_digest(core.intent_terms(state, "defer", {}, "dashboard")),
                             governing=lambda: inbox.governing(first["items"]))
        glob, sess = global_and_session([a, b], [a])
        self.assertEqual(len(glob["items"]), 111)  # every current question, never a preview
        self.assertEqual((glob["summary"]["decision_count"], glob["summary"]["decision_deferred_count"]), (111, 20))
        self.assertEqual(len(glob["summary"]["preview"]), inbox.PREVIEW_MAX)
        session_items = {i["id"] for i in sess["items"]}
        deferred_here = sum(1 for i in glob["items"] if i["id"] in session_items and i["request"]["state"] == "deferred")
        self.assertEqual((sess["summary"]["decision_count"], sess["summary"]["decision_deferred_count"]),
                         (55, deferred_here))
        for item in sess["items"]:  # one identity and version across views
            self.assertEqual(item["request"], next(g["request"] for g in glob["items"] if g["id"] == item["id"]))
        self.assertEqual({i["request"]["scope"]["repo"] for i in glob["items"]}, {"acme/api", "acme/other"})

    def test_lifecycle_a_newer_round_retires_the_rejected_round_question_under_642(self) -> None:
        old, _ = global_and_session([rejected_view("ws-a", "acme/api", ["u1"])], [])
        [item] = rejections(old).values()
        rid = ask_about(item)
        self.assertEqual((item["lane"], old["summary"]["decision_count"]), ("needs_you", 0))  # proposed after the read
        current, _ = global_and_session([rejected_view("ws-a", "acme/api", ["u1"])], [])
        [served] = rejections(current).values()
        self.assertEqual((served["request"]["state"], served["request"]["counted"]), ("pending", True))
        shown = dr.read_request(rid, lambda: inbox.governing(current["items"]), "dashboard")["request"]
        for status in ("running", "done"):  # queued or running: handled; once its round exists: withdrawn
            with self.subTest(status):
                view = rejected_view("ws-a", "acme/api", ["u1"], retry="u1", retry_status=status)
                retired, session = global_and_session([view], [view])
                for body_ in (retired, session):
                    self.assertEqual(body_["summary"]["decision_count"], 0)
                    self.assertTrue(all(i["request"] is None or not i["request"]["counted"] for i in body_["items"]))
                gov = inbox.governing(retired["items"])
                after = dr.read_request(rid, lambda gov=gov: gov, "dashboard")["request"]
                self.assertEqual((after["state"], after["actions"], after["explanation"]),
                                 ("stale", [], core.RETIREMENTS["stale"]))
                self.assertRefused("stale_snapshot", dr.submit_choice, rid, body(shown, "defer", f"late-{status}-01"),
                                   OWNER, SUPPORT, intent=shown["actions"][-1]["intent"] or "x", governing=lambda gov=gov: gov)
        self.assertEqual([d for d, _ in ledger_rows(self.home)], ["decision_request_proposal"])

    def test_lifecycle_a_current_rejected_round_stays_visible_without_dismiss_or_undo(self) -> None:
        view = rejected_view("ws-a", "acme/api", ["u1"])
        body0, _ = global_and_session([view], [])
        rid = ask_about(next(iter(rejections(body0).values())))
        current, _ = global_and_session([view], [])
        gov = inbox.governing(current["items"])
        shown = dr.read_request(rid, lambda: gov, "dashboard")["request"]
        self.assertEqual([a["choice"] for a in shown["actions"]], ["countersign", "defer", "decline"])
        self.assertFalse(shown["actions"][0]["enabled"])  # consequential choices stay disabled
        state = core.govern(core.fold(dr.store.read_rows(), rid), gov)
        for choice in ("dismiss", "undo"):
            self.assertRefused("invalid_request", dr.submit_choice, rid, body(shown, choice, f"{choice}-key-01"), OWNER,
                               SUPPORT, intent=host.intent_digest(core.intent_terms(state, choice, {}, "dashboard")),
                               governing=lambda: gov)
        self.assertEqual(dr.read_request(rid, lambda: gov)["request"]["state"], "pending")


def scope_read(views: Sequence[Any], session: Optional[Sequence[Any]] = None) -> Any:
    """A `workstreams.ScopeRead` of real projected ``views`` (``session``: the focused chat session's subset), as
    `load_scope` returns it; keyed by the views' content so the global inbox memo never serves another test's body."""
    key = json.dumps([v[0]["units"] for v in views], sort_keys=True, default=str)
    focus = None if session is None else ws.FocusRead(frozenset(v[0]["workstream"] for v in session), list(session), 0,
                                                      [])
    return ws.ScopeRead(list(views), 0, [], [], focus, (("test", key),), None)


class HttpTests(unittest.TestCase):
    """The public `/v2` routes over an isolated owner home whose board is the real projection of ``views``."""

    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(dh_tests.owner_home())
        self.api, self.client = dh_tests._client()
        self.views = [rejected_view("ws-a", "acme/api", ["u1", "u2"]), rejected_view("ws-b", "acme/other", ["u1"])]
        stack.enter_context(mock.patch.object(self.api._projection_workstreams, "load_scope", side_effect=lambda *a, **k:
                                              scope_read(self.views, self.views[:1] if k.get("focus_session") else None)))
        items = self.get("/v2/inbox").json()["items"]
        self.rids = [ask_about(i) for i in items]
        self.by_unit = {(i["workstream"], i["unit_key"]): rid for i, rid in zip(items, self.rids, strict=True)}

    def get(self, path: str, **params: str) -> Any:
        return self.client.get(f"{dh_tests.API}{path}", params=params, headers=dh_tests.headers())

    def post(self, path: str, payload: Any, headers: Optional[dict[str, str]] = None) -> Any:
        return self.client.post(f"{dh_tests.API}{path}", json=payload,
                                headers=dh_tests.headers() if headers is None else headers)

    def choice(self, rid: str, choice: str, key: str) -> dict[str, Any]:
        shown = self.get(f"/v2/decision-requests/{rid}").json()["request"]
        intent = next(a["intent"] for a in shown["actions"] if a["choice"] == choice)
        return {"version": shown["version"], "choice": choice, "inputs": {}, "idempotency_key": key, "intent": intent}

    def test_snapshot_http_inbox_status_and_detail_serve_one_request_per_item_with_server_counts(self) -> None:
        glob = self.get("/v2/inbox").json()
        sess = self.get("/v2/inbox", scope="session", session_id="sess-a").json()
        self.assertEqual((glob["summary"]["decision_count"], sess["summary"]["decision_count"]), (3, 2))
        self.assertEqual(self.get("/status").json()["attention"], glob["summary"])
        self.assertIn("decision_requests_v1", self.get("/status").json()["capabilities"])
        item = glob["items"][0]
        request = item["request"]
        self.assertEqual(set(request), {"id", "version", "kind", "state", "question", "scope", "quiet", "detail_url",
                                        "counted"})
        self.assertEqual((request["state"], request["detail_url"]), ("pending", f"/v2/decision-requests/{request['id']}"))
        full = self.get(f"/v2/inbox/{item['id']}").json()["request"]
        for key in ("why", "recommendation", "evidence", "actions", "execution", "continuation"):
            self.assertIn(key, full)
        self.assertEqual((full["id"], full["version"]), (request["id"], request["version"]))
        direct = self.get(f"/v2/decision-requests/{request['id']}").json()["request"]
        self.assertEqual({k: direct[k] for k in ("id", "version", "state")}, {k: full[k] for k in ("id", "version", "state")})
        self.assertEqual(self.get("/v2/decision-requests/dr_000000000000000000000000").status_code, 404)
        self.assertEqual(self.get(f"/v2/decision-requests/{request['id']}", surface="mobile").status_code, 422)

    def test_snapshot_http_reads_write_nothing(self) -> None:
        before = ledger_rows(self.home)
        files = sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*"))
        for path in ("/v2/inbox", f"/v2/decision-requests/{self.rids[0]}", "/v2/inbox"):
            self.assertEqual(self.get(path).status_code, 200)
        self.assertEqual(ledger_rows(self.home), before)
        self.assertEqual(sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*")), files)

    def test_boundary_http_choices_refuse_unproven_callers_before_lookup_and_replay_receipts(self) -> None:
        rid = self.rids[0]
        good = self.choice(rid, "defer", "http-key-0001")
        before = ledger_rows(self.home)
        for headers in ({}, dh_tests.headers(ua="curl/8.5"), dh_tests.headers(site="cross-site")):
            for target in (rid, "dr_unknown"):
                for route in ("choices", "intents"):
                    res = self.post(f"/v2/decision-requests/{target}/{route}", good, headers)
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (403, "forbidden"), res.text)
        self.assertEqual(ledger_rows(self.home), before)
        first = self.post(f"/v2/decision-requests/{rid}/choices", good)
        self.assertEqual((first.status_code, first.json()["replayed"]), (201, False), first.text)
        again = self.post(f"/v2/decision-requests/{rid}/choices", good)
        self.assertEqual((again.status_code, again.json()["replayed"], again.json()["receipt"]),
                         (200, True, first.json()["receipt"]))
        self.assertEqual(self.post(f"/v2/decision-requests/{rid}/choices", {**good, "choice": "decline"}).json()
                         ["detail"]["code"], "conflict")
        for bad in ([good], {k: v for k, v in good.items() if k != "intent"}, {**good, "intent": 7},
                    {**good, "actor": "owner"}):
            self.assertEqual(self.post(f"/v2/decision-requests/{rid}/choices", bad).status_code, 422)
        self.assertEqual(self.get("/v2/inbox").json()["summary"]["decision_deferred_count"], 1)

    def test_boundary_http_dismiss_and_undo_of_a_current_rejected_round_are_refused(self) -> None:
        rid = self.rids[1]
        shown = self.get(f"/v2/decision-requests/{rid}").json()["request"]
        self.assertNotIn("dismiss", [a["choice"] for a in shown["actions"]])
        before = ledger_rows(self.home)
        for choice in ("dismiss", "undo"):
            payload = {"version": shown["version"], "choice": choice, "inputs": {}, "idempotency_key": f"{choice}-k-1",
                       "intent": "0" * 64}
            for route in ("choices", "intents"):
                body_ = payload if route == "choices" else {k: payload[k] for k in ("version", "choice", "inputs")}
                res = self.post(f"/v2/decision-requests/{rid}/{route}", body_)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"), res.text)
        self.assertEqual(ledger_rows(self.home), before)

    def test_lifecycle_http_a_declined_round_is_revisited_only_while_it_is_current_and_unopposed(self) -> None:
        rid = self.by_unit[("ws-a", "pr:acme/api#10")]
        path = f"/v2/decision-requests/{rid}"
        self.assertEqual(self.post(f"{path}/choices", self.choice(rid, "decline", "http-key-0010")).status_code, 201)
        revisit = self.choice(rid, "revisit", "http-key-0011")
        typed = {k: revisit[k] for k in ("version", "choice", "inputs")}
        item = next(i for i in self.get("/v2/inbox").json()["items"] if (i["request"] or {}).get("id") == rid)
        other = ask_about(item, question="second")

        def served() -> tuple[str, str, int]:
            body_ = self.get("/v2/inbox").json()
            listed = next(i["request"]["id"] for i in body_["items"] if i["id"] == item["id"])
            shown = self.get(f"/v2/inbox/{item['id']}").json()["request"]["id"]
            return listed, shown, body_["summary"]["decision_count"]

        def refused(code: str) -> None:
            self.assertEqual(self.get(path).json()["request"]["actions"], [])
            rows = ledger_rows(self.home)
            for route, payload in (("choices", revisit), ("intents", typed)):
                res = self.post(f"{path}/{route}", payload)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, code), res.text)
            self.assertEqual(ledger_rows(self.home), rows)

        self.assertEqual(served(), (other, other, 3))
        refused("conflict")
        self.assertEqual(self.post(f"/v2/decision-requests/{other}/choices",
                                   self.choice(other, "decline", "http-key-0012")).status_code, 201)
        self.assertEqual(served(), (other, other, 2))  # the latest completed one, in the list and the detail
        views = self.views
        self.views = [rejected_view("ws-a", "acme/api", ["u1", "u2"], retry="u1", retry_status="done"), views[1]]
        refused("stale_snapshot")
        self.views = views
        self.assertEqual(self.post(f"{path}/choices", revisit).status_code, 201)
        self.assertEqual(served(), (rid, rid, 3))

    def test_lifecycle_http_a_newer_round_retires_the_question_and_its_controls(self) -> None:
        rid = self.by_unit[("ws-a", "pr:acme/api#10")]  # Unit u1's rejected round
        good = self.choice(rid, "defer", "http-key-0002")
        self.views = [rejected_view("ws-a", "acme/api", ["u1", "u2"], retry="u1", retry_status="done"),
                      self.views[1]]
        retired = self.get(f"/v2/decision-requests/{rid}").json()["request"]
        self.assertEqual((retired["state"], retired["actions"]), ("stale", []))
        res = self.post(f"/v2/decision-requests/{rid}/choices", good)
        self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "stale_snapshot"), res.text)
        self.assertEqual(self.get("/v2/inbox").json()["summary"]["decision_count"], 2)


def detail_before(result: dict[str, Any]) -> dict[str, Any]:
    """The version a submission was made against: the receipt's own (the request has moved on since)."""
    rows = dr.store.read_rows()
    receipt = next(r for r in rows if r["id"] == result["receipt"]["id"])
    return {"version": receipt["evidence"]["version"]}


if __name__ == "__main__":
    unittest.main()
