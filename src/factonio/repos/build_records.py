"""The Build Card records that locate a Change for the forge gates (the pause gate, #476; absorbed stacks, #620): the
board's worker Build Cards with their runs, the Workstreams its worker Cards establish, and the target each Build
recorded. Reads only; every caller keeps its own
failure policy.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional

from ..config.config import get_repo
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, load_runs_by_task, open_board_ro, query_workstream_cards, resolve_kanban_db_path,
    task_workstream,
)
from ..foundation.vocabulary import WORKER_PROFILE, StateUnknown
from ..trail import query_decisions_by_name, query_decisions_in_append_order
from ..verification import rebase_only as sends
from ..verification.findings_ledger import unit_builds
from ..verification.panel import card_targets, parse_json_dict, parse_json_object_or_none
from ..verification.pause import FORGE_DECISIONS, build_handoff, build_target, card_phase


def worker_builds(*, scoped: bool = False
                  ) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], frozenset[str]]:
    """Every worker Build Card (any status; with any Workstream, or none unless ``scoped``), oldest first, its runs
    by Card id, and the nonempty Workstream of every worker Card of any phase, read in the same snapshot (a Card
    establishes its Workstream; it claims no Change); `sqlite3.Error` / `OSError` when the board cannot be read."""
    scope = f" AND COALESCE({KANBAN_WORKSTREAM_COLUMN}, '') != ''" if scoped else ""
    with open_board_ro() as conn:
        rows = conn.execute(f"SELECT * FROM tasks WHERE assignee = ?{scope} ORDER BY created_at ASC, rowid ASC",
                            (WORKER_PROFILE,)).fetchall()
        cards = [dict(r) for r in rows]
        builds = [c for c in cards if card_phase(c) == "build"]
        workstreams = frozenset(ws for c in cards if (ws := task_workstream(c)))
        return builds, load_runs_by_task(conn, [b["id"] for b in builds]) if builds else {}, workstreams


def require_workstream_cards(workstream: str, unavailable: Callable[[str], Exception], board: Optional[str] = None
                             ) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """`query_workstream_cards` of ``board``'s `kanban.db`; raises ``unavailable(status)`` unless it is ``ok``."""
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if status != "ok":
        raise unavailable(status)
    return tasks, runs


def board_builds() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """`worker_builds` of a Workstream: Cards whose Workstream is NULL or empty are left out."""
    builds, runs, _workstreams = worker_builds(scoped=True)
    return builds, runs


def run_handoffs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every run's recorded handoff (its metadata object, ``{}`` when unreadable), oldest first."""
    return [parse_json_dict(r.get("metadata")) for r in runs]


def readable_handoffs(runs: list[dict[str, Any]]) -> list[Optional[dict[str, Any]]]:
    """`run_handoffs`, keeping what cannot be read: ``None`` for a recorded, non-blank metadata value that is not a
    JSON object (malformed JSON, an array, a string, ...); ``{}`` only when nothing was recorded."""
    return [_handoff(r.get("metadata")) for r in runs]


def _handoff(raw: Any) -> Optional[dict[str, Any]]:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}
    return parse_json_object_or_none(raw)


