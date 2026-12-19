"""Verify round reuse (#583): the pure decision (`verification.pause.round_decision` / `round_identity`) and the
CLI / tool surfaces for repeats, real differences, retired rounds and unreadable stores."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import subprocess
import unittest
from typing import Any, Optional
from unittest import mock

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo
from tests._repo_fixtures import TWO_VENDORS, _cli, _complete, _tools, _trail_rows

from factonio.verification.pause import (
    CARD_BINDINGS_FIELD,
    CARD_LIFECYCLE_COLUMNS,
    ROUND_IDENTITY_FIELD,
    card_binding,
    pinned_base_sha,
    round_decision,
    round_identity,
    round_lane_ids,
)

HEAD = "a" * 40
BASE = "e" * 40
WS = "ws-reuse"
FACTS = {"repo": "acme/svc", "workstream": WS, "unit": "api", "pr_number": None, "branch": "feat",
         "base_branch": "main", "base_sha": BASE, "head_sha": HEAD, "rigor": "standard", "models": [{"model": "m"}]}
KEY = round_identity(FACTS)


def _row(rid: str, ids: tuple[Optional[str], ...] = ("c1", "b1"), *, key: Any = KEY, **extra: Any) -> dict[str, Any]:
    evidence: dict[str, Any] = {"pr_number": None, "branch": "feat", "head_sha": HEAD, "unit": "api",
                                "verify_code_task_id": ids[0], "verify_behavior_task_id": ids[1], "rigor": "standard"}
    if key is not None:
        evidence[ROUND_IDENTITY_FIELD] = key
    evidence.update(extra)
    evidence.setdefault(CARD_BINDINGS_FIELD, {i: f"bind-{i}" for i in round_lane_ids(evidence)})
    return {"id": rid, "card_id": "", "evidence": evidence, "is_superseded": False}


BRIEF = "f" * 64
REVIEWERS = {"s1": ("a", "required"), "s2": ("b", "advisory")}
PHASES = {"c": "verify-code", "b": "verify-behavior", "s": "verify-specialist"}


def _fact(card: str, status: str, parents: tuple[str, ...] = ()) -> dict[str, Any]:
    """The `card_facts` of an intact Card of the request's round."""
    reviewer = REVIEWERS.get(card)
    stamp = None if reviewer is None else {"reviewer_id": reviewer[0], "role": reviewer[1], "policy_revision": None,
                                          "brief_sha256": BRIEF}
    return {"binding": f"bind-{card}", "status": status, "workstream": WS, "phase": PHASES[card[0]], "unit": "api", "head_sha": HEAD,
            "pr_ref": None, "local": {"branch": "feat", "base_branch": "main"}, "panel_id": None,
            "specialist": stamp, "parents": list(parents)}


def _cards(status: str = "ready", *, parents: tuple[str, ...] = (), **overrides: str) -> dict[str, dict[str, Any]]:
    ids = ("c1", "b1", "c2", "b2", "s1", "s2")
    return {i: _fact(i, overrides.get(i, status), parents) for i in ids}


def _reviewer(rid: str, role: str, card: Optional[str], **extra: Any) -> dict[str, Any]:
    return {"id": rid, "role": role, "card_id": card, "brief_sha256": BRIEF, **extra}


def _decide(rows: list[dict[str, Any]], cards: dict[str, dict[str, Any]], live: tuple[Any, ...] = (),
            build: Optional[str] = None, identity: Any = KEY) -> dict[str, Any]:
    request = {"repo": "acme/svc", "workstream": WS, "unit": "api", "pr_number": None, "branch": "feat",
               "base_branch": "main", "head_sha": HEAD, "build": build, "identity": identity}
    return round_decision(request, rows, cards, list(live))


