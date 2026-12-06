// Wire and view-model types for the Desktop plugin.
//
// REST payloads come from Factonio's own backend (`dashboard/plugin_api.py`), but every consumer
// still normalises them defensively at runtime (`typeof` / `Array.isArray` guards, `?? {}`
// fallbacks): a stale backend or a hand-edited store must degrade to an empty state, never throw.
// Wire fields are therefore optional and nullable; view models derived by `src/desktop/pure/`
// are exact.

/** Any JSON value as decoded by `ctx.rest` (no `undefined`, no functions). */
export type JsonValue = string | number | boolean | null | JsonValue[] | { [key: string]: JsonValue }
export type JsonObject = { [key: string]: JsonValue }

/** A string-keyed lookup table (`noUncheckedIndexedAccess` makes every read `T | undefined`). */
export type Dict<T> = Record<string, T>

// ---------------------------------------------------------------------------------------------
// Cards (`GET /cards`)
// ---------------------------------------------------------------------------------------------

/** Numbered Change (GitHub PR / GitLab MR) a card targets (`verification.card_targets`); `url` comes from the
 *  repository's own forge (`ForgeAdapter.change_url`), never synthesized client-side. */
export interface PrRef {
  repo?: string | null
  number?: number | string | null
  url?: string | null
  head_sha?: string | null
  state?: string | null
  merged?: boolean | null
}

/** `GET /cards` forge-neutral Change of a card's numbered target: `url` is null on the local forge. */
export interface ChangeRef {
  forge?: string | null
  change_id?: number | string | null
  url?: string | null
}

/** A `GET /cards` `merged_prs` entry: a landed numbered Change, or a landed local branch (`number` null). */
export interface MergedChange {
  repo?: string | null
  number?: number | null
  change_id?: number | string | null
  head_sha?: string | null
  base_branch?: string | null
}

/** Local-only delivery target (`publish_policy: ask`): a branch that has not left the machine. */
export interface LocalTarget {
  repo?: string | null
  branch?: string | null
  base_branch?: string | null
  head_sha?: string | null
}

/** One Kanban card as serialized by `metrics.cards.thread_cards`. */
export interface Card {
  id: string
  title?: string | null
  status?: string | null
  phase?: string | null
  workstream?: string | null
  parents?: string[] | null
  model?: string | null
  provider?: string | null
  block_kind?: string | null
  block_reason?: string | null
  pr?: PrRef | null
  change?: ChangeRef | null
  local_target?: LocalTarget | null
  unit?: string | null
  runs?: number | null
  elapsed_seconds?: number | null
  created_at?: number | null
  completed_at?: number | null
  started_at?: number | null
  session_id?: string | null
  active_duration_seconds?: number | null
  verdict?: string | null
  summary?: string | null
  last_outcome?: string | null
  last_error?: string | null
  panel_id?: string | null
  panel_vendor?: string | null
  /** Barrier-scrubbed model vendor family (GET /cards; absent on older gateways). */
  vendor?: string | null
  arena_id?: string | null
  arena_role?: string | null
  arena_slot?: string | number | null
  arena_vendor?: string | null
  arena_target?: string | null
  workstream_mode?: string | null
  /** Opt-in `factonio_summary` name (substantive cards only; Verify cards are always null). */
  display_title?: string | null
  attention_summary?: AttentionSummary | null
  watchdog_alert?: WatchdogAlert | null
}

/** A plain-English `{headline, detail}` from `summaries.db` (re-checked before display). */
export interface AttentionText {
  headline?: string | null
  detail?: string | null
}

export interface AttentionSummary extends AttentionText {
  kind?: string | null
}

/** A Watchdog stall alert summary; `raw_reason` keeps the deterministic diagnostic. */
export interface WatchdogAlert extends AttentionText {
  kind?: string | null
  raw_reason?: string | null
  updated_at?: number | null
}

/** Status counts returned beside the cards (`_empty_counts` + derived totals). */
export type CardCounts = Dict<number>

/** Per-workstream mode (`workstream_modes_from_trail` + report probe). */
export interface WorkstreamMeta {
  mode?: string | null
  read_only?: boolean | null
  report_path?: string | null
  report_exists?: boolean | null
  /** Newest Mechanical Verification receipt per target (barrier-scrubbed; older backends omit it). */
  mechanical_verifications?: JsonValue[] | null
  /** Historical name of `mechanical_verifications`, read only when the canonical key is absent. */
  deterministic_gates?: JsonValue[] | null
  /** Opt-in `factonio_summary` fields (absent or empty while the slot is Off). */
  display_name?: string | null
  /** Unit names keyed by `stable_unit_key` (`unit:<slug>` / `card:<id>` / `pr:<repo>#<n>` / `local:<branch>`). */
  unit_names?: Dict<string> | null
  /** Panel disagreement summaries keyed by panel id. */
  panel_summaries?: Dict<AttentionText> | null
  /** Merge Gate hold summaries keyed by `<repo_lower>#<pr_number>`. */
  gate_summaries?: Dict<AttentionText> | null
  /** Define's planned Unit count (`int >= 1`; null when absent, invalid or an investigation). */
  planned_units?: number | null
  /** The workstream's retry limit (`int >= 1`). */
  max_retries?: number | null
  /** Historical name of `max_retries`, read only when the canonical key is absent. */
  max_fix_rounds?: number | null
  /** Unbounded public governing rows (panel, design, merged PR) on `GET /cards`; null when `trail.db` is unreadable, absent on older backends. */
  governing_trail?: TrailDecision[] | null
  /** The workstream's `owner/repo` (barrier-scrubbed), resolved even before a PR exists; older backends omit it. */
  repo?: string | null
  /** Stored barrier-scrubbed Merge Gate snapshot of each remote Change (PR / MR); absent on older backends. */
  change_gates?: ChangeGateSnapshot[] | null
}

