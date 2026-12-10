"""Pure `harness/gaps.py` core of the advisory `harness audit` `gap_report` (schema v1) on in-memory inputs."""

from __future__ import annotations

import sys
import unittest
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.ports import StackToolkitEntry as T
from factonio.harness import gaps as g

PY_TOOLKIT = (T("ruff", "static_check", "lint-python"), T("mypy", "static_check", "typecheck-python"),
              T("pytest", "custom", "tests-python"), T("coverage-py", "custom", None),
              T("ruff", "code_health", "code-health-python"), T("hypothesis", "property_test", "property-tests"),
              T("mutmut", "mutation", "mutation"))
JS_TOOLKIT = (T("oxlint", "static_check", "lint-js"), T("tsrs", "static_check", "typecheck-js"),
              T("stryker", "mutation", "mutation"))
STATEFUL_NONE: dict[str, Any] = {"gaps": [], "waived": []}
O11Y_ON: dict[str, Any] = {"opt_ins": {"o11y_check": "on"}}
FLAG_ON: dict[str, Any] = {"opt_ins": {"flag_audit": "on"}}


def _hook(name: str, kind: str, **extra: Any) -> dict[str, Any]:
    return {"name": name, "kind": kind, **extra}


def _cap(name: str, stack: str, configured: Any = True) -> dict[str, Any]:
    return {"name": name, "stack": stack, "configured": configured, "installed": True}


def _report(**kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "hooks": [], "stacks": [], "toolkits": {}, "capabilities": {}, "waivers": [], "unhonored": [],
        "stateful_core": STATEFUL_NONE, "storage_advisories": [], "harness_present": True,
        "manifest_schema_version": 4,
    }
    return g.gap_report(**{**args, **kw})


def _cat(report: dict[str, Any], category: str) -> dict[str, Any]:
    return next(c for c in report["categories"] if c["category"] == category)


def _tk(report: dict[str, Any], stack: str, category: str) -> dict[str, Any]:
    return next(e for e in report["toolkit"] if (e["stack"], e["category"]) == (stack, category))


class TestVocabulary(unittest.TestCase):
    def test_fixed_vocabularies(self) -> None:
        self.assertEqual(g.GAP_REPORT_SCHEMA_VERSION, 1)
        self.assertEqual(g.GAP_CATEGORIES, ("static_check", "tests", "architecture", "code_health", "property_test",
                                            "mutation", "formal_spec", "visual_diff", "o11y_check", "flag_audit"))
        self.assertEqual(g.GAP_STATUSES, ("gated", "optional_only", "waived", "gap", "not_applicable", "planned"))
        self.assertEqual(g.GAP_ACTIONS, ("adopt", "scaffold", "migrate", "waive"))
        self.assertEqual(g.TOOLKIT_STATUSES, ("starter", "canonical", "non_canonical", "missing"))

    def test_kind_category(self) -> None:
        self.assertEqual(g.kind_category("custom"), "tests")
        self.assertEqual(g.kind_category("mutation"), "mutation")


class TestHookCategories(unittest.TestCase):
    def test_kind_and_test_reports(self) -> None:
        cases = {
            "plain": (_hook("a", "static_check"), ["static_check"]),
            "custom": (_hook("a", "custom"), ["tests"]),
            "junit": (_hook("a", "static_check", report={"parser": "junit"}), ["static_check", "tests"]),
            "lcov": (_hook("a", "code_health", report={"parser": "lcov"}), ["code_health", "tests"]),
            "coverage_py": (_hook("a", "mutation", report={"parser": "coverage_py"}), ["mutation", "tests"]),
            "cobertura": (_hook("a", "code_health", report={"parser": "cobertura"}), ["code_health", "tests"]),
            "jacoco": (_hook("a", "static_check", report={"parser": "jacoco"}), ["static_check", "tests"]),
            "custom with report": (_hook("a", "custom", report={"parser": "lcov"}), ["tests"]),
            "sarif": (_hook("a", "static_check", report={"parser": "sarif"}), ["static_check"]),
            "report not a mapping": (_hook("a", "mutation", report="junit"), ["mutation"]),
            "omitted kind is custom": ({"name": "a"}, ["tests"]),
            "null kind is custom": ({"name": "a", "kind": None}, ["tests"]),
            "empty kind is custom": ({"name": "a", "kind": ""}, ["tests"]),
            "omitted kind with report": ({"name": "a", "report": {"parser": "junit"}}, ["tests"]),
            "unknown kind": (_hook("a", "invariant"), []),
            "padded kind": (_hook("a", " custom"), []),
            "non-string kind": ({"name": "a", "kind": 7}, []),
            "tests is no kind": (_hook("a", "tests"), []),
            "phase 2": (_hook("a", "o11y_check"), ["o11y_check"]),
        }
        for label, (hook, expected) in cases.items():
            with self.subTest(label):
                self.assertEqual(g.hook_categories(hook), expected)

    def test_hook_index_splits_required_and_optional(self) -> None:
        hooks = [_hook("lint", "static_check"), _hook("lint", "static_check"), _hook("opt", "static_check",
                 optional=True), _hook("str-opt", "static_check", optional="true"), "not-a-hook",
                 {"kind": "mutation"}, _hook("  ", "mutation"), _hook(" lint ", "static_check"),
                 _hook("cov", "code_health", optional=True, report={"parser": "lcov"})]
        report = _report(hooks=hooks)
        static = _cat(report, "static_check")
        self.assertEqual((static["hooks"], static["optional_hooks"]), (["lint", "str-opt"], ["opt"]))
        self.assertEqual((_cat(report, "mutation")["hooks"], _cat(report, "mutation")["status"]), ([], "gap"))
        self.assertEqual((_cat(report, "tests")["hooks"], _cat(report, "tests")["optional_hooks"]), ([], ["cov"]))
        self.assertEqual(_cat(report, "code_health")["status"], "optional_only")


