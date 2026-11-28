"""Append-only `decisions`: logging, filtered queries, summaries, and the `/trail` payload contract."""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional

from ..config import WORKSTREAM_KINDS
from ..vocabulary import TRAIL_SIGNALS, scrub_public
from .store import (
    DEFAULT_LIMIT,
    clamp_limit,
    enrich,
    facade,
    filter_sql,
    now_iso,
    query_trail_ro,
    resolve_db_path,
    resolve_repo_slug,
    with_retry,
)

logger = logging.getLogger("factonio.trail")

_SEARCH_COLUMNS = ("decision", "why", "result", "card_id", "tenant", "repo_slug", "evidence_json")
MAX_QUERY_CHARS = 200


def log_decision(
    decision: str,
    *,
    tenant: Optional[str] = None,
    repo_slug: Optional[str] = None,
    phase: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: Optional[str] = None,
    why: Optional[str] = None,
    evidence: Optional[Mapping[str, Any]] = None,
    result: Optional[str] = None,
    supersedes_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Append one decision row and return it (enriched like `query_decisions`).

    Raises ``ValueError`` for an empty decision, non-object evidence, or a
    ``supersedes_id`` that does not reference an existing row.
    """
    text = str(decision or "").strip()
    if not text:
        raise ValueError("decision must be a non-empty string")
    if evidence is None:
        evidence_obj: dict[str, Any] = {}
    elif isinstance(evidence, Mapping):
        evidence_obj = dict(evidence)
    else:
        raise ValueError("evidence must be a JSON object (mapping)")
    evidence_json = json.dumps(evidence_obj, sort_keys=True, default=str)
    sup = str(supersedes_id).strip() if supersedes_id else None

    row_id = f"d_{uuid.uuid4().hex[:12]}"
    values = (
        row_id,
        now_iso(),
        str(tenant or "").strip(),
        resolve_repo_slug(repo_slug),
        str(phase or "").strip(),
        str(card_id or "").strip(),
        str(actor or "").strip() or "orchestrator",
        text,
        str(why or "").strip(),
        evidence_json,
        str(result or "").strip(),
        sup,
    )

    def _append() -> dict[str, Any]:
        with closing(facade()._connect(db_path, retry=False)) as conn:
            if sup is not None:
                if conn.execute("SELECT 1 FROM decisions WHERE id = ?", (sup,)).fetchone() is None:
                    raise ValueError(f"supersedes_id {sup!r} does not reference an existing decision")
            # Idempotent under retry: a commit that landed before a transient error is not duplicated.
            if conn.execute("SELECT 1 FROM decisions WHERE id = ?", (row_id,)).fetchone() is None:
                conn.execute(
                    """
                    INSERT INTO decisions(id, ts, tenant, repo_slug, phase, card_id, actor, decision, why, evidence_json, result, supersedes_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    values,
                )
                conn.commit()
            stored = conn.execute("SELECT * FROM decisions WHERE id = ?", (row_id,)).fetchone()
            return enrich(conn, [stored])[0]

    return with_retry(_append)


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


def _public_match(row: sqlite3.Row, needle: str) -> bool:
    """Case-folded ``needle`` occurs in the row's decoded public (scrubbed) text; redacted content never matches."""
    for col in _SEARCH_COLUMNS:
        raw = row[col]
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


def _attention_ids(
    *, tenant: Optional[str], repo: Optional[str], phase: Optional[str], card_id: Optional[str], path: Path
) -> tuple[list[str], list[str]]:
    """Audit-flagged row ids: ``(evidence findings, unclosed escalations)``.

    Unclosed escalations stay separate because a routine poll's ``blocked`` is a wait, not an escalation.
    """
    audit = facade().audit_trail_evidence(tenant=tenant, repo=repo, phase=phase, card_id=card_id, db_path=path)
    evidence: set[str] = set()
    escalations: set[str] = set()
    for f in audit.get("findings") or []:
        if f.get("decision_id"):
            (escalations if f.get("kind") == "unclosed_escalation" else evidence).add(str(f["decision_id"]))
    return sorted(evidence), sorted(escalations)


def query_decisions(
    *,
    tenant: Optional[str] = None,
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
) -> list[dict[str, Any]]:
    """Return matching decisions newest-first, each with `evidence`, `superseded_by`, `is_superseded`.

    Read-only (``mode=ro``). ``actor`` matches exactly; ``q`` is a case-insensitive substring of the
    row's public (holdout-scrubbed) text; ``signal`` is ``all`` / ``key`` (routine ticks folded away) /
    ``attention`` (active audit findings, escapes and failures); ``include_superseded=False`` keeps
    only active rows. Raises ``ValueError`` for malformed filters.
    """
    _validate_trail_filters(actor, q, signal, include_superseded)
    path = resolve_db_path(db_path)
    if not path.is_file():
        return []
    ids = _attention_ids(tenant=tenant, repo=repo, phase=phase, card_id=card_id, path=path) if signal == "attention" else None
    where_sql, params = filter_sql(
        tenant=tenant, repo=repo, phase=phase, card_id=card_id, since=since, actor=actor, q=q, signal=signal,
        include_superseded=include_superseded, attention_ids=ids,
    )
    cap = clamp_limit(limit)
    needle = q.strip().casefold() if isinstance(q, str) else ""
    with closing(query_trail_ro(path)) as conn:
        if not needle:
            rows = conn.execute(
                f"SELECT * FROM decisions{where_sql} ORDER BY ts DESC, rowid DESC LIMIT ?", [*params, cap]
            ).fetchall()
        else:
            rows = []
            for row in conn.execute(f"SELECT * FROM decisions{where_sql} ORDER BY ts DESC, rowid DESC", params):
                if _public_match(row, needle):
                    rows.append(row)
                    if len(rows) >= cap:
                        break
        return enrich(conn, rows)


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
        "by_tenant": {},
        "latest_ts": None,
    }


