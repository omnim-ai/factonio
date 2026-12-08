"""Shared `ports.StackPack` conformance contract, run against every checked-in ``adapters/stacks/*.yaml`` pack by
`tests/test_stack_pack_contracts.py`.

Mix `StackPackContract` into a ``unittest.TestCase`` and set ``pack_file`` (a `BUILTIN_STACK_PACK_FILES` name).
Every case is hermetic and read-only: it decodes the checked-in file, never the network or a subprocess.
"""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from typing import Any, Callable

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

PACK_DIR = PLUGIN_ROOT / "src/factonio/adapters" / "stacks"


def yaml_loaders() -> dict[str, Callable[[str], Any]]:
    """Every installed safe YAML loader the pack loader may pick (pure ruamel, PyYAML, `hermes_yaml`)."""
    loaders: dict[str, Callable[[str], Any]] = {}
    try:
        from ruamel.yaml import YAML

        loaders["ruamel"] = YAML(typ="safe", pure=True).load
    except ImportError:
        pass
    try:
        import yaml

        loaders["pyyaml"] = yaml.safe_load
    except ImportError:
        pass
    try:
        from hermes_yaml import safe_load

        loaders["hermes_yaml"] = safe_load
    except ImportError:
        pass
    return loaders


class StackPackContract:
    pack_file: str

    # Provided by unittest.TestCase.
    assertEqual: Any
    assertIn: Any
    assertIs: Any
    assertRaises: Any
    assertTrue: Any
    subTest: Any

    def _text(self) -> str:
        return (PACK_DIR / self.pack_file).read_text(encoding="utf-8")

    def _pack(self) -> Any:
        from factonio.foundation.registries import STACK_PACK_REGISTRY

        return STACK_PACK_REGISTRY.get(Path(self.pack_file).stem)

    def test_contract_pack_is_registered_valid_and_named_after_its_file(self) -> None:
        from factonio.adapters.stacks import load_stack_pack, parse_stack_pack_yaml
        from factonio.foundation.registries import validate_stack_pack

        pack = self._pack()
        self.assertIs(validate_stack_pack(pack), pack)
        self.assertEqual(pack.id, Path(self.pack_file).stem)
        self.assertEqual(load_stack_pack(PACK_DIR / self.pack_file, parse_stack_pack_yaml), pack)

    def test_contract_stdlib_parser_matches_every_installed_yaml_loader(self) -> None:
        from factonio.adapters.stacks import parse_stack_pack_yaml, stack_pack_from_document

        text = self._text()
        doc = parse_stack_pack_yaml(text)
        self.assertEqual(doc["slotted_cache_env"], list(self._pack().slotted_cache_env))
        for name, load in yaml_loaders().items():
            with self.subTest(loader=name):
                self.assertEqual(load(text), doc)
                self.assertEqual(stack_pack_from_document(load(text), self.pack_file), self._pack())

    def test_contract_cache_env_and_regenerable_dirs_are_safe(self) -> None:
        from factonio.foundation.validators import validate_cache_env, validate_regenerable_dirs

        pack = self._pack()
        self.assertEqual(validate_cache_env(dict(pack.cache_env)), dict(pack.cache_env))
        for template in pack.cache_env.values():
            self.assertTrue(template.startswith("{cache_dir}/"), template)
        self.assertEqual(validate_regenerable_dirs(list(pack.regenerable_dirs)), list(pack.regenerable_dirs))
        self.assertTrue(set(pack.slotted_cache_env) <= set(pack.cache_env), pack.slotted_cache_env)
        self.assertEqual(len(set(pack.slotted_cache_env)), len(pack.slotted_cache_env))
        for protected in (".git", ".factonio"):
            self.assertTrue(all(protected not in d.split("/") for d in pack.regenerable_dirs))

    def test_contract_dep_cache_trees_are_relocatable_regenerable_defaults(self) -> None:
        from factonio.foundation.validators import validate_dep_tree

        pack = self._pack()
        for tree in pack.dep_cache:
            raw = {"installer": list(tree.installer), "dir": tree.dir, "lockfiles": list(tree.lockfiles)}
            self.assertEqual(validate_dep_tree(raw), {**raw, "probes": []})
            self.assertIn(tree.dir, pack.regenerable_dirs)
            self.assertTrue(tree.installer[0] != "pnpm", tree)  # pnpm `.bin` shims embed absolute paths
        self.assertEqual(len({t.installer for t in pack.dep_cache}), len(pack.dep_cache))

    def test_contract_pack_is_immutable(self) -> None:
        pack = self._pack()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            pack.id = "x"
        with self.assertRaises(TypeError):
            pack.cache_env["PIP_CACHE_DIR"] = "{cache_dir}"
        for hook in pack.default_hooks:
            with self.assertRaises(dataclasses.FrozenInstanceError):
                hook.command = "rm -rf /"
        self.assertEqual(hash(pack), hash(dataclasses.replace(pack, cache_env=dict(pack.cache_env))))

    def test_contract_hooks_are_optional_fallbacks_of_known_capabilities(self) -> None:
        from factonio.harness import profiles as hp

        pack = self._pack()
        self.assertIs(pack.optional_hooks, bool(pack.default_hooks))
        known = {(s.category, s.name) for s in hp.CAPABILITY_SPECS}
        for hook in pack.default_hooks:
            self.assertIs(hook.optional, True)
            self.assertIn((hook.category, hook.capability), known)
