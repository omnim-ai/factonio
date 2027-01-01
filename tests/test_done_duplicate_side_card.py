"""Manual Done with an already-fixed side Card (issue #611)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import unittest
from typing import Any, Optional

from tests._env import isolated_hermes_home
from tests.test_orchestrator_unit_guards import _board
from tests.test_workstream_done import API, REPO, WS, _client, _done, _home, _merged, _request, _seed as _cards, _status

RECORD: dict[str, Any] = {
    "duplicate_of": "https://github.com/acme/svc/pull/560", "fix_commit": "32859f64",
    "verified_at": "origin/main 78afce81", "changed_files": [], "pr_opened": False,
}
DELIVERY = ("t_delivery", "[build] Delivery", WS, "done", {"repo": REPO, "pr_number": 5})
SHA = "c" * 40
PROSE = "Duplicate of #560, already fixed; no PR."
Run = tuple[str, Optional[int], Any] | tuple[str, Optional[int], Any, str]  # outcome, ended_at, metadata, summary


def _seed(cards: list[Any]) -> None:
    _cards(cards)
    for cid, _, _, _, meta in cards:
        if meta and "duplicate_of" in meta:
            _duplicate(cid, meta)


def _duplicate(cid: str = "t_side", meta: dict[str, Any] = RECORD) -> None:
    from factonio import ledger
    from factonio.ledger.builds import report
    from factonio.metrics.workstream_closure import records_duplicate

    assert records_duplicate(meta)
    data = dict(head=None, branch=None, change_id=None, base="main", corrections=[], duplicate_of=meta["duplicate_of"])
    ledger.append(WS, lambda rows: report(rows, cid, data, closed=False))


def _without(key: str) -> dict[str, Any]:
    return {k: v for k, v in RECORD.items() if k != key}


def _side(*runs: Run, status: str = "done", body: str = "", result: Optional[str] = None) -> None:
    """Replace the side Card's runs (oldest first), status and text."""
    with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
        conn.execute("UPDATE tasks SET status = ?, body = ?, result = ? WHERE id = 't_side'", (status, body, result))
        conn.execute("DELETE FROM task_runs WHERE task_id = 't_side'")
        conn.executemany(
            "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, summary, metadata) "
            "VALUES ('t_side', 'factonio', 'completed', 100, ?, ?, ?, ?)",
            [(ended, outcome, summary[0] if summary else PROSE, meta if isinstance(meta, str) else json.dumps(meta))
             for outcome, ended, meta, *summary in runs])


def _completed(meta: Any) -> Run:
    return "completed", 101, meta


def _spawned(workstream: str, **kw: Any) -> tuple[str, str]:
    """``(id, header)`` of a Build Card Factonio generates for a Build without a Unit slug."""
    from factonio.orchestrator import spawn_build_card
    from factonio.verification.panel_parts.stamps import card_header_block

    from tests._env import record_start

    record_start(workstream, REPO)
    card_id = spawn_build_card(REPO, workstream, "Again", "Fix it", allow_closed_workstream=True, **kw)["task_id"]
    with contextlib.closing(sqlite3.connect(_board())) as conn:
        (body,), = conn.execute("SELECT body FROM tasks WHERE id = ?", (card_id,))
    return card_id, card_header_block(body)


def _record_done(card_id: str, **meta: Any) -> None:
    """Complete ``card_id`` with the whole duplicate record."""
    from factonio.entrypoints.agent_tools_verify_handoff import record_build
    record_build(card_id, {**RECORD, **meta})
    with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
        conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (card_id,))
        conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) VALUES "
                     "(?, 'factonio', 'completed', 150, 151, 'completed', ?)", (card_id, json.dumps({**RECORD, **meta})))


def _reviewed(*findings: dict[str, Any]) -> None:
    """The delivery Build and its Code Check, which rejected it for ``findings`` or passed it; its Change is merged."""
    _seed([("t_delivery", "[build] Delivery", WS, "done", {"repo": REPO, "pr_number": 5, "head_sha": SHA})])
    with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
        conn.execute("INSERT INTO tasks (id, title, assignee, status, tenant, skills, created_at) "
                     "VALUES ('t_v', '[verify:code] Delivery', 'factonio', 'done', ?, ?, 101)",
                     (WS, json.dumps(["factonio:verify-code"])))
        meta = dict(repo=REPO, pr_number=5, head_sha=SHA, verdict="reject" if findings else "pass", findings=list(findings))
        conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                     "VALUES ('t_v', 'factonio', 'completed', 101, 102, 'completed', ?)", (json.dumps(meta),))
    from tests._repo_fixtures import seed_review
    seed_review(WS, {"code": "t_v", "behavior": "t_behavior"}, repository=REPO, change=5, head=SHA, build="t_delivery",
                verdicts={"code": "reject" if findings else "pass", "behavior": "pass"}, findings={"code": list(findings)})
    _merged(5)


