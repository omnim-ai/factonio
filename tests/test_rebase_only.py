"""Base-only updates of a published Change (`factonio_restack_change` with ``rebase_only``): the registered tool over a
disposable board and Trail, real Git with a bare origin and a simulated forge. Assertions read refs, commits, trees and
Trail rows, not only the returned flags."""

from __future__ import annotations

import contextlib
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home, write_spec

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.repos import rebase_core as core  # noqa: E402
from factonio.verification.pause import published_build, recorded_head  # noqa: E402
from tests._repo_fixtures import _commit, _git, _git_env, _pr_node, _proc, _tools, _trail_rows  # noqa: E402
from tests.test_findings_ledger import WS, _seed, card, run  # noqa: E402

REPO, PR, BRANCH = "acme/sample", 7, "feat/unit"
LINES = "".join(f"line {i}\n" for i in range(1, 21))
URL = f"https://github.com/{REPO}/pull/{PR}"


def edit(text: str, **lines: str) -> str:
    """``text`` with line ``n`` replaced for each ``l<n>=new``."""
    out = text.splitlines(keepends=True)
    for key, new in lines.items():
        out[int(key[1:]) - 1] = new + "\n"
    return "".join(out)


def commit(repo: Path, files: dict[str, Optional[str]], message: str) -> str:
    """`_commit` where a ``None`` content deletes the path, so ``{old: None, new: text}`` is a rename."""
    for path in [p for p, text in files.items() if text is None]:
        _git(repo, "rm", "-q", path)
    return _commit(repo, {p: text for p, text in files.items() if text is not None}, message)


class Forge:
    """`gh` answering the GraphQL gate from the bare origin's live branch head."""

    def __init__(self, fx: "Fixture", **node: Any) -> None:
        self.fx, self.node, self.calls = fx, node, 0

    def __call__(self, args: list[str], **_: Any) -> subprocess.CompletedProcess:
        assert args[:2] == ["api", "graphql"], f"unexpected forge write: {args}"
        self.calls += 1
        node = _pr_node(PR, **{"head_branch": BRANCH, "head_sha": self.fx.ref(BRANCH), "isCrossRepository": False,
                               "headRepository": {"nameWithOwner": REPO}, **self.node})
        repo = {"pullRequest": node, "defaultBranchRef": {"name": "main"}}
        return _proc(json.dumps({"data": {"repository": repo}}))


class Fixture:
    """Bare origin, an upstream ``seed`` clone and the registered clone; Build ``t_b1`` of Unit ``u1`` recorded #7."""

    def __init__(self, home: Path, change: list[dict[str, Optional[str]]], root: dict[str, str]) -> None:
        self.home, self.origin, self.seed, self.local = home, home / "o.git", home / "seed", home / "dev" / "sample"
        _git(home, "init", "-q", "--bare", "-b", "main", str(self.origin))
        _git(home, "clone", "-q", str(self.origin), str(self.seed))
        _git(self.seed, "symbolic-ref", "HEAD", "refs/heads/main")
        self.root = _commit(self.seed, {"a.txt": LINES, "dir/k.txt": "k\n", **root}, "init")
        _git(self.seed, "push", "-q", "origin", "main")
        _git(self.seed, "checkout", "-q", "-b", BRANCH)
        self.commits = [commit(self.seed, files, f"change {n}") for n, files in enumerate(change, 1)]
        self.head = self.commits[-1]
        _git(self.seed, "push", "-q", "origin", BRANCH)
        _git(self.seed, "checkout", "-q", "main")
        self.local.parent.mkdir(parents=True)
        _git(home, "clone", "-q", str(self.origin), str(self.local))
        self.forge = Forge(self)

    def ref(self, branch: str) -> str:
        return _git(self.origin, "rev-parse", f"refs/heads/{branch}")

    def refs(self) -> str:
        return _git(self.origin, "for-each-ref")

    def file(self, rev: str, path: str = "a.txt") -> str:
        return subprocess.run(["git", "show", f"{rev}:{path}"], cwd=self.origin, capture_output=True, text=True,
                              check=True).stdout

    def move_base(self, files: dict[str, Optional[str]], message: str = "trunk") -> str:
        _git(self.seed, "checkout", "-q", "main")
        sha = commit(self.seed, files, message)
        _git(self.seed, "push", "-q", "origin", "main")
        return sha

    def push_edit(self, files: dict[str, str]) -> str:
        _git(self.seed, "checkout", "-q", BRANCH)
        sha = _commit(self.seed, files, "edit")
        _git(self.seed, "push", "-q", "origin", BRANCH)
        return sha

    def call(self, **rebase_only: Any) -> dict[str, Any]:
        return self.raw({"repo": REPO, "change_id": PR, "workstream": WS, "card_id": "t_b1",
                         "rebase_only": {"expected_head_sha": self.head, **rebase_only}})

    def raw(self, args: dict[str, Any]) -> dict[str, Any]:
        with mock.patch("factonio.repos._run_gh", self.forge):
            return json.loads(_tools()["factonio_restack_change"]["handler"](args))


def handoff(head: str, **extra: Any) -> dict[str, Any]:
    return run(repo=REPO, pr_number=PR, published_pr=URL, branch=BRANCH, head_sha=head, **extra)


@contextlib.contextmanager
def fixture(*change: dict[str, Optional[str]], tasks: Optional[list[dict[str, Any]]] = None,
            runs: Optional[Any] = None, root: Optional[dict[str, str]] = None, **repo: Any) -> Iterator[Fixture]:
    from factonio import trail
    from factonio.repos import add_repo

    with isolated_hermes_home(stores=True) as home, _git_env():
        fx = Fixture(home, list(change) or [{"b.txt": "b\n"}], root or {})
        add_repo(REPO, local_path=str(fx.local), clone=False, inspect_remote=False, publish_policy="auto", **repo)
        trail.log_decision("start_workstream", workstream=WS, repo_slug=REPO, phase="define", result="spawned")
        write_spec(WS, repository=REPO)
        reports = runs(fx.head) if runs else {"t_b1": [handoff(fx.head)]}
        admissions = []
        for task in tasks or [card("t_b1", "build", 0)]:
            last = (reports.get(task["id"]) or [{}])[-1]
            meta = json.loads(last.get("metadata") or "{}")
            admissions.append(dict(task, repository=meta.get("repo", REPO)))
            if meta.get("pr_number") and not meta.get("head_sha"):
                last["metadata"] = json.dumps(dict(meta, head_sha=None))
        _seed(admissions, reports)
        yield fx


def verified(head: str) -> dict[str, Any]:
    """A round of ``t_b1`` that passed at ``head``: its Cards' runs."""
    return {"t_b1": [handoff(head)], "t_code": [run("pass", [], head_sha=head)],
            "t_beh": [run("pass", [], head_sha=head)]}


def round_cards() -> list[dict[str, Any]]:
    change = f"- Change: `{REPO}#{PR}`\n"
    return [card("t_b1", "build", 0), card("t_code", "code", 1, header=change), card("t_beh", "behavior", 2, header=change)]


def record_round(head: str, outcome: str = "pass", findings: list[dict[str, Any]] | None = None) -> None:
    from tests._repo_fixtures import seed_review

    seed_review(WS, {"code": "t_code", "behavior": "t_beh"}, repository=REPO, change=PR, head=head,
                unit="u1", build="t_b1", findings={"code": findings or []},
                verdicts={"code": "reject" if outcome == "reject" else "pass",
                          "behavior": "inconclusive" if outcome == "inconclusive" else "pass"})


