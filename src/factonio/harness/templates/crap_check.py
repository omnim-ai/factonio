#!/usr/bin/env python3
"""Changed-function CRAP gate from a native linter's SARIF complexity plus a coverage file (standalone, stdlib only).

Materialized by `hermes factonio harness init` as `.factonio/crap_check.py` for the Top-4 stack starters.

Usage:
    python3 .factonio/crap_check.py --complexity <sarif> [--coverage-json <coverage.py json> | --lcov <lcov.info>]
                                    --out <report.json> [--root .] [--base REF] [--max-crap N] [--all]

Complexity comes from SARIF 2.1.0 results of one of the drivers in ``DRIVERS`` (other rule ids are ignored).
A function spans ``startLine..endLine`` when the region has ``endLine > startLine``. Otherwise (tools reporting a
start line only) a ``.py`` file read inside ``--root`` is parsed with ``ast``: the one ``def`` / ``async def`` whose
``def``, decorator or decorator ``@`` line is the start line spans its first decorator's opening ``@`` (where
coverage.py measures a decorated ``def``) through its last line. Every other span (non-Python, unreadable, unparsable
or no unique match) is the heuristic: to the line before the next reported start in the same file, or to the end of
the file. Each report entry records its ``span_source`` (``ast`` or ``heuristic``). Coverage is covered / measured
lines inside the span (coverage.py ``executed_lines`` / ``missing_lines`` or lcov ``DA:<line>,<hits>``); a measured
file with no measured line in the span is ``1.0``, an unmeasured file (or a missing coverage file) ``null``.

CRAP = CC^2 * (1 - coverage)^3 + CC (``CC`` without coverage); a function violates when its unrounded CRAP exceeds
``--max-crap`` (the report rounds to 2 decimals only where that keeps the comparison).
Scope: functions whose span touches a line changed since ``merge-base(--base, HEAD)`` plus untracked files in
whole; ``--all`` checks every function. ``--base`` defaults to ``FACTONIO_BASE_REF`` (else ``HEAD``),
``--max-crap`` to ``FACTONIO_MAX_CRAP`` (else 10), and ``--all`` is on when ``FACTONIO_CHANGED_ONLY=0``.

``--out`` receives a Factonio ``code_health`` report. Exit 0 when healthy, 1 on a violation, 2 on a usage, scope or
parse error (nothing is written). Read-only towards git (every probe uses ``--no-optional-locks``).
"""

from __future__ import annotations

import argparse
import ast
import bisect
import io
import json
import math
import operator
import os
import re
import stat
import subprocess
import sys
import tempfile
import tokenize
import warnings
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import unquote, urlparse

# SARIF ``tool.driver.name`` -> (complexity rule id, message regex capturing the complexity).
DRIVERS: Dict[str, Tuple[str, "re.Pattern[str]"]] = {
    "ruff": ("C901", re.compile(r"is too complex \((\d+) >")),
    "oxlint": ("eslint(complexity)", re.compile(r"has a complexity of (\d+)")),
    "golangci-lint": ("gocyclo", re.compile(r"cyclomatic complexity (\d+) of")),
    "clippy": ("clippy::cognitive_complexity", re.compile(r"cognitive complexity of \((\d+)/")),
}
_NAME_RE = re.compile(r"`([^`]+)`")
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
_DA_RE = re.compile(r"([1-9][0-9]*),([0-9]+)(?:,.*)?")
# Standard lcov tags allowed (and ignored) inside an ``SF:`` .. ``end_of_record`` block besides ``DA:``.
_LCOV_RECORD_TAGS = frozenset({"VER", "FN", "FNDA", "FNF", "FNH", "FNL", "FNA", "BRDA", "BRF", "BRH", "LF", "LH",
                               "MCDC"})
LineCoverage = Dict[int, bool]
Scope = Optional[Dict[str, Optional[Set[int]]]]
Span = Tuple[int, int]
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


# --- pure core -------------------------------------------------------------------------------------------------

def crap(cc: int, coverage: Optional[float]) -> float:
    """CRAP score; the static floor ``cc`` when coverage is unknown."""
    return float(cc) if coverage is None else cc * cc * (1 - coverage) ** 3 + cc


