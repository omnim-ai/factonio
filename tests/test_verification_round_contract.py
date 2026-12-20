"""One rule for same-head Verification rounds: round order, target binding and gate parity (isolated stores)."""

from __future__ import annotations

import json
import os
import unittest
from typing import Any, Optional
from unittest import mock

from tests._env import isolated_hermes_home
from tests._repo_fixtures import PublishFixture, _complete, _git_env, known_workstream
from tests.test_merge_method_and_ask_defaults import REPO, SHA, FakeGh, _cli, _register, _spawn_row

PANEL = "vp_aaaaaaaaaa"
BRANCH = "feat/x"
OTHER = "b" * 40


def _card(kind: str, sha: str, *, local: bool, panel: Optional[str] = None, vendor: str = "", ws: str = "t-m") -> str:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    known_workstream(ws)
    target = f"@{BRANCH}" if local else "#21"
    body = f"- Repository: `{REPO}`\n- Expected HEAD SHA: `{sha}`\n"
    if local:
        body += f"- Local branch target: `{BRANCH}` (base=`main`, head=`{sha}`)\n"
    if panel:
        body += f"- Verification panel: `{panel}` (rigor=`high`, vendor=`{vendor}`, model=`m`)\n"
    with connect_closing() as conn:
        return kb.create_task(conn, title=f"[verify:{kind}] {REPO}{target}", body=body, assignee="factonio",
                              tenant=ws, skills=[f"factonio:verify-{kind}"])


def standard(sha: str, code: Optional[str], behavior: Optional[str], *, local: bool = False, ws: str = "t-m",
             spawn: bool = True, missing_behavior: bool = False) -> dict[str, str]:
    """One standard round (spawn row first, then its cards); ``None`` verdict leaves that card running."""
    ids = {"code": _card("code", sha, local=local, ws=ws),
           "behavior": "t_missing0" if missing_behavior else _card("behavior", sha, local=local, ws=ws)}
    if spawn:
        _spawn_row(workstream=ws, **_target(sha, local), rigor="standard", blackbox_mode="full",
                   verify_code_task_id=ids["code"], verify_behavior_task_id=ids["behavior"])
    for kind, verdict in (("code", code), ("behavior", behavior)):
        if verdict is not None and not (kind == "behavior" and missing_behavior):
            _complete(ids[kind], verdict, head_sha=sha)
    return ids


def panel(sha: str, verdicts: tuple[str, str] = ("reject", "pass"), *, local: bool = False,
          panel_id: str = PANEL) -> list[str]:
    """A complete two-vendor panel round: lane ``i`` Code Check gets ``verdicts[i]``, every Behavior Check passes."""
    lanes, ids = [], []
    for vendor, verdict in zip(("openai", "anthropic"), verdicts, strict=True):
        code = _card("code", sha, local=local, panel=panel_id, vendor=vendor)
        check = _card("behavior", sha, local=local, panel=panel_id, vendor=vendor)
        _complete(code, verdict, head_sha=sha)
        _complete(check, "pass", head_sha=sha)
        lanes.append({"verify_code_task_id": code, "verify_behavior_task_id": check, "vendor": vendor})
        ids += [code, check]
    _spawn_row(**_target(sha, local), rigor="high", panel_id=panel_id, panel_lanes=lanes, blackbox_mode="full",
               verify_code_task_id=lanes[0]["verify_code_task_id"],
               verify_behavior_task_id=lanes[0]["verify_behavior_task_id"])
    return ids


def _target(sha: str, local: bool) -> dict[str, Any]:
    if local:
        return {"pr_number": None, "target_mode": "local", "branch": BRANCH, "base_branch": "main", "head_sha": sha}
    return {"target_mode": "pr", "head_sha": sha}


def pr_outcome(head: str = SHA):
    from factonio.repos.publish_verify import verify_state_outcome

    return verify_state_outcome(REPO, 21, head_sha=head)


def local_outcome(sha: str):
    from factonio.repos.publish_verify import local_verify_outcome

    return local_verify_outcome(REPO, BRANCH, sha, "main", None)


class _Stores(unittest.TestCase):
    def setUp(self) -> None:
        ctx = isolated_hermes_home(stores=True)
        self.home = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        _register(self.home, checkout=False)


