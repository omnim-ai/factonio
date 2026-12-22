"""Unit 2 request-ledger: one durable chain from a proven obligation to a settled receipt (``-k snapshot`` scope, scale,
detail, redaction, coherence and store faults; ``-k lifecycle`` obligations, generations, dispositions, claims, races and
settlement; ``-k boundary`` the public contract, the registry, validation, refusal, proof and replay) over the pure core,
the production reconciler on real stores, the domain operations and the public `/v2` routes, all against throwaway homes
(never a live profile). No owner effect is reachable: every registered effect choice is disabled, and the effect-step
protocol runs a harmless kind that exists only here."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from collections.abc import Iterator
from typing import Any, Callable, Optional, Sequence
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from dashboard.bootstrap import schemas  # noqa: E402
from tests import test_decision_host as dh_tests  # noqa: E402
from tests import test_v2_rejection_retirement as rr  # noqa: E402
from tests import test_v2_specialists as sp_tests  # noqa: E402
from tests._repo_fixtures import _register  # noqa: E402
from tests import _decision_sources as sources  # noqa: E402
from tests._decision_sources import PRINCIPAL, confirmation  # noqa: E402

from factonio.harness import approval  # noqa: E402
from factonio.projections import decision_records as records  # noqa: E402
from factonio.projections import inbox, memo  # noqa: E402
from factonio.projections.decision_obligations import obligations  # noqa: E402
from factonio.projections import workstreams as ws  # noqa: E402
from factonio.runtime import decision_host as dh  # noqa: E402
from factonio.runtime import decision_requests as dr  # noqa: E402
from factonio.trail import decision_claims as claims  # noqa: E402
from factonio.trail import log_decision  # noqa: E402
from factonio.trail.decisions import RESERVED_SYSTEM_DECISIONS, validate_user_decision  # noqa: E402
from factonio.verification import decision_host as host  # noqa: E402
from factonio.verification import decision_kinds as registry  # noqa: E402
from factonio.verification import decision_requests as core  # noqa: E402
from factonio.verification.decision_proof import NO_HOST, Principal  # noqa: E402

FULL = host.HostFacts(hermes_version="1.0.6", host_admission=True, process_ancestry=True, keyed_injection=True)
SUPPORT = host.support_report(FULL)
OWNER = host.Caller(surface="dashboard", worker=False, automation=(), interactive=True)
dh_owner_interactions = dh.owner_interactions  # the shipped seam, before any test replaces it
LEDGER = ("decision_request_proposal", "decision_request_choice", "decision_request_retired",
          "decision_request_effect")
ITEM_KINDS = {"retry_limit": "retry_limit_decision", "plan_review": "approve_design", "countersign": "review_rejection",
              "blocker_answer": "reply_blocked", "harmless": "retry_limit_decision"}
# What governs each served item of the current test (item id -> its obligation): a disposable stand-in for one
# `decision_records` read; `Obligation*`, `RealInbox*` and `Http*` tests use real projected records instead.
LIVE: dict[str, core.Governing] = {}


def live() -> dict[str, core.Governing]:
    return dict(LIVE)


def snapshot() -> dr.Snapshot:
    return dr.Snapshot(*dr.ledger(), live())


def serve(item: str, generation: str = "run-1", lane: str = "needs_you", kind: str = "retry_limit_decision",
          about: Optional[dict[str, Any]] = None) -> None:
    held = LIVE.get(item)
    LIVE[item] = core.Governing(generation, lane, kind, about or (held.slot if held else None) or slot())


def slot(unit: str = "u1", *, kind: str = "retry_limit", repo: str = "acme/app", **subject: str) -> dict[str, Any]:
    levels = {"retry_limit": {"workstream": "ws1", "unit": unit}, "plan_review": {"workstream": "ws1", "stage": "plan"},
              "countersign": {"workstream": "ws1", "unit": unit}, "harmless": {"workstream": "ws1", "unit": unit},
              "blocker_answer": {"workstream": "ws1", "unit": unit, "card": "t_1"}}[kind]
    return {"board": "default", "profile": "factonio", "repo": repo, "kind": kind, "subject": {**levels, **subject}}


def facts(generation: str = "run-1", *, item: str = "item-retry_limit-u1",
          evidence: Optional[list[dict[str, str]]] = None, **extra: Any) -> dict[str, Any]:
    return {"item_id": item, "generation": generation, "why": "The Unit used its last attempt.",
            "evidence": [{"label": "assessment", "text": "Two findings remain."}] if evidence is None else evidence,
            **extra}


def proposal(kind: str = "retry_limit", **extra: Any) -> dict[str, Any]:
    options = {"retry_limit": ["complete_fix", "verification_problem"], "plan_review": ["approve"],
               "countersign": ["countersign"], "blocker_answer": ["answer"], "harmless": ["run"]}[kind]
    return {"question": "How should this Unit continue?", "options": options, **extra}


def ask(*, kind: str = "retry_limit", unit: str = "u1", generation: str = "run-1", lane: str = "needs_you",
        **kw: Any) -> dict[str, Any]:
    """Propose one question about its own served item (``item-<kind>-<unit>``, at ``generation`` in ``lane``)."""
    item = kw.pop("item", f"item-{kind}-{unit}")
    about = slot(unit, kind=kind, repo=kw.pop("repo", "acme/app"))
    serve(item, generation, lane, ITEM_KINDS[kind], about)
    summary, _ = dr.propose(about,
                            facts(generation, item=item, **kw.pop("facts", {})), proposal(kind, **kw))
    return summary


def detail(rid: str) -> dict[str, Any]:
    return dr.read_request(rid, snapshot(), None)


def body(request: dict[str, Any], choice: str, key: str, **inputs: Any) -> dict[str, Any]:
    return {"version": request["version"], "choice": choice, "inputs": inputs, "idempotency_key": key}


def submit(rid: str, payload: Any, caller: host.Caller = OWNER, *, proof: Any = ..., principal: Any = PRINCIPAL,
           governing: Callable[[], Any] = live) -> tuple[dict[str, Any], int]:
    """Submit ``payload`` with the host's confirmation of exactly it (or the given ``proof``)."""
    return dr.submit_choice(rid, payload, caller, SUPPORT, principal=principal, governing=governing,
                            proof=confirmation(rid, payload) if proof is ... else proof)


def choose(rid: str, choice: str, key: str, *, caller: host.Caller = OWNER, **inputs: Any) -> tuple[dict[str, Any], int]:
    return submit(rid, body(detail(rid), choice, key, **inputs), caller)


HARMLESS = registry.Kind(
    "harmless", ("workstream", "unit"), "a disposable test obligation",
    (registry.Choice("run", "Run", "Does nothing outside this test.", "single", steps=("first", "second", "third")),),
    ("assessment",), "Never enabled outside this test.", "Read the recorded result.")


@contextlib.contextmanager
def permitted() -> Iterator[None]:
    """A harmless enabled effect kind: the only way any test reaches an execution step."""
    with mock.patch.dict(core.KINDS, registry.registered(HARMLESS)), \
            mock.patch.object(core, "ENABLED_EFFECTS", frozenset({("harmless", "run")})):
        yield


def authorized(unit: str = "u1") -> tuple[str, str]:
    """``(request id, receipt id)`` of one owner choice that authorizes the harmless steps."""
    rid = ask(kind="harmless", unit=unit)["id"]
    return rid, choose(rid, "run", f"run-key-{unit}-{len(dr.store.read_rows()):04d}")[0]["receipt"]["id"]


def step(receipt: str, perform: Callable[[], str], readback: Callable[[], Optional[str]], name: str = "first"
         ) -> dr.EffectOutcome:
    return dr.run_effect_once(receipt, name, perform, readback, live)


