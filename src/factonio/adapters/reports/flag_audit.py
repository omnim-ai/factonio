"""Feature-flag audit Report Parser (``flag_audit``, report ``schema_version`` 1): lifecycle metrics recomputed from the
raw ``flags`` and ``undeclared_references`` items (tool-computed totals are never trusted). A flag is stale when its
status is ``stale`` / ``expired`` or its ``expires_at`` precedes the report's ``as_of`` while it is still referenced
(``references_count`` absent or positive); unreferenced when ``references_count`` is ``0``. The optional
``dynamic_references`` list names lookups whose key the scanner could not resolve. Unknown keys are ignored and every
other deviation fails closed."""

from __future__ import annotations

import datetime
import re
from typing import Any, NamedTuple, Optional

from ...foundation.ports import ReportParseError, ReportSummary, ReportThreshold
from .common import MAX_REPORT_BYTES, Findings, decode_report, decode_text, line_number, optional, require, source_path

SCHEMA_VERSION = 1
STATUSES: tuple[str, ...] = ("active", "permanent", "stale", "expired")
RETIRED_STATUSES = frozenset({"stale", "expired"})
LIVE_STATUSES = frozenset({"active", "permanent"})
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# A rooted (`/`, `\\`) or drive-prefixed path, a `..` segment, or a control character.
_NON_RELATIVE = re.compile(r"^[/\\]|^[A-Za-z]:|(?:^|[/\\])\.\.(?:[/\\]|$)|[\x00-\x1f\x7f]")


class _Flag(NamedTuple):
    key: str
    status: str
    owner: Optional[str]
    expires_at: Optional[str]
    references_count: Optional[int]
    has_default: Optional[bool]
    tested_on: Optional[bool]
    tested_off: Optional[bool]


def _text(value: Any, what: str) -> str:
    """A non-blank, NUL-free string."""
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ReportParseError(f"{what} must be a non-blank string without NUL")
    return value


def _date(value: Any, what: str) -> str:
    """A ``YYYY-MM-DD`` calendar date string (ISO strings then compare lexicographically)."""
    text = require(value, str, what)
    if not _DATE.fullmatch(text):
        raise ReportParseError(f"{what} must be a YYYY-MM-DD date")
    try:
        datetime.date.fromisoformat(text)
    except ValueError:
        raise ReportParseError(f"{what} must be a valid calendar date") from None
    return text


def _owner(entry: dict[str, Any]) -> Optional[str]:
    owner = optional(entry, "owner", str, "flag_audit flag")
    if owner is not None and "\0" in owner:
        raise ReportParseError("flag_audit flag.owner must not contain NUL")
    return owner


def _references(entry: dict[str, Any]) -> Optional[int]:
    count = optional(entry, "references_count", int, "flag_audit flag")
    if count is not None and count < 0:
        raise ReportParseError("flag_audit flag.references_count must be a non-negative integer")
    return count


def _flag(entry: Any) -> _Flag:
    entry = require(entry, dict, "flag_audit flag")
    status = require(entry.get("status"), str, "flag_audit flag.status")
    if status not in STATUSES:
        raise ReportParseError(f"flag_audit flag.status must be one of {', '.join(STATUSES)}")
    expires_at = _date(entry["expires_at"], "flag_audit flag.expires_at") if "expires_at" in entry else None
    bools = (optional(entry, key, bool, "flag_audit flag") for key in ("has_default", "tested_on", "tested_off"))
    return _Flag(_text(entry.get("key"), "flag_audit flag.key"), status, _owner(entry), expires_at,
                 _references(entry), *bools)


def _flags(doc: dict[str, Any]) -> list[_Flag]:
    flags = [_flag(entry) for entry in require(doc.get("flags"), list, "flag_audit flags")]
    keys = [flag.key for flag in flags]
    if len(set(keys)) != len(keys):
        raise ReportParseError("flag_audit flags must not repeat a key")
    return flags


def _as_of(doc: dict[str, Any], flags: list[_Flag]) -> Optional[str]:
    as_of = _date(doc["as_of"], "flag_audit as_of") if "as_of" in doc else None
    if as_of is None and any(flag.expires_at is not None for flag in flags):
        raise ReportParseError("flag_audit as_of is required when a flag declares expires_at")
    return as_of


def _undeclared(entry: Any) -> tuple[str, str, Optional[int]]:
    entry = require(entry, dict, "flag_audit undeclared reference")
    return (_text(entry.get("key"), "flag_audit undeclared reference key"),
            source_path(entry.get("file"), "flag_audit undeclared reference file"),
            line_number(optional(entry, "line", int, "flag_audit undeclared reference"),
                        "flag_audit undeclared reference line"))


def _relative_path(value: Any, what: str) -> str:
    path = source_path(value, what)
    if _NON_RELATIVE.search(path):
        raise ReportParseError(f"{what} must be a relative path without a root, drive, '..' or control characters")
    return path


def _dynamic(entry: Any) -> tuple[str, Optional[int], Optional[str]]:
    entry = require(entry, dict, "flag_audit dynamic reference")
    expression = optional(entry, "expression", str, "flag_audit dynamic reference")
    if expression is not None and "\0" in expression:
        raise ReportParseError("flag_audit dynamic reference.expression must not contain NUL")
    return (_relative_path(entry.get("file"), "flag_audit dynamic reference file"),
            line_number(optional(entry, "line", int, "flag_audit dynamic reference"),
                        "flag_audit dynamic reference line"), expression)


