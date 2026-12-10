// Settings → Plugins → Factonio landing page, the /factonio page shell (Inbox · Workstreams · Insights ·
// Ledger · Repositories & policy, landing on Inbox), its governance alert bar and model
// routing chip, the status-bar Beacon, the `::your-turn` Mark Done flow and tri-state (`inconclusive`) verdicts. Pure derivations that are
// not already pinned in pure/*.test.ts are pinned here too.
import { afterEach, beforeEach, describe, expect, test } from 'bun:test'
import type { PluginContribution, UseQueryOptions } from '@hermes/plugin-sdk'
import type { HostNode, Mounted, QueryAnswer, QueryResult } from './harness'
import {
  Hooks, byAttr, env, expand, expandDisclosures, find, findAll, fire, get, hasCls, isCardNode, keydown, makeEvent, mountArea, mountPage,
  mountPane, must, normText, patchHost, registerPlugin, revealCard, selectStage, text, tick,
} from './harness'
import { formatDecisionCountMeta } from '../pure/decisions'
import { STYLES } from '../styles/styles'
import { hasCustomModelSource, panelMemberVendorPill, resolvePageTab, statusPillSummary } from '../pure/formatters'

type Rec = Record<string, unknown>
type Opts = UseQueryOptions<unknown>

// --- fixtures ----------------------------------------------------------------------------------

const PHASES = ['define', 'design', 'build', 'verify', 'watchdog', 'summary']
const DISPLAY: Record<string, string> = { build: 'build' }
const auxRoute = (phase: string) => `/settings?tab=config:model&aux=factonio_${phase}`
const SETTINGS_ROUTE = '/settings?tab=plugins&plugin=factonio'
const WARNING = 'Verification uses the same model as Implementation!'

const MODELS = {
  models: {
    define: { provider: 'anthropic', model: 'claude-x', source: 'auxiliary.factonio_define' },
    design: { provider: 'anthropic', model: 'claude-design-m', source: 'auxiliary.factonio_design' },
    build: { provider: 'openai', model: 'gpt-y', source: 'auxiliary.factonio_build' },
    verify: { provider: '', model: 'solo-model', source: 'auxiliary.factonio_verify' },
    watchdog: {},
  },
  cross_model_warning: WARNING,
}
const PANEL_OK = { entries: [{ label: 'openai/gpt-5.4', vendor: 'openai', index: 0 }, { label: 'google/gemini-3-pro', vendor: 'google', index: 1 }], vendors: ['openai', 'google'], distinct_vendor_count: 2, duplicate_vendors: [], unknown_vendor_models: [], valid: true, warning: null, source: 'settings.verify_panel', advisories: [] }
const PANEL_BAD = { entries: [{ label: 'openai/gpt-5.4', vendor: 'openai', index: 0 }, { label: 'openai/o4-mini', vendor: 'openai', index: 1 }, { label: 'mystery-model', vendor: null, index: 2 }], vendors: ['openai'], distinct_vendor_count: 1, duplicate_vendors: ['openai'], unknown_vendor_models: ['mystery-model'], valid: false, warning: 'rigor=high verify panel collapses to a single vendor family (openai).', source: 'auxiliary.factonio_verify_panel', advisories: ['Ignored 1 malformed panel entry.'] }
const PANEL_NONE = { entries: [], vendors: [], distinct_vendor_count: 0, duplicate_vendors: [], unknown_vendor_models: [], valid: false, warning: 'rigor=high requires a verification panel of at least 2 models from distinct vendor families, but no verify_panel is configured.', source: 'unset', advisories: [] }
const MODELS_OK = { ...MODELS, verify_panel: PANEL_OK, default_rigor: 'standard' }

const PAGE_METRICS = {
  range: '30d', workstream: null,
  totals: { cards: 9, done: 7, running: 1, blocked: 1, triage: 0, workstreams: 3 },
  phases: { define: { count: 18, done: 18, median_seconds: 370, p90_seconds: 842 }, build: { count: 7, done: 6, median_seconds: 600, p90_seconds: 900 } },
  verification: { code: { pass: 4, reject: 1, inconclusive: 0, pass_rate: 0.8 }, behavior: { pass: 3, reject: 1, inconclusive: 1, pass_rate: 0.6 } },
  rework: { avg_runs_per_build_card: 1.2, cards_with_rework: 1, first_pass_rate: 0.8 },
  escapes: { count: 1, verified_total: 20, escape_rate: 0.05 },
}

const REPO_DEFAULTS = { merge_policy: 'auto', publish_policy: 'ask', max_retries: 3, design_provider: 'hermes', design_approval: 'ask' }
const REPOS_DATA = {
  repos: [
    { slug: 'omnim-ai-factonio', repo: 'omnim-ai/factonio', forge: 'github', host: null, url: 'https://github.com/omnim-ai/factonio', path: '/home/tozes/dev/factonio', default_branch: 'main', merge_policy: 'auto', publish_policy: 'auto', max_retries: 3, design_provider: null, design_approval: null, effective_design_provider: 'hermes', effective_design_approval: 'ask', resolved_design_provider: 'hermes', has_required_checks: false, models: {}, generated_rebuild_command: null },
    { slug: 'acme-api', repo: 'acme/api', forge: 'github', host: null, url: 'https://github.com/acme/api', path: '/home/tozes/workspace/projects/acme-web-dashboard', default_branch: 'develop', merge_policy: 'ask', publish_policy: 'ask', max_retries: 5, design_provider: 'hermes', design_approval: 'auto', effective_design_provider: 'hermes', effective_design_approval: 'auto', resolved_design_provider: 'hermes', has_required_checks: true, models: {}, generated_rebuild_command: ['bun', 'run', 'build:desktop'] },
  ],
  defaults: REPO_DEFAULTS,
}