def retries() -> int:
    from factonio.foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path
    from factonio.metrics.card_scope import read_retry_records
    from factonio.verification.retry_charges import unit_retries

    _, tasks, runs = query_workstream_cards(resolve_kanban_db_path(None), workstream=WS)
    return unit_retries(tasks, runs, read_retry_records(), max_retries=5, implicit_unit=True)["by_unit"]["u1"]["retries"]


def used_builds(count: int) -> tuple[list[dict[str, Any]], Any]:
    """``count`` completed Builds of Unit ``u1``, the newest ``t_b1`` recording the Change's head."""
    tasks = [card(f"t_old{n}", "build", n) for n in range(count - 1)] + [card("t_b1", "build", count)]
    return tasks, lambda head: {t["id"]: [handoff(head if t["id"] == "t_b1" else "e" * 40)] for t in tasks}


class _Case(unittest.TestCase):
    maxDiff = None

    def assert_refused(self, fx: Fixture, res: dict[str, Any], pattern: str) -> None:
        self.assertFalse(res["ok"], res)
        self.assertRegex(res["error"], pattern)
        self.assertFalse(res.get("pushed"), res)
        self.assertEqual([r["result"] for r in _trail_rows("rebase_change")],
                         ["refused"] if pattern == "the Change is unchanged" else [])

    @contextlib.contextmanager
    def unpublished(self, fx: Fixture) -> Iterator[None]:
        """No remote ref, registered checkout state or temporary directory changes inside."""
        def state() -> tuple[str, ...]:
            return (fx.refs(), _git(fx.local, "for-each-ref", "refs/heads"), _git(fx.local, "rev-parse", "HEAD"),
                    _git(fx.local, "status", "--porcelain"), _git(fx.local, "worktree", "list"))
        before = state()
        yield
        self.assertEqual(state(), before)
        self.assertEqual(list(Path(tempfile.gettempdir()).glob("factonio-rebase-*")), [])

    def setUp(self) -> None:
        private = tempfile.TemporaryDirectory(prefix="rb-")
        self.addCleanup(private.cleanup)
        patcher = mock.patch.object(tempfile, "tempdir", private.name)
        patcher.start()
        self.addCleanup(patcher.stop)


@unittest.skipUnless(shutil.which("git"), "git is required")
class TestRebaseOnlyBudget(_Case):
    def test_rebase_only_budget_clean_update_keeps_retries_and_the_next_repair_is_charged(self):
        from factonio.orchestrator import spawn_build_card

        tasks, runs = used_builds(5)
        with fixture({"b.txt": "one\n"}, {"b.txt": "two\n"}, tasks=tasks, runs=runs, max_retries=5) as fx:
            base = fx.move_base({"t.txt": "trunk\n"})
            before = (retries(), _git(fx.local, "status", "--porcelain"), _git(fx.local, "rev-parse", "HEAD"))
            res = fx.call()
            self.assertTrue(res["ok"], res)
            new = fx.ref(BRANCH)
            self.assertEqual((res["pushed"], res["retargeted"], res["old_head_sha"], res["new_head_sha"],
                              res["target_base_sha"], res["retry_cost"]), (True, False, fx.head, new, base, 0))
            self.assertEqual(_git(fx.origin, "rev-parse", f"{new}~2"), base)
            self.assertEqual([_git(fx.origin, "show", f"{new}{s}:b.txt") for s in ("~1", "")], ["one", "two"])
            fmt = "--format=%an%n%ae%n%ad%n%cn%n%cd%n%B"
            self.assertEqual(_git(fx.origin, "log", fmt, f"{base}..{new}"), _git(fx.origin, "log", fmt, f"{fx.root}..{fx.head}"))
            self.assertEqual((retries(), _git(fx.local, "status", "--porcelain"), _git(fx.local, "rev-parse", "HEAD")), before)
            from tests._recorded import spawned_builds
            self.assertEqual((before[0], spawned_builds(WS), _trail_rows("spawn_assessment")), (4, [], []))
            self.assertTrue(spawn_build_card(REPO, WS, "fix and rebase", "fix", unit="u1")["ok"])
            self.assertEqual(retries(), 5)

    def test_rebase_only_budget_at_the_limit_changes_no_assessment_or_allowance(self):
        from factonio.orchestrator import spawn_build_card
        from factonio.orchestrator.retry_limit import RetryLimitReached

        tasks, runs = used_builds(3)
        with fixture(tasks=tasks, runs=runs, max_retries=2) as fx:
            def refusal() -> dict[str, Any]:
                with self.assertRaises(RetryLimitReached) as caught:
                    spawn_build_card(REPO, WS, "fix", "fix", unit="u1")
                return caught.exception.retry_limit
            before = refusal()
            fx.move_base({"t.txt": "trunk\n"})
            self.assertTrue(fx.call()["ok"])
            self.assertEqual((refusal(), _trail_rows("spawn_assessment")), (before, []))


