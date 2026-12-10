// Opt-in `factonio_summary` UI: the Settings Summary row (Off vs configured).
import { describe, expect, test } from 'bun:test'
import { env, expand, find, findAll, fire, get, hasCls, normText } from './harness'

// Imported after the harness has mocked the host modules.
const { PhaseModelsTable } = await import('../views/settings/PhaseModelsTable')

describe('Settings Summary row', () => {
  const row = (models: unknown) => {
    const tree = expand(PhaseModelsTable({ models: models as never }))
    const rows = findAll(tree, n => n.type === 'tr').slice(1).map(h => h.node)
    return { rows, summary: rows[rows.length - 1]! }
  }
  test('six rows; unset Summary reads a dashed Off pill, never the profile default', () => {
    const { rows, summary } = row({ summary: { phase: 'summary', provider: null, model: null, source: 'off' } })
    expect(rows.map(r => normText(findAll(r, n => n.type === 'td')[0]!.node))).toEqual(['define', 'design', 'build', 'verify', 'watchdog', 'summary'])
    const cell = findAll(summary, n => n.type === 'td')[1]!.node
    expect([cell.props['data-off'], cell.props['data-unset'], cell.props['title']]).toEqual(['true', 'true', 'off'])
    expect(normText(get(cell, hasCls('fc-model-off')))).toBe('Off (not configured)')
    expect(normText(rows[4]!)).toContain('(profile default)')
    fire(find(summary, n => n.type === 'button'))
    expect(env.navigations.pop()).toBe('/settings?tab=config:model&aux=factonio_summary')
  })
  test('a configured Summary renders like every other phase', () => {
    const { summary } = row({ summary: { provider: 'openrouter', model: 'google/gemini-2.5-flash-lite', source: 'auxiliary.factonio_summary' } })
    const cell = findAll(summary, n => n.type === 'td')[1]!.node
    expect([cell.props['data-off'], cell.props['data-unset'], normText(cell)]).toEqual([undefined, undefined, 'openrouter/google/gemini-2.5-flash-lite'])
    expect(find(cell, hasCls('fc-model-off'))).toBeNull()
  })
})
