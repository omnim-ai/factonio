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
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple, Optional

from .. import trail
from ..arena.arena import MANIFEST_NAME
from ..arena.arena.manifests import runs_root
from ..config.config import stored_plan_approval
from ..foundation.run_files import Scenarios, private_names
from ..foundation.store_kanban import (
    chunked_in_query, query_workstreams_cards, resolve_kanban_db_path, table_columns,
)
from ..foundation.validators import safe_workstream_dirname
from ..foundation.vocabulary import StateUnknown
from ..trail.reserved_rows import merge_only_rows_on
from ..trail.store import enrich
from ..verification.merge_only import open_questions
from ..verification.panel_parts.stamps import REPO_LINE_RE
from ..verification.plan_review import ACCEPTANCE_NAME, ASK, SPEC_NAME, Plan, PlanRefused
from ..verification.promise_wait import awaits_reply, promise_pins
from ..verification.retry_assessment import PROMISE_APPROVAL_DECISION, newest_run_id
from ..verification.review_correction import header_stamp
from .owner_gates import GateInputs
from .plan_source import PLAN_ROWS, StoreFacts, belongs, observe_plan, origin_slugs, recorded_board

Questions = dict[str, list[Mapping[str, Any]]]  # Workstream -> its open merge-only questions, oldest first


class GateReads(NamedTuple):
    """What `gate_tokens` keyed the memo with and `load_gates` therefore decides on, never on a second read."""

    questions: Questions = {}
    scenarios: Mapping[str, Optional[Scenarios]] = {}  # Workstream -> its private scenario names; ``None``: not readable


NO_READS = GateReads()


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


def _plan_files(name: str) -> tuple[Any, Optional[Scenarios]]:
    """What a plan is judged from in ``name``'s run directory, by identity and time only: both documents, the private
    scenario names no document may repeat, and the Arena manifests; then those names. When something could not be read, a
    one-use token that matches no memoized answer, and ``None``: a generated plan is refused and an older one reads for
    itself, and neither answer outlives this read."""
    try:
        run_dir = runs_root() / safe_workstream_dirname(name)
        scenarios = private_names(run_dir / "holdout")
        arenas = sorted((run_dir / "arena").glob(f"*/{MANIFEST_NAME}"))
        return [_stat(run_dir / SPEC_NAME), _stat(run_dir / ACCEPTANCE_NAME), scenarios,
                [[str(path), _stat(path)] for path in arenas]], scenarios
    except ValueError:
        return "unreadable", None
    except OSError:
        return uuid.uuid4().hex, None


def _asks(entry: Any) -> bool:
    return isinstance(entry, Mapping) and stored_plan_approval(entry).policy == ASK


def gate_tokens(names: Sequence[str], registry: Mapping[str, Any], questions: Questions) -> tuple[dict[str, str], GateReads]:
    """The memo token of each Workstream's gates: its plan files (while any Repository asks) and open questions; and the
    reads they stand for."""
    ask = any(_asks(entry) for entry in registry.values())
    out, scenarios = dict[str, str](), dict[str, Optional[Scenarios]]()
    for name in names:
        files = None
        if ask:
            files, scenarios[name] = _plan_files(name)
        raw = [files, [[q["id"], q["evidence"]] for q in questions.get(name, ())]]
        out[name] = "" if raw == [None, []] else hashlib.sha256(
            json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest()
    return out, GateReads(questions, scenarios)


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


def _only(entries: Sequence[Mapping[str, Any]]) -> Optional[Mapping[str, Any]]:
    return entries[0] if len(entries) == 1 else None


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
               registry: Mapping[str, Any], cards: Sequence[Mapping[str, Any]],
               blocks: Mapping[str, Mapping[str, Any]], reads: GateReads) -> dict[str, GateInputs]:
    """The `GateInputs` of each Workstream that has any. A Workstream can hold Cards of several Repositories, so each gate
    is judged with its own ``registry`` entry, as its write is: a plan with the one its Workstream belongs to
    (`plan_source.belongs`), an amendment with the one its Card is stamped for. ``cards``: the read's live Cards;
    ``blocks``: their `intervention_reads.load_blocks` facts; ``reads``: those of `gate_tokens`. ``sqlite3.Error`` when a
    store cannot be read; an absent Decision Trail offers nothing."""
    if tconn is None or not table_columns(tconn, "decisions", strict=True):
        return {}
    repos = [{**entry, "slug": slug} for slug, entry in registry.items()
             if isinstance(entry, Mapping) and isinstance(entry.get("repo"), str)]
    asking = {str(repo["slug"]): repo for repo in repos if _asks(repo)}
    scope, rows = frozenset(names), _plan_rows(tconn, names) if asking else {}
    planned = {n for n in names if origin_slugs(rows.get(n, [])) <= asking.keys()} if asking else set[str]()
    waiting = {str(c["id"]) for c in cards if awaits_reply(c) and c.get("workstream") in scope}
    wanted = sorted({*planned, *(str(c["workstream"]) for c in cards if str(c.get("id")) in waiting)})
    board = os.path.realpath(resolve_kanban_db_path())
    status, tasks, runs = query_workstreams_cards(Path(), workstreams=wanted, conn=kconn, include_card_fields=True)
    if status != "ok":
        raise sqlite3.OperationalError(f"kanban.db is {status}")
    approved = _approved(tconn, sorted(waiting)) if waiting else frozenset[str]()
    out = {}
    for name in names:
        mine = tasks.get(name, [])
        facts = StoreFacts(board, rows.get(name, []), mine, runs, reads.scenarios.get(name),
                           unread=reads.scenarios.get(name, ()) is None)
        owner = _only([repo for repo in asking.values() if belongs(facts, repo)]) if name in planned else None
        plan = None if owner is None else _plan(owner, name, facts)
        promises = {}
        for card in mine:
            card_id, stamp = str(card["id"]), header_stamp(REPO_LINE_RE, card.get("body"))
            repo = _only([r for r in repos if r["repo"] == stamp]) if card_id in waiting - approved else None
            pins = None if repo is None else promise_pins(
                card, repo=repo, workstream=name, board=board, run_id=newest_run_id(runs.get(card["id"])),
                event=(blocks.get(card_id) or {}).get("event"))
            if repo is not None and pins is not None:
                promises[card_id] = (str(repo["repo"]), pins)
        if plan is not None or promises or reads.questions.get(name):
            out[name] = GateInputs(plan, None if owner is None else str(owner["slug"]), promises,
                                   tuple(reads.questions.get(name, ())))
    return out
