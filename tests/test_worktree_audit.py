"""Clean-room tests for `audit_worktrees`, `prune_safe_worktrees`, and `hermes factonio worktrees`."""

from __future__ import annotations

import argparse
import contextlib
import errno
import io
import itertools
import json
import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any, Callable, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Factonio Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Factonio Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}

PRS = [
    {"number": 7, "state": "OPEN", "isDraft": False, "headRefName": "feat-pr", "url": "https://x/7"},
    {"number": 8, "state": "CLOSED", "isDraft": False, "headRefName": "feat-closed", "url": "https://x/8"},
    {"number": 9, "state": "OPEN", "isDraft": True, "headRefName": "feat-draft", "url": "https://x/9"},
    {"number": 3, "state": "CLOSED", "isDraft": False, "headRefName": "feat-draft", "url": "https://x/3"},
    {"number": 10, "state": "MERGED", "isDraft": False, "headRefName": "feat-merged", "url": "https://x/10"},
]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True).stdout


def _commit(cwd: Path, name: str, content: str = "x") -> None:
    (cwd / name).write_text(content, encoding="utf-8")
    _git(cwd, "add", name)
    _git(cwd, "commit", "-qm", f"add {name}")


def _gh_ok(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
    assert args[:2] == ["pr", "list"], args
    return subprocess.CompletedProcess(["gh", *args], 0, json.dumps(PRS), "")


def _build_fixture(home: Path) -> dict[str, Path]:
    """Main checkout with origin + one linked worktree per safety bucket."""
    origin = home / "origin.git"
    _git(home, "init", "-q", "--bare", "-b", "main", str(origin))
    main = home / "dev" / "acme-api"
    main.parent.mkdir(parents=True)
    _git(home, "clone", "-q", str(origin), str(main))
    _git(main, "symbolic-ref", "HEAD", "refs/heads/main")
    _commit(main, "README.md", "hello")
    _git(main, "push", "-q", "-u", "origin", "main")
    _git(main, "remote", "set-url", "origin", "https://github.com/acme/api.git")
    # Keep a working fetch URL for the push below while gh lookups see acme/api.
    _git(main, "remote", "set-url", "--push", "origin", str(origin))

    wts = home / "wt"
    paths: dict[str, Path] = {}

    def add(name: str, branch: str | None) -> Path:
        path = wts / name
        if branch:
            _git(main, "worktree", "add", "-q", "-b", branch, str(path), "main")
        else:
            _git(main, "worktree", "add", "-q", "--detach", str(path), "main")
        paths[name] = path
        return path

    # safe: commits merged into main (fast-forward) and pushed.
    p = add("merged", "feat-merged")
    _commit(p, "merged.txt", "m" * 4096)
    _git(main, "merge", "-q", "--ff-only", "feat-merged")
    _git(p, "push", "-q", "origin", "feat-merged")
    _git(main, "fetch", "-q", str(origin), "+refs/heads/*:refs/remotes/origin/*")
    _git(p, "branch", "-q", "--set-upstream-to=origin/feat-merged")
    _git(main, "push", "-q", "origin", "main")
    _git(main, "fetch", "-q", str(origin), "+refs/heads/*:refs/remotes/origin/*")

    # safe: no commits, only regenerable scratch output.
    p = add("scratch", "feat-scratch")
    (p / "__pycache__").mkdir()
    (p / "__pycache__" / "mod.cpython.pyc").write_bytes(b"\0" * 2048)

    # safe: unmerged commit but its PR was closed.
    p = add("closed", "feat-closed")
    _commit(p, "closed.txt")

    # hold-wip: merged base but an uncommitted tracked edit (plus an untracked file).
    p = add("wip", "feat-wip")
    (p / "README.md").write_text("edited", encoding="utf-8")
    (p / "new_module.py").write_text("x = 1\n", encoding="utf-8")

    # hold-active-card: merged, clean, but a running card owns the workspace.
    add("card", "feat-card")

    # hold-active-card by branch name (workspace path differs).
    add("card-branch", "feat-card-branch")

    # hold-open-pr / draft.
    p = add("pr", "feat-pr")
    _commit(p, "pr.txt")
    p = add("draft", "feat-draft")
    _commit(p, "draft.txt")

    # review: unmerged local commit, no PR, never pushed.
    p = add("review", "feat-review")
    _commit(p, "review.txt")

    # review: detached HEAD with an orphan commit.
    p = add("detached", None)
    _commit(p, "orphan.txt")

    # done card must not hold its worktree.
    add("donecard", "feat-donecard")

    paths["main"] = main
    paths["origin"] = origin
    return paths


def _seed_cards(db_path: Path, paths: dict[str, Path]) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(db_path=db_path) as conn:
        for tid, status, ws, branch in (
            ("t_card", "running", str(paths["card"]), None),
            ("t_card_branch", "blocked", "/elsewhere/not-here", "feat-card-branch"),
            ("t_done", "done", str(paths["donecard"]), "feat-donecard"),
            ("t_arch", "archived", str(paths["merged"]), "feat-merged"),
        ):
            conn.execute(
                "INSERT INTO tasks (id, title, assignee, status, workspace_path, branch_name, created_at)"
                " VALUES (?, ?, 'factonio', ?, ?, ?, 0)",
                (tid, tid, status, ws, branch),
            )
        conn.commit()


class _FakeCtx:
    def __init__(self) -> None:
        self.cli: dict[str, Any] = {}

    def register_cli_command(self, name: str, *, help: str, setup_fn: Any, handler_fn: Any) -> None:
        self.cli[name] = {"setup_fn": setup_fn, "handler_fn": handler_fn}


def _cli():
    from factonio.entrypoints.commands import register_cli

    ctx = _FakeCtx()
    register_cli(ctx, PLUGIN_ROOT)
    entry = ctx.cli["factonio"]
    parser = argparse.ArgumentParser(prog="hermes factonio")
    entry["setup_fn"](parser)

    def run(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                entry["handler_fn"](parser.parse_args(list(argv)))
            except SystemExit as exc:
                code = int(exc.code or 0)
        return code, out.getvalue(), err.getvalue()

    return run


def _exclude(main: Path, *patterns: str) -> None:
    """Add ignore patterns via the shared ``info/exclude`` (applies to every linked worktree)."""
    common = Path(_git(main, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
    (common / "info").mkdir(exist_ok=True)
    with (common / "info" / "exclude").open("a", encoding="utf-8") as fh:
        fh.write("".join(f"{p}\n" for p in patterns))


def _worktree_paths(main: Path) -> set[str]:
    out = _git(main, "worktree", "list", "--porcelain")
    return {line[len("worktree "):] for line in out.splitlines() if line.startswith("worktree ")}


class TestWorktreeAudit(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, GIT_ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _audit(self, paths, **kw):
        from factonio import repos

        with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
            return repos.audit_worktrees(str(paths["main"]), **kw)

    def test_porcelain_parser(self):
        from factonio.repos import _parse_worktree_porcelain

        text = (
            "worktree /r\nHEAD aaa\nbranch refs/heads/main\n\n"
            "worktree /r/wt1\nHEAD bbb\nbranch refs/heads/feat\nlocked reason here\n\n"
            "worktree /r/wt2\nHEAD ccc\ndetached\nprunable gitdir file points to non-existent location\n"
        )
        entries = _parse_worktree_porcelain(text)
        self.assertEqual([e["path"] for e in entries], ["/r", "/r/wt1", "/r/wt2"])
        self.assertEqual(entries[1]["branch"], "feat")
        self.assertEqual(entries[1]["locked"], "reason here")
        self.assertTrue(entries[2]["detached"])
        self.assertNotIn("branch", entries[2])

    def test_audit_classifies_every_bucket(self):
        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _seed_cards(home / "kanban.db", paths)
            res = self._audit(paths)
            self.assertTrue(res["ok"])
            repo = res["repos"][0]
            self.assertEqual(repo["repo"], "acme/api")
            self.assertEqual(repo["base_ref"], "origin/main")
            by_name = {Path(w["path"]).name: w for w in res["worktrees"]}
            self.assertNotIn(paths["main"].name, by_name)
            self.assertEqual(len(by_name), 11)

            expected = {
                "merged": "safe", "scratch": "safe", "closed": "safe",
                "wip": "hold-wip", "card": "hold-active-card", "card-branch": "hold-active-card",
                "pr": "hold-open-pr", "draft": "hold-open-pr", "review": "review", "detached": "review",
                "donecard": "safe",
            }
            for name, bucket in expected.items():
                self.assertEqual(by_name[name]["bucket"], bucket, f"{name}: {by_name[name]}")

            m = by_name["merged"]
            self.assertTrue(m["merged"])
            self.assertEqual((m["dirty"], m["remote"], m["pr"]), ("clean", "pushed", "#10/merged"))
            self.assertEqual(m["branch"], "feat-merged")
            self.assertEqual(len(m["head_sha"]), 40)
            self.assertGreater(m["size_bytes"], 4096)
            self.assertTrue(m["size_human"].endswith(("KiB", "MiB")))
            self.assertIsInstance(m["age_days"], float)
            self.assertIsNone(m["active_card"])  # archived card does not count

            self.assertEqual(by_name["scratch"]["dirty"], "scratch:1")
            self.assertEqual(by_name["wip"]["dirty"], "wip:1")
            self.assertIn("wip:1", by_name["wip"]["hold_reason"])
            self.assertIn("1 tracked edit", by_name["wip"]["hold_reason"])
            self.assertEqual(by_name["card"]["active_card"], "t_card")
            self.assertEqual(by_name["card-branch"]["active_card"], "t_card_branch")
            self.assertEqual(by_name["pr"]["pr"], "#7/open")
            self.assertEqual(by_name["draft"]["pr"], "#9/draft")
            self.assertEqual(by_name["closed"]["pr"], "#8/closed")
            self.assertFalse(by_name["closed"]["merged"])
            r = by_name["review"]
            self.assertEqual((r["merged"], r["remote"], r["pr"]), (False, "no-remote", "-"))
            self.assertEqual(by_name["detached"]["remote"], "detached")
            self.assertIsNone(by_name["detached"]["branch"])

            counts = res["summary"]["by_bucket"]
            self.assertEqual(counts, {"hold-wip": 1, "hold-active-card": 2, "hold-open-pr": 2, "safe": 4, "review": 2})

    def test_wip_beats_active_card_beats_open_pr(self):
        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _seed_cards(home / "kanban.db", paths)
            (paths["card"] / "README.md").write_text("edited\n", encoding="utf-8")
            from hermes_cli.kanban_db_connect import connect_closing

            with connect_closing(db_path=home / "kanban.db") as conn:
                conn.execute(
                    "INSERT INTO tasks (id, title, assignee, status, workspace_path, created_at)"
                    " VALUES ('t_pr', 't', 'factonio', 'ready', ?, 0)",
                    (str(paths["pr"]),),
                )
                conn.commit()
            by_name = {Path(w["path"]).name: w for w in self._audit(paths)["worktrees"]}
            self.assertEqual(by_name["card"]["bucket"], "hold-wip")
            self.assertEqual(by_name["pr"]["bucket"], "hold-active-card")

    def test_ahead_remote_and_base_override(self):
        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _git(paths["merged"], "commit", "-q", "--allow-empty", "-m", "local only")
            res = self._audit(paths, base_ref="main", check_pr=False)
            by_name = {Path(w["path"]).name: w for w in res["worktrees"]}
            self.assertEqual(res["repos"][0]["base_ref"], "main")
            self.assertEqual(by_name["merged"]["remote"], "ahead:1")
            self.assertFalse(by_name["merged"]["merged"])
            self.assertEqual(by_name["merged"]["bucket"], "review")
            self.assertEqual(by_name["pr"]["pr"], "-")
            self.assertEqual(by_name["pr"]["bucket"], "review")
            with self.assertRaises(ValueError):
                self._audit(paths, base_ref="no-such-ref")

    def test_gh_failure_degrades_gracefully(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            fail = subprocess.CompletedProcess(["gh"], 1, "", "gh: not authenticated")
            with mock.patch.object(repos, "_run_gh", return_value=fail):
                res = repos.audit_worktrees(str(paths["main"]))
            self.assertIn("not authenticated", res["repos"][0]["pr_error"])
            by_name = {Path(w["path"]).name: w for w in res["worktrees"]}
            self.assertEqual(by_name["closed"]["bucket"], "review")
            self.assertEqual(by_name["merged"]["bucket"], "safe")

    def test_audit_is_read_only(self):
        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            before = _worktree_paths(paths["main"])
            self._audit(paths)
            self.assertEqual(_worktree_paths(paths["main"]), before)
            self.assertTrue((paths["scratch"] / "__pycache__").is_dir())

    def test_audit_does_not_rewrite_worktree_index(self):
        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            wt = paths["merged"]
            index = Path(_git(wt, "rev-parse", "--absolute-git-dir").strip()) / "index"
            # Stat-only change to a tracked file: plain `git status` would refresh and rewrite the index.
            tracked = wt / "merged.txt"
            st = tracked.stat()
            os.utime(tracked, ns=(st.st_atime_ns, st.st_mtime_ns - 3_600_000_000_000))
            old = index.stat().st_mtime_ns - 7_200_000_000_000
            os.utime(index, ns=(old, old))
            before = (index.read_bytes(), index.stat().st_mtime_ns)
            res = self._audit(paths, check_pr=False)
            by_name = {Path(w["path"]).name: w for w in res["worktrees"]}
            self.assertEqual(by_name["merged"]["dirty"], "clean")
            self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)

    def _prune_with_post_audit_hook(self, paths, hook):
        from factonio import repos

        real_audit = repos.audit_worktrees

        def audit_then_hook(*args: Any, **kw: Any) -> dict[str, Any]:
            out = real_audit(*args, **kw)
            hook()
            return out

        with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok), \
                mock.patch.object(repos, "audit_worktrees", side_effect=audit_then_hook):
            return repos.prune_safe_worktrees(str(paths["main"]))

    def test_prune_holds_worktree_claimed_by_active_card_after_audit(self):
        from hermes_cli.kanban_db_connect import connect_closing

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            db = home / "kanban.db"
            _seed_cards(db, paths)
            self.assertEqual(
                {Path(w["path"]).name: w for w in self._audit(paths)["worktrees"]}["merged"]["bucket"], "safe"
            )

            def claim() -> None:
                with connect_closing(db_path=db) as conn:
                    conn.execute(
                        "INSERT INTO tasks (id, title, assignee, status, workspace_path, branch_name, created_at)"
                        " VALUES ('t_late', 't_late', 'factonio', 'running', ?, NULL, 0)",
                        (str(paths["merged"]),),
                    )
                    conn.commit()

            res = self._prune_with_post_audit_hook(paths, claim)
            removed = {Path(r["path"]).name for r in res["removed"]}
            held = {Path(h["path"]).name: h for h in res["held"]}
            self.assertNotIn("merged", removed)
            self.assertTrue(paths["merged"].is_dir())
            self.assertIn(str(paths["merged"]), _worktree_paths(paths["main"]))
            self.assertEqual(held["merged"]["bucket"], "hold-active-card")
            self.assertIn("t_late", held["merged"]["hold_reason"])
            # Unclaimed safe worktrees are still pruned.
            self.assertIn("scratch", removed)

    def test_prune_fails_closed_when_kanban_db_unreadable_before_removal(self):
        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            db = home / "kanban.db"
            _seed_cards(db, paths)

            def corrupt() -> None:
                for suffix in ("-wal", "-shm"):
                    Path(f"{db}{suffix}").unlink(missing_ok=True)
                db.write_bytes(b"this is not a sqlite database" * 64)

            res = self._prune_with_post_audit_hook(paths, corrupt)
            self.assertEqual(res["removed"], [])
            self.assertFalse(res["ok"])
            held = {Path(h["path"]).name: h for h in res["held"]}
            for name in ("merged", "scratch", "closed", "donecard"):
                self.assertTrue(paths[name].is_dir(), name)
                self.assertEqual(held[name]["bucket"], "hold-active-card", held[name])
                self.assertIn("could not be verified", held[name]["hold_reason"])

    def _assert_nothing_removed(self, res, paths, names=("merged", "scratch", "closed", "donecard")):
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["removed"], [])
        self.assertTrue(res["kanban_errors"], res)
        held = {Path(h["path"]).name: h for h in res["held"]}
        for name in names:
            self.assertTrue(paths[name].is_dir(), name)
            self.assertIn(str(paths[name]), _worktree_paths(paths["main"]))
            self.assertEqual(held[name]["bucket"], "hold-active-card", held[name])
            self.assertIn("could not be verified", held[name]["hold_reason"])
        self.assertEqual((paths["merged"] / "merged.txt").read_text(encoding="utf-8"), "m" * 4096)

    def test_prune_fails_closed_when_kanban_db_disappears_after_audit(self):
        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            db = home / "kanban.db"
            _seed_cards(db, paths)

            def vanish() -> None:
                for suffix in ("-wal", "-shm"):
                    Path(f"{db}{suffix}").unlink(missing_ok=True)
                db.rename(home / "kanban.db.moved")

            res = self._prune_with_post_audit_hook(paths, vanish)
            self._assert_nothing_removed(res, paths)

    def test_prune_fails_closed_when_explicit_kanban_db_path_unavailable(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            (home / "a-directory.db").mkdir()
            for bad in (home / "no-such.db", home / "a-directory.db"):
                with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                    res = repos.prune_safe_worktrees(str(paths["main"]), kanban_db_path=bad)
                self._assert_nothing_removed(res, paths)

    def test_prune_holds_worktree_locked_after_audit(self):
        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _seed_cards(home / "kanban.db", paths)
            def hook() -> None:
                _git(paths["main"], "worktree", "lock", "--reason", "operator hold", str(paths["merged"]))

            res = self._prune_with_post_audit_hook(paths, hook)
            removed = {Path(r["path"]).name for r in res["removed"]}
            held = {Path(h["path"]).name: h for h in res["held"]}
            self.assertNotIn("merged", removed)
            self.assertEqual(held["merged"]["bucket"], "review")
            self.assertIn("locked", held["merged"]["hold_reason"])
            self.assertEqual((paths["merged"] / "merged.txt").read_text(encoding="utf-8"), "m" * 4096)
            self.assertIn(str(paths["merged"]), _worktree_paths(paths["main"]))
            self.assertIn("scratch", removed)

    def test_prune_never_rmtrees_worktree_locked_during_git_remove(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            real_run_git = repos._run_git

            def lock_then_remove(args: list[str], **kw: Any):
                if args[:2] == ["worktree", "remove"] and Path(args[-1]) == paths["merged"]:
                    _git(paths["main"], "worktree", "lock", "--reason", "operator hold", str(paths["merged"]))
                return real_run_git(args, **kw)

            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok), \
                    mock.patch.object(repos, "_run_git", side_effect=lock_then_remove):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            removed = {Path(r["path"]).name for r in res["removed"]}
            held = {Path(h["path"]).name: h for h in res["held"]}
            self.assertNotIn("merged", removed)
            self.assertEqual(held["merged"]["bucket"], "review")
            self.assertIn("locked", held["merged"]["hold_reason"])
            self.assertEqual((paths["merged"] / "merged.txt").read_text(encoding="utf-8"), "m" * 4096)
            self.assertIn(str(paths["merged"]), _worktree_paths(paths["main"]))

    def test_prune_rmtree_fallback_only_for_deregistered_leftovers(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            real_run_git = repos._run_git
            target = paths["scratch"]

            def remove_leaving_artifacts(args: list[str], **kw: Any):
                proc = real_run_git(args, **kw)
                if args[:2] == ["worktree", "remove"] and Path(args[-1]) == target:
                    # git de-registered the worktree but could not delete a leftover directory.
                    (target / "build" / "stuck").mkdir(parents=True)
                    (target / ".git").write_text(f"gitdir: {paths['main']}/.git/worktrees/scratch\n", encoding="utf-8")
                    return subprocess.CompletedProcess(proc.args, 1, "", "error: failed to delete: Directory not empty")
                return proc

            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok), \
                    mock.patch.object(repos, "_run_git", side_effect=remove_leaving_artifacts):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            removed = {Path(r["path"]).name: r for r in res["removed"]}
            self.assertEqual(removed["scratch"]["method"], "fallback rmtree")
            self.assertFalse(target.exists())
            self.assertTrue(res["ok"], res)

    def test_prune_holds_worktree_whose_head_moved_after_audit(self):
        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            res = self._prune_with_post_audit_hook(paths, lambda: _commit(paths["merged"], "late.txt"))
            held = {Path(h["path"]).name: h for h in res["held"]}
            self.assertTrue((paths["merged"] / "late.txt").is_file())
            self.assertEqual(held["merged"]["bucket"], "review")
            self.assertIn("changed since audit", held["merged"]["hold_reason"])

    def test_prune_safe_only_removes_safe(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _seed_cards(home / "kanban.db", paths)
            audit = self._audit(paths)
            safe_bytes = audit["summary"]["safe_bytes"]
            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            self.assertTrue(res["ok"], res)
            removed = {Path(r["path"]).name for r in res["removed"]}
            self.assertEqual(removed, {"merged", "scratch", "closed", "donecard"})
            held = {Path(h["path"]).name: h for h in res["held"]}
            self.assertEqual(set(held), {"wip", "card", "card-branch", "pr", "draft", "review", "detached"})
            self.assertTrue(all(h["hold_reason"] for h in held.values()))
            self.assertEqual(res["reclaimed_bytes"], safe_bytes)
            self.assertGreater(res["reclaimed_bytes"], 4096)

            remaining = _worktree_paths(paths["main"])
            for name in removed:
                self.assertFalse(paths[name].exists(), name)
                self.assertNotIn(str(paths[name]), remaining)
            for name in held:
                self.assertTrue(paths[name].is_dir(), name)
            self.assertEqual((paths["wip"] / "README.md").read_text(encoding="utf-8"), "edited")
            # Branch refs survive; only the checkout is removed.
            self.assertIn("feat-closed", _git(paths["main"], "branch", "--list", "feat-closed"))

    def test_prune_rechecks_dirty_state_before_removal(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _exclude(paths["main"], "local-data/")
            real_inventory = repos._dirty_inventory
            calls: dict[str, int] = {}

            def late_work(wt_path: Path) -> dict[str, Any]:
                calls[wt_path.name] = calls.get(wt_path.name, 0) + 1
                if calls[wt_path.name] == 2:
                    if wt_path.name == "merged":
                        (wt_path / "merged.txt").write_text("late edit", encoding="utf-8")
                    elif wt_path.name == "closed":
                        (wt_path / "local-data").mkdir()
                        (wt_path / "local-data" / "late.db").write_bytes(b"unique")
                return real_inventory(wt_path)

            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok), \
                    mock.patch.object(repos, "_dirty_inventory", side_effect=late_work):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            held = {Path(h["path"]).name: h for h in res["held"]}
            self.assertTrue(paths["merged"].is_dir())
            self.assertEqual(held["merged"]["bucket"], "hold-wip")
            self.assertIn("tracked edit", held["merged"]["hold_reason"])
            self.assertEqual((paths["closed"] / "local-data" / "late.db").read_bytes(), b"unique")
            self.assertEqual(held["closed"]["bucket"], "hold-wip")
            self.assertIn("ignored local data", held["closed"]["hold_reason"])

    def test_ignored_local_data_holds_worktree_and_survives_prune(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _exclude(paths["main"], "local-data/", ".env", "__pycache__/", "*.pyc", "node_modules/")
            (paths["merged"] / "local-data").mkdir()
            (paths["merged"] / "local-data" / "important.json").write_text('{"k": 1}', encoding="utf-8")
            (paths["closed"] / ".env").write_text("TOKEN=local\n", encoding="utf-8")

            by_name = {Path(w["path"]).name: w for w in self._audit(paths)["worktrees"]}
            for name in ("merged", "closed"):
                self.assertEqual(by_name[name]["dirty"], "wip:1", by_name[name])
                self.assertEqual(by_name[name]["bucket"], "hold-wip")
                self.assertIn("ignored local data", by_name[name]["hold_reason"])
            self.assertIn("local-data/", by_name["merged"]["hold_reason"])
            # Ignored regenerable caches never block safety.
            self.assertEqual(by_name["scratch"]["dirty"], "clean")
            self.assertEqual(by_name["scratch"]["bucket"], "safe")

            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            removed = {Path(r["path"]).name for r in res["removed"]}
            self.assertNotIn("merged", removed)
            self.assertNotIn("closed", removed)
            self.assertIn("scratch", removed)
            self.assertEqual(
                (paths["merged"] / "local-data" / "important.json").read_text(encoding="utf-8"), '{"k": 1}'
            )
            self.assertEqual((paths["closed"] / ".env").read_text(encoding="utf-8"), "TOKEN=local\n")

    def test_scratch_only_merged_worktree_is_safe_and_pruned(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _exclude(paths["main"], "__pycache__/", "*.pyc")
            (paths["merged"] / "notes.txt").write_text("n" * 8192, encoding="utf-8")
            (paths["merged"] / "pkg").mkdir()
            (paths["merged"] / "pkg" / "__pycache__").mkdir()
            (paths["merged"] / "pkg" / "__pycache__" / "foo.cpython.pyc").write_bytes(b"\0" * 512)

            by_name = {Path(w["path"]).name: w for w in self._audit(paths)["worktrees"]}
            self.assertEqual(by_name["merged"]["dirty"], "scratch:1")
            self.assertEqual(by_name["merged"]["bucket"], "safe")

            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            removed = {Path(r["path"]).name: r for r in res["removed"]}
            self.assertIn("merged", removed)
            self.assertEqual(removed["merged"]["dropped_scratch"], ["notes.txt"])
            self.assertFalse(paths["merged"].exists())
            self.assertNotIn(str(paths["merged"]), _worktree_paths(paths["main"]))
            self.assertGreater(res["reclaimed_bytes"], 8192)

    def test_ignored_uv_lock_and_venv_are_regenerable_and_pruned(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _exclude(paths["main"], ".venv/", "uv.lock")
            wt = paths["merged"]
            (wt / ".venv" / "bin").mkdir(parents=True)
            (wt / ".venv" / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
            (wt / "uv.lock").write_text("version = 1\n", encoding="utf-8")

            inv = repos._dirty_inventory(wt)
            self.assertEqual((inv["dirty"], inv["tracked"], inv["ignored_data"]), ("clean", [], []), inv)
            by_name = {Path(w["path"]).name: w for w in self._audit(paths)["worktrees"]}
            self.assertEqual((by_name["merged"]["dirty"], by_name["merged"]["bucket"]), ("clean", "safe"))

            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            self.assertIn("merged", {Path(r["path"]).name for r in res["removed"]})
            self.assertFalse(wt.exists())
            self.assertNotIn(str(wt), _worktree_paths(paths["main"]))

    def test_ignored_uv_lock_directory_holds_worktree_and_survives_prune(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _exclude(paths["main"], "uv.lock")
            wt = paths["merged"]
            data = wt / "uv.lock" / "unique-local-data.txt"
            data.parent.mkdir()
            data.write_text("only copy\n", encoding="utf-8")

            inv = repos._dirty_inventory(wt)
            self.assertEqual(inv["dirty"], "wip:1", inv)
            self.assertIn("uv.lock/", inv["ignored_data"])
            by_name = {Path(w["path"]).name: w for w in self._audit(paths)["worktrees"]}
            self.assertEqual(by_name["merged"]["bucket"], "hold-wip", by_name["merged"])

            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            self.assertNotIn("merged", {Path(r["path"]).name for r in res["removed"]})
            self.assertEqual({Path(h["path"]).name: h for h in res["held"]}["merged"]["bucket"], "hold-wip")
            self.assertEqual(data.read_text(encoding="utf-8"), "only copy\n")

    def test_regenerable_file_patterns_never_match_directories_or_symlinks(self):
        from factonio.repos import worktrees

        for rel in ("uv.lock/", "x.pyc/", ".coverage/", ".DS_Store/", "pkg/uv.lock/"):
            self.assertFalse(worktrees._is_regenerable_ignored(rel), rel)
        self.assertTrue(worktrees._is_regenerable_ignored("uv.lock"))
        self.assertTrue(worktrees._is_regenerable_ignored("__pycache__/"))
        with isolated_hermes_home() as home:
            wt = Path(home) / "wt-symlink"
            (wt / "target").mkdir(parents=True)
            (wt / "uv.lock").symlink_to(wt / "target")
            self.assertFalse(worktrees._is_regenerable_ignored("uv.lock", wt))
            (wt / "uv.lock").unlink()
            (wt / "uv.lock").symlink_to(wt / "README")
            (wt / "README").write_text("x", encoding="utf-8")
            self.assertFalse(worktrees._is_regenerable_ignored("uv.lock", wt))
            (wt / "uv.lock").unlink()
            (wt / "uv.lock").write_text("version = 1\n", encoding="utf-8")
            self.assertTrue(worktrees._is_regenerable_ignored("uv.lock", wt))

    def test_match_regenerable_ignored_is_pure_and_segment_aware(self):
        from factonio.repos import worktrees

        match = worktrees._match_regenerable_ignored
        for name in ("target", ".next", ".nuxt", ".turbo", ".gradle", ".kotlin", ".svelte-kit", ".parcel-cache", ".cache",
                     "coverage", "htmlcov", ".nox", ".zig-cache", "zig-out", ".dart_tool", ".angular", ".vite",
                     "__pycache__", "node_modules", "pkg.egg-info"):
            self.assertEqual(match(f"{name}/"), ("dir", (name,)), name)
            self.assertEqual(match(f"apps/web/{name}/"), ("dir", ("apps", "web", name)), name)
            self.assertEqual(match(f"{name}/sub/file.bin"), ("dir", (name,)), name)
            # A non-directory leaf (regular file or symlink, reported without "/") never matches.
            self.assertIsNone(match(name), name)
            self.assertIsNone(match(f"apps/{name}"), name)
        for name in ("tsconfig.tsbuildinfo", ".eslintcache", ".stylelintcache", "x.pyc", ".coverage", "uv.lock"):
            self.assertEqual(match(name), ("file", (name,)), name)
            self.assertEqual(match(f"apps/web/{name}"), ("file", ("apps", "web", name)), name)
            self.assertIsNone(match(f"{name}/"), name)
        for rel in (".env", ".env.local", "app.sqlite", "data.db", "dump.sql", "local-data/", "", "/", "../target/",
                    "./.next/", "a/../target/", "tsconfig.tsbuildinfo/", "fake.tsbuildinfo/"):
            self.assertIsNone(match(rel), rel)

    def test_regenerable_guard_never_follows_symlinks(self):
        from factonio.repos import worktrees

        with isolated_hermes_home() as home:
            wt = Path(home) / "wt"
            ext = Path(home) / "ext"
            (ext / "target").mkdir(parents=True)
            (ext / "secret.txt").write_text("s", encoding="utf-8")
            (wt / "apps" / "web" / ".next").mkdir(parents=True)
            (wt / "target").mkdir()
            (wt / "tsconfig.tsbuildinfo").write_text("{}", encoding="utf-8")
            (wt / ".nuxt").symlink_to(ext, target_is_directory=True)
            (wt / ".eslintcache").symlink_to(ext / "secret.txt")
            (wt / "link").symlink_to(ext, target_is_directory=True)
            (wt / "coverage").write_text("not a dir", encoding="utf-8")
            (wt / "real.tsbuildinfo").mkdir()
            ok = worktrees._is_regenerable_ignored
            for rel in ("apps/web/.next/", "target/", "tsconfig.tsbuildinfo"):
                self.assertTrue(ok(rel, wt), rel)
            (wt / "target" / ".eslintcache").symlink_to(ext / "secret.txt")
            (wt / "target" / "sub").symlink_to(ext, target_is_directory=True)
            (wt / "target" / "real").mkdir()
            (wt / "target" / "real" / "obj.o").write_text("o", encoding="utf-8")
            self.assertTrue(ok("target/real/obj.o", wt))
            # Components AFTER an earlier matched regenerable prefix are validated too.
            for rel in (".nuxt/", ".nuxt", ".eslintcache", "link/target/", "coverage/", "real.tsbuildinfo",
                        "missing/.next/", "target", "target/.eslintcache", "target/sub", "target/sub/",
                        "target/sub/secret.txt", "target/sub/target/", "target/real/obj.o/", "target/missing"):
                self.assertFalse(ok(rel, wt), rel)

    def test_deep_regenerable_guard_rejects_anything_but_plain_dirs_and_files_below_an_opaque_dir(self):
        from factonio.repos import worktrees

        with isolated_hermes_home() as home:
            wt = Path(home) / "wt"
            (wt / "dist" / "a" / "b").mkdir(parents=True)
            (wt / "dist" / "a" / "b" / "x.whl").write_text("w", encoding="utf-8")
            (wt / "dist" / "f.txt").write_text("f", encoding="utf-8")
            for deep in (False, True):
                self.assertTrue(worktrees._is_regenerable_ignored("dist/", wt, deep), deep)
            bad = wt / "dist" / "a" / "b" / "bad"
            cases = [("file symlink", lambda: bad.symlink_to(wt / "dist" / "f.txt")),
                     ("dangling symlink", lambda: bad.symlink_to(wt / "missing")),
                     ("dir symlink", lambda: bad.symlink_to(wt / "dist" / "a", target_is_directory=True)),
                     ("fifo", lambda: os.mkfifo(bad))]
            if os.geteuid() != 0:
                cases.append(("unlistable dir", lambda: (bad.mkdir(), bad.chmod(0))))
            for label, make in cases:
                with self.subTest(label):
                    make()
                    try:
                        self.assertTrue(worktrees._is_regenerable_ignored("dist/", wt), label)  # shallow: unchanged
                        self.assertFalse(worktrees._is_regenerable_ignored("dist/", wt, deep=True), label)
                        self.assertFalse(worktrees._is_real_tree("dist/a/", wt), label)
                        self.assertTrue(worktrees._is_real_tree("dist/f.txt", wt), label)
                    finally:
                        if bad.is_dir() and not bad.is_symlink():
                            bad.chmod(0o755)
                            bad.rmdir()
                        else:
                            bad.unlink()
            self.assertTrue(worktrees._is_real_tree("dist/", wt))

    def test_deep_regenerable_guard_fails_closed_when_a_queued_dir_is_swapped_for_a_symlink(self):
        from factonio.repos import worktrees

        def open_fds() -> int:
            return len(os.listdir("/dev/fd"))

        with isolated_hermes_home() as home:
            wt, outside = Path(home) / "wt", Path(home) / "outside"
            (wt / "dist" / "a" / "b").mkdir(parents=True)
            (wt / "dist" / "a" / "b" / "x.whl").write_text("w", encoding="utf-8")
            outside.mkdir()
            (outside / "secret.db").write_text("s", encoding="utf-8")
            before = open_fds()
            self.assertTrue(worktrees._is_real_tree("dist/", wt))
            self.assertEqual(open_fds(), before)
            real_list = worktrees._plain_subdirs

            def list_then_swap(fd: int):
                names = real_list(fd)
                if names == ["a"]:  # dist/a is queued: replace it with a symlink before it is opened
                    (wt / "dist" / "a").rename(Path(home) / "moved")
                    (wt / "dist" / "a").symlink_to(outside, target_is_directory=True)
                return names

            with mock.patch.object(worktrees, "_plain_subdirs", list_then_swap):
                self.assertFalse(worktrees._is_real_tree("dist/", wt))
            self.assertEqual(open_fds(), before)
            self.assertFalse(worktrees._is_real_tree("dist/a/", wt))  # a symlinked chain component
            (wt / "dist" / "a").unlink()
            (Path(home) / "moved").rename(wt / "dist" / "a")
            os.mkfifo(wt / "dist" / "a" / "b" / "fifo")  # fail mid-depth with several levels open
            self.assertFalse(worktrees._is_real_tree("dist/", wt))
            self.assertEqual(open_fds(), before)

    def test_polyglot_regenerable_outputs_are_safe_and_pruned(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _exclude(paths["main"], "target/", ".next/", ".turbo/", "coverage/", "*.tsbuildinfo", ".eslintcache",
                     ".stylelintcache", "zig-out/", ".dart_tool/")
            wt = paths["merged"]
            for rel in ("target/debug/app", "apps/web/.next/cache/x", "packages/ui/.turbo/log", "coverage/lcov.info",
                        "zig-out/bin/z", "mobile/.dart_tool/pkg", "tsconfig.tsbuildinfo", "apps/web/tsconfig.tsbuildinfo",
                        ".eslintcache", ".stylelintcache"):
                (wt / rel).parent.mkdir(parents=True, exist_ok=True)
                (wt / rel).write_text("regen\n", encoding="utf-8")

            inv = repos._dirty_inventory(wt)
            self.assertEqual((inv["dirty"], inv["tracked"], inv["ignored_data"]), ("clean", [], []), inv)
            by_name = {Path(w["path"]).name: w for w in self._audit(paths)["worktrees"]}
            self.assertEqual((by_name["merged"]["dirty"], by_name["merged"]["bucket"]), ("clean", "safe"))

            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            self.assertIn("merged", {Path(r["path"]).name for r in res["removed"]})
            self.assertFalse(wt.exists())
            self.assertNotIn(str(wt), _worktree_paths(paths["main"]))

    def _assert_held_and_survives(self, paths: dict[str, Path], wt: Path, keep: dict[Path, str]) -> None:
        from factonio import repos

        by_name = {Path(w["path"]).name: w for w in self._audit(paths)["worktrees"]}
        self.assertEqual(by_name[wt.name]["bucket"], "hold-wip", by_name[wt.name])
        with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
            res = repos.prune_safe_worktrees(str(paths["main"]))
        self.assertNotIn(wt.name, {Path(r["path"]).name for r in res["removed"]})
        self.assertEqual({Path(h["path"]).name: h for h in res["held"]}[wt.name]["bucket"], "hold-wip")
        for path, content in keep.items():
            self.assertEqual(path.read_text(encoding="utf-8"), content, path)

    def test_polyglot_lookalikes_symlinks_and_local_data_hold_worktree(self):
        from factonio import repos

        cases = {
            "local-data": (".env.local", "app.sqlite"),
            "dir-lookalike": ("tsconfig.tsbuildinfo/", ".eslintcache/", ".stylelintcache/"),
            "symlink-dir": (".next",),
            "symlink-file": (".eslintcache",),
            "symlink-ancestor": ("link",),
        }
        for case, expected in cases.items():
            with self.subTest(case=case), isolated_hermes_home() as home:
                paths = _build_fixture(home)
                _exclude(paths["main"], ".env.*", "*.sqlite", "*.tsbuildinfo", ".eslintcache", ".stylelintcache",
                         ".next", "target", "link")
                wt = paths["merged"]
                ext = Path(home) / "ext"
                (ext / "target").mkdir(parents=True)
                secret = ext / "secret.txt"
                secret.write_text("only copy\n", encoding="utf-8")
                keep = {secret: "only copy\n"}
                if case == "local-data":
                    for name in expected:
                        (wt / name).write_text("only copy\n", encoding="utf-8")
                        keep[wt / name] = "only copy\n"
                elif case == "dir-lookalike":
                    for name in expected:
                        (wt / name).mkdir()
                        (wt / name / "data.txt").write_text("only copy\n", encoding="utf-8")
                        keep[wt / name / "data.txt"] = "only copy\n"
                elif case == "symlink-dir":
                    (wt / ".next").symlink_to(ext, target_is_directory=True)
                elif case == "symlink-file":
                    (wt / ".eslintcache").symlink_to(secret)
                else:
                    (wt / "link").symlink_to(ext, target_is_directory=True)
                inv = repos._dirty_inventory(wt)
                self.assertTrue(inv["dirty"].startswith("wip:"), inv)
                self.assertEqual(sorted(inv["ignored_data"]), sorted(expected), inv)
                self._assert_held_and_survives(paths, wt, keep)
                self.assertTrue((ext / "target").is_dir())

    def test_tracked_edit_inside_regenerable_dir_holds_worktree(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            wt = paths["merged"]
            (paths["main"] / "coverage").mkdir()
            _commit(paths["main"], "coverage/README", "tracked\n")
            _git(wt, "merge", "-q", "--ff-only", "main")
            _git(paths["main"], "push", "-q", "origin", "main")
            _git(wt, "push", "-q", "origin", "HEAD:feat-merged")
            _git(paths["main"], "fetch", "-q", str(paths["origin"]), "+refs/heads/*:refs/remotes/origin/*")
            (wt / "coverage" / "README").write_text("edited\n", encoding="utf-8")
            _exclude(paths["main"], "coverage/")

            inv = repos._dirty_inventory(wt)
            self.assertEqual((inv["dirty"], inv["tracked"]), ("wip:1", ["coverage/README"]), inv)
            self._assert_held_and_survives(paths, wt, {wt / "coverage" / "README": "edited\n"})

    def test_symlink_beneath_real_regenerable_dir_holds_worktree(self):
        from factonio import repos

        for case in ("eslintcache-file", "dir-after-prefix"):
            with self.subTest(case=case), isolated_hermes_home() as home:
                paths = _build_fixture(home)
                wt = paths["merged"]
                (paths["main"] / "target").mkdir()
                _commit(paths["main"], "target/README", "tracked\n")
                _git(wt, "merge", "-q", "--ff-only", "main")
                _git(paths["main"], "push", "-q", "origin", "main")
                _git(wt, "push", "-q", "origin", "HEAD:feat-merged")
                _git(paths["main"], "fetch", "-q", str(paths["origin"]), "+refs/heads/*:refs/remotes/origin/*")
                _exclude(paths["main"], "target/*", "!target/README")
                ext = Path(home) / "ext"
                (ext / "target").mkdir(parents=True)
                secret = ext / "secret.txt"
                secret.write_text("only copy\n", encoding="utf-8")
                if case == "eslintcache-file":
                    link, expected = wt / "target" / ".eslintcache", "target/.eslintcache"
                    link.symlink_to(secret)
                else:
                    link, expected = wt / "target" / "cache", "target/cache"
                    link.symlink_to(ext, target_is_directory=True)

                inv = repos._dirty_inventory(wt)
                self.assertEqual((inv["dirty"], inv["ignored_data"]), ("wip:1", [expected]), inv)
                self._assert_held_and_survives(paths, wt, {secret: "only copy\n"})
                self.assertTrue(link.is_symlink())

    def test_tracked_uv_lock_edit_still_holds_worktree(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            wt = paths["merged"]
            _commit(paths["main"], "uv.lock", "version = 1\n")
            _git(wt, "merge", "-q", "--ff-only", "main")
            _git(paths["main"], "push", "-q", "origin", "main")
            _git(wt, "push", "-q", "origin", "HEAD:feat-merged")
            _git(paths["main"], "fetch", "-q", str(paths["origin"]), "+refs/heads/*:refs/remotes/origin/*")
            (wt / "uv.lock").write_text("version = 2\n", encoding="utf-8")

            inv = repos._dirty_inventory(wt)
            self.assertEqual((inv["dirty"], inv["tracked"]), ("wip:1", ["uv.lock"]), inv)
            by_name = {Path(w["path"]).name: w for w in self._audit(paths)["worktrees"]}
            self.assertEqual(by_name["merged"]["bucket"], "hold-wip", by_name["merged"])

            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            self.assertNotIn("merged", {Path(r["path"]).name for r in res["removed"]})
            self.assertEqual({Path(h["path"]).name: h for h in res["held"]}["merged"]["bucket"], "hold-wip")
            self.assertEqual((wt / "uv.lock").read_text(encoding="utf-8"), "version = 2\n")

    def _add_nested(self, paths: dict[str, Path]) -> tuple[Path, Path]:
        """Clean merged ``nest`` worktree with a second registered worktree ``nest/child`` inside it."""
        parent = paths["main"].parent.parent / "wt" / "nest"
        _git(paths["main"], "worktree", "add", "-q", "-b", "feat-nest", str(parent), "main")
        child = parent / "child"
        _git(paths["main"], "worktree", "add", "-q", "-b", "feat-nest-child", str(child), "main")
        return parent, child

    def _assert_nest_survives(self, res, paths, parent: Path, child: Path, readme: str = "hello") -> None:
        removed = {r["path"] for r in res["removed"]}
        self.assertNotIn(str(parent), removed)
        self.assertNotIn(str(child), removed)
        self.assertTrue(parent.is_dir() and child.is_dir())
        registered = _worktree_paths(paths["main"])
        self.assertIn(str(parent), registered)
        self.assertIn(str(child), registered)
        self.assertEqual((child / "README.md").read_text(encoding="utf-8"), readme)
        held = {h["path"]: h for h in res["held"]}
        self.assertNotEqual(held[str(parent)]["bucket"], "safe")
        # Unrelated safe worktrees are still pruned.
        self.assertIn(str(paths["scratch"]), removed)

    def test_parent_of_held_nested_worktree_is_never_safe_or_pruned(self):
        from factonio import repos
        from hermes_cli.kanban_db_connect import connect_closing

        variants = {
            "hold-wip": "hold-wip", "hold-active-card": "hold-active-card", "locked": "review", "review": "review",
        }
        for variant, child_bucket in variants.items():
            with self.subTest(variant=variant), isolated_hermes_home() as home:
                paths = _build_fixture(home)
                db = home / "kanban.db"
                _seed_cards(db, paths)
                parent, child = self._add_nested(paths)
                readme = "hello"
                if variant == "hold-wip":
                    readme = "irreplaceable child edit"
                    (child / "README.md").write_text(readme, encoding="utf-8")
                elif variant == "hold-active-card":
                    with connect_closing(db_path=db) as conn:
                        conn.execute(
                            "INSERT INTO tasks (id, title, assignee, status, workspace_path, created_at)"
                            " VALUES ('t_child', 't', 'factonio', 'running', ?, 0)",
                            (str(child),),
                        )
                        conn.commit()
                elif variant == "locked":
                    _git(paths["main"], "worktree", "lock", "--reason", "operator hold", str(child))
                else:
                    _commit(child, "child-only.txt", "unmerged")

                by_path = {w["path"]: w for w in self._audit(paths)["worktrees"]}
                self.assertEqual(by_path[str(child)]["bucket"], child_bucket, by_path[str(child)])
                p = by_path[str(parent)]
                expected_parent = "hold-active-card" if variant == "hold-active-card" else "review"
                self.assertEqual(p["bucket"], expected_parent, p)
                if variant == "hold-active-card":
                    self.assertIn("t_child", p["hold_reason"])
                else:
                    self.assertIn("nested", p["hold_reason"])
                    self.assertIn(str(child), p["hold_reason"])

                with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                    res = repos.prune_safe_worktrees(str(paths["main"]))
                self._assert_nest_survives(res, paths, parent, child, readme)
                if variant == "review":
                    self.assertEqual((child / "child-only.txt").read_text(encoding="utf-8"), "unmerged")

    def test_prune_holds_parent_when_nested_worktree_added_after_audit(self):
        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _seed_cards(home / "kanban.db", paths)
            parent = paths["merged"]
            child = parent / "late-child"

            def add_child() -> None:
                _git(paths["main"], "worktree", "add", "-q", "-b", "feat-late-child", str(child), "main")
                (child / "README.md").write_text("late edit", encoding="utf-8")

            res = self._prune_with_post_audit_hook(paths, add_child)
            held = {h["path"]: h for h in res["held"]}
            self.assertEqual(held[str(parent)]["bucket"], "review", held[str(parent)])
            self.assertIn(str(child), held[str(parent)]["hold_reason"])
            self.assertEqual((child / "README.md").read_text(encoding="utf-8"), "late edit")
            self.assertEqual((parent / "merged.txt").read_text(encoding="utf-8"), "m" * 4096)
            self.assertIn(str(child), _worktree_paths(paths["main"]))

    def test_active_card_workspace_nested_inside_worktree_holds_it(self):
        from factonio import repos
        from hermes_cli.kanban_db_connect import connect_closing

        for when in ("before-audit", "after-audit", "via-symlink"):
            with self.subTest(when=when), isolated_hermes_home() as home:
                paths = _build_fixture(home)
                db = home / "kanban.db"
                _seed_cards(db, paths)
                parent = paths["merged"]
                ws = parent / "cards" / "t_nested"
                ws.mkdir(parents=True)
                (ws / "notes.md").write_text("card scratch", encoding="utf-8")
                claimed = ws
                if when == "via-symlink":
                    alias = home / "alias"
                    alias.symlink_to(parent, target_is_directory=True)
                    claimed = alias / "cards" / "t_nested"

                def claim(db=db, claimed=claimed) -> None:
                    with connect_closing(db_path=db) as conn:
                        conn.execute(
                            "INSERT INTO tasks (id, title, assignee, status, workspace_path, created_at)"
                            " VALUES ('t_nested', 't', 'factonio', 'running', ?, 0)",
                            (str(claimed),),
                        )
                        conn.commit()

                if when == "after-audit":
                    self.assertEqual(
                        {w["path"]: w for w in self._audit(paths)["worktrees"]}[str(parent)]["bucket"], "safe"
                    )
                    res = self._prune_with_post_audit_hook(paths, claim)
                else:
                    claim()
                    audited = {w["path"]: w for w in self._audit(paths)["worktrees"]}[str(parent)]
                    self.assertEqual(audited["bucket"], "hold-active-card", audited)
                    self.assertIn("t_nested", audited["hold_reason"])
                    with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                        res = repos.prune_safe_worktrees(str(paths["main"]))
                held = {h["path"]: h for h in res["held"]}
                self.assertEqual(held[str(parent)]["bucket"], "hold-active-card", held[str(parent)])
                self.assertIn("t_nested", held[str(parent)]["hold_reason"])
                self.assertEqual((ws / "notes.md").read_text(encoding="utf-8"), "card scratch")
                self.assertEqual((parent / "merged.txt").read_text(encoding="utf-8"), "m" * 4096)
                self.assertIn(str(parent), _worktree_paths(paths["main"]))

    def test_nested_unregistered_git_repo_holds_worktree(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            nested = paths["merged"] / "vendor" / "lib"
            nested.mkdir(parents=True)
            _git(nested, "init", "-q", "-b", "main")
            _commit(nested, "local.txt", "only copy")
            (nested / "local.txt").write_text("uncommitted", encoding="utf-8")

            audited = {w["path"]: w for w in self._audit(paths)["worktrees"]}[str(paths["merged"])]
            self.assertNotEqual(audited["bucket"], "safe", audited)
            self.assertIn("vendor/lib", audited["hold_reason"])
            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            self.assertNotIn(str(paths["merged"]), {r["path"] for r in res["removed"]})
            self.assertEqual((nested / "local.txt").read_text(encoding="utf-8"), "uncommitted")

    def test_fallback_rmtree_refuses_leftovers_containing_registered_worktree(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            real_run_git = repos._run_git
            target = paths["scratch"]
            child = target / "child"

            def deregister_leaving_nested(args: list[str], **kw: Any):
                if args[:2] == ["worktree", "remove"] and Path(args[-1]) == target:
                    # A nested worktree appears at the removal boundary; git then drops only the parent's admin dir.
                    real_run_git(["worktree", "add", "-q", "-b", "feat-boundary", str(child), "main"], cwd=paths["main"])
                    (child / "README.md").write_text("boundary edit", encoding="utf-8")
                    admin = Path(_git(paths["main"], "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
                    shutil.rmtree(admin / "worktrees" / "scratch")
                    return subprocess.CompletedProcess(args, 1, "", "error: failed to delete: Directory not empty")
                return real_run_git(args, **kw)

            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok), \
                    mock.patch.object(repos, "_run_git", side_effect=deregister_leaving_nested):
                res = repos.prune_safe_worktrees(str(paths["main"]))
            self.assertNotIn(str(target), {r["path"] for r in res["removed"]})
            self.assertEqual((child / "README.md").read_text(encoding="utf-8"), "boundary edit")
            self.assertIn(str(child), _worktree_paths(paths["main"]))
            held = {h["path"]: h for h in res["held"]}
            self.assertEqual(held[str(target)]["bucket"], "review", held[str(target)])
            self.assertIn(str(child), held[str(target)]["hold_reason"])

    def test_parse_status_z_handles_renames_and_spaces(self):
        from factonio.repos import parse_status_z

        raw = "R  new name.py\0old name.py\0 M a.txt\0?? dir/x y.txt\0!! .env\0"
        self.assertEqual(
            parse_status_z(raw),
            [("R ", "new name.py"), (" M", "a.txt"), ("??", "dir/x y.txt"), ("!!", ".env")],
        )

    def test_unknown_repo_spec_raises(self):
        from factonio.repos import RepoNotFoundError, audit_worktrees

        with isolated_hermes_home() as home:
            with self.assertRaises(RepoNotFoundError):
                audit_worktrees(str(home / "missing-dir"))


class TestWorktreesCli(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, GIT_ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_cli_read_only_json_text_and_prune(self):
        from factonio import repos

        with isolated_hermes_home() as home:
            paths = _build_fixture(home)
            _seed_cards(home / "kanban.db", paths)
            repos.add_repo("acme/api", local_path=str(paths["main"]), clone=False, inspect_remote=False)
            run = _cli()
            before = _worktree_paths(paths["main"])
            with mock.patch.object(repos, "_run_gh", side_effect=_gh_ok):
                code, out, _ = run("worktrees", "--json")
                self.assertEqual(code, 0)
                data = json.loads(out)
                self.assertEqual(data["summary"]["by_bucket"]["safe"], 4)
                self.assertEqual(_worktree_paths(paths["main"]), before)

                code, out, _ = run("worktrees", "acme/api", "--base", "origin/main")
                self.assertEqual(code, 0)
                self.assertIn("hold-wip", out)
                self.assertIn("Reclaimable with --prune-safe", out)
                self.assertEqual(_worktree_paths(paths["main"]), before)

                code, out, _ = run("worktrees", "acme-api", "--prune-safe")
                self.assertEqual(code, 0)
                self.assertIn("Reclaimed", out)
                self.assertIn("Held", out)
            self.assertEqual(len(before) - len(_worktree_paths(paths["main"])), 4)

            code, out, _ = run("--json", "worktrees", "nope/missing")
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out)["ok"])

            code, out, _ = run()
            self.assertIn("worktrees", out)


def _strip_fixture(home: Path) -> dict[str, Path]:
    """Registered-style main checkout plus ``idle``, ``locked`` and ``card`` linked worktrees, each holding a
    regenerable ``node_modules/`` and ``__pycache__/``, non-regenerable ignored ``.env`` data, an untracked file, a
    tracked edit and an ignored ``build`` symlink to outside data."""
    main = home / "repo"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _commit(main, "README.md", "hello")
    _exclude(main, "node_modules/", "__pycache__/", ".env", "build")
    outside = home / "outside"
    _write_tree(outside, {"keep.txt": 7})
    paths = {"main": main, "outside": outside}
    for name in ("idle", "locked", "card"):
        path = home / "wt" / name
        _git(main, "worktree", "add", "-q", "-b", f"feat-{name}", str(path), "main")
        paths[name] = path
    _git(main, "worktree", "lock", str(paths["locked"]))
    for path in (main, paths["idle"], paths["locked"], paths["card"]):
        _write_tree(path, {"node_modules/pkg/index.js": 300, "__pycache__/m.pyc": 200, ".env": 5, "notes.txt": 3})
        (path / "README.md").write_text("edited", encoding="utf-8")
        (path / "build").symlink_to(outside, target_is_directory=True)
    return paths


@contextlib.contextmanager
def _before_removal(swap: Callable[[], None]) -> Iterator[None]:
    """Run ``swap`` between `_strip_entry`'s scan and its `_remove_unchanged` (a racing writer)."""
    from factonio.repos import worktrees

    real = worktrees._remove_unchanged

    def racing(*args: Any) -> None:
        swap()
        real(*args)

    with mock.patch.object(worktrees, "_remove_unchanged", side_effect=racing):
        yield


def _write_tree(root: Path, files: dict[str, int]) -> None:
    for rel, size in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"x" * size)


class TestLogicalSizeAudit(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, GIT_ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_local_and_regenerable_bytes_never_follow_symlinks_and_count_a_hardlinked_inode_once(self):
        from factonio.repos.worktrees import SizeReport, _dir_size_bytes

        with isolated_hermes_home() as home:
            top, outside = home / "top", home / "outside"
            _write_tree(top, {"a.txt": 100, "node_modules/x/y.js": 200, "gen-out/z": 400, "src/gen-out/w": 30})
            _write_tree(outside, {"big": 10_000})
            os.link(top / "a.txt", top / "a-link.txt")
            os.link(top / "node_modules/x/y.js", top / "node_modules/x/y-link.js")
            (top / "ext").symlink_to(outside, target_is_directory=True)
            link = os.lstat(top / "ext").st_size
            self.assertEqual(_dir_size_bytes(top), SizeReport(100 + link + 400 + 30, 200, True))
            self.assertEqual(_dir_size_bytes(top, ["gen-out"]), SizeReport(100 + link, 200 + 400 + 30, True))
            self.assertEqual(_dir_size_bytes(top, ["src/gen-out"]), SizeReport(100 + link + 400, 200 + 30, True))
            self.assertEqual(_dir_size_bytes(top / "ext"), SizeReport(0, 0, False), "a symlinked root is never walked")

    def test_only_a_full_head_sha_reaches_the_manifest_lookup(self):
        from factonio.repos import worktrees

        with isolated_hermes_home() as home:
            _write_tree(home / "wt", {"a": 1})
            with mock.patch.object(worktrees, "_manifest_regenerable_dirs", return_value=[]) as lookup:
                for head in ("HEAD", "--output=/x", "a" * 39, None):
                    self.assertTrue(worktrees._size_fields(home / "wt", home, head)["size_exact"])
                lookup.assert_not_called()
                worktrees._size_fields(home / "wt", home, "A" * 40)
                lookup.assert_called_once_with(home, "a" * 40)

    def test_entry_and_time_caps_return_lower_bounds(self):
        from factonio.repos.worktrees import logical_size

        with isolated_hermes_home() as home:
            _write_tree(home / "top", {f"f{i}": 10 for i in range(5)})
            full = logical_size(home / "top")
            self.assertEqual((full.local, full.exact), (50, True))
            capped = logical_size(home / "top", max_entries=2)
            self.assertEqual((capped.local, capped.exact), (20, False))
            ticks = iter([0.0, 0.0, 0.0, 5.0])  # start, top directory, f0, f1
            timed = logical_size(home / "top", max_seconds=3.0, clock=lambda: next(ticks))
            self.assertEqual((timed.local, timed.exact), (10, False))
            for name in ("a", "b", "c"):
                (home / "empty" / name).mkdir(parents=True)
            late = itertools.chain([0.0] * 5, itertools.repeat(5.0))  # start, top, a, b, c: then past the deadline
            self.assertEqual(logical_size(home / "empty", max_seconds=3.0, clock=lambda: next(late)),
                             (0, 0, False), "the deadline also stops a walk of empty directories")

    @unittest.skipIf(os.geteuid() == 0, "root ignores permission bits")
    def test_an_unreadable_directory_or_entry_makes_the_size_a_lower_bound(self):
        from factonio import repos
        from factonio.repos import worktrees
        from factonio.repos.worktrees import logical_size

        with isolated_hermes_home() as home:
            _write_tree(home / "top", {"a.txt": 100, "locked/b": 50})
            (home / "top" / "locked").chmod(0o000)
            try:
                self.assertEqual(logical_size(home / "top"), worktrees.SizeReport(100, 0, False))
            finally:
                (home / "top" / "locked").chmod(0o700)
            self.assertEqual(logical_size(home / "top"), worktrees.SizeReport(150, 0, True))

            real_scandir = os.scandir

            class _Unstatable:
                def __init__(self, entry: os.DirEntry[str]) -> None:
                    self.name, self.path, self._entry = entry.name, entry.path, entry

                def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
                    if self.name == "a.txt":
                        raise PermissionError(13, "denied")
                    return self._entry.stat(follow_symlinks=follow_symlinks)

            @contextlib.contextmanager
            def scandir(path: str) -> Iterator[list[_Unstatable]]:
                with real_scandir(path) as it:
                    yield [_Unstatable(e) for e in it]

            with mock.patch.object(worktrees.os, "scandir", scandir):
                self.assertEqual(logical_size(home / "top"), worktrees.SizeReport(50, 0, False))

            paths = _strip_fixture(home)
            hidden = paths["idle"] / "node_modules" / "pkg"
            hidden.chmod(0o000)
            try:
                res = repos.audit_worktrees(str(paths["main"]), check_pr=False)
                code, out, _ = _cli()("worktrees", str(paths["main"]))
            finally:
                hidden.chmod(0o700)
            idle = next(w for w in res["worktrees"] if w["path"] == str(paths["idle"]))
            self.assertEqual((idle["size_exact"], res["summary"]["size_exact"]), (False, False))
            self.assertEqual(code, 0)
            self.assertIn(">=", out)

    def test_audit_json_and_text_report_logical_sizes(self):
        from factonio import repos
        from factonio.repos import worktrees
        from factonio.repos.worktrees import SizeReport

        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            (paths["main"] / ".factonio").mkdir()
            (paths["main"] / ".factonio" / "harness.json").write_text(
                json.dumps({"schema_version": 3, "regenerable_dirs": ["notes-out"]}), encoding="utf-8")
            _git(paths["main"], "add", "-A", ".factonio")
            _git(paths["main"], "commit", "-qm", "harness")
            _git(paths["idle"], "merge", "-q", "--ff-only", "main")
            _write_tree(paths["idle"], {"notes-out/n": 70})
            res = repos.audit_worktrees(str(paths["main"]), check_pr=False)
            idle = next(w for w in res["worktrees"] if w["path"] == str(paths["idle"]))
            self.assertEqual(idle["regenerable_bytes"], 300 + 200 + 70)
            self.assertEqual(idle["size_bytes"], idle["local_bytes"] + idle["regenerable_bytes"])
            self.assertEqual((idle["size_exact"], idle["size_basis"]), (True, "logical"))
            self.assertGreater(idle["local_bytes"], 0)
            self.assertEqual(res["summary"]["size_basis"], "logical")
            self.assertTrue(res["summary"]["size_exact"])

            with mock.patch.object(worktrees, "_dir_size_bytes", return_value=SizeReport(2048, 1024, False)):
                code, out, _ = _cli()("worktrees", str(paths["main"]))
            self.assertIn(">=3.0 KiB", out)
            self.assertIn("logical", out)
            from factonio.entrypoints import commands

            removed = {"path": "/wt", "size_human": "1.0 KiB", "method": "git", "size_exact": False}
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                commands._print_prune({"removed": [removed, {**removed, "size_exact": True}], "held": [],
                                       "errors": [], "reclaimed_human": "2.0 KiB", "reclaimed_exact": False})
                commands._print_audit({"repos": [], "summary": {
                    "count": 1, "by_bucket": {"safe": 1}, "total_human": "1.0 KiB", "size_exact": False,
                    "safe_human": "1.0 KiB", "safe_exact": False}})
            self.assertEqual([line for line in printed.getvalue().splitlines() if "1.0 KiB" in line or "2.0" in line], [
                "Removed /wt (>=1.0 KiB, git)", "Removed /wt (1.0 KiB, git)",
                "Reclaimed >=2.0 KiB from 2 worktree(s); held 0.", "1 worktrees, >=1.0 KiB total; safe=1",
                "Reclaimable with --prune-safe: >=1.0 KiB"])
            self.assertIn("hardlinks may share physical extents", out)


class TestStripRegenerable(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.dict(os.environ, GIT_ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _strip(self, paths: dict[str, Path], **kw: Any) -> dict[str, Any]:
        from factonio import repos

        return repos.strip_regenerable_worktrees(str(paths["main"]), **kw)

    def _seed_card(self, home: Path, workspace: Path) -> None:
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing(db_path=home / "kanban.db") as conn:
            conn.execute("INSERT INTO tasks (id, title, assignee, status, workspace_path, created_at)"
                         " VALUES ('t_live', 't', 'factonio', 'running', ?, 0)", (str(workspace),))
            conn.commit()

    def _untouched(self, path: Path, regenerable: bool = True) -> None:
        for rel in (".env", "notes.txt", "build/keep.txt", *(("node_modules/pkg/index.js", "__pycache__/m.pyc")
                                                            if regenerable else ())):
            self.assertTrue((path / rel).exists(), path / rel)
        self.assertEqual((path / "README.md").read_text(encoding="utf-8"), "edited")
        self.assertTrue((path / "build").is_symlink())

    def test_dry_run_then_strip_only_idle_linked_worktrees(self):
        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            self._seed_card(home, paths["card"])
            dry = self._strip(paths, dry_run=True)
            self.assertTrue(dry["ok"], dry)
            self.assertEqual(sorted((Path(s["path"]).name, s["entry"], s["bytes"]) for s in dry["stripped"]),
                             [("idle", "__pycache__/", 200), ("idle", "node_modules/", 300)])
            self.assertEqual(sorted((Path(s["path"]).name, s["reason"]) for s in dry["skipped"]),
                             [("card", "active card t_live"), ("locked", "locked (git worktree lock)")])
            self.assertEqual(dry["reclaimed_bytes"], 500)
            self._untouched(paths["idle"])

            res = self._strip(paths)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["reclaimed_bytes"], 500)
            self.assertFalse((paths["idle"] / "node_modules").exists())
            self.assertFalse((paths["idle"] / "__pycache__").exists())
            self._untouched(paths["idle"], regenerable=False)
            for name in ("main", "locked", "card"):
                self._untouched(paths[name])
            self.assertTrue((paths["outside"] / "keep.txt").is_file())

    def test_unsafe_rmtree_and_an_unreadable_board_fail_closed(self):
        import shutil as shutil_mod

        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            with mock.patch.object(shutil_mod.rmtree, "avoids_symlink_attacks", False):
                with self.assertRaisesRegex(ValueError, "symlink attacks"):
                    self._strip(paths)
            (home / "kanban.db").mkdir()  # a board that cannot be read
            res = self._strip(paths, kanban_db_path=home / "kanban.db")
            self.assertFalse(res["ok"])
            self.assertIn("idle", {Path(s["path"]).name for s in res["skipped"]})
            self._untouched(paths["idle"])

    def test_a_symlink_on_the_path_or_a_swapped_target_is_refused(self):
        from factonio.repos import worktrees

        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            wt = paths["idle"]
            (wt / "real").mkdir()
            _write_tree(wt / "real", {"node_modules/q.js": 9})
            (wt / "via").symlink_to(wt / "real", target_is_directory=True)
            size, error = worktrees._strip_entry(wt, "via/node_modules/", False)
            self.assertEqual(size, 0)
            self.assertIn("refused", error or "")
            self.assertTrue((wt / "real" / "node_modules" / "q.js").is_file())

            def swap() -> None:  # the directory is replaced between the scan and the removal
                (wt / "node_modules").rename(wt / "moved")
                (wt / "node_modules").mkdir()
                (wt / "node_modules" / "new.js").write_text("new", encoding="utf-8")

            with _before_removal(swap):
                size, error = worktrees._strip_entry(wt, "node_modules/", False)
            self.assertEqual(size, 0)
            self.assertIn("changed since it was scanned", error or "")
            self.assertTrue((wt / "node_modules" / "new.js").is_file())
            os.mkfifo(wt / "__pycache__" / "p.pyc")
            self.assertIn("refused", worktrees._strip_entry(wt, "__pycache__/p.pyc", False)[1] or "")
            self.assertEqual(worktrees._strip_entry(wt, "__pycache__/m.pyc", False), (200, None))
            self.assertFalse((wt / "__pycache__" / "m.pyc").exists())

    @unittest.skipIf(os.geteuid() == 0, "root ignores permission bits")
    def test_a_swapped_ancestor_or_leaf_never_has_its_permissions_changed(self):
        with isolated_hermes_home() as home:
            wt = _strip_fixture(home)["idle"]
            _write_tree(wt / "pkg", {"node_modules/a.js": 4})
            victim = home / "victim"
            _write_tree(victim, {"node_modules/sub/f": 1, "inner/f": 1})
            read_only = [victim / "node_modules" / "sub", victim / "node_modules", victim / "inner", victim]
            for path in read_only:
                path.chmod(0o500)
            try:
                self._race_ancestor_and_leaf(wt, victim)
            finally:
                for path in [*reversed(read_only), wt / "node_modules"]:
                    with contextlib.suppress(FileNotFoundError):
                        path.chmod(0o700)

    def _race_ancestor_and_leaf(self, wt: Path, victim: Path) -> None:
        from factonio.repos import worktrees

        def swap_ancestor() -> None:  # Probe 1A: pkg/ becomes a symlink to a read-only outside tree
            (wt / "pkg").rename(wt / "pkg-moved")
            (wt / "pkg").symlink_to(victim, target_is_directory=True)

        def swap_leaf() -> None:  # Probe 1B: node_modules/ is replaced by a read-only victim directory
            (wt / "node_modules").rename(wt / "nm-moved")
            for path in (victim, victim / "inner"):
                path.chmod(0o700)
            (victim / "inner").rename(wt / "node_modules")
            for path in (victim, wt / "node_modules"):
                path.chmod(0o500)

        for rel, swap, error in (("pkg/node_modules/", swap_ancestor, "refused"),
                                 ("node_modules/", swap_leaf, "changed since it was scanned")):
            with _before_removal(swap):
                self.assertIn(error, worktrees._strip_entry(wt, rel, False)[1] or "")
        for path in (victim, victim / "node_modules", victim / "node_modules" / "sub", wt / "node_modules"):
            self.assertEqual(stat.S_IMODE(os.lstat(path).st_mode), 0o500, path)
        self.assertTrue((victim / "node_modules" / "sub" / "f").is_file())
        self.assertTrue((wt / "node_modules" / "f").is_file())

    def test_a_target_replaced_while_its_descendants_are_prepared_is_refused_and_kept(self):
        from factonio import repos
        from factonio.repos import worktrees

        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            self._seed_card(home, paths["card"])  # only `idle` is stripped
            wt = paths["idle"]
            real = worktrees._owner_rwx

            def swap_during_walk(parent_fd: int, name: str, ident: tuple[int, int]) -> None:
                real(parent_fd, name, ident)
                if name == "pkg":  # a child of node_modules/: the root is replaced by a tree holding tracked data
                    (wt / "node_modules").rename(wt / "nm-moved")
                    _write_tree(wt / "node_modules", {"keep/tracked.js": 11})
                    _git(wt, "add", "-f", "node_modules/keep/tracked.js")

            with mock.patch.object(worktrees, "_owner_rwx", side_effect=swap_during_walk):
                res = repos.strip_regenerable_worktrees(str(paths["main"]))
            self.assertFalse(res["ok"], res)
            self.assertEqual([(Path(e["path"]).name, e["entry"], e["error"]) for e in res["errors"]],
                             [("idle", "node_modules/", "refused: it changed since it was scanned")])
            self.assertNotIn("node_modules/", {s["entry"] for s in res["stripped"]})
            self.assertEqual((wt / "node_modules" / "keep" / "tracked.js").read_bytes(), b"x" * 11)
            self.assertEqual(_git(wt, "ls-files", "node_modules").split(), ["node_modules/keep/tracked.js"])
            self.assertTrue((wt / "nm-moved" / "pkg" / "index.js").is_file())

    def test_a_failed_listing_leaves_no_descriptor_open(self):
        from factonio.repos import worktrees

        with isolated_hermes_home() as home:
            _write_tree(home / "top", {"a/b/c": 1})
            st = os.lstat(home / "top" / "a")
            parent = os.open(home / "top", os.O_RDONLY | os.O_DIRECTORY)
            try:
                before = len(os.listdir("/dev/fd"))
                real_listdir = os.listdir
                calls = iter([real_listdir, mock.Mock(side_effect=OSError(errno.EMFILE, "too many"))])
                with mock.patch.object(worktrees.os, "listdir", side_effect=lambda fd: next(calls)(fd)):
                    with self.assertRaises(OSError):
                        worktrees._inspected_size(parent, "a", (st.st_dev, st.st_ino))
                self.assertEqual(len(os.listdir("/dev/fd")), before)
            finally:
                os.close(parent)

    @unittest.skipIf(os.geteuid() == 0, "root ignores permission bits")
    def test_read_only_trees_are_stripped_unreadable_ones_kept_and_symlink_targets_untouched(self):
        from factonio.repos import worktrees

        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            wt, outside = paths["idle"], paths["outside"]
            _write_tree(wt / "node_modules", {"ro/deep/x.js": 5, "none/y.js": 6})
            (wt / "node_modules" / "ro" / "out").symlink_to(outside, target_is_directory=True)
            outside.chmod(0o500)
            try:
                for rel, mode in (("ro/deep", 0o500), ("ro", 0o500), ("none", 0o000)):
                    (wt / "node_modules" / rel).chmod(mode)
                for dry_run in (True, False):  # an unreadable directory cannot be inspected: kept
                    self.assertIn("Permission denied", worktrees._strip_entry(wt, "node_modules/", dry_run)[1] or "")
                self.assertTrue((wt / "node_modules" / "ro" / "deep" / "x.js").is_file())
                (wt / "node_modules" / "none").chmod(0o700)
                self.assertEqual(worktrees._strip_entry(wt, "node_modules/", False), (300 + 5 + 6 + len(str(outside)),
                                                                                       None))
                self.assertFalse((wt / "node_modules").exists())
                self.assertEqual(stat.S_IMODE(os.lstat(outside).st_mode), 0o500)
                self.assertTrue((outside / "keep.txt").is_file())
            finally:
                outside.chmod(0o700)

    def test_an_ignored_directory_holding_a_nested_repository_is_never_stripped(self):
        from factonio import repos
        from factonio.repos import worktrees

        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            wt = paths["idle"]
            _git(wt / "node_modules" / "pkg", "init", "-q")
            (wt / "__pycache__" / "sub").mkdir()
            (wt / "__pycache__" / "sub" / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")
            for dry_run in (True, False):
                res = repos.strip_regenerable_worktrees(str(paths["main"]), dry_run=dry_run)
                errors = {(Path(e["path"]).name, e["entry"]): e["error"] for e in res["errors"]}
                self.assertEqual(errors, {("idle", "node_modules/"): "refused: it holds a nested .git repository",
                                          ("idle", "__pycache__/"): "refused: it holds a nested .git repository"})
            self.assertTrue((wt / "node_modules" / "pkg" / ".git" / "HEAD").is_file())
            self.assertTrue((wt / "__pycache__" / "sub" / ".git").is_file())
            with mock.patch.object(worktrees, "_inspected_size", return_value=1):  # created after the inspection
                self.assertIn("nested .git", worktrees._strip_entry(wt, "node_modules/", False)[1] or "")
            self.assertTrue((wt / "node_modules" / "pkg" / ".git" / "HEAD").is_file())

    def _assert_stale_skipped(self, paths: dict[str, Path], name: str) -> None:
        for dry_run in (True, False):
            res = self._strip(paths, dry_run=dry_run)
            self.assertNotIn(name, {Path(s["path"]).name for s in res["stripped"]})
            self.assertIn((name, "not a live linked worktree of this checkout"),
                          [(Path(s["path"]).name, s["reason"]) for s in res["skipped"]])

    def test_a_prunable_path_inside_main_is_never_stripped(self):
        """git status in a ``.git``-less path walks up to ``main`` and would name ``main``'s ignored entries."""
        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            main, sub = paths["main"], paths["main"] / "subwt"
            _git(main, "worktree", "add", "-q", "-b", "feat-sub", str(sub), "main")
            shutil.rmtree(sub)  # prunable: its .git file is gone
            _write_tree(sub, {"node_modules/tracked.txt": 4})
            _git(main, "add", "-f", "subwt/node_modules/tracked.txt")
            _git(main, "commit", "-q", "-m", "track")
            self._assert_stale_skipped(paths, "subwt")
            self.assertTrue((sub / "node_modules" / "tracked.txt").is_file())
            self.assertEqual(_git(main, "status", "--porcelain", "--", "subwt"), "")

    def test_a_stale_path_replaced_by_a_standalone_repository_is_never_stripped(self):
        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            shutil.rmtree(paths["idle"])
            paths["idle"].mkdir()
            _git(paths["idle"], "init", "-q")
            _exclude(paths["idle"], "node_modules/")
            _write_tree(paths["idle"], {"node_modules/pkg/index.js": 300})
            card = paths["card"]  # a symlinked .git marker, even to the genuine gitdir file, is not trusted
            (card / ".git").rename(card / "gitfile")
            (card / ".git").symlink_to(card / "gitfile")
            self._assert_stale_skipped(paths, "idle")
            self._assert_stale_skipped(paths, "card")
            for path in (paths["idle"], card):
                self.assertTrue((path / "node_modules" / "pkg" / "index.js").is_file())

    def test_a_cr_in_an_ignored_name_never_aliases_a_tracked_lf_name(self):
        """``git status -z`` read in text mode turns ``foo\\r.pyc`` into the tracked ``foo\\n.pyc``."""
        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            wt = paths["idle"]
            _exclude(paths["main"], "*.pyc")
            tracked = {"foo\n.pyc": 4, "dir\n/node_modules/tracked.txt": 5}
            _write_tree(wt, {**tracked, "foo\r.pyc": 6, "dir\r/node_modules/junk.js": 7})
            _git(wt, "add", "-f", "--", *tracked)
            _git(wt, "commit", "-q", "-m", "track lf names")
            for dry_run in (True, False):
                res = self._strip(paths, dry_run=dry_run)
                self.assertTrue(res["ok"], res)
                entries = {s["entry"] for s in res["stripped"] if s["path"] == str(wt)}
                self.assertLessEqual({"foo\r.pyc", "dir\r/node_modules/"}, entries)
                self.assertFalse(entries & {"foo\n.pyc", "dir\n/node_modules/"})
                for rel in tracked:
                    self.assertTrue((wt / rel).is_file(), rel)
            self.assertFalse((wt / "foo\r.pyc").exists())
            self.assertFalse((wt / "dir\r" / "node_modules").exists())
            self.assertEqual(_git(wt, "status", "--porcelain", "--", "foo\n.pyc", "dir\n"), "")

    def test_a_git_status_timeout_fails_closed_and_never_aborts_the_strip(self):
        from factonio import repos

        real_run = subprocess.run

        def slow_status(argv: list[str], **kw: Any) -> Any:
            if "status" in argv and kw.get("cwd") == str(paths["idle"]):
                raise subprocess.TimeoutExpired(argv, 30)
            return real_run(argv, **kw)

        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            with mock.patch.object(subprocess, "run", side_effect=slow_status):
                self.assertEqual(repos._dirty_inventory(paths["idle"])["dirty"], "wip:?")
                res = self._strip(paths)
            self.assertIn(("idle", "git status failed"), [(Path(s["path"]).name, s["reason"]) for s in res["skipped"]])
            self.assertIn("card", {Path(s["path"]).name for s in res["stripped"]})
            self._untouched(paths["idle"])

    def test_an_ignored_directory_holding_a_bare_repository_is_never_stripped(self):
        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            wt = paths["idle"]
            _git(wt, "init", "-q", "--bare", str(wt / "node_modules" / "history.git"))
            for dry_run in (True, False):
                res = self._strip(paths, dry_run=dry_run)
                errors = {e["entry"]: e["error"] for e in res["errors"] if e["path"] == str(wt)}
                self.assertEqual(errors, {"node_modules/": "refused: it holds a nested bare Git repository"})
            self.assertTrue((wt / "node_modules" / "history.git" / "HEAD").is_file())
            self.assertTrue((wt / "node_modules" / "pkg" / "index.js").is_file())

    def test_an_entry_or_descendant_on_another_filesystem_is_never_stripped(self):
        from factonio.repos import worktrees

        real_lstat = os.lstat
        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            wt = paths["idle"]
            _write_tree(wt, {"node_modules/mnt/data.bin": 8})
            for mounted in ("mnt", "node_modules"):

                def lstat(path: Any, *args: Any, _mounted: str = mounted, **kw: Any) -> os.stat_result:
                    st = real_lstat(path, *args, **kw)
                    if path != _mounted:
                        return st
                    return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1, st.st_nlink, st.st_uid, st.st_gid,
                                           st.st_size, int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))

                with self.subTest(mounted=mounted), mock.patch.object(worktrees.os, "lstat", side_effect=lstat):
                    for dry_run in (True, False):
                        self.assertEqual(worktrees._strip_entry(wt, "node_modules/", dry_run),
                                         (0, "refused: it crosses a filesystem mount boundary"))
                    self.assertTrue((wt / "node_modules" / "mnt" / "data.bin").is_file())
                    self.assertTrue((wt / "node_modules" / "pkg" / "index.js").is_file())

    def test_an_entry_below_a_mounted_ancestor_directory_is_never_stripped(self):
        from factonio.repos import worktrees

        real_lstat, real_fstat = os.lstat, os.fstat
        with isolated_hermes_home() as home:
            wt = _strip_fixture(home)["idle"]
            _write_tree(wt / "mnt", {"node_modules/pkg.js": 4, "a.pyc": 3})
            mounted = {real_lstat(p).st_ino for p in (wt / "mnt", *(wt / "mnt").rglob("*"))}

            def shifted(st: os.stat_result) -> os.stat_result:  # `mnt/` and all below it on another device
                if st.st_ino not in mounted:
                    return st
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1, st.st_nlink, st.st_uid, st.st_gid,
                                       st.st_size, int(st.st_atime), int(st.st_mtime), int(st.st_ctime)))

            with mock.patch.object(worktrees.os, "lstat", side_effect=lambda *a, **kw: shifted(real_lstat(*a, **kw))), \
                    mock.patch.object(worktrees.os, "fstat", side_effect=lambda fd: shifted(real_fstat(fd))):
                for rel in ("mnt/node_modules/", "mnt/a.pyc"):
                    for dry_run in (True, False):
                        self.assertEqual(worktrees._strip_entry(wt, rel, dry_run),
                                         (0, "refused: it crosses a filesystem mount boundary"), (rel, dry_run))
            self.assertTrue((wt / "mnt" / "node_modules" / "pkg.js").is_file())
            self.assertTrue((wt / "mnt" / "a.pyc").is_file())

    def test_a_failure_once_deletion_began_is_reported_as_possibly_partial(self):
        from factonio.repos import worktrees

        with isolated_hermes_home() as home:
            wt = _strip_fixture(home)["idle"]
            real_rmdir = os.rmdir

            def busy_rmdir(path: Any, *args: Any, **kw: Any) -> None:
                if path == "node_modules":
                    raise OSError(errno.EBUSY, "Device or resource busy")
                real_rmdir(path, *args, **kw)

            with mock.patch.object(worktrees.os, "rmdir", side_effect=busy_rmdir):
                self.assertEqual(worktrees._strip_entry(wt, "node_modules/", False),
                                 (0, "removal failed, entry may be partly deleted: Device or resource busy"))
            self.assertEqual(os.listdir(wt / "node_modules"), [])

    def _strip_locking(self, paths: dict[str, Path], lock_self: bool) -> tuple[dict[str, Any], Path]:
        """Strip while ``git worktree lock`` hits the first worktree inventoried (``lock_self``, once it still holds
        ``node_modules/``) or the other idle one."""
        from factonio import repos

        pair = {str(paths["idle"]): paths["card"], str(paths["card"]): paths["idle"]}
        real = repos._dirty_inventory
        locked: list[Path] = []

        def lock_then_inventory(wt: Path) -> dict[str, Any]:
            if not locked and (not lock_self or (wt / "node_modules").exists()):
                locked.append(wt if lock_self else pair[str(wt)])
                _git(paths["main"], "worktree", "lock", str(locked[0]))
            return real(wt)

        with mock.patch.object(repos, "_dirty_inventory", side_effect=lock_then_inventory):
            return self._strip(paths), locked[0]

    def test_a_worktree_locked_during_the_run_is_never_stripped(self):
        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            for lock_self in (False, True):
                with self.subTest(lock_self=lock_self):
                    res, locked = self._strip_locking(paths, lock_self)
                    self.assertIn((locked.name, "locked (git worktree lock)"),
                                  [(Path(s["path"]).name, s["reason"]) for s in res["skipped"]])
                    self.assertNotIn(str(locked), {s["path"] for s in res["stripped"]})
                    self._untouched(locked)
                    _git(paths["main"], "worktree", "unlock", str(locked))

    def test_a_worktree_that_cannot_be_inspected_is_skipped_and_the_run_goes_on(self):
        from factonio.repos import worktrees

        real = worktrees._linked_worktree_admin_dir

        def unreadable(wt: Path, main: Path) -> Any:
            if wt.name == "idle":
                raise PermissionError(errno.EACCES, "Permission denied")
            return real(wt, main)

        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            with mock.patch.object(worktrees, "_linked_worktree_admin_dir", side_effect=unreadable):
                res = self._strip(paths)
            self.assertIn(("idle", "could not be inspected (Permission denied)"),
                          [(Path(s["path"]).name, s["reason"]) for s in res["skipped"]])
            self.assertIn("card", {Path(s["path"]).name for s in res["stripped"]})
            self._untouched(paths["idle"])
            with mock.patch.object(worktrees, "_linked_worktree_admin_dir", side_effect=AssertionError("inspected")):
                self.assertEqual(worktrees._strip_target({"path": str(paths["locked"]), "locked": True}, paths["main"],
                                                         set(), (None, False), []), (None, "locked (git worktree lock)"))

    def test_cli_rejects_combinations_and_reports_text(self):
        with isolated_hermes_home() as home:
            paths = _strip_fixture(home)
            run = _cli()
            code, out, _ = run("--json", "worktrees", str(paths["main"]), "--strip-regenerable", "--prune-safe")
            self.assertEqual(code, 1)
            self.assertIn("cannot be combined", json.loads(out)["error"])
            code, _, err = run("worktrees", str(paths["main"]), "--prune-safe", "--dry-run")
            self.assertEqual(code, 1)
            self.assertIn("--dry-run only applies", err)
            code, out, _ = run("worktrees", str(paths["main"]), "--strip-regenerable", "--dry-run")
            self.assertEqual(code, 0)
            self.assertIn("Would strip", out)
            self.assertTrue((paths["idle"] / "node_modules").is_dir())
            code, out, _ = run("--json", "worktrees", str(paths["main"]), "--strip-regenerable")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["reclaimed_bytes"], 1000)
            self.assertFalse((paths["idle"] / "node_modules").exists())


class TestReleaseDecision(unittest.TestCase):
    """Pure `release_decision`: only an unlocked ``<checkout>/.worktrees/t_<hex>`` worktree at exactly the landed SHA
    that no active card owns is released (``remove`` when clean, ``detach`` when it holds ignored local data);
    anything else holds the branch with an exact reason."""

    ROOT = "/repo"
    SHA = "ab" * 20

    def _holder(self, name: str = "t_0a1b", **over: Any) -> dict[str, Any]:
        path = f"{self.ROOT}/.worktrees/{name}"
        return {"path": path, "real": path, "locked": False, "head_sha": self.SHA, "state": "clean", "detail": None,
                **over}

    def test_reason_table(self):
        from factonio.repos.worktrees import release_decision

        managed = "is not a managed .worktrees/<task> worktree"
        failed = "could not be inspected (git status failed)"
        ignored = {"state": "ignored", "detail": "1 ignored file(s) outside regenerable paths, e.g. .env"}
        cases = [
            ("clean managed", self._holder(), {}, None, "remove"),
            ("ignored local data", self._holder(**ignored), {}, None, "detach"),
            ("ignored but locked", self._holder(locked=True, **ignored), {}, "is locked", "detach"),
            ("ignored but owned", self._holder(**ignored), {f"{self.ROOT}/.worktrees/t_0a1b": "t_beef"},
             "is the workspace of active card t_beef", "detach"),
            ("uppercase head sha", self._holder(head_sha=self.SHA.upper()), {}, None, "remove"),
            ("held", self._holder(state="held", detail="has 1 untracked file(s), e.g. a"), {},
             "has 1 untracked file(s), e.g. a", "remove"),
            ("held without detail", self._holder(state="held"), {}, failed, "remove"),
            ("unknown state", self._holder(state=None, detail="x"), {}, "x", "remove"),
            ("missing state", {k: v for k, v in self._holder().items() if k != "state"}, {}, failed, "remove"),
            ("locked", self._holder(locked="maintenance"), {}, "is locked", "remove"),
            ("wrong head", self._holder(head_sha="cd" * 20), {}, f"is not at {self.SHA[:12]}", "remove"),
            ("missing head", self._holder(head_sha=None), {}, f"is not at {self.SHA[:12]}", "remove"),
            ("active card", self._holder(), {f"{self.ROOT}/.worktrees/t_0a1b": "t_beef"},
             "is the workspace of active card t_beef", "remove"),
            ("kanban unreadable", self._holder(), None, "ownership could not be verified (Kanban unreadable)",
             "remove"),
            ("main checkout", {**self._holder(), "path": self.ROOT, "real": self.ROOT}, {}, managed, "remove"),
            ("not a real directory", self._holder(real=None), {}, managed, "remove"),
            ("symlinked elsewhere", self._holder(real="/elsewhere/.worktrees/t_0a1b"), {}, managed, "remove"),
            ("nested deeper", self._holder(real=f"{self.ROOT}/.worktrees/t_0a1b/sub"), {}, managed, "remove"),
            ("non-task name", self._holder("feature"), {}, managed, "remove"),
            ("uppercase hex", self._holder("t_0A1B"), {}, managed, "remove"),
            ("bare prefix", self._holder("t_"), {}, managed, "remove"),
            ("other dir", {**self._holder(), "real": f"{self.ROOT}/worktrees/t_0a1b"}, {}, managed, "remove"),
        ]
        for label, holder, owners, reason, action in cases:
            with self.subTest(label):
                self.assertEqual(release_decision([holder], self.ROOT, self.SHA, owners),
                                 [(holder["path"], reason, action)])

    def test_first_failing_check_wins_and_every_holder_is_judged(self):
        from factonio.repos.worktrees import release_decision

        worst = self._holder(real=None, locked=True, state="held", detail="d", head_sha=None)
        locked_dirty = self._holder("t_2", locked=True, state="held", detail="d")
        stale_held = self._holder("t_3", head_sha=None, state="held", detail="d")
        self.assertEqual(release_decision([self._holder(), worst, locked_dirty, stale_held], self.ROOT, self.SHA,
                                          None), [
            (self._holder()["path"], "ownership could not be verified (Kanban unreadable)", "remove"),
            (worst["path"], "is not a managed .worktrees/<task> worktree", "remove"),
            (locked_dirty["path"], "is locked", "remove"),
            (stale_held["path"], f"is not at {self.SHA[:12]}", "remove"),
        ])
        self.assertEqual(release_decision([], self.ROOT, self.SHA, None), [])


class TestReleaseNestedRepoRefusal(unittest.TestCase):
    """Local-landing release: any directory below a worktree that is a git directory (bare or `.git`) or cannot be
    listed refuses removal; symlinked directories are not followed. The prune fallback keeps its narrower guard."""

    def _refusal(self, layout: dict[str, str], guard: str = "_release_nested_repo_refusal") -> Any:
        from factonio.repos import worktrees

        with isolated_hermes_home() as home:
            wt = home / "wt"
            (wt / "node_modules").mkdir(parents=True)
            for rel, kind in layout.items():
                target = wt / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                if kind == "dir":
                    target.mkdir()
                elif kind == "file":
                    target.write_text("x\n", encoding="utf-8")
                else:
                    target.symlink_to(home / kind, target_is_directory=True)
            outside = home / "outside"  # a bare repo outside the worktree, reachable only through a symlink
            for name in ("objects", "refs"):
                (outside / name).mkdir(parents=True)
            (outside / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            return getattr(worktrees, guard)(wt)

    def test_git_directory_markers(self):
        bare = {"node_modules/p.git/HEAD": "file", "node_modules/p.git/objects": "dir"}
        cases = [
            ({}, False),
            ({"node_modules/p.git/HEAD": "file"}, False),
            (bare, False),
            ({**bare, "node_modules/p.git/refs": "dir"}, True),
            ({"node_modules/p.git/objects": "dir", "node_modules/p.git/refs": "dir"}, False),
            ({"node_modules/p.git/HEAD": "dir", "node_modules/p.git/objects": "dir", "node_modules/p.git/refs": "dir"},
             False),
            ({"node_modules/p.git/HEAD": "file", "node_modules/p.git/commondir": "file"}, True),
            ({"a/b/c/.git": "file"}, True),
            ({"node_modules/link": "outside"}, False),
            ({"HEAD": "file", "objects": "dir", "refs": "dir"}, False),  # the worktree root itself is not nested
        ]
        for layout, refused in cases:
            with self.subTest(layout=layout):
                refusal = self._refusal(layout)
                self.assertEqual(refusal is not None, refused, refusal)
                if refused:
                    self.assertEqual(refusal[0][0], "review")
                    self.assertIn("contains nested repository", refusal[0][1])

    def test_prune_guard_is_unchanged(self):
        """`worktree-prune` policy is a non-goal: its fallback still refuses only ``.git`` entries, not bare repos."""
        bare = {"node_modules/p.git/HEAD": "file", "node_modules/p.git/objects": "dir", "node_modules/p.git/refs": "dir"}
        self.assertIsNone(self._refusal(bare, "_nested_repo_refusal"))
        self.assertIsNotNone(self._refusal({"a/b/.git": "file"}, "_nested_repo_refusal"))

    @unittest.skipIf(os.geteuid() == 0, "root lists a mode-000 directory")
    def test_unlistable_directory_fails_closed_only_for_release(self):
        from factonio.repos.worktrees import _nested_repo_refusal, _release_nested_repo_refusal

        with isolated_hermes_home() as home:
            sealed = home / "wt" / "node_modules" / "sealed"
            sealed.mkdir(parents=True)
            sealed.chmod(0)
            try:
                refusal = _release_nested_repo_refusal(home / "wt")
                prune_refusal = _nested_repo_refusal(home / "wt")
            finally:
                sealed.chmod(0o700)
            self.assertEqual(refusal, (("review", f"cannot inspect {sealed} for nested repositories"), "", None))
            self.assertIsNone(prune_refusal)


if __name__ == "__main__":
    unittest.main()
