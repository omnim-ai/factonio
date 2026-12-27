"""What a Workstream bound to an integration branch builds on (`bound_build_base`), and the binding its status shows. Reads
only, except the fresh local branch of `seed_card_branch`; `orchestrator.integration_change` changes a binding."""

from __future__ import annotations

import subprocess
import uuid
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Optional

from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, CardStateUnknown, open_board_ro, read_task_row, resolve_kanban_db_path,
)
from ..foundation.validators import validate_default_branch
from ..foundation.vocabulary import BINDING_KEY
from ..repos import integration_view
from ..repos.git_ops import LocalCreation, fetch_refspec, seed_local_branch, verify_commit
from ..repos.pause_gate import recorded_workstream, records_change, workstream_binding
from ..repos.repo_fields import INTEGRATION_FIELDS
from ..verification.delivery_target import DeliveryBinding, integration_stamp, stamped_integration
from ..verification.pause import card_phase
from .common import facade


class BuildBase(NamedTuple):
    """What a Build of a bound Workstream starts from: the local integration branch, whatever ``publish_policy`` says."""

    branch: str
    revision: str
    fork_repo: str

    @property
    def stamp(self) -> str:
        return integration_stamp(self.branch, self.fork_repo)

    @property
    def fields(self) -> dict[str, str]:
        return {BINDING_KEY: self.branch, "binding_revision": self.revision}


def checkout_path(repo: Mapping[str, Any]) -> Path:
    return Path(str(repo["path"])).expanduser()


def current_binding(workstream: str) -> DeliveryBinding:
    """The binding the Decision Trail records for ``workstream`` now (``unknown`` when it cannot be established)."""
    return recorded_workstream(workstream)[0]


# --- a bound Build -----------------------------------------------------------------------------------------------------


def bound_base(repo: Mapping[str, Any], bind: DeliveryBinding) -> BuildBase:
    """The base a ``bound`` binding gives a Build of ``repo``; ``ValueError`` when it cannot be used."""
    branch = str(bind.branch)
    if bind.repo_slug != repo["slug"]:
        raise ValueError(f"Workstream {bind.workstream!r} has an integration branch on another Repository.")
    if branch == str(repo.get("default_branch") or "main"):
        raise ValueError(f"The integration branch {branch!r} is now the default branch; the owner must change it with "
                         f"`hermes factonio integration-branch {bind.workstream}`.")
    return BuildBase(branch, str(bind.revision), bind.fork_repo or str(repo.get("integration_repo") or "").lower())


def bound_build_base(repo: Mapping[str, Any], workstream: str, *, base_branch: Optional[str] = None,
                     stack_parent_pr: Optional[int] = None) -> Optional[BuildBase]:
    """The base of a Build of ``workstream``, ``None`` for an unbound one. An unknown binding is `CardStateUnknown`, and a
    conflicting base, a stack parent or a missing local branch is a ``ValueError``: it never falls back to a direct
    Build."""
    bind, _ = recorded_workstream(workstream)
    if bind.state == "unbound":
        return None
    if bind.state != "bound":
        raise CardStateUnknown(f"the integration branch cannot be established ({bind.reason})", workstream)
    base = bound_base(repo, bind)
    if stack_parent_pr is not None or base_branch not in (None, base.branch):
        raise ValueError(f"Workstream {workstream!r} builds on its integration branch {base.branch!r}; omit base_branch "
                         "and the stack parent.")
    if verify_commit(checkout_path(repo), f"refs/heads/{base.branch}") is None:
        raise ValueError(f"The local integration branch {base.branch!r} is missing. The owner restores it with `hermes "
                         f"factonio integration-branch {workstream} --set {base.branch}`.")
    return base


def _card_branch(project_slug: str, kind: str, token: Optional[str] = None) -> str:
    return f"{project_slug}/{kind}-{token or uuid.uuid4().hex[:8]}"


def seed_card_branch(repo_path: str, project_slug: str, kind: str, source: str, *, refusal: Optional[str]
                     ) -> tuple[str, dict[str, Any]]:
    """``(name, seed_stacked_branch result)`` of a fresh local ``kind`` branch at ``source`` for a Card's worktree. When
    nothing was seeded, ``refusal`` is raised as a ``ValueError`` with the reason; ``None`` leaves that to the caller."""
    from ..repos import seed_stacked_branch

    name = _card_branch(project_slug, kind)
    seed = seed_stacked_branch(repo_path, source, name)
    if refusal is not None and not seed.get("seeded"):
        raise ValueError(f"{refusal}: {seed.get('reason')}")
    return name, seed


