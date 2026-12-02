"""Mechanical Verification read-only Git submodule and unsmudged Git LFS pointer advisories: the pure parsers / builders, the
bounded offline probe of the throwaway clone, `public_errors` hints only on failure, symlink safety, scan bounds and
barrier scrubbing."""

from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests.test_mechanical_verify_setup_command import _CloneCase, _py, _setup_repo
from tests.test_verify_harness import _commit_all, _git, _write

OID = "oid sha256:" + "4d7a2146" * 8
POINTER = f"version https://git-lfs.github.com/spec/v1\n{OID}\nsize 1048576\n"
KEYS = {"checked", "submodules_present", "submodule_paths", "uninitialized_submodules", "lfs_pointers_detected",
        "lfs_pointer_paths", "lfs_pointer_count", "lfs_scan_truncated", "hints"}


def _mv() -> Any:
    from factonio.harness import mechanical_verify

    return mechanical_verify


def _stage(*entries: tuple[str, str]) -> str:
    return "".join(f"{mode} {'ab' * 20} 0\t{path}\0" for mode, path in entries)


def _advisories(**over: Any) -> dict[str, Any]:
    kw: dict[str, Any] = {"checked": True, "has_gitmodules": False, "submodule_paths": (),
                          "uninitialized_submodules": (), "lfs_pointer_paths": (), "lfs_pointer_count": 0,
                          "lfs_scan_truncated": False}
    kw.update(over)
    return _mv().build_git_advisories(**kw)


def _add_edges(repo: Path, home: Path, *, lfs_path: str = "assets/model.bin") -> str:
    """Commit a real `git submodule add` (``vendor/sub``) and an unsmudged LFS pointer on ``feat``; returns HEAD."""
    sub = home / "upstream-sub"
    sub.mkdir()
    _git(sub, "init", "-q")
    _write(sub, "lib.py", "Y = 2\n")
    _commit_all(sub, "sub")
    _git(repo, "checkout", "-q", "feat")
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "vendor/sub")
    _write(repo, lfs_path, POINTER)
    head = _commit_all(repo, "submodule + lfs pointer")
    _git(repo, "checkout", "-q", "-f", "main")
    return head


