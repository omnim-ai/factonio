"""Pure-core harness schema: constants, glob matching and hook / probe / manifest validation (no I/O)."""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import math
import os
import posixpath
import re
import stat
from typing import Any, Callable, Collection, Iterable, Mapping, Optional, Sequence, TypeGuard

from ..foundation.registries import (
    merge_stack_pack_metadata, token_stack_ids, validate_report_config, validate_runtime_config,
)
from ..foundation.validators import (
    CACHE_DIR_PLACEHOLDER,
    TOOLKIT_TOOL_RE as TOOLKIT_TOOL_RE,
    validate_cache_env,
    validate_dep_cache,
    validate_container_abs_path,
    validate_full_sha,
    validate_manifest_cache_env,
    validate_regenerable_dirs,
    validate_unit_slug,
)
from ..foundation.vocabulary import (
    DEPRECATED_HOOK_KINDS,
    GAP_IDS,
    HOLDOUT_REDACTED,
    HOOK_KINDS as HOOK_KINDS,
    V4_ONLY_HOOK_KINDS,
    is_utf8_text,
    is_v3_plus_manifest as is_v3_plus_manifest,
    redact_holdout_text,
    scrub_public,
)
from .dep_policy import normalize_dep_cache_receipt, unpruned_trees


HARNESS_DIR_NAME = ".factonio"
VERIFY_MD_NAME = "verify.md"
HARNESS_JSON_NAME = "harness.json"
HARNESS_SCHEMA_VERSION = 4
SUPPORTED_HARNESS_SCHEMA_VERSIONS: tuple[int, ...] = (3, 4)
SUPPORTED_RUNTIME_RUNNERS: tuple[str, ...] = ("host", "mise", "devcontainer")
# Top-level keys only schema v3 may declare; a v3 manifest may declare nothing outside `V3_MANIFEST_KEYS`.
V3_ONLY_MANIFEST_KEYS = frozenset({"runtime", "setup_steps", "watched_files", "cache_env", "regenerable_dirs",
                                   "dep_cache"})
V3_MANIFEST_KEYS = frozenset({
    "schema_version", "repo", "generated_at", "base_commit", "stack", "phases", "feature_map", "hooks",
    "sensitivity_probes", "discovered_surfaces", "setup_timeout", "pure_core_globs", *V3_ONLY_MANIFEST_KEYS,
})
# Top-level keys only schema v4 may declare; a v4 manifest may declare nothing outside `V4_MANIFEST_KEYS`.
V4_SCHEMA_VERSION = 4
V4_ONLY_MANIFEST_KEYS = frozenset({"toolkit", "gap_waivers"})
V4_MANIFEST_KEYS = V3_MANIFEST_KEYS | V4_ONLY_MANIFEST_KEYS
MIGRATE_HINT = "run `hermes factonio harness migrate <repo>`"
LEGACY_V1_SCHEMA_VERSION = 1
# Live schema v2 manifests fail closed; `harness migrate` (`migrate_manifest`) still reads them as input and
# gate-loosening comparison still reads a committed v2 base.
LEGACY_V2_SCHEMA_VERSION = 2
# Live schema v1 manifests and `invariant` hooks fail closed (decision d_878d99b03add); only committed base
# manifests read by gate-loosening comparison may still be v1.
SCHEMA_MIGRATION_HINT = (
    "migrate .factonio/harness.json to schema_version: 2 and replace every `invariant` hook with an explicit "
    "kind (`formal_spec` with covers/sync_commit/bounds/mutation_proof when it models covered files, otherwise "
    "`static_check`)"
)
V1_MIGRATION_HINT = f"{SCHEMA_MIGRATION_HINT}, then {MIGRATE_HINT}"
SCHEMA_V2_RETIRED_ERROR = f"harness.json schema_version 2 is retired (schema_version must be 3 or 4): {MIGRATE_HINT}"
REQUIRED_SECTIONS: tuple[str, ...] = ("Launch", "Doctor", "Drive", "Evidence", "Cleanup")
EXTRA_SECTIONS: tuple[str, ...] = ("Feature Map", "Hooks")
PHASE_KEYS: tuple[str, ...] = tuple(s.lower() for s in REQUIRED_SECTIONS)

MAX_FILE_BYTES = 256 * 1024
MAX_SCAN_FILES = 4000
MAX_DEPTH = 8
MAX_OUTPUT_CHARS = 4000
DEFAULT_HOOK_TIMEOUT = 120
MAX_HOOK_TIMEOUT = 3600
# Opt-in `flake_runs`: run a test hook 2..5 times in sequence and fail it when its outcomes diverge.
MIN_FLAKE_RUNS = 2
MAX_FLAKE_RUNS = 5
FLAKE_RUN_KINDS: tuple[str, ...] = ("property_test", "custom")

SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", HARNESS_DIR_NAME, ".worktrees", "node_modules", ".venv", "venv", "env",
    "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache", ".tox", ".nox", "dist", "build",
    "target", "vendor", ".next", ".nuxt", "coverage", ".cache", "site-packages",
})
# Top-level test directories: their files feed the `tests` feature but never route/CLI discovery.
TEST_DIRS = frozenset({"tests", "test", "spec", "__tests__"})
SCAN_EXTS = frozenset({
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".rb", ".java", ".kt", ".kts",
})
SOURCE_EXTS = SCAN_EXTS | frozenset({
    ".swift", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".cs", ".fs", ".php", ".sh",
    ".vue", ".svelte", ".scala", ".ex", ".exs", ".lua", ".dart",
})
LANG_BY_EXT = {
    ".py": "python", ".js": "node", ".mjs": "node", ".cjs": "node", ".ts": "node", ".tsx": "node",
    ".jsx": "node", ".go": "go", ".rs": "rust", ".rb": "ruby",
    ".java": "jvm", ".kt": "jvm", ".kts": "jvm", ".cs": "dotnet", ".fs": "dotnet", ".php": "php",
    ".ex": "elixir", ".exs": "elixir",
    ".c": "cpp", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".h": "cpp", ".hpp": "cpp",
}
ID_RE = re.compile(r"[^a-z0-9]+")


def validate_ref(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"base_ref must be a non-empty git revision; got {value!r}")
    ref = value.strip()
    if ref.startswith("-") or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in ref):
        raise ValueError(f"base_ref must not start with '-' or contain whitespace/control characters; got {value!r}")
    return ref


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def slug_id(value: str) -> str:
    return ID_RE.sub("-", value.lower()).strip("-") or "root"


def unique_id(base: str, taken: set[str]) -> str:
    fid, n = base, 2
    while fid in taken:
        fid, n = f"{base}-{n}", n + 1
    taken.add(fid)
    return fid


def is_str_list(value: Any, *, non_empty_items: bool = False) -> bool:
    return isinstance(value, list) and all(
        isinstance(v, str) and (v.strip() or not non_empty_items) for v in value
    )


def str_list(value: Any) -> list[str]:
    """The string items of ``value`` when it is a list; ``[]`` for any other type."""
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


# `glob_to_regex` refuses more `*` / `**` / `**/` runs than this: each one is a backtracking point of the regex, so
# `*a*a*a...b` against a long path is a ReDoS. `glob_matches` never needs the cap (see `_nfa_glob_match`).
MAX_GLOB_WILDCARDS = 8
# Globs with at most this many star runs match through the C regex engine (polynomial of this degree at worst).
_REGEX_SAFE_STARS = 2
_GLOB_TOKEN_RE = re.compile(r"\*\*/|\*\*|\*|\?|[^*?]", re.DOTALL)
_GLOB_REGEX = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
_STAR_TOKENS = frozenset({"*", "**", "**/"})


def _merge_stars(prev: str, tok: str) -> Optional[str]:
    """The one star token matching what the adjacent ``prev`` + ``tok`` match (None when they must stay apart)."""
    if prev not in _STAR_TOKENS or tok not in _STAR_TOKENS:
        return None
    if "**" in (prev, tok):
        return "**"
    return prev if prev == tok else None


@functools.lru_cache(maxsize=1024)
def glob_tokens(pattern: str) -> tuple[str, ...]:
    """A glob as `*` / `**` / `**/` / `?` / single-character tokens; a trailing `/` adds `**` (everything below), and
    adjacent star runs collapse into the one token matching the same paths (`***`, `**/**/` and `**/**` included)."""
    pat = pattern.strip()
    if pat.startswith("./"):
        pat = pat[2:]
    out: list[str] = []
    for tok in [*_GLOB_TOKEN_RE.findall(pat), *(["**"] if pat.endswith("/") else [])]:
        merged = _merge_stars(out[-1], tok) if out else None
        if merged is None:
            out.append(tok)
        else:
            out[-1] = merged
    return tuple(out)


def _star_count(tokens: Sequence[str]) -> int:
    return sum(tok in _STAR_TOKENS for tok in tokens)


