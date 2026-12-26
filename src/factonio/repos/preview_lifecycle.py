"""When a publish preview's review is over for good (#473): its exact revision was published, a later verified delivery
of its Unit replaced it, or its Workstream was archived or marked Done.

Publication, Archive and Done are found in their own records. A pass is not that durable: a later round, rerun or failing
receipt takes it back. So `settle` records the round that replaced a review (``preview_replacement``) before it retires
anything, and Verify and a rerun settle before they are admitted. Past rounds are never judged again: only the ones that
decide now are. Each attempt records the Build run it reviews and the newest decision before it (`preview.Candidate`), so
whatever was missed or failed is found by the next read, Verify or dispatch tick, also after a restart, and never reaches
an attempt started later. `preview_host.retire_preview` makes the end permanent and owes one cleanup. A failure here never
reaches the decision that ended the review, and evidence that cannot be read ends nothing.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from contextlib import closing
from typing import Any, Mapping, Optional

from ..config.config import get_repo
from ..config.preview_store import PreviewStoreUnavailable
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, load_runs_by_task, open_board_ro
from ..foundation.validators import full_sha_or_none
from ..foundation.vocabulary import PREVIEW_REPLACEMENT_DECISION, WORKER_PROFILE, StateUnknown, workstream_archived
from ..trail import log_decision_idempotent, published_changes_from_trail, query_decisions_in_append_order
from ..trail.store import query_trail_ro, resolve_db_path, trail_db_exists
from ..verification import preview
from ..verification.preview import Candidate, Review, UnitRef
from ..verification.rounds import SubjectClaim
from .build_records import run_handoffs
from .preview_host import recover_previews, retire_preview
from .preview_run import STORE
from .publish_verify import local_verify_outcome, verify_state_outcome
from .round_scope import read_landing_round
from .specialist_gate import SpecialistStoreUnavailableError, recorded_subject

logger = logging.getLogger("factonio.preview_lifecycle")

Row = Mapping[str, Any]
ROUND = "spawn_verify"
CLOSED: Mapping[str, str] = {"close_workstream": "done", "archive_workstream": "archived"}  # with the result that closes
UNCERTAIN = (StateUnknown, SpecialistStoreUnavailableError, PreviewStoreUnavailable, sqlite3.Error, OSError, ValueError)


# --- evidence ----------------------------------------------------------------------------------------------------


def delivery_run(build: str, head_sha: str) -> Optional[int]:
    """The newest run of the Build Card ``build`` that handed off ``head_sha``: its place among all deliveries."""
    with open_board_ro() as conn:
        runs = load_runs_by_task(conn, [build]).get(build, [])
    found = [r["id"] for r, handoff in zip(runs, run_handoffs(runs), strict=True)
             if full_sha_or_none(handoff.get("head_sha")) == head_sha]
    return max(found, default=None)


def _decisions(entry: Row, workstream: str, unit: str) -> list[dict[str, Any]]:
    """What was recorded, in append order, that can end a review of ``unit``: its Verify rounds, the ones known to have
    replaced a review, and the Done and Archive decisions of its Workstream."""
    repos = {str(entry["slug"]), str(entry["repo"])}
    return [r for r in query_decisions_in_append_order((ROUND, PREVIEW_REPLACEMENT_DECISION, *CLOSED), workstream=workstream)
            if r["decision"] in CLOSED or (r["repo_slug"] in repos and r["evidence"].get("unit") == unit)]


def _entry(ref: UnitRef) -> dict[str, Any]:
    entry = get_repo(ref.repo)
    if entry is None:
        raise ValueError("the preview's Repository is not registered")
    return entry


def last_decision(ref: UnitRef) -> Optional[str]:
    """The newest decision of `_decisions`: a review starting now is ended by none up to it."""
    return next((str(r["id"]) for r in reversed(_decisions(_entry(ref), ref.workstream, ref.unit))), None)


def _archived(workstream: str) -> bool:
    with open_board_ro() as conn:
        rows = conn.execute(f"SELECT id, assignee, status, {KANBAN_WORKSTREAM_COLUMN} AS workstream FROM tasks "
                            f"WHERE {KANBAN_WORKSTREAM_COLUMN} = ?", (workstream,)).fetchall()
    return workstream_archived(workstream, [dict(r) for r in rows])


def _published(repo: str, workstream: str, candidate: Candidate) -> bool:
    path = resolve_db_path(None)
    if not trail_db_exists(path):
        return False
    with closing(query_trail_ro(path)) as conn:
        changes = published_changes_from_trail([workstream], conn=conn)[workstream]
    return any(c["repo"].lower() == repo.lower() and _same_target(candidate, c["branch"], c["base_branch"], c["head_sha"])
               for c in changes)


def _same_target(candidate: Candidate, branch: str, base: Optional[str], head_sha: str) -> bool:
    return (candidate.branch, candidate.base, candidate.head_sha) == (branch, base, head_sha)


# --- replacement -------------------------------------------------------------------------------------------------


def _head(row: Row) -> Optional[str]:
    return full_sha_or_none(row["evidence"].get("head_sha"))


def _newest(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The newest round of each Unit on each branch or Change: the only ones whose verdict still counts."""
    found = {(r["repo_slug"], r["evidence"].get("unit"), r["evidence"].get("pr_number") or r["evidence"].get("branch")): r
             for r in rows if r["decision"] == ROUND}
    return list(found.values())


