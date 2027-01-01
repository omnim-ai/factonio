"""An equivalent Verify request gets the active round back; anything else starts a round or is refused."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home, write_spec
from tests._mechanical_verify import _feature_repo, _register_repo, change_base_stub, skipped_mechanical_verify
from tests.test_verify_identity import HEAD, LANE, MODEL, POLICY, TARGET
from tests._repo_fixtures import _complete
from tests.test_verify_panel import SPECIALISTS, TWO_VENDORS, _cli, _get_task, _register, _set_repo_field, _tools

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import rounds as r

WS = "t-reuse"
KEY = r.review_key(TARGET, POLICY)
PAIR: dict[str, Any] = {"review_key": KEY, "verify_code_task_id": "c", "verify_behavior_task_id": "b", "specialists": {
    "reviewers": [{"id": "maint", "card_id": "s", "start_error": None}]}}
HIGH = dataclasses.replace(POLICY, rigor="high", lanes=(LANE, LANE), specialists=())
PANEL: dict[str, Any] = {"review_key": r.review_key(TARGET, HIGH), "panel_id": "vp_1", "panel_lanes": [
    {"verify_code_task_id": "c", "verify_behavior_task_id": "b"},
    {"verify_code_task_id": "c2", "verify_behavior_task_id": "b2"}]}
PHASES = {"c": "verify-code", "b": "verify-behavior", "s": "verify-specialist"}


def _card(card_id: str, status: str = "ready", **over: Any) -> r.RoundCard:
    facts: dict[str, Any] = {
        "phase": PHASES[card_id[0]], "repo": "Acme/svc", "unit": None, "change": 7, "branch": None, "base_branch": None,
        "head_sha": HEAD, "panel_id": None, "reviewer": "maint" if card_id[0] == "s" else None}
    return r.RoundCard(id=card_id, status=status, **{**facts, **over})


def _decide(rounds: list[r.RoundRecord], *cards: r.RoundCard, target: r.ReviewTarget = TARGET,
            policy: r.ReviewPolicy = POLICY, revision: Optional[str] = None) -> r.RoundDecision:
    return r.decide_round(target, policy, revision, rounds, {c.id: c for c in cards})


def _round(decision_id: str = "d_1", evidence: Any = PAIR, ids: tuple[str, ...] = ("c", "b", "s"),
           superseded: bool = False, slug: str = "acme-svc") -> r.RoundRecord:
    if {"verify_code_task_id", "panel_lanes"} & evidence.keys():
        evidence = {"pr_number": TARGET.change, "branch": None, **evidence}  # a round of this request records its target
    return r.RoundRecord(decision_id, slug, superseded, evidence, ids, TARGET.workstream)


class TestDecideRound(unittest.TestCase):
    """The pure create / reuse / refuse decision."""

    def _refused(self, needle: str, decision: r.RoundDecision) -> None:
        self.assertIsNone(decision.reuse)
        self.assertIn(needle, str(decision.refusal))

    def test_verify_reuse_progress_any_active_card_returns_the_whole_round(self):
        one = _round()
        for states in (("ready", "todo", "blocked"), ("done", "running", "done"), ("done", "done", "triage")):
            cards = [_card(i, s) for i, s in zip("cbs", states, strict=True)]
            self.assertEqual(_decide([one], *cards), r.RoundDecision(reuse=one), states)
        noise = _round("d_2", {"review_key": "rk1_other"}, ("c9",))
        self.assertIs(_decide([one, noise], *map(_card, ("c", "b", "s", "c9"))).reuse, one)

    def test_verify_reuse_restart_nothing_active_or_a_superseded_round_creates(self):
        create = r.RoundDecision()
        self.assertEqual(_decide([]), create)
        self.assertEqual(_decide([_round()], _card("c", "done"), _card("b", "archived"), _card("s", "cancelled")), create)
        live = [_card(i) for i in "cbs"]
        self.assertEqual(_decide([_round(superseded=True)], *live), create)
        unpinned = dataclasses.replace(TARGET, head_sha=None)
        self.assertEqual(_decide([_round()], *live, target=unpinned), create)
        self.assertEqual(_decide([_round()], *live, policy=dataclasses.replace(POLICY, has_ui=True)), create)
        # The newest round decides whether creation is unknown; an older one without Cards is history.
        gone, ended = _round("d_0", ids=("c0",)), _round("d_1")
        self.assertEqual(_decide([gone, ended], _card("c", "done")), create)
        self._refused("round d_0 is recorded for this request but none of its Cards", _decide([ended, gone], _card("c", "done")))

    def test_verify_reuse_failure_an_active_round_that_is_not_whole_is_refused(self):
        code, behavior, specialist = _card("c", "running"), _card("b"), _card("s")
        gaps = {
            "Card b is not on the board": [code, specialist],
            "Card b is archived": [code, _card("b", "archived"), specialist],
            "Card s is cancelled": [code, behavior, _card("s", "cancelled")],
            "Card b is not the verify-behavior Card": [code, _card("b", phase="verify-code"), specialist],
            "Card s is not the verify-specialist Card": [code, behavior, _card("s", reviewer="sec")],
        }
        for needle, cards in gaps.items():
            self._refused(needle, _decide([_round()], *cards))
        for over in ({"unit": "u1"}, {"change": 8}, {"branch": "x"}, {"repo": "acme/other"}, {"base_branch": "dev"},
                     {"head_sha": "c" * 40}, {"head_sha": None}, {"panel_id": "vp_9"}):
            self._refused("Card b is not the", _decide([_round()], code, _card("b", **over), specialist))
        self._refused("rounds d_1, d_2 are both active", _decide(
            [_round(), _round("d_2", ids=("c2",))], code, behavior, specialist, _card("c2")))

    def test_verify_reuse_failure_a_malformed_roster_is_refused(self):
        cards = [_card(i) for i in "cbs"]
        rosters: list[Any] = ["x", {}, {"reviewers": ["x"]}, {"reviewers": []},
                              {"reviewers": [{"id": "sec", "card_id": "s"}]}]
        for evidence in ({**PAIR, "verify_behavior_task_id": "c"}, *({**PAIR, "specialists": s} for s in rosters)):
            self._refused("its recorded roster is malformed", _decide([_round(evidence=evidence)], *cards))
        absent = {**PAIR, "verify_behavior_task_id": None}
        self._refused("verify-behavior Card (none recorded) is not on", _decide([_round(evidence=absent)], *cards))
        unexplained = {**PAIR, "specialists": {"reviewers": [{"id": "maint", "card_id": None, "start_error": None}]}}
        self._refused("verify-specialist Card (none recorded)", _decide([_round(evidence=unexplained)], *cards))

    def test_verify_reuse_failure_a_recorded_start_failure_is_returned_as_recorded(self):
        gap = _round(evidence={**PAIR, "specialists": {"reviewers": [
            {"id": "maint", "card_id": None, "start_error": "RuntimeError: x"}]}}, ids=("c", "b"))
        self.assertIs(_decide([gap], _card("c"), _card("b", "done")).reuse, gap)

    def test_verify_reuse_progress_earned_code_only_has_no_behavior_check(self):
        policy = dataclasses.replace(POLICY, lanes=(r.ReviewLane(MODEL, None),), specialists=())
        evidence = {"review_key": r.review_key(TARGET, policy), "verify_code_task_id": "c", "verify_behavior_task_id": None}
        self.assertIsNotNone(_decide([_round(evidence=evidence, ids=("c",))], _card("c"), policy=policy).reuse)
        extra = _round(evidence={**evidence, "verify_behavior_task_id": "b"}, ids=("c",))
        self._refused("Card b is not on the board", _decide([extra], _card("c"), policy=policy))

    def test_verify_reuse_progress_asymmetric_panel_checks_each_single_role_lane(self):
        code_lane, beh_lane = r.ReviewLane(MODEL, None), r.ReviewLane(None, MODEL)
        asym = dataclasses.replace(POLICY, rigor="high", lanes=(code_lane, code_lane, beh_lane), specialists=())
        evidence: dict[str, Any] = {
            "review_key": r.review_key(TARGET, asym),
            "panel_id": "vp_1",
            "panel_lanes": [
                {"verify_code_task_id": "c", "verify_behavior_task_id": None},
                {"verify_code_task_id": "c2", "verify_behavior_task_id": None},
                {"verify_code_task_id": None, "verify_behavior_task_id": "b"},
            ],
            "expected_lane_ids": ["c", "c2", "b"],
        }
        ids = ("c", "c2", "b")
        cards = [_card("c", "done", panel_id="vp_1"), _card("c2", "running", panel_id="vp_1"), _card("b", panel_id="vp_1")]
        one = _round(evidence=evidence, ids=ids)
        self.assertIs(_decide([one], *cards, policy=asym).reuse, one)
        self._refused("Card b is not on the board", _decide([one], *cards[:2], policy=asym))
        self._refused("Card c2 is not the", _decide([one], cards[0], _card("c2", phase="verify-behavior", panel_id="vp_1"), cards[2], policy=asym))

    def test_verify_reuse_progress_every_panel_position_is_checked(self):
        ids = ("c", "b", "c2", "b2")
        cards = [_card(i, "done", panel_id="vp_1") for i in ids[:3]] + [_card("b2", panel_id="vp_1")]
        one = _round(evidence=PANEL, ids=ids)
        self.assertIs(_decide([one], *cards, policy=HIGH).reuse, one)
        self._refused("Card c2 is not on the board", _decide([one], *cards[:2], cards[3], policy=HIGH))
        self._refused("Card c is not the", _decide([one], _card("c", panel_id="vp_2"), *cards[1:], policy=HIGH))
        for lanes in (None, PANEL["panel_lanes"][:1]):
            self._refused("malformed", _decide([_round(evidence={**PANEL, "panel_lanes": lanes}, ids=ids)], *cards, policy=HIGH))

    def test_verify_reuse_restart_a_round_on_another_policy_revision_is_other_work(self):
        def on(revision: Any, decision_id: str, **kw: Any) -> r.RoundRecord:
            return _round(decision_id, {**PAIR, "specialists": {**PAIR["specialists"], "policy_revision": revision}}, **kw)

        live = [_card(i) for i in ("c", "b", "s", "c2")]
        old = on("1" * 64, "d_1")
        self.assertIs(_decide([old], *live[:3], revision="1" * 64).reuse, old)
        for revision in ("2" * 64, None):
            self.assertEqual(_decide([old], *live[:3], revision=revision), r.RoundDecision(), revision)
        newer = on("2" * 64, "d_2", ids=("c2",))
        self.assertEqual(_decide([old, newer], *live[:3], _card("c2", "done"), revision="2" * 64), r.RoundDecision())
        self.assertEqual(_decide([on("2" * 64, "d_0", ids=("c0",)), old], *live[:3], revision="1" * 64).reuse, old)
        self._refused("its recorded roster is malformed", _decide([_round()], *live[:3], revision="1" * 64))

    def test_verify_reuse_failure_an_active_round_the_merge_gate_no_longer_reads_is_refused(self):
        one, cards = _round(), [_card(i) for i in "cbs"]
        subject = {"pr_number": 7, "branch": None}
        needle = "round d_1 is active for this request but the newer round d_2 decides the Merge Gate for this target; let"
        for evidence in (subject, {**subject, "unit": None}, {**subject, "review_key": "rk1_other", "head_sha": "c" * 40}):
            self._refused(needle, _decide([one, _round("d_2", evidence, ())], *cards))
        self._refused("newer round d_3 decides", _decide([one, _round("d_2", subject, ()), _round("d_3", subject, ())], *cards))
        for other in (_round("d_2", subject, (), superseded=True), _round("d_2", subject, (), slug="other"),
                      _round("d_2", {**subject, "unit": "u1"}, ()), _round("d_2", {**subject, "pr_number": 8}, ()),
                      _round("d_2", {"pr_number": None, "branch": "feat"}, ())):
            self.assertIs(_decide([one, other], *cards).reuse, one, other)
        self.assertIs(_decide([_round("d_0", subject, ()), one], *cards).reuse, one)

    def test_verify_reuse_failure_recorded_facts_and_the_decision_cannot_change_once_read(self):
        for value in (_round(), _card("c"), r.RoundDecision()):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(value, dataclasses.fields(value)[0].name, "changed")

    def test_verify_reuse_failure_a_live_card_of_no_keyed_round_is_ambiguous_only_on_the_same_target(self):
        for rounds in ([], [_round(evidence={})], [_round(evidence={"review_key": "rk0_old"})]):
            self._refused("Card c on the same target", _decide(rounds, _card("c")))
        self._refused("Card c on the same target", _decide([], _card("c", head_sha=None)))
        self._refused("Card b, c on", _decide([], _card("c"), _card("b")))
        for clear in (_card("c", "done"), _card("c", change=8), _card("c", unit="u1"), _card("c", head_sha="c" * 40),
                      _card("c", panel_id="vp_1")):
            self.assertEqual(_decide([], clear), r.RoundDecision(), clear)
        self.assertEqual(_decide([], _card("c"), policy=HIGH), r.RoundDecision())
        self._refused("Card c on", _decide([], _card("c", panel_id="vp_1"), policy=HIGH))
        self._refused("Card s on", _decide([], _card("s"), policy=HIGH))


def _rows() -> list[dict[str, Any]]:
    from factonio import ledger
    return [dict(id=e.data["round_id"], evidence=e.data) for e in ledger.read(WS) if e.type == "round.opened"]


def _board() -> dict[str, str]:
    """Every Card on the board and its status."""
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        return {row[0]: row[1] for row in conn.execute("SELECT id, status FROM tasks ORDER BY rowid")}


def _sql(statement: str, *params: Any) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        conn.execute(statement, params)
        conn.commit()


def _cards(res: dict[str, Any]) -> list[str]:
    return [*res["spawned_cards"], *res.get("specialist_cards", [])]


def _created(res: dict[str, Any]) -> dict[str, Any]:
    """``res`` without what a replay may change, or the tool alone adds (``state``)."""
    return {k: v for k, v in res.items() if k not in ("round_reused", "subscribed", "state")}


def _tool(**args: Any) -> dict[str, Any]:
    handler = _tools()["factonio_spawn_verify"]["handler"]
    return json.loads(handler({"repo": "acme-svc", "workstream": WS, "change_id": 7, "head_sha": HEAD, **args},
                              session_id="tool-session"))


def _verify(*args: str) -> tuple[int, str]:
    code, out, err = _cli()("verify", "acme/svc", "--workstream", WS, "--change", "7", "--head-sha", HEAD, *args)
    return code, out + err


def _cli_json(*args: str) -> dict[str, Any]:
    code, out = _verify("--json", *args)
    res = json.loads(out)
    assert (code == 0) is res["ok"], out
    return res


def _main_gate(*args: Any, **kw: Any) -> dict[str, Any]:
    """The stubbed gate of a Change whose base branch was read as ``main``."""
    return {**skipped_mechanical_verify(*args, **kw), "base_branch": "main"}


class _Rounds(unittest.TestCase):
    """The real CLI and registered tool over isolated stores; Mechanical Verification is stubbed."""

    @contextlib.contextmanager
    def _home(self, *, gate: Any = skipped_mechanical_verify, specialists: Any = None) -> Iterator[Path]:
        with mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=gate), change_base_stub(), \
                isolated_hermes_home(stores=True) as home:
            _register(home)
            write_spec(WS)
            if specialists is not None:
                _set_repo_field("acme-svc", specialist_reviewers=specialists)
            yield home

    def _assert_refused(self, needle: str, **args: Any) -> None:
        """Both surfaces refuse, and neither the board nor the rounds change."""
        before = _board(), len(_rows())
        tool = _tool(**args)
        code, out = _verify("--json", *(["--rigor", args["rigor"]] if "rigor" in args else []))
        cli = json.loads(out)
        self.assertEqual((tool["ok"], cli["ok"], code), (False, False, 1), (tool, cli))
        self.assertIn(needle, tool["error"])
        self.assertIn(needle, cli["error"])
        self.assertEqual((_board(), len(_rows())), before)


class TestVerifyReuseProgress(_Rounds):
    def test_verify_reuse_progress_standard_replay_adds_only_round_reused(self):
        with self._home():
            first = _cli_json()
            self.assertNotIn("round_reused", first)
            _sql("UPDATE tasks SET title = '', body = '', skills = '[]' WHERE id = ?", first["spawned_cards"][0])
            again = _tool(rigor="standard", impl_card_id="")
            self.assertIs(again["round_reused"], True)
            self.assertEqual(set(again) - set(first), {"round_reused", "state"})
            self.assertEqual(_created(again), _created(first))
            code, out = _verify()
            self.assertEqual(code, 0, out)
            self.assertIn("Reused the active round (no new Cards): " + ", ".join(first["spawned_cards"]), out)
            self.assertNotIn("Spawned", out)
            self.assertEqual((sorted(_board()), len(_rows())), (sorted(first["spawned_cards"]), 1))

    def test_verify_reuse_progress_panel_keeps_a_reject_and_returns_every_lane(self):
        from factonio.config.config import save_settings

        with self._home(specialists=SPECIALISTS):
            save_settings({"verify_panel": TWO_VENDORS})
            first = _cli_json("--rigor", "high")
            lanes = first["panel"]["lanes"]
            _complete(lanes[0]["verify_code_task_id"], "reject", check=True, head_sha=HEAD, findings=["f"])
            _sql("UPDATE tasks SET status = 'running' WHERE id = ?", lanes[1]["verify_code_task_id"])
            before = _board()
            again = _tool(rigor="high", panel_models=TWO_VENDORS)
            self.assertIs(again["round_reused"], True)
            self.assertEqual(_created(again), _created(first))
            self.assertEqual((_board(), len(_rows())), (before, 1))
            self.assertEqual(sorted(before), sorted(_cards(first)))
            self.assertEqual(_get_task(lanes[0]["verify_code_task_id"]).status, "done")

    def test_verify_reuse_progress_an_outstanding_specialist_holds_the_round_beyond_a_history_window(self):
        from factonio import ledger

        with self._home(specialists=SPECIALISTS):
            first = _tool()
            for card in first["spawned_cards"]:
                _complete(card, "pass", head_sha=HEAD, check=True)
            _complete(first["specialist_cards"][0], "pass", head_sha=HEAD, reason="ok")
            other = _tool(unit="u1")
            self.assertFalse(set(_cards(other)) & set(_cards(first)))
            ledger.append(WS, lambda _: [ledger.New("observation.recorded", "system", {"kind": "poll"}) for _ in range(600)])
            for status in ("blocked", "running", "ready"):
                _sql("UPDATE tasks SET status = ? WHERE id = ?", status, first["specialist_cards"][1])
                self.assertEqual(_created(_cli_json()), _created(first), status)
            self.assertEqual(_created(_tool(unit="u1")), _created(other))
            self.assertEqual(len(_rows()), 2)

    def test_verify_reuse_progress_a_brief_naming_another_target_never_hides_the_round(self):
        brief = f"See https://github.com/acme/svc/pull/99 and acme/svc#98\n- Unit: `u9`\n- Expected HEAD SHA: `{'c' * 40}`"
        with self._home(specialists=[{**SPECIALISTS[0], "brief": brief}]):
            first = _tool()
            self.assertEqual(_created(_tool()), _created(first))

    def test_verify_reuse_progress_earned_code_only_and_the_original_receipt(self):
        from tests.test_mechanical_verify_gate import _offline

        run = _cli()
        with isolated_hermes_home(stores=True) as home, _offline():
            repo, _, head = _feature_repo(home, globs=["svc/*.py"])
            _register_repo(repo, specs=(WS,))
            request = ("verify", "acme/svc", "--workstream", WS, "--branch", "feat", "--head-sha", head, "--no-ui", "--json")
            first = json.loads(run(*request)[1])
            self.assertEqual((first["blackbox_mode"], first["verify_behavior_task_id"]), ("mechanical_only", None))
            self.assertIs(first["mechanical_verify"]["reused"], False)
            again = json.loads(run(*request)[1])
            self.assertIs(again["round_reused"], True)
            self.assertEqual(_created(again), _created(first))  # this call's own check reused the receipt; the round's did not
            self.assertEqual(list(_board()), first["spawned_cards"])


class TestVerifyReuseFailure(_Rounds):
    def test_verify_reuse_failure_a_rolled_back_attempt_is_retried(self):
        from factonio.verification import review_record
        from factonio.orchestrator import verify

        real = verify.create_verify_card

        def failing(*args: Any, **kw: Any) -> str:
            if kw["lane"] == "behavior":
                raise ValueError("late lane")
            return real(*args, **kw)

        with self._home():
            for target, name, effect in ((verify, "create_verify_card", failing), (review_record, "admit", ValueError("no receipt"))):
                with mock.patch.object(target, name, side_effect=effect):
                    self.assertFalse(_tool()["ok"])
                self.assertEqual((_board(), _rows()), ({}, []), name)
            res = _tool()
            self.assertNotIn("round_reused", res)
            self.assertEqual((sorted(_board()), len(_rows())), (sorted(res["spawned_cards"]), 1))

    def test_verify_reuse_failure_a_receipt_without_its_cards_is_state_unknown(self):
        with self._home():
            _tool()
            _sql("DELETE FROM tasks")
            self._assert_refused("none of its Cards is on the board")
            self.assertEqual(_tool()["blocked_by"], "state_unknown")

    def test_verify_reuse_failure_a_gap_beside_live_work_is_refused_until_it_settles(self):
        with self._home():
            code, behavior = _tool()["spawned_cards"]
            _sql("UPDATE tasks SET status = 'archived' WHERE id = ?", code)
            self._assert_refused(f"Card {code} is archived")
            _complete(behavior, "pass", head_sha=HEAD, check=True)
            self.assertFalse(set(_tool()["spawned_cards"]) & {code, behavior})

    def test_verify_reuse_a_missing_trail_key_or_receipt_cannot_hide_a_recorded_round(self):
        from factonio import trail

        unrecorded = {"review_key_evidence": ("factonio.orchestrator.verify.review_key_evidence", {}),
                      "receipt": ("factonio.trail.log_decision", None)}
        for name, (where, value) in unrecorded.items():
            with self.subTest(missing=name), self._home():
                trail.log_decision("note", workstream=WS)
                with mock.patch(where, return_value=value):
                    old = _tool()
                if name == "review_key_evidence":
                    self.assertFalse(old["ok"])
                    self.assertIn("requires the exact commit", old["error"])
                    self.assertEqual((_board(), len(_rows())), ({}, 0))
                    continue
                self.assertEqual(_created(_tool()), _created(old))
                self.assertEqual(_created(_cli_json()), _created(old))
                self.assertTrue(_tool(unit="u1")["ok"], "another Unit is not blocked")
                self.assertTrue(_tool(head_sha="c" * 40)["ok"], "another head is not blocked")
                for card in old["spawned_cards"]:
                    _complete(card, "pass", head_sha=HEAD, check=True)
                self.assertFalse(set(_tool()["spawned_cards"]) & set(old["spawned_cards"]))

    def test_verify_reuse_failure_a_round_from_before_a_merge_only_build_is_not_reused(self):
        from factonio import ledger
        from factonio.ledger.builds import admit
        from factonio.repos import get_repo
        from factonio.repos.forge import repo_identity
        from factonio.verification.merge_only import change_key

        with self._home():
            _cli_json()
            [row] = _rows()
            change = change_key(repo_identity(get_repo("acme-svc")), row["evidence"]["pr_number"])
            admitted = {"merge_only": True, "unit": None, "source_card_id": "t_b", "head_branch": "b", "old_head_sha": "a" * 40,
                        "target_base_sha": "b" * 40, "count_used": 1, "rigor_floor": "standard", "key_digest": "k",
                        "binding": "x", "choice_id": None}

            def merge(stream: str, number: int) -> None:
                facts = dict(admitted, change=dict(change, change_id=number), slug="acme-svc", repo="acme/svc",
                             kind="merge_only", reason="merge_only", charge=0, base="main", key_digest=stream)
                receipt = dict(build_card_id="t_m_" + stream, created_at=1, seq=1)
                ledger.append(stream, lambda events: [
                    *admit(events, unit=None, board="fixture", facts=facts, automatic=False),
                    ledger.New("action.settled", "system", dict(result=receipt, outcome="done"), cause=ledger.PREVIOUS)])

            merge("t-other", change["change_id"] + 1)
            self.assertIs(_tool()["round_reused"], True)
            merge(WS, change["change_id"])
            self._assert_refused("started before this Change's merge-only Build")

    def test_verify_reuse_failure_an_unreadable_store_creates_nothing(self):
        from factonio import ledger

        with self._home():
            _tool()
            with mock.patch("factonio.verification.review_record.replacements",
                            side_effect=ledger.LedgerUnavailable("cannot read specialist attempts")):
                self._assert_refused("cannot read specialist attempts")

    def test_verify_reuse_failure_a_reviewer_that_never_started_stays_a_recorded_gap(self):
        from factonio.orchestrator import verify

        real = verify.create_verify_card

        def flaky(*args: Any, **kw: Any) -> str:
            if kw["lane"] == "specialist:black-box":
                raise RuntimeError("board full")
            return real(*args, **kw)

        with self._home(specialists=SPECIALISTS):
            with mock.patch.object(verify, "create_verify_card", side_effect=flaky):
                first = _tool()
            again = _tool()
            self.assertIs(again["round_reused"], True)
            self.assertEqual(_created(again), _created(first))
            gap = again["specialists"]["reviewers"][0]
            self.assertEqual((gap["id"], gap["status"], gap["card_id"]), ("black-box", "not_started", None))
            self.assertEqual(len(_board()), 3)

    def test_verify_reuse_failure_notifications_never_replace_reviewers(self):
        with self._home(specialists=SPECIALISTS):
            sub = mock.Mock(return_value=False)
            with mock.patch("factonio.orchestrator.auto_subscribe_task", sub):
                first = _tool()
                self.assertIs(first["subscribed"], False)
                sub.reset_mock()
                again = _tool()
            self.assertEqual((again["round_reused"], again["subscribed"]), (True, False))
            self.assertEqual([c.args[1] for c in sub.call_args_list], _cards(first))
            self.assertIs(_tool()["subscribed"], True)
            self.assertEqual(sorted(_board()), sorted(_cards(first)))

    def test_verify_reuse_failure_every_gate_still_refuses_beside_an_active_round(self):
        from factonio.config.config import spec_file_path
        from factonio.orchestrator import pause_workstream

        status = {"value": "skipped"}

        def gate(*args: Any, **kw: Any) -> dict[str, Any]:
            res = skipped_mechanical_verify(*args, **kw)
            return res if status["value"] == "skipped" else {
                **res, "ok": False, "status": status["value"], "mechanical_verify_status": status["value"]}

        with self._home(gate=gate):
            first = _tool()
            for value in ("fail", "pending"):
                status["value"] = value
                res = _tool()
                self.assertEqual((res["ok"], res["blocked_by"]), (False, "mechanical_verification"))
                self.assertEqual(_verify()[0], 1)
            status["value"] = "skipped"
            only = _tool(mechanical_only=True)
            self.assertEqual((only["spawned_cards"], only.get("round_reused")), ([], None))
            self.assertFalse(_tool(rigor="extreme")["ok"])
            spec = spec_file_path(WS)
            text = spec.read_text(encoding="utf-8")
            spec.unlink()
            self._assert_refused("spec.md")
            spec.write_text(text, encoding="utf-8")
            self.assertTrue(_tool()["round_reused"])
            self.assertTrue(pause_workstream(WS)["ok"])
            self._assert_refused("is paused")
            self.assertEqual(len(_rows()), 1)
            self.assertLessEqual(set(first["spawned_cards"]), set(_board()))


class TestVerifyReuseRestart(_Rounds):
    def test_verify_reuse_restart_each_settled_round_allows_a_fresh_one(self):
        with self._home(specialists=SPECIALISTS):
            seen: list[dict[str, Any]] = []
            for _ in range(3):
                res = _tool()
                self.assertNotIn("round_reused", res)
                seen.append(res)
                self.assertEqual(_created(_cli_json()), _created(res))
                for card in _cards(res):
                    _complete(card, "pass", head_sha=HEAD, reason="ok", check=True)
            ids = [card for res in seen for card in _cards(res)]
            self.assertEqual((len(set(ids)), sorted(_board())), (12, sorted(ids)))
            self.assertEqual([row["evidence"]["verify_code_task_id"] for row in _rows()],
                             [res["verify_code_task_id"] for res in seen])
            self.assertEqual(len({row["evidence"]["review_key"] for row in _rows()}), 1)

    def test_verify_reuse_restart_changed_requests_get_their_own_rounds(self):
        with self._home():
            requests: list[dict[str, Any]] = [{}, {"head_sha": "c" * 40}, {"unit": "u1"}, {"change_id": 8}, {"has_ui": True},
                                              {"rigor": "high", "panel_models": TWO_VENDORS},
                                              {"rigor": "high", "panel_models": TWO_VENDORS[::-1]}]
            rounds = []
            for request in requests:
                rounds.append(_tool(**request))
                self.assertEqual(_created(_tool(**request)), _created(rounds[-1]), request)
            self.assertFalse([res for res in rounds if not res["ok"] or "round_reused" in res])
            ids = [card for res in rounds for card in _cards(res)]
            self.assertEqual((len(set(ids)), len(_board()), len(_rows())), (len(ids), len(ids), len(requests)))
            # A Unit keeps its own round. Returning to an older target in the same Unit needs a new one.
            self.assertEqual(_created(_tool(**requests[2])), _created(rounds[2]))
            for request in (requests[3], requests[0]):
                replacement = _tool(**request)
                self.assertTrue(replacement["ok"], replacement)
                self.assertFalse(set(_cards(replacement)) & set(ids))
                self.assertEqual(_created(_tool(**request)), _created(replacement))
            ids.extend(_cards(replacement))
            for card in replacement["spawned_cards"]:
                _complete(card, "pass", head_sha=HEAD, check=True)
            self.assertFalse(set(_tool()["spawned_cards"]) & set(ids))

    def test_verify_reuse_restart_a_changed_required_policy_revision_starts_the_round_the_gate_needs(self):
        from factonio.repos.specialist_gate import specialist_review

        model = {"provider": "openai", "model": "gpt-5", "reasoning_effort": None}
        inherit, chosen = [{**SPECIALISTS[1], "model": None}], [{**SPECIALISTS[1], "model": model}]

        def gate() -> tuple[str, str]:
            review = specialist_review("acme/svc", {"pr_number": 7}, live_head=HEAD, target_base="main")
            return review["reviewers"][0]["state"], review["round"]["id"]

        for shape in ({}, {"rigor": "high", "panel_models": TWO_VENDORS}):
            with self.subTest(shape), self._home(specialists=inherit, gate=_main_gate):
                _set_repo_field("acme-svc", models={"verify": model})
                first = _tool(**shape)
                self.assertEqual(_created(_tool(**shape)), _created(first))
                self.assertEqual(gate(), ("pending", _rows()[0]["id"]))
                _set_repo_field("acme-svc", specialist_reviewers=chosen)
                self.assertEqual(gate()[0], "stale")
                second = _tool(**shape)
                self.assertNotIn("round_reused", second)
                self.assertFalse(set(_cards(second)) & set(_cards(first)))
                self.assertEqual(_created(_tool(**shape)), _created(second))
                rows = _rows()
                self.assertEqual((len(rows), len({row["evidence"]["review_key"] for row in rows})), (2, 1))
                self.assertEqual(gate(), ("pending", rows[1]["id"]))
                # Back on the first revision its round is older than the one the Merge Gate reads: never returned.
                _set_repo_field("acme-svc", specialist_reviewers=inherit)
                third = _tool(**shape)
                self.assertTrue(third["ok"], third)
                self.assertFalse(set(_cards(third)) & set(_cards(first) + _cards(second)))
                self.assertEqual(_created(_tool(**shape)), _created(third))
                self.assertEqual(len(_rows()), 3)
                self.assertEqual(gate(), ("pending", _rows()[2]["id"]))

    def test_verify_reuse_restart_resume_replaces_the_round_and_is_then_reused(self):
        from factonio.orchestrator import pause_workstream, resume_workstream, spawn_verification_pair
        from tests import test_workstream_pause as P

        with mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=skipped_mechanical_verify), \
                isolated_hermes_home(stores=True) as home:
            repo, entry = P._register_repo(home)
            head = P._branch(repo, "feat")
            with P._board() as conn:
                build = P._create(conn, "[build] feature")
            from tests._repo_fixtures import seed_build
            seed_build(P.WS, build, None, repository=entry["repo"], created=1, seq=1,
                       handoff=dict(head_sha=head, branch="feat", base_branch="main"))
            P._finish_build(build, entry, "feat", head)

            def verify() -> dict[str, Any]:
                return spawn_verification_pair(entry["repo"], P.WS, branch="feat", head_sha=head, impl_card_id=build)

            first = verify()
            self.assertEqual(verify()["spawned_cards"], first["spawned_cards"])
            self.assertTrue(pause_workstream(P.WS)["ok"])
            self.assertTrue(resume_workstream(P.WS)["ok"])
            self.assertEqual({_get_task(c).status for c in first["spawned_cards"]}, {"archived"})
            replacement = verify()
            self.assertIs(replacement["round_reused"], True)
            self.assertFalse(set(replacement["spawned_cards"]) & set(first["spawned_cards"]))
            self.assertEqual(sorted(replacement["spawned_cards"]), sorted(c["id"] for c in P._verify_cards()))
            from tests._recorded import recorded
            self.assertEqual(len(recorded("spawn_verify", P.WS)), 2)


# One caller in its own process: it reports when it is about to take the board's creation lock, then waits for it.
_CALLER = """
import json, os, sys
from pathlib import Path
stores = {k: v for k, v in os.environ.items() if k == "HOME" or k.startswith("HERMES_")}
from tests.test_verify_panel import _cli, _tools
os.environ.update(stores)  # importing the test package points this process at a home of its own
from factonio.orchestrator import verify, verify_runs
verify_runs.VERIFY_WAIT_S = 300  # the tool answers with the finished result, however long the lock is held
surface, ready, request = sys.argv[1], Path(sys.argv[2]), json.loads(sys.argv[3])
real = verify.board_lock
def board_lock(board):
    ready.touch()
    return real(board)
