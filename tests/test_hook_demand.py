"""Hook ``resource`` requests: schema validation, approval binding and the refusal to run them on a host that
defines no pool."""

from __future__ import annotations

import copy
import json
import shlex
import unittest
from pathlib import Path
from typing import Any

from tests._env import isolated_hermes_home
from tests._harness_fixtures import _commit_all, _make_repo, approval_stub

from factonio.harness import approval as ha
from factonio.harness import bootstrap_verify_harness, check_harness, run_harness_hooks
from factonio.harness import markdown as hm
from factonio.harness import runtime as hr
from factonio.harness import schema as hs

BROWSER = {"name": "browser", "slots": 2}
SUITE: dict[str, Any] = {"name": "suite", "kind": "custom", "command": "make e2e"}
LINT: dict[str, Any] = {"name": "lint", "kind": "static_check", "command": "make lint"}


def _manifest(*hooks: dict[str, Any], version: int = 4) -> dict[str, Any]:
    return {"schema_version": version, "phases": {k: [] for k in hs.PHASE_KEYS}, "feature_map": [],
            "hooks": copy.deepcopy(list(hooks))}


def _demand(hook: dict[str, Any], resource: Any = None) -> dict[str, Any]:
    return {**hook, "resource": BROWSER if resource is None else resource}


class TestDemandValidation(unittest.TestCase):
    def test_validation_accepts_a_request_in_schema_3_and_4_on_any_kind(self) -> None:
        for version in (3, 4):
            for hook in (SUITE, LINT):
                with self.subTest(version=version, kind=hook["kind"]):
                    self.assertEqual(hs.validate_manifest(_manifest(_demand(hook), version=version)), [])
        (hook,) = hs.validate_hooks([_demand(SUITE, {"slots": 4096, "name": "fixed_port"})])
        self.assertEqual(hook, {**SUITE, "optional": False, "resource": {"name": "fixed_port", "slots": 4096}})
        self.assertNotIn("resource", hs.validate_hooks([SUITE])[0])

    def test_validation_names_every_malformed_request(self) -> None:
        shape = "must be an object with exactly `name` and `slots`"
        cases: list[tuple[Any, str]] = [
            (raw, shape) for raw in (None, [], [BROWSER], "browser", 2, True, {}, {"name": "browser"}, {"slots": 1},
                                     {**BROWSER, "capacity": 9})]
        cases += [({**BROWSER, "name": n}, "resource name must match")
                  for n in ("", "Browser", "a-b", "browser ", "browser\n", "a" * 49, None, 1)]
        cases += [({**BROWSER, "slots": n}, "resource slots must be an integer from 1 through 4096")
                  for n in (0, -1, 4097, True, 1.0, "1", None, float("nan"))]
        for raw, why in cases:
            with self.subTest(raw=raw):
                (error,) = hs.validate_manifest(_manifest(LINT, {**SUITE, "resource": raw}))
                self.assertTrue(error.startswith("harness.json hooks invalid: hooks[1] (suite).resource is invalid: "),
                                error)
                self.assertIn(why, error)

    def test_validation_refuses_a_request_outside_a_schema_3_json_harness(self) -> None:
        hint = f"requires a schema_version 3 harness.json ({hs.MIGRATE_HINT})"
        self.assertEqual(hs.validate_manifest(_manifest(_demand(SUITE), version=2), allow_legacy_v2=True),
                         [f"harness.json hooks[0].resource {hint}"])
        # A request rendered into verify.md is parsed back, so a verify.md-only harness refuses it, never sheds it.
        rendered = hm.render_verify_md(_manifest(_demand(SUITE)))
        (hook,) = hm.parse_md_hooks(hm.split_sections(rendered)["Hooks"])
        self.assertEqual(hook["resource"], BROWSER)
        self.assertEqual(hs.hook_report_version_errors(None, [hook]), [f"hooks[0].resource {hint}"])