@unittest.skipUnless(shutil.which("git"), "git is required")
class TestRebaseOnlyConflict(_Case):
    def test_rebase_only_conflict_choices_touch_only_the_hunk_and_keep_clean_edits(self):
        want = {"base": ["trunk 10"], "change": ["change 10"], "both": ["trunk 10", "change 10"]}
        for choice, middle in want.items():
            with self.subTest(choice=choice), \
                    fixture({"a.txt": edit(LINES, l10="change 10", l18="change 18"), "b.txt": "b\n"}) as fx:
                fx.move_base({"a.txt": edit(LINES, l2="trunk 2", l10="trunk 10")})
                with self.unpublished(fx):
                    first, again = fx.call(), fx.call()
                self.assertEqual((first["ok"], first["conflict"], first["pushed"]), (False, True, False))
                self.assertEqual(first["conflicts"], again["conflicts"])
                [conflict] = first["conflicts"]
                self.assertEqual((conflict["path"], conflict["commit_sha"]), ("a.txt", fx.head))
                res = fx.call(resolutions=[{"id": conflict["id"], "choice": choice}])
                self.assertTrue(res["ok"], res)
                expected = edit(LINES, l2="trunk 2", l10="\n".join(middle), l18="change 18")
                self.assertEqual(fx.file(BRANCH), expected)
                self.assertEqual((res["verdict_continuous"], res["reverify_required"]), (False, True))
                [row] = _trail_rows("rebase_change")
                self.assertEqual((row["result"], row["evidence"]["proof"]["kind"]), ("reverify_required", "resolved_replay"))
                self.assertEqual(row["evidence"]["resolutions"], [{**conflict, "choice": choice}])

    def test_rebase_only_conflict_reports_one_step_at_a_time_and_accumulates_choices(self):
        change = edit(LINES, l10="change 10")
        with fixture({"a.txt": change}, {"c.txt": "c\n"}, {"a.txt": edit(change, l10="change again")}) as fx:
            fx.move_base({"a.txt": edit(LINES, l10="trunk 10")})
            [one] = fx.call()["conflicts"]
            self.assertEqual(one["commit_sha"], fx.commits[0])
            # `base` would leave nothing of the first commit; it is never silently dropped.
            self.assert_refused(fx, fx.call(resolutions=[{"id": one["id"], "choice": "base"}]), "changes nothing")
        with fixture({"a.txt": change, "d.txt": "d\n"}, {"a.txt": edit(change, l10="change again")}) as fx:
            fx.move_base({"a.txt": edit(LINES, l10="trunk 10")})
            picks: list[dict[str, str]] = []
            for choice in ("base", "change"):
                [conflict] = fx.call(resolutions=picks)["conflicts"]
                self.assertEqual(conflict["commit_sha"], fx.commits[len(picks)])
                picks.append({"id": conflict["id"], "choice": choice})
            self.assertTrue(fx.call(resolutions=picks)["ok"])
            self.assertEqual((fx.file(f"{BRANCH}~1"), fx.file(BRANCH)),
                             (edit(LINES, l10="trunk 10"), edit(LINES, l10="change again")))

    def test_rebase_only_conflict_choice_is_bound_to_its_base(self):
        with fixture({"a.txt": edit(LINES, l10="change 10")}) as fx:
            fx.move_base({"a.txt": edit(LINES, l10="trunk 10")})
            [conflict] = fx.call()["conflicts"]
            pick = [{"id": conflict["id"], "choice": "change"}]
            fx.move_base({"z.txt": "z\n"})
            with self.unpublished(fx):
                stale = fx.call(resolutions=pick)
            self.assert_refused(fx, stale, "match no current conflict and were not applied")
            self.assertNotEqual(stale["conflicts"][0]["id"], conflict["id"])
            fx.move_base({"a.txt": LINES})
            with self.unpublished(fx):
                self.assert_refused(fx, fx.call(resolutions=pick), "stale or extraneous")

    def test_rebase_only_conflict_kinds_it_cannot_prove_are_refused(self):
        both = {"a.txt": edit(LINES, l10="change 10")}
        trunk = {"a.txt": edit(LINES, l10="trunk 10")}
        cases: dict[str, tuple[dict[str, str], Any, str]] = {
            "delete": (both, lambda fx: _git(fx.seed, "rm", "-q", "a.txt"), "added, deleted, renamed"),
            "rename": (both, lambda fx: _git(fx.seed, "mv", "a.txt", "moved.txt"), "added, deleted, renamed"),
            "add": ({"n.txt": "mine\n"}, {"n.txt": "theirs\n"}, "added, deleted, renamed"),
            "directory": ({"dir/new.txt": "n\n"}, lambda fx: _git(fx.seed, "mv", "dir", "other"), "directory"),
            "file over directory": ({"x": "file\n"}, {"x/y.txt": "y\n"}, "collide"),
            "binary": ({"a.txt": "c\0" + LINES}, {"a.txt": "t\0" + LINES}, "binary"),
            "generated": (both, {**trunk, ".gitattributes": "a.txt linguist-generated=true\n"}, "generated file"),
            "merge rule": ({"a.txt": edit(LINES, l18="c")}, {"a.txt": edit(LINES, l2="t"),
                                                            ".gitattributes": "a.txt -merge\n"}, "own merge rule"),
            "absorbed": (both, both, "changes nothing"),
        }
        for name, (change, base, pattern) in cases.items():
            with self.subTest(name), fixture(change) as fx:
                if callable(base):
                    base(fx)
                fx.move_base({"t.txt": "t\n"} if callable(base) else base)
                with self.unpublished(fx):
                    res = fx.call()
                self.assert_refused(fx, res, pattern)
                self.assertFalse(res["conflict"], res)

    def test_rebase_only_conflict_of_renames_is_refused_and_never_offered_as_a_choice(self):
        mine, theirs, gone = {"a.txt": None, "mine.txt": LINES}, {"a.txt": None, "theirs.txt": LINES}, {"a.txt": None}
        clash, kept = {"dir/k.txt": "change\n"}, {"b.txt": "b\n"}
        cases: dict[str, tuple[list[dict[str, Optional[str]]], dict[str, Optional[str]], str]] = {
            "delete, renamed by the base": ([{**gone, **kept}], theirs, "rename/delete"),
            "rename, deleted by the base": ([mine], {**gone, "t.txt": "t\n"}, "rename/delete"),
            "two renames": ([mine], theirs, "rename/rename"),
            "an edited rename": ([{"a.txt": None, "mine.txt": edit(LINES, l3="c")}], {**gone, "t.txt": "t\n"}, "rename/delete"),
            "beside a text conflict": ([{**mine, **clash}], {**theirs, "dir/k.txt": "trunk\n"}, "rename/rename"),
            "in a later commit": ([kept, mine], theirs, "rename/rename"),
            "split over two commits": ([{**gone, **kept}, {"mine.txt": LINES}], {**gone, "t.txt": "t\n"}, "rename/delete"),
        }
        for name, (change, base, pattern) in cases.items():
            with self.subTest(name), fixture(*change) as fx:
                before = retries()
                fx.move_base(base)
                with self.unpublished(fx):
                    res = fx.call()
                self.assert_refused(fx, res, pattern)
                self.assertEqual((res["conflict"], res["conflicts"], res["proof"], retries()), (False, [], None, before))

    def test_rebase_only_conflict_free_renames_and_deletions_still_replay(self):
        mine, gone, other = {"a.txt": None, "mine.txt": LINES}, {"a.txt": None}, {"b.txt": "b\n"}
        cases: dict[str, tuple[dict[str, Optional[str]], dict[str, Optional[str]], list[str]]] = {
            "the Change renames": (mine, {"t.txt": "t\n"}, ["dir/k.txt", "mine.txt", "t.txt"]),
            "the base renames": (other, mine, ["b.txt", "dir/k.txt", "mine.txt"]),
            "both rename alike": ({**mine, **other}, mine, ["b.txt", "dir/k.txt", "mine.txt"]),
            "the Change deletes": (gone, {"t.txt": "t\n"}, ["dir/k.txt", "t.txt"]),
            "both delete": ({**gone, **other}, gone, ["b.txt", "dir/k.txt"]),
        }
        for name, (change, base, files) in cases.items():
            with self.subTest(name), fixture(change) as fx:
                fx.move_base(base)
                res = fx.call()
                self.assertEqual((res["ok"], res["pushed"], (res["proof"] or {}).get("kind")), (True, True, "clean_replay"), res)
                self.assertEqual(_git(fx.origin, "ls-tree", "-r", "--name-only", BRANCH).splitlines(), files)

    def test_rebase_only_conflict_in_a_file_the_change_marks_generated_is_refused(self):
        mark = {".gitattributes": "a.txt linguist-generated=true\n"}
        mine, trunk = {"a.txt": edit(LINES, l10="change 10")}, {"a.txt": edit(LINES, l10="trunk 10")}
        for name, change in (("with the edit", [{**mine, **mark}]), ("in a later commit", [mine, mark]),
                             ("only until a later commit", [{**mine, **mark}, {".gitattributes": "# none\n"}])):
            with self.subTest(name), fixture(*change) as fx:
                fx.move_base(trunk)
                with self.unpublished(fx):
                    res = fx.call()
                self.assert_refused(fx, res, "generated file")
                self.assertEqual((res["conflict"], res["conflicts"]), (False, []))

    def test_rebase_only_conflict_in_a_file_only_a_replayed_commit_marks_generated_is_refused(self):
        # Neither side alone marks the file: the base defines the macro and the Change applies it.
        edit_k, apply = {"dir/k.txt": "change\n"}, {"dir/.gitattributes": "k.txt built\n"}
        remove: dict[str, Optional[str]] = {"dir/.gitattributes": None, "z.txt": "z\n"}
        cases: dict[str, tuple[list[dict[str, Optional[str]]], bool]] = {
            "at the head": ([{**edit_k, **apply}], True),
            "until a later commit": ([{**edit_k, **apply}, remove], True),
            "after the conflict, until a later commit": ([{**edit_k}, {**apply}, remove], True),
            "before the conflict": ([{**apply}, {**remove, **edit_k}], False),
        }
        for name, (change, offered) in cases.items():
            with self.subTest(name), fixture(*change) as fx:
                fx.move_base({"dir/k.txt": "trunk\n", ".gitattributes": "[attr]built linguist-generated=true\n"})
                with self.unpublished(fx):
                    res = fx.call()
                    self.assertEqual([c["path"] for c in res["conflicts"]], ["dir/k.txt"] if offered else [], res)
                    if offered:
                        res = fx.call(resolutions=[{"id": res["conflicts"][0]["id"], "choice": "both"}])
                self.assert_refused(fx, res, "generated file")

    def test_rebase_only_conflict_in_a_file_only_a_middle_commit_marks_generated_is_refused(self):
        mark, unmark = {".gitattributes": "a.txt linguist-generated=true\n"}, {".gitattributes": "# none\n"}
        with fixture({"a.txt": edit(LINES, l10="change 10")}, mark, unmark) as fx:
            fx.move_base({"a.txt": edit(LINES, l10="trunk 10")})
            with self.unpublished(fx):
                res = fx.call()
            self.assert_refused(fx, res, "generated file")
            self.assertEqual(res["conflicts"], [])

    def test_rebase_only_conflict_with_a_merge_rule_only_a_replayed_commit_has_is_refused(self):
        # Git itself stops here: the base defines the macro, the first commit applies it and the second edits the file.
        for rule, ok in (("-merge", False), ("merge", True)):
            with self.subTest(rule), fixture({"dir/.gitattributes": "n.txt own\n"}, {"dir/n.txt": edit(LINES, l18="c")},
                                             root={"dir/n.txt": LINES}) as fx:
                fx.move_base({"dir/n.txt": edit(LINES, l2="t"), ".gitattributes": f"[attr]own {rule}\n"})
                if ok:
                    self.assertTrue(fx.call()["ok"])
                    self.assertEqual(fx.file(BRANCH, "dir/n.txt"), edit(LINES, l2="t", l18="c"))
                    continue
                with self.unpublished(fx):
                    res = fx.call()
                self.assert_refused(fx, res, "own merge rule")

    def test_rebase_only_conflict_choice_is_refused_when_a_replayed_commit_cannot_be_classified(self):
        from factonio.repos import rebase_replay

        real = rebase_replay.classify_generated_in_any
        with fixture({"a.txt": edit(LINES, l10="change 10")}, {"b.txt": "b\n"}) as fx:
            target = fx.move_base({"a.txt": edit(LINES, l10="trunk 10")})

            def unreadable(cwd: Path, sources: Any, paths: Any) -> tuple[set[bytes], bool]:
                """Only the first of the two replayed commits, the one on the new base, cannot be read."""
                found = list(sources)
                first = any(_git(fx.local, "rev-parse", f"{source}^") == target for source in found)
                return (set(), False) if first else real(cwd, found, paths)

            [conflict] = fx.call()["conflicts"]
            pick = [{"id": conflict["id"], "choice": "both"}]
            with self.unpublished(fx), mock.patch.object(rebase_replay, "classify_generated_in_any", unreadable):
                res = fx.call(resolutions=pick)
            self.assert_refused(fx, res, "could not be classified")
            self.assertTrue(fx.call(resolutions=pick)["ok"])

    def test_rebase_only_conflict_ignores_ambient_merge_configuration(self):
        with fixture({"a.txt": edit(LINES, l10="change 10")}) as fx:
            fx.move_base({"a.txt": edit(LINES, l10="trunk 10")})
            [plain] = fx.call()["conflicts"]
            marker = fx.home / "hook-ran"
            for key, value in (("merge.conflictStyle", "diff3"), ("rerere.enabled", "true"),
                               ("core.hooksPath", str(fx.home / "git-hooks"))):
                _git(fx.local, "config", key, value)
            (fx.home / "git-hooks").mkdir()
            for hook in ("pre-push", "post-index-change"):
                (fx.home / "git-hooks" / hook).write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
                (fx.home / "git-hooks" / hook).chmod(0o755)
            res = fx.call(resolutions=[{"id": plain["id"], "choice": "both"}])
            self.assertTrue(res["ok"], res)
            self.assertEqual(fx.file(BRANCH), edit(LINES, l10="trunk 10\nchange 10"))
            self.assertFalse(marker.exists())


