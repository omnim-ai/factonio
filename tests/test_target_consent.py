"""One delivery target per consent: which policy governs a publish or land call, what its prompt names, and that only
the approved terms run. ``-k TargetConsentFlow`` is normal use, ``-k TargetConsentGuard`` refusal and replay.

Bindings are fixture ``start_workstream`` rows (no released command writes one yet) on real checkouts, offline."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import unittest
from typing import Any, Iterator, Optional
from unittest import mock

from tests import test_merge_method_and_ask_defaults as ask_suite
from tests._env import isolated_hermes_home
from tests._repo_fixtures import PublishFixture, PublishGh, _git_env
from tests.test_fork_registration import _Fork
from tests.test_workstream_pause_forge import _built
from tests.test_workstream_pause import _board

from factonio.verification.delivery_target import (
    UNBOUND,
    DeliveryBinding,
    DeliveryRefused,
    DeliveryRegistration,
    DeliveryRequest,
    delivery_route,
    merge_restriction,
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
                                 _interactive_human=lambda: human):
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
                        self.assertEqual(fx.calls.pop(), ("deliver_bound", (approved,), {}))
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
            for policy in ("ask", "auto"):
                fx.fork.update(publish_policy=policy, merge_policy=policy)
                for extra in ({}, {"target": "upstream"}):
                    with self.subTest(policy=policy, extra=extra):
                        stacked = {**DIRECT, **extra, "base_branch": "feat/parent", "remote": "mirror"}
                        landing = {**LAND_DIRECT, **extra, "allow_stacked_merge": True, "delete_branch": False}
                        if policy == "ask":
                            self.assertIn("base_branch feat/parent", fx.approve(PUBLISH, stacked))
                            self.assertIn("a parent branch is allowed", fx.approve(LAND, landing))
                        self.assertEqual((fx.run(PUBLISH, stacked), fx.run(LAND, landing)), ({"ok": True},) * 2)
                        (_, _, land), (_, _, publish) = fx.calls.pop(), fx.calls.pop()
                        self.assertEqual([publish[k] for k in ("base_branch", "remote", "workstream")],
                                         ["feat/parent", "mirror", FREE])
                        self.assertEqual([land[k] for k in ("allow_stacked_merge", "delete_branch", "method")],
                                         [True, False, "squash"])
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

    def test_the_merge_gate_reports_the_governing_restriction_and_never_authorizes_landing(self) -> None:
        with _delivery(merge_policy="auto") as fx:
            fx.gate._AUTHORIZED_ESCALATIONS.append(("sentinel", 1e12))
            with mock.patch("factonio.repos.inspect_change_gate", return_value={"ok": True, "ready_to_merge": True}) as gate:
                direct = ask_suite._tool(GATE)(fx.args({"repo": "acme/app", "change_id": 9, "workstream": FREE}))
                bound = {t: ask_suite._tool(GATE)(fx.args({"repo": "acme/app", "change_id": 7, "workstream": WS,
                                                           "target": t})) for t in ("integration", "upstream")}
            self.assertEqual(gate.call_count, 1)
            self.assertEqual((direct["ready_to_merge"], direct["merge_restriction"]), (True, {
                "target": "upstream", "target_repo": "acme/app", "policy_field": "merge_policy", "policy": "auto",
                "approval_required": False, "authorized": False}))
            self.assertEqual(bound["integration"]["merge_restriction"], {
                "target": "integration", "target_repo": "me/app", "policy_field": "integration_merge_policy",
                "policy": "ask", "approval_required": True, "authorized": False})
            self.assertEqual([(r["ok"], r["refused"], r["ready_to_merge"]) for r in bound.values()],
                             [(False, True, False)] * 2)
            self.assertEqual((fx.gate._PENDING_ESCALATIONS, fx.gate._AUTHORIZED_ESCALATIONS),
                             ({}, [("sentinel", 1e12)]))
            self.assertFalse(fx.run(LAND, LAND_UNIT)["ok"], "reading the gate is not consent")


class TestTargetConsentGuard(unittest.TestCase):
    def _refused(self, fx: _Delivery, tool: str, args: dict[str, Any], why: str = "refused") -> None:
        res = fx.run(tool, args)
        self.assertEqual((res["ok"], fx.calls), (False, []), res)
        self.assertIn(why, res["error"])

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
            self.assertEqual(fx.calls, [("deliver_bound", (approved,), {})])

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

    def test_a_consented_bound_delivery_is_refused_at_dispatch_and_spends_its_approval(self) -> None:
        fail = mock.Mock(side_effect=AssertionError("no Git or forge call is allowed"))
        with _delivery() as fx:
            fx.approve(PUBLISH, UNIT)
            with mock.patch("factonio.repos._run_gh", fail), mock.patch("factonio.repos._run_git", fail):
                res = ask_suite._tool(PUBLISH)(fx.args(UNIT))
            self.assertEqual((res["ok"], res["refused"], res["check"]), (False, True, UNAVAILABLE))
            self.assertEqual([res[k] for k in ("target", "target_repo", "base_branch", "head_sha", "binding_revision")],
                             ["integration", "me/app", "integ", SHA, fx.revision])
            self.assertIn("one-shot", ask_suite._tool(PUBLISH)(fx.args(UNIT))["error"])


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
        local = dataclasses.replace(REG, forge="local", fork_remote=None)
        landing = DeliveryRequest("land", "feat/z", FREE)
        self.assertEqual([(r.source_branch, r.base_branch, r.remote) for r in (
            delivery_route(local, UNBOUND, landing), delivery_route(REG, UNBOUND, landing))],
            [("feat/z", "main", None), (None, None, None)])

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
