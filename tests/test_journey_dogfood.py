"""Factonio cold sidebar dogfood: the inactive journey-contract proposal
(`docs/examples/journey-contracts/factonio-cold-sidebar.json`) validates beside the live Harness without activating
anything, and `tools/journeys/cold_sidebar_probe.py` seeds an isolated synthetic home, measures every journey in fresh
processes and writes evidence Factonio evaluates: a smoke run is the positive control; a wrong workload, a wrong head,
an unmeetable target and an unseeded home (the boundary never observed) are the negative controls."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.adapters.reports.journey_perf import parse_journey_evidence  # noqa: E402
from factonio.foundation.journey_contract import validate_journey  # noqa: E402
from factonio.harness import schema as hs  # noqa: E402
from factonio.harness.check import journey_probe_errors  # noqa: E402
from factonio.harness.journey_eval import evaluate_journeys  # noqa: E402

PROBE = PLUGIN_ROOT / "tools" / "journeys" / "cold_sidebar_probe.py"
PROPOSAL = PLUGIN_ROOT / "docs" / "examples" / "journey-contracts" / "factonio-cold-sidebar.json"
IDS = ["factonio.sidebar.cold.complete", "factonio.sidebar.cold.concurrent-batch", "factonio.sidebar.cold.first-useful"]
SIGNALS = {"factonio.sidebar.cold.complete": "sidebar.inbox", "factonio.sidebar.cold.concurrent-batch": "sidebar.batch",
           "factonio.sidebar.cold.first-useful": "sidebar.workstreams"}
SMOKE_SCALE = {"workstreams": 3, "cards-per-workstream": 3, "trail-rows": 6}
INTEGRITY_CODES = {"invalid_evidence", "stale_evidence", "missing_evidence", "evidence_mismatch", "too_many_failures",
                   "insufficient_samples"}


def _proposal() -> dict[str, Any]:
    return json.loads(PROPOSAL.read_text(encoding="utf-8"))


def _head() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=PLUGIN_ROOT, capture_output=True, text=True,
                          check=True).stdout.strip()


def _env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_", "FACTONIO_"))}
    return {**env, **extra}


def _probe(*argv: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(PROBE), *argv], cwd=PLUGIN_ROOT, env=_env(**env), capture_output=True,
                          text=True, timeout=600, check=False)


def _contracts(**overrides: Any) -> list[tuple[str, Any]]:
    hook = _proposal()
    return [(hook["name"], validate_journey({**raw, **overrides})) for raw in hook["report"]["journeys"]]


def _codes(result: dict[str, Any]) -> dict[str, list[str]]:
    return {j["id"]: [v["code"] for v in j["violations"]] for j in result["journeys"]}


class TestColdSidebarProposal(unittest.TestCase):
    def test_the_proposal_is_a_valid_strict_two_second_max_contract_on_every_journey(self) -> None:
        hook = _proposal()
        [valid] = hs.validate_hooks([hook])
        journeys = valid["report"]["journeys"]
        self.assertEqual([j["id"] for j in journeys], IDS)
        for j in journeys:
            with self.subTest(j["id"]):
                self.assertEqual((j["statistic"], j["target"], j["target_comparison"], j["scope"], j["cache"],
                                  j["metric"], j["unit"], j["probe"]),
                                 ("max", 2000, "lt", "proxy", "cold", "latency", "ms",
                                  "tools/journeys/cold_sidebar_probe.py"))
                self.assertNotIn("ceiling", j)
                self.assertIn("excludes Desktop render", j["proxy_of"])
                self.assertEqual(j["end_boundary"]["signal"], SIGNALS[j["id"]])
        self.assertEqual({j["id"]: (j["phase"], j["concurrency"]) for j in journeys},
                         {"factonio.sidebar.cold.first-useful": ("first_useful_result", 1),
                          "factonio.sidebar.cold.complete": ("completion", 1),
                          "factonio.sidebar.cold.concurrent-batch": ("completion", 8)})
        self.assertEqual(journey_probe_errors(PLUGIN_ROOT, [hook]), [])

    def test_the_live_harness_stays_valid_and_carries_no_journey_contract(self) -> None:
        live = json.loads((PLUGIN_ROOT / ".factonio" / "harness.json").read_text(encoding="utf-8"))
        self.assertEqual(hs.validate_manifest(live), [])
        self.assertEqual([h["name"] for h in live["hooks"] if (h.get("report") or {}).get("parser") == "journey_perf"],
                         [])
        self.assertEqual(hs.validate_manifest({**live, "hooks": [*live["hooks"], _proposal()]}), [],
                         "the proposal must be adoptable into the live Harness as-is")


class TestColdSidebarProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="factonio-dogfood-")
        cls.out = Path(cls.tmp.name) / "build" / "evidence.json"
        cls.smoke = _probe("--scale", "smoke", "--out", str(cls.out))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def _evidence(self) -> Any:
        self.assertEqual(self.smoke.returncode, 0, self.smoke.stderr)
        return parse_journey_evidence(self.out.read_bytes())

    def test_a_smoke_run_writes_parseable_exact_head_evidence_for_every_journey(self) -> None:
        self._evidence()
        raw = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual((raw["schema_version"], raw["head_sha"], [j["id"] for j in raw["journeys"]]),
                         (1, _head(), IDS))
        self.assertEqual(raw["probe"]["scale"], "smoke")
        for j in raw["journeys"]:
            with self.subTest(j["id"]):
                self.assertEqual((j["workload_scale"], j["warmup"], len(j["samples"])), (SMOKE_SCALE, 0, 1))
                self.assertEqual([(s["outcome"], s["signal"]) for s in j["samples"]], [("success", SIGNALS[j["id"]])])

    def test_positive_control_smoke_evidence_satisfies_contracts_stated_for_its_own_workload(self) -> None:
        smoke = _contracts(workload={"description": "smoke", "scale": SMOKE_SCALE},
                           samples={"min": 1, "warmup": 0, "max_failures": 0, "timeout_ms": 30000})
        result = evaluate_journeys(smoke, self._evidence(), datetime.now(timezone.utc).date(), _head())
        raw = {j["id"]: j for j in json.loads(self.out.read_text(encoding="utf-8"))["journeys"]}
        for j in result["journeys"]:
            with self.subTest(j["id"]):
                self.assertEqual(set(_codes(result)[j["id"]]) & INTEGRITY_CODES, set())
                self.assertEqual((j["successes"], j["failures"], j["value_ms"]),
                                 (1, 0, raw[j["id"]]["samples"][0]["duration_ms"]))
                self.assertEqual(j["verdict"] == "met", j["value_ms"] < 2000)

    def test_negative_controls_wrong_workload_head_or_unmeetable_target_fail(self) -> None:
        evidence, today, head = self._evidence(), datetime.now(timezone.utc).date(), _head()
        proposal = evaluate_journeys(_contracts(), evidence, today, head)
        self.assertEqual({k: "evidence_mismatch" in v for k, v in _codes(proposal).items()}, dict.fromkeys(IDS, True))
        self.assertTrue(all(j["verdict"] == "failed" for j in proposal["journeys"]))
        stale = evaluate_journeys(_contracts(), evidence, today, "0" * 40)
        self.assertEqual({k: v[:1] for k, v in _codes(stale).items()}, dict.fromkeys(IDS, ["stale_evidence"]))
        tiny = _contracts(target=0.001, workload={"description": "smoke", "scale": SMOKE_SCALE},
                          samples={"min": 1, "warmup": 0, "max_failures": 0, "timeout_ms": 30000})
        missed = evaluate_journeys(tiny, evidence, today, head)
        self.assertEqual((_codes(missed), missed["target_misses"]), (dict.fromkeys(IDS, ["target_missed"]), IDS))

    def test_negative_control_an_unseeded_home_never_reports_the_end_boundary(self) -> None:
        with tempfile.TemporaryDirectory(prefix="factonio-empty-home-") as tmp:
            (Path(tmp) / ".hermes").mkdir()
            env = {"HOME": tmp, "HERMES_HOME": f"{tmp}/.hermes", "HERMES_KANBAN_DB": f"{tmp}/.hermes/kanban.db",
                   "PYTHONPATH": os.pathsep.join([str(PLUGIN_ROOT), str(PLUGIN_ROOT / "src")])}
            for kind in ("first_useful", "complete", "batch"):
                with self.subTest(kind):
                    run = subprocess.run([sys.executable, str(PROBE), "--_trial", kind, "--concurrency", "2",
                                          "--expected", json.dumps({"workstreams": 3})], cwd=tmp, env=_env(**env),
                                         capture_output=True, text=True, timeout=300, check=False)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    sample = json.loads(run.stdout)
                    self.assertEqual((sample["outcome"], sample["signal"]), ("failure", "sidebar.incomplete"))

    def test_contracts_come_from_the_hook_env_unknown_journeys_fail_closed_and_the_home_is_isolated(self) -> None:
        with tempfile.TemporaryDirectory(prefix="factonio-dogfood-env-") as tmp:
            out = Path(tmp) / "e.json"
            unknown = [{**_proposal()["report"]["journeys"][0], "id": "app.other"}]
            run = _probe("--scale", "smoke", "--out", str(out), FACTONIO_JOURNEY_CONTRACTS=json.dumps(unknown),
                         FACTONIO_HEAD_SHA="e" * 40)
            self.assertEqual((run.returncode, out.exists()), (1, False))
            self.assertIn("does not measure journey(s) ['app.other']", run.stderr)
            one = [_proposal()["report"]["journeys"][0]]
            real = Path(tmp) / "real-home"
            run = _probe("--scale", "smoke", "--out", str(out), FACTONIO_JOURNEY_CONTRACTS=json.dumps(one),
                         FACTONIO_HEAD_SHA="e" * 40, HERMES_HOME=str(real), HERMES_KANBAN_DB=str(real / "kanban.db"),
                         HERMES_DELEGATED_CHILD_CONTEXT="1")
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertFalse(real.exists(), "the probe seeds and reads only its own synthetic home")
            raw = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual((raw["head_sha"], [j["id"] for j in raw["journeys"]]), ("e" * 40, [one[0]["id"]]))


if __name__ == "__main__":
    unittest.main()
