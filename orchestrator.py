"""Phase-based workstream orchestration, holdout isolation, and Kanban DAG creation."""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import stat
import shlex
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .config import (
    PLUGIN_ID,
    WORKER_PROFILE,
    WORKSTREAM_KINDS,
    get_repo,
    get_root_hermes_home_path,
    kanban_spawn_lock,
    list_repos,
    load_settings,
    resolve_design_provider,
    resolve_default_gate_verify_on_ci,
    resolve_default_merge_method,
    resolve_default_publish_policy,
    resolve_gate_verify_on_ci,
    resolve_phase_model,
    resolve_publish_policy,
    resolve_repo_max_retries,
    resolve_rigor,
    resolve_verify_panel,
)
from .config import (  # public re-exports: run-dir helpers live in `config`
    acceptance_file_path as acceptance_file_path,
    design_dir_path as design_dir_path,
    holdout_dir_path as holdout_dir_path,
    investigation_report_path as investigation_report_path,
    repro_dir_path as repro_dir_path,
    run_data_dir as run_data_dir,
    spec_file_path as spec_file_path,
)
from .formal_verification import (
    build_deterministic_verify_evidence,
    ci_pre_gate_required,
    derive_fast_path_from_receipt,
    evaluate_ci_pre_gate,
    evaluate_verification_fast_path,
    phase_3a_blocking_reasons,
    validate_deterministic_verify_receipt,
)
from .git_cli import run_git
from .harness import (
    DEFAULT_HOOK_TIMEOUT,
    HARNESS_DIR_NAME,
    HOOK_KINDS,
    REQUIRED_SECTIONS,
    VERIFY_MD_NAME,
    discover_harness,
    normalize_setup_receipt,
    resolve_holdout_scope,
    run_phase_3a_local,
)
from .metrics import capture_metrics_snapshot, merged_prs_from_trail, thread_cards, workstream_modes_from_trail
from .store_kanban import auto_subscribe_task, find_idempotent_task, query_tenant_cards, resolve_calling_session_id
from .store_kanban import resolve_kanban_db_path
from .summaries import enqueue_best_effort, stable_unit_key, unit_entity_key
from .trail import (
    LiveCheckTracker,
    contains_holdout_reference,
    find_deterministic_verify_receipt,
    log_decision,
    scrub_public,
    query_decisions,
    recall_decisions,
    record_transition,
    render_recall_markdown,
)
from .validators import is_full_sha, stamp_token, validate_branch_field, validate_default_branch, validate_full_sha
from .validators import make_tenant as make_tenant  # public re-export
from .validators import require_clean_str, safe_tenant_dirname, validate_git_ref_name, validate_pr_number
from .validators import validate_unit_slug
from .verification import aggregate_panel_verdicts as aggregate_panel_verdicts  # public re-export
from .vocabulary import DETERMINISTIC_VERIFY_DECISION, canonical_glossary_phase
from .verification import (
    BLACKBOX_MODE_LAYER_A_AND_B,
    BLACKBOX_MODE_LAYER_A_DETERMINISTIC,
    card_targets,
    check_unit_retry_budget,
    evaluate_workstream_closure,
    expected_panel_lane_ids,
    load_panel_lanes,
    parse_unit_slug,
    parse_workstream_mode,
    summarize_panel,
    summarize_unit_retries,
    valid_layer_a_receipt,
)

logger = logging.getLogger("factonio.orchestrator")


BENCHMARK_PRE_OPT_QUESTIONS: tuple[str, ...] = (
    "Which user-visible or SLO metric is too slow or too costly, and what are the current and target numbers?",
    "Is there a reproducible benchmark on fixed, realistic input that measures that metric today?",
    "Where does the time or memory actually go: what does a profiler (not intuition) show as the hot path?",
    "Is the bottleneck in our code, or in I/O, the network, a dependency, or the environment?",
    "What is the best-case bound, and how much of the gap is realistically recoverable?",
    "Which correctness contracts (outputs, ordering, errors, precision) must stay identical after the change?",
    "What complexity or maintenance cost is acceptable for the gain, and what result means stop?",
)

BENCHMARK_MEASUREMENT_MANTRAS: tuple[str, ...] = (
    "No baseline, no optimization: measure before changing anything.",
    "Same input, same machine, same build: compare before and after on identical inputs.",
    "Warm up, then repeat: report median and variance over N runs, never a single sample.",
    "Change one thing at a time and re-measure after each change.",
    "Profile, don't guess: attribute every gain to the hot path the profiler showed.",
    "A faster wrong answer is a regression: correctness tests pass before and after.",
    "Record the exact benchmark command, environment, and raw numbers so anyone can reproduce them.",
)


def _has_design_artifacts(tenant: str) -> Optional[Path]:
    """Return the run's design/ directory if Phase 1b produced files there, else None."""
    d = run_data_dir(tenant) / "design"
    if d.is_dir():
        try:
            if any(p.name != ".gitkeep" for p in d.iterdir()):
                return d
        except OSError:
            pass
    return None


def _phase_model_kwargs(phase: str, repo_slug: str, subphase: Optional[str] = None) -> dict[str, Any]:
    resolved = resolve_phase_model(phase, repo_slug=repo_slug, subphase=subphase)
    model = resolved.get("model")
    provider = resolved.get("provider")
    if not model:
        return {"model_override": None, "provider_override": None, "resolved": resolved}
    return {
        "model_override": model,
        "provider_override": provider or None,
        "resolved": resolved,
    }


def verification_gap_section(escaped_from: str) -> str:
    """Required Define-card section for regressions that escaped a passed Verification."""
    return (
        f"## Verification Gap Analysis (required)\n"
        f"This regression escaped Verification card `{escaped_from}`. Before the task DAG, `spec.md` MUST include a "
        f"`## Verification Gap Analysis` section that analyzes BOTH independent verification lanes "
        f"(naming a single gate, or CI alone, is not sufficient):\n"
        f"1. Why Code Check missed the bug: the code-level check, edge case, or blast-radius invariant that "
        f"failed to catch it.\n"
        f"2. Why Behavior Check missed the bug: the observable behavior, acceptance criterion, or hidden scenario "
        f"gap that failed to catch it.\n"
        f"3. Proposes the cheapest durable structural prevention using the `/correct` enforcement ladder "
        f"Architecture -> Types -> Lint/CI check naming the fix -> Behavioral test -> Skill text last.\n"
        f"4. Proves the proposed check fails against the original escaped failure before the fix (and passes after), "
        f"recording the exact command, and adds a new hidden black-box scenario reproducing the escape "
        f"(never referenced from `spec.md`).\n"
    )


def _bug_repro_contract(repro_dir: Optional[Path]) -> str:
    """Pure: the Definition-only `## Bug Regression Contract` (failing public-boundary test in `repro/`)."""
    target = f"`{repro_dir}`" if repro_dir is not None else "`runs/<tenant>/repro/`"
    return (
        "## Bug Regression Contract\n"
        f"1. Author ONE self-contained failing regression test into {target} that exercises the bug through a "
        "public boundary (CLI, HTTP API, or documented entrypoint). Never write to, commit in, or mutate the "
        "repository checkout; run probes against a scratch copy.\n"
        "2. Prove it fails on the current base checkout (read-only) and record the exit code.\n"
        "3. Add `## Failing Regression Test` to `spec.md` with: the exact artifact path, the intended repo "
        "destination path, the exact run command, and the observed failing exit code plus a 1-line error "
        "signature on base.\n"
        "4. This regression test is shared with Build and Code Check; keep the hidden black-box bug "
        "checks distinct from it, and keep `spec.md` and the regression test free of `holdout/` references.\n"
        "5. Complete with `repro_test_path`, `repro_command`, and `repro_base_exit_code` in metadata.\n"
    )


def mode_contract_section(kind: str, *, report_path: Optional[Path] = None, repro_dir: Optional[Path] = None) -> str:
    """Mode-specific card section for `bug`, `refactor`, `perf`, and `investigate` workstreams ("" otherwise)."""
    if kind == "bug":
        return _bug_repro_contract(repro_dir)
    if kind == "refactor":
        return (
            "## Refactor Contract (behavior preservation)\n"
            "1. Pin current behavior BEFORE any internal edit: identify the existing contract/characterization "
            "tests covering every touched public surface (functions, CLI output, API responses, schemas, "
            "persisted data); add missing characterization tests first and prove they pass on the base.\n"
            "2. Pinned tests stay byte-for-byte unchanged through the refactor; editing or loosening one is a "
            "behavior change that needs explicit spec authorization.\n"
            "3. Code Check verifies zero unintended behavioral drift: same inputs give the same outputs, errors, "
            "and side effects before and after.\n"
        )
    if kind == "perf":
        questions = "\n".join(f"{i}. {q}" for i, q in enumerate(BENCHMARK_PRE_OPT_QUESTIONS, 1))
        mantras = "\n".join(f"{i}. {m}" for i, m in enumerate(BENCHMARK_MEASUREMENT_MANTRAS, 1))
        return (
            "## Performance Contract (benchmark-checklist)\n"
            "Answer every pre-optimization question (in `spec.md`, or in the PR body when Definition is skipped) "
            "before proposing a change, and follow every measurement mantra. Code Check compares before/after "
            "benchmarks on identical inputs, checks warmup and variance, and rejects any correctness regression.\n\n"
            f"### 7 Pre-Optimization Questions\n{questions}\n\n"
            f"### 7 Measurement Mantras\n{mantras}\n"
        )
    if kind == "investigate":
        return (
            "## Investigation Contract (read-only)\n"
            "This is a strictly read-only forensic / root-cause investigation.\n"
            f"- Write the findings ONLY to `{report_path}` (symptom, reproduction, eliminated hypotheses with the "
            "probe that killed each, root cause with file/symbol evidence, and recommended next workstream).\n"
            "- Do NOT edit, create, or delete repository source files; do NOT commit, push, create branches, "
            "or open pull requests. Speculative fixes are forbidden.\n"
            "- Do not author a Task DAG or spawn Implementation cards. If a fix is warranted, recommend a "
            "follow-up `bug`, `feature`, `refactor`, or `perf` workstream in the report.\n"
            "- Probes run in a scratch directory or a throwaway clone, never in the registered checkout.\n"
        )
    return ""


def _completion_contract_for_repo(repo: dict[str, Any]) -> str:
    """Use native GitHub PR contract when branch protection defines required checks.

    ``publish_policy: ask`` always yields ``"local-only"``: the card delivers a verified local
    branch and no PR exists until an explicit ``factonio_publish_pr``. Invalid policy raises.
    """
    if resolve_publish_policy(repo=repo) == "ask":
        return "local-only"
    ci_mode = str(repo.get("ci_contract") or "auto").lower()
    if ci_mode == "local-only":
        return "local-only"
    if ci_mode == "github" or (ci_mode == "auto" and repo.get("has_required_checks")):
        return str(repo["repo"])
    return "local-only"


def local_only_delivery_section(base_branch: str) -> str:
    """Implementation-card section for ``publish_policy: ask``: commit locally, never push or open a PR."""
    return (
        "## Local-Only Delivery (publish_policy: ask)\n"
        "This repository requires an explicit publish approval, so these rules replace the skill's publish steps. "
        "Deliver a verified local branch only:\n"
        "1. Commit on this local worktree branch. Do NOT run `git push` and do NOT run `gh pr create`: no remote "
        "branch, no pull request, and no `factonio_pr_gate` from this card.\n"
        "2. Run the repository's local build, lint and test commands (and the `.factonio/` harness when present) "
        "until they pass.\n"
        "3. Prepare a PR briefing of <= 40 lines (Why / What changed / Scope / Tradeoffs / Blast Radius / "
        "Verification) without publishing it.\n"
        f"4. Report in `kanban_complete` metadata: `branch` (this worktree branch), `base_branch` (`{base_branch}`), "
        "`head_sha` (the full `git rev-parse HEAD`), `pr_title`, and `pr_body` (the briefing), plus `repo` and "
        "`checks_run`.\n"
        "The orchestrator verifies this exact local `head_sha` (`factonio_spawn_verify` with `branch` + `head_sha`) "
        "and publishes it only after explicit approval with `factonio_publish_pr`.\n"
    )


RECALL_SECTION_MAX_CHARS = 2000


def _definition_recall(repo_ids: list[str], request: str, tenant: str) -> tuple[str, int]:
    """Best-effort read-only recall block for a Definition card; ``("", 0)`` on no match or error.

    ``repo_ids`` carries every identifier of the registered repository (``owner/repo`` and slug), since
    decisions may have been logged under either.
    """
    try:
        recall = recall_decisions(repo=repo_ids, query=request, exclude_tenant=tenant, limit=8)
        if not recall.get("ok") or not recall.get("items"):
            return "", 0
        section = render_recall_markdown(recall, max_chars=RECALL_SECTION_MAX_CHARS)
        if contains_holdout_reference(section):  # information barrier: fail closed, never inject
            logger.warning("factonio recall dropped for %s: holdout reference survived redaction", tenant)
            return "", 0
        return section, len(recall["items"])
    except Exception as exc:  # recall is advisory: it must never block starting a workstream
        logger.warning("factonio recall skipped for %s: %s", tenant, exc)
        return "", 0


def _build_direct_impl_card(ctx: dict[str, Any], *, publish_policy: str) -> tuple[str, str]:
    """``(title, body)`` of a direct (``skip_define`` / ``quick``) Build card."""
    repo = ctx["repo"]
    body = (
        f"## Factonio Build Card\n"
        f"- Repository: `{ctx['full_repo']}` (`{ctx['repo_path']}`)\n"
        f"- Workstream tenant: `{ctx['tenant']}`\n"
        f"{_unit_line(ctx.get('unit'))}"
        f"- Merge policy: `{repo.get('merge_policy', 'ask')}`\n"
        f"- Publish policy: `{publish_policy}`\n"
        f"- Max retries: `{repo.get('max_fix_rounds', 3)}`\n"
        f"{ctx['issue_line']}{ctx['escape_line']}\n"
        f"## Task\n{ctx['request'].strip()}\n\n"
        f"## Instructions\n"
    )
    if publish_policy == "ask":
        body += (
            "Follow the preloaded `factonio:build` skill, except that publication is replaced by the "
            "Local-Only Delivery rules below.\n\n"
            + local_only_delivery_section(str(repo.get("default_branch") or "main"))
        )
    else:
        body += (
            f"Follow the preloaded `factonio:build` skill. Implement the scoped change in this worktree, "
            f"run repository tests, push the branch, open a PR against `{repo.get('default_branch', 'main')}`, "
            f"and record `pr_number`, `published_pr`, `head_sha`, and `repo` in completion metadata.\n"
        )
    if ctx["mode_section"]:
        body += "\n" + ctx["mode_section"]
    contract_section = _format_impl_verification_contract(ctx["repo_path"])
    if contract_section:
        body += "\n" + contract_section
    return f"{ctx['escape_prefix']}[build] {ctx['short_title']}", body


def _mode_lines(kind: str) -> str:
    """Canonical ``- Workstream Mode:`` field plus the ``- Mode:`` stamp `verification.parse_workstream_mode` reads."""
    return f"- Workstream Mode: `{kind}`\n- Mode: `{kind}`\n"


def _build_investigate_card(ctx: dict[str, Any], *, kind: str, report_path: Optional[Path]) -> tuple[str, str]:
    body = (
        f"## Factonio Define Card (read-only investigation)\n"
        f"- Repository: `{ctx['full_repo']}` (`{ctx['repo_path']}`)\n"
        f"- Workstream tenant: `{ctx['tenant']}`\n"
        f"{_mode_lines(kind)}"
        f"- Investigation report path: `{report_path}`\n"
        f"{ctx['issue_line']}{ctx['escape_line']}\n"
        f"## Request\n{ctx['request'].strip()}\n\n"
        f"## Instructions\n"
        f"Follow the preloaded `factonio:define` skill (§1c investigate contract). Inspect the repository at "
        f"`{ctx['repo_path']}` read-only, reproduce and root-cause the problem, and write the report to "
        f"`{report_path}`. Complete the card with `report_path` and `root_cause` in metadata.\n\n"
        + ctx["mode_section"]
    )
    if ctx["escaped_from"]:
        body += (
            "\n" + verification_gap_section(str(ctx["escaped_from"]))
            + f"In investigate mode, write this analysis into `{report_path}` instead of `spec.md`.\n"
        )
    return f"{ctx['escape_prefix']}[define] [investigate] {ctx['short_title']}", body


_DEFINE_MODE_LABELS = {
    "bug": "bug diagnosis",
    "refactor": "behavior-preserving refactor",
    "perf": "performance optimization",
}


_PROSE_SCENARIO_INSTRUCTION = (
    "Hidden scenarios are prose `.md` files only, never executable scripts (`.py`, `.js`, `.mjs`, `.cjs`, `.sh`); "
    "nothing under the holdout directory is ever executed.\n"
)


def _acceptance_instructions(acceptance_path: Path) -> str:
    return (
        f"Also write `{acceptance_path}`: the public Acceptance Contract Behavior Check reads instead of "
        f"`spec.md`. It contains ONLY the Goals & Acceptance Criteria, the Non-goals, and the public Verification "
        f"commands / runnable contracts (zero Technical approach, zero `holdout/` references).\n"
    )


