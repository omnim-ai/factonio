"""Repository stack / surface detection and the generated feature map and Launch-Cleanup phases."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..harness_profiles import (
    LOCAL_INSTALL_PATHS,
    detect_capabilities,
    detect_node_package_manager,
    detect_python_setup_command,
    detect_stack_profiles,
    discover_workspace_packages,
    node_script_command,
    node_setup_command,
    parse_cargo_workspaces,
    parse_go_work_uses,
    parse_package_json_workspaces,
    parse_pnpm_workspace_yaml,
)
from .runtime import facade, list_repo_files, load_json, load_toml, path_is_file, read_text
from .schema import LANG_BY_EXT, SCAN_EXTS, SOURCE_EXTS, TEST_DIRS, as_dict, slug_id, unique_id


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
RUBY_ROUTE_RE = re.compile(rf"^\s*({HTTP_VERBS})\s+[\"']([^\"']+)[\"']", re.MULTILINE)
METHODS_RE = re.compile(r"methods\s*=\s*[\[(]([^\])]*)[\])]")
ADD_PARSER_RE = re.compile(r"\.add_parser\(\s*[rbuf]?[\"']([^\"']+)[\"']")
CLICK_RE = re.compile(r"@\s*[A-Za-z_][\w.]*\.command\(\s*(?:name\s*=\s*)?[\"']([^\"']+)[\"']")
MAKE_TARGET_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)\s*:(?!=)", re.MULTILINE)
WORKFLOW_RUN_RE = re.compile(r"^[ \t]*-?[ \t]*run:[ \t]*(?![|>\s])(.+?)[ \t]*$", re.MULTILINE)
# Allowlist of CI `run:` commands suitable for black-box Drive verification.
# A positive allowlist prevents provisioning, package-manager, privileged, and
# shell-boilerplate steps from leaking into generated verification plans.
CI_VERIFY_RE = re.compile(
    r"\A(?:(?:[A-Z_][A-Z0-9_]*=\S+\s+)|(?:env(?:\s+-u\s+\S+)*\s+))*"
    r"(?:pytest\b|"
    r"python3?(?:\s+-W\s+\S+)*(?:\s+-m\s+(?:pytest|unittest|compileall|mypy|flake8|ruff|black|isort|pylint|doctest)\b|\s+(?:tools|scripts|tests)/)|"
    r"uv\s+run\b|uvx\b|ruff\b|mypy\b|pyright\b|flake8\b|pylint\b|black\b|isort\b|"
    r"npm\s+(?:test|run)\b|npx\b|pnpm\s+(?:test|run|exec)\b|yarn\s+(?:test|run)\b|bun\s+(?:test|run|x)\b|"
    r"node\s+(?:--check|--test)\b|vitest\b|jest\b|playwright\b|eslint\b|tsc\b|prettier\b|"
    r"cargo\s+(?:test|check|clippy|fmt|build)\b|go\s+(?:test|vet|build)\b|"
    r"make(?:\s+(?:test|check|lint|verify|build))?\b|just\b|ctest\b|"
    r"mvn\b|\./gradlew\b|gradle\b|dotnet\s+(?:test|build|format)\b|"
    r"bundle\s+exec\b|rspec\b|mix\s+(?:test|format|credo)\b|phpunit\b|shellcheck\b|"
    r"\./(?:scripts|tools|bin)/)",
    re.IGNORECASE,
)
CI_SETUP_SUBCMD_RE = re.compile(
    r"(?:\A|\s)(?:pip\s+install|npm\s+(?:ci|install)|uv\s+sync|(?:pnpm|yarn|bun|poetry|pipenv)\s+install)\b",
    re.IGNORECASE,
)


def is_ci_verification_command(cmd: str) -> bool:
    """Return True only for verification/test/lint/build CI steps."""
    text = cmd.strip()
    if not text or not CI_VERIFY_RE.match(text):
        return False
    return CI_SETUP_SUBCMD_RE.search(text) is None


def routes_in(text: str, ext: str) -> list[str]:
    if ext == ".py":
        return _py_routes_in(text)
    if ext in {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}:
        return [f"{verb.upper()} {path}" for verb, path in JS_ROUTE_RE.findall(text) if path.startswith("/")]
    if ext == ".go":
        return [pattern if " " in pattern else f"ANY {pattern}" for pattern in GO_ROUTE_RE.findall(text)]
    if ext == ".rb":
        return [f"{verb.upper()} {path}" for verb, path in RUBY_ROUTE_RE.findall(text)]
    return []


def _py_routes_in(text: str) -> list[str]:
    """FastAPI-style ``@app.<verb>(path)`` and Flask ``@app.route(path, methods=[...])`` routes."""
    routes = [f"{verb.upper()} {path}" for verb, path in PY_ROUTE_RE.findall(text)]
    for path, rest in PY_FLASK_RE.findall(text):
        m = METHODS_RE.search(rest)
        methods = re.findall(r"[\"']([A-Za-z]+)[\"']", m.group(1)) if m else ["GET"]
        routes.extend(f"{meth.upper()} {path}" for meth in methods)
    return routes


def cli_in(text: str, ext: str) -> list[str]:
    if ext != ".py":
        return []
    return [*ADD_PARSER_RE.findall(text), *CLICK_RE.findall(text)]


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
    for name in ("setup.py", "setup.cfg", "requirements.txt", "Pipfile"):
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
    bin_field = pkg.get("bin")
    if isinstance(bin_field, str) and pkg.get("name"):
        cli_commands.setdefault(str(pkg["name"]).split("/")[-1], "package.json")
    elif isinstance(bin_field, dict):
        for name in bin_field:
            cli_commands.setdefault(str(name), "package.json")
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

    if "Gemfile" in file_set:
        manifests.append("Gemfile")
        add_stack("ruby")

    if "Makefile" in file_set:
        manifests.append("Makefile")
        entrypoints.append("Makefile")
        add_stack("make")
        targets = set(MAKE_TARGET_RE.findall(read_text(root / "Makefile")))
        for target, kind in (("build", "build"), ("test", "test"), ("check", "test"), ("lint", "lint"), ("run", "start")):
            if target in targets:
                add_cmd(kind, f"make {target}")

    if "plugin.yaml" in file_set:
        manifests.append("plugin.yaml")
        entrypoints.append("plugin.yaml")
        add_stack("hermes-plugin")


def profile_workspaces(root: Path, file_set: set[str], pkg: dict[str, Any], cargo: dict[str, Any],
                       manifests: list[str]) -> list[str]:
    """Nested workspace package directories (pure discovery over the inventory); their manifests join `manifests`."""
    pnpm = read_text(root / "pnpm-workspace.yaml") if "pnpm-workspace.yaml" in file_set else ""
    go_work = read_text(root / "go.work") if "go.work" in file_set else ""
    sources = [
        ("package.json", *parse_pnpm_workspace_yaml(pnpm), False),
        ("package.json", *parse_package_json_workspaces(pkg), False),
        ("Cargo.toml", *parse_cargo_workspaces(cargo), False),
        ("go.mod", parse_go_work_uses(go_work), [], True),
    ]
    workspaces: set[str] = set()
    for manifest, includes, excludes, literal in sources:
        for ws in discover_workspace_packages(file_set, manifest, includes, excludes, literal=literal):
            workspaces.add(ws)
            if f"{ws}/{manifest}" not in manifests:
                manifests.append(f"{ws}/{manifest}")
    return sorted(workspaces)


def profile_ci_commands(root: Path, workflows: list[str]) -> list[str]:
    ci_commands: list[str] = []
    for wf in workflows:
        for cmd in WORKFLOW_RUN_RE.findall(read_text(root / wf)):
            cmd = cmd.strip()
            if len(cmd) >= 2 and cmd[0] == cmd[-1] and cmd[0] in "\"'":
                cmd = cmd[1:-1].strip()
            if cmd and "${{" not in cmd and cmd not in ci_commands and len(ci_commands) < 25:
                ci_commands.append(cmd)
    return ci_commands


def profile_scan_sources(root: Path, files: list[str], routes: dict[str, str], cli_commands: dict[str, str],
                          add_stack: Any) -> list[str]:
    source_files: list[str] = []
    for rel in files:
        ext = Path(rel).suffix.lower()
        if ext in SOURCE_EXTS:
            source_files.append(rel)
        if ext in LANG_BY_EXT:
            add_stack(LANG_BY_EXT[ext])
        if ext not in SCAN_EXTS or ("/" in rel and rel.split("/", 1)[0] in TEST_DIRS):
            continue
        text = read_text(root / rel)
        if not text:
            continue
        for route in routes_in(text, ext):
            routes.setdefault(route, rel)
        for cmd in cli_in(text, ext):
            cli_commands.setdefault(cmd, rel)
    return source_files


def profile_entrypoint_files(files: list[str], entrypoints: list[str]) -> None:
    for name in ("__main__.py", "main.py", "app.py", "manage.py", "cli.py", "server.py", "index.js", "main.go"):
        for rel in files:
            if rel == name or rel.endswith("/" + name):
                if rel.count("/") <= 2 and rel not in entrypoints:
                    entrypoints.append(rel)


def profile_python_defaults(files: list[str], pyproject: dict[str, Any], add_cmd: Any) -> None:
    if any(f.startswith("tests/") for f in files):
        uses_pytest = "pytest" in json.dumps(pyproject) or any(f.endswith(("pytest.ini", "conftest.py")) for f in files)
        add_cmd("test", "python3 -m pytest -q" if uses_pytest else "python3 -m unittest discover -s tests -q")
    add_cmd("build", "python3 -W error -m compileall -q .")


def capability_manifests(root: Path, file_set: set[str], pyproject: dict[str, Any]) -> dict[str, Any]:
    """Pre-read manifests for `harness_profiles.detect_capabilities` (missing or malformed files read empty)."""
    golangci = next((n for n in (".golangci.yml", ".golangci.yaml", ".golangci.toml") if n in file_set), None)
    return {
        "pyproject": pyproject,
        "package_json": load_json(root / "package.json"),
        "cargo_toml": load_toml(root / "Cargo.toml"),
        "tsconfig": load_json(root / "tsconfig.json"),
        "go_mod": read_text(root / "go.mod") if "go.mod" in file_set else "",
        "golangci": read_text(root / golangci) if golangci else "",
        "requirements": read_text(root / "requirements.txt") if "requirements.txt" in file_set else "",
        "go_fuzz": sorted(f for f in file_set if f.endswith("_test.go") and "func Fuzz" in read_text(root / f)),
    }


def detect_repo_profile(repo_path: str | Path) -> dict[str, Any]:
    """Detect stack, manifests, entrypoints, CI commands, HTTP routes and CLI commands (stdlib only), plus the
    matched `stack_profiles` and verification `capabilities` (`harness_profiles`; `shutil.which`, no
    subprocess)."""
    root = Path(repo_path).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Repository path {root} is not a directory")
    files, truncated = list_repo_files(root)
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
    pkg = profile_package_json(root, file_set, manifests, entrypoints, cli_commands, add_stack, add_cmd)
    cargo = profile_cargo(root, file_set, manifests, entrypoints, cli_commands, add_stack, add_cmd)
    profile_other_manifests(root, file_set, manifests, entrypoints, add_stack, add_cmd)
    workspaces = profile_workspaces(root, file_set, pkg, cargo, manifests)

    workflows = sorted(f for f in files if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", f))
    ci_commands = profile_ci_commands(root, workflows)
    if workflows:
        add_stack("github-actions")

    source_files = profile_scan_sources(root, files, routes, cli_commands, add_stack)
    if "python" in stack and not commands["test"]:
        profile_python_defaults(files, pyproject, add_cmd)
    profile_entrypoint_files(files, entrypoints)
    stack_profiles = detect_stack_profiles(stack, file_set)
    capabilities = detect_capabilities(file_set, manifests=capability_manifests(root, file_set, pyproject),
                                       stack_profiles=stack_profiles, which=facade().shutil.which,
                                       local_installs=[p for p in LOCAL_INSTALL_PATHS if path_is_file(root / p)])

    return {
        "repo_path": str(root),
        "stack": stack,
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
        "workspaces": workspaces,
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
                       "go": "go version"}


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
