"""The effective identity of one Verify request (`verification.rounds.review_key`), from the values its Cards use."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Optional

from ..config.config.specialists import brief_sha256
from ..foundation.validators import full_sha_or_none
from ..repos.forge import repo_identity
from ..verification.rounds import ReviewLane, ReviewModel, ReviewPolicy, ReviewSpecialist, ReviewTarget, review_key
from .mechanical_verify import git_ok, mv_base_ref


def review_target(ctx: Mapping[str, Any], repo: Mapping[str, Any], base_branch: Optional[str]) -> ReviewTarget:
    """The round's target. The base commit is read from the ref Mechanical Verification checked against.

    shortcut: a Change's base is its ``origin`` tracking ref, which the live gate query refreshes best effort; read the
    forge (`mechanical_verify.mv_current_base`) if a failed base fetch must also change the key."""
    info = ctx["target_info"]
    base_commit = None if base_branch is None else git_ok(str(repo["path"]), [
        "rev-parse", "--verify", "-q",
        f"{mv_base_ref({'target_mode': info['target_mode'], 'base_branch': base_branch})}^{{commit}}"])
    return ReviewTarget(
        repository=repo_identity(repo), workstream=ctx["workstream"], unit=ctx["unit"],
        parent=ctx["impl_card_id"] or None, change=ctx["pr"], branch=info["branch"], base_branch=base_branch,
        base_commit=full_sha_or_none(base_commit), head_sha=info["head_sha"])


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
        policy_revision=None if plan is None else plan["policy_revision"],
        specialists=tuple(ReviewSpecialist(e["reviewer"]["id"], e["reviewer"]["role"], brief_sha256(e["reviewer"]["brief"]),
                                           _model(e["model"]["resolved"])) for e in entries))
    key = review_key(ctx["review_target"], policy)
    return {} if key is None else {"review_key": key}
