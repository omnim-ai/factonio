"""Gating and landing a published Unit on the owner's fork, its readback, its record and the local integration branch.
``-k ForkLandFlow`` is normal use, ``-k ForkLandGuard`` refusal, races and partial failure.

Real Git histories, offline: the in-memory GitHub or GitLab of `test_fork_publish` also serves the Merge Gate and really
merges in the fork's bare repository."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterator, Mapping, Optional
from unittest import mock
from urllib.parse import quote

from tests import test_merge_method_and_ask_defaults as ask_suite
from tests._env import WORKER_ORIGINS, worker_origin
from tests._repo_fixtures import _cli, _commit, _git, _set_repo_field, _trail_rows
from tests.test_fork_publish import FORGES, _failed, _Fork, _fork, _losing
from tests.test_integration_delivery import _prompting
from tests.test_integration_workflow import GITHUB, _Flow, _run

LAND, GATE = "factonio_land_change", "factonio_change_gate"
OTHER = "f" * 40
PAGE = {"pageInfo": {"hasNextPage": False, "endCursor": None}}


def _now() -> str:
    """The moment of a merge as a forge writes it."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Land(_Fork):
    """A `_Fork` whose Changes can be gated and merged. ``facts`` is what the forge says about them; ``on`` / ``after`` also
    take ``merge``, ``gate`` and ``view``. ``merges`` holds the argv of every merge request."""

    def __init__(self, fx: _Flow, present: bool) -> None:
        super().__init__(fx, present)
        self.gate_tool, self.land_tool = ask_suite._tool(GATE), ask_suite._tool(LAND)
        self.facts: dict[str, Any] = {}
        self.merges: list[list[str]] = []
        self.seen: dict[str, Any] = {}  # the Change read last

    # --- the forge ---

    def forge(self, args: list[str], **kw: Any) -> Any:
        if args[:2] == ["pr", "merge"] or "PUT" in args:
            return self._merge(args)
        if args[:2] == ["api", "graphql"]:
            return self._graphql(args)
        if args[:2] == ["pr", "view"]:
            return self._fault("view", self.on) or self._read(args)
        path = args[3] if args[:2] == ["api", "--method"] else ""
        if path == "projects/20":
            return self._json(args, {"id": 20, "path_with_namespace": self.fx.config["fork_repo"]})
        if "/pipelines/" in path or "/merge_requests/" in path:
            return self._gitlab(args, path)
        return super().forge(args, **kw)

    def _bare(self) -> Path:
        return self.fx.bares["fork" if self.repo == self.fx.config["fork_repo"] else "origin"]

    def _json(self, args: list[str], body: Any) -> Any:
        return subprocess.CompletedProcess(args, 0, json.dumps(body), "")

    def _pr(self, c: dict[str, Any]) -> dict[str, Any]:
        return {**super()._pr(c), "mergedAt": c.get("at"), "mergeCommit": c.get("merge") and {"oid": c["merge"]}}

    def _mr(self, c: dict[str, Any]) -> dict[str, Any]:
        ok = self.facts.get("mergeable", True)
        return {**super()._mr(c), "merged_at": c.get("at"), "merge_commit_sha": c.get("merge"),
                "has_conflicts": ok is False, "detailed_merge_status": {True: "mergeable", False: "conflict", None: "checking"}[ok],
                "diff_refs": {"head_sha": self._sha(c), "base_sha": self.integ},
                "head_pipeline": {"id": 5, "sha": self._sha(c), "project_id": 20,
                                  "status": {"pass": "success", "fail": "failed", "pending": "running"}[self._ci()]}}

    def _ci(self) -> str:
        return str(self.facts.get("ci", "pass"))

    def _gitlab(self, args: list[str], path: str) -> Any:
        assert path.startswith((f"projects/{quote(self.repo, safe='')}/", "projects/20/")), path
        name = path.split("?")[0].rsplit("/", 1)[1]
        if name == "approvals":
            return self._json(args, {"approved": self.facts.get("approved", True)})
        if name == "discussions":
            notes = [{"id": 1, "resolvable": True, "resolved": False, "body": "why?", "author": {"username": "rev"}}]
            quiet = [{"id": f"q{i}", "notes": []} for i in range(100)]  # the open thread is on the last page
            rows = [*quiet, {"id": "t", "notes": notes}] if self.facts.get("thread") else []
            at = int(path.partition("&page=")[2] or 1)
            return self._json(args, rows[(at - 1) * 100:at * 100])
        if name == "jobs":
            return self._json(args, [{"name": "test", "status": {"pass": "success", "fail": "failed", "pending": "running"}[
                self._ci()], "commit": {"id": self._sha(self.seen)}}])
        if name == "pipelines":
            return self._json(args, [])
        return self._fault("view", self.on) or self._json(args, self._mr(self._numbered(name)))

    def _numbered(self, number: Any) -> dict[str, Any]:
        self.seen = next(c for c in self.changes if str(c["id"]) == str(number))
        return self.seen

    def _graphql(self, args: list[str]) -> Any:
        values = dict(a.split("=", 1) for a in args if "=" in a)
        assert f"{values['owner']}/{values['name']}" == self.repo, values
        found = self._fault("gate", self.on)
        if found is not None:
            return found
        change = self._numbered(values["number"])
        last = "cursor" in values or "after" in values
        run = {"pass": ("COMPLETED", "SUCCESS"), "fail": ("COMPLETED", "FAILURE"), "pending": ("IN_PROGRESS", None)}[self._ci()]
        thread = {"id": "t", "isResolved": False, "isOutdated": False, "path": "a", "comments": {"nodes": [
            {"databaseId": 1, "body": "why?", "author": {"login": "rev", "__typename": "User"}}]}}
        threads: dict[str, Any] = {**PAGE, "nodes": [thread] if self.facts.get("thread") and last else []}
        if self.facts.get("thread") and not last:  # the open thread is on the last page
            threads["pageInfo"] = {"hasNextPage": True, "endCursor": "next"}
        tip = self.fx.ref(change["base"], self._bare())
        node = {**self._pr(change), "baseRef": {"target": {"oid": tip}}, "mergeStateStatus": "CLEAN", "reviewThreads": threads,
                "mergeable": {True: "MERGEABLE", False: "CONFLICTING", None: "UNKNOWN"}[self.facts.get("mergeable", True)],
                "reviewDecision": "APPROVED" if self.facts.get("approved", True) else "CHANGES_REQUESTED",
                "commits": {"nodes": [{"commit": {"oid": self._sha(change), "statusCheckRollup": {
                    "state": "SUCCESS", "contexts": {**PAGE, "nodes": [
                        {"__typename": "CheckRun", "name": "test", "status": run[0], "conclusion": run[1]}]}}}}]}}
        return self._json(args, {"data": {"repository": {"pullRequest": node, "defaultBranchRef": {"name": "trunk"}}}})

    def _merge(self, args: list[str]) -> Any:
        self.merges.append(args)
        found = self._fault("merge", self.on)
        if found is not None:
            return found
        gitlab = args[0] == "api"
        change = self._numbered(args[3].split("/")[-2] if gitlab else args[2])
        pinned = next(a for a in args if a.startswith("sha="))[4:] if gitlab else args[args.index("--match-head-commit") + 1]
        assert pinned == self._sha(change), "the merge is pinned to another head"
        self.merge(change, squash="squash=true" in args or "--squash" in args)
        late = self._fault("merge", self.after)
        return late if late is not None else self._json(args, {})

    def merge(self, change: dict[str, Any], squash: bool = True) -> None:
        """What the forge does for a merge request, or somebody in its web page."""
        bare, head = self._bare(), self._sha(change)
        base = self.fx.ref(change["base"], bare)
        tree = _git(bare, "merge-tree", "--write-tree", base, head)
        change["merge"] = _git(bare, "-c", "user.name=f", "-c", "user.email=f@f", "commit-tree", tree, "-p", base,
                               *([] if squash else ["-p", head]), "-m", "landed")
        _git(bare, "update-ref", f"refs/heads/{change['base']}", change["merge"])
        change.update(state="merged", sha=head, at=_now())

    # --- the caller's side ---

    def land_args(self, **over: Any) -> dict[str, Any]:
        args = {"repo": self.fx.slug, "workstream": self.ws, "target": "integration", "change_id": 7,
                "expected_head_sha": self.unit[1], **over}
        return {k: v for k, v in args.items() if v is not None}

    def land(self, **over: Any) -> dict[str, Any]:
        return dict(self.land_tool(self.land_args(**over)))

    def gate(self, **over: Any) -> dict[str, Any]:
        args = {"repo": self.fx.slug, "workstream": self.ws, "target": "integration", "change_id": 7, **over}
        return dict(self.gate_tool({k: v for k, v in args.items() if v is not None}))

    def lands(self) -> list[dict[str, Any]]:
        return list(reversed(_trail_rows("land_change")))

    def move_base(self, text: str = "sibling") -> str:
        """Another Unit lands on the fork."""
        _git(self.fx.seed, "fetch", "-q", "fork")
        return self.fx.advance("fork", "integ", text, start="fork/integ")

    def rebase(self, *, change: str = "", onto: str = "integ", amend: Callable[[Path], Any] = lambda seed: None) -> str:
        """The Unit's branch on the fork, rebased there by somebody; with ``change`` its patch differs too, as with an
        ``amend`` that changes its commit."""
        seed = self.fx.seed
        _git(seed, "fetch", "-q", "fork")
        _git(seed, "checkout", "-q", "--detach", f"fork/{onto}")
        _git(seed, "cherry-pick", self.unit[1])
        if change:
            _commit(seed, {f"{change}.txt": change}, change)
        amend(seed)
        sha = _git(seed, "rev-parse", "HEAD")
        _git(seed, "push", "-q", "-f", "fork", f"HEAD:refs/heads/{self.unit[0]}")
        return sha


