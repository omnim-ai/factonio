"""Publish previews (Pure Core, zero I/O): the record of one Unit's reviews, its strict schema and every transition.

A `Review` has one slot (`Review.current`: the active attempt or the last settled one) and independent cleanup entries.
An attempt leaves the slot the moment it is retired, without its URL or artifact, so a newer review can start while the
old one is still owed a cleanup. Three pins keep actors apart:

- ``preview_id`` names one attempt and is never reused;
- ``version`` is what an owner saw: any visible change of that row spends it;
- ``job`` is the start or cleanup run in progress: a late or repeated report of any other run is refused.

Approval is judged on every transition against ``granted``, the command digests the Repository's owner approves now. A
preview is never a Verdict or publish consent. `config/preview_store.py` persists what `encode` returns.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, fields, replace
from types import MappingProxyType
from typing import Any, Collection, Mapping, NamedTuple, NoReturn, Optional

from ..foundation.validators import require_clean_str, validate_branch_field, validate_full_sha, validate_workstream_slug

SCHEMA = 1
IDLE = "idle"  # an empty slot: never the state of an attempt
STARTING, READY, FAILED, CLOSED = "starting", "ready", "failed", "closed"
CLEANING, CLEANUP_FAILED, CLEANUP_BLOCKED = "cleaning", "cleanup_failed", "cleanup_blocked"
SLOT_STATES = frozenset({STARTING, READY, FAILED, CLOSED})
CLEANUP_STATES = frozenset({CLEANING, CLEANUP_FAILED, CLEANUP_BLOCKED})
KINDS = frozenset({"live", "artifact"})
DISPLAYS = frozenset({"text", "image", "download"})
MAX_ERROR_BYTES = 4096
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
INTERRUPTED = "The preview job stopped before reporting a result."

START, RETRY, STOP, RETRY_CLEANUP, CLEAR = "start", "retry", "stop", "retry-cleanup", "clear"
REFUSALS: Mapping[str, str] = {
    "stale": "This preview changed. Refresh and try again.",
    "not_allowed": "This action is not available in the preview's current state.",
    "active": "A preview of this Unit is already running or ready.",
    "cleanup_pending": "This revision's previous preview must be cleaned up first.",
    "approval_missing": "The Repository commands this preview uses are not approved.",
    "confirmation_required": "Clear needs confirmation that the preview was cleaned up manually.",
}
_PREVIEW_ID_RE = re.compile(r"[0-9a-f]{32}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class PreviewRefused(Exception):
    """The transition is not allowed and nothing changed; ``code`` is a key of `REFUSALS`."""

    def __init__(self, code: str) -> None:
        super().__init__(REFUSALS[code])
        self.code = code


# --- record ------------------------------------------------------------------------------------------------------


def _require(ok: bool, field: str) -> None:
    if not ok:
        raise ValueError(f"preview {field} is invalid")


def _line(value: Any, field: str, limit: int = 1024) -> None:
    require_clean_str(value, field, non_empty=True)
    _require(value.isprintable() and value == value.strip() and len(value) <= limit, field)


def _match(pattern: re.Pattern[str], value: Any, field: str) -> None:
    _require(isinstance(value, str) and pattern.fullmatch(value) is not None, field)


def _int(value: Any, field: str, low: int, high: Optional[int] = None) -> None:
    _require(type(value) is int and value >= low and (high is None or value <= high), field)


def _choice(value: Any, allowed: Collection[str], field: str) -> None:
    _require(isinstance(value, str) and value in allowed, field)


def _error(value: Any, field: str) -> None:
    if value is not None:
        require_clean_str(value, field, non_empty=True)
        _require(len(value.encode("utf-8")) <= MAX_ERROR_BYTES, field)


@dataclass(frozen=True)
class UnitRef:
    """The stable identity of a reviewed Unit: registered Repository key, Workstream and Unit."""

    repo: str
    workstream: str
    unit: str

    def __post_init__(self) -> None:
        _line(self.repo, "repo")
        validate_workstream_slug(self.workstream)
        _line(self.unit, "unit")

    @property
    def key(self) -> tuple[str, str, str]:
        return self.repo, self.workstream, self.unit


@dataclass(frozen=True)
class Candidate:
    """The exact publish candidate under review. ``unit_key`` is the public key it was shown under, which can change:
    display data, never an identity. ``base`` is ``None`` when its verification recorded none."""

    unit_key: str
    build: str
    branch: str
    base: Optional[str]
    head_sha: str
    approval_digest: str
    kind: str

    def __post_init__(self) -> None:
        _line(self.unit_key, "unit_key")
        _line(self.build, "build")
        for field, name in (("branch", self.branch), ("base", self.base)):
            if name is not None or field == "branch":
                _line(name, field)
                validate_branch_field(name, field)
        _require(validate_full_sha(self.head_sha, "head_sha") == self.head_sha, "head_sha")
        _match(_SHA256_RE, self.approval_digest, "approval_digest")
        _choice(self.kind, KINDS, "kind")


@dataclass(frozen=True)
class Artifact:
    """The accepted file, relative to its preview's own data directory. ``identity`` is the ``(device, inode)`` a reader
    must find again of that directory, of each one below it on the way and of the file."""

    path: str
    display: str
    size_bytes: int
    sha256: str
    identity: tuple[tuple[int, int], ...]

    def __post_init__(self) -> None:
        _line(self.path, "artifact path")
        _require("\\" not in self.path and not {"", ".", ".."} & set(self.path.split("/")), "artifact path")
        _choice(self.display, DISPLAYS, "artifact display")
        _int(self.size_bytes, "artifact size", 0, MAX_ARTIFACT_BYTES)
        _match(_SHA256_RE, self.sha256, "artifact sha256")
        _require(isinstance(self.identity, tuple) and bool(self.identity), "artifact identity")
        for pair in self.identity:
            _require(isinstance(pair, tuple) and len(pair) == 2, "artifact identity")
            for number in pair:
                _int(number, "artifact identity", 0)


def _url(value: Any) -> None:
    """The stored shape only: which hosts and ports are safe is decided where the result is accepted and served."""
    _line(value, "url", 2048)
    _require(value.startswith(("https://", "http://")) and " " not in value, "url")


@dataclass(frozen=True)
class Attempt:
    """One preview. ``start_error`` on a cleanup entry means its start failed: once clean it offers a retry."""

    preview_id: str
    candidate: Candidate
    state: str
    version: int
    job: int
    port: Optional[int] = None
    url: Optional[str] = None
    artifact: Optional[Artifact] = None
    start_error: Optional[str] = None
    cleanup_error: Optional[str] = None

    def __post_init__(self) -> None:
        _match(_PREVIEW_ID_RE, self.preview_id, "preview_id")
        _choice(self.state, SLOT_STATES | CLEANUP_STATES, "state")
        _int(self.version, "version", 1)
        _int(self.job, "job", 1, self.version)
        if self.port is not None:
            _int(self.port, "port", 1, 65535)
        if self.url is not None:
            _url(self.url)
        _error(self.start_error, "start_error")
        _error(self.cleanup_error, "cleanup_error")
        shown = {"live": self.url, "artifact": self.artifact}
        _require({kind for kind, value in shown.items() if value is not None}
                 == ({self.candidate.kind} if self.state == READY else set()), "result")
        _require((self.start_error is not None) == (self.state == FAILED) or self.state in CLEANUP_STATES, "start_error")
        _require((self.cleanup_error is not None) == (self.state == CLEANUP_FAILED), "cleanup_error")


@dataclass(frozen=True)
class Review:
    """Every open preview fact of one Unit. ``generation`` grows on each stored change; ``slot_version`` is the version
    of the slot, empty or not, and what a start is pinned to."""

    ref: UnitRef
    generation: int = 0
    slot_version: int = 0
    current: Optional[Attempt] = None
    cleanup: tuple[Attempt, ...] = ()

    def __post_init__(self) -> None:
        _int(self.generation, "generation", 0)
        _int(self.slot_version, "slot_version", 0, self.generation)
        if self.current is not None:
            _require(self.current.state in SLOT_STATES and self.current.version == self.slot_version, "current")
        _require(all(a.state in CLEANUP_STATES and a.version <= self.generation for a in self.cleanup), "cleanup")
        ids = [a.preview_id for a in self.attempts]
        _require(len(set(ids)) == len(ids), "preview_id")

    @property
    def key(self) -> tuple[str, str, str]:
        return self.ref.key

    @property
    def attempts(self) -> tuple[Attempt, ...]:
        return (*((self.current,) if self.current else ()), *self.cleanup)

    @property
    def state(self) -> str:
        return self.current.state if self.current else IDLE

    def find(self, preview_id: Any) -> Optional[Attempt]:
        return next((a for a in self.attempts if a.preview_id == preview_id), None)


def encode(review: Review) -> dict[str, Any]:
    return {"schema": SCHEMA, **asdict(review), "cleanup": [asdict(a) for a in review.cleanup]}


def _build(cls: Any, raw: Any, **parsed: Any) -> Any:
    """``cls`` from an object with exactly its fields; ``parsed`` replaces the nested ones."""
    if not isinstance(raw, dict) or set(raw) != {f.name for f in fields(cls)}:
        raise ValueError("preview record has missing or unknown fields")
    return cls(**{**raw, **parsed})


def _artifact(raw: Any) -> Artifact:
    """An older record names only its file's ``device`` and ``inode``. That stays readable, so its preview can be stopped,
    but it is not the whole identity, so the file is never served."""
    if isinstance(raw, dict) and "identity" not in raw and {"device", "inode"} <= set(raw):
        raw = {**{k: v for k, v in raw.items() if k not in ("device", "inode")}, "identity": [[raw["device"], raw["inode"]]]}
    identity = raw.get("identity") if isinstance(raw, dict) else None
    if isinstance(identity, list):  # JSON has no tuples
        identity = tuple(tuple(pair) if isinstance(pair, list) else pair for pair in identity)
    return _build(Artifact, raw, identity=identity)


def _attempt(raw: Any) -> Attempt:
    if not isinstance(raw, dict):
        raise ValueError("preview attempt must be an object")
    artifact = raw.get("artifact")
    return _build(Attempt, raw, candidate=_build(Candidate, raw.get("candidate")),
                  artifact=None if artifact is None else _artifact(artifact))


def decode(raw: Any) -> Review:
    """The `Review` a stored object describes; ``ValueError`` for any other shape. Nothing is coerced or defaulted."""
    if not isinstance(raw, dict) or type(raw.get("schema")) is not int or raw["schema"] != SCHEMA:
        raise ValueError("preview record has an unsupported schema")
    body = {k: v for k, v in raw.items() if k != "schema"}
    current, cleanup = body.get("current"), body.get("cleanup")
    if not isinstance(cleanup, list):
        raise ValueError("preview cleanup must be a list")
    return _build(Review, body, ref=_build(UnitRef, body.get("ref")),
                  current=None if current is None else _attempt(current), cleanup=tuple(_attempt(a) for a in cleanup))


# --- rules -------------------------------------------------------------------------------------------------------


def same_revision(a: Candidate, b: Candidate) -> bool:
    return (a.branch, a.head_sha) == (b.branch, b.head_sha)


def approved(candidate: Candidate, granted: Collection[str]) -> bool:
    return candidate.approval_digest in granted


def _start_actions(review: Review, candidate: Candidate, granted: Collection[str]) -> dict[str, Optional[str]]:
    failed = review.current is not None and review.current.state == FAILED
    action = RETRY if failed and review.current and same_revision(review.current.candidate, candidate) else START
    if any(same_revision(a.candidate, candidate) for a in review.cleanup):
        return {action: "cleanup_pending"}
    return {action: None if approved(candidate, granted) else "approval_missing"}


def allowed_actions(review: Review, attempt: Optional[Attempt], candidate: Optional[Candidate],
                    granted: Collection[str]) -> dict[str, Optional[str]]:
    """The owner actions of one row (``attempt``, or ``None`` for an idle slot), each with the `REFUSALS` code that
    disables it now or ``None``. ``candidate`` is what the Unit would publish now, ``None`` when nothing."""
    state = attempt.state if attempt else IDLE
    if attempt is None or state in (FAILED, CLOSED):
        return {} if candidate is None else _start_actions(review, candidate, granted)
    if state in (STARTING, READY):
        return {STOP: None}
    if state == CLEANING:
        return {}
    retry = {RETRY_CLEANUP: None if approved(attempt.candidate, granted) else "approval_missing"}
    return {**retry, CLEAR: None} if state == CLEANUP_BLOCKED else retry


def shown_material(review: Review, preview_id: str, *, head_sha: str, granted: Collection[str]) -> Optional[Attempt]:
    """The ready attempt whose result may be served now: still current, for the live ``head_sha`` and approved."""
    a = review.current
    ok = (a is not None and a.state == READY and a.preview_id == preview_id and a.candidate.head_sha == head_sha
          and approved(a.candidate, granted))
    return a if ok else None


def _refuse(code: str) -> NoReturn:
    raise PreviewRefused(code)


def _pinned(review: Review, preview_id: str, version: int) -> Attempt:
    found = review.find(preview_id)
    if found is None or type(version) is not int or version != found.version:
        _refuse("stale")
    return found


def _allow(action: str, review: Review, attempt: Optional[Attempt], candidate: Optional[Candidate],
           granted: Collection[str]) -> None:
    offered = allowed_actions(review, attempt, candidate, granted)
    code = offered.get(action, "not_allowed")
    if code is not None:
        _refuse(code)


def _running(review: Review, preview_id: str, job: int, state: str) -> Attempt:
    """The attempt whose run ``job`` is still the one in progress; any other report is late or repeated."""
    found = review.find(preview_id)
    if found is None or found.state != state or type(job) is not int or found.job != job:
        _refuse("stale")
    return found


# --- moves -------------------------------------------------------------------------------------------------------


def _with_slot(review: Review, current: Optional[Attempt], cleanup: tuple[Attempt, ...]) -> Review:
    generation = review.generation + 1
    return replace(review, generation=generation, slot_version=generation, current=current, cleanup=cleanup)


def _without(review: Review, attempt: Attempt) -> tuple[Attempt, ...]:
    return tuple(a for a in review.cleanup if a.preview_id != attempt.preview_id)


def _owe_cleanup(review: Review, attempt: Attempt, state: str, *, start_error: Optional[str],
                 cleanup_error: Optional[str] = None) -> Review:
    """``attempt`` as a cleanup entry in ``state`` under a new run, its result gone."""
    generation = review.generation + 1
    entry = replace(attempt, state=state, version=generation, job=generation, url=None, artifact=None,
                    start_error=start_error, cleanup_error=cleanup_error)
    if review.current is not None and review.current.preview_id == attempt.preview_id:
        return _with_slot(review, None, (*review.cleanup, entry))
    return replace(review, generation=generation,
                   cleanup=tuple(entry if a.preview_id == entry.preview_id else a for a in review.cleanup))


def _cleaning_state(attempt: Attempt, granted: Collection[str], state: str = CLEANING) -> str:
    return state if approved(attempt.candidate, granted) else CLEANUP_BLOCKED


def settled(attempt: Attempt, version: int, *, start_error: Optional[str] = None) -> Attempt:
    """``attempt`` once nothing is owed for it: closed, or failed and retryable with its ``start_error``."""
    return replace(attempt, state=FAILED if start_error else CLOSED, version=version, url=None, artifact=None,
                   start_error=start_error, cleanup_error=None)


def _settle(review: Review, attempt: Attempt, *, start_error: Optional[str]) -> Review:
    """Nothing is owed for ``attempt`` any more. It takes the slot unless an active or retryable review holds it."""
    generation = review.generation + 1
    rest = _without(review, attempt)
    slot = review.current
    if slot is None or slot.state == CLOSED or slot.preview_id == attempt.preview_id:
        return _with_slot(review, settled(attempt, generation, start_error=start_error), rest)
    return replace(review, generation=generation, cleanup=rest)


def _begin(review: Review, candidate: Candidate, preview_id: str) -> Review:
    _require(review.find(preview_id) is None, "preview_id")
    generation = review.generation + 1
    return _with_slot(review, Attempt(preview_id, candidate, STARTING, generation, generation), review.cleanup)


# --- owner actions -----------------------------------------------------------------------------------------------


def start(review: Review, candidate: Candidate, *, version: int, preview_id: str, granted: Collection[str]) -> Review:
    """Begin ``preview_id``, a new id, for ``candidate``. Pinned to the slot, so of two starts one wins."""
    if type(version) is not int or version != review.slot_version:
        _refuse("stale")
    if review.state in (STARTING, READY):
        _refuse("active")
    _allow(START, review, review.current, candidate, granted)
    return _begin(review, candidate, preview_id)


def retry(review: Review, candidate: Candidate, *, failed_id: str, version: int, preview_id: str,
          granted: Collection[str]) -> Review:
    """Replace the failed attempt ``failed_id`` by a fresh one for the same revision, once its cleanup is settled."""
    failed = _pinned(review, failed_id, version)
    if failed.state in CLEANUP_STATES:
        _refuse("cleanup_pending")
    _allow(RETRY, review, failed, candidate, granted)
    return _begin(review, candidate, preview_id)


def stop(review: Review, preview_id: str, *, version: int, granted: Collection[str]) -> Review:
    found = _pinned(review, preview_id, version)
    _allow(STOP, review, found, None, granted)
    return retire(review, preview_id, granted=granted)


def retry_cleanup(review: Review, preview_id: str, *, version: int, granted: Collection[str]) -> Review:
    found = _pinned(review, preview_id, version)
    _allow(RETRY_CLEANUP, review, found, None, granted)
    return _owe_cleanup(review, found, CLEANING, start_error=found.start_error)


def clear(review: Review, preview_id: str, *, version: int, confirm: bool) -> Review:
    """Close a blocked entry because the owner says it was cleaned up by hand. It runs and approves nothing."""
    found = _pinned(review, preview_id, version)
    _allow(CLEAR, review, found, None, ())
    if confirm is not True:
        _refuse("confirmation_required")
    return _settle(review, found, start_error=None)


# --- lifecycle and approval --------------------------------------------------------------------------------------


def retire(review: Review, preview_id: str, *, granted: Collection[str]) -> Review:
    """End one attempt for good (publication, replacement, Archive, Done, Stop). An attempt that is already gone or
    ending leaves ``review`` as it is, so a repeated or late event never reaches another review."""
    found = review.find(preview_id)
    if found is None:
        return review
    if found.state in (STARTING, READY):
        return _owe_cleanup(review, found, _cleaning_state(found, granted), start_error=None)
    if found.state == FAILED:
        return _settle(review, found, start_error=None)
    if found.start_error is None:
        return review
    # The cleanup run in progress stays valid; only the retry it would have led to is withdrawn. A row waiting for the
    # owner looks the same without it, so the pins of a read that did not know of the retirement hold.
    generation = review.generation + 1
    kept = replace(found, version=generation if found.state == CLEANING else found.version, start_error=None)
    return replace(review, generation=generation,
                   cleanup=tuple(kept if a.preview_id == preview_id else a for a in review.cleanup))


def revoke(review: Review, *, granted: Collection[str]) -> Review:
    """Block every attempt that still owes a cleanup its approval no longer covers; the rest are untouched."""
    for a in review.attempts:
        if a.state not in (FAILED, CLOSED, CLEANUP_BLOCKED) and not approved(a.candidate, granted):
            review = _owe_cleanup(review, a, CLEANUP_BLOCKED, start_error=a.start_error)
    return review


class Verified(NamedTuple):
    """A verified revision and the Build that delivered it; ``branch`` is ``None`` when it was delivered as a Change."""

    build: str
    branch: Optional[str]
    head_sha: str


@dataclass(frozen=True)
class Lifecycle:
    """The durable facts that end a Unit's reviews. ``verified`` holds the Unit's verified deliveries and ``builds`` the
    creation order of the Cards on the board that was read; what is not known ends nothing. ``published`` holds every
    confirmed publication of the Repository and ``heads`` its live local branches. ``closed``: that board's Workstream
    is archived or done, which says nothing about a Build of another board."""

    closed: bool = False
    verified: Collection[Verified] = ()
    builds: Mapping[str, int] = MappingProxyType({})
    published: Collection[tuple[str, str]] = ()
    heads: Mapping[str, str] = MappingProxyType({})


def replaced(c: Candidate, facts: Lifecycle) -> bool:
    """Whether any of ``facts.verified`` is another revision that no older Build delivered: an older branch may be the
    only one that is verified now, and replaces nothing. The same Build names another revision only once it delivered
    again. A later return to the revision of ``c`` never undoes that."""
    at = facts.builds.get(c.build)
    return at is not None and any(
        facts.builds.get(new.build, -1) >= at and (new.head_sha != c.head_sha or new.branch not in (None, c.branch))
        for new in facts.verified)


def ended(review: Review, facts: Lifecycle) -> tuple[str, ...]:
    """The attempts whose review is over: its Workstream closed, its revision was published or a newer verified one
    replaced it, also on another branch. A branch that merely moved ends nothing, unless its new head was published."""
    def over(c: Candidate) -> bool:
        revision = (c.branch, c.head_sha)
        return (facts.closed and c.build in facts.builds or replaced(c, facts)
                or revision in facts.published or (c.branch, facts.heads.get(c.branch)) in facts.published)
    return tuple(a.preview_id for a in review.attempts if over(a.candidate))


def reconcile(review: Review, over: Collection[str], *, granted: Collection[str]) -> Review:
    """``review`` as the facts leave it: every one without approval blocked and every attempt in ``over`` retired. A read
    shows this without storing it; storing it later yields the same versions, so pins taken from that read hold. Blocking
    comes first, so a read that does not know ``over`` gives a blocked entry the same version."""
    review = revoke(review, granted=granted)
    for preview_id in over:
        review = retire(review, preview_id, granted=granted)
    return review


# --- job reports -------------------------------------------------------------------------------------------------


def bind_port(review: Review, preview_id: str, *, job: int, port: int) -> Review:
    """Record the start's port before anything uses it, so a cleanup after a crash still knows it. Not a visible
    change: the owner's Stop stays valid."""
    found = _running(review, preview_id, job, STARTING)
    if found.port is not None:
        _refuse("not_allowed")
    _require(port is not None, "port")
    return replace(review, generation=review.generation + 1, current=replace(found, port=port))


