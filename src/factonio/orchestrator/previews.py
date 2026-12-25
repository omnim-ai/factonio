"""Publish previews for the owner's surfaces (#473): the reads, the pinned actions, the artifact read and the reconciler that
the CLI and the Dashboard share. Neither adapter decides a transition.

A read changes no record: it shows every record as the durable facts leave it (`verification.preview.reconcile`), and an
action or `reconcile` stores exactly that before anything else. A preview is never a Verdict or publish consent.
"""

from __future__ import annotations

import sqlite3
import sys
import threading
from contextlib import contextmanager, nullcontext, suppress
from types import MappingProxyType, ModuleType
from typing import Any, Callable, Collection, ContextManager, Iterable, Iterator, Mapping, NamedTuple, NoReturn, Optional

from ..config.config import in_worker_context, list_repos
from ..config.preview_store import PreviewStoreUnavailable
from ..foundation.shared_reads import StoreChangedError
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, load_runs_by_task, read_snapshot
from ..foundation.validators import validate_full_sha, validate_workstream_slug
from ..projections import publish_bases
from ..projections.preview_rows import (
    Offer, PreviewRow, Reader, attempt_row, cleanup_rows, unit_rows,
)
from ..projections.preview_served import ServedArtifact, serve_artifact
from ..projections.watermark import StoreUnavailableError, host_roots, open_kanban, open_trail
from ..repos import preview_host as host
from ..repos.build_records import recorded_preview_hint
from ..repos.pause_gate import forge_pause_refusal
from ..repos.preview_files import recorded_artifact
from ..repos.preview_recipe import committed_recipe, granted_digests, registered_checkout
from ..repos.publish_rules import MISSING, unavailable_reason
from ..trail import read_trail_snapshot
from ..verification import preview
from ..verification.preview import Candidate, Lifecycle, Review, UnitRef
from ..verification.preview_material import MaterialRefused
from .preview_evidence import Evidence, read_evidence
from .preview_target import (
    BLOCKED_BY_SPECIALIST, UNKNOWN, live_heads, published_revisions, publishes_on_request, target_refusal, withheld,
)

ACTIONS = (preview.START, preview.RETRY, preview.STOP, preview.RETRY_CLEANUP, preview.CLEAR)
OWNER_ONLY = "Publish previews are owner-only: a worker cannot change them."
UNAVAILABLE = "The preview state is unavailable."
PAUSED = "The Workstream is paused, or its state cannot be confirmed. A current preview stays available."
INTEGRATION = "This Workstream delivers through an integration branch, which cannot be published yet."
NOT_FOUND = "No such preview."
_CLOSED = (preview.CLOSED,)
READ_ATTEMPTS = 3


def facade() -> ModuleType:
    """`common.facade`, without making every other phase's shared module less stable than what it depends on."""
    return sys.modules[__name__.rpartition(".")[0]]


