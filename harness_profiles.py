"""Pure decision core for stack-agnostic harness scaffolding (Layer 2, zero I/O imports).

`harness/` (the I/O shell) pre-scans the repository and injects ``which``; this module only decides:
which stack profiles match, which verification capabilities are configured / installed, which ratcheted
schema-v2 hooks to scaffold, and the Python architecture baseline (ADP cycles, Pure Core I/O imports and
SDP violations) that lets a legacy repo pass `harness init --prove` while any NEW violation fails.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any, Callable, Iterable, Mapping, Optional

from .vocabulary import HOOK_KINDS, QUINT_RUN_COMMAND

CAPABILITY_CATEGORIES: tuple[str, ...] = (
    "typecheckers", "db_schemas", "architecture_linters", "property_frameworks", "code_health_tools",
    "formal_verifiers", "mutation_tools",
)
DEFAULT_IO_IMPORTS: frozenset[str] = frozenset({
    "subprocess", "socket", "urllib", "http", "sqlite3", "ftplib", "smtplib", "ssl", "shutil", "tempfile",
    "fcntl", "multiprocessing", "asyncio", "webbrowser",
})
PURE_CORE_NAMES: frozenset[str] = frozenset({"domain", "core", "validators", "vocabulary", "models", "rules", "policy"})
ARCHITECTURE_TEST = "tests/test_architecture_invariants.py"
ARCHITECTURE_CHECK = ".factonio/architecture_check.py"
ARCHITECTURE_BASELINE = ".factonio/architecture_baseline.json"
JSCPD = "npx --yes jscpd@4.0.5"
KNOWN_VIOLATIONS = ".dependency-cruiser-known-violations.json"
CODE_HEALTH_DEFAULTS: dict[str, Any] = {"max_crap": 10, "max_clone_percent": 5, "changed_only": True}
MUTATION_DEFAULTS: dict[str, Any] = {"min_kill_rate": 80, "max_mutants": 50, "changed_only": True}
MUTATION_CHECK = "tools/mutation_check.py"
MUTATION_MANIFEST = ".factonio/mutation_manifest.json"
_TEST_DIRS = frozenset({"tests", "test", "spec", "__tests__"})


@dataclass(frozen=True)
class StackProfile:
    id: str
    label: str
    stack_tokens: tuple[str, ...]
    manifests: tuple[str, ...]


STACK_PROFILES: tuple[StackProfile, ...] = (
    StackProfile("python", "Python", ("python",),
                 ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "Pipfile")),
    StackProfile("js_ts", "JavaScript / TypeScript", ("node",), ("package.json", "tsconfig.json", "pnpm-workspace.yaml")),
    StackProfile("go", "Go", ("go",), ("go.mod", "go.work")),
    StackProfile("rust", "Rust", ("rust",), ("Cargo.toml",)),
    StackProfile("generic", "Generic fallback", (), ()),
)


@dataclass(frozen=True)
class CapabilitySpec:
    """One detectable tool: configured when a path pattern, a declared dependency or ``probe`` matches;
    installed when ``binary`` is on ``PATH`` or a repo-local ``installs`` path (``node_modules/...``) exists.
    A package runner such as ``npx`` never counts as the tool itself."""

    category: str
    name: str
    stack: str
    binary: Optional[str] = None
    command: Optional[str] = None
    patterns: tuple[str, ...] = ()
    deps: tuple[str, ...] = ()
    probe: Optional[Callable[[Mapping[str, Any]], bool]] = None
    installs: tuple[str, ...] = ()


def _node_installs(package: str, binary: Optional[str] = None) -> tuple[str, ...]:
    return ((f"node_modules/.bin/{binary}",) if binary else ()) + (f"node_modules/{package}/package.json",)


def _dig(manifest: Any, *keys: str) -> Any:
    for key in keys:
        manifest = manifest.get(key) if isinstance(manifest, dict) else None
    return manifest


def _has_text(key: str, needle: str) -> Callable[[Mapping[str, Any]], bool]:
    return lambda m: needle in str(m.get(key) or "")


def _has_key(key: str, *path: str) -> Callable[[Mapping[str, Any]], bool]:
    return lambda m: _dig(m.get(key), *path) is not None


CAPABILITY_SPECS: tuple[CapabilitySpec, ...] = (
    CapabilitySpec("typecheckers", "mypy", "python", "mypy", "uvx mypy", ("mypy.ini", ".mypy.ini"), ("mypy",),
                   _has_key("pyproject", "tool", "mypy")),
    CapabilitySpec("typecheckers", "pyright", "python", "pyright", "npx --yes pyright", ("pyrightconfig.json",),
                   ("pyright",), _has_key("pyproject", "tool", "pyright")),
    CapabilitySpec("typecheckers", "tsc", "js_ts", "tsc", "npx --no-install tsc --noEmit", ("tsconfig.json",),
                   ("typescript",), installs=_node_installs("typescript", "tsc")),
    CapabilitySpec("typecheckers", "go-vet", "go", "go", "go vet ./...", ("go.mod", "go.work")),
    CapabilitySpec("typecheckers", "cargo-clippy", "rust", "cargo", "cargo clippy --all-targets -- -D warnings",
                   ("clippy.toml", ".clippy.toml"), probe=_has_key("cargo_toml", "lints", "clippy")),
    CapabilitySpec("typecheckers", "cargo-check", "rust", "cargo", "cargo check --all-targets", ("Cargo.toml",)),
    CapabilitySpec("db_schemas", "sql-migrations", "any", patterns=("migrations/*.sql", "db/migrations/", "sql/")),
    CapabilitySpec("db_schemas", "prisma", "any", "prisma", "npx --no-install prisma validate",
                   ("prisma/schema.prisma",), ("prisma", "@prisma/client"), installs=_node_installs("prisma", "prisma")),
    CapabilitySpec("db_schemas", "alembic", "python", "alembic", "alembic check", ("alembic.ini", "alembic/"),
                   ("alembic",)),
    CapabilitySpec("db_schemas", "supabase", "any", "supabase", "supabase db lint", ("supabase/migrations/",)),
    CapabilitySpec("architecture_linters", "python-ast-invariants", "python", "python3", None,
                   (ARCHITECTURE_TEST, ARCHITECTURE_CHECK)),
    CapabilitySpec("architecture_linters", "import-linter", "python", "lint-imports", "lint-imports",
                   (".importlinter",), ("import-linter",), _has_key("pyproject", "tool", "importlinter")),
    CapabilitySpec("architecture_linters", "dependency-cruiser", "js_ts", "depcruise", None,
                   (".dependency-cruiser.js", ".dependency-cruiser.cjs", ".dependency-cruiser.mjs",
                    ".dependency-cruiser.json"), ("dependency-cruiser",),
                   installs=_node_installs("dependency-cruiser", "depcruise")),
    CapabilitySpec("architecture_linters", "depguard", "go", "golangci-lint", "golangci-lint run --new-from-rev=HEAD",
                   probe=_has_text("golangci", "depguard")),
    CapabilitySpec("architecture_linters", "rust-workspace", "rust", "cargo", "cargo check --workspace",
                   probe=_has_key("cargo_toml", "workspace")),
    CapabilitySpec("property_frameworks", "hypothesis", "python", "uv", None, deps=("hypothesis",)),
    CapabilitySpec("property_frameworks", "fast-check", "js_ts", None, "npm test", deps=("fast-check",),
                   installs=_node_installs("fast-check")),
    CapabilitySpec("property_frameworks", "proptest", "rust", "cargo", "cargo test", deps=("proptest",)),
    CapabilitySpec("property_frameworks", "go-fuzz", "go", "go", "go test -run '^Fuzz' ./...",
                   probe=lambda m: bool(m.get("go_fuzz"))),
    CapabilitySpec("property_frameworks", "rapid", "go", "go", "go test ./...", probe=_has_text("go_mod", "pgregory.net/rapid")),
    CapabilitySpec("code_health_tools", "jscpd", "any", "jscpd", f"{JSCPD} --silent .", (".jscpd.json",), ("jscpd",),
                   installs=_node_installs("jscpd", "jscpd")),
    CapabilitySpec("code_health_tools", "python-code-health", "python", "python3", "python3 tools/code_health_check.py",
                   ("tools/code_health_check.py",)),
    CapabilitySpec("formal_verifiers", "quint", "any", "quint", QUINT_RUN_COMMAND, ("*.qnt",), ("@informalsystems/quint",),
                   installs=_node_installs("@informalsystems/quint", "quint")),
    CapabilitySpec("formal_verifiers", "tlc", "any", "tlc", "tlc", ("*.tla",)),
    CapabilitySpec("mutation_tools", "python-mutation-check", "python", "python3", f"python3 {MUTATION_CHECK}",
                   (MUTATION_CHECK,)),
    CapabilitySpec("mutation_tools", "mutmut", "python", "mutmut", "mutmut run", (".mutmut.toml",), ("mutmut",),
                   _has_key("pyproject", "tool", "mutmut")),
    CapabilitySpec("mutation_tools", "stryker", "js_ts", "stryker", "npx --no-install stryker run",
                   tuple(f"stryker.{c}.{e}" for c in ("conf", "config") for e in ("js", "mjs", "cjs", "json")),
                   ("@stryker-mutator/core",), installs=_node_installs("@stryker-mutator/core", "stryker")),
    CapabilitySpec("mutation_tools", "gremlins", "go", "gremlins", "gremlins unleash", (".gremlins.yaml", ".gremlins.yml")),
    CapabilitySpec("mutation_tools", "cargo-mutants", "rust", "cargo-mutants", "cargo mutants --in-place",
                   (".cargo/mutants.toml", "mutants.toml")),
)
LOCAL_INSTALL_PATHS: tuple[str, ...] = tuple(sorted({p for spec in CAPABILITY_SPECS for p in spec.installs}))


def _path_matches(rel: str, pattern: str) -> bool:
    """``dir/`` is a prefix, ``a*b`` a prefix + suffix (any depth), anything else an exact repo path."""
    head, star, tail = pattern.partition("*")
    if star:
        return rel.startswith(head) and rel.endswith(tail) and len(rel) >= len(head) + len(tail)
    return rel == pattern or (pattern.endswith("/") and rel.startswith(pattern))


_DEP_NAME_RE = re.compile(r"@?[A-Za-z0-9][A-Za-z0-9_.\-/]*")


def _strings(value: Any) -> list[str]:
    """String items of a list, or the keys of a table (dependency maps); anything else is empty."""
    if isinstance(value, dict):
        return [str(k) for k in value]
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _dependency_names(manifests: Mapping[str, Any]) -> set[str]:
    """Lower-cased dependency names declared by pyproject, requirements, package.json, Cargo.toml and go.mod."""
    pyproject = manifests.get("pyproject") or {}
    pkg = manifests.get("package_json") or {}
    cargo = manifests.get("cargo_toml") or {}
    groups = [*(_dig(pyproject, "project", "optional-dependencies") or {}).values(),
              *(_dig(pyproject, "dependency-groups") or {}).values()]
    tables = [
        _dig(pyproject, "project", "dependencies"), _dig(pyproject, "tool", "poetry", "dependencies"),
        _dig(pyproject, "tool", "poetry", "group", "dev", "dependencies"), *groups,
        pkg.get("dependencies"), pkg.get("devDependencies"), cargo.get("dependencies"),
        cargo.get("dev-dependencies"), _dig(cargo, "workspace", "dependencies"),
        str(manifests.get("requirements") or "").splitlines(),
    ]
    specs = [s for table in tables for s in _strings(table)]
    names = {m.group(0).lower() for m in map(_DEP_NAME_RE.match, (s.strip() for s in specs)) if m}
    names.update(word.split("/")[-1].lower() for word in str(manifests.get("go_mod") or "").split() if "/" in word)
    return names


def detect_stack_profiles(stack: Iterable[str], file_set: set[str]) -> list[str]:
    """Matched profile ids in `STACK_PROFILES` order, or ``["generic"]`` when none match."""
    tokens = set(stack)
    matched = [
        p.id for p in STACK_PROFILES
        if p.id != "generic" and (tokens & set(p.stack_tokens) or file_set & set(p.manifests))
    ]
    return matched or ["generic"]


def _capability(spec: CapabilitySpec, file_set: set[str], manifests: Mapping[str, Any], deps: set[str],
                which: Callable[[str], Optional[str]], local: set[str]) -> Optional[dict[str, Any]]:
    paths = sorted(f for f in file_set if any(_path_matches(f, p) for p in spec.patterns))[:20]
    configured = bool(paths) or bool(deps & set(spec.deps)) or bool(spec.probe and spec.probe(manifests))
    installed = bool(local & set(spec.installs)) or (bool(spec.binary) and which(spec.binary or "") is not None)
    if not configured and not installed:
        return None
    return {"name": spec.name, "stack": spec.stack, "configured": configured, "installed": installed,
            "command": spec.command, "paths": paths}


def detect_capabilities(
    file_set: set[str],
    *,
    manifests: Mapping[str, Any],
    stack_profiles: list[str],
    which: Callable[[str], Optional[str]],
    local_installs: Iterable[str] = (),
) -> dict[str, list[dict[str, Any]]]:
    """Verification capabilities for the matched stacks (``stack: any`` always applies), sorted by name.

    Only an entry that is configured in the repository or installed on ``PATH`` is listed. ``manifests`` holds
    pre-loaded ``pyproject`` / ``package_json`` / ``cargo_toml`` dicts and ``go_mod`` / ``golangci`` /
    ``requirements`` texts plus ``go_fuzz`` (Go test files declaring ``func Fuzz``); ``local_installs`` lists
    the `LOCAL_INSTALL_PATHS` present in the repository."""
    deps = _dependency_names(manifests)
    local = set(local_installs)
    out: dict[str, list[dict[str, Any]]] = {c: [] for c in CAPABILITY_CATEGORIES}
    for spec in CAPABILITY_SPECS:
        if spec.stack != "any" and spec.stack not in stack_profiles:
            continue
        entry = _capability(spec, file_set, manifests, deps, which, local)
        if entry is not None:
            out[spec.category].append(entry)
    return {c: sorted(entries, key=lambda e: e["name"]) for c, entries in out.items()}


# ---------------------------------------------------------------------------
# Package managers and monorepo workspaces, pure over the pre-scanned inventory and pre-read manifests
# ---------------------------------------------------------------------------

NODE_LOCKFILES: tuple[tuple[str, str], ...] = (
    ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"), ("bun.lockb", "bun"),
    ("package-lock.json", "npm"),
)
NODE_MANAGERS: frozenset[str] = frozenset({"pnpm", "yarn", "bun", "npm"})
NODE_TEST_COMMANDS: tuple[str, ...] = ("pnpm test", "yarn test", "bun test", "npm test")
PYTHON_SETUP_LOCKFILES: tuple[tuple[str, str], ...] = (
    ("uv.lock", "uv sync"), ("poetry.lock", "poetry install"), ("Pipfile.lock", "pipenv install"),
    ("Pipfile", "pipenv install"),
)
MAX_WORKSPACE_LINES = 2000
MAX_WORKSPACE_PATTERNS = 128
MAX_WORKSPACE_PACKAGES = 200
MAX_PATTERN_LEN = 256
MAX_PATTERN_WILDCARDS = 8
_GLOB_CHARS = "*?[]"


def detect_node_package_manager(file_set: set[str], package_json: Any) -> tuple[str, bool]:
    """``(manager, locked)``: the first root lockfile in `NODE_LOCKFILES` order, else a known
    ``packageManager`` name (``pnpm@9.1.0+sha...``), else ``npm`` (unknown or malformed values fail closed)."""
    for name, manager in NODE_LOCKFILES:
        if name in file_set:
            return manager, True
    field = package_json.get("packageManager") if isinstance(package_json, dict) else None
    if isinstance(field, str):
        name = field.strip().split("@", 1)[0].split("+", 1)[0].lower()
        if name in NODE_MANAGERS:
            return name, False
    return "npm", False


def node_setup_command(manager: str, locked: bool) -> str:
    if manager == "npm":
        return "npm ci" if locked else "npm install"
    return f"{manager} install --frozen-lockfile" if locked else f"{manager} install"


def node_script_command(manager: str, script: str) -> str:
    if script == "test":
        return f"{manager} test"
    if manager == "yarn":
        return f"yarn {script}"
    if manager == "npm" and script == "start":
        return "npm start"
    return f"{manager} run {script}"


def detect_python_setup_command(file_set: set[str]) -> Optional[str]:
    """Setup command from the first root Python lockfile / Pipfile, else ``pip install -e .`` for a pyproject."""
    for name, command in PYTHON_SETUP_LOCKFILES:
        if name in file_set:
            return command
    return "python3 -m pip install -e ." if "pyproject.toml" in file_set else None


def _sanitize_pattern(raw: Any, *, literal: bool = False) -> Optional[str]:
    """A repo-relative workspace pattern, or None for anything that could escape or blow up the match."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    while text.startswith("./"):
        text = text[2:]
    text = text.rstrip("/")
    if not text or len(text) > MAX_PATTERN_LEN or text[0] == "/" or "\\" in text:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    if any(seg in ("", ".", "..") for seg in text.split("/")):
        return None
    wildcards = sum(text.count(ch) for ch in _GLOB_CHARS)
    if wildcards > (0 if literal else MAX_PATTERN_WILDCARDS):
        return None
    return text


