"""Selected-finding Retries (Thin Shell): gathers the board, Trail and git facts of a ``retry_finding_ids`` request and
renders its Build Card parts. `verification.retry_assessment.select_findings` decides the whole selection; nothing here
writes, and every refusal (``ValueError``) comes before a Card, assessment or branch exists."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional

from ..config.config import resolve_publish_policy
from ..foundation.host_bindings import CardFence
from ..foundation.store_kanban import read_task_row, resolve_kanban_db_path
from ..foundation.validators import validate_default_branch
from ..repos.forge import FORGE_ERRORS, inspect_forge_change_base
from ..repos.git_ops import verify_commit
from ..ledger import LedgerUnavailable
from ..verification.findings_ledger import build_findings_ledger
from ..verification.retry_assessment import select_findings
from ..verification.review_correction import (
    FindingFacts, RetryRoute, ReviewTarget, continuation_route, recorded_base,
    render_selected_findings, replayed_route, selected_findings_stamp, selection_refusal,
)
from ..verification.rounds import with_controlling_cards
from .guards import StoreUnreadable, linked_cards, mechanical_receipts, restricted_scenario_names

OMITTED: Any = object()  # no `retry_finding_ids`: an explicit ``None`` is a malformed selection, never an omission


NO_ROUTE = RetryRoute(None, None, None)


class ReviewedStart(NamedTuple):
    """What binds the first Build of an owner decision to the revision it was made on: the ``token`` that names its seeded
    branch, the reviewed commit it starts at and the ``fence`` its Card commits under."""

    token: str
    head_sha: str
    fence: CardFence


class SelectedRetry(NamedTuple):
    """A validated selection: the route its Build continues on and the Card's header stamp and sections. ``reviewed``: it
    is the first Build of an owner decision; ``replayed``: that Build exists and is only read back."""

    route: RetryRoute
    stamp: str = ""
    section: str = ""
    publication: str = ""
    reviewed: Optional[ReviewedStart] = None
    replayed: bool = False


def finding_facts(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                  tasks: list[dict[str, Any]], runs: Mapping[str, Any]) -> FindingFacts:
    """One read of the board and Trail facts that bind the Unit's newest Build to the round that reviewed it."""
    linked, hidden = linked_cards(board, tasks), restricted_scenario_names(workstream)
    try:
        from ..ledger import read
        from ..verification.review_record import reviews
        from ..repos.specialist_gate import reviewers_of
        history = sorted((review for group in reviews(read(workstream)).values() for review in group),
                         key=lambda r: r.opened.seq)
        rounds = [r.row for r in history]
        reviewers = {r.row["id"]: reviewers_of(r) for r in history}
    except (LedgerUnavailable, sqlite3.Error, OSError, ValueError):
        raise StoreUnreadable(str(selection_refusal("the ledger is unreadable, so no review round can be confirmed"))) from None
    # The round's current Cards: a replaced attempt's findings cannot be selected (`linked_cards` drops its Card).
    rounds = [{**r, "evidence": with_controlling_cards(r["evidence"], reviewers[str(r["id"])])} for r in rounds]
    ledger = build_findings_ledger(linked, runs, mechanical_receipts(workstream), unit=unit, restricted_names=hidden)
    return FindingFacts(repo=repo, workstream=workstream, unit=unit, tasks=linked, runs=runs, rounds=rounds,
                        reviewers=reviewers, ledger=ledger, restricted_names=hidden,
                        identities={})


def change_publication(full_repo: str, target: ReviewTarget, base_branch: Optional[str], *, pushes: bool) -> str:
    """Replaces the open-a-Change instructions: the reviewed Change exists, so this Build updates it (``pushes``) or
    leaves its repair on the local branch."""
    if not pushes:
        return ("## Reviewed Change\n"
                f"`{full_repo}#{target.pr_number}` is already open against `{base_branch}`. Rebase onto and diff against "
                f"`{base_branch}` locally. The repair belongs to that Change: no other Change is opened for it.\n\n")
    return ("## Change Publication (update the reviewed Change)\n"
            f"`{full_repo}#{target.pr_number}` is already open against `{base_branch}`. Push the repair to that Change's "
            "own head branch and open no other Change; if its live head moved past the reviewed one, keep those commits "
            "too.\n"
            "Record `pr_number` (that Change number), `published_pr` (its URL), the new `head_sha`, and `repo` in "
            "completion metadata.\n")


def _require_reviewed_tip(repo: Mapping[str, Any], target: ReviewTarget) -> None:
    """A local continuation seeds from the branch, so its tip must still be the reviewed commit."""
    path = Path(str(repo["path"])).expanduser()
    try:
        tip = verify_commit(path, f"refs/heads/{target.branch}")
    except OSError:
        tip = None
    if tip != target.head_sha:
        raise selection_refusal("the reviewed local branch is missing or moved off its reviewed head; Verify its tip first")