def _dynamic_references(doc: dict[str, Any]) -> list[tuple[str, Optional[int], Optional[str]]]:
    """The optional ``dynamic_references`` (``[]`` when absent; an explicit ``null`` fails closed)."""
    if "dynamic_references" not in doc:
        return []
    return [_dynamic(entry) for entry in require(doc["dynamic_references"], list, "flag_audit dynamic_references")]


def _stale_reason(flag: _Flag, as_of: Optional[str]) -> Optional[str]:
    """Why a still-referenced ``flag`` is stale, else ``None``."""
    if flag.references_count == 0:
        return None
    if flag.status in RETIRED_STATUSES:
        return f"is {flag.status}"
    if flag.expires_at is not None and as_of is not None and flag.expires_at < as_of:
        return f"expired on {flag.expires_at} (as of {as_of})"
    return None


def _flag_errors(flag: _Flag, as_of: Optional[str]) -> list[tuple[str, str]]:
    """The ``(rule, message)`` error findings of one flag."""
    out: list[tuple[str, str]] = []
    stale = _stale_reason(flag, as_of)
    if stale is not None:
        out.append(("stale_flag", f"flag {flag.key} {stale} but still referenced"))
    if flag.owner is None or not flag.owner.strip():
        out.append(("missing_owner", f"flag {flag.key} has no owner"))
    if flag.has_default is not True:
        out.append(("missing_default", f"flag {flag.key} declares no default"))
    return out


def _untested(flag: _Flag) -> bool:
    return flag.status in LIVE_STATUSES and not (flag.tested_on is True and flag.tested_off is True)


def _unreferenced_message(flag: _Flag) -> str:
    if flag.status in RETIRED_STATUSES:
        return f"flag {flag.key} is {flag.status} and unreferenced: remove it from the registry"
    return f"flag {flag.key} is {flag.status} but never referenced"


def _dynamic_message(expression: Optional[str]) -> str:
    if expression is None or not expression.strip():
        return "dynamic flag lookup cannot be audited"
    return f"dynamic flag lookup `{expression}` cannot be audited"


def _error_counts(findings: Findings, flags: list[_Flag], as_of: Optional[str]) -> dict[str, int]:
    """Adds every per-flag error finding; the count per rule."""
    counts = {"stale_flag": 0, "missing_owner": 0, "missing_default": 0}
    for flag in flags:
        for rule, message in _flag_errors(flag, as_of):
            counts[rule] += 1
            findings.add(rule, "error", message)
    return counts


def _warning_counts(findings: Findings, flags: list[_Flag],
                    dynamic: list[tuple[str, Optional[int], Optional[str]]]) -> dict[str, int]:
    """Adds the ``untested_branch``, ``unreferenced_flag`` and ``dynamic_flag`` warnings; the matching metrics."""
    untested = [flag for flag in flags if _untested(flag)]
    for flag in untested:
        findings.add("untested_branch", "warning", f"flag {flag.key} is not tested both on and off")
    unreferenced = [flag for flag in flags if flag.references_count == 0]
    for flag in unreferenced:
        findings.add("unreferenced_flag", "warning", _unreferenced_message(flag))
    for path, line, expression in dynamic:
        findings.add("dynamic_flag", "warning", _dynamic_message(expression), path, line)
    return {"untested_branches": len(untested), "unreferenced": len(unreferenced), "dynamic": len(dynamic)}


class FlagAuditReportParser:
    """`ports.ReportParser` for schema-1 ``flag_audit`` feature-flag lifecycle reports."""

    id = "flag_audit"
    suffixes: tuple[str, ...] = (".json",)
    hook_kinds: tuple[str, ...] = ("flag_audit",)
    max_bytes = MAX_REPORT_BYTES
    thresholds: tuple[ReportThreshold, ...] = (
        ReportThreshold("max_undeclared", "undeclared", "max", 0.0),
        ReportThreshold("max_stale", "stale", "max", 0.0),
        ReportThreshold("max_missing_owner", "missing_owner", "max", 0.0),
        ReportThreshold("max_missing_default", "missing_default", "max", 0.0),
        ReportThreshold("max_untested_branches", "untested_branches", "max"),
        ReportThreshold("max_dynamic", "dynamic", "max", opt_in=True),
        ReportThreshold("max_unreferenced", "unreferenced", "max", opt_in=True),
    )

    def parse(self, data: bytes) -> ReportSummary:
        decode_text(data, self.max_bytes, "flag_audit")  # strict UTF-8: json.loads(bytes) would accept UTF-16/32
        doc = decode_report(data, self.max_bytes, "flag_audit")
        if require(doc.get("schema_version"), int, "flag_audit schema_version") != SCHEMA_VERSION:
            raise ReportParseError(f"flag_audit schema_version must be {SCHEMA_VERSION}")
        flags = _flags(doc)
        undeclared = [_undeclared(entry) for entry in require(doc.get("undeclared_references"), list,
                                                             "flag_audit undeclared_references")]
        return self._summary(flags, undeclared, _dynamic_references(doc), _as_of(doc, flags))

    def _summary(self, flags: list[_Flag], undeclared: list[tuple[str, str, Optional[int]]],
                 dynamic: list[tuple[str, Optional[int], Optional[str]]], as_of: Optional[str]) -> ReportSummary:
        findings = Findings()
        for key, path, line in undeclared:
            findings.add("undeclared_flag", "error", f"flag {key} is referenced but not declared", path, line)
        counts = _error_counts(findings, flags, as_of)
        metrics: dict[str, Optional[float]] = {
            "flag_count": len(flags), "undeclared": len(undeclared), "stale": counts["stale_flag"],
            "missing_owner": counts["missing_owner"], "missing_default": counts["missing_default"],
            **_warning_counts(findings, flags, dynamic),
        }
        return findings.summary(self.id, metrics)
