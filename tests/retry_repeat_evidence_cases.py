"""`early_assessment` regressions over persisted boards (Unit 4, `d_5ebab67db51c`): one decision for repeat
detection, Build permission and the owner views, observed only through the public interfaces (`factonio_spawn_build`,
the owner CLI, `/v2` reads) after reopening the stores. `tests.test_verify_reports` loads them, so the public
``-k early_assessment`` route runs these cases; each case writes one safe fixture summary line to stderr.

The same module runs unchanged on the failed candidate ``391e20dd`` as the red control: it uses only fixtures and
interfaces that revision ships.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import sqlite3
import sys
import unittest
from collections.abc import Iterator
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from tests.test_findings_ledger import REPO, SHA1, _register  # noqa: E402
from tests.test_orchestrator_unit_guards import _call_tool, _tools  # noqa: E402
from tests import test_retry_limit as trl  # noqa: E402
from tests.test_retry_limit import (  # noqa: E402
    DIAGNOSIS, LINKED, REOPENED, SIBLING, _cards, _complete, _db, _full_fix, _rows, _spawn, prior_header,
    repeat_board,
)

LANES, VIAS, MODES = ("code", "behavior"), (REOPENED, LINKED), ((7, 7), (None, None))
GOVERNING = ("t_b1", "t_v1", "t_b2", "t_v2")


def _summary(**facts: Any) -> None:
    """One safe fixture summary line per case: starting facts, the single variation and the observed effects."""
    sys.stderr.write(f"early_assessment {json.dumps(facts, sort_keys=True)}\n")


def _effects() -> dict[str, Any]:
    """The persisted effects, read from freshly opened stores: Build and assessment Cards and Trail rows."""
    cards = _cards()
    return {"builds": sorted(c for c, t in cards.items() if t["title"].startswith("[build]")),
            "assessments": sorted(c for c, t in cards.items() if t["title"].startswith("[assess]")),
            "spawn_build": len(_rows("spawn_build")), "spawn_assessment": len(_rows("spawn_assessment")),
            "decisions": len(_rows("retry_limit_decision"))}


def _metadata(card_id: str, value: Optional[str] = None) -> list[Any]:
    """The stored metadata of every run of ``card_id``; with ``value``, each replaced by it (``None``: read only)."""
    with contextlib.closing(_db()) as conn, conn:
        rows = conn.execute("SELECT id, metadata FROM task_runs WHERE task_id = ? ORDER BY id", (card_id,)).fetchall()
        if value is not None:
            conn.execute("UPDATE task_runs SET metadata = ? WHERE task_id = ?", (value, card_id))
    return [r["metadata"] for r in rows]


def _restore(card_id: str, original: list[Any]) -> None:
    with contextlib.closing(_db()) as conn, conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM task_runs WHERE task_id = ? ORDER BY id", (card_id,))]
        for rid, meta in zip(ids, original, strict=True):
            conn.execute("UPDATE task_runs SET metadata = ? WHERE id = ?", (meta, rid))


def _served() -> Optional[dict[str, Any]]:
    from tests.test_v2_retry_limit import _Api

    return _Api().unit()["retry_limit"]


def _via(second: dict[str, Any]) -> str:
    return "reopened" if second is REOPENED else "linked"


class TestEarlyAssessmentGoverningEvidence(unittest.TestCase):
    """Unreadable governing records refuse with nothing created, decided or spent, before and after a hold."""

    def _refused_unavailable(self, before: dict[str, Any], **facts: Any) -> None:
        out = _spawn(_tools())
        after = _effects()
        _summary(**facts, ok=out.get("ok"), trigger=(out.get("retry_limit") or {}).get("trigger"), **after)
        self.assertIs(out.get("ok"), False, out)
        self.assertIn("cannot be read", out.get("error", ""))
        self.assertNotIn("retry_limit", out)  # no Retry-limit refusal: nothing was decided
        self.assertEqual(after, before)  # no Build, assessment, seed or decision; no Retry spent

    def test_early_assessment_a_damaged_governing_run_refuses_until_restored_then_one_assessment(self):
        for lane, second, prs, damaged in itertools.product(LANES, VIAS, MODES, GOVERNING):
            facts = {"lane": lane, "via": _via(second), "local": prs[0] is None, "damaged": damaged}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(second, lane=lane, prs=prs)
                before, original = _effects(), _metadata(damaged, "{")
                self._refused_unavailable(before, phase="before_hold", **facts)
                self.assertIsNone(_served())  # a read announces nothing and creates nothing
                _restore(damaged, original)
                aid = self._held_once(**facts)
                _metadata(damaged, "{")  # damage again after the hold: the same episode still holds
                self._still_held(aid, phase="damaged_hold", **facts)
                _restore(damaged, original)
                self._still_held(aid, phase="restored_hold", **facts)

    def _held_once(self, **facts: Any) -> str:
        tools = _tools()
        first = _spawn(tools)["retry_limit"]
        again = _spawn(tools)["retry_limit"]  # a replay: the same Card, nothing spent
        effects = _effects()
        _summary(**facts, phase="restored", trigger=first["trigger"], assessment=first["assessment_task_id"],
                 replay_same=again["assessment_task_id"] == first["assessment_task_id"], **effects)
        self.assertEqual((first["trigger"], again["assessment_task_id"]), ("repeated_defect",
                                                                          first["assessment_task_id"]))
        self.assertEqual((effects["assessments"], effects["spawn_build"], effects["spawn_assessment"],
                          effects["decisions"]), ([first["assessment_task_id"]], 0, 1, 0))
        return str(first["assessment_task_id"])

    def _still_held(self, aid: str, **facts: Any) -> None:
        out = _spawn(_tools())
        effects, limit = _effects(), out.get("retry_limit") or {}
        _summary(**facts, ok=out.get("ok"), assessment=limit.get("assessment_task_id"), **effects)
        self.assertIs(out.get("ok"), False, out)
        self.assertEqual((limit.get("assessment_task_id"), limit.get("trigger"), limit.get("awaiting")),
                         (aid, "repeated_defect", "assessment"))
        self.assertEqual((effects["assessments"], effects["spawn_build"], effects["decisions"]), ([aid], 0, 0))
        self.assertEqual((_served() or {}).get("state"), "assessment")

    def test_early_assessment_intact_controls_stop_for_one_assessment_in_every_lane_link_and_target(self):
        for lane, second, prs in itertools.product(LANES, VIAS, MODES):
            facts = {"lane": lane, "via": _via(second), "local": prs[0] is None, "damaged": None}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(second, lane=lane, prs=prs)
                self._held_once(**facts)

    def test_early_assessment_at_the_limit_damage_creates_nothing_and_one_normal_assessment_wins(self):
        for lane, damaged in itertools.product(LANES, ("t_b1", "t_v2")):
            facts = {"lane": lane, "damaged": damaged, "max_retries": 1}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                repeat_board(REOPENED, lane=lane)
                before, original = _effects(), _metadata(damaged, "{")
                self._refused_unavailable(before, phase="at_limit", **facts)
                _restore(damaged, original)
                first = _spawn(_tools())["retry_limit"]
                effects = _effects()
                _summary(**facts, phase="restored", trigger=first["trigger"], **effects)
                self.assertEqual((first["trigger"], effects["spawn_assessment"], effects["spawn_build"]),
                                 ("retry_limit", 1, 0))  # the exhausted allowance wins: one normal assessment

    def test_early_assessment_readable_absence_or_unrelated_damage_keeps_an_ordinary_build(self):
        """Readable non-recurrence is no stop, and damage to a record no claimed link depends on is no veto."""
        legacy = {**LINKED, "findings": [dict(SIBLING)]}  # the sibling without its optional related_prior
        for lane, prs, damaged in itertools.product(LANES, MODES, ("t_b1", "t_v1", None)):
            facts = {"lane": lane, "local": prs[0] is None, "damaged": damaged, "via": "legacy_unlinked"}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(legacy, lane=lane, prs=prs, header=prior_header(linkable=None))
                if damaged:
                    _metadata(damaged, "{")
                out = _spawn(_tools())
                effects = _effects()
                _summary(**facts, ok=out.get("ok"), **effects)
                self.assertIs(out.get("ok"), True, out)
                self.assertEqual((effects["spawn_build"], effects["assessments"]), (1, []))


GHE, GITLAB = "github.example.com", "gitlab.example.com:8443"


def _target_board(lane: str, *, url: str, base: tuple[str, str] = ("main", "main"),
                  stale_pr_then_local: bool = False) -> None:
    """A reopened repeat whose round-2 Verify run also reports ``url``; ``base`` the two local rounds' base
    branches; ``stale_pr_then_local``: Build 2 first completed on PR #7, then finally delivered locally."""
    local = not url
    repeat_board(REOPENED, lane=lane, prs=(None, None) if local else (7, 7))
    with contextlib.closing(_db()) as conn, conn:
        if url:
            rows = conn.execute("SELECT id, metadata FROM task_runs WHERE task_id = 't_v2'").fetchall()
            for r in rows:
                conn.execute("UPDATE task_runs SET metadata = ? WHERE id = ?",
                             (json.dumps({**json.loads(r["metadata"]), "published_pr": url}), r["id"]))
        if local and base[1] != "main":
            body = conn.execute("SELECT body FROM tasks WHERE id = 't_v2'").fetchone()["body"]
            conn.execute("UPDATE tasks SET body = ? WHERE id = 't_v2'", (body.replace("base=`main`", f"base=`{base[1]}`"),))
            for r in conn.execute("SELECT id, metadata FROM task_runs WHERE task_id = 't_b2'").fetchall():
                conn.execute("UPDATE task_runs SET metadata = ? WHERE id = ?",
                             (json.dumps({**json.loads(r["metadata"]), "base_branch": base[1]}), r["id"]))
    if stale_pr_then_local:
        _stale_pr_then_local()


