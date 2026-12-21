"""`trail --recall`: read-only cross-workstream institutional memory over prior decisions."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from types import ModuleType
from typing import Any, Iterable, Mapping, Optional, Union

from ..foundation.validators import normalize_repo
from ..foundation.vocabulary import (
    RECALL_CATEGORIES, contains_holdout_reference, group_rows_by_workstream, has_holdout_reference, redact_holdout_text,
)
from .audit import MECHANICAL_VERIFY_DECISIONS, phase_family, read_rows_ro, wanted_workstreams
from .store import (
    facade, query_trail_ro, resolve_db_path, resolve_repo_slug, row_to_dict, row_workstream,
    workstream_column,
)

RECALL_DEFAULT_LIMIT = 12
RECALL_MAX_LIMIT = 100
# Newest rows considered per sweep; keeps recall O(1) in trail size on long-lived factories.
_RECALL_SCAN_ROWS = 5000
_RECALL_REJECT_RESULTS = frozenset(
    {"reject", "rejected", "blocked", "needs_input", "escalated", "inconclusive", "conflict", "proof_failed",
     "fail", "failed"}
)
_RECALL_STOPWORDS = frozenset(
    "about after again also because before being between both could does doing from have into just like make "
    "more most only other over same should some such than that their them then there these they this those "
    "through under until very what when where which while will with would your feature request issue please "
    "factonio".split()
)
_RECALL_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_]{3,}")
_RECALL_FIELD_CHARS = 240


def _recall_terms(query: Optional[str]) -> list[str]:
    seen: list[str] = []
    for tok in _RECALL_TOKEN_RE.findall(str(query or "").lower().replace("-", "_")):
        for part in [tok, *tok.split("_")]:
            if len(part) >= 4 and part not in _RECALL_STOPWORDS and part not in seen:
                seen.append(part)
    return seen[:24]


def _recall_is_holdout_key(key: Any) -> bool:
    return has_holdout_reference(str(key))


def _recall_scrub(value: Any) -> Any:
    """Recursively redact holdout references from every string (and drop holdout-named keys)."""
    if isinstance(value, str):
        return redact_holdout_text(value)
    if isinstance(value, Mapping):
        return {
            redact_holdout_text(str(k)): _recall_scrub(v) for k, v in value.items() if not _recall_is_holdout_key(k)
        }
    if isinstance(value, (list, tuple)):
        return [_recall_scrub(v) for v in value]
    return value


def _recall_clip(value: Any, limit: int = _RECALL_FIELD_CHARS) -> str:
    text = " ".join(redact_holdout_text(str(value if value is not None else "")).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _recall_brief(row: Union[Mapping[str, Any], sqlite3.Row]) -> dict[str, Any]:
    """Every emitted string field is folded, single-lined, clipped and holdout-redacted."""
    return {
        "id": _recall_clip(row["id"], 80),
        "ts": _recall_clip(row["ts"], 40),
        "workstream": _recall_clip(row_workstream(row), 120),
        "phase": _recall_clip(row["phase"], 60),
        "card_id": _recall_clip(row["card_id"], 80),
        "decision": _recall_clip(row["decision"]),
        "why": _recall_clip(row["why"]),
        "result": _recall_clip(row["result"]),
    }


def _empty_recall(filters: dict[str, Any], terms: list[str]) -> dict[str, Any]:
    return {
        "ok": True,
        "count": 0,
        "items": [],
        "counts": {c: 0 for c in RECALL_CATEGORIES},
        "scanned": 0,
        "query_terms": terms,
        "filters": filters,
    }


def _recall_repo_inputs(repo: Union[str, Iterable[str], None]) -> list[str]:
    values = [repo] if isinstance(repo, str) or repo is None else list(repo)
    return list(dict.fromkeys(str(v).strip() for v in values if v is not None and str(v).strip()))


def _recall_repo_keys(aliases: list[str]) -> set[str]:
    """Lower-cased identifiers that name the same repository as ``aliases`` (``owner/repo`` <-> slug)."""
    keys: set[str] = set()
    for raw in aliases:
        keys.update({raw, resolve_repo_slug(raw)})
        try:
            from ..config.config import get_repo

            entry = get_repo(raw)
        except Exception:  # registry unreadable: fall back to the literal identifiers
            entry = None
        if entry:
            keys.update(str(entry.get(k) or "") for k in ("slug", "repo"))
        try:
            keys.update(normalize_repo(raw))
        except ValueError:  # a bare slug is not an owner/repo spec; already covered above
            pass
    return {k.strip().lower() for k in keys if k and k.strip()}


def _recall_cap(limit: Any) -> int:
    try:
        return max(1, min(RECALL_MAX_LIMIT, int(limit)))
    except (TypeError, ValueError):
        return RECALL_DEFAULT_LIMIT


def _recall_stat_problem(path: Path) -> Optional[str]:
    """Why an existing ``path`` is not a readable regular file, or ``None``."""
    try:
        st = os.stat(path)
    except OSError as exc:
        return f"{path}: {exc}"
    if not stat.S_ISREG(st.st_mode):
        return f"{path} is not a regular file"
    return None


def _recall_where(repo_keys: set[str], excluded: str, workstream_col: str) -> tuple[str, list[Any]]:
    where: list[str] = []
    params: list[Any] = []
    if repo_keys:
        where.append(f"lower(repo_slug) IN ({', '.join('?' * len(repo_keys))})")
        params.extend(sorted(repo_keys))
    if excluded:
        where.append(f"{workstream_col} != ?")
        params.append(excluded)
    return (" WHERE " + " AND ".join(where)) if where else "", params


def _recall_fetch(
    seams: ModuleType, path: Path, repo_keys: set[str], excluded: str
) -> tuple[list[sqlite3.Row], list[sqlite3.Row]]:
    with closing(seams._open_trail_ro(path)) as conn:
        conn.execute(f"PRAGMA busy_timeout={seams._BUSY_TIMEOUT_MS}")
        where_sql, params = _recall_where(repo_keys, excluded, workstream_column(conn, "decisions"))
        rows = conn.execute(
            f"SELECT rowid AS _seq, * FROM decisions{where_sql} ORDER BY ts DESC, rowid DESC LIMIT ?",
            [*params, _RECALL_SCAN_ROWS],
        ).fetchall()
        # Lineage is resolved over the whole store, but only in-scope rows are ever emitted.
        links = conn.execute(
            "SELECT rowid AS _seq, * FROM decisions WHERE supersedes_id IS NOT NULL ORDER BY ts ASC, rowid ASC"
        ).fetchall()
    return rows, links


def _recall_in_scope(r: sqlite3.Row, excluded: str, repo_keys: set[str]) -> bool:
    if excluded and str(row_workstream(r) or "") == excluded:
        return False
    return not repo_keys or str(r["repo_slug"] or "").strip().lower() in repo_keys


def _recall_chain_root(row_id: str, parent_of: dict[str, str], scanned: dict[str, sqlite3.Row]) -> str:
    """Oldest scanned ancestor (the row whose item shows this chain); a cycle resolves to its oldest member."""
    root, path, cur = row_id, [row_id], row_id
    while cur in parent_of:
        cur = parent_of[cur]
        if cur in path:
            cycle = [m for m in path[path.index(cur):] if m in scanned]
            return min(cycle, key=lambda m: scanned[m]["_seq"]) if cycle else root
        path.append(cur)
        if cur in scanned:
            root = cur
    return root


def _recall_terminals(row_id: str, children: dict[str, list[sqlite3.Row]]) -> list[sqlite3.Row]:
    """Current (never-superseded) corrections reachable from ``row_id``; cycle-safe."""
    found: list[sqlite3.Row] = []
    seen, stack = {row_id}, list(children.get(row_id, ()))
    while stack:
        node = stack.pop()
        if node["id"] in seen:
            continue
        seen.add(node["id"])
        fresh = [c for c in children.get(node["id"], ()) if c["id"] not in seen]
        if fresh:
            stack.extend(fresh)
        else:
            found.append(node)
    return sorted(found, key=lambda n: (n["ts"], n["_seq"]), reverse=True)


def _recall_haystack(row: dict[str, Any]) -> str:
    return " ".join(
        [str(row["decision"] or ""), str(row["why"] or ""), str(row["result"] or ""),
         json.dumps(list(row["evidence"].values()), default=str)]
    ).lower().replace("-", "_")


def _recall_category(row: dict[str, Any], is_superseded: bool, hits: list[str]) -> Optional[str]:
    decision_l = str(row["decision"] or "").strip().lower()
    result_l = str(row["result"] or "").strip().lower()
    verdict_l = str(row["evidence"].get("verdict") or "").strip().lower()
    if is_superseded:
        return "superseded"
    if phase_family(row["phase"]) == "escape" or decision_l.startswith("escape"):
        return "escapes"
    if result_l in _RECALL_REJECT_RESULTS or verdict_l in _RECALL_REJECT_RESULTS:
        return "rejects_and_blocks"
    if hits:
        return "keyword"
    return None


def _recall_interleave(buckets: dict[str, list[tuple[int, int, dict[str, Any]]]], cap: int) -> list[dict[str, Any]]:
    queues = {c: [entry[2] for entry in sorted(buckets[c], key=lambda e: (e[0], e[1]))] for c in RECALL_CATEGORIES}
    items: list[dict[str, Any]] = []
    while len(items) < cap and any(queues.values()):
        for category in RECALL_CATEGORIES:
            if queues[category] and len(items) < cap:
                items.append(queues[category].pop(0))
    return items


def _load_recall_rows(
    path: Path, repo_keys: set[str], excluded: str, filters: dict[str, Any], terms: list[str]
) -> Union[dict[str, Any], tuple[list[sqlite3.Row], list[sqlite3.Row]]]:
    """``(rows, links)`` from a readable store, or the early-exit recall result."""

    def _unreadable(reason: str) -> dict[str, Any]:
        return {**_empty_recall(filters, terms), "ok": False, "error": f"trail.db unreadable: {reason}"}

    try:
        os.lstat(path)
    except FileNotFoundError:
        return _empty_recall(filters, terms)
    except OSError as exc:
        return _unreadable(f"{path}: {exc}")
    problem = _recall_stat_problem(path)
    if problem is not None:
        return _unreadable(problem)

    seams = facade()
    try:
        return _recall_fetch(seams, path, repo_keys, excluded)
    except (sqlite3.Error, OSError) as exc:
        return _unreadable(str(exc))


def _recall_item(
    raw: sqlite3.Row,
    row: dict[str, Any],
    category: str,
    hits: list[str],
    is_superseded: bool,
    current: list[sqlite3.Row],
) -> dict[str, Any]:
    corrections = [_recall_brief(t) for t in current]
    return {
        "category": category,
        **_recall_brief(raw),
        "repo_slug": _recall_clip(row["repo_slug"], 120),
        "evidence": _recall_scrub(row["evidence"]),
        "matched_terms": _recall_scrub(hits),
        "correction": corrections[0] if corrections else None,
        "corrections": corrections,
        # Superseded, but every current correction lies outside this recall's repo/workstream scope.
        "correction_out_of_scope": is_superseded and not corrections,
    }


def _bucket_recall_rows(
    rows: list[sqlite3.Row], links: list[sqlite3.Row], terms: list[str], excluded: str, repo_keys: set[str]
) -> dict[str, list[tuple[int, int, dict[str, Any]]]]:
    children: dict[str, list[sqlite3.Row]] = {}
    parent_of: dict[str, str] = {}
    for r in links:
        children.setdefault(r["supersedes_id"], []).append(r)
        parent_of[r["id"]] = r["supersedes_id"]
    scanned = {r["id"]: r for r in rows}

    buckets: dict[str, list[tuple[int, int, dict[str, Any]]]] = {c: [] for c in RECALL_CATEGORIES}
    for order, raw in enumerate(rows):
        # Intermediate and terminal corrections are shown only through their chain's root item.
        if _recall_chain_root(raw["id"], parent_of, scanned) != raw["id"]:
            continue
        row = row_to_dict(raw)
        hits = [t for t in terms if t in _recall_haystack(row)]
        is_superseded = bool(children.get(raw["id"]))
        current = (
            [t for t in _recall_terminals(raw["id"], children) if _recall_in_scope(t, excluded, repo_keys)]
            if is_superseded
            else []
        )
        category = _recall_category(row, is_superseded, hits)
        if category is None:
            continue
        buckets[category].append((-len(hits), order, _recall_item(raw, row, category, hits, is_superseded, current)))
    return buckets


def recall_decisions(
    *,
    repo: Union[str, Iterable[str], None] = None,
    query: Optional[str] = None,
    exclude_workstream: Optional[str] = None,
    limit: Any = RECALL_DEFAULT_LIMIT,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Sweep prior decisions for institutional memory relevant to a new workstream.

    Strictly read-only: an absent `trail.db` yields an empty ``ok`` result and is never created or
    migrated; a path that is not a readable regular SQLite store fails closed with ``ok=False,
    items=[]`` and an ``error``. Rows from ``exclude_workstream`` (the workstream being started) are
    skipped. Each row lands in at most one category, checked in this order:

    - ``superseded``: a corrected dead end, carrying its latest superseding ``correction``.
    - ``escapes``: escaped regressions (``escape`` phase or an ``escape*`` decision).
    - ``rejects_and_blocks``: active rows whose ``result`` rejected, blocked, or escalated.
    - ``keyword``: other active rows sharing a term with ``query``.

    Within a category rows matching ``query`` rank first, then newest first; categories are
    interleaved round-robin so one noisy kind cannot crowd out the rest, and the total is capped at
    ``limit`` (1..100). A supersession chain (``A <- B <- C``, branching or even cyclic) is shown once,
    on its oldest scanned row, with ``corrections`` listing the chain's current (never-superseded)
    corrections newest first (``correction`` is the newest); intermediate links are never presented
    as current. ``repo`` is one identifier or several aliases of the same repository; ``owner/repo``
    and its registered (or derived) slug match each other, case-insensitively, while distinct
    repositories stay isolated. Only rows inside the requested ``repo`` and outside ``exclude_workstream`` are ever
    emitted, inline corrections included; when every current correction is out of scope the item
    carries ``correction_out_of_scope: true`` and no correction content. Every emitted string is
    single-lined, clipped, and any ``holdout`` reference is redacted. Returns
    ``{ok, count, items, counts, scanned, query_terms, filters}``.
    """
    cap = _recall_cap(limit)
    terms = _recall_terms(query)
    excluded = str(exclude_workstream or "").strip()
    repo_inputs = _recall_repo_inputs(repo)
    repo_keys = _recall_repo_keys(repo_inputs)
    filters = {
        "repo": (repo_inputs[0] if len(repo_inputs) == 1 else repo_inputs) or None,
        "query": query or None,
        "exclude_workstream": excluded or None,
        "limit": cap,
    }
    path = resolve_db_path(db_path)
    loaded = _load_recall_rows(path, repo_keys, excluded, filters, terms)
    if isinstance(loaded, dict):
        return loaded
    rows, links = loaded
    buckets = _bucket_recall_rows(rows, links, terms, excluded, repo_keys)
    items = _recall_interleave(buckets, cap)
    counts = {c: sum(1 for i in items if i["category"] == c) for c in RECALL_CATEGORIES}
    return {
        "ok": True,
        "count": len(items),
        "items": items,
        "counts": counts,
        "scanned": len(rows),
        "query_terms": terms,
        "filters": filters,
    }


