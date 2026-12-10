"""Append-only `decisions`: logging, filtered queries, summaries, and the `/trail` payload contract."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import sqlite3
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional, Union

from ..config.config import WORKSTREAM_MODES
from ..foundation.validators import (
    OWNER_REPO_RE,
    decision_request_fingerprint,
    is_full_sha,
    parse_forge_repo_spec,
    require_clean_str,
    validate_default_branch,
    validate_full_sha,
    validate_idempotency_key,
    validate_pr_number,
    validate_repo_path,
    validate_unit_slug,
)
from ..foundation.vocabulary import (
    BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY,
    BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY,
    GATE_VERIFY_ON_CI_POLICIES,
    HOLDOUT_REDACTED,
    HOOK_KINDS,
    MECHANICAL_VERIFY_DECISIONS,
    MECHANICAL_VERIFY_STATUSES,
    TRAIL_SIGNALS,
    canonical_or_legacy,
    contains_holdout_reference,
    duration_or_none,
    is_public_hook_name,
    is_utf8_text,
    mechanical_check_failed_flags,
    scrub_public,
    timeout_or_none,
)
from .audit import audit_trail_evidence, audit_trail_on_conn
from .live_progress import canonical_repo_key
from .store import (
    DEFAULT_LIMIT,
    clamp_limit,
    enrich,
    facade,
    filter_sql,
    now_iso,
    query_trail_ro,
    read_trail_snapshot,
    resolve_db_path,
    resolve_repo_slug,
    trail_db_exists,
    row_to_dict,
    row_workstream,
    with_retry,
    workstream_column,
)

logger = logging.getLogger("factonio.trail")

_SEARCH_COLUMNS = ("decision", "why", "result", "card_id", "workstream", "repo_slug", "evidence_json")
MAX_QUERY_CHARS = 200

# Decisions only Factonio itself records: user- and agent-facing logging surfaces may never forge them.
RESERVED_SYSTEM_DECISIONS: frozenset[str] = frozenset({
    *MECHANICAL_VERIFY_DECISIONS, "phase_3a", "spawn_verify", "verify_panel",
    "verify_panel_consensus", "land_change", "publish_change", "change_gate", "restack_change", "close_change",
    # Retired system decision names stay reserved so no note can forge or supersede a historical system row.
    "merge_pr", "publish_pr", "pr_gate", "restack_pr", "close_pr",
    "close_workstream",
    "archive_workstream", "start_workstream", "escaped_regression", "spawn_implement", "spawn_build", "spawn_design",
    "skip_design", "spawn_arena", "spawn_arena_judge", "evaluate_arena", "harness_approval", "harness_audit", "harness_migrate",
    "bootstrap_verify", "update_repo", "issue_intake_triage", "issue_intake_verify_fix", "skill_eval",
    # Owner-only: written by the countersign CLI / Desktop action (`trail.countersign`), never by an agent tool.
    "countersign_rejection",
})


def validate_user_decision(decision: str) -> str:
    """``decision`` unchanged unless it names a `RESERVED_SYSTEM_DECISIONS` entry (case-insensitively, ignoring
    surrounding whitespace), which raises ``ValueError``; human/agent decisions (``pivot``, ``note``, ...) pass."""
    if not isinstance(decision, str):
        raise ValueError(f"decision must be a string; got {type(decision).__name__}")
    if decision.strip().lower() in RESERVED_SYSTEM_DECISIONS:
        raise ValueError(f"decision {decision.strip()!r} is reserved for Factonio's own system transitions")
    return decision


class IdempotencyConflictError(ValueError):
    """An ``idempotency_key`` already committed for a different decision request (HTTP ``409``)."""


class DecisionNotFoundError(LookupError, ValueError):
    """A ``supersedes_id`` that names no existing decision (a ``ValueError`` too, for older callers)."""


def _check_supersedes_target(conn: sqlite3.Connection, sup: str, *, reject_reserved: bool) -> None:
    """``DecisionNotFoundError`` unless ``sup`` names an existing row; ``ValueError`` when (``reject_reserved``) it
    is a reserved system decision."""
    row = conn.execute("SELECT decision FROM decisions WHERE id = ?", (sup,)).fetchone()
    if row is None:
        raise DecisionNotFoundError(f"supersedes_id {sup!r} does not reference an existing decision")
    if reject_reserved and str(row[0] or "").strip().lower() in RESERVED_SYSTEM_DECISIONS:
        raise ValueError(f"supersedes_id {sup!r} references a reserved system decision and cannot be superseded")


def log_decision(
    decision: str,
    *,
    workstream: Optional[str] = None,
    repo_slug: Optional[str] = None,
    phase: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: Optional[str] = None,
    why: Optional[str] = None,
    evidence: Optional[Mapping[str, Any]] = None,
    result: Optional[str] = None,
    supersedes_id: Optional[str] = None,
    db_path: Optional[Path] = None,
    reject_reserved: bool = False,
    idempotency_key: Optional[str] = None,
) -> dict[str, Any]:
    """Append one decision row and return it (enriched like `query_decisions`).

    Raises ``ValueError`` for an empty decision, non-object evidence, a ``supersedes_id`` that does not
    reference an existing row (`DecisionNotFoundError`), or (``reject_reserved``: user- and agent-facing surfaces) a
    reserved system decision either logged or targeted by ``supersedes_id``. Every free-text field (including
    ``repo_slug`` and ``phase``) and the evidence pass through `scrub_public` before they are persisted. With an
    ``idempotency_key`` see `log_decision_idempotent` (a replay returns the stored row).
    """
    row, _ = _append_decision(
        decision, workstream=workstream, repo_slug=repo_slug, phase=phase, card_id=card_id, actor=actor, why=why,
        evidence=evidence, result=result, supersedes_id=supersedes_id, db_path=db_path,
        reject_reserved=reject_reserved, idempotency_key=idempotency_key,
    )
    return row


def log_decision_idempotent(decision: str, **kwargs: Any) -> tuple[dict[str, Any], bool]:
    """`log_decision` returning ``(row, replayed)``.

    A committed ``idempotency_key`` with the same request fingerprint returns the stored row with
    ``replayed=True`` and writes nothing; a different fingerprint raises `IdempotencyConflictError`. Rejected
    requests (``ValueError``, `DecisionNotFoundError`) never record the key.
    """
    row, status = _append_decision(decision, **kwargs)
    return row, status == "replayed"


def log_decision_once(
    decision: str, *, existing: Callable[[sqlite3.Connection], Optional[str]],
    request_evidence: Optional[Mapping[str, Any]] = None, **kwargs: Any,
) -> tuple[dict[str, Any], str]:
    """`log_decision_idempotent` that appends at most one row per ``existing`` identity: ``(row, status)``.

    In the same ``BEGIN IMMEDIATE`` transaction as the append: a committed ``idempotency_key`` replays
    (``"replayed"``); else ``existing(conn)`` names an already recorded row id, which is returned (``"existing"``)
    and the key, if any, is bound to it; else the row is appended (``"written"``). ``request_evidence`` (default:
    the evidence) is what the key's request fingerprint covers, so mutable observations can stay out of it.
    """
    return _append_decision(decision, existing=existing, request_evidence=request_evidence, **kwargs)


def _public(value: Any) -> str:
    return str(scrub_public(str(value or "").strip()))


def _decision_evidence(evidence: Optional[Mapping[str, Any]]) -> Any:
    """``evidence`` as plain JSON values (non-JSON scalars such as paths become strings)."""
    if evidence is None:
        return {}
    if not isinstance(evidence, Mapping):
        raise ValueError("evidence must be a JSON object (mapping)")
    return json.loads(json.dumps(dict(evidence), default=str))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _append_decision(
    decision: str,
    *,
    workstream: Optional[str] = None,
    repo_slug: Optional[str] = None,
    phase: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: Optional[str] = None,
    why: Optional[str] = None,
    evidence: Optional[Mapping[str, Any]] = None,
    result: Optional[str] = None,
    supersedes_id: Optional[str] = None,
    db_path: Optional[Path] = None,
    reject_reserved: bool = False,
    idempotency_key: Optional[str] = None,
    existing: Optional[Callable[[sqlite3.Connection], Optional[str]]] = None,
    request_evidence: Optional[Mapping[str, Any]] = None,
) -> tuple[dict[str, Any], str]:
    text = str(decision or "").strip()
    if not text:
        raise ValueError("decision must be a non-empty string")
    if reject_reserved:
        validate_user_decision(text)
    plain_evidence = _decision_evidence(evidence)
    # Round-trip first so non-JSON values (paths, ...) are scrubbed in the exact text form they are stored in.
    evidence_json = json.dumps(scrub_public(plain_evidence), sort_keys=True)
    sup = str(supersedes_id).strip() if supersedes_id else None
    repo = resolve_repo_slug(repo_slug)
    idem: Optional[tuple[str, str]] = None
    if idempotency_key is not None:
        key = validate_idempotency_key(idempotency_key)
        request_hash = decision_request_fingerprint(
            decision=text, actor=str(actor or "").strip() or "orchestrator", phase=phase, why=why,
            workstream=workstream, repo_slug=repo, card_id=card_id, result=result, supersedes_id=sup,
            evidence=plain_evidence if request_evidence is None else _decision_evidence(request_evidence),
        )
        idem = (_sha256(key), request_hash)
    if sup is not None and not trail_db_exists(resolve_db_path(db_path)):
        raise DecisionNotFoundError(f"supersedes_id {sup!r} does not reference an existing decision")
    row_id = f"d_{uuid.uuid4().hex[:12]}"
    values = (
        row_id, now_iso(), _public(workstream), _public(repo), _public(phase), _public(card_id),
        _public(actor) or "orchestrator", _public(text), _public(why), evidence_json, _public(result), sup,
    )

    def _append() -> tuple[dict[str, Any], str]:
        with closing(facade()._connect(db_path, retry=False)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                stored_id, status = _append_in_transaction(conn, values, idem, reject_reserved=reject_reserved,
                                                           existing=existing)
                stored = conn.execute("SELECT * FROM decisions WHERE id = ?", (stored_id,)).fetchone()
                row = enrich(conn, [stored])[0]
                # A replay wrote nothing: release the write lock without a commit.
                if status == "replayed":
                    conn.rollback()
                else:
                    conn.commit()
            except BaseException:
                conn.rollback()
                raise
            return row, status

    row, status = with_retry(_append)
    if status == "written":
        _notify_written(row)
    return row, status


# Observers of every committed new decision row (e.g. the live OTLP exporter), notified after the commit with a deep
# copy of the enriched row; replays and existing rows never notify, and an observer failure never affects the trail.
WrittenListener = Callable[[dict[str, Any]], None]
_WRITTEN_LISTENERS: list[WrittenListener] = []


def add_written_listener(listener: WrittenListener) -> None:
    """Register ``listener`` once for every decision row actually written (status ``written``)."""
    if listener not in _WRITTEN_LISTENERS:
        _WRITTEN_LISTENERS.append(listener)


def _notify_written(row: Mapping[str, Any]) -> None:
    for listener in list(_WRITTEN_LISTENERS):
        try:
            listener(copy.deepcopy(dict(row)))
        except Exception as exc:
            logger.debug("trail written listener %r failed: %s", listener, exc)


_APPEND_SQL = (
    "INSERT INTO decisions(id, ts, workstream, repo_slug, phase, card_id, actor, decision, why, evidence_json, result,"
    " supersedes_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _append_in_transaction(
    conn: sqlite3.Connection, values: tuple[Any, ...], idem: Optional[tuple[str, str]], *, reject_reserved: bool,
    existing: Optional[Callable[[sqlite3.Connection], Optional[str]]] = None,
) -> tuple[str, str]:
    """Inside one write transaction: ``(row id, "written" | "replayed" | "existing")`` (nothing appended unless
    ``"written"``; an ``"existing"`` row gets the idempotency key bound)."""
    row_id, sup = values[0], values[-1]
    if idem is not None:
        known = conn.execute(
            "SELECT request_hash, decision_id FROM decision_idempotency WHERE key_hash = ?", (idem[0],)
        ).fetchone()
        if known is not None:
            if known[0] != idem[1]:
                raise IdempotencyConflictError("idempotency_key was already used for a different decision request")
            # A `with_retry` rerun after a commit that landed before a transient error finds its own row: not a replay.
            return str(known[1]), "written" if known[1] == row_id else "replayed"
    if sup is not None:
        _check_supersedes_target(conn, sup, reject_reserved=reject_reserved)
    # Idempotent under retry: a commit that landed before a transient error is not duplicated.
    if conn.execute("SELECT 1 FROM decisions WHERE id = ?", (row_id,)).fetchone() is not None:
        return str(row_id), "written"
    found = existing(conn) if existing is not None else None
    if found is None:
        conn.execute(_APPEND_SQL, values)
    if idem is not None:
        conn.execute(
            "INSERT INTO decision_idempotency(key_hash, request_hash, decision_id, created_at) VALUES (?, ?, ?, ?)",
            (idem[0], idem[1], found or row_id, values[1]),
        )
    return (str(found), "existing") if found is not None else (str(row_id), "written")


def record_transition(decision: str, **kwargs: Any) -> Optional[dict[str, Any]]:
    """Best-effort automatic transition logging: a trail failure never breaks the factory."""
    try:
        return facade().log_decision(decision, **kwargs)
    except Exception as exc:
        logger.warning("factonio trail: failed to record %s: %s", decision, exc)
        return None


def _validate_trail_filters(
    actor: Optional[str], q: Optional[str], signal: Optional[str], include_superseded: Optional[bool]
) -> None:
    """Fail closed on malformed additive filters (``ValueError``; the API maps it to ``422``)."""
    for name, value in (("actor", actor), ("q", q)):
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{name} must be a string; got {type(value).__name__}")
    if q is not None and len(q) > MAX_QUERY_CHARS:
        raise ValueError(f"q must be at most {MAX_QUERY_CHARS} characters")
    if signal is not None and signal not in TRAIL_SIGNALS:
        raise ValueError(f"signal must be one of {', '.join(TRAIL_SIGNALS)}; got {signal!r}")
    if include_superseded is not None and not isinstance(include_superseded, bool):
        raise ValueError(f"include_superseded must be a boolean; got {type(include_superseded).__name__}")


def _public_texts(value: Any) -> Iterator[str]:
    """Every decoded key and scalar of a scrubbed value, as plain text (no JSON escaping)."""
    if isinstance(value, Mapping):
        for k, v in value.items():
            yield str(k)
            yield from _public_texts(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _public_texts(v)
    elif value is not None:
        yield str(value)


def _public_workstream_names(names: Optional[Mapping[str, Any]]) -> dict[str, str]:
    """``{workstream: case-folded name}`` of ``extra_workstream_names`` entries whose workstream and name are clean strings."""
    if not isinstance(names, Mapping):
        return {}
    return {
        workstream: name.casefold()
        for workstream, name in names.items()
        if isinstance(workstream, str) and isinstance(name, str) and name.strip()
        and not contains_holdout_reference(workstream) and not contains_holdout_reference(name)
    }


def _public_match(row: sqlite3.Row, needle: str, workstream_names: Optional[Mapping[str, str]] = None) -> bool:
    """Case-folded ``needle`` occurs in the row's decoded public (scrubbed) text or in its workstream's extra name
    (``workstream_names`` from `_public_workstream_names`); redacted content never matches."""
    if workstream_names and needle in workstream_names.get(str(row_workstream(row) or ""), ""):
        return True
    for col in _SEARCH_COLUMNS:
        raw = row_workstream(row) if col == "workstream" else row[col]
        if col == "evidence_json":
            try:
                value: Any = json.loads(raw or "{}")
            except ValueError:
                value = {}
        else:
            value = str(raw or "")
        if any(needle in text.casefold() for text in _public_texts(scrub_public(value))):
            return True
    return False


def _finding_ids(audit: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    """Audit-flagged row ids: ``(evidence findings, unclosed escalations)``.

    Unclosed escalations stay separate because a routine poll's ``blocked`` is a wait, not an escalation.
    """
    evidence: set[str] = set()
    escalations: set[str] = set()
    for f in audit.get("findings") or []:
        if f.get("decision_id"):
            (escalations if f.get("kind") == "unclosed_escalation" else evidence).add(str(f["decision_id"]))
    return sorted(evidence), sorted(escalations)


def _attention_ids_on_conn(conn: sqlite3.Connection, scope: Mapping[str, Any], path: Path) -> tuple[list[str], list[str]]:
    """`_finding_ids` of the audit over ``scope`` (``workstream`` / ``repo`` / ``phase`` / ``card_id``): on the
    caller's ``conn`` and snapshot, unless the `audit_trail_evidence` facade seam is patched (then the seam is called)."""
    keys = {k: scope.get(k) for k in ("workstream", "repo", "phase", "card_id")}
    seam = facade().audit_trail_evidence
    if seam is audit_trail_evidence:
        return _finding_ids(audit_trail_on_conn(conn, **keys))
    return _finding_ids(seam(**keys, db_path=path))