class TestPureHelpers(unittest.TestCase):
    def test_parse_gitlink_paths(self):
        mv = _mv()
        out = _stage(("100644", "a.py"), ("160000", "vendor/z sub"), ("160000", "lib\tx"), ("120000", "ln"),
                     ("100755", "run.sh"), ("160000", "vendor/a"))
        self.assertEqual(mv.parse_gitlink_paths(out), ["lib\tx", "vendor/a", "vendor/z sub"])
        conflicted = "160000 " + "ab" * 20 + " 1\tm\0" + "160000 " + "cd" * 20 + " 2\tm\0"
        self.assertEqual(mv.parse_gitlink_paths(conflicted), ["m"])
        for junk in ("", "\0\0", "160000 x 0 no-tab\0", "160000 x 0\t\0", "1600000 x 0\tp\0"):
            self.assertEqual(mv.parse_gitlink_paths(junk), [], junk)

    def test_is_lfs_pointer_bytes(self):
        ok = _mv().is_lfs_pointer_bytes
        self.assertTrue(ok(POINTER.encode()))
        self.assertTrue(ok(f"version https://git-lfs.github.com/spec/v1\nsize 3\n{OID}".encode()))
        pad = POINTER.encode()
        self.assertTrue(ok(pad + b"x" * (1024 - len(pad))))
        self.assertFalse(ok(pad + b"x" * (1025 - len(pad))), "over 1024 bytes")
        short = f"version https://git-lfs.github.com/spec/v1\n{OID}".encode()
        self.assertFalse(ok(short[:39]))
        bad = [
            POINTER.replace("4d7a2146", "4D7A2146", 1),  # uppercase hex
            POINTER.replace(OID, OID[:-1]),  # 63 hex
            POINTER.replace(OID, OID + "0"),  # 65 hex
            POINTER.replace(OID, OID.replace("sha256", "sha1")),
            POINTER.replace(OID, OID[:-1] + "g"),
            f"{OID}\nversion https://git-lfs.github.com/spec/v1\n",  # version line not first
            "\n" + POINTER,
            POINTER.replace("\n", "\r\n"),
            POINTER.replace("v1", "v2"),
        ]
        for text in bad:
            self.assertFalse(ok(text.encode()), text)
        self.assertFalse(ok(POINTER.encode() + b"\xff\xfe"), "invalid UTF-8")
        for value in (POINTER, None, 7, [POINTER.encode()]):
            self.assertFalse(ok(value), repr(value))
        self.assertTrue(ok(bytearray(POINTER.encode())))

    def test_build_git_advisories_fixed_keys_and_determinism(self):
        mv = _mv()
        empty = _advisories(checked=False)
        self.assertEqual(set(empty), KEYS)
        self.assertEqual(empty, {"checked": False, "submodules_present": False, "submodule_paths": [],
                                 "uninitialized_submodules": [], "lfs_pointers_detected": False,
                                 "lfs_pointer_paths": [], "lfs_pointer_count": 0, "lfs_scan_truncated": False,
                                 "hints": []})
        self.assertEqual(_advisories(), {**empty, "checked": True})
        pointers = [f"p/{i:02d}.bin" for i in range(25, 0, -1)]
        adv = _advisories(has_gitmodules=True, submodule_paths=["b", "a", "a", "", 3],
                          uninitialized_submodules=("b",), lfs_pointer_paths=pointers, lfs_pointer_count=25)
        self.assertEqual((adv["submodules_present"], adv["submodule_paths"], adv["uninitialized_submodules"]),
                         (True, ["a", "b"], ["b"]))
        self.assertEqual(adv["lfs_pointer_paths"], sorted(pointers)[:mv.MAX_LFS_POINTER_PATHS])
        self.assertEqual((adv["lfs_pointer_count"], adv["lfs_pointers_detected"]), (25, True))
        self.assertEqual(adv, _advisories(has_gitmodules=True, submodule_paths=["a", "b"], uninitialized_submodules=["b"],
                                          lfs_pointer_paths=sorted(pointers), lfs_pointer_count=25))
        self.assertTrue(_advisories(has_gitmodules=True)["submodules_present"])
        self.assertTrue(_advisories(submodule_paths=["x"])["submodules_present"])
        for count in (True, 1.0, "9", -3, 0, None):
            self.assertEqual(_advisories(lfs_pointer_paths=["a", "b"], lfs_pointer_count=count)["lfs_pointer_count"],
                             2, repr(count))
        for truthy in (1, "yes", [1]):
            self.assertFalse(_advisories(checked=truthy)["checked"])
            self.assertFalse(_advisories(lfs_scan_truncated=truthy)["lfs_scan_truncated"])

    def test_format_git_advisory_hints(self):
        fmt = _mv().format_git_advisory_hints
        adv = _advisories(uninitialized_submodules=["vendor/sub"], submodule_paths=["vendor/sub"],
                          lfs_pointer_paths=["a.bin"], lfs_pointer_count=1)
        self.assertEqual(adv["hints"], fmt(adv))
        sub_hint, lfs_hint = adv["hints"]
        self.assertIn("Git submodules are not initialized in the offline Mechanical Verification clone (vendor/sub)", sub_hint)
        self.assertIn("never fetches submodules", sub_hint)
        self.assertTrue(lfs_hint.startswith("1 tracked file(s) are unsmudged Git LFS pointers"), lfs_hint)
        self.assertIn("(a.bin)", lfs_hint)
        self.assertIn("never runs git lfs pull", lfs_hint)
        self.assertEqual(fmt({**adv, "checked": False}), [])
        self.assertEqual(fmt({**adv, "checked": "true"}), [])
        self.assertEqual(fmt({}), [])
        self.assertEqual(fmt({"checked": True, "submodule_paths": ["x"]}), [], "initialized submodules need no hint")
        many = [f"m{i}" for i in range(7)]
        (hint,) = fmt({"checked": True, "uninitialized_submodules": many})
        self.assertIn("(m0, m1, m2, m3, m4, +2 more)", hint)
        (hint,) = fmt({"checked": True, "lfs_pointer_paths": ["z", "y"], "lfs_pointer_count": 40,
                       "lfs_scan_truncated": True})
        self.assertTrue(hint.startswith("at least 40 tracked file(s)"), hint)
        self.assertIn("(y, z)", hint)


