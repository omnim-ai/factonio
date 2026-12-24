"""How ``tools/sdk_advisory.py`` classifies validator and test evidence. ``tests/sdk_status.py`` runs these cases too."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
try:
    import sdk_advisory as advisory
finally:
    sys.path.pop(0)

PACKAGE = "/scratch/factonio"
ONLY = ": only public hermes_sdk imports are allowed"
BASELINE: dict[str, Any] = {"hermes_revision": "a" * 40, "checks": ["manifest", "capability probe"],
                            "sdk_findings": {f"src/a.py hermes_cli.x{ONLY}": 2, f"src/b.py hermes_cli.y{ONLY}": 1}}
KNOWN = (f"src/a.py:3 hermes_cli.x{ONLY}", f"src/a.py:9 hermes_cli.x{ONLY}", f"src/b.py:1 hermes_cli.y{ONLY}")
SUITE = "".join(f"test_{word} (tests.sdk_status.T.test_{word}) ... ok\n" for word in advisory.TEST_FILTERS)


def _row(name: str, ok: bool = True, detail: str = "") -> dict[str, Any]:
    return {"name": name, "ok": ok, "detail": detail}


ORDINARY = (_row("manifest"), _row("capability probe"))


def _run(*rows: dict[str, Any], **changes: Any) -> advisory.Run:
    ok = all(row["ok"] for row in rows)
    payload = {"ok": changes.pop("ok", ok), "checks": list(rows), "warnings": []}
    return advisory.Run(changes.pop("exit", int(not ok)), json.dumps(payload), "")


def _strict(*findings: str, base: tuple[dict[str, Any], ...] = ORDINARY) -> advisory.Run:
    return _run(*base, *(_row("Python SDK", False, finding) for finding in findings))


def _sdk(run: advisory.Run, ordinary: advisory.Run | None = None) -> advisory.Section:
    return advisory.section(advisory.sdk_section, run, ordinary or _run(*ORDINARY), BASELINE, PACKAGE)


class TestSdkFindings(unittest.TestCase):
    def test_known_findings_stay_known_when_lines_move(self) -> None:
        moved = _sdk(_strict(*(f.replace(":3 ", ":30 ").replace(":1 ", ":100 ") for f in KNOWN)))
        self.assertEqual((moved.state, len(moved.known), moved.new, moved.gone), ("known", 3, (), ()))

    def test_a_changed_identity_or_count_is_new_whatever_the_total(self) -> None:
        a, again, b = KNOWN
        for case, findings, new, gone in (
                ("another file", (a, again, b.replace("src/b.py", "src/c.py")), "src/c.py hermes_cli.y", 1),
                ("another dependency", (a, again, b.replace("hermes_cli.y", "gateway.z")), "src/b.py gateway.z", 1),
                ("another reason", (a, again, "src/b.py:1 hermes_cli.y: other"), "src/b.py hermes_cli.y: other", 1),
                ("one more occurrence", (a, again, a.replace(":3", ":4"), b), "src/a.py hermes_cli.x", 0),
                ("a removed one is no credit", (a, a.replace(":3", ":4"), again), "src/a.py hermes_cli.x", 1)):
            with self.subTest(case):
                found = _sdk(_strict(*findings))
                self.assertEqual((found.state, len(found.new), len(found.gone)), ("new", 1, gone))
                self.assertTrue(found.new[0].startswith(new), found.new)

    def test_removed_findings_are_shown_and_the_rest_stay_known(self) -> None:
        fewer = _sdk(_strict(*KNOWN[:2]))
        self.assertEqual((fewer.state, len(fewer.known), len(fewer.gone)), ("known", 2, 1))

    def test_the_disposable_package_path_is_no_part_of_an_identity(self) -> None:
        self.assertEqual(advisory.identity(f"Stale x. Run `hermes plugins manifest {PACKAGE}`.", PACKAGE),
                         "Stale x. Run `hermes plugins manifest <package>`.")

    def test_only_a_clean_sdk_result_is_a_pass(self) -> None:
        self.assertEqual(_sdk(_run(*ORDINARY, _row("Python SDK"))).state, "pass")

    def test_an_incomplete_or_inconsistent_result_is_no_evidence(self) -> None:
        probe_failed = (_row("manifest"), _row("capability probe", False, "timed out"))
        for case, run, ordinary in (
                ("unavailable option", advisory.Run(2, "", "unrecognized arguments: --require-sdk"), None),
                ("time limit", advisory.Run(None, "", ""), None),
                ("not JSON", advisory.Run(1, "{", ""), None),
                ("not an object", advisory.Run(1, "[]", ""), None),
                ("no checks", advisory.Run(0, '{"ok": true, "checks": []}', ""), None),
                ("malformed check", advisory.Run(1, '{"ok": false, "checks": [{"name": "Python SDK"}]}', ""), None),
                ("no SDK result", _run(*ORDINARY), None),
                ("exit 0 with findings", advisory.Run(0, _strict(*KNOWN).stdout, ""), None),
                ("ok true with findings", _run(*ORDINARY, _row("Python SDK", False, KNOWN[0]), ok=True, exit=1), None),
                ("a crash after the payload", _run(*ORDINARY, _row("Python SDK"), exit=-11), None),
                ("passed and failed", _run(*ORDINARY, _row("Python SDK"), _row("Python SDK", False, KNOWN[0])), None),
                ("source not inspected", _strict(f"{advisory.UNINSPECTED}: invalid syntax"), None),
                ("a check that did not run", _strict(*KNOWN, base=ORDINARY[:1]), None),
                ("probe failed", _strict(*KNOWN, base=probe_failed), _run(*probe_failed)),
                ("runs that disagree", _strict(*KNOWN), _run(_row("manifest", False), ORDINARY[1]))):
            with self.subTest(case):
                self.assertEqual(_sdk(run, ordinary).state, "no_evidence")


REVIEWED = json.loads((advisory.bench_discovery.ROOT / advisory.BASELINE).read_text(encoding="utf-8"))
DECLARED = ("declared tools", "declared hooks", "declared middleware")
REGISTER = "register() raised: register is broken"
PARSE = ('plugin.yaml failed to parse: while parsing a flow sequence\n  in "<unicode string>", line 166, column 6:\n'
         "    bad: [unclosed\n         ^ (line: 166)")


def _probe_failed(detail: str) -> tuple[dict[str, Any], ...]:
    """What Hermes 064c0c9d returns when the capability probe fails: the declared-* checks are left out."""
    return tuple(_row(name, name != "capability probe", detail if name == "capability probe" else "")
                 for name in REVIEWED["checks"] if name not in DECLARED)


class TestFailuresThatStopLaterChecks(unittest.TestCase):
    """Whole reports over the result shapes of the reviewed Hermes, with the tracked baseline."""

    def _report(self, *ordinary: dict[str, Any], strict: advisory.Run | None = None,
                problem: str = "") -> tuple[dict[str, Any], str]:
        facts = {"candidate": {"revision": "c" * 40, "problem": problem}, "package": PACKAGE,
                 "hermes": {"revision": REVIEWED["hermes_revision"], "problem": ""}}
        known = [_row("Python SDK", False, finding) for finding in Counter(REVIEWED["sdk_findings"]).elements()]
        report = advisory.assess(facts, {
            "ordinary validation": _run(*ordinary), "SDK validation": strict or _run(*ordinary, *known),
            "offline tests": advisory.Run(0, "", f"{SUITE}\nRan 5 tests in 0.1s\n\nOK\n")}, REVIEWED)
        return report, advisory.render(report)

    def test_the_failure_and_its_reason_are_reported_not_missing_evidence(self) -> None:
        whole = tuple(_row(name, name != "requires_hermes", "spec '>=banana' does not parse")
                      for name in REVIEWED["checks"])
        parse = _row("manifest", False, PARSE)
        for case, rows, strict, reason, sdk in (
                ("register() raises", _probe_failed(REGISTER), None, f"capability probe: {REGISTER}", "no_evidence"),
                ("plugin.yaml does not parse", (parse,), _run(parse), f"manifest: {PARSE}", "no_evidence"),
                ("requires_hermes is invalid", whole, None, "requires_hermes: spec '>=banana' does not parse", "known"),
                ("beside a probe without an outcome", (_row("requires_hermes", False, "bad"),
                 *(r for r in _probe_failed("capability probe timed out after 30s") if r["name"] != "requires_hermes")),
                 None, "requires_hermes: bad", "no_evidence")):
            with self.subTest(case):
                report, text = self._report(*rows, strict=strict)
                section = report["sections"]["ordinary validation"]
                self.assertEqual((report["verdict"], section["state"]), ("fail", "fail"))
                self.assertIn(reason, section["failures"])
                self.assertIn("FAILED", text.splitlines()[0])
                self.assertIn(f"- `{' '.join(reason.split())}`", text)
                self.assertEqual(report["sections"]["SDK validation"]["state"], sdk)

    def test_a_probe_without_an_outcome_is_missing_evidence_with_its_detail(self) -> None:
        for detail in ("capability probe timed out after 30s", "capability probe produced no result (exit -9)"):
            with self.subTest(detail):
                report, text = self._report(*_probe_failed(detail))
                self.assertEqual((report["verdict"], report["sections"]["ordinary validation"]["state"]),
                                 ("no_evidence", "no_evidence"))
                self.assertIn(f"- `capability probe: {detail}`", text)

    def test_checks_missing_without_a_failure_are_missing_evidence(self) -> None:
        report, text = self._report(*(row for row in _probe_failed("") if row["name"] != "capability probe"))
        self.assertEqual((report["verdict"], report["sections"]["ordinary validation"]["state"]),
                         ("no_evidence", "no_evidence"))
        self.assertIn("checks did not run: capability probe, declared hooks", text)

    def test_validations_that_disagree_are_missing_evidence_with_the_reason(self) -> None:
        clean = tuple(_row(name) for name in REVIEWED["checks"])
        report, text = self._report(*clean, strict=_run(*_probe_failed(REGISTER)))
        self.assertEqual(report["verdict"], "no_evidence")
        self.assertIn(REGISTER, text)

    def test_a_failure_of_an_unidentified_revision_is_no_evidence(self) -> None:
        report, text = self._report(*_probe_failed(REGISTER), problem="there are uncommitted changes")
        self.assertEqual(report["verdict"], "no_evidence")
        self.assertIn(REGISTER, text)


class TestOtherEvidence(unittest.TestCase):
    def test_ordinary_failures_are_never_known(self) -> None:
        failed = advisory.section(advisory.ordinary_section, _run(ORDINARY[0], _row("capability probe", False, "boom")),
                                  BASELINE)
        self.assertEqual((failed.state, failed.failures), ("fail", ("capability probe: boom",)))
        self.assertEqual(advisory.section(advisory.ordinary_section, _run(*ORDINARY), BASELINE).state, "pass")
        self.assertEqual(advisory.section(advisory.ordinary_section, _run(ORDINARY[0]), BASELINE).state, "no_evidence")

    def test_the_suite_passes_only_complete_and_unskipped(self) -> None:
        for case, exit_code, stderr, state in (
                ("clean", 0, f"{SUITE}\nRan 5 tests in 0.1s\n\nOK\n", "pass"),
                ("failed", 1, "FAIL: test_worker (t)\n\nRan 5 tests in 0.1s\n\nFAILED (failures=1)\n", "fail"),
                ("skipped", 0, f"{SUITE}\nRan 5 tests in 0.1s\n\nOK (skipped=1)\n", "no_evidence"),
                ("nothing ran", 5, "\nRan 0 tests in 0.0s\n\nNO TESTS RAN\n", "no_evidence"),
                ("a filter without a test", 0, "test_worker (t.test_worker) ... ok\nRan 1 test in 0s\n\nOK\n",
                 "no_evidence"),
                ("a crash", -11, SUITE, "no_evidence"), ("a crash after OK", 1, f"{SUITE}Ran 5 tests in 0s\n\nOK\n",
                                                         "no_evidence"),
                ("silence", 0, "", "no_evidence")):
            with self.subTest(case):
                self.assertEqual(advisory.section(advisory.suite_section, advisory.Run(exit_code, "", stderr)).state, state)

    def test_the_verdict_is_the_worst_section_and_a_pass_needs_all(self) -> None:
        for states, worst in ((("pass", "pass"), "pass"), (("pass", "known"), "known"), (("known", "new"), "new"),
                              (("new", "fail"), "fail"), (("fail", "no_evidence", "known"), "fail"),
                              (("no_evidence", "new"), "no_evidence")):
            with self.subTest(states=states):
                sections = {str(i): advisory.Section(state, "") for i, state in enumerate(states)}
                self.assertEqual(advisory.verdict({"revisions": advisory.Section("pass", ""), **sections}), worst)
                self.assertEqual(advisory.verdict({"revisions": advisory.Section("no_evidence", ""), **sections}),
                                 "no_evidence")


# Runs `during.sh`, if the test wrote one, inside the first validation: after the export, before the report.
HOST_MAIN = """import json, pathlib, subprocess, sys
during = pathlib.Path(__file__).parents[2] / "during.sh"
if during.exists():
    subprocess.run(["sh", "-e", during.rename(during.with_suffix(".done"))], cwd=during.parent, check=True)
