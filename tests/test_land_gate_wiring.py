"""Wiring regression tests: the production land / publish shells (`merge_pr`, `land_change`, `publish_pr`) and the
`merge_policy` / `publish_policy` consent path decide through `verification.land_gate.land_authorization` /
`publish_authorization` (the tables `.factonio/formal/publish_merge.qnt` models) and obey every refusal, with no
`gh pr merge`, `git push` or Git landing behind it. The pure tables themselves live in
`test_mutation_hardening_land_gate`."""

from __future__ import annotations

import dataclasses
import json
import os
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, init_land_stores, isolated_hermes_home
from tests._repo_fixtures import PublishFixture, PublishGh, _commit, _git, _git_env, seed_local_verification
from tests import test_merge_method_and_ask_defaults as ask_suite
from tests.test_local_and_ghes_repos import _local_git, _NoGh
from tests.test_merge_method_and_ask_defaults import REPO, SHA, FakeGh

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio import trail  # noqa: E402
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
            "head_status": "exact", "ci_status": "green", "conflict": False, "verify_state": "pass",
            "rigor": "standard", "panel_consensus": "none", "specialist_state": "not_applicable",
            "merge_policy": "auto", "approval": "none"})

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
    """R22: approval grants permission to land; it cannot substitute for a review."""

    setUp = ask_suite.TestMergePrMethod.setup_repo

    def test_no_cards_and_no_round_never_satisfy_verification(self):
        from factonio.repos.publish_verify import verify_state_outcome

        outcome = verify_state_outcome(REPO, 21, head_sha=SHA)
        self.assertTrue(outcome.untracked)
        self.assertIn("no review was recorded", outcome.refusal)
        facts = land_gate.verify_facts(outcome, countersigned=False)
        self.assertEqual(facts, {"verify_state": "missing", "rigor": "standard", "panel_consensus": "none"})
        gate = {"ci_status": "green", "conflict": False, "head_status": "exact", "specialist_state": "not_applicable"}

        def check(**kw: Any) -> str:
            return land_gate.land_authorization(**{**gate, **facts, "merge_policy": "auto", "approval": "none", **kw}).check

        self.assertEqual(check(), "verify_state")
        for approval in land_gate.APPROVALS:
            self.assertEqual(check(merge_policy="ask", approval=approval), "verify_state")
        for consensus in ("pass", "none"):
            self.assertEqual(check(rigor="high", panel_consensus=consensus), "verify_state")
        self.assertEqual(check(ci_status="failing"), "merge_gate")

    def test_merge_pr_refuses_an_untracked_change_even_with_approval(self):
        from factonio.repos import merge_pr

        for kw in ({}, {"merge_policy": "ask"}, {"merge_policy": "ask", "approved_head_sha": SHA}):
            gh = FakeGh()
            with self.subTest(**kw), mock.patch("factonio.repos._run_gh", gh), \
                    _spy(PM, "land_authorization") as spy:
                res = merge_pr(REPO, 21 + len(kw), expected_head_sha=SHA, **kw)
                self.assertEqual((res["refused"], res["merged"], _merges(gh)), (True, False, []), res)
                self.assertIn("no review was recorded", res["error"])
                self.assertEqual(spy.call_args.kwargs["verify_state"], "missing")

    def test_passing_verify_cards_are_pass_and_a_round_without_cards_is_not_untracked(self):
        from factonio.repos.publish_verify import verify_state_outcome
        from tests._repo_fixtures import _complete
        from tests._repo_fixtures import seed_review
        from tests.test_merge_method_and_ask_defaults import _verify_card

        seed_review("t-m", {"code": "t_gone", "behavior": "t_lost"}, repository=REPO, head=SHA, change=21)
        outcome = verify_state_outcome(REPO, 21, head_sha=SHA)
        self.assertEqual((outcome.untracked, land_gate.verify_facts(outcome, countersigned=False)["verify_state"]),
                         (False, "missing"))
        code, behavior = _verify_card("code"), _verify_card("behavior")
        _complete(code, "pass")
        _complete(behavior, "pass")
        seed_review("t-m", {"code": code, "behavior": behavior}, repository=REPO, head=SHA, change=21,
                    verdicts={"code": "pass", "behavior": "pass"})
        outcome = verify_state_outcome(REPO, 21, head_sha=SHA)
        self.assertEqual((outcome.refusal, outcome.untracked), (None, False))
        self.assertEqual(land_gate.verify_facts(outcome, countersigned=False)["verify_state"], "pass")


class TestLocalLandingObeysLandAuthorization(unittest.TestCase):
    def test_local_landing_needs_the_exact_head_approval_under_ask(self):
        from factonio.repos import add_repo, land_change

        with isolated_hermes_home(stores=True) as home:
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

        with isolated_hermes_home(stores=True) as home:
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
                                                    "specialist_state": "not_applicable", "publish_policy": "ask",
                                                    "approval": "exact_head"})

    def test_publish_authorization_refusals_stop_the_push(self):
        with isolated_hermes_home(stores=True), _git_env():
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
                    mock.patch(f"{PM}._verify_outcome", return_value=("d_1", outcome)), \
                    mock.patch(f"{PM}.specialist_review", return_value={"state": "not_applicable", "reason": "", "reviewers": [], "round": None}):
                why = publish_merge._authorization_refusal(res, {"repo": REPO}, {"change_id": 21}, SHA,
                                                           {**facts, "approval": approval})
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

    def test_consent_kwargs(self):
        from factonio.entrypoints.agent_tools_policy import consent_kwargs

        from factonio.entrypoints.agent_tools_policy import undecided_consent
        self.assertEqual(undecided_consent("factonio_land_change"), {"merge_policy": "ask"})
        land = self.gate._resolved("factonio_land_change", self.merge_args).decision
        publish = self.gate._resolved("factonio_publish_change",
                                      {**self.publish_args, "expected_head_sha": OTHER}).decision
        self.assertEqual(land.head_sha, SHA)
        self.assertEqual(consent_kwargs(land), {"merge_policy": "ask"})
        self.assertEqual(publish.head_sha, OTHER)
        self.assertEqual(consent_kwargs(publish), {"publish_policy": "ask"})
        auto = dataclasses.replace(land, route=dataclasses.replace(land.route, policy="auto"))
        self.assertEqual(consent_kwargs(auto), {})

    def test_policy_gate_and_clearance_ask_land_gate_whether_approval_is_needed(self):
        from factonio.entrypoints import agent_tools_policy

        tool = "factonio_land_change"
        decision = self.gate._resolved(tool, self.merge_args).decision
        auto = dataclasses.replace(decision, route=dataclasses.replace(decision.route, policy="auto"))
        with mock.patch.object(agent_tools_policy, "needs_approval", return_value=True):
            self.assertEqual(agent_tools_policy.consent_kwargs(auto), {"merge_policy": "ask"})
        with mock.patch.object(agent_tools_policy, "needs_approval", return_value=False):
            self.assertEqual(agent_tools_policy.consent_kwargs(decision), {})
        self.assertEqual(self.gate.require_policy_clearance(tool, self.merge_args), decision)


class TestLivePolicyGate(unittest.TestCase):
    def test_an_approved_tool_call_lands_under_the_approved_exact_head(self):
        from tests._promise_world import world

        with world(hosted=True) as w, _spy(PM, "land_authorization") as spy:
            j = w.start()
            j.build()
            j.review()
            self.assertTrue(j.publish()["published"])
            question = j.agent("land")
            self.assertEqual(w.owner_types("decide", question["question_id"], "--option", "land")["exit"], 0)
            self.assertTrue(j.land()["merged"])
        self.assertEqual({k: spy.call_args.kwargs[k] for k in ("merge_policy", "approval")},
                         {"merge_policy": "ask", "approval": "exact_head"})

    def test_an_approved_tool_call_still_obeys_a_land_gate_refusal(self):
        from tests._promise_world import world

        refusal = GateDecision(False, "merge_policy", "the human approval to land names another head")
        with world(hosted=True) as w:
            j = w.start()
            j.build()
            j.review()
            self.assertTrue(j.publish()["published"])
            question = j.agent("land")
            assert w.forge is not None
            before = w.forge.branch("main")
            with mock.patch(f"{PM}.land_authorization", return_value=refusal) as gate:
                res = w.owner_types("decide", question["question_id"], "--option", "land")
            gate.assert_called()
            self.assertNotEqual(res["exit"], 0, res)
            self.assertEqual(w.forge.branch("main"), before)


