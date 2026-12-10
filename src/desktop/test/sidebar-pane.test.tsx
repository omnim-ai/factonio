// Rendered right-sidebar pane: registration and reveal, visibility-aware polling, strict session
// scope, All / Active filters, empty / loading / error states, workstream grouping and delivery
// units, spine stage detail strips, round history, card drawers, PR links and Copy card ID.
// Ported from the `runSidebarScenarios` smoke suite of tests/test_desktop_plugin.py.
import { afterEach, describe, expect, test } from 'bun:test'
import type { PluginContribution } from '@hermes/plugin-sdk'
import { env, must, patchHost, registerPlugin } from './harness'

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
