import type { RepoField } from '../types/domain'

export const ROUTE_PATH = '/factonio'

// Contribution-scoped pane id (`<pluginId>:<paneId>`) used by host.revealPane / host.paneVisibility.
export const PANE_ID = 'factonio:pane'

export const CARDS_POLL_MS = 15000

// While a live Mechanical Verification run is visible: a faster GET /cards poll and the 1s timer tick.
export const LIVE_CHECKS_POLL_MS = 3000

export const LIVE_TICK_MS = 1000

// Factonio phase models live in Hermes Auxiliary Models (Settings → Model →
// Auxiliary) under the `factonio_<phase>` aux task keys.
export const PHASE_ORDER = ['define', 'design', 'build', 'verify', 'watchdog', 'summary']

// Display-only phase glossary over the canonical wire phases.
export const PHASE_DISPLAY: Readonly<Record<string, string>> = { build: 'build', 'verify-code': 'code check', 'verify-behavior': 'behavior check' }

// Historical wire phases (older cards and `trail.db` rows) -> the canonical GLOSSARY.md phase both eras share.
export const WIRE_PHASE_ALIASES: Readonly<Record<string, string>> = { implement: 'build', 'verify-diff': 'verify-code', 'verify-blackbox': 'verify-behavior' }

// Hermes `pluginSettingsHref('factonio')`: Settings → Plugins → Factonio.
export const PLUGIN_SETTINGS_ROUTE = '/settings?tab=plugins&plugin=factonio'

export const PAGE_TABS = ['overview', 'decisions', 'repositories']

export const PAGE_TAB_LABELS: Readonly<Record<string, string>> = { overview: 'Overview', decisions: 'Decisions', repositories: 'Repositories' }

// ---------------------------------------------------------------------------
// Registered Repositories editor (approved Design: design/DESIGN.md).
// GET /repos feeds the table; PATCH /repos/{slug} saves only changed fields.
// ---------------------------------------------------------------------------

export const MERGE_POLICY_OPTIONS = ['auto', 'ask']

export const PUBLISH_POLICY_OPTIONS = ['auto', 'ask']

export const MERGE_METHOD_OPTIONS: readonly string[] = ['squash', 'merge', 'rebase']

export const MERGE_METHOD_HINT: Readonly<Record<string, string>> = {
  squash: 'Squash combines the PR into one commit on the base branch.',
  merge: 'Merge keeps every PR commit behind a merge commit.',
  rebase: 'Rebase replays each PR commit onto the base branch.'
}

export const POLICY_TITLES: Readonly<Record<string, Readonly<Record<string, string>>>> = {
  merge_policy: { ask: 'ask: waits for your approval to merge', auto: 'auto: merges automatically' },
  publish_policy: { ask: 'ask: waits for your approval to publish', auto: 'auto: publishes automatically' }
}

export const DESIGN_PROVIDER_OPTIONS = ['hermes', 'claude-design', 'off']

export const DESIGN_APPROVAL_OPTIONS = ['ask', 'auto']

export const RIGOR_OPTIONS: [string, string][] = [['standard', 'Standard'], ['high', 'High (multi-vendor panel)']]

export const RIGOR_HINT: Readonly<Record<string, string>> = {
  standard: 'Single cross-model code check + behavior check.',
  high: 'Multi-vendor panel: needs ≥2 verify models from distinct vendor families; fails closed on disagreement.'
}

export const REPO_FIELD_ORDER: RepoField[] = ['default_branch', 'merge_policy', 'merge_method', 'publish_policy', 'max_retries', 'design_provider', 'design_approval', 'default_rigor', 'gate_verify_on_ci', 'generated_rebuild_command']

export const REPO_FIELD_LABELS: Readonly<Record<string, string>> = {
  default_branch: 'default branch', merge_policy: 'merge policy', merge_method: 'merge method', publish_policy: 'publish policy', max_retries: 'max retries',
  design_provider: 'design provider', design_approval: 'design approval', default_rigor: 'rigor', gate_verify_on_ci: 'CI pre-gate',
  generated_rebuild_command: 'rebuild command'
}

// GET /repos `gate_verify_on_ci`: unknown or invalid values resolve to null ("—").
export const CI_PREGATE_OPTIONS: readonly string[] = ['auto', 'always', 'never']

export const CI_PREGATE_TITLES: Readonly<Record<string, string>> = {
  auto: 'auto: high-rigor PRs wait for GitHub CI',
  always: 'always: every PR waits for GitHub CI',
  never: 'never: automated checks run locally only'
}

