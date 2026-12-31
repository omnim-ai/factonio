"""The owner's direct Desktop decisions: the Plan, Promise and Merge-only actions served by `/v2/inbox` and
`/v2/workstreams/{workstream}` and their three POSTs, through the isolated `/api/plugins/factonio` router over real stores,
with the CLI beside them (never a live profile)."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, WORKER_ORIGINS, isolated_hermes_home, worker_origin

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio import ledger, trail  # noqa: E402
from tests._repair import question as repair_question  # noqa: E402
from factonio.orchestrator.decisions import check_questions  # noqa: E402
from tests._promise_world import _in_terminal  # noqa: E402
from factonio.foundation import run_files  # noqa: E402
from factonio.foundation.shared_reads import StoreChangedError  # noqa: E402
from factonio.orchestrator import current_plan, desktop_gates  # noqa: E402
from factonio.projections import memo, owner_gate_reads  # noqa: E402
from factonio.trail import store  # noqa: E402
from factonio.verification import retry_assessment as ra  # noqa: E402
from factonio.verification.plan_pins import plan_pins  # noqa: E402
from factonio.verification.plan_review import Producer  # noqa: E402
from tests import test_merge_only_build as mo  # noqa: E402
from tests import test_plan_review as pr  # noqa: E402
from tests._plan_confirmations import NOT_REACHED, OBSERVED, ROWS_READ, Confirmations  # noqa: E402
from tests._repo_fixtures import interrupted_listing  # noqa: E402
from tests.test_findings_ledger import REPO, WS, _register, _seed  # noqa: E402
from tests.test_projection_store import _restart  # noqa: E402
from tests.test_rejection_retry_repos import _register as _register_other  # noqa: E402
from tests.test_retry_limit import D1, SPEC, _db, _define_card, amendment_card, at_limit  # noqa: E402
from tests.test_v2_workstreams import API, _client  # noqa: E402

PLAN, PROMISE, LIMIT = "/v2/plan-decision", "/v2/decide", "/v2/merge-only-limit"
KINDS = {PLAN: "plan_decision", PROMISE: "decide", LIMIT: "merge_only_limit"}
QUESTION = "May the greeting change?"
OTHER = "other/project"


class _Api:
    def __init__(self) -> None:
        _, self.client = _client()

    def get(self, path: str, *, warm: bool = False) -> dict[str, Any]:
        if not warm:
            memo.clear()
        res = self.client.get(f"{API}{path}")
        assert res.status_code == 200, res.text
        return dict(res.json())

    def items(self, kind: str, **kw: Any) -> list[dict[str, Any]]:
        return [i for i in self.get("/v2/inbox", **kw)["items"] if i["kind"] == kind]

    def offered(self, path: str, workstream: str, **kw: Any) -> dict[str, dict[str, Any]]:
        """Plan or merge-only choice -> its action, the same in the inbox, its item and the detail."""
        kind = KINDS[path]
        found = [(i, a) for i in self.get("/v2/inbox", **kw)["items"] for a in i["actions"] if a["kind"] == kind]
        detail = self.get(f"/v2/workstreams/{workstream}", **kw)
        served = [a for a in [*detail["actions"], *(a for u in detail["units"] for a in u["actions"])] if a["kind"] == kind]
        assert [a for _, a in found] == served, (found, served)
        for item, _ in found:
            assert self.get(f"/v2/inbox/{item['id']}", **kw)["item"]["actions"] == item["actions"]
        return {str(a["pins"].get("choice", "")): a for _, a in found}

    def post(self, path: str, body: Any) -> Any:
        return self.client.post(f"{API}{path}", json=body)


def body(action: dict[str, Any], why: Optional[str] = None) -> dict[str, Any]:
    return {**action["pins"], **({} if why is None else {"why": why}), "confirmed": True}


def build_of(repo: str, workstream: str) -> None:
    """A Build of ``repo`` added to ``workstream`` with the public tool: the Workstream's newest Card."""
    call = {"repo": repo, "workstream": workstream, "title": "Other side", "body": "Do it.", "unit": "other-side"}
    out = json.loads(pr._tools()["factonio_spawn_build"]["handler"](call))
    assert out["ok"], out


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        memo.clear()
        self.addCleanup(memo.clear)
        self.api = _Api()

    def refused(self, res: Any, status: int, code: str) -> str:
        self.assertEqual(res.status_code, status, res.text)
        self.assertEqual(set(res.json()), {"detail"})
        self.assertEqual(set(res.json()["detail"]), {"code", "message"})
        self.assertEqual(res.json()["detail"]["code"], code)
        self.assertNotRegex(res.text, r"/(home|tmp|dev)/|Traceback|holdout")
        return str(res.json()["detail"]["message"])

    def recorded(self, res: Any, status: int = 201) -> dict[str, Any]:
        self.assertEqual(res.status_code, status, res.text)
        self.assertEqual((res.json()["ok"], res.json()["replayed"]), (True, status == 200))
        return dict(res.json())


class TestWorkerRefusal(_Case):
    def test_a_worker_is_refused_before_a_malformed_body_is_read(self) -> None:
        from dashboard import v2_writes

        with isolated_hermes_home(stores=True):
            before = self.api.get("/v2/trail")
            for origin in WORKER_ORIGINS:
                for path in KINDS:
                    with self.subTest(origin=origin, path=path), worker_origin(origin), \
                            mock.patch.object(v2_writes, "json_body", side_effect=AssertionError("body read")):
                        self.refused(self.api.client.post(f"{API}{path}", content=b"{nope"), 403, "forbidden")
            self.assertEqual(self.api.get("/v2/trail"), before)

    def test_the_recorders_refuse_a_worker_themselves(self) -> None:
        from factonio.orchestrator.merge_only import record_desktop_limit_choice
        from factonio.orchestrator.desktop_gates import record_desktop_choice
        from factonio.orchestrator.plan_revision import deliver_recorded

        with isolated_hermes_home(stores=True), worker_origin("ancestor"):
            for call in (lambda: record_desktop_choice("acme", "w", {"choice": "approve"}, None),
                         lambda: record_desktop_limit_choice({}, "w"),
                         lambda: deliver_recorded(pr.TestPlanCore.TARGET, "0" * 64, "d")):
                self.assertRaises(PermissionError, call)

    def test_status_advertises_the_three_controls(self) -> None:
        with isolated_hermes_home(stores=True):
            capabilities = self.api.get("/status")["capabilities"]
        self.assertLessEqual({*KINDS.values()}, {*capabilities})


