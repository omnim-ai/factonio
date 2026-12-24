"""What ``tools/sdk_advisory.py`` says about files Hermes could not inspect, and which offline tests it requires.

``tests/sdk_inspection.py`` runs these cases too, beside the real validator."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from tests import test_sdk_advisory as pinned

advisory = pinned.advisory
SYNTAX = "invalid syntax"


def _note(path: str, message: str = SYNTAX) -> str:
    return f"{path}: not parseable ({message}); not audited"


def _uninspected(reason: str, *notes: Any, others: tuple[str, ...] = ()) -> Any:
    run = pinned._strict(*others, f"{advisory.UNINSPECTED}: {reason}")
    return advisory.Run(run.exit, json.dumps({**json.loads(run.stdout), "isolation": {"notes": list(notes)}}), "")


def _report(strict: Any, export: dict[str, set[str]],
            ordinary: tuple[dict[str, Any], ...] = pinned.ORDINARY) -> tuple[dict[str, Any], str]:
    facts = {"candidate": {"revision": "c" * 40, "problem": ""}, "package": pinned.PACKAGE,
             "hermes": {"revision": pinned.BASELINE["hermes_revision"], "problem": ""}}
    report = advisory.assess(facts, {
        "ordinary validation": pinned._run(*ordinary), "SDK validation": strict,
        "offline tests": advisory.Run(0, "", f"{pinned.SUITE}\nRan 5 tests in 0.1s\n\nOK\n")}, pinned.BASELINE, export)
    return report, advisory.render(report)


class TestInspectionSafe(unittest.TestCase):
    def _shown(self, strict: Any, export: dict[str, set[str]]) -> list[str]:
        """The lines both reports show, for a run that has no result and compares no finding."""
        report, text = _report(strict, export)
        sdk = report["sections"]["SDK validation"]
        self.assertEqual((report["verdict"], sdk["state"], sdk["new"], sdk["known"], sdk["gone"]),
                         ("no_evidence", "no_evidence", (), (), ()))
        for line in sdk["uninspected"]:
            self.assertIn(f"- `{line}`\n", text)
        return list(sdk["uninspected"])

    def test_inspection_safe_names_a_file_only_when_exactly_one_fits(self) -> None:
        x1, x2 = "invalid syntax (x.py, line 1)", "invalid syntax (x.py, line 2)"
        both = "one of a/x.py, b/x.py (Hermes does not say which), line 1: invalid syntax"
        each = ["a/x.py: invalid syntax", "b/x.py: invalid syntax"]
        for case, reason, notes, export, shown in (
                ("a note completes the base name", x1, [_note("a/x.py")], {"a/x.py": set()},
                 ["a/x.py, line 1: invalid syntax"]),
                ("a healthy file of that name", x1, [_note("b/x.py")], {"a/x.py": set(), "b/x.py": {x1}},
                 ["b/x.py, line 1: invalid syntax"]),
                ("the same failure twice", x1, [_note("a/x.py"), _note("b/x.py")], {"a/x.py": {x1}, "b/x.py": {x1}},
                 [both, *each]),
                ("two notes and nothing to tell them apart", x1, [_note("a/x.py"), _note("b/x.py")],
                 {"a/x.py": set(), "b/x.py": set()}, [both, *each]),
                ("one that the audit skips", x1, [_note("a/x.py")], {"a/x.py": {x2}, "docs/x.py": {x1}},
                 ["docs/x.py, line 1: invalid syntax", "a/x.py: invalid syntax"]),
                ("another message for that name", x1, [_note("a/x.py", "invalid decimal literal")], {"a/x.py": set()},
                 ["unknown file named x.py, line 1: invalid syntax", "a/x.py: invalid decimal literal"]),
                ("another file", x1, [_note("a/y.py")], {"a/y.py": set()},
                 ["unknown file, line 1: invalid syntax", "a/y.py: invalid syntax"]),
                ("no name from Hermes", "invalid syntax (<unknown>, line 3)", [_note("__init__.py")],
                 {"__init__.py": set()}, ["__init__.py, line 3: invalid syntax"]),
                ("no name and no note", "source code string cannot contain null bytes", [], {"a/x.py": set()},
                 ["unknown file: source code string cannot contain null bytes"]),
                ("every other file it could not parse", x1, [_note("a/x.py"), _note("c.py", "'(' was never closed")],
                 {"a/x.py": {x1}, "c.py": set()}, ["a/x.py, line 1: invalid syntax", "c.py: '(' was never closed"])):
            with self.subTest(case):
                self.assertEqual(self._shown(_uninspected(reason, *notes), export), shown)

    def test_inspection_safe_counts_entries_not_files(self) -> None:
        reason = "invalid syntax (x.py, line 1)"
        run = _uninspected(reason, _note("a/x.py"), _note("b/x.py"), others=(f"src/b.py:1 hermes_cli.y{pinned.ONLY}",))
        export = {"a/x.py": {reason}, "b/x.py": {reason}}
        self.assertEqual(len(self._shown(run, export)), 3, "two files: one summary with the line and two notes")
        self.assertEqual([line for line in _report(run, export)[1].splitlines() if line.startswith("## ")],
                         ["## SDK validation: entries about files Hermes could not inspect (3)",
                          "## SDK validation: failures (1)"])

    def test_inspection_safe_survives_evidence_without_usable_notes(self) -> None:
        run = _uninspected("invalid syntax (x.py, line 1)", None, 7, "ctx.x() is skipped in the host")
        self.assertEqual(self._shown(run, {}), ["unknown file, line 1: invalid syntax"])
        for isolation in (None, [], {"notes": None}, {"notes": "x"}):
            with self.subTest(isolation=isolation):
                payload = json.dumps({**json.loads(run.stdout), "isolation": isolation})
                self.assertEqual(self._shown(advisory.Run(1, payload, ""), {}), ["unknown file, line 1: invalid syntax"])
        self.assertEqual(advisory.uninspected(advisory.Run(0, run.stdout, ""), {}), (), "an inconsistent result")
        self.assertEqual(advisory.uninspected(pinned._strict(*pinned.KNOWN), {}), (), "a complete inspection")

    def test_inspection_safe_never_shows_an_outside_path(self) -> None:
        paths = ("/home/me/private/x.py", "../private/x.py", f"{pinned.PACKAGE}/x.py")
        reason = "invalid syntax (x.py, line 1)"
        self.assertEqual(self._shown(_uninspected(reason, *map(_note, paths)), {"ok.py": set()}),
                         ["unknown file, line 1: invalid syntax",
                          "a file that is not in the examined commit: invalid syntax"])

    def test_inspection_safe_leaves_out_source_paths_and_formatting(self) -> None:
        for reason, shown in (
                ("f-string: invalid conversion character 'sk_live_1': expected 's', 'r', or 'a'",
                 "f-string: invalid conversion character [omitted]: expected [omitted], [omitted], or [omitted]"),
                ("[Errno 13] Permission denied: '/home/me/x y.py'", "[omitted] [omitted] Permission denied: [omitted]"),
                ("'utf-8' codec can't decode byte 0xff in position 5: invalid start byte",) * 2,
                ("cannot assign to literal here. Maybe you meant '==' instead of '='?",) * 2,
                ("closing parenthesis ']' does not match opening parenthesis '(' on line 3",) * 2,
                ("expected 'else' after 'if' expression",) * 2,
                ("invalid character '\u201c' (U+201C)", "invalid character [omitted] (U+201C)"),
                ('near "my own words" and \'never closed words', "near [omitted] and [omitted]"),
                ("bad `x`\n## <b> | [a](https://e.com) password=hunter2 \x1b[31m\u202e", "bad" + " [omitted]" * 7)):
            with self.subTest(reason):
                self.assertEqual(self._shown(_uninspected(reason), {}), [f"unknown file: {shown}"])

    def test_inspection_safe_escapes_a_hostile_file_name(self) -> None:
        name = "a`|\n# <b>\u202e\\.py"
        line, = self._shown(_uninspected(f"invalid syntax ({name}, line 1)", _note(f"d/{name}")), {f"d/{name}": set()})
        self.assertEqual(line, r"d/a\u0060\u007c\u000a\u0023 \u003cb\u003e\u202e\u005c.py, line 1: invalid syntax")

    def test_inspection_safe_shows_different_names_differently_once_rendered(self) -> None:
        names = ("b/a c.py", "b/a  c.py", "b/a   c.py", " b/a c.py", "b/ a c.py", "b/a\tc.py", "b/a\\u0020c.py",
                 "b/a \\u0020c.py", "b/\u1f600.py", "b/\U0001f600.py")
        shown = {}
        for name in names:
            reason = f"invalid syntax ({name.rpartition('/')[2]}, line 1)"
            report, text = _report(_uninspected(reason), {**dict.fromkeys(names, set()), name: {reason}})
            line, = report["sections"]["SDK validation"]["uninspected"]
            self.assertIn(f"- `{line}`\n", text)
            self.assertTrue(line.endswith(".py, line 1: invalid syntax"), line)
            shown[" ".join(line.split())] = name  # as a browser shows it
        self.assertEqual(len(shown), len(names), shown)
        self.assertIn("b/a c.py, line 1: invalid syntax", shown, "a plain space stays readable")

    def test_inspection_safe_takes_nothing_from_a_file_name_for_the_reason_or_line(self) -> None:
        name, other = "a (b, line 9).py", "b, line 9).py"  # one ends in the other
        a, b = f"n/{name}", f"n/{other}"
        reason = f"invalid syntax ({name}, line 1)"
        at = r"a \u0028b\u002c line 9\u0029.py, line 1: invalid syntax"
        quote = "invalid character '\u201c' (U+201C)"
        for case, given, notes, export, shown in (
                ("this file", reason, [_note(a)], {a: {reason}, b: set()}, [f"n/{at}"]),
                ("only a note", reason, [_note(a)], {a: set(), b: set()}, [f"n/{at}"]),
                ("no evidence for it", reason, [], {a: set(), b: set()}, [f"unknown file named {at}"]),
                ("not in the commit", reason, [], {"ok.py": set()}, ["unknown file, line 1: invalid syntax"]),
                ("no line", f"too deep ({name})", [_note(a, "too deep")], {a: {f"too deep ({name})"}},
                 [r"n/a \u0028b\u002c line 9\u0029.py: too deep"]),
                ("a reason with parentheses", f"{quote} (x.py, line 2)", [_note("x.py", quote)],
                 {"x.py": {f"{quote} (x.py, line 2)"}, "U+201C) (x.py": set()},
                 ["x.py, line 2: invalid character [omitted] (U+201C)"]),
                ("another failure of this file", reason, [_note(a, "too deep")], {a: {reason}},
                 [f"n/{at}", r"n/a \u0028b\u002c line 9\u0029.py: too deep"])):
            with self.subTest(case):
                self.assertEqual(self._shown(_uninspected(given, *notes), export), shown)

    def test_inspection_safe_points_to_the_saved_stderr_without_a_json_result(self) -> None:
        crash = advisory.Run(1, "", 'File "/home/me/x.py", line 4\nOSError: SECRET')
        silent, valid = advisory.Run(-9, "", "\n"), pinned._strict(*pinned.KNOWN)
        for case, ordinary, strict, expected in (
                ("strict", pinned._run(*pinned.ORDINARY), crash, "no JSON result (exit 1); see sdk-validation.stderr"),
                ("ordinary", crash, valid, "no JSON result (exit 1); see ordinary-validation.stderr"),
                ("nothing saved", pinned._run(*pinned.ORDINARY), silent, "no JSON result (exit -9)")):
            with self.subTest(case):
                found = advisory.section(advisory.sdk_section, strict, ordinary, pinned.BASELINE, pinned.PACKAGE)
                self.assertEqual((found.state, found.detail, found.failures), ("no_evidence", expected, ()))
        self.assertEqual(self._shown(crash, {}), [])
        self.assertNotIn("SECRET", json.dumps(_report(crash, {})))
        found = advisory.section(advisory.ordinary_section, crash, pinned.BASELINE)
        self.assertEqual(found.detail, "no JSON result (exit 1); see ordinary-validation.stderr")

    def test_inspection_safe_keeps_findings_beside_it_as_uncompared_failures(self) -> None:
        reviewed = f"src/b.py:1 hermes_cli.y{pinned.ONLY}"
        run = _uninspected(SYNTAX, others=(reviewed, f"Stale `x` in {pinned.PACKAGE}/plugin.yaml"))
        self._shown(run, {})
        self.assertEqual(_report(run, {})[0]["sections"]["SDK validation"]["failures"],
                         (f"Python SDK: src/b.py hermes_cli.y{pinned.ONLY}", "Python SDK: Stale [omitted] in [omitted]"))

    def test_inspection_safe_is_shown_beside_the_ordinary_failure_it_causes(self) -> None:
        failed = (pinned._row("capability probe", False, "import failed: invalid syntax (__init__.py, line 1)"),)
        rows = (*failed, pinned._row("Python SDK", False, f"{advisory.UNINSPECTED}: invalid syntax (<unknown>, line 1)"))
        report, text = _report(pinned._run(*rows), {"__init__.py": {"invalid syntax (<unknown>, line 1)"}}, failed)
        self.assertEqual((report["verdict"], report["sections"]["SDK validation"]["state"]), ("fail", "no_evidence"))
        self.assertIn("- `__init__.py, line 1: invalid syntax`\n", text)

    def test_inspection_safe_reads_the_export_without_running_it(self) -> None:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, source in (("ok.py", b"raise SystemExit('executed')\n'\\d'\n"), ("d/bad.py", b"\nx = = 1\n"),
                             ("d/bytes.py", b"x = '\xff'\n")):
            (root / name).parent.mkdir(exist_ok=True)
            (root / name).write_bytes(source)
        self.assertEqual(advisory.python_files(root), {
            "ok.py": set(), "d/bad.py": {"invalid syntax (bad.py, line 2)", "invalid syntax (<unknown>, line 2)"},
            "d/bytes.py": {"'utf-8' codec can't decode byte 0xff in position 5: invalid start byte"}})


def _suite(*lines: str, ran: int, last: str = "OK", exit_code: int = 0) -> Any:
    return advisory.section(advisory.suite_section, advisory.Run(
        exit_code, "", "\n".join((*lines, "", f"Ran {ran} tests in 0.1s", "", last, ""))))


class TestCoverageEvidence(unittest.TestCase):
    LINES = tuple(pinned.SUITE.splitlines())

    def test_coverage_evidence_counts_every_group(self) -> None:
        passed = _suite(*self.LINES, ran=len(self.LINES))
        self.assertEqual(passed.state, "pass")
        for word in advisory.TEST_FILTERS:
            self.assertRegex(passed.detail, rf"\b{word} 1\b")

    def test_coverage_evidence_of_one_group_never_stands_in_for_another(self) -> None:
        for word in advisory.TEST_FILTERS:
            rest = [line for line in self.LINES if not re.match(rf"test_{word}\b", line)]
            self.assertEqual(len(rest), len(self.LINES) - 1)
            for case, extra in (
                    ("absent", ()), ("only mentioned", (f"test_other_{word} (tests.sdk_{word}.T.test_other_{word}) ... ok",)),
                    ("a longer word", (f"test_{word}s (tests.sdk_x.T.test_{word}s) ... ok",)),
                    ("not a result", (f"log: test_{word} (tests.sdk_x.T.test_{word}) ... ok",))):
                with self.subTest(word=word, case=case):
                    found = _suite(*rest, *extra, ran=len(rest))
                    self.assertEqual((found.state, found.detail), ("no_evidence", f"no test passed for: {word}"))

    def test_coverage_evidence_needs_a_passing_result_for_every_test(self) -> None:
        rest, last = self.LINES, "test_worker_more (tests.sdk_x.T.test_worker_more) ... ok"  # its group has another
        ran = len(rest) + 1
        name = last.removesuffix("ok")
        for case, line, end, exit_code, state in (
                ("skipped", f"{name}skipped 'no host'", "OK (skipped=1)", 0, "no_evidence"),
                ("skipped behind a clean end", f"{name}skipped 'no host'", "OK", 0, "no_evidence"),
                ("expected failure", f"{name}expected failure", "OK (expected failures=1)", 0, "no_evidence"),
                ("cut off", name, "OK", 0, "no_evidence"), ("counted twice", rest[0], "OK", 0, "no_evidence"),
                ("failed", f"{name}FAIL", "FAILED (failures=1)", 1, "fail"),
                ("described", last.replace(" ... ", "\nWhat it shows. ... "), "OK", 0, "pass")):
            with self.subTest(case):
                self.assertEqual(_suite(*rest, line, ran=ran, last=end, exit_code=exit_code).state, state)


    def test_coverage_evidence_of_every_comparison_group_must_be_complete(self) -> None:
        groups = ("panel_read", "arena_read", "read_refusal", "read_worker", "manifest_drift", "schema_drift",
                  "observer_identity", "observer_lineage", "observer_usage", "observer_failure", "reasoning_discovery")
        self.assertLessEqual(set(groups), set(advisory.TEST_FILTERS))
        ran = len(self.LINES) + 1
        for word in groups:
            # Beside a passing case of the same group, which must not stand in for this one.
            name = f"test_{word}_more (tests.sdk_x.T.test_{word}_more) ... "
            for case, line, last, exit_code, state in (
                    ("skipped", f"{name}skipped 'no host'", "OK (skipped=1)", 0, "no_evidence"),
                    ("a skipped part", f"{name}\n  test_{word}_more (tests.sdk_x.T.test_{word}_more) (args={{}}) ... skipped ''",
                     "OK (skipped=1)", 0, "no_evidence"),
                    ("cut off", name, "OK", 0, "no_evidence"), ("missing", "", "OK", 0, "no_evidence"),
                    ("failed", f"{name}FAIL", "FAILED (failures=1)", 1, "fail"), ("passed", f"{name}ok", "OK", 0, "pass")):
                with self.subTest(word=word, case=case):
                    found = _suite(*self.LINES, line, ran=ran, last=last, exit_code=exit_code)
                    self.assertEqual(found.state, state)
            self.assertRegex(found.detail, rf"\b{word} 2\b")


class TestCoverageEvidenceCommand(unittest.TestCase):
    """The whole command over the stand-in checkouts of the pinned tests."""

    setUp = pinned.TestAdvisoryCommand.setUp
    _report = pinned.TestAdvisoryCommand._report

    def test_coverage_evidence_decides_the_exit_of_the_command(self) -> None:
        suite = self.package / "tests" / "sdk_status.py"
        text = suite.read_text(encoding="utf-8")
        case = "def test_coverage_evidence(self): "
        self.assertIn(f"{case}pass", text)
        forged = r"import sys; print('x\ntest_coverage_evidence (tests.sdk_x.T.test_coverage_evidence) ... ok', file=sys.stderr)"
        for name, changed, verdict in (
                ("absent", f"def test_other(self): {forged}", "no_evidence"),
                ("skipped", f"{case}self.skipTest('no host')", "no_evidence"), ("failed", f"{case}self.fail()", "fail"),
                ("restored", f"{case}pass", "known")):
            with self.subTest(name):
                pinned._commit(self.package, {
                    "tests/sdk_status.py": text.replace(f"{case}pass", changed), "case.txt": name})
                code, report = self._report(name)
                self.assertEqual((code, report["verdict"], report["sections"]["SDK validation"]["state"]),
                                 (int(verdict != "known"), verdict, "known"))

    def test_coverage_evidence_includes_every_release_only_module(self) -> None:
        pinned._commit(self.package, {
            "tests/sdk_more.py": "import unittest\nclass T(unittest.TestCase):\n    def test_x(self): self.fail()\n"})
        code, report = self._report()
        self.assertEqual((code, report["verdict"]), (1, "fail"))


if __name__ == "__main__":
    unittest.main()
