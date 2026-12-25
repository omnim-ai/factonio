"""Which head a base-only Change update may start from: the Unit's newest completed Build on the board, the updates the
Decision Trail recorded since, and the repairs the Unit still owes; with the live Change it is on.
It only reads, apart from fetching commits."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ..config.config import get_repo
from ..foundation.store_kanban import query_workstream_cards, read_task_row, resolve_kanban_db_path
from ..foundation.validators import full_sha_or_none, validate_default_branch
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS, stored_text
from ..metrics.card_scope import linked_cards, without_replaced_attempts
from ..trail import merge_only_rows, query_decisions_by_name, query_decisions_in_append_order
from ..trail.countersign import active_publications
from ..verification.findings_ledger import GROUP_OPEN_CODE, build_findings_ledger, ledger_groups, unit_builds
from ..verification.panel import parse_unit_slug
from ..verification.pause import FORGE_DECISIONS, card_phase
from .build_records import readable_handoffs, recorded_target
from .forge import entry_checkout, repo_forge_id
from .git_ops import fetch_branch, remote_branch_commit, verify_commit
from .pause_gate import live_source_refusal
from .pr_gate import inspect_pr_gate
from .rebase_core import (
    HeadUpdate, RebaseRefused, RebaseRequest, RebaseUnreadable, follow_updates, newest_completed_build, require_target,
)


@dataclass(frozen=True)
class Provenance:
    """The recorded start of an update: ``verified_heads`` are ``head_sha`` and the earlier heads whose Verdicts still
    describe the same patch; ``open_repairs`` the ids of the Unit's open mandatory code findings."""

    unit: Optional[str]
    branch: Optional[str]
    head_sha: str
    verified_heads: tuple[str, ...]
    open_repairs: tuple[str, ...]


def _names(entry: Mapping[str, Any]) -> set[str]:
    return {str(entry[k]).lower() for k in ("repo", "slug") if entry.get(k)}


def _is_repo(value: Any, entry: Mapping[str, Any]) -> bool:
    return isinstance(value, str) and value.lower() in _names(entry)


def _published_link(req: RebaseRequest, entry: Mapping[str, Any], branch: Any, head: Optional[str]) -> bool:
    """Whether a ``publish_change`` row created exactly this Change from exactly the branch and head the Build recorded."""
    rows = active_publications()
    if rows is None:
        raise RebaseRefused("the Decision Trail's publications cannot be read", blocked_by="state_unknown")
    return any(
        r["result"] == "published" and r["workstream"] in ("", None, req.workstream) and _is_repo(ev.get("repo"), entry)
        and (ev.get("change_id"), ev.get("branch"), full_sha_or_none(ev.get("head_sha"))) == (req.change_id, branch, head)
        for r in rows for ev in [r["evidence"]])


def _source_branch(req: RebaseRequest, entry: Mapping[str, Any], branch: str) -> str:
    """The Change's branch for a Build that recorded ``branch``. A merge-only Build that names its own worktree branch
    (local delivery) is on the branch its admission names, in the form the Decision Trail stores; else ``branch``."""
    card = read_task_row(resolve_kanban_db_path(None), req.card_id, "branch_name")
    if card is None or card["branch_name"] != branch:
        return branch
    try:
        return next((str(ev["head_branch"]) for r in merge_only_rows() for ev in [r["evidence"]]
                     if r["decision"] == "spawn_build" and ev.get("merge_only") is True
                     and (r["card_id"], r["workstream"]) == (req.card_id, req.workstream)
                     and ev["change"]["change_id"] == req.change_id and _is_repo(ev["change"]["repo"], entry)), branch)
    except (OSError, ValueError, KeyError, TypeError):
        raise RebaseRefused("the merge-only Build records cannot be read", blocked_by="state_unknown") from None


def _recorded_build(req: RebaseRequest, entry: Mapping[str, Any], build: Mapping[str, Any], runs: list[dict[str, Any]]
                    ) -> tuple[Optional[str], str]:
    """``(branch, head)`` the Build recorded for this Change, from structured records only."""
    if None in readable_handoffs(runs):
        raise RebaseRefused(f"Build {req.card_id} recorded an unreadable handoff")
    try:
        handoff, pr, target = recorded_target(build, runs, free_text=False)
    except (TypeError, ValueError):
        raise RebaseRefused(f"Build {req.card_id} recorded a target that cannot be read") from None
    repos = [r for r in (target["repo"], handoff.get("repo"), (pr or {}).get("repo")) if r]
    head, branch = target["head_sha"], target["branch"] or handoff.get("branch")
    numbers = {n for n in (target["pr_number"], handoff.get("pr_number")) if isinstance(n, int)}
    linked = numbers == {req.change_id} if numbers else _published_link(req, entry, branch, head)
    if not linked or not head or not repos or not all(_is_repo(r, entry) for r in repos):
        raise RebaseRefused(f"Build {req.card_id} did not record this Change, its Repository and its head")
    return _source_branch(req, entry, branch) if isinstance(branch, str) else None, head


def _update_of(row: Mapping[str, Any], req: RebaseRequest, entry: Mapping[str, Any]) -> Optional[HeadUpdate]:
    """``row`` as a sent update of this Change; a base-only one counts only for the Build it was recorded for."""
    raw = row.get("evidence")
    ev: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    if row["result"] not in FORGE_DECISIONS[row["decision"]] or ev.get("pushed") is not True \
            or ev.get("change_id") != req.change_id or not _is_repo(ev.get("repo") or row.get("repo_slug"), entry):
        return None
    if row["decision"] == "rebase_change" and (row["card_id"], row["workstream"]) != (req.card_id, req.workstream):
        return None
    return HeadUpdate(full_sha_or_none(ev.get("old_head_sha")), full_sha_or_none(ev.get("new_head_sha")),
                      row["result"] == "continuous")


