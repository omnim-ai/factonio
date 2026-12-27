"""GitHub GraphQL PR gate and stack gate: pagination, retry, blocker categories, and trail recording."""

from __future__ import annotations

import logging
import subprocess
import sys
from functools import partial
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import get_repo, resolve_overlap_rebase_policy
from ..harness import check_formal_specs_at_commit
from ..summaries import enqueue_best_effort
from ..foundation.validators import normalize_repo, validate_branch_field, validate_default_branch
from ..foundation.vocabulary import on_fork, scrub_loosening_hints
from ..trail.gate_snapshots import SnapshotUnsaved
from ..verification.deferred_criteria import CHECK_CONCLUSIONS
from ..verification.land_gate import base_refusal
from .git_ops import (
    assess_trunk_drift,
    fetch_branch,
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
from .delivery_proof import retain_read
from .change_diff import github_diff, measure_diff
from .integration_mirror import IntegrationRefused, fetch_commit
from .registry import registered_checkout
from .gate_query import (
    GRAPHQL_RETRY as GRAPHQL_RETRY, GateQueryError, GraphQLRetryPolicy as GraphQLRetryPolicy,
    PR_GATE_MAX_PAGES as _PR_GATE_MAX_PAGES, PR_GATE_QUERY as PR_GATE_QUERY, as_dict as _as_dict,
    connection as _connection, gate_graphql, graphql_sleep_default as graphql_sleep_default,
    head_rollup as _head_rollup,
)
from .gate_rules import (
    BLOCKER_CATEGORIES, BoundChange as BoundChange, bind_gate, FORGE_MERGEABLE as _FORGE_MERGEABLE, FORGE_REVIEW as _FORGE_REVIEW,
    MERGEABLE_RETRY_DELAY_S as _MERGEABLE_RETRY_DELAY_S, REPAIR_EVIDENCE, ROLLUP_FAIL as _ROLLUP_FAIL,
    classify_contexts as _classify_contexts, comment_id as comment_id, effective_rollup_state,
    evaluate_overlap_rebase_drift, latest_check_attempts,
    forge_check_detail as _forge_check_detail, forge_gate_categories, forge_repair_evidence, forge_thread as _forge_thread,
    gate_ci as _gate_ci, gate_conflicts as _gate_conflicts, gate_human_approval as _gate_human_approval,
    gate_result as _gate_result, github_repair_evidence, had_previous_passing_ci as _had_previous_passing_ci,
    is_merge_blocked_by_gate as _is_merge_blocked_by_gate, normalize_thread as _normalize_thread,
    only_waiting_on_ci as _only_waiting_on_ci, raw_conclusion as _raw_conclusion,
    resolve_blocker_category as resolve_blocker_category,
    resolve_highest_blocker_category as resolve_highest_blocker_category,
    should_retry_mergeable as _should_retry_mergeable, unverified_formal_spec_gate as _unverified_formal_spec_gate,
)
from .gate_stack import (
    STACK_BLOCKER_CATEGORIES as _STACK_BLOCKER_CATEGORIES, StackBlockerCategory as StackBlockerCategory,
    collect_stack_prs as _collect_stack_prs, contiguous_ready_run as _contiguous_ready_run,
    order_stack as _order_stack, pending_frontier as _pending_frontier, stack_ceiling as _stack_ceiling,
    stack_next_action as _stack_next_action, validate_stack_numbers as _validate_stack_numbers,
)
# Public names importable from this module before the split.
from ..foundation.ports import ChangeCheck as ChangeCheck, ChangeState as ChangeState
from ..foundation.validators import validate_pr_number as validate_pr_number
from ..foundation.vocabulary import duration_or_none as duration_or_none
from .git_ops import gh_api_args as gh_api_args

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]
logger = logging.getLogger(__name__)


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
    base_sha: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Run `assess_trunk_drift` only when the checkout resolves both `<remote>/<base>` and the PR head."""
    if cwd is None or not head_sha:
        return None
    try:
        head = validate_git_ref(str(head_sha), "head_sha")
        base = validate_default_branch(base_branch)
        if not verify_commit(cwd, base_sha or f"refs/remotes/{remote}/{base}") or not verify_commit(cwd, head):
            return None
    except (ValueError, OSError, subprocess.SubprocessError):
        return None
    if base_sha is not None:
        return assess_trunk_drift(cwd, head, base_branch=base, remote=remote, workflow_globs=workflow_globs, base_sha=base_sha)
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
    bound: Optional[BoundChange] = None,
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
    if bound is not None:
        return verify_patch_continuity(cwd, verified_head_sha, str(head_sha), base_ref=bound.base_sha,
                                       verified_base_ref=bound.verified_base_sha, exact=True)
    return verify_patch_continuity(cwd, verified_head_sha, str(head_sha), base_ref=base_ref)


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
    fork: dict[str, Any] = {k: gate[k] for k in ("target", "target_repo") if k in gate}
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
            **fork,
            "blocker_category": gate.get("blocker_category"),
            "checks_passed": len(checks.get("passed") or []),
            "checks_failed": len(checks.get("failed") or []),
            "checks_pending": len(checks.get("pending") or []),
        },
        result=result, workstream=workstream, card_id=card_id, actor=actor,
    )
    if result != "ready" and not _only_waiting_on_ci(gate):
        enqueue_gate_hold(repo_spec, gate, decision="change_gate", result=result, reason=why)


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
    bound: Optional[BoundChange] = None,
) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    """``(trunk_drift, patch_continuity, formal_spec_gate)`` computed from the registered local checkout.

    ``merge_pinned`` (a merge with a verified head) fetches a locally missing PR head even without ``fetch`` and
    never lets the `formal_spec` gate skip silently (`_local_formal_spec_gate` ``required``). A ``bound`` Change is compared
    with the exact fork commits it names: its head comes in as an object only, so no remote-tracking branch moves."""
    is_open = state_u == "OPEN"
    want_drift = check_trunk_drift and is_open
    pinned_missing = merge_pinned and is_open and _head_missing_locally(cwd, head_sha)
    if bound is not None:
        _fetch_bound_head(cwd, remote, head_branch, head_sha)
    elif (fetch and (is_open or verified_head_sha)) or pinned_missing:
        _fetch_gate_refs(
            cwd, head_sha=head_sha, head_branch=head_branch, base_branch=true_base, entry=entry,
            change_id=change_id, remote=remote,
        )
    trunk_drift: Optional[dict[str, Any]] = None
    if want_drift:
        trunk_drift = _local_trunk_drift(
            cwd, head_sha=head_sha, base_branch=true_base, default_branch=default_branch, remote=remote,
            workflow_globs=workflow_globs, base_sha=bound and bound.base_sha,
        )
    patch_continuity: Optional[dict[str, Any]] = None
    if verified_head_sha:
        patch_continuity = _gate_patch_continuity(
            cwd, str(verified_head_sha), head_sha, base_branch=true_base, remote=remote, bound=bound,
        )
    formal_spec_gate = _local_formal_spec_gate(cwd, head_sha=head_sha, required=merge_pinned) if is_open else None
    return trunk_drift, patch_continuity, formal_spec_gate


def _fetch_bound_head(cwd: Optional[Path], remote: str, branch: Optional[str], sha: Optional[str]) -> None:
    """Bring a bound Change's head into the object store; without it the checks that need it block."""
    if cwd is None or not branch or not sha:
        return
    try:
        fetch_commit(cwd, remote, branch, sha)
    except IntegrationRefused:
        logger.debug("factonio gate: the head of a bound Change could not be fetched")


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
    raw_conclusions: bool = False,
    repair_evidence: bool = False,
    bound: Optional[BoundChange] = None,
) -> dict[str, Any]:
    """Inspect a numbered Change's (GitHub PR / GitLab MR) merge gate; with ``record_trail`` append one
    ``change_gate`` row to ``trail.db``. Only ``raw_conclusions`` (a land path) keeps the internal
    `CHECK_CONCLUSIONS` key (each check's verbatim forge conclusion); every other result omits it. Likewise only
    ``repair_evidence`` (Build admission) adds the internal `REPAIR_EVIDENCE` that `gate_rules.repair_state` reads.

    Internal callers (stack gate, merge, patch-id, restack) pass ``record_trail=False`` so each
    user-facing call records exactly one row. Every result (healthy or failed) is also persisted best-effort as the
    Change's Merge Gate snapshot tagged ``source`` (`capture_change_gate_snapshot`; ``None`` skips it). See
    ``_inspect_pr_gate`` for the gate semantics. ``bound`` inspects the Change of a bound Workstream where it says
    (`gate_rules.bind_gate`); ``repo_spec`` stays the registered Repository.
    """
    read = _inspect_pr_gate(
        repo_spec, pr_number, verified_head_sha=verified_head_sha, check_trunk_drift=check_trunk_drift,
        fetch=fetch, remote=remote, merge_pinned=merge_pinned, bound=bound,
    )
    gate = _public(read if bound is None else bind_gate(read, bound), raw_conclusions)
    if source is not None:
        gate = _captured(repo_spec, pr_number, gate, source, bound)
    if record_trail:
        record_change_gate(repo_spec, pr_number, gate, workstream=workstream, card_id=card_id, actor=actor)
    return {**gate, REPAIR_EVIDENCE: read.get(REPAIR_EVIDENCE)} if repair_evidence else gate


