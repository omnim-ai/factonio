"""A quick start must supply the document both Verify Cards point to."""

import json
import os
import stat
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo, change_base_stub
from tests._repo_fixtures import (TWO_VENDORS, _cli, _complete, _get_task, _task_count, _tools, _trail_rows,
                                  assigned_contract)


class TestDirectBuildSpec(unittest.TestCase):
    def test_quick_verify_links_spec_present_at_start(self) -> None:
        with isolated_hermes_home(stores=True) as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo)
            run = _cli()
            request = "Keep the last line when exporting a report."
            code, out, err = run("start", "acme/svc", request, "--mode", "quick", "--json")
            self.assertEqual(code, 0, (out, err))
            start = json.loads(out)
            self.assertEqual(start["phase"], "build")
            spec = Path(start["spec_path"])
            at_start = spec.read_text(encoding="utf-8") if spec.is_file() else None

            code, out, err = run("verify", "acme/svc", "--workstream", start["workstream"],
                                 "--branch", "feat", "--base-branch", "main", "--head-sha", head,
                                 "--rigor", "standard", "--json")
            self.assertEqual(code, 0, (out, err))
            result = json.loads(out)
            self.assertIn(f"Specification: `{spec}`", _get_task(result["verify_code_task_id"]).body)
            self.assertIsNotNone(at_start, "Quick Verify linked spec.md on Code Check but start created no file")
            assigned_contract(self, result, request.encode(), "request")
            self.assertIn(request, at_start)
            self.assertEqual(spec.read_text(encoding="utf-8"), at_start)



REQUEST = ("Export reports without dropping rows.\n\n## Non-goals\n- No new formats.\n\n```sh\nexport --all\n```\n"
           "Keep the final line.")


def _start(run: Any, request: str, *argv: str) -> dict[str, Any]:
    code, out, err = run("start", "acme/svc", request, *argv, "--json")
    assert code == 0, (out, err)
    return json.loads(out)


def _goals(text: str) -> str:
    """The Specification text from its Goals heading up to the next top-level section outside the request fence."""
    start = text.index("## Goals and acceptance criteria")
    return text[start:text.index("\n## Provenance", start) + 1]


def _verify(run: Any, workstream: str, head: str, *extra: str) -> tuple[int, dict[str, Any]]:
    code, out, _ = run("verify", "acme/svc", "--workstream", workstream, "--branch", "feat", "--base-branch", "main",
                       "--head-sha", head, *extra, "--json")
    return code, json.loads(out)


def _green(sha: str) -> Any:
    def gate(full_repo: str, pr: int, **kw: Any) -> dict[str, Any]:
        return {"ok": True, "head_sha": sha, "base_branch": "main", "contexts_truncated": False,
                "checks": {"passed": ["ci"], "failed": [], "pending": []}, "head_rollup_state": "SUCCESS",
                "approval_gates": [], "review_automation_running": False}
    return gate


