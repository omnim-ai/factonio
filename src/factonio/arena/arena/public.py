"""Barrier-scrubbed public Arena summaries for the dashboard and metrics."""

from __future__ import annotations

import math
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Optional

from ...foundation.store_kanban import open_kanban_ro
from ...foundation.validators import ARENA_ID_RE
from ...foundation.vocabulary import ARENA_TARGETS
from ...trail import contains_holdout_reference
from .manifests import MANIFEST_NAME, created_ns, load_manifest, runs_root, safe_workstream


# --- read-only Dashboard summaries ------------------------------------------------------------

_SUMMARY_COLS = "id, title, status, created_at, completed_at, model_override"
_JUDGE_STAMP_LIKE = "%(role=`judge`%"


def read_arena_tasks(
    db_path: Path, ids: list[str], arena_ids: list[str], borrowed: Optional[sqlite3.Connection] = None
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]], Optional[str]]:
    """One ``mode=ro`` query for every candidate id and judge stamp across ``arena_ids`` (never writes).

    Error strings carry no filesystem path, so they are safe for Dashboard payloads. A ``borrowed`` connection is
    queried instead of opening `kanban.db` (never closed; its ``sqlite3.Error`` propagates).
    """
    clauses = ["(status != 'archived' AND body LIKE ?)"]
    params: list[Any] = [_JUDGE_STAMP_LIKE]
    if ids:
        clauses.append(f"id IN ({','.join('?' for _ in ids)})")
        params.extend(ids)
    sql = f"SELECT {_SUMMARY_COLS}, body FROM tasks WHERE {' OR '.join(clauses)} ORDER BY created_at, rowid"
    if borrowed is not None:
        return (*_partition_arena_rows(borrowed.execute(sql, params).fetchall(), ids, arena_ids), None)
    try:
        conn = open_kanban_ro(db_path)
    except sqlite3.Error:
        return {}, {}, "kanban.db unreadable"
    if conn is None:
        return {}, {}, "kanban.db not found"
    try:
        rows = conn.execute(sql, params).fetchall()
    except sqlite3.Error:
        return {}, {}, "kanban.db unreadable"
    finally:
        conn.close()
    tasks, judges = _partition_arena_rows(rows, ids, arena_ids)
    return tasks, judges, None