@contextlib.contextmanager
def _landing(config: dict[str, str] = GITHUB, *, policy: str = "auto", published: bool = True,
             unit: Optional[Callable[[Path], Any]] = None) -> Iterator[_Land]:
    """``unit`` amends the Unit's commit before it is verified."""
    def commit(repo: Path, files: dict[str, str], msg: str) -> str:
        sha = _commit(repo, files, msg)
        if unit is not None and msg == "work":
            unit(repo)
            sha = _git(repo, "rev-parse", "HEAD")
        return sha

    with mock.patch("tests.test_integration_verify._commit", commit), \
            _fork(config, present=True, kind=_Land) as v, mock.patch("factonio.repos._run_gh", v.forge):
        _set_repo_field(v.fx.slug, integration_merge_policy=policy)
        if published:
            res = v.publish()
            assert res["published"], res
        yield v


def _lines(times: int = 1) -> Callable[[Path, dict[str, str], str], str]:
    """A `_commit` whose files hold their text ``times`` times, each on a line of its own."""
    return lambda repo, files, msg: _commit(repo, {name: f"{text}\n" * times for name, text in files.items()}, msg)


def _amended(files: Mapping[str, bytes] = MappingProxyType({}), *, gone: str = "", runs: str = "") -> Callable[[Path], None]:
    """Amend the commit so that ``files`` hold exactly that, ``gone`` is not in it and of the older files only ``runs`` is
    executable."""
    def amend(repo: Path) -> None:
        for name, content in files.items():
            (repo / name).write_bytes(content)
        if gone:
            (repo / gone).unlink()
        for name in ("collected.txt", "init.txt"):
            (repo / name).chmod(0o755 if name == runs else 0o644)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "--amend", "--no-edit")

    return amend