const W2 = 'omnim-ai-factonio-wave-2-watchdog-liveness'
const ACME_T = 'acme-api-i42'
const dec = (o: Rec): Rec => ({ workstream: W2, repo_slug: 'omnim-ai-factonio', supersedes_id: null, superseded_by: [], is_superseded: false, evidence: {}, ...o })
const TRAIL = [
  dec({ id: 'd_f012c8a47b99', ts: '2026-11-25T16:40:00.000000Z', phase: 'merge', card_id: 't_bcf5502a', actor: 'orchestrator', decision: 'pr_merged', why: 'Squash-merged PR #12 after GraphQL readback confirmed all four gate tiers green.', evidence: { pr_number: 12, head_sha: '5d178304', tests_passed: 114 }, result: 'merged' }),
  dec({ id: 'd_c4f08e2a91b7', ts: '2026-11-25T16:12:00.000000Z', phase: 'verify', card_id: 't_bcf5502a', actor: 'orchestrator', decision: 'verify_carryover', why: 'Reused the prior verify-diff pass after git patch-id matched the unchanged hunks.', evidence: { pr_number: 12, head_sha: '5d178304', patch_id: '91e4f0a2c7b1' }, result: 'pass', supersedes_id: 'd_9a1e4c0b2f31' }),
  dec({ id: 'd_9a1e4c0b2f31', ts: '2026-11-25T15:41:00.000000Z', phase: 'verify', card_id: 't_bcf5502a', actor: 'orchestrator', decision: 'change_gate_wait', why: 'Held the PR gate: e2e-linux failed once on a known-flaky timeout.', evidence: { pr_number: 12, head_sha: '5d178304', failing_check: 'e2e-linux' }, result: 'inconclusive', superseded_by: ['d_c4f08e2a91b7'], is_superseded: true }),
  dec({ id: 'd_11aa82b90c3e', ts: '2026-11-25T15:02:00.000000Z', workstream: ACME_T, repo_slug: 'acme-api', phase: 'implement', card_id: 't_77d0e3a1', actor: 'worker', decision: 'spawn_implement', why: 'Spawned the implement worker for issue #42.', evidence: { card_id: 't_77d0e3a1', pr_number: 7 }, result: 'spawned' }),
  dec({ id: 'd_6f19b3d28e45', ts: '2026-11-25T14:38:00.000000Z', phase: 'design', card_id: 't_8bee4979', actor: 'human', decision: 'design_approved', why: 'Approved the Decision Trail UI.', evidence: { card_id: 't_8bee4979', design_provider: 'claude-design' }, result: 'approved' }),
  dec({ id: 'd_4b81e2c0a119', ts: '2026-11-25T14:05:00.123456Z', phase: 'define', card_id: 't_5a2c91e0', actor: 'worker', decision: 'attack_the_premise_pivot', why: 'Pivoted to a dedicated append-only trail.db.', evidence: { card_id: 't_5a2c91e0' }, result: 'pivot' }),
]
const TRAIL_DATA = {
  decisions: TRAIL,
  summary: { total: 6, active: 5, superseded: 1, by_phase: {}, by_actor: {}, by_workstream: { [W2]: 5, [ACME_T]: 1 }, latest_ts: '2026-11-25T16:40:00.000000Z' },
  filters: { workstream: null, repo: null, phase: null, card_id: null, limit: 200 },
}
const AUDIT_CLEAN = { ok: true, clean: true, inspected: 8, active_inspected: 7, counts: {}, findings: [], filters: {} }
const AUDIT_FINDINGS = {
  ok: true, clean: false, inspected: 8, active_inspected: 7, counts: { gate_loosening: 1, missing_evidence: 1, weak_evidence: 1 }, filters: {},
  findings: [
    { kind: 'gate_loosening', decision_id: 'd_f012c8a47b99', severity: 'high', message: 'A required hook was removed without a human countersign.' },
    { kind: 'missing_evidence', decision_id: 'd_9a1e4c0b2f31', message: 'change_gate_wait carries no head_sha proof.' },
    { kind: 'weak_evidence', decision_id: 'd_6f19b3d28e45', message: 'Evidence is thin.' },
    { kind: 'unknown_kind', decision_id: 'd_4b81e2c0a119', message: 'dropped' },
  ],
}

const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const LOADING: QueryResult = { data: undefined, isLoading: true, isError: false }
const ERRORED: QueryResult = { data: undefined, isLoading: false, isError: true }
const isAudit = (o: Opts) => o.queryKey[2] === 'audit'
const routeTrail = (audit: unknown): QueryAnswer => (o: Opts) => ok(isAudit(o) ? audit : TRAIL_DATA)

/** Page queries: `/models`, `/metrics`, `/repos` and the routed `/trail` (+ audit) answers. */
function pageEnv(models: QueryResult = ok(MODELS_OK), trail: QueryAnswer = routeTrail(AUDIT_FINDINGS)): void {
  env.queryData = { models, metrics: ok(PAGE_METRICS), repos: ok(REPOS_DATA), trail }
}

// --- readers -----------------------------------------------------------------------------------

const cls = (n: unknown): string => String((n as HostNode).props['className'] ?? '')
const kids = (n: HostNode): HostNode[] => [n.props['children']].flat(2).filter((c): c is HostNode => typeof c === 'object' && c !== null)
const activeTab = (tree: unknown): unknown => find(tree, byAttr('role', 'tabpanel'))?.node.props['data-tab'] ?? null
const firstButtonAction = (n: HostNode): unknown => find(n, x => x.type === 'button')?.node.props['data-action'] ?? null

function readGovRow(n: HostNode) {
  const chips = findAll(n, hasCls('fc-gov-chip')).map(c => c.node)
  return {
    kind: n.props['data-kind'], text: normText(n), chips: chips.map(c => normText(c)),
    chipTones: chips.map(c => [c.props['data-kind'], c.props['data-tone']]), action: firstButtonAction(n),
  }
}

function readGov(tree: unknown) {
  const gov = find(tree, hasCls('fc-gov'))
  return gov === null ? null : findAll(gov.node, hasCls('fc-gov-row')).map(h => readGovRow(h.node))
}
const govKinds = (tree: unknown) => must(readGov(tree), 'governance bar').map(g => g.kind)

const tabsOf = (tree: unknown) => findAll(get(tree, byAttr('role', 'tablist')), byAttr('role', 'tab')).map(h => ({
  tab: h.node.props['data-tab'], selected: h.node.props['aria-selected'], tabIndex: h.node.props['tabIndex'],
  controls: h.node.props['aria-controls'], id: h.node.props['id'], text: normText(h.node),
}))
const panelsOf = (tree: unknown) => findAll(tree, byAttr('role', 'tabpanel')).map(h => ({ tab: h.node.props['data-tab'], id: h.node.props['id'], labelledBy: h.node.props['aria-labelledby'] }))
const hasTrail = (tree: unknown) => find(tree, n => n.type === 'section' && n.props['aria-labelledby'] === 'fc-trail-h') !== null
const hasRepos = (tree: unknown) => find(tree, n => n.type === 'table' && cls(n).includes('fc-repos')) !== null

function readTabhead(tree: unknown) {
  const head = find(tree, hasCls('fc-tabhead'))
  if (head === null) return null
  const ranges = findAll(head.node, n => Boolean(n.props['data-range'])).map(h => [h.node.props['data-range'], h.node.props['aria-pressed']])
  return { title: normText(get(head.node, n => n.type === 'h2')), ranges }
}

function readRoute(tree: unknown) {
  const route = get(tree, hasCls('fc-route'), 'model routing chip')
  const pill = find(route, hasCls('fc-pillx'))
  return {
    state: route.props['data-state'], text: normText(route),
    pill: pill === null ? null : { tone: pill.node.props['data-tone'], text: normText(pill.node) },
    actions: findAll(route, n => n.type === 'button').map(b => b.node.props['data-action']),
  }
}

function readAudit(tree: unknown) {
  const box = get(tree, hasCls('fc-dh-audit'), 'audit banner')
  return {
    expanded: get(box, byAttr('data-action', 'toggle-audit')).props['aria-expanded'],
    items: findAll(box, hasCls('fc-dh-audit-item')).map(h => h.node.props['data-id']),
  }
}

/** Click every button in render order and record the navigation each one triggered. */
function clickAll(tree: unknown): { label: string; navigated: string[] }[] {
  return findAll(tree, n => n.type === 'button').map(h => {
    env.navigations.length = 0
    const onClick = h.node.props['onClick']
    if (typeof onClick === 'function') (onClick as (e: unknown) => unknown)(makeEvent())
    return { label: text(h.node).trim(), navigated: [...env.navigations] }
  })
}

function modelRows(tree: unknown) {
  const tbody = get(get(tree, hasCls('fc-models')), n => n.type === 'tbody')
  return findAll(tbody, n => n.type === 'tr').map(h => {
    const [ph, model] = kids(h.node)
    const btn = get(h.node, n => n.type === 'button')
    return { key: h.node.key, phase: text(ph).trim(), source: model?.props['title'], title: btn.props['title'], aria: btn.props['aria-label'] }
  })
}

function readSettings(tree: unknown) {
  const root = get(tree, hasCls('fc-settings'))
  const tbl = get(root, hasCls('fc-models'))
  const vp = find(root, n => cls(n).startsWith('fc-card fc-vp'))
  return {
    order: kids(root).map(c => cls(c) || c.type),
    text: normText(root),
    buttons: findAll(root, n => n.type === 'button').map(b => normText(b.node)),
    gov: findAll(root, hasCls('fc-gov-row')).map(h => ({ text: normText(h.node), buttons: findAll(h.node, n => n.type === 'button').length })),
    headers: findAll(tbl, n => n.type === 'th').map(h => normText(h.node)),
    sourceCol: tbl.props['data-source-col'],
    titles: findAll(get(tbl, n => n.type === 'tbody'), n => n.type === 'tr').map(h => kids(h.node)[1]?.props['title']),
    members: vp === null ? null : findAll(vp.node, hasCls('fc-vp-member')).map(h => readMember(h.node)),
  }
}

