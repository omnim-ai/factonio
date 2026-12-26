"""The owner's review of a Publish request in a preview (#473): what may be started or shown now, and the owner's choice.

A request is a Unit whose Publish the Workstream view offers (`projections.workstream_actions`) and that waits only for
the owner's consent under ``ask``. Nothing here gives that consent or records a Verdict. Every call resolves the request
and settles missed ends (`repos.preview_lifecycle`) again, and a choice must repeat the exact pins it was offered with:
one that no longer matches is refused, never applied to what is current. A pause or an unconfirmed base only holds back a
new start; a moved branch, a lost grant or unreadable evidence also withholds the result. Stop and cleanup need no
request. Backend only: no CLI, API or UI calls this yet.
"""

from __future__ import annotations

import subprocess
from dataclasses import asdict
from typing import Any, Mapping, NamedTuple, NoReturn, Optional

from ..config.config import in_worker_context, list_repos, resolve_publish_policy
from ..foundation.store_kanban import load_runs_by_task, open_board_ro
from ..projections.preview_served import ServedArtifact, serve_recorded
from ..projections.watermark import StoreUnavailableError, host_roots
from ..repos import (
    UNCERTAIN, awaits_publish_consent, delivery_run, last_decision, preview_host as host, publish_hold, review_ended, settle,
)
from ..repos.build_records import recorded_preview_hint
from ..repos.forge import entry_checkout
from ..repos.git_ops import verify_commit
from ..repos.preview_recipe import committed_recipe, granted_digests
from ..repos.preview_run import STORE
from ..verification import preview
from ..verification.panel import parse_unit_slug
from ..verification.preview import Attempt, Candidate, PreviewRefused, Review, UnitRef
from ..verification.preview_material import MaterialRefused, live_url, private_markers
from .pause_owner import facade  # its other reader of the Workstream view

OWNER_ONLY = "Previews are owner-only and refused in the factonio worker profile and Kanban worker runs."
_UNREADABLE = (*UNCERTAIN, StoreUnavailableError, subprocess.SubprocessError)


class PreviewUnavailable(Exception):
    """What a preview rests on cannot be established now, so nothing was started or shown. The text names no path."""

    def __init__(self) -> None:
        super().__init__("The preview state could not be read. Try again.")


class Request(NamedTuple):
    ref: UnitRef
    candidate: Candidate
    hint: Optional[str]
    held: Optional[str]  # why nothing new may start now; what is already shown stays


class Material(NamedTuple):
    """The one result of a ready review: its checked ``url`` or its served ``artifact``."""

    url: Optional[str] = None
    artifact: Optional[ServedArtifact] = None


def _require_owner(plugin_ctx: Any) -> None:
    if in_worker_context(plugin_ctx):
        raise PermissionError(OWNER_ONLY)


# --- the request -------------------------------------------------------------------------------------------------


def _build_facts(card_id: str) -> tuple[Optional[str], list[dict[str, Any]]]:
    """``(stable Unit, runs)`` of a Build Card."""
    with open_board_ro() as conn:
        row = conn.execute("SELECT body FROM tasks WHERE id = ?", (card_id,)).fetchone()
        return (parse_unit_slug(row["body"]) if row else None), load_runs_by_task(conn, [card_id]).get(card_id, [])


def _request(workstream: str, unit_key: str, offer: Mapping[str, Any]) -> Optional[Request]:
    """The request behind one offered Publish action, ``None`` when it has no preview: not under ``ask``, a Card without
    a stable Unit, a revision that is no longer the branch tip or publishable, no recipe, or a review already over."""
    pins = offer["pins"]
    branch, sha, base, build = (pins[k] for k in ("branch", "expected_head_sha", "base_branch", "card_id"))
    entry = facade().get_repo(pins["repo"])
    checkout = entry_checkout(entry)
    if entry is None or checkout is None or base is None or build is None or resolve_publish_policy(repo=entry) != "ask":
        return None
    unit, runs = _build_facts(build)
    run = delivery_run(build, sha)
    if unit is None or run is None:
        return None
    head = (verify_commit(checkout, f"refs/heads/{branch}") or "").lower()
    if not awaits_publish_consent(str(entry["repo"]), branch, sha, base, workstream, head=head):
        return None
    try:
        recipe = committed_recipe(checkout, sha)
    except ValueError:  # an invalid committed harness declares no recipe and must not hide other Units
        recipe = None
    if recipe is None:
        return None
    ref = UnitRef(str(entry["slug"]), workstream, unit)
    candidate = Candidate(unit_key, build, branch, base, sha, recipe.digest, recipe.recipe["kind"], run, last_decision(ref))
    if review_ended(ref, candidate):
        return None
    return Request(ref, candidate, recorded_preview_hint(runs, branch=branch, head_sha=sha),
                   offer["disabled_reason"] or publish_hold(str(entry["repo"]), branch, workstream))


def _requests(workstream: str) -> dict[UnitRef, Request]:
    """Every live request of ``workstream``; of two branches of one Unit, the later delivery."""
    found: dict[UnitRef, Request] = {}
    for detail, _attention in facade().load_views(only=workstream):
        for unit in detail["units"]:
            for offer in unit["actions"]:
                request = _request(workstream, str(unit["key"]), offer) if offer["kind"] == "publish_change" else None
                if request is None:
                    continue
                other = found.get(request.ref)
                if other is None or (other.candidate.run or 0) < (request.candidate.run or 0):
                    found[request.ref] = request
    return found


