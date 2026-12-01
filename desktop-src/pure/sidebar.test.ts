import { describe, expect, test } from 'bun:test'
import fc from 'fast-check'
import {
  UNIT_STAGES, checksTone, defaultUnitStage, flowUrgentPhases, gateTone, hotAttention, isUnitStage, laneMarks, phase1Strip, retryChip,
  SIDEBAR_FILTERS, initiativeBadge, shouldShowPanelQuote, sidebarCards, sidebarCardsRequest, spinePartition, splitTone, stageOfPhase, stageTone, unitGitKind, unitGitTone,
  workstreamFilterCounts, calloutKindLabel, isFramingRunning, shouldHideCardPrLink, shouldInlinePanelFooter, verdictLabel,
} from './sidebar'
import { partitionWorkstreamUnits, wsBadge } from './workstreams'
import type { Card, LooseCard, PanelLane, Unit, WorkstreamPanel, WorkstreamUnits } from '../types/domain'

// Deterministic: every property runs with a fixed seed.
const FC = { seed: 1307, numRuns: 100 } as const

describe('stageTone', () => {
  test('maps every known node state and waits otherwise', () => {
    const cases: [unknown, ReturnType<typeof stageTone>][] = [
      ['done', 'ok'], ['merged', 'ok'], ['fast', 'ok'], ['attention', 'bad'], ['needs_input', 'warn'], ['ready', 'warn'], ['running', 'run'],
      ['pending', 'wait'], ['queued', 'wait'], ['held', 'wait'], ['', 'wait'], [null, 'wait'], [undefined, 'wait'], [3, 'wait'], ['toString', 'wait'], ['__proto__', 'wait'],
    ]
    for (const [state, tone] of cases) expect(stageTone(state)).toBe(tone)
  })
})

describe('splitTone', () => {
  test('ok only when both tiles pass', () => {
    expect(splitTone('done', 'fast')).toBe('ok')
    expect(splitTone('done', 'pending')).toBe('wait')
    expect(splitTone('pending', 'done')).toBe('wait')
  })
  test('the more urgent tile wins in either order', () => {
    expect(splitTone('running', 'done')).toBe('run')
    expect(splitTone('done', 'running')).toBe('run')
    expect(splitTone('running', 'pending')).toBe('run')
    expect(splitTone('pending', 'running')).toBe('run')
    expect(splitTone('needs_input', 'running')).toBe('warn')
    expect(splitTone('running', 'needs_input')).toBe('warn')
    expect(splitTone('attention', 'needs_input')).toBe('bad')
    expect(splitTone('needs_input', 'attention')).toBe('bad')
    expect(splitTone('pending', 'attention')).toBe('bad')
  })
  test('is symmetric', () => {
    const st = fc.constantFrom('done', 'fast', 'attention', 'needs_input', 'running', 'pending', 'held', 'x')
    fc.assert(fc.property(st, st, (a, b) => splitTone(a, b) === splitTone(b, a)), FC)
  })
})

describe('checksTone / gateTone', () => {
  test('checks status and fast-path', () => {
    expect(checksTone('pass', false)).toBe('ok')
    expect(checksTone('fail', false)).toBe('bad')
    expect(checksTone('pending', false)).toBe('run')
    expect(checksTone('skipped', false)).toBe('wait')
    expect(checksTone('running', false)).toBe('run')
    expect(checksTone('running', true)).toBe('ok')
    expect(checksTone('queued', false)).toBe('wait')
    expect(checksTone('fail', true)).toBe('ok')
    expect(checksTone('fail', 'true')).toBe('bad')
    expect(checksTone(null, undefined)).toBe('wait')
  })
  test('gate', () => {
    expect(gateTone({ state: 'merged' })).toBe('ok')
    expect(gateTone({ state: 'ready' })).toBe('warn')
    expect(gateTone({ state: 'pending' })).toBe('wait')
    expect(gateTone({ state: 'running' })).toBe('run')
    expect(gateTone({ state: 'toString' })).toBe('wait')
    expect(gateTone(null)).toBe('wait')
    expect(gateTone(undefined)).toBe('wait')
  })
})