def _partition_arena_rows(
    rows: list[Any], ids: list[str], arena_ids: list[str]
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Split query rows into candidate tasks by id and non-archived judge cards per arena."""
    wanted = set(ids)
    tasks: dict[str, dict[str, Any]] = {}
    judges: dict[str, list[dict[str, Any]]] = {aid: [] for aid in arena_ids}
    for r in rows:
        row = {k: r[k] for k in r.keys() if k != "body"}
        if str(r["id"]) in wanted:
            tasks[str(r["id"])] = row
        if str(r["status"]) == "archived":
            continue
        body = str(r["body"] or "")
        for aid in arena_ids:
            if f"- Arena: `{aid}` (role=`judge`" in body:
                judges[aid].append(row)
    return tasks, judges


def scrub(text: Any) -> Optional[str]:
    """Public string fields are a real ``str`` without a holdout reference, else ``None``."""
    return text if isinstance(text, str) and not contains_holdout_reference(text) else None


def fair_slot(slot: Any) -> Optional[str]:
    """An excluded comparison participant must not be identified by its slot or an advisory."""
    return scrub(slot) if isinstance(slot, str) and "holdout" not in slot.casefold() else None


def _public_candidate(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "slot": fair_slot(entry.get("slot")),
        **{k: scrub(entry.get(k)) for k in ("vendor", "model", "task_id", "status")},
        "artifact_ready": entry.get("artifact_ready") is True,
    }


def _public_judge(judge: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Typed judge projection: manifest data never reaches the payload except as ``str``/``bool``/``None``."""
    if not judge:
        return None
    cross_vendor = judge.get("cross_vendor")
    return {
        **{k: scrub(judge.get(k)) for k in ("task_id", "status", "vendor", "model")},
        "cross_vendor": cross_vendor if isinstance(cross_vendor, bool) else None,
    }


# Per-manifest failures: corrupt JSON shapes, non-finite numbers, unreadable files.
MANIFEST_ERRORS = (TypeError, ValueError, KeyError, AttributeError, OSError, OverflowError)


def public_manifest_ok(manifest: dict[str, Any], workstream: str, arena_id: str) -> bool:
    """Only manifests whose identity matches their ``<workstream>/arena/<arena_id>`` directory reach Dashboard payloads."""
    raw_workstream = manifest.get("workstream")
    return (
        str(manifest.get("arena_id")) == arena_id
        and isinstance(raw_workstream, str)
        and bool(raw_workstream)
        and safe_workstream(raw_workstream) == workstream
        and (manifest.get("target") or "define") in ARENA_TARGETS
        and not any(isinstance(manifest.get(k), float) and not math.isfinite(manifest[k]) for k in ("created_at_ns", "created_at"))
        and not contains_holdout_reference(raw_workstream)
        and not contains_holdout_reference(arena_id)
    )


def discover_public_manifests(workstreams: Iterable[str]) -> list[dict[str, Any]]:
    """Every Dashboard-safe manifest of ``workstreams``, newest first; unreadable or corrupt ones are skipped."""
    root = runs_root()
    found: list[tuple[tuple[int, int, str], dict[str, Any]]] = []
    for name in sorted({safe_workstream(str(t)) for t in workstreams if t}):
        arena_root = root / name / "arena"
        try:
            if not arena_root.is_dir():
                continue
            entries = sorted(arena_root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not ARENA_ID_RE.match(entry.name):
                continue
            path = entry / MANIFEST_NAME
            manifest = load_manifest(path)
            try:
                if manifest is None or not public_manifest_ok(manifest, name, entry.name):
                    continue
                found.append(((created_ns(manifest), int(path.stat().st_mtime_ns), entry.name), manifest))
            except MANIFEST_ERRORS:
                continue
    found.sort(key=lambda item: item[0], reverse=True)
    return [manifest for _, manifest in found]


def candidate_task_ids(manifests: Iterable[dict[str, Any]]) -> list[str]:
    """Sorted unique candidate task ids; a non-list ``candidates`` contributes none."""
    ids: set[str] = set()
    for m in manifests:
        raw_cands = m.get("candidates")
        if not isinstance(raw_cands, list):
            continue
        ids.update(str(c["task_id"]) for c in raw_cands if isinstance(c, dict) and c.get("task_id"))
    return sorted(ids)


def public_summary(manifest: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    """Path-free, strictly typed, holdout-scrubbed arena projection shared by every Dashboard payload."""
    from ...trail.readers import local_reply
    excluded = {c["slot"] for c in state["candidates"] if c.get("slot") and fair_slot(c["slot"]) is None and isinstance(c["slot"], str)}
    return local_reply({
        "arena_id": str(manifest["arena_id"]),
        "workstream": str(manifest["workstream"]),
        "repo": scrub(manifest.get("repo")),
        "target": str(manifest.get("target") or "define"),
        "title": scrub(manifest.get("title")),
        "status": str(state["status"]),
        "created_at": int(created_ns(manifest) // 1_000_000_000) or None,
        "candidates": [_public_candidate(c) for c in state["candidates"]],
        "judge": _public_judge(state["judge"]),
        "ready_for_synthesis": state["ready_for_synthesis"] is True,
        "synthesized": state["synthesized"] is True,
        "canonical_artifact_exists": state["canonical_artifact_exists"] is True,
        # A slot excluded from the candidate must not reappear in its missing-Card advisory.
        "advisories": [a for a in state["advisories"] if scrub(a) is not None and not any(slot in a for slot in excluded)],
    }, str(manifest["workstream"]))
