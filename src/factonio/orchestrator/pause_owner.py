"""What the owner's pause and resume share (`orchestrator.pause_actions`, `orchestrator.pause_resume`): the
owner-only preflight, the recorded reason, the Workstream's repository, the one pause / resume row writer and the
board-scoped pending-decision count."""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, NamedTuple, Optional

from ..config.config import in_worker_context
from ..foundation.store_kanban import (KANBAN_WORKSTREAM_COLUMN, BoardUnavailable, CardCreationRefused, CardStateUnknown,
                                       StoreChangedError, board_busy_s, board_file, board_health, chunked_in_query, open_kanban_ro,
                                       resolve_kanban_db_path, sqlite_problem)
from ..foundation.store_snapshot import Tries, healthy_ro, snapshot_ro
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import (PAUSE_HOLD_KEY_PREFIX, WORKER_PROFILE, WORKSTREAM_PAUSE_DECISIONS,
                                     scrub_loosening_hints, workstream_archived)
from ..trail import log_decision_once
from ..trail.decisions import workstream_repos_on_conn
from ..trail.pause import latest_on, read_known
from .common import facade

WHY_MAX_CHARS = 4000
_BOARD_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")  # Hermes board slugs
OWNER_ONLY = ("`hermes factonio {action}` is owner-only: run it outside the factonio worker profile and outside any "
              "Kanban worker run (HERMES_KANBAN_TASK).")


def pending_decisions(workstream: str, board: Optional[str]) -> int:
    """The Workstream's needs-you count from the served read model, read on ``board`` (the board the Workstream
    lives on, which the action runs on). A count that cannot be read raises `CardStateUnknown` naming this read and
    its error, never a fallback: pause evidence and resume decide work from it."""
    from hermes_cli.kanban_db import scoped_current_board

    try:
        with scoped_current_board(board) if board else contextlib.nullcontext():
            return int(facade().needs_you_total(workstream))
    except Exception as exc:
        raise CardStateUnknown(f"the pending decisions cannot be read ({exc})", workstream) from None


def reported_pending(workstream: str, board: Optional[str]) -> Optional[int]:
    """`pending_decisions` for a result that decides nothing: read now, ``None`` when unknown (never an earlier
    count)."""
    try:
        return pending_decisions(workstream, board)
    except CardStateUnknown:
        return None


def _board_slug(db_path: str) -> Optional[str]:
    """The slug of the Hermes board whose `kanban.db` is ``db_path`` (a real path, as pause entries record it),
    ``None`` when no board resolves to it."""
    from hermes_cli.kanban_db import kanban_db_path
    from hermes_cli.kanban_db_boards import list_boards

    slugs = (str(meta.get("slug") or "") for meta in list_boards())
    return next((s for s in slugs if s and os.path.realpath(kanban_db_path(board=s)) == db_path), None)


def board_label(db_path: Any) -> str:
    """How a refusal names the board whose `kanban.db` is ``db_path`` without its path: ``board 'default'`` for the
    root board, ``board '<slug>'`` for a named Hermes board, else ``an unnamed board``."""
    from hermes_cli.kanban_db import DEFAULT_BOARD, boards_root, kanban_home

    if not isinstance(db_path, str) or not db_path:
        return "an unnamed board"
    real = os.path.realpath(db_path)
    if real == os.path.realpath(kanban_home() / "kanban.db"):
        return f"board {DEFAULT_BOARD!r}"
    parent = os.path.dirname(real)
    slug = os.path.basename(parent)
    named = os.path.basename(real) == "kanban.db" and os.path.dirname(parent) == os.path.realpath(boards_root())
    return f"board {slug!r}" if named and _BOARD_SLUG.fullmatch(slug) else "an unnamed board"


def pending_on_board(workstream: str, db_path: Optional[str], *, strict: bool = False) -> Optional[int]:
    """`pending_decisions` on the board whose `kanban.db` is ``db_path`` (the board a pause entry recorded, where its
    held Cards are read), whichever board the caller runs on; a board no slug resolves to is an unknown count. An
    unknown count raises `CardStateUnknown` if ``strict`` (pause evidence), else it is ``None`` (only shown, never
    decided on: status and the pause summary)."""
    try:
        here = db_path is None or db_path == os.path.realpath(resolve_kanban_db_path(None))
        slug = None if here else _board_slug(str(db_path))
        if not here and slug is None:
            raise LookupError(f"no board resolves to {db_path}")
        return pending_decisions(workstream, slug)
    except Exception as exc:
        if not strict:
            return None
        if isinstance(exc, CardStateUnknown):
            raise
        raise CardStateUnknown(f"the pending decisions cannot be read ({exc})", workstream) from None