class TestPlanGate(_Case):
    @contextlib.contextmanager
    def ready(self, *, design: bool = False) -> Iterator[Any]:
        """A finished plan under ``plan_approval: ask`` with no Unit yet, after a finished ``design`` when asked."""
        with pr._owner() as fx:
            fx.card = fx.defined()
            fx.designed_card = fx.designed() if design else None
            fx.policy("ask")
            yield fx

    @staticmethod
    def stored(fx: Any) -> dict[str, bytes]:
        """Every file of the installed home, SQLite's own sidecars apart."""
        return {name: data for name, (_, data) in pr._files(fx.home).items() if data and not name.endswith(("-shm", "-wal"))}

    def offers(self, **kw: Any) -> dict[str, dict[str, Any]]:
        return self.api.offered(PLAN, pr.WS, **kw)

    def test_a_plan_without_units_is_one_waiting_item_with_its_whole_target(self) -> None:
        with self.ready() as fx:
            version, before = fx.status()["version"], self.stored(fx)
            [item] = self.api.items("plan_decision")
            offers, detail = self.offers(), self.api.get(f"/v2/workstreams/{pr.WS}")
            self.assertEqual(self.stored(fx), before)
            self.assertEqual([*offers], ["approve", "hold", "request-changes"])
            for text in (version, fx.card, "acme/svc", pr.WS, "Rows move to the new ledger."):
                self.assertIn(text, item["context"])
            for choice, action in offers.items():
                self.assertEqual((action["pins"]["version"], action["confirmation"], action["enabled"]), (version, "confirm", True))
                self.assertEqual([i["name"] for i in action["inputs"]], ["why"] if choice == "request-changes" else [])
                self.assertIn(version, action["consequence_label"])
            self.assertEqual((detail["needs_you_count"], detail["units"]), (1, []))
            self.assertEqual(self.api.get("/v2/inbox")["summary"]["need_you_count"], 1)

    def test_hold_keeps_the_gate_and_approve_clears_only_the_plan(self) -> None:
        with self.ready(design=True) as fx:
            first = self.offers()["hold"]
            held = self.recorded(self.api.post(PLAN, body(first)))
            self.assertEqual(self.recorded(self.api.post(PLAN, body(first)), 200)["decision_id"], held["decision_id"])
            self.assertEqual(fx.status()["state"], "held")
            offers = self.offers(warm=True)
            self.assertEqual([offers[c]["enabled"] for c in offers], [True, False, True])
            self.assertFalse(fx.build()["ok"])
            done = self.recorded(self.api.post(PLAN, body(offers["approve"])))
            self.assertEqual((fx.status()["state"], self.offers(warm=True)), ("approved", {}))
            self.assertEqual([i["card_id"] for i in self.api.items("approve_design")], [fx.designed_card])
            self.assertFalse(fx.build()["ok"])  # the Design keeps its own approval
            [_, row] = fx.decisions()
            self.assertEqual((row["id"], row["actor"], row["evidence"]["surface"]), (done["decision_id"], "human", "desktop"))
            self.refused(self.api.post(PLAN, body(first)), 409, "conflict")

    def test_the_cli_and_desktop_see_and_repeat_each_others_choice(self) -> None:
        with self.ready() as fx:
            offer = self.offers()["approve"]
            given = fx.choose("approve")
            self.assertEqual(self.recorded(self.api.post(PLAN, body(offer)), 200)["decision_id"], given["decision_id"])
            self.assertTrue(fx.build()["ok"])
        with self.ready() as fx:
            given = self.recorded(self.api.post(PLAN, body(self.offers()["approve"])))
            self.assertEqual(fx.choose("approve")["decision_id"], given["decision_id"])
            self.assertEqual(len(fx.decisions()), 1)
            self.assertTrue(fx.build()["ok"])

    def test_a_moved_plan_or_period_is_a_conflict_and_records_nothing(self) -> None:
        with self.ready() as fx:
            stale = self.offers()["approve"]
            fx.policy("auto")
            self.assertEqual(self.offers(warm=True), {})
            fx.policy("ask")
            self.refused(self.api.post(PLAN, body(stale)), 409, "conflict")
            fresh = self.offers(warm=True)["approve"]
            self.assertNotEqual(fresh["pins"]["period"], stale["pins"]["period"])
            for name, value in (("version", "0" * 64), ("run_id", 99), ("generation", 5), ("terms_digest", "1" * 64),
                                ("producer_card_id", "t_other")):
                with self.subTest(pin=name):
                    self.refused(self.api.post(PLAN, {**body(fresh), name: value}), 409, "conflict")
            self.assertEqual(fx.decisions(), [])

    def test_an_edited_document_drops_the_served_offer_on_a_warm_cache(self) -> None:
        with self.ready() as fx:
            self.assertTrue(self.offers())
            (fx.dir / "acceptance.md").write_text("changed after the handoff\n", encoding="utf-8")
            self.assertEqual(self.offers(warm=True), {})

    def test_a_warm_cache_agrees_with_the_live_plan_on_the_private_inventory(self) -> None:
        """Each replacement lists the same names as what it replaces, so only the kind of the entry itself differs."""
        def replaced(private: Path, away: Path, make: Any) -> None:
            private.rename(away)
            make(private)

        with self.ready() as fx:
            private, away = fx.dir / "holdout", fx.dir / "away"
            for name in ("s1.md", ""):  # a listed scenario, then an empty inventory, listed like a missing one
                if name:
                    (private / name).write_text("Private steps.\n", encoding="utf-8")
                else:
                    (private / "s1.md").unlink()
                for make in (lambda p: p.symlink_to(away), lambda p: p.write_text("Private steps.\n")):
                    offers, files = self.offers(warm=True), self.stored(fx)
                    self.assertEqual([*offers], ["approve", "hold", "request-changes"])
                    with mock.patch.object(owner_gate_reads, "observe_plan", side_effect=AssertionError("a healthy hit reads again")):
                        self.assertEqual(self.offers(warm=True), offers)
                    replaced(private, away, make)
                    self.assertEqual((fx.status()["state"], self.offers(warm=True), self.offers()), ("not_ready", {}, {}))
                    private.unlink()
                    if not name:
                        self.assertEqual((fx.status()["state"], self.offers(warm=True)), ("awaiting", offers), "absent is healthy")
                        make(private)
                        self.assertEqual(self.offers(warm=True), {})
                        private.unlink()
                    away.rename(private)
                    self.assertEqual((self.offers(warm=True), self.stored(fx)), (offers, files))
            replaced(private, away, lambda p: p.symlink_to(away))
            with mock.patch.object(run_files, "_walk_entries", side_effect=AssertionError("a linked inventory was walked")):
                for _ in range(2):
                    self.assertEqual(self.offers(warm=True), {})
            pr.unstamp_define(fx.card)
            self.assertEqual((fx.status()["state"], [*self.offers(warm=True)]), ("awaiting", [*offers]), "older plans keep their rule")

    def test_a_failed_inventory_read_is_forgotten_by_the_next_healthy_one(self) -> None:
        """Whichever view reads first and whichever listing fails, without a board or document change in between."""
        def plans(path: str) -> list[dict[str, Any]]:
            served = self.api.get(path, warm=True)
            return [a for i in served.get("items", [served]) for a in i["actions"] if a["kind"] == "plan_decision"]

        views = ("/v2/inbox", f"/v2/workstreams/{pr.WS}")
        for older in (False, True):
            with self.ready() as fx:
                if older:
                    pr.unstamp_define(fx.card)
                private = fx.dir / "holdout"
                (private / "s1.md").write_text("Private steps.\n", encoding="utf-8")
                offers, before = [*self.offers().values()], self.stored(fx)
                self.assertEqual(len(offers), 3)
                error = PermissionError(13, "denied", "/secret/s1.md") if older else FileNotFoundError(2, "gone", "/secret/s1.md")
                failed = mock.Mock(side_effect=error)  # an older plan reads a vanished directory as an empty one
                for first, second in (views, views[::-1]):
                    for at in (None, 1, 2):
                        for restarted in (False, True):
                            with self.subTest(older=older, first=first, at=at, restarted=restarted):
                                memo.clear()
                                with interrupted_listing(private, failed, at) as seen:
                                    shown = plans(first)
                                    self.assertGreaterEqual(len(seen), at or 1, "the failure happened in this very read")
                                    if at is None or not older:  # an older plan lists again for itself, as it always did
                                        self.assertEqual(shown, [])
                                    self.assertEqual(plans(second), [] if at is None else offers)
                                if restarted:
                                    _restart()
                                self.assertEqual((plans(first), plans(second)), (offers, offers))
                                with mock.patch.object(owner_gate_reads, "observe_plan", side_effect=AssertionError("read again")):
                                    self.assertEqual((plans(second), plans(first)), (offers, offers))
                                with interrupted_listing(private, failed):
                                    self.assertEqual((plans(first), plans(second)), ([], []), "an older offer came back")
                self.assertEqual(self.stored(fx), before)

    def test_an_older_plan_follows_the_names_of_a_linked_inventory_on_a_warm_cache(self) -> None:
        with pr._owner() as fx:
            card = pr.unstamp_define(fx.start())
            fx.write(pr.SPEC.replace("Copy, then switch.", "Copy, then switch. See late-count.md."))
            fx.complete(card)
            fx.policy("ask")
            private, away = fx.dir / "holdout", fx.dir / "away"
            private.rename(away)
            private.symlink_to(away)
            for _ in range(2):
                self.assertEqual([*self.offers(warm=True)], ["approve", "hold", "request-changes"])
                (away / "late-count.md").write_text("Private steps.\n", encoding="utf-8")
                self.assertEqual((fx.status()["state"], self.offers(warm=True)), ("not_ready", {}))
                (away / "late-count.md").unlink()

    def test_a_build_of_another_repository_keeps_the_plan_waiting(self) -> None:
        def seen(warm: bool = True) -> tuple[list[str], set[str], list[str], int, int]:
            offers, items = self.offers(warm=warm), self.api.items("plan_decision", warm=warm)
            return ([*offers], {a["pins"]["repo"] for a in offers.values()}, [i["repo"] for i in items],
                    self.api.get(f"/v2/workstreams/{pr.WS}", warm=warm)["needs_you_count"],
                    self.api.get("/v2/inbox", warm=warm)["summary"]["need_you_count"])

        waits, none = (["approve", "hold", "request-changes"], {"acme-svc"}, ["acme/svc"], 1, 1), ([], set(), [], 0, 0)
        with self.ready() as fx:
            before = self.offers()
            _register_other(fx.home, OTHER)
            build_of(OTHER, pr.WS)
            self.assertEqual((seen(), seen(warm=False), self.offers()), (waits, waits, before))
            self.assertFalse(fx.build()["ok"])
            fx.policy("auto")
            self.assertEqual(seen(), none)
            fx.owner("policy", OTHER, "--set", "ask")  # the newest Card's Repository asks, the plan's does not
            self.assertEqual(seen(), none)
            fx.policy("ask")
            self.assertEqual(seen(), waits)
            self.recorded(self.api.post(PLAN, body(self.offers(warm=True)["approve"])))
            self.assertEqual((fx.status()["state"], seen()), ("approved", none))

    def test_a_workstream_two_repositories_started_offers_no_plan(self) -> None:
        with self.ready() as fx:
            sent = body(self.offers()["approve"])
            _register_other(fx.home, OTHER)
            fx.owner("policy", OTHER, "--set", "ask")
            trail.log_decision("start_workstream", workstream=pr.WS, repo_slug="other-project", phase="define", result="spawned")
            self.assertEqual((self.offers(warm=True), self.api.items("plan_decision")), ({}, []))
            self.refused(self.api.post(PLAN, sent), 404, "not_found")
            self.assertEqual(fx.decisions(), [])

    def test_a_change_request_reaches_define_once_and_a_failed_delivery_can_be_finished(self) -> None:
        from factonio.orchestrator import plan_revision

        with self.ready() as fx:
            why = "Add a rollback step."
            offer = self.offers()["request-changes"]
            with mock.patch.object(plan_revision, "_deliver", side_effect=OSError("/home/x/kanban.db")):
                res = self.api.post(PLAN, body(offer, why))
            pending = self.recorded(res)
            self.assertNotIn("/home/", res.text)
            self.assertEqual((pending["delivery"], pending["revision_card_id"], fx.revisions()), ("pending", None, []))
            again = self.offers(warm=True)
            self.assertEqual([*again], ["request-changes"])
            self.assertEqual(again["request-changes"]["inputs"][0]["initial"], why)
            self.refused(self.api.post(PLAN, body(again["request-changes"], "Something else.")), 409, "conflict")
            done = self.recorded(self.api.post(PLAN, body(again["request-changes"], why)), 200)
            [(card_id, text)] = fx.revisions()
            self.assertEqual((done["decision_id"], done["delivery"], done["revision_card_id"]),
                             (pending["decision_id"], "delivered", card_id))
            self.assertIn(why, text)
            self.assertEqual(self.recorded(self.api.post(PLAN, body(offer, why)), 200)["revision_card_id"], card_id)
            self.assertEqual((len(fx.revisions()), len(fx.decisions()), self.offers(warm=True)), (1, 1, {}))

    def test_a_request_that_no_longer_applies_can_be_made_again(self) -> None:
        from factonio.orchestrator import plan_revision

        with self.ready() as fx:
            first = self.offers()["request-changes"]
            with mock.patch.object(plan_revision, "_deliver", side_effect=OSError):
                self.recorded(self.api.post(PLAN, body(first, "Add a rollback step.")))
            self.assertIn("not delivered yet", self.api.items("plan_decision")[0]["context"])
            fx.policy("auto")
            self.assertEqual(self.offers(warm=True), {})
            fx.policy("ask")
            offers = self.offers(warm=True)
            self.assertEqual([*offers], ["request-changes"])
            again = offers["request-changes"]
            self.assertEqual((again["enabled"], again["label"], again["inputs"][0]["initial"]), (True, "Request changes", None))
            self.assertNotEqual(again["pins"]["period"], first["pins"]["period"])
            [item] = self.api.items("plan_decision")
            self.assertIn("no longer applies", item["context"])
            self.assertEqual((self.api.get("/v2/inbox")["summary"]["need_you_count"],
                              self.api.get(f"/v2/workstreams/{pr.WS}")["needs_you_count"]), (1, 1))
            for choice in ("approve", "hold"):
                pins = plan_pins(current_plan("acme/svc", pr.WS), choice)
                self.refused(self.api.post(PLAN, {**again["pins"], **(pins or {}), "confirmed": True}), 409, "conflict")
            done = self.recorded(self.api.post(PLAN, body(again, "Add two rollback steps.")))
            self.assertEqual((done["delivery"], [card for card, _ in fx.revisions()]), ("delivered", [done["revision_card_id"]]))
            self.assertEqual((len(fx.decisions()), self.offers(warm=True)), (2, {}))

    def test_an_unreadable_document_is_unavailable_and_a_replaced_one_a_conflict(self) -> None:
        from factonio.projections import plan_source

        real = plan_source.read_confined
        with self.ready() as fx:
            sent = body(self.offers()["approve"])
            for name in ("spec.md", "acceptance.md"):
                def denied(root: Any, rel: str, limit: int, name: str = name) -> bytes:
                    if rel.endswith(name):
                        raise PermissionError(13, "Permission denied", f"/home/x/{rel}")
                    return real(root, rel, limit)
                with self.subTest(name=name):
                    with mock.patch.object(plan_source, "read_confined", side_effect=denied):
                        self.refused(self.api.post(PLAN, sent), 503, "store_unavailable")
                    kept = fx.dir / f"{name}.kept"
                    (fx.dir / name).rename(kept)
                    self.refused(self.api.post(PLAN, sent), 409, "conflict")
                    (fx.dir / name).symlink_to(kept)
                    self.refused(self.api.post(PLAN, sent), 409, "conflict")
                    (fx.dir / name).unlink()
                    kept.rename(fx.dir / name)
            self.assertEqual(fx.decisions(), [])
            self.recorded(self.api.post(PLAN, sent))
            arena = (Producer("t_j", 1, "synthesis"), "ar_1", [], (), fx.dir)
            self.assertIn("not shown to be", str(plan_source._origin_failure(*arena)))
            with mock.patch.object(plan_source.Path, "read_bytes", side_effect=PermissionError(13, "x")):
                self.assertRaises(PermissionError, plan_source._origin_failure, *arena)

    def test_feedback_that_cannot_be_checked_is_unavailable_and_unsafe_feedback_invalid(self) -> None:
        from factonio.orchestrator import plan_feedback, plan_revision

        with self.ready() as fx:
            sent = body(self.offers()["request-changes"], "Add a rollback step.")
            with mock.patch.object(plan_feedback, "scan_scenarios", side_effect=OSError("/home/x")):
                self.refused(self.api.post(PLAN, sent), 503, "store_unavailable")
            with mock.patch.object(plan_revision, "query_workstream_cards", return_value=("unreadable", [], {})):
                self.refused(self.api.post(PLAN, sent), 503, "store_unavailable")
            (fx.dir / "holdout" / "ledger-secret.md").write_text("Private steps.\n", encoding="utf-8")
            self.assertNotIn("secret", self.refused(self.api.post(PLAN, {**sent, "why": "Run ledger-secret.md."}), 422, "invalid_request"))
            self.assertEqual(fx.decisions(), [])
            self.assertEqual(self.recorded(self.api.post(PLAN, sent))["delivery"], "delivered")
            self.assertEqual((len(fx.decisions()), len(fx.revisions())), (1, 1))

    @contextlib.contextmanager
    def confirming(self, choice: str = "approve") -> Iterator[tuple[Any, Confirmations]]:
        """Four requests of the same served ``choice``, not started yet."""
        with self.ready() as fx:
            sent = body(self.offers()[choice], "Add a rollback step." if choice == "request-changes" else None)
            with Confirmations(self.api, fx, sent, f"{API}{PLAN}") as run:
                yield fx, run

    def test_simultaneous_confirmations_record_one_decision(self) -> None:
        for choice in ("approve", "request-changes"):
            with self.subTest(choice=choice), self.confirming(choice) as (_, run):
                run.run().assert_one_decision(self)

    def test_a_confirmation_that_overlaps_the_recording_replays_it(self) -> None:
        """Two requests stop in the middle of a read. A third records the same choice and a fourth repeats it meanwhile,
        unless they wait for a lock a stopped one holds."""
        for point in (OBSERVED, ROWS_READ):
            for choice in ("approve", "request-changes"):
                with self.subTest(point=point, choice=choice), self.confirming(choice) as (_, run):
                    run.hold(0, 1, at=point)
                    run.start(0, 1)
                    run.settle(0, 1)
                    for later in (2, 3):
                        run.start(later)
                        run.settle(later)
                    run.release()
                    run.join()
                    report = run.assert_one_decision(self)
                    said = json.dumps(report, sort_keys=True)
                    self.assertFalse(any(attempt.paused for attempt in run.attempts), said)
                    self.assertTrue(report["overlap"]["stopped"], said)
                    self.assertNotIn("moving", report["overlap"], said)
                    for attempt in report["attempts"]:  # each one judged a whole, stable plan under the locks
                        [plan] = attempt["validation"]["plans"]
                        self.assertEqual((plan["outcome"], plan["first"]), ("stable", plan["second"]), said)

    def test_a_plan_that_really_changes_during_a_confirmation_records_nothing(self) -> None:
        changes: dict[str, Any] = {
            "document": lambda fx: fx.write(spec=f"{pr.SPEC}\nLater.\n"),
            "producer": lambda fx: pr._board("UPDATE tasks SET status = 'ready' WHERE id = ?", fx.card)}
        for name, change in changes.items():
            with self.subTest(change=name), self.confirming() as (fx, run):
                run.hold(0, 1, at=OBSERVED)
                run.start(0, 1)
                run.settle(0, 1)
                change(fx)
                run.release()
                run.start(2, 3)
                run.join()
                report = run.assert_nothing_recorded(self, {409, 503})
                stopped = report["attempts"][report["overlap"]["stopped"][0]]
                plans = [plan for stage in ("target", "validation") if stopped[stage] != NOT_REACHED
                         for plan in stopped[stage]["plans"]]
                self.assertEqual((plans[-1]["outcome"], stopped["answer"]["status"]), ("changed_while_read", 503), report)

    def test_a_trail_that_stays_unreadable_records_nothing(self) -> None:
        with self.confirming() as (_, run):
            with mock.patch.object(store, "row_to_dict", side_effect=StoreChangedError("/home/x/trail.db")):
                run.run()
            run.assert_nothing_recorded(self, {503})

    def test_a_failure_before_the_write_records_nothing_and_one_during_it_stays_unknown(self) -> None:
        from factonio.orchestrator import plan_choice, plan_review

        with self.ready() as fx:
            sent, read = body(self.offers()["approve"]), plan_review.read_workstream_rows
            for torn in (0, 1):  # the read that finds the board to lock, then the first one under the locks
                calls = iter(range(9))

                def rows(*args: Any, torn: int = torn, calls: Iterator[int] = calls) -> Any:
                    if next(calls) == torn:
                        raise StoreChangedError("/home/x/trail.db changed")
                    return read(*args)
                with self.subTest(torn=torn), mock.patch.object(plan_review, "read_workstream_rows", rows):
                    self.assertIn("This attempt recorded nothing.",
                                  self.refused(self.api.post(PLAN, sent), 503, "store_unavailable"))
                    self.assertEqual(fx.decisions(), [])
            write = plan_choice.log_decision_once
            for landed, error in ((False, sqlite3.OperationalError), (False, RuntimeError), (True, sqlite3.OperationalError)):

                def lost(*args: Any, landed: bool = landed, error: Any = error, **kwargs: Any) -> Any:
                    if landed:
                        write(*args, **kwargs)
                    raise error("/home/x/trail.db")
                with self.subTest(landed=landed, error=error), mock.patch.object(plan_choice, "log_decision_once", lost):
                    self.assertEqual(self.refused(self.api.post(PLAN, sent), 503, "store_unavailable"),
                                     "We couldn\u2019t confirm whether your choice was recorded. Check Plan status before "
                                     "trying again.")
                    self.assertEqual(len(fx.decisions()), int(landed))
            self.assertEqual(self.recorded(self.api.post(PLAN, sent), 200)["decision_id"], fx.decisions()[0]["id"])

    def test_a_request_keeps_its_decision_whatever_stops_its_delivery(self) -> None:
        from factonio.orchestrator import plan_revision

        with self.ready() as fx:
            sent = body(self.offers()["request-changes"], "Add a rollback step.")
            with mock.patch.object(plan_revision, "_deliver", side_effect=RuntimeError("/home/x")):
                pending = self.recorded(self.api.post(PLAN, sent))
            self.assertEqual((pending["decision_id"], pending["delivery"], pending["revision_card_id"]),
                             (fx.decisions()[0]["id"], "pending", None))
            self.assertNotIn("/home/", pending["message"])
            done = self.recorded(self.api.post(PLAN, sent), 200)
            self.assertEqual((done["decision_id"], done["revision_card_id"]), (pending["decision_id"], fx.revisions()[0][0]))

    def test_the_account_of_a_failed_run_is_whole_and_private(self) -> None:
        secret = "private-sentinel"

        def fails(run: Confirmations) -> dict[str, Any]:
            with self.assertRaises(AssertionError) as got:
                run.assert_one_decision(self)
            report = run.report()
            self.assertIn(json.dumps(report, sort_keys=True), str(got.exception))
            self.assertNotRegex(str(got.exception), rf"{secret}|/(home|tmp|dev)/|Traceback")
            return report

        with self.confirming("request-changes") as (_, run):
            run.sent["why"] = f"Add {secret}."
            real, first = desktop_gates.commit_choice, iter((True,))

            def broken(*args: Any) -> Any:
                if next(first, False):
                    raise RuntimeError(f"/home/{secret}/trail.db")
                return real(*args)
            with mock.patch.object(desktop_gates, "commit_choice", broken):
                run.run()
            report = fails(run)
            [lost] = [a for a in report["attempts"] if a["answer"]["status"] == 503]
            self.assertEqual((lost["answer"]["error"], lost["append"], report["stored"]["count"]),
                             ("store_unavailable", NOT_REACHED, 1))
        with self.confirming() as (_, run):
            run.hold(0, at=OBSERVED)
            run.start(0)
            run.settle(0)
            self.assertEqual([a["answer"] for a in fails(run)["attempts"]], ["missing"] * 4)
        with self.confirming() as (_, run):
            with mock.patch.object(run, "client") as client:
                client.post.side_effect = OSError(secret)
                run.run()
            self.assertEqual([a["answer"] for a in fails(run)["attempts"]], [{"exception": "OSError"}] * 4)
        with self.confirming() as (_, run):
            run.run()
            trail.trail_db_path().write_bytes(secret.encode() * 90)
            self.assertEqual(fails(run)["stored"], {"readable": False, "error": "DatabaseError"})

    def test_a_stopped_request_that_goes_on_before_its_release_fails_the_run(self) -> None:
        """Even when the request itself ends in a refusal the test expects."""
        from factonio.orchestrator import plan_choice

        with self.assertRaises(AssertionError) as got, self.confirming() as (_, run):
            def refused(*_: Any, **__: Any) -> Any:
                run.release()  # while the request is still on its way
                raise OSError("private-sentinel")
            run.hold(0, at=OBSERVED)
            with mock.patch("tests._plan_confirmations.BOUND_S", 0), mock.patch.object(plan_choice, "log_decision_once", refused):
                run._post(run.attempts[0])
            report = run.report()
        self.assertIn(json.dumps(report, sort_keys=True), str(got.exception))
        self.assertNotIn("private-sentinel", str(got.exception))
        self.assertEqual((report["overlap"], report["stored"]["count"]), ({"moving": [0, 1, 2, 3]}, 0))
        self.assertEqual([a["overdue"] for a in report["attempts"]], [True, False, False, False])
        self.assertEqual([a.status for a in run.attempts], [503, 0, 0, 0])

    def test_a_schedule_that_does_not_settle_fails_with_the_whole_account(self) -> None:
        with self.confirming() as (_, run):
            run.hold(0, at=OBSERVED)
            run.start(0)
            run.settle(0)
            with mock.patch.object(run._moved, "wait_for", lambda settled, _: settled()):  # its time is over at once
                with self.assertRaises(AssertionError) as got:
                    run.settle(0, 1)  # the second one never started
            report = run.report()
            self.assertIn(json.dumps(report, sort_keys=True), str(got.exception))
            self.assertEqual((report["overlap"], report["stored"]["count"]), ({"stopped": [0], "moving": [1, 2, 3]}, 1))
            self.assertEqual([a.status for a in run.attempts], [201, 0, 0, 0])
            self.assertEqual([a["answer"] for a in report["attempts"][1:]], ["missing"] * 3)

    def test_a_forged_human_row_approves_nothing(self) -> None:
        with self.ready() as fx:
            self.recorded(self.api.post(PLAN, body(self.offers()["approve"])))
            [row] = fx.decisions()
            for change in ({"surface": "cli"}, {"intent": "0" * 64}, {"version": "0" * 64}, {"choice": ["approve"]}):
                with self.subTest(change=change):
                    trail.log_decision("plan_decision", workstream=pr.WS, repo_slug=row["repo_slug"], phase="define",
                                       actor="human", card_id=row["card_id"], result="approved",
                                       evidence={**row["evidence"], **change})
                    self.assertEqual(fx.status()["state"], "awaiting")
                    self.assertFalse(fx.build()["ok"])

    def test_the_body_is_exactly_the_pins_inputs_and_true(self) -> None:
        with self.ready() as fx:
            offers = self.offers()
            good, ask = body(offers["approve"]), body(offers["request-changes"], "Add it.")
            bad = [{k: v for k, v in good.items() if k != "period"}, {**good, "actor": "human"}, {**good, "confirmed": 1},
                   {**good, "confirmed": "true"}, {**good, "run_id": True}, {**good, "run_id": "1"},
                   {**good, "generation": 0.0}, {**good, "version": good["version"][:12]},
                   {**good, "version": good["version"] + "\n"}, {**good, "choice": "reject"}, {**good, "why": "x"},
                   {**good, "why": None}, {**good, "idempotency_key": "k"}, {**good, "workstream": "../x"},
                   {**good, "repo": " "}, {**good, "repo": "a\x00b"}, {k: v for k, v in ask.items() if k != "why"},
                   {**ask, "why": "  \n"}, {**ask, "why": "x" * 4001}, {**ask, "why": "a\x00b"}, [], None, "x"]
            for sent in bad:
                with self.subTest(sent=sent):
                    self.refused(self.api.post(PLAN, sent), 422, "invalid_request")
            raw = json.dumps(good)
            for text in (raw[:-1] + ', "confirmed": true}', raw.replace('"generation": 0', '"generation": NaN'), "{nope"):
                self.refused(self.api.client.post(f"{API}{PLAN}", content=text), 422, "invalid_request")
            self.refused(self.api.post(PLAN, {**good, "repo": "nope"}), 404, "not_found")
            self.refused(self.api.post(PLAN, {**good, "workstream": "no-such-workstream"}), 404, "not_found")
            self.assertEqual(fx.decisions(), [])

    def test_an_unreadable_trail_is_unavailable_not_a_conflict(self) -> None:
        with self.ready():
            sent = body(self.offers()["approve"])
            with mock.patch("factonio.orchestrator.plan_choice.log_decision_once", side_effect=OSError("/home/x/trail.db")):
                self.assertIn("confirm whether your choice was recorded", self.refused(self.api.post(PLAN, sent), 503, "store_unavailable"))