@unittest.skipUnless(shutil.which("git"), "git is required")
class TestRebaseOnlyRefusal(_Case):
    def test_rebase_only_refusal_of_malformed_requests_reads_nothing(self):
        good = {"repo": REPO, "change_id": PR, "workstream": WS, "card_id": "t_b1",
                "rebase_only": {"expected_head_sha": "1" * 40}}
        cid = "a" * 64
        bad: list[dict[str, Any]] = [{"rebase_only": v} for v in (
            None, False, True, [], "x", {}, {"expected_head_sha": "1" * 12}, {"expected_head_sha": 1},
            {"expected_head_sha": "1" * 40, "note": "rebase"}, *(
                {"expected_head_sha": "1" * 40, "resolutions": r} for r in (
                    None, {}, "x", [None], [{"id": cid}], [{"id": cid, "choice": "theirs"}], [{"id": "a", "choice": "base"}],
                    [{"id": cid, "choice": ["base"]}], [{"id": cid, "choice": "base", "text": "x"}],
                    [{"id": cid, "choice": "base"}, {"id": cid, "choice": "change"}])))]
        bad += [{"change_id": v} for v in (None, True, "7", 7.0, 0, -1)]
        bad += [{k: v} for k in ("repo", "workstream", "card_id") for v in (None, "", " ", " x", 3)]
        bad += [{k: v} for k, v in (("parent_change_id", 5), ("from_branch", "x"), ("new_base", "main"), ("push", True),
                                    ("old_base_sha", "1" * 40), ("retarget", False), ("dry_run", False),
                                    ("verified_head_sha", "1" * 40))]
        with isolated_hermes_home(stores=True), mock.patch("factonio.repos.rebase_provenance.get_repo") as registry:
            for change in bad:
                with self.subTest(change=change):
                    res = json.loads(_tools()["factonio_restack_change"]["handler"]({**good, **change}))
                    self.assertFalse(res["ok"])
                    self.assertTrue(res["error"])
            registry.assert_not_called()

    def test_rebase_only_refusal_of_a_head_no_record_explains(self):
        cases = {"whitespace": {"b.txt": "b \n"}, "fix": {"b.txt": "fixed\n"}, "extra file": {"x.txt": "x\n"}}
        for name, files in cases.items():
            with self.subTest(name), fixture() as fx:
                fx.move_base({"t.txt": "t\n"})
                old, edited = fx.head, fx.push_edit(files)
                with self.unpublished(fx):
                    self.assert_refused(fx, fx.call(expected_head_sha=edited), "unrecorded edit")
                    self.assert_refused(fx, fx.call(expected_head_sha=old), "not the Change's live head")
        with fixture() as fx:
            fx.move_base({"t.txt": "t\n"})
            _git(fx.seed, "checkout", "-q", BRANCH)
            (fx.seed / "b.txt").chmod(0o755)
            mode = fx.push_edit({"b.txt": "b\n"})
            self.assert_refused(fx, fx.call(expected_head_sha=mode), "unrecorded edit")

    def test_rebase_only_refusal_of_unsent_or_foreign_records(self):
        from factonio import trail

        with fixture() as fx:
            fx.move_base({"t.txt": "t\n"})
            edited = fx.push_edit({"b.txt": "fix\n"})
            link = {"change_id": PR, "repo": REPO, "old_head_sha": fx.head, "new_head_sha": edited}
            for name, ws, cid, ev, result in (
                ("restack_change", WS, "t_b1", {"pushed": False}, "continuous"),
                ("restack_change", WS, "t_b1", {"pushed": True, "change_id": 8}, "continuous"),
                ("restack_change", WS, "t_b1", {"pushed": True}, "error"),
                ("rebase_change", WS, "t_other", {"pushed": True}, "continuous"),
                ("rebase_change", "other", "t_b1", {"pushed": True}, "continuous"),
                ("rebase_note", WS, "t_b1", {"pushed": True}, "continuous"),
            ):
                if name == "rebase_note":
                    trail.log_decision(name, workstream=ws, repo_slug=REPO, card_id=cid, evidence={**link, **ev}, result=result)
                else:
                    from tests._repo_fixtures import seed_move
                    seed_move(dict(link, **ev, ok=result != "error", verdict_continuous=True), kind=name.removesuffix("_change"),
                              workstream=ws, repo_slug=REPO, card_id=cid)
            res = fx.call(expected_head_sha=edited)
            self.assertRegex(res["error"], "unrecorded edit")
            self.assertEqual(fx.ref(BRANCH), edited)

    def test_rebase_only_refusal_of_the_wrong_build(self):
        newer = card("t_b2", "build", 1)
        other = "f" * 40
        cases: dict[str, tuple[list[dict[str, Any]], Any, str]] = {
            "superseded": ([newer], lambda h: {"t_b2": [handoff(other)]}, "newest completed Build"),
            "active": ([{**newer, "status": "running"}], lambda h: {}, "unfinished"),
            "no head": ([], lambda h: {"t_b1": [run(repo=REPO, pr_number=PR, branch=BRANCH)]}, "did not record"),
            "other Change": ([], lambda h: {"t_b1": [run(repo=REPO, pr_number=8, head_sha=h)]}, "did not record"),
            "other Repository": ([], lambda h: {"t_b1": [run(repo="acme/x", pr_number=PR, head_sha=h)]}, "did not record"),
            "other branch": ([], lambda h: {"t_b1": [run(repo=REPO, pr_number=PR, head_sha=h, branch="x")]}, "branch"),
            "only a branch": ([], lambda h: {"t_b1": [run(repo=REPO, branch=BRANCH, head_sha=h)]}, "did not record"),
        }
        for name, (extra, runs, pattern) in cases.items():
            with self.subTest(name), fixture(tasks=[card("t_b1", "build", 0), *extra],
                                             runs=lambda h, runs=runs: {"t_b1": [handoff(h)], **runs(h)}) as fx:
                fx.move_base({"t.txt": "t\n"})
                with self.unpublished(fx):
                    self.assert_refused(fx, fx.call(), pattern)
        with fixture(tasks=round_cards(), runs=verified) as fx:
            for cid in ("t_code", "t_missing"):
                res = fx.raw({"repo": REPO, "change_id": PR, "workstream": WS, "card_id": cid,
                              "rebase_only": {"expected_head_sha": fx.head}})
                self.assert_refused(fx, res, "not a Build Card")

    def test_a_deleted_newer_report_still_rules_out_the_older_head(self):
        from hermes_cli.kanban_db_connect import connect_closing

        with fixture(tasks=[card("t_b1", "build", 1), card("t_b2", "build", 0)],
                     runs=lambda h: {"t_b1": [handoff(h)], "t_b2": [handoff("f" * 40)]}) as fx:
            with connect_closing() as conn:
                conn.execute("DELETE FROM tasks WHERE id='t_b2'")
                conn.commit()
            fx.move_base({"t.txt": "t\n"})
            with self.unpublished(fx):
                self.assert_refused(fx, fx.call(), "newest completed Build.*t_b2")

    def test_rebase_only_refusal_of_a_target_that_is_not_one_open_unstacked_change(self):
        for name, node, pattern in (
            ("closed", {"state": "CLOSED"}, "not open"), ("stacked", {"base_branch": "feat/parent"}, "default branch"),
            ("fork", {"isCrossRepository": True, "headRepository": {"nameWithOwner": "x/sample"}}, "attest"),
            ("unattested", {"isCrossRepository": None}, "attest"),
        ):
            with self.subTest(name), fixture() as fx:
                fx.move_base({"t.txt": "t\n"})
                fx.forge = Forge(fx, **node)
                with self.unpublished(fx):
                    self.assert_refused(fx, fx.call(), pattern)

    def test_rebase_only_refusal_while_paused_or_unknown_before_any_git_or_forge_call(self):
        from factonio.foundation import store_kanban

        with fixture() as fx:
            fx.move_base({"t.txt": "t\n"})
            for refusal in ("Workstream is paused", store_kanban.CardStateUnknown("state unreadable", WS)):
                effect = {"side_effect": refusal} if isinstance(refusal, Exception) else {"return_value": refusal}
                with self.subTest(str(refusal)), self.unpublished(fx), \
                        mock.patch("factonio.repos.pause_gate.forge_gate_refusal", **effect), \
                        mock.patch("factonio.repos._run_git", side_effect=AssertionError("git")):
                    self.assert_refused(fx, fx.call(), str(refusal))
            self.assertEqual(fx.forge.calls, 0)

    def test_rebase_only_refusal_while_the_live_source_branch_belongs_to_another_held_workstream(self):
        """Only ``owner``'s own Build record of the branch links the Change to it. A pause recorded during the replay counts
        too, and the board's lock is held from that last check until the push is done."""
        from factonio import trail
        from factonio.config.config import kanban_spawn_lock
        from factonio.foundation.store_kanban import resolve_kanban_db_path
        from factonio.repos import rebase_only
        from factonio.repos.rebase_replay import Replayer

        original, push, owner, paused = Replayer.replay, rebase_only._push, "acme-owner", list[str]()

        def gate(workstream: str, _action: str) -> Optional[str]:
            return f"{workstream} is paused" if workstream in paused else None

        def pausing(self_: Any, *args: Any) -> Any:
            paused.append(owner)
            return original(self_, *args)

        with fixture() as fx, mock.patch("factonio.repos.pause_gate.forge_gate_refusal", gate):
            fx.move_base({"t.txt": "t\n"})
            trail.log_decision("start_workstream", workstream=owner, repo_slug=REPO, phase="define", result="spawned")
            with mock.patch("tests._finding_builds.WS", owner):
                _seed([dict(card("t_o1", "build", 1), repository=REPO)],
                      {"t_o1": [run(repo=REPO, branch=BRANCH, head_sha=fx.head)]})
            with self.unpublished(fx), mock.patch.object(Replayer, "replay", pausing):
                self.assert_refused(fx, fx.call(), f"{owner} is paused")
            with self.unpublished(fx), mock.patch.object(Replayer, "replay", side_effect=AssertionError("replayed")):
                self.assert_refused(fx, fx.call(), f"{owner} is paused")
            paused.clear()
            taken, seen = threading.Event(), list[bool]()

            def take() -> None:
                with kanban_spawn_lock(resolve_kanban_db_path()):
                    taken.set()

            waiting = threading.Thread(target=take)

            def pushing(*args: Any) -> None:
                waiting.start()
                seen.append(taken.wait(timeout=0.5))
                push(*args)

            with mock.patch.object(rebase_only, "_push", pushing):
                res = fx.call()
            waiting.join(timeout=30)
            self.assertEqual((res["ok"], res["pushed"], seen, taken.is_set()), (True, True, [False], True), res)

    def test_rebase_only_refusal_of_a_merge_history(self):
        with fixture() as fx:
            fx.move_base({"t.txt": "t\n"})
            _git(fx.seed, "checkout", "-q", BRANCH)
            _git(fx.seed, "merge", "-q", "--no-edit", "main")
            _git(fx.seed, "push", "-q", "origin", BRANCH)
            fx.head = fx.ref(BRANCH)
            _seed([dict(card("t_b2", "build", 5), repository=REPO)], {"t_b2": [handoff(fx.head)]})
            fx.move_base({"t.txt": "t2\n"})
            res = fx.raw({"repo": REPO, "change_id": PR, "workstream": WS, "card_id": "t_b2",
                          "rebase_only": {"expected_head_sha": fx.head}})
            self.assert_refused(fx, res, "single-parent commits")

    def test_rebase_only_refusal_when_anything_moves_during_the_replay(self):
        from factonio.repos.rebase_replay import Replayer

        original = Replayer.replay
        for name, move, live in (("base", lambda fx: fx.move_base({"u.txt": "u\n"}), None),
                                 ("branch", lambda fx: fx.push_edit({"b.txt": "raced\n"}), "raced\n")):
            with self.subTest(name), fixture() as fx:
                fx.move_base({"t.txt": "t\n"})

                def moved(self_, *args, fx=fx, move=move):
                    out = original(self_, *args)
                    move(fx)
                    return out
                with mock.patch.object(Replayer, "replay", moved):
                    self.assert_refused(fx, fx.call(), "moved during|live head")
                self.assertEqual(fx.file(BRANCH, "b.txt"), live or "b\n")

    def test_rebase_only_refusal_when_the_lease_is_lost_or_the_remote_rejects(self):
        from factonio import repos

        real = repos._run_git
        with fixture() as fx:
            fx.move_base({"t.txt": "t\n"})

            def raced(args, **kw):
                if "push" in args:
                    fx.push_edit({"b.txt": "raced\n"})
                return real(args, **kw)
            with mock.patch("factonio.repos._run_git", raced):
                res = fx.call()
            self.assertEqual((res["ok"], res["unconfirmed"], res["pushed"]), (False, True, None))
            self.assertEqual((fx.file(BRANCH, "b.txt"), res["live_head_sha"]), ("raced\n", fx.ref(BRANCH)))
            self.assertEqual([r["result"] for r in _trail_rows("rebase_change")], ["pending"])
        with fixture() as fx:
            fx.move_base({"t.txt": "t\n"})
            hook = fx.origin / "hooks" / "pre-receive"
            hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            hook.chmod(0o755)
            with self.unpublished(fx):
                self.assert_refused(fx, fx.call(), "the Change is unchanged")

    def test_a_branch_that_cannot_be_recorded_is_not_moved(self):
        from factonio import ledger
        from factonio.repos.moves import request_move
        with isolated_hermes_home(stores=True), self.assertRaisesRegex(ledger.LedgerUnavailable, "recorded safely"):
            request_move("rebase", {"head_branch": "holdout/private"}, slug=REPO, workstream=WS,
                         card_id="t_b1", actor=None)

    def test_rebase_only_cannot_push_without_its_request(self):
        from factonio import ledger
        from factonio.repos import rebase_only

        with fixture() as fx:
            fx.move_base({"t.txt": "t\n"})
            with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("full")), \
                    mock.patch.object(rebase_only, "_push") as push:
                self.assertFalse(fx.call()["ok"])
            push.assert_not_called()
            self.assertEqual(fx.ref(BRANCH), fx.head)
            self.assertEqual(_trail_rows("rebase_change"), [])

    def test_rebase_only_refusal_to_call_an_unconfirmed_push_success(self):
        from factonio.repos import rebase_only

        real, pushed = rebase_only.remote_branch_commit, []

        def blind(cwd, remote, branch):
            sha = real(cwd, remote, branch)
            pushed.append(sha)
            return None if branch == BRANCH and sha != fx.head else sha
        from tests.test_restack_record import the_end_is_not_recorded
        for name, patch in (("readback", mock.patch.object(rebase_only, "remote_branch_commit", blind)),
                            ("ledger", the_end_is_not_recorded())):
            with self.subTest(name), fixture() as fx:
                base = fx.move_base({"t.txt": "t\n"})
                with patch:
                    res = fx.call()
                self.assertEqual((res["ok"], res["unconfirmed"], res["pushed"], res["decision_id"]), (False, True, True, None))
                self.assertEqual((res["old_head_sha"], res["new_head_sha"], res["target_base_sha"]),
                                 (fx.head, fx.ref(BRANCH), base))
                self.assertIn("Do not repeat", res["error"])
                [pending] = _trail_rows("rebase_change")
                self.assertEqual(pending["result"], "pending")
                from factonio import ledger
                from factonio.orchestrator.actions import run
                [request] = [e for e in ledger.outstanding(ledger.read(WS)) if e.data["kind"] == "rebase"]
                with mock.patch.object(rebase_only, "_push", side_effect=AssertionError("second push")):
                    run(request)
                [done] = _trail_rows("rebase_change")
                self.assertEqual((done["pending"], done["evidence"]["new_head_sha"]), (False, fx.ref(BRANCH)))
                repeat = fx.call()
                self.assertFalse(repeat["ok"])
                self.assertEqual(fx.ref(BRANCH), res["new_head_sha"])

    def test_rebase_only_refusal_in_a_worker_and_of_owed_generated_rebuilds(self):
        with fixture() as fx, mock.patch("factonio.entrypoints.agent_tools.in_worker_context", return_value=True):
            self.assert_refused(fx, fx.call(), "orchestrator action")
        attrs = {".gitattributes": "a.txt linguist-generated=true\n"}
        with fixture({"a.txt": edit(LINES, l18="c")}) as fx:
            from factonio.config import config

            fx.move_base({**attrs, "a.txt": edit(LINES, l2="t")})
            with mock.patch("factonio.repos.rebase_only.resolve_generated_rebuild_command", return_value=["make"]), \
                    self.unpublished(fx):
                self.assert_refused(fx, fx.call(), "rebuild, which cannot be proven")
            self.assertIsNone(config.resolve_generated_rebuild_command(config.get_repo(REPO)))
            res = fx.call()
            self.assertEqual((res["ok"], res["reverify_required"]), (True, True), res)