def _stale_pr_then_local() -> None:
    """Build 2's older completed run published PR #7; its newest (completing) run delivered the local branch."""
    with contextlib.closing(_db()) as conn, conn:
        conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                     "VALUES ('t_b2', 'factonio', 'done', 0, 1, 'completed', ?)",
                     (json.dumps({"repo": REPO, "pr_number": 7, "head_sha": SHA1}),))
        rows = conn.execute("SELECT id FROM task_runs WHERE task_id = 't_b2' ORDER BY id").fetchall()
        newest = conn.execute("SELECT metadata FROM task_runs WHERE id = ?", (rows[0]["id"],)).fetchone()["metadata"]
        stale = conn.execute("SELECT metadata FROM task_runs WHERE id = ?", (rows[-1]["id"],)).fetchone()["metadata"]
        conn.execute("UPDATE task_runs SET metadata = ? WHERE id = ?", (stale, rows[0]["id"]))
        conn.execute("UPDATE task_runs SET metadata = ? WHERE id = ?", (newest, rows[-1]["id"]))


TARGETS: dict[str, tuple[dict[str, Any], dict[str, Any], bool]] = {  # name: (registration, board, stops)
    "matching GitHub Enterprise URL": ({"forge": "github", "host": GHE}, {"url": f"https://{GHE}/{REPO}/pull/7"}, True),
    "matching self-managed GitLab URL with port": ({"forge": "gitlab", "host": GITLAB},
                                                   {"url": f"https://{GITLAB}/{REPO}/-/merge_requests/7"}, True),
    "the same path and number on another forge": ({}, {"url": f"https://gitlab.com/{REPO}/-/merge_requests/7"}, False),
    "the same path and number on another host": ({}, {"url": f"https://{GHE}/{REPO}/pull/7"}, False),
    "another port of the registered host": ({"forge": "gitlab", "host": GITLAB},
                                            {"url": f"https://gitlab.example.com:9443/{REPO}/-/merge_requests/7"}, False),
    "matching local continuation on one base": ({}, {"url": ""}, True),
    "local rounds on different bases": ({}, {"url": "", "base": ("main", "develop")}, False),
    "a stale PR run before the final local delivery": ({}, {"url": "", "stale_pr_then_local": True}, True),
}


