"""`early_assessment` regressions of an episode whose identity, scope, classification, creation proof, counts, target or
allowance is damaged, foreign or replaced (Unit 4, `d_3f5cfb4575f2`), over persisted boards through the public interfaces
only. Names of restricted files are synthetic. A module of its own, so the suite runs it beside `tests.test_verify_reports`;
that module's ``-k early_assessment`` filter (Unit 4's public command) loads these cases too.

The module runs unchanged on the failed candidates ``78dc56f3`` and, for the classes from
`TestEarlyAssessmentWithoutIndexes` to `TestEarlyAssessmentContradictions`, ``c3998eec`` as the red control: those use only
fixtures and interfaces they ship. The completion record the later cases damage is new.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._repo_fixtures import completed_hook

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from tests import test_retry_limit as trl  # noqa: E402
from tests.retry_authorization_cases import CHOICES, WS, _changed, _early, _rejected  # noqa: E402
from tests.retry_repeat_evidence_cases import (  # noqa: E402
    GITLAB, LANES, _effects, _handoff, _owner_step, _put_row, _record_sql, _summary, _task_row, _update,
)
from tests.retry_transition_cases import _body, _directed, _post, _run_as, _Transitions  # noqa: E402
from tests.test_findings_ledger import REPO, SHA1, SHA2, SHA3, _register, _seed, card, run  # noqa: E402
from tests.test_orchestrator_unit_guards import _tools  # noqa: E402
from tests.test_retry_limit import (  # noqa: E402
    DIAGNOSIS, REOPENED, _cards, _complete, _db, _full_fix, _rows, _spawn, amendment_card, item, prior_header,
    repeat_board, target_stamp,
)

NAME = "SYNTHETIC_CASE.md"
Edit = Callable[[dict[str, Any]], Any]


@contextlib.contextmanager
def _trail_row(decision: str, edit: Optional[Edit]) -> Iterator[None]:
    """The one stored ``decision`` row with ``edit`` applied (``evidence`` decoded; ``None``: deleted), then restored."""
    names = [r[1] for r in _record_sql("PRAGMA table_info(decisions)")]
    [stored] = _record_sql("SELECT rowid, * FROM decisions WHERE decision = ?", decision)
    rowid, row = stored[0], dict(zip(names, stored[1:], strict=True))
    new = {**row, "evidence": json.loads(row["evidence_json"])}

    def put(values: dict[str, Any]) -> None:
        _record_sql("DELETE FROM decisions WHERE rowid = ?", rowid)
        _record_sql(f"INSERT INTO decisions (rowid, {', '.join(names)}) VALUES (?{', ?' * len(names)})", rowid,
                    *(values[n] for n in names))
    if edit is None:
        _record_sql("DELETE FROM decisions WHERE rowid = ?", rowid)
    else:
        edit(new)
        put({**new, "evidence_json": json.dumps(new["evidence"])})
    try:
        yield
    finally:
        put(row)


def _evidence(**changed: Any) -> Edit:
    """Set evidence terms; ``None`` drops the term."""
    def edit(row: dict[str, Any]) -> None:
        for key, value in changed.items():
            row["evidence"].pop(key) if value is None else row["evidence"].update({key: value})
    return edit


@contextlib.contextmanager
def _card_as(card_id: str, **cols: Any) -> Iterator[None]:
    """Card ``card_id`` with other stored columns (none given: gone), then restored."""
    row = _task_row(card_id)
    if cols:
        _update(card_id, **cols)
    else:
        with contextlib.closing(_db()) as conn, conn:
            conn.execute("DELETE FROM tasks WHERE id = ?", (card_id,))
    try:
        yield
    finally:
        _put_row(row)


class TestEarlyAssessmentOneScopedAnswer(_Transitions):
    """A damaged scope keeps the answer it had; only a row proven another Unit's leaves the Card unanswered."""

    def test_early_assessment_a_stop_that_lost_its_scope_is_never_answered_again(self):
        damage: dict[str, Edit] = {
            "Unit lost": _evidence(unit=None), "Workstream lost": _evidence(workstream=None), "schema lost": _evidence(schema=None),
            "another Unit": _evidence(unit="u2"), "another Workstream": _evidence(workstream="other-ws"),
            "another Card": _evidence(assessment_card_id="t_v1"), "Repository lost": lambda row: row.update(repo_slug=""),
            "another Repository": lambda row: row.update(repo_slug="other-unrelated"),
            "stored under another Workstream": lambda row: row.update(tenant="other-ws") if "tenant" in row
            else row.update(workstream="other-ws")}
        for name, edit in damage.items():
            with self.subTest(damaged=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early(answer="verification_problem")
                with _trail_row("retry_limit_decision", edit):
                    self.frozen(aid, 409, case="stop_scope", damaged=name)
                out = self.step(builds=0, decisions=1, case="stop_scope", damaged=name, phase="restored")
                self.assertEqual(out["retry_limit"]["awaiting"], "none")

    def test_early_assessment_only_a_proven_foreign_row_leaves_the_card_unanswered(self):
        from factonio import trail

        rows: dict[str, tuple[str, dict[str, Any], bool]] = {  # stored Workstream, evidence, proven foreign
            "another Workstream": ("other-ws", {"schema": 1, "workstream": "other-ws", "unit": "u1"}, True),
            "another Unit without a schema": (WS, {"workstream": WS, "unit": "u2"}, True),
            "this Unit under another Workstream": ("other-ws", {"schema": 1, "workstream": WS, "unit": "u1"}, False)}
        for name, (stored, evidence, foreign) in rows.items():
            with self.subTest(row=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early()
                trail.log_decision("retry_limit_decision", workstream=stored, repo_slug="acme-svc", phase="build", card_id=aid,
                                   actor="cli", why="w", evidence={**evidence, "assessment_card_id": aid,
                                                                   "choice": "verification_problem"})
                served, first, again = _owner_step(), _post(aid), _post(aid)
                out, effects = _spawn(_tools()), _effects()
                _summary(case="foreign_row", row=name, served=served, statuses=[first, again], ok=out["ok"], **effects)
                self.assertEqual((served[2], first, again), (CHOICES, 201, 409) if foreign else ([], 409, 409))
                self.assertEqual((out["ok"], effects["spawn_build"]), (foreign, int(foreign)))


class TestEarlyAssessmentDurableEpisode(_Transitions):
    """An unanswered episode outlives the Build it assessed, and its creation proof is never rebuilt from today's."""

    def test_early_assessment_a_lost_or_moved_assessed_build_releases_no_hold(self):
        damage: dict[str, Callable[[], dict[str, Any]]] = {
            "gone": dict, "another Unit": lambda: {"body": str(_cards()["t_b2"]["body"]).replace("`u1`", "`u2`")},
            "no Build any more": lambda: {"title": "x", "skills": None}}
        for lane, (name, cols), also in itertools.product(LANES, damage.items(), (None, "assessment", "every Build")):
            facts = {"case": "assessed_build", "lane": lane, "build": name, "also_lost": also}
            with self.subTest(**facts), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=9)
                aid = _early(lane)
                stack.enter_context(_card_as("t_b2", **cols()))
                if also is not None:
                    stack.enter_context(_card_as(aid if also == "assessment" else "t_b1"))
                self.step(builds=0, decisions=0, phase="damaged", **facts)
                if also is None:
                    self.frozen(aid, 503, phase="damaged_answer", **facts)
                stack.close()
                self.answered_once(aid, **facts)

    def test_early_assessment_another_units_lost_build_is_no_veto(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            repeat_board({**REOPENED, "prior_findings": [trl.FIXED_F1], "findings": [dict(trl.UNRELATED)]})
            trail.record_transition("spawn_assessment", workstream=WS, repo_slug="acme-svc", phase="build", card_id="t_gone",
                                    why="w", result="spawned", evidence={
                                        "idempotency_key": f"retry-assessment:{WS}:u2:t_gone_build", "unit": "u2",
                                        "newest_build_id": "t_gone_build"})
            self.step(builds=1, decisions=0, ok=True, case="assessed_build", build="another Unit's is gone")

    def test_early_assessment_a_lost_or_contradicted_creation_record_never_takes_todays_evidence(self):
        def shortened(keep: int) -> Edit:
            return lambda row: row["evidence"].update(governing=row["evidence"]["governing"][:keep])
        damage: dict[str, Optional[Edit]] = {"record gone": None, "one run left": shortened(1), "no run left": shortened(0),
                                             "another Unit": _evidence(unit="u2"), "Unit lost": _evidence(unit=None)}
        for (name, edit), changed in itertools.product(damage.items(), (False, True)):
            facts = {"case": "creation_record", "damaged": name, "opening_run_changed": changed}
            with self.subTest(**facts), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=9)
                aid = _early()
                stack.enter_context(_trail_row("spawn_assessment", edit))
                if changed:
                    stack.enter_context(_changed("t_b1", lambda meta: {**meta, "head_sha": SHA3}))
                blocked = _handoff(aid, {**_full_fix(aid), **DIAGNOSIS}) is not None
                _summary(phase="handoff", handoff_blocked=blocked, **facts)
                self.assertTrue(blocked)
                before = _effects()
                self.assertEqual((_owner_step()[2], _post(aid), _spawn(_tools())["ok"], _effects()), ([], 503, False, before))
                _summary(phase="damaged", enabled=[], status=503, **facts, **before)
                stack.close()
                self.answered_once(aid, **facts)

    def test_early_assessment_a_shortened_opening_list_and_answer_hide_no_damage(self):
        def shorten(row: dict[str, Any]) -> None:
            row["evidence"]["governing"] = row["evidence"]["governing"][1:]
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            _early(answer="complete_fix")
            with _trail_row("spawn_assessment", shorten), _trail_row("retry_limit_decision", shorten), \
                    _changed("t_b1", lambda _meta: "{"):
                self.step(builds=0, decisions=1, case="evidence_list", kept="both shortened alike")
            self.step(builds=1, decisions=1, ok=True, case="evidence_list", kept="both restored")

    def test_early_assessment_malformed_stop_counts_authorize_nothing_and_break_no_read(self):
        line = "- Retry assessment: retries 1 of 9\n"
        lines = {"contradicting": line.replace("1 of 9", "7 of 12"), "indented": "  " + line.replace("1 of 9", "7 of 12"),
                 "negative": line.replace("1 of", "-1 of"), "partial": line.replace("of 9", "of ?"),
                 "oversized": line.replace("1 of", "1" * 4500 + " of")}
        for name, shown in lines.items():
            with self.subTest(line=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early()
                with _body(aid, lambda b, _shown=shown: b.replace(line, _shown, 1)):
                    self.frozen(aid, 503, case="stop_counts", line=name)
                    if name == "contradicting":
                        with _trail_row("spawn_assessment", _evidence(retries_used=None, max_retries=None)):
                            self.frozen(aid, 503, case="stop_counts", line="contradicting, none recorded")
                self.answered_once(aid, case="stop_counts", line=name)

    def test_early_assessment_the_header_alone_never_states_the_stop_counts(self):
        from tests.test_v2_retry_limit import _Api

        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            repeat_board(REOPENED)
            aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
            _complete(aid, _full_fix(aid))
            trl.original_contract(aid)
            _record_sql("UPDATE decisions SET evidence_json = json_remove(evidence_json, '$.retries_used', '$.max_retries') "
                        "WHERE card_id = ?", aid)
            _update(aid, body=str(_cards()[aid]["body"]).replace("retries 1 of 1", "retries 7 of 12"))
            [item] = _Api().inbox()
            why = item["intervention"]["why"]
            _summary(case="stop_counts", line="legacy record without counts", why=why)
            self.assertIn("after an unrecorded number of Retries", why)
            self.assertNotIn("7", why)

    def test_early_assessment_a_newest_build_without_a_readable_completion_opens_no_assessment(self):
        for state in ("run cancelled", "run truncated", "run intact"):
            with self.subTest(newest_build=state), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                trl.at_limit()
                with contextlib.closing(_db()) as conn, conn:
                    if state == "run truncated":
                        conn.execute("UPDATE task_runs SET metadata = '{' WHERE task_id = 't_b2'")
                    elif state == "run cancelled":
                        conn.execute("UPDATE task_runs SET outcome = 'cancelled' WHERE task_id = 't_b2'")
                self.step(builds=0, decisions=0, assessments=int(state == "run intact"), case="at_the_limit", newest_build=state)


class TestEarlyAssessmentServedRepair(_Transitions):
    """The owner approves the repair that was served, for the Build that was assessed, in this Repository."""

    def test_early_assessment_governing_damage_after_the_answer_to_a_linked_sibling_spends_nothing_until_restored(self):
        self.governing_damage_after_the_answer(trl.LINKED)

    def test_early_assessment_a_result_changed_after_it_was_served_is_not_what_the_owner_confirmed(self):
        from tests.test_v2_retry_limit import _Api

        def rerun(aid: str) -> None:
            _complete(aid, {**_full_fix(aid), **DIAGNOSIS, "recommendation": "OTHER REPAIR"})
        def fix(meta: dict[str, Any]) -> dict[str, Any]:
            return {**meta, "inventory": [{**meta["inventory"][0], "fix": "OTHER REPAIR"}]}
        changes: dict[str, Any] = {"unchanged": None, "inventory edited": fix, "replacement run": rerun,
                                   "recommendation edited": lambda meta: {**meta, "recommendation": "OTHER REPAIR"}}
        for name, change in changes.items():
            with self.subTest(changed=name), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=9)
                aid, api = _early(), _Api()
                pins = next(a["pins"] for a in api.unit()["actions"] if a["pins"].get("choice") == "complete_fix")
                if change is rerun:
                    rerun(aid)
                elif change is not None:
                    stack.enter_context(_changed(aid, change))
                    self.assertEqual(_owner_step()[2], [])  # a later read neither serves nor adopts the other result
                status, effects = api.post({**pins, "confirmed": True}).status_code, _effects()
                _summary(case="served_result", changed=name, status=status, **effects)
                self.assertEqual((status, effects["decisions"]), (201, 1) if change is None else (409, 0))
                self.assertIs(_spawn(_tools())["ok"], change is None)
                stack.close()
                if change not in (None, rerun):
                    self.answered_once(aid, case="served_result", changed=name)

    def test_early_assessment_an_answer_stays_with_the_change_it_assessed(self):
        other = {"head_sha": SHA3, "repo": REPO, "pr_number": 8}
        for lane, when, target in itertools.product(LANES, ("before the answer", "after the answer"), (
                "another Change", "running again", "a newer report")):
            facts = {"case": "assessed_target", "lane": lane, "when": when, "newest": target}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early(lane, answer=None if when.startswith("before") else "complete_fix")
                decided = int(when.startswith("after"))
                if target == "a newer report":
                    trl.supersede(lane, (7, 7), "related_prior", "rerun")
                else:
                    _complete("t_b2", other)
                    if target == "running again":
                        _update("t_b2", status="running")
                    if decided:
                        self.step(builds=0, decisions=1, phase="moved", **facts)
                    else:
                        self.frozen(aid, 503, phase="moved", **facts)
                    with contextlib.closing(_db()) as conn, conn:
                        conn.execute("DELETE FROM task_runs WHERE id = (SELECT MAX(id) FROM task_runs WHERE task_id = 't_b2')")
                    _update("t_b2", status="done")
                if decided:
                    self.step(builds=1, decisions=1, ok=True, phase="assessed_target", **facts)
                else:
                    self.answered_once(aid, **facts)

    def test_early_assessment_only_this_repositorys_completed_amendment_ends_the_wait(self):
        amendments = {"completed": ("done", "completed", REPO), "cancelled": ("done", "cancelled", REPO),
                      "reclaimed": ("done", "reclaimed", REPO), "archived after completion": ("archived", "completed", REPO),
                      "archived reclaimed": ("archived", "reclaimed", REPO), "no recorded run": ("done", None, REPO),
                      "another Repository": ("done", "completed", "other/other")}
        for name, (status, outcome, repo) in amendments.items():
            unlocks = name in ("completed", "archived after completion", "no recorded run")
            with self.subTest(amendment=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                amend = amendment_card(_directed(mode="feature"), "approach", status=status)
                amend["body"] = amend["body"].replace("- Workstream:", f"- Repository: `{repo}`\n- Workstream:", 1)
                _seed([amend], {"t_am": [{**run(), "outcome": outcome}] if outcome else []})
                served = _owner_step()[0]
                self.step(builds=int(unlocks), decisions=1, ok=unlocks, case="amendment", amendment=name, served=served)
                self.assertEqual(served, "build_allowed" if unlocks else "amendment")

    def test_early_assessment_a_grant_waits_visibly_for_the_running_verification(self):
        for lane, choice, status in itertools.product(LANES, ("complete_fix", "different_approach"), ("running", "done")):
            facts = {"case": "verify_wait", "lane": lane, "choice": choice, "replacement_verify": status}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                if choice == "complete_fix":
                    _early(lane, answer=choice)
                else:
                    _directed()
                _seed([{**card("t_next", lane, 8, header=target_stamp(7, SHA2, 1), status=status), "parents": ("t_b2",)}],
                      {"t_next": [] if status == "running" else [run("reject", [dict(trl.UNRELATED)], head_sha=SHA2)]})
                served, done = _owner_step()[0], status == "done"
                self.step(builds=int(done), decisions=1, ok=done, served=served, **facts)
                self.assertEqual(served, "build_allowed" if done else "verify")
                if not done:  # the same unspent answer once it finished
                    _complete("t_next", {"verdict": "reject", "findings": [dict(trl.UNRELATED)], "head_sha": SHA2})
                    self.step(builds=1, decisions=1, ok=True, phase="finished", **facts)

    def test_early_assessment_a_limit_lowered_while_waiting_for_the_lock_governs_the_request(self):
        from factonio.orchestrator import build
        from factonio.repos import update_repo

        for board, when in itertools.product(("repeat", "independent"), ("unchanged", "before", "waiting")):
            facts = {"case": "limit_race", "board": board, "lowered": when}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED) if board == "repeat" else trl.at_limit()
                if when == "before":
                    update_repo(REPO, max_retries=1)
                real = build.kanban_spawn_lock

                @contextlib.contextmanager
                def lock(*args: Any, _when: str = when, _real: Any = real, **kwargs: Any) -> Iterator[None]:
                    if _when == "waiting":
                        update_repo(REPO, max_retries=1)
                    with _real(*args, **kwargs):
                        yield
                with mock.patch.object(build, "kanban_spawn_lock", lock):
                    ordinary = board == "independent" and when == "unchanged"
                    out = self.step(builds=int(ordinary), decisions=0, assessments=int(not ordinary), ok=ordinary, **facts)
                if not ordinary:
                    limit = out["retry_limit"]
                    self.assertEqual((limit["trigger"], limit["max_retries"]),
                                     ("repeated_defect", 9) if when == "unchanged" else ("retry_limit", 1))

    def test_early_assessment_no_read_or_build_repeats_a_restricted_name_of_the_result(self):
        from tests.test_v2_retry_limit import _Api

        for source, field in itertools.product(("t_b1", "assessment"), ("fix", "finding_ids", "why", "recommendation", None)):
            facts = {"case": "restricted_result", "restricted_by": source, "field": field}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED)
                note = {"notes": f"holdout/u1/{NAME}"}
                if source == "t_b1":
                    trl._alter("t_b1", **note)
                aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                meta = {**_full_fix(aid), **DIAGNOSIS, **(note if source == "assessment" else {})}
                first = meta["inventory"][0]
                if field == "fix":
                    first["fix"] = f"cover {NAME}"
                elif field == "finding_ids":
                    first["finding_ids"].append(NAME)
                elif field is not None:
                    meta[field] = f"see {NAME}"
                _complete(aid, meta)
                before, inbox = json.dumps(_Api().unit()), json.dumps(_Api().inbox())
                if field in ("fix", "finding_ids", "recommendation"):  # the repair, or the recorded reason, would not arrive
                    self.assertNotIn(NAME.lower(), (before + inbox).lower())
                    self.assertNotIn("complete_fix", _owner_step()[2])
                    refused = _post(aid)
                    self.step(builds=0, decisions=0, phase="refused", status=refused, **facts)
                    self.assertEqual(refused, 422)
                    _complete(aid, {**_full_fix(aid), **DIAGNOSIS})
                    self.answered_once(aid, **facts)
                    continue
                self.assertEqual(_post(aid), 201)
                build = self.step(builds=1, decisions=1, ok=True, **facts)["task_id"]
                body = str(_cards()[build]["body"])
                shown = [NAME.lower() in text.lower() for text in (before, inbox, json.dumps(_Api().unit()), body, json.dumps(
                    _rows("retry_limit_decision")))]
                _summary(shown=shown, safe_inventory_shown=first["location"] in body, phase="rendered", **facts)
                self.assertEqual(shown, [False] * 5)
                self.assertIn(first["location"], body)  # the safe inventory stays
                self.assertIn(first["fix"], body)


