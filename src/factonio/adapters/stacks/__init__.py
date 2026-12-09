"""Built-in declarative Stack Packs: the checked-in ``adapters/stacks/*.yaml`` files named in
`BUILTIN_STACK_PACK_FILES` (never a directory glob), loaded once into `registries.STACK_PACK_REGISTRY`.

Each file is read with the first available safe YAML loader (``ruamel.yaml`` pure safe loader, PyYAML
``safe_load``, ``hermes_yaml.safe_load``), else with `parse_stack_pack_yaml`, a strict stdlib parser for the
fixed pack grammar, so ``import factonio`` works under a bare ``python3 -S``. Every value is validated by
`registries.validate_stack_pack` (`validators` + `vocabulary.HOOK_KINDS`); any unknown, missing or invalid key raises.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from ...foundation.ports import StackDepTree, StackHookDefault, StackPack, StackToolkitEntry
from ...foundation.registries import STACK_PACK_REGISTRY, validate_stack_pack

STACK_PACK_DIR = Path(__file__).resolve().parent
BUILTIN_STACK_PACK_FILES: tuple[str, ...] = (
    "python.yaml", "js_ts.yaml", "go.yaml", "rust.yaml", "jvm.yaml", "dotnet.yaml", "ruby.yaml", "php.yaml",
    "elixir.yaml", "cpp.yaml", "generic.yaml",
)
PACK_KEYS: tuple[str, ...] = (
    "id", "label", "stack_tokens", "manifests", "optional_hooks", "toolkit", "default_hooks", "cache_env",
    "slotted_cache_env", "regenerable_dirs", "mutation_template", "dep_cache",
)
HOOK_KEYS: tuple[str, ...] = ("name", "kind", "command", "category", "capability", "description", "optional")
DEP_TREE_KEYS: tuple[str, ...] = ("installer", "dir", "lockfiles", "probe")
TOOLKIT_KEYS: tuple[str, ...] = ("tool", "kind", "hook")
MAX_PACK_BYTES = 16 * 1024

YamlLoader = Callable[[str], Any]

# The pack grammar: `# comment` / blank lines; a top-level `key: <value>` or `key:` opening an indented block of
# `  ENV_NAME: <value>` mapping lines or `  - key: <value>` / `    key: <value>` sequence-of-mapping lines.
# A <value> is `true`, `false`, `null`, `[]`, `{}`, a backslash-free double-quoted string or a flow list of them.
_TOP_RE = re.compile(r"([a-z_]+):(?: (\S.*))?")
_MAP_RE = re.compile(r"  ([A-Z][A-Z0-9_]*): (\S.*)")
_ITEM_RE = re.compile(r"  - ([a-z_]+): (\S.*)")
_ITEM_CONT_RE = re.compile(r"    ([a-z_]+): (\S.*)")
_STRING_RE = re.compile(r'"[^"\\\x00-\x1f\x7f-\x9f\u2028\u2029]*"')
_FLOW_RE = re.compile(rf"\[(?:{_STRING_RE.pattern}(?:, {_STRING_RE.pattern})*)?\]")
_CONSTANTS: dict[str, Any] = {"true": True, "false": False, "null": None}
# Plain keys a YAML 1.1 loader resolves to a boolean or null instead of a string.
_RESERVED_KEYS = frozenset({"y", "n", "yes", "no", "on", "off", "true", "false", "null"})


def _scalar(text: str, where: str) -> Any:
    if text in _CONSTANTS:
        return _CONSTANTS[text]
    if text == "{}":
        return {}
    if _STRING_RE.fullmatch(text) or _FLOW_RE.fullmatch(text):
        return json.loads(text)
    raise ValueError(f"{where}: unsupported stack pack value {text!r}")


def _put(target: dict[str, Any], key: str, value: Any, where: str) -> None:
    if key.lower() in _RESERVED_KEYS:
        raise ValueError(f"{where}: key {key!r} is not a plain YAML string")
    if key in target:
        raise ValueError(f"{where}: duplicate key {key!r}")
    target[key] = value


def _block_line(block: Any, line: str, where: str) -> None:
    """Append one indented line to the open block: a mapping (``  NAME: v``) or a list of mappings."""
    entry = _MAP_RE.fullmatch(line)
    item = _ITEM_RE.fullmatch(line)
    cont = _ITEM_CONT_RE.fullmatch(line)
    if entry and isinstance(block, dict):
        _put(block, entry.group(1), _scalar(entry.group(2), where), where)
    elif item and isinstance(block, list):
        block.append({item.group(1): _scalar(item.group(2), where)})
    elif cont and isinstance(block, list) and block:
        _put(block[-1], cont.group(1), _scalar(cont.group(2), where), where)
    else:
        raise ValueError(f"{where}: line outside the stack pack grammar")


def parse_stack_pack_yaml(text: str) -> dict[str, Any]:
    """The mapping a strict-grammar pack decodes to, exactly as a YAML safe loader would; ``ValueError`` otherwise."""
    doc: dict[str, Any] = {}
    block: Any = None
    opened: list[str] = []
    for lineno, line in enumerate(text.split("\n"), 1):
        where = f"line {lineno}"
        if not line.strip() or line.startswith("#"):
            continue
        top = _TOP_RE.fullmatch(line)
        if top is None:
            if block is None:
                raise ValueError(f"{where}: line outside the stack pack grammar")
            _block_line(block, line, where)
            continue
        key, rest = top.group(1), top.group(2)
        block = None
        if rest is None:
            block = {} if key == "cache_env" else []
            _put(doc, key, block, where)
            opened.append(key)
        else:
            _put(doc, key, _scalar(rest, where), where)
    for key in opened:
        doc[key] = doc[key] or None  # a bare `key:` with no block lines is YAML null
    return doc


def _ruamel_loader() -> YamlLoader:
    from ruamel.yaml import YAML

    return YAML(typ="safe", pure=True).load


def _pyyaml_loader() -> YamlLoader:
    import yaml

    return yaml.safe_load


def _hermes_loader() -> YamlLoader:
    from hermes_yaml import safe_load

    return safe_load


SAFE_YAML_LOADERS: tuple[Callable[[], YamlLoader], ...] = (_ruamel_loader, _pyyaml_loader, _hermes_loader)


def _yaml_loader() -> YamlLoader:
    """The first installed `SAFE_YAML_LOADERS` loader (never a C loader), else `parse_stack_pack_yaml`."""
    for factory in SAFE_YAML_LOADERS:
        try:
            return factory()
        except ImportError:
            continue
    return parse_stack_pack_yaml


def _exact_keys(raw: Any, keys: tuple[str, ...], what: str) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) != set(keys):
        raise ValueError(f"{what} must be a mapping with exactly the keys {', '.join(keys)}")
    return raw


def _tuple(raw: Any, what: str) -> tuple[Any, ...]:
    if not isinstance(raw, list):
        raise ValueError(f"{what} must be a list")
    return tuple(raw)


def stack_pack_from_document(doc: Any, source: str) -> StackPack:
    """A validated `StackPack` from one decoded pack document (every `PACK_KEYS` key present, nothing else)."""
    raw = _exact_keys(doc, PACK_KEYS, f"stack pack {source}")
    hooks = tuple(
        StackHookDefault(**_exact_keys(h, HOOK_KEYS, f"stack pack {source} default_hooks entry"))
        for h in _tuple(raw["default_hooks"], f"stack pack {source} default_hooks")
    )
    cache_env = raw["cache_env"]
    if not isinstance(cache_env, dict):
        raise ValueError(f"stack pack {source} cache_env must be a mapping")
    return validate_stack_pack(StackPack(
        id=raw["id"], label=raw["label"], stack_tokens=_tuple(raw["stack_tokens"], f"stack pack {source} stack_tokens"),
        manifests=_tuple(raw["manifests"], f"stack pack {source} manifests"), optional_hooks=raw["optional_hooks"],
        default_hooks=hooks, cache_env=cache_env,
        slotted_cache_env=_tuple(raw["slotted_cache_env"], f"stack pack {source} slotted_cache_env"),
        regenerable_dirs=_tuple(raw["regenerable_dirs"], f"stack pack {source} regenerable_dirs"),
        mutation_template=raw["mutation_template"],
        dep_cache=tuple(_dep_tree(t, source) for t in _tuple(raw["dep_cache"], f"stack pack {source} dep_cache")),
        toolkit=tuple(StackToolkitEntry(**_exact_keys(t, TOOLKIT_KEYS, f"stack pack {source} toolkit entry"))
                      for t in _tuple(raw["toolkit"], f"stack pack {source} toolkit")),
    ))


def _dep_tree(raw: Any, source: str) -> StackDepTree:
    what = f"stack pack {source} dep_cache entry"
    tree = _exact_keys(raw, DEP_TREE_KEYS, what)
    return StackDepTree(installer=_tuple(tree["installer"], f"{what} installer"), dir=tree["dir"],
                        lockfiles=_tuple(tree["lockfiles"], f"{what} lockfiles"),
                        probe=_tuple(tree["probe"], f"{what} probe"))


def load_stack_pack(path: Path, load: YamlLoader) -> StackPack:
    """One checked-in pack file, decoded by ``load``; its ``id`` must equal the file stem."""
    data = path.read_bytes()
    if len(data) > MAX_PACK_BYTES:
        raise ValueError(f"stack pack {path.name} exceeds {MAX_PACK_BYTES} bytes")
    pack = stack_pack_from_document(load(data.decode("utf-8")), path.name)
    if pack.id != path.stem:
        raise ValueError(f"stack pack {path.name} declares id {pack.id!r}; expected {path.stem!r}")
    return pack


def load_builtin_stack_packs(load: YamlLoader | None = None) -> tuple[StackPack, ...]:
    """Every `BUILTIN_STACK_PACK_FILES` pack, in order, decoded by ``load`` (default: `_yaml_loader`)."""
    loader = load or _yaml_loader()
    return tuple(load_stack_pack(STACK_PACK_DIR / name, loader) for name in BUILTIN_STACK_PACK_FILES)


def register_builtin_stack_packs() -> None:
    """Register the built-in Stack Packs once; repeating it (a module re-import) is a no-op."""
    for pack in load_builtin_stack_packs():
        STACK_PACK_REGISTRY.register_once(pack.id, pack)