def _require(value: Any, kind: type, label: str) -> Any:
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool):
        raise ValueError(f"malformed SARIF: {label} must be a {kind.__name__}")
    return value


def _line(value: Any, label: str) -> int:
    if _require(value, int, label) < 1:
        raise ValueError(f"malformed SARIF: {label} must be >= 1")
    return int(value)


def _result(result: Any, rule: str, pattern: "re.Pattern[str]") -> Dict[str, Any]:
    text = _require(_require(result.get("message"), dict, "result.message").get("text"), str, "message.text")
    match = pattern.search(text)
    if match is None:
        raise ValueError(f"{rule} message does not state a complexity: {text[:200]!r}")
    locations = _require(result.get("locations"), list, "result.locations")
    physical = _require(_require(locations[0] if locations else None, dict, "locations[0]").get(
        "physicalLocation"), dict, "physicalLocation")
    uri = _require(_require(physical.get("artifactLocation"), dict, "artifactLocation").get("uri"), str, "uri")
    region = _require(physical.get("region"), dict, "region")
    start = _line(region.get("startLine"), "region.startLine")
    end = None if region.get("endLine") is None else _line(region.get("endLine"), "region.endLine")
    name = _NAME_RE.search(text)
    return {"uri": uri, "start": start, "end": end, "function": name.group(1) if name else f"line {start}",
            "complexity": int(match.group(1))}


def _run_results(run: Any) -> List[Dict[str, Any]]:
    tool = _require(_require(run, dict, "run").get("tool"), dict, "run.tool")
    driver = _require(_require(tool.get("driver"), dict, "tool.driver").get("name"), str, "driver.name")
    if driver not in DRIVERS:
        raise ValueError(f"unknown SARIF driver {driver[:100]!r} (known: {', '.join(sorted(DRIVERS))})")
    rule, pattern = DRIVERS[driver]
    results = _require(run.get("results", []), list, "run.results")
    return [_result(r, rule, pattern) for r in results if _require(r, dict, "result").get("ruleId") == rule]


def complexity_results(doc: Any) -> List[Dict[str, Any]]:
    """``{uri, start, end, function, complexity}`` of every complexity result; `ValueError` when malformed."""
    if _require(doc, dict, "document").get("version") != "2.1.0":
        raise ValueError("malformed SARIF: version must be 2.1.0")
    return [entry for run in _require(doc.get("runs"), list, "runs") for entry in _run_results(run)]


def function_spans(regions: Sequence[Tuple[int, Optional[int]]], line_count: int) -> List[Tuple[int, int]]:
    """Inclusive ``(first, last)`` line span of each ``(startLine, endLine)`` region of one file, in input order."""
    starts = sorted({start for start, _ in regions})
    spans: List[Tuple[int, int]] = []
    for start, end in regions:
        later = bisect.bisect_right(starts, start)
        if end is not None and end > start:
            spans.append((start, end))
        elif later < len(starts):
            spans.append((start, starts[later] - 1))
        else:
            spans.append((start, max(line_count, start)))
    return spans


def start_line_only(result: Mapping[str, Any]) -> bool:
    """Whether a complexity result lacks an exact span (no ``endLine`` past its ``startLine``)."""
    return result["end"] is None or result["end"] <= result["start"]


def decorator_at_positions(source: bytes) -> List[Tuple[int, int]]:
    """``(row, col)`` of every ``@`` token of ``source`` in token order; ``[]`` when it does not tokenize."""
    try:
        return [token.start for token in tokenize.tokenize(io.BytesIO(source).readline)
                if token.exact_type == tokenize.AT]
    except (tokenize.TokenError, SyntaxError, ValueError):
        return []


def _opening_at_line(decorator: ast.expr, ats: Sequence[Tuple[int, int]]) -> int:
    # Only whitespace, comments and "(" separate a decorator's "@" from its expression, so its "@" is the last one
    # before the expression start; on that ASCII-only prefix ast byte and tokenize character columns agree.
    index = bisect.bisect_left(ats, (decorator.lineno, decorator.col_offset)) - 1
    return ats[index][0] if index >= 0 else decorator.lineno