class TestEmbeddedArchitectureLinters(unittest.TestCase):
    def test_vocabularies(self) -> None:
        self.assertEqual(g.TEST_REPORT_PARSERS, ("junit", "lcov", "coverage_py", "cobertura", "jacoco"))
        self.assertEqual(g.EMBEDDED_ARCHITECTURE_LINTERS, {"archunit": "tests", "konsist": "tests",
                                                           "netarchtest": "tests", "archunitnet": "tests",
                                                           "phpat": "static_check"})

    def _arch(self, hooks: list[Any], *caps: tuple[str, str, Any], cap_category: str = "architecture_linters",
              **kw: Any) -> tuple[str, list[str], list[str], list[str]]:
        entries = [_cap(name, stack, configured) for name, stack, configured in caps]
        arch = _cat(_report(hooks=hooks, capabilities={cap_category: entries}, **kw), "architecture")
        return arch["status"], arch["hooks"], arch["optional_hooks"], arch["actions"]

    def test_tests_hooks_cover_test_embedded_linters(self) -> None:
        tests = [_hook("tests-jvm", "custom"), _hook("cov", "code_health", optional=True, report={"parser": "jacoco"}),
                 _hook("lint", "static_check")]
        for name, stack in (("archunit", "jvm"), ("konsist", "jvm"), ("netarchtest", "dotnet"),
                            ("archunitnet", "dotnet")):
            with self.subTest(name):
                self.assertEqual(self._arch(tests, (name, stack, True)), ("gated", ["tests-jvm"], ["cov"], []))
        optional = [_hook("tests-jvm", "custom", optional=True), _hook("lint", "static_check")]
        self.assertEqual(self._arch(optional, ("archunit", "jvm", True)),
                         ("optional_only", [], ["tests-jvm"], ["adopt", "waive"]))
        self.assertEqual(self._arch([_hook("lint", "static_check")], ("archunit", "jvm", True)),
                         ("gap", [], [], ["adopt", "waive"]))

    def test_static_check_hooks_cover_phpat(self) -> None:
        hooks = [_hook("phpstan", "static_check"), _hook("lint", "static_check", optional=True),
                 _hook("tests-php", "custom")]
        self.assertEqual(self._arch(hooks, ("phpat", "php", True)), ("gated", ["phpstan"], ["lint"], []))
        both = self._arch(hooks, ("phpat", "php", True), ("archunit", "jvm", True), ("deptrac", "php", True))
        self.assertEqual(both, ("gated", ["phpstan", "tests-php"], ["lint"], []))
        shared = [_hook("junit", "static_check", report={"parser": "junit"}),
                  _hook("opt", "static_check", optional=True, report={"parser": "junit"})]
        self.assertEqual(self._arch(shared, ("phpat", "php", True), ("archunit", "jvm", True)),
                         ("gated", ["junit"], ["opt"], []))
        self.assertEqual(self._arch([_hook("lint", "static_check", optional=True)], ("phpat", "php", True)),
                         ("optional_only", [], ["lint"], ["adopt", "waive"]))

    def test_unconfigured_or_dedicated_linters_keep_the_exact_status(self) -> None:
        hooks = [_hook("tests", "custom"), _hook("lint", "static_check")]
        gap = ("gap", [], [], ["waive"])
        self.assertEqual(self._arch(hooks), gap)
        self.assertEqual(self._arch(hooks, ("archunit", "jvm", False)), gap)
        self.assertEqual(self._arch(hooks, ("archunit", "jvm", "true")), gap)
        self.assertEqual(self._arch(hooks, ("archunit", "jvm", True), cap_category="test_runners"), gap)
        self.assertEqual(self._arch(hooks, ("deptrac", "php", True)), ("gap", [], [], ["adopt", "waive"]))
        self.assertEqual(self._arch(hooks, ("archunit", "jvm", True), waivers=[{"gap": "architecture"}])[:2],
                         ("gated", ["tests"]))

    def test_declared_architecture_hooks_combine_with_embedded_covering_hooks(self) -> None:
        placeholder = _hook("architecture", "architecture", optional=True)
        archunit = ("archunit", "jvm", True)
        self.assertEqual(self._arch([_hook("tests-jvm", "custom"), placeholder], archunit),
                         ("gated", ["tests-jvm"], ["architecture"], []))
        self.assertEqual(self._arch([_hook("tests-jvm", "custom", optional=True), placeholder], archunit),
                         ("optional_only", [], ["architecture", "tests-jvm"], ["adopt", "waive"]))
        self.assertEqual(self._arch([placeholder, _hook("tests-jvm", "custom", optional=True)], archunit,
                                    ("konsist", "jvm", True)),
                         ("optional_only", [], ["architecture", "tests-jvm"], ["adopt", "waive"]))
        both = [_hook("arch", "architecture"), _hook("arch", "architecture", report={"parser": "junit"}),
                _hook("tests-jvm", "custom")]
        self.assertEqual(self._arch(both, archunit), ("gated", ["arch", "tests-jvm"], [], []))
        self.assertEqual(self._arch([_hook("tests-jvm", "custom"), placeholder]),
                         ("optional_only", [], ["architecture"], ["adopt", "waive"]))
        index = {"architecture": (["a", "t"], ["p"]), "tests": (["t", "u"], ["p", "o"]), "static_check": ([], [])}
        linters = [("architecture_linters", "archunit", "jvm")]
        self.assertEqual(g.embedded_architecture_hooks(index, linters), (["a", "t", "u"], ["p", "o"]))
        self.assertEqual(g.embedded_architecture_hooks(index, []), (["a", "t"], ["p"]))
        self.assertEqual(index["architecture"], (["a", "t"], ["p"]))
        index["architecture"] = ([], [])
        self.assertEqual(g.embedded_architecture_hooks(index, linters), (["t", "u"], ["p", "o"]))
        self.assertEqual(g.embedded_architecture_hooks(index, []), ([], []))


