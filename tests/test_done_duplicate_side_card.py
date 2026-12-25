"""Manual Done with an already-fixed side Card (issue #611)."""

from __future__ import annotations

import unittest

from tests.test_workstream_done import API, REPO, WS, _client, _home, _merged, _rows, _seed, _status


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


if __name__ == "__main__":
    unittest.main()