CHARGE_DECISIONS = (*MECHANICAL_VERIFY_DECISIONS, "spawn_verify")  # receipts and the recorded Verify rounds
_CHARGE_SQL = (f"SELECT d.* FROM decisions d WHERE d.decision IN ({','.join('?' for _ in CHARGE_DECISIONS)}) "
               "AND d.{{ws}} IN ({wanted}) ORDER BY d.ts, d.rowid")  # superseded ones too


def receipt_rows_from_trail(workstreams: Iterable[str], *, db_path: Optional[Path] = None,
                            conn: Optional[sqlite3.Connection] = None) -> Optional[dict[str, list[dict[str, Any]]]]:
    """Each workstream's Mechanical Verification rows and recorded Verify rounds (`row_to_dict`; superseded ones too),
    oldest first: the Retry round charges' Decision Trail history (`verification.rounds.unit_charges`). ``None`` when
    `trail.db` exists but is unreadable, a lent ``conn`` fails or its ``decisions`` relation lacks a public column
    (unknown, never empty); an absent store or relation has none. Strictly read-only."""
    path, workstreams = resolve_db_path(db_path), list(workstreams)
    try:
        if conn is None:
            if not path.is_file():
                return {str(t): [] for t in workstreams}
            with closing(query_trail_ro(path)) as own:  # budget-aware: a held lock under `best_effort` gives up fast
                return receipt_rows_from_trail(workstreams, db_path=path, conn=own)
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='decisions'").fetchone():
            return {str(t): [] for t in workstreams}
        wanted = [t for t in wanted_workstreams(workstreams) if not contains_holdout_reference(t)]
        sql = _CHARGE_SQL.format(wanted=",".join("?" for _ in wanted))
        rows = read_rows_ro(path, sql, [*CHARGE_DECISIONS, *wanted], conn) if wanted else []
        return None if rows is None else group_rows_by_workstream(wanted, [row_to_dict(r) for r in rows])
    except (sqlite3.Error, OSError, IndexError):  # `IndexError`: a row without a public column
        return None