def _clean_patterns(items: Any, *, literal: bool = False) -> list[str]:
    out: list[str] = []
    for raw in items[:MAX_WORKSPACE_PATTERNS] if isinstance(items, list) else []:
        pattern = _sanitize_pattern(raw, literal=literal)
        if pattern is not None and pattern not in out:
            out.append(pattern)
    return out


def _partition_patterns(items: Any) -> tuple[list[str], list[str]]:
    """``(includes, excludes)`` of a workspace list; ``!pattern`` entries are exclusions."""
    texts = [i.strip() for i in items[:MAX_WORKSPACE_PATTERNS] if isinstance(i, str)] if isinstance(items, list) else []
    return (_clean_patterns([t for t in texts if not t.startswith("!")]),
            _clean_patterns([t[1:] for t in texts if t.startswith("!")]))


def parse_package_json_workspaces(package_json: Any) -> tuple[list[str], list[str]]:
    """``package.json`` ``workspaces`` as an array or ``{"packages": [...]}``."""
    workspaces = package_json.get("workspaces") if isinstance(package_json, dict) else None
    if isinstance(workspaces, dict):
        workspaces = workspaces.get("packages")
    return _partition_patterns(workspaces)


def parse_cargo_workspaces(cargo: Any) -> tuple[list[str], list[str]]:
    """``Cargo.toml`` ``[workspace]`` ``members`` and ``exclude``."""
    return _clean_patterns(_dig(cargo, "workspace", "members")), _clean_patterns(_dig(cargo, "workspace", "exclude"))


