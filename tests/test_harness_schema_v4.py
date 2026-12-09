"""Harness schema v4: `toolkit` / `gap_waivers` validation, reserved hook kinds, the v3+ predicate and v2/v3 -> v4
migration."""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path
from typing import Any

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _harnessed_repo, approve_test_repo, harness_cli

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness import approval as ha
from factonio.harness import runtime as hr
from factonio.harness import schema as hs

PHASES = {k: ["true"] for k in hs.PHASE_KEYS}
SARIF_REPORT: dict[str, Any] = {"parser": "sarif", "path": "reports/lint.sarif"}


def _v2(**kw: Any) -> dict[str, Any]:
    return {"schema_version": 2, "phases": copy.deepcopy(PHASES), "feature_map": [{"id": "a", "paths": ["x"]}], **kw}


def _v3(**kw: Any) -> dict[str, Any]:
    return {**_v2(), "schema_version": 3, **kw}


def _manifest_path(repo: Path) -> Path:
    return repo / ".factonio" / "harness.json"


def _load(repo: Path) -> dict[str, Any]:
    return json.loads(_manifest_path(repo).read_text(encoding="utf-8"))


def _save(repo: Path, data: dict[str, Any]) -> None:
    _manifest_path(repo).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _report_hook(name: str = "lint", kind: str = "static_check") -> dict[str, Any]:
    return {"name": name, "kind": kind, "command": "make lint", "report": dict(SARIF_REPORT)}



def _v4(**kw: Any) -> dict[str, Any]:
    return {**_v2(), "schema_version": 4, "stack": ["python"], **kw}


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
        self.assertEqual(voc.RESERVED_HOOK_KINDS, {"o11y_check", "flag_audit"})
        self.assertEqual(voc.GAP_IDS, voc.HOOK_KINDS[:-1])
        self.assertEqual(voc.V3_PLUS_SCHEMA_VERSIONS, (3, 4))
        for manifest, want in (({"schema_version": 3}, True), ({"schema_version": 4}, True),
                               ({"schema_version": 2}, False), ({"schema_version": 5}, False),
                               ({"schema_version": True}, False), ({"schema_version": 3.0}, False),
                               ({"schema_version": "4"}, False), ({}, False), (None, False), ([3], False)):
            with self.subTest(manifest=manifest):
                self.assertIs(voc.is_v3_plus_manifest(manifest), want)
        self.assertEqual((hs.V4_ONLY_MANIFEST_KEYS, hs.V4_MANIFEST_KEYS - hs.V3_MANIFEST_KEYS),
                         ({"toolkit", "gap_waivers"}, {"toolkit", "gap_waivers"}))


class TestSchemaV4(unittest.TestCase):
    """Pure schema v4: the `V4_MANIFEST_KEYS` allowlist, `toolkit` / `gap_waivers` rules, the reserved hook kinds and
    `migrate_manifest` (mutation-hardening target of `harness/schema.py`)."""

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
                self.assertEqual(hs.validate_manifest(manifest), [f"harness.json {w}" for w in want])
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
        self.assertEqual(keep(["python"], ["github-actions"], {"toolkit": {"generic": {"adopted": ["x"]}}}),
                         ["python", "github-actions"])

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
                    _v2(toolkit=TOOLKIT), {**_v2(), "schema_version": 5}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "cannot migrate"):
                hs.migrate_manifest(bad)


