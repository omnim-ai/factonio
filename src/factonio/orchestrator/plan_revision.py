"""Delivery of the owner's request to change a plan (Domain Operations): one Define Card that returns the whole plan with
the owner's feedback, the original request and its mode's obligations. `verification.plan_review` decides whether a
recorded request is due.

The request is recorded first (`plan_choice`); the delivery then runs under the locks a Build admission takes and may
be repeated until it succeeds. The Card is found by a key bound to the decision, in any status, so a decision never has
two. Its Trail row commits before it does, as at Workstream start: a failure in between leaves no Card and the request
still due. It spends no Retry and reads or writes no other owner decision.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Optional

from ..arena.arena import MANIFEST_NAME
from ..arena.arena.manifests import load_manifest, runs_root
from ..config.config import (
    PLUGIN_ID, WORKER_PROFILE, in_worker_context, kanban_spawn_lock, plan_approval_lock, resolve_publish_policy,
)
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, CardCreationRefused, WorkstreamOnOtherBoard, board_file, board_txn, check_card_creation,
    create_workstream_task, open_board, open_board_ro, query_workstream_cards, require_board_txn, resolve_calling_session_id,
    resolve_kanban_db_path,
)
from ..foundation.validators import safe_workstream_dirname
from ..foundation.vocabulary import SPEC_MODES, StateUnknown
from ..trail import log_decision, read_workstream_rows
from ..verification.decision_host import Caller, caller_verdict
from ..verification.define_outputs import contract_carried
from ..verification.panel_parts.stamps import ARENA_TAG_RE, card_header_block
from ..verification.plan_review import (
    SYNTHESIS, OwnerChoice, Plan, PlanRefused, PlanUnavailable, Producer, Target, request_due, revision_section,
    revision_stamp,
)
from .common import facade, phase_model_kwargs
from .pause_owner import board_slug
from .start import define_request, start_card_plan

UNDELIVERED = "The board, the Decision Trail or a setting could not be read or written."
_SKILL = "factonio:define"
_OPEN_EXEMPT = ("done", "archived", "blocked")


@dataclass(frozen=True)
class Brief:
    """What the Workstream was started with."""

    request: str
    title: str
    mode: str
    issue_number: Optional[int] = None
    escaped_from: Optional[str] = None
    generated: bool = False  # the Workstream's Define Cards generate their `acceptance.md` (`contract_carried`)


def _start_brief(row: Mapping[str, Any], cards: Mapping[str, Mapping[str, Any]]) -> Optional[Brief]:
    evidence, card = row["evidence"], cards.get(str(row.get("card_id")))
    request = define_request(card.get("body")) if card is not None else None
    if request is None or evidence.get("mode") not in SPEC_MODES or evidence.get("skip_define"):
        return None
    return Brief(request, str(row.get("why") or ""), evidence["mode"], evidence.get("issue_number"),
                 evidence.get("escaped_from"))


def _arena_brief(plan: Plan, cards: Mapping[str, Mapping[str, Any]]) -> Optional[Brief]:
    """The request of the Define Arena that produced ``plan``, for a Workstream that never started with a Define."""
    assert isinstance(plan.result, Producer)
    tag = ARENA_TAG_RE.search(card_header_block(cards[plan.result.card_id].get("body")))
    if plan.result.kind != SYNTHESIS or tag is None:
        return None
    path = runs_root() / safe_workstream_dirname(plan.target.workstream) / "arena" / tag.group(1) / MANIFEST_NAME
    manifest = load_manifest(path) or {}
    request = str(manifest.get("request") or "").strip()
    return Brief(request, str(manifest.get("title") or plan.target.workstream), "feature") if request else None


def original_brief(plan: Plan) -> Brief:
    """What ``plan``'s Workstream was asked for: its newest Define start, else the Arena that produced the plan.
    `PlanRefused` when neither names it, `PlanUnavailable` when a store cannot be read."""
    try:
        repo_slug = str(facade().get_repo(plan.target.repository)["slug"])
        status, rows, _ = query_workstream_cards(Path(plan.target.board), workstream=plan.target.workstream)
        if status != "ok":
            raise sqlite3.OperationalError(f"kanban.db is {status}")
        cards = {str(row["id"]): row for row in rows}
        starts = [row for row in read_workstream_rows(plan.target.workstream, ("start_workstream",))
                  if row["repo_slug"] == repo_slug]
        briefs = (_start_brief(row, cards) for row in reversed(starts))
        found = next((brief for brief in briefs if brief is not None), None) or _arena_brief(plan, cards)
        found = found and replace(found, generated=contract_carried(rows))
    except (StateUnknown, sqlite3.Error, OSError, ValueError):
        raise PlanUnavailable("The board, the Decision Trail or the Repository registry could not be read, so the "
                              "Workstream's original request is unknown.") from None
    except (KeyError, TypeError):
        found = None
    if found is None:
        raise PlanRefused("The Workstream's original request could not be read, so the plan cannot go back to Define. "
                          "Ask the Workstream's driving session for a new Define result.")
    return found


def _existing_card(conn: sqlite3.Connection, key: str, target: Target, stamp: str) -> Optional[str]:
    """The Card created for ``key``, in any status; `PlanRefused` when it is not exactly this request's revision."""
    rows = conn.execute(f"SELECT id, body, {KANBAN_WORKSTREAM_COLUMN} FROM tasks WHERE idempotency_key = ?",
                        (key,)).fetchall()
    if not rows:
        return None
    card_id, body, workstream = rows[0]
    if len(rows) > 1 or workstream != target.workstream or stamp not in card_header_block(body):
        raise PlanRefused("Another Card holds this request's delivery key.")
    return str(card_id)