class TestDemandApproval(unittest.TestCase):
    """The approval core on in-memory records; `tests.test_harness_approval` covers a real owner grant."""

    @staticmethod
    def _digest(*hooks: dict[str, Any]) -> str:
        return ha.compute_harness_command_digest(_manifest(*hooks))[0]

    @staticmethod
    def _verdict(*hooks: dict[str, Any]) -> dict[str, Any]:
        digest, commands = ha.compute_harness_command_digest(_manifest(*hooks))
        return {"approved": True, "approval_key": "repo:x", "live_digest": digest, "approved_digest": digest,
                "commands": commands, "error": None}

    def _recheck(self, verdict: dict[str, Any], *hooks: dict[str, Any]) -> str | None:
        """Why ``hooks`` may not run under the already passed ``verdict``, None when they may."""
        try:
            ha.enforce_harness_approval("unused", approval=verdict, hooks=hs.validate_hooks(list(hooks)))
        except ha.HarnessApprovalError as exc:
            return str(exc)
        return None

    def test_approval_digest_binds_the_request_to_its_hook_and_command(self) -> None:
        twin = {**SUITE, "name": "twin"}
        approved = self._digest(_demand(SUITE), twin)
        self.assertEqual(self._digest(_demand(SUITE, {"slots": 2, "name": "browser"}), twin), approved)
        self.assertEqual(self._digest(_demand({**SUITE, "command": " make e2e "}), twin), approved)
        for label, hooks in {
            "dropped": (SUITE, twin), "added": (_demand(SUITE), _demand(twin)), "moved": (SUITE, _demand(twin)),
            "slots": (_demand(SUITE, {**BROWSER, "slots": 1}), twin),
            "name": (_demand(SUITE, {**BROWSER, "name": "gpu"}), twin),
            "hook": (_demand({**SUITE, "name": "other"}), twin),
        }.items():
            with self.subTest(label):
                self.assertNotEqual(self._digest(*hooks), approved)

    def test_approval_identity_of_undeclared_hooks_is_unchanged(self) -> None:
        plain = ha.extract_harness_commands(_manifest(SUITE, LINT))
        self.assertNotIn("hook_resources", plain)
        declared = ha.extract_harness_commands(_manifest(_demand(SUITE), LINT))
        self.assertEqual(declared.pop("hook_resources"),
                         [{"hook": "suite", "command": "make e2e", "resource": BROWSER}])
        self.assertEqual(declared, plain)

    def test_approval_recheck_refuses_a_shed_changed_or_added_request(self) -> None:
        verdict = self._verdict(_demand(SUITE), LINT)
        self.assertIsNone(self._recheck(verdict, _demand(SUITE), LINT))
        self.assertIsNone(self._recheck(verdict, LINT))
        for shed in (SUITE, {**SUITE, "name": "copy"}, {**LINT, "name": "suite"}):
            with self.subTest(shed=shed):
                self.assertIn("omit the `resource` their approved form declares", self._recheck(verdict, shed) or "")
        for other in (_demand(SUITE, {**BROWSER, "slots": 1}), _demand(LINT), _demand({**SUITE, "name": "copy"})):
            with self.subTest(other=other):
                self.assertIn("not in the approved command set", self._recheck(verdict, other) or "")

    def test_approval_recheck_of_hooks_sharing_a_command_keeps_each_ones_request(self) -> None:
        twin = {**SUITE, "name": "twin"}
        verdict = self._verdict(_demand(SUITE), twin)
        self.assertIsNone(self._recheck(verdict, _demand(SUITE), twin))
        self.assertIn("'suite' omit the `resource`", self._recheck(verdict, SUITE, twin) or "")
        self.assertIn("not in the approved command set", self._recheck(verdict, _demand(twin)) or "")


