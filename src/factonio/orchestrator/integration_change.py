"""Binding a Workstream to an integration branch on the owner's fork.

Workstream start may record a new Workstream's binding in its own ``start_workstream`` entry; afterwards only the owner
changes it (`change_integration_branch`, one ``integration_binding`` row each). Both read remotes and fetch before the
board lock, then decide again under it and the registry's lock (`registration_held`), create the local mirror
when it is missing (`repos.integration_mirror`) and append their row only while the governing decision is still the one
they decided on. Neither creates the mirror while `trail.db` cannot be written: a start has just proven that it can
(`pause.start_bootstrap`), and the owner's change creates it inside its append. A row that is not committed all the same
takes back a branch made for it (`unrecorded_undone`). Nothing here writes to a remote. Each lookup of the
branch on the fork is recorded apart from the binding, before and after it (`_observed`), so that a later publication never
creates a branch again that one of them saw or may have seen.
"""

from __future__ import annotations

import sqlite3
from contextlib import ExitStack, contextmanager, suppress
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, NamedTuple, Optional, Sequence

from ..config.config import in_worker_context, kanban_spawn_lock, repos_store_lock
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, CardStateUnknown, open_board_ro, resolve_kanban_db_path,
)
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import (
    BINDING_FORK_KEY, BINDING_KEY, BINDING_SEED_KEY, INTEGRATION_BINDING_DECISION, INTEGRATION_LOOKUP_DECISION,
    INTEGRATION_SIGHTING_DECISION, LOOKUP_ANSWER_KEY, LOOKUP_ID_KEY, StateUnknown,
)
from ..repos.git_ops import LocalCreation
from ..repos.integration_mirror import (
    IntegrationHead, IntegrationRefused, Look, refresh_local_mirror, require_fork_default, resolve_integration_head,
    validate_integration_branch, withdraw_local_mirror,
)
from ..repos.pause_gate import fork_context, recorded_workstream, workstream_binding
from ..trail import get_decision, log_decision, log_decision_once, new_decision_id, query_decisions
from ..trail.integration import binding_rows_on, branch_seen_on_fork
from ..verification.delivery_target import DeliveryBinding, recorded_binding
from ..verification.pause import TERMINAL_STATUSES, card_phase
from .common import facade
from .integration import BuildBase, bound_base, bound_build_base, checkout_path
from .pause_owner import OWNER_ONLY
from .verify_cards import ref_check_cwd

# --- the registration both decide on ------------------------------------------------------------------------------------


@contextmanager
def registration_held(head: Optional[IntegrationHead]) -> Iterator[None]:
    """Keep the Repository registration as it is from the check of what ``head`` was read from until the binding is
    recorded; nothing without a ``head``. Taken after the board and plan approval locks."""
    with ExitStack() as stack:
        if head is not None:
            try:
                stack.enter_context(repos_store_lock())
            except OSError:
                raise IntegrationRefused("unavailable", "the repository registry cannot be locked") from None
        yield


def _registration(repo: Mapping[str, Any]) -> tuple[Any, ...]:
    return fork_context(repo), repo.get("path"), str(repo.get("default_branch") or "main")


def _require_registration(read: Mapping[str, Any], live: Optional[Mapping[str, Any]], head: IntegrationHead) -> None:
    """Refuse unless ``live`` still names the fork, checkout and default branch that the remote reads used (``read``), and
    the fork's Git remote still reaches it with the default branch that ``head`` was read with. The branch then still
    differs from both defaults."""
    if live is None or _registration(live) != _registration(read):
        raise IntegrationRefused("conflict", f"the registration of Repository {read['slug']!r} changed meanwhile; try again")
    require_fork_default(live, head)