@functools.lru_cache(maxsize=1024)
def _tokens_regex(tokens: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(r"\A" + "".join(_GLOB_REGEX.get(tok) or re.escape(tok) for tok in tokens) + r"\Z", re.DOTALL)


def validate_glob_pattern(pattern: str, label: str = "glob") -> tuple[str, ...]:
    """The tokens of ``pattern``; more than `MAX_GLOB_WILDCARDS` star runs raise ``ValueError`` (a manifest glob that
    pathological is a schema error, never a silent zero-match)."""
    tokens = glob_tokens(pattern)
    if _star_count(tokens) > MAX_GLOB_WILDCARDS:
        raise ValueError(f"{label} {pattern!r} has more than {MAX_GLOB_WILDCARDS} wildcards")
    return tokens


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """`*` (one segment), `?`, `**` / `**/` (any depth) and a trailing `/` (everything below) as an anchored regex that
    matches newlines like any other character; more than `MAX_GLOB_WILDCARDS` star runs raise ``ValueError``."""
    return _tokens_regex(validate_glob_pattern(pattern))


def _glob_closure(tokens: Sequence[str], states: set[int]) -> set[int]:
    """``states`` plus every state reachable by letting star tokens match nothing (a negative state ``~i`` is inside
    a started `**/` run and has no such shortcut: it must still reach a `/`)."""
    out = set(states)
    for i in sorted(s for s in states if s >= 0):
        while i < len(tokens) and tokens[i] in _STAR_TOKENS:
            i += 1
            out.add(i)
    return out


def _glob_step(tokens: Sequence[str], states: set[int], ch: str) -> set[int]:
    nxt: set[int] = set()
    for state in states:
        i = ~state if state < 0 else state
        tok = tokens[i] if i < len(tokens) else ""
        if tok == "**/":
            nxt.add(~i)
            if ch == "/":
                nxt.add(i + 1)
        elif tok == "**" or (tok == "*" and ch != "/"):
            nxt.add(i)
        elif (tok == "?" and ch != "/") or (tok not in _GLOB_REGEX and tok == ch):
            nxt.add(i + 1)
    return _glob_closure(tokens, nxt)


def _nfa_glob_match(tokens: Sequence[str], path: str) -> bool:
    """Linear-time (path length x glob length) simulation of the glob, never backtracking."""
    states = _glob_closure(tokens, {0})
    for ch in path:
        states = _glob_step(tokens, states, ch)
        if not states:
            return False
    return len(tokens) in states


def glob_matches(pattern: str, rel_path: str) -> bool:
    """True when a POSIX-relative path matches a feature-map glob (`*`, `?`, `**`); never raises and never backtracks
    exponentially: a glob with many star runs is simulated linearly instead of compiled to a regex."""
    tokens = glob_tokens(pattern)
    path = rel_path.replace(os.sep, "/")
    if _star_count(tokens) <= _REGEX_SAFE_STARS:
        return _tokens_regex(tokens).fullmatch(path) is not None
    return _nfa_glob_match(tokens, path)


def any_match(patterns: Iterable[str], rel_path: str) -> bool:
    return any(glob_matches(p, rel_path) for p in patterns)


def pruned_path_filter(skip_dirs: Iterable[str], regenerable_dirs: Iterable[str] = ()) -> Callable[[str], bool]:
    """A predicate over repo-relative paths (every ``/``-separated component before the last is a directory, so
    ``"a/b/"`` names directory ``a/b``): True when a directory component is in ``skip_dirs`` or is a single-segment
    regenerable dir (at any depth), or when the path lies under a nested regenerable dir (anchored at the root)."""
    dirs = tuple(regenerable_dirs)
    nested = tuple(d + "/" for d in dirs if "/" in d)
    names = frozenset(skip_dirs) | {d for d in dirs if "/" not in d}

    def pruned(rel: str) -> bool:
        return not names.isdisjoint(rel.split("/")[:-1]) or rel.startswith(nested)

    return pruned


# Formal invariants may cover the harness's own files (e.g. `.factonio/model.cfg`), so their inventory keeps
# `.factonio/` while every other skipped directory (`.git/`, venvs, build output) stays excluded.
INVARIANT_SKIP_DIRS = SKIP_DIRS - {HARNESS_DIR_NAME}

MAX_WARNED_GLOBS = 5


def unverified_globs_warning(globs: Sequence[str]) -> str:
    shown = ", ".join(f"`{g}`" for g in globs[:MAX_WARNED_GLOBS])
    more = f" (+{len(globs) - MAX_WARNED_GLOBS} more)" if len(globs) > MAX_WARNED_GLOBS else ""
    return (
        f"Repository file scan truncated (MAX_SCAN_FILES={MAX_SCAN_FILES} / MAX_DEPTH={MAX_DEPTH}): skipped the dead "
        f"feature_map glob check (dead_globs / orphaned_globs) for {len(globs)} unverified glob(s): {shown}{more}"
    )


def resolve_dead_globs(
    candidates: Sequence[Mapping[str, str]], *, scan_truncated: bool, verified_complete: bool,
    matched_globs: Iterable[str] = (),
) -> dict[str, Any]:
    """Verdict on feature_map globs that matched nothing in the (possibly truncated) bounded scan.

    ``matched_globs`` were found by a complete secondary inventory and are never dead. A complete inventory
    (``not scan_truncated or verified_complete``) keeps every remaining candidate dead (fail closed); a truncated,
    unverified one reports them as ``unverified`` with a warning instead of a false-positive error.
    """
    matched = set(matched_globs)
    remaining = [dict(c) for c in candidates if c["glob"] not in matched]
    if not scan_truncated or verified_complete:
        return {"dead": remaining, "unverified": [], "scan_truncated": bool(scan_truncated), "warnings": []}
    globs = sorted({c["glob"] for c in remaining})
    return {
        "dead": [], "unverified": remaining, "scan_truncated": True,
        "warnings": [unverified_globs_warning(globs)] if globs else [],
    }


def validate_command(command: Any, label: str) -> Any:
    if isinstance(command, str):
        if not command.strip():
            raise ValueError(f"{label} must be non-empty")
        return command.strip()
    if isinstance(command, list) and command and all(isinstance(c, str) and c for c in command):
        return list(command)
    raise ValueError(f"{label} must be a non-empty string or argv list")


def validate_hook_command(command: Any, idx: int) -> Any:
    return validate_command(command, f"hooks[{idx}].command")


def deprecated_kind_error(label: str, kind: str) -> str:
    return f"{label}.kind {kind!r} is deprecated in schema v2: {SCHEMA_MIGRATION_HINT}"


def validate_hook_kind(raw: dict[str, Any], idx: int) -> str:
    raw_kind = str(raw.get("kind") or "custom")
    kind = raw_kind.strip()
    if kind in DEPRECATED_HOOK_KINDS:
        raise ValueError(deprecated_kind_error(f"hooks[{idx}]", kind))
    # Gate selectors compare the raw kind, so a padded kind would validate yet silently skip its gate.
    if kind not in HOOK_KINDS or raw_kind != kind:
        raise ValueError(f"hooks[{idx}].kind must be one of {', '.join(HOOK_KINDS)}; got {kind!r}")
    return kind


def _parse_hooks_input(hooks: Any) -> list[Any]:
    """``hooks`` as a list: ``None`` is empty and a string is parsed as a JSON list."""
    if hooks is None:
        return []
    if isinstance(hooks, str):
        try:
            hooks = json.loads(hooks)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"hooks must be a JSON list of objects: {exc}") from exc
    if not isinstance(hooks, list):
        raise ValueError("hooks must be a list of {name, kind, command, optional} objects")
    return hooks


def parse_hooks_list(hooks: Any) -> list[Any]:
    """`_parse_hooks_input` for readers that must see the hooks `validate_hooks` accepts (a JSON-string list
    included): ``[]`` when unparseable or not a list (`validate_hooks` reports that error itself)."""
    try:
        return _parse_hooks_input(hooks)
    except ValueError:
        return []


def _validate_single_hook(raw: Any, idx: int, seen: set[str]) -> dict[str, Any]:
    """One normalized hook entry; ``seen`` holds the names of the entries validated before it."""
    if not isinstance(raw, dict):
        raise ValueError(f"hooks[{idx}] must be an object")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError(f"hooks[{idx}].name is required")
    if name in seen:
        raise ValueError(f"duplicate hook name {name!r}")
    kind = validate_hook_kind(raw, idx)
    command = validate_hook_command(raw.get("command"), idx)
    hook: dict[str, Any] = {"name": name, "kind": kind, "command": command,
                            "optional": _hook_flag(raw, idx, "optional")}
    if raw.get("timeout") is not None:
        try:
            hook["timeout"] = validate_timeout(raw["timeout"])
        except ValueError:
            raise ValueError(f"hooks[{idx}].timeout must be an integer from 1 to {MAX_HOOK_TIMEOUT} (seconds)") from None
    if raw.get("description"):
        hook["description"] = str(raw["description"])
    if _hook_flag(raw, idx, "exclusive"):  # an explicit `false` normalizes away: such hooks stay byte-identical
        hook["exclusive"] = True
    reject_unknown_hook_keys(raw, f"hooks[{idx}] ({name})")
    hook.update(validate_hook_metadata(raw, kind, f"hooks[{idx}] ({name})"))
    if "report" in raw:
        hook["report"] = validate_hook_report(raw["report"], kind, f"hooks[{idx}] ({name})")
    return hook


def _hook_flag(raw: Mapping[Any, Any], idx: int, key: str) -> bool:
    """``raw[key]`` (default ``False``); ``ValueError`` naming ``hooks[<idx>].<key>`` unless it is a boolean."""
    value = raw.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"hooks[{idx}].{key} must be a boolean")
    return value


def reject_unknown_hook_keys(raw: Mapping[Any, Any], label: str) -> None:
    """``ValueError`` naming every key of ``raw`` outside `HOOK_KEYS`: never silently drop an unsupported gate."""
    unknown = sorted(repr(key) for key in raw if key not in HOOK_KEYS)
    if unknown:
        raise ValueError(f"{label} has unknown key(s) {', '.join(unknown)}; allowed: {', '.join(HOOK_KEYS)} "
                         "(this Factonio version does not support them)")


def validate_hook_report(value: Any, kind: str, label: str) -> dict[str, Any]:
    """The canonical ``report`` of a ``kind`` hook (`registries.validate_report_config`, defaults filled); an explicit
    ``null``, a non-object or any invalid config raises ``ValueError``."""
    if not isinstance(value, dict):
        raise ValueError(f"{label}.report must be an object with parser, path and optional thresholds")
    try:
        return validate_report_config(value, hook_kind=kind).to_dict()
    except ValueError as exc:
        raise ValueError(f"{label}.report is invalid: {exc}") from None


def _claim_report_path(hook: dict[str, Any], owners: dict[str, str]) -> None:
    """Record ``hook``'s report path in ``owners`` (casefolded: one file on a case-insensitive filesystem), raising
    ``ValueError`` when another hook already declared it."""
    report = hook.get("report")
    if report is None:
        return
    key = report["path"].casefold()
    if key in owners:
        raise ValueError(f"hooks {owners[key]!r} and {hook['name']!r} share report.path {report['path']!r}")
    owners[key] = hook["name"]


