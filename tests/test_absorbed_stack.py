"""A child merged into the verified parent is delivered by the parent squash (#620)."""

from __future__ import annotations

import contextlib
import json
import subprocess
import threading
import unittest
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests._env import isolated_hermes_home
from tests._repo_fixtures import _cli, _commit, _complete, _git, _git_env, _proc, _trail_rows, known_workstream
from tests.test_stacked_prs import StackFixture, StackGh, _pr_node, _register
from tests.test_workstream_done import _client

REPO = "acme/sample"
WS = "acme-sample-absorption"


def _cards(parent: str, child: str) -> None:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio import trail

    known_workstream(WS)
    header = f"- Repository: `{REPO}`\n"

    def card(title: str, body: str, phase: str) -> str:
        with connect_closing() as conn:
            return kb.create_task(conn, title=title, body=header + body, assignee="factonio", tenant=WS,
                                  skills=[f"factonio:{phase}"])

    _complete(card("[define] Plan", "", "define"), None, planned_units=2)
    for unit, number, sha, base in (("parent", 5, parent, "main"), ("child", 7, child, "feat/parent")):
        body = f"- Unit: `{unit}`\n- Target base branch: `{base}`\n"
        if unit == "child":
            body += f"- Stack parent Change: `{REPO}#5`\n"
        _complete(card(f"[build] {unit}", body, "build"), None, repo=REPO, unit=unit, branch=f"feat/{unit}",
                  base_branch=base, head_sha=sha, pr_number=number, published_pr=f"https://github.com/{REPO}/pull/{number}")
    checks = {}
    for kind in ("code", "behavior"):
        check = card(f"[verify:{kind}] {REPO}#5", f"- Unit: `parent`\n- Expected HEAD SHA: `{parent}`\n", f"verify-{kind}")
        _complete(check, "pass", head_sha=parent)
        checks[f"verify_{kind}_task_id"] = check
    trail.log_decision("spawn_verify", workstream=WS, repo_slug="acme-sample", phase="verify", why="spawned",
                       evidence={"pr_number": 5, "unit": "parent", "head_sha": parent, **checks}, result="spawned")


class TestAbsorbedStack(unittest.TestCase):
    def test_parent_squash_delivers_both_units(self) -> None:
        with isolated_hermes_home(stores=True) as home, _git_env():
            fx = StackFixture(home)
            _register(fx.local)
            _git(fx.seed, "checkout", "-q", "feat/parent")
            _git(fx.seed, "merge", "-q", "--no-ff", "-m", "Merge #7", "feat/child")
            merge = _git(fx.seed, "rev-parse", "HEAD")
            head = _commit(fx.seed, {"last.txt": "parent follow-up\n"}, "after child")
            _git(fx.seed, "push", "-q", "origin", "feat/parent")
            _git(fx.local, "fetch", "-q", "origin")
            _git(fx.local, "merge-base", "--is-ancestor", merge, head)
            _cards(head, fx.child_sha)
            parent = _pr_node(5, "feat/parent", head, "main")
            child = _pr_node(7, "feat/child", fx.child_sha, "feat/parent", "MERGED")
            parent.update(isCrossRepository=False)
            child.update(isCrossRepository=False, mergedAt="2026-12-17T10:00:00Z", mergeCommit={"oid": merge})
            gh = StackGh({5: parent, 7: child}, views={5: parent, 7: child}, children=[child])

            def forge(args, **kwargs):
                if args[:2] == ["pr", "merge"]:
                    self.assertEqual(args[2], "5")
                    self.assertIn(head, args)
                    fx.squash_merge_parent()
                    squash = _git(fx.seed, "rev-parse", "main~1")
                    self.assertEqual(_git(fx.seed, "rev-parse", squash + "^{tree}"),
                                     _git(fx.seed, "rev-parse", head + "^{tree}"))
                    gh.views[5] = dict(parent, state="MERGED", mergedAt="2026-12-17T11:00:00Z",
                                       mergeCommit={"oid": squash})
                    gh.prs[5] = gh.views[5]
                if args[:2] == ["pr", "list"] and "open" in args:
                    return _proc("[]")
                return gh(args, **kwargs)

            with mock.patch("factonio.repos._run_gh", forge), mock.patch("factonio.adapters.forges.github.run_gh", forge):
                cli = _cli()
                rc, out, err = cli("land-change", REPO, "5", "--expected-head-sha", head, "--method", "squash",
                                   "--workstream", WS, "--json")
                self.assertEqual(rc, 0, (out, err))
                self.assertTrue(json.loads(out)["merged"], out)
                rc, out, err = cli("trail", "--workstream", WS, "--json")
                self.assertEqual(rc, 0, (out, err))
                landed = [d["evidence"]["change_id"] for d in json.loads(out)["decisions"]
                          if d["decision"] == "land_change" and d["result"] == "merged"]
                self.assertIn(5, landed)
                with _client() as client:
                    result = client.get(f"/api/plugins/factonio/v2/workstreams/{WS}")
                self.assertEqual(result.status_code, 200, result.text)
                detail = result.json()
                self.assertEqual((detail["status"], detail["done_units"]), ("done", 2))
                self.assertEqual([u["state"] for u in detail["units"]], ["merged", "merged"])
                self.assertCountEqual(landed, [5, 7])


# --- Use-case matrix (#620): coverage, attribution and mixed stacks -----------------------------------------------

API = "/api/plugins/factonio"
PARENT_AT = "2026-12-17T11:00:00Z"
SHA_A, SHA_B, SHA_C = "a" * 40, "b" * 40, "c" * 40
CHILD = ("child", 7, "feat/parent")
CANONICAL = f"https://github.com/{REPO}/pull/7"
# Every recorded Change URL that is not exactly the registered github.com URL of acme/sample#7.
_URL_FORMS = {"another host": f"https://other.example/{REPO}/pull/7",
              "another forge": f"https://gitlab.com/{REPO}/-/merge_requests/7",
              "mixed-case foreign host": f"https://Other.Example/{REPO}/pull/7",
              "upper-case foreign host": f"https://OTHER.example/{REPO}/pull/7",
              "http scheme": f"http://other.example/{REPO}/pull/7",
              "alternate path": f"https://other.example/{REPO}/pulls/7",
              "another number": f"https://other.example/{REPO}/pull/8",
              "upper-case foreign forge": f"https://GITLAB.com/{REPO}/-/merge_requests/7",
              "unparseable": "not-a-change-url",
              "registered host in another letter case": f"https://GitHub.com/{REPO}/pull/7",
              "registered forge, another number": f"https://github.com/{REPO}/pull/8",
              "registered forge, another repository": "https://github.com/acme/other/pull/7"}
# ``(handoff fields, publication evidence)`` of each conflict: every URL form, plus a recorded number or repository.
_CONFLICTS: dict[str, tuple[dict[str, Any], ...]] = {
    **{name: ({"published_pr": url}, {"url": url}) for name, url in _URL_FORMS.items()},
    "handoff number": ({"pr_number": 8}, {"change_id": 8}),
    "handoff repository": ({"repo": "acme/other"}, {"repo": "acme/other"}),
}
# ``(child Build handoff, publication rows oldest first)``: ``None`` records the child's Build in another repository
# (no handoff names #7); ``"conflict"`` / ``"canonical"`` items carry the conflict or the registered identity.
_PLACEMENTS: dict[str, tuple[Optional[str], tuple[str, ...]]] = {
    "handoff, correct publication": ("conflict", ("canonical",)),
    "handoff alone": ("conflict", ()),
    "older publication, correct handoff and publication": ("canonical", ("conflict", "canonical")),
    "newer publication, correct handoff and publication": ("canonical", ("canonical", "conflict")),
    "older publication, correct publication": (None, ("conflict", "canonical")),
    "newer publication, correct publication": (None, ("canonical", "conflict")),
    "publication alone": (None, ("conflict",)),
}


@contextlib.contextmanager
def _world() -> Iterator[Path]:
    with isolated_hermes_home(stores=True) as home, _git_env():
        yield home