describe('stages', () => {
  test('phase to stage', () => {
    expect(stageOfPhase('implement')).toBe('build')
    expect(stageOfPhase('verify-diff')).toBe('code')
    expect(stageOfPhase('verify-blackbox')).toBe('behavior')
    expect(stageOfPhase('define')).toBeNull()
    expect(stageOfPhase(null)).toBeNull()
    expect(stageOfPhase('constructor')).toBeNull()
  })
  test('isUnitStage', () => {
    expect(UNIT_STAGES).toEqual(['build', 'checks', 'code', 'behavior', 'gate', 'history'])
    for (const s of UNIT_STAGES) expect(isUnitStage(s)).toBe(true)
    for (const s of ['', 'retry', 'Build', null, 1, undefined]) expect(isUnitStage(s)).toBe(false)
  })
  test('flowUrgentPhases lists rejected / blocked / needs-input spine nodes in spine order', () => {
    expect(flowUrgentPhases({ impl: 'needs_input', diff: 'attention', bb: 'attention' })).toEqual(['implement', 'verify-diff', 'verify-blackbox'])
    expect(flowUrgentPhases({ impl: 'done', diff: 'attention', bb: 'running' })).toEqual(['verify-diff'])
    expect(flowUrgentPhases({ impl: 'done', diff: 'needs_input', bb: 'done' })).toEqual(['verify-diff'])
    expect(flowUrgentPhases({ impl: 'done', diff: 'done', bb: 'attention' })).toEqual(['verify-blackbox'])
    expect(flowUrgentPhases({ impl: 'running', diff: 'pending', bb: 'held' })).toEqual([])
    expect(flowUrgentPhases(null)).toEqual([])
    expect(flowUrgentPhases(undefined)).toEqual([])
  })

  test('defaultUnitStage priority: urgent phases, failed checks, publish', () => {
    expect(defaultUnitStage(['verify-blackbox', 'verify-diff'], 'fail', true)).toBe('behavior')
    expect(defaultUnitStage(['define', 'implement'], 'fail', true)).toBe('build')
    expect(defaultUnitStage(['define'], 'fail', true)).toBe('checks')
    expect(defaultUnitStage([], 'pending', true)).toBe('gate')
    expect(defaultUnitStage(null, 'pass', 'yes')).toBe('')
    expect(defaultUnitStage([], null, false)).toBe('')
  })
})

describe('git icon', () => {
  test('kind', () => {
    expect(unitGitKind({ kind: 'pr', merged: true })).toBe('merge')
    expect(unitGitKind({ kind: 'local', merged: true })).toBe('merge')
    expect(unitGitKind({ kind: 'pr', merged: false })).toBe('pr')
    expect(unitGitKind({ kind: 'pr', merged: 1 })).toBe('pr')
    expect(unitGitKind({ kind: 'local' })).toBe('branch')
    expect(unitGitKind({ kind: 'card' })).toBe('branch')
    expect(unitGitKind(null)).toBe('branch')
  })
  test('tone follows the badge tone', () => {
    expect(unitGitTone('ok')).toBe('ok')
    expect(unitGitTone('bad')).toBe('bad')
    expect(unitGitTone('warn')).toBe('warn')
    expect(unitGitTone('info')).toBe('run')
    expect(unitGitTone(undefined)).toBe('muted')
    expect(unitGitTone('run')).toBe('muted')
  })
})

describe('retryChip', () => {
  test('with and without a budget', () => {
    expect(retryChip({ n: 2, max: 3 })).toBe('↻ 2/3')
    expect(retryChip({ n: 1, max: null })).toBe('↻ 1')
    expect(retryChip({ n: 4, max: 0 })).toBe('↻ 4')
  })
})