class PreviewError(Exception):
    """A refusal both surfaces can show as is: a stable ``code`` and a message without paths or internals."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code  # forbidden, invalid_request, not_found, conflict or store_unavailable


def _conflict(message: str = preview.REFUSALS["stale"]) -> NoReturn:
    raise PreviewError("conflict", message)


@contextmanager
def _stores() -> Iterator[None]:
    """What the core refuses is a conflict; a store or host that cannot be read or written is unavailable."""
    try:
        yield
    except preview.PreviewRefused as exc:
        raise PreviewError("conflict", str(exc)) from None
    except (PreviewStoreUnavailable, StoreUnavailableError, StoreChangedError, sqlite3.Error, OSError, ValueError):
        raise PreviewError("store_unavailable", UNAVAILABLE) from None


# --- facts -------------------------------------------------------------------------------------------------------


class _Scope(NamedTuple):
    """One Workstream as the board and Trail describe it. ``keys``: Card id -> the served key of its Unit."""

    evidence: Evidence
    closed: bool
    keys: Mapping[str, str] = MappingProxyType({})


class _Unit(NamedTuple):
    stored: Review
    review: Review  # ``stored`` as the facts leave it: what is shown
    over: tuple[str, ...]
    offer: Optional[Offer]
    reader: Reader


def _evidence(workstream: str, reviews: Collection[Review]) -> Evidence:
    """`read_evidence` in one snapshot of each store. An idle store that was checkpointed meanwhile is read again."""
    for _ in range(READ_ATTEMPTS):
        with suppress(StoreChangedError), open_kanban() as board, open_trail() as trail, read_snapshot(board), \
                read_trail_snapshot(trail):
            return read_evidence(workstream, reviews, board, trail)
    raise StoreUnavailableError(UNAVAILABLE)


def _scope(workstream: str, reviews: Collection[Review]) -> _Scope:
    """``reviews`` were read before this, so a review started since is never judged by older facts."""
    evidence = _evidence(workstream, reviews)
    for _detail, facts in facade().load_views(only=workstream):
        return _Scope(evidence, facts["closed"], facts["preview_units"])
    return _Scope(evidence, evidence.archived)


def _reader(ref: UnitRef, branches: Iterable[str] = ()) -> Reader:
    checkout = registered_checkout(ref)
    return Reader(granted_digests(ref), live_heads(checkout[0] if checkout else None, branches),
                  host_roots({ref.repo: facade().get_repo(ref.repo) or {}}))


class _Request(NamedTuple):
    """The verified branch a Unit waits to publish."""

    unit_key: str
    build: str
    branch: str
    head_sha: str
    base: str
    hold: Optional[str]  # why no review may start on it


def _requests(scope: _Scope) -> dict[UnitRef, _Request]:
    """What each Unit would publish now: the revision its newest finished Build on the board left local, once that passed the
    verification Publish asks for and its Repository waits for the owner. An older Build never stands in for it, and an
    unconfirmed remote base holds nothing, since a preview pushes nothing."""
    found = {}
    bases = publish_bases.load(list_repos()) if scope.evidence.newest else None
    for ref, delivery in scope.evidence.newest.items():
        key, entry = scope.keys.get(delivery.build), facade().get_repo(ref.repo)
        target = delivery.targets[0] if delivery.targets else None
        proof = scope.evidence.proofs.get(target) if target else None
        if key is None or bases is None or target is None or target.branch is None or not publishes_on_request(entry) \
                or proof is None or not proof.verified or proof.base is None:
            continue
        missing = bases.state(target.repo, proof.base) == MISSING
        found[ref] = _Request(key, delivery.build, target.branch, target.head_sha, proof.base,
                              BLOCKED_BY_SPECIALIST if not proof.cleared else
                              unavailable_reason(MISSING, proof.base, target.repo) if missing else None)
    return found


def _offer(ref: UnitRef, found: _Request, held: Optional[str]) -> Optional[Offer]:
    """The start ``found`` allows, ``None`` when its commit declares no valid recipe."""
    checkout = registered_checkout(ref)
    try:
        recipe = committed_recipe(checkout[0], found.head_sha) if checkout is not None else None
    except ValueError:
        return None
    if recipe is None:
        return None
    candidate = Candidate(found.unit_key, found.build, found.branch, found.base, found.head_sha, recipe.digest,
                          recipe.recipe["kind"])
    return Offer(candidate, held or found.hold)


def _held(workstream: str, repo: Optional[str] = None, branch: Optional[str] = None) -> Optional[str]:
    """Why Publish itself would not deliver for ``workstream`` now, whatever the revision, else ``None``."""
    refusal = forge_pause_refusal(workstream, repo, branch, "starting a preview")
    if refusal is None:
        return None
    return INTEGRATION if refusal.get("blocked_by") == "integration_unavailable" else PAUSED


def _readers(stored: Iterable[Review], found: Mapping[UnitRef, _Request]) -> dict[str, Reader]:
    """One `Reader` per Repository, whatever its number of Units."""
    branches: dict[str, set[str]] = {}
    for review in stored:
        branches.setdefault(review.ref.repo, set()).update(a.candidate.branch for a in review.attempts)
    for ref, candidate in found.items():
        branches.setdefault(ref.repo, set()).add(candidate.branch)
    refs = {r.repo: r for r in [*(s.ref for s in stored), *found]}
    return {repo: _reader(refs[repo], names) for repo, names in branches.items()}


def _units(workstream: str, reviews: Collection[Review], *, offers: bool = True) -> tuple[_Scope, list[_Unit]]:
    """Every Unit of ``workstream`` with a review or a publish request, from one `read_evidence` and one Git call per
    Repository, whatever their number. Without ``offers`` nothing is offered or shown."""
    scope = _scope(workstream, reviews)
    stored, found = {r.ref: r for r in reviews}, _requests(scope)
    if not stored and not found:
        return scope, []
    published, readers = published_revisions(scope.evidence.rows), _readers(reviews, found)
    held = _held(workstream) if offers and found else None
    out = []
    for ref in {**stored, **found}:
        review, request = stored.get(ref) or Review(ref), found.get(ref)
        reader, entry = readers[ref.repo], facade().get_repo(ref.repo)
        heads = reader.heads or {}
        gone = published.get(str((entry or {}).get("repo") or "").lower(), frozenset())
        facts = Lifecycle(scope.closed, scope.evidence.verified.get(ref, ()), scope.evidence.builds, gone, heads)
        over = preview.ended(review, facts)
        current = request is not None and not scope.closed and (request.branch, request.head_sha) not in gone \
            and heads.get(request.branch) == request.head_sha
        offer = _offer(ref, request, held) if offers and request and current else None
        if offer is not None and preview.replaced(offer.candidate, facts):  # by a Build that was archived since
            offer = None
        after = preview.reconcile(review, over, granted=reader.granted)
        ready = after.current.candidate if after.current and after.state == preview.READY else None
        if offers and ready is not None:
            reader = reader._replace(withheld=withheld(entry, scope.evidence.proof(entry, ready)))
        out.append(_Unit(review, after, over, offer, reader))
    return scope, out


def _load(workstream: str) -> tuple[_Scope, list[_Unit]]:
    reviews = [r for r in host.STORE.read_all() if r.ref.workstream == workstream]
    return _units(workstream, reviews)


def _recorded(review: Review) -> _Unit:
    """``review`` from the record and the grants alone: what recovery needs once its Workstream is gone."""
    reader = _reader(review.ref)
    return _Unit(review, preview.reconcile(review, (), granted=reader.granted), (), None, reader)


# --- reads -------------------------------------------------------------------------------------------------------


def _slug(workstream: Any) -> str:
    try:
        return validate_workstream_slug(workstream)
    except ValueError:
        raise PreviewError("invalid_request", "workstream must be a Workstream name.") from None


def list_previews(workstream: Any) -> list[PreviewRow]:
    """Every review of ``workstream`` and every start it offers, complete and without artifact bytes; empty when it has
    neither. ``not_found`` for a Workstream nothing is known about. Reads only."""
    name = _slug(workstream)
    with _stores():
        scope, units = _load(name)
        if not units and not scope.evidence.known:
            raise PreviewError("not_found", "No Workstream with that name.")
        return [row for u in units for row in unit_rows(u.review, u.offer, u.reader)]


def list_cleanup() -> list[PreviewRow]:
    """Every pending, failed or blocked cleanup of every Workstream, closed and archived ones included. It needs neither
    the board nor the Trail. Reads only."""
    with _stores():
        units = [_recorded(r) for r in host.STORE.read_all() if any(a.state not in _CLOSED for a in r.attempts)]
        return [row for u in units for row in cleanup_rows(u.review, u.reader)]


def read_artifact(preview_id: Any) -> ServedArtifact:
    """The current artifact of ``preview_id`` as it may be presented: revalidated against the record, the live branch,
    its verification and required specialist review, the grants and the accepted bytes, before and after they are read.
    ``not_found`` once it is retired or hidden."""
    if not isinstance(preview_id, str):
        raise PreviewError("invalid_request", "preview_id must be a string.")
    with _stores():
        workstream = next((r.ref.workstream for r in host.STORE.read_all() if r.find(preview_id)), None)
        served = _served(workstream, preview_id) if workstream else None
        if served is None:
            raise PreviewError("not_found", NOT_FOUND)
        return served


def _shown(workstream: str, preview_id: str) -> Optional[tuple[_Unit, preview.Attempt]]:
    for unit in _load(workstream)[1]:
        attempt, reader = unit.review.find(preview_id), unit.reader
        if attempt is None or attempt.artifact is None or reader.withheld is not None:
            continue
        head = (reader.heads or {}).get(attempt.candidate.branch, "")
        if preview.shown_material(unit.review, preview_id, head_sha=head, granted=reader.granted):
            return unit, attempt
    return None


def _served(workstream: str, preview_id: str) -> Optional[ServedArtifact]:
    shown = _shown(workstream, preview_id)
    if shown is None or shown[1].artifact is None:
        return None
    unit, attempt = shown
    data = host.material_dir(preview_id)
    roots = (*unit.reader.roots, str(data.parent))
    try:
        served = serve_artifact(data, recorded_artifact(data, shown[1].artifact, roots=roots), roots=roots)
    except MaterialRefused as exc:
        if _shown(workstream, preview_id) is None:  # retired while it was read: its files are going away
            return None
        raise PreviewError("forbidden", str(exc)) from None
    again = _shown(workstream, preview_id)
    return served if again is not None and again[1] == attempt else None


# --- actions -----------------------------------------------------------------------------------------------------


def refuse_worker() -> None:
    """Every mutation is the owner's. Surfaces call this before they read a request or a target; `act` does too."""
    if in_worker_context():
        raise PreviewError("forbidden", OWNER_ONLY)


