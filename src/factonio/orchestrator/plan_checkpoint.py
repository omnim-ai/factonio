"""The plan checkpoint (Domain Operations): the admission every new Design and Build passes under plan approval ``ask``,
and the read-only copy of the approved Specification its Card links. The rule is `verification.plan_review`'s.

An admission runs under the board's `kanban_spawn_lock`, then the shared `plan_approval_lock`, both held until the Card
exists. Setting changes take the second lock exclusively. A Card binds the version read at admission.
"""

from __future__ import annotations

import contextlib
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from ..arena.arena.manifests import runs_root
from ..config.config import live_plan_approval, plan_approval_lock, stored_plan_approval
from ..foundation.confined_fs import open_parent, read_confined
from ..foundation.host_bindings import AdmittedDesign
from ..foundation.store_kanban import board_txn, create_workstream_task, query_workstream_cards, resolve_kanban_db_path
from ..foundation.validators import safe_workstream_dirname
from ..harness.checked_directory import publish_new_file
from ..verification.plan_review import (
    ASK, AUTO, DESIGNS_DIR, SPEC_NAME, Plan, PlanRefused, PlanUnavailable, build_refusal, plan_line, policy_command,
    review_command, standing_choice,
)
from .common import facade
from .run_documents import DOCUMENT_MAX_BYTES


class PlanApprovalRequired(ValueError):
    """A Design or Build refused because its plan, or the plan's Design, waits; nothing was created."""


class PlanStateUnknown(PlanApprovalRequired):
    """That refusal when a store, setting or file the plan or its Design rests on could not be read."""


def admission_refusal(exc: PlanRefused) -> type[PlanApprovalRequired]:
    """The admission's refusal for ``exc``, which keeps an unreadable state apart from a plan that waits."""
    return PlanStateUnknown if isinstance(exc, PlanUnavailable) else PlanApprovalRequired


@dataclass(frozen=True)
class ApprovedPlan:
    """The approval new work is bound to, with the exact Specification text the owner reviewed and the plan's Design
    directory (a Build only; ``None`` when no Design is due)."""

    version: str
    decision_id: str
    spec: str
    design: Optional[Path] = None
    notes: tuple[str, ...] = ()

    @property
    def card_line(self) -> str:
        lines = ''.join(f"- Owner note: {note!r}\n" for note in self.notes if note)
        return plan_line(self.version, self.decision_id) + lines

    @property
    def evidence(self) -> dict[str, str]:
        return {"plan_version": self.version, "plan_decision_id": self.decision_id}


def approved_plan(repo: Mapping[str, Any], workstream: str, work: str) -> Optional[tuple[Plan, ApprovedPlan]]:
    """The current plan new ``work`` is bound to; auto approval needs no owner answer and may have no plan;
    `PlanApprovalRequired` while the plan waits. Read-only; call it under `kanban_spawn_lock` and `plan_approval_lock`,
    before the first side effect."""
    if live_plan_approval(str(repo["slug"])).policy == AUTO:
        from ..verification.plan_review import PlanNotFound
        try:
            plan = facade().current_plan(str(repo["repo"]), workstream)
        except PlanNotFound:
            return None
        except PlanUnavailable as exc:
            raise PlanStateUnknown(str(exc)) from exc
        if plan.version is None:
            return None
        return plan, ApprovedPlan(plan.version, "", plan.documents[0].text or "")
    refused: type[PlanApprovalRequired] = PlanApprovalRequired
    try:
        plan = facade().current_plan(str(repo["repo"]), workstream)
        refusal: Optional[str] = build_refusal(plan)
    except PlanRefused as exc:
        refusal, refused = str(exc), admission_refusal(exc)
    if refusal is not None:
        raise refused(
            f"No {work} was created: plan approval is required for {repo['repo']}. {refusal} Review command: "
            f"`{review_command(str(repo['repo']), workstream)}`.")
    standing, spec = standing_choice(plan), plan.documents[0].text
    assert standing is not None and spec is not None
    return plan, ApprovedPlan(standing.version, standing.row_id, spec, notes=(standing.why,))


def admit_design(repo: Mapping[str, Any], workstream: str) -> Optional[AdmittedDesign]:
    """Pin the current Specification for Design. Each admission names a new directory, so no other Card writes there."""
    admitted = approved_plan(repo, workstream, "Design")
    if admitted is None:
        return None
    approved = admitted[1]
    pin_approved_spec(workstream, approved, "Design")
    return AdmittedDesign(approved.version, approved_spec_path(workstream, approved), approved.card_line, approved.evidence,
                          runs_root() / safe_workstream_dirname(workstream) / DESIGNS_DIR / secrets.token_hex(6))


