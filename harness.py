"""Repo-local verification harness: `<repo>/.factonio/verify.md` + `.factonio/harness.json`.

Pure stdlib + the `git` CLI. Detects a repository's stack and black-box surfaces
(HTTP routes, CLI commands), bootstraps a versioned Launch / Doctor / Drive /
Evidence / Cleanup playbook, validates and shows it, runs optional repo-defined
hooks, proves a freshly generated harness (`prove`, including `formal_spec` mutation proofs), detects loosened
gates (including regenerated or tampered frozen `visual_diff` baselines), fails closed on stale `formal_spec`
hooks (`covers` / `sync_commit`), verifies `read_only` feature commands (CQS), proves red-before-green against a
base ref, classifies drift (`doc_drift` / `harness_gap` / `product_regression`), and audits drift read-only
(every git probe uses `--no-optional-locks`).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11: TOML manifests are skipped
    tomllib = None  # type: ignore[assignment]

from . import formal_verification
from .git_cli import is_git_repo, run_git, run_git_ro
from .harness_profiles import (
    ARCHITECTURE_BASELINE,
    ARCHITECTURE_CHECK,
    ARCHITECTURE_TEST,
    LOCAL_INSTALL_PATHS,
    detect_capabilities,
    detect_stack_profiles,
    python_source_paths,
    scaffold_hooks_for_profile,
)
from .validators import validate_full_sha
from .vocabulary import DEPRECATED_HOOK_KINDS, redact_holdout_text
from .vocabulary import HOOK_KINDS as HOOK_KINDS  # public re-export

HARNESS_DIR_NAME = ".factonio"
VERIFY_MD_NAME = "verify.md"
HARNESS_JSON_NAME = "harness.json"
HARNESS_SCHEMA_VERSION = 2
# Live schema v1 manifests and `invariant` hooks fail closed (decision d_878d99b03add); only committed base
# manifests read by gate-loosening comparison may still be v1.
SCHEMA_MIGRATION_HINT = (
    "migrate .factonio/harness.json to schema_version: 2 and replace every `invariant` hook with an explicit "
    "kind (`formal_spec` with covers/sync_commit/bounds/mutation_proof when it models covered files, otherwise "
    "`static_check`)"
)
REQUIRED_SECTIONS: tuple[str, ...] = ("Launch", "Doctor", "Drive", "Evidence", "Cleanup")
EXTRA_SECTIONS: tuple[str, ...] = ("Feature Map", "Hooks")
PHASE_KEYS: tuple[str, ...] = tuple(s.lower() for s in REQUIRED_SECTIONS)

MAX_FILE_BYTES = 256 * 1024
MAX_SCAN_FILES = 4000
MAX_DEPTH = 8
MAX_OUTPUT_CHARS = 4000
DEFAULT_HOOK_TIMEOUT = 120

SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", HARNESS_DIR_NAME, ".worktrees", "node_modules", ".venv", "venv", "env",
    "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache", ".tox", ".nox", "dist", "build",
    "target", "vendor", ".next", ".nuxt", "coverage", ".cache", "site-packages",
})
# Top-level test directories: their files feed the `tests` feature but never route/CLI discovery.
_TEST_DIRS = frozenset({"tests", "test", "spec", "__tests__"})
SCAN_EXTS = frozenset({".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".rb"})
SOURCE_EXTS = SCAN_EXTS | frozenset({
    ".java", ".kt", ".kts", ".swift", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".php", ".sh",
    ".vue", ".svelte", ".scala", ".ex", ".exs", ".lua", ".dart",
})
_LANG_BY_EXT = {
    ".py": "python", ".js": "node", ".mjs": "node", ".cjs": "node", ".ts": "node", ".tsx": "node",
    ".jsx": "node", ".go": "go", ".rs": "rust", ".rb": "ruby",
}

_HTTP_VERBS = "get|post|put|patch|delete|head|options"
_PY_ROUTE_RE = re.compile(
    rf"@\s*[A-Za-z_][\w.]*\.({_HTTP_VERBS})\(\s*[rbuf]?[\"']([^\"']+)[\"']", re.IGNORECASE
)
_PY_FLASK_RE = re.compile(
    r"@\s*[A-Za-z_][\w.]*\.(?:route|api_route)\(\s*[rbuf]?[\"']([^\"']+)[\"']([^)]*)\)"
)
_JS_ROUTE_RE = re.compile(
    rf"\b(?:app|router|server|api|fastify|route[r]?s?)\.({_HTTP_VERBS})\(\s*[\"'`]([^\"'`]+)[\"'`]",
    re.IGNORECASE,
)
_GO_ROUTE_RE = re.compile(r"\b(?:HandleFunc|Handle)\(\s*\"([^\"]+)\"")
_RUBY_ROUTE_RE = re.compile(rf"^\s*({_HTTP_VERBS})\s+[\"']([^\"']+)[\"']", re.MULTILINE)
_METHODS_RE = re.compile(r"methods\s*=\s*[\[(]([^\])]*)[\])]")
_ADD_PARSER_RE = re.compile(r"\.add_parser\(\s*[rbuf]?[\"']([^\"']+)[\"']")
_CLICK_RE = re.compile(r"@\s*[A-Za-z_][\w.]*\.command\(\s*(?:name\s*=\s*)?[\"']([^\"']+)[\"']")
_MAKE_TARGET_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)\s*:(?!=)", re.MULTILINE)
_WORKFLOW_RUN_RE = re.compile(r"^[ \t]*-?[ \t]*run:[ \t]*(?![|>\s])(.+?)[ \t]*$", re.MULTILINE)
# Allowlist of CI `run:` commands suitable for black-box Drive verification.
# A positive allowlist prevents provisioning, package-manager, privileged, and
# shell-boilerplate steps from leaking into generated verification plans.
_CI_VERIFY_RE = re.compile(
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
_CI_SETUP_SUBCMD_RE = re.compile(
    r"(?:\A|\s)(?:pip\s+install|npm\s+(?:ci|install)|uv\s+sync)\b",
    re.IGNORECASE,
)


def _is_ci_verification_command(cmd: str) -> bool:
    """Return True only for verification/test/lint/build CI steps."""
    text = cmd.strip()
    if not text or not _CI_VERIFY_RE.match(text):
        return False
    return _CI_SETUP_SUBCMD_RE.search(text) is None
_GITHUB_REMOTE_RE = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?\Z")
_H2_RE = re.compile(r"^##\s+(.+?)\s*#*\s*$", re.MULTILINE)
_FENCE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
_HOOK_LINE_RE = re.compile(
    r"^\s*[-*]\s+\*\*(?P<name>[^*]+)\*\*\s*\(`?(?P<kind>[a-z_]+)`?(?:\s*,\s*(?P<opt>optional|required))?\)\s*:\s*`(?P<cmd>[^`]+)`",
    re.MULTILINE,
)
_ID_RE = re.compile(r"[^a-z0-9]+")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git_ro(repo_path: Path, args: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    """Read-only git probe: never refreshes/rewrites the index or takes optional locks; never raises."""
    return run_git_ro(args, cwd=repo_path, timeout=timeout, capture_errors=True)


def _is_git_repo(repo_path: Path) -> bool:
    return is_git_repo(repo_path)


def _head_commit(repo_path: Path) -> Optional[str]:
    proc = _git_ro(repo_path, ["rev-parse", "--verify", "-q", "HEAD^{commit}"])
    sha = proc.stdout.strip()
    return sha if proc.returncode == 0 and sha else None


def _resolve_commit(repo_path: Path, ref: str) -> Optional[str]:
    proc = _git_ro(repo_path, ["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"])
    sha = proc.stdout.strip()
    return sha if proc.returncode == 0 and sha else None


def _validate_ref(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"base_ref must be a non-empty git revision; got {value!r}")
    ref = value.strip()
    if ref.startswith("-") or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in ref):
        raise ValueError(f"base_ref must not start with '-' or contain whitespace/control characters; got {value!r}")
    return ref


def _read_text(path: Path, limit: int = MAX_FILE_BYTES) -> str:
    try:
        with path.open("rb") as fh:
            data = fh.read(limit)
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def _tail(text: Optional[str], limit: int = MAX_OUTPUT_CHARS) -> str:
    text = text or ""
    return text if len(text) <= limit else "..." + text[-limit:]


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _slug_id(value: str) -> str:
    return _ID_RE.sub("-", value.lower()).strip("-") or "root"


def _unique_id(base: str, taken: set[str]) -> str:
    fid, n = base, 2
    while fid in taken:
        fid, n = f"{base}-{n}", n + 1
    taken.add(fid)
    return fid


def _is_str_list(value: Any, *, non_empty_items: bool = False) -> bool:
    return isinstance(value, list) and all(
        isinstance(v, str) and (v.strip() or not non_empty_items) for v in value
    )


def _str_list(value: Any) -> list[str]:
    """The string items of ``value`` when it is a list; ``[]`` for any other type."""
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _harness_paths(repo_path: Path) -> tuple[Path, Path, Path]:
    hdir = repo_path / HARNESS_DIR_NAME
    return hdir, hdir / VERIFY_MD_NAME, hdir / HARNESS_JSON_NAME


def _origin_full_repo(repo_path: Path) -> Optional[str]:
    proc = _git_ro(repo_path, ["remote", "get-url", "origin"])
    m = _GITHUB_REMOTE_RE.search(proc.stdout.strip()) if proc.returncode == 0 else None
    return f"{m.group(1)}/{m.group(2)}" if m else None


def _resolve_repo(repo_spec: Any) -> dict[str, Any]:
    """Resolve a registered repo (slug / owner/repo) or a local directory path."""
    spec = str(repo_spec or "").strip()
    if not spec:
        raise ValueError("repo is required (registered slug, 'owner/repo', or a local path)")
    try:
        from .config import get_repo

        entry = get_repo(spec)
    except Exception:
        entry = None
    if entry and entry.get("path"):
        path = Path(str(entry["path"])).expanduser()
        if not path.is_dir():
            raise ValueError(f"Registered repo {spec!r} has no local checkout at {path}")
        return {"path": path.resolve(), "repo": str(entry.get("repo") or spec), "slug": str(entry.get("slug") or "")}
    path = Path(spec).expanduser()
    if path.is_dir():
        path = path.resolve()
        return {"path": path, "repo": _origin_full_repo(path) or path.name, "slug": ""}
    raise ValueError(
        f"Repository {spec!r} is neither registered with Factonio nor an existing local directory."
    )


# ---------------------------------------------------------------------------
# Glob matching (`**` aware)
# ---------------------------------------------------------------------------


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    pat = pattern.strip()
    if pat.startswith("./"):
        pat = pat[2:]
    out: list[str] = []
    i = 0
    while i < len(pat):
        ch = pat[i]
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif ch == "*":
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(ch))
            i += 1
    if pat.endswith("/"):
        out.append(".*")
    return re.compile(r"\A" + "".join(out) + r"\Z")


def glob_matches(pattern: str, rel_path: str) -> bool:
    """True when a POSIX-relative path matches a feature-map glob (`*`, `?`, `**`)."""
    return bool(_glob_to_regex(pattern).fullmatch(rel_path.replace(os.sep, "/")))


def _any_match(patterns: Iterable[str], rel_path: str) -> bool:
    return any(glob_matches(p, rel_path) for p in patterns)


# ---------------------------------------------------------------------------
# Repository profile detection
# ---------------------------------------------------------------------------


def _walk_files(repo_path: Path, skip_dirs: frozenset[str] = SKIP_DIRS) -> tuple[list[str], bool]:
    """Bounded walk returning POSIX relative paths (skipping vendored/cache dirs)."""
    files: list[str] = []
    truncated = False
    root_depth = len(repo_path.parts)
    for dirpath, dirnames, filenames in os.walk(repo_path):
        depth = len(Path(dirpath).parts) - root_depth
        dirnames[:] = sorted(
            d for d in dirnames if d not in skip_dirs and not d.endswith(".egg-info") and depth < MAX_DEPTH
        )
        for name in sorted(filenames):
            rel = (Path(dirpath) / name).relative_to(repo_path).as_posix()
            files.append(rel)
            if len(files) >= MAX_SCAN_FILES:
                return files, True
    return files, truncated


def _list_repo_files(repo_path: Path, skip_dirs: frozenset[str] = SKIP_DIRS) -> tuple[list[str], bool]:
    """Tracked + untracked (non-ignored) files via read-only git, else a bounded walk."""
    if _is_git_repo(repo_path):
        proc = _git_ro(repo_path, ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], timeout=60)
        if proc.returncode == 0:
            seen: set[str] = set()
            files: list[str] = []
            for rel in proc.stdout.split("\0"):
                if not rel or rel in seen:
                    continue
                if any(part in skip_dirs for part in rel.split("/")[:-1]):
                    continue
                if not (repo_path / rel).exists():
                    continue
                seen.add(rel)
                files.append(rel)
            files.sort()
            truncated = len(files) > MAX_SCAN_FILES
            return files[:MAX_SCAN_FILES], truncated
    return _walk_files(repo_path, skip_dirs)


# Formal invariants may cover the harness's own files (e.g. `.factonio/model.cfg`), so their inventory keeps
# `.factonio/` while every other skipped directory (`.git/`, venvs, build output) stays excluded.
_INVARIANT_SKIP_DIRS = SKIP_DIRS - {HARNESS_DIR_NAME}


def _invariant_files(root: Path) -> list[str]:
    return _list_repo_files(root, _INVARIANT_SKIP_DIRS)[0]


def _load_toml(path: Path) -> dict[str, Any]:
    if tomllib is None or not path.is_file():
        return {}
    try:
        return tomllib.loads(_read_text(path))
    except Exception:
        return {}


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(_read_text(path))
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _routes_in(text: str, ext: str) -> list[str]:
    routes: list[str] = []
    if ext == ".py":
        for verb, path in _PY_ROUTE_RE.findall(text):
            routes.append(f"{verb.upper()} {path}")
        for path, rest in _PY_FLASK_RE.findall(text):
            m = _METHODS_RE.search(rest)
            methods = re.findall(r"[\"']([A-Za-z]+)[\"']", m.group(1)) if m else ["GET"]
            routes.extend(f"{meth.upper()} {path}" for meth in methods)
    elif ext in {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"}:
        for verb, path in _JS_ROUTE_RE.findall(text):
            if path.startswith("/"):
                routes.append(f"{verb.upper()} {path}")
    elif ext == ".go":
        for pattern in _GO_ROUTE_RE.findall(text):
            routes.append(pattern if " " in pattern else f"ANY {pattern}")
    elif ext == ".rb":
        for verb, path in _RUBY_ROUTE_RE.findall(text):
            routes.append(f"{verb.upper()} {path}")
    return routes


def _cli_in(text: str, ext: str) -> list[str]:
    if ext != ".py":
        return []
    return [*_ADD_PARSER_RE.findall(text), *_CLICK_RE.findall(text)]


def _profile_python_manifests(root: Path, file_set: set[str], manifests: list[str], entrypoints: list[str],
                              cli_commands: dict[str, str], add_stack: Any, add_cmd: Any) -> dict[str, Any]:
    pyproject = _load_toml(root / "pyproject.toml") if "pyproject.toml" in file_set else {}
    if "pyproject.toml" in file_set:
        manifests.append("pyproject.toml")
        entrypoints.append("pyproject.toml")
        add_stack("python")
        project = _as_dict(pyproject.get("project"))
        for name in _as_dict(project.get("scripts")):
            cli_commands.setdefault(str(name), "pyproject.toml")
        poetry = _as_dict(_as_dict(pyproject.get("tool")).get("poetry"))
        for name in _as_dict(poetry.get("scripts")):
            cli_commands.setdefault(str(name), "pyproject.toml")
        add_cmd("setup", "python3 -m pip install -e .")
    for name in ("setup.py", "setup.cfg", "requirements.txt"):
        if name in file_set:
            manifests.append(name)
            add_stack("python")
    return pyproject


def _profile_package_json(root: Path, file_set: set[str], manifests: list[str], entrypoints: list[str],
                          cli_commands: dict[str, str], add_stack: Any, add_cmd: Any) -> None:
    if "package.json" not in file_set:
        return
    pkg = _load_json(root / "package.json")
    manifests.append("package.json")
    entrypoints.append("package.json")
    add_stack("node")
    bin_field = pkg.get("bin")
    if isinstance(bin_field, str) and pkg.get("name"):
        cli_commands.setdefault(str(pkg["name"]).split("/")[-1], "package.json")
    elif isinstance(bin_field, dict):
        for name in bin_field:
            cli_commands.setdefault(str(name), "package.json")
    scripts = _as_dict(pkg.get("scripts"))
    add_cmd("setup", "npm ci" if "package-lock.json" in file_set else "npm install")
    for script, kind in (("build", "build"), ("test", "test"), ("lint", "lint"), ("start", "start"), ("dev", "start")):
        if script in scripts:
            add_cmd(kind, "npm test" if script == "test" else ("npm start" if script == "start" else f"npm run {script}"))
    if isinstance(pkg.get("main"), str):
        entrypoints.append(str(pkg["main"]))


def _profile_cargo(root: Path, file_set: set[str], manifests: list[str], entrypoints: list[str],
                   cli_commands: dict[str, str], add_stack: Any, add_cmd: Any) -> None:
    if "Cargo.toml" not in file_set:
        return
    manifests.append("Cargo.toml")
    entrypoints.append("Cargo.toml")
    add_stack("rust")
    cargo = _load_toml(root / "Cargo.toml")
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


def _profile_other_manifests(root: Path, file_set: set[str], manifests: list[str], entrypoints: list[str],
                             add_stack: Any, add_cmd: Any) -> None:
    if "go.mod" in file_set:
        manifests.append("go.mod")
        entrypoints.append("go.mod")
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
        targets = set(_MAKE_TARGET_RE.findall(_read_text(root / "Makefile")))
        for target, kind in (("build", "build"), ("test", "test"), ("check", "test"), ("lint", "lint"), ("run", "start")):
            if target in targets:
                add_cmd(kind, f"make {target}")

    if "plugin.yaml" in file_set:
        manifests.append("plugin.yaml")
        entrypoints.append("plugin.yaml")
        add_stack("hermes-plugin")


def _profile_ci_commands(root: Path, workflows: list[str]) -> list[str]:
    ci_commands: list[str] = []
    for wf in workflows:
        for cmd in _WORKFLOW_RUN_RE.findall(_read_text(root / wf)):
            cmd = cmd.strip()
            if len(cmd) >= 2 and cmd[0] == cmd[-1] and cmd[0] in "\"'":
                cmd = cmd[1:-1].strip()
            if cmd and "${{" not in cmd and cmd not in ci_commands and len(ci_commands) < 25:
                ci_commands.append(cmd)
    return ci_commands


def _profile_scan_sources(root: Path, files: list[str], routes: dict[str, str], cli_commands: dict[str, str],
                          add_stack: Any) -> list[str]:
    source_files: list[str] = []
    for rel in files:
        ext = Path(rel).suffix.lower()
        if ext in SOURCE_EXTS:
            source_files.append(rel)
        if ext in _LANG_BY_EXT:
            add_stack(_LANG_BY_EXT[ext])
        if ext not in SCAN_EXTS or ("/" in rel and rel.split("/", 1)[0] in _TEST_DIRS):
            continue
        text = _read_text(root / rel)
        if not text:
            continue
        for route in _routes_in(text, ext):
            routes.setdefault(route, rel)
        for cmd in _cli_in(text, ext):
            cli_commands.setdefault(cmd, rel)
    return source_files


def _profile_entrypoint_files(files: list[str], entrypoints: list[str]) -> None:
    for name in ("__main__.py", "main.py", "app.py", "manage.py", "cli.py", "server.py", "index.js", "main.go"):
        for rel in files:
            if rel == name or rel.endswith("/" + name):
                if rel.count("/") <= 2 and rel not in entrypoints:
                    entrypoints.append(rel)


def _profile_python_defaults(files: list[str], pyproject: dict[str, Any], add_cmd: Any) -> None:
    if any(f.startswith("tests/") for f in files):
        uses_pytest = "pytest" in json.dumps(pyproject) or any(f.endswith(("pytest.ini", "conftest.py")) for f in files)
        add_cmd("test", "python3 -m pytest -q" if uses_pytest else "python3 -m unittest discover -s tests -q")
    add_cmd("build", "python3 -W error -m compileall -q .")


def _capability_manifests(root: Path, file_set: set[str], pyproject: dict[str, Any]) -> dict[str, Any]:
    """Pre-read manifests for `harness_profiles.detect_capabilities` (missing or malformed files read empty)."""
    golangci = next((n for n in (".golangci.yml", ".golangci.yaml", ".golangci.toml") if n in file_set), None)
    return {
        "pyproject": pyproject,
        "package_json": _load_json(root / "package.json"),
        "cargo_toml": _load_toml(root / "Cargo.toml"),
        "tsconfig": _load_json(root / "tsconfig.json"),
        "go_mod": _read_text(root / "go.mod") if "go.mod" in file_set else "",
        "golangci": _read_text(root / golangci) if golangci else "",
        "requirements": _read_text(root / "requirements.txt") if "requirements.txt" in file_set else "",
        "go_fuzz": sorted(f for f in file_set if f.endswith("_test.go") and "func Fuzz" in _read_text(root / f)),
    }


def detect_repo_profile(repo_path: str | Path) -> dict[str, Any]:
    """Detect stack, manifests, entrypoints, CI commands, HTTP routes and CLI commands (stdlib only), plus the
    matched `stack_profiles` and verification `capabilities` (`harness_profiles`; `shutil.which`, no
    subprocess)."""
    root = Path(repo_path).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Repository path {root} is not a directory")
    files, truncated = _list_repo_files(root)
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

    pyproject = _profile_python_manifests(root, file_set, manifests, entrypoints, cli_commands, add_stack, add_cmd)
    _profile_package_json(root, file_set, manifests, entrypoints, cli_commands, add_stack, add_cmd)
    _profile_cargo(root, file_set, manifests, entrypoints, cli_commands, add_stack, add_cmd)
    _profile_other_manifests(root, file_set, manifests, entrypoints, add_stack, add_cmd)

    workflows = sorted(f for f in files if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", f))
    ci_commands = _profile_ci_commands(root, workflows)
    if workflows:
        add_stack("github-actions")

    source_files = _profile_scan_sources(root, files, routes, cli_commands, add_stack)
    if "python" in stack and not commands["test"]:
        _profile_python_defaults(files, pyproject, add_cmd)
    _profile_entrypoint_files(files, entrypoints)
    stack_profiles = detect_stack_profiles(stack, file_set)
    capabilities = detect_capabilities(file_set, manifests=_capability_manifests(root, file_set, pyproject),
                                       stack_profiles=stack_profiles, which=shutil.which,
                                       local_installs=[p for p in LOCAL_INSTALL_PATHS if (root / p).is_file()])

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
    }


# ---------------------------------------------------------------------------
# Hook validation
# ---------------------------------------------------------------------------


def _validate_command(command: Any, label: str) -> Any:
    if isinstance(command, str):
        if not command.strip():
            raise ValueError(f"{label} must be non-empty")
        return command.strip()
    if isinstance(command, list) and command and all(isinstance(c, str) and c for c in command):
        return list(command)
    raise ValueError(f"{label} must be a non-empty string or argv list")


def _validate_hook_command(command: Any, idx: int) -> Any:
    return _validate_command(command, f"hooks[{idx}].command")


def _deprecated_kind_error(label: str, kind: str) -> str:
    return f"{label}.kind {kind!r} is deprecated in schema v2: {SCHEMA_MIGRATION_HINT}"


def _validate_hook_kind(raw: dict[str, Any], idx: int) -> str:
    raw_kind = str(raw.get("kind") or "custom")
    kind = raw_kind.strip()
    if kind in DEPRECATED_HOOK_KINDS:
        raise ValueError(_deprecated_kind_error(f"hooks[{idx}]", kind))
    # Gate selectors compare the raw kind, so a padded kind would validate yet silently skip its gate.
    if kind not in HOOK_KINDS or raw_kind != kind:
        raise ValueError(f"hooks[{idx}].kind must be one of {', '.join(HOOK_KINDS)}; got {kind!r}")
    return kind


def validate_hooks(hooks: Any) -> list[dict[str, Any]]:
    """Validate and normalize hook declarations; raises ``ValueError`` on any invalid entry."""
    if hooks is None:
        return []
    if isinstance(hooks, str):
        try:
            hooks = json.loads(hooks)
        except ValueError as exc:
            raise ValueError(f"hooks must be a JSON list of objects: {exc}") from exc
    if not isinstance(hooks, list):
        raise ValueError("hooks must be a list of {name, kind, command, optional} objects")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, raw in enumerate(hooks):
        if not isinstance(raw, dict):
            raise ValueError(f"hooks[{idx}] must be an object")
        name = str(raw.get("name") or "").strip()
        if not name:
            raise ValueError(f"hooks[{idx}].name is required")
        if name in seen:
            raise ValueError(f"duplicate hook name {name!r}")
        kind = _validate_hook_kind(raw, idx)
        command = _validate_hook_command(raw.get("command"), idx)
        optional = raw.get("optional", False)
        if not isinstance(optional, bool):
            raise ValueError(f"hooks[{idx}].optional must be a boolean")
        hook: dict[str, Any] = {"name": name, "kind": kind, "command": command, "optional": optional}
        if raw.get("timeout") is not None:
            timeout = raw["timeout"]
            if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
                raise ValueError(f"hooks[{idx}].timeout must be a positive integer (seconds)")
            hook["timeout"] = timeout
        if raw.get("description"):
            hook["description"] = str(raw["description"])
        hook.update(_validate_hook_metadata(raw, kind, f"hooks[{idx}] ({name})"))
        seen.add(name)
        out.append(hook)
    return out


# Per-kind hook metadata: `formal_spec` hooks require all four FORMAL_SPEC_META_KEYS; `visual_diff` hooks may
# declare frozen baselines and a declarative threshold. Each key is rejected on every other kind.
FORMAL_SPEC_META_KEYS: tuple[str, ...] = ("covers", "sync_commit", "bounds", "mutation_proof")
# Optional `formal_spec` metadata: the repo-relative trace config replayed by `harness verify-trace`.
FORMAL_SPEC_OPTIONAL_META_KEYS: tuple[str, ...] = ("trace_config",)
VISUAL_META_KEYS: tuple[str, ...] = ("baseline_paths", "frozen_baseline", "max_diff")
# `code_health` hooks may declare CRAP / clone thresholds and their changed-file scope (exported as FACTONIO_*).
CODE_HEALTH_META_KEYS: tuple[str, ...] = ("max_crap", "max_clone_percent", "changed_only")
# `mutation` hooks may declare a mutant manifest, a kill-rate floor, a mutant budget and the changed-file scope.
MUTATION_META_KEYS: tuple[str, ...] = ("manifest_path", "min_kill_rate", "max_mutants", "changed_only")
HOOK_META_KEYS: tuple[str, ...] = tuple(dict.fromkeys(
    (*FORMAL_SPEC_META_KEYS, *FORMAL_SPEC_OPTIONAL_META_KEYS, *VISUAL_META_KEYS, *CODE_HEALTH_META_KEYS,
     *MUTATION_META_KEYS)))
_META_OWNERS: dict[str, tuple[str, ...]] = {
    **{k: ("formal_spec",) for k in (*FORMAL_SPEC_META_KEYS, *FORMAL_SPEC_OPTIONAL_META_KEYS)},
    **{k: ("visual_diff",) for k in VISUAL_META_KEYS},
    **{k: ("code_health",) for k in CODE_HEALTH_META_KEYS}, **{k: ("mutation",) for k in MUTATION_META_KEYS},
    "changed_only": ("code_health", "mutation"),
}
_EXPLICIT_NULL_META = frozenset({"max_diff", *FORMAL_SPEC_OPTIONAL_META_KEYS, *CODE_HEALTH_META_KEYS,
                                 *MUTATION_META_KEYS})
MUTATION_PROOF_KEYS: tuple[str, ...] = ("command", "verified_commit", "verified_at", "exit_code")


def _glob_list(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(f"{label} must be a non-empty list of non-empty glob strings; got {value!r}")
    return [v.strip() for v in value]


def _unnormalized_repo_glob(glob: str) -> bool:
    """Whether a `baseline_paths` / `covers` / `watch_paths` glob is not a normalized repo-relative POSIX path: a
    leading `/`, a backslash, or an empty, `.` or `..` component (`alias/../snapshots/home.png` names no committed
    blob, so protecting it would silently protect nothing). A single trailing `/` (directory glob) is allowed."""
    pat = glob.strip()
    if not pat or pat.startswith("/") or "\\" in pat:
        return True
    return any(part in ("", ".", "..") for part in (pat[:-1] if pat.endswith("/") else pat).split("/"))


def _repo_glob_list(value: Any, label: str) -> list[str]:
    globs = _glob_list(value, label)
    bad = [g for g in globs if _unnormalized_repo_glob(g)]
    if bad:
        raise ValueError(
            f"{label} must be normalized repo-relative paths/globs without a leading '/', "
            f"backslashes, empty, '.' or '..' segments; got {bad!r}"
        )
    return globs


def _valid_max_diff(value: Any) -> bool:
    """Whether ``value`` is a real finite non-negative int/float (never a bool, string or None)."""
    return _finite_number(value) and value >= 0


def _finite_number(value: Any) -> bool:
    """A real finite int/float (never a bool, string or None)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    # Only floats can be non-finite; `math.isfinite` on a huge JSON int raises OverflowError.
    return not (isinstance(value, float) and not math.isfinite(value))


