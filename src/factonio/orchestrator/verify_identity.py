"""The effective identity of one Verify request (`verification.rounds.review_key`), from the values its Cards use."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

from ..config.config.specialists import brief_sha256
from ..foundation.validators import full_sha_or_none
from ..repos.forge import repo_identity
from ..repos.git_ops import remote_branch_commit
from ..verification.rounds import ReviewLane, ReviewModel, ReviewPolicy, ReviewSpecialist, ReviewTarget, review_key
from .mechanical_verify import git_ok, mv_base_ref


def _commit(path: str, ref: str) -> Optional[str]:
    return full_sha_or_none(git_ok(path, ["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"]))


def _review_base(ctx: Mapping[str, Any], path: str, base_branch: str) -> Optional[str]:
    """The commit a local branch's Cards diff against (`verify_cards.local_verify_commands`): ``origin/<base>`` once
    they fetched it, so the remote's live commit, else the tracking ref; without either, or local-only, the local base.

    shortcut: assumes origin's default fetch refspec and a base that does not move before the reviewers fetch; pin the
    commit in the Card's diff command if either must hold."""
    remote = None if ctx["diff_forge"]["local_only"] else (
        remote_branch_commit(Path(path), "origin", base_branch) or _commit(path, f"refs/remotes/origin/{base_branch}"))
    return remote or _commit(path, f"refs/heads/{base_branch}")


def review_target(ctx: Mapping[str, Any], repo: Mapping[str, Any], base_branch: Optional[str]) -> ReviewTarget:
    """The round's target. ``base_commit`` is read from the ref Mechanical Verification checked against.

    shortcut: a Change's base is its ``origin`` tracking ref, which the live gate query refreshes best effort; read the
    forge (`mechanical_verify.mv_current_base`) if a failed base fetch must also change the key."""
    info, path = ctx["target_info"], str(repo["path"])
    base_commit = None if base_branch is None else _commit(
        path, mv_base_ref({"target_mode": info["target_mode"], "base_branch": base_branch}))
    review_base = None if base_branch is None or info["target_mode"] != "local" else _review_base(ctx, path, base_branch)
    return ReviewTarget(
        repository=repo_identity(repo), workstream=ctx["workstream"], unit=ctx["unit"],
        parent=ctx["impl_card_id"] or None, change=ctx["pr"], branch=info["branch"], base_branch=base_branch,
        base_commit=base_commit, review_base=review_base, head_sha=info["head_sha"])


def review_checks(ctx: Mapping[str, Any], gate: Mapping[str, Any], mode: Optional[Mapping[str, Any]], *, rigor: str,
                  has_ui: Any) -> dict[str, Any]:
    """The `ReviewPolicy` fields that are not reviewers. No earned ``mode`` is the full review it stands for."""
    return {
        "rigor": rigor, "ci_policy": gate.get("gate_verify_on_ci"),
        "has_ui": has_ui if isinstance(has_ui, bool) else None,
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
