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
import sys
import unittest
from typing import Any, Optional

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from tests.test_findings_ledger import REPO, SHA1, _register  # noqa: E402
from tests.test_orchestrator_unit_guards import _tools  # noqa: E402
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
                _summary(lane=lane, case=name, ok=out.get("ok"), trigger=trigger, **effects)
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
        for missing in ("diagnosis", "recurrence", "disproof"):
            with self.subTest(missing=missing), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                aid = self._assessed(diagnosis=True)
                full = json.loads(_metadata(aid)[-1])
                _metadata(aid, json.dumps({k: v for k, v in full.items() if k != missing}))
                served = _served() or {}
                code, out = trl.TestOwnerDecision()._decide(aid, "complete_fix", "--confirm")
                effects = _effects()
                _summary(case="damaged_result", missing=missing, served_label=served.get("label"), cli_code=code,
                         **effects)
                self.assertEqual(served.get("label"), "Finished without a usable result")
                self.assertNotEqual(code, 0, out)
                self.assertEqual((effects["decisions"], effects["spawn_build"]), (0, 0))
                _metadata(aid, json.dumps(full))  # restored: the same pending decision, now answerable once
                self.assertEqual((_served() or {}).get("state"), "owner_decision")
                code, out = trl.TestOwnerDecision()._decide(aid, "complete_fix", "--confirm")
                self.assertEqual((code, _effects()["decisions"]), (0, 1), out)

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


def _cases() -> tuple[type, ...]:
    return (TestEarlyAssessmentGoverningEvidence, TestEarlyAssessmentTargetIdentity, TestEarlyAssessmentOwnerViews)


if __name__ == "__main__":
    unittest.main()
