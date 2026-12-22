// Shared /v2 Settings fixtures for the repos and shared-resources Desktop suites: repo cards with served policy
// sources and harness actions, and the Factory policy response.
import type { ActionV2, PolicyFieldV2, PolicyResponse, RepoV2, ReposResponse, TelemetryPolicyV2 } from '../types/api.generated'


export const DIGEST = 'feedbeef0123456789abcdef'
export const pf = (effective: string | number | null, source: PolicyFieldV2['source'] = 'default', value: string | number | null = null, inherited: string | number | null = effective): PolicyFieldV2 =>
  ({ value, inherited, effective, source })
export const DEFAULTS = {
  merge_policy: pf('ask', 'global', 'ask'), merge_method: pf('squash'), publish_policy: pf('ask'), max_retries: pf(3),
  gate_verify_on_ci: pf('auto'), overlap_rebase_policy: pf('strict'), default_rigor: pf('standard'), design_provider: pf('hermes'), design_approval: pf('ask'),
  o11y_check: pf('off'), flag_audit: pf('off'),
}
export const repoDefaults = { ...DEFAULTS, merge_policy: pf('ask', 'global', null, 'ask') }
export const act = (o: Partial<ActionV2>): ActionV2 => ({
  kind: 'x', label: 'X', consequence_label: 'Does X.', enabled: true, disabled_reason: null, endpoint: '/x', method: 'POST', pins: {}, inputs: [],
  confirmation: 'confirm', accepts_idempotency_key: false, ...o,
})
export const APPROVE = act({ kind: 'approve_harness', label: 'Approve harness', consequence_label: 'Approves the reviewed digest.', endpoint: '/repos/acme-api/harness/approve', pins: { expected_digest: DIGEST }, confirmation: 'hold_or_sha' })
export const REVOKE = act({ kind: 'revoke_harness', label: 'Revoke harness approval', consequence_label: 'Revokes the approval.', endpoint: '/repos/acme-api/harness/approve', pins: { revoke: true } })
export const WORKER_REASON = 'Harness approval is owner-only.'

export const API: RepoV2 = {
  slug: 'acme-api', repo: 'acme/api', forge: 'github', host: null, url: null, default_branch: 'main', has_required_checks: true,
  ...repoDefaults, merge_method: pf('rebase', 'repo', 'rebase', 'squash'), publish_policy: pf('ask', 'invalid', 'sometimes', 'ask'), max_retries: pf(5, 'repo', 5, 3),
  models: {}, specialist_policy_summary: null,
  harness: {
    present: true, approved: false, reason: 'the harness commands changed since the approval', live_digest: DIGEST, approved_digest: '0123abcd9999',
    approved_digests: ['0123abcd9999'], approved_at: '2026-12-01T10:00:00Z', approved_by: 'tozes', commands: ['bun test', 'bunx oxlint .'], added_commands: ['bunx oxlint .'],
    removed_commands: ['eslint .'], actions: [APPROVE, REVOKE],
  },
}
export const WEB: RepoV2 = {
  ...API, slug: 'grp-web', repo: 'grp/web', forge: 'gitlab', host: 'gitlab.internal:8443', default_branch: 'develop', ...repoDefaults,
  harness: { ...API.harness, approved: true, reason: null, approved_digest: DIGEST, approved_digests: [DIGEST], added_commands: [], removed_commands: [], actions: [{ ...REVOKE, endpoint: '/repos/grp-web/harness/approve', enabled: false, disabled_reason: WORKER_REASON }] },
}
export const REPOS: ReposResponse = { repos: [API, WEB], defaults: DEFAULTS }

export const HEADER_ENV = ['OTEL_EXPORTER_OTLP_TRACES_HEADERS', 'OTEL_EXPORTER_OTLP_HEADERS']
export const TELEMETRY_OFF: TelemetryPolicyV2 = {
  otlp_export: { value: null, inherited: 'off', effective: 'off', source: 'default' },
  otlp_endpoint: { value: null, effective: null, source: 'default' },
  file_sink: 'default', sinks: [], auth_header_env: HEADER_ENV, auth_headers_configured: 0, warnings: [],
}
export const POLICY: PolicyResponse = {
  defaults: { ...DEFAULTS, merge_method: pf(null, 'invalid', 'zip', 'squash') }, precedence: ['repo', 'global', 'default'],
  phase_models: {
    build: { value: 'anthropic/claude-x', inherited: null, effective: 'anthropic/claude-x', source: 'global', vendor: 'anthropic', model_short: 'claude-x', reasoning_effort: null, reasoning_effort_source: 'default' },
    design: { value: null, inherited: 'anthropic/claude-x', effective: 'anthropic/claude-x', source: 'default', vendor: 'anthropic', model_short: 'claude-x', reasoning_effort: 'xhigh', reasoning_effort_source: 'global' },
    verify: { value: null, inherited: 'anthropic/claude-x', effective: 'anthropic/claude-x', source: 'default', vendor: 'anthropic', model_short: 'claude-x', reasoning_effort: null, reasoning_effort_source: 'invalid' },
  },
  verify_panel: { source: 'global', valid: false, warning: 'The panel collapses to one vendor.', advisories: ['Ignored 1 malformed entry.'], members: [{ label: 'openai/gpt-5', vendor: 'openai', model_short: 'gpt-5', reasoning_effort: null }, { label: 'openai/o3', vendor: 'openai', model_short: 'o3', reasoning_effort: 'high' }] },
  watchdog: { interval_minutes: 5, stale_heartbeat_minutes: 30, initial_progress_minutes: 1 }, telemetry: TELEMETRY_OFF,
  resources: { tab: false, name_hint: 'n', slot_hint: 's', max_slots: 4096, items: [], error: null },
  doctor: { ok: false, failing: ['gh auth'], warnings_count: 2, checks: [{ name: 'kanban', ok: true }, { name: 'gh auth', ok: false }, { name: 'trail', ok: true }] },
}
