"""Opt-in `factonio_summary` human-readable names and plain-English attention summaries (Config & Storage layer).

Facade over `core` (pure: vocabulary, stable unit key, scrubbed input + digest, prompt framing, fail-closed
parsers, read-time barrier re-check, retry policy), `store` (the `summaries.db` WAL cache / durable queue)
and `worker` (bounded background drainer and the synchronous Watchdog alert helper). The patchable seams
`summaries_db_path`, `resolve_explicit_summary_model` and `call_summary_llm` are looked up here at call time,
so `mock.patch("factonio.summaries.<name>")` reaches every submodule.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..foundation.lazy_exports import lazy_exports

if TYPE_CHECKING:
    from .core import (
        ATTENTION_KINDS as ATTENTION_KINDS,
        MAX_DETAIL_CHARS as MAX_DETAIL_CHARS,
        MAX_HEADLINE_CHARS as MAX_HEADLINE_CHARS,
        MAX_NAME_CHARS as MAX_NAME_CHARS,
        MAX_SUMMARY_ATTEMPTS as MAX_SUMMARY_ATTEMPTS,
        NAME_KINDS as NAME_KINDS,
        SUMMARY_KINDS as SUMMARY_KINDS,
        SUMMARY_STATUSES as SUMMARY_STATUSES,
        build_summary_messages as build_summary_messages,
        compute_input_digest as compute_input_digest,
        parse_attention_output as parse_attention_output,
        parse_name_output as parse_name_output,
        parse_summary_output as parse_summary_output,
        prepare_summary_input as prepare_summary_input,
        retry_backoff_seconds as retry_backoff_seconds,
        sanitize_served_entry as sanitize_served_entry,
        stable_unit_key as stable_unit_key,
        unit_entity_key as unit_entity_key,
    )
    from .store import (
        claim_due_pending as claim_due_pending,
        enqueue_summary as enqueue_summary,
        has_due_pending as has_due_pending,
        lookup_digest as lookup_digest,
        mark_ready as mark_ready,
        mark_retry_or_failed as mark_retry_or_failed,
        put_ready_sync as put_ready_sync,
        read_ready as read_ready,
        read_ready_details as read_ready_details,
        read_set_tokens as read_set_tokens,
        release_claim as release_claim,
        summaries_db_path as summaries_db_path,
    )
    from .outside import local_view as local_view
    from .worker import (
        BATCH_LIMIT as BATCH_LIMIT,
        CALL_TIMEOUT_S as CALL_TIMEOUT_S,
        InFlightSlots as InFlightSlots,
        MAX_WORKERS as MAX_WORKERS,
        SUMMARY_TASK as SUMMARY_TASK,
        WATCHDOG_TIMEOUT_S as WATCHDOG_TIMEOUT_S,
        PluginLlmUnavailable as PluginLlmUnavailable,
        SlotsExhausted as SlotsExhausted,
        call_with_timeout as call_with_timeout,
        call_summary_llm as call_summary_llm,
        drain_pending_once as drain_pending_once,
        enqueue_best_effort as enqueue_best_effort,
        enqueue_if_enabled as enqueue_if_enabled,
        get_plugin_host as get_plugin_host,
        inject_session_notice as inject_session_notice,
        get_plugin_llm as get_plugin_llm,
        kick_drainer as kick_drainer,
        kick_drainer_if_pending as kick_drainer_if_pending,
        plugin_llm_complete as plugin_llm_complete,
        resolve_explicit_summary_model as resolve_explicit_summary_model,
        set_plugin_host as set_plugin_host,
        set_plugin_llm as set_plugin_llm,
        summarize_watchdog_alert_sync as summarize_watchdog_alert_sync,
    )
else:
    __getattr__ = lazy_exports(globals(), {
        ".outside": "local_view",
        ".core": "ATTENTION_KINDS MAX_DETAIL_CHARS MAX_HEADLINE_CHARS MAX_NAME_CHARS MAX_SUMMARY_ATTEMPTS NAME_KINDS "
        "SUMMARY_KINDS SUMMARY_STATUSES build_summary_messages compute_input_digest parse_attention_output "
        "parse_name_output parse_summary_output prepare_summary_input retry_backoff_seconds sanitize_served_entry "
        "stable_unit_key unit_entity_key",
        ".store": "claim_due_pending enqueue_summary has_due_pending lookup_digest mark_ready mark_retry_or_failed "
        "put_ready_sync read_ready read_ready_details read_set_tokens release_claim summaries_db_path",
        ".worker": "BATCH_LIMIT CALL_TIMEOUT_S InFlightSlots MAX_WORKERS SUMMARY_TASK WATCHDOG_TIMEOUT_S "
        "PluginLlmUnavailable SlotsExhausted call_with_timeout call_summary_llm drain_pending_once enqueue_best_effort "
        "enqueue_if_enabled get_plugin_host inject_session_notice get_plugin_llm kick_drainer kick_drainer_if_pending "
        "plugin_llm_complete resolve_explicit_summary_model set_plugin_host set_plugin_llm "
        "summarize_watchdog_alert_sync",
    })
