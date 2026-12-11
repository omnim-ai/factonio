"""Pure decision core for stack-agnostic harness scaffolding (Pure Core layer, zero I/O imports).

`harness/` (the I/O shell) pre-scans the repository and injects ``which``; this module only decides:
which stack profiles match, which verification capabilities are configured / installed, which ratcheted
schema-v2 hooks to scaffold, and the Python architecture baseline (ADP cycles, Pure Core I/O imports and
SDP violations) that lets a legacy repo pass `harness init --prove` while any NEW violation fails.
"""

from __future__ import annotations

import ast
import json
import re
import shlex
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any, Callable, Collection, Iterable, Mapping, Optional

from ..foundation.registries import (
    CAPABILITY_CATEGORIES,
    HOOK_KINDS,
    QUINT_RUN_COMMAND,
    REPORT_PARSER_REGISTRY,
    STACK_PACK_REGISTRY,
    StackPack,
    merge_stack_pack_metadata as merge_stack_pack_metadata,
    token_stack_ids,
    validate_report_config,
)

DEFAULT_IO_IMPORTS: frozenset[str] = frozenset({
    "subprocess", "socket", "urllib", "http", "sqlite3", "ftplib", "smtplib", "ssl", "shutil", "tempfile",
    "fcntl", "multiprocessing", "asyncio", "webbrowser",
})
PURE_CORE_NAMES: frozenset[str] = frozenset({"domain", "core", "validators", "vocabulary", "models", "rules", "policy"})
ARCHITECTURE_TEST = "tests/test_architecture_invariants.py"
ARCHITECTURE_CHECK = ".factonio/architecture_check.py"
ARCHITECTURE_BASELINE = ".factonio/architecture_baseline.json"
ARCHITECTURE_SARIF = "build/factonio/architecture-python.sarif"
# The scaffolded required `architecture` hook (`--base` defaults to `FACTONIO_BASE_REF`, so it ratchets in Verify).
ARCHITECTURE_COMMAND = f"mkdir -p build/factonio && python3 {ARCHITECTURE_CHECK} --sarif {ARCHITECTURE_SARIF}"
JSCPD = "npx --yes jscpd@4.0.5"
KNOWN_VIOLATIONS = ".dependency-cruiser-known-violations.json"
CODE_HEALTH_DEFAULTS: dict[str, Any] = {"max_crap": 10, "max_clone_percent": 5, "changed_only": True}
MUTATION_DEFAULTS: dict[str, Any] = {"min_kill_rate": 80, "max_mutants": 50, "changed_only": True}
MUTATION_CHECK = "tools/mutation_check.py"
MUTATION_MANIFEST = ".factonio/mutation_manifest.json"
_TEST_DIRS = frozenset({"tests", "test", "spec", "__tests__"})


# Stack profiles are the checked-in `StackPack` records in `STACK_PACK_REGISTRY` (registration order).
StackProfile = StackPack


def stack_packs() -> tuple[StackPack, ...]:
    """Every registered `StackPack` in registration order; fails closed when none is registered yet."""
    packs = tuple(pack for _, pack in STACK_PACK_REGISTRY.items())
    if not packs:
        raise RuntimeError("STACK_PACK_REGISTRY is empty: adapters.register_builtin_adapters() has not run")
    return packs


def optional_hook_stacks() -> tuple[str, ...]:
    """Ids of the stacks whose pack scaffolds always-optional native `default_hooks`."""
    return tuple(p.id for p in stack_packs() if p.optional_hooks)


def __getattr__(name: str) -> Any:
    """Registry-derived legacy constants, computed on access so they always reflect `STACK_PACK_REGISTRY`."""
    if name == "STACK_PROFILES":
        return stack_packs()
    if name == "OPTIONAL_HOOK_STACKS":
        return optional_hook_stacks()
    if name == "_OPTIONAL_STACK_HOOKS":
        return _optional_stack_hook_rows()
    if name == "_MUTATION_TEMPLATES":
        return _mutation_templates()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Non-hidden `harness.schema.SKIP_DIRS` (vendored / build output): never a polyglot subproject.
_VENDOR_DIRS = frozenset({
    "node_modules", "venv", "env", "__pycache__", "dist", "build", "target", "vendor", "coverage", "site-packages",
})


@dataclass(frozen=True)
class CapabilitySpec:
    """One detectable tool: configured when a path pattern, a declared dependency or ``probe`` matches;
    installed when ``binary`` is on ``PATH`` or a repo-local ``installs`` path (``node_modules/...``,
    ``vendor/bin/...``) exists. A package runner such as ``npx`` never counts as the tool itself. In a Gradle
    repository (`jvm_gradle_runner`) a spec with a ``gradle_task`` runs ``<runner> <gradle_task>`` instead."""

    category: str
    name: str
    stack: str
    binary: Optional[str] = None
    command: Optional[str] = None
    patterns: tuple[str, ...] = ()
    deps: tuple[str, ...] = ()
    probe: Optional[Callable[[Mapping[str, Any]], bool]] = None
    installs: tuple[str, ...] = ()
    gradle_task: Optional[str] = None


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


def _mentions(keys: tuple[str, ...], needle: str) -> Callable[[Mapping[str, Any]], bool]:
    """Case-insensitive ``needle`` in any of the pre-read manifest texts ``keys`` (build files, Gemfile, mix.exs)."""
    return lambda m: any(needle in str(m.get(k) or "").lower() for k in keys)


def _declares(keys: tuple[str, ...], needle: str) -> Callable[[Mapping[str, Any]], bool]:
    """Case-insensitive ``needle`` as a token in any of ``keys``: no letter/digit before it and no lowercase
    letter/digit after it, so ``checkstyleMain`` matches but ``projects.ktlintCliReporterCheckstyle`` does not."""
    rx = re.compile(rf"(?<![A-Za-z0-9])(?i:{re.escape(needle)})(?![a-z0-9])")
    return lambda m: any(rx.search(str(m.get(k) or "")) for k in keys)


def _python_dependency_tables(manifests: Mapping[str, Any]) -> list[Any]:
    pyproject = manifests.get("pyproject") or {}
    poetry_groups = _dig(pyproject, "tool", "poetry", "group")
    groups = [*(_dig(pyproject, "project", "optional-dependencies") or {}).values(),
              *(_dig(pyproject, "dependency-groups") or {}).values(),
              *(_dig(g, "dependencies") for g in (poetry_groups.values() if isinstance(poetry_groups, dict) else ()))]
    return [_dig(pyproject, "project", "dependencies"), _dig(pyproject, "tool", "poetry", "dependencies"),
            _dig(pyproject, "tool", "poetry", "dev-dependencies"), *groups,
            str(manifests.get("requirements") or "").splitlines()]


def _node_dependency_tables(manifests: Mapping[str, Any]) -> list[Any]:
    pkg = manifests.get("package_json") or {}
    return [pkg.get("dependencies"), pkg.get("devDependencies")]


def _pep503(name: str) -> str:
    """PEP 503 normalized Python distribution name: ``OpenTelemetry_SDK`` and ``opentelemetry.sdk`` are equal."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _declares_dependency(tables: Callable[[Mapping[str, Any]], list[Any]], *names: str,
                         normalize: Callable[[str], str] = str) -> Callable[[Mapping[str, Any]], bool]:
    """Any of ``names`` declared in the dependency ``tables`` of one ecosystem only (no cross-manifest leak),
    compared after that ecosystem's ``normalize``."""
    wanted = {normalize(name) for name in names}
    return lambda m: bool({normalize(name) for name in _table_names(tables(m))} & wanted)


_GO_INDIRECT_RE = re.compile(r"//\s*indirect\b")


def go_direct_requires(text: Any) -> list[str]:
    """Module paths of ``go.mod`` ``require`` directives (single lines and ``require (`` blocks) whose line is not
    marked ``// indirect``."""
    out: list[Optional[str]] = []
    in_block = False
    for raw in text.splitlines() if isinstance(text, str) else []:
        code = _strip_go_comment(raw)
        tokens = code.split()
        direct = not _GO_INDIRECT_RE.match(raw[len(code):].strip())
        if in_block:
            in_block = tokens != [")"]
            if len(tokens) == 2 and direct:
                out.append(_go_path(tokens[0]))
        elif re.fullmatch(r"require\s*\(", code.strip()):
            in_block = True
        elif len(tokens) == 3 and tokens[0] == "require" and direct:
            out.append(_go_path(tokens[1]))
    return [p for p in out if p]


def _requires_go_module(module: str) -> Callable[[Mapping[str, Any]], bool]:
    return lambda m: any(p == module or p.startswith(f"{module}/") for p in go_direct_requires(m.get("go_mod")))


_CARGO_DEP_TABLES: tuple[tuple[str, ...], ...] = (("dependencies",), ("dev-dependencies",),
                                                  ("workspace", "dependencies"))


def _cargo_tables(cargo: Any) -> list[Any]:
    targets = _dig(cargo, "target")
    per_target = targets.values() if isinstance(targets, dict) else ()
    return [*(_dig(cargo, *path) for path in _CARGO_DEP_TABLES),
            *(_dig(target, kind) for target in per_target for kind in ("dependencies", "dev-dependencies"))]


def _cargo_package(key: str, spec: Any) -> str:
    """The crate a dependency entry resolves to: its non-empty ``package`` rename, else its table key."""
    package = spec.get("package") if isinstance(spec, dict) else None
    return package if isinstance(package, str) and package.strip() else key


def cargo_dependency_names(cargo: Any) -> set[str]:
    """Crate names (``-`` read as ``_``, as crates.io does) of the `_CARGO_DEP_TABLES` and ``[target.*]``
    dependency tables of ``Cargo.toml``, honoring ``package = "..."`` renames."""
    return {_cargo_package(str(key), spec).replace("-", "_") for table in _cargo_tables(cargo)
            if isinstance(table, dict) for key, spec in table.items()}


def _cargo_declares(*crates: str) -> Callable[[Mapping[str, Any]], bool]:
    wanted = {crate.replace("-", "_") for crate in crates}
    return lambda m: bool(wanted & cargo_dependency_names(m.get("cargo_toml")))


def _cargo_uses_kani(m: Mapping[str, Any]) -> bool:
    """Kani proof evidence in the root ``Cargo.toml``: a ``[package|workspace.metadata.kani]`` table, a ``kani`` /
    ``kani-verifier`` dependency, or ``cfg(kani)`` in a ``[lints.rust]`` / ``[workspace.lints.rust]``
    ``unexpected_cfgs`` ``check-cfg`` list."""
    cargo = m.get("cargo_toml")
    check_cfgs = [_dig(cargo, *prefix, "lints", "rust", "unexpected_cfgs", "check-cfg") for prefix in ((), ("workspace",))]
    return (any(_dig(cargo, table, "metadata", "kani") is not None for table in ("package", "workspace"))
            or _cargo_declares("kani", "kani-verifier")(m)
            or any(isinstance(cfgs, list) and "cfg(kani)" in cfgs for cfgs in check_cfgs))


