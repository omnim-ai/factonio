"""Thin shell (read-only): the store loss and deferred Merge Gate criteria of a landing target
(`verification.deferred_criteria`).

Every landing path reads here, through the publication links the specialist review reads
(`specialist_gate.verify_trail_rows`), whether Factonio's stores still hold the Change's Verification
(`land_store_refusal`) and the deferred Merge Gate criteria of the Behavior Checks bound to the landed target
(`deferral_gate`).
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import Any, Mapping, Optional

from ..foundation.store_kanban import load_runs_by_task, open_kanban_ro, resolve_kanban_db_path, select_list, table_columns
from ..foundation.validators import is_full_sha
from ..foundation.vocabulary import VERIFY_PHASES
from ..trail.store import query_trail_ro, resolve_db_path, trail_db_exists
from ..verification.deferred_criteria import store_loss_refusal
from ..verification.findings_ledger import card_target_head
# The `deferred_criteria` core through the `panel` facade, which already applies its supersession rule.
from ..verification.panel import card_targets, deferral_ci_status, deferred_kinds, parse_json_dict, recorded_lane_ids
from ..verification.panel_parts.stamps import BEHAVIOR_TASK_KEYS, CODE_TASK_KEYS, card_header_block, classify_phase
from ..verification.rounds import SubjectClaim
from .round_scope import published_branches, read_landing_round
from .specialist_gate import Target, round_recorded, verify_trail_rows

_VERIFY_COLUMNS = ("id", "title", "status", "skills", "body", "result")
CardRuns = list[tuple[dict[str, Any], list[dict[str, Any]]]]


def _verify_cards() -> CardRuns:
    """Every Code / Behavior Check card (archived too) with its runs; read errors propagate. Never creates the board
    (a missing one raises: `land_store_refusal` refuses before any caller gets here)."""
    conn = open_kanban_ro(resolve_kanban_db_path(), strict=True)
    if conn is None:
        raise sqlite3.OperationalError("kanban.db is missing")
    with closing(conn):
        available = table_columns(conn, "tasks", strict=True)
        if not available:
            return []
        tasks = [t for t in (dict(r) for r in conn.execute(
            f"SELECT {select_list(_VERIFY_COLUMNS, available)} FROM tasks")) if classify_phase(t) in VERIFY_PHASES]
        runs = load_runs_by_task(conn, [t["id"] for t in tasks]) if tasks else {}
    return [(t, runs.get(t["id"]) or []) for t in tasks]


def _store_state(probe: Any) -> Optional[str]:
    """``None`` when ``probe`` reads its store, else why not (``missing`` / ``unreadable or corrupt``)."""
    try:
        return None if probe() else "missing"
    except (sqlite3.Error, OSError):
        return "unreadable or corrupt"


def _kanban_present() -> bool:
    conn = open_kanban_ro(resolve_kanban_db_path(), strict=True)
    if conn is None:
        return False
    with closing(conn):
        table_columns(conn, "tasks", strict=True)  # a corrupt file raises; a board without tasks is no state
    return True


def _trail_present() -> bool:
    path = resolve_db_path(None)
    if not trail_db_exists(path):
        return False
    with closing(query_trail_ro(path)) as conn:
        conn.execute("SELECT id FROM decisions LIMIT 1").fetchall()
    return True


def _round_cards(row: Optional[Mapping[str, Any]]) -> frozenset[str]:
    """Every Code / Behavior Check card id a ``spawn_verify`` ``row`` names (standard lanes and panel roster)."""
    ev = row["evidence"] if row is not None else {}
    own = (ev.get(k) for k in (*CODE_TASK_KEYS, *BEHAVIOR_TASK_KEYS))
    return frozenset(i.strip() for i in own if isinstance(i, str) and i.strip()) | frozenset(recorded_lane_ids(ev))


def _card_head(task: Mapping[str, Any], runs: list[dict[str, Any]]) -> Optional[str]:
    """The head a PR-target Verification card ran at: its header ``- Expected HEAD SHA:`` stamp (`card_target_head`; a
    malformed or conflicting stamp is unknown), else its latest run's ``head_sha``; ``None`` when unknown."""
    if "- Expected HEAD SHA:" in card_header_block(task.get("body")):
        return card_target_head(task.get("body"))
    head = parse_json_dict((runs[-1] if runs else {}).get("metadata")).get("head_sha")
    return str(head).lower() if is_full_sha(head) else None


