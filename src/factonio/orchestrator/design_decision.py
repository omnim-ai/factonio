"""The owner's one decision on a Design Card (Thin Shell, #635): gathers the Card and Trail facts, commits the row
once per Workstream and Design Card through `log_decision_once` and, only for a newly written decision on a Design
Card that still awaits it, asks the Workstream's driving session to continue (`wake_design_driver`) after
the commit. The rule is `metrics.design_decision`'s; eligibility is `design_awaiting`'s on the live governing Trail,
the served action's own."""

from __future__ import annotations

from typing import Any, Optional

from ..foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path
from ..foundation.vocabulary import stored_text
from ..metrics.design_decision import design_target_choice, scoped_choice, settled_id
from ..metrics.workstream_summary.governing import public_governing_row
from ..metrics.workstream_summary.projection import design_awaiting
from ..trail import design_decided, governing_decisions_from_trail, log_decision_once
from ..verification.panel import classify_phase_from_card, parse_arena_tag
from contextlib import closing
from pathlib import Path
from typing import Mapping

from ..foundation.kanban_subscribe import subscription_reads
from ..foundation.store_kanban import open_kanban_ro
from ..summaries import inject_session_notice
from ..metrics import design_decision
from ..trail import query_decisions_in_append_order
from typing import Sequence


def wake_session_key(session_id: Any, subs: Sequence[Any], profile: Optional[str]) -> Optional[str]:
    """The one keyed Desktop / TUI session that drives the starting Card, else ``None``: the Card's stamped creator
    ``session_id`` with exactly one TUI subscription on the Card, for that session, in ``profile`` and on no thread.
    A messaging chat id is no session key, and any other or ambiguous subscriber wakes nobody."""
    key = session_id.strip() if isinstance(session_id, str) else ""
    tui = [s for s in subs if isinstance(s, Mapping) and s.get("platform") == "tui"]
    if not key or len(tui) != 1 or not profile:
        return None
    sub = tui[0]
    return key if sub.get("chat_id") == key and sub.get("notifier_profile") == profile and not sub.get("thread_id") \
        else None


def _driver_key(card_id: str, board: Optional[str] = None) -> Optional[str]:
    """The Card's one driving session key (`wake_session_key`) on ``board`` (the real path of a `kanban.db`; ``None``:
    the active board), read-only; ``None`` without one."""
    subscriptions, notifier_profile = subscription_reads()
    conn = open_kanban_ro(Path(board) if board else resolve_kanban_db_path(None), strict=True)
    if conn is None:
        return None
    with closing(conn):
        row = conn.execute("SELECT session_id FROM tasks WHERE id = ?", (card_id,)).fetchone()
        subs = subscriptions(conn, card_id)
    return None if row is None else wake_session_key(row[0], subs, notifier_profile())


def _starter(workstream: str) -> Optional[tuple[str, Optional[str]]]:
    """``(Card id, board)`` of the Workstream's one ``start_workstream`` entry (board: the real path of the `kanban.db`
    it recorded, ``None`` when it named none); ``None`` without one or with starts naming different Cards."""
    starts = set()
    for row in query_decisions_in_append_order(("start_workstream",), workstream=workstream):
        evidence = row.get("evidence")
        board = evidence.get("board") if isinstance(evidence, Mapping) else None
        starts.add((str(row.get("card_id") or ""), board if isinstance(board, str) and board else None))
    origin = next(iter(starts)) if len(starts) == 1 else None
    return origin if origin is not None and origin[0] else None


def starting_session(workstream: str) -> Optional[str]:
    """The session that started this Workstream, independent of optional Card notifications."""
    from ..foundation.store_kanban import read_task_row

    origin = _starter(workstream)
    if not origin:
        return None
    card, board = origin
    row = read_task_row(board or resolve_kanban_db_path(None), card, "session_id")
    return row["session_id"] if row else None


def subscribe_starting_session(workstream: str, session: str, task_id: str) -> None:
    """The original board and starting Card supply the route for the session the question named."""
    from ..foundation.store_kanban import open_board, subscribe_driver

    origin = _starter(workstream)
    if origin:
        card, board = origin
        if board and Path(board).resolve() != resolve_kanban_db_path(None).resolve():
            raise OSError("The Workstream started on another board.")
        with open_board() as conn:
            subscribe_driver(conn, task_id, card, session)