class TestDemandExecution(unittest.TestCase):
    @staticmethod
    def _repo(home: Path) -> tuple[Path, Path]:
        """A repository whose required ``suite`` (repeated) and optional ``extra`` request slots, and the directory
        where every hook command that runs leaves a file."""
        marks = home / "marks"
        marks.mkdir()

        def hook(name: str, **fields: Any) -> dict[str, Any]:
            return {"name": name, "kind": "custom", "command": f"touch {shlex.quote(str(marks / name))}", **fields}

        repo = _make_repo(home)
        res = bootstrap_verify_harness(str(repo), hooks=[
            hook("suite", resource=BROWSER, flake_runs=2), hook("extra", resource=BROWSER, optional=True),
            hook("plain")])
        assert res["written"], res
        _commit_all(repo, "harness")
        return repo, marks

    def test_validation_needs_no_approval_and_an_unapproved_run_starts_nothing(self) -> None:
        with isolated_hermes_home() as home:
            repo, marks = self._repo(home)
            checked = check_harness(str(repo))
            self.assertTrue(checked["ok"], checked["errors"])
            res = check_harness(str(repo), run_hooks=True)
            self.assertEqual((res["ok"], res["hook_results"]), (False, None))
            self.assertTrue(any("not approved by the owner" in e for e in res["errors"]), res["errors"])
            self.assertEqual(list(marks.iterdir()), [])

    def test_approval_alone_never_runs_a_request(self) -> None:
        for parallel in (False, True):
            with self.subTest(parallel=parallel), isolated_hermes_home() as home, approval_stub():
                repo, marks = self._repo(home)
                events: list[dict[str, Any]] = []
                res = run_harness_hooks(repo, parallel_hooks=parallel, progress_cb=events.append)
                self.assertEqual([p.name for p in marks.iterdir()], ["plain"])
                self.assertEqual((res["ok"], res["failed_required"]), (False, ["suite"]))
                why = "cannot reserve 2 slot(s) of host resource browser: this host has no resource policy"
                self.assertEqual(res["warnings"], [f"Required hook 'suite' (custom) failed: did not run: {why}",
                                                   f"Optional hook 'extra' (custom) failed: did not run: {why}"])
                for entry in res["results"][:2]:
                    self.assertEqual((entry["ok"], entry["exit_code"], entry["timed_out"], entry["duration_s"]),
                                     (False, None, False, 0.0))
                    self.assertEqual(entry["stderr"], f"hook did not run: {why}")
                self.assertEqual([e["name"] for e in events if e["event"] == "hook_started"], ["plain"])
                self.assertEqual({e["name"] for e in events if e["event"] == "hook_finished"},
                                 {"suite", "extra", "plain"})

    def test_a_refused_required_request_stops_the_later_hook_batches(self) -> None:
        with isolated_hermes_home() as home, approval_stub():
            repo, marks = self._repo(home)
            path = repo / ".factonio" / "harness.json"
            manifest = {**json.loads(path.read_text(encoding="utf-8")), "hook_batches": [["extra", "suite"], ["plain"]]}
            self.assertEqual(hs.validate_manifest(manifest), [])
            commands = ha.extract_harness_commands(manifest)
            self.assertEqual([e["hook"] for e in commands["hook_resources"]], ["suite", "extra"])
            self.assertEqual(commands["hook_batches"], manifest["hook_batches"])
            path.write_text(json.dumps(manifest), encoding="utf-8")
            res = run_harness_hooks(repo)
            self.assertEqual((res["ok"], res["failed_required"], res["skipped"]), (False, ["suite"], ["plain"]))
            self.assertEqual(list(marks.iterdir()), [])

    def test_validation_refuses_a_verify_md_only_request_before_running(self) -> None:
        with isolated_hermes_home() as home, approval_stub():
            repo, marks = self._repo(home)
            (repo / ".factonio" / "harness.json").unlink()
            self.assertEqual(hr.discover_harness(repo)["hooks"][0]["resource"], BROWSER)
            with self.assertRaisesRegex(ValueError, r"^hooks\[0\]\.resource requires a schema_version 3"):
                run_harness_hooks(repo)
            self.assertEqual(list(marks.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