def counts() -> dict[str, Any]:
    """The decision counts and attached requests of the served `LIVE` items (`inbox.with_requests`)."""
    items = [{"id": i, "kind": g.kind, "lane": g.lane, "title": i, "intervention": {"request_key": g.generation}}
             for i, g in LIVE.items()]
    served = inbox.with_requests(items, dr.ledger()[1], live())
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
            counts(), detail(first["id"]), dr.ledger()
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
            for call in (dr.ledger, lambda: detail(rid)):
                refused = self.assertRefused("store_unavailable", call)
                self.assertNotIn("malformed", refused.message)

        def unreadable() -> dict[str, core.Governing]:
            raise sqlite3.OperationalError("unable to open database file")

        payload, before = body(detail(rid), "defer", "defer-key-01"), ledger_rows(self.home)
        self.assertRefused("store_unavailable", submit, rid, payload, governing=unreadable)  # never an empty inbox
        self.assertEqual(ledger_rows(self.home), before)
        self.assertEqual(submit(rid, payload)[1], 201)  # neither the key nor a confirmation was used up

    def test_snapshot_a_read_the_store_changed_under_is_redone_then_refused(self) -> None:
        ask()
        changed = dr.store.StoreChangedError("trail.db changed during an immutable read")
        with mock.patch.object(dr.store, "_read_once", side_effect=[changed, changed, [{"id": "x"}]]) as read:
            self.assertEqual(dr.store.read_rows(), [{"id": "x"}])
        self.assertEqual(read.call_count, dr.store.READ_ATTEMPTS)
        with mock.patch.object(dr.store, "_read_once", side_effect=changed):
            self.assertRefused("store_unavailable", dr.ledger)

    def test_snapshot_unknown_request_is_not_found(self) -> None:
        self.assertRefused("not_found", detail, "dr_unknown")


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
        self.assertRefused("stale_snapshot", submit, old["id"], body(deferred, "revisit", "revisit-key-01"))
        self.assertIn("superseded", [h["kind"] for h in detail(old["id"])["history"]])

    def test_lifecycle_change_and_reversion_never_reuses_authority(self) -> None:
        first = ask()
        dr.propose(slot(), facts(evidence=[{"label": "assessment", "text": "Changed."}]), proposal())
        back, created = dr.propose(slot(), facts(), proposal())
        self.assertTrue(created)
        self.assertNotEqual(back["version"], first["version"])
        self.assertRefused("stale_snapshot", submit, first["id"], body(first, "defer", "defer-key-0001"))
        # A confirmation of the old terms never authorizes the current version either.
        self.assertRefused("forbidden", submit, back["id"], body(back, "defer", "defer-key-0002"),
                           proof=confirmation(back["id"], body(first, "defer", "defer-key-0002")))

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
                    refused = self.assertRefused("invalid_request", submit, rid, body(shown, choice, f"{choice}-key-1"))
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
        self.assertFalse(dr.retire(a, "resolved"))  # idempotent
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
        self.assertRefused("invalid_request", submit, rid, body(detail(rid), "complete_fix", "fix-key-001"))
        self.assertEqual([d for d, _ in ledger_rows(self.home)], ["decision_request_proposal"])

    def test_lifecycle_missing_required_evidence_disables_the_choice(self) -> None:
        with mock.patch.object(core, "ENABLED_EFFECTS", frozenset({("retry_limit", "complete_fix")})):
            missing = detail(ask(facts={"evidence": []})["id"])
            fix = next(a for a in missing["actions"] if a["choice"] == "complete_fix")
            self.assertEqual((fix["enabled"], fix["disabled_reason"]),
                             (False, "Required evidence is missing: assessment."))

    def test_lifecycle_concurrent_answers_have_one_winner(self) -> None:
        rid = ask()["id"]
        shown = detail(rid)

        def answer(n: int) -> str:
            choice = ("defer", "decline")[n % 2]
            return outcome(lambda: submit(rid, body(shown, choice, f"race-key-{n:04d}")))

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
            "from datetime import datetime, timedelta, timezone\n"
            "from factonio.verification.decision_proof import Interaction, Principal\n"
            "who = Principal('owner-1', 'session-1', 'dashboard')\n"
            "body = json.loads(sys.argv[1])\n"
            "live = {k: core.Governing(*v) for k, v in json.loads(sys.argv[2]).items()}\n"
            "rid = body.pop('rid')\n"
            "try:\n"
            "    print(dr.submit_choice(rid, body, caller, support, principal=who, proof=Interaction(\n"
            "        sys.argv[3], who, rid, body['version'], body['choice'], body['inputs'],\n"
            "        datetime.now(timezone.utc) + timedelta(minutes=1)), governing=lambda: live)[1])\n"
            "except dr.RequestRefused as exc:\n"
            "    print(exc.code)\n")
        env = {**os.environ, "PYTHONPATH": str(PLUGIN_ROOT / "src")}
        procs = [subprocess.Popen([sys.executable, "-B", "-c", code,
                                   json.dumps({**body(shown, "defer", f"proc-key-{n:04d}"), "rid": rid}),
                                   json.dumps({k: [v.generation, v.lane, v.kind, v.slot] for k, v in LIVE.items()}),
                                   f"process-proof-{n}"],
                                  env=env, stdout=subprocess.PIPE, text=True)
                 for n in range(4)]
        results = sorted(p.communicate(timeout=120)[0].strip() for p in procs)
        self.assertEqual(results, ["201", "conflict", "conflict", "conflict"])
        self.assertEqual([d for d, _ in ledger_rows(self.home)].count("decision_request_choice"), 1)

    def test_lifecycle_the_race_helper_reports_a_failed_worker(self) -> None:
        with self.assertRaisesRegex(ValueError, "one worker failed"):
            race(lambda: None, mock.Mock(side_effect=ValueError("one worker failed")))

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

    def test_lifecycle_revisit_never_opens_a_second_question_on_one_item_generation(self) -> None:
        a = ask()["id"]
        choose(a, "decline", "decline-key-01")
        before_b = detail(a)
        b = second()["id"]
        blocked = detail(a)
        self.assertEqual((blocked["state"], blocked["actions"]), ("declined", []))
        self.assertNotIn("Revisit to review", blocked["explanation"])
        self.assertIn("Another open question", blocked["explanation"])
        self.assertEqual([r["choice"] for r in blocked["receipts"]], ["decline"])
        rows = ledger_rows(self.home)
        self.assertRefused("conflict", submit, a, body(before_b, "revisit", "revisit-key-01"))
        self.assertEqual(ledger_rows(self.home), rows)
        self.assertEqual(([r["id"] for r in counts()["requests"]], counts()["decision_count"]), ([b], 1))
        choose(b, "defer", "defer-key-0001")
        self.assertEqual(offered(a), [])  # a deferred question is still open
        self.assertIn("revisit", offered(b))  # and its own Revisit is not blocked by itself
        choose(b, "decline", "decline-key-02")
        self.assertEqual((offered(a), offered(b)), (["revisit"], ["revisit"]))
        payload = body(before_b, "revisit", "revisit-key-01")
        first, status = submit(a, payload)
        self.assertEqual((status, first["request"]["state"], offered(b)), (201, "pending", []))
        choose(a, "decline", "decline-key-03")
        second(recommendation="complete_fix", rationale="Changed terms.")  # B holds the item again
        again, status = submit(a, payload)  # a replay returns its receipt and reopens nothing
        self.assertEqual((status, again["receipt"], again["request"]["state"]), (200, first["receipt"], "declined"))
        self.assertEqual(([r["id"] for r in counts()["requests"]], counts()["decision_count"]), ([b], 1))

    def test_lifecycle_concurrent_revisits_and_proposals_leave_one_open_question(self) -> None:
        a = ask()["id"]
        choose(a, "decline", "decline-key-01")
        b = second()["id"]
        choose(b, "decline", "decline-key-02")

        def revisit(rid: str, n: int) -> Callable[[], str]:
            payload = body(detail(rid), "revisit", f"race-key-{n:04d}")
            return lambda: outcome(lambda: submit(rid, payload))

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
                current = detail(rid)
                self.assertEqual(offered(rid), ["revisit"])
                held = LIVE[item]
                change(item)
                moved, rows = detail(rid), ledger_rows(self.home)
                self.assertEqual((moved["state"], moved["actions"]), ("declined", []))  # the recorded no stays
                self.assertEqual(moved["receipts"], current["receipts"])
                self.assertEqual(moved["history"], current["history"])
                self.assertIn(core.RETIREMENTS["stale"], moved["explanation"])
                payload = body(current, "revisit", f"revisit-key-{n}")
                self.assertRefused("stale_snapshot", submit, rid, payload)
                self.assertEqual(ledger_rows(self.home), rows)
                self.assertEqual(counts()["decision_count"], 0)
                LIVE[item] = held  # nothing retired it and its generation still stands: its Revisit is legitimate
                reopened, status = submit(rid, payload)
                self.assertEqual((status, reopened["request"]["state"]), (201, "pending"))
                change(item)
                replay, status = submit(rid, payload)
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
                    self.assertRefused("stale_snapshot", submit, rid, body(version, "revisit", f"late-key-{n:04d}"))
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
                self.assertRefused("forbidden", submit, target, ["not", "even", "parsed"], caller)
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
            self.assertRefused("invalid_request", submit, rid, payload)
        plan = ask(kind="plan_review")["id"]
        for inputs in ({}, {"feedback": 3}, {"feedback": "ok", "x": "y"}, {"feedback": "a\x00b"},
                       {"feedback": "x" * 2001}):
            self.assertRefused("invalid_request", submit, plan, body(detail(plan), "request_changes",
                               "change-key-01", **inputs))
        self.assertEqual(ledger_rows(self.home), before + [("decision_request_proposal", "factonio")])
        self.assertRefused("not_found", submit, "dr_unknown", good)

    def test_boundary_only_the_hosts_own_unused_confirmation_of_these_final_inputs_authorizes(self) -> None:
        plan = ask(kind="plan_review")["id"]
        payload = body(detail(plan), "request_changes", "change-key-01", feedback="Split it.")
        good, before = confirmation(plan, payload), ledger_rows(self.home)
        other = {"session": Principal("owner-1", "session-2", "dashboard"), "owner": Principal("owner-2", "session-1", "dashboard")}
        wrong = {"none": None, "expired": confirmation(plan, payload, ttl=-1), "no id": confirmation(plan, payload, proof_id=""),
                 "input": confirmation(plan, payload, inputs={"feedback": "Ship it as is."}),
                 "choice": confirmation(plan, payload, choice="decline"), "version": confirmation(plan, payload, version="v_x"),
                 "request": confirmation("dr_other", payload), **{k: confirmation(plan, payload, principal=p)
                                                                 for k, p in other.items()}}
        for name, proof in wrong.items():
            with self.subTest(name):
                self.assertRefused("forbidden", submit, plan, payload, proof=proof)
        self.assertRefused("forbidden", submit, plan, payload, proof=good, principal=None)
        self.assertEqual(ledger_rows(self.home), before)
        result, status = submit(plan, payload, proof=good)
        self.assertEqual((status, result["request"]["state"]), (201, "changes_requested"))
        rid = ask()["id"]
        reused = body(detail(rid), "defer", "defer-key-0001")
        self.assertRefused("forbidden", submit, rid, reused, proof=confirmation(rid, reused, proof_id=good.proof_id))
        self.assertEqual(submit(rid, reused)[1], 201)  # the key was not used up by the refusal
        stored = json.dumps(dr.store.read_rows())
        for private in (good.proof_id, "owner-1", "session-1"):
            self.assertNotIn(private, stored)

    def test_boundary_identical_replay_returns_the_same_receipt_and_changed_reuse_conflicts(self) -> None:
        rid = ask()["id"]
        shown = detail(rid)
        first, status = submit(rid, body(shown, "defer", "defer-key-0001"))
        self.assertEqual((status, first["replayed"]), (201, False))
        again, status = submit(rid, body(shown, "defer", "defer-key-0001"))
        self.assertEqual((status, again["replayed"], again["receipt"]), (200, True, first["receipt"]))
        self.assertRefused("conflict", submit, rid, body(shown, "decline", "defer-key-0001"))
        self.assertRefused("conflict", submit, rid, body(shown, "defer", "defer-key-0002"))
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
            replay = submit(rid, original)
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


REPOS = {"repos": [{"slug": slug_, "repo": repo, "harness": {"actions": [], "live_digest": "f" * 64, "reason": None}}
                   for slug_, repo in (("acme-api", "acme/api"), ("acme-other", "acme/other"))]}


def proven(views: Sequence[Any]) -> dict[str, core.Governing]:
    return obligations(views, REPOS)