function readMember(n: HostNode) {
  const v = find(n, hasCls('fc-vendor'))
  return [normText(get(n, hasCls('fc-mono'))), v === null ? null : normText(v.node), v === null ? null : v.node.props['data-dup']]
}

// --- mounts ------------------------------------------------------------------------------------

const STATES: Record<string, QueryResult> = {
  full: ok(MODELS),
  noWarn: ok({ models: MODELS.models, cross_model_warning: null }),
  loading: LOADING,
  error: ERRORED,
}

function settingsTree(models: QueryResult): unknown {
  env.queryData = { models }
  return mountArea('settings').render()
}

function dashboardTree(models: QueryResult): unknown {
  env.queryData = { models }
  return mountPage('overview').render()
}

function withLocation<T>(hash: string, fn: () => T): T {
  const prev = Object.getOwnPropertyDescriptor(globalThis, 'location')
  Object.defineProperty(globalThis, 'location', { value: { hash, search: '' }, configurable: true, writable: true })
  try {
    return fn()
  } finally {
    if (prev === undefined) Reflect.deleteProperty(globalThis, 'location')
    else Object.defineProperty(globalThis, 'location', prev)
  }
}

/** Render a page mount twice under `hash` so routed effects settle. */
const renderAt = (m: Mounted, hash: string): unknown => withLocation(hash, () => { m.render(); return m.render() })

beforeEach(() => {
  env.navigations.length = 0
  env.notifications.length = 0
})
afterEach(() => {
  env.queryData = {}
  env.navigations.length = 0
  env.notifications.length = 0
})

// --- registration ------------------------------------------------------------------------------

describe('plugin registration', () => {
  test('registers one Settings page and every contribution on a modern host', () => {
    const pages: PluginContribution[] = []
    const items: PluginContribution[] = []
    registerPlugin({ ctx: { registerMany: (xs: PluginContribution[]) => { items.push(...xs) }, registerSettingsPage: (p: PluginContribution) => { pages.push(p) } } })
    expect(pages).toHaveLength(1)
    const page = must(pages[0])
    expect([page.id, page.title, (page as unknown as Rec)['icon'], typeof page.render]).toEqual(['settings', 'Factonio', 'circuit-board', 'function'])
    // No manual Agent settings duplicate: the host folds config_schema underneath.
    expect(Object.keys(page)).not.toContain('children')
    const ids = items.map(r => r.id)
    for (const id of ['page', 'nav', 'open', 'pane', 'status-pill', 'your-turn']) expect(ids).toContain(id)
  })

  test('an older host without registerSettingsPage still registers the page', () => {
    let regs: PluginContribution[] = []
    expect(() => { regs = registerPlugin({ ctx: { registerSettingsPage: undefined } }).regs }).not.toThrow()
    const ids = regs.map(r => r.id)
    expect(ids).toContain('page')
    expect(ids).not.toContain('settings')
  })

  test('statusPillSummary is a public export of the plugin entry', async () => {
    const mod = (await import('../index')) as Rec
    expect(mod['statusPillSummary']).toBe(statusPillSummary)
  })
})

// --- settings page -----------------------------------------------------------------------------

describe('Settings → Plugins → Factonio page', () => {
  test('renders the Auxiliary Models note, resolved phase models and the cross-model warning', () => {
    const t = text(settingsTree(STATES['full'] ?? LOADING))
    expect(t).toContain('Auxiliary Models ↗')
    expect(t).toContain('Phase models for Define, Design, Build, Verify, Watchdog, and Summary (opt-in) are configured in')
    // The opt-in Summary slot never falls back to the profile default: unset reads Off.
    expect(t).toContain('Off (not configured)')
    for (const phase of PHASES) expect(t).toContain(DISPLAY[phase] ?? phase)
    for (const s of ['anthropic/claude-x', 'openai/gpt-y', 'solo-model', '(profile default)', WARNING]) expect(t).toContain(s)
    // Standard sources (auxiliary.factonio_<phase>, profile:*, unset) move into the model-cell tooltip.
    expect(t).not.toContain('auxiliary.factonio_define')
    expect(text(settingsTree(ok({ models: MODELS.models, cross_model_warning: null })))).not.toContain('Verification uses the same model')
  })

  test('the phase models table says build and routes to the factonio_build slot in every state', () => {
    for (const [state, models] of Object.entries(STATES)) {
      const tree = settingsTree(models)
      const rows = modelRows(tree)
      expect([state, rows.map(r => r.key)]).toEqual([state, PHASES])
      expect(rows.map(r => r.phase)).toEqual(['define', 'design', 'build', 'verify', 'watchdog', 'summary'])
      const b = must(rows[2])
      expect([b.title, b.aria]).toEqual(['Configure the build phase model in Auxiliary Models', 'Configure build model'])
      expect(`${String(b.title)}${String(b.aria)}`).not.toContain('implement')
      expect(clickAll(tree).map(c => c.navigated)).toContainEqual(['/settings?tab=config:model&aux=factonio_build'])
    }
    expect(modelRows(settingsTree(ok(MODELS)))[2]?.source).toBe('auxiliary.factonio_build')
    // An existing user's historical `auxiliary.factonio_implement` route still reads as standard (no Source column).
    const legacy = readSettings(settingsTree(ok({ ...MODELS_OK, models: { ...MODELS.models, build: { provider: 'openai', model: 'gpt-y', source: 'auxiliary.factonio_implement' } } })))
    expect([legacy.sourceCol, legacy.titles[2]]).toEqual(['false', 'auxiliary.factonio_implement'])
  })

  test('the /models query polls every 30s with a query function', () => {
    const seen: Opts[] = []
    env.queryData = { models: (o: Opts) => { seen.push(o); return ok(MODELS) } }
    mountArea('settings').render()
    const q = must(seen[0])
    expect([q.queryKey, q.refetchInterval, typeof q.queryFn]).toEqual([['factonio', 'models'], 30000, 'function'])
  })

  test('deep links: the note opens Auxiliary Models, then one Configure link per phase', () => {
    for (const [state, models] of Object.entries(STATES)) {
      const clicks = clickAll(settingsTree(models))
      // No duplicate top "Configure phase models" button.
      expect([state, clicks.filter(c => c.label === 'Configure phase models')]).toEqual([state, []])
      expect(clicks[0]).toEqual({ label: 'Auxiliary Models ↗', navigated: [auxRoute('define')] })
      const configure = clicks.slice(1).filter(c => c.label !== 'Retry')
      expect(configure.flatMap(c => c.navigated)).toEqual(PHASES.map(auxRoute))
      expect(new Set(configure.map(c => c.label))).toEqual(new Set(['Configure ↗']))
    }
  })

  test('loading and error states degrade to defaults', () => {
    for (const models of [LOADING, ERRORED]) {
      const t = text(settingsTree(models))
      expect(t).toContain('Auxiliary Models')
      for (const phase of PHASES) expect(t).toContain(DISPLAY[phase] ?? phase)
      expect(t).toContain('(profile default)')
    }
    expect(text(settingsTree(ERRORED))).toContain('Could not load')
  })

  test('unified Verification Panel status above a decluttered phase models table', () => {
    const alias = { ...PANEL_OK, entries: [...PANEL_OK.entries, { label: 'openrouter/claude-opus', vendor: 'anthropic', index: 2 }] }
    const std = readSettings(settingsTree(ok({ ...MODELS_OK, verify_panel: alias })))
    expect(std.order).toEqual(['fc-aux-note', 'fc-gov-row', 'fc-card fc-vp', 'fc-table fc-models'])
    expect(std.buttons).toEqual(['Auxiliary Models ↗', ...Array<string>(6).fill('Configure ↗')])
    expect(std.gov).toEqual([{ text: `Same vendor ${WARNING}`, buttons: 0 }])
    expect([std.headers, std.sourceCol]).toEqual([['Phase', 'Provider / Model', 'Configure'], 'false'])
    expect(std.titles).toEqual(['auxiliary.factonio_define', 'auxiliary.factonio_design', 'auxiliary.factonio_build', 'auxiliary.factonio_verify', 'profile default', 'off'])
    // Redundant vendor pills are stripped; routed aliases keep a subtle pill.
    expect(std.members).toEqual([['openai/gpt-5.4', null, null], ['google/gemini-3-pro', null, null], ['openrouter/claude-opus', 'anthropic', 'false']])
    const bad = readSettings(settingsTree(ok({ ...MODELS_OK, verify_panel: PANEL_BAD })))
    expect(bad.members).toEqual([['openai/gpt-5.4', 'openai · dup', 'true'], ['openai/o4-mini', 'openai · dup', 'true'], ['mystery-model', 'unknown', 'true']])
    const custom = readSettings(settingsTree(ok({ ...MODELS_OK, models: { ...MODELS.models, build: { provider: 'openai', model: 'gpt-y', source: 'repo:omnim-ai/factonio' } } })))
    expect([custom.headers, custom.sourceCol]).toEqual([['Phase', 'Provider / Model', 'Source', 'Configure'], 'true'])
    expect(custom.text).toContain('repo:omnim-ai/factonio')
    const err = readSettings(settingsTree(ERRORED))
    expect(err.order).toEqual(['fc-aux-note', 'fc-alert', 'fc-table fc-models'])
    expect(err.buttons.slice(0, 2)).toEqual(['Auxiliary Models ↗', 'Retry'])
  })
})