_JVM_BUILD = ("pom_xml", "gradle_build", "gradle_catalog")
# golangci-lint config files, in the order `harness/detect` reads the first one for the capability probes.
GOLANGCI_CONFIGS: tuple[str, ...] = (".golangci.yml", ".golangci.yaml", ".golangci.toml", ".golangci.json")
_MAVEN = "mvn -B"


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
    CapabilitySpec("architecture_linters", "go-arch-lint", "go", "go-arch-lint", "go-arch-lint check",
                   (".go-arch-lint.yml", ".go-arch-lint.yaml")),
    # No config file: cargo-modules' acyclic check is only ever listed as installed, never adopted.
    CapabilitySpec("architecture_linters", "cargo-modules", "rust", "cargo-modules",
                   "cargo modules dependencies --lib --acyclic"),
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
    CapabilitySpec("formal_verifiers", "kani", "rust", "cargo-kani", "env RUSTC_WRAPPER= cargo kani",
                   probe=_cargo_uses_kani),
    CapabilitySpec("formal_verifiers", "lean4", "any", "lake", "lake build",
                   ("lakefile.lean", "lakefile.toml", "lean-toolchain")),
    CapabilitySpec("formal_verifiers", "cbmc", "any", "cbmc", "cbmc --unwinding-assertions",
                   (".cbmc.json", "cbmc.json", "proofs/cbmc/", "cbmc/")),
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
    CapabilitySpec("linters", "ruff", "python", "ruff", "uvx ruff check .", ("ruff.toml", ".ruff.toml"), ("ruff",),
                   _has_key("pyproject", "tool", "ruff")),
    CapabilitySpec("linters", "oxlint", "js_ts", "oxlint", "npx --no-install oxlint", (".oxlintrc.json",), ("oxlint",),
                   installs=_node_installs("oxlint", "oxlint")),
    CapabilitySpec("linters", "golangci-lint", "go", "golangci-lint", "golangci-lint run", GOLANGCI_CONFIGS),
    CapabilitySpec("linters", "clippy-sarif", "rust", "clippy-sarif"),
    CapabilitySpec("typecheckers", "tsrs", "js_ts", "tsrs", "npx --no-install tsrs --noEmit", deps=("tsrs",),
                   installs=_node_installs("tsrs", "tsrs")),
    CapabilitySpec("test_runners", "pytest", "python", "pytest", "python3 -m pytest",
                   ("pytest.ini", "conftest.py", "tests/conftest.py"), ("pytest",), _has_key("pyproject", "tool", "pytest")),
    CapabilitySpec("test_runners", "coverage-py", "python", "coverage", patterns=(".coveragerc",),
                   deps=("coverage", "pytest-cov"), probe=_has_key("pyproject", "tool", "coverage")),
    CapabilitySpec("test_runners", "vitest", "js_ts", "vitest",
                   patterns=("vitest.config.ts", "vitest.config.mts", "vitest.config.js", "vitest.config.mjs"),
                   deps=("vitest",), installs=_node_installs("vitest", "vitest")),
    CapabilitySpec("test_runners", "bun-test", "js_ts", "bun", patterns=("bunfig.toml",),
                   probe=lambda m: "bun test" in str(_dig(m.get("package_json"), "scripts", "test") or "")),
    CapabilitySpec("test_runners", "gotestsum", "go", "gotestsum"),
    CapabilitySpec("test_runners", "gcov2lcov", "go", "gcov2lcov"),
    CapabilitySpec("test_runners", "cargo-llvm-cov", "rust", "cargo-llvm-cov"),
    CapabilitySpec("architecture_linters", "cargo-deny", "rust", "cargo-deny", "cargo deny check",
                   ("deny.toml", ".deny.toml", ".cargo/deny.toml", ".config/deny.toml")),
    CapabilitySpec("code_health_tools", "gocyclo", "go", "golangci-lint", probe=_has_text("golangci", "gocyclo")),
    # Optional-hook stacks: same categories; every hook scaffolded from them stays optional.
    CapabilitySpec("code_health_tools", "spotbugs", "jvm", "mvn", f"{_MAVEN} spotbugs:check",
                   ("spotbugs-exclude.xml",), probe=_declares(_JVM_BUILD, "spotbugs"), gradle_task="spotbugsMain"),
    CapabilitySpec("code_health_tools", "checkstyle", "jvm", "mvn", f"{_MAVEN} checkstyle:check",
                   ("checkstyle.xml", "config/checkstyle/checkstyle.xml"), probe=_declares(_JVM_BUILD, "checkstyle"),
                   gradle_task="checkstyleMain"),
    CapabilitySpec("code_health_tools", "ktlint", "jvm", "ktlint", "ktlint", probe=_declares(_JVM_BUILD, "ktlint")),
    CapabilitySpec("property_frameworks", "jqwik", "jvm", "mvn", f"{_MAVEN} test", probe=_declares(_JVM_BUILD, "jqwik"),
                   gradle_task="test"),
    CapabilitySpec("mutation_tools", "pitest", "jvm", "mvn", f"{_MAVEN} org.pitest:pitest-maven:mutationCoverage",
                   probe=_declares(_JVM_BUILD, "pitest"), gradle_task="pitest"),
    CapabilitySpec("code_health_tools", "detekt", "jvm", "detekt",
                   "detekt --report sarif:build/reports/detekt/detekt.sarif", ("detekt.yml", "config/detekt/detekt.yml"),
                   probe=_declares(_JVM_BUILD, "detekt"), gradle_task="detekt"),
    CapabilitySpec("code_health_tools", "ktlint-gradle", "jvm",
                   probe=_declares(_JVM_BUILD, "org.jlleitschuh.gradle.ktlint"),
                   gradle_task="ktlintCheck"),
    CapabilitySpec("code_health_tools", "spotless", "jvm", "mvn", f"{_MAVEN} spotless:check",
                   probe=_declares(_JVM_BUILD, "spotless"), gradle_task="spotlessCheck"),
    CapabilitySpec("architecture_linters", "konsist", "jvm", "mvn", f"{_MAVEN} test",
                   probe=_declares(_JVM_BUILD, "konsist"), gradle_task="test"),
    CapabilitySpec("architecture_linters", "archunit", "jvm", "mvn", f"{_MAVEN} test",
                   probe=_declares(_JVM_BUILD, "archunit"), gradle_task="test"),
    CapabilitySpec("architecture_linters", "netarchtest", "dotnet", "dotnet", "dotnet test",
                   probe=_declares(("dotnet_proj",), "NetArchTest.Rules")),
    CapabilitySpec("architecture_linters", "archunitnet", "dotnet", "dotnet", "dotnet test",
                   probe=_declares(("dotnet_proj",), "TngTech.ArchUnitNET")),
    CapabilitySpec("architecture_linters", "deptrac", "php", "deptrac", "vendor/bin/deptrac analyse",
                   ("deptrac.yaml", "deptrac.yml", "depfile.yaml"),
                   ("qossmic/deptrac", "qossmic/deptrac-shim", "deptrac/deptrac"), installs=("vendor/bin/deptrac",)),
    CapabilitySpec("architecture_linters", "phpat", "php", "phpstan", "vendor/bin/phpstan analyse", deps=("phpat/phpat",),
                   installs=("vendor/bin/phpstan",)),
    CapabilitySpec("architecture_linters", "packwerk", "ruby", "packwerk", "bundle exec packwerk check",
                   ("packwerk.yml",), probe=_mentions(("gemfile",), "packwerk")),
    CapabilitySpec("architecture_linters", "boundary", "elixir", "mix", "mix compile --warnings-as-errors",
                   probe=_declares(("mix_exs",), ":boundary")),
    CapabilitySpec("property_frameworks", "kotest-property", "jvm", "mvn", f"{_MAVEN} test",
                   probe=_declares(_JVM_BUILD, "kotest-property"), gradle_task="test"),
    CapabilitySpec("code_health_tools", "dotnet-format", "dotnet", "dotnet", "dotnet format --verify-no-changes",
                   (".editorconfig",)),
    CapabilitySpec("property_frameworks", "fscheck", "dotnet", "dotnet", "dotnet test",
                   probe=_mentions(("dotnet_proj",), "fscheck")),
    CapabilitySpec("mutation_tools", "stryker-net", "dotnet", "dotnet-stryker", "dotnet stryker",
                   ("stryker-config.json",), probe=_mentions(("dotnet_tools",), "dotnet-stryker")),
    CapabilitySpec("code_health_tools", "rubocop", "ruby", "rubocop", "bundle exec rubocop", (".rubocop.yml",),
                   probe=_mentions(("gemfile",), "rubocop")),
    CapabilitySpec("typecheckers", "phpstan", "php", "phpstan", "vendor/bin/phpstan analyse",
                   ("phpstan.neon", "phpstan.neon.dist", "phpstan.dist.neon"), ("phpstan/phpstan",),
                   installs=("vendor/bin/phpstan",)),
    CapabilitySpec("typecheckers", "psalm", "php", "psalm", "vendor/bin/psalm", ("psalm.xml", "psalm.xml.dist"),
                   ("vimeo/psalm",), installs=("vendor/bin/psalm",)),
    CapabilitySpec("mutation_tools", "infection", "php", "infection", "vendor/bin/infection",
                   ("infection.json", "infection.json5", "infection.json.dist", "infection.json5.dist"),
                   ("infection/infection",), installs=("vendor/bin/infection",)),
    CapabilitySpec("typecheckers", "dialyzer", "elixir", "mix", "mix dialyzer", probe=_mentions(("mix_exs",), "dialyxir")),
    CapabilitySpec("code_health_tools", "credo", "elixir", "mix", "mix credo --strict", (".credo.exs",),
                   probe=_mentions(("mix_exs",), ":credo")),
    CapabilitySpec("code_health_tools", "clang-tidy", "cpp", "clang-tidy", "run-clang-tidy -p build", (".clang-tidy",)),
    CapabilitySpec("code_health_tools", "cppcheck", "cpp", "cppcheck", "cppcheck --error-exitcode=1 --quiet .",
                   (".cppcheck", "cppcheck.cfg")),
    CapabilitySpec("test_runners", "maven-surefire", "jvm", "mvn", f"{_MAVEN} test", ("pom.xml",), gradle_task="test"),
    CapabilitySpec("test_runners", "gradle-test", "jvm", "gradle", "gradle test",
                   ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"), gradle_task="test"),
    CapabilitySpec("test_runners", "dotnet-test", "dotnet", "dotnet", "dotnet test",
                   probe=_declares(("dotnet_proj",), "Microsoft.NET.Test.Sdk")),
    CapabilitySpec("test_runners", "phpunit", "php", "phpunit", "vendor/bin/phpunit", ("phpunit.xml", "phpunit.xml.dist"),
                   ("phpunit/phpunit",), installs=("vendor/bin/phpunit",)),
    CapabilitySpec("test_runners", "rspec", "ruby", "rspec", "bundle exec rspec", (".rspec", "spec/spec_helper.rb"),
                   probe=_mentions(("gemfile",), "rspec")),
    CapabilitySpec("test_runners", "minitest", "ruby", "rake", "bundle exec rake test", ("test/test_helper.rb",),
                   probe=_mentions(("gemfile",), "minitest")),
    CapabilitySpec("test_runners", "exunit", "elixir", "mix", "mix test", ("test/test_helper.exs",)),
    CapabilitySpec("test_runners", "ctest", "cpp", "ctest", "ctest --test-dir build --output-on-failure",
                   ("CMakeLists.txt",)),
    CapabilitySpec("tracing_sdks", "opentelemetry-python", "python", probe=_declares_dependency(
        _python_dependency_tables, "opentelemetry-api", "opentelemetry-sdk", "opentelemetry-distro", normalize=_pep503)),
    CapabilitySpec("tracing_sdks", "opentelemetry-js", "js_ts", probe=_declares_dependency(
        _node_dependency_tables, "@opentelemetry/api", "@opentelemetry/sdk-node", "@opentelemetry/sdk-trace-base",
        "@opentelemetry/sdk-trace-node", "@opentelemetry/sdk-trace-web")),
    CapabilitySpec("tracing_sdks", "opentelemetry-go", "go", probe=_requires_go_module("go.opentelemetry.io/otel")),
    CapabilitySpec("tracing_sdks", "opentelemetry-rust", "rust",
                   probe=_cargo_declares("opentelemetry", "opentelemetry_sdk", "tracing-opentelemetry")),
)
LOCAL_INSTALL_PATHS: tuple[str, ...] = tuple(sorted({p for spec in CAPABILITY_SPECS for p in spec.installs}))
_GRADLE_TASKS: dict[str, str] = {spec.name: spec.gradle_task for spec in CAPABILITY_SPECS if spec.gradle_task}
GRADLE_MARKERS = frozenset({"build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "gradlew"})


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


def _table_names(tables: Iterable[Any]) -> set[str]:
    specs = (s.strip() for table in tables for s in _strings(table))
    return {m.group(0).lower() for m in map(_DEP_NAME_RE.match, specs) if m}


def dependency_names(manifests: Mapping[str, Any]) -> set[str]:
    """Lower-cased dependency names declared by pyproject, requirements, package.json, Cargo.toml, composer.json
    and go.mod."""
    cargo = manifests.get("cargo_toml") or {}
    composer = manifests.get("composer_json") or {}
    names = _table_names([
        *_python_dependency_tables(manifests), *_node_dependency_tables(manifests), cargo.get("dependencies"),
        cargo.get("dev-dependencies"), _dig(cargo, "workspace", "dependencies"),
        _dig(composer, "require"), _dig(composer, "require-dev"),
    ])
    names.update(word.split("/")[-1].lower() for word in str(manifests.get("go_mod") or "").split() if "/" in word)
    return names


def manifest_names(file_set: Iterable[str]) -> dict[str, set[str]]:
    """File names by directory: ``""`` for the root plus every 1-level subdirectory that is not hidden, a
    top-level test directory or a vendored / build-output directory."""
    out: dict[str, set[str]] = {"": set()}
    for rel in file_set:
        head, sep, tail = rel.partition("/")
        if not sep:
            out[""].add(rel)
        elif "/" not in tail and _is_project_dir(head):
            out.setdefault(head, set()).add(tail)
    return out


def _is_project_dir(name: str) -> bool:
    return bool(name) and name[0] not in ".-" and name not in _TEST_DIRS and name not in _VENDOR_DIRS


def matched_manifests(profile: StackPack, names: Iterable[str]) -> list[str]:
    """Sorted ``names`` that are a manifest of ``profile`` (``*.ext`` patterns match by suffix)."""
    exact = {m for m in profile.manifests if not m.startswith("*")}
    suffixes = tuple(m[1:] for m in profile.manifests if m.startswith("*"))
    return sorted(n for n in names if n in exact or (n.endswith(suffixes) and n not in suffixes))


def detect_stack_profiles(stack: Iterable[str], file_set: set[str]) -> list[str]:
    """Matched profile ids in `stack_packs` order, or ``["generic"]`` when none match: a stack token, a root
    manifest (``*.sln`` style patterns included) or one in a 1-level project subdirectory (`manifest_names`)."""
    tokens = set(stack)
    names = set().union(*manifest_names(file_set).values())
    matched = [
        p.id for p in stack_packs()
        if p.id != "generic" and (tokens & set(p.stack_tokens) or matched_manifests(p, names))
    ]
    return matched or ["generic"]


def jvm_gradle_runner(file_set: Iterable[str]) -> Optional[str]:
    """``"./gradlew"`` / ``"gradle"`` when the repository builds with Gradle, ``None`` for Maven or no JVM build.

    A root ``pom.xml`` means Maven; a root `GRADLE_MARKERS` file means Gradle (``./gradlew`` iff a root ``gradlew``).
    With no root JVM manifest, ``gradle`` only when a 1-level project directory has a Gradle marker and none has a
    ``pom.xml``."""
    dirs = manifest_names(file_set)
    root = dirs.pop("")
    if "pom.xml" in root:
        return None
    if root & GRADLE_MARKERS:
        return _gradle_tool(root)
    if any("pom.xml" in names for names in dirs.values()):
        return None
    return "gradle" if any(names & GRADLE_MARKERS for names in dirs.values()) else None


def _gradle_tool(names: set[str]) -> str:
    return "./gradlew" if "gradlew" in names else "gradle"


def _capability(spec: CapabilitySpec, file_set: set[str], manifests: Mapping[str, Any], deps: set[str],
                which: Callable[[str], Optional[str]], local: set[str],
                runner: Optional[str] = None) -> Optional[dict[str, Any]]:
    paths = sorted(f for f in file_set if any(_path_matches(f, p) for p in spec.patterns))[:20]
    configured = bool(paths) or bool(deps & set(spec.deps)) or bool(spec.probe and spec.probe(manifests))
    command = spec.command
    if runner and spec.gradle_task:
        # A Gradle task exists only once its plugin is configured: the runner alone never lists the tool.
        command = f"{runner} {spec.gradle_task}"
        installed = configured and ("gradlew" in file_set or which("gradle") is not None)
    else:
        installed = bool(local & set(spec.installs)) or (bool(spec.binary) and which(spec.binary or "") is not None)
    if not configured and not installed:
        return None
    return {"name": spec.name, "stack": spec.stack, "configured": configured, "installed": installed,
            "command": command, "paths": paths}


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
    deps = dependency_names(manifests)
    local = set(local_installs)
    runner = jvm_gradle_runner(file_set)
    out: dict[str, list[dict[str, Any]]] = {c: [] for c in CAPABILITY_CATEGORIES}
    for spec in CAPABILITY_SPECS:
        if spec.stack != "any" and spec.stack not in stack_profiles:
            continue
        entry = _capability(spec, file_set, manifests, deps, which, local, runner)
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


_GRADLE_SKIPS = (("/*", "*/"), ("//", "\n"), ('"""', '"""'), ("'''", "'''"))
_BLOCK_COMMENT_RE = re.compile(r"(/\*)|\*/")


def _gradle_skip_end(text: str, index: int, opener: str, closer: str) -> int:
    """Start of the ``closer`` ending the region opened at ``index`` (``/* */`` nest, as in Kotlin), or -1."""
    if opener != "/*":
        return text.find(closer, index + len(opener))
    depth = 0
    for match in _BLOCK_COMMENT_RE.finditer(text, index):
        depth += 1 if match.group(1) else -1
        if depth == 0:
            return match.start()
    return -1


def _quote_after(quote: str, escaped: bool, ch: str) -> tuple[str, bool]:
    """``(quote, escaped)`` after ``ch`` inside a ``quote``-delimited string: ``\\`` escapes the next character."""
    if escaped:
        return quote, False
    return ("" if ch == quote else quote), ch == "\\"


def _gradle_skip(text: str, index: int) -> Optional[tuple[str, int]]:
    """``(replacement, resume index)`` for a comment or triple-quoted string opening at ``index`` (newlines kept; a
    string keeps only its delimiters), ``("", -1)`` when unterminated, else None."""
    for opener, closer in _GRADLE_SKIPS:
        if text.startswith(opener, index):
            end = _gradle_skip_end(text, index, opener, closer)
            if end == -1:
                return "", -1
            keep = opener if opener == closer else ""
            return keep + "\n" * text.count("\n", index, end) + keep, end + len(closer.strip("\n"))
    return None


def _strip_gradle_comments(text: str) -> str:
    """``text`` without (nested) ``/* */`` blocks, ``//`` comments outside quotes, or triple-quoted string contents
    (newlines kept); an unterminated block or triple-quoted string drops the rest."""
    out: list[str] = []
    quote, escaped, index = "", False, 0
    while index < len(text):
        ch = text[index]
        skip = None if quote else _gradle_skip(text, index)
        if skip is not None:
            if skip[1] == -1:
                break
            out.append(skip[0])
            index = skip[1]
            continue
        if quote:
            quote, escaped = ("", False) if ch == "\n" else _quote_after(quote, escaped, ch)
        elif ch in "'\"":
            quote = ch
        out.append(ch)
        index += 1
    return "".join(out)


def _gradle_args(text: str, start: int, paren: bool) -> tuple[list[str], int]:
    """Top-level comma-split arguments from ``start`` (outside quotes and nested ``()[]{}``) and the index where they
    end: the matching ``)`` when ``paren`` (``([], -1)`` when unclosed), else the end of the first top-level line
    not ending in ``,``."""
    tokens: list[str] = []
    quote, escaped, nested, begin, line = "", False, 0, start, start
    for index in range(start, len(text)):
        ch = text[index]
        if ch == "\n" and not (paren or nested):
            if not text[line:index].rstrip().endswith(","):
                return tokens + [text[begin:index]], index
            quote, escaped, line = "", False, index + 1
        elif quote:
            quote, escaped = _quote_after(quote, escaped, ch)
        elif ch in "'\"":
            quote = ch
        elif ch == "," and not nested:
            tokens.append(text[begin:index])
            begin = index + 1
        elif ch == ")" and paren and not nested:
            return tokens + [text[begin:index]], index
        elif ch in "([{)]}":
            nested = max(nested + (1 if ch in "([{" else -1), 0)
    return ([], -1) if paren else (tokens + [text[begin:]], len(text))


def _gradle_module_dir(token: str) -> Optional[str]:
    """``a/b`` for a plain ``':a:b'`` / ``\":a:b\"`` literal, else None (templates, escapes, empty or traversal
    segments, separators, whitespace); glob characters are left to the literal `_clean_patterns`."""
    value = token.strip()
    if value[:1] not in ("'", '"') or value[-1] != value[0]:
        return None
    name = value[1:-1].removeprefix(":")
    if any(ch in "$\\'\"/" or ch.isspace() for ch in name):
        return None
    parts = name.split(":")
    return None if any(p in ("", ".", "..") for p in parts) else "/".join(parts)


_GRADLE_INCLUDE_RE = re.compile(r"^[ \t]*include(?:[ \t]*(\()|[ \t]+)", re.MULTILINE)
_GRADLE_PROJECT_DIR_RE = re.compile(r"\b(?:projectDir|setProjectDir)\b")
_GRADLE_LITERAL_REMAP_RE = re.compile(
    r"(?<![\w$])project\s*\(\s*(\"[^\"\n]*\"|'[^'\n]*')\s*\)\s*\.\s*(?:projectDir|setProjectDir)\b")


def _mask_gradle_strings(text: str) -> str:
    """``text`` with ordinary quoted string contents blanked (delimiters and newlines kept)."""
    out: list[str] = []
    quote, escaped = "", False
    for ch in text:
        if quote:
            quote, escaped = ("", False) if ch == "\n" else _quote_after(quote, escaped, ch)
            out.append(" " if quote else ch)
        else:
            quote = ch if ch in "'\"" else ""
            out.append(ch)
    return "".join(out)


def _gradle_remapped_dirs(clean: str) -> Optional[set[str]]:
    """Module directories remapped by literal ``project(":x").projectDir`` / ``.setProjectDir``; None (fail closed)
    when ``projectDir`` appears outside quotes in any other form (dynamic remapping) or with a non-literal path."""
    literal = {m.end(): _gradle_module_dir(m.group(1)) for m in _GRADLE_LITERAL_REMAP_RE.finditer(clean)}
    dirs = {literal.get(m.end()) for m in _GRADLE_PROJECT_DIR_RE.finditer(_mask_gradle_strings(clean))}
    return None if None in dirs else {d for d in dirs if d}


def parse_gradle_settings_includes(text: Any) -> list[str]:
    """Module directories of literal ``include(...)`` / Groovy ``include ...`` calls in ``settings.gradle(.kts)``
    (bounded lines; ``:a:b`` -> ``a/b``). Non-literal arguments are dropped; an unclosed ``include(`` and
    everything after it yields nothing. Modules under a literal ``projectDir`` remapping are dropped; any other
    ``projectDir`` use yields nothing."""
    lines = text.splitlines()[:MAX_WORKSPACE_LINES] if isinstance(text, str) else []
    clean = _strip_gradle_comments("\n".join(lines))
    remapped = _gradle_remapped_dirs(clean)
    if remapped is None:
        return []
    paths: list[Optional[str]] = []
    pos = 0
    while (match := _GRADLE_INCLUDE_RE.search(clean, pos)) is not None:
        tokens, pos = _gradle_args(clean, match.end(), match.group(1) is not None)
        if pos == -1:
            break
        paths += [_gradle_module_dir(token) for token in tokens]
    return [p for p in _clean_patterns(paths, literal=True)
            if not any(p == r or p.startswith(r + "/") for r in remapped)]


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
# Per-stack commands and split-folder polyglot subprojects, pure over the inventory and pre-read manifests
# ---------------------------------------------------------------------------

COMMAND_KINDS: tuple[str, ...] = ("setup", "build", "test", "lint")
MAX_POLYGLOT_DIRS = 50
LOCKFILES: frozenset[str] = frozenset({
    *(name for name, _ in NODE_LOCKFILES), *(name for name, _ in PYTHON_SETUP_LOCKFILES if name != "Pipfile"),
    "Cargo.lock", "go.sum", "Gemfile.lock", "composer.lock", "mix.lock", "packages.lock.json",
    "gradle.lockfile",
})
_GRADLE_SETTINGS: frozenset[str] = frozenset({"settings.gradle", "settings.gradle.kts"})
_SAFE_SHELL_WORD = re.compile(r"[A-Za-z0-9_@%+=:,./-]+")
_Commands = dict[str, list[str]]


TEST_DIR_MARKERS: tuple[str, ...] = ("tests/", "spec/")
_GEM_RE = re.compile(r"""^[ \t]*gem[ \t(]+['"]([A-Za-z0-9_.-]+)['"]""", re.MULTILINE)


def dir_markers(file_set: Iterable[str], directory: str) -> set[str]:
    """`TEST_DIR_MARKERS` (``tests/``, ``spec/``) that hold a file under ``directory`` (``""``: the root)."""
    prefix = f"{directory}/" if directory else ""
    return {m for m in TEST_DIR_MARKERS if any(rel.startswith(prefix + m) for rel in file_set)}


def _doc_text(docs: Mapping[str, Any], name: str) -> str:
    value = docs.get(name)
    return value if isinstance(value, str) else ""


def _python_commands(names: set[str], docs: Mapping[str, Any]) -> _Commands:
    setup = detect_python_setup_command(names)
    pytest = bool(names & {"pytest.ini", "conftest.py"}) or "pytest" in dependency_names(
        {"pyproject": docs.get("pyproject.toml")})
    test = "python3 -m pytest -q" if pytest else "python3 -m unittest discover -s tests -q"
    return {"setup": [setup] if setup else [], "build": ["python3 -W error -m compileall -q ."],
            "test": [test] if pytest or "tests/" in names else []}


def _node_commands(names: set[str], docs: Mapping[str, Any]) -> _Commands:
    pkg = docs.get("package.json")
    manager, locked = detect_node_package_manager(names, pkg)
    scripts = _dig(pkg, "scripts")
    scripts = scripts if isinstance(scripts, dict) else {}
    out: _Commands = {"setup": [node_setup_command(manager, locked)]}
    for script in ("build", "test", "lint"):
        out[script] = [node_script_command(manager, script)] if script in scripts else []
    return out


def _jvm_commands(names: set[str], docs: Mapping[str, Any]) -> _Commands:
    if "pom.xml" in names:
        tool = "./mvnw -B" if "mvnw" in names else _MAVEN
        return {"build": [f"{tool} -DskipTests package"], "test": [f"{tool} test"]}
    tool = _gradle_tool(names)
    return {"build": [f"{tool} assemble"], "test": [f"{tool} test"]}


def _cpp_commands(names: set[str], docs: Mapping[str, Any]) -> _Commands:
    if "CMakeLists.txt" in names:
        return {"setup": ["cmake -S . -B build"], "build": ["cmake --build build"], "test": ["ctest --test-dir build --output-on-failure"]}
    return {"setup": ["meson setup build"], "build": ["meson compile -C build"], "test": ["meson test -C build"]}


def _ruby_commands(names: set[str], docs: Mapping[str, Any]) -> _Commands:
    gems = {gem.split("-")[0].lower() for gem in _GEM_RE.findall(_doc_text(docs, "Gemfile"))}
    rspec = bool(names & {".rspec", "spec/"}) or "rspec" in gems
    return {"setup": ["bundle install"] if "Gemfile" in names else [],
            "test": ["bundle exec rspec" if rspec else "bundle exec rake test"],
            "lint": ["bundle exec rubocop"] if ".rubocop.yml" in names or "rubocop" in gems else []}


def _php_commands(names: set[str], docs: Mapping[str, Any]) -> _Commands:
    deps = dependency_names({"composer_json": docs.get("composer.json")})
    phpunit = bool(names & {"phpunit.xml", "phpunit.xml.dist"}) or "phpunit/phpunit" in deps
    phpstan = bool(names & {"phpstan.neon", "phpstan.neon.dist", "phpstan.dist.neon"}) or "phpstan/phpstan" in deps
    return {"setup": ["composer install"], "test": ["vendor/bin/phpunit"] if phpunit else [],
            "lint": ["vendor/bin/phpstan analyse"] if phpstan else []}


def _elixir_commands(names: set[str], docs: Mapping[str, Any]) -> _Commands:
    credo = ".credo.exs" in names or ":credo" in _doc_text(docs, "mix.exs")
    return {"setup": ["mix deps.get"], "build": ["mix compile"], "test": ["mix test"],
            "lint": ["mix format --check-formatted", *(["mix credo"] if credo else [])]}


def _fixed(**commands: str) -> Callable[[set[str], Mapping[str, Any]], _Commands]:
    return lambda names, docs: {kind: [cmd] for kind, cmd in commands.items()}


_STACK_COMMANDS: dict[str, Callable[[set[str], Mapping[str, Any]], _Commands]] = {
    "python": _python_commands, "js_ts": _node_commands,
    "go": _fixed(build="go build ./...", test="go test ./..."), "rust": _fixed(build="cargo build", test="cargo test"),
    "jvm": _jvm_commands,
    "dotnet": _fixed(setup="dotnet restore", build="dotnet build", test="dotnet test",
                     lint="dotnet format --verify-no-changes"),
    "ruby": _ruby_commands, "php": _php_commands,
    "elixir": _elixir_commands,
    "cpp": _cpp_commands,
}


def stack_commands(stack_id: str, names: Iterable[str], docs: Optional[Mapping[str, Any]] = None) -> _Commands:
    """``{setup, build, test, lint}`` commands of one stack profile for a directory holding ``names`` (plus its
    `dir_markers`; ``docs``: its pre-read `STACK_DOC_NAMES` by file name), or ``{}`` when no manifest of it is there."""
    profile = next((p for p in stack_packs() if p.id == stack_id), None)
    name_set = set(names)
    if profile is None or stack_id not in _STACK_COMMANDS or not matched_manifests(profile, name_set):
        return {}
    raw = _STACK_COMMANDS[stack_id](name_set, docs or {})
    return {kind: list(raw.get(kind) or []) for kind in COMMAND_KINDS}


STACK_DOC_NAMES: tuple[str, ...] = ("package.json", "pyproject.toml", "Gemfile", "composer.json", "mix.exs")


def posix_quote(word: str) -> str:
    """``word`` unchanged when it is a plain shell word, else single-quoted for any POSIX shell."""
    if _SAFE_SHELL_WORD.fullmatch(word):
        return word
    return "'" + word.replace("'", "'\"'\"'") + "'"


def _safe_subdir(directory: Any) -> Optional[str]:
    """A canonical relative project directory, or None when it could escape, hide or inject (control
    characters, ``..``, absolute, backslash, glob characters, a hidden / ``-`` / test / vendored segment)."""
    clean = _sanitize_pattern(directory, literal=True)
    if clean is None or clean != directory:
        return None
    parts = clean.split("/")
    if parts[0] in _TEST_DIRS or any(p[0] in ".-" or p in _VENDOR_DIRS for p in parts):
        return None
    return clean


def _dir_names(file_set: Iterable[str], directory: str) -> set[str]:
    prefix = directory + "/"
    return {rel[len(prefix):] for rel in file_set if rel.startswith(prefix) and "/" not in rel[len(prefix):]}


def _subdir_entry(directory: str, names: set[str], root_stacks: set[str],
                  manifests: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    stacks = [p for p in stack_packs() if p.id != "generic" and matched_manifests(p, names)]
    # A Gradle module's `gradle.lockfile` belongs to the root build unless the directory is its own build.
    locks = names & LOCKFILES if names & _GRADLE_SETTINGS else names & LOCKFILES - {"gradle.lockfile"}
    if not stacks or not ({p.id for p in stacks} - root_stacks or locks):
        return None
    docs = {name: manifests.get(f"{directory}/{name}") for name in STACK_DOC_NAMES}
    scoped: _Commands = {kind: [] for kind in COMMAND_KINDS}
    for profile in stacks:
        for kind, commands in stack_commands(profile.id, names, docs).items():
            scoped[kind] += [f"cd {posix_quote(directory)} && {cmd}" for cmd in commands]
    found = sorted({f"{directory}/{m}" for p in stacks for m in matched_manifests(p, names)})
    return {"dir": directory, "stack_profiles": [p.id for p in stacks], "manifests": found, "commands": scoped}


def detect_subdir_polyglot(file_set: Iterable[str], workspaces: Iterable[str] = (),
                           subdir_manifests: Optional[Mapping[str, Any]] = None) -> list[dict[str, Any]]:
    """Split-folder subprojects (``backend/uv.lock`` + ``frontend/pnpm-lock.yaml``): every safe 1-level
    project directory or discovered workspace whose manifests / lockfiles add a stack absent at the root, or
    that carries its own lockfile, with ``cd <dir> && <cmd>`` scoped commands. Sorted by directory, capped at
    `MAX_POLYGLOT_DIRS`; unsafe directory names are skipped (fail closed)."""
    files = set(file_set)
    by_dir = manifest_names(files)
    root_names = by_dir.pop("")
    root_stacks = {p.id for p in stack_packs() if matched_manifests(p, root_names)}
    for ws in workspaces:
        safe = _safe_subdir(ws)
        if safe is not None and safe not in by_dir:
            by_dir[safe] = _dir_names(files, safe)
    out: list[dict[str, Any]] = []
    for directory in sorted(d for d in by_dir if _safe_subdir(d) is not None):
        names = by_dir[directory] | dir_markers(files, directory)
        entry = _subdir_entry(directory, names, root_stacks, subdir_manifests or {})
        if entry is not None:
            out.append(entry)
    return out[:MAX_POLYGLOT_DIRS]


# ---------------------------------------------------------------------------
# Bounded CI command extraction (GitHub Actions `run:`, GitLab `script:` via a safe YAML load, justfile recipes)
# ---------------------------------------------------------------------------

MAX_CI_LINES = 2000
MAX_CI_CHARS = 131_072
# Decoded size cap (every node counts 1 plus its length), so YAML aliases cannot amplify the bounded input.
MAX_CI_EXPANDED = 4 * MAX_CI_CHARS
_MAX_SCRIPT_DEPTH = 10
_POSIX_SHELLS = frozenset({"bash", "sh"})
_GITLAB_RESERVED = frozenset({"stages", "variables", "default", "workflow", "include", "image", "services", "cache",
                              "before_script", "after_script", "types"})
# Allowlist of CI `run:` commands suitable for black-box Drive verification.
# A positive allowlist prevents provisioning, package-manager, privileged, and
# shell-boilerplate steps from leaking into generated verification plans.
# Each executable name must end at a blank or the end of the text (`(?![^ \t])`, never `\b`): `pytest=1`,
# `pytest-x` or `pytest:y` is a different word to the shell.
CI_VERIFY_RE = re.compile(
    r"\A(?:(?:[A-Z_][A-Z0-9_]*=\S+\s+)|(?:env(?:\s+-u\s+\S+)*\s+))*"
    r"(?:(?:pytest|"
    r"python3?(?:\s+-W\s+\S+)*\s+-m\s+(?:pytest|unittest|compileall|mypy|flake8|ruff|black|isort|pylint|doctest)|"
    r"uv\s+run|uvx|ruff|mypy|pyright|flake8|pylint|black|isort|"
    r"npm\s+(?:test|run)|npx|pnpm\s+(?:test|run|exec)|yarn\s+(?:test|run)|bun\s+(?:test|run|x)|"
    r"node\s+(?:--check|--test)|vitest|jest|playwright|eslint|tsc|prettier|"
    r"cargo\s+(?:test|check|clippy|fmt|build)|go\s+(?:test|vet|build)|"
    r"make(?:\s+(?:test|check|lint|verify|build))?|just|ctest|"
    r"mvn|\./mvnw|\./gradlew|gradle|ktlint|detekt|dotnet\s+(?:test|build|format|stryker)|"
    r"bundle\s+exec|rspec|rubocop|rake\s+(?:test|spec)|"
    r"composer\s+(?:test|validate|run-script|run)|vendor/bin/(?:phpunit|phpstan|psalm|infection|pest)|"
    r"phpunit|phpstan|psalm|mix\s+(?:test|format|credo|compile|dialyzer)|"
    r"cmake\s+--build|meson\s+(?:test|compile)|clang-tidy|run-clang-tidy|cppcheck|shellcheck)(?![^ \t])|"
    r"python3?(?:\s+-W\s+\S+)*\s+(?:tools|scripts|tests)/|\./(?:scripts|tools|bin)/)",
    re.IGNORECASE,
)
# Strict positive allowlist of the flat lines a multiline CI block may carry besides `CI_VERIFY_RE` commands and
# literal safe `cd <dir>`: harmless errexit / nounset / xtrace / pipefail `set`, `echo` (both skipped) and known
# package installs (kept). Any other line (`set -n`, `false`, `true`, `export`, an unknown command ...) ends the block.
_SAFE_SET_RE = re.compile(r"set(?:[ \t]+-(?:[eux]+|[eux]*o[ \t]+pipefail))+")
_ECHO_RE = re.compile(r"echo(?:[ \t].*)?")
_CI_INSTALL_RE = re.compile(
    r"(?:uv[ \t]+sync|(?:python3?[ \t]+-m[ \t]+)?pip3?[ \t]+install|npm[ \t]+(?:ci|install)"
    r"|(?:pnpm|yarn|bundle|composer|poetry)[ \t]+install|go[ \t]+mod[ \t]+download|cargo[ \t]+fetch"
    r"|dotnet[ \t]+restore|mix[ \t]+deps\.get|mvn[ \t]+dependency:resolve|gradle[ \t]+dependencies)(?:[ \t].*)?")
_CD_RE = re.compile(r"cd[ \t]+(\S+)")
_SCOPED_RE = re.compile(r"cd[ \t]+(\S+)[ \t]+&&[ \t]+(\S.*)", re.DOTALL)
# Multiline CI text is read only as flat one-command lines: any grouping / function / redirection / pipeline / list /
# expansion metacharacter, or a control / definition / exit first word, ends the block (fail closed, no shell parser).
_SHELL_METACHARS = frozenset("{}()<>;&|`$")
_UNLITERAL_HEAD_CHARS = frozenset("='\"\\")
_SHELL_STOP_WORDS = frozenset({
    "if", "then", "elif", "else", "fi", "for", "while", "until", "do", "done", "case", "esac", "select", "function",
    "trap", "eval", "exec", "alias", "source", ".", "exit", "return", "env"})
_JUST_RECIPE_RE = re.compile(r"@?([A-Za-z_][A-Za-z0-9_-]*)(?:[ \t]+[^:\n]*)?:(?!=)")
_JUST_KEYWORDS = frozenset({"alias", "set", "export", "import", "mod"})


def _ci_lines(text: Any) -> list[str]:
    return text.splitlines()[:MAX_CI_LINES] if isinstance(text, str) else []


def _safe_continuation(text: str) -> bool:
    """``text`` (a line minus its trailing ``\\``) ends in an unescaped blank outside any quote or comment, so POSIX
    ``sh`` removing the backslash-newline keeps the same word break as joining the lines."""
    if text[-1:] not in (" ", "\t") or text.rstrip().endswith("\\") or "#" in text:
        return False
    try:
        shlex.split(text)
    except ValueError:
        return False
    return True


def _joined_lines(lines: Iterable[str]) -> list[str]:
    """The stripped lines with each `_safe_continuation` ``\\`` joined to the next line (whole-line comments never
    continue). Any other trailing ``\\`` (adjacent-token ``a\\``, escaped ``\\\\``, quoted, commented or dangling at
    the end) is never repaired into another command: the block ends there."""
    joined: list[str] = []
    pending = ""
    for raw in lines:
        text = pending + raw.lstrip(" \t")
        if text.startswith("#") or not text.endswith("\\"):
            joined.append(text.strip(" \t"))
            pending = ""
            continue
        pending = text[:-1]
        if not _safe_continuation(pending):
            return joined
    return joined


def scoped_directory(cwd: str, target: str) -> Optional[str]:
    """The directory a literal ``cd <target>`` from ``cwd`` (``""``: the root) enters, or None unless it is a plain
    shell word naming a `_safe_subdir` (no ``..``, ``$VAR``, ``-``, ``~``, absolute, quoted or hidden path)."""
    target = target.rstrip("/")
    if not _SAFE_SHELL_WORD.fullmatch(target):
        return None
    return _safe_subdir(f"{cwd}/{target}" if cwd else target)


def scoped_command_body(command: str) -> Optional[str]:
    """``command`` without a leading ``cd <safe dir> && `` scope (unchanged when it has none), or None when that
    scope is unsafe (`scoped_directory`)."""
    match = _SCOPED_RE.fullmatch(command)
    if match is None:
        return command
    return match.group(2) if scoped_directory("", match.group(1)) is not None else None


def _flat_command(command: str) -> bool:
    """``command`` is one flat simple command: closed quotes, no `_SHELL_METACHARS`, and a literal first word (no
    ``=`` assignment prefix, quote or ``\\`` escape, so the regex sees the word the shell runs) outside
    `_SHELL_STOP_WORDS`."""
    if _SHELL_METACHARS.intersection(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    head = command.split()[0]
    return not _UNLITERAL_HEAD_CHARS.intersection(head) and words[0] not in _SHELL_STOP_WORDS


def _shell_commands(lines: Iterable[str], cwd: str = "") -> list[str]:
    """Flat install / `CI_VERIFY_RE` shell lines (``\\`` continuations joined), each run from ``cwd``
    (``cd <dir> && <cmd>``); blanks, comments and `_SAFE_SET_RE` / ``echo`` lines are skipped and a literal safe
    ``cd <dir>`` line moves ``cwd``. The first other line ends the block (later lines are never relocated or run):
    one that is not a `_flat_command` (unsafe / dynamic ``cd``, ``pushd``, control flow, function, group, subshell,
    redirection, heredoc, pipeline, ``&&`` / ``;`` list, ``$`` / ``${{ }}`` expansion, unclosed quote, ``exit`` ...)
    or any flat command outside the allowlist (``set -n``, ``false``, ``true``, ``export``, unknown commands ...)."""
    out: list[str] = []
    for command in _joined_lines(lines):
        if not command or command.startswith("#"):
            continue
        cd = _CD_RE.fullmatch(command)
        if cd is not None:
            moved = scoped_directory(cwd, cd.group(1))
            if moved is None:
                break
            cwd = moved
            continue
        if not _flat_command(command):
            break
        if _SAFE_SET_RE.fullmatch(command) or _ECHO_RE.fullmatch(command):
            continue
        if not (_CI_INSTALL_RE.fullmatch(command) or CI_VERIFY_RE.match(command)):
            break
        out.append(f"cd {posix_quote(cwd)} && {command}" if cwd else command)
    return out


def _extend_unique(out: list[str], items: Iterable[str]) -> None:
    out.extend(item for item in dict.fromkeys(items) if item not in out)


def _yaml_loader() -> Optional[Callable[[str], Any]]:
    """The pure-Python ruamel safe loader the Hermes runtime ships, or None when it is not installed. Never its C
    loader: libyaml overflows the C stack on deeply nested input, where the pure loader raises RecursionError."""
    try:
        from ruamel.yaml import YAML
    except ImportError:
        return None
    return YAML(typ="safe", pure=True).load


def _expanded_size_ok(doc: Any) -> bool:
    """``doc`` decodes (aliases counted at every use) to at most `MAX_CI_EXPANDED`; iterative, so neither deep
    nesting nor a self-referencing alias can exhaust the stack."""
    stack, size = [doc], 0
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            node = [*node.keys(), *node.values()]
        size += 1 + (len(node) if isinstance(node, (list, str)) else 0)
        if size > MAX_CI_EXPANDED:
            return False
        if isinstance(node, list):
            stack.extend(node)
    return True


def _load_yaml_mapping(text: Any) -> Optional[dict[Any, Any]]:
    """The YAML mapping ``text`` decodes to, or None (fail closed) when it is not a string within `MAX_CI_CHARS` /
    `MAX_CI_LINES`, no YAML loader is installed, or it does not load as one bounded mapping."""
    if not isinstance(text, str) or len(text) > MAX_CI_CHARS or len(text.splitlines()) > MAX_CI_LINES:
        return None
    load = _yaml_loader()
    if load is None:
        return None
    try:
        doc = load(text)
    except Exception:  # untrusted text: any loader failure (YAMLError, RecursionError, ...) fails closed
        return None
    return doc if isinstance(doc, dict) and _expanded_size_ok(doc) else None


# Characters POSIX ``sh`` never reads as a line break, but ``str.splitlines()`` / Unicode ``strip()`` would: escaped
# CR, other C0 controls, DEL, NEL and the Unicode line / paragraph separators.
_NON_POSIX_LINE_CHARS = frozenset(chr(c) for c in range(32) if chr(c) not in "\n\t") | frozenset("\x7f\x85\u2028\u2029")


def _script_lines(script: str) -> list[str]:
    """``script``'s lines split strictly at POSIX ``\\n`` line breaks (one final ``\\n`` ends the last line), or
    ``[]`` (fail closed) when it holds any `_NON_POSIX_LINE_CHARS` (YAML already normalised real CRLF line ends)."""
    return [] if _NON_POSIX_LINE_CHARS.intersection(script) else script.removesuffix("\n").split("\n")


def _ci_commands(scripts: Iterable[tuple[Optional[str], Any]]) -> list[str]:
    """Unique `_shell_commands` of each ``(cwd, script)`` string; a None ``cwd`` (unsafe scope) skips its script."""
    out: list[str] = []
    for cwd, script in scripts:
        if cwd is not None and isinstance(script, str):
            _extend_unique(out, _shell_commands(_script_lines(script), cwd))
    return out


def _gha_scope(settings: Any, cwd: Optional[str]) -> Optional[str]:
    """The directory a GitHub Actions ``defaults.run`` / step mapping ``settings`` runs in on top of ``cwd``, or None
    when ``cwd`` is, ``settings`` is not a mapping, its ``shell`` is not POSIX ``bash`` / ``sh`` or its
    ``working-directory`` is not a literal `scoped_directory` (a non-string ``shell`` / ``working-directory`` too)."""
    if cwd is None or not isinstance(settings, dict):
        return None
    shell = settings.get("shell", "sh")
    if not isinstance(shell, str) or shell not in _POSIX_SHELLS:
        return None
    if "working-directory" not in settings:
        return cwd
    target = settings["working-directory"]
    return scoped_directory("", target) if isinstance(target, str) else None


def _defaults_run(node: Mapping[Any, Any]) -> Any:
    defaults = node.get("defaults", {})
    return defaults.get("run", {}) if isinstance(defaults, dict) else None


def _gha_steps(doc: Mapping[Any, Any]) -> Iterable[tuple[Optional[str], Any]]:
    jobs = doc.get("jobs")
    root = _gha_scope(_defaults_run(doc), "")
    for job in jobs.values() if isinstance(jobs, dict) else ():
        steps = job.get("steps") if isinstance(job, dict) else None
        if isinstance(steps, list):
            cwd = _gha_scope(_defaults_run(job), root)
            yield from ((_gha_scope(step, cwd), step.get("run")) for step in steps if isinstance(step, dict))


def extract_workflow_run_commands(text: Any) -> list[str]:
    """Unique GitHub Actions step ``run:`` commands in order from the safely loaded workflow (every YAML scalar style
    decoded by the loader), each scoped to its step / job / workflow ``working-directory``. A step whose scope is
    unsafe or whose ``shell`` is not ``bash`` / ``sh`` is skipped; unloadable or oversized YAML yields nothing."""
    doc = _load_yaml_mapping(text)
    return [] if doc is None else _ci_commands(_gha_steps(doc))


def _script_text(value: Any, depth: int = 0) -> Optional[str]:
    """A GitLab script value (a string, or a list nesting strings up to `_MAX_SCRIPT_DEPTH` deep) as newline-joined
    text, or None when anything else is in it."""
    if isinstance(value, str):
        return value
    if not isinstance(value, list) or depth >= _MAX_SCRIPT_DEPTH:
        return None
    parts = [_script_text(item, depth + 1) for item in value]
    return None if None in parts else "\n".join(p for p in parts if p is not None)


_SAFE_PREREQUISITE_RES = (_SAFE_SET_RE, _ECHO_RE, _CI_INSTALL_RE)


def _safe_prerequisite(line: str) -> bool:
    """``line`` is blank, a comment, or a `_flat_command` fully matching `_SAFE_PREREQUISITE_RES` (a literal command
    name, so never ``cd``, ``source`` / ``.``, ``c""d`` or any unknown command)."""
    if not line or line.startswith("#"):
        return True
    return _flat_command(line) and any(regex.fullmatch(line) for regex in _SAFE_PREREQUISITE_RES)


def _gitlab_before_script_safe(value: Any) -> bool:
    """A GitLab ``before_script`` value is absent (None) or a `_script_text` of only `_safe_prerequisite` POSIX lines
    (no `_NON_POSIX_LINE_CHARS`, no ``\\`` at all): a strict positive allowlist that cannot change shell context."""
    if value is None:
        return True
    text = _script_text(value)
    if text is None or "\\" in text:
        return False
    lines = _script_lines(text)
    return bool(lines) and all(_safe_prerequisite(line) for line in _joined_lines(lines))


def _gitlab_context_safe(doc: Mapping[Any, Any]) -> bool:
    """No ``include:`` (an included file can add ``default: before_script:``) and every ``before_script`` (top level,
    ``default:``, any job or hidden template) is `_gitlab_before_script_safe`."""
    nodes = (doc, *(v for v in doc.values() if isinstance(v, dict)))
    return "include" not in doc and all(_gitlab_before_script_safe(node.get("before_script")) for node in nodes)


def _gitlab_scripts(doc: Mapping[Any, Any]) -> Iterable[tuple[Optional[str], Any]]:
    """Each non-hidden job's ``("", script)``; a job with ``extends:`` (it can inherit any ``before_script``) gets a
    None scope and is skipped."""
    for name, job in doc.items():
        if isinstance(name, str) and not name.startswith(".") and name not in _GITLAB_RESERVED and isinstance(job, dict):
            yield (None if "extends" in job else ""), _script_text(job.get("script"))


def extract_gitlab_ci_commands(text: Any) -> list[str]:
    """Unique ``.gitlab-ci.yml`` job ``script:`` commands in order from the safely loaded file (strings or nested
    string lists, every YAML scalar style decoded by the loader). Hidden ``.templates``, jobs with ``extends:`` and
    ``before_script:`` / ``after_script:`` are never extracted; an ``include:``, a ``before_script:`` outside the
    `_gitlab_before_script_safe` allowlist, or unloadable or oversized YAML yields nothing (fail closed)."""
    doc = _load_yaml_mapping(text)
    return _ci_commands(_gitlab_scripts(doc)) if doc is not None and _gitlab_context_safe(doc) else []


def _just_recipe(line: str) -> Optional[str]:
    match = _JUST_RECIPE_RE.match(line)
    name = match.group(1) if match else None
    return None if name is None or name.startswith("_") or name in _JUST_KEYWORDS else name


def extract_justfile_targets(text: Any) -> list[str]:
    """Public ``justfile`` recipe names in order: no assignments (``:=``), ``alias`` / ``set`` / ``export``
    lines, ``_private`` recipes or recipes marked ``[private]``."""
    out: list[str] = []
    private = False
    for line in _ci_lines(text):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or line[0] in " \t":
            continue
        if stripped.startswith("["):
            private = private or "private" in stripped
            continue
        name, hidden, private = _just_recipe(line), private, False
        if name is not None and not hidden and name not in out:
            out.append(name)
    return out


# ---------------------------------------------------------------------------
# File-based HTTP routes (Next.js App / Pages API routers, SvelteKit endpoints)
# ---------------------------------------------------------------------------

_NEXT_EXTS = frozenset({"ts", "tsx", "js", "jsx", "mjs", "cjs"})


def _url(segments: list[str]) -> str:
    """``/a/[id]`` from route segments, dropping ``(group)`` and ``@slot`` segments."""
    kept = [s for s in segments if not (s.startswith("(") and s.endswith(")")) and not s.startswith("@")]
    return "/" + "/".join(kept)


def _next_app_route(parts: list[str], stem: str, ext: str) -> Optional[str]:
    if "app" not in parts[:-1] or stem != "route" or ext not in _NEXT_EXTS:
        return None
    return _url(parts[parts.index("app") + 1:-1])


def _next_pages_route(parts: list[str], stem: str, ext: str) -> Optional[str]:
    starts = [i for i in range(len(parts) - 2) if parts[i] == "pages" and parts[i + 1] == "api"]
    if not starts or ext not in _NEXT_EXTS:
        return None
    segments = parts[starts[0] + 1:-1] + ([] if stem == "index" else [stem])
    return _url(segments)


def _svelte_route(parts: list[str], stem: str, ext: str) -> Optional[str]:
    starts = [i for i in range(len(parts) - 2) if parts[i] == "src" and parts[i + 1] == "routes"]
    if not starts or stem != "+server" or ext not in ("ts", "js"):
        return None
    return _url(parts[starts[0] + 2:-1])


def discover_file_routes(files: Iterable[str]) -> dict[str, str]:
    """``{"ANY /path": source file}`` for file-system routers: Next.js App Router ``app/**/route.<ext>``, Next.js
    Pages API ``pages/api/**`` (``/index`` stripped) and SvelteKit ``src/routes/**/+server.{ts,js}``. Test
    directories and ``_private`` segments are ignored; the first sorted file wins a route."""
    routes: dict[str, str] = {}
    for rel in sorted(files):
        parts = rel.split("/")
        stem, dot, ext = parts[-1].rpartition(".")
        if not dot or parts[0] in _TEST_DIRS or any(p.startswith("_") for p in parts):
            continue
        for find in (_next_app_route, _next_pages_route, _svelte_route):
            path = find(parts, stem, ext)
            if path is not None:
                routes.setdefault(f"ANY {path}", rel)
                break
    return routes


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
    `src/factonio/harness/templates/python_architecture_invariants.py`."""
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
# Toolkit metadata (schema-v4 `toolkit`, read by `harness init`)
# ---------------------------------------------------------------------------


def manifest_stack(stack: Iterable[str], stack_profiles: Iterable[str]) -> list[str]:
    """``stack`` plus the first ``stack_tokens`` entry of each matched non-generic pack in ``stack_profiles`` that
    ``stack`` does not select (a manifest-only match such as a lone ``tsconfig.json`` or ``uv.lock``), so the
    written manifest's ``stack`` selects every matched pack and its ``toolkit`` validates."""
    tokens = list(stack)
    selected = set(token_stack_ids(tokens))
    packs = (STACK_PACK_REGISTRY.get(s) for s in dict.fromkeys(stack_profiles) if s not in selected)
    return tokens + [pack.stack_tokens[0] for pack in packs if pack.stack_tokens]


NON_TOOLKIT_CAPABILITY_CATEGORIES: frozenset[str] = frozenset({"tracing_sdks"})


def toolkit_metadata(profile: Mapping[str, Any]) -> dict[str, dict[str, list[str]]]:
    """The schema-v4 ``toolkit`` of a detected ``profile``: for each stack in ``stack_profiles`` whose pack declares
    a ``toolkit``, ``adopted`` = its configured capabilities (canonical or not) and ``recommended`` = its canonical
    pack tools not adopted; empty lists and stacks are omitted. `NON_TOOLKIT_CAPABILITY_CATEGORIES` (application
    libraries, not verification tools) are never adopted."""
    caps = [e for category, entries in (profile.get("capabilities") or {}).items()
            if category not in NON_TOOLKIT_CAPABILITY_CATEGORIES for e in entries]
    out: dict[str, dict[str, list[str]]] = {}
    for stack_id in profile.get("stack_profiles") or ():
        pack = STACK_PACK_REGISTRY.get(stack_id)
        if not pack.toolkit:
            continue
        adopted = sorted({str(e["name"]) for e in caps if e.get("stack") == stack_id and e.get("configured")})
        recommended = sorted({t.tool for t in pack.toolkit} - set(adopted))
        entry = {key: tools for key, tools in (("adopted", adopted), ("recommended", recommended)) if tools}
        if entry:
            out[stack_id] = entry
    return dict(sorted(out.items()))


# ---------------------------------------------------------------------------
# Hook scaffolding
# ---------------------------------------------------------------------------

# Starter templates (`harness/templates/<name>`) each Top-4 stack builder may plan as `.factonio/<name>`.
PYTHON_STARTERS: tuple[str, ...] = ("crap_check.py",)
JS_STARTERS: tuple[str, ...] = ("crap_check.py", "baseline_ratchet.py", "oxlintrc.json", "oxlint-complexity.json",
                                 "dependency-cruiser.cjs", "dependency-cruiser-known-violations.json",
                                 "depcruise_to_sarif.py")
GO_STARTERS: tuple[str, ...] = ("crap_check.py", "golangci.yml", "golangci-complexity.yml")
RUST_STARTERS: tuple[str, ...] = ("crap_check.py", "clippy.toml", "deny.toml")
# `gate_report` deletes the registered `tests-rust` lcov report; `code-health-rust` reads this fresh copy instead.
RUST_COVERAGE = "build/factonio/coverage-rust.info"
# Appended to the `deps-rust` description in a Cargo workspace (`rust-workspace` configured).
RUST_WORKSPACE_HINT = (" Cargo workspace: ban member-crate edges with the commented workspace recipe"
                       " (`deny = [{ crate, wrappers }]`) in the deny.toml starter.")
STACK_STARTERS: dict[str, tuple[str, ...]] = {
    "python": PYTHON_STARTERS, "js_ts": JS_STARTERS, "go": GO_STARTERS, "rust": RUST_STARTERS,
}
STARTER_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_.-]*")
RESERVED_STARTER_NAMES: frozenset[str] = frozenset({
    "harness.json", "verify.md", "architecture_check.py", "architecture_baseline.json", "mutation_manifest.json",
})


def validate_starter_name(name: Any) -> str:
    """``name`` when it is a flat `STARTER_NAME_RE` file name that is not a `RESERVED_STARTER_NAMES` harness file."""
    if not isinstance(name, str) or not STARTER_NAME_RE.fullmatch(name) or name in RESERVED_STARTER_NAMES:
        raise ValueError(f"starter template name {name!r} must be a flat file name matching "
                         f"^{STARTER_NAME_RE.pattern}$ and not a reserved harness file")
    return name


def _plan_starter(planned: dict[str, str], starter_texts: Mapping[str, str], name: str) -> str:
    """Plan the starter ``name`` as ``.factonio/<name>`` with its template text; a missing template fails closed."""
    if validate_starter_name(name) not in starter_texts:
        raise ValueError(f"src/factonio/harness/templates/{name} is required to scaffold this starter")
    path = f".factonio/{name}"
    planned[path] = starter_texts[name]
    return path


# Starter report directory; every starter command that writes a report creates it first (`mkdir -p`).
_REPORT_DIR = "build/factonio"


def _starter_report(parser: str, path: str, kind: str) -> Optional[dict[str, str]]:
    """A starter hook's ``report`` object, only when ``parser`` is registered in this process; a registered parser
    rejecting ``path`` or ``kind`` raises instead of silently dropping the report."""
    if not REPORT_PARSER_REGISTRY.has(parser):
        return None
    report = {"parser": parser, "path": path}
    validate_report_config(report, hook_kind=kind)
    return report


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


def _mutation_templates() -> dict[str, str]:
    """Stack -> fallback pack `mutation_template` when no mutation tool is configured (always scaffolded optional)."""
    return {p.id: p.mutation_template for p in stack_packs() if p.mutation_template}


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
        templates = _mutation_templates()
        runner = jvm_gradle_runner(files)
        if runner:
            templates["jvm"] = f"{runner} {_GRADLE_TASKS['pitest']}"
        command = next((templates[s] for s in stacks if s in templates), _placeholder("mutation"))
        ready = False
    return _native("mutation", "mutation", command, ready,
                   "Differential mutation testing of changed code (kill-rate floor vs FACTONIO_BASE_REF).") | meta


def _python_hooks(profile: Mapping[str, Any], files: set[str], sources: Mapping[str, str],
                  template: Optional[str],
                  starter_texts: Mapping[str, str] = {}) -> tuple[list[dict[str, Any]], dict[str, str]]:
    planned: dict[str, str] = {}
    if ARCHITECTURE_TEST in files:
        arch = _hook("architecture", "architecture", f"python3 -m unittest {ARCHITECTURE_TEST} -v", True,
                     "Repository architecture invariants test.")
    else:
        if template is None:
            raise ValueError("src/factonio/harness/templates/python_architecture_invariants.py is required to scaffold a Python harness")
        planned[ARCHITECTURE_CHECK] = template
        baseline = compute_python_architecture_baseline(sources)
        planned[ARCHITECTURE_BASELINE] = json.dumps(baseline, indent=2, sort_keys=True) + "\n"
        arch = _hook("architecture", "architecture", ARCHITECTURE_COMMAND, True,
                     "Ratcheted ADP (no new cycles) + Pure Core (no new I/O imports) + optional layers / forbidden "
                     "edges vs architecture_baseline.json, which may only shrink vs FACTONIO_BASE_REF (SARIF report).")
        report = _starter_report("sarif", ARCHITECTURE_SARIF, "architecture")
        if report:
            arch["report"] = report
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
    return [arch, prop, *_python_starter_hooks(profile, planned, starter_texts)], planned


def _python_starter_hooks(profile: Mapping[str, Any], planned: dict[str, str],
                          starter_texts: Mapping[str, str]) -> list[dict[str, Any]]:
    """`lint-python`, `typecheck-python`, `tests-python` and `code-health-python` (tests before the CRAP check that
    reads their coverage); the starter `code-health-python` plans `.factonio/crap_check.py`."""
    ruff, mypy = _caps(profile, "linters", "ruff"), _caps(profile, "typecheckers", "mypy")
    pytest, health = _caps(profile, "test_runners", "pytest"), _caps(profile, "code_health_tools", "python-code-health")
    out, mkdir = _REPORT_DIR, f"mkdir -p {_REPORT_DIR} && "
    lint = _native("lint-python", "static_check",
                   f"{mkdir}uvx ruff check --output-format sarif --output-file {out}/ruff.sarif .", _ready(ruff),
                   "ruff lint (SARIF).")
    typecheck = _native("typecheck-python", "static_check", "uvx mypy" if mypy.get("configured") else "uvx mypy .",
                        _ready(mypy), "mypy type check.")
    tests = _native("tests-python", "custom", f"{mkdir}rm -f {out}/coverage-python.json && python3 -m coverage run -m "
                    f"pytest --junitxml={out}/junit.xml && python3 -m coverage json -o {out}/coverage.json && "
                    f"cp {out}/coverage.json {out}/coverage-python.json", _ready(pytest),
                    "pytest under coverage.py (JUnit XML + coverage JSON).") | {"exclusive": True}
    if health.get("configured"):
        command = f"python3 tools/code_health_check.py --no-dry --json > {out}/code-health-python.json"
    else:
        crap = _plan_starter(planned, starter_texts, "crap_check.py")
        command = (f"uvx ruff check --select C901 --config 'lint.mccabe.max-complexity=0' --output-format sarif "
                   f"--output-file {out}/complexity-python.sarif --exit-zero . && test -f {out}/coverage-python.json "
                   f"&& python3 {crap} --complexity {out}/complexity-python.sarif --coverage-json "
                   f"{out}/coverage-python.json --out {out}/code-health-python.json")
    code_health = _native("code-health-python", "code_health", mkdir + command, _ready(health),
                          "Changed-function CRAP (complexity x coverage) check.") | {"max_crap": 10,
                                                                                     "changed_only": True}
    for hook, parser, path in ((lint, "sarif", f"{out}/ruff.sarif"), (tests, "coverage_py", f"{out}/coverage.json"),
                               (code_health, "code_health", f"{out}/code-health-python.json")):
        report = _starter_report(parser, path, hook["kind"])
        if report:
            hook["report"] = report
    return [lint, typecheck, tests, code_health]


def _uses_bun(profile: Mapping[str, Any]) -> bool:
    """The repository's Node manager is ``bun`` (its detected setup command) or ``bun test`` is configured."""
    setup = (profile.get("commands") or {}).get("setup") or []
    manager = next((c.split()[0] for c in setup if c.split() and c.split()[0] in NODE_MANAGERS), None)
    return manager == "bun" or bool(_caps(profile, "test_runners", "bun-test").get("configured"))


def _js_arch_hook(cruiser: Mapping[str, Any], files: set[str], planned: dict[str, str],
                  starter_texts: Mapping[str, str]) -> dict[str, Any]:
    """`architecture-js`: depcruise JSON converted by `depcruise_to_sarif.py` into the gated SARIF report (the
    converter fails on error-severity violations), then the known-violations ratchet when a baseline applies."""
    target = "src" if any(f.startswith("src/") for f in files) else "."
    # Declaring the dependency is not enough: the rules file must exist for depcruise to have anything to check.
    if cruiser.get("paths"):
        # `--ignore-known` takes an optional file operand: name it so the target directory is never consumed as one.
        known = f" --ignore-known {KNOWN_VIOLATIONS}" if KNOWN_VIOLATIONS in files else ""
        rules = f"--config {cruiser['paths'][0]}{known}"
        baseline = KNOWN_VIOLATIONS if known else None
    else:
        config = _plan_starter(planned, starter_texts, "dependency-cruiser.cjs")
        baseline = _plan_starter(planned, starter_texts, "dependency-cruiser-known-violations.json")
        rules = f"--config {config} --ignore-known {baseline}"
    converter = _plan_starter(planned, starter_texts, "depcruise_to_sarif.py")
    raw, sarif = f"{_REPORT_DIR}/depcruise.json", f"{_REPORT_DIR}/architecture-js.sarif"
    command = (f"mkdir -p {_REPORT_DIR} && npx --no-install depcruise {rules} --output-type json {target} > {raw} "
               f"&& python3 {converter} {raw} {sarif}")
    if baseline:
        command += f" && python3 {_plan_starter(planned, starter_texts, 'baseline_ratchet.py')} {baseline}"
    arch = _native("architecture-js", "architecture", command, _ready(cruiser) and bool(cruiser.get("paths")),
                   "dependency-cruiser rules (ratcheted by the known-violations baseline).")
    report = _starter_report("sarif", sarif, "architecture")
    if report:
        arch["report"] = report
    return arch


def _js_hooks(profile: Mapping[str, Any], files: set[str],
              starter_texts: Mapping[str, str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    planned: dict[str, str] = {}
    out = "build/factonio"
    mkdir = f"mkdir -p {out} && "
    oxlint = _caps(profile, "linters", "oxlint")
    lint_config = "" if oxlint.get("configured") else f" -c {_plan_starter(planned, starter_texts, 'oxlintrc.json')}"
    lint = _native("lint-js", "static_check",
                   f"{mkdir}npx --no-install oxlint{lint_config} --type-aware --type-check -f sarif > {out}/oxlint.sarif",
                   _ready(oxlint), "oxlint lint and type-aware diagnostics as SARIF.")
    tsrs = _caps(profile, "typecheckers", "tsrs")
    typecheck = _native("typecheck-js", "static_check", "npx --no-install tsrs --noEmit", _ready(tsrs),
                        "TypeScript type check with tsrs.")
    if _uses_bun(profile):
        runner = _caps(profile, "test_runners", "bun-test")
        test_cmd = (f"bun test --coverage --coverage-reporter=lcov --coverage-dir={out}/coverage "
                    f"--reporter=junit --reporter-outfile={out}/junit.xml")
    else:
        runner = _caps(profile, "test_runners", "vitest")
        test_cmd = (f"npx --no-install vitest run --coverage.enabled --coverage.reporter=lcov "
                    f"--coverage.reportsDirectory={out}/coverage --reporter=default --reporter=junit "
                    f"--outputFile.junit={out}/junit.xml")
    tests_js = _native("tests-js", "custom",
                       f"{mkdir}rm -f {out}/coverage-js.info && {test_cmd} && cp {out}/coverage/lcov.info "
                       f"{out}/coverage-js.info", _ready(runner),
                       "Tests with lcov coverage and a JUnit report (feeds code-health-js).") | {"exclusive": True}
    complexity = _plan_starter(planned, starter_texts, "oxlint-complexity.json")
    crap = _plan_starter(planned, starter_texts, "crap_check.py")
    health = _native("code-health-js", "code_health",
                     f"{mkdir}npx --no-install oxlint -c {complexity} -f sarif > {out}/complexity-js.sarif && "
                     f"test -f {out}/coverage-js.info && python3 {crap} --complexity {out}/complexity-js.sarif "
                     f"--lcov {out}/coverage-js.info --out {out}/code-health-js.json",
                     _ready(oxlint), "Changed-function CRAP from oxlint complexity and tests-js lcov coverage.") | {
        "max_crap": CODE_HEALTH_DEFAULTS["max_crap"], "changed_only": True}
    for hook, report in ((lint, _starter_report("sarif", f"{out}/oxlint.sarif", "static_check")),
                         (tests_js, _starter_report("lcov", f"{out}/coverage/lcov.info", "custom")),
                         (health, _starter_report("code_health", f"{out}/code-health-js.json", "code_health"))):
        if report:
            hook["report"] = report
    arch = _js_arch_hook(_caps(profile, "architecture_linters", "dependency-cruiser"), files, planned, starter_texts)
    fast_check = _caps(profile, "property_frameworks", "fast-check")
    tests = (profile.get("commands") or {}).get("test") or []
    test_script = next((c for c in tests if c in NODE_TEST_COMMANDS), None)
    prop = _native("property-tests-js", "property_test", test_script or "npm test",
                   _ready(fast_check) and bool(test_script), "fast-check properties run by the package test script.")
    return [lint, typecheck, tests_js, health, arch, prop], planned


def _go_hooks(profile: Mapping[str, Any],
              starter_texts: Mapping[str, str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    vet = _caps(profile, "typecheckers", "go-vet")
    golangci = _caps(profile, "linters", "golangci-lint")
    depguard = _caps(profile, "architecture_linters", "depguard")
    fuzz = _caps(profile, "property_frameworks", "go-fuzz")
    rapid = _caps(profile, "property_frameworks", "rapid")
    go_ready = _ready(fuzz) or _ready(rapid)
    lint_installed = bool(golangci.get("installed"))
    tests_installed = all(_caps(profile, "test_runners", n).get("installed") for n in ("gotestsum", "gcov2lcov"))
    planned: dict[str, str] = {}
    mkdir, base, out = "mkdir -p build/factonio && ", '"${FACTONIO_BASE_REF:-HEAD}"', "build/factonio"
    starter = ""
    if not (golangci.get("configured") and depguard.get("configured")):
        starter = f"--config {_plan_starter(planned, starter_texts, 'golangci.yml')} "
    lint_config = "" if golangci.get("configured") else starter
    arch_config = "" if depguard.get("configured") else starter
    complexity = _plan_starter(planned, starter_texts, "golangci-complexity.yml")
    crap = _plan_starter(planned, starter_texts, "crap_check.py")
    lint = _native("lint-go", "static_check",
                   f"{mkdir}golangci-lint run {lint_config}--new-from-rev={base} --output.sarif.path={out}/golangci.sarif"
                   " ./...", lint_installed, "golangci-lint, new issues only (ratcheted against FACTONIO_BASE_REF).")
    arch = _native("architecture-go", "architecture",
                   f"{mkdir}golangci-lint run {arch_config}--enable-only depguard --new-from-rev={base} "
                   f"--output.sarif.path={out}/depguard.sarif ./...",
                   lint_installed, "depguard import rules, new issues only (ratcheted against FACTONIO_BASE_REF).")
    tests = _native("tests-go", "custom",
                    f"{mkdir}rm -f {out}/coverage-go.info && gotestsum --junitfile {out}/junit.xml -- "
                    f"-coverprofile={out}/coverage.out ./... && gcov2lcov -infile={out}/coverage.out "
                    f"-outfile={out}/lcov.info && cp {out}/lcov.info {out}/coverage-go.info",
                    tests_installed, "Go tests with JUnit plus lcov coverage (read by code-health-go).")
    health = _native("code-health-go", "code_health",
                     f"{mkdir}golangci-lint run --config {complexity} --issues-exit-code=0 "
                     f"--output.sarif.path={out}/complexity-go.sarif ./... && test -f {out}/coverage-go.info && "
                     f"python3 {crap} --complexity {out}/complexity-go.sarif --lcov {out}/coverage-go.info "
                     f"--out {out}/code-health-go.json",
                     lint_installed, "Changed-function CRAP from gocyclo complexity and tests-go lcov coverage.")
    for hook, parser, path in ((lint, "sarif", "golangci.sarif"), (arch, "sarif", "depguard.sarif"),
                               (tests, "lcov", "lcov.info"), (health, "code_health", "code-health-go.json")):
        report = _starter_report(parser, f"{out}/{path}", hook["kind"])
        if report:
            hook["report"] = report
    tests["exclusive"] = True
    health.update(max_crap=10, changed_only=True)
    arch_lint = _caps(profile, "architecture_linters", "go-arch-lint")
    go_arch = [_native("architecture-go-arch-lint", "architecture", "go-arch-lint check", _ready(arch_lint),
                       "go-arch-lint component rules from .go-arch-lint.yml.")] if arch_lint.get("configured") else []
    return [
        _native("go-vet", "static_check", "go vet ./...", _ready(vet), "go vet over every package."),
        lint, arch, *go_arch, tests, health,
        _native("property-tests-go", "property_test", "go test -run '^Fuzz' ./..." if _ready(fuzz) else "go test ./...",
                go_ready, "Go fuzz seed corpora / rapid properties."),
    ], planned


def _rust_hooks(profile: Mapping[str, Any],
                starter_texts: Mapping[str, str]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    workspace = _caps(profile, "architecture_linters", "rust-workspace")
    proptest = _caps(profile, "property_frameworks", "proptest")
    clippy = _ready(_caps(profile, "typecheckers", "cargo-clippy")) and _ready(_caps(profile, "linters", "clippy-sarif"))
    llvm_cov = _caps(profile, "test_runners", "cargo-llvm-cov")
    deny = _caps(profile, "architecture_linters", "cargo-deny")
    planned: dict[str, str] = {}
    crap = _plan_starter(planned, starter_texts, "crap_check.py")
    _plan_starter(planned, starter_texts, "clippy.toml")  # read via CLIPPY_CONF_DIR by code-health-rust
    # `--config` is a top-level cargo-deny option: cargo-deny 0.22 rejects `cargo deny check --config <path>`.
    deny_config = "" if deny.get("configured") else f" --config {_plan_starter(planned, starter_texts, 'deny.toml')}"
    lint = ("mkdir -p build/factonio && cargo clippy --workspace --all-targets --message-format=json -- -D warnings"
            " > build/factonio/clippy.json; status=$?;"
            " clippy-sarif < build/factonio/clippy.json > build/factonio/clippy.sarif && exit $status")
    health = ('mkdir -p build/factonio && CLIPPY_CONF_DIR="$PWD/.factonio" cargo clippy --workspace --all-targets'
              " --message-format=json -- -A clippy::all -W clippy::cognitive_complexity"
              " > build/factonio/complexity-rust.json"
              " && clippy-sarif < build/factonio/complexity-rust.json > build/factonio/complexity-rust.sarif"
              f" && test -f {RUST_COVERAGE} && python3 {crap} --complexity build/factonio/complexity-rust.sarif"
              f" --lcov {RUST_COVERAGE}"
              " --out build/factonio/code-health-rust.json")

    def gated_report(parser: str, path: str, kind: str) -> dict[str, Any]:
        report = _starter_report(parser, path, kind)
        return {"report": report} if report else {}

    hooks = [
        _native("lint-rust", "static_check", lint, clippy, "clippy lints as SARIF (warnings denied).")
        | gated_report("sarif", "build/factonio/clippy.sarif", "static_check"),
        _native("tests-rust", "custom",
                f"mkdir -p build/factonio && rm -f {RUST_COVERAGE} && cargo llvm-cov --workspace --lcov"
                f" --output-path build/factonio/lcov.info && cp build/factonio/lcov.info {RUST_COVERAGE}",
                _ready(llvm_cov), "Workspace tests with cargo-llvm-cov lcov coverage.")
        | {"exclusive": True} | gated_report("lcov", "build/factonio/lcov.info", "custom"),
        _native("deps-rust", "architecture", f"cargo deny{deny_config} check bans licenses sources", _ready(deny),
                "cargo-deny bans, licenses and sources (crate-boundary wrappers in deny.toml)."
                + (RUST_WORKSPACE_HINT if workspace.get("configured") else "")),
        _native("code-health-rust", "code_health", health, clippy and _ready(llvm_cov),
                "CRAP of changed functions: clippy cognitive complexity joined with tests-rust lcov coverage.")
        | {"max_crap": 10, "changed_only": True} | gated_report("code_health", "build/factonio/code-health-rust.json",
                                                         "code_health"),
        _native("architecture-rust", "architecture", "cargo check --workspace", _ready(workspace),
                "Cargo workspace crate boundaries compile."),
        _native("property-tests-rust", "property_test", "cargo test", _ready(proptest), "proptest properties."),
    ]
    return hooks, planned


def _generic_hooks() -> list[dict[str, Any]]:
    return [
        _hook("architecture", "architecture", _placeholder("architecture"), False, "Template: no architecture check."),
        _hook("property-tests", "property_test", _placeholder("property_test"), False, "Template: no property tests."),
    ]


def _optional_stack_hook_rows() -> tuple[tuple[str, str, str, str, str, str, str], ...]:
    """Pack `default_hooks` as ``(stack, hook, kind, capability category, capability, fallback command, description)``."""
    return tuple((p.id, h.name, h.kind, h.category, h.capability, h.command, h.description)
                 for p in stack_packs() for h in p.default_hooks)


# A pack hook's bound capability -> same-category alternatives, in preference order, used when it is not configured.
_CAPABILITY_ALTERNATIVES: dict[str, tuple[str, ...]] = {"checkstyle": ("detekt", "ktlint-gradle", "spotless"),
                                                         "maven-surefire": ("gradle-test",), "rspec": ("minitest",)}


def _optional_stack_hooks(profile: Mapping[str, Any], stacks: list[str],
                          files: Iterable[str] = ()) -> list[dict[str, Any]]:
    """Always-optional native hooks of the matched optional-hook stacks (a configured capability's command wins,
    then a configured `_CAPABILITY_ALTERNATIVES` entry's, else the bound capability's Gradle task in a Gradle
    repository, else the pack's fallback command). An `architecture_linters` row is scaffolded only when its
    capability is configured: an unconfigured architecture tool can only fail."""
    runner = jvm_gradle_runner(files)
    hooks: list[dict[str, Any]] = []
    for stack, name, kind, category, cap_name, fallback, description in _optional_stack_hook_rows():
        if stack in stacks:
            candidates = [_caps(profile, category, n) for n in (cap_name, *_CAPABILITY_ALTERNATIVES.get(cap_name, ()))]
            chosen = next((c for c in candidates if c.get("configured") and c.get("command")), candidates[0])
            if category == "architecture_linters" and not chosen.get("configured"):
                continue
            task = _GRADLE_TASKS.get(cap_name)
            fallback = f"{runner} {task}" if runner and task else fallback
            command = str(chosen["command"]) if chosen.get("configured") and chosen.get("command") else fallback
            hooks.append(_native(name, kind, command, _ready(chosen), description))
    return hooks


def scaffold_hooks_for_profile(
    profile: Mapping[str, Any],
    *,
    files: Iterable[str] = (),
    python_sources: Optional[Mapping[str, str]] = None,
    template_text: Optional[str] = None,
    starter_texts: Mapping[str, str] = {},
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """``(schema-v2 hooks, planned .factonio/ files)`` for a fresh repository's detected stacks.

    Only the Python `architecture` hook is required (the repo's own invariants test, or the stdlib checker
    ratcheted against a generated baseline); every external native hook and template (the `mutation` hook
    included) is ``optional``, so
    ``init`` never runs a repo tool and ``init --prove`` never fails on a missing tool or legacy debt.
    ``starter_texts`` maps `STACK_STARTERS` names to their template text; the generic jscpd ``code-health`` hook is
    scaffolded only when no stack hook already has kind ``code_health``."""
    for name in starter_texts:
        validate_starter_name(name)
    file_set = set(files)
    stacks = list(profile.get("stack_profiles") or ["generic"])
    hooks: list[dict[str, Any]] = []
    planned: dict[str, str] = {}
    if "python" in stacks:
        py_hooks, planned = _python_hooks(profile, file_set, python_sources or {}, template_text, starter_texts)
        hooks += py_hooks
    if "js_ts" in stacks:
        js_hooks, js_planned = _js_hooks(profile, file_set, starter_texts)
        hooks += js_hooks
        planned = {**planned, **js_planned}
    if "go" in stacks:
        go_hooks, go_planned = _go_hooks(profile, starter_texts)
        hooks += go_hooks
        planned = {**planned, **go_planned}
    if "rust" in stacks:
        rust_hooks, rust_planned = _rust_hooks(profile, starter_texts)
        hooks += rust_hooks
        planned = {**planned, **rust_planned}
    hooks = (hooks or _generic_hooks()) + _optional_stack_hooks(profile, stacks, file_set)
    if not any(h["kind"] == "code_health" for h in hooks):
        hooks.append(_code_health_hook())
    return hooks + [_mutation_hook(profile, file_set)], planned


# --- storage diagnostics (`harness check` `storage`, `harness init` `storage_advisories`) ---------------------------

STORAGE_ADVISORY_CODES: tuple[str, ...] = (
    "cross_fs_checkout_cache", "work_root_fallback", "cow_unavailable", "large_npm_repo_consider_pnpm_or_bun",
    "playwright_browsers_cache_opt_in", "setup_without_cache_env", "dep_cache_opt_in", "dep_cache_unmatched",
    "uv_cache_opt_in", "uv_link_mode_clone", "go_cache_opt_in", "cargo_target_dir_opt_in", "sccache_not_wired",
)
# The advisories decided from Repository files alone (what `harness init --dry-run` can report before any run).
STATIC_STORAGE_ADVISORIES: frozenset[str] = frozenset({"large_npm_repo_consider_pnpm_or_bun",
                                                       "playwright_browsers_cache_opt_in"})
STORAGE_ADVISORY_TEXT: dict[str, str] = {
    "cross_fs_checkout_cache": "the checkout and its {cache_dir} are on different filesystems; installs copy "
                               "instead of linking or cloning",
    "work_root_fallback": "the throwaway checkout root work/ is unusable or not on the {cache_dir} filesystem; "
                          "Mechanical Verification installs copy instead of linking or cloning",
    "cow_unavailable": "no copy-on-write clone between work/ and {cache_dir}; dep_cache snapshots are bypassed "
                       "(btrfs, XFS reflink=1 and APFS support it)",
    "large_npm_repo_consider_pnpm_or_bun": "a large package-lock.json installed with npm; pnpm or bun link from a "
                                           "shared store, or opt in to dep_cache",
    "playwright_browsers_cache_opt_in": "Playwright without PLAYWRIGHT_BROWSERS_PATH in cache_env; declare "
                                        "\"{cache_dir}/ms-playwright\" when a setup step runs `playwright install`",
    "setup_without_cache_env": "setup_steps run with an empty effective cache_env; declare \"{cache_dir}/...\" "
                               "package-manager caches (e.g. UV_CACHE_DIR, GOMODCACHE) so installs stay warm",
    "dep_cache_opt_in": "a Stack Pack default dep_cache tree matches a setup step; add \"dep_cache\": {} to restore it "
                        "from a copy-on-write snapshot instead of re-installing",
    "dep_cache_unmatched": "dep_cache is on but plans no tree (no setup step matches a tree installer, two do, or "
                           "trees overlap); fix dep_cache.trees or setup_steps",
    "uv_cache_opt_in": "a `uv sync` / `uv pip` setup step without UV_CACHE_DIR in cache_env; declare \"{cache_dir}/uv\"",
    "uv_link_mode_clone": "a `uv sync` / `uv pip` setup step without --link-mode on a copy-on-write filesystem; add "
                          "--link-mode=clone to its argv",
    "go_cache_opt_in": "a root go.mod without GOCACHE and GOMODCACHE in cache_env; keep the go Stack Pack defaults or "
                       "declare \"{cache_dir}/go-build\" and \"{cache_dir}/go-mod\"",
    "cargo_target_dir_opt_in": "a root Cargo.toml without CARGO_TARGET_DIR in cache_env; keep the rust Stack Pack "
                               "default or declare \"{cache_dir}/cargo-target\"",
    "sccache_not_wired": "SCCACHE_DIR is in cache_env but no rustc wrapper is set; set build.rustc-wrapper = "
                         "\"sccache\" in .cargo/config.toml or prefix the argv with `env RUSTC_WRAPPER=sccache`",
}
UV_CACHE_ENV = "UV_CACHE_DIR"
GO_CACHE_ENV: tuple[str, ...] = ("GOCACHE", "GOMODCACHE")
CARGO_TARGET_ENV = "CARGO_TARGET_DIR"
SCCACHE_ENV = "SCCACHE_DIR"
_UV_INSTALLS: tuple[list[str], ...] = (["uv", "sync"], ["uv", "pip"])
_RUSTC_WRAPPER_ASSIGNMENTS: tuple[str, ...] = ("RUSTC_WRAPPER=", "RUSTC_WORKSPACE_WRAPPER=")
_CARGO_WRAPPER_KEYS: tuple[str, ...] = ("rustc-wrapper", "rustc-workspace-wrapper")
_NO_COW: tuple[str, ...] = ("unsupported", "cross_device")
LARGE_NPM_LOCKFILE_PACKAGES = 1000
PLAYWRIGHT_CACHE_ENV = "PLAYWRIGHT_BROWSERS_PATH"
MEMORY_FS_TYPES: frozenset[str] = frozenset({"tmpfs", "ramfs"})
_NPM_INSTALL_RE = re.compile(r"(?:^|[\s;&|(])npm\s+(?:ci|install|i)(?=$|[\s;&|)])")
_PLAYWRIGHT_INSTALL_RE = re.compile(r"(?<![\w-])playwright\s+install(?![\w-])")
_PLAYWRIGHT_DEPS = frozenset({"playwright", "@playwright/test"})
_MOUNT_ESCAPE_RE = re.compile(r"\\([0-7]{3})")


def runs_npm_install(commands: Iterable[str]) -> bool:
    """Whether any setup command runs ``npm ci`` / ``npm install`` / ``npm i``."""
    return any(_NPM_INSTALL_RE.search(c) for c in commands)


def uses_playwright(package_json: Any, commands: Iterable[str]) -> bool:
    """Whether ``package.json`` declares ``playwright`` / ``@playwright/test`` or a setup command runs
    ``playwright install``."""
    declared = {n for key in ("dependencies", "devDependencies") for n in _strings(_dig(package_json, key))}
    return bool(declared & _PLAYWRIGHT_DEPS) or any(_PLAYWRIGHT_INSTALL_RE.search(c) for c in commands)


def lockfile_package_count(lockfile: Any) -> Optional[int]:
    """The number of keys of a parsed ``package-lock.json``'s top-level ``packages`` object (v2/v3, the ``""`` root
    entry included), else ``None``."""
    packages = lockfile.get("packages") if isinstance(lockfile, dict) else None
    return len(packages) if isinstance(packages, dict) else None


def _mount_contains(mount_point: str, path: str) -> bool:
    return mount_point == "/" or path == mount_point or path.startswith(mount_point + "/")


def memory_backed_mount(mountinfo: str, path: str) -> Optional[bool]:
    """Whether the mount holding the absolute ``path`` in a ``/proc/self/mountinfo`` text is ``tmpfs`` / ``ramfs``:
    the longest containing mount point (octal escapes such as ``\\040`` decoded; the last line wins a tie, it is
    mounted on top), its filesystem type the first field after the `` - `` separator. ``None`` when none parses."""
    best: Optional[tuple[int, str]] = None
    for line in mountinfo.splitlines():
        head, sep, tail = line.partition(" - ")
        fields, fs_type = head.split(" "), tail.split(" ")[0]
        if not sep or len(fields) < 5 or not fs_type:
            continue
        mount_point = _MOUNT_ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 8)), fields[4])
        if _mount_contains(mount_point, path) and (best is None or len(mount_point) >= best[0]):
            best = (len(mount_point), fs_type)
    return None if best is None else best[1] in MEMORY_FS_TYPES


def _large_npm_lockfile(facts: Mapping[str, Any]) -> bool:
    count = facts.get("js_lockfile_packages")
    large = facts.get("js_lockfile_over_cap") is True or (type(count) is int and count >= LARGE_NPM_LOCKFILE_PACKAGES)
    return large and facts.get("npm_install") is True


def uv_install_steps(steps: Iterable[Any]) -> tuple[int, int]:
    """``(uv steps, unpinned)`` of canonical ``[{cwd, argv}]`` setup ``steps``: how many argvs are ``uv sync ...`` /
    ``uv pip ...``, and how many of those carry no ``--link-mode`` / ``--link-mode=<mode>`` token."""
    argvs = [step.get("argv") for step in steps if isinstance(step, Mapping)]
    uv = [a for a in argvs if isinstance(a, list) and a[:2] in _UV_INSTALLS]
    unpinned = [a for a in uv if not any(t == "--link-mode" or str(t).startswith("--link-mode=") for t in a)]
    return len(uv), len(unpinned)


def sets_rustc_wrapper(commands: Iterable[str]) -> bool:
    """Whether any command assigns ``RUSTC_WRAPPER=`` / ``RUSTC_WORKSPACE_WRAPPER=``."""
    return any(assignment in command for command in commands for assignment in _RUSTC_WRAPPER_ASSIGNMENTS)


def cargo_config_sets_wrapper(config: Any) -> bool:
    """Whether a parsed Cargo ``config.toml`` sets a non-empty ``build.rustc-wrapper`` /
    ``build.rustc-workspace-wrapper``."""
    build = config.get("build") if isinstance(config, Mapping) else None
    return isinstance(build, Mapping) and any(isinstance(build.get(k), str) and build.get(k) != ""
                                              for k in _CARGO_WRAPPER_KEYS)


def cargo_target_dir_mode(cache_env: Collection[str], slotted: Collection[str]) -> str:
    """``slotted`` / ``shared`` / ``unset``: how the effective ``cache_env`` declares `CARGO_TARGET_ENV`."""
    if CARGO_TARGET_ENV in slotted:
        return "slotted"
    return "shared" if CARGO_TARGET_ENV in cache_env else "unset"


def dep_cache_plan_state(enabled: bool, plan: Any) -> str:
    """``disabled`` (no ``dep_cache``), ``planned`` (its plan is a non-empty tree list) or ``unmatched`` (no tree, or a
    `dep_policy.Bypass`)."""
    if not enabled:
        return "disabled"
    return "planned" if isinstance(plan, list) and plan else "unmatched"


def _positive(facts: Mapping[str, Any], key: str) -> bool:
    value = facts.get(key)
    return type(value) is int and value > 0


def _lacks(keys: Optional[frozenset[str]], *names: str) -> bool:
    """Whether a known effective ``cache_env`` misses any of ``names`` (unknown: never)."""
    return keys is not None and not keys.issuperset(names)


def _warm_cache_advisories(facts: Mapping[str, Any]) -> dict[str, bool]:
    raw = facts.get("effective_cache_env_keys")
    keys = frozenset(raw) if isinstance(raw, list) and all(isinstance(k, str) for k in raw) else None
    cow = facts.get("cow_clone")
    cargo = facts.get("cargo_manifest") is True
    return {
        "setup_without_cache_env": _positive(facts, "setup_steps_count") and keys == frozenset(),
        "dep_cache_opt_in": facts.get("dep_cache_plan") == "disabled" and _positive(facts, "dep_cache_default_plan")
        and isinstance(cow, str) and cow not in _NO_COW,
        "dep_cache_unmatched": facts.get("dep_cache_plan") == "unmatched",
        "uv_cache_opt_in": _positive(facts, "uv_steps") and _lacks(keys, UV_CACHE_ENV),
        "uv_link_mode_clone": _positive(facts, "uv_steps_unpinned") and cow == "supported",
        "go_cache_opt_in": facts.get("go_module") is True and _lacks(keys, *GO_CACHE_ENV),
        "cargo_target_dir_opt_in": cargo and _lacks(keys, CARGO_TARGET_ENV),
        "sccache_not_wired": cargo and keys is not None and SCCACHE_ENV in keys and facts.get("cargo_wrapper") is False,
    }


def storage_advisories(facts: Any) -> list[str]:
    """The `STORAGE_ADVISORY_CODES` (in that order, each at most once) the gathered storage ``facts`` warrant; any
    missing, ``None`` or ill-typed fact warrants nothing. Advisory only: never an error or warning."""
    if not isinstance(facts, Mapping):
        return []
    warranted = {
        **_warm_cache_advisories(facts),
        "cross_fs_checkout_cache": facts.get("checkout_fs_matches_cache") is False,
        "work_root_fallback": facts.get("work_root_unusable") is True
        or facts.get("work_root_fs_matches_cache") is False,
        "cow_unavailable": facts.get("cow_clone") in ("unsupported", "cross_device"),
        "large_npm_repo_consider_pnpm_or_bun": _large_npm_lockfile(facts),
        "playwright_browsers_cache_opt_in": facts.get("playwright") is True
        and facts.get("playwright_cache_configured") is not True,
    }
    return [code for code in STORAGE_ADVISORY_CODES if warranted[code]]


def static_storage_advisories(facts: Any) -> list[str]:
    """The `STATIC_STORAGE_ADVISORIES` subset of `storage_advisories` (Repository-file facts only)."""
    return [code for code in storage_advisories(facts) if code in STATIC_STORAGE_ADVISORIES]