def _check_request(action: Any, pins: Mapping[str, Any], preview_id: Any, confirm: Any) -> None:
    if action not in ACTIONS:
        raise PreviewError("invalid_request", f"action must be one of {', '.join(ACTIONS)}.")
    for name, value in pins.items():
        if not isinstance(value, str) or not value.strip():
            raise PreviewError("invalid_request", f"{name} must be a non-empty string.")
    _slug(pins["workstream"])
    try:
        validate_full_sha(pins["expected_head_sha"], "expected_head_sha")
    except ValueError:
        raise PreviewError("invalid_request", "expected_head_sha must be a full commit SHA.") from None
    if (preview_id is None) != (action == preview.START) or not isinstance(preview_id, (str, type(None))):
        raise PreviewError("invalid_request", "preview_id names an existing preview, and a start takes none.")
    if confirm is not (True if action == preview.CLEAR else None):
        raise PreviewError("invalid_request", preview.REFUSALS["confirmation_required"] if action == preview.CLEAR
                           else "Only clear takes a confirmation.")


def act(action: str, *, workstream: str, unit_key: str, expected_head_sha: str, version: str,
        preview_id: Optional[str], confirm: Optional[bool] = None) -> PreviewRow:
    """Run one owner action served by a row, with exactly its pins, and return the updated row. Its work goes on in the
    background. Spent, stale or disallowed pins are a ``conflict`` with nothing started."""
    refuse_worker()
    pins = {"workstream": workstream, "unit_key": unit_key, "expected_head_sha": expected_head_sha, "version": version}
    _check_request(action, pins, preview_id, confirm)
    starts = action in (preview.START, preview.RETRY)
    with _stores():
        units = _load(workstream)[1] if starts else [
            _recorded(r) for r in host.STORE.read_all() if r.ref.workstream == workstream and r.find(preview_id)]
        unit, number = _pinned(units, action, pins, preview_id)
        if starts:
            _recheck(unit)
        host.reconcile_preview(unit.stored.ref, unit.over)  # store what the pins were read from
        return _run(action, unit, number, preview_id)