def _build_define_card(
    ctx: dict[str, Any],
    *,
    kind: str,
    spec_path: Path,
    holdout_dir: Path,
    report_path: Optional[Path],
    acceptance_path: Optional[Path],
    repro_dir: Optional[Path] = None,
) -> tuple[str, str]:
    """``(title, body)`` of a Define card (read-only ``investigate`` or spec-writing)."""
    if acceptance_path is None:
        return _build_investigate_card(ctx, kind=kind, report_path=report_path)
    body = (
        f"## Factonio Define Card ({_DEFINE_MODE_LABELS.get(kind, 'feature definition')})\n"
        f"- Repository: `{ctx['full_repo']}` (`{ctx['repo_path']}`)\n"
        f"- Workstream tenant: `{ctx['tenant']}`\n"
        f"{_mode_lines(kind)}"
        f"- Specification output path: `{spec_path}`\n"
        f"- Acceptance Contract output path: `{acceptance_path}`\n"
        f"- Hidden Holdout directory: `{holdout_dir}`\n"
        + (f"- Regression test artifact directory: `{repro_dir}`\n" if repro_dir is not None else "")
        + f"{ctx['issue_line']}{ctx['escape_line']}\n"
        f"## Request\n{ctx['request'].strip()}\n\n"
        f"## Instructions\n"
        f"Follow the preloaded `factonio:define` skill. Inspect the repository at `{ctx['repo_path']}`, "
        f"write `{spec_path}` (goals, acceptance criteria, technical approach, and parallel task DAG), "
        f"and write hidden black-box verification scenarios under `{holdout_dir}` (never referenced inside `spec.md`).\n"
        f"A multi-unit Task DAG (>1 unit) puts each unit's scenarios in `{holdout_dir}/<unit-slug>/` (matching "
        f"`units[].slug`) so Behavior Check scopes to that unit; a single-unit DAG keeps them flat.\n"
        + _PROSE_SCENARIO_INSTRUCTION
        + _acceptance_instructions(acceptance_path)
    )
    if ctx["mode_section"]:
        body += "\n" + ctx["mode_section"]
    if ctx["escaped_from"]:
        body += "\n" + verification_gap_section(str(ctx["escaped_from"]))
    return f"{ctx['escape_prefix']}[define] {ctx['short_title']}", body


def _trail_phase(phase: str) -> str:
    """Canonical GLOSSARY.md phase written to `trail.db` (``implement`` -> ``build``); readers accept both."""
    return canonical_glossary_phase(phase)


def _unit_line(unit: Optional[str]) -> str:
    """The ``- Unit:`` card header stamp parsed by `verification.parse_unit_slug` (\"\" when unset)."""
    return f"- Unit: `{unit}`\n" if unit is not None else ""


def _optional_unit(unit: Any) -> Optional[str]:
    return None if unit is None else validate_unit_slug(unit)


def _unit_field(unit: Optional[str]) -> dict[str, Any]:
    """Additive ``unit`` result / evidence key; ``{}`` keeps legacy keys unchanged."""
    return {} if unit is None else {"unit": unit}


