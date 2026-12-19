"""Approval results report the committed grant (#579): a duplicate approval returns the persisted provenance and
writes nothing, and explicit-null store data is refused rather than read as absent and silently rewritten."""

import json
import unittest
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests._harness_fixtures import _git, harness_cli
from tests.test_harness_approval import _harness_repo, _register, _store_path
from tests.test_v2_repos_policy import API, SLUG, _home


def _clock(stamp: str) -> Any:
    from factonio.harness import approval as ha

    return mock.patch.object(ha, "_now_iso", return_value=stamp)


class TestDuplicateApprovalProvenance(unittest.TestCase):
    def test_duplicate_live_and_pinned_approvals_return_the_persisted_approved_at_everywhere(self):
        from factonio.harness import approval as ha

        with _home() as (_, client, repo):
            head = _git(repo, "rev-parse", "HEAD")
            run = harness_cli()
            store = ha.approvals_store_path()
            url = f"{API}/v2/repos/{SLUG}/harness"

            def cli(*args: str) -> dict:
                code, out, err = run("harness", "approve", "acme-svc", *args, "--json")
                self.assertEqual(code, 0, out + err)
                return json.loads(out)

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
                dup_cli, dup_core = cli(), ha.approve_harness("acme-svc")
            for dup in (dup_cli, dup_core):
                self.assertEqual((dup["approval_change"], dup["approved_at"]), ("unchanged", "2026-01-01T00:00:00Z"))
            self.assertEqual(store.read_bytes(), before)
            self.assertEqual(client.get(url).json()["approved_at"], "2026-01-01T00:00:00Z")

            with _clock("2026-03-01T00:00:00Z"):
                pinned = cli("--ref", head)
            self.assertEqual((pinned["approval_change"], pinned["approved_at"]), ("extended", "2026-03-01T00:00:00Z"))
            stored = json.loads(store.read_text(encoding="utf-8"))["approvals"]["repo:acme-svc"]["grants"]
            self.assertEqual([(g["commit"], g["approved_at"]) for g in stored],
                             [(None, "2026-01-01T00:00:00Z"), (head, "2026-03-01T00:00:00Z")])
            before = store.read_bytes()
            with _clock("2026-04-01T00:00:00Z"):
                dup_pin = cli("--ref", head)
                dup_post = post()
                dup_live = ha.approve_harness("acme-svc")
            self.assertEqual(store.read_bytes(), before)
            current = client.get(url).json()["approved_at"]
            self.assertEqual(current, "2026-03-01T00:00:00Z")
            for dup in (dup_pin, dup_post, dup_live):
                self.assertEqual((dup["approval_change"], dup["approved_at"]), ("unchanged", current))


class TestExplicitNullStoreData(unittest.TestCase):
    def test_explicit_null_version_or_entry_is_refused_byte_identical_while_absent_keys_read_as_empty(self):
        from factonio.harness import approve_harness, get_harness_approval_status

        with isolated_hermes_home() as home:
            repo = _harness_repo(home, home / "marks")
            _register(repo)
            store = _store_path(home)
            store.parent.mkdir(parents=True, exist_ok=True)
            cases: dict[str, dict[str, Any]] = {
                "null store_version": {"store_version": None, "approvals": {}},
                "null approval entry": {"store_version": 2, "approvals": {"repo:acme-svc": None}},
                "null approvals": {"store_version": 2, "approvals": None},
            }
            for label, doc in cases.items():
                with self.subTest(label=label):
                    store.write_text(json.dumps(doc), encoding="utf-8")
                    before = store.read_bytes()
                    status = get_harness_approval_status("acme/svc")
                    self.assertEqual((status["approved"], status["approved_digests"]), (False, []))
                    for revoke in (False, True):
                        with self.assertRaises(ValueError):
                            approve_harness("acme/svc", revoke=revoke)
                        self.assertEqual(store.read_bytes(), before)
            for label, absent in {"no store_version": {"approvals": {}}, "no key": {"store_version": 2,
                                                                                    "approvals": {}}}.items():
                with self.subTest(label=label):
                    store.write_text(json.dumps(absent), encoding="utf-8")
                    self.assertEqual(approve_harness("acme/svc")["approval_change"], "added")
            store.unlink()
            self.assertEqual(approve_harness("acme/svc")["approval_change"], "added")


if __name__ == "__main__":
    unittest.main()