class TestDirectSpecAtStart(unittest.TestCase):
    def test_quick_and_skip_define_record_the_full_request_in_goals(self) -> None:
        with isolated_hermes_home(stores=True) as home:
            repo, _, _ = _feature_repo(home, harness=False)
            _register_repo(repo)
            run = _cli()
            for argv in (("--mode", "quick", "--title", "Rows"), ("--skip-define", "--title", "Keep rows")):
                with self.subTest(argv=argv):
                    old_umask = os.umask(0)  # owner-only exactly, not merely by the umask
                    try:
                        start = _start(run, REQUEST, *argv)
                    finally:
                        os.umask(old_umask)
                    self.assertEqual(start["phase"], "build")
                    self.assertEqual(stat.S_IMODE(os.stat(start["spec_path"]).st_mode), 0o600)
                    text = Path(start["spec_path"]).read_text(encoding="utf-8")
                    self.assertIn(REQUEST, _goals(text))
                    self.assertIn("````text\n", text)  # a fence longer than the request's own
                    self.assertTrue(_get_task(start["task_id"]).body)
            define = _start(run, "A Define-led feature.", "--title", "Defined")
            self.assertEqual(define["phase"], "define")
            self.assertFalse(Path(define["spec_path"]).exists())  # Define still authors its own Specification

    def test_an_unrecordable_request_never_starts_its_build(self) -> None:
        from factonio import ledger
        from factonio.orchestrator import start_workstream

        with isolated_hermes_home(stores=True) as home:
            repo, _, _ = _feature_repo(home, harness=False)
            _register_repo(repo)
            before = _task_count()
            with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("unavailable")):
                from factonio.foundation.store_kanban import CardStateUnknown
                with self.assertRaises(CardStateUnknown) as refusal:
                    start_workstream("acme/svc", REQUEST, mode="quick")
                self.assertIsInstance(refusal.exception.__cause__, ledger.LedgerUnavailable)
            self.assertEqual((_task_count(), _trail_rows("start_workstream")), (before, []))
            self.assertEqual(ledger.histories("attempt.started"), {})
            started = start_workstream("acme/svc", REQUEST, mode="quick")
            self.assertEqual(ledger.read(started["workstream"])[0].type, "request.accepted")

    def test_retry_keeps_an_amendment_and_a_colliding_request_is_refused(self) -> None:
        with isolated_hermes_home(stores=True) as home:
            repo, _, _ = _feature_repo(home, harness=False)
            _register_repo(repo)
            run = _cli()
            from factonio import ledger
            first = _start(run, REQUEST, "--mode", "quick", "--title", "Rows")
            recorded = ledger.read(first["workstream"])
            spec = Path(first["spec_path"])
            amended = spec.read_text(encoding="utf-8") + "\n## Amendment\n- Also keep the header row.\n"
            spec.write_text(amended, encoding="utf-8")
            again = _start(run, REQUEST, "--mode", "quick", "--title", "Rows")
            self.assertEqual(again["task_id"], first["task_id"])
            self.assertEqual(ledger.read(first["workstream"]), recorded)
            self.assertEqual(spec.read_text(encoding="utf-8"), amended)
            before = _task_count()
            code, out, _ = run("start", "acme/svc", "Something else entirely.", "--mode", "quick", "--title", "Rows",
                               "--json")
            self.assertEqual(code, 1)
            self.assertIn(str(spec), json.loads(out)["error"])
            self.assertEqual((_task_count(), spec.read_text(encoding="utf-8")), (before, amended))

    def test_failed_write_or_symlink_creates_no_card_and_no_partial_file(self) -> None:
        from factonio.config.config import run_data_dir

        with isolated_hermes_home(stores=True) as home:
            repo, _, _ = _feature_repo(home, harness=False)
            _register_repo(repo)
            run = _cli()
            before = _task_count()
            with mock.patch("factonio.orchestrator.run_documents.os.link", side_effect=OSError(28, "No space left")):
                code, out, _ = run("start", "acme/svc", REQUEST, "--mode", "quick", "--title", "Full", "--json")
            self.assertEqual(code, 1)
            self.assertIn("could not write", json.loads(out)["error"])
            self.assertEqual(_task_count(), before)
            run_dir = run_data_dir("acme-svc-full")
            self.assertEqual([p.name for p in run_dir.iterdir() if p.name != "holdout"], [])

            outside = home / "outside.md"
            outside.write_text("unrelated\n", encoding="utf-8")
            os.symlink(outside, run_data_dir("acme-svc-linked") / "spec.md")
            code, out, _ = run("start", "acme/svc", REQUEST, "--mode", "quick", "--title", "Linked", "--json")
            self.assertEqual(code, 1, out)
            self.assertEqual((_task_count(), outside.read_text(encoding="utf-8")), (before, "unrelated\n"))