class TestEarlyAssessmentSingleVariations(_Transitions):
    """One identity, parent or completion field varied at a time, each named with its routing and writes."""

    def test_early_assessment_each_identity_varied_alone_in_each_round_proves_no_repeat(self):
        url = "https://{}/" + REPO + "{}7"
        lab = {"forge": "gitlab", "host": GITLAB}
        varied: dict[str, tuple[dict[str, Any], bool, dict[str, Any], bool]] = {  # registration, local, report, stops
            "none (numbered)": ({}, False, {"published_pr": url.format("github.com", "/pull/")}, True),
            "none (host with port)": (lab, False, {"published_pr": url.format(GITLAB, "/-/merge_requests/")}, True),
            "none (local)": ({}, True, {}, True),
            "forge": ({}, False, {"published_pr": url.format("github.com", "/-/merge_requests/")}, False),
            "host": ({}, False, {"published_pr": url.format("github.example.com", "/pull/")}, False),
            "port": (lab, False, {"published_pr": url.format("gitlab.example.com:9443", "/-/merge_requests/")}, False),
            "Repository": ({}, False, {"repo": "other/repo", "pr_number": 7}, False),
            "number": ({}, False, {"repo": REPO, "pr_number": 8}, False),
            "revision": ({}, False, {"head_sha": SHA3}, False), "local revision": ({}, True, {"head_sha": SHA3}, False),
            "branch": ({}, True, {"branch": "wt/other"}, False), "base": ({}, True, {"base_branch": "develop"}, False)}
        for lane, number, (name, (registration, local, report, stops)) in itertools.product(LANES, (1, 2), varied.items()):
            facts = {"case": "identity", "lane": lane, "round": number, "varied": name}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9, **registration)
                repeat_board(REOPENED, lane=lane, prs=(None, None) if local else (7, 7))
                trl._alter(f"t_v{number}", **report)
                out = self.step(builds=int(not stops), decisions=0, assessments=int(stops), ok=not stops, **facts)
                self.assertEqual((out.get("retry_limit") or {}).get("trigger"), "repeated_defect" if stops else None)

    def test_early_assessment_each_round_needs_its_own_build_not_the_other_rounds(self):
        for lane, number, parent in itertools.product(LANES, (1, 2), ("own", "the other round's", "another Unit's")):
            facts = {"case": "parent", "lane": lane, "round": number, "sole_parent": parent}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED, lane=lane)
                _seed([card("t_x", "build", 1, unit="u2")], {"t_x": [run(pr_number=8, repo=REPO, head_sha=SHA3)]})
                build = {"own": f"t_b{number}", "the other round's": f"t_b{3 - number}", "another Unit's": "t_x"}[parent]
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("UPDATE task_links SET parent_id = ? WHERE child_id = ?", (build, f"t_v{number}"))
                stops = parent == "own"
                self.step(builds=int(not stops), decisions=0, assessments=int(stops), ok=not stops, **facts)

    def test_early_assessment_a_panel_member_linked_to_another_round_still_belongs_to_its_panel(self):
        panel = trl.PANEL
        for lane, number, parent in itertools.product(LANES, (1, 2), ("own", "the other round's")):
            facts = {"case": "panel_parent", "lane": lane, "round": number, "passing_member_parent": parent}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED, lane=lane)
                rejecting, own = f"t_v{number}", parent == "own"
                body = str(_cards()[rejecting]["body"])
                _update(rejecting, body=body.replace("\n## Unit", panel.format("shared", "openai") + "\n## Unit", 1))
                head = json.loads(_cards_run(rejecting))["head_sha"]
                member = card("t_vp", lane, 2 * number - 1, header=target_stamp(7, head, number - 1) + (
                    prior_header() if number == 2 else "") + panel.format("shared", "anthropic"))
                _seed([{**member, "parents": (f"t_b{number if own else 3 - number}",)}],
                      {"t_vp": [run("pass", [], head_sha=head, **({"prior_findings": [trl.FIXED_F1]} if number == 2 else {}))]})
                self.step(builds=int(not own), decisions=0, assessments=int(own), ok=not own, **facts)

    def test_early_assessment_a_stacked_target_base_must_agree_with_the_delivered_one(self):
        for lane, number, stamped in itertools.product(LANES, (1, 2), ("main", "develop")):
            facts = {"case": "stacked_base", "lane": lane, "round": number, "target_base": stamped, "delivered_base": "main"}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED, lane=lane, prs=(None, None))
                build = f"t_b{number}"
                _update(build, body=str(_cards()[build]["body"]).replace(
                    "\n## Unit", f"- Target base branch: `{stamped}`\n\n## Unit", 1))
                stops = stamped == "main"
                self.step(builds=int(not stops), decisions=0, assessments=int(stops), ok=not stops, **facts)

    def test_early_assessment_completion_names_each_missing_or_invalid_field_and_authorizes_nothing(self):
        bad: dict[str, tuple[Any, ...]] = {"diagnosis": (None, "a guess", 7), "recurrence": (None, "  ", 7), "disproof": (None, "  ", 7)}
        for lane in LANES:
            with self.subTest(lane=lane), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED, lane=lane)
                aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                good = {**_full_fix(aid), **DIAGNOSIS}
                for field, value in [(f, v) for f, values in bad.items() for v in values]:
                    meta = {k: v for k, v in good.items() if k != field} | ({} if value is None else {field: value})
                    before, directive = _effects(), _handoff(aid, meta) or {}
                    named = [f for f in bad if f"metadata.{f} must" in directive.get("message", "")]
                    status, out, after = _post(aid), _spawn(_tools()), _effects()
                    _summary(case="completion", lane=lane, field=field, variation="missing" if value is None else
                             "wrong type" if value == 7 else "invalid", completion=directive.get("action", "allowed"),
                             named=named, answer=status, ok=out["ok"], awaiting=out["retry_limit"]["awaiting"], **after)
                    self.assertEqual((directive.get("action"), named), ("block", [field]))
                    self.assertEqual((status, out["ok"], out["retry_limit"]["awaiting"], after), (422, False, "assessment", before))
                directive = _handoff(aid, good)
                _summary(case="completion", lane=lane, field=None, variation="valid control",
                         completion=(directive or {}).get("action", "allowed"), named=[], **_effects())
                self.assertIsNone(directive)
                _complete(aid, good)
                self.answered_once(aid, case="completion", lane=lane)


