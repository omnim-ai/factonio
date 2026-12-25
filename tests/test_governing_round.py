"""Issue #764: another Workstream's green round cannot clear our rejection."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import io
import json
import sqlite3
import time
import unittest
from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Any, Optional
from unittest import mock

from tests._env import isolated_hermes_home, write_spec
from tests._mechanical_verify import change_base_stub, skipped_mechanical_verify
from tests._repo_fixtures import _complete
from tests.test_land_gate_wiring import POLICY, _finish, _round
from tests.test_merge_method_and_ask_defaults import (
    REPO, SHA, FakeGh, _Ctx, _api_client, _cli, _register, _spawn_row, _tool, _verify_card,
)

from factonio.verification import rounds as r


class TestGoverningRound(unittest.TestCase):
    def test_foreign_pass_does_not_clear_our_rejection(self):
        from factonio.repos import land_change

        gh = FakeGh()
        with isolated_hermes_home(stores=True) as home, mock.patch("factonio.repos._run_gh", gh):
            _register(home, checkout=False)
            stamps = f"- Unit: `index`\n- Pull Request: `{REPO}#21`\n- Expected HEAD SHA: `{SHA}`\n"

            def record(workstream: str, verdict: str) -> str:
                code = _verify_card("code", workstream, stamps)
                behavior = _verify_card("behavior", workstream, stamps)
                _spawn_row(workstream, unit="index", head_sha=SHA, base_branch="main",
                           verify_code_task_id=code, verify_behavior_task_id=behavior)
                _complete(code, "pass")
                _complete(behavior, verdict)
                return behavior

            def refusal() -> str:
                result = land_change(REPO, 21, expected_head_sha=SHA, workstream="ws-first", merge_policy="ask")
                self.assertTrue(result.get("refused"), result)
                self.assertFalse(result["merged"] or result["queued"] or gh.merge_flags(), result)
                return result["error"]

            rejected = record("ws-first", "reject")
            self.assertIn(rejected, refusal())
            record("ws-second", "pass")
            self.assertIn(rejected, refusal(), "foreign pass displaced the first Workstream's rejection")


HEAD_B = "b" * 40
CLOCK_STEPS = (0, -3600)


@contextlib.contextmanager
def _clock(step: int) -> Iterator[None]:
    """The system clock set ``step`` seconds off, for the board and the Decision Trail."""
    real = time.time
    with mock.patch("time.time", lambda: real() + step), mock.patch(
            "factonio.trail.decisions.now_iso", lambda: datetime.fromtimestamp(time.time(), timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")):
        yield


def _stamps(unit: Optional[str], head: Optional[str] = SHA) -> str:
    return (f"- Unit: `{unit}`\n" if unit else "") + f"- Pull Request: `{REPO}#21`\n" \
        + (f"- Expected HEAD SHA: `{head}`\n" if head else "")


def _pair(workstream: str, unit: Optional[str], code: Optional[str] = "pass", behavior: Optional[str] = "pass",
          head: Optional[str] = SHA) -> list[str]:
    """A Code Check and a Behavior Check of the Unit on #21 (``None``: still active)."""
    cards = []
    for kind, verdict in (("code", code), ("behavior", behavior)):
        cards.append(_verify_card(kind, workstream, _stamps(unit, head)))
        if verdict is not None:
            _complete(cards[-1], verdict)
    return cards


def _record(workstream: str, unit: Optional[str], cards: list[str], head: Optional[str] = SHA, **evidence: Any) -> str:
    _spawn_row(workstream, **({"unit": unit} if unit else {}), head_sha=head, verify_code_task_id=cards[0],
               verify_behavior_task_id=cards[1], **evidence)
    return str(_rows()[-1]["id"])


def _rows() -> list[dict[str, Any]]:
    from factonio.trail import query_decisions_in_append_order

    return query_decisions_in_append_order(("spawn_verify",), workstream=None)


def _supersede(decision_id: str) -> None:
    from factonio import trail

    trail.log_decision("note", why="correction", supersedes_id=decision_id)


def _cli_help(command: str) -> str:
    from factonio.entrypoints.commands import register_cli
    from tests._env import PLUGIN_ROOT

    ctx, parser, out = _Ctx(), argparse.ArgumentParser(prog="hermes factonio"), io.StringIO()
    register_cli(ctx, PLUGIN_ROOT)
    ctx.cli["factonio"]["setup_fn"](parser)
    with contextlib.redirect_stdout(out), contextlib.suppress(SystemExit):
        parser.parse_args([command, "--help"])
    return out.getvalue()


class _Landing(unittest.TestCase):
    """The public landing of #21 with the approval withheld: ``ready`` means only the approval is missing."""

    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home(stores=True))
        _register(self.home, checkout=False)
        self.judged: list[Any] = []

    def _land(self, workstream: Optional[str] = None, card: Optional[str] = None, **kw: Any) -> dict[str, Any]:
        from factonio.repos import land_change, publish_merge

        real = publish_merge.verify_facts

        def judged(outcome: Any, **facts: Any) -> Any:
            self.judged.append(outcome)
            return real(outcome, **facts)

        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh), mock.patch.object(publish_merge, "verify_facts", judged):
            res = land_change(REPO, 21, expected_head_sha=SHA, workstream=workstream, card_id=card,
                              **{"merge_policy": "ask", **kw})
        self.assertEqual(bool(gh.merge_flags()), res["merged"], res)
        return res

    def _ready(self, *claim: Optional[str]) -> None:
        res = self._land(*claim)
        self.assertEqual((res["merged"], res["check"]), (False, "merge_policy"), res)

    def _refused(self, needle: str, *claim: Optional[str]) -> None:
        res = self._land(*claim, merge_policy="auto")  # nothing but the evidence stops it
        self.assertEqual((res["ok"], res["merged"], res["queued"], res["refused"], res["check"]),
                         (False, False, False, True, "verify_state"), res)
        self.assertIn(needle, res["error"])


