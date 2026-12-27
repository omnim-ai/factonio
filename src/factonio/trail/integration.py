"""The integration branch rows of `trail.db`: which decision governs a Workstream's binding, in append order, and
which of two decisions came first; `verification.delivery_target.recorded_binding` decides what they mean. Only
`recorded_lookup` and `record_sighting` write: what a lookup of the branch on the fork showed, or may have shown."""

from __future__ import annotations

import sqlite3
from contextlib import closing, suppress
from datetime import datetime
from functools import partial
from typing import Any, Callable, Mapping, Optional, Sequence

from ..foundation.vocabulary import (
    BINDING_DECISIONS, BINDING_FORK_KEY, BINDING_KEY, BINDING_SEED_KEY, INTEGRATION_LOOKUP_DECISION,
    INTEGRATION_SIGHTING_DECISION, LOOKUP_ANSWER_KEY, LOOKUP_ID_KEY, StateUnknown,
)
from .audit import evidence_object
from .decisions import new_decision_id, query_decisions
from .store import facade, query_trail_ro, read_trail_snapshot, resolve_db_path, trail_db_exists, workstream_column

_MARKS = ", ".join("?" for _ in BINDING_DECISIONS)


def binding_rows_on(conn: sqlite3.Connection, workstream: str) -> list[dict[str, Any]]:
    """Every row of ``workstream`` that may bind it (``id``, ``repo_slug``, ``evidence``), oldest first in append order;
    ``evidence`` is ``None`` when the stored value is not a JSON object."""
    col = workstream_column(conn, "decisions")
    rows = conn.execute(f"SELECT id, repo_slug, evidence_json FROM decisions WHERE {col} = ? AND decision IN ({_MARKS}) "
                        "ORDER BY rowid", (workstream, *BINDING_DECISIONS)).fetchall()
    return [{"id": str(r["id"]), "repo_slug": str(r["repo_slug"] or ""), "evidence": evidence_object(r["evidence_json"])}
            for r in rows]


