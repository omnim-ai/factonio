"""Approval results report the committed grant (#579): a duplicate approval returns the persisted provenance and
writes nothing, explicit-null or v1-tagged-v2 store data is refused rather than trusted or silently rewritten, and
a missing checkout still projects every stored grant (unapproved)."""

import json
import unittest
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests._harness_fixtures import _git, harness_cli
from tests.test_harness_approval import _harness_repo, _register, _store_path
from tests.test_v2_repos_policy import API, SLUG, _home, _patch_entry, _registry, _write_registry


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


class TestMissingCheckoutKeepsGrants(unittest.TestCase):
    def test_absent_missing_or_file_checkout_still_lists_every_grant_unapproved_on_every_v2_route(self):
        from factonio.harness import approval as ha

        with _home() as (home, client, repo):
            first = ha.approve_harness(SLUG)
            manifest_path = repo / ".factonio" / "harness.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["hooks"].append({"name": "additional", "kind": "static_check", "command": "true"})
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            second = ha.approve_harness(SLUG)
            expected = sorted([first["digest"], second["digest"]])
            self.assertEqual(len(expected), 2)
            store = ha.approvals_store_path()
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
                        self.assertEqual(view["actions"], [])  # neither approve nor revoke without a checkout
                    self.assertEqual(store.read_bytes(), before)
                    if moved.exists():
                        moved.rename(repo)
                    _write_registry({**_registry(), SLUG: entry})


class TestVersionContainerConsistency(unittest.TestCase):
    def test_a_v1_store_holding_v2_grants_confers_no_trust_and_is_never_rewritten(self):
        from factonio.harness import approval as ha
        from factonio.harness import approve_harness, get_harness_approval_status

        with isolated_hermes_home() as home:
            repo = _harness_repo(home, home / "marks")
            _register(repo)
            approve_harness("acme/svc")
            store = _store_path(home)
            v2 = json.loads(store.read_text(encoding="utf-8"))
            grant = v2["approvals"]["repo:acme-svc"]["grants"][0]
            for label, approvals in {"grants": v2["approvals"], "grants beside a singleton": {
                    **v2["approvals"], "repo:zz-other": grant}}.items():
                with self.subTest(label=label):
                    store.write_text(json.dumps({"store_version": 1, "approvals": approvals}), encoding="utf-8")
                    before = store.read_bytes()
                    status = get_harness_approval_status("acme/svc")
                    self.assertEqual((status["approved"], status["approved_digests"]), (False, []))
                    self.assertEqual(ha.load_approval_snapshot(), {})
                    for revoke in (False, True):
                        with self.assertRaises(ValueError):
                            approve_harness("acme/svc", revoke=revoke)
                        self.assertEqual(store.read_bytes(), before)
            store.write_text(json.dumps({"store_version": 1, "approvals": {"repo:acme-svc": grant}}), encoding="utf-8")
            self.assertTrue(get_harness_approval_status("acme/svc")["approved"])  # legacy singleton still trusted
            self.assertEqual(approve_harness("acme/svc")["approval_change"], "unchanged")


if __name__ == "__main__":
    unittest.main()