class TestEarlyAssessmentWithoutIndexes(_Transitions):
    """An unanswered Card holds its Build although neither its key nor its creation record names it any more."""

    def test_early_assessment_losing_every_index_neither_frees_the_repair_nor_assesses_it_twice(self):
        other = f"retry-assessment:{WS}:u2:t_b2"
        damage: dict[str, tuple[Optional[dict[str, Any]], Optional[Edit]]] = {  # the Card's key, its creation record
            "none": (None, _evidence()), "key": ({"idempotency_key": None}, _evidence()), "record": (None, None),
            "key and record": ({"idempotency_key": None}, None),
            "key and recorded key": ({"idempotency_key": None}, _evidence(idempotency_key=None)),
            "both name another Unit": ({"idempotency_key": other}, _evidence(idempotency_key=other, unit="u2"))}
        for lane, linked, (name, (cols, edit)) in itertools.product(LANES, (True, False), damage.items()):
            facts = {"case": "lost_indexes", "lane": lane, "still_linked": linked, "lost": name}
            with self.subTest(**facts), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=9)
                aid = _early(lane, second=trl.LINKED)
                if not linked:
                    trl.supersede(lane, (7, 7), "related_prior", "rerun")
                stack.enter_context(_trail_row("spawn_assessment", edit))
                if cols is not None:
                    stack.enter_context(_card_as(aid, **cols))
                outs = [_spawn(_tools())["ok"] for _ in range(2)]
                effects, served = _effects(), _owner_step()[2]
                _summary(**facts, ok=outs, enabled=served, **effects)
                self.assertEqual((outs, effects["assessments"], effects["spawn_build"], effects["decisions"]),
                                 ([False, False], [aid], 0, 0))
                self.assertEqual(served, CHOICES if name == "none" else [])
                if name != "none":
                    self.frozen(aid, 503, phase="answer", **facts)
                stack.close()
                self.answered_once(aid, **facts)

    def test_early_assessment_an_original_card_without_indexes_stays_the_one_that_is_answered(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            aid = _early()
            trl.original_contract(aid)
            _update(aid, idempotency_key=None)
            _record_sql("DELETE FROM decisions WHERE card_id = ?", aid)
            out = self.step(builds=0, decisions=0, assessments=0, case="lost_indexes", contract="original")
            self.assertEqual((out["retry_limit"]["assessment_task_id"], _effects()["assessments"]), (aid, [aid]))
            self.assertEqual((_post(aid), _spawn(_tools())["ok"], _effects()["assessments"]), (201, True, [aid]))

    def test_early_assessment_an_unindexed_card_of_another_unit_or_an_older_build_is_no_veto(self):
        for name in ("another Unit", "an older Build", "this Unit's newest Build"):
            with self.subTest(card=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board({**REOPENED, "prior_findings": [trl.FIXED_F1], "findings": [dict(trl.UNRELATED)]})
                stamps = (f"- Repository: `{REPO}` (`/r`)\n- Workstream: `{WS}`\n- Unit: `{'u2' if name == 'another Unit' else 'u1'}`\n"
                          f"{trl.ra.TRIGGER_STAMP}\n")
                _seed([{**card("t_as", "build", 1 if name == "an older Build" else 9), "title": "[assess] Repeated defect: x",
                        "skills": json.dumps(["factonio:assess"]), "body": f"## Factonio Retry Assessment Card\n{stamps}\n## A\n"}],
                      {"t_as": [run()]})
                held = name.startswith("this")
                self.step(builds=int(not held), decisions=0, assessments=0, ok=not held, case="unindexed_card", card=name)

    def test_early_assessment_a_new_stop_without_its_recorded_counts_is_not_decidable(self):
        line = "- Retry assessment: retries 1 of {}\n"
        lost: dict[str, dict[str, Any]] = {
            "both": {"retries_used": None, "max_retries": None}, "used": {"retries_used": None}, "limit": {"max_retries": None},
            "used is a list": {"retries_used": []}, "limit is an object": {"max_retries": {}}, "used is text": {"retries_used": "1"},
            "used is true": {"retries_used": True}, "limit is negative": {"max_retries": -1}, "nothing": {}}
        for cap, shown, (name, change) in itertools.product((9, 1), (True, False), lost.items()):
            facts = {"case": "recorded_counts", "max_retries": cap, "line_shown": shown, "damaged": name}
            display = line.format(cap)
            with self.subTest(**facts), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=cap)
                aid = _early()
                if not shown:
                    stack.enter_context(_body(aid, lambda b, _line=display: b.replace(_line, "", 1)))
                stack.enter_context(_trail_row("spawn_assessment", _evidence(**change)))
                items = [i for i in _inbox() if i["needs_you"]]
                self.assertEqual(len(items), int(name == "nothing"))
                if name != "nothing":
                    self.frozen(aid, 503, **facts)
                    stack.close()
                self.answered_once(aid, **facts)

    def test_early_assessment_a_new_limit_card_without_its_creation_record_is_not_a_legacy_one(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            aid = _early()
            with _trail_row("spawn_assessment", None):
                self.frozen(aid, 503, case="recorded_counts", damaged="record gone", max_retries=1)
            self.answered_once(aid, case="recorded_counts", damaged="record gone", max_retries=1)


class TestEarlyAssessmentConfirmedAcrossProcesses(_Transitions):
    """A confirmation is of the result its run completed with, whichever dashboard process served or answers it."""

    def test_early_assessment_another_process_or_a_restart_never_confirms_a_changed_result(self):
        def fix(meta: dict[str, Any]) -> dict[str, Any]:
            return {**meta, "inventory": [{**meta["inventory"][0], "fix": "NOT SERVED"}]}
        changes: dict[str, Any] = {"unchanged": None, "inventory": fix,
                                   "recommendation": lambda meta: {**meta, "recommendation": "NOT SERVED"}}
        for cap, (name, change), again in itertools.product((9, 1), changes.items(), (False, True)):
            facts = {"case": "served_elsewhere", "max_retries": cap, "changed": name, "read_again_after": again}
            with self.subTest(**facts), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=cap)
                aid = _early()
                pins = _served_by_another_process()
                self.assertEqual(pins["assessment_card_id"], aid)
                if change is not None:
                    stack.enter_context(_changed(aid, change))
                if again:  # another client reads the changed result before the first one answers
                    self.assertEqual(_served_by_another_process(), {} if change is not None else pins)
                status, effects = _answer(pins), _effects()
                built = _spawn(_tools())["ok"]
                _summary(**facts, status=status, built=built, **effects)
                self.assertEqual((status, effects["decisions"], built), (201, 1, True) if change is None else (409, 0, False))
                stack.close()
                if change is not None:
                    self.answered_once(aid, **facts)

    def test_early_assessment_nothing_but_the_completion_makes_a_result_decidable(self):
        """The record of the completing run is lost, also with the result replaced under the same run: no read, restart or
        confirmation makes another, on either opening; the record as it was makes the same choices usable again."""
        def other(meta: dict[str, Any]) -> dict[str, Any]:
            return {**meta, "recommendation": "NOT COMPLETED"}
        for cap, change in itertools.product((9, 1), (None, other)):
            facts = {"case": "completion_lost", "max_retries": cap, "changed": change is not None}
            with self.subTest(**facts), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=cap)
                aid = _early()
                pins = _pins(aid)
                stack.enter_context(_trail_row("complete_assessment", None))
                if change is not None:
                    stack.enter_context(_changed(aid, change))
                before = _answer(pins)
                self.assertEqual(_served_by_another_process(), {})
                self.frozen(aid, 409, **facts)
                self.assertEqual((before, _answer(pins), _rows("complete_assessment")), (409, 409, []))
                code, out = trl.TestOwnerDecision()._decide(aid, "complete_fix", "--confirm")
                self.assertEqual((code, _effects()["decisions"]), (1, 0), out)
                stack.close()
                self.answered_once(aid, **facts)

    def test_early_assessment_a_confirmation_needs_no_earlier_read_and_reads_write_nothing(self):
        for read_first in (False, True):
            with self.subTest(read_first=read_first), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                aid = _early()
                before = _stored(home)
                if read_first:
                    self.assertEqual(_owner_step(), ("owner_decision", aid, CHOICES))
                    self.assertEqual((_owner_step(), len(_inbox())), (("owner_decision", aid, CHOICES), 1))
                    self.assertEqual(_stored(home), before)
                self.assertEqual(_answer(_pins(aid)), 201)
                self.step(builds=1, decisions=1, ok=True, case="confirmed", read_first=read_first)

    def test_early_assessment_only_the_run_that_completed_the_card_is_bound_once(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _early()
            run_id, [bound] = _pins(aid)["expected_run_id"], _rows("complete_assessment")
            self.assertEqual((bound["card_id"], bound["evidence"]["assessment_run_id"]), (aid, run_id))
            report = {"task_id": aid, "board": None, "assignee": "factonio", "summary": None}
            with _changed(aid, lambda meta: {**meta, "recommendation": "NOT COMPLETED"}):
                completed_hook(**report, run_id=run_id)  # a replay never rebinds the run
            for wrong in ({"run_id": run_id + 1}, {"run_id": None}, {"run_id": True}, {"run_id": run_id, "task_id": "t_b2"}):
                completed_hook(**{**report, **wrong})
            self.assertEqual(_rows("complete_assessment"), [bound])
            for outcome in ("cancelled", "reclaimed"):
                with _trail_row("complete_assessment", None), _run_as(aid, outcome=outcome):
                    completed_hook(**report, run_id=run_id)
                    self.assertEqual(_rows("complete_assessment"), [])
            self.answered_once(aid, case="bound_once")

    def test_early_assessment_the_real_completion_of_a_worker_process_is_what_the_owner_confirms(self):
        """Hermes itself completes the Card in one process with the plugin loaded as a worker loads it; another one confirms
        it, and a third Build request spends it."""
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            repeat_board(REOPENED)
            aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
            plugins = home / "plugins"
            plugins.mkdir(parents=True, exist_ok=True)
            (plugins / "factonio").symlink_to(PLUGIN_ROOT)
            (home / "config.yaml").write_text("plugins:\n  enabled: [factonio]\n", encoding="utf-8")
            _in_a_process(_WORKER, aid, json.dumps({**_full_fix(aid), **DIAGNOSIS}))
            [bound] = _rows("complete_assessment")
            self.assertEqual(bound["evidence"]["assessment_run_id"], _pins(aid)["expected_run_id"])
            self.answered_once(aid, case="real_completion")

    def test_early_assessment_an_unavailable_store_is_never_an_invalid_request(self):
        from factonio.orchestrator import guards
        from tests.test_v2_retry_limit import _Api

        reads = ("query_retry_decisions", "query_decisions_in_append_order", "load_card_parents", "build_parents")
        for cap, name in itertools.product((9, 1), (None, *reads)):
            facts = {"case": "store_down", "max_retries": cap, "failed_read": name}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=cap)
                aid = _early()
                pins = next(a["pins"] for a in _Api().unit()["actions"] if a["pins"].get("choice") == "complete_fix")
                if name is not None:
                    with mock.patch.object(guards, name, side_effect=sqlite3.OperationalError("unavailable")) as read:
                        status = _answer(pins)
                        out = _spawn(_tools())
                    _summary(**facts, calls=read.call_count > 0, status=status, ok=out["ok"], **_effects())
                    self.assertEqual((status, out["ok"], _effects()["decisions"]), (503, False, 0))
                    self.assertGreater(read.call_count, 0)
                self.answered_once(aid, **facts)


