"""The owner's recorded choice on one exact reviewed plan (Domain Operations). The rules are
`verification.plan_review`'s; the caller rules are `verification.decision_host`'s. No lock is held while the owner reads:
the plan, the setting and the standing choice are read again under the locks a Build admission takes
(`plan_checkpoint`), and the row is appended only if they are still what the owner confirmed (`commit_choice`, the one
write of the CLI here and of Desktop in `desktop_gates`).
"""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, NamedTuple, Optional

from ..config.config import kanban_spawn_lock, plan_approval_lock
from ..foundation.vocabulary import PLAN_DECISION, StateUnknown
from ..trail import log_decision_once, new_decision_id, workstream_rows_on_conn
from ..verification.decision_host import (
    Caller, Terms, caller_verdict, intent_digest, intent_verdict, typed_prefix_verdict,
)
from ..verification.plan_review import (
    CHOICE_STATES, CLI, DESKTOP, REQUEST_CHANGES, SURFACE_ACTORS, Plan, PlanRefused, PlanUnavailable, Producer, Target,
    choice_terms, choice_verdict, decision_evidence, owner_choices, standing_choice,
)
from .common import facade
from .plan_feedback import require_feedback

STALE = "The plan, its setting or its owner choice changed since it was shown; nothing was recorded. Review it again."
UNRECORDED = "This attempt recorded nothing."
DESKTOP_UNCONFIRMED = "We couldn\u2019t confirm whether your choice was recorded. Check Plan status before trying again."


class Receipt(NamedTuple):
    """A recorded choice. ``plan`` is only the display read after it, ``None`` when that was not made or failed."""

    plan: Optional[Plan]
    decision_id: str


@contextlib.contextmanager
def before_recording() -> Iterator[None]:
    """Say of a refusal raised in here, before any write, that this attempt recorded nothing."""
    try:
        yield
    except PlanRefused as exc:
        raise type(exc)(f"{exc} {UNRECORDED}") from None


def refreshed_plan(target: Target) -> Optional[Plan]:
    """The plan now, for display after a commit, or ``None``: no failure of this read may take back the receipt."""
    try:
        return facade().current_plan(target.repository, target.workstream)
    except (Exception, KeyboardInterrupt):
        return None


def _unconfirmed(target: Target, surface: str) -> str:
    return DESKTOP_UNCONFIRMED if surface == DESKTOP else (
        "The choice could not be confirmed as recorded. Check `hermes factonio plan status "
        f"{target.repository} {target.workstream}` and the Decision Trail before choosing again.")


def _append_choice(plan: Plan, terms: Terms, repo_slug: str) -> str:
    """Append the choice unless another one landed after ``plan`` was read, checked in the append's transaction."""
    assert isinstance(plan.result, Producer)
    row_id, known = new_decision_id(), [choice.row_id for choice in plan.checkpoint.choices]

    def unchanged(conn: sqlite3.Connection) -> Optional[str]:
        rows = workstream_rows_on_conn(conn, plan.target.workstream, (PLAN_DECISION,))
        found = [choice.row_id for choice in owner_choices(rows, repo_slug, plan.target)]
        if found == [*known, row_id]:  # this append's own row, when its commit is retried
            return row_id
        if found != known:
            raise PlanRefused(STALE)
        return None

    row, _ = log_decision_once(
        PLAN_DECISION, existing=unchanged, row_id=row_id, actor=SURFACE_ACTORS[terms.audience], phase="define",
        workstream=plan.target.workstream, repo_slug=repo_slug, card_id=plan.result.card_id,
        why=f"Owner choice on the exact reviewed plan: {terms.choice}", result=CHOICE_STATES[terms.choice],
        evidence=decision_evidence(plan, terms))
    return str(row["id"])


def commit_choice(target: Target, choice: str, why: Optional[str], surface: str,
                  standing: Callable[[Plan], Optional[str]]) -> tuple[str, bool]:
    """``(decision id, whether it already stood)``: the locked write, called only after ``surface``'s own proof that the
    owner chose. ``standing(live)`` names the decision that already is this choice, refuses a ``live`` plan that is not
    the one confirmed, or returns ``None`` to append it. `PlanUnavailable` says that nothing was recorded, or, once
    the append began, that this is unknown."""
    recorded: Optional[tuple[str, bool]] = None
    appending = False
    try:
        with kanban_spawn_lock(Path(target.board)), plan_approval_lock():
            with before_recording():
                live = facade().current_plan(target.repository, target.workstream)
            if live.target != target:
                raise PlanRefused(STALE)
            found = standing(live)
            if found is not None:
                recorded = found, True
            elif not choice_verdict(live, choice, why).allowed:
                raise PlanRefused(STALE)
            else:
                slug = str(facade().get_repo(target.repository)["slug"])
                terms = choice_terms(live, choice, why, surface=surface)
                appending = True
                recorded = _append_choice(live, terms, slug), False
    except (StateUnknown, sqlite3.Error, OSError, ValueError):  # an unreadable registry is a ValueError
        if recorded is None:  # else only releasing a lock failed
            raise PlanUnavailable(_unconfirmed(target, surface) if appending else
                                  f"The plan's locks or settings could not be read. {UNRECORDED}") from None
    assert recorded is not None
    return recorded


def record_plan_choice(shown: Plan, choice: str, *, typed: str, caller: Caller,
                       support: Mapping[str, Mapping[str, Any]], why: Optional[str] = None) -> Receipt:
    """Record the owner's ``choice`` (a request for changes with its feedback ``why``) on the plan
    they were ``shown`` after they typed its confirmation. The receipt carries the plan read after it, except for a request:
    its delivery changes the plan next. `PlanRefused` with nothing written for a caller who is not the owner, a confirmation
    of other terms, or a plan, setting or choice that changed since. Repeating a choice that already
    stands returns it and writes nothing."""
    verdict = caller_verdict(caller, support)
    if not verdict.allowed:
        raise PlanRefused(f"{verdict.reason} Nothing was recorded.")
    if (choice == REQUEST_CHANGES) != (why is not None):
        raise PlanRefused("Only a request for changes carries feedback, and it must. Nothing was recorded.")
    if why is not None:
        require_feedback(shown.target.workstream, why)
    terms = choice_terms(shown, choice, why)
    verdict = typed_prefix_verdict(typed, terms)
    if not verdict.allowed:
        raise PlanRefused(verdict.reason)

    def standing(live: Plan) -> Optional[str]:
        if (shown.version, shown.checkpoint.period) != (live.version, live.checkpoint.period):
            raise PlanRefused(STALE)
        newest = standing_choice(live)
        if newest is not None and (newest.choice, newest.why) == (choice, why):
            return newest.row_id
        if not intent_verdict(intent_digest(terms), choice_terms(live, choice, why)).allowed:
            raise PlanRefused(STALE)
        return None

    decision_id, _ = commit_choice(shown.target, choice, why, CLI, standing)
    return Receipt(None if choice == REQUEST_CHANGES else refreshed_plan(shown.target), decision_id)
