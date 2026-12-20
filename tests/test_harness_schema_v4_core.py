"""Pure in-memory schema-v4 unit tests: the `foundation/vocabulary.py` v4 single sources and the `harness/schema.py`
v4 rules (`toolkit` / `gap_waivers`, reserved hook kinds, `migrate_manifest`).

The `mutation-core` hook reruns these once per injected mutant (via `tests/test_mutation_hardening_core.py` and
`tests/test_mutation_hardening.py`), so this module stays zero-I/O: stdlib `unittest` + pure `factonio` modules only.
The git / CLI / approval integration tests live in `tests/test_harness_schema_v4.py`.
"""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from factonio.harness import schema as hs

PHASES = {k: ["true"] for k in hs.PHASE_KEYS}
SARIF_REPORT: dict[str, Any] = {"parser": "sarif", "path": "reports/lint.sarif"}
V2_RETIRED = ("harness.json schema_version 2 is retired (schema_version must be 3, 4 or 5): "
              "run `hermes factonio harness migrate <repo>`")


def _v2(**kw: Any) -> dict[str, Any]:
    return {"schema_version": 2, "phases": copy.deepcopy(PHASES), "feature_map": [{"id": "a", "paths": ["x"]}], **kw}


def _v3(**kw: Any) -> dict[str, Any]:
    return {**_v2(), "schema_version": 3, **kw}


def _v4(**kw: Any) -> dict[str, Any]:
    return {**_v2(), "schema_version": 4, "stack": ["python"], **kw}


def _report_hook(name: str = "lint", kind: str = "static_check") -> dict[str, Any]:
    return {"name": name, "kind": kind, "command": "make lint", "report": dict(SARIF_REPORT)}


TOOLKIT: dict[str, Any] = {"python": {"adopted": ["mypy", "ruff"], "recommended": ["hypothesis"]}}
WAIVERS: list[dict[str, Any]] = [
    {"gap": "mutation", "reason": "no mutation tool for the Cython core yet", "stack": "python", "paths": ["src/core/**"]},
    {"gap": "formal_spec", "reason": "no stateful core"},
]


class TestVocabularyV4(unittest.TestCase):
    """The schema-v4 vocabulary single sources (mutation-hardening target of `foundation/vocabulary.py`)."""

    def test_vocabulary_single_sources(self) -> None:
        from factonio.foundation import vocabulary as voc

        self.assertEqual(voc.HOOK_KINDS, ("static_check", "architecture", "code_health", "property_test", "mutation",
                                          "formal_spec", "visual_diff", "o11y_check", "flag_audit", "custom"))
        self.assertEqual(voc.V4_ONLY_HOOK_KINDS, {"o11y_check", "flag_audit"})
        self.assertEqual(voc.RESERVED_HOOK_KINDS, frozenset())
        self.assertEqual(voc.GAP_IDS, voc.HOOK_KINDS[:-1])
        self.assertEqual(voc.V3_PLUS_SCHEMA_VERSIONS, (3, 4, 5))
        for manifest, want in (({"schema_version": 3}, True), ({"schema_version": 4}, True),
                               ({"schema_version": 5}, True), ({"schema_version": 2}, False),
                               ({"schema_version": 6}, False),
                               ({"schema_version": True}, False), ({"schema_version": 3.0}, False),
                               ({"schema_version": "4"}, False), ({}, False), (None, False), ([3], False)):
            with self.subTest(manifest=manifest):
                self.assertIs(voc.is_v3_plus_manifest(manifest), want)
        self.assertEqual((hs.V4_ONLY_MANIFEST_KEYS, hs.V4_MANIFEST_KEYS - hs.V3_MANIFEST_KEYS),
                         ({"toolkit", "gap_waivers"}, {"toolkit", "gap_waivers"}))