@unittest.skipUnless(shutil.which("git"), "git is required")
class TestRebaseOnlyVerify(_Case):
    def test_rebase_only_verify_carries_only_a_passing_identical_patch(self):
        with fixture(tasks=round_cards(), runs=verified) as fx:
            record_round(fx.head)
            fx.move_base({"t.txt": "t\n"})
            first = fx.call()
            self.assertEqual((first["ok"], first["verdict_continuous"], first["reverify_required"]), (True, True, False), first)
            # A second identical update follows the first; the Verdict is still the Build's.
            fx.head = first["new_head_sha"]
            fx.move_base({"t2.txt": "t\n"})
            second = fx.call()
            self.assertTrue(second["verdict_continuous"], second)
            rows = sorted(_trail_rows("rebase_change"), key=lambda r: r["ts"])
            self.assertEqual([(r["evidence"]["old_head_sha"], r["evidence"]["new_head_sha"], r["result"]) for r in rows],
                             [(first["old_head_sha"], first["new_head_sha"], "continuous"),
                              (first["new_head_sha"], fx.ref(BRANCH), "continuous")])
            self.assertEqual({r["id"] for r in rows}, {first["decision_id"], second["decision_id"]})
            self.assertEqual({(r["phase"], r["card_id"], r["evidence"]["unit"], r["evidence"]["retry_cost"]) for r in rows},
                             {("gate", "t_b1", "u1", 0)})
            self.assertEqual(_trail_rows("restack_change"), [])

    def test_rebase_only_verify_is_required_without_a_pass_at_this_patch(self):
        rejected = [{"rule": "r", "kind": "code", "severity": "blocking"}]
        cases: dict[str, tuple[Any, bool]] = {
            "no Verify": (lambda h: {"t_b1": [handoff(h)]}, False),
            "reject": (lambda h: {**verified(h), "t_code": [run("reject", rejected, head_sha=h)]}, True),
            "inconclusive": (lambda h: {**verified(h), "t_beh": [run("inconclusive", [], head_sha=h)]}, True),
        }
        for name, (runs, recorded) in cases.items():
            with self.subTest(name), fixture(tasks=round_cards(), runs=runs) as fx:
                if recorded:
                    record_round(fx.head, name, rejected if name == "reject" else [])
                fx.move_base({"t.txt": "t\n"})
                res = fx.call()
                self.assertEqual((res["ok"], res["verdict_continuous"], res["reverify_required"]), (True, False, True), res)
                self.assertEqual(res["open_findings"], ["t_code#1"] if name == "reject" else [])
                from factonio import ledger
                receipt = next(e for e in ledger.read(WS) if e.id == res["decision_id"])
                self.assertEqual((receipt.data["new_head"], receipt.data["same_patch"]), (fx.ref(BRANCH), True))
                self.assertEqual(_trail_rows("rebase_change")[0]["result"], "reverify_required")

    def test_rebase_only_verify_findings_survive_and_no_choice_discharges_one(self):
        rejected = [{"rule": "r", "kind": "code", "severity": "blocking"}]
        with fixture({"a.txt": edit(LINES, l10="change 10")}, tasks=round_cards(),
                     runs=lambda h: {**verified(h), "t_code": [run("reject", rejected, head_sha=h)]}) as fx:
            record_round(fx.head, "reject", rejected)
            fx.move_base({"a.txt": edit(LINES, l10="trunk 10")})
            with self.unpublished(fx):
                for extra in ({}, {"resolutions": [{"id": "a" * 64, "choice": "base"}]}):
                    self.assert_refused(fx, fx.call(**extra), "still owes repairs \\(t_code#1\\)")

    def test_rebase_only_verify_failure_over_a_verified_head_claims_no_continuity(self):
        from factonio.repos import rebase_only

        real = rebase_only.verify_state_outcome
        for name in ("trail", "moved"):
            with self.subTest(name), fixture(tasks=round_cards(), runs=verified) as fx:
                record_round(fx.head)
                fx.move_base({"t.txt": "t\n"})

                def moving(*args: Any, fx: Fixture = fx, **kw: Any) -> Any:
                    fx.move_base({"u.txt": fx.ref("main")})
                    return real(*args, **kw)
                from tests.test_restack_record import the_end_is_not_recorded
                patch = the_end_is_not_recorded() if name == "trail" \
                    else mock.patch.object(rebase_only, "verify_state_outcome", moving)
                with patch:
                    res = fx.call()
                self.assertEqual((res["ok"], res["verdict_continuous"], res["reverify_required"]), (False, False, True), res)
                self.assertEqual((res.get("unconfirmed"), res.get("refused")),
                                 (True, None) if name == "trail" else (None, True))
                if name == "moved":
                    self.assertEqual((res["new_head_sha"], res["proof"], fx.ref(BRANCH)), (None, None, fx.head))

    def test_rebase_only_verify_is_required_when_generated_files_overlap(self):
        with fixture({"a.txt": edit(LINES, l18="c")}, tasks=round_cards(), runs=verified) as fx:
            record_round(fx.head)
            fx.move_base({".gitattributes": "a.txt linguist-generated=true\n", "a.txt": edit(LINES, l2="t")})
            res = fx.call()
            self.assertEqual((res["ok"], res["before_patch_id"] == res["after_patch_id"], res["reverify_required"]),
                             (True, True, True), res)
        with fixture({"a.txt": edit(LINES, l18="c"), ".gitattributes": "a.txt linguist-generated=true\n"},
                     tasks=round_cards(), runs=verified) as fx:
            record_round(fx.head)
            fx.move_base({"a.txt": edit(LINES, l2="t")})
            res = fx.call()
            self.assertEqual((res["ok"], res["before_patch_id"] == res["after_patch_id"], res["reverify_required"]),
                             (True, True, True), res)

    def test_rebase_only_verify_noop_and_repeat_push_nothing(self):
        with fixture(tasks=round_cards(), runs=verified) as fx:
            record_round(fx.head)
            with self.unpublished(fx):
                current = fx.call()
                extra = fx.call(resolutions=[{"id": "a" * 64, "choice": "base"}])
            self.assertEqual((current["ok"], current["noop"], current["pushed"], current["reverify_required"],
                              current["decision_id"]), (True, True, False, False, None), current)
            self.assert_refused(fx, extra, "stale or extraneous")
            fx.move_base({"t.txt": "t\n"})
            self.assertTrue(fx.call()["ok"])
            with self.unpublished(fx):
                repeat = fx.call()
            self.assertFalse(repeat["ok"])
            self.assertEqual(len(_trail_rows("rebase_change")), 1)

    def test_rebase_only_verify_follows_a_branch_published_after_its_build(self):
        from factonio.orchestrator.pause_owner import sent_restacks

        with fixture(runs=lambda h: {"t_b1": [run(repo=REPO, branch=BRANCH, head_sha=h, base_branch="main")]}) as fx:
            from tests._publication import publication
            publication(workstream=WS, repo_slug=REPO, phase="publish", result="published",
                               evidence={"repo": REPO, "change_id": PR, "branch": BRANCH, "head_sha": fx.head})
            fx.move_base({"t.txt": "t\n"})
            [row] = _trail_rows("publish_change")
            for key, value in (("repo", "acme/x"), ("branch", "x"), ("head_sha", "f" * 40), ("change_id", 8)):
                forged = {**row, "evidence": {**row["evidence"], key: value}}
                with mock.patch("factonio.repos.rebase_provenance.active_publications", return_value=[forged]):
                    self.assert_refused(fx, fx.call(), "did not record")
            res = fx.call()
            self.assertTrue(res["ok"], res)
            [fact] = sent_restacks(REPO)
            build = {"card_id": "t_b1", "repo": REPO, "branch": BRANCH, "pr_number": None, "recorded_head": fx.head,
                     "completed_at": ""}
            moved = published_build(build, [fact])
            self.assertEqual((moved["pr_number"], moved["branch"], recorded_head(moved, [fact])),
                             (PR, None, res["new_head_sha"]))
            for other in ({"card_id": "t_x"}, {"repo": "acme/x"}, {"branch": "x"}, {"pr_number": 9}):
                self.assertEqual(published_build({**build, **other}, [fact]), {**build, **other})


    def test_rebase_only_verify_updates_a_gitlab_merge_request_and_never_carries(self):
        from factonio.config.config import get_repo
        from factonio.foundation.ports import ChangeState

        with fixture(tasks=round_cards(), runs=verified) as fx:
            record_round(fx.head)
            fx.move_base({"t.txt": "t\n"})
            entry = {**(get_repo(REPO) or {}), "forge": "gitlab"}

            def inspect(_entry: Any, change_id: int) -> ChangeState:
                return ChangeState(forge="gitlab", change_id=change_id, state="open", head_sha=fx.ref(BRANCH),
                                   head_branch=BRANCH, base_branch="main", mergeable=True, is_cross_repository=False)
            with mock.patch("factonio.repos.rebase_provenance.get_repo", return_value=entry), \
                    mock.patch("factonio.repos.pr_gate.get_repo", return_value=entry), \
                    mock.patch("factonio.repos.pr_gate.inspect_forge_change", inspect):
                res = fx.call()
            self.assertEqual((res["ok"], res["new_head_sha"], res["verdict_continuous"], res["reverify_required"]),
                             (True, fx.ref(BRANCH), False, True), res)
            self.assertEqual(fx.forge.calls, 0)