def _bound(task: dict[str, Any], runs: list[dict[str, Any]], key: str, target: Target, head_sha: Optional[str],
           links: Mapping[str, list[tuple[str, str]]]) -> bool:
    """Whether a Verification card is bound to the landed ``target``: a local branch's card (at exactly ``head_sha``
    unless it is ``None``); a numbered Change's PR-target card unless its recorded head (`_card_head`) is
    known and differs from a given ``head_sha`` (an unknown head stays bound: fail closed), or a local-target card at a
    ``(head_sha, base_branch)`` a ``published`` ``publish_change`` row links to it (`published_branches`, the rule
    `round_matches` applies) and, given ``head_sha``, at exactly that head (an older-head card binds no deferral)."""
    try:
        pr, local = card_targets(task, runs)
    except (TypeError, ValueError):
        return False  # malformed run metadata names no target
    if local is not None and str(local.get("repo") or "").lower() != key:
        return False
    if "branch" in target:
        return local is not None and local["branch"] == target["branch"] and head_sha in (None, local["head_sha"])
    if local is not None:
        return (local["head_sha"], local["base_branch"]) in links.get(local["branch"], []) \
            and head_sha in (None, local["head_sha"])
    return (pr is not None and str(pr.get("repo") or "").lower() == key and pr.get("number") == target["pr_number"]
            and (not head_sha or _card_head(task, runs) in (None, head_sha)))


def land_store_health() -> dict[str, Optional[str]]:
    """`LAND_STORES` name -> ``None`` (readable) or why not; strictly read-only, never creating either store."""
    return {"kanban.db": _store_state(_kanban_present), "trail.db": _store_state(_trail_present)}


def land_store_refusal(full_repo: str, target: Target, claim: Optional[SubjectClaim] = None) -> Optional[str]:
    """Why landing ``target`` is refused for lost Factonio state (``None``: it is not), decided by
    `store_loss_refusal` over one read of both stores' health, of whether any Verify row binds the Change (tracked)
    and of the cards the round governing ``claim``'s Unit names (the round the Verify gate decides on). Strictly read-only; a
    store that fails mid-read refuses as unreadable."""
    health = land_store_health()
    if any(health.values()):
        return store_loss_refusal(health)
    key = full_repo.lower()
    try:
        active = verify_trail_rows(full_repo)
        links = published_branches(active, int(target["pr_number"])) if "pr_number" in target else {}
        tracked = round_recorded(full_repo, target, links)
        cards = _verify_cards() if tracked else []
    except (sqlite3.Error, OSError, ValueError):
        return store_loss_refusal({})
    row = read_landing_round(full_repo, target, claim).row
    return store_loss_refusal(
        health, tracked=tracked, named=_round_cards(row),
        on_board=frozenset(str(t["id"]) for t, _ in cards),
        bound_on_board=any(_bound(t, r, key, target, None, links) for t, r in cards))


def _card_deferral(runs: list[dict[str, Any]]) -> Optional[frozenset[str]]:
    return deferred_kinds(parse_json_dict((runs[-1] if runs else {}).get("metadata")))


def bound_deferral(full_repo: str, target: Target, head_sha: str) -> Optional[frozenset[str]]:
    """The union of the ``deferred_criteria`` kinds over every non-archived Behavior Check card bound to the landed
    ``target`` at ``head_sha`` (`_bound`); ``None`` (fail closed) when a bound card's deferral is malformed. Read errors
    propagate. Strictly read-only."""
    key = full_repo.lower()
    links = published_branches(verify_trail_rows(full_repo), int(target["pr_number"])) if "pr_number" in target else {}
    kinds: set[str] = set()
    for task, runs in _verify_cards():
        if task.get("status") == "archived" or classify_phase(task) != "verify-behavior" \
                or not _bound(task, runs, key, target, head_sha.lower(), links):
            continue
        found = _card_deferral(runs)
        if found is None:
            return None
        kinds |= found
    return frozenset(kinds)


DEFERRAL_UNREADABLE = ("the Behavior Checks bound to this Change could not be read (kanban.db / trail.db read "
                       "failed); refusing to land")


def deferral_gate(facts: dict[str, Any], gate: dict[str, Any], full_repo: str, target: Target, *, forge: str,
                  conclusions: Any) -> tuple[dict[str, Any], Optional[str]]:
    """``(gate, unreadable refusal)``: apply the bound deferral (`bound_deferral`) to the ``ci_status`` fact
    (`deferral_ci_status` over the gate's raw ``conclusions``) before a land path's `land_authorization`; an unmet
    deferral joins the returned gate's ``blockers``, so the Merge Gate refusal names its kind. A failed read leaves
    ``facts`` unchanged and returns `DEFERRAL_UNREADABLE`, which the land path applies as its Verify refusal."""
    try:
        kinds = bound_deferral(full_repo, target, str(gate.get("head_sha") or ""))
    except (sqlite3.Error, OSError, ValueError):
        return gate, DEFERRAL_UNREADABLE
    facts["ci_status"], why = deferral_ci_status(
        facts.get("ci_status"), kinds, forge=forge, checks=gate.get("checks"), check_conclusions=conclusions,
        blocker_categories=gate.get("blocker_categories"))
    return (gate if why is None else {**gate, "blockers": [*(gate.get("blockers") or []), why]}), None
