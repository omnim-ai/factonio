#!/usr/bin/env python3
"""Differential mutation gate: mutate the changed code of manifest-covered Python files and require the
targeted tests to kill at least `min_kill_rate` percent of the mutants.

Pure stdlib (Python 3.12+). Operators (never inside annotations, nor the test and never-imported branch of an
`if TYPE_CHECKING:` / `if __name__ == "__main__":` guard of either polarity): comparisons (`==`/`!=`, `<`/`<=`,
`>`/`>=`, `in`/`not in`, `is`/`is not`), `and`/`or`, removing `not`, `True`/`False`, and `+`/`-`.

The manifest (`--manifest`, `FACTONIO_MUTATION_MANIFEST`, default `.factonio/mutation_manifest.json`) lists
`targets` (`{"path": "pkg/mod.py", "tests": ["tests.test_mod"]}`) plus defaults for `min_kill_rate`,
`max_mutants`, `workers` and `per_mutant_timeout_s`; `source_root` (a repo-relative directory, e.g. `src`) is put
on `PYTHONPATH` so `import <pkg>.mod` resolves inside the checkout, else `package_alias` names a symlink to `--root`
placed on `PYTHONPATH` so `import <alias>.mod` works from any checkout directory name.

Scope: with `changed_only` (default) only functions touched since `merge-base(FACTONIO_BASE_REF, HEAD)`
(default `HEAD`: working-tree edits) plus changed module-level lines and untracked target files are mutated, so
an empty intersection exits 0. `--all` mutates every target, `--files PATH...` the named targets. At most
`max_mutants` mutants are evaluated (an evenly spaced, deterministic sample).

Execution never writes to the repository: each mutant is a `mut_<id>.py` file in a temporary directory that a
temporary `sitecustomize.py` (`sys.meta_path` finder) loads in place of the target module, with
`PYTHONDONTWRITEBYTECODE=1` and `HERMES_DELEGATED_CHILD_CONTEXT` unset. The unmutated tests must pass first
(baseline preflight). A failing test run kills a mutant; exit 0 survives; exit 126/127 is an error (never a
kill) and a timeout is recorded separately (not a kill).

Exit 0 when the baseline passes, no mutant errored and the kill rate meets the floor (or nothing was mutated);
1 on a failed baseline or threshold; 2 on an invalid manifest / argument or a broken git scope (fail closed).
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

DEFAULT_MANIFEST = ".factonio/mutation_manifest.json"
ENV_ERROR_CODES = frozenset({126, 127})
_COMPARE_SWAPS: dict[type, type] = {
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
    ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
}
_BOOL_SWAPS: dict[type, type] = {ast.And: ast.Or, ast.Or: ast.And}
_BIN_SWAPS: dict[type, type] = {ast.Add: ast.Sub, ast.Sub: ast.Add}
_HUNK_HEADER = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
_PATH_FORBIDDEN_CHARS = frozenset("\\*?[]`\x00\n\r")
_MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_SITECUSTOMIZE = '''\
import importlib.abc
import importlib.machinery
import os
import sys

_TARGET = os.environ.get("FACTONIO_MUTANT_FILE")
_SOURCE = os.environ.get("FACTONIO_MUTANT_SOURCE")


class _MutantLoader(importlib.abc.Loader):
    def __init__(self, origin):
        self.origin = origin

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        with open(_SOURCE, encoding="utf-8") as fh:
            code = compile(fh.read(), self.origin, "exec")
        exec(code, module.__dict__)


class _MutantFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None or not spec.origin or os.path.realpath(spec.origin) != _TARGET:
            return None
        spec.loader = _MutantLoader(spec.origin)
        spec.cached = None
        return spec


if _TARGET and _SOURCE:
    sys.meta_path.insert(0, _MutantFinder())
'''


class ConfigError(RuntimeError):
    """An invalid manifest, argument or git scope (exit 2)."""


@dataclass(frozen=True)
class Site:
    """One mutation: the ``node``-th node of ``ast.walk`` order, operator slot ``slot``, described by ``op``."""

    node: int
    slot: int
    line: int
    op: str


# ---------------------------------------------------------------------------
# Pure AST core
# ---------------------------------------------------------------------------


def _guard_polarity(test: ast.expr) -> Optional[bool]:
    """True for `TYPE_CHECKING` / `x.TYPE_CHECKING` / `__name__ == "__main__"` (either operand order), False for
    `__name__ != "__main__"`, flipped by a leading `not`; None for every other test (ordinary runtime code)."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        inner = _guard_polarity(test.operand)
        return None if inner is None else not inner
    if isinstance(test, ast.Name) or (isinstance(test, ast.Attribute) and isinstance(test.value, ast.Name)):
        return True if getattr(test, "id", getattr(test, "attr", None)) == "TYPE_CHECKING" else None
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.NotEq))):
        return None
    operands = [test.left, test.comparators[0]]
    is_name = [isinstance(o, ast.Name) and o.id == "__name__" for o in operands]
    is_main = [isinstance(o, ast.Constant) and o.value == "__main__" for o in operands]
    if (is_name[0] and is_main[1]) or (is_main[0] and is_name[1]):
        return isinstance(test.ops[0], ast.Eq)
    return None