class TestRoundOrder(_Stores):
    def test_pure_tier_selection_and_combination(self) -> None:
        from factonio.verification.land_gate import VerifyOutcome
        from factonio.verification.round_outcome import combine_tier_outcomes
        from factonio.verification.verify_rounds import deciding_rounds, round_tier

        def row(rid: str, head: Optional[str], **ev: Any) -> dict[str, Any]:
            return {"id": rid, "evidence": {"head_sha": head, **ev}}

        rows = [row("s2", SHA), row("p1", SHA.upper(), panel_id=PANEL), row("s1", SHA), row("x", OTHER, panel_id="vp_o")]
        self.assertEqual([r["id"] for r in deciding_rounds(rows)], ["p1", "s2"])
        self.assertEqual([r["id"] for r in deciding_rounds([row("h", None), row("p", SHA, panel_id=PANEL)])],
                         ["p", "h"], "a headless round never hides a panel at the recorded head")
        self.assertEqual([round_tier(e) for e in ({"rigor": "high"}, {"panel_id": ""}, {"panel_lanes": [{}]}, {})],
                         ["malformed", "malformed", "malformed", "standard"])
        panel_fail = VerifyOutcome("panel", panel_id=PANEL, panel_consensus="reject", panel_round="reject")
        card_fail = VerifyOutcome("card", verdicts={"t_c": "reject"}, workstreams=("t-m",))
        both = combine_tier_outcomes([panel_fail, card_fail])
        self.assertEqual((both.refusal, both.panel_id, both.failing_card_ids, both.panel_round),
                         ("panel; card", PANEL, ["t_c"], "reject"))
        clear = combine_tier_outcomes([VerifyOutcome(None, panel_round="pass"), VerifyOutcome(None)])
        self.assertEqual((clear.refusal, clear.panel_round), (None, "pass"))
        held = combine_tier_outcomes([panel_fail, VerifyOutcome("incomplete")])
        self.assertFalse(held.countersignable)

    def test_a_complete_standard_rerun_replaces_the_earlier_round_and_not_the_reverse(self) -> None:
        old = standard(SHA, "pass", "inconclusive")
        standard(SHA, "pass", "pass")
        self.assertIsNone(pr_outcome().refusal)
        new = standard(SHA, "reject", "pass")
        outcome = pr_outcome()
        self.assertEqual(outcome.failing_card_ids, [new["code"]])
        self.assertNotIn(old["behavior"], outcome.failing_card_ids)

    def test_a_standard_pass_never_replaces_a_panel_and_a_panel_pass_never_hides_a_standard_failure(self) -> None:
        panel(SHA)
        standard(SHA, "pass", "pass")
        outcome = pr_outcome()
        self.assertIn(PANEL, str(outcome.refusal))
        self.assertEqual((outcome.panel_id, outcome.failing_card_ids), (PANEL, []))
        failing = standard(SHA, "pass", "reject")
        both = pr_outcome()
        self.assertEqual((both.panel_id, both.failing_card_ids), (PANEL, [failing["behavior"]]))
        panel(SHA, ("pass", "pass"), panel_id="vp_bbbbbbbbbb")
        only_cards = pr_outcome()
        self.assertEqual((only_cards.panel_id, only_cards.failing_card_ids, only_cards.panel_round),
                         (None, [failing["behavior"]], "pass"))

    def test_recency_is_round_creation_not_lane_completion(self) -> None:
        first = {"code": _card("code", SHA, local=False), "behavior": _card("behavior", SHA, local=False)}
        _spawn_row(**_target(SHA, False), rigor="standard", verify_code_task_id=first["code"],
                   verify_behavior_task_id=first["behavior"])
        standard(SHA, "pass", "pass")  # the later round finishes first
        _complete(first["code"], "reject", head_sha=SHA)
        _complete(first["behavior"], "reject", head_sha=SHA)
        self.assertIsNone(pr_outcome().refusal)

    def test_incomplete_or_active_newest_round_blocks_and_is_never_countersignable(self) -> None:
        standard(SHA, "pass", "pass")
        standard(SHA, "pass", None)
        running = pr_outcome()
        self.assertIn("pending", str(running.refusal))
        self.assertFalse(running.countersignable)

    def test_a_missing_lane_never_borrows_an_earlier_rounds_card(self) -> None:
        standard(SHA, "pass", "pass")
        standard(SHA, "pass", None, missing_behavior=True)
        missing = pr_outcome()
        self.assertIn("t_missing0", str(missing.refusal))
        self.assertFalse(missing.countersignable)

    def test_more_than_500_unrelated_rows_never_hide_the_panel(self) -> None:
        from factonio import trail

        panel(SHA)
        for n in range(501):
            trail.log_decision("spawn_verify", workstream="t-x", repo_slug="acme-sample", phase="verify", why="other",
                               evidence={"pr_number": 900 + n, "head_sha": SHA}, result="spawned")
        standard(SHA, "pass", "pass")
        self.assertEqual(pr_outcome().panel_id, PANEL)

    def test_a_malformed_high_rigor_round_never_downgrades_to_standard(self) -> None:
        ids = standard(SHA, "pass", "pass", spawn=False)
        _spawn_row(**_target(SHA, False), rigor="high", verify_code_task_id=ids["code"],
                   verify_behavior_task_id=ids["behavior"])
        outcome = pr_outcome()
        self.assertIn("high rigor without a valid panel id", str(outcome.refusal))
        self.assertFalse(outcome.countersignable)

    def test_local_rerun_replaces_only_its_own_tier_and_names_only_the_new_failure(self) -> None:
        with _git_env():
            fx = PublishFixture(self.home, verified_base=None)
            standard(fx.sha, "pass", "reject", local=True)
            standard(fx.sha, "pass", "pass", local=True)
            self.assertIsNone(local_outcome(fx.sha).refusal)
            latest = standard(fx.sha, "reject", "pass", local=True)
            self.assertEqual(local_outcome(fx.sha).failing_card_ids, [latest["code"]])
            standard(fx.sha, "pass", None, local=True, missing_behavior=True)
            missing = local_outcome(fx.sha)
            self.assertIn("t_missing0", str(missing.refusal))
            self.assertFalse(missing.countersignable)