verify.board_lock = board_lock
if surface == "tool":
    print(_tools()["factonio_spawn_verify"]["handler"](request, session_id=ready.name))
else:
    code, out, err = _cli()("verify", *request, "--json")
    print(out or err)
    sys.exit(code)
"""


class TestVerifyReuseRace(unittest.TestCase):
    def _race(self, calls: list[tuple[str, Any]]) -> list[dict[str, Any]]:
        """The responses of ``calls``, each made by its own process, all waiting for the creation lock at once."""
        from factonio.config.config import kanban_spawn_lock

        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(PLUGIN_ROOT), str(PLUGIN_ROOT / "src"), *filter(None, sys.path)])}
        with tempfile.TemporaryDirectory() as tmp:
            ready = [Path(tmp) / f"caller-{i}" for i in range(len(calls))]
            with kanban_spawn_lock(Path(os.environ["HERMES_KANBAN_DB"])):
                procs = [subprocess.Popen([sys.executable, "-c", _CALLER, surface, str(path), json.dumps(request)], env=env,
                                          cwd=PLUGIN_ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                         for (surface, request), path in zip(calls, ready, strict=True)]
                deadline = time.monotonic() + 120
                while not all(p.exists() for p in ready) and time.monotonic() < deadline \
                        and all(p.poll() is None for p in procs):
                    time.sleep(0.05)
                overlapped = all(p.exists() for p in ready) and all(p.poll() is None for p in procs)
                self.assertEqual(_board(), {})
            done = [p.communicate(timeout=120) for p in procs]
        self.assertTrue(overlapped, done)
        self.assertEqual([p.returncode for p in procs], [0] * len(procs), done)
        return [json.loads(out) for out, _ in done]

    def _assert_race(self, rigor: str, cards: int, before: Optional[Any] = None) -> None:
        with isolated_hermes_home(stores=True) as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            if before is not None:
                before()
            tool = {"repo": "acme-svc", "workstream": WS, "branch": "feat", "base_branch": "main", "head_sha": head,
                    "rigor": rigor}
            cli = ["acme/svc", "--workstream", WS, "--branch", "feat", "--head-sha", head, "--rigor", rigor]
            *same, other = self._race([("cli", cli), ("tool", tool), ("cli", cli), ("tool", tool),
                                       ("tool", {**tool, "unit": "u1"})])
            self.assertEqual([_created(res) for res in same[1:]], [_created(same[0])] * 3)
            self.assertEqual(sorted(bool(res.get("round_reused")) for res in same), [False, True, True, True])
            self.assertNotIn("round_reused", other)
            self.assertEqual((len(_cards(same[0])), len(_cards(other))), (cards, cards))
            self.assertEqual(sorted(_board()), sorted(_cards(same[0]) + _cards(other)))
            self.assertEqual(sorted(row["evidence"]["verify_code_task_id"] for row in _rows()),
                             sorted((same[0]["verify_code_task_id"], other["verify_code_task_id"])))

    def test_verify_reuse_race_standard_callers_in_separate_processes_get_one_round(self):
        self._assert_race("standard", 2)

    def test_verify_reuse_race_panel_with_specialists_starts_each_card_once(self):
        def configure() -> None:
            from factonio.config.config import save_settings

            save_settings({"verify_panel": TWO_VENDORS})
            _set_repo_field("acme-svc", specialist_reviewers=SPECIALISTS)

        self._assert_race("high", 5, configure)


if __name__ == "__main__":
    unittest.main()
