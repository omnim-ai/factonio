"""When a publish preview's review is over for good (#473): its exact revision was published, a later verified delivery
of its Unit replaced it, or its Workstream was archived or marked Done.

Every end is derived from what those decisions already recorded, and each attempt records the Build run it reviews and
the Done decision it was started after (`preview.Candidate`). So a lost notification only delays an end: `settle` finds
it before anything is shown or started, at the next Verify and on each dispatch tick, also after a restart, and never
applies it to an attempt started later. `preview_host.retire_preview` makes it permanent and owes one cleanup. A failure
here never reaches the decision that ended the review, and evidence that cannot be read ends nothing.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from typing import Any, Mapping, Optional

from ..config.config import get_repo
from ..config.preview_store import PreviewStoreUnavailable
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, load_runs_by_task, open_board_ro
from ..foundation.validators import full_sha_or_none
from ..foundation.vocabulary import WORKER_PROFILE, StateUnknown, workstream_archived
from ..trail import published_changes_from_trail, query_decisions_in_append_order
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
UNCERTAIN = (StateUnknown, SpecialistStoreUnavailableError, PreviewStoreUnavailable, sqlite3.Error, OSError, ValueError)


# --- evidence ----------------------------------------------------------------------------------------------------


def delivery_run(build: str, head_sha: str) -> Optional[int]:
    """The newest run of the Build Card ``build`` that handed off ``head_sha``: its place among all deliveries."""
    with open_board_ro() as conn:
        runs = load_runs_by_task(conn, [build]).get(build, [])
    found = [r["id"] for r, handoff in zip(runs, run_handoffs(runs), strict=True)
             if full_sha_or_none(handoff.get("head_sha")) == head_sha]
    return max(found, default=None)


def _decisions(workstream: str) -> list[dict[str, Any]]:
    return query_decisions_in_append_order(("spawn_verify", "close_workstream"), workstream=workstream)


def _done(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r["decision"] == "close_workstream"]


def last_done(workstream: str) -> Optional[str]:
    """The newest Done decision of ``workstream``: one a review starting now must not be ended by."""
    return next((str(r["id"]) for r in reversed(_done(_decisions(workstream)))), None)


def _done_since(rows: list[dict[str, Any]], seen: Optional[str]) -> bool:
    done = _done(rows)
    after = next((i for i, row in enumerate(done, 1) if row["id"] == seen), 0)
    return any(not row["is_superseded"] for row in done[after:])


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


def _passed(entry: Row, row: Row) -> bool:
    """Whether the recorded round ``row`` passed by the rules publishing and landing use, its required specialists
    included, judged as if no later round existed: a later one never takes back that it replaced a review."""
    repo, ev, workstream = str(entry["repo"]), row["evidence"], str(row["workstream"])
    number, branch, head = ev.get("pr_number"), str(ev.get("branch")), full_sha_or_none(ev.get("head_sha"))
    target: dict[str, Any] = {"branch": branch} if number is None else {"pr_number": number}
    claim = SubjectClaim(workstream=workstream, unit=ev["unit"])
    found = read_landing_round(repo, target, claim, as_of=str(row["id"]))
    if not found.readable:
        raise StateUnknown("the Verify rounds cannot be read", workstream)
    if found.row is None or found.row["id"] != row["id"]:
        return False
    if number is None:
        outcome = local_verify_outcome(repo, branch, str(head), ev.get("base_branch"), workstream, found=found)
    else:
        outcome = verify_state_outcome(repo, number, head_sha=head, found=found, pinned=True)
    if outcome.refusal is not None:
        return False
    reviewers = recorded_subject(entry, target, claim, found)[2]
    return all(r["state"] == "pass" for r in reviewers if r["role"] == "required")


def _replaced(entry: Row, ref: UnitRef, candidate: Candidate, rows: list[dict[str, Any]]) -> bool:
    repos = {str(entry["slug"]), str(entry["repo"])}
    rounds = [r for r in rows if r["decision"] == "spawn_verify" and r["repo_slug"] in repos
              and r["evidence"].get("unit") == ref.unit]
    heads = [full_sha_or_none(r["evidence"].get("head_sha")) for r in rounds]
    own = max((i for i, head in enumerate(heads) if head == candidate.head_sha), default=-1)
    return any(head is not None and preview.replaced_by(
        candidate, head_sha=head, run=delivery_run(str(row["card_id"] or ""), head), recorded_after=i > own)
        and _passed(entry, row) for i, (row, head) in enumerate(zip(rounds, heads, strict=True)))


# --- ends --------------------------------------------------------------------------------------------------------


def review_ended(ref: UnitRef, candidate: Candidate) -> bool:
    """Whether the review of ``candidate`` is over for good. One of `UNCERTAIN` when that cannot be established."""
    entry = get_repo(ref.repo)
    if entry is None:
        raise ValueError("the preview's Repository is not registered")
    if _archived(ref.workstream) or _published(str(entry["repo"]), ref.workstream, candidate):
        return True
    rows = _decisions(ref.workstream)
    return _done_since(rows, candidate.done) or _replaced(entry, ref, candidate, rows)


def settle(review: Review) -> Review:
    """``review`` once every attempt whose end was already decided is retired; one of `UNCERTAIN` as `review_ended`."""
    for attempt in preview.endable(review):
        if review_ended(review.ref, attempt.candidate):
            review = retire_preview(review.ref, attempt.preview_id)
    return review


def settle_previews(workstream: Optional[str] = None) -> None:
    """`settle` every review (of ``workstream``). It never raises: what fails now is found again by the next call."""
    try:
        reviews = STORE.read_all()
    except UNCERTAIN as exc:
        logger.warning("factonio previews not settled: %s", type(exc).__name__)
        return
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
