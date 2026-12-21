"""The post-commit wake of the session that drives a Retry-limit assessment (Thin Shell).

After `retry_limit.record_dashboard_decision` commits, `wake_driving_session` reads the assessment Card's trusted routing
facts read-only (its stamped creator ``session_id`` and its notify subscriptions, which `retry_limit._spawn_assessment`
wrote through `foundation.kanban_subscribe`), lets `retry_wake_notice.wake_session_key` pick the one keyed session,
and asks the plugin host (`summaries.get_plugin_host`: the ``register(ctx)`` context) to queue
`retry_wake_notice.wake_notice` there with the public ``PluginContext.inject_message(..., session_key=...)``. Only the
host's acceptance (``True``) counts as notified; it never proves a Build. A missing host, target or permission
(``plugins.entries.factonio.allow_gateway_injection``), a refusal or any exception is ``False``: the owner continues
by hand. It never broadcasts, never starts a conversation and never targets the clicking session.

`wake_design_driver` reuses the same seam for the owner's Design decision (#635): the target is the session that
started the Workstream, proven by its ``start_workstream`` entry's Card on the board that entry recorded
(`_starter`), never whichever session spawned the Design Card or clicked.

shortcut: under a classic CLI host Hermes routes ``inject_message`` to that REPL whatever ``session_key`` names; the
Dashboard runs in the gateway, where the key is honoured. Upgrade once Hermes exposes a key-only injection seam.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ..foundation.store_kanban import open_kanban_ro, resolve_kanban_db_path
from ..summaries import get_plugin_host
from ..metrics import design_decision
from ..trail import query_decisions_in_append_order
from ..verification.retry_wake_notice import wake_notice, wake_session_key


def _driver_key(card_id: str, board: Optional[str] = None) -> Optional[str]:
    """The Card's one driving session key (`wake_session_key`) on ``board`` (the real path of a `kanban.db`; ``None``:
    the active board), read-only; ``None`` without one."""
    from hermes_cli import kanban_db_notify
    from hermes_cli.profiles import current_profile_name

    conn = open_kanban_ro(Path(board) if board else resolve_kanban_db_path(None), strict=True)
    if conn is None:
        return None
    with closing(conn):
        row = conn.execute("SELECT session_id FROM tasks WHERE id = ?", (card_id,)).fetchone()
        subs = kanban_db_notify.list_notify_subs(conn, card_id)
    return None if row is None else wake_session_key(row[0], subs, current_profile_name("default"))


def _wake(key_of: Callable[[], Optional[str]], notice: Callable[[], str]) -> bool:
    """Ask the host once to queue ``notice()`` in session ``key_of()``; ``True`` only on its literal acceptance."""
    inject = getattr(get_plugin_host(), "inject_message", None)
    if not callable(inject):
        return False
    try:
        key = key_of()
        return key is not None and inject(notice(), role="user", session_key=key) is True
    except Exception:  # an unreadable board, an absent Hermes seam or a host failure: the owner continues by hand
        return False


def wake_driving_session(row: Mapping[str, Any]) -> bool:
    """Queue one continuation request for the recorded decision ``row`` in the session driving its assessment Card;
    ``True`` only when the host accepted it."""
    return _wake(lambda: _driver_key(str(row["assessment_card_id"])), lambda: wake_notice(row))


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


def _starter_key(workstream: str) -> Optional[str]:
    origin = _starter(workstream)
    return None if origin is None else _driver_key(*origin)


def wake_design_driver(row: Mapping[str, Any]) -> bool:
    """Queue one continuation request for the recorded Design decision ``row`` (`design_decision.wake_notice`) in the
    session that started its Workstream; ``True`` only when the host accepted it."""
    return _wake(lambda: _starter_key(str(row["workstream"])), lambda: design_decision.wake_notice(row))
