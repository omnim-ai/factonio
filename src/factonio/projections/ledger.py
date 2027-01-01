"""`GET /v2/trail` keyset decision ledger: one `trail.db` read snapshot -> a page of classified rows plus facets.

Pure core (zero I/O): the opaque ``{"v": 1, "ts", "id"}`` cursor codec, query parsing, row classification (`kind`,
taxonomy, flags), preset / search predicates, facets and host-path redaction. Thin shell: `load_ledger` and
`load_item` open `trail.db` ``mode=ro`` and read every row, the supersession map and the `trail --audit` flags inside
one `read_trail_snapshot`, so ``total_count``, ``facets`` and the page always describe the same revision.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from ..config.config import get_root_hermes_home_path, in_worker_context
from ..foundation.store_kanban import chunked_in_query
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import (
    HOLDOUT_REDACTED, MECHANICAL_VERIFY_DECISIONS, contains_holdout_reference, scrub_host_paths, scrub_public,
)
from ..harness.public_evidence import public_receipt
from ..trail.audit import audit_trail_on_conn, check_records, findings_stored_under, is_non_enacting_kind
from ..trail.store import COLUMNS, decode_evidence, read_trail_snapshot, row_to_dict
from .. import ledger as events, trail
from ..ledger.questions import Question, all_questions, questions
from . import memo, taxonomy
from .assignments import recorded_rounds, review_rows, with_assignments
from .evidence import finding_resolution
from .watermark import STORE_UNAVAILABLE, StoreUnavailableError, has_table, open_trail, trail_anchor, trail_max_rowid

CURSOR_VERSION = 1
CURSOR_MAX_CHARS = 1024
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_TEXT_CHARS = 200
FLAGGED_PRESET = "flagged"  # the rows with an open `trail --audit` finding (`flagged_on`)
PRESETS: tuple[str, ...] = ("all", "mine", "human", "merges", "overrides", FLAGGED_PRESET)
REPO_SCOPES: tuple[str, ...] = ("all", "registered", "other")
QUERY_PARAMS: tuple[str, ...] = ("limit", "before", "preset", "since", "until", "repo", "repo_scope", "workstream", "q",
                                 "unit")
DECISION_KINDS: tuple[str, ...] = ("note", "correction", "override")
# Legacy rows written before `evidence.decision_kind` existed that still belong to the `overrides` preset.
LEGACY_OVERRIDE_CODES = frozenset({"accept_risk", "escaped_regression"})
PATH_REDACTED = "[path]"
_CURSOR_RE = re.compile(r"[A-Za-z0-9_-]+")
_LIMIT_RE = re.compile(r"[1-9][0-9]{0,2}")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DATETIME_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-][0-9]{2}:[0-9]{2})?"
)
_OVERRIDE_CODE_RE = re.compile(r"override_[a-z0-9][a-z0-9_]{0,63}")
_FOLD_RE = re.compile(r"[\s_-]+")
_GENERIC_PATH_PREFIXES = ("/home/", "/Users/", "/root/", "~/")
_PATH_TAIL = r"[^\s\"'<>`,;)]*"
# ANSI CSI / OSC / two-byte escape sequences and every other C0 / C1 control except tab and newline.
_TERMINAL_CONTROL_RE = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[@-_]|[\x00-\x08\x0b-\x1f\x7f-\x9f]"
)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_ALIASES = {t.code: t.aliases for t in taxonomy.DECISION_TYPES}
_PLACEHOLDER_RE = re.compile(f"{re.escape(PATH_REDACTED)}|{re.escape(HOLDOUT_REDACTED)}")


# --- cursor codec ---------------------------------------------------------------------------------------------


def encode_cursor(ts: str, row_id: str) -> str:
    """Base64url (unpadded) compact JSON ``{"id", "ts", "v"}`` of the last row of a page."""
    raw = json.dumps({"id": row_id, "ts": ts, "v": CURSOR_VERSION}, sort_keys=True, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(text: Any) -> tuple[str, str]:
    """``(ts, id)`` of a canonical `encode_cursor` value; anything else (tampered, re-padded, other shape or version)
    raises ``ValueError``."""
    if not isinstance(text, str) or not 0 < len(text) <= CURSOR_MAX_CHARS or not _CURSOR_RE.fullmatch(text):
        raise ValueError("before must be a cursor returned by GET /v2/trail")
    try:
        body = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8"))
        json.dumps(body, ensure_ascii=False).encode("utf-8")  # a lone surrogate (from a \ud800 escape) cannot bind
    except (binascii.Error, UnicodeDecodeError, RecursionError, ValueError):
        raise ValueError("before must be a cursor returned by GET /v2/trail") from None
    if not isinstance(body, dict) or sorted(body) != ["id", "ts", "v"] or type(body["v"]) is not int \
            or body["v"] != CURSOR_VERSION or not all(isinstance(body[k], str) and body[k] for k in ("id", "ts")):
        raise ValueError("before must be a cursor returned by GET /v2/trail")
    if encode_cursor(body["ts"], body["id"]) != text:
        raise ValueError("before must be a cursor returned by GET /v2/trail")
    return body["ts"], body["id"]


# --- query parsing ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class LedgerQuery:
    limit: int = DEFAULT_LIMIT
    before: Optional[tuple[str, str]] = None
    preset: str = "all"
    since_ms: Optional[int] = None
    until_ms: Optional[int] = None
    repo: Optional[str] = None
    repo_scope: str = "all"
    workstream: Optional[str] = None
    q: Optional[str] = None
    unit: Optional[str] = None  # a served unit key; rows citing it as ``evidence.unit`` or on one of ``unit_cards``
    unit_cards: frozenset[str] = frozenset()  # the unit's card ids (`with_unit_cards`)


def _epoch_ms(dt: datetime) -> int:
    return (dt - _EPOCH) // timedelta(milliseconds=1)


def _clean_text(name: str, value: str) -> str:
    if not value.strip() or len(value) > MAX_TEXT_CHARS or any(ord(ch) < 32 or 0x7F <= ord(ch) < 0xA0 for ch in value):
        raise ValueError(f"{name} must be a non-blank string of at most {MAX_TEXT_CHARS} characters without controls")
    return value


def _instant(name: str, value: str, *, end_of_day: bool) -> int:
    """Epoch ms of an ISO 8601 date (its first instant, or with ``end_of_day`` its last ms) or datetime (UTC when
    naive)."""
    try:
        if _DATE_RE.fullmatch(value):
            day = datetime.combine(date.fromisoformat(value), datetime.min.time(), timezone.utc)
            return _epoch_ms(day + timedelta(days=1)) - 1 if end_of_day else _epoch_ms(day)
        if _DATETIME_RE.fullmatch(value):
            dt = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
            return _epoch_ms(dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc))
    except (ValueError, OverflowError):
        pass
    raise ValueError(f"{name} must be an ISO 8601 date (YYYY-MM-DD) or datetime")


def parse_query(params: Mapping[str, str]) -> LedgerQuery:
    """`LedgerQuery` of raw single-valued query parameters; ``ValueError`` (never echoing a value) on anything
    malformed: an unknown key, ``limit`` outside 1..200, a bad cursor / preset / scope / date, ``since > until``."""
    unknown = [k for k in params if k not in QUERY_PARAMS]
    if unknown:
        raise ValueError(f"Unknown query parameter; allowed: {', '.join(QUERY_PARAMS)}.")
    raw_limit = params.get("limit")
    if raw_limit is not None and (not _LIMIT_RE.fullmatch(raw_limit) or int(raw_limit) > MAX_LIMIT):
        raise ValueError(f"limit must be an integer 1..{MAX_LIMIT}.")
    preset, scope = params.get("preset", "all"), params.get("repo_scope", "all")
    if preset not in PRESETS:
        raise ValueError(f"preset must be one of {', '.join(PRESETS)}.")
    if scope not in REPO_SCOPES:
        raise ValueError(f"repo_scope must be one of {', '.join(REPO_SCOPES)}.")
    since = _instant("since", params["since"], end_of_day=False) if "since" in params else None
    until = _instant("until", params["until"], end_of_day=True) if "until" in params else None
    if since is not None and until is not None and since > until:
        raise ValueError("since must not be after until.")
    workstream = params.get("workstream")
    if workstream is not None:
        validate_workstream_slug(workstream)
    if "unit" in params and workstream is None:
        raise ValueError("unit requires workstream.")
    return LedgerQuery(
        limit=int(raw_limit) if raw_limit is not None else DEFAULT_LIMIT,
        before=decode_cursor(params["before"]) if "before" in params else None,
        preset=preset, since_ms=since, until_ms=until,
        repo=_clean_text("repo", params["repo"]) if "repo" in params else None,
        repo_scope=scope, workstream=workstream,
        q=_clean_text("q", params["q"]) if "q" in params else None,
        unit=_clean_text("unit", params["unit"]) if "unit" in params else None,
    )


def with_unit_cards(query: LedgerQuery, card_ids: Iterable[str]) -> LedgerQuery:
    """``query`` with the card ids of its ``unit`` (resolved by the caller from the workstream projection)."""
    return replace(query, unit_cards=frozenset(card_ids))


# --- classification (pure) --------------------------------------------------------------------------------------


def is_override_code(code: Any) -> bool:
    """A code `POST /v2/trail/decisions` accepts for ``kind: override``: ``override_<name>`` or ``accept_risk``."""
    return isinstance(code, str) and (code == "accept_risk" or bool(_OVERRIDE_CODE_RE.fullmatch(code)))


def has_evidence(evidence: Mapping[str, Any]) -> bool:
    """Whether ``evidence`` carries at least one value that is not ``None``, a blank string or an empty list / object
    (what an override must cite)."""
    return any(not (v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, (list, dict)) and not v))
               for v in evidence.values())


def decision_kind(code: Any, evidence: Any) -> str:
    """``note`` / ``correction`` / ``override`` when ``evidence.decision_kind`` is consistent with the stored code
    (as `POST /v2/trail/decisions` writes it), else ``decision``: a mislabelled row never changes kind."""
    if is_non_enacting_kind(code, evidence):
        return str(evidence["decision_kind"])
    kind = evidence.get("decision_kind") if isinstance(evidence, Mapping) else None
    if code == "decision.made" and isinstance(evidence, Mapping) and evidence.get("option") == "accept_review":
        return "override"
    if kind == "override" and is_override_code(str(code or "").strip().lower()):
        return "override"
    return "decision"


def _is_override(kind: str, code: Any) -> bool:
    if kind != "decision":
        return kind == "override"
    canonical = taxonomy.canonical_code(str(code or ""))
    return canonical.startswith(taxonomy.OVERRIDE_PREFIX) or canonical in LEGACY_OVERRIDE_CODES


def is_override_row(code: Any, evidence: Any) -> bool:
    """The `overrides` preset (and what a correction may not supersede): an ``override`` kind, or a legacy row whose
    canonical code starts ``override_`` or is `LEGACY_OVERRIDE_CODES`."""
    return _is_override(decision_kind(code, evidence), code)


def _opt(value: Any) -> Optional[str]:
    text = str(value or "")
    return text if text.strip() else None


def ts_ms(ts: Any) -> Optional[int]:
    """Epoch ms of a stored ``ts`` (``None`` when unparseable)."""
    try:
        text = str(ts).strip()
        dt = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text)
        return _epoch_ms(dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc))
    except (ValueError, OverflowError):
        return None


def classify_row(code: str, actor: str, evidence: Mapping[str, Any]) -> tuple[str, taxonomy.Classification]:
    """``(kind, taxonomy classification)`` of one stored row exactly as the ledger serves it (``category`` drives the
    `human` preset)."""
    kind = decision_kind(code, evidence)
    return kind, taxonomy.classify(code, actor, {"decision_kind": kind} if kind in DECISION_KINDS else None)


def build_item(row: Mapping[str, Any], *, superseded_by: Iterable[str], registered: Iterable[str],
               flags: Mapping[str, Iterable[str]]) -> dict[str, Any]:
    """One ledger item of a `row_to_dict` row (evidence host paths dropped; see `redact_host_paths` for the rest)."""
    code, actor = str(row.get("decision") or ""), str(row.get("actor") or "")
    raw_evidence = row.get("evidence")
    evidence: dict[str, Any] = dict(raw_evidence) if isinstance(raw_evidence, Mapping) else {}
    evidence = public_receipt(evidence) if code in MECHANICAL_VERIFY_DECISIONS else evidence
    kind, cls = classify_row(code, actor, evidence)
    label, result = cls.label, _opt(row.get("result"))
    result_label, result_tone = taxonomy.classify_result(result)
    repo, kinds = _opt(row.get("repo_slug")), sorted(set(flags.get(str(row["id"]), ())))
    successors = list(superseded_by)
    resolution = finding_resolution(flagged=bool(kinds), is_override=_is_override(kind, code),
                                    is_reserved=code.strip().lower() in trail.RESERVED_SYSTEM_DECISIONS)
    return {
        "id": str(row["id"]), "ts": str(row.get("ts") or ""), "ts_ms": ts_ms(row.get("ts")), "code": code,
        "canonical_code": cls.canonical_code, "label": label, "category": cls.category,
        "importance": cls.importance, "kind": kind, "result": result, "result_label": result_label,
        "result_tone": result_tone, "actor": actor,
        "actor_kind": "human" if actor.strip().lower() in taxonomy.HUMAN_ACTORS else "system",
        "workstream": _opt(row.get("workstream")), "repo": repo, "repo_registered": repo in set(registered),
        "card_id": _opt(row.get("card_id")), "phase": _opt(row.get("phase")), "why": str(row.get("why") or ""),
        "evidence": scrub_host_paths(evidence), "supersedes_id": _opt(row.get("supersedes_id")),
        "superseded_by": successors, "is_superseded": bool(successors), "flagged": bool(kinds), "flag_kinds": kinds,
        "finding_resolution": resolution,
    }


def fold(text: Any) -> str:
    """Case-, whitespace-, ``_``- and ``-``-insensitive search form (``Merge_Gate`` == ``merge gate``)."""
    return " ".join(_FOLD_RE.split(str(text or "").casefold())).strip()


def search_fields(item: Mapping[str, Any]) -> list[str]:
    """What ``q`` matches: raw / canonical code, its aliases, taxonomy and humanized labels, kind, result, why, ids."""
    canonical = str(item["canonical_code"])
    return [item["code"], canonical, *_ALIASES.get(canonical, ()), item["label"], taxonomy.humanize(canonical),
            item["kind"], item["result"], item["result_label"], item["why"], item["workstream"], item["repo"],
            item["card_id"], item["id"], item["actor"]]


_PRESET_TESTS: dict[str, Callable[[Mapping[str, Any]], bool]] = {
    "mine": lambda item: item["actor_kind"] == "human",
    "human": lambda item: item["category"] == "human",
    "merges": lambda item: item["canonical_code"] == "land_change",
    FLAGGED_PRESET: lambda item: bool(item["flagged"]),
    "overrides": lambda item: _is_override(item["kind"], item["code"]),
}


def _in_preset(item: Mapping[str, Any], preset: str) -> bool:
    test = _PRESET_TESTS.get(preset)
    return test is None or test(item)


# Raw-item preset tests that are a superset of `_PRESET_TESTS` on the public item: `category`, `actor_kind` and
# `flagged` are constants / booleans redaction never changes, and redaction can only turn a raw canonical code into
# `land_change` by stripping terminal controls. `overrides` reads the redacted `code`, so it is never pre-checked.
_RAW_PRESET_TESTS: dict[str, Callable[[Mapping[str, Any]], bool]] = {
    "mine": _PRESET_TESTS["mine"], "human": _PRESET_TESTS["human"], FLAGGED_PRESET: _PRESET_TESTS[FLAGGED_PRESET],
    "merges": lambda item: strip_terminal_controls(str(item["canonical_code"])) == "land_change",
}


def may_match_preset(raw_item: Mapping[str, Any], preset: str) -> bool:
    """Whether the public form of the unredacted `build_item` ``raw_item`` can pass ``preset`` (``False`` only when
    it provably cannot, so redaction is skipped for rows the ledger would drop anyway)."""
    test = _RAW_PRESET_TESTS.get(preset)
    return test is None or test(raw_item)


def _in_window(stamp: Optional[int], query: LedgerQuery) -> bool:
    """An unparseable ``ts`` passes only when neither bound is set."""
    if query.since_ms is None and query.until_ms is None:
        return True
    if stamp is None:
        return False
    return (query.since_ms is None or stamp >= query.since_ms) and (query.until_ms is None or stamp <= query.until_ms)


def _in_scope(item: Mapping[str, Any], query: LedgerQuery) -> bool:
    return ((query.repo is None or item["repo"] == query.repo)
            and (query.repo_scope == "all" or item["repo_registered"] == (query.repo_scope == "registered"))
            and (query.workstream is None or item["workstream"] == query.workstream) and _in_unit(item, query))


def _in_unit(item: Mapping[str, Any], query: LedgerQuery) -> bool:
    return query.unit is None or item["card_id"] in query.unit_cards or item["evidence"].get("unit") == query.unit


def _matches_text(item: Mapping[str, Any], q: Optional[str]) -> bool:
    """``q`` against the public (already redacted) `search_fields`, never their redaction placeholders: a query that
    folds to nothing or names the barrier matches no row, so search is no oracle for withheld text."""
    if q is None:
        return True
    needle = fold(q)
    if not needle or contains_holdout_reference(q):
        return False
    return any(needle in fold(_PLACEHOLDER_RE.sub(" ", f)) for f in search_fields(item) if f)


def matches(item: Mapping[str, Any], query: LedgerQuery) -> bool:
    """Whether ``item`` passes every filter of ``query`` (the cursor is applied separately)."""
    return (_in_preset(item, query.preset) and _in_window(item["ts_ms"], query) and _in_scope(item, query)
            and _matches_text(item, query.q))


def facets(items: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """Counts over the whole filtered set of public items (repositories redacted alike are summed, never
    overwritten); rows without a repository are not counted in ``by_repo``."""
    rows = list(items)
    return {
        "by_category": dict(Counter(i["category"] for i in rows)),
        "by_repo": dict(Counter(i["repo"] for i in rows if i["repo"] is not None)),
        "by_result_tone": dict(Counter(i["result_tone"] for i in rows)),
        "by_actor_kind": dict(Counter(i["actor_kind"] for i in rows)),
    }


def strip_terminal_controls(text: str) -> str:
    """``text`` without ANSI escape sequences or terminal control characters (tab and newline are kept)."""
    return _TERMINAL_CONTROL_RE.sub("", text)


def redactor(prefixes: Iterable[str]) -> Callable[[Any], Any]:
    """`redact_host_paths` bound to ``prefixes`` (idempotent)."""
    roots = sorted({p.rstrip("/") for p in prefixes if isinstance(p, str) and len(p.rstrip("/")) > 1}, key=len,
                   reverse=True)
    pattern = re.compile("(?:" + "|".join(map(re.escape, [*roots, *_GENERIC_PATH_PREFIXES])) + ")" + _PATH_TAIL)

    def walk(node: Any) -> Any:
        if isinstance(node, str):
            return pattern.sub(PATH_REDACTED, strip_terminal_controls(node))
        if isinstance(node, Mapping):
            return {walk(k) if isinstance(k, str) else k: walk(v) for k, v in node.items()}
        if isinstance(node, (list, tuple)):
            return [walk(v) for v in node]
        return node

    return walk


def redact_host_paths(value: Any, prefixes: Iterable[str]) -> Any:
    """``value`` with terminal controls stripped (`strip_terminal_controls`) and every embedded host path (a
    ``prefixes`` entry such as the active HERMES_HOME or a checkout, or ``/home/``, ``/Users/``, ``/root/``, ``~/``)
    replaced by `PATH_REDACTED` in every string and key, at any depth."""
    return redactor(prefixes)(value)


Keyed = tuple[tuple[str, str], dict[str, Any]]  # (stored (ts, id) keyset key, public item)


def page(ordered: Iterable[Keyed], query: LedgerQuery) -> tuple[list[dict[str, Any]], Optional[str], bool]:
    """``(items, next_cursor, has_more)``: the first ``limit`` matching items strictly after ``query.before`` in an
    ``(ts, id)``-descending stream (consumed lazily: one item past the page decides ``has_more``). The cursor carries
    the stored key, so a redacted ``ts`` / ``id`` never breaks the keyset."""
    out: list[dict[str, Any]] = []
    last: Optional[tuple[str, str]] = None
    for key, item in ordered:
        if (query.before is not None and key >= query.before) or not matches(item, query):
            continue
        if last is not None and len(out) == query.limit:
            return out, encode_cursor(*last), True
        out.append(dict(item))
        last = key
    return out, None, False


# --- thin read-only shell ---------------------------------------------------------------------------------------


def path_prefixes(registered: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The active root HERMES_HOME (as given and resolved) and every registered checkout ``path``."""
    home = str(get_root_hermes_home_path())
    found = [home, os.path.realpath(home)]
    for entry in registered.values():
        path = entry.get("path") if isinstance(entry, Mapping) else None
        if isinstance(path, str) and path.strip():
            found += [path, os.path.realpath(os.path.expanduser(path))]
    return found


