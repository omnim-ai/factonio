"""Selected-finding Retries (Thin Shell): gathers the board, Trail and git facts of a ``retry_finding_ids`` request and
renders its Build Card parts. `verification.retry_assessment.select_findings` decides the whole selection; nothing here
writes, and every refusal (``ValueError``) comes before a Card, assessment or branch exists."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional

from ..config.config import resolve_publish_policy
from ..foundation.store_kanban import read_task_row, resolve_kanban_db_path
from ..repos.git_ops import verify_commit
from ..repos.specialist_gate import card_identity, round_reviewers
from ..trail import query_decisions_in_append_order
from ..verification.findings_ledger import build_findings_ledger
from ..verification.retry_assessment import select_findings
from ..verification.review_correction import (
    FindingFacts, RetryRoute, ReviewTarget, continuation_route, render_selected_findings, replayed_route,
    selected_findings_stamp, selection_refusal,
)
from .guards import linked_cards, mechanical_receipts, restricted_scenario_names

OMITTED: Any = object()  # no `retry_finding_ids`: an explicit ``None`` is a malformed selection, never an omission


NO_ROUTE = RetryRoute(None, None, None)


class SelectedRetry(NamedTuple):
    """A validated selection: the route its Build continues on and the Card's header stamp and sections."""

    route: RetryRoute
    stamp: str = ""
    section: str = ""
    publication: str = ""


def _facts(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
           tasks: list[dict[str, Any]], runs: Mapping[str, Any]) -> FindingFacts:
    linked, hidden = linked_cards(board, tasks), restricted_scenario_names(workstream)
    try:
        rounds = query_decisions_in_append_order(("spawn_verify",), workstream=workstream)
        reviewers = round_reviewers(repo, rounds, tasks, runs)
    except (sqlite3.Error, OSError, ValueError):
        raise selection_refusal("trail.db is unreadable, so no review round can be confirmed") from None
    ledger = build_findings_ledger(linked, runs, mechanical_receipts(workstream), unit=unit, restricted_names=hidden)
    return FindingFacts(repo=repo, workstream=workstream, unit=unit, tasks=linked, runs=runs, rounds=rounds,
                        reviewers=reviewers, ledger=ledger, restricted_names=hidden,
                        identities={str(t["id"]): card_identity(t.get("body"), None) for t in linked})


def _change_publication(full_repo: str, target: ReviewTarget, base_branch: Optional[str]) -> str:
    """Replaces the open-a-Change instructions: the reviewed Change exists, so this Build updates it."""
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


def resolve_selection(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      ids: list[str], asked: RetryRoute, tasks: list[dict[str, Any]],
                      runs: Mapping[str, Any], *, bound: bool = False) -> SelectedRetry:
    """The selected Retry of ``ids``, or ``ValueError`` for the whole request. Must run under `kanban_spawn_lock`. A
    ``bound`` Workstream (on an integration branch) never updates a reviewed Change: that one was delivered directly."""
    full_repo = str(repo["repo"])
    target, build, findings = select_findings(_facts(workstream, board, repo, unit, tasks, runs), ids)
    if bound and target.branch is None:
        raise selection_refusal("the reviewed Change was not built for the Workstream's integration branch")
    route = continuation_route(target, build.get("body"), asked, default_branch=str(repo.get("default_branch") or "main"))
    if target.branch is not None:
        _require_reviewed_tip(repo, target)
    pushes = target.pr_number is not None and resolve_publish_policy(repo=dict(repo)) != "ask"
    return SelectedRetry(route, selected_findings_stamp(ids),
                         render_selected_findings(full_repo, target, str(build["id"]), findings),
                         _change_publication(full_repo, target, route.base_branch) if pushes else "")


def replay_selection(card_id: str, workstream: str, board: Optional[str], repo: Mapping[str, Any],
                     unit: Optional[str], ids: list[str]) -> SelectedRetry:
    """The route of the Card a replayed key returns, which must have been created for exactly this selection."""
    card = read_task_row(resolve_kanban_db_path(board), card_id, "id, body") or {}
    return SelectedRetry(replayed_route(card.get("body"), ids, repo=repo, workstream=workstream, unit=unit))
