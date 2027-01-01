"""Read a single Workstream snapshot and open only the documents that it names."""

from __future__ import annotations

from .. import ledger
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import StateUnknown
from ..projections.plan_source import observe_plan
from ..repos.plan_policy import registered_repository
from ..verification.plan_review import Plan, PlanNotFound, PlanUnavailable
from .common import facade


def current_plan(repo_spec: str, workstream: str, board: str | None = None) -> Plan:
    from .run_documents import board_id
    plan = recorded_plan(repo_spec, workstream)
    try:
        selected = board_id(board)
    except (StateUnknown, OSError, ValueError, KeyError, TypeError):
        raise PlanUnavailable("The selected board could not be determined.") from None
    if plan.target.board != selected:
        raise PlanNotFound("That Repository has no such Workstream on this board.")
    return plan


def recorded_plan(repo_spec: str, workstream: str) -> Plan:
    """Read-only status follows the recorded Workstream, not the caller's selected board."""
    repo = registered_repository(repo_spec, facade().get_repo)
    try:
        validate_workstream_slug(workstream)
    except ValueError:
        raise PlanNotFound("That Repository has no such Workstream.") from None
    try:
        return observe_plan(repo, workstream, ledger.read(workstream))
    except (StateUnknown, OSError, ValueError, KeyError, TypeError):
        raise PlanUnavailable("The ledger or the recorded plan could not be read; the plan's state is unknown.") from None