describe('laneMarks', () => {
  const lane = (o: Record<string, unknown>) => ({ vendor: 'openai', phase: 'verify-diff', status: 'done', bucket: 'pass', ...o })
  test('decided lanes of one phase only', () => {
    expect(laneMarks([
      lane({}),
      lane({ vendor: 'google', bucket: 'reject' }),
      lane({ vendor: 'xai', bucket: 'inconclusive' }),
      lane({ vendor: 'anthropic', phase: 'verify-blackbox' }),
    ], 'verify-diff')).toEqual([
      { vendor: 'openai', mark: '✓', tone: 'ok' },
      { vendor: 'google', mark: '✕', tone: 'bad' },
      { vendor: 'xai', mark: '?', tone: 'warn' },
    ])
  })
  test('unfinished or unknown lanes read as running; vendor falls back to unknown', () => {
    expect(laneMarks([lane({ status: 'running' }), lane({ bucket: null }), lane({ bucket: 'hasOwnProperty' }), lane({ vendor: '' })], 'verify-diff')).toEqual([
      { vendor: 'openai', mark: '…', tone: 'run' },
      { vendor: 'openai', mark: '…', tone: 'run' },
      { vendor: 'openai', mark: '…', tone: 'run' },
      { vendor: 'unknown', mark: '✓', tone: 'ok' },
    ])
    expect(laneMarks(null, 'verify-diff')).toEqual([])
  })
})

describe('phase1Strip', () => {
  test('investigation shows only the report state', () => {
    expect(phase1Strip({ define: 'done', design: 'awaiting' }, { kind: 'investigate', reportExists: true })).toEqual({ items: [{ key: 'report', label: 'Report ready', tone: 'ok' }], attn: false })
    expect(phase1Strip({ define: 'running', design: null }, { kind: 'investigate', reportExists: false })).toEqual({ items: [{ key: 'report', label: 'Report pending', tone: 'run' }], attn: false })
    expect(phase1Strip(null, { kind: 'investigate', reportExists: 'yes' })).toEqual({ items: [{ key: 'report', label: 'Report pending', tone: 'wait' }], attn: false })
  })
  test('Define plus optional Design, amber while Design awaits', () => {
    expect(phase1Strip({ define: 'done', design: 'awaiting' }, { kind: 'feature' })).toEqual({
      items: [{ key: 'define', label: 'Define', tone: 'ok' }, { key: 'design', label: 'Design · needs approval', tone: 'warn' }], attn: true,
    })
    expect(phase1Strip({ define: 'attention', design: 'done' }, null)).toEqual({
      items: [{ key: 'define', label: 'Define', tone: 'bad' }, { key: 'design', label: 'Design', tone: 'ok' }], attn: false,
    })
    expect(phase1Strip({ define: 'queued', design: 'skipped' }, { kind: 'refactor' })).toEqual({ items: [{ key: 'define', label: 'Define', tone: 'wait' }], attn: false })
    expect(phase1Strip({ define: null, design: 'running' }, undefined)).toEqual({ items: [{ key: 'design', label: 'Design', tone: 'run' }], attn: false })
    expect(phase1Strip(undefined, undefined)).toEqual({ items: [], attn: false })
  })
})

describe('workstreamFilterCounts / hotAttention', () => {
  test('counts workstreams that are not completed', () => {
    expect(workstreamFilterCounts(['attention', 'active', 'completed', 'completed'])).toEqual({ all: 4, active: 2 })
    expect(workstreamFilterCounts(null)).toEqual({ all: 0, active: 0 })
    expect(workstreamFilterCounts(['active', 'completed', 'completed'])).toEqual({ all: 3, active: 1 })
  })
  test('backend count first, then local, else zero', () => {
    expect(hotAttention(3, 9)).toBe(3)
    expect(hotAttention(0, 9)).toBe(0)
    expect(hotAttention(null, 2)).toBe(2)
    expect(hotAttention(-1, 2)).toBe(2)
    expect(hotAttention(1.5, 0)).toBe(0)
    expect(hotAttention('4', '5')).toBe(0)
    expect(hotAttention(Number.NaN, -3)).toBe(0)
  })
})

