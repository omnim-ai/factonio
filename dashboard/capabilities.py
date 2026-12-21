"""The capability manifest `GET /status` advertises (data only; `dashboard/plugin_api.py` declares every route)."""

from __future__ import annotations

# Capability manifest advertised by `GET /status`: capability -> (METHOD, route path). Clients gate features on these
# identifiers (an open enum) instead of probing routes; append new ones, never rename one a client may use.
CAPABILITY_ROUTES: dict[str, tuple[str, str]] = {
    "arena_evaluate": ("POST", "/arenas/evaluate"),
    "countersign": ("POST", "/countersign"),
    "decision_host_probe": ("POST", "/v2/decision-host/probes/{probe_id}/choices"),
    "decision_requests_v1": ("GET", "/v2/decision-requests/{request_id}"),
    "harness_approve": ("POST", "/repos/{slug}/harness/approve"),
    "harness_audit": ("POST", "/repos/{slug}/harness/audit"),
    "land_change": ("POST", "/land-change"),
    "metrics_history": ("GET", "/metrics/history"),
    "panel_evaluate": ("POST", "/panels/evaluate"),
    "publish_change": ("POST", "/publish-change"),
    "record_decision": ("POST", "/trail/decisions"),
    "refresh_gate": ("POST", "/changes/{slug}/{change_id}/refresh-gate"),
    "repo_settings": ("PATCH", "/repos/{slug}"),
    "retry_decision": ("POST", "/retry-decision"),
    "trail_audit": ("GET", "/trail/audit"),
    "workstream_archive": ("POST", "/workstreams/{workstream}/archive"),
    "workstream_done": ("POST", "/workstreams/{workstream}/done"),
    "workstream_pause": ("POST", "/workstreams/{workstream}/pause"),
    "workstream_resume": ("POST", "/workstreams/{workstream}/resume"),
    "workstream_report": ("GET", "/workstreams/{workstream}/report"),
    "v2_events": ("GET", "/v2/events"),
    "v2_evidence_draft": ("POST", "/v2/trail/evidence-draft"),
    "v2_inbox": ("GET", "/v2/inbox"),
    "v2_insights": ("GET", "/v2/insights"),
    "v2_insights_performance": ("GET", "/v2/insights"),
    "v2_insights_detail": ("GET", "/v2/insights/detail"),
    "v2_interventions": ("GET", "/v2/inbox/{item_id}"),
    "v2_recheck_blocker": ("POST", "/v2/inbox/{item_id}/recheck"),
    "v2_meta_taxonomy": ("GET", "/v2/meta/taxonomy"),
    "v2_policy": ("GET", "/v2/policy"),
    "v2_refresh": ("POST", "/v2/refresh"),
    "v2_repos": ("GET", "/v2/repos"),
    "v2_trail": ("GET", "/v2/trail"),
    "v2_trail_decisions": ("POST", "/v2/trail/decisions"),
    "v2_workstreams": ("GET", "/v2/workstreams"),
    "specialist_reviewers": ("PATCH", "/repos/{slug}"),
}
