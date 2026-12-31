"""The owner's plan approval setting of one registered Repository (Domain Operations): ``ask`` makes every Design and
Build wait for the owner's approval of its exact plan, ``auto`` (the default) does not. It is stored in the Repository's registry entry
apart from the generic editable fields, so no agent tool, `update_repo` call or Dashboard edit can name it, and other
registry writes keep it. Turning it on starts a new enabling period, which older approvals do not match.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from ..config.config import (
    PLAN_APPROVAL_INVALID, PlanApproval, get_repo, list_repos, plan_approval_lock, repos_store_lock,
    resolve_design_provider, stored_plan_approval, with_plan_approval, write_repos_store,
)
from ..foundation import host_bindings
from ..verification.decision_host import Caller, caller_verdict, intent_digest, intent_verdict, typed_prefix_verdict
from ..verification.plan_review import PlanNotFound, PlanRefused, PlanUnavailable, policy_command, policy_terms


def registered_repository(slug_or_full: str, lookup: Callable[[str], Any]) -> dict[str, Any]:
    """The registered entry ``lookup`` finds; `PlanRefused` when there is none or the registry cannot be read."""
    try:
        repo = lookup(slug_or_full)
    except Exception:  # any unreadable registry or settings file; its own text can name host paths
        raise PlanUnavailable("The Repository registry could not be read.") from None
    if not isinstance(repo, dict) or not all(isinstance(repo.get(k), str) and repo[k] for k in ("slug", "repo")):
        raise PlanNotFound("That Repository is not registered with Factonio.")
    return repo


def read_plan_setting(slug_or_full: str) -> tuple[str, PlanApproval]:
    """``(owner/repo, stored setting)``, the setting possibly `PLAN_APPROVAL_INVALID`; read-only."""
    repo = registered_repository(slug_or_full, get_repo)
    return str(repo["repo"]), stored_plan_approval(repo)


def plan_policy(slug_or_full: str) -> dict[str, str]:
    """The effective ``{plan_approval, design_approval}``, each from its own setting; read-only. `PlanRefused` when
    either cannot be resolved: an invalid plan setting is never reported as ``auto``."""
    repo = registered_repository(slug_or_full, get_repo)
    setting = stored_plan_approval(repo)
    if setting.policy == PLAN_APPROVAL_INVALID:
        raise PlanRefused("The stored plan approval setting is invalid, so Design and Build wait. The owner sets it with "
                          f"`{policy_command(str(repo['repo']))} --set ask` or `--set auto`.")
    try:
        design = str(resolve_design_provider(repo_slug=str(repo["slug"]))["approval"])
    except ValueError:
        raise PlanRefused("The Repository's Design settings are invalid.") from None
    return {"plan_approval": setting.policy, "design_approval": design}


def set_plan_policy(slug_or_full: str, new: str, *, shown: PlanApproval, typed: str, caller: Caller,
                    support: Mapping[str, Mapping[str, Any]]) -> None:
    """Store the owner's ``new`` setting after they typed the confirmation of the change from ``shown``. `PlanRefused`
    with nothing written for a caller who is not the owner, a confirmation of other terms, or a setting that changed
    since it was shown. A written change is always recorded, also when a later failure refuses."""
    verdict = caller_verdict(caller, support)
    if not verdict.allowed:
        raise PlanRefused(f"{verdict.reason} Nothing was changed.")
    written = False
    try:
        with plan_approval_lock(exclusive=True), repos_store_lock():
            repo = registered_repository(slug_or_full, get_repo)
            slug, full_repo, live = str(repo["slug"]), str(repo["repo"]), stored_plan_approval(repo)
            terms = policy_terms(full_repo, shown.policy, shown.period, new)
            if not typed_prefix_verdict(typed, terms).allowed:
                raise PlanRefused("The typed confirmation does not match; nothing was changed.")
            if not intent_verdict(intent_digest(terms), policy_terms(full_repo, live.policy, live.period, new)).allowed:
                raise PlanRefused("The setting changed since it was shown; nothing was changed. Run the command again.")
            if live.policy == new and (new != "ask" or live.period is not None):
                return
            repos = list_repos()
            entry = with_plan_approval(repos[slug], new)
            from .. import ledger
            try:
                host_bindings.record_command(f"repo:{slug}", "policy", "owner",
                                             {"field": "plan_approval", "old": live.policy, "new": new,
                                              "period": stored_plan_approval(entry).period},
                                             note=f"Owner turned plan approval to {new}")
            except ledger.LedgerUnavailable:
                raise PlanRefused("The decision could not be written; nothing was changed. Please try again.") from None
            try:
                write_repos_store({**repos, slug: entry})
            except OSError:
                raise PlanRefused("The Repository registry could not be written; nothing was changed.") from None
            written = True
            list_repos()  # the change is confirmed only when the registry reads back
    except (OSError, ValueError):  # a lock, or a registry read before or after the write; the text can name host paths
        raise PlanRefused("The change could not be confirmed as stored. Check the setting with "
                          f"`{policy_command(full_repo)}`." if written else
                          "The Repository registry could not be locked or read; nothing was changed.") from None
