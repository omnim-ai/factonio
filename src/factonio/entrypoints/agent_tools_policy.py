"""merge_policy / publish_policy "ask" gate and worker completion barrier: pure decision tables, escalation
keys and approval prompts."""

from __future__ import annotations

import hashlib
import json
import secrets
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional

from ..config.config import get_repo, resolve_land_method
from ..foundation.validators import is_full_sha, validate_change_id, validate_default_branch
from ..verification.land_gate import needs_approval as needs_approval

if TYPE_CHECKING:
    from ..verification.delivery_target import DeliveryDecision, DeliveryRoute


# --- merge_policy / publish_policy "ask": pre_tool_call gate and post-consent one-shot authorizations ----------

POLICY_GATED_TOOLS: tuple[str, ...] = ("factonio_land_change", "factonio_publish_change")
ESCALATION_TTL_SECONDS = 600.0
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
UNATTENDED_PLATFORMS = frozenset({"webhook", "msgraph_webhook", "api_server"})
_TRUTHY = frozenset({"1", "true", "yes", "on"})

# The hashable identity of one gated call: `DeliveryDecision.consent_key` here, `agent_tools_retry.decision_key` for a
# Retry decision. It is only ever compared whole.
EscalationKey = tuple[Any, ...]
MERGE_FLAGS: tuple[tuple[str, bool], ...] = (
    ("delete_branch", True), ("allow_patch_continuity", False), ("allow_stacked_merge", False), ("fetch", False),
)
APPROVING_CHOICES = frozenset({"once", "session", "always"})
MAX_PENDING_ESCALATIONS = 32


def decide_policy_gate(
    *, is_worker: bool, policy: str, approvals_off: bool, yolo: bool, interactive_human: bool,
) -> str:
    """Pure ``pre_tool_call`` decision for a policy-gated tool: ``"allow"``, ``"block"`` or ``"approve"``.

    Workers are always blocked; only a policy `verification.land_gate.needs_approval` exempts (``"auto"``) runs
    ungated; any other escalates to the human approval gate only when a human can really answer it (approvals on, no
    YOLO, an interactive session).
    """
    if is_worker:
        return "block"
    if not needs_approval(policy):
        return "allow"
    if approvals_off or yolo or not interactive_human:
        return "block"
    return "approve"