class TestRoundIdentity(unittest.TestCase):
    def test_equivalent_spellings_match_and_any_real_difference_does_not(self):
        assert KEY is not None
        self.assertTrue(KEY["key"].startswith("v4:"))
        self.assertEqual((KEY["base_branch"], KEY["base_sha"]), ("main", BASE))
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
                       {"base_sha": None}, {"base_sha": BASE[:12]}, {"base_sha": "unpinnable"},
                       {"branch": None, "pr_number": None}, {"branch": None, "pr_number": True}):
            with self.subTest(change=change):
                self.assertIsNone(round_identity({**FACTS, **change}))

    def test_a_pinned_base_revision_is_part_of_the_identity(self):
        pinned = round_identity({**FACTS, "base_sha": "c" * 40})
        assert pinned is not None
        self.assertEqual(pinned["base_sha"], "c" * 40)
        self.assertNotEqual(pinned["key"], KEY["key"])
        self.assertEqual(round_identity({**FACTS, "base_sha": "C" * 40}), pinned)
        self.assertNotEqual(round_identity({**FACTS, "base_sha": "d" * 40}), pinned, "a moved base is a new round")
        for receipt, pin in (({}, None), ({"status": "pass"}, None), ({"journey_base_sha": "C" * 40}, "c" * 40)):
            with self.subTest(receipt=receipt):
                self.assertEqual(pinned_base_sha(receipt), pin)
        for bad in (None, "", "c" * 12, 7):
            with self.subTest(bad=bad):
                self.assertIsNone(round_identity({**FACTS, "base_sha": pinned_base_sha({"journey_base_sha": bad})}),
                                  "a pin that cannot be read never matches anything")