export const REPO_COLS = 7

// ---------------------------------------------------------------------------
// Decision Trail (approved Design: design/DESIGN.md). GET /trail feeds
// both the /factonio TrailSection and the sidebar strips / card drawers through
// one shared query key; filtering happens client-side.
// ---------------------------------------------------------------------------

export const TRAIL_LIMIT = 200

export const TRAIL_PHASE_ORDER = ['define', 'design', 'build', 'verify', 'publish', 'gate', 'merge', 'intake', 'harness', 'eval', 'escape', 'watchdog']

// Phase filter runs (delivery | intake & harness | safety), separated in the bar.
const TRAIL_PHASE_GROUPS: [string[], string[], string[]] = [['define', 'design', 'build', 'verify', 'publish', 'gate', 'merge'], ['intake', 'harness', 'eval'], ['escape', 'watchdog']]

export const TRAIL_TONE: Readonly<Record<string, string>> = {
  merged: 'ok', pass: 'ok', approved: 'ok', ready: 'ok', published: 'ok',
  synthesized: 'ok', verified_fix: 'ok', decided: 'ok', clean: 'ok',
  fail: 'bad', reject: 'bad', stalled: 'bad', dead_worker: 'bad', blocked: 'bad', refused: 'bad', error: 'bad',
  stop_the_line: 'bad', fix_incomplete: 'bad', no_winner: 'bad', proof_failed: 'bad', product_regression: 'bad',
  inconclusive: 'warn', pending: 'warn', pivot: 'warn', escape: 'warn',
  flaky: 'warn', not_reproduced: 'warn', tie: 'warn', harness_gap: 'warn', doc_drift: 'warn',
  spawned: 'info', recorded: 'info', queued: 'info',
  actionable: 'info', no_action: 'info', superseded: 'info', abandoned: 'warn', archived: 'info'
}

export const TRAIL_SB_TONE: Readonly<Record<string, string>> = { ok: 'pass', bad: 'reject', warn: 'warn', info: 'info' }

export const TRAIL_KNOWN_EVIDENCE = new Set(['change_id', 'pr_number', 'head_sha', 'patch_id', 'tests_passed', 'tests_failed', 'escaped_from', 'side_effect_age_s', 'worker_pid', 'card_id', 'branch', 'base_branch', 'draft'])

// ---------------------------------------------------------------------------
// Decision History (approved Design `d_889fc8b89d65`): Attention banner from
// GET /trail/audit, signal presets, routine-tick folding, inline supersession chains, the
// Evidence Inspector and confirmation-gated human decisions (POST /trail/decisions).
// ---------------------------------------------------------------------------

export const ROUTINE_DECISIONS = new Set(['change_gate', 'pr_gate', 'bootstrap_verify']) // pr_gate: historical read-only

// Mirrors trail.py `_routine_sql`: these results keep a routine code visible under Key Decisions.
export const ROUTINE_KEEP_RESULTS = new Set(['proof_failed', 'product_regression', 'error', 'refused', 'escalated'])

export const ATTENTION_RESULTS = new Set(['fail', 'reject', 'blocked', 'escalated', 'needs_input', 'inconclusive', 'conflict', 'proof_failed', 'refused', 'error', 'stalled', 'dead_worker', 'stop_the_line', 'product_regression', 'changes_requested', 'fix_incomplete'])

export const ATTENTION_IMPORTANCE_RESULTS = new Set(['fail', 'reject', 'product_regression', 'refused', 'proof_failed', 'stalled', 'inconclusive'])

export const AUDIT_KINDS = ['gate_loosening', 'unclosed_escalation', 'weak_evidence', 'missing_evidence']

export const AUDIT_KIND_LABEL: Readonly<Record<string, string>> = { gate_loosening: 'gate loosening', missing_evidence: 'missing evidence', weak_evidence: 'weak evidence', unclosed_escalation: 'unclosed escalation' }

export const AUDIT_SEVERITY: Readonly<Record<string, string>> = { gate_loosening: 'high', unclosed_escalation: 'medium', weak_evidence: 'medium', missing_evidence: 'low' }

export const HUMAN_DECISION_PHASES = ['define', 'design', 'build', 'verify', 'publish', 'gate', 'merge', 'intake', 'harness', 'eval', 'escape', 'watchdog', 'retro']

