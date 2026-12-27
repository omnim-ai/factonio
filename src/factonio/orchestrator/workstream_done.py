"""Manual Done of a Workstream: at most one ``close_workstream`` Decision Trail row, decided by
`metrics.workstream_closure.manual_done_decision` over the one snapshot the served status is projected from.

Owner surfaces only (CLI ``hermes factonio done``, ``POST /workstreams/{workstream}/done``, the owner / orchestrator
agent tool ``factonio_mark_done``); the closure the row feeds is `metrics.workstream_closure.workstream_closure`.
"""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ..foundation.store_kanban import WorkstreamOnOtherBoard, open_kanban_ro, real_board_path, resolve_kanban_db_path
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import StateUnknown
from ..metrics import thread_cards
from ..metrics.workstream_closure import duplicate_side_units, manual_done_decision
from ..metrics.workstream_summary import change_lifecycle, norm_phase, workstream_projection
from ..trail import IdempotencyConflictError, log_decision_once
from .pause_actions import require_archive_board

DONE_ACTORS: tuple[str, ...] = ("cli", "human", "agent")
WHY_MAX_CHARS = 500
_ACTION = "marking it Done"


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


class _Settled(Exception):
    """Ends the Done write transaction without a row; ``result`` is the final response."""

    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__("manual Done settled without a write")
        self.result = result


Snapshot = tuple[list[dict[str, Any]], Mapping[str, Any], Mapping[str, Any]]


def _snapshot(workstream: str, path: Path, tconn: sqlite3.Connection) -> Optional[Snapshot]:
    """``(live cards, meta, closure inputs)`` of ``workstream`` on the board ``path`` from ONE `thread_cards` read
    (one `kanban.db` read transaction; every `trail.db` read on ``tconn``, the Done write transaction), else ``None`` (no live card)."""
    kconn = open_kanban_ro(path, strict=True)
    if kconn is None:
        return None
    inputs: dict[str, dict[str, Any]] = {}
    with closing(kconn):
        res = thread_cards(path, workstream=workstream, conn=kconn, trail_conn=tconn, closure_inputs=inputs)
    cards = [c for c in res.get("cards") or () if isinstance(c, dict) and c.get("workstream") == workstream]
    meta = (res.get("workstreams") or {}).get(workstream)
    closure = inputs.get(workstream)
    return (cards, meta, closure) if cards and isinstance(meta, Mapping) and closure else None


# What an owner's review adds, asked with the open write transaction and the Cards just decided on:
# ``None`` while the Workstream is exactly what was reviewed, else ``(outcome, reason)``.
Reviewed = Callable[[sqlite3.Connection, Sequence[Mapping[str, Any]]], Optional[tuple[str, str]]]


def _decide(res: dict[str, Any], workstream: str, path: Path, row: dict[str, Any], reviewed: Optional[Reviewed]
            ) -> Callable[[sqlite3.Connection], None]:
    """`log_decision_once` ``existing``: inside the write transaction, recheck the board (a first Card elsewhere may
    have claimed the Workstream since the preflight), then read the snapshot and decide. ``not_found``,
    a refusal or ``already_done`` raises `_Settled` (nothing written); ``write`` adds the repo and the observed
    ``units`` / ``planned_units`` / ``card_ids`` to ``row`` (the appended row's late fields). ``reviewed`` is asked last: a
    Card that appears after it is not among the row's ``card_ids`` either, so it reopens the Workstream."""
    def existing(tconn: sqlite3.Connection) -> None:
        require_archive_board(workstream, str(path), _ACTION, tconn)
        read = _snapshot(workstream, path, tconn)
        if read is None:
            raise _Settled({**res, "not_found": True, "error": f"No live Factonio workstream {workstream!r}"})
        cards, meta, inputs = read
        projected = workstream_projection(workstream, cards, meta, meta.get("governing_trail"))[1]
        units, duplicates = started_units(projected, meta), duplicate_side_units(projected, inputs["cards"])
        verdict = manual_done_decision(inputs, [u for u in units if u["key"] not in duplicates], time.time())
        if verdict["action"] == "already_done":
            raise _Settled({**res, "ok": True, "done": True, "already_done": True,
                            "decision_id": verdict["decision_id"]})
        if verdict["action"] != "write":
            raise _Settled({**res, "refused": True, "error": verdict["error"],
                            "live_card_ids": verdict["live_card_ids"], "open_unit_keys": verdict["open_unit_keys"]})
        differs = reviewed(tconn, cards) if reviewed is not None else None
        if differs is not None:
            raise _Settled({**res, "outcome": differs[0], "error": differs[1]})
        row["repo_slug"] = str(meta.get("repo") or "")
        row["evidence"].update(units=units, planned_units=meta.get("planned_units"), card_ids=verdict["card_ids"])
    return existing


