"""Owner plan decisions confirmed in Desktop."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from ..config.config import in_worker_context
from ..verification.decision_host import Caller, confirmed_desktop
from ..verification.plan_pins import pinned_choice, plan_pins
from ..verification.plan_review import DESKTOP, REQUEST_CHANGES, Plan, PlanRefused
from .plan_choice import STALE, before_recording, commit_choice
from .plan_review import plan_target
from .plan_revision import UNDELIVERED, deliver_recorded, original_brief


def desktop_owner() -> Caller:
    """Check the host before the request body is read, and again for direct calls."""
    caller = Caller(surface="desktop", worker=in_worker_context(), automation=(), interactive=True)
    if not confirmed_desktop(caller):
        raise PermissionError("Only the owner can make a Desktop decision.")
    return caller


def record_desktop_choice(repo_slug: str, workstream: str, pins: Mapping[str, Any], why: Optional[str]) -> dict[str, Any]:
    """Record the choice ``pins`` name with its feedback ``why``, then deliver a request for changes.
    ``PermissionError`` in a worker; `PlanRefused` with nothing written when the plan is not the one reviewed. The same
    confirmation again returns the original decision and finishes a delivery that is still due."""
    desktop_owner()
    choice = str(pins["choice"])

    def standing(live: Plan) -> Optional[str]:
        prior = pinned_choice(live, pins, why)
        if prior is None and plan_pins(live, choice) != dict(pins):
            raise PlanRefused(STALE)
        if prior is None and why is not None:
            with before_recording():
                original_brief(live)  # a request that could never be delivered is refused before it is recorded
        return prior

    with before_recording():
        target = plan_target(repo_slug, workstream)
    decision_id, replayed = commit_choice(target, choice, why, DESKTOP, standing)
    out = {"decision_id": decision_id, "workstream": workstream, "replayed": replayed}
    if choice != REQUEST_CHANGES:
        return out
    try:
        card_id, reason = deliver_recorded(target, str(pins["version"]), decision_id)
    except Exception:  # even a host programming error may not take back the recorded decision
        card_id, reason = None, UNDELIVERED
    return {**out, "revision_card_id": card_id, "pending_reason": reason}