class TestIsolation(_Landing):
    def test_isolation_opposite_results_of_two_units_in_either_order(self):
        for first, second in (("reject", "pass"), ("pass", "reject")):
            for workstreams in (("ws-a", "ws-a"), ("ws-a", "ws-b")):
                with self.subTest(first=first, workstreams=workstreams):
                    self.setUp()
                    units = ("one", "two") if workstreams[0] == workstreams[1] else ("index", "index")
                    pairs = []
                    for ws, unit, verdict in zip(workstreams, units, (first, second), strict=True):
                        pairs.append(_pair(ws, unit, behavior=verdict))
                        _record(ws, unit, pairs[-1])
                    for ws, cards, verdict in zip(workstreams, pairs, (first, second), strict=True):
                        for claim in ((ws, cards[0]), (None, cards[1]), *([(ws,)] if len(set(workstreams)) == 2 else [])):
                            if verdict == "pass":
                                self._ready(*claim)
                            else:
                                self._refused(f"{cards[1]} is done with verdict reject", *claim)

    def test_isolation_foreign_pending_work_blocks_only_its_own_unit(self):
        ours, theirs, sibling = _pair("ws-a", "one"), _pair("ws-b", "one", None, None), _pair("ws-a", "two", None, None)
        _record("ws-a", "one", ours)
        _record("ws-b", "one", theirs)
        self._ready("ws-a", ours[0])  # the sibling's Cards have no receipt: their Unit stamp alone sets them apart
        self._refused("Verification is pending", "ws-b")
        self._refused("Verification is pending", "ws-a", sibling[0])
        loose = _verify_card("code", "ws-a", _stamps(None))
        self._refused(f"card(s) {loose} are still active", "ws-a", ours[0])  # nothing proves it another Unit's

    def test_isolation_a_round_names_the_unit_of_its_unstamped_cards(self):
        ours, theirs = _pair("ws-a", "one"), _pair("ws-a", None, None, None)
        _record("ws-a", "one", ours)
        _record("ws-a", "two", theirs)
        self._ready("ws-a", ours[0])

    def test_isolation_specialists_of_another_unit_neither_clear_nor_block(self):
        from tests._repo_fixtures import _set_repo_field

        _set_repo_field("acme-sample", specialist_reviewers=POLICY)
        ours, theirs = _pair("ws-a", None), _pair("ws-b", None)
        mine = _round(POLICY, workstream="ws-a", verify_code_task_id=ours[0], verify_behavior_task_id=ours[1])
        _finish(mine["sdk"], "pass", "sdk")
        other = _round(POLICY, workstream="ws-b", verify_code_task_id=theirs[0], verify_behavior_task_id=theirs[1])
        _finish(other["sdk"], "reject", "sdk")
        rounds = {row["workstream"]: row["id"] for row in _rows()}
        res = self._land("ws-a")
        self.assertEqual((res["check"], res["specialist_review"]["state"], res["specialist_review"]["round"]["id"]),
                         ("merge_policy", "pass", rounds["ws-a"]), res)
        res = self._land("ws-b")
        self.assertEqual((res["check"], res["specialist_review"]["round"]["id"]), ("specialist_review", rounds["ws-b"]), res)
        bare = _pair("ws-c", None)  # required policy, but its own round has no roster
        _record("ws-c", None, bare)
        self.assertEqual(self._land("ws-c")["check"], "specialist_review")

    def test_isolation_a_specialist_round_recorded_in_between_blocks_only_the_same_unit(self):
        from factonio.repos import publish_verify
        from tests._repo_fixtures import _set_repo_field

        _set_repo_field("acme-sample", specialist_reviewers=POLICY)
        ours = {"verify_code_task_id": (cards := _pair("ws-a", None))[0], "verify_behavior_task_id": cards[1]}
        _finish(_round(POLICY, workstream="ws-a", **ours)["sdk"], "pass", "sdk")
        before = publish_verify.read_landing_round(REPO, {"pr_number": 21})
        for workstream, check in (("ws-b", "merge_policy"), ("ws-a", "specialist_review")):
            _finish(_round(POLICY, workstream=workstream, **(ours if workstream == "ws-a" else {}))["sdk"], "pass", "sdk")
            with mock.patch.object(publish_verify, "read_landing_round", return_value=before):
                res = self._land("ws-a")
            self.assertEqual(res["check"], check, res)
        self.assertIn("not the Verify round the built-in checks judged", res["error"])

    def _specialist_round(self, unit: str, verdict: str, workstream: str = "ws-a") -> tuple[list[str], str]:
        """A round of the Unit whose built-in checks passed and whose required specialist said ``verdict``."""
        cards = _pair(workstream, unit)
        roster = _round(POLICY, workstream=workstream, unit=unit, verify_code_task_id=cards[0], verify_behavior_task_id=cards[1])
        _finish(roster["sdk"], verdict, "sdk")
        return cards, str(_rows()[-1]["id"])

    def test_isolation_a_round_recorded_after_the_specialist_read_refuses_until_it_is_judged(self):
        from factonio.repos import specialist_gate
        from tests._repo_fixtures import _set_repo_field

        real = specialist_gate._gather
        for late, during in ((None, "merge_policy"), ("foreign", "merge_policy"), ("one", "specialist_review")):
            with self.subTest(late=late):
                self.setUp()
                _set_repo_field("acme-sample", specialist_reviewers=POLICY)
                ours, old = self._specialist_round("one", "pass")
                self._specialist_round("foreign", "reject")

                def gather(*args: Any, late: Optional[str] = late) -> Any:
                    read = real(*args)
                    if late is not None:
                        self._specialist_round(late, "reject")
                    return read

                with mock.patch.object(specialist_gate, "_gather", gather):
                    res = self._land("ws-a", ours[0])
                self.assertEqual(res["check"], during, res)
                newest = str(_rows()[-1]["id"])
                if late == "one":
                    self.assertIn(f"Verify round {newest} was recorded while the review was read", res["error"])
                    self.assertIsNone(res["specialist_review"]["round"])
                else:
                    self.assertEqual(res["specialist_review"]["round"]["id"], old)
                res = self._land("ws-a", ours[0])
                self.assertEqual((res["check"], res["specialist_review"]["round"]["id"]), (during, newest if late == "one" else old), res)

    def _sign_specialist(self) -> dict[str, Any]:
        from factonio.foundation.ports import ChangeState
        from factonio.repos import countersign
        from tests.test_land_gate_wiring import _revision

        live = ChangeState(forge="github", change_id=21, state="open", head_sha=SHA, head_branch="feat/a", base_branch="main")
        with mock.patch.object(countersign, "_live_change", return_value=live):
            return countersign.countersign_specialists(REPO, 21, expected_head_sha=SHA, specialist_reviewer_ids=["sdk"],
                                                       policy_revision=_revision(POLICY), why="ok", actor="cli")

    def test_isolation_a_specialist_countersign_covers_the_one_unit_that_failed(self):
        from factonio.repos.countersign import CountersignConflictError
        from tests._repo_fixtures import _set_repo_field

        for workstream, unit in (("ws-b", "one"), ("ws-a", "two")):
            with self.subTest(other=(workstream, unit)):
                self.setUp()
                _set_repo_field("acme-sample", specialist_reviewers=POLICY)
                ours, rejected = self._specialist_round("one", "reject")
                theirs, passed = self._specialist_round(unit, "pass", workstream)
                self.assertTrue(self._land("ws-a", ours[0])["specialist_review"]["countersignable"])
                row = self._sign_specialist()["countersign"]
                self.assertEqual((row["workstream"], row["evidence"]["round_id"]), ("ws-a", rejected))
                self._ready("ws-a", ours[0])
                self._ready(workstream, theirs[0])
                self.assertTrue(self._sign_specialist()["already_countersigned"])
                self._specialist_round("one", "pass")  # the rejection no longer governs its Unit
                with self.assertRaisesRegex(CountersignConflictError, "there is no failing reviewer"):
                    self._sign_specialist()

    def test_unresolved_a_specialist_countersign_that_several_units_match(self):
        from factonio.repos.countersign import CountersignConflictError
        from factonio.trail import query_decisions_in_append_order
        from tests._repo_fixtures import _set_repo_field

        _set_repo_field("acme-sample", specialist_reviewers=POLICY)
        rounds = [self._specialist_round(unit, "reject")[1] for unit in ("one", "two")]
        with self.assertRaisesRegex(CountersignConflictError, f"Several Units.*{rounds[1]}.*{rounds[0]}"):
            self._sign_specialist()
        self.assertEqual(query_decisions_in_append_order(("countersign_specialist",), workstream=None), [])
        self._specialist_round("two", "pass")
        self.assertEqual(self._sign_specialist()["countersign"]["evidence"]["round_id"], rounds[0])

    def test_isolation_a_countersign_covers_the_unit_whose_cards_it_names(self):
        from factonio.repos import countersign
        from factonio.foundation.ports import ChangeState

        ours, theirs = _pair("ws-a", "one", behavior="reject"), _pair("ws-a", "two", behavior="reject")
        _record("ws-a", "one", ours)
        _record("ws-a", "two", theirs)
        live = ChangeState(forge="github", change_id=21, state="open", head_sha=SHA, head_branch="feat/a", base_branch="main")
        with mock.patch.object(countersign, "_live_change", return_value=live):
            res = countersign.countersign_change(REPO, 21, expected_head_sha=SHA, verify_card_ids=[ours[1]], why="ok", actor="cli")
        self.assertTrue(res["ok"], res)
        self._ready("ws-a", ours[0])
        self._refused(f"{theirs[1]} is done with verdict reject", "ws-a", theirs[0])

    def test_isolation_another_units_lost_cards_are_not_our_store_loss(self):
        ours = _pair("ws-a", "one")
        _record("ws-a", "one", ours)
        _record("ws-b", "one", ["t_gone", "t_lost"])
        self.assertTrue(self._land("ws-a", merge_policy="auto")["merged"])
        self._refused("the code check card t_gone was not found", "ws-b")


