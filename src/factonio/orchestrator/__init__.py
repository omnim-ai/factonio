"""Phase-based workstream orchestration, holdout isolation, and Kanban DAG creation.

Public facade for the ``orchestrator/`` subpackage. Every public name, legacy re-export and legacy test
seam of the former monolithic ``orchestrator.py`` is importable from here. Submodules resolve the
patchable seams (``run_mechanical_verify``, ``acceptance_file_path``, ``get_repo``,
``_format_impl_verification_contract``, ``_format_harness_section``, ``_closure_snapshot``, ``_mv_log``,
``render_recall_markdown``, ``load_panel_lanes``, ``summarize_panel``, ``expected_panel_lane_ids``,
``discover_harness``, ``auto_subscribe_task``, ``logger``) on this module at call time through
``common.facade()``, so ``mock.patch("factonio.orchestrator.get_repo", ...)`` reaches every submodule caller.
"""

from __future__ import annotations

# Legacy stdlib/typing names the former ``orchestrator.py`` exposed as module attributes.
import inspect as inspect
import json as json
import logging as logging
import os as os
import re as re
import shlex as shlex
import stat as stat
import time as time
import unicodedata as unicodedata
import uuid as uuid
from pathlib import Path as Path
from typing import TYPE_CHECKING
from typing import Any as Any
from typing import Callable as Callable
from typing import Mapping as Mapping
from typing import Optional as Optional

from ..foundation.lazy_exports import lazy_exports

