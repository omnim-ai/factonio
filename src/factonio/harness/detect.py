"""Repository stack / surface detection and the generated feature map and Launch-Cleanup phases."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from .profiles import (
    CI_VERIFY_RE,
    GOLANGCI_CONFIGS,
    LOCAL_INSTALL_PATHS,
    STACK_DOC_NAMES,
    detect_capabilities,
    detect_node_package_manager,
    detect_python_setup_command,
    detect_stack_profiles,
    detect_subdir_polyglot,
    dir_markers,
    discover_file_routes,
    discover_workspace_packages,
    extract_gitlab_ci_commands,
    extract_justfile_targets,
    extract_workflow_run_commands,
    matched_manifests,
    merge_stack_pack_metadata,
    node_script_command,
    node_setup_command,
    optional_hook_stacks,
    parse_cargo_workspaces,
    parse_go_work_uses,
    parse_gradle_settings_includes,
    parse_package_json_workspaces,
    parse_pnpm_workspace_yaml,
    scoped_command_body,
    stack_commands,
    stack_packs,
)
from .flags import MAX_FLAG_REGISTRY_BYTES, detect_feature_flags
from .runtime import list_repo_files, load_toml
from .runtime_parts.fs_primitives import facade, path_is_file, read_confined_file
from .runtime_parts.harness_files import load_json, read_text
from .schema import (
    HARNESS_DIR_NAME,
    HARNESS_JSON_NAME,
    LANG_BY_EXT,
    SCAN_EXTS,
    SOURCE_EXTS,
    TEST_DIRS,
    as_dict,
    pruned_path_filter,
    slug_id,
    unique_id,
)

STACK_METADATA_KEYS: tuple[str, ...] = ("cache_env", "regenerable_dirs")


def harness_stack_metadata(root: Path, *, ignore_invalid: bool = False) -> dict[str, Any]:
    """The ``cache_env`` / ``regenerable_dirs`` keys a readable ``.factonio/harness.json`` declares (else ``{}``);
    their values are validated later by `merge_stack_pack_metadata`, so an invalid declaration fails closed.
    ``ignore_invalid`` drops each key `merge_stack_pack_metadata` rejects instead (read-only audits, which report
    the invalid declaration through `validate_manifest`)."""
    manifest = load_json(root / HARNESS_DIR_NAME / HARNESS_JSON_NAME)
    declared = {key: manifest[key] for key in STACK_METADATA_KEYS if key in manifest}
    return {key: value for key, value in declared.items()
            if not ignore_invalid or _valid_stack_metadata(key, value)}


def _valid_stack_metadata(key: str, value: Any) -> bool:
    try:
        merge_stack_pack_metadata([], {key: value})
    except ValueError:
        return False
    return True


HTTP_VERBS = "get|post|put|patch|delete|head|options"
PY_ROUTE_RE = re.compile(
    rf"@\s*[A-Za-z_][\w.]*\.({HTTP_VERBS})\(\s*[rbuf]?[\"']([^\"']+)[\"']", re.IGNORECASE
)
PY_FLASK_RE = re.compile(
    r"@\s*[A-Za-z_][\w.]*\.(?:route|api_route)\(\s*[rbuf]?[\"']([^\"']+)[\"']([^)]*)\)"
)
JS_ROUTE_RE = re.compile(
    rf"\b(?:app|router|server|api|fastify|route[r]?s?)\.({HTTP_VERBS})\(\s*[\"'`]([^\"'`]+)[\"'`]",
    re.IGNORECASE,
)
GO_ROUTE_RE = re.compile(r"\b(?:HandleFunc|Handle)\(\s*\"([^\"]+)\"")
# Gin `r.GET`, Echo `e.POST`, Chi `r.Get` (and `Any`) with a literal absolute path.
GO_FRAMEWORK_ROUTE_RE = re.compile(
    r"\b[A-Za-z_]\w*\.(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|Any|Get|Post|Put|Patch|Delete|Head|Options)"
    r"\(\s*\"(/[^\"]*)\"")
RUBY_ROUTE_RE = re.compile(rf"^\s*({HTTP_VERBS})\s+[\"']([^\"']+)[\"']", re.MULTILINE)
RAILS_RESOURCES_RE = re.compile(r"^\s*resources?\s+:(\w+)", re.MULTILINE)
RAILS_MATCH_RE = re.compile(r"^\s*match\s+[\"']([^\"']+)[\"']", re.MULTILINE)
DJANGO_PATH_RE = re.compile(r"(?<![\w.])(?:re_)?path\(\s*[rbuf]?[\"']\^?([^\"'$]*)\$?[\"']")
RUST_ATTR_ROUTE_RE = re.compile(rf"#\[\s*(?:\w+::)*({HTTP_VERBS})\(\s*\"(/[^\"]*)\"")
RUST_AXUM_ROUTE_RE = re.compile(rf"\.route\(\s*\"(/[^\"]*)\"\s*,\s*(?:\w+::)*({HTTP_VERBS}|any)\(")
SPRING_ROUTE_RE = re.compile(
    r"@(Get|Post|Put|Patch|Delete|Request)Mapping\(\s*(?:(?:value|path)\s*=\s*)?[{\[]?\s*\"([^\"]*)\"")
JAXRS_PATH_RE = re.compile(r"@Path\(\s*(?:value\s*=\s*)?\"([^\"]*)\"")
# Ktor routing DSL `get("/x") {` / `route("/x") {`: receiver-free, literal absolute path, trailing lambda.
KTOR_ROUTE_RE = re.compile(rf"(?<!\w)({HTTP_VERBS}|route)\(\s*\"(/[^\"$\\\n]*)\"\s*\)\s*\{{")
METHODS_RE = re.compile(r"methods\s*=\s*[\[(]([^\])]*)[\])]")
ADD_PARSER_RE = re.compile(r"\.add_parser\(\s*[rbuf]?[\"']([^\"']+)[\"']")
CLICK_RE = re.compile(r"@\s*[A-Za-z_][\w.]*\.command\(\s*(?:name\s*=\s*)?[\"']([^\"']+)[\"']")
# Typer / Click `@app.command()` without a name: the function name, `_` -> `-`.
TYPER_RE = re.compile(r"@\s*[A-Za-z_][\w.]*\.command\(\s*\)[ \t]*\n(?:[ \t]*@[^\n]*\n)*[ \t]*(?:async\s+)?def\s+(\w+)")
COBRA_USE_RE = re.compile(r"\bUse:\s*\"([A-Za-z0-9][\w.-]*)")
# clap command names: `#[command(name = "x")]` / `#[clap(name = "x")]`, `.subcommand(<path::>Command::new("x"))` and
# `SubCommand::with_name("x")`; a bare `Command::new("x")` is usually `std::process::Command`, never a CLI name.
CLAP_RE = re.compile(
    r"#\[(?:command|clap)\([^\]]*?\bname\s*=\s*\"([^\"]+)\""
    r"|\.subcommand\(\s*(?:\w+::)*Command::new\(\s*\"([^\"]+)\""
    r"|\bSubCommand::with_name\(\s*\"([^\"]+)\"")
CLI_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
# `go list ./...` command dirs: import-path-legal ASCII, no leading `.`/`_`/`-`, no trailing `.`.
GO_CMD_DIR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~+-]*(?<!\.)")
GO_SPACE = " \t\r\n"
LANGUAGE_TOKENS: frozenset[str] = frozenset(LANG_BY_EXT.values())
MAKE_TARGET_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)\s*:(?!=)", re.MULTILINE)
# Make / just targets that become build / test / lint / start commands.
TARGET_KINDS: tuple[tuple[str, str], ...] = (
    ("build", "build"), ("test", "test"), ("check", "test"), ("lint", "lint"), ("run", "start"),
)
JUSTFILES: tuple[str, ...] = ("justfile", "Justfile", ".justfile")
CI_SETUP_SUBCMD_RE = re.compile(
    r"(?:\A|\s)(?:pip\s+install|npm\s+(?:ci|install)|uv\s+sync|(?:pnpm|yarn|bun|poetry|pipenv)\s+install"
    r"|bundle\s+install|gem\s+install|composer\s+(?:install|update|require)|mix\s+deps\.get"
    r"|dotnet\s+(?:restore|tool\s+(?:install|restore))|apt-get|apt\s+install|brew\s+install|curl|wget"
    r"|go\s+(?:mod\s+download|install|get)|cargo\s+install)\b",
    re.IGNORECASE,
)


def is_ci_verification_command(cmd: str) -> bool:
    """Return True only for verification/test/lint/build CI steps."""
    text = scoped_command_body(cmd.strip())
    if not text or not CI_VERIFY_RE.match(text):
        return False
    return CI_SETUP_SUBCMD_RE.search(text) is None


def _slash(path: str) -> str:
    return path if path.startswith("/") else "/" + path


def is_hidden_scan_path(rel: str) -> bool:
    """True when a directory component of the repo-relative ``rel`` starts with ``.`` (``.agents/x.py``)."""
    return any(part.startswith(".") for part in rel.split("/")[:-1])


TEST_SOURCE_SEGMENTS = TEST_DIRS | {"testdata", "fixtures", "testFixtures", "androidTest", "integrationTest"}
# Gradle/Maven source set right after ``src``: ``it``, ``test*``, ``jvmTest``, ``androidUnitTest``, ``androidTestDebug``.
_TEST_SOURCE_SET_RE = re.compile(r"it|test[A-Za-z0-9]*|[a-z][A-Za-z0-9]*Test(?:[A-Z][A-Za-z0-9]*)?")
# ``IT`` needs a lowercase/digit/underscore before it so ALL-CAPS production names (``EDIT.kt``) stay routes.
_TEST_FILE_RE = re.compile(
    r".*(?:Tests?|[a-z0-9_]IT)\.(?:java|kt)|.+\.(?:test|spec)\.(?:[cm]?js|jsx|[cm]?ts|tsx)"
    r"|.+_test\.go|test_.*\.py|.+_test\.py|.+_spec\.rb")


def is_test_source_path(rel: str) -> bool:
    """True when repo-relative ``rel`` is a test source: a test directory segment, a test source set right
    after ``src``, or a test file name."""
    *dirs, name = rel.split("/")
    if any(part in TEST_SOURCE_SEGMENTS for part in dirs):
        return True
    if any(part == "src" and _TEST_SOURCE_SET_RE.fullmatch(nxt) for part, nxt in zip(dirs, dirs[1:], strict=False)):
        return True
    return bool(_TEST_FILE_RE.fullmatch(name))


def source_routes_in(rel: str, text: str, ext: str) -> list[str]:
    """Source-text routes of ``rel``; none for test sources."""
    return [] if is_test_source_path(rel) else routes_in(text, ext)


def split_extension_stacks(stack: list[str], by_ext: list[str]) -> tuple[list[str], list[str]]:
    """``(primary, secondary)``: languages seen only through source extensions are secondary once a manifest
    declares any language; without one they stay primary (appended to ``stack``)."""
    extra = [token for token in dict.fromkeys(by_ext) if token not in stack]
    if any(token in LANGUAGE_TOKENS for token in stack):
        return list(stack), extra
    return [*stack, *extra], []


def _js_routes_in(text: str) -> list[str]:
    return [f"{verb.upper()} {path}" for verb, path in JS_ROUTE_RE.findall(text)
            if path.startswith("/") and "${" not in path]


def _go_routes_in(text: str) -> list[str]:
    routes = [pattern if " " in pattern else f"ANY {pattern}" for pattern in GO_ROUTE_RE.findall(text)]
    return routes + [f"{verb.upper()} {path}" for verb, path in GO_FRAMEWORK_ROUTE_RE.findall(text)]


def _ruby_routes_in(text: str) -> list[str]:
    """Sinatra / Rails verb routes, Rails ``resources :x`` / ``resource :x`` and ``match "..."``."""
    routes = [f"{verb.upper()} {path}" for verb, path in RUBY_ROUTE_RE.findall(text)]
    routes += [f"ANY /{name}" for name in RAILS_RESOURCES_RE.findall(text)]
    return routes + [f"ANY {_slash(path)}" for path in RAILS_MATCH_RE.findall(text)]


def _rust_routes_in(text: str) -> list[str]:
    """Rocket / Actix ``#[get("/x")]`` attributes and Axum / Actix ``.route("/x", get(...))``."""
    routes = [f"{verb.upper()} {path}" for verb, path in RUST_ATTR_ROUTE_RE.findall(text)]
    return routes + [f"{verb.upper()} {path}" for path, verb in RUST_AXUM_ROUTE_RE.findall(text)]