def _guard_skips(node: ast.AST) -> list[ast.AST]:
    """The test and the never-executed-at-import branch of a `TYPE_CHECKING` / `__main__` guard (else nothing)."""
    if not isinstance(node, ast.If):
        return []
    polarity = _guard_polarity(node.test)
    if polarity is None:
        return []
    return [node.test, *(node.body if polarity else node.orelse)]


def _skipped_ids(tree: ast.AST) -> set[int]:
    """``id()`` of every node inside an annotation or a guard's never-executed branch (never mutated)."""
    roots: list[ast.AST] = []
    for node in ast.walk(tree):
        roots += _guard_skips(node)
        if isinstance(node, ast.arg) and node.annotation is not None:
            roots.append(node.annotation)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns is not None:
            roots.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            roots.append(node.annotation)
    return {id(n) for root in roots for n in ast.walk(root)}


def _node_mutations(node: ast.AST) -> list[tuple[int, str]]:
    """``(slot, description)`` of every mutation one node supports."""
    if isinstance(node, ast.Compare):
        return [(i, f"{type(op).__name__}->{_COMPARE_SWAPS[type(op)].__name__}") for i, op in enumerate(node.ops)]
    if isinstance(node, ast.BoolOp):
        return [(0, f"{type(node.op).__name__}->{_BOOL_SWAPS[type(node.op)].__name__}")]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return [(0, "remove-Not")]
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return [(0, f"{node.value}->{not node.value}")]
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_SWAPS:
        return [(0, f"{type(node.op).__name__}->{_BIN_SWAPS[type(node.op)].__name__}")]
    return []


def collect_sites(tree: ast.AST) -> list[Site]:
    """Every mutation site of ``tree``, ordered by line (then ``ast.walk`` order): deterministic."""
    skipped = _skipped_ids(tree)
    sites: list[Site] = []
    for index, node in enumerate(ast.walk(tree)):
        if id(node) in skipped:
            continue
        line = getattr(node, "lineno", 0)
        sites.extend(Site(index, slot, line, op) for slot, op in _node_mutations(node))
    return sorted(sites, key=lambda s: (s.line, s.node, s.slot))


class _Unwrap(ast.NodeTransformer):
    """Replace one ``not x`` node with ``x``."""

    def __init__(self, target: ast.AST):
        self.target = target

    def visit_UnaryOp(self, node: ast.UnaryOp) -> ast.AST:
        return node.operand if node is self.target else self.generic_visit(node)


