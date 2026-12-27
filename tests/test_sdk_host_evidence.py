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
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from tests import check_sdk_host as check
from tests import host_probe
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

    def test_evidence_integrity_a_malformed_note_proves_no_process(self) -> None:
        for mode in check.MODES:
            for change in ({"origins": None}, {"parent_pid": "10"}, {"pid": None}, {"pid": True}):
                self.refused(mode, "malformed", lambda _, notes: notes[0].update(change))  # noqa: B023
            self.refused(mode, "malformed: pid", lambda _, notes: notes[1].pop("pid"))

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


class _Runs:
    """Stands in for real discoveries: each gives the next prepared result."""

    scratch = Path("/s")

    def __init__(self, *results: Any) -> None:
        self.results = list(results)

    def discover(self, *_: Any) -> Any:
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def roots(self, _: Any) -> dict[str, Path]:
        return ROOTS

    trial, identified = check.Fixture.trial, check.Fixture.identified


class TestModeOutcomes(unittest.TestCase):
    EMPTY: dict[str, Any] = {"hooks": [], "middleware": [], "other": [], "tools": {}}

    def outcomes(self, mode: str, first: Any, *more: Any) -> dict[str, check.Case]:
        contract = mock.Mock(CONTRACT=self.EMPTY, _drift=lambda one, other: [key for key in other if one[key] != other[key]])
        seen = check._Mode(_Runs(first, *more), contract, mode, Path("/f"))  # type: ignore[arg-type]
        steps: list[tuple[str, Any, Callable[[], Any]]] = [
            ("discovery", check.ALONE, seen.discovery), ("identity", check.RELATIONS[mode], seen.identity),
            ("declaration", [], lambda: seen.drift(check.declared(seen.first()[1]))),
            ("registration", [], lambda: seen.drift(check.registered(seen.first()[0])))]
        if more:
            steps.append(("wrong source", "", seen.misled))
        return {name: check.case(mode, name, "", expected, observe) for name, expected, observe in steps}

    def sound(self, mode: str, **changes: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        probe, notes = copy.deepcopy(_observed(mode))
        notes[0]["declared"] = {**self.EMPTY, **changes}
        return {**probe, "plugins": copy.deepcopy(check.ALONE), "ledger": {}, "tools": {}}, notes

    def test_what_only_the_plugin_itself_declares_is_a_difference(self) -> None:
        for mode in check.MODES:
            with self.subTest(mode):
                self.assertEqual({c.result for c in self.outcomes(mode, self.sound(mode)).values()}, {check.EXPECTED})
                found = self.outcomes(mode, self.sound(mode, other=["surfaces"]))
                self.assertEqual((found["declaration"].result, found["declaration"].observed), (check.UNEXPECTED, ["other"]))
                self.assertEqual(found["registration"].result, check.EXPECTED)
                probe, notes = self.sound(mode)
                del notes[0]["declared"]
                self.assertEqual(self.outcomes(mode, (probe, notes))["declaration"].result, check.NO_EVIDENCE)

    def test_a_refusal_is_an_outcome_with_its_reason_and_a_missing_result_is_not(self) -> None:
        for mode in check.MODES:
            for loaded in (False, True):  # refused before or after its own code ran to the end
                with self.subTest(mode=mode, loaded=loaded):
                    probe, notes = self.sound(mode)
                    probe["plugins"]["factonio"].update(enabled=False, error="REASON")
                    found = self.outcomes(mode, (probe, notes if loaded else []))
                    discovery = found["discovery"]
                    self.assertEqual((discovery.result, discovery.observed["factonio"]["error"]), (check.UNEXPECTED, "REASON"))
                    self.assertEqual({(c.result, c.observed) for name, c in found.items() if name != "discovery"},
                                     {(check.NO_EVIDENCE, "Hermes did not load the plugin: REASON")})
            with self.subTest(mode=mode, probe="missing"):
                missing = self.outcomes(mode, check.EvidenceError("no result from Hermes"))
                self.assertEqual({c.result for c in missing.values()}, {check.NO_EVIDENCE})

    def test_only_a_wrong_source_counts_in_its_control(self) -> None:
        for given, result in ((check.WrongSource(""), check.EXPECTED), (check.WrongSource("Hermes"), check.UNEXPECTED),
                              (check.EvidenceError("stopped"), check.NO_EVIDENCE), (self.sound("host"), check.UNEXPECTED)):
            with self.subTest(given=given):
                self.assertEqual(self.outcomes("host", self.sound("host"), given)["wrong source"].result, result)

    def test_the_probe_reads_a_registered_tool_whatever_its_name(self) -> None:
        held = ("factonio_a", "other_tool", "foreign")
        registry = mock.Mock(get_all_tool_names=lambda: list(held),
                             get_entry=lambda name: mock.Mock(toolset="t", schema={}) if name in held else None)
        order = [mock.Mock(plugin_key="factonio", active=True, kind="tool", key=key) for key in ("factonio_a", "other_tool", "gone")]
        with mock.patch.dict(sys.modules, {"tools": mock.Mock(), "tools.registry": mock.Mock(registry=registry)}):
            found = host_probe.discovered(mock.Mock(_registration_order=order, _plugins={}))
        self.assertEqual(sorted(found["tools"]), ["factonio_a", "other_tool"])
        with self.assertRaisesRegex(check.EvidenceError, "differ"):  # `gone` is registered and not held
            check.registered(found)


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

    def test_evidence_integrity_a_missing_part_hides_no_measured_failure(self) -> None:
        def look(value: Any) -> Any:
            return mock.Mock(side_effect=value) if isinstance(value, Exception) else lambda: value

        gone, other, expected = check.EvidenceError("gone"), check.EvidenceError("also gone"), {"l": 1, "r": 2}
        for left, right, result, observed in (
                (1, 2, check.EXPECTED, expected), (gone, 2, check.NO_EVIDENCE, "gone"), (1, gone, check.NO_EVIDENCE, "gone"),
                (gone, 3, check.UNEXPECTED, {"l": {check.NO_EVIDENCE: "gone"}, "r": 3}),
                (True, gone, check.UNEXPECTED, {"l": True, "r": {check.NO_EVIDENCE: "gone"}}),
                (gone, other, check.NO_EVIDENCE, "gone; also gone"), (gone, check.Refused("why"), check.UNEXPECTED, "why")):
            with self.subTest(left=left, right=right):
                found = check.case("host", "a", "", expected, lambda: check.parts(expected, {"l": look(left), "r": look(right)}))  # noqa: B023
                self.assertEqual((found.result, found.observed), (result, observed))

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
        found = check.strict_result(self.run_of(findings), self.run_of({}), REVIEWED, "/p")
        self.assertEqual(found.pop("failed"), [])
        return found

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
                check.strict_result(strict, ordinary, REVIEWED, "/p")

    def failing(self, detail: str = "dangerous call in /p/a.py", findings: tuple[str, ...] = ()) -> Any:
        """A validation whose last ordinary check fails."""
        payload = json.loads(self.run_of({name: 1 for name in findings}).stdout)
        payload["checks"][1].update(ok=False, detail=detail)
        return check.advisory.Run(1, json.dumps({**payload, "ok": False}), "")

    def both(self, ordinary: Any, strict: Any) -> tuple[str, list[check.Case]]:
        expected = {"exit": 1, "failed": [], "reviewed": 3, "new": [], "gone": []}
        cases = [check.case("package", "ordinary", "", {"exit": 0, "state": "pass", "checks": 2, "failed": []},
                            lambda: check.ordinary_result(ordinary, REVIEWED, "/p")),
                 check.case("package", "strict", "", expected, lambda: check.strict_result(strict, ordinary, REVIEWED, "/p"))]
        return check.verdict(cases, Counter([("package", "ordinary"), ("package", "strict")]), [])[0], cases

    def test_each_validation_keeps_its_own_result(self) -> None:
        sound, whole = self.run_of({}), self.run_of(REVIEWED["sdk_findings"])
        stopped = check.advisory.Run(None, "", "stopped after 600 s")
        good, bad, none = check.EXPECTED, check.UNEXPECTED, check.NO_EVIDENCE
        for name, ordinary, strict, state, results in (
                ("both sound", sound, whole, "complete", [good, good]),
                ("ordinary failed, strict stopped", self.failing(), stopped, "failed", [bad, none]),
                ("ordinary passed, strict stopped", sound, stopped, "no_result", [good, none]),
                ("ordinary stopped, strict as reviewed", stopped, whole, "no_result", [none, none]),
                ("ordinary stopped, a new finding", stopped, self.run_of({**REVIEWED["sdk_findings"], "c.py z": 1}), "failed", [none, bad]),
                ("ordinary stopped, a check failed beside findings", stopped, self.failing(findings=("a.py x",)), "failed", [none, bad]),
                ("ordinary stopped, a failure without findings", stopped, self.failing(), "failed", [none, bad]),
                ("a check without an outcome", self.failing(check.advisory.NO_OUTCOME[0]), stopped, "no_result", [none, none])):
            with self.subTest(name):
                found, cases = self.both(ordinary, strict)
                self.assertEqual((found, [c.result for c in cases]), (state, results))
        cases = self.both(self.failing(), stopped)[1]
        self.assertEqual(cases[0].observed["failed"], ["capability probe: dangerous call in <package>/a.py"])
        self.assertEqual(cases[1].observed, "no JSON result (exit None): stopped after 600 s")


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

    def test_a_facade_notes_every_kind_of_declaration(self) -> None:
        body = """
from types import SimpleNamespace as Item
class Plugin:
    tools = property(lambda _: (Item(name="t", toolset="s", schema={"description": "d"}, summary="", emoji="", requires_env=("KEY",),
                                     default_platforms=()),))
    subscriptions = property(lambda _: (Item(hook=Item(name="b")), Item(hook=Item(name="a")), Item(hook=Item(name="a"))))
    wrappers = property(lambda _: (Item(target=Item(name="m")),))
    initializer = property(lambda _: print)
    a_later_kind = property(lambda _: (1,))
    unused = property(lambda _: ())
plugin = Plugin()
"""
        env = self.fixture.environment()
        run = check.execute([sys.executable, "-B", str(self.fixture.facade("kinds", body) / "__init__.py")], self.root, env)
        self.assertEqual((run.exit, run.stderr), (0, ""))
        notes = [json.loads(line) for line in (Path(env["HERMES_HOME"]) / check.NOTES).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(check.declared(notes), {
            "hooks": ["a", "a", "b"], "middleware": ["m"], "other": ["a_later_kind", "initializer", "t.requires_env"],
            "tools": {"t": {"toolset": "s", "description": "d"}}})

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

    def loaded(self, env: dict[str, str], error: Any) -> dict[str, Any]:
        """What `probed` makes of a Hermes that gives this reason for not loading the plugin."""
        origins = {name: str(self.fixture.hermes / name / "__init__.py") for name in ("hermes_cli", "hermes_sdk")}
        result = {"network": [], "origins": origins, "plugins": {"factonio": {"source": "user", "enabled": False, "error": error}}}
        (self.package / "tests" / "host_probe.py").write_text(f"import sys; open(sys.argv[1], 'w').write({json.dumps(result)!r})", encoding="utf-8")
        plugin = self.root / "refused"
        plugin.mkdir(exist_ok=True)
        return self.fixture.probed(env, plugin, "host")[0]

    def test_evidence_integrity_a_refused_load_keeps_its_reason_and_no_home(self) -> None:
        outside = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="factonio-elsewhere-"))).resolve()
        (outside / "real").mkdir()
        (outside / "link").symlink_to(outside / "real")
        for home in (outside / "real", outside / "link"):  # neither is in the runner's scratch
            profile = home / ".hermes" / "profiles" / "factonio"
            profile.mkdir(parents=True, exist_ok=True)
            env = {**self.fixture.environment(), "HOME": str(home), "HERMES_HOME": str(profile)}
            named = "<HOME>/.hermes/profiles/factonio"
            for place, shown in ((profile, named), (profile.resolve(), named), (self.root, "<scratch>")):
                with self.subTest(home=home.name, place=place):
                    probe = self.loaded(env, f"cannot import name 'gone' from 'x' ({place}/{'d' * 150}/x.py): the useful reason")
                    found = check.case("host", "a", "", 1, lambda: check.accepted(probe))  # noqa: B023
                    state, diagnostics = check.verdict([found], Counter([("host", "a")]), [])
                    self.assertEqual((found.result, state), (check.UNEXPECTED, "failed"))
                    self.assertIn(f"cannot import name 'gone' from 'x' ({shown}/", found.observed)
                    self.assertTrue(found.observed.endswith("the useful reason"))
                    self.assertNotIn(str(outside), json.dumps([probe["plugins"], found.observed, diagnostics]))
        apart = {**self.fixture.environment(), "HERMES_HOME": str(outside / "real")}
        self.assertEqual(self.loaded(apart, f"no {outside}/real/x")["plugins"]["factonio"]["error"], "no <HERMES_HOME>/x")
        self.assertIsNone(self.loaded(apart, None)["plugins"]["factonio"]["error"])

    def test_evidence_integrity_a_malformed_result_is_no_evidence_and_no_crash(self) -> None:
        plugin = self.root / "plugin"
        plugin.mkdir()
        for result, note in (([], ""), ({"network": None}, ""), ({"network": []}, ""), ({"network": []}, "1"), ({"network": []}, '{"pid": 1}'),
                             ({"network": [], "origins": {}, "plugins": {"factonio": None}}, "")):
            script = (f"import os, sys; open(sys.argv[1], 'w').write({json.dumps(result)!r}); "
                      f"open(os.path.join(os.environ['HERMES_HOME'], '{check.NOTES}'), 'w').write({note!r})")
            (self.package / "tests" / "host_probe.py").write_text(script, encoding="utf-8")
            with self.subTest(result=result, note=note), self.assertRaisesRegex(check.EvidenceError, "malformed"):
                self.fixture.probed(self.fixture.environment(), plugin, "host")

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

    def test_evidence_integrity_only_the_repeat_command_names_the_checkout(self) -> None:
        def found(_: Any, hermes: Path, scratch: Path) -> dict[str, Any]:
            return {"evidence": "no_result", "diagnostics": [f"cannot import name 'gone' ({hermes}/a.py, {scratch}/b.py, {check.ROOT}/c.py)"]}

        hermes = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="h\u00e9rmes-"))).resolve()
        with mock.patch.object(check, "measure", found):
            report = self.report(hermes)
        self.assertEqual(report["diagnostics"], ["cannot import name 'gone' (<hermes>/a.py, <scratch>/b.py, <factonio>/c.py)"])
        self.assertIn(str(hermes), report["reproduce"])

    def broken(self, *cases: check.Case, by: Exception) -> dict[str, Any]:
        def run(*_: Any) -> Iterator[check.Case]:
            yield from cases
            raise by

        clean = {"revision": "r", "problem": ""}
        with (mock.patch.object(check, "identify", return_value=(clean, clean, [])),
              mock.patch.object(check.advisory.bench_discovery, "export_revision"), mock.patch.object(sys, "path", [*sys.path]),
              mock.patch.object(check.advisory, "checkout", return_value=clean)):
            return check.measure(check.Suite(run, Counter([("host", "a")]), ()), Path("/h"), Path("/s"))

    def test_a_run_that_breaks_keeps_its_revisions_and_what_it_measured(self) -> None:
        for name, observed, evidence in (("good", 1, "no_result"), ("unexpected", 2, "failed")):
            with self.subTest(name):
                report = self.broken(check.case("host", "a", "", 1, lambda: observed), by=KeyError("x"))  # noqa: B023
                self.assertEqual((report["evidence"], report["factonio"]["revision"], report["hermes"]["revision"]), (evidence, "r", "r"))
                self.assertEqual(report["host"]["cases"]["a"]["observed"], observed)
                self.assertIn("the check itself broke: KeyError", report["diagnostics"][0])

    def test_a_trial_that_does_not_import_is_an_unexpected_outcome(self) -> None:
        with mock.patch.dict(sys.modules, {check.ADAPTER: None}):
            imported, = check.baseline(mock.Mock(), {})
        self.assertEqual((imported.name, imported.result), ("trial import", check.UNEXPECTED))
        self.assertIn("ModuleNotFoundError: ", imported.observed)
        self.assertEqual(check.verdict([imported], check.BASELINE_PLAN, [])[0], "failed")


if __name__ == "__main__":
    unittest.main()