# A plain YAML scalar that resolves to null / bool / number, never a string (YAML 1.1 bools included, fail-closed).
_YAML_NON_STRING_RE = re.compile(
    r"(?i)~|null|true|false|yes|no|on|off"
    r"|[-+]?(?:\.inf|\.nan|0x[0-9a-f_]+|0o[0-7_]+|0b[01_]+|(?=[0-9._]*[0-9])[0-9_]*\.?[0-9_]*(?:e[-+]?[0-9]+)?)")
# Plain scalars cannot start with these YAML indicators; ``!`` stays allowed as the pnpm exclusion prefix.
_YAML_PLAIN_INDICATORS = "[]{},&*|>'\"%@`#"
# One flow-sequence item: a double-quoted, single-quoted or plain (no ``,[]{}``, no `` #`` comment, no trailing
# whitespace) scalar. Every alternative starts on a distinct character class, so matching never backtracks
# exponentially on long unclosed lines.
_YAML_FLOW_ITEM = r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s,\[\]{}#'"](?:[^\s,\[\]{}#]|#|\s+[^\s,\[\]{}#])*)"""
_YAML_FLOW_RE = re.compile(rf"\[\s*(?:{_YAML_FLOW_ITEM}\s*(?:,\s*{_YAML_FLOW_ITEM}\s*)*(?:,\s*)?)?\]")