describe('shouldShowPanelQuote', () => {
  const panel = { id: 'vp_1', dissent: { lead: 'google reject vs openai pass', quote: ' Missing backoff cap. ' } }
  const lane = (o: Record<string, unknown>) => ({ id: 'c1', panel_id: 'vp_1', verdict: 'reject', summary: 'Missing backoff cap.', ...o })
  test('hidden when a rejected lane beside it quotes the same text', () => {
    expect(shouldShowPanelQuote(panel, [lane({})])).toBe(false)
    expect(shouldShowPanelQuote(panel, [lane({ verdict: ' REJECT ' })])).toBe(false)
    expect(shouldShowPanelQuote(panel, [lane({ verdict: 'changes_requested', summary: '  Missing backoff cap.' })])).toBe(false)
  })
  test('shown otherwise', () => {
    expect(shouldShowPanelQuote(panel, [])).toBe(true)
    expect(shouldShowPanelQuote(panel, null)).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ panel_id: 'vp_2' })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ panel_id: null })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ verdict: 'pass' })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ verdict: null })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ summary: 'Something else.' })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [lane({ summary: 42 })])).toBe(true)
    expect(shouldShowPanelQuote(panel, [null, 'x'])).toBe(true)
  })
  test('nothing to show without a quote', () => {
    expect(shouldShowPanelQuote({ id: 'vp_1', dissent: { lead: 'x', quote: null } }, [])).toBe(false)
    expect(shouldShowPanelQuote({ id: 'vp_1', dissent: { quote: '   ' } }, [])).toBe(false)
    expect(shouldShowPanelQuote({ id: 'vp_1', dissent: null }, [])).toBe(false)
    expect(shouldShowPanelQuote(null, [])).toBe(false)
  })
  test('a panel without an id never matches a lane without one', () => {
    expect(shouldShowPanelQuote({ dissent: { quote: 'q' } }, [{ panel_id: 'vp_1', verdict: 'reject', summary: 'q' }])).toBe(true)
    expect(shouldShowPanelQuote({ dissent: { quote: 'q' } }, [{ verdict: 'reject', summary: 'q' }])).toBe(true)
    expect(shouldShowPanelQuote({ id: '', dissent: { quote: 'q' } }, [{ panel_id: '', verdict: 'reject', summary: 'q' }])).toBe(true)
  })
})

const card = (o: Partial<Card> & { id: string }): Card => o as Card

