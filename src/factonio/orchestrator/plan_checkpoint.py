"""The plan checkpoint (Domain Operations): the admission every new Build passes under plan approval ``ask``, and the
read-only copy of the approved Specification its Card links. The rule is `verification.plan_review`'s.

An admission runs under the board's `kanban_spawn_lock`, then the shared `plan_approval_lock`, both held until the Card
exists. The owner's choices (`plan_choice`) take the same two and setting changes (`repos.plan_policy`) the second one
exclusively, so none of them, nor a new Define Card, can slip between the check and the Card.
"""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from ..arena.arena.manifests import runs_root
from ..config.config import live_plan_approval, plan_approval_lock, stored_plan_approval
from ..foundation.confined_fs import open_parent, read_confined
from ..foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path
from ..foundation.validators import safe_workstream_dirname
from ..harness.checked_directory import publish_new_file
from ..verification.plan_review import (
    ASK, AUTO, SPEC_NAME, PlanRefused, build_refusal, policy_command, review_command, standing_choice,
)
from .common import facade
from .run_documents import DOCUMENT_MAX_BYTES


class PlanApprovalRequired(ValueError):
    """A Build refused because its plan waits for the owner; nothing was created."""


@dataclass(frozen=True)
class ApprovedPlan:
    """The approval one new Build is bound to, with the exact Specification text the owner reviewed."""

    version: str
    decision_id: str
    spec: str

    @property
    def card_line(self) -> str:
        return f"- Approved plan: version `{self.version}`, owner decision `{self.decision_id}`\n"

    @property
    def evidence(self) -> dict[str, str]:
        return {"plan_version": self.version, "plan_decision_id": self.decision_id}


def admit_build(repo: Mapping[str, Any], workstream: str) -> Optional[ApprovedPlan]:
    """The approval a new Build of ``workstream`` is bound to, ``None`` when plan approval is ``auto``;
    `PlanApprovalRequired` while the plan waits. Read-only; call it under `kanban_spawn_lock` and `plan_approval_lock`,
    before the first side effect."""
    if live_plan_approval(str(repo["slug"])).policy == AUTO:
        return None
    try:
        plan = facade().current_plan(str(repo["repo"]), workstream)
        refusal: Optional[str] = build_refusal(plan)
    except PlanRefused as exc:
        refusal = str(exc)
    if refusal is not None:
        raise PlanApprovalRequired(
            f"No Build was created: plan approval is required for {repo['repo']}. {refusal} Review command: "
            f"`{review_command(str(repo['repo']), workstream)}`.")
    standing, spec = standing_choice(plan), plan.documents[0].text
    assert standing is not None and spec is not None
    return ApprovedPlan(standing.version, standing.row_id, spec)


def admit_replay(repo: Mapping[str, Any], workstream: str, board: Optional[str], card_id: str) -> None:
    """While plan approval is required, an ``idempotency_key`` may return only an existing Build Card of this
    Workstream."""
    if live_plan_approval(str(repo["slug"])).policy == AUTO:
        return
    _, cards, _ = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if not any(card["id"] == card_id and "factonio:build" in str(card.get("skills")) for card in cards):
        raise PlanApprovalRequired(f"The idempotency_key belongs to Card {card_id}, which is no Build of this "
                                   "Workstream. No Build was created.")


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
    fd, _ = open_parent(run_dir.parent, f"{run_dir.name}/plan")
    try:
        for name in ("plan", version):
            with contextlib.suppress(FileExistsError):
                os.mkdir(name, 0o700, dir_fd=fd)
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def approved_spec_path(workstream: str, approved: ApprovedPlan) -> Path:
    return runs_root() / safe_workstream_dirname(workstream) / "plan" / approved.version / SPEC_NAME


def pin_approved_spec(workstream: str, approved: ApprovedPlan) -> None:
    """Write the reviewed Specification bytes, read-only, to `approved_spec_path`: later edits of `spec.md` never reach
    a Build of this plan. An existing copy must hold exactly those bytes; `PlanApprovalRequired` otherwise."""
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
        raise PlanApprovalRequired("The approved Specification could not be stored for the Build. No Build was created.")
