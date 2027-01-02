"""The owner's direct Desktop decisions: the Plan, Promise and Merge-only actions served by `/v2/inbox` and
`/v2/workstreams/{workstream}` and their two POSTs, through the isolated `/api/plugins/factonio` router over real stores,
with the CLI beside them (never a live profile)."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, WORKER_ORIGINS, isolated_hermes_home, worker_origin

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio import ledger  # noqa: E402
from tests._repair import question as repair_question  # noqa: E402
from factonio.orchestrator.handoffs import check_questions  # noqa: E402
from tests._promise_world import _in_terminal  # noqa: E402
from factonio.foundation import run_files  # noqa: E402
from factonio.orchestrator import actions, decisions, plan_review  # noqa: E402
from factonio.projections import memo  # noqa: E402
from factonio.verification import retry_assessment as ra  # noqa: E402
from factonio.verification.decision_host import Caller  # noqa: E402
from tests._env import record_start  # noqa: E402
from tests import test_merge_only_build as mo  # noqa: E402
from tests import test_plan_review as pr  # noqa: E402
from tests._repo_fixtures import interrupted_listing  # noqa: E402
from tests.test_findings_ledger import REPO, WS, _register, _seed  # noqa: E402
from tests.test_projection_store import _restart  # noqa: E402
from tests.test_rejection_retry_repos import _register as _register_other  # noqa: E402
from tests.test_retry_limit import D1, SPEC, _db, _define_card, amendment_card, at_limit, checked, greeting  # noqa: E402
from tests.test_v2_workstreams import API, _client  # noqa: E402

PLAN = PROMISE = LIMIT = "/v2/decide"
KINDS = {PLAN: "decide"}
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
        """Merge-only choice -> its action, the same in the inbox, its item and the detail."""
        kind = KINDS[path]
        found = [(i, a) for i in self.get("/v2/inbox", **kw)["items"] for a in i["actions"] if a["kind"] == kind]
        detail = self.get(f"/v2/workstreams/{workstream}", **kw)
        served = [a for a in [*detail["actions"], *(a for u in detail["units"] for a in u["actions"])] if a["kind"] == kind]
        assert [a for _, a in found] == served, (found, served)
        for item, _ in found:
            assert self.get(f"/v2/inbox/{item['id']}", **kw)["item"]["actions"] == item["actions"]
        return {str(a["pins"]["option"]): a for _, a in found}

    def post(self, path: str, body: Any) -> Any:
        return self.client.post(f"{API}{path}", json=body)


def body(action: dict[str, Any], why: Optional[str] = None) -> dict[str, Any]:
    return {**action["pins"], **({} if why is None else {"why": why}), "confirmed": True}


def build_of(repo: str, workstream: str) -> None:
    """A Build of ``repo`` added to ``workstream`` with the public tool: the Workstream's newest Card."""
    call = {"repo": repo, "workstream": workstream, "title": "Other side", "body": "Do it.", "unit": "other-side"}
    out = json.loads(pr._tools()["factonio_spawn_build"]["handler"](call))
    wait = "Start this Workstream" if repo == OTHER else "Define Card t_am has not completed"
    assert not out["ok"] and wait in out["error"], out
    # An unrelated Card can still be placed on this board outside Factonio.
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing
    with connect_closing() as conn:
        assert kb.create_task(conn, title="[build] Other side", body=f"- Repository: `{repo}`\nDo it.",
                              tenant=workstream, assignee="factonio", skills=["factonio:implement"])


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
        with isolated_hermes_home(stores=True), worker_origin("ancestor"):
            self.assertRaises(PermissionError, decisions.decide, "w", "e_123456789abc", "grant", "", "0" * 64,
                              Caller("desktop", True, (), True))
            self.assertRaises(PermissionError, decisions.decide, "w", "e_123456789abc", "approve_plan", "", "0" * 64,
                              Caller("desktop", True, (), True))

    def test_status_advertises_the_three_controls(self) -> None:
        with isolated_hermes_home(stores=True):
            capabilities = self.api.get("/status")["capabilities"]
        self.assertLessEqual({*KINDS.values(), "v2_question"}, {*capabilities})
        self.assertNotIn("plan_decision", capabilities)
        self.assertNotIn("merge_only_limit", capabilities)


