"""Verify round reuse (#583): the pure decision (`verification.pause.round_decision` / `round_identity`) and the
CLI / tool surfaces for repeats, real differences, retired rounds and unreadable stores."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import unittest
from typing import Any, Optional
from unittest import mock

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo
from tests._repo_fixtures import _cli, _tools, _trail_rows

from factonio.verification.pause import ROUND_IDENTITY_FIELD, round_decision, round_identity

HEAD = "a" * 40
WS = "ws-reuse"
FACTS = {"repo": "acme/svc", "workstream": WS, "unit": "api", "pr_number": None, "branch": "feat",
         "base_branch": "main", "head_sha": HEAD, "rigor": "standard", "models": [{"model": "m"}]}
KEY = round_identity(FACTS)


def _row(rid: str, ids: tuple[Optional[str], ...] = ("c1", "b1"), *, key: Any = KEY, **extra: Any) -> dict[str, Any]:
    evidence: dict[str, Any] = {"pr_number": None, "branch": "feat", "head_sha": HEAD, "unit": "api",
                                "verify_code_task_id": ids[0], "verify_behavior_task_id": ids[1], "rigor": "standard"}
    if key is not None:
        evidence[ROUND_IDENTITY_FIELD] = key
    evidence.update(extra)
    return {"id": rid, "card_id": "", "evidence": evidence, "is_superseded": False}


def _cards(status: str = "ready", **overrides: str) -> dict[str, dict[str, Any]]:
    ids = ("c1", "b1", "c2", "b2", "s1", "s2")
    return {i: {"status": overrides.get(i, status), "workstream": WS} for i in ids}


def _decide(rows: list[dict[str, Any]], cards: dict[str, dict[str, Any]], live: tuple[Any, ...] = (),
            build: Optional[str] = None, identity: Any = KEY) -> dict[str, Any]:
    request = {"workstream": WS, "unit": "api", "pr_number": None, "branch": "feat", "head_sha": HEAD,
               "build": build, "identity": identity}
    return round_decision(request, rows, cards, list(live))


class TestRoundIdentity(unittest.TestCase):
    def test_equivalent_spellings_match_and_any_real_difference_does_not(self):
        assert KEY is not None
        self.assertTrue(KEY["key"].startswith("v1:"))
        self.assertEqual(KEY["base_branch"], "main")
        self.assertEqual(round_identity({**FACTS, "repo": "ACME/svc", "head_sha": HEAD.upper(),
                                         "base_branch": " main "}), KEY)
        for change in ({"base_branch": "release"}, {"unit": None}, {"unit": "web"}, {"rigor": "high"},
                       {"branch": "other"}, {"workstream": "ws-other"}, {"models": [{"model": "n"}]},
                       {"branch": None, "pr_number": 7}, {"head_sha": "b" * 40}, {"specialists": []}):
            with self.subTest(change=change):
                other = round_identity({**FACTS, **change})
                self.assertIsNotNone(other)
                self.assertNotEqual(other, KEY)

    def test_missing_head_base_or_target_has_no_identity(self):
        for change in ({"head_sha": None}, {"head_sha": HEAD[:12]}, {"base_branch": None}, {"base_branch": "  "},
                       {"branch": None, "pr_number": None}, {"branch": None, "pr_number": True}):
            with self.subTest(change=change):
                self.assertIsNone(round_identity({**FACTS, **change}))


class TestRoundDecision(unittest.TestCase):
    def test_create_reuse_and_retire(self):
        self.assertEqual(_decide([], {}), {"action": "create"})
        live = _row("d1")
        self.assertEqual(_decide([live], _cards()), {"action": "reuse", "row": live})
        self.assertEqual(_decide([live], _cards(c1="done", b1="running"))["action"], "reuse")
        self.assertEqual(_decide([live], _cards("done", b1="archived")), {"action": "create"})
        self.assertEqual(_decide([live], {}), {"action": "create"}, "a receipt without its Cards never committed")
        self.assertEqual(_decide([live], _cards(), identity=None), {"action": "create"})

    def test_unrelated_superseded_and_retired_history_never_locks(self):
        other = _row("d0", key=round_identity({**FACTS, "rigor": "high"}))
        superseded = {**_row("d1"), "is_superseded": True}
        legacy_elsewhere = _row("d2", ("c2", "b2"), key=None, head_sha="b" * 40)
        retired = _row("d3", ("c2", "b2"))
        cards = _cards(c2="done", b2="done")
        self.assertEqual(_decide([other, superseded, legacy_elsewhere, retired], cards), {"action": "create"})
        newest = _row("d4")
        self.assertEqual(_decide([newest, other, retired], cards)["row"], newest, "a newer unrelated row hides nothing")

    def test_uncertain_matches_refuse(self):
        cases = {
            "partial roster": ([_row("d1")], {"c1": {"status": "ready", "workstream": WS}}),
            "another workstream": ([_row("d1")], {**_cards(), "b1": {"status": "ready", "workstream": "x"}}),
            "two active": ([_row("d1"), _row("d2", ("c2", "b2"))], _cards()),
            "unkeyed live": ([_row("d1", key=None)], _cards()),
            "archived required lane": ([_row("d1")], _cards(b1="archived")),
            "missing behavior lane": ([_row("d1", ("c1", None))], _cards()),
            "repeated id": ([_row("d1", ("c1", "c1"))], _cards()),
            "high without panel id": ([_row("d1", rigor="high", panel_lanes=[
                {"verify_code_task_id": "c1", "verify_behavior_task_id": "b1"},
                {"verify_code_task_id": "c2", "verify_behavior_task_id": "b2"}])], _cards()),
            "malformed roster": ([_row("d1", specialists={"reviewers": "x"})], _cards()),
            "silent missing reviewer": ([_row("d1", specialists={"reviewers": [
                {"id": "a", "role": "required", "card_id": None}]})], _cards()),
        }
        for name, (rows, cards) in cases.items():
            with self.subTest(name):
                decision = _decide(rows, cards)
                self.assertEqual(decision["action"], "refuse", decision)
                self.assertTrue(decision["why"])

    def test_specialist_roster_is_reused_as_recorded(self):
        roster = {"reviewers": [{"id": "a", "role": "required", "card_id": None, "start_error": "E: boom"},
                                {"id": "b", "role": "advisory", "card_id": "s2"}]}
        row = _row("d1", specialists=roster)
        self.assertEqual(_decide([row], _cards(s2="archived"))["action"], "reuse")
        required = _row("d1", specialists={"reviewers": [{"id": "a", "role": "required", "card_id": "s1"}]})
        self.assertEqual(_decide([required], _cards(c1="done", b1="done", s1="running"))["action"], "reuse",
                         "a last unfinished specialist keeps the round active")
        self.assertEqual(_decide([required], _cards(s1="archived"))["action"], "refuse")

    def test_orphaned_matching_cards_refuse(self):
        card = {"id": "o1", "phase": "verify-code", "unit": "api", "body": f"- Expected HEAD SHA: `{HEAD}`"}
        self.assertEqual(_decide([], {}, (card,))["action"], "refuse")
        self.assertEqual(_decide([_row("d1")], _cards(), ({**card, "id": "c1"},))["action"], "reuse")
        for change in ({"unit": "web"}, {"body": "b" * 40}, {"phase": "build"}):
            with self.subTest(change=change):
                self.assertEqual(_decide([], {}, ({**card, **change},)), {"action": "create"})

    def test_a_round_of_another_build_is_never_attached(self):
        row = {**_row("d1"), "card_id": "t_build"}
        self.assertEqual(_decide([row], _cards(), build="t_build")["action"], "reuse")
        self.assertEqual(_decide([row], _cards(), build=None)["action"], "reuse")
        self.assertEqual(_decide([row], _cards(), build="t_other")["action"], "refuse")
        self.assertEqual(_decide([_row("d1")], _cards(), build="t_build")["action"], "refuse")


class TestVerifyRoundSurfaces(unittest.TestCase):
    def setUp(self):
        self.home_cm = isolated_hermes_home(stores=True)
        self.home = self.home_cm.__enter__()
        self.addCleanup(self.home_cm.__exit__, None, None, None)
        self.repo, _, self.head = _feature_repo(self.home, harness=False)
        _register_repo(self.repo, specs=(WS,))
        self.cli = _cli()
        self.spawn = _tools()["factonio_spawn_verify"]["handler"]

    def request(self, **extra: Any) -> dict[str, Any]:
        args = {"repo": "acme/svc", "workstream": WS, "unit": "api", "branch": "feat", "head_sha": self.head, **extra}
        return json.loads(self.spawn(args))

    def tasks(self) -> list[Any]:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            return kb.list_tasks(conn, tenant=WS, include_archived=True)

    def finish(self, ids: list[str]) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            for card in ids:
                self.assertIsNotNone(kb.claim_task(conn, card))
                self.assertTrue(kb.complete_task(conn, card, summary="Reviewed", metadata={"verdict": "pass"}))

    def test_repeat_reuses_then_a_finished_round_is_replaced(self):
        first = self.request()
        self.assertTrue(first["ok"], first)
        self.assertNotIn("round_reused", first)
        code, text, err = self.cli("verify", "acme/svc", "--workstream", WS, "--unit", "api", "--branch", "feat",
                                   "--head-sha", self.head.upper())
        self.assertEqual(code, 0, err)
        self.assertIn("Reused the active Verify round (no new Cards): " + ", ".join(first["spawned_cards"]), text)
        self.assertNotIn("Spawned:", text)
        self.assertEqual(len(self.tasks()), 2)
        self.finish(first["spawned_cards"])
        fresh = self.request()
        self.assertTrue(fresh["ok"], fresh)
        self.assertNotIn("round_reused", fresh)
        self.assertFalse(set(fresh["spawned_cards"]) & set(first["spawned_cards"]))
        self.assertEqual((len(self.tasks()), len(_trail_rows("spawn_verify", WS))), (4, 2), "earlier Cards stay")

    def test_real_differences_get_their_own_round(self):
        subprocess.run(["git", "-C", str(self.repo), "branch", "trunk", "main"], check=True)
        first = self.request()
        for extra in ({"base_branch": "trunk"}, {"unit": "web"}, {"has_ui": True}):
            with self.subTest(extra=extra):
                other = self.request(**extra)
                self.assertTrue(other["ok"], other)
                self.assertNotIn("round_reused", other)
                self.assertFalse(set(other["spawned_cards"]) & set(first["spawned_cards"]))
        again = self.request(base_branch="main")
        self.assertIs(again["round_reused"], True, "the default base is the same round")
        self.assertEqual(again["spawned_cards"], first["spawned_cards"])

    def test_specialist_policy_change_gets_its_own_round(self):
        from factonio.config.config import list_repos, save_repos_store

        def reviewers(brief: str) -> None:
            repos = list_repos()
            repos["acme-svc"]["specialist_reviewers"] = [
                {"id": "maint", "name": "Maintenance", "role": "advisory", "brief": brief, "model": None}]
            save_repos_store(repos)

        reviewers("Flag duplication.")
        first = self.request()
        self.assertIs(self.request()["round_reused"], True)
        reviewers("Flag dead code.")
        changed = self.request()
        self.assertNotIn("round_reused", changed)
        self.assertNotEqual(changed["specialist_cards"], first["specialist_cards"])

    def test_unreadable_store_refuses_without_creating(self):
        self.assertTrue(self.request()["ok"])
        failing = mock.patch("factonio.orchestrator.verify_reuse.query_decisions_in_append_order",
                             side_effect=sqlite3.OperationalError("disk I/O error"))
        with failing:
            refused = self.request()
            code, text, _ = self.cli("verify", "acme/svc", "--workstream", WS, "--unit", "api", "--branch", "feat",
                                     "--head-sha", self.head, "--json")
        self.assertEqual(code, 1)
        for result in (refused, json.loads(text)):
            self.assertIs(result["ok"], False)
            self.assertEqual(result["blocked_by"], "state_unknown")
            self.assertNotIn("spawned_cards", result)
        board = mock.patch("factonio.orchestrator.verify_reuse.open_board_ro",
                           side_effect=sqlite3.DatabaseError("file is not a database"))
        with board:
            self.assertEqual(self.request()["blocked_by"], "state_unknown")
        self.assertEqual((len(self.tasks()), len(_trail_rows("spawn_verify", WS))), (2, 1))

    def test_a_pause_refuses_reuse(self):
        from factonio.orchestrator.pause_actions import pause_workstream

        self.assertTrue(self.request()["ok"])
        self.assertTrue(pause_workstream(WS)["ok"])
        code, _, err = self.cli("verify", "acme/svc", "--workstream", WS, "--unit", "api", "--branch", "feat",
                                "--head-sha", self.head)
        self.assertEqual(code, 1)
        self.assertIn("paused", err)
        self.assertEqual(len(_trail_rows("spawn_verify", WS)), 1)


if __name__ == "__main__":
    unittest.main()
