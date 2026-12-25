"""Whether a revision may be under review before publishing (#473): the live branch, recorded publications and the exact
local verification that Publish itself checks. Read-only, and never publish consent: that rule is left out here.
"""

from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Iterable, Mapping, NamedTuple, Optional

from ..config.config import list_repos, registered_entry, resolve_publish_policy
from ..foundation.git_cli import NO_LAZY_FETCH, clean_git_env, run_git_ro
from ..foundation.validators import is_local_only_entry
from ..projections.preview_rows import NOT_WAITING, SPECIALIST, UNCONFIRMED, UNVERIFIED
from ..repos import local_publish_decision
from ..repos.preview_recipe import registered_checkout
from ..trail import query_decisions_in_append_order
from ..verification.preview import Candidate, UnitRef

NOT_ON_REQUEST = "This Repository does not wait for the owner to publish a verified branch."
PUBLISHED = "This revision is already published."
BLOCKED_BY_SPECIALIST = "A required specialist review blocks this revision."
UNKNOWN = "Factonio could not confirm that this revision can still be published."
# `land_gate.PUBLISH_CHECKS` -> what the owner reads: the gate's own reasons may name Cards and stores.
_REASONS: Mapping[str, str] = {
    "head_drift": "The branch is no longer at this revision.",
    "local_verification": "This revision is not locally verified against its base branch.",
    "specialist_review": BLOCKED_BY_SPECIALIST,
}


class Proof(NamedTuple):
    """Whether an exact revision passed verification against ``base``, and whether its required specialist reviews are
    clear (`preview_evidence`)."""

    verified: bool
    cleared: bool
    base: Optional[str]


def publishes_on_request(entry: Optional[Mapping[str, Any]]) -> bool:
    """Whether a verified local branch of this Repository waits for the owner's Publish (``publish_policy: ask`` on a
    Repository that has a remote)."""
    try:
        return entry is not None and not is_local_only_entry(entry) and resolve_publish_policy(repo=entry) == "ask"
    except ValueError:
        return False


def live_heads(checkout: Optional[Path], branches: Iterable[str]) -> Optional[dict[str, str]]:
    """``{branch: head}`` of those local ``branches`` that exist now, from one Git call; ``None`` when Git cannot tell."""
    names = sorted({f"refs/heads/{b}" for b in branches})
    if not names:
        return {}
    if checkout is None:
        return None
    try:
        proc = run_git_ro(["for-each-ref", "--format=%(refname)%00%(objectname)", "--", *names], cwd=checkout,
                          env={**clean_git_env(), **NO_LAZY_FETCH})
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if proc.returncode != 0:
        return None
    rows = [line.split("\0") for line in proc.stdout.splitlines()]
    return {row[0].removeprefix("refs/heads/"): row[1] for row in rows if len(row) == 2 and row[0] in names}


def published_revisions(rows: Optional[Iterable[Mapping[str, Any]]] = None) -> dict[str, frozenset[tuple[str, str]]]:
    """``{lowercase Repository: {(branch, head_sha), ...}}`` of every confirmed publication, whichever Workstream it
    named, if any, among the Trail ``rows`` already read (``None``: read them). `sqlite3.Error` / `OSError` when the Trail
    cannot be read."""
    found: dict[str, set[tuple[str, str]]] = {}
    for row in query_decisions_in_append_order(("publish_change",), workstream=None) if rows is None else rows:
        ev = row["evidence"]
        if row["decision"] == "publish_change" and row["result"] == "published" and isinstance(ev, Mapping):
            revision = (str(ev.get("branch") or ""), str(ev.get("head_sha") or "").lower())
            found.setdefault(str(ev.get("repo") or "").lower(), set()).add(revision)
    return {repo: frozenset(revisions) for repo, revisions in found.items()}


def withheld(entry: Optional[Mapping[str, Any]], proof: Optional[Proof]) -> Optional[str]:
    """Why a ready result is hidden now, or ``None``. ``proof`` judges its exact revision, whether or not its Unit still
    offers it for publishing: a later Verify round or another ``publish_policy`` clears no review."""
    if entry is None or proof is None:
        return UNCONFIRMED
    if not proof.cleared:
        return SPECIALIST
    if not proof.verified:
        return UNVERIFIED
    return None if publishes_on_request(entry) else NOT_WAITING


def target_refusal(ref: UnitRef, candidate: Candidate) -> Optional[str]:
    """Why ``candidate`` may not be reviewed now, or ``None``. Asked before a start and again before its result is
    shown. `UNKNOWN` when a store or Git cannot answer."""
    try:
        entry = registered_entry(list_repos(), ref.repo.lower())
        if entry is None or not publishes_on_request(entry):
            return NOT_ON_REQUEST
        repo, branch, sha = str(entry["repo"]), candidate.branch, candidate.head_sha
        if (branch, sha) in published_revisions().get(repo.lower(), ()):
            return PUBLISHED
        checkout = registered_checkout(ref)
        heads = live_heads(checkout[0] if checkout else None, [branch])
        if heads is None:
            return UNKNOWN
        decision = local_publish_decision(  # consent is Publish's own question, so it is answered away here
            repo, branch, sha, live_head=heads.get(branch), target_base=candidate.base, workstream=ref.workstream,
            consent={"publish_policy": "auto", "approval": "none"})[0]
    except (sqlite3.Error, OSError, ValueError, subprocess.SubprocessError):
        return UNKNOWN
    return None if decision.allowed else _REASONS.get(decision.check, UNKNOWN)