class TestEarlyAssessmentTargetIdentity(unittest.TestCase):
    """Forge, host with port, Repository, Change and local base all bind; equal path and number elsewhere do not."""

    def test_early_assessment_only_the_registered_forge_host_change_and_base_prove_a_repeat(self):
        for lane, (name, (registration, board, stops)) in itertools.product(LANES, TARGETS.items()):
            with self.subTest(lane=lane, case=name), isolated_hermes_home() as home:
                _register(home, max_retries=3, **registration)
                _target_board(lane, **board)
                out = _spawn(_tools())
                effects = _effects()
                trigger = (out.get("retry_limit") or {}).get("trigger")
                shown = {}
                if stops and board["url"]:  # the Change the assessor is told to read, host and port included
                    body = _cards()[out["retry_limit"]["assessment_task_id"]]["body"]
                    host = f"GH_HOST={GHE} gh pr diff 7 --repo {REPO}" if registration["forge"] == "github" else GITLAB
                    shown = {"registered_target_shown": host in body}
                    self.assertIn(host, body)
                _summary(lane=lane, case=name, ok=out.get("ok"), trigger=trigger, **shown, **effects)
                self.assertEqual(trigger, "repeated_defect" if stops else None, out)
                self.assertEqual((effects["spawn_build"], effects["spawn_assessment"]), (0, 1) if stops else (1, 0))