def _passed(entry: Row, row: Row) -> bool:
    """Whether the round ``row`` decides for its Unit now and passed by the rules publishing and landing use, its required
    specialists included."""
    repo, ev, workstream = str(entry["repo"]), row["evidence"], str(row["workstream"])
    number, branch, head = ev.get("pr_number"), str(ev.get("branch")), _head(row)
    target: dict[str, Any] = {"branch": branch} if number is None else {"pr_number": number}
    claim = SubjectClaim(workstream=workstream, unit=ev["unit"])
    found = read_landing_round(repo, target, claim)
    if not found.readable:
        raise StateUnknown("the Verify rounds cannot be read", workstream)
    if found.row is None or found.row["id"] != row["id"]:
        return False
    outcome = local_verify_outcome(repo, branch, str(head), ev.get("base_branch"), workstream, claim) if number is None \
        else verify_state_outcome(repo, number, head_sha=head, found=found, pinned=True)
    if outcome.refusal is not None:
        return False
    decided, _, reviewers = recorded_subject(entry, target, claim)
    return decided["id"] == row["id"] and all(r["state"] == "pass" for r in reviewers if r["role"] == "required")


def _run(row: Row) -> Optional[int]:
    return delivery_run(str(row["card_id"] or ""), str(_head(row)))


def _keep(entry: Row, row: Row) -> None:
    """Record that the round ``row`` passed, before anything can take that back or a retirement can fail."""
    log_decision_idempotent(
        PREVIEW_REPLACEMENT_DECISION, workstream=str(row["workstream"]), repo_slug=str(entry["slug"]), phase="gate",
        actor="factonio", result="recorded", why="A verified delivery replaced the earlier publish previews of its Unit",
        evidence={"unit": row["evidence"]["unit"], "round_id": row["id"], "head_sha": _head(row), "run": _run(row)},
        idempotency_key=f"{PREVIEW_REPLACEMENT_DECISION}:{row['id']}")


def _replaced(entry: Row, candidate: Candidate, rows: list[dict[str, Any]], seen: int, *, keep: bool) -> bool:
    """Whether a later delivery passed: as kept, else as its round stands now, which ``keep`` then records."""
    kept = {r["evidence"]["round_id"]: r["evidence"]["run"] for r in rows if r["decision"] == PREVIEW_REPLACEMENT_DECISION}
    judged = [r["id"] for r in _newest(rows)]
    own = max((i for i, r in enumerate(rows[:seen]) if r["decision"] == ROUND and _head(r) == candidate.head_sha), default=-1)
    for i, row in enumerate(rows):
        head = _head(row)
        if head is None or row["id"] not in (*kept, *judged):
            continue
        run = kept[row["id"]] if row["id"] in kept else _run(row)
        if preview.replaced_by(candidate, head_sha=head, run=run, recorded_after=i > own) \
                and (row["id"] in kept or _passed(entry, row)):
            if keep and row["id"] not in kept:
                _keep(entry, row)
            return True
    return False