def _require_quiet(target: Target) -> None:
    """`PlanRefused` while a Card of the Workstream may still read or write the plan's documents."""
    status, cards, _ = query_workstream_cards(Path(target.board), workstream=target.workstream)
    if status != "ok":
        raise PlanRefused("The board could not be read.")
    live = next((str(card["id"]) for card in cards if card["status"] not in _OPEN_EXEMPT), None)
    if live is not None:
        raise PlanRefused(f"Card {live} of this Workstream is still open. Let it finish or archive it first.")
    closure = facade()._closure_snapshot(target.workstream, _board(target), None)[0]
    if not closure["ok"] or closure["closed"]:
        raise PlanRefused("The Workstream is closed." if closure["ok"] else "The board could not be read.")


def _board(target: Target) -> Optional[str]:
    """The Hermes board name of ``target``'s board, ``None`` for the current one."""
    if os.path.realpath(resolve_kanban_db_path(None)) == target.board:
        return None
    slug = board_slug(target.board)
    if slug is None:
        raise PlanRefused("The Workstream's board is not one Hermes lists.")
    return slug


def _create(conn: Any, plan: Plan, request: OwnerChoice, key: str, stamp: str) -> str:
    require_board_txn()
    target, brief = plan.target, original_brief(plan)
    repo = facade().get_repo(target.repository)
    slug = str(repo["slug"])
    card = start_card_plan(repo, target.workstream, brief.request, brief.mode, short_title=f"[revise] {brief.title}",
                           go_direct=False, read_only=False, escaped_from=brief.escaped_from,
                           issue_number=brief.issue_number, unit=None, publish_policy=resolve_publish_policy(repo=repo),
                           revision=(stamp, revision_section(plan, request)), generated=brief.generated)
    model = phase_model_kwargs("define", slug)
    session = resolve_calling_session_id(None)
    with board_txn(conn):
        card_id = create_workstream_task(
            conn, title=card["title"][:120], body=card["body"], assignee=WORKER_PROFILE, created_by=PLUGIN_ID,
            workspace_kind="worktree", workspace_path=str(repo["path"]), project_id="", workstream=target.workstream,
            idempotency_key=key, skills=[_SKILL], model_override=model["model_override"],
            provider_override=model["provider_override"], reasoning_effort=model["reasoning_effort"], goal_mode=True,
            session_id=session, board=_board(target), completion_contract=card["contract"])
        log_decision("spawn_revision", workstream=target.workstream, repo_slug=slug, phase="define", card_id=card_id,
                     why="The owner requested changes to the plan", result="spawned",
                     evidence={"plan_decision_id": request.row_id, "plan_version": plan.version, "mode": brief.mode,
                               "board": board_file(conn)})
    facade().auto_subscribe_task(conn, card_id, session_id=session)
    return card_id


def _deliver(target: Target, version: str, decision_id: str) -> str:
    key, stamp = f"factonio-plan-revision:{decision_id}", revision_stamp(version, decision_id)
    with open_board_ro(_board(target)) as conn:
        existing = _existing_card(conn, key, target, stamp)
    if existing is not None:
        return existing
    plan = facade().current_plan(target.repository, target.workstream)
    request = request_due(plan, decision_id) if (plan.target, plan.version) == (target, version) else None
    if request is None:
        raise PlanRefused("The plan, its setting or the recorded request no longer matches that decision, so it is not "
                          "delivered. Check the plan's status.")
    with open_board(_board(target)) as conn:
        check_card_creation(conn, target.workstream)
        _require_quiet(target)
        return _create(conn, plan, request, key, stamp)


def deliver_revision(shown: Plan, decision_id: str, *, caller: Caller, support: Mapping[str, Mapping[str, Any]]) -> str:
    """The Define Card that delivers the owner's recorded request ``decision_id`` on the plan they were ``shown``,
    created unless it exists. `PlanRefused` says why there is none yet; the request stays recorded."""
    verdict = caller_verdict(caller, support)
    if not verdict.allowed:
        raise PlanRefused(verdict.reason)
    card_id, reason = deliver_recorded(shown.target, str(shown.version), decision_id)
    if card_id is None:
        raise PlanRefused(f"Your request is recorded (decision {decision_id}), but no Define Card delivers it yet. "
                          f"{reason} To deliver it later, repeat the same command with the same feedback.")
    return card_id


def require_owner_process() -> None:
    """``PermissionError`` in a worker: no Card's run decides on a plan or delivers the owner's request."""
    if in_worker_context():
        raise PermissionError("the plan decision is owner-only and refused in the factonio worker profile and Kanban "
                              "worker runs")


def deliver_recorded(target: Target, version: str, decision_id: str) -> tuple[Optional[str], str]:
    """``(Define Card, "")`` of the recorded request ``decision_id``, created unless it exists, else ``(None, why there
    is none yet)``. Its caller proved the owner on its own surface; a worker is refused here too."""
    require_owner_process()
    try:
        with kanban_spawn_lock(Path(target.board)), plan_approval_lock():
            return _deliver(target, version, decision_id), ""
    except PlanRefused as exc:
        reason = str(exc)
    except WorkstreamOnOtherBoard:
        reason = "The Workstream lives on another board."
    except CardCreationRefused as exc:  # paused (names the resume command) or archived
        reason = str(exc)
    except (StateUnknown, sqlite3.Error, OSError, ValueError):  # their text can name host paths
        reason = UNDELIVERED
    return None, reason