class TestStatus(unittest.TestCase):
    def test_precedence(self) -> None:
        self.assertEqual(g.category_status("mutation", ["m"], ["o"], True, STATEFUL_NONE), "gated")
        self.assertEqual(g.category_status("mutation", [], ["o"], True, STATEFUL_NONE), "waived")
        self.assertEqual(g.category_status("mutation", [], ["o"], False, STATEFUL_NONE), "optional_only")
        self.assertEqual(g.category_status("mutation", [], [], False, STATEFUL_NONE), "gap")

    def test_defaults_by_category(self) -> None:
        expected = {"static_check": "gap", "tests": "gap", "architecture": "gap", "code_health": "gap",
                    "property_test": "gap", "mutation": "gap", "formal_spec": "not_applicable",
                    "visual_diff": "not_applicable", "o11y_check": "not_applicable", "flag_audit": "not_applicable"}
        report = _report()
        self.assertEqual({c["category"]: c["status"] for c in report["categories"]}, expected)
        self.assertEqual([c["phase"] for c in report["categories"]], [1, 1, 1, 1, 1, 1, 1, 1, 2, 2])

    def test_formal_spec_follows_stateful_core(self) -> None:
        gap = {"path": "a_fsm.py", "stack": "python"}
        for stateful, status in (({"gaps": [gap], "waived": [gap]}, "gap"), ({"gaps": [], "waived": [gap]}, "waived"),
                                 ({}, "not_applicable")):
            with self.subTest(stateful=stateful):
                self.assertEqual(_cat(_report(stateful_core=stateful), "formal_spec")["status"], status)

    def test_o11y_check_status_precedence_follows_tracing_sdk_signals(self) -> None:
        sdk = {"tracing_sdks": [_cap("opentelemetry-go", "go")]}
        waiver = [{"gap": "o11y_check"}]
        cases: dict[str, tuple[dict[str, Any], str, list[str]]] = {
            "required hook": ({"hooks": [_hook("o", "o11y_check")], "capabilities": sdk, "waivers": waiver},
                              "gated", []),
            "required hook, opted in": ({"hooks": [_hook("o", "o11y_check")], "capabilities": sdk, **O11Y_ON},
                                        "gated", []),
            "waived": ({"hooks": [_hook("o", "o11y_check", optional=True)], "capabilities": sdk, "waivers": waiver},
                       "waived", []),
            "optional hook": ({"hooks": [_hook("o", "o11y_check", optional=True)]}, "optional_only", ["adopt", "waive"]),
            "configured sdk": ({"capabilities": sdk, **O11Y_ON}, "gap", ["adopt", "waive"]),
            "configured sdk, off": ({"capabilities": sdk}, "not_applicable", []),
            "configured sdk, explicit off": ({"capabilities": sdk, "opt_ins": {"o11y_check": "off"}},
                                             "not_applicable", []),
            "configured sdk, other opt-in": ({"capabilities": sdk, **FLAG_ON}, "not_applicable", []),
            "external signal": ({"signals": ["o11y_check"], **O11Y_ON}, "gap", ["waive"]),
            "external signal, off": ({"signals": ["o11y_check"]}, "not_applicable", []),
            "unconfigured sdk": ({"capabilities": {"tracing_sdks": [_cap("opentelemetry-go", "go", False)]}},
                                 "not_applicable", []),
            "other capability": ({"capabilities": {"linters": [_cap("ruff", "python")]}}, "not_applicable", []),
            "other signal": ({"signals": ["flag_audit"], **O11Y_ON}, "not_applicable", []),
            "no signal": ({**O11Y_ON}, "not_applicable", []),
        }
        for label, (kw, status, actions) in cases.items():
            with self.subTest(label):
                report = _report(**kw)
                self.assertEqual((_cat(report, "o11y_check")["status"], _cat(report, "o11y_check")["actions"]),
                                 (status, actions))
                self.assertEqual((_cat(report, "o11y_check")["phase"], report["summary"]["planned"]), (2, 0))

    def test_delivered_phase_2_kinds_follow_signals(self) -> None:
        self.assertEqual(g.category_status("flag_audit", [], [], False, STATEFUL_NONE, True), "gap")
        self.assertEqual(g.category_status("flag_audit", [], [], False, STATEFUL_NONE), "not_applicable")
        self.assertEqual(g.category_status("o11y_check", [], [], False, STATEFUL_NONE, True), "gap")
        with mock.patch.object(g, "RESERVED_HOOK_KINDS", frozenset({"flag_audit"})):  # a future reserved kind
            self.assertEqual(g.category_status("flag_audit", [], [], False, STATEFUL_NONE, True), "planned")
        self.assertEqual(g.category_status("o11y_check", [], [], False, STATEFUL_NONE), "not_applicable")
        self.assertEqual(g.category_status("visual_diff", [], [], False, STATEFUL_NONE, True), "not_applicable")
        self.assertEqual(g.CATEGORY_CAPABILITIES["o11y_check"], ("tracing_sdks",))

    def test_reserved_kinds_and_visual_diff_hooks_gate(self) -> None:
        report = _report(hooks=[_hook("o", "o11y_check"), _hook("v", "visual_diff", optional=True)])
        self.assertEqual((_cat(report, "o11y_check")["status"], _cat(report, "visual_diff")["status"]),
                         ("gated", "optional_only"))