def _where(
    conn: sqlite3.Connection, f: Mapping[str, Any], ids: Optional[tuple[list[str], list[str]]], alias: str = ""
) -> tuple[str, list[Any]]:
    return filter_sql(
        workstream=f.get("workstream"), repo=f.get("repo"), phase=f.get("phase"), card_id=f.get("card_id"),
        since=f.get("since"), alias=alias, actor=f.get("actor"), q=f.get("q"), signal=f.get("signal"),
        include_superseded=f.get("include_superseded"), attention_ids=ids,
        workstream_col=workstream_column(conn, "decisions"),
    )


def _needle(q: Any) -> str:
    return q.strip().casefold() if isinstance(q, str) else ""


def _query_decisions_on_conn(
    conn: sqlite3.Connection, f: Mapping[str, Any], ids: Optional[tuple[list[str], list[str]]], cap: int
) -> list[dict[str, Any]]:
    """Newest-first enriched rows matching filters ``f`` (at most ``cap``) on the caller's ``conn``."""
    where_sql, params = _where(conn, f, ids)
    needle = _needle(f.get("q"))
    if not needle:
        rows = conn.execute(
            f"SELECT * FROM decisions{where_sql} ORDER BY ts DESC, rowid DESC LIMIT ?", [*params, cap]
        ).fetchall()
        return enrich(conn, rows)
    names = _public_workstream_names(f.get("extra_workstream_names"))
    rows = []
    for row in conn.execute(f"SELECT * FROM decisions{where_sql} ORDER BY ts DESC, rowid DESC", params):
        if _public_match(row, needle, names):
            rows.append(row)
            if len(rows) >= cap:
                break
    return enrich(conn, rows)


