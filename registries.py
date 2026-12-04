"""Foundation-layer explicit adapter registries (zero I/O, no runtime plugin loaders).

Forge Adapters, Env Runners and the checked-in Stack Packs are registered in code, once, by ``adapters.register_builtin_adapters()``
on package import; there is no entry-point, ``pluggy`` or drop-in-directory discovery. A duplicate id is a programming error and raises.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any, Generic, Iterable, Mapping, Optional, TypeVar

from .ports import EnvRunner, EnvRunnerConfig, ForgeAdapter, StackHookDefault, StackPack as StackPack
from .validators import is_local_only_entry, validate_cache_env, validate_regenerable_dirs
# `harness_profiles` (Pure Core, one consumer) reaches Foundation only through this module, so the Stable
# Dependencies check keeps it at a single efferent component: it imports these names from here.
from .vocabulary import CAPABILITY_CATEGORIES, FORGE_IDS, HOOK_KINDS, QUINT_RUN_COMMAND as QUINT_RUN_COMMAND

T = TypeVar("T")

ADAPTER_ID_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
# Stack pack ids may use `_` (the built-in `js_ts`).
STACK_PACK_ID_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
# Only the two public SaaS hosts identify a forge; any other host is ambiguous (GHES or self-managed GitLab).
KNOWN_FORGE_HOSTS: dict[str, str] = {"github.com": "github", "gitlab.com": "gitlab"}


class UnknownAdapterError(KeyError):
    """No adapter is registered under the requested id."""


class Registry(Generic[T]):
    """An insertion-ordered ``id -> adapter`` map that refuses invalid and duplicate ids."""

    def __init__(self, kind: str, id_re: re.Pattern[str] = ADAPTER_ID_RE) -> None:
        self.kind = kind
        self.id_re = id_re
        self._items: dict[str, T] = {}

    def register(self, item_id: str, adapter: T) -> T:
        if not isinstance(item_id, str) or self.id_re.fullmatch(item_id) is None:
            raise ValueError(f"{self.kind} adapter id must match {self.id_re.pattern}; got {item_id!r}")
        if item_id in self._items:
            raise ValueError(f"duplicate {self.kind} adapter id {item_id!r}")
        self._items[item_id] = adapter
        return adapter

    def register_once(self, item_id: str, adapter: T) -> T:
        """`register`, but a re-registration of the same adapter class (module re-import) returns the existing
        adapter; a different class, or an unequal value record (a dataclass), under a taken id still raises."""
        existing = self._items.get(item_id) if isinstance(item_id, str) else None
        if existing is None:
            return self.register(item_id, adapter)
        if type(existing) is not type(adapter) or (dataclasses.is_dataclass(existing) and existing != adapter):
            raise ValueError(
                f"conflicting {self.kind} adapter for id {item_id!r}: {type(existing).__name__} is registered, "
                f"got {type(adapter).__name__}"
            )
        return existing

    def get(self, item_id: str) -> T:
        try:
            return self._items[item_id]
        except (KeyError, TypeError):
            known = ", ".join(self._items) or "none"
            raise UnknownAdapterError(f"unknown {self.kind} adapter {item_id!r} (registered: {known})") from None

    def has(self, item_id: Any) -> bool:
        return isinstance(item_id, str) and item_id in self._items

    def ids(self) -> tuple[str, ...]:
        return tuple(self._items)

    def items(self) -> tuple[tuple[str, T], ...]:
        return tuple(self._items.items())


FORGE_REGISTRY: Registry[ForgeAdapter] = Registry("forge")
STACK_PACK_REGISTRY: Registry[StackPack] = Registry("stack_pack", id_re=STACK_PACK_ID_RE)
ENV_RUNNER_REGISTRY: Registry[EnvRunner] = Registry("env_runner")

_HOOK_NAME_RE = re.compile(r"[a-z][a-z0-9-]{0,63}")
_CAPABILITY_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_MANIFEST_RE = re.compile(r"\*\.[A-Za-z0-9_.-]{1,64}|[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_MAX_TEXT = 512


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def _is_line(value: Any) -> bool:
    """A non-empty, single-line, printable string of at most `_MAX_TEXT` characters with no surrounding space."""
    return isinstance(value, str) and 0 < len(value) <= _MAX_TEXT and value.isprintable() and value == value.strip()


def _require_tokens(values: Any, pattern: re.Pattern[str], what: str) -> None:
    ok = isinstance(values, tuple) and all(isinstance(v, str) and pattern.fullmatch(v) for v in values)
    _require(ok, f"{what} must be a tuple of strings matching {pattern.pattern}")
    _require(len(set(values)) == len(values), f"{what} must not repeat an entry")


def _validate_stack_hook(hook: Any, pack_id: str) -> None:
    what = f"stack pack {pack_id!r} default hook"
    _require(isinstance(hook, StackHookDefault), f"{what} must be a StackHookDefault")
    _require(isinstance(hook.name, str) and _HOOK_NAME_RE.fullmatch(hook.name) is not None,
             f"{what} name must match {_HOOK_NAME_RE.pattern}")
    _require(hook.kind in HOOK_KINDS, f"{what} kind must be one of {', '.join(HOOK_KINDS)}")
    _require(_is_line(hook.command) and _is_line(hook.description), f"{what} command and description must be "
             f"non-empty single-line strings of at most {_MAX_TEXT} characters")
    _require(hook.category in CAPABILITY_CATEGORIES, f"{what} category must be one of {', '.join(CAPABILITY_CATEGORIES)}")
    _require(isinstance(hook.capability, str) and _CAPABILITY_RE.fullmatch(hook.capability) is not None,
             f"{what} capability must match {_CAPABILITY_RE.pattern}")
    _require(hook.optional is True, f"{what} must be optional (init never runs repository tools)")


def validate_stack_pack(pack: Any) -> StackPack:
    """``pack`` unchanged when it is a well-formed `StackPack`, else ``ValueError``: a `STACK_PACK_ID_RE` id, a
    single-line label, unique token / manifest-name tuples, `default_hooks` exactly on ``optional_hooks`` stacks
    (unique names, known kinds and capability categories, always optional), a safe ``cache_env``, valid
    ``regenerable_dirs`` and an optional single-line ``mutation_template``."""
    _require(isinstance(pack, StackPack), "stack pack must be a StackPack")
    _require(isinstance(pack.id, str) and STACK_PACK_ID_RE.fullmatch(pack.id) is not None,
             f"stack pack id must match {STACK_PACK_ID_RE.pattern}")
    _require(_is_line(pack.label), f"stack pack {pack.id!r} label must be a non-empty single-line string")
    _require_tokens(pack.stack_tokens, STACK_PACK_ID_RE, f"stack pack {pack.id!r} stack_tokens")
    _require_tokens(pack.manifests, _MANIFEST_RE, f"stack pack {pack.id!r} manifests")
    hooks = pack.default_hooks
    _require(isinstance(hooks, tuple), f"stack pack {pack.id!r} default_hooks must be a tuple")
    for hook in hooks:
        _validate_stack_hook(hook, pack.id)
    _require(len({h.name for h in hooks}) == len(hooks), f"stack pack {pack.id!r} repeats a default hook name")
    _require(pack.optional_hooks is (len(hooks) > 0),
             f"stack pack {pack.id!r} declares default_hooks exactly when optional_hooks is true")
    validate_cache_env(pack.cache_env, f"stack pack {pack.id!r} cache_env")
    _require(isinstance(pack.regenerable_dirs, tuple), f"stack pack {pack.id!r} regenerable_dirs must be a tuple")
    validate_regenerable_dirs(list(pack.regenerable_dirs), f"stack pack {pack.id!r} regenerable_dirs")
    _require(pack.mutation_template is None or _is_line(pack.mutation_template),
             f"stack pack {pack.id!r} mutation_template must be null or a non-empty single-line string")
    return pack


def merge_stack_pack_metadata(stack_ids: Iterable[str], manifest: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Effective ``{cache_env, regenerable_dirs}`` of the registered packs ``stack_ids`` plus a Harness ``manifest``.

    Pack ``cache_env`` defaults merge in stack order (the first pack declaring a name wins) and every manifest
    ``cache_env`` entry overrides them; ``regenerable_dirs`` is the sorted union of the manifest's and the packs'.
    A manifest key that is present is validated even when ``null``; an unregistered stack id raises."""
    manifest = manifest or {}
    cache_env: dict[str, str] = {}
    dirs: set[str] = set()
    for pack in (STACK_PACK_REGISTRY.get(s) for s in dict.fromkeys(stack_ids)):
        for key, template in pack.cache_env.items():
            cache_env.setdefault(key, template)
        dirs.update(pack.regenerable_dirs)
    if "cache_env" in manifest:
        cache_env.update(validate_cache_env(manifest["cache_env"]))
    if "regenerable_dirs" in manifest:
        dirs.update(validate_regenerable_dirs(manifest["regenerable_dirs"]))
    return {"cache_env": cache_env, "regenerable_dirs": sorted(dirs)}