def base_records(facts: FindingFacts) -> list[dict[str, Any]]:
    """The same Change can be reviewed or restacked in a different Workstream. A review that is only being started there stops this
    read when it is about the same Change, and no other."""
    from ..ledger import checks, histories
    from ..verification.review_correction import repo_names
    from ..verification.review_record import reviews
    from ..ledger.builds import builds
    from ..ledger.landings import landing_rows
    from ..ledger.publications import publication_rows
    from ..ledger.moves import moves
    from ..ledger.merges import merge_history

    streams = histories(("round.opened", "observation.recorded", "action.requested", "decision.asked"))
    rows = landing_rows(streams.values()) + publication_rows(streams.values()) + moves(streams.values(), deciding=facts.workstream)
    rows.extend(row for row in merge_history(streams.values()) if row["decision"] == "merge_only_request")
    for group in builds(streams.get(facts.workstream, [])).values():
        for attempt in group.attempts:
            start = attempt.start
            rows.append(dict(decision="spawn_build", id=start.id, seq=start.seq, workstream=start.stream,
                             card_id=attempt.card_id, repo_slug=start.data["slug"],
                             evidence=dict(start.data, base_branch=start.data["base"])))
    names = repo_names(facts.repo)
    change = next((r["evidence"]["pr_number"] for r in reversed(facts.rounds) if r["evidence"]["unit"] == facts.unit), None)
    for stream, events in streams.items():
        rows.extend(checks.summaries(events))
        concerned = stream == facts.workstream or (change is not None and any(
            e.type == "round.opened" and e.data["slug"].lower() in names and e.data["pr_number"] == change for e in events))
        if concerned:
            rows.extend(r.row for history in reviews(events).values() for r in history)
    return sorted(rows, key=lambda row: row["seq"])


def _reviewed_base(facts: FindingFacts, build: Mapping[str, Any], target: ReviewTarget) -> str:
    """The branch ``target`` is reviewed against: a local branch's own base, else the one all of the numbered Change's
    records state (`recorded_base`), else the forge's live answer while the Change is still at the reviewed head."""
    if target.base_branch is not None:
        return target.base_branch
    try:  # a landing, publication or restack may be recorded outside the Workstream
        rows = base_records(facts)
    except (LedgerUnavailable, sqlite3.Error, OSError, ValueError):
        raise selection_refusal("the ledger is unreadable, so the reviewed Change's base cannot be confirmed") from None
    base = recorded_base(facts, build, target, rows)
    if base is not None:
        return base
    try:
        live = inspect_forge_change_base(facts.repo, target.pr_number)
        if live.head_sha == target.head_sha:
            return validate_default_branch(live.base_branch)
    except FORGE_ERRORS:
        pass
    raise selection_refusal(f"the records of Build {build['id']}'s Change state no target base or disagree on it, and its "
                            "forge did not confirm one at the reviewed head (no usable answer, or another head)")


def resolve_selection(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      ids: list[str], asked: RetryRoute, tasks: list[dict[str, Any]],
                      runs: Mapping[str, Any]) -> SelectedRetry:
    """The selected Retry of ``ids``, or ``ValueError`` for the whole request. Must run under `kanban_spawn_lock`."""
    full_repo = str(repo["repo"])
    facts = finding_facts(workstream, board, repo, unit, tasks, runs)
    target, build, findings = select_findings(facts, ids)
    route = continuation_route(target, build.get("body"), asked, base=_reviewed_base(facts, build, target))
    if target.branch is not None:
        _require_reviewed_tip(repo, target)
    pushes = resolve_publish_policy(repo=dict(repo)) != "ask"
    return SelectedRetry(route, selected_findings_stamp(ids),
                         render_selected_findings(full_repo, target, str(build["id"]), findings),
                         change_publication(full_repo, target, route.base_branch, pushes=pushes)
                         if target.pr_number is not None else "")


def replay_selection(card_id: str, workstream: str, board: Optional[str], repo: Mapping[str, Any],
                     unit: Optional[str], ids: list[str]) -> SelectedRetry:
    """The route of the Card a replayed key returns, which must have been created for exactly this selection."""
    card = read_task_row(resolve_kanban_db_path(board), card_id, "id, body") or {}
    route = replayed_route(card.get("body"), ids, repo=repo, workstream=workstream, unit=unit)
    if route.base_branch is None:  # never the Repository's current default in its place
        raise selection_refusal("the Card this idempotency key names records no base branch; use a new key")
    return SelectedRetry(route)