class TestDirectSpecRequestIdentity(unittest.TestCase):
    """Only the exact original request reuses a direct Specification; any other request at its Workstream is refused
    before a Card, however much of its text the existing document happens to contain."""

    def test_only_the_exact_request_reuses_the_specification_on_both_direct_paths(self) -> None:
        with isolated_hermes_home(stores=True) as home:
            repo, _, _ = _feature_repo(home, harness=False)
            _register_repo(repo)
            run = _cli()
            for title, argv in (("Audit quick", ("--mode", "quick")), ("Audit direct", ("--skip-define",))):
                with self.subTest(argv=argv):
                    original = "Do not remove audit logging."
                    first = _start(run, original, *argv, "--title", title)
                    spec, ws = Path(first["spec_path"]), first["workstream"]
                    amended = spec.read_text(encoding="utf-8") + "\n## Amendment\n- Also keep the header row.\n"
                    spec.write_text(amended, encoding="utf-8")
                    retry = _start(run, original, *argv, "--title", title)
                    self.assertEqual((retry["phase"], retry["workstream"]), ("build", ws))
                    self.assertEqual(retry["task_id"], first["task_id"])
                    self.assertEqual(spec.read_text(encoding="utf-8"), amended)
                    colliding = {
                        "title only": title,
                        "substring of Goals": "remove audit logging",
                        "provenance only": "Recorded by the Factonio orchestrator",
                        "amendment only": "Also keep the header row.",
                        "request record line": amended.split("\n", 1)[0],
                    }
                    for case, request in colliding.items():
                        before = _task_count()
                        code, out, _ = run("start", "acme/svc", request, *argv, "--title", title, "--json")
                        self.assertEqual(code, 1, (case, out))
                        error = json.loads(out)["error"]
                        for part in (f"`{ws}`", str(spec), "different title"):
                            self.assertIn(part, error, case)
                        self.assertEqual((_task_count(), spec.read_text(encoding="utf-8")), (before, amended), case)


class TestVerifyLinkPreflight(unittest.TestCase):
    def test_missing_spec_refuses_every_lane_then_a_restored_one_verifies(self) -> None:
        with isolated_hermes_home(stores=True) as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo)
            run, tools = _cli(), _tools()
            start = _start(run, REQUEST, "--mode", "quick", "--title", "Rows")
            spec, ws = Path(start["spec_path"]), start["workstream"]
            text = spec.read_text(encoding="utf-8")
            spec.unlink()
            before = _task_count()
            code, res = _verify(run, ws, head, "--rigor", "standard")
            self.assertEqual((code, res["ok"]), (1, False))
            self.assertIn(str(spec), res["error"])
            self.assertIn("restore", res["error"])
            panel = json.loads(tools["factonio_spawn_verify"]["handler"]({
                "repo": "acme/svc", "workstream": ws, "branch": "feat", "base_branch": "main", "head_sha": head,
                "rigor": "high", "panel_models": TWO_VENDORS}))
            self.assertFalse(panel["ok"])
            self.assertIn(str(spec), panel["error"])
            spec.mkdir()  # a directory is no document
            code, res = _verify(run, ws, head)
            self.assertEqual(code, 1)
            spec.rmdir()
            self.assertEqual((_task_count(), _trail_rows("spawn_verify", ws)), (before, []))

            spec.write_text(text, encoding="utf-8")
            code, res = _verify(run, ws, head, "--rigor", "standard")
            self.assertEqual(code, 0, res)
            self.assertIn(f"Specification: `{spec}`", _get_task(res["verify_code_task_id"]).body)
            assigned_contract(self, res, REQUEST.encode(), "request")
            self.assertEqual(spec.read_text(encoding="utf-8"), text)

    def test_forge_target_and_legacy_contract_without_spec_refuse(self) -> None:
        from factonio.config.config import acceptance_file_path, spec_file_path
        from factonio.orchestrator import spawn_verification_pair

        with isolated_hermes_home(stores=True) as home, change_base_stub():
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo)
            from tests._env import record_start
            ws = "acme-svc-legacy"
            record_start(ws)
            acceptance_file_path(ws).write_text("## Goals\n- Keep rows.\n", encoding="utf-8")
            before = _task_count()
            with self.assertRaisesRegex(ValueError, "Specification linked by Code Check"):
                spawn_verification_pair("acme/svc", ws, 7, head_sha=head, pr_gate_fn=_green(head))
            self.assertEqual(_task_count(), before)
            spec_file_path(ws).write_text("## Goals and acceptance criteria\n- Keep rows.\n", encoding="utf-8")
            res = spawn_verification_pair("acme/svc", ws, 7, head_sha=head, pr_gate_fn=_green(head))
            self.assertTrue(res["ok"], res)
            assigned_contract(self, res, b"The fixture's change behaves.", "request")