class TestEarlyAssessmentOwnerViews(unittest.TestCase):
    """The stamped contract checked at every read and decision; original stop counts and archived holds served."""

    def _assessed(self, *, diagnosis: bool) -> str:
        repeat_board(REOPENED)
        aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
        _complete(aid, {**_full_fix(aid), **(DIAGNOSIS if diagnosis else {})})
        return aid

    def test_early_assessment_a_stored_result_without_its_diagnosis_enables_and_records_nothing(self):
        from tests.test_v2_retry_limit import _run_id

        for missing in ("diagnosis", "recurrence", "disproof", "truncated"):
            with self.subTest(missing=missing), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                aid = self._assessed(diagnosis=True)
                full = json.loads(_metadata(aid)[-1])
                _metadata(aid, "{" if missing == "truncated" else json.dumps({k: v for k, v in full.items() if k != missing}))
                served = _served() or {}
                code, out = trl.TestOwnerDecision()._decide(aid, "complete_fix", "--confirm")
                effects = _effects()
                run_id = _run_id(aid)
                _summary(case="damaged_result", missing=missing, served_label=served.get("label"), cli_code=code,
                         assessment=aid, run=run_id, **effects)
                self.assertEqual(served.get("label"), "Finished without a usable result")
                self.assertNotEqual(code, 0, out)
                self.assertEqual((effects["decisions"], effects["spawn_build"]), (0, 0))
                _metadata(aid, json.dumps(full))  # restored: the same pending decision, now answerable once
                step = _owner_step()
                self.assertEqual((step[:2], len(step[2])), (("owner_decision", aid), 4))
                code, out = trl.TestOwnerDecision()._decide(aid, "complete_fix", "--confirm")
                effects = _effects()
                pinned = _rows("retry_limit_decision")[0]["evidence"]["assessment_run_id"]
                _summary(case="restored_result", missing=missing, served=step, cli_code=code, assessment=aid, run=pinned,
                         same_run=pinned == run_id, **effects)
                self.assertEqual((code, effects["decisions"], effects["spawn_build"], pinned), (0, 1, 0, run_id), out)

    def test_early_assessment_an_archived_unanswered_assessment_holds_without_a_queued_claim(self):
        from tests.test_v2_retry_limit import _Api

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            repeat_board(REOPENED)
            aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("UPDATE tasks SET status = 'archived' WHERE id = ?", (aid,))
            served, items = _served() or {}, _Api().inbox()
            out = _spawn(_tools())
            effects = _effects()
            _summary(case="archived_hold", label=served.get("label"), inbox=[i.get("lane_reason") for i in items],
                     ok=out.get("ok"), **effects)
            self.assertEqual((served.get("state"), out.get("ok")), ("assessment", False))
            self.assertNotEqual(served.get("label"), "Queued")
            self.assertFalse(any("queued" in str(i.get("lane_reason")) for i in items), items)
            self.assertEqual((effects["assessments"], effects["spawn_build"]), ([aid], 0))

    def test_early_assessment_history_keeps_the_stop_counts_while_the_live_budget_changes(self):
        from factonio.repos import update_repo
        from tests.test_v2_retry_limit import _Api

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            self._assessed(diagnosis=True)
            update_repo(REPO, max_retries=5)
            [item] = _Api().inbox()
            why = item["intervention"]["why"]
            _summary(case="stop_counts", why=why)
            self.assertIn("before the Retry limit of 3 Retries", why)  # the stop's own counts, not today's limit
            self.assertIn("Now 1 of 5 Retries are used", why)


def _owner_step() -> tuple[Optional[str], Optional[str], list[str]]:
    """The served step: ``(state, assessment Card id, enabled record_retry_decision choices)``."""
    from tests.test_v2_retry_limit import _Api

    unit = _Api().unit()
    step = unit["retry_limit"] or {}
    acts = [a for a in unit["actions"] if a["kind"] == "record_retry_decision" and not a.get("disabled_reason")]
    return step.get("state"), ((step.get("assessment") or {}).get("card") or {}).get("id"), \
        sorted(str(a["pins"]["choice"]) for a in acts)


def _task_row(card_id: str) -> dict[str, Any]:
    with contextlib.closing(_db()) as conn:
        return dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (card_id,)).fetchone())


def _put_row(row: dict[str, Any]) -> None:
    """Restore a saved ``tasks`` row as it was."""
    with contextlib.closing(_db()) as conn, conn:
        conn.execute("DELETE FROM tasks WHERE id = ?", (row["id"],))
        conn.execute(f"INSERT INTO tasks ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", tuple(row.values()))


def _update(card_id: str, **cols: Any) -> None:
    with contextlib.closing(_db()) as conn, conn:
        for col, value in cols.items():
            conn.execute(f"UPDATE tasks SET {col} = ? WHERE id = ?", (value, card_id))


def _hold(lane: str, prs: Any, *, done: bool = False) -> str:
    """A repeated-defect assessment holding the newest Build, whose opening link a rerun then removed: only the
    keyed Card (and its spawn record) still establishes the episode. Its id."""
    repeat_board(LINKED, lane=lane, prs=prs)
    aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
    if done:
        _complete(aid, {**_full_fix(aid), **DIAGNOSIS})
    trl.supersede(lane, prs, "related_prior", "rerun")
    return aid


_STAMP = "- Assessment trigger: `repeated_defect`\n"
_TRIGGER_DAMAGE = ("stamp_removed", "stamp_contradicted", "stamp_doubled", "record_contradicted", "record_unreadable",
                   "record_of_another_card")


def _bound(header: str) -> str:
    """``header`` with its linkable stamp bound to `t_v1`'s real run, as `repeat_board` binds round 2's."""
    with contextlib.closing(_db()) as conn:
        row = conn.execute("SELECT id FROM task_runs WHERE task_id = 't_v1'").fetchone()
    return header if row is None else header.replace("`t_v1#1`@`11`", f"`t_v1#1`@`{row['id']}`")


def _record_sql(sql: str, *params: Any) -> list[Any]:
    """Run ``sql`` on this isolated `trail.db` with its append-only triggers set aside, as store damage would."""
    from factonio import trail

    with contextlib.closing(sqlite3.connect(trail.trail_db_path())) as conn, conn:
        guards = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name IN "
                              "('decisions', 'decision_idempotency')")
        guards = guards.fetchall()
        for name, _ in guards:
            conn.execute(f"DROP TRIGGER {name}")
        rows = conn.execute(sql, params).fetchall()
        for _, create in guards:
            conn.execute(create)
    return rows