def refused(workstream: Any, error: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "workstream": workstream if isinstance(workstream, str) else None, "error": error, **extra}


class WorkstreamArchived(CardCreationRefused):
    """Every worker Card of the Workstream is archived (`workstream_archived`): it takes no new Card, pause or resume,
    whatever the override, replay key or pause. Nothing was created or recorded."""

    def __init__(self, workstream: str) -> None:
        super().__init__(f"Workstream {workstream!r} is archived: all of its Cards are archived, so it takes no new "
                         "Card. Nothing was created or recorded.")
        self.workstream: Optional[str] = workstream


def archived(conn: sqlite3.Connection, workstream: str) -> bool:
    """Whether board ``conn`` shows ``workstream`` archived, from every worker Card in any status, read afresh on
    each call; a board that cannot be read is `CardStateUnknown`, never "not archived"."""
    try:
        rows = conn.execute(f"SELECT id, assignee, status, {KANBAN_WORKSTREAM_COLUMN} FROM tasks WHERE "
                            f"{KANBAN_WORKSTREAM_COLUMN} = ? AND assignee = ?", (workstream, WORKER_PROFILE)).fetchall()
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"the board kanban.db is {sqlite_problem(exc)} ({exc})", workstream) from None
    keys = ("id", "assignee", "status", "workstream")
    return workstream_archived(workstream, [dict(zip(keys, row, strict=True)) for row in rows])


def archived_refusal(conn: sqlite3.Connection, workstream: str) -> Optional[dict[str, Any]]:
    """The owner's pause or resume refusal of an archived Workstream (`archived`), else ``None``."""
    return refused(workstream, str(WorkstreamArchived(workstream))) if archived(conn, workstream) else None


def unknown_workstream(workstream: str) -> dict[str, Any]:
    """The refusal for a Workstream with no live Card (``not_found``: the routes answer ``404``)."""
    return refused(workstream, f"unknown workstream {workstream!r}: it has no Cards", not_found=True)


def _clean_why(why: Any) -> Optional[str]:
    if why is None:
        return None
    if not isinstance(why, str) or "\x00" in why or len(why) > WHY_MAX_CHARS:
        raise ValueError(f"why must be a string of at most {WHY_MAX_CHARS} characters without NUL")
    return why.strip() or None


