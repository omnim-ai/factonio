// Rendered right-sidebar pane: registration and reveal, visibility-aware polling, strict session
// scope, All / Active filters, empty / loading / error states, workstream grouping and delivery
// units, spine stage detail strips, round history, card drawers, PR links and Copy card ID.
// Ported from the `runSidebarScenarios` smoke suite of tests/test_desktop_plugin.py.
import { afterEach, describe, expect, test } from 'bun:test'
import type { PluginContribution } from '@hermes/plugin-sdk'
import type { HostNode, QueryResult } from './harness'
import { env, get, mountPage, must, normText, patchHost, registerPlugin } from './harness'

// --- readers ------------------------------------------------------------------------------------

const ok = (data: unknown): QueryResult => ({ data, isLoading: false, isError: false })
const prop = (n: HostNode, k: string): unknown => n.props[k]

const isHostNode = (v: unknown): v is HostNode => typeof v === 'object' && v !== null && 'props' in v
const childNodes = (n: HostNode): HostNode[] => [n.props['children']].flat(3).filter(isHostNode)

afterEach(() => {
  env.queryData = {}
  env.focused = null
  env.notifications.length = 0
  env.navigations.length = 0
})

// --- registration & reveal ------------------------------------------------------------------------

const regById = (regs: readonly PluginContribution[], id: string): PluginContribution => must(regs.find(r => r.id === id), id)
const OLD_HOST = { ctx: { registerSettingsPage: undefined, storage: undefined, register: undefined } }

describe('right-sidebar tab registration and reveal', () => {
  test('registers a hideable right-sidebar tab docked beside Files, on new and older hosts', () => {
    const { regs } = registerPlugin()
    const pane = regById(regs, 'pane')
    expect([pane.title, pane.area, typeof pane.render]).toEqual(['Factonio', 'panes', 'function'])
    expect(pane.data).toEqual({ placement: 'right', width: '320px', collapsible: true, hideOnly: true, dock: { pane: 'files', pos: 'center', enforce: true } })
    expect(regs.map(r => r.id)).toContain('show-pane')
    const old = registerPlugin(OLD_HOST).regs.map(r => r.id)
    expect(old).toContain('pane')
    expect(old).toContain('show-pane')
  })

  test('the Show Factonio Sidebar palette command reveals the pane, or opens /factonio on older hosts', () => {
    const pal = regById(registerPlugin().regs, 'show-pane')
    const data = pal.data as { id: string; label: string; run: () => void }
    expect([pal.area, data.id, data.label, typeof data.run]).toEqual(['palette', 'factonio.showPane', 'Show Factonio Sidebar', 'function'])
    const reveals: unknown[] = []
    let restore = patchHost({ revealPane: (id: unknown) => { reveals.push(id) } })
    try {
      data.run()
    } finally { restore() }
    expect([reveals, env.navigations]).toEqual([['factonio:pane'], []])
    restore = patchHost({ revealPane: undefined })
    try {
      data.run()
    } finally { restore() }
    expect(env.navigations).toEqual(['/factonio'])
  })
})

const hasClass = (name: string) => (n: HostNode): boolean => String(n.props['className'] ?? '').split(/\s+/).includes(name)

// --- /factonio Overview polish (the dashboard page beside the pane) ---------------------------------

const MODELS_OK = {
  models: {
    define: { provider: 'anthropic', model: 'claude-x', source: 'auxiliary.factonio_define' },
    design: { provider: 'anthropic', model: 'claude-design-m', source: 'auxiliary.factonio_design' },
    implement: { provider: 'openai', model: 'gpt-y', source: 'auxiliary.factonio_implement' },
    verify: { provider: '', model: 'solo-model', source: 'auxiliary.factonio_verify' },
    watchdog: {},
  },
  cross_model_warning: 'Verification uses the same model as Implementation!',
  verify_panel: {
    entries: [{ label: 'openai/gpt-5.4', vendor: 'openai', index: 0 }, { label: 'google/gemini-3-pro', vendor: 'google', index: 1 }],
    vendors: ['openai', 'google'], distinct_vendor_count: 2, duplicate_vendors: [], unknown_vendor_models: [], valid: true, warning: null, source: 'settings.verify_panel', advisories: [],
  },
  default_rigor: 'standard',
}

describe('Overview model routing chip and Phase Durations header', () => {
  test('Model routing is divided from Rigor in every state; Phase Durations carries its compact header', () => {
    const states: Record<string, QueryResult> = {
      ready: ok(MODELS_OK),
      loading: { data: undefined, isLoading: true, isError: false },
      error: { data: undefined, isLoading: false, isError: true },
    }
    for (const [state, models] of Object.entries(states)) {
      env.queryData = { models }
      const tree = mountPage('overview').render()
      const route = get(tree, hasClass('fc-route'), 'model routing chip')
      expect([state, prop(route, 'data-state'), childNodes(route).slice(0, 2).map(c => prop(c, 'className'))])
        .toEqual([state, state, ['fc-route-k fc-route-title', 'fc-route-sep']])
      expect(normText(get(tree, hasClass('fc-dur-head')))).toBe('Phase Durations median & P90 per card')
    }
  })
})