rows = [{"name": "manifest", "ok": True, "detail": ""}, {"name": "capability probe", "ok": True, "detail": ""}]
if "--require-sdk" in sys.argv:
    rows += [{"name": "Python SDK", "ok": False, "detail": line}
             for line in (pathlib.Path(sys.argv[3]) / "findings.txt").read_text().splitlines()]
ok = all(row["ok"] for row in rows)
print(json.dumps({"ok": ok, "checks": rows}))
sys.exit(not ok)
"""


def _commit(root: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *args], check=True, capture_output=True)
    return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


class TestAdvisoryCommand(unittest.TestCase):
    """The whole command over a stand-in Hermes checkout and package."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.host, self.package = self.root / "host", self.root / "package"
        self.revision = _commit(self.host, {"hermes_cli/__init__.py": "",
                                            "hermes_cli/main.py": HOST_MAIN, "hermes_sdk/__init__.py": "API_VERSION = 'b'\n"})
        tests = "".join(f"    def test_{word}(self): pass\n" for word in advisory.TEST_FILTERS)
        self.candidate = _commit(self.package, {
            str(advisory.BASELINE): json.dumps({**BASELINE, "hermes_revision": self.revision}),
            "findings.txt": "\n".join(KNOWN), "tests/__init__.py": "",
            "tests/sdk_status.py": f"import unittest\nclass T(unittest.TestCase):\n{tests}"})
        self.enterContext(mock.patch.object(advisory.bench_discovery, "ROOT", self.package))

    def _report(self, name: str = "out") -> tuple[int, dict[str, Any]]:
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            code = advisory.main(["--hermes", str(self.host), "--out", str(self.root / name)])
        self.assertEqual((self.root / name / "report.md").read_text(encoding="utf-8"), shown.getvalue())
        return code, json.loads((self.root / name / "report.json").read_text(encoding="utf-8"))

    def test_known_findings_are_reported_as_noncompliance_with_separate_evidence(self) -> None:
        code, report = self._report()
        self.assertEqual((code, report["verdict"]), (0, "known"))
        self.assertEqual({name: s["state"] for name, s in report["sections"].items()},
                         {"revisions": "pass", "ordinary validation": "pass", "SDK validation": "known",
                          "offline tests": "pass"})
        self.assertEqual(report["exits"], {"ordinary validation": 0, "SDK validation": 1, "offline tests": 0})
        self.assertEqual((report["candidate"]["revision"], report["hermes"]["revision"], report["hermes"]["sdk_version"]),
                         (self.candidate, self.revision, "b"))
        text = (self.root / "out" / "report.md").read_text(encoding="utf-8")
        self.assertIn("NOT COMPLIANT (known findings only)", text.splitlines()[0])
        self.assertIn(f"- `src/a.py hermes_cli.x{ONLY}` x2", text)
        self.assertIn("src/a.py:3", (self.root / "out" / "sdk-validation.stdout").read_text(encoding="utf-8"))
        with self.assertRaises(FileExistsError):
            self._report()

    def test_a_failing_test_fails_the_command_beside_known_findings(self) -> None:
        _commit(self.package, {"tests/sdk_status.py": "import unittest\nclass T(unittest.TestCase):\n"
                                                      "    def test_worker(self): self.fail()\n"})
        code, report = self._report()
        self.assertEqual((code, report["verdict"], report["sections"]["SDK validation"]["state"]), (1, "fail", "known"))

    def _during(self, script: str) -> None:
        commit = "git -c user.name=t -c user.email=t@example.com -c commit.gpgsign=false commit -qam later"
        (self.root / "during.sh").write_text(script.replace("COMMIT", commit), encoding="utf-8")

    def test_a_commit_during_the_run_never_gets_the_results_of_the_examined_one(self) -> None:
        self._during(f"cd package\necho 'src/c.py:1 gateway.run{ONLY}' > findings.txt\n"
                     f"sed -i 's/hermes_cli.x/gateway.other/' {advisory.BASELINE}\nCOMMIT\n")
        code, report = self._report()
        later = advisory.checkout(self.package)["revision"]
        self.assertNotEqual(later, self.candidate, "the commit was made")
        self.assertEqual((code, report["verdict"], report["candidate"]["revision"]), (0, "known", self.candidate))
        code, report = self._report("later")
        self.assertEqual((code, report["verdict"], report["candidate"]["revision"]), (1, "new", later))

    def test_a_host_that_changes_during_the_run_is_no_evidence(self) -> None:
        for name, script, problem in (
                ("untracked", "echo > host/extra.py", "there are uncommitted changes"),
                ("edited", "echo >> host/hermes_sdk/__init__.py", "there are uncommitted changes"),
                ("committed", "echo >> host/hermes_sdk/__init__.py; cd host; COMMIT", "now at ")):
            with self.subTest(name):
                for clean in (["checkout", "-q", "."], ["clean", "-fdq"]):
                    subprocess.run(["git", "-C", str(self.host), *clean], check=True)
                self._during(script)
                code, report = self._report(name)
                self.assertEqual((code, report["verdict"], report["hermes"]["revision"]),
                                 (1, "no_evidence", self.revision))
                self.assertIn(f"Hermes: changed during the run: {problem}",
                              report["sections"]["revisions"]["failures"][0])

    def test_a_checkout_git_cannot_read_is_not_taken_for_a_clean_one(self) -> None:
        (self.host / ".git" / "index").write_bytes(b"broken")
        self.assertEqual(advisory.checkout(self.host),
                         {"revision": None, "problem": "Git could not read the checkout"})

    def test_another_host_an_edited_one_or_one_without_the_sdk_is_no_evidence(self) -> None:
        (self.host / "hermes_cli" / "main.py").write_text(HOST_MAIN + "\n", encoding="utf-8")
        code, report = self._report("edited")
        self.assertEqual((code, report["verdict"]), (1, "no_evidence"))
        self.assertIn("uncommitted", report["sections"]["revisions"]["failures"][0])
        _commit(self.host, {"hermes_sdk/__init__.py": "raise ImportError('this Hermes has no SDK')\n"})
        code, report = self._report("without")
        self.assertEqual((code, report["verdict"]), (1, "no_evidence"))
        problems = report["sections"]["revisions"]["failures"]
        self.assertIn("hermes_sdk is unavailable: ImportError: this Hermes has no SDK", problems[0])
        self.assertIn("the baseline was reviewed on", problems[1])

    def test_code_imported_from_elsewhere_or_a_plain_directory_does_not_identify_the_host(self) -> None:
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        self.assertEqual(advisory.checkout(elsewhere)["problem"], "not the root of a Git checkout")
        env = advisory.isolated_env(self.root / "scratch", [self.host])
        self.assertIn("other code was imported", advisory.inspect_host(self.package, self.root, env)["problem"])

    def test_a_command_over_its_time_limit_has_no_exit(self) -> None:
        with mock.patch.object(advisory, "TIMEOUT_S", 0.2):
            run = advisory.execute([sys.executable, "-c", "import time; time.sleep(30)"], self.root, {})
        self.assertIsNone(run.exit)


class TestReviewedBaseline(unittest.TestCase):
    def test_the_tracked_baseline_names_one_host_and_counts_every_finding(self) -> None:
        baseline = REVIEWED
        found = Counter(baseline["sdk_findings"])
        self.assertRegex(baseline["hermes_revision"], r"\A[0-9a-f]{40}\Z")
        self.assertTrue(baseline["checks"] and all(type(n) is int and n > 0 for n in found.values()))
        self.assertEqual([key for key in found if advisory.identity(key, PACKAGE) != key], [], "no line numbers")


if __name__ == "__main__":
    unittest.main()