def _yaml_comment_only(rest: str) -> bool:
    """True when ``rest`` (text after a complete YAML node) is blank or a whitespace-separated ``#`` comment."""
    return not rest.strip() or (rest[0] in " \t" and rest.strip().startswith("#"))


def _yaml_quoted(value: str) -> Optional[tuple[str, str]]:
    """``(inner, rest)`` of a leading quoted scalar (``''`` escapes a single quote), or None when unterminated or
    using double-quote backslash escapes (unsupported, fail-closed)."""
    quote, out, index = value[0], [], 1
    while index < len(value):
        ch = value[index]
        if ch == quote and quote == "'" and value[index + 1:index + 2] == "'":
            out.append("'")
            index += 2
            continue
        if ch == quote:
            return "".join(out), value[index + 1:]
        if ch == "\\" and quote == '"':
            return None
        out.append(ch)
        index += 1
    return None


def _yaml_scalar(text: str) -> Optional[str]:
    """One YAML string scalar, or None for non-strings (null / bool / number), unterminated quotes, trailing
    non-comment text after a quoted scalar, nested collections, mappings and other unsupported plain scalars."""
    value = text.strip()
    if value[:1] in ("'", '"'):
        quoted = _yaml_quoted(value)
        return quoted[0] if quoted is not None and _yaml_comment_only(quoted[1]) else None
    plain = re.split(r"\s#", value, maxsplit=1)[0].strip()
    if not plain or plain[0] in _YAML_PLAIN_INDICATORS or re.match(r"[-?:](?:\s|$)", plain):
        return None
    if re.search(r":(?:\s|$)", plain) or _YAML_NON_STRING_RE.fullmatch(plain):
        return None
    return plain