def _captured(repo_spec: str, pr_number: int, gate: dict[str, Any], source: str, bound: Optional[BoundChange]) -> dict[str, Any]:
    """``gate`` once its snapshot is persisted. A ``bound`` Change that is merged settles a delivery by what is kept of it, so
    that one is no success when it cannot be."""
    settles = bound is not None and gate.get("ok") is True and gate.get("state") == "MERGED"
    try:
        capture_change_gate_snapshot(repo_spec, pr_number, gate, source=source, strict=settles)
    except SnapshotUnsaved:
        return {**gate, "ok": False, "ready_to_merge": False,
                "error": "The Change is merged, but that could not be saved here. Inspect it again once it can."}
    return gate


def split_conclusions(gate: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    """``(the internal `CHECK_CONCLUSIONS`, gate without them)`` of a ``raw_conclusions`` gate result."""
    return gate.get(CHECK_CONCLUSIONS), {k: v for k, v in gate.items() if k != CHECK_CONCLUSIONS}


_UNSET: Any = object()


def head_repository(full_repo: str, cross: Any, attested: Any = _UNSET) -> dict[str, Any]:
    """The gate's ``is_cross_repository`` (``None``: unknown) and ``head_repository``: the repository the forge names
    for the Change's head (GitHub ``headRepository.nameWithOwner``), else ``full_repo`` itself when the forge names
    none but attests the head is in it (not cross-repository), else ``None`` (unknown)."""
    cross = cross if isinstance(cross, bool) else None
    if attested is _UNSET or attested is None:
        named: Any = full_repo if cross is False else None
    else:
        named = attested.get("nameWithOwner") if isinstance(attested, dict) else None
    return {"is_cross_repository": cross, "head_repository": named if isinstance(named, str) and named else None}


def _public(gate: dict[str, Any], raw_conclusions: bool) -> dict[str, Any]:
    """``gate`` without `REPAIR_EVIDENCE`, and without the internal `CHECK_CONCLUSIONS` key unless a land path asked for
    it."""
    gate = {k: v for k, v in gate.items() if k != REPAIR_EVIDENCE}
    return gate if raw_conclusions else split_conclusions(gate)[1]


def capture_change_gate_snapshot(repo_spec: str, change_id: Any, gate: dict[str, Any], *,
                                 source: str, strict: bool = False) -> Optional[dict[str, Any]]:
    """Resolve ``repo_spec`` and persist ``gate`` best-effort as the Change's Merge Gate snapshot
    (`forge.capture_gate_result`); never raises or alters ``gate``. Returns the persisted snapshot (``None``: not
    persisted). One of the integration fork is kept apart from the same number upstream. What a merged one says of a delivery
    through that fork is kept with it (`delivery_proof.retain_read`); ``strict`` raises `SnapshotUnsaved` when a store fails."""
    try:
        entry = registered = get_repo(repo_spec)
        if entry and on_fork(gate):
            entry = {**entry, "repo": gate["target_repo"]}
        full_repo = str(entry["repo"]) if entry else normalize_repo(repo_spec)[0]
    except (KeyError, ValueError) as exc:
        logger.debug("factonio gate snapshot: capture skipped: %s", exc)
        return None
    keep = None if registered is None else partial(retain_read, registered)
    return capture_gate_result(entry, full_repo, change_id, gate, source=source, keep=keep, strict=strict)


def _paginate_threads(
    full_repo: str, pr_number: int, data: dict[str, Any], host: Optional[str] = None,
) -> tuple[list[Any], bool, list[dict[str, Any]]]:
    read = [data]
    threads, threads_more, threads_cursor = _connection(data.get("reviewThreads"))
    pages = 1
    while threads_more and threads_cursor and pages < _PR_GATE_MAX_PAGES:
        page = gate_graphql(full_repo, pr_number, threadsCursor=threads_cursor, **gh_call_kwargs(host))
        nodes, threads_more, threads_cursor = _connection(page.get("reviewThreads"))
        threads.extend(nodes)
        read.append(page)
        pages += 1
    return threads, bool(threads_more and threads_cursor), read


def _paginate_contexts(
    full_repo: str, pr_number: int, data: dict[str, Any], host: Optional[str] = None,
) -> tuple[list[Any], bool, list[dict[str, Any]]]:
    read, rollup = [data], _head_rollup(data)
    contexts, ctx_more, ctx_cursor = _connection((rollup or {}).get("contexts"))
    pages = 1
    while ctx_more and ctx_cursor and pages < _PR_GATE_MAX_PAGES:
        page = gate_graphql(full_repo, pr_number, contextsCursor=ctx_cursor, **gh_call_kwargs(host))
        nodes, ctx_more, ctx_cursor = _connection((_head_rollup(page) or {}).get("contexts"))
        contexts.extend(nodes)
        read.append(page)
        pages += 1
    return contexts, bool(ctx_more and ctx_cursor), read


def _refresh_unknown_mergeable(
    full_repo: str,
    pr_number: int,
    data: dict[str, Any],
    *,
    overlap_rebase_policy: str,
    trunk_drift: Optional[dict[str, Any]],
    host: Optional[str] = None,
) -> dict[str, Any]:
    """The answer whose merge facts count: ``data``, or the one GitHub gives when it is asked once more because
    `conflicts_only` hit transient `mergeable=UNKNOWN` on an overlap PR."""
    if not _should_retry_mergeable(overlap_rebase_policy, trunk_drift, str(data.get("mergeable") or "").upper()):
        return data
    _facade._graphql_sleep(_MERGEABLE_RETRY_DELAY_S)
    try:
        return gate_graphql(full_repo, pr_number, **gh_call_kwargs(host))
    except (GateQueryError, OSError, subprocess.SubprocessError):
        return data


def _resolve_gate_overlap_policy(repo_entry: Optional[dict[str, Any]]) -> str:
    """Effective ``overlap_rebase_policy`` for the gate; invalid or unreadable config fails closed to ``strict``."""
    try:
        return resolve_overlap_rebase_policy(repo=repo_entry)
    except ValueError:
        return "strict"


_Pages = list[dict[str, Any]]
_GateQuery = tuple[dict[str, Any], list[Any], bool, Optional[dict[str, Any]], list[Any], bool, tuple[_Pages, _Pages]]


def _query_gate(full_repo: str, pr_number: int, host: Optional[str]) -> _GateQuery | str:
    """``(data, threads, threads_truncated, rollup, contexts, contexts_truncated, (thread pages, context
    pages))`` or the error message."""
    try:
        data = gate_graphql(full_repo, pr_number, **gh_call_kwargs(host))
        threads, threads_truncated, thread_pages = _paginate_threads(full_repo, pr_number, data, host)
        contexts, contexts_truncated, context_pages = _paginate_contexts(full_repo, pr_number, data, host)
    except GateQueryError as exc:
        return str(exc)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"gh api graphql failed: {exc}"
    return (data, threads, threads_truncated, _head_rollup(data), contexts, contexts_truncated,
            (thread_pages, context_pages))


def inspect_forge_gate(
    repo_spec: str, entry: dict[str, Any], change_id: Any, *, verified_head_sha: Optional[str],
    check_trunk_drift: bool, fetch: bool, remote: str, merge_pinned: bool, source: Optional[str] = None,
    raw_conclusions: bool = False,
) -> dict[str, Any]:
    """The Merge Gate of a GitLab merge request or a local branch Change through its `ports.ForgeAdapter`, in the
    same result shape as the GitHub gate (local checks: trunk drift, patch continuity, `formal_spec` gate; the internal
    `CHECK_CONCLUSIONS` key only with ``raw_conclusions``).

    With a ``source``, a numbered (non-local) Change's result is also persisted best-effort as its Merge Gate
    snapshot (`capture_change_gate_snapshot`); `inspect_pr_gate` captures GitLab results itself."""
    gate = _public(_inspect_forge_gate(repo_spec, entry, change_id, verified_head_sha=verified_head_sha,
                                       check_trunk_drift=check_trunk_drift, fetch=fetch, remote=remote,
                                       merge_pinned=merge_pinned), raw_conclusions)
    if source is not None and isinstance(gate.get("pr_number"), int):
        capture_change_gate_snapshot(repo_spec, gate["pr_number"], gate, source=source)
    return gate


def _inspect_forge_gate(
    repo_spec: str, entry: dict[str, Any], change_id: Any, *, verified_head_sha: Optional[str],
    check_trunk_drift: bool, fetch: bool, remote: str, merge_pinned: bool, bound: Optional[BoundChange] = None,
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
        workflow_globs=repo_forge(entry).workflow_globs, bound=bound,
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
        **head_repository(full_repo, state.is_cross_repository, state.source_repo and {"nameWithOwner": state.source_repo}),
        "merged_at": state.merged_at, "merge_commit_sha": state.merge_sha,
        "base_branch": state.base_branch, "mergeable": _FORGE_MERGEABLE[state.mergeable], "merge_state_status": None,
        "diff": measure_diff(cwd, state.diff_base_sha, state.head_sha),
        "checks": {"passed": [c.name for c in state.checks if c.status in ("pass", "skipped")],
                   "failed": [c.name for c in state.checks if c.status == "fail"],
                   "pending": [c.name for c in state.checks if c.status == "pending"]},
        "check_details": [_forge_check_detail(c) for c in state.checks], "threads_truncated": False,
        CHECK_CONCLUSIONS: [{"name": c.name, "raw": c.raw} for c in state.checks],
        REPAIR_EVIDENCE: forge_repair_evidence(state, full_repo),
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
    bound: Optional[BoundChange] = None,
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
    repo_entry = get_repo(repo_spec) if bound is None else bound.entry
    if repo_entry is not None and repo_forge_id(repo_entry) == "gitlab":
        return _inspect_forge_gate(
            repo_spec, repo_entry, pr_number, verified_head_sha=verified_head_sha, check_trunk_drift=check_trunk_drift,
            fetch=fetch, remote=remote, merge_pinned=merge_pinned, bound=bound,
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
    data, threads, threads_truncated, rollup, contexts, contexts_truncated, pages = queried
    contexts, superseded_checks = latest_check_attempts(contexts)

    unresolved_threads = [
        _normalize_thread(n) for n in threads if isinstance(n, dict) and not n.get("isResolved")
    ]
    check_details: list[dict[str, Any]] = []
    passed, failed, pending, approval_gates, pending_automations = _classify_contexts(contexts, check_details)
    head_rollup_state_raw = str((rollup or {}).get("state") or "").upper() or None
    head_rollup_state = effective_rollup_state(
        head_rollup_state_raw, failed=failed, pending=pending, approval_gates=approval_gates,
        truncated=contexts_truncated, superseded=superseded_checks,
    )

    state = data.get("state")
    state_u = str(state or "").upper()
    is_draft = bool(data.get("isDraft"))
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
        merge_pinned=merge_pinned, bound=bound,
    )

    overlap_rebase_policy = _resolve_gate_overlap_policy(repo_entry)
    merge_answer = _refresh_unknown_mergeable(
        full_repo, int(pr_number), data, overlap_rebase_policy=overlap_rebase_policy, trunk_drift=trunk_drift, host=host,
    )
    raw_mergeable, raw_merge_state = merge_answer.get("mergeable"), merge_answer.get("mergeStateStatus")
    mergeable_u, merge_state_u = str(raw_mergeable or "").upper(), str(raw_merge_state or "").upper()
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
        **head_repository(full_repo, data.get("isCrossRepository"), data.get("headRepository", _UNSET)),
        "head_sha": head_sha,
        "merged_at": data.get("mergedAt"),
        "merge_commit_sha": _as_dict(data.get("mergeCommit")).get("oid"),
        "base_branch": base_branch,
        "diff": github_diff(data, cwd),
        "mergeable": raw_mergeable,
        "merge_state_status": raw_merge_state,
        "checks": {"passed": passed, "failed": failed, "pending": pending},
        "check_details": check_details,
        CHECK_CONCLUSIONS: [_raw_conclusion(c) for c in contexts if isinstance(c, dict)],
        REPAIR_EVIDENCE: github_repair_evidence(*pages, merge_answer, contexts=contexts,
                                                failing_rollup=head_rollup_state in _ROLLUP_FAIL
                                                and not rollup_from_approval),
        "checks_green": checks_green,
        "contexts_truncated": contexts_truncated,
        "ready_to_merge": not blockers,
        "blockers": blockers,
        "review_decision": review_decision,
        "unresolved_threads": unresolved_threads,
        "threads_truncated": threads_truncated,
        "blocker_category": blocker_category,
        "head_rollup_state": head_rollup_state,
        "head_rollup_state_raw": head_rollup_state_raw,
        "superseded_checks": superseded_checks,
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


def pin_refusal(gate: dict[str, Any], base_branch: Optional[str], source_branch: Optional[str]) -> Optional[str]:
    """Why the inspected Change is no longer the approved landing: its live base or source branch differs from the
    pinned one (``None``: it is, nothing is pinned, or the inspection failed, which its own refusal reports)."""
    if not gate.get("ok"):
        return None
    refusal = base_refusal(gate, base_branch)
    if refusal is None and source_branch is not None and gate.get("head_branch") != source_branch:
        refusal = (f"Source mismatch: landing was approved from {source_branch!r}, but the change now comes from "
                   f"{gate.get('head_branch')!r}; request a new approval")
    return refusal


def validate_pins(base_branch: Optional[str], source_branch: Optional[str]) -> None:
    """``ValueError`` unless each pinned branch is a plain branch name (``None``: not pinned)."""
    for value, field in ((base_branch, "expected_base_branch"), (source_branch, "expected_source_branch")):
        if value is not None:
            validate_branch_field(value, field)


def report_retarget(res: dict[str, Any], base_branch: Optional[str]) -> None:
    """A confirmed merge whose forge readback names another base than the pinned one stays ``merged`` but not ``ok``."""
    merged_base = res.get("merged_base_branch")
    if res.get("merged") and base_branch is not None and merged_base and merged_base != base_branch:
        error = (f"merged onto {merged_base!r}, not the approved base {base_branch!r}: the change was retargeted "
                 "just before the merge; do not land it again")
        res.update(ok=False, error=f"{res['error']}; {error}" if res.get("error") else error)
