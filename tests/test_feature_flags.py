"""Feature-flag signals: the pure `harness/flags.py` core, its read-only `detect.py` shell (`profile.feature_flags`)
and the signal-gated `flag_audit` `gap_report` status end to end."""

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
            flag = flag_category(repo)
            self.assertEqual((flag["status"], flag["actions"], flag["phase"]), ("gap", ["waive"], 2))
            code, out, _ = harness_cli()("harness", "audit", str(repo))
            self.assertIn("  gap: flag_audit (actions: waive)\n", out)
            self.assertNotIn("  planned: ", out)

    def test_renamed_cargo_dependency_signal_follows_package(self) -> None:
        from factonio.harness import audit_harness

        with isolated_hermes_home() as home:
            repo = _harnessed_repo(home)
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


if __name__ == "__main__":
    unittest.main()