class TestPublicationConsent(unittest.TestCase):
    def test_an_approved_publish_passes_the_approved_head(self):
        from tests._promise_world import world

        with world(hosted=True) as w, _spy("factonio.repos.publish_change", "publish_authorization") as spy:
            j = w.start()
            j.build()
            j.review()
            question = j.agent("publish")
            self.assertEqual(spy.call_args.kwargs["approval"], "none")
            self.assertEqual(w.owner_types("decide", question["question_id"], "--option", "publish")["exit"], 0)
            self.assertEqual({k: spy.call_args.kwargs[k] for k in ("publish_policy", "approval")},
                             {"publish_policy": "ask", "approval": "exact_head"})
            assert w.forge is not None
            self.assertEqual(w.forge.branch(j.branch), j.head)


class TestPublishMergeFacadeCompat(unittest.TestCase):
    def test_main_public_type_aliases_stay_importable_from_publish_merge(self):
        from factonio.repos import publish_merge, publish_verify

        self.assertIs(publish_merge.VerifyOutcome, publish_verify.VerifyOutcome)


POLICY = [{"id": "sdk", "name": "SDK compatibility", "role": "required", "brief": "Flag removed methods.", "model": None},
          {"id": "maint", "name": "Maintainability", "role": "advisory", "brief": "Flag duplication.", "model": None}]


def _revision(policy: list[dict[str, Any]]) -> Any:
    from factonio.config.config import specialists as sp

    return sp.required_policy_revision(sp.validate_policy(policy))


def _specialist_card(reviewer: dict[str, Any], revision: Any, target: str, *, title: str = "", repo: str = REPO,
                     workstream: str = "t-sp") -> str:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing
    from factonio.config.config.specialists import brief_sha256
    from factonio.verification.panel_parts.stamps import specialist_stamp_line

    body = (f"## Factonio Specialist Review Card\n- Repository: `{repo}`\n{target}- Workstream: `{workstream}`\n"
            f"{specialist_stamp_line(reviewer['id'], reviewer['role'], revision, brief_sha256(reviewer['brief']))}")
    with connect_closing() as conn:
        return kb.create_task(conn, title=title or f"[specialist:{reviewer['id']}] {repo}", body=body,
                              assignee="factonio", tenant=workstream, skills=["factonio:verify-specialist"])


def _pr_lines(pr: int = 21, head: str = SHA, repo: str = REPO) -> str:
    return f"- Pull Request: `{repo}#{pr}`\n- Expected HEAD SHA: `{head}`\n"


def _local_lines(branch: Any, base: Any = "main", head: str = SHA) -> str:
    return f"- Local branch target: `{branch}` (base=`{base}`, head=`{head}`)\n"


def _finish(card_id: str, verdict: str, reviewer_id: str, head: str = SHA, **meta: Any) -> None:
    from tests._repo_fixtures import _complete, _get_task
    from factonio import ledger
    from factonio.verification.review_record import assigned_check, specialist_errors

    facts = {"verdict": verdict, "reviewer_id": reviewer_id, "head_sha": head, "reason": "checked the diff",
             "findings": ["A defect"] if verdict == "reject" else [], **meta}
    stream = _get_task(card_id).tenant
    assignment = assigned_check(ledger.read(stream), card_id)
    valid = assignment is not None and not specialist_errors(assignment[1].lane, assignment[0].opened.data["head"], facts)
    _complete(card_id, check=valid, **facts)


def _round(policy: list[dict[str, Any]], *, head: str = SHA, base: Any = "main", pr: Any = 21,
           branch: Any = None, ids: dict[str, Any] | None = None, revision: Any = "auto", repo: str = REPO,
           slug: str = "acme-sample", workstream: str = "t-sp", builtins: dict[str, str] | None = None,
           **evidence: Any) -> dict[str, str]:
    """A ``spawn_verify`` row carrying a roster of ``policy`` (one specialist Card per reviewer unless ``ids``)."""
    from factonio.config.config.specialists import brief_sha256

    rev = _revision(policy) if revision == "auto" else revision
    target = _pr_lines(pr, head, repo) if pr else _local_lines(branch, base, head)
    cards = ids if ids is not None else {r["id"]: _specialist_card(r, rev, target, repo=repo, workstream=workstream)
                                         for r in policy}
    roster = {"schema_version": 1, "policy_revision": rev, "base_branch": base, "reviewers": [
        {"id": r["id"], "name": r["name"], "role": r["role"], "brief_sha256": brief_sha256(r["brief"]),
         "model_selection": "inherit", "model": {}, "card_id": cards.get(r["id"]),
         "start_error": None if cards.get(r["id"]) else "The reviewer could not start."}
        for r in policy]}
    from tests._repo_fixtures import seed_review
    from tests.test_merge_method_and_ask_defaults import _verify_card

    lanes = {kind: evidence.pop(f"verify_{kind}_task_id", None) or _verify_card(kind, workstream)
             for kind in ("code", "behavior")}
    seed_review(workstream, lanes, repository=repo, change=pr, branch=branch, head=head, base=base,
                specialists=roster, verdicts=builtins, **evidence)
    return cards


def _round_id() -> str:
    from factonio import ledger
    return str(max((e for events in ledger.histories("round.opened").values() for e in events if e.type == "round.opened"),
                   key=lambda e: e.seq).data["round_id"])


def _review(target: dict[str, Any], head: str = SHA, base: str = "main", **kw: Any) -> dict[str, Any]:
    from factonio.repos.specialist_gate import specialist_review

    return specialist_review(REPO, target, live_head=head, target_base=base, **kw)


