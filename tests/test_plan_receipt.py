"""A failed status refresh cannot take back the owner's plan receipt."""

from __future__ import annotations

import sqlite3
import unittest
from typing import Any
from unittest import mock

from tests import test_plan_review as pr

from factonio.foundation.shared_reads import StoreChangedError
from factonio.trail import store


class TestPlanReceipt(unittest.TestCase):
    def test_approval_survives_a_changed_trail_during_refresh(self) -> None:
        with pr._owner() as fx:
            fx.defined()
            fx.policy("ask")
            read = store.workstream_rows_on_conn
            observed: list[str] = []

            def changed(conn: sqlite3.Connection, workstream: str, decisions: tuple[str, ...]) -> list[dict[str, Any]]:
                rows = read(conn, workstream, decisions)
                # Fail only the fresh read that sees the actual committed decision, never the append transaction.
                if workstream == pr.WS and not conn.in_transaction:
                    committed = [row["id"] for row in rows if row["decision"] == "plan_decision"]
                    if committed:
                        observed.extend(committed)
                        raise StoreChangedError("trail changed during an immutable read")
                return rows

            with mock.patch.object(store, "workstream_rows_on_conn", changed):
                answer = fx.choose("approve")  # plan review acme/svc ... --choice approve --json
            ids = [row["id"] for row in fx.decisions()]
            self.assertEqual(len(ids), 1)
            self.assertEqual(set(observed), set(ids), "must have reached the post-commit read")
            self.assertEqual(fx.status()["state"], "approved")
            self.assertEqual(answer.get("decision_id"), ids[0], "committed approval lost its receipt")
            self.assertTrue(answer["ok"])
            self.assertIs(answer.get("recorded"), True)
            self.assertIs(answer.get("refreshed"), False)
            self.assertNotIn("state", answer)
            self.assertNotIn("version", answer)
            self.assertIn("plan status", answer.get("next_step", ""))


if __name__ == "__main__":
    unittest.main()