def _pinned(units: Iterable[_Unit], action: str, pins: Mapping[str, str], preview_id: Optional[str]) -> tuple[_Unit, int]:
    """The Unit and the record version the served row behind ``pins`` stands for, when it still offers ``action``."""
    known = False
    for unit in units:
        for row in unit_rows(unit.review, unit.offer, unit.reader):
            if (row["unit_key"] != pins["unit_key"]) if preview_id is None else (row["preview_id"] != preview_id):
                continue
            known = True
            found = next((a for a in row["actions"] if a["kind"] == action), None)
            if found is None or found["pins"] != {**pins, "preview_id": preview_id}:
                continue
            if not found["enabled"]:
                _conflict(str(found["disabled_reason"]))
            attempt = unit.review.find(preview_id)
            return unit, attempt.version if attempt else unit.review.slot_version
    if known:
        _conflict()
    raise PreviewError("not_found", NOT_FOUND)


def _recheck(unit: _Unit) -> None:
    """The start's target once more, by the very checks Publish makes, beyond what the row's facts already showed."""
    assert unit.offer is not None
    ref, candidate = unit.stored.ref, unit.offer.candidate
    repo = str((facade().get_repo(ref.repo) or {}).get("repo") or "")
    held = _held(ref.workstream, repo, candidate.branch)
    if held is not None:
        _conflict(held)
    refusal = target_refusal(ref, candidate)
    if refusal == UNKNOWN:
        raise PreviewError("store_unavailable", UNKNOWN)
    if refusal is not None:
        _conflict(refusal)


