"""Validate agent delivery terms and protect worker completion summaries."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping, Optional

from ..config.config import get_repo, resolve_land_method
from ..foundation.validators import is_full_sha, validate_change_id, validate_default_branch
from ..verification.land_gate import needs_approval as needs_approval

if TYPE_CHECKING:
    from ..verification.delivery_target import DeliveryDecision, DeliveryRoute


POLICY_GATED_TOOLS = ("factonio_land_change", "factonio_publish_change")
OPERATION = {"factonio_land_change": "land", "factonio_publish_change": "publish"}
_CONSENT_FIELD = {"land": "merge_policy", "publish": "publish_policy"}
OWNER_SURFACE = {
    "factonio_land_change": (
        "`hermes factonio land-change <repo> <change_id> --expected-head-sha <sha>` or the Dashboard "
        "(POST /land-change)"
    ),
    "factonio_publish_change": (
        "`hermes factonio publish-change <repo> <branch> --expected-head-sha <sha> --title <title>` or the Dashboard "
        "(POST /publish-change)"
    ),
}
MERGE_FLAGS: tuple[tuple[str, bool], ...] = (
    ("delete_branch", True), ("allow_patch_continuity", False), ("allow_stacked_merge", False), ("fetch", False),
)


def registered_entry(repo: Any) -> Optional[dict[str, Any]]:
    try:
        entry = get_repo(repo) if isinstance(repo, str) and repo.strip() else None
    except Exception:
        return None
    return entry if isinstance(entry, dict) and entry.get("slug") else None


def _exact_line(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value or value != value.strip():
        return None
    return None if any(ord(ch) < 32 or ord(ch) == 0x7F for ch in value) else value


def strict_flag(args: Mapping[str, Any], name: str, default: bool) -> bool:
    if name not in args:
        return default
    value = args[name]
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


_Terms = tuple[tuple[str, Any], ...]


def _land_terms(entry: dict[str, Any], args: Mapping[str, Any], route: DeliveryRoute) -> _Terms:
    raw = args.get("change_id")
    if raw is None or isinstance(raw, bool):
        raise ValueError("change_id must be a change number or local branch name")
    if route.forge == "local":
        validate_default_branch(route.base_branch)
    method = resolve_land_method(forge=route.forge, repo_slug=route.slug, repo=entry, override=args.get("method"))
    return (("change_id", validate_change_id(raw, forge=route.forge)), ("method", method),
            *((name, strict_flag(args, name, default)) for name, default in MERGE_FLAGS))


def _publish_terms(entry: dict[str, Any], args: Mapping[str, Any], route: DeliveryRoute) -> _Terms:
    body = args.get("body")
    if args.get("body_file") is not None or not isinstance(body, (str, type(None))):
        raise ValueError("body must be inline text")
    if args.get("base_branch") is None:
        validate_default_branch(route.base_branch)
    lines = {"branch": args.get("branch"), "title": args.get("title"), "base_branch": route.base_branch,
             "remote": route.remote}
    shown = [v for k, v in lines.items() if k != "title" or needs_approval(route.policy)]
    if not isinstance(lines["title"], str) or not all(_exact_line(v) for v in shown):
        raise ValueError("branch, title, base_branch and remote must be single lines")
    return (*lines.items(), ("body", body or ""), ("draft", strict_flag(args, "draft", False)))


def delivery_decision(entry: dict[str, Any], args: Mapping[str, Any], route: DeliveryRoute,
                      workstream: Any) -> Optional[DeliveryDecision]:
    """Validate every effect-bearing argument the same way for hook and handler."""
    from ..verification.delivery_target import DeliveryDecision

    sha = args.get("expected_head_sha")
    unpinned = sha is None and route.operation == "land" and not needs_approval(route.policy)
    if not (unpinned or is_full_sha(sha)) or (workstream not in (None, "") and _exact_line(workstream) is None):
        return None
    try:
        terms = (_land_terms if route.operation == "land" else _publish_terms)(entry, args, route)
    except (TypeError, ValueError):
        return None
    head = None if unpinned else str(sha).lower()
    return DeliveryDecision(route, str(terms[0][1]), head, (*terms, ("expected_head_sha", head)))


def undecided_consent(tool: str) -> dict[str, Any]:
    return {_CONSENT_FIELD[OPERATION[tool]]: "ask"}


def consent_kwargs(decision: DeliveryDecision) -> dict[str, Any]:
    return {decision.route.policy_field: "ask"} if needs_approval(decision.route.policy) else {}


COMPLETION_BARRIER_TOOLS: tuple[str, ...] = ("kanban_complete",)
COMPLETION_SUMMARY_FIELDS: tuple[str, ...] = ("summary", "result")


def completion_barrier_block_message(fields: tuple[str, ...]) -> str:
    return (
        f"BLOCKED: kanban_complete {', '.join(fields)} mentions restricted verification-scenario terms, so the "
        "Dashboard/API would scrub the whole string to [redacted]. Rephrase with neutral wording such as "
        "\"hidden verification scenarios\" or \"prose verification scenarios\", with zero scenario paths or names, "
        "then retry kanban_complete."
    )
