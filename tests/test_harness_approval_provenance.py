"""Duplicate decisions keep their provenance and missing checkouts show all grants, unapproved."""

import json
import unittest
from typing import Any
from unittest import mock

from tests._harness_fixtures import _git, approve_cli_json, approve_harness
from tests.test_v2_repos_policy import API, SLUG, _home, _patch_entry, _registry, _write_registry


def _clock(stamp: str) -> Any:
    from factonio.harness import approval as ha

    return mock.patch.object(ha, "approval_time", return_value=stamp)


class TestDuplicateApprovalProvenance(unittest.TestCase):
    def test_duplicate_live_and_pinned_approvals_return_the_persisted_approved_at_everywhere(self):
        from factonio import ledger
        from factonio.harness import approval as ha

        with _home() as (_, client, repo):
            head = _git(repo, "rev-parse", "HEAD")
            store = ledger.ledger_path()
            url = f"{API}/v2/repos/{SLUG}/harness"

            def cli(*args: str) -> dict:
                return approve_cli_json(self, "acme-svc", *args)

            [action] = [a for a in client.get(url).json()["actions"] if a["kind"] == "approve_harness"]

            def post() -> dict:
                res = client.post(API + action["endpoint"], json={**action["pins"], "confirmed": True})
                self.assertEqual(res.status_code, 200, res.text)
                return res.json()

            with _clock("2026-01-01T00:00:00Z"):
                first = cli()
            self.assertEqual((first["approval_change"], first["approved_at"]), ("added", "2026-01-01T00:00:00Z"))
            before = store.read_bytes()
            with _clock("2026-02-01T00:00:00Z"):
                dup_cli, dup_core = cli(), approve_harness("acme-svc")
            for dup in (dup_cli, dup_core):
                self.assertEqual((dup["approval_change"], dup["approved_at"]), ("unchanged", "2026-01-01T00:00:00Z"))
            self.assertEqual(store.read_bytes(), before)
            self.assertEqual(client.get(url).json()["approved_at"], "2026-01-01T00:00:00Z")

            with _clock("2026-03-01T00:00:00Z"):
                pinned = cli("--ref", head)
            self.assertEqual((pinned["approval_change"], pinned["approved_at"]), ("extended", "2026-03-01T00:00:00Z"))
            stored = ha.load_approval_grants("repo:acme-svc")
            self.assertEqual([(g["commit"], g["approved_at"]) for g in stored],
                             [(None, "2026-01-01T00:00:00Z"), (head, "2026-03-01T00:00:00Z")])
            before = store.read_bytes()
            with _clock("2026-04-01T00:00:00Z"):
                dup_pin = cli("--ref", head)
                dup_post = post()
                dup_live = approve_harness("acme-svc")
            self.assertEqual(store.read_bytes(), before)
            current = client.get(url).json()["approved_at"]
            self.assertEqual(current, "2026-03-01T00:00:00Z")
            for dup in (dup_pin, dup_post, dup_live):
                self.assertEqual((dup["approval_change"], dup["approved_at"]), ("unchanged", current))


class TestMissingCheckoutKeepsGrants(unittest.TestCase):
    def test_absent_missing_or_file_checkout_still_lists_every_grant_unapproved_on_every_v2_route(self):
        from factonio import ledger

        with _home() as (home, client, repo):
            first = approve_harness(SLUG)
            manifest_path = repo / ".factonio" / "harness.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["hooks"].append({"name": "additional", "kind": "static_check", "command": "true"})
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            second = approve_harness(SLUG)
            expected = sorted([first["digest"], second["digest"]])
            self.assertEqual(len(expected), 2)
            store = ledger.ledger_path()
            before = store.read_bytes()
            entry = _registry()[SLUG]
            moved = repo.with_name("offline")
            not_a_dir = home / "svc-file"
            not_a_dir.write_text("x", encoding="utf-8")

            def no_path() -> None:
                entries = _registry()
                entries[SLUG].pop("path")
                _write_registry(entries)

            variants = {"absent path": no_path, "missing directory": lambda: repo.rename(moved),
                        "non-directory": lambda: _patch_entry(path=str(not_a_dir))}
            for label, make_unavailable in variants.items():
                with self.subTest(label=label):
                    make_unavailable()
                    listing = client.get(f"{API}/v2/repos").json()["repos"]
                    views = [next(r["harness"] for r in listing if r["slug"] == SLUG),
                             client.get(f"{API}/v2/repos/{SLUG}").json()["harness"],
                             client.get(f"{API}/v2/repos/{SLUG}/harness").json()]
                    for view in views:
                        self.assertEqual(view, views[-1])
                        self.assertEqual((view["approved"], view["live_digest"], view["approved_digests"]),
                                         (False, None, expected))
                        self.assertIn("checkout is missing", view["reason"])
                        self.assertEqual((view["approved_digest"], view["approved_at"]),
                                         (second["digest"], second["approved_at"]))
                        self.assertEqual(view["actions"], [])
                    self.assertEqual(store.read_bytes(), before)
                    if moved.exists():
                        moved.rename(repo)
                    _write_registry({**_registry(), SLUG: entry})


if __name__ == "__main__":
    unittest.main()