def _observed(workstream: str, known: bool, repo: Mapping[str, Any], branch: str, actor: Optional[str], look: Look
              ) -> Optional[str]:
    """The answer of ``look``, the lookup of ``branch`` on the fork, recorded whatever stops or refuses the request after it;
    the binding, its revision and every approval stay as they are. A Trail that cannot take the lookup refuses before it is
    made (`CardStateUnknown`). One that cannot take the answer leaves the lookup open, and so the branch possibly seen.
    Nothing is recorded once that is so. An empty Trail stays empty, since a failed first start removes it again
    (`start_bootstrap`). Not ``known``: the Workstream does not exist yet."""
    slug, fork = str(repo["slug"]), dict(fork_context(repo) or {})
    evidence = {BINDING_KEY: branch, BINDING_FORK_KEY: fork, LOOKUP_ID_KEY: new_decision_id()}
    record = partial(log_decision, workstream=workstream if known else None, repo_slug=slug, phase="gate", actor=actor)
    where = f"integration branch {branch} on {fork.get('repo')}"
    try:
        silent = not query_decisions(limit=1) or branch_seen_on_fork(slug, branch, str(fork.get("repo")))
        if not silent:
            record(INTEGRATION_LOOKUP_DECISION, result="started", why=f"Looking for {where}", evidence=evidence)
    except StateUnknown:
        raise
    except (sqlite3.Error, OSError):
        raise CardStateUnknown("the Decision Trail cannot record a lookup of the integration branch, so none was made",
                               workstream) from None
    if silent:
        return look()

    def answer(decision: str, result: str, why: str, **found: str) -> None:
        with suppress(StateUnknown, sqlite3.Error, OSError):
            record(decision, result=result, why=why, evidence={**evidence, **found})

    try:
        sha = look()
    except IntegrationRefused:
        answer(INTEGRATION_LOOKUP_DECISION, "failed", f"No answer about {where}", **{LOOKUP_ANSWER_KEY: "lookup_failed"})
        raise
    if sha is None:
        answer(INTEGRATION_LOOKUP_DECISION, "absent", f"There is no {where}", **{LOOKUP_ANSWER_KEY: "absent"})
    else:
        answer(INTEGRATION_SIGHTING_DECISION, "recorded", f"Saw {where}", **{BINDING_SEED_KEY: "fork", "sha": sha})
    return sha


# --- the local branches a row needs ------------------------------------------------------------------------------------


class PendingRow(NamedTuple):
    """The start or binding row about to be appended as ``row_id``, and the receipts of the local branches made for it so
    far: the mirror and, for a quick start, the Card's seed."""

    repo: Mapping[str, Any]
    row_id: str
    created: list[LocalCreation]

    def mirror(self, head: IntegrationHead) -> None:
        made = _mirror(self.repo, head)
        if made is not None:
            self.created.append(made)


@contextmanager
def unrecorded_undone(repo: Mapping[str, Any], starting: Optional[str] = None) -> Iterator[PendingRow]:
    """A `PendingRow` for the append made inside (``starting``: the Workstream whose start it is). When that raises and its
    row was not committed, only what this block itself created is removed again, still under the caller's locks: the same
    request then meets no branch of its own that fell behind. Branches that have to stay are named in the refusal
    (`_leftover`).

    shortcut: a process that dies between the creation and the commit leaves the branch, which the owner's `_behind`
    command repairs; record the intent first if that ever matters."""
    row = PendingRow(repo, new_decision_id(), [])
    try:
        yield row
    except BaseException as exc:
        kept = _undone(row) if row.created else []
        if kept and isinstance(exc, Exception):
            raise _leftover(kept, exc, starting) from exc
        raise


def _undone(row: PendingRow) -> list[LocalCreation]:
    """Take back each branch made for ``row``; those left without it. The store itself says whether it was committed: a
    request can fail after its row was stored, and a stored row keeps its branches."""
    try:
        if get_decision(row.row_id) is not None:
            return []
    except (StateUnknown, sqlite3.Error, OSError, ValueError):
        return row.created
    cwd = checkout_path(row.repo)
    return [made for made in row.created if not withdraw_local_mirror(cwd, made)]


def _leftover(kept: Sequence[LocalCreation], exc: Exception, starting: Optional[str]) -> Exception:
    """``exc`` with the branches ``kept``. A store failure of a start stays the ``state_unknown`` it is; the owner's change
    leaves out its text, which can name host paths."""
    names = ", ".join(repr(made.branch) for made in kept)
    left = (f"Nothing was confirmed as recorded, but local branch{'es' * (len(kept) > 1)} {names}, created for it, could not be "
            "safely removed (a worktree or another Git command may use it); check it and try again")
    if starting is not None and isinstance(exc, (StateUnknown, sqlite3.Error, OSError)):
        return CardStateUnknown(f"{exc}. {left}", starting)
    if isinstance(exc, IntegrationRefused):
        return IntegrationRefused(exc.kind, f"{exc}. {left}")
    return IntegrationRefused("unavailable", left)


# --- Workstream start --------------------------------------------------------------------------------------------------


class StartBinding(NamedTuple):
    """A start's requested binding after its remote reads. ``head`` is ``None`` when the start names no branch."""

    head: Optional[IntegrationHead] = None
    fork: Optional[dict[str, str]] = None


