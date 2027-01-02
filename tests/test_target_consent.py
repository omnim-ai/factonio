"""One delivery target per consent: which policy governs a publish or land call, what its prompt names, and that only
the approved terms run. ``-k TargetConsentFlow`` is normal use, ``-k TargetConsentGuard`` refusal and replay.

The tests use real checkouts offline."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import subprocess
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests import test_merge_method_and_ask_defaults as ask_suite
from tests._env import isolated_hermes_home
from tests._repo_fixtures import PublishFixture, PublishGh, _commit, _git_env, seed_local_verification

from factonio.foundation.git_cli import clean_git_env
from factonio.foundation.ports import ChangeCheck, ChangeState, LandResult
from factonio.verification.delivery_target import (
    DeliveryRefused,
    DeliveryRegistration,
    DeliveryRequest,
    delivery_route,
    merge_restriction,
)

SHA, OTHER = "a" * 40, "b" * 40
FREE = "app-free"
PUBLISH, LAND, GATE = "factonio_publish_change", "factonio_land_change", "factonio_change_gate"
DIRECT = {"repo": "acme/app", "workstream": FREE, "branch": "feat/z", "expected_head_sha": SHA, "title": "Add z"}
LAND_DIRECT = {"repo": "acme/app", "workstream": FREE, "change_id": 9, "expected_head_sha": SHA}


class _Gh(ask_suite.FakeGh):
    """One green PR from ``source`` onto ``base`` in a Repository whose default branch is ``default``."""

    def __init__(self, source: str = "feat/a", base: str = "main", default: str = "main") -> None:
        super().__init__()
        self.source, self.base, self.default, self.merged_base = source, base, default, base

    def __call__(self, args: list[str], **kwargs: Any) -> Any:
        proc = super().__call__(args, **kwargs)
        if args[:2] == ["api", "graphql"]:
            body = json.loads(proc.stdout)
            body["data"]["repository"]["defaultBranchRef"]["name"] = self.default
            body["data"]["repository"]["pullRequest"].update(headRefName=self.source, baseRefName=self.base,
                                                             isCrossRepository=False)
            proc.stdout = json.dumps(body)
        elif args[:2] == ["pr", "view"]:
            proc.stdout = json.dumps({**json.loads(proc.stdout), "baseRefName": self.merged_base})
        return proc


def _git(checkout: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=checkout, check=True, capture_output=True, env=clean_git_env())


class _Checkout:
    """A registered upstream whose real checkout has an ``origin`` and a ``fork`` remote."""

    def __init__(self, home: Path, upstream: str, origin: str, fork: str, **add: Any) -> None:
        from factonio.repos import add_repo

        self.home, self.upstream, self.add_args = home, upstream, add
        self.checkout = home / "dev" / "app"
        self.checkout.mkdir(parents=True)
        _git(self.checkout, "init", "-q")
        _git(self.checkout, "remote", "add", "origin", origin)
        _git(self.checkout, "remote", "add", "fork", fork)
        self.slug = add_repo(upstream, local_path=str(self.checkout), clone=False, inspect_remote=False,
                             **add)["repo"]["slug"]

    def git(self, *args: str) -> None:
        _git(self.checkout, *args)

    def readd(self, **fields: Any) -> dict[str, Any]:
        from factonio.repos import add_repo

        return add_repo(self.upstream, local_path=str(self.checkout), clone=False, inspect_remote=False,
                        **self.add_args, **fields)["repo"]

    def update(self, **fields: Any) -> dict[str, Any]:
        from factonio.repos import update_repo

        return update_repo(self.slug, actor="cli", **fields)["repo"]


class _Delivery:
    """Record the executions that got past consent."""

    def __init__(self, fork: _Checkout) -> None:
        from factonio.entrypoints import agent_tools

        self.fork, self.gate, self.calls = fork, agent_tools, []
        self.hook = agent_tools.make_pre_tool_call_hook(None)
        self.handlers = {tool: ask_suite._tool(tool) for tool in (PUBLISH, LAND)}  # registered in the owner's session
        self.start(FREE)

    def start(self, workstream: str, **evidence: Any) -> str:
        from factonio.trail import log_decision

        return str(log_decision("start_workstream", workstream=workstream, repo_slug=self.fork.slug, phase="define",
                                why="start", evidence={"mode": "feature", **evidence}, result="spawned")["id"])

    def args(self, args: dict[str, Any]) -> dict[str, Any]:
        return {**args, "repo": self.fork.slug} if args.get("repo") == "acme/app" else args

    def ask(self, tool: str, args: dict[str, Any], *, human: bool = True) -> Optional[dict[str, Any]]:
        with mock.patch.dict(os.environ, {"HERMES_INTERACTIVE": "1" if human else ""}), \
                mock.patch("factonio.repos._run_gh", _Gh("feat/z", "feat/parent")):
            return self.hook(tool_name=tool, args=self.args(args))

    def run(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """The registered handler with every delivery seam recorded instead of executed."""
        def seam(name: str) -> Any:
            def record(*a: Any, **kw: Any) -> dict[str, Any]:
                self.calls.append((name, a, kw))
                return {"ok": True}
            return record

        with contextlib.ExitStack() as stack:
            for name in ("publish_pr", "land_change"):
                stack.enter_context(mock.patch(f"factonio.repos.{name}", seam(name)))
            return self.handlers[tool](self.args(args))


@contextlib.contextmanager
def _delivery(upstream: str = "acme/app", origin: str = "https://github.com/acme/app.git",
              fork: str = "https://github.com/me/app.git", **add: Any
              ) -> Iterator[_Delivery]:
    with isolated_hermes_home(stores=True) as home, ask_suite._no_worker_env(), \
            mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1"}):
        os.environ.pop("HERMES_TENANT", None)
        fx = _Checkout(home, upstream, origin, fork, **add)
        yield _Delivery(fx)


GITLAB = {"upstream": "https://gitlab.com/grp/sub/app", "origin": "https://gitlab.com/grp/sub/app.git",
          "fork": "git@gitlab.com:me/team/app.git"}


SELF_HOSTED = {"upstream": "https://gitlab.internal:8443/group/repo", "origin": "https://gitlab.internal:8443/group/repo.git",
               "fork": "https://gitlab.internal:8443/me/repo.git", "forge": "gitlab"}
GHES = {"upstream": "https://ghe.internal/acme/app", "origin": "https://ghe.internal/acme/app.git",
        "fork": "https://ghe.internal/me/app.git", "forge": "github"}
SSH_ORIGINS = ((SELF_HOSTED, "git@gitlab.internal:group/repo.git", "group/repo"),
               ({}, "ssh://git@ssh.github.com:443/acme/app.git", "acme/app"))


def _answer(result: dict[str, Any], option: str = "publish") -> int:
    from factonio.orchestrator.decisions import Conflict, decide, read_question
    from factonio.verification.decision_host import Caller

    assert "question_id" in result, result
    q = read_question(result["question_id"])
    assert q, result
    try:
        decide(q["workstream"], q["id"], option, "", q["digest"], Caller("desktop", False, (), True))
    except Conflict:
        return 409
    return 0


class TestTargetConsentFlow(unittest.TestCase):
    def test_auto_drops_only_its_own_prompt_in_an_unattended_driver_turn(self) -> None:
        """A notification-started turn has no human to answer, so each target's own policy decides alone."""
        cases = ((PUBLISH, DIRECT, "publish_policy"), (LAND, LAND_DIRECT, "merge_policy"))
        with _delivery() as fx:
            shell = fx.hook(tool_name="terminal", args={"command": "git push fork feat/a"})
            for auto in [field for *_, field in cases]:
                fx.fork.update(**{field: "auto" if field == auto else "ask" for *_, field in cases})
                for tool, args, field in cases:
                    with self.subTest(auto=auto, governed_by=field):
                        out, res = fx.ask(tool, args, human=False), fx.run(tool, args)
                        self.assertEqual((out, res), (None, {"ok": True}))
                        name, _, facts = fx.calls.pop()
                        self.assertEqual(name, "publish_pr" if field == "publish_policy" else "land_change")
                        self.assertEqual(facts.get(field, "auto"), "auto" if field == auto else "ask")
                        self.assertTrue(facts["agent"])
                        self.assertNotIn("approved_head_sha", facts)
                        self.assertEqual(fx.calls, [])
            self.assertEqual(fx.hook(tool_name="terminal", args={"command": "git push fork feat/a"}), shell)
            self.assertEqual(fx.calls, [])

    def test_delivery_to_another_remote_of_the_registered_repository(self) -> None:
        with _delivery() as fx:
            fx.fork.git("remote", "add", "mirror", "git@github.com:Acme/App.git")  # another name for the upstream
            for policy in ("ask", "auto"):
                fx.fork.update(publish_policy=policy, merge_policy=policy)
                with self.subTest(policy=policy):
                    stacked = {**DIRECT, "base_branch": "feat/parent", "remote": "mirror"}
                    landing = {**LAND_DIRECT, "allow_stacked_merge": True, "delete_branch": False}
                    if policy == "ask":
                        self.assertIsNone(fx.ask(PUBLISH, stacked))
                        self.assertIsNone(fx.ask(LAND, landing))
                        with _landing("github") as live:
                            self.assertIn("onto branch feat/parent", live.offer({**live.args, "allow_stacked_merge": True},
                                                                                base="feat/parent"))
                    self.assertEqual((fx.run(PUBLISH, stacked), fx.run(LAND, landing)), ({"ok": True},) * 2)
                    (_, _, land), (_, _, publish) = fx.calls.pop(), fx.calls.pop()
                    self.assertEqual([publish[k] for k in ("base_branch", "remote", "workstream")],
                                     ["feat/parent", "mirror", FREE])
                    self.assertEqual([land[k] for k in ("allow_stacked_merge", "delete_branch", "method")],
                                     [True, False, "squash"])
                    self.assertEqual((land["expected_source_branch"], land["expected_base_branch"]),
                                     (None, None), "the live gate binds both branches, not the pre-tool hook")
                    self.assertEqual(publish.get("publish_policy", "auto"), policy)
                    self.assertNotIn("approved_head_sha", publish)
                    self.assertNotIn("approved_head_sha", land)
                    self.assertTrue(land["agent"])

    def test_an_approved_direct_publish_really_pushes_only_the_approved_commit_to_origin(self) -> None:
        from factonio.entrypoints import agent_tools

        with isolated_hermes_home(stores=True) as home, _git_env(), ask_suite._no_worker_env():
            fx = PublishFixture(home)
            fx.verify()
            args = {"repo": "acme/sample", "branch": "feat/x", "expected_head_sha": fx.sha, "title": "Add x"}
            self.assertIsNone(agent_tools.make_pre_tool_call_hook(None)(tool_name=PUBLISH, args=args))
            with mock.patch("factonio.repos._run_gh", PublishGh(head=fx.sha)):
                res = ask_suite._tool(PUBLISH)(args)
                self.assertFalse(res["published"], res)
                self.assertIsNone(fx.origin_ref("feat/x"))
                self.assertEqual(_answer(res), 0)
                self.assertTrue(ask_suite._tool(PUBLISH)(args)["published"])
                self.assertEqual(_answer(res), 0)
            self.assertEqual(fx.origin_ref("feat/x"), fx.sha)

    def test_a_direct_publish_to_the_upstream_pushes_once_under_either_policy(self) -> None:
        for policy in ("ask", "auto"):
            with self.subTest(policy=policy), _publishing(policy) as (fx, args, pushes):
                self.assertIsNone(fx.ask(PUBLISH, args))
                result = fx.handlers[PUBLISH](args)
                if policy == "ask":
                    self.assertEqual(pushes, [])
                    self.assertEqual(_answer(result), 0)
                self.assertEqual(pushes, ["https://github.com/acme/app.git"])

    def test_an_ssh_origin_of_the_registered_repository_is_a_direct_publish(self) -> None:
        for config, url, repo in SSH_ORIGINS:
            for policy in ("ask", "auto"):
                with self.subTest(url=url, policy=policy), _delivery(publish_policy=policy, **config) as fx:
                    fx.fork.git("remote", "set-url", "origin", url)
                    if policy == "ask":
                        route = fx.gate._resolved(PUBLISH, fx.args(DIRECT)).route
                        self.assertEqual((route.remote, route.push_repo), ("origin", repo))
                    self.assertEqual((fx.run(PUBLISH, DIRECT), len(fx.calls)), ({"ok": True}, 1))

    def test_an_old_answer_never_hides_the_current_question(self) -> None:
        with _landing("github") as fx:
            args = {**fx.args, "allow_stacked_merge": True}
            from tests._repo_fixtures import seed_review

            first = fx.ask(args, base="main")
            self.assertIn("covered base 'main', not 'release'", fx.ask(args, base="release")["error"])
            seed_review("t-consent", {"code": "t_cr", "behavior": "t_br"}, repository=fx.repo, change=21,
                        head=SHA, base="release", verdicts={"code": "pass", "behavior": "pass"})
            fx.offer(args, base="release")
            self.assertEqual(_answer(first, "land"), 409)
            res, merges = fx.land(args, base="release")
            self.assertEqual((res.get("merged"), merges), (True, 1), res)
            self.assertEqual(fx.land(args, base="main")[1], 0, "a stale question authorizes nothing")

    def test_an_approved_direct_landing_names_its_branches_and_merges_once(self) -> None:
        for forge in ("github", "gitlab"):
            for base, stacked in (("main", False), ("feat/parent", True)):
                with self.subTest(forge=forge, base=base), _landing(forge) as fx:
                    args = {**fx.args, "allow_stacked_merge": stacked}
                    message = fx.offer(args, base=base)
                    for term in (f"onto branch {base} at commit {SHA[:8]}", f"from {fx.repo} branch feat/a", f"Target {fx.repo}"):
                        self.assertIn(term, message)
                    res, merges = fx.land(args, base=base)
                    self.assertEqual((res["ok"], res["merged"], res["base_branch"], merges), (True, True, base, 1), res)
                    self.assertEqual(fx.land(args, base=base)[1], 0, "one-shot")

    def test_a_gitlab_landing_names_and_binds_the_source_repository_its_forge_attests(self) -> None:
        for cross, attested, named in ((True, "me/team/sample", "me/team/sample"), (False, "grp/sample", "grp/sample"),
                                       (False, None, "grp/sample"), (True, None, "an unidentified repository")):
            with self.subTest(cross=cross, attested=attested), _landing("gitlab") as fx:
                fx.source = {"is_cross_repository": cross, "source_repo": attested}
                from factonio import ledger
                self.assertIn(f"from {named} branch feat/a", fx.offer(fx.args))
                assert fx.question
                proposal = next(e.data["landing"] for e in ledger.read(fx.question["workstream"]) if e.id == fx.question["id"])
                self.assertEqual(proposal["source"], None if named.startswith("an ") else named)
                res, merges = fx.land(fx.args)
                self.assertEqual((res["merged"], merges), (True, 1), res)
                self.assertEqual(res["head_repository"], None if named.startswith("an ") else named)

    def test_a_remote_that_only_fetches_elsewhere_is_a_direct_publish(self) -> None:
        upstream = "https://github.com/acme/app.git"
        for policy in ("ask", "auto"):
            for fetch in ("mirror.git", "https://github.com/me/app.git"):
                with self.subTest(policy=policy, fetch=fetch), _publishing(policy) as (fx, args, pushes):
                    fx.fork.git("remote", "set-url", "origin", fetch if "://" in fetch else str(fx.fork.home / fetch))
                    fx.fork.git("remote", "set-url", "--push", "origin", upstream)
                    result = fx.handlers[PUBLISH](args)
                    if policy == "ask":
                        self.assertEqual(pushes, [])
                        self.assertEqual(_answer(result), 0)
                    self.assertEqual(pushes, [upstream])

    def test_a_filesystem_origin_is_a_direct_publish_wherever_registration_accepts_it(self) -> None:
        for config in ({}, GITLAB, SELF_HOSTED):
            for policy in ("ask", "auto"):
                with self.subTest(upstream=config.get("upstream"), policy=policy), \
                        _delivery(publish_policy=policy, **config) as fx:
                    path = str(fx.fork.home / "mirror.git")
                    fx.fork.git("remote", "set-url", "origin", path)
                    fx.fork.readd()  # registration accepts it
                    if policy == "ask":
                        route = fx.gate._resolved(PUBLISH, fx.args(DIRECT)).route
                        self.assertEqual((route.remote, route.push_repo), ("origin", f"local path {path}"))
                    self.assertEqual((fx.run(PUBLISH, DIRECT), len(fx.calls)), ({"ok": True}, 1))

    def test_an_auto_landing_may_still_omit_the_head_it_pins(self) -> None:
        with _landing("github") as fx:
            fx.update(merge_policy="auto")
            res, merges = fx.land({"repo": fx.repo, "change_id": 21})
            self.assertEqual((res["merged"], merges), (True, 1), res)

    def test_the_merge_gate_reports_the_governing_restriction_and_never_authorizes_landing(self) -> None:
        with _delivery(merge_policy="auto") as fx:
            from factonio import ledger
            before = ledger.histories("decision.asked")
            ready = {"ok": True, "ready_to_merge": True}
            with mock.patch("factonio.repos.inspect_change_gate", return_value=dict(ready)) as gate:
                direct = ask_suite._tool(GATE)(fx.args({"repo": "acme/app", "change_id": 9, "workstream": FREE}))
            gate.assert_called_once()
            self.assertEqual((direct["ready_to_merge"], direct["merge_restriction"]), (True, {
                "target_repo": "acme/app", "policy_field": "merge_policy", "policy": "auto",
                "approval_required": False, "authorized": False}))
            self.assertEqual(ledger.histories("decision.asked"), before)
            fx.fork.update(merge_policy="ask")
            with mock.patch("factonio.repos.inspect_change_gate", return_value=dict(ready)):
                watched = ask_suite._tool(GATE)(fx.args(LAND_DIRECT))
            self.assertTrue(watched["merge_restriction"]["approval_required"])
            with mock.patch("factonio.repos._run_gh", _Gh()) as gh:
                self.assertFalse(fx.handlers[LAND](fx.args(LAND_DIRECT))["ok"], "reading the gate is not consent")
                self.assertEqual(gh.merge_flags(), [])


