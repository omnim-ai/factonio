"""The live proof a specialist rerun needs (Thin Shell, read-only): its target is still open and not landed, and the
commits, documents and Mechanical Verification receipt are the ones its Verify round recorded. The caller holds the
board's `kanban_spawn_lock`, under which publication and landing write; the rules are `verification.specialist_rerun`'s."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple, Optional

from ..foundation.ports import ChangeBase
from ..repos.forge import FORGE_ERRORS, entry_checkout, inspect_forge_change_base, repo_forge, repo_identity
from ..repos.git_ops import is_local_only_repo, merge_base
from ..repos.roster_index import repo_spellings
from ..trail import get_decision, query_decisions_by_name, scrub_public
from ..verification.delivery_target import VerifyRound, VerifyStage
from ..verification.rerun_proof import landing_problem, published_as, published_problem, receipt_problem
from ..verification.specialist_rerun import FULL_VERIFY
from .mechanical_verify import canonical_receipt, git_ok, mv_base_ref, mv_journey_errors
from .verify_identity import commit_of, pin_review_base

Row = Mapping[str, Any]


class ProvenTarget(NamedTuple):
    """The live target in the coordinates its round recorded; ``local``: how a branch round's Card names its diff."""

    head_sha: Optional[str]
    base_branch: str
    base_commit: Optional[str]
    diff_base_sha: Optional[str]
    local: Optional[dict[str, str]]


class ForgeUnproven(ValueError):
    """The forge did not answer, so the live target is unproven; nothing was started."""


def _unproven(what: str, exc: BaseException) -> ForgeUnproven:
    return ForgeUnproven(f"{what} could not be proven on its forge ({scrub_public(str(exc))}); nothing was started")


def same_registration(repo: Row, judged: Row) -> bool:
    """Whether ``repo`` still is the Repository, forge and checkout ``judged`` named."""
    return (repo_identity(repo), repo["path"]) == (repo_identity(judged), judged["path"])


def _rows(repo: Row, decision: str) -> list[dict[str, Any]]:
    spellings = repo_spellings(repo)
    return [r for r in query_decisions_by_name(decision, include_superseded=False) if r["repo_slug"] in spellings]


def _require_unlanded(repo: Row, ids: tuple[Any, ...], head: str) -> None:
    if (problem := landing_problem(_rows(repo, "land_change"), ids, head)) is not None:
        raise ValueError(problem)


def _open_change(repo: Row, change: int) -> ChangeBase:
    try:
        state = repo_forge(repo).inspect_merge(repo_identity(repo), change).state
        live = inspect_forge_change_base(repo, change)
    except FORGE_ERRORS as exc:
        raise _unproven(f"Change #{change}", exc) from exc
    if state != "open":
        raise ValueError(f"Change #{change} is {state}; its review is read-only")
    return live


def _require_unpublished(repo: Row, branch: str, head: str) -> None:
    """A branch whose reviewed head became a Change is reviewed as that Change, so its closed or merged state counts. The
    forge is asked for this branch alone, however many Changes the Repository has. A listed Change that names no branch or
    no head may be the reviewed one, so it refuses too."""
    links = published_as(_rows(repo, "publish_change"), branch, head)
    if not links and not is_local_only_repo(repo):
        try:
            listed = repo_forge(repo).list_changes(repo_identity(repo), checkout=entry_checkout(repo), head_branch=branch)
        except FORGE_ERRORS as exc:
            raise _unproven(f"That branch {branch} has no Change", exc) from exc
        links = [c.change_id for c in listed if c.head_branch in (branch, "") and c.head_sha.lower() in (head, "")]
    if links:
        raise ValueError(published_problem(branch, links[0]))


def _recorded_round(evidence: Row, binding: Row, base: str, base_commit: Optional[str]) -> Optional[VerifyRound]:
    """The round's own stage at the local base's current commit; ``None`` for a direct round, whose base is `pin_review_base`'s."""
    if evidence.get("stage") not in ("unit", "combined"):
        return None
    return VerifyRound(VerifyStage(evidence["stage"], evidence.get("binding_revision"), base, base_commit), binding["round_id"])