// --- /factonio dashboard: models -----------------------------------------------------------------

describe('/factonio Overview model routing', () => {
  test('deep links to Factonio settings and Auxiliary models, never a phase table', () => {
    for (const [state, models] of Object.entries(STATES)) {
      const tree = dashboardTree(models)
      expect([state, text(tree).includes('Phase Model Configuration')]).toEqual([state, false])
      const clicks = clickAll(tree)
      expect(clicks.filter(c => c.label === 'Configure' || c.label === 'Configure phase models')).toEqual([])
      const flat = clicks.flatMap(c => c.navigated)
      expect(flat).toContain(SETTINGS_ROUTE)
      expect(flat).toContain(auxRoute('define'))
    }
  })

  test('the cross-model warning shows only when /models reports one', () => {
    expect(text(dashboardTree(ok(MODELS)))).toContain('Verification uses the same model')
    expect(text(dashboardTree(ok({ models: MODELS.models, cross_model_warning: null })))).not.toContain('Verification uses the same model')
  })

  test('the routing chip reads every /models state', () => {
    const expected: Record<string, string> = { full: 'Model routing Rigor invalid', noWarn: 'Model routing Rigor invalid', loading: 'Checking model routing…', error: 'Couldn’t read /models.' }
    for (const [state, needle] of Object.entries(expected)) {
      const t = normText(dashboardTree(STATES[state] ?? LOADING))
      for (const s of [needle, 'Factonio settings', 'Auxiliary models']) expect([state, t]).toEqual([state, expect.stringContaining(s)])
      // The full per-phase table lives only in Settings → Plugins → Factonio.
      expect(t).not.toContain('anthropic/claude-x')
      expect(t).not.toContain('Hermes Auxiliary Models')
    }
  })

  test('chip states: ready, incomplete, unconfigured, loading and error', () => {
    const chip = (models: QueryResult) => { pageEnv(models); return readRoute(mountPage('overview').render()) }
    const ready = chip(ok(MODELS_OK))
    expect(ready.text).toBe('Model routing Rigor standard Verification Panel Ready · 2 vendors Factonio settings Auxiliary models')
    expect(ready.pill).toEqual({ tone: 'ok', text: 'Ready · 2 vendors' })
    expect(ready.actions).toEqual(['open-settings', 'open-aux-models'])
    const incomplete = chip(ok({ ...MODELS_OK, verify_panel: PANEL_BAD, default_rigor: 'high' }))
    expect([incomplete.pill, incomplete.state]).toEqual([{ tone: 'warn', text: 'Incomplete' }, 'incomplete'])
    expect(incomplete.text).toContain('Rigor high')
    expect(chip(ok({ ...MODELS_OK, verify_panel: PANEL_NONE })).pill).toEqual({ tone: 'muted', text: 'Unconfigured' })
    const loading = chip(LOADING)
    expect([loading.state, loading.pill]).toEqual(['loading', null])
    expect(loading.text).toContain('Checking model routing…')
    const error = chip(ERRORED)
    expect(error.state).toBe('error')
    expect(error.text).toContain('Couldn’t read /models.')
    expect(error.actions).toEqual(['retry-models', 'open-settings', 'open-aux-models'])
  })
})

// --- /factonio page shell ---------------------------------------------------------------------

const ORDER = [['inbox', 'Inbox'], ['workstreams', 'Workstreams'], ['insights', 'Insights'], ['ledger', 'Ledger 3'], ['repos', 'Repositories & policy']]