export const TRAIL_PHASE_OPTGROUPS: [string, string[]][] = [['Delivery', TRAIL_PHASE_GROUPS[0]], ['Factory', TRAIL_PHASE_GROUPS[1]], ['Signals', TRAIL_PHASE_GROUPS[2]]]

// `attention` stays the wire value (`?signal=attention`); the label reads Flagged.
export const SIGNAL_PRESETS: [string, string][] = [['key', 'Key Decisions'], ['attention', 'Flagged'], ['all', 'All']]

export const DECISION_PRESETS = ['approve_design', 'request_design_revision', 'override_gate', 'accept_risk', 'start_workstream']

export const EVIDENCE_MAX_BYTES = 16 * 1024

export const WORKSTREAM_SLUG_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/

export const DH_PAGE = 60

export const DH_MAX_LIMIT = 1000

// ---------------------------------------------------------------------------
// Desktop control plane: safe Markdown report viewer, Publish PR confirmation,
// repo harness audit drawer, design approval strip and panel / arena Re-evaluate.
// ---------------------------------------------------------------------------

export const SHA_SHORT = 12

export const HISTORY_LIMIT = 100

export const RANGES = ['1d', '3d', '7d', '30d', '90d', 'all']

export const RANGE_LABEL: Readonly<Record<string, string>> = { '1d': 'Last 24 hours', '3d': 'Last 3 days', '7d': 'Last 7 days', '30d': 'Last 30 days', '90d': 'Last 90 days', all: 'All time' }

export const PHASE_DURATION_ROWS = ['define', 'design', 'build', 'verify-code', 'verify-behavior']

export const QUEUED = new Set(['ready', 'todo', 'review'])

// Canonical keys first; historical `implement` / `verify-diff` / `verify-blackbox` keep labelling raw mixed-era phases.
export const PHASE_LABEL: Readonly<Record<string, string>> = { define: 'define', design: 'design', build: 'build', 'verify-code': 'code check', 'verify-behavior': 'behavior check', other: 'other', implement: 'build', 'verify-diff': 'code check', 'verify-blackbox': 'behavior check' }

export const PHASE_RANK: Readonly<Record<string, number>> = { define: 0, design: 1, build: 2, 'verify-code': 3, 'verify-behavior': 4, other: 5 }

export const WS_RANK: Readonly<Record<string, number>> = { attention: 0, active: 1, completed: 2 }

// Same reject vocabulary as metrics.py `_REJECT_VERDICTS` (counts.rejected).
export const REJECT_VERDICTS = new Set(['reject', 'fail', 'block', 'changes_requested'])

export const SCOPES = ['thread', 'all']

export const STATUS_FILTERS = ['all', 'active', 'attention', 'done']

export const PHASE_FILTERS = ['all', 'define', 'design', 'build', 'verify']

// --- Workstream modes and /arena ---------------------------------------------
export const WORKSTREAM_MODES = new Set(['feature', 'bug', 'quick', 'refactor', 'perf', 'investigate'])

export const BADGED_MODES = new Set(['refactor', 'perf', 'investigate'])

export const MODE_GLYPH: Readonly<Record<string, string>> = { perf: 'trend', investigate: 'eye' }

export const MODE_TITLE: Readonly<Record<string, string>> = {
  perf: 'Performance mode: benchmark checklist contract',
  refactor: 'Refactor mode: behaviour-preservation contract',
  investigate: 'Investigate mode · read-only: workers may not change the repository'
}

export const STATUS_TILES: [string, string, string][] = [['all', 'All', 'All cards in scope'], ['active', 'Active', 'Running, queued and in review'], ['attention', 'Needs action', 'Active blockers and human actions'], ['done', 'Done', 'Cleanly completed']]

export const PHASE_OPTIONS: [string, string][] = [['all', 'All phases'], ['define', 'Define'], ['design', 'Design'], ['build', 'Build'], ['verify', 'Verify']]

export const HIST_KIND: Readonly<Record<string, string>> = { build: 'BUILD', 'verify-code': 'CODE', 'verify-behavior': 'BEHAVIOR' }

export const HIST_NAME: Readonly<Record<string, string>> = { build: 'Build', 'verify-code': 'Code Check', 'verify-behavior': 'Behavior Check' }

export const WS_GLYPH: Readonly<Record<string, string>> = { attention: 'attention', active: 'running', completed: 'check' }

export const WS_TONE: Readonly<Record<string, string>> = { attention: 'attention', active: 'running', completed: 'done' }

export const ARCHIVE_DETAIL_MAX = 160