class TestRoundDecision(unittest.TestCase):
    def test_create_reuse_and_retire(self):
        self.assertEqual(_decide([], {}), {"action": "create"})
        live = _row("d1")
        self.assertEqual(_decide([live], _cards()), {"action": "reuse", "row": live})
        self.assertEqual(_decide([live], _cards(c1="done", b1="running"))["action"], "reuse")
        self.assertEqual(_decide([live], _cards("done", b1="archived")), {"action": "create"})
        self.assertEqual(_decide([live], {}), {"action": "create"}, "a receipt without its Cards never committed")

    def test_a_request_without_an_identity_always_refuses(self):
        """An unresolvable identity can neither be told apart from a live round nor rule out an orphaned one."""
        orphan = {"id": "o1", "phase": "verify-code", "unit": "api", "body": f"- Expected HEAD SHA: `{HEAD}`"}
        for name, (rows, cards, live) in {
            "no history": ([], {}, ()), "live round": ([_row("d1")], _cards(), ()),
            "retired round": ([_row("d1")], _cards("done"), ()),
            "retired round and a ready orphan": ([_row("d1")], _cards("done"), (orphan,)),
            "another head": ([_row("d2", head_sha="b" * 40)], _cards(), ()),
        }.items():
            for identity in (None, {}, {"key": None}, {"key": ""}):
                with self.subTest(name, identity=identity):
                    decision = _decide(rows, cards, live, identity=identity)
                    self.assertEqual(decision["action"], "refuse", decision)
                    self.assertIn("could not be fully resolved", decision["why"])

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
            "partial roster": ([_row("d1")], {"c1": _fact("c1", "ready")}),
            "another workstream": ([_row("d1")], {**_cards(), "b1": {**_fact("b1", "ready"), "workstream": "x"}}),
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
        roster = {"reviewers": [_reviewer("a", "required", None, start_error="E: boom"),
                                _reviewer("b", "advisory", "s2")]}
        row = _row("d1", specialists=roster)
        self.assertEqual(_decide([row], _cards(s2="archived"))["action"], "reuse")
        required = _row("d1", specialists={"reviewers": [_reviewer("a", "required", "s1")]})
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
        owned = _cards(parents=("t_build",))
        self.assertEqual(_decide([row], owned, build="t_build")["action"], "reuse")
        self.assertEqual(_decide([row], owned, build=None)["action"], "reuse")
        self.assertEqual(_decide([row], owned, build="t_other")["action"], "refuse")
        self.assertEqual(_decide([_row("d1")], _cards(), build="t_build")["action"], "refuse")


    def test_an_older_identity_version_never_matches_as_a_wildcard(self):
        older = {"version": 1, "key": "v1:" + "0" * 64, "base_branch": "main"}
        relabelled = {**KEY, "version": 1}
        for name, identity in (("v1 row", older), ("v1 version with a v2-shaped key", relabelled)):
            with self.subTest(name):
                row = _row("d1", key=identity)
                self.assertEqual(_decide([row], _cards())["action"], "refuse", "a live round it cannot compare")
                self.assertEqual(_decide([row], _cards("done")), {"action": "create"}, "a retired one never locks")

    def test_a_card_contradicting_its_round_refuses(self):
        roster = {"policy_revision": None, "reviewers": [_reviewer("a", "required", "s1")]}
        rows = {"standard": _row("d1", specialists=roster),
                "high": _row("d1", rigor="high", panel_id="vp_one", specialists=roster, panel_lanes=[
                    {"verify_code_task_id": "c1", "verify_behavior_task_id": "b1"},
                    {"verify_code_task_id": "c2", "verify_behavior_task_id": "b2"}])}
        for rigor, row in rows.items():
            panel = "vp_one" if rigor == "high" else None
            intact = {i: {**c, "panel_id": panel if i[0] != "s" else None} for i, c in _cards().items()}
            self.assertEqual(_decide([row], intact)["action"], "reuse", rigor)
            stamp = intact["s1"]["specialist"]
            for card in ("c1", "b1", "s1"):
                for change in ({"phase": "build"}, {"phase": "verify-code" if card != "c1" else "verify-behavior"},
                               {"unit": "web"}, {"unit": None}, {"head_sha": "f" * 40}, {"head_sha": None},
                               {"local": {"branch": "other", "base_branch": "main"}},
                               {"local": {"branch": "feat", "base_branch": "release"}},
                               {"local": None, "pr_ref": "acme/svc#7"}, {"local": None},
                               {"panel_id": "vp_wrongpanel"}, {"panel_id": None if panel else "vp_one"},
                               {"specialist": None if card == "s1" else stamp},
                               {"specialist": {**stamp, "role": "advisory"}},
                               {"specialist": {**stamp, "brief_sha256": "e" * 64}},
                               {"specialist": {**stamp, "policy_revision": "e" * 64}}):
                    if all(intact[card].get(k) == v for k, v in change.items()):
                        continue  # this Card's own value: no contradiction
                    with self.subTest(rigor=rigor, card=card, change=change):
                        cards = {**intact, card: {**intact[card], **change}}
                        decision = _decide([row], cards)
                        self.assertEqual(decision["action"], "refuse", decision)
                        self.assertIn(f"Card {card} ", decision["why"])

    def test_a_card_changed_since_its_round_was_created_refuses(self):
        roster = {"policy_revision": None, "reviewers": [_reviewer("a", "required", "s1")]}
        row = _row("d1", specialists=roster)
        self.assertEqual(_decide([row], _cards())["action"], "reuse")
        for card in ("c1", "b1", "s1"):
            for status in ("ready", "done"):
                with self.subTest(card=card, status=status):
                    cards = _cards(c1="running")
                    cards[card] = {**cards[card], "status": status if card != "c1" else "done",
                                   "binding": "bind-changed"}
                    decision = _decide([row], cards)
                    self.assertEqual(decision["action"], "refuse", decision)
                    self.assertIn(f"Card {card} changed since its round was created", decision["why"])
        bindings = row["evidence"][CARD_BINDINGS_FIELD]
        for name, recorded in (("none", None), ("not a mapping", ["bind-c1"]), ("one missing", {"c1": "bind-c1"}),
                               ("an extra id", {**bindings, "x9": "bind-x9"}), ("not text", {**bindings, "b1": 7})):
            with self.subTest(recorded=name):
                evidence = {k: v for k, v in row["evidence"].items() if k != CARD_BINDINGS_FIELD}
                stale = {**row, "evidence": evidence if recorded is None else {**evidence,
                                                                                CARD_BINDINGS_FIELD: recorded}}
                self.assertEqual(_decide([stale], _cards())["action"], "refuse", "a row that proves nothing")

    def test_a_card_of_another_build_refuses(self):
        row = {**_row("d1"), "card_id": "t_build"}
        cards = _cards(parents=("t_build",))
        for parents in (["t_other"], ["t_build", "t_other"], []):
            with self.subTest(parents=parents):
                changed = {**cards, "b1": {**cards["b1"], "parents": parents}}
                self.assertEqual(_decide([row], changed, build="t_build")["action"], "refuse")
        self.assertEqual(_decide([_row("d1")], cards)["action"], "refuse", "a round recorded without a Build has none")

    def test_a_pr_round_is_checked_against_its_change_reference(self):
        facts = {**FACTS, "branch": None, "pr_number": 7}
        key = round_identity(facts)
        row = _row("d1", key=key, pr_number=7, branch=None)
        pr_cards = {i: {**c, "local": None, "pr_ref": "ACME/svc#7"} for i, c in _cards().items()}
        request = {"repo": "acme/svc", "workstream": WS, "unit": "api", "pr_number": 7, "branch": None,
                   "base_branch": "main", "head_sha": HEAD, "build": None, "identity": key}
        self.assertEqual(round_decision(request, [row], pr_cards)["action"], "reuse")
        for change in ({"pr_ref": "acme/svc#8"}, {"pr_ref": "acme/other#7"}, {"pr_ref": None},
                       {"local": {"branch": "feat", "base_branch": "main"}}):
            with self.subTest(change=change):
                cards = {**pr_cards, "c1": {**pr_cards["c1"], **change}}
                self.assertEqual(round_decision(request, [row], cards)["action"], "refuse")