class TestSpecialistReviewEvidence(unittest.TestCase):
    """`repos.specialist_gate.specialist_review` over real ledger events and board rows: the newest round of the
    exact target decides, bound to the current required revision, the live head and the target base."""

    def setUp(self) -> None:
        ask_suite.TestMergePrMethod.setup_repo(self)  # type: ignore[arg-type]  # shared fixture setUp
        from tests._repo_fixtures import _set_repo_field

        _set_repo_field("acme-sample", specialist_reviewers=POLICY)

    def test_no_policy_is_not_applicable_and_an_untracked_change_is_missing(self):
        from tests._repo_fixtures import _set_repo_field

        review = _review({"pr_number": 21})
        self.assertEqual((review["state"], review["round"], review["countersignable"]), ("blocked", None, False))
        self.assertEqual([(r["id"], r["state"], r["action"]) for r in review["reviewers"]],
                         [("sdk", "missing", "run a full Verify of this exact head"), ("maint", "missing", None)])
        _set_repo_field("acme-sample", specialist_reviewers=[])
        self.assertEqual(_review({"pr_number": 21})["state"], "not_applicable")

    def test_required_pass_binds_the_round_and_advisory_never_delays(self):
        cards = _round(POLICY)
        self.assertEqual({r["id"]: r["state"] for r in _review({"pr_number": 21})["reviewers"]},
                         {"sdk": "pending", "maint": "pending"})
        _finish(cards["sdk"], "pass", "sdk")
        review = _review({"pr_number": 21})
        self.assertEqual(review["state"], "pass")
        self.assertEqual(review["round"]["policy_revision"], _revision(POLICY))
        _finish(cards["maint"], "reject", "maint")
        review = _review({"pr_number": 21})
        self.assertEqual((review["state"], review["reviewers"][1]["state"], review["reviewers"][1]["verdict"]),
                         ("pass", "reject", "reject"))
        for head, base in ((OTHER, "main"), (SHA, "release")):
            moved = _review({"pr_number": 21}, head=head, base=base)
            self.assertEqual((moved["state"], {r["state"] for r in moved["reviewers"]}), ("blocked", {"stale"}))

    def test_failing_and_malformed_results(self):
        cards = _round(POLICY)
        _finish(cards["sdk"], "reject", "sdk")
        review = _review({"pr_number": 21})
        self.assertEqual((review["state"], review["failing_reviewer_ids"], review["countersignable"]),
                         ("blocked", ["sdk"], True))
        self.assertIn("sdk is reject: address its findings and re-verify", review["reason"])
        for rid, head in (("maint", SHA), ("sdk", OTHER)):
            cards = _round(POLICY)
            _finish(cards["sdk"], "pass", rid, head)
            self.assertEqual(_review({"pr_number": 21})["reviewers"][0]["state"], "malformed", (rid, head))

    def test_newest_round_decides_never_an_older_pass(self):
        older = _round(POLICY)
        _finish(older["sdk"], "pass", "sdk")
        self.assertEqual(_review({"pr_number": 21})["state"], "pass")
        _round(POLICY)
        review = _review({"pr_number": 21})
        self.assertEqual((review["state"], review["reviewers"][0]["state"]), ("blocked", "pending"))
        self.assertEqual([r["reviewers"][0]["state"] for r in review["history"]], ["pass"])

    def test_policy_revision_changes_stale_every_round(self):
        from tests._repo_fixtures import _set_repo_field

        cards = _round(POLICY)
        _finish(cards["sdk"], "pass", "sdk")
        edited = [{**POLICY[0], "brief": "Flag removed or renamed methods."}, POLICY[1]]
        _set_repo_field("acme-sample", specialist_reviewers=edited)
        self.assertIn("required policy revision changed", _review({"pr_number": 21})["reason"])
        _set_repo_field("acme-sample", specialist_reviewers=[POLICY[1]])  # the last required reviewer removed
        review = _review({"pr_number": 21})
        self.assertEqual((review["state"], review["policy_revision"]), ("blocked", None))
        self.assertIn("required policy revision changed", review["reason"])
        _set_repo_field("acme-sample", specialist_reviewers=[{**POLICY[1], "brief": "Flag copies."}])
        _round([{**POLICY[1], "brief": "Flag copies."}])
        self.assertEqual(_review({"pr_number": 21})["state"], "not_applicable")

    def test_null_base_and_unusable_evidence_block(self):
        cards = _round(POLICY, base=None)  # a PR round recorded without a Mechanical Verification base
        _finish(cards["sdk"], "pass", "sdk")
        review = _review({"pr_number": 21})
        self.assertEqual((review["state"], review["reviewers"][0]["state"]), ("blocked", "stale"))
        with mock.patch("factonio.config.config.specialists.parse_roster", return_value=None):
            self.assertIn("roster is incomplete", _review({"pr_number": 21})["reason"])
        from tests._repo_fixtures import _set_repo_field

        _set_repo_field("acme-sample", specialist_reviewers=[{"id": "BAD"}])
        invalid = _review({"pr_number": 21})
        self.assertEqual(invalid["state"], "blocked")
        self.assertIn("policy is invalid", invalid["reason"])
        _set_repo_field("acme-sample", specialist_reviewers=POLICY)
        with mock.patch("factonio.ledger.histories", side_effect=OSError("disk")):
            self.assertEqual(_review({"pr_number": 21})["reason"], "Specialist review evidence is unusable: disk")

    def test_a_failed_card_read_blocks_only_the_batched_requests_that_roster_cards(self):
        # PR #516 review: one batch must decide each request exactly as its independent review does.
        from factonio.config.config import list_repos
        from factonio.foundation.store_kanban import open_kanban_ro, resolve_kanban_db_path
        from factonio.repos import specialist_gate as sg
        from factonio.ledger import page_snapshot

        _round(POLICY)
        requests: dict[str, dict[str, Any]] = {
            "a": {"repo": REPO, "target": {"pr_number": 21}, "live_head": SHA, "target_base": "main"},
            "b": {"repo": "other/repository", "target": {"pr_number": 7}, "live_head": SHA, "target_base": "main"}}
        kconn = open_kanban_ro(resolve_kanban_db_path(), strict=True)
        assert kconn is not None
        with mock.patch("factonio.foundation.store_kanban.continues_from", side_effect=sqlite3.DatabaseError("malformed")), \
                page_snapshot(), closing(kconn):
            batch = sg.specialist_reviews(requests, list_repos(), kanban_conn=kconn)
            alone = {k: sg.specialist_review(r["repo"], r["target"], live_head=SHA, target_base="main")
                     for k, r in requests.items()}
        self.assertEqual(batch, alone)
        self.assertEqual((batch["a"]["state"], batch["b"]["state"]), ("blocked", "not_applicable"))
        self.assertIn("sdk is pending: wait for its Card to complete", batch["a"]["reason"])
        self.assertIsNone(batch["a"]["reviewers"][0]["verdict"])

    def test_a_batch_rostering_more_cards_than_the_bind_limit_decides_each_target_as_alone(self):
        # PR #516 review: the cross-target Card read must chunk its ids, never exceed SQLite's bind-variable limit.
        from factonio.config.config import list_repos
        from factonio.foundation.store_kanban import open_kanban_ro, resolve_kanban_db_path
        from factonio.repos import specialist_gate as sg
        from factonio.ledger import page_snapshot

        limit, rounds = 500, 140  # per target 2 * 140 = 280 ids fit the limit; both targets (560) exceed it
        for pr in (21, 22):
            for n in range(rounds - 1):
                _round(POLICY, pr=pr, ids={"sdk": f"t_old{pr}_{n}a", "maint": f"t_old{pr}_{n}b"})
            _finish(_round(POLICY, pr=pr)["sdk"], "pass", "sdk")
        requests: dict[str, dict[str, Any]] = {
            str(pr): {"repo": REPO, "target": {"pr_number": pr}, "live_head": SHA, "target_base": "main"}
            for pr in (21, 22)}
        kconn = open_kanban_ro(resolve_kanban_db_path(), strict=True)
        assert kconn is not None
        kconn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, limit)
        with page_snapshot(), closing(kconn):
            batch = sg.specialist_reviews(requests, list_repos(), kanban_conn=kconn)
        alone = {k: sg.specialist_review(REPO, r["target"], live_head=SHA, target_base="main")
                 for k, r in requests.items()}
        self.assertEqual([(r["state"], len(r["history"])) for r in batch.values()], [("pass", rounds - 1)] * 2)
        self.assertEqual(batch, alone)

    def test_titles_and_built_in_cards_never_stand_in(self):
        from tests.test_merge_method_and_ask_defaults import _verify_card

        code = _verify_card("code")
        _finish(code, "pass", "sdk")
        for card in (code, _specialist_card(POLICY[0], "f" * 64, _pr_lines(),
                                            title="[verify:code] Code Check black-box")):
            _finish(card, "pass", "sdk") if card != code else None
            _round(POLICY, ids={"sdk": card, "maint": None})
            self.assertEqual(_review({"pr_number": 21})["reviewers"][0]["state"], "malformed", card)

    def test_local_first_round_counts_only_through_a_published_link(self):
        from tests._publication import publication

        cards = _round(POLICY, pr=None, branch="feat/a")
        _finish(cards["sdk"], "pass", "sdk")
        self.assertEqual(_review({"branch": "feat/a"})["state"], "pass")
        self.assertEqual(_review({"pr_number": 21})["state"], "blocked")
        for head, base, result in ((OTHER, "main", "published"), (SHA, "release", "published"),
                                   (SHA, "main", "refused")):
            publication(repo_slug="acme-sample", phase="publish", why="link",
                               evidence={"branch": "feat/a", "change_id": 21, "head_sha": head, "base_branch": base},
                               result=result)
            self.assertEqual(_review({"pr_number": 21})["state"], "blocked", (head, base, result))
        publication(repo_slug="acme-sample", phase="publish", why="link",
                           evidence={"branch": "feat/a", "change_id": 21, "head_sha": SHA, "base_branch": "main"},
                           result="published")
        self.assertEqual(_review({"pr_number": 21})["state"], "pass")
        self.assertEqual(_review({"pr_number": 22})["state"], "blocked")

    def test_cards_bind_their_repository_target_base_head_workstream_and_one_round(self):
        # PR #500 review: a roster naming a Card of another Repository, Change, branch, base, head, Workstream or
        # round never passes; the Card's trusted header must match the round that rosters it.
        rev = _revision(POLICY)
        for target, kw in ((_pr_lines(99), {}), (_pr_lines(head=OTHER), {}), (_pr_lines(repo="other/repository"), {}),
                           (_pr_lines(), {"repo": "other/repository"}), (_pr_lines(), {"workstream": "t-other"}),
                           (_local_lines("feat/a"), {}), ("", {})):
            card = _specialist_card(POLICY[0], rev, target, **kw)
            _finish(card, "pass", "sdk")
            _round(POLICY, ids={"sdk": card, "maint": None})
            self.assertEqual(_review({"pr_number": 21})["reviewers"][0]["state"], "malformed", (target, kw))
        for base, branch in (("release", "feat/a"), ("main", "feat/b")):
            card = _specialist_card(POLICY[0], rev, _local_lines(branch, base))
            _finish(card, "pass", "sdk")
            _round(POLICY, pr=None, branch="feat/a", ids={"sdk": card, "maint": None})
            self.assertEqual(_review({"branch": "feat/a"})["reviewers"][0]["state"], "malformed", (base, branch))
        fresh = _round(POLICY)
        _finish(fresh["sdk"], "pass", "sdk")
        self.assertEqual(_review({"pr_number": 21})["state"], "pass")
        _round(POLICY, ids=fresh)  # a later round at the same head reuses the passing Card
        review = _review({"pr_number": 21})
        self.assertEqual((review["state"], review["reviewers"], review["history"]), ("blocked", [], []))
        self.assertIn("handoff disagree", review["reason"])  # no round owns a reused Card

    def test_removing_reviewers_keeps_recorded_verdicts_in_history(self):
        from factonio.config.config.specialists import brief_sha256
        from factonio.repos.specialist_gate import review_applies
        from tests._repo_fixtures import _set_repo_field

        cards = _round(POLICY)
        _finish(cards["sdk"], "pass", "sdk")
        _finish(cards["maint"], "reject", "maint", findings=["duplicated parser"])
        round_id = _round_id()
        _set_repo_field("acme-sample", specialist_reviewers=[])  # the last required reviewer removed
        review = _review({"pr_number": 21})
        self.assertEqual((review["state"], review["reviewers"], review_applies(review)), ("blocked", [], True))
        self.assertIn("required policy revision changed", review["reason"])
        [old] = review["history"]
        self.assertEqual((old["id"], old["head_sha"], old["base_branch"], old["policy_revision"], old["pr_number"]),
                         (round_id, SHA, "main", _revision(POLICY), 21))
        self.assertEqual([(r["id"], r["state"], r["verdict"], r["findings"], r["brief_sha256"], r["card_id"])
                          for r in old["reviewers"]],
                         [("sdk", "pass", "pass", [], brief_sha256(POLICY[0]["brief"]), cards["sdk"]),
                          ("maint", "reject", "reject", ["duplicated parser"], brief_sha256(POLICY[1]["brief"]),
                           cards["maint"])])
        _set_repo_field("acme-sample", specialist_reviewers=[POLICY[1]])
        advisory = _round([POLICY[1]])
        _finish(advisory["maint"], "reject", "maint")
        _set_repo_field("acme-sample", specialist_reviewers=[])  # the last advisory reviewer removed
        review = _review({"pr_number": 21})
        self.assertEqual((review["state"], review_applies(review)), ("not_applicable", True))
        self.assertEqual([r["verdict"] for h in review["history"][:1] for r in h["reviewers"]], ["reject"])

    def test_a_shown_verdict_reports_the_brief_it_reviewed(self):
        from factonio.config.config.specialists import brief_sha256
        from tests._repo_fixtures import _set_repo_field

        cards = _round(POLICY)
        _finish(cards["sdk"], "pass", "sdk")
        _finish(cards["maint"], "reject", "maint")
        _set_repo_field("acme-sample", specialist_reviewers=[POLICY[0], {**POLICY[1], "brief": "Flag copies."}])
        review = _review({"pr_number": 21})
        self.assertEqual(review["state"], "pass")  # an advisory edit never blocks a required pass
        self.assertEqual([(r["verdict"], r["brief_sha256"]) for r in review["reviewers"]],
                         [("pass", brief_sha256(POLICY[0]["brief"])), ("reject", brief_sha256(POLICY[1]["brief"]))])

    def test_a_gate_refuses_a_specialist_round_other_than_the_built_in_round(self):
        from tests._repo_fixtures import _set_repo_field

        cards = _round(POLICY)
        _finish(cards["sdk"], "pass", "sdk")
        rid = _round_id()
        self.assertEqual(_review({"pr_number": 21}, verify_round_id=rid)["state"], "pass")
        for built_in in ("d_other", None):
            review = _review({"pr_number": 21}, verify_round_id=built_in)
            self.assertEqual(review["state"], "blocked", built_in)
            self.assertIn("not the Verify round the built-in checks judged", review["reason"])
        local = _round(POLICY, pr=None, branch="feat/a")
        _finish(local["sdk"], "pass", "sdk")
        self.assertEqual(_review({"branch": "feat/a"}, verify_round_id=None)["state"], "blocked")
        self.assertEqual(_review({"branch": "feat/a"}, verify_round_id=_round_id())["state"], "pass")
        _set_repo_field("acme-sample", specialist_reviewers=[])
        _round([])
        self.assertEqual(_review({"pr_number": 21}, verify_round_id="d_other")["state"], "not_applicable")

    def test_roster_schema_is_exact(self):
        from factonio.config.config.specialists import parse_roster

        row = {"id": "sdk", "role": "required", "brief_sha256": "a" * 64, "card_id": "t_1"}
        good = {"schema_version": 1, "policy_revision": "b" * 64, "base_branch": "main", "reviewers": [row]}
        self.assertIsNotNone(parse_roster(good))
        for bad in ({**good, "schema_version": True}, {**good, "schema_version": 1.0},
                    {**good, "policy_revision": None}):
            self.assertIsNone(parse_roster(bad), bad)
        advisory = {**good, "policy_revision": None, "reviewers": [{**row, "role": "advisory"}]}
        self.assertIsNotNone(parse_roster(advisory))
        self.assertIsNotNone(parse_roster({**good, "policy_revision": None, "reviewers": []}))