UPDATE_DECISIONS = ("restack_change", "rebase_change")


def recorded_updates(req: RebaseRequest, entry: Mapping[str, Any],
                     recorded: Optional[Sequence[Mapping[str, Any]]] = None) -> list[HeadUpdate]:
    """Every sent update of the Change recorded for ``req``'s Build, oldest first. ``recorded``: the Trail rows a batch
    already read, in append order (``None``: read them)."""
    rows = [r for name in UPDATE_DECISIONS for r in (
        reversed(query_decisions_by_name(name)) if recorded is None else (x for x in recorded if x["decision"] == name))]
    found = (_update_of(r, req, entry) for r in sorted(rows, key=lambda r: str(r["ts"])))
    return [u for u in found if u is not None]


def _open_repairs(tasks: list[dict[str, Any]], runs: Mapping[str, Any], workstream: str, unit: Optional[str]
                  ) -> tuple[str, ...]:
    linked = without_replaced_attempts(linked_cards(resolve_kanban_db_path(None), tasks))
    receipts = query_decisions_in_append_order(MECHANICAL_VERIFY_DECISIONS, workstream=workstream)
    ledger = build_findings_ledger(linked, runs, receipts, unit=unit, restricted_names=None)
    return tuple(str(e["id"]) for e in ledger_groups(ledger)[GROUP_OPEN_CODE])


def load_provenance(req: RebaseRequest, entry: Mapping[str, Any]) -> Provenance:
    """The recorded start of ``req``; `RebaseRefused` unless ``card_id`` is the Unit's newest completed Build, it
    recorded this Change and ``expected_head_sha`` is its head or the end of the unbroken recorded updates from it."""
    try:
        status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(None), workstream=req.workstream)
        if status != "ok":
            raise RebaseRefused(f"the board cannot be read (kanban.db is {status})", blocked_by="state_unknown")
        card = next((t for t in tasks if str(t["id"]) == req.card_id), None)
        if card is None or card_phase(card) != "build":
            raise RebaseRefused("card_id is not a Build Card of this Workstream on the board")
        unit = parse_unit_slug(card.get("body"))
        build = newest_completed_build(unit_builds(tasks, unit), req.card_id)
        branch, built = _recorded_build(req, entry, build, list(runs.get(req.card_id) or []))
        head, verified = follow_updates(built, recorded_updates(req, entry))
        repairs = _open_repairs(tasks, runs, req.workstream, unit)
    except sqlite3.Error as exc:
        raise RebaseRefused(f"the board or the Decision Trail cannot be read ({exc})", blocked_by="state_unknown") from None
    if head != req.expected_head_sha:
        raise RebaseRefused(f"expected_head_sha is not the head recorded for Build {req.card_id} ({head}): the branch holds an "
                            "unrecorded edit or the request is stale; an edit goes through a normal Build Retry")
    return Provenance(unit, branch, head, verified, repairs)


REMOTE = "origin"


@dataclass(frozen=True)
class Target:
    """Every fact the update is bound to; read again just before the push and refused when any of it moved."""

    entry: Mapping[str, Any]
    forge: str
    cwd: Path
    source: Provenance
    branch: str
    base_branch: str
    base_sha: str


def _require_unheld(req: RebaseRequest, repo: str, gate: Mapping[str, Any]) -> None:
    held = live_source_refusal(req.workstream, repo, req.change_id, "rebasing", gate)
    if held is not None:
        raise RebaseRefused(held["error"], **{k: held[k] for k in ("blocked_by",) if k in held})


def read_target(req: RebaseRequest) -> Target:
    """The live, open, unstacked Change of ``req`` at the head its newest completed Build recorded (`RebaseRefused`)."""
    entry = get_repo(req.repo)
    forge = "" if entry is None else repo_forge_id(entry)
    if entry is None or forge not in ("github", "gitlab"):
        raise RebaseRefused("the Repository is not registered with a GitHub or GitLab forge")
    _require_unheld(req, str(entry["repo"]), {})
    cwd = entry_checkout(entry)
    if cwd is None:
        raise RebaseRefused("the Repository's local checkout is not registered or missing")
    source = load_provenance(req, entry)
    base_branch = validate_default_branch(entry.get("default_branch") or "main")
    gate = inspect_pr_gate(req.repo, req.change_id, check_trunk_drift=False, record_trail=False, source=None)
    _require_unheld(req, str(entry["repo"]), gate)
    live = gate.get("head_branch")
    recorded = live if live and stored_text(live) == source.branch else source.branch
    branch = validate_default_branch(require_target(
        gate, full_repo=str(entry["repo"]), default_branch=base_branch, expected_head=req.expected_head_sha,
        recorded_branch=recorded))
    base_sha = remote_branch_commit(cwd, REMOTE, base_branch)
    head_sha = remote_branch_commit(cwd, REMOTE, branch)
    if base_sha is None or head_sha != req.expected_head_sha:
        raise (RebaseUnreadable if None in (base_sha, head_sha) else RebaseRefused)("the remote's current base or Change branch could not be read at the expected head")
    return Target(entry, forge, cwd, source, branch, base_branch, base_sha)


def fetch_target(target: Target, head: str) -> None:
    fetched = [fetch_branch(target.cwd, REMOTE, b) for b in (target.base_branch, target.branch)]
    if not all(fetched) or not all(verify_commit(target.cwd, sha) for sha in (target.base_sha, head)):
        raise RebaseUnreadable("the base and the Change could not be fetched at their current commits; request again")