def _keep_passes(workstream: str) -> None:
    """Record every pass of ``workstream`` that stands now, when which reviews exist cannot be read: the next round may
    take it back before they can."""
    for row in _newest(query_decisions_in_append_order((ROUND,), workstream=workstream)):
        try:
            entry = get_repo(row["repo_slug"])
            if entry is not None and row["evidence"].get("unit") and _head(row) and _passed(entry, row):
                _keep(entry, row)
        except UNCERTAIN as exc:  # one Unit's evidence must not cost another's
            logger.warning("factonio preview replacement not recorded: %s", type(exc).__name__)


# --- ends --------------------------------------------------------------------------------------------------------


def review_ended(ref: UnitRef, candidate: Candidate, *, keep: bool = False) -> bool:
    """Whether the review of ``candidate`` is over for good; ``keep`` records an end that evidence could still lose. One of
    `UNCERTAIN` when it cannot be established."""
    entry = _entry(ref)
    if _archived(ref.workstream) or _published(str(entry["repo"]), ref.workstream, candidate):
        return True
    rows = _decisions(entry, ref.workstream, ref.unit)
    seen = next((i for i, row in enumerate(rows, 1) if row["id"] == candidate.since), 0)
    return any(r["result"] == CLOSED.get(r["decision"]) and not r["is_superseded"] for r in rows[seen:]) \
        or _replaced(entry, candidate, rows, seen, keep=keep)


def settle(review: Review) -> Review:
    """``review`` once every attempt whose end was already decided is retired; one of `UNCERTAIN` as `review_ended`."""
    for attempt in preview.endable(review):
        if review_ended(review.ref, attempt.candidate, keep=True):
            review = retire_preview(review.ref, attempt.preview_id)
    return review


def settle_previews(workstream: Optional[str] = None) -> None:
    """`settle` every review (of ``workstream``). It never raises: what fails now is found again by the next call."""
    try:
        reviews = STORE.read_all()
    except UNCERTAIN as exc:
        logger.warning("factonio previews not settled: %s", type(exc).__name__)
        reviews = []
        if workstream is not None:
            with contextlib.suppress(Exception):
                _keep_passes(workstream)
    for review in reviews:
        if workstream in (None, review.ref.workstream):
            try:
                settle(review)
            except Exception as exc:  # another review, and the caller's own decision, must not depend on this one
                logger.warning("factonio preview not settled: %s", type(exc).__name__)


def after_publish(repo: str, branch: str, base: str, head_sha: str, workstream: Optional[str]) -> None:
    """End the reviews of exactly the revision just confirmed as published. This does not rest on the ``publish_change``
    row, whose write is best effort; without a ``workstream`` it belongs to every one that reviews it, as that row does."""
    named = (workstream or "").strip()
    try:
        for review in STORE.read_all():
            if named not in ("", review.ref.workstream) or \
                    str((get_repo(review.ref.repo) or {}).get("repo")).lower() != repo.lower():
                continue
            for attempt in preview.endable(review):
                if _same_target(attempt.candidate, branch, base, head_sha):
                    retire_preview(review.ref, attempt.preview_id)
    except Exception as exc:  # the Change is published whatever becomes of its preview
        logger.warning("factonio preview not ended after publish: %s", type(exc).__name__)


# --- Kanban observers --------------------------------------------------------------------------------------------


def on_task_completed(**kwargs: Any) -> None:
    """`kanban_task_completed`: a finished check may complete the pass that replaces a review."""
    if kwargs.get("assignee") == WORKER_PROFILE:
        settle_previews()


def on_dispatch_tick(**kwargs: Any) -> None:
    """`on_kanban_dispatch_tick`: what a lost notification or a restart left behind, with or without a live request."""
    if kwargs.get("dry_run"):
        return
    settle_previews()
    try:
        recover_previews()
    except Exception as exc:  # a hook never breaks the dispatcher
        logger.warning("factonio preview recovery skipped: %s", type(exc).__name__)
