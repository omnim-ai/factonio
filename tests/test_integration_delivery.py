"""Landing and publishing around a change of a Workstream's integration branch: which proof, which approval and which source
branch still count, up to the forge call itself. ``-k IntegrationWorkflowGuard`` selects them with their siblings."""

from __future__ import annotations

import contextlib
import itertools
import json
import subprocess
import threading
import unittest
from typing import Any, Iterator, Optional
from unittest import mock

from tests import test_merge_method_and_ask_defaults as ask_suite
from tests._repo_fixtures import PublishGh, _commit, _complete, _git, _trail_rows
from tests.test_fork_registration import _client
from tests.test_integration_workflow import SAMPLE, _attach_and_clear, _bind_raw, _flow, _Flow, _round, _run, _unopenable, _verified
from tests.test_target_consent import GITLAB


def _from_live(text: str, live: dict[str, Any]) -> str:
    """What ``gh`` answered, its pull request coming from ``live`` when that is set."""
    if not live or '"headRefName"' not in text:
        return text
    body, source = json.loads(text), live["head_repository"]
    body["data"]["repository"]["pullRequest"].update(
        headRefName=live["head_branch"], isCrossRepository=source != ask_suite.REPO,
        headRepository=source and {"nameWithOwner": source})
    return json.dumps(body)


def _link(fx: _Flow, ws: str, by_hand: bool) -> None:
    """Change 21 of ``feat/a`` belongs to ``ws``: published as it, or, ``by_hand``, opened from the branch its Build made."""
    from factonio.trail import log_decision

    if by_hand:
        fx.finish(fx.build(ws)["task_id"], repo=ask_suite.REPO, branch="feat/a", head_sha=fx.main)
        fx.live = {"head_branch": "feat/a", "head_repository": ask_suite.REPO}
    else:
        log_decision("publish_change", workstream=ws, repo_slug=fx.slug, phase="publish", result="published", evidence={
            "change_id": 21, "branch": "feat/a", "head_sha": fx.main, "repo": ask_suite.REPO, "published": True})


@contextlib.contextmanager
def _prompting() -> Iterator[Any]:
    """An interactive owner under ``ask``: ``approve(tool, args)`` answers the prompt of exactly that call with "once"."""
    from factonio.entrypoints import agent_tools

    def approve(tool: str, args: dict[str, Any]) -> None:
        out = agent_tools.make_pre_tool_call_hook(None)(tool_name=tool, args=args)
        assert out is not None and out["action"] == "approve", out
        agent_tools.post_approval_response(pattern_key=f"plugin_rule:{out['rule_key']}", choice="once")

    with mock.patch.multiple(agent_tools, _AUTHORIZED_ESCALATIONS=[], _PENDING_ESCALATIONS={}, _approvals_off=lambda: False,
                             _yolo_active=lambda: False, _interactive_human=lambda: True):
        yield approve


