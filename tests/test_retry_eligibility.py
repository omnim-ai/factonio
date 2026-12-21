"""Unit `retry-eligibility` (#651, owner decision `d_61e8b5e4f4d1`): a specialist rejection or a code finding at either
severity drives one bounded same-Change Retry through the public `factonio_spawn_build` tool on an isolated board and
Decision Trail only when every source names one numbered Change at one full head; non-code, unbound or local-target
findings alone still refuse, and replay and the Retry limit behave as before (pure core:
tests/retry_eligibility_cases.py, tests/test_retry_limit.py `TestRetryEligibility`).

`TestNumberedRetry` holds the focused targets: each runs its pure matrix, then the public spawns.

Negative controls (`NEGATIVE_CONTROLS`): with ``FACTONIO_RETRY_ELIGIBILITY_FAULT=<name>`` this module runs with that
rule disabled, and each named test then fails (`test_retry_eligibility_each_negative_control_fails_its_named_tests`
proves it in-process), e.g. ``FACTONIO_RETRY_ELIGIBILITY_FAULT=aliasing python3 -m unittest
tests.test_retry_eligibility`` exits nonzero where the unfaulted run exits 0.
"""

from __future__ import annotations

import contextlib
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
from tests.test_findings_ledger import NC_SCENARIO, REPO, SHA2, SHA3, WS, _register, _seed  # noqa: E402
from tests.test_orchestrator_unit_guards import _call_tool, _tools  # noqa: E402
from tests.retry_eligibility_cases import (  # noqa: E402,F401  (the pure cases run here too, faulted or not)
    ADVICE, BEHAVIOR_ADVICE, HEADER, SEC, UNRELATED_LOCAL, TestRetryEligibilityBinding, assert_admission,
    assert_board_links, assert_complete_evidence, assert_local_target, assert_round_target, assert_specialist_status,
    bound_round, by_id, lane_round, panel, prior_round, set_report, superseded,
)
from tests._ledger_fixtures import card, run  # noqa: E402
from tests.test_retry_limit import _amend, _cards, _define_card, _rows  # noqa: E402

GAP = {**NC_SCENARIO, "kind": "verification", "severity": "non-blocking"}
BOARD = {"t_b1", "t_c1", "t_b2", "t_c2", "t_h2"}
NUMBERED = "a finding drives a Retry only on a numbered Change"
Edit = Callable[[list[Any], dict[str, Any], list[Any]], None]


def seed_round(advisory: Optional[dict[str, Any]] = None, *, specialist: Optional[dict[str, Any]] = None,
               behavior: tuple[str, list[Any]] = ("pass", []), round_change: Optional[dict[str, Any]] = None,
               change: Optional[Edit] = None, fixture: Optional[Callable[[], Any]] = None,
               trail_rows: tuple[dict[str, Any], ...] = ()) -> None:
    """`bound_round` (``fixture``: these ``(tasks, runs, rows)`` instead; ``change``: edited first) on the board, its
    rounds recorded through `record_spawn_verify` (``round_change``: other evidence, e.g. another Change), then
    ``trail_rows`` (e.g. a publication receipt)."""
    from factonio import trail
    from factonio.orchestrator.common import facade
    from factonio.orchestrator.verify import record_spawn_verify

    tasks, runs, rows = fixture() if fixture else bound_round(advisory, specialist=specialist, behavior=behavior)
    if change is not None:
        change(tasks, runs, rows)
    _seed(tasks, runs)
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


def persisted() -> tuple[set[str], int, int]:
    return set(_cards()), len(_rows("spawn_build")), len(_rows("spawn_assessment"))


