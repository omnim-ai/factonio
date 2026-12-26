"""The owner's *reviewed* Retry-limit decision (Domain Operation, Desktop): its reason and its instructions are two texts,
bound to the exact terms they were given on (`verification.promise_wait.retry_terms`), read again inside the append.

`retry_limit` keeps the rules, the once-only key and the unpinned write of the CLI, the agent tool and older clients; a
decision written by either surface refuses the other.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..config.config import PLUGIN_ID, get_root_hermes_home_path
from ..foundation.host_bindings import retry_follow_up
from ..foundation.retry_decision import PROVENANCE, REVIEWED_SCHEMA, instruction_failure, owner_text_failure
from ..foundation.run_files import confined_document
from ..foundation.validators import safe_workstream_dirname
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS
from ..metrics.card_scope import read_retry_records
from ..trail import log_decision_once, new_decision_id, query_decisions_in_append_order
from ..verification.promise_wait import RetryFacts, TermsReplaced, retry_terms
from ..verification.retry_assessment import RETRY_LIMIT_DECISION, newest_assessment
from ..verification.review_correction import BASE_DECISIONS
from .guards import StoreUnreadable, linked_cards, resolved_mode
from .retry_limit import (
    RetryDecisionConflict, RetryStoreUnavailable, decision_inputs, not_yet_decided, owner_only, read_board,
    registered_repo, require_decidable, unit_retry_entry,
)

MOVED_TERMS = "what this choice rests on changed since it was reviewed; nothing was recorded. Refresh and review it again"


def _trail_rows(names: tuple[str, ...], workstream: Optional[str]) -> list[dict[str, Any]]:
    try:
        return query_decisions_in_append_order(names, workstream=workstream)
    except (sqlite3.Error, OSError, ValueError):
        raise RetryStoreUnavailable("trail.db is unreadable; the assessed round cannot be checked.") from None


def _spec_token(workstream: str) -> str:
    """The identity of the Workstream's current `spec.md` content, read as the served plan reads it: ``absent`` without
    one; `StoreUnreadable` when it cannot be read whole as text, so its content is never taken for unchanged."""
    home = get_root_hermes_home_path()
    text, token = confined_document(
        home, home / "plugin-data" / PLUGIN_ID / "runs" / safe_workstream_dirname(workstream) / "spec.md")
    if text is None and token != "absent":
        raise StoreUnreadable("the Workstream's spec.md cannot be read whole; nothing was recorded.")
    return token


def _retry_facts(repo: Mapping[str, Any], workstream: str, unit: Optional[str], tasks: list[dict[str, Any]],
                 runs: Mapping[str, Any], board: Optional[str]) -> RetryFacts:
    """Everything `retry_terms` binds, read from the authoritative stores; an unreadable one is `RetryStoreUnavailable`."""
    rounds, receipts = (_trail_rows(names, workstream) for names in (("spawn_verify",), MECHANICAL_VERIFY_DECISIONS))
    bases = _trail_rows(BASE_DECISIONS, None)
    records = read_retry_records()
    if records.reruns is None:
        raise RetryStoreUnavailable("trail.db is unreadable; the Retries this Unit used cannot be counted.")
    try:
        cards, spec = linked_cards(board, tasks), _spec_token(workstream)
    except StoreUnreadable as exc:
        raise RetryStoreUnavailable(str(exc)) from None
    limit, entry = unit_retry_entry(repo, unit, tasks, runs, records)
    return RetryFacts(repo, workstream, unit, cards, runs, rounds, receipts, bases,
                      resolved_mode(workstream, tasks, runs), (entry or {}).get("retries") or 0, limit, spec)


def _require_current(tasks: list[dict[str, Any]], unit: Optional[str], card_id: str) -> None:
    """`RetryDecisionConflict` when a newer assessment of ``unit`` replaced its assessment Card ``card_id``."""
    newest = newest_assessment(tasks, unit)
    if newest is not None and str(newest["id"]) != card_id \
            and newest_assessment([t for t in tasks if str(t["id"]) == card_id], unit) is not None:
        raise RetryDecisionConflict(f"assessment Card {card_id} was replaced by {newest['id']}; {MOVED_TERMS}")


def review_retry_terms(repo_spec: Any, workstream: str, unit: Optional[str], card_id: str, choice: str,
                       expected_run_id: int, *, board: Optional[str] = None) -> dict[str, Any]:
    """The pending `retry_terms` row of ``choice`` as the stores read now, without the owner's text: ``{repo_slug,
    evidence, effect}``, its ``evidence.terms_digest`` what a reviewed decision must confirm. Read-only. The checks are
    `validate_retry_decision`'s plus the exact assessed round; `RetryDecisionConflict` when it was replaced."""
    repo = registered_repo(repo_spec)
    tasks, runs = read_board(workstream, board)
    _require_current(tasks, unit, card_id)
    require_decidable(tasks, runs, unit, card_id, choice, expected_run_id)
    facts = _retry_facts(repo, workstream, unit, tasks, runs, board)
    try:
        terms = retry_terms(facts, newest_assessment(tasks, unit) or {}, choice)
    except TermsReplaced as exc:
        raise RetryDecisionConflict(f"{exc}; {MOVED_TERMS}") from None
    return {"repo_slug": str(repo["slug"]), "effect": terms["reviewed"]["effect"], "evidence": {
        "schema": REVIEWED_SCHEMA, "workstream": workstream, "unit": unit, "assessment_card_id": card_id, "choice": choice,
        "retries_used": facts.retries_used, "max_retries": facts.max_retries, "expected_run_id": expected_run_id,
        "terms_digest": terms["digest"], "provenance": PROVENANCE, "reviewed": terms["reviewed"]}}