class TestEarlyAssessmentContradictions(_Transitions):
    """A contradicting line, panel member or report never disappears from what it contradicts."""

    def test_early_assessment_an_amendment_naming_a_second_identity_ends_no_wait(self):
        own = f"- Repository: `{REPO}`\n"
        decision = "- Amendment for decision: `d_ffffffffffff`\n"
        headers = {"own": (own, True), "none": ("", True), "indented foreign": (" - Repository: `other/other`\n", False),
                   "own, then indented foreign": (own + "  - Repository: `other/other`\n", False),
                   "own, then foreign in a tab": (own + "\t- repository: other/other\n", False),
                   "own, then unbulleted foreign": (own + "Repository: `other/other`\n", False),
                   "own twice": (own * 2, False), "a second Workstream": (own + "  - Workstream: `other-ws`\n", False),
                   "a second Unit": (own + "  - Unit: `u2`\n", False), "a second decision": (own + "  " + decision, False),
                   "a second amendment": (own + "  - Amendment: `spec_conflict`\n", False)}
        for name, (lines, unlocks) in headers.items():
            with self.subTest(header=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                amend = amendment_card(_directed(mode="feature"), "approach", status="done")
                amend["body"] = amend["body"].replace("- Workstream:", f"{lines}- Workstream:", 1)
                _seed([amend], {"t_am": [run()]})
                served = _owner_step()[0]
                self.step(builds=int(unlocks), decisions=1, ok=unlocks, case="amendment_header", header=name, served=served)
                self.assertEqual(served, "build_allowed" if unlocks else "amendment")

    def test_early_assessment_a_card_naming_a_second_identity_is_not_decidable(self):
        for line in ("  - Repository: `other/other`\n", "  - Workstream: `other-ws`\n", "  - Unit: `u2`\n"):
            with self.subTest(line=line), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                aid = _early()
                with _body(aid, lambda b, _line=line: b.replace("- Workstream:", f"{_line}- Workstream:", 1)):
                    self.frozen(aid, 503, case="assessment_header", line=line.strip())
                self.answered_once(aid, case="assessment_header", line=line.strip())

    def test_early_assessment_an_obsolete_split_panel_vetoes_no_newer_verdict(self):
        for lane, number, split in itertools.product(LANES, (1, 2), (False, True)):
            facts = {"case": "obsolete_panel", "lane": lane, "round": number, "member_linked_elsewhere": split}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED, lane=lane)
                head, at = (SHA1, SHA2)[number - 1], int(_task_row("t_v1")["created_at"]) - 1  # before either Verdict
                _seed([{**card(f"t_p{n}", lane, 0, header=target_stamp(7, head, number - 1) + trl.PANEL.format("old", vendor)),
                        "created_at": at, "parents": (f"t_b{3 - number if split and n == 2 else number}",)}
                       for n, vendor in ((1, "openai"), (2, "anthropic"))],
                      {f"t_p{n}": [run("pass", [], head_sha=head)] for n in (1, 2)})
                out = self.step(builds=0, decisions=0, **facts)
                self.assertEqual(out["retry_limit"]["trigger"], "repeated_defect")

    def test_early_assessment_a_governing_member_stamped_for_another_unit_still_contradicts_its_panel(self):
        for lane, number, (unit, pr), cap in itertools.product(LANES, (1, 2), (("u1", 7), ("u1", 8), ("u2", 8), ("u2", 7)), (9, 1)):
            facts = {"case": "panel_unit", "lane": lane, "round": number, "member_unit": unit, "member_change": pr, "max_retries": cap}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=cap)
                repeat_board(REOPENED, lane=lane)
                rejecting, head = f"t_v{number}", (SHA1, SHA2)[number - 1]
                _update(rejecting, body=str(_cards()[rejecting]["body"]).replace(
                    "\n## Unit", trl.PANEL.format("shared", "openai") + "\n## Unit", 1))
                stamp = target_stamp(pr, head, number - 1) + (prior_header() if number == 2 else "")
                _seed([{**card("t_vp", lane, 2 * number - 1, unit=unit, header=stamp + trl.PANEL.format("shared", "anthropic")),
                        "parents": (f"t_b{number}",)}],
                      {"t_vp": [run("pass", [], head_sha=head, **({"prior_findings": [trl.FIXED_F1]} if number == 2 else {}))]})
                stops = (unit, pr) == ("u1", 7)
                if cap == 9:
                    self.step(builds=int(not stops), decisions=0, assessments=int(stops), ok=not stops, **facts)
                    continue
                aid = str(self.step(builds=0, decisions=0, **facts)["retry_limit"]["assessment_task_id"])
                _complete(aid, _full_fix(aid))  # the limit still assesses once, and its own proof stays readable
                self.answered_once(aid, **facts)

    def test_early_assessment_no_later_card_repeats_a_name_another_report_restricted(self):
        name = "violet-example-Z412.md"
        note = {"notes": f"holdout/u1/{name}"}
        for source, answer in itertools.product((None, "t_b1", "t_v2", "assessment"), ("complete_fix", "different_approach")):
            facts = {"case": "restricted_ledger", "restricted_by": source, "answer": answer}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                trl._mode("feature")
                repeat_board(REOPENED, first={**trl.F1, "issue": f"{name} is unescaped"})
                if source in ("t_b1", "t_v2"):
                    trl._alter(source, **note)
                aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                _complete(aid, {**_full_fix(aid), **DIAGNOSIS, **(note if source == "assessment" else {})})
                self.assertEqual(_post(aid, answer), 201)
                bodies = {"assessment": str(_cards()[aid]["body"])}
                if answer == "complete_fix":
                    later = self.step(builds=1, decisions=1, ok=True, **facts)["task_id"]
                    bodies["verify"] = _verify_sections()
                else:
                    later = _amend()
                bodies["later"] = str(_cards()[later]["body"])
                shown = {k: name.lower() in v.lower() for k, v in bodies.items()}
                _summary(phase="rendered", shown=shown, **facts)
                self.assertEqual(shown, {k: source is None or source == k == "assessment" for k in bodies})
                self.assertIn("a.py:3", bodies["later"])  # the rest of the finding stays

    def test_early_assessment_a_code_check_card_keeps_the_evidence_beside_a_restricted_name(self):
        """The next Code Check Card shows the safe case, control and observation of its own lane's finding without the
        name; a masked command never runs, and a finding a mask would cut short is never shown as recorded."""
        name, said = "violet-example-Z412.md", "`a > b` -> held; control `a > c` -> restarts"
        probe = {"mode": "inline", "inputs": f"history a, log {name}", "observed": "held at 11111111", "source": f"print(1)  # {name}"}
        base = {**trl.F1, "issue": f"{name.upper()} shows {said}", "repro": f'python3 -B -c "{probe["source"]}"', "repro_detail": probe}
        gone, cut = "[withheld: restricted name]", "[withheld: barrier]"
        for label, finding, state in (
                ("bare name", base, "masked"), ("no name", {**trl.F1, "issue": said, "repro_detail": {**probe, "inputs": "a", "source": "print(1)"}}, "whole"),
                ("name in the location", {**base, "location": f"{name}:3"}, "projected"),
                ("name in a path", {**base, "cause": f"docs/{name} is read"}, "projected"),
                ("name in a longer name", {**base, "cause": f"old-{name} is read"}, "projected"),
                ("name in an unlisted field", {**base, "notes": name}, "projected"),
                ("unusual spelling", {**base, "cause": name.replace("-", "-\u200b")}, "projected"),
                ("name split by a terminal code", {**base, "cause": name.replace("-", "-\x1b[31m")}, "projected"),
                ("the trace is the observation", {**base, "repro_detail": {**probe, "mode": "trace", "reason": "no host"}}, "projected"),
                ("a path to it in the same finding", {**base, "cause": f"holdout/u1/{name}"}, "projected"),
                ("no complete listing", base, "unlisted")):
            with self.subTest(case=label), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                trl._mode("feature")
                repeat_board(REOPENED, first=finding)
                trl._alter("t_b1", notes=f"holdout/u1/{name}")
                with mock.patch("factonio.orchestrator.guards.restricted_scenario_names",
                                return_value=None if state == "unlisted" else []):
                    text = _verify_sections()
                section = text.split("## Prior Findings\n", 1)[1].split("\n## ", 1)[0]
                line = next(row for row in section.splitlines() if row.startswith("`t_"))
                shown = {"name": name.lower() in text.lower(), "recorded": "recorded: {" in line, "note": "not the whole record" in section,
                         "said": said in line}
                self.assertEqual(shown, {"name": False, "recorded": state in ("masked", "whole"), "note": state == "masked",
                                         "said": state in ("masked", "whole")})
                if state == "masked":
                    got = json.loads(line.partition("recorded: ")[2])
                    self.assertEqual(got, {**finding, "issue": f"{gone} shows {said}", "repro": cut,
                                           "repro_detail": {**probe, "inputs": f"history a, log {gone}", "source": cut}})


def _inbox() -> list[dict[str, Any]]:
    from tests.test_v2_retry_limit import _Api

    return _Api().inbox()


def _answer(pins: dict[str, Any]) -> int:
    """The served ``pins`` confirmed as they are, with no read of this process before."""
    from tests.test_v2_retry_limit import _Api

    return int(_Api().post({**pins, "confirmed": True}).status_code)


_READER = """
import json, os, sys
from tests.test_v2_retry_limit import _Api
os.environ.update(json.loads(sys.argv[1]))
acts = [a for a in _Api().unit()["actions"] if a["kind"] == "record_retry_decision" and not a.get("disabled_reason")]
print(json.dumps(next((a["pins"] for a in acts if a["pins"]["choice"] == "complete_fix"), {})))
"""


_WORKER = """
import json, os, sys
os.environ.update(json.loads(sys.argv[1]))
from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_connect import connect_closing
from hermes_cli.plugins import discover_plugins, invoke_hook
discover_plugins()
metadata = json.loads(sys.argv[3])
with connect_closing() as conn:
    assert kb.claim_task(conn, sys.argv[2])
os.environ["HERMES_KANBAN_TASK"] = sys.argv[2]
blocked = invoke_hook("pre_tool_call", tool_name="kanban_complete", args={"summary": "assessed", "metadata": metadata})
assert not blocked, blocked
with connect_closing() as conn:
    assert kb.complete_task(conn, sys.argv[2], summary="assessed", metadata=metadata)
"""