def _summarize_trail_on_conn(
    conn: sqlite3.Connection, f: Mapping[str, Any], ids: Optional[tuple[list[str], list[str]]]
) -> dict[str, Any]:
    """Unclipped aggregate counts over every row matching filters ``f`` on the caller's ``conn``."""
    where_sql, params = _where(conn, f, ids, alias="d")
    rows = conn.execute(
        f"""
        SELECT d.*,
               EXISTS(SELECT 1 FROM decisions s WHERE s.supersedes_id = d.id) AS superseded
          FROM decisions d{where_sql}
        """,
        params,
    ).fetchall()
    needle = _needle(f.get("q"))
    if needle:
        names = _public_workstream_names(f.get("extra_workstream_names"))
        rows = [r for r in rows if _public_match(r, needle, names)]
    if not rows:
        return _empty_summary()
    superseded = sum(1 for r in rows if r["superseded"])
    return {
        "total": len(rows),
        "active": len(rows) - superseded,
        "superseded": superseded,
        "by_phase": dict(sorted(Counter(r["phase"] or "unknown" for r in rows).items())),
        "by_actor": dict(sorted(Counter(r["actor"] or "unknown" for r in rows).items())),
        "by_workstream": dict(sorted(Counter(row_workstream(r) or "unknown" for r in rows).items())),
        "latest_ts": max(r["ts"] for r in rows),
    }


def _attention_scope_ids(
    conn: sqlite3.Connection, f: Mapping[str, Any], path: Path
) -> Optional[tuple[list[str], list[str]]]:
    return _attention_ids_on_conn(conn, f, path) if f.get("signal") == "attention" else None


def query_decisions(
    *,
    workstream: Optional[str] = None,
    repo: Optional[str] = None,
    phase: Optional[str] = None,
    card_id: Optional[str] = None,
    limit: Any = DEFAULT_LIMIT,
    since: Optional[str] = None,
    db_path: Optional[Path] = None,
    actor: Optional[str] = None,
    q: Optional[str] = None,
    signal: Optional[str] = None,
    include_superseded: Optional[bool] = None,
    extra_workstream_names: Optional[Mapping[str, str]] = None,
) -> list[dict[str, Any]]:
    """Return matching decisions newest-first, each with `evidence`, `superseded_by`, `is_superseded`.

    Read-only (``mode=ro``): one connection and one read snapshot cover the rows, their supersession map and the
    ``signal=attention`` audit ids. ``actor`` matches exactly; ``q`` is a case-insensitive substring of the
    row's public (holdout-scrubbed) text or of its workstream's ``extra_workstream_names`` entry (e.g. a human
    workstream name); ``signal`` is ``all`` / ``key`` (routine ticks folded away) /
    ``attention`` (active audit findings, escapes and failures); ``include_superseded=False`` keeps
    only active rows. Raises ``ValueError`` for malformed filters.
    """
    _validate_trail_filters(actor, q, signal, include_superseded)
    path = resolve_db_path(db_path)
    if not trail_db_exists(path):
        return []
    f = {"workstream": workstream, "repo": repo, "phase": phase, "card_id": card_id, "since": since, "actor": actor,
         "q": q, "signal": signal, "include_superseded": include_superseded,
         "extra_workstream_names": extra_workstream_names}
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        return _query_decisions_on_conn(conn, f, _attention_scope_ids(conn, f, path), clamp_limit(limit))


def query_decisions_safe(
    *,
    workstream: Optional[str] = None,
    phase: Optional[str] = None,
    limit: Any = DEFAULT_LIMIT,
    db_path: Optional[Path] = None,
    include_superseded: Optional[bool] = None,
    query_fn: Optional[Callable[..., list[dict[str, Any]]]] = None,
) -> Optional[list[dict[str, Any]]]:
    """`query_decisions` (or ``query_fn``) that fails closed: ``None`` when `trail.db` is unreadable or a
    filter is rejected (``sqlite3.Error`` / ``OSError`` / ``ValueError``), so callers never see a raise."""
    fn = query_fn or facade().query_decisions
    try:
        return fn(workstream=workstream, phase=phase, limit=limit, db_path=db_path, include_superseded=include_superseded)
    except (sqlite3.Error, OSError, ValueError):
        return None