def summarize_trail(
    *,
    tenant: Optional[str] = None,
    repo: Optional[str] = None,
    phase: Optional[str] = None,
    card_id: Optional[str] = None,
    since: Optional[str] = None,
    db_path: Optional[Path] = None,
    actor: Optional[str] = None,
    q: Optional[str] = None,
    signal: Optional[str] = None,
    include_superseded: Optional[bool] = None,
) -> dict[str, Any]:
    """Aggregate counts over every matching decision (not truncated by any display limit). Read-only."""
    _validate_trail_filters(actor, q, signal, include_superseded)
    path = resolve_db_path(db_path)
    if not path.is_file():
        return _empty_summary()
    ids = _attention_ids(tenant=tenant, repo=repo, phase=phase, card_id=card_id, path=path) if signal == "attention" else None
    where_sql, params = filter_sql(
        tenant=tenant, repo=repo, phase=phase, card_id=card_id, since=since, alias="d", actor=actor, q=q,
        signal=signal, include_superseded=include_superseded, attention_ids=ids,
    )
    needle = q.strip().casefold() if isinstance(q, str) else ""
    with closing(query_trail_ro(path)) as conn:
        rows = conn.execute(
            f"""
            SELECT d.*,
                   EXISTS(SELECT 1 FROM decisions s WHERE s.supersedes_id = d.id) AS superseded
              FROM decisions d{where_sql}
            """,
            params,
        ).fetchall()
    if needle:
        rows = [r for r in rows if _public_match(r, needle)]
    if not rows:
        return _empty_summary()
    superseded = sum(1 for r in rows if r["superseded"])
    return {
        "total": len(rows),
        "active": len(rows) - superseded,
        "superseded": superseded,
        "by_phase": dict(sorted(Counter(r["phase"] or "unknown" for r in rows).items())),
        "by_actor": dict(sorted(Counter(r["actor"] or "unknown" for r in rows).items())),
        "by_tenant": dict(sorted(Counter(r["tenant"] or "unknown" for r in rows).items())),
        "latest_ts": max(r["ts"] for r in rows),
    }


def trail_payload(
    *,
    tenant: Optional[str] = None,
    repo: Optional[str] = None,
    phase: Optional[str] = None,
    card_id: Optional[str] = None,
    limit: Any = DEFAULT_LIMIT,
    db_path: Optional[Path] = None,
    actor: Optional[str] = None,
    q: Optional[str] = None,
    signal: Optional[str] = None,
    include_superseded: Optional[bool] = None,
) -> dict[str, Any]:
    """The `{decisions, summary, filters}` contract shared by the REST API and `--json` CLI.

    ``filters`` keeps the legacy keys exactly; ``actor`` / ``q`` / ``signal`` / ``include_superseded``
    appear in it only when passed (not ``None``).
    """
    _validate_trail_filters(actor, q, signal, include_superseded)
    clamped = clamp_limit(limit)
    filters: dict[str, Any] = {
        "tenant": tenant or None,
        "repo": repo or None,
        "phase": phase or None,
        "card_id": card_id or None,
        "limit": clamped,
    }
    extra = {"actor": actor, "q": q, "signal": signal, "include_superseded": include_superseded}
    filters.update({k: v for k, v in extra.items() if v is not None})
    query = {"tenant": tenant, "repo": repo, "phase": phase, "card_id": card_id, "db_path": db_path, **extra}
    seams = facade()
    return {
        "decisions": seams.query_decisions(limit=clamped, **query),
        "summary": seams.summarize_trail(**query),
        "filters": filters,
    }


def workstream_modes_from_trail(tenants: Iterable[str], *, db_path: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    """``{tenant: {kind, read_only}}`` from each tenant's newest valid ``start_workstream`` row.

    Strictly read-only: an absent, non-regular or unreadable `trail.db` yields ``{}`` and is never
    created or migrated. Rows whose evidence ``kind`` is not a known workstream kind are skipped.
    """
    wanted = sorted({str(t) for t in tenants if t})
    path = resolve_db_path(db_path)
    if not wanted or not path.is_file():
        return {}
    modes: dict[str, dict[str, Any]] = {}
    try:
        with closing(facade()._open_trail_ro(path)) as conn:
            rows = conn.execute(
                "SELECT tenant, evidence_json FROM decisions WHERE decision = 'start_workstream' "
                f"AND tenant IN ({','.join('?' for _ in wanted)}) ORDER BY ts DESC, rowid DESC",
                wanted,
            ).fetchall()
    except (sqlite3.Error, OSError):
        return {}
    for row in rows:
        tenant = str(row["tenant"])
        if tenant in modes:
            continue
        try:
            ev = json.loads(row["evidence_json"] or "{}")
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get("kind") or "").strip().lower()
        if kind in WORKSTREAM_KINDS:
            modes[tenant] = {"kind": kind, "read_only": bool(ev.get("read_only")) or kind == "investigate"}
    return modes
