"""Manual Done with an already-fixed side Card (issue #611)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import unittest
from typing import Any, Optional

from tests.test_orchestrator_unit_guards import _board
from tests.test_workstream_done import API, REPO, WS, _client, _home, _merged, _rows, _seed, _status

RECORD: dict[str, Any] = {
    "duplicate_of": "https://github.com/acme/svc/pull/560", "fix_commit": "32859f64",
    "verified_at": "origin/main 78afce81", "changed_files": [], "pr_opened": False,
}
DELIVERY = ("t_delivery", "[build] Delivery", WS, "done", {"repo": REPO, "pr_number": 5})
SHA = "c" * 40
Run = tuple[str, Optional[int], Any]  # outcome, ended_at, metadata


def _without(key: str) -> dict[str, Any]:
    return {k: v for k, v in RECORD.items() if k != key}


def _side(*runs: Run, status: str = "done", body: str = "", result: Optional[str] = None) -> None:
    """Replace the side Card's runs (oldest first), status and text."""
    with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
        conn.execute("UPDATE tasks SET status = ?, body = ?, result = ? WHERE id = 't_side'", (status, body, result))
        conn.execute("DELETE FROM task_runs WHERE task_id = 't_side'")
        conn.executemany(
            "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, summary, metadata) "
            "VALUES ('t_side', 'factonio', 'completed', 100, ?, ?, 'Duplicate of #560, already fixed; no PR.', ?)",
            [(ended, outcome, meta if isinstance(meta, str) else json.dumps(meta)) for outcome, ended, meta in runs])


def _completed(meta: Any) -> Run:
    return "completed", 101, meta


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
            row, = _rows("close_workstream", WS)
            self.assertEqual(row["evidence"]["card_ids"], ["t_delivery", "t_side"])

    def _refused(self, client: Any, units: list[str], live: Optional[list[str]] = None) -> None:
        res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
        self.assertEqual(res.status_code, 409, res.text)
        detail = res.json()["detail"]
        self.assertEqual((detail["open_unit_keys"], detail["live_card_ids"]), (units, live or []))
        self.assertEqual(_rows("close_workstream", WS), [])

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
            "lost Change": ({**RECORD, "repo": REPO, "pr_number": 9}, ["pr:acme/svc#9"]),
            "unpublished branch": ({**RECORD, "branch": "fix/types", "head_sha": SHA}, ["local:fix/types"]),
        }
        cases: dict[str, tuple[list[Run], dict[str, Any], list[str]]] = {
            **{name: ([_completed(meta)], {}, units) for name, (meta, units) in metas.items()},
            "no run": ([], {}, side),
            "record then an unproven run": ([_completed(RECORD), _completed({})], {}, side),
            "unproven completion then record": ([_completed({}), _completed(RECORD)], {}, side),
            "earlier branch handoff": ([("blocked", 101, {"branch": "fix/types"}), _completed(RECORD)], {}, side),
            "earlier opened PR": ([("crashed", 101, {"pr_opened": True}), _completed(RECORD)], {}, side),
            "earlier Change": ([("blocked", 101, {"repo": REPO, "pr_number": 9}), _completed(RECORD)], {},
                               ["pr:acme/svc#9"]),
            "run still open": ([("completed", None, RECORD)], {}, side),
            "earlier run still open": ([("crashed", None, {}), _completed(RECORD)], {}, side),
            "run not completed": ([("blocked", 101, RECORD)], {}, side),
            "Unit stamp": ([_completed(RECORD)], {"body": "- Unit: `types`\n"}, side),
            "malformed Unit stamp": ([_completed(RECORD)], {"body": "- Unit: Bad `Unit\r\n"}, side),
            "Retry of a branch": ([_completed(RECORD)], {"body": "- Seed branch: `fix/types`\n"}, side),
            "text names a Change": ([_completed(RECORD)], {"result": f"Opened {REPO}#9"}, ["pr:acme/svc#9"]),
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
            self.assertNotEqual(_status(client)[0], "done")  # never closed automatically
            res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(res.status_code, 200, res.text)

    def test_a_shared_fallback_unit_is_not_excused(self) -> None:
        with _home():
            _seed([DELIVERY, ("t_side", "[build] Check types", WS, "done", RECORD),
                   ("t_next", "[build] Follow-up", WS, "done", {})])
            _merged(5)
            with contextlib.closing(sqlite3.connect(_board())) as conn, conn:
                conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES ('t_side', 't_next')")
            self._refused(_client(), ["card:t_side"])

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
            client = _client()
            self.assertNotEqual(_status(client)[0], "done")  # one merge of two planned: no credit for the side Card
            res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(res.status_code, 200, res.text)
            row, = _rows("close_workstream", WS)
            self.assertEqual({u["key"]: u["state"] for u in row["evidence"]["units"]},
                             {"pr:acme/svc#5": "merged", "card:t_side": "unknown"})
            self.assertEqual(_status(client), ("done", None))
            spawn_build_card(REPO, WS, "Late", "Late unit", allow_closed_workstream=True)
            self.assertNotEqual(_status(client)[0], "done")


if __name__ == "__main__":
    unittest.main()
