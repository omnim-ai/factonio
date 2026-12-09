"""Stack Pack conformance suite: the shared `tests/contracts/stack_pack_contract.py` contract run against every
checked-in ``adapters/stacks/*.yaml`` pack, plus the explicit loader, its strict stdlib grammar, the
`STACK_PACK_REGISTRY` and the zero-I/O registry-derived `harness_profiles` surface."""

from __future__ import annotations

import ast
import dataclasses
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT
from tests.contracts.stack_pack_contract import PACK_DIR, StackPackContract, yaml_loaders

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness import profiles as hp  # noqa: E402
from factonio.adapters import stacks  # noqa: E402
from factonio.foundation.ports import StackDepTree, StackHookDefault, StackPack  # noqa: E402
from factonio.foundation.registries import STACK_PACK_REGISTRY, Registry  # noqa: E402

BUILTIN_IDS = ("python", "js_ts", "go", "rust", "jvm", "dotnet", "ruby", "php", "elixir", "cpp", "generic")


def _contract_case(pack_file: str) -> type[unittest.TestCase]:
    name = f"TestStackPackContract_{Path(pack_file).stem}"
    return type(name, (StackPackContract, unittest.TestCase), {"pack_file": pack_file, "__module__": __name__})


for _file in stacks.BUILTIN_STACK_PACK_FILES:
    _case = _contract_case(_file)
    globals()[_case.__name__] = _case