class SpawnAssertions(unittest.TestCase):
    def assert_retry(self, out: dict[str, Any], optional: list[str], *, owed: tuple[str, ...] = (),
                     non_code: tuple[str, ...] = (), board: frozenset[str] = frozenset()) -> str:
        """One Build on Unit ``u1`` naming ``optional`` (with its safe evidence) apart from the ``owed`` repairs and
        the ``non_code`` work; nothing else persisted."""
        self.assertEqual((out["ok"], out["phase"], out["unit"]), (True, "build", "u1"), out)
        body = _cards()[out["task_id"]]["body"]
        ledger = body[body.index(fl.LEDGER_HEADING):]
        self.assertEqual(parse_mandatory_findings(body), list(owed))  # optional advice is never a mandatory correction
        self.assertEqual(ra.ledger_open_code_ids(body), list(owed))
        if optional:
            self.assertIn(f"requested for the open advisories {', '.join(f'`{i}`' for i in optional)}; fixing them "
                          "stays optional.", ledger)
        else:
            self.assertNotIn("requested for the open advisories", ledger)
        advisories = ledger.split(f"### {fl.GROUP_OPEN_ADVISORY}\n", 1)[1].split("\n### ", 1)[0]
        for fid in optional:
            self.assertIn(f"`{fid}`", advisories)
            self.assertIn(f"#### `{fid}`\n- group: {fl.GROUP_OPEN_ADVISORY}", ledger)  # its safe evidence
        non_code_group = ledger.split(f"### {fl.GROUP_OPEN_NON_CODE}\n", 1)[1].split("\n### ", 1)[0]
        self.assertEqual([i for i in non_code if f"`{i}`" in non_code_group], list(non_code))
        seeded = BOARD | board | ({"t_s2"} if "t_s2#1" in optional else set())
        self.assertEqual(persisted(), (seeded | {out["task_id"]}, 1, 0))
        return body

    def assert_refused(self, tools: dict[str, Any], *phrases: str) -> None:
        """The request returns ``ok: false`` with ``phrases`` in its error and persists no Card, assessment or spend."""
        before = persisted()
        out = spawn(tools)
        self.assertEqual((out["ok"], "retry_limit" in out, "task_id" in out), (False, False, False), out)
        for phrase in phrases:
            self.assertIn(phrase, out["error"])
        self.assertEqual(persisted(), before)

    def spawned(self, max_retries: int = 3, **seed: Any) -> tuple[dict[str, Any], Any]:
        """The public tools on a fresh isolated home (the previous one closed) holding ``seed_round(**seed)``."""
        tools = _tools()
        if getattr(self, "_home", None) is not None:
            self._home.close()
        self._home = contextlib.ExitStack()
        self.addCleanup(self._home.close)
        path = self._home.enter_context(isolated_hermes_home())
        _register(path, max_retries=max_retries)
        seed_round(**seed)
        return tools, path


def _fixture(make: Callable[..., Any], cid: str, edit: Optional[Edit] = None, **kw: Any) -> Callable[[], Any]:
    def build() -> Any:
        found = make(cid, **kw)
        if edit is not None:
            edit(*found)
        return found
    return build