def python_function_spans(tree: ast.AST, ats: Sequence[Tuple[int, int]] = ()) -> Dict[int, Span]:
    """Inclusive span of each ``def`` / ``async def`` in ``tree`` keyed by its ``def`` line and decorator lines; a
    decorated function starts at its first decorator's opening ``@`` (from `decorator_at_positions` ``ats``, else the
    decorator expression line). A line claimed by several functions maps to nothing."""
    claims: Dict[int, List[Span]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            lines = {node.lineno}
            for decorator in node.decorator_list:
                lines.update((decorator.lineno, _opening_at_line(decorator, ats)))
            span = (min(lines), node.end_lineno or node.lineno)
            for line in lines:
                claims.setdefault(line, []).append(span)
    return {line: spans[0] for line, spans in claims.items() if len(spans) == 1}


def python_source_spans(source: bytes) -> Dict[int, Span]:
    """`python_function_spans` of ``source``; ``{}`` when it does not parse."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return {}
    return python_function_spans(tree, decorator_at_positions(source))


def _coverage_lines(value: Any, label: str) -> List[int]:
    lines = _require(value, list, label)
    if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in lines):
        raise ValueError(f"malformed coverage.py JSON: {label} must list line numbers")
    return lines


def coverage_py_lines(doc: Any) -> Dict[str, LineCoverage]:
    """``{file key: {line: covered}}`` of a coverage.py JSON report; `ValueError` when malformed."""
    if not isinstance(doc, dict) or not isinstance(doc.get("files"), dict):
        raise ValueError("malformed coverage.py JSON: expected an object with a 'files' object")
    out: Dict[str, LineCoverage] = {}
    for name, info in doc["files"].items():
        if not isinstance(info, dict):
            raise ValueError("malformed coverage.py JSON: each file entry must be an object")
        lines = dict.fromkeys(_coverage_lines(info.get("missing_lines"), "missing_lines"), False)
        lines.update(dict.fromkeys(_coverage_lines(info.get("executed_lines"), "executed_lines"), True))
        out[name] = lines
    return out


def lcov_lines(text: str) -> Dict[str, LineCoverage]:
    """``{SF path: {line: hits > 0}}`` of an lcov tracefile; `ValueError` unless it is a sequence of complete
    ``SF:`` .. ``end_of_record`` records holding ``DA:`` and standard tags (``TN:`` and blank lines anywhere)."""
    if "\0" in text:
        raise ValueError("malformed lcov: NUL byte")
    out: Dict[str, LineCoverage] = {}
    current: Optional[LineCoverage] = None
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        tag, colon, value = line.partition(":")
        match = _DA_RE.fullmatch(value) if colon and tag == "DA" else None
        if not line or (colon and tag == "TN"):
            continue
        if current is None and colon and tag == "SF" and value:
            current = out.setdefault(value, {})
        elif current is not None and line == "end_of_record":
            current = None
        elif current is not None and match is not None:
            covered = current.get(int(match.group(1)), False) or int(match.group(2)) > 0
            current[int(match.group(1))] = covered
        elif current is None or not colon or tag not in _LCOV_RECORD_TAGS:
            raise ValueError(f"malformed lcov line {number}: {line[:100]!r}")
    if current is not None:
        raise ValueError("malformed lcov: the last SF: record lacks end_of_record")
    if not out:
        raise ValueError("malformed lcov: no SF: record")
    return out


def function_coverage(span: Tuple[int, int], lines: Optional[LineCoverage]) -> Optional[float]:
    """Covered / measured lines inside ``span`` (``None`` for an unmeasured file, ``1.0`` when none is measured)."""
    if lines is None:
        return None
    measured = [covered for line, covered in lines.items() if span[0] <= line <= span[1]]
    return sum(measured) / len(measured) if measured else 1.0


def hunk_lines(diff: str) -> Set[int]:
    """New-side line numbers touched by one file's ``git diff -U0``; a deletion-only hunk (``+N,0``) marks both
    surviving neighbours ``N`` and ``N + 1`` so the function a statement was deleted from stays in scope."""
    lines: Set[int] = set()
    for start, count in _HUNK_RE.findall(diff):
        first, n = int(start), 1 if count == "" else int(count)
        lines.update(range(first, first + n) if n else (max(1, first), first + 1))
    return lines


def normalize_path(raw: str, roots: Sequence[str]) -> Optional[str]:
    """Root-relative POSIX path of ``raw`` (relative to the root, or absolute), ``None`` outside every root."""
    for root in roots:
        rel = os.path.relpath(os.path.normpath(os.path.join(root, raw)), root)
        if rel != os.curdir and rel.split(os.sep)[0] != os.pardir:
            return Path(rel).as_posix()
    return None


def sarif_uri_path(uri: str) -> str:
    """Filesystem path of a SARIF artifact URI (``file://`` absolute or a relative reference)."""
    return unquote(urlparse(uri).path) if uri.startswith("file:") else unquote(uri)


def _in_scope(path: str, span: Tuple[int, int], scope: Scope) -> bool:
    if scope is None:
        return True
    if path not in scope:
        return False
    changed = scope[path]
    return changed is None or any(span[0] <= line <= span[1] for line in changed)


def shown_crap(raw: float, max_crap: float) -> float:
    """``raw`` rounded to 2 decimals for the report, unless rounding would flip ``raw > max_crap``."""
    rounded = round(raw, 2)
    return rounded if (rounded > max_crap) == (raw > max_crap) else raw


def build_report(results: Sequence[Dict[str, Any]], coverage: Mapping[str, LineCoverage],
                 line_counts: Mapping[str, int], scope: Scope, base: Optional[str],
                 max_crap: float, ast_spans: Optional[Mapping[str, Mapping[int, Span]]] = None) -> Dict[str, Any]:
    """A ``code_health`` report for root-relative ``results`` (each with a ``path``); ``ast_spans`` maps a path to
    its `python_function_spans`, which replace the heuristic span of a `start_line_only` result."""
    by_path: Dict[str, List[Dict[str, Any]]] = {}
    for result in results:
        by_path.setdefault(result["path"], []).append(result)
    checked: List[Dict[str, Any]] = []
    violations: List[Dict[str, Any]] = []
    for path, items in by_path.items():
        exact = (ast_spans or {}).get(path, {})
        spans = function_spans([(r["start"], r["end"]) for r in items], line_counts.get(path, 0))
        for index, heuristic in enumerate(spans):  # `zip(..., strict=True)` needs Python 3.10
            result = items[index]
            found = exact.get(result["start"]) if start_line_only(result) else None
            span = heuristic if found is None else found
            if _in_scope(path, span, scope):
                cov = function_coverage(span, coverage.get(path))
                raw = crap(result["complexity"], cov)
                entry = {"path": path, "function": result["function"], "line": result["start"],
                         "complexity": result["complexity"], "coverage": None if cov is None else round(cov, 4),
                         "crap": shown_crap(raw, max_crap), "span_source": "heuristic" if found is None else "ast"}
                checked.append(entry)
                if raw > max_crap:
                    violations.append(entry)
    checked.sort(key=operator.itemgetter("path", "line", "function"))
    violations.sort(key=operator.itemgetter("path", "line", "function"))
    return {"base": base, "files": sorted({e["path"] for e in checked}), "checked": checked,
            "violations": violations, "exempt": [], "errors": [], "dry": {"ran": False, "ok": True, "files": 0},
            "ok": not violations}


# --- thin shell ------------------------------------------------------------------------------------------------

def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(["git", "--no-optional-locks", *args], cwd=root, capture_output=True, text=True,
                          timeout=120)
    if proc.returncode != 0:
        raise ValueError(f"git {' '.join(args)} failed (exit {proc.returncode}): {proc.stderr.strip()[-500:]}")
    return proc.stdout


def changed_lines(root: Path, base: str) -> Dict[str, Optional[Set[int]]]:
    """Lines changed since ``merge-base(base, HEAD)`` per root-relative path; an untracked file maps to ``None``."""
    if not base or base.startswith("-"):
        raise ValueError(f"base ref must be non-empty and not start with '-': {base!r}")
    merge_base = _git(root, "merge-base", base, "HEAD").strip()
    names = _git(root, "diff", "--name-only", "--relative", "-z", "--diff-filter=ACMR", merge_base, "--")
    changed: Dict[str, Optional[Set[int]]] = {}
    for rel in filter(None, names.split("\0")):
        changed[rel] = hunk_lines(_git(root, "--literal-pathspecs", "diff", "-U0", "--no-renames", "--no-color",
                                       "--no-ext-diff", merge_base, "--", rel))
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    return {**changed, **{rel: None for rel in untracked if rel}}


def _read_json(path: Path, label: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"malformed {label} {path}: {str(exc)[:200]}") from None


def load_coverage(args: argparse.Namespace, roots: Sequence[str]) -> Dict[str, LineCoverage]:
    """Coverage keyed by root-relative path; ``{}`` without a coverage file or when the named file is missing."""
    named = args.coverage_json or args.lcov
    if not named:
        return {}
    path = Path(named)
    try:
        raw = coverage_py_lines(_read_json(path, "coverage.py JSON")) if args.coverage_json else lcov_lines(
            path.read_bytes().decode("utf-8"))
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError as exc:
        raise ValueError(f"malformed lcov {path}: {exc.reason} at byte {exc.start}") from None
    out: Dict[str, LineCoverage] = {}
    for name, lines in raw.items():
        rel = normalize_path(name, roots)
        if rel is not None:
            out.setdefault(rel, {}).update(lines)
    return out


def read_inside(root: Path, rel: str) -> Optional[bytes]:
    """Bytes of the regular file ``rel`` whose resolved path stays inside the resolved ``root``, else ``None``."""
    real_root = os.path.realpath(root)
    real = os.path.realpath(os.path.join(real_root, rel))
    if os.path.commonpath([real_root, real]) != real_root:
        return None
    try:
        with os.fdopen(os.open(real, _READ_FLAGS), "rb") as handle:
            return handle.read() if stat.S_ISREG(os.fstat(handle.fileno()).st_mode) else None
    except OSError:
        return None


def _write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _max_crap(text: str) -> float:
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"must be a finite number >= 0: {text!r}")
    return value


def parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Changed-function CRAP from SARIF complexity plus coverage.")
    parser.add_argument("--complexity", required=True, help="SARIF 2.1.0 complexity results")
    coverage = parser.add_mutually_exclusive_group()
    coverage.add_argument("--coverage-json", help="coverage.py JSON report")
    coverage.add_argument("--lcov", help="lcov tracefile")
    parser.add_argument("--out", required=True, help="code_health JSON report to write")
    parser.add_argument("--root", default=".")
    parser.add_argument("--base", default=os.environ.get("FACTONIO_BASE_REF") or "HEAD")
    parser.add_argument("--max-crap", type=_max_crap, default=os.environ.get("FACTONIO_MAX_CRAP") or "10")
    parser.add_argument("--all", action="store_true", default=os.environ.get("FACTONIO_CHANGED_ONLY") == "0",
                        help="check every function instead of the changed ones")
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> Dict[str, Any]:
    root = Path(args.root)
    if not root.is_dir():
        raise ValueError(f"--root {args.root!r} is not a directory")
    roots = [os.path.abspath(root), os.path.realpath(root)]
    results = []
    for result in complexity_results(_read_json(Path(args.complexity), "SARIF")):
        path = normalize_path(sarif_uri_path(result["uri"]), roots)
        if path is not None:
            results.append({**result, "path": path})
    coverage = load_coverage(args, roots)
    scope = None if args.all else changed_lines(root, args.base)
    sources = {path: read_inside(root, path) for path in {r["path"] for r in results}}
    line_counts = {path: len(data.splitlines()) if data is not None else 0 for path, data in sources.items()}
    parse = {r["path"] for r in results if r["path"].endswith(".py") and start_line_only(r)}
    ast_spans = {path: python_source_spans(data) for path, data in sources.items() if path in parse and data is not None}
    return build_report(results, coverage, line_counts, scope, None if args.all else args.base, args.max_crap,
                        ast_spans)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    try:
        report = run(args)
        _write_atomic(Path(args.out), json.dumps(report, indent=2, sort_keys=True) + "\n")
    except (ValueError, OSError, RecursionError, subprocess.SubprocessError) as exc:
        print(f"crap_check: error: {exc}", file=sys.stderr)
        return 2
    print(f"crap_check: {len(report['checked'])} function(s) in {len(report['files'])} file(s) checked, "
          f"{len(report['violations'])} violation(s) (max_crap {args.max_crap:g}, base {report['base'] or 'all'})")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