class TestRepoRoundsIndex(unittest.TestCase):
    def test_indexed_lookup_finds_exactly_the_rows_the_matching_rule_finds(self):
        from itertools import product

        from factonio.repos import specialist_gate as sg
        from factonio.repos.round_scope import published_branches

        rows: list[dict[str, Any]] = []
        for pr, branch, head, base in product((21, 21.0, True, 22, None, [21], "21"), ("feat/a", None, 5),
                                              (SHA, OTHER.upper()), ("main", "release")):
            rows.append({"id": f"d_{len(rows)}", "decision": "spawn_verify", "evidence": {
                "pr_number": pr, "branch": branch, "head_sha": head, "base_branch": base}})
        for change, result, base in product((21, 1, 22, [21], None), ("published", "refused"), ("main", "release")):
            rows.append({"id": f"d_{len(rows)}", "decision": "publish_change", "result": result, "evidence": {
                "change_id": change, "branch": "feat/a", "head_sha": SHA, "base_branch": base}})
        rows.insert(9, {"id": "e_cs", "decision": "review_rejected", "evidence": {"round_id": rows[0]["id"]}})
        from types import SimpleNamespace
        from factonio import ledger
        opened = [SimpleNamespace(type="round.opened")]
        rounds = [SimpleNamespace(opened=SimpleNamespace(data=dict(row["evidence"], slug="acme-sample", repo=REPO), seq=-i), row=row)
                  for i, row in enumerate(rows) if row["decision"] == "spawn_verify"]
        links = [dict(row, repo_slug="acme-sample") for row in rows if row["decision"] == "publish_change"]
        with mock.patch.object(ledger, "histories", return_value={"t-sp": opened}), mock.patch.object(sg, "reviews", return_value={None: rounds}), \
                mock.patch.object(sg, "accepted", return_value={1: dict(rows[9], evidence=dict(rows[9]["evidence"], reviewers=[]))}), \
                mock.patch.object(sg, "publication_rows", return_value=links):
            index = sg._Records()
        targets: list[dict[str, Any]] = [{"pr_number": 21}, {"pr_number": 1}, {"pr_number": 22}, {"pr_number": 23},
                                         {"branch": "feat/a"}, {"branch": "feat/b"}, {"branch": "feat/a", "pr_number": 21}]
        found, by_id = {}, {r["id"]: r for r in rows}
        for target in targets:
            links = published_branches(rows, target["pr_number"]) if "pr_number" in target else {}
            expected = [r["id"] for r in rows if r["decision"] == "spawn_verify"
                        and sg.round_matches(r["evidence"], target, links)]
            self.assertEqual([r.row["id"] for r in index.matching(dict(repo=REPO, slug="acme-sample"), target)], expected, target)
            found[json.dumps(target)] = [by_id[i]["evidence"]["pr_number"] for i in expected]
        self.assertEqual(sorted(set(map(str, found['{"pr_number": 21}']))), ["21", "21.0", "None"])  # linked too
        self.assertEqual(set(map(str, found['{"branch": "feat/a"}'])), {"None"})
        self.assertEqual([r["id"] for r in index.answers[rows[0]["id"]]], ["e_cs"])
        self.assertNotIn(rows[1]["id"], index.answers)


