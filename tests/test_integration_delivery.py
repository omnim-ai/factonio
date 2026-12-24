"""Landing and publishing around a change of a Workstream's integration branch: which proof, which approval and which source
branch still count, up to the forge call itself. ``-k IntegrationWorkflowGuard`` selects them with their siblings."""

from __future__ import annotations

import contextlib
import json
import subprocess
import threading
import unittest
from typing import Any, Iterator, Optional
from unittest import mock

from tests import test_merge_method_and_ask_defaults as ask_suite
from tests._repo_fixtures import PublishGh, _commit, _complete, _git, _trail_rows
from tests.test_integration_workflow import SAMPLE, _attach_and_clear, _flow, _Flow, _round, _run, _unopenable, _verified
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
    def _landing(self, config: dict[str, str]) -> Iterator[tuple[_Flow, str, list[Any], Any]]:
        """``(fx, Workstream, what runs in the merge call, land())`` of an unbound Workstream's Change, ready to land through
        ``gh`` or a Forge Adapter. ``land`` returns the result and how often a merge was sent."""
        from factonio.foundation.ports import LandResult
        from factonio.repos import land_change, publish_merge
        from factonio.verification.land_gate import GateDecision

        with _flow(config) as fx:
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
        the Change to the Workstream, and no call names it."""
        from factonio import repos
        from factonio.entrypoints import agent_tools

        sent, during = list[str](), list[Any]()
        with _flow(SAMPLE, policy="ask") as fx, mock.patch.object(agent_tools, "_AUTHORIZED_ESCALATIONS", []), \
                mock.patch.object(agent_tools, "_PENDING_ESCALATIONS", {}), \
                mock.patch.multiple(agent_tools, _approvals_off=lambda: False, _yolo_active=lambda: False,
                                    _interactive_human=lambda: True):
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

            def args(operation: str) -> tuple[str, dict[str, Any]]:
                return f"factonio_{operation}_change", {"repo": ask_suite.REPO, "expected_head_sha": fx.main, **asked[operation],
                                                        **({} if by_hand else {"workstream": ws})}

            def approve(operation: str) -> None:
                tool, terms = args(operation)
                out = agent_tools.make_pre_tool_call_hook(None)(tool_name=tool, args=terms)
                assert out is not None and out["action"] == "approve", out
                agent_tools.post_approval_response(pattern_key=f"plugin_rule:{out['rule_key']}", choice="once")

            def call(operation: str) -> tuple[dict[str, Any], list[str]]:
                sent.clear()
                tool, terms = args(operation)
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


if __name__ == "__main__":
    unittest.main()