describe('/factonio page shell', () => {
  test('APG tabs in order, landing on Inbox; only the active panel mounts or fetches', () => {
    pageEnv()
    const m = mountArea('page')
    const o = renderAt(m, '#/factonio')
    const head = get(o, n => n.type === 'header' && hasCls('fc2-page-head')(n))
    expect(find(head, byAttr('role', 'tablist'))?.node.props['aria-label']).toBe('Factonio')
    expect(normText(get(head, n => n.type === 'h1'))).toBe('Factonio')
    expect(tabsOf(o).map(x => [x.tab, x.text])).toEqual(ORDER)
    expect(tabsOf(o).map(x => [x.selected, x.tabIndex, x.controls, x.id])).toEqual([
      ['true', 0, 'fc2-panel-inbox', 'fc2-tab-inbox'],
      ['false', -1, 'fc2-panel-workstreams', 'fc2-tab-workstreams'],
      ['false', -1, 'fc2-panel-insights', 'fc2-tab-insights'],
      ['false', -1, 'fc2-panel-ledger', 'fc2-tab-ledger'],
      ['false', -1, 'fc2-panel-repos', 'fc2-tab-repos'],
    ])
    expect(panelsOf(o)).toEqual([{ tab: 'inbox', id: 'fc2-panel-inbox', labelledBy: 'fc2-tab-inbox' }])
    // Inactive panels never mount or fetch.
    expect([hasTrail(o), hasRepos(o), env.queries.some(q => JSON.stringify(q.key) === '["factonio","trail",200]')]).toEqual([false, false, false])
    // Header, then the governance bar, then the single active panel.
    const wrap = get(o, hasCls('fc2-wrap'))
    expect(kids(wrap).map(c => c.props['role'] ?? cls(c))).toEqual(['fc2-page-head', 'region', 'tabpanel'])
    const repos = mountPage('repos').render()
    expect([panelsOf(repos).map(x => x.tab), hasRepos(repos), hasTrail(repos), find(repos, hasCls('fc-grid--6'))]).toEqual([['repos'], true, false, null])
    const ledger = mountPage('ledger').render()
    expect([panelsOf(ledger).map(x => x.tab), hasTrail(ledger), hasRepos(ledger)]).toEqual([['ledger'], true, false])
  })

  test('canonical, legacy and workstream deep links resolve; unknown tabs land on the first visible tab (Inbox)', () => {
    pageEnv()
    const cases: [string, string][] = [
      ['#/factonio', 'inbox'], ['#/factonio?tab=insights', 'insights'], ['#/factonio?tab=ledger', 'ledger'], ['#/factonio?tab=repos', 'repos'],
      ['#/factonio?tab=overview', 'insights'], ['#/factonio?tab=decisions', 'ledger'], ['#/factonio?tab=repositories', 'repos'],
      ['#/factonio?tab=%20Repositories%20', 'repos'], ['#/factonio?workstream=acme-api-i42', 'ledger'], ['#/factonio?tenant=acme-api-i42', 'ledger'],
      ['#/factonio?tab=repos&workstream=acme', 'repos'], ['#/factonio?tab=inbox', 'inbox'], ['#/factonio?tab=workstreams&workstream=acme', 'workstreams'],
      ['#/factonio?tab=bogus', 'inbox'], ['#/factonio?workstream=%20%20', 'inbox'],
    ]
    for (const [hash, want] of cases) expect([hash, activeTab(renderAt(mountArea('page'), hash))]).toEqual([hash, want])
  })

  test('no Ledger tab count when the audit is clean', () => {
    pageEnv(ok(MODELS_OK), routeTrail(AUDIT_CLEAN))
    expect(tabsOf(mountPage('insights').render()).find(x => x.tab === 'ledger')?.text).toBe('Ledger')
  })

  test('keyboard: arrows wrap over visible tabs, Home/End jump, selection follows focus and writes the route', () => {
    pageEnv()
    const m = mountPage('insights')
    let tree = m.render()
    m.focusLog.length = 0
    env.navigations.length = 0
    const press = (key: string) => {
      const r = keydown(get(tree, byAttr('role', 'tablist')), key)
      tree = m.render()
      return [activeTab(tree), r.prevented]
    }
    const keys = ['ArrowRight', 'ArrowRight', 'ArrowRight', 'ArrowLeft', 'Home', 'End', 'a'].map(press)
    expect(keys).toEqual([
      ['ledger', true], ['repos', true], ['inbox', true], ['repos', true], ['inbox', true], ['repos', true], ['repos', false],
    ])
    expect(m.focusLog).toEqual(['fc2-tab-ledger', 'fc2-tab-repos', 'fc2-tab-inbox', 'fc2-tab-repos', 'fc2-tab-inbox', 'fc2-tab-repos'])
    expect(env.navigations).toEqual(['ledger', 'repos', 'inbox', 'repos', 'inbox', 'repos'].map(t => `/factonio?tab=${t}`))
    fire(find(tree, byAttr('data-tab', 'ledger')))
    expect([activeTab(m.render()), env.navigations.at(-1)]).toEqual(['ledger', '/factonio?tab=ledger'])
  })

  test('the range selector lives in the Insights tab head', () => {
    pageEnv()
    const m = mountPage('insights')
    let tree = m.render()
    const head = get(tree, n => n.type === 'header' && hasCls('fc2-page-head')(n))
    expect(findAll(head, n => Boolean(n.props['data-range']) || n.props['className'] === 'fc-ranges')).toHaveLength(0)
    expect(readTabhead(tree)).toEqual({ title: 'Last 30 days', ranges: [['1d', 'false'], ['3d', 'false'], ['7d', 'false'], ['30d', 'true'], ['90d', 'false'], ['all', 'false']] })
    fire(find(get(tree, hasCls('fc-tabhead')), byAttr('data-range', '7d')))
    tree = m.render()
    const r7 = must(readTabhead(tree))
    expect([r7.title, r7.ranges[2]]).toEqual(['Last 7 days', ['7d', 'true']])
    expect(readTabhead(mountPage('repos').render())).toBeNull()
  })

  test('Overview quick wins: escape KPI and Phase Durations with build display labels', () => {
    pageEnv()
    const tree = mountPage('overview').render()
    expect(normText(get(tree, hasCls('fc-grid--6')))).toContain('1 escape / 20 verified')
    const dur = get(tree, hasCls('fc-durations'))
    expect(findAll(dur, n => n.type === 'th').map(h => [normText(h.node), h.node.props['className'] ?? null]))
      .toEqual([['Phase', null], ['Cards', 'fc-num'], ['Done', 'fc-num'], ['Median', 'fc-num'], ['P90', 'fc-num']])
    const trs = findAll(get(dur, n => n.type === 'tbody'), n => n.type === 'tr').map(h => h.node)
    expect(kids(must(trs[0])).map(td => td.props['className'] ?? null)).toEqual([null, 'fc-num', 'fc-num', 'fc-num', 'fc-num'])
    const rows = new Map(trs.map(tr => [tr.key, kids(tr).map(td => normText(td))]))
    expect([...rows.keys()]).toEqual(['define', 'design', 'build', 'verify-code', 'verify-behavior'])
    expect(rows.get('build')?.slice(0, 3)).toEqual(['build', '7', '6'])
    expect([...rows.values()].map(r => r[0])).not.toContain('implement')
  })

  test('no Phase Model Configuration table on /factonio', () => {
    pageEnv()
    const tree = mountPage('overview').render()
    expect(find(tree, hasCls('fc-models'))).toBeNull()
    expect(text(tree)).not.toContain('Phase Model Configuration')
    expect(find(tree, n => cls(n).startsWith('fc-card fc-vp'))).toBeNull()
  })
})

// --- /factonio dashboard: governance -------------------------------------------------------------