class TestFlagAuditSignal(unittest.TestCase):
    def test_profile_signals(self) -> None:
        cases = (({"feature_flags": {"detected": True}}, ("flag_audit",)), ({"feature_flags": {"detected": False}}, ()),
                 ({"feature_flags": {"detected": 1}}, ()), ({"feature_flags": [True]}, ()), ({}, ()))
        for profile, want in cases:
            with self.subTest(profile=profile):
                self.assertEqual(g.profile_signals(profile), want)
        self.assertEqual(g.SIGNAL_CATEGORIES, ("flag_audit",))

    def test_precedence_gated_waived_optional_gap_not_applicable(self) -> None:
        sig = {"signals": ("flag_audit",)}
        cases = {
            "gated": (_report(hooks=[_hook("f", "flag_audit"), _hook("o", "flag_audit", optional=True)],
                              waivers=[{"gap": "flag_audit"}], **sig), "gated", []),
            "waived": (_report(hooks=[_hook("o", "flag_audit", optional=True)], waivers=[{"gap": "flag_audit"}],
                               **sig), "waived", []),
            "optional_only": (_report(hooks=[_hook("o", "flag_audit", optional=True)], **sig), "optional_only",
                              ["adopt", "waive"]),
            "gap": (_report(**sig, **FLAG_ON), "gap", ["waive"]),
            "off": (_report(**sig), "not_applicable", []),
            "other opt-in": (_report(**sig, **O11Y_ON), "not_applicable", []),
            "no signal": (_report(**FLAG_ON), "not_applicable", []),
            "other signal": (_report(signals=("o11y_check",), **FLAG_ON), "not_applicable", []),
        }
        for label, (report, status, actions) in cases.items():
            with self.subTest(label):
                flag = _cat(report, "flag_audit")
                self.assertEqual((flag["status"], flag["actions"], flag["phase"]), (status, actions, 2))
        gap = _report(**sig, **FLAG_ON)
        self.assertEqual((gap["summary"]["gap"], gap["summary"]["planned"]), (7, 0))
        self.assertEqual(_cat(gap, "o11y_check")["status"], "not_applicable")
        off = _report(**sig)
        self.assertEqual((off["summary"]["gap"], off["summary"]["not_applicable"]), (6, 4))


class TestOptIns(unittest.TestCase):
    def test_opted_in_signal_gates_only_phase_2_categories(self) -> None:
        on = {"o11y_check": "on", "flag_audit": "on"}
        cases = (("mutation", True, {}, True), ("mutation", False, on, False), ("visual_diff", True, {}, True),
                 ("o11y_check", True, on, True), ("o11y_check", True, {"o11y_check": "off"}, False),
                 ("o11y_check", True, {"flag_audit": "on"}, False), ("o11y_check", False, on, False),
                 ("flag_audit", True, {"flag_audit": "on"}, True), ("flag_audit", True, {}, False),
                 ("flag_audit", True, {"flag_audit": "ON"}, False), ("flag_audit", False, on, False))
        for category, detected, opt_ins, want in cases:
            with self.subTest(category=category, detected=detected, opt_ins=opt_ins):
                self.assertIs(g.opted_in_signal(category, detected, opt_ins), want)

    def test_opt_ins_block_echoes_only_exact_on(self) -> None:
        self.assertEqual(_report()["opt_ins"], {"o11y_check": "off", "flag_audit": "off"})
        self.assertEqual(_report(opt_ins=None)["opt_ins"], {"o11y_check": "off", "flag_audit": "off"})
        self.assertEqual(_report(opt_ins={"o11y_check": "on", "flag_audit": "ON", "mutation": "on"})["opt_ins"],
                         {"o11y_check": "on", "flag_audit": "off"})
        self.assertEqual(_report(opt_ins={"flag_audit": "on", "o11y_check": " on"})["opt_ins"],
                         {"o11y_check": "off", "flag_audit": "on"})

    def test_off_keeps_detected_signals_not_applicable_and_required_hooks_gated(self) -> None:
        detected = {"capabilities": {"tracing_sdks": [_cap("opentelemetry-python", "python")]},
                    "signals": ("flag_audit",), "stacks": ["python"]}
        hooks = [_hook("o", "o11y_check"), _hook("f", "flag_audit")]
        for opt_ins, want in ((None, ("not_applicable", [])), ({"o11y_check": "off", "flag_audit": "off"},
                                                               ("not_applicable", []))):
            with self.subTest(opt_ins=opt_ins):
                report = _report(**detected, opt_ins=opt_ins)
                for category in ("o11y_check", "flag_audit"):
                    self.assertEqual((_cat(report, category)["status"], _cat(report, category)["actions"]), want)
                gated = _report(**detected, hooks=hooks, opt_ins=opt_ins)
                self.assertEqual([_cat(gated, c)["status"] for c in ("o11y_check", "flag_audit")], ["gated"] * 2)
        both_on = _report(**detected, opt_ins={"o11y_check": "on", "flag_audit": "on"})
        self.assertEqual([(_cat(both_on, c)["status"], _cat(both_on, c)["actions"]) for c in ("o11y_check", "flag_audit")],
                         [("gap", ["adopt", "scaffold", "waive"]), ("gap", ["scaffold", "waive"])])