class TestDoneDuplicateSideCard(unittest.TestCase):
    def test_completed_duplicate_needs_no_archiving(self) -> None:
        with _home():
            _seed([("t_delivery", "[build] Delivery", WS, "done", {"repo": REPO, "pr_number": 5}),
                   ("t_side", "[build] Check types", WS, "done", {
                       "duplicate_of": "https://github.com/acme/svc/pull/560",
                       "fix_commit": "32859f64", "verified_at": "origin/main 78afce81",
                       "changed_files": [], "pr_opened": False,
                   })])
            _merged(5)
            client = _client()
            endpoint = f"{API}/workstreams/{WS}/done"
            response = client.post(endpoint, json={"confirmed": True})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIs(response.json()["done"], True)
            self.assertIs(response.json()["already_done"], False)
            self.assertEqual(_status(client), ("done", None))
            again = client.post(endpoint, json={"confirmed": True})
            self.assertIs(again.json()["already_done"], True)
            self.assertEqual(again.json()["decision_id"], response.json()["decision_id"])
            row, = _done(WS)
            self.assertEqual(row.data["card_ids"], ["t_delivery", "t_side"])

    def _refused(self, client: Any, units: list[str], live: Optional[list[str]] = None, workstream: str = WS) -> None:
        res = client.post(f"{API}/workstreams/{workstream}/done", json={"confirmed": True})
        self.assertEqual(res.status_code, 409, res.text)
        detail = res.json()["detail"]
        self.assertEqual((detail["open_unit_keys"], detail["live_card_ids"]), (units, live or []))
        self.assertEqual(_done(workstream), [])

    def test_anything_short_of_one_complete_record_refuses(self) -> None:
        side = ["card:t_side"]
        metas: dict[str, tuple[Any, list[str]]] = {
            **{f"missing {key}": (_without(key), side) for key in RECORD},
            "prose only": ({}, side),
            "malformed JSON": ("{", side),
            "pr_opened zero": ({**RECORD, "pr_opened": 0}, side),
            "pr_opened null": ({**RECORD, "pr_opened": None}, side),
            "pr_opened true": ({**RECORD, "pr_opened": True}, side),
            "changed_files null": ({**RECORD, "changed_files": None}, side),
            "changed_files object": ({**RECORD, "changed_files": {}}, side),
            "changed_files listed": ({**RECORD, "changed_files": ["a.py"]}, side),
            "duplicate_of number": ({**RECORD, "duplicate_of": 560}, side),
            "duplicate_of reference": ({**RECORD, "duplicate_of": "acme/svc#560"}, side),
            "duplicate_of in text": ({**RECORD, "duplicate_of": f"see {RECORD['duplicate_of']}"}, side),
            "duplicate_of issue": ({**RECORD, "duplicate_of": "https://github.com/acme/svc/issues/560"}, side),
            "fix_commit not hex": ({**RECORD, "fix_commit": "unknown"}, side),
            "fix_commit with text": ({**RECORD, "fix_commit": "32859f64 or later"}, side),
            "fix_commit too short": ({**RECORD, "fix_commit": "32859f"}, side),
            "fix_commit number": ({**RECORD, "fix_commit": 32859764}, side),
            "verified_at blank": ({**RECORD, "verified_at": " "}, side),
            "verified_at without revision": ({**RECORD, "verified_at": "origin/main"}, side),
            "verified_at without ref": ({**RECORD, "verified_at": "78afce81"}, side),
            "unusable own Change": ({**RECORD, "pr_number": "none"}, side),
            "unusable own URL": ({**RECORD, "published_pr": ""}, side),
            "partial branch handoff": ({**RECORD, "branch": "fix/types"}, side),
            # No delivery receipt for this target: a run cannot turn a missing handoff into a Change.
            "lost Change": ({**RECORD, "repo": REPO, "pr_number": 9}, side),
            "unpublished branch": ({**RECORD, "branch": "fix/types", "head_sha": SHA}, side),
        }
        from factonio.metrics.workstream_closure import records_duplicate
        for name, (meta, _) in metas.items():
            if isinstance(meta, dict):
                self.assertFalse(records_duplicate(meta), name)
        cases: dict[str, tuple[list[Run], dict[str, Any], list[str]]] = {
            **{name: ([_completed(meta)], {}, units) for name, (meta, units) in metas.items()},
            "no run": ([], {}, side),
            "record then an unproven run": ([_completed(RECORD), _completed({})], {}, side),
            "unproven completion then record": ([_completed({}), _completed(RECORD)], {}, side),
            "earlier branch handoff": ([("blocked", 101, {"branch": "fix/types"}), _completed(RECORD)], {}, side),
            "earlier opened PR": ([("crashed", 101, {"pr_opened": True}), _completed(RECORD)], {}, side),
            "earlier Change": ([("blocked", 101, {"repo": REPO, "pr_number": 9}), _completed(RECORD)], {}, side),
            "run still open": ([("completed", None, RECORD)], {}, side),
            "earlier run still open": ([("crashed", None, {}), _completed(RECORD)], {}, side),
            "run not completed": ([("blocked", 101, RECORD)], {}, side),
            "Unit stamp": ([_completed(RECORD)], {"body": "- Unit: `types`\n"}, side),
            "malformed Unit stamp": ([_completed(RECORD)], {"body": "- Unit: Bad `Unit\r\n"}, side),
            "Retry of a branch": ([_completed(RECORD)], {"body": "- Seed branch: `fix/types`\n"}, side),
            "earlier pause handoff": ([("blocked", 101, None, f"workstream_paused: fix/types@{SHA}"), _completed(RECORD)],
                                      {}, side),
            "malformed Retry stamp": ([_completed(RECORD)], {"body": "- Mandatory findings: none yet\n"}, side),
        }
        with _home():
            _seed([DELIVERY, ("t_side", "[build] Check types", WS, "done", None)])
            _merged(5)
            client = _client()
            for name, (runs, card, units) in cases.items():
                with self.subTest(name):
                    _side(*runs, **card)
                    self._refused(client, units)
            with self.subTest("live side Card"):
                _side(_completed(RECORD), status="running")
                self._refused(client, ["card:t_side"], ["t_side"])
            with self.subTest("cancelled side Card"):
                _side(_completed(RECORD), status="cancelled")
                self._refused(client, ["card:t_side"])
            # Only the fixture's record made the difference: an interrupted first run and full revisions are fine.
            _side(("crashed", 100, None), _completed({**RECORD, "fix_commit": SHA, "verified_at": f"main {SHA}",
                                                     "checks_run": ["mypy"]}), body="Check the types.\n")
            _duplicate()
            _request("feature")  # The single landing would complete a quick request.
            self.assertNotEqual(_status(client)[0], "done")  # never closed automatically
            res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(res.status_code, 200, res.text)

    def test_a_change_named_only_in_text_neither_blocks_nor_counts(self) -> None:
        with _home():
            _seed([DELIVERY, ("t_side", "[build] Check types", WS, "done", None)])
            _merged(5)
            _duplicate()
            _side(_completed(RECORD), result=f"Opened {REPO}#9")
            res = _client().post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(res.status_code, 200, res.text)
            row, = _done(WS)
            self.assertEqual({u["key"]: u["state"] for u in row.data["units"]},
                             {"pr:acme/svc#5": "merged", "card:t_side": "unknown"})
            self.assertNotIn(f"{REPO}#9", json.dumps(row.data))

    def test_a_generated_retry_that_owes_a_correction_is_not_excused(self) -> None:
        with _home():
            _reviewed({"rule": "r", "kind": "code", "severity": "blocking", "issue": "i"})
            retry, header = _spawned(WS)
            self.assertIn("\n- Mandatory findings: `t_v#1`\n", header)
            _record_done(retry, corrections=[{"finding_ids": ["t_v#1"], "scope": "s", "proof": "p"}])
            self._refused(_client(), [f"card:{retry}"])
            with contextlib.closing(sqlite3.connect(_board())) as db, db:
                self.assertEqual(db.execute("UPDATE tasks SET body = '' WHERE id = ?", (retry,)).rowcount, 1)
            self._refused(_client(), [f"card:{retry}"])

    def test_a_later_generated_build_that_owes_nothing_is_excused(self) -> None:
        with _home():
            _reviewed()
            later, header = _spawned(WS)
            self.assertIn("\n- Mandatory findings: none\n", header)
            _record_done(later)
            res = _client().post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(len(_done(WS)), 1)

    def test_every_generated_header_line_is_delivery_work_or_known_neutral(self) -> None:
        """Each line real Builds are generated with, alone on the side Card: a new stamp must be classified here."""
        from tests import test_findings_ledger as ledger, test_retry_limit as limit

        with isolated_hermes_home() as home:
            ledger._register(home, max_retries=1)
            limit.at_limit(unit=None)
            from tests._repo_fixtures import record_board
            record_board(_board(), limit.WS, REPO)
            tools = limit._tools()
            assessed = limit._call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=limit.WS, title="Again",
                                        body="Fix")["retry_limit"]["assessment_task_id"]
            limit._complete(assessed, limit._full_fix(assessed))
            from factonio.verification.panel_parts.stamps import card_header_block
            started = limit._answer(assessed, "complete_fix")
            self.assertFalse(started["replayed"])
            retry = started["task_id"]
            header = card_header_block(limit._cards()[retry]["body"])
            from factonio.verification.review_correction import parse_mandatory_findings
            owed = parse_mandatory_findings(header)
            self.assertTrue(owed)
            _record_done(retry, corrections=[{"finding_ids": owed, "scope": "s", "proof": "p"}])
            _merged(7, limit.WS)
            self._refused(_client(), [f"card:{retry}"], workstream=limit.WS)
        with _home():
            _seed([DELIVERY, ("t_side", "[build] Check types", WS, "done", None)])
            _merged(5)
            header += _spawned("acme-svc-other", unit="types", base_branch="feat/parent", stack_parent_pr=4)[1]
            from factonio.verification.retry_assessment import stamped_delivery_work
            _duplicate()
            client, refused = _client(), set()
            for line in dict.fromkeys(line for line in header.split("\n") if line.startswith("- ")):
                body = f"## Factonio Build Card\n{line}\n"
                _side(_completed(RECORD), body=body)
                res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
                self.assertEqual(res.status_code, 200, res.text)  # later stamps cannot create a debt
                label = line[2:].partition(":")[0]
                if stamped_delivery_work(body):
                    refused.add(label)
                else:
                    self.assertIn(label, {"Repository", "Workstream", "Specification", "Default branch",
                                          "Publish policy", "Max retries"})
            self.assertEqual(refused, {"Unit", "Mandatory findings", "Target base branch", "Stack parent Change"})

    def test_a_shared_fallback_unit_is_not_excused(self) -> None:
        with _home():
            _seed([DELIVERY, ("t_side", "[build] Check types", WS, "done", RECORD),
                   ("t_next", "[build] Follow-up", WS, "done", {})])
            _merged(5)
            with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
                conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES ('t_side', 't_next')")
            # A link added on the board cannot transfer the follow-up's debt to a finished duplicate.
            self._refused(_client(), ["card:t_next"])

    def test_only_the_genuine_unsettled_unit_blocks_beside_a_duplicate(self) -> None:
        with _home():
            _seed([DELIVERY, ("t_side", "[build] Check types", WS, "done", RECORD),
                   ("t_local", "[build] Local", WS, "done", {"repo": REPO, "branch": "feat/x", "head_sha": SHA}),
                   ("t_prior", "[build] Prior", WS, "done", {"repo": REPO, "pr_number": 560})])
            _merged(5)
            # The record settles neither the local Build nor the prior Change it names.
            self._refused(_client(), ["pr:acme/svc#560", "local:feat/x"])

    def test_new_work_reopens_and_the_duplicate_is_never_a_merge(self) -> None:
        from factonio.orchestrator import spawn_build_card

        with _home():
            _seed([("t_plan", "[define] Plan", WS, "done", {"planned_units": 2}), DELIVERY,
                   ("t_side", "[build] Check types", WS, "done", RECORD)])
            _merged(5)
            from tests._repo_fixtures import definition, seed_plan
            seed_plan(WS, definition("a", "b"), repository=REPO, card="t_plan")
            client = _client()
            self.assertNotEqual(_status(client)[0], "done")  # one merge of two planned: no credit for the side Card
            res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(res.status_code, 200, res.text)
            row, = _done(WS)
            self.assertEqual({u["key"]: u["state"] for u in row.data["units"]},
                             {"pr:acme/svc#5": "merged", "card:t_side": "unknown"})
            self.assertEqual(_status(client), ("done", None))
            spawn_build_card(REPO, WS, "Late", "Late unit", unit="b", allow_closed_workstream=True)
            self.assertNotEqual(_status(client)[0], "done")


if __name__ == "__main__":
    unittest.main()
