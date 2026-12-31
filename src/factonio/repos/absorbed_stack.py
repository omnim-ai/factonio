"""Settle absorbed stacked Changes at the parent's landing (#620): a tracked direct child that the forge merged into the
parent's head branch is delivered by the parent's verified landing on the default branch. Record one observation
against that receipt (``absorbed: true``).

Thin shell over the pure `repos.absorption` decision: it reads the board and the Decision Trail (the tracked Changes,
a locator only, and every recorded identity claim about them), the forge (each candidate's merge record) and Git (commit ancestry), then appends in one serialized
ledger transaction. Runs only after the parent's receipt is durable; any lookup or write failure leaves that child
unsettled and never touches the parent's landing. No read path settles anything.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
from typing import Any, Callable, Mapping, Optional, Union

from ..foundation.store_kanban import task_workstream
from ..foundation.vocabulary import StateUnknown
from ..metrics.build_progress import card_stamps
from contextlib import closing
from .. import ledger
from ..trail import landings
from ..ledger.publications import publications as active_publications
from ..trail.change_receipts import closed_record
from ..trail.store import query_trail_ro, resolve_db_path, trail_db_exists
from .absorption import (
    ChangeMerge,
    IdentityRecord,
    ParentLanding,
    absorption_refusal,
    child_refusal,
    identity_refusal,
    merge_is_head,
    names_change,
    parent_refusal,
)
from .build_records import readable_handoffs, recorded_target, worker_builds
from .forge import FORGE_ERRORS, change_url, entry_checkout, fetch_change_head, repo_forge, repo_forge_id, repo_identity
from .git_ops import verify_commit

_facade = sys.modules[__package__]
logger = logging.getLogger(__name__)
_REMOTE_FORGES = ("github", "gitlab")


class ParentNotActive(RuntimeError):
    """The parent's merged ``land_change`` row is no longer its active landing: nothing is appended."""


class ChildClosed(RuntimeError):
    """The child has an active ``close_change`` record: a closed Change is never converted, nothing is appended."""


_CHILD_ERRORS: tuple[type[BaseException], ...] = (*FORGE_ERRORS, sqlite3.Error, ParentNotActive, ChildClosed)
# A registry, board or Trail read that fails after the parent's row is durable: no child is settled.
_DISCOVERY_ERRORS: tuple[type[BaseException], ...] = (*FORGE_ERRORS, sqlite3.Error, StateUnknown)