def mark_workstream_done(workstream: Any, *, why: Any = None, actor: str = "cli", idempotency_key: Any = None,
                         board: Optional[str] = None, reviewed: Optional[Reviewed] = None) -> dict[str, Any]:
    """Mark ``workstream`` Done: ``{ok, done, already_done, refused, not_found, db_error, workstream, decision_id,
    live_card_ids, open_unit_keys, error}``.

    Inside the one write transaction it reads the workstream once and applies `manual_done_decision`: a live card,
    an open unit (except a recorded duplicate, `duplicate_side_units`) or a closure the rule would not grant refuses;
    an already closed workstream is ``already_done`` (with its Done row's id while one is in force); otherwise one
    ``close_workstream`` row (phase ``merge``, result ``done``, evidence ``{actor, why, units,
    planned_units, card_ids}``) is appended. A committed ``idempotency_key`` replays its stored outcome.
    Before any of that, a replay included, the `kanban.db` used must be the board the Workstream lives on
    (`require_archive_board`): another one is ``refused`` (``blocked_by: other_board``, with ``board`` and
    ``workstream_board``), an unreadable Trail ``db_error`` (``blocked_by: state_unknown``).
    Unknown workstream: ``not_found``; an unreadable store: ``db_error``. Every outcome but ``done`` writes nothing.
    ``reviewed``, asked in that transaction once the rule would write, can only keep the Workstream open: its answer is
    the result's ``outcome`` and ``error``. With it a Done result also says whether a stored outcome was ``replayed``."""
    res = _result(workstream)
    try:
        clean, clean_why = validate_workstream_slug(workstream), _clean_why(why)
        if actor not in DONE_ACTORS:
            raise ValueError(f"actor must be one of {', '.join(DONE_ACTORS)}")
    except ValueError as exc:
        return {**res, "error": str(exc)}
    res["workstream"] = clean
    request = {"actor": actor, "why": clean_why}
    row: dict[str, Any] = {"evidence": dict(request)}
    try:
        path = real_board_path(resolve_kanban_db_path(board))  # the one file checked here and read below
        require_archive_board(clean, str(path), _ACTION)
        stored, status = log_decision_once(
            "close_workstream", existing=_decide(res, clean, path, row, reviewed), late=lambda: row, request_evidence=request,
            workstream=clean, phase="merge", actor=actor, why=clean_why or f"Workstream {clean} marked Done",
            result="done", idempotency_key=idempotency_key,
        )
    except _Settled as settled:
        return settled.result
    except WorkstreamOnOtherBoard as exc:
        return {**res, "refused": True, "blocked_by": exc.blocked_by, "board": exc.here,
                "workstream_board": exc.recorded, "error": str(exc)}
    except StateUnknown as exc:
        return {**res, "db_error": True, "blocked_by": exc.blocked_by, "error": str(exc)}
    except IdempotencyConflictError as exc:
        return {**res, "refused": True, "error": str(exc)}
    except ValueError as exc:
        return {**res, "error": str(exc)}
    except (sqlite3.Error, OSError):
        return {**res, "db_error": True, "error": "a Factonio store is unreadable or unwritable; nothing was recorded"}
    replayed = {} if reviewed is None else {"replayed": status == "replayed"}
    return {**res, "ok": True, "done": True, "decision_id": stored["id"], **replayed}