class TestSpecificationAboveDocumentLimit(unittest.TestCase):
    """The Verify preflight checks that the Specification exists, not its size: a Specification above the optional
    `acceptance.md` candidate limit (1 MiB) verifies, and each refusal names its real reason."""

    BIG = "Keep every row of the exported report.\n" + "- Preserve row order and the final line.\n" * 26_000

    def _verifies(self, run: Any, ws: str, head: str, spec: Path) -> None:
        before = _task_count()
        code, res = _verify(run, ws, head, "--rigor", "standard")
        self.assertEqual(code, 0, res.get("error"))
        self.assertEqual(_task_count(), before + 2)
        self.assertIn(f"Specification: `{spec}`", _get_task(res["verify_code_task_id"]).body)
        assigned_contract(self, res, self.BIG.strip().encode(), "request")
        for card in res["spawned_cards"]:  # an active round would be returned to the next request instead
            _complete(card, "pass", head_sha=head)

    def test_large_direct_requests_verify_but_oversize_definitions_are_refused(self) -> None:
        from factonio.foundation.run_files import DOCUMENT_MAX_BYTES
        from tests._repo_fixtures import definition

        self.assertGreater(len(self.BIG.encode("utf-8")), DOCUMENT_MAX_BYTES)
        with isolated_hermes_home(stores=True) as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo)
            run = _cli()
            for title, argv in (("Big quick", ("--mode", "quick")), ("Big direct", ("--skip-define",))):
                with self.subTest(argv=argv):
                    first = _start(run, self.BIG, *argv, "--title", title)
                    spec, ws = Path(first["spec_path"]), first["workstream"]
                    goals = _goals(spec.read_text(encoding="utf-8"))
                    self.assertIn(self.BIG.strip(), goals)
                    self._verifies(run, ws, head, spec)
                    amended = spec.read_text(encoding="utf-8") + "\n## Amendment\n- Also keep the header row.\n"
                    spec.write_text(amended, encoding="utf-8")
                    retry = _start(run, self.BIG, *argv, "--title", title)  # a retried start keeps the amendment
                    self.assertEqual((retry["workstream"], spec.read_text(encoding="utf-8")), (ws, amended))
                    self._verifies(run, ws, head, spec)
            define = _start(run, "A Define-led feature.", "--title", "Big defined")
            spec = Path(define["spec_path"])
            goals = "## Goals and acceptance criteria\n" + self.BIG
            spec.write_text("# Defined\n\n" + goals, encoding="utf-8")
            # A Define document this large cannot pass the public document reader. Never
            # treat its draft as a direct start, even if it has a readable goals section.
            from tests.test_define_use_cases import _handoff
            from tests.test_workstream_modes import _claim
            _claim(define["task_id"])
            spec.with_name("definition.json").write_text(json.dumps(definition(approach=self.BIG)))
            self.assertIn("definition.json is larger than 1 MiB.", _handoff(define["task_id"]))
            before = _task_count()
            code, refusal = _verify(run, define["workstream"], head, "--rigor", "standard")
            self.assertEqual((code, _task_count()), (1, before))
            self.assertIn("newest requested plan", refusal["error"])

    def test_missing_empty_and_non_regular_specifications_refuse_with_their_reason(self) -> None:
        with isolated_hermes_home(stores=True) as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo)
            run = _cli()
            start = _start(run, REQUEST, "--mode", "quick", "--title", "Rows")
            spec, ws = Path(start["spec_path"]), start["workstream"]
            target = home / "outside.md"
            target.write_text("# Outside\n", encoding="utf-8")
            cases = {
                "missing": (spec.unlink, "is missing", "restore"),
                "empty": (lambda: spec.write_bytes(b""), "is empty", "Write the intended document"),
                "symlink": (lambda: os.symlink(target, spec), "is a symbolic link, not a regular file",
                            "Replace it with a regular file"),
                "directory": (spec.mkdir, "is not a regular file",
                              "Replace it with a regular file"),
            }
            for case, (make, reason, action) in cases.items():
                with self.subTest(case=case):
                    make()
                    before = _task_count()
                    code, res = _verify(run, ws, head, "--rigor", "standard")
                    self.assertEqual((code, res["ok"], _task_count()), (1, False, before))
                    self.assertIn(f"`{spec}` {reason}", res["error"])
                    self.assertIn(action, res["error"])
                    for wrong in ("missing", "empty", "restore", "not a regular file"):
                        if wrong not in reason and wrong not in action:
                            self.assertNotIn(wrong, res["error"])
                    if spec.is_dir() and not spec.is_symlink():
                        spec.rmdir()
                    elif os.path.lexists(spec):
                        spec.unlink()
            self.assertEqual(_trail_rows("spawn_verify", ws), [])