class TestProbe(unittest.TestCase):
    """`_detect_git_advisories` on real checkouts: bounded, read-only, symlink-safe."""

    def _repo(self, home: Path) -> Path:
        repo = home / "r"
        repo.mkdir()
        _git(repo, "init", "-q")
        _write(repo, "README.md", "x\n")
        return repo

    def test_bounds_on_submodule_and_lfs_scans(self):
        mv = _mv()
        with isolated_hermes_home() as home:
            repo = self._repo(home)
            for i in range(25):
                _write(repo, f"lfs/{i:02d}.bin", POINTER)
            _write(repo, "small.bin", "tiny")
            _write(repo, "big.bin", POINTER + "x" * 2000)
            _commit_all(repo, "files")
            for name in ("libs/a", "libs/b"):
                _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{'ab' * 20},{name}")
            adv = mv._detect_git_advisories(repo)
            self.assertEqual((adv["checked"], adv["submodules_present"], adv["submodule_paths"],
                              adv["uninitialized_submodules"]), (True, True, ["libs/a", "libs/b"],
                                                                 ["libs/a", "libs/b"]))
            self.assertEqual(adv["lfs_pointer_paths"], [f"lfs/{i:02d}.bin" for i in range(20)])
            self.assertEqual((adv["lfs_pointer_count"], adv["lfs_scan_truncated"]), (25, False))
            # sorted scan order: README.md, big.bin, lfs/00.bin, lfs/01.bin, lfs/02.bin | lfs/03.bin ... small.bin
            with mock.patch.object(mv, "MAX_LFS_SCAN_FILES", 5), mock.patch.object(mv, "MAX_SUBMODULE_SCAN", 1):
                adv = mv._detect_git_advisories(repo)
            self.assertEqual(adv["uninitialized_submodules"], ["libs/a"])
            self.assertEqual((adv["lfs_pointer_count"], adv["lfs_scan_truncated"]), (3, True))
            self.assertTrue(adv["hints"][1].startswith("at least 3 "), adv["hints"])

    def test_initialized_submodule_directory_is_not_flagged(self):
        mv = _mv()
        with isolated_hermes_home() as home:
            repo = self._repo(home)
            _commit_all(repo, "base")
            _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{'ab' * 20},libs/full")
            _write(repo, "libs/full/x.py", "1\n")
            adv = mv._detect_git_advisories(repo)
            self.assertEqual((adv["submodule_paths"], adv["uninitialized_submodules"], adv["hints"]),
                             (["libs/full"], [], []))

    def test_symlinks_are_never_followed(self):
        mv = _mv()
        with isolated_hermes_home() as home:
            outside = home / "outside"
            outside.mkdir()
            (outside / "p.bin").write_text(POINTER, encoding="utf-8")
            (outside / "full").mkdir()
            (outside / "full" / "f").write_text("x", encoding="utf-8")
            repo = self._repo(home)
            os.symlink(outside / "p.bin", repo / "link.bin")
            _commit_all(repo, "symlink")
            adv = mv._detect_git_advisories(repo)
            self.assertEqual((adv["lfs_pointer_count"], adv["lfs_pointer_paths"]), (0, []))
            # a symlinked parent directory (never produced by checkout, but never trusted either)
            os.symlink(outside, repo / "via")
            self.assertFalse(mv._lfs_pointer_at(os.path.realpath(repo), "via/p.bin"))
            self.assertTrue(mv._lfs_pointer_at(os.path.realpath(outside), "p.bin"))
            self.assertTrue(mv._submodule_uninitialized(str(repo / "via" / "full")) is False)
            os.symlink(outside / "full", repo / "sublink")
            self.assertTrue(mv._submodule_uninitialized(str(repo / "sublink")), "a symlink is not followed")
            self.assertTrue(mv._submodule_uninitialized(str(repo / "missing")))
            self.assertTrue(mv._submodule_uninitialized(str(repo / "README.md")))
            os.mkfifo(repo / "fifo.bin")
            self.assertFalse(mv._lfs_pointer_at(os.path.realpath(repo), "fifo.bin"))
            self.assertFalse(mv._lfs_pointer_at(os.path.realpath(repo), "nope.bin"))

    def test_carriage_return_and_newline_filenames_keep_exact_bytes(self):
        mv = _mv()
        with isolated_hermes_home() as home:
            repo = self._repo(home)
            _write(repo, "asset\r.bin", POINTER)
            _write(repo, "line\nfeed.bin", POINTER)
            _write(repo, "crlf\r\n.bin", POINTER)
            _commit_all(repo, "control-character names")
            adv = mv._detect_git_advisories(repo)
            self.assertEqual((adv["checked"], adv["lfs_pointers_detected"], adv["lfs_pointer_count"]), (True, True, 3))
            self.assertEqual(adv["lfs_pointer_paths"], ["asset\r.bin", "crlf\r\n.bin", "line\nfeed.bin"])
            self.assertFalse(any("asset\n.bin" in h for h in adv["hints"]))

    def test_git_failure_or_undecodable_listing_is_unchecked(self):
        mv = _mv()
        with isolated_hermes_home() as home:
            repo = self._repo(home)
            failed = subprocess.CompletedProcess([], 128, "", "boom")
            unchecked = _advisories(checked=False)
            with mock.patch.object(mv.facade(), "_git_ro", return_value=failed):
                self.assertEqual(mv._detect_git_advisories(repo), unchecked)
            with mock.patch.object(mv.facade(), "_git_ro", side_effect=UnicodeDecodeError("utf-8", b"", 0, 1, "x")):
                self.assertEqual(mv._detect_git_advisories(repo), unchecked)