describe('sidebar filters', () => {
  const PR = { repo: 'acme/api', number: 7 }
  const rej = card({ id: 'rej', tenant: 'ws', phase: 'verify-diff', status: 'done', verdict: 'reject', created_at: 1, pr: PR })
  const fix = card({ id: 'fix', tenant: 'ws', phase: 'implement', status: 'running', created_at: 2, pr: PR })
  const done = card({ id: 'done', tenant: 'ws', phase: 'define', status: 'done', created_at: 0 })
  const blk = card({ id: 'blk', phase: 'implement', status: 'blocked', created_at: 3 })
  const byTenant = new Map<string, LooseCard[]>([['ws', [done, rej, fix]], ['', [blk]]])
  const ids = (cs: readonly Card[]) => cs.map(c => c.id)
  test('the pills are All and Active (`open`)', () => {
    expect(SIDEBAR_FILTERS).toEqual(['all', 'open'])
  })
  test('`open` drops cleanly done cards, judged against their own workstream', () => {
    // The reject is superseded by the newer Build in its own workstream, so it reads done.
    expect(ids(sidebarCards([done, rej, fix, blk], byTenant, 'open'))).toEqual(['fix', 'blk'])
    // Without its workstream the same reject is unresolved and stays visible.
    expect(ids(sidebarCards([done, rej, fix, blk], new Map(), 'open'))).toEqual(['rej', 'fix', 'blk'])
    // Untenanted cards are judged against the ungrouped (`''`) bucket.
    const urej = card({ ...rej, id: 'urej', tenant: null })
    const ufix = card({ ...fix, id: 'ufix', tenant: null })
    expect(ids(sidebarCards([urej, ufix], new Map([['', [urej, ufix]]]), 'open'))).toEqual(['ufix'])
  })
  test('`open` keeps every card of a held workstream (all done, yet a unit is still held)', () => {
    const held = new Map<string, LooseCard[]>([['ws', [done]], ['', [blk]]])
    expect(ids(sidebarCards([done, blk], held, 'open'))).toEqual(['blk'])
    expect(ids(sidebarCards([done, blk], held, 'open', new Set(['ws'])))).toEqual(['done', 'blk'])
    expect(ids(sidebarCards([done, blk], held, 'open', new Set(['other'])))).toEqual(['blk'])
    const udone = card({ ...done, id: 'udone', tenant: null })
    expect(ids(sidebarCards([udone], new Map([['', [udone]]]), 'open', new Set([''])))).toEqual(['udone'])
  })
  test('`open` drops every card of a confirmed-merged PR unit, per tenant meta or trail', () => {
    const ask = card({ id: 'ask', tenant: 'ws', phase: 'verify-diff', status: 'blocked', block_kind: 'needs_input', created_at: 3, parents: ['fix'] })
    const scoped = [done, rej, fix, ask, blk]
    const tenants = new Map<string, LooseCard[]>([['ws', [done, rej, fix, ask]], ['', [blk]]])
    expect(ids(sidebarCards(scoped, tenants, 'open'))).toEqual(['fix', 'ask', 'blk'])
    const merged = { ws: { merged_prs: [{ repo: PR.repo, number: PR.number }] } }
    expect(ids(sidebarCards(scoped, tenants, 'open', new Set(), merged))).toEqual(['blk'])
    expect(ids(sidebarCards(scoped, tenants, 'open', new Set(), { other: merged.ws }))).toEqual(['fix', 'ask', 'blk'])
    const mergeRow = { id: 'm', decision: 'merge_pr', result: 'merged', evidence: { pr_number: PR.number } }
    expect(ids(sidebarCards(scoped, tenants, 'open', new Set(), null, new Map([['ws', [mergeRow]]])))).toEqual(['blk'])
    expect(ids(sidebarCards(scoped, tenants, 'open', new Set(), null, new Map([['', [mergeRow]]])))).toEqual(['fix', 'ask', 'blk'])
    expect(ids(sidebarCards(scoped, tenants, 'all', new Set(), merged))).toEqual(ids(scoped))
  })
  test('`all` and retired or unknown values keep every card in a fresh array', () => {
    const scoped = [done, rej, fix, blk]
    for (const f of ['all', 'active', 'done', 'attention', '']) {
      const out = sidebarCards(scoped, byTenant, f)
      expect(ids(out)).toEqual(['done', 'rej', 'fix', 'blk'])
      expect(out).not.toBe(scoped)
    }
  })
})

describe('initiativeBadge', () => {
  test('Sentence case, always the amber human-action tone', () => {
    expect(initiativeBadge({ text: 'needs reply' })).toEqual({ tone: 'warn', text: 'Needs reply' })
    expect(initiativeBadge({ text: 'ready to publish' })).toEqual({ tone: 'warn', text: 'Ready to publish' })
    expect(initiativeBadge({ text: 'approve design' })).toEqual({ tone: 'warn', text: 'Approve design' })
    expect(initiativeBadge({ text: '' })).toEqual({ tone: 'warn', text: '' })
    expect(initiativeBadge(null)).toBeNull()
    expect(initiativeBadge(undefined)).toBeNull()
  })
  test('wraps every wsBadge outcome', () => {
    const ws = { wsCards: [card({ id: 'a', status: 'done' })] }
    const yes = () => true
    const no = () => false
    expect(initiativeBadge(wsBadge(ws, yes, no))).toEqual({ tone: 'warn', text: 'Ready to publish' })
    expect(initiativeBadge(wsBadge(ws, no, yes))).toEqual({ tone: 'warn', text: 'Approve design' })
    expect(initiativeBadge(wsBadge(ws, no, no))).toBeNull()
  })
})