class TestOptInOpportunities(unittest.TestCase):
    PROFILE: dict[str, Any] = {
        "capabilities": {"tracing_sdks": [_cap("opentelemetry-python", "python"), _cap("opentelemetry-js", "js_ts"),
                                          _cap("opentelemetry-go", "go", configured=False),
                                          _cap("opentelemetry-python", "python")],
                         "linters": [_cap("ruff", "python")]},
        "feature_flags": {"detected": True,
                          "sdks": [{"name": "openfeature", "stack": "python"}, {"name": "launchdarkly", "stack": "js_ts"},
                                   {"name": "openfeature", "stack": "js_ts"}, "bogus"],
                          "registry_formats": {"z/flags.json": "factonio", "flags.json": "flagd"}},
    }

    @staticmethod
    def _entry(category: str, title: str, setting: str, signals: list[str], command: Any) -> dict[str, Any]:
        return {"category": category, "title": title, "setting": setting, "detected": bool(signals),
                "signals": signals, "command": command}

    def test_registered_off_detected_offers_owner_commands_in_fixed_order(self) -> None:
        self.assertEqual(g.opt_in_opportunities(self.PROFILE, {"o11y_check": "off", "flag_audit": "off"}, "acme"), [
            self._entry("o11y_check", "O11y Tracing", "off", ["opentelemetry-js", "opentelemetry-python"],
                        "hermes factonio update acme --o11y-check on"),
            self._entry("flag_audit", "Feature Flags", "off",
                        ["launchdarkly", "openfeature", "flags.json (flagd)", "z/flags.json (factonio)"],
                        "hermes factonio update acme --flag-audit on"),
        ])

    def test_on_has_no_command_and_only_exact_on_counts(self) -> None:
        got = g.opt_in_opportunities(self.PROFILE, {"o11y_check": "on", "flag_audit": "ON"}, "acme")
        self.assertEqual([(e["setting"], e["command"]) for e in got],
                         [("on", None), ("off", "hermes factonio update acme --flag-audit on")])
        got = g.opt_in_opportunities({}, {"flag_audit": "on", "o11y_check": " on"}, "acme")
        self.assertEqual([(e["setting"], e["command"]) for e in got],
                         [("off", "hermes factonio update acme --o11y-check on"), ("on", None)])

    def test_unregistered_and_undetected(self) -> None:
        for profile in ({}, {"capabilities": [], "feature_flags": []},
                        {"capabilities": {"linters": [_cap("ruff", "python")]},
                         "feature_flags": {"detected": False, "sdks": None, "registry_formats": ["flags.json"]}}):
            with self.subTest(profile=profile):
                self.assertEqual(g.opt_in_opportunities(profile, {}, ""), [
                    self._entry("o11y_check", "O11y Tracing", "off", [], None),
                    self._entry("flag_audit", "Feature Flags", "off", [], None),
                ])
        flags_only = {"feature_flags": {"registry_formats": {"flags.json": "openfeature_cli"}}}
        self.assertEqual([(e["detected"], e["signals"]) for e in g.opt_in_opportunities(flags_only, {}, "")],
                         [(False, []), (True, ["flags.json (openfeature_cli)"])])


class TestWaivers(unittest.TestCase):
    def test_full_coverage(self) -> None:
        stacks = ["go", "python"]
        cases = {
            "all stacks": ([{"gap": "mutation"}], True),
            "every stack scoped": ([{"gap": "mutation", "stack": "go"}, {"gap": "mutation", "stack": "python"}], True),
            "one of two stacks": ([{"gap": "mutation", "stack": "go"}], False),
            "other gap": ([{"gap": "code_health"}], False),
            "none": ([], False),
        }
        for label, (waivers, covered) in cases.items():
            with self.subTest(label):
                self.assertEqual(g.fully_waived("mutation", waivers, stacks), covered)
        self.assertFalse(g.fully_waived("tests", [{"gap": "tests"}], stacks))
        self.assertFalse(g.fully_waived("mutation", [{"gap": "mutation", "stack": "go"}], []))
        self.assertTrue(g.fully_waived("mutation", [{"gap": "mutation", "stack": "go"}], ["go"]))

    def test_honored_waivers_are_listed_and_partial_ones_keep_the_status(self) -> None:
        waivers = [{"gap": "mutation", "reason": "slow", "stack": "go", "paths": ["gen/**"]},
                   {"gap": "code_health", "reason": "legacy"}]
        report = _report(stacks=["go", "python"], waivers=waivers)
        mutation = _cat(report, "mutation")
        self.assertEqual(mutation["status"], "gap")
        self.assertEqual(mutation["waivers"], [{"label": "mutation@go", "gap": "mutation", "stack": "go",
                                                "paths": ["gen/**"], "reason": "slow"}])
        health = _cat(report, "code_health")
        self.assertEqual((health["status"], health["actions"]), ("waived", []))
        self.assertEqual(health["waivers"], [{"label": "code_health", "gap": "code_health", "stack": None,
                                              "paths": None, "reason": "legacy"}])
        self.assertEqual(report["summary"]["waived"], 1)

    def test_unhonored_labels_are_sorted_unique(self) -> None:
        report = _report(unhonored=["mutation@go", "formal_spec", "mutation@go"])
        self.assertEqual(report["unhonored_waivers"], ["formal_spec", "mutation@go"])