class TestMechanicalVerifyGitEdges(_CloneCase):
    """End to end on real submodule + LFS pointer repositories in the private throwaway clone."""

    def _edge_repo(self, name: str, **kw: Any) -> tuple[Path, str]:
        home = self.home / name
        repo, _ = _setup_repo(home, **kw)
        return repo, _add_edges(repo, home)

    def _assert_advisories(self, res: dict[str, Any]) -> None:
        adv = res["git_advisories"]
        self.assertEqual(set(adv), KEYS)
        self.assertEqual({k: adv[k] for k in KEYS - {"hints"}}, {
            "checked": True, "submodules_present": True, "submodule_paths": ["vendor/sub"],
            "uninitialized_submodules": ["vendor/sub"], "lfs_pointers_detected": True,
            "lfs_pointer_paths": ["assets/model.bin"], "lfs_pointer_count": 1, "lfs_scan_truncated": False})
        self.assertEqual(len(adv["hints"]), 2)

    def test_passing_run_stays_clean_and_reports_advisories(self):
        repo, head = self._edge_repo("pass")
        registered = (repo / "assets").exists(), sorted(os.listdir(repo))
        res = self._phase(repo, head)
        self._assert_pass(res, setup="skipped")
        self._assert_advisories(res)
        self.assertEqual(registered, ((repo / "assets").exists(), sorted(os.listdir(repo))))

    def test_failing_hook_appends_hints_once(self):
        hook = {"name": "needs-assets", "kind": "static_check", "command": _py("import sys; sys.exit(3)")}
        repo, head = self._edge_repo("hook", hooks=[hook])
        res = self._phase(repo, head)
        self.assertEqual(res["mechanical_checks"]["status"], "fail")
        self._assert_advisories(res)
        hints = res["git_advisories"]["hints"]
        self.assertEqual(res["public_errors"][-2:], hints)
        self.assertTrue(res["public_errors"][:-2], "the hook failure itself is still reported first")
        for hint in hints:
            self.assertEqual(res["public_errors"].count(hint), 1)

    def test_carriage_return_pointer_path_gets_failure_hint(self):
        hook = {"name": "needs-assets", "kind": "static_check", "command": _py("import sys; sys.exit(3)")}
        home = self.home / "cr"
        repo, _ = _setup_repo(home, hooks=[hook])
        head = _add_edges(repo, home, lfs_path="assets/asset\r.bin")
        res = self._phase(repo, head)
        adv = res["git_advisories"]
        self.assertEqual(res["mechanical_checks"]["status"], "fail")
        public_path = _mv().public_error("assets/asset\r.bin", ())  # public text redaction still applies
        self.assertEqual((adv["lfs_pointers_detected"], adv["lfs_pointer_count"], adv["lfs_pointer_paths"]),
                         (True, 1, [public_path]))
        self.assertIn(public_path, adv["hints"][-1])
        self.assertEqual(res["public_errors"][-2:], adv["hints"])

    def test_failing_setup_command_appends_hints(self):
        repo, head = self._edge_repo("setup", setup_command=_py("import sys; sys.exit(4)"))
        res = self._phase(repo, head)
        self.assertEqual((res["setup"]["status"], res["mechanical_checks"]["status"]), ("fail", "fail"))
        self.assertIn("exit", res["public_errors"][0])
        self.assertEqual(res["public_errors"][1:], res["git_advisories"]["hints"])

    def test_passing_setup_on_edges_stays_clean(self):
        repo, head = self._edge_repo("setup-ok", setup_command=_py("pass"))
        res = self._phase(repo, head)
        self._assert_pass(res)
        self._assert_advisories(res)

    def test_failure_without_edges_adds_no_hints(self):
        hook = {"name": "red", "kind": "static_check", "command": _py("import sys; sys.exit(3)")}
        repo, head = _setup_repo(self.home / "plain", hooks=[hook])
        res = self._phase(repo, head)
        self.assertEqual(res["mechanical_checks"]["status"], "fail")
        self.assertEqual(res["git_advisories"], _advisories())
        self.assertFalse(any("Git LFS" in e or "submodule" in e for e in res["public_errors"]))

    def test_pin_failure_reports_unchecked_advisories(self):
        repo, _ = _setup_repo(self.home / "pin")
        from factonio.harness import run_mechanical_verify_local

        res = run_mechanical_verify_local(str(repo), head_sha="f" * 40, base_ref="refs/heads/main")
        self.assertEqual(res["git_advisories"], _advisories(checked=False))


