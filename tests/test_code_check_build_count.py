"""The Verify CLI must not turn a Build count into a Retry verdict."""

import json
import unittest
from typing import Any

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo, start_legacy_gate_stub, stop_legacy_gate_stub
from tests._repo_fixtures import _cli, _register, known_workstream
from tests.test_findings_ledger import CODE, REPO, SHA1, SHA2, WS, _bodies, _seed, card, run
from tests.test_merge_only_build import CONFLICT, admit
from tests.test_rebase_only import PR, REPO as MERGE_REPO, fixture, round_cards, verified
from tests.test_verify_panel import TWO_VENDORS

from factonio.verification.review_correction import SURFACE_RULE


class TestCodeCheckBuildCount(unittest.TestCase):
    def test_second_build_after_timely_pass_is_not_a_retry(self):
        with isolated_hermes_home(stores=True) as home:
            repo, base, head = _feature_repo(home, harness=False)
            _register_repo(repo, specs=(WS,))
            known_workstream(WS)
            _seed([card("t_b1", "build", 0), card("t_c1", "code", 1),
                   card("t_v1", "behavior", 2), card("t_b2", "build", 5)],
                  {"t_b1": [run(head_sha=base)], "t_c1": [run("pass", [], head_sha=base)],
                   "t_v1": [run("pass", [], head_sha=base)], "t_b2": [run(head_sha=head)]})
            cli = _cli()
            rc, out, err = cli("status", "--workstream", WS, "--json")
            self.assertEqual(rc, 0, (out, err))
            ws = json.loads(out)["workstreams"][WS]
            self.assertEqual(ws["units"]["u1"]["retries"], 0)
            self.assertEqual(ws["retry_explanation"]["units"]["u1"][-1]["reason"], "round_passed")
            rc, out, err = cli("verify", REPO, "--workstream", WS, "--unit", "u1", "--branch", "feat",
                               "--head-sha", head, "--rigor", "standard", "--json")
            self.assertEqual(rc, 0, (out, err))
            body = _bodies()[json.loads(out)["verify_code_task_id"]]
        section = next(s for s in body.split("\n## ") if "2 Build Cards" in s)
        self.assertIn("blocking `code` finding with rule `no unrequested public surface`", section)
        self.assertNotIn("retry", section.casefold())


def section(builds: int) -> str:
    return (f"Multiple Build Cards: No Unrequested Public Surface\nThis Unit has {builds} Build Cards. Any public parameter, "
            "route, agent tool or CLI flag the Change adds and `spec.md` does not ask for is a blocking `code` finding with "
            "rule `no unrequested public surface`.\n")


class TestBuildCountHistories(unittest.TestCase):
    """Each history on its own board per rigor. `status` establishes what the Builds cost, independently of the Card."""

    setUpClass, tearDownClass = staticmethod(start_legacy_gate_stub), staticmethod(stop_legacy_gate_stub)

    def _verify(self, repo: str, rigor: str, builds: int, charges: list[tuple[str, str]]) -> None:
        from factonio.orchestrator import spawn_verification_pair, workstream_status

        def cost() -> tuple[int, list[tuple[str, str]]]:
            ws = workstream_status(workstream=WS)["workstreams"][WS]
            return ws["units"]["u1"]["retries"], [(r["state"], r["reason"]) for r in ws["retry_explanation"]["units"]["u1"]]

        expected = (sum(state == "charged" for state, _ in charges), charges)
        self.assertEqual(cost(), expected)
        before = set(_bodies())
        res = spawn_verification_pair(repo, WS, PR, unit="u1", rigor=rigor, head_sha=SHA2,
                                      panel_models=TWO_VENDORS if rigor == "high" else None)
        self.assertEqual(cost(), expected)
        new = {cid: body for cid, body in _bodies().items() if cid not in before}
        behavior = new.pop(res["verify_behavior_task_id"])
        lanes = res["panel"]["lanes"] if rigor == "high" else [res]
        self.assertEqual(set(new), {lane["verify_code_task_id"] for lane in lanes if lane.get("verify_code_task_id")})
        self.assertEqual(len(new), 2 if rigor == "high" else 1)
        for body in new.values():
            found = [s for s in body.split("\n## ") if "Build Cards" in s or SURFACE_RULE in s]
            self.assertEqual(found, [section(builds)] if builds > 1 else [])
        self.assertNotIn("Build Cards", behavior)
        self.assertNotIn(SURFACE_RULE, behavior)

    def _seeded(self, tasks: list[dict[str, Any]], runs: dict[str, Any], builds: int, charges: list[tuple[str, str]]) -> None:
        """``tasks`` beside two Builds of another Unit, verified at each rigor."""
        for rigor in ("standard", "high"):
            with self.subTest(rigor=rigor), isolated_hermes_home(stores=True) as home:
                _register(home, specs=(WS,))
                known_workstream(WS)
                _seed([*tasks, card("t_o1", "build", 8, unit="u2"), card("t_o2", "build", 9, unit="u2")], runs)
                self._verify(REPO, rigor, builds, charges)

    def test_timely_pass_counts_every_build(self):
        tasks, runs = round_cards(), verified(SHA1)
        charges = [("exempt", "first_build")]
        for builds in (2, 3):
            tasks = [*tasks, card(f"t_b{builds}", "build", 10 * builds), card(f"t_c{builds}", "code", 10 * builds + 1)]
            runs = {**runs, f"t_b{builds}": [run(head_sha=SHA2)], f"t_c{builds}": [run("pass", [], head_sha=SHA2)]}
            charges = [*charges, ("exempt", "round_passed")]
            with self.subTest(builds=builds):
                self._seeded(tasks, runs, builds, charges)

    def test_merge_only_build_counts(self):
        for rigor in ("standard", "high"):
            with self.subTest(rigor=rigor), fixture(CONFLICT, tasks=round_cards(), runs=verified) as fx:
                admit(fx, "mo-1")
                self._verify(MERGE_REPO, rigor, 2, [("exempt", "first_build"), ("exempt", "merge_only")])

    def test_charged_repair_reads_the_same(self):
        runs = {**verified(SHA1), "t_code": [run("reject", [CODE], head_sha=SHA1)], "t_b2": [run(head_sha=SHA2)]}
        self._seeded([*round_cards(), card("t_b2", "build", 5)], runs, 2, [("exempt", "first_build"), ("charged", "rejected")])

    def test_first_build_reviewed_again_has_no_section(self):
        self._seeded(round_cards(), {**verified(SHA1), "t_code": [run("reject", [CODE], head_sha=SHA1)]}, 1,
                     [("exempt", "first_build")])
