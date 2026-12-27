"""One delivery target per consent: which policy governs a publish or land call, what its prompt names, and that only
the approved terms run. ``-k TargetConsentFlow`` is normal use, ``-k TargetConsentGuard`` refusal and replay.

Bindings are fixture ``start_workstream`` rows on real checkouts, offline."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import sqlite3
import subprocess
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests import test_merge_method_and_ask_defaults as ask_suite
from tests._env import isolated_hermes_home
from tests._repo_fixtures import PublishFixture, PublishGh, _commit, _git_env, seed_local_verification
from tests.test_fork_registration import _Fork
from tests.test_workstream_pause_forge import _built
from tests.test_workstream_pause import _board

from factonio.foundation.ports import ChangeCheck, ChangeState, LandResult
from factonio.verification.delivery_target import (
    UNBOUND,
    DeliveryBinding,
    DeliveryDecision,
    DeliveryRefused,
    DeliveryRegistration,
    DeliveryRequest,
    delivery_route,
    governing,
    integration_stamp,
    merge_restriction,
    recorded_binding,
    stamped_integration,
)

SHA, OTHER = "a" * 40, "b" * 40
WS, FREE = "app-bound", "app-free"
PUBLISH, LAND, GATE = "factonio_publish_change", "factonio_land_change", "factonio_change_gate"
UNIT = {"repo": "acme/app", "workstream": WS, "target": "integration", "branch": "feat/a", "expected_head_sha": SHA,
        "title": "Add a", "body": "why"}
RELEASE = {**UNIT, "target": "upstream", "from_integration": True, "branch": "integ"}
LAND_UNIT = {"repo": "acme/app", "workstream": WS, "target": "integration", "change_id": 7, "expected_head_sha": SHA}
LAND_RELEASE = {**LAND_UNIT, "target": "upstream"}
DIRECT = {"repo": "acme/app", "workstream": FREE, "branch": "feat/z", "expected_head_sha": SHA, "title": "Add z"}
LAND_DIRECT = {"repo": "acme/app", "workstream": FREE, "change_id": 9, "expected_head_sha": SHA}
UNAVAILABLE = "integration_unavailable"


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


class _Delivery:
    """A registered upstream with a fork, Workstream ``WS`` bound to ``integ`` with Change 7 recorded on both
    Repositories, and the unbound ``FREE``. ``calls`` are the executions that got past consent."""

    def __init__(self, fork: _Fork) -> None:
        from factonio.entrypoints import agent_tools

        self.fork, self.gate, self.calls = fork, agent_tools, []
        self.hook = agent_tools.make_pre_tool_call_hook(None)
        self.fork_repo = fork.saved()["integration_repo"]
        self.handlers = {tool: ask_suite._tool(tool) for tool in (PUBLISH, LAND)}  # registered in the owner's session
        self.revision = self.bind("integ")
        self.start(FREE)
        self.upstream = json.loads(fork.store.read_text(encoding="utf-8"))[fork.slug]["repo"]
        self.published("integration", self.fork_repo, "feat/a", "integ")
        self.published("upstream", self.upstream, "integ", "main")

    def start(self, workstream: str, **evidence: Any) -> str:
        from factonio.trail import log_decision

        return str(log_decision("start_workstream", workstream=workstream, repo_slug=self.fork.slug, phase="define",
                                why="start", evidence={"mode": "feature", **evidence}, result="spawned")["id"])

    def bind(self, branch: Any) -> str:
        return self.start(WS, integration_branch=branch)

    def published(self, target: str, repo: str, branch: str, base: str, number: int = 7) -> None:
        from factonio.trail import log_decision

        log_decision("publish_change", workstream=WS, repo_slug=self.fork.slug, phase="publish", why="published",
                     result="published", evidence={
                         "target": target, "target_repo": repo, "change_id": number, "branch": branch, "base_branch": base,
                         "head_sha": SHA, "binding_revision": self.revision})

    def args(self, args: dict[str, Any]) -> dict[str, Any]:
        return {**args, "repo": self.fork.slug} if args.get("repo") == "acme/app" else args

    def ask(self, tool: str, args: dict[str, Any], *, human: bool = True) -> Optional[dict[str, Any]]:
        with mock.patch.multiple(self.gate, _approvals_off=lambda: False, _yolo_active=lambda: False,
                                 _interactive_human=lambda: human), \
                mock.patch("factonio.repos._run_gh", _Gh("feat/z", "feat/parent")):
            return self.hook(tool_name=tool, args=self.args(args))

    def approve(self, tool: str, args: dict[str, Any]) -> str:
        out = self.ask(tool, args)
        assert out is not None and out["action"] == "approve", out
        self.gate.post_approval_response(pattern_key=f"plugin_rule:{out['rule_key']}", choice="once")
        return str(out["message"])

    def run(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """The registered handler with every delivery seam recorded instead of executed."""
        def seam(name: str) -> Any:
            def record(*a: Any, **kw: Any) -> dict[str, Any]:
                self.calls.append((name, a, kw))
                return {"ok": True}
            return record

        with contextlib.ExitStack() as stack:
            for name in ("deliver_bound", "publish_pr", "land_change"):
                stack.enter_context(mock.patch(f"factonio.repos.{name}", seam(name)))
            return self.handlers[tool](self.args(args))


@contextlib.contextmanager
def _delivery(upstream: str = "acme/app", origin: str = "https://github.com/acme/app.git",
              fork: str = "https://github.com/me/app.git", fork_repo: str = "me/app", **add: Any
              ) -> Iterator[_Delivery]:
    from factonio.entrypoints import agent_tools

    with isolated_hermes_home(stores=True) as home, ask_suite._no_worker_env(), \
            mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1"}), \
            mock.patch.object(agent_tools, "_PENDING_ESCALATIONS", {}), \
            mock.patch.object(agent_tools, "_AUTHORIZED_ESCALATIONS", []):
        os.environ.pop("HERMES_TENANT", None)
        fx = _Fork(home, upstream, origin, fork, **add)
        fx.update(integration_remote="fork", integration_repo=fork_repo)
        yield _Delivery(fx)


GITLAB = {"upstream": "https://gitlab.com/grp/sub/app", "origin": "https://gitlab.com/grp/sub/app.git",
          "fork": "git@gitlab.com:me/team/app.git", "fork_repo": "me/team/app"}


SELF_HOSTED = {"upstream": "https://gitlab.internal:8443/group/repo", "origin": "https://gitlab.internal:8443/group/repo.git",
               "fork": "https://gitlab.internal:8443/me/repo.git", "fork_repo": "me/repo", "forge": "gitlab"}
GHES = {"upstream": "https://ghe.internal/acme/app", "origin": "https://ghe.internal/acme/app.git",
        "fork": "https://ghe.internal/me/app.git", "forge": "github"}
SSH_ORIGINS = ((SELF_HOSTED, "git@gitlab.internal:group/repo.git", "group/repo"),
               ({}, "ssh://git@ssh.github.com:443/acme/app.git", "acme/app"))


class TestTargetConsentFlow(unittest.TestCase):
    def test_a_prompt_names_every_term_and_execution_gets_exactly_the_approved_decision(self) -> None:
        for config, host, up, fork in (({}, "github.com", "acme/app", "me/app"),
                                       (GITLAB, "gitlab.com", "grp/sub/app", "me/team/app")):
            with _delivery(**config) as fx:
                for tool, args, terms in (
                    (PUBLISH, UNIT, ("Publish branch feat/a", f"{fork} on {host}", "remote fork", "base_branch integ",
                                     "'Add a'", "draft=False", "body: 3 chars", "integration_publish_policy is ask")),
                    (LAND, LAND_UNIT, (f"Land change #7 in {fork} onto branch integ", f"{fork} branch feat/a",
                                       "method squash", "delete_branch=True", "integration_merge_policy is ask")),
                    (PUBLISH, RELEASE, (f"Publish branch integ of {fork}", "nothing is pushed", f"target upstream: {up} on {host}",
                                        f"from {fork} branch integ", "base_branch main", "from_integration=True",
                                        "; publish_policy is ask")),
                    (LAND, LAND_RELEASE, (f"Land change #7 in {up} onto branch main", f"{fork} branch integ",
                                          "; merge_policy is ask")),
                ):
                    with self.subTest(host=host, tool=tool, target=args["target"]):
                        message = fx.approve(tool, args)
                        for term in (*terms, SHA, f"target {args['target']}", f"Workstream {WS}", fx.revision,
                                     f"registered Repository {up}"):
                            self.assertIn(term, message)
                        approved = fx.gate._resolved(tool, fx.args(args)).decision
                        self.assertEqual(fx.run(tool, args), {"ok": True})
                        self.assertEqual(fx.calls.pop(), ("deliver_bound", (approved,), {"card_id": None, "actor": "orchestrator"}))
                        self.assertEqual(fx.calls, [])

    def test_auto_drops_only_its_own_prompt_in_an_unattended_driver_turn(self) -> None:
        """A notification-started turn has no human to answer, so each target's own policy decides alone."""
        cases = ((PUBLISH, UNIT, "integration_publish_policy"), (LAND, LAND_UNIT, "integration_merge_policy"),
                 (PUBLISH, RELEASE, "publish_policy"), (LAND, LAND_RELEASE, "merge_policy"))
        with _delivery() as fx:
            shell = fx.hook(tool_name="terminal", args={"command": "git push fork feat/a"})
            for auto in [field for *_, field in cases]:
                fx.fork.update(**{field: "auto" if field == auto else "ask" for *_, field in cases})
                for tool, args, field in cases:
                    with self.subTest(auto=auto, governed_by=field):
                        out, res = fx.ask(tool, args, human=False), fx.run(tool, args)
                        if field == auto:
                            self.assertEqual((out, res), (None, {"ok": True}))
                            self.assertEqual(fx.calls.pop()[1][0].route.policy_field, field)
                        else:
                            self.assertEqual((out or {})["action"], "block")
                            self.assertIn(f"({field}: ask)", (out or {})["message"])
                            self.assertFalse(res["ok"])
                        self.assertEqual(fx.calls, [])
            self.assertEqual(fx.hook(tool_name="terminal", args={"command": "git push fork feat/a"}), shell)
            self.assertEqual((fx.gate._PENDING_ESCALATIONS, fx.gate._AUTHORIZED_ESCALATIONS), ({}, []))

    def test_an_unbound_workstream_keeps_direct_delivery_with_and_without_the_upstream_target(self) -> None:
        with _delivery() as fx:
            fx.fork.git("remote", "add", "mirror", "git@github.com:Acme/App.git")  # another name for the upstream
            for policy in ("ask", "auto"):
                fx.fork.update(publish_policy=policy, merge_policy=policy)
                for extra in ({}, {"target": "upstream"}):
                    with self.subTest(policy=policy, extra=extra):
                        stacked = {**DIRECT, **extra, "base_branch": "feat/parent", "remote": "mirror"}
                        landing = {**LAND_DIRECT, **extra, "allow_stacked_merge": True, "delete_branch": False}
                        if policy == "ask":
                            self.assertIn("base_branch feat/parent", fx.approve(PUBLISH, stacked))
                            self.assertIn("onto branch feat/parent", fx.approve(LAND, landing))
                        self.assertEqual((fx.run(PUBLISH, stacked), fx.run(LAND, landing)), ({"ok": True},) * 2)
                        (_, _, land), (_, _, publish) = fx.calls.pop(), fx.calls.pop()
                        self.assertEqual([publish[k] for k in ("base_branch", "remote", "workstream")],
                                         ["feat/parent", "mirror", FREE])
                        self.assertEqual([land[k] for k in ("allow_stacked_merge", "delete_branch", "method")],
                                         [True, False, "squash"])
                        self.assertEqual((land["expected_source_branch"], land["expected_base_branch"]),
                                         ("feat/z", "feat/parent") if policy == "ask" else (None, None))
                        self.assertEqual("approved_head_sha" in publish, policy == "ask")
                        self.assertEqual("approved_head_sha" in land, policy == "ask")

    def test_an_approved_direct_publish_really_pushes_only_the_approved_commit_to_origin(self) -> None:
        from factonio.entrypoints import agent_tools

        with isolated_hermes_home(stores=True) as home, _git_env(), ask_suite._no_worker_env(), \
                mock.patch.object(agent_tools, "_AUTHORIZED_ESCALATIONS", []), \
                mock.patch.multiple(agent_tools, _approvals_off=lambda: False, _yolo_active=lambda: False,
                                    _interactive_human=lambda: True):
            fx = PublishFixture(home)
            fx.verify()
            args = {"repo": "acme/sample", "branch": "feat/x", "expected_head_sha": fx.sha, "title": "Add x"}
            out = agent_tools.make_pre_tool_call_hook(None)(tool_name=PUBLISH, args=args)
            agent_tools.post_approval_response(pattern_key=f"plugin_rule:{out['rule_key']}", choice="once")
            with mock.patch("factonio.repos._run_gh", PublishGh(head=fx.sha)):
                res = ask_suite._tool(PUBLISH)(args)
                self.assertTrue(res["published"], res)
                self.assertIn("one-shot", ask_suite._tool(PUBLISH)(args)["error"])
            self.assertEqual(fx.origin_ref("feat/x"), fx.sha)

    def test_a_direct_publish_to_the_upstream_pushes_once_under_either_policy(self) -> None:
        for policy in ("ask", "auto"):
            with self.subTest(policy=policy), _publishing(policy) as (fx, args, pushes):
                if policy == "ask":
                    self.assertIn("to remote origin (acme/app)", fx.approve(PUBLISH, args))
                else:
                    self.assertIsNone(fx.ask(PUBLISH, args))
                fx.handlers[PUBLISH](args)
                self.assertEqual(pushes, ["https://github.com/acme/app.git"])

    def test_an_ssh_origin_of_the_registered_repository_is_a_direct_publish(self) -> None:
        for config, url, repo in SSH_ORIGINS:
            for policy in ("ask", "auto"):
                with self.subTest(url=url, policy=policy), _delivery(publish_policy=policy, **config) as fx:
                    fx.fork.git("remote", "set-url", "origin", url)
                    if policy == "ask":
                        self.assertIn(f"to remote origin ({repo})", fx.approve(PUBLISH, DIRECT))
                    self.assertEqual((fx.run(PUBLISH, DIRECT), len(fx.calls)), ({"ok": True}, 1))

    def test_an_expired_approval_never_hides_an_older_one_that_still_holds(self) -> None:
        with _landing("github") as fx:
            args, now = {**fx.args, "allow_stacked_merge": True}, [0.0]
            with mock.patch.object(fx.gate, "_clock", lambda: now[0]):
                first = fx.ask(args, base="main")
                now[0] = 100.0
                fx.approve(args, base="release")
                fx.gate.post_approval_response(pattern_key=f"plugin_rule:{first['rule_key']}", choice="once")
                now[0] = fx.gate.ESCALATION_TTL_SECONDS + 50.0  # the newest answer has expired, "release" has not
                res, merges = fx.land(args, base="release")
                self.assertEqual((res.get("merged"), merges), (True, 1), res)
                self.assertEqual(fx.land(args, base="main")[1], 0, "the expired approval authorizes nothing")

    def test_an_approved_direct_landing_names_its_branches_and_merges_once(self) -> None:
        for forge in ("github", "gitlab"):
            for base, stacked in (("main", False), ("feat/parent", True)):
                with self.subTest(forge=forge, base=base), _landing(forge) as fx:
                    args = {**fx.args, "allow_stacked_merge": stacked}
                    message = fx.approve(args, base=base)
                    for term in (f"onto branch {base} at head {SHA}", f"from {fx.repo} branch feat/a", f"target upstream: {fx.repo}"):
                        self.assertIn(term, message)
                    res, merges = fx.land(args, base=base)
                    self.assertEqual((res["ok"], res["merged"], res["base_branch"], merges), (True, True, base, 1), res)
                    self.assertEqual(fx.land(args, base=base)[1], 0, "one-shot")

    def test_a_gitlab_landing_names_and_binds_the_source_repository_its_forge_attests(self) -> None:
        for cross, attested, named in ((True, "me/team/sample", "me/team/sample"), (False, "grp/sample", "grp/sample"),
                                       (False, None, "grp/sample"), (True, None, "an unidentified repository")):
            with self.subTest(cross=cross, attested=attested), _landing("gitlab") as fx:
                fx.source = {"is_cross_repository": cross, "source_repo": attested}
                self.assertIn(f"from {named} branch feat/a", fx.approve(fx.args))
                self.assertIn(("source_repo", named), fx.gate._AUTHORIZED_ESCALATIONS[0][0])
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
                    if policy == "ask":
                        self.assertIn("to remote origin (acme/app)", fx.approve(PUBLISH, args))
                    fx.handlers[PUBLISH](args)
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
                        self.assertIn(f"to remote origin (local path {path})", fx.approve(PUBLISH, DIRECT))
                    self.assertEqual((fx.run(PUBLISH, DIRECT), len(fx.calls)), ({"ok": True}, 1))

    def test_an_auto_landing_may_still_omit_the_head_it_pins(self) -> None:
        with _landing("github") as fx:
            fx.update(merge_policy="auto")
            res, merges = fx.land({"repo": fx.repo, "change_id": 21})
            self.assertEqual((res["merged"], merges), (True, 1), res)

    def test_the_merge_gate_reports_the_governing_restriction_and_never_authorizes_landing(self) -> None:
        with _delivery(merge_policy="auto") as fx:
            fx.gate._AUTHORIZED_ESCALATIONS.append(("sentinel", 1e12))
            ready = {"ok": True, "ready_to_merge": True}
            with mock.patch("factonio.repos.inspect_change_gate", return_value=dict(ready)) as gate, \
                    mock.patch("factonio.repos.inspect_bound", return_value=dict(ready)) as fork:
                direct = ask_suite._tool(GATE)(fx.args({"repo": "acme/app", "change_id": 9, "workstream": FREE}))
                bound = {t: ask_suite._tool(GATE)(fx.args({"repo": "acme/app", "change_id": 7, "workstream": WS,
                                                           "target": t})) for t in ("integration", "upstream")}
            self.assertEqual((gate.call_count, fork.call_count), (1, 1))
            self.assertEqual((direct["ready_to_merge"], direct["merge_restriction"]), (True, {
                "target": "upstream", "target_repo": "acme/app", "policy_field": "merge_policy", "policy": "auto",
                "approval_required": False, "authorized": False}))
            self.assertEqual(bound["integration"]["merge_restriction"], {
                "target": "integration", "target_repo": "me/app", "policy_field": "integration_merge_policy",
                "policy": "ask", "approval_required": True, "authorized": False})
            self.assertEqual([(r["ok"], r.get("refused"), r["ready_to_merge"]) for r in bound.values()],
                             [(True, None, True), (False, True, False)], "the combined release cannot be read yet")
            self.assertEqual((fx.gate._PENDING_ESCALATIONS, fx.gate._AUTHORIZED_ESCALATIONS),
                             ({}, [("sentinel", 1e12)]))
            self.assertFalse(fx.run(LAND, LAND_UNIT)["ok"], "reading the gate is not consent")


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
            return subprocess.CompletedProcess(args, 0, f"{sha}\trefs/heads/main\n" if args[0] == "ls-remote" else "", "")

        with mock.patch("factonio.repos._run_git", run), \
                mock.patch("factonio.repos._run_gh", PublishGh(head=sha, create_rc=1)):
            yield fx, {**DIRECT, "repo": fx.fork.slug, "expected_head_sha": sha}, pushes


