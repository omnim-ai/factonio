"""The session that started a Workstream and its subscriptions to Cards started by an answer."""

from contextlib import closing
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..foundation.kanban_subscribe import subscription_reads
from ..foundation.store_kanban import open_board, open_kanban_ro, read_task_row, resolve_kanban_db_path, subscribe_driver
from ..foundation.vocabulary import ORIGIN_DECISIONS, WORKSTREAM_PAUSE_DECISIONS
from ..trail import query_decisions_in_append_order


def recorded_board(rows: list[dict[str, Any]]) -> Path | None:
    """The board of the newest pause or resume, otherwise the newest origin."""
    for names in (WORKSTREAM_PAUSE_DECISIONS, ORIGIN_DECISIONS):
        board = next((row["evidence"].get("board") for row in reversed(rows) if row["decision"] in names), None)
        if isinstance(board, str) and board:
            return Path(board)
    return None


def wake_session_key(session_id: Any, subs: Sequence[Any], profile: str | None) -> str | None:
    """A TUI destination is proven only by one matching subscription in this profile, with no thread."""
    key = session_id.strip() if isinstance(session_id, str) else ""
    tui = [s for s in subs if isinstance(s, Mapping) and s.get("platform") in ("tui", "local")]
    if not key or len(tui) != 1 or not profile:
        return None
    sub = tui[0]
    return key if sub.get("chat_id") == key and sub.get("notifier_profile") == profile and not sub.get("thread_id") else None


def _driver_key(card_id: str, board: Path | None = None) -> str | None:
    subscriptions, notifier_profile = subscription_reads()
    conn = open_kanban_ro(board or resolve_kanban_db_path(None), strict=True)
    if conn is None:
        return None
    with closing(conn):
        row = conn.execute("SELECT session_id FROM tasks WHERE id = ?", (card_id,)).fetchone()
        subs = subscriptions(conn, card_id)
    return None if row is None else wake_session_key(row[0], subs, notifier_profile())


def review_driver(workstream: str) -> str | None:
    origin = _starter(workstream)
    return _driver_key(*origin) if origin else None


def _starter(workstream: str) -> tuple[str, Path | None] | None:
    starts = set()
    for row in query_decisions_in_append_order(("start_workstream",), workstream=workstream):
        starts.add((str(row.get("card_id") or ""), recorded_board([row])))
    origin = next(iter(starts)) if len(starts) == 1 else None
    return origin if origin is not None and origin[0] else None


def starting_session(workstream: str) -> str | None:
    origin = _starter(workstream)
    if not origin:
        return None
    card, board = origin
    row = read_task_row(board or resolve_kanban_db_path(None), card, "session_id")
    return row["session_id"] if row else None


def handoff_candidates() -> list[Any]:
    """Only the newest Define and Design in each Workstream can still need review."""
    from ..foundation.store_kanban import WORKSTREAM_SELECT, open_board_ro

    with open_board_ro() as conn:
        rows = conn.execute(
            f"SELECT {WORKSTREAM_SELECT}, id, (SELECT max(id) FROM task_runs WHERE task_id=tasks.id), "
            "CASE WHEN status != 'done' THEN (SELECT max(id) FROM task_events WHERE task_id=tasks.id "
            "AND kind IN ('blocked','block_loop_detected')) END, "
            "CASE WHEN status='done' AND skills LIKE '%factonio:define%' THEN 'plan' "
            "WHEN status='done' AND skills LIKE '%factonio:design%' THEN 'design' END FROM tasks WHERE "
            "(status='done' AND (skills LIKE '%factonio:assess%' OR skills LIKE '%factonio:define%' "
            "OR skills LIKE '%factonio:design%')) OR (status IN ('blocked','triage') "
            "AND block_kind='needs_input' AND skills LIKE '%factonio:define%' AND body LIKE '%- Amendment:%') ORDER BY rowid"
        ).fetchall()
    return list({(row[0], row[4] or row[1]): row for row in rows}.values())


def subscribe_starting_session(workstream: str, session: str, task_id: str) -> None:
    origin = _starter(workstream)
    if origin:
        card, board = origin
        if board and Path(board).resolve() != resolve_kanban_db_path(None).resolve():
            raise OSError("The Workstream started on another board.")
        with open_board() as conn:
            subscribe_driver(conn, task_id, card, session)