class TestPromiseGate(_Case):
    @contextlib.contextmanager
    def waiting(self, reason: str = "approach", **kw: Any) -> Iterator[Any]:
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            at_limit()
            _seed([_define_card()], {})
            card = amendment_card(D1, reason, status="blocked", **kw)
            card["body"] = card["body"].replace("Card\n", f"Card\n- Repository: `{REPO}`\n", 1)
            _seed([card], {})
            self.block(QUESTION)
            yield home

    def block(self, question: str, status: str = "blocked", card_id: str = "t_am") -> None:
        with contextlib.closing(_db()) as conn, conn:
            conn.execute("UPDATE tasks SET status = ?, block_kind = 'needs_input' WHERE id = ?", (status, card_id))
            conn.execute("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'blocked', ?, 99)",
                         (card_id, json.dumps({"reason": question, "kind": "needs_input"})))

        repair_question(WS, card_id)

    def offers(self, **kw: Any) -> dict[str, dict[str, Any]]:
        items = self.api.items("decision", **kw)
        for item in items:
            self.assertEqual(self.api.get(f"/v2/inbox/{item['id']}", **kw)["item"]["actions"], item["actions"])
        return {a["pins"]["option"]: a for i in items for a in i["actions"]}

    def made(self) -> list[ledger.Event]:
        return [e for e in ledger.read(WS) if e.type == "decision.made"]

    def test_the_approval_joins_the_reply_item_and_unlocks_only_that_card(self) -> None:
        for status in ("blocked", "triage"):
            with self.subTest(status=status), self.waiting():
                self.block(QUESTION, status)
                [item] = self.api.items("decision")
                self.assertEqual(self.api.items("reply_blocked"), [])
                self.assertEqual((self.api.get(f"/v2/workstreams/{WS}")["needs_you_count"],
                                  self.api.get("/v2/inbox")["summary"]["need_you_count"]), (1, 1))
                offers = self.offers()
                self.assertEqual(set(offers), {"approve_promise", "keep_promise"})
                offer = offers["approve_promise"]
                self.assertIn(offer, item["actions"])
                self.assertIn("exactly the promise shown", offer["consequence_label"])
                shown = SPEC[SPEC.index("## Goals"):SPEC.index("## Technical approach")].strip()
                self.assertIn(f"Proposed promise:\n{shown}", item["intervention"]["why"])
                self.assertNotIn("e" * 64, offer["consequence_label"])
                self.assertEqual(item["sentence"], "Approve this change to the promised behaviour?")
                [unit] = self.api.get(f"/v2/workstreams/{WS}")["units"]
                self.assertEqual((item["card_id"], item["unit_key"]), ("t_am", unit["key"]))
                self.assertEqual((unit["activity"], unit["need"]), ("needs_you", {"item_id": item["id"], "kind": "decision"}))
                q = repair_question(WS, "t_am").asked
                self.assertEqual((q.data["facts"]["promise"], q.data["facts"]["proposed"]), (shown, ra.promise_digest(SPEC)))
                self.assertEqual((offer["pins"]["question"], q.data["facts"]["unit"], q.data["facts"]["original"]),
                                 (q.id, "u1", "e" * 64))
                note = "The new wording is right."
                done = self.recorded(self.api.post(PROMISE, dict(body(offer), note=note)))
                [row] = self.made()
                self.assertEqual((row.id, row.actor, row.data["note"], row.cause), (done["decision_id"], "owner", note, q.id))
                self.assertTrue(ra.promise_approved(ledger.read(WS), card_id="t_am", workstream=WS, unit="u1",
                                                    digest="e" * 64, proposed=ra.promise_digest(SPEC)))
                self.assertEqual((self.offers(warm=True), self.api.items("reply_blocked")), ({}, []))
                self.refused(self.api.post(PROMISE, dict(body(offer), note="again")), 409, "conflict")
                self.refused(self.api.post(PROMISE, body(offers["keep_promise"])), 409, "conflict")
                self.assertEqual(self.made(), [row])

    def test_a_changed_promise_cannot_be_approved_on_the_previous_terms(self) -> None:
        from factonio.config.config import spec_file_path

        with self.waiting():
            offer = self.offers()["approve_promise"]
            changed = SPEC.replace("greets", "says goodbye")
            self.assertNotEqual(ra.promise_digest(SPEC), ra.promise_digest(changed))
            spec_file_path(WS).write_text(changed, encoding="utf-8")
            self.refused(self.api.post(PROMISE, body(offer)), 409, "conflict")
            self.assertEqual(self.made(), [])

    def test_a_cli_approval_settles_the_desktop_control(self) -> None:
        with self.waiting():
            offer = self.offers()["approve_promise"]
            code, out, screen = _in_terminal(("decide", offer["pins"]["question"], "--option", "approve_promise"))
            self.assertEqual(code, 0, out + screen)
            self.assertEqual(self.offers(warm=True), {})
            self.refused(self.api.post(PROMISE, dict(body(offer), note="ok")), 409, "conflict")
            self.assertEqual(len(self.made()), 1)

    def test_another_wait_or_target_needs_a_fresh_confirmation(self) -> None:
        with self.waiting():
            offer = self.offers()["approve_promise"]
            for name, value in (("digest", "f" * 64), ("question", "e_987654321abc"), ("stream", "another")):
                with self.subTest(pin=name, value=value):
                    self.refused(self.api.post(PROMISE, {**body(offer), name: value}), 409, "conflict")
            self.block(QUESTION)  # the same words, asked again
            self.refused(self.api.post(PROMISE, body(offer)), 409, "conflict")
            fresh = self.offers(warm=True)["approve_promise"]
            self.assertNotEqual(fresh["pins"]["question"], offer["pins"]["question"])
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("UPDATE tasks SET status = 'running', block_kind = NULL WHERE id = 't_am'")
                conn.execute("INSERT INTO task_events (task_id, kind, created_at) VALUES ('t_am', 'claimed', 100)")
            check_questions()
            self.assertEqual(self.offers(warm=True), {})
            self.refused(self.api.post(PROMISE, body(fresh)), 409, "conflict")
            self.assertEqual(self.made(), [])

    def test_a_wait_that_moves_before_the_append_records_nothing(self) -> None:
        with self.waiting():
            sent, real = body(self.offers()["approve_promise"]), ledger.append

            def moved(*args: Any, **kw: Any) -> Any:
                with mock.patch.object(ledger, "append", real):
                    self.block("Another question?")
                return real(*args, **kw)
            with mock.patch.object(ledger, "append", side_effect=moved):
                self.refused(self.api.post(PROMISE, sent), 409, "conflict")
            self.assertEqual(self.made(), [])

    def test_only_a_valid_amendment_is_offered(self) -> None:
        with self.waiting("spec_conflict"):
            self.assertEqual((len(self.api.items("reply_blocked")), self.offers()), (1, {}))
        with self.waiting():
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("UPDATE tasks SET body = replace(body, ?, 'short') WHERE id = 't_am'", ("e" * 64,))
            check_questions()
            self.assertEqual((len(self.api.items("reply_blocked")), self.offers()), (1, {}))

    def test_amendments_of_two_repositories_each_keep_their_own_approval(self) -> None:
        def served() -> dict[str, dict[str, Any]]:
            items = self.api.items("decision", warm=True)
            asks = {e.id: e.data for e in ledger.read(WS) if e.type == "decision.asked"}
            inbox = {}
            for item in items:
                [offer] = [a for a in item["actions"] if a["pins"]["option"] == "approve_promise"]
                asked = asks[offer["pins"]["question"]]
                cid = asked["facts"]["card_id"]
                self.assertEqual((item["repo"], asked["repo"]), (repos[cid], repos[cid].replace("/", "-")))
                inbox[cid] = offer
            detail = self.api.get(f"/v2/workstreams/{WS}", warm=True)
            self.assertEqual(detail["needs_you_count"], len(items))
            return inbox

        repos = {"t_am": REPO, "t_other": OTHER}
        with self.waiting() as home:
            first = self.offers()["approve_promise"]
            _register_other(home, OTHER)
            card = amendment_card(D1, "approach", status="blocked", cid="t_other", unit="u2")
            card["body"] = card["body"].replace("Card\n", f"Card\n- Repository: `{OTHER}`\n", 1)
            _seed([card], {})
            self.block("May the other promise change?", card_id="t_other")
            inbox = served()
            self.assertEqual(set(inbox), set(repos))
            self.assertEqual(inbox["t_am"], first)
            for card_id, left in (("t_other", {"t_am"}), ("t_am", set())):
                self.recorded(self.api.post(PROMISE, dict(body(inbox[card_id]), note="The new wording is right.")))
                self.assertEqual(set(served()), left)
            self.assertEqual([r.cause for r in self.made()], [inbox[c]["pins"]["question"] for c in ("t_other", "t_am")])

    def test_a_later_build_of_any_repository_changes_no_approval(self) -> None:
        for repo in (REPO, OTHER):
            with self.subTest(repo=repo), self.waiting() as home:
                before = self.offers()
                if repo == OTHER:
                    _register_other(home, OTHER)
                build_of(repo, WS)
                self.assertEqual((self.offers(warm=True), self.offers()), (before, before))
                self.assertEqual([i["repo"] for i in self.api.items("decision")], [REPO])
                stamp = f"- Repository: `{REPO}`\n"
                for bad in ("", "- Repository: `acme/none`\n", f"- Repository: `{OTHER.upper()}`\n", stamp * 2,
                            f"{stamp}- Repository: `{OTHER}`\n"):
                    with self.subTest(stamp=bad), contextlib.closing(_db()) as conn:
                        [(text,)] = conn.execute("SELECT body FROM tasks WHERE id = 't_am'").fetchall()
                        with conn:
                            conn.execute("UPDATE tasks SET body = ? WHERE id = 't_am'", (text.replace(stamp, bad),))
                        check_questions()
                        self.assertEqual((len(self.api.items("reply_blocked")), self.offers()), (1, {}))
                        with conn:
                            conn.execute("UPDATE tasks SET body = ? WHERE id = 't_am'", (text,))
                        repair_question(WS, "t_am")
                self.recorded(self.api.post(PROMISE, body(self.offers()["approve_promise"])))
                self.assertEqual((len(self.api.items("reply_blocked")), self.offers()), (0, {}))
            with self.subTest(repo=repo, reason="spec_conflict"), self.waiting("spec_conflict") as home:
                if repo == OTHER:
                    _register_other(home, OTHER)
                build_of(repo, WS)
                self.assertEqual((len(self.api.items("reply_blocked")), self.offers()), (1, {}))

    def test_a_note_is_optional_but_the_question_and_terms_are_required(self) -> None:
        with self.waiting():
            offers = self.offers()
            for offer in offers.values():
                self.assertEqual([(i["name"], i["required"]) for i in offer["inputs"]], [("note", False)])
                for sent in (body(offer, " "), dict(body(offer), digest="ab"), dict(body(offer), actor="cli"),
                             {k: v for k, v in body(offer).items() if k != "question"}):
                    self.refused(self.api.post(PROMISE, sent), 422, "invalid_request")
            self.recorded(self.api.post(PROMISE, body(offers["keep_promise"])))
            self.assertEqual(self.made()[0].data["note"], "")
            self.assertEqual(self.offers(warm=True), {})