def _mutate_node(node: ast.AST, slot: int) -> None:
    if isinstance(node, ast.Compare):
        node.ops[slot] = _COMPARE_SWAPS[type(node.ops[slot])]()
    elif isinstance(node, ast.BoolOp):
        node.op = _BOOL_SWAPS[type(node.op)]()
    elif isinstance(node, ast.Constant):
        node.value = not node.value
    elif isinstance(node, ast.BinOp):
        node.op = _BIN_SWAPS[type(node.op)]()


def apply_mutation(source: str, site: Site) -> str:
    """``source`` with ``site`` applied, re-rendered by ``ast.unparse``."""
    tree = ast.parse(source)
    node = next(n for i, n in enumerate(ast.walk(tree)) if i == site.node)
    if isinstance(node, ast.UnaryOp):
        tree = _Unwrap(node).visit(tree)
    else:
        _mutate_node(node, site.slot)
    return ast.unparse(ast.fix_missing_locations(tree)) + "\n"


def function_ranges(tree: ast.AST) -> list[range]:
    """Line ranges of the outermost functions and methods, decorators included (nested functions belong to their
    parent)."""
    out: list[range] = []
    stack: list[ast.AST] = [tree]
    while stack:
        for child in ast.iter_child_nodes(stack.pop()):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                out.append(range(start, (child.end_lineno or child.lineno) + 1))
            else:
                stack.append(child)
    return sorted(out, key=lambda r: r.start)


def changed_target_lines(tree: ast.AST, changed: Optional[set[int]]) -> Optional[set[int]]:
    """The lines whose sites are in scope: every line of a function touching ``changed`` plus the changed lines
    themselves (module level); ``None`` (untracked or whole file) keeps every line."""
    if changed is None:
        return None
    scope = set(changed)
    for lines in function_ranges(tree):
        if changed.intersection(lines):
            scope.update(lines)
    return scope


def sites_in_scope(sites: Iterable[Site], scope: Optional[set[int]]) -> list[Site]:
    return [s for s in sites if scope is None or s.line in scope]