class TestRebaseOnlyCore(unittest.TestCase):
    def test_rebase_only_verify_gitlab_never_carries(self):
        facts = {"clean": True, "same_patch": True, "verified": True, "open_repairs": []}
        self.assertTrue(core.carries_verdicts(forge="github", **facts))
        self.assertFalse(core.carries_verdicts(forge="gitlab", **facts))
        for key, value in (("clean", False), ("same_patch", False), ("verified", False), ("open_repairs", ["x#1"])):
            self.assertFalse(core.carries_verdicts(forge="github", **{**facts, key: value}), key)

    def test_rebase_only_verify_chain_follows_only_unbroken_updates(self):
        up = core.HeadUpdate
        self.assertEqual(core.follow_updates("a", [up("x", "y", True), up("a", "b", True), up("b", "c", True)]),
                         ("c", ("c", "b", "a")))
        self.assertEqual(core.follow_updates("a", [up("a", "b", True), up("b", "c", False), up("a", "z", True)]), ("c", ("c",)))
        self.assertEqual(core.follow_updates("a", [up("a", None, True)]), ("a", ("a",)))

    def test_rebase_only_refusal_of_each_unproven_target_fact(self):
        good = {"ok": True, "state": "OPEN", "is_cross_repository": False, "head_repository": "Acme/Sample",
                "base_branch": "main", "is_stacked": False, "head_branch": "f", "head_sha": "a" * 40}

        def target(**gate: Any) -> str:
            return core.require_target({**good, **gate}, full_repo=REPO, default_branch="main", expected_head="a" * 40,
                                       recorded_branch=None)
        self.assertEqual(target(), "f")
        for key, value in (("ok", False), ("state", "MERGED"), ("state", None), ("is_cross_repository", None),
                           ("head_repository", None), ("head_repository", "x/sample"), ("base_branch", "dev"),
                           ("is_stacked", True), ("is_stacked", None), ("head_branch", None), ("head_branch", ""),
                           ("head_branch", "main"), ("head_sha", None), ("head_sha", "b" * 40)):
            with self.subTest(key=key, value=value), self.assertRaises(core.RebaseRefused):
                target(**{key: value})

    def test_rebase_only_refusal_of_an_archived_build_that_never_completed(self):
        done = {"id": "b1", "status": "archived", "completed_at": 5}
        dropped = {"id": "b2", "status": "archived", "completed_at": None}
        self.assertIs(core.newest_completed_build([done, dropped], "b1"), done)
        with self.assertRaises(core.RebaseRefused):
            core.newest_completed_build([done, dropped], "b2")

    def test_rebase_only_conflict_of_directories_is_only_a_removed_one(self):
        one = (b"100644", b"1")
        base, new = {b"d/k": one}, {b"d/k": one, b"d/new": one, b"fresh/x": one}
        self.assertEqual(core.plan_step(base, {**base, b"o": one}, new).entries, {**new, b"o": one})
        with self.assertRaisesRegex(core.RebaseRefused, "removed or renamed"):
            core.plan_step(base, {b"o/k": one}, new)

    def test_rebase_only_conflict_git_reports_must_be_known_text_ones(self):
        def output(*paths: bytes, kinds: tuple[bytes, ...]) -> bytes:
            return b"\0".join([b"tree", *paths, b"", *(f for k in kinds for f in (b"1", paths[0], k, b"why\n")), b""])
        text, auto = b"CONFLICT (contents)", b"Auto-merging"
        core.require_git_agrees(output(b"p", kinds=(auto, text)), {b"p", b"q"})
        core.require_git_agrees(output(b"p", kinds=(text,)), None)
        for out, known, pattern in (
            (output(b"p", b"q", kinds=(text,)), {b"p"}, "q: Git reports a conflict this replay did not find"),
            (output(b"p", kinds=(text, b"CONFLICT (rename/delete)")), {b"p"}, "p: Git reports CONFLICT .rename/delete"),
            (output(b"p", kinds=(b"a kind Git adds later",)), None, "Git reports a kind"),
            (output(b"p", kinds=(auto,)), {b"p"}, "could not be read"),
            (output(b"p", kinds=(text,))[:-8], {b"p"}, "could not be read"),
            (b"tree\0\0" + b"1\0p\0" + text + b"\0why\0", None, "could not be read"),
            (b"", {b"p"}, "could not be read"), (b"tree\0p\0\0x\0", {b"p"}, "could not be read"),
        ):
            with self.subTest(out), self.assertRaisesRegex(core.RebaseRefused, pattern):
                core.require_git_agrees(out, known)

    def test_rebase_only_conflict_id_binds_every_input(self):
        merge = core.ContentMerge(b"p", b"100644", b"1", b"2", b"3")
        ids = {core.conflict_of(("r", "7"), "c1", merge).id, core.conflict_of(("r7", ""), "c1", merge).id,
               core.conflict_of(("r", "7"), "c2", merge).id}
        ids |= {core.conflict_of(("r", "7"), "c1", merge._replace(**{f: b"9"})).id for f in ("path", "base", "ours", "theirs")}
        self.assertEqual(len(ids), 7)

    def test_rebase_only_conflict_free_commit_keeps_its_bytes_but_not_its_signature(self):
        raw = (b"tree t1\nparent p1\nauthor A <a> 1 +0000\ncommitter C <c> 2 +0000\ngpgsig -----BEGIN\n sig\n -----END\n"
               b"encoding latin1\n\nsubj\xe9ct\n\nbody\n")
        self.assertEqual(core.replayed_commit(raw, "t2", "p2"),
                         b"tree t2\nparent p2\nauthor A <a> 1 +0000\ncommitter C <c> 2 +0000\nencoding latin1\n\n"
                         b"subj\xe9ct\n\nbody\n")
        self.assertEqual(core.only_parent(raw), "p1")


if __name__ == "__main__":
    unittest.main()