def validate_hooks(hooks: Any) -> list[dict[str, Any]]:
    """Validate and normalize hook declarations; raises ``ValueError`` on any invalid entry or a report path that
    two hooks share."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    report_paths: dict[str, str] = {}
    for idx, raw in enumerate(_parse_hooks_input(hooks)):
        hook = _validate_single_hook(raw, idx, seen)
        seen.add(hook["name"])
        _claim_report_path(hook, report_paths)
        out.append(hook)
    return out


def hook_report_version_errors(manifest: Any, hooks: Any, label: str = "hooks") -> list[str]:
    """One error per `V3_ONLY_HOOK_KEYS` / `FLAKE_META_KEYS` key a hook of ``hooks`` declares unless ``manifest`` is a
    schema-v3+ harness.json (a v2, unsupported or absent manifest never runs a report gate, schedules an exclusive
    hook nor repeats a flaky one), then the `reserved_kind_version_errors`."""
    report_errors = [] if is_v3_plus_manifest(manifest) else [
        f"{label}[{idx}].{key} requires a schema_version 3 harness.json ({MIGRATE_HINT})"
        for idx, hook in enumerate(parse_hooks_list(hooks)) if isinstance(hook, dict)
        for key in (*V3_ONLY_HOOK_KEYS, *FLAKE_META_KEYS) if key in hook]
    return report_errors + reserved_kind_version_errors(manifest, hooks, label)


def reserved_kind_version_errors(manifest: Any, hooks: Any, label: str = "hooks") -> list[str]:
    """One error per hook of ``hooks`` whose ``kind`` is a `V4_ONLY_HOOK_KINDS` kind unless ``manifest`` is a
    schema-v4 harness.json (a v2/v3, unsupported or absent manifest, i.e. a verify.md-only Harness, never runs one)."""
    version = manifest.get("schema_version") if isinstance(manifest, Mapping) else None
    if type(version) is int and version == V4_SCHEMA_VERSION:
        return []
    return [f"{label}[{idx}].kind {hook['kind']!r} requires a schema_version 4 harness.json"
            for idx, hook in enumerate(parse_hooks_list(hooks))
            if isinstance(hook, dict) and isinstance(hook.get("kind"), str) and hook["kind"] in V4_ONLY_HOOK_KINDS]


# Per-kind hook metadata: `formal_spec` hooks require all four FORMAL_SPEC_META_KEYS; `visual_diff` hooks may
# declare frozen baselines and a declarative threshold. Each key is rejected on every other kind.
FORMAL_SPEC_META_KEYS: tuple[str, ...] = ("covers", "sync_commit", "bounds", "mutation_proof")
# Optional `formal_spec` metadata: the repo-relative trace config replayed by `harness verify-trace`.
FORMAL_SPEC_OPTIONAL_META_KEYS: tuple[str, ...] = ("trace_config",)
# Optional squash-safe `covered_content_digest` of the covered files (when set, it alone decides freshness). Unlike
# `trace_config` it is not explicit-null metadata: `null` means absent, i.e. the stricter `sync_commit` contract.
FORMAL_SPEC_DIGEST_META_KEYS: tuple[str, ...] = ("covered_sha256",)
VISUAL_META_KEYS: tuple[str, ...] = ("baseline_paths", "frozen_baseline", "max_diff")
# `code_health` hooks may declare CRAP / clone thresholds and their changed-file scope (exported as FACTONIO_*).
CODE_HEALTH_META_KEYS: tuple[str, ...] = ("max_crap", "max_clone_percent", "changed_only")
# `mutation` hooks may declare a mutant manifest, a kill-rate floor, a mutant budget and the changed-file scope.
MUTATION_META_KEYS: tuple[str, ...] = ("manifest_path", "min_kill_rate", "max_mutants", "changed_only")
# `property_test` / `custom` hooks may declare `flake_runs` (`FLAKE_RUN_KINDS`); like `report`, it is schema-v3 only.
FLAKE_META_KEYS: tuple[str, ...] = ("flake_runs",)
HOOK_META_KEYS: tuple[str, ...] = tuple(dict.fromkeys(
    (*FORMAL_SPEC_META_KEYS, *FORMAL_SPEC_OPTIONAL_META_KEYS, *FORMAL_SPEC_DIGEST_META_KEYS, *VISUAL_META_KEYS,
     *CODE_HEALTH_META_KEYS, *MUTATION_META_KEYS, *FLAKE_META_KEYS)))
# Hook keys only a schema-v3 harness.json may declare (`hook_report_version_errors`); `exclusive` is a scheduling hint
# (`runtime.hook_schedule`), outside the approval digest and gate-loosening checks.
V3_ONLY_HOOK_KEYS: tuple[str, ...] = ("report", "exclusive")
# Every key a hook may declare: any other key is rejected rather than silently dropped, so a gate a newer Factonio
# adds (like `report`) can never run ungated on a version that does not know it.
HOOK_KEYS: tuple[str, ...] = ("name", "kind", "command", "optional", "timeout", "description", *V3_ONLY_HOOK_KEYS,
                              *HOOK_META_KEYS)
META_OWNERS: dict[str, tuple[str, ...]] = {
    **{k: ("formal_spec",) for k in (*FORMAL_SPEC_META_KEYS, *FORMAL_SPEC_OPTIONAL_META_KEYS,
                                     *FORMAL_SPEC_DIGEST_META_KEYS)},
    **{k: ("visual_diff",) for k in VISUAL_META_KEYS},
    **{k: ("code_health",) for k in CODE_HEALTH_META_KEYS}, **{k: ("mutation",) for k in MUTATION_META_KEYS},
    "changed_only": ("code_health", "mutation"), **{k: FLAKE_RUN_KINDS for k in FLAKE_META_KEYS},
}
# Metadata whose explicit `null` reaches its validator instead of reading as absent (`flake_runs: null` fails).
EXPLICIT_NULL_META = frozenset({"max_diff", *FORMAL_SPEC_OPTIONAL_META_KEYS, *CODE_HEALTH_META_KEYS,
                                 *MUTATION_META_KEYS, *FLAKE_META_KEYS})
MUTATION_PROOF_KEYS: tuple[str, ...] = ("command", "verified_commit", "verified_at", "exit_code")


def glob_list(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(f"{label} must be a non-empty list of non-empty glob strings; got {value!r}")
    for v in value:
        validate_glob_pattern(v, label)
    return [v.strip() for v in value]


def unnormalized_repo_glob(glob: str) -> bool:
    """Whether a `baseline_paths` / `covers` / `watch_paths` glob is not a normalized repo-relative POSIX path: a
    leading `/`, a backslash, or an empty, `.` or `..` component (`alias/../snapshots/home.png` names no committed
    blob, so protecting it would silently protect nothing). A single trailing `/` (directory glob) is allowed."""
    pat = glob.strip()
    if not pat or pat.startswith("/") or "\\" in pat:
        return True
    return any(part in ("", ".", "..") for part in (pat[:-1] if pat.endswith("/") else pat).split("/"))


def repo_glob_list(value: Any, label: str) -> list[str]:
    globs = glob_list(value, label)
    bad = [g for g in globs if unnormalized_repo_glob(g)]
    if bad:
        raise ValueError(
            f"{label} must be normalized repo-relative paths/globs without a leading '/', "
            f"backslashes, empty, '.' or '..' segments; got {bad!r}"
        )
    return globs


def valid_max_diff(value: Any) -> TypeGuard[int | float]:
    """Whether ``value`` is a real finite non-negative int/float (never a bool, string or None)."""
    return finite_number(value) and value >= 0


def finite_number(value: Any) -> bool:
    """A real finite int/float (never a bool, string or None)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    # Only floats can be non-finite; `math.isfinite` on a huge JSON int raises OverflowError.
    return not (isinstance(value, float) and not math.isfinite(value))


def valid_percent(value: Any) -> TypeGuard[int | float]:
    """A real finite int/float percentage in ``[0, 100]`` (shared by validation and gate-loosening)."""
    return finite_number(value) and 0 <= value <= 100


def positive_int(value: Any) -> TypeGuard[int]:
    return type(value) is int and value > 0


def valid_positive_number(value: Any) -> TypeGuard[int | float]:
    return finite_number(value) and value > 0


def validate_bool_meta(present: dict[str, Any], key: str, label: str) -> dict[str, Any]:
    if key not in present:
        return {}
    if not isinstance(present[key], bool):
        raise ValueError(f"{label}.{key} must be a boolean; got {present[key]!r}")
    return {key: present[key]}


def validate_code_health_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if "max_crap" in present:
        if not valid_positive_number(present["max_crap"]):
            raise ValueError(f"{label}.max_crap must be a finite positive number; got {present['max_crap']!r}")
        meta["max_crap"] = present["max_crap"]
    if "max_clone_percent" in present:
        value = present["max_clone_percent"]
        if not valid_percent(value):
            raise ValueError(f"{label}.max_clone_percent must be a finite number in [0, 100]; got {value!r}")
        meta["max_clone_percent"] = value
    return {**meta, **validate_bool_meta(present, "changed_only", label)}


PATH_FORBIDDEN_CHARS = frozenset("\\*?[]`\x00\n\r")


def validate_repo_file_path(value: Any, label: str) -> str:
    """A normalized repo-relative POSIX file path (never a glob): no leading/trailing `/`, backslash, empty, `.`
    or `..` segment, glob metacharacter, newline, NUL, backtick, or whitespace other than inner single spaces."""
    if not isinstance(value, str) or not value or value.startswith("/") or value.endswith("/"):
        raise ValueError(f"{label} must be a non-empty repo-relative file path; got {value!r}")
    segments = value.split("/")
    bad_char = any(ch in PATH_FORBIDDEN_CHARS or (ch.isspace() and ch != " ") for ch in value)
    bad_segment = any(seg in ("", ".", "..") or seg != seg.strip() or "  " in seg for seg in segments)
    if bad_char or bad_segment:
        raise ValueError(
            f"{label} must be a normalized repo-relative POSIX path without backslashes, glob characters, "
            f"empty, '.' or '..' segments, newlines, NUL, backticks or stray whitespace; got {value!r}"
        )
    return value


def validate_mutation_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if "manifest_path" in present:
        meta["manifest_path"] = validate_repo_file_path(present["manifest_path"], f"{label}.manifest_path")
    if "min_kill_rate" in present:
        value = present["min_kill_rate"]
        if not valid_percent(value):
            raise ValueError(f"{label}.min_kill_rate must be a finite number in [0, 100]; got {value!r}")
        meta["min_kill_rate"] = value
    if "max_mutants" in present:
        value = present["max_mutants"]
        if not positive_int(value):
            raise ValueError(f"{label}.max_mutants must be a positive integer; got {value!r}")
        meta["max_mutants"] = value
    return {**meta, **validate_bool_meta(present, "changed_only", label)}


def validate_bounds(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ch in value for ch in "\n\r\x00`"):
        raise ValueError(
            f"{label} must be a non-empty single-line string without newlines, NUL or backticks; got {value!r}"
        )
    return value.strip()


def md_json_argv(text: str) -> Optional[list[Any]]:
    """The JSON array a `verify.md` ``mutation_proof`` code span spells, else None (a shell string)."""
    if not text.strip().startswith("["):
        return None
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, list) else None


