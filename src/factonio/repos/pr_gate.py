"""GitHub GraphQL PR gate and stack gate: pagination, retry, blocker categories, and trail recording."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Optional

from ..foundation.ports import ChangeCheck, ChangeState
from ..config.config import get_repo, resolve_overlap_rebase_policy
from ..harness import check_formal_specs_at_commit
from ..summaries import enqueue_best_effort
from ..foundation.validators import normalize_repo, validate_default_branch, validate_pr_number
from ..foundation.vocabulary import duration_or_none, scrub_loosening_hints
from .git_ops import (
    assess_trunk_drift,
    fetch_branch,
    gh_api_args,
    gh_call_kwargs,
    is_local_only_repo,
    local_only_error,
    repo_host,
    validate_git_ref,
    validate_remote,
    verify_commit,
    verify_patch_continuity,
)
from .forge import (
    FORGE_ERRORS,
    capture_gate_result,
    fetch_change_head,
    inspect_forge_change,
    repo_forge,
    repo_forge_id,
)
from .registry import registered_checkout

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]
logger = logging.getLogger(__name__)


PR_GATE_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $threadsCursor: String, $contextsCursor: String) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef { name }
    pullRequest(number: $number) {
      number
      url
      title
      state
      isDraft
      headRefName
      headRefOid
      baseRefName
      mergeable
      mergeStateStatus
      reviewDecision
      reviewThreads(first: 100, after: $threadsCursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          isResolved
          path
          line
          originalLine
          comments(first: 1) { nodes { databaseId author { login __typename } body createdAt } }
        }
      }
      commits(last: 1) {
        nodes {
          commit {
            oid
            statusCheckRollup {
              state
              contexts(first: 100, after: $contextsCursor) {
                pageInfo { hasNextPage endCursor }
                nodes {
                  __typename
                  ... on CheckRun { name status conclusion startedAt completedAt detailsUrl }
                  ... on StatusContext { context state targetUrl }
                }
              }
            }
          }
        }
      }
      commitHistory: commits(last: 50) { nodes { commit { oid statusCheckRollup { state } } } }
    }
  }
}
"""