def resolve_repo_forge_id(entry: Mapping[str, Any]) -> str:
    """The forge id of a registry entry: its explicit ``forge`` (one of `FORGE_IDS`, else ``ValueError``), or for a
    legacy entry without one, ``local`` when it is local-only (``local_only`` / ``local/`` owner) else ``github``."""
    forge = entry.get("forge") if isinstance(entry, Mapping) else None
    if forge is None:
        return "local" if is_local_only_entry(entry) else "github"
    if not isinstance(forge, str) or forge not in FORGE_IDS:
        raise ValueError(f"forge must be one of {', '.join(FORGE_IDS)}; got {forge!r}")
    return forge


def infer_forge_from_url_host(host: Any) -> Optional[str]:
    """``github`` for ``github.com``, ``gitlab`` for ``gitlab.com`` (with or without a ``:port``); ``None`` for any
    other host so callers fail closed on ambiguous self-hosted URLs instead of guessing."""
    return KNOWN_FORGE_HOSTS.get(host.rsplit(":", 1)[0]) if isinstance(host, str) else None


def validate_runtime_config(value: Any) -> EnvRunnerConfig:
    """The `EnvRunnerConfig` of a Harness ``runtime`` object, validated by its registered `EnvRunner`.

    ``RuntimeError`` when no runner is registered (the package ``__init__`` never ran); ``ValueError`` on a
    non-mapping, a missing / unregistered ``runner`` or a runner returning a config for another runner id."""
    ids = ENV_RUNNER_REGISTRY.ids()
    if not ids:
        raise RuntimeError("no env_runner adapter is registered; import the factonio package first")
    if not isinstance(value, Mapping):
        raise ValueError("runtime must be a mapping with a 'runner' key")
    runner_id = value.get("runner")
    if not isinstance(runner_id, str) or not ENV_RUNNER_REGISTRY.has(runner_id):
        raise ValueError(f"runtime.runner must be one of {', '.join(ids)}")
    config = ENV_RUNNER_REGISTRY.get(runner_id).validate_config(value)
    _require(isinstance(config, EnvRunnerConfig) and config.runner == runner_id,
             f"env_runner adapter {runner_id!r} returned a config for another runner")
    return config
