// Opt-in `factonio_summary` UI: the Settings Summary row (Off vs configured), human-readable
// Workstream / Unit / Card names, attention-only collapsed subtitles (calm rows stay one line),
// plain-English callouts, the Card Drawer's Raw details & diagnostics, and Decisions tab names.
import { describe, expect, test } from 'bun:test'
import type { HostNode, Mounted } from './harness'
import { byAttr, byCls, env, expand, expandDisclosures, find, findAll, fire, get, hasCls, makeStorage, mountPage, mountPane, normText, openDrawer, selectStage, unitByKey } from './harness'

const T = 'acme-oauth-refresh'
const CALM = 'acme-docs-sweep'
const H = 'hold' + 'out'
const at = (s: number) => 1_800_000_000 + s
const base = { provider: 'anthropic', model: 'claude-sonnet-4-5', parents: [], block_kind: null, block_reason: null, pr: null, runs: 1, verdict: null, last_outcome: 'completed', last_error: null, summary: null, completed_at: null }
const pr = (n: number) => ({ repo: 'acme/api', number: n, url: `https://github.com/acme/api/pull/${n}` })
const c = (o: Record<string, unknown> & { at?: number }) => ({ ...base, workstream: T, status: 'done', created_at: at(o.at ?? 0), ...o })
const att = (headline: string, detail: string) => ({ headline, detail })

const BLOCKED = c({
  id: 't_b118', phase: 'implement', status: 'blocked', block_reason: 'Worker stalled; raw log: no git activity after test failure', pr: pr(118), at: 1,
  title: '[implement] PR 118 Unit 2: refresh-mutex', display_title: 'Refresh mutex and retry backoff', summary: 'FAIL: test_refresh_race',
  attention_summary: { ...att('Build stalled after a failing refresh test', 'The worker stopped after test_refresh_race failed. Fix the race and re-run the Build.'), kind: 'card_attention' },
})
const CALM_CARDS = [
  c({ id: 't_c1', workstream: CALM, phase: 'implement', title: '[implement] Docs sweep', pr: pr(120), at: 2 }),
  c({ id: 't_c1d', workstream: CALM, phase: 'verify-diff', verdict: 'pass', title: '[verify-diff] Code Check', pr: pr(120), parents: ['t_c1'], at: 3, display_title: 'Never shown' }),
]
const WS = {
  [T]: { mode: 'feature', max_retries: 3, merged_prs: [], display_name: 'OAuth token refresh reliability', unit_names: { 'card:t_b118': 'Refresh mutex and retry backoff' }, panel_summaries: {}, gate_summaries: {} },
  [CALM]: { mode: 'feature', max_retries: 3, merged_prs: [], display_name: 'Docs sweep', unit_names: { 'card:t_c1': 'Calm docs unit' } },
}

function mountSidebar(cards: unknown[], workstreams: unknown = WS, decisions: unknown[] = []): Mounted {
  env.queryData = {
    cards: { data: { cards, workstreams }, isLoading: false, isError: false },
    trail: { data: { decisions }, isLoading: false, isError: false },
  }
  return mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' })
}

const section = (tree: unknown, workstream: string): HostNode => get(tree, n => n.type === 'section' && n.props['data-workstream'] === workstream, `section ${workstream}`)
const subtitles = (node: unknown) => findAll(node, byAttr('data-role', 'attention-subtitle')).map(h => ({ text: normText(h.node), tone: h.node.props['data-tone'], id: h.node.props['id'] }))
const toggleWs = (m: Mounted, tree: unknown, workstream: string) => {
  fire(find(section(tree, workstream), byAttr('data-action', 'toggle-ws')))
  return m.render()
}

// Imported after the harness has mocked the host modules.
const { PhaseModelsTable } = await import('../views/settings/PhaseModelsTable')
const { PanelStrip } = await import('../views/sidebar/PanelStrip')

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

