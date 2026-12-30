"""What a checked handoff of a typed definition adds to its completion. No registered hook calls it yet."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from ..orchestrator.definition_submissions import retain_definition
from ..verification.definition import SUBMISSION_KEY, DefinitionRefused
from .agent_tools_common import named_in_completion


def definition_submission(args: Any, card_id: str, run_id: Optional[int]) -> dict[str, Any]:
    """The last step of the ``kanban_complete`` that ends the run ``run_id`` of the Define Card ``card_id``: keep exactly
    what that run drafted and have Hermes store its version with the run. Blocks when either cannot be done, and when the
    completion sets a result text: only without one does the board show for good that nobody edited the completion."""
    if isinstance(args, Mapping) and args.get("result") is not None:
        return {"action": "block", "message": "BLOCKED: a Define run hands off with summary, not result. Move the text of result "
                                              "to summary, leave result out and complete again."}
    try:
        return named_in_completion(args, SUBMISSION_KEY, lambda: retain_definition(card_id, run_id))
    except DefinitionRefused as exc:
        return {"action": "block", "message": f"BLOCKED: {exc}"}
