"""Which old work the switch names: everything that the old history does not show as finished.

A landing once took the whole Workstream off the list, with the plan, the design or the second Unit that still waited.
A finished name in the list costs the owner a line. A missing one costs him the work.
"""

from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing
from typing import Any

from tests._env import isolated_hermes_home
from tests._promise_world import World, _host
from tests.test_switch import SwitchCase
from tests.test_switch_safety import _unpack

Step = tuple[str, str, str, dict[str, Any]]  # decision, result, Card, evidence
PR, NEXT = {"change_id": 81}, {"change_id": 82}
# What can still wait beside a change, and how the owner reads it.
WAITS: dict[str, tuple[str, list[Step]]] = {
    "design": ("design", [("spawn_design", "spawned", "", {})]),
    "plan": ("plan", [("plan_decision", "recorded", "", {"choice": "hold"})]),
    "revision": ("revision", [("plan_decision", "recorded", "", {"choice": "request_changes"})]),
    "promise": ("promise_change", [("intervention_request", "recorded", "t_x", {"kind": "promise_change"})]),
    "pause": ("pause", [("pause_workstream", "paused", "", {})]),
    "other-pr": ("published", [("publish_change", "published", "", NEXT)]),
    "other-rejected": ("review_rejected", [("specialist_result", "reject", "", NEXT)]),
    "other-limit": ("retry_limit", [("spawn_assessment", "spawned", "", NEXT)]),
    "built": ("build", [("spawn_build", "spawned", "BUILT", {})]),
}
# These can be left over from the change that landed: the old versions often recorded no answer.
LEFTOVER: dict[str, tuple[str, list[Step]]] = {
    "question": ("worker_question", [("intervention_request", "recorded", "t_x", {})]),
    "blocked": ("blocked_card", [("intervention_request", "recorded", "t_x", {"kind": "blocker"})]),
    "rejected": ("review_rejected", [("verify_panel_consensus", "reject", "", {})]),
}
ENDS: dict[str, tuple[str, Step]] = {  # whose row it is ("" for the Workstream itself), and the row
    "landed": ("", ("land_change", "merged", "", PR)),
    "merged": ("", ("merge_pr", "merged", "", {"pr_number": 81})),
    "elsewhere": ("helper", ("land_change", "merged", "", PR)),
    "closed": ("", ("close_change", "abandoned", "", {**PR, "change_closed": True})),
}