class TestBuiltinStackPackLoader(unittest.TestCase):
    def test_explicit_file_tuple_covers_exactly_the_checked_in_packs_in_registry_order(self) -> None:
        self.assertEqual(stacks.BUILTIN_STACK_PACK_FILES, tuple(f"{i}.yaml" for i in BUILTIN_IDS))
        self.assertEqual(sorted(p.name for p in PACK_DIR.iterdir() if p.suffix in (".yaml", ".yml")),
                         sorted(stacks.BUILTIN_STACK_PACK_FILES))
        self.assertEqual(STACK_PACK_REGISTRY.ids(), BUILTIN_IDS)
        self.assertEqual(len(set(STACK_PACK_REGISTRY.ids())), len(BUILTIN_IDS))

    def test_loader_never_globs_or_discovers_plugins(self) -> None:
        source = (PACK_DIR / "__init__.py").read_text(encoding="utf-8")
        for banned in ("glob(", "iterdir(", "listdir(", "scandir(", "entry_points", "pluggy", "import_module"):
            self.assertNotIn(banned, source)

    def test_registration_is_idempotent_and_conflicting_packs_raise(self) -> None:
        before = STACK_PACK_REGISTRY.items()
        stacks.register_builtin_stack_packs()
        self.assertEqual(STACK_PACK_REGISTRY.items(), before)
        changed = dataclasses.replace(STACK_PACK_REGISTRY.get("go"), label="Golang")
        with self.assertRaisesRegex(ValueError, "conflicting stack_pack adapter for id 'go'"):
            STACK_PACK_REGISTRY.register_once("go", changed)

    def test_every_installed_loader_and_the_stdlib_parser_load_the_same_packs(self) -> None:
        expected = stacks.load_builtin_stack_packs(stacks.parse_stack_pack_yaml)
        self.assertEqual(expected, tuple(p for _, p in STACK_PACK_REGISTRY.items()))
        for name, load in yaml_loaders().items():
            with self.subTest(loader=name):
                self.assertEqual(stacks.load_builtin_stack_packs(load), expected)

    def test_bare_python_s_imports_the_packs_with_the_stdlib_parser(self) -> None:
        code = ("import sys, types, importlib; pkg = types.ModuleType('_sp'); pkg.__path__ = [sys.argv[1]]; "
                "sys.modules['_sp'] = pkg; s = importlib.import_module('_sp.adapters.stacks'); "
                "packs = s.load_builtin_stack_packs(); print(s._yaml_loader() is s.parse_stack_pack_yaml, len(packs)); "
                "print(repr([(p.id, dict(p.cache_env), p.slotted_cache_env) for p in packs]))")
        proc = subprocess.run([sys.executable, "-S", "-I", "-c", code, str(PLUGIN_ROOT / "src" / "factonio")], capture_output=True,
                              text=True, timeout=60, check=False)
        flag, packs = proc.stdout.strip().split("\n")
        self.assertEqual((proc.returncode, flag), (0, "True 11"), proc.stderr)
        self.assertEqual(ast.literal_eval(packs), [(p.id, dict(p.cache_env), p.slotted_cache_env)
                                                   for _, p in STACK_PACK_REGISTRY.items()])

    def test_yaml_loader_falls_back_in_order_to_the_stdlib_parser(self) -> None:
        def ruamel_yaml() -> Any:
            mod = mock.Mock()
            mod.YAML.return_value.load = "ruamel-load"
            return mod

        ruamel = {"ruamel": mock.Mock(), "ruamel.yaml": ruamel_yaml()}
        pyyaml = {"yaml": mock.Mock(safe_load="pyyaml-load")}
        hermes = {"hermes_yaml": mock.Mock(safe_load="hermes-load")}
        missing = {"ruamel": None, "ruamel.yaml": None, "yaml": None, "hermes_yaml": None}
        cases = [
            (missing | ruamel | pyyaml | hermes, "ruamel-load"),
            (missing | pyyaml | hermes, "pyyaml-load"),
            (missing | hermes, "hermes-load"),
            (missing, stacks.parse_stack_pack_yaml),
        ]
        for modules, expected in cases:
            with self.subTest(expected=expected), mock.patch.dict(sys.modules, modules):
                self.assertEqual(stacks._yaml_loader(), expected)
        with mock.patch.dict(sys.modules, missing | ruamel):
            stacks._yaml_loader()
            sys.modules["ruamel.yaml"].YAML.assert_called_with(typ="safe", pure=True)

    def test_jvm_pack_regenerates_kotlin_and_keeps_its_default_hook_bindings(self) -> None:
        jvm = STACK_PACK_REGISTRY.get("jvm")
        self.assertEqual(jvm.regenerable_dirs, ("target", "build", ".gradle", ".kotlin"))
        self.assertEqual([(h.name, h.kind, h.category, h.capability, h.command) for h in jvm.default_hooks],
                         [("lint-jvm", "static_check", "code_health_tools", "checkstyle", "mvn -B checkstyle:check"),
                          ("property-tests-jvm", "property_test", "property_frameworks", "jqwik", "mvn -B test")])

    def test_cache_defaults_and_slotted_cache_env_per_pack(self) -> None:
        packs = dict(STACK_PACK_REGISTRY.items())
        self.assertEqual({i: p.slotted_cache_env for i, p in packs.items() if p.slotted_cache_env},
                         {"js_ts": ("NPM_CONFIG_CACHE",)})
        self.assertEqual(dict(packs["js_ts"].cache_env), {
            "NPM_CONFIG_CACHE": "{cache_dir}/npm", "YARN_CACHE_FOLDER": "{cache_dir}/yarn",
            "PNPM_STORE_DIR": "{cache_dir}/pnpm-store", "BUN_INSTALL_CACHE_DIR": "{cache_dir}/bun",
            "TURBO_CACHE_DIR": "{cache_dir}/turbo", "NX_CACHE_DIRECTORY": "{cache_dir}/nx",
            "COREPACK_HOME": "{cache_dir}/corepack"})
        self.assertEqual(dict(packs["rust"].cache_env), {"CARGO_TARGET_DIR": "{cache_dir}/cargo-target",
                                                         "SCCACHE_DIR": "{cache_dir}/sccache"})
        self.assertEqual(dict(packs["jvm"].cache_env), {"GRADLE_USER_HOME": "{cache_dir}/gradle"})
        self.assertFalse(any("PLAYWRIGHT_BROWSERS_PATH" in p.cache_env or any("MAVEN" in k for k in p.cache_env)
                             for p in packs.values()))
        from factonio.foundation.validators import validate_manifest_cache_env

        opt_in = {"PLAYWRIGHT_BROWSERS_PATH": "{cache_dir}/ms-playwright"}  # a manifest may still declare it
        self.assertEqual(validate_manifest_cache_env(opt_in), opt_in)

    def test_slotted_cache_env_must_be_distinct_names_of_the_packs_own_cache_env(self) -> None:
        from factonio.foundation.registries import validate_stack_pack

        js = STACK_PACK_REGISTRY.get("js_ts")
        for bad in (("PIP_CACHE_DIR",), ("NPM_CONFIG_CACHE", "NPM_CONFIG_CACHE"), ["NPM_CONFIG_CACHE"], (1,),
                    (["NPM_CONFIG_CACHE"],), None, "NPM_CONFIG_CACHE"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "slotted_cache_env must be"):
                validate_stack_pack(dataclasses.replace(js, slotted_cache_env=bad))
        both = ("NPM_CONFIG_CACHE", "YARN_CACHE_FOLDER")
        self.assertEqual(validate_stack_pack(dataclasses.replace(js, slotted_cache_env=both)).slotted_cache_env, both)

    def test_merge_unions_the_matched_packs_slotted_names_minus_null_opt_outs(self) -> None:
        self.assertEqual(hp.merge_stack_pack_metadata(["rust", "js_ts", "python"], {})["slotted_cache_env"],
                         ["NPM_CONFIG_CACHE"])
        self.assertEqual(hp.merge_stack_pack_metadata(["js_ts"], {"cache_env": {"NPM_CONFIG_CACHE": None}})[
            "slotted_cache_env"], [])
        self.assertEqual(hp.merge_stack_pack_metadata(["python"], {"cache_env": {
            "NPM_CONFIG_CACHE": "{cache_dir}/npm"}})["slotted_cache_env"], [])

    def test_document_shape_fails_closed(self) -> None:
        good = stacks.parse_stack_pack_yaml((PACK_DIR / "jvm.yaml").read_text(encoding="utf-8"))
        hook = dict(good["default_hooks"][0])
        bad_docs: list[Any] = [
            None, [], {k: v for k, v in good.items() if k != "label"}, good | {"extra": 1},
            good | {"stack_tokens": "jvm"}, good | {"cache_env": []}, good | {"default_hooks": [hook | {"x": 1}]},
            good | {"default_hooks": [hook | {"optional": False}]}, good | {"default_hooks": [hook | {"kind": "lint"}]},
            good | {"cache_env": {"PATH": "{cache_dir}"}}, good | {"cache_env": {"A_DIR": None}},
            good | {"regenerable_dirs": [".factonio"]},
            good | {"optional_hooks": False}, good | {"default_hooks": [hook, hook]}, good | {"id": "Java"},
            {k: v for k, v in good.items() if k != "slotted_cache_env"}, good | {"slotted_cache_env": None},
            good | {"slotted_cache_env": "GRADLE_USER_HOME"}, good | {"slotted_cache_env": ["MAVEN_HOME"]},
            good | {"slotted_cache_env": ["GRADLE_USER_HOME", "GRADLE_USER_HOME"]},
            good | {"slotted_cache_env": [["GRADLE_USER_HOME"]]},
            {k: v for k, v in good.items() if k != "dep_cache"}, good | {"dep_cache": None},
            good | {"dep_cache": [{"installer": ["gradle"], "dir": "build"}]},
            good | {"dep_cache": [{"installer": ["gradle"], "dir": "build", "lockfiles": ["a"]}]},
            good | {"dep_cache": [{"installer": ["gradle"], "dir": "build", "lockfiles": ["a"], "probes": []}]},
            good | {"dep_cache": [{"installer": "gradle", "dir": "build", "lockfiles": ["a"], "probe": []}]},
            good | {"dep_cache": [{"installer": ["gradle"], "dir": "deps", "lockfiles": ["a"], "probe": []}]},
            good | {"dep_cache": [{"installer": ["gradle"], "dir": "vendor", "lockfiles": ["a"], "probe": []}]},
            good | {"dep_cache": [{"installer": ["gradle"], "dir": "build", "lockfiles": ["a"], "probe": "java"}]},
            good | {"dep_cache": [{"installer": ["gradle"], "dir": "build", "lockfiles": ["a"], "probe": [" "]}]},
        ]
        for doc in bad_docs:
            with self.subTest(doc=doc), self.assertRaises(ValueError):
                stacks.stack_pack_from_document(doc, "jvm.yaml")
        self.assertEqual(stacks.stack_pack_from_document(good, "jvm.yaml"), STACK_PACK_REGISTRY.get("jvm"))
        build = good | {"dep_cache": [{"installer": ["gradle", "x"], "dir": "build", "lockfiles": ["g.lock"],
                                       "probe": ["java", "-version"]}]}
        self.assertEqual(stacks.stack_pack_from_document(build, "jvm.yaml").dep_cache,
                         (StackDepTree(("gradle", "x"), "build", ("g.lock",), ("java", "-version")),))

    def test_dep_cache_defaults_exclude_pnpm_and_follow_the_parser_grammar(self) -> None:
        packs = dict(STACK_PACK_REGISTRY.items())
        self.assertEqual({i for i, p in packs.items() if p.dep_cache}, {"go", "js_ts", "php"})
        self.assertFalse(any(t.installer[0] == "pnpm" for t in packs["js_ts"].dep_cache))
        # no pack caches a virtualenv or `uv` tree: `.venv` embeds the interpreter and checkout paths
        self.assertEqual(packs["python"].dep_cache, ())
        self.assertFalse(any(t.installer[0] == "uv" or "venv" in t.dir.lower() or t.dir == "__pypackages__"
                             for p in packs.values() for t in p.dep_cache))
        self.assertEqual({t.installer for t in packs["js_ts"].dep_cache},
                         {("npm", "ci"), ("yarn", "install", "--frozen-lockfile"), ("yarn", "install", "--immutable"),
                          ("bun", "install", "--frozen-lockfile")})
        # the manifest and the toolchain version key a default tree too (a lockfile mismatch, a native-addon ABI)
        self.assertEqual({(t.dir, t.lockfiles, t.probe) for t in packs["js_ts"].dep_cache},
                         {("node_modules", ("package-lock.json", "package.json"), ("node", "--version")),
                          ("node_modules", ("yarn.lock", "package.json"), ("node", "--version")),
                          ("node_modules", ("bun.lock", "package.json"), ("bun", "--version"))})
        php = StackDepTree(("composer", "install"), "vendor", ("composer.lock", "composer.json"),
                           ("php", "-r", "echo PHP_VERSION;"))
        self.assertEqual(packs["php"].dep_cache, (php,))
        doc = stacks.parse_stack_pack_yaml((PACK_DIR / "php.yaml").read_text(encoding="utf-8"))
        self.assertEqual(doc["dep_cache"], [{"installer": ["composer", "install"], "dir": "vendor",
                                             "lockfiles": ["composer.lock", "composer.json"],
                                             "probe": ["php", "-r", "echo PHP_VERSION;"]}])
        self.assertEqual(packs["go"].regenerable_dirs, ("vendor",))
        self.assertEqual(packs["go"].dep_cache, (StackDepTree(("go", "mod", "vendor"), "vendor", ("go.sum", "go.mod"),
                                                              ("go", "env", "GOVERSION")),))

    def test_file_id_mismatch_and_oversized_files_fail_closed(self) -> None:
        go = (PACK_DIR / "go.yaml").read_text(encoding="utf-8")
        with mock.patch.object(Path, "read_bytes", return_value=go.encode()):
            with self.assertRaisesRegex(ValueError, "declares id 'go'; expected 'rust'"):
                stacks.load_stack_pack(PACK_DIR / "rust.yaml", stacks.parse_stack_pack_yaml)
        with mock.patch.object(Path, "read_bytes", return_value=b"#" * (stacks.MAX_PACK_BYTES + 1)):
            with self.assertRaisesRegex(ValueError, "exceeds"):
                stacks.load_stack_pack(PACK_DIR / "go.yaml", stacks.parse_stack_pack_yaml)