def _reviewed_text(choice: Any, why: Any, instructions: Any) -> tuple[str, dict[str, str]]:
    """``(why, the instructions entry)`` after an outer trim; ``ValueError`` when either cannot be stored as reviewed or
    ``choice`` takes no instructions."""
    clean = why.strip() if isinstance(why, str) else why
    entry = {} if instructions is None else {
        "instructions": instructions.strip() if isinstance(instructions, str) else instructions}
    failure = owner_text_failure("why", clean) or instruction_failure(choice, entry)
    if failure is not None:
        raise ValueError(f"{failure}; nothing was recorded")
    return clean, entry


def record_reviewed_decision(repo_slug: str, workstream: str, unit: Optional[str], assessment_card_id: str, choice: str, *,
                             expected_run_id: int, terms_digest: str, why: str, instructions: Optional[str] = None,
                             board: Optional[str] = None) -> dict[str, Any]:
    """Record the owner's one decision with ``why`` as its whole reason and, for a choice that takes a direction, the
    separate ``instructions`` that alone direct the work. It is bound to the reviewed ``terms_digest``: every fact is
    read again under the Trail write lock, and any difference is `RetryDecisionConflict`. Owner-only; every refusal
    writes nothing."""
    owner_only()
    clean_unit, card_id, _ = decision_inputs(workstream, unit, assessment_card_id, choice, why)
    reason, entry = _reviewed_text(choice, why, instructions)

    def current() -> dict[str, Any]:
        return review_retry_terms(repo_slug, workstream, clean_unit, card_id, choice, expected_run_id, board=board)

    def unchanged() -> None:
        try:
            now = current()
        except (RetryDecisionConflict, RetryStoreUnavailable):
            raise
        except ValueError:
            raise RetryDecisionConflict(MOVED_TERMS) from None
        if now != pending:
            raise RetryDecisionConflict(MOVED_TERMS)

    enrolling = retry_follow_up().pin(registered_repo(repo_slug), workstream, clean_unit, choice, board=board)
    pending = current()
    if pending["evidence"]["terms_digest"] != terms_digest:
        raise RetryDecisionConflict(MOVED_TERMS)
    decision_id = new_decision_id()
    existing = enrolling(not_yet_decided(card_id, still_newest=unchanged), decision_id, pending["evidence"]["reviewed"])
    row, _ = log_decision_once(RETRY_LIMIT_DECISION, existing=existing, row_id=decision_id,
                               workstream=workstream, repo_slug=pending["repo_slug"], phase="build", card_id=card_id,
                               actor="human", why=reason, evidence={**pending["evidence"], **entry}, result="recorded")
    return {"ok": True, "decision_id": row["id"], "choice": choice, "assessment_card_id": card_id,
            "workstream": workstream, **({} if clean_unit is None else {"unit": clean_unit}), "effect": pending["effect"]}