class TestSchemaV4Harness(unittest.TestCase):
    """Schema v4 end to end: reserved kinds run as command hooks, `init` writes v4 and `--force` keeps v4 fields."""

    def test_reserved_kinds_run_as_command_hooks_only_in_a_v4_harness(self) -> None:
        from factonio.harness import check_harness

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            data = _load(repo)
            self.assertEqual(data["schema_version"], 4)
            hooks = [*data["hooks"], {"name": "obs", "kind": "o11y_check", "command": "true"},
                     {"name": "flags", "kind": "flag_audit", "command": "false", "optional": True}]
            _save(repo, {**data, "hooks": hooks})
            _commit_all(repo, "reserved kinds")
            approve_test_repo(repo)
            res = check_harness(str(repo), run_hooks=True)
            self.assertTrue(res["ok"], res["errors"])
            by_name = {h["name"]: h for h in res["hook_results"]["results"]}
            self.assertEqual((by_name["obs"]["ok"], by_name["flags"]["ok"]), (True, False))
            _save(repo, {**data, "schema_version": 3, "hooks": hooks})
            res = check_harness(str(repo))
            self.assertFalse(res["ok"])
            self.assertIn("harness.json hooks[2].kind 'o11y_check' requires a schema_version 4 harness.json",
                          res["errors"])

    def test_init_writes_v4_and_force_keeps_toolkit_and_gap_waivers_verbatim(self) -> None:
        from factonio.harness import bootstrap_verify_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            md = (repo / ".factonio" / "verify.md").read_text(encoding="utf-8")
            self.assertIn("- Schema: `.factonio/harness.json` (schema_version 4)\n", md)
            data = _load(repo)
            self.assertEqual((data["schema_version"], data["stack"][0]), (4, "python"))
            _save(repo, {**data, "toolkit": TOOLKIT, "gap_waivers": WAIVERS})
            _commit_all(repo, "v4 fields")
            res = bootstrap_verify_harness(str(repo), force=True)
            self.assertTrue(res["written"], res)
            after = _load(repo)
            self.assertEqual((after["toolkit"], after["gap_waivers"]), (TOOLKIT, WAIVERS))
            self.assertEqual(json.dumps(after["gap_waivers"]), json.dumps(WAIVERS))
            self.assertEqual(check_harness(str(repo))["errors"], [])
            _save(repo, {**data, "toolkit": {"python": {"adopted": ["b", "a"]}}})
            with self.assertRaisesRegex(ValueError, "Refusing to regenerate over invalid setup fields: harness.json "
                                                    "toolkit"):
                bootstrap_verify_harness(str(repo), force=True)

    def test_force_keeps_declared_stack_packs_its_v4_fields_reference(self) -> None:
        from factonio.harness import bootstrap_verify_harness, check_harness

        toolkit = {"go": {"adopted": ["go-vet"]}, "js_ts": {"recommended": ["tsc"]}, "python": {"adopted": ["ruff"]}}
        waivers = [{"gap": "mutation", "reason": "no mutation tool", "stack": "go"},
                   {"gap": "property_test", "reason": "no fuzzing yet", "stack": "js_ts"}]
        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            data = _load(repo)
            detected = data["stack"]
            self.assertNotIn("go", detected)
            _save(repo, {**data, "stack": [*detected, "go", "rust", "node"], "toolkit": toolkit, "gap_waivers": waivers})
            _commit_all(repo, "explicit packs")
            self.assertEqual(check_harness(str(repo))["errors"], [])
            dry = bootstrap_verify_harness(str(repo), force=True, dry_run=True)
            self.assertEqual(dry["manifest"]["stack"], [*detected, "go", "node"])
            self.assertEqual(json.loads(dry["harness_json_content"])["stack"], [*detected, "go", "node"])
            res = bootstrap_verify_harness(str(repo), force=True)
            self.assertTrue(res["written"], res)
            after = _load(repo)
            self.assertEqual((after["stack"], after["toolkit"], after["gap_waivers"]),
                             ([*detected, "go", "node"], toolkit, waivers))
            self.assertEqual(check_harness(str(repo))["errors"], [])

    def test_force_refuses_an_invalid_assembled_manifest_without_writing(self) -> None:
        from factonio.harness import bootstrap_verify_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            data = _load(repo)
            _save(repo, {**data, "stack": ["github-actions"], "toolkit": {"generic": {"adopted": ["make"]}}})
            _commit_all(repo, "generic pack")
            self.assertEqual(check_harness(str(repo))["errors"], [])
            files = {p: p.read_bytes() for p in (repo / ".factonio").iterdir()}
            for dry_run in (True, False):
                with self.subTest(dry_run=dry_run), self.assertRaisesRegex(
                        ValueError, r"^Refusing to write an invalid harness.json: harness.json toolkit\['generic'\] "
                                    r"is not an effective Stack Pack id"):
                    bootstrap_verify_harness(str(repo), force=True, dry_run=dry_run)
                self.assertEqual({p: p.read_bytes() for p in (repo / ".factonio").iterdir()}, files)


class TestV3AndV4BehaveIdentically(unittest.TestCase):
    """Every "has v3 features" site goes through `is_v3_plus_manifest`, so a v4 manifest keeps every v3 gate."""

    def _twins(self) -> tuple[dict[str, Any], dict[str, Any]]:
        v3 = _v3(stack=["python"], runtime={"runner": "mise", "config_file": "mise.toml", "tools": ["python@3.12"]},
                 setup_steps=[{"cwd": ".", "argv": ["uv", "sync"]}], cache_env={"UV_CACHE_DIR": "{cache_dir}/uv"},
                 dep_cache={}, hooks=[_report_hook()])
        return v3, {**v3, "schema_version": 4}

    def test_every_predicate_site_agrees(self) -> None:
        from factonio.harness.loosening import canonical_dep_cache
        from factonio.orchestrator.contracts import contract_runtime_lines

        v3, v4 = self._twins()
        self.assertEqual((hs.validate_manifest(v3), hs.validate_manifest(v4)), ([], []))
        md = "## Doctor\n\n```bash\ntrue\n```\n"
        self.assertEqual(ha.compute_harness_command_digest(v3, md), ha.compute_harness_command_digest(v4, md))
        self.assertTrue(ha.declares_v3_execution(v4))
        self.assertIn("runtime", ha.compute_harness_command_digest(v4)[1])
        self.assertEqual(canonical_dep_cache(v3), canonical_dep_cache(v4))
        self.assertIsNotNone(canonical_dep_cache(v4))
        self.assertEqual(contract_runtime_lines(v3), contract_runtime_lines(v4))
        self.assertTrue(contract_runtime_lines(v4))
        self.assertEqual(hr.effective_stack_metadata(v3), hr.effective_stack_metadata(v4))
        self.assertTrue(hr.effective_stack_metadata(v4)["cache_env"])
        self.assertEqual(hr.effective_pack_dep_trees(v3), hr.effective_pack_dep_trees(v4))
        self.assertEqual((hs.hook_report_version_errors(v3, v3["hooks"]), hs.hook_report_version_errors(v4, v4["hooks"])),
                         ([], []))
        self.assertEqual(hs.version_key_errors(v3), hs.version_key_errors(v4))
        v2 = {**v3, "schema_version": 2}
        self.assertNotEqual(hs.hook_report_version_errors(v2, v2["hooks"]), [])
        self.assertEqual(contract_runtime_lines(v2), [])