_PR_GATE_MAX_PAGES = 20
_CHECK_PASS = frozenset({"SUCCESS", "SKIPPED", "NEUTRAL"})
_CHECK_FAIL = frozenset({"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "STARTUP_FAILURE"})
_STATUS_FAIL = frozenset({"FAILURE", "ERROR"})
_ROLLUP_FAIL = frozenset({"FAILURE", "ERROR"})
_THREAD_SNIPPET_MAX = 200
# Owner-approval gates are `human_approval` gates, never `ci_failed` CI failures.
_APPROVAL_GATE_CONCLUSIONS = frozenset({"ACTION_REQUIRED"})
_APPROVAL_GATE_TOKENS = ("code review gate", "owner approval", "manual approval")
_REVIEW_AUTOMATION_TOKENS = ("bugbot", "security review", "pr review automation", "review automation")
_PENDING_STATUSES = frozenset({"QUEUED", "IN_PROGRESS", "PENDING", "WAITING", "REQUESTED"})
_KNOWN_REVIEW_BOTS = frozenset({
    "cursor", "bugbot", "cursor-bugbot", "coderabbitai", "copilot", "copilot-pull-request-reviewer",
    "greptile-apps", "sourcery-ai", "github-actions", "dependabot", "renovate", "sonarcloud", "qodo-merge-pro",
})

@dataclass(frozen=True)
class GraphQLRetryPolicy:
    """Bounded retry for retryable PR gate GraphQL failures with capped exponential backoff."""

    max_attempts: int = 3
    base_delay_s: float = 0.25
    max_delay_s: float = 4.0

    def delay(self, attempt: int) -> float:
        """Sleep before retry number ``attempt`` (1-based): ``base * 2**(attempt-1)``, capped."""
        return min(self.max_delay_s, self.base_delay_s * (2 ** max(0, attempt - 1)))


GRAPHQL_RETRY = GraphQLRetryPolicy()
graphql_sleep_default = time.sleep

_GRAPHQL_RATE_LIMIT_MARKERS = (
    "rate limit", "rate-limit", "ratelimit", "rate_limited", "http 429", "too many requests", "abuse detection",
)
_GRAPHQL_FATAL_MARKERS = (
    "not found", "could not resolve", "http 401", "http 403", "bad credentials", "no auth", "not logged",
    "gh auth login", "authentication", "unauthorized", "forbidden", "resource not accessible",
    "doesn't exist on type", "does not exist on type", "parse error", "syntax error", "argument",
    "variable", "undefinedfield", "validation",
)
_GRAPHQL_TRANSIENT_MARKERS = (
    "http 500", "http 502", "http 503", "http 504", "bad gateway", "service unavailable", "gateway timeout",
    "internal server error", "timeout", "timed out", "deadline exceeded", "connection", "network", "eof",
    "tls", "handshake", "temporarily", "try again", "something went wrong", "invalid json",
    "unexpected end", "broken pipe", "no such host", "dial tcp", "i/o", "reset by peer", "unreachable",
)


class GateQueryError(RuntimeError):
    """A `gh api graphql` PR gate query failed (exit code, JSON, GraphQL errors, or missing PR)."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


_PENDING_CHECKS_PREFIX = "Pending checks: "
# Merge Gate blocker categories in strict priority order; pending CI ranks after human approval.
BLOCKER_CATEGORIES: tuple[str, ...] = (
    "conflicts",
    "review_threads",
    "ci_failed",
    "human_approval",
    "ci_pending",
)
# Read-only mapping for historical `trail.db` rows written before the category rename.
_LEGACY_TIER_TO_CATEGORY: dict[Any, str] = {
    1: "conflicts", "tier_1": "conflicts",
    2: "review_threads", "tier_2": "review_threads",
    3: "ci_failed", "tier_3_failed": "ci_failed",
    4: "human_approval", "tier_4": "human_approval",
    "tier_3_pending": "ci_pending",
}


def _legacy_tier_category(value: Any) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    return _LEGACY_TIER_TO_CATEGORY.get(value)


def _count(evidence: Mapping[str, Any], key: str) -> int:
    value = evidence.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def resolve_blocker_category(evidence: Mapping[str, Any]) -> Optional[str]:
    """Canonical blocker category of a single-PR `pr_gate` evidence dict (canonical or legacy); never mutates.

    Only the raw legacy integer ``blocker_tier`` 3 resolves to ``ci_pending`` when no check failed and some
    are pending; explicit string labels keep their mapping. Missing or unknown values resolve to ``None``.
    """
    category = evidence.get("blocker_category")
    if isinstance(category, str) and category in BLOCKER_CATEGORIES:
        return category
    legacy = evidence.get("blocker_tier")
    resolved = _legacy_tier_category(legacy)
    is_raw_tier_3 = resolved is not None and legacy == 3  # str labels never == 3; bool/float resolve to None
    if is_raw_tier_3 and _count(evidence, "checks_failed") == 0 and _count(evidence, "checks_pending") > 0:
        return "ci_pending"
    return resolved


def resolve_highest_blocker_category(evidence: Mapping[str, Any]) -> Optional[str]:
    """Canonical highest blocker category of a stack `pr_gate` evidence dict (canonical or legacy); never mutates."""
    category = evidence.get("highest_blocker_category")
    if isinstance(category, str) and category in BLOCKER_CATEGORIES:
        return category
    return _legacy_tier_category(evidence.get("highest_blocker_tier"))


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _is_retryable_graphql_error(message: Any) -> bool:
    """True for transient transport/5xx/rate-limit/invalid-JSON failures; False for not-found/auth/validation."""
    text = str(message or "").lower()
    if not text:
        return False
    if any(m in text for m in _GRAPHQL_RATE_LIMIT_MARKERS):
        return True
    if any(m in text for m in _GRAPHQL_FATAL_MARKERS):
        return False
    return any(m in text for m in _GRAPHQL_TRANSIENT_MARKERS)


def _build_gate_graphql_args(full_repo: str, pr_number: int, cursors: dict[str, Optional[str]]) -> list[str]:
    owner, name = full_repo.split("/", 1)
    args = [
        "api", "graphql",
        "-f", f"query={PR_GATE_QUERY}",
        "-f", f"owner={owner}",
        "-f", f"name={name}",
        "-F", f"number={int(pr_number)}",
    ]
    for key, value in cursors.items():
        if value:
            args.extend(["-f", f"{key}={value}"])
    return args


def _run_gate_graphql(args: list[str], host: Optional[str] = None) -> subprocess.CompletedProcess[str]:
    try:
        return _facade._run_gh(gh_api_args(args, host), **gh_call_kwargs(host))
    except FileNotFoundError as exc:
        raise GateQueryError(f"gh api graphql failed: {exc}") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise GateQueryError(f"gh api graphql failed: {exc}", retryable=True) from exc


def _graphql_errors_exception(errors: Any) -> GateQueryError:
    msgs = [str(e.get("message") or e) if isinstance(e, dict) else str(e) for e in errors]
    types = " ".join(str(e.get("type") or "") for e in errors if isinstance(e, dict)).lower()
    message = "GraphQL error: " + "; ".join(msgs)
    retryable = "rate_limited" in types or any(m in message.lower() for m in _GRAPHQL_RATE_LIMIT_MARKERS)
    return GateQueryError(message, retryable=retryable)


def _parse_gate_graphql_payload(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout or f"gh exit {proc.returncode}").strip()
        raise GateQueryError(message, retryable=_is_retryable_graphql_error(message))
    try:
        payload = json.loads(proc.stdout or "")
    except ValueError as exc:
        raise GateQueryError(f"gh api graphql returned invalid JSON: {exc}", retryable=True) from exc
    if not isinstance(payload, dict):
        raise GateQueryError("gh api graphql returned an unexpected payload", retryable=True)
    errors = payload.get("errors")
    if errors:
        raise _graphql_errors_exception(errors)
    return payload


def _extract_pr_node(payload: dict[str, Any], full_repo: str, pr_number: int) -> dict[str, Any]:
    data = _as_dict(payload.get("data"))
    repo_node = _as_dict(data.get("repository"))
    pr = repo_node.get("pullRequest")
    if not isinstance(pr, dict):
        raise GateQueryError(f"Pull request #{int(pr_number)} not found in {full_repo}")
    default_ref = repo_node.get("defaultBranchRef")
    if isinstance(default_ref, dict) and default_ref.get("name"):
        pr = {**pr, "_default_branch": str(default_ref["name"])}
    return pr


def _gate_graphql_once(
    full_repo: str, pr_number: int, cursors: dict[str, Optional[str]], host: Optional[str] = None,
) -> dict[str, Any]:
    proc = _run_gate_graphql(_build_gate_graphql_args(full_repo, pr_number, cursors), host)
    return _extract_pr_node(_parse_gate_graphql_payload(proc), full_repo, pr_number)


def gate_graphql(
    full_repo: str,
    pr_number: int,
    *,
    max_attempts: Optional[int] = None,
    sleep_fn: Optional[Any] = None,
    host: Optional[str] = None,
    **cursors: Optional[str],
) -> dict[str, Any]:
    """Run one PR gate GraphQL page and return the `pullRequest` node (``host``: GitHub Enterprise, else github.com).

    Retryable failures (transport/timeouts, 429/5xx/rate limits, invalid JSON) are retried with capped
    exponential backoff (``GRAPHQL_RETRY.base_delay_s`` doubling up to ``max_delay_s``) for at most
    ``max_attempts`` (default ``GRAPHQL_RETRY.max_attempts``) attempts; not-found, auth and GraphQL validation
    errors fail fast on the first attempt.
    """
    attempts = max(1, int(max_attempts if max_attempts is not None else GRAPHQL_RETRY.max_attempts))
    sleep = sleep_fn if sleep_fn is not None else _facade._graphql_sleep
    attempt = 1
    while True:
        try:
            return _gate_graphql_once(full_repo, pr_number, cursors, host)
        except GateQueryError as exc:
            if not exc.retryable or attempt >= attempts:
                raise
            sleep(GRAPHQL_RETRY.delay(attempt))
            attempt += 1


def _connection(node: Any) -> tuple[list[Any], bool, Optional[str]]:
    if not isinstance(node, dict):
        return [], False, None
    nodes = [n for n in (node.get("nodes") or []) if n is not None]
    info = _as_dict(node.get("pageInfo"))
    cursor = info.get("endCursor")
    return nodes, bool(info.get("hasNextPage")), (str(cursor) if cursor else None)


def _head_rollup(pr: dict[str, Any]) -> Optional[dict[str, Any]]:
    commits = _as_dict(pr.get("commits"))
    nodes = [n for n in (commits.get("nodes") or []) if isinstance(n, dict)]
    if not nodes:
        return None
    commit = _as_dict(nodes[-1].get("commit"))
    rollup = commit.get("statusCheckRollup")
    return rollup if isinstance(rollup, dict) else None


def _had_previous_passing_ci(pr: dict[str, Any]) -> bool:
    """True iff any PR commit before the head had a ``SUCCESS`` status-check rollup (flake signal)."""
    history = pr.get("commitHistory")
    if not isinstance(history, dict):
        history = _as_dict(pr.get("commits"))
    nodes = [n for n in (history.get("nodes") or []) if isinstance(n, dict)]
    head_oid = pr.get("headRefOid")
    for node in nodes[:-1]:
        commit = _as_dict(node.get("commit"))
        if head_oid and commit.get("oid") == head_oid:
            continue
        rollup = _as_dict(commit.get("statusCheckRollup"))
        if str(rollup.get("state") or "").upper() == "SUCCESS":
            return True
    return False


def _thread_snippet(body: Any) -> str:
    text = " ".join(str(body or "").split())
    if len(text) > _THREAD_SNIPPET_MAX:
        text = text[: _THREAD_SNIPPET_MAX - 3].rstrip() + "..."
    return text


def _is_review_bot(author: Any) -> bool:
    if not isinstance(author, dict):
        return False
    if str(author.get("__typename") or "") == "Bot":
        return True
    login = str(author.get("login") or "").strip().lower()
    if not login:
        return False
    return login.endswith("[bot]") or login.endswith("-bot") or login in _KNOWN_REVIEW_BOTS


def comment_id(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _normalize_thread(node: dict[str, Any]) -> dict[str, Any]:
    comments = _as_dict(node.get("comments"))
    first = next((c for c in (comments.get("nodes") or []) if isinstance(c, dict)), None)
    author = first.get("author") if isinstance(first, dict) else None
    return {
        "id": str(node.get("id") or ""),
        "comment_id": comment_id(first.get("databaseId")) if isinstance(first, dict) else None,
        "path": node.get("path"),
        "line": node.get("line") if node.get("line") is not None else node.get("originalLine"),
        "author": author.get("login") if isinstance(author, dict) else None,
        "is_review_bot": _is_review_bot(author),
        "body": _thread_snippet(first.get("body")) if isinstance(first, dict) else "",
        "created_at": first.get("createdAt") if isinstance(first, dict) else None,
    }


def _name_matches(name: str, tokens: tuple[str, ...]) -> bool:
    lowered = name.lower()
    return any(token in lowered for token in tokens)


def _record_pending(pending: list[str], automations: list[str], name: str, label: str) -> None:
    pending.append(label)
    if _name_matches(name, _REVIEW_AUTOMATION_TOKENS):
        automations.append(name)


def _is_status_context(item: dict[str, Any]) -> bool:
    kind = item.get("__typename")
    return kind == "StatusContext" or (kind is None and "context" in item and "conclusion" not in item)


def _classify_status_context(item: dict[str, Any], buckets: tuple[list[str], ...]) -> tuple[str, Optional[str]]:
    """Bucket one commit status; ``(name, check_details status)`` (``None`` for an owner-approval gate)."""
    passed, failed, pending, approval_gates, automations = buckets
    name = str(item.get("context") or item.get("name") or "unnamed")
    state = str(item.get("state") or "").upper()
    if state == "SUCCESS":
        passed.append(name)
        return name, "pass"
    if _name_matches(name, _APPROVAL_GATE_TOKENS):
        approval_gates.append(name)
        return name, None
    if state in _STATUS_FAIL:
        failed.append(f"{name} ({state.lower()})")
        return name, "fail"
    _record_pending(pending, automations, name, name)
    return name, "queued" if state == "EXPECTED" else "running"


def _classify_check_run(item: dict[str, Any], buckets: tuple[list[str], ...]) -> tuple[str, Optional[str]]:
    """Bucket one check run; ``(name, check_details status)`` (``None`` for an owner-approval gate)."""
    passed, failed, pending, approval_gates, automations = buckets
    name = str(item.get("name") or item.get("context") or "unnamed")
    status = str(item.get("status") or "").upper()
    conclusion = str(item.get("conclusion") or "").upper()
    if conclusion in _CHECK_PASS:
        passed.append(name)
        return name, "skipped" if conclusion == "SKIPPED" else "pass"
    if conclusion in _APPROVAL_GATE_CONCLUSIONS or _name_matches(name, _APPROVAL_GATE_TOKENS):
        approval_gates.append(name)
        return name, None
    if conclusion in _CHECK_FAIL:
        failed.append(f"{name} ({conclusion.lower()})")
        return name, "fail"
    label = name if not conclusion or status in _PENDING_STATUSES else f"{name} ({conclusion.lower()})"
    _record_pending(pending, automations, name, label)
    return name, "running" if status == "IN_PROGRESS" else "queued"


def _check_duration(item: dict[str, Any]) -> Optional[float]:
    """``completedAt - startedAt`` in seconds of a finished check run, else ``None`` (missing or malformed times)."""
    try:
        started = datetime.fromisoformat(str(item["startedAt"]).replace("Z", "+00:00"))
        completed = datetime.fromisoformat(str(item["completedAt"]).replace("Z", "+00:00"))
        return duration_or_none((completed - started).total_seconds())
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _classify_contexts(
    contexts: list[Any], details: Optional[list[dict[str, Any]]] = None,
) -> tuple[list[str], list[str], list[str], list[str], list[str]]:
    """Split check contexts into ``(passed, failed, pending, approval_gates, pending_review_automations)``.

    Passing checks always land in ``passed``. Non-passing owner-approval checks (``ACTION_REQUIRED`` or an
    approval-token name) land only in ``approval_gates``. Pending review-automation checks stay in
    ``pending`` and are also listed in ``pending_review_automations``. ``details`` (when given) receives one
    ``{name, status: pass|fail|running|queued|skipped, optional, duration_s, url}`` row per CI check (approval gates
    excluded; ``url`` is the forge's raw ``detailsUrl`` / ``targetUrl``, filtered by the gate snapshot).
    """
    passed: list[str] = []
    failed: list[str] = []
    pending: list[str] = []
    approval_gates: list[str] = []
    automations: list[str] = []
    buckets = (passed, failed, pending, approval_gates, automations)
    for item in contexts:
        if not isinstance(item, dict):
            continue
        classify = _classify_status_context if _is_status_context(item) else _classify_check_run
        name, status = classify(item, buckets)
        if details is not None and status is not None:
            details.append({"name": name, "status": status, "optional": False, "duration_s": _check_duration(item),
                            "url": item.get("detailsUrl") or item.get("targetUrl") or None})
    return passed, failed, pending, approval_gates, automations


def fetch_head_branch_quietly(cwd: Path, remote: str, head_branch: Optional[str]) -> None:
    """Fetch ``head_branch`` into ``<remote>/<head_branch>`` when it is a valid branch name; never raises on a bad one."""
    if not head_branch:
        return
    try:
        fetch_branch(cwd, remote, validate_default_branch(str(head_branch)))
    except ValueError:
        pass


def _fetch_gate_refs(
    cwd: Optional[Path],
    *,
    head_sha: Optional[str],
    head_branch: Optional[str],
    base_branch: str,
    entry: Optional[Mapping[str, Any]],
    change_id: Any,
    remote: str,
) -> None:
    """Best-effort fetch of ``<remote>/<base>`` and the Change head commit for local gate checks.

    The head branch is tried first, but a fork Change's head branch may be absent from ``remote`` or collide with an
    unrelated branch on it (e.g. ``main``), so the forge's head ref (`forge.change_head_refspec`: GitHub
    ``refs/pull/<n>/head``, GitLab ``refs/merge-requests/<iid>/head``) is fetched whenever the exact head commit is
    still missing afterwards.
    """
    if cwd is None:
        return
    try:
        fetch_branch(cwd, remote, validate_default_branch(base_branch))
        if not head_sha:
            return
        head = validate_git_ref(str(head_sha), "head_sha")
        if verify_commit(cwd, head):
            return
        try:
            fetch_head_branch_quietly(cwd, remote, head_branch)
        except (OSError, subprocess.SubprocessError):
            pass  # a timed-out or unlaunchable branch fetch still falls through to the forge head ref
        if not verify_commit(cwd, head):
            fetch_change_head(cwd, remote, entry, change_id)
    except (ValueError, OSError, subprocess.SubprocessError):
        return


def _local_trunk_drift(
    cwd: Optional[Path],
    *,
    head_sha: Optional[str],
    base_branch: str,
    default_branch: str,
    remote: str,
    workflow_globs: Optional[tuple[str, ...]] = None,
) -> Optional[dict[str, Any]]:
    """Run `assess_trunk_drift` only when the checkout resolves both `<remote>/<base>` and the PR head."""
    if cwd is None or not head_sha:
        return None
    try:
        head = validate_git_ref(str(head_sha), "head_sha")
        base = validate_default_branch(base_branch)
        if not verify_commit(cwd, f"refs/remotes/{remote}/{base}") or not verify_commit(cwd, head):
            return None
    except (ValueError, OSError, subprocess.SubprocessError):
        return None
    if workflow_globs is None:
        return assess_trunk_drift(cwd, head, base_branch=base, default_branch=default_branch, remote=remote)
    return assess_trunk_drift(cwd, head, base_branch=base, default_branch=default_branch, remote=remote,
                              workflow_globs=workflow_globs)


def _gate_patch_continuity(
    cwd: Optional[Path],
    verified_head_sha: str,
    head_sha: Optional[str],
    *,
    base_branch: str,
    remote: str,
) -> dict[str, Any]:
    if head_sha and verified_head_sha == head_sha:
        return {
            "ok": True,
            "continuous": True,
            "same_commit": True,
            "verified_sha": verified_head_sha,
            "head_sha": head_sha,
            "reason": "same commit",
        }
    unavailable = {"ok": False, "continuous": False, "verified_sha": verified_head_sha, "head_sha": head_sha}
    if cwd is None:
        return {**unavailable, "error": "local checkout not registered or missing"}
    if not head_sha:
        return {**unavailable, "error": "live PR head_sha unavailable"}
    try:
        if not verify_commit(cwd, validate_git_ref(verified_head_sha, "verified_head_sha")):
            return {**unavailable, "error": f"verified commit {verified_head_sha} is not available locally"}
        if not verify_commit(cwd, validate_git_ref(str(head_sha), "head_sha")):
            return {**unavailable, "error": f"PR head {head_sha} is not available locally (try fetch=True)"}
        base_ref = f"{remote}/{validate_default_branch(base_branch)}"
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return {**unavailable, "error": str(exc)}
    return verify_patch_continuity(cwd, verified_head_sha, str(head_sha), base_ref=base_ref)


def _gate_result(gate: dict[str, Any]) -> str:
    if not gate.get("ok"):
        return "error"
    return "ready" if gate.get("ready_to_merge") else "blocked"


def record_gate_row(
    decision: str,
    *,
    phase: str,
    repo_spec: str,
    why: str,
    fallback: str,
    evidence: dict[str, Any],
    result: str,
    workstream: Optional[str],
    card_id: Optional[str],
    actor: Optional[str],
) -> Optional[dict[str, Any]]:
    """One best-effort trail row (returned; ``None`` when skipped); prose that merely names an override knob is
    scrubbed from ``why``.

    Recorded under ``trail.best_effort()`` so a held or contended ``trail.db`` lock skips the row
    within a bounded budget instead of stalling the gate or a confirmed merge.
    """
    from ..trail import best_effort, record_transition

    with best_effort():
        return record_transition(
            decision,
            repo_slug=str(repo_spec or ""),
            phase=phase,
            why=scrub_loosening_hints(why, fallback)[:500],
            evidence=evidence,
            result=result,
            workstream=workstream or "",
            card_id=card_id or "",
            actor=actor or "orchestrator",
        )


def _only_waiting_on_ci(gate: dict[str, Any]) -> bool:
    """A healthy gate whose sole blocker is still-pending CI: a wait, not a hold that needs attention."""
    blockers = list(gate.get("blockers") or [])
    return bool(gate.get("ok")) and len(blockers) == 1 and str(blockers[0]).startswith(_PENDING_CHECKS_PREFIX)


def enqueue_gate_hold(repo_spec: str, gate: dict[str, Any], *, decision: str, result: str, reason: str) -> None:
    """Opt-in `gate_hold` summary keyed ``<repo_lower>#<pr_number>`` for a blocked / errored / refused gate."""
    full_repo = str(gate.get("repo") or "").strip()
    pr_number = gate.get("pr_number")
    if not full_repo or isinstance(pr_number, bool) or not isinstance(pr_number, int):
        return
    enqueue_best_effort(
        "gate_hold", f"{full_repo.lower()}#{pr_number}",
        {"decision": decision, "result": result, "reason": scrub_loosening_hints(reason, f"{decision} {result}"),
         "blockers": [scrub_loosening_hints(str(b), "merge gate blocker") for b in gate.get("blockers") or []],
         "blocker_category": gate.get("blocker_category"), "pr_title": gate.get("title")},
        repo_slug=repo_spec,
    )


def record_change_gate(
    repo_spec: str, change_id: Any, gate: dict[str, Any], *,
    workstream: Optional[str], card_id: Optional[str], actor: Optional[str],
) -> None:
    """One ``change_gate`` row (``change_id``: a change number, or a local branch name)."""
    checks = _as_dict(gate.get("checks"))
    blockers = list(gate.get("blockers") or [])
    result = _gate_result(gate)
    why = (
        "All merge gate checks clear"
        if result == "ready"
        else ("; ".join(blockers) if blockers else str(gate.get("error") or "gate inspection failed"))
    )
    record_gate_row(
        "change_gate", phase="gate", repo_spec=repo_spec, why=why, fallback=f"PR gate {result}",
        evidence={
            "change_id": change_id if isinstance(change_id, str) else int(change_id),
            "head_sha": gate.get("head_sha"),
            "url": gate.get("url"),
            "blocker_category": gate.get("blocker_category"),
            "checks_passed": len(checks.get("passed") or []),
            "checks_failed": len(checks.get("failed") or []),
            "checks_pending": len(checks.get("pending") or []),
        },
        result=result, workstream=workstream, card_id=card_id, actor=actor,
    )
    if result != "ready" and not _only_waiting_on_ci(gate):
        enqueue_gate_hold(repo_spec, gate, decision="change_gate", result=result, reason=why)


def _unverified_formal_spec_gate(head: str, reason: str) -> dict[str, Any]:
    """A blocking gate whenever the pinned PR head cannot be checked in the registered checkout (the checkout's
    own ``HEAD`` never vouches for it: the PR head may add `formal_spec` hooks), including an unreadable one."""
    finding = f"required formal_spec hooks cannot be verified at PR head {head}: {reason}"
    return {"checked": False, "ok": False, "blocking": True, "head_sha": head, "formal_specs": [],
            "stale_formal_specs": [], "dead_cover_globs": [], "unresolved_sync_commits": [], "findings": [finding]}


def _local_formal_spec_gate(
    cwd: Optional[Path], *, head_sha: Optional[str], required: bool = False,
) -> Optional[dict[str, Any]]:
    """Read-only `formal_spec` gate at the PR head when the local checkout resolves it, else ``None``.

    ``required`` (a merge pinned to a verified head) never skips silently: an unresolvable head, an unreadable
    committed `.factonio/` file, an unreadable checkout or a failed check is a blocking gate (`_unverified_formal_spec_gate`).
    """
    if cwd is None or not head_sha:
        return None
    head = str(head_sha)
    try:
        head = validate_git_ref(head, "head_sha")
        if not verify_commit(cwd, head):
            return _unverified_formal_spec_gate(head, "the commit is not in the local checkout") if required \
                else None
        return check_formal_specs_at_commit(cwd, head)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return _unverified_formal_spec_gate(head, str(exc)) if required else None


def _head_missing_locally(cwd: Optional[Path], head_sha: Optional[str]) -> bool:
    if cwd is None or not head_sha:
        return False
    try:
        return not verify_commit(cwd, validate_git_ref(str(head_sha), "head_sha"))
    except (ValueError, OSError, subprocess.SubprocessError):
        return True


def _local_gates(
    cwd: Optional[Path],
    *,
    state_u: str,
    head_sha: Optional[str],
    head_branch: Optional[str],
    verified_head_sha: Optional[str],
    check_trunk_drift: bool,
    fetch: bool,
    true_base: str,
    default_branch: str,
    entry: Optional[Mapping[str, Any]],
    change_id: Any,
    remote: str,
    merge_pinned: bool = False,
    workflow_globs: Optional[tuple[str, ...]] = None,
) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """``(trunk_drift, patch_continuity, formal_spec_gate)`` computed from the registered local checkout.

    ``merge_pinned`` (a merge with a verified head) fetches a locally missing PR head even without ``fetch`` and
    never lets the `formal_spec` gate skip silently (`_local_formal_spec_gate` ``required``)."""
    is_open = state_u == "OPEN"
    want_drift = check_trunk_drift and is_open
    pinned_missing = merge_pinned and is_open and _head_missing_locally(cwd, head_sha)
    if (fetch and (is_open or verified_head_sha)) or pinned_missing:
        _fetch_gate_refs(
            cwd, head_sha=head_sha, head_branch=head_branch, base_branch=true_base, entry=entry,
            change_id=change_id, remote=remote,
        )
    trunk_drift: Optional[dict[str, Any]] = None
    if want_drift:
        trunk_drift = _local_trunk_drift(
            cwd, head_sha=head_sha, base_branch=true_base, default_branch=default_branch, remote=remote,
            workflow_globs=workflow_globs,
        )
    patch_continuity: Optional[dict[str, Any]] = None
    if verified_head_sha:
        patch_continuity = _gate_patch_continuity(
            cwd, str(verified_head_sha), head_sha, base_branch=true_base, remote=remote,
        )
    formal_spec_gate = _local_formal_spec_gate(cwd, head_sha=head_sha, required=merge_pinned) if is_open else None
    return trunk_drift, patch_continuity, formal_spec_gate


def inspect_pr_gate(
    repo_spec: str,
    pr_number: int,
    *,
    verified_head_sha: Optional[str] = None,
    check_trunk_drift: bool = True,
    fetch: bool = False,
    remote: str = "origin",
    record_trail: bool = True,
    workstream: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: str = "orchestrator",
    merge_pinned: bool = False,
    source: Optional[str] = "change_gate",
) -> dict[str, Any]:
    """Inspect a numbered Change's (GitHub PR / GitLab MR) merge gate; with ``record_trail`` append one
    ``change_gate`` row to ``trail.db``.

    Internal callers (stack gate, merge, patch-id, restack) pass ``record_trail=False`` so each
    user-facing call records exactly one row. Every result (healthy or failed) is also persisted best-effort as the
    Change's Merge Gate snapshot tagged ``source`` (`capture_change_gate_snapshot`; ``None`` skips it). See
    ``_inspect_pr_gate`` for the gate semantics.
    """
    gate = _inspect_pr_gate(
        repo_spec, pr_number, verified_head_sha=verified_head_sha, check_trunk_drift=check_trunk_drift,
        fetch=fetch, remote=remote, merge_pinned=merge_pinned,
    )
    if source is not None:
        capture_change_gate_snapshot(repo_spec, pr_number, gate, source=source)
    if record_trail:
        record_change_gate(repo_spec, pr_number, gate, workstream=workstream, card_id=card_id, actor=actor)
    return gate


def capture_change_gate_snapshot(repo_spec: str, change_id: Any, gate: dict[str, Any], *,
                                 source: str) -> Optional[dict[str, Any]]:
    """Resolve ``repo_spec`` and persist ``gate`` best-effort as the Change's Merge Gate snapshot
    (`forge.capture_gate_result`); never raises or alters ``gate``. Returns the persisted snapshot (``None``: not
    persisted)."""
    try:
        entry = get_repo(repo_spec)
        full_repo = str(entry["repo"]) if entry else normalize_repo(repo_spec)[0]
    except (KeyError, ValueError) as exc:
        logger.debug("factonio gate snapshot: capture skipped: %s", exc)
        return None
    return capture_gate_result(entry, full_repo, change_id, gate, source=source)


def _paginate_threads(
    full_repo: str, pr_number: int, data: dict[str, Any], host: Optional[str] = None,
) -> tuple[list[Any], bool]:
    threads, threads_more, threads_cursor = _connection(data.get("reviewThreads"))
    pages = 1
    while threads_more and threads_cursor and pages < _PR_GATE_MAX_PAGES:
        page = gate_graphql(full_repo, pr_number, threadsCursor=threads_cursor, **gh_call_kwargs(host))
        nodes, threads_more, threads_cursor = _connection(page.get("reviewThreads"))
        threads.extend(nodes)
        pages += 1
    return threads, bool(threads_more and threads_cursor)


def _paginate_contexts(
    full_repo: str, pr_number: int, rollup: Optional[dict[str, Any]], host: Optional[str] = None,
) -> tuple[list[Any], bool]:
    contexts, ctx_more, ctx_cursor = _connection((rollup or {}).get("contexts"))
    pages = 1
    while ctx_more and ctx_cursor and pages < _PR_GATE_MAX_PAGES:
        page = gate_graphql(full_repo, pr_number, contextsCursor=ctx_cursor, **gh_call_kwargs(host))
        nodes, ctx_more, ctx_cursor = _connection((_head_rollup(page) or {}).get("contexts"))
        contexts.extend(nodes)
        pages += 1
    return contexts, bool(ctx_more and ctx_cursor)


_OVERLAP_WAIVER_REASON = "overlap_rebase_policy=conflicts_only; GitHub reports MERGEABLE"


def evaluate_overlap_rebase_drift(
    trunk_drift: Optional[dict[str, Any]],
    *,
    overlap_rebase_policy: str,
    mergeable_u: str,
    merge_state_u: str,
) -> Optional[dict[str, Any]]:
    """Apply the Merge Gate ``overlap_rebase_policy`` to an `assess_trunk_drift` result (pure, non-mutating).

    Only ``conflicts_only`` + ``policy == "overlap_rebase_required"`` + GitHub ``MERGEABLE`` (and a merge
    state other than ``DIRTY`` / ``CONFLICTING``) waives the rebase: ``policy`` becomes ``overlap_allowed`` and
    ``rebase_required`` ``False`` while ``overlapping_files`` / ``has_overlap`` are preserved. Any other policy
    value is treated as ``strict``; ``workflow_rebase_required``, ``generated_rebase_required`` and unknown
    mergeability are never waived. Any ``generated_overlapping_files`` entry (mixed hand-authored + generated
    overlap) or a ``generated_attr_checked`` other than ``True`` also keeps the rebase; a drift dict that omits
    ``generated_attr_checked`` predates the attribute lookup and is judged on the other conditions.
    """
    if not isinstance(trunk_drift, dict):
        return trunk_drift
    effective = "conflicts_only" if overlap_rebase_policy == "conflicts_only" else "strict"
    out = dict(trunk_drift)
    github_mergeable = mergeable_u == "MERGEABLE" and merge_state_u not in {"DIRTY", "CONFLICTING"}
    no_generated_overlap = (
        not out.get("generated_overlapping_files") and out.get("generated_attr_checked", True) is True
    )
    waive = (
        effective == "conflicts_only"
        and bool(out.get("ok"))
        and out.get("policy") == "overlap_rebase_required"
        and github_mergeable
        and no_generated_overlap
    )
    if waive:
        out["policy"] = "overlap_allowed"
        out["rebase_required"] = False
    out["overlap_rebase_policy"] = effective
    out["overlap_waived"] = waive
    out["waiver_reason"] = _OVERLAP_WAIVER_REASON if waive else None
    return out


_MERGEABLE_RETRY_DELAY_S = 1.5


def _should_retry_mergeable(
    overlap_rebase_policy: str, trunk_drift: Optional[dict[str, Any]], mergeable_u: str,
) -> bool:
    return (
        overlap_rebase_policy == "conflicts_only"
        and mergeable_u == "UNKNOWN"
        and isinstance(trunk_drift, dict)
        and trunk_drift.get("policy") == "overlap_rebase_required"
    )


def _refresh_unknown_mergeable(
    full_repo: str,
    pr_number: int,
    *,
    overlap_rebase_policy: str,
    trunk_drift: Optional[dict[str, Any]],
    mergeable_u: str,
    merge_state_u: str,
    raw_mergeable: Any,
    raw_merge_state: Any,
    host: Optional[str] = None,
) -> tuple[str, str, Any, Any]:
    """Re-query GitHub once when `conflicts_only` hits transient `mergeable=UNKNOWN` on an overlap PR."""
    if not _should_retry_mergeable(overlap_rebase_policy, trunk_drift, mergeable_u):
        return mergeable_u, merge_state_u, raw_mergeable, raw_merge_state
    _facade._graphql_sleep(_MERGEABLE_RETRY_DELAY_S)
    try:
        refreshed = gate_graphql(full_repo, pr_number, **gh_call_kwargs(host))
    except (GateQueryError, OSError, subprocess.SubprocessError):
        return mergeable_u, merge_state_u, raw_mergeable, raw_merge_state
    new_m, new_s = refreshed.get("mergeable"), refreshed.get("mergeStateStatus")
    return str(new_m or "").upper(), str(new_s or "").upper(), new_m, new_s


def _resolve_gate_overlap_policy(repo_entry: Optional[dict[str, Any]]) -> str:
    """Effective ``overlap_rebase_policy`` for the gate; invalid or unreadable config fails closed to ``strict``."""
    try:
        return resolve_overlap_rebase_policy(repo=repo_entry)
    except ValueError:
        return "strict"


def _gate_conflicts(
    categories: dict[str, list[str]], mergeable_u: str, merge_state_u: str, trunk_drift: Optional[dict[str, Any]],
) -> None:
    if mergeable_u == "CONFLICTING" or merge_state_u in {"DIRTY", "CONFLICTING"}:
        categories["conflicts"].append("PR has merge conflicts")
    if trunk_drift and trunk_drift.get("ok") and trunk_drift.get("rebase_required"):
        files = trunk_drift.get("workflow_files") or trunk_drift.get("overlapping_files") or []
        categories["conflicts"].append(
            f"Trunk drift requires rebase ({trunk_drift.get('policy')}): "
            + (", ".join(files[:10]) if files else f"{trunk_drift.get('trunk_ref')} moved")
        )


def _gate_ci(
    categories: dict[str, list[str]],
    failed: list[str],
    pending: list[str],
    contexts_truncated: bool,
    *,
    merge_blocked_by_rollup: bool,
    head_rollup_state: Optional[str],
    formal_spec_gate: Optional[dict[str, Any]] = None,
) -> None:
    if formal_spec_gate and formal_spec_gate.get("blocking"):
        categories["ci_failed"].extend(f"formal_spec gate: {f}" for f in formal_spec_gate.get("findings") or [])
    if failed:
        categories["ci_failed"].append("Failed checks: " + ", ".join(failed))
    if contexts_truncated:
        categories["ci_failed"].append(f"Check contexts exceed {_PR_GATE_MAX_PAGES} pages; check status is incomplete")
    if merge_blocked_by_rollup:
        categories["ci_failed"].append(f"Merge blocked with head statusCheckRollup={head_rollup_state}")
    if pending:
        categories["ci_pending"].append(_PENDING_CHECKS_PREFIX + ", ".join(pending))


def _is_merge_blocked_by_gate(
    merge_state_u: str,
    failed: list[str],
    pending: list[str],
    contexts_truncated: bool,
    head_rollup_state: Optional[str],
) -> bool:
    """``BLOCKED`` with green CI: branch protection, a ruleset or a required review holds the merge."""
    return (
        merge_state_u == "BLOCKED"
        and not failed
        and not pending
        and not contexts_truncated
        and head_rollup_state not in _ROLLUP_FAIL
    )


def _gate_human_approval(
    categories: dict[str, list[str]],
    state: Any,
    state_u: str,
    is_draft: bool,
    review_decision_u: str,
    approval_gates: list[str],
    *,
    merge_blocked_by_gate: bool = False,
) -> None:
    if state_u != "OPEN":
        categories["human_approval"].append(f"PR state is {state}")
    if is_draft:
        categories["human_approval"].append("PR is still a draft")
    if review_decision_u in {"CHANGES_REQUESTED", "REVIEW_REQUIRED"}:
        categories["human_approval"].append(f"Review decision is {review_decision_u}")
    if approval_gates:
        categories["human_approval"].append("Approval gate required: " + ", ".join(approval_gates))
    if merge_blocked_by_gate:
        categories["human_approval"].append("Merge blocked by branch protection, ruleset, or required review (mergeStateStatus=BLOCKED)")


_GateQuery = tuple[dict[str, Any], list[Any], bool, Optional[dict[str, Any]], list[Any], bool]


def _query_gate(full_repo: str, pr_number: int, host: Optional[str]) -> _GateQuery | str:
    """``(data, threads, threads_truncated, rollup, contexts, contexts_truncated)`` or the error message."""
    try:
        data = gate_graphql(full_repo, pr_number, **gh_call_kwargs(host))
        threads, threads_truncated = _paginate_threads(full_repo, pr_number, data, host)
        rollup = _head_rollup(data)
        contexts, contexts_truncated = _paginate_contexts(full_repo, pr_number, rollup, host)
    except GateQueryError as exc:
        return str(exc)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"gh api graphql failed: {exc}"
    return data, threads, threads_truncated, rollup, contexts, contexts_truncated


_FORGE_MERGEABLE = {True: "MERGEABLE", False: "CONFLICTING", None: "UNKNOWN"}
_FORGE_REVIEW = {True: "APPROVED", False: "REVIEW_REQUIRED", None: None}


def _forge_thread(thread: Any) -> dict[str, Any]:
    return {"id": thread.thread_id, "path": thread.path, "author": thread.author, "is_review_bot": thread.is_review_bot,
            "comment_id": thread.comment_id, "body": _thread_snippet(thread.body)}


def forge_gate_categories(state: ChangeState, trunk_drift: Optional[dict[str, Any]],
                          formal_spec_gate: Optional[dict[str, Any]]) -> dict[str, list[str]]:
    """Pure: the `BLOCKER_CATEGORIES` of a forge-neutral `ChangeState` (GitLab / local), same wording as GitHub."""
    checks = {s: [c.name for c in state.checks if c.status == s] for s in ("fail", "pending")}
    categories: dict[str, list[str]] = {cat: [] for cat in BLOCKER_CATEGORIES}
    _gate_conflicts(categories, _FORGE_MERGEABLE[state.mergeable], "", trunk_drift)
    if state.review_threads:
        categories["review_threads"].append(f"Unresolved review threads ({len(state.review_threads)})")
    _gate_ci(categories, checks["fail"], checks["pending"], False, merge_blocked_by_rollup=False,
             head_rollup_state=None, formal_spec_gate=formal_spec_gate)
    _gate_human_approval(categories, state.state.upper(), state.state.upper(), state.draft,
                         str(_FORGE_REVIEW[state.approved] or ""), [])
    return categories


_FORGE_DETAIL_STATUS = {"pass": "pass", "fail": "fail", "pending": "queued", "skipped": "skipped"}


def _forge_check_detail(check: ChangeCheck) -> dict[str, Any]:
    return {"name": check.name, "status": _FORGE_DETAIL_STATUS[check.status], "optional": check.optional,
            "duration_s": check.duration_s, "url": check.url}


def inspect_forge_gate(
    repo_spec: str, entry: dict[str, Any], change_id: Any, *, verified_head_sha: Optional[str],
    check_trunk_drift: bool, fetch: bool, remote: str, merge_pinned: bool, source: Optional[str] = None,
) -> dict[str, Any]:
    """The Merge Gate of a GitLab merge request or a local branch Change through its `ports.ForgeAdapter`, in the
    same result shape as the GitHub gate (local checks: trunk drift, patch continuity, `formal_spec` gate).

    With a ``source``, a numbered (non-local) Change's result is also persisted best-effort as its Merge Gate
    snapshot (`capture_change_gate_snapshot`); `inspect_pr_gate` captures GitLab results itself, so its internal
    call passes none."""
    gate = _inspect_forge_gate(repo_spec, entry, change_id, verified_head_sha=verified_head_sha,
                               check_trunk_drift=check_trunk_drift, fetch=fetch, remote=remote,
                               merge_pinned=merge_pinned)
    if source is not None and isinstance(gate.get("pr_number"), int):
        capture_change_gate_snapshot(repo_spec, gate["pr_number"], gate, source=source)
    return gate


def _inspect_forge_gate(
    repo_spec: str, entry: dict[str, Any], change_id: Any, *, verified_head_sha: Optional[str],
    check_trunk_drift: bool, fetch: bool, remote: str, merge_pinned: bool,
) -> dict[str, Any]:
    forge, full_repo = repo_forge_id(entry), str(entry["repo"])
    try:
        state = inspect_forge_change(entry, change_id)
    except FORGE_ERRORS as exc:
        return {"ok": False, "forge": forge, "repo": full_repo, "change_id": change_id,
                "pr_number": change_id if isinstance(change_id, int) else None, "error": str(exc)}
    default_branch = str(entry.get("default_branch") or "main")
    state_u = state.state.upper()
    _, cwd = registered_checkout(repo_spec)
    trunk_drift, patch_continuity, formal_spec_gate = _local_gates(
        cwd, state_u=state_u, head_sha=state.head_sha, head_branch=state.head_branch,
        verified_head_sha=verified_head_sha, check_trunk_drift=check_trunk_drift and forge != "local",
        fetch=fetch and forge != "local", true_base=state.base_branch or default_branch, default_branch=default_branch,
        entry=entry, change_id=state.change_id, remote=remote, merge_pinned=merge_pinned,
        workflow_globs=repo_forge(entry).workflow_globs,
    )
    trunk_drift = evaluate_overlap_rebase_drift(
        trunk_drift, overlap_rebase_policy=_resolve_gate_overlap_policy(entry),
        mergeable_u=_FORGE_MERGEABLE[state.mergeable], merge_state_u="",
    )
    categories = forge_gate_categories(state, trunk_drift, formal_spec_gate)
    blockers = [b for cat in BLOCKER_CATEGORIES for b in categories[cat]]
    return {
        "ok": True, "forge": forge, "repo": full_repo, "change_id": state.change_id,
        "pr_number": state.change_id if isinstance(state.change_id, int) else None, "url": state.url, "title": None,
        "state": state_u, "is_draft": state.draft, "head_branch": state.head_branch, "head_sha": state.head_sha,
        "base_branch": state.base_branch, "mergeable": _FORGE_MERGEABLE[state.mergeable], "merge_state_status": None,
        "checks": {"passed": [c.name for c in state.checks if c.status in ("pass", "skipped")],
                   "failed": [c.name for c in state.checks if c.status == "fail"],
                   "pending": [c.name for c in state.checks if c.status == "pending"]},
        "check_details": [_forge_check_detail(c) for c in state.checks], "threads_truncated": False,
        "checks_green": not categories["ci_failed"] and not categories["ci_pending"], "contexts_truncated": False,
        "ready_to_merge": not blockers, "blockers": blockers, "review_decision": _FORGE_REVIEW[state.approved],
        "unresolved_threads": [_forge_thread(t) for t in state.review_threads],
        "blocker_category": next((cat for cat in BLOCKER_CATEGORIES if categories[cat]), None),
        "head_rollup_state": None, "default_branch": default_branch,
        "is_stacked": bool(state.base_branch and state.base_branch != default_branch), "approval_gates": [],
        "review_automation_running": False, "pending_review_automations": [],
        "had_previous_passing_ci": state.had_previous_passing_ci is True,
        "trunk_drift": trunk_drift, "overlap_rebase_policy": _resolve_gate_overlap_policy(entry),
        "patch_continuity": patch_continuity, "formal_spec_gate": formal_spec_gate,
        "blocker_categories": {cat: list(categories[cat]) for cat in BLOCKER_CATEGORIES},
    }


def _inspect_pr_gate(
    repo_spec: str,
    pr_number: int,
    *,
    verified_head_sha: Optional[str] = None,
    check_trunk_drift: bool = True,
    fetch: bool = False,
    remote: str = "origin",
    merge_pinned: bool = False,
) -> dict[str, Any]:
    """Inspect a GitHub PR's exact HEAD, merge state, review threads, and CI checks via GraphQL.

    Uses ``gh api graphql`` with cursor pagination for review threads and head-commit
    check contexts (each capped at 20 pages of 100). Blockers are classified into
    ``BLOCKER_CATEGORIES`` in strict priority order: ``conflicts`` (merge conflicts /
    rebase-required trunk drift), ``review_threads`` (unresolved review threads), ``ci_failed``
    (failing CI), ``human_approval`` (closed/merged, draft, changes or review required,
    owner-approval gates, ``BLOCKED`` by branch protection/rulesets while CI is green), and
    ``ci_pending`` (pending checks).

    ``trunk_drift`` is computed only when a registered local checkout resolves both
    ``<remote>/<base_branch>`` and the live head (``fetch=True`` fetches them first);
    otherwise it is ``None``. ``patch_continuity`` is computed when ``verified_head_sha``
    is supplied. ``formal_spec_gate`` is the read-only `check_formal_specs_at_commit` result at
    the head of an open PR whose checkout resolves it (else ``None``); blocking findings
    (stale, dead-cover or unresolved required `formal_spec` hooks) are ``ci_failed`` blockers. With ``merge_pinned`` (the
    merge path) a PR head missing locally is fetched, and one that stays unresolvable while the checkout declares
    required `formal_spec` hooks is a ``ci_failed`` blocker instead of a silent skip.
    """
    remote = validate_remote(remote)
    repo_entry = get_repo(repo_spec)
    if repo_entry is not None and repo_forge_id(repo_entry) == "gitlab":
        return inspect_forge_gate(
            repo_spec, repo_entry, pr_number, verified_head_sha=verified_head_sha, check_trunk_drift=check_trunk_drift,
            fetch=fetch, remote=remote, merge_pinned=merge_pinned,
        )
    full_repo = str(repo_entry["repo"]) if repo_entry else normalize_repo(repo_spec)[0]
    identity = repo_entry or {"repo": full_repo}
    if is_local_only_repo(identity):
        return {"ok": False, "repo": full_repo, "pr_number": int(pr_number), "local_only": True,
                "error": local_only_error(identity, "the PR gate")}
    host = repo_host(repo_entry)
    queried = _query_gate(full_repo, int(pr_number), host)
    if isinstance(queried, str):
        return {"ok": False, "repo": full_repo, "pr_number": int(pr_number), "error": queried}
    data, threads, threads_truncated, rollup, contexts, contexts_truncated = queried

    unresolved_threads = [
        _normalize_thread(n) for n in threads if isinstance(n, dict) and not n.get("isResolved")
    ]
    check_details: list[dict[str, Any]] = []
    passed, failed, pending, approval_gates, pending_automations = _classify_contexts(contexts, check_details)
    head_rollup_state = str((rollup or {}).get("state") or "").upper() or None

    state = data.get("state")
    state_u = str(state or "").upper()
    is_draft = bool(data.get("isDraft"))
    mergeable_u = str(data.get("mergeable") or "").upper()
    merge_state_u = str(data.get("mergeStateStatus") or "").upper()
    review_decision = data.get("reviewDecision") or None
    review_decision_u = str(review_decision or "").upper()
    head_sha = data.get("headRefOid")
    base_branch = data.get("baseRefName")
    default_branch = str(data.get("_default_branch") or (repo_entry or {}).get("default_branch") or "main")
    true_base = str(base_branch or default_branch)

    _, cwd = registered_checkout(repo_spec) if repo_entry else (None, None)
    trunk_drift, patch_continuity, formal_spec_gate = _local_gates(
        cwd, state_u=state_u, head_sha=head_sha, head_branch=data.get("headRefName"),
        verified_head_sha=verified_head_sha, check_trunk_drift=check_trunk_drift, fetch=fetch, true_base=true_base,
        default_branch=default_branch, entry=repo_entry, change_id=int(pr_number), remote=remote,
        merge_pinned=merge_pinned,
    )

    overlap_rebase_policy = _resolve_gate_overlap_policy(repo_entry)
    mergeable_u, merge_state_u, raw_mergeable, raw_merge_state = _refresh_unknown_mergeable(
        full_repo, int(pr_number),
        overlap_rebase_policy=overlap_rebase_policy, trunk_drift=trunk_drift,
        mergeable_u=mergeable_u, merge_state_u=merge_state_u,
        raw_mergeable=data.get("mergeable"), raw_merge_state=data.get("mergeStateStatus"), host=host,
    )
    trunk_drift = evaluate_overlap_rebase_drift(
        trunk_drift, overlap_rebase_policy=overlap_rebase_policy, mergeable_u=mergeable_u, merge_state_u=merge_state_u,
    )

    # A BLOCKED/failing rollup is the approval gate's doing when every actual CI check is clean.
    rollup_from_approval = bool(approval_gates) and not failed and not pending and not contexts_truncated

    categories: dict[str, list[str]] = {cat: [] for cat in BLOCKER_CATEGORIES}
    _gate_conflicts(categories, mergeable_u, merge_state_u, trunk_drift)
    if unresolved_threads:
        categories["review_threads"].append(f"Unresolved review threads ({len(unresolved_threads)})")
    if threads_truncated:
        categories["review_threads"].append(
            f"Review threads exceed {_PR_GATE_MAX_PAGES} pages; unresolved count may be incomplete"
        )
    _gate_ci(
        categories, failed, pending, contexts_truncated,
        merge_blocked_by_rollup=(
            merge_state_u == "BLOCKED" and head_rollup_state in _ROLLUP_FAIL and not rollup_from_approval
        ),
        head_rollup_state=head_rollup_state,
        formal_spec_gate=formal_spec_gate,
    )
    _gate_human_approval(
        categories, state, state_u, is_draft, review_decision_u, approval_gates,
        merge_blocked_by_gate=_is_merge_blocked_by_gate(
            merge_state_u, failed, pending, contexts_truncated, head_rollup_state,
        ),
    )

    blockers = [b for cat in BLOCKER_CATEGORIES for b in categories[cat]]
    blocker_category = next((cat for cat in BLOCKER_CATEGORIES if categories[cat]), None)
    checks_green = (
        not failed
        and not pending
        and not contexts_truncated
        and (head_rollup_state not in _ROLLUP_FAIL or rollup_from_approval)
    )
    return {
        "ok": True,
        "forge": "github",
        "repo": full_repo,
        "change_id": int(data.get("number") or pr_number),
        "pr_number": int(data.get("number") or pr_number),
        "url": data.get("url"),
        "title": data.get("title"),
        "state": state,
        "is_draft": is_draft,
        "head_branch": data.get("headRefName"),
        "head_sha": head_sha,
        "base_branch": base_branch,
        "mergeable": raw_mergeable,
        "merge_state_status": raw_merge_state,
        "checks": {"passed": passed, "failed": failed, "pending": pending},
        "check_details": check_details,
        "checks_green": checks_green,
        "contexts_truncated": contexts_truncated,
        "ready_to_merge": not blockers,
        "blockers": blockers,
        "review_decision": review_decision,
        "unresolved_threads": unresolved_threads,
        "threads_truncated": threads_truncated,
        "blocker_category": blocker_category,
        "head_rollup_state": head_rollup_state,
        "default_branch": default_branch,
        "is_stacked": bool(base_branch and base_branch != default_branch),
        "approval_gates": approval_gates,
        "review_automation_running": bool(pending_automations),
        "pending_review_automations": pending_automations,
        "had_previous_passing_ci": _had_previous_passing_ci(data),
        "trunk_drift": trunk_drift,
        "overlap_rebase_policy": overlap_rebase_policy,
        "patch_continuity": patch_continuity,
        "formal_spec_gate": formal_spec_gate,
        "blocker_categories": {cat: list(categories[cat]) for cat in BLOCKER_CATEGORIES},
    }


@dataclass(frozen=True)
class StackBlockerCategory:
    """One stack-gate blocker category: summary key, priority (1 = highest), and the stack's next action."""

    key: str
    priority: int
    next_action: str


# Category-major order across a stack, mirroring ``BLOCKER_CATEGORIES``.
_STACK_BLOCKER_CATEGORIES: tuple[StackBlockerCategory, ...] = (
    StackBlockerCategory("conflicts", 1, "resolve_conflicts_or_rebase"),
    StackBlockerCategory("review_threads", 2, "triage_review_threads"),
    StackBlockerCategory("ci_failed", 3, "fix_or_rerun_failed_ci"),
    StackBlockerCategory("human_approval", 4, "human_gate"),
    StackBlockerCategory("ci_pending", 5, "wait_for_pending_checks"),
)
_STACK_CATEGORY_BY_KEY = {category.key: category for category in _STACK_BLOCKER_CATEGORIES}


def _index_stack_heads(gates: dict[int, dict[str, Any]], numbers: list[int], warnings: list[str]) -> dict[str, int]:
    by_head: dict[str, int] = {}
    for n in numbers:
        head = gates[n].get("head_branch")
        if head:
            if head in by_head:
                warnings.append(f"PRs #{by_head[head]} and #{n} share head branch {head!r}")
            by_head.setdefault(str(head), n)
    return by_head


def _stack_links(
    gates: dict[int, dict[str, Any]], numbers: list[int], by_head: dict[str, int]
) -> tuple[dict[int, Optional[int]], dict[int, list[int]]]:
    parent: dict[int, Optional[int]] = {}
    for n in numbers:
        p = by_head.get(str(gates[n].get("base_branch") or ""))
        parent[n] = p if p is not None and p != n else None
    children: dict[int, list[int]] = {n: [] for n in numbers}
    for n in numbers:
        p = parent[n]
        if p is not None:
            children[p].append(n)
    return parent, children


def _walk_stack(
    numbers: list[int], parent: dict[int, Optional[int]], children: dict[int, list[int]], warnings: list[str]
) -> tuple[list[int], set[int]]:
    order: list[int] = []
    seen: set[int] = set()
    for root in (n for n in numbers if parent[n] is None):
        stack = [root]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            order.append(cur)
            kids = [k for k in children[cur] if k not in seen]
            if len(kids) > 1:
                warnings.append(f"PR #{cur} has multiple stacked children {kids}; stack is a tree")
            stack.extend(reversed(kids))
    return order, seen


def _order_stack(gates: dict[int, dict[str, Any]], numbers: list[int]) -> tuple[list[int], list[str]]:
    """Order PRs root-to-tip via ``base_branch -> head_branch`` links; cycle-safe (never loops)."""
    warnings: list[str] = []
    by_head = _index_stack_heads(gates, numbers, warnings)
    parent, children = _stack_links(gates, numbers, by_head)
    order, seen = _walk_stack(numbers, parent, children, warnings)
    leftover = [n for n in numbers if n not in seen]
    if leftover:
        warnings.append(f"Stack cycle detected among PRs {leftover}; appended in input order")
        order.extend(leftover)
    return order, warnings


def _record_stack_gate(
    repo_spec: str, stack: dict[str, Any], pr_numbers: list[int], *,
    workstream: Optional[str], card_id: Optional[str], actor: Optional[str],
) -> None:
    result = _gate_result(stack)
    next_action = _as_dict(stack.get("next_action"))
    if result == "ready":
        why = "All stacked PRs clear every merge gate category"
    elif result == "error":
        why = str(stack.get("error") or "stack gate inspection failed")
    else:
        why = f"next_action={next_action.get('action')} on PR #{next_action.get('pr_number')}: " + "; ".join(
            str(b) for b in (next_action.get("blockers") or [])
        )
    record_gate_row(
        "change_gate", phase="gate", repo_spec=repo_spec, why=why, fallback=f"Stack gate {result}",
        evidence={
            "stack_change_ids": pr_numbers,
            "order": stack.get("order"),
            "contiguous_ready_run": stack.get("contiguous_ready_run"),
            "ceiling": stack.get("ceiling"),
            "highest_blocker_category": stack.get("highest_blocker_category"),
        },
        result=result, workstream=workstream, card_id=card_id, actor=actor,
    )


def inspect_stack_gate(
    repo_spec: str,
    pr_numbers: Any,
    *,
    check_trunk_drift: bool = True,
    fetch: bool = False,
    remote: str = "origin",
    record_trail: bool = True,
    workstream: Optional[str] = None,
    card_id: Optional[str] = None,
    actor: str = "orchestrator",
) -> dict[str, Any]:
    """Gate a PR stack; with ``record_trail`` append one stack ``change_gate`` row (never per-PR rows).

    Invalid ``pr_numbers`` raise ``ValueError`` before any row is written. See ``_inspect_stack_gate``.
    """
    stack = _inspect_stack_gate(
        repo_spec, pr_numbers, check_trunk_drift=check_trunk_drift, fetch=fetch, remote=remote,
    )
    if record_trail:
        numbers = list(stack.get("pr_numbers") or pr_numbers)
        _record_stack_gate(repo_spec, stack, numbers, workstream=workstream, card_id=card_id, actor=actor)
    return stack


def _validate_stack_numbers(pr_numbers: Any) -> list[int]:
    if isinstance(pr_numbers, (str, bytes)) or not isinstance(pr_numbers, (list, tuple)):
        raise ValueError(f"pr_numbers must be a non-empty list of positive integers; got {pr_numbers!r}")
    numbers: list[int] = []
    for value in pr_numbers:
        n = validate_pr_number(value, "pr_numbers")
        if n not in numbers:
            numbers.append(n)
    if not numbers:
        raise ValueError("pr_numbers must be a non-empty list of positive integers")
    return numbers


def _stack_gate_buckets(gate: dict[str, Any]) -> dict[str, list[Any]]:
    by_category = gate.get("blocker_categories") or {}
    buckets = {cat: list(by_category.get(cat) or []) for cat in BLOCKER_CATEGORIES}
    if gate.get("review_automation_running") and not buckets["ci_pending"]:
        buckets["ci_pending"] = ["Review automation running: " + ", ".join(gate.get("pending_review_automations") or [])]
    return buckets


def _stack_pr_entry(n: int, position: int, gate: dict[str, Any]) -> dict[str, Any]:
    checks = gate.get("checks") or {}
    return {
        "pr_number": n,
        "position": position,
        "url": gate.get("url"),
        "head_branch": gate.get("head_branch"),
        "base_branch": gate.get("base_branch"),
        "head_sha": gate.get("head_sha"),
        "is_stacked": gate.get("is_stacked"),
        "ready_to_merge": bool(gate.get("ready_to_merge")),
        "blocker_category": gate.get("blocker_category"),
        "blockers": list(gate.get("blockers") or []),
        "pending_checks": list(checks.get("pending") or []),
        "review_automation_running": bool(gate.get("review_automation_running")),
        "pending_review_automations": list(gate.get("pending_review_automations") or []),
        "approval_gates": list(gate.get("approval_gates") or []),
        "trunk_drift_policy": (gate.get("trunk_drift") or {}).get("policy"),
    }


def _collect_stack_prs(
    order: list[int], gates: dict[int, dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    categories_summary: dict[str, list[dict[str, Any]]] = {cat.key: [] for cat in _STACK_BLOCKER_CATEGORIES}
    prs: list[dict[str, Any]] = []
    for position, n in enumerate(order):
        gate = gates[n]
        for key, items in _stack_gate_buckets(gate).items():
            if items:
                categories_summary[key].append({"pr_number": n, "position": position, "blockers": items})
        prs.append(_stack_pr_entry(n, position, gate))
    return prs, categories_summary


def _contiguous_ready_run(prs: list[dict[str, Any]]) -> list[int]:
    run: list[int] = []
    for entry in prs:
        if not entry["ready_to_merge"]:
            break
        run.append(entry["pr_number"])
    return run


def _stack_ceiling(prs: list[dict[str, Any]], run: list[int]) -> Optional[dict[str, Any]]:
    if len(run) >= len(prs):
        return None
    top = prs[len(run)]
    return {k: top[k] for k in ("pr_number", "blocker_category", "blockers", "head_branch", "base_branch", "head_sha")}


def _pending_frontier(prs: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    pending_entry = next((e for e in prs if e["pending_checks"] or e["review_automation_running"]), None)
    if pending_entry is None:
        return None
    return {
        k: pending_entry[k]
        for k in (
            "pr_number", "pending_checks", "pending_review_automations", "review_automation_running",
            "head_branch", "base_branch", "head_sha",
        )
    }


def _stack_next_action(
    categories_summary: dict[str, list[dict[str, Any]]],
    active: list[str], cycle: bool, warnings: list[str], run: list[int],
) -> dict[str, Any]:
    if active:
        key = active[0]
        first = categories_summary[key][0]
        return {
            "action": _STACK_CATEGORY_BY_KEY[key].next_action,
            "category": key,
            "pr_number": first["pr_number"],
            "blockers": first["blockers"],
        }
    if cycle:
        return {"action": "fix_stack_cycle", "category": None, "pr_number": None, "blockers": warnings}
    return {"action": "merge_bottom", "category": None, "pr_number": run[0] if run else None, "blockers": []}


def _inspect_stack_gate(
    repo_spec: str,
    pr_numbers: Any,
    *,
    check_trunk_drift: bool = True,
    fetch: bool = False,
    remote: str = "origin",
) -> dict[str, Any]:
    """Gate a whole PR stack bottom-to-top in category-major order.

    Category order across all PRs: ``conflicts`` (conflicts/drift) -> ``review_threads`` -> ``ci_failed``
    -> ``human_approval`` -> ``ci_pending`` (lowest pending frontier). ``contiguous_ready_run`` is the
    longest ready prefix from the root, ``ceiling`` the first PR above it that blocks, and ``ready_to_merge`` is True only when
    every PR in an acyclic stack is ready.
    """
    remote = validate_remote(remote)
    numbers = _validate_stack_numbers(pr_numbers)

    gates = {
        n: inspect_pr_gate(
            repo_spec, n, check_trunk_drift=check_trunk_drift, fetch=fetch, remote=remote, record_trail=False,
        )
        for n in numbers
    }
    repo_entry = get_repo(repo_spec)
    full_repo = str(repo_entry["repo"]) if repo_entry else normalize_repo(repo_spec)[0]
    errors = {n: str(g.get("error") or "gate inspection failed") for n, g in gates.items() if not g.get("ok")}
    if errors:
        return {
            "ok": False,
            "repo": full_repo,
            "pr_numbers": numbers,
            "error": "; ".join(f"PR #{n}: {msg}" for n, msg in errors.items()),
            "errors": {str(n): msg for n, msg in errors.items()},
            "ready_to_merge": False,
            "prs": [gates[n] for n in numbers],
        }

    order, warnings = _order_stack(gates, numbers)
    cycle = any(w.startswith("Stack cycle") for w in warnings)
    prs, categories_summary = _collect_stack_prs(order, gates)
    run = _contiguous_ready_run(prs)
    active = [cat.key for cat in _STACK_BLOCKER_CATEGORIES if categories_summary[cat.key]]
    return {
        "ok": True,
        "repo": full_repo,
        "pr_numbers": numbers,
        "order": order,
        "cycle_detected": cycle,
        "warnings": warnings,
        "prs": prs,
        "categories_summary": categories_summary,
        "lowest_pending_frontier": _pending_frontier(prs),
        "contiguous_ready_run": run,
        "ceiling": _stack_ceiling(prs, run),
        "highest_blocker_category": active[0] if active else None,
        "next_action": _stack_next_action(categories_summary, active, cycle, warnings, run),
        "ready_to_merge": len(run) == len(prs) and not cycle,
        "gates": {str(n): gates[n] for n in order},
    }