class TestZeroScopeBriefing(unittest.TestCase):
    ZERO = "Exploratory Checks (prose / exploratory scenarios): skipped (zero hidden scenarios in this scope"

    def _bodies(self, res: dict[str, Any]) -> tuple[list[str], list[str]]:
        lanes = (res.get("panel") or {}).get("lanes") or [res]
        return tuple([_get_task(lane[key]).body for lane in lanes if lane[key]]
                     for key in ("verify_code_task_id", "verify_behavior_task_id"))

    def assert_zero(self, res: dict[str, Any]) -> None:
        codes, behaviors = self._bodies(res)
        for body in behaviors:
            self.assertIn(self.ZERO, body)
            self.assertIn("disclosed_limits", body)
            self.assertNotIn("plus every scenario under", body)
            self.assertNotIn("Exploratory Checks as usual", body)
            self.assertNotIn("run EVERY prose scenario", body)
            self.assertNotIn("clean up Exploratory Checks", body)
        for body in codes:
            self.assertNotIn("hidden scenario", body)

    def assert_full(self, res: dict[str, Any]) -> None:
        for body in self._bodies(res)[1]:
            self.assertIn("plus every scenario under", body)
            self.assertNotIn("zero hidden scenarios", body)

    def test_zero_scope_skips_exploratory_checks_without_and_with_a_harness(self) -> None:
        from factonio.config.config import holdout_dir_path

        for harness in (False, True):
            with self.subTest(harness=harness), isolated_hermes_home(stores=True) as home:
                repo, _, head = _feature_repo(home, harness=harness)
                _register_repo(repo)
                run, tools = _cli(), _tools()
                ws = _start(run, REQUEST, "--mode", "quick", "--title", "Rows")["workstream"]
                code, res = _verify(run, ws, head, "--rigor", "standard")
                self.assertEqual(code, 0, res)
                self.assert_zero(res)
                if harness:
                    self.assertIn("Passed — Acceptance Criteria Only", self._bodies(res)[1][0])
                panel = json.loads(tools["factonio_spawn_verify"]["handler"]({
                    "repo": "acme/svc", "workstream": ws, "branch": "feat", "base_branch": "main", "head_sha": head,
                    "rigor": "high", "panel_models": TWO_VENDORS}))
                self.assertTrue(panel["ok"], panel)
                self.assert_zero(panel)

                holdout = holdout_dir_path(ws)
                (holdout / "s1.md").write_text("Export twice.\n", encoding="utf-8")
                code, res = _verify(run, ws, head, "--rigor", "standard")  # the reused receipt hides nothing
                self.assertEqual(code, 0, res)
                self.assert_full(res)
                if harness:
                    self.assertIn("run EVERY prose scenario", self._bodies(res)[1][0])

    def test_only_an_uncontradicted_empty_inventory_is_zero(self) -> None:
        from factonio.orchestrator.verify_cards import zero_scope

        self.assertTrue(zero_scope([]))
        self.assertTrue(zero_scope([], {"blackbox_escalation_reasons": []}))
        for inventory, mode in ((None, None), ([{"name": "scenario-01"}], None),
                                ([], {"blackbox_escalation_reasons": ["holdout scenarios are unclassified"]})):
            with self.subTest(inventory=inventory, mode=mode):
                self.assertFalse(zero_scope(inventory, mode))

    def test_unknown_inventory_is_not_zero(self) -> None:
        from factonio.config.config import holdout_dir_path

        with isolated_hermes_home(stores=True) as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo)
            run = _cli()
            ws = _start(run, REQUEST, "--mode", "quick", "--title", "Rows")["workstream"]
            os.symlink(home, holdout_dir_path(ws) / "link")
            code, res = _verify(run, ws, head)
            self.assertEqual(code, 0, res)
            self.assert_full(res)


if __name__ == "__main__":
    unittest.main()