def newest_handoff(runs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The handoff of a Build's newest completed run itself (`readable_handoffs`: ``None`` when it cannot be read,
    ``{}`` when nothing was recorded); an older run is never consulted."""
    done = [r for r in runs if r.get("outcome") == "completed"]
    return readable_handoffs(done[-1:])[0] if done else {}


def handoff_root(runs: list[dict[str, Any]], change_id: Any) -> Optional[str]:
    """The head a Build's newest completed run itself handed off for Change ``change_id`` (`newest_handoff`,
    `rebase_only.root_head`): the root of its send history."""
    return sends.root_head(newest_handoff(runs), change_id)


def sent_restacks() -> list[dict[str, Any]]:
    """Every sent ``restack_change`` row Factonio's restack writer recorded (`rebase_only.is_system_restack`), of any
    Workstream (the owner CLI records them unscoped); never a dry run or a same-named note."""
    return [r for r in query_decisions_by_name("restack_change") if sends.is_system_restack(r)
            and r.get("result") in FORGE_DECISIONS["restack_change"] and not r["evidence"].get("dry_run")]


def send_history_rows() -> list[dict[str, Any]]:
    """Every row the send history reads (`rebase_only.HISTORY_DECISIONS`, any Workstream), `rebase_only.sequenced` in
    Decision Trail append order; `sqlite3.Error` / `OSError` / ``ValueError`` when the Trail cannot be read."""
    return sends.sequenced(query_decisions_in_append_order(sends.HISTORY_DECISIONS, workstream=""))


def governing_history(full_repo: str, change_id: Any, live: Optional[str], rows: list[dict[str, Any]]
                      ) -> Optional[sends.SendHistory]:
    """The send history (`rebase_only.resolve_sends`) of the newest Build of the Unit whose Factonio rebase-only rows
    Change ``full_repo#change_id`` carries (`rebase_only.maintenance_scope`; the Trail may spell the repository as its
    registered ``repo`` or ``slug``), rooted at that Build's own newest handoff (no head unless it is done), else
    ``None`` when the Change has no confirmed rebase-only send or unsettled attempt. `StateUnknown` when the board
    cannot be read."""
    entry = get_repo(full_repo) or {}
    repos = frozenset({full_repo.lower(), *(str(entry.get(k) or "").lower() for k in ("repo", "slug"))} - {""})
    scope = sends.maintenance_scope(rows, repos, change_id)
    if scope is None:
        return None
    workstream, unit = str(scope[0] or ""), scope[1]
    tasks, runs = require_workstream_cards(workstream, lambda status: StateUnknown(
        f"the board kanban.db is {status}; the Build of the Change cannot be bound", workstream))
    newest = (unit_builds(tasks, unit) or [{}])[-1]
    card = str(newest.get("id") or "")
    head = handoff_root(list(runs.get(card) or []), change_id) if newest.get("status") == "done" else None
    identity = {"workstream": workstream, "change_id": change_id, "unit": unit, "build_card_id": card}
    return sends.resolve_sends(identity, head, rows, repos, live)


def maintenance_round(full_repo: str, change_id: Any, round_id: Any, live: Optional[str]
                      ) -> tuple[bool, Optional[str]]:
    """``(maintained, refusal)`` landing decides from the Change's `governing_history` at the live head ``live``:
    ``(False, None)`` keeps the legacy rules when its lineage has no confirmed rebase-only send (or none at all); an
    unresolved history refuses (``reconcile_required``); else the Verify round whose ``spawn_verify`` row is
    ``round_id`` must have started after the newest confirmed send (`rebase_only.round_refusal`). Read errors
    propagate (`send_history_rows`, `StateUnknown`)."""
    rows = send_history_rows()
    history = governing_history(full_repo, change_id, live, rows)
    if history is None or (history.reconcile is None and not history.maintained):
        return False, None
    seq = next((r["seq"] for r in rows if round_id is not None and r.get("decision") == sends.VERIFY_ROUND_DECISION
                and r.get("id") == round_id), None)
    return True, sends.round_refusal(history, seq)


def recorded_target(task: Mapping[str, Any], runs: list[dict[str, Any]], *, free_text: bool = True
                    ) -> tuple[Mapping[str, Any], Optional[dict[str, Any]], dict[str, Any]]:
    """``(newest handoff, Change reference, target)`` a Build Card recorded (`build_handoff`, `card_targets`,
    `build_target`); `TypeError` / `ValueError` when its recorded target cannot be parsed. Without ``free_text`` only
    structured records count: a Change reference in the Card's title, body or result is never read, while its
    header still stamps a local target."""
    handoff = build_handoff(run_handoffs(runs))
    pr, local = card_targets(dict(task), runs) if free_text else card_targets({}, runs, header=task.get("body"))
    return handoff, pr, build_target(pr, local, handoff)
