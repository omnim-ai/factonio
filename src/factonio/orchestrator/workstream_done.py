"""Manual Done of a Workstream: one ``close_workstream`` Decision Trail row, decided by `manual_done_refusal`.

Owner surfaces only (CLI ``hermes factonio done``, ``POST /workstreams/{workstream}/done``, the owner / orchestrator
agent tool ``factonio_mark_done``); the closure the row feeds is `metrics.workstream_closure.workstream_closure`.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..foundation.store_kanban import resolve_kanban_db_path
from ..foundation.validators import validate_workstream_slug
from ..metrics import thread_cards
from ..metrics.workstream_summary import change_lifecycle, norm_phase, workstream_projection
from ..trail import IdempotencyConflictError, log_decision_idempotent, workstream_closure_marks_from_trail
from ..metrics.workstream_closure import manual_done_refusal
from .common import facade

DONE_ACTORS: tuple[str, ...] = ("cli", "human", "agent")
WHY_MAX_CHARS = 500


def _result(workstream: Any) -> dict[str, Any]:
    echo = workstream[:200].replace("\x00", "") if isinstance(workstream, str) else None
    return {"ok": False, "done": False, "already_done": False, "refused": False, "not_found": False,
            "db_error": False, "workstream": echo, "decision_id": None, "live_card_ids": [], "open_unit_keys": [],
            "error": None}


def _clean_why(why: Any) -> Optional[str]:
    if why is None:
        return None
    if not isinstance(why, str) or not why.strip() or len(why) > WHY_MAX_CHARS or "\x00" in why:
        raise ValueError(f"why must be non-blank text of at most {WHY_MAX_CHARS} characters without NUL bytes")
    return why.strip()


def started_units(units: Any, meta: Mapping[str, Any]) -> list[dict[str, Any]]:
    """``[{key, change_id, state}]`` of every `workstream_projection` unit with a non-archived Build card; ``state``
    is its `change_lifecycle` (``open`` / ``merged`` / ``closed`` / ``unknown``)."""
    out = []
    for unit in units:
        if any(norm_phase(c) == "build" and c.get("status") != "archived" for c in unit["cards"]):
            key = str(unit["key"])
            change_id = {"pr": unit["number"], "local": key.removeprefix("local:")}.get(unit["kind"])
            out.append({"key": key, "change_id": change_id, "state": change_lifecycle(unit, meta.get("change_gates"))})
    return out


def _projection(workstream: str, board: Optional[str]) -> Optional[tuple[list[dict[str, Any]], Mapping[str, Any]]]:
    """``(live cards, meta)`` of ``workstream`` from one `thread_cards` read, else ``None`` (no live card)."""
    res = thread_cards(resolve_kanban_db_path(board), workstream=workstream)
    cards = [c for c in res.get("cards") or () if isinstance(c, dict) and c.get("workstream") == workstream]
    meta = (res.get("workstreams") or {}).get(workstream)
    return (cards, meta) if cards and isinstance(meta, Mapping) else None


def _gate(res: dict[str, Any], workstream: str, board: Optional[str]
          ) -> tuple[Optional[dict[str, Any]], Mapping[str, Any], list[dict[str, Any]]]:
    """``(final result or None, workstream meta, started units)``: every read and refusal before the one write."""
    closure, tasks, _ = facade()._closure_snapshot(workstream, board, None)
    if not closure.get("ok"):
        return {**res, "db_error": True, "error": "kanban.db is unreadable; nothing was recorded"}, {}, []
    try:
        read = _projection(workstream, board)
    except (sqlite3.Error, OSError):
        return {**res, "db_error": True, "error": "a Factonio store is unreadable; nothing was recorded"}, {}, []
    if read is None:
        return {**res, "not_found": True, "error": f"No live Factonio workstream {workstream!r}"}, {}, []
    cards, meta = read
    if closure["closed"] is True:
        marks = workstream_closure_marks_from_trail([workstream]).get(workstream) or {}
        return {**res, "ok": True, "done": True, "already_done": True,
                "decision_id": marks.get("marked_done_id")}, meta, []
    units = started_units(workstream_projection(workstream, cards, meta, meta.get("governing_trail"))[1], meta)
    refusal = manual_done_refusal(tasks, units)
    return ({**res, "refused": True, **refusal} if refusal is not None else None), meta, units


def mark_workstream_done(workstream: Any, *, why: Any = None, actor: str = "cli", idempotency_key: Any = None,
                         board: Optional[str] = None) -> dict[str, Any]:
    """Mark ``workstream`` Done: ``{ok, done, already_done, refused, not_found, db_error, workstream, decision_id,
    live_card_ids, open_unit_keys, error}``.

    Already ``done`` (planned count reached, or an earlier Done still in force) returns ``already_done`` and writes
    nothing. A live card or a started unit whose Change is neither merged nor closed refuses (nothing written).
    Otherwise one ``close_workstream`` row (phase ``merge``, result ``done``) is appended; an ``idempotency_key``
    replays it. Unknown workstream: ``not_found``; an unreadable store: ``db_error`` (fail closed, nothing written)."""
    res = _result(workstream)
    try:
        clean, clean_why = validate_workstream_slug(workstream), _clean_why(why)
        if actor not in DONE_ACTORS:
            raise ValueError(f"actor must be one of {', '.join(DONE_ACTORS)}")
    except ValueError as exc:
        return {**res, "error": str(exc)}
    res["workstream"] = clean
    final, meta, units = _gate(res, clean, board)
    if final is not None:
        return final
    try:
        row, _ = log_decision_idempotent(
            "close_workstream", workstream=clean, repo_slug=str(meta.get("repo") or ""), phase="merge", actor=actor,
            why=clean_why or f"Workstream {clean} marked Done", result="done", idempotency_key=idempotency_key,
            evidence={"actor": actor, "why": clean_why, "units": units, "planned_units": meta.get("planned_units")},
        )
    except IdempotencyConflictError as exc:
        return {**res, "refused": True, "error": str(exc)}
    except ValueError as exc:
        return {**res, "error": str(exc)}
    except (sqlite3.Error, OSError):
        return {**res, "db_error": True, "error": "trail.db is unwritable; nothing was recorded"}
    return {**res, "ok": True, "done": True, "decision_id": row["id"]}