class TestNumberedRetry(SpawnAssertions):
    """The four focused acceptance targets of the numbered-Change contract."""

    def test_complete_evidence(self):
        assert_complete_evidence(self)
        for name, cid, make, optional in (("specialist", "t_s2", lane_round, "t_s2#1"),
                                          ("code", "t_c2", lane_round, "t_c2#1"),
                                          ("behavior", "t_h2", lane_round, "t_h2#1"),
                                          ("prior-open code", "t_c2", prior_round, "t_c1#1")):
            with self.subTest(path=name):
                tools, _ = self.spawned(fixture=_fixture(make, cid))
                body = self.assert_retry(spawn(tools), [optional])
                if cid == "t_s2":
                    self.assertIn('"finding": "leak"', body)
        with self.subTest("a code finding and a specialist rejection beside a verification gap"):
            tools, _ = self.spawned(advisory=ADVICE, specialist=SEC, behavior=("inconclusive", [GAP]))
            self.assert_retry(spawn(tools), ["t_c2#1", "t_s2#1"], non_code=("t_h2#1",))
        with self.subTest("a blocking code finding stays owed beside optional advice"):
            tools, _ = self.spawned(advisory={**ADVICE, "severity": "blocking"}, specialist=SEC)
            self.assert_retry(spawn(tools), ["t_s2#1"], owed=("t_c2#1",))
        with self.subTest("replay"):
            tools, _ = self.spawned(specialist=SEC)
            first = spawn(tools, idempotency_key="k-651")
            again = spawn(tools, idempotency_key="k-651")
            self.assertEqual((again["ok"], again["task_id"]), (True, first["task_id"]))
            self.assertEqual((persisted()[0], persisted()[2]), (BOARD | {"t_s2", first["task_id"]}, 0))
        with self.subTest("a duplicate round"):
            tools, _ = self.spawned(specialist=SEC, change=lambda t, r, rows: rows.append({**rows[0], "id": "d_r2"}))
            self.assert_refused(tools, "only open advisories t_s2#1 remain and no repair is owed")
        with self.subTest("one missing value"):
            tools, _ = self.spawned(fixture=_fixture(lane_round, "t_c2", lambda t, r, rows: set_report(
                r, "t_c2", repo=None)))
            self.assert_refused(tools, "only open advisories t_c2#1 remain")
        with self.subTest("the exhausted budget"):
            tools, _ = self.spawned(max_retries=1, specialist=SEC)
            out = spawn(tools)
            self.assertIs(out["ok"], False, out)
            limit = out["retry_limit"]
            self.assertEqual({k: limit[k] for k in ("unit", "retries_used", "max_retries", "awaiting")},
                             {"unit": "u1", "retries_used": 1, "max_retries": 1, "awaiting": "assessment"})
            self.assertEqual(persisted(), (BOARD | {"t_s2", limit["assessment_task_id"]}, 0, 1))
            self.assertIn("`t_s2#1`", _cards()[limit["assessment_task_id"]]["body"])

    def test_round_target(self):
        assert_round_target(self)
        for name, cid, make in (("specialist", "t_s2", lane_round), ("prior-open behavior", "t_h2", prior_round)):
            for declared in ({"branch": "other", "base_branch": "dev"}, {"base_branch": "dev"}):
                with self.subTest(path=name, round=declared):
                    tools, _ = self.spawned(fixture=_fixture(make, cid), round_change=declared)
                    self.assert_refused(tools, "only open advisories", NUMBERED)
        with self.subTest("scenario work beside a rejection of another Change"):
            tools, _ = self.spawned(specialist=SEC, behavior=("inconclusive", [{**NC_SCENARIO, "severity": "non-blocking"}]),
                                    round_change={"pr_number": 8})
            self.assert_refused(tools, "t_h2#1 are scenario or verification findings", "never a Build Retry")

    def test_specialist_status(self):
        assert_specialist_status(self)
        for name, meta in (("another Change", {"pr_number": 8}), ("an unlinked local target", UNRELATED_LOCAL)):
            with self.subTest(build_report=name):
                tools, _ = self.spawned(fixture=_fixture(lane_round, "t_s2", lambda t, r, rows, m=meta: set_report(
                    r, "t_b2", **m)))
                self.assert_refused(tools, "only open advisories t_s2#1 remain")
        def gap(t: list[Any], r: dict[str, Any], rows: list[Any]) -> None:
            set_report(r, "t_h2", verdict="inconclusive", findings=[NC_SCENARIO])
        tools, _ = self.spawned(fixture=_fixture(lambda cid: superseded("advisory"), "", gap))
        _seed([_define_card()], {})
        out = _amend(tools, "scenario_fix")
        self.assertIs(out["ok"], True, out)
        body = _cards()[out["task_id"]]["body"]
        groups = {g: body.split(f"### {g}\n", 1)[1].split("\n### ", 1)[0] for g in (fl.GROUP_FIXED, fl.GROUP_OPEN_ADVISORY)}
        self.assertNotIn("`t_s2#1`", groups[fl.GROUP_FIXED])  # a pass, however matching, is no recorded fix
        self.assertIn("`t_s2#1`", groups[fl.GROUP_OPEN_ADVISORY])
        self.assertIn("`t_h2#1`", body.split(f"### {fl.GROUP_OPEN_NON_CODE}\n", 1)[1].split("\n### ", 1)[0])

    def test_local_target(self):
        assert_local_target(self)
        for cid in ("t_c2", "t_s2"):
            with self.subTest(lane=cid, link="a matching publication receipt"):
                tools, _ = self.spawned(fixture=_fixture(lane_round, cid, local=True), trail_rows=(published(),))
                self.assert_refused(tools, f"only open advisories {cid}#1 remain", NUMBERED, "never an unpublished branch")

        def blocking(t: list[Any], r: dict[str, Any], rows: list[Any]) -> None:
            set_report(r, "t_c2", verdict="reject", findings=[{**ADVICE, "severity": "blocking"}])
        for limit in (3, 1):
            with self.subTest("a blocking finding on the local target is owed, never a reason", max_retries=limit):
                tools, _ = self.spawned(max_retries=limit, fixture=_fixture(lane_round, "t_c2", blocking, local=True),
                                        trail_rows=(published(),))
                self.assert_refused(tools, "t_c2#1 are not bound to the Unit's reviewed Change", NUMBERED)
        with self.subTest("an independent reason: a Mechanical Verification failure"):
            tools, _ = self.spawned(fixture=_fixture(lane_round, "t_c2", blocking, local=True),
                                    trail_rows=(mechanical_failure(),))
            receipt = next(r["id"] for r in _rows("mechanical_verify"))
            self.assert_retry(spawn(tools), [], owed=("t_c2#1", f"{receipt}#1"))