def complete(review: Review, preview_id: str, *, job: int, granted: Collection[str], url: Optional[str] = None,
             artifact: Optional[Artifact] = None) -> Review:
    """Publish the start's one result, of the recipe's kind; without approval it is dropped and cleanup is blocked."""
    found = _running(review, preview_id, job, STARTING)
    if not approved(found.candidate, granted):
        return retire(review, preview_id, granted=granted)
    ready = replace(found, state=READY, version=review.generation + 1, url=url, artifact=artifact)
    return _with_slot(review, ready, review.cleanup)


def fail_start(review: Review, preview_id: str, *, job: int, error: str, granted: Collection[str]) -> Review:
    """The start failed with a redacted ``error``: its partial effects are cleaned up before a retry is offered."""
    found = _running(review, preview_id, job, STARTING)
    _require(error is not None, "start_error")
    return _owe_cleanup(review, found, _cleaning_state(found, granted), start_error=error)


def finish_cleanup(review: Review, preview_id: str, *, job: int, error: Optional[str],
                   granted: Collection[str]) -> Review:
    """The cleanup run ended, with a redacted ``error`` when it failed."""
    found = _running(review, preview_id, job, CLEANING)
    if error is None:
        return _settle(review, found, start_error=found.start_error)
    state = _cleaning_state(found, granted, CLEANUP_FAILED)
    return _owe_cleanup(review, found, state, start_error=found.start_error,
                        cleanup_error=error if state == CLEANUP_FAILED else None)


def recover(review: Review, preview_id: str, *, job: int, granted: Collection[str]) -> Review:
    """The run ``job`` is proven dead without a report, so its effects are unknown: nothing is replayed or shown, and the
    owner is offered a cleanup. Only the caller can prove that; the record alone never does."""
    found = review.find(preview_id)
    found = _running(review, preview_id, job, STARTING if found and found.state == STARTING else CLEANING)
    state = _cleaning_state(found, granted, CLEANUP_FAILED)
    return _owe_cleanup(review, found, state,
                        start_error=INTERRUPTED if found.state == STARTING else found.start_error,
                        cleanup_error=INTERRUPTED if state == CLEANUP_FAILED else None)
