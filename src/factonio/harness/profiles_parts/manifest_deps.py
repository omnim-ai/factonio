"""Stdlib-only dependency-manifest probes of the profile core: declared dependencies (Python, Node, Cargo, Gradle),
Node / Python setup commands and per-stack verify-command candidates, file-convention routes, Python source
paths, capability lookups and the storage advisories (dependency cache, npm / Playwright, memory-backed mounts)
`harness doctor` reports for setup steps.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Collection, Iterable, Mapping, Optional


TEST_DIRS = frozenset({"tests", "test", "spec", "__tests__"})


# Non-hidden `harness.schema.SKIP_DIRS` (vendored / build output): never a polyglot subproject.
VENDOR_DIRS = frozenset({
    "node_modules", "venv", "env", "__pycache__", "dist", "build", "target", "vendor", "coverage", "site-packages",
})


def dig(manifest: Any, *keys: str) -> Any:
    for key in keys:
        manifest = manifest.get(key) if isinstance(manifest, dict) else None
    return manifest


def has_key(key: str, *path: str) -> Callable[[Mapping[str, Any]], bool]:
    return lambda m: dig(m.get(key), *path) is not None


def python_dependency_tables(manifests: Mapping[str, Any]) -> list[Any]:
    pyproject = manifests.get("pyproject") or {}
    poetry_groups = dig(pyproject, "tool", "poetry", "group")
    groups = [*(dig(pyproject, "project", "optional-dependencies") or {}).values(),
              *(dig(pyproject, "dependency-groups") or {}).values(),
              *(dig(g, "dependencies") for g in (poetry_groups.values() if isinstance(poetry_groups, dict) else ()))]
    return [dig(pyproject, "project", "dependencies"), dig(pyproject, "tool", "poetry", "dependencies"),
            dig(pyproject, "tool", "poetry", "dev-dependencies"), *groups,
            str(manifests.get("requirements") or "").splitlines()]


def node_dependency_tables(manifests: Mapping[str, Any]) -> list[Any]:
    pkg = manifests.get("package_json") or {}
    return [pkg.get("dependencies"), pkg.get("devDependencies")]


def declares_dependency(tables: Callable[[Mapping[str, Any]], list[Any]], *names: str,
                         normalize: Callable[[str], str] = str) -> Callable[[Mapping[str, Any]], bool]:
    """Any of ``names`` declared in the dependency ``tables`` of one ecosystem only (no cross-manifest leak),
    compared after that ecosystem's ``normalize``."""
    wanted = {normalize(name) for name in names}
    return lambda m: bool({normalize(name) for name in _table_names(tables(m))} & wanted)


_CARGO_DEP_TABLES: tuple[tuple[str, ...], ...] = (("dependencies",), ("dev-dependencies",),
                                                  ("workspace", "dependencies"))


def _cargo_tables(cargo: Any) -> list[Any]:
    targets = dig(cargo, "target")
    per_target = targets.values() if isinstance(targets, dict) else ()
    return [*(dig(cargo, *path) for path in _CARGO_DEP_TABLES),
            *(dig(target, kind) for target in per_target for kind in ("dependencies", "dev-dependencies"))]


def _cargo_package(key: str, spec: Any) -> str:
    """The crate a dependency entry resolves to: its non-empty ``package`` rename, else its table key."""
    package = spec.get("package") if isinstance(spec, dict) else None
    return package if isinstance(package, str) and package.strip() else key


def cargo_dependency_names(cargo: Any) -> set[str]:
    """Crate names (``-`` read as ``_``, as crates.io does) of the `_CARGO_DEP_TABLES` and ``[target.*]``
    dependency tables of ``Cargo.toml``, honoring ``package = "..."`` renames."""
    return {_cargo_package(str(key), spec).replace("-", "_") for table in _cargo_tables(cargo)
            if isinstance(table, dict) for key, spec in table.items()}


def cargo_declares(*crates: str) -> Callable[[Mapping[str, Any]], bool]:
    wanted = {crate.replace("-", "_") for crate in crates}
    return lambda m: bool(wanted & cargo_dependency_names(m.get("cargo_toml")))


def cargo_uses_kani(m: Mapping[str, Any]) -> bool:
    """Kani proof evidence in the root ``Cargo.toml``: a ``[package|workspace.metadata.kani]`` table, a ``kani`` /
    ``kani-verifier`` dependency, or ``cfg(kani)`` in a ``[lints.rust]`` / ``[workspace.lints.rust]``
    ``unexpected_cfgs`` ``check-cfg`` list."""
    cargo = m.get("cargo_toml")
    check_cfgs = [dig(cargo, *prefix, "lints", "rust", "unexpected_cfgs", "check-cfg") for prefix in ((), ("workspace",))]
    return (any(dig(cargo, table, "metadata", "kani") is not None for table in ("package", "workspace"))
            or cargo_declares("kani", "kani-verifier")(m)
            or any(isinstance(cfgs, list) and "cfg(kani)" in cfgs for cfgs in check_cfgs))


MAVEN = "mvn -B"