# --- what the owner sees -----------------------------------------------------------------------------------------


def _shown(review: Review, preview_id: str, request: Optional[Request]) -> Optional[Attempt]:
    if request is None:
        return None
    found = preview.shown_material(review, preview_id, head_sha=request.candidate.head_sha,
                                   granted=granted_digests(review.ref))
    return found if found and preview.same_request(found.candidate, request.candidate) else None


def _row(review: Review, attempt: Optional[Attempt], request: Optional[Request]) -> dict[str, Any]:
    offered = preview.allowed_actions(review, attempt, request.candidate if request else None, granted_digests(review.ref))
    begins = (preview.START, preview.RETRY)
    pins = {"repo": review.ref.repo, "workstream": review.ref.workstream, "unit": review.ref.unit,
            "preview_id": attempt.preview_id if attempt else None,
            "version": attempt.version if attempt else review.slot_version}
    return {
        "state": attempt.state if attempt else preview.IDLE, "preview_id": pins["preview_id"],
        "head_sha": attempt.candidate.head_sha if attempt else None,
        "available": attempt is not None and _shown(review, attempt.preview_id, request) is not None,
        "start_error": attempt.start_error if attempt else None,
        "cleanup_error": attempt.cleanup_error if attempt else None,
        "actions": [{
            "action": action, "disabled_reason": request.held if request and request.held and action in begins
            else preview.REFUSALS[code] if code else None,
            "pins": {**pins, "candidate": asdict(request.candidate) if request and action in begins else None},
        } for action, code in offered.items()]}


def _view(review: Review, request: Optional[Request]) -> dict[str, Any]:
    """The safe state of one Unit's previews. It holds no URL, path or command; `open_material` serves the result."""
    return {"repo": review.ref.repo, "workstream": review.ref.workstream, "unit": review.ref.unit,
            **_row(review, review.current, request), "cleanup": [_row(review, a, request) for a in review.cleanup]}


def read_previews(workstream: str, *, plugin_ctx: Any = None) -> list[dict[str, Any]]:
    """The state and pinned actions of every Unit of ``workstream`` with a live request or a recorded preview."""
    _require_owner(plugin_ctx)
    try:
        reviews = {r.ref: settle(r) for r in STORE.read_all() if r.ref.workstream == workstream}
        requests = _requests(workstream)
        refs = sorted({*reviews, *requests}, key=lambda ref: ref.key)
        return [_view(reviews.get(ref) or Review(ref), requests.get(ref)) for ref in refs]
    except _UNREADABLE:
        raise PreviewUnavailable() from None


def open_material(ref: UnitRef, preview_id: str, *, plugin_ctx: Any = None) -> Optional[Material]:
    """The result of ``preview_id``, checked again for this one access; ``None`` when it may not be shown now."""
    _require_owner(plugin_ctx)
    try:
        review = STORE.read(ref.key)
        found = _shown(settle(review), preview_id, _requests(ref.workstream).get(ref)) if review else None
        return None if found is None else _material(found)
    except MaterialRefused:
        return None
    except _UNREADABLE:
        raise PreviewUnavailable() from None


def _material(attempt: Attempt) -> Material:
    roots = host_roots(list_repos())
    if attempt.url is not None and attempt.port is not None:
        return Material(url=live_url(attempt.url, port=attempt.port, markers=private_markers(roots)))
    if attempt.artifact is None:
        raise MaterialRefused("The preview has no result.")
    return Material(artifact=serve_recorded(*host.material_paths(attempt.preview_id), attempt.artifact, roots=roots))


# --- the owner's choice ------------------------------------------------------------------------------------------


def _stale() -> NoReturn:
    raise PreviewRefused("stale")


def _begin(action: str, ref: UnitRef, pins: Mapping[str, Any]) -> Review:
    review = STORE.read(ref.key)
    if review is not None:
        settle(review)
    request = _requests(ref.workstream).get(ref)
    if request is None or pins.get("candidate") != asdict(request.candidate):
        _stale()
    if request.held:
        raise PreviewRefused("not_allowed")
    if action == preview.START:
        return host.start_preview(ref, request.candidate, version=pins["version"], hint=request.hint)
    return host.retry_preview(ref, request.candidate, failed_id=pins["preview_id"], version=pins["version"],
                              hint=request.hint)


def choose(action: str, pins: Mapping[str, Any], *, confirm: bool = False, plugin_ctx: Any = None) -> None:
    """Apply the owner's ``action`` with the exact ``pins`` `read_previews` offered it with. `PreviewRefused` when they
    are stale or the action is not available, `PreviewUnavailable` when that cannot be established: nothing started."""
    _require_owner(plugin_ctx)
    if {"repo", "workstream", "unit", "preview_id", "version"} - pins.keys():
        _stale()
    preview_id, version = pins["preview_id"], pins["version"]
    try:
        ref = UnitRef(pins["repo"], pins["workstream"], pins["unit"])
        if action in (preview.START, preview.RETRY):
            _begin(action, ref, pins)
        elif action == preview.STOP:
            host.stop_preview(ref, preview_id, version=version)
        elif action == preview.RETRY_CLEANUP:
            host.retry_preview_cleanup(ref, preview_id, version=version)
        elif action == preview.CLEAR:
            host.clear_preview(ref, preview_id, version=version, confirm=confirm)
        else:
            raise PreviewRefused("not_allowed")
    except _UNREADABLE:
        raise PreviewUnavailable() from None