def _seed(parent: str, children: list[tuple[str, int, str, str]], *, verify: Any = True, planned: int = 2,
          child_repo: str = REPO, child_url: Optional[str] = None, handoff: Optional[dict[str, Any]] = None,
          url: Callable[[str, int], str] = lambda repo, n: f"https://github.com/{repo}/pull/{n}") -> dict[str, str]:
    """`_cards` generalized: one Build Card per child ``(unit, number, head, base)`` (its ``published_pr`` is
    ``child_url`` when given; ``handoff`` overrides any recorded handoff field) and the parent's Verify: a pinned round (``True``), ``False`` (none), or legacy Code and
    Behavior Checks with no round that pin the head (``"legacy pinned"``) or record none (``"legacy"``), or a round
    that records no head (``"unpinned round"``)."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio import trail

    known_workstream(WS)
    ids: dict[str, str] = {}

    def card(title: str, body: str, phase: str, repo: str = REPO) -> str:
        with connect_closing() as conn:
            return kb.create_task(conn, title=title, body=f"- Repository: `{repo}`\n" + body, assignee="factonio",
                                  tenant=WS, skills=[f"factonio:{phase}"])

    _complete(card("[define] Plan", "", "define"), None, planned_units=planned)
    for unit, number, sha, base in [("parent", 5, parent, "main"), *children]:
        repo = REPO if unit == "parent" else child_repo
        ids[unit] = card(f"[build] {unit}", f"- Unit: `{unit}`\n- Target base branch: `{base}`\n", "build", repo)
        _complete(ids[unit], None, **{"repo": repo, "unit": unit, "branch": f"feat/{unit}", "base_branch": base,
                                      "head_sha": sha, "pr_number": number, "published_pr": url(repo, number),
                                      **({"published_pr": child_url} if unit != "parent" and child_url else {}),
                                      **((unit != "parent" and handoff) or {})})
    if verify:
        pin = verify in (True, "legacy pinned")
        checks = {}
        for kind in ("code", "behavior"):
            stamp = f"- Expected HEAD SHA: `{parent}`\n" if pin else ""
            check = card(f"[verify:{kind}] {REPO}#5", f"- Unit: `parent`\n{stamp}", f"verify-{kind}")
            _complete(check, "pass", **({"head_sha": parent} if pin else {}))
            checks[f"verify_{kind}_task_id"] = check
        if verify in (True, "unpinned round"):
            trail.log_decision("spawn_verify", workstream=WS, repo_slug="acme-sample", phase="verify", why="spawned",
                               evidence={"pr_number": 5, "unit": "parent", **({"head_sha": parent} if pin else {}), **checks},
                               result="spawned")
    return ids


def _merged_rows(change: int) -> list[dict[str, Any]]:
    return [r for r in _trail_rows("land_change") if r["result"] == "merged" and r["evidence"].get("change_id") == change]


def _ancestor(cwd: Path, commit: str, head: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, head], cwd=cwd).returncode == 0


class _Stack:
    """`StackFixture` whose child #7 the forge merged into ``feat/parent`` (optionally followed by a parent commit);
    `land` squashes the parent through the registered CLI against controlled `gh` responses."""

    def __init__(self, test: unittest.TestCase, home: Path, *, follow_up: bool = True,
                 register: Callable[[Path], Any] = _register) -> None:
        self.test, self.fx = test, StackFixture(home)
        register(self.fx.local)
        _git(self.fx.seed, "checkout", "-q", "feat/parent")
        _git(self.fx.seed, "merge", "-q", "--no-ff", "-m", "Merge #7", "feat/child")
        self.merge = _git(self.fx.seed, "rev-parse", "HEAD")
        self.head = _commit(self.fx.seed, {"last.txt": "parent follow-up\n"}, "after child") if follow_up else self.merge
        _git(self.fx.seed, "push", "-q", "origin", "feat/parent")
        _git(self.fx.seed, "checkout", "-q", "main")
        _git(self.fx.local, "fetch", "-q", "origin")
        self.nodes: dict[int, dict[str, Any]] = {
            5: dict(_pr_node(5, "feat/parent", self.head, "main"), isCrossRepository=False),
            7: dict(_pr_node(7, "feat/child", self.fx.child_sha, "feat/parent", "MERGED"), isCrossRepository=False,
                    mergedAt="2026-12-17T10:00:00Z", mergeCommit={"oid": self.merge}),
        }
        self.open_children: list[dict[str, Any]] = []
        self.failing_views: set[int] = set()
        self.squash = True
        self.gh = StackGh(self.nodes, views=self.nodes)

    @property
    def child(self) -> dict[str, Any]:
        return self.nodes[7]

    def rewrite_parent(self) -> None:
        """Rebuild ``feat/parent`` without the child's merge commit (its change cherry-picked) and land that."""
        _git(self.fx.seed, "checkout", "-q", "-B", "feat/parent", self.fx.parent_tip)
        _git(self.fx.seed, "cherry-pick", self.fx.child_sha)
        self.head = _commit(self.fx.seed, {"last.txt": "rewritten\n"}, "rewritten")
        _git(self.fx.seed, "push", "-q", "-f", "origin", "feat/parent")
        _git(self.fx.seed, "checkout", "-q", "main")
        _git(self.fx.local, "fetch", "-q", "origin")
        self.nodes[5] = dict(_pr_node(5, "feat/parent", self.head, "main"), isCrossRepository=False)

    def forge(self, args: list[str], **kwargs: Any) -> Any:
        if args[:2] == ["pr", "merge"] and self.squash:
            self.fx.squash_merge_parent()
            self.nodes[5] = dict(self.nodes[5], state="MERGED", mergedAt=PARENT_AT,
                                 mergeCommit={"oid": _git(self.fx.seed, "rev-parse", "main~1")})
        if args[:2] == ["pr", "view"] and int(args[2]) in self.failing_views:
            return _proc("", rc=1, stderr="gh: boom")
        if args[:2] == ["pr", "list"]:
            return _proc(json.dumps(self.open_children if "open" in args else []))
        return self.gh(args, **kwargs)

    def patched(self) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch("factonio.repos._run_gh", self.forge))
        stack.enter_context(mock.patch("factonio.adapters.forges.github.run_gh", self.forge))
        return stack

    def land(self, head: Optional[str] = None) -> tuple[int, dict[str, Any]]:
        with self.patched():
            rc, out, err = _cli()("land-change", REPO, "5", "--expected-head-sha", head or self.head, "--method",
                                  "squash", "--workstream", WS, "--json")
        return rc, json.loads(out) if out.strip() else {"stderr": err}

    def detail(self) -> dict[str, Any]:
        with _client() as client:
            result = client.get(f"{API}/v2/workstreams/{WS}")
        self.test.assertEqual(result.status_code, 200, result.text)
        return result.json()


# Recorded run metadata that cannot be read as a handoff object, and blank metadata that records nothing.
_UNREADABLE = {"truncated JSON": '{"repo": "acme/sample", "pr_number": 7', "an array": "[7]",
               "a JSON string": '"acme/sample#7"', "a JSON number": "7"}
_BLANK = {"none": None, "empty": "", "whitespace": "  ", "empty object": "{}"}


def _add_run(task_id: str, metadata: Optional[str], *, older: bool) -> None:
    """Record one more run of ``task_id`` with raw ``metadata``, before (``older``) or after every existing run."""
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        rid = conn.execute("SELECT MIN(id) - 1 FROM task_runs").fetchone()[0] if older else None
        conn.execute("INSERT INTO task_runs (id, task_id, profile, status, started_at, ended_at, outcome, metadata) "
                     "VALUES (?, ?, 'factonio', 'done', 1, 1, 'completed', ?)", (rid, task_id, metadata))
        conn.commit()


# Another Workstream's ownership record of child #7: ``(kind, recorded base branch, its Workstream)``; a blank
# Workstream (NULL, empty or whitespace) is an unknown owner. Each refuses whatever base it records and whether it is
# older or newer.
_BASES = ("feat/parent", "main", "feat/other")
_RIVALS: list[tuple[str, str, Optional[str]]] = [
    *(("build", base, "acme-sample-rival") for base in _BASES),
    *(("publication", base, "acme-sample-rival") for base in _BASES),
    ("publication", "feat/parent", ""),
    *(("build", base, owner) for owner in (None, "", "  ") for base in _BASES)]


