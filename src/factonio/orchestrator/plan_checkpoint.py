"""Design and Build admission under the board spawn lock and plan approval lock."""

from __future__ import annotations

import contextlib
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from ..arena.arena.manifests import runs_root
from ..config.config import contract_version_path, live_plan_approval, plan_approval_lock, stored_plan_approval
from ..foundation.host_bindings import AdmittedDesign
from ..foundation.store_kanban import board_txn, create_workstream_task, query_workstream_cards, resolve_kanban_db_path
from ..foundation.validators import safe_workstream_dirname
from ..verification.plan_review import (
    ASK, AUTO, DESIGNS_DIR, Plan, PlanNotFound, PlanRefused, PlanUnavailable, build_refusal, plan_line, policy_command,
    review_command, standing_choice,
)
from .common import facade


class PlanApprovalRequired(ValueError):
    """A Design or Build refused because its plan, or the plan's Design, waits; nothing was created."""


class PlanStateUnknown(PlanApprovalRequired):
    """That refusal when a store, setting or file the plan or its Design rests on could not be read."""


def admission_refusal(exc: PlanRefused) -> type[PlanApprovalRequired]:
    return PlanStateUnknown if isinstance(exc, PlanUnavailable) else PlanApprovalRequired


@dataclass(frozen=True)
class ApprovedPlan:
    version: str
    decision_id: str
    spec_digest: str
    design: Optional[Path] = None
    notes: tuple[str, ...] = ()

    @property
    def card_line(self) -> str:
        lines = ''.join(f"- Owner note: {note!r}\n" for note in self.notes if note)
        return plan_line(self.version, self.decision_id) + lines

    @property
    def evidence(self) -> dict[str, str]:
        return {"plan_version": self.version, "plan_decision_id": self.decision_id}


def approved_spec_path(workstream: str, approved: ApprovedPlan) -> Path:
    return contract_version_path(workstream, approved.spec_digest)


def recorded_plan(repo: Mapping[str, Any], workstream: str, work: str, board: Optional[str]) -> Plan:
    try:
        return facade().current_plan(str(repo["repo"]), workstream, board)
    except PlanNotFound:
        raise PlanApprovalRequired(f"No {work} was created. Start this Workstream in Factonio first.") from None
    except PlanRefused as exc:
        review = review_command(str(repo["repo"]), workstream)
        raise admission_refusal(exc)(f"No {work} was created. {exc} Review command: `{review}`.") from None


def approved_plan(repo: Mapping[str, Any], workstream: str, work: str, board: Optional[str]) -> Optional[tuple[Plan, ApprovedPlan]]:
    """Only a recorded direct start needs no Define submission."""
    plan = recorded_plan(repo, workstream, work, board)
    if plan.direct and plan.checkpoint.policy == AUTO:
        return None
    if refusal := build_refusal(plan):
        reason = f"plan approval is required for {repo['repo']}. " if plan.checkpoint.policy == ASK else ""
        raise PlanApprovalRequired(
            f"No {work} was created: {reason}{refusal} Review command: `{review_command(str(repo['repo']), workstream)}`.")
    standing, digest = standing_choice(plan), plan.documents[0].sha256
    assert plan.version and digest
    return plan, ApprovedPlan(plan.version, standing.row_id if standing else "", digest,
                              notes=(standing.why,) if standing else ())


def admit_design(repo: Mapping[str, Any], workstream: str, board: Optional[str]) -> Optional[AdmittedDesign]:
    admitted = approved_plan(repo, workstream, "Design", board)
    if admitted is None:
        return None
    approved = admitted[1]
    return AdmittedDesign(approved.version, approved_spec_path(workstream, approved), approved.card_line, approved.evidence,
                          runs_root() / safe_workstream_dirname(workstream) / DESIGNS_DIR / secrets.token_hex(6))


def admit_replay(repo: Mapping[str, Any], workstream: str, board: Optional[str], card_id: str,
                 work: str = "Build") -> None:
    if live_plan_approval(str(repo["slug"])).policy == AUTO:
        return
    _, cards, _ = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if not any(card["id"] == card_id and f"factonio:{work.lower()}" in str(card.get("skills")) for card in cards):
        raise PlanApprovalRequired(f"The idempotency_key belongs to Card {card_id}, which is no {work} of this "
                                   f"Workstream. No {work} was created.")


def create_admitted_task(conn: Any, replay: Optional[str], work: str, **card: Any) -> str:
    """Commit only the replay Card when the guards were skipped for one."""
    with board_txn(conn):
        task_id = create_workstream_task(conn, **card)
        if replay not in (None, task_id):
            raise PlanApprovalRequired(f"Card {replay} was archived meanwhile; no {work} was created. Request it again.")
    return task_id


def refuse_direct_start(repo: Mapping[str, Any], workstream: str) -> None:
    if live_plan_approval(str(repo["slug"])).policy == AUTO:
        return
    name = str(repo["repo"])
    raise PlanApprovalRequired(
        f"Nothing was started: plan approval is required for {name}, so a quick or skip-Define start is refused. Start "
        f"a normal Define instead (mode feature, bug, refactor or perf, without skip_define); when it completes, the "
        f"owner reviews the plan with `{review_command(name, workstream)}`. The setting: `{policy_command(name)}`.")


@contextlib.contextmanager
def direct_start_gate(repo: Mapping[str, Any], workstream: str, go_direct: bool) -> Iterator[None]:
    if not go_direct:
        yield
        return
    with plan_approval_lock():
        refuse_direct_start(repo, workstream)
        yield


def define_start_fields(repo: Mapping[str, Any], workstream: str, *, plan_follows: bool) -> dict[str, str]:
    policy = stored_plan_approval(repo).policy if plan_follows else AUTO
    if policy == AUTO:
        return {}
    name = str(repo["repo"])
    command = policy_command(name) + " --set ask" if policy != ASK else review_command(name, workstream)
    return {"plan_approval": policy, "plan_review_command": command}