GRADLE_MARKERS = frozenset({"build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "gradlew"})


_DEP_NAME_RE = re.compile(r"@?[A-Za-z0-9][A-Za-z0-9_.\-/]*")


def strings(value: Any) -> list[str]:
    """String items of a list, or the keys of a table (dependency maps); anything else is empty."""
    if isinstance(value, dict):
        return [str(k) for k in value]
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _table_names(tables: Iterable[Any]) -> set[str]:
    specs = (s.strip() for table in tables for s in strings(table))
    return {m.group(0).lower() for m in map(_DEP_NAME_RE.match, specs) if m}


def dependency_names(manifests: Mapping[str, Any]) -> set[str]:
    """Lower-cased dependency names declared by pyproject, requirements, package.json, Cargo.toml, composer.json
    and go.mod."""
    cargo = manifests.get("cargo_toml") or {}
    composer = manifests.get("composer_json") or {}
    names = _table_names([
        *python_dependency_tables(manifests), *node_dependency_tables(manifests), cargo.get("dependencies"),
        cargo.get("dev-dependencies"), dig(cargo, "workspace", "dependencies"),
        dig(composer, "require"), dig(composer, "require-dev"),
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
        elif "/" not in tail and is_project_dir(head):
            out.setdefault(head, set()).add(tail)
    return out


def is_project_dir(name: str) -> bool:
    return bool(name) and name[0] not in ".-" and name not in TEST_DIRS and name not in VENDOR_DIRS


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


NODE_LOCKFILES: tuple[tuple[str, str], ...] = (
    ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lock", "bun"), ("bun.lockb", "bun"),
    ("package-lock.json", "npm"),
)


NODE_MANAGERS: frozenset[str] = frozenset({"pnpm", "yarn", "bun", "npm"})


PYTHON_SETUP_LOCKFILES: tuple[tuple[str, str], ...] = (
    ("uv.lock", "uv sync"), ("poetry.lock", "poetry install"), ("Pipfile.lock", "pipenv install"),
    ("Pipfile", "pipenv install"),
)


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


LOCKFILES: frozenset[str] = frozenset({
    *(name for name, _ in NODE_LOCKFILES), *(name for name, _ in PYTHON_SETUP_LOCKFILES if name != "Pipfile"),
    "Cargo.lock", "go.sum", "Gemfile.lock", "composer.lock", "mix.lock", "packages.lock.json",
    "gradle.lockfile",
})


Commands = dict[str, list[str]]


_GEM_RE = re.compile(r"""^[ \t]*gem[ \t(]+['"]([A-Za-z0-9_.-]+)['"]""", re.MULTILINE)


def doc_text(docs: Mapping[str, Any], name: str) -> str:
    value = docs.get(name)
    return value if isinstance(value, str) else ""


def _python_commands(names: set[str], docs: Mapping[str, Any]) -> Commands:
    setup = detect_python_setup_command(names)
    pytest = bool(names & {"pytest.ini", "conftest.py"}) or "pytest" in dependency_names(
        {"pyproject": docs.get("pyproject.toml")})
    test = "python3 -m pytest -q" if pytest else "python3 -m unittest discover -s tests -q"
    return {"setup": [setup] if setup else [], "build": ["python3 -W error -m compileall -q ."],
            "test": [test] if pytest or "tests/" in names else []}


def _node_commands(names: set[str], docs: Mapping[str, Any]) -> Commands:
    pkg = docs.get("package.json")
    manager, locked = detect_node_package_manager(names, pkg)
    scripts = dig(pkg, "scripts")
    scripts = scripts if isinstance(scripts, dict) else {}
    out: Commands = {"setup": [node_setup_command(manager, locked)]}
    for script in ("build", "test", "lint"):
        out[script] = [node_script_command(manager, script)] if script in scripts else []
    return out


def _jvm_commands(names: set[str], docs: Mapping[str, Any]) -> Commands:
    if "pom.xml" in names:
        tool = "./mvnw -B" if "mvnw" in names else MAVEN
        return {"build": [f"{tool} -DskipTests package"], "test": [f"{tool} test"]}
    tool = _gradle_tool(names)
    return {"build": [f"{tool} assemble"], "test": [f"{tool} test"]}


def _cpp_commands(names: set[str], docs: Mapping[str, Any]) -> Commands:
    if "CMakeLists.txt" in names:
        return {"setup": ["cmake -S . -B build"], "build": ["cmake --build build"], "test": ["ctest --test-dir build --output-on-failure"]}
    return {"setup": ["meson setup build"], "build": ["meson compile -C build"], "test": ["meson test -C build"]}


def _ruby_commands(names: set[str], docs: Mapping[str, Any]) -> Commands:
    gems = {gem.split("-")[0].lower() for gem in _GEM_RE.findall(doc_text(docs, "Gemfile"))}
    rspec = bool(names & {".rspec", "spec/"}) or "rspec" in gems
    return {"setup": ["bundle install"] if "Gemfile" in names else [],
            "test": ["bundle exec rspec" if rspec else "bundle exec rake test"],
            "lint": ["bundle exec rubocop"] if ".rubocop.yml" in names or "rubocop" in gems else []}


def _php_commands(names: set[str], docs: Mapping[str, Any]) -> Commands:
    deps = dependency_names({"composer_json": docs.get("composer.json")})
    phpunit = bool(names & {"phpunit.xml", "phpunit.xml.dist"}) or "phpunit/phpunit" in deps
    phpstan = bool(names & {"phpstan.neon", "phpstan.neon.dist", "phpstan.dist.neon"}) or "phpstan/phpstan" in deps
    return {"setup": ["composer install"], "test": ["vendor/bin/phpunit"] if phpunit else [],
            "lint": ["vendor/bin/phpstan analyse"] if phpstan else []}


def _elixir_commands(names: set[str], docs: Mapping[str, Any]) -> Commands:
    credo = ".credo.exs" in names or ":credo" in doc_text(docs, "mix.exs")
    return {"setup": ["mix deps.get"], "build": ["mix compile"], "test": ["mix test"],
            "lint": ["mix format --check-formatted", *(["mix credo"] if credo else [])]}


def _fixed(**commands: str) -> Callable[[set[str], Mapping[str, Any]], Commands]:
    return lambda names, docs: {kind: [cmd] for kind, cmd in commands.items()}


STACK_COMMANDS: dict[str, Callable[[set[str], Mapping[str, Any]], Commands]] = {
    "python": _python_commands, "js_ts": _node_commands,
    "go": _fixed(build="go build ./...", test="go test ./..."), "rust": _fixed(build="cargo build", test="cargo test"),
    "jvm": _jvm_commands,
    "dotnet": _fixed(setup="dotnet restore", build="dotnet build", test="dotnet test",
                     lint="dotnet format --verify-no-changes"),
    "ruby": _ruby_commands, "php": _php_commands,
    "elixir": _elixir_commands,
    "cpp": _cpp_commands,
}


_NEXT_EXTS = frozenset({"ts", "tsx", "js", "jsx", "mjs", "cjs"})


def url(segments: list[str]) -> str:
    """``/a/[id]`` from route segments, dropping ``(group)`` and ``@slot`` segments."""
    kept = [s for s in segments if not (s.startswith("(") and s.endswith(")")) and not s.startswith("@")]
    return "/" + "/".join(kept)


def _next_app_route(parts: list[str], stem: str, ext: str) -> Optional[str]:
    if "app" not in parts[:-1] or stem != "route" or ext not in _NEXT_EXTS:
        return None
    return url(parts[parts.index("app") + 1:-1])


def next_pages_route(parts: list[str], stem: str, ext: str) -> Optional[str]:
    starts = [i for i in range(len(parts) - 2) if parts[i] == "pages" and parts[i + 1] == "api"]
    if not starts or ext not in _NEXT_EXTS:
        return None
    segments = parts[starts[0] + 1:-1] + ([] if stem == "index" else [stem])
    return url(segments)


def svelte_route(parts: list[str], stem: str, ext: str) -> Optional[str]:
    starts = [i for i in range(len(parts) - 2) if parts[i] == "src" and parts[i + 1] == "routes"]
    if not starts or stem != "+server" or ext not in ("ts", "js"):
        return None
    return url(parts[starts[0] + 2:-1])


def discover_file_routes(files: Iterable[str]) -> dict[str, str]:
    """``{"ANY /path": source file}`` for file-system routers: Next.js App Router ``app/**/route.<ext>``, Next.js
    Pages API ``pages/api/**`` (``/index`` stripped) and SvelteKit ``src/routes/**/+server.{ts,js}``. Test
    directories and ``_private`` segments are ignored; the first sorted file wins a route."""
    routes: dict[str, str] = {}
    for rel in sorted(files):
        parts = rel.split("/")
        stem, dot, ext = parts[-1].rpartition(".")
        if not dot or parts[0] in TEST_DIRS or any(p.startswith("_") for p in parts):
            continue
        for find in (_next_app_route, next_pages_route, svelte_route):
            path = find(parts, stem, ext)
            if path is not None:
                routes.setdefault(f"ANY {path}", rel)
                break
    return routes


def python_source_paths(files: Iterable[str]) -> list[str]:
    """Production ``.py`` files the architecture baseline scans: no test directories or hidden segments."""
    return sorted(
        f for f in files
        if f.endswith(".py") and f.split("/", 1)[0] not in TEST_DIRS
        and not any(part.startswith(".") for part in f.split("/"))
    )


def cap_entry(profile: Mapping[str, Any], category: str, name: str) -> dict[str, Any]:
    for entry in (profile.get("capabilities") or {}).get(category) or []:
        if entry.get("name") == name:
            return dict(entry)
    return {"configured": False, "installed": False, "paths": []}


def uses_bun(profile: Mapping[str, Any]) -> bool:
    """The repository's Node manager is ``bun`` (its detected setup command) or ``bun test`` is configured."""
    setup = (profile.get("commands") or {}).get("setup") or []
    manager = next((c.split()[0] for c in setup if c.split() and c.split()[0] in NODE_MANAGERS), None)
    return manager == "bun" or bool(cap_entry(profile, "test_runners", "bun-test").get("configured"))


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
    declared = {n for key in ("dependencies", "devDependencies") for n in strings(dig(package_json, key))}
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