def validate_mutation_command(command: Any, label: str) -> Any:
    """A `mutation_proof.command` must round-trip losslessly through `verify.md`: argv lists render as a JSON
    array, strings verbatim, so neither may hold a newline, NUL or backtick, and a string may not be a JSON array."""
    cmd = validate_command(command, label)
    words = cmd if isinstance(cmd, list) else [cmd]
    if any(ch in w for w in words for ch in "\n\r\x00`"):
        raise ValueError(f"{label} must not contain newlines, NUL or backticks (verify.md code span); got {cmd!r}")
    if isinstance(cmd, str) and md_json_argv(cmd) is not None:
        raise ValueError(f"{label} string is a JSON array, which verify.md reads as an argv list; got {cmd!r}")
    return cmd


def validate_mutation_proof(value: Any, label: str) -> dict[str, Any]:
    """`{command, verified_commit?, verified_at?, exit_code?}`: the command must fail when the model is mutated."""
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object with a `command`; got {value!r}")
    unknown = sorted(str(k) for k in value if k not in MUTATION_PROOF_KEYS)
    if unknown:
        raise ValueError(f"{label} has unknown key(s) {unknown!r}; allowed: {', '.join(MUTATION_PROOF_KEYS)}")
    if "command" not in value:
        raise ValueError(f"{label}.command is required")
    proof: dict[str, Any] = {"command": validate_mutation_command(value["command"], f"{label}.command")}
    if "verified_commit" in value:
        proof["verified_commit"] = validate_full_sha(value["verified_commit"], f"{label}.verified_commit")
    if "verified_at" in value:
        stamp = value["verified_at"]
        if not isinstance(stamp, str) or not stamp.strip():
            raise ValueError(f"{label}.verified_at must be a non-empty string; got {stamp!r}")
        proof["verified_at"] = stamp.strip()
    if "exit_code" in value:
        code = value["exit_code"]
        if isinstance(code, bool) or not isinstance(code, int) or code == 0:
            raise ValueError(f"{label}.exit_code must be a nonzero integer (the mutated model must fail); got {code!r}")
        proof["exit_code"] = code
    return proof


def validate_formal_spec_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    missing = [k for k in FORMAL_SPEC_META_KEYS if k not in present]
    if missing:
        raise ValueError(f"{label}: `formal_spec` hooks require {', '.join(FORMAL_SPEC_META_KEYS)}; missing "
                         f"{', '.join(missing)}")
    meta = {
        "covers": repo_glob_list(present["covers"], f"{label}.covers"),
        "sync_commit": validate_full_sha(present["sync_commit"], f"{label}.sync_commit"),
        "bounds": validate_bounds(present["bounds"], f"{label}.bounds"),
        "mutation_proof": validate_mutation_proof(present["mutation_proof"], f"{label}.mutation_proof"),
    }
    if "trace_config" in present:
        meta["trace_config"] = validate_repo_file_path(present["trace_config"], f"{label}.trace_config")
    if "covered_sha256" in present:
        digest = present["covered_sha256"]
        if not isinstance(digest, str) or not COVERED_SHA256_RE.fullmatch(digest):
            raise ValueError(f"{label}.covered_sha256 must be 64 lowercase hex characters (the covered-content "
                             f"digest); got {digest!r}")
        meta["covered_sha256"] = digest
    return meta


COVERED_SHA256_RE = re.compile(r"[0-9a-f]{64}", re.ASCII)
COVERED_FILE_MODES = frozenset({"100644", "100755", "120000"})


def covered_file_mode(st_mode: int) -> Optional[str]:
    """The git file mode of a covered path's `lstat` mode: `120000` symlink, `100755` when the owner exec bit is
    set, else `100644`; None for anything else (directory, FIFO, device, socket)."""
    if stat.S_ISLNK(st_mode):
        return "120000"
    if stat.S_ISREG(st_mode):
        return "100755" if st_mode & stat.S_IXUSR else "100644"
    return None


def covered_content_digest(entries: Iterable[tuple[str, str, str]]) -> Optional[str]:
    """The canonical `covered_sha256` of ``(path, mode, sha256hex(content))`` entries (a symlink's content is its
    target bytes): sha256 over ``path NUL mode NUL content-sha256 LF`` per entry, sorted by the path's UTF-8
    bytes. None (fail closed) when any mode is not 100644/100755/120000 or a content hash is malformed."""
    lines: list[tuple[bytes, bytes]] = []
    for path, mode, content_sha in entries:
        if mode not in COVERED_FILE_MODES or not COVERED_SHA256_RE.fullmatch(content_sha):
            return None
        raw = path.encode("utf-8", "surrogateescape")
        lines.append((raw, raw + b"\0" + mode.encode() + b"\0" + content_sha.encode() + b"\n"))
    return hashlib.sha256(b"".join(line for _, line in sorted(lines))).hexdigest()


def covered_digest_fresh(declared: Any, live: Optional[str]) -> bool:
    """A `covered_sha256` spec is fresh iff the live digest was computed and equals the declared one."""
    return live is not None and live == declared


def validate_visual_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if "baseline_paths" in present:
        meta["baseline_paths"] = repo_glob_list(present["baseline_paths"], f"{label}.baseline_paths")
    if "frozen_baseline" in present:
        if not isinstance(present["frozen_baseline"], bool):
            raise ValueError(f"{label}.frozen_baseline must be a boolean")
        meta["frozen_baseline"] = present["frozen_baseline"]
    elif "baseline_paths" in meta:
        meta["frozen_baseline"] = True
    if "max_diff" in present:
        if not valid_max_diff(present["max_diff"]):
            raise ValueError(f"{label}.max_diff must be a finite non-negative number; got {present['max_diff']!r}")
        meta["max_diff"] = present["max_diff"]
    return meta


def validate_hook_metadata(raw: dict[str, Any], kind: str, label: str) -> dict[str, Any]:
    """Normalize the kind-specific metadata of one hook; ``ValueError`` on misuse."""
    present = {k: raw[k] for k in HOOK_META_KEYS if raw.get(k) is not None or (k in EXPLICIT_NULL_META and k in raw)}
    for key in present:
        if kind not in META_OWNERS[key]:
            owners = " / ".join(f"`{k}`" for k in META_OWNERS[key])
            raise ValueError(f"{label}.{key} is only allowed on {owners} hooks; got kind {kind!r}")
    if kind == "formal_spec":
        return validate_formal_spec_meta(present, label)
    if kind == "code_health":
        return validate_code_health_meta(present, label)
    if kind == "mutation":
        return validate_mutation_meta(present, label)
    return {**validate_visual_meta(present, label), **validate_flake_runs_meta(present, label)}


def valid_flake_runs(value: Any) -> TypeGuard[int]:
    """A real ``int`` (never ``bool``) in ``[MIN_FLAKE_RUNS, MAX_FLAKE_RUNS]``."""
    return type(value) is int and MIN_FLAKE_RUNS <= value <= MAX_FLAKE_RUNS


def validate_flake_runs_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    """``{"flake_runs": n}`` when declared (``{}`` otherwise); ``ValueError`` unless it is `valid_flake_runs`."""
    if "flake_runs" not in present:
        return {}
    if not valid_flake_runs(present["flake_runs"]):
        raise ValueError(f"{label}.flake_runs must be an integer from {MIN_FLAKE_RUNS} to {MAX_FLAKE_RUNS}; "
                         f"got {present['flake_runs']!r}")
    return {"flake_runs": present["flake_runs"]}


def fmt_cmd(command: Any) -> str:
    return " ".join(command) if isinstance(command, list) else str(command)