/** One CI check of a Merge Gate snapshot: public name (or `Check name withheld`), never a URL or log. */
export interface ChangeGateCheck {
  name?: string | null
  /** `pass` / `fail` / `running` / `queued` / `skipped` (open enum on read). */
  status?: string | null
  optional?: boolean | null
  duration_s?: number | null
}

/** The Merge Gate snapshot's CI rollup: counts are paired with `checks` (skipped counted apart from passed). */
export interface ChangeGateCi {
  checks_passed?: number | null
  checks_failed?: number | null
  checks_pending?: number | null
  checks_skipped?: number | null
  checks_truncated?: boolean | null
  head_rollup_state?: string | null
  checks?: ChangeGateCheck[] | null
}

/** Review gate of a remote Change; null fields were not queried (never guessed). */
export interface ChangeGateReviews {
  approved?: boolean | null
  review_decision?: string | null
  unresolved_threads?: number | null
  threads_truncated?: boolean | null
  approval_gates?: string[] | null
  clear_confirmed?: boolean | null
}

/** Branch gate of a remote Change; null fields were not queried (never guessed). */
export interface ChangeGateBranch {
  mergeable?: boolean | null
  merge_state_status?: string | null
  conflicts?: boolean | null
  behind?: boolean | null
  draft?: boolean | null
}

/** `GET /cards` `workstreams[ws].change_gates[]`: the newest forge snapshot of one remote Change. */
export interface ChangeGateSnapshot {
  schema_version?: number | null
  repo?: string | null
  repo_slug?: string | null
  forge?: string | null
  forge_label?: string | null
  change_id?: number | null
  change_ref?: string | null
  url?: string | null
  state?: string | null
  head_sha?: string | null
  base_branch?: string | null
  ok?: boolean | null
  error_kind?: string | null
  has_required_checks?: boolean | null
  ci?: ChangeGateCi | null
  reviews?: ChangeGateReviews | null
  branch?: ChangeGateBranch | null
  blocker_category?: string | null
  ready_to_merge?: boolean | null
  checked_at?: string | null
  last_ok_at?: string | null
  source?: string | null
}

/** `POST /changes/{slug}/{change_id}/refresh-gate` body (200), or its `detail` (502). */
export interface RefreshGateResponse {
  ok?: boolean | null
  snapshot?: ChangeGateSnapshot | null
  head_sha_matches?: boolean | null
  error?: string | null
}

/** Arena summary row (`list_arena_summaries`). */
export interface ArenaSummary {
  arena_id?: string | null
  workstream?: string | null
  repo?: string | null
  title?: string | null
  target?: string | null
  status?: string | null
  winner?: string | null
  candidates?: JsonValue[] | null
  judge?: JsonValue | null
}

export interface CardsPayload {
  cards?: Card[] | null
  counts?: CardCounts | null
  workstreams?: Dict<WorkstreamMeta> | null
  arenas?: ArenaSummary[] | null
}

/** One compact delivery unit of a `GET /workstreams` summary (no cards). */
export interface CompactUnitSummary {
  key?: string | null
  kind?: string | null
  title?: string | null
  state?: string | null
  badge?: string | null
  tone?: string | null
  merged?: boolean | null
  is_complete?: boolean | null
}

/** One collapsed workstream of `GET /workstreams?session_id=<sid>` (no `cards[]`, no `report_path`). */
export interface WorkstreamSummary {
  workstream?: string | null
  display_name?: string | null
  /** Barrier-clean pre-PR topic shown instead of a slug that hides it; null when `display_name` is served. */
  fallback_name?: string | null
  repo?: string | null
  mode?: string | null
  read_only?: boolean | null
  report_exists?: boolean | null
  planned_units?: number | null
  max_retries?: number | null
  closed?: boolean | null
  closed_reason?: string | null
  merged_prs?: (number | MergedChange)[] | null
  card_count?: number | null
  running_count?: number | null
  can_archive?: boolean | null
  latest_activity_at?: number | null
  /** Earliest usable card `created_at` (epoch seconds); informational, the server already orders rows. */
  created_at?: number | null
  has_live_checks?: boolean | null
  state?: string | null
  human_turn?: boolean | null
  human_badge?: string | null
  unresolved_attention?: number | null
  attention_subtitle?: { text?: string | null; tone?: string | null } | null
  framing?: { define?: string | null; design?: string | null } | null
  shared_attention?: 'reject' | 'block' | 'inconclusive' | null
  has_stray_running?: boolean | null
  units?: CompactUnitSummary[] | null
  /** Completed rows only: whole wall-clock / summed active seconds (null when unknown or not completed). */
  completion_wall_seconds?: number | null
  completion_active_seconds?: number | null
}

