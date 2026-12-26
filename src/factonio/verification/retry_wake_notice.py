"""Waking the session that drives a Retry-limit assessment (Pure Core, zero I/O): which one keyed session the
owner's recorded decision may wake (`wake_session_key`) and the continuation request it is sent (`wake_notice`),
read by the Thin Shell `orchestrator.retry_wake`.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

# What the woken session resumes under each choice: only the recorded action, never a second policy.
RESUME: dict[str, str] = {
    "complete_fix": "request the one Build this decision allows (`factonio_spawn_build`) once, unless it already exists",
    "different_approach": "arrange the amendment Card stamped `- Amendment for decision:` with it; no Build before that "
                          "Card is done",
    "spec_conflict": "arrange the Define amendment Card stamped `- Amendment for decision:` with it; no Build before "
                     "that Card is done",
    "verification_problem": "fix verification; no Build follows this decision",
}
# A `different_approach` / `spec_conflict` whose `retry_assessment.decision_effect` is ``directed_build``.
RESUME_DIRECTED = ("request the next Build this decision directs (`factonio_spawn_build`) once, unless it already "
                   "exists; it carries the owner's direction and needs no amendment")


def wake_session_key(session_id: Any, subs: Sequence[Any], profile: Optional[str]) -> Optional[str]:
    """The one keyed Desktop / TUI session that drives an assessment Card, else ``None``: the Card's stamped creator
    ``session_id`` with exactly one TUI subscription on the Card, for that session, in ``profile`` and on no thread.
    A messaging chat id is no session key, and any other or ambiguous subscriber wakes nobody."""
    key = session_id.strip() if isinstance(session_id, str) else ""
    tui = [s for s in subs if isinstance(s, Mapping) and s.get("platform") == "tui"]
    if not key or len(tui) != 1 or not profile:
        return None
    sub = tui[0]
    return key if sub.get("chat_id") == key and sub.get("notifier_profile") == profile and not sub.get("thread_id") \
        else None


def wake_notice(row: Mapping[str, Any]) -> str:
    """The continuation request of a recorded decision ``row`` (`record_retry_decision`'s result): safe identity, the
    decision id, choice and effect only, never worker prose or client routing."""
    resume = RESUME_DIRECTED if row.get("effect") == "directed_build" else RESUME[row["choice"]]
    unit = f", Unit `{row['unit']}`" if row.get("unit") else ""
    return (f"[Factonio] The owner recorded Retry-limit decision `{row['decision_id']}` ({row['choice']}) on assessment "
            f"Card `{row['assessment_card_id']}` of Workstream `{row['workstream']}`{unit}. Check that decision and the "
            f"work already started, respect pause and every other gate, then resume only the recorded action: "
            f"{resume}.")