class _Landing:
    """Change 21 of a Repository without a checkout, landed for real through a fake ``gh`` or GitLab adapter."""

    def __init__(self, forge: str, repo: str) -> None:
        from factonio.entrypoints import agent_tools

        self.forge, self.repo, self.gate = forge, repo, agent_tools
        self.source: dict[str, Any] = {"is_cross_repository": False}  # what GitLab attests of the MR's source project
        self.args = {"repo": repo, "change_id": 21, "expected_head_sha": SHA}

    def update(self, **fields: Any) -> None:
        from factonio.repos import update_repo

        update_repo(self.repo, **fields)

    @contextlib.contextmanager
    def live(self, source: str, base: str, default: str, merged_base: Optional[str] = None) -> Iterator[Any]:
        """The Change as its forge reports it, merged onto ``merged_base`` (default: ``base``); yields a callable
        counting the merges sent."""
        from factonio.adapters.forges.gitlab import GitLabForgeAdapter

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
        with self.live(source, base, default), mock.patch.multiple(
                self.gate, _approvals_off=lambda: False, _yolo_active=lambda: False, _interactive_human=lambda: True):
            return self.gate.make_pre_tool_call_hook(None)(tool_name=LAND, args=args)

    def approve(self, args: dict[str, Any], **live: str) -> str:
        out = self.ask(args, **live)
        assert out["action"] == "approve", out
        self.gate.post_approval_response(pattern_key=f"plugin_rule:{out['rule_key']}", choice="once")
        return str(out["message"])

    def land(self, args: dict[str, Any], source: str = "feat/a", base: str = "main", default: str = "main",
             merged_base: Optional[str] = None) -> tuple[dict[str, Any], int]:
        with self.live(source, base, default, merged_base) as merges:
            return ask_suite._tool(LAND)(args), merges()