/** Session-level counts of `GET /workstreams`. */
export interface WorkstreamsSummaryCounts {
  all?: number | null
  active?: number | null
  attention?: number | null
  done?: number | null
  unresolved_attention?: number | null
  total_cards?: number | null
}

/** `GET /workstreams?session_id=<sid>`: the sidebar's lightweight workstream-first poll. */
export interface WorkstreamsSummaryPayload {
  session_id?: string | null
  workstreams: WorkstreamSummary[]
  counts?: WorkstreamsSummaryCounts | null
}

// ---------------------------------------------------------------------------------------------
// Decision trail (`GET /trail`, `GET /trail/audit`, `POST /trail/decisions`)
// ---------------------------------------------------------------------------------------------

/** Decision Trail row importance (DESIGN.md §1.6): Attention, Key, or Routine. */
export type TrailImportance = 'attention' | 'key' | 'routine'

/** Free-form decision evidence (`evidence_json`). */
export type Evidence = Dict<JsonValue>

/** One `trail.db` decision row. */
export interface TrailDecision {
  id: string
  ts?: string | null
  /** Canonical workstream name (newer backends); `tenant` is its historical name. */
  workstream?: string | null
  tenant?: string | null
  repo_slug?: string | null
  phase?: string | null
  card_id?: string | null
  /** A `countersign_rejection` row's owner surface (`cli` / `human`); null in `governing_trail` otherwise. */
  actor?: string | null
  decision?: string | null
  /** A `countersign_rejection` row's path-free owner rationale (`governing_trail`: at most 500 chars). */
  why?: string | null
  /** `countersign_rejection`: `{change_id, repo, head_sha, verify_card_ids, panel_id}` (`countersign.ts`). */
  evidence?: Evidence | null
  result?: string | null
  supersedes_id?: string | null
  superseded_by?: string | null
  is_superseded?: boolean | null
}

export interface TrailPayload {
  decisions?: TrailDecision[] | null
  summary?: JsonObject | null
  filters?: JsonObject | null
  /** Opt-in human-readable workstream names keyed by workstream id. */
  workstream_names?: Dict<string> | null
}

/** One `trail --audit` finding. */
export interface AuditFinding {
  kind?: string | null
  decision_id?: string | null
  severity?: string | null
  detail?: string | null
}

export interface TrailAuditPayload {
  ok?: boolean | null
  findings?: AuditFinding[] | null
}

// ---------------------------------------------------------------------------------------------
// Repositories (`GET /repos`, `PATCH /repos/{slug}`, `POST /repos/{slug}/harness/audit`)
// ---------------------------------------------------------------------------------------------

/** Global defaults every repository inherits (`_repo_defaults`). */
export interface RepoDefaults {
  merge_policy?: string | null
  publish_policy?: string | null
  max_retries?: number | null
  design_provider?: string | null
  design_approval?: string | null
  default_rigor?: string | null
  /** CI pre-gate policy (`auto` | `always` | `never`); older backends omit it. */
  gate_verify_on_ci?: string | null
  /** Global merge method (`squash` | `merge` | `rebase`); null when invalid, older backends omit it. */
  merge_method?: string | null
}

/** Resolved provider/model for one phase (`resolve_all_phase_models`). */
export interface PhaseModel {
  provider?: string | null
  model?: string | null
  source?: string | null
}

/** Read-only `.factonio/` harness summary for a repository. */
export interface HarnessSummary {
  present?: boolean | null
  ok?: boolean | null
}

/** One registered repository (`_serialize_repo`). */
export interface Repo {
  slug: string
  repo?: string | null
  /** `github` | `gitlab` | `local`; null when the stored forge is invalid. */
  forge?: string | null
  /** Self-hosted forge `host[:port]`; null on the forge's default host. */
  host?: string | null
  /** The forge's repository web URL (null on the local forge). */
  url?: string | null
  path?: string | null
  default_branch?: string | null
  merge_policy?: string | null
  /** Per-repository merge method override; null or omitted when inherited. */
  merge_method?: string | null
  effective_merge_method?: string | null
  publish_policy?: string | null
  max_retries?: number | null
  design_provider?: string | null
  design_approval?: string | null
  effective_design_provider?: string | null
  effective_design_approval?: string | null
  resolved_design_provider?: string | null
  default_rigor?: string | null
  effective_default_rigor?: string | null
  gate_verify_on_ci?: string | null
  effective_gate_verify_on_ci?: string | null
  has_required_checks?: boolean | null
  models?: Dict<PhaseModel> | null
  harness?: HarnessSummary | null
  /** Per-repository generated-file rebuild argv (run without a shell); null or omitted when unset. */
  generated_rebuild_command?: string[] | null
}