describe('spinePartition', () => {
  const SHA = 'a'.repeat(40)
  const LT = { repo: 'acme/api', branch: 'feat/x', head_sha: SHA }
  const local = (id: string, phase: string, o: Partial<Card> = {}) => card({ id, phase, status: 'done', verdict: 'pass', created_at: 2, local_target: LT, ...o })
  const il = local('il', 'implement', { verdict: null, created_at: 1, title: 'Local' })
  const def = card({ id: 'def', phase: 'define', status: 'done', created_at: 0 })
  const part = (cards: Card[]) => partitionWorkstreamUnits(cards, null, {}, [], null)
  const spine = (cards: Card[]) => spinePartition(part(cards), cards)
  const status = (u: Unit | undefined) => [u?.state, u?.tone, u?.badge, u?.word, u?.flow.gate]
  test('a locally verified branch reads amber `Ready to publish` with a `Publish PR` gate', () => {
    const cards = [il, local('ld', 'verify-diff'), local('lb', 'verify-blackbox')]
    const base = part(cards)
    expect(status(base.units[0])).toEqual(['human', 'info', 'Ready', 'ready to publish', { label: 'Publish', state: 'ready' }])
    const out = spinePartition(base, cards)
    expect(status(out.units[0])).toEqual(['human', 'warn', 'Ready to publish', 'ready to publish', { label: 'Publish PR', state: 'ready' }])
    // The shared model is untouched.
    expect(status(base.units[0])).toEqual(['human', 'info', 'Ready', 'ready to publish', { label: 'Publish', state: 'ready' }])
  })
  test('an unverified local branch keeps its badge but its gate still reads `Publish PR`', () => {
    const u = spine([il, local('ld', 'verify-diff')]).units[0]
    expect(status(u)).toEqual(['done', 'ok', 'Passed', 'passed', { label: 'Publish PR', state: 'pending' }])
  })
  test('PR units keep their status, badge and gate', () => {
    const pr = { repo: 'acme/api', number: 9 }
    const cards = [card({ id: 'i', phase: 'implement', status: 'running', created_at: 1, pr })]
    expect(status(spine(cards).units[0])).toEqual(status(part(cards).units[0]))
    expect(spine(cards).units[0]?.flow.gate).toEqual({ label: 'Merge Gate', state: 'pending' })
  })
  test('a hand-built human unit outside the local kind still reads amber', () => {
    const u = { state: 'human', tone: 'info', badge: 'Ready', word: 'ready to publish', flow: { gate: { label: 'Merge Gate', state: 'pending' } } } as unknown as Unit
    const base = { sharedCards: [], sharedVisible: [], framing: { define: null, design: null, defaultOpen: true }, units: [u], prs: [], summary: [], summaryText: '', maxFixRounds: null } as WorkstreamUnits
    const out = spinePartition(base, [])
    expect(status(out.units[0])).toEqual(['human', 'warn', 'Ready to publish', 'ready to publish', { label: 'Merge Gate', state: 'pending' }])
    expect(out.framing.defaultOpen).toBe(true)
  })
  test('without units the Phase 1 strip folds once every shared card is done', () => {
    expect(part([def]).framing.defaultOpen).toBe(true)
    expect(spine([def]).framing).toEqual({ define: 'done', design: null, defaultOpen: false })
    expect(spine([]).framing).toEqual({ define: null, design: null, defaultOpen: false })
    const running = card({ id: 'd', phase: 'define', status: 'running', created_at: 0 })
    expect(spine([running]).framing).toEqual({ define: 'running', design: null, defaultOpen: true })
    const blocked = card({ id: 'd', phase: 'define', status: 'blocked', created_at: 0 })
    expect(spine([blocked]).framing.defaultOpen).toBe(true)
    // A done Design without its approval row awaits approval and stays open.
    const des = card({ id: 'des', phase: 'design', status: 'done', created_at: 5 })
    expect(spine([def, des]).framing).toEqual({ define: 'done', design: 'awaiting', defaultOpen: true })
  })
  test('with units the shared framing decision is kept', () => {
    const pr = { repo: 'acme/api', number: 9 }
    const unitCard = card({ id: 'i', phase: 'implement', status: 'done', created_at: 1, pr })
    const running = card({ id: 'd', phase: 'define', status: 'running', created_at: 0 })
    expect(spine([def, unitCard]).framing.defaultOpen).toBe(part([def, unitCard]).framing.defaultOpen)
    expect(spine([def, unitCard]).framing.defaultOpen).toBe(false)
    expect(spine([running, unitCard]).framing.defaultOpen).toBe(true)
    const built = part([def, unitCard])
    expect(spinePartition({ ...built, framing: { ...built.framing, defaultOpen: true } }, [def, unitCard]).framing.defaultOpen).toBe(true)
  })
  test('everything else passes through', () => {
    const cards = [def, il, local('ld', 'verify-diff'), local('lb', 'verify-blackbox')]
    const base = part(cards)
    const out = spinePartition(base, cards)
    expect([out.sharedCards, out.sharedVisible, out.prs, out.summary, out.summaryText, out.maxFixRounds]).toEqual([base.sharedCards, base.sharedVisible, base.prs, base.summary, base.summaryText, base.maxFixRounds])
    expect(out.units.map(u => [u.key, u.cards, u.rounds])).toEqual(base.units.map(u => [u.key, u.cards, u.rounds]))
  })
})

