"""The owner's recorded choice on one exact reviewed plan (Domain Operations). The rules are
`verification.plan_review`'s; the caller rules are `verification.decision_host`'s. No lock is held while the owner reads:
the plan, the setting and the standing choice are read again under the locks a Build admission takes
(`plan_checkpoint`), and the row is appended only if they are still what the owner confirmed.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import kanban_spawn_lock, plan_approval_lock
from ..foundation.vocabulary import PLAN_DECISION, StateUnknown
from ..trail import log_decision_once, new_decision_id, workstream_rows_on_conn
from ..verification.decision_host import (
    Caller, Terms, caller_verdict, intent_digest, intent_verdict, typed_prefix_verdict,
)
from ..verification.plan_review import (
    CHOICE_STATES, DECISION_SCHEMA, Plan, PlanRefused, Producer, choice_terms, choice_verdict, owner_choices,
    standing_choice,
)
from .common import facade

_STALE = "The plan, its setting or its owner choice changed since it was shown; nothing was recorded. Review it again."


def _evidence(plan: Plan, terms: Terms, producer: Producer) -> dict[str, Any]:
    return {"schema": DECISION_SCHEMA, "choice": terms.choice, "version": plan.version,
            "period": plan.checkpoint.period, "generation": terms.generation, "run_id": producer.run_id,
            "documents": {d.name: d.sha256 for d in plan.documents}, "inputs": dict(terms.inputs),
            "terms_digest": terms.terms_digest, "intent": intent_digest(terms), "surface": terms.audience}


def _append_choice(plan: Plan, terms: Terms, repo_slug: str) -> str:
    """Append the choice unless another one landed after ``plan`` was read, checked in the append's transaction."""
    assert isinstance(plan.result, Producer)
    row_id, known = new_decision_id(), [choice.row_id for choice in plan.checkpoint.choices]

    def unchanged(conn: sqlite3.Connection) -> Optional[str]:
        rows = workstream_rows_on_conn(conn, plan.target.workstream, (PLAN_DECISION,))
        found = [choice.row_id for choice in owner_choices(rows, repo_slug)]
        if found == [*known, row_id]:  # this append's own row, when its commit is retried
            return row_id
        if found != known:
            raise PlanRefused(_STALE)
        return None

    row, _ = log_decision_once(
        PLAN_DECISION, existing=unchanged, row_id=row_id, actor="cli", phase="define",
        workstream=plan.target.workstream, repo_slug=repo_slug, card_id=plan.result.card_id,
        why=f"Owner choice on the exact reviewed plan: {terms.choice}", result=CHOICE_STATES[terms.choice],
        evidence=_evidence(plan, terms, plan.result))
    return str(row["id"])


def _same_plan(shown: Plan, live: Plan) -> bool:
    return (shown.version, shown.checkpoint.period) == (live.version, live.checkpoint.period)


def record_plan_choice(shown: Plan, choice: str, *, typed: str, caller: Caller,
                       support: Mapping[str, Mapping[str, Any]]) -> tuple[Plan, str]:
    """Record the owner's ``choice`` on the plan they were ``shown`` after they typed its confirmation:
    ``(the plan now, decision id)``. `PlanRefused` with nothing written for a caller who is not the owner, a
    confirmation of other terms, or a plan, setting or choice that changed since. Repeating a choice that already
    stands returns it and writes nothing."""
    verdict = caller_verdict(caller, support)
    if not verdict.allowed:
        raise PlanRefused(f"{verdict.reason} Nothing was recorded.")
    terms = choice_terms(shown, choice)
    verdict = typed_prefix_verdict(typed, terms)
    if not verdict.allowed:
        raise PlanRefused(verdict.reason)
    target = shown.target
    try:
        with kanban_spawn_lock(Path(target.board)), plan_approval_lock():
            live = facade().current_plan(target.repository, target.workstream)
            if not _same_plan(shown, live):
                raise PlanRefused(_STALE)
            standing = standing_choice(live)
            if standing is not None and standing.choice == choice:
                return live, standing.row_id
            if not choice_verdict(live, choice).allowed or \
                    not intent_verdict(intent_digest(terms), choice_terms(live, choice)).allowed:
                raise PlanRefused(_STALE)
            decision_id = _append_choice(live, terms, str(facade().get_repo(target.repository)["slug"]))
            return facade().current_plan(target.repository, target.workstream), decision_id
    except (StateUnknown, sqlite3.Error, OSError, ValueError):  # an unreadable registry is a ValueError
        raise PlanRefused("The choice could not be confirmed as recorded. Check `hermes factonio plan status "
                          f"{target.repository} {target.workstream}` and the Decision Trail before choosing "
                          "again.") from None