class TestUnresolved(_Landing):
    def test_unresolved_several_units_and_only_their_workstream(self):
        pairs = {unit: _pair("ws-a", unit) for unit in ("one", "two")}
        for unit, cards in pairs.items():
            _record("ws-a", unit, cards)
        for claim in ((), ("ws-a",), ("ws-a", "t_landing_card")):
            self._refused("the Unit to land cannot be determined: ws-a/one, ws-a/two each reviewed this target", *claim)
            self._refused("the Unit to land cannot be determined", *claim)  # asking again changes nothing
        self._ready("ws-a", pairs["two"][0])

    def test_unresolved_a_claim_the_evidence_contradicts(self):
        ours, theirs = _pair("ws-a", "one"), _pair("ws-b", "one")
        _record("ws-a", "one", ours)
        self._refused("belongs to ws-b/one, not to Workstream ws-a", "ws-a", theirs[0])
        self._refused("Workstream ws-c has no Verification of this target; ws-a/one, ws-b/one reviewed it", "ws-c")
        with mock.patch("tests.test_merge_method_and_ask_defaults.REPO", "acme/other"):
            elsewhere = _verify_card("code", "ws-a")
        self._refused("belongs to a review of another target", "ws-a", elsewhere)

    def test_unresolved_a_passing_review_of_another_workstream_never_lands_ours(self):
        _record("ws-a", "one", _pair("ws-a", "one"))
        self._refused("Workstream ws-b has no Verification of this target; ws-a/one reviewed it", "ws-b")

    def test_unresolved_an_old_unstamped_pass_never_stands_for_a_reviewed_unit(self):
        old, new = _pair("ws-a", None, head=None), _pair("ws-a", "one", behavior="reject")
        _record("ws-a", "one", new)
        self._refused("does not prove which Unit it reviewed", "ws-a", old[0])
        self._refused(f"{new[1]} is done with verdict reject", "ws-a")

    def test_unresolved_a_build_names_a_unit_only_when_its_rounds_agree(self):
        from factonio import trail

        for unit, build in (("one", "t_build1"), ("two", "t_build2"), ("two", "t_both"), ("one", "t_both")):
            cards = _pair("ws-a", unit)
            trail.log_decision("spawn_verify", workstream="ws-a", repo_slug="acme-sample", phase="verify", why="spawned",
                               card_id=build, evidence={"pr_number": 21, "unit": unit, "head_sha": SHA,
                                                        "verify_code_task_id": cards[0], "verify_behavior_task_id": cards[1]})
        self._ready("ws-a", "t_build1")
        self._refused("the Unit to land cannot be determined", "ws-a", "t_both")

    def test_unresolved_a_newer_round_that_proves_nothing_never_yields_to_an_older_pass(self):
        cards = _pair("ws-a", "one")
        older = _record("ws-a", "one", cards)
        unusable = {"names no Card": lambda: _record("ws-a", "one", ["", ""]),
                    "is at another head": lambda: _record("ws-a", "one", cards, HEAD_B),
                    "records no head": lambda: _record("ws-a", "one", cards, None),
                    "mixes another Unit's Cards": lambda: _record("ws-a", "one", _pair("ws-a", "two")),
                    "mixes another Workstream's Cards": lambda: _record("ws-a", "one", _pair("ws-b", "one"))}
        needles = ("check card (none) was not found", f"recorded for head {HEAD_B}", "records no head",
                   "belongs to another review", "belongs to another review")
        for (name, record), needle in zip(unusable.items(), needles, strict=True):
            with self.subTest(name):
                newer = record()
                self._refused(needle, "ws-a", cards[0])
                _supersede(newer)
                self._ready("ws-a", cards[0])
        _supersede(older)
        self._refused("every recorded Verify round of this Unit is superseded", "ws-a", cards[0])

    def test_unresolved_an_undecodable_newer_round_refuses_until_verify_runs_again(self):
        from factonio import trail

        cards = _pair("ws-a", "one")
        _record("ws-a", "one", cards)
        broken = _record("ws-a", "one", cards)
        for raw in ("{torn", "[1]", '{"pr_number": "21"}', '{"pr_number": 21, "unit": 5}'):
            with contextlib.closing(sqlite3.connect(trail.trail_db_path())) as conn, conn:
                conn.execute("DROP TRIGGER IF EXISTS trg_decisions_no_update")
                conn.execute("UPDATE decisions SET evidence_json = ? WHERE id = ?", (raw, broken))
            with self.subTest(raw):
                self._refused(f"the recorded Verify round {broken} cannot be read", "ws-a", cards[0])
        _record("ws-a", "one", cards)
        self._ready("ws-a", cards[0])

    def test_unresolved_append_order_decides_whatever_the_clock_says(self):
        from factonio import trail

        rejected, passed = _pair("ws-a", "one", behavior="reject"), _pair("ws-a", "one")
        _record("ws-a", "one", passed)
        last = _record("ws-a", "one", rejected)
        with contextlib.closing(sqlite3.connect(trail.trail_db_path())) as conn, conn:
            conn.execute("DROP TRIGGER IF EXISTS trg_decisions_no_update")
            conn.execute("UPDATE decisions SET ts = '2001-01-01T00:00:00Z' WHERE id = ?", (last,))
        self._refused(f"{rejected[1]} is done with verdict reject", "ws-a")

    def test_unresolved_a_published_local_round_decides_its_own_change(self):
        from factonio import trail
        from factonio.repos.round_scope import read_landing_round

        def local(workstream: str, verdict: str) -> tuple[list[str], str]:
            body = f"- Unit: `one`\n- Local branch target: `feat/a` (base=`main`, head=`{SHA}`)\n"
            cards = [_verify_card(kind, workstream, body) for kind in ("code", "behavior")]
            _complete(cards[0], "pass")
            _complete(cards[1], verdict)
            return cards, _record(workstream, "one", cards, pr_number=None, branch="feat/a", base_branch="main")

        cards, round_id = local("ws-a", "reject")
        self._ready()  # a shared head is no link: the Change was never reviewed
        trail.log_decision("publish_change", repo_slug="acme-sample", phase="publish", why="link", result="published",
                           evidence={"branch": "feat/a", "change_id": 21, "head_sha": SHA, "base_branch": "main"})
        self._refused(f"{cards[1]} is done with verdict reject", "ws-a")
        self.assertEqual(read_landing_round(REPO, {"pr_number": 21}).row["id"], round_id)  # type: ignore[index]
        local("ws-b", "pass")
        self._ready("ws-b")
        self._refused(f"{cards[1]} is done with verdict reject", "ws-a")

    def test_unresolved_is_a_nonzero_cli_exit_and_an_http_409(self):
        for unit in ("one", "two"):
            _record("ws-a", unit, _pair("ws-a", unit))
        reason = "the Unit to land cannot be determined: ws-a/one, ws-a/two"
        gh = FakeGh()
        with mock.patch("factonio.repos._run_gh", gh):
            argv = ("land-change", REPO, "21", "--expected-head-sha", SHA, "--workstream", "ws-a")
            code, _, err = _cli(*argv)
            self.assertEqual(code, 1, err)
            self.assertIn(reason, err)
            code, out, _ = _cli(*argv, "--json")
            self.assertEqual((code, json.loads(out)["refused"]), (1, True))
            res = _api_client().post("/api/plugins/factonio/land-change", json={
                "confirmed": True, "repo": REPO, "change_id": 21, "expected_head_sha": SHA, "workstream": "ws-a"})
        self.assertEqual((res.status_code, res.json()["detail"]["refused"]), (409, True), res.text)
        self.assertIn(reason, res.json()["detail"]["error"])
        self.assertEqual(gh.merge_flags(), [])

    def test_unresolved_help_says_how_to_choose_the_unit(self):
        text = " ".join(_cli_help("land-change").split())
        self.assertIn("when several reviewed this Change, also the one whose Verify round must pass", text)
        self.assertIn("pass one of the Unit's own Verify Cards to choose that Unit", text)


