"""One revision Card per answer. Look for its key before checking whether a new Card is still due."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Optional

from ..foundation.private_text import for_reader
from .guards import restricted_scenario_names

from ..config.config import PLUGIN_ID, WORKER_PROFILE, plan_approval_lock, resolve_publish_policy
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, board_txn, check_card_creation, create_workstream_task, open_board,
    open_board_ro, query_workstream_cards, require_board_txn, resolve_kanban_db_path,
)
from ..foundation.vocabulary import SPEC_MODES
from ..ledger import Event
from ..verification.plan_review import (
    OwnerChoice, Plan, PlanRefused, PlanUnavailable, requested_changes, revision_section, revision_stamp,
)
from .common import facade, phase_model_kwargs
from .driver import subscribe_starting_session
from .start import start_card_plan


@dataclass(frozen=True)
class Brief:
    """What the Workstream was started with."""

    request: str
    title: str
    mode: str
    issue_number: Optional[int] = None
    escaped_from: Optional[str] = None


def original_brief(plan: Plan) -> Brief:
    from .. import ledger
    from ..ledger.plans import governing_plan

    origin = governing_plan(ledger.read(plan.target.workstream)).origin
    if not origin or not origin.data["request"] or origin.data["mode"] not in SPEC_MODES:
        raise PlanRefused("The Workstream's original request is missing, so the plan cannot go back to Define.")
    data = origin.data
    return Brief(data["request"], data["title"], data["mode"], data.get("issue_number"), data.get("escaped_from"))


def _create(conn: Any, plan: Plan, request: OwnerChoice, key: str, session: str) -> str:
    require_board_txn()
    target, brief = plan.target, original_brief(plan)
    repo = facade().get_repo(target.repository)
    slug = str(repo["slug"])
    stamp = revision_stamp(request.version, request.row_id)
    names = restricted_scenario_names(target.workstream)
    request = replace(request, why=for_reader(request.why, names))
    card = start_card_plan(repo, target.workstream, for_reader(brief.request, names), brief.mode,
                           short_title=f"[revise] {for_reader(brief.title, names)}",
                           go_direct=False, read_only=False, escaped_from=brief.escaped_from,
                           issue_number=brief.issue_number, unit=None, publish_policy=resolve_publish_policy(repo=repo),
                           revision=(stamp, revision_section(plan, request)))
    model = phase_model_kwargs("define", slug)
    with board_txn(conn):
        card_id = create_workstream_task(
            conn, title=card["title"], body=card["body"], assignee=WORKER_PROFILE, created_by=PLUGIN_ID,
            workspace_kind="worktree", workspace_path=str(repo["path"]), project_id="", workstream=target.workstream,
            idempotency_key=key, skills=["factonio:define"], model_override=model["model_override"],
            provider_override=model["provider_override"], reasoning_effort=model["reasoning_effort"], goal_mode=True,
            session_id=session or None, board=None, completion_contract=card["contract"])
        from .run_documents import restore_draft
        restore_draft(plan)
    return card_id


class RevisionAction:
    question: dict[str, Any] | None = None

    def __init__(self, request: Event, events: list[Event]):
        self.stream, self.key = request.stream, f"decision:{request.id}"
        self.decision = next(e for e in events if e.id == request.cause)
        terms = next(e for e in events if e.id == self.decision.cause) if self.decision.cause else self.decision
        self.session, self.facts = terms.data["session"], terms.data["facts"]
        self.phase = "Design" if request.data["kind"] == "design" else "Define"
        self.result: dict[str, Any] = {}
        # Two workers must not write one draft. Every other Card reads the kept plan and may go on.
        self.planners = {e.data["card_id"] for e in events if e.type in ("request.accepted", "plan.submitted")}
        self.planners |= {e.data["result"].get("card_id") for e in events if e.type == "action.settled" and e.data["outcome"] == "done"
                          and any(r.id == e.cause and (r.data["kind"] in ("plan", "amendment") or r.data.get("requests_plan")) for r in events)}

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

    def _define(self, repo: Any) -> str | None:
        from .run_documents import before_request

        plan = before_request(repo, self.stream, self.key)
        request = requested_changes(plan)
        if not request or request.row_id != self.decision.id:
            raise PlanRefused("The plan changed.")
        status, cards, _ = query_workstream_cards(resolve_kanban_db_path(None), workstream=self.stream)
        if status != "ok":
            return "wait"
        if card := next((c for c in cards if c["id"] in self.planners and c["status"] not in ("done", "archived", "blocked")), None):
            self.result = {"error": f"Define Card {card['id']} of this Workstream is still open."}
            return "wait"
        with open_board() as conn:
            check_card_creation(conn, self.stream)
            _create(conn, plan, request, self.key, self.session)
        return None

    def perform(self, step: str) -> str | None:
        from .design import spawn_design_locked
        from .plan_design import current_design
        from .run_documents import DraftChanged

        repo = self.facts["repository"]
        with plan_approval_lock():
            try:
                state = facade()._closure_snapshot(self.stream, None)[0]
                if not state["ok"]:
                    return "wait"
                if state["closed"]:
                    raise PlanRefused("The Workstream finished.")
                plan = facade().current_plan(repo, self.stream)
                if self.phase == "Design":
                    identity = current_design(self.stream, self.facts["slug"])
                    # The digest of the files pins every name. The names themselves are shown text.
                    if not identity or plan.version != self.facts["version"] or any(
                            self.facts.get(k) != v for k, v in identity.items() if k != "names"):
                        raise PlanRefused("The Design changed.")
                    feedback = for_reader(self.decision.data["note"], restricted_scenario_names(self.stream))
                    note = "\n".join(f"> {line}" for line in feedback.split("\n"))
                    made = spawn_design_locked(facade().get_repo(repo), self.stream, title=None,
                                               brief=f"Revise Design Card {self.facts['card_id']}. Owner feedback:\n{note}",
                                               provider=None, parents=[self.facts["card_id"]], session_id=self.session or None, board=None,
                                               idempotency_key=self.key, allow_closed=False)
                    return None if made.get("ok") else "wait"
                return self._define(facade().get_repo(repo))
            except PlanUnavailable:
                return "wait"
            except DraftChanged as exc:
                self.result = {"error": str(exc)}
                return "wait"
            except PlanRefused as exc:
                self.result = {"error": str(exc)}
                return "refused"

    def confirmed(self) -> None:
        if self.session:
            subscribe_starting_session(self.stream, self.session, self.result["card_id"])

    def told(self) -> str:
        if "error" in self.result:
            return f"No revision was started. {self.result['error']}"
        return f"The owner requested changes. {self.phase} Card {self.result['card_id']} started the revision."
