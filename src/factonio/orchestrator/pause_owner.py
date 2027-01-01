"""What pause and resume share (`orchestrator.pause_actions`, `orchestrator.pause_resume`): the
preflight, the recorded reason, the Workstream's repository, the pause / resume ledger writer, the
board-scoped pending-decision count and the landed / restacked Changes the Decision Trail recorded."""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import in_worker_context
from ..foundation.shared_reads import StoreChangedError, guarded_ro
from ..foundation.store_kanban import (KANBAN_WORKSTREAM_COLUMN, CardCreationRefused, CardStateUnknown,
                                       board_file, chunked_in_query, open_kanban_ro, tasks_table,
                                       resolve_kanban_db_path, sqlite_problem)
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import (
    PAUSE_HOLD_KEY_PREFIX, StateUnknown, WORKER_PROFILE, WORKSTREAM_PAUSE_DECISIONS, scrub_loosening_hints, workstream_archived,
)
from ..foundation import host_bindings
from ..ledger.moves import moves
from ..trail.pause import repo_slug as repo_slug
from .pause_history import board_stamp, latest
from ..verification.pause import FORGE_DECISIONS
from .common import facade

WHY_MAX_CHARS = 4000
_BOARD_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")  # Hermes board slugs
OWNER_ONLY = ("`hermes factonio {action}` is owner-only: run it outside the factonio worker profile and outside any "
              "Kanban worker run (HERMES_KANBAN_TASK).")


def on_board(board: str | None) -> contextlib.AbstractContextManager[Any]:
    """Scope implicit board reads and writes to the board named by an action or hook."""
    from hermes_cli.kanban_db import scoped_current_board

    return scoped_current_board(board) if board else contextlib.nullcontext()


def pending_decisions(workstream: str, board: Optional[str]) -> int:
    """The Workstream's needs-you count from the served read model, read on ``board`` (the board the Workstream
    lives on, which the action runs on). A count that cannot be read raises `CardStateUnknown` naming this read and
    its error, never a fallback: pause evidence and resume decide work from it."""
    try:
        with on_board(board):
            return int(facade().needs_you_total(workstream))
    except Exception as exc:
        # The page hides the cause of an unreadable record. An owner action needs the rule's refusal.
        reason = exc.__cause__ if isinstance(exc.__cause__, StateUnknown) else exc
        raise CardStateUnknown(f"the pending decisions cannot be read ({reason})", workstream) from None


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
    from ..foundation.store_kanban import board_slugs

    return next((s for s in board_slugs() if os.path.realpath(kanban_db_path(board=s)) == db_path), None)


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
    """Whether ``workstream`` is archived, from every worker Card on board ``conn`` in any status, read afresh on each call. The
    record answers once none is left. A board that cannot be read is `CardStateUnknown`, never "not archived"."""
    try:
        rows = conn.execute(f"SELECT id, assignee, status, {KANBAN_WORKSTREAM_COLUMN} FROM {tasks_table(conn)} WHERE "
                            f"{KANBAN_WORKSTREAM_COLUMN} = ? AND assignee = ?", (workstream, WORKER_PROFILE)).fetchall()
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"the board kanban.db is {sqlite_problem(exc)} ({exc})", workstream) from None
    keys = ("id", "assignee", "status", "workstream")
    from ..trail.pause import put_away
    cards = [dict(zip(keys, row, strict=True)) for row in rows]
    return workstream_archived(workstream, cards) if cards else put_away(workstream)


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
        cleaned = _clean_why(why)
        from .pause_history import require_writable
        require_writable(workstream, required=True)
        return None, cleaned
    except ValueError as exc:
        return refused(workstream, str(exc)), None


def decision_why(default: str, why: Optional[str]) -> str:
    return scrub_loosening_hints(f"{default}: {why}" if why else default, default)[:WHY_MAX_CHARS]


def commit_hold(decision: str, *, workstream: str, actor: str, why: str, evidence: Mapping[str, Any],
                      result: str, repo: str, row_id: Optional[str] = None,
                      idempotency_key: Optional[str] = None
                      ) -> tuple[dict[str, Any], bool]:
    """Serialize with board claims, but keep the path out of the ledger."""
    if decision not in WORKSTREAM_PAUSE_DECISIONS:
        raise ValueError("Expected pause or resume.")
    details = dict(evidence)
    board = details.pop("board")
    slug = board_slug(board)
    if os.path.realpath(resolve_kanban_db_path(slug)) != board:
        raise CardStateUnknown("The board could not be identified. Please try again.", workstream)
    prior = latest(workstream)
    if prior and prior["decision"] == decision:
        return prior, False
    facts = {"repo": repo, "board_name": slug, "board_stamp": board_stamp(board), "result": result, "evidence": details}
    receipt = host_bindings.record_command(workstream, decision, actor, facts, note=why, identity=row_id, key=idempotency_key)
    return {"id": receipt["decision_id"]}, True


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
    """A ``land_change`` / ``restack_change`` row as a target fact: ``change_id`` is a branch or a Change number."""
    change = row_evidence(row).get("change_id")
    target: dict[str, Any] = {"branch": change} if isinstance(change, str) else {"pr_number": change}
    return {**target, "repo": canonical_repo(row_evidence(row).get("repo") or row.get("repo_slug"), repo),
            "head_sha": head, "ts": row.get("ts")}


def landed_changes(repo: str) -> list[dict[str, Any]]:
    """Every ``land_change`` row with result ``merged``, of any Workstream (a landing may record none)."""
    from ..ledger.landings import landings
    return [_change_fact(r, repo, None) for r in landings(complete=True)]


def closed_changes(repo: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_change_fact(row, repo, None) for row in rows if row["evidence"].get("change_closed")]


def published_changes(workstream: str, repo: str) -> list[dict[str, Any]]:
    """The Change each published local branch of ``workstream`` became, at the head it was published at (`is_landed`). A
    publication that recorded no Workstream counts too; its Repository, branch and head still have to match."""
    from ..ledger.publications import publications

    return [{**_change_fact(r, repo, row_evidence(r).get("head_sha")), "head_branch": row_evidence(r).get("branch")}
            for r in publications(complete=True) if r["workstream"] in (workstream, "")]


def sent_restacks(repo: str) -> list[dict[str, Any]]:
    """Every sent restack or base-only update of any Workstream (the owner CLI records them unscoped), matched to its Build
    by repository and target (`recorded_head`) or, base-only, by its Card (`published_build`)."""
    rows = [(r, row_evidence(r)) for r in moves()
            if r["result"] in FORGE_DECISIONS[r["decision"]] and row_evidence(r).get("pushed") is True]
    return [{**_change_fact(r, repo, ev.get("new_head_sha")), "head_branch": ev.get("head_branch"),
             "build_card_id": r.get("card_id") if r["decision"] == "rebase_change" else None} for r, ev in rows]
