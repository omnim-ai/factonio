"""Thin `mode=ro` reads of the owner gates (`owner_gates`): what each Workstream's Plan, Promise and Merge-only controls
are judged from, on one `/v2` read's lent connections, plus the memo token of everything they read beyond the
Workstream's own store version (`gate_tokens`). One batched query per store and kind, whatever the number of Workstreams;
nothing is written and no forge is asked. Whatever cannot be judged offers no control.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

from .. import trail
from ..arena.arena import MANIFEST_NAME
from ..arena.arena.manifests import runs_root
from ..config.config import stored_plan_approval
from ..foundation.run_files import scan_scenarios
from ..foundation.store_kanban import (
    chunked_in_query, query_workstreams_cards, resolve_kanban_db_path, table_columns,
)
from ..foundation.validators import safe_workstream_dirname
from ..foundation.vocabulary import StateUnknown
from ..trail.reserved_rows import merge_only_rows_on
from ..trail.store import enrich
from ..verification.merge_only import open_questions
from ..verification.plan_review import ACCEPTANCE_NAME, ASK, SPEC_NAME, Plan, PlanRefused
from ..verification.promise_wait import awaits_reply, promise_pins
from ..verification.retry_assessment import PROMISE_APPROVAL_DECISION, newest_run_id
from .owner_gates import GateInputs
from .plan_source import PLAN_ROWS, StoreFacts, observe_plan, recorded_board

Questions = dict[str, list[Mapping[str, Any]]]  # Workstream -> its open merge-only questions, oldest first


def load_questions(tconn: Optional[sqlite3.Connection], registry: Mapping[str, Any]) -> Questions:
    """Every merge-only question the owner can still answer on a registered Repository, by Workstream: the reserved
    history of every Workstream read once (a Change's admissions may come from any), none when a row is unreadable."""
    if tconn is None or not table_columns(tconn, "decisions", strict=True):
        return {}
    try:
        found = open_questions(merge_only_rows_on(tconn))
    except (ValueError, KeyError, TypeError):
        return {}
    out: Questions = {}
    for question in found:
        if question["repo_slug"] in registry:
            out.setdefault(str(question["workstream"]), []).append(question)
    return out


def _stat(path: Path) -> Optional[list[int]]:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    return [st.st_mode, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _plan_files(name: str) -> Any:
    """What a plan is judged from in ``name``'s run directory, by identity and time only: both documents, the private
    scenario names no document may repeat, and the Arena manifests."""
    try:
        run_dir = runs_root() / safe_workstream_dirname(name)
        arenas = sorted((run_dir / "arena").glob(f"*/{MANIFEST_NAME}"))
        return [_stat(run_dir / SPEC_NAME), _stat(run_dir / ACCEPTANCE_NAME), scan_scenarios(run_dir / "holdout"),
                [[str(path), _stat(path)] for path in arenas]]
    except (OSError, ValueError):
        return "unreadable"


def _asks(entry: Any) -> bool:
    return isinstance(entry, Mapping) and stored_plan_approval(entry).policy == ASK


def gate_tokens(names: Sequence[str], registry: Mapping[str, Any], questions: Questions) -> dict[str, str]:
    """The memo token of each Workstream's gates: its plan files (while any Repository asks) and open questions."""
    ask = any(_asks(entry) for entry in registry.values())
    out = {}
    for name in names:
        raw = [_plan_files(name) if ask else None, [[q["id"], q["evidence"]] for q in questions.get(name, ())]]
        out[name] = "" if raw == [None, []] else hashlib.sha256(
            json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest()
    return out


def _plan_rows(tconn: sqlite3.Connection, names: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    col = trail.workstream_column(tconn, "decisions")
    rows = enrich(tconn, chunked_in_query(tconn, f"SELECT * FROM decisions WHERE {col} IN ({{placeholders}}) AND decision "
                                          f"IN ({', '.join('?' for _ in PLAN_ROWS)}) ORDER BY rowid", list(names),
                                          suffix_params=PLAN_ROWS))
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(str(row["workstream"]), []).append(row)
    return out


def _approved(tconn: sqlite3.Connection, card_ids: Sequence[str]) -> frozenset[str]:
    rows = chunked_in_query(tconn, "SELECT card_id FROM decisions WHERE card_id IN ({placeholders}) AND decision = ?",
                            list(card_ids), suffix_params=(PROMISE_APPROVAL_DECISION,))
    return frozenset(str(row[0]) for row in rows)


def _plan(repo: Mapping[str, Any], name: str, facts: StoreFacts) -> Optional[Plan]:
    """The current plan, ``None`` when it cannot be judged, lives on another board or its files changed meanwhile."""
    board = recorded_board(facts.rows)
    if board is not None and os.path.realpath(board) != facts.board:
        return None
    try:
        plan = observe_plan(repo, name, facts)
        return plan if observe_plan(repo, name, facts) == plan else None
    except (PlanRefused, StateUnknown, OSError, ValueError):
        return None


def load_gates(kconn: sqlite3.Connection, tconn: Optional[sqlite3.Connection], names: Sequence[str],
               repos: Mapping[str, Optional[Mapping[str, Any]]], cards: Sequence[Mapping[str, Any]],
               blocks: Mapping[str, Mapping[str, Any]], questions: Questions) -> dict[str, GateInputs]:
    """The `GateInputs` of each Workstream that has any. ``repos``: its registered Repository entry with its ``slug``;
    ``cards``: the read's live Cards; ``blocks``: their `intervention_reads.load_blocks` facts. ``sqlite3.Error`` when
    a store cannot be read; an absent Decision Trail offers nothing."""
    if tconn is None or not table_columns(tconn, "decisions", strict=True):
        return {}
    asking = [n for n in names if _asks(repos.get(n))]
    waiting = {str(c["id"]) for c in cards if awaits_reply(c) and c.get("workstream") in repos}
    wanted = sorted({*asking, *(str(c["workstream"]) for c in cards if str(c.get("id")) in waiting)})
    board = os.path.realpath(resolve_kanban_db_path())
    status, tasks, runs = query_workstreams_cards(Path(), workstreams=wanted, conn=kconn, include_card_fields=True)
    if status != "ok":
        raise sqlite3.OperationalError(f"kanban.db is {status}")
    rows = _plan_rows(tconn, asking) if asking else {}
    approved = _approved(tconn, sorted(waiting)) if waiting else frozenset[str]()
    out = {}
    for name in names:
        repo, mine = repos.get(name), tasks.get(name, [])
        plan = _plan(repo, name, StoreFacts(board, rows.get(name, []), mine, runs)) \
            if repo is not None and name in asking else None
        promises = {str(c["id"]): pins for c in mine if repo is not None and str(c["id"]) in waiting - approved and (
            pins := promise_pins(c, repo=repo, workstream=name, board=board, run_id=newest_run_id(runs.get(c["id"])),
                                 event=(blocks.get(str(c["id"])) or {}).get("event"))) is not None}
        if plan is not None or promises or questions.get(name):
            out[name] = GateInputs(plan, promises, tuple(questions.get(name, ())))
    return out