class TestMigrateToV4(unittest.TestCase):
    """`migrate_manifest` and `harness migrate` upgrade v2 and v3 to v4, keeping every key verbatim and in order."""

    def _v3_repo(self, home: Path) -> Path:
        repo = _harnessed_repo(home)
        _save(repo, {**_load(repo), "schema_version": 3})
        md = repo / ".factonio" / "verify.md"
        md.write_text(md.read_text(encoding="utf-8").replace("(schema_version 4)", "(schema_version 3)"),
                      encoding="utf-8")
        _commit_all(repo, "v3 harness")
        approve_test_repo(repo)
        return repo

    def test_v3_migration_keeps_the_approval_and_reports_no_loosening(self) -> None:
        from factonio import trail
        from factonio.harness import check_harness, detect_harness_gate_loosening, migrate_harness

        with isolated_hermes_home() as home:
            repo = self._v3_repo(home)
            base, before = _git(repo, "rev-parse", "HEAD"), _load(repo)
            code, out, _ = harness_cli()("harness", "migrate", str(repo), "--dry-run", "--json")
            dry = json.loads(out)
            self.assertEqual(code, 0)
            self.assertEqual({k: dry[k] for k in ("from_schema_version", "schema_version", "already_current",
                                                  "changed", "written", "converted_setup_command",
                                                  "approval_reminder")},
                             {"from_schema_version": 3, "schema_version": 4, "already_current": False,
                              "changed": True, "written": False, "converted_setup_command": False,
                              "approval_reminder": None})
            self.assertEqual(dry["hooks"], ["arch", "props"])
            self.assertEqual(list(dry["manifest"].items()), list({**before, "schema_version": 4}.items()))
            code, out, _ = harness_cli()("harness", "migrate", str(repo), "--dry-run")
            self.assertEqual((code, out.splitlines()[0]),
                             (0, "WOULD MIGRATE: svc harness schema_version 3 -> 4"))
            self.assertEqual(_load(repo), before)
            res = migrate_harness(str(repo), workstream="ws-v4")
            self.assertTrue(res["written"])
            self.assertEqual(_load(repo), {**before, "schema_version": 4})
            self.assertIn("(schema_version 4)", (repo / ".factonio" / "verify.md").read_text(encoding="utf-8"))
            row = [r for r in trail.query_decisions(limit=50) if r["decision"] == "harness_migrate"][0]
            self.assertEqual((row["evidence"]["from_schema_version"], row["evidence"]["schema_version"]), (3, 4))
            self.assertIn("from schema_version 3 to 4", row["why"])
            self.assertEqual(detect_harness_gate_loosening(repo, base)["findings"], [])
            res = check_harness(str(repo), run_hooks=True)
            self.assertTrue(res["ok"], res["errors"])
            code, out, _ = harness_cli()("harness", "migrate", str(repo))
            self.assertEqual((code, out.strip()), (0, "OK: svc harness is already schema_version 4 "
                                                       "(nothing written)"))

    def test_v1_or_invalid_manifest_writes_nothing_and_exits_1(self) -> None:
        with isolated_hermes_home() as home:
            repo = self._v3_repo(home)
            for bad in ({**_load(repo), "schema_version": 1}, {**_load(repo), "toolkit": TOOLKIT}):
                with self.subTest(version=bad["schema_version"]):
                    _save(repo, bad)
                    before = _manifest_path(repo).read_bytes()
                    code, out, _ = harness_cli()("harness", "migrate", str(repo), "--json")
                    self.assertEqual(code, 1)
                    self.assertIn("cannot migrate an invalid harness.json", json.loads(out)["error"])
                    self.assertEqual(_manifest_path(repo).read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