if TYPE_CHECKING:
    from ..config.config import (
        PLUGIN_ID,
        WORKER_PROFILE,
        WORKSTREAM_MODES,
        acceptance_file_path,
        design_dir_path,
        get_repo,
        get_root_hermes_home_path,
        holdout_dir_path,
        investigation_report_path,
        kanban_spawn_lock,
        list_repos,
        load_settings,
        repro_dir_path,
        resolve_default_gate_verify_on_ci,
        resolve_default_merge_method,
        resolve_default_publish_policy,
        resolve_design_provider,
        resolve_gate_verify_on_ci,
        resolve_phase_model,
        resolve_publish_policy,
        resolve_repo_max_retries,
        resolve_rigor,
        resolve_verify_panel,
        run_data_dir,
        spec_file_path,
    )
    from ..verification.formal import (
        build_mechanical_verify_evidence,
        ci_pre_gate_required,
        derive_fast_path_from_receipt,
        evaluate_ci_pre_gate,
        evaluate_verification_fast_path,
        mechanical_verify_blocking_reasons,
        validate_mechanical_verify_receipt,
    )
    from ..foundation.git_cli import run_git
    from ..harness import (
        DEFAULT_HOOK_TIMEOUT,
        HARNESS_DIR_NAME,
        HOOK_KINDS,
        REQUIRED_SECTIONS,
        VERIFY_MD_NAME,
        discover_harness,
        normalize_setup_receipt,
        resolve_holdout_scope,
        run_mechanical_verify_local,
    )
    from ..projections.workstreams import needs_you_total as needs_you_total  # seam: the pause owner actions' count
    from ..foundation.store_kanban import (
        auto_subscribe_task,
        find_idempotent_task,
        query_workstream_cards,
        resolve_calling_session_id,
        resolve_kanban_db_path,
    )
    from ..summaries import enqueue_best_effort, stable_unit_key, unit_entity_key
    from ..trail import (
        LiveCheckTracker,
        contains_holdout_reference,
        find_mechanical_verify_receipt,
        log_decision,
        query_decisions,
        recall_decisions,
        record_transition,
        render_recall_markdown,
        scrub_public,
    )
    from ..foundation.validators import (
        is_full_sha,
        make_workstream,
        require_clean_str,
        safe_workstream_dirname,
        stamp_token,
        validate_branch_field,
        validate_default_branch,
        validate_full_sha,
        validate_git_ref_name,
        validate_pr_number,
        validate_unit_slug,
    )
    from ..verification.panel import (
        BEHAVIOR_CHECK_MODE_FULL,
        BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY,
        aggregate_panel_verdicts,
        card_targets,
        check_unit_retry_budget,
        evaluate_workstream_closure,
        expected_panel_lane_ids,
        load_panel_lanes,
        parse_unit_slug,
        parse_workstream_mode,
        summarize_panel,
        summarize_unit_retries,
        valid_mechanical_checks_receipt,
    )
    from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISION, canonical_glossary_phase
    from . import common, contracts, guards, panel, mechanical_verify, start, verify_cards
    from .build import spawn_build_card
    from .common import (
        BENCHMARK_MEASUREMENT_MANTRAS,
        BENCHMARK_PRE_OPT_QUESTIONS,
        local_only_delivery_section,
        logger,
        mode_contract_section,
        verification_gap_section,
    )
    from .contracts import IMPL_PREFLIGHT_COMMANDS, FormalContractEntry
    from .design import spawn_design_card
    from .guards import workstream_closure_status
    from .panel import detail_pause_fields, evaluate_verification_panel, listed_paused, pause_fields, workstream_status
    from .pause_actions import pause_workstream
    from .pause_resume import resume_workstream
    from .merge_only import merge_terms as merge_terms, current_limit as current_limit, limit_facts as limit_facts
    from .worker_questions import WorkerRelease as WorkerRelease, worker_facts as worker_facts, worker_terms as worker_terms
    from .plan_review import current_plan
    from . import plan_questions, plan_revision, delivery
    delivery_same = delivery.SAME
    delivery_field = delivery.FIELD
    delivery_policy = delivery.POLICY
    related_delivery = delivery.related
    delivery_command = delivery.command
    delivery_stream = delivery.stream_of
    propose_delivery = delivery.propose
    check_plan_note = plan_questions.check_plan_note
    plan_change_effect = plan_questions.plan_change_effect
    prepare_plan_change = plan_questions.prepare_plan_change
    check_note = plan_questions.check_note
    design_terms = plan_questions.design_terms
    plan_terms = plan_questions.plan_terms
    review_facts = plan_questions.review_facts
    review_stamp = plan_questions.review_stamp
    RevisionAction = plan_revision.RevisionAction
    from .mechanical_verify import run_mechanical_verify
    from .specialist_rerun import ForgeUnproven, RerunTargetUnknown, RetryLimitReached, rerun_specialist
    from . import repair_questions, review_questions, specialist_rerun
    review_rerun = specialist_rerun.rerun_locked
    ReviewForgeUnproven = specialist_rerun.ForgeUnproven
    SpecialistAttempt = review_questions.SpecialistAttempt
    review_terms = review_questions.terms
    review_answer = review_questions.authorize
    review_follow_up = review_questions.follow_up
    review_lock = review_questions.lock
    missed_reviews = review_questions.missed
    sync_reviews = review_questions.sync
    check_review = review_questions.check_local
    Repair = repair_questions.Repair
    RepairChanged = repair_questions.Changed
    repair_facts = repair_questions.read_facts
    refreshed_repair = repair_questions.refreshed
    limit_terms = repair_questions.limit_terms
    promise_terms = repair_questions.promise_terms
    from .start import RECALL_SECTION_MAX_CHARS, start_workstream
    from .verify import spawn_verification_pair

    run_mechanical_verification = run_mechanical_verify

    # Patch seams: submodules resolve these private names on this module at call time.
    _format_impl_verification_contract = contracts.format_impl_verification_contract
    _format_harness_section = verify_cards.format_harness_section
    _closure_snapshot = guards.closure_snapshot
    _mv_log = mechanical_verify.mv_log

    # Legacy private names of the former ``orchestrator.py`` that callers and tests still import.
    _FAST_PATH_KEYS = verify_cards.FAST_PATH_KEYS
    _build_define_card = start.build_define_card
    _completion_contract_for_repo = common.completion_contract_for_repo
    _contract_hooks_line = contracts.contract_hooks_line
    _contract_relpath = contracts.contract_relpath
    _contract_token = contracts.contract_token
    _discover_formal_contract_paths = contracts.discover_formal_contract_paths
    _enqueue_panel_attention = panel.enqueue_panel_attention
    _render_impl_repro_section = contracts.render_impl_repro_section
    _render_impl_verification_contract = contracts.render_impl_verification_contract
    _safe_inline_token = contracts.safe_inline_token