class TestTargetBinding(_Stores):
    def test_a_newer_round_at_another_head_never_clears_this_head(self) -> None:
        panel(SHA)
        standard(OTHER, "pass", "pass")
        outcome = pr_outcome()
        self.assertIsNotNone(outcome.refusal)
        self.assertIn(OTHER, str(outcome.refusal))
        self.assertFalse(outcome.countersignable)

    def test_rounds_of_another_workstream_still_decide_the_change(self) -> None:
        panel(SHA)
        standard(SHA, "pass", "pass", ws="t-elsewhere")
        self.assertEqual(pr_outcome().panel_id, PANEL)

    def test_another_changes_rounds_never_supply_a_replacement(self) -> None:
        panel(SHA)
        ids = standard(SHA, "pass", "pass", spawn=False)
        _spawn_row(pr_number=22, **_target(SHA, False), rigor="standard", verify_code_task_id=ids["code"],
                   verify_behavior_task_id=ids["behavior"])
        self.assertEqual(pr_outcome().panel_id, PANEL)

    def test_local_panel_and_standard_failures_form_one_failing_set(self) -> None:
        with _git_env():
            fx = PublishFixture(self.home, verified_base=None)
            panel(fx.sha, ("pass", "pass"), local=True)
            failing = standard(fx.sha, "inconclusive", "pass", local=True)
            outcome = local_outcome(fx.sha)
            self.assertEqual((outcome.panel_id, outcome.failing_card_ids, outcome.panel_round),
                             (None, [failing["code"]], "pass"))
            panel(fx.sha, local=True, panel_id="vp_cccccccccc")
            both = local_outcome(fx.sha)
            self.assertEqual((both.panel_id, both.failing_card_ids), ("vp_cccccccccc", [failing["code"]]))


class TestGateParity(_Stores):
    def _gate(self, *argv: str) -> tuple[int, dict[str, Any]]:
        rc, raw, err = _cli("change-gate", REPO, "21", *argv, "--json")
        return rc, json.loads(raw or err)

    def test_change_gate_tool_stack_and_recorded_gate_agree_on_the_verify_barrier(self) -> None:
        from factonio import trail
        from factonio.entrypoints.agent_tools import _tool_change_gate

        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh):
            standard(SHA, "pass", "pass")
            rc, ready = self._gate()
            self.assertEqual((rc, ready["ready_to_merge"], ready["blockers"]), (0, True, []))
            panel(SHA)
            standard(SHA, "pass", "pass")
            rc, gate = self._gate()
            self.assertEqual((rc, gate["ok"], gate["ready_to_merge"], gate["head_sha"]), (1, True, False, SHA))
            self.assertIn(f"panel {PANEL}", " ".join(gate["blockers"]))
            self.assertEqual(gate["checks"], ready["checks"], "the forge facts stay as inspected")
            tool = _tool_change_gate({"repo": REPO, "change_id": 21})
            self.assertEqual((tool["ready_to_merge"], tool["blockers"]), (False, gate["blockers"]))
            stack = _tool_change_gate({"repo": REPO, "stack_change_ids": [21]})
            self.assertEqual((stack["ready_to_merge"], stack["contiguous_ready_run"]), (False, []))
            rc, text, _ = _cli("change-gate", REPO, "21")
            self.assertEqual(rc, 1)
            self.assertIn("BLOCKED", text)
        rows = [r for r in trail.query_decisions(limit=50) if r["decision"] == "change_gate"]
        self.assertEqual(rows[0]["result"], "blocked")
        self.assertIn(PANEL, rows[0]["why"])
        self.assertFalse([c for c in gh.calls if c[:2] == ["pr", "merge"]])

    def test_a_worker_countersign_of_the_known_panel_is_refused_without_mutation(self) -> None:
        from factonio import trail

        panel(SHA)
        before = len(trail.query_decisions(limit=500))
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
            rc, raw, err = _cli("countersign", REPO, "21", "--expected-head-sha", SHA, "--panel", PANEL,
                                "--why", "accept", "--confirm", "--json")
        self.assertNotEqual(rc, 0)
        self.assertIn("owner", (raw + err).lower())
        self.assertEqual(len(trail.query_decisions(limit=500)), before)
        self.assertFalse([r for r in trail.query_decisions(limit=500) if r["decision"] == "countersign_rejection"])


if __name__ == "__main__":
    unittest.main()