def _refuse_start(workstream: str, bind: DeliveryBinding, branch: Optional[str], known: bool) -> None:
    """A start keeps an existing Workstream's binding: it may only repeat it or say nothing."""
    if bind.state == "unknown":
        raise CardStateUnknown(f"the integration branch cannot be established ({bind.reason})", workstream)
    if branch is None or not known or (bind.state == "bound" and bind.branch == branch):
        return
    now = f"already delivers through integration branch {bind.branch!r}" if bind.state == "bound" else \
        "already exists without an integration branch"
    raise IntegrationRefused("conflict", f"Workstream {workstream!r} {now}. Only the owner changes that: `hermes factonio "
                                         f"integration-branch {workstream} --set {branch}`.")


def prepare_start(repo: Mapping[str, Any], workstream: str, branch: Optional[str]) -> StartBinding:
    """The remote reads of a start with ``integration_branch``, before any lock; a request that conflicts with what is
    recorded is refused first. Only Git objects and what the fork showed (`_observed`) are written."""
    if branch is None:
        return StartBinding()
    name = validate_integration_branch(branch, ref_check_cwd(repo))
    bind, slug = recorded_workstream(workstream)
    _refuse_start(workstream, bind, name, bool(slug))
    head = resolve_integration_head(repo, name, partial(_observed, workstream, bool(slug), repo, name, None))
    return StartBinding(head, fork_context(repo))


class AdmittedStart(NamedTuple):
    """The binding a start records (``evidence``, ``{}`` when it records none) and its Build base."""

    evidence: dict[str, Any]
    base: Optional[BuildBase]
    decision: Optional[str]


def admit_start(conn: sqlite3.Connection, row: PendingRow, workstream: str, asked: StartBinding, *,
                go_direct: bool) -> AdmittedStart:
    """Under the board lock and `registration_held`, before the Card: decide the binding of the start ``row`` again on fresh
    state and make sure of the local mirror. `IntegrationRefused` / ``ValueError`` / `CardStateUnknown` admit no Card."""
    repo, head = row.repo, asked.head
    bind, slug = recorded_workstream(workstream)
    known = bool(slug) or conn.execute(
        f"SELECT 1 FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ? LIMIT 1", (workstream,)).fetchone() is not None
    _refuse_start(workstream, bind, None if head is None else head.branch, known)
    if head is None:
        return AdmittedStart({}, bound_build_base(repo, workstream) if go_direct else None, bind.decision)
    _require_registration(repo, facade().get_repo(str(repo["slug"])), head)
    row.mirror(head)
    if bind.state == "bound":
        return AdmittedStart({}, bound_base(repo, bind), bind.decision)
    fork = dict(asked.fork or {})
    return AdmittedStart({BINDING_KEY: head.branch, BINDING_FORK_KEY: fork, BINDING_SEED_KEY: head.source},
                         BuildBase(head.branch, row.row_id, fork["repo"]), bind.decision)


def _mirror(repo: Mapping[str, Any], head: IntegrationHead) -> Optional[LocalCreation]:
    """Make sure of the local mirror; its receipt when this call created it."""
    done = refresh_local_mirror(checkout_path(repo), head.branch, head.sha)
    if not done.synced:
        raise IntegrationRefused("conflict", f"{done.note}. Nothing was started or recorded.")
    return done.created


def unchanged_since(workstream: str, decision: Optional[str], claim: Optional[Callable[[sqlite3.Connection], Any]] = None
                    ) -> Callable[[sqlite3.Connection], None]:
    """The ``existing`` check of a binding or start row, inside its append transaction: ``claim`` holds and ``decision``
    still governs the binding, else `IntegrationRefused` and nothing is written."""

    def check(trail_conn: sqlite3.Connection) -> None:
        if claim is not None:
            claim(trail_conn)
        if recorded_binding(workstream, binding_rows_on(trail_conn, workstream), None).decision != decision:
            raise IntegrationRefused("conflict", f"the integration branch of Workstream {workstream!r} changed meanwhile")

    return check


# --- the owner's change ------------------------------------------------------------------------------------------------


class _Current(NamedTuple):
    binding: DeliveryBinding
    repo: Mapping[str, Any]
    open_builds: list[str]


