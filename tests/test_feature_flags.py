"""Feature flags: the pure `harness/flags.py` core, its read-only `detect.py` shell (`profile.feature_flags`), the
signal-gated `flag_audit` `gap_report` status and the `harness flag-starter` kit end to end."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from typing import Any

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _harnessed_repo, _make_repo, _write, harness_cli

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness import flags as ff

REGISTRY = '{"schema_version": 1, "flags": []}\n'
OPENFEATURE = json.dumps({"$schema": "https://raw.githubusercontent.com/open-feature/cli/main/schema/v0/flag-manifest.json",
                          "flags": {"new-ui": {"flagType": "boolean", "defaultValue": False, "description": "x"},
                                    "theme": {"flagType": "object", "defaultValue": None}}})
FLAGD = json.dumps({"$schema": "https://flagd.dev/schema/v0/flags.json", "$evaluators": {}, "metadata": {},
                    "flags": {"new-ui": {"state": "ENABLED", "variants": {"on": True, "off": False},
                                         "defaultVariant": "off", "targeting": {}}}})
VENDORS = {"openfeature", "launchdarkly", "unleash", "flagsmith", "growthbook"}


def _sdks(manifests: dict[str, Any], stacks: list[str]) -> list[tuple[str, str]]:
    return [(s["stack"], s["name"]) for s in ff.detect_feature_flags(manifests, stacks, {})["sdks"]]


class TestSdkTable(unittest.TestCase):
    def test_top4_vendors_only(self) -> None:
        self.assertEqual({s.name for s in ff.FEATURE_FLAG_SDKS}, VENDORS)
        self.assertEqual({s.stack for s in ff.FEATURE_FLAG_SDKS}, {"python", "js_ts", "go", "rust"})
        self.assertEqual({s.name for s in ff.FEATURE_FLAG_SDKS if s.stack == "rust"}, VENDORS - {"growthbook"})
        packages = {p for s in ff.FEATURE_FLAG_SDKS for p in s.packages}
        self.assertEqual(packages, {p.lower() for p in packages})
        self.assertFalse({p for p in packages if "posthog" in p or "flipper" in p})
        self.assertEqual(len({(s.name, s.stack) for s in ff.FEATURE_FLAG_SDKS}), len(ff.FEATURE_FLAG_SDKS))
        self.assertEqual(ff.MAX_FLAG_REGISTRY_BYTES, 1 << 20)


class TestRegistry(unittest.TestCase):
    def test_is_flag_registry(self) -> None:
        cases = {
            REGISTRY: True,
            '{"schema_version": 1, "flags": [{"key": "a"}], "lookup_patterns": []}': True,
            '{"schema_version": 1, "flags": {}}': False,
            '{"schema_version": 1}': False,
            '{"flags": []}': False,
            '{"schema_version": true, "flags": []}': False,
            '{"schema_version": 1.0, "flags": []}': False,
            '{"schema_version": "1", "flags": []}': False,
            '{"schema_version": 2, "flags": []}': False,
            '{"schema_version": 0, "flags": []}': False,
            '{"cflags": []}': False,
            '[{"schema_version": 1, "flags": []}]': False,
            '{"schema_version": 1, "flags": [], "x": NaN}': False,
            '{"schema_version": 1, "flags": [Infinity]}': False,
            "not json": False,
            "": False,
            "[" * 100_000: False,
        }
        for text, want in cases.items():
            with self.subTest(text=text[:60]):
                self.assertIs(ff.is_flag_registry(text), want)


def _doc(flags: Any, **extra: Any) -> str:
    return json.dumps({"flags": flags, **extra})


_OF = {"flagType": "string", "defaultValue": "a"}
_FD = {"state": "DISABLED", "variants": {}, "defaultVariant": "a"}


class TestRegistryFormats(unittest.TestCase):
    def test_flag_registry_format(self) -> None:
        self.assertEqual(ff.FLAG_REGISTRY_FORMATS, ("factonio", "openfeature_cli", "flagd"))
        cases: list[tuple[str, str | None]] = [
            (REGISTRY, "factonio"),
            (_doc([], schema_version=1, metadata={}), "factonio"),
            (OPENFEATURE, "openfeature_cli"),
            (FLAGD, "flagd"),
            *((_doc({"a": {"flagType": t, "defaultValue": 0}}), "openfeature_cli")
              for t in ("boolean", "string", "integer", "float", "number", "object")),
            (_doc({"a": {**_FD, "state": "ENABLED"}}), "flagd"),
            (_doc({"a": {**_OF, **_FD}}), "openfeature_cli"),
            (_doc({"a": _OF, "b": {**_OF, **_FD}}), "openfeature_cli"),
            (_doc({"a": _FD, "b": {**_OF, **_FD}}), "flagd"),
            (_doc({"a": _OF, "b": _FD}), None),
            (_doc({"a": _FD, "b": _OF}), None),
            (_doc({}), None),
            (_doc([]), None),
            (_doc([{"key": "a", **_FD}]), None),
            (_doc({"a": _OF}, schema_version=True), "openfeature_cli"),
            (_doc({"a": _FD}, schema_version=1), "flagd"),
            (_doc({"a": {**_OF, "flagType": "bool"}}), None),
            (_doc({"a": {**_OF, "flagType": "Boolean"}}), None),
            (_doc({"a": {**_OF, "flagType": ["boolean"]}}), None),
            (_doc({"a": {"flagType": "string"}}), None),
            (_doc({"a": {**_FD, "defaultVariant": None}}), None),
            (_doc({"a": {"state": "ENABLED", "variants": {}}}), None),
            (_doc({"a": {**_FD, "defaultVariant": 1}}), None),
            (_doc({"a": {**_FD, "state": "enabled"}}), None),
            (_doc({"a": {**_FD, "state": {}}}), None),
            (_doc({"a": {**_FD, "variants": []}}), None),
            (_doc({"a": {k: v for k, v in _FD.items() if k != "variants"}}), None),
            (_doc({"a": _OF, "b": None}), None),
            (_doc({"a": [_OF]}), None),
            (_doc({"a": "boolean"}), None),
            ('{"flags": {"a": {"flagType": "float", "defaultValue": NaN}}}', None),
            ('{"flags": {"a": {"state": "ENABLED", "variants": {"x": Infinity}, "defaultVariant": "x"}}}', None),
            (json.dumps([{"flags": {"a": _OF}}]), None),
            ('{"cflags": []}', None),
            ("not json", None),
            ("[" * 100_000, None),
        ]
        for text, want in cases:
            with self.subTest(text=text[:120]):
                self.assertEqual(ff.flag_registry_format(text), want)
                self.assertIs(ff.is_flag_registry(text), want is not None)

    def test_detect_maps_each_registry_to_its_format(self) -> None:
        out = ff.detect_feature_flags({}, [], {"flags.json": FLAGD, ".factonio/flags.json": OPENFEATURE})
        self.assertEqual(out, {"detected": True, "sdks": [], "registries": [".factonio/flags.json", "flags.json"],
                               "registry_formats": {".factonio/flags.json": "openfeature_cli", "flags.json": "flagd"}})
        self.assertEqual(list(out["registry_formats"]), out["registries"])
        mixed = ff.detect_feature_flags({}, [], {"flags.json": _doc({"a": _OF, "b": _FD}), ".factonio/flags.json": REGISTRY})
        self.assertEqual((mixed["registries"], mixed["registry_formats"]),
                         ([".factonio/flags.json"], {".factonio/flags.json": "factonio"}))
        for text in (OPENFEATURE, FLAGD):
            self.assertTrue(ff.detect_feature_flags({}, [], {"flags.json": text})["detected"])


class TestDetect(unittest.TestCase):
    def test_each_stack_reads_only_its_own_root_manifest(self) -> None:
        manifests = {
            "pyproject": {"project": {"dependencies": ["OpenFeature_SDK>=0.7", "posthog"]},
                          "dependency-groups": {"dev": ["growthbook"]}},
            "requirements": "UnleashClient==5\nlaunchdarkly-server-sdk[x]\n# flagsmith\n",
            "package_json": {"dependencies": {"@openfeature/web-sdk": "1", "posthog-js": "1"},
                             "devDependencies": {"flagsmith-nodejs": "1"}, "peerDependencies": {"unleash-client": "1"}},
            "go_mod": "module x\nrequire (\n\tgithub.com/launchdarkly/go-server-sdk/v7 v7.1.0\n"
                      "\tgithub.com/Unleash/unleash-client-go/v4 v4.0.0\n\tgithub.com/open-feature/go-sdk-contrib v1\n)\n",
            "cargo_toml": {"dependencies": {"open-feature": "0.2"}, "dev-dependencies": {"flagsmith": "1"},
                           "workspace": {"dependencies": {"unleash-api-client": "1"}}},
        }
        self.assertEqual(_sdks(manifests, ["rust", "python", "go", "js_ts", "jvm"]), [
            ("go", "launchdarkly"), ("go", "unleash"), ("js_ts", "flagsmith"), ("js_ts", "openfeature"),
            ("python", "growthbook"), ("python", "launchdarkly"), ("python", "openfeature"), ("python", "unleash"),
            ("rust", "flagsmith"), ("rust", "openfeature"), ("rust", "unleash")])
        self.assertEqual(_sdks(manifests, ["js_ts"]), [("js_ts", "flagsmith"), ("js_ts", "openfeature")])
        self.assertEqual(_sdks(manifests, []), [])
        self.assertEqual(_sdks({"requirements": "flagsmith\n"}, ["js_ts", "rust"]), [])
        self.assertEqual(_sdks({"package_json": {"dependencies": {"flagsmith": "1"}}}, ["python", "js_ts"]),
                         [("js_ts", "flagsmith")])
        self.assertEqual(_sdks({"go_mod": "require github.com/growthbook/growthbook-golang v0.1\n"}, ["go"]),
                         [("go", "growthbook")])
        self.assertEqual(_sdks({"go_mod": "require github.com/flagsmith/flagsmith-go-client/v2v v1\n"}, ["go"]), [])

    def test_go_reads_only_require_declarations(self) -> None:
        sdk = "github.com/open-feature/go-sdk"
        cases = {
            f"module x\n// Removed SDK: {sdk}\n": [],
            f'require "{sdk}" v1.0.0\n': [("go", "openfeature")],
            f'require (\n\t"{sdk}" v1.0.0\n)\n': [("go", "openfeature")],
            f"require (\n\t`{sdk}/v2` v2.0.0 // indirect\n)\n": [("go", "openfeature")],
            f"require {sdk} v1.0.0 // indirect\n": [("go", "openfeature")],
            f"require(\n// {sdk} v1\n\n)\n": [],
            f"require (\n)\n{sdk} v1\n": [],
            f"module {sdk}\nreplace {sdk} => ../x\nexclude {sdk} v1\nretract v1\n": [],
            f"require x v1 {sdk}\n": [],
            f'require "{sdk} v1\n': [],
            f'require "{sdk}\\x" v1\n': [],
            f"require `{sdk} v1\n": [],
            f'require "" v1\nrequire {sdk}"x v1\n': [],
            f"// require {sdk} v1\n": [],
            f"Require {sdk} v1\n": [],
        }
        for go_mod, want in cases.items():
            with self.subTest(go_mod=go_mod):
                self.assertEqual(_sdks({"go_mod": go_mod}, ["go"]), want)

    def test_rust_reads_cargo_package_identity_not_alias(self) -> None:
        sdk = {"package": "open-feature", "version": "0.2"}
        cases: list[tuple[Any, list[tuple[str, str]]]] = [
            ({"dependencies": {"flag_client": sdk}}, [("rust", "openfeature")]),
            ({"dev-dependencies": {"x": {"package": "Flagsmith"}}}, [("rust", "flagsmith")]),
            ({"workspace": {"dependencies": {"x": sdk}}}, [("rust", "openfeature")]),
            ({"target": {"cfg(unix)": {"dependencies": {"x": sdk}}}}, [("rust", "openfeature")]),
            ({"target": {"wasm32": {"dev-dependencies": {"open-feature": "0.2"}}}}, [("rust", "openfeature")]),
            ({"dependencies": {"open-feature": {"package": "serde", "version": "1"}}}, []),
            ({"dependencies": {"open-feature": {"package": " ", "version": "1"}}}, [("rust", "openfeature")]),
            ({"dependencies": {"open-feature": {"package": 1}, "flagsmith": {"version": "1"}}},
             [("rust", "flagsmith"), ("rust", "openfeature")]),
            ({"workspace": {"dev-dependencies": {"open-feature": "1"}}, "target": [], "dependencies": []}, []),
            ({"target": {"a": "x", "b": {"build-dependencies": {"open-feature": "1"}}}}, []),
            ("open-feature", []),
        ]
        for cargo, want in cases:
            with self.subTest(cargo=cargo):
                self.assertEqual(_sdks({"cargo_toml": cargo}, ["rust"]), want)

    def test_shape_and_detected(self) -> None:
        none = ff.detect_feature_flags({}, ["python"], {"flags.json": '{"cflags": []}'})
        self.assertEqual(none, {"detected": False, "sdks": [], "registries": [], "registry_formats": {}})
        reg = ff.detect_feature_flags({}, [], {"flags.json": REGISTRY, ".factonio/flags.json": REGISTRY})
        self.assertEqual(reg, {"detected": True, "sdks": [], "registries": [".factonio/flags.json", "flags.json"],
                               "registry_formats": {".factonio/flags.json": "factonio", "flags.json": "factonio"}})
        sdk = ff.detect_feature_flags({"requirements": "flagsmith\n"}, ["python"], {})
        self.assertEqual(sdk, {"detected": True, "sdks": [{"name": "flagsmith", "stack": "python"}], "registries": [],
                               "registry_formats": {}})
        self.assertEqual(list(sdk), ["detected", "sdks", "registries", "registry_formats"])
        self.assertEqual(list(sdk["sdks"][0]), ["name", "stack"])


def _flags(repo: Path) -> dict[str, Any]:
    from factonio.harness import detect_repo_profile

    return detect_repo_profile(repo)["feature_flags"]


class TestDetectShell(unittest.TestCase):
    def test_profile_reports_sdks_and_registries(self) -> None:
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            self.assertEqual(_flags(repo), {"detected": False, "sdks": [], "registries": [], "registry_formats": {}})
            _write(repo, "requirements.txt", "openfeature-sdk\nposthog\n")
            _write(repo, "package.json", json.dumps({"dependencies": {"flagsmith": "1"}}))
            _write(repo, "flags.json", REGISTRY)
            _write(repo, ".factonio/flags.json", REGISTRY)
            _write(repo, "sub/flags.json", REGISTRY)
            _commit_all(repo, "flags")
            self.assertEqual(_flags(repo), {
                "detected": True, "sdks": [{"name": "flagsmith", "stack": "js_ts"},
                                           {"name": "openfeature", "stack": "python"}],
                "registries": [".factonio/flags.json", "flags.json"],
                "registry_formats": {".factonio/flags.json": "factonio", "flags.json": "factonio"}})

    def test_registry_reads_are_confined_bounded_and_fail_closed(self) -> None:
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            outside = home / "outside.json"
            outside.write_text(REGISTRY, encoding="utf-8")
            (repo / "flags.json").symlink_to(outside)
            (repo / ".factonio").mkdir()
            (repo / ".factonio" / "flags.json").symlink_to(outside)
            _commit_all(repo, "symlinks")
            self.assertEqual(_flags(repo)["registries"], [])
            for path in (repo / "flags.json", repo / ".factonio" / "flags.json"):
                path.unlink()
            pad = ff.MAX_FLAG_REGISTRY_BYTES - len(REGISTRY)
            _write(repo, ".factonio/flags.json", REGISTRY + " " * pad)
            _write(repo, "flags.json", REGISTRY + " " * (pad + 1))
            _commit_all(repo, "sizes")
            self.assertEqual(_flags(repo)["registries"], [".factonio/flags.json"])
            pad = ff.MAX_FLAG_REGISTRY_BYTES - len(FLAGD)
            _write(repo, ".factonio/flags.json", FLAGD + " " * pad)
            _write(repo, "flags.json", OPENFEATURE + " " * (ff.MAX_FLAG_REGISTRY_BYTES - len(OPENFEATURE) + 1))
            _commit_all(repo, "manifest sizes")
            self.assertEqual(_flags(repo)["registry_formats"], {".factonio/flags.json": "flagd"})
            (repo / "flags.json").unlink()
            (repo / "flags.json").symlink_to(outside)
            outside.write_text(OPENFEATURE, encoding="utf-8")
            _commit_all(repo, "manifest symlink")
            self.assertEqual(_flags(repo)["registry_formats"], {".factonio/flags.json": "flagd"})
            (repo / ".factonio" / "flags.json").write_bytes(b'{"schema_version": 1, "flags": [], "x": "\xff"}')
            self.assertEqual(_flags(repo)["registries"], [])

    def test_symlinked_harness_dir_is_refused(self) -> None:
        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            real = home / "real"
            real.mkdir()
            (real / "flags.json").write_text(REGISTRY, encoding="utf-8")
            os.symlink(real, repo / ".factonio")
            self.assertEqual(_flags(repo), {"detected": False, "sdks": [], "registries": [], "registry_formats": {}})


def _register_flag_audit(repo: Path, setting: str) -> None:
    """Register ``repo`` (checkout path) with the owner-only `flag_audit` opt-in ``setting``."""
    from factonio.repos import add_repo

    add_repo(f"acme/{repo.name}", local_path=str(repo), clone=False, inspect_remote=False, flag_audit=setting)


class TestGapReportEndToEnd(unittest.TestCase):
    def test_init_dry_run_reports_signals_and_writes_no_flag_key(self) -> None:
        from factonio.harness import bootstrap_verify_harness

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            _write(repo, "requirements.txt", "launchdarkly-server-sdk\n")
            _commit_all(repo, "sdk")
            code, out, _ = harness_cli()("harness", "init", str(repo), "--dry-run", "--json")
            self.assertEqual(code, 0, out)
            self.assertEqual(json.loads(out)["profile"]["feature_flags"], {
                "detected": True, "sdks": [{"name": "launchdarkly", "stack": "python"}], "registries": [],
                "registry_formats": {}})
            _write(repo, "requirements.txt", "")
            _write(repo, "flags.json", FLAGD)
            _write(repo, ".factonio/flags.json", OPENFEATURE)
            _commit_all(repo, "manifests")
            code, out, _ = harness_cli()("harness", "init", str(repo), "--dry-run", "--json")
            self.assertEqual(code, 0, out)
            self.assertEqual(json.loads(out)["profile"]["feature_flags"], {
                "detected": True, "sdks": [], "registries": [".factonio/flags.json", "flags.json"],
                "registry_formats": {".factonio/flags.json": "openfeature_cli", "flags.json": "flagd"}})
            (repo / ".factonio" / "flags.json").unlink()
            _write(repo, "requirements.txt", "launchdarkly-server-sdk\n")
            _commit_all(repo, "sdk again")
            self.assertTrue(bootstrap_verify_harness(str(repo))["written"])
            manifest = (repo / ".factonio" / "harness.json").read_text(encoding="utf-8")
            for word in ("feature_flags", "launchdarkly", "flags.json"):
                self.assertNotIn(word, manifest)

    def test_audit_gap_report_flag_audit_follows_the_signal(self) -> None:
        from factonio.harness import audit_harness

        def flag_category(repo: Path) -> dict[str, Any]:
            report = audit_harness(str(repo), record_trail=False)["gap_report"]
            return next(c for c in report["categories"] if c["category"] == "flag_audit")

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            self.assertEqual((flag_category(repo)["status"], flag_category(repo)["actions"]), ("not_applicable", []))
            _write(repo, ".factonio/flags.json", REGISTRY)
            _commit_all(repo, "registry")
            self.assertEqual((flag_category(repo)["status"], flag_category(repo)["actions"]), ("not_applicable", []))
            code, off_out, _ = harness_cli()("harness", "audit", str(repo))
            self.assertNotIn("flag_audit", off_out)
            _register_flag_audit(repo, "on")
            flag = flag_category(repo)
            self.assertEqual((flag["status"], flag["actions"], flag["phase"]), ("gap", ["scaffold", "waive"], 2))
            code, out, _ = harness_cli()("harness", "audit", str(repo))
            self.assertIn("  gap: flag_audit (actions: scaffold, waive)\n", out)
            self.assertNotIn("  planned: ", out)
            _register_flag_audit(repo, "off")
            self.assertEqual((flag_category(repo)["status"], flag_category(repo)["actions"]), ("not_applicable", []))

    def test_renamed_cargo_dependency_signal_follows_package(self) -> None:
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            _register_flag_audit(repo, "on")
            for dep, detected, status in (
                    ('flag_client = { package = "open-feature", version = "0.2" }', True, "gap"),
                    ('open-feature = { package = "serde", version = "1" }', False, "not_applicable")):
                with self.subTest(dep=dep):
                    _write(repo, "Cargo.toml", f'[package]\nname = "x"\nversion = "0.1.0"\n\n[dependencies]\n{dep}\n')
                    _commit_all(repo, "Cargo.toml")
                    self.assertEqual(_flags(repo), {"detected": detected, "registries": [], "registry_formats": {},
                                                    "sdks": [{"name": "openfeature", "stack": "rust"}] if detected else []})
                    report = audit_harness(str(repo), record_trail=False)["gap_report"]
                    flag = next(c for c in report["categories"] if c["category"] == "flag_audit")
                    self.assertEqual(flag["status"], status)

    def test_go_sdk_comment_is_no_signal_and_quoted_require_is(self) -> None:
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
            _register_flag_audit(repo, "on")
            for go_mod, detected, status in (
                    ("module x\n\n// Removed SDK: github.com/open-feature/go-sdk\n", False, "not_applicable"),
                    ('module x\n\nrequire "github.com/open-feature/go-sdk" v1.0.0\n', True, "gap"),
                    ('module x\n\nrequire (\n\t"github.com/open-feature/go-sdk" v1.0.0\n)\n', True, "gap")):
                with self.subTest(go_mod=go_mod):
                    _write(repo, "go.mod", go_mod)
                    _commit_all(repo, "go.mod")
                    self.assertEqual(_flags(repo)["detected"], detected)
                    self.assertEqual(_flags(repo)["sdks"], [{"name": "openfeature", "stack": "go"}] if detected else [])
                    report = audit_harness(str(repo), record_trail=False)["gap_report"]
                    flag = next(c for c in report["categories"] if c["category"] == "flag_audit")
                    self.assertEqual(flag["status"], status)


HARNESS_TEMPLATES = PLUGIN_ROOT / "src" / "factonio" / "harness" / "templates"
STARTER_PATHS = [".factonio/flag_audit_check.py", ".factonio/flags.json"]


def _starter_templates() -> dict[str, str]:
    return {name: (HARNESS_TEMPLATES / name).read_text(encoding="utf-8") for name in ("flag_audit_check.py",
                                                                                     "flags.json")}


class TestFlagStarterCore(unittest.TestCase):
    def test_constants_and_verbatim_render(self) -> None:
        self.assertEqual((ff.FLAG_STARTER_STACKS, ff.FLAG_STARTER_DIR, ff.FLAG_AUDIT_REPORT_PATH,
                          ff.FLAG_STARTER_HOOK_NAME), (("python", "js_ts", "go", "rust"), ".factonio",
                                                       "build/factonio/flag-audit.json", "flag-audit"))
        templates = _starter_templates()
        self.assertEqual(templates["flags.json"], '{"schema_version": 1, "flags": [], "lookup_patterns": []}\n')
        self.assertEqual(ff.render_flag_starter({**templates, "other": "x"}), [
            {"path": ".factonio/flag_audit_check.py", "role": "script", "content": templates["flag_audit_check.py"]},
            {"path": ".factonio/flags.json", "role": "registry", "content": templates["flags.json"]}])
        self.assertEqual(ff.flag_registry_format(templates["flags.json"]), "factonio")
        for missing in ("flag_audit_check.py", "flags.json"):
            for broken in ({k: v for k, v in templates.items() if k != missing}, {**templates, missing: None}):
                with self.subTest(missing=missing), self.assertRaisesRegex(
                        ValueError, f"^missing flag starter template {missing}$"):
                    ff.render_flag_starter(broken)

    def test_run_command_hook_and_next_steps(self) -> None:
        from factonio.harness.schema import validate_hooks

        self.assertEqual(ff.flag_starter_run_command(), "python3 .factonio/flag_audit_check.py")
        hook = ff.flag_starter_hook()
        self.assertEqual(hook, {
            "name": "flag-audit", "kind": "flag_audit",
            "command": "python3 .factonio/flag_audit_check.py --out build/factonio/flag-audit.json",
            "optional": False,
            "description": "Gate feature-flag lifecycle hygiene: undeclared, stale, ownerless and default-less flags.",
            "report": {"parser": "flag_audit", "path": "build/factonio/flag-audit.json"}})
        [valid] = validate_hooks([hook])
        self.assertEqual((valid["kind"], valid["optional"], valid["report"]["parser"]), ("flag_audit", False,
                                                                                         "flag_audit"))
        self.assertEqual(ff.flag_starter_next_steps("/tmp/my repo"), [
            "Declare every flag in .factonio/flags.json (key, status, owner, default, optional expires_at) and any "
            "custom lookup_patterns (one capture group: the key), or pass an OpenFeature CLI / flagd flags.json via "
            "--registry.",
            "From the repository root write the report: python3 .factonio/flag_audit_check.py "
            "(-> build/factonio/flag-audit.json)",
            "Mark tests covering both branches with `factonio-flag: <key>=on` and `factonio-flag: <key>=off` comments.",
            "Ask the owner to declare the hook in a schema-v4 .factonio/harness.json and approve it; then hermes "
            "factonio harness check '/tmp/my repo' --run-hooks gates the report."])
        self.assertIn("harness check /tmp/repo --run-hooks", ff.flag_starter_next_steps("/tmp/repo")[3])


class TestScaffoldFlagStarter(unittest.TestCase):
    """`prove.scaffold_flag_starter`: the shared non-clobbering, all-or-nothing starter writer."""

    def setUp(self) -> None:
        from tests.test_formal_starters import _git_repo

        self._home = isolated_hermes_home()
        self.home = self._home.__enter__()
        self.addCleanup(self._home.__exit__, None, None, None)
        self.repo = _git_repo(self.home)

    def _tree(self) -> Any:
        from tests.test_formal_starters import _tree

        return _tree(self.repo)

    def test_writes_both_files_and_reports_the_contract(self) -> None:
        from factonio.harness import prove

        harness = self.repo / ".factonio" / "harness.json"
        _write(self.repo, ".factonio/harness.json", '{"schema_version": 4}\n')
        res = prove.scaffold_flag_starter(str(self.repo))
        root = str(self.repo.resolve())
        files = [{"path": STARTER_PATHS[0], "role": "script"}, {"path": STARTER_PATHS[1], "role": "registry"}]
        self.assertEqual(res, {"ok": True, "written": True, "dry_run": False, "repo": res["repo"], "repo_path": root,
                               "files": files,
                               "run_audit": ff.flag_starter_run_command(), "hook": ff.flag_starter_hook(),
                               "next_steps": ff.flag_starter_next_steps(root)})
        for name, text in _starter_templates().items():
            self.assertEqual((self.repo / ".factonio" / name).read_text(encoding="utf-8"), text)
        self.assertEqual(harness.read_text(encoding="utf-8"), '{"schema_version": 4}\n')

    def test_dry_run_returns_the_content_and_writes_nothing(self) -> None:
        from factonio.harness import prove

        before = self._tree()
        res = prove.scaffold_flag_starter(str(self.repo), dry_run=True)
        self.assertEqual((res["ok"], res["written"], res["dry_run"]), (True, False, True))
        self.assertEqual(res["files"], ff.render_flag_starter(_starter_templates()))
        self.assertEqual(self._tree(), before)

    def test_any_existing_target_or_bad_factonio_dir_is_refused_with_nothing_written(self) -> None:
        import shutil

        from factonio.harness import prove

        outside = self.home / "outside"
        outside.mkdir()
        cases: list[tuple[str, Any, list[str], str]] = [
            *((rel, lambda p: p.write_text("mine", encoding="utf-8"), [rel], "would overwrite existing path(s)")
              for rel in STARTER_PATHS),
            (STARTER_PATHS[1], lambda p: p.symlink_to(self.home / "missing"), [STARTER_PATHS[1]],
             "would overwrite existing path(s)"),
            (".factonio", lambda p: (p.rmdir(), p.symlink_to(outside, target_is_directory=True)), [".factonio"],
             ".factonio is a symlink or not a directory"),
            (".factonio", lambda p: (p.rmdir(), p.write_text("x", encoding="utf-8")), [".factonio"],
             ".factonio is a symlink or not a directory"),
        ]
        for rel, make, existing, why in cases:
            with self.subTest(rel=rel, why=why):
                target = self.repo / ".factonio"
                if target.is_symlink() or target.is_file():
                    target.unlink()
                shutil.rmtree(target, ignore_errors=True)
                target.mkdir()
                make(self.repo / rel)
                before = self._tree()
                for dry_run in (False, True):
                    res = prove.scaffold_flag_starter(str(self.repo), dry_run=dry_run)
                    self.assertEqual((res["ok"], res["written"], res["refused"], res["existing"], res["error"]),
                                     (False, False, True, existing, f"{why}: {', '.join(existing)}"))
                self.assertEqual((self._tree(), list(outside.iterdir())), (before, []))
        shutil.rmtree(self.repo / ".factonio", ignore_errors=True)
        (self.repo / ".factonio").unlink(missing_ok=True)
        _write(self.repo, STARTER_PATHS[0], "mine")
        _write(self.repo, STARTER_PATHS[1], "{}")
        res = prove.scaffold_flag_starter(str(self.repo))
        self.assertEqual((res["existing"], res["error"]), (STARTER_PATHS, "would overwrite existing path(s): "
                                                                          + ", ".join(STARTER_PATHS)))

    def test_a_failed_second_write_rolls_back_the_first_file_and_the_dir(self) -> None:
        from unittest import mock

        from factonio.harness import prove

        real = prove._write_new
        calls: list[str] = []

        def flaky(dir_fd: int, name: str, content: str, created: list[str]) -> None:
            calls.append(name)
            if len(calls) == 2:
                raise OSError("disk full")
            real(dir_fd, name, content, created)

        before = self._tree()
        with mock.patch.object(prove, "_write_new", flaky), self.assertRaisesRegex(OSError, "disk full"):
            prove.scaffold_flag_starter(str(self.repo))
        self.assertEqual((calls, self._tree()), (["flag_audit_check.py", "flags.json"], before))


class TestFlagStarterEndToEnd(unittest.TestCase):
    """Scaffolded script -> `flag_audit` parser -> `check_harness(run_hooks=True)` on an owner-approved v4 harness."""

    def test_the_suggested_hook_passes_a_clean_repo_and_fails_flag_debt(self) -> None:
        from factonio.harness import bootstrap_verify_harness, check_harness, scaffold_flag_starter
        from tests._harness_fixtures import approve_test_repo

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            self.assertTrue(bootstrap_verify_harness(str(repo))["written"])
            res = scaffold_flag_starter(str(repo))
            path = repo / ".factonio" / "harness.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["schema_version"], 4)
            path.write_text(json.dumps({**manifest, "hooks": [res["hook"]]}, indent=2), encoding="utf-8")
            _commit_all(repo, "flag audit hook")
            approve_test_repo(repo)

            def gate() -> tuple[bool, dict[str, Any]]:
                chk = check_harness(str(repo), run_hooks=True)
                [result] = chk["hook_results"]["results"]
                return chk["valid"], result["report"]

            valid, report = gate()
            self.assertEqual((valid, report["ok"], report["metrics"]["flag_count"], report["violations"]),
                             (True, True, 0, []))
            _write(repo, "svc/flags.py", 'client.get_boolean_value("ghost", False)\n')
            valid, report = gate()
            self.assertEqual((valid, report["violations"]), (False, ["undeclared 1 exceeds max_undeclared 0"]))
            _write(repo, ".factonio/flags.json", json.dumps({"schema_version": 1, "flags": [
                {"key": "ghost", "status": "active", "owner": "web", "default": False, "expires_at": "2000-01-01"},
                {"key": "lonely", "status": "permanent"}]}))
            valid, report = gate()
            self.assertEqual((valid, sorted(report["violations"])), (False, [
                "missing_default 1 exceeds max_missing_default 0", "missing_owner 1 exceeds max_missing_owner 0",
                "stale 1 exceeds max_stale 0"]))
            _write(repo, ".factonio/flags.json", json.dumps({"schema_version": 1, "flags": [
                {"key": "ghost", "status": "active", "owner": "web", "default": False}]}))
            valid, report = gate()
            self.assertEqual((valid, report["ok"], report["metrics"]["untested_branches"]), (True, True, 1))


if __name__ == "__main__":
    unittest.main()