class TestPlanGate(_Case):
    @contextlib.contextmanager
    def ready(self, *, design: bool = False) -> Iterator[Any]:
        """A finished plan under ``plan_approval: ask`` with no Unit yet, after a finished ``design`` when asked."""
        with pr._owner() as fx:
            fx.card = fx.defined()
            fx.designed_card = fx.designed() if design else None
            fx.policy("ask")
            check_questions()
            yield fx

    @staticmethod
    def stored(fx: Any) -> dict[str, bytes]:
        """Every file of the installed home, SQLite's own sidecars apart."""
        return {name: data for name, (_, data) in pr._files(fx.home).items() if data and not name.endswith(("-shm", "-wal"))}

    def offers(self, **kw: Any) -> dict[str, dict[str, Any]]:
        found = self.api.items("plan_decision", **kw)
        if not found:
            return {}
        [item] = found
        self.assertEqual(self.api.get(f"/v2/inbox/{item['id']}", **kw)["item"]["actions"], item["actions"])
        self.assertEqual({a["kind"] for a in item["actions"]}, {"decide"})
        self.assertEqual(len({a["pins"]["question"] for a in item["actions"]}), 1)
        return {a["pins"]["option"]: a for a in item["actions"]}

    def facts(self, action: dict[str, Any]) -> dict[str, Any]:
        event = next(e for e in ledger.read(pr.WS) if e.id == action["pins"]["question"])
        self.assertEqual(event.data["digest"], action["pins"]["digest"])
        return dict(event.data["facts"])

    def test_change_plan_is_a_confirmed_command_with_one_receipt_across_surfaces(self) -> None:
        with self.ready() as fx:
            fx.choose("approve")
            status = fx.status()
            self.assertIn(f"hermes factonio plan change acme/svc {pr.WS} --note", status["next_step"])
            page = self.api.get(f"/v2/workstreams/{pr.WS}")
            [offer] = [a for a in page["actions"] if a["kind"] == "change_plan"]
            self.assertEqual(offer["pins"], {"workstream": pr.WS, "version": status["version"]})
            self.assertIn("You approve the new plan before it is used.", offer["consequence_label"])
            command = ("change", "acme/svc", pr.WS, "--note", "Keep all rows.", "--json")
            code, _, screen = fx.owner(*command, typed="wrong")
            self.assertNotEqual(code, 0)
            self.assertIn(offer["consequence_label"], screen)
            self.assertIn(status["version"][:12], screen)
            self.assertEqual(fx.revisions(), [])
            request = dict(body(offer), note="Keep all rows.")
            self.refused(self.api.post(offer["endpoint"], dict(request, confirmed=1)), 422, "invalid_request")
            with mock.patch("factonio.config.config.in_worker_context", return_value=True):
                self.refused(self.api.post(offer["endpoint"], request), 403, "forbidden")
            code, out, _ = fx.owner(*command)
            self.assertEqual(code, 0, out)
            replay = self.api.post(offer["endpoint"], request)
            self.assertEqual((replay.status_code, replay.json()["decision_id"], replay.json()["replayed"]),
                             (200, json.loads(out)["decision_id"], True))
            self.assertEqual(len(fx.revisions()), 1)
            self.assertNotIn("plan change", fx.status()["next_step"])

    def test_a_plan_without_units_is_one_waiting_item_with_its_whole_target(self) -> None:
        with self.ready() as fx:
            version, before = fx.status()["version"], self.stored(fx)
            [item] = self.api.items("plan_decision")
            offers, detail = self.offers(), self.api.get(f"/v2/workstreams/{pr.WS}")
            self.assertEqual(self.stored(fx), before)
            self.assertEqual([*offers], ["approve_plan", "hold_plan", "change_plan"])
            for text in (fx.card, "acme/svc", pr.WS, "Rows move to the new ledger."):
                self.assertIn(text, item["intervention"]["why"])
            self.assertNotRegex(item["intervention"]["why"], r"[a-f0-9]{40}")
            for choice, action in offers.items():
                facts = self.facts(action)
                self.assertEqual((facts["version"], facts["card_id"], facts["repository"]), (version, fx.card, "acme/svc"))
                self.assertTrue(facts["period"] and facts["run_id"])
                self.assertEqual((action["endpoint"], action["confirmation"], action["enabled"]), (PLAN, "confirm", True))
                self.assertEqual([(i["name"], i["required"]) for i in action["inputs"]], [("note", choice == "change_plan")])
                self.assertTrue(action["consequence_label"])
                self.assertNotRegex(action["consequence_label"], r"[a-f0-9]{40}")
            self.assertEqual((detail["needs_you_count"], detail["units"]), (1, []))
            [define] = [step for step in detail["framing_steps"] if step["phase"] == "define"]
            self.assertEqual(define["need"], {"item_id": item["id"], "kind": "plan_decision"})
            self.assertEqual(self.api.get("/v2/inbox")["summary"]["need_you_count"], 1)

    def test_hold_keeps_the_gate_and_approve_clears_only_the_plan(self) -> None:
        with self.ready(design=True) as fx:
            first = self.offers()["hold_plan"]
            held = self.recorded(self.api.post(PLAN, body(first)))
            self.assertEqual(self.recorded(self.api.post(PLAN, body(first)), 200)["decision_id"], held["decision_id"])
            self.assertEqual(fx.status()["state"], "held")
            offers = self.offers(warm=True)
            self.assertEqual(list(offers), ["approve_plan", "change_plan"])
            self.assertTrue(all(a["enabled"] for a in offers.values()))
            self.assertNotEqual(first["pins"]["question"], offers["approve_plan"]["pins"]["question"])
            self.assertFalse(fx.build()["ok"])
            done = self.recorded(self.api.post(PLAN, body(offers["approve_plan"])))
            self.assertEqual((fx.status()["state"], self.offers(warm=True)), ("approved", {}))
            self.assertEqual([i["card_id"] for i in self.api.items("approve_design")], [fx.designed_card])
            self.assertFalse(fx.build()["ok"])  # the Design keeps its own approval
            [_, row] = fx.decisions()
            self.assertEqual((row["id"], row["option"]), (done["decision_id"], "approve_plan"))
            saved = next(e for e in ledger.read(pr.WS) if e.id == row["id"])
            self.assertEqual((saved.actor, saved.cause), ("owner", offers["approve_plan"]["pins"]["question"]))
            self.assertEqual(self.recorded(self.api.post(PLAN, body(first)), 200)["decision_id"], held["decision_id"])
            self.refused(self.api.post(PLAN, dict(body(first), option="approve_plan")), 409, "conflict")

    def test_the_cli_and_desktop_see_and_repeat_each_others_choice(self) -> None:
        with self.ready() as fx:
            offer = self.offers()["approve_plan"]
            given = fx.choose("approve")
            self.assertEqual(self.recorded(self.api.post(PLAN, body(offer)), 200)["decision_id"], given["decision_id"])
            self.assertTrue(fx.build()["ok"])
        with self.ready() as fx:
            given = self.recorded(self.api.post(PLAN, body(self.offers()["approve_plan"])))
            self.assertEqual(fx.choose("approve")["decision_id"], given["decision_id"])
            self.assertEqual(len(fx.decisions()), 1)
            self.assertTrue(fx.build()["ok"])

    def test_a_moved_plan_or_period_is_a_conflict_and_records_nothing(self) -> None:
        with self.ready() as fx:
            stale = self.offers()["approve_plan"]
            fx.policy("auto")
            check_questions()
            self.assertEqual(self.offers(warm=True), {})
            fx.policy("ask")
            check_questions()
            self.refused(self.api.post(PLAN, body(stale)), 409, "conflict")
            fresh = self.offers(warm=True)["approve_plan"]
            self.assertNotEqual(self.facts(fresh)["period"], self.facts(stale)["period"])
            for name, value in (("digest", "0" * 64), ("question", "e_0123456789ab"), ("option", "approve_design")):
                with self.subTest(pin=name):
                    self.refused(self.api.post(PLAN, {**body(fresh), name: value}), 409, "conflict")
            self.assertEqual(fx.decisions(), [])

    def test_a_new_request_not_a_draft_edit_drops_the_served_offer_on_a_warm_cache(self) -> None:
        with self.ready() as fx:
            before = self.offers()
            self.assertTrue(before)
            (fx.dir / "acceptance.md").write_text("changed after the handoff\n", encoding="utf-8")
            check_questions()
            self.assertEqual(self.offers(warm=True), before)
            record_start(pr.WS, "acme/svc", define="t_new")
            check_questions()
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
                    check_questions()
                    offers = self.offers(warm=True)
                    self.assertEqual([*offers], ["approve_plan", "hold_plan", "change_plan"])
                    with mock.patch.object(plan_review, "observe_plan", side_effect=AssertionError("a healthy hit reads again")):
                        self.assertEqual(self.offers(warm=True), offers)
                    replaced(private, away, make)
                    check_questions()
                    self.assertEqual((fx.status()["state"], self.offers(warm=True), self.offers()), ("not_ready", {}, {}))
                    private.unlink()
                    check_questions()
                    if not name:
                        self.assertEqual((fx.status()["state"], list(self.offers(warm=True))), ("awaiting", list(offers)), "absent is healthy")
                        make(private)
                        check_questions()
                        self.assertEqual(self.offers(warm=True), {})
                        private.unlink()
                    away.rename(private)
                    check_questions()
                    files = self.stored(fx)
                    self.assertEqual((list(self.offers(warm=True)), self.stored(fx)), (list(offers), files))
            replaced(private, away, lambda p: p.symlink_to(away))
            check_questions()
            with mock.patch.object(run_files, "_walk_entries", side_effect=AssertionError("a linked inventory was walked")):
                for _ in range(2):
                    self.assertEqual(self.offers(warm=True), {})
            pr._board("UPDATE tasks SET body = 'edited' WHERE id = ?", fx.card)
            check_questions()
            self.assertEqual((fx.status()["state"], [*self.offers(warm=True)]), ("not_ready", []), "a Card edit cannot lift the barrier")

    def test_a_failed_inventory_read_is_forgotten_by_the_next_healthy_one(self) -> None:
        """A warm projection cannot bypass the actual inventory read at confirmation."""
        for older in (False, True):
            for at in (None, 1, 2):
                with self.subTest(older=older, at=at), self.ready() as fx:
                    if older:
                        pr._board("UPDATE tasks SET body = 'edited' WHERE id = ?", fx.card)
                    private = fx.dir / "holdout"
                    (private / "s1.md").write_text("Private steps.\n", encoding="utf-8")
                    check_questions()
                    sent = body(self.offers(warm=True)["approve_plan"])
                    failed = mock.Mock(side_effect=PermissionError(13, "denied", "/secret/s1.md"))
                    with interrupted_listing(private, failed, at) as seen:
                        # The submitted version did not change. The safety check is unavailable.
                        self.refused(self.api.post(PLAN, sent), 503, "store_unavailable")
                        self.assertGreaterEqual(len(seen), at or 1)
                    self.assertEqual(fx.decisions(), [])
                    _restart()
                    check_questions()
                    self.recorded(self.api.post(PLAN, body(self.offers(warm=True)["approve_plan"])))

    def test_a_linked_or_conflicting_inventory_blocks_even_an_unstamped_card_on_a_warm_cache(self) -> None:
        with pr._owner() as fx:
            card = fx.start()
            fx.write(approach="Copy, then switch. See late-count.md.")
            fx.complete(card)
            pr._board("UPDATE tasks SET body = 'edited' WHERE id = ?", card)
            fx.policy("ask")
            check_questions()
            private, away = fx.dir / "holdout", fx.dir / "away"
            private.rename(away)
            private.symlink_to(away)
            check_questions()
            self.assertEqual((fx.status()["state"], self.offers(warm=True)), ("not_ready", {}))
            private.unlink()
            away.rename(private)
            for _ in range(2):
                check_questions()
                self.assertEqual([*self.offers(warm=True)], ["approve_plan", "hold_plan", "change_plan"])
                (private / "late-count.md").write_text("Private steps.\n", encoding="utf-8")
                check_questions()
                self.assertEqual((fx.status()["state"], self.offers(warm=True)), ("not_ready", {}))
                (private / "late-count.md").unlink()

    def test_a_build_of_another_repository_keeps_the_plan_waiting(self) -> None:
        def seen(warm: bool = True) -> tuple[list[str], set[str], list[str], int, int]:
            offers, items = self.offers(warm=warm), self.api.items("plan_decision", warm=warm)
            return ([*offers], {self.facts(a)["slug"] for a in offers.values()}, [i["repo"] for i in items],
                    self.api.get(f"/v2/workstreams/{pr.WS}", warm=warm)["needs_you_count"],
                    self.api.get("/v2/inbox", warm=warm)["summary"]["need_you_count"])

        waits, none = (["approve_plan", "hold_plan", "change_plan"], {"acme-svc"}, ["acme/svc"], 1, 1), ([], set(), [], 0, 0)
        with self.ready() as fx:
            before = self.offers()
            _register_other(fx.home, OTHER)
            build_of(OTHER, pr.WS)
            self.assertEqual((seen(), seen(warm=False), self.offers()), (waits, waits, before))
            self.assertFalse(fx.build()["ok"])
            fx.policy("auto")
            check_questions()
            self.assertEqual(seen(), none)
            fx.owner("policy", OTHER, "--set", "ask")  # the newest Card's Repository asks, the plan's does not
            self.assertEqual(seen(), none)
            fx.policy("ask")
            check_questions()
            self.assertEqual(seen(), waits)
            self.recorded(self.api.post(PLAN, body(self.offers(warm=True)["approve_plan"])))
            self.assertEqual((fx.status()["state"], seen()), ("approved", none))

    def test_a_workstream_two_repositories_started_offers_no_plan(self) -> None:
        with self.ready() as fx:
            sent = body(self.offers()["approve_plan"])
            _register_other(fx.home, OTHER)
            fx.owner("policy", OTHER, "--set", "ask")
            record_start(pr.WS, OTHER, define="t_other")
            check_questions()
            self.assertEqual((self.offers(warm=True), self.api.items("plan_decision")), ({}, []))
            self.refused(self.api.post(PLAN, sent), 409, "conflict")
            self.assertEqual(fx.decisions(), [])

    def test_a_change_request_reaches_define_once_and_a_failed_delivery_can_be_finished(self) -> None:
        from factonio.orchestrator import plan_revision

        with self.ready() as fx:
            why = "Add a rollback step."
            offer = self.offers()["change_plan"]
            sent = dict(body(offer), note=why)
            with mock.patch.object(plan_revision, "_create", side_effect=OSError("/home/x/kanban.db")):
                res = self.api.post(PLAN, sent)
            pending = self.recorded(res)
            self.assertNotIn("/home/", res.text)
            self.assertIn("pending", pending["message"])
            self.assertEqual((fx.revisions(), self.offers(warm=True)), ([], {}))
            self.assertEqual(fx.decisions()[0]["note"], why)
            self.refused(self.api.post(PLAN, dict(sent, note="Something else.")), 409, "conflict")
            self.assertIn("pending", self.recorded(self.api.post(PLAN, sent), 200)["message"])
            request = next(e for e in ledger.read(pr.WS) if e.type == "action.requested" and e.cause == pending["decision_id"])
            actions.run(request)
            actions.run(request)
            done = self.recorded(self.api.post(PLAN, sent), 200)
            [(card_id, text)] = fx.revisions()
            self.assertEqual(done["decision_id"], pending["decision_id"])
            self.assertIn(card_id, done["message"])
            self.assertIn(why, text)
            self.assertEqual((len(fx.revisions()), len(fx.decisions()), self.offers(warm=True)), (1, 1, {}))

    def test_a_request_that_was_not_delivered_goes_through_whatever_the_setting_says_later(self) -> None:
        """The owner said it once. Their words reach Define; they are neither lost nor asked for again."""
        from factonio.orchestrator import plan_revision

        for later in (("auto",), ("auto", "ask")):
            with self.subTest(later=later), self.ready() as fx:
                first = self.offers()["change_plan"]
                with mock.patch.object(plan_revision, "_create", side_effect=OSError):
                    pending = self.recorded(self.api.post(PLAN, dict(body(first), note="Add a rollback step.")))
                self.assertIn("pending", pending["message"])
                for value in later:
                    fx.policy(value)
                    check_questions()
                    self.assertEqual(self.offers(warm=True), {})
                    self.assertEqual(self.api.items("plan_decision"), [])
                self.assertEqual(fx.revisions(), [])
                actions.run(next(e for e in ledger.read(pr.WS) if e.type == "action.requested" and e.cause == pending["decision_id"]))
                check_questions()
                [(_, text)] = fx.revisions()
                self.assertIn("Add a rollback step.", text)
                self.assertEqual((len(fx.decisions()), self.offers(warm=True)), (1, {}))
                for option in ("approve_plan", "hold_plan"):
                    self.refused(self.api.post(PLAN, dict(body(first), option=option)), 409, "conflict")

    def test_an_unreadable_document_is_unavailable_and_a_replaced_one_a_conflict(self) -> None:
        from factonio.projections import plan_source

        with self.ready() as fx:
            offer = self.offers()["approve_plan"]
            sent = body(offer)
            real = plan_source.read_private
            for name in ("spec.md", "acceptance.md"):
                path = plan_source.contract_version_path(pr.WS, self.facts(offer)["documents"][name])

                def denied(root: Path, file: Path, limit: int, target: Path = path) -> bytes:
                    if file == target:
                        raise PermissionError(13, "Permission denied", f"/home/x/{file.name}")
                    return real(root, file, limit)

                with self.subTest(name=name):
                    with mock.patch.object(plan_source, "read_private", side_effect=denied):
                        self.refused(self.api.post(PLAN, sent), 503, "store_unavailable")
                    kept = path.with_suffix(".kept")
                    path.rename(kept)
                    self.refused(self.api.post(PLAN, sent), 503, "store_unavailable")
                    path.symlink_to(kept)
                    self.refused(self.api.post(PLAN, sent), 503, "store_unavailable")
                    path.unlink()
                    kept.rename(path)
                    check_questions()
                    sent = body(self.offers()["approve_plan"])
            self.assertEqual(fx.decisions(), [])
            self.recorded(self.api.post(PLAN, sent))
            record_start(pr.WS, "acme/svc", define="t_new")
            self.assertEqual(fx.status()["state"], "not_ready")

    def test_feedback_that_cannot_be_checked_is_unavailable_and_unsafe_feedback_invalid(self) -> None:
        from factonio.foundation import run_files
        from factonio.orchestrator import plan_revision

        with self.ready() as fx:
            sent = dict(body(self.offers()["change_plan"]), note="Add a rollback step.")
            with mock.patch.object(run_files, "private_names", side_effect=OSError("/home/x")):
                self.refused(self.api.post(PLAN, sent), 503, "store_unavailable")
            with mock.patch.object(plan_revision, "original_brief", side_effect=OSError("/home/x/ledger.db")):
                self.refused(self.api.post(PLAN, sent), 503, "store_unavailable")
            (fx.dir / "holdout" / "ledger-secret.md").write_text("Private steps.\n", encoding="utf-8")
            self.assertNotIn("secret", self.refused(self.api.post(PLAN, {**sent, "note": "Run ledger-secret.md."}), 422, "invalid_request"))
            self.assertEqual(fx.decisions(), [])
            done = self.recorded(self.api.post(PLAN, sent))
            self.assertIn(fx.revisions()[0][0], done["message"])
            self.assertEqual((len(fx.decisions()), len(fx.revisions())), (1, 1))

    def simultaneous(self, option: str, point: str | None) -> None:
        with self.subTest(option=option, point=point), self.ready() as fx, ThreadPoolExecutor(4) as pool:
            sent = dict(body(self.offers()[option]), note="Add a rollback step.")
            start = Barrier(4, timeout=15)

            def press() -> Any:
                start.wait()
                return self.api.post(PLAN, sent)

            if point:
                stopped, release = Event(), Event()
                target = ledger if point == "read" else plan_review
                read = getattr(target, point)

                def paused(*args: Any, **kw: Any) -> Any:
                    value = read(*args, **kw)
                    if not stopped.is_set():
                        stopped.set()
                        self.assertTrue(release.wait(15))
                    return value

                with mock.patch.object(target, point, paused):
                    first = pool.submit(self.api.post, PLAN, sent)
                    try:
                        self.assertTrue(stopped.wait(15))
                        results = [self.api.post(PLAN, sent) for _ in range(3)]
                    finally:
                        release.set()
                    results.append(first.result(15))
            else:
                results = [p.result(30) for p in [pool.submit(press) for _ in range(4)]]
            self.assertEqual(sorted(r.status_code for r in results), [200, 200, 200, 201], [r.text for r in results])
            [row] = fx.decisions()
            self.assertEqual({self.recorded(r, r.status_code)["decision_id"] for r in results}, {row["id"]})
            self.assertEqual(len(fx.revisions()), int(option == "change_plan"))

    def test_simultaneous_confirmations_record_one_decision(self) -> None:
        for option in ("approve_plan", "change_plan"):
            self.simultaneous(option, None)

    def test_a_confirmation_that_overlaps_the_recording_replays_it(self) -> None:
        for point in ("observe_plan", "read"):
            for option in ("approve_plan", "change_plan"):
                self.simultaneous(option, point)

    def test_a_plan_that_really_changes_during_a_confirmation_records_nothing(self) -> None:
        for name in ("document", "producer"):
            with self.subTest(name=name), self.ready() as fx:
                sent = body(self.offers()["approve_plan"])
                read = plan_review.observe_plan
                calls = iter(range(10))

                def moved(*args: Any, name: str = name, read: Any = read, calls: Iterator[int] = calls) -> Any:
                    plan = read(*args)
                    if next(calls) == 0:
                        if name == "document":
                            from tests._repo_fixtures import complete_define
                            complete_define(pr.WS, fx.card, seeded=pr.migration("Switch later."))
                        else:
                            record_start(pr.WS, "acme/svc", define="t_new")
                    return plan

                with mock.patch.object(plan_review, "observe_plan", moved):
                    self.refused(self.api.post(PLAN, sent), 409, "conflict")
                self.refused(self.api.post(PLAN, sent), 409, "conflict")
                self.assertEqual(fx.decisions(), [])

    def test_a_ledger_that_stays_unreadable_records_nothing(self) -> None:
        with self.ready() as fx:
            sent = body(self.offers()["approve_plan"])
            with mock.patch.object(ledger, "read", side_effect=ledger.LedgerUnavailable("/home/x/ledger.db")):
                for _ in range(4):
                    self.refused(self.api.post(PLAN, sent), 503, "store_unavailable")
            self.assertEqual(fx.decisions(), [])

    def test_a_failure_before_the_write_records_nothing_and_one_during_it_stays_unknown(self) -> None:
        with self.ready() as fx:
            sent, read = body(self.offers()["approve_plan"]), ledger.read
            for torn in (0, 1):  # the question, then its recorded plan
                calls = iter(range(9))

                def rows(*args: Any, torn: int = torn, calls: Iterator[int] = calls) -> Any:
                    if next(calls) == torn:
                        raise ledger.LedgerUnavailable("/home/x/ledger.db changed")
                    return read(*args)
                with self.subTest(torn=torn), mock.patch.object(ledger, "read", rows):
                    self.assertIn("could not be confirmed",
                                  self.refused(self.api.post(PLAN, sent), 503, "store_unavailable"))
                    self.assertEqual(fx.decisions(), [])
            write = ledger.append
            for landed, error in ((False, sqlite3.OperationalError), (False, RuntimeError), (True, sqlite3.OperationalError)):

                def lost(*args: Any, landed: bool = landed, error: Any = error, **kwargs: Any) -> Any:
                    if landed:
                        write(*args, **kwargs)
                    raise error("/home/x/ledger.db")
                with self.subTest(landed=landed, error=error), mock.patch.object(ledger, "append", lost):
                    message = self.refused(self.api.post(PLAN, sent), 503, "store_unavailable")
                    self.assertIn("could not be confirmed", message)
                    self.assertIn("Check the Decision Trail", message)
                    self.assertEqual(len(fx.decisions()), int(landed))
            self.assertEqual(self.recorded(self.api.post(PLAN, sent), 200)["decision_id"], fx.decisions()[0]["id"])

    def test_a_request_keeps_its_decision_whatever_stops_its_delivery(self) -> None:
        from factonio.orchestrator import plan_revision

        with self.ready() as fx:
            sent = dict(body(self.offers()["change_plan"]), note="Add a rollback step.")
            with mock.patch.object(plan_revision, "_create", side_effect=RuntimeError("/home/x")):
                pending = self.recorded(self.api.post(PLAN, sent))
            self.assertEqual(pending["decision_id"], fx.decisions()[0]["id"])
            self.assertIn("pending", pending["message"])
            self.assertNotIn("/home/", pending["message"])
            actions.run(next(e for e in ledger.read(pr.WS) if e.type == "action.requested" and e.cause == pending["decision_id"]))
            done = self.recorded(self.api.post(PLAN, sent), 200)
            self.assertEqual(done["decision_id"], pending["decision_id"])
            self.assertIn(fx.revisions()[0][0], done["message"])

    def test_a_forged_human_row_approves_nothing(self) -> None:
        with self.ready() as fx:
            res = self.api.post("/trail/decisions", {"decision": "plan_decision", "workstream": pr.WS, "phase": "define",
                                                    "why": "Approved.", "confirmed": True})
            self.assertEqual(res.status_code, 422, res.text)
            self.assertEqual(fx.status()["state"], "awaiting")
            self.assertFalse(fx.build()["ok"])

    def test_the_body_is_exactly_the_pins_inputs_and_true(self) -> None:
        with self.ready() as fx:
            offers = self.offers()
            good, ask = body(offers["approve_plan"]), body(offers["change_plan"])
            bad: list[Any] = [{k: v for k, v in good.items() if k != omit} for omit in good]
            bad.extend([{**good, "actor": "human"}, {**good, "confirmed": 1}, {**good, "confirmed": "true"},
                        {**good, "question": True}, {**good, "question": "1"}, {**good, "option": 0.0},
                        {**good, "digest": good["digest"][:12]}, {**good, "digest": good["digest"] + "\n"},
                        {**good, "why": "x"}, {**good, "note": None}, {**good, "idempotency_key": "k"},
                        {**good, "stream": "../x"}, {**good, "stream": " "}, {**good, "stream": "a\x00b"}, ask,
                        {**ask, "note": "  \n"}, {**ask, "note": "x" * 4001}, {**ask, "note": "a\x00b"}, [], None, "x"])
            for sent in bad:
                with self.subTest(sent=sent):
                    self.refused(self.api.post(PLAN, sent), 422, "invalid_request")
            raw = json.dumps(good)
            for text in (raw[:-1] + ', "confirmed": true}', raw.replace('"confirmed": true', '"confirmed": NaN'), "{nope"):
                self.refused(self.api.client.post(f"{API}{PLAN}", content=text), 422, "invalid_request")
            self.refused(self.api.post(PLAN, {**good, "stream": "no-such-workstream"}), 409, "conflict")
            self.assertEqual(fx.decisions(), [])

    def test_an_unreadable_ledger_is_unavailable_not_a_conflict(self) -> None:
        with self.ready():
            sent = body(self.offers()["approve_plan"])
            with mock.patch.object(ledger, "read", side_effect=OSError("/home/x/ledger.db")):
                self.assertIn("could not be confirmed", self.refused(self.api.post(PLAN, sent), 503, "store_unavailable"))