class TestStrictStackPackGrammar(unittest.TestCase):
    def test_parser_decodes_the_supported_grammar_like_yaml(self) -> None:
        text = ('# c\n\nid: "x"\nflag: true\nunset: false\nnone: null\nempty: []\nmap: {}\nlist: ["a", "b c"]\n'
                'cache_env:\n  A_DIR: "{cache_dir}/a"\nhooks:\n  - name: "n"\n    optional: true\n  - name: "m"\n'
                'bare:\n')
        want = {"id": "x", "flag": True, "unset": False, "none": None, "empty": [], "map": {}, "list": ["a", "b c"],
                "cache_env": {"A_DIR": "{cache_dir}/a"}, "hooks": [{"name": "n", "optional": True}, {"name": "m"}],
                "bare": None}
        self.assertEqual(stacks.parse_stack_pack_yaml(text), want)
        for name, load in yaml_loaders().items():
            with self.subTest(loader=name):
                self.assertEqual(load(text), want)

    def test_parser_rejects_everything_outside_the_grammar(self) -> None:
        bad = ['id: python', 'id: "a" # c', 'id: "a\\"b"', 'id: "a"\nid: "b"', "id: 'a'", '\tid: "a"', 'id: 1',
               'list: ["a",]', 'list: [a]', '  orphan: "x"', 'cache_env:\n  - name: "x"', 'h:\n  A: "x"',
               'h:\n    name: "x"', 'cache_env:\n  A: "x"\n  A: "y"', 'h:\n  - n: "x"\n    n: "y"', 'id: "a"\r',
               'Id: "a"', 'id:  "a"', 'off: "a"', 'cache_env:\n  YES: "x"', 'id: &a "x"', 'id: "\u2028"', 'cache_env:\n   A: "x"']
        for text in bad:
            with self.subTest(text=text), self.assertRaises(ValueError):
                stacks.parse_stack_pack_yaml(text)