def query_decisions_by_name(
    decision: str,
    *,
    workstream: Optional[str] = None,
    phase: Optional[str] = None,
    since: Optional[str] = None,
    include_superseded: Optional[bool] = None,
    db_path: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """Every ``decision``-named row (exact name), newest first and never windowed: no ``LIMIT``, so a governing
    lookup cannot lose its row behind newer unrelated rows. ``workstream`` / ``phase`` / ``since`` /
    ``include_superseded`` filter like `query_decisions`.

    Read-only (``mode=ro``) over one connection and one read snapshot; an absent `trail.db` yields ``[]`` and is
    never created. Raises ``ValueError`` for a blank / non-string ``decision`` or a non-bool ``include_superseded``.
    """
    if not isinstance(decision, str) or not decision.strip():
        raise ValueError("decision must be a non-empty string")
    _validate_trail_filters(None, None, None, include_superseded)
    path = resolve_db_path(db_path)
    if not trail_db_exists(path):
        return []
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        where_sql, params = filter_sql(
            workstream=workstream, repo=None, phase=phase, card_id=None, since=since,
            include_superseded=include_superseded, workstream_col=workstream_column(conn, "decisions"),
        )
        clause = f"{where_sql} AND decision = ?" if where_sql else " WHERE decision = ?"
        rows = conn.execute(
            f"SELECT * FROM decisions{clause} ORDER BY ts DESC, rowid DESC", [*params, decision]
        ).fetchall()
        return enrich(conn, rows)


def query_decisions_by_name_safe(
    decision: str,
    *,
    workstream: Optional[str] = None,
    phase: Optional[str] = None,
    since: Optional[str] = None,
    include_superseded: Optional[bool] = None,
    db_path: Optional[Path] = None,
) -> Optional[list[dict[str, Any]]]:
    """`query_decisions_by_name` that fails closed: ``None`` when `trail.db` is unreadable or an argument is
    rejected (``sqlite3.Error`` / ``OSError`` / ``ValueError``), so pure-core callers never see a raise."""
    try:
        return facade().query_decisions_by_name(
            decision, workstream=workstream, phase=phase, since=since, include_superseded=include_superseded,
            db_path=db_path,
        )
    except (sqlite3.Error, OSError, ValueError):
        return None


def get_decision(decision_id: str, *, db_path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """One decision by id (enriched like `query_decisions`), or ``None`` when absent. Read-only."""
    key = str(decision_id or "").strip()
    path = resolve_db_path(db_path)
    if not key or not path.is_file():
        return None
    with closing(query_trail_ro(path)) as conn:
        row = conn.execute("SELECT * FROM decisions WHERE id = ?", (key,)).fetchone()
        return enrich(conn, [row])[0] if row is not None else None


def _empty_summary() -> dict[str, Any]:
    return {
        "total": 0,
        "active": 0,
        "superseded": 0,
        "by_phase": {},
        "by_actor": {},
        "by_workstream": {},
        "latest_ts": None,
    }


def summarize_trail(
    *,
    workstream: Optional[str] = None,
    repo: Optional[str] = None,
    phase: Optional[str] = None,
    card_id: Optional[str] = None,
    since: Optional[str] = None,
    db_path: Optional[Path] = None,
    actor: Optional[str] = None,
    q: Optional[str] = None,
    signal: Optional[str] = None,
    include_superseded: Optional[bool] = None,
    extra_workstream_names: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """Aggregate counts over every matching decision (not truncated by any display limit). Read-only, over one
    connection and one read snapshot.

    ``q`` / ``extra_workstream_names`` match exactly like `query_decisions`.
    """
    _validate_trail_filters(actor, q, signal, include_superseded)
    path = resolve_db_path(db_path)
    if not trail_db_exists(path):
        return _empty_summary()
    f = {"workstream": workstream, "repo": repo, "phase": phase, "card_id": card_id, "since": since, "actor": actor,
         "q": q, "signal": signal, "include_superseded": include_superseded,
         "extra_workstream_names": extra_workstream_names}
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        return _summarize_trail_on_conn(conn, f, _attention_scope_ids(conn, f, path))


def _payload_on_one_snapshot(f: Mapping[str, Any], cap: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``(decisions, summary)`` paired from one read-only connection and one read snapshot of `trail.db`, with
    the ``signal=attention`` audit ids computed once for both."""
    path = resolve_db_path(f.get("db_path"))
    if not trail_db_exists(path):
        return [], _empty_summary()
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        ids = _attention_scope_ids(conn, f, path)
        return _query_decisions_on_conn(conn, f, ids, cap), _summarize_trail_on_conn(conn, f, ids)


def trail_payload(
    *,
    workstream: Optional[str] = None,
    repo: Optional[str] = None,
    phase: Optional[str] = None,
    card_id: Optional[str] = None,
    limit: Any = DEFAULT_LIMIT,
    db_path: Optional[Path] = None,
    actor: Optional[str] = None,
    q: Optional[str] = None,
    signal: Optional[str] = None,
    include_superseded: Optional[bool] = None,
    extra_workstream_names: Optional[Mapping[str, str]] = None,
) -> dict[str, Any]:
    """The `{decisions, summary, filters}` contract shared by the REST API and `--json` CLI.

    ``decisions`` and ``summary`` come from one read-only connection and one read snapshot, so a concurrent
    append can never tear the pair (patched `query_decisions` / `summarize_trail` facade seams are called instead).
    ``filters`` keeps the legacy keys exactly; ``actor`` / ``q`` / ``signal`` / ``include_superseded``
    appear in it only when passed (not ``None``). ``extra_workstream_names`` (``{workstream: name}``) lets ``q``
    also match a workstream's human name; it is never echoed in ``filters``.
    """
    _validate_trail_filters(actor, q, signal, include_superseded)
    clamped = clamp_limit(limit)
    filters: dict[str, Any] = {
        "workstream": workstream or None,
        "repo": repo or None,
        "phase": phase or None,
        "card_id": card_id or None,
        "limit": clamped,
    }
    extra = {"actor": actor, "q": q, "signal": signal, "include_superseded": include_superseded}
    filters.update({k: v for k, v in extra.items() if v is not None})
    query: dict[str, Any] = {"workstream": workstream, "repo": repo, "phase": phase, "card_id": card_id, "db_path": db_path,
                             **extra}
    if extra_workstream_names is not None:
        query["extra_workstream_names"] = extra_workstream_names
    seams = facade()
    if seams.query_decisions is query_decisions and seams.summarize_trail is summarize_trail:
        decisions, summary = _payload_on_one_snapshot(query, clamped)
    else:
        decisions, summary = seams.query_decisions(limit=clamped, **query), seams.summarize_trail(**query)
    return {"decisions": decisions, "summary": summary, "filters": filters}


def _evidence_mode(ev: Mapping[str, Any]) -> Optional[str]:
    raw = ev["mode"] if "mode" in ev else ev.get("kind")
    mode = raw.strip().lower() if isinstance(raw, str) else ""
    return mode if mode in WORKSTREAM_MODES else None


def workstream_modes_from_trail(workstreams: Iterable[str], *, db_path: Optional[Path] = None,
                                conn: Optional[sqlite3.Connection] = None) -> dict[str, dict[str, Any]]:
    """``{workstream: {mode, read_only}}`` from each workstream's newest valid ``start_workstream`` row.

    Strictly read-only: an absent, non-regular or unreadable `trail.db` yields ``{}`` and is never
    created or migrated. The row's evidence ``mode`` (historical rows: ``kind``) must be a known
    Workstream Mode, else the row is skipped; a present ``mode`` never falls back to ``kind``. A borrowed ``conn``
    is read as is (never closed) and its ``sqlite3.Error`` propagates.
    """
    wanted = sorted({str(t) for t in workstreams if t})
    rows = _read_rows_ro(
        resolve_db_path(db_path),
        "SELECT {ws} AS workstream, evidence_json FROM decisions WHERE decision = 'start_workstream' "
        f"AND {{ws}} IN ({','.join('?' for _ in wanted)}) ORDER BY ts DESC, rowid DESC",
        wanted, conn,
    ) if wanted else None
    modes: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        workstream = str(row["workstream"])
        if workstream in modes:
            continue
        try:
            ev = json.loads(row["evidence_json"] or "{}")
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        mode = _evidence_mode(ev)
        if mode is not None:
            modes[workstream] = {"mode": mode, "read_only": bool(ev.get("read_only")) or mode == "investigate"}
    return modes


# Change numbers are bounded to 18 digits so ``int()`` never hits the 4300-digit conversion limit; the URL is the
# forge's own (GitHub ``/pull/<n>`` or GitLab ``/-/merge_requests/<n>``, nested group paths included).
_REPO_PATH_RE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")
_PR_URL_RE = re.compile(
    r"\Ahttps://[a-z0-9.:-]+/([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+?)/(?:pull|-/merge_requests)/([0-9]{1,18})(?![0-9])"
)
_MERGED_PRS_SQL = (
    "SELECT d.{ws} AS workstream, d.decision, d.repo_slug, d.evidence_json FROM decisions d "
    "WHERE d.decision IN ('land_change', 'merge_pr') AND d.result = 'merged' "
    "AND NOT EXISTS (SELECT 1 FROM decisions s WHERE s.supersedes_id = d.id) "
    "ORDER BY d.ts DESC, d.rowid DESC"
)


def _wanted_workstreams(workstreams: Iterable[Any]) -> list[str]:
    return sorted({t for t in workstreams if isinstance(t, str) and t})


def _read_rows_ro(path: Path, sql: str, params: list[Any],
                  conn: Optional[sqlite3.Connection] = None) -> Optional[list[sqlite3.Row]]:
    """Rows from a read-only `trail.db` (never created or migrated), or ``None`` when absent/unreadable.

    ``sql`` spells the `decisions` Workstream column ``{ws}`` (`workstream_column`, so a pre-v4 store reads as is).
    A borrowed ``conn`` (the caller's open `trail.db` and read snapshot) is read instead: never closed, and its
    ``sqlite3.Error`` propagates so the caller fails closed."""
    if conn is not None:
        return list(conn.execute(sql.format(ws=workstream_column(conn, "decisions")), params).fetchall())
    if not path.is_file():
        return None
    try:
        with closing(facade()._open_trail_ro(path)) as conn:
            return conn.execute(sql.format(ws=workstream_column(conn, "decisions")), params).fetchall()
    except (sqlite3.Error, OSError):
        return None


def workstream_repos_from_trail(
    workstreams: Iterable[str], *, db_path: Optional[Path] = None, fail_closed: bool = False,
    conn: Optional[sqlite3.Connection] = None,
) -> dict[str, str]:
    """``{workstream: repo_slug}`` from each workstream's newest ``start_workstream`` row with a public, non-empty slug.

    Strictly read-only: an absent or unreadable `trail.db` yields ``{}``; barrier-tainted (or already redacted)
    slugs are skipped, or with ``fail_closed`` a tainted newest non-empty slug maps to ``HOLDOUT_REDACTED`` so no
    older row stands in for it.
    """
    wanted = _wanted_workstreams(workstreams)
    if not wanted:
        return {}
    return _newest_repo_slugs(_read_rows_ro(resolve_db_path(db_path), _start_repos_sql(wanted), wanted, conn),
                             fail_closed)


def workstream_repos_on_conn(
    conn: sqlite3.Connection, workstreams: Iterable[str], *, fail_closed: bool = False, any_decision: bool = False
) -> dict[str, str]:
    """`workstream_repos_from_trail` on an open read-only ``conn`` holding a ``decisions`` table; ``sqlite3.Error``
    (a missing column, a corrupt page) propagates instead of reading as ``{}``, even for no ``workstreams``.
    ``any_decision`` falls back to the newest slug of any decision when no ``start_workstream`` row has one."""
    wanted = _wanted_workstreams(workstreams)
    sql = (_any_repos_sql if any_decision else _start_repos_sql)(wanted).format(ws=workstream_column(conn, "decisions"))
    return _newest_repo_slugs(conn.execute(sql, wanted).fetchall(), fail_closed)


def _any_repos_sql(wanted: list[str]) -> str:
    return ("SELECT {ws} AS workstream, repo_slug FROM decisions "
            f"WHERE {{ws}} IN ({','.join('?' for _ in wanted)}) "
            "ORDER BY decision = 'start_workstream' DESC, ts DESC, rowid DESC")


def _start_repos_sql(wanted: list[str]) -> str:
    return ("SELECT {ws} AS workstream, repo_slug FROM decisions WHERE decision = 'start_workstream' "
            f"AND {{ws}} IN ({','.join('?' for _ in wanted)}) ORDER BY ts DESC, rowid DESC")


def _newest_repo_slugs(rows: Optional[Iterable[Any]], fail_closed: bool) -> dict[str, str]:
    repos: dict[str, str] = {}
    for row in rows or []:
        workstream, slug = str(row["workstream"]), str(row["repo_slug"] or "").strip()
        if workstream in repos or not slug:
            continue
        if slug != HOLDOUT_REDACTED and not contains_holdout_reference(slug):
            repos[workstream] = slug
        elif fail_closed:
            repos[workstream] = HOLDOUT_REDACTED
    return repos


def _canonical_repo(raw_slug: str, url: Any, number: int, aliases: Mapping[str, str]) -> Optional[str]:
    """Repository path for a ``land_change`` row: registry alias, else an ``owner/repo`` slug, else the change URL."""
    candidate: Optional[str] = None
    if raw_slug.lower() in aliases:
        candidate = aliases[raw_slug.lower()]
    elif OWNER_REPO_RE.match(raw_slug):
        candidate = raw_slug
    elif isinstance(url, str):
        m = _PR_URL_RE.search(url)
        if m and int(m.group(2)) == number:
            candidate = aliases.get(m.group(1).lower(), m.group(1))
    if candidate is None or contains_holdout_reference(candidate) or not _REPO_PATH_RE.fullmatch(candidate):
        return None
    return candidate


def _landed_local_branch(ev: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """``{"repo", "number": None, "change_id", "head_sha", "base_branch"}`` of a merged local branch Change: its
    repository path, branch, exact landed head and destination; ``None`` unless every field is valid."""
    try:
        branch = validate_default_branch(ev.get("change_id"))
        base = validate_default_branch(ev.get("base_branch"))
        head = validate_full_sha(ev.get("head_sha")).lower()
        repo = validate_repo_path(ev.get("repo"))
    except (TypeError, ValueError):
        return None
    return {"repo": repo, "number": None, "change_id": branch, "head_sha": head, "base_branch": base}


def _extract_merged_pr(row: Union[sqlite3.Row, Mapping[str, Any]], repo_aliases: Mapping[str, str]) -> Optional[dict[str, Any]]:
    """``{"repo": path | None, "number": int}`` from one merged numbered ``land_change`` row, or a merged local
    branch Change (`_landed_local_branch`, ``number`` ``None``); ``None`` when malformed.

    A historical read-only ``merge_pr`` row (pre-rename) settles only a positive integer ``change_id`` /
    ``pr_number``, never a local branch."""
    try:
        ev = json.loads(row["evidence_json"] or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(ev, dict):
        return None
    historical = "decision" in row.keys() and row["decision"] == "merge_pr"
    number = canonical_or_legacy(ev, "change_id", "pr_number") if historical else ev.get("change_id")
    if isinstance(number, str) and not historical:
        return _landed_local_branch(ev)
    if type(number) is not int or number < 1:
        return None
    raw_slug = str(row["repo_slug"] or "").strip()
    return {"repo": _canonical_repo(raw_slug, ev.get("url"), number, repo_aliases), "number": number}


def _card_pr_aliases(
    card_prs: Iterable[tuple[str, int]], repo_aliases: Mapping[str, str]
) -> tuple[set[tuple[str, int]], set[tuple[str, int]]]:
    """``(canonical, alias)`` lowercase ``(repo, number)`` keys for the PRs on one workstream's cards."""
    canonical: set[tuple[str, int]] = set()
    alias: set[tuple[str, int]] = set()
    for item in card_prs:
        repo, number = item if isinstance(item, tuple) and len(item) == 2 else (None, None)
        if not isinstance(repo, str) or not repo.strip() or type(number) is not int or number < 1:
            continue
        key = repo.strip().lower()
        canonical.add((key, number))
        alias.add((key, number))
        alias.update((a, number) for a, full in repo_aliases.items() if full.lower() == key)
        try:
            alias.add((parse_forge_repo_spec(repo.strip(), default_host=None)[1], number))
        except ValueError:
            pass
    return canonical, alias


def _merge_pr_matches(
    row_ws: str, raw_slug: str, entry: Mapping[str, Any], workstream: str,
    canonical: set[tuple[str, int]], alias: set[tuple[str, int]],
) -> bool:
    """A merged row belongs to ``workstream`` by its own ``workstream`` or by a PR present on the workstream's cards."""
    if row_ws == workstream:
        return True
    repo, number = entry["repo"], entry["number"]
    if repo is not None:
        return (repo.lower(), number) in canonical
    return bool(raw_slug) and (raw_slug.lower(), number) in alias


def _dedupe_merged(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per ``(repo, number)``; a repo-less entry is dropped when the same number has a repo. Landed local
    branches (``number`` ``None``) follow, one per ``(repo, change_id, head_sha, base_branch)``."""
    by_key: dict[tuple[str, int], dict[str, Any]] = {}
    local: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for e in entries:
        if e["number"] is None:
            local.setdefault((e["repo"].lower(), e["change_id"], e["head_sha"], e["base_branch"]), e)
        else:
            by_key.setdefault(((e["repo"] or "").lower(), e["number"]), e)
    numbered = {n for r, n in by_key if r}
    kept = [e for (r, n), e in by_key.items() if r or n not in numbered]
    return sorted(kept, key=lambda e: ((e["repo"] or "").lower(), e["number"])) + [local[k] for k in sorted(local)]


def merged_prs_from_trail(
    workstreams: Iterable[str],
    *,
    card_prs_by_workstream: Optional[Mapping[str, Iterable[tuple[str, int]]]] = None,
    repo_aliases: Optional[Mapping[str, str]] = None,
    db_path: Optional[Path] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> dict[str, list[dict[str, Any]]]:
    """``{workstream: [{"repo", "number"}, ...]}`` from non-superseded ``land_change`` rows with ``result = 'merged'``,
    then the workstream's own landed local branches (``number`` ``None``, see `_landed_local_branch`).

    A row matches a workstream by its ``workstream`` column or by ``(repo, change_id)`` against the PRs on that
    workstream's cards (``repo_aliases`` maps lowercase slugs / ``owner/repo`` to canonical ``owner/repo``).
    Strictly read-only: an absent or unreadable `trail.db` yields ``{}``. Barrier-tainted repos become ``None``.
    """
    wanted = _wanted_workstreams(workstreams)
    if not wanted:
        return {}
    rows = _read_rows_ro(resolve_db_path(db_path), _MERGED_PRS_SQL, [], conn)
    if rows is None:
        return {}
    aliases = {str(k).lower(): str(v) for k, v in (repo_aliases or {}).items()}
    by_card = card_prs_by_workstream or {}
    keys = {t: _card_pr_aliases(by_card.get(t) or (), aliases) for t in wanted}
    out: dict[str, list[dict[str, Any]]] = {t: [] for t in wanted}
    for row in rows:
        entry = _extract_merged_pr(row, aliases)
        if entry is None:
            continue
        row_ws, raw_slug = str(row["workstream"] or ""), str(row["repo_slug"] or "").strip()
        for t in wanted:
            if _merge_pr_matches(row_ws, raw_slug, entry, t, *keys[t]):
                out[t].append(dict(entry))
    return {t: _dedupe_merged(v) for t, v in out.items()}


_PUBLISHED_CHANGES_SQL = (
    "SELECT d.{ws} AS workstream, d.decision, d.evidence_json FROM decisions d "
    "WHERE d.decision IN ('publish_change', 'publish_pr') AND d.result = 'published' "
    "AND NOT EXISTS (SELECT 1 FROM decisions s WHERE s.supersedes_id = d.id) "
    "ORDER BY d.ts DESC, d.rowid DESC"
)


def _published_entry(row: Union[sqlite3.Row, Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """``{"repo", "branch", "base_branch", "head_sha", "change_id", "url"}`` of one published ``publish_change`` (or
    historical ``publish_pr``) row; ``None`` unless the change id is a positive int and repo / branch / head are valid.

    ``base_branch`` is ``None`` when absent or invalid; ``url`` is kept only when it is the forge URL of that change."""
    try:
        ev = json.loads(row["evidence_json"] or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(ev, dict):
        return None
    historical = row["decision"] == "publish_pr"
    number = canonical_or_legacy(ev, "change_id", "pr_number") if historical else ev.get("change_id")
    if type(number) is not int or number < 1:
        return None
    try:
        repo = validate_repo_path(ev.get("repo"))
        branch = validate_default_branch(ev.get("branch"))
        head = validate_full_sha(ev.get("head_sha")).lower()
    except (TypeError, ValueError):
        return None
    try:
        base: Optional[str] = validate_default_branch(ev.get("base_branch"))
    except (TypeError, ValueError):
        base = None
    url = ev.get("url")
    m = _PR_URL_RE.match(url) if isinstance(url, str) else None
    return {"repo": repo, "branch": branch, "base_branch": base, "head_sha": head, "change_id": number,
            "url": url if m and int(m.group(2)) == number else None}


def published_changes_from_trail(
    workstreams: Iterable[str], *, db_path: Optional[Path] = None, conn: Optional[sqlite3.Connection] = None
) -> dict[str, list[dict[str, Any]]]:
    """``{workstream: [published entry, ...]}`` (`_published_entry`) from non-superseded ``publish_change`` /
    historical ``publish_pr`` rows with ``result = 'published'``, newest first, one per ``(repo, branch, head_sha)``.

    A row belongs to a workstream by its own ``workstream`` column or, when that is blank (a CLI publish without
    ``--workstream``), to every requested workstream; consumers still require an exact target match. Strictly
    read-only: an absent or unreadable `trail.db` yields ``{}``.
    """
    wanted = _wanted_workstreams(workstreams)
    if not wanted:
        return {}
    rows = _read_rows_ro(resolve_db_path(db_path), _PUBLISHED_CHANGES_SQL, [], conn)
    if rows is None:
        return {}
    out: dict[str, list[dict[str, Any]]] = {t: [] for t in wanted}
    seen: dict[str, set[tuple[str, str, str]]] = {t: set() for t in wanted}
    for row in rows:
        entry = _published_entry(row)
        if entry is None:
            continue
        row_ws = str(row["workstream"] or "").strip()
        key = (entry["repo"].lower(), entry["branch"], entry["head_sha"])
        for t in [row_ws] if row_ws else wanted:
            if t in seen and key not in seen[t]:
                seen[t].add(key)
                out[t].append(dict(entry))
    return out


# Every panel / design / publish / merge decision the workstream summary reads: the exact `spawn_verify` /
# `verify_panel_consensus` / `countersign_rejection` names, merged `land_change` (or historical read-only `merge_pr`)
# rows, published `publish_change` (or historical `publish_pr`) rows, plus a case-insensitive ``design`` superset of
# the design approval / revision names (consumers re-filter).
# ``{ws}`` is the `decisions` Workstream column (`workstream_column`, so a pre-v4 store reads as is).
_GOVERNING_SQL = (
    "SELECT * FROM decisions WHERE {ws} IN ({workstreams}) "
    "AND (decision IN ('spawn_verify', 'verify_panel_consensus', 'countersign_rejection') "
    "OR (decision IN ('land_change', 'merge_pr') AND result = 'merged') "
    "OR (decision IN ('publish_change', 'publish_pr') AND result = 'published') "
    "OR decision LIKE '%design%') ORDER BY ts DESC, rowid DESC"
)
_GOVERNING_CHUNK = 500  # workstreams per statement, well under SQLite's bound-variable limit


def _governing_rows(conn: sqlite3.Connection, workstreams: list[str]) -> list[dict[str, Any]]:
    """Enriched governing rows of ``workstreams`` (chunked ``IN``, newest first per workstream) in one read
    transaction, so the rows and their supersession map come from one committed WAL revision."""
    with read_trail_snapshot(conn):
        col = workstream_column(conn, "decisions")
        rows: list[sqlite3.Row] = []
        for start in range(0, len(workstreams), _GOVERNING_CHUNK):
            chunk = workstreams[start:start + _GOVERNING_CHUNK]
            sql = _GOVERNING_SQL.format(ws=col, workstreams=",".join("?" for _ in chunk))
            rows += conn.execute(sql, chunk).fetchall()
        return enrich(conn, rows)


def governing_decisions_from_trail(
    workstreams: Iterable[str], *, db_path: Optional[Path] = None, conn: Optional[sqlite3.Connection] = None
) -> dict[str, Optional[list[dict[str, Any]]]]:
    """``{workstream: rows}``: every panel, design, ``countersign_rejection`` and merged ``land_change`` decision of
    each workstream, newest first, never windowed.

    Rows are enriched like `query_decisions`, so supersession counts any later row whatever its decision.
    One read-only connection and read transaction for all workstreams: an absent `trail.db` yields ``[]`` per
    workstream and is never created (or migrated); an unreadable, non-regular or corrupt one yields ``None`` per
    workstream (trail unknown). A borrowed ``conn`` is read as is (never closed; its ``sqlite3.Error`` propagates).
    """
    wanted = _wanted_workstreams(workstreams)
    if not wanted:
        return {}
    out: dict[str, Optional[list[dict[str, Any]]]] = {t: [] for t in wanted}
    if conn is not None:
        return _governing_by_workstream(out, _governing_rows(conn, wanted))
    try:
        path = resolve_db_path(db_path)
        if not trail_db_exists(path):
            return out
        with closing(query_trail_ro(path)) as conn:
            items = _governing_rows(conn, wanted)
    except (sqlite3.Error, OSError):
        return dict.fromkeys(wanted)
    return _governing_by_workstream(out, items)


def _governing_by_workstream(out: dict[str, Optional[list[dict[str, Any]]]], items: list[dict[str, Any]]
                             ) -> dict[str, Optional[list[dict[str, Any]]]]:
    for item in items:
        rows = out.get(item["workstream"])
        if rows is not None:
            rows.append(item)
    return out


# --- Mechanical Verification `mechanical_verify` receipts (read-only) ----------------------------------------

_ACTIVE_DV_SQL = (
    "SELECT d.* FROM decisions d WHERE d.decision IN ({decisions}) {where} "
    "AND NOT EXISTS (SELECT 1 FROM decisions s WHERE s.supersedes_id = d.id) ORDER BY d.ts DESC, d.rowid DESC"
)
_RECEIPT_DECISIONS = ",".join("?" for _ in MECHANICAL_VERIFY_DECISIONS)
_RESULT_STATUSES = tuple(s for s in MECHANICAL_VERIFY_STATUSES if s != "skipped")
_GateKey = tuple[str, str, tuple[str, Any]]  # (workstream, canonical repo slug, (target_mode, pr_number | branch))


def _receipt_lookup_target(
    target_mode: Any, head_sha: Any, pr_number: Any, branch: Any, base_branch: Any, unit: Any = None
) -> dict[str, Any]:
    """Validated exact-target filter for a receipt lookup; ``ValueError`` on any malformed input.

    ``unit`` always filters: a scoped receipt matches only its own unit and ``None`` only unscoped (legacy) receipts."""
    if target_mode not in ("pr", "local"):
        raise ValueError(f"target_mode must be 'pr' or 'local'; got {target_mode!r}")
    target: dict[str, Any] = {"target_mode": target_mode, "head_sha": validate_full_sha(head_sha, "head_sha")}
    if target_mode == "pr":
        target["pr_number"] = validate_pr_number(pr_number)
    else:
        require_clean_str(branch, "branch", non_empty=True)
        target["branch"] = branch
    require_clean_str(base_branch, "base_branch", optional=True, non_empty=True)
    if base_branch is not None:
        target["base_branch"] = base_branch
    target["unit"] = None if unit is None else validate_unit_slug(unit)
    return target


def find_mechanical_verify_receipt(
    *,
    workstream: str,
    repo_slug: str,
    target_mode: str,
    head_sha: str,
    pr_number: Optional[int] = None,
    branch: Optional[str] = None,
    base_branch: Optional[str] = None,
    db_path: Optional[Path] = None,
    unit: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """The newest non-superseded ``mechanical_verify`` row for exactly ``(workstream, repo, target, head_sha, unit)``.

    Its ``evidence`` is the Mechanical Verification receipt; whether it *passes* is for
    `formal_verification.validate_mechanical_verify_receipt`. Strictly read-only (``mode=ro``): an absent or
    unreadable `trail.db` yields ``None`` and is never created. ``unit`` matches strictly: a ``unit="a"`` lookup never
    returns a ``"b"`` or unscoped receipt, and ``unit=None`` only an unscoped one. ``ValueError`` on a malformed
    workstream / repo / target / unit.
    """
    require_clean_str(workstream, "workstream", non_empty=True)
    require_clean_str(repo_slug, "repo_slug", non_empty=True)
    target = _receipt_lookup_target(target_mode, head_sha, pr_number, branch, base_branch, unit)
    raw_slug = repo_slug.strip()
    rows = _read_rows_ro(
        resolve_db_path(db_path),
        _ACTIVE_DV_SQL.format(decisions=_RECEIPT_DECISIONS, where="AND d.{ws} = ? AND d.repo_slug IN (?, ?)"),
        [*MECHANICAL_VERIFY_DECISIONS, workstream.strip(), raw_slug, resolve_repo_slug(raw_slug)],
    )
    for row in rows or []:
        found = row_to_dict(row)
        evidence = found["evidence"]
        if all(evidence.get(k) == v for k, v in target.items()):
            return {**found, "superseded_by": [], "is_superseded": False}
    return None


def find_active_spawn_verify(repo: str, pr_number: int, *, db_path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """The newest non-superseded ``spawn_verify`` row for ``repo#pr_number`` across every workstream, or ``None``.

    Selected at the storage boundary (decision, repository spellings and supersession in SQL, the PR over every
    remaining row) with no display cap, so unrelated trail rows can never push the authoritative round out of view.
    Read-only (``mode=ro``): only a genuinely missing `trail.db` yields ``None``; a dangling symlink or non-regular
    file raises ``OSError`` and ``sqlite3.Error`` / ``OSError`` propagate so the caller can fail closed. ``ValueError`` on a malformed repo or PR number.
    """
    require_clean_str(repo, "repo", non_empty=True)
    pr = validate_pr_number(pr_number)
    path = resolve_db_path(db_path)
    if not trail_db_exists(path):
        return None
    raw = repo.strip()
    slugs = [raw, resolve_repo_slug(raw), parse_forge_repo_spec(raw, default_host=None)[1]]
    with closing(query_trail_ro(path)) as conn:
        cursor = conn.execute(_ACTIVE_DV_SQL.format(decisions="?", where="AND d.repo_slug IN (?, ?, ?)"), ["spawn_verify", *slugs])
        for row in cursor:
            found = row_to_dict(row)
            if found["evidence"].get("pr_number") == pr:
                return {**found, "superseded_by": [], "is_superseded": False}
    return None


def _status_of(value: Any) -> Optional[str]:
    status = value.get("status") if isinstance(value, Mapping) else None
    return status if isinstance(status, str) and status in MECHANICAL_VERIFY_STATUSES else None


def _list_len(value: Any) -> int:
    return len(value) if isinstance(value, list) else 0


def _int_count(value: Any) -> int:
    return value if type(value) is int and value >= 0 else 0


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _mechanical_checks(ev: Mapping[str, Any]) -> Any:
    """A receipt's ``mechanical_checks`` block, or a historical row's ``local_layer_a`` when it is absent."""
    return canonical_or_legacy(ev, "mechanical_checks", "local_layer_a")


def _historical_cqs_failed(local: Mapping[str, Any]) -> bool:
    """A historical ``cqs_ok`` that is present but not exactly ``True`` (the receipt validator rejects it)."""
    return "cqs_ok" in local and local["cqs_ok"] is not True


def _mechanical_checks_status(local: Mapping[str, Any]) -> Optional[str]:
    """The block's status, failed closed when it carries a non-empty or malformed ``failed_sub_checks`` or a
    historical ``cqs_ok`` other than exactly ``True`` (as the receipt validator rejects both) even beside a
    contradictory ``pass``."""
    if local.get("failed_sub_checks", []) != [] or _historical_cqs_failed(local):
        return "fail"
    return _status_of(local)


# Failing non-hook Mechanical Checks sub-checks → fixed public tokens (never raw keys); order is the canonical display order.
# ``cqs_ok`` / ``cqs`` are historical `trail.db` names of the read-only probes flag, read only.
_MECHANICAL_CHECKS_HARNESS_FLAGS: tuple[tuple[str, str], ...] = (
    ("harness_valid", "harness_valid"), ("doctor_ok", "doctor"), ("read_only_probes_ok", "read_only_probes"),
    ("cqs_ok", "read_only_probes"), ("formal_specs_in_sync", "formal_specs_in_sync"),
)
_MECHANICAL_CHECKS_COMMON_FLAGS: tuple[tuple[str, str], ...] = (("scripts_ok", "scripts"), ("repo_clean", "repo_clean"))
_MECHANICAL_CHECKS_TOKEN_ORDER: tuple[str, ...] = (
    "harness_valid", "doctor", "read_only_probes", "formal_specs_in_sync", "scripts", "repo_clean", "not_run", "other",
)
_MECHANICAL_CHECKS_HARNESS_TOKENS = frozenset(token for _, token in _MECHANICAL_CHECKS_HARNESS_FLAGS)
_MECHANICAL_CHECKS_TOKEN_MAP: dict[str, str] = {
    **{flag: token for flag, token in (*_MECHANICAL_CHECKS_HARNESS_FLAGS, *_MECHANICAL_CHECKS_COMMON_FLAGS)},
    **{token: token for _, token in (*_MECHANICAL_CHECKS_HARNESS_FLAGS, *_MECHANICAL_CHECKS_COMMON_FLAGS)},
    "cqs": "read_only_probes",
}
_MECHANICAL_CHECKS_KNOWN_BOOL_KEYS = frozenset({
    "ran", "ok", "hooks_ok", "harness_valid", "doctor_ok", "read_only_probes_ok", "cqs_ok", "formal_specs_in_sync",
    "scripts_ok", "repo_clean",
})


def _sub_check_token(entry: Any, harness_present: bool) -> str:
    token = _MECHANICAL_CHECKS_TOKEN_MAP.get(entry, "other") if isinstance(entry, str) else "other"
    return "other" if token in _MECHANICAL_CHECKS_HARNESS_TOKENS and not harness_present else token


def _failed_sub_check_tokens(local: Mapping[str, Any], harness_present: bool) -> list[str]:
    if "failed_sub_checks" not in local:
        return []
    extra = local["failed_sub_checks"]
    if not isinstance(extra, list):
        return ["other"]
    return [_sub_check_token(entry, harness_present) for entry in extra]


def _mechanical_checks_failed(ev: Mapping[str, Any]) -> list[str]:
    """Allowlisted tokens naming each failing non-hook Mechanical Checks sub-check of a failing receipt (``[]`` otherwise).

    Unknown or malformed sub-checks fail closed to ``"other"``; raw keys never reach the public summary."""
    local = _as_mapping(_mechanical_checks(ev))
    if _mechanical_checks_status(local) != "fail":
        return []
    failed = set(mechanical_check_failed_flags(local))
    if "ran" in failed:
        return ["not_run"]
    harness_present = ev.get("harness_present") is True
    pairs = (*_MECHANICAL_CHECKS_HARNESS_FLAGS, *_MECHANICAL_CHECKS_COMMON_FLAGS) if harness_present else _MECHANICAL_CHECKS_COMMON_FLAGS
    found = {token for flag, token in pairs if flag in failed}
    found.update(_failed_sub_check_tokens(local, harness_present))
    if failed - _MECHANICAL_CHECKS_KNOWN_BOOL_KEYS or (not harness_present and _historical_cqs_failed(local)):
        found.add("other")
    return [token for token in _MECHANICAL_CHECKS_TOKEN_ORDER if token in found]


def _script_counts(ev: Mapping[str, Any]) -> dict[str, int]:
    local = _as_mapping(_mechanical_checks(ev))
    run = _int_count(local.get("scripts_run"))
    return {"scripts_passed": min(_int_count(local.get("scripts_passed")), run), "scripts_run": run} if run else {}


def _gate_counts(ev: Mapping[str, Any]) -> dict[str, int]:
    """Bare counts for the Desktop Mechanical Verification view: Harness hooks, Formal Check hooks, GitHub CI checks and,
    when any ran, verification scripts."""
    hooks = ev.get("hook_results")
    entries = hooks if isinstance(hooks, list) else []
    formal, ci, gate = (_as_mapping(ev.get(k)) for k in ("formal_spec", "ci_gate", "gate_loosening"))
    return {
        "harness_passed": sum(1 for h in entries if isinstance(h, Mapping) and h.get("ok") is True),
        "harness_total": len(entries),
        "formal_hooks": _int_count(formal.get("hook_count")),
        "formal_stale": _int_count(formal.get("stale_count")),
        "ci_passed": _int_count(ci.get("checks_passed")),
        "ci_failed": _int_count(ci.get("checks_failed")),
        "ci_pending": _int_count(ci.get("checks_pending")),
        "gate_loosening_findings": _list_len(gate.get("findings")),
        **_script_counts(ev),
    }


def _gate_target(ev: Mapping[str, Any]) -> Optional[tuple[str, Any]]:
    """``(target_mode, pr_number | branch)`` of a well-typed receipt, else ``None``."""
    mode, pr, branch = ev.get("target_mode"), ev.get("pr_number"), ev.get("branch")
    if mode == "pr" and type(pr) is int and pr > 0:
        return mode, pr
    if mode == "local" and _display_text(branch):
        return mode, branch
    return None


def _display_text(value: Any) -> bool:
    """A non-blank string that encodes to UTF-8 and is printable (no control characters or unpaired surrogates)."""
    return is_utf8_text(value) and bool(value.strip()) and value.isprintable()


def _repo_key(raw: Any) -> str:
    """Canonical ``owner-repo`` slug of a row's ``repo_slug`` (``acme/api`` == ``acme-api``); ``""`` when absent."""
    return canonical_repo_key(raw)


def _public_hook(res: Any, required: Mapping[str, Any], *, optional: bool) -> Optional[dict[str, Any]]:
    if not isinstance(res, Mapping) or not is_public_hook_name(res.get("name")):
        return None
    req = required.get(res["name"], {})
    kind = next((k for k in (res.get("kind"), req.get("kind")) if isinstance(k, str) and k in HOOK_KINDS), None)
    return {"name": res["name"], "kind": kind, "optional": optional or req.get("optional") is True,
            "status": "pass" if res.get("ok") is True else "fail",
            "duration_s": duration_or_none(res.get("duration_s")), "timeout_s": timeout_or_none(res.get("timeout_s"))}


def _public_hooks(ev: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Per-hook ``{name, kind, optional, status, duration_s, timeout_s}`` of a receipt's ``hook_results`` then its
    executed ``optional_hook_results`` (``optional: true``; a name already listed is not repeated); ``kind`` and
    ``optional`` fall back to the matching ``required_hooks`` entry. Strictly typed: no commands, output or errors."""
    required_raw = ev.get("required_hooks")
    required = {h["name"]: h for h in (required_raw if isinstance(required_raw, list) else [])
                if isinstance(h, Mapping) and is_public_hook_name(h.get("name"))}
    out: list[dict[str, Any]] = []
    for key, optional in (("hook_results", False), ("optional_hook_results", True)):
        results = ev.get(key)
        for res in results if isinstance(results, list) else []:
            hook = _public_hook(res, required, optional=optional)
            if hook is not None and all(h["name"] != hook["name"] for h in out):
                out.append(hook)
    return out


def _check_group_durations(ev: Mapping[str, Any]) -> dict[str, Optional[float]]:
    """``{harness, formal, ci}`` wall durations of a receipt's ``mechanical_checks`` / ``formal_spec`` / ``ci_gate``."""
    blocks = (("harness", _mechanical_checks(ev)), ("formal", ev.get("formal_spec")), ("ci", ev.get("ci_gate")))
    return {group: duration_or_none(_as_mapping(block).get("duration_s")) for group, block in blocks}


def _consistent_status(status: Any, mechanical_checks: Optional[str], harness_present: Any) -> Any:
    """A receipt's outer ``status``, degraded from ``pass`` unless its resolved Mechanical Checks also passed, or
    were legitimately ``skipped`` on a repository with no harness (``harness_present is False``); ``pending`` stays
    ``pending``; failed, absent or malformed checks, or skipped checks on a harnessed repository, fail closed."""
    if status != "pass" or mechanical_checks == "pass":
        return status
    if mechanical_checks == "skipped" and harness_present is False:
        return status
    return "pending" if mechanical_checks == "pending" else "fail"


def _gate_summary(row: sqlite3.Row, ev: Mapping[str, Any]) -> dict[str, Any]:
    mechanical_checks = _mechanical_checks_status(_as_mapping(_mechanical_checks(ev)))
    status = _consistent_status(ev["status"], mechanical_checks, ev.get("harness_present"))
    raw_ci = ev.get("ci_gate")
    ci: Mapping[str, Any] = raw_ci if isinstance(raw_ci, Mapping) else {}
    policy = ci.get("policy")
    gate = ev.get("gate_loosening")
    return {
        "decision_id": str(row["id"]),
        "ts": str(row["ts"]),
        "repo": str(row["repo_slug"] or "") or None,
        "repo_slug": _repo_key(row["repo_slug"]) or None,
        "target_mode": ev["target_mode"],
        "pr_number": ev.get("pr_number") if ev["target_mode"] == "pr" else None,
        "branch": ev["branch"] if _display_text(ev.get("branch")) else None,
        "base_branch": ev["base_branch"] if _display_text(ev.get("base_branch")) else None,
        "head_sha": str(ev["head_sha"]).lower(),
        "status": status,
        "ok": status == "pass" and ev.get("ok") is True,
        "harness_present": ev.get("harness_present") is True,
        "mechanical_checks": mechanical_checks,
        "mechanical_checks_failed": _mechanical_checks_failed(ev),
        "formal_spec": _status_of(ev.get("formal_spec")),
        "ci_gate": {
            "policy": policy if isinstance(policy, str) and policy in GATE_VERIFY_ON_CI_POLICIES else None,
            "required": ci.get("required") is True,
            "status": _status_of(ci),
        },
        "gate_loosening": not isinstance(gate, Mapping) or gate.get("loosened") is not False,
        "formal_in_sync": _as_mapping(ev.get("formal_spec")).get("in_sync") is True,
        "counts": _gate_counts(ev),
        "blackbox_mode": None,
        "scenario_count": _list_len(ev.get("scenarios")),
        "public_error_count": _list_len(ev.get("public_errors")),
        "scenario_symptom_error_count": _list_len(ev.get("scenario_symptom_errors")),
        "live": False,
        "duration_s": duration_or_none(ev.get("duration_s")),
        "check_group_durations": _check_group_durations(ev),
        "hooks": _public_hooks(ev),
    }


def _public_gate(row: sqlite3.Row) -> Optional[tuple[tuple[str, Any], dict[str, Any]]]:
    """``(target_key, summary)`` of one receipt row; ``None`` when malformed or still barrier-tainted."""
    ev = row_to_dict(row)["evidence"]
    target = _gate_target(ev)
    if target is None or ev.get("status") not in _RESULT_STATUSES or not is_full_sha(ev.get("head_sha")):
        return None
    summary = scrub_public(_gate_summary(row, ev))
    if contains_holdout_reference(json.dumps(summary, sort_keys=True, ensure_ascii=False)):
        return None
    return target, summary


def mechanical_verify_from_trail(
    workstreams: Iterable[str], *, db_path: Optional[Path] = None, conn: Optional[sqlite3.Connection] = None
) -> dict[str, list[dict[str, Any]]]:
    """``{workstream: [gate summary, ...]}``: the newest active Mechanical Verification receipt per repository and target.

    Same-number PRs (or same-name branches) in distinct repositories keep separate receipts and fast-path
    spawns, keyed by the canonical ``owner-repo`` slug (``repo_slug`` on each summary).

    Summaries are path-free and strictly typed (statuses, counts and booleans; no files, errors or scenario
    names) and `scrub_public`-cleaned; barrier-tainted workstreams are omitted and tainted values redacted.
    Strictly read-only (``mode=ro``): an absent or unreadable `trail.db` yields ``{}`` and is never created.
    """
    wanted = [t for t in _wanted_workstreams(workstreams) if not contains_holdout_reference(t)]
    if not wanted:
        return {}
    path = resolve_db_path(db_path)
    rows = _read_rows_ro(
        path,
        _ACTIVE_DV_SQL.format(decisions=_RECEIPT_DECISIONS,
                              where=f"AND d.{{ws}} IN ({','.join('?' for _ in wanted)})"),
        [*MECHANICAL_VERIFY_DECISIONS, *wanted], conn,
    )
    if rows is None:
        return {}
    spawns = _fast_path_spawns(path, wanted, conn)
    out: dict[str, list[dict[str, Any]]] = {t: [] for t in wanted}
    seen: set[_GateKey] = set()
    for row in rows:
        gate = _public_gate(row)
        workstream = str(row_workstream(row))
        if gate is None or workstream not in out:
            continue
        key = (workstream, _repo_key(row["repo_slug"]), gate[0])
        if key in seen:
            continue
        seen.add(key)
        if _earned_fast_path(gate[1], spawns.get(key)):
            gate[1]["blackbox_mode"] = BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY
        out[workstream].append(gate[1])
    return out


def _fast_path_spawns(path: Path, workstreams: list[str],
                      conn: Optional[sqlite3.Connection] = None) -> dict[_GateKey, dict[str, Any]]:
    """``{(workstream, repo_key, target): newest active spawn_verify}`` (``ts``, ``blackbox_mode``, ``head_sha``, id)."""
    rows = _read_rows_ro(
        path,
        _ACTIVE_DV_SQL.format(decisions="?", where=f"AND d.{{ws}} IN ({','.join('?' for _ in workstreams)})"),
        ["spawn_verify", *workstreams], conn,
    )
    out: dict[_GateKey, dict[str, Any]] = {}
    for row in rows or []:
        ev = row_to_dict(row)["evidence"]
        pr, branch = ev.get("pr_number"), ev.get("branch")
        mode = "pr" if type(pr) is int and pr > 0 else "local" if isinstance(branch, str) and branch.strip() else None
        target = _gate_target({**ev, "target_mode": mode})
        key = (str(row_workstream(row)), _repo_key(row["repo_slug"]), target) if target is not None else None
        if key is None or key in out:
            continue
        out[key] = {"ts": str(row["ts"]), "blackbox_mode": ev.get("blackbox_mode"), "head_sha": ev.get("head_sha"),
                    "mechanical_verify_decision_id": canonical_or_legacy(
                        ev, "mechanical_verify_decision_id", "phase_3a_decision_id")}
    return out


def _earned_fast_path(gate: Mapping[str, Any], spawn: Optional[Mapping[str, Any]]) -> bool:
    """A passing receipt whose newest ``spawn_verify`` ran Mechanical Checks only and is pinned to
    it: by the receipt's decision id, or by the same full head SHA at or after the receipt. An unpinned
    spawn (no id and a missing, empty or partial SHA) is never a fast path (fail closed)."""
    if gate["status"] != "pass" or spawn is None or spawn["blackbox_mode"] not in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY:
        return False
    if spawn["mechanical_verify_decision_id"] is not None:
        return bool(spawn["mechanical_verify_decision_id"] == gate["decision_id"])
    sha = spawn["head_sha"]
    return is_full_sha(sha) and str(sha).lower() == gate["head_sha"] and spawn["ts"] >= gate["ts"]
