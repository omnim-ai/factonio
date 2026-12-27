"""What the owner's pause and resume share (`orchestrator.pause_actions`, `orchestrator.pause_resume`): the
owner-only preflight, the recorded reason, the Workstream's repository, the one pause / resume row writer, the
board-scoped pending-decision count and the landed / restacked Changes the Decision Trail recorded."""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Optional

from ..config.config import in_worker_context
from ..foundation.shared_reads import StoreChangedError, guarded_ro
from ..foundation.store_kanban import (KANBAN_WORKSTREAM_COLUMN, BoardUnavailable, CardCreationRefused, CardStateUnknown,
                                       board_file, chunked_in_query, open_kanban_ro,
                                       resolve_kanban_db_path, sqlite_problem)
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import (landed_as, on_fork, PAUSE_HOLD_KEY_PREFIX, WORKER_PROFILE, WORKSTREAM_PAUSE_DECISIONS,
                                     scrub_loosening_hints, workstream_archived)
from ..trail import log_decision_once, query_decisions_by_name
from ..trail.decisions import workstream_repos_on_conn
from ..trail.pause import latest_on, read_known
from ..verification.pause import FORGE_DECISIONS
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


def board_slug(db_path: str) -> Optional[str]:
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
        slug = None if here else board_slug(str(db_path))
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


def listed_holds(path: Path, names: list[str]) -> tuple[Optional[str], Optional[dict[str, list[dict[str, Any]]]]]:
    """``(board file, {workstream: its hold Cards})`` at ``path``; ``None`` holds for a missing or unreadable board."""
    try:
        with guarded_ro(path, lambda p, immutable: open_kanban_ro(p, strict=True, immutable=immutable)) as conn:
            if conn is None:
                return None, None
            out: dict[str, list[dict[str, Any]]] = {}
            for r in chunked_in_query(conn, f"SELECT id, idempotency_key, assignee, status, result, completed_at, "
                                      f"{KANBAN_WORKSTREAM_COLUMN} AS workstream FROM tasks WHERE idempotency_key LIKE ? "
                                      f"AND {KANBAN_WORKSTREAM_COLUMN} IN ({{placeholders}})", names,
                                      prefix_params=(f"{PAUSE_HOLD_KEY_PREFIX}%",)):
                out.setdefault(str(r["workstream"]), []).append(dict(r))
            return board_file(conn), out
    except StoreChangedError:
        raise
    except (sqlite3.Error, OSError):
        return None, None


# Two sets that hold every open hold Card: the unassigned unfinished Cards (every status but the terminal ones, as ranges of
# Hermes's ``(assignee, status)`` index) and the holds of any age, by key. The Workstream's own Cards are a third.
_UNFINISHED = " OR ".join(f"(assignee {none} AND {status})" for none in ("IS NULL", "= ''") for status in (
    "status < 'archived'", "status > 'archived' AND status < 'done'", "status > 'done'"))
HOLD_READ_LIMIT = 512
_KEYED = f"idempotency_key >= '{PAUSE_HOLD_KEY_PREFIX}' AND idempotency_key < '{PAUSE_HOLD_KEY_PREFIX[:-1]};'"
# A pause's hold Cards by key, each with its ``completed`` event, written under the board's write lock moments after
# ``completed_at``: its id orders the release among the board's other events, until Hermes prunes it.
_HOLDS_SQL = """SELECT h.id, h.idempotency_key, h.assignee, h.status, h.result, h.completed_at, e.id AS released_event, coalesce(e.created_at, h.completed_at) AS released_at
    FROM tasks h LEFT JOIN task_events e ON e.id = (SELECT id FROM task_events WHERE task_id = h.id AND kind = 'completed'
    AND created_at BETWEEN h.completed_at AND h.completed_at + 300 ORDER BY created_at, id LIMIT 1)
    WHERE """
_PAUSE_HOLDS_SQL = (f"{_HOLDS_SQL}(h.idempotency_key = ? OR h.idempotency_key > ? AND h.idempotency_key < ?) "
                    f"AND +h.{KANBAN_WORKSTREAM_COLUMN} = ?")


def open_hold_rows(conn: sqlite3.Connection, workstream: str, *, bounded: bool = False) -> list[dict[str, Any]]:
    """The Workstream's Cards from the first of three sets that is short enough to read whole; each holds all its open hold
    Cards. With `HOLD_READ_LIMIT` or more in every set its own Cards are all read, or, when ``bounded``, `CardStateUnknown` is raised."""
    for where, limit in ((_UNFINISHED, HOLD_READ_LIMIT), (_KEYED, HOLD_READ_LIMIT),
                         (f"{KANBAN_WORKSTREAM_COLUMN} = :ws", HOLD_READ_LIMIT if bounded else -1)):
        rows = [dict(r) for r in conn.execute(f"SELECT id, idempotency_key, assignee, status, {KANBAN_WORKSTREAM_COLUMN} AS "
                                              f"workstream FROM tasks WHERE {where} LIMIT {limit}", {"ws": workstream})]
        if len(rows) != limit:
            return [r for r in rows if r["workstream"] == workstream]
    raise CardStateUnknown("the board holds too many Cards to find an open pause hold Card within the read limit", workstream)