def _pointer(sha: str, ignore: str = "") -> Callable[[Path], None]:
    """Amend the commit so that the submodule ``lib`` points at ``sha``; ``ignore`` is what its ``.gitmodules`` says."""
    def amend(repo: Path) -> None:
        if ignore:
            _git(repo, "config", "-f", ".gitmodules", "submodule.lib.path", "lib")
            _git(repo, "config", "-f", ".gitmodules", "submodule.lib.url", "./lib")
            _git(repo, "config", "-f", ".gitmodules", "submodule.lib.ignore", ignore)
            _git(repo, "add", ".gitmodules")
        _git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sha},lib")
        _git(repo, "commit", "-q", "--amend", "--no-edit")

    return amend


class _Case(unittest.TestCase):
    def _refused(self, v: _Land, check: Any = None, **over: Any) -> dict[str, Any]:
        """A landing that asked for no merge, changed nothing anywhere and says so."""
        before, merges = (v.fx.remotes(), _git(v.fx.checkout, "for-each-ref", "refs/heads")), len(v.merges)
        res = v.land(**over)
        self.assertEqual((res["ok"], res.get("merged", False), res.get("queued", False)), (False, False, False), res)
        self.assertEqual((v.fx.remotes(), _git(v.fx.checkout, "for-each-ref", "refs/heads")), before, res)
        self.assertEqual(len(v.merges), merges, res)
        self.assertNotIn("merged", [r["result"] for r in v.lands()])
        if check is not None:
            self.assertEqual((res.get("check"), res.get("refused")), (check, True), res)
        return res

    def _landed(self, v: _Land, res: dict[str, Any], head: str = "") -> dict[str, Any]:
        """The one merged row of ``res``, checked against what the fork has."""
        change = v.changes[0]
        self.assertEqual((res["ok"], res["merged"], res["unconfirmed"], res["error"]), (True, True, False, None), res)
        self.assertEqual((change["state"], len(v.merges) <= 1), ("merged", True))
        self.assertTrue(v.fork("integ") and v.fork(v.unit[0]), "both branches stay on the fork")
        (row,) = [r for r in v.lands() if r["result"] == "merged"]
        want = {"target": "integration", "target_repo": v.fx.config["fork_repo"], "workstream": v.ws, "change_id": 7,
                "binding_revision": v.fx.status(v.ws)["binding_revision"], "source_branch": v.unit[0], "base_branch": "integ",
                "head_sha": head or v.unit[1], "verified_head_sha": v.unit[1], "landed_sha": change["merge"]}
        self.assertEqual({k: row["evidence"][k] for k in want}, want)
        self.assertEqual({k: res[k] for k in want}, want)
        self.assertIs(row["evidence"]["verification"]["verified"], True)
        return row


