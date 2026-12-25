"""The served rows of publish previews (#473): one per Unit slot and one per outstanding cleanup, each with the exact pinned
actions the owner has now (pure). `verification.preview` decides states and actions; this names and pins them.
"""

from __future__ import annotations

import hashlib
import json
from typing import Collection, Mapping, NamedTuple, Optional, Sequence, TypedDict

from ..verification import preview
from ..verification.preview import Attempt, Candidate, Review
from ..verification.preview_material import MaterialRefused, live_url, private_markers

MOVED = "The branch is no longer at this revision, so its preview is hidden."
UNCONFIRMED = "Factonio could not confirm the branch's revision, so this preview is hidden."
UNVERIFIED = "This revision is not locally verified any more, so its preview is hidden."
NOT_WAITING = "This Repository does not wait for the owner to publish any more, so its preview is hidden."
SPECIALIST = "A required specialist review blocks this revision, so its preview is hidden."
UNSAFE = "The preview's address can no longer be shown safely."
BLOCKED = ("Cleanup did not run because the Repository commands of this preview are not approved. Restore that approval "
           "and retry the cleanup, or clean up by hand and clear this record.")
_LABELS: Mapping[str, str] = {preview.START: "Start preview", preview.RETRY: "Retry preview", preview.STOP: "Stop preview",
                              preview.RETRY_CLEANUP: "Retry cleanup", preview.CLEAR: "Clear"}


class PreviewAction(TypedDict):
    kind: str
    label: str
    enabled: bool
    disabled_reason: Optional[str]
    endpoint: str
    pins: dict[str, Optional[str]]
    confirmation: str  # "manual_cleanup" for Clear, else "none"


class PreviewArtifact(TypedDict):
    endpoint: str
    display: str
    size_bytes: int


class PreviewRow(TypedDict):
    repo: str
    workstream: str
    unit_key: str
    branch: str
    head_sha: str
    kind: str
    state: str
    version: str
    preview_id: Optional[str]
    error: Optional[str]
    url: Optional[str]
    artifact: Optional[PreviewArtifact]
    actions: list[PreviewAction]


class Offer(NamedTuple):
    """The revision a Unit would publish now; ``hold`` is why no review of it may start, else ``None``."""

    candidate: Candidate
    hold: Optional[str]


class Reader(NamedTuple):
    """What a row is judged against: the ``granted`` digests, the live local ``heads`` (``None`` when Git cannot tell), the
    private host ``roots`` and why the ready revision is ``withheld``: hidden until someone found that it is not."""

    granted: Collection[str]
    heads: Optional[Mapping[str, str]]
    roots: Sequence[str]
    withheld: Optional[str] = UNCONFIRMED


def _version(review: Review, attempt: Optional[Attempt], candidate: Candidate, offered: Mapping[str, Optional[str]]) -> str:
    """Opaque: spent by any visible change of the row and of what the owner may do with it."""
    facts = [review.key, attempt.preview_id if attempt else None, attempt.state if attempt else preview.IDLE,
             attempt.version if attempt else review.slot_version, candidate.branch, candidate.head_sha,
             candidate.approval_digest, sorted(offered.items())]
    return hashlib.sha256(json.dumps(facts).encode("ascii")).hexdigest()[:32]


def _disabled_reason(code: str, review: Review, candidate: Candidate) -> str:
    if code != "approval_missing":
        return preview.REFUSALS.get(code, code)  # else the Offer's own hold
    return (f"The Repository commands of this preview are not approved. Run `hermes factonio harness approve "
            f"{review.ref.repo} --ref {candidate.head_sha}`, then refresh.")


def _result(attempt: Attempt, reader: Reader) -> tuple[Optional[str], Optional[PreviewArtifact], Optional[str]]:
    """``(url, artifact, why a ready result is hidden)``."""
    if reader.heads is None:
        return None, None, UNCONFIRMED
    if reader.heads.get(attempt.candidate.branch) != attempt.candidate.head_sha:
        return None, None, MOVED
    if reader.withheld is not None:
        return None, None, reader.withheld
    if attempt.artifact is not None:
        endpoint = f"/v2/previews/{attempt.preview_id}/artifact"
        return None, {"endpoint": endpoint, "display": attempt.artifact.display,
                      "size_bytes": attempt.artifact.size_bytes}, None
    try:
        return live_url(attempt.url or "", port=attempt.port or 0, markers=private_markers(reader.roots)), None, None
    except MaterialRefused:
        return None, None, UNSAFE


def _error(attempt: Attempt) -> Optional[str]:
    if attempt.state == preview.CLEANUP_BLOCKED:
        return BLOCKED  # the record keeps no reason of its own: only a missing approval blocks a cleanup
    return attempt.cleanup_error or attempt.start_error


def _row(review: Review, attempt: Optional[Attempt], offer: Optional[Offer], reader: Reader) -> PreviewRow:
    candidate = attempt.candidate if attempt else offer.candidate if offer else None
    assert candidate is not None  # an empty slot is only ever served for an offer
    offered = preview.allowed_actions(review, attempt, offer.candidate if offer else None, reader.granted)
    if offer is not None and offer.hold is not None:
        offered = {a: offer.hold if a in (preview.START, preview.RETRY) else code for a, code in offered.items()}
    version = _version(review, attempt, candidate, offered)
    url, artifact, hidden = _result(attempt, reader) if attempt and attempt.state == preview.READY else (None, None, None)
    preview_id = attempt.preview_id if attempt else None
    actions: list[PreviewAction] = [{
        "kind": kind, "enabled": code is None,
        "label": "Prepare artifact" if kind == preview.START and candidate.kind == "artifact" else _LABELS[kind],
        "disabled_reason": None if code is None else _disabled_reason(code, review, candidate),
        "endpoint": f"/v2/previews/{kind}",
        "pins": {"workstream": review.ref.workstream, "unit_key": candidate.unit_key,
                 "expected_head_sha": candidate.head_sha, "version": version,
                 "preview_id": None if kind == preview.START else preview_id},
        "confirmation": "manual_cleanup" if kind == preview.CLEAR else "none"} for kind, code in offered.items()]
    return {"repo": review.ref.repo, "workstream": review.ref.workstream, "unit_key": candidate.unit_key,
            "branch": candidate.branch, "head_sha": candidate.head_sha, "kind": candidate.kind,
            "state": attempt.state if attempt else preview.IDLE, "version": version, "preview_id": preview_id,
            "error": hidden or (_error(attempt) if attempt else None), "url": url, "artifact": artifact,
            "actions": actions}


def attempt_row(review: Review, attempt: Attempt, reader: Reader, offer: Optional[Offer] = None) -> PreviewRow:
    return _row(review, attempt, offer, reader)


def cleanup_rows(review: Review, reader: Reader) -> list[PreviewRow]:
    """Every cleanup still owed, oldest first, under the identity its review was started with."""
    return [_row(review, a, None, reader) for a in review.cleanup]


def unit_rows(review: Review, offer: Optional[Offer], reader: Reader) -> list[PreviewRow]:
    """The Unit's slot, then its `cleanup_rows`. The slot shows its attempt while that is active or of the offered
    revision, else a fresh start; none while an older preview of that very revision still needs its cleanup first."""
    current, rows = review.current, []
    if current is not None and (offer is None or current.state in (preview.STARTING, preview.READY)
                                or preview.same_revision(current.candidate, offer.candidate)):
        rows = [_row(review, current, offer, reader)]
    elif offer is not None and not any(preview.same_revision(a.candidate, offer.candidate) for a in review.cleanup):
        rows = [_row(review, None, offer, reader)]
    return [*rows, *cleanup_rows(review, reader)]
