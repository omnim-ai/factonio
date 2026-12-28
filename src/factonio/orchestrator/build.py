"""Build Card spawning (including stacked Units)."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import (
    PLUGIN_ID,
    WORKER_PROFILE,
    kanban_spawn_lock,
    plan_approval_lock,
    resolve_publish_policy,
    resolve_repo_max_retries,
    spec_file_path,
)
from ..harness import HARNESS_DIR_NAME, VERIFY_MD_NAME
from ..repos.git_ops import LocalCreation
from ..repos.integration_mirror import withdraw_local_mirror
from ..foundation.store_kanban import (
    find_idempotent_task,
    open_board,
    preflight_card_creation,
    resolve_kanban_db_path,
    state_unknown_boundary,
)
from ..summaries import enqueue_best_effort
from ..foundation.registries import resolve_repo_forge_id
from ..trail import record_transition
from ..foundation.vocabulary import contains_holdout_reference
from ..foundation.validators import (
    validate_branch_field,
    validate_default_branch,
    validate_pr_number,
    validate_workstream_slug,
)
from .common import (
    AutomaticStart,
    card_reporter,
    completion_contract_for_repo,
    enqueue_unit_name,
    facade,
    forge_publication_section,
    integration_delivery_section,
    local_only_delivery_section,
    optional_unit,
    phase_model_kwargs,
    publish_line,
    require_supplied_unit_stamp,
    require_unit_stamp,
    strict_flag,
    unit_field,
    unit_line,
)
from ..verification.findings_ledger import parse_prior_sources_stamp, prior_sources_stamp
from ..verification.retry_assessment import ledger_open_code_ids, retry_decision_stamp_line
from ..verification.review_correction import (
    RetryRoute, correction_section, mandatory_findings_stamp, parse_finding_selection, parse_mandatory_findings,
)
from .contracts import corrections_example, format_impl_repro_section, validate_explicit_repro_file, validate_repro_test_path
from ..verification.retry_wake_notice import first_action_key
from .finding_retry import NO_ROUTE, OMITTED, ReviewedStart, SelectedRetry, replay_selection, resolve_selection
from .gate_retry import gate_repair
from .integration import (
    BuildBase, bound_build_base, require_replay_target, require_same_target, seed_bound_branch, seed_card_branch,
    seed_reviewed_branch,
)
from .guards import guard_closed_workstream, guard_non_code_only, retry_findings_ledger
from .merge_only import refuse_merge_only_key
from .plan_checkpoint import (
    ApprovedPlan, admit_replay, approved_spec_path, create_admitted_task, pin_approved_spec,
)
from .plan_design import DESIGN_LINE, admit_build, design_files
from .retry_limit import guard_retry_limit
from .retry_pins import admit_first_action, continued_build, replayed_first_action
from .verify_cards import ref_check_cwd, validate_local_branch

_LEADING_BUILD_TAGS_RE = re.compile(r"^(?:\s*\[build\])+\s*", re.IGNORECASE)


def stack_sections(
    *, full_repo: str, target_base: str, default_branch: str, stack_parent_pr: Optional[int], publish_policy: str,
    forge: str = "github",
) -> tuple[str, str]:
    """``(header lines, ## Stacked Change section)`` of a stacked Implementation card."""
    stack_lines = f"- Target base branch: `{target_base}`\n"
    if stack_parent_pr is not None:
        stack_lines += f"- Stack parent Change: `{full_repo}#{stack_parent_pr}`\n"
    if publish_policy == "ask":
        return stack_lines, (
            f"\n## Stacked Change\n"
            f"This unit stacks on `{target_base}`, not `{default_branch}`. Rebase onto and diff against "
            f"`{target_base}` locally and report `base_branch: {target_base}`; the orchestrator opens the Change "
            f"against `{target_base}` with `factonio_publish_change` after approval.\n"
        )
    q = shlex.quote
    create = (f"glab mr create --target-branch {q(target_base)}" if forge == "gitlab"
              else f"gh pr create --base {q(target_base)}")
    return stack_lines, (
        f"\n## Stacked Change\n"
        f"This unit stacks on `{target_base}`, not `{default_branch}`. Run `git fetch origin {q(target_base)}`, "
        f"rebase onto and diff against `{q(f'origin/{target_base}...HEAD')}`, and open the Change with "
        f"`{create}`. After the parent lands, the orchestrator restacks this Change "
        f"with `factonio_restack_change`.\n"
    )


def branch_plan(
    *, target_base: str, default_branch: str, stack_parent_pr: Optional[int], seed_branch: Optional[str],
) -> tuple[bool, Optional[str]]:
    """``(is_stacked, seed_source)``: whether the Change stacks, and which branch tip seeds its worktree branch.

    ``seed_branch`` (a previous attempt's branch for a Retry continuation) only changes the seed source, never
    ``is_stacked`` or the target base; seeding a Retry from its own target base would drop the prior commits.
    """
    if seed_branch is not None and seed_branch == target_base:
        raise ValueError(f"seed_branch must differ from the target base branch {target_base!r}")
    is_stacked = bool(stack_parent_pr is not None or target_base != default_branch)
    if seed_branch is not None:
        return is_stacked, seed_branch
    return is_stacked, (target_base if target_base != default_branch else None)


def retry_continuation_section(seed_branch: str, target_base: str, repro_base: str) -> str:
    """``## Retry Continuation`` section of a Build card seeded from a previous attempt's branch.

    ``repro_base`` is the forge-aware ref ``prove-red`` runs against (``origin/<target_base>`` on a hosted forge).
    """
    return (
        f"\n## Retry Continuation\n"
        f"This Retry continues the same Change: the worktree branch starts at the tip of `{seed_branch}`, and its "
        f"commits stay with the fix on top, never a second Change for this Unit. The Change is rebased onto and "
        f"diffed against `{target_base}`; a linked regression test proves red against `{repro_base}` (`prove-red`); "
        f"`pr_title` / `pr_body` describe the full Change against `{target_base}`, never only the Retry delta; and "
        f"completion reports the new `head_sha`.\n"
    )


def validate_seed_branch(
    repo: Mapping[str, Any], seed_branch: str, *, base_branch: Optional[str], stack_parent_pr: Optional[int],
    integration: Optional[BuildBase] = None,
) -> str:
    """A ``seed_branch`` that may continue a Retry of ``repo``; ``ValueError`` before any side effect otherwise.

    Only local-only Builds qualify (``publish_policy: ask``, or a Workstream on an ``integration`` base), and the name
    must be a literal branch git accepts
    (`validate_local_branch`): a revision expression such as ``main^0`` or ``feat/child~1`` would otherwise resolve
    past the target-base guard or drop the previous attempt's tip.
    """
    if integration is None and resolve_publish_policy(repo=repo) != "ask":
        raise ValueError("seed_branch is only supported for publish_policy 'ask' (local-only Retries)")
    name = validate_local_branch(seed_branch, "seed_branch", ref_check_cwd(repo))
    default_branch = str(repo.get("default_branch") or "main")
    target_base = integration.branch if integration else base_branch or default_branch
    branch_plan(target_base=target_base, default_branch=default_branch,
                stack_parent_pr=stack_parent_pr, seed_branch=name)
    return name


def seed_worktree_branch(
    repo_path: str, project_slug: str, seed_source: str, seed_branch: Optional[str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(seed result, branch kwargs)``: pre-seed a fresh local branch at ``seed_source`` for the card's worktree.

    A requested ``seed_branch`` that does not seed a new branch raises ``ValueError`` (no card is created); a
    plain stacked spawn soft-fails to an unpinned branch.
    """
    refusal = None if seed_branch is None else f"seed_branch {seed_branch!r} could not seed a Retry branch"
    candidate, seed = seed_card_branch(repo_path, project_slug, "stack" if seed_branch is None else "retry", seed_source,
                                       refusal=refusal)
    return seed, ({"branch_name": candidate} if seed.get("ok") else {})


def _seed_build(repo: Mapping[str, Any], project_slug: str, integration: Optional[BuildBase], reviewed: Optional[ReviewedStart],
                seed_source: Optional[str], seed_branch: Optional[str], target_base: str, created: list[LocalCreation]
                ) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    """`seed_worktree_branch` of a new Build. A ``reviewed`` one starts at the reviewed commit, whatever it was delivered as."""
    if reviewed is not None:
        return None, {"branch_name": seed_reviewed_branch(str(repo["path"]), project_slug, "stack" if integration else "retry",
                                                          reviewed.token, reviewed.head_sha, created)}
    if integration is not None:
        return None, {"branch_name": seed_bound_branch(repo, project_slug, seed_source or target_base)}
    return (None, {}) if seed_source is None else seed_worktree_branch(str(repo["path"]), project_slug, seed_source, seed_branch)


def _create_build(conn: Any, replay: Optional[str], reviewed: Optional[ReviewedStart], repo_path: str,
                  created: list[LocalCreation], **card: Any) -> str:
    """`create_admitted_task` of a Build; a ``reviewed`` start commits only while what it was admitted on still holds. One
    that failed before that was settled committed nothing and takes back only the branch ``created`` for it that nobody
    touched since."""
    if reviewed is None:
        return create_admitted_task(conn, replay, "Build", **card)
    admitted: list[str] = []
    try:
        with reviewed.fence() as fence:
            def last(board: Any, card_id: str) -> None:
                fence(board, card_id)
                admitted.append(card_id)
            return create_admitted_task(conn, replay, "Build", fence=last, **card)
    except Exception:
        for made in created if not admitted else ():
            withdraw_local_mirror(Path(repo_path).expanduser(), made)
        raise


def _first_build(workstream: str, board: Optional[str], repo: Mapping[str, Any], decision_id: Optional[str],
                 selected: Optional[SelectedRetry], asked: RetryRoute, integration: Optional[BuildBase],
                 runs: Mapping[str, Any], start: Optional[AutomaticStart]) -> tuple[Optional[SelectedRetry], str]:
    """``(what the Build continues, its header line)`` once the owner's decision allows it: the first Build of a decision
    with pinned evidence continues exactly the reviewed delivery (`retry_pins.admit_first_action`); any other keeps
    ``selected``. An automatic ``start`` that is not that first Build is refused."""
    first = admit_first_action(repo, decision_id, board=board, asked=asked if selected is None else selected.route,
                               start=start)
    if first is None or decision_id is None:
        if start is not None:
            raise ValueError("the owner's decision has no first Build left to start; no Build Card was created")
        return selected, ""
    if first.route.seed_branch is not None:
        validate_seed_branch(repo, first.route.seed_branch, base_branch=first.route.base_branch,
                             stack_parent_pr=first.route.stack_parent_pr, integration=integration)
        if integration is not None:
            require_same_target(workstream, board, first.route.seed_branch, integration, runs, str(repo["repo"]))
    return continued_build(repo, first, decision_id, selected), first.stamp


def spawn_build_guards(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                       allow_closed: bool, idempotency_key: Optional[str], *, finding_ids: Optional[list[str]] = None,
                       asked: RetryRoute = NO_ROUTE, integration: Optional[BuildBase] = None,
                       start: Optional[AutomaticStart] = None
                       ) -> tuple[dict[str, Any], Optional[str], str, str, Optional[ApprovedPlan], Optional[SelectedRetry]]:
    """``(trail evidence, replayed card id, header stamp lines, generated sections, approved plan, selected Retry)``:
    closed-workstream, non-code-only (`guards.guard_non_code_only`), plan approval and its due Design
    (`plan_design.admit_build`), advisory-only and Retry-limit (`retry_limit.guard_retry_limit`) and complete-round guards, then a Retry's
    ``## Fix Inventory`` (under an owner's ``complete_fix``) or ``## Owner Direction`` (an
    owner-directed ``different_approach`` / ``spec_conflict``) and generated ``## Findings
    Ledger`` (``""`` for a Unit's first Build), whose ``Open: fix in this Change`` ids a Retry's ``- Mandatory
    findings:`` stamp and ``## Correction Report`` list for its completion's ``corrections``, each bound to the source
    run and head it was read from (``- Prior finding sources:``).

    Must run under `kanban_spawn_lock`. Replaying an existing non-archived ``idempotency_key`` (``replay``) skips
    every other guard: ``create_task`` returns that card, so no Retry is spent and no branch is seeded; under plan
    approval it must be a Build of this Workstream (`plan_checkpoint.admit_replay`).

    ``finding_ids`` (a validated ``retry_finding_ids``) are resolved before the plan approval and limit guards, against
    the caller's ``asked`` route. They replace only the reason for the Retry that the non-code-only and advisory-only
    refusals look for; a replay must also name the Card created for that same selection. Without a selection, a repair
    the live Merge Gate confirms on the Unit's own Change (`gate_retry.gate_repair`) replaces the advisory-only one.

    ``integration`` (a bound Workstream's base) limits a Retry to work built for that same base, and a replay to a Card
    created for the Workstream's current destination.
    """
    refuse_merge_only_key(idempotency_key, workstream)
    existing = find_idempotent_task(resolve_kanban_db_path(board), idempotency_key)
    if existing is not None:
        admit_replay(repo, workstream, board, existing)
        require_replay_target(board, existing, integration)
        first = replayed_first_action(existing, workstream, unit, board=board, asked=asked)
        again = None if finding_ids is None else replay_selection(existing, workstream, board, repo, unit, finding_ids)
        return {}, existing, "", "", None, again if first is None else SelectedRetry(first, replayed=True)
    closed_override, tasks, runs = guard_closed_workstream(workstream, board, allow_closed)
    selected = None if finding_ids is None else resolve_selection(workstream, board, repo, unit, finding_ids, asked,
                                                                  tasks, runs, bound=integration is not None)
    if selected is None:
        guard_non_code_only(workstream, board, unit, tasks, runs)
    elif selected.route.seed_branch is not None:
        validate_seed_branch(repo, selected.route.seed_branch, base_branch=selected.route.base_branch,
                             stack_parent_pr=selected.route.stack_parent_pr, integration=integration)
    if integration is not None:
        route = asked if selected is None else selected.route
        if selected is not None and (route.base_branch != integration.branch or route.stack_parent_pr is not None):
            raise ValueError(f"The selected findings were reviewed against another base than the integration branch "
                             f"{integration.branch!r}; spawn the Build without retry_finding_ids.")
        if route.seed_branch is not None:
            require_same_target(workstream, board, route.seed_branch, integration, runs, str(repo["repo"]))
    approved = None if start and start.held == "plan_approval" else admit_build(repo, workstream)
    limit = guard_retry_limit(workstream, board, repo, unit, tasks, runs, selected=selected is not None, start=start,
                              repair=lambda: "" if integration is not None else  # its Builds never update a Change
                              gate_repair(workstream, board, repo, unit, tasks, runs, asked))
    decision_id = limit["decision_id"]
    selected, continues = _first_build(workstream, board, repo, decision_id, selected or limit["repair"], asked,
                                       integration, runs, start)
    ledger, sources = retry_findings_ledger(workstream, board, unit, tasks, runs,
                                            retry_number=(limit["entry"] or {}).get("executions") or 0,
                                            max_retries=resolve_repo_max_retries(repo), repository=str(repo["repo"]))
    owed = ledger_open_code_ids(ledger)
    mandatory = mandatory_findings_stamp(owed) + prior_sources_stamp(sources) if ledger else ""
    if mandatory and not parse_mandatory_findings(mandatory) == owed == list(parse_prior_sources_stamp(mandatory) or {}):
        raise ValueError("Generated Build card body: the Mandatory findings stamps do not parse back.")
    return {
        **({"retry_decision_id": decision_id} if decision_id else {}),
        **({"closed_workstream_override": True} if closed_override else {}),
        **(approved.evidence if approved else {}),
        **({"retry_finding_ids": finding_ids} if finding_ids is not None else {}),
    }, None, (approved.card_line if approved else "") + \
        (retry_decision_stamp_line(decision_id) if decision_id else "") + continues + limit["answered"] + mandatory + \
        (selected.stamp if selected else ""), \
        limit["decision_section"] + (selected.section if selected else "") + ledger + correction_section(owed) + corrections_example(owed), \
        approved, selected


def spawn_build_card(
    repo_spec: str,
    workstream: str,
    unit_title: str,
    unit_body: str,
    *,
    parents: Optional[list[str]] = None,
    session_id: Optional[str] = None,
    board: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    base_branch: Optional[str] = None,
    stack_parent_pr: Optional[int] = None,
    repro_test_path: Optional[str] = None,
    unit: Optional[str] = None,
    allow_closed_workstream: bool = False,
    seed_branch: Optional[str] = None,
    retry_finding_ids: Any = OMITTED,
) -> dict[str, Any]:
    """Create one scoped Build worktree card (never exposes holdout/).

    ``unit`` stamps a validated `Unit` slug and enforces the unified `Retry` budget (``resolve_repo_max_retries``;
    unstamped Builds share the Workstream's implicit Unit): a repeat Build card past the budget raises
    `retry_limit.RetryLimitReached` and spawns at most one assessment Card; only the owner's recorded
    ``retry_limit_decision`` allows Builds past it, each stamped ``- Retry decision:``. A Retry is refused while any
    Verify Card of the Unit is unfinished, and its body ends with the generated ``## Findings Ledger``
    (`verification.findings_ledger`). A closed
    workstream raises unless ``allow_closed_workstream=True``. Both guards run read-only before any card,
    directory or branch exists; used overrides are recorded in the ``spawn_build`` trail row. Guards, branch
    seeding and card creation are serialized by `kanban_spawn_lock`; replaying an existing non-archived
    ``idempotency_key`` returns that card without spending a Retry. A ``- Unit:`` line in the supplied text or the
    generated body that does not parse back to ``unit`` raises ``ValueError`` before any side effect.

    A `bug` workstream's define-authored failing regression test (``repro_test_path`` or the files in
    `repro_dir_path(workstream)`) is surfaced in a `## Failing Bug Regression Test (from define)` section.

    ``base_branch`` (default: the repo's default branch) and ``stack_parent_pr`` make it a stacked
    card: a local branch is pre-seeded at the base tip when resolvable so the dispatcher's worktree
    starts on the parent, and the body instructs the worker to open the PR with ``--base``.

    ``seed_branch`` (``publish_policy: ask`` only) continues a local Retry: the worktree branch is a fresh branch at
    the tip of that previous attempt's branch, while the target base and ``is_stacked`` stay unchanged. A
    ``seed_branch`` that is not a literal branch name (e.g. ``main^0``), references holdout, is unresolvable or equals
    the target base, or any other publish policy, raises ``ValueError`` before any card, branch or trail row exists.

    A Workstream bound to an integration branch (`integration.bound_build_base`) builds local-only on that local branch
    under either publish policy: another ``base_branch`` or a stack parent is refused, and a Retry continues only work
    built for the same branch.

    ``retry_finding_ids`` requests a Retry for named findings of the Unit's current Verify round (``t_<card>#<n>``):
    open ``code`` findings of either severity, or findings of any specialist's ``reject``. The Build continues the
    reviewed Change, or is seeded from the reviewed local branch. One ineligible id refuses the whole request; the
    Retry limit still applies.
    """
    finding_ids = None if retry_finding_ids is OMITTED else parse_finding_selection(retry_finding_ids)
    validate_workstream_slug(workstream)
    clean_unit = optional_unit(unit)
    allow_closed = strict_flag(allow_closed_workstream, "allow_closed_workstream")
    if base_branch is not None:
        base_branch = validate_default_branch(base_branch)
    if stack_parent_pr is not None:
        stack_parent_pr = validate_pr_number(stack_parent_pr, "stack_parent_pr")
    explicit_repro = validate_repro_test_path(repro_test_path)
    if explicit_repro is not None:
        validate_explicit_repro_file(explicit_repro)
    if seed_branch is not None:
        seed_branch = validate_branch_field(seed_branch, "seed_branch")
        if contains_holdout_reference(seed_branch):
            raise ValueError("seed_branch must not reference an Information Barrier (holdout) path")
    require_supplied_unit_stamp(clean_unit, workstream, unit_body)

    repo = facade().get_repo(repo_spec)
    if repo is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio.")
    if seed_branch is not None:
        seed_branch = validate_seed_branch(
            repo, seed_branch, base_branch=base_branch, stack_parent_pr=stack_parent_pr, integration=bound_build_base(
                repo, workstream, base_branch=base_branch, stack_parent_pr=stack_parent_pr))
    with state_unknown_boundary(workstream), kanban_spawn_lock(resolve_kanban_db_path(board)), \
            plan_approval_lock():
        return spawn_build_locked(
            repo, workstream, unit_title, unit_body, parents=parents, session_id=session_id, board=board,
            idempotency_key=idempotency_key, base_branch=base_branch, stack_parent_pr=stack_parent_pr,
            repro_test_path=repro_test_path, clean_unit=clean_unit, allow_closed=allow_closed,
            seed_branch=seed_branch, finding_ids=finding_ids,
        )


def _delivery_section(repo: dict[str, Any], target_base: str, integration: Optional[BuildBase], publish_policy: str,
                      publication: str) -> str:
    """How the Build hands over its work; ``publication`` is that of a reviewed Change it continues, else empty."""
    if integration is not None:
        return integration_delivery_section(target_base)
    if publish_policy == "ask":
        return publication + local_only_delivery_section(target_base)
    return publication or forge_publication_section(repo, target_base)


def spawn_build_locked(
    repo: dict[str, Any],
    workstream: str,
    unit_title: str,
    unit_body: str,
    *,
    parents: Optional[list[str]],
    session_id: Optional[str],
    board: Optional[str],
    idempotency_key: Optional[str],
    base_branch: Optional[str],
    stack_parent_pr: Optional[int],
    repro_test_path: Optional[str],
    clean_unit: Optional[str],
    allow_closed: bool,
    seed_branch: Optional[str] = None,
    finding_ids: Optional[list[str]] = None,
    start: Optional[AutomaticStart] = None,
) -> dict[str, Any]:
    """`spawn_build_card` after input validation, holding `kanban_spawn_lock` and `plan_approval_lock` (so the owner's
    plan approval setting cannot change between its check and the Card). ``start``: the recorded
    decision that starts this Build when no session asks for it (``{}``: a hold is known, and nothing else refuses it)."""
    from ..repos import ensure_worktrees_excluded

    if start is None or start.held is None:
        preflight_card_creation(workstream, board)  # paused or unknown state: refused before any guard or branch
    integration = bound_build_base(repo, workstream, base_branch=base_branch, stack_parent_pr=stack_parent_pr)
    if seed_branch is not None:  # the owner may have cleared the binding since the check before the lock
        seed_branch = validate_seed_branch(repo, seed_branch, base_branch=base_branch, stack_parent_pr=stack_parent_pr,
                                           integration=integration)
    overrides, replay, decision_line, ledger_section, approved, selected = spawn_build_guards(
        workstream, board, repo, clean_unit, allow_closed, idempotency_key, finding_ids=finding_ids,
        asked=RetryRoute(base_branch, seed_branch, stack_parent_pr), integration=integration,
        start=start)
    if selected is not None:
        base_branch, seed_branch, stack_parent_pr = selected.route
    read_back = selected is not None and selected.replayed  # a first action that exists: no write, no new subscriber
    slug = str(repo["slug"])
    full_repo = str(repo["repo"])
    repo_path = str(repo["path"])
    project_slug = str(repo.get("project_slug") or slug)
    spec_path = approved_spec_path(workstream, approved) if approved else spec_file_path(workstream)
    design_dir = approved.design if approved else design_files(workstream, board)
    model_info = phase_model_kwargs("build", slug)
    publish_policy = resolve_publish_policy(repo=repo)
    contract = "local-only" if integration else completion_contract_for_repo(repo)
    design_line = f"{DESIGN_LINE}{design_dir}` (treat `DESIGN.md` and previews as binding UI acceptance)\n" if design_dir else ""
    design_barrier_note = f" and `{design_dir}`" if design_dir else ""
    default_branch = str(repo.get("default_branch") or "main")
    target_base = integration.branch if integration else base_branch or default_branch
    is_stacked, seed_source = branch_plan(target_base=target_base,
                                          default_branch=target_base if integration else default_branch,
                                          stack_parent_pr=stack_parent_pr, seed_branch=seed_branch)
    repro_base = f"refs/heads/{target_base}" if integration else \
        target_base if resolve_repo_forge_id(repo) == "local" else f"origin/{target_base}"
    repro_block, repro_barrier_note, repro_dir = format_impl_repro_section(workstream, repro_test_path,
                                                                           base_ref=repro_base)

    stack_lines, stack_section = ("", "")
    if is_stacked:
        stack_lines, stack_section = stack_sections(
            full_repo=full_repo, target_base=target_base, default_branch=default_branch,
            stack_parent_pr=stack_parent_pr, publish_policy=publish_policy, forge=resolve_repo_forge_id(repo),
        )
    publication = selected.publication if selected else ""
    if publication:  # the reviewed Change exists: nothing may tell this Build to open one
        stack_section = ""
    seed_line, retry_section = (
        (f"- Seed branch: `{seed_branch}`\n", retry_continuation_section(seed_branch, target_base, repro_base))
        if seed_branch is not None else ("", "")
    )
    delivery_section = _delivery_section(repo, target_base, integration, publish_policy, publication)
    contract_section = facade()._format_impl_verification_contract(repo_path)
    contract_block = f"{contract_section}\n" if contract_section else ""

    body = (
        f"## Factonio Build Card\n"
        f"- Repository: `{full_repo}` (`{repo_path}`)\n"
        f"- Workstream: `{workstream}`\n"
        f"{unit_line(clean_unit)}"
        f"{decision_line}"
        f"- Specification: `{spec_path}`\n"
        f"{design_line}"
        f"- Default branch: `{repo.get('default_branch', 'main')}`\n"
        f"{stack_lines}"
        f"{seed_line}"
        f"{publish_line(publish_policy, integration)}"
        f"- Max retries: `{resolve_repo_max_retries(repo) or 3}`\n\n"
        f"## Unit\n{unit_body.strip()}\n"
        f"{stack_section}{retry_section}\n{delivery_section}\n"
        f"{repro_block}"
        f"{contract_block}"
        f"## Information Barrier\n"
        f"Read only the repository, `{spec_path}`{design_barrier_note}{repro_barrier_note}. "
        f"Do not search for or read any `holdout/` files.\n"
        f"{ledger_section}"
    )
    harness_path = str(Path(repo_path) / HARNESS_DIR_NAME / VERIFY_MD_NAME) if contract_section else None
    require_unit_stamp(body, clean_unit, "Generated Build card body")
    if start is not None and start.held is not None:
        return {}

    if approved:
        pin_approved_spec(workstream, approved)
    reviewed = selected.reviewed if selected else None
    created: list[LocalCreation] = []
    seed, branch_kwargs = (None, {}) if replay else _seed_build(
        repo, project_slug, integration, reviewed, seed_source, seed_branch, target_base, created)
    branch_seeded = bool(branch_kwargs)
    worktrees_excluded = False if replay else bool(ensure_worktrees_excluded(repo_path).get("excluded"))

    card_title = f"[build] {_LEADING_BUILD_TAGS_RE.sub('', unit_title.strip())}"[:120]
    with open_board(board) as conn:
        effective_session_id, subscribe = card_reporter(conn, session_id, start, reviewed.source_card if reviewed else None)
        task_id = _create_build(
            conn,
            replay,
            reviewed,
            repo_path,
            created,
            title=card_title,
            body=body,
            assignee=WORKER_PROFILE,
            created_by=PLUGIN_ID,
            workspace_kind="worktree",
            workspace_path=repo_path,
            project_id=project_slug,
            workstream=workstream,
            parents=parents or [],
            idempotency_key=idempotency_key or (first_action_key(reviewed.decision_id) if reviewed else None),
            skills=["factonio:build"],
            model_override=model_info["model_override"],
            provider_override=model_info["provider_override"],
            reasoning_effort=model_info["reasoning_effort"],
            goal_mode=False,
            session_id=effective_session_id,
            board=board,
            completion_contract=contract,
            **branch_kwargs,
        )
        subscribed = not read_back and subscribe(task_id)

    if not read_back:
        record_transition(
            "spawn_build",
            workstream=workstream,
            repo_slug=slug,
            phase="build",
            card_id=task_id,
            why=unit_title.strip(),
            evidence={
                "parents": list(parents or []),
                "design_linked": bool(design_dir),
                "completion_contract": contract,
                "publish_policy": publish_policy,
                "base_branch": target_base,
                "is_stacked": is_stacked,
                "stack_parent_pr": stack_parent_pr,
                "seed_branch": seed_branch,
                "branch_seeded": branch_seeded,
                "branch_name": branch_kwargs.get("branch_name"),
                "seed_reason": (seed or {}).get("reason"),
                "harness_present": bool(contract_section),
                "repro_linked": bool(repro_block),
                "worktrees_excluded": worktrees_excluded,
                **unit_field(clean_unit),
                **(integration.fields if integration else {}),
                **({"replayed": True} if replay else {}),
                **overrides,
            },
            result="spawned",
        )
        enqueue_best_effort("card_name", task_id, {"title": card_title, "phase": "build", "work": unit_body},
                            repo_slug=slug)
        enqueue_unit_name(slug, workstream, unit=clean_unit, card_id=task_id, title=unit_title.strip(), work=unit_body)

    return {
        "ok": True,
        "task_id": task_id,
        "phase": "build",
        "workstream": workstream,
        "repo": full_repo,
        "model": model_info["resolved"],
        "completion_contract": contract,
        "publish_policy": publish_policy,
        "subscribed": subscribed,
        "base_branch": target_base,
        "is_stacked": is_stacked,
        "stack_parent_pr": stack_parent_pr,
        "seed_branch": seed_branch,
        "branch_seeded": branch_seeded,
        "branch_name": branch_kwargs.get("branch_name"),
        "harness_present": bool(contract_section),
        "harness_path": harness_path,
        "repro_linked": bool(repro_block),
        "repro_dir": repro_dir,
        "worktrees_excluded": worktrees_excluded,
        **unit_field(clean_unit),
        **(integration.fields if integration else {}),
    }
