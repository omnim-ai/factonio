"""Approving a committed PR harness must not disable the registered checkout's hooks."""

import json
import unittest

from tests._env import isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _make_repo, harness_cli


class TestApprovalCoexistence(unittest.TestCase):
    def test_ref_approval_keeps_checkout_runnable(self):
        from factonio.harness import bootstrap_verify_harness
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            hooks = [{"name": "arch", "kind": "architecture", "command": "true"}]
            self.assertTrue(bootstrap_verify_harness(str(repo), hooks=hooks)["written"])
            main = _commit_all(repo, "main harness")
            path = repo / ".factonio" / "harness.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["hooks"].append({"name": "extra", "kind": "static_check", "command": "echo extra"})
            path.write_text(json.dumps(manifest), encoding="utf-8")
            pr = _commit_all(repo, "PR adds a check")
            _git(repo, "checkout", "-q", "--detach", main)
            add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False)
            run = harness_cli()

            def approve(*args):
                code, out, err = run("harness", "approve", "acme-svc", *args, "--json")
                self.assertEqual(code, 0, out + err)
                result = json.loads(out)
                self.assertTrue(result["approved"])
                return result

            checkout = approve()
            check = ("harness", "check", "acme-svc", "--run-hooks", "--json")
            code, out, err = run(*check)
            self.assertEqual(code, 0, out + err)
            self.assertTrue(json.loads(out)["hook_results"])
            change = approve("--ref", pr)
            self.assertEqual(change["commit"], pr)
            self.assertNotEqual(change["digest"], checkout["digest"])
            self.assertEqual(_git(repo, "rev-parse", "HEAD"), main)
            code, out, err = run(*check)
            self.assertEqual(code, 0, f"PR approval displaced main: {json.loads(out)['errors']} {err}")
            self.assertTrue(json.loads(out)["hook_results"])


# --- multi-digest use cases (#579) -------------------------------------------------------------------------------

import shlex  # noqa: E402
import threading  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402
from unittest import mock  # noqa: E402

from tests._harness_fixtures import _write  # noqa: E402
from tests.test_harness_approval import _harness_repo, _markers, _register, _store_path  # noqa: E402


def _with_hooks(repo: Path, hooks: list[dict[str, Any]], msg: str) -> str:
    """Commit ``hooks`` as the harness's hook list; returns the commit."""
    path = repo / ".factonio" / "harness.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["hooks"] = hooks
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return _commit_all(repo, msg)


def _two_snapshots(home: Path, marks: Path) -> tuple[Path, str, str, list[dict[str, Any]]]:
    """``(repo, main, pr, main hooks)``: main runs the ``hook`` marker, the PR adds an ``extra`` hook dropping
    ``prhook``; the checkout stays detached at main."""
    repo = _harness_repo(home, marks)
    main = _git(repo, "rev-parse", "HEAD")
    hooks = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))["hooks"]
    extra = {"name": "extra", "kind": "static_check", "command": f"touch {shlex.quote(str(marks / 'prhook'))}"}
    pr = _with_hooks(repo, [*hooks, extra], "PR adds a check")
    _git(repo, "checkout", "-q", "--detach", main)
    _register(repo)
    return repo, main, pr, hooks


def _clear(marks: Path) -> None:
    for marker in marks.iterdir():
        marker.unlink()