def _jvm_routes_in(text: str) -> list[str]:
    """Spring ``@GetMapping("/x")`` style mappings (``@RequestMapping`` is ANY) and JAX-RS ``@Path``."""
    routes = [f"{'ANY' if verb == 'Request' else verb.upper()} {_slash(path)}"
              for verb, path in SPRING_ROUTE_RE.findall(text)]
    return routes + [f"ANY {_slash(path)}" for path in JAXRS_PATH_RE.findall(text)]


def _kotlin_routes_in(text: str) -> list[str]:
    """JVM annotation routes plus bare Ktor routing DSL calls (``route`` is ANY); receiver calls
    (``.``/``?.``/``::``/``$`` before the verb, whitespace allowed) are not routes."""
    return _jvm_routes_in(text) + [f"{'ANY' if m[1] == 'route' else m[1].upper()} {m[2]}"
                                   for m in KTOR_ROUTE_RE.finditer(text)
                                   if not text[:m.start()].rstrip().endswith((".", ":", "$"))]


def _py_routes_in(text: str) -> list[str]:
    """FastAPI-style ``@app.<verb>(path)``, Flask ``@app.route(path, methods=[...])`` and Django ``path()`` /
    ``re_path()`` routes (in a module declaring ``urlpatterns``)."""
    routes = [f"{verb.upper()} {path}" for verb, path in PY_ROUTE_RE.findall(text)]
    for path, rest in PY_FLASK_RE.findall(text):
        m = METHODS_RE.search(rest)
        methods = re.findall(r"[\"']([A-Za-z]+)[\"']", m.group(1)) if m else ["GET"]
        routes.extend(f"{meth.upper()} {path}" for meth in methods)
    if "urlpatterns" in text:
        routes.extend(f"ANY {_slash(path)}" for path in DJANGO_PATH_RE.findall(text))
    return routes