class TestGatesObeyTheSpecialistReview(unittest.TestCase):
    """Publication and every landing path refuse with ``check: specialist_review`` and record the review."""

    setUp = TestSpecialistReviewEvidence.setUp

    def test_merge_pr_refuses_an_untracked_change_then_lands_a_required_pass(self):
        from factonio.repos import merge_pr
        from tests.test_merge_method_and_ask_defaults import _merge_rows

        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh):
            res = merge_pr(REPO, 21, expected_head_sha=SHA)
        self.assertEqual((res["merged"], res["check"], _merges(gh)), (False, "verify_state", []), res)
        self.assertIn("no review was recorded", res["error"])
        from tests._repo_fixtures import _complete
        from tests._repo_fixtures import seed_review
        from tests.test_merge_method_and_ask_defaults import _verify_card

        code, behavior = _verify_card("code"), _verify_card("behavior")
        _complete(code, "pass")
        _complete(behavior, "pass")
        seed_review("t-m", {"code": code, "behavior": behavior}, repository=REPO, head=SHA, change=21,
                    verdicts={"code": "pass", "behavior": "pass"})
        with mock.patch("factonio.repos._run_gh", gh):
            res = merge_pr(REPO, 21, expected_head_sha=SHA)
        self.assertEqual((res["merged"], res["check"], _merges(gh)), (False, "specialist_review", []), res)
        self.assertIn("sdk is stale: run a fresh full Verify of this exact head and base", res["error"])
        self.assertEqual(_merge_rows()[-1]["evidence"]["specialist_review"]["state"], "blocked")
        cards = _round(POLICY, workstream="t-m", builtins={"code": "pass", "behavior": "pass"})
        _finish(cards["sdk"], "pass", "sdk")
        with mock.patch("factonio.repos._run_gh", gh):
            res = merge_pr(REPO, 21, expected_head_sha=SHA)
        self.assertTrue(res["merged"], res)
        evidence = _merge_rows()[-1]["evidence"]["specialist_review"]
        self.assertEqual((evidence["state"], evidence["round_id"], [r["state"] for r in evidence["reviewers"]]),
                         ("pass", res["specialist_review"]["round"]["id"], ["pass", "pending"]))

    def test_publish_and_local_landing_refuse_before_any_push_or_git_update(self):
        from factonio import repos
        from factonio.repos import add_repo, land_change
        from tests._repo_fixtures import _set_repo_field

        with isolated_hermes_home() as home, _git_env():
            fx = PublishFixture(home)
            _set_repo_field("acme-sample", specialist_reviewers=POLICY)
            gh = PublishGh(head=fx.sha)
            with mock.patch("factonio.repos._run_gh", gh):
                res = repos.publish_pr("acme/sample", "feat/x", expected_head_sha=fx.sha, title="t")
            self.assertEqual((res["published"], res["check"], res["pushed"], gh.calls),
                             (False, "specialist_review", False, []), res)
            self.assertIsNone(fx.origin_ref("feat/x"))
            self.assertIn("Specialist review blocks publishing", res["error"])
            repo = _local_git(home, branch="main")
            _git(repo, "checkout", "-q", "-b", "feat/y")
            sha = _commit(repo, {"y.txt": "y\n"}, "feat")
            _git(repo, "checkout", "-q", "main")
            add_repo("local/app", local_path=str(repo))
            _set_repo_field("local-app", specialist_reviewers=POLICY)
            seed_local_verification("local/app", "feat/y", sha, "main")
            base = _git(repo, "rev-parse", "refs/heads/main").strip()
            with mock.patch("factonio.repos._run_gh", _NoGh()):
                landed = land_change("local-app", "feat/y", expected_head_sha=sha, delete_branch=False,
                                     workstream="t-pub")
            self.assertEqual((landed["merged"], landed["check"]), (False, "specialist_review"), landed)
            self.assertIn("specialist review blocks landing", landed["error"])
            self.assertEqual(_git(repo, "rev-parse", "refs/heads/main").strip(), base)

    def test_landing_never_combines_built_ins_and_specialists_of_different_rounds(self):
        from factonio.repos import merge_pr
        from factonio.repos import publish_verify
        from tests._repo_fixtures import _complete
        from tests._repo_fixtures import seed_review
        from tests.test_merge_method_and_ask_defaults import _verify_card

        code, behavior = _verify_card("code"), _verify_card("behavior")
        _complete(code, "pass")
        _complete(behavior, "pass")
        seed_review("t-m", {"code": code, "behavior": behavior}, repository=REPO, head=SHA, change=21,
                    verdicts={"code": "pass", "behavior": "pass"})
        older = publish_verify.read_landing_round(REPO, {"pr_number": 21})  # round A: built-in checks pass, no roster
        code_b = _verify_card("code")
        _complete(code_b, "reject")
        cards = _round(POLICY, workstream="t-m", verify_code_task_id=code_b, builtins={"code": "reject", "behavior": "pass"})
        _finish(cards["sdk"], "pass", "sdk")
        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh), \
                mock.patch.object(publish_verify, "read_landing_round", return_value=older):
            res = merge_pr(REPO, 21, expected_head_sha=SHA)  # a round recorded between the two reads
        self.assertEqual((res["merged"], res["check"], _merges(gh)), (False, "specialist_review", []), res)
        self.assertIn("not the Verify round the built-in checks judged", res["error"])

    def test_local_landing_binds_the_round_of_its_built_in_cards(self):
        from factonio.repos import add_repo, land_change, publish_verify

        with isolated_hermes_home() as home, _git_env():
            repo = _local_git(home, branch="main")
            _git(repo, "checkout", "-q", "-b", "feat/y")
            sha = _commit(repo, {"y.txt": "y\n"}, "feat")
            _git(repo, "checkout", "-q", "main")
            add_repo("local/app", local_path=str(repo))
            from tests._repo_fixtures import _set_repo_field

            _set_repo_field("local-app", specialist_reviewers=POLICY)
            code, behavior = seed_local_verification("local/app", "feat/y", sha, "main")
            older = publish_verify.read_landing_round("local/app", {"branch": "feat/y"})
            cards = _round(POLICY, pr=None, branch="feat/y", head=sha, repo="local/app", slug="local-app",
                           workstream="t-pub", builtins={"code": "pass", "behavior": "pass"})
            _finish(cards["sdk"], "pass", "sdk", head=sha)
            with mock.patch("factonio.repos._run_gh", _NoGh()), \
                    mock.patch.object(publish_verify, "read_landing_round", return_value=older):  # it lands in between
                refused = land_change("local-app", "feat/y", expected_head_sha=sha, delete_branch=False,
                                      workstream="t-pub")
            self.assertEqual((refused["merged"], refused["check"]), (False, "specialist_review"), refused)
            self.assertIn("not the Verify round the built-in checks judged", refused["error"])
            cards = _round(POLICY, pr=None, branch="feat/y", head=sha, repo="local/app", slug="local-app",
                           workstream="t-pub", builtins={"code": "pass", "behavior": "pass"})
            _finish(cards["sdk"], "pass", "sdk", head=sha)
            with mock.patch("factonio.repos._run_gh", _NoGh()):
                landed = land_change("local-app", "feat/y", expected_head_sha=sha, delete_branch=False,
                                     workstream="t-pub")
            self.assertTrue(landed["merged"], landed)
            self.assertEqual(landed["specialist_review"]["state"], "pass")

    def test_specialists_status_refuses_a_bad_branch_target_as_json(self):
        import subprocess
        from tests._repo_fixtures import _cli

        with mock.patch("factonio.repos.specialist_gate.local_tip") as git:
            for argv in (("--branch", "main"), ("--branch", "feat/a", "--base-branch", "feat/a")):
                code, out, _ = _cli()("specialists", "status", REPO, *argv, "--json")
                res = json.loads(out)
                self.assertEqual((code, res["ok"]), (1, False), argv)
                self.assertIn("must differ from the base branch", res["error"])
            git.assert_not_called()
        for exc in (OSError("gone"), subprocess.TimeoutExpired("git", 5)):
            with mock.patch("factonio.repos.specialist_gate.entry_checkout", return_value=Path("/nonexistent")), \
                    mock.patch("factonio.repos.specialist_gate.local_tip", side_effect=exc):
                code, out, _ = _cli()("specialists", "status", REPO, "--branch", "feat/a", "--json")
            res = json.loads(out)
            self.assertEqual((code, res["ok"]), (1, False), exc)
            self.assertIn("could not read refs/heads/feat/a", res["error"])

    def test_specialists_status_cli_reports_the_same_review(self):
        from tests._repo_fixtures import _cli

        cards = _round(POLICY)
        _finish(cards["sdk"], "pass", "sdk")
        code, out, _ = _cli()("specialists", "status", REPO, "--change", "21", "--head-sha", SHA,
                                     "--base-branch", "main", "--json")
        review = json.loads(out)["specialist_review"]
        self.assertEqual((code, review["state"]), (0, "pass"))
        self.assertEqual(set(review), {"state", "reason", "policy_revision", "round", "countersignable",
                                       "failing_reviewer_ids", "countersign_id", "generation", "reviewers", "history"})
        self.assertEqual(set(review["reviewers"][0]), {"id", "name", "role", "state", "verdict", "reason", "findings",
                                                       "model", "card_id", "head_sha", "brief_sha256", "action",
                                                       "controlling_attempt", "attempts"})
        code, out, _ = _cli()("specialists", "status", REPO, "--change", "21", "--json")
        self.assertEqual((code, json.loads(out)["specialist_review"]["state"]), (0, "blocked"))
        code, out, _ = _cli()("specialists", "status", REPO, "--json")
        self.assertEqual((code, json.loads(out)["ok"]), (1, False))