class TestMultiDigestMechanical(unittest.TestCase):
    """Mechanical Verification runs on any approved digest, in either grant order, and nothing else runs."""

    def _verify(self, head: str, base: str) -> dict[str, Any]:
        from factonio.harness import run_mechanical_verify_local

        return run_mechanical_verify_local("acme/svc", head_sha=head, base_ref=base)

    def _assert_runs(self, marks: Path, head: str, base: str, expected: list[str]) -> None:
        _clear(marks)
        res = self._verify(head, base)
        self.assertEqual(res["mechanical_checks"]["status"], "pass", res["public_errors"])
        self.assertEqual(_markers(marks), expected)

    def _assert_refused(self, marks: Path, head: str, base: str) -> None:
        _clear(marks)
        res = self._verify(head, base)
        self.assertEqual(res["mechanical_checks"]["status"], "fail")
        self.assertIn("not approved by the owner", res["public_errors"][0])
        self.assertEqual(_markers(marks), [])

    def test_multi_digest_mechanical_either_grant_order_runs_both_and_nothing_else(self):
        from tests._harness_fixtures import approve_harness

        for order in ("main-first", "pr-first"):
            with self.subTest(order=order), isolated_hermes_home() as home:
                marks = home / "m"
                repo, main, pr, hooks = _two_snapshots(home, marks)
                extra = json.loads(_git(repo, "show", f"{pr}:.factonio/harness.json"))["hooks"][-1]
                mixed = _with_hooks(repo, [extra, *hooks], "same commands, another order")
                _git(repo, "checkout", "-q", "--detach", main)
                refs = [None, pr] if order == "main-first" else [pr, None]
                results = [approve_harness("acme/svc", ref=ref) for ref in refs]
                self.assertEqual([r["approval_change"] for r in results], ["added", "added"])
                self.assertEqual(results[1]["previous_digest"], results[0]["digest"])
                self.assertEqual(results[1]["approved_digests"], sorted(r["digest"] for r in results))
                self.assertEqual(_git(repo, "rev-parse", "HEAD"), main)
                self._assert_runs(marks, main, main, ["doctor", "hook", "probe"])
                self._assert_runs(marks, pr, main, ["doctor", "hook", "prhook", "probe"])
                self._assert_refused(marks, mixed, main)  # every command is in some grant: still unapproved
                other = home / "foreign"  # the mixed digest granted under another key confers nothing here
                _git(home, "clone", "-q", str(repo), str(other))
                _git(other, "checkout", "-q", "--detach", mixed)
                self.assertEqual(approve_harness(str(other))["approval_key"], f"path:{other.resolve()}")
                self._assert_refused(marks, mixed, main)
                revoked = approve_harness("acme/svc", revoke=True)
                self.assertEqual((revoked["approval_change"], revoked["revoked_digests"], revoked["approved_digests"]),
                                 ("revoked", results[1]["approved_digests"], []))
                self._assert_refused(marks, main, main)
                self._assert_refused(marks, pr, main)

    def test_multi_digest_mechanical_unapproved_gap_waiver_is_refused_before_execution(self):
        from tests._harness_fixtures import approve_harness

        run = harness_cli()
        with isolated_hermes_home() as home:
            marks = home / "m"
            repo, main, pr, _ = _two_snapshots(home, marks)
            approve_harness("acme/svc")
            approve_harness("acme/svc", ref=pr)
            path = repo / ".factonio" / "harness.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            waiver = {"gap": "mutation", "reason": "no mutation tool yet", "paths": ["svc/**"]}
            path.write_text(json.dumps({**manifest, "gap_waivers": [waiver]}), encoding="utf-8")
            _commit_all(repo, "waiver")  # committed: no gate loosening vs HEAD, so only the approval gate refuses
            code, out, _ = run("harness", "check", "acme-svc", "--run-doctor", "--run-hooks", "--json")
            payload = json.loads(out)
            self.assertEqual((code, payload["hook_results"]), (1, None))
            self.assertTrue(any("not approved by the owner" in e for e in payload["errors"]), payload["errors"])
            self.assertEqual(_markers(marks), [])

    def test_multi_digest_mechanical_a_moved_ref_grants_nothing_new_and_same_digest_commits_extend(self):
        from tests._harness_fixtures import approve_harness

        with isolated_hermes_home() as home:
            marks = home / "m"
            repo, main, pr, hooks = _two_snapshots(home, marks)
            _git(repo, "branch", "feature", pr)
            first = approve_harness("acme/svc", ref="feature")
            self.assertEqual((first["approval_change"], first["commit"]), ("added", pr))
            _git(repo, "checkout", "-q", "feature")
            moved = _with_hooks(repo, [*hooks, {"name": "x", "kind": "static_check", "command": "true"}], "moved")
            _write(repo, "svc/code.py", "x = 1\n")
            _git(repo, "checkout", "-q", "--detach", pr)
            _write(repo, "svc/code.py", "x = 2\n")
            same = _commit_all(repo, "code only: the PR digest is unchanged")
            _git(repo, "checkout", "-q", "--detach", main)
            self._assert_refused(marks, moved, main)  # the moved ref's new digest needs its own grant
            self._assert_runs(marks, pr, main, ["doctor", "hook", "prhook", "probe"])
            self._assert_runs(marks, same, main, ["doctor", "hook", "prhook", "probe"])  # digest-based reuse
            extended = approve_harness("acme/svc", ref=same)
            self.assertEqual((extended["approval_change"], extended["approved_digests"], extended["previous_digest"]),
                             ("extended", [first["digest"]], first["digest"]))
            self.assertEqual(approve_harness("acme/svc", ref=same)["approval_change"], "unchanged")
            _git(repo, "checkout", "-q", "--detach", pr)
            self.assertEqual(approve_harness("acme/svc")["approval_change"], "unchanged")  # live pins nothing new
            from factonio.harness.approval import load_approval_grants
            grants = load_approval_grants("repo:acme-svc")
            self.assertEqual([(g["digest"], g["commit"]) for g in grants], [(first["digest"], pr), (first["digest"], same)])


def _store_files(store: Path) -> list[str]:
    return sorted(p.name for p in store.parent.glob("ledger.db*"))


class TestMultiDigestLedger(unittest.TestCase):
    """Reads never write, corrupt grants confer no trust and a failed write loses nothing."""

    def _check(self, marks: Path) -> tuple[int, list[str]]:
        _clear(marks)
        code, out, _ = harness_cli()("harness", "check", "acme-svc", "--run-hooks", "--json")
        return code, _markers(marks)

    def test_multi_digest_singleton_reads_unchanged_then_coexists_and_revokes_together(self):
        from tests._harness_fixtures import approve_harness
        from factonio.harness import get_harness_approval_status, require_harness_approved
        from factonio.harness.approval import load_approval_snapshot
        from factonio import ledger

        with isolated_hermes_home() as home:
            marks = home / "m"
            repo, main, pr, _ = _two_snapshots(home, marks)
            approve_harness("acme/svc", ref=pr, actor="human")
            event = ledger.read("repo:acme-svc")[0]
            ledger.append("repo:elsewhere", lambda _: [ledger.New(event.type, event.actor, event.data)])
            approve_harness("acme/svc", revoke=True)
            approve_harness("acme/svc")
            legacy, foreign = (load_approval_snapshot()[k][0] for k in ("repo:acme-svc", "repo:elsewhere"))
            store = _store_path(home)
            before = store.read_bytes()
            status = get_harness_approval_status("acme/svc")
            self.assertEqual((status["approved"], status["approved_digests"], status["approved_at"]),
                             (True, [legacy["digest"]], legacy["approved_at"]))
            self.assertEqual(self._check(marks), (0, ["hook"]))
            self.assertEqual((store.read_bytes(), _store_files(store)), (before, ["ledger.db"]))
            added = approve_harness("acme/svc", ref=pr)
            self.assertEqual((added["approval_change"], added["previous_digest"], added["approved_digests"]),
                             ("added", legacy["digest"], sorted([legacy["digest"], foreign["digest"]])))
            doc = load_approval_snapshot()
            self.assertEqual(doc["repo:acme-svc"][0], legacy)
            self.assertEqual(doc["repo:elsewhere"], [foreign])
            self.assertEqual(self._check(marks), (0, ["hook"]))
            pr_snapshot = json.loads(_git(repo, "show", f"{pr}:.factonio/harness.json")), None
            self.assertTrue(require_harness_approved(repo, approval_key="repo:acme-svc", snapshot=pr_snapshot)["approved"])
            revoked = approve_harness("acme/svc", revoke=True)
            self.assertEqual((revoked["approval_change"], revoked["revoked_digests"], revoked["previous_digest"]),
                             ("revoked", added["approved_digests"], foreign["digest"]))
            self.assertEqual(self._check(marks), (1, []))
            self.assertFalse(require_harness_approved(repo, approval_key="repo:acme-svc", snapshot=pr_snapshot)["approved"])
            self.assertEqual(load_approval_snapshot(), {"repo:elsewhere": [foreign]})
            after = store.read_bytes()
            again = approve_harness("acme/svc", revoke=True)
            self.assertEqual((again["approval_change"], again["revoked_digests"], store.read_bytes()),
                             ("unchanged", [], after))

    def test_multi_digest_corrupt_grants_confer_no_trust_and_are_never_overwritten(self):
        from tests._harness_fixtures import approve_harness
        from factonio.harness import get_harness_approval_status
        from factonio import ledger

        with isolated_hermes_home() as home:
            marks = home / "m"
            _, _, pr, _ = _two_snapshots(home, marks)
            approve_harness("acme/svc")
            stream = "repo:acme-svc"
            data = ledger.read(stream)[0].data
            good = data["grant"]
            store = _store_path(home)
            original = store.read_bytes()
            for label, bad in {"digest": {**good, "digest": "0" * 64}, "commands": {**good, "commands": {}},
                               "empty": {}, "not a grant": [good], "null": None,
                               "non-text commit": {**good, "commit": 123}, "non-text actor": {**good, "actor": 7}}.items():
                with self.subTest(label=label):
                    store.write_bytes(original)
                    ledger.append(stream, lambda _, bad=bad: [ledger.New("decision.made", "owner", {**data, "grant": bad})])
                    before = store.read_bytes()
                    with self.assertRaises(ledger.LedgerUnavailable):
                        get_harness_approval_status("acme/svc")
                    self.assertEqual(self._check(marks), (1, []))
                    for kwargs in ({}, {"ref": pr}, {"revoke": True}):
                        with self.assertRaises(ledger.LedgerUnavailable):
                            approve_harness("acme/svc", **kwargs)
                        self.assertEqual(store.read_bytes(), before)
            store.write_bytes(original)
            ledger.append(stream, lambda _: [ledger.New("decision.made", "owner", data)])  # the same approval again is one approval
            self.assertEqual(len(get_harness_approval_status("acme/svc")["approved_digests"]), 1)
            ledger.append("repo:zz-other", lambda _: [ledger.New("decision.made", "owner", {**data, "grant": None})])
            before_other = ledger.read("repo:zz-other")
            self.assertEqual(approve_harness("acme/svc", ref=pr)["approval_change"], "added")
            self.assertEqual(ledger.read("repo:zz-other"), before_other)
            self.assertEqual(self._check(marks), (0, ["hook"]))

    def test_multi_digest_legacy_concurrent_grants_all_land_in_grant_order(self):
        from tests._harness_fixtures import approve_harness
        from factonio.harness import approval as ha

        with isolated_hermes_home() as home:
            marks = home / "m"
            repo, main, _, hooks = _two_snapshots(home, marks)
            commits = [_with_hooks(repo, [*hooks, {"name": f"n{i}", "kind": "static_check", "command": f"echo {i}"}],
                                   f"variant {i}") for i in range(4)]
            _git(repo, "checkout", "-q", "--detach", main)
            results: list[dict[str, Any]] = []
            threads = [threading.Thread(target=lambda c=c: results.append(approve_harness("acme/svc", ref=c, actor="human")))
                       for c in commits]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            digests = sorted(r["digest"] for r in results)
            self.assertEqual(len(set(digests)), 4)
            self.assertEqual(approve_harness("acme/svc", ref=commits[0])["approved_digests"], digests)
            approve_harness("acme/svc", revoke=True)
            with mock.patch.object(ha, "approval_time", return_value="2026-01-01T00:00:00Z"):  # equal timestamps
                a = approve_harness("acme/svc", ref=commits[0])
                b = approve_harness("acme/svc", ref=commits[1])
                again = approve_harness("acme/svc", ref=commits[0])
            self.assertEqual((b["previous_digest"], again["approval_change"], again["previous_digest"]),
                             (a["digest"], "unchanged", b["digest"]))
            self.assertEqual(approve_harness("acme/svc", revoke=True)["previous_digest"], b["digest"])

    def test_multi_digest_legacy_a_failed_write_leaves_prior_grants_intact(self):
        from tests._harness_fixtures import approve_harness
        from factonio.harness import get_harness_approval_status
        from factonio import ledger
        import sqlite3

        with isolated_hermes_home() as home:
            marks = home / "m"
            _, _, pr, _ = _two_snapshots(home, marks)
            first = approve_harness("acme/svc")
            store = _store_path(home)
            before = store.read_bytes()
            with mock.patch("factonio.ledger.store._insert", side_effect=sqlite3.OperationalError("disk full")), self.assertRaises(ledger.LedgerUnavailable):
                approve_harness("acme/svc", ref=pr)
            self.assertEqual(store.read_bytes(), before)
            self.assertEqual(_store_files(store), ["ledger.db"])
            status = get_harness_approval_status("acme/svc")
            self.assertEqual((status["approved"], status["approved_digests"]), (True, [first["digest"]]))


class TestMultiDigestCli(unittest.TestCase):
    """CLI text and JSON name the change: added, extended, unchanged and revoked, with full digests."""

    def test_multi_digest_cli_text_and_json_outcomes(self):
        run = harness_cli()
        with isolated_hermes_home() as home:
            marks = home / "m"
            repo, main, pr, _ = _two_snapshots(home, marks)
            code, out, _ = run("harness", "approve", "acme-svc", "--json")
            first = json.loads(out)
            self.assertEqual((code, first["approval_change"], first["approved_digests"], first["revoked_digests"],
                              first["previous_digest"], first["approved_digest"]),
                             (0, "added", [first["digest"]], [], None, first["digest"]))
            code, out, _ = run("harness", "approve", "acme-svc", "--ref", pr)
            pr_digest = json.loads(run("harness", "approve", "acme-svc", "--ref", pr, "--json")[1])["digest"]
            self.assertEqual(code, 0, out)
            self.assertIn(f"APPROVED: acme/svc commands at {pr[:12]} (repo:acme-svc; added)", out)
            self.assertIn(f"  sha256: {pr_digest[:12]}\n", out)
            self.assertIn(f"  approved set: {first['digest'][:12]}\n", out)
            self.assertIn(f"  approved set: {pr_digest[:12]} (this approval)", out)
            self.assertNotRegex(out, r"[0-9a-f]{40}")
            code, out, _ = run("harness", "approve", "acme-svc", "--ref", pr, "--json")
            approved = json.loads(out)
            self.assertEqual((code, approved["approval_change"], approved["ref"], approved["commit"]), (0, "unchanged", pr, pr))
            self.assertCountEqual(approved["approved_digests"], [first["digest"], pr_digest])
            code, out, _ = run("harness", "approve", "acme-svc", "--revoke", "--dry-run", "--json")
            self.assertEqual(code, 0, out)
            self.assertCountEqual(json.loads(out)["revoked_digests"], [first["digest"], pr_digest])
            code, out, _ = run("harness", "approve", "acme-svc", "--revoke")
            self.assertEqual(code, 0, out)
            self.assertIn("REVOKED: every acme/svc command approval (repo:acme-svc; 2 sets)", out)
            self.assertNotRegex(out, r"[0-9a-f]{40}")
            for digest in (first["digest"], pr_digest):
                self.assertIn(f"  revoked: {digest[:12]}\n", out)
            code, out, _ = run("harness", "approve", "acme-svc", "--revoke", "--json")
            again = json.loads(out)
            self.assertEqual((code, again["ok"], again["approval_change"], again["revoked_digests"],
                              again["approved_digests"]), (0, True, "unchanged", [], []))
            code, out, _ = run("harness", "approve", "acme-svc", "--revoke")
            self.assertEqual((code, out.strip()), (0, "UNCHANGED: acme/svc has no command approval to revoke "
                                                      "(repo:acme-svc)"))


if __name__ == "__main__":
    unittest.main()