def _hint(candidate: Candidate) -> Optional[str]:
    with open_kanban() as conn:
        runs = load_runs_by_task(conn, [candidate.build]).get(candidate.build, []) if conn is not None else []
    return recorded_preview_hint(runs, branch=candidate.branch, head_sha=candidate.head_sha)


def _run(action: str, unit: _Unit, number: int, preview_id: Optional[str]) -> PreviewRow:
    ref = unit.stored.ref
    if unit.offer is not None and action in (preview.START, preview.RETRY):
        candidate = unit.offer.candidate
        hint = _hint(candidate)
        review = host.start_preview(ref, candidate, version=number, hint=hint) if preview_id is None else \
            host.retry_preview(ref, candidate, failed_id=preview_id, version=number, hint=hint)
        shown = review.current or review.cleanup[-1]  # its run could not be opened: recorded as interrupted
        return attempt_row(review, shown, unit.reader, unit.offer)
    assert preview_id is not None
    if action == preview.STOP:
        review = host.stop_preview(ref, preview_id, version=number)
    elif action == preview.RETRY_CLEANUP:
        review = host.retry_preview_cleanup(ref, preview_id, version=number)
    else:
        review = host.clear_preview(ref, preview_id, version=number, confirm=True)
    after = review.find(preview_id) or unit.review.find(preview_id)
    assert after is not None
    if review.find(preview_id) is None:  # settled while a newer review holds the slot
        after = preview.settled(after, review.generation)
    return attempt_row(review, after, unit.reader)


# --- reconciliation ----------------------------------------------------------------------------------------------


def reconcile(workstream: Optional[str] = None) -> None:
    """Store what the durable facts say about every open review (of one Workstream): retire what was published, replaced
    or closed and block what lost its approval. It starts no preview. While a Workstream's facts cannot be read, only
    its approvals are judged. `PreviewStoreUnavailable` when the records themselves cannot be read."""
    reviews: dict[str, list[Review]] = {}
    for review in host.STORE.read_all():
        if workstream in (None, review.ref.workstream) and any(a.state not in _CLOSED for a in review.attempts):
            reviews.setdefault(review.ref.workstream, []).append(review)
    for name, mine in reviews.items():
        try:
            units = _units(name, mine, offers=False)[1]
        except (StoreUnavailableError, StoreChangedError, sqlite3.Error, OSError, ValueError) as exc:
            facade().logger.warning("factonio preview facts unavailable: %s", type(exc).__name__)
            units = [_recorded(r) for r in mine]
        for unit in units:
            if unit.review != unit.stored:
                _settle(unit.stored.ref, unit.over)


_CLOSES_WORKSTREAM = {("archive_workstream", "archived"), ("close_workstream", "done")}


def _registered_slug(repo: Any) -> str:
    text = str(repo or "")
    return str((facade().get_repo(text) or {}).get("slug") or text)


def _closes_workstream(row: Mapping[str, Any]) -> bool:
    if (row["decision"], row["result"]) in _CLOSES_WORKSTREAM:
        return True
    ev = row["evidence"]  # a confirmed close that also archived its whole Workstream
    return row["decision"] == "close_change" and ev.get("archive_workstream") is True and ev["gate"]["check"] == "closed"


def _on_board(workstream: str) -> frozenset[str]:
    """The Cards of ``workstream`` on the board in use. An Archive or Done closes it there and on no other board that
    uses its name."""
    with open_kanban() as conn:
        return frozenset() if conn is None else frozenset(str(r[0]) for r in conn.execute(
            f"SELECT id FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ?", (workstream,)))