class TestLocalAndGitLab(unittest.TestCase):
    """The other two landing routes read the same subject."""

    @contextlib.contextmanager
    def _local(self) -> Iterator[Any]:
        from factonio.repos import add_repo, land_change
        from tests._repo_fixtures import _commit, _git, _git_env
        from tests.test_local_and_ghes_repos import _local_git, _NoGh

        with isolated_hermes_home(stores=True) as home, _git_env(), mock.patch("factonio.repos._run_gh", _NoGh()):
            repo = _local_git(home, branch="main")
            _git(repo, "checkout", "-q", "-b", "feat/x")
            sha = _commit(repo, {"x.txt": "x\n"}, "feat")
            _git(repo, "checkout", "-q", "main")
            add_repo("local/app", local_path=str(repo))
            base = _git(repo, "rev-parse", "main").strip()

            def review(unit: str, verdict: Optional[str], head: str = sha, workstream: str = "ws-a",
                       vendors: tuple[str, ...] = (), panel: str = "vp_0123456789", receipt: Any = None, **meta: Any) -> list[str]:
                """A round of the Unit, a standard pair, a Panel of ``vendors`` or a Code Check with a Mechanical Checks
                ``receipt``; its first Code and Behavior Check."""
                lanes = []
                for vendor in vendors or ("",):
                    body = f"- Unit: `{unit}`\n- Local branch target: `feat/x` (base=`main`, head=`{head}`)\n" + (
                        f"- Verification panel: `{panel}` (rigor=`high`, vendor=`{vendor}`, model=`m`)\n" if vendor else "")
                    with mock.patch("tests.test_merge_method_and_ask_defaults.REPO", "local/app"):
                        cards = [_verify_card(kind, workstream, body) for kind in (("code", "behavior") if receipt is None else ("code",))]
                    _complete(cards[0], "pass")
                    if verdict is not None and receipt is None:
                        _complete(cards[1], verdict, **meta)
                    lanes.append(dict(zip(("verify_code_task_id", "verify_behavior_task_id"), cards, strict=False)))
                roster = {"rigor": "high", "panel_id": panel,
                          "panel_lanes": [{**lane, "vendor": v} for lane, v in zip(lanes, vendors, strict=True)]} if vendors else lanes[0]
                if receipt is not None:
                    roster = {**roster, "blackbox_mode": "mechanical_only", "mechanical_checks_receipt": receipt}
                _spawn_row(workstream, "local-app", pr_number=None, branch="feat/x", base_branch="main", unit=unit,
                           head_sha=head, **roster)
                return list(lanes[0].values())

            def land(workstream: Optional[str], card: Optional[str], **kw: Any) -> dict[str, Any]:
                res = land_change("local-app", "feat/x", expected_head_sha=sha, delete_branch=False,
                                  workstream=workstream, card_id=card, **kw)
                if not res["merged"]:
                    self.assertEqual((res["refused"], _git(repo, "rev-parse", "main").strip()), (True, base), res)
                return res

            yield review, land

    def test_isolation_local_units_on_one_branch(self):
        with self._local() as (review, land):
            passed, rejected, active = review("one", "pass"), review("two", "reject"), review("three", None)
            for workstream in ("ws-a", None):
                self.assertIn("the Unit to land cannot be determined", land(workstream, None)["error"])
                self.assertIn(rejected[1], land(workstream, rejected[0])["error"])
                self.assertFalse(land(workstream, active[0])["merged"])
                ready = land(workstream, passed[0], merge_policy="ask")
                self.assertIn("requires an explicit human approval to land", ready["error"])
            landed = land(None, passed[1])
            self.assertEqual((landed["merged"], landed["workstream"]), (True, "ws-a"), landed)

    def test_unresolved_local_newer_round_never_yields_to_an_older_pass(self):
        with self._local() as (review, land):
            cards = review("one", "pass")
            named = {"verify_code_task_id": cards[0], "verify_behavior_task_id": cards[1]}
            for evidence, needle in (({**named, "head_sha": HEAD_B}, f"recorded for head {HEAD_B}"), ({}, "was not found"),
                                     ({**named, "base_branch": "dev"}, "reviewed base 'dev', not 'main'"),
                                     (named, "records no head")):
                _spawn_row("ws-a", "local-app", **{"pr_number": None, "branch": "feat/x", "unit": "one", "base_branch": "main",
                                                   **evidence})
                newer = str(_rows()[-1]["id"])
                for card in (None, cards[0]):
                    res = land("ws-a", card)
                    self.assertFalse(res["merged"], res)
                    self.assertIn(needle, res["error"])
                _supersede(newer)
            self.assertIn("requires an explicit human approval", land("ws-a", None, merge_policy="ask")["error"])
            _supersede(str(_rows()[0]["id"]))
            self.assertIn("is superseded", land("ws-a", None)["error"])

    def test_unresolved_local_newer_rejection_at_another_head_never_yields_to_an_older_pass(self):
        panel = ("openai", "anthropic")
        for verdict, vendors in (("reject", ()), ("inconclusive", ()), ("reject", panel), ("inconclusive", panel), ("pass", panel)):
            for foreign in (False, True):
                with self.subTest(verdict=verdict, vendors=vendors, foreign=foreign), self._local() as (review, land):
                    cards = review("one", "pass")
                    if foreign:
                        review("two", "reject")
                    review("one", verdict, HEAD_B, vendors=vendors)
                    newer = str(_rows()[-1]["id"])
                    claims = [("ws-a", cards[0])] + ([] if foreign else [("ws-a", None), (None, None)])
                    for claim in claims:
                        for policy in ("auto", "ask"):
                            self.assertIn(f"recorded for head {HEAD_B}", land(*claim, merge_policy=policy)["error"])
                    _supersede(newer)
                    self.assertIn("requires an explicit human approval", land(*claims[0], merge_policy="ask")["error"])

    def test_unresolved_local_countersign_of_an_older_rejection_never_covers_a_newer_one(self):
        from factonio.repos import countersign

        def sign(card: str) -> dict[str, Any]:
            head = str(_rows()[0]["evidence"]["head_sha"])
            return countersign.countersign_change("local-app", "feat/x", expected_head_sha=head, verify_card_ids=[card],
                                                  why="ok", actor="cli")

        for signed_first in (False, True):
            with self.subTest(signed_first=signed_first), self._local() as (review, land):
                old = review("one", "reject")
                if signed_first:
                    sign(old[1])
                    self.assertIn("requires an explicit human approval", land("ws-a", None, merge_policy="ask")["error"])
                review("one", "reject", HEAD_B)
                with self.assertRaisesRegex(countersign.CountersignConflictError, f"recorded for head {HEAD_B}"):
                    sign(old[1])
                self.assertIn(f"recorded for head {HEAD_B}", land("ws-a", old[0])["error"])

    def test_isolation_local_rejection_at_the_live_head_is_still_countersigned_and_landed(self):
        from factonio.repos import countersign

        with self._local() as (review, land):
            review("one", "reject", HEAD_B)
            rejected = review("one", "reject")
            self.assertIn(rejected[1], land("ws-a", None)["error"])
            countersign.countersign_change("local-app", "feat/x", expected_head_sha=str(_rows()[-1]["evidence"]["head_sha"]),
                                           verify_card_ids=[rejected[1]], why="ok", actor="cli")
            self.assertTrue(land("ws-a", None)["merged"])
        with self._local() as (review, land):  # a pass here after a rejection elsewhere
            review("one", "reject", HEAD_B)
            review("one", "pass")
            self.assertTrue(land("ws-a", None)["merged"])

    def _sign(self, **failing: Any) -> dict[str, Any]:
        from factonio.repos import countersign

        head = str(_rows()[-1]["evidence"]["head_sha"])
        return countersign.countersign_change("local-app", "feat/x", expected_head_sha=head, why="ok", actor="cli", **failing)

    def test_unresolved_local_append_order_decides_between_panels_whatever_the_clock_says(self):
        from factonio.repos.countersign import CountersignConflictError

        old, new, vendors = "vp_00000000aa", "vp_00000000bb", ("openai", "anthropic")
        for step in CLOCK_STEPS:
            for verdict in ("reject", "inconclusive"):
                for older in ("pass", "reject"):
                    with self.subTest(step=step, older=older, newer=verdict), self._local() as (review, land):
                        review("one", older, vendors=vendors, panel=old)
                        if older == "reject":
                            self._sign(panel_id=old)
                            self.assertIn("requires an explicit human approval", land("ws-a", None, merge_policy="ask")["error"])
                        with _clock(step):
                            cards = review("one", verdict, vendors=vendors, panel=new)
                        for claim in (("ws-a", None), (None, None), ("ws-a", cards[0])):
                            self.assertIn(f"Panel {new} consensus is {verdict}", land(*claim)["error"])
                        with self.assertRaises(CountersignConflictError) as refused:
                            self._sign(panel_id=old)
                        self.assertEqual(refused.exception.expected, {"verify_card_ids": [], "panel_id": new})
                        self._sign(panel_id=new)
                        self.assertTrue(land("ws-a", None)["merged"])
            with self.subTest(step=step, older="reject", newer="pass"), self._local() as (review, land):
                review("one", "reject", vendors=vendors, panel=old)
                with _clock(step):
                    review("one", "pass", vendors=vendors, panel=new)
                self.assertTrue(land("ws-a", None)["merged"])

    def test_unresolved_local_a_superseded_panel_never_decides(self):
        vendors = ("openai", "anthropic")
        with self._local() as (review, land):
            review("one", "reject", vendors=vendors, panel="vp_00000000aa")
            review("one", "pass", vendors=vendors, panel="vp_00000000bb")
            _supersede(str(_rows()[-1]["id"]))
            self.assertIn("Panel vp_00000000aa consensus is reject", land("ws-a", None)["error"])

    def test_unresolved_local_an_older_panel_never_stands_for_a_newer_standard_rejection(self):
        from factonio.repos.countersign import CountersignConflictError

        for step in CLOCK_STEPS:
            for older in ("pass", "reject"):
                with self.subTest(step=step, older=older), self._local() as (review, land):
                    review("one", older, vendors=("openai", "anthropic"))
                    with _clock(step):
                        rejected = review("one", "reject")
                    self.assertIn(rejected[1], land("ws-a", None)["error"])
                    with self.assertRaises(CountersignConflictError):
                        self._sign(panel_id="vp_0123456789")
                    self.assertFalse(land("ws-a", None)["merged"])

    def test_unresolved_local_an_older_deferring_pass_never_supersedes_a_newer_inconclusive_round(self):
        from factonio.repos.publish_verify import local_verify_outcome

        deferred = {"inconclusive_cause": "deferred_criteria",
                    "deferred_criteria": [{"criterion": "CI is green", "kind": "forge_checks"}]}
        for step in CLOCK_STEPS:
            with self.subTest(step=step), self._local() as (review, land):
                review("one", "pass", deferred_criteria=deferred["deferred_criteria"])
                with _clock(step):
                    newer = review("one", "inconclusive", **deferred)
                self.assertFalse(land("ws-a", None)["merged"])  # whatever its Verify state, a local deferral never lands
                outcome = local_verify_outcome("local/app", "feat/x", str(_rows()[-1]["evidence"]["head_sha"]), "main", "ws-a")
                self.assertIn(newer[1], str(outcome.refusal))

    def test_unresolved_local_mechanical_checks_of_an_older_round_never_stand_for_a_newer_one(self):
        passing = {"ran": True, "ok": True, "hooks_ok": True}
        for step in CLOCK_STEPS:
            with self.subTest(step=step), self._local() as (review, land):
                review("one", "pass", receipt=passing)
                self.assertIn("requires an explicit human approval", land("ws-a", None, merge_policy="ask")["error"])
                with _clock(step):
                    review("one", "pass", receipt={**passing, "ok": False})
                self.assertIn("Mechanical Checks receipt", land("ws-a", None)["error"])

    def test_isolation_gitlab_units_of_one_merge_request(self):
        from factonio.adapters.forges.gitlab import GitLabForgeAdapter
        from factonio.foundation.ports import ChangeState, LandResult
        from factonio.repos import add_repo, land_change
        from tests.test_local_and_ghes_repos import _local_git

        live = ChangeState(forge="gitlab", change_id=21, state="open", head_sha=SHA, head_branch="f", base_branch="main",
                           mergeable=True, approved=True, checks=())
        landed = LandResult(ok=True, change_id=21, method="squash", merged=True, landed_sha="c" * 40)
        with isolated_hermes_home(stores=True) as home, \
                mock.patch("tests.test_merge_method_and_ask_defaults.REPO", "grp/svc"), \
                mock.patch.object(GitLabForgeAdapter, "inspect_change", return_value=live), \
                mock.patch("factonio.repos.pr_gate._local_gates", return_value=(None, None, None)), \
                mock.patch.object(GitLabForgeAdapter, "land_change", return_value=landed) as lands:
            add_repo("https://gitlab.com/grp/svc", local_path=str(_local_git(home, "gl")), clone=False, inspect_remote=False)
            units = {}
            for unit, verdict in (("one", "pass"), ("two", "reject")):
                units[unit] = [_verify_card(kind, "ws-a", f"- Unit: `{unit}`\n- Expected HEAD SHA: `{SHA}`\n")
                               for kind in ("code", "behavior")]
                _complete(units[unit][0], "pass")
                _complete(units[unit][1], verdict)
                _spawn_row("ws-a", "grp-svc", unit=unit, head_sha=SHA, verify_code_task_id=units[unit][0],
                           verify_behavior_task_id=units[unit][1])

            def land(card: Optional[str]) -> dict[str, Any]:
                return land_change("grp-svc", 21, expected_head_sha=SHA, check_trunk_drift=False, delete_branch=False,
                                   workstream="ws-a", card_id=card)

            self.assertIn("the Unit to land cannot be determined", land(None)["error"])
            self.assertIn(units["two"][1], land(units["two"][0])["error"])
            lands.assert_not_called()
            self.assertTrue(land(units["one"][0])["merged"])
            lands.assert_called_once()