_ROUTE_SCANNERS: dict[str, Callable[[str], list[str]]] = {
    ".py": _py_routes_in, ".go": _go_routes_in, ".rb": _ruby_routes_in, ".rs": _rust_routes_in,
    **{ext: _js_routes_in for ext in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")},
    ".java": _jvm_routes_in, ".kt": _kotlin_routes_in, ".kts": _kotlin_routes_in,
}


def routes_in(text: str, ext: str) -> list[str]:
    scanner = _ROUTE_SCANNERS.get(ext)
    return scanner(text) if scanner else []


def _py_cli_in(text: str) -> list[str]:
    typer = [name.replace("_", "-") for name in TYPER_RE.findall(text)]
    return [*ADD_PARSER_RE.findall(text), *CLICK_RE.findall(text), *typer]


def _cobra_cli_in(text: str) -> list[str]:
    return COBRA_USE_RE.findall(text)


def _clap_cli_in(text: str) -> list[str]:
    names = [attr or sub or old for attr, sub, old in CLAP_RE.findall(text)]
    return [name for name in names if CLI_NAME_RE.fullmatch(name)]


_CLI_SCANNERS: dict[str, Callable[[str], list[str]]] = {".py": _py_cli_in, ".go": _cobra_cli_in, ".rs": _clap_cli_in}


def cli_in(text: str, ext: str) -> list[str]:
    """argparse / Click / Typer subcommands, Cobra ``Use:`` names and clap command names."""
    scanner = _CLI_SCANNERS.get(ext)
    return scanner(text) if scanner else []


def package_bin_names(pkg: dict[str, Any]) -> list[str]:
    """CLI names a ``package.json`` ``bin`` declares (a string ``bin`` is named after the package)."""
    bin_field = pkg.get("bin")
    if isinstance(bin_field, str) and pkg.get("name"):
        return [str(pkg["name"]).split("/")[-1]]
    return [str(name) for name in bin_field] if isinstance(bin_field, dict) else []


def root_requirements(file_set: set[str]) -> list[str]:
    """Sorted root ``requirements*.txt`` files: each one is a Python manifest."""
    return sorted(f for f in file_set if "/" not in f and f.startswith("requirements") and f.endswith(".txt"))


def profile_python_manifests(root: Path, file_set: set[str], manifests: list[str], entrypoints: list[str],
                              cli_commands: dict[str, str], add_stack: Any, add_cmd: Any) -> dict[str, Any]:
    pyproject = load_toml(root / "pyproject.toml") if "pyproject.toml" in file_set else {}
    if "pyproject.toml" in file_set:
        manifests.append("pyproject.toml")
        entrypoints.append("pyproject.toml")
        add_stack("python")
        project = as_dict(pyproject.get("project"))
        for name in as_dict(project.get("scripts")):
            cli_commands.setdefault(str(name), "pyproject.toml")
        poetry = as_dict(as_dict(pyproject.get("tool")).get("poetry"))
        for name in as_dict(poetry.get("scripts")):
            cli_commands.setdefault(str(name), "pyproject.toml")
    for name in ("setup.py", "setup.cfg", *root_requirements(file_set), "Pipfile"):
        if name in file_set:
            manifests.append(name)
            add_stack("python")
    if "Pipfile.lock" in file_set:
        add_stack("python")
    add_cmd("setup", detect_python_setup_command(file_set) or "")
    return pyproject


def profile_package_json(root: Path, file_set: set[str], manifests: list[str], entrypoints: list[str],
                          cli_commands: dict[str, str], add_stack: Any, add_cmd: Any) -> dict[str, Any]:
    if "pnpm-workspace.yaml" in file_set:
        manifests.append("pnpm-workspace.yaml")
        add_stack("node")
    if "package.json" not in file_set:
        return {}
    pkg = load_json(root / "package.json")
    manifests.append("package.json")
    entrypoints.append("package.json")
    add_stack("node")
    for name in package_bin_names(pkg):
        cli_commands.setdefault(name, "package.json")
    scripts = as_dict(pkg.get("scripts"))
    manager, locked = detect_node_package_manager(file_set, pkg)
    add_cmd("setup", node_setup_command(manager, locked))
    for script, kind in (("build", "build"), ("test", "test"), ("lint", "lint"), ("start", "start"), ("dev", "start")):
        if script in scripts:
            add_cmd(kind, node_script_command(manager, script))
    if isinstance(pkg.get("main"), str):
        entrypoints.append(str(pkg["main"]))
    return pkg


def profile_cargo(root: Path, file_set: set[str], manifests: list[str], entrypoints: list[str],
                   cli_commands: dict[str, str], add_stack: Any, add_cmd: Any) -> dict[str, Any]:
    if "Cargo.toml" not in file_set:
        return {}
    manifests.append("Cargo.toml")
    entrypoints.append("Cargo.toml")
    add_stack("rust")
    cargo = load_toml(root / "Cargo.toml")
    bins = cargo.get("bin")
    bins = bins if isinstance(bins, list) else []
    for b in bins:
        if isinstance(b, dict) and b.get("name"):
            cli_commands.setdefault(str(b["name"]), "Cargo.toml")
    if not bins and "src/main.rs" in file_set and isinstance(cargo.get("package"), dict):
        name = cargo["package"].get("name")
        if name:
            cli_commands.setdefault(str(name), "Cargo.toml")
    add_cmd("build", "cargo build")
    add_cmd("test", "cargo test")
    return cargo


def profile_other_manifests(root: Path, file_set: set[str], manifests: list[str], entrypoints: list[str],
                             add_stack: Any, add_cmd: Any) -> None:
    if "go.mod" in file_set:
        manifests.append("go.mod")
        entrypoints.append("go.mod")
        add_stack("go")
        add_cmd("build", "go build ./...")
        add_cmd("test", "go test ./...")

    if "go.work" in file_set:
        manifests.append("go.work")
        entrypoints.append("go.work")
        add_stack("go")
        add_cmd("build", "go build ./...")
        add_cmd("test", "go test ./...")

    profile_optional_stack_manifests(root, file_set, manifests, add_stack, add_cmd)

    if "Makefile" in file_set:
        manifests.append("Makefile")
        entrypoints.append("Makefile")
        add_stack("make")
        add_target_commands("make", MAKE_TARGET_RE.findall(read_text(root / "Makefile")), add_cmd)

    justfile = next((name for name in JUSTFILES if name in file_set), None)
    if justfile:
        manifests.append(justfile)
        entrypoints.append(justfile)
        add_stack("just")
        add_target_commands("just", extract_justfile_targets(read_text(root / justfile)), add_cmd)

    if "plugin.yaml" in file_set:
        manifests.append("plugin.yaml")
        entrypoints.append("plugin.yaml")
        add_stack("hermes-plugin")


def add_target_commands(runner: str, targets: list[str], add_cmd: Any) -> None:
    """``make <target>`` / ``just <target>`` for the standard build / test / check / lint / run targets."""
    for target, kind in TARGET_KINDS:
        if target in targets:
            add_cmd(kind, f"{runner} {target}")


def load_stack_doc(path: Path) -> Any:
    """One pre-read `STACK_DOC_NAMES` file: parsed JSON / TOML, else bounded text."""
    if path.suffix == ".json":
        return load_json(path)
    return load_toml(path) if path.suffix == ".toml" else read_text(path, CAPABILITY_TEXT_BYTES)


def profile_optional_stack_manifests(root: Path, file_set: set[str], manifests: list[str], add_stack: Any,
                            add_cmd: Any) -> None:
    """Root JVM / .NET / Ruby / PHP / Elixir / C++ manifests: stack token and setup / build / test / lint."""
    root_names = {f for f in file_set if "/" not in f} | dir_markers(file_set, "")
    docs = {name: load_stack_doc(root / name) for name in STACK_DOC_NAMES if name in root_names}
    optional = optional_hook_stacks()
    for profile in stack_packs():
        found = matched_manifests(profile, root_names) if profile.id in optional else []
        if not found:
            continue
        manifests.extend(m for m in found if m not in manifests)
        add_stack(profile.stack_tokens[0])
        for kind, commands in stack_commands(profile.id, root_names, docs).items():
            for cmd in commands:
                add_cmd(kind, cmd)


def profile_workspace_bins(root: Path, file_set: set[str], workspaces: list[str], cli_commands: dict[str, str]) -> None:
    """CLI names declared by the ``bin`` entries of workspace / polyglot subproject ``package.json`` files."""
    for ws in workspaces:
        rel = f"{ws}/package.json"
        if rel in file_set:
            for name in package_bin_names(load_json(root / rel)):
                cli_commands.setdefault(name, rel)


def _skip_go_space(text: str, i: int) -> int | None:
    """Index of the first token at or after ``i`` past whitespace and comments; ``None`` on an unclosed ``/*``."""
    while i < len(text):
        if text[i] in GO_SPACE:
            i += 1
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = len(text) if end == -1 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end == -1:
                return None
            i = end + 2
        else:
            break
    return i


def go_declares_package_main(text: str) -> bool:
    """True when the Go file's package clause (its first token after an optional BOM, whitespace and comments)
    is ``package main``."""
    start = _skip_go_space(text, 1 if text.startswith("\ufeff") else 0)
    if start is None or not text.startswith("package", start):
        return False
    name = _skip_go_space(text, start + len("package"))
    if name is None or name == start + len("package") or not text.startswith("main", name):
        return False
    end = name + len("main")
    return end == len(text) or text[end] in GO_SPACE + "/;"


def profile_go_cmd_bins(root: Path, file_set: set[str], go_dirs: list[str], cli_commands: dict[str, str]) -> None:
    """CLI ``<name>`` for each ``cmd/<name>/`` of a Go module dir (``""`` = root) whose first non-test ``.go`` file
    (sorted) declaring ``package main`` becomes its source."""
    for go_dir in go_dirs:
        prefix = f"{go_dir}/cmd/" if go_dir else "cmd/"
        for rel in sorted(f for f in file_set if f.startswith(prefix) and not is_hidden_scan_path(f)):
            parts = rel[len(prefix):].split("/")
            if (len(parts) != 2 or not GO_CMD_DIR_RE.fullmatch(parts[0]) or parts[0] in ("testdata", *cli_commands)
                    or not parts[1].endswith(".go") or parts[1].endswith("_test.go")):
                continue
            if go_declares_package_main(read_text(root / rel, CAPABILITY_TEXT_BYTES)):
                cli_commands[parts[0]] = rel


MAX_POLYGLOT_DOCS = 100


def profile_polyglot_subdirs(root: Path, file_set: set[str], workspaces: list[str], manifests: list[str],
                             add_stack: Any, add_cmd: Any) -> list[dict[str, Any]]:
    """Split-folder subprojects (`harness_profiles.detect_subdir_polyglot`) over a bounded set of pre-read
    subdirectory `STACK_DOC_NAMES` files; their manifests, stacks and scoped commands join the profile."""
    dirs = sorted({rel.split("/", 1)[0] for rel in file_set if rel.count("/") == 1} | set(workspaces))
    rels = [f"{d}/{n}" for d in dirs for n in STACK_DOC_NAMES if f"{d}/{n}" in file_set][:MAX_POLYGLOT_DOCS]
    docs: dict[str, Any] = {rel: load_stack_doc(root / rel) for rel in rels}
    tokens = {p.id: p.stack_tokens[0] for p in stack_packs() if p.stack_tokens}
    subdirs = detect_subdir_polyglot(file_set, workspaces, docs)
    for entry in subdirs:
        manifests.extend(m for m in entry["manifests"] if m not in manifests)
        for stack_id in entry["stack_profiles"]:
            add_stack(tokens[stack_id])
        for kind, commands in entry["commands"].items():
            for cmd in commands:
                add_cmd(kind, cmd)
    return subdirs


def profile_workspaces(root: Path, file_set: set[str], pkg: dict[str, Any], cargo: dict[str, Any],
                       manifests: list[str]) -> list[str]:
    """Nested workspace package directories outside hidden directories (pure discovery over the inventory); their
    manifests join `manifests`."""
    pnpm = read_text(root / "pnpm-workspace.yaml") if "pnpm-workspace.yaml" in file_set else ""
    go_work = read_text(root / "go.work") if "go.work" in file_set else ""
    gradle = [p for name in ("settings.gradle.kts", "settings.gradle") if name in file_set
              for p in parse_gradle_settings_includes(read_text(root / name))]
    sources = [
        ("package.json", *parse_pnpm_workspace_yaml(pnpm), False),
        ("package.json", *parse_package_json_workspaces(pkg), False),
        ("Cargo.toml", *parse_cargo_workspaces(cargo), False),
        ("go.mod", parse_go_work_uses(go_work), [], True),
        ("build.gradle.kts", gradle, [], True),
        ("build.gradle", gradle, [], True),
    ]
    workspaces: set[str] = set()
    for manifest, includes, excludes, literal in sources:
        for ws in discover_workspace_packages(file_set, manifest, includes, excludes, literal=literal):
            if is_hidden_scan_path(f"{ws}/{manifest}"):
                continue
            workspaces.add(ws)
            if f"{ws}/{manifest}" not in manifests:
                manifests.append(f"{ws}/{manifest}")
    return sorted(workspaces)


MAX_CI_COMMANDS = 25
GITLAB_CI = ".gitlab-ci.yml"


def profile_ci_commands(root: Path, workflows: list[str], gitlab: bool, add_stack: Any) -> list[str]:
    """Unique GitHub Actions ``run:`` (multiline blocks included) and GitLab ``script:`` commands, bounded; adds the
    ``github-actions`` / ``gitlab-ci`` stack tokens."""
    found = [extract_workflow_run_commands(read_text(root / wf)) for wf in workflows]
    stacks = ["github-actions"] if workflows else []
    if gitlab:
        found.append(extract_gitlab_ci_commands(read_text(root / GITLAB_CI)))
        stacks.append("gitlab-ci")
    for stack in stacks:
        add_stack(stack)
    ci_commands: list[str] = []
    for cmd in (c for batch in found for c in batch):
        if cmd not in ci_commands and len(ci_commands) < MAX_CI_COMMANDS:
            ci_commands.append(cmd)
    return ci_commands


def profile_scan_sources(root: Path, files: list[str], routes: dict[str, str], cli_commands: dict[str, str],
                          add_stack: Any) -> list[str]:
    """Source files (all), plus extension stacks, routes and CLI commands from files outside hidden directories;
    source-text routes also skip test sources."""
    source_files: list[str] = []
    visible: list[str] = []
    for rel in files:
        ext = Path(rel).suffix.lower()
        if ext in SOURCE_EXTS:
            source_files.append(rel)
        if is_hidden_scan_path(rel):
            continue
        visible.append(rel)
        if ext in LANG_BY_EXT:
            add_stack(LANG_BY_EXT[ext])
        if ext not in SCAN_EXTS or ("/" in rel and rel.split("/", 1)[0] in TEST_DIRS):
            continue
        text = read_text(root / rel)
        if not text:
            continue
        for route in source_routes_in(rel, text, ext):
            routes.setdefault(route, rel)
        for cmd in cli_in(text, ext):
            cli_commands.setdefault(cmd, rel)
    for route, source in discover_file_routes(visible).items():
        routes.setdefault(route, source)
    return source_files


def profile_entrypoint_files(files: list[str], entrypoints: list[str]) -> None:
    for name in ("__main__.py", "main.py", "app.py", "manage.py", "cli.py", "server.py", "index.js", "main.go"):
        for rel in files:
            if rel == name or rel.endswith("/" + name):
                if rel.count("/") <= 2 and rel not in entrypoints and not is_hidden_scan_path(rel):
                    entrypoints.append(rel)


def profile_python_defaults(files: list[str], pyproject: dict[str, Any], add_cmd: Any) -> None:
    if any(f.startswith("tests/") for f in files):
        uses_pytest = "pytest" in json.dumps(pyproject) or any(f.endswith(("pytest.ini", "conftest.py")) for f in files)
        add_cmd("test", "python3 -m pytest -q" if uses_pytest else "python3 -m unittest discover -s tests -q")
    add_cmd("build", "python3 -W error -m compileall -q .")


MAX_CAPABILITY_TEXTS = 20
CAPABILITY_TEXT_BYTES = 64 * 1024


def _texts(root: Path, rels: list[str]) -> str:
    """Bounded concatenation of up to `MAX_CAPABILITY_TEXTS` files (`CAPABILITY_TEXT_BYTES` each)."""
    return "\n".join(read_text(root / rel, CAPABILITY_TEXT_BYTES) for rel in sorted(rels)[:MAX_CAPABILITY_TEXTS])


GRADLE_CATALOG = "gradle/libs.versions.toml"


def _whole_text(root: Path, rel: str) -> str:
    """``rel``'s text when it fits `CAPABILITY_TEXT_BYTES`; a missing, unreadable or oversized file reads empty."""
    try:
        with (root / rel).open("rb") as fh:
            data = fh.read(CAPABILITY_TEXT_BYTES + 1)
    except OSError:
        return ""
    return "" if len(data) > CAPABILITY_TEXT_BYTES else data.decode("utf-8", errors="replace")


def optional_stack_capability_manifests(root: Path, file_set: set[str]) -> dict[str, Any]:
    """Bounded optional-hook stack manifest texts (root and 1-level subprojects) for the capability probes."""
    def named(*names: str) -> list[str]:
        return [f for f in file_set if f.count("/") <= 1 and f.rsplit("/", 1)[-1] in names]

    return {
        "pom_xml": _texts(root, named("pom.xml")),
        "gradle_build": _texts(root, named("build.gradle", "build.gradle.kts")),
        "gradle_catalog": _whole_text(root, GRADLE_CATALOG) if GRADLE_CATALOG in file_set else "",
        "dotnet_proj": _texts(root, [f for f in file_set if f.count("/") <= 1 and f.endswith((".csproj", ".fsproj"))]),
        "dotnet_tools": _texts(root, [f for f in (".config/dotnet-tools.json",) if f in file_set]),
        "gemfile": _texts(root, named("Gemfile")),
        "composer_json": load_json(root / "composer.json"),
        "mix_exs": _texts(root, named("mix.exs")),
    }


def capability_manifests(root: Path, file_set: set[str], pyproject: dict[str, Any]) -> dict[str, Any]:
    """Pre-read manifests for `harness_profiles.detect_capabilities` (missing or malformed files read empty)."""
    golangci = next((n for n in GOLANGCI_CONFIGS if n in file_set), None)
    return {
        **optional_stack_capability_manifests(root, file_set),
        "pyproject": pyproject,
        "package_json": load_json(root / "package.json"),
        "cargo_toml": load_toml(root / "Cargo.toml"),
        "tsconfig": load_json(root / "tsconfig.json"),
        "go_mod": read_text(root / "go.mod") if "go.mod" in file_set else "",
        "golangci": read_text(root / golangci) if golangci else "",
        "requirements": "\n".join(read_text(root / f) for f in root_requirements(file_set)),
        "go_fuzz": sorted(f for f in file_set if f.endswith("_test.go") and "func Fuzz" in read_text(root / f)),
    }


def profile_root_manifests(root: Path, files: set[str], manifests: list[str], entrypoints: list[str],
                           cli_commands: dict[str, str], add_stack: Callable[[str], None],
                           add_cmd: Callable[[str, str], None]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Every root manifest but Python's, profiled in order; the ``(package.json, Cargo.toml)`` documents."""
    pkg = profile_package_json(root, files, manifests, entrypoints, cli_commands, add_stack, add_cmd)
    cargo = profile_cargo(root, files, manifests, entrypoints, cli_commands, add_stack, add_cmd)
    profile_other_manifests(root, files, manifests, entrypoints, add_stack, add_cmd)
    return pkg, cargo


def declared_root_commands(root: Path, files: set[str], kinds: tuple[str, ...]) -> list[tuple[str, str]]:
    """``(kind, command)`` of the test / lint / build entries the root manifests among ``files`` declare; no other
    file is opened and nothing runs."""
    found: list[tuple[str, str]] = []

    def add_cmd(kind: str, command: str) -> None:
        if kind in kinds and command and (kind, command) not in found:
            found.append((kind, command))

    def add_stack(_: str) -> None:
        return None

    profile_root_manifests(root, files, [], [], {}, add_stack, add_cmd)
    return found


# Flag registry candidates: `.factonio/` is in `SKIP_DIRS`, so its registry is read whether listed or not.
FLAG_REGISTRY_PATHS: tuple[str, ...] = (f"{HARNESS_DIR_NAME}/flags.json", "flags.json")


def flag_registry_texts(root: Path, file_set: set[str]) -> dict[str, str]:
    """UTF-8 text of each `FLAG_REGISTRY_PATHS` file (the root one only when listed) that is a regular,
    non-symlink file of at most `MAX_FLAG_REGISTRY_BYTES` below ``root``, read confined and read-only."""
    out: dict[str, str] = {}
    for rel in FLAG_REGISTRY_PATHS:
        if rel.startswith(f"{HARNESS_DIR_NAME}/") or rel in file_set:
            try:
                data = read_confined_file(root, rel, MAX_FLAG_REGISTRY_BYTES + 1)
                if len(data) <= MAX_FLAG_REGISTRY_BYTES:
                    out[rel] = data.decode("utf-8")
            except (OSError, UnicodeDecodeError):
                continue
    return out


def without_regenerable(files: list[str], regenerable_dirs: list[str]) -> list[str]:
    pruned = pruned_path_filter((), regenerable_dirs)
    return [f for f in files if not pruned(f)]


def detect_repo_profile(repo_path: str | Path, *, ignore_invalid_harness_metadata: bool = False) -> dict[str, Any]:
    """Detect stack, manifests, entrypoints, CI commands, HTTP routes and CLI commands (stdlib only), plus the
    matched `stack_profiles` and verification `capabilities` (`harness_profiles`; `shutil.which`, no
    subprocess). No reported file lies under an ``effective_regenerable_dirs`` entry. An invalid carried
    ``cache_env`` / ``regenerable_dirs`` raises ``ValueError`` unless ``ignore_invalid_harness_metadata`` drops it."""
    root = Path(repo_path).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Repository path {root} is not a directory")
    manifest = harness_stack_metadata(root, ignore_invalid=ignore_invalid_harness_metadata)
    declared = merge_stack_pack_metadata([], manifest)["regenerable_dirs"]
    files, truncated = list_repo_files(root, regenerable_dirs=declared)
    # Prune the dirs of the stacks the manifests and source extensions match before reading any source; a stack
    # only later detection matches (a nested workspace package) prunes on a rerun, so the result is a fixpoint.
    by_ext = {LANG_BY_EXT[ext] for ext in (Path(f).suffix.lower() for f in files) if ext in LANG_BY_EXT}
    files = without_regenerable(files, merge_stack_pack_metadata(detect_stack_profiles(by_ext, set(files)),
                                                                 manifest)["regenerable_dirs"])
    while True:
        profile = profile_repo_files(root, files, truncated, manifest)
        kept = without_regenerable(files, profile["effective_regenerable_dirs"])
        if kept == files:
            return profile
        files = kept


def profile_repo_files(root: Path, files: list[str], truncated: bool, manifest: dict[str, Any]) -> dict[str, Any]:
    """The `detect_repo_profile` result over the already listed and pruned ``files``."""
    file_set = set(files)

    stack: list[str] = []
    manifests: list[str] = []
    entrypoints: list[str] = []
    cli_commands: dict[str, str] = {}
    routes: dict[str, str] = {}
    commands: dict[str, list[str]] = {"setup": [], "build": [], "test": [], "lint": [], "start": []}

    def add_stack(name: str) -> None:
        if name not in stack:
            stack.append(name)

    def add_cmd(kind: str, cmd: str) -> None:
        if cmd and cmd not in commands[kind]:
            commands[kind].append(cmd)

    pyproject = profile_python_manifests(root, file_set, manifests, entrypoints, cli_commands, add_stack, add_cmd)
    pkg, cargo = profile_root_manifests(root, file_set, manifests, entrypoints, cli_commands, add_stack, add_cmd)
    workspaces = profile_workspaces(root, file_set, pkg, cargo, manifests)
    root_tested = bool(commands["test"])  # subproject `cd <dir> && ...` tests never replace root Python defaults
    polyglot = profile_polyglot_subdirs(root, file_set, workspaces, manifests, add_stack, add_cmd)
    profile_workspace_bins(root, file_set, sorted({*workspaces, *(e["dir"] for e in polyglot)}), cli_commands)
    go_work_dirs = [ws for ws in workspaces if f"{ws}/go.mod" in file_set] if "go.work" in file_set else []
    profile_go_cmd_bins(root, file_set, ([""] if "go.mod" in file_set else []) + go_work_dirs, cli_commands)

    workflows = sorted(f for f in files if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", f))
    ci_commands = profile_ci_commands(root, workflows, GITLAB_CI in file_set, add_stack)

    by_ext: list[str] = []
    source_files = profile_scan_sources(root, files, routes, cli_commands, by_ext.append)
    stack, secondary_stacks = split_extension_stacks(stack, by_ext)
    if "python" in stack and not root_tested:
        profile_python_defaults(files, pyproject, add_cmd)
    profile_entrypoint_files(files, entrypoints)
    stack_profiles = detect_stack_profiles(stack, file_set)
    effective = merge_stack_pack_metadata(stack_profiles, manifest)
    cap_manifests = capability_manifests(root, file_set, pyproject)
    capabilities = detect_capabilities(file_set, manifests=cap_manifests,
                                       stack_profiles=stack_profiles, which=facade().shutil.which,
                                       local_installs=[p for p in LOCAL_INSTALL_PATHS if path_is_file(root / p)])

    return {
        "repo_path": str(root),
        "stack": stack,
        "secondary_stacks": secondary_stacks,
        "manifests": manifests,
        "entrypoints": entrypoints,
        "workflows": workflows,
        "ci_commands": ci_commands,
        "commands": commands,
        "routes": sorted(routes),
        "route_sources": dict(sorted(routes.items())),
        "cli_commands": sorted(cli_commands),
        "cli_sources": dict(sorted(cli_commands.items())),
        "source_files": source_files,
        "files_scanned": len(files),
        "truncated": truncated,
        "stack_profiles": stack_profiles,
        "capabilities": capabilities,
        "feature_flags": detect_feature_flags(cap_manifests, stack_profiles, flag_registry_texts(root, file_set)),
        "workspaces": workspaces,
        "polyglot_subdirs": polyglot,
        "effective_cache_env": effective["cache_env"],
        "effective_regenerable_dirs": effective["regenerable_dirs"],
    }


def feature_group(rel: str, workspaces: list[str]) -> str:
    """The longest workspace package directory containing ``rel``, else its top-level directory ("" at root)."""
    for ws in workspaces:
        if rel.startswith(ws + "/"):
            return ws
    return rel.split("/", 1)[0] if "/" in rel else ""


def build_feature_map(profile: dict[str, Any]) -> list[dict[str, Any]]:
    test_cmds = list(profile["commands"]["test"])
    workspaces = sorted((str(w) for w in profile.get("workspaces") or ()), key=len, reverse=True)
    # Every discovered workspace package gets its own entry, even manifest/data-only ones without source files.
    groups: dict[str, list[str]] = {ws: [] for ws in workspaces}
    for rel in profile["source_files"]:
        groups.setdefault(feature_group(rel, workspaces), []).append(rel)
    features: list[dict[str, Any]] = []
    # Root files claim "root" first; normalized directory-slug collisions get deterministic -2, -3 suffixes.
    taken: set[str] = set()
    for top in sorted(groups):
        members = groups[top]
        if top:
            fid = unique_id(slug_id(top), taken)
            paths = [f"{top}/**"]
        else:
            fid = unique_id("root", taken)
            exts = sorted({Path(m).suffix for m in members})
            paths = [f"*{ext}" for ext in exts]
        feat_routes = [r for r, src in profile["route_sources"].items() if src in members]
        feat_cli = [c for c, src in profile["cli_sources"].items() if src in members]
        if top in TEST_DIRS:
            surface = "Tests"
        elif feat_routes:
            surface = "HTTP API"
        elif feat_cli:
            surface = "CLI"
        else:
            surface = "Module"
        scenarios = [f"{r} responds as documented" for r in feat_routes[:10]]
        scenarios += [f"`{c}` subcommand runs and exits 0 with --help" for c in feat_cli[:10]]
        features.append({
            "id": fid,
            "surface": surface,
            "paths": paths,
            "commands": test_cmds[:3],
            "scenarios": scenarios,
        })
    return features


DOCTOR_TOOL_CHECKS = {"python": "python3 --version", "node": "node --version", "rust": "cargo --version",
                      "go": "go version", "jvm": "java -version", "dotnet": "dotnet --version",
                      "ruby": "ruby --version", "php": "php --version", "elixir": "elixir --version",
                      "cpp": "cc --version"}


def phases_for(profile: dict[str, Any]) -> dict[str, list[str]]:
    cmds = profile["commands"]
    doctor = ["git --version"]
    doctor += [cmd for lang, cmd in DOCTOR_TOOL_CHECKS.items() if lang in profile["stack"]]
    drive = [*cmds["test"], *cmds["lint"]]
    drive += [
        c for c in profile["ci_commands"] if c not in drive and is_ci_verification_command(c)
    ][:10]
    return {
        "launch": [*cmds["setup"], *cmds["build"], *cmds["start"]],
        "doctor": doctor,
        "drive": drive,
        "evidence": [
            "Record every command with its exit code and the last lines of stdout/stderr.",
            "Capture HTTP status + response bodies for each probed route and screenshots for UI surfaces.",
        ],
        "cleanup": [
            "Stop any background servers or processes started during Launch/Drive.",
            "Remove temporary directories, ports, and test data created during verification.",
        ],
    }