class TestCardBinding(unittest.TestCase):
    """`card_binding` covers a Card's whole stored definition, built from an exclude-list of lifecycle columns."""

    ROW = {"id": "c1", "title": "Code Check", "body": "- Unit: `api`", "assignee": "factonio", "status": "ready",
           "priority": 0, "created_by": "factonio", "created_at": 1, "started_at": None, "completed_at": None,
           "workspace_kind": "scratch", "workspace_path": None, "branch_name": None, "project_id": None,
           "claim_lock": None, "claim_expires": None, "tenant": WS, "result": None, "idempotency_key": None,
           "consecutive_failures": 0, "worker_pid": None, "worker_started_at": None, "last_failure_error": None,
           "max_runtime_seconds": None, "last_heartbeat_at": None, "current_run_id": None,
           "workflow_template_id": None, "current_step_key": None, "skills": '["factonio:verify-code"]',
           "model_override": None, "provider_override": None, "reasoning_effort": None, "max_retries": None,
           "goal_mode": 0, "goal_max_turns": None, "session_id": None, "block_kind": None, "block_recurrences": 0,
           "scheduled_until": None, "completion_contract": None}
    SCRATCH = "/boards/default/workspaces/c1"

    def test_lifecycle_changes_keep_it_and_every_definition_change_alters_it(self):
        bound = card_binding(self.ROW, ["t_build"])
        for column in sorted(CARD_LIFECYCLE_COLUMNS):
            with self.subTest(lifecycle=column):
                self.assertEqual(card_binding({**self.ROW, column: "changed"}, ["t_build"]), bound)
        definition = [c for c in self.ROW if c not in CARD_LIFECYCLE_COLUMNS] + ["a_column_hermes_adds_later"]
        self.assertIn("assignee", definition)
        for column in definition:
            for value in ("changed", None, 7):
                if self.ROW.get(column, "absent") == value:
                    continue
                with self.subTest(definition=column, value=value):
                    self.assertNotEqual(card_binding({**self.ROW, column: value}, ["t_build"]), bound)
        for parents in ([], ["t_other"], ["t_build", "t_other"]):
            with self.subTest(parents=parents):
                self.assertNotEqual(card_binding(self.ROW, parents), bound)

    def test_only_the_dispatcher_allocated_scratch_dir_reads_as_unset(self):
        bound = card_binding(self.ROW, [], self.SCRATCH)
        self.assertEqual(card_binding({**self.ROW, "workspace_path": self.SCRATCH}, [], self.SCRATCH), bound)
        for path, scratch in (("/elsewhere/c1", self.SCRATCH), (self.SCRATCH, None)):
            with self.subTest(path=path, scratch=scratch):
                self.assertNotEqual(card_binding({**self.ROW, "workspace_path": path}, [], scratch), bound)
        directory = {**self.ROW, "workspace_kind": "dir"}
        self.assertNotEqual(card_binding({**directory, "workspace_path": self.SCRATCH}, [], self.SCRATCH),
                            card_binding(directory, [], self.SCRATCH), "a dir Card's path is its own definition")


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