class TestAgreement(_Landing):
    """The real Verify request and the real landing answer from the same recorded round."""

    REQUESTS = (("ws-a", "one"), ("ws-a", "two"), ("ws-b", "one"))

    def setUp(self) -> None:
        super().setUp()
        for patcher in (change_base_stub(), mock.patch("factonio.orchestrator.run_mechanical_verify",
                                                       side_effect=skipped_mechanical_verify)):
            patcher.start()
            self.addCleanup(patcher.stop)
        write_spec("ws-a", "ws-b")

    def _verify(self, workstream: str, unit: str) -> dict[str, Any]:
        res = _tool("factonio_spawn_verify")({"repo": "acme-sample", "workstream": workstream, "unit": unit,
                                              "change_id": 21, "head_sha": SHA})
        self.assertTrue(res["ok"], res)
        return res

    @staticmethod
    def _round_of(cards: list[str]) -> str:
        """The one recorded round whose roster is exactly ``cards``."""
        (row,) = [r for r in _rows() if [r["evidence"]["verify_code_task_id"], r["evidence"]["verify_behavior_task_id"]] == cards]
        return str(row["id"])

    def test_agreement_reuse_and_the_merge_gate_name_the_same_round(self):
        first = {request: self._verify(*request)["spawned_cards"] for request in self.REQUESTS}
        self.assertEqual(len({c for cards in first.values() for c in cards}), 6)
        for order in (self.REQUESTS, self.REQUESTS[::-1]):
            for request in order:
                again = self._verify(*request)
                self.assertEqual((again["round_reused"], again["spawned_cards"]), (True, first[request]))
                res = self._land(request[0], again["spawned_cards"][0])
                self.assertIn(f"card(s) {', '.join(sorted(again['spawned_cards']))} are still active", res["error"])
        self.assertEqual(len(_rows()), 3)
        # One Card stays active, so Verify still returns the round while its rejection already decides.
        settled = {request: self._round_of(cards) for request, cards in first.items()}
        for request, verdict in zip(self.REQUESTS, ("reject", "pass", "inconclusive"), strict=True):
            for card, result in zip(first[request], ("pass", verdict), strict=True):
                _complete(card, result, head_sha=SHA)
        for request, verdict in zip(self.REQUESTS, ("reject", "pass", "inconclusive"), strict=True):
            res = self._land(request[0], first[request][0])
            self.assertEqual(self.judged[-1].round_id, settled[request])
            self.assertEqual(res["check"], "merge_policy" if verdict == "pass" else "verify_state", res)
        # A settled round allows a new one: Verify returns it and the gate moves to it, for that Unit alone.
        fresh = self._verify("ws-a", "one")["spawned_cards"]
        self.assertFalse(set(fresh) & set(first["ws-a", "one"]))
        self.assertEqual(self._verify("ws-a", "one")["spawned_cards"], fresh)
        self.assertIn(fresh[0], self._land("ws-a", first["ws-a", "one"][0])["error"])  # an old Card names the Unit only
        for card in fresh:
            _complete(card, "pass", head_sha=SHA)
        self._ready("ws-a", first["ws-a", "one"][1])
        self.assertEqual(self.judged[-1].round_id, self._round_of(fresh))
        self._land("ws-b")
        self.assertEqual(self.judged[-1].round_id, settled["ws-b", "one"])

    def test_agreement_a_newer_unusable_round_stops_both(self):
        cards = self._verify("ws-a", "one")["spawned_cards"]
        _spawn_row("ws-b", unit="one", head_sha=HEAD_B)
        self.assertEqual(self._verify("ws-a", "one")["spawned_cards"], cards)
        for slug in ("acme-sample", REPO):  # any recorded spelling of the Repository
            _spawn_row("ws-a", slug, unit="one", head_sha=HEAD_B)
            newer = str(_rows()[-1]["id"])
            refused = _tool("factonio_spawn_verify")({"repo": "acme-sample", "workstream": "ws-a", "unit": "one",
                                                      "change_id": 21, "head_sha": SHA})
            self.assertFalse(refused["ok"], refused)
            self.assertIn(f"the newer round {newer} decides the Merge Gate", refused["error"])
            _supersede(newer)
        _spawn_row("ws-a", unit="one", head_sha=HEAD_B)
        for card in cards:
            _complete(card, "pass", head_sha=SHA)
        self._refused("check card (none) was not found", "ws-a")
        self.assertEqual(self.judged[-1].round_id, str(_rows()[-1]["id"]))

    def test_agreement_with_required_specialists(self):
        from tests._repo_fixtures import _set_repo_field

        _set_repo_field("acme-sample", specialist_reviewers=POLICY)
        first = {ws: self._verify(ws, "one") for ws in ("ws-a", "ws-b")}
        for ws, res in first.items():
            for card in res["spawned_cards"]:
                _complete(card, "pass", head_sha=SHA)
            again = self._verify(ws, "one")
            self.assertEqual((again["round_reused"], again["specialist_cards"]), (True, res["specialist_cards"]))
        for ws, res in first.items():
            review = self._land(ws)["specialist_review"]
            self.assertEqual(review["round"]["id"], self._round_of(res["spawned_cards"]))
            self.assertEqual([r["card_id"] for r in review["reviewers"]], res["specialist_cards"])