def admit_replay(repo: Mapping[str, Any], workstream: str, board: Optional[str], card_id: str,
                 work: str = "Build") -> None:
    """While plan approval is required, an ``idempotency_key`` may return only an existing Card of the same ``work``
    (Design or Build) of this Workstream."""
    if live_plan_approval(str(repo["slug"])).policy == AUTO:
        return
    _, cards, _ = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if not any(card["id"] == card_id and f"factonio:{work.lower()}" in str(card.get("skills")) for card in cards):
        raise PlanApprovalRequired(f"The idempotency_key belongs to Card {card_id}, which is no {work} of this "
                                   f"Workstream. No {work} was created.")


def create_admitted_task(conn: Any, replay: Optional[str], work: str, **card: Any) -> str:
    """`create_workstream_task` that commits only the ``replay`` Card when the guards were skipped for one: a Card
    archived since then would otherwise be replaced by new, unguarded ``work``."""
    with board_txn(conn):
        task_id = create_workstream_task(conn, **card)
        if replay not in (None, task_id):
            raise PlanApprovalRequired(f"Card {replay} was archived meanwhile; no {work} was created. Request it again.")
    return task_id


def refuse_direct_start(repo: Mapping[str, Any], workstream: str) -> None:
    """`PlanApprovalRequired` when a start without Define would build a plan the owner must first approve."""
    if live_plan_approval(str(repo["slug"])).policy == AUTO:
        return
    name = str(repo["repo"])
    raise PlanApprovalRequired(
        f"Nothing was started: plan approval is required for {name}, so a quick or skip-Define start is refused. Start "
        f"a normal Define instead (mode feature, bug, refactor or perf, without skip_define); when it completes, the "
        f"owner reviews the plan with `{review_command(name, workstream)}`. The setting: `{policy_command(name)}`.")


@contextlib.contextmanager
def direct_start_gate(repo: Mapping[str, Any], workstream: str, go_direct: bool) -> Iterator[None]:
    """`refuse_direct_start` repeated under `plan_approval_lock`, held until the direct Build Card exists."""
    if not go_direct:
        yield
        return
    with plan_approval_lock():
        refuse_direct_start(repo, workstream)
        yield


def define_start_fields(repo: Mapping[str, Any], workstream: str, *, plan_follows: bool) -> dict[str, str]:
    """What a Define start tells the driving session while plan approval is required: the setting and the owner's
    review command. ``{}`` under ``auto`` and for a start that delivers no plan."""
    policy = stored_plan_approval(repo).policy if plan_follows else AUTO
    if policy == AUTO:
        return {}
    name = str(repo["repo"])
    command = policy_command(name) + " --set ask" if policy != ASK else review_command(name, workstream)
    return {"plan_approval": policy, "plan_review_command": command}


# --- the approved Specification copy ---------------------------------------------------------------------------------


def _open_plan_dir(run_dir: Path, version: str) -> int:
    """A descriptor of ``run_dir``'s ``plan/<version>`` directory, created when missing and never through a symlink."""
    plan = f"{run_dir.name}/plan"
    for rel in (plan, f"{plan}/{version}"):
        parent, name = open_parent(run_dir.parent, rel)
        try:
            with contextlib.suppress(FileExistsError):
                os.mkdir(name, 0o700, dir_fd=parent)
        finally:
            os.close(parent)
    return open_parent(run_dir.parent, f"{plan}/{version}/{SPEC_NAME}")[0]


def approved_spec_path(workstream: str, approved: ApprovedPlan) -> Path:
    return runs_root() / safe_workstream_dirname(workstream) / "plan" / approved.version / SPEC_NAME


def pin_approved_spec(workstream: str, approved: ApprovedPlan, work: str = "Build") -> None:
    """Write the reviewed Specification bytes, read-only, to `approved_spec_path`: later edits of `spec.md` never reach
    the ``work`` of this plan. An existing copy must hold exactly those bytes; `PlanApprovalRequired` otherwise."""
    run_dir = runs_root() / safe_workstream_dirname(workstream)
    data = approved.spec.encode("utf-8")
    try:
        fd = _open_plan_dir(run_dir, approved.version)
        try:
            with contextlib.suppress(FileExistsError):
                publish_new_file(fd, SPEC_NAME, data, partial=f".{SPEC_NAME}.{os.getpid()}.partial", mode=0o400,
                                 exact_mode=True)
        finally:
            os.close(fd)
        stored = read_confined(run_dir.parent, f"{run_dir.name}/plan/{approved.version}/{SPEC_NAME}",
                               DOCUMENT_MAX_BYTES + 1)
    except OSError:
        stored = None
    if stored != data:
        raise PlanApprovalRequired(f"The approved Specification could not be stored for the {work}. No {work} was created.")
