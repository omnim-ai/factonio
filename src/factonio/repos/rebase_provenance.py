"""Which head a base-only Change update may start from: the Unit's newest completed Build on the board, the updates the
Decision Trail recorded since, and the repairs the Unit still owes. Reads only."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from ..foundation.store_kanban import open_kanban_ro, query_workstream_cards, resolve_kanban_db_path
from ..foundation.validators import full_sha_or_none
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS
from ..metrics import load_card_parents
from ..trail import query_decisions_by_name, query_decisions_in_append_order
from ..trail.countersign import active_publications
from ..verification.findings_ledger import GROUP_OPEN_CODE, build_findings_ledger, ledger_groups, unit_builds
from ..verification.panel import parse_unit_slug
from ..verification.pause import FORGE_DECISIONS, card_phase
from .build_records import readable_handoffs, recorded_target
from .rebase_core import HeadUpdate, RebaseRefused, RebaseRequest, follow_updates, newest_completed_build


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
    return branch if isinstance(branch, str) else None, head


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


def _updates(req: RebaseRequest, entry: Mapping[str, Any]) -> list[HeadUpdate]:
    rows = [r for name in ("restack_change", "rebase_change") for r in reversed(query_decisions_by_name(name))]
    found = (_update_of(r, req, entry) for r in sorted(rows, key=lambda r: str(r["ts"])))
    return [u for u in found if u is not None]


def _open_repairs(tasks: list[dict[str, Any]], runs: Mapping[str, Any], workstream: str, unit: Optional[str]
                  ) -> tuple[str, ...]:
    conn = open_kanban_ro(resolve_kanban_db_path(None), strict=True)
    if conn is None:
        raise RebaseRefused("kanban.db is missing; the Unit's findings cannot be read")
    with closing(conn):
        parents = load_card_parents(conn, [t["id"] for t in tasks], strict=True)
    linked = [{**t, "parents": parents.get(str(t["id"]), [])} for t in tasks]
    receipts = query_decisions_in_append_order(MECHANICAL_VERIFY_DECISIONS, workstream=workstream)
    ledger = build_findings_ledger(linked, runs, receipts, unit=unit, restricted_names=None)
    return tuple(str(e["id"]) for e in ledger_groups(ledger)[GROUP_OPEN_CODE])


def load_provenance(req: RebaseRequest, entry: Mapping[str, Any]) -> Provenance:
    """The recorded start of ``req``; `RebaseRefused` unless ``card_id`` is the Unit's newest completed Build, it
    recorded this Change and ``expected_head_sha`` is its head or the end of the unbroken recorded updates from it."""
    try:
        status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(None), workstream=req.workstream)
        card = next((t for t in tasks if str(t["id"]) == req.card_id), None)
        if status != "ok" or card is None or card_phase(card) != "build":
            raise RebaseRefused("card_id is not a Build Card of this Workstream on the board")
        unit = parse_unit_slug(card.get("body"))
        build = newest_completed_build(unit_builds(tasks, unit), req.card_id)
        branch, built = _recorded_build(req, entry, build, list(runs.get(req.card_id) or []))
        head, verified = follow_updates(built, _updates(req, entry))
        repairs = _open_repairs(tasks, runs, req.workstream, unit)
    except sqlite3.Error as exc:
        raise RebaseRefused(f"the board or the Decision Trail cannot be read ({exc})", blocked_by="state_unknown") from None
    if head != req.expected_head_sha:
        raise RebaseRefused(f"expected_head_sha is not the head recorded for Build {req.card_id} ({head}): the branch holds an "
                            "unrecorded edit or the request is stale; an edit goes through a normal Build Retry")
    return Provenance(unit, branch, head, verified, repairs)