class TestForkLandFlow(_Case):
    def test_a_verified_unit_is_gated_landed_and_synchronized_after_the_owner_moves_the_local_branch(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _landing(config) as v:
                gate = v.gate()
                self.assertTrue(gate["ready_to_merge"], gate)
                self.assertEqual((gate["target"], gate["target_repo"], gate["base_branch"], v.merges, v.lands()),
                                 ("integration", config["fork_repo"], "integ", [], []))
                local = v.fx.ref("integ")
                res = v.land()
                self._landed(v, res)
                tip = v.fork("integ")
                self.assertEqual((res["local_synced"], v.fx.ref("integ")), (False, local), "an existing branch is never moved")
                self.assertIn(f"git fetch . {tip}:refs/heads/integ", res["hold"])
                self.assertNotIn(str(v.fx.home), res["hold"])
                _git(v.fx.checkout, "fetch", "-q", str(v.fx.bares["fork"]), "integ:integ")
                again = v.land()
                self._landed(v, again)
                self.assertEqual((again["local_synced"], again["reconciled"], len(v.merges)), (True, True, 1))
                self.assertNotIn("hold", again)

    def test_every_merge_method_is_the_repositorys_and_pins_the_live_head(self) -> None:
        for forge, config in FORGES.items():
            for method in ("squash", "merge"):
                with self.subTest(forge=forge, method=method), _landing(config) as v:
                    _set_repo_field(v.fx.slug, merge_method=method)
                    self._landed(v, v.land())
                    (argv,) = v.merges
                    self.assertIn(f"sha={v.unit[1]}" if forge == "gitlab" else v.unit[1], argv)
                    self.assertIn(f"squash={str(method == 'squash').lower()}" if forge == "gitlab" else f"--{method}", argv)
                    self.assertFalse([a for a in argv if a in ("--delete-branch", "should_remove_source_branch=true")])

    def test_auto_lands_unattended_whatever_the_other_policies_say(self) -> None:
        with _landing() as v:
            _set_repo_field(v.fx.slug, merge_policy="ask", publish_policy="ask", integration_publish_policy="ask")
            with mock.patch("factonio.entrypoints.agent_tools._interactive_human", lambda: False):
                self._landed(v, v.land())

    def test_ask_lands_once_per_approval_of_exactly_these_terms(self) -> None:
        with _prompting() as approve, _landing(policy="ask") as v:
            _set_repo_field(v.fx.slug, merge_policy="auto")
            self.assertEqual(v.gate()["merge_restriction"]["policy"], "ask")
            self.assertIn("one-shot", self._refused(v)["error"], "reading the gate is not consent")
            approve(LAND, v.land_args())
            self.assertIn("one-shot", self._refused(v, method="merge")["error"])
            self._landed(v, v.land())
            self.assertIn("one-shot", v.land()["error"])
            self.assertEqual(len(v.merges), 1)

    def test_a_clean_rebase_lands_at_its_live_head_only_with_patch_continuity(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _landing(config) as v:
                v.move_base()
                live = v.rebase()
                self._refused(v, "head_mismatch")
                self._refused(v, "head_mismatch", expected_head_sha=live)
                self._refused(v, "head_mismatch", allow_patch_continuity=True)  # names the commit before the rebase
                res = v.land(expected_head_sha=live, allow_patch_continuity=True)
                self._landed(v, res, live)
                self.assertTrue(any(live in a for a in v.merges[0]), v.merges)

    def test_the_owner_cli_gates_and_lands_the_same_unit(self) -> None:
        with _landing(policy="ask") as v:
            code, gate = _run("change-gate", v.fx.slug, "7", "--target", "integration", "--workstream", v.ws)
            self.assertEqual((code, gate["ready_to_merge"], gate["target_repo"]), (0, True, "me/app"), gate)
            argv = ("land-change", v.fx.slug, "7", "--expected-head-sha", v.unit[1], "--target", "integration")
            code, res = _run(*argv)
            self.assertEqual((code, res["merged"], v.merges), (1, False, []), "the Workstream is required")
            code, res = _run(*argv, "--workstream", v.ws)
            self.assertEqual(code, 0, res)
            self.assertEqual(self._landed(v, res)["actor"], "cli")

    def test_the_owner_cli_names_the_fork_it_gated_and_landed_on(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _landing(config) as v:
                cli, scope = _cli(), ("--target", "integration", "--workstream", v.ws)
                change = f"{config['fork_repo']}#7 "
                code, out, err = cli("change-gate", v.fx.slug, "7", *scope)
                self.assertEqual((code, out.startswith(f"READY: {change}")), (0, True), out + err)
                code, out, err = cli("land-change", v.fx.slug, "7", "--expected-head-sha", v.unit[1], *scope)
                self.assertEqual((code, out.startswith(f"Landed {change}at {v.unit[1]}")), (0, True), out + err)

    def test_a_direct_landing_of_the_same_change_does_not_stand_in_for_the_units(self) -> None:
        from factonio.trail import log_decision
        from factonio.trail.audit import merged_prs_from_trail

        with _landing() as v:  # the fork is also registered on its own, and its Change 7 was landed there
            log_decision("land_change", workstream="direct", repo_slug="me-app", phase="merge", why="landed", result="merged",
                         evidence={"repo": "me/app", "change_id": 7, "head_sha": v.unit[1], "merged": True})
            v.merge(v.changes[0])
            for _ in range(2):
                self.assertTrue(v.land()["ok"])
                self.assertEqual([r["evidence"].get("target") for r in v.lands()], [None, "integration"])
            (entry,) = merged_prs_from_trail([v.ws])[v.ws]
            self.assertEqual(entry["change_id"], v.unit[0], entry)

    def test_a_landing_settles_the_unit_and_leaves_its_workstream_open(self) -> None:
        from factonio.orchestrator.guards import workstream_closure_status
        from factonio.orchestrator.workstream_done import mark_workstream_done
        from factonio.trail.audit import merged_prs_from_trail

        with _landing() as v:
            for card in v.fx.cards():
                if card.status != "done":
                    v.fx.finish(card.id, branch=v.unit[0], base_branch="integ", head_sha=v.unit[1], repo="acme/app")
            early = mark_workstream_done(v.ws)
            self.assertEqual((early["done"], len(early["open_unit_keys"])), (False, 1), early)
            self._landed(v, v.land())
            (entry,) = merged_prs_from_trail([v.ws])[v.ws]
            self.assertEqual((entry["repo"], entry["number"], entry["change_id"]), ("acme/app", None, v.unit[0]), entry)
            closure = workstream_closure_status(v.ws)
            self.assertEqual((closure["closed"], closure["active_cards"]), (False, 0), closure)
            self.assertTrue(mark_workstream_done(v.ws)["done"], "the owner's own Done still works")


class TestForkLandGuard(_Case):
    def test_what_the_fork_says_about_the_change_blocks_it(self) -> None:
        for forge, config in FORGES.items():
            with _landing(config) as v:
                for name, facts, change in (
                    ("conflict", {"mergeable": False}, {}), ("not known to merge", {"mergeable": None}, {}),
                    ("failing", {"ci": "fail"}, {}), ("pending", {"ci": "pending"}, {}), ("thread", {"thread": True}, {}),
                    ("review", {"approved": False}, {}), ("draft", {}, {"draft": True}),
                    ("other source", {}, {"source": "someone/app"}),
                ):
                    with self.subTest(name, forge=forge):
                        kept = dict(v.changes[0])
                        v.facts = facts
                        v.changes[0].update(change)
                        self.assertIs(v.gate()["ready_to_merge"], False)
                        self._refused(v)
                        v.facts, v.changes[0] = {}, kept
                self._landed(v, v.land())

    def test_only_exactly_the_integration_branch_is_its_base(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _landing(config) as v:
                v.changes[0]["base"] = "trunk"
                self.assertIs(v.gate()["ready_to_merge"], False)
                self._refused(v)
                self._refused(v, allow_stacked_merge=True)

    def test_unsupported_requests_are_refused_before_any_forge_call(self) -> None:
        with _landing() as v:
            v.on = {name: lambda: self.fail("the forge was asked") for name in ("gate", "view", "merge", "read:integ")}
            for over in ({"workstream": None}, {"allow_stacked_merge": True}, {"target": "elsewhere"}, {"change_id": 8}):
                with self.subTest(over):
                    self._refused(v, **over)
            for over in ({"workstream": None}, {"change_id": None, "stack_change_ids": [7, 8]}, {"target": "upstream"}):
                with self.subTest("gate", over=over):
                    self.assertFalse(v.gate(**over).get("ready_to_merge"))
            plain = v.fx.start("Plain", integration_branch=None)["workstream"]
            self._refused(v, workstream=plain)
            self.assertFalse(v.gate(workstream=plain).get("ready_to_merge"))

    def test_a_unit_needs_its_own_current_proof(self) -> None:
        with _landing() as v:
            v.finish(v.verify(), verdict="reject")
            self._refused(v, "verify_state")
        with _landing() as v:
            v.move_base()
            self._refused(v, "verify_state")
        with _landing() as v:  # published by one Workstream, asked for by another
            other = str(v.fx.start("Other")["workstream"])
            self._refused(v, workstream=other)
        with _landing() as v:
            code, res = _run("integration-branch", v.ws, "--set", "other")
            self.assertEqual(code, 0, res)
            self._refused(v)

    def test_a_changed_patch_is_never_the_verified_one(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _landing(config) as v:
                v.move_base()
                live = v.rebase(change="extra")
                self._refused(v, "head_mismatch", expected_head_sha=live, allow_patch_continuity=True)
                v.move_base("another")  # a rebase whose commits the checkout has never seen
                v.on["fetch:" + v.unit[0]] = _failed
                clean = v.rebase()
                self._refused(v, expected_head_sha=clean, allow_patch_continuity=True)

    def _rebased(self, config: dict[str, str], unit: Callable[[Path], None], amend: Callable[[Path], None], lands: bool,
                 *git: tuple[str, ...]) -> None:
        """A rebase of the Unit made with ``unit``, itself amended by ``amend``, lands with patch continuity or is refused.
        Each of ``git`` runs in the checkout first (``UNIT``: the Unit's branch)."""
        with _landing(config, unit=unit) as v:
            for command in git:
                _git(v.fx.checkout, *(v.unit[0] if a == "UNIT" else a for a in command))
            v.move_base()
            live = v.rebase(amend=amend)
            if lands:
                self._landed(v, v.land(expected_head_sha=live, allow_patch_continuity=True), live)
            else:
                self._refused(v, "head_mismatch", expected_head_sha=live, allow_patch_continuity=True)

    def test_a_rebase_that_changes_only_line_endings_is_another_patch(self) -> None:
        for forge, config in FORGES.items():
            for name, content, lands in (("same", b"a\nb\n", True), ("CRLF", b"a\r\nb\r\n", False), ("CR", b"a\rb\n", False)):
                with self.subTest(name, forge=forge):
                    self._rebased(config, _amended({"text.txt": b"a\nb\n"}), _amended({"text.txt": content}), lands)

    def test_a_rebase_that_moves_a_submodule_is_another_patch_whatever_git_ignores(self) -> None:
        for forge, config in FORGES.items():
            for name, committed, setting in (("user setting", "", ("config", "diff.ignoreSubmodules", "all")),
                                             (".gitmodules", "all", ("checkout", "-q", "UNIT"))):  # Git reads the one checked out
                for sha, lands in (("a" * 40, True), ("b" * 40, False)):
                    with self.subTest(name, forge=forge, lands=lands):
                        self._rebased(config, _pointer("a" * 40, committed), _pointer(sha, committed), lands, setting)

    def test_a_rebase_that_changes_only_a_name_or_mode_after_a_binary_file_is_another_patch(self) -> None:
        one, two = b"\0one", b"\0two"
        for forge, config in FORGES.items():
            for name, unit, amend in (
                ("binary", _amended({"a.bin": one, "b.bin": two}), _amended({"c.bin": two}, gone="b.bin")),
                ("empty", _amended({"a.bin": one, "b.py": b""}), _amended({"c.py": b""}, gone="b.py")),
                ("executable", _amended({"a.bin": one}, runs="collected.txt"), _amended(runs="init.txt")),
            ):
                with self.subTest(name, forge=forge):
                    self._rebased(config, unit, amend, False)
                with self.subTest(name, forge=forge, lands=True):
                    self._rebased(config, unit, lambda _: None, True)

    def test_a_rebase_that_moves_a_line_is_another_patch_whatever_the_settings(self) -> None:
        first, last = _amended({"collected.txt": b"new\ncollected\n"}), _amended({"collected.txt": b"collected\nnew\n"})
        shapes = [("config", f"diff.{key}", value) for key, value in (
            ("noprefix", "true"), ("mnemonicPrefix", "true"), ("algorithm", "patience"))]
        with mock.patch("tests.test_integration_workflow._commit", _lines()):
            for forge, config in FORGES.items():
                for settings in ([("config", "diff.context", "0")], shapes):
                    for amend, lands in ((last, False), (lambda _: None, True)):
                        with self.subTest(settings[0][1], forge=forge, lands=lands):
                            self._rebased(config, first, amend, lands, *settings)

    def test_a_rebase_that_moves_a_line_between_equal_lines_is_another_patch(self) -> None:
        same, new = b"collected\n", b"new\n"
        unit = _amended({"collected.txt": same * 5 + new + same * 15})
        with mock.patch("tests.test_integration_workflow._commit", _lines(20)):
            for forge, config in FORGES.items():
                for at, lands in ((10, False), (5, True)):
                    with self.subTest(forge=forge, lands=lands):
                        amend = _amended({"collected.txt": same * at + new + same * (20 - at)}) if not lands else lambda _: None
                        self._rebased(config, unit, amend, lands)

    def test_an_approval_never_covers_a_later_head(self) -> None:
        with _prompting() as approve, _landing(policy="ask") as v:
            approve(LAND, v.land_args(allow_patch_continuity=True))
            v.move_base()
            v.rebase()
            self._refused(v, "head_mismatch", allow_patch_continuity=True)
            code, res = _run("land-change", v.fx.slug, "7", "--target", "integration", "--workstream", v.ws,
                             "--expected-head-sha", v.unit[1], "--allow-patch-continuity")
            self.assertEqual((code, res["check"], res["merged"], v.merges), (1, "head_mismatch", False, []), res)

    def test_a_worker_and_a_paused_workstream_land_nothing(self) -> None:
        from factonio.orchestrator import pause_workstream

        with _landing() as v:
            for kind in WORKER_ORIGINS:
                with self.subTest(kind), worker_origin(kind):
                    self.assertIn("owner-only", self._refused(v)["error"])
            pause_workstream(v.ws, actor="cli")
            self._refused(v)

    def test_a_paused_or_unknown_owner_of_the_same_branch_stops_it_whoever_lands(self) -> None:
        from factonio.orchestrator import pause_workstream
        from factonio.repos.pause_gate import delivery_held
        from factonio.trail import log_decision

        def upstream(v: _Land) -> str:
            return v.fx.config["upstream"].removeprefix("https://gitlab.com/")

        def built(v: _Land, ws: str, **handoff: Any) -> None:
            v.fx.finish(v.fx.build(ws, "other")["task_id"], head_sha=v.unit[1], **handoff)

        def published(v: _Land, ws: str, repo: str) -> None:
            log_decision("publish_change", workstream=ws, repo_slug=v.fx.slug, phase="publish", why="published", result="published",
                         evidence={"repo": repo, "change_id": 7, "branch": "elsewhere", "url": "u"})

        owners: dict[str, Callable[[_Land, str], None]] = {
            "build": lambda v, ws: built(v, ws, repo=upstream(v), branch=v.unit[0]),
            "build in the fork": lambda v, ws: built(v, ws, repo=v.fx.config["fork_repo"], branch=v.unit[0]),
            "publication": lambda v, ws: published(v, ws, v.fx.config["fork_repo"])}
        for forge, config in FORGES.items():
            for name, own in owners.items():
                with self.subTest(name, forge=forge), _landing(config) as v:
                    other = str(v.fx.start("Other", integration_branch=None)["workstream"])
                    own(v, other)
                    with mock.patch("factonio.repos.pause_gate.board_builds", side_effect=sqlite3.OperationalError("locked")):
                        self.assertIn("state_unknown", self._refused(v)["error"])
                    held = lambda refuse, other=other: (pause_workstream(other, actor="cli"), delivery_held(refuse))[1]
                    with mock.patch("factonio.repos.delivery_target.delivery_held", held):  # paused once it was cleared
                        self.assertIn(other, self._refused(v, "workstream_paused")["error"])
                    self.assertIn(other, self._refused(v)["error"])
            with self.subTest("an active owner and a paused upstream Change 7", forge=forge), _landing(config) as v:
                active, other = (str(v.fx.start(name, integration_branch=None)["workstream"]) for name in ("Active", "Other"))
                owners["build"](v, active)
                built(v, other, repo=upstream(v), pr_number=7)
                published(v, other, upstream(v))
                pause_workstream(other, actor="cli")
                self._landed(v, v.land())

    def test_terms_that_change_before_the_merge_stop_it(self) -> None:
        def drift(v: _Land) -> None:
            _set_repo_field(v.fx.slug, integration_repo="me/elsewhere")

        for name, race in (("registration", drift), ("base", lambda v: v.move_base()), ("head", lambda v: v.rebase(change="x"))):
            with self.subTest(name), _landing() as v:
                v.on["gate"] = lambda v=v, race=race: (v.on.pop("gate"), race(v), None)[-1]
                res = v.land()
                self.assertEqual((res["ok"], res["merged"], v.merges), (False, False, []), res)

    def test_a_merge_the_forge_does_not_confirm_is_not_settled_and_never_repeated(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest("queued", forge=forge), _landing(config) as v:
                v.on["merge"] = lambda: subprocess.CompletedProcess([], 0, "{}", "")
                res = v.land()
                self.assertEqual((res["ok"], res["merged"], res["unconfirmed"]), (False, False, True), res)
                self.assertEqual([r["result"] for r in v.lands()], ["started", "unconfirmed"])
            with self.subTest("lost answer", forge=forge), _landing(config) as v:
                v.after["merge"] = lambda v=v: v.on.update(view=_failed) or _failed("timeout")
                res = v.land()
                self.assertEqual((res["ok"], res["merged"], res["unconfirmed"]), (False, False, True), res)
                v.on.clear()
                again = v.land()
                self._landed(v, again)
                self.assertEqual((again["reconciled"], len(v.merges)), (True, 1))

    def test_a_change_retargeted_during_its_merge_is_reported_and_never_settled(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _landing(config) as v:
                v.after["merge"] = lambda v=v: v.changes[0].update(base="trunk")
                res = v.land()
                self.assertEqual((res["ok"], res["merged"], res["check"]), (False, True, "readback_mismatch"), res)
                again = v.land()
                self.assertEqual((again["ok"], again["merged"], len(v.merges)), (False, True, 1), again)
                self.assertNotIn("merged", [r["result"] for r in v.lands()])

    def test_a_crash_after_the_merge_request_is_unconfirmed_and_finished_by_the_next_landing(self) -> None:
        def crash() -> None:
            raise RuntimeError("boom")

        with _landing() as v:
            v.after["merge"] = crash
            res = v.land()
            self.assertEqual((res["ok"], res["merged"], res["unconfirmed"]), (False, False, True), res)
            self.assertNotIn("boom", res["error"])
            v.after.clear()
            self._landed(v, v.land())
            self.assertEqual(len(v.merges), 1)

    def test_a_merged_change_answers_only_for_the_head_that_was_merged(self) -> None:
        with _landing() as v:
            v.land()
            res = v.land(expected_head_sha=OTHER)
            self.assertEqual((res["ok"], res["check"], len(v.merges)), (False, "head_mismatch", 1), res)

    def test_a_landing_the_trail_cannot_record_is_finished_by_the_next_one(self) -> None:
        with _landing() as v:
            with _losing("land_change"):
                self._refused(v, "unrecorded")
            with mock.patch("factonio.repos.land_fork.log_decision_once", side_effect=sqlite3.OperationalError("disk I/O error")):
                res = v.land()
            self.assertEqual((res["ok"], res["merged"], res["check"]), (False, True, "unrecorded"), res)
            self._landed(v, v.land())
            self._landed(v, v.land())

    def test_a_merge_of_something_unverified_never_settles_the_unit(self) -> None:
        with _landing() as v:
            live = v.rebase(change="extra")
            v.merge(v.changes[0])
            for sha in (live, v.unit[1]):
                res = v.land(expected_head_sha=sha)
                self.assertEqual((res["ok"], res["merged"], res["check"]), (False, True, "verify_state"), res)
            self.assertNotIn("merged", [r["result"] for r in v.lands()])

    def test_a_failed_read_of_the_proof_never_becomes_the_proof(self) -> None:
        def edited(v: _Land) -> str:
            return v.rebase(change="extra")

        def rejected(v: _Land) -> str:
            v.finish(v.verify(), verdict="reject")
            return v.unit[1]

        locked = sqlite3.OperationalError("database is locked")
        for forge, config in FORGES.items():
            for case in (edited, rejected):
                with self.subTest(case.__name__, forge=forge), _landing(config) as v:
                    head = case(v)
                    v.merge(v.changes[0])
                    for seam in ("get_decision", "local_branch_verification_status"):
                        with mock.patch(f"factonio.repos.publish_verify.{seam}", side_effect=locked) as read:
                            res = v.land(expected_head_sha=head)
                        if read.called:  # a rejected Unit has no passing round to read
                            self.assertEqual((res["ok"], res["merged"], res["check"]), (False, True, "state_unknown"), res)
                        for _ in range(2):
                            res = v.land(expected_head_sha=head)
                            self.assertEqual((res["ok"], res["merged"], res["check"]), (False, True, "verify_state"), res)
                    self.assertEqual(({r["result"] for r in v.lands()}, v.merges), ({"refused"}, []))

    def test_a_failed_read_delays_a_verified_unit_merged_by_somebody_else(self) -> None:
        with _landing() as v:
            v.merge(v.changes[0])
            with mock.patch("factonio.repos.publish_verify.get_decision", side_effect=sqlite3.OperationalError("locked")):
                res = v.land()
            self.assertEqual((res["ok"], res["check"], v.lands()), (False, "state_unknown", []), res)
            self._landed(v, v.land())

    def test_a_merged_unit_is_held_to_its_journey_ceiling_on_the_day_of_the_merge(self) -> None:
        from tests.test_upstream_release import _journeys

        today = datetime.now(timezone.utc).date()
        with _fork(GITHUB, present=True, verified=False, kind=_Land) as v, mock.patch("factonio.repos._run_gh", v.forge):
            _set_repo_field(v.fx.slug, integration_merge_policy="auto")
            v.verified(run_mechanical_checks_fn=_journeys(v.integ, today))
            self.assertTrue(v.publish()["published"])
            with mock.patch("factonio.repos.publish_verify.utc_today", return_value=today + timedelta(days=1)):
                self.assertIn("stale journey evidence", self._refused(v, "verify_state")["error"])
                v.merge(v.changes[0])
                self._landed(v, v.land())

    def test_a_merged_unit_verified_again_on_a_later_day_is_recorded(self) -> None:
        from tests.test_upstream_release import _journeys

        tomorrow = datetime.now(timezone.utc).date() + timedelta(days=1)
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _fork(config, present=True, verified=False, kind=_Land) as v, \
                    mock.patch("factonio.repos._run_gh", v.forge):
                _set_repo_field(v.fx.slug, integration_merge_policy="auto")
                v.verified(run_mechanical_checks_fn=_journeys(v.integ))
                self.assertTrue(v.publish()["published"])
                v.move_base()
                _git(v.fx.checkout, "fetch", "-q", str(v.fx.bares["fork"]), "integ:integ")
                v.merge(v.changes[0])
                self.assertIn("stale journey evidence", v.land()["error"])
                with mock.patch("factonio.orchestrator.mechanical_verify.utc_today", return_value=tomorrow):
                    v.finish(v.verify(run_mechanical_checks_fn=_journeys(v.fx.ref("integ"), day=tomorrow)))
                self.assertIn("later than today", v.land()["error"])
                with mock.patch("factonio.repos.publish_verify.utc_today", return_value=tomorrow):
                    for _ in range(2):
                        self._landed(v, v.land())
                self.assertEqual(v.merges, [])

    def test_only_a_complete_row_of_an_earlier_landing_vouches_for_a_rebased_head(self) -> None:
        from factonio.trail import query_decisions_in_append_order

        with _landing() as v:
            v.move_base()
            live = v.rebase()
            v.after["merge"] = lambda: v.on.update(view=_failed) or _failed("timeout")
            self.assertTrue(v.land(expected_head_sha=live, allow_patch_continuity=True)["unconfirmed"])
            v.on.clear()
            started = v.lands()[0]
            rows = [{**r, "evidence": dict(r["evidence"])} for r in v.lands()]
            for name, over in (("proof", {"verification": None}), ("failed", {"verification": {"verified": False}}),
                               ("attempt", {"attempt_id": None}), ("commit", {"verified_head_sha": None}),
                               ("target", {"target": None}), ("repo", {"target_repo": "acme/app"}), ("number", {"change_id": 8}),
                               ("head", {"head_sha": OTHER}), ("binding", {"binding_revision": "old"}),
                               ("workstream", {"workstream": "other"})):
                with self.subTest(name), mock.patch("factonio.repos.land_fork.query_decisions_in_append_order", side_effect=(
                        lambda names, over=over, **kw: [{**r, "evidence": {**r["evidence"], **over}} for r in rows]
                        if names == ("land_change",) else query_decisions_in_append_order(names, **kw))):
                    res = v.land(expected_head_sha=live)
                    self.assertEqual((res["ok"], res["check"]), (False, "verify_state"), res)
            self._landed(v, v.land(expected_head_sha=live), live)
            self.assertEqual((v.lands()[-1]["evidence"]["attempt_id"], len(v.merges)), (started["evidence"]["attempt_id"], 1))

    def test_a_rejection_after_a_failed_landing_holds_but_undoes_no_recorded_one(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _landing(config) as v:
                v.on["merge"] = _failed
                self.assertTrue(v.land()["unconfirmed"])
                v.on.clear()
                v.finish(v.verify(), verdict="reject")
                v.merge(v.changes[0])
                res = v.land()
                self.assertEqual((res["ok"], res["merged"], res["check"]), (False, True, "verify_state"), res)
                self.assertNotIn("merged", [r["result"] for r in v.lands()])
        with _landing() as v:
            v.land()
            v.finish(v.verify(), verdict="reject")
            self._landed(v, v.land())  # recorded as merged: only the local branch is looked at

    def test_local_work_is_never_touched_when_the_local_branch_cannot_follow(self) -> None:
        def checked_out(v: _Land) -> None:
            _git(v.fx.checkout, "checkout", "-q", "integ")

        def linked(v: _Land) -> None:
            _git(v.fx.checkout, "worktree", "add", "-q", str(v.fx.home / "linked"), "integ")

        def dirty(v: _Land) -> None:
            checked_out(v)
            (v.fx.checkout / "collected.txt").write_text("mine", encoding="utf-8")

        def nowhere(_: _Land) -> None:
            """The local branch is behind and checked out in no worktree."""

        for place, command in ((checked_out, "git merge --ff-only {}"), (linked, "git merge --ff-only {}"),
                               (nowhere, "git fetch . {}:refs/heads/integ"), (dirty, None)):
            with self.subTest(place.__name__), _landing() as v:
                place(v)
                seen = [_git(v.fx.checkout, *a) for a in (("for-each-ref", "refs/heads"), ("status", "--porcelain"),
                                                          ("ls-files", "-s"))]
                res = v.land()
                self._landed(v, res)
                self.assertIs(res["local_synced"], False)
                self.assertEqual([_git(v.fx.checkout, *a) for a in (("for-each-ref", "refs/heads"), ("status", "--porcelain"),
                                                                    ("ls-files", "-s"))], seen)
                self.assertIn("integ", res["hold"])
                self.assertNotIn(str(v.fx.home), res["hold"])
                if command:
                    self.assertIn(command.format(v.fork("integ")), res["hold"])

    def test_a_divergent_or_unreadable_branch_is_held_after_the_merge(self) -> None:
        with _landing() as v:
            v.after["merge"] = lambda: v.commit("integ", "mine") and None
            res = v.land()
            self._landed(v, res)
            self.assertEqual((res["local_synced"], "hold" in res), (False, True))
        with _landing() as v:
            v.after["merge"] = lambda: v.on.update({"read:integ": _failed})
            res = v.land()
            self._landed(v, res)
            self.assertEqual((res["local_synced"], "hold" in res), (False, True))

    def test_the_same_number_on_the_fork_and_upstream_never_meets(self) -> None:
        from factonio.metrics.card_repos import change_gate_targets
        from factonio.repos.pr_gate import capture_change_gate_snapshot
        from factonio.repos.registry import get_repo
        from factonio.trail.gate_snapshots import read_gate_snapshot

        with _landing() as v:
            v.gate()
            self.assertIsNone(read_gate_snapshot(v.fx.slug, 7))
            fork = read_gate_snapshot(v.fx.slug, 7, "me/app")
            assert fork is not None
            self.assertEqual((fork["target"], fork["target_repo"]), ("integration", "me/app"))
            capture_change_gate_snapshot(v.fx.slug, 7, {"ok": True, "forge": "github", "state": "CLOSED", "head_sha": OTHER},
                                         source="change_gate")
            self.assertEqual(read_gate_snapshot(v.fx.slug, 7, "me/app"), fork)
            pr = {"repo": "acme/app", "number": 7}
            cards = [{"pr": pr}, {"pr": {**pr, "target": "integration", "target_repo": "me/app"}}]
            targets = change_gate_targets(cards, {v.fx.slug: get_repo(v.fx.slug)})
            self.assertEqual([(t["change_id"], t.get("target_repo")) for t in targets], [(7, None), (7, "me/app")])

    def test_a_refresh_reads_the_fork_and_changes_only_its_snapshot(self) -> None:
        from factonio.repos import refresh_change_gate
        from factonio.trail.gate_snapshots import read_gate_snapshot

        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _landing(config) as v:
                rows = len(_trail_rows("change_gate"))
                refresh_change_gate(v.fx.slug, 7, source="manual_refresh", target_repo=config["fork_repo"])
                found = read_gate_snapshot(v.fx.slug, 7, config["fork_repo"])
                self.assertIsNotNone(found)
                self.assertIsNone(read_gate_snapshot(v.fx.slug, 7))
                self.assertEqual((len(_trail_rows("change_gate")), v.merges), (rows, []))


if __name__ == "__main__":
    unittest.main()
