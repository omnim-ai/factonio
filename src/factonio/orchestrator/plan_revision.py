"""One revision Card per answer. Look for its key before checking whether a new Card is still due."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Optional

from ..arena.arena import MANIFEST_NAME
from ..arena.arena.manifests import load_manifest, runs_root
from ..config.config import PLUGIN_ID, WORKER_PROFILE, plan_approval_lock, resolve_publish_policy
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, board_file, board_txn, check_card_creation, create_workstream_task, open_board,
    open_board_ro, query_workstream_cards, require_board_txn, resolve_kanban_db_path,
)
from ..foundation.validators import safe_workstream_dirname
from ..foundation.vocabulary import SPEC_MODES, StateUnknown
from ..ledger import Event
from ..trail import log_decision, read_workstream_rows
from ..verification.define_outputs import contract_carried
from ..verification.panel_parts.stamps import ARENA_TAG_RE, card_header_block
from ..verification.plan_review import (
    SYNTHESIS, OwnerChoice, Plan, PlanRefused, PlanUnavailable, Producer, revision_section, revision_stamp, standing_request,
)
from .common import facade, phase_model_kwargs
from .driver import subscribe_starting_session
from .start import define_request, start_card_plan


@dataclass(frozen=True)
class Brief:
    """What the Workstream was started with."""

    request: str
    title: str
    mode: str
    issue_number: Optional[int] = None
    escaped_from: Optional[str] = None
    generated: bool = False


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
    """The newest Define start, else the Arena that produced the plan."""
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
        raise PlanUnavailable("The Workstream's original request could not be read.") from None
    except (KeyError, TypeError):
        found = None
    if found is None:
        raise PlanRefused("The Workstream's original request is missing, so the plan cannot go back to Define.")
    return found


def _create(conn: Any, plan: Plan, request: OwnerChoice, key: str, session: str) -> str:
    require_board_txn()
    target, brief = plan.target, original_brief(plan)
    repo = facade().get_repo(target.repository)
    slug = str(repo["slug"])
    stamp = revision_stamp(request.version, request.row_id)
    card = start_card_plan(repo, target.workstream, brief.request, brief.mode, short_title=f"[revise] {brief.title}",
                           go_direct=False, read_only=False, escaped_from=brief.escaped_from,
                           issue_number=brief.issue_number, unit=None, publish_policy=resolve_publish_policy(repo=repo),
                           revision=(stamp, revision_section(plan, request)), generated=brief.generated)
    model = phase_model_kwargs("define", slug)
    with board_txn(conn):
        card_id = create_workstream_task(
            conn, title=card["title"][:120], body=card["body"], assignee=WORKER_PROFILE, created_by=PLUGIN_ID,
            workspace_kind="worktree", workspace_path=str(repo["path"]), project_id="", workstream=target.workstream,
            idempotency_key=key, skills=["factonio:define"], model_override=model["model_override"],
            provider_override=model["provider_override"], reasoning_effort=model["reasoning_effort"], goal_mode=True,
            session_id=session or None, board=None, completion_contract=card["contract"])
        log_decision("spawn_revision", workstream=target.workstream, repo_slug=slug, phase="define", card_id=card_id,
                     why="The owner requested changes to the plan", result="spawned",
                     evidence={"plan_decision_id": request.row_id, "plan_version": plan.version, "mode": brief.mode,
                               "board": board_file(conn)})
    return card_id


class RevisionAction:
    question: dict[str, Any] | None = None

    def __init__(self, request: Event, events: list[Event]):
        self.stream, self.key = request.stream, f"decision:{request.id}"
        self.decision = next(e for e in events if e.id == request.cause)
        asked = next(e for e in events if e.id == self.decision.cause)
        self.session, self.facts = asked.data["session"], asked.data["facts"]
        self.phase = "Design" if request.data["kind"] == "design" else "Define"
        self.result: dict[str, Any] = {}

    def look(self) -> str:
        with open_board_ro() as conn:
            row = conn.execute(f"SELECT id, {KANBAN_WORKSTREAM_COLUMN}, body, skills FROM tasks WHERE idempotency_key=?",
                               (self.key,)).fetchone()
        if row:
            marker = (revision_stamp(self.facts["version"], self.decision.id) if self.phase == "Define" else
                      f"Revise Design Card {self.facts['card_id']}. Owner feedback:")
            if row[1] != self.stream or marker not in (row[2] or "") or f"factonio:{self.phase.lower()}" not in (row[3] or ""):
                self.result = {"error": "Another Card holds the revision key."}
                return "wait"
            self.result = {"card_id": row[0]}
            return "done"
        return "start"

    def perform(self, step: str) -> str | None:
        from .design import spawn_design_locked
        from .plan_design import current_design

        repo = self.facts["repository"]
        with plan_approval_lock():
            try:
                state = facade()._closure_snapshot(self.stream, None, None)[0]
                if not state["ok"]:
                    return "wait"
                if state["closed"]:
                    raise PlanRefused("The Workstream finished.")
                plan = facade().current_plan(repo, self.stream)
                if self.phase == "Design":
                    identity = current_design(self.stream, self.facts["slug"])
                    if not identity or plan.version != self.facts["version"] or not identity.items() <= self.facts.items():
                        raise PlanRefused("The Design changed.")
                    note = "\n".join(f"> {line}" for line in self.decision.data["note"].split("\n"))
                    made = spawn_design_locked(facade().get_repo(repo), self.stream, title=None,
                                               brief=f"Revise Design Card {self.facts['card_id']}. Owner feedback:\n{note}",
                                               provider=None, parents=[self.facts["card_id"]], session_id=self.session or None, board=None,
                                               idempotency_key=self.key, allow_closed=False)
                    return None if made.get("ok") else "wait"
                request = standing_request(plan)
                if not request or request.row_id != self.decision.id:
                    raise PlanRefused("The plan or its approval setting changed.")
                status, cards, _ = query_workstream_cards(resolve_kanban_db_path(None), workstream=self.stream)
                if status != "ok":
                    return "wait"
                if card := next((c for c in cards if c["status"] not in ("done", "archived", "blocked")), None):
                    self.result = {"error": f"Card {card['id']} of this Workstream is still open."}
                    return "wait"
                with open_board() as conn:
                    check_card_creation(conn, self.stream)
                    _create(conn, plan, request, self.key, self.session)
            except PlanUnavailable:
                return "wait"
            except PlanRefused as exc:
                self.result = {"error": str(exc)}
                return "refused"
        return None

    def confirmed(self) -> None:
        if self.session:
            subscribe_starting_session(self.stream, self.session, self.result["card_id"])

    def told(self) -> str:
        if "error" in self.result:
            return f"No revision was started. {self.result['error']}"
        return f"The owner requested changes. {self.phase} Card {self.result['card_id']} started the revision."
