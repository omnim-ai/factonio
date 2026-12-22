"""`hermes factonio retry-decision`: the owner records one Retry-limit decision on a Unit's done assessment Card, or
(``--approve-promise``) the one promise approval of a digest-stamped Define amendment Card."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config.config import in_worker_context
from ..foundation.vocabulary import RETRY_OUTCOMES
from .commands_common import emit_error_and_exit, emit_json

# What the recorded decision allows next, by its `retry_assessment.decision_effect`.
NEXT_STEP = {
    "one_build": "the one Build it allows, carrying the Fix Inventory",
    "directed_build": "the next Build, directed by this reason; no Specification amendment",
    "amendment": "the Define amendment Card stamped with it; no Build before it is done",
    "none": "a verification fix; no Build follows it",
}


def build_retry_decision_parser(p: Any) -> Any:
    p.add_argument("repo", help="Registered Repository (slug or owner/name).")
    p.add_argument("--workstream", required=True, help="The Workstream of the Unit.")
    p.add_argument("--unit", default=None, help="The Unit slug (omit for the Workstream's implicit Unit).")
    target = p.add_mutually_exclusive_group(required=True)
    target.add_argument("--assessment", metavar="CARD_ID",
                        help="The Unit's newest assessment Card, done with a valid outcome (with --choice).")
    target.add_argument("--approve-promise", metavar="CARD_ID",
                        help="Instead: approve the promise change of this one digest-stamped Define amendment Card.")
    p.add_argument("--choice", default=None, choices=RETRY_OUTCOMES, help="The owner's one decision (with --assessment).")
    p.add_argument("--why", required=True, help=(
        "The owner's reason (recorded on the Decision Trail). In a quick Workstream, different_approach and "
        "spec_conflict need no Specification amendment: this reason is the binding direction of the next Build."))
    p.add_argument("--confirm", action="store_true", help="Record the decision (without it nothing is recorded).")
    return p


def _record(args: Any) -> dict[str, Any]:
    from ..orchestrator.retry_limit import record_promise_approval, record_retry_decision

    if args.approve_promise is not None:
        if args.choice is not None:
            raise ValueError("--approve-promise takes no --choice; nothing was recorded")
        return record_promise_approval(args.repo, args.workstream, args.unit, args.approve_promise, args.why,
                                       actor="cli")
    if args.choice is None:
        raise ValueError("--assessment needs --choice; nothing was recorded")
    return record_retry_decision(args.repo, args.workstream, args.unit, args.assessment, args.choice, args.why,
                                 actor="cli")


def handle_retry_decision(args: Any, as_json: bool, plugin_dir: Path) -> None:
    if in_worker_context():
        emit_error_and_exit("`hermes factonio retry-decision` is owner-only: run it outside the factonio worker profile "
                            "and outside any Kanban worker run (HERMES_KANBAN_TASK).", as_json)
    if not args.confirm:
        emit_error_and_exit("retry-decision needs --confirm (the owner's explicit decision); nothing was recorded",
                            as_json)
    try:
        res = _record(args)
    except (PermissionError, ValueError) as exc:
        emit_error_and_exit(exc, as_json)
    if as_json:
        emit_json(res)
    elif "amendment_card_id" in res:
        print(f"Recorded promise approval {res['decision_id']} for amendment Card {res['amendment_card_id']}.")
    else:
        print(f"Recorded Retry-limit decision {res['decision_id']}: {res['choice']} on assessment "
              f"{res['assessment_card_id']}. Next: {NEXT_STEP[res['effect']]}.")