@contextlib.contextmanager
def _damaged_trigger(aid: str, damage: str) -> Iterator[None]:
    """``aid``'s trigger stamp or creation record damaged in the stores, then restored byte for byte."""
    row = _task_row(aid)
    [(rowid, raw)] = _record_sql("SELECT rowid, evidence_json FROM decisions WHERE decision = 'spawn_assessment' AND "
                                 "card_id = ?", aid)
    assert _STAMP in row["body"]
    contradicted = _STAMP.replace("repeated_defect", "retry_limit")
    stamps = {"stamp_removed": "", "stamp_contradicted": contradicted, "stamp_doubled": _STAMP + contradicted}
    records = {"record_contradicted": (aid, json.dumps({**json.loads(raw), "trigger": "retry_limit"})),
               "record_unreadable": (aid, "{"), "record_of_another_card": ("t_other", raw)}
    write = "UPDATE decisions SET card_id = ?, evidence_json = ? WHERE rowid = ?"
    if damage in stamps:
        _update(aid, body=row["body"].replace(_STAMP, stamps[damage], 1))
    else:
        _record_sql(write, *records[damage], rowid)
    try:
        yield
    finally:
        _update(aid, body=row["body"])
        _record_sql(write, aid, raw, rowid)


def _dashboard_decision(aid: str) -> int:
    """The status of the owner's `POST /retry-decision` on ``aid``'s newest run."""
    from tests.test_v2_retry_limit import _Api, _run_id

    return int(_Api().post({"repo": "acme-svc", "workstream": trl.WS, "unit": "u1", "assessment_card_id": aid,
                            "expected_run_id": _run_id(aid), "choice": "verification_problem", "confirmed": True}
                           ).status_code)