export interface ReposPayload {
  repos?: Repo[] | null
  defaults?: RepoDefaults | null
}

/** The editable repository form: every field is the text the user typed. */
export interface RepoDraft {
  default_branch: string
  merge_policy: string
  merge_method: string
  publish_policy: string
  max_retries: string
  design_provider: string
  design_approval: string
  default_rigor: string
  gate_verify_on_ci: string
  generated_rebuild_command: string
}

export type RepoField = keyof RepoDraft

// ---------------------------------------------------------------------------------------------
// Models, metrics and history (`GET /models`, `GET /metrics`, `GET /metrics/history`)
// ---------------------------------------------------------------------------------------------

/** One verify-panel member (`resolve_verify_panel`). */
export interface PanelMember {
  label?: string | null
  vendor?: string | null
  provider?: string | null
  model?: string | null
}

export interface VerifyPanelConfig {
  members?: PanelMember[] | null
  duplicate_vendors?: string[] | null
  ready?: boolean | null
}

export interface ModelsPayload {
  models?: Dict<PhaseModel> | null
  cross_model_warning?: string | null
  verify_panel?: VerifyPanelConfig | null
  default_rigor?: string | null
}

/** `GET /metrics`: KPI aggregates (`metrics.kpi.compute_metrics`). */
export type MetricsPayload = JsonObject

/** One long-term metric snapshot (`trail.snapshots`). */
export type MetricSnapshot = JsonObject

export interface MetricsHistoryPayload {
  snapshots?: MetricSnapshot[] | null
  summary?: JsonObject | null
  filters?: JsonObject | null
}

// ---------------------------------------------------------------------------------------------
// Workstream report, archive and publish
// ---------------------------------------------------------------------------------------------

/** `GET /workstreams/{workstream}/report`. */
export interface ReportPayload {
  exists?: boolean | null
  content?: string | null
  truncated?: boolean | null
  redacted?: boolean | null
  size_bytes?: number | null
  updated_at?: string | null
}

/** `POST /publish-change` request body. */
export interface PublishRequest {
  card_id: string
  title?: string
  body?: string
  draft?: boolean
}

/** A REST failure as surfaced by `describeSaveError`. */
export interface ApiError {
  status: number | null
  detail: JsonValue | string
}

// --- group B ---
// View models derived by the pure core (`pure/trail.ts`, `pure/repos.ts`, `pure/publish.ts`,
// `pure/markdown.ts`). Inputs stay loose (`unknown` or optional wire fields); outputs are exact.

/** A REST failure as returned by `describeSaveError` (`status: null` for network errors). */
export interface SaveError {
  status: number | null
  detail: string
}

/** `validateRepoDraft`: one message per invalid field; empty when valid. */
export type RepoDraftErrors = Partial<Record<RepoField, string>>

/** A repository draft as typed or edited (values are untrusted until validated). */
export type LooseRepoDraft = { readonly [K in RepoField]?: unknown }

/** `parseRebuildCommand`: the argv (null clears the command) or why the text is invalid. */
export type RebuildCommandParse = { ok: true; argv: string[] | null } | { ok: false; error: string }

/** `rebuildCommandView`: the Registered Repositories `Rebuild` cell. */
export interface RebuildCellView {
  configured: boolean
  text: string
  title: string
}

/** `repoDraftChanges`: the PATCH body (changed fields only; `max_retries` as a number). */
export type RepoPatchBody = Partial<Record<RepoField, unknown>>

/** Read-only `.factonio/` harness badge (`summarizeHarnessBadge`). */
export interface HarnessBadgeView {
  state: 'ok' | 'error' | 'absent'
  key: string | null
  text: string
  title: string
  sr: string
}

/** `POST /repos/{slug}/harness/audit` drawer view model (`formatHarnessAudit`). */
export interface HarnessAuditView {
  severity: string
  tone: 'ok' | 'bad' | 'warn'
  mode: string
  classification: string
  classTone: string
  driftedFiles: string[]
  staleInvariants: string[]
  gateLoosening: string[]
  manifestErrors: string[]
  recommendations: string[]
  head: string | null
}

/** One decision evidence pill: `{ key, text, label?, tone?, href?, title }`. */
export interface EvidencePill {
  key: string
  text: string
  title: string
  label?: string
  tone?: string | undefined
  href?: string | null
}

/** Two or more consecutive routine rows folded into one summary chip. */
export interface TrailFold {
  kind: 'fold'
  key: string
  decision: string
  phase: string
  rows: TrailDecision[]
  count: number
  passed: number
  blocked: number
  other: number
  from: string
  to: string
}

export type TrailListItem = { kind: 'row'; d: TrailDecision } | TrailFold