describe('isFramingRunning', () => {
  test('true while any framing step runs', () => {
    expect(isFramingRunning([])).toBe(false)
    expect(isFramingRunning([{ key: 'define', label: 'Define', tone: 'ok' }, { key: 'design', label: 'Design', tone: 'warn' }])).toBe(false)
    expect(isFramingRunning([{ key: 'define', label: 'Define', tone: 'ok' }, { key: 'design', label: 'Design', tone: 'run' }])).toBe(true)
    expect(isFramingRunning(phase1Strip({ define: 'running', design: null }, null).items)).toBe(true)
    expect(isFramingRunning(phase1Strip({ define: 'running', design: null }, { kind: 'investigate', reportExists: false }).items)).toBe(true)
    expect(isFramingRunning(phase1Strip({ define: 'done', design: 'awaiting' }, null).items)).toBe(false)
  })
})

const pLane = (cardId: string, phase = 'verify-diff'): PanelLane => ({ cardId, vendor: 'v', model: 'm', phase, status: 'done', verdict: 'pass', bucket: 'pass', summary: null })
const panelOf = (over: Partial<WorkstreamPanel> = {}): WorkstreamPanel => ({
  id: 'vp_1', consensus: 'pass', recorded: null, lanes: [pLane('a'), pLane('b')], decided: 2, vendors: ['v'], hasDisagreement: false,
  dissent: null, missingLaneIds: [], expectedLaneCount: null, reason: null, createdAt: 0, ...over
})
const rc = (...ids: string[]) => ids.map(id => card({ id }))

describe('shouldInlinePanelFooter', () => {
  test('flat footer only when every lane card renders above and no lane is missing', () => {
    expect(shouldInlinePanelFooter(panelOf(), rc('a', 'b'))).toBe(true)
    expect(shouldInlinePanelFooter(panelOf(), rc('b', 'x', 'a'))).toBe(true)
  })
  test('full diagnostic strip otherwise', () => {
    expect(shouldInlinePanelFooter(null, rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(undefined, rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ lanes: [] }), rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf(), rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf(), [])).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ lanes: [pLane('a'), pLane('b', 'verify-blackbox')] }), rc('a'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ reason: '1 expected lane(s) missing: c' }), rc('a', 'b'))).toBe(false)
    expect(shouldInlinePanelFooter(panelOf({ missingLaneIds: ['c'] }), rc('a', 'b'))).toBe(false)
  })
})