def _kinds(findings: Iterable[Mapping[str, Any]]) -> dict[str, list[str]]:
    flags: dict[str, set[str]] = {}
    for finding in findings:
        flags.setdefault(str(finding["decision_id"]), set()).add(str(finding["kind"]))
    return {k: sorted(v) for k, v in flags.items()}


def _audit_flags(conn: sqlite3.Connection, runs: list[dict[str, Any]] | None = None) -> dict[str, list[str]]:
    """``{decision_id: finding kinds}`` of the current `trail --audit`, memoized per store revision."""
    if runs is None:
        runs = check_records()
    max_rowid = trail_max_rowid(conn)
    version = (max_rowid, conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0], trail_anchor(conn, max_rowid),
               max(((r["seq"], r["id"]) for r in runs), default=None))

    def compute() -> dict[str, list[str]]:
        return _kinds(audit_trail_on_conn(conn, runs=runs)["findings"])

    return memo.get_or_compute(("ledger_flags", _store_identity()), version, compute)


def _store_identity() -> str:
    path = trail.trail_db_path()
    try:
        st = os.stat(path)
    except OSError:
        return str(path)
    return f"{path}:{st.st_dev}:{st.st_ino}"


def _superseded_map(conn: sqlite3.Connection) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for r in conn.execute("SELECT id, supersedes_id FROM decisions WHERE supersedes_id IS NOT NULL "
                          "ORDER BY ts ASC, rowid ASC"):
        out.setdefault(str(r["supersedes_id"]), []).append(str(r["id"]))
    return out