describe('governance alert bar', () => {
  test('audit findings and the cross-model warning, page-level on every tab', async () => {
    const seen: Opts[] = []
    pageEnv(ok(MODELS_OK), (o: Opts) => { seen.push(o); return ok(isAudit(o) ? AUDIT_FINDINGS : TRAIL_DATA) })
    const m = mountPage('overview')
    const tree = m.render()
    const gov = must(readGov(tree))
    expect(gov.map(g => g.kind)).toEqual(['audit', 'model'])
    expect(gov[0]?.chips).toEqual(['gate loosening 1', 'weak evidence 1', 'missing evidence 1'])
    expect(gov[0]?.text).toStartWith('3 audit findings')
    expect(gov[0]?.action).toBe('inspect-audit')
    expect([gov[1]?.text, gov[1]?.action]).toEqual([`Same vendor ${WARNING} Factonio settings`, 'open-settings'])
    // The audit query shares the unscoped Decisions key and never polls.
    const aud = must(seen.filter(isAudit).at(-1))
    expect([aud.queryKey, aud.refetchInterval]).toEqual([['factonio', 'trail', 'audit', 'all'], undefined])
    m.rests.length = 0
    await aud.queryFn?.({} as never)
    expect(m.rests.map(r => r.path)).toEqual(['/trail/audit'])
    fire(find(get(tree, hasCls('fc-gov')), byAttr('data-action', 'open-settings')))
    expect(env.navigations.slice(-1)).toEqual([SETTINGS_ROUTE])
    expect(readGov(mountPage('repositories').render())).toEqual(gov)
  })

  test('nothing renders for a clean audit without a warning; loading or errored audits never show a row', () => {
    pageEnv(ok({ ...MODELS_OK, cross_model_warning: null }), routeTrail(AUDIT_CLEAN))
    expect(readGov(mountPage('overview').render())).toBeNull()
    pageEnv(ok(MODELS_OK), (o: Opts) => (isAudit(o) ? LOADING : ok(TRAIL_DATA)))
    expect(govKinds(mountPage('overview').render())).toEqual(['model'])
    pageEnv(ok(MODELS_OK), (o: Opts) => (isAudit(o) ? ERRORED : ok(TRAIL_DATA)))
    expect(govKinds(mountPage('overview').render())).toEqual(['model'])
  })

  test('Inspect in Ledger switches tab and expands the audit list', () => {
    pageEnv()
    const m = mountPage('overview')
    let tree = m.render()
    fire(find(get(tree, hasCls('fc-gov')), byAttr('data-action', 'inspect-audit')))
    m.render()
    tree = m.render()
    expect(activeTab(tree)).toBe('ledger')
    expect(readAudit(tree)).toEqual({ expanded: 'true', items: ['d_f012c8a47b99', 'd_9a1e4c0b2f31', 'd_6f19b3d28e45'] })
  })

  test('the Ledger dedups the audit row; gate loosening chips are destructive', () => {
    pageEnv()
    const decisions = mountPage('ledger').render()
    expect(govKinds(decisions)).toEqual(['model'])
    expect(find(decisions, hasCls('fc-dh-audit'))).not.toBeNull()
    expect(tabsOf(decisions).find(x => x.tab === 'ledger')?.text).toBe('Ledger 3')
    for (const tab of ['insights', 'repos']) {
      const gov = must(readGov(mountPage(tab).render()))
      expect([tab, gov.map(g => g.kind)]).toEqual([tab, ['audit', 'model']])
      expect(gov[0]?.chipTones).toEqual([['gate_loosening', 'bad'], ['weak_evidence', 'warn'], ['missing_evidence', 'warn']])
    }
    pageEnv(ok({ ...MODELS_OK, cross_model_warning: null }))
    expect(readGov(mountPage('ledger').render())).toBeNull()
    expect(govKinds(mountPage('overview').render())).toEqual(['audit'])
  })

  test('a workstream-scoped Ledger deep link keeps the global audit row until it is inspected', () => {
    const CLEAN_T = 'clean-workstream'
    const scoped = { decisions: [], summary: { total: 0, active: 0, superseded: 0, by_workstream: {} }, filters: { workstream: CLEAN_T } }
    pageEnv(ok({ ...MODELS, cross_model_warning: null }), (o: Opts) => {
      if (isAudit(o)) return ok(o.queryKey[3] === 'all' ? AUDIT_FINDINGS : AUDIT_CLEAN)
      return ok(o.queryKey.includes('workstream') ? scoped : TRAIL_DATA)
    })
    const hash = `#/factonio?workstream=${CLEAN_T}`
    const m = mountArea('page')
    let tree = renderAt(m, hash)
    expect(activeTab(tree)).toBe('ledger')
    expect(govKinds(tree)).toEqual(['audit'])
    fire(find(get(tree, hasCls('fc-gov')), byAttr('data-action', 'inspect-audit')))
    tree = renderAt(m, hash)
    expect(readGov(tree)).toBeNull()
  })
})

// --- pure helpers ------------------------------------------------------------------------------

describe('page pure helpers', () => {
  test('resolvePageTab routing fails closed', () => {
    const cases: [unknown, unknown, string][] = [
      [null, null, 'overview'], ['overview', null, 'overview'], ['decisions', null, 'decisions'], ['repositories', null, 'repositories'],
      [' Repositories ', null, 'repositories'], [null, 'acme-api-i42', 'decisions'], ['repositories', 'acme', 'repositories'],
      ['bogus', null, 'overview'], ['bogus', 'acme', 'decisions'], [null, '  ', 'overview'], [42, {}, 'overview'],
    ]
    for (const [tab, workstream, want] of cases) expect([tab, workstream, resolvePageTab(tab, workstream)]).toEqual([tab, workstream, want])
  })

  test('custom model sources, vendor pills and decision count meta', () => {
    expect([
      hasCustomModelSource(MODELS.models),
      hasCustomModelSource({ define: { source: 'profile:default' }, verify: { source: 'unset' } }),
      hasCustomModelSource({ ...MODELS.models, build: { source: 'repo:omnim-ai/factonio' } }),
      hasCustomModelSource({ define: { source: 'auxiliary.factonio_verify' } }),
      hasCustomModelSource(null),
    ]).toEqual([false, false, true, true, false])
    expect(panelMemberVendorPill({ label: 'openai/gpt-5', vendor: 'openai' } as never, [])).toBeNull()
    expect(panelMemberVendorPill({ label: 'OpenAI/gpt-5', vendor: 'openai' } as never, [])).toBeNull()
    expect(panelMemberVendorPill({ label: 'openrouter/claude-opus', vendor: 'anthropic' } as never, [])).toEqual({ text: 'anthropic', warn: false })
    expect(panelMemberVendorPill({ label: 'openai/o4-mini', vendor: 'openai' } as never, ['openai'])).toEqual({ text: 'openai · dup', warn: true })
    expect(panelMemberVendorPill({ label: 'mystery-model', vendor: null } as never, [])).toEqual({ text: 'unknown', warn: true })
    expect(panelMemberVendorPill({ label: 'openai-compat/x', vendor: 'openai' } as never, null)).toEqual({ text: 'openai', warn: false })
    expect([
      formatDecisionCountMeta({ shown: 14, routineHidden: 10, supersededHidden: 2 }),
      formatDecisionCountMeta({ shown: 14, routineHidden: 10, supersededHidden: 0 }),
      formatDecisionCountMeta({ shown: 14, routineHidden: 0, supersededHidden: 0 }),
      formatDecisionCountMeta({ shown: 3, supersededHidden: 1 }),
      formatDecisionCountMeta({ shown: -1, routineHidden: 1.5, supersededHidden: Number.NaN }),
      formatDecisionCountMeta(),
    ]).toEqual(['14 shown · 10 routine, 2 superseded hidden', '14 shown · 10 routine hidden', '14 shown', '3 shown · 1 superseded hidden', '0 shown', '0 shown'])
  })
})

// --- status pill -------------------------------------------------------------------------------

describe('status-bar pill', () => {
  test('statusPillSummary prefers unresolved_attention with a blocked + triage fallback', () => {
    const s = (c: unknown) => statusPillSummary(c as never)
    expect(s({ running: 2, blocked: 0, triage: 0, unresolved_attention: 2 })).toEqual({ running: 2, attention: 2, dot: 'red', label: 'Factonio 2 run · 2 attn' })
    expect(s({ running: 0, blocked: 0, triage: 0, unresolved_attention: 3 })).toEqual({ running: 0, attention: 3, dot: 'red', label: 'Factonio 0 run · 3 attn' })
    expect(s({ running: 1, blocked: 0, triage: 0, unresolved_attention: 0 })).toEqual({ running: 1, attention: 0, dot: 'green', label: 'Factonio 1 run · 0 attn' })
    // Older backends omit the additive count: blocked + triage.
    const legacy = s({ running: 1, blocked: 2, triage: 1 })
    expect([legacy.attention, legacy.dot]).toEqual([3, 'red'])
    expect(s({ running: 0, blocked: 1, triage: 0, unresolved_attention: null }).attention).toBe(1)
    // A malformed count (negative, fractional, string, NaN) is never trusted; fall back instead.
    expect(s({ running: 0, blocked: 1, triage: 1, unresolved_attention: -1 }).attention).toBe(2)
    expect(s({ running: 0, blocked: 1, triage: 0, unresolved_attention: 1.5 }).attention).toBe(1)
    expect(s({ running: 0, blocked: 1, triage: 0, unresolved_attention: '4' }).attention).toBe(1)
    const idle = { running: 0, attention: 0, dot: 'muted', label: 'Factonio idle' }
    const idles = [{ running: Number.NaN, blocked: Number.POSITIVE_INFINITY, triage: 0, unresolved_attention: Number.NaN }, { running: 0, blocked: 0, triage: 0 }, {}, null, 7]
    for (const c of idles) expect<unknown[]>([c, s(c)]).toEqual([c, idle])
  })

})

// --- status-bar Beacon ---------------------------------------------------------------------------