def str_feature_map(manifest: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    fmap = (manifest or {}).get("feature_map")
    return [f for f in fmap if isinstance(f, dict)] if isinstance(fmap, list) else []


def validate_timeout(timeout: Any) -> int:
    """A real ``int`` (never ``bool``) number of seconds in ``[1, MAX_HOOK_TIMEOUT]``."""
    if type(timeout) is not int or not 1 <= timeout <= MAX_HOOK_TIMEOUT:
        raise ValueError(f"timeout must be an integer from 1 to {MAX_HOOK_TIMEOUT} (seconds); got {timeout!r}")
    return timeout


DEFAULT_SETUP_TIMEOUT = 300
MAX_SETUP_TIMEOUT = 1800
SETUP_STATUSES: tuple[str, ...] = ("skipped", "pass", "fail")


def _validate_argv(value: Any, label: str) -> list[str]:
    """A non-empty argv kept verbatim (never stripped or lowercased): run with ``shell=False``, so it is never
    parsed as shell grammar."""
    if not isinstance(value, list) or not value:
        raise ValueError(f"{label} must be a non-empty list of strings (an argv); got {value!r}")
    for idx, item in enumerate(value):
        if not isinstance(item, str) or not item.strip() or "\x00" in item:
            raise ValueError(f"{label}[{idx}] must be a non-blank string without NUL bytes; got {item!r}")
        if not is_utf8_text(item):
            raise ValueError(f"{label}[{idx}] must be valid UTF-8 text (no lone surrogates); got {item!r}")
    return list(value)


def validate_setup_command(value: Any) -> list[str]:
    """The schema-v2 opt-in Mechanical Verification ``setup_command`` argv (`_validate_argv`)."""
    return _validate_argv(value, "setup_command")


def validate_setup_timeout(value: Any) -> int | float:
    if not valid_positive_number(value) or value > MAX_SETUP_TIMEOUT:
        raise ValueError(f"setup_timeout must be a finite positive number of seconds <= {MAX_SETUP_TIMEOUT}; "
                         f"got {value!r}")
    return value


def setup_command_errors(manifest: dict[str, Any]) -> list[str]:
    """Schema errors of the optional top-level ``setup_command`` / ``setup_timeout`` (an explicit null fails)."""
    errors: list[str] = []
    for key, validate in (("setup_command", validate_setup_command), ("setup_timeout", validate_setup_timeout)):
        if key in manifest:
            try:
                validate(manifest[key])
            except ValueError as exc:
                errors.append(f"harness.json {exc}")
    return errors


MAX_SETUP_STEPS = 32
MAX_WATCHED_FILES = 256
SETUP_STEP_KEYS = frozenset({"cwd", "argv"})
# `.git` and the harness itself are guarded by gate loosening; never a setup cwd or a watched_files pattern.
_PROTECTED_TOP_DIRS = frozenset({".git", HARNESS_DIR_NAME})


def validate_setup_cwd(value: Any, label: str) -> str:
    """``"."`` (the Repository root) or a normalized repo-relative directory outside ``.git`` / ``.factonio``."""
    if value == ".":
        return value
    try:
        cwd = validate_repo_file_path(value, label)
    except ValueError:
        cwd = None
    if cwd is None or cwd.split("/")[0] in _PROTECTED_TOP_DIRS:
        raise ValueError(f"{label} must be '.' or a normalized repo-relative directory outside .git and "
                         f"{HARNESS_DIR_NAME} (no '..', globs, backslashes or a leading/trailing '/'); got {value!r}")
    return cwd


def validate_setup_steps(value: Any) -> list[dict[str, Any]]:
    """The schema-v3 ``setup_steps``: 0..`MAX_SETUP_STEPS` objects of exactly ``{cwd, argv}`` (an argv list, never a
    shell string), returned in order with fresh copies; ``[]`` declares no setup, like an omitted key."""
    if not isinstance(value, list) or len(value) > MAX_SETUP_STEPS:
        raise ValueError(f"setup_steps must be a list of at most {MAX_SETUP_STEPS} {{cwd, argv}} objects; "
                         f"got {value!r}")
    steps: list[dict[str, Any]] = []
    for idx, step in enumerate(value):
        label = f"setup_steps[{idx}]"
        if not isinstance(step, dict) or set(step) != SETUP_STEP_KEYS:
            raise ValueError(f"{label} must be an object with exactly `cwd` and `argv` (an argv list, never a shell "
                             f"string); got {step!r}")
        steps.append({"cwd": validate_setup_cwd(step["cwd"], f"{label}.cwd"),
                      "argv": _validate_argv(step["argv"], f"{label}.argv")})
    return steps


def validate_runtime(value: Any) -> dict[str, Any]:
    """The canonical ``runtime`` object of a registered runner (`registries.validate_runtime_config`): an unknown
    runner, unknown key, wrong type or invalid runner option (``null`` / non-object included) fails closed."""
    return validate_runtime_config(value).to_dict()


def protected_top_dir_globs(globs: Iterable[str]) -> list[str]:
    """The ``globs`` whose first path segment is ``.git`` or ``.factonio`` (guarded by gate loosening, so never a
    watched file nor a waived path)."""
    return [g for g in globs if g.split("/")[0] in _PROTECTED_TOP_DIRS]


def validate_watched_files(value: Any) -> list[str]:
    """1..`MAX_WATCHED_FILES` normalized repo-relative path / glob patterns outside ``.git`` and ``.factonio``."""
    globs = repo_glob_list(value, "watched_files")
    if len(globs) > MAX_WATCHED_FILES:
        raise ValueError(f"watched_files must declare at most {MAX_WATCHED_FILES} patterns")
    protected = protected_top_dir_globs(globs)
    if protected:
        raise ValueError(f"watched_files must not name .git or {HARNESS_DIR_NAME} (gate loosening already guards "
                         f"them); got {protected!r}")
    return globs


TOOLKIT_LIST_KEYS: tuple[str, ...] = ("adopted", "recommended")


def _toolkit_tools(value: Any, label: str) -> list[str]:
    if (not isinstance(value, list) or not value
            or not all(isinstance(t, str) and TOOLKIT_TOOL_RE.fullmatch(t) for t in value)):
        raise ValueError(f"{label} must be a non-empty list of tool ids matching ^[a-z0-9][a-z0-9_.-]{{0,63}}$; "
                         f"got {value!r}")
    if value != sorted(set(value)):
        raise ValueError(f"{label} must be strictly ascending (sorted, no duplicates); got {value!r}")
    return list(value)


def validate_toolkit(value: Any, stack_ids: Collection[str]) -> dict[str, dict[str, list[str]]]:
    """The schema-v4 ``toolkit`` (non-gating metadata): a non-empty object keyed by effective Stack Pack ids
    (``stack_ids``), each ``{adopted?, recommended?}`` (at least one) of non-empty, strictly ascending tool-id lists,
    with no tool both adopted and recommended for one stack; ``ValueError`` (``toolkit ...``) otherwise."""
    if not isinstance(value, dict) or not value:
        raise ValueError(f"toolkit must be a non-empty object keyed by Stack Pack id; got {value!r}")
    out: dict[str, dict[str, list[str]]] = {}
    for stack, entry in value.items():
        label = f"toolkit[{stack!r}]"
        if not isinstance(stack, str) or stack not in stack_ids:
            raise ValueError(f"{label} is not an effective Stack Pack id of `stack` (one of {sorted(stack_ids)!r})")
        if not isinstance(entry, dict) or not entry or not set(entry) <= set(TOOLKIT_LIST_KEYS):
            raise ValueError(f"{label} must be an object with only `adopted` and/or `recommended` (at least one); "
                             f"got {entry!r}")
        lists = {key: _toolkit_tools(entry[key], f"{label}.{key}") for key in TOOLKIT_LIST_KEYS if key in entry}
        both = sorted(set(lists.get("adopted", ())) & set(lists.get("recommended", ())))
        if both:
            raise ValueError(f"{label} lists tool(s) {both!r} as both adopted and recommended")
        out[stack] = lists
    return out


MAX_GAP_WAIVERS = 64
MAX_GAP_WAIVER_PATHS = 32
MAX_GAP_WAIVER_REASON_CHARS = 500
GAP_WAIVER_KEYS: tuple[str, ...] = ("gap", "reason", "stack", "paths")


def _gap_waiver_reason(value: Any, label: str) -> str:
    if (not is_utf8_text(value) or not 1 <= len(value) <= MAX_GAP_WAIVER_REASON_CHARS or value != value.strip()
            or not value.isprintable()):
        raise ValueError(f"{label}.reason must be 1 to {MAX_GAP_WAIVER_REASON_CHARS} printable characters without "
                         "leading/trailing whitespace or control/format characters")
    return value


def _gap_waiver_paths(value: Any, label: str) -> list[str]:
    if isinstance(value, list) and len(value) > MAX_GAP_WAIVER_PATHS:
        raise ValueError(f"{label}.paths must declare at most {MAX_GAP_WAIVER_PATHS} globs")
    globs = repo_glob_list(value, f"{label}.paths")
    if globs != value or len(set(globs)) != len(globs):
        raise ValueError(f"{label}.paths must be unique globs without leading/trailing whitespace; got {value!r}")
    protected = protected_top_dir_globs(globs)
    if protected:
        raise ValueError(f"{label}.paths must not name .git or {HARNESS_DIR_NAME}; got {protected!r}")
    return globs


def _validate_gap_waiver(raw: Any, idx: int, stack_ids: Collection[str]) -> dict[str, Any]:
    label = f"gap_waivers[{idx}]"
    if not isinstance(raw, dict) or not {"gap", "reason"} <= set(raw) or not set(raw) <= set(GAP_WAIVER_KEYS):
        raise ValueError(f"{label} must be an object with `gap` and `reason` and optional `stack` / `paths` only")
    if not isinstance(raw["gap"], str) or raw["gap"] not in GAP_IDS:
        raise ValueError(f"{label}.gap must be one of {', '.join(GAP_IDS)}")
    waiver: dict[str, Any] = {"gap": raw["gap"], "reason": _gap_waiver_reason(raw["reason"], label)}
    if "stack" in raw:
        if not isinstance(raw["stack"], str) or raw["stack"] not in stack_ids:
            raise ValueError(f"{label}.stack must be an effective Stack Pack id of `stack` "
                             f"(one of {sorted(stack_ids)!r})")
        waiver["stack"] = raw["stack"]
    if "paths" in raw:
        waiver["paths"] = _gap_waiver_paths(raw["paths"], label)
    return waiver


def gap_waiver_label(waiver: Mapping[str, Any]) -> str:
    """``<gap>`` for an all-stacks waiver, ``<gap>@<stack>`` for a stack-scoped one."""
    return f"{waiver['gap']}@{waiver['stack']}" if waiver.get("stack") is not None else str(waiver["gap"])


def validate_gap_waivers(value: Any, stack_ids: Collection[str]) -> list[dict[str, Any]]:
    """The schema-v4 ``gap_waivers``: 1..`MAX_GAP_WAIVERS` ``{gap, reason, stack?, paths?}`` objects with unique
    (``gap``, ``stack``) identities, where an all-stacks waiver (no ``stack``) excludes any stack-scoped waiver of the
    same ``gap``; ``ValueError`` (``gap_waivers ...``) otherwise. Errors never echo ``reason`` text."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_GAP_WAIVERS:
        raise ValueError(f"gap_waivers must be a list of 1 to {MAX_GAP_WAIVERS} waiver objects")
    waivers = [_validate_gap_waiver(raw, idx, stack_ids) for idx, raw in enumerate(value)]
    seen: set[tuple[str, Optional[str]]] = set()
    for idx, waiver in enumerate(waivers):
        identity = (waiver["gap"], waiver.get("stack"))
        if identity in seen:
            raise ValueError(f"gap_waivers[{idx}] duplicates the (gap, stack) identity {identity!r}")
        seen.add(identity)
    for gap in sorted({gap for gap, stack in seen if stack is None}):
        if any(g == gap and stack is not None for g, stack in seen):
            raise ValueError(f"gap_waivers has an all-stacks waiver for {gap!r}, which excludes stack-scoped "
                             f"waivers of the same gap")
    return waivers


def _carried_pack_ids(carried: Mapping[str, Any]) -> set[str]:
    """The Stack Pack ids the carried ``toolkit`` keys and stack-scoped ``gap_waivers`` name; values of any other
    shape are skipped (`validate_manifest` rejects them afterwards)."""
    toolkit, waivers = carried.get("toolkit"), carried.get("gap_waivers")
    ids = {key for key in toolkit if isinstance(key, str)} if isinstance(toolkit, Mapping) else set()
    if isinstance(waivers, list):
        ids |= {w["stack"] for w in waivers if isinstance(w, Mapping) and isinstance(w.get("stack"), str)}
    return ids


def stack_keeping_carried_packs(stack: list[str], prior_stack: Any, carried: Mapping[str, Any]) -> list[str]:
    """``stack`` plus each ``prior_stack`` token (prior order, deduplicated) selecting a Stack Pack that the carried
    ``toolkit`` / ``gap_waivers`` reference but ``stack`` no longer selects, so a regenerated manifest keeps them
    valid. ``generic`` is only the fallback when no concrete pack matches, so carried metadata needing it keeps the
    whole ``prior_stack`` when that also resolves to ``generic``, including an empty or omitted (``None``) one; a
    malformed ``prior_stack`` is never coerced. Never raises on malformed ``carried`` values."""
    missing = _carried_pack_ids(carried) - set(token_stack_ids(stack))
    prior = list(dict.fromkeys(str_list(prior_stack)))
    prior_well_formed = prior_stack is None or is_str_list(prior_stack)
    if "generic" in missing and prior_well_formed and token_stack_ids(prior) == ["generic"]:
        return prior
    return [*stack, *(token for token in prior if token not in stack and missing & set(token_stack_ids([token])))]


V3_FIELD_VALIDATORS: dict[str, Callable[[Any], Any]] = {
    "runtime": validate_runtime, "setup_steps": validate_setup_steps, "watched_files": validate_watched_files,
    "cache_env": validate_manifest_cache_env, "regenerable_dirs": validate_regenerable_dirs,
    "dep_cache": validate_dep_cache,
}


V4_FIELD_VALIDATORS: dict[str, Callable[[Any, Collection[str]], Any]] = {
    "toolkit": validate_toolkit, "gap_waivers": validate_gap_waivers,
}


def _v3_plus_key_errors(manifest: Mapping[str, Any], version: int) -> list[str]:
    """Key errors of a schema v3 or v4 manifest against its version's allowlist (`V3_MANIFEST_KEYS` /
    `V4_MANIFEST_KEYS`); a v3 manifest declaring a `V4_ONLY_MANIFEST_KEYS` key is told to migrate."""
    errors: list[str] = []
    v4 = version == V4_SCHEMA_VERSION
    if "setup_command" in manifest:
        errors.append(f"harness.json `setup_command` is not allowed in schema_version {version}; declare `setup_steps`")
    allowed = V4_MANIFEST_KEYS if v4 else V3_MANIFEST_KEYS
    v4_keys = [] if v4 else sorted(V4_ONLY_MANIFEST_KEYS.intersection(manifest))
    errors += [f"harness.json `{key}` requires schema_version 4 ({MIGRATE_HINT})" for key in v4_keys]
    unknown = sorted(str(k) for k in manifest if k not in allowed and k != "setup_command" and k not in v4_keys)
    if unknown:
        errors.append(f"harness.json has unknown top-level key(s) {unknown!r} for schema_version {version}")
    for key in sorted(V3_ONLY_MANIFEST_KEYS.intersection(manifest)):
        try:
            V3_FIELD_VALIDATORS[key](manifest[key])
        except ValueError as exc:
            errors.append(f"harness.json {exc}")
    if v4:
        stack_ids = token_stack_ids(str_list(manifest.get("stack")))
        for key in sorted(V4_ONLY_MANIFEST_KEYS.intersection(manifest)):
            try:
                V4_FIELD_VALIDATORS[key](manifest[key], stack_ids)
            except ValueError as exc:
                errors.append(f"harness.json {exc}")
    return errors if errors else dep_cache_tree_errors(manifest)


def dep_cache_tree_errors(manifest: Mapping[str, Any]) -> list[str]:
    """Errors of a valid v3 manifest's declared ``dep_cache`` trees that its effective ``regenerable_dirs`` (Stack
    Pack defaults of its ``stack`` plus its own) does not prune below the step each installer matches."""
    dep_cache = validate_dep_cache(manifest.get("dep_cache"))
    if not dep_cache or "trees" not in dep_cache:
        return []
    regenerable = merge_stack_pack_metadata(token_stack_ids(str_list(manifest.get("stack"))), manifest)[
        "regenerable_dirs"]
    steps = validate_setup_steps(manifest.get("setup_steps", []))
    return [f"harness.json dep_cache tree {rel!r} is not pruned by the effective regenerable_dirs"
            for rel in unpruned_trees(dep_cache, steps, regenerable)]


def version_key_errors(manifest: Mapping[str, Any]) -> list[str]:
    """Schema-version-dependent key errors: a v2 manifest may declare no `V3_ONLY_MANIFEST_KEYS` /
    `V4_ONLY_MANIFEST_KEYS`; a v3 / v4 manifest no ``setup_command`` nor any key outside `V3_MANIFEST_KEYS` /
    `V4_MANIFEST_KEYS`, and its fields must validate (an explicit ``null`` fails); a hook may declare a v3-only key or
    a reserved kind only in the schema version that allows it (`hook_report_version_errors`). ``[]`` for a
    ``schema_version`` other than 2 (migration input), 3 or 4 (`schema_version_errors` reports it)."""
    version = manifest.get("schema_version")
    if type(version) is not int or version not in (LEGACY_V2_SCHEMA_VERSION, *SUPPORTED_HARNESS_SCHEMA_VERSIONS):
        return []
    hook_errors = [f"harness.json {err}" for err in hook_report_version_errors(manifest, manifest.get("hooks"))]
    if is_v3_plus_manifest(manifest):
        return _v3_plus_key_errors(manifest, version) + hook_errors
    return [f"harness.json `{key}` requires schema_version 3 ({MIGRATE_HINT})"
            for key in sorted(V3_ONLY_MANIFEST_KEYS.intersection(manifest))] + [
        f"harness.json `{key}` requires schema_version 4 ({MIGRATE_HINT})"
        for key in sorted(V4_ONLY_MANIFEST_KEYS.intersection(manifest))] + hook_errors


def normalize_setup_steps(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The canonical ``[{cwd, argv}]`` setup of a manifest: its v3 ``setup_steps``, or a v2 ``setup_command`` as one
    root step (``[]`` when neither is declared); ``ValueError`` when the declared value is invalid."""
    if "setup_steps" in manifest:
        return validate_setup_steps(manifest["setup_steps"])
    if "setup_command" in manifest:
        return [{"cwd": ".", "argv": validate_setup_command(manifest["setup_command"])}]
    return []