def prove_target(repo: Row, change_id: int | str, binding: Row, evidence: Row) -> ProvenTarget:
    """The live `ProvenTarget` of the round ``binding`` (`rounds.round_binding`) asked for through ``change_id``, compared
    as the stage its ``spawn_verify`` ``evidence`` recorded; ``ValueError`` when it is closed, landed, queued, published
    elsewhere or cannot be read."""
    branch, head, base = binding["target"].get("branch"), binding["head_sha"], str(binding["base_branch"] or "")
    _require_unlanded(repo, tuple(i for i in (change_id, branch) if i is not None), head)
    live = _open_change(repo, change_id) if isinstance(change_id, int) else None
    if live is not None and (branch is None or (live.head_sha, live.base_branch) != (head, base)):
        return ProvenTarget(live.head_sha, live.base_branch, live.base_sha, live.diff_base_sha, None)
    if live is None:
        _require_unpublished(repo, str(branch), head)
    path = str(repo["path"])
    base_commit = commit_of(path, mv_base_ref({"target_mode": "local", "base_branch": base}))
    local = pin_review_base(repo, {"branch": str(branch), "base_branch": base, "head_sha": head},
                            _recorded_round(evidence, binding, base, base_commit))
    assert local is not None  # a branch target always has one
    if live is None:
        tip = commit_of(path, f"refs/heads/{branch}")
        if any(c and git_ok(path, ["merge-base", "--is-ancestor", head, c]) is not None
               for c in (base_commit, local["review_base"])):
            raise ValueError(f"branch {branch} is already part of {base}; its review is read-only")
        return ProvenTarget(tip, base, base_commit, local["review_base"], local)
    _require_same_comparison(path, live, head, local["review_base"])
    # The Change is what is live now: its reviewed commit is read as is, wherever the local branch points.
    return ProvenTarget(live.head_sha, base, base_commit, local["review_base"], {**local, "exact_commit": "true"})


def _require_same_comparison(path: str, live: ChangeBase, head: str, review_base: str) -> None:
    """A linked Change must compare what its local-first round did: the same base tip and, where the forge stores a diff
    base, the merge base of the reviewed three-dot diff."""
    if commit_of(path, head) is None:
        raise ValueError(f"the reviewed commit {head} is not in the registered checkout; {FULL_VERIFY}")
    if live.base_sha != review_base:
        raise ValueError(f"the base commit is {live.base_sha} now, not the reviewed {review_base}; {FULL_VERIFY}")
    if live.diff_base_sha is not None and live.diff_base_sha != merge_base(Path(path), review_base, head):
        raise ValueError(f"the Change's diff base is {live.diff_base_sha}, not the reviewed one; {FULL_VERIFY}")


def governing_receipt(repo: Row, binding: Row) -> dict[str, Any]:
    """The round's own Mechanical Verification receipt as the gate its Cards render, still valid for its exact target;
    ``ValueError`` otherwise. A newer receipt is never used in its place."""
    did, target = binding["mechanical_verify_decision_id"], binding["target"]
    row = None if did is None else get_decision(did)
    if (problem := receipt_problem(did, row, binding)) is not None or row is None:
        raise ValueError(problem)
    mode, raw = "local" if "branch" in target else "pr", row["evidence"]
    at = {"target_mode": mode, "head_sha": binding["head_sha"], "base_branch": binding["base_branch"]}
    if mv_journey_errors({**at, "path": str(repo["path"]), "local": mode == "local", "full_repo": str(repo["repo"])}, raw):
        raise ValueError(f"this round's Mechanical Verification receipt {did} is no longer valid; {FULL_VERIFY}")
    return {"status": "pass", "decision_id": did, "receipt": canonical_receipt(raw)}