def _in_a_process(code: str, *args: str) -> str:
    """The output of ``code`` in a process of its own on this home, with its own cache."""
    env = {k: v for k, v in os.environ.items() if k == "HOME" or k.startswith("HERMES_")}
    env["XDG_CACHE_HOME"] = tempfile.mkdtemp(dir=env["HOME"])
    out = subprocess.run([sys.executable, "-c", code, json.dumps(env), *args], cwd=PLUGIN_ROOT, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    return out.stdout


def _served_by_another_process() -> dict[str, Any]:
    """The enabled ``complete_fix`` pins a dashboard in a process of its own serves on this home (``{}``: none), read
    from the stores (an edit behind Hermes's back does not expire a persisted view)."""
    return dict(json.loads(_in_a_process(_READER).splitlines()[-1]))


def _pins(aid: str) -> dict[str, Any]:
    """The pins the dashboard serves for ``complete_fix`` on ``aid``'s newest run, without reading it there."""
    from tests.test_v2_retry_limit import SLUG, _run_id

    return {"repo": SLUG, "workstream": WS, "unit": "u1", "assessment_card_id": aid, "expected_run_id": _run_id(aid),
            "choice": "complete_fix"}


def _stored(home: Path) -> dict[str, Any]:
    """Every row of every table of each database under ``home``: a new store or row of any kind shows."""
    out: dict[str, Any] = {}
    for path in sorted(home.rglob("*.db")):
        with contextlib.closing(sqlite3.connect(path)) as conn:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            out[path.name] = {t: conn.execute(f'SELECT * FROM "{t}"').fetchall() for t in tables}
    return out


def _verify_sections() -> str:
    """The sections the next Code Check Card of `u1` adds from earlier rounds."""
    from factonio.orchestrator.verify_prior import lane_additions, verify_round_inputs

    return "".join(lane_additions(verify_round_inputs(WS, None, "u1"), "code"))


def _amend() -> str:
    """The amendment Card spawned for the recorded ``different_approach`` answer."""
    from factonio.config.config import spec_file_path
    from factonio.orchestrator.retry_limit import spawn_amendment

    spec_file_path(WS).parent.mkdir(parents=True, exist_ok=True)
    spec_file_path(WS).write_text("# S\n\n## Goals and acceptance criteria\n- [ ] works\n", encoding="utf-8")
    return str(spawn_amendment(REPO, WS, "u1", "approach", "Change the approach")["task_id"])


def _cards_run(card_id: str) -> str:
    from tests.retry_repeat_evidence_cases import _metadata

    return str(_metadata(card_id)[-1])


@contextlib.contextmanager
def _charge_lost(build: str, how: Optional[str], stamp: bool = True) -> Iterator[None]:
    """``build`` without its decision ``stamp`` and (``row``) its creation record or (``field``) the decision that states."""
    [(rowid, evidence)] = _record_sql("SELECT rowid, evidence_json FROM decisions WHERE decision = 'spawn_build' AND card_id = ?", build)
    with _body(build, lambda b: re.sub(r"(?m)^- Retry decision: .*\n", "", b, count=1)) if stamp else contextlib.nullcontext():
        if how == "row":  # no reader finds it, and no later row takes its place
            _record_sql("UPDATE decisions SET decision = 'lost', card_id = 'lost' WHERE rowid = ?", rowid)
        elif how == "field":
            _record_sql("UPDATE decisions SET evidence_json = json_remove(evidence_json, '$.retry_decision_id') "
                        "WHERE rowid = ?", rowid)
        try:
            yield
        finally:
            _record_sql("UPDATE decisions SET decision = 'spawn_build', card_id = ?, evidence_json = ? WHERE rowid = ?",
                        build, evidence, rowid)


class TestEarlyAssessmentWholeInterval(_Transitions):
    """Every Build since the assessed one is accounted for under the grant, whatever is left of its charge."""

    def test_early_assessment_a_build_that_lost_both_charges_is_never_ordinary_work(self):
        for grant, how in itertools.product(("complete_fix", "quick", "amended"), ("row", "field")):
            facts = {"case": "charge_lost", "grant": grant, "lost": how}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=1 if grant == "amended" else 9)
                if grant == "complete_fix":
                    _early(answer="complete_fix")
                else:
                    decision = _directed(mode="quick" if grant == "quick" else "feature")
                if grant == "amended":
                    _seed([amendment_card(decision, "approach", status="done")], {"t_am": [run()]})
                first = self.step(builds=1, decisions=1, ok=True, phase="first", **facts)["task_id"]
                spent = 1
                if grant == "quick":  # completed, never verified
                    _complete(first, {"pr_number": 7, "repo": REPO, "head_sha": SHA3})
                else:
                    _rejected(first, "t_v3")
                if grant == "amended":  # the fresh cap of one Retry: a second Build, intact and rejected
                    second = self.step(builds=2, decisions=1, ok=True, phase="retry", **facts)["task_id"]
                    _rejected(second, "t_v4", head="9" * 40)
                    spent = 2
                with _charge_lost(first, how):
                    self.assertEqual(_owner_step()[2], [])
                    out = _spawn(_tools())
                    _summary(**facts, phase="lost", ok=out.get("ok"), **_effects())
                    self.assertIs(out["ok"], False, out)
                    self.assertIn("cannot be read", out["error"])
                    self.assertEqual((len([b for b in _effects()["builds"] if b not in ("t_b1", "t_b2")]),
                                      _effects()["spawn_assessment"]), (spent, 1))
                out = self.step(builds=spent, decisions=1, assessments=1 if grant == "quick" else 2, phase="intact", **facts)
                self.assertEqual(out["retry_limit"]["awaiting"], "verify" if grant == "quick" else "assessment")

    def test_early_assessment_a_spent_repair_without_its_completing_run_opens_no_assessment(self):
        for gone in ("the repair", "its rejection"):
            with self.subTest(gone=gone), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                _early(answer="complete_fix")
                build = self.step(builds=1, decisions=1, ok=True, case="run_lost", phase="granted")["task_id"]
                _rejected(build, "t_v3")
                card_id = build if gone == "the repair" else "t_v3"
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("UPDATE task_runs SET task_id = 'moved' WHERE task_id = ?", (card_id,))
                self.step(builds=1, decisions=1, case="run_lost", gone=gone)
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("UPDATE task_runs SET task_id = ? WHERE task_id = 'moved'", (card_id,))
                self.step(builds=1, decisions=1, assessments=2, case="run_lost", gone=None)
                opened = _rows("spawn_assessment")[0]["evidence"]["governing"]
                self.assertEqual({r["card_id"] for r in opened}, {build, "t_v3"})


class TestEarlyAssessmentBoundEpisode(_Transitions):
    """The registered target, the contract and the words of an episode are those it was opened and completed with."""

    def test_early_assessment_a_moved_registration_neither_records_nor_spends_until_restored(self):
        for spend in (False, True):
            facts = {"case": "registration_moved", "after_the_answer": spend}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9, forge="github", host="github.example.com:8443")
                aid = _early(answer="complete_fix" if spend else None)
                with _registered_host("github.example.com:9443"):
                    if spend:
                        self.step(builds=0, decisions=1, phase="moved", **facts)
                    else:
                        self.frozen(aid, 503, phase="moved", **facts)
                if spend:
                    self.step(builds=1, decisions=1, ok=True, phase="restored", **facts)
                else:
                    self.answered_once(aid, **facts)

    def test_early_assessment_a_new_limit_stop_never_falls_back_to_the_original_contract(self):
        terms = ("contract", "trigger", "governing", "mandatory", "target")
        for lost in (*((t,) for t in terms), ("trigger", "governing", "mandatory"), terms):
            facts = {"case": "contract_lost", "lost": lost}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                repeat_board(REOPENED)
                aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                _complete(aid, _full_fix(aid))  # an ordinary limit owes no diagnosis
                with _trail_row("spawn_assessment", _evidence(**dict.fromkeys(lost))):
                    self.frozen(aid, 503, **facts)
                    with _body(aid, lambda b: b.replace("`t_v1#1`", "`t_unknown#1`")), \
                            _changed(aid, lambda m: {**m, "inventory": [item("t_unknown#1")]}):
                        self.frozen(aid, 503, ledger="replaced", **facts)
                self.answered_once(aid, **facts)

    def test_early_assessment_an_unsafe_reference_never_becomes_a_term_of_the_repair(self):
        unsafe = {"id": {"inventory": [item("t_v1#1", "../../private/notes")]},
                  "location": {"inventory": [item("t_v1#1", location="https://example.com/x")]},
                  "fix": {"inventory": [item("t_v1#1", fix="copy /srv/private/notes.txt")]},
                  "recommendation": {"recommendation": "follow ../../private/notes"}}
        for name, terms in unsafe.items():
            with self.subTest(term=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED)
                aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                good = {**_full_fix(aid), **DIAGNOSIS}
                refused = _handoff(aid, {**good, **terms})
                self.assertEqual((refused or {}).get("action"), "block")
                self.assertNotIn("private", json.dumps(refused))
                self.assertIsNone(_handoff(aid, good))
                _complete(aid, {**good, **terms})  # past the handoff gate
                self.assertNotRegex(json.dumps([_unit_json(), _inbox()]), r"private/notes|example\.com")
                self.frozen(aid, 422, case="unsafe_term", term=name)
                self.assertEqual(_rows("complete_assessment"), [])
                _complete(aid, good)
                self.answered_once(aid, case="unsafe_term", term=name)

    def test_early_assessment_a_running_assessment_states_the_counts_of_its_stop(self):
        for mode in ("quick", "feature"):
            with self.subTest(mode=mode), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                decision = _directed(mode=mode)
                if mode == "feature":
                    _seed([amendment_card(decision, "approach", status="done")], {"t_am": [run()]})
                build = self.step(builds=1, decisions=1, ok=True, case="running_counts", mode=mode)["task_id"]
                _rejected(build, "t_v3", prior_header(), findings=[], prior_findings=[trl.OPEN_F1])
                limit = self.step(builds=1, decisions=1, assessments=2, case="running_counts", mode=mode)["retry_limit"]
                self.assertEqual((limit["trigger"], limit["retries_used"]), ("repeated_defect", 0))
                _update(limit["assessment_task_id"], status="running")
                self.assertIn("stopped at 0 of 1 Retry", _unit_json()["retry_limit"]["sentence"])

    def test_early_assessment_a_reviewer_filed_twice_or_elsewhere_proves_no_repeat(self):
        lines = {"none": ("", True), "a second Unit": ("- Unit: `u2`\n", False),
                 "another Workstream": ("- Workstream: `other-ws`\n", False)}
        for reviewer, (name, (line, proves)) in itertools.product(("t_v1", "t_v2"), lines.items()):
            with self.subTest(reviewer=reviewer, line=name), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED)
                _update(reviewer, body=str(_cards()[reviewer]["body"]).replace("\n## ", f"\n{line}\n## ", 1))
                out = self.step(builds=0 if proves else 1, decisions=0, assessments=int(proves), ok=not proves,
                                case="reviewer_scope", reviewer=reviewer, line=name)
                self.assertEqual("retry_limit" in out and out["retry_limit"].get("trigger") == "repeated_defect", proves)


def _unit_json() -> dict[str, Any]:
    from tests.test_v2_retry_limit import _Api

    return dict(_Api().unit())


@contextlib.contextmanager
def _registered_host(host: str) -> Iterator[None]:
    """The Repository registered on another ``host``, then as it was."""
    from factonio.config.config import get_repo, save_settings

    old = get_repo(REPO)
    save_settings({"repos": {old["slug"]: {**old, "host": host}}})
    try:
        yield
    finally:
        save_settings({"repos": {old["slug"]: old}})


OTHER = "NOT COMPLETED"
ASSESSED = {"t_b1", "t_b2"}  # the repeat's own Builds


def _with_fix(meta: dict[str, Any]) -> dict[str, Any]:
    return {**meta, "inventory": [{**meta["inventory"][0], "fix": OTHER}]}


def _with_recommendation(meta: dict[str, Any]) -> dict[str, Any]:
    return {**meta, "recommendation": OTHER}


TERMS: dict[str, Callable[[dict[str, Any]], Any]] = {"inventory": _with_fix, "recommendation": _with_recommendation}


def _replay(aid: str, run_id: int) -> None:
    """Hermes's completion notification of ``run_id`` delivered again."""
    completed_hook(task_id=aid, run_id=run_id, board=None, assignee="factonio", summary=None)