def truthy(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in _TRUTHY


def registered_entry(repo: Any) -> Optional[dict[str, Any]]:
    try:
        entry = get_repo(repo) if isinstance(repo, str) and repo.strip() else None
    except Exception:
        return None
    return entry if isinstance(entry, dict) and entry.get("slug") else None


def _exact_line(value: Any) -> Optional[str]:
    """A non-blank single-line string with no surrounding whitespace or control characters, else ``None``."""
    if not isinstance(value, str) or not value or value != value.strip():
        return None
    return None if any(ord(ch) < 32 or ord(ch) == 0x7F for ch in value) else value


def strict_flag(args: Mapping[str, Any], name: str, default: bool) -> bool:
    """A boolean argument (``default`` only when absent); any non-boolean, ``null`` included, raises."""
    if name not in args:
        return default
    value = args[name]
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


_Terms = tuple[tuple[str, Any], ...]


def _land_terms(entry: dict[str, Any], args: Mapping[str, Any], route: DeliveryRoute) -> _Terms:
    """The validated change id (a number, or a local branch name on the local forge), method and flags; a local
    destination (the registered default branch) must be a plain branch name."""
    raw = args.get("change_id")
    if raw is None or isinstance(raw, bool):
        raise ValueError("change_id must be a change number or local branch name")
    if route.forge == "local":
        validate_default_branch(route.base_branch)
    method = resolve_land_method(forge=route.forge, repo_slug=route.slug, repo=entry, override=args.get("method"))
    return (("change_id", validate_change_id(raw, forge=route.forge)), ("method", method),
            *((name, strict_flag(args, name, default)) for name, default in MERGE_FLAGS))


def _publish_terms(entry: dict[str, Any], args: Mapping[str, Any], route: DeliveryRoute) -> _Terms:
    """``body_file`` is refused under ``ask``: its content could change between approval and the push."""
    body = args.get("body")
    if args.get("body_file") is not None or not isinstance(body, (str, type(None))):
        raise ValueError("body must be inline text")
    if args.get("base_branch") is None:
        validate_default_branch(route.base_branch)
    lines = {"branch": args.get("branch"), "title": args.get("title"), "base_branch": route.base_branch,
             "remote": route.remote}
    # Without a prompt to show it in, a title only has to be text: the domain folds it to one line.
    shown = [v for k, v in lines.items() if k != "title" or needs_approval(route.policy) or route.bound]
    if not isinstance(lines["title"], str) or not all(_exact_line(v) for v in shown):
        raise ValueError("branch, title, base_branch and remote must be single lines")
    return (*lines.items(), ("body", body or ""), ("draft", strict_flag(args, "draft", False)))


def delivery_decision(entry: dict[str, Any], args: Mapping[str, Any], route: DeliveryRoute,
                      workstream: Any) -> Optional[DeliveryDecision]:
    """``route`` bound to every effect-bearing argument of one call, normalized the same way for the hook and the
    handler; ``None`` (fail closed) when any is missing or invalid: a non-full ``expected_head_sha``, a bad change id,
    merge method or non-boolean flag (land), a bad branch, title, base, body, remote, draft or any ``body_file``
    (publish), or a Workstream that is not one exact line. Only a direct ``auto`` landing may omit the head SHA."""
    from ..verification.delivery_target import DeliveryDecision

    sha = args.get("expected_head_sha")
    unpinned = sha is None and route.operation == "land" and not route.bound and not needs_approval(route.policy)
    if not (unpinned or is_full_sha(sha)) or (workstream not in (None, "") and _exact_line(workstream) is None):
        return None
    try:
        terms = (_land_terms if route.operation == "land" else _publish_terms)(entry, args, route)
    except (TypeError, ValueError):
        return None
    head = None if unpinned else str(sha).lower()
    return DeliveryDecision(route, str(terms[0][1]), head, (*terms, ("expected_head_sha", head)))


def escalation_key(decision: DeliveryDecision) -> EscalationKey:
    """The one-shot consent identity of ``decision``, led by its tool name."""
    tool = next(name for name, operation in OPERATION.items() if operation == decision.route.operation)
    return (tool, *decision.consent_key[1:])


def approved_landing(decision: DeliveryDecision, key: EscalationKey) -> Optional[DeliveryDecision]:
    """``decision`` bound to the branches the approval ``key`` names, when it approves exactly this landing. The
    handler never asks the forge which branches are live: ``land_change`` compares the approved ones with them."""
    named: dict[str, Any] = dict(part for part in key if isinstance(part, tuple))
    pins = {name: named.get(name) for name in ("source_repo", "source_branch", "base_branch")}
    bound = decision.landing(**pins)
    return bound if escalation_key(bound) == key and not bound.needs_branches else None


def undecided_consent(tool: str) -> dict[str, Any]:
    """The consent facts of a call no decision covers: ``ask`` with no approval, so the domain can only refuse it (and
    record why), whatever its raw arguments name."""
    return {_CONSENT_FIELD[OPERATION[tool]]: "ask"}


def consent_kwargs(decision: Optional[DeliveryDecision]) -> dict[str, Any]:
    """The consent facts a policy-gated handler passes to ``land_change`` / ``publish_pr``, whose
    `verification.land_gate` authorization obeys them: none under ``auto``, else the ``ask`` policy and the head SHA
    the consumed one-shot human approval names."""
    if decision is None or not needs_approval(decision.route.policy):
        return {}
    return {_CONSENT_FIELD[decision.route.operation]: "ask", "approved_head_sha": decision.head_sha}


def escalation_rule_key(key: EscalationKey) -> str:
    """Per-invocation Hermes ``rule_key``: ``<tool>:<slug>:<target>@<sha>:<action digest>:<nonce>``.

    The SHA-256 digest binds every call parameter and the fresh nonce makes each prompt unique, so a ``session``
    or ``always`` answer can never be replayed from Hermes's approval cache for a later call.
    """
    digest = hashlib.sha256(json.dumps(list(key), separators=(",", ":")).encode("utf-8")).hexdigest()[:16]
    return f"{key[0]}:{key[1]}:{key[2]}@{key[3]}:{digest}:{secrets.token_hex(12)}"


def approve_directive(key: EscalationKey, message: str,
                      register: Callable[[str, EscalationKey], None]) -> dict[str, Any]:
    """The ``approve`` directive for ``key``: registers its non-authorizing pending escalation under a fresh
    `escalation_rule_key` that the human's answer is matched against."""
    rule_key = escalation_rule_key(key)
    register(f"plugin_rule:{rule_key}", key)
    return {"action": "approve", "message": message, "rule_key": rule_key}


def _route_text(route: DeliveryRoute) -> str:
    text = f"target {route.target}: {route.target_repo} on {route.host}, Workstream {route.workstream or '(none given)'}"
    if not route.bound:
        return f"{text}, from {route.source_repo} branch {route.source_branch}" if route.operation == "land" else text
    return (f"{text}, from {route.source_repo} branch {route.source_branch} through remote {route.remote}, registered "
            f"Repository {route.registered_repo}, integration binding {route.binding_revision}")


def approval_message(decision: DeliveryDecision) -> str:
    """The prompt shows exactly what the decision binds."""
    route, terms = decision.route, dict(decision.terms)
    policy = f"{route.policy_field} is {route.policy}."
    if route.operation == "land":
        shown = ", ".join(f"{name}={terms[name]}" for name, _ in MERGE_FLAGS)
        change = f"branch {decision.change}" if route.forge == "local" else f"#{decision.change}"
        where = route.target_repo if route.bound else route.slug
        return (f"Land change {change} in {where} onto branch {route.base_branch} at head "
                f"{decision.head_sha} with method {terms['method']} ({shown}); {_route_text(route)}; {policy}")
    body = terms["body"]
    digest = f", sha256 {hashlib.sha256(body.encode('utf-8', 'replace')).hexdigest()[:16]}" if body else ""
    release = ", from_integration=True" if route.stage == "release" else ""
    push = f"already on remote {route.remote} (nothing is pushed)" if release else f"to remote {route.remote}"
    if not route.bound:
        push += f" ({route.push_repo or 'no local checkout'})"
    return (f"Publish branch {decision.change} of {route.source_repo if route.bound else route.slug} at head "
            f"{decision.head_sha} {push} as a change to base_branch {route.base_branch} titled {terms['title']!r} (draft={terms['draft']}, body: "
            f"{len(body)} chars{digest}{release}); {_route_text(route)}; {policy}")


# --- Information Barrier on worker completion summaries: the Dashboard/API scrub any string naming a restricted
# scenario to ``[redacted]`` whole, so a worker's ``kanban_complete`` summary/result must stay barrier-clean.

COMPLETION_BARRIER_TOOLS: tuple[str, ...] = ("kanban_complete",)
COMPLETION_SUMMARY_FIELDS: tuple[str, ...] = ("summary", "result")


def completion_barrier_block_message(fields: tuple[str, ...]) -> str:
    return (
        f"BLOCKED: kanban_complete {', '.join(fields)} mentions restricted verification-scenario terms, so the "
        "Dashboard/API would scrub the whole string to [redacted]. Rephrase with neutral wording such as "
        "\"hidden verification scenarios\" or \"prose verification scenarios\", with zero scenario paths or names, "
        "then retry kanban_complete."
    )