class TestTheList(SwitchCase):
    def setUp(self) -> None:
        home = self.enterContext(isolated_hermes_home(fresh=True))
        self.w = World(home, "local/app", None)
        _unpack(home, "6-wait.zip")
        self.rows: list[tuple[str, ...]] = []

    def card(self, name: str, status: str = "done", **run: Any) -> str:
        def make(kb: Any, conn: Any) -> str:
            card = str(kb.create_task(conn, title="[define] Old work", tenant=name, assignee="factonio", body="- Repository: `local/app`\n"))
            with conn:
                conn.execute("UPDATE tasks SET status=? WHERE id=?", (status, card))
                conn.execute("INSERT INTO task_runs(task_id, status, started_at, metadata) VALUES (?, 'done', 1, ?)", (card, json.dumps(run)))
            return card
        return str(_host(make))

    def job(self, name: str, steps: list[tuple[str, Step]], planned: int | None = 2, status: str = "done", skill: str = "factonio:define") -> None:
        """One old Workstream with its first Card; every Workstream has change numbers of its own."""
        first = self.card(name, status, **({"planned_units": planned} if planned else {}))
        offset = 1000 * (len({r[1] for r in self.rows}) + 1)
        for owner, (kind, result, card, data) in [("", ("start_workstream", "spawned", first, {"skill": skill})), *steps]:
            if card == "BUILT":
                card = self.card(name, status, branch=f"{name}-second", head_sha="a" * 40)
            data = {k: v + offset if k in ("change_id", "pr_number") else v for k, v in data.items()}
            self.rows.append((f"d_{len(self.rows)}", owner or name, kind, result, card, json.dumps(data)))

    def switch(self) -> tuple[dict[str, set[str]], str]:
        with closing(sqlite3.connect(self.trail())) as db, db:
            db.executemany("INSERT INTO decisions(id, ts, workstream, repo_slug, decision, result, card_id, evidence_json) "
                           "VALUES (?, CURRENT_TIMESTAMP, ?, 'local-app', ?, ?, ?, ?)", self.rows)
        done = self.w.owner_types("ledger", "switch")
        self.assertEqual(done["exit"], 0, done)
        named: dict[str, set[str]] = {}
        for row in self.eras()[0]["waiting"]:
            named.setdefault(row["workstream"], set()).add(row["reason"])
        return named, done["screen"]

    def table(self, planned: int | None, **job: Any) -> tuple[dict[str, set[str]], dict[str, str]]:
        """Every kind that can wait, before and after every way in which a change can end."""
        published: tuple[str, Step] = ("", ("publish_change", "published", "", PR))
        want = {}
        for end, last in ENDS.items():
            for wait, (reason, rows) in {**WAITS, **LEFTOVER}.items():
                steps = [("", r) for r in rows]
                self.job(f"{wait}-then-{end}", [*steps, published, last], planned, **job)
                self.job(f"{end}-then-{wait}", [published, last, *steps], planned, **job)
                want[f"{wait}-then-{end}"] = want[f"{end}-then-{wait}"] = reason
            self.job(f"only-{end}", [published, last], planned, **job)
        return self.switch()[0], want

    def test_with_a_unit_left_every_kind_stays(self) -> None:
        named, want = self.table(2)
        for name, reason in want.items():
            with self.subTest(name):
                self.assertIn(reason, named.get(name, ()))
        for end in ENDS:
            self.assertEqual(named.get(f"only-{end}"), {"unfinished" if end == "closed" else "between_units"}, end)
        self.assertNotIn("helper", named, "to land the change of another Workstream is no work of one's own")

    def test_after_the_last_unit_only_its_own_leftovers_go(self) -> None:
        named, want = self.table(1)
        for name, reason in want.items():
            wait, _, end = name.partition("-then-")
            with self.subTest(name):
                if wait in LEFTOVER and end != "closed":
                    self.assertNotIn(name, named)
                else:
                    self.assertIn(reason, named.get(name, ()))
        self.assertEqual({e for e in ENDS if f"only-{e}" in named}, {"closed"})

    def test_an_unknown_plan_stays_while_the_old_version_showed_it(self) -> None:
        self.job("on-the-board", [("", ("publish_change", "published", "", PR)), ENDS["landed"]], None)
        self.job("put-away", [("", ("publish_change", "published", "", PR)), ENDS["landed"]], None, status="archived")
        self.job("quick", [("", ("publish_change", "published", "", PR)), ENDS["landed"]], None, skill="factonio:build")
        named, screen = self.switch()
        self.assertEqual({n: r for n, r in named.items() if n in ("on-the-board", "put-away", "quick")}, {"on-the-board": {"maybe_more"}})
        self.assertIn("on-the-board: A change landed. It is not recorded whether that was all.", screen)

    def test_a_second_build_without_a_commit_stays(self) -> None:
        for planned in (None, 1, 2):
            second = self.card(f"second-{planned}")
            self.job(f"second-{planned}", [("", ("publish_change", "published", "", PR)), ENDS["landed"],
                                           ("", ("spawn_build", "spawned", second, {}))], planned)
        named, _ = self.switch()
        for planned in (None, 1, 2):
            self.assertEqual(named.get(f"second-{planned}"), {"unfinished"}, planned)

    def test_a_revised_plan_counts_its_own_units(self) -> None:
        for name, units in (("more", {"planned_units": 3}), ("unsaid", {})):
            card = self.card(name, **units)
            self.job(name, [("", ("spawn_revision", "spawned", card, {})), ("", ("publish_change", "published", "", PR)), ENDS["landed"]], 1)
        named, _ = self.switch()
        self.assertEqual((named.get("more"), named.get("unsaid")), ({"between_units"}, {"maybe_more"}))

    def test_done_or_put_away_ends_everything(self) -> None:
        for kind, result in (("archive_workstream", "archived"), ("close_workstream", "done")):
            self.job(kind, [*(("", r) for _, rows in WAITS.values() for r in rows), ("", (kind, result, "", {}))])
        named, _ = self.switch()
        self.assertFalse(named.keys() & {"archive_workstream", "close_workstream"})

    def test_work_known_only_from_its_cards_is_named(self) -> None:
        self.card("only-a-card")
        self.card("only-an-archived-card", "archived")
        named, _ = self.switch()
        self.assertEqual(named.get("only-a-card"), {"unfinished"})
        self.assertNotIn("only-an-archived-card", named)

    def test_a_trail_of_version_0_4_is_read(self) -> None:
        """Until v0.4.2 the column was `tenant`."""
        self.job("from-0-4", [("", ("publish_change", "published", "", PR))])
        with closing(sqlite3.connect(self.trail())) as db, db:
            db.executemany("INSERT INTO decisions(id, ts, workstream, repo_slug, decision, result, card_id, evidence_json) "
                           "VALUES (?, CURRENT_TIMESTAMP, ?, 'local-app', ?, ?, ?, ?)", self.rows)
            for (view,) in db.execute("SELECT name FROM sqlite_master WHERE type IN ('view', 'trigger')").fetchall():
                db.execute(f'DROP VIEW IF EXISTS "{view}"')
            db.execute("ALTER TABLE decisions RENAME COLUMN workstream TO tenant")
        done = self.w.owner_types("ledger", "switch")
        self.assertEqual(done["exit"], 0, done)
        self.assertNotIn("damaged", done["screen"])
        self.assertIn("from-0-4 PR #", done["screen"])


if __name__ == "__main__":
    unittest.main()