def _items(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...], *, sup: Mapping[str, list[str]],
           registered: frozenset[str], flags: Mapping[str, list[str]],
           public: Callable[[Any], Any], preset: str = "all") -> Iterable[Keyed]:
    """Keyed public items (barrier-scrubbed, then `redactor`): filters, search and facets only ever see public text.
    Rows that provably cannot pass ``preset`` (`may_match_preset`) are dropped before redaction."""
    for raw in conn.execute(sql, params):
        row = row_to_dict(raw)
        item = build_item(row, superseded_by=sup.get(str(row["id"]), []), registered=registered, flags=flags)
        if may_match_preset(item, preset):
            yield (item["ts"], item["id"]), dict(public(scrub_public(item)))


def _own_flags(conn: sqlite3.Connection, workstream: str) -> dict[str, list[str]]:
    """`_audit_flags` of every row that can be served under ``workstream``: those that store it, and those under a name
    only redaction can turn into it (`_prefilter`)."""
    col = trail.workstream_column(conn, "decisions")
    names = (  # one index step per distinct name, however many rows each has; selected in SQL, so none is decoded or bound
        f"WITH RECURSIVE names(name) AS (SELECT min({col}) FROM decisions UNION ALL SELECT (SELECT min({col}) FROM decisions "
        f"WHERE {col} > names.name) FROM names WHERE names.name IS NOT NULL) SELECT name FROM names WHERE name <> '' AND {_may_be('name')}")
    return _kinds(findings_stored_under(conn, names, (workstream,)))