def migrate_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """A valid schema v2, v3 or v4 manifest as schema v4 (a deep copy, every key and value kept verbatim, in order):
    only ``schema_version`` becomes 4 and, for v2, ``setup_command`` becomes one root ``setup_steps`` entry and the
    implicit host runner an explicit ``runtime: {"runner": "host"}`` when absent. An invalid or v1 manifest, or a key
    v4 does not allow, raises ``ValueError`` (nothing is ever dropped silently)."""
    errors = validate_manifest(dict(manifest), allow_legacy_v2=True)
    if errors:
        raise ValueError("cannot migrate an invalid harness.json: " + "; ".join(errors))
    unknown = sorted(str(k) for k in manifest if k not in V4_MANIFEST_KEYS and k != "setup_command")
    if unknown:
        raise ValueError(f"cannot migrate harness.json: schema_version 4 does not allow top-level key(s) {unknown!r}")
    legacy = not is_v3_plus_manifest(manifest)
    out: dict[str, Any] = {}
    for key, value in manifest.items():
        if key == "setup_command":
            out["setup_steps"] = [{"cwd": ".", "argv": copy.deepcopy(value)}]
        else:
            out[key] = copy.deepcopy(value)
    out["schema_version"] = V4_SCHEMA_VERSION
    if legacy and "runtime" not in out:
        out["runtime"] = {"runner": "host"}
    return out


def watched_file_matches(patterns: Iterable[Any], paths: Iterable[str]) -> list[str]:
    """The sorted unique ``paths`` matching any stripped string glob of ``patterns`` (`glob_matches`)."""
    globs = list(dict.fromkeys(p.strip() for p in patterns if isinstance(p, str) and p.strip()))
    return sorted({p for p in paths if any_match(globs, p)}) if globs else []


def normalize_setup_receipt(raw: Any) -> dict[str, Any]:
    """The barrier-safe fixed-key ``setup`` receipt (no free-form strings). Anything but a mapping with
    ``ran: False`` that did not run reads as ``skipped``; a run passes only with ``ok: True``, ``status: "pass"``,
    ``exit_code: 0`` and ``timed_out: False``, else it is ``fail``. ``dep_cache`` is the fixed-key
    `normalize_dep_cache_receipt` (``disabled`` when absent or skipped, so older receipts still validate)."""
    if not isinstance(raw, Mapping) or raw.get("ran", False) is False:
        return {"ran": False, "status": "skipped", "ok": True, "exit_code": None, "timed_out": False,
                "duration_s": 0.0, "dep_cache": normalize_dep_cache_receipt(None)}
    code = raw.get("exit_code")
    exit_code = code if type(code) is int else None
    duration = raw.get("duration_s")
    passed = (raw.get("ran") is True and raw.get("ok") is True and raw.get("status") == "pass" and exit_code == 0
              and raw.get("timed_out") is False)
    return {"ran": True, "status": "pass" if passed else "fail", "ok": passed, "exit_code": exit_code,
            "timed_out": raw.get("timed_out") is True,
            "duration_s": _receipt_duration(duration), "dep_cache": normalize_dep_cache_receipt(raw.get("dep_cache"))}


def _receipt_duration(value: Any) -> float:
    """A finite non-negative ``duration_s`` as a float, else ``0.0`` (an int too large for a float never raises)."""
    if not valid_max_diff(value):
        return 0.0
    try:
        return float(value)
    except OverflowError:
        return 0.0


SENSITIVITY_PROBE_KEYS: tuple[str, ...] = (
    "name", "command", "negative_command", "timeout", "description", "verified_commit", "verified_at", "exit_code",
)


def validate_probe_receipt(raw: dict[str, Any], label: str) -> dict[str, Any]:
    """The optional `verified_commit` / `verified_at` / `exit_code` receipt of a passed sensitivity proof."""
    out: dict[str, Any] = {}
    if "verified_commit" in raw:
        out["verified_commit"] = validate_full_sha(raw["verified_commit"], f"{label}.verified_commit")
    if "verified_at" in raw:
        stamp = raw["verified_at"]
        if not isinstance(stamp, str) or not stamp.strip():
            raise ValueError(f"{label}.verified_at must be a non-empty string; got {stamp!r}")
        out["verified_at"] = stamp.strip()
    if "exit_code" in raw:
        code = raw["exit_code"]
        if type(code) is not int or code == 0 or code in ENV_EXIT_CODES:
            raise ValueError(f"{label}.exit_code must be the negative control's real nonzero exit code; got {code!r}")
        out["exit_code"] = code
    return out


def validate_sensitivity_probe(raw: Any, idx: int) -> dict[str, Any]:
    label = f"sensitivity_probes[{idx}]"
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be an object")
    unknown = sorted(str(k) for k in raw if k not in SENSITIVITY_PROBE_KEYS)
    if unknown:
        raise ValueError(f"{label} has unknown key(s) {unknown!r}; allowed: {', '.join(SENSITIVITY_PROBE_KEYS)}")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{label}.name must be a non-empty string")
    probe: dict[str, Any] = {
        "name": name.strip(),
        "command": validate_command(raw.get("command"), f"{label}.command"),
        "negative_command": validate_command(raw.get("negative_command"), f"{label}.negative_command"),
    }
    if "timeout" in raw:
        probe["timeout"] = validate_timeout(raw["timeout"])
    if "description" in raw:
        if not isinstance(raw["description"], str):
            raise ValueError(f"{label}.description must be a string")
        probe["description"] = raw["description"]
    return {**probe, **validate_probe_receipt(raw, label)}