class TestPromiseGate(_Case):
    @staticmethod
    def amend(stream: str, card_id: str, reason: str) -> None:
        ledger.append(stream, lambda _: [
            ledger.New("action.requested", "orchestrator", dict(kind="amendment", reason=reason, unit="u1")),
            ledger.New("action.settled", "system", dict(outcome="done", result={"card_id": card_id}), cause=ledger.PREVIOUS),
        ])

    @contextlib.contextmanager
    def waiting(self, reason: str = "approach", **kw: Any) -> Iterator[Any]:
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            at_limit()
            _seed([_define_card()], {})
            card = amendment_card(D1, reason, status="blocked", **kw)
            card["body"] = card["body"].replace("Card\n", f"Card\n- Repository: `{REPO}`\n", 1)
            from factonio.config.config import run_data_dir
            self.original = ra.promise_digest(SPEC)
            self.proposal = checked(greeting("greets twice"))
            card["body"] = card["body"].replace("e" * 64, self.original)
            _seed([card], {})
            self.amend(WS, card["id"], reason)
            (run_data_dir(WS) / "definition.json").write_text(json.dumps(greeting("greets twice")))
            self.block(QUESTION)
            yield home

    def block(self, question: str, status: str = "blocked", card_id: str = "t_am", stream: str = WS) -> None:
        with contextlib.closing(_db()) as conn, conn:
            conn.execute("UPDATE tasks SET status = ?, block_kind = 'needs_input' WHERE id = ?", (status, card_id))
            conn.execute("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'blocked', ?, 99)",
                         (card_id, json.dumps({"reason": question, "kind": "needs_input"})))

        repair_question(stream, card_id)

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
                shown = ra.promise_text(self.proposal)
                self.assertIn(f"Before:\n{ra.promise_text(SPEC)}\n\nAfter (proposed promise):\n{shown}", item["intervention"]["why"])
                self.assertNotIn(self.original, offer["consequence_label"])
                self.assertEqual(item["sentence"], "Approve this change to the promised behaviour?")
                [unit] = self.api.get(f"/v2/workstreams/{WS}")["units"]
                self.assertEqual((item["card_id"], item["unit_key"]), ("t_am", unit["key"]))
                self.assertEqual((unit["activity"], unit["need"]), ("needs_you", {"item_id": item["id"], "kind": "decision"}))
                q = repair_question(WS, "t_am").asked
                self.assertEqual((q.data["facts"]["promise"], q.data["facts"]["proposed"]), (shown, ra.promise_digest(self.proposal)))
                self.assertEqual((offer["pins"]["question"], q.data["facts"]["unit"], q.data["facts"]["original"]),
                                 (q.id, "u1", self.original))
                note = "The new wording is right."
                done = self.recorded(self.api.post(PROMISE, dict(body(offer), note=note)))
                [row] = self.made()
                self.assertEqual((row.id, row.actor, row.data["note"], row.cause), (done["decision_id"], "owner", note, q.id))
                self.assertTrue(ra.promise_approved(ledger.read(WS), card_id="t_am", workstream=WS, unit="u1",
                                                    digest=self.original, proposed=ra.promise_digest(self.proposal)))
                self.assertEqual((self.offers(warm=True), self.api.items("reply_blocked")), ({}, []))
                self.refused(self.api.post(PROMISE, dict(body(offer), note="again")), 409, "conflict")
                self.refused(self.api.post(PROMISE, body(offers["keep_promise"])), 409, "conflict")
                self.assertEqual(self.made(), [row])

    def test_a_changed_promise_cannot_be_approved_on_the_previous_terms(self) -> None:
        from factonio.config.config import spec_file_path

        with self.waiting():
            offer = self.offers()["approve_promise"]
            changed = greeting("says goodbye")
            self.assertNotEqual(ra.promise_digest(self.proposal), ra.promise_digest(checked(changed)))
            spec_file_path(WS).with_name("definition.json").write_text(json.dumps(changed))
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
            before = self.offers()
            self.assertEqual(set(before), {"approve_promise", "keep_promise"})
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("UPDATE tasks SET body = replace(body, ?, 'short') WHERE id = 't_am'", (self.original,))
            check_questions()
            self.assertEqual(self.offers(), before)
            record_start(WS, REPO, define="another")
            check_questions()
            self.assertEqual((len(self.api.items("reply_blocked")), self.offers()), (1, {}))

    def test_amendments_of_two_repositories_each_keep_their_own_approval(self) -> None:
        def served() -> dict[str, dict[str, Any]]:
            items = self.api.items("decision", warm=True)
            asks = {e.id: e.data for stream in (WS, other) for e in ledger.read(stream) if e.type == "decision.asked"}
            inbox = {}
            for item in items:
                [offer] = [a for a in item["actions"] if a["pins"]["option"] == "approve_promise"]
                asked = asks[offer["pins"]["question"]]
                cid = asked["facts"]["card_id"]
                self.assertEqual((item["repo"], asked["repo"]), (repos[cid], repos[cid].replace("/", "-")))
                inbox[cid] = offer
            for stream, cid in ((WS, "t_am"), (other, "t_other")):
                detail = self.api.get(f"/v2/workstreams/{stream}", warm=True)
                self.assertEqual(detail["needs_you_count"], int(cid in inbox))
            return inbox

        from tests._repo_fixtures import seed_plan
        from factonio.config.config import run_data_dir
        other = "other-greeting"
        repos = {"t_am": REPO, "t_other": OTHER}
        with self.waiting() as home:
            first = self.offers()["approve_promise"]
            _register_other(home, OTHER)
            from tests._repo_fixtures import known_workstream
            known_workstream(other)
            seed_plan(other, greeting(), repository=OTHER, card="t_def_other")
            card = amendment_card(D1, "approach", status="blocked", cid="t_other", workstream=other)
            card["body"] = card["body"].replace("Card\n", f"Card\n- Repository: `{OTHER}`\n", 1).replace("e" * 64, self.original)
            _seed([card], {})
            pr._board("UPDATE tasks SET tenant = ? WHERE id = 't_other'", other)
            self.amend(other, "t_other", "approach")
            (run_data_dir(other) / "definition.json").write_text(json.dumps(greeting("greets twice")))
            self.block("May the other promise change?", card_id="t_other", stream=other)
            inbox = served()
            self.assertEqual(set(inbox), set(repos))
            self.assertEqual(inbox["t_am"], first)
            for card_id, left in (("t_other", {"t_am"}), ("t_am", set())):
                self.recorded(self.api.post(PROMISE, dict(body(inbox[card_id]), note="The new wording is right.")))
                self.assertEqual(set(served()), left)
            for stream, cid in ((other, "t_other"), (WS, "t_am")):
                self.assertEqual([r.cause for r in ledger.read(stream) if r.type == "decision.made"], [inbox[cid]["pins"]["question"]])

    def test_a_later_build_of_any_repository_changes_no_approval(self) -> None:
        for repo in (REPO, OTHER):
            with self.subTest(repo=repo), self.waiting() as home:
                before = self.offers()
                if repo == OTHER:
                    _register_other(home, OTHER)
                build_of(repo, WS)
                self.assertEqual((self.offers(warm=True), self.offers()), (before, before))
                self.assertEqual([i["repo"] for i in self.api.items("decision")], [REPO])
                check_questions()
                before = self.offers()
                self.assertEqual(set(before), {"approve_promise", "keep_promise"})
                stamp = f"- Repository: `{REPO}`\n"
                for bad in ("", "- Repository: `acme/none`\n", f"- Repository: `{OTHER.upper()}`\n", stamp * 2,
                            f"{stamp}- Repository: `{OTHER}`\n"):
                    with self.subTest(stamp=bad), contextlib.closing(_db()) as conn:
                        [(text,)] = conn.execute("SELECT body FROM tasks WHERE id = 't_am'").fetchall()
                        with conn:
                            conn.execute("UPDATE tasks SET body = ? WHERE id = 't_am'", (text.replace(stamp, bad),))
                        check_questions()
                        self.assertEqual((len(self.api.items("reply_blocked")), self.offers()), (0, before))
                        with conn:
                            conn.execute("UPDATE tasks SET body = ? WHERE id = 't_am'", (text,))
                        self.assertEqual(self.offers(), before)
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
            question = mo.limit_question(pins["question"])
            self.assertEqual(pins["digest"], question.asked.data["digest"])
            terms = question.asked.data["facts"]["terms"]
            self.assertEqual((pins["question"], terms["source_card_id"], terms["old_head_sha"], terms["target_base_sha"],
                              terms["count_used"], mo.core.CAP, terms["change"]["change_id"], terms["unit"]),
                             (request_id, source, fx.ref(mo.BRANCH), fx.ref("main"), 2, 2, mo.PR, "u1"))
            self.assertTrue(item["unit_key"])
            self.assertEqual(item["card_id"], source)
            for text in (request_id, source, fx.ref(mo.BRANCH)[:12], fx.ref("main")[:12], f"{mo.REPO}#{mo.PR}", WS):
                self.assertIn(text, item["context"])
            before = (len(mo.cards()), mo.retries())
            sent = dict(body(offers["grant"]), note="One more is fine.")
            done = self.recorded(self.post(fx, sent))
            self.assertEqual((len(mo.cards()), mo.retries()), before)
            self.assertEqual(self.offers(warm=True), {})
            row = mo.limit_question(request_id).end
            self.assertEqual((row.id, row.actor, row.data["note"]), (done["decision_id"], "owner", "One more is fine."))
            self.assertEqual(self.recorded(self.post(fx, sent), 200)["decision_id"], done["decision_id"])
            self.refused(self.post(fx, dict(sent, note="Other words.")), 409, "conflict")
            self.refused(self.post(fx, dict(body(offers["decline"]), note="No.")), 409, "conflict")
            self.assertEqual(mo.answer(request_id, "grant", fx=fx, note=sent["note"]), done["decision_id"])
            self.assertEqual(mo.answers(request_id), ["grant"])
            self.assertTrue(mo.ask(fx, "mo-3", card_id=source)["ok"])
            self.assertFalse(mo.ask(fx, "mo-again", card_id=source)["ok"])

    def test_a_decline_admits_none_and_a_cli_answer_is_repeated(self) -> None:
        with self.asked() as (fx, source, request_id):
            offers = self.offers()
            given = mo.answer(request_id, "decline", fx=fx)
            self.assertEqual(self.offers(warm=True), {})
            self.assertEqual(self.recorded(self.post(fx, body(offers["decline"])), 200)["decision_id"], given)
            self.assertIn("declined", mo.ask(fx, "mo-3", card_id=source)["error"])

    def test_a_moved_base_or_other_pins_grant_nothing(self) -> None:
        with self.asked() as (fx, _, _):
            offer = self.offers()["grant"]
            for name, value in (("count_used", 1), ("cap", 3), ("head_sha", "0" * 40), ("base_sha", "0" * 40), ("change_id", 9),
                                ("source_card_id", "t_b1"), ("terms_digest", "0" * 64), ("unit", None)):
                with self.subTest(pin=name):
                    self.refused(self.post(fx, {**body(offer), name: value}), 422, "invalid_request")
            self.refused(self.post(fx, dict(body(offer), question="e_000000000000")), 409, "conflict")
            self.refused(self.post(fx, dict(body(offer), digest="0" * 64)), 409, "conflict")
            self.refused(self.post(fx, body(offer, "ok")), 422, "invalid_request")
            with mock.patch("factonio.repos._run_gh", side_effect=OSError("/home/x")):
                self.refused(self.api.post(LIMIT, dict(body(offer), note="ok")), 503, "store_unavailable")
            fx.move_base({"moved.txt": "m\n"})
            self.refused(self.post(fx, dict(body(offer), note="ok")), 409, "conflict")
            self.assertEqual([e for e in ledger.read(WS) if e.type == "decision.made"], [])

    def test_a_board_that_cannot_be_read_is_unavailable_and_a_closed_workstream_a_conflict(self) -> None:
        from factonio.orchestrator import guards

        with self.asked() as (fx, _, _):
            sent = [dict(body(self.offers()[choice]), note="ok") for choice in ("grant", "decline")]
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
            self.assertEqual([e for e in ledger.read(WS) if e.type == "decision.made"], [])
            self.recorded(self.post(fx, sent[0]))

    def test_an_unreadable_plan_or_design_is_unavailable_and_a_waiting_one_a_conflict(self) -> None:
        from factonio.orchestrator import plan_checkpoint, plan_design
        from factonio.foundation.confined_fs import NotRegularFile
        from factonio.verification.plan_review import DesignFacts, PlanRefused, PlanUnavailable

        with self.asked() as (fx, _, _):
            offer = dict(body(self.offers()["grant"]), note="ok")
            mo._set_repo_field(mo.limit_question(offer["question"]).asked.data["repo"], plan_approval="ask", plan_approval_period="a" * 32)
            plan = mock.patch.object(plan_checkpoint.facade(), "current_plan", side_effect=PlanUnavailable("Unreadable."))
            with plan:
                self.refused(self.post(fx, offer), 503, "store_unavailable")
            with mock.patch.object(plan_checkpoint.facade(), "current_plan", side_effect=PlanRefused("It waits.")):
                self.refused(self.post(fx, offer), 409, "conflict")
            admitted = mock.patch.object(plan_design, "approved_plan", return_value=(mock.Mock(units=("u1",)), None))
            for error, status, code in ((PlanUnavailable("Unreadable."), 503, "store_unavailable"),
                                        (PlanRefused("It waits."), 409, "conflict")):
                with admitted, mock.patch.object(plan_design, "design_for_build", side_effect=error):
                    self.refused(self.post(fx, offer), status, code)
            design = DesignFacts("t_d", "done", "define", None, (), version=None, follows_define=True, key="0" * 12)
            directory = plan_design._directory(WS, design.key)
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "DESIGN.md").write_text("A design")
            for failure, unknown in ((PermissionError(13, "x"), True), (FileNotFoundError(), False), (NotRegularFile(), False)):
                with mock.patch.object(plan_design, "read_confined", side_effect=failure), self.assertRaises(PlanRefused) as got:
                    plan_design._files(WS, design)
                self.assertEqual(isinstance(got.exception, PlanUnavailable), unknown)
            self.assertEqual([e for e in ledger.read(WS) if e.type == "decision.made"], [])


if __name__ == "__main__":
    unittest.main()
