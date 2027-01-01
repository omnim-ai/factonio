"""One event history feeds the page, its facets, flags and deep links."""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from ..config.config import get_root_hermes_home_path, in_worker_context
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import (
    HOLDOUT_REDACTED, MECHANICAL_VERIFY_DECISIONS, contains_holdout_reference, scrub_host_paths, scrub_public,
)
from ..harness.public_evidence import public_receipt
from ..trail.audit import event_flags, is_non_enacting_kind
from ..trail.history import Histories, history_rows
from .. import ledger as events, trail
from ..ledger.questions import Question, questions
from . import taxonomy
from .assignments import recorded_rounds, with_assignments
from .evidence import finding_resolution
from .watermark import STORE_UNAVAILABLE, StoreUnavailableError, read_failure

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
PATH_REDACTED = "[path]"
_CURSOR_RE = re.compile(r"[A-Za-z0-9_-]+")
_LIMIT_RE = re.compile(r"[1-9][0-9]{0,2}")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DATETIME_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-][0-9]{2}:[0-9]{2})?"
)
_OVERRIDE_CODE_RE = re.compile(r"override_[a-z0-9][a-z0-9_.]{0,63}")  # also of a row whose own code has a dot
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


def is_override_row(code: Any, evidence: Any) -> bool:
    """Only a recorded override, not a note with a suggestive name."""
    return decision_kind(code, evidence) == "override"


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
    if row.get("type") == "note.recorded" and kind == "decision":
        kind = "correction" if row.get("supersedes_id") else "note"
        if cls.importance == "attention":
            cls = cls._replace(importance="key")
    label, result = row.get("label") or cls.label, _opt(row.get("result"))
    result_label, result_tone = taxonomy.classify_result(result)
    repo, kinds = _opt(row.get("repo_slug")), sorted(set(flags.get(str(row["id"]), ())))
    successors = list(superseded_by)
    resolution = finding_resolution(flagged=bool(kinds), is_override=kind == "override",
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
    return [item["code"], canonical, *_ALIASES.get(canonical, ()), item["label"], taxonomy.classify(canonical).label, taxonomy.humanize(canonical),
            item["kind"], item["result"], item["result_label"], item["why"], item["workstream"], item["repo"],
            item["card_id"], item["id"], item["actor"]]


_PRESET_TESTS: dict[str, Callable[[Mapping[str, Any]], bool]] = {
    "mine": lambda item: item["actor_kind"] == "human",
    "human": lambda item: item["code"] == "decision.made" and item["actor"] == "owner",
    "merges": lambda item: item["canonical_code"] == "land_change",
    FLAGGED_PRESET: lambda item: bool(item["flagged"]),
    "overrides": lambda item: item["kind"] == "override",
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


def _items(histories: Histories, registered: Mapping[str, Mapping[str, Any]], preset: str = "all") -> list[Keyed]:
    public = redactor(path_prefixes(registered))
    out = []
    try:
        flags = event_flags(histories)
        if preset == FLAGGED_PRESET:
            if not flags:
                return []
            histories = {n: h for n, h in histories.items() if any(e.id in flags for e in h)}
        for row in history_rows(histories):
            item = build_item(row, superseded_by=row["superseded_by"], registered=registered, flags=flags)
            if may_match_preset(item, preset):
                out.append(((row["ts"], row["id"]), dict(public(scrub_public(item)))))
    except (sqlite3.Error, OSError, events.LedgerUnavailable) as exc:
        raise StoreUnavailableError(read_failure(exc)) from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    return sorted(out, reverse=True)


def flagged_on(conn: Optional[sqlite3.Connection], registered: Mapping[str, Mapping[str, Any]],
               workstream: Optional[str] = None, histories: Histories | None = None) -> list[dict[str, Any]]:
    source = plan_histories() if histories is None else histories
    if workstream:
        source = {workstream: source.get(workstream, [])}
    return [dict(i, is_override=is_override_row(i["code"], i["evidence"]), is_reserved=True)
            for _, i in reversed(_items(source, registered, FLAGGED_PRESET))]


def human_counts_on(conn: Optional[sqlite3.Connection], names: Sequence[str]) -> dict[str, int]:
    histories = events.histories("decision.made")
    return {n: sum(e.type == "decision.made" and e.actor == "owner" for e in histories.get(n, [])) for n in names}


PAGE_EVENTS = tuple(events.TYPES)
# Only list reports opt in. A writer, even in the same process, still reads the complete ledger.
unreadable: ContextVar[tuple[str, ...]] = ContextVar("unreadable", default=())


def report_histories() -> tuple[dict[str, list[events.Event]], tuple[str, ...]]:
    from ..ledger import checks
    from ..ledger.questions import questions
    damaged: set[str] = set()
    histories = events.histories(PAGE_EVENTS, damaged=damaged)
    # Valid JSON need not be a valid question or check. Misdirected votes remain inconclusive.
    for name, history in histories.items():
        try:
            if any(not e.data for e in history):
                damaged.add(name)
                continue
            questions(history)
            checks.runs(history)
        except (events.LedgerUnavailable, KeyError, TypeError, ValueError, IndexError, AttributeError):
            damaged.add(name)
    for name in damaged:
        histories.pop(name, None)
    return histories, tuple(sorted(damaged))


@contextmanager
def readable_histories(workstream: str) -> Iterator[None]:
    """Read one Workstream as its page does: a damaged record of another one does not stop it. Its own, or a shared one, does."""
    from ..ledger.store import page_histories

    try:
        with events.page_snapshot():
            histories, damaged = report_histories()
            for name in damaged:
                if name == workstream or name == "factory" or name.startswith("repo:"):
                    from ..ledger.events import check_stream
                    try:
                        check_stream(name)
                    except ValueError:
                        name = "an unknown Workstream"
                    raise StoreUnavailableError(f"Factonio cannot read the record for {name}. Check your ledger backups before restoring one.")
            token = unreadable.set(damaged)
            try:
                with page_histories(PAGE_EVENTS, histories):
                    yield
            finally:
                unreadable.reset(token)
    except events.LedgerUnavailable as exc:
        raise StoreUnavailableError(read_failure(exc)) from exc


def plan_histories(only: str | None = None, *, damaged: set[str] | None = None) -> dict[str, list[events.Event]]:
    try:
        if not only:
            return events.histories(PAGE_EVENTS, damaged=damaged)
        from ..ledger import checks

        history = events.read(only)
        # Approval of commands is shared by the Repository, even for a single Workstream's page.
        repos = {f"repo:{r.data['slug']}" for r in checks.runs(history) if r.data["receipt"].get("owner_check") == "commands"}
        return {only: history, **{repo: events.read(repo) for repo in repos}}
    except events.LedgerUnavailable as exc:
        raise StoreUnavailableError(read_failure(exc)) from exc


def view_anchors(names: Iterable[str]) -> tuple[str | None, dict[str, str | None]]:
    try:
        if unreadable.get():
            # The normal SQL anchor inspects JSON even in the streams excluded from this report.
            shared = f"partial:{events.latest_id()}:{unreadable.get()}"
            return shared, dict.fromkeys(names, shared)
        return events.view_anchors(names)
    except events.LedgerUnavailable as exc:
        raise StoreUnavailableError(read_failure(exc)) from exc


def inbox_histories(only: str | None) -> tuple[dict[str, list[events.Event]], set[str]]:
    """The plan reader also needs questions, before it can even list Workstreams."""
    damaged: set[str] = set()
    histories = plan_histories(only, damaged=damaged)
    for name, history in histories.items():
        try:
            questions(history)
        except events.LedgerUnavailable:
            if only:  # an owner command asking for one count must not see a guessed zero
                raise
            damaged.add(name)
    return {name: h for name, h in histories.items() if name not in damaged}, damaged


def read_questions() -> list[Question]:
    from ..ledger.questions import all_questions
    from .worker_wait import current_question

    try:
        return [q for q in all_questions() if q.end or current_question(q)]
    except events.LedgerUnavailable as exc:
        raise StoreUnavailableError(read_failure(exc)) from exc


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


def _forge_replies() -> Iterator[dict[str, Any]]:
    """What GitHub last said about each landing that it did not carry out."""
    for stream, history in events.histories("action.requested").items():
        seen = set()
        for request, end in events.attempts(history, "land"):  # newest first, including a new attempt after a refusal
            data = request.data
            target = data.get("slug"), data.get("change_id")
            if target in seen:
                continue
            seen.add(target)
            result: dict[str, Any] = end.data.get("result", {}) if end else next((e.data["progress"] for e in reversed(history)
                if e.cause == request.id and e.data.get("kind") == "waiting"), {})
            if "forge_message" in result:
                yield dict(id=request.id, workstream=stream, at=(end or request).at, title=f"Landing Change #{target[1]}",
                           sentence=result["error"], repo=target[0], card_id=data.get("card_id"), unit=None, branch=data.get("branch"),
                           checking=end is None, refused=(target[1], data.get("head")) if end else None)


def _still_refused(delay: Mapping[str, Any], cached: Mapping[Any, Any]) -> bool:
    """A refusal is news only while the same commit of that Change is open and its Workstream is in use."""
    detail = cached.get(delay["workstream"], ({},))[0]
    changes = [u["change"] or {} for u in detail.get("units", ())]
    return any((c.get("change_id"), c.get("head_sha")) == delay["refused"] and c.get("state") not in ("merged", "closed") for c in changes)


def _delays(cached: dict[Any, Any], versions: dict[str, Any], waiting: Mapping[str, Any]) -> list[dict[str, Any]]:
    loose = []
    try:
        pending = {item["id"]: item for item in events.delayed()}
        pending.update({r["id"]: r for r in _forge_replies() if not r["refused"] or _still_refused(r, cached)})
        for delay in pending.values():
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
            status = {} if delay.get("checking") else {**waiting, "needs_you_count": detail["needs_you_count"] + 1}
            cached[name] = ({**detail, **status},
                            {**facts, "stuck": [*facts.get("stuck", ()), delay]})
            versions[name] = (versions[name], delay["id"])
    except events.LedgerUnavailable as exc:
        raise StoreUnavailableError(read_failure(exc)) from exc
    return loose


def _pending_workers(questions: list[Question], detail: Mapping[str, Any], facts: Mapping[str, Any]) -> Iterator[dict[str, Any]]:
    """Keep the saved choice visible even after Hermes has put its Card in the parent queue."""
    from .worker_wait import waiting

    answered = {q.end.id: q for q in questions if q.end and q.asked.data["kind"] == "worker_question"}
    if not answered or facts["closed"]:
        return
    history = events.read(detail["workstream"])
    for request in events.outstanding(history):
        if request.data["kind"] == "worker_question" and (q := answered.get(request.cause or "")):
            yield {**q.view(), **_question_target(q, detail, facts, {}), "quiet": True,
                   "delivery": "Answer saved. " + waiting(request, history),
                   "id": q.asked.id, "digest": q.asked.data["digest"], "at": q.asked.at,
                   "repository": q.asked.data["facts"]["repository"]}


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
    # The board alone may still name the unreadable Workstream. Never show that as an empty view.
    for name in unreadable.get():
        cached.pop(name, None)
        versions.pop(name, None)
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
        changes: dict[str, Any] = {"units": _show_acceptance(detail["units"], by_stream[name])} if latest else {}
        opened.extend(_pending_workers(by_stream[name], detail, facts))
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
        cached[name] = ({**detail, **changes}, {**facts, "questions": opened})
        versions[name] = (versions[name], tuple((q.end or q.asked).id for q in by_stream[name]),
                          tuple((q["id"], q["delivery"]) for q in opened if "delivery" in q))
    return _delays(cached, versions, waiting)


def _resolve_repo(query: LedgerQuery, registered: Mapping[str, Mapping[str, Any]]) -> LedgerQuery:
    """A registered ``owner/name`` repo filter reads as its slug (rows store slugs)."""
    if query.repo is None or query.repo in registered:
        return query
    for slug, entry in registered.items():
        if isinstance(entry, Mapping) and str(entry.get("repo") or "").lower() == query.repo.lower():
            return replace(query, repo=slug)
    return query


def load_ledger(query: LedgerQuery, registered: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    query = _resolve_repo(query, registered)
    def build() -> tuple[list[Keyed], Any]:
        histories = {query.workstream: events.read(query.workstream)} if query.workstream else plan_histories()
        return _items(histories, registered, query.preset), recorded_rounds(histories.values())

    try:
        if query.workstream is None and query.preset == "all":
            from . import memo
            from .watermark import read_watermark
            version = read_watermark().token(), tuple(sorted(registered)), tuple(path_prefixes(registered)), unreadable.get()
            rows, rounds = memo.get_or_compute(("trail_rows",), version, build)
        else:
            rows, rounds = build()
        items, next_cursor, has_more = page(rows, query)
    except events.LedgerUnavailable as exc:
        raise StoreUnavailableError(read_failure(exc)) from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    filtered = [i for _, i in rows if matches(i, query)]
    items = with_assignments(items, rounds=rounds)
    return {"items": items, "next_cursor": next_cursor, "has_more": has_more,
            "total_count": len(filtered), "facets": facets(filtered)}


def load_item(decision_id: str, registered: Mapping[str, Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """One ledger item by id (``None`` when absent), classified and flagged exactly like a `load_ledger` row."""
    try:
        histories = events.containing(decision_id)
    except events.LedgerUnavailable as exc:
        raise StoreUnavailableError(read_failure(exc)) from exc
    found = [i for _, i in _items(histories, registered) if i["id"] == decision_id]
    return with_assignments(found, rounds=recorded_rounds(histories.values()))[0] if found else None


MAX_CARD_ROWS = 50


def load_draft_rows(decision_id: str, registered: Mapping[str, Mapping[str, Any]]
                    ) -> Optional[tuple[dict[str, Any], list[dict[str, Any]]]]:
    rows = _items(plan_histories(), registered)
    item = next((i for _, i in rows if i["id"] == decision_id), None)
    if item is None:
        return None
    return item, [i for _, i in rows if item["card_id"] and item["card_id"] == i["card_id"] and not i["is_superseded"]
                  and i["id"] != decision_id][:MAX_CARD_ROWS]


def load_override_target(decision_id: str) -> Optional[bool]:
    item = load_item(decision_id, {})
    return is_override_row(item["code"], item["evidence"]) if item else None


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