def _evenly_spaced(items: list[Any], count: int) -> list[Any]:
    return [items[(i * len(items)) // count] for i in range(count)]


def _target_groups(items: list[Any]) -> Optional[list[list[int]]]:
    """Item indices grouped by ``item["target"]["path"]`` in first-seen order; ``None`` for non-plan items."""
    groups: dict[str, list[int]] = {}
    for index, item in enumerate(items):
        target = item.get("target") if isinstance(item, dict) else None
        path = target.get("path") if isinstance(target, dict) else None
        if not isinstance(path, str):
            return None
        groups.setdefault(path, []).append(index)
    return list(groups.values())


def _group_quotas(sizes: list[int], budget: int) -> list[int]:
    """One slot per group plus the rest split by largest remainder on ``size - 1`` (needs ``budget < sum(sizes)``)."""
    spare, weight = budget - len(sizes), sum(sizes) - len(sizes)
    quotas = [1 + (spare * (size - 1)) // weight for size in sizes]
    by_remainder = sorted(range(len(sizes)), key=lambda g: (-((spare * (sizes[g] - 1)) % weight), g))
    for g in by_remainder[:budget - sum(quotas)]:
        quotas[g] += 1
    return quotas


def select_mutants(items: list[Any], max_mutants: int) -> list[Any]:
    """At most ``max_mutants`` items: all of them, or an evenly spaced deterministic sample. Mutation-plan
    items are stratified by target path so a small target is never stepped over by a huge one."""
    if len(items) <= max_mutants:
        return list(items)
    groups = _target_groups(items)
    if groups is None:
        return _evenly_spaced(items, max_mutants)
    if len(groups) >= max_mutants:
        return [items[group[0]] for group in _evenly_spaced(groups, max_mutants)]
    quotas = _group_quotas([len(group) for group in groups], max_mutants)
    chosen = sorted(i for group, quota in zip(groups, quotas, strict=True) for i in _evenly_spaced(group, quota))
    return [items[i] for i in chosen]


def hunk_lines(diff: str) -> set[int]:
    """New-side lines of one file's ``git diff -U0``; a deletion-only hunk (``+N,0``) keeps its surviving
    neighbours ``max(1, N)`` and ``N + 1`` so the function a statement was deleted from stays in scope."""
    out: set[int] = set()
    for start, count in _HUNK_HEADER.findall(diff):
        first = int(start)
        size = int(count) if count else 1
        out.update(range(first, first + size) if size else {max(1, first), first + 1})
    return out


def classify(exit_code: Optional[int], timed_out: bool) -> str:
    """``timed_out`` / ``error`` (126, 127 or no exit code) / ``survived`` (exit 0) / ``killed``."""
    if timed_out:
        return "timed_out"
    if exit_code is None or exit_code in ENV_ERROR_CODES:
        return "error"
    return "survived" if exit_code == 0 else "killed"


def compute_summary(statuses: Iterable[str], *, min_kill_rate: float, baseline_ok: bool) -> dict[str, Any]:
    """Counts, kill rate (killed / (killed + survived + timed_out), 100 when nothing ran) and the verdict.
    The unrounded rate decides; only the reported ``kill_rate`` is rounded."""
    counts = {key: 0 for key in ("killed", "survived", "timed_out", "error")}
    for status in statuses:
        counts[status] += 1
    total = counts["killed"] + counts["survived"] + counts["timed_out"]
    rate = 100.0 if total == 0 else 100.0 * counts["killed"] / total
    ok = baseline_ok and not counts["error"] and (total == 0 or rate >= min_kill_rate)
    return {**counts, "total": total, "kill_rate": round(rate, 2), "min_kill_rate": min_kill_rate, "ok": ok}


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _positive_int(value: Any, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ConfigError(f"{label} must be a positive integer; got {value!r}")
    return value


def _kill_rate(value: Any, label: str) -> float:
    bad = isinstance(value, bool) or not isinstance(value, (int, float))
    if bad or not math.isfinite(value) or not 0 <= value <= 100:
        raise ConfigError(f"{label} must be a finite number in [0, 100]; got {value!r}")
    return float(value)


def _repo_path(value: Any, label: str) -> str:
    """A canonical repo-relative POSIX `.py` path, exactly as `git diff --name-only` prints it: no leading/trailing
    `/`, backslash, empty, `.` or `..` segment, glob metacharacter, backtick, NUL or whitespace other than inner
    single spaces (mirrors `harness._validate_repo_file_path`)."""
    if not isinstance(value, str) or not value.endswith(".py") or value.startswith("/") or value.endswith("/"):
        raise ConfigError(f"{label} must be a repo-relative .py path; got {value!r}")
    bad_char = any(ch in _PATH_FORBIDDEN_CHARS or (ch.isspace() and ch != " ") for ch in value)
    bad_segment = any(seg in ("", ".", "..") or seg != seg.strip() or "  " in seg for seg in value.split("/"))
    if bad_char or bad_segment:
        raise ConfigError(f"{label} must be a canonical repo-relative POSIX path (no '.', '..' or empty segments, "
                          f"backslashes, glob characters or stray whitespace); got {value!r}")
    return value


def _target(raw: Any, idx: int, root: Path) -> dict[str, Any]:
    path, tests = (raw.get("path"), raw.get("tests")) if isinstance(raw, dict) else (None, None)
    path = _repo_path(path, f"targets[{idx}].path")
    if not (root / path).is_file():
        raise ConfigError(f"targets[{idx}].path {path!r} is not a file under {root}")
    if not isinstance(tests, list) or not tests or not all(isinstance(t, str) and _MODULE_NAME.fullmatch(t)
                                                          for t in tests):
        raise ConfigError(f"targets[{idx}].tests must be a non-empty list of dotted test module names")
    return {"path": path, "tests": list(tests)}


def _source_root(value: Any, root: Path) -> Optional[str]:
    """Optional `source_root`: an existing directory under ``root`` named by a canonical repo-relative path."""
    if value is None:
        return None
    bad = not isinstance(value, str) or not value or value.startswith("/") or value.endswith("/")
    bad = bad or any(seg in ("", ".", "..") or seg != seg.strip() for seg in str(value).split("/"))
    bad = bad or any(ch in _PATH_FORBIDDEN_CHARS or ch.isspace() for ch in str(value))
    if bad or not (root / value).is_dir() or (root / value).is_symlink():
        raise ConfigError(f"source_root must be an existing repo-relative directory; got {value!r}")
    return value


def load_manifest(path: Path, root: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read manifest {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ConfigError(f"manifest {path} must be an object with schema_version 1")
    targets = data.get("targets")
    if not isinstance(targets, list) or not targets:
        raise ConfigError(f"manifest {path} must declare a non-empty `targets` list")
    alias = data.get("package_alias")
    if alias is not None and not (isinstance(alias, str) and alias.isidentifier()):
        raise ConfigError(f"package_alias must be a Python identifier; got {alias!r}")
    return {
        "targets": [_target(raw, i, root) for i, raw in enumerate(targets)],
        "package_alias": alias,
        "source_root": _source_root(data.get("source_root"), root),
        "min_kill_rate": _kill_rate(data.get("min_kill_rate", 80), "min_kill_rate"),
        "max_mutants": _positive_int(data.get("max_mutants", 50), "max_mutants"),
        "workers": _positive_int(data.get("workers", 4), "workers"),
        "timeout": _positive_int(data.get("per_mutant_timeout_s", 60), "per_mutant_timeout_s"),
    }


def _env_value(name: str, parse: Any) -> Any:
    raw = os.environ.get(name)
    if raw in (None, ""):
        return None
    try:
        return parse(raw)
    except ValueError as exc:
        raise ConfigError(f"{name}={raw!r} is not a valid number") from exc


def resolve_settings(args: argparse.Namespace, manifest: dict[str, Any]) -> dict[str, Any]:
    """Flag > `FACTONIO_*` environment > manifest, every value re-validated."""
    picks = {
        "min_kill_rate": (args.min_kill_rate, _env_value("FACTONIO_MIN_KILL_RATE", float), _kill_rate),
        "max_mutants": (args.max_mutants, _env_value("FACTONIO_MAX_MUTANTS", int), _positive_int),
        "workers": (args.workers, None, _positive_int),
        "timeout": (args.timeout, None, _positive_int),
    }
    out = dict(manifest)
    for key, (flag, env, check) in picks.items():
        value = next((v for v in (flag, env) if v is not None), manifest[key])
        out[key] = check(value, key)
    return out


# ---------------------------------------------------------------------------
# Git scope (read-only)
# ---------------------------------------------------------------------------


def _git(root: Path, *args: str) -> str:
    try:
        proc = subprocess.run(["git", "--no-optional-locks", *args], cwd=root, capture_output=True, text=True,
                              timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ConfigError(f"git {args[0]} could not run: {exc}") from exc
    if proc.returncode != 0:
        raise ConfigError(f"git {' '.join(args)} failed (exit {proc.returncode}): {proc.stderr.strip()[-300:]}")
    return proc.stdout


def changed_lines(root: Path, base: str, paths: Iterable[str]) -> dict[str, Optional[set[int]]]:
    """Changed new-side lines of ``paths`` since ``merge-base(base, HEAD)``; an untracked path maps to None."""
    if not base or base.startswith("-"):
        raise ConfigError(f"base ref must be non-empty and must not start with '-': {base!r}")
    wanted = set(paths)
    merge_base = _git(root, "merge-base", base, "HEAD").strip()
    touched = set(_git(root, "diff", "--name-only", "-z", "--diff-filter=ACMR", merge_base, "--").split("\0"))
    scope: dict[str, Optional[set[int]]] = {}
    for rel in sorted(wanted & touched):
        diff = _git(root, "--literal-pathspecs", "diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames",
                    merge_base, "--", rel)
        if hunk_lines(diff):
            scope[rel] = hunk_lines(diff)
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    scope.update({rel: None for rel in untracked if rel in wanted})
    return scope


# ---------------------------------------------------------------------------
# Execution (temporary overlay, never the repository)
# ---------------------------------------------------------------------------


def build_overlay(tmp: Path, root: Path, alias: Optional[str]) -> None:
    (tmp / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
    if alias:
        (tmp / alias).symlink_to(root, target_is_directory=True)


def mutant_env(tmp: Path, target: Optional[Path] = None, mutant: Optional[Path] = None, *,
               source_dir: Optional[Path] = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("FACTONIO_MUTANT_")}
    env.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    source = str(source_dir) if source_dir is not None else None
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(tmp), source, env.get("PYTHONPATH")) if p)
    if target is not None and mutant is not None:
        env.update(FACTONIO_MUTANT_FILE=os.path.realpath(target), FACTONIO_MUTANT_SOURCE=str(mutant))
    return env


def unittest_command(tests: list[str], *, failfast: bool) -> list[str]:
    return [sys.executable, "-m", "unittest", *(["-f"] if failfast else []), *tests]


def run_target_tests(cmd: list[str], root: Path, env: dict[str, str], timeout: int) -> dict[str, Any]:
    """Run one test command in its own process group (killed whole on timeout); output is discarded."""
    started = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return {"exit_code": 127, "timed_out": False, "duration_s": 0.0}
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    return {"exit_code": None if timed_out else proc.returncode, "timed_out": timed_out,
            "duration_s": round(time.monotonic() - started, 3)}


def plan_mutants(root: Path, targets: list[dict[str, Any]],
                 scope: Optional[dict[str, Optional[set[int]]]]) -> list[dict[str, Any]]:
    """Every in-scope mutant of ``targets`` (``scope`` None: whole files) in manifest then site order."""
    planned: list[dict[str, Any]] = []
    for target in targets:
        if scope is not None and target["path"] not in scope:
            continue
        source = (root / target["path"]).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=target["path"])
        lines = changed_target_lines(tree, None if scope is None else scope[target["path"]])
        planned += [{"target": target, "source": source, "site": s} for s in sites_in_scope(collect_sites(tree), lines)]
    return planned


def run_baseline(root: Path, tmp: Path, targets: list[dict[str, Any]], timeout: int, *,
                 source_dir: Optional[Path] = None) -> dict[str, Any]:
    """Unmutated preflight: every distinct test command must pass before any mutant runs."""
    commands = list(dict.fromkeys(tuple(t["tests"]) for t in targets))
    results = [{"tests": list(tests), **run_target_tests(unittest_command(list(tests), failfast=False), root,
                                                          mutant_env(tmp, source_dir=source_dir), timeout * 10)}
               for tests in commands]
    return {"ok": all(r["exit_code"] == 0 for r in results), "results": results}


def evaluate_mutant(root: Path, tmp: Path, ident: int, item: dict[str, Any], timeout: int, *,
                    source_dir: Optional[Path] = None) -> dict[str, Any]:
    site: Site = item["site"]
    mutant = tmp / f"mut_{ident}.py"
    mutant.write_text(apply_mutation(item["source"], site), encoding="utf-8")
    env = mutant_env(tmp, root / item["target"]["path"], mutant, source_dir=source_dir)
    res = run_target_tests(unittest_command(item["target"]["tests"], failfast=True), root, env, timeout)
    mutant.unlink()
    return {"id": ident, "path": item["target"]["path"], "line": site.line, "op": site.op,
            "status": classify(res["exit_code"], res["timed_out"]), **res}


def _scope(args: argparse.Namespace, root: Path, paths: list[str]) -> Optional[dict[str, Optional[set[int]]]]:
    if args.files:
        wanted = {_repo_path(Path(os.path.relpath((root / f).resolve(), root)).as_posix(), f"--files {f!r}")
                  for f in args.files}
        unknown = sorted(wanted - set(paths))
        if unknown:
            raise ConfigError(f"--files {unknown!r} are not mutation manifest targets")
        return {rel: None for rel in sorted(wanted)}
    return None if args.all else changed_lines(root, args.base, paths)


def run(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.root).resolve()
    manifest_path = Path(args.manifest) if Path(args.manifest).is_absolute() else root / args.manifest
    settings = resolve_settings(args, load_manifest(manifest_path, root))
    scope = _scope(args, root, [t["path"] for t in settings["targets"]])
    selected = select_mutants(plan_mutants(root, settings["targets"], scope), settings["max_mutants"])
    report: dict[str, Any] = {"base": None if (args.all or args.files) else args.base, "manifest": str(manifest_path),
                              "files": sorted({m["target"]["path"] for m in selected}), "baseline": None,
                              "mutants": []}
    with tempfile.TemporaryDirectory(prefix="factonio-mutation-") as scratch:
        tmp = Path(scratch)
        source_dir = root / settings["source_root"] if settings["source_root"] else None
        build_overlay(tmp, root, None if source_dir else settings["package_alias"])
        targets = list({m["target"]["path"]: m["target"] for m in selected}.values())
        report["baseline"] = run_baseline(root, tmp, targets, settings["timeout"], source_dir=source_dir) \
            if selected else {"ok": True, "results": []}
        if report["baseline"]["ok"] and selected:
            with ThreadPoolExecutor(max_workers=settings["workers"]) as pool:
                report["mutants"] = list(pool.map(lambda pair: evaluate_mutant(root, tmp, pair[0], pair[1],
                                                                               settings["timeout"],
                                                                               source_dir=source_dir),
                                                  enumerate(selected)))
    report["summary"] = compute_summary((m["status"] for m in report["mutants"]),
                                        min_kill_rate=settings["min_kill_rate"], baseline_ok=report["baseline"]["ok"])
    report["ok"] = report["summary"]["ok"]
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[list[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Differential mutation testing gate (stdlib AST mutator).")
    parser.add_argument("--root", default=".")
    parser.add_argument("--manifest", default=os.environ.get("FACTONIO_MUTATION_MANIFEST") or DEFAULT_MANIFEST)
    parser.add_argument("--base", default=os.environ.get("FACTONIO_BASE_REF") or "HEAD")
    parser.add_argument("--min-kill-rate", type=float, default=None)
    parser.add_argument("--max-mutants", type=int, default=None)
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--timeout", type=int, default=None, help="per-mutant timeout in seconds")
    parser.add_argument("--all", action="store_true", default=os.environ.get("FACTONIO_CHANGED_ONLY") == "0",
                        help="mutate every manifest target instead of the changed functions")
    parser.add_argument("--files", nargs="+", default=None, metavar="PATH", help="mutate these manifest targets")
    parser.add_argument("--json", action="store_true")
    return parser.parse_args(argv)


def _text(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [f"mutation: {s['killed']}/{s['total']} killed ({s['kill_rate']}%, floor {s['min_kill_rate']:g}%), "
             f"{s['timed_out']} timed out, {s['error']} error(s) across {len(report['files'])} file(s)"]
    if not report["baseline"]["ok"]:
        lines.append("FAIL baseline: the unmutated tests do not pass; no mutant was evaluated")
    lines += [f"{m['status'].upper()} {m['path']}:{m['line']} {m['op']}" for m in report["mutants"]
              if m["status"] != "killed"]
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    try:
        report = run(args)
    except (ConfigError, SyntaxError, OSError) as exc:
        print(f"mutation: cannot run: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True) if args.json else _text(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
