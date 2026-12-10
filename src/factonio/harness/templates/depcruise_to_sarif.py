#!/usr/bin/env python3
"""dependency-cruiser JSON -> SARIF 2.1.0 converter (standalone, stdlib only).

Materialized by `hermes factonio harness init` as `.factonio/depcruise_to_sarif.py`.

Usage:
    npx depcruise --output-type json src > build/factonio/depcruise.json
    python3 .factonio/depcruise_to_sarif.py build/factonio/depcruise.json build/factonio/architecture-js.sarif

Both paths are relative to ``--root`` (default ``.``) and must stay inside it; no path component may be a symlink.
Each ``summary.violations`` entry becomes one result: ``error`` / ``warn`` / ``info`` map to SARIF ``error`` /
``warning`` / ``note``; ``ignore`` (a known violation under ``--ignore-known``) becomes a suppressed ``accepted``
result. Locations are percent-encoded relative URI references; messages keep the raw paths.
``depcruise --output-type json`` exits 0 even with error violations, so this converter is the gate.

Exit 0 when no ``error`` violation remains, 1 when one does (the SARIF is still written), 2 on an unreadable,
invalid, duplicate-key or ``NaN`` input, an unknown severity, a missing ``summary.violations`` array, or an output
path outside the root / through a symlink (nothing is written). The output is byte-identical for the same input and
written atomically with mode ``0o600``.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import urllib.parse
from typing import Any, Dict, List, Optional, Sequence, Tuple

MAX_INPUT_BYTES = 64 * 1024 * 1024
LEVELS = {"error": "error", "warn": "warning", "info": "note", "ignore": "note"}
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW


# --- pure core -------------------------------------------------------------------------------------------------

def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-standard JSON constant {name}")


def _unique_object(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    doc: Dict[str, Any] = {}
    for key, value in pairs:
        if key in doc:
            raise ValueError(f"duplicate key {key[:80]!r}")
        doc[key] = value
    return doc


def parse_document(data: bytes) -> Any:
    """The strictly decoded JSON in ``data``; `ValueError` for invalid UTF-8/JSON, duplicate keys or ``NaN``."""
    try:
        return json.loads(data.decode("utf-8"), parse_constant=_reject_constant, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"input is not valid JSON: {str(exc)[:200]}") from None


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{what} must be a non-empty string without NUL bytes")
    return value


def _object(value: Any, what: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object")
    return value


def _list(value: Any, what: str) -> List[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{what} must be an array")
    return value


def rule_comments(summary: Dict[str, Any]) -> Dict[str, str]:
    """``{rule name: comment}`` from ``summary.ruleSetUsed.forbidden`` (absent rule set: no comments)."""
    used = _object(summary.get("ruleSetUsed", {}), "summary.ruleSetUsed")
    comments: Dict[str, str] = {}
    for rule in _list(used.get("forbidden", []), "summary.ruleSetUsed.forbidden"):
        rule = _object(rule, "summary.ruleSetUsed.forbidden[]")
        if "comment" in rule:
            comments[_text(rule.get("name"), "forbidden rule name")] = _text(rule["comment"], "forbidden rule comment")
    return comments


def _cycle_path(violation: Dict[str, Any], origin: str) -> str:
    names = [origin]
    for step in _list(violation.get("cycle", []), "violation cycle"):
        names.append(_text(step.get("name") if isinstance(step, dict) else step, "violation cycle step"))
    return " -> ".join(names)


def _severity(rule: Dict[str, Any]) -> str:
    severity = rule.get("severity")
    if not isinstance(severity, str) or severity not in LEVELS:
        raise ValueError(f"unknown violation severity {str(severity)[:40]!r} (expected one of {', '.join(LEVELS)})")
    return severity


def _message(violation: Dict[str, Any], origin: str, comment: Optional[str]) -> str:
    target = violation.get("to", "")
    if not isinstance(target, str) or "\0" in target:
        raise ValueError("violation to must be a string without NUL bytes")
    message = f"{origin} -> {target}" if target and target != origin else origin
    if violation.get("type") == "cycle":
        message += f" (cycle: {_cycle_path(violation, origin)})"
    return message if comment is None else f"{message}: {comment}"


def _result(violation: Any, comments: Dict[str, str]) -> Dict[str, Any]:
    violation = _object(violation, "summary.violations[]")
    rule = _object(violation.get("rule"), "violation rule")
    name, severity = _text(rule.get("name"), "violation rule name"), _severity(rule)
    origin = _text(violation.get("from"), "violation from")
    result: Dict[str, Any] = {
        "ruleId": name, "level": LEVELS[severity],
        "message": {"text": _message(violation, origin, comments.get(name))},
        "locations": [{"physicalLocation": {"artifactLocation": {"uri": urllib.parse.quote(origin, safe="/")}}}]}
    if severity == "ignore":
        result["suppressions"] = [{"kind": "external", "status": "accepted",
                                   "justification": "known violation (dependency-cruiser --ignore-known)"}]
    return result


def _sort_key(result: Dict[str, Any]) -> Tuple[str, str, str, str]:
    uri = result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
    return (result["ruleId"], uri, result["message"]["text"], result["level"])


def _rules(results: List[Dict[str, Any]], comments: Dict[str, str]) -> List[Dict[str, Any]]:
    rules: List[Dict[str, Any]] = []
    for name in sorted({result["ruleId"] for result in results}):
        rule: Dict[str, Any] = {"id": name}
        if name in comments:
            rule["shortDescription"] = {"text": comments[name]}
        rules.append(rule)
    return rules


def _is_error(result: Dict[str, Any]) -> bool:
    return result["level"] == "error" and "suppressions" not in result


def to_sarif(doc: Any) -> Tuple[Dict[str, Any], int]:
    """The SARIF log for a ``depcruise --output-type json`` document and its unsuppressed ``error`` count;
    `ValueError` for any malformed input."""
    summary = _object(_object(doc, "input").get("summary"), "summary")
    violations = _list(summary.get("violations"), "summary.violations")
    comments = rule_comments(summary)
    results = sorted((_result(violation, comments) for violation in violations), key=_sort_key)
    driver = {"name": "dependency-cruiser", "informationUri": "https://github.com/sverweij/dependency-cruiser",
              "rules": _rules(results, comments)}
    sarif = {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
             "runs": [{"tool": {"driver": driver}, "results": results}]}
    return sarif, sum(map(_is_error, results))


def render(sarif: Dict[str, Any]) -> bytes:
    return (json.dumps(sarif, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


# --- thin shell ------------------------------------------------------------------------------------------------

def confine(root: str, raw: str) -> List[str]:
    """The path components of ``raw`` (root-relative unless absolute) beneath ``root``; `ValueError` when it
    leaves the root or names the root itself."""
    if not raw or "\0" in raw:
        raise ValueError("path must be non-empty without NUL bytes")
    for base in dict.fromkeys((os.path.realpath(root), os.path.abspath(root))):
        rel = os.path.relpath(os.path.normpath(os.path.join(base, raw)), base)
        parts = rel.split(os.sep)
        if parts[0] not in (os.pardir, os.curdir):
            return parts
    raise ValueError(f"{raw!r} is outside the root {root!r}")


def _open_parent(root: str, parts: List[str]) -> int:
    """A directory fd for the parent of ``parts``, opened component by component without following symlinks."""
    fd = os.open(os.path.realpath(root), _DIR_FLAGS)
    for part in parts[:-1]:
        try:
            child = os.open(part, _DIR_FLAGS, dir_fd=fd)
        finally:
            os.close(fd)
        fd = child
    return fd


def read_input(root: str, raw: str) -> bytes:
    """The bytes of a regular, non-symlink file of at most 64 MiB inside the root."""
    parts = confine(root, raw)
    parent = _open_parent(root, parts)
    try:
        fd = os.open(parts[-1], os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError(f"{raw} must be a regular file")
        data = handle.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError(f"{raw} exceeds {MAX_INPUT_BYTES} bytes")
    return data


def _refuse_non_regular(parent: int, name: str, raw: str) -> None:
    try:
        mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        raise ValueError(f"{raw} must be a regular non-symlink file when it exists")


def write_output(root: str, raw: str, data: bytes) -> None:
    """Atomically replace ``raw`` (inside the root, existing parent) with ``data``, mode ``0o600``."""
    parts = confine(root, raw)
    parent = _open_parent(root, parts)
    tmp = f".{parts[-1]}.{os.getpid()}.tmp"
    try:
        _refuse_non_regular(parent, parts[-1], raw)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, parts[-1], src_dir_fd=parent, dst_dir_fd=parent)
        except BaseException:
            os.unlink(tmp, dir_fd=parent)
            raise
    finally:
        os.close(parent)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Convert dependency-cruiser JSON output into SARIF 2.1.0.")
    parser.add_argument("input", help="root-relative `depcruise --output-type json` file")
    parser.add_argument("output", help="root-relative SARIF file to write (parent must exist)")
    parser.add_argument("--root", default=".")
    args = parser.parse_args(argv)
    try:
        sarif, errors = to_sarif(parse_document(read_input(args.root, args.input)))
        write_output(args.root, args.output, render(sarif))
    except (ValueError, OSError) as exc:
        print(f"depcruise_to_sarif: error: {exc}", file=sys.stderr)
        return 2
    total = len(sarif["runs"][0]["results"])
    print(f"depcruise_to_sarif: {args.output}: {total} result(s), {errors} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