@contextlib.contextmanager
def _publishing(policy: str) -> Iterator[tuple[_Delivery, dict[str, Any], list[str]]]:
    """A direct publish of a locally verified branch with only the network (base lookup, push) intercepted: ``pushes`` are the URLs
    git would have pushed to."""
    from factonio import repos

    with _git_env(), _delivery(publish_policy=policy) as fx:
        git, checkout = fx.fork.git, fx.fork.checkout
        git("symbolic-ref", "HEAD", "refs/heads/main")
        _commit(checkout, {"a": "1"}, "base")
        git("checkout", "-q", "-b", "feat/z")
        sha = _commit(checkout, {"z": "1"}, "z")
        seed_local_verification("acme/app", "feat/z", sha, "main", workstream=FREE)
        real, pushes = repos._run_git, []

        def run(args: list[str], **kw: Any) -> Any:
            if args[0] == "push":
                pushes.append(args[-2])  # the resolved destination, never a remote name
            elif args[0] != "ls-remote":
                return real(args, **kw)
            elif args[:2] == ["ls-remote", "--heads"]:
                return subprocess.CompletedProcess(args, 0, "", "")  # inspect every local commit as unpublished
            elif args[-1] != "refs/heads/main" and not pushes:
                return subprocess.CompletedProcess(args, 2, "", "")
            return subprocess.CompletedProcess(args, 0, f"{sha}\t{args[-1]}\n" if args[0] == "ls-remote" else "", "")

        with mock.patch("factonio.repos._run_git", run), \
                mock.patch("factonio.repos.push_messages.run_git_lookup", run), \
                mock.patch("factonio.repos._run_gh", PublishGh(head=sha, create_rc=1)):
            yield fx, {**DIRECT, "repo": fx.fork.slug, "expected_head_sha": sha}, pushes


