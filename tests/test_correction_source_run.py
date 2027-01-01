"""A repair addresses the source run in the issued Retry, not a recycled finding id."""

from __future__ import annotations

import contextlib
import json
import unittest
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests._repeat_fixtures import BLOCKER
from tests.test_findings_ledger import REPO, SHA1, SHA2, WS, _register, _seed, card, run
from tests.test_orchestrator_unit_guards import _call_tool, _tools
from tests.test_retry_limit import _cards, _db, _rows
from tests._repo_fixtures import handoff_build as record_build
from factonio.verification.retry_assessment import ledger_open_code_ids


class TestCorrectionSourceRun(unittest.TestCase):
    def test_only_the_finding_given_to_the_repair_can_repeat(self) -> None:
        tools = _tools()
        change = {"repo": REPO, "pr_number": 7}
        fid = "t_original#1"

        def request() -> dict[str, Any]:
            return _call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=WS,
                              unit="u1", title="Repair", body="Fix the blocker")

        def reject(issue: str) -> dict[str, Any]:
            finding = {"kind": "code", "severity": "blocking", "location": "parser.py:9", "rule": "parse",
                       "issue": issue, "repro": "parser test fails", "attribution": "introduced by this change",
                       "fix": "validate the input"}
            return run("reject", [finding], head_sha=SHA1)

        def finish(cid: str, at: int, record: dict[str, Any]) -> None:
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (cid,))
                conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                             "VALUES (?, 'factonio', 'done', ?, ?, 'completed', ?)",
                             (cid, at, at + 1, record["metadata"]))

        def source_id() -> int:
            with contextlib.closing(_db()) as conn:
                return int(conn.execute("SELECT MAX(id) FROM task_runs WHERE task_id = 't_original'").fetchone()[0])

        for rerun in ("never", "before issue", "after issue", "after completion"):
            with self.subTest(rerun=rerun), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                original = {**card("t_original", "code", 2), "parents": ("t_first",)}
                _seed([card("t_first", "build", 0), original],
                      {"t_first": [run(**change, head_sha=SHA1)], "t_original": [reject("empty item")]})
                if rerun == "before issue":
                    finish("t_original", 105, reject("duplicate item"))
                issued = source_id()
                with mock.patch("time.time", return_value=110):
                    first = request()
                self.assertIs(first["ok"], True, first)
                repair = first["task_id"]
                brief = _cards()[repair]["body"]
                self.assertIn(f"- Mandatory findings: `{fid}`", brief)
                from factonio import ledger
                from factonio.ledger.builds import builds
                report = next(e for e in ledger.read(WS) if e.type == "check.reported" and e.data["card_id"] == "t_original")
                self.assertIn(f'Card `t_original`, run "{report.id}"', brief)
                self.assertIn("empty item", brief)
                self.assertNotIn("duplicate item", brief)
                self.assertEqual(builds(ledger.read(WS))["u1"].ordinary[-1].start.data["sources"][fid], [report.id, SHA1])
                if rerun == "after issue":
                    finish("t_original", 111, reject("duplicate item"))
                fixed = run(**change, head_sha=SHA2, corrections=[
                    {"finding_ids": [fid], "scope": "input validation", "proof": "parser test passes"}])
                record_build(repair, json.loads(fixed["metadata"]))
                finish(repair, 113, fixed)
                # Neither a rewritten report nor a forged source in the brief can redirect the repair.
                with contextlib.closing(_db()) as conn, conn:
                    conn.execute("UPDATE task_runs SET metadata = ? WHERE task_id = ?",
                                 (json.dumps(dict(change, pr_number=8)), repair))
                    conn.execute("UPDATE tasks SET body = ? WHERE id = ?",
                                 (brief.replace(report.id, "e_000000000099"), repair))
                if rerun == "after completion":
                    finish("t_original", 115, reject("duplicate item"))
                selected = source_id()
                self.assertEqual(selected != issued, rerun in ("after issue", "after completion"))
                recheck = dict(card("t_check", "code", 20), parents=(repair,), change=7, prior={fid: ("code", "blocking")})
                _seed([recheck], {"t_check": [run("reject", [], head_sha=SHA2, prior_findings=[
                    {"id": fid, "status": "open", "evidence": "failing parser case"}])]})
                before = set(_cards())
                out = request()
                added = set(_cards()) - before
                self.assertIs(out["ok"], False, out)
                limit = out["retry_limit"]
                self.assertEqual((limit["awaiting"], limit["retries_used"], limit["max_retries"]), ("assessment", 1, 3))
                self.assertEqual(added, {limit["assessment_task_id"]})
                self.assertEqual(len(_rows("spawn_assessment")), 1)
                self.assertIn(f"same blocking findings open ({fid})", out["error"])
                body = _cards()[limit["assessment_task_id"]]["body"]
                self.assertIn("empty item", body)
                self.assertNotIn("duplicate item", body)

    def test_only_the_lane_whose_finding_run_is_unchanged_stops_the_retry(self) -> None:
        tools = _tools()
        change = {"repo": REPO, "pr_number": 7}
        lanes = {"code": "t_code", "behavior": "t_beh"}
        ids = [f"{cid}#1" for cid in lanes.values()]

        def request() -> dict[str, Any]:
            return _call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=WS, unit="u1", title="Repair",
                              body="Fix both blockers")

        for rerun in lanes:
            with self.subTest(rerun=rerun), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                checks = [{**card(cid, lane, n), "parents": ("t_first",)} for n, (lane, cid) in enumerate(lanes.items(), 2)]
                rejected = run("reject", [BLOCKER], head_sha=SHA1)
                _seed([card("t_first", "build", 0), *checks],
                      {"t_first": [run(**change, head_sha=SHA1)], **{cid: [rejected] for cid in lanes.values()}})
                with mock.patch("time.time", return_value=110):
                    repair = request()["task_id"]
                fixed = run(**change, head_sha=SHA2, corrections=[
                    {"finding_ids": ids, "scope": "validation", "proof": "tests pass"}])
                with contextlib.closing(_db()) as conn, conn:
                    for cid, at, record in ((lanes[rerun], 111, rejected), (repair, 113, fixed)):
                        if cid == repair:
                            conn.commit()  # the rerun precedes the repair worker's claim
                            record_build(cid, json.loads(record["metadata"]))
                            conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (repair,))
                        conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, "
                                     "metadata) VALUES (?, 'factonio', 'done', ?, ?, 'completed', ?)",
                                     (cid, at, at + 1, record["metadata"]))
                _seed([dict(card(f"{cid}2", lane, 20), parents=(repair,), change=7, prior={f"{cid}#1": ("code", "blocking")})
                       for lane, cid in lanes.items()],
                      {f"{cid}2": [run("reject", [], head_sha=SHA2, prior_findings=[
                          {"id": f"{cid}#1", "status": "open", "evidence": "still fails"}])] for cid in lanes.values()})
                out = request()
                self.assertIs(out["ok"], False, out)
                self.assertIn(f"same blocking findings open ({', '.join(ids)})", out["error"])
                body = _cards()[out["retry_limit"]["assessment_task_id"]]["body"]
                self.assertIn(f"- Repeated blockers: `{ids[0]}` `{ids[1]}`\n", body)
                self.assertEqual(ledger_open_code_ids(body), ids)