def _current(workstream: str) -> _Current:
    """The binding, Repository and unfinished Build Cards of ``workstream`` on the current board; ``not_found`` without a
    Card there, `StateUnknown` when unreadable."""
    try:
        with open_board_ro() as conn:
            cards = [dict(r) for r in conn.execute(f"SELECT * FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ?",
                                                   (workstream,))]
    except (sqlite3.Error, OSError):
        raise CardStateUnknown("the board kanban.db is unreadable", workstream) from None
    if not cards:
        raise IntegrationRefused("not_found", f"unknown workstream {workstream!r}: it has no Cards")
    if workstream_binding(workstream).revision is None:  # the board, Trail and pause state as every delivery reads them
        raise CardStateUnknown("the integration branch cannot be established", workstream)
    bind, slug = recorded_workstream(workstream)
    if bind.revision is None:
        raise CardStateUnknown("the integration branch cannot be established", workstream)
    repo = facade().get_repo(slug) if slug else None
    if repo is None:
        raise IntegrationRefused("conflict", f"the Repository of Workstream {workstream!r} is not registered")
    return _Current(bind, repo, [str(c["id"]) for c in cards
                                 if card_phase(c) == "build" and c["status"] not in TERMINAL_STATUSES])


def _changed(workstream: str, branch: Optional[str], revision: Optional[str], now: _Current, *, changed: bool
             ) -> dict[str, Any]:
    return {"ok": True, "workstream": workstream, BINDING_KEY: branch, "binding_revision": revision, "changed": changed,
            "open_build_card_ids": now.open_builds if changed else []}


def change_integration_branch(workstream: str, branch: Optional[str], *, actor: str,
                              binding_revision: Optional[str] = None) -> dict[str, Any]:
    """The owner's attach, change (``branch``) or clear (``None``) of one Workstream's integration branch. The binding
    must still be the one first read, or the one the caller names by ``binding_revision``; one append-only row records the
    change, and its id gives every later approval, publication and round a new revision to match. The current binding is
    returned unchanged, a branch only once its local mirror passed the same checks against the fork's live tip.
    `IntegrationRefused` (``kind``) or `StateUnknown` when nothing changed."""
    if in_worker_context():
        raise IntegrationRefused("forbidden", OWNER_ONLY.format(action="integration-branch"))
    try:
        validate_workstream_slug(workstream)
    except ValueError as exc:
        raise IntegrationRefused("invalid", str(exc)) from None
    first = _current(workstream)
    name = None if branch is None else validate_integration_branch(branch, ref_check_cwd(first.repo))
    if binding_revision not in (None, first.binding.revision):
        raise _stale(workstream)
    if name is None and first.binding.state == "unbound":
        return _changed(workstream, None, first.binding.revision, first, changed=False)
    if name is None:
        return _decide_change(workstream, None, first, actor)
    head = resolve_integration_head(first.repo, name, partial(_observed, workstream, True, first.repo, name, actor))
    return _decide_change(workstream, head, first, actor)


def _decide_change(workstream: str, head: Optional[IntegrationHead], first: _Current, actor: str) -> dict[str, Any]:
    """Decide again under the locks, while the binding is still that of ``first``, and record a change."""
    path = resolve_kanban_db_path(None)
    with kanban_spawn_lock(path), registration_held(head):
        now = _current(workstream)
        if now.binding.revision != first.binding.revision:
            raise _stale(workstream)
        if head is not None:
            _require_registration(first.repo, now.repo, head)
            if now.binding.branch == head.branch and now.binding.state == "bound":  # it stays, once its mirror is current
                _mirror(now.repo, head)
                return _changed(workstream, head.branch, now.binding.revision, now, changed=False)
        _record_change(workstream, head, now, path, actor)
        now = _current(workstream)
    return _changed(workstream, now.binding.branch, now.binding.revision, now, changed=True)


def _stale(workstream: str) -> IntegrationRefused:
    return IntegrationRefused("conflict", f"the integration branch of Workstream {workstream!r} changed since it was read; "
                                          "read it again")


def _record_change(workstream: str, head: Optional[IntegrationHead], now: _Current, path: Path, actor: str) -> None:
    """One row binding ``head``'s branch, or clearing it, committed only once its local mirror is in place."""
    branch = None if head is None else head.branch
    with unrecorded_undone(now.repo) as row:
        log_decision_once(
            INTEGRATION_BINDING_DECISION, existing=unchanged_since(workstream, now.binding.decision), row_id=row.row_id,
            workstream=workstream, repo_slug=str(now.repo["slug"]), phase="gate", actor=actor,
            result="unbound" if branch is None else "bound",
            why="The owner cleared the integration branch" if branch is None else f"The owner set integration branch {branch}",
            evidence={BINDING_KEY: branch, BINDING_FORK_KEY: None if branch is None else fork_context(now.repo),
                      BINDING_SEED_KEY: None if head is None else head.source,
                      "previous_branch": now.binding.branch, "previous_revision": now.binding.revision,
                      "board": str(path.resolve())},
            before_commit=None if head is None else partial(row.mirror, head))