def _ends(row: Mapping[str, Any], ref: UnitRef, attempt: preview.Attempt, closed: Collection[str]) -> bool:
    """``closed``: the Cards of the Workstream that ``row`` closed."""
    if row["decision"] != "publish_change":
        return ref.workstream == row["workstream"] and attempt.candidate.build in closed
    ev = row["evidence"]  # whichever Workstream the publish named, if any
    return (attempt.candidate.branch, attempt.candidate.head_sha) == (ev.get("branch"), ev.get("head_sha")) \
        and ref.repo == _registered_slug(ev.get("repo"))


def on_decision_written(row: Mapping[str, Any]) -> None:
    """`trail` written listener: end every review a confirmed publication, an Archive or a manual Done closes and open its
    cleanup in the background. The row is already committed, so nothing here can delay, fail or replay what it records.
    A row missed here is found again by `reconcile`."""
    try:
        if not _closes_workstream(row) and (row["decision"], row["result"]) != ("publish_change", "published"):
            return
        closed = _on_board(str(row["workstream"])) if _closes_workstream(row) else frozenset()
        for review in host.STORE.read_all():
            over = [a.preview_id for a in review.attempts if a.state not in _CLOSED and _ends(row, review.ref, a, closed)]
            if over:
                _settle(review.ref, over)
    except Exception as exc:  # an observer never fails the decision it observed
        facade().logger.warning("factonio preview retirement postponed: %s", type(exc).__name__)


def _settle(ref: UnitRef, over: Collection[str]) -> None:
    try:
        host.reconcile_preview(ref, over)
    except (PreviewStoreUnavailable, OSError) as exc:  # the next tick tries again; other reviews go on
        facade().logger.warning("factonio preview retirement postponed: %s", type(exc).__name__)


def recover() -> None:
    """`reconcile`, then report runs that died and remove what settled previews left behind."""
    for step in (reconcile, host.recover_previews):
        try:
            step()
        except Exception as exc:  # one failing step never stops the other, nor the caller's loop
            facade().logger.warning("factonio preview recovery postponed: %s", type(exc).__name__)


_RECOVERING = threading.Lock()  # held while a recovery thread runs
_TICKED: dict[Optional[str], None] = {}  # the boards that ticked and wait for `recover`, oldest first
_TICKS = threading.Lock()  # guards `_TICKED` and the end of the thread that empties it


def _recover_ticked(scoped: Callable[[str], ContextManager[Any]]) -> None:
    """`recover` on each waiting board, in a thread that inherits no board of its own."""
    while True:
        with _TICKS:
            if not _TICKED:
                _RECOVERING.release()
                return
            board = next(iter(_TICKED))
            del _TICKED[board]
        with scoped(board) if board else nullcontext():
            recover()


def on_dispatch_tick(**kwargs: Any) -> None:
    """`on_kanban_dispatch_tick`: `recover` on the board that ticked, off the dispatcher's thread and one at a time. A
    board that ticks meanwhile waits for its turn."""
    if kwargs.get("dry_run"):
        return
    from hermes_cli.kanban_db import scoped_current_board  # here, so that a failure cannot leave the lock held

    with _TICKS:
        _TICKED[kwargs.get("board")] = None
        if not _RECOVERING.acquire(blocking=False):
            return
    try:
        threading.Thread(target=_recover_ticked, args=(scoped_current_board,), name="factonio-preview-recovery",
                         daemon=True).start()
    except RuntimeError:  # the process is exiting
        _RECOVERING.release()


def on_task_completed(**kwargs: Any) -> None:
    """`kanban_task_completed`: a passing Verify may have replaced the revision under review. In line, since the worker
    that completed the Card exits next."""
    try:
        with open_kanban() as conn:
            row = None if conn is None else conn.execute(
                f"SELECT {KANBAN_WORKSTREAM_COLUMN} FROM tasks WHERE id = ?", (kwargs.get("task_id"),)).fetchone()
        if row is not None and row[0]:
            reconcile(str(row[0]))
    except Exception as exc:  # a hook never breaks a Kanban transition
        facade().logger.warning("factonio preview reconciliation postponed: %s", type(exc).__name__)