/** One calendar-day group (sticky header) of folded rows. */
export interface TrailDayGroup {
  key: string
  label: string
  count: number
  items: TrailListItem[]
}

/** Supersession chain of a correction: priors (nearest original first) and ids not loaded. */
export interface SupersessionChainView {
  priors: TrailDecision[]
  missing: string[]
}

/** One barrier-scrubbed `trail --audit` finding. */
export interface AuditFindingView {
  kind: string
  label: string
  decisionId: string
  message: string
  severity: string | undefined
  decision: string | null
}

/** `summarizeTrailAudit` view model. */
export interface AuditSummary {
  available: boolean
  clean: boolean
  findings: AuditFindingView[]
  counts: (readonly [string, number])[]
  inspected: number | null
  ids: Set<string>
  byId: Map<string, AuditFindingView[]>
}

/** Log Human Decision / Supersede form state. */
export interface DecisionDraft {
  phase: string
  decision: string
  why: string
  result: string
  repo: string
  workstream: string
  card_id: string
  evidence: string
  confirm: boolean
}

/** A decision form as submitted (values are untrusted until validated). */
export type LooseDecisionDraft = { readonly [K in keyof DecisionDraft]?: unknown }

/** `validateDecisionDraft`: one message per invalid field (decision, why, phase, workstream, evidence). */
export type DecisionDraftErrors = Partial<Record<keyof DecisionDraft, string>>

/** `POST /trail/decisions` body (`actor` is never sent). */
export interface HumanDecisionBody {
  decision: string
  phase: unknown
  why: string
  confirmed: true
  result?: string
  repo?: string
  workstream?: string
  card_id?: string
  supersedes_id?: string
  evidence?: unknown
  idempotency_key?: string
}

/** Client-side Decision History filters. */
export interface TrailFilters {
  repo?: string | null | undefined
  workstream?: string | null | undefined
  phase?: string | null | undefined
  showSup?: boolean | null | undefined
  preset?: string | null | undefined
  q?: string | null | undefined
}

/** Safe Markdown inline token (never HTML; links are https only). */
export type InlineToken =
  | { type: 'text' | 'code' | 'strong' | 'em'; text: string }
  | { type: 'link'; text: string; href: string }

/** Safe Markdown block token. */
export type MarkdownBlock =
  | { type: 'heading'; level: number; text: string }
  | { type: 'paragraph' | 'quote'; text: string }
  | { type: 'code'; lang: string | null; text: string }
  | { type: 'list'; ordered: boolean; items: string[] }
  | { type: 'table'; head: string[]; rows: string[][] }
  | { type: 'rule' }

/** `GET /workstreams/{workstream}/report` view model. */
export type ReportView =
  | { exists: false }
  | { exists: true; content: string; truncated: boolean; redacted: boolean; sizeBytes: number; shownBytes: number; updated: string | null }

/** The barrier-scrubbed, verified local delivery target `publishEligibility` offers to publish. */
export interface PublishTarget {
  repo: string | null
  branch: string
  base_branch: string | null
  head_sha: string
  pr_title: string | null
  pr_body: string | null
}

/** A verification panel as consumed by `localVerification`. */
export interface PublishPanel {
  id?: string | null
  consensus?: string | null
  vendors?: unknown
  lanes: readonly unknown[]
}

/** Local verification of an unpublished branch (`localVerification`). */
export interface LocalVerification {
  verified: boolean
  mode: 'none' | 'standard' | 'panel'
  label: string
  reason: string
  lanes: Card[]
  panelId?: string | null | undefined
}

export type PublishEligibility =
  | { eligible: true; reason: null; target: PublishTarget; verification: LocalVerification }
  | { eligible: false; reason: string; target?: PublishTarget; verification?: LocalVerification }

/** A card the user can publish right now (the Publish button's payload). */
export type EligiblePublish = Extract<PublishEligibility, { eligible: true }>

/** The Publish PR confirmation form. */
export interface PublishForm {
  title?: unknown
  body?: unknown
  draft?: unknown
}

/** `POST /publish-change` body as built by `publishRequestBody`. */
export interface PublishRequestBody {
  repo: string | null
  branch: string
  expected_head_sha: string
  title: string
  draft: boolean
  confirmed: true
  body?: string
  base_branch?: string
  workstream?: string
  card_id?: string
}

// --- group D ---

/** `GET /metrics` pass/reject counters for one check kind (`verification.code` / `.behavior`). */
export interface KpiCheckStats {
  pass_rate?: number | null
  pass?: number | null
  reject?: number | null
}

/** `GET /metrics` duration stats for one phase (`phases[phase]`). */
export interface KpiPhaseStats {
  count?: number | null
  done?: number | null
  median_seconds?: number | null
  p90_seconds?: number | null
}

/**
 * `GET /metrics` (`metrics.kpi.compute_metrics`): the sections the Overview KPIs read. Once the
 * payload exists the KPI hints dereference `totals` / `verification` / `escapes` / `rework`
 * directly, so those sections are part of the contract; `verification_panels` is untrusted and
 * narrowed at runtime.
 */