class TestToolkit(unittest.TestCase):
    def test_status_and_action_tables(self) -> None:
        self.assertEqual(g.toolkit_status(True, ["x"], ["y"]), "starter")
        self.assertEqual(g.toolkit_status(False, ["x"], ["y"]), "canonical")
        self.assertEqual(g.toolkit_status(False, [], ["y"]), "non_canonical")
        self.assertEqual(g.toolkit_status(False, [], []), "missing")
        self.assertIsNone(g.toolkit_action("starter", False))
        self.assertEqual(g.toolkit_action("canonical", False), "adopt")
        self.assertIsNone(g.toolkit_action("canonical", True))
        self.assertEqual(g.toolkit_action("non_canonical", True), "migrate")
        self.assertEqual(g.toolkit_action("missing", True), "scaffold")

    def test_entries_sorted_by_stack_and_category_order(self) -> None:
        report = _report(stacks=["python", "js_ts", "go"], toolkits={"python": PY_TOOLKIT, "js_ts": JS_TOOLKIT})
        self.assertEqual([(e["stack"], e["category"]) for e in report["toolkit"]],
                         [("js_ts", "static_check"), ("js_ts", "mutation"), ("python", "static_check"),
                          ("python", "tests"), ("python", "code_health"), ("python", "property_test"),
                          ("python", "mutation")])
        tests = _tk(report, "python", "tests")
        self.assertEqual(tests, {"stack": "python", "category": "tests", "status": "missing",
                                 "canonical": ["coverage-py", "pytest"], "adopted": [], "non_canonical": [],
                                 "starter_hooks": ["tests-python"], "action": "scaffold"})
        self.assertEqual(report["summary"]["opportunities"], 7)

    def test_starter_canonical_and_non_canonical(self) -> None:
        caps = {"linters": [_cap("ruff", "python")], "typecheckers": [_cap("pyright", "python")],
                "mutation_tools": [_cap("python-mutation-check", "python"), _cap("mutmut", "python", configured=False)],
                "property_frameworks": [_cap("hypothesis", "js_ts")], "code_health_tools": [_cap("jscpd", "any")],
                "test_runners": "malformed"}
        hooks = [_hook("lint-python", "static_check"), _hook("mutation", "code_health", optional=True)]
        report = _report(stacks=["python"], toolkits={"python": PY_TOOLKIT}, capabilities=caps, hooks=hooks)
        static = _tk(report, "python", "static_check")
        self.assertEqual((static["status"], static["adopted"], static["non_canonical"], static["action"]),
                         ("starter", ["ruff"], ["pyright"], None))
        health = _tk(report, "python", "code_health")
        self.assertEqual((health["status"], health["adopted"], health["non_canonical"], health["action"]),
                         ("canonical", ["ruff"], ["jscpd"], "adopt"))
        mutation = _tk(report, "python", "mutation")
        self.assertEqual((mutation["status"], mutation["non_canonical"], mutation["action"]),
                         ("non_canonical", ["python-mutation-check"], "migrate"))
        prop = _tk(report, "python", "property_test")
        self.assertEqual((prop["status"], prop["adopted"], prop["action"]), ("missing", [], "scaffold"))
        self.assertEqual(_cat(report, "mutation")["actions"], ["adopt", "scaffold", "migrate", "waive"])

    def test_a_starter_hook_omitting_kind_is_a_custom_starter(self) -> None:
        hooks = [{"name": " tests-python ", "command": "pytest"}, _hook("lint-python", "invariant")]
        report = _report(stacks=["python"], toolkits={"python": PY_TOOLKIT}, hooks=hooks)
        self.assertEqual((_cat(report, "tests")["status"], _cat(report, "tests")["hooks"]),
                         ("gated", ["tests-python"]))
        self.assertEqual((_tk(report, "python", "tests")["status"], _tk(report, "python", "tests")["action"]),
                         ("starter", None))
        self.assertEqual((_tk(report, "python", "static_check")["status"], _cat(report, "static_check")["actions"]),
                         ("missing", ["scaffold", "waive"]))

    def test_stack_agnostic_configured_tools_count_for_every_stack(self) -> None:
        caps = {"code_health_tools": [_cap("jscpd", "any")], "linters": [_cap("oxlint", "js_ts")]}
        report = _report(stacks=["js_ts", "python"], toolkits={"python": PY_TOOLKIT, "js_ts": JS_TOOLKIT},
                         capabilities=caps)
        health = _tk(report, "python", "code_health")
        self.assertEqual((health["status"], health["adopted"], health["non_canonical"], health["action"]),
                         ("non_canonical", [], ["jscpd"], "migrate"))
        self.assertEqual(_tk(report, "python", "static_check")["non_canonical"], [])
        self.assertEqual(_tk(report, "js_ts", "static_check")["adopted"], ["oxlint"])
        self.assertEqual(_cat(report, "code_health")["actions"], ["adopt", "scaffold", "migrate", "waive"])

    def test_canonical_tool_in_a_gated_category_is_no_opportunity(self) -> None:
        caps = {"linters": [_cap("ruff", "python")]}
        report = _report(stacks=["python"], toolkits={"python": PY_TOOLKIT}, capabilities=caps,
                         hooks=[_hook("ruff-static", "static_check")])
        self.assertEqual((_tk(report, "python", "static_check")["action"],
                          _tk(report, "python", "code_health")["action"]), (None, "adopt"))
        self.assertEqual(report["summary"]["opportunities"], 4)