const CAPS = ['v2_inbox', 'v2_refresh', 'v2_workstreams']
const preview = (n: number) => Array.from({ length: n }, (_, i) => ({ kind: 'land_change', title: `Item ${i + 1}` }))
const attention = (need: number, running: number, previews = 0) => ({ need_you_count: need, running_count: running, preview: preview(previews) })
const statusOf = (att: unknown, caps: string[] = CAPS) => ({ ok: true, repos_count: 1, counts: {}, models: {}, cross_model_warning: null, api_version: 1, capabilities: caps, attention: att })
const answerStatus = (r: QueryResult) => { env.queryData = { v2: (o: Opts) => (o.queryKey[2] === 'status' ? r : LOADING) } }

function readBeacon(tree: unknown) {
  const b = get(tree, hasCls('fc2-beacon'), 'beacon')
  return { state: b.props['data-state'], text: normText(b), title: String(b.props['title']), live: normText(get(tree, byAttr('aria-live', 'polite'))) }
}

describe('status-bar Beacon', () => {
  test('reads GET /status.attention: need-you and running copy', () => {
    const copy = (need: number, running: number) => {
      answerStatus(ok(statusOf(attention(need, running))))
      return readBeacon(mountArea('status-pill').render()).text
    }
    expect([copy(2, 1), copy(1, 0), copy(0, 3), copy(0, 0)]).toEqual([
      '2 need you · 1 running', '1 needs you · nothing running', 'Nothing needs you · 3 running', 'Nothing needs you · nothing running',
    ])
    const seen: Opts[] = []
    env.queryData = { v2: (o: Opts) => { seen.push(o); return ok(statusOf(attention(0, 0))) } }
    mountArea('status-pill').render()
    // No v2_events: no feed, so /status falls back to a 60 s refetch (never faster).
    expect(seen.map(o => [o.queryKey, o.refetchInterval])).toContainEqual([['factonio', 'v2', 'status'], 60000])
  })

  test('the tooltip lists at most 5 served preview titles; shape glyphs mark need-you and running', () => {
    answerStatus(ok(statusOf(attention(7, 2, 7))))
    const tree = mountArea('status-pill').render()
    expect(readBeacon(tree).title.split('\n')).toEqual(['7 need you · 2 running', ...[1, 2, 3, 4, 5].map(i => `• Item ${i}`)])
    expect(findAll(get(tree, hasCls('fc2-beacon')), n => n.type === 'svg').map(h => h.node.props['data-glyph'])).toEqual(['dia', 'rs'])
    answerStatus(ok(statusOf(attention(0, 0))))
    expect(findAll(get(mountArea('status-pill').render(), hasCls('fc2-beacon')), n => n.type === 'svg')).toEqual([])
  })

  test('a polite live region announces count changes, never the first load', () => {
    let att = attention(1, 1)
    env.queryData = { v2: (o: Opts) => (o.queryKey[2] === 'status' ? ok(statusOf(att)) : LOADING) }
    const m = mountArea('status-pill')
    m.render()
    expect(readBeacon(m.render()).live).toBe('')
    att = attention(2, 1)
    m.render()
    expect(readBeacon(m.render()).live).toBe('2 need you · 1 running')
  })

  test('loading, failed, stale and older-backend states; a 24px target that reveals the rail', () => {
    answerStatus(LOADING)
    expect(readBeacon(mountArea('status-pill').render()).state).toBe('loading')
    answerStatus({ data: undefined, isLoading: false, isError: true, error: new Error('503: {"detail":{"code":"store_unavailable","message":"kanban.db is unreadable."}}') } as QueryResult)
    const failed = readBeacon(mountArea('status-pill').render())
    expect([failed.state, failed.text, failed.title]).toEqual(['error', 'Factonio unavailable', 'Factonio status unavailable: kanban.db is unreadable.'])
    answerStatus({ data: statusOf(attention(1, 0)), isLoading: false, isError: true, error: new TypeError('Failed to fetch') } as QueryResult)
    const stale = readBeacon(mountArea('status-pill').render())
    expect([stale.state, stale.text]).toEqual(['stale', '1 needs you · nothing running'])
    for (const old of [statusOf(null), statusOf(attention(1, 0), ['v2_refresh'])]) {
      answerStatus(ok(old))
      const b = readBeacon(mountArea('status-pill').render())
      expect([b.state, b.title]).toEqual(['unsupported', 'The Beacon needs a newer Factonio backend.'])
    }
    expect(STYLES).toMatch(/\.fc2-beacon \{[^}]*min-height: 24px/)
    const reveals: unknown[] = []
    const restore = patchHost({ revealPane: (id: unknown) => { reveals.push(id) } })
    try { fire(find(mountArea('status-pill').render(), hasCls('fc2-beacon'))) } finally { restore() }
    expect(reveals).toEqual(['factonio:pane'])
  })

  test('posts POST /v2/refresh {} once per session, only when v2_refresh is advertised', async () => {
    answerStatus(ok(statusOf(attention(0, 0), ['v2_inbox'])))
    const off = mountArea('status-pill', { rest: () => ({}) })
    off.render()
    off.render()
    answerStatus(ok(statusOf(attention(0, 0))))
    const on = mountArea('status-pill', { rest: () => ({ summaries_kicked: true, gate_refresh_kicked: false }) })
    for (let i = 0; i < 3; i++) on.render()
    await tick()
    expect(off.posts()).toEqual([])
    expect(on.posts()).toEqual([{ path: '/v2/refresh', opts: { method: 'POST', body: {} } }])
  })
})

// --- ::your-turn Mark Done -----------------------------------------------------------------------

type Fn = (...a: unknown[]) => unknown
const MSG = 'Done: Rotate staging signing key.'
const neverSubmit: Fn = () => { throw new Error('Mark Done must not submit on prefill hosts') }
const yes: Fn = async () => true
const no: Fn = async () => false
const noop: Fn = () => undefined

function logged(composer: Record<string, Fn>, log: unknown[][]): Record<string, Fn> {
  return Object.fromEntries(Object.entries(composer).map(([k, fn]) => [k, (...a: unknown[]) => { log.push([k, ...a]); return fn(...a) }]))
}

function withNavigator<T>(clipOk: boolean, clip: string[], fn: () => Promise<T>): Promise<T> {
  const prev = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  const writeText = async (t: string) => { if (!clipOk) throw new Error('denied'); clip.push(t) }
  Object.defineProperty(globalThis, 'navigator', { value: { clipboard: { writeText } }, configurable: true, writable: true })
  return fn().finally(() => {
    if (prev === undefined) Reflect.deleteProperty(globalThis, 'navigator')
    else Object.defineProperty(globalThis, 'navigator', prev)
  })
}

const readMark = (tree: unknown) => {
  const b = get(tree, byAttr('data-action', 'mark-done'))
  return { text: normText(b), disabled: b.props['disabled'] === true, state: b.props['data-state'] }
}

async function clickMarkDone(render: () => unknown) {
  const before = readMark(render())
  const out = fire(find(render(), byAttr('data-action', 'mark-done')))
  const pending = readMark(render())
  await Promise.all(out.results)
  await tick()
  return { before, pending, after: readMark(render()) }
}

async function markDone(composer: Record<string, Fn> | undefined, { clipOk = true, sessionId = 'sess_7' as string | null } = {}) {
  const log: unknown[][] = []
  const clip: string[] = []
  const restore = patchHost({ composer: composer === undefined ? undefined : logged(composer, log) })
  const yt = must(registerPlugin().regs.find(r => r.id === 'your-turn'))
  const renderCard = (yt.data as { render: (p: unknown) => unknown }).render
  const hooks = new Hooks()
  const props = { attrs: { do: 'Rotate staging signing key', where: 'terminal', cmd: 'vault rotate --env staging' }, sessionId }
  const render = () => { env.hooks = hooks; return expand(renderCard(props)) }
  try {
    const states = await withNavigator(clipOk, clip, () => clickMarkDone(render))
    return { ...states, log, clip, notes: [...env.notifications] }
  } finally {
    restore()
  }
}