class _Landing:
    """Change 21 of a Repository without a checkout, landed for real through a fake ``gh`` or GitLab adapter."""

    def __init__(self, forge: str, repo: str) -> None:
        from factonio.entrypoints import agent_tools

        self.forge, self.repo, self.gate = forge, repo, agent_tools
        self.source: dict[str, Any] = {"is_cross_repository": False}  # what GitLab attests of the MR's source project
        self.args = {"repo": repo, "change_id": 21, "expected_head_sha": SHA}
        self.reviewed = False

    def update(self, **fields: Any) -> None:
        from factonio.repos import update_repo

        update_repo(self.repo, actor="human", **fields)

    @contextlib.contextmanager
    def live(self, source: str, base: str, default: str, merged_base: Optional[str] = None) -> Iterator[Any]:
        """The Change as its forge reports it, merged onto ``merged_base`` (default: ``base``); yields a callable
        counting the merges sent."""
        from factonio.adapters.forges.gitlab import GitLabForgeAdapter

        if not self.reviewed:
            from tests._repo_fixtures import seed_review
            seed_review("t-consent", {"code": "t_c", "behavior": "t_b"}, repository=self.repo, change=21,
                        head=SHA, base=base, verdicts={"code": "pass", "behavior": "pass"})
            self.reviewed = True  # Never renew a review when the forge changes the destination.
        if self.forge == "github":
            gh = _Gh(source, base, default)
            gh.merged_base = merged_base or base
            with mock.patch("factonio.repos._run_gh", gh):
                yield lambda: len(gh.merge_flags())
            return
        state = ChangeState(forge="gitlab", change_id=21, state="open", head_sha=SHA, head_branch=source,
                            base_branch=base, mergeable=True, approved=True, target_repo=self.repo,
                            **self.source, checks=(ChangeCheck("ci", "pass"),))
        landed = LandResult(ok=True, change_id=21, method="squash", merged=True, landed_sha=OTHER,
                            merged_base_branch=merged_base or base)
        with mock.patch.object(GitLabForgeAdapter, "inspect_change", return_value=state), \
                mock.patch.multiple(GitLabForgeAdapter, list_open_changes=lambda *_a, **_k: (),
                                    source_branch_exists=lambda *_a, **_k: True), \
                mock.patch.object(GitLabForgeAdapter, "land_change", return_value=landed) as land:
            yield lambda: land.call_count

    def ask(self, args: dict[str, Any], source: str = "feat/a", base: str = "main", default: str = "main") -> Any:
        with self.live(source, base, default):
            return ask_suite._tool(LAND)(args)

    question: dict[str, Any] | None = None

    def offer(self, args: dict[str, Any], **live: str) -> str:
        from factonio.orchestrator.decisions import read_question

        out = self.ask(args, **live)
        assert "question_id" in out, out
        self.question = read_question(out["question_id"])
        assert self.question
        return self.question["question"] + "\n" + self.question["why"]

    def land(self, args: dict[str, Any], source: str = "feat/a", base: str = "main", default: str = "main",
             merged_base: Optional[str] = None) -> tuple[dict[str, Any], int]:
        with self.live(source, base, default, merged_base) as merges:
            if not self.question:
                return ask_suite._tool(LAND)(args), merges()
            from factonio.orchestrator.decisions import Conflict, decide
            from factonio.verification.decision_host import Caller

            q = self.question
            try:
                result = decide(q["workstream"], q["id"], "land", "", q["digest"], Caller("desktop", False, (), True))
            except Conflict as exc:
                return {"ok": False, "merged": False, "refused": True, "error": str(exc)}, merges()
            from factonio import ledger
            events = ledger.read(q["workstream"])
            request = next(e for e in events if e.cause == result["decision_id"] and e.data["kind"] == "land")
            end = next(e for e in events if e.cause == request.id and e.type == "action.settled")
            return end.data["result"], merges()


