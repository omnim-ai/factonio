"""The post-commit wake of the session that drives a Retry-limit assessment (Thin Shell).

After `retry_limit.record_dashboard_decision` commits, `wake_driving_session` reads the assessment Card's trusted routing
facts read-only (its stamped creator ``session_id`` and its notify subscriptions, which `retry_limit._spawn_assessment`
wrote through `foundation.kanban_subscribe`), lets `retry_wake_notice.wake_session_key` pick the one keyed session,
and asks the plugin host (`summaries.get_plugin_host`: the ``register(ctx)`` context) to queue
`retry_wake_notice.wake_notice` there with the public ``PluginContext.inject_message(..., session_key=...)``. Only the
host's acceptance (``True``) counts as notified; it never proves a Build. A missing host, target or permission
(``plugins.entries.factonio.allow_gateway_injection``), a refusal or any exception is ``False``: the owner continues
by hand. It never broadcasts, never starts a conversation and never targets the clicking session.

shortcut: under a classic CLI host Hermes routes ``inject_message`` to that REPL whatever ``session_key`` names; the
Dashboard runs in the gateway, where the key is honoured. Upgrade once Hermes exposes a key-only injection seam.
"""

from __future__ import annotations

from contextlib import closing
from typing import Any, Mapping, Optional

from ..foundation.store_kanban import open_kanban_ro, resolve_kanban_db_path
from ..summaries import get_plugin_host
from ..verification.retry_wake_notice import wake_notice, wake_session_key


def _driver_key(card_id: str) -> Optional[str]:
    """The assessment Card's one driving session key (`wake_session_key`), read-only; ``None`` without one."""
    from hermes_cli import kanban_db_notify
    from hermes_cli.profiles import current_profile_name

    conn = open_kanban_ro(resolve_kanban_db_path(None), strict=True)
    if conn is None:
        return None
    with closing(conn):
        row = conn.execute("SELECT session_id FROM tasks WHERE id = ?", (card_id,)).fetchone()
        subs = kanban_db_notify.list_notify_subs(conn, card_id)
    return None if row is None else wake_session_key(row[0], subs, current_profile_name("default"))


def wake_driving_session(row: Mapping[str, Any]) -> bool:
    """Queue one continuation request for the recorded decision ``row`` in the session driving its assessment Card;
    ``True`` only when the host accepted it."""
    inject = getattr(get_plugin_host(), "inject_message", None)
    if not callable(inject):
        return False
    try:
        key = _driver_key(str(row["assessment_card_id"]))
        return key is not None and inject(wake_notice(row), role="user", session_key=key) is True
    except Exception:  # an unreadable board, an absent Hermes seam or a host failure: the owner continues by hand
        return False