def seed_reviewed_branch(repo_path: str, project_slug: str, kind: str, token: str, head_sha: str,
                         created: list[LocalCreation]) -> str:
    """The local branch of a decision's first Build, at exactly the reviewed commit wherever the reviewed branch or Change is
    now; a commit this checkout lacks is fetched by its id. An interrupted request that comes back takes the branch it had
    made; one made now adds its receipt to ``created``. ``ValueError`` (no Card) when it cannot be made: no other start
    stands in for it, and a branch of that name at another commit stays as it is."""
    cwd, name = Path(repo_path).expanduser(), validate_default_branch(_card_branch(project_slug, kind, token))
    try:
        if verify_commit(cwd, head_sha) is None and not (fetch_refspec(cwd, "origin", head_sha) and verify_commit(cwd, head_sha)):
            raise ValueError("the checkout lacks that commit and origin did not give it")
        if verify_commit(cwd, f"refs/heads/{name}") != head_sha:
            seed_local_branch(cwd, name, name, created, at=head_sha)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"No Build was created: local branch {name!r} could not start at the reviewed commit {head_sha}: "
                         f"{exc}") from None
    return name


def seed_bound_branch(repo: Mapping[str, Any], project_slug: str, source: str,
                      created: Optional[list[LocalCreation]] = None) -> str:
    """A fresh local branch at the tip of local ``source`` for a bound Build's worktree, its receipt added to ``created``;
    ``ValueError`` (no Card) when it cannot be made. A remote branch of the same name never stands in for the local one."""
    # `stack` is a prefix worktree cleanup owns (`is_factonio_worker_branch`)
    name = validate_default_branch(_card_branch(project_slug, "stack"))
    try:
        seed_local_branch(checkout_path(repo), name, source, [] if created is None else created)
    except ValueError as exc:
        raise ValueError(f"No Build was created: local branch {source!r} could not seed its worktree: {exc}") from None
    return name


def require_same_target(workstream: str, board: Optional[str], seed_branch: str, base: BuildBase,
                        runs: Mapping[str, Any], repo: str) -> None:
    """``ValueError`` unless a Build of ``workstream`` recorded ``seed_branch`` for this same integration branch and fork:
    a Retry never carries work made for another destination onto this one."""
    with open_board_ro(board) as conn:
        cards = [dict(r) for r in conn.execute(f"SELECT * FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ?", (workstream,))]
    want = (base.branch, base.fork_repo)
    if not any(card_phase(c) == "build" and stamped_integration(c.get("body")) == want
               and records_change(c, list(runs.get(c["id"]) or []), repo, seed_branch) for c in cards):
        raise ValueError(f"seed_branch {seed_branch!r} was not built for the current integration branch {base.branch!r}; "
                         "omit it to start from that branch.")


def require_replay_target(board: Optional[str], card_id: str, base: Optional[BuildBase]) -> None:
    """``ValueError`` when a replayed Build Card was created for another destination than the Workstream has now."""
    card = read_task_row(resolve_kanban_db_path(board), card_id, "id, body") or {}
    if stamped_integration(card.get("body")) != (None if base is None else (base.branch, base.fork_repo)):
        raise ValueError(f"The idempotency_key belongs to Card {card_id}, which was created before the Workstream's "
                         "integration branch changed; use a new key.")


# --- named status ------------------------------------------------------------------------------------------------------


def integration_fields(workstream: Optional[str]) -> dict[str, Any]:
    """The fork settings and binding of one named Workstream for its status (``{}`` for none). ``integration_state`` is
    ``unknown``, with ``integration_error``, whenever it cannot be established; that is never shown as unbound."""
    if not workstream:
        return {}
    bind, entry = workstream_binding(workstream), None
    slug = recorded_workstream(workstream)[1]
    try:
        entry = facade().get_repo(slug) if slug else None
    except ValueError:
        entry = None
    state, reason = bind.state, bind.reason
    if entry is None or bind.repo_slug not in (None, entry["slug"]):
        state, reason = "unknown", reason or "the Workstream's Repository is not registered"
    view = integration_view(entry) if entry is not None else dict.fromkeys(INTEGRATION_FIELDS)
    return {**view, BINDING_KEY: bind.branch, "binding_revision": bind.revision, "integration_state": state,
            **({"integration_error": reason} if state == "unknown" else {})}