def validate_sensitivity_probes(probes: Any) -> list[dict[str, Any]]:
    """Validate the optional top-level `sensitivity_probes` list (``None`` = none declared); ``ValueError`` on misuse.

    Each probe pairs a positive control ``command`` (must exit 0) with a faulted ``negative_command`` that must
    fail for real, proving the check can detect the fault it targets."""
    if probes is None:
        return []
    if not isinstance(probes, list):
        raise ValueError("sensitivity_probes must be a list of {name, command, negative_command} objects")
    out = [validate_sensitivity_probe(raw, idx) for idx, raw in enumerate(probes)]
    names = [p["name"] for p in out]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ValueError(f"duplicate sensitivity probe name(s) {dupes!r}")
    return out


def feature_map_errors(fmap: list[Any]) -> list[str]:
    errors: list[str] = []
    ids: set[str] = set()
    for idx, feat in enumerate(fmap):
        fid = feat.get("id") if isinstance(feat, dict) else None
        if not isinstance(fid, str) or not fid.strip():
            errors.append(f"feature_map[{idx}] must be an object with a non-empty string `id`; got {fid!r}")
            continue
        if fid in ids:
            errors.append(f"feature_map has duplicate id {fid!r}")
        ids.add(fid)
        if not is_str_list(feat.get("paths"), non_empty_items=True) or not feat.get("paths"):
            errors.append(f"feature_map[{idx}] ({fid}) `paths` must be a non-empty list of glob strings")
        else:
            errors.extend(_glob_errors(feat["paths"], f"feature_map[{idx}] ({fid}) `paths`"))
        for key in ("commands", "scenarios"):
            if key in feat and not is_str_list(feat[key]):
                errors.append(f"feature_map[{idx}] ({fid}) `{key}` must be a list of strings")
        if "surface" in feat and not isinstance(feat["surface"], str):
            errors.append(f"feature_map[{idx}] ({fid}) `surface` must be a string")
        errors.extend(feature_read_only_probe_errors(f"feature_map[{idx}] ({fid})", feat))
    return errors


def _glob_errors(globs: list[str], label: str) -> list[str]:
    errors: list[str] = []
    for glob in globs:
        try:
            validate_glob_pattern(glob, label)
        except ValueError as exc:
            errors.append(str(exc))
    return errors


def feature_read_only_probe_errors(label: str, feat: dict[str, Any]) -> list[str]:
    """`read_only: true` declares every command a pure query (read-only probe): it needs commands; `watch_paths` needs it."""
    read_only = feat.get("read_only", False)
    if not isinstance(read_only, bool):
        return [f"{label} `read_only` must be a boolean; got {read_only!r}"]
    errors: list[str] = []
    if read_only and not (is_str_list(feat.get("commands"), non_empty_items=True) and feat.get("commands")):
        errors.append(f"{label} `read_only: true` requires a non-empty `commands` list of non-empty strings")
    if "watch_paths" in feat:
        if not read_only:
            errors.append(f"{label} `watch_paths` is only allowed with `read_only: true`")
        else:
            try:
                repo_glob_list(feat["watch_paths"], f"{label} `watch_paths`")
            except ValueError as exc:
                errors.append(str(exc))
    return errors


def deprecated_kinds(hooks: Any) -> list[str]:
    return sorted({h["kind"].strip() for h in parse_hooks_list(hooks) if isinstance(h, dict) and isinstance(h.get("kind"), str)
                   and h["kind"].strip() in DEPRECATED_HOOK_KINDS})


def schema_deprecation_error(manifest: Any, hooks: Any = None) -> Optional[str]:
    """Migration error for a live schema v1 or retired v2 manifest or deprecated hook kinds (``hooks`` defaults to
    the manifest's own), else None."""
    if isinstance(manifest, dict):
        version = manifest.get("schema_version")
        if type(version) is int and version == LEGACY_V1_SCHEMA_VERSION:
            return f"harness.json schema_version 1 is deprecated: {V1_MIGRATION_HINT}"
        if type(version) is int and version == LEGACY_V2_SCHEMA_VERSION:
            return SCHEMA_V2_RETIRED_ERROR
    kinds = deprecated_kinds(hooks if hooks is not None else as_dict(manifest).get("hooks"))
    if kinds:
        return f"deprecated hook kind(s) {', '.join(kinds)}: {SCHEMA_MIGRATION_HINT}"
    return None


_SUPPORTED_VERSIONS_TEXT = (", ".join(str(v) for v in SUPPORTED_HARNESS_SCHEMA_VERSIONS[:-1])
                            + f" or {SUPPORTED_HARNESS_SCHEMA_VERSIONS[-1]}")


def schema_version_errors(version: Any, *, allow_legacy_v2: bool = False) -> list[str]:
    """Errors of a ``schema_version``: live versions are `SUPPORTED_HARNESS_SCHEMA_VERSIONS`; v1 is deprecated and
    v2 retired (``allow_legacy_v2`` accepts v2 for migration input only)."""
    if type(version) is int and version == LEGACY_V1_SCHEMA_VERSION:
        return [f"harness.json schema_version 1 is deprecated (schema_version must be {_SUPPORTED_VERSIONS_TEXT}): "
                f"{V1_MIGRATION_HINT}"]
    if type(version) is int and version == LEGACY_V2_SCHEMA_VERSION:
        return [] if allow_legacy_v2 else [SCHEMA_V2_RETIRED_ERROR]
    if type(version) is not int or version not in SUPPORTED_HARNESS_SCHEMA_VERSIONS:
        return [f"harness.json schema_version must be {_SUPPORTED_VERSIONS_TEXT}; got {version!r}"]
    return []


def validate_manifest(manifest: dict[str, Any], *, allow_legacy_v2: bool = False) -> list[str]:
    """Schema errors of a live manifest; ``allow_legacy_v2`` validates a retired v2 manifest as migration input
    (`migrate_manifest` only)."""
    errors: list[str] = schema_version_errors(manifest.get("schema_version"), allow_legacy_v2=allow_legacy_v2)
    phases = manifest.get("phases")
    if not isinstance(phases, dict):
        errors.append("harness.json `phases` must be an object with launch/doctor/drive/evidence/cleanup")
    else:
        for key in PHASE_KEYS:
            if not is_str_list(phases.get(key)):
                errors.append(f"harness.json `phases.{key}` must be a list of strings; got {phases.get(key)!r}")
    fmap = manifest.get("feature_map")
    if not isinstance(fmap, list):
        errors.append(f"harness.json `feature_map` must be a list; got {type(fmap).__name__}")
    else:
        errors.extend(feature_map_errors(fmap))
    return errors + manifest_metadata_errors(manifest)


def surfaces_errors(surfaces: Any) -> list[str]:
    if surfaces is None:
        return []
    if not isinstance(surfaces, dict):
        return ["harness.json `discovered_surfaces` must be an object"]
    return [f"harness.json `discovered_surfaces.{key}` must be a list of strings"
            for key in ("routes", "cli_commands", "entrypoints") if key in surfaces and not is_str_list(surfaces[key])]


def manifest_metadata_errors(manifest: dict[str, Any]) -> list[str]:
    """Schema errors of the optional manifest fields: surfaces, base_commit, stack, hooks, sensitivity_probes,
    setup_command / setup_timeout and the schema-version-dependent keys (`version_key_errors`)."""
    errors = (surfaces_errors(manifest.get("discovered_surfaces")) + setup_command_errors(manifest)
              + version_key_errors(manifest))
    base_commit = manifest.get("base_commit")
    if base_commit is not None:
        try:
            validate_full_sha(base_commit, "base_commit")
        except ValueError as exc:
            errors.append(f"harness.json `base_commit` must be a full commit SHA or null: {exc}")
    if "stack" in manifest and not is_str_list(manifest["stack"]):
        errors.append("harness.json `stack` must be a list of strings")
    try:
        validate_hooks(manifest.get("hooks", []))
    except ValueError as exc:
        errors.append(f"harness.json hooks invalid: {exc}")
    try:
        validate_sensitivity_probes(manifest.get("sensitivity_probes"))
    except ValueError as exc:
        errors.append(f"harness.json sensitivity_probes invalid: {exc}")
    return errors


FORMAL_STATUS_RANK = {"unchecked": 0, "in_sync": 1, "stale": 2, "unresolved": 3}


def safe_ref(value: Any) -> Optional[str]:
    try:
        return validate_ref(value)
    except ValueError:
        return None


def formal_spec_hooks(hooks: Iterable[Any]) -> list[dict[str, Any]]:
    """Well-typed `formal_spec` hooks declaring a non-empty `covers` glob list (malformed ones are schema errors)."""
    return [
        h for h in hooks
        if isinstance(h, dict) and h.get("kind") == "formal_spec"
        and is_str_list(h.get("covers"), non_empty_items=True) and h.get("covers")
    ]


def frozen_baseline_globs(hook: dict[str, Any]) -> list[str]:
    """`baseline_paths` of a `visual_diff` hook whose baseline is frozen (the default once paths are set)."""
    if not isinstance(hook, dict) or hook.get("kind") != "visual_diff" or hook.get("frozen_baseline") is False:
        return []
    paths = hook.get("baseline_paths")
    return [p.strip() for p in paths] if is_str_list(paths, non_empty_items=True) and paths else []


def could_prefix_match(globs: Iterable[str], rel: str) -> bool:
    """Whether some path strictly below the directory ``rel`` could match one of ``globs`` (component-wise; a
    `**` component at or before the depth of ``rel`` may match anything below it)."""
    parts = rel.split("/")
    for glob in globs:
        pat = glob.strip()
        gparts = [*pat.split("/")[:-1], "**"] if pat.endswith("/") else pat.split("/")
        for n, gp in enumerate(gparts):
            if "**" in gp:
                return True
            if n == len(parts):
                return True  # every component of ``rel`` matched and the glob continues below it
            if not glob_matches(gp, parts[n]):
                break
    return False