def binding_rows_by_workstream(conn: sqlite3.Connection, workstreams: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """`binding_rows_on` of each of ``workstreams``, from one query."""
    found: dict[str, list[dict[str, Any]]] = {name: [] for name in workstreams}
    for row in _rows_of(conn, workstreams, BINDING_DECISIONS):
        found[str(row["workstream"])].append({k: row[k] for k in ("id", "repo_slug", "evidence")})
    return found


def delivery_rows_on(conn: sqlite3.Connection, workstreams: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """Every Verify round, publication and landing of ``workstreams`` with readable evidence, in append order, whatever was
    recorded since: ``id``, ``decision``, ``result`` and ``evidence``."""
    found: dict[str, list[dict[str, Any]]] = {name: [] for name in workstreams}
    for row in _rows_of(conn, workstreams, ("spawn_verify", "publish_change", "land_change")):
        if row["evidence"] is not None:
            found[str(row["workstream"])].append(row)
    return found


def _rows_of(conn: sqlite3.Connection, workstreams: Sequence[str], decisions: Sequence[str]) -> list[dict[str, Any]]:
    if not workstreams:
        return []
    col, marks = workstream_column(conn, "decisions"), ", ".join("?" for _ in decisions)
    rows = conn.execute(f"SELECT id, {col} AS workstream, repo_slug, decision, result, evidence_json FROM decisions WHERE {col} IN "
                        f"({', '.join('?' for _ in workstreams)}) AND decision IN ({marks}) ORDER BY rowid",
                        (*workstreams, *decisions)).fetchall()
    return [{"id": str(r["id"]), "workstream": r["workstream"], "repo_slug": str(r["repo_slug"] or ""), "decision": r["decision"],
             "result": r["result"], "evidence": evidence_object(r["evidence_json"])} for r in rows]


def workstreams_naming_branch(repo_slug: str, branch: str) -> dict[str, list[dict[str, Any]]]:
    """Every Workstream of ``repo_slug`` that any row ever bound to ``branch``, sorted, with the evidence of those rows."""
    found: dict[str, list[dict[str, Any]]] = {}
    for workstream, evidence in _rows_naming(repo_slug, branch, BINDING_DECISIONS):
        if workstream:
            found.setdefault(workstream, []).append(evidence)
    return dict(sorted(found.items()))


def branch_seen_on_fork(repo_slug: str, branch: str, fork_repo: str) -> bool:
    """Whether any request of ``repo_slug`` saw ``branch`` on ``fork_repo`` or may have: a lookup without its own recorded
    answer, whatever later ones found, or a binding not recorded as read from the upstream (older versions did not say)."""
    bindings = _fork_rows(repo_slug, branch, fork_repo, BINDING_DECISIONS)
    if any(evidence.get(BINDING_SEED_KEY) != "upstream" for evidence in bindings):
        return True
    rows = _fork_rows(repo_slug, branch, fork_repo)
    answered = {evidence.get(LOOKUP_ID_KEY) for evidence in rows if evidence.get(LOOKUP_ANSWER_KEY)}
    return _sighted(rows) or any(evidence.get(LOOKUP_ID_KEY) not in (None, *answered) for evidence in rows)


def _sighted(rows: list[dict[str, Any]]) -> bool:
    return any(evidence.get(BINDING_SEED_KEY) == "fork" for evidence in rows)


def _fork_rows(repo_slug: str, branch: str, fork_repo: str, decisions: tuple[str, ...] = (
        *BINDING_DECISIONS, INTEGRATION_SIGHTING_DECISION, INTEGRATION_LOOKUP_DECISION)) -> list[dict[str, Any]]:
    """The evidence of every ``decisions`` row (binding, sighting or lookup) of ``branch`` on ``fork_repo``."""
    return [evidence for _, evidence in _rows_naming(repo_slug, branch, decisions)
            if isinstance(fork := evidence.get(BINDING_FORK_KEY), dict) and str(fork.get("repo")).lower() == fork_repo.lower()]


def recorded_lookup(look: Callable[[], Optional[str]], failed: type[Exception], *, repo_slug: str, branch: str,
                    fork: Mapping[str, Any], workstream: Optional[str], actor: Optional[str] = None) -> Optional[str]:
    """The answer of ``look``, the lookup of ``branch`` on ``fork`` (``None``: confirmed absent; ``failed`` raised: no
    answer), recorded whatever stops or refuses the request after it. A Trail that cannot take the lookup refuses before it
    is made (`StateUnknown`). One that cannot take the answer leaves the lookup open, and so the branch possibly seen
    (`branch_seen_on_fork`). Nothing is recorded once a sighting is. Another request's open lookup is no reason to skip the
    record, because its answer may still be that there was none. An empty Trail stays empty, since a failed first start
    removes it again (`start_bootstrap`)."""
    evidence = {BINDING_KEY: branch, BINDING_FORK_KEY: dict(fork), LOOKUP_ID_KEY: new_decision_id()}
    record = partial(facade().log_decision, workstream=workstream, repo_slug=repo_slug, phase="gate", actor=actor)
    where = f"integration branch {branch} on {fork.get('repo')}"
    try:
        silent = not query_decisions(limit=1) or _sighted(_fork_rows(repo_slug, branch, str(fork.get("repo"))))
        if not silent:
            record(INTEGRATION_LOOKUP_DECISION, result="started", why=f"Looking for {where}", evidence=evidence)
    except StateUnknown:
        raise
    except (sqlite3.Error, OSError):
        raise StateUnknown("the Decision Trail cannot record a lookup of the integration branch, so none was made") from None
    if silent:
        return look()

    def answer(decision: str, result: str, why: str, **found: str) -> None:
        with suppress(StateUnknown, sqlite3.Error, OSError):
            record(decision, result=result, why=why, evidence={**evidence, **found})

    try:
        sha = look()
    except failed:
        answer(INTEGRATION_LOOKUP_DECISION, "failed", f"No answer about {where}", **{LOOKUP_ANSWER_KEY: "lookup_failed"})
        raise
    if sha is None:
        answer(INTEGRATION_LOOKUP_DECISION, "absent", f"There is no {where}", **{LOOKUP_ANSWER_KEY: "absent"})
    else:
        answer(INTEGRATION_SIGHTING_DECISION, "recorded", f"Saw {where}", **{BINDING_SEED_KEY: "fork", "sha": sha})
    return sha


def record_sighting(*, repo_slug: str, branch: str, fork: Mapping[str, Any], sha: str) -> bool:
    """Keep that ``branch`` was seen on ``fork`` (once: a recorded sighting stands); ``False`` when the Trail cannot."""
    try:
        if not _sighted(_fork_rows(repo_slug, branch, str(fork.get("repo")))):
            facade().log_decision(
                INTEGRATION_SIGHTING_DECISION, repo_slug=repo_slug, phase="gate", result="recorded",
                why=f"Saw integration branch {branch} on {fork.get('repo')}",
                evidence={BINDING_KEY: branch, BINDING_FORK_KEY: dict(fork), BINDING_SEED_KEY: "fork", "sha": sha})
    except (StateUnknown, sqlite3.Error, OSError):
        return False
    return True


def _rows_naming(repo_slug: str, branch: str, decisions: tuple[str, ...]) -> list[tuple[str, dict[str, Any]]]:
    """``(Workstream or "", evidence)`` of every ``decisions`` row of ``repo_slug`` whose evidence names ``branch``."""
    path = resolve_db_path(None)
    if not repo_slug or not trail_db_exists(path):
        return []
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        col, marks = workstream_column(conn, "decisions"), ", ".join("?" for _ in decisions)
        rows = conn.execute(f"SELECT {col} AS workstream, evidence_json FROM decisions WHERE repo_slug = ? AND decision "
                            f"IN ({marks})", (repo_slug, *decisions)).fetchall()
    found = [(str(row["workstream"] or ""), evidence_object(row["evidence_json"]) or {}) for row in rows]
    return [(workstream, evidence) for workstream, evidence in found if evidence.get(BINDING_KEY) == branch]


def recorded_before(earlier: str, later: str) -> bool:
    """Whether decision ``earlier`` was appended to `trail.db` before decision ``later``, whatever their ``ts``."""
    with closing(query_trail_ro(resolve_db_path(None))) as conn:
        return conn.execute("SELECT 1 FROM decisions a JOIN decisions b ON a.rowid < b.rowid WHERE a.id = ? AND b.id = ?",
                            (earlier, later)).fetchone() is not None


def recorded_at(decision: str) -> float:
    """The Unix time decision ``decision`` was recorded; ``ValueError`` when its row or ``ts`` is unusable."""
    with closing(query_trail_ro(resolve_db_path(None))) as conn:
        row = conn.execute("SELECT ts FROM decisions WHERE id = ?", (decision,)).fetchone()
    if row is None:
        raise ValueError("an integration branch decision is missing")
    return datetime.fromisoformat(str(row["ts"])).timestamp()
