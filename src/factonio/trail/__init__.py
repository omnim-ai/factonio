"""Decision Trail: history, audit and recall from ledger events, plus live progress and forge snapshots."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..foundation.lazy_exports import lazy_exports

if TYPE_CHECKING:
    from ..config.config import (
        PLUGIN_ID as PLUGIN_ID,
        WORKSTREAM_MODES as WORKSTREAM_MODES,
        get_root_hermes_home_path as get_root_hermes_home_path,
        normalize_repo as normalize_repo,
    )
    from ..foundation.vocabulary import (  # re-exports: barrier helpers and trail vocabularies live in `vocabulary`
        AUDIT_FINDING_KINDS as AUDIT_FINDING_KINDS,
        GATE_LOOSENING_TOKENS as GATE_LOOSENING_TOKENS,
        HOLDOUT_RE as HOLDOUT_RE,
        HOLDOUT_REDACTED as HOLDOUT_REDACTED,
        RECALL_CATEGORIES as RECALL_CATEGORIES,
        StateUnknown as StateUnknown,
        TRAIL_PHASES as TRAIL_PHASES,
        TRAIL_SIGNALS as TRAIL_SIGNALS,
        contains_holdout_reference as contains_holdout_reference,
        fold_text as fold_text,
        fold_text_plain as fold_text_plain,
        has_holdout_reference as has_holdout_reference,
        norm_token_text as norm_token_text,
        redact_holdout_text as redact_holdout_text,
        scrub_loosening_hints as scrub_loosening_hints,
        scrub_public as scrub_public,
    )
    from ..ledger.checks import all_runs, checked_streams, runs, summary
    from ..ledger.publications import publications as publications
    from ..ledger.closures import receipts
    _closures = receipts
    from ..ledger.landings import landings as landings
    from .audit import audit_trail_evidence as audit_trail_evidence, evidence_object as evidence_object
    from .decisions import (
        MAX_QUERY_CHARS as MAX_QUERY_CHARS,
        DecisionNotFoundError as DecisionNotFoundError,
        IdempotencyConflictError as IdempotencyConflictError,
        RESERVED_SYSTEM_DECISIONS as RESERVED_SYSTEM_DECISIONS,
        add_written_listener as add_written_listener,
        check_summaries as check_summaries,
        get_decision as get_decision,
        governing_decisions_from_trail as governing_decisions_from_trail,
        log_decision as log_decision,
        notify_written as notify_written,
        log_decision_idempotent as log_decision_idempotent,
        log_decision_once as log_decision_once,
        logger as logger,
        merged_prs_from_trail as merged_prs_from_trail,
        new_decision_id as new_decision_id,
        note_key_used as note_key_used,
        published_changes_from_trail as published_changes_from_trail,
        query_decisions as query_decisions,
        query_decisions_by_name as query_decisions_by_name,
        query_decisions_by_name_safe as query_decisions_by_name_safe,
        query_decisions_in_append_order as query_decisions_in_append_order,
        query_decisions_safe as query_decisions_safe,
        record_transition as record_transition,
        summarize_trail as summarize_trail,
        trail_payload as trail_payload,
        validate_user_decision as validate_user_decision,
        workstream_modes_from_trail as workstream_modes_from_trail,
        workstream_repos_from_trail as workstream_repos_from_trail,
    )
    from .closure_marks import workstream_closure_marks
    from .gate_snapshots import (
        MAX_GATE_CHECKS as MAX_GATE_CHECKS,
        PENDING_TTL_S as PENDING_TTL_S,
        TERMINAL_TTL_S as TERMINAL_TTL_S,
        capture_gate_snapshot as capture_gate_snapshot,
        gate_snapshot_tokens as gate_snapshot_tokens,
        gate_snapshots_dir as gate_snapshots_dir,
        is_gate_snapshot_due as is_gate_snapshot_due,
        public_gate_snapshot as public_gate_snapshot,
        read_gate_snapshot as read_gate_snapshot,
        read_gate_snapshots_for_targets as read_gate_snapshots_for_targets,
        write_gate_snapshot as write_gate_snapshot,
    )
    from .live_progress import (
        LiveCheckTracker as LiveCheckTracker,
        merge_live_gates as merge_live_gates,
        read_live_check_progress as read_live_check_progress,
    )
    from .remote_bases import (
        base_key as base_key,
        read_remote_bases as read_remote_bases,
        record_remote_base as record_remote_base,
        remote_bases_dir as remote_bases_dir,
    )
    from .recall import (
        RECALL_DEFAULT_LIMIT as RECALL_DEFAULT_LIMIT,
        RECALL_MAX_LIMIT as RECALL_MAX_LIMIT,
        recall_decisions as recall_decisions,
    )
    from .render import (
        render_recall_markdown as render_recall_markdown,
        render_recall_text as render_recall_text,
        render_trail_audit_markdown as render_trail_audit_markdown,
        render_trail_audit_text as render_trail_audit_text,
        render_trail_markdown as render_trail_markdown,
        render_trail_text as render_trail_text,
    )
    from .decisions import DEFAULT_LIMIT as DEFAULT_LIMIT, MAX_LIMIT as MAX_LIMIT

    _all_check_runs = all_runs
    _checked_streams = checked_streams
    _check_runs = runs
    _check_summary = summary
    _publications = publications
    _GATE_LOOSENING_TOKENS = GATE_LOOSENING_TOKENS
    _norm_token_text = norm_token_text
    _HOLDOUT_RE = HOLDOUT_RE
    _HOLDOUT_REDACTED = HOLDOUT_REDACTED
    _recall_fold = fold_text
    _recall_fold_plain = fold_text_plain
    _recall_has_holdout = has_holdout_reference
    _recall_redact_text = redact_holdout_text
else:
    __getattr__ = lazy_exports(globals(), {
        "..config.config": "PLUGIN_ID WORKSTREAM_MODES get_root_hermes_home_path normalize_repo",
        "..foundation.vocabulary": "AUDIT_FINDING_KINDS GATE_LOOSENING_TOKENS HOLDOUT_RE HOLDOUT_REDACTED "
        "RECALL_CATEGORIES StateUnknown TRAIL_PHASES TRAIL_SIGNALS contains_holdout_reference fold_text fold_text_plain "
        "has_holdout_reference norm_token_text redact_holdout_text scrub_loosening_hints scrub_public "
        "_GATE_LOOSENING_TOKENS=GATE_LOOSENING_TOKENS _norm_token_text=norm_token_text _HOLDOUT_RE=HOLDOUT_RE "
        "_HOLDOUT_REDACTED=HOLDOUT_REDACTED _recall_fold=fold_text _recall_fold_plain=fold_text_plain "
        "_recall_has_holdout=has_holdout_reference _recall_redact_text=redact_holdout_text",
        "..ledger.checks": "all_runs checked_streams runs summary _checked_streams=checked_streams _check_runs=runs _all_check_runs=all_runs "
        "_check_summary=summary",
        "..ledger.publications": "publications _publications=publications",
        "..ledger.closures": "receipts _closures=receipts",
        "..ledger.landings": "landings",
        ".audit": "audit_trail_evidence evidence_object",
        ".decisions": "MAX_QUERY_CHARS DecisionNotFoundError IdempotencyConflictError RESERVED_SYSTEM_DECISIONS "
        "add_written_listener check_summaries "
        "get_decision governing_decisions_from_trail log_decision log_decision_idempotent log_decision_once logger notify_written "
        "merged_prs_from_trail new_decision_id note_key_used published_changes_from_trail query_decisions query_decisions_by_name "
        "query_decisions_by_name_safe query_decisions_in_append_order query_decisions_safe "
        "record_transition summarize_trail trail_payload validate_user_decision workstream_modes_from_trail "
        "workstream_repos_from_trail DEFAULT_LIMIT MAX_LIMIT",
        ".closure_marks": "workstream_closure_marks",
        ".gate_snapshots": "MAX_GATE_CHECKS PENDING_TTL_S TERMINAL_TTL_S capture_gate_snapshot gate_snapshot_tokens "
        "gate_snapshots_dir is_gate_snapshot_due public_gate_snapshot read_gate_snapshot "
        "read_gate_snapshots_for_targets write_gate_snapshot",
        ".live_progress": "LiveCheckTracker merge_live_gates read_live_check_progress",
        ".remote_bases": "base_key read_remote_bases record_remote_base remote_bases_dir",
        ".recall": "RECALL_DEFAULT_LIMIT RECALL_MAX_LIMIT recall_decisions",
        ".render": "render_recall_markdown render_recall_text render_trail_audit_markdown "
        "render_trail_audit_text render_trail_markdown render_trail_text",
    })


__all__ = [
    "MAX_GATE_CHECKS",
    "PENDING_TTL_S",
    "TERMINAL_TTL_S",
    "capture_gate_snapshot",
    "gate_snapshot_tokens",
    "gate_snapshots_dir",
    "is_gate_snapshot_due",
    "public_gate_snapshot",
    "read_gate_snapshot",
    "read_gate_snapshots_for_targets",
    "write_gate_snapshot",
    "AUDIT_FINDING_KINDS",
    "DEFAULT_LIMIT",
    "DecisionNotFoundError",
    "GATE_LOOSENING_TOKENS",
    "HOLDOUT_RE",
    "HOLDOUT_REDACTED",
    "IdempotencyConflictError",
    "LiveCheckTracker",
    "MAX_LIMIT",
    "MAX_QUERY_CHARS",
    "PLUGIN_ID",
    "RECALL_CATEGORIES",
    "RECALL_DEFAULT_LIMIT",
    "RECALL_MAX_LIMIT",
    "RESERVED_SYSTEM_DECISIONS",
    "TRAIL_PHASES",
    "TRAIL_SIGNALS",
    "WORKSTREAM_MODES",
    "audit_trail_evidence",
    "contains_holdout_reference",
    "check_summaries",
    "fold_text",
    "fold_text_plain",
    "get_decision",
    "get_root_hermes_home_path",
    "governing_decisions_from_trail",
    "has_holdout_reference",
    "log_decision",
    "log_decision_idempotent",
    "log_decision_once",
    "logger",
    "merge_live_gates",
    "merged_prs_from_trail",
    "new_decision_id",
    "published_changes_from_trail",
    "norm_token_text",
    "normalize_repo",
    "query_decisions",
    "query_decisions_by_name",
    "read_live_check_progress",
    "recall_decisions",
    "record_transition",
    "redact_holdout_text",
    "render_recall_markdown",
    "render_recall_text",
    "render_trail_audit_markdown",
    "render_trail_audit_text",
    "render_trail_markdown",
    "render_trail_text",
    "scrub_loosening_hints",
    "scrub_public",
    "summarize_trail",
    "trail_payload",
    "validate_user_decision",
    "workstream_closure_marks",
    "workstream_modes_from_trail",
    "workstream_repos_from_trail",
]
