// Opt-in `factonio_summary` UI: the Settings Summary row (Off vs configured), human-readable
// Workstream / Unit / Card names, attention-only collapsed subtitles (calm rows stay one line),
// plain-English callouts, the Card Drawer's Raw details & diagnostics, and Decisions tab names.
import { describe, expect, test } from 'bun:test'
import type { Mounted } from './harness'
import { byAttr, byCls, env, expand, find, findAll, fire, get, hasCls, mountPage, normText } from './harness'

const T = 'acme-oauth-refresh'
const H = 'hold' + 'out'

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

describe('Decisions tab workstream names', () => {
  const NAMES = { [T]: 'OAuth token refresh reliability' }
  const row = (id: string, workstream: string, why: string) => ({ id, ts: '2027-03-01T00:00:00Z', workstream, repo_slug: 'acme-api', phase: 'verify', card_id: 't_x', actor: 'orchestrator', decision: 'panel_consensus', why, evidence: {}, result: 'reject', supersedes_id: null, superseded_by: [], is_superseded: false })
  const DECISIONS = [row('d_000000000001', T, 'OpenAI rejected the TTL guard.'), row('d_000000000002', 'legacy-cleanup', 'Historical row.')]
  function mountTrail(names: unknown = NAMES): Mounted {
    env.queryData = { trail: { data: { decisions: DECISIONS, summary: { total: 2, by_workstream: { [T]: 1, 'legacy-cleanup': 1 } }, workstream_names: names }, isLoading: false, isError: false } }
    return mountPage('decisions')
  }
  const wsSelect = (tree: unknown) => get(tree, byAttr('id', 'fc-trail-ws'))
  const visibleIds = (tree: unknown) => findAll(tree, n => n.type === 'li' && typeof n.props['data-id'] === 'string').map(h => h.node.props['data-id'])

  test('the Workstream select lists human names with the raw slug as option title', () => {
    const tree = mountTrail().render()
    const opts = findAll(wsSelect(tree), n => n.type === 'option').map(h => [h.node.props['value'], normText(h.node), h.node.props['title'] ?? null])
    expect(opts).toEqual([['', 'All workstreams', null], [T, 'OAuth token refresh reliability', T], ['legacy-cleanup', 'legacy-cleanup', 'legacy-cleanup']])
  })

  test('search matches the human name and the raw slug; ws chips show the name with the slug tooltip', () => {
    const m = mountTrail()
    let tree = m.render()
    const search = (q: string) => {
      const input = get(tree, byAttr('id', 'fc-dh-q'))
      ;(input.props['onChange'] as (e: unknown) => void)({ target: { value: q } })
      tree = m.render()
      return tree
    }
    expect(visibleIds(search('token refresh'))).toContain('d_000000000001')
    expect(visibleIds(tree)).not.toContain('d_000000000002')
    const chip = find(tree, n => n.props['data-ev'] === 'workstream')
    expect(chip && [chip.node.props['data-human-name'], chip.node.props['title'], normText(get(chip.node, byCls('fc-chip-t')))]).toEqual(['true', T, 'OAuth token refresh reliability'])
    expect(visibleIds(search('legacy-cleanup'))).toContain('d_000000000002')
    const slugChip = find(tree, n => n.props['data-ev'] === 'workstream')
    expect(slugChip && [slugChip.node.props['data-human-name'], find(slugChip.node, byCls('fc-chip-t'))]).toEqual([undefined, null])
    expect(visibleIds(search(H))).toEqual([])
  })

  test('without names the select falls back to slugs', () => {
    const tree = mountTrail(null).render()
    expect(findAll(wsSelect(tree), n => n.type === 'option').map(h => normText(h.node))).toEqual(['All workstreams', T, 'legacy-cleanup'])
  })
})

describe('Decision rows name their Workstream', () => {
  const SLUG = 'acme-demo-oauth-refresh'
  const NAMES = { [SLUG]: 'OAuth Token Refresh' }
  const D = { id: 'd_00000000000a', ts: '2027-03-01T00:00:00Z', workstream: SLUG, repo_slug: 'acme-demo', phase: 'verify', card_id: 't_x', actor: 'orchestrator', decision: 'panel_consensus', why: 'Panel rejected the refresh guard.', evidence: { workstream: SLUG, verdict: 'reject' }, result: 'reject', supersedes_id: null, superseded_by: [], is_superseded: false }
  function mount(names: unknown): Mounted {
    env.queryData = { trail: { data: { decisions: [D], summary: { total: 1, by_workstream: { [SLUG]: 1 } }, workstream_names: names }, isLoading: false, isError: false } }
    return mountPage('decisions')
  }
  const rowNode = (tree: unknown) => get(tree, n => n.type === 'li' && n.props['data-id'] === D.id, 'decision row')
  const wsChips = (tree: unknown) => findAll(get(rowNode(tree), byCls('fc-dh-main')), n => n.props['data-ev'] === 'workstream')
  const expandRow = (m: Mounted, tree: unknown) => {
    fire(find(rowNode(tree), byAttr('data-action', 'toggle-row')))
    return m.render()
  }
  const inspectorWorkstream = (tree: unknown) => normText(get(rowNode(tree), n => n.type === 'dd' && n.props['data-k'] === 'workstream'))

  test('the collapsed row shows the human name with the raw slug tooltip, once; the inspector keeps both', () => {
    const m = mount(NAMES)
    let tree = m.render()
    const chips = wsChips(tree)
    expect(chips.map(h => [h.node.props['data-human-name'], h.node.props['title'], normText(get(h.node, byCls('fc-chip-t')))])).toEqual([['true', SLUG, 'OAuth Token Refresh']])
    tree = expandRow(m, tree)
    expect(rowNode(tree).props['aria-expanded']).toBe('true')
    expect(inspectorWorkstream(tree)).toBe(`OAuth Token Refresh · ${SLUG}`)
  })

  for (const [label, names] of [['absent', null], ['control characters', { [SLUG]: 'OAuth\nToken' }], ['over-long', { [SLUG]: 'N'.repeat(56) }], ['barrier', { [SLUG]: `${H} OAuth` }], ['non-string', { [SLUG]: 42 }]] as const) {
    test(`${label} names fall back to the raw slug and render nothing restricted`, () => {
      const m = mount(names)
      let tree = m.render()
      expect(findAll(tree, n => n.props['data-human-name'] === 'true')).toEqual([])
      const text = normText(rowNode(tree))
      for (const bad of ['OAuth Token Refresh', 'OAuth', 'NNNN', H]) expect(text).not.toContain(bad)
      tree = expandRow(m, tree)
      expect(inspectorWorkstream(tree)).toBe(SLUG)
    })
  }
})