@contextlib.contextmanager
def _landing(forge: str) -> Iterator[_Landing]:
    spec = "acme/sample" if forge == "github" else "https://gitlab.com/grp/sample"
    with isolated_hermes_home(stores=True) as home, ask_suite._no_worker_env():
        ask_suite._register(home, spec, checkout=False) if forge == "github" else _register_gitlab(home, spec)
        yield _Landing(forge, spec.removeprefix("https://gitlab.com/"))


def _register_gitlab(home: Path, spec: str) -> None:
    from factonio.repos import add_repo

    path = home / "dev" / "sample"
    path.mkdir(parents=True)
    add_repo(spec, local_path=str(path), clone=False, inspect_remote=False)


class TestTargetConsentGuard(unittest.TestCase):
    def _refused(self, fx: _Delivery, tool: str, args: dict[str, Any], why: str = "refused") -> None:
        res = fx.run(tool, args)
        self.assertEqual((res["ok"], fx.calls), (False, []), res)
        self.assertIn(why, res["error"])

    def test_no_remote_that_reaches_another_repository_is_a_direct_publish(self) -> None:
        """Whatever the remote is called or padded with, and with or without a prompt."""
        fork, upstream = "https://github.com/me/app.git", "https://github.com/acme/app.git"

        def split_push(fx: _Delivery) -> None:
            fx.fork.git("remote", "set-url", "--push", "origin", fork)

        def group(fx: _Delivery) -> None:
            fx.fork.git("config", "remotes.origin", "fork")

        def rewrite(fx: _Delivery) -> None:
            fx.fork.git("config", f"url.{fork}.pushInsteadOf", upstream)

        def two_urls(fx: _Delivery) -> None:
            fx.fork.git("remote", "set-url", "--add", "--push", "origin", upstream)
            fx.fork.git("remote", "set-url", "--add", "--push", "origin", fork)

        def refused(fx: _Delivery, args: dict[str, Any], pushes: list[str], remote: Any) -> None:
            call = {**args, "remote": remote}
            self.assertEqual((fx.ask(PUBLISH, call) or {}).get("action"), "block")
            res = fx.handlers[PUBLISH](call)
            self.assertEqual((res["ok"], pushes), (False, []), res)
            self.assertIn("remote", res["error"])

        for policy in ("auto", "ask"):
            with _publishing(policy) as (fx, args, pushes):
                fx.fork.git("remote", "add", "mine", "git@github.com:Me/App.git")
                fx.fork.git("remote", "add", "elsewhere", "https://example.com/acme/app.git")
                fx.fork.git("remote", "add", "mirror", str(fx.fork.home / "mirror.git"))
                for remote in ("fork", " fork", "fork ", "\tfork", " origin", "mine", "elsewhere", "missing", "mirror", "",
                               fork, None, 7):
                    with self.subTest(policy=policy, remote=remote):
                        refused(fx, args, pushes, remote)
        for change in (split_push, group, rewrite, two_urls):
            with self.subTest(change=change.__name__), _publishing("auto") as (fx, args, pushes):
                change(fx)
                refused(fx, args, pushes, "origin")

    def test_a_mirror_fetch_never_excuses_a_push_elsewhere(self) -> None:
        for policy in ("auto", "ask"):
            for push in ("https://github.com/me/app.git", "https://github.com/acme/other.git"):
                with self.subTest(policy=policy, push=push), _publishing(policy) as (fx, args, pushes):
                    fx.fork.git("remote", "set-url", "origin", str(fx.fork.home / "mirror.git"))
                    fx.fork.git("remote", "set-url", "--push", "origin", push)
                    self.assertEqual((fx.ask(PUBLISH, args) or {}).get("action"), "block")
                    self.assertIn("remote", fx.handlers[PUBLISH](args)["error"])
                    self.assertEqual(pushes, [])

    def test_a_filesystem_remote_registration_refuses_is_never_a_direct_publish(self) -> None:
        for config, remote in ((GHES, "origin"), (GHES, "mirror"), (SELF_HOSTED, "mirror"), (GITLAB, "mirror")):
            for policy in ("auto", "ask"):
                with self.subTest(upstream=config["upstream"], remote=remote, policy=policy), \
                        _delivery(publish_policy=policy, **config) as fx:
                    path = str(fx.fork.home / "mirror.git")
                    fx.fork.git("remote", *(("set-url",) if remote == "origin" else ("add",)), remote, path)
                    if remote == "origin":
                        with self.assertRaisesRegex(ValueError, "origin remote that is not a repository"):
                            fx.fork.readd()
                    call = {**DIRECT, "remote": remote}
                    self.assertEqual((fx.ask(PUBLISH, call) or {}).get("action"), "block")
                    self._refused(fx, PUBLISH, call, "remote")

    def test_an_ssh_remote_of_another_repository_is_never_a_direct_publish(self) -> None:
        for (config, own, _), others in zip(SSH_ORIGINS, (
            ("git@gitlab.internal:me/repo.git", "git@gitlab.internal:group/other.git", "git@gitlab.example:group/repo.git",
             "https://gitlab.internal/group/repo.git"),
            ("ssh://git@ssh.github.com:443/me/app.git", "ssh://git@ssh.github.com:443/acme/other.git",
             "ssh://git@altssh.gitlab.com:443/acme/app.git", "https://ssh.github.com:8443/acme/app.git")), strict=True):
            with _delivery(publish_policy="auto", **config) as fx:
                for url in others:
                    for push_only in (False, True):
                        with self.subTest(url=url, push_only=push_only):
                            fx.fork.git("remote", "set-url", "origin", own if push_only else url)
                            fx.fork.git("remote", "set-url", "--push", "origin", url)
                            self.assertEqual((fx.ask(PUBLISH, DIRECT) or {}).get("action"), "block")
                            self._refused(fx, PUBLISH, DIRECT, "remote")

    def test_a_malformed_branch_pin_is_refused_before_the_change_is_inspected(self) -> None:
        from factonio.repos import land_change, publish_merge

        for forge in ("github", "gitlab"):
            with _landing(forge) as fx, fx.live("feat/a", "main", "main") as merges:
                for pin in ("expected_base_branch", "expected_source_branch"):
                    for value in ("feat/x\n", "", "--force", "a:b", 7):
                        with self.subTest(forge=forge, pin=pin, value=value), \
                                mock.patch("factonio.repos._run_gh") as gh, \
                                mock.patch.object(publish_merge, "inspect_forge_gate") as gate:
                            res = land_change(fx.repo, 21, expected_head_sha=SHA, **{pin: value})
                            self.assertEqual((res["ok"], res["merged"], res["refused"]), (False, False, True), res)
                            self.assertIn(pin, res["error"])
                            self.assertEqual((gh.call_count, gate.call_count, merges()), (0, 0, 0))
                self.assertTrue(land_change(fx.repo, 21, expected_head_sha=SHA)["merged"], "no pin stays valid")

    def test_a_change_retargeted_during_the_merge_is_reported_merged_but_not_ok(self) -> None:
        for forge in ("github", "gitlab"):
            with self.subTest(forge=forge), _landing(forge) as fx:
                fx.offer(fx.args)
                res, merges = fx.land(fx.args, merged_base="release")
                self.assertEqual((res["ok"], res["merged"], res["merged_base_branch"], merges),
                                 (False, True, "release", 1), res)
                self.assertIn("merged onto 'release', not the approved base 'main'", res["error"])
                self.assertEqual([r["result"] for r in ask_suite._merge_rows()], ["merged"])
            with self.subTest(forge=forge, policy="auto"), _landing(forge) as fx:
                fx.update(merge_policy="auto")
                result, count = fx.land(fx.args, merged_base="release")
                self.assertEqual((result["merged"], result["ok"], count), (True, False, 1), "auto also pins its target")

    def test_a_publish_approval_dies_when_its_remote_is_repointed(self) -> None:
        fork = "https://github.com/me/app.git"
        with _publishing("ask") as (fx, args, pushes):
            from factonio.ledger.publications import publications
            from factonio.orchestrator.actions import run

            question = fx.handlers[PUBLISH](args)
            fx.fork.git("remote", "set-url", "origin", fork)
            self.assertFalse(fx.handlers[PUBLISH](args)["ok"])
            self.assertEqual(_answer(question), 409)
            fx.fork.git("remote", "set-url", "origin", str(fx.fork.home / "mirror.git"))  # allowed, but not approved
            self.assertEqual(_answer(question), 409)
            self.assertEqual(pushes, [])
            fx.fork.git("remote", "set-url", "origin", "https://github.com/acme/app.git")
            fresh = fx.handlers[PUBLISH](args)
            self.assertNotEqual(fresh["question_id"], question["question_id"])

            def repoint_then_run(request: Any) -> Any:
                fx.fork.git("remote", "set-url", "origin", str(fx.fork.home / "mirror.git"))
                return run(request)

            with mock.patch("factonio.orchestrator.actions.run", repoint_then_run):
                self.assertEqual(_answer(fresh), 0)
            self.assertEqual(publications()[0]["evidence"]["check"], "target_changed")
            self.assertEqual(pushes, [])

    def test_a_landing_approval_is_refused_once_a_live_branch_differs(self) -> None:
        for forge in ("github", "gitlab"):
            for stacked, approved, live, default in (
                (True, {"base": "release"}, {"base": "main"}, None), (True, {}, {"base": "release"}, None),
                (False, {}, {"base": "release", "default": "release"}, "release"), (False, {}, {"source": "feat/b"}, None),
            ):
                with self.subTest(forge=forge, stacked=stacked, live=live), _landing(forge) as fx:
                    args = {**fx.args, "allow_stacked_merge": stacked}
                    fx.offer(args, **approved)
                    if default is not None:
                        fx.update(default_branch=default)
                    res, merges = fx.land(args, **live)
                    self.assertEqual((res["ok"], res["merged"], res["refused"], merges), (False, False, True, 0), res)
                    self.assertIn("Landing withdrawn:", res["error"])
                    self.assertEqual(fx.land(args, **approved)[1], 0, "the refused landing spent its approval")

    def test_a_landing_whose_branches_cannot_be_read_is_never_asked(self) -> None:
        for forge in ("github", "gitlab"):
            for live in ({"base": ""}, {"source": "two\nlines"}):
                with self.subTest(forge=forge, live=live), _landing(forge) as fx:
                    out = fx.ask(fx.args, **live)
                    self.assertTrue(out["refused"], out)
                    self.assertRegex(out["error"], "branch|base")
                    self.assertNotIn("question_id", out)

    def test_an_auto_call_without_a_decision_reaches_the_domain_only_to_be_refused(self) -> None:
        """Even arguments the domain alone would accept carry no consent."""
        with _publishing("auto") as (fx, args, pushes), \
                mock.patch("factonio.entrypoints.agent_tools_delivery.delivery_decision", return_value=None):
            res = fx.handlers[PUBLISH](args)
            self.assertEqual((res["ok"], res["check"], pushes), (False, "publish_policy", []), res)
        with _landing("github") as fx, \
                mock.patch("factonio.entrypoints.agent_tools_delivery.delivery_decision", return_value=None):
            fx.update(merge_policy="auto")
            res, merges = fx.land(fx.args)
            self.assertEqual((res["ok"], res["check"], merges), (False, "merge_policy", 0), res)

    def test_one_approval_runs_one_exact_operation_once(self) -> None:
        swaps = {PUBLISH: ({"branch": "feat/b"}, {"expected_head_sha": OTHER}, {"title": "Other"}, {"body": "x"},
                           {"draft": True}, {"workstream": "other"}),
                 LAND: ({"change_id": 8}, {"expected_head_sha": OTHER}, {"method": "rebase"}, {"delete_branch": False},
                        {"allow_patch_continuity": True}, {"fetch": True}, {"workstream": "other"})}
        with _landing("github") as fx:
            fx.offer(fx.args)
            assert fx.question
            for swap in swaps[LAND]:
                with self.subTest(tool=LAND, swap=swap), fx.live("feat/a", "main", "main") as merges:
                    result = ask_suite._tool(LAND)({**fx.args, **swap})
                    self.assertFalse(result["ok"])
                    self.assertNotEqual(result.get("question_id"), fx.question["id"])
                    self.assertEqual(merges(), 0)
            fx.offer(fx.args)
            self.assertEqual(fx.land(fx.args)[1], 1)
            self.assertEqual(fx.land(fx.args)[1], 0)
        with _publishing("ask") as (fx, args, pushes):
            question = fx.handlers[PUBLISH](args)
            for swap in swaps[PUBLISH]:
                with self.subTest(tool=PUBLISH, swap=swap):
                    result = fx.handlers[PUBLISH]({**args, **swap})
                    self.assertFalse(result.get("published"))
                    if swap.keys() & {"title", "body", "draft"}:
                        self.assertNotEqual(result["question_id"], question["question_id"])
                        self.assertEqual(_answer(question), 409)
                        question = result
                    else:
                        self.assertNotIn("question_id", result)
                    self.assertEqual(pushes, [])
            self.assertEqual((_answer(question), _answer(question)), (0, 0))
            self.assertEqual(len(pushes), 1)

    def test_auto_never_gives_a_worker_authority(self) -> None:
        with _delivery(publish_policy="auto", merge_policy="auto") as fx:
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                for tool, args in ((PUBLISH, DIRECT), (LAND, LAND_DIRECT)):
                    with self.subTest(tool=tool):
                        self.assertIn("worker", (fx.ask(tool, args) or {})["message"])
                        self._refused(fx, tool, args, "owner-only")

    def test_unattended_yolo_or_unapproved_ask_calls_are_blocked(self) -> None:
        with _publishing("ask") as (fx, args, pushes):
            out = fx.handlers[PUBLISH](args)
            self.assertFalse(out["published"])
            for off, yolo, human in ((True, False, True), (False, True, True), (False, False, False)):
                with self.subTest(off=off, yolo=yolo, human=human), mock.patch.dict(os.environ, {
                        "HERMES_EXEC_ASK": str(int(not off)), "HERMES_YOLO_MODE": str(int(yolo)),
                        "HERMES_INTERACTIVE": str(int(human))}):
                    self.assertIsNone(fx.hook(tool_name=PUBLISH, args=args))
                    self.assertEqual(fx.handlers[PUBLISH](args)["question_id"], out["question_id"])
            self.assertFalse(hasattr(fx.gate, "post_approval_response"))
            self.assertEqual(fx.handlers[PUBLISH](args), out)
            self.assertEqual(pushes, [])