def preflight(workstream: Any, why: Any, action: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """``(refusal, clean why)``: refused inside a worker, for an invalid Workstream name or an invalid ``why``."""
    if in_worker_context():
        return refused(workstream, OWNER_ONLY.format(action=action)), None
    try:
        validate_workstream_slug(workstream)
        return None, _clean_why(why)
    except ValueError as exc:
        return refused(workstream, str(exc)), None


def decision_why(default: str, why: Optional[str]) -> str:
    return scrub_loosening_hints(f"{default}: {why}" if why else default, default)[:WHY_MAX_CHARS]


def repo_slug(workstream: str) -> str:
    """The Workstream's repository from its start entry (``""`` when none); `TrailUnavailable` when unreadable."""
    return read_known(workstream, lambda conn: workstream_repos_on_conn(conn, [workstream]).get(workstream, ""))


def record_pause_once(decision: str, *, workstream: str, actor: str, why: str, evidence: Mapping[str, Any],
                      result: str, repo: str, row_id: Optional[str] = None,
                      idempotency_key: Optional[str] = None,
                      claim: Optional[Callable[[sqlite3.Connection], Any]] = None
                      ) -> tuple[dict[str, Any], bool]:
    """Append one ``decision`` row unless the Workstream's newest pause / resume row already is one, checked inside
    the append's own ``BEGIN IMMEDIATE`` transaction: ``(row, written)``; an existing row is returned unchanged. A
    written row gets ``row_id`` and ``idempotency_key`` when given. A ``claim`` (a first pause's board,
    `orchestrator.pause.claimed_board`) runs first in the same transaction; what it raises appends nothing. The row goes only to an existing `trail.db` (only
    Workstream start creates it); a missing one, or any other Trail store error, is `TrailUnavailable` (``state_unknown``)."""
    if decision not in WORKSTREAM_PAUSE_DECISIONS:
        raise ValueError(f"decision must be one of {', '.join(WORKSTREAM_PAUSE_DECISIONS)}")

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        if claim is not None:
            claim(conn)
        latest = latest_on(conn, [workstream]).get(workstream)
        return str(latest["id"]) if latest is not None and latest["decision"] == decision else None

    row, status = log_decision_once(
        decision, existing=existing, workstream=workstream, repo_slug=repo, phase="gate",
        actor=actor, why=why, evidence=dict(evidence), result=result, row_id=row_id, idempotency_key=idempotency_key)
    return row, status == "written"


class Shown(NamedTuple):
    """The private snapshots a read that only shows a pause works on (`governed_pause_snapshot`): it joins no store, so
    it leaves nothing beside one. Whatever decides or writes passes none and reads the stores themselves."""

    trail: sqlite3.Connection
    board: str  # the real path of the board its connection is a snapshot of
    tries: Tries


def shown_board(path: Path, tries: Tries, *, healthy: bool) -> contextlib.AbstractContextManager[Optional[sqlite3.Connection]]:
    """One `snapshot_ro` of the board at ``path`` for what is only shown; ``healthy``: it must also pass `board_health`."""
    def opener(p: Path, immutable: bool) -> Optional[sqlite3.Connection]:
        return open_kanban_ro(p, strict=True, immutable=immutable)

    if not healthy:
        return snapshot_ro(path, opener, tries)
    return healthy_ro(path, opener, tries, lambda pinned: board_health(path, pinned), board_busy_s())


def row_board(row: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The board (real path of its `kanban.db`) a pause row recorded, ``None`` when it names none."""
    evidence = row.get("evidence") if row is not None else None
    board = evidence.get("board") if isinstance(evidence, Mapping) else None
    return board if isinstance(board, str) and board else None


def on_pause_board(conn: sqlite3.Connection, row: Mapping[str, Any], shown: Optional[Shown] = None) -> bool:
    """Whether ``conn`` is the board pause ``row`` holds: holds are created and released only there."""
    board = row_board(row)
    return board is None or board == (board_file(conn) if shown is None else shown.board)


@contextlib.contextmanager
def other_board(path: Path, shown: Optional[Shown]) -> Iterator[sqlite3.Connection]:
    """A read-only connection to the board at ``path`` that a pause recorded (its snapshot when only ``shown``)."""
    with contextlib.ExitStack() as held:
        try:
            other = open_kanban_ro(path, strict=True) if shown is None else \
                held.enter_context(shown_board(path, shown.tries, healthy=False))
        except (sqlite3.Error, OSError) as exc:
            raise BoardUnavailable(f"the board that holds the pause is unreadable ({exc})") from None
        if other is None:
            raise BoardUnavailable("the board that holds the pause is missing")
        held.callback(other.close)
        yield other


def listed_holds(path: Path, names: list[str], tries: Tries, *, healthy: bool = False
                 ) -> tuple[Optional[str], Optional[dict[str, list[dict[str, Any]]]]]:
    """``(board file, {workstream: its hold Cards})`` of one `snapshot_ro` of the board at ``path``; ``None`` holds for a
    missing or unreadable one. ``healthy``: the board must also pass `board_health`, whose error is raised."""
    try:
        with shown_board(path, tries, healthy=healthy) as conn:
            if conn is None:
                return None, None
            out: dict[str, list[dict[str, Any]]] = {}
            for r in chunked_in_query(conn, f"SELECT id, idempotency_key, assignee, status, result, completed_at, "
                                      f"{KANBAN_WORKSTREAM_COLUMN} AS workstream FROM tasks WHERE idempotency_key LIKE ? "
                                      f"AND {KANBAN_WORKSTREAM_COLUMN} IN ({{placeholders}})", names,
                                      prefix_params=(f"{PAUSE_HOLD_KEY_PREFIX}%",)):
                out.setdefault(str(r["workstream"]), []).append(dict(r))
            return os.path.realpath(path), out  # `board_file` of a private copy names no file
    except StoreChangedError:
        raise
    except (sqlite3.Error, OSError):
        return None, None