class TestRetryEligibilitySpawns(SpawnAssertions):
    def test_retry_eligibility_a_first_panel_member_code_finding_starts_one_build(self):
        tools, _ = self.spawned(change=panel("t_c2", ADVICE))
        self.assert_retry(spawn(tools), ["t_c2#1"], board=frozenset({"t_c3", "t_h3"}))

    def test_retry_eligibility_a_later_panel_member_behavior_code_finding_starts_one_build(self):
        tools, _ = self.spawned(change=panel("t_h3", BEHAVIOR_ADVICE))
        self.assert_retry(spawn(tools), ["t_h3#1"], board=frozenset({"t_c3", "t_h3"}))

    def test_retry_eligibility_a_non_blocking_code_finding_on_a_pass_starts_one_build(self):
        tools, _ = self.spawned(advisory={"rule": "doc", "kind": "code", "severity": "non-blocking", "issue": "stale"})
        self.assert_retry(spawn(tools), ["t_c2#1"])

    def test_retry_eligibility_refuses_a_conflicting_or_crashed_report_alone(self):
        for name, edit in (("another head", lambda t, r, rows: set_report(r, "t_c2", head_sha=SHA3)),
                           ("crashed", lambda t, r, rows: r["t_c2"][0].update(outcome="crashed"))):
            with self.subTest(name):
                tools, _ = self.spawned(advisory=ADVICE, change=edit)
                self.assert_refused(tools)

    def test_retry_eligibility_an_unlinked_source_card_refuses(self):
        for cid in ("t_c2", "t_h2", "t_s2"):
            for parents in ((), ("t_b1",)):
                with self.subTest(lane=cid, parents=parents):
                    tools, _ = self.spawned(fixture=_fixture(
                        lane_round, cid, lambda t, r, rows, c=cid, p=parents: by_id(t, c).update(parents=p)))
                    self.assert_refused(tools, f"only open advisories {cid}#1 remain")

    def test_retry_eligibility_an_unbound_finding_never_falls_through_to_a_build_or_assessment(self):
        """A round of another Change binds nothing, whatever its verdict and the budget; a blocking finding with a
        conflicting head stays owed, yet starts neither a Build nor an assessment."""
        def other_change(verdict: str, blocking: bool) -> Edit:
            def edit(t: list[Any], r: dict[str, Any], rows: list[Any]) -> None:
                rows[0]["evidence"]["pr_number"] = 8
                set_report(r, "t_c2", verdict=verdict, findings=[{**ADVICE, "severity": "blocking"}] if blocking else [])
            return edit
        for limit in (3, 1):
            for verdict in ("pass", "inconclusive", "reject"):
                with self.subTest(max_retries=limit, verdict=verdict, finding="advice"):
                    tools, _ = self.spawned(max_retries=limit, specialist=SEC, change=other_change(verdict, False))
                    self.assert_refused(tools, "only open advisories t_s2#1 remain")
            with self.subTest(max_retries=limit, finding="blocking"):
                tools, _ = self.spawned(max_retries=limit, change=other_change("reject", True))
                self.assert_refused(tools, "t_c2#1 are not bound to the Unit's reviewed Change")

    def test_retry_eligibility_an_admitted_advice_retry_keeps_a_required_specialist_correction(self):
        """A required reviewer rejects, then passes without a recorded per-id fix: its finding stays a mandatory
        correction of the Retry an advisory Code Check finding on the newest round admits."""
        def fixture() -> Any:
            tasks, runs, rows = superseded("required", "required")
            tasks.append({**card("t_c4", "code", 10, header=HEADER.replace(SHA2, SHA3)), "parents": ("t_b3",)})
            runs["t_c4"] = [{**run("pass", [ADVICE], head_sha=SHA3, repo=REPO, pr_number=7, workstream=WS,
                                   unit="u1"), "id": 40}]
            rows[-1]["evidence"]["verify_code_task_id"] = "t_c4"
            return tasks, runs, rows
        tools, _ = self.spawned(fixture=fixture)
        self.assert_retry(spawn(tools), ["t_c4#1"], owed=("t_s2#1",),
                          board=frozenset({"t_s2", "t_b3", "t_s3", "t_c4"}))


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