def flagged_on(conn: Optional[sqlite3.Connection], registered: Mapping[str, Mapping[str, Any]],
               workstream: Optional[str] = None, histories: Mapping[str, list[events.Event]] | None = None) -> list[dict[str, Any]]:
    """Every row with a current `trail --audit` finding (oldest first) as a public ledger item plus its raw
    ``phase``, ``is_override`` (`is_override_row`) and ``is_reserved`` (a `trail.RESERVED_SYSTEM_DECISIONS` code),
    read over the caller's lent `trail.db` connection inside its read snapshot (an absent store or table is ``[]``;
    any ``sqlite3.Error`` propagates). With ``workstream`` the same rows of that one alone (and any row whose stored name
    needs redaction), read without the rest of the Trail: never a stand-in for every row."""
    if conn is None or not has_table(conn, "decisions"):
        return []
    present = {str(r[1]) for r in conn.execute("PRAGMA table_info(decisions)")}
    if not {c for c in COLUMNS if c != "workstream"} | {trail.workstream_column(conn, "decisions")} <= present:
        raise sqlite3.DatabaseError("trail.db decisions lacks a column the audit reads")
    runs = [r for r in check_records(histories) if workstream is None or r["workstream"] == workstream]
    if workstream is None:
        flags = _audit_flags(conn, runs)
    elif runs:
        flags = _kinds(audit_trail_on_conn(conn, workstream=workstream, runs=runs)["findings"])
    else:
        flags = _own_flags(conn, workstream)
    if not flags:
        return []
    public, slugs = redactor(path_prefixes(registered)), frozenset(registered)
    out = []
    rows = [r for r in runs if r["id"] in flags]
    rows.extend(row_to_dict(raw) for raw in chunked_in_query(
        conn, "SELECT * FROM decisions WHERE id IN ({placeholders})", sorted(flags)))
    for row in rows:
        item = dict(public(scrub_public(build_item(row, superseded_by=[], registered=slugs, flags=flags))))
        out.append({**item, "phase": _opt(row.get("phase")),
                    "is_override": is_override_row(row["decision"], row["evidence"]),
                    "is_reserved": str(row["decision"] or "").strip().lower() in trail.RESERVED_SYSTEM_DECISIONS})
    return sorted(out, key=lambda i: (i["ts"], i["id"]))