else:
    __getattr__ = lazy_exports(globals(), {
        "..config.config": "PLUGIN_ID WORKER_PROFILE WORKSTREAM_MODES acceptance_file_path design_dir_path get_repo "
        "get_root_hermes_home_path holdout_dir_path investigation_report_path kanban_spawn_lock list_repos "
        "load_settings repro_dir_path resolve_default_gate_verify_on_ci resolve_default_merge_method "
        "resolve_default_publish_policy resolve_design_provider resolve_gate_verify_on_ci resolve_phase_model "
        "resolve_publish_policy resolve_repo_max_retries resolve_rigor resolve_verify_panel run_data_dir "
        "spec_file_path",
        "..verification.formal": "build_mechanical_verify_evidence ci_pre_gate_required derive_fast_path_from_receipt "
        "evaluate_ci_pre_gate evaluate_verification_fast_path mechanical_verify_blocking_reasons "
        "validate_mechanical_verify_receipt",
        "..foundation.git_cli": "run_git",
        "..harness": "DEFAULT_HOOK_TIMEOUT HARNESS_DIR_NAME HOOK_KINDS REQUIRED_SECTIONS VERIFY_MD_NAME "
        "discover_harness normalize_setup_receipt resolve_holdout_scope run_mechanical_verify_local",
        "..projections.workstreams": "needs_you_total",
        "..foundation.store_kanban": "auto_subscribe_task find_idempotent_task query_workstream_cards "
        "resolve_calling_session_id resolve_kanban_db_path",
        "..summaries": "enqueue_best_effort stable_unit_key unit_entity_key",
        "..trail": "LiveCheckTracker contains_holdout_reference find_mechanical_verify_receipt log_decision "
        "query_decisions recall_decisions record_transition render_recall_markdown scrub_public",
        "..foundation.validators": "is_full_sha make_workstream require_clean_str safe_workstream_dirname stamp_token "
        "validate_branch_field validate_default_branch validate_full_sha validate_git_ref_name validate_pr_number "
        "validate_unit_slug",
        "..verification.panel": "BEHAVIOR_CHECK_MODE_FULL BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY aggregate_panel_verdicts "
        "card_targets check_unit_retry_budget evaluate_workstream_closure expected_panel_lane_ids load_panel_lanes "
        "parse_unit_slug parse_workstream_mode summarize_panel summarize_unit_retries valid_mechanical_checks_receipt",
        ".review_questions": "SpecialistAttempt review_terms=terms review_answer=authorize review_follow_up=follow_up review_lock=lock "
                             "missed_reviews=missed sync_reviews=sync check_review=check_local",
        "..foundation.vocabulary": "MECHANICAL_VERIFY_DECISION canonical_glossary_phase",
        ".repair_questions": "RepairChanged=Changed Repair limit_terms promise_terms repair_facts=read_facts refreshed_repair=refreshed",
        ".build": "spawn_build_card",
        ".common": "BENCHMARK_MEASUREMENT_MANTRAS BENCHMARK_PRE_OPT_QUESTIONS local_only_delivery_section logger "
        "mode_contract_section verification_gap_section _completion_contract_for_repo=completion_contract_for_repo",
        ".contracts": "IMPL_PREFLIGHT_COMMANDS FormalContractEntry "
        "_format_impl_verification_contract=format_impl_verification_contract _contract_hooks_line=contract_hooks_line "
        "_contract_relpath=contract_relpath _contract_token=contract_token "
        "_discover_formal_contract_paths=discover_formal_contract_paths "
        "_render_impl_repro_section=render_impl_repro_section "
        "_render_impl_verification_contract=render_impl_verification_contract _safe_inline_token=safe_inline_token",
        ".design": "spawn_design_card",
        ".guards": "workstream_closure_status _closure_snapshot=closure_snapshot",
        ".panel": "detail_pause_fields evaluate_verification_panel listed_paused pause_fields workstream_status "
        "_enqueue_panel_attention=enqueue_panel_attention",
        ".pause_actions": "pause_workstream",
        ".pause_resume": "resume_workstream",
        ".merge_only": "merge_terms current_limit limit_facts",
        ".worker_questions": "WorkerRelease worker_facts worker_terms",
        ".plan_review": "current_plan",
        ".plan_questions": "check_plan_note plan_change_effect prepare_plan_change check_note design_terms plan_terms review_facts review_stamp",
        ".plan_revision": "RevisionAction",
        ".delivery": "delivery_command=command delivery_stream=stream_of propose_delivery=propose "
                     "delivery_same=SAME delivery_field=FIELD delivery_policy=POLICY related_delivery=related",
        ".mechanical_verify": "run_mechanical_verify run_mechanical_verification=run_mechanical_verify _mv_log=mv_log",
        ".specialist_rerun": "ForgeUnproven RerunTargetUnknown RetryLimitReached rerun_specialist review_rerun=rerun_locked ReviewForgeUnproven=ForgeUnproven",
        ".start": "RECALL_SECTION_MAX_CHARS start_workstream _build_define_card=build_define_card",
        ".verify": "spawn_verification_pair",
        ".verify_cards": "_format_harness_section=format_harness_section _FAST_PATH_KEYS=FAST_PATH_KEYS",
    })


