"""Unit `retry-eligibility` (#651, owner decisions `d_61e8b5e4f4d1` and `d_670f1fb5f865`): only a required
specialist's rejection or a Code Check rejection with an open blocking code finding drives one bounded same-Change
Retry through the public `factonio_spawn_build` tool on an isolated board and Decision Trail, and only when every
source names one numbered Change at one full head; advice, an advisory specialist and Behavior Check alone refuse
before any assessment or spend, and replay and the Retry limit behave as before (pure core:
tests/retry_eligibility_cases.py, tests/test_retry_limit.py `TestRetryEligibility`).

`TestNumberedRetry` holds the focused targets: each runs its pure matrix, then the public spawns. Every refusal goes
through one assertion (`SpawnAssertions.assert_refused`): ``ok: false``, its explanation, nothing persisted.

Negative controls (`NEGATIVE_CONTROLS`): with ``FACTONIO_RETRY_ELIGIBILITY_FAULT=<name>`` this module runs with that
rule disabled, and each named test then fails (`test_retry_eligibility_each_negative_control_fails_its_named_tests`
proves it in-process), e.g. ``FACTONIO_RETRY_ELIGIBILITY_FAULT=aliasing python3 -m unittest
tests.test_retry_eligibility`` exits nonzero where the unfaulted run exits 0.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import unittest
from typing import Any, Callable, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import findings_ledger as fl, retry_assessment as ra, rounds  # noqa: E402  (sys.path set)
from factonio.verification.panel import parse_json_dict  # noqa: E402
from factonio.verification.panel_parts.stamps import card_header_block  # noqa: E402
from factonio.verification.review_correction import parse_mandatory_findings  # noqa: E402
from tests._mechanical_verify import (  # noqa: E402
    skipped_mechanical_verify, start_legacy_gate_stub, stop_legacy_gate_stub,
)
from tests.test_findings_ledger import NC_SCENARIO, REPO, SHA2, SHA3, WS, _register, _seed  # noqa: E402
from tests.test_orchestrator_unit_guards import _call_tool, _tools  # noqa: E402
from tests.retry_eligibility_cases import (  # noqa: E402,F401  (the pure cases run here too, faulted or not)
    ADVICE, BEHAVIOR_BLOCKER, BLOCKER, CHANGE, LANES, LOCAL_DECLARATIONS, POLICY_BREAKS, SEC, TestRetryEligibilityBinding,
    add_reviewer, assert_admission, assert_board_links, assert_complete_evidence, assert_local_target,
    assert_required_policy, assert_round_target, assert_specialist_status, bound_round, by_id, edit_header, header,
    lane_round, panel, prior_round, reverify_round, set_report, superseded,
)
from tests._ledger_fixtures import card, run  # noqa: E402
from tests.test_retry_limit import (  # noqa: E402
    _amend, _cards, _complete, _db, _define_card, _persisted, _rows, assert_spawn_refused,
)

setUpModule, tearDownModule = start_legacy_gate_stub, stop_legacy_gate_stub
GAP = {**NC_SCENARIO, "kind": "verification", "severity": "non-blocking"}
BOARD = {"t_b1", "t_c1", "t_b2", "t_c2", "t_h2"}
NUMBERED = "a finding drives a Retry only on a numbered Change"
NO_REASON = "give no reason to spend a Retry or start an assessment"
Edit = Callable[[list[Any], dict[str, Any], list[Any]], None]
POLICY = [{"id": "sec", "name": "Security", "role": "required", "brief": "Flag leaked secrets.", "model": None}]


def seed_round(code: Optional[dict[str, Any]] = BLOCKER, *, specialist: Optional[dict[str, Any]] = None,
               behavior: tuple[str, list[Any]] = ("pass", []), round_change: Optional[dict[str, Any]] = None,
               change: Optional[Edit] = None, fixture: Optional[Callable[[], Any]] = None,
               trail_rows: tuple[dict[str, Any], ...] = ()) -> None:
    """`bound_round` (``fixture``: these ``(tasks, runs, rows)`` instead; ``change``: edited first) on the board, its
    rounds recorded through `record_spawn_verify` (``round_change``: other evidence, e.g. another Change), then
    ``trail_rows`` (e.g. a publication receipt)."""
    from factonio import trail
    from factonio.orchestrator.common import facade
    from factonio.orchestrator.verify import record_spawn_verify

    tasks, runs, rows = fixture() if fixture else bound_round(code, specialist=specialist, behavior=behavior)
    if change is not None:
        change(tasks, runs, rows)
    _seed(tasks, {})
    with contextlib.closing(_db()) as conn, conn:  # each run keeps its fixture id: stamps name the run they read
        for t in tasks:
            for r in runs.get(t["id"], []):
                conn.execute("INSERT INTO task_runs (id, task_id, profile, status, started_at, ended_at, outcome, "
                             "metadata) VALUES (?, ?, 'factonio', ?, ?, ?, ?, ?)",
                             (r.get("id"), t["id"], r["outcome"], t["created_at"], t["created_at"] + 1, r["outcome"],
                              r["metadata"]))
    slug = str(facade().get_repo(REPO)["slug"])
    for row in rows:
        ev = {**row["evidence"], **(round_change or {})}
        target = {k: ev.pop(k) for k in ("target_mode", "branch", "base_branch", "head_sha")}
        ctx = {"workstream": WS, "slug": slug, "impl_card_id": row["card_id"], "pr": ev.pop("pr_number"),
               "target_info": target, "harness_present": False, "acceptance_path": None, "unit": ev.pop("unit")}
        record_spawn_verify(ctx, why="PR #7 opened", evidence=ev)
    for row in trail_rows:
        trail.log_decision(row["decision"], workstream=WS, repo_slug=slug, phase="publish", card_id=row["card_id"],
                           why="published", evidence=row["evidence"], result=row["result"])


def mechanical_failure() -> dict[str, Any]:
    """A failing Mechanical Verification receipt of Build ``t_b2`` (an independent Retry reason)."""
    return {"decision": "mechanical_verify", "card_id": "t_b2", "result": "fail",
            "evidence": {"status": "fail", "public_errors": ["ruff failed"], "unit": "u1"}}


def published() -> dict[str, Any]:
    """A ``publish_change`` receipt linking local branch ``feat`` (base ``main``) at the head to Change 7."""
    return {"decision": "publish_change", "card_id": "t_b2", "result": "published",
            "evidence": {"repo": REPO, "change_id": 7, "branch": "feat", "base_branch": "main", "head_sha": SHA2}}


def spawn(tools: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return _call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="Again", body="Fix it", unit="u1",
                      **extra)


def group(body: str, title: str) -> list[str]:
    section = body.split(f"\n### {title}\n", 1)[1].split("\n### ", 1)[0].split("\n## ", 1)[0]
    return [line.split("`")[1] for line in section.splitlines() if line.startswith("- `")]


class SpawnAssertions(unittest.TestCase):
    def assert_retry(self, out: dict[str, Any], reasons: list[str], *, owed: Optional[tuple[str, ...]] = None,
                     advice: tuple[str, ...] = (), non_code: tuple[str, ...] = (), board: frozenset[str] = frozenset(),
                     spent: int = 1) -> str:
        """One Build on Unit ``u1`` naming its qualifying ``reasons`` apart from the ``owed`` repairs (default: the
        reasons), the optional ``advice`` (with its safe evidence) and the ``non_code`` work; nothing else
        persisted."""
        self.assertEqual((out["ok"], out["phase"], out["unit"]), (True, "build", "u1"), out)
        body = _cards()[out["task_id"]]["body"]
        ledger = body[body.index(fl.LEDGER_HEADING):]
        owed = tuple(reasons) if owed is None else owed
        self.assertEqual(parse_mandatory_findings(body), list(owed))  # optional advice is never a mandatory correction
        self.assertEqual(ra.ledger_open_code_ids(body), list(owed))
        if reasons:
            self.assertIn(f"{fl.QUALIFYING_LABEL} {', '.join(f'`{i}`' for i in reasons)}.\n", ledger)
        else:
            self.assertNotIn(fl.QUALIFYING_LABEL, ledger)
        self.assertEqual(group(ledger, fl.GROUP_OPEN_ADVISORY), list(advice))
        for fid in advice:
            self.assertIn(f"#### `{fid}`\n- group: {fl.GROUP_OPEN_ADVISORY}", ledger)  # its safe evidence
        self.assertEqual(group(ledger, fl.GROUP_OPEN_NON_CODE), list(non_code))
        self.assertEqual(_persisted(), (BOARD | board | {out["task_id"]}, spent, 0))
        return body

    def assert_refused(self, tools: dict[str, Any], *phrases: str) -> None:
        """The shared public refusal (`test_retry_limit.assert_spawn_refused`): ``ok: false`` with ``phrases`` in its
        error, no Card, assessment or spend."""
        assert_spawn_refused(self, tools, *phrases, spawn=spawn)

    def spawned(self, max_retries: int = 3, *, policy: Optional[list[Any]] = None, seed: bool = True,
                **kw: Any) -> tuple[dict[str, Any], Any]:
        """The public tools on a fresh isolated home (the previous one closed) holding ``seed_round(**kw)``
        (``policy``: the Repository's specialist reviewers)."""
        tools = _tools()
        if getattr(self, "_home", None) is not None:
            self._home.close()
        self._home = contextlib.ExitStack()
        self.addCleanup(self._home.close)
        path = self._home.enter_context(isolated_hermes_home())
        _register(path, max_retries=max_retries)
        if policy is not None:
            registry = path / "plugin-data" / "factonio" / "repos.json"
            entries = json.loads(registry.read_text(encoding="utf-8"))
            for entry in entries.values():
                entry["specialist_reviewers"] = policy
            registry.write_text(json.dumps(entries), encoding="utf-8")
        if seed:
            seed_round(**kw)
        return tools, path


def _fixture(make: Callable[..., Any], cid: str, edit: Optional[Edit] = None, **kw: Any) -> Callable[[], Any]:
    def build() -> Any:
        found = make(cid, **kw)
        if edit is not None:
            edit(*found)
        return found
    return build


def _header(body: str) -> dict[str, Any]:
    found = rounds.header_declarations(body)
    return {k: found[k] for k in ("repo", "workstream", "unit", "pr", "head")}


class TestNumberedRetry(SpawnAssertions):
    """The four focused acceptance targets of the numbered-Change contract."""

    def produce(self, role: str, max_retries: int = 3) -> dict[str, Any]:
        """A normal numbered Build of Unit ``u1`` handed off to Verify (`spawn_verification_pair` on Change 7 at
        ``SHA2``), its saved Build header read back fresh, and its round's Verdicts completed: ``role`` ``code``
        rejects with a blocker, ``specialist`` (required reviewer ``sec``) rejects beside a passing built-in round.
        Returns ``{tools, build, code, behavior, specialist}``."""
        from factonio.orchestrator import spawn_verification_pair
        from factonio.orchestrator.build import stamp_build_target

        tools, _ = self.spawned(max_retries, policy=POLICY if role == "specialist" else None, seed=False)
        build = spawn(tools)["task_id"]  # the Unit's first Build: no ledger, no finding
        self.assertEqual(_header(_cards()[build]["body"])["pr"], None)  # created before its Change exists
        _complete(build, {"head_sha": SHA2, **CHANGE})
        out = spawn_verification_pair(REPO, WS, 7, impl_card_id=build, head_sha=SHA2, unit="u1")
        self.assertEqual(_header(_cards()[build]["body"]), {"repo": REPO, "workstream": WS, "unit": "u1",
                                                            "pr": (REPO, 7), "head": SHA2})  # the saved header itself
        saved = _cards()[build]["body"]
        self.assertIs(stamp_build_target(None, build, workstream=WS, full_repo=REPO, pr=7, head=SHA2), True)
        self.assertEqual(_cards()[build]["body"], saved)  # a replayed handoff changes nothing
        self.assertIs(stamp_build_target(None, build, workstream=WS, full_repo=REPO, pr=8, head=SHA2), False)
        self.assertEqual(_cards()[build]["body"], saved)  # a conflicting one is never written
        code, behavior = out["verify_code_task_id"], out["verify_behavior_task_id"]
        _complete(code, {"verdict": "reject" if role == "code" else "pass", "findings": [BLOCKER] if role == "code"
                         else [], "head_sha": SHA2, **CHANGE})
        _complete(behavior, {"verdict": "pass", "findings": [], "head_sha": SHA2, "scenarios_run": [], **CHANGE})
        specialist = (out.get("specialist_cards") or [None])[0]
        if specialist is not None:
            _complete(specialist, {**SEC, "head_sha": SHA2})
        return {"tools": tools, "build": build, "code": code, "behavior": behavior, "specialist": specialist}

    def reverify(self, made: dict[str, Any], mark: str) -> tuple[str, dict[str, Any]]:
        """The required correction ``made`` (`produce`) authorized drives one Retry Build; that Build's normal numbered
        handoff to Verify at ``SHA3`` gives the same required reviewer a Card stamped with only its own open id, which
        it reports ``mark`` with evidence beside a pass, while a Code Check blocker rejects. Returns ``(the
        correction's id, the second spawn_verification_pair result)``."""
        from factonio.orchestrator import spawn_verification_pair

        old = f"{made['specialist']}#1"
        retry = spawn(made["tools"])
        self.assertEqual(parse_mandatory_findings(_cards()[retry["task_id"]]["body"]), [old], retry)
        _complete(retry["task_id"], {"head_sha": SHA3, **CHANGE})
        out = spawn_verification_pair(REPO, WS, 7, impl_card_id=retry["task_id"], head_sha=SHA3, unit="u1")
        later = _cards()[out["specialist_cards"][0]]["body"]
        self.assertEqual(rounds.parse_prior_findings_stamp(later), {old: ("code", "blocking")})
        run_id, head = rounds.parse_prior_sources_stamp(later)[old]
        self.assertEqual((run_id is not None and run_id.isdigit(), head), (True, SHA2))
        self.assertIn(f"- `{old}` (`code/blocking`", later)
        brief = later.index("## Specialist Brief\n")  # its own ids only: never a Card's finding text
        self.assertEqual((later[:brief].count("leak"), "recorded:" in later), (0, False))
        _complete(out["verify_code_task_id"], {"verdict": "reject", "findings": [BLOCKER], "head_sha": SHA3, **CHANGE})
        _complete(out["verify_behavior_task_id"], {"verdict": "pass", "findings": [], "head_sha": SHA3,
                                                   "scenarios_run": [], **CHANGE})
        _complete(out["specialist_cards"][0], {**SEC, "verdict": "pass", "reason": "re-reviewed", "findings": [],
                                               "head_sha": SHA3, "prior_findings": [
                                                   {"id": old, "status": mark, "evidence": "re-ran the leak probe"}]})
        return old, out

    def test_complete_evidence(self):
        assert_complete_evidence(self)
        assert_admission(self)
        for role in ("code", "specialist"):
            with self.subTest(producer=role):
                made = self.produce(role)
                fid = f"{made[role]}#1"
                before = _persisted()
                out = spawn(made["tools"])
                self.assertEqual((out["ok"], _persisted()[1:]), (True, (before[1] + 1, 0)), out)
                body = _cards()[out["task_id"]]["body"]
                self.assertEqual(parse_mandatory_findings(body), [fid])
                self.assertIn(f"{fl.QUALIFYING_LABEL} `{fid}`.\n", body)
        with self.subTest("a Code Check blocker beside advice, a required rejection and a verification gap"):
            tools, _ = self.spawned(specialist=SEC, behavior=("inconclusive", [GAP]),
                                    change=lambda t, r, rows: set_report(r, "t_c2", findings=[BLOCKER, ADVICE]))
            self.assert_retry(spawn(tools), ["t_c2#1", "t_s2#1"], advice=("t_c2#2",), non_code=("t_h2#1",),
                              board=frozenset({"t_s2"}))
        with self.subTest("a required rejection beside a passing built-in round"):
            tools, _ = self.spawned(code=None, specialist=SEC)
            body = self.assert_retry(spawn(tools), ["t_s2#1"], board=frozenset({"t_s2"}))
            self.assertIn('"finding": "leak"', body)
        with self.subTest("a prior Code Check blocker reported open"):
            tools, _ = self.spawned(fixture=_fixture(prior_round, "t_c2"))
            self.assert_retry(spawn(tools), ["t_c1#1"])
        advice_only = "remain and no repair is owed; an advisory is optional and never spends a Retry"
        for name, fixture, phrase in (("advice", _fixture(lane_round, "t_c2", finding=ADVICE), advice_only),
                                      ("Behavior Check", _fixture(lane_round, "t_h2"), NO_REASON),
                                      ("an advisory specialist", _fixture(lane_round, "t_s2", role="advisory"),
                                       advice_only)):
            for limit in (3, 1):
                with self.subTest(f"{name} alone", max_retries=limit):  # no spend, no assessment, whatever the budget
                    tools, _ = self.spawned(max_retries=limit, fixture=fixture)
                    self.assert_refused(tools, phrase, "only a required specialist's rejection or a Code Check "
                                        "rejection with an open blocking code finding does")
        with self.subTest("replay"):
            tools, _ = self.spawned(code=None, specialist=SEC)
            first = spawn(tools, idempotency_key="k-651")
            again = spawn(tools, idempotency_key="k-651")
            self.assertEqual((again["ok"], again["task_id"]), (True, first["task_id"]))
            self.assertEqual((_persisted()[0], _persisted()[2]), (BOARD | {"t_s2", first["task_id"]}, 0))
        with self.subTest("a duplicate round"):
            tools, _ = self.spawned(change=lambda t, r, rows: rows.append({**rows[0], "id": "d_r2"}))
            self.assert_refused(tools, "t_c2#1", NO_REASON)
        with self.subTest("one missing value"):
            tools, _ = self.spawned(fixture=_fixture(lane_round, "t_c2", lambda t, r, rows: set_report(
                r, "t_c2", repo=None)))
            self.assert_refused(tools, "t_c2#1", NO_REASON)
        with self.subTest("the exhausted budget"):
            tools, _ = self.spawned(max_retries=1, code=None, specialist=SEC)
            out = spawn(tools)
            self.assertIs(out["ok"], False, out)
            limit = out["retry_limit"]
            self.assertEqual({k: limit[k] for k in ("unit", "retries_used", "max_retries", "awaiting")},
                             {"unit": "u1", "retries_used": 1, "max_retries": 1, "awaiting": "assessment"})
            self.assertEqual(_persisted(), (BOARD | {"t_s2", limit["assessment_task_id"]}, 0, 1))
            self.assertIn("`t_s2#1`", _cards()[limit["assessment_task_id"]]["body"])

    def test_round_target(self):
        assert_round_target(self)
        for name, cid, make in (("specialist", "t_s2", lane_round), ("code", "t_c2", lane_round),
                                ("prior-open code", "t_c2", prior_round)):
            for declared in ({"branch": "other", "base_branch": "dev"}, {"base_branch": "dev"},
                             LOCAL_DECLARATIONS["local mode"]):
                with self.subTest(path=name, round=declared):
                    tools, _ = self.spawned(fixture=_fixture(make, cid), round_change=declared)
                    self.assert_refused(tools, NO_REASON, NUMBERED)
            with self.subTest(path=name, url="the same path and number on another host"):
                tools, _ = self.spawned(fixture=_fixture(make, cid, lambda t, r, rows, c=cid: set_report(
                    r, c, published_pr="https://ghe.example.com/acme/svc/pull/7")))
                self.assert_refused(tools, NO_REASON)
        with self.subTest("a later Code Check rejecting on an old id whose prior stamp says none"):
            def none(t: list[Any], r: dict[str, Any], rows: list[Any]) -> None:
                edit_header(by_id(t, "t_c2"), lambda h: "".join(
                    f"{x}\n" for x in h.rstrip("\n").split("\n") if not x.startswith("- Prior"))
                    + "- Prior findings: none\n- Prior finding sources: none\n")
            tools, _ = self.spawned(fixture=_fixture(prior_round, "t_c2", none))
            self.assert_refused(tools, "t_c1#1", NO_REASON)
        for verdict in ("pass", "inconclusive"):
            with self.subTest("a prior blocker whose own Code Check did not reject", verdict=verdict):
                tools, _ = self.spawned(fixture=_fixture(prior_round, "t_c2", lambda t, r, rows, v=verdict: set_report(
                    r, "t_c1", verdict=v)))
                self.assert_refused(tools, "t_c1#1", NO_REASON)
        with self.subTest("a re-Verify of the same Build keeps an earlier evidenced blocker owed and qualifying"):
            tools, _ = self.spawned(fixture=reverify_round)
            self.assert_retry(spawn(tools), ["t_c1#1"])
        for name, finding in (("an empty finding", {}), ("no severity", {k: v for k, v in BLOCKER.items()
                                                                        if k != "severity"})):
            with self.subTest("a Code Check finding without its explicit classification", finding=name):
                tools, _ = self.spawned(fixture=_fixture(lane_round, "t_c2", finding=finding))
                self.assert_refused(tools, "t_c2#1", NO_REASON)
        with self.subTest("a report naming the Repository by its registered slug"):
            from factonio.orchestrator.common import facade

            tools, _ = self.spawned(seed=False)
            slug = str(facade().get_repo(REPO)["slug"])
            seed_round(fixture=_fixture(lane_round, "t_c2", lambda t, r, rows: set_report(r, "t_c2", repo=slug)))
            self.assert_retry(spawn(tools), ["t_c2#1"])
        with self.subTest("scenario work beside a rejection of another Change"):
            tools, _ = self.spawned(specialist=SEC, behavior=("inconclusive", [{**NC_SCENARIO, "severity": "non-blocking"}]),
                                    round_change={"pr_number": 8})
            self.assert_refused(tools, "t_h2#1 are scenario or verification findings", "never a Build Retry")

    def test_specialist_status(self):
        assert_specialist_status(self)
        assert_required_policy(self)
        for name, edit in POLICY_BREAKS.items():
            with self.subTest("a required rejection without its round's policy evidence", policy=name):
                tools, _ = self.spawned(fixture=_fixture(lane_round, "t_s2", lambda t, r, rows, e=edit: e((t, r, rows))))
                self.assert_refused(tools, "t_s2#1", NO_REASON)
        for mark, owed in (("fixed", False), ("open", True)):
            with self.subTest("a normally produced later Card of the same required reviewer", mark=mark):
                made = self.produce("specialist")
                old, out = self.reverify(made, mark)
                nxt = spawn(made["tools"])
                body = _cards()[nxt["task_id"]]["body"]
                fresh = f"{out['verify_code_task_id']}#1"
                self.assertEqual(parse_mandatory_findings(body), [old, fresh] if owed else [fresh])
                self.assertEqual(old in group(body, fl.GROUP_FIXED), not owed)
        with self.subTest("the assessment of a normally produced fix agrees"):
            made = self.produce("specialist", max_retries=1)
            old, out = self.reverify(made, "fixed")
            limit = spawn(made["tools"])["retry_limit"]
            assessment = _cards()[limit["assessment_task_id"]]["body"]
            self.assertIn(old, group(assessment, fl.GROUP_FIXED))
            self.assertEqual(ra.ledger_open_code_ids(assessment), [f"{out['verify_code_task_id']}#1"])

        def authorized(source: str, decider: str, mark: Optional[str], *more: Callable[[Any], None]) -> Callable[[], Any]:
            """`superseded` (then ``more``), and a Code Check blocker ``t_c9`` on the newest round: an independent
            qualifying reason."""
            def make() -> Any:
                found = superseded(source, decider, mark)
                for edit in more:
                    edit(found)
                tasks, runs, rows = found
                build, head = rows[-1]["card_id"], rows[-1]["evidence"]["head_sha"]
                tasks.append({**card("t_c9", "code", 90, header=header(head)), "parents": (build,)})
                runs["t_c9"] = [{**run("reject", [BLOCKER], head_sha=head, **CHANGE), "id": 91}]
                rows[-1]["evidence"]["verify_code_task_id"] = "t_c9"
                return found
            return make
        board = frozenset({"t_s2", "t_b3", "t_s3", "t_c9"})
        with self.subTest("the same required reviewer's valid fix resolves it"):
            tools, _ = self.spawned(fixture=authorized("required", "required", "fixed"))
            body = self.assert_retry(spawn(tools), ["t_c9#1"], board=board)
            self.assertIn("t_s2#1", group(body, fl.GROUP_FIXED))
        for name, decider, mark in (("an advisory Card claiming it fixed", "advisory", "fixed"),
                                    ("a required pass alone", "required", None)):
            with self.subTest(f"{name} leaves it owed"):
                tools, _ = self.spawned(fixture=authorized("required", decider, mark))
                self.assert_retry(spawn(tools), ["t_c9#1"], owed=("t_s2#1", "t_c9#1"), board=board)
        with self.subTest("a valid fix stays fixed past an unstamped advisory rejection, in the assessment too"):
            later = {"verdict": "reject", "reason": "x", "findings": ["y"]}
            tools, _ = self.spawned(max_retries=1, fixture=authorized(
                "required", "required", "fixed",
                lambda f: add_reviewer(f, 5, "advisory", "5" * 40, result=later)))
            out = spawn(tools)
            assessment = _cards()[out["retry_limit"]["assessment_task_id"]]["body"]
            self.assertIn("t_s2#1", group(assessment, fl.GROUP_FIXED))
            self.assertNotIn("t_s2#1", ra.ledger_open_code_ids(assessment))
        with self.subTest("the amendment agrees"):
            def gap(t: list[Any], r: dict[str, Any], rows: list[Any]) -> None:
                set_report(r, "t_h2", verdict="inconclusive", findings=[NC_SCENARIO])
            for decider, fixed in (("required", True), ("advisory", False)):
                tools, _ = self.spawned(fixture=_fixture(lambda _c, d=decider: superseded("required", d), "", gap))
                _seed([_define_card()], {})
                out = _amend(tools, "scenario_fix")
                self.assertIs(out["ok"], True, out)
                body = _cards()[out["task_id"]]["body"]
                self.assertEqual("t_s2#1" in group(body, fl.GROUP_FIXED), fixed)
                self.assertEqual("t_s2#1" in group(body, fl.GROUP_OPEN_CODE), not fixed)
                self.assertIn("t_h2#1", group(body, fl.GROUP_OPEN_NON_CODE))

    def test_local_target(self):
        assert_local_target(self)
        for cid in ("t_c2", "t_s2"):
            for limit in (3, 1):
                with self.subTest(lane=cid, link="a matching publication receipt", max_retries=limit):
                    tools, _ = self.spawned(max_retries=limit, fixture=_fixture(lane_round, cid, local=True),
                                            trail_rows=(published(),))
                    self.assert_refused(tools, f"{cid}#1", NO_REASON, NUMBERED, "never an unpublished branch")
        with self.subTest("an independent reason: a Mechanical Verification failure"):
            tools, _ = self.spawned(fixture=_fixture(lane_round, "t_c2", local=True), trail_rows=(mechanical_failure(),))
            receipt = next(r["id"] for r in _rows("mechanical_verify"))
            self.assert_retry(spawn(tools), [f"{receipt}#1"], owed=("t_c2#1", f"{receipt}#1"))


class TestRetryEligibilitySpawns(SpawnAssertions):
    def test_retry_eligibility_a_first_panel_member_code_finding_starts_one_build(self):
        tools, _ = self.spawned(code=None, change=panel("t_c2", BLOCKER))
        self.assert_retry(spawn(tools), ["t_c2#1"], board=frozenset({"t_c3", "t_h3"}))

    def test_retry_eligibility_a_later_panel_member_code_finding_starts_one_build(self):
        tools, _ = self.spawned(code=None, change=panel("t_c3", BLOCKER))
        self.assert_retry(spawn(tools), ["t_c3#1"], board=frozenset({"t_c3", "t_h3"}))

    def test_retry_eligibility_a_panel_behavior_finding_starts_nothing(self):
        tools, _ = self.spawned(code=None, change=panel("t_h3", BEHAVIOR_BLOCKER))
        self.assert_refused(tools, "t_h3#1", NO_REASON)

    def test_retry_eligibility_refuses_a_conflicting_or_crashed_report_alone(self):
        for name, edit in (("another head", lambda t, r, rows: set_report(r, "t_c2", head_sha=SHA3)),
                           ("crashed", lambda t, r, rows: r["t_c2"][0].update(outcome="crashed"))):
            with self.subTest(name):
                tools, _ = self.spawned(change=edit)
                self.assert_refused(tools, NO_REASON)

    def test_retry_eligibility_an_unlinked_source_card_refuses(self):
        for cid in ("t_c2", "t_s2"):
            for parents in ((), ("t_b1",)):
                with self.subTest(lane=cid, parents=parents):
                    tools, _ = self.spawned(fixture=_fixture(
                        lane_round, cid, lambda t, r, rows, c=cid, p=parents: by_id(t, c).update(parents=p)))
                    self.assert_refused(tools, f"{cid}#1", NO_REASON)

    def test_retry_eligibility_a_legacy_build_header_never_qualifies(self):
        for stamp in ("- Pull Request:", "- Expected HEAD SHA:"):
            for cid in ("t_c2", "t_s2"):
                with self.subTest(removed=stamp, lane=cid):
                    tools, _ = self.spawned(fixture=_fixture(lane_round, cid, lambda t, r, rows, s=stamp: edit_header(
                        by_id(t, "t_b2"), lambda h: "".join(f"{x}\n" for x in h.rstrip("\n").split("\n")
                                                            if not x.startswith(s)))))
                    self.assert_refused(tools, f"{cid}#1", NO_REASON)

    def test_retry_eligibility_an_unbound_finding_never_falls_through_to_a_build_or_assessment(self):
        """A round of another Change binds nothing, whatever its verdict and the budget; a blocking finding stays
        owed, yet starts neither a Build nor an assessment."""
        for limit in (3, 1):
            for verdict in ("pass", "inconclusive", "reject"):
                with self.subTest(max_retries=limit, verdict=verdict):
                    tools, _ = self.spawned(max_retries=limit, change=lambda t, r, rows, v=verdict: (
                        rows[0]["evidence"].update(pr_number=8), set_report(r, "t_c2", verdict=v)))
                    self.assert_refused(tools, "t_c2#1", NO_REASON)

    def test_retry_eligibility_an_unspent_owner_extension_is_never_vetoed_by_non_code_work(self):
        """Code Check or required-specialist debt whose Build header lost its Change stamp is owed, never a reason. The
        owner's recorded ``complete_fix`` extension (the real assessment and `retry-decision` CLI) then starts the one
        Build it allows, with or without separately routed scenario / verification work; refused before it and once
        spent."""
        from tests.test_orchestrator_unit_guards import _run_cli
        from tests.test_retry_limit import _full_fix

        for cid in LANES:
            for kind in (None, "scenario", "verification"):
                with self.subTest(lane=cid, gap=kind):
                    gap = [{**NC_SCENARIO, "kind": kind}] if kind else []
                    tools, _ = self.spawned(1, fixture=_fixture(lane_round, cid, lambda t, r, rows, g=gap: g and set_report(
                        r, "t_h2", verdict="inconclusive", findings=g)))
                    assessment = spawn(tools)["retry_limit"]["assessment_task_id"]
                    _complete(assessment, _full_fix(assessment))
                    with contextlib.closing(_db()) as conn, conn:  # a legacy header: the debt is owed, no reason
                        body = conn.execute("SELECT body FROM tasks WHERE id = 't_b2'").fetchone()[0]
                        conn.execute("UPDATE tasks SET body = ? WHERE id = 't_b2'", ("".join(
                            line for line in body.splitlines(keepends=True) if not line.startswith("- Pull Request:")),))
                    refusal = ("t_h2#1", "scenario or verification findings") if kind else (f"{cid}#1", NO_REASON)
                    self.assert_refused(tools, *refusal)  # no owner decision yet
                    code, out = _run_cli("retry-decision", REPO, "--workstream", WS, "--unit", "u1", "--assessment",
                                         assessment, "--choice", "complete_fix", "--why", "owner says", "--confirm",
                                         "--json")
                    self.assertEqual(code, 0, out)
                    before, built = _persisted(), spawn(tools)
                    self.assertIs(built["ok"], True, built)
                    body = _cards()[built["task_id"]]["body"]
                    self.assertEqual(ra.parse_retry_decision_stamp(body), json.loads(out)["decision_id"])
                    self.assertEqual(parse_mandatory_findings(body), [f"{cid}#1"])  # the debt is carried, owed
                    self.assertNotIn(fl.QUALIFYING_LABEL, body)  # the extension is the reason, never the debt
                    self.assertEqual(group(body, fl.GROUP_OPEN_NON_CODE), ["t_h2#1"] if kind else [])
                    self.assertEqual(_persisted(), (before[0] | {built["task_id"]}, before[1] + 1, before[2]))
                    self.assert_refused(tools, *refusal)  # spent: the extension allows exactly one Build

    def test_retry_eligibility_a_resumed_review_keeps_its_completed_runs_evidence(self):
        """The owner's resume links each review Card it releases or creates under the pause hold Card (unassigned,
        absent from the Workstream's worker Cards): that edge is no second work parent, so the completed review's
        rejection still binds through its one Build link and starts one Build."""
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.foundation.vocabulary import PAUSE_HOLD_KEY_PREFIX
        from tests.test_findings_ledger import _board

        for cid in LANES:
            with self.subTest(lane=cid):
                tools, _ = self.spawned(fixture=_fixture(lane_round, cid))
                with connect_closing(db_path=_board()) as conn:  # as `pause.ensure_hold` and `release_holds` do
                    hold = kb.create_task(conn, title=f"[pause] {WS}", tenant=WS, initial_status="blocked",
                                          idempotency_key=f"{PAUSE_HOLD_KEY_PREFIX}d_pause", workspace_kind="scratch")
                    kb.link_tasks(conn, hold, cid)
                    self.assertTrue(kb.complete_task(conn, hold, result="released", summary="resumed"))
                self.assert_retry(spawn(tools), [f"{cid}#1"], board=frozenset({hold, cid}))

    def test_retry_eligibility_verify_never_hands_off_a_build_naming_another_target(self):
        """`spawn_verification_pair` with ``impl_card_id`` refuses a Build whose own report or Unit names another
        Change, head or Unit, before Mechanical Verification when the head is known, and writes nothing: no stamp,
        Card or round. Its own target still verifies and is stamped."""
        from factonio.orchestrator import spawn_verification_pair

        tools, _ = self.spawned(seed=False)
        build = spawn(tools)["task_id"]
        _complete(build, {"head_sha": SHA2, **CHANGE})
        saved = (_cards()[build]["body"], set(_cards()), len(_rows("spawn_verify")))
        for name, (pr, head, unit) in {"another Change": (8, SHA2, "u1"), "another head": (7, SHA3, "u1"),
                                       "another Unit": (7, SHA2, "u2")}.items():
            gate = mock.Mock(side_effect=skipped_mechanical_verify)
            with self.subTest(name), mock.patch("factonio.orchestrator.run_mechanical_verify", gate):
                with self.assertRaisesRegex(ValueError, f"Build {build} names another .*Nothing was stamped"):
                    spawn_verification_pair(REPO, WS, pr, impl_card_id=build, head_sha=head, unit=unit)
                gate.assert_not_called()
                self.assertEqual((_cards()[build]["body"], set(_cards()), len(_rows("spawn_verify"))), saved)
        resolved = mock.Mock(side_effect=lambda *a, **k: {**skipped_mechanical_verify(*a, **k), "head_sha": SHA3})
        with self.subTest("a head only Mechanical Verification resolves"), \
                mock.patch("factonio.orchestrator.run_mechanical_verify", resolved):
            with self.assertRaisesRegex(ValueError, f"Build {build} names another head"):
                spawn_verification_pair(REPO, WS, 7, impl_card_id=build, unit="u1")
            self.assertEqual((_cards()[build]["body"], set(_cards()), len(_rows("spawn_verify"))), saved)
        _complete(build, {"head_sha": SHA2, **CHANGE, "published_pr": "https://ghe.example.com/acme/svc/pull/7"})
        with self.subTest("a Change URL on another host"), \
                mock.patch("factonio.orchestrator.run_mechanical_verify", skipped_mechanical_verify):
            with self.assertRaisesRegex(ValueError, f"Build {build} names another host"):
                spawn_verification_pair(REPO, WS, 7, impl_card_id=build, head_sha=SHA2, unit="u1")
            self.assertEqual((_cards()[build]["body"], set(_cards()), len(_rows("spawn_verify"))), saved)
        _complete(build, {"head_sha": SHA2, **CHANGE, "published_pr": f"https://github.com/{REPO}/pull/7"})
        out = spawn_verification_pair(REPO, WS, 7, impl_card_id=build, head_sha=SHA2, unit="u1")
        self.assertEqual((out["ok"], _header(_cards()[build]["body"])["pr"]), (True, (REPO, 7)))

    def test_retry_eligibility_only_an_unambiguous_registered_slug_is_an_alias(self):
        from factonio.orchestrator.guards import registered_scope

        entry = {"slug": "svc", "repo": REPO, "forge": "github"}
        for name, repos, aliases in (("registered", {"svc": {"repo": REPO}}, ["svc"]),
                                     ("another entry's full name", {"svc": {"repo": REPO}, "x": {"repo": "SVC"}}, []),
                                     ("unregistered", {"other": {"repo": "acme/other"}}, [])):
            with self.subTest(name), mock.patch("factonio.orchestrator.guards.list_repos", return_value=repos):
                self.assertEqual(registered_scope(entry)["aliases"], aliases)


# --- Negative controls -------------------------------------------------------------------------------------------

def _naive_round_cards(row: Any) -> list[tuple[str, Any]]:
    return [(c, lane) for c, lane, _ in rounds.round_card_entries(rounds.evidence_of(row))]


def _first_declarations(body: Any) -> dict[str, Any]:
    """Each header declaration's first valid reading, the rest ignored (no cardinality or malformed check)."""
    lines = card_header_block(body).split("\n")
    out: dict[str, Any] = {}
    for key, label, rx in rounds._DECLARATIONS:
        found = [v for v in (rounds._declared(body, key, line, rx) for line in lines if line.startswith(label))
                 if v is not rounds.INVALID]
        out[key] = found[0] if found else None
    return out


_REPORT_PAIRS, _NUMBERED, _ROUND_CLAIMS = rounds._declaration_pairs, rounds.numbered_change, rounds.round_claims
_URL_PAIRS, _SPECIALIST_RESULT = rounds._url_pairs, rounds._specialist_result
_CLAIMS = rounds._claims


def _first_change_pairs(meta: Any) -> list[Any]:
    """A report's declarations with only its first named Change, its other ones ignored."""
    found = _REPORT_PAIRS(meta)
    changes = [p for p in found if p[0] == "change"]
    return [p for p in found if p[0] != "change"] + changes[:1]


def _numbered_ignoring_change(sources: Any) -> Any:
    """`rounds.numbered_change` with every source's stated Change taken from the first: that comparison off."""
    first = next((c["change"] for c, _ in sources if isinstance(c, dict) and c.get("change") is not None), None)
    return _NUMBERED([({**c, "change": first} if isinstance(c, dict) and c.get("change") is not None else c, needed)
                      for c, needed in sources])


def _round_claims_ignoring_local(row: Any, repo: str, names: Any = None) -> Any:
    ev = {k: v for k, v in rounds.evidence_of(row).items() if k not in ("branch", "base_branch")}
    return _ROUND_CLAIMS({**row, "evidence": {**ev, "target_mode": "pr"}}, repo, names)


def _any_run_meta(run: Any) -> Any:
    meta = parse_json_dict(run.get("metadata")) if run is not None else {}
    return meta if meta.get("verdict") else None


def _headers_state_only_their_scope(card: Any, meta: Any, names: Any = None) -> list[Any]:
    """The `aa52cc5d` rule: a header need not state its Change and head (the report's fill the gap)."""
    return [(rounds.header_claims(card, names), ("repo", "workstream", "unit")),
            (rounds.report_claims(meta, names), rounds.NUMBERED)]


_BINDING = "TestRetryEligibilityBinding."
_SPAWNS = "TestRetryEligibilitySpawns."
NEGATIVE_CONTROLS: dict[str, tuple[str, Any, tuple[str, ...]]] = {
    "aliasing": ("factonio.verification.rounds.round_cards", _naive_round_cards, (
        _BINDING + "test_retry_eligibility_every_panel_member_binds_once_through_its_round",
        _SPAWNS + "test_retry_eligibility_a_first_panel_member_code_finding_starts_one_build")),
    "run-validation": ("factonio.verification.rounds.report_meta", _any_run_meta, (
        _BINDING + "test_retry_eligibility_only_a_completed_consistent_newest_selected_run_binds",
        _SPAWNS + "test_retry_eligibility_refuses_a_conflicting_or_crashed_report_alone")),
    "newest-run": ("factonio.verification.rounds._newest", lambda *a: True, (
        _BINDING + "test_retry_eligibility_only_a_completed_consistent_newest_selected_run_binds",)),
    "board-link": ("factonio.verification.rounds._linked", lambda *a: True, (
        _BINDING + "test_retry_eligibility_a_source_binds_only_through_its_board_link_to_the_rounds_build",
        _SPAWNS + "test_retry_eligibility_an_unlinked_source_card_refuses")),
    "fallthrough": ("factonio.orchestrator.retry_limit.unbound_only_retry", lambda *a, **k: [], (
        _SPAWNS + "test_retry_eligibility_an_unbound_finding_never_falls_through_to_a_build_or_assessment",)),
    "owner-extension": ("factonio.orchestrator.retry_limit.non_code_refusal", lambda ids, *a, **k: list(ids), (
        _SPAWNS + "test_retry_eligibility_an_unspent_owner_extension_is_never_vetoed_by_non_code_work",)),
    "hold-parent": ("factonio.orchestrator.guards.hold_ids", lambda conn, ids: set(), (
        _SPAWNS + "test_retry_eligibility_a_resumed_review_keeps_its_completed_runs_evidence",)),
    "identity-declarations": ("factonio.verification.rounds.header_declarations", _first_declarations, (
        _BINDING + "test_retry_eligibility_a_card_declaring_a_repeated_or_malformed_identity_binds_in_no_lane",)),
    "report-identity": ("factonio.verification.rounds._declaration_pairs", _first_change_pairs, (
        _BINDING + "test_retry_eligibility_a_build_reporting_a_conflicting_identity_binds_nothing",)),
    "dimension-change": ("factonio.verification.rounds.numbered_change", _numbered_ignoring_change, (
        _BINDING + "test_retry_eligibility_complete_numbered_evidence_binds_and_any_gap_or_difference_refuses",)),
    "round-local": ("factonio.verification.rounds.round_claims", _round_claims_ignoring_local, (
        _BINDING + "test_retry_eligibility_a_pull_request_round_beside_a_local_declaration_refuses",)),
    "build-header": ("factonio.verification.rounds.card_sources", _headers_state_only_their_scope, (
        _BINDING + "test_retry_eligibility_complete_numbered_evidence_binds_and_any_gap_or_difference_refuses",
        _SPAWNS + "test_retry_eligibility_a_legacy_build_header_never_qualifies")),
    "host": ("factonio.verification.rounds._url_pairs", lambda v: [p for p in _URL_PAIRS(v) if p[0] != "host"], (
        _BINDING + "test_retry_eligibility_complete_numbered_evidence_binds_and_any_gap_or_difference_refuses",)),
    "advisory-voter": ("factonio.verification.rounds._specialist_result",
                       lambda *a: _SPECIALIST_RESULT(*a[:-1], False), (
                           _BINDING + "test_retry_eligibility_specialist_status_needs_the_same_required_reviewers_valid_report",
                           _BINDING + "test_retry_eligibility_only_qualifying_sources_authorize_a_retry")),
    "prior-open": ("factonio.verification.retry_assessment._prior_open", lambda *a: None, (
        _BINDING + "test_retry_eligibility_a_prior_open_blocker_needs_its_validly_stamped_evidenced_report",)),
    "advisory-optional": ("factonio.verification.findings_ledger._advisory_entry", lambda *a: False, (
        _BINDING + "test_retry_eligibility_advice_is_optional_and_a_blocking_code_finding_stays_owed",)),
    "alias-after-merge": ("factonio.verification.rounds._claims", lambda pairs, names=None: _CLAIMS(pairs), (
        _BINDING + "test_retry_eligibility_a_registered_unambiguous_slug_names_the_repository",)),
    "built-in-status-binding": ("factonio.verification.findings_ledger.votes_with", lambda *a: True, (
        _BINDING + "test_retry_eligibility_only_the_findings_build_or_a_newer_one_fixes_it",
        _BINDING + "test_retry_eligibility_a_built_in_status_is_decided_only_by_reports_bound_as_its_own")),
    "change-id": ("factonio.verification.rounds.CHANGE_NUMBER_KEYS", ("pr_number",), (
        _BINDING + "test_retry_eligibility_a_report_numbering_another_change_by_change_id_qualifies_nothing",)),
    "advisory-head": ("factonio.verification.findings_ledger._entry_source", lambda s: True, (
        _BINDING + "test_retry_eligibility_an_advisory_finding_is_listed_only_under_the_head_its_run_reported",)),
}
FAULT = os.environ.get("FACTONIO_RETRY_ELIGIBILITY_FAULT", "").strip()
if FAULT:  # for this process only: the imported `TestRetryEligibilityBinding` runs under it too
    if FAULT not in NEGATIVE_CONTROLS:
        raise ValueError(f"FACTONIO_RETRY_ELIGIBILITY_FAULT must be one of {', '.join(NEGATIVE_CONTROLS)}")
    mock.patch(NEGATIVE_CONTROLS[FAULT][0], NEGATIVE_CONTROLS[FAULT][1]).start()


@unittest.skipIf(bool(FAULT), "the module already runs one negative control")
class TestRetryEligibilityNegativeControls(unittest.TestCase):
    def test_retry_eligibility_each_negative_control_fails_its_named_tests(self):
        loader = unittest.TestLoader()
        for name, (target, replacement, names) in NEGATIVE_CONTROLS.items():
            for test in names:
                passed, faulted = unittest.TestResult(), unittest.TestResult()
                loader.loadTestsFromName(test, sys.modules[__name__]).run(passed)
                with mock.patch(target, replacement):
                    loader.loadTestsFromName(test, sys.modules[__name__]).run(faulted)
                with self.subTest(control=name, test=test):
                    self.assertTrue(passed.wasSuccessful() and passed.testsRun == 1, passed.failures + passed.errors)
                    self.assertFalse(faulted.wasSuccessful(), f"{name} left {test} passing")


if __name__ == "__main__":
    unittest.main()