class TestRegistryDerivedHarnessProfiles(unittest.TestCase):
    def test_legacy_constants_are_derived_from_the_registry(self) -> None:
        packs = tuple(p for _, p in STACK_PACK_REGISTRY.items())
        self.assertEqual(hp.STACK_PROFILES, packs)
        self.assertIs(hp.StackProfile, StackPack)
        self.assertEqual(hp.OPTIONAL_HOOK_STACKS, tuple(p.id for p in packs if p.optional_hooks))
        self.assertEqual(hp._OPTIONAL_STACK_HOOKS, tuple(
            (p.id, h.name, h.kind, h.category, h.capability, h.command, h.description)
            for p in packs for h in p.default_hooks))
        self.assertEqual(hp._MUTATION_TEMPLATES, {p.id: p.mutation_template for p in packs if p.mutation_template})
        self.assertFalse(hasattr(hp, "NOT_A_STACK_CONSTANT"))

    def test_harness_profiles_fail_closed_on_an_empty_registry(self) -> None:
        with mock.patch.object(STACK_PACK_REGISTRY, "_items", {}):
            with self.assertRaisesRegex(RuntimeError, "STACK_PACK_REGISTRY is empty"):
                hp.detect_stack_profiles(["python"], set())

    def test_pure_core_reads_packs_without_io_imports(self) -> None:
        tree = ast.parse((PLUGIN_ROOT / "src/factonio/harness/profiles.py").read_text(encoding="utf-8"))
        imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {n.module.removeprefix("foundation.").split(".")[0] for n in ast.walk(tree)
                     if isinstance(n, ast.ImportFrom) and n.module}
        self.assertEqual(imported & {"os", "pathlib", "io", "subprocess", "yaml", "hermes_yaml", "adapters"}, set())
        self.assertIn("registries", imported)

    def test_merge_stack_pack_metadata_overrides_and_unions(self) -> None:
        merged = hp.merge_stack_pack_metadata(["rust", "python", "rust"], {
            "cache_env": {"PIP_CACHE_DIR": "{cache_dir}/mine", "X_HOME": "{cache_dir}"},
            "regenerable_dirs": ["target", "gen/out"]})
        self.assertEqual(merged["cache_env"], {"CARGO_TARGET_DIR": "{cache_dir}/cargo-target",
                                               "SCCACHE_DIR": "{cache_dir}/sccache", "PIP_CACHE_DIR": "{cache_dir}/mine", "UV_CACHE_DIR": "{cache_dir}/uv",
                                               "MYPY_CACHE_DIR": "{cache_dir}/mypy", "RUFF_CACHE_DIR": "{cache_dir}/ruff",
                                               "X_HOME": "{cache_dir}"})
        self.assertEqual(merged["regenerable_dirs"], sorted({*STACK_PACK_REGISTRY.get("python").regenerable_dirs,
                                                             "target", "gen/out"}))
        self.assertEqual(hp.merge_stack_pack_metadata([], None), {"cache_env": {}, "slotted_cache_env": [],
                                                                  "regenerable_dirs": []})
        for bad in ({"cache_env": None}, {"regenerable_dirs": None}, {"cache_env": {"GIT_DIR": "{cache_dir}"}},
                    {"regenerable_dirs": ["../x"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                hp.merge_stack_pack_metadata(["python"], bad)
        with self.assertRaises(KeyError):
            hp.merge_stack_pack_metadata(["cobol"], {})

    def test_manifest_cache_env_null_opts_out_of_a_stack_pack_default(self) -> None:
        rust = dict(STACK_PACK_REGISTRY.get("rust").cache_env)
        self.assertIn("CARGO_TARGET_DIR", rust)
        merged = hp.merge_stack_pack_metadata(["rust"], {"cache_env": {"CARGO_TARGET_DIR": None, "UNSET_DIR": None,
                                                                       "X_DIR": "{cache_dir}/x"}})
        self.assertEqual(merged["cache_env"], {**{k: v for k, v in rust.items() if k != "CARGO_TARGET_DIR"},
                                               "X_DIR": "{cache_dir}/x"})
        self.assertEqual(hp.merge_stack_pack_metadata([], {"cache_env": {"UNSET_DIR": None}})["cache_env"], {})

    def test_manifest_cache_env_allows_only_null_beyond_the_pack_contract(self) -> None:
        from factonio.foundation.validators import validate_cache_env, validate_manifest_cache_env

        ok = {"A_DIR": None, "B_DIR": "{cache_dir}/b"}
        self.assertEqual(validate_manifest_cache_env(ok), ok)
        with self.assertRaisesRegex(ValueError, r"cache_env\.A_DIR value must be"):
            validate_cache_env({"A_DIR": None})  # Stack Packs and resolution stay strict
        bad_values: list[Any] = [0, False, True, [], {}, 1.5, "", " ", "/abs", "{cache_dir}/../x", "{cache_dir}/a b"]
        bad_maps: list[Any] = [None, [], [("A_DIR", None)], {f"K{i}_DIR": None for i in range(65)},
                               *({"A_DIR": v} for v in bad_values),
                               *({k: None} for k in ("PATH", "GIT_DIR", "LD_PRELOAD", "A_TOKEN", "lower", "", 1,
                                                     "HOLDOUT_DIR"))]
        for bad in bad_maps:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_manifest_cache_env(bad)

    def test_v3_manifest_validates_null_cache_env_and_v2_keeps_its_environment(self) -> None:
        from factonio.harness import runtime as hr
        from factonio.harness import schema as hs

        phases = {k: ["true"] for k in hs.PHASE_KEYS}
        v3 = {"schema_version": 3, "phases": phases, "feature_map": [{"id": "a", "paths": ["x"]}], "stack": ["rust"],
              "cache_env": {"CARGO_TARGET_DIR": None, "SCCACHE_DIR": None, "UNSET_DIR": None}}
        self.assertEqual(hs.validate_manifest(v3), [])
        for value in (0, False, [], {}, 1.5, "{cache_dir}/.."):
            with self.subTest(value=value):
                self.assertTrue(hs.validate_manifest({**v3, "cache_env": {"CARGO_TARGET_DIR": value}}))
        self.assertEqual(hr.effective_stack_metadata(v3)["cache_env"], {})
        self.assertIn("CARGO_TARGET_DIR", hr.effective_stack_metadata({**v3, "cache_env": {}})["cache_env"])
        v2 = {**v3, "schema_version": 2}
        self.assertEqual(hr.effective_stack_metadata(v2), {"cache_env": {}, "slotted_cache_env": [],
                                                           "regenerable_dirs": []})


class TestStackPackRegistry(unittest.TestCase):
    def test_stack_pack_ids_allow_underscores_but_forge_ids_do_not(self) -> None:
        packs: Registry[StackPack] = Registry("stack_pack", id_re=STACK_PACK_REGISTRY.id_re)
        packs.register("js_ts", STACK_PACK_REGISTRY.get("js_ts"))
        forges: Registry[Any] = Registry("forge")
        with self.assertRaisesRegex(ValueError, r"forge adapter id must match \[a-z\]\[a-z0-9-\]\{0,31\}"):
            forges.register("js_ts", object())

    def test_hook_default_is_a_plain_frozen_record(self) -> None:
        hook = StackHookDefault("lint-x", "static_check", "x", "code_health_tools", "x", "X.")
        self.assertIs(hook.optional, True)
        pack = StackPack("x", "X", cache_env={"A_DIR": "{cache_dir}"})
        self.assertEqual(dict(pack.cache_env), {"A_DIR": "{cache_dir}"})
        with self.assertRaises(TypeError):
            pack.cache_env["B"] = "y"  # type: ignore[index]


if __name__ == "__main__":
    unittest.main()