class TestActions(unittest.TestCase):
    def test_non_actionable_statuses_have_no_actions(self) -> None:
        for status in ("gated", "waived", "not_applicable", "planned"):
            with self.subTest(status=status):
                self.assertEqual(g.category_actions("mutation", status, optional=["o"], configured_tool=True,
                                                    toolkit=[], declared=set(), stateful_core={}), [])

    def test_waive_only_and_tests_never_waive(self) -> None:
        report = _report()
        self.assertEqual(_cat(report, "mutation")["actions"], ["waive"])
        self.assertEqual(_cat(report, "tests")["actions"], [])

    def test_adopt_from_optional_hook_or_configured_tool(self) -> None:
        optional = _report(hooks=[_hook("t", "custom", optional=True)])
        self.assertEqual(_cat(optional, "tests")["actions"], ["adopt"])
        configured = _report(capabilities={"test_runners": [_cap("pytest", "python")],
                                           "linters": [_cap("ruff", "python", configured=False)]})
        self.assertEqual(_cat(configured, "tests")["actions"], ["adopt"])
        self.assertEqual(_cat(configured, "static_check")["actions"], ["waive"])

    def test_adopt_from_a_canonical_tool_configured_under_another_capability(self) -> None:
        rust = (T("cargo-clippy", "static_check", "lint-rust"), T("cargo-clippy", "code_health", "code-health-rust"))
        for stack, toolkit, caps in (("python", PY_TOOLKIT, {"linters": [_cap("ruff", "python")]}),
                                     ("js_ts", JS_TOOLKIT + (T("oxlint", "code_health", "code-health-js"),),
                                      {"linters": [_cap("oxlint", "js_ts")]}),
                                     ("rust", rust, {"typecheckers": [_cap("cargo-clippy", "rust")]})):
            with self.subTest(stack=stack):
                report = _report(stacks=[stack], toolkits={stack: toolkit}, capabilities=caps)
                self.assertEqual(_tk(report, stack, "code_health")["action"], "adopt")
                self.assertEqual(_cat(report, "code_health")["actions"], ["adopt", "scaffold", "waive"])
        unconfigured = _report(stacks=["python"], toolkits={"python": PY_TOOLKIT},
                               capabilities={"linters": [_cap("ruff", "python", configured=False)]})
        self.assertEqual(_cat(unconfigured, "code_health")["actions"], ["scaffold", "waive"])

    def test_scaffold_needs_an_undeclared_starter_of_that_kind(self) -> None:
        tk = {"python": PY_TOOLKIT}
        undeclared = _report(stacks=["python"], toolkits=tk)
        self.assertEqual(_cat(undeclared, "tests")["actions"], ["scaffold"])
        declared = _report(stacks=["python"], toolkits=tk, hooks=[_hook("tests-python", "custom", optional=True),
                                                                   _hook("property-tests", "property_test",
                                                                         optional=True)])
        self.assertEqual(_cat(declared, "tests")["actions"], ["adopt"])
        self.assertEqual(_cat(declared, "property_test")["actions"], ["adopt", "waive"])
        wrong_kind = _report(stacks=["python"], toolkits=tk, hooks=[_hook("tests-python", "static_check",
                                                                          optional=True)])
        self.assertEqual(_cat(wrong_kind, "tests")["actions"], ["scaffold"])

    def test_formal_spec_scaffold_follows_stateful_gaps_on_starter_stacks(self) -> None:
        for stack, actions in (("go", ["scaffold", "waive"]), ("cobol", ["waive"])):
            with self.subTest(stack=stack):
                report = _report(stateful_core={"gaps": [{"path": "x", "stack": stack}]})
                self.assertEqual(_cat(report, "formal_spec")["actions"], actions)
        quint = _report(stateful_core={"gaps": [{"path": "x", "stack": "go"}]},
                        capabilities={"formal_verifiers": [_cap("quint", "any")]})
        self.assertEqual(_cat(quint, "formal_spec")["actions"], ["adopt", "scaffold", "waive"])

    def test_o11y_check_scaffold_needs_a_starter_stack_in_an_actionable_status(self) -> None:
        sdk = {"tracing_sdks": [_cap("opentelemetry-go", "go")]}
        optional = [_hook("o", "o11y_check", optional=True)]
        cases: dict[str, tuple[dict[str, Any], list[str]]] = {
            "gap on a starter stack": ({"stacks": ["go"], "capabilities": sdk, **O11Y_ON},
                                       ["adopt", "scaffold", "waive"]),
            "off on a starter stack": ({"stacks": ["go"], "capabilities": sdk}, []),
            "gap on one of several stacks": ({"stacks": ["jvm", "rust"], "capabilities": sdk, **O11Y_ON},
                                             ["adopt", "scaffold", "waive"]),
            "optional_only on a starter stack": ({"stacks": ["js_ts"], "hooks": optional}, ["adopt", "scaffold", "waive"]),
            "external signal on a starter stack": ({"stacks": ["python"], "signals": ["o11y_check"], **O11Y_ON},
                                                   ["scaffold", "waive"]),
            "external signal off": ({"stacks": ["python"], "signals": ["o11y_check"]}, []),
            "no starter stack": ({"stacks": ["jvm", "ruby"], "capabilities": sdk, **O11Y_ON}, ["adopt", "waive"]),
            "no stacks": ({"capabilities": sdk, **O11Y_ON}, ["adopt", "waive"]),
            "gated": ({"stacks": ["go"], "hooks": [_hook("o", "o11y_check")]}, []),
            "not_applicable": ({"stacks": ["go"]}, []),
        }
        for label, (kw, actions) in cases.items():
            with self.subTest(label):
                self.assertEqual(_cat(_report(**kw), "o11y_check")["actions"], actions)
        self.assertEqual(g.category_actions("o11y_check", "gap", optional=[], configured_tool=False, toolkit=[],
                                            declared=set(), stateful_core={}, stacks=("rust",)), ["scaffold", "waive"])
        self.assertEqual(g.category_actions("mutation", "gap", optional=[], configured_tool=False, toolkit=[],
                                            declared=set(), stateful_core={}, stacks=("rust",)), ["waive"])

    def test_flag_audit_scaffold_needs_a_starter_stack_and_never_adopts(self) -> None:
        optional = [_hook("f", "flag_audit", optional=True)]
        cases: dict[str, tuple[dict[str, Any], list[str]]] = {
            "signal on a starter stack": ({"stacks": ["python"], "signals": ["flag_audit"]}, ["scaffold", "waive"]),
            "signal on one of several stacks": ({"stacks": ["jvm", "go"], "signals": ["flag_audit"]},
                                                ["scaffold", "waive"]),
            "optional_only on a starter stack": ({"stacks": ["rust"], "hooks": optional}, ["adopt", "scaffold", "waive"]),
            "signal without a starter stack": ({"stacks": ["ruby"], "signals": ["flag_audit"]}, ["waive"]),
            "signal without stacks": ({"signals": ["flag_audit"]}, ["waive"]),
            "gated": ({"stacks": ["js_ts"], "hooks": [_hook("f", "flag_audit")]}, []),
            "not_applicable": ({"stacks": ["js_ts"]}, []),
        }
        for label, (kw, actions) in cases.items():
            with self.subTest(label):
                self.assertEqual(_cat(_report(**kw, opt_ins={"flag_audit": "on"}), "flag_audit")["actions"], actions)
                if "signals" in kw:
                    off = _cat(_report(**kw, opt_ins={"flag_audit": "off"}), "flag_audit")
                    self.assertEqual((off["status"], off["actions"]), ("not_applicable", []))
        for stack in ("python", "js_ts", "go", "rust"):
            self.assertEqual(g.category_actions("flag_audit", "gap", optional=[], configured_tool=False, toolkit=[],
                                                declared=set(), stateful_core={}, stacks=(stack,)),
                             ["scaffold", "waive"])