def _handoff(aid: str, metadata: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The `kanban_complete` gate's directive for the assessment worker of ``aid`` (``None``: it may complete)."""
    from factonio.entrypoints.agent_tools import make_pre_tool_call_hook

    with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": aid}):
        return make_pre_tool_call_hook(None)(tool_name="kanban_complete", args={"summary": "s", "metadata": metadata})


class TestEarlyAssessmentHoldState(unittest.TestCase):
    """An existing repeat hold is a fact: an inconsistent, missing or unkeyed assessment Card, a reduced cap or an
    unfinished replacement Verify Card never releases it; only restoring the record shows the same episode again."""

    CASES = tuple(itertools.product(LANES, MODES))

    def _refused(self, before: dict[str, Any], **facts: Any) -> None:
        out = _spawn(_tools())
        after, step = _effects(), _owner_step()
        _summary(**facts, ok=out.get("ok"), retry_limit=out.get("retry_limit"), served=step, **after)
        self.assertIs(out.get("ok"), False, out)
        self.assertIn("No Build Card", out.get("error", ""))
        self.assertNotIn("retry_limit", out)  # unknown: no Retry-limit refusal decides anything
        self.assertEqual(after, before)  # no Build, assessment, seed or decision; no Retry spent
        self.assertEqual(step, (None, None, []))  # nothing actionable is served while the episode is unknown

    def _held(self, aid: str, awaiting: str, **facts: Any) -> None:
        out = _spawn(_tools())
        limit, effects, step = out.get("retry_limit") or {}, _effects(), _owner_step()
        _summary(**facts, ok=out.get("ok"), retry_limit=limit, served=step, **effects)
        self.assertIs(out.get("ok"), False, out)
        self.assertEqual((limit.get("assessment_task_id"), limit.get("trigger"), limit.get("awaiting")),
                         (aid, "repeated_defect", awaiting))
        self.assertEqual((effects["assessments"], effects["spawn_build"], effects["spawn_assessment"],
                          effects["decisions"]), ([aid], 0, 1, 0))
        choices = sorted(("complete_fix", "different_approach", "spec_conflict", "verification_problem"))
        self.assertEqual(step, (awaiting, aid, choices if awaiting == "owner_decision" else []))

    def test_early_assessment_an_inconsistent_keyed_card_holds_unknown_until_restored(self):
        from factonio.repos import update_repo

        damage = {"workstream": ("body", f"- Workstream: `{trl.WS}`", "- Workstream: `elsewhere`"),
                  "repository": ("body", f"- Repository: `{REPO}`", "- Repository: `other/unrelated`"),
                  "unit": ("body", "- Unit: `u1`", "- Unit: `u9`"),
                  "phase": ("title", "[assess]", "[define]")}
        for (lane, prs), (what, (col, old, new)), cap in itertools.product(self.CASES, damage.items(), (3, 1)):
            facts = {"lane": lane, "local": prs[0] is None, "damaged": what, "max_retries": cap}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                aid = _hold(lane, prs)
                update_repo(REPO, max_retries=cap)
                row = _task_row(aid)
                self.assertIn(old, row[col])
                _update(aid, **{col: row[col].replace(old, new),
                                **({"skills": json.dumps(["factonio:define"])} if what == "phase" else {})})
                self._refused(_effects(), phase="inconsistent", **facts)
                _put_row(row)
                self._held(aid, "assessment", phase="restored", **facts)

    def test_early_assessment_a_recorded_assessment_whose_card_or_key_is_lost_holds_until_restored(self):
        from factonio.repos import update_repo

        for (lane, prs), lost, cap in itertools.product(self.CASES, ("card", "key"), (3, 1)):
            facts = {"lane": lane, "local": prs[0] is None, "lost": lost, "max_retries": cap}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                aid = _hold(lane, prs)
                update_repo(REPO, max_retries=cap)
                row = _task_row(aid)
                if lost == "card":
                    with contextlib.closing(_db()) as conn, conn:
                        conn.execute("DELETE FROM tasks WHERE id = ?", (aid,))
                else:
                    _update(aid, idempotency_key=None)
                self._refused(_effects(), phase="lost", **facts)  # its spawn record still names the episode
                _put_row(row)
                self._held(aid, "assessment", phase="restored", **facts)

    def test_early_assessment_a_lost_or_contradicted_trigger_holds_unknown_until_restored(self):
        """After the opening link is superseded only the Card and its creation record state the episode: when either
        side's trigger is lost or contradicts the other, nothing starts, is decided or completes until it is restored."""
        for (lane, prs), done, damage in itertools.product(self.CASES, (False, True), _TRIGGER_DAMAGE):
            facts = {"lane": lane, "local": prs[0] is None, "done": done, "damaged": damage}
            awaiting = "owner_decision" if done else "assessment"
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                aid = _hold(lane, prs, done=done)
                self._held(aid, awaiting, phase="intact", **facts)
                row = _task_row(aid)
                with _damaged_trigger(aid, damage):
                    before = _effects()
                    self._refused(before, phase="damaged", **facts)
                    code, out = trl.TestOwnerDecision()._decide(aid, "verification_problem", "--confirm")
                    self.assertNotEqual(code, 0, out)
                    self.assertIn("cannot be read consistently", out)
                    self.assertEqual(_dashboard_decision(aid), 503)
                    for meta in ({**_full_fix(aid), **DIAGNOSIS}, _full_fix(aid)):
                        self.assertEqual((_handoff(aid, meta) or {}).get("action"), "block")
                    self.assertEqual(_effects(), before)
                self.assertEqual(_task_row(aid), row)
                self.assertIsNone(_handoff(aid, {**_full_fix(aid), **DIAGNOSIS}))
                self.assertIn("metadata.diagnosis", (_handoff(aid, _full_fix(aid)) or {}).get("message", ""))
                self._held(aid, awaiting, phase="restored", **facts)
                if not done:
                    _complete(aid, {**_full_fix(aid), **DIAGNOSIS})
                self._one_build(aid)

    def _one_build(self, aid: str) -> None:
        code, out = trl.TestOwnerDecision()._decide(aid, "complete_fix", "--confirm")
        self.assertEqual(code, 0, out)
        with _damaged_trigger(aid, "stamp_removed"):  # the recorded decision is neither used nor dropped
            before = _effects()
            self.assertIs(_spawn(_tools())["ok"], False)
            self.assertEqual((_effects(), _owner_step()), (before, (None, None, [])))
        built = _spawn(_tools())
        self.assertIs(built["ok"], True, built)
        self.assertIn(json.loads(out)["decision_id"], _cards()[built["task_id"]]["body"])
        self.assertIs(_spawn(_tools())["ok"], False)
        self.assertEqual((_effects()["spawn_build"], _effects()["spawn_assessment"]), (1, 1))

    def test_early_assessment_damage_after_the_one_build_refunds_no_ordinary_retry(self):
        from tests.test_findings_ledger import _seed, card, run

        with isolated_hermes_home() as home:
            _register(home, max_retries=9)
            aid = _hold("code", (7, 7), done=True)
            code, out = trl.TestOwnerDecision()._decide(aid, "complete_fix", "--confirm")
            self.assertEqual(code, 0, out)
            build = _spawn(_tools())["task_id"]
            _complete(build, {"pr_number": 7, "repo": REPO, "head_sha": trl.SHA3})
            _seed([{**card("t_v3", "code", 0, header=trl.target_stamp(7, trl.SHA3, 2) + prior_header(linkable=None)),
                    "created_at": 4_000_000_000, "parents": (build,)}],
                  {"t_v3": [run(verdict="reject", findings=[dict(SIBLING)], prior_findings=[], head_sha=trl.SHA3)]})
            with _damaged_trigger(aid, "stamp_removed"):
                self._refused(_effects(), case="spent_decision", damaged="stamp_removed")
            limit = _spawn(_tools())["retry_limit"]  # the decision's one Build is spent: a new limit assessment
            self.assertEqual((limit["trigger"], limit["awaiting"]), ("retry_limit", "assessment"))
            self.assertEqual((_effects()["spawn_build"], _effects()["spawn_assessment"]), (1, 2))

    def test_early_assessment_an_amendment_waits_while_its_decisions_assessment_contradicts_its_creation(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            aid = _hold("code", (7, 7), done=True)
            code, out = trl.TestOwnerDecision()._decide(aid, "different_approach", "--confirm")
            self.assertEqual(code, 0, out)
            with _damaged_trigger(aid, "stamp_removed"):
                refused = _call_tool(_tools(), "factonio_spawn_amendment", repo=REPO, workstream=trl.WS, unit="u1",
                                     reason="approach", brief="Use approach B")
                self.assertIn("cannot be read consistently", refused.get("error", ""), refused)
                self.assertEqual((_rows("spawn_amendment"), _owner_step()), ([], (None, None, [])))
            self.assertEqual(_owner_step()[0], "amendment")

    def test_early_assessment_a_genuine_limit_assessment_keeps_its_contract_with_or_without_a_recorded_trigger(self):
        """Limit Cards from before early assessments record no trigger or creation; they owe no diagnosis and stay decidable."""
        for (lane, prs), recorded in itertools.product(self.CASES, ("trigger", "legacy", "none")):
            facts = {"lane": lane, "local": prs[0] is None, "recorded": recorded, "max_retries": 1}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=1)
                repeat_board(REOPENED, lane=lane, prs=prs)
                aid = str(_spawn(_tools())["retry_limit"]["assessment_task_id"])
                if recorded == "legacy":
                    trl.original_contract(aid)
                elif recorded == "none":
                    trl.original_contract(aid)
                    _record_sql("DELETE FROM decisions WHERE card_id = ?", aid)
                self.assertIsNone(_handoff(aid, _full_fix(aid)))
                _complete(aid, _full_fix(aid))
                limit = _spawn(_tools())["retry_limit"]
                _summary(**facts, retry_limit=limit, served=_owner_step(), **_effects())
                self.assertEqual((limit["assessment_task_id"], limit["trigger"], limit["awaiting"]),
                                 (aid, "retry_limit", "owner_decision"))
                self.assertEqual((_owner_step()[0], len(_owner_step()[2])), ("owner_decision", 4))
                code, out = trl.TestOwnerDecision()._decide(aid, "complete_fix", "--confirm")
                self.assertEqual(code, 0, out)
                self.assertIs(_spawn(_tools())["ok"], True)
                self.assertIs(_spawn(_tools())["ok"], False)

    def test_early_assessment_genuine_absence_and_unrelated_spawn_history_keep_an_ordinary_build(self):
        from factonio import trail
        from factonio.verification.retry_assessment import assessment_idempotency_key

        legacy = {**LINKED, "findings": [dict(trl.SIBLING)]}  # readable, no claimed link: no repeat
        others = {"older Build": ("u1", "t_b1"), "another Unit": ("u2", "t_b2"), "none": None}
        for (lane, prs), (name, other) in itertools.product(self.CASES, others.items()):
            facts = {"lane": lane, "local": prs[0] is None, "history": name}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(legacy, lane=lane, prs=prs, header=prior_header(linkable=None))
                if other is not None:
                    trail.log_decision("spawn_assessment", workstream=trl.WS, repo_slug=REPO, phase="build",
                                       card_id="t_gone", result="spawned",
                                       evidence={"idempotency_key": assessment_idempotency_key(trl.WS, *other)})
                out = _spawn(_tools())
                effects = _effects()
                _summary(**facts, ok=out.get("ok"), **effects)
                self.assertIs(out.get("ok"), True, out)
                self.assertEqual((effects["spawn_build"], effects["assessments"]), (1, []))

    def test_early_assessment_a_reduced_cap_with_an_unfinished_replacement_verify_keeps_the_hold(self):
        from factonio.repos import update_repo
        from tests.test_findings_ledger import _seed, card

        for (lane, prs), done in itertools.product(self.CASES, (False, True)):
            facts = {"lane": lane, "local": prs[0] is None, "done": done, "max_retries": 1}
            awaiting = "owner_decision" if done else "assessment"
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                aid = _hold(lane, prs, done=done)
                update_repo(REPO, max_retries=1)
                header = trl.target_stamp(prs[1], trl.SHA2, 1) + prior_header()
                _seed([{**card("t_v2r", lane, 5, status="running", header=header), "created_at": 4_000_000_500,
                        "parents": ("t_b2",)}], {})
                self._held(aid, awaiting, phase="unfinished_replacement", **facts)
                _complete("t_v2r", {"verdict": "reject", "findings": [dict(trl.UNRELATED)], "head_sha": trl.SHA2,
                                    "prior_findings": [trl.FIXED_F1]})
                self._held(aid, awaiting, phase="replacement_done", **facts)

    def test_early_assessment_malformed_stored_link_ids_prove_nothing_and_keep_valid_siblings(self):
        bad_ids: tuple[Any, ...] = ([], ["t_v1#1"], {"id": "t_v1#1"})
        trl_f = trl.SIBLING
        for (lane, prs), bad, sibling in itertools.product(self.CASES, bad_ids, (False, True)):
            reopened = {**REOPENED, "prior_findings": [{**trl.OPEN_F1, "id": bad}]
                        + ([dict(trl.OPEN_F1)] if sibling else [])}
            linked = {**LINKED, "findings": [{**trl_f, "related_prior": {**trl.LINK, "id": bad}}]
                      + ([{**trl_f, "related_prior": dict(trl.LINK)}] if sibling else [])}
            for second in (reopened, linked):
                facts = {"lane": lane, "local": prs[0] is None, "bad_id": type(bad).__name__, "valid_sibling": sibling,
                         "via": "reopened" if second is reopened else "linked"}
                with self.subTest(**facts), isolated_hermes_home() as home:
                    _register(home, max_retries=3)
                    repeat_board(second, lane=lane, prs=prs)
                    out = _spawn(_tools())
                    effects = _effects()
                    trigger = (out.get("retry_limit") or {}).get("trigger")
                    _summary(**facts, ok=out.get("ok"), trigger=trigger, error=out.get("error", "")[:80], **effects)
                    self.assertEqual(trigger, "repeated_defect" if sibling else None, out)
                    self.assertEqual((effects["spawn_build"], effects["spawn_assessment"]),
                                     (0, 1) if sibling else (1, 0))
                    self.assertEqual(_owner_step()[0], "assessment" if sibling else None)

    def test_early_assessment_a_completed_governing_card_without_its_run_rows_is_unavailable(self):
        for (lane, prs), second, damaged in itertools.product(self.CASES, VIAS, GOVERNING):
            facts = {"lane": lane, "via": _via(second), "local": prs[0] is None, "no_runs": damaged}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(second, lane=lane, prs=prs)
                with contextlib.closing(_db()) as conn, conn:
                    saved = [dict(r) for r in conn.execute("SELECT * FROM task_runs WHERE task_id = ?", (damaged,))]
                    conn.execute("DELETE FROM task_runs WHERE task_id = ?", (damaged,))
                out = _spawn(_tools())
                effects = _effects()
                _summary(**facts, ok=out.get("ok"), error=out.get("error", "")[:80], **effects)
                self.assertIs(out.get("ok"), False, out)
                self.assertIn("cannot be read", out.get("error", ""))
                self.assertNotIn("retry_limit", out)
                self.assertEqual((effects["spawn_build"], effects["spawn_assessment"], effects["assessments"]),
                                 (0, 0, []))
                with contextlib.closing(_db()) as conn, conn:
                    for r in saved:
                        conn.execute(f"INSERT INTO task_runs ({', '.join(r)}) VALUES ({', '.join('?' for _ in r)})",
                                     tuple(r.values()))
                restored = (_spawn(_tools()).get("retry_limit") or {}).get("trigger")
                self.assertEqual((restored, _effects()["spawn_assessment"]), ("repeated_defect", 1))

    def test_early_assessment_an_empty_governing_report_freezes_until_the_real_one_is_restored(self):
        """A completed run that reported nothing is lost evidence of a claimed repeat, whichever governing Card it is."""
        for (lane, prs), damaged, stored in itertools.product(self.CASES, GOVERNING, (None, "{}")):
            facts = {"case": "empty_report", "lane": lane, "local": prs[0] is None, "card": damaged, "stored": stored}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=9)
                repeat_board(LINKED, lane=lane, prs=prs)
                original = _metadata(damaged)
                _restore(damaged, [stored])
                out, effects = _spawn(_tools()), _effects()
                _summary(**facts, ok=out.get("ok"), phase="damaged", **effects)
                self.assertIn(f"{damaged} cannot be read", out.get("error", ""))
                self.assertEqual((out["ok"], effects["spawn_build"], effects["spawn_assessment"]), (False, 0, 0))
                _restore(damaged, original)
                out, effects = _spawn(_tools()), _effects()
                _summary(**facts, ok=out.get("ok"), phase="restored", **effects)
                self.assertEqual((out["retry_limit"]["trigger"], effects["spawn_build"], effects["spawn_assessment"]),
                                 ("repeated_defect", 0, 1))

    def test_early_assessment_archival_without_completion_keeps_ordinary_routing(self):
        """A lost run no claim pins; the Verify Card whose very run the later rejection pinned is a loss, archived or not."""
        for (lane, prs), damaged in itertools.product(self.CASES, ("t_b1", "t_v1")):
            facts = {"lane": lane, "local": prs[0] is None, "card": damaged, "how": "archived"}
            with self.subTest(**facts), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                repeat_board(LINKED, lane=lane, prs=prs)
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("UPDATE tasks SET status = 'archived' WHERE id = ?", (damaged,))
                    conn.execute("DELETE FROM task_runs WHERE task_id = ?", (damaged,))
                out = _spawn(_tools())
                effects = _effects()
                _summary(**facts, ok=out.get("ok"), error=out.get("error", "")[:80], **effects)
                pinned = damaged == "t_v1"
                self.assertEqual((out.get("ok"), "record of t_v1 cannot be read" in out.get("error", "")), (not pinned, pinned), out)
                self.assertEqual((effects["spawn_assessment"], (out.get("retry_limit") or {}).get("trigger")),
                                 (0, None), out)


def _cases() -> tuple[type, ...]:
    return (TestEarlyAssessmentGoverningEvidence, TestEarlyAssessmentTargetIdentity, TestEarlyAssessmentOwnerViews,
            TestEarlyAssessmentHoldState)


if __name__ == "__main__":
    unittest.main()