export interface KpiMetrics {
  totals: { workstreams?: number | null; done?: number | null; running?: number | null; blocked?: number | null }
  verification: { code: KpiCheckStats; behavior: KpiCheckStats }
  escapes: { escape_rate?: number | null; count: number; verified_total?: number | null }
  rework: { avg_runs_per_build_card?: number | null; cards_with_rework?: number | null }
  verification_panels?: unknown
  phases?: Dict<KpiPhaseStats> | null
}

/** One `GET /metrics/history` snapshot: the fields the trend strip reads. */
export interface TrendSnapshot {
  ts?: string | null
  source?: string | null
  code_pass_rate?: number | null
  behavior_pass_rate?: number | null
  escape_rate?: number | null
  workstreams_total?: number | null
  cards_done?: number | null
}

export interface TrendSummary {
  snapshot_count?: number | null
  by_source?: Dict<number> | null
}

/** `GET /metrics/history` `{snapshots, summary}` (both normalised defensively by the UI). */
export interface TrendHistoryPayload {
  snapshots?: (TrendSnapshot | null)[] | null
  summary?: TrendSummary | null
}

/** One `verify_panel.entries` member as rendered by the Settings panel status. */
export interface VerifyPanelStatusEntry {
  label?: string | null
  vendor?: string | null
  index?: number | null
}

/** `GET /models` `verify_panel` (`config.validate_verify_panel`). */
export interface VerifyPanelStatusConfig {
  valid?: boolean | null
  entries?: (VerifyPanelStatusEntry | null)[] | null
  duplicate_vendors?: string[] | null
  advisories?: string[] | null
  distinct_vendor_count?: number | null
  warning?: string | null
  source?: string | null
}

/** `GET /models` as read by the Overview routing chip and the Settings page. */
export interface ModelsStatusPayload {
  models?: Dict<PhaseModel> | null
  cross_model_warning?: string | null
  verify_panel?: VerifyPanelStatusConfig | null
  default_rigor?: string | null
}

// --- group F ---

/**
 * `POST /publish-change` body exactly as `publishRequestBody` sends it (`dashboard/plugin_api.py`
 * `_PUBLISH_FIELDS`): the verified target plus the confirmed, edited title / body. Supersedes
 * `PublishRequest` above, which predates the verified-SHA contract.
 */
export interface PublishPrRequest {
  repo: string
  branch: string
  expected_head_sha: string
  title: string
  draft: boolean
  confirmed: true
  body?: string
  base_branch?: string
  workstream?: string
  card_id?: string
}

/** `POST /publish-change` response: the opened Change as read back from its forge. */
export interface PublishChangeResponse {
  change_id?: number | string | null
  url?: string | null
}

/** Status-pill card counts (`metrics.cards` `_empty_counts`: every bucket is always present). */
export interface StatusCounts {
  running: number
  blocked: number
  triage: number
  /** Additive (Unit 1): blocked + triage + unresolved reject/inconclusive verdicts; absent on older backends. */
  unresolved_attention?: number | null
}

/** `GET /status`: the status pill's summary. */
export interface StatusPayload {
  ok?: boolean | null
  repos_count?: number | null
  counts?: StatusCounts | null
  cross_model_warning?: string | null
}

// --- group A ---
// View models derived by `pure/workstreams.ts` (delivery units, flow, status tiles) and
// `pure/panels.ts` (verification panels, arenas, workstream mode). Inputs stay loose (cards
// may be missing or malformed at runtime and are guarded); outputs are exact.

/** One slot of an untrusted card list (`null` / `undefined` entries are skipped at runtime). */
export type LooseCard = Card | null | undefined

/** An untrusted card list (non-arrays read as empty where the pure core guards them). */
export type LooseCards = LooseCard[] | null | undefined

/** The two verify phases a delivery unit's flow chart and panel strip read. */
export type VerifyPhase = 'verify-code' | 'verify-behavior'

/** `activeVerifyLanes`: the governing lanes of each verify phase in one round. */
export type VerifyLanes = Record<VerifyPhase, Card[]>

/** One round of a delivery unit (`Round 1`, `Fix 1`, ...). */
export interface UnitRound {
  index: number
  label: string
  implCard: Card | null
  verifyCards: Card[]
  cards: Card[]
}

/** The Publish / Merged / Gate node of a unit's flow chart. */
export interface UnitGate {
  label: string
  state: string
}

/** The dashed fix-round return arc of a unit's flow chart. */
export interface UnitFixLoop {
  count: number
  max: number | null
  state: 'hidden' | 'muted' | 'active'
}

/** The Retry rail of a unit's pipeline: sent back by Code / Behavior Check or Mechanical Verification. */
export interface UnitRetry {
  n: number
  max: number | null
  state: UnitFixLoop['state']
  from: 'verify' | 'checks'
}