def _valid_percent(value: Any) -> bool:
    """A real finite int/float percentage in ``[0, 100]`` (shared by validation and gate-loosening)."""
    return _finite_number(value) and 0 <= value <= 100


def _positive_int(value: Any) -> bool:
    return type(value) is int and value > 0


def _valid_positive_number(value: Any) -> bool:
    return _finite_number(value) and value > 0


def _validate_bool_meta(present: dict[str, Any], key: str, label: str) -> dict[str, Any]:
    if key not in present:
        return {}
    if not isinstance(present[key], bool):
        raise ValueError(f"{label}.{key} must be a boolean; got {present[key]!r}")
    return {key: present[key]}


def _validate_code_health_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if "max_crap" in present:
        if not _valid_positive_number(present["max_crap"]):
            raise ValueError(f"{label}.max_crap must be a finite positive number; got {present['max_crap']!r}")
        meta["max_crap"] = present["max_crap"]
    if "max_clone_percent" in present:
        value = present["max_clone_percent"]
        if not _valid_percent(value):
            raise ValueError(f"{label}.max_clone_percent must be a finite number in [0, 100]; got {value!r}")
        meta["max_clone_percent"] = value
    return {**meta, **_validate_bool_meta(present, "changed_only", label)}


_PATH_FORBIDDEN_CHARS = frozenset("\\*?[]`\x00\n\r")


def _validate_repo_file_path(value: Any, label: str) -> str:
    """A normalized repo-relative POSIX file path (never a glob): no leading/trailing `/`, backslash, empty, `.`
    or `..` segment, glob metacharacter, newline, NUL, backtick, or whitespace other than inner single spaces."""
    if not isinstance(value, str) or not value or value.startswith("/") or value.endswith("/"):
        raise ValueError(f"{label} must be a non-empty repo-relative file path; got {value!r}")
    segments = value.split("/")
    bad_char = any(ch in _PATH_FORBIDDEN_CHARS or (ch.isspace() and ch != " ") for ch in value)
    bad_segment = any(seg in ("", ".", "..") or seg != seg.strip() or "  " in seg for seg in segments)
    if bad_char or bad_segment:
        raise ValueError(
            f"{label} must be a normalized repo-relative POSIX path without backslashes, glob characters, "
            f"empty, '.' or '..' segments, newlines, NUL, backticks or stray whitespace; got {value!r}"
        )
    return value


def _validate_mutation_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if "manifest_path" in present:
        meta["manifest_path"] = _validate_repo_file_path(present["manifest_path"], f"{label}.manifest_path")
    if "min_kill_rate" in present:
        value = present["min_kill_rate"]
        if not _valid_percent(value):
            raise ValueError(f"{label}.min_kill_rate must be a finite number in [0, 100]; got {value!r}")
        meta["min_kill_rate"] = value
    if "max_mutants" in present:
        value = present["max_mutants"]
        if not _positive_int(value):
            raise ValueError(f"{label}.max_mutants must be a positive integer; got {value!r}")
        meta["max_mutants"] = value
    return {**meta, **_validate_bool_meta(present, "changed_only", label)}


def _validate_bounds(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ch in value for ch in "\n\r\x00`"):
        raise ValueError(
            f"{label} must be a non-empty single-line string without newlines, NUL or backticks; got {value!r}"
        )
    return value.strip()


def _md_json_argv(text: str) -> Optional[list[Any]]:
    """The JSON array a `verify.md` ``mutation_proof`` code span spells, else None (a shell string)."""
    if not text.strip().startswith("["):
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, list) else None


def _validate_mutation_command(command: Any, label: str) -> Any:
    """A `mutation_proof.command` must round-trip losslessly through `verify.md`: argv lists render as a JSON
    array, strings verbatim, so neither may hold a newline, NUL or backtick, and a string may not be a JSON array."""
    cmd = _validate_command(command, label)
    words = cmd if isinstance(cmd, list) else [cmd]
    if any(ch in w for w in words for ch in "\n\r\x00`"):
        raise ValueError(f"{label} must not contain newlines, NUL or backticks (verify.md code span); got {cmd!r}")
    if isinstance(cmd, str) and _md_json_argv(cmd) is not None:
        raise ValueError(f"{label} string is a JSON array, which verify.md reads as an argv list; got {cmd!r}")
    return cmd


def _validate_mutation_proof(value: Any, label: str) -> dict[str, Any]:
    """`{command, verified_commit?, verified_at?, exit_code?}`: the command must fail when the model is mutated."""
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object with a `command`; got {value!r}")
    unknown = sorted(str(k) for k in value if k not in MUTATION_PROOF_KEYS)
    if unknown:
        raise ValueError(f"{label} has unknown key(s) {unknown!r}; allowed: {', '.join(MUTATION_PROOF_KEYS)}")
    if "command" not in value:
        raise ValueError(f"{label}.command is required")
    proof: dict[str, Any] = {"command": _validate_mutation_command(value["command"], f"{label}.command")}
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


def _validate_formal_spec_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    missing = [k for k in FORMAL_SPEC_META_KEYS if k not in present]
    if missing:
        raise ValueError(f"{label}: `formal_spec` hooks require {', '.join(FORMAL_SPEC_META_KEYS)}; missing "
                         f"{', '.join(missing)}")
    meta = {
        "covers": _repo_glob_list(present["covers"], f"{label}.covers"),
        "sync_commit": validate_full_sha(present["sync_commit"], f"{label}.sync_commit"),
        "bounds": _validate_bounds(present["bounds"], f"{label}.bounds"),
        "mutation_proof": _validate_mutation_proof(present["mutation_proof"], f"{label}.mutation_proof"),
    }
    if "trace_config" in present:
        meta["trace_config"] = _validate_repo_file_path(present["trace_config"], f"{label}.trace_config")
    return meta