FORGE_CHECKS = [{"kind": "forge_checks", "criterion": "CI concludes success at the published head."}]
FORGE_REVIEW = [{"kind": "forge_review", "criterion": "No unresolved review threads."}]


def _deferring_card(body: str, verdict: str = "pass", *, repo: str = REPO, change: int = 21,
                    branch: str | None = None, head: str = SHA, **meta: Any) -> str:
    """The Behavior handoff binds to the admitted target even when its Card or run says otherwise."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing
    from tests._repo_fixtures import _complete, seed_check, seed_review

    with connect_closing() as conn:
        cards = {kind: kb.create_task(conn, title=f"[verify:{kind}] deferral", body=body, assignee="factonio",
                                      tenant="t-def", skills=[f"factonio:verify-{kind}"]) for kind in ("code", "behavior")}
    seed_review("t-def", cards, repository=repo, head=head, change=None if branch else change, branch=branch,
                verdicts={"code": "pass"})
    seed_check("t-def", cards["behavior"], verdict, **meta)
    _complete(cards["code"], "pass")
    _complete(cards["behavior"], verdict, **meta)
    return cards["behavior"]


def _publish_link(change_id: int = 21, branch: str = "feat/a", head: str = SHA) -> None:
    """A ``published`` ``publish_change`` row linking ``branch`` at ``head`` (base ``main``) to Change ``change_id``."""
    from tests._publication import publication

    publication(repo_slug="acme-sample", phase="publish", why="link", result="published",
                       evidence={"branch": branch, "change_id": change_id, "head_sha": head, "base_branch": "main"})


def _run(name: str, conclusion: str) -> dict[str, Any]:
    return {"__typename": "CheckRun", "name": name, "status": "COMPLETED", "conclusion": conclusion}


class _ContextsGh(FakeGh):
    """`FakeGh` whose PR #21 reports exactly the raw ``contexts`` (``None``: its green ``lint`` SUCCESS default)."""

    def __init__(self, contexts: Any = None) -> None:
        super().__init__()
        self.contexts = contexts

    def __call__(self, args: list[str], **kwargs: Any) -> Any:
        proc = super().__call__(args, **kwargs)
        if args[:2] == ["api", "graphql"] and self.contexts is not None:
            out = json.loads(proc.stdout)
            rollup = out["data"]["repository"]["pullRequest"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]
            rollup["contexts"]["nodes"] = self.contexts
            proc.stdout = json.dumps(out)
        return proc


LOCAL_A = f"- Repository: `{REPO}`\n- Local branch target: `feat/a` (base=`main`, head=`{SHA}`)\n"


