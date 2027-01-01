"""The session that started a Workstream and its subscriptions to Cards started by an answer."""

from contextlib import closing
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..foundation.kanban_subscribe import subscription_reads
from ..foundation.store_kanban import open_board, open_kanban_ro, resolve_kanban_db_path, subscribe_driver
from ..foundation.store_kanban import resolve_board
from ..foundation.validators import valid_session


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
    from .. import ledger
    from ..ledger.plans import governing_plan

    events = ledger.read(workstream)
    plan = governing_plan(events)
    if not plan.origin or sum(1 for e in events if e.type == "request.accepted" and e.data.get("card_id")) > 1:
        return None
    card = plan.origin.data.get("card_id") or (plan.card_id if plan.direct else None)
    return (card, Path(resolve_board(plan.origin.data["board"]))) if card else None


def starting_session(workstream: str) -> str | None:
    """Who hears the owner's answer. Nobody when its key cannot receive one: the owner is asked all the same."""
    from .. import ledger
    from ..ledger.plans import governing_plan

    origin = governing_plan(ledger.read(workstream)).origin
    session = origin.data.get("session") if origin else None
    return session if valid_session(session) else None


def handoff_candidates() -> list[Any]:
    """Only workers still waiting for input need board recovery."""
    from ..foundation.store_kanban import WORKSTREAM_SELECT, open_board_ro

    with open_board_ro() as conn:
        return conn.execute(
            f"SELECT {WORKSTREAM_SELECT}, id, (SELECT max(id) FROM task_runs WHERE task_id=tasks.id), "
            "(SELECT max(id) FROM task_events WHERE task_id=tasks.id AND kind IN ('blocked','block_loop_detected')) "
            "FROM tasks WHERE status IN ('blocked','triage') AND block_kind='needs_input' AND skills LIKE '%factonio:%' ORDER BY rowid"
        ).fetchall()


def subscribe_starting_session(workstream: str, session: str, task_id: str) -> None:
    origin = _starter(workstream)
    if origin:
        card, board = origin
        if board and Path(board).resolve() != resolve_kanban_db_path(None).resolve():
            raise OSError("The Workstream started on another board.")
        with open_board() as conn:
            subscribe_driver(conn, task_id, card, session)