def concrete_prefix_match(globs: Iterable[str], rel: str) -> bool:
    """Whether ``rel`` names a directory the glob spells out before any `**` component (`snapshots` for
    `snapshots/**` or `snapshots/*.png`, never an arbitrary `docs/tool_link` under a leading `**/*.png`)."""
    parts = rel.split("/")
    for glob in globs:
        pat = glob.strip()
        gparts = [*pat.split("/")[:-1], "**"] if pat.endswith("/") else pat.split("/")
        if len(gparts) > len(parts) and all("**" not in gp and glob_matches(gp, part)
                                            for gp, part in zip(gparts, parts, strict=False)):
            return True
    return False


MAX_LIVE_SCAN = 20000
# Exit codes that mean "the gate could not run" (shell: not executable / command not found), not "the gate failed".
ENV_EXIT_CODES = frozenset({126, 127})


# Every name list a gate-loosening result carries (`visual_baseline_changes` and `findings` merge separately).
GATE_LIST_KEYS: tuple[str, ...] = (
    "removed_required_hooks", "downgraded_hooks", "removed_doctor_commands", "loosened_visual_hooks",
    "loosened_formal_hooks", "loosened_code_health_hooks", "loosened_mutation_hooks", "removed_sensitivity_probes",
    "loosened_hook_commands", "changed_setup_command", "loosened_sensitivity_probes", "loosened_watched_files",
    "changed_runtime", "loosened_report_hooks", "changed_dep_cache", "loosened_gap_waivers",
)


def unchecked_gate(base_ref: Optional[str]) -> dict[str, Any]:
    return {
        "checked": False, "loosened": False, "base_ref": base_ref, "base_commit": None, "baseline_source": None,
        **{key: [] for key in GATE_LIST_KEYS}, "visual_baseline_changes": [], "findings": [],
        "watched_file_changes": [],
    }


def watched_file_warnings(gate: dict[str, Any], warnings: list[str]) -> list[str]:
    """``gate``'s non-blocking ``watched_file_changes``, also appended to ``warnings``."""
    changed = list(gate.get("watched_file_changes") or [])
    if changed:
        warnings.append(f"watched_files changed vs the base (review for indirect gate loosening; non-blocking): "
                        f"{', '.join(changed[:20])}" + (f" (+{len(changed) - 20} more)" if len(changed) > 20 else ""))
    return changed


# --- Unit-scoped scenario directories (`<scenario_dir>/<unit-slug>/`) ----------------------------------------------

IGNORED_SCENARIO_SUBDIRS: frozenset[str] = frozenset({"__pycache__", "node_modules"})
BAD_SCENARIO_ENTRIES_ERROR = "scenario entry(ies) are symlinks, special files or unreadable"


def is_ignored_scenario_dir(name: str) -> bool:
    """Hidden (``.pytest_cache``, ``.git``, ...) and cache directories never hold scenarios or partition units."""
    return name.startswith(".") or name in IGNORED_SCENARIO_SUBDIRS


def optional_unit_slug(unit: Any) -> Optional[str]:
    """``None`` stays unscoped; anything else must be a valid `validators.validate_unit_slug` (``ValueError``)."""
    return None if unit is None else validate_unit_slug(unit)


def _scope(unit: Optional[str], mode: str, subdir: Optional[str] = None, error: Optional[str] = None) -> dict[str, Any]:
    return {"unit": unit, "mode": mode, "subdir": subdir, "errors": [error] if error else []}


def resolve_unit_scenario_scope(
    unit: Optional[str],
    immediate_dirs: Sequence[str],
    *,
    unit_entry_kind: Optional[str] = None,
    top_bad_count: int = 0,
) -> dict[str, Any]:
    """Which scenarios a run covers: ``{unit, mode, subdir, errors}``.

    ``immediate_dirs`` are the real directories directly in the scenario directory, ``unit_entry_kind`` the
    `scenario_entry_kind` of ``<dir>/<unit>`` (``None`` when absent) and ``top_bad_count`` its symlink / special /
    unreadable entries. ``mode`` is ``all`` (no unit: every scenario), ``bad`` (fail closed), ``unit`` (only
    ``subdir``), ``flat`` (no unit directories: every scenario) or ``missing`` (unit-partitioned but no directory for
    this unit: fail closed). Errors never name a path, file or sibling unit. ``ValueError`` on an invalid unit slug.
    """
    clean = optional_unit_slug(unit)
    if clean is None:
        return _scope(None, "all")
    if top_bad_count > 0 or unit_entry_kind == "bad":
        return _scope(clean, "bad", error=f"{max(top_bad_count, 1)} {BAD_SCENARIO_ENTRIES_ERROR}")
    if unit_entry_kind == "dir":
        return _scope(clean, "unit", subdir=clean)
    if not any(isinstance(d, str) and d and not is_ignored_scenario_dir(d) for d in immediate_dirs):
        return _scope(clean, "flat")
    return _scope(clean, "missing", error=(f"unit_scenarios_missing: no scenario directory for unit '{clean}' in the "
                                           f"unit-partitioned scenario directory"))


# --- Mechanical Verification public diagnostics: temp-path scrubbing and excerpt-only barrier redaction ----------------------------

WORKTREE_PLACEHOLDER = "[worktree]"
SCENARIO_DIR_PLACEHOLDER = "[scenario-dir]"
MAX_SHOWN_MUTATION_PATHS = 5
PUBLIC_EXCERPT_CHARS = 200


def _replace_longest_first(text: str, needles: Sequence[str], placeholder: str) -> str:
    """``text`` with every non-empty string of ``needles`` (deduplicated, longest first) replaced by ``placeholder``."""
    for needle in sorted({n for n in needles if isinstance(n, str) and n}, key=lambda n: (-len(n), n)):
        text = text.replace(needle, placeholder)
    return text


def scrub_worktree_paths(text: str, worktree_paths: Sequence[str]) -> str:
    """``text`` with every non-empty path in ``worktree_paths`` (longest first) replaced by ``[worktree]``."""
    return _replace_longest_first(text, worktree_paths, WORKTREE_PLACEHOLDER)


def sanitize_public_excerpt(text: str, *, worktree_paths: Sequence[str] = (), hidden: Sequence[str] = (),
                            limit: int = PUBLIC_EXCERPT_CHARS) -> str:
    """A barrier-safe excerpt of ``text`` of at most ``limit`` chars: hidden scenario paths become ``[scenario-dir]``
    and temp checkout paths ``[worktree]``, and the WHOLE excerpt is redacted (``[redacted]``) when it references a
    holdout. Redaction runs on the full text before truncation, so clipping can never split a sensitive token into
    an undetected partial leak."""
    text = scrub_worktree_paths(_replace_longest_first(str(text), hidden, SCENARIO_DIR_PLACEHOLDER), worktree_paths)
    folded = redact_holdout_text(text)
    if folded == HOLDOUT_REDACTED:
        return HOLDOUT_REDACTED
    return str(scrub_public(redact_holdout_text(folded[:max(0, limit)])))


def format_setup_failure_error(*, exit_code: Optional[int], timed_out: bool, timeout: int | float,
                               first_output_line: str = "", worktree_paths: Sequence[str] = (),
                               hidden: Sequence[str] = (), limit: int = PUBLIC_EXCERPT_CHARS,
                               label: str = "setup_command") -> str:
    """The public error of a setup ``label`` (``setup_command`` or ``setup_steps[N]``) that exited nonzero or timed
    out; only the first-output-line excerpt is ever redacted, so the exit-code / timeout diagnostic always survives."""
    why = f"timed out after {timeout:g}s" if timed_out else f"exited with code {exit_code}"
    text = f"{label} {why}; Mechanical Verification failed fast before Doctor, hooks and read-only probes"
    if not str(first_output_line).strip():
        return text
    excerpt = sanitize_public_excerpt(str(first_output_line).strip(), worktree_paths=worktree_paths, hidden=hidden,
                                      limit=limit)
    return f"{text} (first output line: {excerpt})"


def _public_mutation_path(path: Any, worktree_paths: Sequence[str], hidden: Sequence[str]) -> str:
    if not is_utf8_text(path) or not path.isprintable():
        return HOLDOUT_REDACTED
    return sanitize_public_excerpt(path, worktree_paths=worktree_paths, hidden=hidden)


def sanitize_mutation_paths(paths: Sequence[str], *, worktree_paths: Sequence[str] = (), hidden: Sequence[str] = (),
                            max_items: int = MAX_SHOWN_MUTATION_PATHS) -> str:
    """Up to ``max_items`` sorted unique ``paths`` (then ``(+N more)``), each sanitized on its own: an unprintable,
    non-UTF-8 or holdout-referencing path becomes ``[redacted]`` without erasing the others or the enclosing error."""
    unique = sorted({str(p) for p in paths})
    shown = ", ".join(_public_mutation_path(p, worktree_paths, hidden) for p in unique[:max(0, max_items)])
    more = len(unique) - max(0, max_items)
    return shown + (f" (+{more} more)" if more > 0 else "")


def cache_env_subpaths(cache_env: Any) -> dict[str, str]:
    """``{NAME: relative POSIX subpath}`` of validated ``cache_env`` templates (``""`` for ``{cache_dir}`` itself);
    ``ValueError`` on an invalid declaration."""
    return {key: template[len(CACHE_DIR_PLACEHOLDER) + 1:] for key, template in validate_cache_env(cache_env).items()}


CONTAINER_CACHE_PREFIX = "/tmp/factonio-cache-"
_CONTAINER_CACHE_ROOT_RE = re.compile(r"factonio-cache-[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def resolve_container_cache_env(cache_env: Any, container_cache_dir: Any) -> dict[str, str]:
    """``cache_env`` templates resolved (pure, nothing created) to normalized POSIX paths below
    ``container_cache_dir``, itself a normalized absolute path at or under ``/tmp/factonio-cache-<id>`` (the only
    absolute paths a container session forwards); ``ValueError`` otherwise or when a resolved path leaves it."""
    base = validate_container_abs_path(container_cache_dir, "container cache dir")
    segments = base.split("/")
    if len(segments) < 3 or segments[1] != "tmp" or not _CONTAINER_CACHE_ROOT_RE.fullmatch(segments[2]):
        raise ValueError(f"container cache dir must be at or under {CONTAINER_CACHE_PREFIX}<id>")
    out: dict[str, str] = {}
    for key, rel in cache_env_subpaths(cache_env).items():
        path = posixpath.normpath(posixpath.join(base, rel)) if rel else base
        if path != base and not path.startswith(base + "/"):
            raise ValueError(f"cache_env {key} resolves outside the container cache directory")
        out[key] = path
    return out