describe('Sidebar names and collapsed attention subtitles', () => {
  test('human-readable workstream and unit names keep raw slug / ref / title in tooltips', () => {
    const m = mountSidebar([BLOCKED, ...CALM_CARDS])
    const tree = expandDisclosures(m, m.render())
    const sec = section(tree, T)
    const label = get(sec, byCls('fc-sb-ws-label'))
    expect([normText(label), label.props['data-human-name']]).toEqual(['OAuth token refresh reliability', 'true'])
    expect(get(sec, byAttr('data-action', 'toggle-ws')).props['title']).toBe(`OAuth token refresh reliability · ${T}`)
    expect(sec.props['aria-label']).toStartWith('OAuth token refresh reliability workstream')
    const head = get(unitByKey(tree, 'pr:acme/api#118'), byCls('fc-sb-unit-head'))
    expect(normText(get(head, byCls('fc-sb-unit-title')))).toBe('Refresh mutex and retry backoff')
    expect(normText(get(head, byCls('fc-sb-unit-refrow')))).toBe('#118')
    expect(String(head.props['title'])).toContain('#118')
  })

  describe('canonical and legacy Build phases keep one cached Unit name across pre-PR -> local branch -> PR', () => {
    const NAME = 'OAuth Refresh Flow'
    const stages = [['pre-PR', {}, 'card:t_qa_root'], ['local branch', { local_target: { repo: 'acme/api', branch: 'feat/oauth' } }, 'local:feat/oauth'], ['PR', { pr: pr(7) }, 'pr:acme/api#7']] as const
    const unitTitle = (cards: unknown[], names: Record<string, string>, key: string) => {
      const m = mountSidebar(cards, { [T]: { mode: 'feature', unit_names: names } })
      const tree = expandDisclosures(m, m.render())
      return normText(get(get(unitByKey(tree, key), byCls('fc-sb-unit-head')), byCls('fc-sb-unit-title')))
    }
    for (const [root, retry] of [['build', 'build'], ['implement', 'implement'], ['build', 'implement'], ['implement', 'build']] as const) {
      for (const [stage, target, key] of stages) {
        test(`${root} root + ${retry} retry, ${stage}: unstamped root card key and stamped unit slug`, () => {
          const cards = (o: Record<string, unknown>) => [
            c({ id: 't_qa_root', phase: root, status: 'done', title: `[${root}] Raw unit title`, at: 1, ...target, ...o }),
            c({ id: 't_qa_retry', phase: retry, status: 'running', title: `[${retry}] Fix round 1`, parents: ['t_qa_root'], at: 2, ...target, ...o }),
          ]
          expect(unitTitle(cards({}), { 'card:t_qa_root': NAME }, key)).toBe(NAME)
          expect(unitTitle(cards({ unit: 'oauth-refresh' }), { 'unit:oauth-refresh': NAME, 'card:t_qa_root': 'Stale root name' }, key)).toBe(NAME)
        })
      }
    }
    // Untagged titles: only the phase keeps a Verify card's summary name out.
    test('canonical verify-code / verify-behavior cards keep the deterministic labels of their legacy twins', () => {
      const labels = (code: string, behavior: string) => {
        const cards = [
          c({ id: 't_qa_root', phase: 'build', title: '[build] Raw unit title', pr: pr(7), at: 1, display_title: NAME }),
          c({ id: 't_qa_c', phase: code, verdict: 'pass', title: 'Code Check acme/api#7', pr: pr(7), parents: ['t_qa_root'], at: 2, display_title: 'Never shown' }),
          c({ id: 't_qa_b', phase: behavior, verdict: 'pass', title: 'Behavior Check acme/api#7', pr: pr(7), parents: ['t_qa_root'], at: 3, display_title: 'Never shown' }),
        ]
        const m = mountSidebar(cards, { [T]: { mode: 'feature', unit_names: { 'card:t_qa_root': NAME } } })
        const h4 = (stage: string, id: string) => normText(get(get(selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#7', stage), n => n.type === 'article' && n.props['data-id'] === id), n => n.type === 'h4'))
        return [h4('code', 't_qa_c'), h4('behavior', 't_qa_b')]
      }
      const canonical = labels('verify-code', 'verify-behavior')
      expect(canonical).toEqual(labels('verify-diff', 'verify-blackbox'))
      expect(canonical.join(' ')).not.toContain('Never shown')
    })
  })

  test('calm invariant: open, running and completed rows render zero subtitles', () => {
    const m = mountSidebar([BLOCKED, ...CALM_CARDS])
    let tree = m.render()
    // Attention workstreams open by default; the calm completed one is collapsed with no subtitle.
    expect(section(tree, T).props['data-open']).toBe('true')
    expect(section(tree, CALM).props['data-open']).toBe('false')
    expect(subtitles(tree)).toEqual([])
    tree = expandDisclosures(m, tree)
    expect(subtitles(tree)).toEqual([])
    // Collapsing the calm unit and workstream still adds nothing.
    fire(find(unitByKey(tree, 'pr:acme/api#120'), byAttr('data-action', 'toggle-unit')))
    tree = toggleWs(m, m.render(), CALM)
    expect(subtitles(section(tree, CALM))).toEqual([])
  })

  test('a collapsed attention workstream and unit show one headline linked from the toggle', () => {
    const m = mountSidebar([BLOCKED, ...CALM_CARDS])
    let tree = expandDisclosures(m, m.render())
    fire(find(unitByKey(tree, 'pr:acme/api#118'), byAttr('data-action', 'toggle-unit')))
    tree = m.render()
    const unit = unitByKey(tree, 'pr:acme/api#118')
    const sub = subtitles(unit)
    expect(sub.map(s => [s.text, s.tone])).toEqual([['Build stalled after a failing refresh test', 'bad']])
    expect(get(unit, byCls('fc-sb-unit-head')).props['aria-describedby']).toBe(sub[0]!.id)
    // Clicking the subtitle expands the unit again.
    fire(find(unit, byCls('fc-sb-attn-sub')))
    tree = m.render()
    expect(subtitles(unitByKey(tree, 'pr:acme/api#118'))).toEqual([])
    tree = toggleWs(m, tree, T)
    const ws = subtitles(section(tree, T))
    expect(ws.map(s => [s.text, s.tone])).toEqual([['Build stalled after a failing refresh test', 'bad']])
    expect(get(section(tree, T), byAttr('data-action', 'toggle-ws')).props['aria-describedby']).toBe(ws[0]!.id)
  })

  test('with summaries Off the collapsed subtitle falls back to the raw block reason', () => {
    const raw = { ...BLOCKED, display_title: null, attention_summary: null }
    const m = mountSidebar([raw], { [T]: { mode: 'feature' } })
    const tree = toggleWs(m, m.render(), T)
    const sec = section(tree, T)
    expect(normText(get(sec, byCls('fc-sb-ws-label')))).toBe(T)
    expect(subtitles(sec).map(s => s.text)).toEqual(['Worker stalled; raw log: no git activity after test failure'])
  })

  test('tainted names and summaries fail closed to deterministic text', () => {
    const bad = { ...BLOCKED, display_title: `${H} plan`, attention_summary: att(`${H} reason`, 'x') }
    const m = mountSidebar([bad], { [T]: { mode: 'feature', display_name: `${H} name`, unit_names: { 'card:t_b118': `${H}` } } })
    const tree = toggleWs(m, m.render(), T)
    expect(JSON.stringify(tree)).not.toMatch(/holdout/i)
    expect(subtitles(section(tree, T)).map(s => s.text)).toEqual(['Worker stalled; raw log: no git activity after test failure'])
  })
})

describe('Cards, callouts and Raw details & diagnostics', () => {
  test('substantive cards show their name; the callout reads headline + detail; Verify cards stay deterministic', () => {
    const m = mountSidebar([BLOCKED, ...CALM_CARDS])
    let tree = openDrawer(m, m.render(), 't_b118')
    const art = get(tree, n => n.type === 'article' && n.props['data-id'] === 't_b118')
    const h4 = get(art, n => n.type === 'h4')
    expect([normText(h4), h4.props['title']]).toEqual(['Refresh mutex and retry backoff', '[implement] PR 118 Unit 2: refresh-mutex'])
    const callouts = findAll(art, hasCls('fc-sb-callout')).map(h => h.node)
    expect(callouts.length).toBe(1)
    const co = callouts[0]!
    expect([co.props['data-kind'], co.props['data-summary']]).toEqual(['blocked', 'true'])
    expect(normText(get(co, byCls('fc-sb-co-head')))).toBe('Build stalled after a failing refresh test')
    expect(normText(get(co, byCls('fc-sb-co-detail')))).toBe('The worker stopped after test_refresh_race failed. Fix the race and re-run the Build.')
    expect(get(co, byCls('fc-sb-callout-body')).props['title']).toBe('Worker stalled; raw log: no git activity after test failure')
    // The worker summary moved into the collapsed raw disclosure with every raw failure field.
    expect(find(art, byAttr('data-field', 'summary'))).toBeNull()
    const raw = get(art, byAttr('data-field', 'raw-diagnostics'))
    const details = get(raw, n => n.type === 'details')
    expect(details.props['open']).toBeUndefined()
    expect(normText(get(details, n => n.type === 'summary'))).toBe('Raw details & diagnostics')
    expect(findAll(details, n => n.type === 'dd').map(h => [h.node.props['data-raw'], normText(h.node)])).toEqual([
      ['title', '[implement] PR 118 Unit 2: refresh-mutex'],
      ['block-reason', 'Worker stalled; raw log: no git activity after test failure'],
      ['summary', 'FAIL: test_refresh_race'],
    ])
    tree = selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#120', 'code')
    const verify = get(tree, n => n.type === 'article' && n.props['data-id'] === 't_c1d')
    expect(normText(get(verify, n => n.type === 'h4'))).toBe('Code Check')
  })

  test('cards without summaries keep the Worker summary row and no disclosure', () => {
    const plain = { ...BLOCKED, display_title: null, attention_summary: null }
    const m = mountSidebar([plain], { [T]: { mode: 'feature' } })
    const tree = openDrawer(m, m.render(), 't_b118')
    const art = get(tree, n => n.type === 'article' && n.props['data-id'] === 't_b118')
    expect(normText(get(art, byAttr('data-field', 'summary')))).toBe('FAIL: test_refresh_race')
    expect(find(art, byAttr('data-field', 'raw-diagnostics'))).toBeNull()
    expect(find(art, byCls('fc-sb-co-head'))).toBeNull()
  })

  test('a Watchdog alert on a running card renders a watchdog callout and keeps the raw reason', () => {
    const run = c({ id: 't_run', phase: 'implement', status: 'running', pr: pr(121), title: '[implement] Rate limits', at: 1, watchdog_alert: { kind: 'silent_start', ...att('Worker silent for 18m', 'No side effects since start. Check the worker log.'), raw_reason: 'no side effects 1080s', updated_at: at(2) }, attention_summary: { ...att('Worker silent for 18m', 'No side effects since start. Check the worker log.'), kind: 'watchdog_alert' } })
    const m = mountSidebar([run], { [T]: { mode: 'feature' } })
    const tree = openDrawer(m, m.render(), 't_run')
    const art = get(tree, n => n.type === 'article' && n.props['data-id'] === 't_run')
    const co = get(art, hasCls('fc-sb-callout'))
    expect([co.props['data-kind'], normText(get(co, byCls('fc-sb-kind')))]).toEqual(['watchdog', 'Watchdog'])
    const raws = findAll(get(art, n => n.type === 'details'), n => n.type === 'dd').map(h => h.node.props['data-raw'])
    expect(raws).toEqual(['title', 'watchdog'])
  })

  test('a summarized reject superseded by a newer Build or same-phase pass renders no callout in retry history', () => {
    const rejectSummary = { ...att('Vendors disagree on the fix', 'OpenAI rejected the retry loop. Address it and re-run the Build.'), kind: 'card_attention' }
    const impl = c({ id: 't_90i', phase: 'implement', title: '[implement] Capture retries', pr: pr(90), at: 1 })
    const rej = c({ id: 't_90r', phase: 'verify-diff', verdict: 'reject', title: '[verify-diff] Code Check', pr: pr(90), parents: ['t_90i'], at: 2, summary: 'Retry loop re-captures.', attention_summary: rejectSummary })
    const rebuild = c({ id: 't_90i2', phase: 'implement', title: '[implement] Fix round 1', pr: pr(90), parents: ['t_90r'], at: 3 })
    const pass = c({ id: 't_90p', phase: 'verify-diff', verdict: 'pass', title: '[verify-diff] Code Check', pr: pr(90), parents: ['t_90i2'], at: 4 })
    for (const later of [[rebuild], [pass], [rebuild, pass]]) {
      const m = mountSidebar([impl, rej, ...later], { [T]: { mode: 'feature', max_retries: 3 } })
      const tree = openDrawer(m, selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#90', 'code'), 't_90r')
      const art = get(tree, n => n.type === 'article' && n.props['data-id'] === 't_90r')
      expect(findAll(art, hasCls('fc-sb-callout'))).toEqual([])
      expect(normText(art)).not.toContain('Vendors disagree on the fix')
    }
    // The same reject while still unresolved keeps its plain-English callout.
    const m = mountSidebar([impl, rej], { [T]: { mode: 'feature', max_retries: 3 } })
    const tree = selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#90', 'code')
    const co = get(get(tree, n => n.type === 'article' && n.props['data-id'] === 't_90r'), hasCls('fc-sb-callout'))
    expect([co.props['data-kind'], normText(get(co, byCls('fc-sb-co-head')))]).toEqual(['rejected', 'Vendors disagree on the fix'])
  })
})

describe('Panel disagreement and Merge Gate hold summaries', () => {
  const impl = c({ id: 't_68i', phase: 'implement', title: '[implement] Retry declined captures', pr: pr(68), at: 1 })
  const lane = (id: string, vendor: string, verdict: string) => c({ id, phase: 'verify-diff', verdict, title: `[verify-diff] Code Check · ${vendor} lane`, pr: pr(68), parents: ['t_68i'], panel_id: 'vp_3c19e0', panel_vendor: vendor, provider: vendor, at: 2, summary: verdict === 'reject' ? 'Retry loop re-captures without the idempotency key.' : null })
  const cards = [impl, lane('t_68da', 'anthropic', 'pass'), lane('t_68do', 'openai', 'reject')]
  const meta = (o: Record<string, unknown>) => ({ [T]: { mode: 'feature', max_retries: 3, merged_prs: [], ...o } })

  test('PanelStrip renders the ready panel summary as headline + detail', () => {
    const m = mountSidebar(cards, meta({ panel_summaries: { vp_3c19e0: att('Vendors split on idempotency', 'Anthropic passed while OpenAI rejected. Address the objection and re-evaluate.') } }))
    const tree = selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#68', 'code')
    // Every lane card renders, so the panel collapses to its inline footer; the summary sits on top of it.
    const foot = get(tree, byCls('fc-sb-panel-foot'))
    const dis = get(foot, n => hasCls('fc-sb-callout')(n) && n.props['data-kind'] === 'disagree')
    expect(dis.props['data-summary']).toBe('true')
    expect(normText(get(dis, byCls('fc-sb-co-head')))).toBe('Vendors split on idempotency')
    expect(normText(get(dis, byCls('fc-sb-co-detail')))).toBe('Anthropic passed while OpenAI rejected. Address the objection and re-evaluate.')
    // Without a summary the footer keeps its deterministic single row.
    const off = mountSidebar(cards, meta({}))
    const plainTree = selectStage(off, expandDisclosures(off, off.render()), 'pr:acme/api#68', 'code')
    expect(find(get(plainTree, byCls('fc-sb-panel-foot')), hasCls('fc-sb-callout'))).toBeNull()
  })

  test('a passing panel never renders its retained disagreement summary (inline and strip modes)', () => {
    const passLane = (id: string, vendor: string) => lane(id, vendor, 'pass')
    const passCards = [impl, passLane('t_68da', 'anthropic'), passLane('t_68do', 'openai')]
    const recorded = { id: 'd_pc68', workstream: T, decision: 'verify_panel_consensus', phase: 'verify', result: 'pass', why: 'Panel', ts: '2026-11-30T00:00:00Z', evidence: { panel_id: 'vp_3c19e0', lanes: ['t_68da', 't_68do'] } }
    const cached = att('Vendors disagree on the fix', 'Anthropic passed while OpenAI rejected. Address the objection and re-evaluate.')
    const m = mountSidebar(passCards, meta({ panel_summaries: { vp_3c19e0: cached } }), [recorded])
    const tree = selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#68', 'code')
    const foot = get(tree, byCls('fc-sb-panel-foot'))
    expect([foot.props['data-consensus'], foot.props['data-disagree']]).toEqual(['pass', 'false'])
    expect(find(foot, hasCls('fc-sb-callout'))).toBeNull()
    expect(normText(foot)).not.toContain('Vendors disagree')
    // The non-inline strip (a lane card not rendered above) gates the same summary.
    const panel = { id: 'vp_3c19e0', consensus: 'pass', recorded: 'pass', lanes: [], decided: 2, vendors: ['anthropic', 'openai'], hasDisagreement: false, dissent: null, missingLaneIds: [], expectedLaneCount: 2, reason: null, createdAt: 0 }
    const renderStrip = (props: Record<string, unknown>) => expand({ type: PanelStrip, props: { ctx: null, workstream: T, summary: cached, ...props }, key: null })
    for (const inline of [false, true]) {
      const strip = renderStrip({ panel, inline })
      expect(findAll(strip, hasCls('fc-sb-callout'))).toEqual([])
      expect(normText(strip)).not.toContain('Vendors disagree')
      // The same summary still explains a rejected panel.
      const rejected = renderStrip({ panel: { ...panel, consensus: 'reject' }, inline })
      expect(normText(get(rejected, byCls('fc-sb-co-head')))).toBe('Vendors disagree on the fix')
    }
  })

  test('the Merge Gate view shows a ready hold summary only for an unmerged PR unit', () => {
    const gateMeta = { gate_summaries: { 'acme/api#68': att('Merge Gate held: CI is red', 'Two required checks failed on the exact head. Fix them and re-run the gate.') } }
    let m = mountSidebar(cards, meta(gateMeta))
    let tree = selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#68', 'gate')
    const hold = get(unitByKey(tree, 'pr:acme/api#68'), n => n.props['data-kind'] === 'gate')
    expect(normText(get(hold, byCls('fc-sb-kind')))).toBe('Merge Gate')
    expect(normText(get(hold, byCls('fc-sb-co-detail')))).toBe('Two required checks failed on the exact head. Fix them and re-run the gate.')
    m = mountSidebar(cards, meta({ ...gateMeta, merged_prs: [{ repo: 'acme/api', number: 68 }] }))
    tree = selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#68', 'gate')
    expect(find(unitByKey(tree, 'pr:acme/api#68'), n => n.props['data-kind'] === 'gate')).toBeNull()
  })

  const storage = c({ id: 't_store', phase: 'design', status: 'blocked', block_kind: 'needs_input', block_reason: 'Choose Redis or Postgres', title: '[design] Storage decision', at: 3 })
  const wsSubtitles = (m: Mounted) => subtitles(section(toggleWs(m, m.render(), T), T)).map(s => [s.text, s.tone])

  test('a passed panel retained summary never masks a current needs-input reason in the collapsed Workstream', () => {
    const passCards = [impl, lane('t_68da', 'anthropic', 'pass'), lane('t_68do', 'openai', 'pass'), storage]
    const recorded = { id: 'd_pc68', workstream: T, decision: 'verify_panel_consensus', phase: 'verify', result: 'pass', why: 'Panel', ts: '2026-11-30T00:00:00Z', evidence: { panel_id: 'vp_3c19e0', lanes: ['t_68da', 't_68do'] } }
    const m = mountSidebar(passCards, meta({ panel_summaries: { vp_3c19e0: att('Vendors disagree on the old fix', 'Address the old rejection and re-run.') } }), [recorded])
    expect(wsSubtitles(m)).toEqual([['Choose Redis or Postgres', 'warn']])
  })

  test('a merged unit retained gate summary never masks another card\'s current needs-input reason', () => {
    const gate = { 'acme/api#68': att('Merge Gate held: CI is red', 'Two required checks failed on the exact head. Fix them and re-run the gate.') }
    const merged = [impl, lane('t_68da', 'anthropic', 'pass'), lane('t_68do', 'openai', 'pass'), storage]
    const m = mountSidebar(merged, meta({ gate_summaries: gate, merged_prs: [{ repo: 'acme/api', number: 68 }] }))
    expect(wsSubtitles(m)).toEqual([['Choose Redis or Postgres', 'warn']])
  })

  test('a newer passing Code panel never masks the older rejecting Behavior panel summary (collapsed Unit and Workstream)', () => {
    const behavior = c({ id: 't_68b', phase: 'verify-blackbox', verdict: 'reject', title: '[verify:blackbox] acme/api#68', pr: pr(68), parents: ['t_68i'], panel_id: 'vp_behavior', panel_vendor: 'openai', provider: 'openai', at: 2 })
    const code = (id: string, vendor: string, s: number) => c({ id, phase: 'verify-diff', verdict: 'pass', title: '[verify:diff] acme/api#68', pr: pr(68), parents: ['t_68i'], panel_id: 'vp_code', panel_vendor: vendor, provider: vendor, at: s })
    const recorded = { id: 'd_code68', workstream: T, decision: 'verify_panel_consensus', phase: 'verify', result: 'pass', why: 'Panel', ts: '2026-11-30T00:00:00Z', evidence: { panel_id: 'vp_code', lanes: ['t_68c1', 't_68c2'] } }
    const headline = 'Behavior Check found duplicate charges'
    const m = mountSidebar([impl, behavior, code('t_68c1', 'google', 3), code('t_68c2', 'anthropic', 4)], meta({ panel_summaries: { vp_behavior: att(headline, 'The retry can charge a customer twice. Fix idempotency before merging.') } }), [recorded])
    let tree = expandDisclosures(m, m.render())
    fire(find(unitByKey(tree, 'pr:acme/api#68'), byAttr('data-action', 'toggle-unit')))
    tree = m.render()
    expect(subtitles(unitByKey(tree, 'pr:acme/api#68')).map(s => s.text)).toEqual([headline])
    expect(subtitles(section(toggleWs(m, tree, T), T)).map(s => s.text)).toEqual([headline])
  })

  describe('Summary Off: deterministic fallbacks on collapsed headers', () => {
    const collapsedSubtitles = (m: Mounted) => {
      let tree = expandDisclosures(m, m.render())
      fire(find(unitByKey(tree, 'pr:acme/api#68'), byAttr('data-action', 'toggle-unit')))
      tree = m.render()
      const unit = subtitles(unitByKey(tree, 'pr:acme/api#68')).map(s => s.text)
      return { unit, ws: subtitles(section(toggleWs(m, tree, T), T)).map(s => s.text) }
    }
    const counts = { harness_passed: 3, harness_total: 3, formal_hooks: 1, formal_stale: 0, ci_passed: 0, ci_failed: 1, ci_pending: 0, gate_loosening_findings: 0 }
    const failing = { decision_id: 'd_aaaaaaaaaaaa', ts: '2027-03-01T00:00:00Z', repo: 'acme-api', target_mode: 'pr', pr_number: 68, branch: null, base_branch: 'main', head_sha: 'abcdef0123456789', status: 'fail', ok: false, harness_present: true, mechanical_checks: 'pass', formal_spec: 'pass', ci_gate: { policy: 'always', required: true, status: 'fail' }, gate_loosening: false, formal_in_sync: true, counts, blackbox_mode: null }

    test('a disagreeing governing panel shows its dissent lead on the collapsed Unit and Workstream', () => {
      expect(collapsedSubtitles(mountSidebar(cards, meta({})))).toEqual({ unit: ['openai reject vs anthropic pass'], ws: ['openai reject vs anthropic pass'] })
    })

    test('failing Mechanical Verification shows its lead on the collapsed Workstream', () => {
      const reject = c({ id: 't_68r', phase: 'verify-diff', verdict: 'reject', title: '[verify-diff] Code Check', pr: pr(68), parents: ['t_68i'], at: 2, summary: 'Retry loop re-captures without the idempotency key.' })
      expect(collapsedSubtitles(mountSidebar([impl, reject], meta({ mechanical_verifications: [failing] })))).toEqual({ unit: ['AI checks held'], ws: ['AI checks held'] })
    })

    describe('a Workstream held only by failing Mechanical Verification (Completed Build, unmerged PR, no blocked card)', () => {
      const activePill = (tree: unknown) => {
        const isPill = (n: HostNode) => hasCls('fc-sb-pill')(n) && n.props['data-value'] === 'open'
        const p = get(tree, isPill)
        return { hit: find(tree, isPill), n: normText(get(p, byCls('fc-sb-pill-n'))), hot: p.props['data-hot'] ?? null }
      }
      const sections = (tree: unknown) => findAll(tree, n => n.type === 'section' && typeof n.props['data-workstream'] === 'string').map(h => h.node.props['data-workstream'])

      test('is attention, counts as Active with the hot dot, stays under Active and shows the checks lead collapsed', () => {
        const m = mountSidebar([impl], meta({ mechanical_verifications: [failing] }))
        let tree = m.render()
        expect([section(tree, T).props['data-state'], section(tree, T).props['data-open']]).toEqual(['attention', 'true'])
        expect(subtitles(tree)).toEqual([])
        expect([activePill(tree).n, activePill(tree).hot]).toEqual(['1', 'true'])
        tree = toggleWs(m, tree, T)
        expect(subtitles(section(tree, T)).map(s => [s.text, s.tone])).toEqual([['AI checks held', 'bad']])
        fire(activePill(tree).hit)
        tree = m.render()
        expect(sections(tree)).toEqual([T])
        expect(normText(tree as HostNode)).not.toContain('Every workstream in this scope is complete')
      })

      test('lights the Active hot dot even when the backend reports counts.unresolved_attention = 0', () => {
        for (const [extra, n, hot] of [[{ mechanical_verifications: [failing] }, '1', 'true'], [{ mechanical_verifications: [failing], merged_prs: [{ repo: 'acme/api', number: 68 }] }, '0', null]] as const) {
          env.queryData = {
            cards: { data: { cards: [impl], workstreams: meta(extra), counts: { unresolved_attention: 0 } }, isLoading: false, isError: false },
            trail: { data: { decisions: [] }, isLoading: false, isError: false },
          }
          const tree = mountPane({ storage: makeStorage({ 'sidebar.scope': 'all' }), focused: 'sess_demo' }).render()
          expect([activePill(tree).n, activePill(tree).hot]).toEqual([n, hot])
        }
      })

      const passing = { mechanical_verifications: [{ ...failing, status: 'pass', ok: true, ci_gate: { policy: 'always', required: true, status: 'pass' }, counts: { ...counts, ci_passed: 1, ci_failed: 0 } }] }
      const verified = [impl, c({ id: 't_68v', phase: 'verify-diff', verdict: 'pass', title: '[verify-diff] Code Check', pr: pr(68), parents: ['t_68i'], at: 2 }), c({ id: 't_68w', phase: 'verify-blackbox', verdict: 'pass', title: '[verify-blackbox] Behavior Check', pr: pr(68), parents: ['t_68i'], at: 3 })]

      test('passing checks on a Build-only round keep it Active (Queued, awaiting verify) with no hot dot', () => {
        const tree = mountSidebar([impl], meta(passing)).render()
        expect(section(tree, T).props['data-state']).toBe('active')
        expect([activePill(tree).n, activePill(tree).hot]).toEqual(['1', null])
      })

      for (const [label, extra, cards] of [
        ['merged', { mechanical_verifications: [failing], merged_prs: [{ repo: 'acme/api', number: 68 }] }, [impl]],
        ['passing checks and verified', passing, verified],
      ] as const) {
        test(`once ${label} it is completed: Active 0, zero subtitles, hidden under Active`, () => {
          const m = mountSidebar([...cards], meta(extra))
          let tree = m.render()
          expect([section(tree, T).props['data-state'], section(tree, T).props['data-open']]).toEqual(['completed', 'false'])
          expect([activePill(tree).n, activePill(tree).hot]).toEqual(['0', null])
          expect(subtitles(tree)).toEqual([])
          expect(subtitles(toggleWs(m, tree, T))).toEqual([])
          fire(activePill(m.render()).hit)
          tree = m.render()
          expect(sections(tree)).toEqual([])
          expect(normText(tree as HostNode)).toContain('Every workstream in this scope is complete')
        })
      }
    })

    test('a passed or superseded panel leaves the collapsed Unit and Workstream with zero subtitles', () => {
      const recorded = (panel: string, lanes: string[]) => ({ id: `d_${panel}`, workstream: T, decision: 'verify_panel_consensus', phase: 'verify', result: 'pass', why: 'Panel', ts: '2026-11-30T00:00:00Z', evidence: { panel_id: panel, lanes } })
      const passed = [impl, lane('t_68da', 'anthropic', 'pass'), lane('t_68do', 'openai', 'pass')]
      expect(collapsedSubtitles(mountSidebar(passed, meta({}), [recorded('vp_3c19e0', ['t_68da', 't_68do'])]))).toEqual({ unit: [], ws: [] })
      const retry = c({ id: 't_68j', phase: 'implement', title: '[implement] Retry declined captures', pr: pr(68), parents: ['t_68do'], at: 5 })
      const retryLane = (id: string, vendor: string) => c({ id, phase: 'verify-diff', verdict: 'pass', title: '[verify-diff] Code Check', pr: pr(68), parents: ['t_68j'], panel_id: 'vp_retry', panel_vendor: vendor, provider: vendor, at: 6 })
      const superseded = [...cards, retry, retryLane('t_68ra', 'anthropic'), retryLane('t_68ro', 'openai')]
      expect(collapsedSubtitles(mountSidebar(superseded, meta({}), [recorded('vp_retry', ['t_68ra', 't_68ro'])]))).toEqual({ unit: [], ws: [] })
    })
  })

  test('Mechanical Verification stays deterministic', () => {
    const counts = { harness_passed: 3, harness_total: 3, formal_hooks: 1, formal_stale: 0, ci_passed: 0, ci_failed: 1, ci_pending: 0, gate_loosening_findings: 0 }
    const receipt = { decision_id: 'd_aaaaaaaaaaaa', ts: '2027-03-01T00:00:00Z', repo: 'acme-api', target_mode: 'pr', pr_number: 68, branch: null, base_branch: 'main', head_sha: 'abcdef0123456789', status: 'fail', ok: false, harness_present: true, mechanical_checks: 'pass', formal_spec: 'pass', ci_gate: { policy: 'always', required: true, status: 'fail' }, gate_loosening: false, formal_in_sync: true, counts, blackbox_mode: null }
    const m = mountSidebar(cards, meta({ mechanical_verifications: [receipt], gate_summaries: { 'acme/api#68': att('Gate held', 'Detail.') }, panel_summaries: { vp_3c19e0: att('Split', 'Detail.') } }))
    const tree = selectStage(m, expandDisclosures(m, m.render()), 'pr:acme/api#68', 'checks')
    const detail = get(unitByKey(tree, 'pr:acme/api#68'), byCls('fc-sb-detail'))
    expect(detail.props['data-stage']).toBe('checks')
    expect(find(detail, byCls('fc-sb-co-head'))).toBeNull()
    expect(normText(detail)).not.toContain('Gate held')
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
