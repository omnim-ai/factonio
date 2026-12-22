"""`early_assessment` regressions of what proves an assessment's result and what one approval may still do (Unit 4): the
completion's own evidence, supersession, the worker's run, the governing answer behind a next stop, the approved effect
and the exact repair, over persisted boards through the public interfaces only. Red control: ``f2744d82``.
"""

from __future__ import annotations

import contextlib
import json
import unittest
from collections.abc import Iterator
from typing import Any
from unittest import mock

from tests import test_retry_limit as trl
from tests._env import isolated_hermes_home
from tests.retry_authorization_cases import WS, _changed, _early, _rejected
from tests.retry_repeat_evidence_cases import _effects, _owner_step, _record_sql, _update
from tests.retry_transition_cases import DIRECTION, OTHER_REPAIR, _decision_row, _directed, _post, _run_as, _Transitions
from tests.test_findings_ledger import REPO, SHA3, _register, _seed, card, run
from tests.test_orchestrator_unit_guards import _tools
from tests.test_retry_limit import (
    DIAGNOSIS, REOPENED, _cards, _complete, _db, _full_fix, _rows, _run_cli, _spawn, amendment_card, repeat_board,
)

OWN = "decision = 'complete_assessment' AND card_id = ?"
NEWEST = f"(SELECT id FROM decisions WHERE {OWN} ORDER BY rowid DESC LIMIT 1)"
LITERAL = 'Replace "a  b" with "a b"'


def _stop() -> str:
    """The open assessment Card of a repeat, not completed yet."""
    repeat_board(REOPENED)
    return str(_spawn(_tools())["retry_limit"]["assessment_task_id"])


def _next_stop(first: str) -> str:
    """``first`` answered, its repair rejected and the assessment of the next stop completed. That Card's id."""
    assert _post(first) == 201
    _rejected(_spawn(_tools())["task_id"], "t_v3")
    following = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
    assert following != first
    _complete(following, _full_fix(following))
    return following


@contextlib.contextmanager
def _proof_lost(card_id: str) -> Iterator[None]:
    """The one completion record of ``card_id`` deleted, then restored."""
    [row] = _record_sql(f"SELECT * FROM decisions WHERE {OWN}", card_id)
    _record_sql(f"DELETE FROM decisions WHERE {OWN}", card_id)
    try:
        yield
    finally:
        _record_sql(f"INSERT INTO decisions VALUES ({', '.join('?' * len(row))})", *row)


