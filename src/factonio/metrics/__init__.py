"""Read-only factory measurements, landing history and Thread Cards."""

from __future__ import annotations

# Legacy stdlib/typing names the former ``metrics.py`` exposed as module attributes.
import logging as logging
import sqlite3 as sqlite3
import statistics as statistics
import time as time
from contextlib import closing as closing, nullcontext as nullcontext
from datetime import datetime as datetime, timezone as timezone
from pathlib import Path as Path
from typing import (
    TYPE_CHECKING,
    Any as Any,
    Iterable as Iterable,
    Mapping as Mapping,
    Optional as Optional,
    Sequence as Sequence,
)

from ..foundation.lazy_exports import lazy_exports

if TYPE_CHECKING:
    from ..arena.arena import list_arena_summaries
    from ..config.config import (
        PLUGIN_ID,
        WORKER_PROFILE,
        get_root_hermes_home_path,
        list_repos,
        resolve_default_max_retries,
    )
    from ..foundation.store_kanban import chunked_in_query, open_kanban_ro, resolve_kanban_db_path, table_columns
    from ..summaries import read_ready_details
    from ..trail import (
        contains_holdout_reference,
        governing_decisions_from_trail,
        check_summaries,
        merged_prs_from_trail,
        published_changes_from_trail,
        query_decisions,
        query_decisions_by_name,
        read_gate_snapshots_for_targets,
        read_live_check_progress,
        summarize_trail,
        workstream_modes_from_trail,
        workstream_repos_from_trail,
    )
    from ..foundation.validators import OWNER_REPO_RE, SLUG_RE, is_full_sha, safe_workstream_dirname
    from ..foundation.store_kanban import load_runs_by_task
    from ..verification.panel import (
        BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY,
        aggregate_panel_verdicts,
        card_targets,
        classify_phase,
        extract_local_target,
        local_target_from_metadata,
        parse_arena_tag,
        parse_panel_tag,
        parse_workstream_mode,
        summarize_panel,
        text_or_none,
        valid_mechanical_checks_receipt,
    )
    from ..foundation.vocabulary import INCONCLUSIVE_VERDICTS, REJECT_VERDICTS, VERIFY_PHASES

    from .card_memo import build_stamps as build_stamps
    from .card_summaries import summary_read_set as summary_read_set
    from .card_scope import StatusShare as StatusShare
    from .cards import change_gate_targets, status_counts, thread_cards
    from ..foundation.store_kanban import load_card_parents as load_card_parents
    from .cards import open_gate_targets as open_gate_targets
    from .cards import scope_loose_held_cards as scope_loose_held_cards
    from .cards import scope_running_count as scope_running_count
    from .cards import scope_workstream_ids as scope_workstream_ids
    from .cards import status_counts_or_raise as status_counts_or_raise
    from .history import metrics_history_payload as metrics_history_payload
    from .kpi import (
        RANGE_SECONDS,
        card_expected_head,
        compute_metrics,
        default_kanban_db_path,
    )

    # Legacy private names (imported by older callers and tests); `_open_ro` / `_table_columns` are seams.
    _card_targets = card_targets
    _extract_local_target = extract_local_target
    _local_target_from_metadata = local_target_from_metadata
    _text_or_none = text_or_none
    _open_ro = open_kanban_ro
    read_summary_details = read_ready_details
    _table_columns = table_columns
    _card_expected_head = card_expected_head
    _REJECT_VERDICTS = REJECT_VERDICTS
    _INCONCLUSIVE_VERDICTS = INCONCLUSIVE_VERDICTS
    _VERIFY_PHASES = VERIFY_PHASES
else:
    __getattr__ = lazy_exports(globals(), {
        "..arena.arena": "list_arena_summaries",
        "..config.config": "PLUGIN_ID WORKER_PROFILE get_root_hermes_home_path list_repos resolve_default_max_retries",
        "..foundation.store_kanban": "chunked_in_query load_card_parents load_runs_by_task open_kanban_ro resolve_kanban_db_path table_columns "
        "_open_ro=open_kanban_ro _table_columns=table_columns",
        "..summaries": "read_ready_details read_summary_details=read_ready_details",
        "..trail": "contains_holdout_reference governing_decisions_from_trail "
        "check_summaries merged_prs_from_trail published_changes_from_trail query_decisions "
        "query_decisions_by_name read_gate_snapshots_for_targets read_live_check_progress "
        "summarize_trail workstream_modes_from_trail workstream_repos_from_trail",
        "..foundation.validators": "OWNER_REPO_RE SLUG_RE is_full_sha safe_workstream_dirname",
        "..verification.panel": "BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY aggregate_panel_verdicts card_targets "
        "classify_phase extract_local_target local_target_from_metadata parse_arena_tag parse_panel_tag "
        "parse_workstream_mode summarize_panel text_or_none valid_mechanical_checks_receipt _card_targets=card_targets "
        "_extract_local_target=extract_local_target _local_target_from_metadata=local_target_from_metadata _text_or_none=text_or_none",
        "..foundation.vocabulary": "INCONCLUSIVE_VERDICTS REJECT_VERDICTS VERIFY_PHASES "
        "_REJECT_VERDICTS=REJECT_VERDICTS _INCONCLUSIVE_VERDICTS=INCONCLUSIVE_VERDICTS _VERIFY_PHASES=VERIFY_PHASES",
        ".card_memo": "build_stamps",
        ".card_summaries": "summary_read_set",
        ".card_scope": "StatusShare",
        ".cards": "change_gate_targets status_counts thread_cards "
        "open_gate_targets scope_loose_held_cards scope_running_count scope_workstream_ids "
        "status_counts_or_raise",
        ".history": "metrics_history_payload",
        ".kpi": "RANGE_SECONDS card_expected_head compute_metrics default_kanban_db_path "
        "_card_expected_head=card_expected_head",
    })


logger = logging.getLogger("factonio.metrics")


__all__ = [
    "BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY",
    "INCONCLUSIVE_VERDICTS",
    "OWNER_REPO_RE",
    "PLUGIN_ID",
    "RANGE_SECONDS",
    "REJECT_VERDICTS",
    "SLUG_RE",
    "VERIFY_PHASES",
    "WORKER_PROFILE",
    "aggregate_panel_verdicts",
    "card_expected_head",
    "card_targets",
    "change_gate_targets",
    "chunked_in_query",
    "classify_phase",
    "compute_metrics",
    "contains_holdout_reference",
    "default_kanban_db_path",
    "check_summaries",
    "extract_local_target",
    "get_root_hermes_home_path",
    "governing_decisions_from_trail",
    "is_full_sha",
    "list_arena_summaries",
    "list_repos",
    "load_runs_by_task",
    "local_target_from_metadata",
    "logger",
    "merged_prs_from_trail",
    "published_changes_from_trail",
    "open_kanban_ro",
    "parse_arena_tag",
    "parse_panel_tag",
    "parse_workstream_mode",
    "query_decisions",
    "query_decisions_by_name",
    "read_gate_snapshots_for_targets",
    "read_live_check_progress",
    "resolve_default_max_retries",
    "resolve_kanban_db_path",
    "safe_workstream_dirname",
    "status_counts",
    "metrics_history_payload",
    "summarize_panel",
    "summarize_trail",
    "table_columns",
    "text_or_none",
    "thread_cards",
    "valid_mechanical_checks_receipt",
    "workstream_modes_from_trail",
    "workstream_repos_from_trail",
]