def driver_session(workstream: str) -> Optional[str]:
    origin = _starter(workstream)
    return None if origin is None else _driver_key(*origin)


def wake_design_driver(row: Mapping[str, Any]) -> bool:
    """Queue one continuation request for the recorded Design decision ``row`` (`design_decision.wake_notice`) in the
    session that started its Workstream; ``True`` only when the host accepted it."""
    return inject_session_notice(lambda: driver_session(str(row["workstream"])), lambda: design_decision.wake_notice(row))


def design_choice(decision: Any, *, phase: Any, workstream: Any, card_id: Any, supersedes_id: Any) -> Optional[str]:
    """The once-only Design choice of a request (`scoped_choice`) whose Card the board shows is a Factonio Design Card
    of its Workstream (`design_target_choice`), else ``None`` (a generic Trail write that wakes no one). The one
    boundary of the sidebar action and agent logging; `DesignCardFactsUnavailable` on an unreadable board."""
    choice = scoped_choice(decision, phase=phase, workstream=workstream, card_id=card_id, supersedes_id=supersedes_id)
    if choice is None:
        return None
    status, tasks, _ = query_workstream_cards(resolve_kanban_db_path(None), workstream=stored_text(workstream))
    return design_target_choice(choice, status, {str(t.get("id")): classify_phase_from_card(t) for t in tasks}, card_id)


def record_design_decision(decision: str, choice: str, *, workstream: str, card_id: str, **fields: Any
                           ) -> tuple[dict[str, Any], str]:
    """For a `design_choice` ``choice``: append ``decision`` on Design Card ``card_id`` of ``workstream`` unless that Card already records a Design
    decision there (`design_decided`, compared as stored), in the same Trail write transaction: ``(row, "written" |
    "existing" | "replayed")``; the other choice raises `DesignDecisionConflict` and writes nothing. An idempotency
    key keeps its replay / conflict precedence."""
    return log_decision_once(
        decision, existing=lambda conn: settled_id(choice, design_decided(conn, workstream, card_id), card_id),
        workstream=workstream, card_id=card_id, **fields)


def design_card_awaits(workstream: str, card_id: str, decision_id: str) -> bool:
    """Whether ``card_id`` is a Factonio Design Card of ``workstream`` that awaits the owner (`design_awaiting`, as the
    served action decides it) on the live governing Trail without decision ``decision_id``: a Design another
    effective decision already settled never does. ``False`` on any unreadable board or Trail."""
    rows = governing_decisions_from_trail([workstream]).get(workstream)
    status, tasks, _ = query_workstream_cards(resolve_kanban_db_path(None), workstream=workstream)
    if rows is None or status != "ok":
        return False
    cards = [{**t, "phase": classify_phase_from_card(t), "arena_role": (parse_arena_tag(t.get("body")) or {}).get("role")}
             for t in tasks]
    card = next((c for c in cards if c.get("id") == card_id), None)
    trail_rows = [public_governing_row(r) for r in rows if r.get("id") != decision_id]
    return card is not None and design_awaiting(card, cards, trail_rows)


def record_owner_design_decision(decision: str, choice: str, *, workstream: str, card_id: str, **fields: Any
                                 ) -> tuple[dict[str, Any], bool, bool]:
    """`record_design_decision` for the owner's sidebar action: ``(row, replayed, notified)``. Only a newly written
    row on a Design Card that awaits it attempts the one wake, after the commit; ``notified`` is the host's
    acceptance, never proof that anything started."""
    row, status = record_design_decision(decision, choice, workstream=workstream, card_id=card_id, **fields)
    if status != "written":
        return row, True, False
    ws, card = str(row["workstream"]), str(row["card_id"])
    notified = design_card_awaits(ws, card, str(row["id"])) and wake_design_driver(
        {"decision_id": row["id"], "choice": choice, "card_id": card, "workstream": ws})
    return row, False, notified