def _round_claims_ignoring_local(row: Any, repo: str) -> Any:
    ev = {k: v for k, v in rounds.evidence_of(row).items() if k not in ("branch", "base_branch")}
    return _ROUND_CLAIMS({**row, "evidence": {**ev, "target_mode": "pr"}}, repo)


def _any_run_meta(run: Any) -> Any:
    meta = parse_json_dict(run.get("metadata")) if run is not None else {}
    return meta if meta.get("verdict") else None


_BINDING = "TestRetryEligibilityBinding."
NEGATIVE_CONTROLS: dict[str, tuple[str, Any, tuple[str, ...]]] = {
    "aliasing": ("factonio.verification.retry_assessment.round_cards", _naive_round_cards, (
        _BINDING + "test_retry_eligibility_every_panel_member_binds_once_through_its_round",
        "TestRetryEligibilitySpawns.test_retry_eligibility_a_first_panel_member_code_finding_starts_one_build")),
    "run-validation": ("factonio.verification.retry_assessment.report_meta", _any_run_meta, (
        _BINDING + "test_retry_eligibility_only_a_completed_consistent_newest_selected_run_binds",
        "TestRetryEligibilitySpawns.test_retry_eligibility_refuses_a_conflicting_or_crashed_report_alone")),
    "newest-run": ("factonio.verification.retry_assessment._newest", lambda *a: True, (
        _BINDING + "test_retry_eligibility_only_a_completed_consistent_newest_selected_run_binds",)),
    "specialist-decider": ("factonio.verification.findings_ledger._valid_decider", lambda *a: True, (
        _BINDING + "test_retry_eligibility_specialist_status_needs_a_recorded_status_not_a_pass",)),
    "board-link": ("factonio.verification.retry_assessment._linked", lambda *a: True, (
        _BINDING + "test_retry_eligibility_a_source_binds_only_through_its_board_link_to_the_rounds_build",
        "TestRetryEligibilitySpawns.test_retry_eligibility_an_unlinked_source_card_refuses")),
    "fallthrough": ("factonio.orchestrator.retry_limit.unbound_only_retry", lambda *a, **k: [], (
        "TestRetryEligibilitySpawns.test_retry_eligibility_an_unbound_finding_never_falls_through_to_a_build_or_"
        "assessment",)),
    "identity-declarations": ("factonio.verification.rounds.header_declarations", _first_declarations, (
        _BINDING + "test_retry_eligibility_a_card_declaring_a_repeated_or_malformed_identity_binds_in_no_lane",)),
    "report-identity": ("factonio.verification.rounds._declaration_pairs", _first_change_pairs, (
        _BINDING + "test_retry_eligibility_a_build_reporting_a_conflicting_identity_binds_nothing",)),
    "dimension-change": ("factonio.verification.retry_assessment.numbered_change", _numbered_ignoring_change, (
        _BINDING + "test_retry_eligibility_complete_numbered_evidence_binds_and_any_gap_or_difference_refuses",)),
    "round-local": ("factonio.verification.retry_assessment.round_claims", _round_claims_ignoring_local, (
        _BINDING + "test_retry_eligibility_a_pull_request_round_beside_a_local_declaration_refuses",)),
    "advisory-optional": ("factonio.verification.findings_ledger._advisory_entry", lambda *a: False, (
        _BINDING + "test_retry_eligibility_advice_is_optional_and_a_blocking_code_finding_stays_owed",
        "TestRetryEligibilitySpawns.test_retry_eligibility_a_non_blocking_code_finding_on_a_pass_starts_one_build")),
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