REG = DeliveryRegistration("acme-app", "acme/app", "github", "github.com", "main", "auto")


class TestTargetConsentGuardCore(unittest.TestCase):
    def test_each_rule_refuses_on_its_own(self) -> None:
        direct = DeliveryRequest("publish", "feat/z", FREE)
        for reason, req in (
            ("operation", DeliveryRequest("other", 7)),
            ("remote", dataclasses.replace(direct, push=("repo", "me/app"))),
            ("remote", dataclasses.replace(direct, push=("unknown", ""))),
            ("remote", dataclasses.replace(direct, push=("unknown", "acme/app"))),
            ("remote", dataclasses.replace(direct, remote="mirror", push=("path", "/srv/app.git"))),
        ):
            with self.subTest(req=req), self.assertRaises(DeliveryRefused) as refused:
                delivery_route(REG, req)
            self.assertEqual(refused.exception.check, reason)

    def test_explicit_values_equal_to_the_route_are_not_conflicts(self) -> None:
        direct = DeliveryRequest("publish", "feat/z", FREE)
        self.assertEqual([delivery_route(REG, dataclasses.replace(direct, base_branch=b)).base_branch
                          for b in (None, "", "dev")], ["main", "", "dev"])
        self.assertEqual([delivery_route(REG, dataclasses.replace(direct, remote=r)).remote
                          for r in (None, "", "mirror")], ["origin", "", "mirror"])
        self.assertEqual([delivery_route(REG, dataclasses.replace(direct, push=p)).push_repo for p in (
            None, ("repo", "ACME/app"), ("path", "/srv/app.git"))], [None, "acme/app", "local path /srv/app.git"])
        local = dataclasses.replace(REG, forge="local")
        landing = DeliveryRequest("land", "feat/z", FREE)
        self.assertEqual([(r.source_branch, r.base_branch, r.remote) for r in (
            delivery_route(local, landing), delivery_route(REG, landing))],
            [("feat/z", "main", None), (None, None, None)])

    def test_a_landing_decision_needs_and_is_identified_by_its_branches(self) -> None:
        from factonio import ledger
        from factonio.orchestrator.land_questions import same_land
        with _landing("github") as fx:
            fx.offer(fx.args)
            assert fx.question
            bound = next(e.data["landing"] for e in ledger.read(fx.question["workstream"]) if e.id == fx.question["id"])
            self.assertEqual((bound["branch"], bound["base"]), ("feat/a", "main"))
            self.assertTrue(same_land(bound, bound))
            for name in ("source", "branch", "base"):
                self.assertFalse(same_land(bound, {**bound, name: "other"}))
            for name in ("branch", "base"):
                self.assertFalse(same_land(bound, {**bound, name: None}))

    def test_only_publishing_uses_the_publish_policy(self) -> None:
        for policy in ("ask", "auto"):
            reg = dataclasses.replace(REG, policy=policy)
            for op in ("publish", "land", "inspect"):
                route = delivery_route(reg, DeliveryRequest(op, "feat/z" if op == "publish" else 7, FREE))
                field = "publish_policy" if op == "publish" else "merge_policy"
                self.assertEqual((route.policy_field, route.policy, route.registered_repo), (field, policy, "acme/app"))
                if op == "inspect":
                    self.assertEqual(merge_restriction(route), {"policy_field": field, "policy": policy,
                                     "target_repo": "acme/app", "approval_required": policy == "ask", "authorized": False})


if __name__ == "__main__":
    unittest.main()