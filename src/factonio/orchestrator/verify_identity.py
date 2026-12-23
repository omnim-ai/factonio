"""The effective identity of one Verify request (`verification.rounds.review_key`), from the values its Cards use."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Optional

from ..config.config.specialists import brief_sha256
from ..foundation.ports import ChangeBase
from ..foundation.validators import full_sha_or_none
from ..repos.forge import FORGE_ERRORS, inspect_forge_change_base, repo_identity
from ..repos.git_ops import is_local_only_repo
from ..trail import scrub_public
from ..verification.rounds import ReviewLane, ReviewModel, ReviewPolicy, ReviewSpecialist, ReviewTarget, review_key
from .common import effective_ui
from .mechanical_verify import git_ok, mv_base_ref


def _commit(path: str, ref: str) -> Optional[str]:
    return full_sha_or_none(git_ok(path, ["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"]))


def pin_review_base(repo: Mapping[str, Any], local: Optional[dict[str, str]]) -> Optional[dict[str, str]]:
    """``local`` plus the one base its reviewers diff against, resolved once so the key and every Card share it:
    ``review_base_ref`` (``origin/<base>`` when the checkout has that tracking ref, else, or local-only, the local base)
    and its commit ``review_base``. Never asks the remote; ``ValueError`` when the ref resolves to no commit.
    A Change (``None``) is diffed by its forge (`pin_change_base`)."""
    if local is None:
        return None
    path, base = str(repo["path"]), local["base_branch"]
    ref, full = f"refs/heads/{base}", f"refs/heads/{base}"
    if not is_local_only_repo(repo):
        tracking = f"refs/remotes/origin/{base}"
        found = git_ok(path, ["for-each-ref", "--format=%(refname)", tracking])
        if found is None or tracking in found.splitlines():  # an unreadable checkout is refused below, never guessed
            ref, full = f"origin/{base}", tracking
    commit = _commit(path, full)
    if commit is None:
        raise ValueError(f"Verify created no Cards: the review base {ref!r} does not resolve to a commit in the "
                         "registered checkout. Fetch or create that branch there, then verify again.")
    return {**local, "review_base_ref": ref, "review_base": commit}


def pin_change_base(repo: Mapping[str, Any], change: Optional[int], head_sha: Any,
                    base_branch: Optional[str]) -> Optional[ChangeBase]:
    """The commits the forge's own diff of a numbered ``change`` compares, read live as its round is created (``None``
    for a local branch, or without a full ``head_sha``: that round has no key). ``ValueError`` when the forge cannot
    name them or no longer has the change at ``head_sha`` on ``base_branch``: a local ref is never used instead."""
    head = full_sha_or_none(head_sha)
    if change is None or head is None:
        return None
    try:
        live = inspect_forge_change_base(repo, change)
    except FORGE_ERRORS as exc:
        raise ValueError(f"Verify created no Cards: the live base commit of change {change} could not be read from its "
                         f"forge ({scrub_public(str(exc))}). Restore forge access, then verify again.") from exc
    if live.head_sha != head or base_branch not in (None, live.base_branch):
        raise ValueError(f"Verify created no Cards: change {change} is now at {live.head_sha} on {live.base_branch!r}, "
                         f"not {head} on {base_branch or live.base_branch!r}. Verify its current state.")
    return live


def review_target(ctx: Mapping[str, Any], repo: Mapping[str, Any], base_branch: Optional[str],
                  change_base: Optional[ChangeBase]) -> ReviewTarget:
    """The round's target: a Change's bases are what `pin_change_base` read, a local branch's the base Mechanical
    Verification checked and the one `pin_review_base` pinned."""
    info, local = ctx["target_info"], ctx["common"]["local"]
    base_commit = review_base = None
    if local is not None:
        ref = mv_base_ref({"target_mode": info["target_mode"], "base_branch": local["base_branch"]})
        base_commit, review_base = _commit(str(repo["path"]), ref), local["review_base"]
    elif change_base is not None:
        base_branch, base_commit = change_base.base_branch, change_base.base_sha
        review_base = change_base.diff_base_sha
    return ReviewTarget(
        repository=repo_identity(repo), workstream=ctx["workstream"], unit=ctx["unit"],
        parent=ctx["impl_card_id"] or None, change=ctx["pr"], branch=info["branch"], base_branch=base_branch,
        base_commit=base_commit, review_base=review_base, head_sha=info["head_sha"])


def review_checks(ctx: Mapping[str, Any], gate: Mapping[str, Any], mode: Optional[Mapping[str, Any]], *, rigor: str,
                  has_ui: Any) -> dict[str, Any]:
    """The `ReviewPolicy` fields that are not reviewers. No earned ``mode`` is the full review it stands for."""
    return {
        "rigor": rigor, "ci_policy": gate.get("gate_verify_on_ci"),
        "has_ui": effective_ui(gate.get("receipt") or {}, has_ui),
        "diff_mode": "full" if mode is None else mode["diff_mode"],
        "exploratory_checks": not ctx["zero_scope"] and (mode is None or mode["exploratory_checks_required"] is not False),
    }


def _model(resolved: Mapping[str, Any]) -> ReviewModel:
    return ReviewModel(resolved.get("provider"), resolved.get("model"), resolved.get("reasoning_effort"))


def review_key_evidence(ctx: Mapping[str, Any], lanes: Sequence[Mapping[str, Any]],
                        plan: Optional[Mapping[str, Any]]) -> dict[str, str]:
    """The additive ``spawn_verify`` evidence ``review_key`` (``{}`` for an unpinned round) of a round with these
    ``lanes`` (``code_model`` / ``behavior_model`` as resolved for their Cards) and specialist ``plan``."""
    entries = [] if plan is None else plan["entries"]
    policy = ReviewPolicy(
        **ctx["review_checks"],
        lanes=tuple(ReviewLane(_model(lane["code_model"]),
                               None if lane["behavior_model"] is None else _model(lane["behavior_model"]))
                    for lane in lanes),
        specialists=tuple(ReviewSpecialist(e["reviewer"]["id"], e["reviewer"]["role"], brief_sha256(e["reviewer"]["brief"]),
                                           _model(e["model"]["resolved"])) for e in entries))
    key = review_key(ctx["review_target"], policy)
    return {} if key is None else {"review_key": key}