__all__ = [
    "BENCHMARK_MEASUREMENT_MANTRAS",
    "BENCHMARK_PRE_OPT_QUESTIONS",
    "FormalContractEntry",
    "ForgeUnproven",
    "IMPL_PREFLIGHT_COMMANDS",
    "RECALL_SECTION_MAX_CHARS",
    "RerunTargetUnknown",
    "RetryLimitReached",
    "current_plan",
    "current_limit",
    "merge_terms",
    "detail_pause_fields",
    "evaluate_verification_panel",
    "listed_paused",
    "local_only_delivery_section",
    "logger",
    "mode_contract_section",
    "pause_fields",
    "pause_workstream",
    "resume_workstream",
    "run_mechanical_verification",
    "run_mechanical_verify",
    "spawn_design_card",
    "spawn_build_card",
    "rerun_specialist",
    "spawn_verification_pair",
    "start_workstream",
    "verification_gap_section",
    "workstream_closure_status",
    "workstream_status",
    # Re-exports of the former ``orchestrator.py`` imports, kept for ``from factonio.orchestrator import ...`` callers.
    "BEHAVIOR_CHECK_MODE_FULL",
    "BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY",
    "DEFAULT_HOOK_TIMEOUT",
    "MECHANICAL_VERIFY_DECISION",
    "HARNESS_DIR_NAME",
    "HOOK_KINDS",
    "LiveCheckTracker",
    "PLUGIN_ID",
    "REQUIRED_SECTIONS",
    "VERIFY_MD_NAME",
    "WORKER_PROFILE",
    "WORKSTREAM_MODES",
    "acceptance_file_path",
    "aggregate_panel_verdicts",
    "auto_subscribe_task",
    "build_mechanical_verify_evidence",
    "canonical_glossary_phase",
    "card_targets",
    "check_unit_retry_budget",
    "ci_pre_gate_required",
    "contains_holdout_reference",
    "derive_fast_path_from_receipt",
    "design_dir_path",
    "discover_harness",
    "enqueue_best_effort",
    "evaluate_ci_pre_gate",
    "evaluate_verification_fast_path",
    "evaluate_workstream_closure",
    "expected_panel_lane_ids",
    "find_mechanical_verify_receipt",
    "find_idempotent_task",
    "get_repo",
    "get_root_hermes_home_path",
    "holdout_dir_path",
    "investigation_report_path",
    "is_full_sha",
    "kanban_spawn_lock",
    "list_repos",
    "load_panel_lanes",
    "load_settings",
    "log_decision",
    "make_workstream",
    "normalize_setup_receipt",
    "parse_unit_slug",
    "parse_workstream_mode",
    "mechanical_verify_blocking_reasons",
    "query_decisions",
    "query_workstream_cards",
    "recall_decisions",
    "record_transition",
    "render_recall_markdown",
    "repro_dir_path",
    "require_clean_str",
    "resolve_calling_session_id",
    "resolve_default_gate_verify_on_ci",
    "resolve_default_merge_method",
    "resolve_default_publish_policy",
    "resolve_design_provider",
    "resolve_gate_verify_on_ci",
    "resolve_holdout_scope",
    "resolve_kanban_db_path",
    "resolve_phase_model",
    "resolve_publish_policy",
    "resolve_repo_max_retries",
    "resolve_rigor",
    "resolve_verify_panel",
    "run_data_dir",
    "run_git",
    "run_mechanical_verify_local",
    "safe_workstream_dirname",
    "scrub_public",
    "spec_file_path",
    "stable_unit_key",
    "stamp_token",
    "summarize_panel",
    "summarize_unit_retries",
    "unit_entity_key",
    "valid_mechanical_checks_receipt",
    "validate_branch_field",
    "validate_default_branch",
    "validate_mechanical_verify_receipt",
    "validate_full_sha",
    "validate_git_ref_name",
    "validate_pr_number",
    "validate_unit_slug",
    # Stdlib/typing names the former ``orchestrator.py`` (no ``__all__``) leaked into ``import *``.
    "Any",
    "Callable",
    "Mapping",
    "Optional",
    "Path",
    "annotations",
    "inspect",
    "json",
    "logging",
    "os",
    "re",
    "shlex",
    "stat",
    "time",
    "unicodedata",
    "uuid",
]