/** `computeUnitFlow`: Build -> Mechanical Verification -> Code Check | Behavior Check -> Gate node states. */
export interface UnitFlow {
  impl: string
  diff: string
  bb: string
  gate: UnitGate
  fixLoop: UnitFixLoop
  /** The Unit's Mechanical Verification status, or null when no receipt applies. */
  checks: string | null
  retry: UnitRetry | null
}

/** Wall-clock timing of a check: ISO start while running, final seconds once finished (null = unknown). */
export interface CheckTiming {
  startedAt: string | null
  durationS: number | null
}

/** One Mechanical Verification check group (`n` is a `passed/total` ratio when counted). */
export interface CheckGroup extends CheckTiming {
  state: string
  n: string | null
}

/** One public Harness / Formal hook of a Mechanical Verification run (no commands, paths or output). */
export interface CheckHook extends CheckTiming {
  name: string
  kind: string | null
  optional: boolean
  /** `pending` / `running` / `pass` / `fail`. */
  status: string
  timeoutS: number | null
}

/** `resolveUnitMechanicalVerification`: one Unit's scrubbed Mechanical Verification (`mechanical_verify`) view. */
export interface UnitChecks extends CheckTiming {
  status: string
  /** A live in-progress Mechanical Verification run (GET /cards `live: true`), not a completed receipt. */
  live: boolean
  fastPath: boolean
  blocked: boolean
  /** A local (non-CI) failure fact: failing Mechanical Checks or sub-checks (scripts, Doctor, read-only probes) or Gate Loosening. */
  localFailed: boolean
  harness: CheckGroup
  formal: CheckTiming & { state: string }
  ci: CheckGroup & { policy: string | null }
  hooks: readonly CheckHook[]
  lead: string | null
  reason: string | null
  decisionId: string | null
  /** The receipt's head commit, lower-cased hex (7-40 chars); null when absent or malformed. */
  headSha: string | null
}

/** One of the two local Mechanical Verification check groups (remote CI lives on the Merge Gate). */
export type CheckGroupKey = 'harness' | 'formal'

/** One structured row of the Mechanical Verification breakdown (`checkGroupRows`). */
export interface CheckGroupRow {
  key: CheckGroupKey
  label: string
  state: string
  value: string
  tone: string
  detail: string
  heldLead: string | null
  heldReason: string | null
}

/** The target a receipt is matched against (`resolveUnitMechanicalVerification` unit input). */
export interface UnitCheckTarget {
  kind?: unknown
  number?: unknown
  repo?: unknown
  branch?: unknown
  cards?: unknown
}

/** `resolveGateVerifyOnCi`: the repository's own CI pre-gate and the effective one (null = unknown). */
export interface CiPreGateView {
  value: string | null
  inherited: boolean
  effective: string | null
}

/** `resolveMergeMethod`: the repository's own merge method and the effective one (null = unknown). */
export interface MergeMethodView {
  value: string | null
  inherited: boolean
  effective: string | null
}

/** A delivery unit's headline status (`state` drives the lane's data-state). */
export interface UnitStatusView {
  state: string
  tone: string | undefined
  badge: string
  word: string
}

/** A delivery unit before its flow chart is derived (`computeUnitFlow` input). */
export interface UnitCore extends UnitStatusView {
  key: string
  kind: string
  number: number | null
  repo: string
  url: string | null
  branch: string | null
  title: string
  cards: Card[]
  visible: Card[]
  rounds: UnitRound[]
  fixRounds: number
  maxFixRounds: number | null
  merged: boolean
  /** An owner countersign covers the current round's rejected / inconclusive checks (`countersignCoverage`). */
  countersigned: boolean
  /** That covering `countersign_rejection` row, else null. */
  countersign: TrailDecision | null
  publishReady: boolean
  publishIds: string[]
  panelHold: string | null
  activePanelIds: string[]
  checks: UnitChecks | null
  isComplete: boolean
  firstAt: Card | undefined
}

/** One delivery unit of a workstream (`partitionWorkstreamUnits` units). */
export interface Unit extends UnitCore {
  flow: UnitFlow
  /** The live Merge Gate of an open remote Change (PR / MR); null / absent for local, pre-Change and merged units. */
  mergeGate?: UnitMergeGate | null
  /** The status before any Merge Gate hold, so a refreshed gate re-derives the badge (`withUnitGate`). */
  preGate?: UnitStatusView & { isComplete: boolean }
}

/** One Merge Gate condition (`CI` / `Reviews` / `Branch`) as a card cell and a breakdown row. */
export interface GateCell {
  key: 'ci' | 'reviews' | 'branch'
  label: string
  /** `pass` / `fail` / `running` / `pending` / `none` / `outdated` / `unknown` / `warn` / `unchecked`. */
  state: string
  value: string
  /** The breakdown row value (`2 of 7 failed`). */
  detail: string
  sub: string | null
  durationS: number | null
}

/** One barrier-safe, read-only CI check row (no URL, no log). */
export interface GateCheckRow {
  name: string
  status: string
  optional: boolean
  durationS: number | null
}