class TestEarlyAssessmentCompletionProof(_Transitions):
    """Only the completing worker's own result is ever bound, and the newest completion supersedes for good."""

    def test_early_assessment_a_replayed_notification_never_proves_an_edited_result(self):
        from tests.test_retry_episodes import _answer, _pins, _replay

        def failed(aid: str, meta: dict[str, Any]) -> None:
            with mock.patch("factonio.orchestrator.assessment_completion.log_decision_once", side_effect=OSError("disk full")):
                _complete(aid, meta)

        def lost(aid: str, meta: dict[str, Any]) -> None:
            _complete(aid, meta)
            _record_sql(f"DELETE FROM decisions WHERE {OWN}", aid)
        firsts = {"write failed": failed, "partial result": lambda aid, meta: _complete(aid, {**meta, "recurrence": ""}),
                  "record lost": lost}
        for name, first in firsts.items():
            with self.subTest(first=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _stop()
                meta = {**_full_fix(aid), **DIAGNOSIS}
                first(aid, meta)
                pins, recorded = _pins(aid), len(_rows("complete_assessment"))
                with _run_as(aid, metadata=json.dumps({**meta, "inventory": OTHER_REPAIR})):
                    _replay(aid, pins["expected_run_id"])
                    self.assertEqual(len(_rows("complete_assessment")), recorded)
                    self.assertNotEqual(_answer(pins), 201)
                    self.step(builds=0, decisions=0, phase="replayed", first=name)
                _complete(aid, meta)  # a fresh completion is the way back
                self.answered_once(aid, case="fresh_completion", first=name)

    def test_early_assessment_an_intact_replay_is_harmless(self):
        from tests.test_retry_episodes import _pins, _replay

        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _early()
            for _ in range(2):
                _replay(aid, _pins(aid)["expected_run_id"])
            self.assertEqual(len(_rows("complete_assessment")), 1)
            self.answered_once(aid, case="intact_replay")

    def test_early_assessment_losing_the_newest_completion_never_revives_the_one_before(self):
        from tests.test_retry_episodes import _answer, _pins, _runs_gone

        damage = {"record kept": None, "record moved": f"UPDATE decisions SET workstream = 'other' WHERE id = {NEWEST}",
                  "record deleted": f"DELETE FROM decisions WHERE id = {NEWEST}"}
        for granted in (False, True):
            for name, sql in damage.items():
                with self.subTest(granted=granted, newest=name), isolated_hermes_home() as home:
                    _register(home, max_retries=9)
                    aid = _early(answer="complete_fix" if granted else None)
                    pins = _pins(aid)
                    _complete(aid, {**_full_fix(aid), **DIAGNOSIS, "recommendation": "Another approach"})
                    if sql:
                        _record_sql(sql, aid)
                    with _runs_gone(aid, newest_only=True):
                        self.assertNotEqual(_answer(pins), 201)
                        self.step(builds=0, decisions=int(granted), phase="newest_lost", newest=name)

    def test_early_assessment_a_claimed_completion_is_never_read_as_an_original_card(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            aid = _early()
            claims = _record_sql("SELECT * FROM decision_idempotency")
            trl.original_contract(aid)  # every marker gone but the claims
            _record_sql("DELETE FROM decision_idempotency")
            for claim in claims:
                _record_sql(f"INSERT INTO decision_idempotency VALUES ({', '.join('?' * len(claim))})", *claim)
            with _changed(aid, lambda m: {**m, "inventory": OTHER_REPAIR}):
                self.assertNotEqual(_post(aid), 201)
                self.step(builds=0, decisions=0, phase="stripped")

    def test_early_assessment_a_run_that_is_not_the_workers_success_proves_nothing(self):
        from tests.test_retry_episodes import _pins, _replay

        states: dict[str, dict[str, Any]] = {"failed": {"status": "failed"}, "another worker": {"profile": "other"}}
        for name, cols in states.items():
            for when in ("recording", "answering", "spending"):
                with self.subTest(run=name, when=when), isolated_hermes_home() as home:
                    _register(home, max_retries=9)
                    aid = _early(answer="complete_fix" if when == "spending" else None)
                    if when == "recording":  # as if its first notification never arrived
                        _record_sql(f"DELETE FROM decision_idempotency WHERE decision_id = {NEWEST}", aid)
                        _record_sql(f"DELETE FROM decisions WHERE {OWN}", aid)
                    with _run_as(aid, **cols):
                        if when == "recording":
                            _replay(aid, _pins(aid)["expected_run_id"])
                            self.assertEqual(_rows("complete_assessment"), [])
                        self.assertNotEqual(_post(aid), 201)
                        self.step(builds=0, decisions=int(when == "spending"), phase="contradicted", run=name, when=when)
                    if when == "answering":
                        self.answered_once(aid, case="run_restored", run=name)

    def test_early_assessment_a_bound_run_that_is_gone_conflicts(self):
        from tests.test_retry_episodes import _answer, _pins, _runs_gone

        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _early()
            pins, before = _pins(aid), _effects()
            with _runs_gone(aid):
                self.assertEqual((_answer(pins), _effects()), (409, before))
            self.answered_once(aid, case="run_restored")
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _stop()
            _complete(aid, {"outcome": "invalid"})
            self.assertEqual(_answer(_pins(aid)), 422)  # it never supplied a usable result


class TestEarlyAssessmentStillGoverning(_Transitions):
    """A next stop is answered only while the answer behind it still proves what it approved."""

    def test_early_assessment_damage_to_the_governing_answer_freezes_the_next_stop(self):
        def choice(row: dict[str, Any]) -> None:
            row["evidence"]["choice"] = "verification_problem"
        damage = {"choice": lambda _first: _decision_row(choice), "proof": _proof_lost,
                  "result": lambda first: _changed(first, lambda m: {**m, "recommendation": "Another approach"})}
        for name, damaged in damage.items():
            with self.subTest(damaged=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                first = _early()
                following = _next_stop(first)
                with damaged(first):
                    self.frozen(following, 503, case="governing_answer", damaged=name)
                self.assertEqual(_post(following), 201)
                self.step(builds=2, decisions=2, assessments=2, ok=True, phase="restored", damaged=name)

    def test_early_assessment_a_directed_build_keeps_its_effect_in_any_later_mode(self):
        for spent in (False, True):
            with self.subTest(spent=spent), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                decision = _directed()
                if spent:
                    _complete(_spawn(_tools())["task_id"], {"pr_number": 7, "repo": REPO, "head_sha": SHA3})
                trl._mode("feature")
                _seed([amendment_card(decision, "approach", status="done")], {"t_am": [run()]})
                self.step(builds=int(spent), decisions=1, phase="another_mode", spent=spent)
                if not spent:
                    trl._mode("quick")
                    built = self.step(builds=1, decisions=1, ok=True, phase="mode_restored")["task_id"]
                    self.assertIn(DIRECTION, _cards()[built]["body"])

    def test_early_assessment_an_archived_source_whose_pinned_run_is_lost_starts_no_build(self):
        from tests.test_retry_episodes import _card_as, _runs_gone

        for status in ("done", "archived"):
            with self.subTest(status=status), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED)
                with _card_as("t_v1", status=status):
                    with _runs_gone("t_v1"):
                        self.step(builds=0, decisions=0, assessments=0, phase="pinned_run_lost", status=status)
                    self.step(builds=0, decisions=0, assessments=1, phase="pinned_run_kept", status=status)


class TestEarlyAssessmentExactRepair(_Transitions):
    """The Build gets the approved repair, whole and for this Unit's findings only, or nothing is approved."""

    def test_early_assessment_a_repair_that_cannot_be_delivered_whole_is_not_approved(self):
        good = {"finding_ids": ["t_v1#1"], "location": "src/a.py", "violation": "Paths are joined raw", "fix": "Use a queue"}
        cases = {"foreign finding": [good, {**good, "finding_ids": ["t_foreign#42"]}],
                 "foreign beside a real one": [{**good, "finding_ids": ["t_v1#1", "t_foreign#42"]}],
                 "violation is a traversal": [{**good, "violation": "../../private/notes"}],
                 "violation is a URL": [{**good, "violation": "https://example.com/x"}]}
        for name, inventory in cases.items():
            with self.subTest(inventory=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _stop()
                _complete(aid, {**_full_fix(aid), **DIAGNOSIS, "inventory": inventory})
                self.assertEqual((_owner_step()[2].count("complete_fix"), _post(aid)), (0, 422))
                self.step(builds=0, decisions=0, phase="refused", inventory=name)

    def test_early_assessment_literal_spaces_reach_the_build(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _stop()
            meta = {**_full_fix(aid), **DIAGNOSIS, "recommendation": f"{LITERAL} everywhere"}
            meta["inventory"] = [{**entry, "fix": LITERAL} for entry in meta["inventory"]]
            _complete(aid, meta)
            self.assertEqual(_post(aid), 201)
            built = self.step(builds=1, decisions=1, ok=True, phase="literal")["task_id"]
            body = _cards()[built]["body"]
            self.assertIn(f"  - fix: {LITERAL}\n", body)
            self.assertIn(f"Owner's why: {LITERAL} everywhere", body)

    def test_early_assessment_literal_spaces_of_a_direction_reach_the_build(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            trl._mode("quick")
            aid = _stop()
            _complete(aid, {"outcome": "different_approach", "why": "w", "recommendation": "Use a buffer", **DIAGNOSIS})
            code, out = _run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment", aid,
                                 "--choice", "different_approach", "--why", LITERAL, "--confirm", "--json")
            self.assertEqual(code, 0, out)
            built = self.step(builds=1, decisions=1, ok=True, phase="direction")["task_id"]
            self.assertIn(f"Owner's direction: {LITERAL}\n", _cards()[built]["body"])


class TestEarlyAssessmentReadAndSpendAgree(_Transitions):
    """What an owner is shown, what is recorded and what is spent all rest on the records as they are at that moment."""

    def test_early_assessment_a_record_lost_while_the_build_is_prepared_spends_nothing(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _early(answer="complete_fix")

            def lose(_session: Any) -> None:
                _record_sql(f"DELETE FROM decisions WHERE {OWN}", aid)
            with mock.patch("factonio.orchestrator.build.resolve_calling_session_id", side_effect=lose):
                self.step(builds=0, decisions=1, phase="lost_while_preparing")

    def test_early_assessment_a_warm_view_drops_the_choices_of_an_edited_result(self):
        from tests.test_v2_retry_limit import API, _Api

        def choices() -> int:
            units = api.client.get(f"{API}/v2/workstreams/{WS}").json()["units"]  # no cache is cleared
            return sum(bool(a["pins"].get("choice")) and bool(a.get("enabled")) for a in units[0]["actions"])
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid, api = _early(), _Api()
            self.assertEqual(choices(), 4)
            with _changed(aid, lambda m: {**m, "recommendation": "Another approach"}):
                self.assertEqual(choices(), 0)
            self.assertEqual(choices(), 4)

    def test_early_assessment_a_recorded_run_that_now_contradicts_itself_freezes_its_grant(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            _early(answer="complete_fix")
            with _run_as("t_v1", status="failed"):
                self.step(builds=0, decisions=1, phase="source_contradicted")
            self.step(builds=1, decisions=1, ok=True, phase="source_restored")

    def test_early_assessment_a_lost_panel_member_starts_no_build_while_budget_is_left(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            repeat_board({**REOPENED, "prior_findings": [], "findings": [dict(trl.UNRELATED)]},
                         header=trl.PANEL.format("r2", "openai"))
            trail.log_decision("spawn_verify", workstream=WS, repo_slug="acme-svc", phase="verify", result="spawned", evidence={
                "panel_id": "vp_r2", "panel_lanes": [{"verify_code_task_id": cid} for cid in ("t_v2", "t_gone")]})
            self.step(builds=0, decisions=0, assessments=0, phase="member_lost")

    def test_early_assessment_a_review_with_an_unreadable_parent_freezes_and_a_readable_one_does_not(self):
        parents = {"damaged": ({"title": "?", "skills": "[]"}, False), "blank": ({"title": "", "skills": None}, False),
                   "another Card": ({"title": "Release notes", "skills": "[]"}, True)}
        for name, (cols, readable) in parents.items():
            with self.subTest(parent=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED)
                _seed([card("t_other", "build", 0, unit="other")], {"t_other": [run(head_sha=trl.SHA1)]})
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("INSERT INTO task_links(parent_id, child_id) VALUES ('t_other', 't_v2')")
                _update("t_other", **cols)
                self.step(builds=0, decisions=0, assessments=int(readable), phase="extra_parent", parent=name)

    def test_early_assessment_the_very_evidence_of_a_stop_is_bound(self):
        with isolated_hermes_home() as home:  # a rerun without a Verdict never stands in for the rejection
            _register(home, max_retries=1)
            repeat_board(REOPENED)
            _complete("t_v2", {"head_sha": trl.SHA2})
            aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
            _complete(aid, _full_fix(aid))
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("DELETE FROM task_runs WHERE task_id = 't_v2' AND json_extract(metadata, '$.verdict') IS NOT NULL")
            self.assertNotEqual(_post(aid), 201)
            self.step(builds=0, decisions=0, phase="rejection_lost")

        from factonio import trail

        for lost in (False, True):
            with self.subTest(receipt_lost=lost), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                tasks, runs = trl.repeat_round(REOPENED)
                _seed(tasks[:3], runs)
                trail.log_decision("mechanical_verify", workstream=WS, repo_slug=REPO, phase="verify", card_id="t_b2", why="mv",
                                   result="fail", evidence={"status": "fail", "public_errors": ["lint failed"], "unit": "u1",
                                                            "head_sha": trl.SHA2})
                aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                _complete(aid, _full_fix(aid))
                if lost:
                    _record_sql("DELETE FROM decisions WHERE decision = 'mechanical_verify'")
                self.assertEqual(_post(aid) == 201, not lost)
                self.step(builds=int(not lost), decisions=int(not lost), ok=not lost, phase="receipt", lost=lost)

    def test_early_assessment_a_lost_or_moved_answer_never_reopens_its_question(self):
        damage = {"lost": "DELETE FROM decisions WHERE decision = 'retry_limit_decision'",
                  "moved": "UPDATE decisions SET workstream = 'elsewhere', card_id = 't_unrelated' "
                           "WHERE decision = 'retry_limit_decision'"}
        for name, sql in damage.items():
            with self.subTest(answer=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early(answer="complete_fix")
                _record_sql(sql)
                self.assertEqual((_owner_step()[2], _post(aid, "verification_problem")), ([], 409))
                self.step(builds=0, decisions=0, phase="answer_damaged", answer=name)

    def test_early_assessment_an_unreadable_board_makes_the_completion_wait(self):
        from factonio.foundation.store_kanban import resolve_kanban_db_path
        from factonio.orchestrator import assessment_completion as completion
        from factonio.orchestrator.guards import RetryStoreUnavailable

        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _stop()
            with mock.patch.object(completion, "query_workstream_cards", return_value=("unreadable", [], {})), \
                    self.assertRaises(RetryStoreUnavailable):
                completion.report_assessment_result(aid, {**_full_fix(aid), **DIAGNOSIS}, resolve_kanban_db_path())

    def test_early_assessment_a_served_term_never_exceeds_its_cap(self):
        from factonio.projections import retry_limit as view

        text, cut = view._text("a" + " " * 10_000 + "b", 80, (), ())
        self.assertEqual((text, cut), ("a b", False))
        self.assertEqual(view._text(LITERAL, 80, (), ()), (LITERAL, False))

    def test_early_assessment_a_result_hermes_would_store_redacted_is_refused_first(self):
        from factonio.entrypoints import agent_tools_retry as hooks

        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _stop()
            meta = {**_full_fix(aid), **DIAGNOSIS}
            with mock.patch.dict("os.environ", {"HERMES_KANBAN_TASK": aid}):
                with mock.patch.object(hooks, "_as_stored", lambda m: {**m, "recommendation": "[REDACTED]"}):
                    refused = hooks.assessment_handoff_directive({"metadata": meta})
                self.assertIn("redacts as a secret", (refused or {}).get("message", ""))
                self.assertIsNone(hooks.assessment_handoff_directive({"metadata": meta}))

    def test_early_assessment_an_unreadable_registry_is_unavailable_also_while_settling(self):
        from factonio.orchestrator import retry_limit
        from tests.test_retry_episodes import _answer, _pins

        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _early()
            registry, pins = home / "plugin-data" / "factonio" / "repos.json", _pins(aid)
            kept = registry.read_bytes()

            def fail(*_args: Any, **_kw: Any) -> None:
                registry.write_text("{", encoding="utf-8")
                raise retry_limit.RetryStoreUnavailable("storage unavailable")
            with mock.patch.object(retry_limit, "record_dashboard_decision", side_effect=fail):
                self.assertEqual(_answer(pins), 503)
            registry.write_bytes(kept)
            self.answered_once(aid, case="registry_restored")

    def test_early_assessment_an_uninspectable_holdout_directory_is_unknown_not_empty(self):
        from factonio.metrics import scenario_names

        with isolated_hermes_home():
            self.assertEqual(scenario_names.restricted_scenario_names(WS), [])
            with mock.patch("os.lstat", side_effect=PermissionError("not searchable")):
                self.assertIsNone(scenario_names.restricted_scenario_names(WS))


def _cases() -> tuple[type, ...]:
    return (TestEarlyAssessmentCompletionProof, TestEarlyAssessmentStillGoverning, TestEarlyAssessmentExactRepair,
            TestEarlyAssessmentReadAndSpendAgree)


if __name__ == "__main__":
    unittest.main()