class TestReportShape(unittest.TestCase):
    def test_top_level_keys_and_summary(self) -> None:
        report = _report(stacks=["python", "go"], storage_advisories=("go_cache_opt_in",), harness_present=False,
                         manifest_schema_version=None, hooks=[_hook("lint", "static_check"),
                                                              _hook("cov", "custom", optional=True)])
        self.assertEqual(list(report), ["schema_version", "severity", "blocking", "harness_present",
                                        "manifest_schema_version", "stacks", "summary", "categories", "toolkit",
                                        "storage_advisories", "unhonored_waivers", "opt_ins"])
        self.assertEqual((report["schema_version"], report["severity"], report["blocking"], report["harness_present"],
                          report["manifest_schema_version"], report["stacks"], report["storage_advisories"]),
                         (1, "advisory", False, False, None, ["go", "python"], ["go_cache_opt_in"]))
        self.assertEqual(report["summary"], {"gated": 1, "optional_only": 1, "waived": 0, "gap": 4,
                                             "not_applicable": 4, "planned": 0, "opportunities": 0})
        self.assertEqual(list(_cat(report, "tests")), ["category", "phase", "status", "hooks", "optional_hooks",
                                                       "waivers", "actions"])
        self.assertEqual(_report(manifest_schema_version=3)["manifest_schema_version"], 3)

    def test_deterministic(self) -> None:
        kw = {"stacks": ["python"], "toolkits": {"python": PY_TOOLKIT},
              "capabilities": {"linters": [_cap("ruff", "python")]}}
        self.assertEqual(_report(**kw), _report(**kw))


if __name__ == "__main__":
    unittest.main()