/** `resolveUnitMergeGate`: the live Merge Gate card of an open remote Change, pinned to the Unit's head. */
export interface UnitMergeGate {
  forge: string | null
  forgeLabel: string
  /** Adapter change ref (`#N` / `!N`). */
  changeRef: string
  url: string | null
  /** The refresh route's repository slug and change number. */
  repoSlug: string | null
  changeId: number
  /** The Unit's full head SHA, lower-cased; null when unknown. */
  head: string | null
  /** Newest Build card start (epoch seconds): the Build generation a refresh is pinned to. */
  buildAt: number | null
  pill: string
  tone: string
  ci: GateCell
  reviews: GateCell
  branch: GateCell
  /** Sorted check rows of the current head only (cleared when Outdated / Unknown). */
  checks: GateCheckRow[]
  truncated: boolean
  unreachable: boolean
  checkedAt: string | null
  lastOkAt: string | null
  /** The pinned snapshot drives the cells (false: no snapshot yet or a receipt fallback). */
  snapshot: boolean
}

/** The loose unit shape `computeUnitFlow` accepts (tests pass partial units). */
export interface UnitFlowInput {
  cards?: LooseCard[] | null
  rounds?: UnitRound[] | null
  kind?: string | null
  publishReady?: boolean | null
  isComplete?: boolean | null
  countersign?: TrailDecision | null
}

/** One PR chip in the Initiative header. */
export interface UnitPrChip {
  key: string
  number: number | null
  repo: string
  url: string | null
  state: string
  fixRounds: number
  words: string
}

/** Define / Design framing steps of a workstream. */
export interface FramingSteps {
  define: string | null
  design: string | null
}

/** One part of a workstream's unit summary line. */
export interface UnitSummaryPart {
  text: string
  tone?: string | undefined
}

/** `partitionWorkstreamUnits`: shared framing cards plus delivery units of one workstream. */
export interface WorkstreamUnits {
  sharedCards: Card[]
  sharedVisible: Card[]
  framing: FramingSteps
  units: Unit[]
  prs: UnitPrChip[]
  summary: UnitSummaryPart[]
  summaryText: string
  maxFixRounds: number | null
}

/** One visible workstream (`groupWorkstreams`). */
export interface WorkstreamGroup {
  workstream: string
  wsCards: Card[]
  visible: Card[]
  state: string
  name: { repo: string | null; slug: string }
}

/** A card callout (blocked / triage / rejected / error). */
export interface CardCallout {
  tone: string
  kind: string
  text: string | null
}

/** An arena candidate / judge tag on a card row. */
export interface CardArenaTagView {
  text: string
  title: string
}

/** The verdict bucket of one panel lane. */
export type PanelBucket = 'pass' | 'reject' | 'inconclusive'

/** One vendor lane of a verification panel. */
export interface PanelLane {
  cardId: string
  vendor: string
  model: string
  phase: string | null | undefined
  status: string | null | undefined
  verdict: string | null
  bucket: PanelBucket | null
  summary: string | null
  /** The lane's timer seconds (`active ?? elapsed`); null when unavailable or the lane has not started. */
  durationSeconds: number | null
  activeDurationSeconds: number | null
  elapsedSeconds: number | null
  startedAt: number | null
}

/** `{ lead, quote }` dissent line of a disagreeing panel. */
export interface PanelDissent {
  lead: string
  quote: string | null
}

/** One verification panel of a workstream (`computeWorkstreamPanels`). */
export interface WorkstreamPanel {
  id: string
  consensus: string
  recorded: string | null
  lanes: PanelLane[]
  decided: number
  vendors: string[]
  hasDisagreement: boolean
  dissent: PanelDissent | null
  missingLaneIds: string[]
  expectedLaneCount: number | null
  reason: string | null
  createdAt: number
}

/** `panelReadiness`: GET /models verify_panel readiness. */
export interface PanelReadiness {
  state: 'ready' | 'incomplete' | 'unconfigured'
  tone: string
  text: string
}

/** `workstreamMode`: mode, read-only flag and investigation report of one workstream. */
export interface WorkstreamMode {
  mode: string | null
  readOnly: boolean
  reportName: string | null
  reportExists: boolean
}

/** One arena candidate (barrier-scrubbed). */
export interface ArenaCandidate {
  slot: string | null
  vendor: string | null
  model: string | null
  task_id: string | null
  status: string | null
  artifact_ready: boolean | null
}

/** An arena's judge (barrier-scrubbed). */
export interface ArenaJudge {
  task_id: string | null
  status: string | null
  vendor: string | null
  model: string | null
  cross_vendor: boolean | null
}

/** One arena of a workstream (`computeWorkstreamArenas`). */
export interface WorkstreamArena {
  arena_id: string
  workstream: string
  title: string | null
  target: string | null
  status: string | null
  legacy: boolean
  created_at: number | null
  candidates: ArenaCandidate[]
  judge: ArenaJudge | null
  advisories: string[]
}