@contextlib.contextmanager
def _landing(forge: str) -> Iterator[_Landing]:
    from factonio.entrypoints import agent_tools

    spec = "acme/sample" if forge == "github" else "https://gitlab.com/grp/sample"
    with isolated_hermes_home(stores=True) as home, ask_suite._no_worker_env(), \
            mock.patch.object(agent_tools, "_PENDING_ESCALATIONS", {}), \
            mock.patch.object(agent_tools, "_AUTHORIZED_ESCALATIONS", []):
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

    def test_a_start_record_with_unreadable_evidence_is_never_unbound(self) -> None:
        from factonio.repos.pause_gate import workstream_binding

        for raw in ("{broken", "", "null", "[]", '"integ"'):
            with self.subTest(raw=raw), _delivery(publish_policy="auto") as fx:
                self.assertEqual([workstream_binding(ws).state for ws in (WS, FREE)], ["bound", "unbound"])
                with contextlib.closing(sqlite3.connect(fx.fork.home / "plugin-data/factonio/trail.db")) as conn, conn:
                    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' "
                                                "AND tbl_name = 'decisions'").fetchall():
                        conn.execute(f'DROP TRIGGER "{name}"')
                    conn.execute("UPDATE decisions SET evidence_json = ? WHERE id = ?", (raw, fx.revision))
                self.assertEqual([workstream_binding(ws).state for ws in (WS, FREE)], ["unknown", "unbound"])
                call = fx.args({**DIRECT, "workstream": WS})
                self.assertIn("state_unknown", (fx.ask(PUBLISH, call) or {})["message"])
                res = fx.handlers[PUBLISH](call)
                self.assertEqual((res["ok"], res["refused"], res["pushed"], res["blocked_by"]),
                                 (False, True, False, "state_unknown"), res)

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
                fx.approve(fx.args)
                res, merges = fx.land(fx.args, merged_base="release")
                self.assertEqual((res["ok"], res["merged"], res["merged_base_branch"], merges),
                                 (False, True, "release", 1), res)
                self.assertIn("merged onto 'release', not the approved base 'main'", res["error"])
                self.assertEqual([r["result"] for r in ask_suite._merge_rows()], ["merged"])
                fx.update(merge_policy="auto")
                self.assertTrue(fx.land(fx.args, merged_base="release")[0]["ok"], "an unpinned landing has no approved base")

    def test_a_publish_approval_dies_when_its_remote_is_repointed(self) -> None:
        fork = "https://github.com/me/app.git"
        with _publishing("ask") as (fx, args, pushes):
            fx.approve(PUBLISH, args)
            fx.fork.git("remote", "set-url", "origin", fork)
            self.assertFalse(fx.handlers[PUBLISH](args)["ok"])
            fx.fork.git("remote", "set-url", "origin", str(fx.fork.home / "mirror.git"))  # allowed, but not approved
            self.assertIn("one-shot", fx.handlers[PUBLISH](args)["error"])
            self.assertEqual(pushes, [])
            fx.fork.git("remote", "set-url", "origin", "https://github.com/acme/app.git")
            consume = fx.gate.consume_authorized_escalation

            def consume_then_repoint(key: Any) -> bool:
                ok = consume(key)
                fx.fork.git("remote", "set-url", "origin", str(fx.fork.home / "mirror.git"))
                return bool(ok)

            with mock.patch.object(fx.gate, "consume_authorized_escalation", consume_then_repoint):
                self.assertIn("push destination changed", fx.handlers[PUBLISH](args)["error"])
            self.assertEqual(pushes, [])

    def test_a_landing_approval_is_refused_once_a_live_branch_differs(self) -> None:
        for forge in ("github", "gitlab"):
            for stacked, approved, live, default in (
                (True, {"base": "release"}, {"base": "main"}, None), (True, {}, {"base": "release"}, None),
                (False, {}, {"base": "release", "default": "release"}, "release"), (False, {}, {"source": "feat/b"}, None),
            ):
                with self.subTest(forge=forge, stacked=stacked, live=live), _landing(forge) as fx:
                    args = {**fx.args, "allow_stacked_merge": stacked}
                    fx.approve(args, **approved)
                    if default is not None:
                        fx.update(default_branch=default)
                    res, merges = fx.land(args, **live)
                    self.assertEqual((res["ok"], res["merged"], res["refused"], merges), (False, False, True, 0), res)
                    self.assertIn("request a new approval", res["error"])
                    self.assertEqual(fx.land(args, **approved)[1], 0, "the refused landing spent its approval")

    def test_a_landing_whose_branches_cannot_be_read_is_never_asked(self) -> None:
        for forge in ("github", "gitlab"):
            for live in ({"base": ""}, {"source": "two\nlines"}):
                with self.subTest(forge=forge, live=live), _landing(forge) as fx:
                    out = fx.ask(fx.args, **live)
                    self.assertEqual(out["action"], "block")
                    self.assertIn("branches cannot be read", out["message"])
                    self.assertEqual(fx.gate._PENDING_ESCALATIONS, {})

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
                           {"draft": True}, {"workstream": FREE}, RELEASE),
                 LAND: ({"change_id": 8}, {"expected_head_sha": OTHER}, {"method": "rebase"}, {"delete_branch": False},
                        {"allow_patch_continuity": True}, {"fetch": True}, {"workstream": FREE}, LAND_RELEASE)}
        with _delivery() as fx:
            for tool, args in ((PUBLISH, UNIT), (LAND, LAND_UNIT)):
                fx.approve(tool, args)
                for swap in swaps[tool]:
                    with self.subTest(tool=tool, swap=swap):
                        self._refused(fx, tool, {**args, **swap})
                self.assertEqual(fx.run(tool, args), {"ok": True}, "the refusals left the approval alone")
                fx.calls.clear()
                self._refused(fx, tool, args, "one-shot")

    def test_an_approval_dies_with_the_binding_policy_or_fork_it_named(self) -> None:
        def rebind_same_branch(fx: _Delivery) -> None:
            fx.bind(None)
            fx.bind("integ")

        def move_fork(fx: _Delivery) -> None:
            fx.fork.git("remote", "set-url", "fork", "https://github.com/me/other.git")
            fx.fork.update(integration_remote="fork", integration_repo="me/other")

        for change in (rebind_same_branch, move_fork, lambda fx: fx.bind("integ2"), lambda fx: fx.bind(None)):
            with self.subTest(change=change), _delivery() as fx:
                fx.approve(PUBLISH, UNIT)
                change(fx)
                self._refused(fx, PUBLISH, UNIT)
        with _delivery() as fx:
            fx.fork.update(integration_publish_policy="auto")
            self.assertIsNone(fx.ask(PUBLISH, UNIT))
            fx.fork.update(integration_publish_policy="ask")
            self._refused(fx, PUBLISH, UNIT, "integration_publish_policy is ask")

    def test_what_changes_after_clearance_never_reaches_execution(self) -> None:
        with _delivery() as fx:
            fx.approve(PUBLISH, UNIT)
            approved = fx.gate._resolved(PUBLISH, fx.args(UNIT)).decision
            consume = fx.gate.consume_authorized_escalation

            def consume_then_rebind(key: Any) -> bool:
                ok = consume(key)
                fx.bind("integ2")
                return bool(ok)

            with mock.patch.object(fx.gate, "consume_authorized_escalation", consume_then_rebind):
                fx.run(PUBLISH, UNIT)
            self.assertEqual(fx.calls, [("deliver_bound", (approved,), {"card_id": None, "actor": "orchestrator"})])

    def test_auto_never_gives_a_worker_authority(self) -> None:
        with _delivery(publish_policy="auto", merge_policy="auto") as fx:
            fx.fork.update(integration_publish_policy="auto", integration_merge_policy="auto")
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                for tool, args in ((PUBLISH, UNIT), (LAND, LAND_UNIT), (PUBLISH, RELEASE), (PUBLISH, DIRECT)):
                    with self.subTest(tool=tool, target=args.get("target")):
                        self.assertIn("worker", (fx.ask(tool, args) or {})["message"])
                        self._refused(fx, tool, args, "owner-only")

    def test_unattended_yolo_or_unapproved_ask_calls_are_blocked(self) -> None:
        with _delivery() as fx:
            for off, yolo, human in ((True, False, True), (False, True, True), (False, False, False)):
                with self.subTest(off=off, yolo=yolo, human=human), mock.patch.multiple(
                        fx.gate, _approvals_off=lambda off=off: off, _yolo_active=lambda yolo=yolo: yolo,
                        _interactive_human=lambda human=human: human):
                    self.assertEqual(fx.hook(tool_name=PUBLISH, args=fx.args(UNIT))["action"], "block")
            out = fx.ask(PUBLISH, UNIT) or {}
            self._refused(fx, PUBLISH, UNIT)
            fx.gate.post_approval_response(pattern_key=f"plugin_rule:{out['rule_key']}", choice="once",
                                           decided_by="aux_llm")
            self._refused(fx, PUBLISH, UNIT)

    def test_a_paused_bound_workstream_refuses_under_auto_until_resumed(self) -> None:
        from factonio.orchestrator.pause_actions import pause_workstream

        with _delivery() as fx:
            fx.fork.update(integration_publish_policy="auto")
            with _board() as conn:
                _built(conn, "[build] a", ws=WS, repo=fx.upstream, branch="feat/a", head_sha=SHA)
            self.assertIsNone(fx.ask(PUBLISH, UNIT))
            self.assertTrue(pause_workstream(WS)["ok"])
            self.assertIn("is paused", (fx.ask(PUBLISH, UNIT) or {})["message"])
            self._refused(fx, PUBLISH, UNIT, "is paused")

    def test_unknown_configuration_refuses_even_under_auto(self) -> None:
        store = "plugin-data/factonio/repos.json"

        def stored(fx: _Delivery, **fields: Any) -> None:
            path = fx.fork.home / store
            entries = json.loads(path.read_text(encoding="utf-8"))
            entries[fx.fork.slug].update(fields)
            path.write_text(json.dumps(entries), encoding="utf-8")

        breaks = {
            "invalid policy": lambda fx: stored(fx, integration_publish_policy="sometimes"),
            "null policy": lambda fx: stored(fx, integration_publish_policy=None),
            "no fork": lambda fx: stored(fx, integration_repo=None),
            "fork remote now reaches upstream": lambda fx: fx.fork.git("remote", "set-url", "fork",
                                                                       "https://github.com/acme/app.git"),
            "malformed branch": lambda fx: fx.bind("--force"),
            "non-string branch": lambda fx: fx.bind(["integ"]),
            "default branch": lambda fx: fx.bind("main"),
            "unreadable Trail": lambda fx: (fx.fork.home / "plugin-data/factonio/trail.db").write_bytes(b"broken"),
        }
        for name, change in breaks.items():
            with self.subTest(name), _delivery(publish_policy="auto") as fx:
                fx.fork.update(integration_publish_policy="auto")
                change(fx)
                self.assertEqual((fx.ask(PUBLISH, UNIT) or {}).get("action"), "block")
                self._refused(fx, PUBLISH, UNIT, "refused before any write")

    def test_unsupported_combinations_refuse_before_any_write_under_auto(self) -> None:
        omitted = {k: v for k, v in UNIT.items() if k not in ("target", "workstream")}
        cases = (
            (PUBLISH, {**UNIT, "target": "fork"}), (PUBLISH, {**UNIT, "target": None}), (PUBLISH, {**UNIT, "target": 1}),
            (PUBLISH, {**UNIT, "from_integration": True}), (PUBLISH, {**UNIT, "from_integration": "false"}),
            (PUBLISH, {**UNIT, "from_integration": None}), (PUBLISH, {**UNIT, "base_branch": "main"}),
            (PUBLISH, {**UNIT, "remote": "origin"}), (PUBLISH, {**UNIT, "remote": None}),
            (PUBLISH, {**UNIT, "branch": "integ"}), (PUBLISH, {**UNIT, "branch": "main"}),
            (PUBLISH, {**UNIT, "title": "two\nlines"}), (PUBLISH, {**omitted, "workstream": WS}),
            (PUBLISH, {**RELEASE, "from_integration": False}), (PUBLISH, {**RELEASE, "branch": "feat/a"}),
            (PUBLISH, {**DIRECT, "target": "integration"}), (PUBLISH, {**DIRECT, "from_integration": True}),
            (PUBLISH, {**DIRECT, "target": "upstream", "from_integration": True}), (PUBLISH, {**DIRECT, "remote": "fork"}),
            (PUBLISH, {**UNIT, "repo": "nope/missing"}),
            (LAND, {**LAND_UNIT, "allow_stacked_merge": True}), (LAND, {**LAND_UNIT, "change_id": 8}),
            (LAND, {**LAND_UNIT, "target": "Integration"}), (LAND, {**LAND_RELEASE, "from_integration": True}),
            (LAND, {**LAND_DIRECT, "target": "integration"}), (LAND, {**LAND_DIRECT, "workstream": WS}),
        )
        with _delivery(publish_policy="auto", merge_policy="auto") as fx:
            fx.fork.update(integration_publish_policy="auto", integration_merge_policy="auto")
            for tool, args in cases:
                with self.subTest(tool=tool, args=args):
                    self._refused(fx, tool, args)

    def test_naming_another_workstream_or_none_never_hides_a_binding(self) -> None:
        with _delivery(publish_policy="auto") as fx, _board() as conn:
            _built(conn, "[build] a", ws=WS, repo=fx.upstream, branch="feat/a", head_sha=SHA)
            for workstream in ({}, {"workstream": FREE}):
                with self.subTest(workstream=workstream):
                    self._refused(fx, PUBLISH, {**DIRECT, "branch": "feat/a", "workstream": None, **workstream},
                                  f"belongs to Workstream {WS!r}")
            self.assertEqual(fx.run(PUBLISH, DIRECT), {"ok": True}, "unrelated direct work is unaffected")

    def test_a_fork_change_number_never_claims_the_same_upstream_number(self) -> None:
        from factonio.repos.pause_gate import recording_workstreams

        with _delivery() as fx:
            for number, target, repo in ((21, "integration", "me/app"), (22, "upstream", "acme/app")):
                fx.published(target, repo, "integ", "main", number=number)
            self.assertEqual([recording_workstreams("acme/app", n) for n in (21, 22)], [[], [WS]])
            fx.fork.update(merge_policy="auto")
            self.assertEqual(fx.run(LAND, {**LAND_DIRECT, "change_id": 21}), {"ok": True})
            fx.calls.clear()
            self._refused(fx, LAND, {**LAND_DIRECT, "change_id": 22}, f"belongs to Workstream {WS!r}")

    def test_every_direct_write_path_refuses_a_bound_workstream_before_git_or_the_forge(self) -> None:
        from factonio import repos

        fail = mock.Mock(side_effect=AssertionError("no Git or forge call is allowed"))
        with _delivery(publish_policy="auto", merge_policy="auto") as fx, _board() as conn, \
                mock.patch("factonio.repos._run_gh", fail), mock.patch("factonio.repos._run_git", fail):
            _built(conn, "[build] a", ws=WS, repo=fx.upstream, branch="feat/a", head_sha=SHA)
            for workstream in (WS, FREE, None):
                with self.subTest(workstream=workstream):
                    for res in (repos.publish_pr(fx.fork.slug, "feat/a", expected_head_sha=SHA, title="t",
                                                 workstream=workstream),
                                repos.land_change(fx.fork.slug, 7, expected_head_sha=SHA, workstream=workstream),
                                repos.restack_pr(fx.fork.slug, 7, workstream=workstream)):
                        self.assertEqual((res["ok"], res["refused"], res["blocked_by"], res["workstream"]),
                                         (False, True, UNAVAILABLE, WS), res)

    def test_a_consented_bound_delivery_without_an_implementation_is_refused_and_spends_its_approval(self) -> None:
        fail = mock.Mock(side_effect=AssertionError("no Git or forge call is allowed"))
        with _delivery() as fx:
            for tool, args, facts in ((PUBLISH, RELEASE, ["upstream", "acme/app", "main", SHA, fx.revision]),
                                      (LAND, LAND_RELEASE, ["upstream", "acme/app", "main", SHA, fx.revision])):
                with self.subTest(tool=tool):
                    fx.approve(tool, args)
                    with mock.patch("factonio.repos._run_gh", fail), mock.patch("factonio.repos._run_git", fail):
                        res = ask_suite._tool(tool)(fx.args(args))
                    self.assertEqual((res["ok"], res["refused"], res["check"]), (False, True, UNAVAILABLE))
                    self.assertEqual([res[k] for k in ("target", "target_repo", "base_branch", "head_sha", "binding_revision")],
                                     facts)
                    self.assertIn("one-shot", ask_suite._tool(tool)(fx.args(args))["error"])