class TestIntegrationWorkflowGuardDelivery(unittest.TestCase):
    def _land(self, sha: str, *, read: Any = None, **asked: Any) -> dict[str, Any]:
        """`factonio_land_change` of Change 21, live at ``sha``; ``read`` runs while the forge reports it."""

        class Gh(ask_suite.FakeGh):
            def __call__(self, args: list[str], **kw: Any) -> Any:
                out = super().__call__(args, **kw)
                if read is not None and "graphql" in args:
                    read()
                return subprocess.CompletedProcess(out.args, 0, out.stdout.replace(ask_suite.SHA, sha), "")

        gh = Gh()
        with mock.patch("factonio.repos._run_gh", gh):
            res = ask_suite._tool("factonio_land_change")(
                {"repo": ask_suite.REPO, "change_id": 21, "check_trunk_drift": False, **asked})
        merges = [c for c in gh.calls if c[:2] == ["pr", "merge"]]
        self.assertEqual(len(merges), int(res["merged"]), res)
        for call in merges:
            self.assertEqual(call[call.index("--match-head-commit") + 1], sha)
        return res

    def test_a_landing_is_judged_at_the_live_head_with_or_without_a_pin(self) -> None:
        from factonio.trail import log_decision

        for named in (True, False):
            with self.subTest(named=named), _flow(SAMPLE) as fx:
                ws = fx.start("Mine", integration_branch=None)["workstream"]
                fx.finish(fx.build(ws)["task_id"], repo=ask_suite.REPO, branch="feat/a", head_sha=fx.main)
                first, second = (_commit(fx.checkout, {"a.txt": text}, text) for text in ("one", "two"))
                _git(fx.checkout, "branch", "feat/a")
                for sha in (first, second):
                    _round(fx, ws, "feat/a", sha)
                log_decision("publish_change", workstream=ws, repo_slug=fx.slug, phase="publish", result="published", evidence={
                    "change_id": 21, "branch": "feat/a", "head_sha": first, "repo": ask_suite.REPO, "published": True})
                _attach_and_clear(ws)
                asked = {"workstream": ws} if named else {}
                self.assertEqual(self._land(first, **asked).get("check"), "verification_outdated", "no pass since the change")
                _round(fx, ws, "feat/a", first)
                for pin in ({}, {"expected_head_sha": second}, {"expected_head_sha": first, "allow_patch_continuity": True}):
                    res = self._land(second, **asked, **pin)
                    self.assertEqual((res.get("check"), res.get("blocked_by")), ("verification_outdated",) * 2, pin)
                self.assertIn("HEAD mismatch", self._land(second, **asked, expected_head_sha=first)["error"])
                self.assertTrue(self._land(first, **asked)["merged"])
                _round(fx, ws, "feat/a", second)
                self.assertTrue(self._land(second, **asked)["merged"])

    def test_a_change_without_any_proof_needs_a_pass_only_after_a_binding_change(self) -> None:
        with _flow(SAMPLE) as fx:
            ws = fx.start("Mine", integration_branch=None)["workstream"]
            fx.finish(fx.build(ws)["task_id"], repo=ask_suite.REPO, branch="feat/a", pr_number=21, head_sha=fx.main)
            self.assertTrue(self._land(fx.main)["merged"])
            _attach_and_clear(ws)
            self.assertEqual(self._land(fx.main).get("check"), "verification_outdated")

    def test_a_binding_attached_while_the_gate_is_read_stops_the_landing(self) -> None:
        from factonio.repos import land_change, publish_merge

        def attach() -> None:
            self.assertEqual(_run("integration-branch", ws, "--set", "integ")[0], 0)

        with _flow(SAMPLE) as fx:
            ws = fx.start("Mine", integration_branch=None)["workstream"]
            self.assertEqual(self._land(fx.main, read=attach, workstream=ws).get("check"), "integration_unavailable")
        with _flow(GITLAB) as fx:
            ws = fx.start("Mine", integration_branch=None)["workstream"]
            gate = {"ok": True, "forge": "gitlab", "repo": fx.config["upstream"], "change_id": 5, "head_sha": fx.main,
                    "base_branch": "main", "state": "OPEN"}
            with mock.patch.object(publish_merge, "inspect_forge_gate", side_effect=lambda *a, **kw: attach() or dict(gate)), \
                    mock.patch.object(publish_merge, "_land_with_adapter") as land:
                res = land_change(fx.slug, 5, expected_head_sha=fx.main, workstream=ws)
            self.assertEqual((res.get("check"), res["refused"], land.called), ("integration_unavailable", True, False), res)

    def _numbered(self, fx: _Flow, ws: str, sha: str, recorded: bool, at: int, verdict: Optional[str] = "pass") -> list[str]:
        """Check Cards of Change 21 at ``sha`` with ``verdict`` (``None``: pending), made ``at`` seconds from now (Card times are
        whole seconds), named by a round only when ``recorded``."""
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        repo = "grp/sub/app" if fx.config is GITLAB else ask_suite.REPO
        body = f"- Pull Request: `{repo}#21`\n- Expected HEAD SHA: `{sha}`\n"
        with connect_closing() as conn:
            code, behavior = (kb.create_task(conn, title=f"[verify:{kind}] {repo}#21", body=body, assignee="factonio",
                                             tenant=ws, skills=[f"factonio:verify-{kind}"]) for kind in ("code", "behavior"))
            conn.execute("UPDATE tasks SET created_at = created_at + ? WHERE id IN (?, ?)",
                         (at, code, behavior))
            conn.commit()
        for card in (code, behavior) if verdict is not None else ():
            _complete(card, verdict, head_sha=sha)
        if recorded:
            _verified(fx, ws, pr_number=21, head_sha=sha, rigor="standard", verify_code_task_id=code,
                      verify_behavior_task_id=behavior)
        return [code, behavior]

    def test_a_rebased_change_needs_its_own_pass_only_after_a_binding_change(self) -> None:
        for recorded in (True, False):
            for changed in (False, True):
                with self.subTest(recorded=recorded, changed=changed), _flow(SAMPLE) as fx:
                    ws = fx.start("Mine", integration_branch=None)["workstream"]
                    fx.finish(fx.build(ws)["task_id"], repo=ask_suite.REPO, branch="feat/a", pr_number=21, head_sha=fx.main)
                    first = _commit(fx.checkout, {"a.txt": "1"}, "one")
                    _git(fx.checkout, "checkout", "-q", "--detach", fx.main)
                    base = _commit(fx.checkout, {"b.txt": "2"}, "base")
                    _git(fx.checkout, "update-ref", "refs/remotes/origin/main", base)
                    _git(fx.checkout, "cherry-pick", first)
                    rebased = _git(fx.checkout, "rev-parse", "HEAD")
                    self._numbered(fx, ws, first, recorded, -10)
                    if changed:
                        _attach_and_clear(ws)
                        self.assertEqual(self._land(first).get("check"), "verification_outdated", "no pass since the change")
                        self._numbered(fx, ws, first, recorded, 10)
                    asked = {"expected_head_sha": first, "allow_patch_continuity": True}
                    res = self._land(rebased, **asked)
                    self.assertEqual((res["merged"], res.get("check")),
                                     (False, "verification_outdated") if changed else (True, None), res)
                    self.assertTrue(self._land(first, **asked)["merged"], "the verified commit itself")
                    if changed:
                        self._numbered(fx, ws, rebased, recorded, 20)
                        self.assertTrue(self._land(rebased, **asked)["merged"])

    @contextlib.contextmanager
    def _landing(self, config: dict[str, str], policy: str = "auto") -> Iterator[tuple[_Flow, str, list[Any], Any]]:
        """``(fx, Workstream, what runs in the merge call, land())`` of an unbound Workstream's Change, ready to land through
        ``gh`` or a Forge Adapter. ``land`` returns the result and how often a merge was sent."""
        from factonio.foundation.ports import LandResult
        from factonio.repos import land_change, publish_merge
        from factonio.verification.land_gate import GateDecision

        with _flow(config, policy) as fx:
            ws, during, sent = fx.start("Mine", integration_branch=None)["workstream"], [], []
            gate = {"ok": True, "forge": "gitlab", "repo": "grp/sub/app", "change_id": 21, "head_sha": fx.main,
                    "base_branch": "main", "state": "OPEN"}

            def merge() -> None:
                sent.append(1)
                for run in during:
                    run()

            class Gh(ask_suite.FakeGh):
                def __call__(self, args: list[str], **kw: Any) -> Any:
                    if args[:2] == ["pr", "merge"]:
                        merge()
                    out = super().__call__(args, **kw)
                    return subprocess.CompletedProcess(out.args, 0, _from_live(out.stdout, fx.live).replace(ask_suite.SHA, fx.main), "")

            class Adapter:
                def land_change(self, req: Any) -> Any:
                    merge()
                    return LandResult(ok=True, change_id=21, method="squash", merged=True)

            def land(**asked: Any) -> tuple[dict[str, Any], int]:
                sent.clear()
                res = land_change(fx.slug, 21, check_trunk_drift=False, delete_branch=False,
                                  **{"expected_head_sha": fx.main, "workstream": ws, **asked})
                return res, len(sent)

            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch("factonio.repos._run_gh", Gh()))
                if config is GITLAB:
                    for name, value in (("inspect_forge_gate", lambda *a, **kw: {**gate, **fx.live}), ("gate_refusal", lambda *a, **kw: None),
                                        ("land_authorization", lambda **kw: GateDecision(True, "ok", "")),
                                        ("deferral_gate", lambda facts, gate, *a, **kw: (gate, None)),
                                        ("forge_gate_facts", lambda *a, **kw: {}), ("repo_forge", lambda entry: Adapter())):
                        stack.enter_context(mock.patch.object(publish_merge, name, value))
                yield fx, ws, during, land

    def test_a_binding_attached_right_before_the_merge_stops_the_landing(self) -> None:
        from factonio.repos import publish_merge

        for config in (SAMPLE, GITLAB):
            with self.subTest(upstream=config["upstream"]), self._landing(config) as (_, ws, _, land):
                last = publish_merge.land_store_refusal

                def attach(*args: Any, ws: str = ws, last: Any = last) -> Any:  # after every other check of the landing
                    self.assertEqual(_run("integration-branch", ws, "--set", "integ")[0], 0)
                    return last(*args)

                with mock.patch.object(publish_merge, "land_store_refusal", attach):
                    res, sent = land()
                self.assertEqual((res["ok"], res["merged"], res["refused"], sent), (False, False, True, 0), res)
                self.assertEqual((res["check"], res["blocked_by"]), ("integration_unavailable",) * 2)
                self.assertIn("integration branch 'integ'", res["error"])

    def test_a_newer_round_that_has_not_passed_never_lends_its_age_to_an_earlier_pass(self) -> None:
        from factonio.repos import publish_merge

        for config in (SAMPLE, GITLAB):
            for verdict in (None, "reject"):
                with self.subTest(upstream=config["upstream"], verdict=verdict), self._landing(config) as (fx, ws, _, land):
                    self._numbered(fx, ws, fx.main, True, -10)
                    last, newer = publish_merge.land_store_refusal, list[str]()

                    def rebound(*args: Any, fx: _Flow = fx, ws: str = ws, last: Any = last, newer: list[str] = newer,
                                verdict: Optional[str] = verdict) -> Any:  # after the old round authorized the landing
                        if not newer:
                            _attach_and_clear(ws)
                            newer.extend(self._numbered(fx, ws, fx.main, True, 10, verdict))
                        return last(*args)

                    with mock.patch.object(publish_merge, "land_store_refusal", rebound):
                        res, sent = land()
                    self.assertEqual((res["merged"], res["check"], sent, len(newer)), (False, "verification_outdated", 0, 2), res)
                    self.assertEqual(land()[0]["check"], "verification_outdated", "nor before the gate is read")
                    if verdict is None:
                        for card in newer:
                            _complete(card, "pass", head_sha=fx.main)
                    else:
                        self._numbered(fx, ws, fx.main, True, 20)
                    self.assertEqual((land()[0]["merged"], land(workstream=None)[1]), (True, 1))

    def test_a_round_of_another_unit_never_makes_the_landed_units_proof_fresh(self) -> None:
        """Two Workstreams reviewed Change 21 (#764): only the landed one's own newer round replaces its outdated proof."""
        for config in (SAMPLE, GITLAB):
            with self.subTest(upstream=config["upstream"]), self._landing(config) as (fx, ws, _, land):
                other = fx.start("Other", integration_branch=None)["workstream"]
                old = self._numbered(fx, ws, fx.main, True, -10)
                _attach_and_clear(ws)
                foreign = self._numbered(fx, other, fx.main, True, 10)
                for named in ({}, {"card_id": old[0]}, {"workstream": None, "card_id": old[0]}):
                    res, sent = land(**named)
                    self.assertEqual((res["merged"], res["check"], sent), (False, "verification_outdated", 0), (named, res))
                self.assertEqual(land(workstream=other)[1], 1, "its binding never changed")
                self.assertEqual(land(workstream=None, card_id=foreign[0])[1], 1)
                self._numbered(fx, ws, fx.main, True, 20)
                self.assertEqual((land()[1], land(workstream=None, card_id=old[0])[1]), (1, 1))

    def test_a_pin_in_upper_case_accepts_the_same_fresh_proof(self) -> None:
        for config in (SAMPLE, GITLAB):
            with self.subTest(upstream=config["upstream"]), self._landing(config) as (fx, ws, _, land):
                self._numbered(fx, ws, fx.main, True, -10)
                _attach_and_clear(ws)
                self.assertEqual(land(expected_head_sha=fx.main.upper())[0]["check"], "verification_outdated")
                self._numbered(fx, ws, fx.main, True, 10)
                res, sent = land(expected_head_sha=fx.main.upper())
                self.assertEqual((res["merged"], res["head_sha"], sent), (True, fx.main, 1), res)

    def test_a_change_opened_by_hand_from_bound_work_never_lands_directly(self) -> None:
        from factonio.repos import publish_merge

        for config in (SAMPLE, GITLAB):
            with self.subTest(upstream=config["upstream"]), self._landing(config) as (fx, _, _, land):
                fork, own = config["fork_repo"], "grp/sub/app" if config is GITLAB else ask_suite.REPO
                bound = fx.start("Bound")["workstream"]
                unit = fx.build(bound)["branch_name"]
                for branch, source, stopped in (
                    ("integ", fork, True), ("integ", fork.upper(), True), ("integ", own, True), ("integ", None, True),
                    (unit, fork, True), ("integ", "someone/else", False), ("feat/mine", fork, False), ("feat/mine", own, False),
                ):
                    fx.live = {"head_branch": branch, "head_repository": source}
                    for named in ({}, {"workstream": None}):
                        with self.subTest(branch=branch, source=source, named=named):
                            res, sent = land(**named)
                            self.assertEqual((res["merged"], sent), (not stopped, int(not stopped)), res)
                            if stopped:
                                self.assertEqual((res["check"], res["blocked_by"]), ("integration_unavailable",) * 2)
                self.assertEqual(_run("integration-branch", bound, "--clear")[0], 0)
                fx.config = {**config, "upstream": own}
                _round(fx, bound, "integ", fx.main)  # nothing but the attach below stops it
                fx.live, last = {"head_branch": "integ", "head_repository": fork}, publish_merge.land_store_refusal

                def attach(*args: Any, bound: str = bound, last: Any = last) -> Any:
                    self.assertEqual(_run("integration-branch", bound, "--set", "integ")[0], 0)
                    return last(*args)

                with mock.patch.object(publish_merge, "land_store_refusal", attach):
                    res, sent = land()
                self.assertEqual((res["merged"], res["check"], sent), (False, "integration_unavailable", 0), res)

    def test_a_change_opened_by_hand_from_cleared_work_needs_a_pass_since(self) -> None:
        """Nothing but its live source branch links Change 21 to the Workstream that built, or only verified, that branch."""
        for config in (SAMPLE, GITLAB):
            for built in (True, False):
                with self.subTest(upstream=config["upstream"], built=built), self._landing(config) as (fx, _, _, land):
                    fork, own = config["fork_repo"], "grp/sub/app" if config is GITLAB else ask_suite.REPO
                    owner = fx.start("Owner", integration_branch=None)["workstream"]
                    _git(fx.checkout, "branch", "feat/source")
                    if built:
                        fx.finish(fx.build(owner)["task_id"], repo=own, branch="feat/source", head_sha=fx.main)
                    fx.config = {**config, "upstream": own}
                    _round(fx, owner, "feat/source", fx.main)
                    fx.live = {"head_branch": "feat/source", "head_repository": own}
                    self.assertTrue(land(workstream=None)[0]["merged"], "its binding never changed")
                    _attach_and_clear(owner)
                    for source, named, stale in ((own, None, True), (fork.upper(), None, True), (None, None, True),
                                                 (own, owner, True), ("someone/else", None, False)):
                        with self.subTest(source=source, named=named):
                            fx.live["head_repository"] = source
                            res, sent = land(workstream=named)
                            self.assertEqual((res["merged"], res.get("check"), sent),
                                             (False, "verification_outdated", 0) if stale else (True, None, 1), res)
                    fx.live = {"head_branch": "feat/unrelated", "head_repository": own}
                    self.assertEqual(land(workstream=None)[1], 1)
                    fx.live = {"head_branch": "feat/source", "head_repository": own}
                    newer = _round(fx, owner, "feat/source", fx.main, None)
                    self.assertEqual(land(workstream=None)[0]["check"], "verification_outdated", "still pending")
                    for card in newer:
                        _complete(card, "pass", head_sha=fx.main)
                    self.assertEqual((land(workstream=None)[1], land(workstream=owner)[1]), (1, 1))

    def test_a_change_from_a_former_integration_branch_still_belongs_to_its_workstream(self) -> None:
        """Only the binding ever linked Change 21, opened by hand from ``integ``, to its Workstream: no Build, Verify or publish
        record names that branch."""
        for config in (SAMPLE, GITLAB):
            for change, check in (("--clear", "verification_outdated"), ("--set other", "integration_unavailable")):
                with self.subTest(upstream=config["upstream"], change=change), self._landing(config) as (fx, another, _, land):
                    fork, own = config["fork_repo"], "grp/sub/app" if config is GITLAB else ask_suite.REPO
                    owner = fx.start("Owner")["workstream"]

                    def landed(source: Optional[str] = fork, branch: str = "integ", fx: _Flow = fx, land: Any = land,
                               named: tuple[Any, ...] = (None, another, owner)) -> list[Any]:
                        fx.live = {"head_branch": branch, "head_repository": source}
                        return [(res.get("check"), sent) for res, sent in (land(workstream=name) for name in named)]

                    self.assertEqual(landed(), [("integration_unavailable", 0)] * 3)
                    self.assertEqual(_run("integration-branch", owner, *change.split())[0], 0)
                    for source in (fork, fork.upper(), own, None):
                        self.assertEqual(landed(source), [(check, 0)] * 3, source)
                    self.assertEqual(landed("someone/else", named=(None, another)), [(None, 1)] * 2)
                    self.assertEqual(landed(branch="feat/unrelated", named=(None, another)), [(None, 1)] * 2)
                    fx.config = {**config, "upstream": own}
                    _round(fx, owner, "integ", fx.main)
                    self.assertEqual(landed(), [(None, 1) if change == "--clear" else (check, 0)] * 3)

    def test_a_former_integration_branch_is_known_in_the_fork_it_was_recorded_with(self) -> None:
        from factonio.repos import update_repo

        with self._landing(SAMPLE) as (fx, _, _, land):
            owner = fx.start("Owner")["workstream"]
            _git(fx.checkout, "remote", "add", "second", "https://github.com/me/second.git")
            update_repo(fx.slug, actor="cli", integration_remote="second", integration_repo="me/second")
            fx.bares["second"] = fx.bares["fork"]
            fx.expected = fx.remotes()
            with mock.patch.dict(fx.config, fork_repo="me/second"):
                self.assertEqual(_run("integration-branch", owner, "--set", "other")[0], 0)
                self.assertEqual(_run("integration-branch", owner, "--clear")[0], 0)
            for source, check in (("me/sample", "verification_outdated"), ("someone/else", None)):
                fx.live = {"head_branch": "integ", "head_repository": source}
                self.assertEqual(land(workstream=None)[0].get("check"), check, source)

    def test_a_binding_of_another_board_counts_only_while_it_names_the_branch(self) -> None:
        with self._landing(SAMPLE) as (fx, _, _, land):
            owner = fx.start("Owner", integration_branch=None)["workstream"]
            self.assertEqual(_run("integration-branch", owner, "--set", "other")[0], 0)
            fx.live = {"head_branch": "integ", "head_repository": SAMPLE["fork_repo"]}
            for board, cleared in (("/elsewhere/kanban.db", None), (None, "verification_outdated")):
                for branch, check in (("integ", "integration_unavailable"), (None, cleared)):
                    _bind_raw(fx, owner, json.dumps({"integration_branch": branch, "board": board}))
                    self.assertEqual(land(workstream=None)[0].get("check"), check, (board, branch))

    def test_one_decision_reads_each_owner_of_a_former_integration_branch_once(self) -> None:
        from factonio.repos import pause_gate

        with _flow(SAMPLE) as fx:
            owner = fx.start("Owner")["workstream"]
            fx.finish(fx.build(owner)["task_id"], repo=ask_suite.REPO, branch="feat/a", pr_number=21, head_sha=fx.main)
            self.assertEqual(_run("integration-branch", owner, "--clear")[0], 0)
            landed = (21, pause_gate.ChangeSource("integ", SAMPLE["fork_repo"]))
            for asked, governed in ((landed, owner), (("integ",), owner), (("feat/unrelated",), None)):
                with mock.patch.object(pause_gate, "workstream_binding", wraps=pause_gate.workstream_binding) as read:
                    bind = pause_gate.governing_binding(None, ask_suite.REPO, *asked)
                self.assertEqual((bind.workstream, read.call_count), (governed, int(governed is not None)), asked)

    def test_a_paused_owner_known_only_from_the_live_source_stops_the_landing(self) -> None:
        from factonio.orchestrator.pause_actions import pause_workstream
        from factonio.repos import publish_merge

        for config, link in itertools.product((SAMPLE, GITLAB), ("binding", "build", "verification")):
            with self.subTest(upstream=config["upstream"], link=link), self._landing(config) as (fx, another, _, land):
                fork, own = config["fork_repo"], "grp/sub/app" if config is GITLAB else ask_suite.REPO
                branch = "integ" if link == "binding" else "feat/source"
                owner = fx.start("Owner", **({} if link == "binding" else {"integration_branch": None}))["workstream"]
                if link == "binding":
                    self.assertEqual(_run("integration-branch", owner, "--clear")[0], 0)
                elif link == "build":
                    fx.finish(fx.build(owner)["task_id"], repo=own, branch=branch, head_sha=fx.main)
                fx.config = {**config, "upstream": own}
                _round(fx, another if link == "build" else owner, branch, fx.main)

                def landed(named: tuple[Any, ...], source: str = fork, fx: _Flow = fx, branch: str = branch,
                           land: Any = land) -> list[Any]:
                    fx.live = {"head_branch": branch, "head_repository": source}
                    return [(res.get("check"), sent) for res, sent in (land(workstream=name) for name in named)]

                self.assertEqual(landed((owner, None, another)), [(None, 1)] * 3)
                last = publish_merge.land_store_refusal

                def pause(*args: Any, owner: str = owner, last: Any = last) -> Any:  # after every other check of the landing
                    self.assertTrue(pause_workstream(owner, actor="cli")["paused"])
                    return last(*args)

                with mock.patch.object(publish_merge, "land_store_refusal", pause):
                    self.assertEqual(landed((None,)), [("workstream_paused", 0)], "paused right before the merge")
                self.assertEqual(landed((owner, None, another)), [("workstream_paused", 0)] * 3)
                if link == "binding":
                    self.assertEqual(landed((None, another), "someone/else"), [(None, 1)] * 2)

    def test_publishing_a_former_integration_branch_still_delivers_its_owners_work(self) -> None:
        """``release``, never bound, verified ``integ`` and publishes it: the binding history alone links it to ``owner``."""
        from factonio.orchestrator.pause_actions import pause_workstream
        from factonio.repos import publish_pr

        for named, change in itertools.product((True, False), ("--clear", "--set other")):
            with self.subTest(named=named, change=change), self._consenting(True) as (fx, release, approve, call, _):
                asked = {"branch": "integ", "title": "Release", **({"workstream": release} if named else {})}
                owner = fx.start("Owner")["workstream"]
                _round(fx, release, "integ", fx.main)
                self.assertEqual(_run("integration-branch", owner, *change.split())[0], 0)
                if change == "--set other":
                    _round(fx, release, "integ", fx.main)
                    res, sent = call("publish", **asked)
                    self.assertEqual((res["ok"], sent), (False, []), res)
                    self.assertIn(f"belongs to Workstream {owner!r}", res["error"])
                    res = publish_pr(ask_suite.REPO, "integ", expected_head_sha=fx.main, title="Release",
                                     workstream=release if named else None)
                    self.assertEqual((res["pushed"], res["blocked_by"]), (False, "integration_unavailable"), res)
                else:
                    approve("publish", **asked)
                    res, sent = call("publish", **asked)
                    self.assertEqual((res["ok"], sent, res["check"]), (False, [], "verification_outdated"), res)
                    approve("publish", **asked)
                    _attach_and_clear(owner)
                    _round(fx, release, "integ", fx.main)
                    res, sent = call("publish", **asked)
                    self.assertEqual((res["ok"], sent), (False, []), "fresh proof is no consent")
                    self.assertIn("no matching human approval", res["error"])
                    approve("publish", **asked)
                    self.assertEqual(call("publish", **asked)[1], ["push", "create"])
                    self.assertEqual(call("publish", **asked)[1], [], "one approval, one delivery")
                    approve("publish", **asked)
                    self.assertTrue(pause_workstream(owner, actor="cli")["paused"])
                    res, sent = call("publish", **asked)
                    self.assertEqual((res["ok"], sent, res["check"], res["workstream"]), (False, [], "workstream_paused", owner), res)
                approve("publish")
                self.assertEqual(call("publish")[1], ["push", "create"], "an unrelated branch")

    def test_an_approval_of_a_former_integration_branch_never_survives_a_binding_change(self) -> None:
        from types import SimpleNamespace

        from factonio.repos import delivery_target

        for config in (SAMPLE, GITLAB):
            with self.subTest(upstream=config["upstream"]), self._landing(config, "ask") as (fx, _, sent, _), \
                    _prompting() as approve:
                own, merges = "grp/sub/app" if config is GITLAB else ask_suite.REPO, list[int]()
                sent.append(lambda merges=merges: merges.append(1))
                owner = fx.start("Owner")["workstream"]
                fx.live = {"head_branch": "integ", "head_repository": config["fork_repo"]}
                fx.config = {**config, "upstream": own}
                state = SimpleNamespace(head_branch="integ", base_branch="main", source_repo=config["fork_repo"],
                                        is_cross_repository=True)
                call = ("factonio_land_change", {"repo": own, "change_id": 21, "expected_head_sha": fx.main,
                                                 "delete_branch": False, "check_trunk_drift": False})

                def land(call: Any = call, merges: list[int] = merges) -> tuple[bool, int, str]:
                    merges.clear()
                    res = ask_suite._tool(call[0])(call[1])
                    return res["ok"], len(merges), str(res.get("error"))

                with mock.patch.object(delivery_target, "inspect_forge_change", return_value=state):
                    self.assertEqual(_run("integration-branch", owner, "--clear")[0], 0)
                    approve(*call)
                    _attach_and_clear(owner)
                    self.assertEqual(land()[:2], (False, 0), "nothing but the binding links the Change to it")
                    _round(fx, owner, "integ", fx.main)
                    ok, count, error = land()
                    self.assertEqual((ok, count), (False, 0), "fresh proof is no consent")
                    self.assertIn("no matching human approval", error)
                    approve(*call)
                    self.assertEqual(land()[:2], (True, 1))
                    self.assertEqual(land()[:2], (False, 0), "one approval, one landing")

    def test_a_binding_change_waits_for_a_merge_in_flight(self) -> None:
        for config in (SAMPLE, GITLAB):
            with self.subTest(upstream=config["upstream"]), self._landing(config) as (_, ws, during, land):
                from factonio.orchestrator.integration_change import change_integration_branch

                seen: list[int] = []
                owner = threading.Thread(target=change_integration_branch, args=(ws, "integ"), kwargs={"actor": "cli"})

                def attach(owner: threading.Thread = owner, seen: list[int] = seen) -> None:
                    owner.start()
                    owner.join(timeout=1)
                    seen.append(len(_trail_rows("integration_binding")))

                during.append(attach)
                res, sent = land()
                owner.join(timeout=30)
                self.assertEqual((res["merged"], sent, seen, len(_trail_rows("integration_binding"))), (True, 1, [0], 1), res)

    def test_a_landing_that_cannot_hold_the_binding_still_is_refused(self) -> None:
        from factonio.config.config import kanban_spawn_lock, repos_store_lock_path
        from factonio.foundation.store_kanban import resolve_kanban_db_path

        for config in (SAMPLE, GITLAB):
            with self.subTest(upstream=config["upstream"]), self._landing(config) as (_, _, _, land):
                board = resolve_kanban_db_path()
                with kanban_spawn_lock(board):
                    pass
                for lock in (repos_store_lock_path(), board.with_name(f"{board.name}.factonio-spawn.lock")):
                    with _unopenable(lock):
                        res, sent = land()
                    self.assertEqual((res["merged"], res["refused"], res["check"], res["blocked_by"], sent),
                                     (False, True, "state_unknown", "state_unknown", 0), res)
                res, sent = land()
                self.assertEqual((res["merged"], sent), (True, 1), res)

    @contextlib.contextmanager
    def _consenting(self, by_hand: bool = False) -> Iterator[tuple[_Flow, str, Any, Any, list[Any]]]:
        """``(fx, Workstream, approve(tool), call(tool), effects)`` under ``ask``: ``feat/a`` is verified and published as Change
        21, and the tools reach a stand-in forge. ``call`` returns the result and how many pushes, creations and merges it made;
        ``effects`` are functions to run inside the next push. ``by_hand``: only its source branch, which a Build recorded, links
        the Change to the Workstream, and no call names it. Both take other arguments of the tool as keywords."""
        from factonio import repos

        during = list[Any]()
        with _flow(SAMPLE, policy="ask") as fx, _prompting() as prompted:
            sent = fx.sent
            ws = fx.start("Mine", integration_branch=None)["workstream"]
            _git(fx.checkout, "branch", "feat/a")
            _round(fx, ws, "feat/a", fx.main)
            _link(fx, ws, by_hand)
            merging, opening, git = ask_suite.FakeGh(), PublishGh(head=fx.main), repos._run_git

            def gh(args: list[str], **kw: Any) -> Any:
                if args[:2] in (["pr", "create"], ["pr", "merge"]):
                    sent.append(args[1])
                opened = args[:2] == ["pr", "create"] or "headRefOid" in str(args) and args[0] == "pr"
                out = (opening if opened else merging)(args, **kw)
                return subprocess.CompletedProcess(args, 0, _from_live(out.stdout, fx.live).replace(ask_suite.SHA, fx.main), "")

            def run_git(args: list[str], **kw: Any) -> Any:
                if args[0] == "push":
                    sent.append("push")
                    while during:
                        during.pop()()
                    return subprocess.CompletedProcess(args, 0, "", "")
                if args[0] == "ls-remote" and "--" in args and "://" in args[args.index("--") + 1]:
                    return subprocess.CompletedProcess(args, 0, f"{fx.main}\trefs/heads/main\n", "")
                return git(args, **kw)

            asked: dict[str, dict[str, Any]] = {
                "land": {"change_id": 21, "delete_branch": False}, "publish": {"branch": "feat/a", "title": "Add a"}}

            def args(operation: str, **more: Any) -> tuple[str, dict[str, Any]]:
                return f"factonio_{operation}_change", {"repo": ask_suite.REPO, "expected_head_sha": fx.main, **asked[operation],
                                                        **({} if by_hand else {"workstream": ws}), **more}

            def approve(operation: str, **more: Any) -> None:
                prompted(*args(operation, **more))

            def call(operation: str, **more: Any) -> tuple[dict[str, Any], list[str]]:
                sent.clear()
                tool, terms = args(operation, **more)
                return ask_suite._tool(tool)(terms), list(sent)

            with mock.patch("factonio.repos._run_gh", gh), mock.patch("factonio.repos._run_git", run_git):
                yield fx, ws, approve, call, during

    def test_an_unused_approval_never_survives_a_binding_change(self) -> None:
        from factonio.entrypoints import agent_tools

        done = {"land": ["merge"], "publish": ["push", "create"]}
        for operation, by_hand in (("land", False), ("land", True), ("publish", False)):
            effects = done[operation]
            for used in ("before the change", "never changed", "during the change"):
                with self.subTest(operation=operation, by_hand=by_hand, used=used), self._consenting(by_hand) as (fx, ws, approve, call, _):
                    approve(operation)
                    consume = agent_tools.consume_authorized_escalation

                    def change(fx: _Flow = fx, ws: str = ws) -> None:
                        _attach_and_clear(ws)
                        _round(fx, ws, "feat/a", fx.main)  # the same terms again, with fresh proof of the exact head

                    def consume_then_change(key: Any, consume: Any = consume, change: Any = change) -> bool:
                        ok = consume(key)
                        change()
                        return bool(ok)

                    if used == "before the change":
                        change()
                        res, sent = call(operation)
                        self.assertEqual((res["ok"], sent), (False, []), res)
                        self.assertIn("no matching human approval", res["error"])
                    elif used == "during the change":
                        with mock.patch.object(agent_tools, "consume_authorized_escalation", consume_then_change):
                            res, sent = call(operation)
                        self.assertEqual((res["ok"], sent, res["check"]),
                                         (False, [], "merge_policy" if operation == "land" else "publish_policy"), res)
                        self.assertIn("changed after the human approval", res["error"])
                    if used != "never changed":
                        approve(operation)
                    res, sent = call(operation)
                    self.assertEqual((res["ok"], sent), (True, effects), res)
                    self.assertEqual((call(operation)[0]["ok"], call(operation)[1]), (False, []), "one approval, one delivery")

    def test_a_binding_change_waits_for_an_approved_push_in_flight(self) -> None:
        from factonio.orchestrator.integration_change import change_integration_branch

        with self._consenting() as (_, ws, approve, call, during):
            owner, seen = threading.Thread(target=change_integration_branch, args=(ws, "integ"), kwargs={"actor": "cli"}), []

            def attach() -> None:
                owner.start()
                owner.join(timeout=1)
                seen.append(len(_trail_rows("integration_binding")))

            during.append(attach)
            approve("publish")
            res, sent = call("publish")
            owner.join(timeout=30)
            self.assertEqual((res["ok"], sent, seen, len(_trail_rows("integration_binding"))),
                             (True, ["push", "create"], [0], 1), res)

    def _publish(self, fx: _Flow, ws: str, surface: str, agent: Any) -> bool:
        """Whether publishing ``feat/a`` through ``surface`` succeeds; what it sent is in ``fx.sent``."""
        fx.sent.clear()
        if surface == "agent":
            return bool(agent("publish")[0]["ok"])
        if surface == "cli":
            return _run("publish-change", ask_suite.REPO, "feat/a", "--expected-head-sha", fx.main, "--title", "Add a",
                        "--workstream", ws)[0] == 0
        client, auth = _client()
        answer = client.post("/api/plugins/factonio/publish-change", headers=auth, json={
            "confirmed": True, "repo": ask_suite.REPO, "branch": "feat/a", "expected_head_sha": fx.main, "title": "Add a",
            "workstream": ws})
        self.assertIn(answer.status_code, (200, 409), answer.text)
        return bool(answer.status_code == 200)

    def test_every_publish_comes_wholly_before_or_after_an_owner_change(self) -> None:
        """The owner's change is due right before the publish holds the binding (it wins), or once every check of the publish
        has passed (it waits until the Change exists)."""
        from factonio.orchestrator.integration_change import change_integration_branch
        from factonio.repos import delivery_target, publish_change

        for surface, branches in itertools.product(("cli", "dashboard", "agent"), (("integ",), ("integ", None))):
            def change(ws: str, branches: tuple[Optional[str], ...] = branches) -> None:
                for branch in branches:
                    change_integration_branch(ws, branch, actor="cli")

            with self.subTest(surface=surface, branches=branches, first="owner"), \
                    self._consenting() as (fx, ws, approve, call, _):
                held = delivery_target.delivery_held

                def late(refuse: Any, ws: str = ws, held: Any = held, change: Any = change) -> Any:
                    change(ws)
                    return held(refuse)

                approve("publish")
                with mock.patch.object(delivery_target, "delivery_held", late):
                    self.assertEqual((self._publish(fx, ws, surface, call), fx.sent), (False, []))
                self.assertEqual(len(_trail_rows("integration_binding")), len(branches))
                self.assertEqual((self._publish(fx, ws, surface, call), fx.sent), (False, []), "nor later")
            with self.subTest(surface=surface, branches=branches, first="publish"), \
                    self._consenting() as (fx, ws, approve, call, _):
                push, rows = publish_change._publish_push, list[int]()
                owner = threading.Thread(target=change, args=(ws,))

                def checked(*args: Any, push: Any = push, owner: threading.Thread = owner, rows: list[int] = rows,
                            **kw: Any) -> Any:
                    owner.start()
                    owner.join(timeout=1)
                    rows.append(len(_trail_rows("integration_binding")))
                    return push(*args, **kw)

                approve("publish")
                with mock.patch.object(publish_change, "_publish_push", checked):
                    done = self._publish(fx, ws, surface, call)
                sent = list(fx.sent)
                owner.join(timeout=30)
                self.assertEqual((done, sent, rows, len(_trail_rows("integration_binding"))),
                                 (True, ["push", "create"], [0], len(branches)))
                self.assertEqual((self._publish(fx, ws, surface, call), fx.sent), (False, []), "the proof is now outdated")

    def test_a_publish_that_cannot_hold_the_binding_still_is_refused(self) -> None:
        from factonio.config.config import kanban_spawn_lock, repos_store_lock_path
        from factonio.foundation.store_kanban import resolve_kanban_db_path

        with self._consenting() as (fx, ws, _, call, _):
            board = resolve_kanban_db_path()
            with kanban_spawn_lock(board):
                pass
            for lock, surface in itertools.product(
                    (repos_store_lock_path(), board.with_name(f"{board.name}.factonio-spawn.lock")), ("cli", "dashboard")):
                with self.subTest(lock=lock.name, surface=surface), _unopenable(lock):
                    self.assertEqual((self._publish(fx, ws, surface, call), fx.sent), (False, []))
            self.assertEqual((self._publish(fx, ws, "cli", call), fx.sent), (True, ["push", "create"]))

    @contextlib.contextmanager
    def _restacking(self, branch: str, **owner: Any) -> Iterator[tuple[_Flow, str, str, Any]]:
        """``(fx, Owner, another Workstream, restack(**arguments))``: Change 21 was opened by hand from ``branch`` of the
        upstream, whose default branch moved since. Pushes reach its bare repository; ``restack`` returns the tool's result
        and whether the branch was rewritten."""
        from factonio.repos.git_ops import run_git_default

        with _flow(SAMPLE) as fx:
            ws, other = fx.start("Owner", **owner)["workstream"], fx.start("Other", integration_branch=None)["workstream"]
            head = [fx.advance("origin", branch, "work", start="origin/main")]
            _git(fx.seed, "checkout", "-q", "main")
            _git(fx.seed, "reset", "-q", "--hard", "origin/main")
            fx.advance("origin", "main", "newbase")
            fx.live = {"head_branch": branch, "head_repository": ask_suite.REPO}

            class Gh(ask_suite.FakeGh):
                def __call__(self, args: list[str], **kw: Any) -> Any:
                    if args[:2] == ["pr", "list"]:
                        return subprocess.CompletedProcess(args, 0, json.dumps([{"number": 21}]), "")
                    out = super().__call__(args, **kw)
                    return subprocess.CompletedProcess(out.args, 0, _from_live(out.stdout, fx.live).replace(ask_suite.SHA, head[0]), "")

            def git(args: list[str], **kw: Any) -> Any:
                if args[0] != "push":
                    return fx.run_git(args, **kw)
                return run_git_default([str(fx.bares["origin"]) if a == "origin" else a for a in args], **kw)

            def restack(**asked: Any) -> tuple[dict[str, Any], bool]:
                res = ask_suite._tool("factonio_restack_change")(
                    {"repo": ask_suite.REPO, **({} if "from_branch" in asked else {"change_id": 21}), **asked})
                now = _git(fx.bares["origin"], "rev-parse", f"refs/heads/{fx.live['head_branch']}")
                moved, head[0], fx.expected = now != head[0], now, fx.remotes()
                return res, moved

            with mock.patch("factonio.repos._run_gh", Gh()), mock.patch("factonio.repos._run_git", git):
                yield fx, ws, other, restack

    def test_restacking_a_change_opened_by_hand_is_judged_by_the_owners_of_its_live_source(self) -> None:
        from factonio.orchestrator.pause_actions import pause_workstream

        for branch in ("integ", "feat/x"):
            with self._restacking(branch) as (fx, owner, other, restack):
                if branch == "feat/x":
                    fx.finish(fx.build(owner)["task_id"], repo=ask_suite.REPO, branch=branch, head_sha=fx.main)
                for state, blocked in (("bound", "integration_unavailable"), ("cleared and paused", None)):
                    if blocked is None:
                        self.assertEqual(_run("integration-branch", owner, "--clear")[0], 0)
                        self.assertTrue(pause_workstream(owner, actor="cli")["paused"])
                    for named in (None, other, owner):
                        with self.subTest(branch=branch, state=state, named=named):
                            asked = {} if named is None else {"workstream": named}
                            res, moved = restack(**asked)
                            self.assertEqual((res["ok"], res["refused"], res["pushed"], moved), (False, True, False, False), res)
                            self.assertEqual((res["workstream"], res.get("blocked_by")), (owner, blocked), res)
                            res, moved = restack(from_branch="feat/parent", new_base="main", **asked)
                            self.assertEqual((res["ok"], moved), (False, False), res)
                if branch == "integ":
                    fx.live["head_repository"] = "someone/else"
                    self.assertTrue(restack()[0]["ok"], "the same name in an unrelated repository")

    def test_an_unrelated_change_still_restacks(self) -> None:
        with self._restacking("feat/unrelated") as (_, _, other, restack):
            res, moved = restack(workstream=other)
            self.assertEqual((res["ok"], res["pushed"], moved), (True, True, True), res)

    def test_an_owner_change_right_before_a_restack_push_stops_it_and_a_later_one_waits(self) -> None:
        from factonio.orchestrator.integration_change import change_integration_branch
        from factonio.orchestrator.pause_actions import pause_workstream
        from factonio.repos import restack as restack_module

        held, publish = restack_module.delivery_held, restack_module._restack_publish
        for change, blocked in (("attach", "integration_unavailable"), ("pause", None)):
            with self.subTest(change=change), self._restacking("feat/x", integration_branch=None) as (fx, owner, _, restack):
                fx.finish(fx.build(owner)["task_id"], repo=ask_suite.REPO, branch="feat/x", head_sha=fx.main)

                def late(refuse: Any, change: str = change, owner: str = owner) -> Any:
                    if change == "attach":
                        change_integration_branch(owner, "integ", actor="cli")
                    else:
                        self.assertTrue(pause_workstream(owner, actor="cli")["paused"])
                    return held(refuse)

                with mock.patch.object(restack_module, "delivery_held", late):
                    res, moved = restack()
                self.assertEqual((res["ok"], res["refused"], res["pushed"], moved), (False, True, False, False), res)
                self.assertEqual((res["workstream"], res.get("blocked_by")), (owner, blocked), res)
        with self._restacking("feat/x", integration_branch=None) as (_, owner, _, restack):
            waiting, rows = threading.Thread(target=change_integration_branch, args=(owner, "integ"), kwargs={"actor": "cli"}), []

            def pushing(*args: Any, **kw: Any) -> Any:
                waiting.start()
                waiting.join(timeout=1)
                rows.append(len(_trail_rows("integration_binding")))
                return publish(*args, **kw)

            with mock.patch.object(restack_module, "_restack_publish", pushing):
                res, moved = restack()
            waiting.join(timeout=30)
            self.assertEqual((res["ok"], moved, rows, len(_trail_rows("integration_binding"))), (True, True, [0], 1), res)


if __name__ == "__main__":
    unittest.main()
