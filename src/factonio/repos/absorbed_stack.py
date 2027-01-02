"""Settle absorbed stacked Changes at the parent's landing (#620): a tracked direct child that the forge merged into the
parent's head branch is delivered by the parent's verified landing on the default branch. Record one observation
against that receipt (``absorbed: true``).

Thin shell over the pure `repos.absorption` decision: it reads the ledger (the tracked Changes,
a locator only, and every recorded identity claim about them), the forge (each candidate's merge record) and Git (commit ancestry), then appends in one serialized
ledger transaction. Runs only after the parent's receipt is durable; any lookup or write failure leaves that child
unsettled and never touches the parent's landing. No read path settles anything.
"""

from __future__ import annotations

import logging
import sqlite3
import sys
from typing import Any, Callable, Mapping, Optional, Union

from ..foundation.vocabulary import StateUnknown
from ..ledger.changes import CHANGE_EVENTS, reported_changes
from .. import ledger
from ..ledger.landings import landings
from ..ledger.publications import publications as active_publications
from ..ledger import closures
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
    """Only a unanimous claim can locate a child; the forge still has to prove its merge."""
    full_repo = str(entry["repo"])
    streams = ledger.histories(CHANGE_EVENTS)
    workstreams = {name for name, events in streams.items() if any(e.type == "request.accepted" for e in events)}
    publications = _publications(entry)
    found: dict[int, dict[str, str]] = {}
    claims: list[tuple[str, IdentityRecord]] = []
    for attempt in reported_changes(streams.values()):
        assert attempt.report
        d = attempt.report.data
        repo, owner = attempt.start.data["repo"], attempt.start.stream
        workstreams.add(owner)
        claims.append((owner, IdentityRecord(repo, (d.get("change_id"),), (d.get("published_pr"), d.get("pr_url")))))
        if repo.lower() == full_repo.lower() and d.get("base") == head_branch and (n := _number(d.get("change_id"))):
            found.setdefault(n, {})[owner] = attempt.card_id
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
        for owner, claim in claims:
            if names_change(claim, full_repo, number):
                evidence.append(claim)
                owners.add(owner)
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
        for closed in closures.receipts():
            ev = closed["evidence"]
            if (closed["decision"] == "close_change" and str(ev.get("repo")).lower() == full_repo.lower()
                    and _number(ev.get("change_id")) and ev["change_id"] == merge.change_id
                    and (closed["result"] not in ("refused", "error") or ev.get("change_closed") is True
                         or ev.get("change_already_closed") is True)):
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
        logger.warning("factonio: absorbed-stack lookup for #%s skipped: %s", change_id, type(exc).__name__)
        return
    if discovered is None:
        return
    found, parent, children = discovered
    settled = []
    for number, tracked in sorted(children.items()):
        try:
            outcome = _settle_one(found, repo_spec, parent_row, parent, number, tracked, actor)
        except _CHILD_ERRORS as exc:
            logger.warning("factonio: absorbed Change #%s left unsettled: %s", number, type(exc).__name__)
            continue
        if outcome is not None:
            settled.append(outcome)
    if settled:
        res["absorbed_changes"] = settled