def human_counts_on(conn: Optional[sqlite3.Connection], names: Sequence[str]) -> Optional[dict[str, int]]:
    """``{workstream: n}`` for ``names``: its `GET /v2/trail?workstream=&preset=human` rows that no row supersedes,
    read in one bounded query over the caller's lent `trail.db` connection inside its read snapshot (``None`` without
    a store; ``0`` each without a ``decisions`` table; any ``sqlite3.Error`` propagates)."""
    if conn is None:
        return None
    out = dict.fromkeys(names, 0)
    if not out or not has_table(conn, "decisions"):
        return out
    col = trail.workstream_column(conn, "decisions")
    plain: dict[tuple[str, str], bool] = {}  # ``(code, actor)`` -> human, for rows without ``decision_kind``
    sql = (f"SELECT d.{col} AS workstream, d.decision, d.actor, d.evidence_json FROM decisions d "
           f"WHERE d.{col} IN ({{placeholders}}) AND NOT EXISTS (SELECT 1 FROM decisions s WHERE s.supersedes_id = d.id)")
    for workstream, decision, actor, evidence_json in chunked_in_query(conn, sql, list(out)):
        # Only a top-level ``decision_kind`` evidence key affects `classify_row`: JSON text that cannot spell that
        # key (not even through a ``\u`` escape) is never decoded, and its row classifies by code and actor alone.
        code, who = str(decision or ""), str(actor or "")
        if isinstance(evidence_json, str) and "decision_kind" not in evidence_json and "\\u" not in evidence_json:
            if (code, who) not in plain:
                plain[(code, who)] = classify_row(code, who, {})[1].category == "human"
            human = plain[(code, who)]
        else:
            human = classify_row(code, who, decode_evidence(evidence_json))[1].category == "human"
        if human:
            out[str(workstream)] += 1
    for event in events.commands(("pause", "resume", "done"), names):
        if event.actor == "owner":
            out[event.stream] += 1
    return out


_ORDER = " ORDER BY ts DESC, id DESC"


def plan_histories() -> dict[str, list[events.Event]]:
    try:
        from ..ledger.changes import CHANGE_EVENTS
        return events.histories((*CHANGE_EVENTS, "observation.recorded"))
    except events.LedgerUnavailable as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc


def plan_streams(conn: sqlite3.Connection, histories: Mapping[str, list[events.Event]]) -> set[str]:
    """Keep a submitted plan in scope without its Card. Archiving all Cards still hides the Workstream."""
    from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN

    names = {name for name, history in histories.items() if any(e.type == "plan.submitted" for e in history)}
    if names:
        archived = conn.execute(f"SELECT {KANBAN_WORKSTREAM_COLUMN} FROM tasks GROUP BY {KANBAN_WORKSTREAM_COLUMN} "
                                "HAVING min(status='archived')=1")
        names.difference_update(row[0] for row in archived)
    return names


def view_anchors(names: Iterable[str]) -> tuple[str | None, dict[str, str | None]]:
    try:
        return events.view_anchors(names)
    except events.LedgerUnavailable as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc


def read_questions() -> list[Question]:
    try:
        return all_questions()
    except events.LedgerUnavailable as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc


def _check_target(q: Question, detail: Mapping[str, Any], facts: Mapping[str, Any]) -> dict[str, Any]:
    data = q.asked.data
    target = next(t for t in (data["target"], *q.waiting) if t["workstream"] == detail["workstream"])
    ref = {"kind": data["kind"], "stream": q.asked.stream, "card_id": target["card_id"]}
    keys = {key for key, stamp, repo in facts["unit_identities"] if (stamp, repo) == (target["unit"], data["repo"])}
    branch_key = f"local:{target['branch']}" if target["branch"] else None
    matches = [u for u in detail["units"] if u["key"] == branch_key or target["card_id"] and any(
        c["id"] == target["card_id"] for r in u["rounds"] for c in r["cards"])]
    if not matches:
        matches = [u for u in detail["units"] if u["key"] in keys]
    if len(matches) == 1:
        unit = matches[0]
        ref.update(unit_key=unit["key"], unit_title=unit["title"])
        builds = [c["id"] for r in unit["rounds"] for c in r["cards"] if c["phase"] == "build"]
        if not ref["card_id"] and len(builds) == 1:
            ref["card_id"] = builds[0]
    return ref


def _review_target(q: Question, detail: Mapping[str, Any], facts: Mapping[str, Any]) -> dict[str, Any]:
    data = q.asked.data
    target = data["facts"]
    card = target["card_id"]
    unit = next((key for key, stamp, repo in facts["unit_identities"]
                 if target.get("unit") and (stamp, repo) == (target["unit"], data["repo"])), None)
    return {"kind": data["kind"], "card_id": card, "unit_key": unit, "held": target.get("held"),
            "unit_title": detail["title"] if data["kind"] == "plan" else next(
                (c["title"] for c in detail["framing_cards"] if c["id"] == card), None)}


_ENDED = {"accept_review": "Accepted by the owner · {at} UTC.",
          "leave_review": "Left by the owner · {at} UTC. Not accepted. Landing remains blocked."}


def _short(note: str) -> str:
    return re.sub(r"[a-fA-F0-9]{40,64}", lambda m: m[0][:8], note)