describe('shouldHideCardPrLink', () => {
  const unit = { kind: 'pr', repo: 'acme/api', number: 7 }
  test('hides the chip of a card on the unit\'s own PR', () => {
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, unit)).toBe(true)
    expect(shouldHideCardPrLink({ repo: 'ACME/Api', number: 7 }, unit)).toBe(true)
    expect(shouldHideCardPrLink({ number: 7 }, unit)).toBe(true)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, { kind: 'pr', number: 7 })).toBe(true)
  })
  test('keeps every other link', () => {
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 8 }, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/web', number: 7 }, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: '7' }, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, { ...unit, kind: 'local' })).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, { ...unit, number: null })).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 0 }, { ...unit, number: 0 })).toBe(false)
    expect(shouldHideCardPrLink(null, unit)).toBe(false)
    expect(shouldHideCardPrLink(undefined, unit)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, null)).toBe(false)
    expect(shouldHideCardPrLink({ repo: 'acme/api', number: 7 }, undefined)).toBe(false)
  })
})

describe('verdictLabel / calloutKindLabel', () => {
  test('wire verdicts read Title Case', () => {
    const cases: [unknown, string][] = [
      ['pass', 'Passed'], ['passed', 'Passed'], ['reject', 'Rejected'], ['rejected', 'Rejected'], ['changes_requested', 'Rejected'], ['inconclusive', 'Inconclusive'],
      ['pending', 'Pending'], ['blocked', 'Blocked'], ['held', 'Held'], ['queued', 'Queued'], ['running', 'Running'], ['waiting', 'Waiting'], ['skipped', 'Skipped'], ['done', 'Done'],
      [' PASS ', 'Passed'], ['weird', 'Weird'], ['toString', 'ToString'], ['', ''], [null, ''], [undefined, ''], [3, '']
    ]
    for (const [v, want] of cases) expect(verdictLabel(v)).toBe(want)
  })
  test('callout prefixes read calm Sentence case', () => {
    const cases: [unknown, string][] = [
      ['rejected', 'Rejected'], ['needs input', 'Needs reply'], ['needs_input', 'Needs reply'], ['held', 'Held'], ['error', 'Error'], ['blocked', 'Blocked'],
      ['triage', 'Triage'], ['missing', 'Missing'], ['disagree', 'Disagree'], ['Missing', 'Missing'], ['advisory', 'Advisory'], ['constructor', 'Constructor'], ['', ''], [null, '']
    ]
    for (const [v, want] of cases) expect(calloutKindLabel(v)).toBe(want)
  })
})

describe('sidebarCardsRequest', () => {
  const UNFOCUSED = { enabled: false, queryKey: ['factonio', 'cards', '__unfocused__'], path: null } as const
  test('blank, missing or non-string sessions disable the query with no path', () => {
    for (const v of [null, undefined, '', ' ', '\t\n ', 0, 1, true, {}, [], ['sess'], { toString: () => 'sess' }]) {
      expect(sidebarCardsRequest(v)).toEqual(UNFOCUSED)
    }
  })
  test('a focused session is trimmed and URI-encoded into a scoped path', () => {
    expect(sidebarCardsRequest('sess_a')).toEqual({ enabled: true, queryKey: ['factonio', 'cards', 'sess_a'], path: '/cards?session_id=sess_a' })
    expect(sidebarCardsRequest('  sess b&c=d#e?f/ ')).toEqual({ enabled: true, queryKey: ['factonio', 'cards', 'sess b&c=d#e?f/'], path: '/cards?session_id=sess%20b%26c%3Dd%23e%3Ff%2F' })
    expect(sidebarCardsRequest('all').path).toBe('/cards?session_id=all')
  })
  test('property: every request is either disabled or scoped to the trimmed session', () => {
    fc.assert(fc.property(fc.oneof(fc.string(), fc.anything()), (v: unknown) => {
      const req = sidebarCardsRequest(v)
      const id = typeof v === 'string' ? v.trim() : ''
      if (!id) {
        expect(req).toEqual(UNFOCUSED)
        return
      }
      expect(req.enabled).toBe(true)
      expect(req.queryKey).toEqual(['factonio', 'cards', id])
      expect(req.path).toBe(`/cards?session_id=${encodeURIComponent(id)}`)
      expect(decodeURIComponent(req.path!.slice('/cards?session_id='.length))).toBe(id)
    }), FC)
  })
})