def _rival(kind: str, base: str, workstream: Optional[str], url: str = CANONICAL, change: int = 7) -> None:
    """Record ``workstream``'s claim on child ``change`` of ``REPO`` (identity agreeing in every field): a done
    Build Card whose Workstream column holds exactly ``workstream`` (``None`` is NULL), or a successful publication
    with no Build Card."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio import trail

    if workstream and workstream.strip():
        known_workstream(workstream)
    if kind == "publication":
        trail.log_decision("publish_change", workstream=workstream, repo_slug="acme-sample", phase="publish",
                           why="published", result="published",
                           evidence={"repo": REPO, "change_id": 7, "head_sha": SHA_C, "branch": "feat/child",
                                     "base_branch": base, "url": url})
        return
    with connect_closing() as conn:
        task = kb.create_task(conn, title="[build] child", body=f"- Repository: `{REPO}`\n- Unit: `child`\n"
                              f"- Target base branch: `{base}`\n", assignee="factonio", tenant=workstream,
                              skills=["factonio:build"])
        conn.execute("UPDATE tasks SET tenant = ? WHERE id = ?", (workstream, task))
        conn.commit()
    _complete(task, None, repo=REPO, unit="child", branch="feat/child", base_branch=base, head_sha=SHA_C,
              pr_number=change, published_pr=url)


def _unrelated_unscoped_build(ids: dict[str, str], url: str = f"https://github.com/{REPO}/pull/8") -> None:
    """A NULL-Workstream Build of another Change (#8) on the same base: no claim on child #7."""
    _rival("build", "feat/parent", None, url, change=8)


class _Case(unittest.TestCase):
    def run_stack(self, home: Path, *, setup: Optional[Callable[[_Stack], Any]] = None, follow_up: bool = True,
                  seeded: Optional[Callable[[dict[str, str]], Any]] = None,
                  **seed: Any) -> tuple[_Stack, int, dict[str, Any]]:
        stack = _Stack(self, home, follow_up=follow_up)
        if setup is not None:
            setup(stack)
        self.ids = _seed(stack.head, [(CHILD[0], CHILD[1], stack.fx.child_sha, CHILD[2])], **seed)
        if seeded is not None:
            seeded(self.ids)
        rc, res = stack.land()
        return stack, rc, res

    def assert_unsettled(self, stack: _Stack, res: dict[str, Any], *, landed: bool = True) -> None:
        """The parent's landing stands as it was; the child gets no merged row and still holds the plan open."""
        self.assertEqual(bool(res.get("merged")), landed, res)
        self.assertEqual(len(_merged_rows(5)), int(landed))
        self.assertEqual(_merged_rows(7), [])
        self.assertNotIn("absorbed_changes", res)
        detail = stack.detail()
        self.assertEqual((detail["status"], detail["done_units"]), ("waiting", int(landed)))


class TestCoverage(_Case):
    """Chronology, ancestry (equality and rewritten history), exact verification, missing proof and non-landings."""

    def test_each_predicate_refuses_independently(self) -> None:
        from factonio.foundation.ports import ChangeMerge
        from factonio.repos.absorption import ParentLanding, absorption_refusal

        parent = ParentLanding(5, "feat/parent", SHA_A, "main", "main", PARENT_AT, SHA_A, REPO, REPO, False, "main",
                               SHA_C)
        child = ChangeMerge(7, "merged", "feat/child", "feat/parent", SHA_C, "2026-12-17T10:00:00Z", SHA_B, False)
        self.assertIsNone(absorption_refusal(parent, child, True))
        parents = {"unverified": dict(verified_head_sha=None), "other head verified": dict(verified_head_sha=SHA_C),
                   "branch id": dict(change_id="feat/parent"), "bool id": dict(change_id=True),
                   "short head": dict(head_sha="a" * 7, verified_head_sha="a" * 7),
                   "stack landing": dict(base_branch="feat/base"), "no default": dict(default_branch=None),
                   "no head branch": dict(head_branch=""), "head is trunk": dict(head_branch="main"),
                   "naive time": dict(merged_at="2026-12-17T11:00:00"), "no time": dict(merged_at=None),
                   "padded time": dict(merged_at=f" {PARENT_AT}"), "fork head": dict(is_cross_repository=True),
                   "unknown fork": dict(is_cross_repository=None), "fork-named head": dict(head_repository="fork/sample"),
                   "unknown head repository": dict(head_repository=None), "unregistered": dict(repo=None),
                   "no post-merge destination": dict(merged_base_branch=None),
                   "retargeted after the gate": dict(merged_base_branch="release"),
                   "gate saw another base": dict(base_branch="release"),
                   "no trunk commit": dict(merge_commit_sha=None), "short trunk commit": dict(merge_commit_sha="c" * 12)}
        children = {"same change": dict(change_id=5), "zero": dict(change_id=0), "open": dict(state="open"),
                    "closed": dict(state="closed"), "fork": dict(is_cross_repository=True),
                    "unknown fork": dict(is_cross_repository=None), "other base": dict(base_branch="feat/other"),
                    "trunk base": dict(base_branch="main"), "same head": dict(head_branch="feat/parent"),
                    "no merge commit": dict(merge_sha=None), "short merge": dict(merge_sha="b" * 12),
                    "later": dict(merged_at="2026-12-17T11:00:01Z"), "no child time": dict(merged_at=""),
                    "garbage time": dict(merged_at="yesterday")}
        for name, change in parents.items():
            with self.subTest(parent=name):
                self.assertIsNotNone(absorption_refusal(replace(parent, **change), child, True))
        for name, change in children.items():
            with self.subTest(child=name):
                self.assertIsNotNone(absorption_refusal(parent, replace(child, **change), True))
        for ancestry in (False, None):
            self.assertIsNotNone(absorption_refusal(parent, child, ancestry))
        self.assertIsNone(absorption_refusal(parent, replace(child, merged_at=PARENT_AT), True))
        self.assertIsNone(absorption_refusal(replace(parent, head_repository="Acme/Sample"), child, True))
        # Instants, not text: 11:30+01:00 is 10:30Z (before the parent) though it sorts after it as a string.
        self.assertIsNone(absorption_refusal(parent, replace(child, merged_at="2026-12-17T11:30:00+01:00"), True))
        self.assertIsNotNone(absorption_refusal(parent, replace(child, merged_at="2026-12-17T10:30:00-01:00"), True))

    def test_only_an_exact_tracked_uncountersigned_pass_proves_the_head(self) -> None:
        from factonio.repos.absorption import exact_verified_head
        from factonio.verification.land_gate import VerifyOutcome

        passed = VerifyOutcome(None)
        base = {"countersigned": False, "head_sha": SHA_A, "allow_patch_continuity": False}
        self.assertEqual(exact_verified_head(passed, **base), SHA_A)
        for outcome, kw in ((VerifyOutcome("rejected"), {}), (VerifyOutcome(None, untracked=True), {}),
                            (passed, {"countersigned": True}), (passed, {"allow_patch_continuity": True}),
                            (passed, {"head_sha": "abc"})):
            with self.subTest(outcome=outcome, kw=kw):
                self.assertIsNone(exact_verified_head(outcome, **{**base, **kw}))

    def test_a_merge_commit_equal_to_the_landed_head_is_delivered(self) -> None:
        with _world() as home:
            stack, rc, res = self.run_stack(home, follow_up=False)
            self.assertEqual((rc, stack.head), (0, stack.merge), res)
            (row,) = _merged_rows(7)
            self.assertEqual(row["evidence"]["child_merge_sha"], stack.head)
            self.assertEqual((stack.detail()["status"], stack.detail()["done_units"]), ("done", 2))

    def test_a_rewritten_parent_without_the_merge_commit_delivers_only_itself(self) -> None:
        with _world() as home:
            stack, rc, res = self.run_stack(home, setup=_Stack.rewrite_parent)
            self.assertEqual(rc, 0, res)
            self.assertFalse(_ancestor(stack.fx.local, stack.merge, stack.head))
            self.assert_unsettled(stack, res)

    def test_a_child_merged_after_the_parent_landed_gets_no_credit(self) -> None:
        with _world() as home:
            stack, rc, res = self.run_stack(home, setup=lambda s: s.child.update(mergedAt="2026-12-17T11:00:01Z"))
            self.assertEqual(rc, 0, res)
            self.assert_unsettled(stack, res)

    def test_missing_or_unreadable_proof_leaves_the_child_and_keeps_the_landing(self) -> None:
        cases: dict[str, Callable[[_Stack], Any]] = {
            "no merge commit": lambda s: s.child.update(mergeCommit=None),
            "no merge time": lambda s: s.child.update(mergedAt=None),
            "not merged": lambda s: s.child.update(state="OPEN"),
            "lookup fails": lambda s: s.failing_views.add(7),
        }
        for name, setup in cases.items():
            with self.subTest(name), _world() as home:
                stack, rc, res = self.run_stack(home, setup=setup)
                self.assertEqual(rc, 0, res)
                self.assert_unsettled(stack, res)

    def test_a_parent_without_its_own_verify_pass_delivers_no_child(self) -> None:
        """The untracked parent (no Verify round) lands alone: exit 0, merged, one parent row."""
        with _world() as home:
            stack, rc, res = self.run_stack(home, verify=False)
            self.assertEqual((rc, res.get("verified_head_sha")), (0, None), res)
            self.assert_unsettled(stack, res)

    def test_only_verify_pinned_to_the_landed_head_proves_it(self) -> None:
        """Legacy Verdicts or a round that record no head land the parent as before, alone; legacy Verdicts that
        pin the landed head prove it."""
        for verify, settled in (("legacy", False), ("unpinned round", False), ("legacy pinned", True)):
            with self.subTest(verify), _world() as home:
                stack, rc, res = self.run_stack(home, verify=verify)
                self.assertEqual((rc, res.get("verified_head_sha")), (0, stack.head if settled else None), res)
                if settled:
                    self.assertEqual((len(_merged_rows(5)), len(_merged_rows(7))), (1, 1))
                else:
                    self.assert_unsettled(stack, res)

    def test_queued_or_refused_parents_settle_nothing(self) -> None:
        """Queued: the pinned merge is submitted and its live readback still reads OPEN (exit 0, ``queued``). A stale
        expected head is refused before any merge (exit 1). Neither records a merged parent or child."""
        for name in ("queued", "stale head"):
            with self.subTest(name), _world() as home:
                stack = _Stack(self, home)
                stack.squash = name != "queued"  # `gh pr merge` exits 0 but the readback still reads OPEN
                _seed(stack.head, [(CHILD[0], CHILD[1], stack.fx.child_sha, CHILD[2])])
                rc, res = stack.land(stack.fx.parent_tip if name == "stale head" else None)
                calls = [c[:3] for c in stack.gh.calls]
                merges = [c for c in stack.gh.calls if c[:2] == ["pr", "merge"]]
                if name == "queued":
                    self.assertEqual((rc, res.get("merged"), res.get("queued"), res.get("state")),
                                     (0, False, True, "OPEN"), res)
                    (merge,) = merges
                    self.assertEqual(merge[merge.index("--match-head-commit") + 1], stack.head)
                    self.assertEqual(calls[calls.index(["pr", "merge", "5"]) + 1], ["pr", "view", "5"])
                else:
                    self.assertEqual((rc, res.get("merged"), res.get("queued"), merges), (1, False, False, []), res)
                    self.assertIn("HEAD mismatch", res["error"])
                self.assertEqual([r["result"] for r in _trail_rows("land_change")],
                                 ["queued" if name == "queued" else "refused"])
                self.assertEqual((_merged_rows(5), _merged_rows(7)), ([], []))
                self.assertNotIn("absorbed_changes", res)


def _no_settle() -> Any:
    """Land the parent without settling its children, so a test drives `settle_absorbed_children` itself."""
    return mock.patch("factonio.repos.publish_merge.settle_absorbed_children")


class TestAttribution(_Case):
    """Repository / branch identity, reserved provenance, concurrent replay and direct-landing deduplication."""

    def test_identity_mismatches_get_no_credit(self) -> None:
        cases: dict[str, tuple[Callable[[_Stack], Any], dict[str, Any]]] = {
            "fork": (lambda s: s.child.update(isCrossRepository=True), {}),
            "unknown provenance": (lambda s: s.child.pop("isCrossRepository"), {}),
            "merged into another branch": (lambda s: s.child.update(baseRefName="feat/other"), {}),
            "tracked in another repository": (lambda s: None, {"child_repo": "acme/other"}),
        }
        for name, (setup, seed) in cases.items():
            with self.subTest(name), _world() as home:
                stack, rc, res = self.run_stack(home, setup=setup, **seed)
                self.assertEqual(rc, 0, res)
                self.assert_unsettled(stack, res)
                if seed:  # a Change of another repository is never even looked up
                    self.assertNotIn(["pr", "view", "7"], [c[:3] for c in stack.gh.calls])

    def test_every_recorded_identity_item_must_agree_whatever_its_place_or_age(self) -> None:
        """One conflicting or unreadable identity item (a Build handoff, an older or a newer active publication)
        refuses the child, with or without a correct locator beside it and in either row order: the parent's landing
        stands, the child gets no merged row and is not even looked up. Items that all agree settle it once."""
        from factonio import trail

        def cell(handoff: Optional[str], publications: tuple[str, ...], conflict: tuple[dict[str, Any], ...]
                 ) -> tuple[Any, ...]:
            def publish(stack: _Stack) -> None:
                known_workstream(WS)
                for kind in publications:
                    trail.log_decision("publish_change", workstream=WS, repo_slug="acme-sample", phase="publish",
                                       why="published", result="published",
                                       evidence={"repo": REPO, "change_id": 7, "head_sha": stack.fx.child_sha,
                                                 "branch": "feat/child", "base_branch": "feat/parent",
                                                 "url": CANONICAL, **(conflict[1] if kind == "conflict" else {})})

            seed: dict[str, Any] = {"child_repo": "acme/other"} if handoff is None else \
                {"handoff": conflict[0] if handoff == "conflict" else {}}
            with _world() as home:
                stack, rc, res = self.run_stack(home, setup=publish, **seed)
                return (rc, res.get("merged"), len(_merged_rows(5)), len(_merged_rows(7)),
                        ["pr", "view", "7"] in [c[:3] for c in stack.gh.calls])

        for name, conflict in _CONFLICTS.items():
            for place, (handoff, publications) in _PLACEMENTS.items():
                with self.subTest(conflict=name, place=place):
                    self.assertEqual(cell(handoff, publications, conflict), (0, True, 1, 0, False))
        for handoff, publications in (("canonical", ()), (None, ("canonical",)), ("canonical", ("canonical",) * 2)):
            with self.subTest(agreeing=(handoff, publications)):
                self.assertEqual(cell(handoff, publications, ({}, {})), (0, True, 1, 1, True))

    def test_identity_agreement_is_order_independent(self) -> None:
        """The pure rule: absent items never conflict, any one conflicting item refuses in every order, and a record
        names the Change by its repository and number or by any URL reading as it on any host or forge."""
        from itertools import permutations

        from factonio.repos.absorption import IdentityRecord, identity_refusal, names_change

        good = IdentityRecord(REPO, (7, None), (CANONICAL, ""))
        self.assertIsNone(identity_refusal(CANONICAL, REPO, 7, [good, IdentityRecord(None, (None,), (None,))]))
        bad = [IdentityRecord(REPO, (7,), (url,)) for url in _URL_FORMS.values()]
        bad += [IdentityRecord("acme/other", (7,), (CANONICAL,)), IdentityRecord("ACME/sample", (7,), ()),
                IdentityRecord(REPO, (8,), ()), IdentityRecord(REPO, (True,), ()), IdentityRecord(REPO, ("7",), ()),
                IdentityRecord(REPO, (7,), (7,)), IdentityRecord(7, (7,), ()), IdentityRecord(None, (), (), True)]
        for record in bad:
            for order in permutations([good, record, good]):
                with self.subTest(record=record, order=order):
                    self.assertIsNotNone(identity_refusal(CANONICAL, REPO, 7, order))
        self.assertIsNotNone(identity_refusal(None, REPO, 7, [good]))
        self.assertTrue(all(names_change(IdentityRecord(None, (), (u,)), REPO, 7) for u in _URL_FORMS.values()
                            if not u.endswith(("/8", "not-a-change-url", "other/pull/7"))))
        self.assertTrue(names_change(IdentityRecord(None, (7,), ()), REPO, 7, card_repo="Acme/Sample"))
        for record in (IdentityRecord("acme/other", (7,), ("https://github.com/acme/other/pull/7",)),
                       IdentityRecord(REPO, (8,), (f"https://github.com/{REPO}/pull/8",)),
                       IdentityRecord(None, (7,), ()), IdentityRecord(REPO, (True,), ("not-a-change-url",))):
            with self.subTest(unnamed=record):
                self.assertFalse(names_change(record, REPO, 7))

    def test_a_recorded_closed_child_is_never_absorbed(self) -> None:
        """A child with an active close record gets no merged row though its forge later reads it merged; a refused
        close recorded nothing closed. The parent's landing stands either way."""
        from factonio import trail

        cases = {"abandoned": ("abandoned", {"change_closed": True}, False), "closed": ("closed", {"closed": True}, False),
                 "partial close": ("error", {"change_closed": True}, False),
                 "refused close": ("refused", {"change_closed": False}, True)}
        for name, (result, flags, settled) in cases.items():
            with self.subTest(name), _world() as home:
                def close(stack: _Stack, result: str = result, flags: dict[str, Any] = flags) -> None:
                    known_workstream(WS)
                    trail.log_decision("close_change", workstream=WS, repo_slug="acme-sample", phase="merge",
                                       why="closed", evidence={"repo": REPO, "change_id": 7, **flags}, result=result)

                stack, rc, res = self.run_stack(home, setup=close)
                self.assertEqual((rc, res.get("merged"), len(_merged_rows(5))), (0, True, 1), res)
                self.assertEqual((len(_merged_rows(7)), "absorbed_changes" in res), (int(settled), settled))

    def test_the_build_record_locators_keep_each_callers_failure_policy(self) -> None:
        """The pause gate and absorption share `build_records`: an unparseable Build target is a pause-gate match
        (fail closed) but no absorption locator; an unreadable board is state_unknown to the pause gate and an error
        the absorption lookup logs."""
        import sqlite3

        from factonio.config.config import get_repo
        from factonio.repos.absorbed_stack import tracked_children
        from factonio.repos.pause_gate import forge_pause_refusal, recording_workstreams

        with _world() as home:
            with _no_settle():
                self.run_stack(home)
            entry = get_repo(REPO)
            self.assertEqual(tracked_children(entry, 5, "feat/parent"), {7: (WS, self.ids["child"])})
            self.assertEqual(recording_workstreams(REPO, 99), [])
            with mock.patch("factonio.repos.build_records.card_targets", side_effect=ValueError("unparseable")):
                self.assertEqual(tracked_children(entry, 5, "feat/parent"), {})
                self.assertEqual(recording_workstreams(REPO, 99), [WS])
            with mock.patch("factonio.repos.build_records.open_board_ro", side_effect=sqlite3.OperationalError("x")):
                self.assertRaises(sqlite3.Error, tracked_children, entry, 5, "feat/parent")
                self.assertEqual((forge_pause_refusal(None, REPO, 7, "landing") or {}).get("blocked_by"),
                                 "state_unknown")

    def test_the_child_row_is_reserved_provenance_of_the_parent_landing(self) -> None:
        from factonio import trail

        with _world() as home:
            stack, rc, res = self.run_stack(home)
            self.assertEqual(rc, 0, res)
            (parent,), (child,) = _merged_rows(5), _merged_rows(7)
            self.assertEqual(res["absorbed_changes"], [{"change_id": 7, "decision_id": child["id"], "status": "written"}])
            self.assertEqual((child["decision"], child["phase"], child["workstream"], child["card_id"], child["actor"]),
                             ("land_change", "merge", WS, self.ids["child"], parent["actor"]))
            ev = child["evidence"]
            self.assertEqual({k: ev[k] for k in ("absorbed", "parent_land_decision_id", "parent_change_id",
                                                 "parent_head_sha", "child_merge_sha", "target_branch", "repo",
                                                 "head_sha", "landed_sha", "method", "delete_branch", "merged")},
                             {"absorbed": True, "parent_land_decision_id": parent["id"], "parent_change_id": 5,
                              "parent_head_sha": stack.head, "child_merge_sha": stack.merge,
                              "target_branch": "feat/parent", "repo": REPO, "head_sha": stack.fx.child_sha,
                              "landed_sha": parent["evidence"]["landed_sha"], "method": None, "delete_branch": False,
                              "merged": True})
            self.assertEqual((ev["child_merged_at"], ev["parent_merged_at"]), ("2026-12-17T10:00:00Z", PARENT_AT))
            self.assertNotEqual(ev["child_merge_sha"], ev["landed_sha"])  # the stack merge, not the trunk commit
            self.assertFalse({k for k in ev if "countersign" in k or "specialist" in k or "review" in k}
                             | {"worktree_cleanup", "countersigned"} & set(ev))
            self.assertIn("land_change", trail.RESERVED_SYSTEM_DECISIONS)
            with self.assertRaisesRegex(ValueError, "reserved"):
                trail.log_decision("land_change", workstream=WS, evidence={"change_id": 7, "repo": REPO},
                                   result="merged", reject_reserved=True)
            self.assertEqual(len(_merged_rows(7)), 1)

    def test_replays_and_concurrent_settlements_write_one_row(self) -> None:
        from factonio.config.config import get_repo
        from factonio.repos.absorbed_stack import settle_absorbed_children

        with _world() as home:
            with _no_settle():
                stack, rc, res = self.run_stack(home)
            self.assertEqual((rc, _merged_rows(7)), (0, []), res)
            (parent,) = _merged_rows(5)
            outcomes: list[dict[str, Any]] = []

            def settle() -> None:
                again = dict(res)
                settle_absorbed_children(get_repo(REPO), REPO, 5, again, parent, actor="orchestrator")
                outcomes.extend(again.get("absorbed_changes") or [])

            with stack.patched():
                threads = [threading.Thread(target=settle) for _ in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                settle()
            (child,) = _merged_rows(7)
            self.assertEqual(sorted(o["status"] for o in outcomes), ["existing"] * 4 + ["written"])
            self.assertEqual({o["decision_id"] for o in outcomes}, {child["id"]})

    def test_a_direct_landing_is_never_duplicated_or_overwritten(self) -> None:
        from factonio import trail

        with _world() as home:
            def direct(stack: _Stack) -> None:
                known_workstream(WS)
                trail.log_decision("land_change", workstream=WS, repo_slug="acme-sample", phase="merge", why="direct",
                                   evidence={"change_id": 7, "repo": REPO, "merged": True}, result="merged")

            stack, rc, res = self.run_stack(home, setup=direct)
            self.assertEqual(rc, 0, res)
            (row,) = _merged_rows(7)
            self.assertNotIn("absorbed", row["evidence"])
            self.assertEqual(res["absorbed_changes"], [{"change_id": 7, "decision_id": row["id"], "status": "existing"}])

    def test_an_inactive_parent_landing_writes_nothing(self) -> None:
        from factonio import trail
        from factonio.foundation.ports import ChangeMerge
        from factonio.repos.absorbed_stack import ParentNotActive, parent_landing, record_absorbed

        with _world() as home:
            with _no_settle():
                _stack, rc, res = self.run_stack(home)
            (parent,) = _merged_rows(5)
            merge = ChangeMerge(7, "merged", "feat/child", "feat/parent", SHA_B, "2026-12-17T10:00:00Z", SHA_C, False)
            trail.log_decision("land_change_note", workstream=WS, why="supersede", supersedes_id=parent["id"])
            for row in ({"id": "d_unknown"}, parent):
                with self.subTest(row=row["id"]), self.assertRaises(ParentNotActive):
                    record_absorbed(REPO, REPO, row, parent_landing(5, res), None, merge, workstream=WS, card_id="",
                                    actor="orchestrator")
            self.assertEqual(_merged_rows(7), [])

    def test_an_unreadable_build_handoff_refuses_the_child_whatever_its_age(self) -> None:
        """A child Build run whose recorded metadata is not a readable handoff object is an unknown identity claim,
        older or newer than its canonical handoff: the parent lands alone. Blank metadata records nothing and settles;
        the pause gate's `run_handoffs` still reads either as ``{}``."""
        from factonio.repos.build_records import readable_handoffs, run_handoffs

        for name, raw in {**_UNREADABLE, **_BLANK}.items():
            runs = [{"metadata": raw}]
            self.assertEqual((run_handoffs(runs), readable_handoffs(runs)), ([{}], [None if name in _UNREADABLE else {}]))
            for older in (True, False):
                with self.subTest(name, older=older), _world() as home:
                    stack, rc, res = self.run_stack(
                        home, seeded=lambda ids, raw=raw, older=older: _add_run(ids["child"], raw, older=older))
                    self.assertEqual(rc, 0, res)
                    if name in _UNREADABLE:
                        self.assert_unsettled(stack, res)
                    else:
                        self.assertEqual((len(_merged_rows(5)), len(_merged_rows(7))), (1, 1), res)

    def test_a_parent_whose_head_is_not_in_the_registered_repository_delivers_no_child(self) -> None:
        """The child merged into ``acme/sample:feat/parent``; a parent whose head is a same-named fork branch, or
        whose head repository the forge does not attest, lands alone. The same-repository parent settles it."""
        fork = {"nameWithOwner": "fork-owner/sample"}
        cases: dict[str, tuple[dict[str, Any], bool]] = {
            "fork head": (dict(isCrossRepository=True, headRepository=fork), False),
            "fork head, no flag": (dict(isCrossRepository=None, headRepository=fork), False),
            "fork-named head, same-repository flag": (dict(headRepository=fork), False),
            "unknown cross-repository flag": (dict(isCrossRepository=None), False),
            "unreadable head repository": (dict(headRepository={"nameWithOwner": 7}), False),
            "registered head repository": (dict(headRepository={"nameWithOwner": REPO}), True),
            "same repository, head not named": ({}, True),
        }
        for name, (parent, settled) in cases.items():
            with self.subTest(name), _world() as home:
                stack, rc, res = self.run_stack(home, setup=lambda s, parent=parent: s.nodes[5].update(parent))
                self.assertEqual(rc, 0, res)
                if settled:
                    self.assertEqual((len(_merged_rows(5)), len(_merged_rows(7))), (1, 1), res)
                else:
                    self.assert_unsettled(stack, res)

    def test_another_workstreams_claim_on_the_child_refuses_it_whatever_its_base_or_order(self) -> None:
        """A Build or a Build-less publication of another (or an unknown) Workstream naming child #7, older or newer
        than the locator's records and whatever base it recorded: the parent lands alone and the plan stays
        waiting. The same Workstream's publication against another base still settles the child once."""
        for kind, base, workstream in _RIVALS:
            for older in (True, False):
                with self.subTest(kind=kind, base=base, workstream=workstream, older=older), _world() as home:
                    if older:
                        _rival(kind, base, workstream)
                    stack, rc, res = self.run_stack(
                        home, seeded=None if older else lambda ids, a=(kind, base, workstream): _rival(*a))
                    self.assertEqual(rc, 0, res)
                    self.assert_unsettled(stack, res)
        for control in (lambda ids: _rival("publication", "main", WS), _unrelated_unscoped_build):
            with self.subTest(control=control), _world() as home:
                stack, rc, res = self.run_stack(home, seeded=control)
                self.assertEqual((rc, len(_merged_rows(5)), len(_merged_rows(7))), (0, 1, 1), res)
                self.assertEqual((stack.detail()["status"], stack.detail()["done_units"]), ("done", 2))


def _register_gitlab(local: Path) -> None:
    from factonio.repos import add_repo

    add_repo("https://gitlab.com/acme/sample", local_path=str(local), clone=False, inspect_remote=False,
             publish_policy="auto")


def _mr(iid: int, source: str, target: str, sha: str, state: str = "merged", **extra: Any) -> dict[str, Any]:
    return {"iid": iid, "state": state, "source_branch": source, "target_branch": target, "sha": sha,
            "source_project_id": 1, "target_project_id": 1, "web_url": f"https://gitlab.com/{REPO}/-/merge_requests/{iid}",
            "merged_at": None, "merge_commit_sha": None, "squash_commit_sha": None, **extra}


def land_gitlab(test: Any, home: Path, child: dict[str, Any], *, parent: Optional[dict[str, Any]] = None,
                parent_cross: Optional[bool] = False, seeded: Optional[Callable[[dict[str, str]], Any]] = None,
                follow_up: bool = True, **seed: Any) -> tuple[_Stack, dict[str, Any]]:
    """Land MR !5 through the registered CLI on a GitLab registration whose MR !7 merged into its branch. The real
    adapter lands it: its merge PUT squashes the parent and its readback of !5 is the merged MR (``parent``
    overrides its fields; by default it targets ``main`` and names the squash commit)."""
    from factonio.adapters.forges.gitlab import GitLabForgeAdapter
    from factonio.foundation.ports import ChangeState

    stack = _Stack(test, home, register=_register_gitlab, follow_up=follow_up)
    test.ids = _seed(stack.head, [(CHILD[0], CHILD[1], stack.fx.child_sha, CHILD[2])],
                     url=lambda repo, n: f"https://gitlab.com/{repo}/-/merge_requests/{n}", **seed)
    if seeded is not None:
        seeded(test.ids)
    mrs = {5: _mr(5, "feat/parent", "main", stack.head, "opened"),
           7: _mr(7, "feat/child", "feat/parent", stack.fx.child_sha, merged_at="2026-12-17T10:00:00Z",
                  **{"merge_commit_sha": stack.merge, **child})}
    if mrs[7]["squash_commit_sha"] == "?":  # a squash merge request names only its squash commit
        mrs[7]["squash_commit_sha"] = stack.merge
    live = ChangeState(forge="gitlab", change_id=5, state="open", head_sha=stack.head, head_branch="feat/parent",
                       base_branch="main", mergeable=True, approved=True, is_cross_repository=parent_cross,
                       url=f"https://gitlab.com/{REPO}/-/merge_requests/5")

    def api(adapter: Any, repo: Any, path: str, *fields: str, method: str = "GET", **kw: Any) -> Any:
        if path.startswith("/merge_requests?"):  # the parent's open children: none
            return _proc("[]")
        test.assertEqual((path, method), ("/merge_requests/5/merge", "PUT"))
        stack.fx.squash_merge_parent()
        merged = {"merged_at": PARENT_AT, "squash_commit_sha": _git(stack.fx.seed, "rev-parse", "main~1"), **(parent or {})}
        mrs[5] = _mr(5, "feat/parent", "main", stack.head, **merged)
        return _proc("{}")

    with mock.patch.object(GitLabForgeAdapter, "inspect_change", return_value=live), \
            mock.patch.object(GitLabForgeAdapter, "_api", api), \
            mock.patch.object(GitLabForgeAdapter, "source_branch_exists", return_value=True), \
            mock.patch.object(GitLabForgeAdapter, "_mr", lambda adapter, repo, iid, **_: mrs[iid]):
        rc, out, err = _cli()("land-change", REPO, "5", "--expected-head-sha", stack.head, "--method", "squash",
                              "--workstream", WS, "--json")
    test.assertEqual(rc, 0, (out, err))
    return stack, json.loads(out)


class TestMixedStack(_Case):
    """Remote adapter parity, open and closed siblings, partial results, progress and manual Done eligibility."""

    def test_github_and_gitlab_attest_the_same_merge_facts(self) -> None:
        from factonio.adapters.forges.github import GitHubForgeAdapter, merge_from_view
        from factonio.adapters.forges.gitlab import GitLabForgeAdapter, merge_from_mr
        from factonio.adapters.forges.local import LocalForgeAdapter
        from factonio.foundation.ports import ChangeMerge, ForgeError, LandReq, RepoIdentity

        want = ChangeMerge(7, "merged", "feat/child", "feat/parent", SHA_A, "2026-12-17T10:00:00Z", SHA_B, False,
                           "https://x/7")
        gh = merge_from_view({"number": 7, "state": "MERGED", "headRefName": "feat/child", "headRefOid": SHA_A,
                              "baseRefName": "feat/parent", "isCrossRepository": False, "url": "https://x/7",
                              "mergedAt": "2026-12-17T10:00:00Z", "mergeCommit": {"oid": SHA_B}})
        gl = merge_from_mr(_mr(7, "feat/child", "feat/parent", SHA_A, merged_at="2026-12-17T10:00:00Z",
                               merge_commit_sha=SHA_B, squash_commit_sha=SHA_C, web_url="https://x/7"))
        self.assertEqual((gh, gl), (want, want))
        cases = {
            "squash only": (dict(squash_commit_sha=SHA_C), SHA_C, False),
            "fast-forward attests none": ({}, None, False),
            "fork": (dict(merge_commit_sha=SHA_B, source_project_id=2), SHA_B, True),
        }
        for name, (extra, sha, cross) in cases.items():
            with self.subTest(name):
                got = merge_from_mr(_mr(7, "feat/child", "feat/parent", SHA_A, merged_at="t", **extra))
                self.assertEqual((got.merge_sha, got.is_cross_repository), (sha, cross))
        refs = {"head_sha": SHA_A, "base_sha": SHA_C}
        self.assertIsNone(merge_from_mr({**_mr(7, "a", "b", SHA_A), "diff_refs": refs}).base_sha, "a stored diff attests no base")
        opened = merge_from_mr(_mr(7, "a", "b", SHA_A, "opened", merged_at="t", merge_commit_sha=SHA_B))
        self.assertEqual((opened.state, opened.merged_at, opened.merge_sha), ("open", None, None))
        listed = merge_from_view({"number": 7, "state": "OPEN", "mergeCommit": {"oid": SHA_B}, "mergedAt": "t"})
        self.assertEqual((listed.merge_sha, listed.merged_at, listed.is_cross_repository), (None, None, None))
        for bad in (lambda: merge_from_view({"number": 7, "state": "DRAFT"}),
                    lambda: merge_from_mr(_mr(7, "a", "b", SHA_A, "weird"))):
            self.assertRaises(ForgeError, bad)
        repo = RepoIdentity("gitlab", None, REPO, "acme-sample")
        with mock.patch.object(GitLabForgeAdapter, "_mr", lambda self, r, iid, **_: _mr(8, "a", "b", SHA_A)):
            self.assertRaisesRegex(ForgeError, "not !7", GitLabForgeAdapter().inspect_merge, repo, 7)
        with mock.patch.object(GitHubForgeAdapter, "_pr_view", lambda self, r, ref, f, **_: {"number": 8, "state": "OPEN"}):
            self.assertRaisesRegex(ForgeError, "not #7", GitHubForgeAdapter().inspect_merge, repo, 7)
        view = {"number": 7, "state": "MERGED", "baseRefName": "release/1", "mergeCommit": {"oid": SHA_B},
                "mergedAt": "2026-12-17T00:00:00Z"}
        rows = [{"before": SHA_A, "after": SHA_C}, {"before": SHA_C, "after": SHA_B}]
        first = f"repos/{REPO}/activity?ref=refs%2Fheads%2Frelease%2F1&activity_type=pr_merge&per_page=100"

        def page(answer: Any, cursor: str = "") -> Any:
            links = '<https://x/y?before=p>; rel="prev"' + (f', <https://x/y?per_page=100&after={cursor}>; rel="next"' if cursor else "")
            return _proc(f"HTTP/2.0 200 OK\r\nEtag: x\r\nLink: {links}\r\n\r\n{json.dumps(answer)}")

        later, older = [{**rows[0], "timestamp": "2026-12-16T23:59:59Z"}], [{**rows[0], "timestamp": "2026-12-15T10:00:00Z"}]
        one, two = [first], [first, f"{first}&after=c%3D1"]
        for name, state, answers, full, base, asked in (
                ("named", "MERGED", [page(rows, "c%3D1")], True, SHA_C, one), ("not asked", "MERGED", [], False, None, []),
                ("open", "OPEN", [], True, None, []), ("not named", "MERGED", [page(rows[:1])], True, None, one),
                ("no commit", "MERGED", [page([{"before": "x", "after": SHA_B}])], True, None, one),
                ("unreadable", "MERGED", [page({"message": "Not Found"})], True, None, one),
                ("no headers", "MERGED", [_proc(json.dumps(rows))], True, None, one),
                ("on the next page", "MERGED", [page(later, "c%3D1"), page(rows[1:])], True, SHA_C, two),
                ("next page unreadable", "MERGED", [page(later, "c%3D1"), page({})], True, None, two),
                ("before that day", "MERGED", [page(older, "c%3D1")], True, None, one)):
            with self.subTest("base before", github=name), \
                    mock.patch.object(GitHubForgeAdapter, "_pr_view", return_value={**view, "state": state}), \
                    mock.patch.object(GitHubForgeAdapter, "_gh", side_effect=answers) as gh_api:
                self.assertEqual(GitHubForgeAdapter().inspect_merge(repo, 7, full=full).base_sha, base)
                self.assertEqual([c.args[1] for c in gh_api.call_args_list], [["api", path, "--include"] for path in asked])
        def pushed(start: Any, to: str, ref: str = "b", kind: str = "branch") -> dict[str, Any]:
            return {"push_data": {"ref_type": kind, "ref": ref, "commit_from": start, "commit_to": to}}

        ours, head = [pushed(SHA_A, SHA_C), pushed(SHA_C, SHA_B)], [pushed(SHA_C, SHA_A)]
        for name, extra, answer, full, base in (
                ("merge", {"merge_commit_sha": SHA_B}, ours, True, SHA_C), ("squash", {"squash_commit_sha": SHA_B}, ours, True, SHA_C),
                ("fast-forward", {}, head, True, SHA_C), ("not asked", {}, head, False, None),
                ("open", {"state": "opened"}, head, True, None), ("not named", {}, ours, True, None),
                ("another branch", {}, [pushed(SHA_C, SHA_A, ref="c")], True, None),
                ("a tag", {}, [pushed(SHA_C, SHA_A, kind="tag")], True, None),
                ("pushed twice from one commit", {}, head * 2, True, SHA_C),
                ("pushed from two commits", {}, [*head, pushed(SHA_B, SHA_A)], True, None),
                ("no commit", {}, [pushed(None, SHA_A)], True, None), ("a new branch", {}, [pushed("0" * 40, SHA_A)], True, None),
                ("no push", {}, [{"push_data": None}], True, None), ("unreadable", {}, {"message": "403"}, True, None)):
            with self.subTest("base before", gitlab=name), \
                    mock.patch.object(GitLabForgeAdapter, "_mr", lambda self, r, iid, extra=extra, **_: _mr(7, "a", "b", SHA_A, **extra)), \
                    mock.patch.object(GitLabForgeAdapter, "_project_path", return_value=None), \
                    mock.patch.object(GitLabForgeAdapter, "_api", return_value=_proc(json.dumps(answer))) as api:
                self.assertEqual(GitLabForgeAdapter().inspect_merge(repo, 7, full=full).base_sha, base)
                self.assertEqual([c.args[1] for c in api.call_args_list],
                                 ["/events?action=pushed&per_page=100&page=1"] if full and name != "open" else [])
        at = {"merged_at": "2026-12-17T00:30:00+01:00"}
        for name, second, base in (("on the next page", head, SHA_C), ("on both pages, from two commits", [pushed(SHA_B, SHA_A)], None)):
            pages = [[*(head if base is None else ours[:1]), *ours[:1] * 99], second]
            with self.subTest("base before", gitlab=name), \
                    mock.patch.object(GitLabForgeAdapter, "_mr", lambda self, r, iid, **_: _mr(7, "a", "b", SHA_A, **at)), \
                    mock.patch.object(GitLabForgeAdapter, "_project_path", return_value=None), \
                    mock.patch.object(GitLabForgeAdapter, "_api", side_effect=[_proc(json.dumps(p)) for p in pages]) as api:
                self.assertEqual(GitLabForgeAdapter().inspect_merge(repo, 7, full=True).base_sha, base)
                self.assertEqual([c.args[1] for c in api.call_args_list], [
                    f"/events?action=pushed&after=2026-12-14&before=2026-12-18&per_page=100&page={n}" for n in (1, 2)])
        self.assertRaises(ForgeError, LocalForgeAdapter().inspect_merge, RepoIdentity("local", None, "local/x", "x"), "b")
        landed = _mr(5, "feat/parent", "main", SHA_A, merged_at=PARENT_AT, squash_commit_sha=SHA_C)
        with mock.patch.object(GitLabForgeAdapter, "_mr", side_effect=[_mr(5, "feat/parent", "main", SHA_A, "opened"),
                                                                        landed]), \
                mock.patch.object(GitLabForgeAdapter, "_api", return_value=_proc("{}")):
            result = GitLabForgeAdapter().land_change(LandReq(repo, 5, SHA_A, "squash"))
        self.assertEqual((result.merged, result.merged_at, result.landed_sha, result.merged_base_branch,
                          result.merge_commit_sha), (True, PARENT_AT, SHA_C, "main", SHA_C))

    def land_gitlab(self, home: Path, child: dict[str, Any], **kwargs: Any) -> tuple[_Stack, dict[str, Any]]:
        return land_gitlab(self, home, child, **kwargs)

    def test_a_gitlab_parent_landing_settles_its_absorbed_merge_request(self) -> None:
        for name, child, settled in (("merge commit", {}, True),
                                     ("squash commit", dict(merge_commit_sha=None, squash_commit_sha="?"), True),
                                     ("fork", dict(source_project_id=2), False),
                                     ("fast-forward", dict(merge_commit_sha=None, squash_commit_sha=None), False)):
            with self.subTest(name), _world() as home:
                stack, res = self.land_gitlab(home, child)
                self.assertTrue(res["merged"], res)
                self.assertEqual((res["head_branch"], res["default_branch"], res["verified_head_sha"]),
                                 ("feat/parent", "main", stack.head))
                self.assertEqual(len(_merged_rows(7)), int(settled))
                self.assertEqual(stack.detail()["done_units"], 1 + int(settled))
        for name, cross in (("cross-project parent", True), ("unknown parent project", None)):
            with self.subTest(name), _world() as home:
                stack, res = self.land_gitlab(home, {}, parent_cross=cross)
                self.assertEqual((res["merged"], res["is_cross_repository"], res["head_repository"]), (True, cross, None))
                self.assertEqual((len(_merged_rows(5)), _merged_rows(7)), (1, []))
        for raw in _UNREADABLE.values():
            for older in (True, False):
                with self.subTest(raw, older=older), _world() as home:
                    stack, res = self.land_gitlab(
                        home, {}, seeded=lambda ids, raw=raw, older=older: _add_run(ids["child"], raw, older=older))
                    self.assertEqual((res["merged"], len(_merged_rows(5)), _merged_rows(7)), (True, 1, []))
        with _world() as home:  # a legacy Verify that records no head lands the merge request alone
            stack, res = self.land_gitlab(home, {}, verify="legacy")
            self.assertEqual((res["merged"], res["verified_head_sha"], _merged_rows(7)), (True, None, []), res)

    def test_another_workstreams_claim_on_a_gitlab_child_refuses_it(self) -> None:
        url = f"https://gitlab.com/{REPO}/-/merge_requests/7"
        for kind, base, workstream in _RIVALS:
            for older in (True, False):
                with self.subTest(kind=kind, base=base, workstream=workstream, older=older), _world() as home:
                    if older:
                        _rival(kind, base, workstream, url)
                    stack, res = self.land_gitlab(
                        home, {}, seeded=None if older else lambda ids, a=(kind, base, workstream): _rival(*a, url))
                    self.assertEqual((res["merged"], len(_merged_rows(5)), _merged_rows(7)), (True, 1, []), res)
                    self.assertEqual((stack.detail()["status"], stack.detail()["done_units"]), ("waiting", 1))
        unrelated = partial(_unrelated_unscoped_build, url=f"https://gitlab.com/{REPO}/-/merge_requests/8")
        for control in (lambda ids: _rival("publication", "main", WS, url), unrelated):
            with self.subTest(control=control), _world() as home:
                stack, res = self.land_gitlab(home, {}, seeded=control)
                self.assertEqual((len(_merged_rows(5)), len(_merged_rows(7)), stack.detail()["done_units"]),
                                 (1, 1, 2))

    def test_open_closed_and_unreadable_siblings_keep_their_rules(self) -> None:
        from factonio.repos import restack_stack

        with _world() as home:
            stack = _Stack(self, home)
            shas = {n: stack.fx.add_child(f"feat/c{n}", {f"c{n}.txt": f"{n}\n"}) for n in (8, 9, 10)}
            stack.nodes.update({
                8: dict(_pr_node(8, "feat/c8", shas[8], "feat/parent"), isCrossRepository=False),
                9: dict(_pr_node(9, "feat/c9", shas[9], "feat/parent", "CLOSED"), isCrossRepository=False),
                10: dict(_pr_node(10, "feat/c10", shas[10], "feat/parent", "MERGED"), isCrossRepository=False,
                         mergedAt="2026-12-17T10:00:00Z", mergeCommit={"oid": stack.merge}),
            })
            stack.failing_views.add(10)
            stack.open_children = [{"number": 8, "headRefName": "feat/c8"}]
            _seed(stack.head, [(CHILD[0], CHILD[1], stack.fx.child_sha, CHILD[2]),
                               *[(f"c{n}", n, shas[n], "feat/parent") for n in (8, 9, 10)]], planned=5)
            rc, res = stack.land()
            self.assertEqual(rc, 0, res)
            self.assertEqual([c["change_id"] for c in res["absorbed_changes"]], [7])
            self.assertEqual([len(_merged_rows(n)) for n in (5, 7, 8, 9, 10)], [1, 1, 0, 0, 0])
            detail = stack.detail()
            self.assertEqual((detail["status"], detail["done_units"]), ("waiting", 2))
            with stack.patched():
                restacked = restack_stack(REPO, parent_pr=5, push=False, retarget=False, workstream=WS)
            self.assertEqual([r["pr_number"] for r in restacked["results"]], [8])  # only the open child
            self.assertEqual((len(_merged_rows(7)), stack.detail()["done_units"]), (1, 2))  # counted once

    def test_progress_and_manual_done_follow_the_settled_child(self) -> None:
        for name, setup, done in (("absorbed", None, True), ("unsettled", _Stack.rewrite_parent, False)):
            with self.subTest(name), _world() as home:
                stack, rc, res = self.run_stack(home, setup=setup, planned=3)
                self.assertEqual(rc, 0, res)
                detail = stack.detail()
                self.assertEqual((detail["status"], detail["done_units"]), ("waiting", 1 + int(done)))
                with _client() as client:
                    marked = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
                if done:
                    self.assertEqual((marked.status_code, marked.json()["done"]), (200, True), marked.text)
                    self.assertEqual(stack.detail()["status"], "done")
                else:
                    self.assertEqual(marked.status_code, 409, marked.text)
                    self.assertIn("neither merged nor closed", marked.text)