def pause_hold_rows(conn: sqlite3.Connection, workstream: str, pause_id: str) -> list[dict[str, Any]]:
    """The hold Cards of pause ``pause_id`` in any status (its key, or that key and ``:<n>``)."""
    key = f"{PAUSE_HOLD_KEY_PREFIX}{pause_id}"
    return [dict(r) for r in conn.execute(_PAUSE_HOLDS_SQL, (key, f"{key}:", f"{key};", workstream))]


def row_board(row: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The board (real path of its `kanban.db`) a pause row recorded, ``None`` when it names none."""
    evidence = row.get("evidence") if row is not None else None
    board = evidence.get("board") if isinstance(evidence, Mapping) else None
    return board if isinstance(board, str) and board else None


def on_pause_board(conn: sqlite3.Connection, row: Mapping[str, Any]) -> bool:
    """Whether ``conn`` is the board pause ``row`` holds: holds are created and released only there."""
    board = row_board(row)
    return board is None or board == board_file(conn)


@contextlib.contextmanager
def pause_board(conn: sqlite3.Connection, row: Mapping[str, Any]) -> Iterator[sqlite3.Connection]:
    """``conn`` when it is the pause's board, else a read-only connection to the board the pause recorded."""
    if on_pause_board(conn, row):
        yield conn
        return
    try:
        other = open_kanban_ro(str(row_board(row)), strict=True)
    except sqlite3.Error as exc:
        raise BoardUnavailable(f"the board that holds the pause is unreadable ({exc})") from None
    if other is None:
        raise BoardUnavailable("the board that holds the pause is missing")
    with contextlib.closing(other):
        other.row_factory = sqlite3.Row
        yield other


def seen_holds(conn: sqlite3.Connection, workstream: str) -> list[dict[str, Any]]:
    """The Workstream's hold Cards, of any pause, among the first `HOLD_READ_LIMIT` Cards of the two sets above: what is found
    is so, what is not found proves nothing."""
    sets = " UNION ".join(f"SELECT * FROM (SELECT rowid FROM tasks WHERE {where} LIMIT {HOLD_READ_LIMIT})"
                          for where in (_UNFINISHED, _KEYED))
    return [dict(r) for r in conn.execute(f"{_HOLDS_SQL}h.rowid IN ({sets}) AND +h.{KANBAN_WORKSTREAM_COLUMN} = ?", (workstream,))]


# --- Trail rows as resume facts ---------------------------------------------------------------------------------------


def row_evidence(row: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = row.get("evidence")
    return raw if isinstance(raw, Mapping) else {}


def canonical_repo(value: Any, workstream_repo: str) -> Optional[str]:
    """One spelling per registered Repository (its ``repo``), so a slug and an ``owner/name`` target compare equal."""
    spec = str(value or workstream_repo or "")
    entry = facade().get_repo(spec) if spec else None
    return str(entry.get("repo") or entry.get("slug")) if entry is not None else (spec or None)


def _change_fact(row: Mapping[str, Any], repo: str, head: Any) -> dict[str, Any]:
    """A ``land_change`` / ``restack_change`` row as a target fact: ``change_id`` is a branch or a Change number. A landing
    on the integration fork is one of the Repository's local branch, at the head it was verified at."""
    evidence = row_evidence(row)
    if row.get("decision") == "land_change" and on_fork(evidence):
        branch, landed = landed_as(evidence)
        return {"branch": branch, "repo": canonical_repo(evidence.get("registered_repo"), repo), "head_sha": landed,
                "ts": row.get("ts")}
    change = evidence.get("change_id")
    target: dict[str, Any] = {"branch": change} if isinstance(change, str) else {"pr_number": change}
    return {**target, "repo": canonical_repo(evidence.get("repo") or row.get("repo_slug"), repo),
            "head_sha": head, "ts": row.get("ts")}


def landed_changes(repo: str) -> list[dict[str, Any]]:
    """Every ``land_change`` row with result ``merged``, of any Workstream (a landing may record none)."""
    return [_change_fact(r, repo, None) for r in query_decisions_by_name("land_change") if r.get("result") == "merged"]


def published_changes(workstream: str, repo: str) -> list[dict[str, Any]]:
    """The Change each published local branch of ``workstream`` became, at the head it was published at (`is_landed`). A
    publication that recorded no Workstream counts too; its Repository, branch and head still have to match."""
    return [{**_change_fact(r, repo, row_evidence(r).get("head_sha")), "head_branch": row_evidence(r).get("branch")}
            for r in query_decisions_by_name("publish_change")
            if r.get("result") in FORGE_DECISIONS["publish_change"] and r.get("workstream") in (workstream, "", None)]


def sent_restacks(repo: str) -> list[dict[str, Any]]:
    """Every sent restack or base-only update of any Workstream (the owner CLI records them unscoped), matched to its Build
    by repository and target (`recorded_head`) or, base-only, by its Card (`published_build`)."""
    rows = [(r, row_evidence(r)) for name in ("restack_change", "rebase_change") for r in query_decisions_by_name(name)
            if r.get("result") in FORGE_DECISIONS[name] and not row_evidence(r).get("dry_run")]
    return [{**_change_fact(r, repo, ev.get("new_head_sha")), "head_branch": ev.get("head_branch"),
             "build_card_id": r.get("card_id") if r["decision"] == "rebase_change" else None} for r, ev in rows]