def _validate_visual_meta(present: dict[str, Any], label: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if "baseline_paths" in present:
        meta["baseline_paths"] = _repo_glob_list(present["baseline_paths"], f"{label}.baseline_paths")
    if "frozen_baseline" in present:
        if not isinstance(present["frozen_baseline"], bool):
            raise ValueError(f"{label}.frozen_baseline must be a boolean")
        meta["frozen_baseline"] = present["frozen_baseline"]
    elif "baseline_paths" in meta:
        meta["frozen_baseline"] = True
    if "max_diff" in present:
        if not _valid_max_diff(present["max_diff"]):
            raise ValueError(f"{label}.max_diff must be a finite non-negative number; got {present['max_diff']!r}")
        meta["max_diff"] = present["max_diff"]
    return meta


def _validate_hook_metadata(raw: dict[str, Any], kind: str, label: str) -> dict[str, Any]:
    """Normalize the kind-specific metadata of one hook; ``ValueError`` on misuse."""
    present = {k: raw[k] for k in HOOK_META_KEYS if raw.get(k) is not None or (k in _EXPLICIT_NULL_META and k in raw)}
    for key in present:
        if kind not in _META_OWNERS[key]:
            owners = " / ".join(f"`{k}`" for k in _META_OWNERS[key])
            raise ValueError(f"{label}.{key} is only allowed on {owners} hooks; got kind {kind!r}")
    if kind == "formal_spec":
        return _validate_formal_spec_meta(present, label)
    if kind == "code_health":
        return _validate_code_health_meta(present, label)
    if kind == "mutation":
        return _validate_mutation_meta(present, label)
    return _validate_visual_meta(present, label)


def _hook_metadata_md(hook: dict[str, Any]) -> str:
    """Trailing ` [covers: `a/**`; sync_commit: `abc`]` rendered after a hook's backticked command."""
    parts: list[str] = []
    for key in HOOK_META_KEYS:
        value = hook.get(key)
        if value is None:
            continue
        if key == "mutation_proof":
            command = _as_dict(value).get("command")
            parts.append(f"{key}: `{json.dumps(command) if isinstance(command, list) else command}`")
        elif isinstance(value, list):
            parts.append(f"{key}: " + ", ".join(f"`{v}`" for v in value))
        else:
            parts.append(f"{key}: `{str(value).lower() if isinstance(value, bool) else value}`")
    return f" [{'; '.join(parts)}]" if parts else ""


_HOOK_META_RE = re.compile(
    r"\b(covers|sync_commit|bounds|mutation_proof|baseline_paths|frozen_baseline|max_diff|max_crap|max_clone_percent"
    r"|changed_only|manifest_path|min_kill_rate|max_mutants|trace_config):\s*((?:`[^`\n]*`\s*,?\s*)+)"
)
_JSON_NUMBER_RE = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", re.ASCII)


_MD_LIST_KEYS = frozenset({"covers", "baseline_paths"})
_MD_BOOL_KEYS = frozenset({"frozen_baseline", "changed_only"})
_MD_NUMBER_KEYS = frozenset({"max_diff", "max_crap", "max_clone_percent", "min_kill_rate", "max_mutants"})


def _md_number(text: str) -> Any:
    """A JSON number spelled in a `verify.md` code span; any other text stays a string so validation rejects it."""
    if not _JSON_NUMBER_RE.fullmatch(text):
        return text
    try:
        return json.loads(text)
    except ValueError:  # e.g. an int past Python's int-string digit limit
        return text


def _parse_hook_metadata_md(rest: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    for key, raw in _HOOK_META_RE.findall(rest):
        values = re.findall(r"`([^`\n]*)`", raw)
        first = values[0] if values else None
        if key in _MD_LIST_KEYS:
            meta[key] = values
        elif first is None:
            meta[key] = None
        elif key in _MD_BOOL_KEYS:
            meta[key] = {"true": True, "false": False}.get(first.strip().lower(), first)
        elif key in _MD_NUMBER_KEYS:
            meta[key] = _md_number(first)
        elif key == "mutation_proof":
            meta[key] = {"command": _md_json_argv(first) or first}
        else:
            meta[key] = first
    return meta


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


def _build_feature_map(profile: dict[str, Any]) -> list[dict[str, Any]]:
    test_cmds = list(profile["commands"]["test"])
    groups: dict[str, list[str]] = {}
    for rel in profile["source_files"]:
        top = rel.split("/", 1)[0] if "/" in rel else ""
        groups.setdefault(top, []).append(rel)
    features: list[dict[str, Any]] = []
    # Root files claim "root" first; normalized directory-slug collisions get deterministic -2, -3 suffixes.
    taken: set[str] = set()
    for top in sorted(groups):
        members = groups[top]
        if top:
            fid = _unique_id(_slug_id(top), taken)
            paths = [f"{top}/**"]
        else:
            fid = _unique_id("root", taken)
            exts = sorted({Path(m).suffix for m in members})
            paths = [f"*{ext}" for ext in exts]
        feat_routes = [r for r, src in profile["route_sources"].items() if src in members]
        feat_cli = [c for c, src in profile["cli_sources"].items() if src in members]
        if top in _TEST_DIRS:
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


_DOCTOR_TOOL_CHECKS = {"python": "python3 --version", "node": "node --version", "rust": "cargo --version",
                       "go": "go version"}


def _phases_for(profile: dict[str, Any]) -> dict[str, list[str]]:
    cmds = profile["commands"]
    doctor = ["git --version"]
    doctor += [cmd for lang, cmd in _DOCTOR_TOOL_CHECKS.items() if lang in profile["stack"]]
    drive = [*cmds["test"], *cmds["lint"]]
    drive += [
        c for c in profile["ci_commands"] if c not in drive and _is_ci_verification_command(c)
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


def _fmt_cmd(command: Any) -> str:
    return " ".join(command) if isinstance(command, list) else str(command)


def render_verify_md(manifest: dict[str, Any]) -> str:
    """Render the canonical `.factonio/verify.md` playbook from a harness manifest."""
    phases = manifest.get("phases") or {}
    lines: list[str] = [
        f"# Verification Harness: {manifest.get('repo') or 'repository'}",
        "",
        "Black-box playbook for Factonio `[verify:blackbox]` cards and humans. Run every stage in order",
        "(Launch -> Doctor -> Drive -> Evidence -> Cleanup) against a fresh checkout of the change under test.",
        "This file describes how to run and observe the software; it is not implementation source.",
        "",
        f"- Schema: `{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME}` (schema_version {HARNESS_SCHEMA_VERSION})",
        f"- Detected stack: {', '.join(manifest.get('stack') or []) or 'unknown'}",
        f"- Generated at: {manifest.get('generated_at') or '-'} from `{manifest.get('base_commit') or 'working tree'}`",
        "",
    ]
    descriptions = {
        "Launch": "Install, build, and start the artifact or CLI in a clean checkout.",
        "Doctor": "Prove the environment is ready before driving it (each command must exit 0).",
        "Drive": "Exercise the black-box surfaces: commands, HTTP probes, CLI or UI interactions.",
        "Evidence": "Capture what proves each behavior.",
        "Cleanup": "Tear down everything Launch and Drive started.",
    }
    for section in REQUIRED_SECTIONS:
        key = section.lower()
        items = [str(x) for x in phases.get(key) or []]
        lines += [f"## {section}", "", descriptions[section], ""]
        if key in {"evidence", "cleanup"}:
            lines += [f"- {item}" for item in items] or ["- (none declared)"]
        elif items:
            lines += ["```bash", *items, "```"]
        else:
            lines += ["_No commands detected; document them here._"]
        lines.append("")
    surfaces = manifest.get("discovered_surfaces") or {}
    if surfaces.get("routes") or surfaces.get("cli_commands"):
        lines += ["### Discovered surfaces", ""]
        if surfaces.get("routes"):
            lines.append("- HTTP routes: " + ", ".join(f"`{r}`" for r in surfaces["routes"]))
        if surfaces.get("cli_commands"):
            lines.append("- CLI commands: " + ", ".join(f"`{c}`" for c in surfaces["cli_commands"]))
        lines.append("")
    lines += ["## Feature Map", "", "| Feature | Surface | Paths | Verify with |", "|---|---|---|---|"]
    for feat in manifest.get("feature_map") or []:
        paths = ", ".join(f"`{p}`" for p in feat.get("paths") or [])
        verify = "; ".join([*(f"`{c}`" for c in feat.get("commands") or []), *(feat.get("scenarios") or [])][:4]) or "-"
        surface = f"{feat.get('surface') or '-'}{' (read-only)' if feat.get('read_only') is True else ''}"
        lines.append(f"| `{feat.get('id')}` | {surface} | {paths} | {verify} |")
    kinds = ", ".join(f"`{k}`" for k in HOOK_KINDS)
    lines += ["", "## Hooks", "", f"Repo-defined checks ({kinds}). Required hook failures reject; optional ones are "
              "disclosed limits; a stale required `formal_spec` fails closed.", ""]
    hooks = manifest.get("hooks") or []
    for hook in hooks:
        req = "optional" if hook.get("optional") else "required"
        lines.append(
            f"- **{hook['name']}** (`{hook['kind']}`, {req}): `{_fmt_cmd(hook['command'])}`{_hook_metadata_md(hook)}"
        )
    if not hooks:
        lines.append("_No hooks declared._")
    lines.append("")
    return "\n".join(lines)


def _atomic_write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    data = content.encode("utf-8") if isinstance(content, str) else content
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _unproven() -> dict[str, Any]:
    return {"ran": False, "ok": None, "doctor": None, "hooks": None, "mutation_proofs": None,
            "sensitivity_proofs": None, "evidence_survived": None, "errors": []}


def _prove_evidence_survives() -> dict[str, Any]:
    """Write an evidence artifact, delete the scratch workdir (simulated Cleanup), and re-read the artifact."""
    root = Path(tempfile.mkdtemp(prefix="factonio-harness-proof-"))
    survived, error = False, None
    try:
        work, evidence = root / "work", root / "evidence"
        work.mkdir()
        evidence.mkdir()
        payload = {"probe": "evidence-survival", "nonce": secrets.token_hex(8), "written_at": _now_iso()}
        (work / "scratch.txt").write_text("scratch\n", encoding="utf-8")
        artifact = evidence / "proof-evidence.json"
        artifact.write_text(json.dumps(payload), encoding="utf-8")
        shutil.rmtree(work)
        if work.exists():
            error = "Cleanup left the scratch workdir behind"
        elif not artifact.is_file():
            error = "Evidence artifact did not survive workdir cleanup"
        elif json.loads(artifact.read_text(encoding="utf-8")) != payload:
            error = "Evidence artifact was altered by workdir cleanup"
        else:
            survived = True
    except (OSError, ValueError) as exc:
        error = f"Evidence survival probe failed: {exc}"
    finally:
        shutil.rmtree(root, ignore_errors=True)
    return {"ok": survived, "error": error, "temp_root_removed": not root.exists()}


def _run_harness_proof(repo_path: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """Run Doctor, every required hook, every `formal_spec` mutation_proof, every `sensitivity_probes` entry and
    the evidence-survival probe; ``ok`` only when all pass (receipts are recorded in ``manifest`` then)."""
    errors: list[str] = []
    doctor = _run_doctor(repo_path, list(manifest["phases"].get("doctor") or []))
    for r in doctor["results"]:
        if not r["ok"]:
            errors.append(f"Doctor command failed: `{_fmt_cmd(r['command'])}` (exit {r['exit_code']})")
    hooks = run_harness_hooks(repo_path, hooks=[h for h in manifest["hooks"] if not h.get("optional")])
    for name in hooks["failed_required"]:
        errors.append(f"Required hook {name!r} failed")
    mutation = _run_mutation_proofs(repo_path, manifest["hooks"])
    errors.extend(m["error"] for m in mutation if m["error"])
    probes = list(manifest.get("sensitivity_probes") or [])
    sensitivity = _run_sensitivity_probes(repo_path, probes)
    errors.extend(e for s in sensitivity for e in s["errors"])
    evidence = _prove_evidence_survives()
    if not evidence["ok"]:
        errors.append(evidence["error"] or "Evidence artifact did not survive workdir cleanup")
    if not errors:
        _record_mutation_receipts(repo_path, manifest["hooks"], mutation)
        _record_sensitivity_receipts(repo_path, probes, sensitivity)
    return {
        "ran": True,
        "ok": not errors,
        "doctor": doctor,
        "hooks": hooks,
        "mutation_proofs": mutation,
        "sensitivity_proofs": sensitivity,
        "evidence_survived": bool(evidence["ok"]),
        "errors": errors,
    }


def _mutation_proof_error(name: str, res: dict[str, Any]) -> Optional[str]:
    """Why a `mutation_proof` run proves nothing: it passed (vacuous) or could not run (timeout, 126, 127)."""
    code = res["exit_code"]
    if res["timed_out"] or code is None or code in _ENV_EXIT_CODES:
        why = "timed out" if res["timed_out"] else f"exit {code}"
        return f"formal_spec {name!r} mutation_proof could not run ({why})"
    if code == 0:
        return f"formal_spec {name!r} mutation_proof exited 0: the mutated model was not rejected (vacuous proof)"
    return None


def _run_mutation_proofs(repo_path: Path, hooks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Run every `formal_spec` hook's `mutation_proof.command`; each must exit with a real nonzero code."""
    out: list[dict[str, Any]] = []
    for hook in hooks:
        if hook.get("kind") != "formal_spec":
            continue
        command = _as_dict(hook.get("mutation_proof")).get("command")
        res = _run_command(command, repo_path, int(hook.get("timeout") or DEFAULT_HOOK_TIMEOUT))
        error = _mutation_proof_error(hook["name"], res)
        out.append({**res, "name": hook["name"], "ok": error is None, "error": error})
    return out


def _record_mutation_receipts(repo_path: Path, hooks: list[dict[str, Any]], results: list[dict[str, Any]]) -> None:
    by_name = {r["name"]: r for r in results}
    head = _head_commit(repo_path) if _is_git_repo(repo_path) else None
    for hook in hooks:
        res = by_name.get(hook.get("name"))
        if res is None:
            continue
        receipt: dict[str, Any] = {"command": hook["mutation_proof"]["command"], "verified_at": _now_iso(),
                                   "exit_code": res["exit_code"]}
        if head:
            receipt["verified_commit"] = head
        hook["mutation_proof"] = receipt


_TreeSnapshot = Optional[dict[str, tuple[Any, ...]]]


def _lstat_entry(path: Path, strict: bool) -> tuple[Any, ...]:
    """One path's exact `lstat` state (never following a symlink). ``strict`` raises on an unreadable file or
    a special file (FIFO, socket, device); otherwise those become ``("error",)`` / ``("other", ...)``."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return ("link", os.readlink(path))
    if stat.S_ISDIR(st.st_mode):
        return ("dir", stat.S_IMODE(st.st_mode))
    if stat.S_ISREG(st.st_mode):
        try:
            return ("file", path.read_bytes(), stat.S_IMODE(st.st_mode))
        except OSError:
            if strict:
                raise
            return ("error",)
    if strict:
        raise OSError(f"cannot snapshot special file {path}")
    return ("other", stat.S_IFMT(st.st_mode))


def _raise_walk_error(exc: OSError) -> None:
    raise exc


def _snapshot_tree(top: Path, *, strict: bool = True) -> _TreeSnapshot:
    """Exact `lstat` state of ``top`` itself (key ``""``) and everything under it (dirs + mode, regular-file
    bytes + mode, symlink targets; never following a symlink), or None when ``top`` does not exist.

    ``strict`` (the pre-proof snapshot) raises ``OSError`` on any unreadable directory, file, or special file:
    an incomplete snapshot would make `_restore_tree` delete the entries it could not see."""
    if not os.path.lexists(top):
        return None
    if strict and (top.is_symlink() or not top.is_dir()):
        raise OSError(f"{top} is a symlink or non-directory")
    snap: dict[str, tuple[Any, ...]] = {"": _lstat_entry(top, strict)}
    if snap[""][0] != "dir":
        return snap
    onerror = _raise_walk_error if strict else None
    for dirpath, dirnames, filenames in os.walk(top, onerror=onerror, followlinks=False):
        for name in [*dirnames, *filenames]:
            path = Path(dirpath) / name
            snap[path.relative_to(top).as_posix()] = _lstat_entry(path, strict)
    return snap


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def _make_tree_writable(top: Path) -> None:
    """``chmod u+rwx`` ``top`` and every real directory below it (symlinks are never followed or chmodded)."""
    os.chmod(top, stat.S_IMODE(os.lstat(top).st_mode) | 0o700)
    for dirpath, dirnames, _ in os.walk(top, followlinks=False):
        for name in dirnames:
            path = os.path.join(dirpath, name)
            mode = os.lstat(path).st_mode
            if stat.S_ISDIR(mode):
                os.chmod(path, stat.S_IMODE(mode) | 0o700)


def _restore_entry(path: Path, want: tuple[Any, ...], current: Optional[tuple[Any, ...]]) -> None:
    if want[0] == "dir":
        path.mkdir(exist_ok=True)
    elif want[0] == "link" and not os.path.lexists(path):
        os.symlink(want[1], path)
    elif want[0] == "file":
        if current != want:
            _atomic_write(path, want[1])
        os.chmod(path, want[2])


def _restore_tree(top: Path, snap: _TreeSnapshot) -> None:
    """Restore ``top`` byte-for-byte to `_snapshot_tree` state ``snap`` (removing it when ``snap`` is None). A
    ``top`` replaced by a symlink or file is unlinked, never followed."""
    if os.path.lexists(top) and (top.is_symlink() or not top.is_dir()):
        os.unlink(top)
    elif os.path.lexists(top):
        _make_tree_writable(top)
    if snap is None or snap[""][0] != "dir":
        if os.path.lexists(top):
            shutil.rmtree(top)
        if snap is not None:
            _restore_entry(top, snap[""], None)
        return
    current = _snapshot_tree(top, strict=False) or {}
    for rel in sorted(current, key=lambda r: r.count("/"), reverse=True):
        cur, want = current[rel], snap.get(rel)
        if rel and (want is None or cur[0] != want[0] or (cur[0] == "link" and cur != want)):
            if os.path.lexists(top / rel):
                _remove_path(top / rel)
    top.mkdir(exist_ok=True)
    for rel in sorted((r for r in snap if r), key=lambda r: r.count("/")):
        _restore_entry(top / rel, snap[rel], current.get(rel))
    for rel, want in sorted(snap.items(), key=lambda kv: kv[0].count("/") + bool(kv[0]), reverse=True):
        if want[0] == "dir":
            os.chmod(top / rel, want[1])


def _require_real_harness_paths(hdir: Path, files: tuple[Path, ...], *, dry_run: bool) -> None:
    """Refuse (unless ``dry_run``) a symlinked or non-directory `.factonio/` and symlinked or non-regular harness
    files: writes would go through the link to a target that the rollback snapshot never records."""
    if dry_run:
        return
    if os.path.lexists(hdir) and (hdir.is_symlink() or not hdir.is_dir()):
        raise ValueError(f"Refusing to initialize harness: {HARNESS_DIR_NAME} must be a real directory, "
                         "not a symlink or non-directory.")
    for path in files:
        if os.path.lexists(path) and (path.is_symlink() or not path.is_file()):
            raise ValueError(f"Refusing to initialize harness: {path.name} must be a regular file, "
                             "not a symlink or directory.")


def _refused(base: dict[str, Any], existing: list[str]) -> dict[str, Any]:
    return {
        **base,
        "ok": False,
        "written": False,
        "refused": True,
        "existing": existing,
        "proof": _unproven(),
        "error": f"Harness already exists ({', '.join(existing)}); pass force=True (--force) to overwrite.",
    }


def _prior_hooks(repo_path: Path, harness_json: Path) -> list[dict[str, Any]]:
    """The committed harness's valid hooks (``[]`` when malformed), refusing a deprecated schema v1 harness."""
    prior = _load_json(harness_json)
    # discover_harness also sees deprecated kinds in the effective verify.md hooks (md-only / hybrid harness).
    deprecated = _schema_deprecation_error(prior) or discover_harness(repo_path)["schema_error"]
    if deprecated:
        # Silently dropping v1 hooks on regeneration would remove every gate they declare.
        raise ValueError(f"Refusing to regenerate over a deprecated harness: {deprecated}; pass explicit hooks")
    try:
        return validate_hooks(prior.get("hooks"))
    except ValueError:
        return []


_ARCHITECTURE_TEMPLATE = Path(__file__).resolve().parent / "templates" / "python_architecture_invariants.py"


def _scaffold_hooks(repo_path: Path, profile: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Ratcheted hooks + planned `.factonio/` files for a fresh repository (`harness_profiles`). No repo command
    runs here: external native hooks are scaffolded ``optional`` for the repo owner to promote."""
    files = _list_repo_files(repo_path)[0]
    sources: dict[str, str] = {}
    template: Optional[str] = None
    if "python" in profile["stack_profiles"] and ARCHITECTURE_TEST not in files:
        # The template's own filesystem walk defines the scanned sources, so the baseline uses the same walk.
        walked = python_source_paths(_walk_files(repo_path)[0])
        sources = {rel: (repo_path / rel).read_text(encoding="utf-8", errors="replace") for rel in walked}
        template = _ARCHITECTURE_TEMPLATE.read_text(encoding="utf-8")
    hooks, planned = scaffold_hooks_for_profile(profile, files=files, python_sources=sources, template_text=template)
    return validate_hooks(hooks), planned


_TOOLCHAIN_PROBE_TIMEOUT = 20


def _toolchain_prober(repo_path: Path) -> tuple[Callable[[list[str]], bool], list[str]]:
    """``(runs, failed)``: ``runs(argv)`` runs a read-only toolchain version check (``cargo --version``) once per
    argv and reports exit 0; ``failed`` collects every check that did not."""
    verdicts: dict[tuple[str, ...], bool] = {}
    failed: list[str] = []

    def runs(argv: list[str]) -> bool:
        key = tuple(argv)
        if key not in verdicts:
            verdicts[key] = bool(_run_command(argv, repo_path, _TOOLCHAIN_PROBE_TIMEOUT)["ok"])
            if not verdicts[key]:
                failed.append(" ".join(argv))
        return verdicts[key]

    return runs, failed


def _runnable_doctor(phases: dict[str, Any], runs: Callable[[list[str]], bool]) -> dict[str, Any]:
    """A fresh scaffold's phases without stack toolchain checks (`_DOCTOR_TOOL_CHECKS`) that cannot run here (a
    rustup ``cargo`` shim with no default toolchain), so ``init --prove`` never fails on a missing external tool."""
    tool_checks = set(_DOCTOR_TOOL_CHECKS.values())
    doctor = [c for c in phases["doctor"] if c not in tool_checks or runs(shlex.split(c))]
    return {**phases, "doctor": doctor}


def _bootstrap_hooks(repo_path: Path, hooks: Optional[list[dict[str, Any]]], existing: list[str],
                     harness_json: Path, profile: dict[str, Any]) -> tuple[list[dict[str, Any]], bool, dict[str, str]]:
    """``(hooks, preserved_hooks, planned files)``: explicit hooks win, then the prior harness's hooks, and only a
    fresh repository (no hooks either way) is scaffolded."""
    if hooks is not None:
        return validate_hooks(hooks), False, {}
    prior = _prior_hooks(repo_path, harness_json) if existing else []
    if prior:
        return prior, True, {}
    scaffolded, planned = _scaffold_hooks(repo_path, profile)
    return scaffolded, False, planned


def _bootstrap_manifest(target: dict[str, Any], repo_path: Path, profile: dict[str, Any],
                        hook_list: list[dict[str, Any]], probes: list[dict[str, Any]]) -> dict[str, Any]:
    manifest = {
        "schema_version": HARNESS_SCHEMA_VERSION,
        "repo": target["repo"],
        "generated_at": _now_iso(),
        "base_commit": _head_commit(repo_path) if _is_git_repo(repo_path) else None,
        "stack": profile["stack"],
        "phases": _phases_for(profile),
        "feature_map": _build_feature_map(profile),
        "hooks": hook_list,
        "discovered_surfaces": {
            "routes": profile["routes"],
            "cli_commands": profile["cli_commands"],
            "entrypoints": profile["entrypoints"],
        },
    }
    return {**manifest, "sensitivity_probes": probes} if probes else manifest


def _prior_sensitivity_probes(harness_json: Path, existing: list[str]) -> list[dict[str, Any]]:
    """The committed harness's `sensitivity_probes` (kept on ``--force``); an invalid list fails closed, since
    dropping it would silently remove every probe it declares."""
    if not existing or not harness_json.is_file():
        return []
    try:
        return validate_sensitivity_probes(_load_json(harness_json).get("sensitivity_probes"))
    except ValueError as exc:
        raise ValueError(f"Refusing to regenerate over invalid sensitivity_probes: {exc}; pass explicit "
                         "sensitivity_probes") from exc


def _dry_run_proof_manifest(manifest: dict[str, Any], planned: dict[str, str], repo_path: Path,
                            scratch: Path) -> dict[str, Any]:
    """``manifest`` with the planned files materialized under ``scratch`` (never the repo): the scaffolded
    architecture hook runs the planned checker against ``repo_path`` with the planned baseline."""
    for rel, content in planned.items():
        _atomic_write(scratch / rel, content)
    planned_cmd = f"python3 {ARCHITECTURE_CHECK}"
    proof_cmd = ["python3", str(scratch / ARCHITECTURE_CHECK), "--root", str(repo_path),
                 "--baseline", str(scratch / ARCHITECTURE_BASELINE)]
    hooks = [{**h, "command": proof_cmd} if planned and h["command"] == planned_cmd else h for h in manifest["hooks"]]
    return {**manifest, "hooks": hooks}


def _bootstrap_dry_run(result: dict[str, Any], repo_path: Path, manifest: dict[str, Any],
                       planned: dict[str, str], prove: bool) -> dict[str, Any]:
    dry = {**result, "written": False, "verify_md_content": render_verify_md(manifest),
           "harness_json_content": json.dumps(manifest, indent=2) + "\n"}
    if not prove:
        return dry
    with tempfile.TemporaryDirectory(prefix="factonio-harness-dry-run-") as scratch:
        proof = _run_harness_proof(repo_path, _dry_run_proof_manifest(manifest, planned, repo_path, Path(scratch)))
    # The proof copy shares every non-substituted hook object and the `sensitivity_probes` list, so the
    # `mutation_proof` and sensitivity receipts land in ``manifest``.
    dry["proof"] = proof
    if not proof["ok"]:
        dry.update(ok=False, error="Harness proof failed: " + "; ".join(proof["errors"]))
    else:
        dry.update(verify_md_content=render_verify_md(manifest), harness_json_content=json.dumps(manifest, indent=2) + "\n")
    return dry


def _write_harness(paths: tuple[Path, Path], repo_path: Path, manifest: dict[str, Any], planned: dict[str, str],
                   prove: bool) -> Optional[dict[str, Any]]:
    """Write `harness.json`, `verify.md` and the planned files, then run the proof when ``prove``."""
    harness_json, verify_md = paths
    for rel, content in planned.items():
        _atomic_write(repo_path / rel, content)
    _atomic_write(harness_json, json.dumps(manifest, indent=2) + "\n")
    _atomic_write(verify_md, render_verify_md(manifest))
    proof = _run_harness_proof(repo_path, manifest) if prove else None
    if proof is not None and proof["ok"] and (proof["mutation_proofs"] or proof["sensitivity_proofs"]):
        # Persist the `mutation_proof` / `sensitivity_probes` receipts recorded by the proof.
        _atomic_write(harness_json, json.dumps(manifest, indent=2) + "\n")
        _atomic_write(verify_md, render_verify_md(manifest))
    return proof


def _write_harness_with_rollback(hdir: Path, paths: tuple[Path, Path], repo_path: Path, manifest: dict[str, Any],
                                 planned: dict[str, str], prove: bool) -> Optional[dict[str, Any]]:
    """`_write_harness`, restoring the whole `.factonio/` tree (planned files included) when the proof fails or
    anything raises. A `mutation_proof` may touch any file under `.factonio/`, so refuse before any write or
    proof when that tree cannot be snapshotted completely."""
    try:
        snapshot = _snapshot_tree(hdir) if prove else None
    except OSError as exc:
        raise ValueError(f"Refusing to prove: cannot snapshot {hdir} for rollback ({exc})") from exc
    try:
        proof = _write_harness(paths, repo_path, manifest, planned, prove)
    except BaseException:
        if prove:
            _restore_tree(hdir, snapshot)
        raise
    if proof is not None and not proof["ok"]:
        _restore_tree(hdir, snapshot)
    return proof


def _proof_failed_result(result: dict[str, Any], target: dict[str, Any], manifest: dict[str, Any],
                         proof: dict[str, Any], trail: dict[str, Any]) -> dict[str, Any]:
    from .trail import record_transition

    row = record_transition(
        "bootstrap_verify",
        tenant=trail["tenant"] or "",
        repo_slug=target["slug"] or target["repo"],
        phase="harness",
        card_id=trail["card_id"] or "",
        why=f"Harness proof failed; restored prior {HARNESS_DIR_NAME}/ state",
        evidence={
            "repo_path": str(target["path"]),
            "proof": {
                "errors": proof["errors"],
                "doctor_ok": proof["doctor"]["ok"],
                "failed_required_hooks": proof["hooks"]["failed_required"],
                "failed_mutation_proofs": [m["name"] for m in proof["mutation_proofs"] if not m["ok"]],
                "failed_sensitivity_probes": [s["name"] for s in proof["sensitivity_proofs"] if not s["ok"]],
                "evidence_survived": proof["evidence_survived"],
            },
            "base_commit": manifest["base_commit"],
            "force": trail["force"],
        },
        result="proof_failed",
    )
    return {
        **result,
        "ok": False,
        "written": False,
        "overwritten": False,
        "rolled_back": True,
        "error": "Harness proof failed: " + "; ".join(proof["errors"]),
        "trail_decision_id": (row or {}).get("id"),
    }


def _written_result(result: dict[str, Any], target: dict[str, Any], manifest: dict[str, Any],
                    proof: Optional[dict[str, Any]], trail: dict[str, Any]) -> dict[str, Any]:
    from .trail import record_transition

    existing = result["existing"]
    evidence: dict[str, Any] = {
        "repo_path": str(target["path"]),
        "files": [result["verify_md"], result["harness_json"]],
        "scaffolded_files": result["scaffolded_files"],
        "base_commit": manifest["base_commit"],
        "stack": manifest["stack"],
        "features": len(manifest["feature_map"]),
        "hooks": [h["name"] for h in manifest["hooks"]],
        "routes": len(result["profile"]["routes"]),
        "cli_commands": len(result["profile"]["cli_commands"]),
        "force": trail["force"],
    }
    if proof is not None:
        evidence["proof"] = {"ok": True, "doctor": proof["doctor"]["ran"], "hooks": proof["hooks"]["ran"],
                             "mutation_proofs": len(proof["mutation_proofs"]),
                             "sensitivity_proofs": len(proof["sensitivity_proofs"]), "evidence_survived": True}
    row = record_transition(
        "bootstrap_verify",
        tenant=trail["tenant"] or "",
        repo_slug=target["slug"] or target["repo"],
        phase="harness",
        card_id=trail["card_id"] or "",
        why=f"Bootstrapped {HARNESS_DIR_NAME}/ verification harness"
        + (" (forced overwrite)" if existing else "")
        + (" and proved it" if proof is not None else ""),
        evidence=evidence,
        result="overwritten" if existing else "written",
    )
    return {**result, "written": True, "trail_decision_id": (row or {}).get("id")}


def bootstrap_verify_harness(
    repo_spec: str,
    *,
    force: bool = False,
    hooks: Optional[list[dict[str, Any]]] = None,
    dry_run: bool = False,
    tenant: Optional[str] = None,
    card_id: Optional[str] = None,
    prove: bool = False,
    sensitivity_probes: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Generate `.factonio/verify.md` + `.factonio/harness.json` (refuses overwrite unless ``force``).

    Explicit ``hooks`` and the prior harness's hooks are kept; a fresh repository (no hooks either way) gets
    ratcheted schema-v2 hooks from `harness_profiles` plus any planned `.factonio/` files (a Python repo without
    `tests/test_architecture_invariants.py` gets `architecture_check.py` + `architecture_baseline.json`). With
    ``prove`` the generated harness must pass Doctor, every required hook, and an evidence-survival probe
    (optional hooks are not run); otherwise it fails closed and restores the prior `.factonio/` state. External
    native hooks (`npm test`, `depcruise`, `go vet`, `cargo check`, ...) are always scaffolded ``optional``, so
    a fresh init never runs them. ``dry_run`` writes nothing to the repo: with ``prove`` the planned files are
    staged in a temporary directory and the proof runs read-only against the checkout. Explicit
    ``sensitivity_probes`` (else the prior harness's) are proven too and get receipts on success.
    """
    target = _resolve_repo(repo_spec)
    repo_path: Path = target["path"]
    hdir, verify_md, harness_json = _harness_paths(repo_path)
    validate_hooks(hooks)
    validate_sensitivity_probes(sensitivity_probes)
    _require_real_harness_paths(hdir, (harness_json, verify_md), dry_run=dry_run)
    existing = [str(p) for p in (verify_md, harness_json) if p.exists()]
    base = {
        "repo": target["repo"],
        "repo_path": str(repo_path),
        "harness_dir": str(hdir),
        "verify_md": str(verify_md),
        "harness_json": str(harness_json),
        "dry_run": bool(dry_run),
    }
    if existing and not force and not dry_run:
        return _refused(base, existing)

    profile = detect_repo_profile(repo_path)
    runs, unrunnable = _toolchain_prober(repo_path)
    hook_list, preserved_hooks, planned = _bootstrap_hooks(repo_path, hooks, existing, harness_json, profile)
    planned_paths = tuple(repo_path / rel for rel in sorted(planned))
    _require_real_harness_paths(hdir, (harness_json, verify_md, *planned_paths), dry_run=dry_run)
    clobbered = [str(p) for p in planned_paths if os.path.lexists(p)]
    if clobbered and not force and not dry_run:
        return _refused(base, clobbered)
    probes = (validate_sensitivity_probes(sensitivity_probes) if sensitivity_probes is not None
              else _prior_sensitivity_probes(harness_json, existing))
    manifest = _bootstrap_manifest(target, repo_path, profile, hook_list, probes)
    if hooks is None and not preserved_hooks:
        manifest["phases"] = _runnable_doctor(manifest["phases"], runs)
    result = {
        **base,
        "ok": True,
        "refused": False,
        "existing": existing,
        "would_overwrite": bool(existing),
        "overwritten": bool(existing) and not dry_run,
        "preserved_hooks": preserved_hooks,
        "scaffolded_files": sorted(planned),
        "unrunnable_toolchains": sorted(unrunnable),
        "manifest": manifest,
        "profile": {k: v for k, v in profile.items() if k != "source_files"},
        "proof": _unproven(),
    }
    if dry_run:
        return _bootstrap_dry_run(result, repo_path, manifest, planned, prove)

    proof = _write_harness_with_rollback(hdir, (harness_json, verify_md), repo_path, manifest, planned, prove)
    trail = {"tenant": tenant, "card_id": card_id, "force": bool(force)}
    if proof is not None:
        result["proof"] = proof
    if proof is not None and not proof["ok"]:
        return _proof_failed_result(result, target, manifest, proof, trail)
    return _written_result(result, target, manifest, proof, trail)


# ---------------------------------------------------------------------------
# Discovery / parsing
# ---------------------------------------------------------------------------


def split_sections(md_text: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    matches = list(_H2_RE.finditer(md_text))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(md_text)
        sections.setdefault(m.group(1).strip(), md_text[m.end():end])
    return sections


def _section_commands(body: str) -> list[str]:
    cmds: list[str] = []
    for block in _FENCE_RE.findall(body):
        for line in block.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                cmds.append(line)
    return cmds


def _parse_md_hooks(body: str) -> list[dict[str, Any]]:
    hooks: list[dict[str, Any]] = []
    for m in _HOOK_LINE_RE.finditer(body):
        eol = body.find("\n", m.end())
        hooks.append({
            "name": m.group("name").strip(),
            "kind": m.group("kind"),
            "command": m.group("cmd").strip(),
            "optional": m.group("opt") == "optional",
            **_parse_hook_metadata_md(body[m.end(): eol if eol >= 0 else len(body)]),
        })
    return hooks


def effective_hooks_and_phases(
    manifest: Optional[dict[str, Any]], md_sections: Optional[dict[str, str]]
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Per-field fallback shared by discovery and the gate-loosening baseline: each of `hooks` / `phases`
    comes from harness.json when that key is set there, else from verify.md (``md_sections`` None = absent).
    Malformed manifest fields are reported by check_harness; only well-typed values are exposed here."""
    hooks: list[dict[str, Any]] = []
    if manifest is not None and manifest.get("hooks") is not None:
        raw_hooks = manifest["hooks"]
        hooks = [h for h in raw_hooks if isinstance(h, dict)] if isinstance(raw_hooks, list) else []
    elif md_sections is not None and "Hooks" in md_sections:
        hooks = _parse_md_hooks(md_sections["Hooks"])
    phases: dict[str, list[str]] = {}
    if manifest is not None and isinstance(manifest.get("phases"), dict):
        raw_phases = manifest["phases"]
        phases = {k: list(raw_phases[k]) if _is_str_list(raw_phases.get(k)) else [] for k in PHASE_KEYS}
    elif manifest is not None and manifest.get("phases") is not None:
        phases = {k: [] for k in PHASE_KEYS}
    elif md_sections is not None:
        phases = {s.lower(): _section_commands(md_sections.get(s, "")) for s in REQUIRED_SECTIONS}
    return hooks, phases


def discover_harness(repo_path: str | Path) -> dict[str, Any]:
    """Read-only discovery of `<repo>/.factonio/` (full harness or a hand-authored `verify.md` only)."""
    root = Path(repo_path).expanduser()
    hdir, verify_md, harness_json = _harness_paths(root)
    has_md = verify_md.is_file()
    has_json = harness_json.is_file()
    md_text = _read_text(verify_md) if has_md else ""
    sections_map = split_sections(md_text) if has_md else {}
    sections = list(sections_map)
    manifest: Optional[dict[str, Any]] = None
    manifest_error: Optional[str] = None
    if has_json:
        try:
            loaded = json.loads(_read_text(harness_json))
            if isinstance(loaded, dict):
                manifest = loaded
            else:
                manifest_error = "harness.json must contain a JSON object"
        except ValueError as exc:
            manifest_error = f"harness.json is not valid JSON: {exc}"
    hooks, phases = effective_hooks_and_phases(manifest, sections_map if has_md else None)
    return {
        "present": has_md,
        "schema_error": _schema_deprecation_error(manifest, hooks),
        "mode": "full" if (has_md and has_json) else ("verify_md_only" if has_md else ("json_only" if has_json else "absent")),
        "harness_dir": str(hdir),
        "verify_md": str(verify_md) if has_md else None,
        "harness_json": str(harness_json) if has_json else None,
        "sections": sections,
        "missing_sections": [s for s in REQUIRED_SECTIONS if s not in sections_map] if has_md else list(REQUIRED_SECTIONS),
        "manifest": manifest,
        "manifest_error": manifest_error,
        "phases": phases,
        "hooks": hooks,
        "sensitivity_probes": _discovered_probes(manifest),
    }


def _discovered_probes(manifest: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """The manifest's valid `sensitivity_probes` (``[]`` when absent or invalid: `check` reports the error)."""
    try:
        return validate_sensitivity_probes((manifest or {}).get("sensitivity_probes"))
    except ValueError:
        return []


def summarize_harness_readonly(repo_path: Optional[str | Path]) -> dict[str, Any]:
    """Dashboard-safe `.factonio/` summary from direct file reads only.

    Runs no subprocess, git command, Doctor check or hook. A missing or non-directory path reads as
    absent; malformed `harness.json` (invalid JSON, non-object, a schema_version other than 2, non-list
    or non-object hooks) or a deprecated/unknown hook kind sets ``has_manifest_error`` instead of raising.
    """
    summary: dict[str, Any] = {
        "present": False,
        "mode": "absent",
        "required_hooks": 0,
        "optional_hooks": 0,
        "invariant_hooks": 0,
        "formal_spec_hooks": 0,
        "visual_diff_hooks": 0,
        "frozen_visual_hooks": 0,
        "has_manifest_error": False,
    }
    if not repo_path or not str(repo_path).strip():
        return summary
    try:
        root = Path(repo_path).expanduser()
        if not root.is_dir():
            return summary
        info = discover_harness(root)
    except (OSError, ValueError):
        return {**summary, "has_manifest_error": True}
    manifest = info.get("manifest")
    # An omitted "hooks" key is valid; an explicit null (or any non-list) is a schema error.
    raw_hooks = manifest.get("hooks", []) if isinstance(manifest, dict) else []
    error = bool(info.get("manifest_error")) or (
        isinstance(manifest, dict)
        and (
            type(manifest.get("schema_version")) is not int
            or manifest.get("schema_version") != HARNESS_SCHEMA_VERSION
            or not isinstance(raw_hooks, list)
            or not all(isinstance(h, dict) for h in raw_hooks)
        )
    )
    hooks = [h for h in info.get("hooks") or [] if isinstance(h, dict)]
    error = error or any("kind" in h and h["kind"] not in HOOK_KINDS for h in hooks)
    formal = sum(1 for h in hooks if h.get("kind") == "formal_spec")
    visual = [h for h in hooks if h.get("kind") == "visual_diff"]
    summary.update({
        "present": bool(info.get("present")),
        "mode": str(info.get("mode") or "absent"),
        "required_hooks": sum(1 for h in hooks if h.get("optional") is not True),
        "optional_hooks": sum(1 for h in hooks if h.get("optional") is True),
        # `invariant_hooks` is the Desktop UI's field for formal-model hooks: in schema v2 it counts `formal_spec`.
        "invariant_hooks": formal,
        "formal_spec_hooks": formal,
        "visual_diff_hooks": len(visual),
        "frozen_visual_hooks": sum(
            1 for h in visual if _is_str_list(h.get("baseline_paths"), non_empty_items=True) and h["baseline_paths"] and h.get("frozen_baseline") is not False
        ),
        "has_manifest_error": bool(error),
    })
    return summary


def show_harness(repo_spec: str) -> dict[str, Any]:
    """Return discovered harness metadata, parsed `harness.json`, and `verify.md` content."""
    target = _resolve_repo(repo_spec)
    info = discover_harness(target["path"])
    content = _read_text(Path(info["verify_md"])) if info["verify_md"] else None
    return {
        "ok": bool(info["present"]),
        "repo": target["repo"],
        "repo_path": str(target["path"]),
        **info,
        "verify_md_content": content,
        **({} if info["present"] else {"error": f"No {HARNESS_DIR_NAME}/{VERIFY_MD_NAME} found; run `hermes factonio harness init`."}),
    }


# ---------------------------------------------------------------------------
# Command and hook execution
# ---------------------------------------------------------------------------


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """SIGKILL the command's whole process group (POSIX) so shell descendants cannot outlive a timeout."""
    if os.name != "posix":
        proc.kill()
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        proc.poll()  # reap the leader so its zombie does not keep the group alive
        try:
            os.killpg(proc.pid, 0)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.02)


def _run_command(command: Any, cwd: Path, timeout: int, env: Optional[dict[str, str]] = None) -> dict[str, Any]:
    started = time.monotonic()
    shell = isinstance(command, str)
    # A dedicated session/process group lets a timeout kill every descendant, not just `/bin/sh`.
    isolation: dict[str, Any] = (
        {"start_new_session": True} if os.name == "posix"
        else {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    )
    code: Optional[int] = None
    # Raw bytes: CQS digests must see CRLF vs LF and invalid UTF-8; only the tails are decoded.
    out, err, timed_out = b"", b"", False
    try:
        proc = subprocess.Popen(
            command, cwd=str(cwd), shell=shell, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=env, **isolation,
        )
    except OSError as exc:
        code, err = 127, str(exc).encode("utf-8", "replace")
    else:
        try:
            try:
                out, err = proc.communicate(timeout=timeout)
                code = proc.returncode
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_process_tree(proc)
                try:
                    out, err = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:  # a descendant escaped the group and holds the pipes
                    out, err = b"", b""
                err = ((err or b"") + f"\nTimed out after {timeout}s".encode()).strip()
        finally:
            if proc.poll() is None:
                _kill_process_tree(proc)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
            proc.wait()
    return {
        "command": command,
        "exit_code": code,
        "ok": code == 0 and not timed_out,
        "timed_out": timed_out,
        "duration_s": round(time.monotonic() - started, 3),
        "stdout": _tail((out or b"").decode("utf-8", errors="replace")),
        "stderr": _tail((err or b"").decode("utf-8", errors="replace")),
        "stdout_sha256": hashlib.sha256(out or b"").hexdigest(),
        "stderr_sha256": hashlib.sha256(err or b"").hexdigest(),
    }


_HOOK_ENV_VARS: dict[str, tuple[tuple[str, str], ...]] = {
    "formal_spec": (("trace_config", "FACTONIO_FORMAL_TRACE_CONFIG"),),
    "code_health": (("max_crap", "FACTONIO_MAX_CRAP"), ("max_clone_percent", "FACTONIO_MAX_CLONE_PERCENT")),
    "mutation": (("manifest_path", "FACTONIO_MUTATION_MANIFEST"), ("min_kill_rate", "FACTONIO_MIN_KILL_RATE"),
                 ("max_mutants", "FACTONIO_MAX_MUTANTS")),
}


def _hook_env(hook: dict[str, Any], base_ref: Optional[str]) -> Optional[dict[str, str]]:
    """The hook's environment: declared thresholds reach the committed command as `FACTONIO_*` variables."""
    extra: dict[str, str] = {}
    if "max_diff" in hook:
        extra["FACTONIO_MAX_DIFF"] = repr(hook["max_diff"])
    if base_ref is not None:
        extra["FACTONIO_BASE_REF"] = base_ref
    for key, var in _HOOK_ENV_VARS.get(hook["kind"], ()):
        if key in hook:
            extra[var] = hook[key] if isinstance(hook[key], str) else repr(hook[key])
    if hook["kind"] in ("code_health", "mutation"):
        extra["FACTONIO_CHANGED_ONLY"] = "1" if hook.get("changed_only", True) else "0"
    return {**os.environ, **extra} if extra else None


def _selected_hooks(root: Path, hooks: Optional[list[dict[str, Any]]],
                    kinds: Optional[list[str]]) -> list[dict[str, Any]]:
    """Validated hooks to run (the discovered harness's when ``hooks`` is None), filtered to ``kinds``."""
    bad = [k for k in kinds or [] if k not in HOOK_KINDS]
    if bad:
        raise ValueError(f"Unknown hook kind(s): {', '.join(bad)}. Allowed: {', '.join(HOOK_KINDS)}")
    if hooks is None:
        info = discover_harness(root)
        if info["schema_error"]:
            raise ValueError(info["schema_error"])
        hooks = info["hooks"]
    hook_list = validate_hooks(hooks)
    return hook_list if kinds is None else [h for h in hook_list if h["kind"] in kinds]


def run_harness_hooks(
    repo_path: str | Path,
    *,
    hooks: Optional[list[dict[str, Any]]] = None,
    kinds: Optional[list[str]] = None,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
    base_ref: Optional[str] = None,
) -> dict[str, Any]:
    """Run target-repo hooks in ``repo_path``; ``ok`` is False only when a required hook fails. ``base_ref``
    reaches every hook as `FACTONIO_BASE_REF` so changed-file hooks diff against the PR base."""
    root = Path(repo_path).expanduser()
    base_ref = _validate_ref(base_ref) if base_ref is not None else None
    hook_list = _selected_hooks(root, hooks, kinds)
    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    failed_required: list[str] = []
    for hook in hook_list:
        res = _run_command(hook["command"], root, int(hook.get("timeout") or timeout), _hook_env(hook, base_ref))
        entry = {"name": hook["name"], "kind": hook["kind"], "optional": hook["optional"], **res}
        results.append(entry)
        if not res["ok"]:
            why = "timed out" if res["timed_out"] else f"exit {res['exit_code']}"
            if hook["optional"]:
                warnings.append(f"Optional hook {hook['name']!r} ({hook['kind']}) failed: {why}")
            else:
                failed_required.append(hook["name"])
    return {
        "ok": not failed_required,
        "ran": len(results),
        "passed": sum(1 for r in results if r["ok"]),
        "failed_required": failed_required,
        "warnings": warnings,
        "results": results,
    }


def _run_doctor(root: Path, commands: list[str], timeout: int = DEFAULT_HOOK_TIMEOUT) -> dict[str, Any]:
    results = [_run_command(cmd, root, timeout) for cmd in commands]
    return {"ok": all(r["ok"] for r in results), "ran": len(results), "results": results}


# ---------------------------------------------------------------------------
# Built-in CQS (Command-Query Separation) verifier for `read_only: true` features
# ---------------------------------------------------------------------------


def _str_feature_map(manifest: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    fmap = (manifest or {}).get("feature_map")
    return [f for f in fmap if isinstance(f, dict)] if isinstance(fmap, list) else []


def _path_fingerprint(path: Path) -> tuple[Any, ...]:
    """`lstat`-based identity of one path (never following a symlink): regular files and directories include their
    permission bits (a `chmod` is a mutation); regular files also include a SHA-256."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return ("missing",)
    except OSError as exc:
        return ("error", exc.errno)
    if stat.S_ISLNK(st.st_mode):
        return ("link", os.readlink(path))
    if stat.S_ISDIR(st.st_mode):
        return ("dir", stat.S_IMODE(st.st_mode))
    if not stat.S_ISREG(st.st_mode):
        return ("other", stat.S_IFMT(st.st_mode))
    digest = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
    except OSError as exc:
        return ("error", exc.errno)
    return ("reg", stat.S_IMODE(st.st_mode), st.st_size, st.st_mtime_ns, digest.hexdigest())


def _watched_files(root: Path, globs: list[str]) -> tuple[set[str], bool]:
    """Live paths matching ``watch_paths`` (one `os.walk(followlinks=False)` pruned to reachable directories);
    the flag is True past `_MAX_LIVE_SCAN` entries or when any reachable directory cannot be listed (fail closed)."""
    found: set[str] = set()
    if not globs:
        return found, False
    seen = 0
    walk_errors: list[OSError] = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=walk_errors.append, followlinks=False):
        sub = os.path.relpath(dirpath, root).replace(os.sep, "/")
        prefix = "" if sub == "." else f"{sub}/"
        seen += len(dirnames) + len(filenames)
        if seen > _MAX_LIVE_SCAN:
            return found, True
        found.update(prefix + n for n in [*dirnames, *filenames] if _any_match(globs, prefix + n))
        dirnames[:] = [d for d in dirnames if d != ".git" and not os.path.islink(os.path.join(dirpath, d))
                       and _could_prefix_match(globs, prefix + d)]
    return found, bool(walk_errors)


def _cqs_repo_files(root: Path, is_git: bool) -> tuple[list[str], bool]:
    """Every tracked + untracked non-ignored path (no `SKIP_DIRS` pruning, dangling symlinks kept); the flag is
    True when the inventory is unreadable or exceeds `MAX_SCAN_FILES` (fail closed)."""
    if is_git:
        proc = _git_ro(root, ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], timeout=60)
        if proc.returncode != 0:
            return [], True
        files = sorted({rel for rel in proc.stdout.split("\0") if rel})
        return files[:MAX_SCAN_FILES], len(files) > MAX_SCAN_FILES
    found: list[str] = []
    walk_errors: list[OSError] = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=walk_errors.append, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        sub = os.path.relpath(dirpath, root).replace(os.sep, "/")
        prefix = "" if sub == "." else f"{sub}/"
        found.extend(prefix + n for n in [*dirnames, *filenames])
        if len(found) > MAX_SCAN_FILES:
            return sorted(found)[:MAX_SCAN_FILES], True
    return sorted(found), bool(walk_errors)


def _snapshot_cqs_state(root: Path, watch_paths: list[str], is_git: bool) -> dict[str, Any]:
    """Read-only snapshot: git status, the resolved git index file, and every tracked/untracked + watched file."""
    state: dict[str, Any] = {"git_status": None, "git_index": None, "files": {}, "truncated": False,
                             "inventory_truncated": False}
    if is_git:
        proc = _git_ro(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"], timeout=60)
        state["git_status"] = (proc.returncode, proc.stdout)
        index = _git_ro(root, ["rev-parse", "--git-path", "index"]).stdout.strip()
        state["git_index"] = _path_fingerprint(root / index) if index else ("unresolved",)
    watched, state["truncated"] = _watched_files(root, watch_paths)
    # A capped repository inventory would leave files past the cap unhashed, so CQS fails closed on it too.
    inventory, state["inventory_truncated"] = _cqs_repo_files(root, is_git)
    for rel in sorted({*inventory, *watched}):
        state["files"][rel] = _path_fingerprint(root / rel)
    state["unreadable"] = sorted(rel for rel, fp in state["files"].items() if fp[0] == "error")
    return state


def _cqs_state_changes(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    changes = [label for key, label in (("git_status", "git status"), ("git_index", "git index"))
               if before[key] != after[key]]
    a, b = before["files"], after["files"]
    changes += sorted(rel for rel in {*a, *b} if a.get(rel) != b.get(rel))
    return changes


def _cqs_digest(res: dict[str, Any]) -> tuple[Any, ...]:
    return res["exit_code"], res["stdout_sha256"], res["stderr_sha256"]


def _cqs_probe(root: Path, command: str, watch: list[str], is_git: bool, timeout: int) -> dict[str, Any]:
    """Run ``command`` twice between snapshots; a query must succeed, change nothing and answer identically."""
    env = dict(os.environ)
    env.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    s0 = _snapshot_cqs_state(root, watch, is_git)
    r1 = _run_command(command, root, timeout, env)
    s1 = _snapshot_cqs_state(root, watch, is_git)
    r2 = _run_command(command, root, timeout, env)
    s2 = _snapshot_cqs_state(root, watch, is_git)
    reasons = [f"{label} {'timed out' if r['timed_out'] else 'exited ' + str(r['exit_code'])}"
               for label, r in (("run 1", r1), ("run 2", r2)) if not r["ok"]]
    changes = {"run_1": _cqs_state_changes(s0, s1), "run_2": _cqs_state_changes(s0, s2)}
    for label, changed in changes.items():
        if changed:
            reasons.append(f"{label.replace('_', ' ')} changed {', '.join(changed[:5])}")
    if any(s["truncated"] for s in (s0, s1, s2)):
        reasons.append(f"watch_paths scan exceeded {_MAX_LIVE_SCAN} entries or hit an unreadable directory; "
                       "unlisted watched paths are unverifiable")
    unreadable = sorted({rel for s in (s0, s1, s2) for rel in s["unreadable"]})
    if unreadable:
        reasons.append(f"could not read {', '.join(unreadable[:5])}; unreadable paths are unverifiable")
    if any(s["inventory_truncated"] for s in (s0, s1, s2)):
        reasons.append(f"repository inventory exceeded {MAX_SCAN_FILES} files or could not be listed; "
                       "unlisted files are unverifiable")
    diverged = _cqs_digest(r1) != _cqs_digest(r2)
    if diverged:
        reasons.append("the two runs returned different exit codes or output")
    return {"command": command, "ok": not reasons, "reasons": reasons, "state_changes": changes,
            "output_diverged": diverged, "runs": [r1, r2]}


def run_cqs_checks(
    repo_path: str | Path, *, feature_map: Optional[list[Any]] = None, timeout: int = DEFAULT_HOOK_TIMEOUT,
) -> dict[str, Any]:
    """Verify every `read_only: true` feature command is a pure query: each runs twice, must exit 0 both times,
    leave git status, the git index and every tracked/untracked/`watch_paths` file untouched, and return the same
    `(exit_code, stdout_sha256, stderr_sha256)`. ``ok`` is False on any violation."""
    root = Path(repo_path).expanduser()
    fmap = feature_map if feature_map is not None else _str_feature_map(discover_harness(root)["manifest"])
    is_git = _is_git_repo(root)
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    for feat in fmap:
        if not isinstance(feat, dict) or feat.get("read_only") is not True:
            continue
        watch = _str_list(feat.get("watch_paths"))
        for command in _str_list(feat.get("commands")):
            res = {"feature": str(feat.get("id")), **_cqs_probe(root, command, watch, is_git, timeout)}
            results.append(res)
            if not res["ok"]:
                errors.append(f"CQS read-only feature {res['feature']!r} command `{command}` is not a pure query: "
                              + "; ".join(res["reasons"]))
    return {"ok": not errors, "ran": len(results), "passed": sum(1 for r in results if r["ok"]),
            "results": results, "errors": errors}


# ---------------------------------------------------------------------------
# Red-before-green proof (`harness prove-red`)
# ---------------------------------------------------------------------------


def _is_real_file_under(base: Path, rel: str, leaf: Callable[[int], bool] = stat.S_ISREG) -> bool:
    """Whether every ancestor of ``rel`` below ``base`` is a real directory and the leaf a real regular file (or
    whatever ``leaf`` accepts, e.g. `stat.S_ISLNK`)."""
    cur = base
    parts = rel.split("/")
    try:
        for n, comp in enumerate(parts):
            cur = cur / comp
            mode = os.lstat(cur).st_mode
            if not (leaf(mode) if n == len(parts) - 1 else stat.S_ISDIR(mode)):
                return False
    except OSError:
        return False
    return True


def _validate_test_files(root: Path, test_files: Any) -> list[str]:
    if test_files is None:
        return []
    if not _is_str_list(test_files, non_empty_items=True):
        raise ValueError(f"test_files must be a list of repo-relative file paths; got {test_files!r}")
    out: list[str] = []
    for raw in test_files:
        rel = raw.strip()
        if _unnormalized_repo_glob(rel) or rel.endswith("/") or any(ch in rel for ch in "*?["):
            raise ValueError(f"test file {raw!r} must be a normalized repo-relative path (no globs, '.', '..')")
        if rel == ".git" or rel.startswith(".git/"):
            raise ValueError(f"test file {rel!r} must not be git metadata (.git)")
        if not _is_real_file_under(root, rel):
            raise ValueError(f"test file {rel!r} must be a regular file in the checkout (no symlinks)")
        if rel not in out:
            out.append(rel)
    return out


def _overlay_test_files(root: Path, worktree: Path, rels: list[str]) -> None:
    """Copy each validated test file from the checkout into the throwaway worktree, never through a symlink."""
    for rel in rels:
        dst = worktree
        for comp in rel.split("/")[:-1]:
            dst = dst / comp
            if dst.is_symlink() or (dst.exists() and not dst.is_dir()):
                raise ValueError(f"cannot overlay {rel!r}: {dst.relative_to(worktree)} is not a real directory at base")
            dst.mkdir(exist_ok=True)
        dst = dst / rel.rsplit("/", 1)[-1]
        if dst.is_symlink() or (dst.exists() and not dst.is_file()):
            raise ValueError(f"cannot overlay {rel!r}: the base has a non-regular file there")
        shutil.copyfile(root / rel, dst)
        shutil.copymode(root / rel, dst)


def _red_failure_error(res: dict[str, Any]) -> Optional[str]:
    """Why a base-ref run is no red proof (it passed, timed out or could not run), else None."""
    code = res["exit_code"]
    if res["timed_out"]:
        return "the command timed out at the base (no real failure observed)"
    if code is None or code in _ENV_EXIT_CODES:
        return f"the command could not run at the base (exit {code})"
    if code == 0:
        return "the command already passes at the base: the test does not prove the change"
    return None


def _validate_timeout(timeout: Any) -> int:
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ValueError(f"timeout must be a positive integer (seconds); got {timeout!r}")
    return timeout


def prove_red_before_green(
    repo_spec: str,
    *,
    base_ref: str,
    command: str | list[str],
    test_files: Optional[list[str]] = None,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
) -> dict[str, Any]:
    """Prove ``command`` passes on the current checkout and genuinely fails (nonzero, not 126/127, no timeout)
    in a detached throwaway worktree at ``base_ref`` (with ``test_files`` overlaid from the checkout). The
    worktree is always removed and pruned."""
    target = _resolve_repo(repo_spec)
    root: Path = target["path"]
    if not _is_git_repo(root):
        raise ValueError(f"{root} is not a git repository")
    ref = _validate_ref(base_ref)
    base_sha = _resolve_commit(root, ref)
    if not base_sha:
        raise ValueError(f"base_ref {ref!r} does not resolve to a commit in {root}")
    cmd = _validate_command(command, "command")
    timeout = _validate_timeout(timeout)
    rels = _validate_test_files(root, test_files)
    result: dict[str, Any] = {
        "ok": False, "red_proven": False, "repo": target["repo"], "repo_path": str(root), "base_ref": ref,
        "base_commit": base_sha, "head_commit": _head_commit(root), "command": cmd, "test_files": rels,
        "head_result": None, "base_result": None, "worktree_removed": None, "errors": [],
    }
    head_res = _run_command(cmd, root, timeout)
    result["head_result"] = head_res
    if not head_res["ok"]:
        why = "timed out" if head_res["timed_out"] else f"exit {head_res['exit_code']}"
        result["errors"].append(f"the command does not pass on the current checkout ({why}); fix it before proving red")
        return result
    tmp_dir = Path(tempfile.mkdtemp(prefix="factonio-prove-red-"))
    wt = tmp_dir / "wt"
    try:
        add = run_git(["worktree", "add", "--detach", str(wt), base_sha], cwd=root, timeout=120, capture_errors=True)
        if add.returncode != 0:
            result["errors"].append(f"git worktree add failed: {(add.stderr or '').strip()[:500]}")
        else:
            _overlay_test_files(root, wt, rels)
            base_res = _run_command(cmd, wt, timeout)
            result["base_result"] = base_res
            error = _red_failure_error(base_res)
            if error:
                result["errors"].append(error)
    except (OSError, ValueError) as exc:
        result["errors"].append(f"prove-red setup failed: {exc}")
    finally:
        run_git(["worktree", "remove", "--force", str(wt)], cwd=root, timeout=120, capture_errors=True)
        shutil.rmtree(tmp_dir, ignore_errors=True)
        # Prune after rmtree so a failed `worktree remove` still drops `.git/worktrees/<wt>`.
        run_git(["worktree", "prune"], cwd=root, timeout=120, capture_errors=True)
        result["worktree_removed"] = not tmp_dir.exists()
    result["red_proven"] = result["ok"] = not result["errors"]
    return result


# ---------------------------------------------------------------------------
# Probe / acceptance sensitivity
# ---------------------------------------------------------------------------

SENSITIVITY_PROBE_KEYS: tuple[str, ...] = (
    "name", "command", "negative_command", "timeout", "description", "verified_commit", "verified_at", "exit_code",
)


def _validate_probe_receipt(raw: dict[str, Any], label: str) -> dict[str, Any]:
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
        if type(code) is not int or code == 0 or code in _ENV_EXIT_CODES:
            raise ValueError(f"{label}.exit_code must be the negative control's real nonzero exit code; got {code!r}")
        out["exit_code"] = code
    return out


def _validate_sensitivity_probe(raw: Any, idx: int) -> dict[str, Any]:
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
        "command": _validate_command(raw.get("command"), f"{label}.command"),
        "negative_command": _validate_command(raw.get("negative_command"), f"{label}.negative_command"),
    }
    if "timeout" in raw:
        probe["timeout"] = _validate_timeout(raw["timeout"])
    if "description" in raw:
        if not isinstance(raw["description"], str):
            raise ValueError(f"{label}.description must be a string")
        probe["description"] = raw["description"]
    return {**probe, **_validate_probe_receipt(raw, label)}


def validate_sensitivity_probes(probes: Any) -> list[dict[str, Any]]:
    """Validate the optional top-level `sensitivity_probes` list (``None`` = none declared); ``ValueError`` on misuse.

    Each probe pairs a positive control ``command`` (must exit 0) with a faulted ``negative_command`` that must
    fail for real, proving the check can detect the fault it targets."""
    if probes is None:
        return []
    if not isinstance(probes, list):
        raise ValueError("sensitivity_probes must be a list of {name, command, negative_command} objects")
    out = [_validate_sensitivity_probe(raw, idx) for idx, raw in enumerate(probes)]
    names = [p["name"] for p in out]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        raise ValueError(f"duplicate sensitivity probe name(s) {dupes!r}")
    return out


def _sensitivity_verdict(positive: dict[str, Any], negative: Optional[dict[str, Any]]) -> dict[str, Any]:
    """``{ok, vacuous, unrunnable, errors}`` for one positive / negative control pair."""
    if not positive["ok"]:
        why = "timed out" if positive["timed_out"] else f"exit {positive['exit_code']}"
        return {"ok": False, "vacuous": False, "unrunnable": False,
                "errors": [f"the positive control does not pass ({why}); fix it before proving sensitivity"]}
    assert negative is not None
    code = negative["exit_code"]
    if negative["timed_out"] or code is None or code in _ENV_EXIT_CODES:
        why = "timed out" if negative["timed_out"] else f"exit {code}"
        return {"ok": False, "vacuous": False, "unrunnable": True,
                "errors": [f"the negative control could not run ({why}): it proves nothing (unrunnable probe)"]}
    if code == 0:
        return {"ok": False, "vacuous": True, "unrunnable": False,
                "errors": ["the negative control exited 0: the check does not detect the injected fault (vacuous probe)"]}
    return {"ok": True, "vacuous": False, "unrunnable": False, "errors": []}


def _prove_sensitivity_pair(root: Path, command: Any, negative_command: Any, timeout: int) -> dict[str, Any]:
    positive = _run_command(command, root, timeout)
    negative = _run_command(negative_command, root, timeout) if positive["ok"] else None
    return {**_sensitivity_verdict(positive, negative), "positive_result": positive, "negative_result": negative}


def prove_probe_sensitivity(
    repo_spec: str,
    *,
    command: str | list[str],
    negative_command: str | list[str],
    timeout: int = DEFAULT_HOOK_TIMEOUT,
) -> dict[str, Any]:
    """Prove a verification probe is sensitive: ``command`` (positive control) must exit 0 on the checkout and
    ``negative_command`` (the same check with a fault injected) must exit with a real nonzero code. Exit 0 is
    flagged ``vacuous``; 126 / 127 / a timeout ``unrunnable``. Both run in place: the repo is never copied and
    nothing here writes to it."""
    target = _resolve_repo(repo_spec)
    root: Path = target["path"]
    cmd = _validate_command(command, "command")
    negative = _validate_command(negative_command, "negative_command")
    timeout = _validate_timeout(timeout)
    proof = _prove_sensitivity_pair(root, cmd, negative, timeout)
    return {"repo": target["repo"], "repo_path": str(root), "command": cmd, "negative_command": negative,
            "timeout": timeout, **proof, "sensitive": proof["ok"]}


def _load_trace_config(root: Path, config_path: Any, spec_path: Optional[str]) -> dict[str, Any]:
    rel = _validate_repo_file_path(config_path, "config_path")
    try:
        raw = json.loads((root / rel).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"trace config {rel} is unreadable: {exc}") from exc
    if isinstance(raw, dict) and spec_path is not None:
        raw = {**raw, "spec_path": spec_path}
    return formal_verification.validate_trace_config(raw)


def _formal_replay_source(root: Path, config: dict[str, Any], trace_file: Path) -> tuple[dict[str, Any], str]:
    """``(parsed trace, replay module)``; ``ValueError`` on an unreadable or invalid trace."""
    try:
        text = trace_file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"trace {trace_file} is unreadable: {exc}") from exc
    parsed = formal_verification.parse_and_validate_trace(
        text, allowed_events=config["event_actions"], state_vars=config["state_vars"])
    if not (root / config["spec_path"]).is_file():
        raise ValueError(f"spec {config['spec_path']} does not exist")
    return parsed, formal_verification.generate_quint_trace_replay(parsed, config)


def _run_quint_replay(root: Path, config: dict[str, Any], replay: str, timeout: int) -> dict[str, Any]:
    """`quint test --backend typescript` on ``replay`` in a throwaway temp dir (the checkout is never written)."""
    tmp = Path(tempfile.mkdtemp(prefix="factonio-quint-"))
    try:
        for qnt in (root / config["spec_path"]).parent.glob("*.qnt"):
            shutil.copyfile(qnt, tmp / qnt.name)
        (tmp / "_factonio_trace_replay.qnt").write_text(replay, encoding="utf-8")
        return _run_command(formal_verification.quint_argv("test", "_factonio_trace_replay.qnt"), tmp, timeout)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def verify_formal_trace(
    repo_spec: str,
    *,
    config_path: str,
    trace_path: str,
    spec_path: Optional[str] = None,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
) -> dict[str, Any]:
    """Replay a schema-v1 JSONL boundary trace against the repo's Quint spec (`harness verify-trace`).

    ``config_path`` is the repo-relative trace config (``spec_path`` overrides its spec); a relative
    ``trace_path`` resolves against the repo. The trace is validated fail-closed by `formal_verification`, then
    `quint test --backend typescript` (pinned `npx --yes @informalsystems/quint@0.35.0`) replays it in a temp
    dir. ``ValueError`` on an invalid repo / config / timeout; an invalid trace or failed replay is ``ok: False``.
    """
    target = _resolve_repo(repo_spec)
    root: Path = target["path"]
    timeout = _validate_timeout(timeout)
    config = _load_trace_config(root, config_path, spec_path)
    trace_file = root / Path(str(trace_path)).expanduser()
    out: dict[str, Any] = {"ok": False, "repo": target["repo"], "spec": config["spec_path"], "module": config["module"],
                           "backend": formal_verification.QUINT_BACKEND, "trace_path": str(trace_file),
                           "trace_count": 0, "record_count": 0, "exit_code": None, "timed_out": False,
                           "unrunnable": False, "stdout": "", "stderr": "", "errors": []}
    try:
        parsed, replay = _formal_replay_source(root, config, trace_file)
    except ValueError as exc:
        out["errors"].append(f"invalid trace: {exc}")
        return out
    out.update({"trace_count": parsed["trace_count"], "record_count": parsed["record_count"]})
    res = _run_quint_replay(root, config, replay, timeout)
    unrunnable = bool(res["timed_out"]) or res["exit_code"] in (126, 127)
    out.update({"ok": bool(res["ok"]), "exit_code": res["exit_code"], "timed_out": res["timed_out"],
                "unrunnable": unrunnable, "stdout": res["stdout"], "stderr": res["stderr"]})
    if not res["ok"]:
        why = "could not run" if unrunnable else "rejected the trace"
        out["errors"].append(f"quint test {why} (exit {res['exit_code']})")
    return out


def _run_sensitivity_probes(repo_path: Path, probes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Prove every declared `sensitivity_probes` entry (`harness init --prove`)."""
    out: list[dict[str, Any]] = []
    for probe in probes:
        timeout = int(probe.get("timeout") or DEFAULT_HOOK_TIMEOUT)
        proof = _prove_sensitivity_pair(repo_path, probe["command"], probe["negative_command"], timeout)
        errors = [f"sensitivity probe {probe['name']!r}: {e}" for e in proof["errors"]]
        negative_exit = (proof["negative_result"] or {}).get("exit_code")
        out.append({**proof, "name": probe["name"], "exit_code": negative_exit, "errors": errors,
                    "error": "; ".join(errors) or None})
    return out


def _record_sensitivity_receipts(repo_path: Path, probes: list[dict[str, Any]],
                                 results: list[dict[str, Any]]) -> None:
    """Stamp each proven probe (in place) with `verified_commit` / `verified_at` / the negative `exit_code`."""
    by_name = {r["name"]: r for r in results if r["ok"]}
    head = _head_commit(repo_path) if _is_git_repo(repo_path) else None
    for probe in probes:
        res = by_name.get(probe["name"])
        if res is None:
            continue
        probe.pop("verified_commit", None)
        probe.update(verified_at=_now_iso(), exit_code=res["negative_result"]["exit_code"])
        if head:
            probe["verified_commit"] = head


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _feature_map_errors(fmap: list[Any]) -> list[str]:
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
        if not _is_str_list(feat.get("paths"), non_empty_items=True) or not feat.get("paths"):
            errors.append(f"feature_map[{idx}] ({fid}) `paths` must be a non-empty list of glob strings")
        for key in ("commands", "scenarios"):
            if key in feat and not _is_str_list(feat[key]):
                errors.append(f"feature_map[{idx}] ({fid}) `{key}` must be a list of strings")
        if "surface" in feat and not isinstance(feat["surface"], str):
            errors.append(f"feature_map[{idx}] ({fid}) `surface` must be a string")
        errors.extend(_feature_cqs_errors(f"feature_map[{idx}] ({fid})", feat))
    return errors


def _feature_cqs_errors(label: str, feat: dict[str, Any]) -> list[str]:
    """`read_only: true` declares every command a pure query (CQS): it needs commands; `watch_paths` needs it."""
    read_only = feat.get("read_only", False)
    if not isinstance(read_only, bool):
        return [f"{label} `read_only` must be a boolean; got {read_only!r}"]
    errors: list[str] = []
    if read_only and not (_is_str_list(feat.get("commands"), non_empty_items=True) and feat.get("commands")):
        errors.append(f"{label} `read_only: true` requires a non-empty `commands` list of non-empty strings")
    if "watch_paths" in feat:
        if not read_only:
            errors.append(f"{label} `watch_paths` is only allowed with `read_only: true`")
        else:
            try:
                _repo_glob_list(feat["watch_paths"], f"{label} `watch_paths`")
            except ValueError as exc:
                errors.append(str(exc))
    return errors


def _deprecated_kinds(hooks: Any) -> list[str]:
    items = hooks if isinstance(hooks, list) else []
    return sorted({h["kind"].strip() for h in items if isinstance(h, dict) and isinstance(h.get("kind"), str)
                   and h["kind"].strip() in DEPRECATED_HOOK_KINDS})


def _schema_deprecation_error(manifest: Any, hooks: Any = None) -> Optional[str]:
    """Migration error for a live schema v1 manifest or deprecated hook kinds (``hooks`` defaults to the
    manifest's own), else None."""
    if isinstance(manifest, dict):
        version = manifest.get("schema_version")
        if type(version) is int and version == 1:
            return f"harness.json schema_version 1 is deprecated: {SCHEMA_MIGRATION_HINT}"
    kinds = _deprecated_kinds(hooks if hooks is not None else _as_dict(manifest).get("hooks"))
    if kinds:
        return f"deprecated hook kind(s) {', '.join(kinds)}: {SCHEMA_MIGRATION_HINT}"
    return None


def _schema_version_errors(version: Any) -> list[str]:
    if type(version) is int and version == 1:
        return [f"harness.json schema_version 1 is deprecated (schema_version must be {HARNESS_SCHEMA_VERSION}): "
                f"{SCHEMA_MIGRATION_HINT}"]
    if type(version) is not int or version != HARNESS_SCHEMA_VERSION:
        return [f"harness.json schema_version must be {HARNESS_SCHEMA_VERSION}; got {version!r}"]
    return []


def _validate_manifest(manifest: dict[str, Any]) -> list[str]:
    errors: list[str] = _schema_version_errors(manifest.get("schema_version"))
    phases = manifest.get("phases")
    if not isinstance(phases, dict):
        errors.append("harness.json `phases` must be an object with launch/doctor/drive/evidence/cleanup")
    else:
        for key in PHASE_KEYS:
            if not _is_str_list(phases.get(key)):
                errors.append(f"harness.json `phases.{key}` must be a list of strings; got {phases.get(key)!r}")
    fmap = manifest.get("feature_map")
    if not isinstance(fmap, list):
        errors.append(f"harness.json `feature_map` must be a list; got {type(fmap).__name__}")
    else:
        errors.extend(_feature_map_errors(fmap))
    return errors + _manifest_metadata_errors(manifest)


def _surfaces_errors(surfaces: Any) -> list[str]:
    if surfaces is None:
        return []
    if not isinstance(surfaces, dict):
        return ["harness.json `discovered_surfaces` must be an object"]
    return [f"harness.json `discovered_surfaces.{key}` must be a list of strings"
            for key in ("routes", "cli_commands", "entrypoints") if key in surfaces and not _is_str_list(surfaces[key])]


def _manifest_metadata_errors(manifest: dict[str, Any]) -> list[str]:
    """Schema errors of the optional manifest fields: surfaces, base_commit, stack, hooks, sensitivity_probes."""
    errors = _surfaces_errors(manifest.get("discovered_surfaces"))
    base_commit = manifest.get("base_commit")
    if base_commit is not None and not isinstance(base_commit, str):
        errors.append("harness.json `base_commit` must be a string or null")
    if "stack" in manifest and not _is_str_list(manifest["stack"]):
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


def _dead_globs(manifest: Optional[dict[str, Any]], files: list[str]) -> list[dict[str, str]]:
    dead: list[dict[str, str]] = []
    if not manifest or not isinstance(manifest.get("feature_map"), list):
        return dead
    for feat in manifest["feature_map"]:
        if not isinstance(feat, dict):
            continue
        for pattern in _str_list(feat.get("paths")):
            if pattern.strip() and not any(glob_matches(pattern, f) for f in files):
                dead.append({"feature": str(feat.get("id")), "glob": pattern})
    return dead


def _check_sections(info: dict[str, Any], errors: list[str], warnings: list[str]) -> None:
    if not info["present"]:
        errors.append(f"Missing {HARNESS_DIR_NAME}/{VERIFY_MD_NAME}; run `hermes factonio harness init <repo>`.")
        return
    for section in info["missing_sections"]:
        errors.append(f"verify.md is missing required `## {section}` section")
    for section in EXTRA_SECTIONS:
        if section not in info["sections"]:
            warnings.append(f"verify.md has no `## {section}` section")


def _check_run_doctor(root: Path, info: dict[str, Any], errors: list[str], warnings: list[str]) -> dict[str, Any]:
    cmds = info["phases"].get("doctor") or []
    doctor = _run_doctor(root, cmds)
    if not cmds:
        warnings.append("Doctor section declares no commands")
    for r in doctor["results"]:
        if not r["ok"]:
            errors.append(f"Doctor command failed: `{_fmt_cmd(r['command'])}` (exit {r['exit_code']})")
    return doctor


def _check_run_hooks(root: Path, info: dict[str, Any], md_hook_errors: list[str], errors: list[str],
                     warnings: list[str], base_ref: Optional[str] = None) -> Optional[dict[str, Any]]:
    hooks_res = None
    try:
        hooks_res = run_harness_hooks(root, hooks=info["hooks"], base_ref=base_ref)
        warnings.extend(hooks_res["warnings"])
        for name in hooks_res["failed_required"]:
            errors.append(f"Required hook {name!r} failed")
    except ValueError as exc:
        if not md_hook_errors:
            errors.append(str(exc))
    return hooks_res


def _check_manifest(root: Path, info: dict[str, Any], errors: list[str],
                    warnings: list[str]) -> tuple[list[str], list[dict[str, str]]]:
    """Manifest schema errors and dead feature_map globs of the discovered harness."""
    manifest_errors: list[str] = []
    dead: list[dict[str, str]] = []
    if info["manifest_error"]:
        errors.append(info["manifest_error"])
    elif info["manifest"] is not None:
        manifest_errors = _validate_manifest(info["manifest"])
        errors.extend(manifest_errors)
        files, _ = _list_repo_files(root)
        dead = _dead_globs(info["manifest"], files)
        for d in dead:
            errors.append(f"feature_map `{d['feature']}` glob `{d['glob']}` matches no files")
    elif info["present"]:
        warnings.append(f"No {HARNESS_DIR_NAME}/{HARNESS_JSON_NAME}; using hand-authored verify.md only")
    return manifest_errors, dead


def _check_run_cqs(root: Path, info: dict[str, Any], errors: list[str]) -> dict[str, Any]:
    cqs = run_cqs_checks(root, feature_map=_str_feature_map(info["manifest"]))
    errors.extend(cqs["errors"])
    return cqs


def check_harness(
    repo_spec: str, *, run_doctor: bool = False, run_hooks: bool = False, base_ref: Optional[str] = None,
    run_cqs: bool = False,
) -> dict[str, Any]:
    """Validate presence, required sections, manifest schema (v2 only), live globs, `formal_spec` staleness and
    gate loosening vs ``base_ref`` (default ``HEAD``); optionally run Doctor/hooks and the CQS read-only checks."""
    target = _resolve_repo(repo_spec)
    root: Path = target["path"]
    gate = detect_harness_gate_loosening(root, base_ref)
    info = discover_harness(root)
    errors: list[str] = []
    warnings: list[str] = []
    _check_sections(info, errors, warnings)
    manifest_errors, dead = _check_manifest(root, info, errors, warnings)
    md_hook_errors = _verify_md_hook_errors(info)
    errors.extend(md_hook_errors)
    formal_base = _formal_base(root, info)
    formal = _check_formal_invariants(root, info, formal_base)
    errors.extend(formal["errors"])
    warnings.extend(formal["warnings"])

    doctor = None
    hooks_res = None
    cqs = None
    if manifest_errors and (run_doctor or run_hooks or run_cqs):
        warnings.append("Skipped Doctor commands, hooks and CQS checks: harness.json is malformed")
        run_doctor = run_hooks = run_cqs = False
    # Unresolved sync_commits and malformed verify.md hooks are harness gaps too, but they must not mask a real
    # hook failure.
    manifest_errors = manifest_errors + md_hook_errors + formal["manifest_errors"]
    executes = run_doctor or run_hooks or run_cqs
    pre_sha, pre_frozen = _pre_execution_frozen_contract(root, gate, info["hooks"]) if executes else (None, {})
    if run_doctor:
        doctor = _check_run_doctor(root, info, errors, warnings)
    if run_hooks:
        hooks_res = _check_run_hooks(root, info, md_hook_errors, errors, warnings, base_ref)
    if run_cqs:
        cqs = _check_run_cqs(root, info, errors)
    if executes:
        formal = _recheck_formal_invariants(root, info, formal_base, formal, errors, warnings)
        # A Doctor command or hook may regenerate a frozen baseline while it runs: re-check after execution,
        # both against the live harness and against the contract fixed before anything ran (execution may also
        # unfreeze, remove or rewrite the hook, or move HEAD).
        gate = _merge_gate(gate, detect_harness_gate_loosening(root, base_ref))
        if pre_frozen and pre_sha:
            gate = _merge_gate(gate, _frozen_contract_gate(root, pre_sha, pre_frozen, base_ref))
    if gate["loosened"]:
        errors.extend(gate["findings"])

    valid = bool(info["present"]) and not errors
    return {
        "ok": valid,
        "valid": valid,
        "repo": target["repo"],
        "repo_path": str(root),
        "present": info["present"],
        "mode": info["mode"],
        "verify_md": info["verify_md"],
        "harness_json": info["harness_json"],
        "schema_version": (info["manifest"] or {}).get("schema_version"),
        "sections": info["sections"],
        "missing_sections": info["missing_sections"],
        "dead_globs": dead,
        "manifest_errors": ([info["manifest_error"]] if info["manifest_error"] else []) + manifest_errors,
        "hooks": info["hooks"],
        "errors": errors,
        "warnings": warnings,
        "doctor": doctor,
        "hook_results": hooks_res,
        "cqs_results": cqs,
        "gate_loosening": gate,
        "formal_invariants": formal,
        "visual_baseline_changes": list(gate.get("visual_baseline_changes") or []),
    }


def _verify_md_hook_errors(info: dict[str, Any]) -> list[str]:
    """Schema errors of hooks sourced from verify.md (no harness.json, or one without `hooks`), which
    `_validate_manifest` never sees."""
    manifest = info.get("manifest")
    if not info.get("present") or not info.get("hooks") or (manifest is not None and manifest.get("hooks") is not None):
        return []
    try:
        validate_hooks(info["hooks"])
    except ValueError as exc:
        return [f"{VERIFY_MD_NAME} hooks invalid: {exc}"]
    return []


def _merge_gate(gate: dict[str, Any], later: dict[str, Any]) -> dict[str, Any]:
    """Union of two gate-loosening results for the same base (e.g. before and after hooks ran)."""
    if not later.get("checked"):
        return gate
    merged = dict(gate) if gate.get("checked") else dict(later)
    for key in (*_GATE_LIST_KEYS, "findings"):
        merged[key] = list(dict.fromkeys([*(gate.get(key) or []), *(later.get(key) or [])]))
    merged["visual_baseline_changes"] = _merge_baseline_changes(
        list(gate.get("visual_baseline_changes") or []), list(later.get("visual_baseline_changes") or [])
    )
    merged["loosened"] = bool(merged["findings"])
    return merged


def _formal_base(root: Path, info: dict[str, Any]) -> Optional[tuple[bool, Optional[str], Optional[str]]]:
    """``(is_git, harness_base, base_source)`` for auditing ``info``'s `formal_spec` hooks, None when it has none."""
    if not info["present"] or not _formal_spec_hooks(info["hooks"]):
        return None
    is_git = _is_git_repo(root)
    base_sha, base_source = _audit_base(root, None, info["manifest"]) if is_git else (None, None)
    return is_git, base_sha, base_source


def _check_formal_invariants(root: Path, info: dict[str, Any],
                             base: Optional[tuple[bool, Optional[str], Optional[str]]]) -> dict[str, Any]:
    """`_audit_formal_invariants` for `check_harness`: dead covers, unresolved and stale `formal_spec` hooks of
    ``info`` against the harness ``base`` from `_formal_base`."""
    if base is None:
        return _audit_formal_invariants(root, [], files=[], harness_base=None, harness_base_source=None, is_git=False)
    is_git, base_sha, base_source = base
    return _audit_formal_invariants(
        root, info["hooks"], files=_invariant_files(root), harness_base=base_sha, harness_base_source=base_source,
        is_git=is_git,
    )


_FORMAL_STATUS_RANK = {"unchecked": 0, "in_sync": 1, "stale": 2, "unresolved": 3}


def _merge_formal(pre: dict[str, Any], post: dict[str, Any]) -> dict[str, Any]:
    """Union of the pre- and post-execution `formal_spec` audits; each spec keeps its worst status."""
    if not post["checked"]:
        return pre
    merged = dict(post) if not pre["checked"] else dict(pre)
    for key in ("errors", "warnings", "manifest_errors"):
        merged[key] = list(dict.fromkeys([*pre[key], *post[key]]))
    for key in ("dead_cover_globs", "unresolved_sync_commits", "stale_formal_specs"):
        seen: dict[str, Any] = {}
        for item in [*pre[key], *post[key]]:
            seen.setdefault(json.dumps(item, sort_keys=True), item)
        merged[key] = list(seen.values())
    merged["stale_invariants"] = merged["stale_formal_specs"]
    worst: dict[str, dict[str, Any]] = {}
    for entry in [*pre["invariants"], *post["invariants"]]:
        cur = worst.get(entry["name"])
        if cur is None or _FORMAL_STATUS_RANK.get(entry["status"], 0) > _FORMAL_STATUS_RANK.get(cur["status"], 0):
            worst[entry["name"]] = entry
    merged["invariants"] = list(worst.values())
    merged["checked"] = True
    return merged


def _recheck_formal_invariants(root: Path, info: dict[str, Any],
                               base: Optional[tuple[bool, Optional[str], Optional[str]]], formal: dict[str, Any],
                               errors: list[str], warnings: list[str]) -> dict[str, Any]:
    """Re-audit the pre-execution `formal_spec` contract after Doctor/hooks/CQS ran (they may edit covered files)."""
    post = _check_formal_invariants(root, info, base)
    errors.extend(e for e in post["errors"] if e not in errors)
    warnings.extend(w for w in post["warnings"] if w not in warnings)
    return _merge_formal(formal, post)


# ---------------------------------------------------------------------------
# Deterministic zero-LLM Black-Box Layer A (`harness run-layer-a`)
# ---------------------------------------------------------------------------

LAYER_A_MAX_ENTRIES = 200
_SCRIPT_ARGV: dict[str, Callable[[Path], list[str]]] = {
    "python": lambda script: [sys.executable, str(script)],
    "node": lambda script: ["node", str(script)],
}


def _validate_scenario_dir(holdout_dir: Any) -> Path:
    """The resolved scenario directory; ``ValueError`` (never naming the path) unless it is a real directory."""
    if isinstance(holdout_dir, bool) or not isinstance(holdout_dir, (str, os.PathLike)) or not str(holdout_dir).strip():
        raise ValueError("run-layer-a requires a non-empty scenario directory path")
    raw = Path(holdout_dir).expanduser()
    if raw.is_symlink() or not raw.is_dir():
        raise ValueError("the scenario directory must be an existing real directory (not a symlink or a file)")
    return raw.resolve()


def _scenario_entry_kind(path: str) -> str:
    """``dir``, ``file`` (a regular file the OS lets us read, prose included) or ``bad``."""
    try:
        mode = os.lstat(path).st_mode
        if stat.S_ISDIR(mode):
            return "dir"
        if not stat.S_ISREG(mode):
            return "bad"
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            os.read(fd, 1)
        finally:
            os.close(fd)
    except OSError:
        return "bad"
    return "file"


def _walk_scenarios(top: Path) -> tuple[list[str], list[str]]:
    """Sorted relative POSIX paths of the regular files under ``top`` (no symlinks followed, at most
    `LAYER_A_MAX_ENTRIES` entries) and barrier-safe errors for symlinks, special or unreadable entries."""
    files: list[str] = []
    errors: list[str] = []
    walk_errors: list[OSError] = []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(top, onerror=walk_errors.append, followlinks=False):
        dirnames.sort()
        sub = os.path.relpath(dirpath, top).replace(os.sep, "/")
        prefix = "" if sub == "." else f"{sub}/"
        seen += len(dirnames) + len(filenames)
        if seen > LAYER_A_MAX_ENTRIES:
            return files, [*errors, f"scenario directory exceeds {LAYER_A_MAX_ENTRIES} entries"]
        kinds = {n: _scenario_entry_kind(os.path.join(dirpath, n)) for n in [*dirnames, *filenames]}
        bad = sum(1 for kind in kinds.values() if kind == "bad")
        if bad:
            errors.append(f"{bad} scenario entry(ies) are symlinks, special files or unreadable")
        dirnames[:] = [d for d in dirnames if kinds[d] == "dir"]
        files.extend(prefix + n for n in sorted(filenames) if kinds[n] == "file")
    if walk_errors:
        errors.append(f"{len(walk_errors)} scenario directory(ies) could not be listed")
    return sorted(files), errors


def _classify_scenarios(top: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Every scenario file as ``{name, executable, rel, runner}``; ``name`` is an opaque ``scenario-NN``."""
    files, errors = _walk_scenarios(top)
    scenarios = []
    for idx, rel in enumerate(files, 1):
        runner = formal_verification.classify_holdout_script(rel)
        scenarios.append({"name": f"scenario-{idx:02d}", "executable": runner is not None, "rel": rel,
                          "runner": runner})
    return scenarios, errors


def _run_scenario_script(scenario: dict[str, Any], top: Path, root: Path, timeout: int,
                         env: dict[str, str]) -> Optional[str]:
    """Run one executable scenario (``shell=False``) from the repo root; a barrier-safe error or ``None``."""
    name, rel = scenario["name"], scenario["rel"]
    script = top / rel
    if not _is_real_file_under(top, rel) or not script.resolve().is_relative_to(top):
        return f"{name} is not a regular file inside the scenario directory"
    res = _run_command(_SCRIPT_ARGV[scenario["runner"]](script), root, timeout, env)
    if res["ok"]:
        return None
    return f"{name} timed out after {timeout}s" if res["timed_out"] else f"{name} failed (exit {res['exit_code']})"


_MAX_LAYER_A_SCAN = 10_000


def _layer_a_scan_roots(root: Path, is_git: bool) -> Optional[list[tuple[Path, frozenset[str]]]]:
    """``(top, skipped_dirs)`` walks: ``root`` (its ``.git`` included) plus, for a linked worktree, its whole git
    dir and the whole shared common dir (objects, refs, config, hooks, ...) except the sibling ``worktrees/``
    metadata; ``None`` when git cannot resolve them (fail closed)."""
    if not (is_git and (root / ".git").is_file()):
        return [(root, frozenset())]
    procs = [_git_ro(root, ["rev-parse", "--path-format=absolute", flag]) for flag in ("--git-dir", "--git-common-dir")]
    if any(p.returncode != 0 or not p.stdout.strip() for p in procs):
        return None
    git_dir, common = (Path(p.stdout.strip()) for p in procs)
    return [(root, frozenset()), (git_dir, frozenset()), (common, frozenset({str(common / "worktrees")}))]


def _layer_a_walk(top: Path, entries: dict[str, tuple[Any, ...]], skip: frozenset[str] = frozenset()) -> bool:
    """Fingerprint ``top`` and every directory, file and symlink beneath it (no symlink followed, ignored files
    included, ``skip`` directories pruned unread) into ``entries``; False past `_MAX_LAYER_A_SCAN` entries or when a
    directory cannot be listed."""
    entries[str(top)] = _path_fingerprint(top)
    if entries[str(top)][0] != "dir":
        return True
    walk_errors: list[OSError] = []
    for dirpath, dirnames, filenames in os.walk(top, onerror=walk_errors.append, followlinks=False):
        dirnames[:] = [d for d in dirnames if os.path.join(dirpath, d) not in skip]
        for name in [*dirnames, *filenames]:
            path = os.path.join(dirpath, name)
            entries[path] = _path_fingerprint(Path(path))
        if len(entries) > _MAX_LAYER_A_SCAN:
            return False
    return not walk_errors


def _snapshot_layer_a_state(root: Path, is_git: bool) -> dict[str, Any]:
    """Read-only full-tree snapshot for Layer A: every path under ``root`` (``.gitignore``d files and ``.git/``
    included) and linked-worktree git metadata; ``truncated`` when bounded out, unresolvable or unreadable."""
    tops = _layer_a_scan_roots(root, is_git)
    entries: dict[str, tuple[Any, ...]] = {}
    complete = tops is not None and all(_layer_a_walk(top, entries, skip) for top, skip in tops)
    unreadable = any(fp[0] == "error" for fp in entries.values())
    return {"entries": entries, "truncated": not complete or unreadable}


def _remove_temp_dir(tmp_dir: Path) -> bool:
    """Remove a scenario ``TMPDIR`` after restoring owner ``rwx`` on it and every real directory below it (a
    symlink or file put in its place is unlinked, never followed); True only when nothing is left."""
    try:
        if tmp_dir.is_symlink() or not tmp_dir.is_dir():
            os.unlink(tmp_dir)
        else:
            _make_tree_writable(tmp_dir)
            shutil.rmtree(tmp_dir)
    except OSError:
        pass
    return not os.path.lexists(tmp_dir)


def _run_scenario_scripts(root: Path, top: Path, scripts: list[dict[str, Any]], timeout: int) -> dict[str, Any]:
    """Run every executable scenario between two full-tree snapshots in an isolated, always-removed ``TMPDIR``."""
    is_git = _is_git_repo(root)
    before = _snapshot_layer_a_state(root, is_git)
    tmp_dir = Path(tempfile.mkdtemp(prefix="factonio-layer-a-"))
    try:
        env = {**os.environ, "TMPDIR": str(tmp_dir), "TEMP": str(tmp_dir), "TMP": str(tmp_dir),
               "PYTHONDONTWRITEBYTECODE": "1"}
        errors = [err for err in (_run_scenario_script(s, top, root, timeout, env) for s in scripts) if err]
    finally:
        cleaned = _remove_temp_dir(tmp_dir)
    after = _snapshot_layer_a_state(root, is_git)
    tree_same = not before["truncated"] and not after["truncated"] and before["entries"] == after["entries"]
    passed = len(scripts) - len(errors)
    if not cleaned:
        errors.append("Temporary directory cleanup failed.")
    if not tree_same:
        errors.append("the repository changed while scenario scripts ran, or its state could not be verified")
    repo_clean = cleaned and tree_same
    return {"run": len(scripts), "passed": passed, "repo_clean": repo_clean, "errors": errors}


def _harness_flags(chk: dict[str, Any]) -> dict[str, bool]:
    formal = chk.get("formal_invariants") or {}
    in_sync = not chk.get("manifest_errors") and not any(
        formal.get(key) for key in ("stale_formal_specs", "dead_cover_globs", "unresolved_sync_commits", "errors"))
    return {
        "harness_valid": bool(chk.get("valid")),
        "doctor_ok": bool((chk.get("doctor") or {}).get("ok")),
        "hooks_ok": bool((chk.get("hook_results") or {}).get("ok")),
        "cqs_ok": bool((chk.get("cqs_results") or {}).get("ok")),
        "formal_specs_in_sync": bool(in_sync),
    }


def _hook_evidence(chk: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(required_hooks, hook_results)`` fast-path evidence from a `check_harness` result."""
    required = [{"name": h["name"], "kind": h["kind"], "optional": False} for h in (chk.get("hooks") or [])
                if isinstance(h, dict) and not h.get("optional", False) and h.get("name") and h.get("kind")]
    results = [{"name": r["name"], "ok": bool(r.get("ok"))}
               for r in ((chk.get("hook_results") or {}).get("results") or [])
               if isinstance(r, dict) and not r.get("optional", False) and r.get("name")]
    return required, results


def _public_error(text: str, hidden: tuple[str, ...]) -> str:
    for secret in hidden:
        text = text.replace(secret, "[scenario-dir]")
    return redact_holdout_text(text)


def run_blackbox_layer_a(
    repo_spec: str,
    *,
    holdout_dir: str | Path,
    base_ref: Optional[str] = None,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
) -> dict[str, Any]:
    """Deterministic, zero-LLM Black-Box Layer A: `check_harness` (Doctor, hooks, CQS, ``base_ref`` gates) plus
    every executable scenario script in ``holdout_dir`` (``.py`` via ``sys.executable``, ``.js`` / ``.mjs`` /
    ``.cjs`` via ``node``; ``shell=False``, bounded ``timeout``, isolated ``TMPDIR``, no bytecode) with the repo
    snapshot before and after (any change fails closed).

    The receipt is barrier-safe: scenarios are opaque ``scenario-NN`` names with an ``executable`` flag, and no
    path, file name, script output or scenario prose reaches any field. ``layer_a_result`` (no holdout-named
    keys) and ``holdout_scenarios`` / ``required_hooks`` / ``hook_results`` / ``formal_specs_in_sync`` are the
    `spawn_verification_pair(fast_path=...)` evidence. ``ValueError`` on an invalid timeout or directory."""
    timeout = _validate_timeout(timeout)
    target = _resolve_repo(repo_spec)
    top = _validate_scenario_dir(holdout_dir)
    hidden = tuple(dict.fromkeys([str(top), str(Path(holdout_dir).expanduser()), str(holdout_dir)]))
    scenarios, discovery_errors = _classify_scenarios(top)
    chk = check_harness(repo_spec, run_doctor=True, run_hooks=True, run_cqs=True, base_ref=base_ref)
    flags = _harness_flags(chk)
    scripts = _run_scenario_scripts(target["path"], top, [s for s in scenarios if s["executable"]], timeout)
    executable_ok = not discovery_errors and not scripts["errors"]
    ok = all(flags.values()) and executable_ok
    required_hooks, hook_results = _hook_evidence(chk)
    errors = [*(_public_error(str(e), hidden) for e in chk.get("errors") or []), *discovery_errors, *scripts["errors"]]
    return {
        "ok": ok,
        "ran": True,
        "repo": target["repo"],
        **{k: flags[k] for k in ("doctor_ok", "hooks_ok", "cqs_ok", "formal_specs_in_sync")},
        "executable_holdouts_ok": executable_ok,
        "required_hooks": required_hooks,
        "hook_results": hook_results,
        "layer_a_result": {
            "ran": True, "ok": ok, **flags, "scripts_ok": executable_ok, "repo_clean": scripts["repo_clean"],
            "scripts_run": scripts["run"], "scripts_passed": scripts["passed"],
        },
        "holdout_scenarios": [{"name": s["name"], "executable": s["executable"]} for s in scenarios],
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# Formal invariants (`covers` / `sync_commit`) and frozen visual baselines (read-only)
# ---------------------------------------------------------------------------


def _safe_ref(value: Any) -> Optional[str]:
    try:
        return _validate_ref(value)
    except ValueError:
        return None


def _formal_spec_hooks(hooks: Iterable[Any]) -> list[dict[str, Any]]:
    """Well-typed `formal_spec` hooks declaring a non-empty `covers` glob list (malformed ones are schema errors)."""
    return [
        h for h in hooks
        if isinstance(h, dict) and h.get("kind") == "formal_spec"
        and _is_str_list(h.get("covers"), non_empty_items=True) and h.get("covers")
    ]


def _audit_formal_invariants(
    root: Path,
    hooks: Iterable[Any],
    *,
    files: list[str],
    harness_base: Optional[str],
    harness_base_source: Optional[str],
    is_git: bool,
) -> dict[str, Any]:
    """Read-only `formal_spec` drift: dead `covers` globs, unresolved `sync_commit`s, and specs whose covered files
    changed since `sync_commit` (or the harness base when omitted). Dead covers, unresolved `sync_commit`s and stale
    required specs are blocking ``errors``; a stale optional spec is a ``warnings`` entry. Every git probe is
    `_git_ro`. ``stale_invariants`` mirrors ``stale_formal_specs`` for wire compatibility."""
    stale: list[dict[str, Any]] = []
    result: dict[str, Any] = {
        "checked": False,
        "invariants": [],
        "dead_cover_globs": [],
        "unresolved_sync_commits": [],
        "stale_invariants": stale,
        "stale_formal_specs": stale,
        "errors": [],
        "warnings": [],
        "manifest_errors": [],
    }
    invariants = _formal_spec_hooks(hooks)
    if not invariants:
        return result
    result["checked"] = True
    changed_cache: dict[str, list[str]] = {}
    hidden_probe: dict[str, Optional[list[str]]] = {}
    cover_globs = [c.strip() for h in invariants for c in h["covers"]]
    for hook in invariants:
        name = str(hook.get("name") or "").strip()
        covers = [c.strip() for c in hook["covers"]]
        raw_sync = hook.get("sync_commit")
        declared = raw_sync.strip() if isinstance(raw_sync, str) and raw_sync.strip() else None
        entry: dict[str, Any] = {
            "name": name, "covers": covers, "sync_commit": declared, "sync_source": None, "base_commit": None,
            "changed_files": [], "optional": bool(hook.get("optional", False)), "status": "unchecked",
        }
        result["invariants"].append(entry)
        for glob in covers:
            if not any(glob_matches(glob, f) for f in files):
                result["dead_cover_globs"].append({"hook": name, "glob": glob})
                result["errors"].append(f"formal_spec {name!r} covers glob `{glob}` matches no files")
        if declared is not None:
            ref = _safe_ref(declared)
            sha = _resolve_commit(root, ref) if is_git and ref else None
            if not sha:
                entry["status"] = "unresolved"
                result["unresolved_sync_commits"].append({"name": name, "sync_commit": declared})
                msg = f"formal_spec {name!r} sync_commit `{declared}` does not resolve to a commit"
                result["errors"].append(msg)
                result["manifest_errors"].append(msg)
                continue
            entry.update(sync_source="sync_commit", base_commit=sha)
        elif is_git and harness_base:
            sha = harness_base
            entry.update(sync_commit=harness_base, sync_source=harness_base_source, base_commit=harness_base)
        else:
            continue
        if sha not in changed_cache:
            changed_cache[sha] = _covered_worktree_changes(root, sha, cover_globs, files, hidden_probe, result)
        hits = [p for p in changed_cache[sha] if _any_match(covers, p)]
        entry["changed_files"] = hits
        entry["status"] = "stale" if hits else "in_sync"
        if hits:
            stale.append({k: entry[k] for k in ("name", "sync_commit", "sync_source", "covers", "changed_files",
                                                "optional")})
            _stale_formal_spec_message(result, entry)
    return result


def _covered_worktree_changes(
    root: Path, sha: str, covers: list[str], files: list[str], probe: dict[str, Optional[list[str]]],
    result: dict[str, Any],
) -> list[str]:
    """Files changed since ``sha`` plus covered hidden-flag paths whose working tree differs. Exec-bit edits count
    even under `core.filemode=false`. When the `diff`, `status` or `ls-files -v` probe fails, every inventoried
    file counts as changed so required specs fail closed."""
    failed: list[str] = []
    changed = _changed_files(root, sha, include_harness_dir=True, trust_filemode=True, failed=failed)
    if failed:
        result["warnings"].append(f"{' and '.join(failed)} failed; every covered file is treated as changed")
        changed = [*changed, *files]
    if "hidden" not in probe:
        probe["hidden"] = _hidden_worktree_paths(root)
        if probe["hidden"] is None:
            result["warnings"].append("git ls-files -v failed; every covered file is treated as changed "
                                      "(assume-unchanged / skip-worktree edits are unverifiable)")
    hidden = probe["hidden"]
    extra = files if hidden is None else _hidden_changes(root, sha, hidden, covers)
    return sorted({*changed, *extra})


def _hidden_worktree_paths(root: Path) -> Optional[list[str]]:
    """Tracked paths whose working-tree edits `git status` hides: any `ls-files -v` tag other than `H` (lowercase
    = `assume-unchanged`, `S` = `skip-worktree`); None when the probe fails."""
    proc = _git_ro(root, ["ls-files", "-v", "-z"], timeout=60)
    if proc.returncode != 0:
        return None
    return [rec[2:] for rec in proc.stdout.split("\0") if len(rec) > 2 and rec[0] != "H"]


def _worktree_differs(root: Path, sha: str, rel: str) -> bool:
    """True unless ``rel``'s working-tree state (missing / symlink / bytes / exec bit) provably equals its blob at ``sha``;
    any unreadable path or symlinked ancestor fails closed as changed."""
    path = root / rel
    proc = _git_ro(root, ["ls-tree", "-z", sha, "--", rel])
    if proc.returncode != 0:
        return True
    entry = next((r for r in proc.stdout.split("\0") if r.partition("\t")[2] == rel), None)
    if entry is None:
        return os.path.lexists(path)
    mode, _, oid = entry.partition("\t")[0].split(" ")
    blob = run_git_ro(["cat-file", "blob", oid], cwd=root, text=False, timeout=60, capture_errors=True)
    if blob.returncode != 0:
        return True
    try:
        if mode == "120000":
            return not _is_real_file_under(root, rel, leaf=stat.S_ISLNK) \
                or os.fsencode(os.readlink(path)) != blob.stdout
        if mode in ("100644", "100755"):
            return not _is_real_file_under(root, rel) or path.read_bytes() != blob.stdout \
                or bool(os.lstat(path).st_mode & stat.S_IXUSR) != (mode == "100755")
    except OSError:
        return True
    return True


def _hidden_changes(root: Path, sha: str, hidden: list[str], covers: list[str]) -> list[str]:
    """Covered `assume-unchanged` / `skip-worktree` paths whose working tree differs from ``sha`` (fail closed)."""
    return [rel for rel in hidden if _any_match(covers, rel) and _worktree_differs(root, sha, rel)]


def _stale_formal_spec_message(result: dict[str, Any], entry: dict[str, Any]) -> None:
    files = ", ".join(entry["changed_files"][:5])
    since = str(entry["sync_commit"] or "")[:12]
    if entry["optional"]:
        result["warnings"].append(
            f"Stale optional formal_spec {entry['name']!r}: covered file(s) changed since sync_commit {since}: {files}"
        )
    else:
        result["errors"].append(
            f"Stale required formal_spec {entry['name']!r}: covered file(s) changed since sync_commit {since}: "
            f"{files}; re-prove it and bump sync_commit"
        )


def _frozen_baseline_globs(hook: dict[str, Any]) -> list[str]:
    """`baseline_paths` of a `visual_diff` hook whose baseline is frozen (the default once paths are set)."""
    if not isinstance(hook, dict) or hook.get("kind") != "visual_diff" or hook.get("frozen_baseline") is False:
        return []
    paths = hook.get("baseline_paths")
    return [p.strip() for p in paths] if _is_str_list(paths, non_empty_items=True) and paths else []


def _changed_status(root: Path, base_sha: Optional[str]) -> dict[str, str]:
    """path -> `A`/`M`/`D`/`T` for commits ``base_sha..HEAD`` plus the working tree (read-only probes)."""
    out: dict[str, str] = {}
    if base_sha:
        proc = _git_ro(root, ["diff", "--name-status", "-z", "--no-renames", base_sha, "HEAD"], timeout=60)
        if proc.returncode == 0:
            parts = proc.stdout.split("\0")
            for status, path in zip(parts[0::2], parts[1::2], strict=False):
                if path:
                    out[path] = status[:1]
    proc = _git_ro(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"], timeout=60)
    worktree: dict[str, str] = {}
    if proc.returncode == 0:
        for rec in proc.stdout.split("\0"):
            if len(rec) <= 3:
                continue
            xy, path = rec[:2], rec[3:]
            status = "A" if xy == "??" or "A" in xy else ("D" if "D" in xy else "M")
            prior = worktree.get(path)
            # A staged deletion plus an untracked/re-added file at the same path replaces an existing file.
            worktree[path] = status if prior is None or prior == status else "M"
    for path, status in worktree.items():
        prior = out.get(path)
        if prior == "A" and status == "D":
            out.pop(path)  # added after the base and deleted again: no net change to a frozen baseline
        elif prior == "A" or prior is None:
            out[path] = prior or status
        else:
            out[path] = "M" if status == "A" else status
    return out


def _existed_at(root: Path, ref: str, path: str) -> bool:
    return _git_ro(root, ["cat-file", "-e", f"{ref}:{path}"]).returncode == 0


def _git_blob_oid(data: bytes, oid_len: int) -> str:
    algo = hashlib.sha256 if oid_len == 64 else hashlib.sha1
    return algo(b"blob %d\0" % len(data) + data).hexdigest()


def _committed_tree(root: Path, ref: str) -> Optional[dict[str, tuple[str, str]]]:
    """Every committed blob at ``ref`` (path -> ``(mode, oid)``), or None when the tree cannot be read."""
    proc = _git_ro(root, ["ls-tree", "-r", "-z", "--full-tree", ref], timeout=60)
    if proc.returncode != 0:
        return None
    tree: dict[str, tuple[str, str]] = {}
    for rec in proc.stdout.split("\0"):
        meta, sep, rel = rec.partition("\t")
        fields = meta.split(" ")
        if sep and len(fields) == 3 and fields[1] == "blob":
            tree[rel] = (fields[0], fields[2])
    return tree


def _live_regular_oid(root: Path, rel: str, oid_len: int) -> Optional[str]:
    """Git blob hash of the live file at ``rel`` when every ancestor is a real directory and the leaf a real
    regular file (`lstat`, never following a symlink); None otherwise."""
    cur = root
    parts = rel.split("/")
    try:
        for n, comp in enumerate(parts):
            cur = cur / comp
            mode = os.lstat(cur).st_mode
            if not (stat.S_ISREG(mode) if n == len(parts) - 1 else stat.S_ISDIR(mode)):
                return None
        return _git_blob_oid(cur.read_bytes(), oid_len)
    except OSError:
        return None


def _could_prefix_match(globs: Iterable[str], rel: str) -> bool:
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


def _concrete_prefix_match(globs: Iterable[str], rel: str) -> bool:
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


_MAX_LIVE_SCAN = 20000


def _live_walk_exposes(base: Path, vprefix: str, globs: list[str]) -> bool:
    """Whether the live tree below the directory ``base`` (read by a checker as ``vprefix``) exposes a path
    matching ``globs``: a file (or file symlink) matching them, or a nested symlink that matches or could lead
    to a match below it. Ordinary directories are only descended into, never matched themselves (an empty
    `cache.png/` is no baseline). Fails closed past `_MAX_LIVE_SCAN` entries."""
    seen = 0
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        sub = os.path.relpath(dirpath, base).replace(os.sep, "/")
        prefix = vprefix if sub == "." else f"{vprefix}/{sub}"
        seen += len(dirnames) + len(filenames)
        if seen > _MAX_LIVE_SCAN:
            return True
        for name in dirnames:
            rel = f"{prefix}/{name}"
            if os.path.islink(os.path.join(dirpath, name)) and (_any_match(globs, rel)
                                                                 or _could_prefix_match(globs, rel)):
                return True
        for name in filenames:
            rel = f"{prefix}/{name}"
            full = os.path.join(dirpath, name)
            # a file link to a regular file exposes nothing below it (directory links are in ``dirnames``)
            if _any_match(globs, rel) or (os.path.islink(full) and not os.path.isfile(full)
                                          and _could_prefix_match(globs, rel)):
                return True
    return False


def _symlink_breaks_contract(root: Path, real_root: str, rel: str, globs: list[str]) -> bool:
    """Whether the symlink at ``rel`` puts a frozen baseline behind a link: it matches ``globs``, sits at a
    concrete glob directory prefix, or (under a `**` prefix) is a live directory link escaping the repository
    or exposing a path matching ``globs``. Unrelated links stay clean."""
    if _any_match(globs, rel) or _concrete_prefix_match(globs, rel):
        return True
    if not (_could_prefix_match(globs, rel) and os.path.isdir(root / rel)):
        return False
    target = os.path.realpath(root / rel)
    return os.path.commonpath([real_root, target]) != real_root or _live_walk_exposes(root / rel, rel, globs)


def _live_symlinks(root: Path, globs: list[str]) -> Optional[set[str]]:
    """Every live symlink where a baseline could sit or be reached: one `os.walk` that never follows links,
    skips `.git` and prunes real directories no glob reaches below. None past `_MAX_LIVE_SCAN` (fail closed)."""
    found: set[str] = set()
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        sub = os.path.relpath(dirpath, root).replace(os.sep, "/")
        prefix = "" if sub == "." else f"{sub}/"
        seen += len(dirnames) + len(filenames)
        if seen > _MAX_LIVE_SCAN:
            return None
        keep = []
        for name in dirnames:
            rel = prefix + name
            if os.path.islink(os.path.join(dirpath, name)):
                found.add(rel)
            elif name != ".git" and _could_prefix_match(globs, rel):
                keep.append(name)
        dirnames[:] = keep
        found.update(prefix + n for n in filenames if os.path.islink(os.path.join(dirpath, n)))
    return found


def _committed_blob_mismatches(root: Path, ref: str, globs: list[str]) -> set[str]:
    """Frozen baselines at ``ref`` that are no longer exactly the committed regular files. Frozen baselines
    must be regular tracked files, never symlinks or reached through one, so this is a fail-closed contract:
    - a glob that is not a normalized repo-relative path (`_unnormalized_repo_glob`) is reported itself;
    - every committed regular file (`100644`/`100755`) matching ``globs`` must keep its mode and oid in the
      live index (`ls-files --stage`, read-only; unmerged fails closed) and, when ``HEAD`` moved past ``ref``,
      in the ``HEAD`` tree, and must be a real regular file under real directories on disk whose bytes hash
      to the committed blob (immune to `assume-unchanged`/`skip-worktree`; Git-filtered content fails closed);
    - every symlink at ``ref``, at ``HEAD``, in the live index or on disk (`_live_symlinks`) is checked by the
      same rule (`_symlink_breaks_contract`), so a link added by the PR, staged, or created by a hook counts
      exactly like a committed one, including for a frozen hook new since ``ref``."""
    bad: set[str] = {g for g in globs if _unnormalized_repo_glob(g)}
    globs = [g for g in globs if g not in bad]
    tree = _committed_tree(root, ref) if globs else None
    if tree is None:
        return bad
    index = _index_entries(root)
    head_sha = _git_ro(root, ["rev-parse", "--verify", "-q", "HEAD^{commit}"]).stdout.strip()
    ref_sha = _git_ro(root, ["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"]).stdout.strip()
    check_head = bool(head_sha) and head_sha != ref_sha
    head = _committed_tree(root, "HEAD") if check_head else None
    links = {rel for entries in (tree, head or {}, index or {}) for rel, e in entries.items() if e[0] == "120000"}
    live = _live_symlinks(root, globs)
    if live is None:
        bad.add(f"(more than {_MAX_LIVE_SCAN} live entries to scan for symlinks)")
    real_root = os.path.realpath(root)
    bad.update(rel for rel in links | (live or set()) if _symlink_breaks_contract(root, real_root, rel, globs))
    baselines = {rel: e for rel, e in tree.items() if e[0] in ("100644", "100755") and _any_match(globs, rel)}
    for rel, entry in baselines.items():
        pinned = index is not None and index.get(rel) == entry \
            and (not check_head or (head is not None and head.get(rel) == entry))
        if not pinned or _live_regular_oid(root, rel, len(entry[1])) != entry[1]:
            bad.add(rel)
    return bad


def _index_entries(root: Path) -> Optional[dict[str, tuple[str, str]]]:
    """Live index entries (path -> ``(mode, oid)``) read with `ls-files --stage` (no refresh, no lock); a path
    with unmerged stages maps to `("unmerged", "")`; None when the index cannot be read."""
    proc = _git_ro(root, ["ls-files", "--stage", "-z"], timeout=60)
    if proc.returncode != 0:
        return None
    out: dict[str, tuple[str, str]] = {}
    for rec in proc.stdout.split("\0"):
        meta, sep, rel = rec.partition("\t")
        fields = meta.split(" ")
        if not sep or len(fields) != 3:
            continue
        out[rel] = (fields[0], fields[1]) if fields[2] == "0" and rel not in out else ("unmerged", "")
    return out


def _frozen_baseline_changes(root: Path, frozen: dict[str, list[str]], base_sha: Optional[str]) -> list[dict[str, Any]]:
    """Existing frozen baseline files modified or deleted since ``base_sha`` (committed or in the working tree).
    Baseline files absent from ``base_sha`` (``HEAD`` when no base) are new surfaces, not tampering."""
    if not frozen:
        return []
    status = _changed_status(root, base_sha)
    ref = base_sha or "HEAD"
    out: list[dict[str, Any]] = []
    for name, globs in frozen.items():
        hits = sorted({
            *(p for p, st in status.items()
              if _any_match(globs, p) and (st != "A" or _existed_at(root, ref, p))),
            *_committed_blob_mismatches(root, ref, globs),
        })
        if hits:
            out.append({"name": name, "baseline_paths": globs, "changed_files": hits})
    return out


def _merge_baseline_changes(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for group in groups:
        for item in group:
            cur = merged.setdefault(item["name"], {**item, "changed_files": []})
            cur["changed_files"] = sorted({*cur["changed_files"], *item["changed_files"]})
    return list(merged.values())


# ---------------------------------------------------------------------------
# Fail-closed `visual_diff` hook guard (decision d_708be9862999)
# ---------------------------------------------------------------------------
# A committed `visual_diff` command must stay byte-identical: proving that an edited shell command keeps its
# threshold is undecidable, so every edit is gate loosening. Threshold tightening is declared instead through
# the hook's numeric `max_diff` field, which may only stay equal or go down.


def _visual_hook_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any]) -> list[str]:
    """Ways ``live_hook`` weakens the committed `visual_diff` ``base_hook`` (empty when it does not)."""
    reasons: list[str] = []
    if base_hook.get("command") != live_hook.get("command"):
        reasons.append("edits its committed command (the command and any threshold inside it must stay "
                       "byte-identical; tighten through the numeric `max_diff` field instead)")
    live_visual = live_hook.get("kind") == "visual_diff"
    base_max, live_max = base_hook.get("max_diff"), live_hook.get("max_diff") if live_visual else None
    has_base, has_live = "max_diff" in base_hook, live_visual and "max_diff" in live_hook
    if has_live and not _valid_max_diff(live_max):
        reasons.append(f"sets `max_diff` to {live_max!r} (must be a finite non-negative number)")
    elif has_base and not has_live:
        reasons.append(f"removes its committed `max_diff` ({base_max!r})")
    elif has_live and not has_base:
        # The value reaches the committed command as FACTONIO_MAX_DIFF and may override a stricter default.
        reasons.append(f"adds `max_diff` ({live_max!r}) to a committed hook that had none "
                       "(cannot prove it tightens the committed bar)")
    elif has_base and _valid_max_diff(base_max) and live_max > base_max:
        reasons.append(f"raises `max_diff` from {base_max!r} to {live_max!r}")
    elif has_base and not _valid_max_diff(base_max):
        reasons.append(f"replaces a committed non-numeric `max_diff` ({base_max!r}) with {live_max!r}")
    base_frozen = _frozen_baseline_globs(base_hook)
    if base_frozen:
        live_frozen = _frozen_baseline_globs(live_hook) if live_visual else []
        if not live_frozen:
            reasons.append("no longer freezes its baseline (`frozen_baseline`/`baseline_paths` removed)")
        else:
            dropped = [g for g in base_frozen if g not in live_frozen]
            if dropped:
                reasons.append("drops frozen baseline glob(s) " + ", ".join(f"`{g}`" for g in dropped))
    return reasons


# ---------------------------------------------------------------------------
# Gate-loosening detection (read-only)
# ---------------------------------------------------------------------------


def _baseline_gates(root: Path, sha: str) -> Optional[dict[str, Any]]:
    """The effective hooks + Doctor commands committed at ``sha``, or None when no harness is committed there.

    Uses discovery's per-field fallback, so a committed harness.json without `hooks` (or `phases`) still
    inherits the required gates declared in the committed verify.md. The committed manifest is read raw (never
    schema-validated), so a v1 base (`schema_version: 1`, `invariant` hooks) is compared like any other."""
    json_proc = _git_ro(root, ["show", f"{sha}:{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME}"])
    manifest: Optional[dict[str, Any]] = None
    if json_proc.returncode == 0:
        try:
            loaded = json.loads(json_proc.stdout)
        except ValueError:
            loaded = None
        if isinstance(loaded, dict):
            manifest = loaded
    md_proc = _git_ro(root, ["show", f"{sha}:{HARNESS_DIR_NAME}/{VERIFY_MD_NAME}"])
    md_sections = split_sections(md_proc.stdout) if md_proc.returncode == 0 else None
    if manifest is None and md_sections is None:
        return None
    hooks, phases = effective_hooks_and_phases(manifest, md_sections)
    return {
        "source": HARNESS_JSON_NAME if manifest is not None else VERIFY_MD_NAME,
        "hooks": hooks,
        "doctor": list(phases.get("doctor") or []),
        "sensitivity_probes": (manifest or {}).get("sensitivity_probes"),
    }


def _gate_required_hook_findings(result: dict[str, Any], baseline_hooks: list[Any],
                                 live_by_name: dict[str, Any], short: str) -> None:
    seen: set[str] = set()
    for hook in baseline_hooks:
        name = str(hook.get("name") or "").strip()
        if not name or name in seen or hook.get("optional", False) is not False:
            continue
        seen.add(name)
        current = live_by_name.get(name)
        if current is None:
            result["removed_required_hooks"].append(name)
            result["findings"].append(f"Gate loosening: required hook {name!r} (required at {short}) was removed")
        elif current.get("optional", False) is not False:
            result["downgraded_hooks"].append(name)
            result["findings"].append(
                f"Gate loosening: required hook {name!r} was downgraded to optional (required at {short})"
            )


def _gate_doctor_findings(result: dict[str, Any], baseline_doctor: list[str], live_doctor: list[str],
                          short: str) -> None:
    live_doctor_set = {c.strip() for c in live_doctor}
    for cmd in baseline_doctor:
        if cmd.strip() not in live_doctor_set and cmd not in result["removed_doctor_commands"]:
            result["removed_doctor_commands"].append(cmd)
            result["findings"].append(f"Gate loosening: Doctor command `{cmd}` (present at {short}) was removed")


def _gate_visual_hook_findings(result: dict[str, Any], baseline_hooks: list[Any],
                               live_by_name: dict[str, Any], short: str) -> None:
    for hook in baseline_hooks:
        name = str(hook.get("name") or "").strip()
        if not name or hook.get("kind") != "visual_diff":
            continue
        current = live_by_name.get(name)
        reasons = _visual_hook_loosening(hook, current) if current is not None else []
        if reasons and name not in result["loosened_visual_hooks"]:
            result["loosened_visual_hooks"].append(name)
            result["findings"].extend(
                f"Gate loosening: visual_diff hook {name!r} {why} (vs {short})" for why in reasons
            )


def _formal_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any]) -> list[str]:
    """Ways ``live_hook`` weakens the committed `formal_spec` ``base_hook``: a kind change, a dropped `covers`
    glob, or a committed `trace_config` that is changed or removed."""
    if live_hook.get("kind") != "formal_spec":
        return [f"changes its kind from `formal_spec` to {live_hook.get('kind')!r}"]
    live_covers = {c.strip() for c in _str_list(live_hook.get("covers"))}
    dropped = [g for g in _str_list(base_hook.get("covers")) if g.strip() not in live_covers]
    reasons = ["drops covers glob(s) " + ", ".join(f"`{g}`" for g in dropped)] if dropped else []
    if "trace_config" in base_hook and live_hook.get("trace_config") != base_hook["trace_config"]:
        how = "removes" if "trace_config" not in live_hook else "changes"
        reasons.append(f"{how} its committed `trace_config` ({base_hook['trace_config']!r} -> "
                       f"{live_hook.get('trace_config')!r})")
    return reasons


def _gate_formal_hook_findings(result: dict[str, Any], baseline_hooks: list[Any],
                               live_by_name: dict[str, Any], short: str) -> None:
    """A committed `formal_spec` hook may not change kind, drop a `covers` glob or change / remove its
    `trace_config` (removal is a required-hook finding). Base hooks of other kinds, including v1 `invariant`
    hooks migrating to v2, are not compared."""
    _gate_kind_hook_findings(result, baseline_hooks, live_by_name, short, "formal_spec", _formal_loosening,
                             key="loosened_formal_hooks")


def _code_health_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any]) -> list[str]:
    """Ways ``live_hook`` weakens the committed `code_health` ``base_hook``: a kind change, or a committed
    `max_crap` / `max_clone_percent` that is removed, invalidated or raised (equal or lower is tightening)."""
    if live_hook.get("kind") != "code_health":
        return [f"changes its kind from `code_health` to {live_hook.get('kind')!r}"]
    reasons: list[str] = []
    for key, valid in (("max_crap", _valid_positive_number), ("max_clone_percent", _valid_percent)):
        base_v, live_v = base_hook.get(key), live_hook.get(key)
        if key not in base_hook:
            continue
        if key not in live_hook:
            reasons.append(f"removes its committed `{key}` ({base_v!r})")
        elif not valid(live_v) or (valid(base_v) and live_v > base_v):
            reasons.append(f"raises `{key}` from {base_v!r} to {live_v!r}")
    return reasons


def _gate_kind_hook_findings(result: dict[str, Any], baseline_hooks: list[Any], live_by_name: dict[str, Any],
                             short: str, kind: str, loosening: Callable[[dict[str, Any], dict[str, Any]], list[str]],
                             key: Optional[str] = None) -> None:
    """Record every committed ``kind`` hook that its live counterpart weakens (``loosening`` reasons)."""
    key = key or f"loosened_{kind}_hooks"
    for hook in baseline_hooks:
        name = str(hook.get("name") or "").strip()
        current = live_by_name.get(name)
        if not name or hook.get("kind") != kind or current is None:
            continue
        reasons = loosening(hook, current)
        if reasons and name not in result[key]:
            result[key].append(name)
            result["findings"].extend(f"Gate loosening: {kind} hook {name!r} {why} (vs {short})" for why in reasons)


def _gate_code_health_hook_findings(result: dict[str, Any], baseline_hooks: list[Any],
                                    live_by_name: dict[str, Any], short: str) -> None:
    _gate_kind_hook_findings(result, baseline_hooks, live_by_name, short, "code_health", _code_health_loosening)


def _threshold_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any], key: str,
                         valid: Callable[[Any], bool]) -> list[str]:
    """A committed floor ``key`` that the live hook removes, invalidates or lowers (equal or higher is tightening)."""
    if key not in base_hook:
        return []
    base_v, live_v = base_hook.get(key), live_hook.get(key)
    if key not in live_hook:
        return [f"removes its committed `{key}` ({base_v!r})"]
    if not valid(live_v) or (valid(base_v) and live_v < base_v):
        return [f"lowers `{key}` from {base_v!r} to {live_v!r}"]
    return []


def _mutation_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any]) -> list[str]:
    """Ways ``live_hook`` weakens the committed `mutation` ``base_hook``: a kind change, a lowered / removed /
    invalidated `min_kill_rate` or `max_mutants`, a changed or removed `manifest_path`, or a committed
    `changed_only: false` narrowed to `true` / omitted (the default scope is changed-only)."""
    if live_hook.get("kind") != "mutation":
        return [f"changes its kind from `mutation` to {live_hook.get('kind')!r}"]
    reasons = _threshold_loosening(base_hook, live_hook, "min_kill_rate", _valid_percent)
    reasons += _threshold_loosening(base_hook, live_hook, "max_mutants", _positive_int)
    if "manifest_path" in base_hook and live_hook.get("manifest_path") != base_hook["manifest_path"]:
        reasons.append(f"changes its committed `manifest_path` from {base_hook['manifest_path']!r} to "
                       f"{live_hook.get('manifest_path')!r}")
    if base_hook.get("changed_only") is False and live_hook.get("changed_only") is not False:
        reasons.append("narrows `changed_only` from false to changed files only")
    return reasons


def _gate_mutation_hook_findings(result: dict[str, Any], baseline_hooks: list[Any],
                                 live_by_name: dict[str, Any], short: str) -> None:
    _gate_kind_hook_findings(result, baseline_hooks, live_by_name, short, "mutation", _mutation_loosening)


def _probe_names(probes: Any) -> list[str]:
    items = probes if isinstance(probes, list) else []
    names = (str(p.get("name") or "").strip() for p in items if isinstance(p, dict))
    return list(dict.fromkeys(n for n in names if n))


def _gate_sensitivity_probe_findings(result: dict[str, Any], baseline_probes: Any, live_probes: Any,
                                     short: str) -> None:
    live = set(_probe_names(live_probes))
    for name in _probe_names(baseline_probes):
        if name not in live:
            result["removed_sensitivity_probes"].append(name)
            result["findings"].append(f"Gate loosening: sensitivity probe {name!r} (committed at {short}) was removed")


def detect_harness_gate_loosening(repo_path: str | Path, base_ref: Optional[str] = None) -> dict[str, Any]:
    """Strictly read-only: flag required hooks removed or downgraded to optional, dropped Doctor commands,
    committed `visual_diff` hooks whose command is edited, `max_diff` raised/removed/invalidated, or baseline
    unfrozen, committed `formal_spec` hooks whose kind changes or `covers` shrink, committed `code_health` hooks whose
    kind changes or whose `max_crap` / `max_clone_percent` is raised or removed, committed `mutation` hooks whose
    kind, `manifest_path` or `changed_only: false` scope changes or whose `min_kill_rate` / `max_mutants` is lowered
    or removed, removed committed `sensitivity_probes`, and frozen
    baseline files modified since ``base_ref`` (default ``HEAD``: working-tree edits only), comparing the live
    `.factonio/` with the harness committed at ``base_ref``. A committed schema v1 base (`invariant` hooks) is
    read as-is, so migrating it to v2 kinds is no loosening while dropped or downgraded gates still are."""
    root = Path(repo_path).expanduser()
    result = _unchecked_gate(base_ref)
    ref = _validate_ref(base_ref) if base_ref is not None else None
    if not _is_git_repo(root):
        if ref is not None:
            raise ValueError(f"base_ref {ref!r} given but {root} is not a git repository")
        result["reason"] = "not a git repository"
        return result
    sha = _resolve_commit(root, ref) if ref is not None else _head_commit(root)
    if ref is not None and not sha:
        raise ValueError(f"base_ref {ref!r} does not resolve to a commit in {root}")
    if not sha:
        result["reason"] = "no HEAD commit"
        return result
    result["base_commit"] = sha
    baseline = _baseline_gates(root, sha)
    live = discover_harness(root)
    live_hooks, live_doctor = live["hooks"], list(live["phases"].get("doctor") or [])
    if baseline is None:
        result["reason"] = f"no {HARNESS_DIR_NAME}/ harness committed at {sha[:12]}"
        # A first, not-yet-committed harness has no committed gates to compare, but its frozen baselines that
        # already exist at ``sha`` are still protected (`baseline_source: live`).
        if not any(_frozen_baseline_globs(h) for h in live_hooks
                   if isinstance(h, dict) and str(h.get("name") or "").strip()):
            return result
        baseline = {"source": "live", "hooks": [], "doctor": [], "sensitivity_probes": None}
    result["checked"] = True
    result["baseline_source"] = baseline["source"]

    live_by_name = {str(h.get("name") or "").strip(): h for h in live_hooks}
    short = sha[:12]
    _gate_required_hook_findings(result, baseline["hooks"], live_by_name, short)
    _gate_doctor_findings(result, baseline["doctor"], live_doctor, short)
    frozen: dict[str, list[str]] = {}
    _gate_visual_hook_findings(result, baseline["hooks"], live_by_name, short)
    _gate_formal_hook_findings(result, baseline["hooks"], live_by_name, short)
    _gate_code_health_hook_findings(result, baseline["hooks"], live_by_name, short)
    _gate_mutation_hook_findings(result, baseline["hooks"], live_by_name, short)
    _gate_sensitivity_probe_findings(result, baseline["sensitivity_probes"],
                                     (live["manifest"] or {}).get("sensitivity_probes"), short)
    # A live hook may freeze more files than the committed one (or be new): its existing baselines count too.
    frozen = _collect_frozen_globs(baseline["hooks"], live_hooks)
    result["visual_baseline_changes"] = _frozen_baseline_changes(root, frozen, sha)
    for change in result["visual_baseline_changes"]:
        files = ", ".join(change["changed_files"][:5])
        result["findings"].append(
            f"Gate loosening: frozen baseline of visual_diff hook {change['name']!r} was modified since {short}: {files}"
        )
    result["loosened"] = bool(result["findings"])
    return result


def _collect_frozen_globs(committed_hooks: Iterable[Any], live_hooks: Iterable[Any]) -> dict[str, list[str]]:
    """hook name -> frozen `baseline_paths` of the committed hooks unioned with the live ones."""
    frozen: dict[str, list[str]] = {}
    for hook in [*committed_hooks, *live_hooks]:
        name = str(hook.get("name") or "").strip() if isinstance(hook, dict) else ""
        globs = _frozen_baseline_globs(hook) if name else []
        if globs:
            frozen[name] = list(dict.fromkeys([*frozen.get(name, []), *globs]))
    return frozen


def _pre_execution_frozen_contract(root: Path, gate: dict[str, Any],
                                   live_hooks: list[Any]) -> tuple[Optional[str], dict[str, list[str]]]:
    """The base commit and effective frozen globs (committed union live) fixed before Doctor/hooks run."""
    sha = gate.get("base_commit")
    if not sha:
        return None, {}
    committed = _baseline_gates(root, sha)
    return sha, _collect_frozen_globs((committed or {}).get("hooks") or [], live_hooks)


def _frozen_contract_gate(root: Path, sha: str, frozen: dict[str, list[str]],
                          base_ref: Optional[str]) -> dict[str, Any]:
    """Re-check the pre-execution frozen contract after Doctor/hooks ran, whatever they did to `.factonio/`: a
    frozen hook removed or unfrozen meanwhile is flagged, and its baselines are still compared with ``sha``."""
    result = {**_unchecked_gate(base_ref), "checked": True, "base_commit": sha, "baseline_source": "pre-execution"}
    now = _collect_frozen_globs([], discover_harness(root)["hooks"])
    for name, globs in frozen.items():
        dropped = [g for g in globs if g not in now.get(name, [])]
        if dropped:
            result["loosened_visual_hooks"].append(name)
            result["findings"].append(
                f"Gate loosening: frozen visual_diff hook {name!r} was removed or unfrozen while Doctor/hooks ran "
                f"(baseline glob(s) {', '.join(f'`{g}`' for g in dropped)} no longer frozen)"
            )
    result["visual_baseline_changes"] = _frozen_baseline_changes(root, frozen, sha)
    for change in result["visual_baseline_changes"]:
        files = ", ".join(change["changed_files"][:5])
        result["findings"].append(
            f"Gate loosening: frozen baseline of visual_diff hook {change['name']!r} was modified since "
            f"{sha[:12]}: {files}"
        )
    result["loosened"] = bool(result["findings"])
    return result


# ---------------------------------------------------------------------------
# Commit-targeted `formal_spec` gate (read-only, used by the PR merge gate)
# ---------------------------------------------------------------------------


def _formal_spec_findings_at(root: Path, head: str, hook: dict[str, Any],
                             tree: Optional[dict[str, tuple[str, str]]], out: dict[str, Any]) -> None:
    name = str(hook.get("name") or "").strip()
    label = f"formal_spec {name!r}"
    present = {k: hook[k] for k in FORMAL_SPEC_META_KEYS if hook.get(k) is not None}
    try:
        meta = _validate_formal_spec_meta(present, label)
    except ValueError as exc:
        out["findings"].append(f"{label} at {head[:12]} has invalid metadata: {exc}")
        return
    covers, sync = meta["covers"], meta["sync_commit"]
    if tree is None:
        out["findings"].append(f"{label}: cannot read the tree at {head[:12]}")
        return
    for glob in covers:
        if not any(glob_matches(glob, rel) for rel in tree):
            out["dead_cover_globs"].append({"hook": name, "glob": glob})
            out["findings"].append(f"{label} covers glob `{glob}` matches no file at {head[:12]}")
    sync_sha = _resolve_commit(root, sync)
    if not sync_sha:
        out["unresolved_sync_commits"].append({"name": name, "sync_commit": sync})
        out["findings"].append(f"{label} sync_commit `{sync}` does not resolve to a commit")
        return
    proc = _git_ro(root, ["diff", "--name-only", "-z", "--no-renames", sync_sha, head], timeout=60)
    if proc.returncode != 0:
        out["findings"].append(f"{label}: cannot diff {sync_sha[:12]}..{head[:12]}")
        return
    hits = sorted(p for p in proc.stdout.split("\0") if p and _any_match(covers, p))
    if hits:
        out["stale_formal_specs"].append({"name": name, "sync_commit": sync_sha, "covers": covers,
                                          "changed_files": hits})
        out["findings"].append(f"Stale required {label}: covered file(s) changed since sync_commit "
                               f"{sync_sha[:12]}: {', '.join(hits[:5])}")


def _noncanonical_kind_findings(hooks: list[Any], head: str) -> list[str]:
    """Committed hooks whose `kind` is padded (e.g. ``" formal_spec "``): the exact-match gate selectors would
    silently skip them, so they block instead. Padded deprecated kinds are left to the schema deprecation path."""
    out: list[str] = []
    for hook in hooks:
        kind = hook.get("kind") if isinstance(hook, dict) else None
        if isinstance(kind, str) and kind != kind.strip() and kind.strip() not in DEPRECATED_HOOK_KINDS:
            out.append(f"hook {str(hook.get('name') or '')!r} at {head[:12]} has non-canonical kind {kind!r}")
    return out


def check_formal_specs_at_commit(repo_path: str | Path, commit_ref: str) -> dict[str, Any]:
    """Strictly read-only: whether the required `formal_spec` hooks committed at ``commit_ref`` are in sync with
    that commit (live `covers`, resolvable `sync_commit`, no covered file changed in `sync_commit..commit`).
    Reads only git objects (`_git_ro`), never the working tree or index; ``ValueError`` when the commit is unknown."""
    root = Path(repo_path).expanduser()
    ref = _validate_ref(commit_ref)
    if not _is_git_repo(root):
        raise ValueError(f"{root} is not a git repository")
    head = _resolve_commit(root, ref)
    if not head:
        raise ValueError(f"commit {ref!r} does not resolve to a commit in {root}")
    out: dict[str, Any] = {"checked": True, "ok": True, "blocking": False, "head_sha": head, "formal_specs": [],
                           "stale_formal_specs": [], "dead_cover_globs": [], "unresolved_sync_commits": [],
                           "findings": []}
    committed = _baseline_gates(root, head) or {"hooks": []}
    out["findings"].extend(_noncanonical_kind_findings(committed["hooks"], head))
    required = [h for h in committed["hooks"]
                if isinstance(h, dict) and h.get("kind") == "formal_spec" and h.get("optional") is not True]
    out["formal_specs"] = [str(h.get("name") or "") for h in required]
    tree = _committed_tree(root, head) if required else None
    for hook in required:
        _formal_spec_findings_at(root, head, hook, tree, out)
    out["blocking"] = bool(out["findings"])
    out["ok"] = not out["blocking"]
    return out


# ---------------------------------------------------------------------------
# Read-only drift audit
# ---------------------------------------------------------------------------


def _audit_base(root: Path, base_ref: Optional[str], manifest: Optional[dict[str, Any]]) -> tuple[Optional[str], str]:
    if base_ref:
        ref = _validate_ref(base_ref)
        sha = _resolve_commit(root, ref)
        if not sha:
            raise ValueError(f"base_ref {ref!r} does not resolve to a commit in {root}")
        return sha, "base_ref"
    recorded = (manifest or {}).get("base_commit")
    if isinstance(recorded, str) and recorded.strip():
        sha = _resolve_commit(root, recorded.strip())
        if sha:
            return sha, "harness.json base_commit"
    proc = _git_ro(root, ["log", "-1", "--format=%H", "--", HARNESS_DIR_NAME])
    sha = proc.stdout.strip()
    if proc.returncode == 0 and sha:
        return sha, f"last commit touching {HARNESS_DIR_NAME}/"
    return None, "none"


def _changed_files(
    root: Path, base_sha: Optional[str], *, include_harness_dir: bool = False, trust_filemode: bool = False,
    failed: Optional[list[str]] = None,
) -> list[str]:
    """Paths changed in ``base_sha..HEAD`` plus the working tree; ``trust_filemode`` forces `core.filemode=true` so
    an exec-bit flip is never hidden by a repository's `core.filemode=false`. Each failing git probe is appended
    to ``failed`` when given."""
    failures = failed if failed is not None else []
    changed: set[str] = set()
    filemode = ["-c", "core.filemode=true"] if trust_filemode else []
    if base_sha:
        proc = _git_ro(root, ["diff", "--name-only", "-z", "--no-renames", base_sha, "HEAD"], timeout=60)
        if proc.returncode == 0:
            changed.update(p for p in proc.stdout.split("\0") if p)
        else:
            failures.append("git diff")
    proc = _git_ro(root, [*filemode, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"],
                   timeout=60)
    if proc.returncode == 0:
        for rec in proc.stdout.split("\0"):
            if len(rec) > 3:
                changed.add(rec[3:])
    else:
        failures.append("git status")
    if include_harness_dir:
        return sorted(changed)
    return sorted(p for p in changed if not (p == HARNESS_DIR_NAME or p.startswith(HARNESS_DIR_NAME + "/")))


def audit_harness(
    repo_spec: str,
    *,
    base_ref: Optional[str] = None,
    record_trail: bool = True,
    tenant: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: str = "orchestrator",
) -> dict[str, Any]:
    """Read-only drift audit; with ``record_trail`` append one ``harness_audit`` row to ``trail.db``.

    The checkout itself is never written. Invalid input (``ValueError``) records nothing.
    """
    audit = _audit_harness(repo_spec, base_ref=base_ref)
    if record_trail:
        _record_harness_audit(audit, base_ref=base_ref, tenant=tenant, card_id=card_id, actor=actor)
    return audit


def _record_harness_audit(
    audit: dict[str, Any], *, base_ref: Optional[str],
    tenant: Optional[str], card_id: Optional[str], actor: Optional[str],
) -> None:
    from .trail import best_effort, record_transition

    classification = audit.get("drift_classification") or {}
    evidence = {
        "drifted": bool(audit.get("drifted")),
        "severity": audit.get("severity"),
        "drift_classification": classification.get("classification") if isinstance(classification, dict) else None,
        "base_ref": base_ref,
        "base_commit": audit.get("base_commit"),
        "head_commit": audit.get("head_commit"),
        "stale_invariants": len(audit.get("stale_invariants") or []),
        "manifest_errors": len(audit.get("manifest_errors") or []),
    }
    # Best-effort budget: a held trail.db lock skips the row instead of stalling a read-only audit.
    # record_transition maps a registered ``owner/repo`` to its slug and keeps anything else verbatim.
    with best_effort():
        record_transition(
            "harness_audit",
            tenant=tenant or "",
            repo_slug=str(audit.get("repo") or ""),
            phase="harness",
            card_id=card_id or "",
            actor=actor or "orchestrator",
            why=f"Harness audit: severity {audit.get('severity')}",
            evidence=evidence,
            result=str(audit.get("severity") or ""),
        )


def _audit_harness(repo_spec: str, *, base_ref: Optional[str] = None) -> dict[str, Any]:
    """Strictly read-only drift audit of the repo harness against the live repository."""
    target = _resolve_repo(repo_spec)
    root: Path = target["path"]
    info = discover_harness(root)
    result: dict[str, Any] = {
        "ok": True,
        "repo": target["repo"],
        "repo_path": str(root),
        "present": info["present"],
        "mode": info["mode"],
        "base_ref": base_ref,
        "base_commit": None,
        "base_source": None,
        "head_commit": None,
        "changed_files": [],
        "uncovered_changed_files": [],
        "stale_features": [],
        "stale_feature_details": [],
        "orphaned_globs": [],
        "orphaned_glob_details": [],
        "new_routes": [],
        "removed_routes": [],
        "new_cli_commands": [],
        "removed_cli_commands": [],
        "stale_invariants": [],
        "stale_formal_specs": [],
        "dead_cover_globs": [],
        "unresolved_sync_commits": [],
        "visual_baseline_changes": [],
        "warnings": [],
        "manifest_errors": [],
        "recommendations": [],
        "gate_loosening": _unchecked_gate(base_ref),
    }
    if not info["present"]:
        return _audit_missing_harness(result, root, base_ref, target["repo"])

    manifest = info["manifest"] if not info["manifest_error"] else None
    if info["manifest_error"]:
        result["manifest_errors"] = [info["manifest_error"]]
    elif manifest is not None:
        result["manifest_errors"] = _validate_manifest(manifest)
    result["manifest_errors"].extend(_verify_md_hook_errors(info))
    result["warnings"].extend(result["manifest_errors"])
    is_git = _is_git_repo(root)
    base_sha, base_source = _audit_resolve_base(result, root, base_ref, manifest, is_git)
    result["base_commit"] = base_sha
    result["base_source"] = base_source

    changed = _changed_files(root, base_sha) if is_git else []
    result["changed_files"] = changed
    _audit_feature_drift(result, manifest, changed)

    files, _ = _list_repo_files(root)
    dead = _dead_globs(manifest, files)
    result["orphaned_glob_details"] = dead
    result["orphaned_globs"] = sorted({d["glob"] for d in dead})

    _audit_surface_drift(result, root, manifest)

    formal = _audit_formal_invariants(
        root, info["hooks"], files=_invariant_files(root), harness_base=base_sha, harness_base_source=base_source,
        is_git=is_git,
    )
    result["formal_invariants"] = formal
    for key in ("stale_invariants", "stale_formal_specs", "dead_cover_globs", "unresolved_sync_commits"):
        result[key] = formal[key]
    if formal["manifest_errors"]:
        result["manifest_errors"].extend(formal["manifest_errors"])
        result["warnings"].extend(formal["manifest_errors"])

    recs: list[str] = result["recommendations"]
    _audit_doc_recommendations(result, recs)
    doc_drifted = any(
        result[k]
        for k in (
            "uncovered_changed_files", "stale_features", "orphaned_globs",
            "new_routes", "removed_routes", "new_cli_commands", "removed_cli_commands",
            "stale_invariants", "dead_cover_globs",
        )
    )
    if doc_drifted:
        recs.append(
            f"Refresh with `hermes factonio harness init {target['repo']} --force` (hooks are preserved) "
            "or edit .factonio/ by hand, then commit it so the audit baseline moves forward."
        )
    gate = _audit_gate(root, base_ref, base_sha, is_git, result["head_commit"])
    result["gate_loosening"] = gate
    if gate["loosened"]:
        result["warnings"].extend(gate["findings"])
        recs.append(_GATE_LOOSENING_RECOMMENDATION)
    if is_git:
        frozen = {str(h.get("name")): _frozen_baseline_globs(h) for h in info["hooks"] if _frozen_baseline_globs(h)}
        result["visual_baseline_changes"] = _merge_baseline_changes(
            list(gate.get("visual_baseline_changes") or []),
            _frozen_baseline_changes(root, frozen, _frozen_baseline_base(root, base_ref, base_sha)),
        )
    if result["visual_baseline_changes"]:
        recs.append(_FROZEN_BASELINE_RECOMMENDATION)
    if result["manifest_errors"]:
        recs.append(
            f"Repair the malformed {HARNESS_DIR_NAME}/ manifest or hooks ({len(result['manifest_errors'])} "
            f"error(s)); `hermes factonio harness check {target['repo']}` lists them."
        )
    drifted = (
        doc_drifted or gate["loosened"] or bool(result["manifest_errors"]) or bool(result["visual_baseline_changes"])
    )
    result["drifted"] = drifted
    result["severity"] = "stale" if drifted else "clean"
    classification = classify_harness_drift(result)
    result["drift_classification"] = classification
    if classification["classification"] != "clean":
        recs.append(f"Drift classification `{classification['classification']}`: {classification['recommended_action']}")
    return result


def _audit_missing_harness(result: dict[str, Any], root: Path, base_ref: Optional[str], repo: str) -> dict[str, Any]:
    gate = detect_harness_gate_loosening(root, base_ref) if _is_git_repo(root) else _unchecked_gate(base_ref)
    recs = [
        f"No {HARNESS_DIR_NAME}/{VERIFY_MD_NAME}: run `hermes factonio harness init {repo}` "
        "(or `factonio_bootstrap_verify` action=init) and commit the result."
    ]
    if gate["loosened"]:
        result["warnings"].extend(gate["findings"])
        recs.append(_GATE_LOOSENING_RECOMMENDATION)
    result.update(
        drifted=True,
        severity="missing",
        recommendations=recs,
        gate_loosening=gate,
        visual_baseline_changes=list(gate.get("visual_baseline_changes") or []),
    )
    result["drift_classification"] = classify_harness_drift(result)
    return result


def _audit_resolve_base(result: dict[str, Any], root: Path, base_ref: Optional[str],
                        manifest: Optional[dict[str, Any]], is_git: bool) -> tuple[Optional[str], Optional[str]]:
    if not is_git:
        result["warnings"].append("Not a git repository: change-based drift checks skipped")
        if base_ref:
            raise ValueError(f"base_ref {base_ref!r} given but {root} is not a git repository")
        return None, "none"
    base_sha, base_source = _audit_base(root, base_ref, manifest)
    result["head_commit"] = _head_commit(root)
    if base_sha is None:
        result["warnings"].append("No base commit found; only uncommitted changes are considered")
    return base_sha, base_source


def _audit_feature_drift(result: dict[str, Any], manifest: Optional[dict[str, Any]], changed: list[str]) -> None:
    raw_features = (manifest or {}).get("feature_map")
    features = [f for f in raw_features if isinstance(f, dict)] if isinstance(raw_features, list) else []
    all_globs = [p for f in features for p in _str_list(f.get("paths"))]
    source_changed = [p for p in changed if Path(p).suffix.lower() in SOURCE_EXTS]
    result["uncovered_changed_files"] = [p for p in source_changed if not _any_match(all_globs, p)]

    for feat in features:
        hits = [p for p in changed if _any_match(_str_list(feat.get("paths")), p)]
        if hits:
            result["stale_features"].append(str(feat.get("id")))
            result["stale_feature_details"].append(
                {"id": str(feat.get("id")), "surface": feat.get("surface"), "changed_files": hits}
            )


def _audit_surface_drift(result: dict[str, Any], root: Path, manifest: Optional[dict[str, Any]]) -> None:
    surfaces = (manifest or {}).get("discovered_surfaces")
    if (
        isinstance(surfaces, dict)
        and _is_str_list(surfaces.get("routes") or [])
        and _is_str_list(surfaces.get("cli_commands") or [])
    ):
        profile = detect_repo_profile(root)
        old_routes = set(_str_list(surfaces.get("routes")))
        old_cli = set(_str_list(surfaces.get("cli_commands")))
        live_routes, live_cli = set(profile["routes"]), set(profile["cli_commands"])
        result["new_routes"] = sorted(live_routes - old_routes)
        result["removed_routes"] = sorted(old_routes - live_routes)
        result["new_cli_commands"] = sorted(live_cli - old_cli)
        result["removed_cli_commands"] = sorted(old_cli - live_cli)
    else:
        result["warnings"].append("No harness.json discovered_surfaces baseline: route/CLI drift not computed")


def _audit_doc_recommendations(result: dict[str, Any], recs: list[str]) -> None:
    if result["uncovered_changed_files"]:
        recs.append(
            f"Add feature_map entries covering {len(result['uncovered_changed_files'])} changed source file(s): "
            + ", ".join(result["uncovered_changed_files"][:5])
        )
    if result["stale_features"]:
        recs.append(
            "Review Drive/Feature Map scenarios for changed feature(s): " + ", ".join(result["stale_features"])
        )
    if result["orphaned_globs"]:
        recs.append("Remove or fix dead feature_map globs: " + ", ".join(result["orphaned_globs"]))
    if result["new_routes"] or result["removed_routes"]:
        recs.append(
            "Update Drive HTTP probes (new: " + (", ".join(result["new_routes"]) or "-")
            + "; removed: " + (", ".join(result["removed_routes"]) or "-") + ")"
        )
    if result["new_cli_commands"] or result["removed_cli_commands"]:
        recs.append(
            "Update Drive CLI checks (new: " + (", ".join(result["new_cli_commands"]) or "-")
            + "; removed: " + (", ".join(result["removed_cli_commands"]) or "-") + ")"
        )
    if result["stale_invariants"]:
        recs.append(
            "Re-prove formal_spec hook(s) "
            + ", ".join(i["name"] for i in result["stale_invariants"])
            + " against their changed covered files, then bump `sync_commit` to the re-proven commit."
        )
    if result["dead_cover_globs"]:
        recs.append(
            "Fix or remove dead formal_spec `covers` globs: "
            + ", ".join(f"{d['hook']}:{d['glob']}" for d in result["dead_cover_globs"])
        )
    if result["unresolved_sync_commits"]:
        recs.append(
            "Point `sync_commit` at a commit reachable in this checkout (squash merges rewrite SHAs): "
            + ", ".join(u["name"] for u in result["unresolved_sync_commits"])
        )


def _audit_gate(root: Path, base_ref: Optional[str], base_sha: Optional[str], is_git: bool,
                head_commit: Optional[str]) -> dict[str, Any]:
    gate = detect_harness_gate_loosening(root, base_sha) if base_sha else _unchecked_gate(base_ref)
    tried = {base_sha}
    live_gate: Optional[dict[str, Any]] = None  # a `baseline_source: live` result compares no committed gates

    def committed(g: dict[str, Any]) -> bool:
        return bool(g["checked"]) and g.get("baseline_source") != "live"

    # A generated `base_commit` usually predates `.factonio/` itself: gate against the last committed harness,
    # but only then, so a pinned approved harness stays the bar for later commits that loosen it.
    for step in ("fallback", "head"):
        if committed(gate):
            break
        if gate["checked"] and live_gate is None:
            live_gate = gate
        if step == "fallback":
            nxt = _frozen_baseline_base(root, base_ref, base_sha) if is_git else None
        else:
            nxt = head_commit
        if nxt and nxt not in tried:
            tried.add(nxt)
            gate = detect_harness_gate_loosening(root, nxt)
    if live_gate is not None and live_gate is not gate:
        gate = _merge_gate(gate, live_gate) if gate["checked"] else live_gate
    return gate


_DRIFT_PRIORITY: tuple[str, ...] = ("product_regression", "harness_gap", "doc_drift")
_DRIFT_ACTIONS: dict[str, str] = {
    "clean": "No action: the harness matches the repository and every live gate that ran passed.",
    "doc_drift": (
        "Fix `.factonio/` (refresh with `hermes factonio harness init <repo> --force` or edit the Feature Map, "
        "Drive and Hooks by hand) and commit it; restore any removed or downgraded required gate."
    ),
    "harness_gap": (
        "Fix the harness helper or environment (a malformed `.factonio/harness.json`, Doctor prerequisites, hook "
        "command paths, timeouts) so the declared gates can run; do not edit product code or weaken gates to get green."
    ),
    "product_regression": (
        "Report a product bug (e.g. a scoped `[implement]` fix card); never edit `.factonio/` to paper over "
        "broken product behavior."
    ),
}
# Exit codes that mean "the gate could not run" (shell: not executable / command not found), not "the gate failed".
_ENV_EXIT_CODES = frozenset({126, 127})
_GATE_LOOSENING_RECOMMENDATION = (
    "Restore the removed or downgraded required gates in .factonio/ (hooks and Doctor commands); loosening a "
    "gate needs explicit spec authorization and a `factonio_log_decision` countersign."
)


_FROZEN_BASELINE_RECOMMENDATION = (
    "Restore the modified frozen visual baselines; regenerating a frozen baseline (or loosening a visual threshold) "
    "to turn a failing visual_diff green needs explicit spec/design approval and a `factonio_log_decision` countersign."
)


def _frozen_baseline_base(root: Path, base_ref: Optional[str], base_sha: Optional[str]) -> Optional[str]:
    """Audit baseline for frozen files: ``base_ref`` when given, else the last commit touching `.factonio/`
    (baselines committed together with the harness are the frozen bar), else the audit base."""
    if base_ref:
        return base_sha
    proc = _git_ro(root, ["log", "-1", "--format=%H", "--", HARNESS_DIR_NAME])
    sha = proc.stdout.strip()
    return sha if proc.returncode == 0 and sha else base_sha


# Every name list a gate-loosening result carries (`visual_baseline_changes` and `findings` merge separately).
_GATE_LIST_KEYS: tuple[str, ...] = (
    "removed_required_hooks", "downgraded_hooks", "removed_doctor_commands", "loosened_visual_hooks",
    "loosened_formal_hooks", "loosened_code_health_hooks", "loosened_mutation_hooks", "removed_sensitivity_probes",
)


def _unchecked_gate(base_ref: Optional[str]) -> dict[str, Any]:
    return {
        "checked": False, "loosened": False, "base_ref": base_ref, "base_commit": None, "baseline_source": None,
        **{key: [] for key in _GATE_LIST_KEYS}, "visual_baseline_changes": [], "findings": [],
    }


def _classify_audit_doc_drift(audit: dict[str, Any], reasons: dict[str, list[str]]) -> None:
    for key, label in (
        ("uncovered_changed_files", "changed source files outside every feature_map glob"),
        ("stale_features", "features whose files changed since the baseline"),
        ("orphaned_globs", "feature_map globs matching no files"),
        ("new_routes", "new HTTP routes"),
        ("removed_routes", "removed HTTP routes"),
        ("new_cli_commands", "new CLI commands"),
        ("removed_cli_commands", "removed CLI commands"),
    ):
        items = _str_list(audit.get(key))
        if items:
            reasons["doc_drift"].append(f"{len(items)} {label}: " + ", ".join(items[:5]))
    for key, label in (
        ("stale_invariants", "formal_spec hooks whose covered files changed since their sync_commit"),
        ("dead_cover_globs", "formal_spec covers globs matching no files"),
        ("visual_baseline_changes", "frozen visual_diff baselines modified"),
    ):
        items = [i for i in audit.get(key) or [] if isinstance(i, dict)]
        if items:
            names = sorted({str(i.get("name") or i.get("hook")) for i in items})
            reasons["doc_drift"].append(f"{len(items)} {label}: " + ", ".join(names[:5]))


def _classify_runtime_results(check: dict[str, Any], reasons: dict[str, list[str]]) -> None:
    doctor = _as_dict(check.get("doctor"))
    for r in doctor.get("results") or []:
        if isinstance(r, dict) and not r.get("ok"):
            why = "timed out" if r.get("timed_out") else f"exit {r.get('exit_code')}"
            reasons["harness_gap"].append(f"Doctor command `{_fmt_cmd(r.get('command'))}` failed ({why})")
    hook_results = _as_dict(check.get("hook_results"))
    for r in hook_results.get("results") or []:
        if not isinstance(r, dict) or r.get("ok"):
            continue
        name = r.get("name")
        kind = "optional" if r.get("optional") else "required"
        if r.get("timed_out") or r.get("exit_code") in _ENV_EXIT_CODES or r.get("exit_code") is None:
            why = "timed out" if r.get("timed_out") else f"could not run (exit {r.get('exit_code')})"
            reasons["harness_gap"].append(f"{kind.capitalize()} hook {name!r} {why}")
        elif kind == "required":
            reasons["product_regression"].append(f"Required hook {name!r} failed (exit {r.get('exit_code')})")
        # An optional hook that ran and failed is a disclosed limit, not a gate: it does not classify drift.


def classify_harness_drift(
    audit_result: Optional[dict[str, Any]], check_result: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    """Classify audit/check findings as `clean`, `doc_drift`, `harness_gap`, or `product_regression`.

    `doc_drift`: `.factonio/` no longer describes the repo (missing/stale harness, section errors, dead globs,
    stale formal invariants, loosened gates or tampered frozen baselines). `harness_gap`: the harness itself is
    broken or a gate could not run (malformed harness.json: invalid JSON, schema/`schema_version` errors or an
    unresolved `sync_commit`; Doctor failure, hook timeout or command-not-found). `product_regression`: a required hook ran and failed. Priority:
    product_regression > harness_gap > doc_drift > clean.
    """
    audit = audit_result if isinstance(audit_result, dict) else {}
    check = check_result if isinstance(check_result, dict) else {}
    reasons: dict[str, list[str]] = {k: [] for k in _DRIFT_PRIORITY}

    manifest_errors: list[str] = []
    for source in (audit, check):
        manifest_errors.extend(e for e in _str_list(source.get("manifest_errors")) if e not in manifest_errors)
    # check_result dicts built without `manifest_errors` still carry the `harness.json ...` error strings.
    manifest_errors.extend(
        e for e in _str_list(check.get("errors")) if e.startswith(f"{HARNESS_JSON_NAME} ") and e not in manifest_errors
    )
    reasons["harness_gap"].extend(
        f"Malformed {HARNESS_DIR_NAME}/{VERIFY_MD_NAME if e.startswith(VERIFY_MD_NAME + ' ') else HARNESS_JSON_NAME}: {e}"
        for e in manifest_errors
    )

    severity = audit.get("severity")
    if severity == "missing" or (check and check.get("present") is False):
        reasons["doc_drift"].append(f"No {HARNESS_DIR_NAME}/{VERIFY_MD_NAME}: the harness is missing")
    _classify_audit_doc_drift(audit, reasons)
    gate_findings: list[str] = []
    for source in (audit, check):
        gate = _as_dict(source.get("gate_loosening"))
        if gate.get("loosened"):
            gate_findings.extend(f for f in _str_list(gate.get("findings")) if f not in gate_findings)
    reasons["doc_drift"].extend(gate_findings)

    _classify_runtime_results(check, reasons)
    runtime_prefixes = ("Doctor command failed:", "Required hook ")
    for err in _str_list(check.get("errors")):
        if err.startswith(runtime_prefixes) or err in gate_findings or err in manifest_errors:
            continue
        if err not in reasons["doc_drift"]:
            reasons["doc_drift"].append(err)

    classifications = [k for k in _DRIFT_PRIORITY if reasons[k]]
    classification = classifications[0] if classifications else "clean"
    return {
        "classification": classification,
        "classifications": classifications,
        "reasons": [f"{k}: {msg}" for k in _DRIFT_PRIORITY for msg in reasons[k]],
        "recommended_action": _DRIFT_ACTIONS[classification],
    }