def _rejection_target(q: Question, detail: Mapping[str, Any], facts: Mapping[str, Any], answers: Mapping[str, Any]) -> dict[str, Any]:
    data = q.asked.data
    f = data["facts"]
    changes = facts["review_changes"]
    # A merged Unit no longer lists its specialists' Cards, but it is still the one with this change.
    own = f"pr:{f['repository']}#{f['change_id']}".lower()
    key = facts["review_units"].get(f["card_id"]) or next((k for k in changes if k.lower() == own), None)
    change = changes.get(key) or {}
    state = change.get("state")
    retry = facts["pending_builds"].get(q.end.data.get("successor")) if q.end else None
    message = None
    if type(f["change_id"]) is int and change.get("change_id") == f["change_id"]:
        name = f"Change #{f['change_id']}"
        if state in ("merged", "closed"):
            message = f"{name} was {state} on the forge."
        elif state == "unknown" and not retry and not f["after"]:
            message = f"{name} is not confirmed open on the forge yet; a refresh re-checks it."
    number = next((r["index"] for u in detail["units"] if u["key"] == key for r in u["rounds"]
                   if any(c["id"] == f["card_id"] for c in r["cards"])), 1)
    answer = answers.get(q.asked.cause or "") if f["after"] else None
    said = f"{_ENDED[f['after']].format(at=answer.at[:16].replace('T', ' '))} {_short(answer.data['note'])}".strip() if answer else None
    return {"kind": data["kind"], "said": said, "failing": " · ".join([f["failing"], *([f"Round {number}"] if number > 1 else [])]) if f.get("failing") else None,
            "card_id": f["card_id"], "unit_key": key, "quiet": bool(f["after"] or q.end or message or facts["closed"]),
            "maintenance": message, "settled": state in ("merged", "closed") or facts["closed"], "retrying": retry,
            "review_reason": f.get("review_reason"),
            "slug": data["repo"], "change_id": f["change_id"]}


def _question_target(q: Question, detail: Mapping[str, Any], facts: Mapping[str, Any], answers: Mapping[str, Any]) -> dict[str, Any]:
    data = q.asked.data
    if "target" in data:
        return _check_target(q, detail, facts)
    if data["kind"] in ("plan", "design"):
        return _review_target(q, detail, facts)
    if data["kind"] in ("worker_question", "merge_only"):
        target = data["facts"]
        card = target["card_id"]
        unit = next((u for u in detail["units"] if any(c["id"] == card for r in u["rounds"] for c in r["cards"])), None)
        return {"kind": data["kind"], "card_id": card, "unit_key": unit["key"] if unit else None,
                "request_key": target.get("key")}
    if data["kind"] == "review_rejected":
        return _rejection_target(q, detail, facts, answers)
    if data["kind"] not in ("retry_limit", "promise_change"):
        return {"kind": data["kind"]}
    target = data["facts"]
    ref = {"kind": data["kind"], "card_id": target["card_id"]}
    # The Card binding wins even when several deliveries share a Unit stamp.
    matches = []
    for unit in detail["units"]:
        step = unit["retry_limit"] or {}
        assessment = (step.get("assessment") or {}).get("card") or {}
        if target["card_id"] in (assessment.get("id"), (step.get("amendment") or {}).get("id")):
            matches.append(unit)
    if not matches and data["kind"] == "promise_change":
        keys = {key for key, stamp, repo in facts["unit_identities"] if (stamp, repo) == (target["unit"], data["repo"])}
        matches = [u for u in detail["units"] if u["key"] in keys]
    if len(matches) == 1:
        ref.update(unit_key=matches[0]["key"], unit_title=matches[0]["title"])
    return ref


def _delays(cached: dict[Any, Any], versions: dict[str, Any], waiting: Mapping[str, Any]) -> list[dict[str, Any]]:
    loose = []
    try:
        for delay in events.delayed():
            name = delay["workstream"]
            if name not in cached:
                loose.append(delay)
                continue
            detail, facts = cached[name]
            keys = {key for key, stamp, repo in facts["unit_identities"] if delay["unit"] and
                    (stamp, repo) == (delay["unit"], delay["repo"])}
            matches = [u for u in detail["units"] if u["key"] in keys or u["key"] == f"local:{delay['branch']}"
                       or delay["card_id"] and any(c["id"] == delay["card_id"] for r in u["rounds"] for c in r["cards"])]
            delay["unit_key"] = matches[0]["key"] if len(matches) == 1 else None
            cached[name] = ({**detail, **waiting, "needs_you_count": detail["needs_you_count"] + 1},
                            {**facts, "stuck": [*facts.get("stuck", ()), delay]})
            versions[name] = (versions[name], delay["id"])
    except events.LedgerUnavailable as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    return loose


def _worker_replies(questions: list[Question], facts: dict[str, Any]) -> list[dict[str, Any]]:
    from .interventions import bind, block_key

    amendments = {q.asked.data["facts"]["card_id"] for q in questions
                  if q.asked.data["kind"] == "promise_change" and q.end is None}
    workers = {q.asked.data["facts"]["key"]: q for q in questions
               if q.asked.data["kind"] == "worker_question" and (not q.end or q.end.type == "decision.made")}
    replies = []
    for r in facts["reply"]:
        if r["card_id"] in amendments:
            continue
        block = r.get("block") or {}
        event = block.get("event")
        if event and workers:
            key = block_key(r["card_id"], event, bind(event, block.get("rows", ())))
            if key in workers:
                r = dict(r, worker=workers[key].view())
        replies.append(r)
    return replies


def _show_acceptance(units: list[dict[str, Any]], questions: list[Question]) -> list[dict[str, Any]]:
    # Only the matching review reader can say which answer still counts for this Unit.
    notes = {}
    for q in questions:
        end = q.end
        if end and end.type == "decision.made" and end.data.get("option") == "accept_review":
            notes[end.id] = f"Accepted by the owner · {end.at[:16].replace('T', ' ')} UTC\n{_short(end.data['note'])}"
    shown = []
    for unit in units:
        refs = (("AI review", (unit.get("countersign") or {}).get("id")),
                ("Specialist review", (unit.get("specialist_review") or {}).get("countersign_id")))
        text = "\n".join(f"{what} · {notes[key]}" for what, key in refs if key in notes)
        shown.append(dict(unit, review_acceptance=text) if text else unit)
    return shown