class TestBarrierScrubbing(_CloneCase):
    def test_hidden_and_worktree_paths_are_scrubbed(self):
        hook = {"name": "red", "kind": "static_check", "command": _py("import sys; sys.exit(3)")}
        home = self.home / "barrier"
        repo, _ = _setup_repo(home, hooks=[hook])
        head = _add_edges(repo, home, lfs_path="holdout/scenario-assets.bin")
        res = self._phase(repo, head)
        adv = res["git_advisories"]
        self.assertEqual(adv["lfs_pointer_count"], 1)
        public = json.dumps([adv, res["public_errors"]])
        self.assertNotIn("holdout", public.lower())
        self.assertNotIn("scenario-assets", public)

    def test_scrub_replaces_temp_clone_and_hidden_spellings(self):
        mv = _mv()
        result = mv._base_result(harness_present=True, scenarios=[])
        result["git_advisories"] = _advisories(
            submodule_paths=["/tmp/factonio-mechanical-verify-wt-x/wt/v"], uninitialized_submodules=["/secret/dir/u"],
            lfs_pointer_paths=["/tmp/factonio-mechanical-verify-wt-x/wt/a.bin"], lfs_pointer_count=1)
        out = mv._scrub_worktree_paths(result, ("/tmp/factonio-mechanical-verify-wt-x/wt", "factonio-mechanical-verify-wt-x"),
                                        ("/secret/dir",))
        text = json.dumps(out["git_advisories"])
        self.assertNotIn("factonio-mechanical-verify-wt-x", text)
        self.assertNotIn("/secret/dir", text)
        self.assertEqual(out["git_advisories"]["submodule_paths"], ["[worktree]/v"])
        self.assertEqual(out["git_advisories"]["uninitialized_submodules"], ["[scenario-dir]/u"])
        self.assertIn("[worktree]/a.bin", out["git_advisories"]["hints"][1])


if __name__ == "__main__":
    unittest.main()
