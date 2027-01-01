"""What the registered native `factonio_status` handler answers on one fixed board with two sessions' Workstreams."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import unittest
from typing import Any

from tests._env import isolated_hermes_home
from tests._repo_fixtures import _register, _set_repo_field, _tools
from tests.test_watchdog_metrics_api import _seed_session_scope_cards

UNSET_EFFORT = {"reasoning_effort": None, "reasoning_effort_source": "unset", "reasoning_effort_warning": None}
UNSET_MODELS = {phase: {"phase": phase, "provider": None, "model": None, "source": "off" if phase == "summary" else "unset",
                        **UNSET_EFFORT} for phase in ("define", "design", "build", "verify", "watchdog", "summary")}
CARD_A = {
    "id": "t_a", "title": "[implement] t_a", "status": "done", "phase": "build", "workstream": "ws-a", "parents": [],
    "model": None, "provider": None, "block_kind": None, "block_reason": None, "pr": None, "local_target": None, "runs": 0,
    "retries": 0, "unit": None, "repo_stamp": None, "elapsed_seconds": 60, "created_at": 100, "completed_at": 160,
    "started_at": None, "session_id": "sess_a", "active_duration_seconds": None, "verdict": None, "summary": None,
    "last_outcome": None, "last_error": None, "panel_id": None, "panel_vendor": None, "vendor": None, "arena_id": None,
    "arena_role": None, "arena_slot": None, "arena_vendor": None, "arena_target": None, "workstream_mode": None,
    "display_title": None, "watchdog_alert": None, "attention_summary": None, "watchdog_finding": None,
    "build_progress": None}
STATUS_A = {
    "ok": True, "workstream": None, "settings_merge_policy": "ask", "settings_publish_policy": "ask",
    "settings_gate_verify_on_ci": "auto", "settings_merge_method": "squash", "cards": [CARD_A],
    "counts": {"running": 0, "blocked": 0, "triage": 0, "ready": 0, "done": 1, "todo": 0, "review": 0, "rejected": 0,
               "inconclusive": 0, "attention": 0, "unresolved_attention": 0, "total": 1},
    "workstreams": {"ws-a": {
        "mode": None, "read_only": False, "report_exists": False, "repo": None, "max_retries": None, "merged_prs": [],
        "mechanical_verifications": [], "planned_units": None, "closed": False, "closed_reason": None,
        "waiting_reason": None, "units": {}, "governing_trail": [], "change_gates": [], "display_name": None,
        "unit_names": {}, "panel_summaries": {}, "gate_summaries": {}}},
    "arenas": [], "panels": [], "repos": ["acme-svc"], "models": UNSET_MODELS,
    "design": {"configured": "hermes", "effective": "hermes", "approval": "ask",
               "reason": "Configured to use pure-Hermes prototyping."},
    "cross_model_warning": None}


class TestNativeStatus(unittest.TestCase):
    def setUp(self) -> None:
        self.home = self.enterContext(isolated_hermes_home(stores=True))
        self.board = self.home / "kanban.db"
        _seed_session_scope_cards(self.board, [("t_a", "factonio", "done", "ws-a", "sess_a"),
                                               ("t_b", "factonio", "done", "ws-b", "sess_b")], [])
        with contextlib.closing(sqlite3.connect(self.board)) as conn, conn:
            conn.execute("UPDATE tasks SET completed_at = created_at + 60")
        _register(self.home)
        _set_repo_field("acme-svc", models={"build": {"provider": "openai", "model": "gpt-x"}})
        self.handler = _tools()["factonio_status"]["handler"]
        before = self._rows()
        self.addCleanup(lambda: self.assertEqual(self._rows(), before, "a status read changed a store"))

    def _rows(self) -> list[list[str]]:
        rows = []
        for store in (self.board, self.home / "plugin-data" / "factonio" / "ledger.db"):
            with contextlib.closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
                rows.append(list(conn.iterdump()))
        return rows

    def _status(self, session: str | None = "sess_a", **args: Any) -> dict[str, Any]:
        reply: dict[str, Any] = json.loads(self.handler(args, session_id=session))
        for host_fact in ("claude_available", "claude_bin"):  # whether this machine has the `claude` program
            reply.get("design", {}).pop(host_fact, None)
        return reply

    def test_the_whole_reply_and_an_explicit_false_keep_the_callers_scope(self):
        for args in ({}, {"all": False}, {"all": None}, {"workstream": None}, {"session_id": "sess_b"}):
            with self.subTest(args=args):
                self.assertEqual(self._status(**args), STATUS_A)

    def test_scope_follows_the_session_unless_all_or_a_workstream_is_named(self):
        cases: list[tuple[str | None, dict[str, Any], list[str]]] = [
            ("sess_b", {}, ["t_b"]), ("sess_b", {"all": False}, ["t_b"]), ("sess_c", {}, []), ("  ", {}, []),
            (None, {}, ["t_b", "t_a"]), ("sess_a", {"all": True}, ["t_b", "t_a"]),
            ("sess_a", {"all": "false"}, ["t_b", "t_a"]),  # native reads any truthy value as true
            ("sess_a", {"workstream": "ws-b"}, ["t_b"]), ("sess_a", {"workstream": "ws-b", "all": True}, ["t_b"]),
            ("sess_a", {"workstream": ""}, ["t_a"]), ("sess_a", {"workstream": "  "}, [])]
        for session, args, cards in cases:
            with self.subTest(session=session, args=args):
                reply = self._status(session, **args)
                self.assertEqual(([c["id"] for c in reply["cards"]], reply["counts"]["total"]), (cards, len(cards)))
                self.assertEqual(set(reply["workstreams"]) - {"", "  "}, {c["workstream"] for c in reply["cards"]})

    def test_a_repository_selects_settings_and_never_cards(self):
        build = {"phase": "build", "provider": "openai", "model": "gpt-x", "source": "repo:acme-svc.models.build",
                 **UNSET_EFFORT}
        self.assertEqual(self._status(repo="acme-svc"), {**STATUS_A, "models": {**UNSET_MODELS, "build": build}})
        self.assertEqual(self._status(repo="unknown"), STATUS_A)

    def test_errors_keep_the_native_envelope(self):
        from factonio.orchestrator.verify_runs import UNKNOWN_RUN

        alone = {"ok": False, "state": "fail",
                 "error": "verify_run_id is read alone: call factonio_status with no other argument."}
        cases: list[tuple[dict[str, Any], dict[str, Any]]] = [
            ({"verify_run_id": "vr_0"}, {"ok": False, "state": "fail", "error": UNKNOWN_RUN}),
            *(({"verify_run_id": "vr_0", **extra}, alone) for extra in (
                {"all": False}, {"all": True}, {"workstream": "ws-a"}, {"repo": "acme-svc"})),
            ({"workstream": 7}, {"ok": False, "error": "workstream must be a string; got int"}),
            ({"tenant": "ws-a"}, {"ok": False, "error": "tenant is no longer accepted: pass workstream."})]
        for args, reply in cases:
            with self.subTest(args=args):
                self.assertEqual(self._status(**args), reply)


if __name__ == "__main__":
    unittest.main()