def _files(home: Path) -> dict[str, dict[str, str]]:
    """``{kind: {relative path: digest}}`` of every file the fake user home holds: the stores and settings under the Hermes
    home, SQLite's own sidecars beside them, and everything outside it (the rebuildable read-model cache)."""
    out: dict[str, dict[str, str]] = {"stores": {}, "sidecars": {}, "outside": {}}
    for path in sorted(p for p in home.parent.rglob("*") if p.is_file()):
        kind = "outside" if home not in path.parents else "sidecars" if path.name.endswith(("-wal", "-shm")) else "stores"
        out[kind][str(path.relative_to(home.parent))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _settle(home: Path) -> None:
    """Fold each fixture writer's WAL into its database, so a later difference is a read's own."""
    for path in home.rglob("*.db"):
        with contextlib.closing(sqlite3.connect(path)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


_KILLED = """
import json, os, sys
from unittest import mock
from tests.test_v2_retry_limit import _Api
os.environ.update(json.loads(sys.argv[1]))
from factonio.projections import workstream_reads
with mock.patch.object(workstream_reads, "restricted_scenario_names", side_effect=lambda _name: os._exit(9)):
    _Api().unit()
"""


def _killed_reader() -> int:
    """The exit code of a first dashboard read whose process dies after it read the stores."""
    env = {k: v for k, v in os.environ.items() if k == "HOME" or k.startswith("HERMES_")}
    return subprocess.run([sys.executable, "-c", _KILLED, json.dumps(env)], cwd=PLUGIN_ROOT, capture_output=True, timeout=120).returncode


@contextlib.contextmanager
def _runs_gone(card_id: str, *, newest_only: bool = False) -> Iterator[None]:
    """``card_id`` without its runs (``newest_only``: its newest one) on the board, then with them."""
    which = "id = (SELECT MAX(id) FROM task_runs WHERE task_id = ?)" if newest_only else "task_id = ?"
    with contextlib.closing(_db()) as conn, conn:
        ids = [r[0] for r in conn.execute(f"SELECT id FROM task_runs WHERE {which}", (card_id,))]
        conn.executemany("UPDATE task_runs SET task_id = 'gone' WHERE id = ?", [(i,) for i in ids])
    try:
        yield
    finally:
        with contextlib.closing(_db()) as conn, conn:
            conn.executemany("UPDATE task_runs SET task_id = ? WHERE id = ?", [(card_id, i) for i in ids])


def _stop(aid: str) -> dict[str, Any]:
    """Which stop opened ``aid``, and its numeric run now."""
    from tests.test_v2_retry_limit import _run_id

    [created] = [r["evidence"] for r in _rows("spawn_assessment") if r["card_id"] == aid]
    return {"stop": created.get("trigger", "an original one, naming no trigger"), "stop_counts": [created["retries_used"], created["max_retries"]],
            "run": _run_id(aid)}


class TestEarlyAssessmentCompletionNotAVisit(_Transitions):
    """The trusted completion makes a result decidable; no read, replay, restart or surviving older run does."""

    def test_early_assessment_equal_confirmations_after_no_one_or_repeated_reads_record_once(self):
        for cap, reads in itertools.product((9, 1), (0, 1, 3)):
            facts = {"case": "equal_confirmations", "reads_before": reads, "reader": "separate process"}
            with self.subTest(max_retries=cap, **facts), isolated_hermes_home() as home:
                _register(home, max_retries=cap)
                aid = _early()
                facts |= _stop(aid)
                served = [_served_by_another_process()["expected_run_id"] for _ in range(reads)]
                pins, before = _pins(aid), _effects()
                first, after = _answer(pins), _effects()
                again, replayed = _answer(pins), _effects()
                _summary(**facts, served_run_pins=served, confirmed_run_pin=pins["expected_run_id"], statuses=[first, again],
                         decisions=[e["decisions"] for e in (before, after, replayed)],
                         builds=[e["spawn_build"] for e in (before, after, replayed)])
                self.assertEqual((served, first, again), ([pins["expected_run_id"]] * reads, 201, 409))
                self.assertEqual([(e["decisions"], e["spawn_build"]) for e in (before, after, replayed)], [(0, 0), (1, 0), (1, 0)])
                self.assertEqual(facts["stop"], "repeated_defect" if cap == 9 else "retry_limit")
                self.step(builds=1, decisions=1, ok=True, phase="the one repair", **facts)
                self.step(builds=1, decisions=1, phase="no second repair", **facts)

    def test_early_assessment_no_get_changes_a_store_whatever_its_condition(self):
        """Cold, repeated, concurrent and failed GETs, by file and by stored row. The read-model cache outside the Hermes home
        and SQLite's sidecars hold no authority: they are counted apart, never as an unchanged store."""
        from tests.test_v2_retry_limit import API, _Api, memo

        def concurrent() -> list[int]:
            with ThreadPoolExecutor(6) as pool:
                return [r.status_code for r in pool.map(lambda path: _Api().client.get(API + path), paths * 3)]
        paths = ("/v2/workstreams", f"/v2/workstreams/{WS}", "/v2/inbox?scope=global")
        for cap in (9, 1):
            with self.subTest(max_retries=cap), isolated_hermes_home() as home:
                _register(home, max_retries=cap)
                aid = _early()
                _settle(home)
                api, first, rows = _Api(), _files(home), _stored(home)

                def get(*wanted: str, _api: Any = api) -> list[int]:
                    memo.clear()
                    return [_api.client.get(API + p).status_code for p in wanted]

                def unavailable() -> list[int]:
                    with mock.patch("factonio.orchestrator.guards.query_decisions_in_append_order",
                                    side_effect=sqlite3.OperationalError("unavailable")):
                        return get(*paths)
                for name, read in {"cold": lambda: get(*paths), "repeated": lambda: get(*paths * 3), "concurrent": concurrent,
                                   "failed: unknown Workstream or item": lambda: get("/v2/workstreams/none", "/v2/inbox/none"),
                                   "failed: invalid scope": lambda: get("/v2/inbox?scope=none"),
                                   "store unavailable": unavailable}.items():
                    before, codes, after = _files(home), read(), _files(home)
                    created = {k: len(set(after[k]) - set(before[k])) for k in after}
                    updated = sorted(p for p in first["stores"] if after["stores"].get(p) != first["stores"][p])
                    same_rows = _stored(home) == rows
                    _summary(case="get_writes", read=name, statuses=sorted(set(codes)), store_files=len(first["stores"]),
                             store_files_created=created["stores"], store_files_updated=len(updated), stored_rows_unchanged=same_rows,
                             read_model_cache_files_created=created["outside"], sqlite_sidecars_created=created["sidecars"],
                             **_stop(aid))
                    self.assertEqual((set(after["stores"]), updated, same_rows), (set(first["stores"]), [], True), name)
                    sidecars = created.pop("sidecars")  # overlapping reads can leave the pause panel's writability probe's behind
                    self.assertEqual((created, after["outside"]), ({"stores": 0, "outside": 0}, before["outside"]), name)
                    self.assertTrue(sidecars == 0 or name == "concurrent", (name, sidecars))
                    self.assertEqual({c // 100 for c in codes}, {4} if name.startswith("failed") else {2}, codes)
                self.answered_once(aid, case="get_writes", read="after all of them")

    def test_early_assessment_an_interrupted_first_view_neither_strands_nor_proves_a_completion(self):
        from factonio.projections import workstreams

        for proven, (leftover, partial) in itertools.product((True, False), (("killed mid-read", None), (
                "partial cache files", "{"), ("empty cache files", ""))):
            facts = {"case": "interrupted_first_view", "first_view": leftover, "completion": "proven" if proven else "unproven"}
            with self.subTest(**facts), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=9)
                aid = _early()
                if not proven:
                    stack.enter_context(_trail_row("complete_assessment", None))
                _settle(home)
                before, rows = _files(home)["stores"], _stored(home)
                killed = _killed_reader()
                if partial is not None:
                    persist = workstreams.persist  # as a revision left them that persisted these views too
                    with mock.patch.object(workstreams, "persist", lambda *a, _all=persist, **_kw: _all(*a)):
                        _owner_step()
                    views = [p for p in (home.parent / ".cache").rglob("*.json")]
                    self.assertGreater(len(views), 0)
                    for view in views:
                        view.write_text(partial, encoding="utf-8")
                offered, same = bool(_served_by_another_process()), (_files(home)["stores"], _stored(home)) == (before, rows)
                status = _answer(_pins(aid))
                _summary(**facts, reader_exit=killed, stores_unchanged=same, offered_after_restart=offered, status=status,
                         completion_records=len(_rows("complete_assessment")), **_stop(aid), **{k: _effects()[k] for k in ("decisions", "spawn_build")})
                self.assertEqual((killed, same, offered, status), (9, True, proven, 201 if proven else 409))
                stack.close()
                if proven:
                    self.step(builds=1, decisions=1, ok=True, **facts)
                else:
                    self.answered_once(aid, **facts)

    def test_early_assessment_each_changed_term_or_lost_proof_before_the_answer_is_told_apart(self):
        """One variation at a time on one run: never offered, 409, nobody woken, nothing written; the original evidence back
        makes the original run answerable once."""
        from factonio.orchestrator import retry_wake

        def twice(row: dict[str, Any]) -> None:
            row["evidence"]["result_sha256"] = "0" * 64
        damage: dict[str, tuple[str, Optional[Callable[[dict[str, Any]], Any]], bool]] = {  # the proof, the terms, replayed
            "none": ("intact", None, False), "inventory edited": ("intact", _with_fix, False),
            "recommendation edited": ("intact", _with_recommendation, False), "proof lost": ("lost", None, False),
            "proof lost, completion notified again": ("lost", None, True),
            "proof lost, inventory edited, notified again": ("lost", _with_fix, True),
            "proof lost, recommendation edited, notified again": ("lost", _with_recommendation, True),
            "proof contradicts the result": ("contradictory", None, False), "intact, notified again": ("intact", None, True)}
        for cap, (name, (proof, terms, notified)), refreshed in itertools.product((9, 1), damage.items(), (False, True)):
            facts = {"case": "before_the_answer", "varied": name, "proof": proof, "read_before_the_answer": refreshed,
                     "reader": None if not refreshed else "separate process" if cap == 9 else "the answering process"}
            with self.subTest(max_retries=cap, **facts), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=cap)
                aid = _early()
                pins, stop = _pins(aid), _stop(aid)
                if proof != "intact":
                    stack.enter_context(_trail_row("complete_assessment", None if proof == "lost" else twice))
                if terms is not None:
                    stack.enter_context(_changed(aid, terms))
                if notified:
                    _replay(aid, pins["expected_run_id"])
                offered = bool(_served_by_another_process() if cap == 9 else _owner_step()[2]) if refreshed else None
                sound = proof == "intact" and terms is None
                with mock.patch.object(retry_wake, "wake_driving_session", return_value=True) as wake:
                    status = _answer(pins)
                out, effects = _spawn(_tools()), _effects()
                _summary(**facts, **stop, offered=offered, status=status, wakes=wake.call_count, request_ok=out["ok"],
                         completion_records=len(_rows("complete_assessment")), **effects)
                self.assertEqual((offered, status, wake.call_count, out["ok"], effects["decisions"], effects["spawn_build"]),
                                 (sound if refreshed else None, 201 if sound else 409, int(sound), sound, int(sound), int(sound)))
                self.assertEqual(len(_rows("complete_assessment")), int(proof != "lost"))
                stack.close()
                if not sound:
                    self.assertEqual(_pins(aid), pins)
                    self.answered_once(aid, **facts, **stop)


class TestEarlyAssessmentCompletionToUse(_Transitions):
    """From the answer to the Build, only the newest run ever completed and its own confirmation authorize a repair."""

    def test_early_assessment_lost_or_changed_proof_after_the_answer_spends_nothing_until_restored(self):
        def column(**cols: Any) -> Edit:
            return lambda row: row.update(cols)
        damage: dict[str, tuple[str, Any]] = {
            "inventory edited": ("run", _with_fix), "recommendation edited": ("run", _with_recommendation), "proof lost": ("proof", None),
            "proof lost, notified again": ("replay", None), "proof of another result": ("proof", _evidence(result_sha256="0" * 64)),
            "proof of another Repository": ("proof", column(repo_slug="other")), "proof by a worker": ("proof", column(actor="worker")),
            "proof of a failed run": ("proof", column(result="failed"))}
        for cap, (name, (where, edit)) in itertools.product((9, 1), damage.items()):
            facts = {"case": "after_the_answer", "varied": name}
            with self.subTest(max_retries=cap, **facts), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=cap)
                aid = _early()
                facts |= _stop(aid)
                if where == "proof":  # the same record is no proof for a first answer either
                    with _trail_row("complete_assessment", edit):
                        self.frozen(aid, 409, phase="before the answer", **facts)
                self.assertEqual(_answer(_pins(aid)), 201)
                [decision] = [r["id"] for r in _rows("retry_limit_decision")]
                stack.enter_context(_changed(aid, edit) if where == "run" else _trail_row("complete_assessment", edit))
                if where == "replay":
                    _replay(aid, facts["run"])
                self.assertEqual(_owner_step()[2], [])
                self.step(builds=0, decisions=1, phase="damaged", **facts)
                stack.close()
                build = self.step(builds=1, decisions=1, ok=True, phase="restored", **facts)["task_id"]
                body, same = str(_cards()[build]["body"]), [r["id"] for r in _rows("retry_limit_decision")] == [decision]
                _summary(**facts, phase="restored grant", same_decision=same, stamped=f"- Retry decision: `{decision}`" in body,
                         changed_terms_delivered=OTHER in body)
                self.assertEqual((same, f"- Retry decision: `{decision}`" in body, OTHER in body), (True, True, False))

    def test_early_assessment_changed_terms_need_a_new_completed_run_and_its_own_confirmation(self):
        for cap, answered in itertools.product((9, 1), (False, True)):
            facts = {"case": "new_run", "older_run_answered": answered}
            with self.subTest(max_retries=cap, **facts), isolated_hermes_home() as home:
                _register(home, max_retries=cap)
                aid = _early()
                old = _pins(aid)
                if answered:
                    self.assertEqual(_answer(old), 201)
                _complete(aid, _with_fix(json.loads(_cards_run(aid))))
                new = _pins(aid)
                runs = {"old_run": old["expected_run_id"], "new_run": new["expected_run_id"]}
                self.assertNotEqual(*runs.values())
                late, effects = _answer(old), _effects()
                _summary(**facts, **runs, max_retries=cap, answered_with="old run", status=late, **effects)
                self.assertEqual((late, effects["decisions"]), (409, int(answered)))
                if answered:  # its one answer is spent on terms that no longer stand: neither transfers nor is asked again
                    self.step(builds=0, decisions=1, phase="new run completed", **facts, **runs)
                    self.assertEqual(_answer(new), 409)
                    continue
                own = _answer(new)
                build = self.step(builds=1, decisions=1, ok=True, phase="own confirmation", status=own, **facts, **runs)["task_id"]
                pinned = _rows("retry_limit_decision")[0]["evidence"]["assessment_run_id"]
                self.assertEqual((own, pinned, OTHER in str(_cards()[build]["body"])), (201, runs["new_run"], True))

    def test_early_assessment_a_newer_completion_the_board_lost_revives_no_older_run(self):
        for cap, when in itertools.product((9, 1), ("before the answer", "after the answer")):
            facts = {"case": "newer_run_lost", "older_run_answered": when.startswith("after")}
            with self.subTest(max_retries=cap, **facts), isolated_hermes_home() as home:
                _register(home, max_retries=cap)
                aid = _early()
                old = _pins(aid)
                if facts["older_run_answered"]:
                    self.assertEqual(_answer(old), 201)
                _complete(aid, _with_fix(json.loads(_cards_run(aid))))
                newer = _pins(aid)["expected_run_id"]
                with _runs_gone(aid, newest_only=True):
                    facts |= {"max_retries": cap, "older_run": old["expected_run_id"], "lost_run": newer, "board_run": _stop(aid)["run"],
                              "recorded_runs": sorted(r["evidence"]["assessment_run_id"] for r in _rows("complete_assessment"))}
                    self.assertEqual(facts["board_run"], facts["older_run"])
                    if facts["older_run_answered"]:
                        self.assertEqual(_owner_step()[2], [])
                        self.step(builds=0, decisions=1, phase="lost", **facts)
                    else:
                        self.frozen(aid, 409, phase="lost", **facts)
                if not facts["older_run_answered"]:
                    self.answered_once(aid, **facts)

    def test_early_assessment_terms_changed_inside_either_window_authorize_nothing(self):
        from factonio.orchestrator import build, retry_limit

        for cap, (term, edit), window in itertools.product((9, 1), TERMS.items(), (
                "between validation and recording", "between eligibility and Build admission")):
            facts = {"case": "race", "window": window, "changed": term}
            with self.subTest(max_retries=cap, **facts), isolated_hermes_home() as home, contextlib.ExitStack() as stack:
                _register(home, max_retries=cap)
                aid = _early()
                facts |= _stop(aid)
                target, name = (retry_limit, "log_decision_once") if window.endswith("recording") else (build, "kanban_spawn_lock")
                real, changes = getattr(target, name), contextlib.ExitStack()

                def raced(*args: Any, _real: Any = real, _changes: Any = changes, _aid: str = aid, _edit: Any = edit,
                          **kwargs: Any) -> Any:
                    _changes.enter_context(_changed(_aid, _edit))
                    return _real(*args, **kwargs)
                if target is build:
                    self.assertEqual((_answer(_pins(aid)), _owner_step()[0]), (201, "build_allowed"))
                stack.push(changes)
                with mock.patch.object(target, name, raced):
                    if target is build:
                        self.step(builds=0, decisions=1, phase="raced", **facts)
                    else:
                        status, effects = _answer(_pins(aid)), _effects()
                        _summary(phase="raced", status=status, **facts, **effects)
                        self.assertEqual((status, effects["decisions"], effects["spawn_build"]), (409, 0, 0))
                stack.close()
                if target is build:
                    self.step(builds=1, decisions=1, ok=True, phase="restored", **facts)
                else:
                    self.answered_once(aid, **facts)


class TestEarlyAssessmentSpentHistory(_Transitions):
    """What was charged stays charged while one source of it is left, and freezes the Unit once none is."""

    LOST: dict[str, tuple[tuple[Optional[str], bool], tuple[str, ...]]] = {  # (creation record damage, stamp dropped), what is left
        "creation row": (("row", False), ("Card stamp",)), "decision reference in the row": (("field", False), ("Card stamp",)),
        "Card stamp": ((None, True), ("decision reference in the row",)), "creation row and Card stamp": (("row", True), ()),
        "decision reference in the row and Card stamp": (("field", True), ())}

    def _history(self, grant: str, history: str, /, **facts: Any) -> list[str]:
        """The Builds charged to ``grant``, each finished as ``history`` says; the last one waits for the next request."""
        if grant == "complete fix":
            _early(answer="complete_fix")
        else:
            decision = _directed(mode="quick" if grant == "quick direction" else "feature")
        if grant == "completed amendment":
            _seed([amendment_card(decision, "approach", status="done")], {"t_am": [run()]})
        spent: list[str] = []
        rerun = history == "first Build rerun"  # spends that one Retry itself, as before; a proven interruption does not
        for n in range(2 if grant == "completed amendment" and not rerun else 1):  # an amendment's Build and its one Retry
            spent.append(self.step(builds=n + 1, decisions=1, ok=True, phase=f"charge {n + 1}", **facts)["task_id"])
            head = (SHA3, "9" * 40)[n]
            if history == "first Build interrupted once" and n == 0:
                _complete(spent[0], {"notes": "interrupted"}, status="running")
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("UPDATE task_runs SET outcome = 'rate_limited' WHERE task_id = ?", (spent[0],))
            if rerun and n == 0:
                _complete(spent[0], {"pr_number": 7, "repo": REPO, "head_sha": SHA2})
            if grant == "quick direction":  # completed, never verified
                _complete(spent[n], {"pr_number": 7, "repo": REPO, "head_sha": head})
            else:
                _rejected(spent[n], f"t_v{3 + n}", head=head)
        return spent

    def test_early_assessment_each_charge_source_lost_alone_or_together_on_the_first_build(self):
        waits = {"complete fix": "assessment", "quick direction": "verify", "completed amendment": "assessment"}
        for (grant, wait), (lost, (_, left)) in itertools.product(waits.items(), self.LOST.items()):
            facts = {"case": "charge_source", "grant": grant, "lost": lost, "surviving": left}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=1 if grant == "completed amendment" else 9)
                spent = self._history(grant, "plain", **facts)
                facts |= {"affected_build": spent[0], "later_intact_charge": spent[1] if len(spent) > 1 else None}
                with _charge_lost(spent[0], *self.LOST[lost][0]):
                    self.assertEqual(_owner_step()[2], [])
                    out, effects = _spawn(_tools()), _effects()
                    frozen = "cannot be read" in str(out.get("error"))
                    _summary(**facts, phase="lost", ok=out["ok"], frozen=frozen, awaiting=(out.get("retry_limit") or {}).get("awaiting"),
                             **effects)
                    self.assertEqual((out["ok"], len(set(effects["builds"]) - ASSESSED)), (False, len(spent)), out)
                    self.assertEqual(frozen, "Card stamp" not in left)  # without the stamp the Card contradicts its charge
                    if not frozen:
                        self.assertEqual(out["retry_limit"]["awaiting"], wait)
                again = self.step(builds=len(spent), decisions=1, assessments=1 if wait == "verify" else 2, phase="restored", **facts)
                self.assertEqual(again["retry_limit"]["awaiting"], wait)

    def test_early_assessment_a_rerun_or_interrupted_build_refunds_no_charge(self):
        waits = {"complete fix": "assessment", "quick direction": "verify", "completed amendment": "assessment"}
        for (grant, wait), history in itertools.product(waits.items(), ("plain", "first Build rerun", "first Build interrupted once")):
            facts = {"case": "charge_history", "grant": grant, "history": history}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=1 if grant == "completed amendment" else 9)
                spent = self._history(grant, history, **facts)
                with contextlib.closing(_db()) as conn:
                    runs = [r[0] for r in conn.execute("SELECT outcome FROM task_runs WHERE task_id = ? ORDER BY id", (spent[0],))]
                out = self.step(builds=len(spent), decisions=1, assessments=1 if wait == "verify" else 2, phase="next request",
                                first_build_runs=runs, charged_builds=spent, **facts)
                self.assertEqual((out["retry_limit"]["awaiting"], len(runs)), (wait, 1 if history == "plain" else 2))

    def test_early_assessment_a_fresh_quick_rejection_with_allowance_left_funds_the_next_directed_build(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            [build] = self._history("quick direction", "plain", case="charge_history", grant="quick direction")
            _rejected(build, "t_v3")
            self.step(builds=2, decisions=1, ok=True, case="charge_history", grant="quick direction", history="freshly rejected")

    def test_early_assessment_a_spent_repair_or_its_review_without_real_evidence_opens_and_answers_nothing(self):
        """Each governing completion of the next normal stop: its run deleted, truncated or reporting nothing, first before
        that stop opens, then before it is answered; as it was, one stop including both, answered once."""
        damage: dict[str, Any] = {"deleted": None, "truncated": "{", "empty object": "{}", "SQL NULL": None}
        for gone, (how, stored) in itertools.product(("the repair", "its rejection"), damage.items()):
            facts = {"case": "spent_completion", "damaged": gone, "how": how}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                _early(answer="complete_fix")
                build = self.step(builds=1, decisions=1, ok=True, phase="granted", **facts)["task_id"]
                _rejected(build, "t_v3")
                card_id = build if gone == "the repair" else "t_v3"

                def damaged(_id: str = card_id, _how: str = how, _stored: Any = stored) -> Any:
                    return _runs_gone(_id) if _how == "deleted" else _run_as(_id, metadata=_stored)
                with damaged():
                    self.step(builds=1, decisions=1, phase="before the new stop", **facts)
                limit = self.step(builds=1, decisions=1, assessments=2, phase="new stop", **facts)["retry_limit"]
                aid = str(limit["assessment_task_id"])
                _complete(aid, _full_fix(aid))
                included = sorted("the repair" if r["card_id"] == build else r["card_id"]
                                  for r in _rows("spawn_assessment")[0]["evidence"]["governing"])
                with damaged():
                    self.frozen(aid, 503, phase="before its answer", governing=included, **facts)
                self.assertEqual(included, ["t_v3", "the repair"])
                self._second_answer(aid, governing=included, **facts)

    def _second_answer(self, aid: str, **facts: Any) -> None:
        status = _post(aid)
        self.assertEqual(status, 201)
        self.step(builds=2, decisions=2, assessments=2, ok=True, phase="answered once", status=status, **facts)

    def test_early_assessment_only_full_coverage_of_the_new_stops_mandatory_ids_is_decidable(self):
        """On one new normal stop: an unrelated id offered, then the full inventory; beside it a genuine original stop."""
        for contract, ids in itertools.product(("newer", "original"), ("unrelated", "full")):
            facts = {"case": "mandatory_coverage", "contract": contract, "offered_ids": ids}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                repeat_board(REOPENED)
                aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                full = _full_fix(aid)
                offered = {**full, "inventory": [item("t_unknown#1")]} if ids == "unrelated" else full
                gate = (_handoff(aid, offered) or {}).get("action", "allowed")
                _complete(aid, offered)
                if contract == "original":
                    trl.original_contract(aid)
                enabled, status, effects = _owner_step()[2], _post(aid), _effects()
                _summary(**facts, handoff=gate, enabled=enabled, status=status, **_stop(aid), **effects)
                self.assertEqual((gate, "complete_fix" in enabled, status, effects["decisions"]),
                                 ("allowed", True, 201, 1) if ids == "full" else ("block", False, 422, 0))
                if ids == "unrelated" and contract == "newer":
                    _complete(aid, full)
                    self.answered_once(aid, evidence="full inventory on the same stop", **facts)


class TestEarlyAssessmentScopeAndDelivery(_Transitions):
    """The registered target, every reviewer's scope and each term's words hold from the answer to the recipient."""

    def test_early_assessment_a_registration_only_port_change_neither_records_nor_spends(self):
        kept, moved = "github.example.com:8443", "github.example.com:9443"
        for after in (False, True):
            facts: dict[str, Any] = {"case": "registered_port", "changed": "registration only", "after_the_answer": after}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9, forge="github", host=kept)
                aid = _early(answer="complete_fix" if after else None)

                def seen(_aid: str = aid) -> dict[str, Any]:
                    from factonio.config.config import get_repo

                    target = _rows("spawn_assessment")[0]["evidence"]["target"]
                    return {"registered_port": str(get_repo(REPO)["host"]).rsplit(":", 1)[-1], "run": _stop(_aid)["run"],
                            "published_target": hashlib.sha256(json.dumps([target, _cards_run("t_b2")]).encode()).hexdigest()[:12]}
                first = seen()
                with _registered_host(moved):
                    now = seen()
                    if after:
                        self.step(builds=0, decisions=1, phase="moved", **facts, **now)
                    else:
                        self.frozen(aid, 503, phase="moved", **facts, **now)
                self.assertEqual((now, seen()), ({**first, "registered_port": "9443"}, {**first, "registered_port": "8443"}))
                if after:
                    self.step(builds=1, decisions=1, ok=True, phase="restored", **facts, **first)
                else:
                    self.answered_once(aid, **facts, **first)

    def test_early_assessment_a_scope_conflict_on_either_panel_member_proves_and_keeps_no_authority(self):
        lines = {"agreement": "- Unit: `u1`\n", "a second, conflicting Unit": "- Unit: `u2`\n", "another Workstream": "- Workstream: `other-ws`\n"}
        for member, (claim, line) in itertools.product(("rejecting", "passing"), lines.items()):
            facts = {"case": "panel_scope", "member": member, "claim": claim}
            agrees, vid = claim == "agreement", "t_v2" if member == "rejecting" else "t_vp"

            def board(home: Path) -> None:
                _register(home, max_retries=9)
                repeat_board(REOPENED, header=prior_header() + trl.PANEL.format("r2", "openai"))
                _seed([{**card("t_vp", "code", 3, header=target_stamp(7, SHA2, 1) + prior_header() + trl.PANEL.format("r2", "anthropic")),
                        "parents": ("t_b2",)}], {"t_vp": [run("pass", [], prior_findings=[trl.FIXED_F1], head_sha=SHA2)]})

            def claimed(_vid: str = vid, _line: str = line, _agrees: bool = agrees) -> Any:
                return contextlib.nullcontext() if _agrees else _body(_vid, lambda b: b.replace("\n## ", f"\n{_line}\n## ", 1))
            with self.subTest(**facts), isolated_hermes_home() as home:
                board(home)
                with claimed():
                    self.step(builds=int(not agrees), decisions=0, assessments=int(agrees), ok=not agrees, phase="establishing", **facts)
            with self.subTest(phase="existing authority", **facts), isolated_hermes_home() as home:
                board(home)
                aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                _complete(aid, {**_full_fix(aid), **DIAGNOSIS})
                if not agrees:
                    with claimed():
                        self.frozen(aid, 503, phase="deciding", **facts)
                self.assertEqual(_post(aid), 201)
                if not agrees:
                    with claimed():
                        self.step(builds=0, decisions=1, phase="using", **facts)
                self.step(builds=1, decisions=1, ok=True, phase="agreeing", **facts)

    def test_early_assessment_a_recorded_panel_peer_gone_from_the_board_is_no_silent_agreement(self):
        from factonio import trail

        for peer in ("on the board", "gone"):
            with self.subTest(peer=peer), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED, header=prior_header() + trl.PANEL.format("r2", "openai"))
                _seed([{**card("t_vp", "code", 3, header=target_stamp(7, SHA2, 1) + prior_header() + trl.PANEL.format("r2", "anthropic")),
                        "parents": ("t_b2",)}], {"t_vp": [run("pass", [], prior_findings=[trl.FIXED_F1], head_sha=SHA2)]})
                trail.record_transition("spawn_verify", workstream=WS, repo_slug="acme-svc", phase="verify", card_id="t_v2", why="w",
                                        result="spawned", evidence={"unit": "u1", "panel_id": "vp_r2", "panel_lanes": [
                                            {"verify_code_task_id": "t_v2"}, {"verify_code_task_id": "t_vp"}]})
                with _card_as("t_vp") if peer == "gone" else contextlib.nullcontext():
                    self.step(builds=0, decisions=0, assessments=int(peer != "gone"), case="panel_peer", peer=peer)
                self.step(builds=0, decisions=0, case="panel_peer", peer=peer, phase="restored")

    def test_early_assessment_each_unsafe_term_is_refused_and_its_safe_pair_delivered_as_worded(self):
        safe_item, safe_why = item("t_v1#1", location="src/a.py:4", fix="Escape the join"), "Escape every joined path"
        varied: dict[str, dict[str, Any]] = {  # safe labels only: the unsafe values are never printed
            "none (safe pair)": {}, "extra traversal id beside every mandatory id": {"inventory": [{**safe_item, "finding_ids": ["t_v1#1", "../../private/notes"]}]},
            "URL as the location": {"inventory": [{**safe_item, "location": "https://example.com/private"}]},
            "absolute path as the fix": {"inventory": [{**safe_item, "fix": "copy /srv/private/notes.txt"}]},
            "traversal in the recommendation used as the reason": {"recommendation": "follow ../../private/notes"}}
        for name, terms in varied.items():
            facts = {"case": "delivered_term", "varied": name}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED)
                aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                good = {**_full_fix(aid), **DIAGNOSIS, "inventory": [safe_item], "recommendation": safe_why}
                if terms:
                    gate = (_handoff(aid, {**good, **terms}) or {}).get("action", "allowed")
                    _complete(aid, {**good, **terms})  # past the handoff gate
                    leaked = bool(re.search(r"private|example\.com", json.dumps([_unit_json(), _inbox()])))
                    enabled, status = _owner_step()[2], _post(aid)
                    out, effects = _spawn(_tools()), _effects()
                    _summary(**facts, phase="unsafe", handoff=gate, enabled=enabled, status=status, shown_in_responses=leaked,
                             recorded_reason=None, repair_delivered=None, request_ok=out["ok"], **effects)
                    self.assertEqual((gate, enabled, status, leaked, out["ok"], effects["decisions"], effects["spawn_build"]),
                                     ("block", [], 422, False, False, 0, 0))
                self.assertIsNone(_handoff(aid, good))
                _complete(aid, good)
                self.answered_once(aid, **facts)
                self._delivered(safe_why, safe_item, **facts)

    def _delivered(self, why: str, entry: dict[str, Any], **facts: Any) -> None:
        """The reason recorded and the repair the one Build received, each compared with the approved words."""
        [build] = set(_effects()["builds"]) - ASSESSED
        body, [decision] = str(_cards()[build]["body"]), _rows("retry_limit_decision")
        got = {"recorded_reason_verbatim": decision["why"] == why, "reason_delivered": f"Owner's why: {why}" in body,
               **{f"{key}_delivered": str(entry[key]) in body for key in ("location", "violation", "fix")},
               "withheld_marker_in_repair": "[withheld" in body.split("## Fix Inventory", 1)[-1].split("\n## ", 1)[0]}
        _summary(phase="recipient", **facts, **got)
        self.assertEqual(got, {**dict.fromkeys(got, True), "withheld_marker_in_repair": False})

    def test_early_assessment_a_typed_direction_is_recorded_and_delivered_as_worded_or_refused(self):
        safe = "Use a queue"
        for name, typed in {"safe": safe, "restricted name": f"see {NAME}", "only a restricted name": NAME,
                            "traversal": "read ../../private/notes", "absolute path": "copy /srv/private/notes.txt",
                            "URL": "follow https://example.com/private"}.items():
            for surface in ("dashboard", "CLI"):
                facts = {"case": "typed_direction", "typed": name, "surface": surface}
                with self.subTest(**facts), isolated_hermes_home() as home:
                    _register(home, max_retries=9)
                    trl._mode("quick")
                    repeat_board(REOPENED)
                    trl._alter("t_b1", notes=f"holdout/u1/{NAME}")
                    aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                    _complete(aid, {**_full_fix(aid), **DIAGNOSIS})

                    def answer(why: str, _aid: str = aid, _surface: str = surface) -> tuple[bool, Any]:
                        if _surface == "dashboard":
                            code = _post(_aid, "different_approach", why=why)
                            return code == 201, code
                        code, text = trl._run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment", _aid,
                                                  "--choice", "different_approach", "--why", why, "--confirm", "--json")
                        self.assertNotRegex(text, r"private|example\.com")
                        return code == 0, f"exit {code}"
                    accepted, code = answer(typed)
                    if name != "safe":
                        out, effects = _spawn(_tools()), _effects()
                        _summary(**facts, phase="unsafe", answer=code, recorded_reason=None, request_ok=out["ok"], **effects)
                        self.assertEqual((accepted, out["ok"], effects["decisions"], effects["spawn_build"]), (False, False, 0, 0))
                        accepted, code = answer(safe)
                    self.assertTrue(accepted, code)
                    build = self.step(builds=1, decisions=1, ok=True, phase="safe", answer=code, **facts)["task_id"]
                    shown = f"Owner's direction: {safe}" in str(_cards()[build]["body"])
                    _summary(**facts, phase="recipient", direction_delivered=shown,
                             recorded_reason_verbatim=_rows("retry_limit_decision")[0]["why"] == safe)
                    self.assertEqual((shown, _rows("retry_limit_decision")[0]["why"]), (True, safe))

    def test_early_assessment_names_restricted_or_unlistable_after_the_answer_stop_its_use(self):
        """What must be withheld is asked again at spend: a name the approved terms hold that is restricted by then, or no
        complete list of the names, spends nothing; the same grant works once they can be delivered again."""
        for when, (state, names) in itertools.product(("before the answer", "after the answer"), {
                "not restricted": [], "a term now restricted": [NAME], "names cannot be listed": None}.items()):
            facts = {"case": "restricted_names", "changed": when, "names": state}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(REOPENED)
                aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                entry = item("t_v1#1", fix=f"cover {NAME}")
                _complete(aid, {**_full_fix(aid), **DIAGNOSIS, "inventory": [entry]})
                answered, usable = when.startswith("after"), names == []
                if answered:
                    self.assertEqual(_post(aid), 201)
                with mock.patch("factonio.orchestrator.guards.restricted_scenario_names", return_value=names), \
                        mock.patch("factonio.projections.workstream_reads.restricted_scenario_names", return_value=names):
                    if usable:
                        self.answered_once(aid, **facts) if not answered else self.step(builds=1, decisions=1, ok=True, **facts)
                    elif answered:
                        self.step(builds=0, decisions=1, phase="withheld", **facts)
                    else:
                        served = _owner_step()[2]
                        status, effects = _post(aid), _effects()
                        _summary(**facts, phase="withheld", enabled=served, status=status, **effects)
                        self.assertEqual(("complete_fix" in served, status, effects["decisions"]), (False, 422 if names else 503, 0))
                if not usable:
                    self.step(builds=1, decisions=1, ok=True, phase="listed again", **facts) if answered else \
                        self.answered_once(aid, evidence="listed again", **facts)
                self._delivered("do it", entry, **facts)

    def test_early_assessment_running_and_completed_counts_agree_on_every_display(self):
        from factonio.repos import update_repo
        from tests.test_v2_retry_limit import _Api

        for allowance, live in itertools.product(("completed amendment", "quick direction"), (1, 2)):
            facts = {"case": "displayed_counts", "allowance": allowance, "limit_at_the_stop": 1, "limit_now": live, "lifetime": 2}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                decision = _directed(mode="quick" if allowance == "quick direction" else "feature")
                if allowance == "completed amendment":
                    _seed([amendment_card(decision, "approach", status="done")], {"t_am": [run()]})
                build = self.step(builds=1, decisions=1, ok=True, **facts)["task_id"]
                _rejected(build, "t_v3", prior_header(), findings=[], prior_findings=[trl.OPEN_F1])
                aid = str(self.step(builds=1, decisions=1, assessments=2, **facts)["retry_limit"]["assessment_task_id"])
                update_repo(REPO, max_retries=live)
                for phase in ("running", "completed"):
                    if phase == "running":
                        _update(aid, status="running")
                    else:
                        _complete(aid, {**_full_fix(aid), **DIAGNOSIS})
                    unit, listed = _unit_json(), _Api().summary_unit()
                    shown = {name: re.findall(r"stopped at (\d+ of \d+ \w+)", read["retry_limit"]["sentence"])
                             for name, read in (("Unit", unit), ("Workstream", listed))}
                    why = [i["intervention"]["why"] for i in _inbox() if i["needs_you"]]
                    _summary(**facts, assessment_state=phase, stop_shown=shown, inbox_why=why, lifetime_used=unit["retry_summary"]["used"])
                    self.assertEqual((shown, unit["retry_summary"]["used"]), ({"Unit": ["0 of 1 Retry"], "Workstream": ["0 of 1 Retry"]}, 2))
                    self.assertEqual(len(why), int(phase == "completed"))
                    for text in why:  # the stop's own counts, then today's where they differ
                        self.assertIn("after 0 Retries; a repeated blocking defect stopped the next repair before the Retry limit of 1 Retry.", text)
                        self.assertEqual(re.findall(r"Now .* used\.", text), [] if live == 1 else [f"Now 0 of {live} Retries are used."])

    def test_early_assessment_a_quick_recommendation_stays_about_the_request_after_the_owner_stops(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            trl._mode("quick")
            repeat_board(REOPENED)
            aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
            _complete(aid, {"outcome": "spec_conflict", "why": "w", "recommendation": "Ask for one format.", **DIAGNOSIS})
            seen = []
            for state in ("waiting for the owner", "the owner stopped"):
                if state == "the owner stopped":
                    self.assertEqual(_post(aid, "verification_problem"), 201)
                step = _unit_json()["retry_limit"]
                seen.append(step["assessment"]["outcome_label"])
                _summary(case="quick_recommendation", state=state, step=step["state"], recommends=seen[-1], label=step["label"], **_effects())
                self.assertNotIn("Specification", json.dumps(step))
            self.assertEqual(seen, ["A change to the request"] * 2)
            self.step(builds=0, decisions=1, case="quick_recommendation", state="the owner stopped, next request")


def _cases() -> tuple[type, ...]:
    return (TestEarlyAssessmentOneScopedAnswer, TestEarlyAssessmentDurableEpisode, TestEarlyAssessmentServedRepair,
            TestEarlyAssessmentSingleVariations, TestEarlyAssessmentWithoutIndexes, TestEarlyAssessmentConfirmedAcrossProcesses,
            TestEarlyAssessmentContradictions, TestEarlyAssessmentWholeInterval, TestEarlyAssessmentBoundEpisode,
            TestEarlyAssessmentCompletionNotAVisit, TestEarlyAssessmentCompletionToUse, TestEarlyAssessmentSpentHistory,
            TestEarlyAssessmentScopeAndDelivery)


if __name__ == "__main__":
    unittest.main()