def _yaml_flow_items(rest: str) -> Optional[list[Optional[str]]]:
    """Scalars of a one-line ``[...]`` flow sequence split outside quotes, or None when it is unclosed, nested
    or followed by non-comment text."""
    match = _YAML_FLOW_RE.match(rest)
    if match is None or not _yaml_comment_only(rest[match.end():]):
        return None
    return [_yaml_scalar(token) for token in re.findall(_YAML_FLOW_ITEM, match.group()[1:-1])]


def _yaml_block_items(lines: list[str]) -> Optional[list[Optional[str]]]:
    """``- item`` scalars up to the next column-0 key, or None when an indented non-item line (a continuation,
    nested mapping or other unsupported construct) makes the block ambiguous."""
    items: list[Optional[str]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped[0] == "-" and stripped[1:2] in ("", " ", "\t"):
            items.append(_yaml_scalar(stripped[1:]))
        elif line[0].isspace():
            return None
        else:
            break
    return items


def parse_pnpm_workspace_yaml(text: Any) -> tuple[list[str], list[str]]:
    """The ``packages:`` block or one-line flow list of ``pnpm-workspace.yaml`` (no YAML dependency, bounded
    lines). Non-string or malformed items are dropped; an ambiguous block or malformed flow list yields nothing."""
    lines = text.splitlines()[:MAX_WORKSPACE_LINES] if isinstance(text, str) else []
    for index, line in enumerate(lines):
        if not line.startswith("packages:") or line[9:10] not in ("", " ", "\t"):
            continue
        rest = line[9:].strip()
        if not rest or rest.startswith("#"):
            items = _yaml_block_items(lines[index + 1:])
        else:
            items = _yaml_flow_items(rest) if rest.startswith("[") else None
        return _partition_patterns(items)
    return [], []


def _strip_go_comment(line: str) -> str:
    quote = ""
    for index, ch in enumerate(line):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"`":
            quote = ch
        elif line.startswith("//", index):
            return line[:index]
    return line


def _go_path(token: str) -> Optional[str]:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"`":
        return token[1:-1]
    return None if any(ch.isspace() or ch in "\"`" for ch in token) else token


def parse_go_work_uses(text: Any) -> list[str]:
    """Literal directories of ``go.work`` ``use`` directives; an unclosed ``use (`` block is dropped."""
    lines = text.splitlines()[:MAX_WORKSPACE_LINES] if isinstance(text, str) else []
    paths: list[Optional[str]] = []
    block: Optional[list[Optional[str]]] = None
    for raw in lines:
        line = _strip_go_comment(raw).strip()
        if block is not None:
            if line == ")":
                paths, block = paths + block, None
            elif line:
                block.append(_go_path(line))
            continue
        single = re.fullmatch(r"use\s+([^(\s].*)", line)
        if single:
            paths.append(_go_path(single.group(1)))
        elif re.fullmatch(r"use\s*\(", line):
            block = []
    return _clean_patterns(paths, literal=True)


def _glob_match(parts: list[str], pattern: list[str]) -> bool:
    """Segment-wise glob (``**`` = zero or more segments) as a set-of-positions scan: no backtracking."""
    reach = {0}
    for seg in pattern:
        if seg == "**":
            reach = set(range(min(reach), len(parts) + 1))
        else:
            reach = {i + 1 for i in reach if i < len(parts) and fnmatchcase(parts[i], seg)}
        if not reach:
            return False
    return len(parts) in reach


def _matches_any(directory: str, patterns: Iterable[str], literal: bool) -> bool:
    parts = directory.split("/")
    return any(directory == p if literal else _glob_match(parts, p.split("/")) for p in patterns)


def discover_workspace_packages(
    file_set: Iterable[str], manifest_name: str, includes: Iterable[str], excludes: Iterable[str] = (), *,
    literal: bool = False, max_packages: int = MAX_WORKSPACE_PACKAGES,
) -> list[str]:
    """Sorted nested directories holding ``manifest_name`` in the inventory that match an include pattern and no
    exclude pattern (exact paths when ``literal``), capped at ``max_packages``."""
    suffix = "/" + manifest_name
    includes, excludes = list(includes), list(excludes)
    candidates = sorted({rel[: -len(suffix)] for rel in file_set if rel.endswith(suffix)})
    found = [d for d in candidates
             if _matches_any(d, includes, literal) and not _matches_any(d, excludes, literal)]
    return found[:max(0, max_packages)]


# ---------------------------------------------------------------------------
# Python architecture baseline (ADP / Pure Core / SDP), pure AST over pre-read sources
# ---------------------------------------------------------------------------


def _module_of(path: str) -> tuple[str, bool]:
    """``(dotted module, is_package)`` for a repo-relative ``.py`` path (a leading ``src/`` is dropped)."""
    parts = path[:-3].split("/")
    if parts[0] == "src" and len(parts) > 1:
        parts = parts[1:]
    is_pkg = parts[-1] == "__init__"
    return ".".join(parts[:-1] if is_pkg else parts), is_pkg


def _resolve(name: str, modules: set[str]) -> Optional[str]:
    """Longest internal module prefix of a dotted import ``name``."""
    parts = name.split(".")
    for end in range(len(parts), 0, -1):
        candidate = ".".join(parts[:end])
        if candidate in modules:
            return candidate
    return None


def _from_targets(node: ast.ImportFrom, package: list[str], modules: set[str]) -> list[Optional[str]]:
    if node.level:
        base = package[: len(package) - (node.level - 1)] if node.level > 1 else package
        target = ".".join(base + ([node.module] if node.module else []))
    else:
        target = node.module or ""
    subs = [f"{target}.{a.name}" if target else a.name for a in node.names]
    return [sub if sub in modules else _resolve(target, modules) if target else None for sub in subs]


def _imports(tree: ast.AST, mod: str, is_pkg: bool, modules: set[str]) -> tuple[set[str], set[str]]:
    """``(internal module edges, top-level external import names)`` of one module, lazy imports included."""
    package = (mod.split(".") if mod else []) if is_pkg else mod.split(".")[:-1]
    edges: set[Optional[str]] = set()
    external: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            edges.update(_resolve(a.name, modules) for a in node.names)
            external.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            edges.update(_from_targets(node, package, modules))
            if not node.level and node.module:
                external.add(node.module.split(".")[0])
    return {e for e in edges if e is not None and e != mod}, external


def _cycles(graph: Mapping[str, set[str]]) -> list[list[str]]:
    """Strongly connected components with more than one module (Tarjan), each sorted, in sorted order."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    out: list[list[str]] = []

    def visit(v: str) -> None:
        index[v] = low[v] = len(index)
        stack.append(v)
        for w in sorted(graph.get(v, ())):
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = stack[stack.index(v):]
            del stack[stack.index(v):]
            if len(comp) > 1:
                out.append(sorted(comp))

    for v in sorted(graph):
        if v not in index:
            visit(v)
    return sorted(out)


def sdp_violations(graph: Mapping[str, set[str]]) -> list[list[str]]:
    """Edges ``a -> b`` where ``b`` is less stable than ``a`` (``I = Ce / (Ca + Ce)``), sorted."""
    afferent: dict[str, int] = {m: 0 for m in graph}
    for deps in graph.values():
        for dep in deps:
            afferent[dep] = afferent.get(dep, 0) + 1

    def ratio(m: str) -> tuple[int, int]:
        ce = len(graph.get(m, ()))
        return ce, ce + afferent.get(m, 0)

    out = []
    for a in sorted(graph):
        ce_a, total_a = ratio(a)
        for b in sorted(graph[a]):
            ce_b, total_b = ratio(b)
            if ce_b * total_a > ce_a * total_b:  # I(b) > I(a) without float rounding
                out.append([a, b])
    return out


def _is_pure_core(mod: str) -> bool:
    return bool(set(mod.split(".")) & PURE_CORE_NAMES)


def compute_python_architecture_baseline(
    sources: Mapping[str, str], *, pure_core_modules: Iterable[str] = (), enforce_sdp: bool = False,
    auto_discover_pure_core: Optional[bool] = None,
) -> dict[str, Any]:
    """The ratchet baseline of ``sources`` (repo-relative ``.py`` path -> text, tests excluded by the caller).

    Records every pre-existing import cycle, I/O import of a pure-core module and SDP violation, so legacy debt
    passes while new debt fails. Pure-core modules are the pinned ``pure_core_modules`` plus, when
    ``auto_discover_pure_core`` (default: no modules pinned), every module named like a pure core, so a core
    module added later is checked too. A file that does not parse is skipped. Mirrors
    `templates/python_architecture_invariants.py`."""
    pinned = set(pure_core_modules)
    auto = not pinned if auto_discover_pure_core is None else bool(auto_discover_pure_core)
    names = {path: _module_of(path) for path in sorted(sources) if path.endswith(".py")}
    modules = {mod for mod, _ in names.values()}
    graph: dict[str, set[str]] = {mod: set() for mod in modules}
    external: dict[str, set[str]] = {mod: set() for mod in modules}
    for path, (mod, is_pkg) in names.items():
        try:
            tree = ast.parse(sources[path])
        except (SyntaxError, ValueError):
            continue
        edges, ext = _imports(tree, mod, is_pkg, modules)
        graph[mod] |= edges
        external[mod] |= ext
    pure = sorted((pinned & modules) | (set(filter(_is_pure_core, modules)) if auto else set()))
    pure_io = {m: sorted(external[m] & DEFAULT_IO_IMPORTS) for m in pure if external[m] & DEFAULT_IO_IMPORTS}
    return {
        "schema_version": 1,
        "cycles": _cycles(graph),
        "auto_discover_pure_core": auto,
        "pure_core_modules": pure,
        "pure_core_io": pure_io,
        "enforce_sdp": bool(enforce_sdp),
        "sdp_violations": sdp_violations(graph),
    }


def python_source_paths(files: Iterable[str]) -> list[str]:
    """Production ``.py`` files the architecture baseline scans: no test directories or hidden segments."""
    return sorted(
        f for f in files
        if f.endswith(".py") and f.split("/", 1)[0] not in _TEST_DIRS
        and not any(part.startswith(".") for part in f.split("/"))
    )


# ---------------------------------------------------------------------------
# Hook scaffolding
# ---------------------------------------------------------------------------


def _caps(profile: Mapping[str, Any], category: str, name: str) -> dict[str, Any]:
    for entry in (profile.get("capabilities") or {}).get(category) or []:
        if entry.get("name") == name:
            return dict(entry)
    return {"configured": False, "installed": False, "paths": []}


def _ready(cap: Mapping[str, Any]) -> bool:
    return bool(cap.get("configured") and cap.get("installed"))


def _hook(name: str, kind: str, command: str, ready: bool, description: str, **meta: Any) -> dict[str, Any]:
    if kind not in HOOK_KINDS:
        raise ValueError(f"unknown hook kind {kind!r}")
    return {"name": name, "kind": kind, "command": command, "optional": not ready, "description": description,
            **meta}


def _native(name: str, kind: str, command: str, configured: bool, description: str) -> dict[str, Any]:
    """An external native hook: always scaffolded ``optional`` (init never runs repo tools such as `npm test`);
    the repo owner promotes it to required once it passes (or is baselined) on this repository."""
    note = " Configured and installed here: make it required once it passes on this repository." if configured else ""
    return _hook(name, kind, command, False, description + note)


def _placeholder(kind: str) -> str:
    return f"sh -c 'echo \"factonio: declare a real {kind} check for this repository\" >&2; exit 1'"


def _code_health_hook() -> dict[str, Any]:
    return _hook("code-health", "code_health",
                 f"{JSCPD} --min-lines 10 --min-tokens 70 --threshold 5 --silent --reporters console --gitignore .",
                 False, "DRY clone check template (wire in a CRAP / complexity checker to make it required).",
                 **CODE_HEALTH_DEFAULTS)


# Stack -> fallback mutation template when no mutation tool is configured (always scaffolded optional).
_MUTATION_TEMPLATES: dict[str, str] = {
    "python": "mutmut run", "js_ts": "npx --no-install stryker run", "go": "gremlins unleash",
    "rust": "cargo mutants --in-place",
}


def _mutation_hook(profile: Mapping[str, Any], files: set[str]) -> dict[str, Any]:
    """An optional `mutation` hook for the first configured mutation tool of the matched stacks (else the first
    stack's template): fresh init never runs an external mutator (decision d_4faa683498c2)."""
    stacks = list(profile.get("stack_profiles") or [])
    tools = [e for e in (profile.get("capabilities") or {}).get("mutation_tools") or [] if e.get("configured")]
    tools = [e for s in stacks for e in tools if e.get("stack") == s]
    meta = dict(MUTATION_DEFAULTS)
    if tools:
        command, ready = str(tools[0]["command"]), _ready(tools[0])
        if tools[0]["name"] == "python-mutation-check" and MUTATION_MANIFEST in files:
            meta["manifest_path"] = MUTATION_MANIFEST
    else:
        command = next((_MUTATION_TEMPLATES[s] for s in stacks if s in _MUTATION_TEMPLATES), _placeholder("mutation"))
        ready = False
    return _native("mutation", "mutation", command, ready,
                   "Differential mutation testing of changed code (kill-rate floor vs FACTONIO_BASE_REF).") | meta


def _python_hooks(profile: Mapping[str, Any], files: set[str], sources: Mapping[str, str],
                  template: Optional[str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    planned: dict[str, str] = {}
    if ARCHITECTURE_TEST in files:
        arch = _hook("architecture", "architecture", f"python3 -m unittest {ARCHITECTURE_TEST} -v", True,
                     "Repository architecture invariants test.")
    else:
        if template is None:
            raise ValueError("templates/python_architecture_invariants.py is required to scaffold a Python harness")
        planned[ARCHITECTURE_CHECK] = template
        baseline = compute_python_architecture_baseline(sources)
        planned[ARCHITECTURE_BASELINE] = json.dumps(baseline, indent=2, sort_keys=True) + "\n"
        arch = _hook("architecture", "architecture", f"python3 {ARCHITECTURE_CHECK}", True,
                     "Ratcheted ADP (no new cycles) + Pure Core (no new I/O imports) vs architecture_baseline.json.")
    hypothesis = _caps(profile, "property_frameworks", "hypothesis")
    prop_files = sorted(f for f in files if f == "tests/property_tests.py"
                        or (f.startswith("tests/test_") and "propert" in f and f.endswith(".py")))
    if prop_files and _ready(hypothesis):
        prop = _native("property-tests", "property_test",
                       f"uv run --with hypothesis python3 -m unittest {' '.join(prop_files)} -v", True,
                       "Hypothesis property tests.")
    else:
        prop = _hook("property-tests", "property_test",
                     "uv run --with hypothesis python3 -m unittest discover -s tests -p 'test_*propert*.py'", False,
                     "Hypothesis property-test template (add tests/test_*properties*.py).")
    return [arch, prop], planned


def _js_hooks(profile: Mapping[str, Any], files: set[str]) -> list[dict[str, Any]]:
    cruiser = _caps(profile, "architecture_linters", "dependency-cruiser")
    config = (cruiser.get("paths") or [".dependency-cruiser.js"])[0]
    # `--ignore-known` takes an optional file operand: name it so the target directory is never consumed as one.
    known = f" --ignore-known {KNOWN_VIOLATIONS}" if KNOWN_VIOLATIONS in files else ""
    target = "src" if any(f.startswith("src/") for f in files) else "."
    # Declaring the dependency is not enough: the rules file must exist for depcruise to have anything to check.
    has_rules = bool(cruiser.get("paths"))
    arch = _native("architecture-js", "architecture", f"npx --no-install depcruise --config {config}{known} {target}",
                   _ready(cruiser) and has_rules, "dependency-cruiser rules (ratcheted by the known-violations baseline).")
    fast_check = _caps(profile, "property_frameworks", "fast-check")
    tests = (profile.get("commands") or {}).get("test") or []
    test_cmd = next((c for c in tests if c in NODE_TEST_COMMANDS), None)
    prop = _native("property-tests-js", "property_test", test_cmd or "npm test", _ready(fast_check) and bool(test_cmd),
                   "fast-check properties run by the package test script.")
    return [arch, prop]


def _go_hooks(profile: Mapping[str, Any]) -> list[dict[str, Any]]:
    vet = _caps(profile, "typecheckers", "go-vet")
    depguard = _caps(profile, "architecture_linters", "depguard")
    fuzz = _caps(profile, "property_frameworks", "go-fuzz")
    rapid = _caps(profile, "property_frameworks", "rapid")
    go_ready = _ready(fuzz) or _ready(rapid)
    return [
        _native("go-vet", "static_check", "go vet ./...", _ready(vet), "go vet over every package."),
        _native("architecture-go", "architecture", "golangci-lint run --enable depguard --new-from-rev=HEAD",
                _ready(depguard), "depguard import rules, new issues only (ratcheted against HEAD)."),
        _native("property-tests-go", "property_test", "go test -run '^Fuzz' ./..." if _ready(fuzz) else "go test ./...",
                go_ready, "Go fuzz seed corpora / rapid properties."),
    ]


def _rust_hooks(profile: Mapping[str, Any]) -> list[dict[str, Any]]:
    workspace = _caps(profile, "architecture_linters", "rust-workspace")
    proptest = _caps(profile, "property_frameworks", "proptest")
    return [
        _native("architecture-rust", "architecture", "cargo check --workspace", _ready(workspace),
                "Cargo workspace crate boundaries compile."),
        _native("property-tests-rust", "property_test", "cargo test", _ready(proptest), "proptest properties."),
    ]


def _generic_hooks() -> list[dict[str, Any]]:
    return [
        _hook("architecture", "architecture", _placeholder("architecture"), False, "Template: no architecture check."),
        _hook("property-tests", "property_test", _placeholder("property_test"), False, "Template: no property tests."),
    ]


def scaffold_hooks_for_profile(
    profile: Mapping[str, Any],
    *,
    files: Iterable[str] = (),
    python_sources: Optional[Mapping[str, str]] = None,
    template_text: Optional[str] = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """``(schema-v2 hooks, planned .factonio/ files)`` for a fresh repository's detected stacks.

    Only the Python `architecture` hook is required (the repo's own invariants test, or the stdlib checker
    ratcheted against a generated baseline); every external native hook and template (the `mutation` hook
    included) is ``optional``, so
    ``init`` never runs a repo tool and ``init --prove`` never fails on a missing tool or legacy debt."""
    file_set = set(files)
    stacks = list(profile.get("stack_profiles") or ["generic"])
    hooks: list[dict[str, Any]] = []
    planned: dict[str, str] = {}
    if "python" in stacks:
        py_hooks, planned = _python_hooks(profile, file_set, python_sources or {}, template_text)
        hooks += py_hooks
    if "js_ts" in stacks:
        hooks += _js_hooks(profile, file_set)
    if "go" in stacks:
        hooks += _go_hooks(profile)
    if "rust" in stacks:
        hooks += _rust_hooks(profile)
    return (hooks or _generic_hooks()) + [_code_health_hook(), _mutation_hook(profile, file_set)], planned