def overlay_questions(cached: dict[Any, Any], versions: dict[str, Any], waiting: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Overlay questions on copies, never the persisted views. Return actions without a live view."""
    by_stream: dict[str, list[Question]] = {}
    for q in read_questions():
        targets = (q.asked.data.get("target", {"workstream": q.asked.stream}), *q.waiting)
        for stream in {t["workstream"] for t in targets}:
            by_stream.setdefault(stream, []).append(q)
    for name in by_stream.keys() & cached.keys():
        detail, facts = cached[name]
        # A Retry can still be running when a new review replaces the findings it was handling.
        latest = {(f["slug"], f["unit"], f["scope"], f["change_id"]): q.asked.id for q in by_stream[name]
                  if q.asked.data["kind"] == "review_rejected" for f in [q.asked.data["facts"]]}
        handled = set(latest.values())
        answers = {q.end.id: q.end for q in by_stream[name] if q.end and q.end.type == "decision.made"}
        opened = [{**q.terms(), **_question_target(q, detail, facts, answers), "worker_context": in_worker_context(),
                   "id": q.asked.id, "digest": q.asked.data["digest"], "at": q.asked.at,
                   "repository": q.asked.data.get("target", {}).get("repository") or
                   q.asked.data.get("facts", {}).get("repository") or detail["repo"]}
                  for q in by_stream[name] if (not facts["closed"] or q.asked.id in handled) and (not q.end or (
                      q.asked.id in handled and q.end.type == "decision.withdrawn"
                      and q.end.data.get("successor") in facts.get("pending_builds", ())))]
        answered = sum(1 for q in by_stream[name] if q.end and q.end.type == "decision.made")
        changes: dict[str, Any] = {"units": _show_acceptance(detail["units"], by_stream[name])} if latest else {}
        if not facts["closed"] and facts["reply"]:
            replies = _worker_replies(by_stream[name], facts)
            changes["needs_you_count"] = detail["needs_you_count"] - len(facts["reply"]) + sum("worker" not in r for r in replies)
            facts = {**facts, "reply": replies}
        if needed := sum(not q.get("quiet") for q in opened):
            changes.update(waiting, needs_you_count=changes.get("needs_you_count", detail["needs_you_count"]) + needed)
            pending = {q["card_id"] for q in opened if q["kind"] in ("plan", "design")}
            if pending:
                changes["framing"] = dict(detail["framing"])
                changes["framing_cards"] = [dict(c, display_status="awaiting") if c["id"] in pending else c
                                            for c in detail["framing_cards"]]
                from .framing import latest_view
                steps = []
                for step in detail["framing_steps"]:
                    phase = step["phase"]
                    waiting_card = next((c for c in reversed(changes["framing_cards"]) if c["id"] in pending
                                         and c["phase"] == phase), None)
                    if waiting_card and changes["framing"][phase] not in ("needs_input", "attention"):
                        changes["framing"][phase] = "awaiting"
                        step = dict(step, status="awaiting", latest=latest_view(waiting_card))
                    steps.append(step)
                changes["framing_steps"] = steps
        if answered and detail["human_decision_count"] is not None:
            changes["human_decision_count"] = detail["human_decision_count"] + answered
        cached[name] = ({**detail, **changes}, {**facts, "questions": opened})
        versions[name] = (versions[name], tuple((q.end or q.asked).id for q in by_stream[name]))
    return _delays(cached, versions, waiting)


def _answers(slugs: frozenset[str], public: Callable[[Any], Any], histories: Mapping[str, list[events.Event]]) -> list[Keyed]:
    rows: list[Keyed] = []

    event: events.Event | None
    for event in events.commands(("pause", "resume", "done", "policy", "plan")):
        data = event.data
        label = {"pause": "Workstream paused", "resume": "Resume requested", "done": "Workstream marked Done",
                 "policy": "Repository policy chosen", "plan": "Plan changes requested"}[data["kind"]]
        if data["kind"] == "policy":
            label += ": " + data["field"].replace("_", " ")
            if data["field"] == "generated_rebuild_command":
                data = {**data, **{k: "set" if data[k] else "unset" for k in ("old", "new")}}
        record = {"id": event.id, "ts": event.at, "workstream": None if event.stream.startswith("repo:") else event.stream,
                  "repo_slug": data.get("repo", event.stream.removeprefix("repo:")), "actor": event.actor,
                  "decision": event.type, "result": "recorded", "why": data["note"] or label,
                  "evidence": {k: data[k] for k in ("field", "old", "new", "units", "card_ids") if k in data}}
        item = build_item(record, superseded_by=[], registered=slugs, flags={})
        rows.append(((event.at, event.id), public({**item, "label": label})))
    for receipt in [*trail.publications(), *trail.landings()]:
        item = build_item(receipt, superseded_by=[], registered=slugs, flags={})
        if receipt["result"] not in ("published", "merged"):
            item["label"] = "Landing not confirmed" if receipt["decision"] == "land_change" else "Publication not confirmed"
        rows.append(((receipt["ts"], receipt["id"]), public(item)))
    for question in (q for history in histories.values() for q in questions(history).values()):
        event = question.end
        if event is None or event.type != "decision.made":
            continue
        view = question.view()
        row = {"id": event.id, "ts": event.at, "workstream": event.stream, "repo_slug": question.asked.data["repo"],
               "card_id": question.asked.data.get("facts", {}).get("card_id"),
               "actor": "human", "decision": event.type, "result": "recorded", "why": view["question"],
               "evidence": {"question": question.asked.id, "answer": view["label"], "note": view["note"]}}
        if event.data["option"] == "accept_review":
            row["evidence"]["option"] = event.data["option"]
        item = build_item(row, superseded_by=[], registered=slugs, flags={})
        item["label"] = f"Owner chose: {view['label']}"
        rows.append(((event.at, event.id), public(item)))
    return rows


def _resolve_repo(query: LedgerQuery, registered: Mapping[str, Mapping[str, Any]]) -> LedgerQuery:
    """A registered ``owner/name`` repo filter reads as its slug (rows store slugs)."""
    if query.repo is None or query.repo in registered:
        return query
    for slug, entry in registered.items():
        if isinstance(entry, Mapping) and str(entry.get("repo") or "").lower() == query.repo.lower():
            return replace(query, repo=slug)
    return query


_SQL_SLUG_RE = re.compile(r"[A-Za-z0-9._-]+")


def _may_be(column: str) -> str:
    """The SQL condition that ``column`` can publish as the slug bound to its one parameter (see `_prefilter`)."""
    return (f"({column} = ? OR typeof({column}) <> 'text' OR {column} GLOB '*[^A-Za-z0-9._-]*'"
            f" OR length(CAST({column} AS BLOB)) <> length({column}))")


def _prefilter(query: LedgerQuery, col: str) -> tuple[str, tuple[str, ...]]:
    """``(sql_where, params)``: a superset of the ``workstream`` / ``repo`` filters of `matches` (which stays
    authoritative). A stored text made only of ``[A-Za-z0-9._-]`` publishes as itself or with a bracketed placeholder,
    so a slug-shaped filter value can only match a row that stores it exactly or that holds any other character
    (controls, ``/``, ``~``, spaces, non-ASCII, NUL, which ``GLOB`` cannot see past) or a non-text value. ``unit`` is
    never pushed down (it also matches ``evidence.unit``); ``col`` is `trail.workstream_column`."""
    clauses, params = [], []
    for column, value in ((col, query.workstream), ("repo_slug", query.repo)):
        if value is not None and _SQL_SLUG_RE.fullmatch(value):
            clauses.append(_may_be(column))
            params.append(value)
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), tuple(params)


def load_ledger(query: LedgerQuery, registered: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The `GET /v2/trail` body for ``query``: an absent `trail.db` (or one without a ``decisions`` table) is an empty
    ledger and is never created; `StoreUnavailableError` when it exists but cannot be read. One prefiltered scan
    (`_prefilter`, `may_match_preset`) feeds ``total_count``, ``facets`` and the page."""
    query = _resolve_repo(query, registered)
    slugs, public = frozenset(registered), redactor(path_prefixes(registered))
    try:
        histories = events.histories(("decision.asked", "round.opened", "observation.recorded"))
        rows = _answers(slugs, public, histories)
        rounds = recorded_rounds(histories.values())
        runs = check_records(histories)
        flags: dict[str, list[str]] = {}
        with open_trail() as conn:
            if conn is not None and has_table(conn, "decisions"):
                with read_trail_snapshot(conn):
                    where, params = _prefilter(query, trail.workstream_column(conn, "decisions"))
                    flags = _audit_flags(conn, runs)
                    stored = _items(conn, "SELECT * FROM decisions" + where + _ORDER, params,
                                    sup=_superseded_map(conn), registered=slugs, flags=flags,
                                    public=public, preset=query.preset)
                    rows.extend(pair for pair in stored if pair[1]["code"] != "spawn_verify")
        for row in [*review_rows(rounds.values()), *runs]:
            item = build_item(row, superseded_by=[], registered=slugs, flags=flags)
            rows.append(((row["ts"], row["id"]), public(scrub_public({**item, "label": row["why"]}))))
        items, next_cursor, has_more = page(sorted(rows, reverse=True), query)
    except (sqlite3.Error, OSError, events.LedgerUnavailable) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    filtered = [i for _, i in rows if matches(i, query)]
    items = with_assignments(items, rounds=rounds)
    return {"items": items, "next_cursor": next_cursor, "has_more": has_more,
            "total_count": len(filtered), "facets": facets(filtered)}


def load_item(decision_id: str, registered: Mapping[str, Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """One ledger item by id (``None`` when absent), classified and flagged exactly like a `load_ledger` row."""
    try:
        with open_trail() as conn:
            if conn is None or not has_table(conn, "decisions"):
                return None
            with read_trail_snapshot(conn):
                if decision_id.startswith("e_"):
                    runs = check_records()
                    row = next((r for r in runs if r["id"] == decision_id), None)
                    if row is None:
                        return None
                    item = build_item(row, superseded_by=[], registered=frozenset(registered), flags=_audit_flags(conn, runs))
                    return dict(redactor(path_prefixes(registered))(scrub_public({**item, "label": row["why"]})))
                found = list(_items(conn, "SELECT * FROM decisions WHERE id = ?", (decision_id,),
                                    sup=_superseded_map(conn), registered=frozenset(registered),
                                    flags=_audit_flags(conn), public=redactor(path_prefixes(registered))))
    except (sqlite3.Error, OSError, events.LedgerUnavailable) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    return found[0][1] if found else None


MAX_CARD_ROWS = 50


def load_draft_rows(decision_id: str, registered: Mapping[str, Mapping[str, Any]]
                    ) -> Optional[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """``(item, card rows)`` from one read snapshot: the public item of ``decision_id`` (as `load_item` serves it) and
    the newest `MAX_CARD_ROWS` other active rows of its card (``[]`` without a card); ``None`` when absent (an
    absent store included). `StoreUnavailableError` when `trail.db` exists but cannot be read."""
    try:
        with open_trail() as conn:
            if conn is None or not has_table(conn, "decisions"):
                return None
            with read_trail_snapshot(conn):
                raw = conn.execute("SELECT card_id FROM decisions WHERE id = ?", (decision_id,)).fetchone()
                if raw is None:
                    return None
                sup, slugs = _superseded_map(conn), frozenset(registered)
                flags, public = _audit_flags(conn), redactor(path_prefixes(registered))

                def scan(where: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
                    return [i for _, i in _items(conn, "SELECT * FROM decisions WHERE " + where, params, sup=sup,
                                                 registered=slugs, flags=flags, public=public)]

                item = scan("id = ?", (decision_id,))[0]
                card = str(raw["card_id"] or "")
                siblings = scan("card_id = ? AND id != ?" + _ORDER + " LIMIT ?", (card, decision_id, MAX_CARD_ROWS)) \
                    if card.strip() else []
    except (sqlite3.Error, OSError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    return item, [s for s in siblings if not s["is_superseded"]]


def load_override_target(decision_id: str) -> Optional[bool]:
    """Whether decision ``decision_id`` `is_override_row` (what a correction may not supersede); ``None`` when it does
    not exist (an absent store included). `StoreUnavailableError` when `trail.db` exists but cannot be read."""
    try:
        with open_trail() as conn:
            raw = conn.execute("SELECT * FROM decisions WHERE id = ?", (decision_id,)).fetchone() \
                if conn is not None and has_table(conn, "decisions") else None
    except (sqlite3.Error, OSError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    if raw is None:
        return None
    row = row_to_dict(raw)
    return is_override_row(row["decision"], row["evidence"])


def audit_by_workstream(flagged: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    """The `flagged_on` rows grouped by their valid workstream slug (rows without one are global-only)."""
    out: dict[str, list[Mapping[str, Any]]] = {}
    for row in flagged:
        name = row.get("workstream")
        try:
            slug = validate_workstream_slug(name) if isinstance(name, str) else None
        except ValueError:
            slug = None
        if slug is not None:
            out.setdefault(slug, []).append(row)
    return out
