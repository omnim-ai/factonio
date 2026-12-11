"""Wiring regression tests: the production land / publish shells (`merge_pr`, `land_change`, `publish_pr`) and the
`merge_policy` / `publish_policy` consent path decide through `verification.land_gate.land_authorization` /
`publish_authorization` (the tables `.factonio/formal/publish_merge.qnt` models) and obey every refusal, with no
`gh pr merge`, `git push` or Git landing behind it. The pure tables themselves live in
`test_mutation_hardening_land_gate`."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._repo_fixtures import PublishFixture, PublishGh, _commit, _git, _git_env, seed_local_verification
from tests import test_merge_method_and_ask_defaults as ask_suite
from tests.test_local_and_ghes_repos import _local_git, _NoGh
from tests.test_merge_method_and_ask_defaults import REPO, SHA, FakeGh, _tool

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import land_gate  # noqa: E402
from factonio.verification.land_gate import GateDecision, VerifyOutcome  # noqa: E402

OTHER = "b" * 40
PM = "factonio.repos.publish_merge"


def _spy(module: str, name: str, decision: GateDecision | None = None) -> Any:
    """``module.name`` patched with a pass-through spy of the real `land_gate` function, or one always returning
    ``decision``."""
    if decision is not None:
        return mock.patch(f"{module}.{name}", return_value=decision)
    return mock.patch(f"{module}.{name}", wraps=getattr(land_gate, name))


def _merges(gh: FakeGh) -> list[list[str]]:
    return [c for c in gh.calls if c[:2] == ["pr", "merge"]]


class TestMergePrObeysLandAuthorization(unittest.TestCase):
    setUp = ask_suite.TestMergePrMethod.setUp

    def _merge(self, expected: str = SHA, decision: GateDecision | None = None,
               **kw: Any) -> tuple[dict[str, Any], FakeGh, Any]:
        from factonio.repos import merge_pr

        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh), _spy(PM, "land_authorization", decision) as spy:
            res = merge_pr(REPO, 21, expected_head_sha=expected, **kw)
        return res, gh, spy

    def _refused(self, res: dict[str, Any], gh: FakeGh, needle: str) -> None:
        self.assertEqual((res["ok"], res["merged"], res.get("refused")), (False, False, True), res)
        self.assertIn(needle, res["error"])
        self.assertEqual(_merges(gh), [])

    def test_a_clean_merge_is_land_authorizations_allowing_decision(self):
        res, gh, spy = self._merge()
        self.assertTrue(res["merged"], res)
        self.assertEqual(len(_merges(gh)), 1)
        self.assertEqual(spy.call_args.kwargs, {
            "head_status": "exact", "ci_status": "green", "conflict": False, "verify_state": "untracked",
            "rigor": "standard", "panel_consensus": "none", "merge_policy": "auto", "approval": "none"})

    def test_every_land_authorization_refusal_stops_the_merge(self):
        for check in land_gate.LAND_CHECKS[:-1]:
            with self.subTest(check=check):
                res, gh, _ = self._merge(decision=GateDecision(False, check, f"{check} refused"))
                self.assertEqual((res["ok"], res["merged"], res["refused"], _merges(gh)), (False, False, True, []))

    def test_stale_head_is_decided_head_mismatch_before_any_verify_read(self):
        with mock.patch(f"{PM}.verify_gate") as verify:
            res, gh, spy = self._merge(expected=OTHER)
        self._refused(res, gh, f"HEAD mismatch: expected {OTHER}, live PR is at {SHA}")
        self.assertEqual((spy.call_count, spy.call_args.kwargs["head_status"]), (1, "stale"))
        verify.assert_not_called()

    def test_merge_policy_ask_needs_an_exact_head_approval(self):
        res, gh, spy = self._merge(merge_policy="ask")
        self._refused(res, gh, "ask policy requires an explicit human approval to land at the exact head")
        self.assertEqual((res["check"], spy.call_args.kwargs["approval"]), ("merge_policy", "none"))
        res, gh, spy = self._merge(merge_policy="ask", approved_head_sha=OTHER)
        self._refused(res, gh, "the human approval to land names another head")
        self.assertEqual(spy.call_args.kwargs["approval"], "stale_head")
        res, gh, spy = self._merge(merge_policy="bogus", approved_head_sha=SHA)
        self.assertTrue(res["merged"], res)
        self.assertEqual(spy.call_args.kwargs["approval"], "exact_head")

    def test_ask_approval_binds_the_live_head_not_the_patch_continuous_verified_head(self):
        # Verified + approved head OTHER; the live PR head SHA carries the same patch. Continuity may satisfy the
        # head rule, but the human approval names OTHER, not the commit `gh pr merge` would land.
        from factonio.repos import inspect_pr_gate

        def continuous_gate(*args: Any, **kw: Any) -> dict[str, Any]:
            return {**inspect_pr_gate(*args, **kw), "patch_continuity": {"continuous": True}, "blockers": [],
                    "blocker_categories": {}, "ready_to_merge": True}

        with mock.patch(f"{PM}.inspect_pr_gate", side_effect=continuous_gate), \
                mock.patch(f"{PM}.verify_gate", return_value=(None, VerifyOutcome(None))):
            res, gh, spy = self._merge(expected=OTHER, merge_policy="ask", approved_head_sha=OTHER,
                                       allow_patch_continuity=True)
            self._refused(res, gh, "the human approval to land names another head")
            self.assertEqual((res["check"], spy.call_args.kwargs["head_status"], spy.call_args.kwargs["approval"]),
                             ("merge_policy", "exact", "stale_head"))
            res, gh, spy = self._merge(expected=OTHER, merge_policy="ask", approved_head_sha=SHA,
                                       allow_patch_continuity=True)
        self.assertTrue(res["merged"], res)
        self.assertEqual(spy.call_args.kwargs["approval"], "exact_head")
        self.assertIn(f"--match-head-commit {SHA}", " ".join(_merges(gh)[0]))

    def test_land_change_routes_the_consent_facts_on_github(self):
        from factonio.repos import land_change

        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh):
            res = land_change(REPO, 21, expected_head_sha=SHA, merge_policy="ask")
        self._refused(res, gh, "explicit human approval to land")

    def test_failing_verify_verdicts_refuse_through_the_decision(self):
        rejected = VerifyOutcome("card t1 rejected", verdicts={"t1": "reject"})
        with mock.patch(f"{PM}.verify_gate", return_value=(None, rejected)):
            res, gh, spy = self._merge()
        self._refused(res, gh, "PR #21 failed the Verify gate: card t1 rejected")
        self.assertEqual((res["check"], spy.call_args.kwargs["verify_state"]), ("verify_state", "reject"))
        with mock.patch(f"{PM}.verify_gate", return_value=("d_cs", rejected)):
            res, gh, spy = self._merge()
        self.assertEqual((res["merged"], res["countersign_decision_id"]), (True, "d_cs"))
        self.assertEqual(spy.call_args.kwargs["verify_state"], "countersigned")

    def test_high_rigor_panel_consensus_is_decided_by_land_gate(self):
        panel = VerifyOutcome("panel p1 consensus is reject", panel_id="p1", panel_consensus="reject",
                              panel_round="reject")
        with mock.patch(f"{PM}.verify_gate", return_value=(None, panel)):
            res, gh, spy = self._merge()
        self._refused(res, gh, "panel p1 consensus is reject")
        self.assertEqual({k: spy.call_args.kwargs[k] for k in ("verify_state", "rigor", "panel_consensus")},
                         {"verify_state": "reject", "rigor": "high", "panel_consensus": "reject"})
        # A passing verdict whose Panel round did not reach `pass` consensus is refused by the panel rule alone.
        with mock.patch(f"{PM}.verify_gate", return_value=(None, VerifyOutcome(None, panel_round="pending"))):
            res, gh, spy = self._merge()
        self._refused(res, gh, "needs pass Verification Panel consensus; it is pending")
        with mock.patch(f"{PM}.verify_gate", return_value=("d_cs", panel)):
            res, gh, _ = self._merge()
        self.assertTrue(res["merged"], res)  # an exact-head owner countersign covers the failing consensus


class TestUntrackedChangesAreNeverPass(unittest.TestCase):
    """No Verify cards and no active ``spawn_verify`` round is ``untracked`` (never ``pass``): it lands only at
    ``standard`` rigor with a green gate and, under ``ask``, the exact-head approval."""

    setUp = ask_suite.TestMergePrMethod.setUp

    def test_no_cards_and_no_round_is_untracked_and_lands_only_at_standard_rigor(self):
        from factonio.repos.publish_verify import verify_state_outcome

        outcome = verify_state_outcome(REPO, 21, head_sha=SHA)
        self.assertEqual((outcome.refusal, outcome.untracked), (None, True))
        facts = land_gate.verify_facts(outcome, countersigned=False)
        self.assertEqual(facts, {"verify_state": "untracked", "rigor": "standard", "panel_consensus": "none"})
        gate = {"ci_status": "green", "conflict": False, "head_status": "exact"}

        def check(**kw: Any) -> str:
            return land_gate.land_authorization(**{**gate, **facts, "merge_policy": "auto", "approval": "none", **kw}).check

        self.assertEqual(check(), "ok")
        self.assertEqual(check(merge_policy="ask"), "merge_policy")
        self.assertEqual(check(merge_policy="ask", approval="stale_head"), "merge_policy")
        self.assertEqual(check(merge_policy="ask", approval="exact_head"), "ok")
        for consensus in ("pass", "none"):
            self.assertEqual(check(rigor="high", panel_consensus=consensus), "panel_consensus")
        self.assertEqual(check(ci_status="failing"), "merge_gate")

    def test_merge_pr_lands_an_untracked_change_only_with_the_ask_approval(self):
        from factonio.repos import merge_pr

        for kw, merged in (({}, True), ({"merge_policy": "ask"}, False),
                           ({"merge_policy": "ask", "approved_head_sha": SHA}, True)):
            gh = FakeGh()
            with self.subTest(**kw), mock.patch("factonio.repos._run_gh", gh), \
                    _spy(PM, "land_authorization") as spy:
                res = merge_pr(REPO, 21, expected_head_sha=SHA, **kw)
                self.assertEqual((res["merged"], len(_merges(gh))), (merged, int(merged)), res)
                self.assertEqual(spy.call_args.kwargs["verify_state"], "untracked")

    def test_passing_verify_cards_are_pass_and_a_round_without_cards_is_not_untracked(self):
        from factonio.repos.publish_verify import verify_state_outcome
        from tests._repo_fixtures import _complete
        from tests.test_merge_method_and_ask_defaults import _spawn_row, _verify_card

        _spawn_row(verify_code_task_id="t_gone", verify_behavior_task_id="t_lost", head_sha=SHA)
        outcome = verify_state_outcome(REPO, 21, head_sha=SHA)
        self.assertEqual((outcome.untracked, land_gate.verify_facts(outcome, countersigned=False)["verify_state"]),
                         (False, "missing"))
        code, behavior = _verify_card("code"), _verify_card("behavior")
        _complete(code, "pass")
        _complete(behavior, "pass")
        _spawn_row(verify_code_task_id=code, verify_behavior_task_id=behavior, head_sha=SHA)
        outcome = verify_state_outcome(REPO, 21, head_sha=SHA)
        self.assertEqual((outcome.refusal, outcome.untracked), (None, False))
        self.assertEqual(land_gate.verify_facts(outcome, countersigned=False)["verify_state"], "pass")


class TestLocalLandingObeysLandAuthorization(unittest.TestCase):
    def test_local_landing_needs_the_exact_head_approval_under_ask(self):
        from factonio.repos import add_repo, land_change

        with isolated_hermes_home() as home:
            repo = _local_git(home, branch="main")
            with _git_env():
                _git(repo, "checkout", "-q", "-b", "feat/x")
                sha = _commit(repo, {"x.txt": "x\n"}, "feat")
                _git(repo, "checkout", "-q", "main")
            add_repo("local/app", local_path=str(repo))
            seed_local_verification("local/app", "feat/x", sha, "main")
            base = _git(repo, "rev-parse", "refs/heads/main").strip()
            gh = _NoGh()
            with mock.patch("factonio.repos._run_gh", gh), _git_env(), _spy(PM, "land_authorization") as spy:
                unapproved = land_change("local-app", "feat/x", expected_head_sha=sha, delete_branch=False,
                                         workstream="t-pub", merge_policy="ask")
                stale = land_change("local-app", "feat/x", expected_head_sha=sha, delete_branch=False,
                                    workstream="t-pub", merge_policy="ask", approved_head_sha=OTHER)
                self.assertEqual(_git(repo, "rev-parse", "refs/heads/main").strip(), base)
                with mock.patch(f"{PM}.land_authorization", return_value=GateDecision(False, "conflict", "no")):
                    conflicted = land_change("local-app", "feat/x", expected_head_sha=sha, delete_branch=False,
                                             workstream="t-pub")
                landed = land_change("local-app", "feat/x", expected_head_sha=sha, delete_branch=False,
                                     workstream="t-pub", merge_policy="ask", approved_head_sha=sha)
            for res, needle in ((unapproved, "requires an explicit human approval to land"),
                                (stale, "names another head"), (conflicted, "Change failed the Merge Gate")):
                self.assertEqual((res["merged"], res["refused"]), (False, True), res)
                self.assertIn(needle, res["error"])
            self.assertTrue(landed["merged"], landed)
            self.assertEqual(spy.call_args.kwargs["approval"], "exact_head")
            self.assertEqual(_git(repo, "show", "main:x.txt").strip(), "x")
            self.assertEqual(gh.calls, [])

    def test_local_ask_approval_of_the_verified_head_does_not_cover_a_moved_branch(self):
        from factonio.repos import add_repo, land_change

        with isolated_hermes_home() as home:
            repo = _local_git(home, branch="main")
            with _git_env():
                _git(repo, "checkout", "-q", "-b", "feat/x")
                sha = _commit(repo, {"x.txt": "x\n"}, "feat")
                _commit(repo, {"y.txt": "y\n"}, "unapproved")
                _git(repo, "checkout", "-q", "main")
            add_repo("local/app", local_path=str(repo))
            seed_local_verification("local/app", "feat/x", sha, "main")
            base = _git(repo, "rev-parse", "refs/heads/main").strip()
            with mock.patch("factonio.repos._run_gh", _NoGh()), _git_env(), _spy(PM, "land_authorization") as spy:
                res = land_change("local-app", "feat/x", expected_head_sha=sha, delete_branch=False,
                                  workstream="t-pub", merge_policy="ask", approved_head_sha=sha)
            self.assertEqual((res["merged"], res["refused"]), (False, True), res)
            self.assertEqual({k: spy.call_args.kwargs[k] for k in ("head_status", "approval")},
                             {"head_status": "stale", "approval": "stale_head"})
            self.assertEqual(_git(repo, "rev-parse", "refs/heads/main").strip(), base)


class TestPublishPrObeysPublishAuthorization(unittest.TestCase):
    def _publish(self, fx: PublishFixture, decision: GateDecision | None = None,
                 **kw: Any) -> tuple[dict[str, Any], PublishGh, Any]:
        from factonio import repos

        gh = PublishGh(head=fx.sha)
        with mock.patch("factonio.repos._run_gh", gh), \
                _spy("factonio.repos.publish_change", "publish_authorization", decision) as spy:
            res = repos.publish_pr("acme/sample", "feat/x", expected_head_sha=fx.sha, title="Add x", body="b", **kw)
        return res, gh, spy

    def test_publish_policy_ask_needs_an_exact_head_approval_before_any_push(self):
        with isolated_hermes_home(), _git_env():
            fx = PublishFixture(Path(os.environ["HERMES_HOME"]))
            for kw, needle in (({"publish_policy": "ask"}, "requires an explicit human approval to publish"),
                               ({"publish_policy": "ask", "approved_head_sha": OTHER}, "names another head")):
                with self.subTest(kw=kw):
                    res, gh, spy = self._publish(fx, **kw)
                    self.assertEqual((res["ok"], res["pushed"], res["refused"], res["check"], gh.calls),
                                     (False, False, True, "publish_policy", []), res)
                    self.assertIn(needle, res["error"])
                    self.assertIsNone(fx.origin_ref("feat/x"))
            approved = fx.sha  # approval of the verified head never pushes a branch that moved past it
            with _git_env():
                _git(fx.local, "checkout", "-q", "feat/x")
                moved = _commit(fx.local, {"y.txt": "y\n"}, "unapproved")
                res, gh, _ = self._publish(fx, publish_policy="ask", approved_head_sha=approved)
                self.assertEqual((res["check"], res["head_sha"], res["pushed"], gh.calls),
                                 ("head_drift", moved, False, []), res)
                self.assertIsNone(fx.origin_ref("feat/x"))
                _git(fx.local, "reset", "-q", "--hard", approved)
                _git(fx.local, "checkout", "-q", "main")
            res, gh, spy = self._publish(fx, publish_policy="ask", approved_head_sha=fx.sha)
            self.assertTrue(res["published"], res)
            self.assertEqual(spy.call_args.kwargs, {"head_status": "exact", "local_verified": True,
                                                    "publish_policy": "ask", "approval": "exact_head"})

    def test_publish_authorization_refusals_stop_the_push(self):
        with isolated_hermes_home(), _git_env():
            fx = PublishFixture(Path(os.environ["HERMES_HOME"]), verified_base=None)
            res, gh, spy = self._publish(fx)
            self.assertEqual((res["check"], res["pushed"], gh.calls), ("local_verification", False, []))
            self.assertEqual(spy.call_args.kwargs["local_verified"], False)
            fx.verify()
            res, gh, _ = self._publish(fx, GateDecision(False, "head_drift", "drifted"))
            self.assertEqual((res["check"], res["pushed"], gh.calls), ("head_drift", False, []))
            self.assertIsNone(fx.origin_ref("feat/x"))

    def test_uppercase_exact_head_approval_publishes(self):
        with isolated_hermes_home(), _git_env():
            fx = PublishFixture(Path(os.environ["HERMES_HOME"]))
            res, _, spy = self._publish(fx, publish_policy="ask", approved_head_sha=fx.sha.upper())
            self.assertTrue(res["published"], res)
            self.assertEqual(spy.call_args.kwargs["approval"], "exact_head")

    def test_a_local_ref_named_after_the_sha_refuses_before_any_push(self):
        with isolated_hermes_home(), _git_env():
            fx = PublishFixture(Path(os.environ["HERMES_HOME"]))
            with _git_env():
                _git(fx.local, "checkout", "-q", "-b", "decoy", fx.sha)
                decoy = _commit(fx.local, {"evil.txt": "e\n"}, "unapproved")
                _git(fx.local, "checkout", "-q", "main")
            for ref in (f"refs/heads/{fx.sha}", f"refs/tags/{fx.sha}", f"refs/remotes/{fx.sha}/HEAD", f"refs/{fx.sha}"):
                with self.subTest(ref=ref):
                    _git(fx.local, "update-ref", ref, decoy)
                    res, gh, _ = self._publish(fx)
                    self.assertEqual((res["ok"], res["refused"], res["check"], res["pushed"], gh.calls),
                                     (False, True, "ambiguous_ref", False, []), res)
                    self.assertIsNone(fx.origin_ref("feat/x"))
                    _git(fx.local, "update-ref", "-d", ref)
            res, _, _ = self._publish(fx)
            self.assertTrue(res["published"], res)
            self.assertEqual(fx.origin_ref("feat/x"), fx.sha)


class TestLandShellRecordsOnlyAuthorizedCountersigns(unittest.TestCase):
    def test_a_refused_landing_never_records_the_countersign(self):
        from factonio.repos import publish_merge

        outcome = VerifyOutcome("rejected", verdicts={"t1": "reject"})
        facts = {"ci_status": "green", "conflict": False, "head_status": "exact", "merge_policy": "ask"}
        for approval, refused in (("none", True), ("exact_head", False)):
            res: dict[str, Any] = {"workstream": "w"}
            with self.subTest(approval=approval), \
                    mock.patch(f"{PM}._verify_outcome", return_value=("d_1", outcome)):
                why = publish_merge._authorization_refusal(res, {}, {}, SHA, {**facts, "approval": approval})
                self.assertEqual(why is not None, refused, why)
                self.assertEqual(res.get("countersign_decision_id"), None if refused else "d_1")
                self.assertEqual(res.get("countersigned"), None if refused else True)


class TestVerifiedHeadRefusalNeedsFullShas(unittest.TestCase):
    def test_a_recorded_ref_name_never_reaches_patch_continuity(self):
        from factonio.repos import publish_verify

        with mock.patch.object(publish_verify, "verify_patch_continuity") as continuity:
            for recorded, live in (("main", SHA), ("HEAD~1", SHA), (OTHER, "main"), (OTHER[:12], SHA)):
                with self.subTest(recorded=recorded, live=live):
                    why = publish_verify._verified_head_refusal(recorded, live_head=live, allow_patch_continuity=True,
                                                                cwd=Path("."), base_branch="main")
                    self.assertIn("not a full commit SHA", why or "")
            self.assertIsNone(publish_verify._verified_head_refusal(SHA.upper(), live_head=SHA,
                                                                    allow_patch_continuity=False, cwd=None,
                                                                    base_branch=None))
        continuity.assert_not_called()


class TestPolicyConsentRoutesThroughLandGate(unittest.TestCase):
    setUp = ask_suite.TestPolicyGate.setUp
    _session = ask_suite.TestPolicyGate._session
    _approve = ask_suite.TestPolicyGate._approve

    def test_consent_kwargs(self):
        from factonio.entrypoints.agent_tools_policy import consent_kwargs

        self.assertEqual(consent_kwargs("factonio_land_change", None), {})
        key = ("factonio_land_change", "acme-sample", "21", SHA)
        self.assertEqual(consent_kwargs("factonio_land_change", key), {"merge_policy": "ask", "approved_head_sha": SHA})
        self.assertEqual(consent_kwargs("factonio_publish_change", ("factonio_publish_change", "s", "b", OTHER)),
                         {"publish_policy": "ask", "approved_head_sha": OTHER})

    def test_policy_gate_and_clearance_ask_land_gate_whether_approval_is_needed(self):
        from factonio.entrypoints import agent_tools_policy

        decide = agent_tools_policy.decide_policy_gate
        base = {"is_worker": False, "approvals_off": False, "yolo": False, "interactive_human": True}
        with mock.patch.object(agent_tools_policy, "needs_approval", return_value=True):
            self.assertEqual(decide(policy="auto", **base), "approve")
        with mock.patch.object(agent_tools_policy, "needs_approval", return_value=False):
            self.assertEqual(decide(policy="ask", **base), "allow")
        with mock.patch.object(self.gate, "needs_approval", return_value=False), \
                mock.patch.object(self.gate, "consume_authorized_escalation") as consume:
            self.assertIsNone(self.gate.require_policy_clearance("factonio_land_change", self.merge_args))
        consume.assert_not_called()

    def test_an_approved_tool_call_lands_under_the_approved_exact_head(self):
        self._approve("factonio_land_change", self.merge_args)
        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh), _spy(PM, "land_authorization") as spy:
            res = _tool("factonio_land_change")(self.merge_args)
        self.assertTrue(res["merged"], res)
        self.assertEqual({k: spy.call_args.kwargs[k] for k in ("merge_policy", "approval")},
                         {"merge_policy": "ask", "approval": "exact_head"})

    def test_an_approved_tool_call_still_obeys_a_land_gate_refusal(self):
        self._approve("factonio_land_change", self.merge_args)
        gh = FakeGh()
        refusal = GateDecision(False, "merge_policy", "the human approval to land names another head")
        with mock.patch("factonio.repos._run_gh", gh), mock.patch(f"{PM}.land_authorization", return_value=refusal):
            res = _tool("factonio_land_change")(self.merge_args)
        self.assertEqual((res["merged"], res["check"], _merges(gh)), (False, "merge_policy", []), res)

    def test_an_approved_publish_passes_the_approved_head(self):
        self._approve("factonio_publish_change", self.publish_args)
        with mock.patch("factonio.entrypoints.agent_tools.publish_pr", return_value={"ok": True}) as fake:
            _tool("factonio_publish_change")(self.publish_args)
        self.assertEqual({k: fake.call_args.kwargs[k] for k in ("publish_policy", "approved_head_sha")},
                         {"publish_policy": "ask", "approved_head_sha": SHA})


class TestPublishMergeFacadeCompat(unittest.TestCase):
    def test_main_public_type_aliases_stay_importable_from_publish_merge(self):
        from factonio.repos import publish_merge, publish_verify

        for name in ("TaskRuns", "HeadBinding", "CardRuns", "VerifyOutcome"):
            with self.subTest(name=name):
                self.assertIs(getattr(publish_merge, name), getattr(publish_verify, name))


if __name__ == "__main__":
    unittest.main()