class TestLandingEnforcesDeferredCriteria(unittest.TestCase):
    """Every land path applies the owner's store-loss rule before any forge merge call, then the bound Behavior
    Checks' ``deferred_criteria`` to the ``ci_status`` fact before `land_authorization`: `merge_pr` for a GitHub PR and
    the Forge Adapter path. A deferred ``forge_checks`` needs a raw forge SUCCESS; the refusal names the unmet kind or
    the lost store, and nothing reaches `gh pr merge` or the base branch."""

    PR_CARD = f"- Repository: `{REPO}`\n- Pull Request: `{REPO}#21`\n- Expected HEAD SHA: `{SHA}`\n"

    def setUp(self) -> None:
        ask_suite.TestMergePrMethod.setup_repo(self)
        trail.record_transition("start_workstream", workstream="t-def", phase="verify", why="seed", result="spawned")
        _deferring_card(self.PR_CARD)

    def _merge(self, contexts: Any = None, **gate_over: Any) -> tuple[dict[str, Any], FakeGh, Any]:
        from factonio.repos import inspect_pr_gate, merge_pr

        def gate(*args: Any, **kw: Any) -> dict[str, Any]:
            real = inspect_pr_gate(*args, **kw)
            return {**real, **gate_over, "blocker_categories": {**real["blocker_categories"],
                                                                **gate_over.get("blocker_categories", {})}}

        gh = _ContextsGh(contexts)
        with mock.patch("factonio.ledger.landings.previous", return_value=None), \
                mock.patch("factonio.repos._run_gh", gh), mock.patch(f"{PM}.inspect_pr_gate", side_effect=gate), \
                _spy(PM, "land_authorization") as spy:
            res = merge_pr(REPO, 21, expected_head_sha=SHA)
        return res, gh, spy

    def _land_tool(self) -> tuple[dict[str, Any], FakeGh]:
        from factonio.repos import land_change

        gh = _ContextsGh()
        with mock.patch("factonio.repos._run_gh", gh):
            return land_change(REPO, 21, expected_head_sha=SHA), gh

    def _refused(self, res: dict[str, Any], gh: FakeGh, *needles: str) -> None:
        self.assertEqual((res["merged"], res.get("refused"), _merges(gh)), (False, True, []), res)
        for needle in needles:
            self.assertIn(needle, res["error"])

    def test_github_forge_checks_refuses_failed_or_pending_checks_and_lands_on_green(self):
        _deferring_card(self.PR_CARD, deferred_criteria=FORGE_CHECKS)
        for name, checks, status in (("failed", {"passed": ["a"], "failed": ["ci"], "pending": []}, "failing"),
                                     ("pending", {"passed": ["a"], "failed": [], "pending": ["ci"]}, "pending"),
                                     ("none reported", {"passed": [], "failed": [], "pending": []}, "pending")):
            with self.subTest(name):
                res, gh, spy = self._merge(checks=checks)
                self._refused(res, gh, "PR failed merge gate", "forge_checks")
                self.assertEqual(spy.call_args_list[0].kwargs["ci_status"], status)
        res, gh, spy = self._merge()
        self.assertTrue(res["merged"], res)
        self.assertEqual(spy.call_args.kwargs["ci_status"], "green")

    def test_github_forge_checks_needs_a_raw_success_conclusion(self):
        _deferring_card(self.PR_CARD, deferred_criteria=FORGE_CHECKS)
        for conclusion in ("NEUTRAL", "SKIPPED"):  # the Merge Gate passes both
            with self.subTest(conclusion):
                res, gh, spy = self._merge([_run("ci", conclusion)])
                self._refused(res, gh, "forge_checks", "no check concluded SUCCESS")
                self.assertEqual(spy.call_args_list[0].kwargs["ci_status"], "failing")
        for conclusion in ("STALE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "success", "FUTURE_VALUE"):
            with self.subTest(conclusion):
                self._refused(*self._merge([_run("ci", conclusion)])[:2])
        res, gh, _ = self._merge([_run("ci", "NEUTRAL"), _run("lint", "SUCCESS")])  # control: one raw SUCCESS
        self.assertTrue(res["merged"], res)
        self.assertNotIn("_check_conclusions", res.get("gate") or {})

    def test_no_deferral_lands_on_neutral_or_no_checks_as_on_origin_main(self):
        for contexts in ([_run("ci", "NEUTRAL")], [_run("ci", "SUCCESS")], []):
            with self.subTest(contexts=contexts):
                res, gh, _ = self._merge(contexts)
                self.assertEqual((res["merged"], len(_merges(gh))), (True, 1), res)

    def test_corrupt_ledger_refuses_both_land_paths_without_replacing_the_record(self):
        from factonio import ledger

        db = ledger.ledger_path()
        original = db.read_bytes()
        broken = b"not a database" * 100
        db.write_bytes(broken)
        try:
            for path, land in (("merge_pr", lambda: self._merge()[:2]), ("land_change", self._land_tool)):
                with self.subTest(path=path):
                    res, gh = land()
                    self._refused(res, gh, "corrupt")
                    self.assertEqual((res["check"], res["recorded"]), ("record_failed", False), res)
                    self.assertEqual(db.read_bytes(), broken)
        finally:
            db.write_bytes(original)
        self.assertTrue(self._merge()[0]["merged"])

    def test_a_lost_store_refuses_every_change_before_any_merge_and_creates_nothing(self):
        from factonio import ledger

        board, db = Path(os.environ["HERMES_KANBAN_DB"]), ledger.ledger_path()
        saved = db.with_suffix(".saved")
        for name in ("kanban.db", "ledger.db", "both"):
            for path, land in (("merge_pr", lambda: self._merge()[:2]), ("land_change", self._land_tool)):
                with self.subTest(store=name, path=path):
                    if name != "ledger.db":
                        board.unlink()
                    if name != "kanban.db":
                        db.rename(saved)
                    try:
                        res, gh = land()
                        if name == "kanban.db":
                            self._refused(res, gh, "kanban.db is missing; refusing to land any Change")
                            self.assertEqual(res.get("check"), "verify_state", res)
                        else:
                            self._refused(res, gh, "The event ledger is missing.")
                            self.assertEqual((res["check"], res["recorded"]), ("record_failed", False), res)
                        self.assertEqual((board.exists(), db.exists()), (name == "ledger.db", name == "kanban.db"))
                    finally:
                        if saved.exists():
                            saved.replace(db)
                        init_land_stores()
        # Reinitializing the files cannot restore an earlier review's stores.
        self._refused(*self._merge()[:2], "lost or recreated board")
        self.setUp()  # control: a fresh review with intact stores
        res, gh, _ = self._merge()
        self.assertTrue(res["merged"], res)

    def test_a_tracked_change_refuses_once_its_cards_leave_a_readable_board(self):

        board = Path(os.environ["HERMES_KANBAN_DB"])
        from tests._repo_fixtures import seed_checks
        seed_checks("t-pr", {"repo": "acme/sample", "status": "pass", "pr_number": 21, "head_sha": SHA, "target_mode": "pr"})
        self.assertTrue(self._merge()[0]["merged"])  # control: the board still holds its bound cards
        board.unlink()
        init_land_stores()
        res, gh, _ = self._merge()
        self._refused(res, gh, "lost or recreated board", "kanban.db")
        self.assertEqual(res.get("check"), "verify_state", res)

    def test_a_board_recreated_empty_refuses_a_published_local_first_round(self):
        from factonio import trail

        board = Path(os.environ["HERMES_KANBAN_DB"])
        card = _deferring_card(LOCAL_A, branch="feat/a", deferred_criteria=FORGE_CHECKS)
        trail.log_decision("spawn_verify", repo_slug="acme-sample", phase="verify", why="local round", result="spawned",
                           evidence={"pr_number": None, "branch": "feat/a", "base_branch": "main", "head_sha": SHA,
                                     "verify_behavior_task_id": card})
        _publish_link()
        self._refused(*self._merge([])[:2], "forge_checks")  # control: the intact board names the deferred kind
        board.unlink()
        init_land_stores()
        res, gh, _ = self._merge([])
        self._refused(res, gh, "a lost or recreated board", "kanban.db")
        self._refused(*self._merge()[:2], "a lost or recreated board", "kanban.db")

    def test_github_forge_review_refuses_until_the_review_rules_clear(self):
        _deferring_card(self.PR_CARD, deferred_criteria=FORGE_REVIEW)
        for category, item in (("review_threads", "Unresolved review threads (1)"),
                               ("human_approval", "Review decision is CHANGES_REQUESTED"),
                               ("human_approval", "Review decision is REVIEW_REQUIRED")):
            with self.subTest(item):
                res, gh, _ = self._merge(blocker_categories={category: [item]}, blockers=[item])
                self._refused(res, gh, item, "forge_review")
        res, gh, _ = self._merge([])
        self.assertTrue(res["merged"], res)  # forge_review alone never asks for a check

    def test_only_bound_well_formed_cards_count(self):
        _deferring_card(self.PR_CARD.replace("#21", "#22"), change=22, deferred_criteria=FORGE_CHECKS)  # another Change
        _deferring_card(LOCAL_A, branch="feat/a", deferred_criteria=FORGE_CHECKS)  # no published publish_change row links it to #21
        _publish_link(change_id=22)  # the only link names another Change
        _deferring_card(self.PR_CARD)
        res, gh, _ = self._merge([])
        self.assertTrue(res["merged"], res)
        _publish_link()  # once linked to #21 the local-first card binds it
        self._refused(*self._merge([])[:2], "forge_checks")
        _deferring_card(self.PR_CARD, deferred_criteria=[{"kind": "forge_checks", "criterion": " "}])
        res, gh, _ = self._merge()
        self._refused(res, gh, "deferred_criteria is malformed")

    def test_a_pr_card_binds_only_at_the_landed_head(self):
        old = self.PR_CARD.replace(SHA, OTHER)
        self._age(_deferring_card(old, head=OTHER, deferred_criteria=["CI concludes success."]),  # malformed, superseded head
                  _deferring_card(old, head=OTHER, deferred_criteria=FORGE_CHECKS))
        _deferring_card(self.PR_CARD)  # the exact-head re-verification defers nothing
        res, gh, _ = self._merge([])
        self.assertTrue(res["merged"], res)
        card = _deferring_card(self.PR_CARD, deferred_criteria=FORGE_CHECKS)
        self._refused(*self._merge([])[:2], "forge_checks")
        self._archive(card)
        _deferring_card(self.PR_CARD, deferred_criteria=["CI concludes success."])
        self._refused(*self._merge()[:2], "deferred_criteria is malformed")

    def test_a_pr_card_whose_head_is_unknown_stays_bound(self):
        from factonio.repos.land_evidence import bound_deferral

        unstamped = self.PR_CARD.split("- Expected")[0]
        _deferring_card(unstamped, head=OTHER, head_sha=OTHER, deferred_criteria=["x"])  # the run's head is proven superseded
        self.assertEqual(bound_deferral(REPO, {"pr_number": 21}, SHA), frozenset())
        for body, meta in ((self.PR_CARD, {"head_sha": OTHER}),  # the orchestrator stamp wins over the run
                           (unstamped, {}), (unstamped, {"head_sha": SHA.upper()}),
                           (self.PR_CARD.replace(SHA, "not-a-sha"), {"head_sha": OTHER}),  # malformed stamp: unknown
                           (self.PR_CARD + f"- Expected HEAD SHA: `{OTHER}`\n", {})):  # conflicting stamps: unknown
            with self.subTest(body=body, meta=meta):
                card = _deferring_card(body, deferred_criteria=FORGE_REVIEW, **meta)
                self.assertEqual(bound_deferral(REPO, {"pr_number": 21}, SHA), frozenset({"forge_review"}))
                self._archive(card)
        self.assertIsNone(bound_deferral(REPO, {"pr_number": 21}, OTHER))  # at OTHER the malformed card binds

    def test_a_local_branch_card_binds_only_at_the_landed_head_as_before(self):
        from factonio.repos.land_evidence import bound_deferral

        _deferring_card(LOCAL_A.replace(SHA, OTHER), branch="feat/a", head=OTHER, deferred_criteria=["malformed"])
        _deferring_card(LOCAL_A.replace("feat/a", "feat/b"), branch="feat/b", deferred_criteria=FORGE_REVIEW)
        self.assertEqual(bound_deferral(REPO, {"branch": "feat/a"}, SHA), frozenset())
        _deferring_card(LOCAL_A, branch="feat/a", deferred_criteria=FORGE_CHECKS)
        self.assertEqual(bound_deferral(REPO, {"branch": "feat/a"}, SHA.upper()), frozenset({"forge_checks"}))
        self.assertIsNone(bound_deferral(REPO, {"branch": "feat/a"}, OTHER))

    def test_a_published_local_card_binds_only_at_the_landed_head(self):
        from factonio import trail
        from factonio.repos.land_evidence import bound_deferral, land_store_refusal

        old_local = LOCAL_A.replace(SHA, OTHER)
        _deferring_card(old_local, branch="feat/a", head=OTHER, deferred_criteria=["forge_review"])
        _publish_link(head=OTHER)
        _deferring_card(self.PR_CARD)
        self.assertEqual(bound_deferral(REPO, {"pr_number": 21}, SHA), frozenset())
        self.assertIsNone(bound_deferral(REPO, {"pr_number": 21}, OTHER))  # at its own head it still binds
        res, gh, _ = self._merge([])
        self.assertEqual((res["merged"], len(_merges(gh))), (True, 1), res)  # the old head blocks nothing
        trail.log_decision("spawn_verify", repo_slug="acme-sample", phase="verify", why="local round", result="spawned",
                           evidence={"pr_number": None, "branch": "feat/a", "base_branch": "main", "head_sha": OTHER})
        self.assertIsNone(land_store_refusal(REPO, {"pr_number": 21}))  # store loss stays broad: the card counts

    def test_an_older_published_local_card_never_relaxes_a_current_requirement(self):
        _deferring_card(LOCAL_A.replace(SHA, OTHER), branch="feat/a", head=OTHER, deferred_criteria=[{"kind": "forge_checks", "criterion": "\x00"}])
        _publish_link(head=OTHER)
        _deferring_card(self.PR_CARD, deferred_criteria=FORGE_CHECKS)
        res, gh, _ = self._merge([])
        self._refused(res, gh, "forge_checks")
        self.assertNotIn("malformed", res["error"])
        res, gh, _ = self._merge()
        self.assertTrue(res["merged"], res)

    def test_a_malformed_published_local_card_at_the_landed_head_refuses_beside_a_pass(self):
        _deferring_card(LOCAL_A, branch="feat/a", deferred_criteria=None)  # explicit null at the landed head
        _publish_link()
        _deferring_card(self.PR_CARD, deferred_criteria=FORGE_CHECKS)  # a clean pass at the same head
        self._refused(*self._merge()[:2], "deferred_criteria is malformed")

    @staticmethod
    def _age(*cards: str) -> None:
        """Make ``cards`` older than every other card, as a superseded head's round is."""
        with closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
            conn.executemany("UPDATE tasks SET created_at = created_at - 3600 WHERE id = ?", [(c,) for c in cards])

    @staticmethod
    def _archive(*cards: str) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            for card in cards:
                assert kb.archive_task(conn, card), card

    def test_forge_adapter_forge_checks_needs_raw_success_and_refuses_a_lost_store(self):
        from factonio.adapters.forges.gitlab import GitLabForgeAdapter, check_from_job
        from factonio.foundation.ports import ChangeState, LandResult
        from factonio.foundation.vocabulary import PAUSE_HOLD_KEY_PREFIX
        from factonio.repos import add_repo, land_change
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        add_repo("https://gitlab.com/grp/svc", local_path=str(_local_git(self.home, "gl")), clone=False,
                 inspect_remote=False)
        mr = "- Repository: `grp/svc`\n- Pull Request: `grp/svc#3`\n"
        _deferring_card(mr, repo="grp/svc", change=3, deferred_criteria=FORGE_CHECKS)

        def land(*jobs: tuple[str, str, bool]) -> tuple[dict[str, Any], Any]:
            checks = tuple(check_from_job({"name": n, "status": st, "allow_failure": opt}, SHA) for n, st, opt in jobs)
            live = ChangeState(forge="gitlab", change_id=3, state="open", head_sha=SHA, head_branch="f",
                               base_branch="main", mergeable=True, approved=True, checks=checks)
            landed = LandResult(ok=True, change_id=3, method="squash", merged=True, landed_sha="c" * 40)
            with mock.patch.object(GitLabForgeAdapter, "inspect_change", return_value=live), \
                    mock.patch("factonio.repos.pr_gate._local_gates", return_value=(None, None, None)), \
                    mock.patch("factonio.ledger.landings.previous", return_value=None), \
                    mock.patch.object(GitLabForgeAdapter, "land_change", return_value=landed) as lands:
                res = land_change("grp-svc", 3, expected_head_sha=SHA, check_trunk_drift=False, delete_branch=False)
            return res, lands

        for jobs in ((("ci", "skipped", False),), (("ci", "failed", True),), (("ci", "manual", True),)):
            with self.subTest(jobs=jobs):
                res, lands = land(*jobs)
                self.assertEqual((res["merged"], res["refused"], lands.call_count), (False, True, 0), res)
                self.assertIn("forge_checks: no check concluded SUCCESS", res["error"])
        res, lands = land(("ci", "skipped", False), ("lint", "success", False))
        self.assertEqual((res["merged"], lands.call_count), (True, 1), res)
        self.assertNotIn("_check_conclusions", res["gate"])
        with connect_closing() as conn:
            kb.create_task(conn, title="hold", tenant="t-def", idempotency_key=f"{PAUSE_HOLD_KEY_PREFIX}d_lost")
        res, lands = land(("lint", "success", False))
        self.assertEqual((res.get("blocked_by"), lands.call_count), ("state_unknown", 0), "a pause the Trail lost")
        board = Path(os.environ["HERMES_KANBAN_DB"])
        board.unlink()
        res, lands = land(("lint", "success", False))
        self.assertEqual((res["merged"], res["refused"], lands.call_count), (False, True, 0), res)
        self.assertIn("kanban.db is missing", res["error"])
        self.assertFalse(board.exists(), "a land read path created kanban.db")

    def test_a_local_branch_with_any_deferral_never_lands_and_its_base_stays(self):
        from factonio.repos import add_repo, land_change

        repo = _local_git(self.home, branch="main")
        with _git_env():
            _git(repo, "checkout", "-q", "-b", "feat/d")
            sha = _commit(repo, {"d.txt": "d\n"}, "feat")
            _git(repo, "checkout", "-q", "main")
        add_repo("local/dapp", local_path=str(repo))
        seed_local_verification("local/dapp", "feat/d", sha, "main", workstream="t-def")
        base = _git(repo, "rev-parse", "refs/heads/main").strip()
        card = _deferring_card(f"- Repository: `local/dapp`\n- Local branch target: `feat/d` (base=`main`, head=`{sha}`)\n",
                               repo="local/dapp", branch="feat/d", head=sha, deferred_criteria=FORGE_REVIEW)
        with mock.patch("factonio.repos._run_gh", _NoGh()), _git_env():
            res = land_change("local-dapp", "feat/d", expected_head_sha=sha, delete_branch=False, workstream="t-def")
        self.assertEqual((res["merged"], res["refused"]), (False, True), res)
        self.assertIn("forge_review", res["error"])
        self.assertEqual(_git(repo, "rev-parse", "refs/heads/main").strip(), base)
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            self.assertTrue(kb.archive_task(conn, card))
        with mock.patch("factonio.repos._run_gh", _NoGh()), _git_env():
            res = land_change("local-dapp", "feat/d", expected_head_sha=sha, delete_branch=False, workstream="t-def")
        self.assertEqual((res["merged"], res["refused"]), (False, True), res)
        self.assertIn("forge_review", res["error"], "archiving a Card cannot remove its recorded deferral")
        self.assertEqual(_git(repo, "rev-parse", "refs/heads/main").strip(), base)


if __name__ == "__main__":
    unittest.main()