class TestVerifyRoundFacts(unittest.TestCase):
    """Real boards and real git: the governing evidence and each named Card's own facts decide reuse (#583)."""

    def spawn(self, home: Any, rigor: str = "standard", repo_fn: Any = None) -> tuple[Any, Any, dict[str, Any]]:
        from factonio.config.config import save_settings

        repo, base, head = (repo_fn or (lambda h: _feature_repo(h, harness=False)))(home)
        _register_repo(repo, specs=(WS,))
        save_settings({"verify_panel": TWO_VENDORS})
        args = {"repo": "acme/svc", "workstream": WS, "unit": "api", "branch": "feat", "head_sha": head,
                "rigor": rigor}
        spawn = _tools()["factonio_spawn_verify"]["handler"]
        first = json.loads(spawn(args))
        self.assertTrue(first.get("ok"), first)
        return repo, (lambda: json.loads(spawn(args))), first

    def board_count(self) -> int:
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM tasks WHERE tenant=?", (WS,)).fetchone()[0])

    def test_tampered_named_cards_refuse_reuse(self):
        from hermes_cli.kanban_db_connect import connect_closing

        for rigor, mutation in (("standard", "head"), ("high", "head"), ("standard", "skill"), ("high", "skill"),
                                ("high", "panel"), ("standard", "unit"), ("high", "parent")):
            with self.subTest(rigor=rigor, mutation=mutation), isolated_hermes_home(stores=True) as home:
                _, again, first = self.spawn(home, rigor)
                card, before = first["verify_code_task_id"], self.board_count()
                with connect_closing() as conn:
                    body = conn.execute("SELECT body FROM tasks WHERE id=?", (card,)).fetchone()[0]
                    if mutation == "head":
                        conn.execute("UPDATE tasks SET body=? WHERE id=?", (body.replace(first["head_sha"], "f" * 40),
                                                                            card))
                    elif mutation == "skill":
                        conn.execute("UPDATE tasks SET skills=? WHERE id=?", ('["factonio:build"]', card))
                    elif mutation == "panel":
                        conn.execute("UPDATE tasks SET body=? WHERE id=?",
                                     (body.replace(first["panel"]["panel_id"], "vp_wrongpanel"), card))
                    elif mutation == "unit":
                        conn.execute("UPDATE tasks SET body=? WHERE id=?", (body.replace("- Unit: `api`",
                                                                                         "- Unit: `web`"), card))
                    else:
                        conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)",
                                     (first["verify_behavior_task_id"], card))
                    conn.commit()
                again_res = again()
                self.assertIs(again_res["ok"], False, again_res)
                self.assertEqual(again_res["blocked_by"], "state_unknown")
                self.assertNotIn("round_reused", again_res)
                self.assertIn(f"Card {card} ", again_res["error"])
                self.assertEqual((self.board_count(), len(_trail_rows("spawn_verify", WS))), (before, 1))

    def test_intact_completed_members_still_reuse(self):
        with isolated_hermes_home(stores=True) as home:
            _, again, first = self.spawn(home, "high")
            _complete(first["verify_code_task_id"], "reject")
            res = again()
            self.assertIs(res.get("round_reused"), True, res)
            self.assertEqual(res["spawned_cards"], first["spawned_cards"])

    def test_human_reuse_output_names_the_panel(self):
        with isolated_hermes_home(stores=True) as home:
            _, _, first = self.spawn(home, "high")
            code, text, err = _cli()("verify", "acme/svc", "--workstream", WS, "--unit", "api", "--branch", "feat",
                                     "--head-sha", first["head_sha"], "--rigor", "high")
            self.assertEqual(code, 0, err)
            self.assertIn("Reused the active Verify round (no new Cards): " + ", ".join(first["spawned_cards"]), text)
            self.assertIn(f"panel: {first['panel']['panel_id']}", text)

    def test_a_moved_pinned_base_gets_a_new_round(self):
        from tests._harness_fixtures import _commit_all, _write
        from tests.test_journey_receipts import _journey_feature_repo

        with isolated_hermes_home(stores=True) as home:
            repo, again, first = self.spawn(home, repo_fn=_journey_feature_repo)
            same = again()
            self.assertIs(same.get("round_reused"), True, "an unchanged pinned base still reuses")
            _write(repo, "README.md", "moved base\n")
            moved = _commit_all(repo, "base moves")
            second = again()
            self.assertTrue(second.get("ok"), second)
            self.assertNotIn("round_reused", second)
            self.assertFalse(set(second["spawned_cards"]) & set(first["spawned_cards"]))
            rows = _trail_rows("spawn_verify", WS)
            self.assertEqual(len(rows), 2)
            pins = [r["evidence"][ROUND_IDENTITY_FIELD]["base_sha"] for r in rows]
            self.assertIn(moved, pins, "the new round records the base it was verified against")
            self.assertEqual(len(set(pins)), 2)

    def test_a_moved_base_without_a_harness_gets_a_new_round(self):
        from tests._harness_fixtures import _commit_all, _write

        for rigor in ("standard", "high"):
            with self.subTest(rigor=rigor), isolated_hermes_home(stores=True) as home:
                repo, again, first = self.spawn(home, rigor)
                pin = _trail_rows("spawn_verify", WS)[0]["evidence"][ROUND_IDENTITY_FIELD]["base_sha"]
                self.assertEqual(pin, subprocess.run(["git", "-C", str(repo), "rev-parse", "main"], check=True,
                                                     capture_output=True, text=True).stdout.strip())
                self.assertIs(again().get("round_reused"), True, "an unchanged base still reuses")
                _write(repo, "README.md", "moved base\n")
                moved = _commit_all(repo, "base moves")
                code, text, err = _cli()("verify", "acme/svc", "--workstream", WS, "--unit", "api", "--branch",
                                         "feat", "--head-sha", first["head_sha"], "--rigor", rigor)
                self.assertEqual(code, 0, err)
                self.assertNotIn("Reused", text)
                self.assertIn("Spawned: ", text)
                rows = _trail_rows("spawn_verify", WS)[::-1]  # oldest first
                self.assertEqual([r["evidence"][ROUND_IDENTITY_FIELD]["base_sha"] for r in rows], [pin, moved])
                self.assertFalse(set(rows[1]["evidence"][CARD_BINDINGS_FIELD]) & set(first["spawned_cards"]))
                second = again()
                self.assertIs(second.get("round_reused"), True, "the moved base's own round is reused")
                self.assertLessEqual(set(second["spawned_cards"]), set(rows[1]["evidence"][CARD_BINDINGS_FIELD]))

    def test_an_unresolvable_or_contradicted_base_has_no_identity(self):
        from factonio.orchestrator import verify_reuse

        repo, local = {"path": "/nonexistent"}, {"branch": "feat", "base_branch": "main"}
        with mock.patch.object(verify_reuse, "mv_current_base", return_value=None):
            self.assertIsNone(verify_reuse.actual_base_sha(repo, local, "main", None))
        with mock.patch.object(verify_reuse, "mv_current_base", return_value=BASE):
            self.assertEqual(verify_reuse.actual_base_sha(repo, local, "main", None), BASE)
            self.assertEqual(verify_reuse.actual_base_sha(repo, None, "main", {"journey_base_sha": BASE.upper()}),
                             BASE)
            for pin in ("c" * 40, "", None):
                with self.subTest(pin=pin):
                    self.assertIsNone(verify_reuse.actual_base_sha(repo, local, "main", {"journey_base_sha": pin}))

    def test_every_named_card_is_bound_to_its_creation(self):
        """Repository stamp, runtime provider / model / effort and panel vendor of every named built-in and specialist
        Card, each changed alone (a completed member too, while another is unfinished): reuse refuses; restored, the
        intact round still reuses."""
        import re

        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.config.config import list_repos, save_repos_store

        def policy() -> None:
            repos = list_repos()
            repos["acme-svc"]["models"] = {"verify": {"provider": "anthropic", "model": "claude-opus-4-6"}}
            repos["acme-svc"]["specialist_reviewers"] = [
                {"id": "maint", "name": "Maintenance", "role": "required", "brief": "Flag duplication.", "model": None}]
            save_repos_store(repos)

        def tamper(conn: Any, card: str, mutation: str) -> None:
            body = conn.execute("SELECT body FROM tasks WHERE id=?", (card,)).fetchone()[0]
            if mutation in ("repository", "vendor"):
                changed = body.replace("- Repository: `acme/svc`", "- Repository: `other/service`") \
                    if mutation == "repository" else re.sub(r"vendor=`[^`]+`", "vendor=`tampered`", body)
                self.assertNotEqual(changed, body, (card, mutation))
                conn.execute("UPDATE tasks SET body=? WHERE id=?", (changed, card))
            else:
                column, value = {"model": ("model_override", "gpt-5.5"), "provider": ("provider_override", "openai"),
                                 "effort": ("reasoning_effort", "low")}[mutation]
                conn.execute(f"UPDATE tasks SET {column}=? WHERE id=?", (value, card))

        columns = "body, model_override, provider_override, reasoning_effort"
        for rigor in ("standard", "high"):
            with isolated_hermes_home(stores=True) as home:
                from factonio.config.config import save_settings

                repo, _, head = _feature_repo(home, harness=False)
                _register_repo(repo, specs=(WS,))
                save_settings({"verify_panel": TWO_VENDORS})
                policy()
                spawn = _tools()["factonio_spawn_verify"]["handler"]
                args = {"repo": "acme/svc", "workstream": WS, "unit": "api", "branch": "feat", "head_sha": head,
                        "rigor": rigor}
                first = json.loads(spawn(args))
                self.assertTrue(first.get("ok"), first)
                if rigor == "high":
                    _complete(first["verify_code_task_id"], "pass")
                members = {"code": first["verify_code_task_id"], "behavior": first["verify_behavior_task_id"],
                           "specialist": first["specialist_cards"][0]}
                before = self.board_count()
                for member, card in members.items():
                    for mutation in ("repository", "model", "provider", "effort", "vendor"):
                        if mutation == "vendor" and (rigor != "high" or member == "specialist"):
                            continue
                        with self.subTest(rigor=rigor, member=member, mutation=mutation), connect_closing() as conn:
                            saved = conn.execute(f"SELECT {columns} FROM tasks WHERE id=?", (card,)).fetchone()
                            tamper(conn, card, mutation)
                            conn.commit()
                            res = json.loads(spawn(args))
                            conn.execute("UPDATE tasks SET body=?, model_override=?, provider_override=?, "
                                         "reasoning_effort=? WHERE id=?", (*tuple(saved), card))
                            conn.commit()
                            self.assertIs(res["ok"], False, res)
                            self.assertEqual(res["blocked_by"], "state_unknown")
                            self.assertNotIn("round_reused", res)
                            self.assertIn(f"Card {card} ", res["error"])
                            self.assertEqual((self.board_count(), len(_trail_rows("spawn_verify", WS))), (before, 1))
                intact = json.loads(spawn(args))
                self.assertIs(intact.get("round_reused"), True, intact)
                self.assertEqual((intact["spawned_cards"], intact["specialist_cards"]),
                                 (first["spawned_cards"], first["specialist_cards"]))

    def specialist_round(self, home: Any, rigor: str) -> tuple[Any, dict[str, Any]]:
        """A round with a required specialist and no pinned built-in model (``None`` runtime overrides; the high
        rigor panel pins its members' models)."""
        from factonio.config.config import list_repos, save_repos_store, save_settings

        repo, _, head = _feature_repo(home, harness=False)
        _register_repo(repo, specs=(WS,))
        save_settings({"verify_panel": TWO_VENDORS})
        repos = list_repos()
        repos["acme-svc"]["specialist_reviewers"] = [
            {"id": "maint", "name": "Maintenance", "role": "required", "brief": "Flag duplication.", "model": None}]
        save_repos_store(repos)
        spawn = _tools()["factonio_spawn_verify"]["handler"]
        args = {"repo": "acme/svc", "workstream": WS, "unit": "api", "branch": "feat", "head_sha": head, "rigor": rigor}
        first = json.loads(spawn(args))
        self.assertTrue(first.get("ok"), first)
        return (lambda: json.loads(spawn(args))), first

    def test_any_definition_change_refuses_and_lifecycle_changes_reuse(self):
        """Assignee, and separately priority, of every named built-in, panel and specialist Card (a completed member
        too, while another runs) refuse reuse with no new Card or creation row; restored, and through dispatch-time
        claim, scratch workspace, heartbeat and completion, the intact roster still reuses."""
        from hermes_cli import kanban_db as kb
        from hermes_cli import kanban_db_workspace as kbw
        from hermes_cli.kanban_db_connect import connect_closing

        for rigor in ("standard", "high"):
            with self.subTest(rigor=rigor), isolated_hermes_home(stores=True) as home:
                again, first = self.specialist_round(home, rigor)
                members = first["spawned_cards"] + first["specialist_cards"]
                self.assertEqual(len(members), 5 if rigor == "high" else 3)
                _complete(members[0], "pass")
                with connect_closing() as conn:
                    self.assertIsNotNone(kb.claim_task(conn, members[1]), "another member runs")
                before = self.board_count()
                for card in members:
                    for column, value in (("assignee", "other-worker"), ("priority", 5)):
                        with self.subTest(card=card, column=column), connect_closing() as conn:
                            saved = conn.execute(f"SELECT {column} FROM tasks WHERE id=?", (card,)).fetchone()[0]
                            conn.execute(f"UPDATE tasks SET {column}=? WHERE id=?", (value, card))
                            conn.commit()
                            res = again()
                            conn.execute(f"UPDATE tasks SET {column}=? WHERE id=?", (saved, card))
                            conn.commit()
                            self.assertIs(res["ok"], False, res)
                            self.assertEqual(res["blocked_by"], "state_unknown")
                            self.assertNotIn("round_reused", res)
                            self.assertIn(f"Card {card} changed since its round was created", res["error"])
                            self.assertEqual((self.board_count(), len(_trail_rows("spawn_verify", WS))), (before, 1))
                with connect_closing() as conn:
                    kbw.set_workspace_path(conn, members[1], kb.workspaces_root() / members[1])
                    self.assertTrue(kb.heartbeat_claim(conn, members[1]))
                    conn.execute("UPDATE tasks SET worker_pid=?, worker_started_at=?, last_heartbeat_at=? WHERE id=?",
                                 (4242, 1, 2, members[1]))
                    conn.commit()
                    self.assertTrue(kb.complete_task(conn, members[2], summary="Reviewed", metadata={"verdict": "pass"}))
                intact = again()
                self.assertIs(intact.get("round_reused"), True, intact)
                self.assertEqual((intact["spawned_cards"], intact.get("specialist_cards")),
                                 (first["spawned_cards"], first["specialist_cards"]))
                self.assertEqual((self.board_count(), len(_trail_rows("spawn_verify", WS))), (before, 1))

    def test_an_unresolvable_base_never_creates_a_round(self):
        """With the live base unreadable, a ready orphan and retired named history (and with no history at all) the
        request refuses with no new Card or creation row; the orphan stays refused with a resolvable base."""
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.config.config import save_settings

        unreadable = mock.patch("factonio.orchestrator.verify_reuse.mv_current_base", return_value=None)
        for rigor in ("standard", "high"):
            with self.subTest(rigor=rigor), isolated_hermes_home(stores=True) as home:
                repo, _, head = _feature_repo(home, harness=False)
                _register_repo(repo, specs=(WS,))
                save_settings({"verify_panel": TWO_VENDORS})
                spawn = _tools()["factonio_spawn_verify"]["handler"]
                args = {"repo": "acme/svc", "workstream": WS, "unit": "api", "branch": "feat", "head_sha": head,
                        "rigor": rigor}
                with unreadable:
                    fresh = json.loads(spawn(args))
                self.assertEqual((fresh["ok"], fresh["blocked_by"]), (False, "state_unknown"), fresh)
                self.assertEqual((self.board_count(), len(_trail_rows("spawn_verify", WS))), (0, 0))
                first = json.loads(spawn(args))
                self.assertTrue(first.get("ok"), first)
                with connect_closing() as conn:
                    template = kb.get_task(conn, first["verify_code_task_id"])
                    orphan = kb.create_task(conn, title=template.title, body=template.body, skills=template.skills,
                                            assignee=template.assignee, tenant=WS, created_by="factonio",
                                            workspace_kind="scratch")
                for card in first["spawned_cards"]:
                    _complete(card, "pass")
                before = self.board_count()
                for resolvable in (False, True):
                    with self.subTest(resolvable=resolvable), \
                            (contextlib.nullcontext() if resolvable else unreadable):
                        res = json.loads(spawn(args))
                    self.assertEqual((res["ok"], res["blocked_by"]), (False, "state_unknown"), res)
                    self.assertNotIn("spawned_cards", res)
                    self.assertEqual((self.board_count(), len(_trail_rows("spawn_verify", WS))), (before, 1))
                with connect_closing() as conn:
                    self.assertEqual(kb.get_task(conn, orphan).status, "ready")

    def test_inherit_to_an_explicit_same_model_gets_its_own_round(self):
        from factonio.config.config import list_repos, save_repos_store

        def policy(model: Any) -> None:
            repos = list_repos()
            repos["acme-svc"]["models"] = {"verify": {"provider": "anthropic", "model": "claude-opus-4-6"}}
            repos["acme-svc"]["specialist_reviewers"] = [
                {"id": "maint", "name": "Maintenance", "role": "required", "brief": "Flag duplication.", "model": model}]
            save_repos_store(repos)

        with isolated_hermes_home(stores=True) as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            policy(None)
            spawn = _tools()["factonio_spawn_verify"]["handler"]
            args = {"repo": "acme/svc", "workstream": WS, "unit": "api", "branch": "feat", "head_sha": head}
            first = json.loads(spawn(args))
            inherited = first["specialists"]["reviewers"][0]["model"]
            self.assertEqual(inherited["model"], "claude-opus-4-6")
            self.assertIs(json.loads(spawn(args)).get("round_reused"), True)
            policy({k: inherited[k] for k in ("provider", "model", "reasoning_effort")})
            explicit = json.loads(spawn(args))
            self.assertTrue(explicit.get("ok"), explicit)
            self.assertNotIn("round_reused", explicit)
            self.assertNotEqual(explicit["specialists"]["policy_revision"], first["specialists"]["policy_revision"])
            self.assertEqual(len(_trail_rows("spawn_verify", WS)), 2)


if __name__ == "__main__":
    unittest.main()