def _strict_flag(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean; got {value!r}")
    return value


def _require_unit_stamp(text: str, unit: Optional[str], where: str) -> None:
    """Fail closed unless ``text`` parses (`verification.parse_unit_slug`) to exactly ``unit`` (``None``: unstamped).

    A conflicting, duplicated-but-different or malformed ``- Unit:`` line would make a Build card parse as another
    Unit or as unstamped, escaping the unified Retry budget.
    """
    found = parse_unit_slug(text)
    if found != unit:
        raise ValueError(
            f"{where} carries a `- Unit:` stamp that parses as {found!r}, not the requested unit {unit!r}; "
            "remove `- Unit:` lines from the supplied text and pass `unit` instead."
        )


def _require_supplied_unit_stamp(unit: Optional[str], *texts: Any) -> None:
    """Before any side effect: caller-supplied text must not add or contradict the card's ``- Unit:`` stamp."""
    supplied = "\n".join(t for t in texts if isinstance(t, str))
    _require_unit_stamp(_unit_line(unit) + supplied, unit, "Supplied card text")


def _direct_unit(unit: Any, go_direct: bool) -> Optional[str]:
    if unit is not None and not go_direct:
        raise ValueError("unit applies only to direct Build workstreams (kind='quick' or skip_define=True)")
    return _optional_unit(unit)


def _enqueue_unit_name(repo_slug: str, tenant: str, *, unit: Optional[str], card_id: str, title: str,
                       work: str) -> None:
    """Opt-in `unit_name` keyed by the Build card's `stable_unit_key` (``unit:<slug>``, else ``card:<id>``)."""
    key = stable_unit_key(unit_slug=unit, earliest_impl_card_id=card_id)
    if key is not None:
        enqueue_best_effort("unit_name", unit_entity_key(tenant, key), {"title": title, "unit": unit, "work": work},
                            repo_slug=repo_slug)


def _enqueue_start_summaries(ctx: Mapping[str, Any], task_id: str, card_title: str, *, phase: str,
                             go_direct: bool) -> None:
    """Opt-in names for a new workstream, its first card and (direct Build only) its delivery unit."""
    slug, tenant, request = str(ctx["repo"]["slug"]), str(ctx["tenant"]), str(ctx["request"])
    enqueue_best_effort("workstream_name", tenant,
                        {"title": ctx["short_title"], "request": request, "repository": ctx["full_repo"]},
                        repo_slug=slug)
    enqueue_best_effort("card_name", task_id, {"title": card_title, "phase": phase, "request": request},
                        repo_slug=slug)
    if go_direct:
        _enqueue_unit_name(slug, tenant, unit=ctx.get("unit"), card_id=task_id, title=card_title, work=request)


def start_workstream(
    repo_spec: str,
    request: str,
    *,
    kind: str = "feature",
    title: Optional[str] = None,
    issue_number: Optional[int] = None,
    skip_define: bool = False,
    escaped_from: Optional[str] = None,
    session_id: Optional[str] = None,
    board: Optional[str] = None,
    unit: Optional[str] = None,
) -> dict[str, Any]:
    """Start a Factonio workstream on a registered GitHub repository.

    ``unit`` (direct ``quick`` / ``skip_define`` Build cards only) stamps a validated `Unit` slug on the card.
    """
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    canon_kind = (kind or "feature").strip().lower()
    if canon_kind not in WORKSTREAM_KINDS:
        raise ValueError(f"kind must be one of {', '.join(repr(k) for k in WORKSTREAM_KINDS)}, got {kind!r}")
    read_only = canon_kind == "investigate"
    if read_only and skip_define:
        raise ValueError(
            "kind='investigate' is a read-only Definition-phase workstream and cannot skip_define; "
            "use kind='bug' or 'quick' for a code change."
        )
    clean_unit = _direct_unit(unit, bool(skip_define) or canon_kind == "quick")
    if skip_define or canon_kind == "quick":
        _require_supplied_unit_stamp(clean_unit, request, escaped_from)

    repo = get_repo(repo_spec)
    if repo is None:
        raise ValueError(
            f"Repository {repo_spec!r} is not registered with Factonio. "
            "Run `hermes factonio add owner/repo` or call `factonio_add_repo` first."
        )

    slug = str(repo["slug"])
    full_repo = str(repo["repo"])
    repo_path = str(repo["path"])
    project_slug = str(repo.get("project_slug") or slug)
    short_title = (title or request.strip().splitlines()[0])[:72].strip()
    tenant = make_tenant(slug, issue_number=issue_number, label=short_title if issue_number is None else None)
    spec_path = spec_file_path(tenant)
    holdout_dir = holdout_dir_path(tenant)
    report_path = investigation_report_path(tenant) if read_only else None
    go_direct = skip_define or canon_kind == "quick"
    repro_dir = repro_dir_path(tenant) if canon_kind == "bug" and not go_direct else None
    # The bug contract is Definition-only: a direct Implementation card has no `[define]` to author the test.
    mode_section = "" if go_direct and canon_kind == "bug" else mode_contract_section(
        canon_kind, report_path=report_path, repro_dir=repro_dir
    )
    publish_policy = resolve_publish_policy(repo=repo)
    recall_count = 0
    phase = "implement" if go_direct else "define"
    model_info = _phase_model_kwargs(phase, slug)
    acceptance_path = acceptance_file_path(tenant) if not (go_direct or read_only) else None
    ctx = {
        "repo": repo,
        "full_repo": full_repo,
        "repo_path": repo_path,
        "tenant": tenant,
        "short_title": short_title,
        "request": request,
        "mode_section": mode_section,
        "escape_prefix": "[escape] " if escaped_from else "",
        "escape_line": f"\nEscaped from: {escaped_from}\n" if escaped_from else "",
        "issue_line": f"- GitHub Issue: {full_repo}#{int(issue_number)}\n" if issue_number is not None else "",
        "escaped_from": escaped_from,
        "unit": clean_unit,
    }

    if go_direct:
        card_title, card_body = _build_direct_impl_card(ctx, publish_policy=publish_policy)
        _require_unit_stamp(card_body, clean_unit, "Generated Build card body")
        skill_name = "factonio:build"
        goal_mode = False
        contract = _completion_contract_for_repo(repo)
    else:
        card_title, card_body = _build_define_card(
            ctx, kind=canon_kind, spec_path=spec_path, holdout_dir=holdout_dir,
            report_path=report_path, acceptance_path=acceptance_path, repro_dir=repro_dir,
        )
        recall_section, recall_count = _definition_recall([full_repo, slug], request, tenant)
        if recall_section:
            card_body += "\n" + recall_section
        skill_name = "factonio:define"
        goal_mode = True
        contract = "local-only"
    workspace_kind = "worktree" if go_direct else "dir"
    workspace_path = repo_path

    effective_session_id = resolve_calling_session_id(session_id)
    with connect_closing(board=board) as conn:
        task_id = kb.create_task(
            conn,
            title=card_title,
            body=card_body,
            assignee=WORKER_PROFILE,
            created_by=PLUGIN_ID,
            workspace_kind=workspace_kind,
            workspace_path=workspace_path,
            project_id=project_slug if go_direct else "",
            tenant=tenant,
            skills=[skill_name],
            model_override=model_info["model_override"],
            provider_override=model_info["provider_override"],
            goal_mode=goal_mode,
            session_id=effective_session_id,
            board=board,
            completion_contract=contract,
        )
        subscribed = auto_subscribe_task(conn, task_id, session_id=effective_session_id)

    record_transition(
        "start_workstream",
        tenant=tenant,
        repo_slug=slug,
        phase=_trail_phase(phase),
        card_id=task_id,
        why=short_title,
        evidence={
            "kind": canon_kind,
            "skill": skill_name,
            "issue_number": issue_number,
            "skip_define": bool(go_direct),
            "read_only": read_only,
            "escaped_from": escaped_from,
            "completion_contract": contract,
            "publish_policy": publish_policy,
            **_unit_field(clean_unit),
        },
        result="spawned",
    )
    if escaped_from:
        record_transition(
            "escaped_regression",
            tenant=tenant,
            repo_slug=slug,
            phase="escape",
            card_id=task_id,
            why=f"Regression escaped verification card {escaped_from}",
            evidence={"escaped_from": str(escaped_from), "fix_card_id": task_id},
            result="recorded",
        )
    _enqueue_start_summaries(ctx, task_id, card_title, phase=phase, go_direct=go_direct)

    return {
        "ok": True,
        "task_id": task_id,
        "phase": phase,
        "skill": skill_name,
        "tenant": tenant,
        "repo": full_repo,
        "repo_slug": slug,
        "spec_path": str(spec_path),
        "holdout_dir": str(holdout_dir),
        "model": model_info["resolved"],
        "completion_contract": contract,
        "publish_policy": publish_policy,
        "subscribed": subscribed,
        "kind": canon_kind,
        "read_only": read_only,
        "report_path": str(report_path) if report_path is not None else None,
        "acceptance_path": str(acceptance_path) if acceptance_path is not None else None,
        "repro_dir": str(repro_dir) if repro_dir is not None else None,
        "recall_count": recall_count,
        **_unit_field(clean_unit),
    }


# ---------------------------------------------------------------------------
# Read-only Workstream closure and Unit Retry guards (no new state: kanban.db + trail.db projections)
# ---------------------------------------------------------------------------


def _closure_cards(tasks: list[dict[str, Any]], runs_by_task: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Raw tenant cards plus the ``pr`` target `evaluate_workstream_closure` matches against merged PRs."""
    return [{**task, "pr": card_targets(task, list(runs_by_task.get(task["id"]) or []))[0]} for task in tasks]


def _card_pr_keys(cards: list[dict[str, Any]]) -> set[tuple[str, int]]:
    keys: set[tuple[str, int]] = set()
    for card in cards:
        pr = card.get("pr") or {}
        repo, number = pr.get("repo"), pr.get("number")
        if isinstance(repo, str) and repo.strip() and type(number) is int and number > 0:
            keys.add((repo.strip().lower(), number))
    return keys


def _registry_repo_aliases() -> dict[str, str]:
    """Lowercase slug / ``owner/repo`` -> canonical ``owner/repo``; ``{}`` when the registry is unreadable."""
    try:
        repos = list_repos()
    except (OSError, ValueError, TypeError):
        return {}
    aliases: dict[str, str] = {}
    for slug, info in repos.items():
        full = info.get("repo") if isinstance(info, Mapping) else None
        if isinstance(full, str) and full.strip() and not contains_holdout_reference(full):
            aliases.update({str(slug).lower(): full, full.lower(): full})
    return aliases


def _workstream_mode(tenant: str, cards: list[dict[str, Any]], runs_by_task: Mapping[str, Any],
                     trail_db: Optional[Path]) -> tuple[Optional[str], Optional[str]]:
    """``(kind, stamped report_path)``: the newest ``start_workstream`` row wins over the card stamp."""
    stamped = next((m for m in (parse_workstream_mode(c, list(runs_by_task.get(c["id"]) or [])) for c in cards) if m),
                   None) or {}
    trail_kind = (workstream_modes_from_trail([tenant], db_path=trail_db).get(tenant) or {}).get("kind")
    return trail_kind or stamped.get("kind"), stamped.get("report_path")


def _report_exists(tenant: str, stamped_path: Optional[str]) -> bool:
    """Read-only: is the investigation report a regular file? (never creates the run directory)"""
    path = stamped_path or str(
        get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "runs" / safe_tenant_dirname(tenant) / "investigation.md"
    )
    if contains_holdout_reference(path):
        return False
    try:
        return Path(path).is_file()
    except (OSError, ValueError):
        return False


def _closure_snapshot(tenant: str, board: Optional[str], trail_db: Optional[Path]
                      ) -> tuple[dict[str, Any], list[dict[str, Any]], Mapping[str, Any]]:
    """``(closure status, tenant tasks, runs_by_task)`` strictly read-only; ``ok: False`` on an unreadable DB."""
    db_path = resolve_kanban_db_path(board)
    status, tasks, runs = query_tenant_cards(db_path, tenant=tenant)
    if status == "unreadable":
        return {"ok": False, "tenant": tenant, "closed": False, "closed_reason": None,
                "error": f"kanban.db at {db_path} is unreadable; workstream closure cannot be determined"}, [], {}
    cards = _closure_cards(tasks, runs)
    kind, report_path = _workstream_mode(tenant, cards, runs, trail_db)
    merged = merged_prs_from_trail(
        [tenant], card_prs_by_tenant={tenant: _card_pr_keys(cards)}, repo_aliases=_registry_repo_aliases(),
        db_path=trail_db,
    ).get(tenant, [])
    report_exists = kind == "investigate" and _report_exists(tenant, report_path)
    closure = evaluate_workstream_closure(kind, cards, merged, report_exists=report_exists)
    return {"ok": True, "tenant": tenant, "kind": kind, **closure, "closed_reason": closure["reason"],
            "merged_prs": merged, "report_exists": report_exists}, tasks, runs


def workstream_closure_status(
    tenant: str,
    *,
    board: Optional[str] = None,
    trail_db: Optional[Path] = None,
) -> dict[str, Any]:
    """Read-only `Workstream` closure: ``{ok, tenant, kind, closed, reason, closed_reason, units_total,
    merged_units, active_cards, merged_prs, report_exists}``.

    Projects `query_tenant_cards` + `workstream_modes_from_trail` + `merged_prs_from_trail` through
    `evaluate_workstream_closure`; never creates `kanban.db`, `trail.db` or run directories. An unreadable
    `kanban.db` fails closed (``ok: False``, ``closed: False``, ``error``).
    """
    return _closure_snapshot(tenant, board, trail_db)[0]


def _guard_closed_workstream(tenant: str, board: Optional[str], allow: bool
                             ) -> tuple[bool, list[dict[str, Any]], Mapping[str, Any]]:
    """Refuse (``ValueError``) to spawn onto a closed or undeterminable workstream unless ``allow``.

    Returns ``(override_used, tenant tasks, runs_by_task)``.
    """
    closure, tasks, runs = _closure_snapshot(tenant, board, None)
    if not closure["ok"]:
        raise ValueError(f"Refusing to spawn onto workstream {tenant!r}: {closure['error']}.")
    if closure["closed"] and not allow:
        raise ValueError(
            f"Workstream {tenant!r} is closed ({closure['reason']}). Start a new workstream "
            "(factonio_start(..., escaped_from=<card id>) for a regression) or pass allow_closed_workstream=True."
        )
    return bool(closure["closed"]), tasks, runs


def _guard_unit_retry_budget(unit: Optional[str], repo: Mapping[str, Any], tasks: list[dict[str, Any]],
                             runs: Mapping[str, Any], allow: bool) -> bool:
    """Unified `Retry` budget for another Build card on ``unit``; returns whether the override was used."""
    if unit is None:
        return False
    limit = resolve_repo_max_retries(repo)
    entry = summarize_unit_retries(tasks, runs, max_retries=limit)["by_unit"].get(unit)
    allowed, reason = check_unit_retry_budget(entry, limit)
    if allowed:
        return False
    if not allow:
        used = (entry or {}).get("retries")
        raise ValueError(
            f"Unit {unit!r}: {reason} (retries used: {used}, max_retries: {limit}). Escalate, or pass "
            "allow_retry_overflow=True to spawn another Build card (recorded in trail.db)."
        )
    return True


def spawn_design_card(
    repo_spec: str,
    tenant: str,
    *,
    title: Optional[str] = None,
    brief: Optional[str] = None,
    provider: Optional[str] = None,
    parents: Optional[list[str]] = None,
    session_id: Optional[str] = None,
    board: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    allow_closed_workstream: bool = False,
) -> dict[str, Any]:
    """Create a Phase 1b Design card (pure-Hermes prototyping by default, or opt-in Claude Design `/design`).

    A closed workstream (`workstream_closure_status`) is refused before any card or directory exists unless
    ``allow_closed_workstream=True`` (recorded as ``closed_workstream_override`` in trail.db). The guard and card
    creation run under `kanban_spawn_lock`; replaying an existing non-archived ``idempotency_key`` returns that card.
    """
    allow_closed = _strict_flag(allow_closed_workstream, "allow_closed_workstream")
    repo = get_repo(repo_spec)
    if repo is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio.")
    with kanban_spawn_lock(resolve_kanban_db_path(board)):
        return _spawn_design_locked(repo, tenant, title=title, brief=brief, provider=provider, parents=parents,
                                    session_id=session_id, board=board, idempotency_key=idempotency_key,
                                    allow_closed=allow_closed)


def _spawn_design_locked(repo: dict[str, Any], tenant: str, *, title: Optional[str], brief: Optional[str],
                         provider: Optional[str], parents: Optional[list[str]], session_id: Optional[str],
                         board: Optional[str], idempotency_key: Optional[str], allow_closed: bool) -> dict[str, Any]:
    """`spawn_design_card` under `kanban_spawn_lock`: an idempotent replay skips the closed-workstream refusal."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    replay = find_idempotent_task(resolve_kanban_db_path(board), idempotency_key) is not None
    closed_override = False if replay else _guard_closed_workstream(tenant, board, allow_closed)[0]

    slug = str(repo["slug"])
    full_repo = str(repo["repo"])
    repo_path = str(repo["path"])
    spec_path = spec_file_path(tenant)
    design_dir = design_dir_path(tenant)
    design_info = resolve_design_provider(repo_slug=slug, override=provider)

    if design_info["effective"] == "off":
        record_transition(
            "skip_design",
            tenant=tenant,
            repo_slug=slug,
            phase="design",
            why=str(design_info["reason"]),
            evidence={"design_provider": design_info["configured"]},
            result="skipped",
        )
        return {
            "ok": False,
            "skipped": True,
            "phase": "design",
            "tenant": tenant,
            "repo": full_repo,
            "design_provider": design_info,
            "reason": design_info["reason"],
        }

    if design_info["configured"] == "claude-design" and not design_info["claude_available"]:
        raise ValueError(
            f"{design_info['reason']} Install `claude` on PATH, or set `design_provider` to `hermes`."
        )

    model_info = _phase_model_kwargs("design", slug)
    short_title = (title or f"UI/UX design for {tenant}").strip()[:108]
    brief_block = f"\n## Design Brief\n{brief.strip()}\n" if (brief and brief.strip()) else ""

    body = (
        f"## Factonio Design Card\n"
        f"- Repository: `{full_repo}` (`{repo_path}`)\n"
        f"- Workstream tenant: `{tenant}`\n"
        f"- Specification: `{spec_path}`\n"
        f"- Design output directory: `{design_dir}`\n"
        f"- Design provider: `{design_info['effective']}` (configured: `{design_info['configured']}`)\n"
        f"- Approval policy: `{design_info['approval']}`\n"
        f"{brief_block}\n"
        f"## Information Barrier\n"
        f"Read only the repository and `{spec_path}`. Do not search for or read any `holdout/` files.\n\n"
        f"## Instructions\n"
        f"Follow the preloaded `factonio:design` skill using provider `{design_info['effective']}`. "
        f"Lock the Flow first, walk the repo-grounded Component Decision Path, and propagate both into "
        f"`{design_dir}/.design-brief.md`. "
        f"Write `{design_dir}/DESIGN.md` (Flow, Feature Word List, Component Decision Path, State Matrix, "
        f"Acceptance Criteria -> Behavior Map, Non-Goals) plus self-contained static HTML previews under `{design_dir}`, "
        f"then self-audit rendered desktop + narrow screenshots before completing "
        f"(and record the `claude.ai/artifact/<id>` link when using `claude-design`). "
        f"Do not edit repository production code or open a PR from this card.\n"
    )

    card_title = f"[design] {short_title}"[:120]
    effective_session_id = resolve_calling_session_id(session_id)
    with connect_closing(board=board) as conn:
        task_id = kb.create_task(
            conn,
            title=card_title,
            body=body,
            assignee=WORKER_PROFILE,
            created_by=PLUGIN_ID,
            workspace_kind="dir",
            workspace_path=repo_path,
            project_id="",
            tenant=tenant,
            parents=parents or [],
            idempotency_key=idempotency_key,
            skills=["factonio:design"],
            model_override=model_info["model_override"],
            provider_override=model_info["provider_override"],
            goal_mode=True,
            session_id=effective_session_id,
            board=board,
            completion_contract="local-only",
        )
        subscribed = auto_subscribe_task(conn, task_id, session_id=effective_session_id)

    record_transition(
        "spawn_design",
        tenant=tenant,
        repo_slug=slug,
        phase="design",
        card_id=task_id,
        why=short_title,
        evidence={
            "design_provider": design_info["effective"],
            "approval": design_info["approval"],
            "parents": list(parents or []),
            **({"closed_workstream_override": True} if closed_override else {}),
        },
        result="spawned",
    )
    enqueue_best_effort("card_name", task_id, {"title": card_title, "phase": "design", "brief": brief or ""},
                        repo_slug=slug)

    return {
        "ok": True,
        "task_id": task_id,
        "phase": "design",
        "skill": "factonio:design",
        "tenant": tenant,
        "repo": full_repo,
        "design_dir": str(design_dir),
        "design_provider": design_info,
        "model": model_info["resolved"],
        "subscribed": subscribed,
    }


IMPL_PREFLIGHT_COMMANDS: tuple[str, ...] = (
    "hermes factonio harness check . --run-doctor --run-hooks --run-cqs --json",
    "hermes factonio harness audit . --json",
)
_FORMAL_SPEC_SUFFIXES = (".qnt", ".tla")
_FORMAL_DIR_MAX_ENTRIES = 64
_TRACE_CONFIG_MAX_BYTES = 65536
_CONTRACT_TOKEN_MAX_CHARS = 1024

FormalContractEntry = tuple[str, list[str], Optional[str], Optional[str]]


def _safe_inline_token(value: Any) -> Optional[str]:
    """A value safe to render inside backticks on one card line; ``None`` (drop it) otherwise.

    Fail closed: non-strings, empty or oversized values, backticks, any Unicode ``C*`` character (control,
    format / bidi, surrogate, private-use, unassigned) and line / paragraph separators are dropped, so a
    malformed `.factonio/` field never reaches a card body.
    """
    if not isinstance(value, str) or not value.strip() or len(value) > _CONTRACT_TOKEN_MAX_CHARS:
        return None
    return None if any(_unsafe_contract_char(ch) for ch in value) else value


def _contract_token(value: Any) -> Optional[str]:
    """A `_safe_inline_token` that also carries no holdout reference (Implementation cards are holdout-blind)."""
    token = _safe_inline_token(value)
    return None if token is None or contains_holdout_reference(token) else token


def _unsafe_contract_char(ch: str) -> bool:
    category = unicodedata.category(ch)
    return ch == "`" or category.startswith("C") or category in ("Zl", "Zp")


def _contract_relpath(value: Any) -> Optional[str]:
    """A `_contract_token` that is also a clean repo-relative POSIX path (no ``..``, ``.``, empty or leading ``/``)."""
    token = _contract_token(value)
    if token is None or "\\" in token:
        return None
    return token if all(part not in ("", ".", "..") for part in token.split("/")) else None


def _contract_hooks_line(hooks: list[dict[str, Any]], *, forbid_holdout: bool = True) -> Optional[str]:
    """``- Declared hooks:`` line for valid hooks (``None`` when none survive).

    Non-dict entries and hooks whose ``name`` / ``kind`` fail the token check are dropped; only an omitted
    or ``None`` ``kind`` defaults to ``custom``. ``forbid_holdout=False`` (Black-Box cards) skips the holdout
    reference check but keeps every inline-safety rule.
    """
    token = _contract_token if forbid_holdout else _safe_inline_token
    rendered = []
    for hook in hooks:
        if not isinstance(hook, dict):
            continue
        raw_kind = hook.get("kind")
        name, kind = token(hook.get("name")), token("custom" if raw_kind is None else raw_kind)
        if name and kind:
            rendered.append(f"`{name}` ({kind}, {'optional' if hook.get('optional') else 'required'})")
    return f"- Declared hooks: {', '.join(rendered)}" if rendered else None


def _contract_formal_line(entry: FormalContractEntry) -> Optional[str]:
    name, covers, trace_config, spec_path = entry
    clean_name = _contract_token(name)
    globs = [g for g in (_contract_token(c) for c in covers) if g]
    if not clean_name or not globs:
        return None
    line = f"- Formal spec `{clean_name}` covers {', '.join(f'`{g}`' for g in globs)}"
    spec, trace = _contract_relpath(spec_path), _contract_relpath(trace_config)
    if spec:
        line += f"; model `{spec}`"
    if trace:
        line += f"; trace config `{trace}`"
    return line


def _render_impl_verification_contract(
    info: Mapping[str, Any],
    formal_entries: list[FormalContractEntry],
    extra_formal_specs: list[str],
) -> str:
    """Pure: the holdout-free `## Repo Verification Contract` section of an Implementation card.

    ``""`` unless the harness is present. Every dynamic value passes `_contract_token`, and the rendered
    block is re-checked with `contains_holdout_reference`; any surviving reference drops the whole section.
    """
    verify_md = _contract_token(info.get("verify_md")) if info.get("present") else None
    if not verify_md:
        return ""
    lines = ["## Repo Verification Contract", f"- Playbook: `{verify_md}` (`.factonio/verify.md`)"]
    manifest = _contract_token(info.get("harness_json"))
    if manifest:
        lines.append(f"- Manifest: `{manifest}` (`.factonio/harness.json`)")
    hooks = [h for h in info.get("hooks") or [] if isinstance(h, dict)]
    optional_lines = [_contract_hooks_line(hooks), *(_contract_formal_line(e) for e in formal_entries)]
    lines += [line for line in optional_lines if line]
    specs = [s for s in (_contract_relpath(p) for p in extra_formal_specs) if s]
    if specs:
        lines.append(f"- Formal models: {', '.join(f'`{s}`' for s in specs)}")
    lines += [
        "",
        "Before opening or updating the PR (and after every fix round), run both pre-flight commands from the "
        "worktree root in an isolated `HERMES_HOME` and fix every failure:",
        _shell_block("\n".join(IMPL_PREFLIGHT_COMMANDS)).rstrip("\n"),
        "A failing required hook or a non-clean audit (gate loosening, uncovered changes, stale formal specs) "
        "blocks the PR. Never loosen a hook, threshold, baseline or `sync_commit` to pass. When you edit a file "
        "matched by a formal spec's `covers` globs, re-check that model and advance its `sync_commit` only after "
        "the model check, broken-variant proof and trace replay all pass.",
    ]
    rendered = "\n".join(lines) + "\n"
    return "" if contains_holdout_reference(rendered) else rendered


def _inside_root(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
    except (OSError, ValueError, RuntimeError):
        return False
    return True


def _regular_file_in_root(path: Path, root: Path) -> bool:
    """True for a regular, non-symlink file that resolves strictly inside ``root`` (no I/O beyond ``lstat``)."""
    try:
        st = os.lstat(path)
    except (OSError, ValueError):  # ValueError: embedded NUL or an unencodable (surrogate) path
        return False
    return stat.S_ISREG(st.st_mode) and _inside_root(path, root)


def _trace_config_spec_path(root: Path, trace_config: Optional[str]) -> Optional[str]:
    """Clean repo-relative ``spec_path`` from a contained, bounded trace config JSON (``None`` when absent or unsafe)."""
    relpath = _contract_relpath(trace_config)
    if relpath is None:
        return None
    path = root / relpath
    if not _regular_file_in_root(path, root):
        return None
    try:
        with open(path, "rb") as fh:
            raw = fh.read(_TRACE_CONFIG_MAX_BYTES + 1)
        loaded = json.loads(raw.decode("utf-8")) if len(raw) <= _TRACE_CONFIG_MAX_BYTES else None
    except (OSError, ValueError):
        return None
    return _contract_relpath(loaded.get("spec_path")) if isinstance(loaded, dict) else None


def _formal_dir_specs(root: Path) -> list[str]:
    """Direct regular `.qnt` / `.tla` files of a real (non-symlink) `<root>/.factonio/formal/`, bounded."""
    hdir = root / HARNESS_DIR_NAME
    fdir = hdir / "formal"
    if hdir.is_symlink() or fdir.is_symlink() or not fdir.is_dir():
        return []
    try:
        names = sorted(p.name for p in fdir.iterdir())[:_FORMAL_DIR_MAX_ENTRIES]
    except OSError:
        return []
    return [
        f"{HARNESS_DIR_NAME}/formal/{name}"
        for name in names
        if name.endswith(_FORMAL_SPEC_SUFFIXES) and _regular_file_in_root(fdir / name, root)
    ]


def _discover_formal_contract_paths(
    root: Path, hooks: list[dict[str, Any]]
) -> tuple[list[FormalContractEntry], list[str]]:
    """Read-only: ``(formal_spec entries, extra formal model paths)`` for the Implementation contract.

    Each entry is ``(name, covers, trace_config, spec_path)`` of a `formal_spec` hook; ``spec_path`` is read
    from its `trace_config` JSON only when that is a contained regular file. Extra paths list the direct
    `.qnt` / `.tla` files in `.factonio/formal/` not already named by an entry.
    """
    entries: list[FormalContractEntry] = []
    for hook in hooks:
        if not isinstance(hook, dict) or hook.get("kind") != "formal_spec":
            continue
        covers = [c for c in hook.get("covers") or [] if isinstance(c, str)] if isinstance(hook.get("covers"), list) else []
        raw_tc, raw_name = hook.get("trace_config"), hook.get("name")
        trace_config = raw_tc if isinstance(raw_tc, str) else None
        name = raw_name if isinstance(raw_name, str) else ""
        entries.append((name, covers, trace_config, _trace_config_spec_path(root, trace_config)))
    named = {p for e in entries if e[0] for p in (e[2], e[3]) if p}
    return entries, [p for p in _formal_dir_specs(root) if p not in named]


def _format_impl_verification_contract(repo_path: str | Path) -> str:
    """Thin shell: discover `.factonio/` read-only and render the Implementation contract (``""`` if absent)."""
    try:
        info = discover_harness(repo_path)
        if not info.get("present"):
            return ""
        entries, extra = _discover_formal_contract_paths(Path(repo_path).expanduser(), list(info.get("hooks") or []))
        return _render_impl_verification_contract(info, entries, extra)
    except Exception as exc:  # disclosure is advisory: a broken harness must never block spawning a card
        logger.warning("factonio verification contract skipped for %s: %s", repo_path, exc)
        return ""


_REPRO_MAX_FILES = 16
_REPRO_PROVE_RED = 'hermes factonio harness prove-red . --base origin/<base> --cmd "<test command>" --test-file <test path> --json'


def _validate_repro_test_path(repro_test_path: Any) -> Optional[str]:
    """Pure: an explicit ``repro_test_path`` or ``None``; malformed or holdout-referencing values raise ``ValueError``."""
    if repro_test_path is None:
        return None
    token = _contract_token(repro_test_path)
    if token is None:
        raise ValueError(
            "repro_test_path must be a non-blank single-line string of at most "
            f"{_CONTRACT_TOKEN_MAX_CHARS} characters without backticks, control characters or hidden-scenario references"
        )
    return token


def _validate_explicit_repro_file(raw_path: str) -> str:
    """Read-only: ``raw_path`` when it is an absolute path naming an existing regular file with no ``..``
    part and no symlink on itself or any ancestor (and whose resolved path is holdout-free); anything else
    raises ``ValueError``. Relative paths are refused: the Implementation worker runs in another worktree."""
    p = Path(raw_path)
    if not p.is_absolute():
        raise ValueError("repro_test_path must be an absolute path")
    try:
        if ".." in p.parts or any(q.is_symlink() for q in (p, *p.parents)):
            raise ValueError("repro_test_path must not traverse `..` or any symlink")
        st = os.lstat(p)
        resolved = str(p.resolve(strict=True))
    except OSError as exc:
        raise ValueError(f"repro_test_path is not a readable file: {exc.strerror or 'unreadable'}") from None
    if not stat.S_ISREG(st.st_mode) or contains_holdout_reference(resolved):
        raise ValueError("repro_test_path must be a regular file outside hidden-scenario directories")
    return raw_path


def _discover_repro_files(tenant: str) -> tuple[Optional[Path], list[str]]:
    """Read-only: ``(repro dir, sorted direct regular non-symlink files)``; ``(None, [])`` on anything unsafe."""
    try:
        repro_dir = repro_dir_path(tenant)
        unsafe = repro_dir.parent.is_symlink() or repro_dir.is_symlink() or not _contract_token(str(repro_dir))
        if unsafe or not repro_dir.is_dir():
            return None, []
        names = sorted(os.listdir(repro_dir))
    except (OSError, ValueError):
        return None, []
    files = [str(repro_dir / n) for n in names if n != ".gitkeep" and _regular_file_in_root(repro_dir / n, repro_dir)]
    return repro_dir, [f for f in files if _contract_token(f)][:_REPRO_MAX_FILES]


def _render_impl_repro_section(repro_dir: Optional[str], files: list[str], repro_test_path: Optional[str]) -> str:
    """Pure: the `## Failing Bug Regression Test (from define)` section (``""`` when nothing safe is linked)."""
    explicit = _contract_token(repro_test_path)
    others = [f for f in (_contract_token(x) for x in files) if f and f != explicit]
    if not explicit and not others:
        return ""
    lines = ["## Failing Bug Regression Test (from define)"]
    directory = _contract_token(repro_dir)
    if directory:
        lines.append(f"- Regression test directory: `{directory}`")
    if explicit:
        lines.append(f"- Primary regression test: `{explicit}`")
    if others:
        lines.append(f"- Artifacts: {', '.join(f'`{f}`' for f in others)}")
    lines += [
        "",
        "1. Copy the regression test into the repository test suite verbatim and commit it before the fix; "
        "only trivial import/path boilerplate may change (note it in the PR body).",
        f"2. Prove it fails on the base and passes on the PR (`{_REPRO_PROVE_RED}` when applicable).",
        "3. Fix the bug without deleting, skipping, or weakening any of its assertions.",
    ]
    rendered = "\n".join(lines) + "\n"
    return "" if contains_holdout_reference(rendered) else rendered


def _format_impl_repro_section(tenant: str, repro_test_path: Optional[str]) -> tuple[str, str, Optional[str]]:
    """Thin shell: ``(section block, barrier note, repro dir)`` for an Implementation card.

    An explicit invalid ``repro_test_path`` raises ``ValueError`` (before any card exists); discovery
    problems only drop the section. All three are empty / ``None`` when nothing is linked.
    """
    explicit = _validate_repro_test_path(repro_test_path)
    if explicit is not None:
        explicit = _validate_explicit_repro_file(explicit)
    repro_dir, files = _discover_repro_files(tenant)
    dir_ref = str(repro_dir) if repro_dir else None
    section = _render_impl_repro_section(dir_ref, files, explicit)
    if not section:
        return "", "", None
    barrier_note = "".join(f", `{ref}`" for ref in (dir_ref, explicit) if ref)
    return f"{section}\n", barrier_note, dir_ref


def _stack_sections(
    *, full_repo: str, target_base: str, default_branch: str, stack_parent_pr: Optional[int], publish_policy: str
) -> tuple[str, str]:
    """``(header lines, ## Stacked PR section)`` of a stacked Implementation card."""
    stack_lines = f"- Target base branch: `{target_base}`\n"
    if stack_parent_pr is not None:
        stack_lines += f"- Stack parent PR: `{full_repo}#{stack_parent_pr}`\n"
    if publish_policy == "ask":
        return stack_lines, (
            f"\n## Stacked PR\n"
            f"This unit stacks on `{target_base}`, not `{default_branch}`. Rebase onto and diff against "
            f"`{target_base}` locally and report `base_branch: {target_base}`; the orchestrator opens the PR "
            f"against `{target_base}` with `factonio_publish_pr` after approval.\n"
        )
    return stack_lines, (
        f"\n## Stacked PR\n"
        f"This unit stacks on `{target_base}`, not `{default_branch}`. Run `git fetch origin {target_base}`, "
        f"rebase onto and diff against `origin/{target_base}...HEAD`, and open the PR with "
        f"`gh pr create --base {target_base}`. After the parent lands, the orchestrator restacks this PR "
        f"with `factonio_restack_pr`.\n"
    )


def _spawn_implement_guards(tenant: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                            allow_overflow: bool, allow_closed: bool,
                            idempotency_key: Optional[str]) -> tuple[dict[str, bool], bool]:
    """``(override evidence actually used, replay)``: closed-workstream then Unit Retry budget guards.

    Must run under `kanban_spawn_lock`. Replaying an existing non-archived ``idempotency_key`` (``replay``) skips
    both guards: ``create_task`` returns that card, so no Retry is spent and no branch is seeded.
    """
    if find_idempotent_task(resolve_kanban_db_path(board), idempotency_key) is not None:
        return {}, True
    closed_override, tasks, runs = _guard_closed_workstream(tenant, board, allow_closed)
    overflow = _guard_unit_retry_budget(unit, repo, tasks, runs, allow_overflow)
    return {
        **({"retry_overflow_override": True} if overflow else {}),
        **({"closed_workstream_override": True} if closed_override else {}),
    }, False


def spawn_implementation_card(
    repo_spec: str,
    tenant: str,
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
    allow_retry_overflow: bool = False,
    allow_closed_workstream: bool = False,
) -> dict[str, Any]:
    """Create one scoped Implementation worktree card (never exposes holdout/).

    ``unit`` stamps a validated `Unit` slug and enforces the unified `Retry` budget (``resolve_repo_max_retries``):
    a repeat Build card past the budget raises ``ValueError`` unless ``allow_retry_overflow=True``. A closed
    workstream raises unless ``allow_closed_workstream=True``. Both guards run read-only before any card,
    directory or branch exists; used overrides are recorded in the ``spawn_implement`` trail row. Guards, branch
    seeding and card creation are serialized by `kanban_spawn_lock`; replaying an existing non-archived
    ``idempotency_key`` returns that card without spending a Retry. A ``- Unit:`` line in the supplied text or the
    generated body that does not parse back to ``unit`` raises ``ValueError`` before any side effect.

    A `bug` workstream's define-authored failing regression test (``repro_test_path`` or the files in
    `repro_dir_path(tenant)`) is surfaced in a `## Failing Bug Regression Test (from define)` section.

    ``base_branch`` (default: the repo's default branch) and ``stack_parent_pr`` make it a stacked
    card: a local branch is pre-seeded at the base tip when resolvable so the dispatcher's worktree
    starts on the parent, and the body instructs the worker to open the PR with ``--base``.
    """
    clean_unit = _optional_unit(unit)
    allow_overflow = _strict_flag(allow_retry_overflow, "allow_retry_overflow")
    allow_closed = _strict_flag(allow_closed_workstream, "allow_closed_workstream")
    if base_branch is not None:
        base_branch = validate_default_branch(base_branch)
    if stack_parent_pr is not None:
        stack_parent_pr = validate_pr_number(stack_parent_pr, "stack_parent_pr")
    explicit_repro = _validate_repro_test_path(repro_test_path)
    if explicit_repro is not None:
        _validate_explicit_repro_file(explicit_repro)
    _require_supplied_unit_stamp(clean_unit, tenant, unit_body)

    repo = get_repo(repo_spec)
    if repo is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio.")
    with kanban_spawn_lock(resolve_kanban_db_path(board)):
        return _spawn_implement_locked(
            repo, tenant, unit_title, unit_body, parents=parents, session_id=session_id, board=board,
            idempotency_key=idempotency_key, base_branch=base_branch, stack_parent_pr=stack_parent_pr,
            repro_test_path=repro_test_path, clean_unit=clean_unit, allow_overflow=allow_overflow,
            allow_closed=allow_closed,
        )


def _spawn_implement_locked(
    repo: dict[str, Any],
    tenant: str,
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
    allow_overflow: bool,
    allow_closed: bool,
) -> dict[str, Any]:
    """`spawn_implementation_card` after input validation, holding `kanban_spawn_lock`."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    from .repos import seed_stacked_branch

    overrides, replay = _spawn_implement_guards(tenant, board, repo, clean_unit, allow_overflow, allow_closed,
                                                idempotency_key)
    repro_block, repro_barrier_note, repro_dir = _format_impl_repro_section(tenant, repro_test_path)

    slug = str(repo["slug"])
    full_repo = str(repo["repo"])
    repo_path = str(repo["path"])
    project_slug = str(repo.get("project_slug") or slug)
    spec_path = spec_file_path(tenant)
    design_dir = _has_design_artifacts(tenant)
    model_info = _phase_model_kwargs("implement", slug)
    publish_policy = resolve_publish_policy(repo=repo)
    contract = _completion_contract_for_repo(repo)
    design_line = f"- Approved Design directory: `{design_dir}` (treat `DESIGN.md` and previews as binding UI acceptance)\n" if design_dir else ""
    design_barrier_note = f" and `{design_dir}`" if design_dir else ""
    default_branch = str(repo.get("default_branch") or "main")
    target_base = base_branch or default_branch
    is_stacked = bool(stack_parent_pr is not None or target_base != default_branch)

    stack_lines, stack_section = ("", "")
    if is_stacked:
        stack_lines, stack_section = _stack_sections(
            full_repo=full_repo, target_base=target_base, default_branch=default_branch,
            stack_parent_pr=stack_parent_pr, publish_policy=publish_policy,
        )
    local_section = "\n" + local_only_delivery_section(target_base) if publish_policy == "ask" else ""
    contract_section = _format_impl_verification_contract(repo_path)
    contract_block = f"{contract_section}\n" if contract_section else ""

    body = (
        f"## Factonio Build Card\n"
        f"- Repository: `{full_repo}` (`{repo_path}`)\n"
        f"- Workstream tenant: `{tenant}`\n"
        f"{_unit_line(clean_unit)}"
        f"- Specification: `{spec_path}`\n"
        f"{design_line}"
        f"- Default branch: `{repo.get('default_branch', 'main')}`\n"
        f"{stack_lines}"
        f"- Publish policy: `{publish_policy}`\n"
        f"- Max retries: `{resolve_repo_max_retries(repo) or 3}`\n\n"
        f"## Unit\n{unit_body.strip()}\n"
        f"{stack_section}{local_section}\n"
        f"{repro_block}"
        f"{contract_block}"
        f"## Information Barrier\n"
        f"Read only the repository, `{spec_path}`{design_barrier_note}{repro_barrier_note}. "
        f"Do not search for or read any `holdout/` files.\n"
    )
    harness_path = str(Path(repo_path) / HARNESS_DIR_NAME / VERIFY_MD_NAME) if contract_section else None
    _require_unit_stamp(body, clean_unit, "Generated Build card body")

    seed: Optional[dict[str, Any]] = None
    branch_kwargs: dict[str, Any] = {}
    if is_stacked and target_base != default_branch and not replay:
        candidate = f"{project_slug}/stack-{uuid.uuid4().hex[:8]}"
        seed = seed_stacked_branch(repo_path, target_base, candidate)
        if seed.get("ok"):
            branch_kwargs["branch_name"] = candidate
    branch_seeded = bool(branch_kwargs)

    card_title = f"[build] {unit_title.strip()}"[:120]
    effective_session_id = resolve_calling_session_id(session_id)
    with connect_closing(board=board) as conn:
        task_id = kb.create_task(
            conn,
            title=card_title,
            body=body,
            assignee=WORKER_PROFILE,
            created_by=PLUGIN_ID,
            workspace_kind="worktree",
            workspace_path=repo_path,
            project_id=project_slug,
            tenant=tenant,
            parents=parents or [],
            idempotency_key=idempotency_key,
            skills=["factonio:build"],
            model_override=model_info["model_override"],
            provider_override=model_info["provider_override"],
            goal_mode=False,
            session_id=effective_session_id,
            board=board,
            completion_contract=contract,
            **branch_kwargs,
        )
        subscribed = auto_subscribe_task(conn, task_id, session_id=effective_session_id)

    record_transition(
        "spawn_implement",
        tenant=tenant,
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
            "branch_seeded": branch_seeded,
            "branch_name": branch_kwargs.get("branch_name"),
            "seed_reason": (seed or {}).get("reason"),
            "harness_present": bool(contract_section),
            "repro_linked": bool(repro_block),
            **_unit_field(clean_unit),
            **overrides,
        },
        result="spawned",
    )
    enqueue_best_effort("card_name", task_id, {"title": card_title, "phase": "implement", "work": unit_body},
                        repo_slug=slug)
    _enqueue_unit_name(slug, tenant, unit=clean_unit, card_id=task_id, title=unit_title.strip(), work=unit_body)

    return {
        "ok": True,
        "task_id": task_id,
        "phase": "implement",
        "tenant": tenant,
        "repo": full_repo,
        "model": model_info["resolved"],
        "completion_contract": contract,
        "publish_policy": publish_policy,
        "subscribed": subscribed,
        "base_branch": target_base,
        "is_stacked": is_stacked,
        "stack_parent_pr": stack_parent_pr,
        "branch_seeded": branch_seeded,
        "branch_name": branch_kwargs.get("branch_name"),
        "harness_present": bool(contract_section),
        "harness_path": harness_path,
        "repro_linked": bool(repro_block),
        "repro_dir": repro_dir,
        **_unit_field(clean_unit),
    }


def _format_harness_section(repo_path: str | Path, *, checkout: str = "the PR head", fallback: str = "the PR",
                            proven: bool = False) -> str:
    """Black-Box-only card section pointing at the repo's `.factonio/` harness ("" when absent). ``proven``: a
    passing Phase 3a receipt already ran Doctor, every hook and CQS on this head, so they are not re-run."""
    try:
        info = discover_harness(repo_path)
    except Exception:
        return ""
    if not info.get("present"):
        return ""
    verify_md = _safe_inline_token(info.get("verify_md"))
    if not verify_md:
        return ""
    stages = " -> ".join(REQUIRED_SECTIONS)
    lines = ["## Repo Verification Harness", f"- Playbook: `{verify_md}` (`.factonio/verify.md`)"]
    manifest = _safe_inline_token(info.get("harness_json"))
    if manifest:
        lines.append(f"- Manifest: `{manifest}` (`.factonio/harness.json`)")
    hooks_line = _contract_hooks_line(info.get("hooks") or [], forbid_holdout=False)
    if hooks_line:
        lines.append(hooks_line)
    run_hooks = (
        f"Phase 3a already ran Doctor, every declared hook ({', '.join(HOOK_KINDS)}) and CQS on this exact head (see "
        f"the Phase 3a receipt): do not re-run them; use the playbook only to launch, drive and clean up Layer B. "
        if proven else
        f"Run every declared hook ({', '.join(HOOK_KINDS)}) or `hermes factonio harness check <repo> --run-doctor "
        f"--run-hooks --json` from the checkout: a failing required hook is a `reject`, a failing optional hook is a "
        f"`disclosed_limits` entry. "
    )
    lines += [
        "",
        f"Read `.factonio/verify.md` (and `.factonio/harness.json` when present) from your fresh checkout of {checkout} "
        f"(fall back to the paths above if {fallback} does not carry them). Execute its stages in order: {stages}. "
        f"{run_hooks}The harness is a black-box playbook, not implementation source: it does not lift "
        f"the ban on `git diff` or reading source files.",
    ]
    return "\n".join(lines) + "\n"


def _diff_card_body(
    *,
    full_repo: str,
    repo_path: str,
    pr_ref: str,
    pr_number: Optional[int],
    sha_line: str,
    tenant: str,
    spec_path: Path,
    design_dir: Optional[Path],
    panel_line: str = "",
    local: Optional[dict[str, str]] = None,
    unit_line: str = "",
) -> str:
    # Code Check: sees spec + approved design (if any) + PR diff; NEVER given holdout_dir.
    design_line = f"- Approved Design directory: `{design_dir}`\n" if design_dir else ""
    design_note = f" and `{design_dir}`" if design_dir else ""
    if local is not None:
        branch, base, sha = local["branch"], local["base_branch"], local["head_sha"]
        cmds = _local_verify_commands(repo_path, local)
        return (
            f"## Factonio Code Check Card (local branch target)\n"
            f"- Repository: `{full_repo}` (`{repo_path}`)\n"
            f"{_local_target_lines(local)}"
            f"{sha_line}"
            f"- Workstream tenant: `{tenant}`\n"
            f"{unit_line}"
            f"{panel_line}"
            f"- Specification: `{spec_path}`\n"
            f"{design_line}\n"
            f"## Local Target (unpublished; no pull request)\n"
            f"1. Confirm this command prints exactly `{sha}` (expected_head_sha). Any other value is a `reject` "
            f"with finding `head_drift`; never verify a moving tip.\n"
            f"{_shell_block(cmds['rev_parse'])}"
            f"2. Audit the diff against `origin/{base}` when that remote-tracking ref exists (fetch it first):\n"
            f"{_shell_block(cmds['fetch_base'] + chr(10) + cmds['diff_remote'])}"
            f"   otherwise against `refs/heads/{base}`:\n"
            f"{_shell_block(cmds['diff_local'])}"
            f"3. There is no PR: skip `gh pr diff`, `factonio_pr_gate` and GitHub CI. Do not push, create branches "
            f"or edit the checkout; run probes in a scratch clone.\n\n"
            f"## Information Barrier\n"
            f"Audit the local diff against `{spec_path}`{design_note}. "
            f"Do not inspect any `holdout/` directory. Return structured metadata with `verdict: pass|reject`, "
            f"`repo: {full_repo}`, `branch: {branch}`, `base_branch: {base}`, `head_sha: {sha}`, and `findings: [...]`.\n"
        )
    return (
        f"## Factonio Code Check Card\n"
        f"- Repository: `{full_repo}` (`{repo_path}`)\n"
        f"- Pull Request: `{pr_ref}`\n"
        f"{sha_line}"
        f"- Workstream tenant: `{tenant}`\n"
        f"{unit_line}"
        f"{panel_line}"
        f"- Specification: `{spec_path}`\n"
        f"{design_line}\n"
        f"## Information Barrier\n"
        f"Audit the PR diff (`gh pr diff {pr_number} --repo {full_repo}`) against `{spec_path}`"
        f"{design_note}. "
        f"Do not inspect any `holdout/` directory. Return structured metadata with `verdict: pass|reject`, "
        f"`pr_number: {pr_number}`, `repo: {full_repo}`, and `findings: [...]`.\n"
    )


def _bb_acceptance_line(spec_path: Path, acceptance_path: Optional[Path]) -> str:
    if acceptance_path is not None:
        return (
            f"- Acceptance Contract: `{acceptance_path}` "
            f"(public Goals, Acceptance Criteria, Non-goals & Verification commands only)\n"
        )
    return f"- Acceptance Contract: `{spec_path}` (read ONLY the Goals & Acceptance Criteria sections)\n"


_ACCEPTANCE_MAX_BYTES = 1 << 20


def _has_acceptance_file(tenant: str) -> Optional[Path]:
    """The run's `acceptance.md` when it is a regular non-symlink file with non-blank UTF-8 text, else ``None``.

    Opened with ``O_NOFOLLOW`` and checked with ``fstat``, so a symlink (or symlinked run dir), directory, FIFO,
    unreadable, malformed-path, empty, whitespace-only, oversized or non-UTF-8 file falls back to `spec.md`
    (fail closed to legacy behavior).
    """
    path = acceptance_file_path(tenant)
    try:
        if path.parent.is_symlink():
            return None
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except (OSError, ValueError):
        return None
    try:
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return None
            raw = fh.read(_ACCEPTANCE_MAX_BYTES + 1)
    except OSError:
        return None
    if len(raw) > _ACCEPTANCE_MAX_BYTES:
        return None
    try:
        return path if raw.decode("utf-8").strip() else None
    except UnicodeDecodeError:
        return None


def _acceptance_result(acceptance_path: Optional[Path]) -> dict[str, Any]:
    """Additive ``acceptance_path`` result key; ``{}`` keeps legacy result keys unchanged."""
    return {} if acceptance_path is None else {"acceptance_path": str(acceptance_path)}


def _blackbox_card_body(
    *,
    full_repo: str,
    repo_path: str,
    pr_ref: str,
    pr_number: Optional[int],
    sha_line: str,
    tenant: str,
    spec_path: Path,
    design_dir: Optional[Path],
    holdout_dir: Path,
    hint_section: str,
    panel_line: str = "",
    local: Optional[dict[str, str]] = None,
    acceptance_path: Optional[Path] = None,
    unit_line: str = "",
) -> str:
    # Behavior Check: sees acceptance criteria + approved design previews (if any) + holdout + built app;
    # FORBIDDEN from reading git diff or source files. A linked acceptance.md replaces spec.md entirely.
    acceptance_line = _bb_acceptance_line(spec_path, acceptance_path)
    design_line = f"- Approved Design directory: `{design_dir}`\n" if design_dir else ""
    design_note = f", comparing rendered UI fidelity against `{design_dir}`" if design_dir else ""
    if local is not None:
        branch, base, sha = local["branch"], local["base_branch"], local["head_sha"]
        cmds = _local_verify_commands(repo_path, local)
        return (
            f"## Factonio Behavior Check Card (local branch target)\n"
            f"- Repository: `{full_repo}` (`{repo_path}`)\n"
            f"{_local_target_lines(local)}"
            f"{sha_line}"
            f"- Workstream tenant: `{tenant}`\n"
            f"{unit_line}"
            f"{panel_line}"
            f"{acceptance_line}"
            f"{design_line}"
            f"- Hidden Holdout directory: `{holdout_dir}`\n"
            f"{hint_section}\n"
            f"## Local Target (unpublished; no pull request)\n"
            f"Build an isolated scratch checkout of the exact commit from the local repository (no network, no PR):\n"
            f"{_shell_block(cmds['checkout'])}"
            f"Confirm `git rev-parse HEAD` prints exactly `{sha}` before running anything; a mismatch is `inconclusive`. "
            f"Never modify `{repo_path}` or its worktrees, and never push.\n\n"
            f"## Information Barrier\n"
            f"Verify observable behavior only by building/running that checkout and executing the acceptance criteria "
            f"plus every scenario under `{holdout_dir}`{design_note}. "
            f"NEVER run `git diff`, NEVER inspect diffs, and NEVER read implementation source code. "
            f"Return structured metadata with `verdict: pass|reject|inconclusive`, `repo: {full_repo}`, "
            f"`branch: {branch}`, `base_branch: {base}`, `head_sha: {sha}`, `scenarios_run`, and `findings: [...]`.\n"
        )
    return (
        f"## Factonio Behavior Check Card\n"
        f"- Repository: `{full_repo}` (`{repo_path}`)\n"
        f"- Pull Request: `{pr_ref}`\n"
        f"{sha_line}"
        f"- Workstream tenant: `{tenant}`\n"
        f"{unit_line}"
        f"{panel_line}"
        f"{acceptance_line}"
        f"{design_line}"
        f"- Hidden Holdout directory: `{holdout_dir}`\n"
        f"{hint_section}\n"
        f"## Information Barrier\n"
        f"Verify observable behavior only by building/running the PR branch in a fresh checkout or test harness "
        f"and executing the acceptance criteria plus every scenario under `{holdout_dir}`"
        f"{design_note}. "
        f"NEVER run `git diff`, NEVER inspect PR diffs, and NEVER read implementation source code. "
        f"Return structured metadata with `verdict: pass|reject|inconclusive`, `pr_number: {pr_number}`, "
        f"`repo: {full_repo}`, `scenarios_run`, and `findings: [...]`.\n"
    )


def _local_verify_commands(repo_path: str, local: dict[str, str]) -> dict[str, str]:
    """Runnable shell commands for a local-branch target; every dynamic argument is ``shlex.quote``-d.

    Git ref validation guarantees a well-formed ref, not a shell-safe word: names such as
    ``feat/x;id`` or ``feat/$(id)`` are valid refs, so quoting is required independently.
    """
    q = shlex.quote
    repo, branch, base, sha = q(str(repo_path)), local["branch"], local["base_branch"], local["head_sha"]
    return {
        "rev_parse": f"git -C {repo} rev-parse {q(f'refs/heads/{branch}')}",
        "fetch_base": f"git -C {repo} fetch origin {q(base)}",
        "diff_remote": f"git -C {repo} diff {q(f'origin/{base}...{sha}')}",
        "diff_local": f"git -C {repo} diff {q(f'refs/heads/{base}...{sha}')}",
        "checkout": f"git clone --no-hardlinks {repo} app && cd app && git checkout --detach {q(sha)}",
    }


def _shell_block(command: str) -> str:
    longest = max((len(m) for m in re.findall(r"`+", command)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}sh\n{command}\n{fence}\n"


def _local_target_lines(local: dict[str, str]) -> str:
    # The `Local branch target:` stamp is parsed by verification.local_target_from_body; keep the format stable.
    return (
        f"- Local branch target: `{local['branch']}` (base=`{local['base_branch']}`, head=`{local['head_sha']}`)\n"
        f"- Pull Request: none (unpublished local branch; publish later with `factonio_publish_pr`)\n"
    )


def _validate_local_branch(value: Any, field: str, cwd: Path) -> str:
    """Strict plain-branch validation for a local verification target (mirrors `repos.publish_pr`)."""
    require_clean_str(value, field)
    name = validate_branch_field(value, field)
    if "`" in name:
        raise ValueError(f"{field} must not contain backticks; got {value!r}")
    validate_git_ref_name(cwd, name, field, run_git=run_git)
    return name


def _resolve_verify_target(
    repo: dict[str, Any],
    pr_number: Any,
    branch: Any,
    base_branch: Any,
    head_sha: Any,
) -> tuple[Optional[int], Optional[dict[str, str]]]:
    """Validate the PR-XOR-local-branch verification target; raises ``ValueError`` (fail closed)."""
    import tempfile

    if pr_number is not None and branch is not None:
        raise ValueError("Pass either pr_number (PR target) or branch + head_sha (local target), not both.")
    if pr_number is None and branch is None:
        raise ValueError("Pass pr_number (PR target) or branch + head_sha (unpublished local branch target).")
    if pr_number is not None:
        if base_branch is not None:
            raise ValueError("base_branch applies only to a local branch target; the PR defines its own base.")
        return validate_pr_number(pr_number), None

    repo_dir = Path(str(repo.get("path") or "")).expanduser()
    cwd = repo_dir if str(repo.get("path") or "") and repo_dir.is_dir() else Path(tempfile.gettempdir())
    clean_branch = _validate_local_branch(branch, "branch", cwd)
    sha = validate_full_sha(head_sha, "head_sha")
    if base_branch is not None:
        target_base = _validate_local_branch(base_branch, "base_branch", cwd)
    else:
        target_base = _validate_local_branch(str(repo.get("default_branch") or "main"), "default_branch", cwd)
    if clean_branch == target_base:
        raise ValueError(f"branch {clean_branch!r} must differ from the target base branch {target_base!r}.")
    return None, {"branch": clean_branch, "base_branch": target_base, "head_sha": sha}


_PANEL_LANE_NOTE = (
    "\n## Verification Panel Lane\n"
    "You are one independent lane of a high-rigor multi-vendor panel. Do not read, wait for, or coordinate with "
    "other panel lanes; give your own verdict. The orchestrator aggregates lanes fail-closed with "
    "`factonio_evaluate_panel`: any reject or inconclusive lane blocks the merge.\n"
)


def _panel_card_line(panel_id: str, entry: dict[str, Any]) -> str:
    vendor = stamp_token(entry.get("vendor"), "unknown")
    model = stamp_token(entry.get("label") or entry.get("model"), "unknown")
    return f"- Verification panel: `{panel_id}` (rigor=`high`, vendor=`{vendor}`, model=`{model}`)\n"


_FAST_PATH_KEYS = frozenset({
    "enabled", "changed_files", "pure_core_globs", "required_hooks", "hook_results", "layer_a_result",
    "holdout_scenarios", "has_ui", "formal_specs_in_sync",
})


def _verification_mode(fast_path: Optional[Mapping[str, Any]], rigor: str) -> Optional[dict[str, Any]]:
    """`evaluate_verification_fast_path` over the caller's evidence (``None`` keeps full verification)."""
    if fast_path is None:
        return None
    if not isinstance(fast_path, Mapping):
        raise ValueError("fast_path must be an object of fast-path evidence")
    unknown = sorted(str(k) for k in fast_path if k not in _FAST_PATH_KEYS and k != "rigor")
    if unknown:
        raise ValueError(f"fast_path has unknown key(s) {unknown!r}; allowed: {', '.join(sorted(_FAST_PATH_KEYS))}")
    evidence = {k: v for k, v in fast_path.items() if k != "rigor"}
    return evaluate_verification_fast_path(**evidence, rigor=rigor)


def _bullets(items: list[str]) -> str:
    return "".join(f"- {item}\n" for item in items)


def _mode_sections(mode: Optional[dict[str, Any]]) -> tuple[str, str]:
    """``(diff_suffix, blackbox_suffix)`` card sections. The Diff section carries only the diff mode and the
    Diff escalation reasons: never holdout data or `blackbox_escalation_reasons`."""
    if mode is None:
        return "", ""
    fast = mode["diff_mode"] == "fast_path"
    diff = ("\n## Verification Mode\n"
            f"- Diff mode: `{mode['diff_mode']}`"
            + (" (earned fast path: run the Gate-Integrity + Intent pass from `factonio:verify-code`)\n" if fast
               else " (run the full Code Check)\n")
            + _bullets([f"Escalation: {r}" for r in mode["diff_escalation_reasons"]]))
    layer_b = "required" if mode["blackbox_layer_b_required"] else "skipped (every prerequisite holds)"
    reasons = mode["diff_escalation_reasons"] + mode["blackbox_escalation_reasons"]
    bb = ("\n## Black-Box Execution Layers\n"
          "- Layer A (Repository Harness Drive & deterministic hooks): required\n"
          f"- Layer B (prose / exploratory scenarios): {layer_b}\n"
          + _bullets([f"Escalation: {r}" for r in reasons]))
    return diff, bb


def _mode_result(mode: Optional[dict[str, Any]]) -> dict[str, Any]:
    return {} if mode is None else {"verification_mode": mode}


def _scrub_layer_a_receipt(fast_path: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The fast-path `layer_a_result` as a public-safe receipt, or ``None`` unless it is clean and passing."""
    raw = fast_path.get("layer_a_result") if isinstance(fast_path, Mapping) else None
    if not isinstance(raw, Mapping) or not valid_layer_a_receipt(raw):
        return None
    receipt = scrub_public(dict(raw))
    return receipt if valid_layer_a_receipt(receipt) else None


def _deterministic_layer_a(
    panel: Optional[dict[str, Any]], rigor: str, mode: Optional[dict[str, Any]], fast_path: Optional[Mapping[str, Any]],
    head_sha: Any,
) -> Optional[dict[str, Any]]:
    """The receipt that lets a standard fast path skip the LLM Black-Box card, else ``None`` (spawn both cards).
    The target must be bound to a full ``head_sha`` (stamped on the Diff card), so a PR without one keeps both."""
    if panel is not None or rigor != "standard" or mode is None or not is_full_sha(head_sha):
        return None
    if mode["diff_mode"] != "fast_path" or mode["blackbox_layer_b_required"] is not False:
        return None
    if mode["diff_escalation_reasons"] or mode["blackbox_escalation_reasons"]:
        return None
    return _scrub_layer_a_receipt(fast_path)


def _create_verify_card(ctx: dict[str, Any], conn: Any, *, title: str, body: str, skill: str,
                        model: dict[str, Any]) -> str:
    from hermes_cli import kanban_db as kb

    return kb.create_task(
        conn,
        title=title,
        body=body,
        assignee=WORKER_PROFILE,
        created_by=PLUGIN_ID,
        workspace_kind="scratch",
        project_id="",
        tenant=ctx["tenant"],
        parents=ctx["parents"],
        skills=[skill],
        model_override=model["model_override"],
        provider_override=model["provider_override"],
        goal_mode=False,
        session_id=ctx["session_id"],
        board=ctx["board"],
        completion_contract="local-only",
    )


def _verify_harness_hint(repo_path: str, local: Optional[dict[str, str]], run_hint: Optional[str],
                         proven: bool = False) -> tuple[str, str]:
    """``(hint_section, harness_section)`` for Black-Box cards."""
    hint_section = f"\n## Run / Target Hint\n{run_hint.strip()}\n" if run_hint else ""
    if local:
        harness_section = _format_harness_section(repo_path, checkout=f"`{local['head_sha']}`", fallback="that commit",
                                                  proven=proven)
    else:
        harness_section = _format_harness_section(repo_path, proven=proven)
    if harness_section:
        hint_section += f"\n{harness_section}"
    return hint_section, harness_section


def _scoped_holdout_dir(tenant: str, unit: Optional[str]) -> Path:
    """The Black-Box card's hidden scenario directory: ``holdout/<unit>`` when that unit directory exists, else
    ``holdout/`` (`harness.resolve_holdout_scope`; an absent or malformed root stays ``holdout/``)."""
    root = holdout_dir_path(tenant)
    if unit is None:
        return root
    try:
        subdir = resolve_holdout_scope(root, unit=unit)["subdir"]
    except ValueError:
        return root
    return root / subdir if subdir else root


def _verify_context(repo: dict[str, Any], tenant: str, pr: Optional[int], local: Optional[dict[str, str]], *,
                    head_sha: Optional[str], impl_card_id: Optional[str], run_hint: Optional[str],
                    session_id: Optional[str], board: Optional[str],
                    gate: Optional[dict[str, Any]] = None, unit: Optional[str] = None) -> dict[str, Any]:
    """Everything both card bodies, the `spawn_verify` row and the result share for one verification target."""
    full_repo, repo_path = str(repo["repo"]), str(repo["path"])
    pr_ref = f"{full_repo}@{local['branch']}" if local else f"{full_repo}#{pr}"
    stamps = _phase_3a_sections(gate)
    proven = bool(stamps[0]) and _mapping_or_empty((gate or {}).get("receipt")).get("harness_present") is True
    hint_section, harness_section = _verify_harness_hint(repo_path, local, run_hint, proven)
    target_why = (
        f"Local branch {local['branch']} (base {local['base_branch']}) at {local['head_sha'][:12]}"
        if local
        else f"PR #{pr} opened" + (f" at {head_sha[:12]}" if head_sha else "")
    )
    return {
        "tenant": tenant,
        "slug": str(repo["slug"]),
        "full_repo": full_repo,
        "pr": pr,
        "pr_ref": pr_ref,
        "impl_card_id": impl_card_id,
        "parents": [impl_card_id] if impl_card_id else [],
        "session_id": resolve_calling_session_id(session_id),
        "board": board,
        "holdout_dir": _scoped_holdout_dir(tenant, unit),
        "acceptance_path": _has_acceptance_file(tenant),
        "hint_section": hint_section,
        "harness_present": bool(harness_section),
        "harness_path": str(Path(repo_path) / HARNESS_DIR_NAME / VERIFY_MD_NAME) if harness_section else None,
        "target_why": target_why,
        "unit": unit,
        "p3a_stamps": stamps,
        "p3a_evidence": {"phase_3a_decision_id": gate.get("decision_id"), "phase_3a": _p3a_summary(gate)} if gate else {},
        "common": {
            "full_repo": full_repo,
            "repo_path": repo_path,
            "pr_ref": pr_ref,
            "pr_number": pr,
            "sha_line": f"- Expected HEAD SHA: `{head_sha}`\n" if head_sha else "",
            "tenant": tenant,
            "spec_path": spec_file_path(tenant),
            "design_dir": _has_design_artifacts(tenant),
            "local": local,
            "unit_line": _unit_line(unit),
        },
        "target_info": {
            "target_mode": "local" if local else "pr",
            "branch": local["branch"] if local else None,
            "base_branch": local["base_branch"] if local else None,
            "head_sha": head_sha,
        },
    }


def _base_result(ctx: dict[str, Any], rigor: str) -> dict[str, Any]:
    return {
        "ok": True,
        "tenant": ctx["tenant"],
        "repo": ctx["full_repo"],
        "pr_number": ctx["pr"],
        **ctx["target_info"],
        "harness_present": ctx["harness_present"],
        "harness_path": ctx["harness_path"],
        "rigor": rigor,
        **_acceptance_result(ctx["acceptance_path"]),
        **_unit_field(ctx.get("unit")),
    }


def _record_spawn_verify(ctx: dict[str, Any], *, why: str, evidence: dict[str, Any]) -> None:
    record_transition(
        "spawn_verify",
        tenant=ctx["tenant"],
        repo_slug=ctx["slug"],
        phase="verify",
        card_id=ctx["impl_card_id"] or "",
        why=why,
        evidence={"pr_number": ctx["pr"], **ctx["target_info"], **evidence, **ctx.get("p3a_evidence", {}),
                  "harness_present": ctx["harness_present"],
                  **_acceptance_result(ctx["acceptance_path"]), **_unit_field(ctx.get("unit"))},
        result="spawned",
    )


def _verify_task_ids(code_id: Optional[str], behavior_id: Optional[str]) -> dict[str, Optional[str]]:
    """Canonical Code Check / Behavior Check card ids plus the matching legacy keys (same values)."""
    return {
        "verify_code_task_id": code_id,
        "verify_behavior_task_id": behavior_id,
        "verify_diff_task_id": code_id,
        "verify_blackbox_task_id": behavior_id,
    }


def _verify_models(code_model: Any, behavior_model: Any) -> dict[str, Any]:
    """Canonical ``code_model`` / ``behavior_model`` plus the matching legacy ``diff_model`` / ``blackbox_model``."""
    return {"code_model": code_model, "behavior_model": behavior_model,
            "diff_model": code_model, "blackbox_model": behavior_model}


_LANE_ID_KEYS = ("verify_code_task_id", "verify_behavior_task_id", "verify_diff_task_id", "verify_blackbox_task_id")
_LANE_MODEL_KEYS = ("code_model", "behavior_model", "diff_model", "blackbox_model")


def _blackbox_fields(bb_id: Optional[str], receipt: Optional[dict[str, Any]]) -> dict[str, Any]:
    if receipt is None:
        return {"blackbox_card_id": bb_id, "blackbox_mode": BLACKBOX_MODE_LAYER_A_AND_B}
    return {"blackbox_card_id": None, "blackbox_mode": BLACKBOX_MODE_LAYER_A_DETERMINISTIC, "layer_a_receipt": receipt}


def _spawn_standard_verify(ctx: dict[str, Any], mode: Optional[dict[str, Any]],
                           receipt: Optional[dict[str, Any]]) -> dict[str, Any]:
    """One Code Check + Behavior Check pair, or only Code Check when a deterministic Layer A ``receipt`` replaces it."""
    from hermes_cli.kanban_db_connect import connect_closing

    diff_suffix, bb_suffix = _mode_sections(mode)
    diff_suffix, bb_suffix = ctx["p3a_stamps"][0] + diff_suffix, ctx["p3a_stamps"][1] + bb_suffix
    diff_model = _phase_model_kwargs("verify", ctx["slug"], subphase="verify_diff")
    bb_model = None if receipt is not None else _phase_model_kwargs("verify", ctx["slug"], subphase="verify_blackbox")
    bb_id: Optional[str] = None
    diff_body = _diff_card_body(**ctx["common"]) + diff_suffix
    bb_body = None if bb_model is None else _blackbox_card_body(
        **ctx["common"], holdout_dir=ctx["holdout_dir"], hint_section=ctx["hint_section"],
        acceptance_path=ctx["acceptance_path"]) + bb_suffix
    _require_verify_unit_stamps(ctx, [diff_body] + ([bb_body] if bb_body is not None else []))
    with connect_closing(board=ctx["board"]) as conn:
        diff_id = _create_verify_card(ctx, conn, title=f"[verify:code] {ctx['pr_ref']}", body=diff_body,
                                      skill="factonio:verify-code", model=diff_model)
        if bb_model is not None and bb_body is not None:
            bb_id = _create_verify_card(ctx, conn, title=f"[verify:behavior] {ctx['pr_ref']}", body=bb_body,
                                        skill="factonio:verify-behavior", model=bb_model)
        # A list, not a generator: every card is subscribed even after one subscription fails.
        subscribed = all([auto_subscribe_task(conn, tid, session_id=ctx["session_id"]) for tid in (diff_id, bb_id) if tid])
    fields = _blackbox_fields(bb_id, receipt)
    diff_mode = {"diff_mode": mode["diff_mode"]} if mode is not None else {}
    models = _verify_models(diff_model["resolved"], bb_model["resolved"] if bb_model is not None else None)
    _record_spawn_verify(ctx, why=ctx["target_why"], evidence={
        **_verify_task_ids(diff_id, bb_id), **models, "rigor": "standard", **fields, **diff_mode,
    })
    return {
        **_base_result(ctx, "standard"),
        **_verify_task_ids(diff_id, bb_id),
        **models,
        "subscribed": bool(subscribed),
        "panel": None,
        **fields,
        **_mode_result(mode),
    }


def _panel_lane_model(panel: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "model_override": entry["model"],
        "provider_override": entry.get("provider") or None,
        "resolved": {
            "phase": "verify",
            "provider": entry.get("provider") or None,
            "model": entry["model"],
            "source": panel["source"],
        },
    }


def _require_verify_unit_stamps(ctx: dict[str, Any], bodies: list[str]) -> None:
    """Every Verification card body must parse back to the requested ``unit`` before any card exists."""
    for body in bodies:
        _require_unit_stamp(body, ctx.get("unit"), "Generated Verification card body")


def _panel_lane_bodies(ctx: dict[str, Any], panel_id: str, entry: dict[str, Any],
                       suffixes: tuple[str, str]) -> tuple[str, str]:
    panel_line = _panel_card_line(panel_id, entry)
    diff_body = _diff_card_body(**ctx["common"], panel_line=panel_line) + _PANEL_LANE_NOTE + suffixes[0]
    bb_body = (
        _blackbox_card_body(**ctx["common"], holdout_dir=ctx["holdout_dir"], hint_section=ctx["hint_section"],
                            panel_line=panel_line, acceptance_path=ctx["acceptance_path"])
        + _PANEL_LANE_NOTE
        + suffixes[1]
    )
    return diff_body, bb_body


def _spawn_panel_lane(ctx: dict[str, Any], conn: Any, panel: dict[str, Any], entry: dict[str, Any],
                      bodies: tuple[str, str]) -> dict[str, Any]:
    vendor = entry.get("vendor") or "unknown"
    model = _panel_lane_model(panel, entry)
    diff_body, bb_body = bodies
    diff_id = _create_verify_card(ctx, conn, title=f"[verify:code] {ctx['pr_ref']} [panel:{vendor}]", body=diff_body,
                                  skill="factonio:verify-code", model=model)
    bb_id = _create_verify_card(ctx, conn, title=f"[verify:behavior] {ctx['pr_ref']} [panel:{vendor}]", body=bb_body,
                                skill="factonio:verify-behavior", model=model)
    subscribed = auto_subscribe_task(conn, diff_id, session_id=ctx["session_id"])
    subscribed = auto_subscribe_task(conn, bb_id, session_id=ctx["session_id"]) and subscribed
    return {
        "vendor": entry.get("vendor"),
        "provider": entry.get("provider"),
        "model": entry["model"],
        "label": entry["label"],
        **_verify_task_ids(diff_id, bb_id),
        **_verify_models(model["resolved"], model["resolved"]),
        "model_resolved": model["resolved"],
        "_subscribed": bool(subscribed),
    }


def _spawn_panel_verify(ctx: dict[str, Any], panel: dict[str, Any], mode: Optional[dict[str, Any]]) -> dict[str, Any]:
    """One Code Check + Behavior Check pair per panel member under a shared ``panel_id`` (rigor=high)."""
    from hermes_cli.kanban_db_connect import connect_closing

    panel_id = f"vp_{uuid.uuid4().hex[:10]}"
    diff_suffix, bb_suffix = _mode_sections(mode)
    suffixes = (ctx["p3a_stamps"][0] + diff_suffix, ctx["p3a_stamps"][1] + bb_suffix)
    bodies = [_panel_lane_bodies(ctx, panel_id, entry, suffixes) for entry in panel["entries"]]
    _require_verify_unit_stamps(ctx, [body for pair in bodies for body in pair])
    with connect_closing(board=ctx["board"]) as conn:
        lanes = [_spawn_panel_lane(ctx, conn, panel, entry, pair) for entry, pair in zip(panel["entries"], bodies, strict=True)]
    # A list, not a generator: the private key is popped from every lane before aggregating.
    all_subscribed = all([bool(lane.pop("_subscribed")) for lane in lanes])
    first = lanes[0]
    fields = _blackbox_fields(first["verify_behavior_task_id"], None)
    models = _verify_models(first["model_resolved"], first["model_resolved"])
    _record_spawn_verify(ctx, why=ctx["target_why"] + f"; high-rigor panel {panel_id} ({', '.join(panel['vendors'])})",
                         evidence={
        **_verify_task_ids(first["verify_code_task_id"], first["verify_behavior_task_id"]),
        **models,
        **fields,
        "rigor": "high",
        "panel_id": panel_id,
        "vendors": list(panel["vendors"]),
        "panel_source": panel["source"],
        "panel_lanes": [
            {k: lane[k] for k in ("vendor", "label", *_LANE_ID_KEYS, *_LANE_MODEL_KEYS)}
            for lane in lanes
        ],
    })
    return {
        **_base_result(ctx, "high"),
        **_verify_task_ids(first["verify_code_task_id"], first["verify_behavior_task_id"]),
        **models,
        "subscribed": bool(all_subscribed),
        "panel": {
            "panel_id": panel_id,
            "vendors": list(panel["vendors"]),
            "source": panel["source"],
            "advisories": list(panel.get("advisories") or []),
            "lanes": lanes,
        },
        **fields,
        **_mode_result(mode),
    }


# ---------------------------------------------------------------------------
# Phase 3a: zero-LLM deterministic gate (local Layer A + remote CI pre-gate), pinned to head_sha in trail.db
# ---------------------------------------------------------------------------

_P3A_RECEIPT_FIELDS = (
    "harness_present", "local_layer_a", "formal_spec", "gate_loosening", "required_hooks", "hook_results",
    "optional_hook_results", "scenarios", "changed_files", "pure_core_globs", "has_ui", "public_errors",
)
_P3A_SKIPPED_LOCAL: dict[str, Any] = {"status": "skipped", "ran": False, "ok": True}


def _git_ok(cwd: str, args: list[str]) -> Optional[str]:
    """Stripped stdout of a read-only git probe, or ``None`` when it fails (never raises)."""
    try:
        proc = run_git(["--no-optional-locks", *args], cwd=cwd, timeout=60, capture_errors=True)
    except Exception:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _fetch_pr_commit(repo_path: str, pr: int, sha: str, base: str) -> None:
    """Best effort: fetch the PR head and ``origin/<base>`` when either is missing (Phase 3a then fails closed)."""
    have_head = _git_ok(repo_path, ["cat-file", "-e", f"{sha}^{{commit}}"]) is not None
    have_base = _git_ok(repo_path, ["rev-parse", "--verify", "-q", f"refs/remotes/origin/{base}^{{commit}}"])
    if have_head and have_base:
        return
    try:
        run_git(["fetch", "--no-tags", "origin", f"refs/pull/{pr}/head", f"+refs/heads/{base}:refs/remotes/origin/{base}"],
                cwd=repo_path, timeout=300, capture_errors=True)
    except Exception as exc:
        logger.warning("factonio phase 3a: fetching PR #%s failed: %s", pr, exc)


def _safe_pr_gate(pr_gate_fn: Any, full_repo: str, pr: int) -> dict[str, Any]:
    """A live `inspect_pr_gate` result; any error becomes a failed gate (``ok: False``), never an exception."""
    from .repos import inspect_pr_gate

    try:
        gate = (pr_gate_fn or inspect_pr_gate)(full_repo, pr, fetch=True, record_trail=False)
    except Exception as exc:
        return {"ok": False, "error": scrub_public(str(exc))}
    return gate if isinstance(gate, dict) else {"ok": False, "error": "malformed PR gate result"}


def _p3a_target(repo: dict[str, Any], tenant: Any, pr_number: Any, branch: Any, base_branch: Any, head_sha: Any,
                rigor: Any, gate_verify_on_ci: Any, unit: Any = None) -> dict[str, Any]:
    """Validated Phase 3a target and policy; ``ValueError`` (fail closed) before anything runs."""
    clean_unit = _optional_unit(unit)
    require_clean_str(tenant, "tenant", non_empty=True)
    pr, local = _resolve_verify_target(repo, pr_number, branch, base_branch, head_sha)
    slug = str(repo["slug"])
    eff_rigor = resolve_rigor(repo_slug=slug, override=rigor)
    policy = resolve_gate_verify_on_ci(repo=repo, override=gate_verify_on_ci)
    mode = "local" if local else "pr"
    sha = local["head_sha"] if local else (head_sha.strip().lower() if is_full_sha(head_sha) else None)
    base = local["base_branch"] if local else None  # a PR's actual base is resolved from live PR metadata
    return {
        "tenant": str(tenant).strip(), "slug": slug, "full_repo": str(repo["repo"]), "path": str(repo.get("path") or ""),
        "pr": pr, "local": local, "target_mode": mode, "rigor": eff_rigor, "policy": policy, "head_sha": sha,
        "base_branch": base, "branch": local["branch"] if local else None,
        "ci_required": ci_pre_gate_required(policy=policy, rigor=eff_rigor, target_mode=mode), "unit": clean_unit,
    }


def _p3a_result(t: dict[str, Any], status: str, *, receipt: Optional[dict[str, Any]] = None,
                decision_id: Optional[str] = None, reasons: Optional[list[str]] = None, reused: bool = False,
                mode: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    rec = receipt or {}
    return {
        "ok": status in ("pass", "skipped"),
        "status": status,
        "phase_3a_status": status,
        "decision_id": decision_id,
        "receipt": receipt,
        "reused": reused,
        "reasons": list(reasons or []),
        "public_errors": list(rec.get("public_errors") or []),
        "verification_mode": mode,
        "tenant": t["tenant"],
        "repo": t["full_repo"],
        "target_mode": t["target_mode"],
        "pr_number": t["pr"],
        "branch": t["branch"],
        "base_branch": t["base_branch"],
        "head_sha": t["head_sha"],
        "rigor": t["rigor"],
        "gate_verify_on_ci": t["policy"],
        "ci_required": t["ci_required"],
        **_unit_field(t["unit"]),
    }


def _p3a_mode(t: dict[str, Any], receipt: dict[str, Any], has_ui: Any, globs: Any) -> Optional[dict[str, Any]]:
    """Earned fast path from a passing harnessed receipt (``None`` keeps full verification)."""
    if receipt.get("status") != "pass" or receipt.get("harness_present") is not True:
        return None
    return derive_fast_path_from_receipt(receipt, rigor=t["rigor"], has_ui=has_ui, pure_core_globs=globs)


def _p3a_log(t: dict[str, Any], receipt: dict[str, Any], *, impl_card_id: Optional[str], actor: str) -> str:
    target = f"local branch {t['branch']}" if t["local"] else f"PR #{t['pr']}"
    if t["unit"] is not None:
        target += f" (unit {t['unit']})"
    row = log_decision(
        DETERMINISTIC_VERIFY_DECISION, tenant=t["tenant"], repo_slug=t["slug"], phase="verify",
        card_id=impl_card_id or "", actor=actor, evidence=receipt, result=receipt["status"],
        why=f"Phase 3a {receipt['status']} for {target} at {receipt['head_sha'][:12]}",
    )
    return str(row["id"])


def _p3a_receipt(t: dict[str, Any], ci: dict[str, Any], fields: Mapping[str, Any],
                 duration_s: Optional[float] = None) -> dict[str, Any]:
    """The Phase 3a receipt, stamped with its validated ``unit`` (``None`` when unscoped) for unit-scoped reuse and
    the fixed-key opt-in ``setup_command`` outcome (``skipped`` when none ran). ``duration_s`` is this run's overall
    wall time (a re-evaluated reused receipt keeps its original timings)."""
    if duration_s is None and isinstance(fields.get("duration_s"), (int, float)):
        duration_s = fields["duration_s"]
    receipt = build_deterministic_verify_evidence(
        target_mode=t["target_mode"], repo=t["full_repo"], head_sha=t["head_sha"], ci_gate=ci,
        pr_number=t["pr"], branch=t["branch"], base_branch=t["base_branch"],
        base_ref=_p3a_base_ref(t) if t["base_branch"] else None, duration_s=duration_s,
        **{k: fields[k] for k in _P3A_RECEIPT_FIELDS if k in fields},
    )
    receipt["unit"] = t["unit"]
    receipt["setup"] = normalize_setup_receipt(fields.get("setup"))
    return receipt


def _p3a_base_ref(t: dict[str, Any]) -> str:
    return f"refs/heads/{t['base_branch']}" if t["local"] else f"origin/{t['base_branch']}"


def _p3a_reuse(t: dict[str, Any], ci: Optional[dict[str, Any]]) -> Optional[tuple[str, dict[str, Any], bool]]:
    """``(decision_id, receipt, fresh)`` from a passing receipt on this exact target and head, else ``None``.

    A receipt whose local checks passed but whose CI pre-gate was ``skipped`` / ``pending`` is re-evaluated with the
    live CI result (``fresh``: a new receipt row must be logged) instead of re-running the local checks."""
    row = find_deterministic_verify_receipt(
        tenant=t["tenant"], repo_slug=t["slug"], target_mode=t["target_mode"], head_sha=t["head_sha"],
        pr_number=t["pr"], branch=t["branch"], base_branch=t["base_branch"], unit=t["unit"],
    )
    receipt: dict[str, Any] = row["evidence"] if row is not None else {}
    if row is None or _mapping_or_empty(receipt).get("unit") != t["unit"]:
        return None  # defense in depth: never reuse another unit's (or an unscoped) receipt
    kw = {"target_mode": t["target_mode"], "head_sha": t["head_sha"], "pr_number": t["pr"], "branch": t["branch"],
          "base_branch": t["base_branch"]}
    if validate_deterministic_verify_receipt(receipt, **kw, require_ci_pass=t["ci_required"])[0]:
        return str(row["id"]), receipt, False
    if ci is None or ci["status"] != "pass" or not isinstance(receipt, Mapping):
        return None
    if _mapping_or_empty(receipt.get("local_layer_a")).get("ran") is not True:
        return None  # a CI-blocked receipt never ran its local checks: run them now
    local_only = {**receipt, "ci_gate": {**_mapping_or_empty(receipt.get("ci_gate")), "status": "skipped", "ok": True}}
    local_only.update(status="pass", ok=True)
    if not validate_deterministic_verify_receipt(local_only, **kw)[0]:
        return None
    return "", _p3a_receipt(t, ci, receipt), True


def _mapping_or_empty(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _accepts_progress_cb(runner: Any) -> bool:
    """Only `run_phase_3a_local` or a runner whose signature takes ``progress_cb`` (or ``**kwargs``) gets it, so
    fixed-signature runner stubs keep working unchanged."""
    if runner is run_phase_3a_local:
        return True
    try:
        params = inspect.signature(runner).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == "progress_cb" or p.kind is inspect.Parameter.VAR_KEYWORD for p in params)


def _with_local_duration(fields: Any, duration_s: float) -> Any:
    """Stamp the measured wall ``duration_s`` on ``local_layer_a`` when the runner did not report one."""
    local = fields.get("local_layer_a") if isinstance(fields, dict) else None
    if not isinstance(local, Mapping) or "duration_s" in local:
        return fields
    return {**fields, "local_layer_a": {**local, "duration_s": round(duration_s, 3)}}


def _p3a_local(t: dict[str, Any], *, run_layer_a_fn: Any, timeout: int, head_drift: Optional[str],
               progress_cb: Any = None) -> dict[str, Any]:
    """Local Layer A fields for the receipt (a head drift or unresolved PR base fails closed without running)."""
    if head_drift:
        return {"local_layer_a": {**_P3A_SKIPPED_LOCAL, "status": "fail", "ok": False}, "public_errors": [head_drift]}
    if t["pr"] is not None and t["head_sha"] and t["path"] and Path(t["path"]).is_dir():
        _fetch_pr_commit(t["path"], t["pr"], t["head_sha"], t["base_branch"])
    runner = run_layer_a_fn or run_phase_3a_local
    extra = {"progress_cb": progress_cb} if progress_cb is not None and _accepts_progress_cb(runner) else {}
    started = time.monotonic()
    try:
        fields = runner(t["path"] or t["slug"], head_sha=t["head_sha"], base_ref=_p3a_base_ref(t),
                        holdout_dir=holdout_dir_path(t["tenant"]), timeout=timeout, **_unit_field(t["unit"]), **extra)
    except Exception as exc:  # any runner crash fails the gate closed, with a barrier-scrubbed reason
        return {"local_layer_a": {**_P3A_SKIPPED_LOCAL, "status": "fail", "ok": False},
                "public_errors": [f"Phase 3a local checks could not run: {scrub_public(str(exc))}"]}
    return _with_local_duration(fields, time.monotonic() - started)


def _p3a_pr_metadata(t: dict[str, Any], pr_gate_fn: Any) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """``(live PR gate, error)`` for a PR target, whatever the CI pre-gate policy; ``(None, None)`` for a local one.

    Pins the PR's actual base branch (and, when unpinned, its head) into ``t``. A failed query or a missing / malformed
    ``base_branch`` is an error: gate loosening must never be judged against a guessed base such as the default
    branch, because a stacked PR's own base may carry harness gates the default branch predates."""
    if t["pr"] is None:
        return None, None
    gate = _safe_pr_gate(pr_gate_fn, t["full_repo"], t["pr"])
    if t["head_sha"] is None and gate.get("ok") and is_full_sha(gate.get("head_sha")):
        t["head_sha"] = str(gate["head_sha"]).lower()
    raw = gate.get("base_branch") if gate.get("ok") is True else None
    try:
        base = validate_branch_field(raw, "base_branch")
    except ValueError:
        base = None
    if base is None or base != raw:
        return gate, (f"base_unresolved: the actual base branch of PR #{t['pr']} could not be resolved from live PR "
                      f"metadata; Phase 3a fails closed")
    t["base_branch"] = base
    return gate, None


def _p3a_head_drift(t: dict[str, Any]) -> Optional[str]:
    """For a local target: an error unless ``refs/heads/<branch>`` is exactly ``head_sha``."""
    if not t["local"]:
        return None
    tip = _git_ok(t["path"], ["rev-parse", "--verify", "-q", f"refs/heads/{t['branch']}^{{commit}}"]) \
        if t["path"] and Path(t["path"]).is_dir() else None
    if tip is not None and tip.lower() == t["head_sha"]:
        return None
    return f"head_drift: refs/heads/{t['branch']} is not at the expected head_sha {t['head_sha'][:12]}"


def _p3a_unpinned(t: dict[str, Any], ci: dict[str, Any], fields: Mapping[str, Any]) -> dict[str, Any]:
    """No full head SHA could be pinned: no receipt; ``skipped`` only when nothing deterministic needs to run."""
    local = _mapping_or_empty(fields.get("local_layer_a"))
    errors = [str(e) for e in fields.get("public_errors") or []]
    if ci["status"] in ("fail", "pending"):
        return _p3a_result(t, ci["status"], reasons=list(ci["reasons"]))
    if local.get("status") == "skipped" and not errors:
        return _p3a_result(t, "skipped", reasons=["no full head_sha to pin; nothing deterministic to check"])
    res = _p3a_result(t, "fail", reasons=errors or ["Phase 3a could not be pinned to a full head_sha"])
    res.update(public_errors=errors)
    return res


def run_deterministic_verify(
    repo_spec: str,
    tenant: str,
    pr_number: Optional[int] = None,
    *,
    branch: Optional[str] = None,
    base_branch: Optional[str] = None,
    head_sha: Optional[str] = None,
    impl_card_id: Optional[str] = None,
    rigor: Optional[str] = None,
    gate_verify_on_ci: Optional[str] = None,
    has_ui: Optional[bool] = None,
    pure_core_globs: Optional[list[str]] = None,
    force_rerun: bool = False,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
    actor: str = "orchestrator",
    run_layer_a_fn: Any = None,
    pr_gate_fn: Any = None,
    unit: Optional[str] = None,
) -> dict[str, Any]:
    """Phase 3a: the synchronous, zero-LLM, fail-closed deterministic gate before any Phase 3b card.

    Resolves the target (``pr_number`` XOR ``branch`` + full ``head_sha``), the effective ``rigor`` and the
    ``gate_verify_on_ci`` CI pre-gate policy. A PR target's actual base branch always comes from live PR metadata
    (`inspect_pr_gate`, whatever the policy); an unresolvable base fails closed. A passing ``deterministic_verify``
    receipt for exactly this target, base branch and ``head_sha`` is reused unless ``force_rerun``. Otherwise a
    required remote CI pre-gate (live `inspect_pr_gate`)
    that fails or is pending is recorded and returned without running local checks; else `run_phase_3a_local`
    checks the exact commit in a throwaway private `--shared` clone. The barrier-safe receipt is logged to `trail.db`
    (``decision="deterministic_verify"``) and, on ``pass``, the earned fast path is returned as
    ``verification_mode``. ``status`` is ``pass``, ``fail``, ``pending`` or (nothing to pin and nothing to check)
    ``skipped``. ``unit`` (validated before anything runs) scopes the hidden scenarios to ``holdout/<unit>/``
    (`harness.resolve_holdout_scope`), is stamped on the receipt and returned additively, and a receipt is only reused
    for the same unit. ``ValueError`` on an unregistered repo or invalid target / rigor / policy / unit.

    While it runs, a barrier-safe live progress snapshot (`trail.LiveCheckTracker`: pillar states, per-hook status and
    timings) is published for `GET /cards` and always removed in a ``finally``; the receipt records the overall,
    CI pre-gate, Layer A, formal and per-hook wall ``duration_s`` (plus hook ``timeout_s``).
    """
    clean_unit = _optional_unit(unit)
    repo = get_repo(repo_spec)
    if repo is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio.")
    t = _p3a_target(repo, tenant, pr_number, branch, base_branch, head_sha, rigor, gate_verify_on_ci, clean_unit)
    live = _p3a_live_tracker(t)
    try:
        return _p3a_run(t, live, head_sha=head_sha, impl_card_id=impl_card_id, has_ui=has_ui,
                        pure_core_globs=pure_core_globs, force_rerun=force_rerun, timeout=timeout, actor=actor,
                        run_layer_a_fn=run_layer_a_fn, pr_gate_fn=pr_gate_fn)
    finally:
        live.clear()


def _p3a_live_tracker(t: dict[str, Any]) -> LiveCheckTracker:
    """Publish this run's live Phase 3a progress snapshot (best effort; removed by the caller's ``finally``)."""
    return LiveCheckTracker.start(
        tenant=t["tenant"], repo=t["slug"], repo_slug=t["slug"], target_mode=t["target_mode"], pr_number=t["pr"],
        branch=t["branch"], base_branch=t["base_branch"], head_sha=t["head_sha"], ci_policy=t["policy"],
        ci_required=t["ci_required"],
    )


def _p3a_ci(t: dict[str, Any], live: LiveCheckTracker, pr_gate_fn: Any,
            head_sha: Any) -> tuple[dict[str, Any], Optional[str]]:
    """``(ci_gate, base_error)``: live PR metadata plus the timed remote CI pre-gate (``duration_s`` when required)."""
    live.pillar("ci", "running" if t["ci_required"] else "skipped")
    started = time.monotonic()
    gate, base_error = _p3a_pr_metadata(t, pr_gate_fn)  # before receipt reuse and local checks, for every policy
    ci = evaluate_ci_pre_gate(policy=t["policy"], rigor=t["rigor"], target_mode=t["target_mode"],
                              pr_gate_result=gate if t["ci_required"] else None,
                              expected_head_sha=t["head_sha"] or head_sha)
    if t["ci_required"]:
        ci = {**ci, "duration_s": round(time.monotonic() - started, 3)}
        live.pillar("ci", ci["status"])
    live.update(head_sha=t["head_sha"], base_branch=t["base_branch"])
    return ci, base_error


def _p3a_run(t: dict[str, Any], live: LiveCheckTracker, *, head_sha: Optional[str], impl_card_id: Optional[str],
             has_ui: Optional[bool], pure_core_globs: Optional[list[str]], force_rerun: bool, timeout: int,
             actor: str, run_layer_a_fn: Any, pr_gate_fn: Any) -> dict[str, Any]:
    started = time.monotonic()
    ci, base_error = _p3a_ci(t, live, pr_gate_fn, head_sha)
    if t["head_sha"] is None:
        fields = _p3a_local(t, run_layer_a_fn=run_layer_a_fn, timeout=timeout, head_drift=base_error)
        return _p3a_unpinned(t, ci, fields)
    # before any receipt reuse: an unresolved PR base or a moved local branch never reuses an old pass
    drift = base_error or _p3a_head_drift(t)
    may_reuse = not force_rerun and drift is None and (not t["ci_required"] or ci["status"] == "pass")
    reused = _p3a_reuse(t, ci if t["ci_required"] else None) if may_reuse else None
    if reused is not None and not reused[2]:
        decision_id, receipt, _ = reused
        return _p3a_result(t, "pass", receipt=receipt, decision_id=decision_id, reused=True,
                           mode=_p3a_mode(t, receipt, has_ui, pure_core_globs))
    if reused is not None:
        receipt = reused[1]
    elif ci["status"] in ("fail", "pending"):
        receipt = _p3a_receipt(t, ci, {"local_layer_a": _P3A_SKIPPED_LOCAL, "has_ui": has_ui},
                               duration_s=time.monotonic() - started)
    else:
        live.pillar("harness", "running")
        fields = _p3a_local(t, run_layer_a_fn=run_layer_a_fn, timeout=timeout, head_drift=drift,
                            progress_cb=live.progress)
        live.pillar("harness", _status_of_local(fields))
        receipt = _p3a_receipt(t, ci, {**fields, "has_ui": has_ui,
                                       **({"pure_core_globs": pure_core_globs} if pure_core_globs else {})},
                               duration_s=time.monotonic() - started)
    decision_id = _p3a_log(t, receipt, impl_card_id=impl_card_id, actor=actor)
    fail, waiting = phase_3a_blocking_reasons(receipt)
    return _p3a_result(t, receipt["status"], receipt=receipt, decision_id=decision_id, reasons=fail + waiting,
                       mode=_p3a_mode(t, receipt, has_ui, pure_core_globs))


def _status_of_local(fields: Any) -> str:
    local = fields.get("local_layer_a") if isinstance(fields, Mapping) else None
    status = local.get("status") if isinstance(local, Mapping) else None
    return status if status in ("pass", "fail", "skipped") else "fail"


run_deterministic_verification = run_deterministic_verify


def _p3a_proven_line(receipt: Mapping[str, Any]) -> str:
    hooks = [h for h in receipt.get("hook_results") or [] if isinstance(h, Mapping)]
    passed = sum(1 for h in hooks if h.get("ok") is True)
    ci = _mapping_or_empty(receipt.get("ci_gate")).get("status")
    formal = _mapping_or_empty(receipt.get("formal_spec")).get("status")
    return (f"- Proven on this head: {passed}/{len(hooks)} required hooks passed (unit tests, lint, type checks and "
            f"every other declared check), Doctor and CQS ok, formal specs `{formal}`, no gate loosening, remote CI "
            f"pre-gate `{ci}`\n")


def _phase_3a_sections(gate: Optional[Mapping[str, Any]]) -> tuple[str, str]:
    """``(diff_stamp, blackbox_stamp)`` for a passing pinned Phase 3a receipt; the Diff stamp never names the harness
    directory or hidden scenarios. ``("", "")`` when Phase 3a did not pass with a recorded receipt."""
    if not gate or gate.get("status") != "pass" or not gate.get("decision_id") or not gate.get("receipt"):
        return "", ""
    receipt, did = gate["receipt"], stamp_token(gate["decision_id"], "unknown")
    title = "\n## Phase 3a Deterministic Gate Receipt\n"
    pin = f"- Receipt: `{did}` (`deterministic_verify`, status `pass`) pinned to head `{receipt['head_sha']}`\n"
    record = f"Record `phase_3a_receipt: {did}` in your metadata.\n"
    if receipt.get("harness_present") is not True:
        diff = title + pin + "- No verification harness: Phase 3a proved no tests, lint or type checks here; run the full Code Check.\n"
        bb_rule = "- Nothing deterministic was proven locally; run Layer A and Layer B as usual. "
        return diff, title + pin + bb_rule + record
    proven = _p3a_proven_line(receipt)
    diff = (title + "### Phase 3a Deterministic Gate (Passed — Do Not Re-Run)\n" + pin + proven
            + "- Do NOT re-run unit tests, `ruff`, `mypy`, hooks, formal specs or other deterministic checks already "
              "proven on this head. Run a targeted command ONLY to reproduce a specific new bug or counterexample you "
              "found in the diff.\n")
    bb = (title + "### Phase 3a Deterministic Gate (Passed — Layer B Only)\n" + pin + proven
          + "- Do NOT re-run Doctor, `.factonio/` hooks, unit tests, lint, type checks, formal specs or CQS already "
            "proven on this head. Execute ONLY Layer B: prose Holdouts, interactive, exploratory and UI scenarios. "
          + record)
    return diff, bb


def _p3a_blocked(gate: dict[str, Any]) -> dict[str, Any]:
    """Phase 3a ``fail`` / ``pending``: zero Phase 3b cards."""
    return {
        **gate,
        "ok": False,
        "blocked_by": "deterministic_gate",
        "phase_3a_blocked": True,
        "phase_3a_decision_id": gate["decision_id"],
        "phase_3a_receipt": gate["receipt"],
        "phase_3a_reasons": list(gate["reasons"]),
        "phase_3a": _p3a_summary(gate),
        "spawned_cards": [],
        **_verify_task_ids(None, None),
        "blackbox_card_id": None,
        "panel": None,
    }


def _p3a_summary(gate: Mapping[str, Any]) -> dict[str, Any]:
    """Compact scrubbed Phase 3a summary for results and the `spawn_verify` row (no receipt body)."""
    receipt = _mapping_or_empty(gate.get("receipt"))
    return scrub_public({
        "status": gate.get("status"),
        "decision_id": gate.get("decision_id"),
        "reused": gate.get("reused"),
        "head_sha": gate.get("head_sha"),
        "gate_verify_on_ci": gate.get("gate_verify_on_ci"),
        "ci_gate": _mapping_or_empty(receipt.get("ci_gate")).get("status"),
        "local_layer_a": _mapping_or_empty(receipt.get("local_layer_a")).get("status"),
        "formal_spec": _mapping_or_empty(receipt.get("formal_spec")).get("status"),
        "harness_present": receipt.get("harness_present"),
        **_unit_field(gate.get("unit")),
    })


def _p3a_spawn_inputs(gate: dict[str, Any], fast_path: Optional[Mapping[str, Any]], rigor: str
                      ) -> tuple[Optional[dict[str, Any]], Optional[Mapping[str, Any]]]:
    """``(mode, layer_a_evidence)``: the caller's ``fast_path`` wins (backward compatible); otherwise the earned
    fast path derived from the passing pinned receipt."""
    if fast_path is not None:
        return _verification_mode(fast_path, rigor), fast_path
    mode = gate.get("verification_mode")
    receipt = gate.get("receipt") or {}
    return mode, ({"layer_a_result": receipt.get("local_layer_a")} if mode is not None else None)


def _p3a_spawned(res: dict[str, Any], gate: dict[str, Any]) -> dict[str, Any]:
    panel = res.get("panel") or {}
    lanes = panel.get("lanes") or [res]
    ids = [lane.get(k) for lane in lanes for k in ("verify_code_task_id", "verify_behavior_task_id")]
    return {**res, "phase_3a_status": gate["status"], "phase_3a_decision_id": gate["decision_id"],
            "phase_3a": _p3a_summary(gate), "spawned_cards": [i for i in ids if i]}


def spawn_verification_pair(
    repo_spec: str,
    tenant: str,
    pr_number: Optional[int] = None,
    *,
    branch: Optional[str] = None,
    base_branch: Optional[str] = None,
    impl_card_id: Optional[str] = None,
    head_sha: Optional[str] = None,
    run_hint: Optional[str] = None,
    rigor: Optional[str] = None,
    panel_models: Optional[list[Any]] = None,
    session_id: Optional[str] = None,
    board: Optional[str] = None,
    fast_path: Optional[Mapping[str, Any]] = None,
    gate_verify_on_ci: Optional[str] = None,
    deterministic_only: bool = False,
    has_ui: Optional[bool] = None,
    run_layer_a_fn: Any = None,
    pr_gate_fn: Any = None,
    unit: Optional[str] = None,
) -> dict[str, Any]:
    """Run the Phase 3a deterministic gate, then spawn isolated parallel Verification cards (Diff + Black-Box).

    Phase 3a (`run_deterministic_verify`: zero LLM, synchronous, fail closed) always runs or reuses a passing
    ``head_sha``-pinned ``deterministic_verify`` receipt first, for every rigor and target. ``deterministic_only``
    returns its result without creating any card. A ``fail`` or ``pending`` gate creates **zero** cards and returns
    ``ok: False``, ``blocked_by: "deterministic_gate"``, ``phase_3a_status``, ``phase_3a_receipt``,
    ``phase_3a_reasons`` and ``public_errors``. On ``pass`` every Diff and
    Black-Box card carries a `## Phase 3a Deterministic Gate Receipt` section (pinned ``head_sha``, receipt id, proven
    checks, do-not-re-run instruction) and, unless the caller passes ``fast_path``, the earned fast path is derived
    from the receipt.

    ``rigor`` (default: the repo's / global ``default_rigor``) of ``"standard"`` spawns one pair.
    ``"high"`` resolves a multi-vendor ``verify_panel`` and spawns one Diff + Black-Box pair per
    panel member, tagged with a shared ``panel_id``; it raises ``ValueError`` (fail closed) when the
    panel has fewer than 2 members or fewer than 2 distinct known vendor families.

    The target is either a PR (``pr_number``) or, for ``publish_policy: ask``, an unpublished local
    branch (``branch`` + full ``head_sha``, optional ``base_branch`` defaulting to the repo's default
    branch). Passing both, neither, a local target without a full SHA, an invalid branch ref, or
    ``branch == base`` raises ``ValueError`` before any card is created. Local cards verify the exact
    local commit (Diff: ``git diff <base_ref>...<head_sha>``; Black-Box: a ``--no-hardlinks`` clone
    detached at ``head_sha``) with the same barriers and panel fan-out as PR cards.

    ``fast_path`` (or the receipt-derived evidence) feeds `formal_verification.evaluate_verification_fast_path`
    (evaluated at the effective rigor): Diff cards get a `## Verification Mode` section, Black-Box cards a
    `## Black-Box Execution Layers` section (Layer A always required), and the result is returned as
    ``verification_mode``. When a standard-rigor fast path earns ``diff_mode: fast_path`` with Layer B skipped, no
    escalation reason and a clean passing Layer A receipt, only the Diff card is created: the result and the
    `spawn_verify` row carry ``blackbox_mode: layer_a_deterministic``, ``verify_behavior_task_id`` /
    ``verify_blackbox_task_id`` /
    ``blackbox_card_id`` ``None`` and the scrubbed ``layer_a_receipt``. Otherwise ``blackbox_mode`` is
    ``layer_a_and_b``.

    ``unit`` (validated before any side effect) stamps ``- Unit:`` on every Diff and Black-Box card and is returned
    and recorded in the ``spawn_verify`` row additively. It also scopes Phase 3a and points every Black-Box card's
    hidden scenario directory at ``holdout/<unit>`` when that directory exists (Diff cards stay holdout-blind).
    """
    clean_unit = _optional_unit(unit)
    _require_supplied_unit_stamp(clean_unit, tenant, run_hint)
    repo = get_repo(repo_spec)
    if repo is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio.")

    pr, local = _resolve_verify_target(repo, pr_number, branch, base_branch, head_sha)
    slug = str(repo["slug"])
    effective_rigor = resolve_rigor(repo_slug=slug, override=rigor)
    if fast_path is not None:
        _verification_mode(fast_path, effective_rigor)
    panel: Optional[dict[str, Any]] = None
    if effective_rigor == "high" and not deterministic_only:
        panel = resolve_verify_panel(repo_slug=slug, override=panel_models)
        if not panel["valid"]:
            raise ValueError(panel["warning"])
    ui = has_ui if has_ui is not None else (True if _has_design_artifacts(tenant) else None)
    gate = run_deterministic_verify(
        repo_spec, tenant, pr, branch=branch, base_branch=base_branch, head_sha=head_sha, impl_card_id=impl_card_id,
        rigor=effective_rigor, gate_verify_on_ci=gate_verify_on_ci, has_ui=ui, run_layer_a_fn=run_layer_a_fn,
        pr_gate_fn=pr_gate_fn, unit=clean_unit,
    )
    if deterministic_only:
        extra = {} if gate["ok"] else {"blocked_by": "deterministic_gate"}
        return {**gate, **extra, "deterministic_only": True, "phase_3a_decision_id": gate["decision_id"],
                "phase_3a_receipt": gate["receipt"], "phase_3a_reasons": list(gate["reasons"]),
                "spawned_cards": [], **_verify_task_ids(None, None)}
    if not gate["ok"]:
        return _p3a_blocked(gate)
    pinned = local["head_sha"] if local is not None else (head_sha or gate["head_sha"])
    mode, evidence = _p3a_spawn_inputs(gate, fast_path, effective_rigor)
    ctx = _verify_context(repo, tenant, pr, local, head_sha=pinned, impl_card_id=impl_card_id, run_hint=run_hint,
                          session_id=session_id, board=board, gate=gate if gate["decision_id"] else None,
                          unit=clean_unit)
    if panel is not None:
        return _p3a_spawned(_spawn_panel_verify(ctx, panel, mode), gate)
    receipt = _deterministic_layer_a(panel, effective_rigor, mode, evidence, pinned)
    return _p3a_spawned(_spawn_standard_verify(ctx, mode, receipt), gate)


_TERMINAL_CONSENSUS = frozenset({"pass", "reject", "inconclusive"})


def _lane_fingerprint(lanes: list[dict[str, Any]]) -> list[list[Any]]:
    return sorted([str(lane.get("task_id") or ""), lane.get("verdict")] for lane in lanes)


def _already_recorded(panel_id: str, tenant: Optional[str], consensus: str, fingerprint: list[list[Any]]) -> Optional[str]:
    """Id of an active identical `verify_panel_consensus` row, so repeated evaluations do not spam trail.db."""
    try:
        rows = query_decisions(tenant=tenant or None, phase="verify", limit=500)
    except Exception:
        return None
    for row in rows:
        if row.get("decision") != "verify_panel_consensus" or row.get("is_superseded"):
            continue
        ev = row.get("evidence") or {}
        if ev.get("panel_id") != panel_id:
            continue
        if row.get("result") == consensus and ev.get("lane_fingerprint") == fingerprint:
            return str(row.get("id"))
        return None
    return None


def _enqueue_panel_attention(summary: Mapping[str, Any], *, enabled: bool) -> None:
    """Opt-in `panel_disagreement` (keyed by ``panel_id``) for a reject / inconclusive or split panel.

    ``enabled`` is the caller's ``record_trail``: read-only evaluations never write `summaries.db`.
    """
    attention = summary.get("consensus") in ("reject", "inconclusive") or bool(summary.get("has_disagreement"))
    if not (enabled and attention):
        return
    pr = summary.get("pr") or {}
    local = summary.get("local_target") or {}
    enqueue_best_effort(
        "panel_disagreement", summary.get("panel_id"),
        {"consensus": summary.get("consensus"), "reason": summary.get("reason"),
         "disagreement": summary.get("disagreement_summary"), "vendors": list(summary.get("vendors") or []),
         "pr_number": pr.get("number"), "branch": local.get("branch")},
        repo_slug=str(pr.get("repo") or local.get("repo") or ""),
    )


def evaluate_verification_panel(
    *,
    panel_id: Optional[str] = None,
    tenant: Optional[str] = None,
    pr_number: Optional[int] = None,
    branch: Optional[str] = None,
    board: Optional[str] = None,
    record_trail: bool = True,
) -> dict[str, Any]:
    """Aggregate a high-rigor panel's lanes from `kanban.db` (read-only) into a fail-closed consensus.

    Selects the panel by ``panel_id`` or, failing that, the most recent panel matching ``tenant``
    and/or ``pr_number`` (or a local ``branch`` target). When ``record_trail`` and the consensus is terminal (pass, reject,
    inconclusive), logs ``verify_panel_consensus`` to `trail.db` (once per identical outcome).
    """
    pid = str(panel_id or "").strip() or None
    if branch is not None and (not isinstance(branch, str) or not branch.strip()):
        raise ValueError(f"branch must be a non-empty branch name; got {branch!r}")
    branch_filter = branch.strip() if isinstance(branch, str) else None
    if branch_filter is not None and pr_number is not None:
        raise ValueError("Pass either pr_number or branch to select a verification panel, not both.")
    if pid is None and not tenant and pr_number is None and branch_filter is None:
        raise ValueError("Pass panel_id, or tenant, pr_number and/or branch, to select a verification panel.")
    grouped = load_panel_lanes(
        resolve_kanban_db_path(board),
        panel_ids=[pid] if pid else None,
        tenant=tenant or None,
        pr_number=int(pr_number) if pr_number is not None else None,
        branch=branch_filter,
    )
    if not grouped:
        target = pid or ", ".join(
            x
            for x in (
                f"tenant={tenant}" if tenant else "",
                f"pr={pr_number}" if pr_number is not None else "",
                f"branch={branch_filter}" if branch_filter is not None else "",
            )
            if x
        )
        return {"ok": False, "error": f"No verification panel found for {target}.", "panel_id": pid}

    candidates = sorted(
        (
            summarize_panel(key, lanes, expected_lane_ids=expected_panel_lane_ids(key, lanes))
            for key, lanes in grouped.items()
        ),
        key=lambda p: (p.get("created_at") or 0, p.get("seq") or 0),
    )
    summary = next((p for p in candidates if p["panel_id"] == pid), None) if pid else candidates[-1]
    if summary is None:
        return {"ok": False, "error": f"No verification panel found for {pid}.", "panel_id": pid}

    recorded = False
    decision_id: Optional[str] = None
    if record_trail and summary["consensus"] in _TERMINAL_CONSENSUS:
        fingerprint = _lane_fingerprint(summary["lanes"])
        decision_id = _already_recorded(summary["panel_id"], summary.get("tenant"), summary["consensus"], fingerprint)
        if decision_id is None:
            pr = summary.get("pr") or {}
            local = summary.get("local_target") or {}
            local_evidence = (
                {k: local.get(k) for k in ("branch", "base_branch", "head_sha")} if local else {}
            )
            row = record_transition(
                "verify_panel_consensus",
                tenant=summary.get("tenant") or tenant or "",
                repo_slug=str(pr.get("repo") or local.get("repo") or ""),
                phase="verify",
                why=(summary.get("disagreement_summary") or summary["reason"])[:500],
                evidence={
                    "panel_id": summary["panel_id"],
                    "pr_number": pr.get("number"),
                    **local_evidence,
                    "vendors": summary["vendors"],
                    "lanes": [
                        {k: lane.get(k) for k in ("task_id", "phase", "vendor", "model", "status", "verdict")}
                        for lane in summary["lanes"]
                    ],
                    "lane_fingerprint": fingerprint,
                    "merge_allowed": summary["merge_allowed"],
                    "has_disagreement": summary["has_disagreement"],
                    "disagreement_summary": summary["disagreement_summary"],
                },
                result=summary["consensus"],
            )
            if row is not None:
                recorded = True
                decision_id = str(row.get("id"))

    snapshot_id: Optional[str] = None
    if recorded:
        pr = summary.get("pr") or {}
        local = summary.get("local_target") or {}
        snapshot = capture_metrics_snapshot(
            resolve_kanban_db_path(board),
            source="panel_consensus",
            repo_slug=str(pr.get("repo") or local.get("repo") or ""),
            tenant=summary.get("tenant") or tenant or "",
            extra={
                "panel_id": summary["panel_id"],
                "consensus": summary["consensus"],
                "pr_number": pr.get("number"),
                "branch": local.get("branch"),
                "has_disagreement": summary["has_disagreement"],
                "decision_id": decision_id,
            },
        )
        snapshot_id = (snapshot or {}).get("id")
    _enqueue_panel_attention(summary, enabled=record_trail)

    return {
        "ok": True,
        **summary,
        "other_panel_ids": [p["panel_id"] for p in candidates if p["panel_id"] != summary["panel_id"]],
        "recorded": recorded,
        "decision_id": decision_id,
        "metrics_snapshot_id": snapshot_id,
    }


def _settings_value(key: str, resolve_default: Callable[[], str]) -> dict[str, Any]:
    """``{settings_<key>: value}`` for status; an invalid global value surfaces as ``settings_<key>_error``, never a default."""
    try:
        return {f"settings_{key}": resolve_default()}
    except ValueError as exc:
        return {f"settings_{key}": None, f"settings_{key}_error": str(exc)}


def workstream_status(
    *,
    tenant: Optional[str] = None,
    session_id: Optional[str] = None,
    board: Optional[str] = None,
) -> dict[str, Any]:
    """Return current Kanban cards, phase counts, and live high-rigor panel consensus for a workstream."""
    db_path = resolve_kanban_db_path(board)
    data = thread_cards(db_path, session_id=session_id, tenant=tenant)
    panel_ids = sorted({str(c["panel_id"]) for c in data.get("cards", []) if c.get("panel_id")})
    panels: list[dict[str, Any]] = []
    if panel_ids:
        grouped = load_panel_lanes(db_path, panel_ids=panel_ids)
        panels = sorted(
            (
                summarize_panel(pid, lanes, expected_lane_ids=expected_panel_lane_ids(pid, lanes))
                for pid, lanes in grouped.items()
            ),
            key=lambda p: (p.get("created_at") or 0, p.get("seq") or 0),
            reverse=True,
        )
    return {
        "ok": True,
        "tenant": tenant,
        "settings_merge_policy": load_settings(use_root=True).get("default_merge_policy", "ask"),
        **_settings_value("publish_policy", resolve_default_publish_policy),
        **_settings_value("gate_verify_on_ci", resolve_default_gate_verify_on_ci),
        **_settings_value("merge_method", resolve_default_merge_method),
        **data,
        "panels": panels,
    }
