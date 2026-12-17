"""Pause and resume in the `/v2` Workstream read models and the owner's pause / resume routes (#476).

Pure core: `with_pause` serves the ``paused`` flag (``None`` when the state cannot be established) and, while paused,
``Paused`` as the sole status label in the existing status slot; `pause_result` and `resume_result` cut the owner
actions' results to the public contract; `refusal_status` maps an action's outcome to its HTTP status.
`listed_pause_states` is the list's read: inside `workstreams.load_scope`'s two read snapshots, one chunked Trail
query (`trail.pause.histories_on`) and one hold Card query decide every Workstream of a batch by
`verification.pause.settled_state`, the rule the owner actions and the Card creation gate read
(`orchestrator.pause.read_state`). A detail's ``pause`` summary is `orchestrator.pause.governed_pause_snapshot`
(`orchestrator.pause_fields`), read by the route.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional, Sequence

from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, board_file, chunked_in_query
from ..foundation.vocabulary import PAUSE_HOLD_KEY_PREFIX
from ..trail.pause import histories_on
from ..verification.pause import open_hold_pauses, open_holds, released_pauses, resumed_pause_id, settled_state

PAUSED_LABEL = "Paused"
PAUSED_TONE = "muted"
_ABSENT: Any = object()

PAUSE_RESULT_KEYS: tuple[str, ...] = ("ok", "workstream", "paused", "already_paused", "decision_id", "running", "held",
                                      "pending_decisions", "forge_operations")
RESUME_RESULT_KEYS: tuple[str, ...] = ("ok", "workstream", "paused", "already_resumed", "resume_incomplete",
                                       "decision_id", "released", "invalidated", "started", "unblocked", "incomplete",
                                       "pending_decisions", "next_steps", "warnings")


def with_pause(view: Mapping[str, Any], paused: Optional[bool], pause: Any = _ABSENT) -> dict[str, Any]:
    """``view`` (a list summary or a detail) with ``paused`` and, for a detail, ``pause`` (``None`` unless paused).
    While paused, ``Paused`` replaces the status label and tone and clears ``status_reason``, ahead of ``Needs you``
    and every other state; the 5-state ``status`` code (its filters and counts) and the served needs are unchanged."""
    out = {**view, "paused": paused}
    if pause is not _ABSENT:
        out["pause"] = pause if paused else None
    if paused:
        out.update(status_label=PAUSED_LABEL, tone=PAUSED_TONE, status_reason=None)
    return out


def pause_result(res: Mapping[str, Any]) -> dict[str, Any]:
    """The public pause result: `PAUSE_RESULT_KEYS` only (never the board path the pause recorded)."""
    return {k: res.get(k) for k in PAUSE_RESULT_KEYS}


def _warning(item: Any) -> str:
    if isinstance(item, Mapping):
        read = str(item.get("read") or "a read")
        return f"{read[:1].upper()}{read[1:]} failed after the release: {item.get('error')}"
    return str(item)


def resume_result(res: Mapping[str, Any]) -> dict[str, Any]:
    """The public resume result: `RESUME_RESULT_KEYS` only, list fields as lists and each warning (a read that
    failed after the hold completed) as one sentence."""
    out = {k: res.get(k) for k in RESUME_RESULT_KEYS}
    for key in ("released", "invalidated", "started", "unblocked", "incomplete", "next_steps"):
        out[key] = list(out[key] or [])
    out["invalidated"] = [{"card_id": i.get("card_id"), "reason": i.get("reason")} for i in res.get("invalidated") or ()]
    out["started"] = [{"card_id": i.get("card_id"), "phase": i.get("phase")} for i in res.get("started") or ()]
    out["warnings"] = [_warning(w) for w in res.get("warnings") or ()]
    return out


def refusal_status(res: Mapping[str, Any]) -> tuple[int, Optional[str]]:
    """``(HTTP status, blocked_by)`` of a pause or resume outcome: ``200`` for ``ok``; ``404`` for an unknown
    Workstream; ``409`` for ``state_unknown``, ``other_board``, an incomplete resume (``resume_incomplete``, still
    paused) or any other refusal of the state the Workstream is in."""
    if res.get("ok"):
        return 200, None
    if res.get("not_found"):
        return 404, None
    if res.get("resume_incomplete") and res.get("paused") is True:
        return 409, "resume_incomplete"
    return 409, str(res.get("blocked_by") or "") or None


_HOLDS_SQL = (f"SELECT id, idempotency_key, assignee, status, result, completed_at, {KANBAN_WORKSTREAM_COLUMN} AS "
              f"workstream FROM tasks WHERE idempotency_key LIKE ? AND {KANBAN_WORKSTREAM_COLUMN} IN ({{placeholders}})")


def listed_pause_states(kconn: Optional[sqlite3.Connection], tconn: Optional[sqlite3.Connection],
                        names: Sequence[str]) -> dict[str, Optional[bool]]:
    """``{workstream: paused}`` of ``names`` over the request's open board ``kconn`` and Trail ``tconn`` (each inside
    its read snapshot). ``None`` when the state cannot be established: a store that cannot be read, Cards with no
    Trail row, an open hold Card with no pause, a resume naming a pause the Trail lacks, or a running resume whose
    hold lives on another board. An open hold with a ``resuming`` row is paused. Never fails the page."""
    if not names:
        return {}
    if kconn is None or tconn is None:
        return dict.fromkeys(names)
    try:
        histories, known = histories_on(tconn, list(names))
        holds: dict[str, list[dict[str, Any]]] = {}
        for r in chunked_in_query(kconn, _HOLDS_SQL, names, prefix_params=(f"{PAUSE_HOLD_KEY_PREFIX}%",)):
            holds.setdefault(str(r["workstream"]), []).append(dict(r))
        here = board_file(kconn)
    except sqlite3.Error:
        return dict.fromkeys(names)
    return {ws: _listed(ws, histories.get(ws, []), ws in known, holds.get(ws, []), here) for ws in names}


def _listed(workstream: str, rows: list[dict[str, Any]], known: bool, holds: list[dict[str, Any]],
            here: Optional[str]) -> Optional[bool]:
    row = rows[0] if rows else None
    board = (row.get("evidence") or {}).get("board") if row is not None and resumed_pause_id(row) else None
    if not known or (board and board != here):
        return None
    pauses = {str(r["id"]): r for r in rows}
    state = settled_state(workstream, row, (open_hold_pauses(holds), released_pauses(holds)), pauses.get,
                          open_holds(holds))
    return None if "unknown" in state else bool(state["paused"])
