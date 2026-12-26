"""``tests/check_sdk_host.py`` never takes incomplete, foreign or unexpected evidence for a result (#770).

Its real host runs are opt-in and need a Hermes with the SDK. Everything that decides about them, and every way they can
break, is tested here on any host.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import time
import unittest
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from tests import check_sdk_host as check
from tests.test_sdk_advisory import _commit

ROOTS = {"hermes_cli": Path("/h"), "hermes_sdk": Path("/h"), "factonio": Path("/p/src"), "plugin": Path("/home/plugins/factonio")}
REVIEWED = {"checks": ["manifest", "capability probe"], "sdk_findings": {"a.py x": 2, "b.py y": 1}}


def _observed(mode: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """What a sound run of the trial gives."""
    hosted = mode == "host"
    process = {"pid": 20, "parent_pid": 10} if hosted else {"pid": 10, "parent_pid": 1}
    probe = {"pid": 10, "plugin_host_pid": 20 if hosted else None, "configured": mode, "plugin_imported_here": not hosted,
             "origins": {"hermes_cli": "/h/hermes_cli/__init__.py", "hermes_sdk": "/h/hermes_sdk/__init__.py"}}
    origins = {**probe["origins"], "plugin": "/home/plugins/factonio/__init__.py", check.ADAPTER: "/p/src/factonio/adapter.py"}
    return probe, [{"event": "loaded", **process, "origins": origins},
                   {"event": "delivered", **process, "hook": "pre_llm_call", "outcome": "neutral"}]


class TestProcessEvidence(unittest.TestCase):
    def refused(self, mode: str, reason: str, change: Callable[[dict[str, Any], list[dict[str, Any]]], object]) -> None:
        probe, notes = copy.deepcopy(_observed(mode))
        change(probe, notes)
        with self.subTest(mode=mode, reason=reason), self.assertRaisesRegex(check.EvidenceError, reason):
            check.relation(mode, probe, notes, ROOTS)

    def test_a_sound_run_names_both_processes(self) -> None:
        self.assertEqual([check.relation(mode, *_observed(mode), ROOTS) for mode in check.MODES], [
            {"hermes_pid": 10, "plugin_pid": 10, "plugin_parent_pid": 1, "relation": "same process"},
            {"hermes_pid": 10, "plugin_pid": 20, "plugin_parent_pid": 10, "relation": "separate child process"}])

    def test_missing_repeated_or_foreign_sources_are_refused(self) -> None:
        for mode in check.MODES:
            self.refused(mode, "0 loads", lambda _, notes: notes.pop(0))
            self.refused(mode, "0 loads", lambda _, notes: notes.clear())
            self.refused(mode, "2 loads", lambda _, notes: notes.append(notes[0]))
            self.refused(mode, "did not say where it got factonio", lambda _, notes: notes[0]["origins"].pop(check.ADAPTER))
            self.refused(mode, "Hermes imported hermes_sdk", lambda probe, _: probe["origins"].update(hermes_sdk="/other/sdk.py"))
            for name, path in ((check.ADAPTER, "/p/src-old/factonio/adapter.py"), (check.ADAPTER, "/p/src/../old/adapter.py"),
                               ("factonio", None), ("hermes_sdk", "/other/hermes_sdk.py"), ("hermes_cli", ""),
                               ("plugin", "/home/plugins/other/__init__.py")):
                self.refused(mode, "wrong source: the plugin process", lambda _, notes: notes[0]["origins"].update({name: path}))  # noqa: B023

    def test_a_configured_mode_is_not_proof_of_that_mode(self) -> None:
        for mode, other in (check.MODES, check.MODES[::-1]):
            probe, notes = _observed(other)
            with self.subTest(mode), self.assertRaisesRegex(check.EvidenceError, f"not run as {mode}"):
                check.relation(mode, {**probe, "configured": mode}, notes, ROOTS)
            self.refused(mode, "not run as", lambda probe, _: probe.update(configured=other))  # noqa: B023
            self.refused(mode, "not run as", lambda _, notes: notes[1].update(pid=99))  # loaded there, run elsewhere
            self.refused(mode, "not run as", lambda probe, _: probe.update(plugin_imported_here=not probe["plugin_imported_here"]))
        self.refused("host", "not run as", lambda _, notes: notes[0].update(parent_pid=1))

    def test_a_registration_that_the_registry_does_not_hold_is_no_inventory(self) -> None:
        probe = {"ledger": {"tool": ["b", "a"], "hook": ["z", "y"], "on_unload": ["x"], "skill": ["s"]}, "tools": {"a": {}, "b": {}}}
        self.assertEqual(check.registered(probe), {"hooks": ["y", "z"], "middleware": [], "other": ["skill"], "tools": {"a": {}, "b": {}}})
        for tools in ({"a": {}}, {"a": {}, "b": {}, "c": {}}, {}):
            with self.subTest(tools), self.assertRaisesRegex(check.EvidenceError, "differ"):
                check.registered({**probe, "tools": tools})


class TestVerdict(unittest.TestCase):
    PLAN = Counter([("host", "a"), ("package", "b")])

    def case(self, observed: Any = 1, section: str = "host", name: str = "a", expected: Any = 1) -> check.Case:
        def observe() -> Any:
            if isinstance(observed, Exception):
                raise observed
            return observed

        return check.case(section, name, "input", expected, observe, "a reason")

    def test_a_case_needs_exactly_the_expected_value(self) -> None:
        self.assertEqual((self.case().result, self.case().blocks), (check.EXPECTED, "a reason"))
        for observed in (True, 1.0, "1", None, [1]):
            with self.subTest(observed):
                self.assertEqual((self.case(observed).result, self.case(observed).blocks), (check.UNEXPECTED, ""))
        missing = self.case(check.EvidenceError("gone"), expected="gone")  # also when the reason is what was expected
        self.assertEqual((missing.result, missing.observed, missing.blocks), (check.NO_EVIDENCE, "gone", ""))
        with self.assertRaises(KeyError):  # anything else is a broken check, never an outcome
            self.case(KeyError("x"))

    def test_only_every_planned_case_as_expected_is_complete(self) -> None:
        good, other = self.case(), self.case(section="package", name="b")
        lost = self.case(check.EvidenceError("gone"), "package", "b")
        for name, cases, problems, state in (
                ("complete", [good, other], [], "complete"), ("skipped", [good], [], "no_result"), ("nothing ran", [], [], "no_result"),
                ("twice", [good, other, other], [], "no_result"), ("unplanned", [good, other, self.case(name="c")], [], "no_result"),
                ("no evidence", [good, lost], [], "no_result"), ("unexpected", [self.case(2), other], [], "failed"),
                ("unexpected and lost", [self.case(2), lost], [], "failed"),
                ("unidentified code", [self.case(2), other], ["Hermes: dirty"], "no_result")):
            with self.subTest(name):
                found, notes = check.verdict(cases, self.PLAN, problems)
                self.assertEqual((found, bool(notes)), (state, state != "complete" and bool(cases or notes)))
        self.assertIn("host / a: unexpected; given input; expected 1; observed 2", check.verdict([self.case(2)], self.PLAN, [])[1])
        self.assertEqual(check.verdict([], Counter(), [])[0], "no_result")


class TestValidation(unittest.TestCase):
    def run_of(self, findings: dict[str, int], **changes: Any) -> Any:
        rows = [{"name": name, "ok": True, "detail": ""} for name in REVIEWED["checks"]]
        rows += [{"name": "Python SDK", "ok": False, "detail": text.replace(".py", ".py:7")} for text, n in findings.items() for _ in range(n)]
        return check.advisory.Run(changes.get("exit", int(bool(findings))), json.dumps({"ok": not findings, "checks": rows}), "")

    def strict(self, findings: dict[str, int]) -> Any:
        return check.validated(self.run_of({}), self.run_of(findings), REVIEWED, "/p")["strict"]

    def test_findings_are_compared_by_identity_and_count_in_both_directions(self) -> None:
        for findings, reviewed, new, gone in (
                ({"a.py x": 2, "b.py y": 1}, 3, [], []), ({"a.py x": 1, "b.py y": 1}, 2, [], ["a.py x"]),
                ({"a.py x": 1, "b.py y": 2}, 2, ["b.py y"], ["a.py x"]),  # the total stays the same
                ({"a.py x": 2, "b.py y": 1, "c.py z": 1}, 3, ["c.py z"], [])):
            with self.subTest(findings):
                self.assertEqual(self.strict(findings), {"exit": 1, "reviewed": reviewed, "new": new, "gone": gone})

    def test_an_unfinished_or_uninspected_validation_is_no_evidence(self) -> None:
        whole = self.run_of(REVIEWED["sdk_findings"])
        for name, ordinary, strict in (
                ("stopped", self.run_of({}), check.advisory.Run(None, "", "stopped")),
                ("partial", self.run_of({}), check.advisory.Run(1, whole.stdout[:-9], "")),
                ("another exit", self.run_of({}), self.run_of(REVIEWED["sdk_findings"], exit=0)),
                ("no ordinary result", check.advisory.Run(1, "", "boom"), whole),
                ("uninspected", self.run_of({}), self.run_of({**REVIEWED["sdk_findings"], f"{check.advisory.UNINSPECTED}: x": 1}))):
            with self.subTest(name), self.assertRaises(check.EvidenceError):
                check.validated(ordinary, strict, REVIEWED, "/p")


class TestFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.package = self.root / "package"
        (self.package / "tests").mkdir(parents=True)
        self.fixture = check.Fixture(self.root / "hermes", self.root, self.package)

    def test_a_process_gets_a_new_home_and_nothing_else_of_the_caller(self) -> None:
        private = {"GH_TOKEN": "s", "OPENAI_API_KEY": "s", "HERMES_KANBAN_TASK": "t_live", "HERMES_PROFILE": "p", "HTTPS_PROXY": "p"}
        with mock.patch.dict(os.environ, private):
            one, two = self.fixture.environment(), self.fixture.environment()
        self.assertEqual(set(one), {*check.ENVIRONMENT, "LANG"})
        for key in ("HOME", "HERMES_HOME", "HERMES_KANBAN_DB", "HERMES_KANBAN_WORKSPACES_ROOT", "TMPDIR", "XDG_CACHE_HOME"):
            self.assertTrue(Path(one[key]).is_relative_to(self.root), key)
            self.assertNotEqual(one[key], two[key])

    def test_a_probe_without_a_whole_result_is_no_evidence(self) -> None:
        facade = self.fixture.facade("trial", "")
        sound = json.dumps({"network": []})
        for name, script, reason in (
                ("crash", "raise SystemExit('gone')", r"exit 1\): gone"), ("nothing", "", "unreadable result"),
                ("partial", "import sys; open(sys.argv[1], 'w').write('{\"pid\": 1')", "unreadable result"),
                ("network", "import sys; open(sys.argv[1], 'w').write('{\"network\": [\"socket.connect\"]}')", "network"),
                ("plugin network", f"import os, sys; open(sys.argv[1], 'w').write('{sound}'); "
                 f"open(os.path.join(os.environ['HERMES_HOME'], '{check.NOTES}'), 'w').write('{{\"event\": \"network\"}}')", "network")):
            (self.package / "tests" / "host_probe.py").write_text(script, encoding="utf-8")
            with self.subTest(name), self.assertRaisesRegex(check.EvidenceError, reason):
                self.fixture.discover(facade, "host")

    def test_a_command_past_its_time_is_stopped_with_all_it_started(self) -> None:
        noted = self.root / "pid"
        child = f"import os, time; open({str(noted)!r}, 'w').write(str(os.getpid())); time.sleep(300)"
        parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
        run = check.execute([sys.executable, "-c", parent], self.root, dict(os.environ), timeout=3)
        self.assertEqual((run.exit, run.stdout, run.stderr), (None, "", "stopped after 3 s"))
        stat, deadline = Path(f"/proc/{noted.read_text()}/stat"), time.monotonic() + 10
        with contextlib.suppress(OSError):
            while stat.read_text().rpartition(")")[2].split()[0] != "Z":
                self.assertLess(time.monotonic(), deadline, "the grandchild still runs")
                time.sleep(0.02)


class TestCommand(unittest.TestCase):
    def report(self, hermes: Path) -> dict[str, Any]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(check.main(["--hermes", str(hermes), "--suite", "baseline"]), 1)
        report: dict[str, Any] = json.loads(out.getvalue())
        self.assertEqual((report["suite"], report["cutover"], report["evidence"]), ("baseline", "blocked", "no_result"))
        return report

    def test_an_unidentified_hermes_gives_a_diagnosis_and_no_compatibility_result(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        revision = _commit(root / "other", {"a.txt": "x"})
        for hermes, seen, why in ((root / "missing", None, ["Hermes: not the root of a Git checkout"]), (root / "other", revision, [])):
            with self.subTest(hermes.name):
                report = self.report(hermes)
                self.assertEqual((report["hermes"]["revision"], report["hermes"]["release"], report["blockers"]), (seen, None, []))
                self.assertEqual([report[mode] for mode in check.MODES], [{"process": None, "cases": {}}] * 2)
                self.assertEqual([line for line in report["diagnostics"] if line.startswith("Hermes")], [
                    *why, "Hermes: not a reviewed release (1.1.0, 1.1.1)", "Hermes: use the .venv/bin/python of this checkout"])

    def test_a_reviewed_revision_that_imports_other_code_is_refused_without_its_path(self) -> None:
        clean = {"revision": next(iter(check.RELEASES)), "problem": ""}
        other = {**clean, "problem": "other code was imported: /home/someone/hermes_sdk.py"}
        with (mock.patch.object(check.advisory, "checkout", return_value=clean), tempfile.TemporaryDirectory() as scratch,
              mock.patch.object(check.advisory, "inspect_host", return_value=other)):
            self.assertIn("Hermes: other code was imported", check.identify(Path("/h"), Path(scratch))[2])

    def test_code_that_changes_during_the_run_and_a_broken_check_are_no_result(self) -> None:
        done = check.Suite(lambda *_: iter([check.case("host", "a", "", 1, lambda: 1)]), Counter([("host", "a")]), ())
        clean = {"revision": "r", "problem": ""}
        found: dict[str, Any] = {}
        for name, after in (("same", clean), ("moved", {"revision": "s", "problem": ""}), ("dirty", {"revision": "r", "problem": "changes"})):
            with (mock.patch.object(check, "identify", return_value=(clean, clean, [])),
                  mock.patch.object(check.advisory.bench_discovery, "export_revision"), mock.patch.object(sys, "path", [*sys.path]),
                  mock.patch.object(check.advisory, "checkout", return_value=after)):
                found[name] = check.measure(done, Path("/h"), Path("/s"))
        self.assertEqual({name: report["evidence"] for name, report in found.items()},
                         {"same": "complete", "moved": "no_result", "dirty": "no_result"})
        self.assertEqual(found["moved"]["diagnostics"], ["Factonio: changed during the run", "Hermes: changed during the run"])
        with mock.patch.object(check, "measure", side_effect=KeyError("x")):
            self.assertIn("the check itself broke: KeyError", self.report(Path("/h"))["diagnostics"][0])


if __name__ == "__main__":
    unittest.main()