def open_all(views: Sequence[Any]) -> None:
    """One reconciliation of the real projected ``views``."""
    dr.reconcile(proven(views), board="default", current=lambda: None)


def global_and_session(views: Sequence[Any], session: Sequence[Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The global and one chat session's `GET /v2/inbox` bodies (the session's views a subset), each validated."""
    states, now = dr.ledger()[1], proven(views)
    out = (inbox.build_inbox("global", views, {}, [], 0, requests=states, live=now),
           inbox.build_inbox("session", session, {}, [], 0, requests=states, live=now, global_need_you=sum(
               v[0]["needs_you_count"] for v in views)))
    for body_ in out:
        schemas.InboxResponse.model_validate(body_)
    return out


def rejections(body_: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {i["unit_key"]: i for i in body_["items"] if i["kind"] == "review_rejection"}


class RealInboxTests(_Home):
    """Requests about real projected inbox items on this base: #642's rejection retirement, global and session scope."""

    def test_snapshot_global_and_session_counts_agree_beyond_previews_across_repositories(self) -> None:
        a = rejected_view("ws-a", "acme/api", [f"u{i}" for i in range(55)])
        b = rejected_view("ws-b", "acme/other", [f"u{i}" for i in range(56)])
        open_all([a, b])
        first, _ = global_and_session([a, b], [a])
        for n, item in enumerate(first["items"][:20]):
            submit(item["request"]["id"], body(item["request"], "defer", f"defer-key-{n:04d}"),
                   governing=lambda: proven([a, b]))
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
        view = rejected_view("ws-a", "acme/api", ["u1"])
        old, _ = global_and_session([view], [])
        [item] = rejections(old).values()
        self.assertEqual((item["lane"], item["request"], old["summary"]["decision_count"]), ("needs_you", None, 0))
        open_all([view])
        current, _ = global_and_session([view], [])
        [served] = rejections(current).values()
        self.assertEqual((served["request"]["state"], served["request"]["counted"]), ("pending", True))
        rid = served["request"]["id"]
        shown = dr.read_request(rid, dr.Snapshot(*dr.ledger(), proven([view])), None)
        for status in ("running", "done"):  # queued or running: handled; once its round exists: withdrawn
            with self.subTest(status):
                view = rejected_view("ws-a", "acme/api", ["u1"], retry="u1", retry_status=status)
                retired, session = global_and_session([view], [view])
                for body_ in (retired, session):
                    self.assertEqual(body_["summary"]["decision_count"], 0)
                    self.assertTrue(all(i["request"] is None or not i["request"]["counted"] for i in body_["items"]))
                gov = proven([view])
                after = dr.read_request(rid, dr.Snapshot(*dr.ledger(), gov), None)
                self.assertEqual((after["state"], after["actions"], after["explanation"]),
                                 ("stale", [], core.RETIREMENTS["stale"]))
                self.assertRefused("stale_snapshot", submit, rid, body(shown, "defer", f"late-{status}-01"),
                                   governing=lambda gov=gov: gov)
        self.assertEqual([d for d, _ in ledger_rows(self.home)], ["decision_request_proposal"])

    def test_lifecycle_a_current_rejected_round_stays_visible_without_dismiss_or_undo(self) -> None:
        view = rejected_view("ws-a", "acme/api", ["u1"])
        open_all([view])
        current, _ = global_and_session([view], [])
        rid = next(iter(rejections(current).values()))["request"]["id"]
        gov = proven([view])
        shown = dr.read_request(rid, dr.Snapshot(*dr.ledger(), gov), None)
        self.assertEqual([a["choice"] for a in shown["actions"]], ["countersign", "defer", "decline"])
        self.assertFalse(shown["actions"][0]["enabled"])  # consequential choices stay disabled
        for choice in ("dismiss", "undo"):
            self.assertRefused("invalid_request", submit, rid, body(shown, choice, f"{choice}-key-01"),
                               governing=lambda: gov)
        self.assertEqual(dr.read_request(rid, dr.Snapshot(*dr.ledger(), gov), None)["state"], "pending")


def scope_read(views: Sequence[Any], session: Optional[Sequence[Any]] = None) -> Any:
    """A `workstreams.ScopeRead` of real projected ``views`` (``session``: the focused chat session's subset), as
    `load_scope` returns it; keyed by the views' content so the global inbox memo never serves another test's body."""
    key = json.dumps([v[0]["units"] for v in views], sort_keys=True, default=str)
    focus = None if session is None else ws.FocusRead(frozenset(v[0]["workstream"] for v in session), list(session), 0,
                                                      [])
    return ws.ScopeRead(list(views), 0, [], [], focus, (("test", key),), None)


class HttpTests(_Home):
    """The public `/v2` routes over an isolated owner home whose board is the real projection of ``views`` and whose
    host holds the owner's confirmation (`sources.OwnerHost`)."""

    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(dh_tests.owner_home())
        memo.clear()
        self.addCleanup(memo.clear)
        for repo in ("acme/api", "acme/other"):
            _register(self.home, repo)
        self.host = sources.OwnerHost()
        self.offer = stack.enter_context(mock.patch.object(dh, "owner_interactions", return_value=self.host))
        self.api, self.client = dh_tests._client()
        self.views = [rejected_view("ws-a", "acme/api", ["u1", "u2"]), rejected_view("ws-b", "acme/other", ["u1"])]
        self.session: Optional[Sequence[Any]] = None  # the focused chat session's views (default: the first)
        stack.enter_context(mock.patch.object(self.api._projection_workstreams, "load_scope", side_effect=self.scope))
        self.reconcile()
        items = self.get("/v2/inbox").json()["items"]
        self.rids = [i["request"]["id"] for i in items]
        self.by_unit = {(i["workstream"], i["unit_key"]): i["request"]["id"] for i in items}

    def scope(self, *_args: Any, **kw: Any) -> Any:
        focus = (self.views[:1] if self.session is None else self.session) if kw.get("focus_session") else None
        return scope_read(self.views, focus)

    def live(self) -> dict[str, core.Governing]:
        return records.read_live(self.scope).live()

    def reconcile(self) -> None:
        dr.reconcile(self.live(), board="default", current=lambda: None)

    def get(self, path: str, **params: str) -> Any:
        return self.client.get(f"{dh_tests.API}{path}", params=params, headers=dh_tests.headers())

    def post(self, path: str, payload: Any, headers: Optional[dict[str, str]] = None, *, proof: Any = ...) -> Any:
        """POST with the host holding the confirmation of exactly ``payload`` (or ``proof``)."""
        self.host.held = confirmation(path.split("/")[3], payload) if proof is ... else proof
        raw = {"content": payload, "headers": {"content-type": "application/json"}} if isinstance(payload, str) else {
            "json": payload, "headers": {}}
        return self.client.post(f"{dh_tests.API}{path}", **{**raw, "headers": {
            **raw["headers"], **(dh_tests.headers() if headers is None else headers)}})

    def choice(self, rid: str, choice: str, key: str) -> dict[str, Any]:
        return body(self.get(f"/v2/decision-requests/{rid}").json()["request"], choice, key)

    def assertStatus(self, res: Any, status: int, code: Optional[str] = None) -> None:
        self.assertEqual(res.status_code, status, res.text)
        if code is not None:
            self.assertEqual(res.json()["detail"]["code"], code)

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
        self.assertEqual(self.get(f"/v2/decision-requests/{request['id']}", surface="mobile").status_code, 422)  # no selector

    def test_snapshot_http_reads_write_nothing(self) -> None:
        before = ledger_rows(self.home)
        files = sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*"))
        for path in ("/v2/inbox", f"/v2/decision-requests/{self.rids[0]}", "/v2/inbox"):
            self.assertEqual(self.get(path).status_code, 200)
        self.assertEqual(ledger_rows(self.home), before)
        self.assertEqual(sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*")), files)

    def test_boundary_http_choices_refuse_unproven_callers_before_lookup_and_replay_receipts(self) -> None:
        rid = self.rids[0]
        good, before = self.choice(rid, "defer", "http-key-0001"), ledger_rows(self.home)
        for headers in ({}, dh_tests.headers(ua="curl/8.5"), dh_tests.headers(site="cross-site")):
            for target in (rid, "dr_unknown"):
                self.assertStatus(self.post(f"/v2/decision-requests/{target}/choices", good, headers), 403, "forbidden")
        self.assertStatus(self.post(f"/v2/decision-requests/{rid}/choices", "{not json", proof=None), 403, "forbidden")
        self.assertEqual(ledger_rows(self.home), before)
        first = self.post(f"/v2/decision-requests/{rid}/choices", good)
        self.assertEqual((first.status_code, first.json()["replayed"]), (201, False), first.text)
        again = self.post(f"/v2/decision-requests/{rid}/choices", good)
        self.assertEqual((again.status_code, again.json()["replayed"], again.json()["receipt"]),
                         (200, True, first.json()["receipt"]))
        self.assertStatus(self.post(f"/v2/decision-requests/{rid}/choices", good, proof=None), 403)  # a replay too
        self.assertStatus(self.post(f"/v2/decision-requests/{rid}/choices", {**good, "choice": "decline"}), 409, "conflict")
        for bad in ([good], {k: v for k, v in good.items() if k != "inputs"}, {**good, "intent": "x"},
                    {**good, "actor": "owner"}):
            self.assertStatus(self.post(f"/v2/decision-requests/{rid}/choices", bad), 422, "invalid_request")
        self.assertEqual(self.get("/v2/inbox").json()["summary"]["decision_deferred_count"], 1)

    def test_boundary_http_dismiss_and_undo_of_a_current_rejected_round_are_refused(self) -> None:
        rid = self.rids[1]
        shown = self.get(f"/v2/decision-requests/{rid}").json()["request"]
        self.assertNotIn("dismiss", [a["choice"] for a in shown["actions"]])
        before = ledger_rows(self.home)
        for choice in ("dismiss", "undo"):
            self.assertStatus(self.post(f"/v2/decision-requests/{rid}/choices", body(shown, choice, f"{choice}-key-1")),
                              422, "invalid_request")
        self.assertEqual(ledger_rows(self.home), before)

    def test_lifecycle_http_a_declined_round_is_revisited_only_while_it_is_current_and_unopposed(self) -> None:
        rid = self.by_unit[("ws-a", "pr:acme/api#10")]
        path = f"/v2/decision-requests/{rid}"
        self.assertEqual(self.post(f"{path}/choices", self.choice(rid, "decline", "http-key-0010")).status_code, 201)
        revisit = self.choice(rid, "revisit", "http-key-0011")
        item = next(i for i in self.get("/v2/inbox").json()["items"] if (i["request"] or {}).get("id") == rid)
        held = self.live()[item["id"]]
        about = {**held.slot, "subject": {**held.slot["subject"], "question": "second"}}
        other = dr.propose(about, held.facts, held.proposal)[0]["id"]

        def served() -> tuple[str, str, int]:
            body_ = self.get("/v2/inbox").json()
            listed = next(i["request"]["id"] for i in body_["items"] if i["id"] == item["id"])
            shown = self.get(f"/v2/inbox/{item['id']}").json()["request"]["id"]
            return listed, shown, body_["summary"]["decision_count"]

        def refused(code: str) -> None:
            self.assertEqual(self.get(path).json()["request"]["actions"], [])
            rows = ledger_rows(self.home)
            self.assertStatus(self.post(f"{path}/choices", revisit), 409, code)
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

    def test_lifecycle_obligation_http_global_and_session_views_agree_and_unrelated_sessions_exclude_it(self) -> None:
        before = ledger_rows(self.home)
        glob = {i["id"]: i["request"] for i in self.get("/v2/inbox").json()["items"]}
        sess = self.get("/v2/inbox", scope="session", session_id="sess-a").json()
        self.assertEqual({i["id"]: i["request"] for i in sess["items"]},
                         {k: r for k, r in glob.items() if r["scope"]["repo"] == "acme/api"})
        self.session = []
        other = self.get("/v2/inbox", scope="session", session_id="sess-z").json()
        self.assertEqual((other["items"], other["summary"]["decision_count"]), ([], 0))
        self.reconcile()
        self.assertEqual(ledger_rows(self.home), before)

    def test_snapshot_consistency_http_history_that_moves_during_assembly_is_reread_or_unavailable(self) -> None:
        rid, detail_, listed = self.rids[0], records.read_live, self.get("/v2/inbox").json()["items"][0]["id"]
        paths = ("/v2/inbox", f"/v2/inbox/{listed}", f"/v2/decision-requests/{rid}")

        def moving(times: int) -> Any:
            left = [times]

            def read(*args: Any) -> Any:
                reading = detail_(*args)
                if left[0]:  # another process moves this request right after the governing read
                    left[0] -= 1
                    held = reading.live()[listed]
                    dr.propose(held.slot, {**held.facts, "why": f"Changed {len(ledger_rows(self.home))}."}, held.proposal)
                return reading

            return mock.patch.object(records, "read_live", side_effect=read)

        for path in paths:
            with self.subTest(path), moving(1):
                res = self.get(path)
                self.assertStatus(res, 200)
                now = self.get(f"/v2/decision-requests/{rid}").json()["request"]["version"]
                got = res.json()
                for part in ([got["request"]] if "request" in got else []) + [
                        i["request"] for i in got.get("items", [got.get("item", {})]) if i.get("id") == listed]:
                    self.assertEqual((part["id"], part["version"]), (rid, now))
            with self.subTest(path, always=True), moving(99):
                self.assertStatus(self.get(path), 503, "store_unavailable")

    def test_snapshot_consistency_http_item_detail_rechecks_after_its_last_part_is_built(self) -> None:
        item, rid, real = self.get("/v2/inbox").json()["items"][0]["id"], self.rids[0], dr.read_request

        def moving(times: int) -> Any:
            left = [times]

            def read(*args: Any) -> Any:
                out = real(*args)
                if left[0]:  # history moves once both the item and the full request were read
                    left[0] -= 1
                    held = self.live()[item]
                    dr.propose(held.slot, {**held.facts, "why": f"Changed {len(ledger_rows(self.home))}."}, held.proposal)
                return out

            return mock.patch.object(dr, "read_request", side_effect=read)

        with moving(1):
            res = self.get(f"/v2/inbox/{item}")
        self.assertStatus(res, 200)
        now = self.get(f"/v2/decision-requests/{rid}").json()["request"]["version"]
        self.assertEqual((res.json()["item"]["request"]["version"], res.json()["request"]["version"]), (now, now))
        with moving(99):
            self.assertStatus(self.get(f"/v2/inbox/{item}"), 503, "store_unavailable")

    def test_snapshot_consistency_http_a_governing_record_that_moves_is_reread_or_unavailable(self) -> None:
        marks = iter(range(10 ** 6))
        with mock.patch.object(records, "read_mark", side_effect=lambda: records.Mark(("k", next(marks)), 0, (), ())):
            for path in ("/v2/inbox", f"/v2/decision-requests/{self.rids[0]}"):
                self.assertStatus(self.get(path), 503, "store_unavailable")

    def test_snapshot_consistency_http_unreadable_history_is_unavailable_and_notes_are_not(self) -> None:
        rid, item = self.rids[0], self.get("/v2/inbox").json()["items"][0]["id"]
        payload = self.choice(rid, "defer", "http-key-0100")
        log_decision("decision_request_choice", actor="worker", phase="verify", why="an unrelated note", evidence={})
        self.assertStatus(self.get("/v2/inbox"), 200)
        with contextlib.closing(sqlite3.connect(self.home / "plugin-data" / "factonio" / "trail.db")) as conn, conn:
            conn.execute("INSERT INTO decisions (id, ts, actor, phase, decision, evidence_json) SELECT 'd_bad', ts, actor, "
                         "phase, 'decision_request_retired', '{broken' FROM decisions WHERE decision = "
                         "'decision_request_proposal' LIMIT 1")
        rows = ledger_rows(self.home)
        for path in ("/v2/inbox", f"/v2/inbox/{item}", f"/v2/decision-requests/{rid}"):
            self.assertStatus(self.get(path), 503, "store_unavailable")
        self.assertIsNone(self.get("/status").json()["attention"])  # never a false zero
        self.assertStatus(self.post(f"/v2/decision-requests/{rid}/choices", payload), 503, "store_unavailable")
        self.assertEqual(ledger_rows(self.home), rows)

    def test_boundary_contract_http_has_only_the_detail_and_choices_routes_with_four_fields(self) -> None:
        paths = {(p, m) for p, ops in self.client.app.openapi()["paths"].items() if "/decision-requests" in p for m in ops}
        base = f"{dh_tests.API}/v2/decision-requests/{{request_id}}"
        self.assertEqual(paths, {(base, "get"), (f"{base}/choices", "post")})
        rid = self.rids[0]
        good = self.choice(rid, "defer", "http-key-0200")
        self.assertEqual(set(good), set(core.CHOICE_BODY_KEYS))
        self.assertNotIn("intent", json.dumps(self.get(f"/v2/decision-requests/{rid}").json()))
        self.assertStatus(self.post(f"/v2/decision-requests/{rid}/choices?surface=cli", good), 422, "invalid_request")

    def test_boundary_contract_http_a_host_without_protected_input_enables_nothing_and_says_why(self) -> None:
        rid, item = self.rids[0], self.get("/v2/inbox").json()["items"][0]["id"]
        good, rows = self.choice(rid, "defer", "http-key-0300"), ledger_rows(self.home)
        views = (f"/v2/decision-requests/{rid}", f"/v2/inbox/{item}")
        enabled = [[a["choice"] for a in self.get(p).json()["request"]["actions"] if a["enabled"]] for p in views]
        self.assertEqual(enabled, [["defer", "decline"]] * 2)  # supported input: only eligible dispositions
        self.offer.return_value = None  # what this Hermes offers today
        for path in views:
            acts = self.get(path).json()["request"]["actions"]
            self.assertEqual({a["enabled"] for a in acts}, {False})
            self.assertEqual({a["disabled_reason"] for a in acts if a["choice"] in ("defer", "decline")}, {NO_HOST})
        self.assertStatus(self.post(f"/v2/decision-requests/{rid}/choices", good), 403, "forbidden")
        self.offer.return_value = self.host
        for surface in ("desktop", "mobile", "somewhere-new"):  # never a stronger default than the host attests
            self.host.who = Principal("owner-1", "session-1", surface)
            acts = self.get(views[0]).json()["request"]["actions"]
            self.assertEqual({a["enabled"] for a in acts}, {False}, surface)
            self.assertStatus(self.post(f"/v2/decision-requests/{rid}/choices", good), 403, "forbidden")
        self.host.who = None
        self.assertStatus(self.post(f"/v2/decision-requests/{rid}/choices", good), 403, "forbidden")
        self.assertEqual(ledger_rows(self.home), rows)

    def test_boundary_contract_http_the_shipped_host_seam_offers_nothing(self) -> None:
        self.offer.side_effect = dh_owner_interactions
        self.assertIsNone(dh.owner_interactions())

    def test_boundary_contract_http_proof_binds_the_final_inputs_and_session_and_bad_types_keep_the_key(self) -> None:
        rid = self.rids[0]
        path, good = f"/v2/decision-requests/{rid}/choices", self.choice(rid, "defer", "http-key-0400")
        rows = ledger_rows(self.home)
        self.assertStatus(self.post(path, good, proof=confirmation(rid, {**good, "choice": "decline"})), 403, "forbidden")
        self.assertStatus(self.post(path, good, proof=confirmation(rid, good, principal=Principal(
            "owner-1", "session-2", "dashboard"))), 403, "forbidden")
        proof = confirmation(rid, good)
        for wrong in ("7", "1e999", "-1e999", "NaN", "[]", "null", "true", '{"a": 1e999}', '"\\ud800"'):
            raw = json.dumps({**good, "inputs": {"feedback": "@"}}).replace('"@"', wrong)
            res = self.post(path, raw, proof=proof)
            self.assertStatus(res, 422, "invalid_request")
        self.assertEqual(ledger_rows(self.home), rows)
        done = self.post(path, good, proof=proof)  # the corrected body with the unused key and confirmation
        self.assertStatus(done, 201)
        served = done.json()["request"]
        self.assertEqual((served["state"], [a["choice"] for a in served["actions"] if a["enabled"]]),
                         ("deferred", ["revisit", "decline"]))
        self.assertStatus(self.post(path, good), 200)
        self.assertStatus(self.post(path, {**good, "choice": "decline"}), 409, "conflict")


class _RealStores(unittest.TestCase):
    """The production observer over real Kanban, Trail, Repository, Harness and gate stores."""

    def rows(self, home: Any) -> list[tuple[str, str]]:
        return ledger_rows(home) if (home / "plugin-data" / "factonio" / "trail.db").exists() else []

    def states(self) -> list[core.RequestState]:
        return [s for s in dr.ledger()[1] if s.retired is None]

    def one(self, kind: str) -> core.RequestState:
        [state] = [s for s in self.states() if s.kind.name == kind]
        return state

    def live(self) -> dict[str, core.Governing]:
        return records.read_live(ws.load_scope).live()

    def shown(self, rid: str) -> dict[str, Any]:
        return dr.read_request(rid, dr.Snapshot(*dr.ledger(), self.live()), None)

    def choose(self, rid: str, choice: str, key: str) -> dict[str, Any]:
        return submit(rid, body(self.shown(rid), choice, key), governing=self.live)[0]["request"]

    def refused(self, rid: str, request: dict[str, Any], choice: str, key: str) -> str:
        return outcome(lambda: submit(rid, body(request, choice, key), governing=self.live))


class ObligationTests(_RealStores):
    def test_lifecycle_obligation_every_sourced_kind_opens_once_from_waiting_work_without_a_read(self) -> None:
        self.assertEqual(set(core.KINDS) - set(sources.SOURCES), {"plan_review"})  # its registration says why
        self.assertIn("none yet", core.KINDS["plan_review"].source)
        for kind, (home_of, seed) in sources.SOURCES.items():
            with self.subTest(kind), home_of() as home:
                seed(home)
                self.assertEqual([d for d, _ in self.rows(home)], [])
                sources.trigger()  # the first tick after a start
                state, rows = self.one(kind), self.rows(home)
                self.assertEqual((state.status, state.revision), ("pending", 1))
                shown = self.shown(state.id)
                effects = {c.id for c in state.kind.effects}
                self.assertEqual({a["enabled"] for a in shown["actions"] if a["choice"] in effects}, {False})
                for delivery in ({}, {"task_id": "t_x"}, {}):
                    memo.clear()  # a restarted process
                    sources.trigger(**delivery)
                    self.shown(state.id)
                self.assertEqual(self.rows(home), rows)

    def test_lifecycle_obligation_the_registered_plugin_hooks_open_work_that_starts_waiting_later(self) -> None:
        from hermes_cli.plugins import PluginManager

        from tests._env import PLUGIN_CONFIG

        with sources.ti._home() as home:
            (home / "plugins").mkdir(exist_ok=True)
            os.symlink(str(PLUGIN_ROOT), str(home / "plugins" / "factonio"))
            (home / "config.yaml").write_text(PLUGIN_CONFIG, encoding="utf-8")
            manager = PluginManager()
            manager.discover_and_load(force=True)
            hooks = {name: [cb for cb in cbs if "decision_reconcile" in getattr(cb, "__module__", "")]
                     for name, cbs in manager._hooks.items()}
            self.assertEqual({n for n, cbs in hooks.items() if cbs}, {
                "kanban_task_blocked", "kanban_task_completed", "on_kanban_worker_exited", "on_kanban_dispatch_tick"})
            [tick], [on_blocked] = hooks["on_kanban_dispatch_tick"], hooks["kanban_task_blocked"]
            self.enterContext(mock.patch.object(sys.modules[tick.__module__], "in_worker_context", return_value=False))
            tick(board="default")
            self.assertEqual(self.rows(home), [])
            sources.blocked(home)
            on_blocked(task_id="t_ask", board="default")
            self.assertEqual(self.one("blocker_answer").status, "pending")
            tick(board="default")
            self.assertEqual(len(self.rows(home)), 1)

    def test_lifecycle_obligation_concurrent_startup_and_events_converge_and_keep_dispositions(self) -> None:
        from factonio.entrypoints import decision_reconcile as rec

        with sources.ti._home() as home:
            sources.rejection(home)
            race(*[lambda: rec.reconcile(ws.load_scope)] * 4)
            self.assertEqual(self.rows(home), [("decision_request_proposal", "factonio")])
            rid = self.one("countersign").id
            self.choose(rid, "defer", "defer-key-0001")
            rows = self.rows(home)
            race(*[sources.trigger] * 3)
            self.assertEqual((self.rows(home), self.one("countersign").status), (rows, "deferred"))

    def test_lifecycle_obligation_a_failed_partial_or_foreign_scan_never_retires(self) -> None:
        from hermes_cli import kanban_db

        with sources.ti._home() as home:
            sources.rejection(home)
            sources.trigger()
            rows = self.rows(home)
            unavailable = records.StoreUnavailableError("unreadable")
            with mock.patch.object(records, "read_live", side_effect=unavailable), self.assertLogs(level="WARNING"):
                sources.trigger()
            os.rename(home / "kanban.db", home / "kanban.away")
            memo.clear()
            with self.assertLogs("factonio.decision_reconcile", level="WARNING"):
                sources.trigger()
            os.rename(home / "kanban.away", home / "kanban.db")
            memo.clear()
            self.assertEqual(self.rows(home), rows)
            sources.newer_build(home)  # real retirement work: each of these deliveries must leave it alone
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_w"}), \
                    mock.patch("factonio.entrypoints.decision_reconcile.in_worker_context", return_value=True):
                sources.trigger()
            sources.trigger(dry_run=True)
            with mock.patch.object(kanban_db, "current_board", return_value="default", create=True):
                sources.trigger(board="another-board")
            self.assertEqual(self.rows(home), rows)
            sources.trigger()  # the control: a good scan retires it
            self.assertEqual(self.states(), [])

    def test_lifecycle_obligation_a_harness_that_cannot_be_read_keeps_its_question(self) -> None:
        with sources.ti._home() as home:
            repo = sources.harness_idle(home)
            sources.ti._insert(home, "ws-x", [])
            sources.trigger()
            rows, manifest = self.rows(home), repo / ".factonio" / "harness.json"
            unread = mock.patch.object(records.repos, "read_harness_facts", return_value=records.repos.HarnessFacts(
                checkout=True, unreadable=True))
            os.utime(manifest)
            memo.clear()
            with unread:
                sources.trigger()
            self.assertEqual(self.rows(home), rows)

    def test_lifecycle_obligation_a_newer_build_retires_the_rejected_round_for_good(self) -> None:
        with sources.ti._home() as home:
            sources.rejection(home)
            sources.trigger()
            rid = self.one("countersign").id
            shown = self.shown(rid)
            self.assertEqual([a["choice"] for a in shown["actions"]], ["countersign", "defer", "decline"])
            for choice in ("dismiss", "undo"):
                self.assertEqual(self.refused(rid, shown, choice, f"{choice}-key-01"), "invalid_request")
            sources.newer_build(home)
            sources.trigger()
            self.assertEqual(self.rows(home)[-1], ("decision_request_retired", "factonio"))
            after = self.shown(rid)
            self.assertEqual((after["state"], after["actions"]), ("stale", []))
            self.assertEqual(self.refused(rid, shown, "defer", "late-key-0001"), "stale_snapshot")


def _grant(name: str) -> dict[str, Any]:
    """A valid stored approval of one command, as `approve_harness` records it (no approval is ever performed here)."""
    commands = approval.extract_harness_commands({"hooks": [{"name": name, "command": name}]})
    return {"digest": approval.commands_digest(commands), "commands": commands, "approved_at": "2026-12-22T00:00:00Z",
            "actor": "cli", "ref": None, "commit": None}


class GenerationTests(_RealStores):
    def _harness(self, home: Any) -> Any:
        repo = sources.harness_idle(home)
        sources.ti._insert(home, "ws-x", [])  # an empty readable board
        return repo

    def test_lifecycle_generation_a_change_and_its_reversion_never_restore_the_old_controls(self) -> None:
        for scanned in (True, False):  # with and without a reconciliation between the change and its reversion
            with self.subTest(scanned=scanned), sources.ti._home() as home:
                manifest = self._harness(home) / ".factonio" / "harness.json"
                sources.trigger()
                rid = self.one("harness_grant").id
                old, digest = self.shown(rid), self.one("harness_grant").evidence["facts"]["evidence"]
                self.choose(rid, "defer", "defer-key-0001")
                deferred, saved = self.shown(rid), manifest.read_bytes()
                sources.trigger()
                self.assertEqual(self.shown(rid)["version"], deferred["version"])  # unchanged: the deferral stands
                changed = json.loads(saved)
                changed["hooks"][0]["command"] = ["true", "changed"]
                manifest.write_text(json.dumps(changed), encoding="utf-8")
                memo.clear()
                if scanned:
                    sources.trigger()
                manifest.write_bytes(saved)
                memo.clear()  # and a restart
                for stale, choice in ((old, "defer"), (deferred, "revisit")):
                    self.assertEqual(self.refused(rid, stale, choice, "late-key-0001"), "stale_snapshot")
                sources.trigger()
                fresh = self.one("harness_grant")
                self.assertEqual((fresh.id, fresh.status, fresh.quiet), (rid, "pending", False))
                self.assertEqual(fresh.evidence["facts"]["evidence"], digest)  # the very same digest
                for stale, choice in ((old, "defer"), (deferred, "revisit")):
                    self.assertEqual(self.refused(rid, stale, choice, "late-key-0002"), "stale_snapshot")

    def _deferred_grant(self, home: Any) -> tuple[Any, Any, dict[str, Any]]:
        """``(checkout, approvals store, the deferred grant)`` of a waiting Harness beside an empty valid store."""
        repo = self._harness(home)
        store = approval.approvals_store_path()
        self.assertTrue(store.resolve().is_relative_to(home.resolve()))
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(json.dumps({"store_version": 2, "approvals": {}}), encoding="utf-8")
        sources.harness_link(home, "ws-h1")
        sources.trigger()
        rid = self.one("harness_grant").id
        self.choose(rid, "defer", "defer-key-0001")
        sources.trigger()
        shown = self.shown(rid)
        self.assertEqual((shown["state"], shown["quiet"]), ("deferred", True))
        return repo, store, shown

    def test_lifecycle_generation_an_unchanged_approval_keeps_the_deferred_grant(self) -> None:
        def another_repository(_store: Path) -> None:
            approval._store_approval("repo:acme-other", _grant("other"))
            approval._store_approval("repo:acme-other", None)

        def replaced(store: Path) -> None:
            copy = store.with_name("copy")
            copy.write_bytes(store.read_bytes())
            os.replace(copy, store)

        for name, touch in {"touched": os.utime, "mode": lambda s: os.chmod(s, 0o600),
                            "rewritten": lambda s: s.write_bytes(s.read_bytes()), "replaced": replaced,
                            "reformatted": lambda s: s.write_text(json.dumps(json.loads(s.read_text()), indent=4)),
                            "another repository": another_repository,
                            "nothing granted": lambda _s: approval._store_approval("repo:acme-svc", None)}.items():
            with self.subTest(name), sources.ti._home() as home:
                _, store, deferred = self._deferred_grant(home)
                rows = self.rows(home)
                touch(store)
                memo.clear()  # and a restart
                sources.trigger()
                sources.harness_link(home, "ws-h2")  # another Unit waits on the same grant
                sources.trigger()
                self.assertEqual((self.rows(home), self.shown(deferred["id"])), (rows, deferred))
                live = self.live()
                self.assertEqual([core.counts(core.govern(s, live), live) for s in self.states()], [True])
                self.assertEqual(self.choose(deferred["id"], "revisit", "revisit-key-01")["state"], "pending")

    def test_lifecycle_generation_a_changed_or_unproven_approval_retires_the_deferral(self) -> None:
        def granted_and_revoked(repo: Path, _store: Path) -> None:
            digest, commands = approval.compute_harness_command_digest(*approval.read_live_harness(repo))
            approval._store_approval("repo:acme-svc", {**_grant("svc"), "digest": digest, "commands": commands})
            self.assertTrue(approval.get_harness_approval_status("acme/svc")["approved"])
            approval._store_approval("repo:acme-svc", None)

        def another_digest(_repo: Path, _store: Path) -> None:
            approval._store_approval("repo:acme-svc", _grant("older"))

        for name, change in {"granted and revoked": granted_and_revoked, "another digest": another_digest,
                             "corrupt": lambda _r, s: s.write_text("{")}.items():
            with self.subTest(name), sources.ti._home() as home:
                repo, store, deferred = self._deferred_grant(home)
                change(repo, store)
                memo.clear()
                self.assertEqual(self.refused(deferred["id"], deferred, "revisit", "late-key-0001"), "stale_snapshot")
                sources.trigger()
                fresh = self.shown(deferred["id"])
                self.assertEqual((fresh["state"], fresh["quiet"]), ("pending", False))
                self.assertNotEqual(fresh["version"], deferred["version"])
                self.assertEqual(self.refused(deferred["id"], deferred, "revisit", "late-key-0002"), "stale_snapshot")

    def test_lifecycle_generation_unproven_approval_revisions_retire_the_deferral_and_are_never_overwritten(self) -> None:
        def stored(revisions: str, version: int = 2) -> str:
            return f'{{"store_version": {version}, "approvals": {{}}, {revisions}}}'

        good = '"repo:acme-svc": "0123456789abcdef"'
        cases = {name: stored(f'"revisions": {value}') for name, value in {
            "number": '{"repo:acme-svc": 123}', "null": "null", "list": "[]", "null entry": '{"repo:acme-svc": null}',
            "blank": '{"repo:acme-svc": ""}', "not a revision": '{"repo:acme-svc": "0123456789abcdef\\n"}',
            "another repository": '{"repo:acme-other": 123}',
            "repeated key": f'{{{good}, "repo:acme-svc": "fedcba9876543210"}}'}.items()}
        cases["repeated object"] = stored(f'"revisions": {{{good}}}, "revisions": {{}}')
        cases["v1 store"] = stored(f'"revisions": {{{good}}}', version=1)
        for name, text in cases.items():
            with self.subTest(name), sources.ti._home() as home:
                _, store, deferred = self._deferred_grant(home)
                store.write_text(text, encoding="utf-8")
                memo.clear()
                self.assertEqual(self.refused(deferred["id"], deferred, "revisit", "late-key-0001"), "stale_snapshot")
                sources.trigger()
                fresh = self.shown(deferred["id"])
                self.assertEqual((fresh["state"], fresh["quiet"]), ("pending", False))
                self.assertNotEqual(fresh["version"], deferred["version"])
                self.assertEqual(self.refused(deferred["id"], deferred, "revisit", "late-key-0002"), "stale_snapshot")
                for record, dry_run in ((_grant("svc"), False), (_grant("svc"), True), (None, False)):
                    with self.assertRaisesRegex(ValueError, "malformed or contradictory approval revisions"):
                        approval._store_approval("repo:acme-svc", record, dry_run=dry_run)
                self.assertEqual(store.read_text(encoding="utf-8"), text)

    def test_lifecycle_generation_approval_revisions_never_decide_what_is_approved(self) -> None:
        with sources.ti._home() as home:
            repo, store, _ = self._deferred_grant(home)
            digest, commands = approval.compute_harness_command_digest(*approval.read_live_harness(repo))
            grant = {**_grant("svc"), "digest": digest, "commands": commands}
            for revisions in ({}, {"revisions": {"repo:acme-svc": 123}}):  # a store from before revisions, a corrupt one
                store.write_text(json.dumps({"store_version": 2, "approvals": {"repo:acme-svc": {"grants": [grant]}},
                                             **revisions}), encoding="utf-8")
                self.assertTrue(approval.get_harness_approval_status("acme/svc")["approved"])

    def test_lifecycle_generation_a_rewritten_harness_file_asks_for_a_fresh_review(self) -> None:
        # Any program may write these files and leaves no record, so an equal file may have changed and returned.
        for name in ("harness.json", "verify.md"):
            for how, touch in {"touched": os.utime, "rewritten": lambda p: p.write_bytes(p.read_bytes())}.items():
                with self.subTest(name, how=how), sources.ti._home() as home:
                    repo = self._harness(home)
                    path = repo / ".factonio" / name
                    path.touch()
                    sources.trigger()
                    rid = self.one("harness_grant").id
                    self.choose(rid, "defer", "defer-key-0001")
                    deferred = self.shown(rid)
                    touch(path)
                    memo.clear()
                    self.assertEqual(self.refused(rid, deferred, "revisit", "late-key-0001"), "stale_snapshot")
                    sources.trigger()
                    fresh = self.shown(rid)
                    self.assertEqual((fresh["state"], fresh["quiet"]), ("pending", False))
                    self.assertEqual(self.refused(rid, deferred, "revisit", "late-key-0002"), "stale_snapshot")

    def test_lifecycle_generation_a_dismissed_idle_notice_becomes_one_pending_grant_at_the_same_digest(self) -> None:
        with sources.ti._home() as home:
            self._harness(home)
            sources.trigger()
            rid = self.one("harness_grant").id
            self.assertIn("dismiss", [a["choice"] for a in self.shown(rid)["actions"]])
            self.assertEqual(self.choose(rid, "dismiss", "dismiss-key-01")["state"], "dismissed")
            sources.trigger()
            self.assertEqual(self.one("harness_grant").status, "dismissed")  # an unchanged notice stays dismissed
            sources.harness_link(home, "ws-h1")
            sources.trigger()
            grant = self.one("harness_grant")
            self.assertEqual((grant.id, grant.status, core.counts(core.govern(grant, self.live()), self.live())),
                             (rid, "pending", True))
            self.assertNotIn("dismiss", [a["choice"] for a in self.shown(rid)["actions"]])
            self.assertEqual(self.refused(rid, self.shown(rid), "dismiss", "dismiss-key-02"), "invalid_request")
            self.choose(rid, "defer", "defer-key-0001")
            rows = self.rows(home)
            sources.harness_link(home, "ws-h2")  # one more link to a grant that already waits
            sources.trigger()
            self.assertEqual((self.rows(home), self.one("harness_grant").quiet), (rows, True))

    def test_lifecycle_generation_a_retired_round_that_returns_unchanged_needs_a_fresh_review(self) -> None:
        with sources.ti._home() as home:
            sources.rejection(home)
            sources.trigger()
            first = self.one("countersign")
            shown = self.shown(first.id)
            sources.newer_build(home)
            sources.trigger()
            self.assertEqual(self.states(), [])
            with contextlib.closing(sqlite3.connect(home / "kanban.db")) as conn, conn:
                conn.execute("DELETE FROM tasks WHERE id = 't_retry'")  # the Retry never ran: the same round waits again
            memo.clear()
            self.assertEqual(self.refused(first.id, shown, "defer", "late-key-0001"), "stale_snapshot")
            sources.trigger()
            again = self.one("countersign")
            self.assertEqual((again.id, again.revision, again.status), (first.id, 2, "pending"))
            self.assertEqual(again.evidence["generation"], first.evidence["generation"])
            self.assertEqual(self.refused(first.id, shown, "defer", "late-key-0002"), "stale_snapshot")

    def test_lifecycle_generation_a_legacy_message_or_another_repository_proves_no_question(self) -> None:
        with sources.ti._home() as home:
            sources.blocked(home, structured=False)
            sources.trigger()
            [message] = self.live().values()
            self.assertEqual((message.kind, message.slot, self.rows(home)), ("reply_blocked", None, []))
        with sources.ti._home() as home:
            sources.blocked(home)
            sources.trigger()
            state, [[item, held]] = self.one("blocker_answer"), self.live().items()
            assert held.slot is not None
            self.assertTrue(core.governs(held, state))
            for name, other in {"repository": {**held.slot, "repo": "acme/other"}, "board": {**held.slot, "board": "b2"},
                                "profile": {**held.slot, "profile": "p2"}, "kind": {**held.slot, "kind": "land"},
                                "card": {**held.slot, "subject": {**held.slot["subject"], "card": "t_2"}},
                                "message": None}.items():
                with self.subTest(name):
                    moved = core.Governing(held.generation, held.lane, held.kind, other)
                    self.assertFalse(core.governs(moved, state))
                    self.assertEqual(core.govern(state, {item: moved}).retired, "stale")


class SpecialistGenerationTests(sp_tests._Home, _RealStores):
    def test_lifecycle_generation_only_the_replacement_round_of_another_workstream_governs(self) -> None:
        lg = sp_tests.lg
        lg._finish(lg._round(lg.POLICY)["sdk"], "reject", "sdk", findings=["removed Client.close"])
        memo.clear()
        sources.trigger()
        first = self.one("countersign")
        shown = self.shown(first.id)
        self.assertIn("removed Client.close", json.dumps(shown["evidence"]))
        lg._finish(lg._round(lg.POLICY, workstream="t-sp-review")["sdk"], "inconclusive", "sdk",
                   findings=["could not build the SDK"])
        memo.clear()
        self.assertEqual(self.refused(first.id, shown, "defer", "late-key-0001"), "stale_snapshot")
        sources.trigger()
        now = self.one("countersign")
        self.assertEqual((now.id, now.revision, now.status), (first.id, 2, "pending"))
        current = json.dumps(self.shown(now.id)["evidence"])
        self.assertIn("could not build the SDK", current)
        self.assertNotIn("removed Client.close", current)


class ClaimTests(_Home):
    def test_lifecycle_claim_facts_that_move_before_the_commit_leave_no_receipt_and_no_used_key(self) -> None:
        for name, move in {"lost": lambda i: LIVE.pop(i), "replaced": lambda i: serve(i, "run-2"),
                           "handled": lambda i: serve(i, lane="handled")}.items():
            for late in (1, 2, 3):  # before the claim, inside it before admission, and after admission before commit
                with self.subTest(name, read=late):
                    unit = f"{name}-{late}"
                    rid, item, reads = ask(unit=unit)["id"], f"item-retry_limit-{unit}", [0]
                    held, payload, rows = LIVE[item], body(detail(rid), "defer", f"claim-key-{unit}"), ledger_rows(self.home)

                    def governing(item: str = item, reads: list[int] = reads, late: int = late, move: Any = move) -> Any:
                        reads[0] += 1
                        if reads[0] == late:
                            move(item)
                        return live()

                    proof = confirmation(rid, payload)
                    self.assertRefused("stale_snapshot", submit, rid, payload, proof=proof, governing=governing)
                    self.assertEqual((ledger_rows(self.home), reads[0] >= late), (rows, True))
                    LIVE[item] = held
                    self.assertEqual(submit(rid, payload, proof=proof)[1], 201)  # key and confirmation were unused

    def _insert(self, conn: sqlite3.Connection, source: str, new_id: str, **evidence: Any) -> None:
        raw = conn.execute("SELECT evidence_json FROM decisions WHERE id = ?", (source,)).fetchone()[0]
        conn.execute("INSERT INTO decisions (id, ts, actor, phase, decision, evidence_json) SELECT ?, ts, actor, phase, "
                     "decision, ? FROM decisions WHERE id = ?", (new_id, json.dumps({**json.loads(raw), **evidence}), source))

    def _db(self) -> Any:
        return contextlib.closing(sqlite3.connect(self.home / "plugin-data" / "factonio" / "trail.db"))

    def _downgrade(self) -> None:
        with self._db() as conn, conn:
            for name in claims.CLAIM_INDEXES:
                conn.execute(f"DROP INDEX {name}")
            conn.execute("UPDATE schema_meta SET value = '5' WHERE key = 'schema_version'")

    def test_lifecycle_claim_storage_refuses_a_duplicate_winner_on_fresh_and_upgraded_stores(self) -> None:
        rid = ask()["id"]
        receipt = choose(rid, "defer", "defer-key-0001")[0]["receipt"]["id"]
        with permitted():
            _, effect = authorized("u2")
            step(effect, lambda: "confirmed", lambda: None)
        steps = [r for r in dr.store.read_rows() if r["decision"] == "decision_request_effect"]
        for upgraded in (False, True):
            with self.subTest(upgraded=upgraded):
                if upgraded:
                    self._downgrade()
                    log_decision("note", actor="human", phase="verify", why="the first write migrates")
                with self._db() as conn:
                    self.assertEqual(conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()[0], "6")
                    for source, change in ((receipt, {"proof": "another", "choice": "decline"}),
                                           (receipt, {"version": "v_other"}), *((r["id"], {}) for r in steps)):
                        with self.assertRaises(sqlite3.IntegrityError):
                            self._insert(conn, source, "d_duplicate", **change)
                        conn.rollback()
        self.assertEqual(choose(rid, "revisit", "revisit-key-01")[1], 201)  # a later version stays decidable
        self.assertEqual(choose(rid, "defer", "defer-key-0002")[1], 201)

    def test_lifecycle_claim_an_ambiguous_upgrade_refuses_the_ledger_and_keeps_history_and_the_trail(self) -> None:
        rid = ask()["id"]
        receipt = choose(rid, "defer", "defer-key-0001")[0]["receipt"]["id"]
        other = ask(unit="u2")["id"]
        payload = body(detail(other), "defer", "defer-key-0003")
        self._downgrade()
        with self._db() as conn, conn:
            self._insert(conn, receipt, "d_second_winner", choice="decline", proof="other")
        rows = ledger_rows(self.home)
        log_decision("note", actor="human", phase="verify", why="unrelated writes keep working")
        self.assertRefused("store_unavailable", submit, other, payload)
        self.assertRefused("store_unavailable", dr.ledger)  # two winners of one version are never folded into one
        self.assertEqual(ledger_rows(self.home), rows)

    def test_lifecycle_claim_contradictory_or_malformed_history_is_never_folded_away(self) -> None:
        rid = ask()["id"]
        choose(rid, "defer", "defer-key-0001")
        good = dr.store.read_rows()
        first, second_ = good
        cases = {"malformed": [first, {**second_, "evidence": None}], "orphan": [second_], "twice": [*good, {**second_, "id": "d_2"}],
                 "unknown choice": [first, {**second_, "evidence": {**second_["evidence"], "choice": "approve"}}],
                 "bad proposal": [{**first, "evidence": {**first["evidence"], "facts": 7}}],
                 "effect without receipt": [first, {**first, "id": "d_3", "decision": "decision_request_effect", "evidence": {
                     "request_id": rid, "receipt_id": "d_none", "step": "first", "phase": "intent"}}]}
        self.assertEqual(core.states_of(good)[0].status, "deferred")
        for name, rows in cases.items():
            with self.subTest(name), self.assertRaises(core.Corrupt):
                core.states_of(rows)
        newer = {**first, "evidence": {**first["evidence"], "request_id": "dr_new", "slot": {"kind": "from_the_future"}}}
        self.assertEqual([s.id for s in core.states_of([*good, newer])], [rid])  # another version's kind: left out


class RegistryTests(_Home):
    def test_boundary_registry_every_kind_has_the_whole_contract_and_any_omission_fails(self) -> None:
        def without(kind: registry.Kind, **choice: Any) -> registry.Kind:
            return replace(kind, effects=(replace(kind.effects[0], **choice), *kind.effects[1:]))

        self.assertLessEqual({"design_review", "harness_grant"}, set(core.KINDS))
        for kind in (*core.KINDS.values(), HARMLESS):
            broken = {"validation": without(kind, steps=()), "typed inputs": without(kind, inputs=(registry.Input("x", "X", True, 0),)),
                      "confirmation": without(kind, confirmation=""), "unknown confirmation": without(kind, confirmation="wink"),
                      "evidence": replace(kind, evidence=()), "refusal": replace(kind, refusal=""),
                      "recovery": replace(kind, recovery=""), "source": replace(kind, source=""),
                      "levels": replace(kind, levels=()), "effects": replace(kind, effects=())}
            self.assertEqual(registry.registered(kind), {kind.name: kind})
            for name, bad in broken.items():
                with self.subTest(kind.name, missing=name), self.assertRaises(ValueError):
                    registry.registered(bad)
        with self.assertRaises(ValueError):
            registry.registered(HARMLESS, HARMLESS)

    def test_boundary_registry_each_kind_validates_requires_evidence_and_stays_disabled(self) -> None:
        self.assertEqual(core.ENABLED_EFFECTS, frozenset())
        for name, kind in core.KINDS.items():
            about = {"board": "default", "profile": "factonio", "repo": f"acme/{name}", "kind": name,
                     "subject": {level: f"{level}-1" for level in kind.levels}}
            full = [{"label": label, "text": "Shown."} for label in kind.evidence]
            asked = {"question": "Continue?", "options": [c.id for c in kind.effects]}
            serve(f"item-{name}", kind="x", about=about)
            for bad in ({**about, "subject": {}}, {**about, "subject": {**about["subject"], "extra": "x"}}):
                self.assertRefused("invalid_request", dr.propose, bad, facts(item=f"item-{name}"), asked)
            self.assertRefused("invalid_request", dr.propose, about, facts(item=f"item-{name}"), {**asked, "options": ["other"]})
            rid = dr.propose(about, facts(item=f"item-{name}", evidence=full), asked)[0]["id"]
            for choice in kind.effects:
                with self.subTest(name, choice=choice.id):
                    typed = {i.name: "Typed." for i in choice.inputs}
                    act = next(a for a in detail(rid)["actions"] if a["choice"] == choice.id)
                    self.assertEqual((act["enabled"], act["disabled_reason"], act["confirmation"]),
                                     (False, kind.refusal, choice.confirmation))
                    payload = body(detail(rid), choice.id, f"{name}-{choice.id}-key", **typed)
                    self.assertRefused("invalid_request", submit, rid, payload)
                    with mock.patch.object(core, "ENABLED_EFFECTS", frozenset({(name, choice.id)})):
                        state = core.govern(core.states_of(dr.store.read_rows())[-1], live())
                        self.assertEqual(core.admit(state, core.parse_choice(payload)), choice)  # the valid control
                        bad_inputs: list[dict[str, Any]] = [{**typed, "surplus": "x"}]
                        bad_inputs += [{**typed, i.name: v} for i in choice.inputs for v in (" ", "x" * (i.max_chars + 1))]
                        bad_inputs += [{k: v for k, v in typed.items() if k != i.name} for i in choice.inputs if i.required]
                        for inputs in bad_inputs:
                            with self.assertRaises(core.Invalid):
                                core.admit(state, core.parse_choice({**payload, "inputs": inputs}))
            dr.propose(about, facts("run-2", item=f"item-{name}", evidence=[]), asked)
            serve(f"item-{name}", "run-2")
            with mock.patch.object(core, "ENABLED_EFFECTS", frozenset({(name, c.id) for c in kind.effects})):
                blocked_ = [a for a in detail(rid)["actions"] if a["choice"] in {c.id for c in kind.effects}]
                self.assertTrue(blocked_ and all(not a["enabled"] and "missing" in a["disabled_reason"] for a in blocked_))


class SettlementTests(_Home):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(permitted())
        self.never = self.uncalled("this step must not run")

    def results(self) -> list[str]:
        return [r["evidence"]["outcome"] for r in dr.store.read_rows() if r["evidence"].get("phase") == "result"]

    def test_lifecycle_settlement_only_an_applied_current_effect_choice_authorizes_its_own_step(self) -> None:
        rid = ask()["id"]
        rows_of = {c: choose(rid, c, f"{c}-key-0001")[0]["receipt"]["id"] for c in ("defer", "revisit", "decline")}
        plan = ask(kind="plan_review")["id"]
        rows_of["request_changes"] = choose(plan, "request_changes", "change-key-01", feedback="Split it.")[0]["receipt"]["id"]
        _, receipt = authorized("u2")
        rows = ledger_rows(self.home)
        for name, disposition in rows_of.items():
            with self.subTest(name):
                self.assertRefused("forbidden", step, disposition, self.never, self.never)
        self.assertRefused("forbidden", step, receipt, self.never, self.never, "fourth")
        self.assertRefused("not_found", step, "d_000000000000", self.never, self.never)
        with mock.patch.object(core, "ENABLED_EFFECTS", frozenset()):
            self.assertRefused("forbidden", step, receipt, self.never, self.never)
        serve("item-harmless-u2", "run-2")
        self.assertRefused("stale_snapshot", step, receipt, self.never, self.never)
        serve("item-harmless-u2", "run-1")
        self.assertEqual(ledger_rows(self.home), rows)
        self.assertEqual(step(receipt, lambda: "confirmed", self.never), dr.EffectOutcome("confirmed", True))
        ask(kind="harmless", unit="u2", facts={"evidence": [{"label": "assessment", "text": "Changed."}]})
        self.assertRefused("stale_snapshot", step, receipt, self.never, self.never, "second")  # an old revision's receipt

    def test_lifecycle_settlement_competing_claims_run_a_step_once(self) -> None:
        _, receipt = authorized()
        effects: list[int] = []
        done = race(*[lambda: step(receipt, lambda: effects.append(1) or "confirmed", lambda: None)] * 6)
        self.assertEqual(([d.performed for d in done].count(True), effects), (1, [1]))
        self.assertLessEqual({d.outcome for d in done}, {"confirmed", "uncertain"})  # uncertain: before it settled
        self.assertEqual(step(receipt, self.never, self.never), dr.EffectOutcome("confirmed", False))

    def test_lifecycle_settlement_the_first_stored_result_is_everyones_answer_in_both_orders(self) -> None:
        for won, lost in (("failed", "confirmed"), ("confirmed", "failed"), ("refused", "confirmed"), ("confirmed", "refused"),
                          ("confirmed", "confirmed"), ("failed", None), ("confirmed", "maybe")):
            for first in ("readback", "performer"):
                with self.subTest(won=won, lost=lost, first=first):
                    _, receipt = authorized(f"{won}-{lost}-{first}")
                    begun, go, read, settle = (threading.Event() for _ in range(4))

                    def perform(begun: threading.Event = begun, go: threading.Event = go,
                                value: Any = lost if first == "readback" else won) -> str:
                        begun.set()
                        assert go.wait(60)
                        return value

                    def readback(read: threading.Event = read, settle: threading.Event = settle,
                                 value: Any = won if first == "readback" else lost) -> Any:
                        read.set()
                        assert settle.wait(60)
                        return value

                    def performer(receipt: str = receipt, perform: Any = perform, settle: threading.Event = settle,
                                  first: str = first) -> Any:
                        out = step(receipt, perform, self.never)
                        settle.set()  # performer first: only now may the reader record
                        return out

                    def reader(receipt: str = receipt, readback: Any = readback, begun: threading.Event = begun,
                               read: threading.Event = read, go: threading.Event = go, settle: threading.Event = settle,
                               first: str = first) -> Any:
                        assert begun.wait(60)
                        if first == "readback":
                            settle.set()
                            out = step(receipt, self.never, readback)
                            go.set()
                            return out
                        held: list[Any] = []
                        late = threading.Thread(target=lambda: held.append(step(receipt, self.never, readback)))
                        late.start()
                        assert read.wait(60)  # its observation began before the performer settles
                        go.set()
                        late.join(60)
                        return held[0]

                    ran, saw = race(performer, reader)
                    self.assertEqual((ran, saw), (dr.EffectOutcome(won, True), dr.EffectOutcome(won, False)))
                    memo.clear()
                    self.assertEqual(step(receipt, self.never, self.never), dr.EffectOutcome(won, False))
                    self.assertEqual(self.results()[-1], won)
        self.assertEqual(len(self.results()), 14)

    def test_lifecycle_settlement_two_racing_readbacks_agree_with_the_stored_result(self) -> None:
        for n, pair in enumerate((("confirmed", "failed"), ("refused", "confirmed"), ("failed", "failed"), ("confirmed", None))):
            with self.subTest(pair=pair):
                _, receipt = authorized(f"r{n}")
                with self.assertRaises(KeyboardInterrupt):
                    step(receipt, mock.Mock(side_effect=KeyboardInterrupt), self.never)
                both = threading.Barrier(2, timeout=60)

                def read(value: Any, both: threading.Barrier = both) -> Any:
                    both.wait()
                    return value

                seen = race(*[lambda v=v, receipt=receipt, read=read: step(receipt, self.never, lambda: read(v)) for v in pair])
                stored = self.results()[-1]
                self.assertIn(stored, pair)
                expected = {stored} if None not in pair else {stored, "uncertain"}
                self.assertLessEqual({s.outcome for s in seen}, expected)
                self.assertEqual(({s.performed for s in seen}, len(self.results())), ({False}, n + 1))
                self.assertEqual(step(receipt, self.never, self.never), dr.EffectOutcome(stored, False))

    def test_lifecycle_settlement_interrupted_and_unknown_outcomes_stay_uncertain_until_conclusive(self) -> None:
        unclear = {"interrupted": mock.Mock(side_effect=KeyboardInterrupt), "raised": mock.Mock(side_effect=OSError("reset")),
                   "unknown": lambda: "probably"}
        for name, perform in unclear.items():
            with self.subTest(name):
                rid, receipt = authorized(name)
                if name == "interrupted":
                    with self.assertRaises(KeyboardInterrupt):
                        step(receipt, perform, self.never)
                else:
                    self.assertEqual(step(receipt, perform, self.never), dr.EffectOutcome("uncertain", True))
                self.assertEqual(detail(rid)["execution"], {"state": "uncertain"})  # never executing without proof
                for _ in range(2):
                    self.assertEqual(step(receipt, self.never, lambda: None), dr.EffectOutcome("uncertain", False))
                self.assertEqual(detail(rid)["execution"], {"state": "uncertain"})
                self.assertEqual(step(receipt, self.never, lambda: "failed"), dr.EffectOutcome("failed", False))
                self.assertEqual(detail(rid)["execution"], {"state": "failed"})
                self.assertEqual(step(receipt, self.never, self.never), dr.EffectOutcome("failed", False))

    def test_lifecycle_settlement_running_work_reads_executing_only_while_it_runs(self) -> None:
        rid, receipt = authorized()
        during: list[Any] = []

        def perform() -> str:
            during.extend([detail(rid)["execution"], step(receipt, self.never, lambda: None)])
            return "confirmed"

        self.assertEqual(step(receipt, perform, self.never), dr.EffectOutcome("confirmed", True))
        self.assertEqual(during, [{"state": "executing"}, dr.EffectOutcome("uncertain", False)])
        self.assertEqual(detail(rid)["execution"], {"state": "confirmed"})

    def test_lifecycle_settlement_an_unstored_claim_or_result_proves_nothing(self) -> None:
        _, receipt = authorized()
        real, fault = dr.store.append, sqlite3.OperationalError("database is locked")
        with mock.patch.object(dr.store, "append", side_effect=fault):
            self.assertRefused("store_unavailable", step, receipt, self.never, self.never)
        with mock.patch.object(dr.store, "append", side_effect=[mock.DEFAULT, fault], wraps=real):
            self.assertEqual(step(receipt, lambda: "confirmed", self.never), dr.EffectOutcome("uncertain", True))
        self.assertEqual(step(receipt, self.never, lambda: "confirmed"), dr.EffectOutcome("confirmed", False))

    def test_lifecycle_settlement_a_replacement_starts_unchosen_and_late_readback_stays_in_history(self) -> None:
        rid, receipt = authorized()
        step(receipt, lambda: "confirmed", self.never)
        step(receipt, lambda: "probably", self.never, "second")
        ask(kind="harmless", facts={"evidence": [{"label": "assessment", "text": "Changed."}]})
        fresh = detail(rid)
        self.assertEqual((fresh["state"], fresh["revision"], fresh["execution"]), ("pending", 2, {"state": "not_started"}))
        self.assertEqual(step(receipt, self.never, lambda: "failed", "second"), dr.EffectOutcome("failed", False))
        after = detail(rid)
        self.assertEqual((after["state"], after["version"], after["execution"]),
                         ("pending", fresh["version"], {"state": "not_started"}))
        self.assertEqual([(h["step"], h["phase"], h.get("outcome")) for h in after["history"] if h["kind"] == "effect"],
                         [("first", "intent", None), ("first", "result", "confirmed"), ("second", "intent", None),
                          ("second", "uncertain", "uncertain"), ("second", "result", "failed")])


def detail_before(result: dict[str, Any]) -> dict[str, Any]:
    """The version a submission was made against: the receipt's own (the request has moved on since)."""
    rows = dr.store.read_rows()
    receipt = next(r for r in rows if r["id"] == result["receipt"]["id"])
    return {"version": receipt["evidence"]["version"]}


if __name__ == "__main__":
    unittest.main()