describe('::your-turn Mark Done', () => {
  const IDLE = { text: 'Mark Done', disabled: false, state: 'idle' }
  const NO_COMPOSER = { kind: 'info', message: 'No chat composer is open; copied the reply. Paste it into the thread.' }

  test('prefills and focuses the composer without submitting', async () => {
    const insert = await markDone({ insertText: yes, setDraft: yes, focus: noop, submit: neverSubmit })
    const setDraft = await markDone({ setDraft: yes, focus: noop, submit: neverSubmit })
    const fallback = await markDone({ insertText: no, setDraft: yes, focus: noop, submit: neverSubmit })
    expect(insert.log).toEqual([['insertText', null, MSG, { mode: 'block' }], ['focus', null]])
    expect(setDraft.log).toEqual([['setDraft', null, MSG], ['focus', null]])
    expect(fallback.log.map(c => c[0])).toEqual(['insertText', 'setDraft', 'focus'])
    for (const r of [insert, setDraft, fallback]) {
      expect([r.before, r.pending.disabled]).toEqual([IDLE, true])
      expect(r.after).toEqual({ text: 'Prefilled', disabled: true, state: 'composer' })
      expect([r.clip, r.notes]).toEqual([[], []])
    }
  })

  test('a prefill host with no mounted composer copies the reply, never submits', async () => {
    const unmounted = await markDone({ insertText: no, setDraft: no, focus: noop, submit: neverSubmit })
    const throws = await markDone({ insertText: async () => { throw new Error('boom') }, focus: noop, submit: neverSubmit })
    for (const r of [unmounted, throws]) {
      expect(r.log.map(c => c[0])).not.toContain('submit')
      expect([r.before, r.pending.disabled]).toEqual([IDLE, true])
      expect(r.after).toEqual({ text: 'Copied', disabled: true, state: 'clipboard' })
      expect([r.clip, r.notes]).toEqual([[MSG], [NO_COMPOSER]])
    }
    const noClip = await markDone({ insertText: no, focus: noop, submit: neverSubmit }, { clipOk: false })
    expect(noClip.log.map(c => c[0])).not.toContain('submit')
    expect([noClip.before, noClip.pending.disabled, noClip.after]).toEqual([IDLE, true, IDLE])
    expect((noClip.notes[0] as Rec | undefined)?.['kind']).toBe('error')
  })

  test('older hosts without prefill submit to the thread', async () => {
    const older = await markDone({ submit: () => true })
    expect(older.log).toEqual([['submit', 'sess_7', MSG]])
    expect(older.after).toEqual({ text: 'Done', disabled: true, state: 'submitted' })
    expect((await markDone({ submit: () => true }, { sessionId: null })).log).toEqual([['submit', null, MSG]])
    const throws = await markDone({ submit: () => { throw new Error('no') } })
    expect(throws.after).toEqual(IDLE)
    expect(throws.notes).toEqual([{ kind: 'error', message: 'Could not send the reply to the chat.' }])
  })
})

// --- tri-state verdicts --------------------------------------------------------------------------

describe('tri-state inconclusive verdicts', () => {
  const TRI = 'acme-api-tri-state'
  const base = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
  const card = (o: Rec): Rec => ({ ...base, workstream: TRI, status: 'done', ...o })

  test('additive /metrics inconclusive counts render cleanly on the dashboard', () => {
    env.queryData = {
      models: ok(MODELS),
      metrics: ok({
        range: '30d', workstream: null,
        totals: { cards: 6, done: 5, running: 0, blocked: 1, triage: 0, workstreams: 1 },
        phases: { define: { count: 0, done: 0, median_seconds: null, p90_seconds: null } },
        verification: { code: { pass: 1, reject: 0, inconclusive: 2, pass_rate: 0.333 }, behavior: { pass: 1, reject: 1, inconclusive: 1, pass_rate: 0.333 } },
        rework: { avg_runs_per_build_card: null, cards_with_rework: 0 },
        escapes: { count: 0, verified_total: 1, escape_rate: 0 },
      }),
    }
    const t = text(mountPage('overview').render())
    expect(t).toContain('Code Check Pass')
    expect(t).toContain('Behavior Check Pass')
    expect(t).not.toContain('Diff Check Pass')
    expect(t).not.toContain('Black-Box Pass')
    // Phase Durations rows keep their wire keys and read the glossary display labels.
    expect(t).toContain('Phase Cards Done Median P90 define 0 0 — — design 0 0 — — build 0 0 — — code check 0 0 — — behavior check 0 0 — —')
    expect(t).toContain('33%')
    expect(t).toContain('1 pass · 1 reject')
  })

  test('a historical /metrics payload without the canonical verification and rework keys reads — and never throws', () => {
    const legacy = { ...PAGE_METRICS, verification: { diff: { pass: 4, reject: 1, pass_rate: 0.8 }, blackbox: { pass: 3, reject: 1, pass_rate: 0.6 } }, rework: undefined }
    env.queryData = { models: ok(MODELS), metrics: ok(legacy) }
    const kpis = kids(get(mountPage('overview').render(), hasCls('fc-grid--6'))).map(k => normText(k))
    expect(kpis.filter(k => /^(Code Check Pass|Behavior Check Pass|Retries)/.test(k))).toEqual(['Code Check Pass — —', 'Behavior Check Pass — —', 'Retries — —'])
    env.queryData = { models: ok(MODELS), metrics: ok(PAGE_METRICS) }
    expect(normText(get(mountPage('overview').render(), hasCls('fc-grid--6')))).toContain('80% 4 pass · 1 reject')
  })

  test('a /cards inconclusive verdict renders as a neutral, never pass-toned, tag', () => {
    const cards = [
      card({ id: 't_tri_imp', phase: 'implement', title: '[implement] i', created_at: 100 }),
      card({ id: 't_tri_d', phase: 'verify-diff', verdict: 'pass', title: '[verify:diff] d', created_at: 200 }),
      card({ id: 't_tri_b', phase: 'verify-blackbox', verdict: 'inconclusive', title: '[verify:blackbox] b', summary: 'No browser available', created_at: 200 }),
    ]
    const counts = { running: 0, blocked: 0, triage: 0, ready: 0, done: 3, todo: 0, review: 0, rejected: 0, inconclusive: 1, attention: 1, total: 3 }
    env.queryData = { cards: ok({ cards, counts }) }
    const m = mountPane({ focused: 'sess_demo' })
    // Nothing auto-opens: click the Behavior stage open to show the inconclusive card.
    let tree = selectStage(m, expandDisclosures(m, m.render(), { cards: true }), 0, 'behavior')
    const sections = findAll(tree, n => n.type === 'section')
    expect(sections).toHaveLength(1)
    expect(findAll(must(sections[0]).node, isCardNode).map(h => h.node.props['data-id'])).toContain('t_tri_b')
    const tags = new Map<unknown, { tone: unknown; text: string }>()
    const collect = (t: unknown) => {
      for (const h of findAll(t, n => Boolean(n.props['data-verdict']))) {
        const v = h.node.props['data-verdict']
        if (!tags.has(v)) tags.set(v, { tone: h.node.props['data-tone'] ?? null, text: text(h.node).trim() })
      }
    }
    collect(tree)
    tree = revealCard(m, tree, 't_tri_d')
    collect(tree)
    const inconclusive = must(tags.get('inconclusive'), 'inconclusive tag')
    expect(inconclusive.text).toBe('Inconclusive')
    expect(inconclusive.tone).not.toBe('pass')
    expect(tags.get('pass')?.tone).toBe('pass')
  })
})