REG = DeliveryRegistration("acme-app", "acme/app", "github", "github.com", "main", upstream_policy="auto",
                           integration_policy="ask", fork_remote="fork", fork_repo="me/app")
BOUND = DeliveryBinding("bound", WS, "integ", "d_1", "acme-app")
UNIT_REQ = DeliveryRequest("publish", "feat/a", WS, "integration")
PUB = {"binding_revision": "d_1", "base_branch": "integ", "branch": "feat/a"}


class TestTargetConsentGuardCore(unittest.TestCase):
    """`delivery_route` alone: each refusing rule by its ``check``, next to the request it admits."""

    def _check(self, reg: DeliveryRegistration, bind: DeliveryBinding, req: DeliveryRequest) -> str:
        with self.assertRaises(DeliveryRefused) as caught:
            delivery_route(reg, bind, req)
        return caught.exception.check

    def test_the_newest_row_with_the_key_governs_against_the_fork_registered_now(self) -> None:
        fork = {"remote": "fork", "repo": "me/app"}

        def row(name: str, *branch: Any, slug: str = "acme-app", **evidence: Any) -> dict[str, Any]:
            return {"id": name, "repo_slug": slug,
                    "evidence": {**({"integration_branch": branch[0]} if branch else {}), **evidence}}

        def read(*rows: dict[str, Any], fork: Any = fork) -> DeliveryBinding:
            return recorded_binding(WS, rows, fork)

        bound, cleared, plain = row("d_1", "integ", integration_fork=fork), row("d_2", None), row("d_3")
        unread = {"id": "d_4", "repo_slug": "", "evidence": None}
        self.assertEqual(read(bound, plain), DeliveryBinding("bound", WS, "integ", "d_1", "acme-app", None, "d_1", "me/app"))
        self.assertEqual((read(row("d_1", "integ")).state, read(row("d_1", "integ")).fork_repo), ("bound", None))
        self.assertEqual([(b.state, b.branch, b.decision) for b in (
            read(), read(plain), read(bound, cleared, plain), read(cleared, bound), read(unread, bound))], [
            ("unbound", None, None), ("unbound", None, None), ("unbound", None, "d_2"), ("bound", "integ", "d_1"),
            ("bound", "integ", "d_1")])
        for rows, branch, decision, revision, reason in (
            ((bound, unread), None, None, False, "unreadable"), ((row("d_5", "a..b"),), None, "d_5", True, "not a branch name"),
            ((row("d_6", "integ", integration_fork={"repo": "me/old"}),), "integ", "d_6", True, "fork changed"),
        ):
            found = read(*rows)
            self.assertEqual((found.state, found.branch, found.decision, found.revision is not None),
                             ("unknown", branch, decision, revision))
            self.assertIn(reason, str(found.reason))
        self.assertEqual(read(row("d_6", "integ", integration_fork={"repo": "me/old"})).fork_repo, "me/old")
        self.assertEqual(read(row("d_7", "integ", integration_fork=None)).state, "unknown")
        self.assertEqual([read(*rows).fork_repo for rows in ((unread, bound, cleared), (cleared,), (bound, row("d_5", None, integration_fork=None)))],
                         ["me/app", None, "me/app"], "a cleared binding still names the last fork it had")
        revisions = [read().revision, read(fork=None).revision, read(cleared).revision, read(row("d_8", None)).revision,
                     recorded_binding(FREE, (), fork).revision]
        self.assertEqual((len(set(revisions)), {len(str(r)) for r in revisions}), (5, {26}))
        self.assertEqual(read().revision, read(plain).revision)

    def test_a_direct_route_carries_the_revision_of_the_change_that_cleared_the_binding(self) -> None:
        free = DeliveryRequest("publish", "feat/z", FREE)
        for decision, want in ((None, None), ("d_2", "r_1")):
            bind = DeliveryBinding("unbound", FREE, revision="r_1", decision=decision)
            self.assertEqual(delivery_route(REG, bind, free).binding_revision, want)

    def test_a_change_of_any_workstream_a_change_belongs_to_makes_another_revision(self) -> None:
        def cleared(name: str, revision: str, decision: Optional[str] = "d_1") -> DeliveryBinding:
            return DeliveryBinding("unbound", name, revision=revision, decision=decision)

        a, b, plain = cleared("a", "r_1"), cleared("b", "r_2"), cleared("c", "r_3", None)
        bound, lost = DeliveryBinding("bound", "d", "integ", "d_2", decision="d_2"), DeliveryBinding("unknown", "e")
        self.assertEqual((governing([]), governing([plain]), governing([plain, b])), (UNBOUND, UNBOUND, b))
        self.assertEqual((governing([a, bound, b]), governing([a, bound, lost])), (bound, lost))
        self.assertEqual((plain.consent_revision, b.consent_revision, bound.consent_revision), (None, "r_2", "d_2"))
        joint = [governing(found).revision for found in ([a, b], [cleared("a", "r_9"), b], [a, cleared("b", "r_9")])]
        self.assertEqual((len({*joint, "r_1", "r_2"}), {len(str(r)) for r in joint}), (5, {26}))
        self.assertEqual(governing([b, plain, a]), governing([a, b]))

    def test_only_the_card_header_stamps_an_integration_base(self) -> None:
        stamp = integration_stamp("integ", "me/app")
        self.assertEqual(stamped_integration(f"## Factonio Build Card\n{stamp}\n## Unit\nx"), ("integ", "me/app"))
        for body in (None, "", f"## Factonio Build Card\n- a\n\n## Unit\n{stamp}", f"## Factonio Build Card\n> {stamp}"):
            self.assertIsNone(stamped_integration(body))

    def test_each_rule_refuses_on_its_own(self) -> None:
        unit, reg, bind = dataclasses.replace, REG, BOUND
        land = DeliveryRequest("land", 7, WS, "integration", publication=PUB)
        free = DeliveryRequest("publish", "feat/z", FREE)
        self.assertEqual(delivery_route(reg, bind, UNIT_REQ).stage, "unit")
        self.assertEqual(delivery_route(reg, bind, land).source_branch, "feat/a")
        self.assertEqual(delivery_route(reg, UNBOUND, free).stage, "direct")
        for want, args in (
            ("operation", (reg, bind, unit(UNIT_REQ, operation="merge"))),
            ("target", (reg, bind, unit(UNIT_REQ, target="fork"))),
            ("target", (reg, bind, unit(UNIT_REQ, target=None))),
            ("target", (reg, bind, unit(UNIT_REQ, from_integration=1))),
            ("target", (reg, bind, unit(land, target="upstream", from_integration=True))),
            ("target", (reg, bind, unit(UNIT_REQ, target="upstream", change="integ"))),
            ("source", (reg, bind, unit(UNIT_REQ, target="upstream", from_integration=True))),
            ("source", (reg, bind, unit(UNIT_REQ, change="integ"))),
            ("source", (reg, bind, unit(UNIT_REQ, change="main"))),
            ("workstream", (reg, bind, unit(UNIT_REQ, workstream=None))),
            ("binding", (reg, unit(bind, repo_slug="other"), UNIT_REQ)),
            ("binding", (reg, unit(bind, branch="main"), UNIT_REQ)),
            ("binding", (reg, unit(bind, revision=None), UNIT_REQ)),
            ("fork", (unit(reg, forge="local"), bind, UNIT_REQ)),
            ("fork", (unit(reg, fork_error="moved"), bind, UNIT_REQ)),
            ("fork", (unit(reg, fork_repo=None), bind, UNIT_REQ)),
            ("fork", (unit(reg, fork_remote=None), bind, UNIT_REQ)),
            ("stacked", (reg, bind, unit(land, stacked=True))),
            ("base", (reg, bind, unit(UNIT_REQ, base_branch="main"))),
            ("remote", (reg, bind, unit(UNIT_REQ, remote="origin"))),
            ("policy", (unit(reg, integration_policy=None), bind, UNIT_REQ)),
            ("publication", (reg, bind, unit(land, publication=None))),
            ("publication", (reg, bind, unit(land, publication={**PUB, "binding_revision": "d_0"}))),
            ("publication", (reg, bind, unit(land, publication={**PUB, "base_branch": "main"}))),
            ("publication", (reg, bind, unit(land, publication={**PUB, "branch": ""}))),
            ("state_unknown", (reg, DeliveryBinding("unknown"), free)),
            ("state_unknown", (reg, DeliveryBinding("???"), free)),
            ("unbound", (reg, UNBOUND, unit(free, target="integration"))),
            ("unbound", (reg, UNBOUND, unit(free, target="upstream", from_integration=True))),
            ("remote", (reg, UNBOUND, unit(free, remote="fork"))),
            ("remote", (reg, UNBOUND, unit(free, remote="fork", push=("repo", "acme/app")))),
            ("remote", (reg, UNBOUND, unit(free, push=("repo", "me/app")))),
            ("remote", (reg, UNBOUND, unit(free, push=("unknown", "")))),
            ("remote", (reg, UNBOUND, unit(free, push=("unknown", "acme/app")))),
            ("remote", (reg, UNBOUND, unit(free, remote="mirror", push=("path", "/srv/app.git")))),
        ):
            with self.subTest(want=want, args=args[1:]):
                self.assertEqual(self._check(*args), want)

    def test_explicit_values_equal_to_the_route_are_not_conflicts(self) -> None:
        explicit = dataclasses.replace(UNIT_REQ, base_branch="integ", remote="fork")
        self.assertEqual(delivery_route(REG, BOUND, explicit), delivery_route(REG, BOUND, UNIT_REQ))
        direct = DeliveryRequest("publish", "feat/z", FREE)
        self.assertEqual([delivery_route(REG, UNBOUND, dataclasses.replace(direct, base_branch=b)).base_branch
                          for b in (None, "", "dev")], ["main", "", "dev"])
        self.assertEqual([delivery_route(REG, UNBOUND, dataclasses.replace(direct, remote=r)).remote
                          for r in (None, "", "mirror")], ["origin", "", "mirror"])
        self.assertEqual([delivery_route(REG, UNBOUND, dataclasses.replace(direct, push=p)).push_repo for p in (
            None, ("repo", "ACME/app"), ("path", "/srv/app.git"))], [None, "acme/app", "local path /srv/app.git"])
        local = dataclasses.replace(REG, forge="local", fork_remote=None)
        landing = DeliveryRequest("land", "feat/z", FREE)
        self.assertEqual([(r.source_branch, r.base_branch, r.remote) for r in (
            delivery_route(local, UNBOUND, landing), delivery_route(REG, UNBOUND, landing))],
            [("feat/z", "main", None), (None, None, None)])

    def test_a_landing_decision_needs_and_is_identified_by_its_branches(self) -> None:
        publish = DeliveryDecision(delivery_route(REG, UNBOUND, DeliveryRequest("publish", "feat/z")), "feat/z", SHA, ())
        land = DeliveryDecision(delivery_route(REG, UNBOUND, DeliveryRequest("land", 7)), "7", SHA, ())
        pins = {"source_repo": "acme/app", "source_branch": "feat/z", "base_branch": "main"}
        bound = land.landing(**pins)
        self.assertEqual((publish.needs_branches, land.needs_branches, bound.needs_branches), (False, True, False))
        self.assertEqual([land.landing(**{**pins, name: None}).needs_branches for name in ("source_branch", "base_branch")],
                         [True, True])
        for name in pins:
            self.assertNotEqual(bound.consent_key, land.landing(**{**pins, name: "other"}).consent_key)

    def test_each_target_reads_only_its_own_policy(self) -> None:
        inspect = DeliveryRequest("inspect", 7, WS, "integration")
        unit = delivery_route(REG, BOUND, inspect)
        release = delivery_route(REG, BOUND, dataclasses.replace(inspect, target="upstream"))
        self.assertEqual([(r.policy_field, r.policy, r.target_repo, r.source_branch) for r in (unit, release)],
                         [("integration_merge_policy", "ask", "me/app", None), ("merge_policy", "auto", "acme/app", "integ")])
        self.assertEqual([(merge_restriction(r)["approval_required"], merge_restriction(r)["authorized"])
                          for r in (unit, release)], [(True, False), (False, False)])
        self.assertEqual((unit.bound, delivery_route(REG, UNBOUND, DeliveryRequest("land", 7)).bound), (True, False))


if __name__ == "__main__":
    unittest.main()