def _number(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _build_change(task: Mapping[str, Any], runs: list[dict[str, Any]]) -> Optional[tuple[str, int, str]]:
    """``(repo, Change number, base branch)`` a Build Card recorded in structured fields only (handoff first, then its
    trusted header, which supplies the repository and base but never a number): a Change reference in its title, body
    or result is no record."""
    try:
        handoff, _pr, target = recorded_target(task, runs, free_text=False)
    except (TypeError, ValueError):
        return None
    stamped_repo, stamped_base = card_stamps(task.get("body"))
    repo = target["repo"] or handoff.get("repo") or stamped_repo
    number = _number(target["pr_number"]) or _number(handoff.get("pr_number"))
    base = handoff.get("base_branch") or stamped_base
    if not isinstance(repo, str) or number is None or not isinstance(base, str):
        return None
    return repo, number, base


def _run_records(runs: list[dict[str, Any]]) -> list[IdentityRecord]:
    """Every run's recorded handoff identity, oldest first: none is preferred over another, and one that cannot be
    read is an unknown claim (never an absent one)."""
    return [IdentityRecord(None, (), (), unreadable=True) if m is None
            else IdentityRecord(m.get("repo"), (m.get("pr_number"),), (m.get("published_pr"), m.get("pr_url")))
            for m in readable_handoffs(runs)]


def _publications(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Every active publication row; `StateUnknown` when the Trail cannot be read, or when one row of the registered
    ``entry`` (its slug or full repository, any letter case) recorded evidence that is not a JSON object: that claim
    is unknown and cannot be narrowed to one Change, whatever its result or Workstream."""
    rows = active_publications()
    if rows is None:
        raise StateUnknown("the Decision Trail's publication records cannot be read")
    scope = {str(entry.get(key) or "").strip().lower() for key in ("slug", "repo")} - {""}
    if any(not r["evidence_readable"] and str(r.get("repo_slug") or "").strip().lower() in scope for r in rows):
        raise StateUnknown(f"an active publication of {entry.get('repo')} recorded unreadable evidence")
    return rows


def _publication_record(row: Mapping[str, Any]) -> IdentityRecord:
    ev = row["evidence"]
    return IdentityRecord(ev.get("repo"), (ev.get("change_id"), ev.get("pr_number")), (ev.get("url"),))


def _published_locator(row: Mapping[str, Any], full_repo: str, head_branch: str) -> Optional[int]:
    """The Change number a published row of ``full_repo`` recorded against ``head_branch``, else ``None``."""
    ev = row["evidence"]
    number = _number(ev.get("change_id"))
    if row["result"] != "published" or not isinstance(ev.get("repo"), str) or ev["repo"].lower() != full_repo.lower() \
            or ev.get("base_branch") != head_branch:
        return None
    return number


def tracked_children(entry: Mapping[str, Any], parent_change: int, head_branch: str) -> dict[int, tuple[str, str]]:
    """``{Change number: (Workstream, newest Build Card id or "")}`` of every tracked Change of the registered
    ``entry`` recorded against ``head_branch`` by a Build Card handoff / header or a published row of a Workstream
    with a worker Card of any phase (a locator only: the forge proves the merge; the Card proves only that the
    Workstream exists and claims nothing). A Change is dropped unless every ownership record of it (every Build Card,
    with a Workstream or none, and every active publication row naming or locating it, `absorption.names_change`,
    whatever base it recorded) is scoped to one known Workstream, and unless all their identity evidence agrees
    (`absorption.identity_refusal`): read raw, never deduplicated."""
    full_repo = str(entry["repo"])
    builds, runs, workstreams = worker_builds()
    cards = [(b, r, _build_change(b, r)) for b in builds for r in [list(runs.get(b["id"]) or [])]]
    publications = _publications(entry)
    found: dict[int, dict[str, str]] = {}
    for build, _runs, change in cards:
        if change is not None and change[0].lower() == full_repo.lower() and change[2] == head_branch:
            found.setdefault(change[1], {})[task_workstream(build)] = str(build["id"])
    for row in publications:
        number, row_ws = _published_locator(row, full_repo, head_branch), str(row["workstream"] or "").strip()
        if number is not None and row_ws in workstreams:
            found.setdefault(number, {}).setdefault(row_ws, "")

    def settles(number: int) -> bool:
        evidence: list[IdentityRecord] = []
        owners: set[str] = set()
        for row in publications:
            if names_change(record := _publication_record(row), full_repo, number):
                evidence.append(record)
                owners.add(str(row["workstream"] or "").strip())
        for build, build_runs, change in cards:
            records, card_repo = _run_records(build_runs), card_stamps(build.get("body"))[0]
            if (change is not None and change[0].lower() == full_repo.lower() and change[1] == number) \
                    or any(names_change(rec, full_repo, number, card_repo) for rec in records):
                evidence.extend(records)
                owners.add(task_workstream(build))
        return len(owners) == 1 and "" not in owners \
            and identity_refusal(change_url(entry, number), full_repo, number, evidence) is None

    return {n: next(iter(by_ws.items())) for n, by_ws in found.items() if n != parent_change and settles(n)}


def merge_in_head(entry: Mapping[str, Any], parent_change: int, merge_sha: Any, head_sha: Any) -> Optional[bool]:
    """Whether ``merge_sha`` equals ``head_sha`` (both valid full commit ids, `absorption.merge_is_head`: no Git
    lookup) or is its ancestor in the registered checkout (replacement refs disabled; the parent head is fetched
    through its forge refspec when missing); ``None`` when unknown."""
    same = merge_is_head(merge_sha, head_sha)
    if same is not False:
        return same
    cwd = entry_checkout(entry)
    if cwd is None:
        return None
    if verify_commit(cwd, head_sha) != head_sha:
        fetch_change_head(cwd, "origin", entry, parent_change)
    if verify_commit(cwd, head_sha) != head_sha or verify_commit(cwd, merge_sha) != merge_sha:
        return None
    proc = _facade._run_git_ro(["--no-replace-objects", "merge-base", "--is-ancestor", merge_sha, head_sha], cwd=cwd)
    return {0: True, 1: False}.get(proc.returncode)


def _evidence(full_repo: str, parent_row: Mapping[str, Any], parent: ParentLanding, landed_sha: Any,
              merge: ChangeMerge) -> dict[str, Any]:
    """The child's merged ``land_change`` evidence: its own repo / number / URL / head; ``landed_sha`` is the trunk
    commit of the parent landing that delivered it, ``child_merge_sha`` its own merge into the stack. No child
    method, Verify, review, countersign or branch deletion is claimed."""
    return {
        "change_id": merge.change_id, "repo": full_repo, "head_sha": merge.head_sha or None,
        "expected_head_sha": None, "landed_sha": landed_sha, "method": None, "delete_branch": False, "merged": True,
        "url": merge.url, "absorbed": True, "parent_land_decision_id": parent_row["id"],
        "parent_change_id": parent.change_id, "parent_head_sha": parent.head_sha, "child_merge_sha": merge.merge_sha,
        "target_branch": parent.head_branch, "child_merged_at": merge.merged_at, "parent_merged_at": parent.merged_at,
    }


def record_absorbed(repo_spec: str, full_repo: str, parent_row: Mapping[str, Any], parent: ParentLanding,
                    landed_sha: Any, merge: ChangeMerge, *, workstream: str, card_id: str, actor: str
                    ) -> tuple[dict[str, Any], str]:
    """Serialize discovery with other landings. An absorbed Change is evidence, not another merge."""
    prior: dict[str, Any] = {}
    def record(events: list[ledger.Event]) -> list[ledger.New]:
        active = {r["evidence"]["change_id"]: r for r in reversed(landings(complete=True))
                  if str(r["evidence"].get("repo")).lower() == full_repo.lower() and _number(r["evidence"].get("change_id"))}
        if active.get(parent.change_id, {}).get("id") != parent_row["id"]:
            raise ParentNotActive(f"Change #{parent.change_id}'s landing {parent_row['id']} is not active")
        path = resolve_db_path(None)
        if trail_db_exists(path):
            with closing(query_trail_ro(path)) as conn:
                if closed := closed_record(conn, full_repo, merge.change_id):
                    raise ChildClosed(f"Change #{merge.change_id} was recorded closed ({closed['id']})")
        if merge.change_id in active:
            prior.update(active[merge.change_id])
            return []
        data = dict(kind="absorbed", slug=active[parent.change_id]["repo_slug"], surface=actor or "orchestrator",
                    workstream=workstream, card_id=card_id, evidence=_evidence(full_repo, parent_row, parent, landed_sha, merge))
        return [ledger.New("observation.recorded", "system", data, cause=parent_row["id"])]

    stream = next((s for s, history in ledger.histories("action.settled").items() if any(e.id == parent_row["id"] for e in history)), None)
    if not stream:
        raise ParentNotActive("No parent landing receipt.")
    written = ledger.append(stream, record)
    return ({"id": written[0].id}, "written") if written else (prior, "existing")


def parent_landing(change_id: Any, res: Mapping[str, Any], repo: Any = None) -> ParentLanding:
    """The parent landing of ``change_id`` in the registered ``repo`` from its land result ``res``."""
    return ParentLanding(
        change_id=change_id, head_branch=res.get("head_branch"), head_sha=res.get("head_sha"),
        base_branch=res.get("base_branch"), default_branch=res.get("default_branch"), merged_at=res.get("merged_at"),
        verified_head_sha=res.get("verified_head_sha"), repo=repo, head_repository=res.get("head_repository"),
        is_cross_repository=res.get("is_cross_repository"), merged_base_branch=res.get("merged_base_branch"),
        merge_commit_sha=res.get("merge_commit_sha"),
    )


def _settle_one(entry: Mapping[str, Any], repo_spec: str, parent_row: Mapping[str, Any], parent: ParentLanding,
                number: int, tracked: tuple[str, str], actor: str) -> Optional[dict[str, Any]]:
    full_repo = str(entry["repo"])
    merge = repo_forge(entry).inspect_merge(repo_identity(entry), number)
    if child_refusal(parent, merge) is not None:
        return None
    ancestry = merge_in_head(entry, int(parent.change_id), merge.merge_sha, parent.head_sha)
    if absorption_refusal(parent, merge, ancestry) is not None:
        return None
    row, status = record_absorbed(repo_spec, full_repo, parent_row, parent, parent.merge_commit_sha, merge,
                                  workstream=tracked[0], card_id=tracked[1], actor=actor)
    return {"change_id": number, "decision_id": row.get("id"), "status": status}


EntryLookup = Union[Optional[Mapping[str, Any]], Callable[[], Optional[Mapping[str, Any]]]]


def _discover(entry: EntryLookup, change_id: Any, res: Mapping[str, Any]
              ) -> Optional[tuple[Mapping[str, Any], ParentLanding, dict[int, tuple[str, str]]]]:
    """``(registered entry, parent landing, tracked children)`` to settle, else ``None``. ``entry`` may be the registry
    lookup itself, so that lookup runs inside the caller's failure boundary."""
    found = entry() if callable(entry) else entry
    if found is None or repo_forge_id(found) not in _REMOTE_FORGES:
        return None
    parent = parent_landing(change_id, res, found.get("repo"))
    if parent_refusal(parent) is not None:
        return None
    return found, parent, tracked_children(found, int(change_id), str(parent.head_branch))


def settle_absorbed_children(entry: EntryLookup, repo_spec: str, change_id: Any, res: dict[str, Any],
                             parent_row: Optional[Mapping[str, Any]], *, actor: str) -> None:
    """After ``change_id``'s merged ``land_change`` row (``parent_row``) of the registered ``entry`` (or the lookup
    returning it) is durable: settle each tracked direct child the forge merged into its head branch and whose merge
    commit is in the exact verified head it landed (`absorption.absorption_refusal`); ``res["absorbed_changes"]``
    lists them. A registry or discovery failure settles no child, a child's own failure only that child; each is
    logged, and the parent's landing and ``res`` status never change."""
    if not res.get("merged") or not isinstance(parent_row, Mapping) or parent_row.get("result") != "merged":
        return
    try:
        discovered = _discover(entry, change_id, res)
    except _DISCOVERY_ERRORS as exc:
        logger.warning("factonio: absorbed-stack lookup for #%s skipped: %s", change_id, exc)
        return
    if discovered is None:
        return
    found, parent, children = discovered
    settled = []
    for number, tracked in sorted(children.items()):
        try:
            outcome = _settle_one(found, repo_spec, parent_row, parent, number, tracked, actor)
        except _CHILD_ERRORS as exc:
            logger.warning("factonio: absorbed Change #%s left unsettled: %s", number, exc)
            continue
        if outcome is not None:
            settled.append(outcome)
    if settled:
        res["absorbed_changes"] = settled