class TestMergeOnlyGate(_Case):
    @contextlib.contextmanager
    def asked(self) -> Iterator[tuple[Any, str, str]]:
        with mo.fixture(mo.CONFLICT) as fx:
            source = mo.at_cap(fx)
            yield fx, source, mo.ask(fx, "mo-3", card_id=source)["request_id"]

    def offers(self, **kw: Any) -> dict[str, dict[str, Any]]:
        return self.api.offered(LIMIT, WS, **kw)

    def post(self, fx: Any, sent: Any) -> Any:
        with mock.patch("factonio.repos._run_gh", fx.forge):
            return self.api.post(LIMIT, sent)

    def test_a_grant_admits_one_build_and_repeats_as_the_same_decision(self) -> None:
        with self.asked() as (fx, source, request_id):
            [item] = self.api.items("merge_only_limit")
            offers = self.offers()
            pins = offers["grant"]["pins"]
            self.assertEqual([*offers], ["grant", "decline"])
            self.assertEqual((pins["request_id"], pins["source_card_id"], pins["head_sha"], pins["base_sha"], pins["count_used"],
                              pins["cap"], pins["change_id"], pins["unit"]),
                             (request_id, source, fx.ref(mo.BRANCH), fx.ref("main"), 2, 2, mo.PR, "u1"))
            for text in (request_id, source, pins["head_sha"], pins["base_sha"], f"{mo.REPO}#{mo.PR}", WS):
                self.assertIn(text, item["context"])
            before = (len(mo.cards()), mo.retries())
            done = self.recorded(self.post(fx, body(offers["grant"], "One more is fine.")))
            self.assertEqual((len(mo.cards()), mo.retries()), before)
            self.assertEqual(self.offers(warm=True), {})
            [row] = mo._trail_rows("merge_only_choice")
            self.assertEqual((row["id"], row["actor"], row["why"]), (done["decision_id"], "human", "One more is fine."))
            self.assertEqual(self.recorded(self.post(fx, body(offers["grant"], "Other words.")), 200)["decision_id"], done["decision_id"])
            self.refused(self.post(fx, body(offers["decline"], "No.")), 409, "conflict")
            self.assertEqual(mo.answer(request_id, "grant", fx=fx), done["decision_id"])
            self.assertEqual(len(mo._trail_rows("merge_only_choice")), 1)
            self.assertTrue(mo.ask(fx, "mo-3", card_id=source)["ok"])
            self.assertFalse(mo.ask(fx, "mo-again", card_id=source)["ok"])

    def test_a_decline_admits_none_and_a_cli_answer_is_repeated(self) -> None:
        with self.asked() as (fx, source, request_id):
            offers = self.offers()
            given = mo.answer(request_id, "decline", fx=fx)
            self.assertEqual(self.offers(warm=True), {})
            self.assertEqual(self.recorded(self.post(fx, body(offers["decline"], "No.")), 200)["decision_id"], given)
            self.assertIn("declined", mo.ask(fx, "mo-3", card_id=source)["error"])

    def test_a_moved_base_or_other_pins_grant_nothing(self) -> None:
        with self.asked() as (fx, _, _):
            offer = self.offers()["grant"]
            for name, value in (("count_used", 1), ("cap", 3), ("head_sha", "0" * 40), ("base_sha", "0" * 40), ("change_id", 9),
                                ("source_card_id", "t_b1"), ("terms_digest", "0" * 64), ("unit", None)):
                with self.subTest(pin=name):
                    self.refused(self.post(fx, {**body(offer, "ok"), name: value}), 409, "conflict")
            self.refused(self.post(fx, {**body(offer, "ok"), "request_id": "d_000000000000"}), 404, "not_found")
            self.refused(self.post(fx, body(offer)), 422, "invalid_request")
            with mock.patch("factonio.repos._run_gh", side_effect=OSError("/home/x")):
                self.refused(self.api.post(LIMIT, body(offer, "ok")), 503, "store_unavailable")
            fx.move_base({"moved.txt": "m\n"})
            self.refused(self.post(fx, body(offer, "ok")), 409, "conflict")
            self.assertEqual(mo._trail_rows("merge_only_choice"), [])

    def test_a_board_that_cannot_be_read_is_unavailable_and_a_closed_workstream_a_conflict(self) -> None:
        from factonio.orchestrator import guards

        with self.asked() as (fx, _, _):
            sent = [body(self.offers()[choice], "ok") for choice in ("grant", "decline")]
            board = os.environ["HERMES_KANBAN_DB"]

            def both(status: int, code: str) -> None:
                for one in sent:
                    self.refused(self.post(fx, one), status, code)
            with contextlib.closing(sqlite3.connect(board, isolation_level=None)) as lock:
                lock.execute("PRAGMA journal_mode=DELETE")
                lock.execute("BEGIN EXCLUSIVE")
                both(503, "store_unavailable")
                lock.execute("ROLLBACK")
            with open(board, "rb") as kept:
                data = kept.read()
            for damaged in (b"{ not a store" * 90, None):
                os.unlink(board)
                if damaged is not None:
                    with open(board, "wb") as broken:
                        broken.write(damaged)
                both(503, "store_unavailable")
            with open(board, "wb") as restored:
                restored.write(data)
            closed = {"ok": True, "closed": True, "reason": "abandoned"}
            with mock.patch.object(guards.facade(), "_closure_snapshot", return_value=(closed, [], {})):
                both(409, "conflict")
            self.assertEqual(mo._trail_rows("merge_only_choice"), [])
            self.recorded(self.post(fx, sent[0]))

    def test_an_unreadable_plan_or_design_is_unavailable_and_a_waiting_one_a_conflict(self) -> None:
        from factonio.orchestrator import plan_checkpoint, plan_design
        from factonio.foundation.confined_fs import NotRegularFile
        from factonio.verification.plan_review import DesignFacts, PlanRefused, PlanUnavailable

        with self.asked() as (fx, _, _):
            offer = body(self.offers()["grant"], "ok")
            mo._set_repo_field(offer["repo"], plan_approval="ask", plan_approval_period="a" * 32)
            plan = mock.patch.object(plan_checkpoint.facade(), "current_plan", side_effect=PlanUnavailable("Unreadable."))
            with plan:
                self.refused(self.post(fx, offer), 503, "store_unavailable")
            with mock.patch.object(plan_checkpoint.facade(), "current_plan", side_effect=PlanRefused("It waits.")):
                self.refused(self.post(fx, offer), 409, "conflict")
            admitted = mock.patch.object(plan_design, "approved_plan", return_value=(None, None))
            for error, status, code in ((PlanUnavailable("Unreadable."), 503, "store_unavailable"),
                                        (PlanRefused("It waits."), 409, "conflict")):
                with admitted, mock.patch.object(plan_design, "design_for_build", side_effect=error):
                    self.refused(self.post(fx, offer), status, code)
            design = DesignFacts("t_d", "done", "define", None, (), version=None, follows_define=True, key="0" * 12)
            for failure, unknown in ((PermissionError(13, "x"), True), (FileNotFoundError(), False), (NotRegularFile(), False)):
                with mock.patch.object(plan_design, "read_confined", side_effect=failure), self.assertRaises(PlanRefused) as got:
                    plan_design._design_dir(WS, design)
                self.assertEqual(isinstance(got.exception, PlanUnavailable), unknown)
            self.assertEqual(mo._trail_rows("merge_only_choice"), [])


if __name__ == "__main__":
    unittest.main()