def _target(change: Optional[int] = 7, branch: Optional[str] = None) -> r.RoundTarget:
    return r.RoundTarget("svc", change, branch)


def _rec(name: str, owner: tuple[str, Any] = ("w", "u"), cards: tuple[str, ...] = (), *, superseded: bool = False,
         slug: str = "svc", linked: Optional[int] = None, parent: Optional[str] = None, **evidence: Any) -> r.RoundRecord:
    return r.RoundRecord(name, slug, superseded, {"pr_number": 7, "unit": owner[1], **evidence}, cards, owner[0],
                         parent=parent, linked_change=linked)


def _on(card_id: str, workstream: str = "w", unit: Optional[str] = "u", on_target: bool = True) -> r.SubjectCard:
    return r.SubjectCard(card_id, workstream, unit, on_target)


class TestSubjectSelection(unittest.TestCase):
    """The pure selection (`verification.rounds`)."""

    def setUp(self) -> None:
        self.subject = r.RoundSubject(_target(), "w", "u")

    def _governs(self, *rounds: r.RoundRecord, subject: Optional[r.RoundSubject] = None) -> Optional[str]:
        found = r.governing_round(rounds, subject or self.subject)
        self.assertIsNone(found.refusal)
        return found.record.decision_id if found.record else None

    def test_the_last_active_round_of_exactly_this_subject_governs(self):
        ours, newer = _rec("d_1"), _rec("d_2", head_sha="x", base_branch="dev")
        self.assertIsNone(self._governs())
        self.assertEqual(self._governs(ours, newer), "d_2")
        for other in (_rec("d_2", superseded=True), _rec("d_2", ("w2", "u")), _rec("d_2", ("w", "u2")), _rec("d_2", ("w", None)),
                      _rec("d_2", slug="other"), _rec("d_2", pr_number=8), _rec("d_2", pr_number=None, branch="b")):
            self.assertEqual(self._governs(ours, other), "d_1", other)
        self.assertEqual(self._governs(ours, _rec("d_2", ("w", None)), subject=r.RoundSubject(_target(), "w", None)), "d_2")

    def test_a_branch_round_is_its_branch_until_a_link_makes_it_the_change(self):
        branch = r.RoundSubject(_target(None, "b"), "w", "u")
        local = _rec("d_1", pr_number=None, branch="b")
        self.assertEqual(self._governs(local, _rec("d_2", branch="b"), _rec("d_3", pr_number=None, branch="c"), subject=branch), "d_1")
        self.assertIsNone(self._governs(local))
        self.assertEqual(self._governs(_rec("d_0"), _rec("d_1", pr_number=None, branch="b", linked=7)), "d_1")

    def test_a_later_round_that_cannot_be_read_leaves_the_answer_unknown(self):
        def raw(evidence: Any, **kw: Any) -> r.RoundRecord:
            return dataclasses.replace(_rec("d_x", **kw), evidence=evidence)

        for evidence in ({}, {"value": [1]}, {"pr_number": True}, {"pr_number": "7"}, {"pr_number": 7, "unit": 5}):
            self.assertIn("d_x cannot be read", str(r.governing_round([_rec("d_1"), raw(evidence)], self.subject).refusal))
            self.assertIn("d_x cannot be read", str(r.governing_round([raw(evidence)], self.subject).refusal))
            self.assertEqual(self._governs(raw(evidence), _rec("d_1")), "d_1")
            for kw in ({"superseded": True}, {"slug": "other"}, {"owner": ("w2", "u")}):
                self.assertEqual(self._governs(_rec("d_1"), raw(evidence, **kw)), "d_1")
        self.assertEqual(self._governs(_rec("d_1"), raw({"pr_number": 8, "unit": 5})), "d_1")

    def test_a_round_reigns_until_the_next_active_one_of_its_unit_or_one_that_cannot_be_read(self):
        def reigns(*rounds: r.RoundRecord, workstream: str = "w") -> list[tuple[str, int]]:
            found = r.round_reigns(rounds, _target(), workstream)
            for record, end in found:  # it governed right until that position
                owner = r.RoundSubject(_target(), record.workstream, record.evidence["unit"])
                self.assertIs(r.governing_round(rounds[:end], owner).record, record)
                self.assertEqual(r.governing_round(rounds[:end + 1], owner).record is record, end == len(rounds))
            return [(record.decision_id, end) for record, end in found]

        one, two, three = _rec("d_1"), _rec("d_2", head_sha="x"), _rec("d_3")
        self.assertEqual(reigns(), [])
        self.assertEqual(reigns(one, two, three), [("d_1", 1), ("d_2", 2), ("d_3", 3)])
        for other in (_rec("d_x", superseded=True), _rec("d_x", ("w2", "u")), _rec("d_x", slug="other"), _rec("d_x", pr_number=8),
                      _rec("d_x", pr_number=None, branch="b")):
            self.assertEqual(reigns(one, other, two), [("d_1", 2), ("d_2", 3)], other)
        for unit in ("u2", None):
            self.assertEqual(reigns(one, _rec("d_x", ("w", unit)), two), [("d_1", 2), ("d_2", 3), ("d_x", 3)])
        self.assertEqual(reigns(_rec("d_0", pr_number=None, branch="b", linked=7), one), [("d_0", 1), ("d_1", 2)])
        self.assertEqual(reigns(_rec("d_1", ("w2", "u")), one, workstream="w2"), [("d_1", 2)])
        lost = dataclasses.replace(_rec("d_x"), evidence={})
        self.assertEqual(reigns(one, _rec("d_2", ("w", "u2")), lost, three), [("d_1", 2), ("d_2", 2), ("d_3", 4)])

    def _resolve(self, rounds: Any = (), cards: Any = (), **claim: Any) -> Any:
        found = r.resolve_subject(_target(), r.SubjectClaim(**claim), rounds, cards)
        owner = found.subject and (found.subject.workstream, found.subject.unit)
        return owner if found.refusal is None else (owner, found.refusal)

    def test_a_lone_reviewed_unit_needs_no_claim_and_several_need_one(self):
        one, two, far = _rec("d_1", ("w", "a"), ("c1",)), _rec("d_2", ("w", "b"), ("c2",)), _rec("d_3", ("v", "a"), ("c3",))
        self.assertIsNone(self._resolve())
        self.assertIsNone(self._resolve([_rec("d_9", pr_number=8)], [_on("c9", on_target=False)], workstream="w"))
        self.assertEqual(self._resolve([one, one]), ("w", "a"))
        self.assertEqual(self._resolve([one, far], workstream="v"), ("v", "a"))
        for rounds, claim in (([one, two], {}), ([one, two, far], {"workstream": "w"}), ([one, far], {}),
                              ([one, two], {"card_id": "t_metadata"})):
            owner, refusal = self._resolve(rounds, **claim)
            self.assertIsNone(owner)
            self.assertIn("cannot be determined: ", refusal)
        self.assertIn("w/a, w/b each", self._resolve([one, two, far], workstream="w")[1])
        self.assertEqual(self._resolve([one], workstream="v"), (("w", "a"), "Workstream v has no Verification of this target; "
                                                                "w/a reviewed it"))
        self.assertEqual(self._resolve([one, two], workstream="v")[0], None)
        self.assertEqual(self._resolve([_rec("d_1", ("", None))], workstream="v"), ("", None))
        self.assertIn("(no Workstream)/(no Unit)", self._resolve([_rec("d_1", ("", None)), one])[1])

    def test_a_card_or_panel_names_a_unit_never_a_round(self):
        old, new = _rec("d_1", ("w", "a"), ("c1",), superseded=True), _rec("d_2", ("w", "a"), ("c2",), panel_id="vp_1")
        other = _rec("d_3", ("w", "b"), ("c3", "c2x"))
        for claim in ({"card_id": "c1"}, {"card_id": "c2"}, {"panel_id": "vp_1"}, {"card_id": "c1", "workstream": "w"}):
            self.assertEqual(self._resolve([old, new, other], **claim), ("w", "a"), claim)
        self.assertIn("c1 belongs to w/a, not to Workstream v", self._resolve([old, new], card_id="c1", workstream="v")[1])
        shared = _rec("d_4", ("w", "b"), ("c2",))
        self.assertIn("names several Units", self._resolve([new, shared], card_id="c2")[1])
        self.assertIn("another target", self._resolve([new, _rec("d_5", cards=("c8",), pr_number=8)], card_id="c8")[1])
        self.assertIn("another target", self._resolve([new], [_on("c9", on_target=False)], card_id="c9")[1])
        self.assertEqual(self._resolve([other], [_on("c7", unit="a")], card_id="c7"), ("w", "a"))
        self.assertIn("does not prove", self._resolve([other], [_on("c7", unit=None)], card_id="c7")[1])

    def test_a_build_names_a_unit_only_through_its_rounds(self):
        one, two = _rec("d_1", ("w", "a"), parent="b1"), _rec("d_2", ("w", "b"), parent="b2")
        self.assertEqual(self._resolve([one, two], card_id="b1"), ("w", "a"))
        self.assertIn("cannot be determined", self._resolve([one, dataclasses.replace(two, parent="b1")], card_id="b1")[1])
        self.assertIn("another target", self._resolve([one, _rec("d_3", pr_number=8, parent="b3")], card_id="b3")[1])

    def test_unrostered_cards_count_unless_something_else_could_own_them(self):
        one = _rec("d_1", ("w", "a"), ("c1",))
        self.assertEqual(self._resolve([], [_on("c1", unit=None)]), ("w", None))
        self.assertEqual(self._resolve([one], [_on("c1", "v"), _on("c2", unit=None), _on("c3", "", None)]), ("w", "a"))
        self.assertIn("v/(no Unit), w/a", self._resolve([one], [_on("c2", "v", None)])[1])
        self.assertIn("w/a, w/b", self._resolve([one], [_on("c2", unit="b")])[1])
        self.assertEqual(self._resolve([dataclasses.replace(one, superseded=True)], [_on("c1", unit=None)]), ("w", "a"))

    def test_only_a_card_proven_another_units_is_foreign(self):
        rounds = [_rec("d_1", cards=("mine", "odd")), _rec("d_2", ("w", "b"), ("named", "strayed")),
                  _rec("d_3", ("w", "b"), ("past",), pr_number=8)]
        cards = [_on("mine", unit=None), _on("odd", "v", "b"), _on("named", unit=None), _on("strayed", "", None),
                 _on("far", "v"), _on("sibling", unit="b"), _on("ours"), _on("loose", unit=None), _on("blank", "", None),
                 _on("past", unit=None), _on("away", "v", on_target=False)]
        self.assertEqual(r.foreign_card_ids(self.subject, rounds, cards), {"named", "strayed", "far", "sibling"})

    def test_a_roster_naming_another_reviews_card_is_not_one_review(self):
        def mixed(card: r.SubjectCard, **evidence: Any) -> bool:
            return r.mixed_roster(_rec("d_1", cards=("c1",), **evidence), [_on("c0", "v", "b"), card]) is not None

        self.assertFalse(any(map(mixed, (_on("c1"), _on("c1", "", None), _on("c1", on_target=False)))))
        self.assertTrue(all(map(mixed, (_on("c1", "v"), _on("c1", unit="b")))))
        self.assertTrue(mixed(_on("c1", on_target=False), panel_id="vp_1"))
        self.assertFalse(mixed(_on("c1"), panel_id="vp_1"))
        self.assertIsNone(r.mixed_roster(_rec("d_1", ("", "u"), ("c1",)), [_on("c1", "v")]))
        self.assertIn("d_1 of w/(no Unit) names Card c1", str(r.mixed_roster(_rec("d_1", ("w", None), ("c1",)), [_on("c1")])))