class TestSchemaV4(unittest.TestCase):
    """Pure schema v4: the `V4_MANIFEST_KEYS` allowlist, `toolkit` / `gap_waivers` rules, the reserved hook kinds and
    `migrate_manifest` (mutation-hardening target of `harness/schema.py`)."""

    def test_live_v2_is_retired_but_valid_as_migration_input(self) -> None:
        v2 = _v2(setup_command=["make"])
        self.assertEqual(hs.validate_manifest(v2), [V2_RETIRED])
        self.assertEqual(hs.validate_manifest(v2, allow_legacy_v2=True), [])
        self.assertEqual(hs.validate_manifest({**v2, "runtime": {"runner": "host"}}, allow_legacy_v2=True),
                         [f"harness.json `runtime` requires schema_version 3 ({hs.MIGRATE_HINT})"])
        self.assertEqual(hs.migrate_manifest(v2), {**_v2(), "schema_version": 4,
                                                   "setup_steps": [{"cwd": ".", "argv": ["make"]}],
                                                   "runtime": {"runner": "host"}})

    def test_v4_allowlist_and_v3_refusal_of_v4_keys(self) -> None:
        self.assertEqual(hs.validate_manifest(_v4(toolkit=TOOLKIT, gap_waivers=WAIVERS)), [])
        self.assertEqual(hs.validate_manifest(_v4()), [])
        self.assertEqual(hs.version_key_errors(_v4(targets=[], extra=1)), [
            "harness.json has unknown top-level key(s) ['extra', 'targets'] for schema_version 4"])
        self.assertEqual(hs.version_key_errors(_v4(setup_command=["x"])), [
            "harness.json `setup_command` is not allowed in schema_version 4; declare `setup_steps`"])
        v3 = _v3(stack=["python"], toolkit=TOOLKIT, gap_waivers=WAIVERS)
        self.assertEqual(hs.validate_manifest(v3), [
            f"harness.json `{key}` requires schema_version 4 (run `hermes factonio harness migrate <repo>`)"
            for key in ("gap_waivers", "toolkit")])
        self.assertEqual(hs.version_key_errors(_v2(toolkit=TOOLKIT)), [
            "harness.json `toolkit` requires schema_version 4 (run `hermes factonio harness migrate <repo>`)"])

    def test_toolkit_rules_fail_closed(self) -> None:
        ok = hs.validate_toolkit(TOOLKIT, ["python"])
        self.assertEqual(ok, TOOLKIT)
        self.assertEqual(hs.validate_toolkit({"python": {"recommended": ["a"]}, "js_ts": {"adopted": ["tsc"]}},
                                             ["python", "js_ts"])["js_ts"], {"adopted": ["tsc"]})
        bad: list[Any] = [
            None, [], {}, "python", {"node": {"adopted": ["x"]}}, {"python": None}, {"python": {}},
            {"python": {"adopted": ["x"], "extra": ["y"]}}, {"python": {"adopted": []}},
            {"python": {"adopted": ["ruff", "mypy"]}}, {"python": {"adopted": ["mypy", "mypy"]}},
            {"python": {"adopted": ["Ruff"]}}, {"python": {"adopted": ["-x"]}}, {"python": {"adopted": ["a" * 65]}},
            {"python": {"adopted": ["ruff\n"]}}, {"python": {"adopted": [1]}}, {"python": {"adopted": "ruff"}},
            {"python": {"adopted": ["mypy", "ruff"], "recommended": ["ruff"]}}, {1: {"adopted": ["x"]}},
        ]
        for value in bad:
            with self.subTest(value=value):
                errors = hs.validate_manifest(_v4(toolkit=value))
                self.assertEqual(len(errors), 1, errors)
                self.assertTrue(errors[0].startswith("harness.json toolkit"), errors)
        self.assertEqual(hs.validate_toolkit({"python": {"adopted": ["a" * 64, "z.9_-"]}}, ["python"])["python"],
                         {"adopted": ["a" * 64, "z.9_-"]})

    def test_gap_waiver_rules_fail_closed(self) -> None:
        self.assertEqual(hs.validate_gap_waivers(WAIVERS, ["python"]), WAIVERS)
        many = [{"gap": gap, "reason": "r"} for gap in hs.GAP_IDS]
        self.assertEqual(hs.validate_gap_waivers(many, []), many)
        stacks = [f"s{i}" for i in range(8)]
        full = [{"gap": gap, "reason": "r", "stack": s} for gap in hs.GAP_IDS[:8] for s in stacks]
        self.assertEqual(len(hs.validate_gap_waivers(full, stacks)), hs.MAX_GAP_WAIVERS)
        with self.assertRaisesRegex(ValueError, "gap_waivers must be a list of 1 to 64"):
            hs.validate_gap_waivers([*full, {"gap": "o11y_check", "reason": "r"}], stacks)
        long_paths = [f"p{i}/**" for i in range(32)]
        self.assertEqual(hs.validate_gap_waivers([{"gap": "mutation", "reason": "r" * 500, "paths": long_paths}],
                                                 [])[0]["paths"], long_paths)
        waiver = {"gap": "mutation", "reason": "why"}
        bad: list[Any] = [
            None, {}, [], [waiver] * 2, "x", [None], [{"gap": "mutation"}], [{"reason": "why"}],
            [{**waiver, "extra": 1}], [{**waiver, "gap": "custom"}], [{**waiver, "gap": "invariant"}],
            [{**waiver, "gap": 1}], [{**waiver, "reason": ""}], [{**waiver, "reason": " why"}],
            [{**waiver, "reason": "why "}], [{**waiver, "reason": "a\nb"}], [{**waiver, "reason": "a\u200bb"}],
            [{**waiver, "reason": "a\x00b"}], [{**waiver, "reason": "r" * 501}], [{**waiver, "reason": 5}],
            [{**waiver, "reason": "\ud800"}], [{**waiver, "stack": "node"}], [{**waiver, "stack": None}],
            [{**waiver, "paths": []}], [{**waiver, "paths": None}], [{**waiver, "paths": "src/**"}],
            [{**waiver, "paths": ["a", "a"]}], [{**waiver, "paths": [" a"]}], [{**waiver, "paths": ["/a"]}],
            [{**waiver, "paths": ["a/../b"]}], [{**waiver, "paths": [".git/x"]}], [{**waiver, "paths": [".factonio"]}],
            [{**waiver, "paths": [f"p{i}" for i in range(33)]}], [{**waiver, "paths": ["*a" * 9]}],
            [waiver, {**waiver, "stack": "python"}], [{**waiver, "stack": "python"}, waiver],
            [{**waiver, "stack": "python"}, {**waiver, "stack": "python", "reason": "other"}],
            [{"gap": "mutation", "reason": "r"}] + [{"gap": g, "reason": "r", "stack": "python"}
                                                   for g in hs.GAP_IDS if g != "mutation"] * 8,
        ]
        for value in bad:
            with self.subTest(value=value):
                errors = hs.validate_manifest(_v4(gap_waivers=value))
                self.assertEqual(len(errors), 1, errors)
                self.assertTrue(errors[0].startswith("harness.json gap_waivers"), errors)
                self.assertNotIn("why", errors[0].replace("whitespace", ""))

    def test_gap_waiver_label(self) -> None:
        self.assertEqual(hs.gap_waiver_label({"gap": "formal_spec"}), "formal_spec")
        self.assertEqual(hs.gap_waiver_label({"gap": "formal_spec", "stack": None}), "formal_spec")
        self.assertEqual(hs.gap_waiver_label({"gap": "mutation", "stack": "go", "paths": ["a"]}), "mutation@go")

    def test_reserved_hook_kinds_require_schema_v4(self) -> None:
        hooks = [{"name": "o", "kind": "o11y_check", "command": "true"},
                 {"name": "s", "kind": "static_check", "command": "true"},
                 {"name": "f", "kind": "flag_audit", "command": "true", "optional": True}]
        self.assertEqual(hs.validate_manifest(_v4(hooks=hooks)), [])
        self.assertEqual([h["kind"] for h in hs.validate_hooks(hooks)], ["o11y_check", "static_check", "flag_audit"])
        want = ["hooks[0].kind 'o11y_check' requires a schema_version 4 harness.json",
                "hooks[2].kind 'flag_audit' requires a schema_version 4 harness.json"]
        for manifest in (_v3(hooks=hooks), _v2(hooks=hooks)):
            with self.subTest(version=manifest["schema_version"]):
                self.assertEqual(hs.validate_manifest(manifest, allow_legacy_v2=True), [f"harness.json {w}" for w in want])
        self.assertEqual(hs.hook_report_version_errors(None, hooks), want)
        self.assertEqual(hs.hook_report_version_errors({"schema_version": 4}, hooks), [])
        for key, value in (("covers", ["a"]), ("max_crap", 5), ("manifest_path", "m.json"), ("baseline_paths", ["a"]),
                           ("report", SARIF_REPORT)):
            with self.subTest(key=key):
                errors = hs.validate_manifest(_v4(hooks=[{**hooks[0], key: value}]))
                self.assertEqual(len(errors), 1, errors)
                self.assertTrue(errors[0].startswith("harness.json hooks invalid: hooks[0]"), errors)
        with self.assertRaises(ValueError) as ctx:
            hs.validate_hooks([{"name": "x", "kind": "nope", "command": "true"}])
        self.assertIn("static_check, architecture, code_health, property_test, mutation, formal_spec, visual_diff, "
                      "o11y_check, flag_audit, custom; got 'nope'", str(ctx.exception))

    def test_every_hook_kind_round_trips_through_verify_md(self) -> None:
        from factonio.harness import markdown as hm

        kinds = ["static_check", "architecture", "code_health", "property_test", "mutation", "formal_spec",
                 "visual_diff", "o11y_check", "flag_audit", "custom"]
        self.assertEqual(list(hs.HOOK_KINDS), kinds)
        hooks = [{"name": f"h{i}", "kind": kind, "command": "true", "optional": i % 2 == 1}
                 for i, kind in enumerate(kinds)]
        self.assertEqual(hm.parse_md_hooks(hm.split_sections(hm.render_verify_md({"hooks": hooks}))["Hooks"]), hooks)
        self.assertEqual(hm.parse_md_hooks("- **chk** (`o11y_check`, required): `true`"),
                         [{"name": "chk", "kind": "o11y_check", "command": "true", "optional": False}])

    def test_stack_keeping_carried_packs_restores_only_referenced_packs(self) -> None:
        keep = hs.stack_keeping_carried_packs
        prior = ["rust", "go", "node", "go", "python", "github-actions"]
        carried = {"toolkit": {"go": {"adopted": ["go-vet"]}, "python": {"adopted": ["ruff"]}},
                   "gap_waivers": [{"gap": "mutation", "reason": "r", "stack": "js_ts"}, {"gap": "formal_spec",
                                                                                     "reason": "r"}]}
        self.assertEqual(keep(["python", "github-actions"], prior, carried),
                         ["python", "github-actions", "go", "node"])
        self.assertEqual(keep(["python"], prior, {"toolkit": {"go": {"adopted": ["x"]}}}), ["python", "go"])
        self.assertEqual(keep(["python"], prior, {"gap_waivers": [{"gap": "mutation", "reason": "r", "stack": "rust"},
                                                                 {"gap": "property_test", "reason": "r"}]}), ["python", "rust"])
        self.assertEqual(keep(["go", "python"], prior, carried), ["go", "python", "node"])
        self.assertEqual(keep(["python"], prior, {}), ["python"])
        self.assertEqual(keep(["python"], "go", carried), ["python"])
        generic = {"toolkit": {"generic": {"adopted": ["x"]}}}
        self.assertEqual(keep(["python", "github-actions"], ["github-actions", "github-actions"], generic),
                         ["github-actions"])
        self.assertEqual(keep(["python"], ["github-actions"], {"gap_waivers": [{"gap": "mutation", "reason": "r",
                                                                              "stack": "generic"}]}), ["github-actions"])
        self.assertEqual(keep(["github-actions"], ["make"], generic), ["github-actions"])
        self.assertEqual(keep(["python"], ["python", "github-actions"], generic), ["python", "github-actions"])
        for prior_stack in ([], None, ["make", "make"]):
            with self.subTest(prior_stack=prior_stack):
                want = list(dict.fromkeys(prior_stack or []))
                self.assertEqual(keep(["python"], prior_stack, generic), want)
                self.assertEqual(keep(["python"], prior_stack, {"gap_waivers": [
                    {"gap": "mutation", "reason": "r", "stack": "generic"}]}), want)
        for malformed in (123, "python", "", {"make": 1}, ["make", 1], [None]):
            with self.subTest(malformed=malformed):
                self.assertEqual(hs.token_stack_ids(keep(["python"], malformed, generic)), ["python"])

    def test_stack_keeping_carried_packs_never_raises_on_malformed_carried_fields(self) -> None:
        prior = ["python", "go"]
        for carried in ({"toolkit": 123}, {"toolkit": [["x"]]}, {"toolkit": "go"}, {"toolkit": {1: {}, ("go",): {}}},
                        {"gap_waivers": [123]}, {"gap_waivers": [None]}, {"gap_waivers": {"stack": "go"}},
                        {"gap_waivers": [{"gap": "mutation", "reason": "ok", "stack": ["go"]}]},
                        {"gap_waivers": [["stack"]]}, {"toolkit": None, "gap_waivers": None}):
            with self.subTest(carried=carried):
                self.assertEqual(hs.stack_keeping_carried_packs(["python"], prior, carried), ["python"])
        self.assertEqual(hs.stack_keeping_carried_packs(["python"], prior, {"toolkit": {1: {}, "go": []},
                                                                            "gap_waivers": [None]}), ["python", "go"])

    def test_migrate_manifest_keeps_everything_and_is_idempotent(self) -> None:
        v3 = _v3(stack=["python"], watched_files=["a"], runtime={"runner": "host"}, hooks=[_report_hook()],
                 sensitivity_probes=[{"name": "p", "command": "a", "negative_command": "b"}])
        out = hs.migrate_manifest(v3)
        self.assertEqual(list(out.items()), list({**v3, "schema_version": 4}.items()))
        self.assertEqual(hs.migrate_manifest(out), out)
        v4 = _v4(toolkit=TOOLKIT, gap_waivers=WAIVERS)
        self.assertEqual(hs.migrate_manifest(v4), v4)
        v2 = _v2(setup_command=["make"], setup_timeout=5)
        out = hs.migrate_manifest(v2)
        self.assertEqual(list(out), ["schema_version", "phases", "feature_map", "setup_steps", "setup_timeout",
                                     "runtime"])
        self.assertEqual((out["schema_version"], out["runtime"]), (4, {"runner": "host"}))
        for bad in ({**_v2(), "schema_version": 1}, _v3(setup_command=["x"]), _v3(toolkit=TOOLKIT), _v4(toolkit={}),
                    _v2(toolkit=TOOLKIT), {**_v2(), "schema_version": 6}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "cannot migrate"):
                hs.migrate_manifest(bad)


if __name__ == "__main__":
    unittest.main()
